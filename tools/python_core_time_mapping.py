# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve import columns and validate each row using current project grants."""

from collections import defaultdict
from dataclasses import dataclass

from python_core_import_csv import convert_date
from python_core_import_mapping import BATCH, custom_value, match_choice, match_worker, recheck_mapping
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_time_form import activity_options, time_fields
from python_core_time_new import _workers
from python_core_time_writes import issue_destination, persist_time, time_attributes, time_settings
from python_core_webhooks import DeliveryLimit
from python_core_writes import WriteResponse, identifier, validation_messages

LABELS = {"activity": "field_activity", "user": "field_user", "issue_id": "field_issue",
          "spent_on": "field_spent_on", "hours": "field_hours", "comments": "field_comments"}


@dataclass
class Choices:
    labels = LABELS
    required = ("activity", "spent_on", "hours", "user")
    flags = {}
    activities: dict
    workers: dict
    custom: dict

    @classmethod
    def load(cls, db, access, pid):
        return cls(activity_options(db, {pid}), _workers(db, access, pid),
                   time_fields(db, access, {pid}, defaultdict(list)))

    def constants(self):
        fields = {"activity": self.activities, "issue_id": {}, "spent_on": {}, "hours": {}, "comments": {}}
        if self.workers:
            fields["user"] = self.workers
        return {**fields, **{f"cf_{fid}": {} for fid in self.custom}}


def _row(db, access, row, settings, projects, choices):
    mapping = settings["mapping"]
    pid = identifier(mapping["project_id"])
    fmt = settings["date_format"]

    def cell(key):
        index = mapping.get(key)
        if not index or index.startswith("value:") or int(index) >= len(row):
            return ""
        return row[int(index)] if row[int(index)].strip() else ""

    issue = cell("issue_id").strip()
    if issue:
        pid = issue_destination(db, access, identifier(issue))
        if pid not in projects:
            raise InvalidProjectQuery
    if pid not in choices:
        choices[pid] = Choices.load(db, access, pid)
    options = choices[pid]
    if mapping.keys() - options.constants().keys() - {"project_id"}:
        raise InvalidProjectQuery
    activity = mapping["activity"]
    aid = identifier(activity[6:]) if activity.startswith("value:") else match_choice(options.activities, cell("activity"))
    if aid is not None and aid not in options.activities:
        raise InvalidProjectQuery
    uid = access.uid
    if "user" in mapping:
        user = mapping["user"]
        uid = identifier(user[6:]) if user.startswith("value:") else match_worker(db, options.workers, cell("user"))
        if uid not in options.workers:
            raise InvalidProjectQuery
    custom = {}
    for fid, (field, allowed, _) in options.custom.items():
        raw = cell(f"cf_{fid}")
        if raw:
            value = custom_value(field, allowed, raw, fmt)
            custom[fid] = [value] if field["multiple"] else value
    return dict(project_id=pid, issue_id=issue, user_id=uid, activity_id=aid, hours=cell("hours"),
                spent_on=convert_date(cell("spent_on"), fmt), comments=cell("comments") or None,
                custom_field_values=custom)


def run_batch(db, access, language, record, settings, rows, projects, now):
    position = settings["processed"]
    pid = identifier(settings["mapping"]["project_id"])
    choices = {pid: Choices.load(db, access, pid)}
    recheck_mapping(settings["mapping"], choices[pid])
    policy = time_settings(db)
    limit = DeliveryLimit()
    for row in rows[position + 1:position + BATCH + 1]:
        position += 1
        errors = []
        tid = message = None
        try:
            attrs = _row(db, access, row, settings, projects, choices)
            initial = dict(project_id=attrs["project_id"], issue_id=None, user_id=access.uid, author_id=access.uid,
                           activity_id=None, comments=None, hours=None)
            result = time_attributes(db, access, initial, attrs, policy, now, errors)
        except InvalidProjectQuery:
            message = "Check the issue, activity, user and custom fields."
        else:
            if isinstance(result, WriteResponse):
                raise ProjectUnavailable
            if errors:
                message = "\n".join(validation_messages(db, access.uid, language, errors))[:2048]
            else:
                tid = persist_time(db, initial, result, policy.get("webhooks_enabled") == "1", now, limit=limit)
        db.execute("INSERT INTO import_items(import_id,position,obj_id,message) VALUES(?,?,?,?)",
                   (record["id"], position, tid, message))
    settings["processed"] = position
    return position == len(rows) - 1
