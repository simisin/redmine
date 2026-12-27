# SPDX-License-Identifier: GPL-2.0-or-later
"""Import issues through the same workflow, tree, WIP and callback policies as issue creation."""

from dataclasses import dataclass

from python_core_content_writes import _authorize
from python_core_import_csv import convert_date
from python_core_import_mapping import BATCH, custom_value, match_choice, match_worker, recheck_mapping
from python_core_issue_fields import custom_controls
from python_core_issue_form import controls
from python_core_issue_includes import RELATION_TYPES
from python_core_issue_new import _issue, creation_settings
from python_core_issue_policy import workflow
from python_core_issue_writes import Creation
from python_core_issues import project_access
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_projects import InvalidProjectQuery
from python_core_version_writes import _attributes, insert_version
from python_core_webhooks import enqueue_version
from python_core_write_fields import prepare_fields, save_fields
from python_core_writes import identifier, validation_messages

FIELDS = ("tracker", "subject", "description", "status", "priority", "category", "assigned_to",
          "fixed_version", "start_date", "due_date", "estimated_hours", "done_ratio", "unique_id")
RELATIONS = {"relates": "relates_to", "duplicated": "duplicated_by", "blocked": "blocked_by"}


@dataclass
class IssueChoices:
    required = ("tracker", "subject")
    trackers: dict
    labels: dict
    flags: dict
    custom: dict

    @classmethod
    def load(cls, db, access, pid, modes, trackers):
        labels = {key: "field_" + key for key in FIELDS}
        if access.permits(pid, "manage_subtasks"):
            labels["parent_issue_id"] = "field_parent_issue"
        if access.permits(pid, "set_issues_private") or access.permits(pid, "set_own_issues_private"):
            labels["is_private"] = "field_is_private"
        if modes["relations"] and access.permits(pid, "manage_issue_relations"):
            for kind in RELATION_TYPES:
                labels["relation_" + kind] = "label_" + RELATIONS.get(kind, kind)
        flags = {}
        for key in ("categories", "versions"):
            if modes[key] and access.permits(pid, "manage_" + key):
                flags["create_" + key] = "Create missing " + key
        custom = {}
        for tid in trackers:
            issue = dict(project_id=pid, tracker_id=tid)
            custom.update(custom_controls(db, access, issue, access, None, {}, creating=True))
            if len(custom) > 256:
                raise ValueError("Too many custom fields for issue import")
        return cls(trackers, labels, flags, custom)

    def constants(self):
        return {**{key: {} for key in self.labels}, "tracker": self.trackers,
                **{key: {} for key in self.flags}, **{f"cf_{fid}": {} for fid in self.custom}}


def _new_version(creation, name, errors):
    db, now, pid = creation.db, creation.now, creation.project["id"]
    changes = prepare_fields(db, "Version", pid, None, {}, creation.roles, creation.access.admin, now.date(), errors)
    _, values = _attributes(db, pid, None, {"name": name}, creation.access.caller, errors)
    if errors:
        return None
    vid = insert_version(db, pid, values, now.replace(tzinfo=None).isoformat(" "))
    save_fields(db, "Version", vid, changes)
    if creation.settings.get("webhooks_enabled") == "1":
        enqueue_version(db, creation.project, vid, "version.created")
    return vid


def _custom(db, fields, cell, fmt):
    result = {}
    for fid, (field, options, _, _) in fields.items():
        value = cell(f"cf_{fid}")
        if not value:
            continue
        parts = [part.strip() for part in value.split(",")] if field["multiple"] else [value]
        if field["field_format"] == "user":
            workers = {int(uid): name for uid, name in options.items()}
            users = [match_worker(db, workers, part) for part in parts]
            if None in users:
                raise InvalidProjectQuery
            values = list(map(str, users))
        else:
            values = [custom_value(field, options, part, fmt) for part in parts]
        result[fid] = values if field["multiple"] else values[0]
    return result


def _row(creation, choices, data, pos, saved, fmt, privacy, errors):
    db, access, pid = creation.db, creation.access, creation.project["id"]
    mapping = data.mapping

    def cell(key):
        return data.cell(pos, key)

    raw = mapping["tracker"]
    tid = identifier(raw[6:]) if raw.startswith("value:") else match_choice(choices.trackers, cell("tracker"))
    if tid not in choices.trackers:
        raise InvalidProjectQuery
    attrs = dict(tracker_id=tid, subject=cell("subject"))
    if cell("status"):
        status_id = match_choice(dict(db.execute("SELECT id,name FROM issue_statuses")), cell("status"))
        if status_id:
            attrs["status_id"] = status_id
    tracker, status, rules, _ = workflow(db, access, pid, attrs, errors)
    if errors or not tracker or not status:
        raise InvalidProjectQuery
    issue = _issue(access, pid, tracker, status)
    fields = controls(db, access, issue, False, False, rules=rules, creating=True, lookup=True)
    if data.parents[pos]:
        parent = data.resolve(db, access, data.parents[pos], saved)
        if not parent or "parent_issue_id" not in fields:
            raise InvalidProjectQuery
        attrs["parent_issue_id"] = parent
    for key in ("description", "estimated_hours", "done_ratio", "start_date", "due_date"):
        if key in fields and cell(key):
            attrs[key] = convert_date(cell(key), fmt) if key.endswith("_date") else cell(key)
    if cell("is_private"):
        flag = cell("is_private").strip().casefold()
        if "is_private" not in fields or flag not in privacy:
            raise InvalidProjectQuery
        attrs["is_private"] = privacy[flag]
    for key in ("priority", "category", "fixed_version", "assigned_to"):
        target = key + "_id"
        value = cell(key)
        if not value or target not in fields:
            continue
        options = fields[target]
        if key == "assigned_to":
            selected = match_worker(db, options, value)
        elif key == "fixed_version":
            # Prefer a project version when a shared version has the same name.
            local = {vid: name for vid, name in db.execute("SELECT id,name FROM versions WHERE project_id=?", (pid,))
                     if vid in options}
            selected = match_choice(local, value) or match_choice(options, value)
        else:
            selected = match_choice(options, value)
        if selected is None and key == "category" and mapping.get("create_categories"):
            if len(value) > 60:
                raise InvalidProjectQuery
            selected = db.execute("INSERT INTO issue_categories(project_id,name) VALUES(?,?)", (pid, value)).lastrowid
        if selected is None and key == "fixed_version" and mapping.get("create_versions"):
            selected = _new_version(creation, value, errors)
        if selected is not None:
            attrs[target] = selected
    custom = custom_controls(db, access, issue, access, None, rules, creating=True)
    attrs["custom_field_values"] = _custom(db, custom, cell, fmt)
    return creation.save(None, attrs, None, errors)


def import_issues(db, access, record, settings, data, saved, now, language, choices):
    pid = identifier(data.mapping["project_id"])
    recheck_mapping(data.mapping, choices)
    project, roles = _authorize(db, access.caller, str(pid), "issue_tracking", "add_issues")
    creation = Creation(db, None, project, access, roles, creation_settings(db), {}, now)
    visibility = project_access(db, caller=access.caller) if data.relations else None
    locale = anonymous_locale(caller_language(db, access.uid, language_settings(db)), language)
    privacy = {"1": "1", "0": "0", "yes": "1", "no": "0",
               label(locale, "general_text_yes").casefold(): "1", label(locale, "general_text_no").casefold(): "0"}
    start = settings["processed"]
    for pos in data.order[start:start + BATCH]:
        errors = []
        message = None
        created = None
        db.execute("SAVEPOINT issue_row")
        try:
            created = _row(creation, choices, data, pos, saved, settings["date_format"], privacy, errors)
        except InvalidProjectQuery:
            message = "Check the tracker, parent, privacy and mapped fields."
        if created:
            saved[pos] = created.id
            creation.notify([created], notify_authorized=settings.get("notifications") == "1")
            data.link(db, visibility, pos, saved)
        else:
            saved[pos] = None
            db.execute("ROLLBACK TO issue_row")
            if errors:
                message = "\n".join(validation_messages(db, access.uid, language, errors))[:2048]
        db.execute("RELEASE SAVEPOINT issue_row")
        db.execute("INSERT INTO import_items(import_id,position,unique_id,obj_id,message) VALUES(?,?,?,?,?)",
                   (record["id"], pos, data.cell(pos, "unique_id").strip() or None, saved[pos], message))
        settings["processed"] += 1
    return settings["processed"] == len(data.order)
