# SPDX-License-Identifier: GPL-2.0-or-later
"""Single issue edits with optimistic locks and transactional Redmine history."""

from datetime import UTC, datetime
import re

from python_catalog import WriteOperation
from python_core_auth import authenticated_snapshot
from python_core_content_writes import _bind, _content_settings, _text_field, _uploads
from python_core_issue_includes import _allowed_statuses, _rows, workflow_roles
from python_core_issue_mail import enqueue_update
from python_core_issue_policy import CORE_FIELDS, _optional, _rules, flag_value, values_for
from python_core_issue_writes import _over_limit, auto_watchers
from python_core_issues import project_access
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, permissions_for, project_row, tracker_ids,
)
from python_core_storage import FileChanges
from python_core_time_policy import local_day
from python_core_webhooks import enqueue_issue
from python_core_write_fields import decode_record, prepare_fields, save_fields
from python_core_writes import FieldError, WriteResponse, identifier, validation_errors


def _allowed(access, issue, permission):
    pid = issue["project_id"]
    if access.admin:
        return True
    if not access.caller.permits_scope(permission):
        return False
    for role in access.roles[pid]:
        if permission in permissions_for([role]):
            ids = tracker_ids(role["settings"], permission)
            if ids is None or issue["tracker_id"] in ids:
                return True
    return False


def _attributes(db, access, issue, attrs):
    pid = issue["project_id"]
    visible, args = access.visible()
    if not db.execute(f"SELECT 1 FROM issues i WHERE i.id=? AND {visible}", (issue["id"], *args)).fetchone():
        raise ProjectUnavailable
    if not any(access.permits(pid, p) for p in ("edit_issues", "edit_own_issues", "add_issue_notes")):
        raise ProjectUnavailable
    own = issue["author_id"] == access.uid
    edit = _allowed(access, issue, "edit_issues") or own and _allowed(access, issue, "edit_own_issues")
    comment = _allowed(access, issue, "add_issue_notes")
    if not edit:
        attrs = {k: v for k, v in attrs.items() if k in ("notes", "private_notes", "uploads", "is_private")}
    if not comment:
        attrs.pop("notes", None)
    if not edit and not comment:
        attrs.pop("uploads", None)
    if not access.permits(pid, "set_notes_private"):
        attrs.pop("private_notes", None)
    if "tracker_id" in attrs and _optional(attrs["tracker_id"]) != issue["tracker_id"]:
        if access.permits(pid, "add_issues"):
            raise InvalidProjectQuery
        attrs.pop("tracker_id")
    if "project_id" in attrs and str(attrs["project_id"]) != str(pid):
        raise InvalidProjectQuery
    if "parent_issue_id" in attrs and _optional(attrs["parent_issue_id"]) != issue["parent_id"]:
        raise InvalidProjectQuery
    return {key: "" if value == "none" else value for key, value in attrs.items()}


def _transition(db, access, issue, attrs):
    pid, tid = issue["project_id"], issue["tracker_id"]
    roles = workflow_roles(db, access, pid)
    old = issue["status_id"]
    rules = _rules(db, roles, tid, old)
    selected = old
    requested = _optional(attrs.get("status_id"))
    if requested and requested != old and rules.get("status_id") != "readonly":
        item = {"id": issue["id"], "project": {"id": pid}}
        _allowed_statuses(db, access, item)
        if any(s["id"] == requested for s in item["allowed_statuses"]):
            selected = requested
            rules = _rules(db, roles, tid, selected)
    status = db.execute("SELECT * FROM issue_statuses WHERE id=?", (selected,)).fetchone()
    if not status:
        raise ValueError("Missing issue status")
    return status, rules


def _check_effects(db, issue, values, status, settings, errors):
    changed = {name for name in values if issue[name] != values[name]}
    if changed & {"priority_id", "done_ratio", "start_date", "due_date", "estimated_hours", "status_id"}:
        if issue["parent_id"] or issue["rgt"] > issue["lft"] + 1:
            raise ValueError("Hierarchy recalculation requires Rails")
    if changed & {"start_date", "due_date"} and db.execute("""
        SELECT 1 FROM issue_relations WHERE relation_type='precedes' AND (issue_from_id=? OR issue_to_id=?)
    """, (issue["id"], issue["id"])).fetchone():
        raise ValueError("Dependency scheduling requires Rails")
    if "status_id" not in changed:
        return
    if _over_limit(db, issue["project_id"], status["id"], new_slots=1):
        errors.append(FieldError("status", "error_kanban_wip_limit_reached"))
    if not issue["was_closed"] and status["is_closed"] and settings.get("close_duplicate_issues", "1") == "1":
        if db.execute("""
            SELECT 1 FROM issue_relations r JOIN issues i ON i.id=r.issue_from_id
            JOIN issue_statuses s ON s.id=i.status_id WHERE r.relation_type='duplicates'
            AND r.issue_to_id=? AND s.is_closed=0
        """, (issue["id"],)).fetchone():
            raise ValueError("Cascading closure requires Rails")
    if issue["was_closed"] and not status["is_closed"] and db.execute(
        "SELECT 1 FROM versions WHERE id=? AND status='closed'", (values["fixed_version_id"],)
    ).fetchone():
        errors.append(FieldError("base", "error_can_not_reopen_issue_on_closed_version"))


def _string(value, name):
    if value is None:
        return None
    if name == "is_private":
        return "1" if value else "0"
    return str(value)


def _details(issue, values, tracker, fields):
    # Rails records core attributes in schema order, then custom fields in display order.
    disabled = {name for bit, name in enumerate(CORE_FIELDS) if (tracker["fields_bits"] or 0) & (1 << bit)}
    for name in issue.keys():
        if name not in values or name in disabled:
            continue
        old, new = issue[name], values[name]
        if old != new and not (old in (None, "") and new in (None, "")):
            yield "attr", name, _string(old, name), _string(new, name)
    for fid, (rows, after, multiple) in fields.items():
        before = [row["value"] for row in rows]
        if multiple:
            for value in before:
                if value and value not in after:
                    yield "cf", str(fid), value, None
            for value in after:
                if value and value not in before:
                    yield "cf", str(fid), None, value
        else:
            old = before[0] if before else None
            if old != after[0] and (old or after[0]):
                yield "cf", str(fid), old, after[0]


def _journal(db, issue, uid, stamp, notes, private, details):
    jid = db.execute("""
        INSERT INTO journals(journalized_type,journalized_id,user_id,notes,created_on,updated_on,private_notes)
        VALUES('Issue',?,?,?,?,?,?)
    """, (issue, uid, notes, stamp, stamp, private)).lastrowid
    db.executemany("""
        INSERT INTO journal_details(journal_id,property,prop_key,old_value,value) VALUES(?,?,?,?,?)
    """, [(jid, *row) for row in details])
    return jid


def _removals(db, iid, requested):
    if not isinstance(requested, list):
        raise InvalidProjectQuery
    ids = {identifier(value) for value in requested if value not in ("", None)}
    if not ids:
        return {}
    return {
        aid: name for aid, name in _rows(db, """
            SELECT id,filename FROM attachments WHERE container_type='Issue' AND container_id=? ORDER BY id
        """, (iid,)) if aid in ids
    }


def _save(db, storage, project, access, issue, attrs, values, fields, tracker, status, uploads, settings, now):
    iid = issue["id"]
    notes = _text_field(attrs.get("notes", ""))
    has_notes = bool(notes and notes.strip())
    private = has_notes and flag_value(attrs.get("private_notes"))
    removals = _removals(db, iid, attrs.get("deleted_attachment_ids", []))
    details = [("attachment", str(aid), None, data[0]) for aid, data in uploads.items()]
    details.extend(("attachment", str(aid), name, None) for aid, name in removals.items())
    details.extend(_details(issue, values, tracker, fields))
    stamp = now.strftime("%Y-%m-%d %H:%M:%S.%f")
    changes = {k: v for k, v in values.items() if issue[k] != v}
    if not issue["was_closed"] and status["is_closed"]:
        changes["closed_on"] = stamp
    # ActsAsCustomizable touches the issue when a saved custom value is the only change.
    saved_custom_value = any(
        not multiple or set(after).difference(row["value"] for row in rows)
        for rows, after, multiple in fields.values()
    )
    if changes or has_notes or uploads or saved_custom_value:
        changes["updated_on"] = stamp
    if uploads:
        storage.inventory(db, uploads)
    if changes:
        # Keys come from the fixed issue policy field set, never from request parameters.
        columns = ",".join(f"{name}=?" for name in changes)
        saved = db.execute(f"""
            UPDATE issues SET {columns},lock_version=lock_version+1 WHERE id=? AND lock_version=?
        """, (*changes.values(), iid, issue["lock_version"]))
        if saved.rowcount != 1:
            raise ValueError("Issue changed during update")
    save_fields(db, "Issue", iid, fields)
    _bind(db, access.uid, "Issue", iid, uploads)
    storage.remove(db, removals)
    journals = []
    if private and details:
        journals.append(_journal(db, iid, access.uid, stamp, None, False, details))
        details = []
    if details or has_notes:
        journals.append(_journal(db, iid, access.uid, stamp, notes, private, details))
    if journals:
        auto_watchers(db, access.uid, iid, values["assigned_to_id"], "issue_contributed_to")
        for jid in journals:
            enqueue_update(db, iid, access.caller, jid)
    if settings.get("webhooks_enabled") == "1" and (changes or journals):
        enqueue_issue(db, project, iid, journal=journals[-1] if journals else None, event="issue.updated")
    if issue["status_id"] != status["id"] and _over_limit(db, project["id"], status["id"], new_slots=0):
        raise ValueError("Board capacity changed during issue update")
    return WriteResponse(204)


def update_issue(path, route, method, credential, query, headers, body, language, *, files):
    if query or method not in ("PUT", "PATCH"):
        raise InvalidProjectQuery
    iid = identifier(route["id"])
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=WriteOperation.UPDATE_ISSUE) as (db, caller)):
        issue = db.execute("""
            SELECT i.*,s.is_closed AS was_closed FROM issues i JOIN issue_statuses s ON s.id=i.status_id WHERE i.id=?
        """, (iid,)).fetchone()
        if not issue:
            raise ProjectNotFound
        pid, tid = issue["project_id"], issue["tracker_id"]
        project = project_row(db, str(pid), caller)
        if project["status"] != 1:
            raise ProjectUnavailable
        access = project_access(db, caller=caller, project_id=pid)
        attrs = _attributes(db, access, issue, decode_record("issue", headers, body))
        tracker = db.execute("SELECT * FROM trackers WHERE id=?", (tid,)).fetchone()
        if not tracker:
            raise ValueError("Missing issue tracker")
        status, rules = _transition(db, access, issue, attrs)
        settings = _content_settings(db)
        settings.update(db.execute("""
            SELECT name,value FROM settings WHERE name IN ('issue_group_assignment','issue_done_ratio','close_duplicate_issues')
        """))
        now = datetime.now(UTC)
        today = local_day(db, access.uid, now)
        errors = []
        values = values_for(db, project, access, attrs, tracker, status, rules, today, settings, errors, current=issue)
        values["status_id"] = status["id"]
        fields = prepare_fields(db, "Issue", pid, iid, attrs, access.roles[pid], caller.admin, today, errors,
                                tracker=tid, rules=rules)
        uploads = _uploads(db, access.uid, attrs.get("uploads", []), settings, errors)
        _check_effects(db, issue, values, status, settings, errors)
        lock = str(attrs.get("lock_version", issue["lock_version"]))
        if not re.fullmatch(r"[0-9]{1,19}", lock):
            raise InvalidProjectQuery
        if errors or int(lock) != issue["lock_version"]:
            return validation_errors(db, access.uid, language, errors, route["format"])
        return _save(db, storage, project, access, issue, attrs, values, fields, tracker, status, uploads, settings, now)
