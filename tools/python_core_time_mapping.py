# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve import columns and validate each row using current project grants."""

from collections import defaultdict
from dataclasses import dataclass

from python_core_import_csv import convert_date
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_time_form import activity_options, time_fields
from python_core_time_html import _select
from python_core_time_new import _workers
from python_core_time_writes import issue_destination, persist_time, time_attributes, time_settings
from python_core_users import _mail_policy, default_address
from python_core_webhooks import DeliveryLimit
from python_core_writes import WriteResponse, identifier, validation_messages

LABELS = {"activity": "field_activity", "user": "field_user", "issue_id": "field_issue",
          "spent_on": "field_spent_on", "hours": "field_hours", "comments": "field_comments"}
BATCH = 5


@dataclass
class Choices:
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


def mapping_form(db, access, language, header, choices, previous):
    locale = anonymous_locale(caller_language(db, access.uid, language_settings(db)), language)
    columns = {str(i): f"{i + 1}. {name[:80]}" for i, name in enumerate(header)}
    parts = []
    for key, constants in choices.constants().items():
        if key in LABELS:
            name = label(locale, LABELS[key])
            names = {name, label("en", LABELS[key]), key}
        else:
            name = choices.custom[int(key[3:])][0]["name"]
            names = {name}
        aliases = {value.casefold() for value in names}
        found = [str(i) for i, title in enumerate(header) if title.strip().casefold() in aliases]
        selected = found[0] if len(found) == 1 else f"value:{access.uid}" if key == "user" else ""
        selected = previous.get(key, selected)
        options = {**columns, **{f"value:{k}": f"Use {v}" for k, v in constants.items()}}
        required = key in ("activity", "spent_on", "hours", "user")
        parts.append(_select(f"import_settings[mapping][{key}]", name, options, selected,
                             blank="Select a value" if required else "Skip"))
    return parts


def validate_mapping(pairs, choices, header, pid):
    mapping = {"project_id": str(pid)}
    for key, constants in choices.constants().items():
        selection = pairs.pop(f"import_settings[mapping][{key}]", "")
        if not selection and key not in ("activity", "spent_on", "hours", "user"):
            continue
        if selection.startswith("value:"):
            if identifier(selection[6:]) not in constants:
                raise ProjectUnavailable
        elif not selection.isascii() or not selection.isdigit() or len(selection) > 3 or int(selection) >= len(header):
            raise InvalidProjectQuery
        mapping[key] = selection
    if pairs:
        raise InvalidProjectQuery
    return mapping


def _match(values, keyword):
    found = [key for key, name in values.items() if keyword.casefold() == name.casefold()]
    return found[0] if len(found) == 1 else None


def _worker(db, workers, keyword):
    if not keyword:
        return None
    marks = ",".join("?" for _ in workers)
    rows = db.execute(f"SELECT id,login,firstname,lastname FROM users WHERE id IN ({marks})", tuple(workers)).fetchall()
    for uid, login, _, _ in rows:
        if login and login.casefold() == keyword.casefold():
            return uid
    for uid in workers:
        if not _mail_policy(db, uid)[0] and (default_address(db, uid) or "").casefold() == keyword.casefold():
            return uid
    names = {uid: f"{first} {last}" for uid, _, first, last in rows}
    return _match(names, keyword) or _match(workers, keyword)


def _custom(field, options, value, fmt):
    if field["field_format"] == "date":
        return convert_date(value, fmt)
    if field["field_format"] == "bool":
        if value.casefold() in ("1", "yes", "true"):
            return "1"
        if value.casefold() in ("0", "no", "false"):
            return "0"
        raise InvalidProjectQuery
    if options is not None:
        match = _match(options, value)
        if match is None:
            raise InvalidProjectQuery
        return str(match)
    return value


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
    aid = identifier(activity[6:]) if activity.startswith("value:") else _match(options.activities, cell("activity"))
    if aid is not None and aid not in options.activities:
        raise InvalidProjectQuery
    uid = access.uid
    if "user" in mapping:
        user = mapping["user"]
        uid = identifier(user[6:]) if user.startswith("value:") else _worker(db, options.workers, cell("user"))
        if uid not in options.workers:
            raise InvalidProjectQuery
    custom = {}
    for fid, (field, allowed, _) in options.custom.items():
        raw = cell(f"cf_{fid}")
        if raw:
            value = _custom(field, allowed, raw, fmt)
            custom[fid] = [value] if field["multiple"] else value
    return dict(project_id=pid, issue_id=issue, user_id=uid, activity_id=aid, hours=cell("hours"),
                spent_on=convert_date(cell("spent_on"), fmt), comments=cell("comments") or None,
                custom_field_values=custom)


def run_batch(db, access, language, record, settings, rows, projects, now):
    position = settings["processed"]
    pid = identifier(settings["mapping"]["project_id"])
    choices = {pid: Choices.load(db, access, pid)}
    constants = choices[pid].constants()
    # Lost grants invalidate the batch before it can consume any row.
    for key, value in settings["mapping"].items():
        if key != "project_id" and (key not in constants or value.startswith("value:")
                                    and identifier(value[6:]) not in constants[key]):
            raise ProjectUnavailable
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
