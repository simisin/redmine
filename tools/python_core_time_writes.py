# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated time entry creation, editing and deletion on plugin-free SQLite."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from python_catalog import WriteOperation, document
from python_core_auth import authenticated_snapshot
from python_core_content_writes import _content_settings
from python_core_field_files import FieldFiles
from python_core_issues import project_access
from python_core_locale import language_settings
from python_core_projects import InvalidProjectQuery, global_permission, permissions_for
from python_core_storage import FileChanges
from python_core_time_entries import BASE, COLUMNS, time_items
from python_core_time_policy import activities, assignable, default_activity, duration, local_day, spent_date, validate_time
from python_core_webhooks import enqueue_time_entry
from python_core_write_fields import decode_record, delete_fields, prepare_fields, save_fields
from python_core_writes import FieldError, WriteResponse, validation_errors
from python_tracker_xml_route import _text

TIME_ISSUE_PATH = re.compile(r"/issues/(?P<issue>[0-9]{1,19})/time_entries\.(?P<format>json|xml)")
OPERATIONS = {
    "POST": WriteOperation.CREATE_TIME_ENTRY, "PUT": WriteOperation.UPDATE_TIME_ENTRY,
    "PATCH": WriteOperation.UPDATE_TIME_ENTRY, "DELETE": WriteOperation.DELETE_TIME_ENTRY,
}


def _id(value):
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if type(value) not in (str, int):
        raise InvalidProjectQuery
    text = str(value).strip()
    if not re.fullmatch("[0-9]{1,19}", text) or int(text) >= 2**63:
        return 0
    return int(text)


def _active(db, pid):
    return db.execute("""
        SELECT 1 FROM projects p JOIN enabled_modules m ON m.project_id=p.id
        WHERE p.id=? AND p.status=1 AND m.name='time_tracking'
    """, (pid,)).fetchone() is not None


def _loggable(db, access, pid):
    return pid in access.roles and access.permits(pid, "log_time") and _active(db, pid)


def member_grant(access, pid, permission):
    return access.admin or (
        access.caller.permits_scope(permission) and any(
            r["builtin"] == 0 and permission in permissions_for([r]) for r in access.roles.get(pid, ())
        )
    )


def editable_time(db, access, entry):
    pid = entry["project_id"]
    own = entry["user_id"] == access.uid
    if not _active(db, pid) or pid not in access.show_hours or not own and pid not in access.time_projects:
        return False
    return own and access.permits(pid, "edit_own_time_entries") or member_grant(access, pid, "edit_time_entries")


def _can_assign(db, access, pid, uid, old):
    if uid == old.get("user_id") and pid == old.get("project_id"):
        return True
    if uid == access.uid and old.get("user_id", uid) == uid:
        return True
    return member_grant(access, pid, "log_time_for_other_users") and (
        uid == access.uid or assignable(db, pid, uid)
    )


def _issue(db, access, iid):
    if not iid:
        return None
    visible, args = access.visible()
    return db.execute(f"""
        SELECT i.project_id,s.is_closed,({visible}) AS allowed FROM issues i
        JOIN issue_statuses s ON s.id=i.status_id WHERE i.id=?
    """, (*args, iid)).fetchone()


def _can_follow(db, access, issue):
    return issue and issue["allowed"] and _loggable(db, access, issue["project_id"])


def issue_destination(db, access, iid):
    """A changed issue can move time only to a visible project where logging is allowed."""
    issue = _issue(db, access, iid)
    return issue["project_id"] if _can_follow(db, access, issue) else None


def initial_time(db, route, access):
    """Resolve the route first. Rails selects a default activity before assigning body fields."""
    params = route.groupdict()
    if params.get("id"):
        row = db.execute("SELECT * FROM time_entries WHERE id=?", (_id(params["id"]),)).fetchone()
        if row is None:
            return WriteResponse(404)
        if not editable_time(db, access, row):
            return WriteResponse(403)
        return dict(row)
    pid = iid = None
    key = params.get("key")
    if key:
        if key.isdigit():
            row = db.execute("SELECT id FROM projects WHERE id=?", (_id(key),)).fetchone()
        else:
            row = db.execute("SELECT id FROM projects WHERE identifier=?", (key,)).fetchone()
        if not row:
            return WriteResponse(404)
        pid = row[0]
    elif params.get("issue"):
        iid = _id(params["issue"])
        issue = _issue(db, access, iid)
        if not issue:
            return WriteResponse(404)
        if not issue["allowed"]:
            return WriteResponse(403)
        pid = issue["project_id"]
    elif not global_permission(db, access.caller, "log_time"):
        return WriteResponse(403)
    if pid and not _loggable(db, access, pid):
        return WriteResponse(403)
    return dict(project_id=pid, issue_id=iid, user_id=access.uid, author_id=access.uid,
                activity_id=default_activity(db, pid, access.uid), comments=None, hours=None)


def time_attributes(db, access, initial, attrs, settings, now, errors, *, bound_issue=None, field_files=None):
    creating = "id" not in initial
    old = {} if creating else initial
    values = initial.copy()
    for key in ("project_id", "issue_id", "activity_id", "user_id"):
        if key in attrs:
            values[key] = _id(attrs[key])
    issue = bound_issue or _issue(db, access, values["issue_id"])
    changed_issue = values["issue_id"] != old.get("issue_id")
    if (bound_issue is None and changed_issue and _id(attrs.get("project_id")) is None
            and _can_follow(db, access, issue)):
        values["project_id"] = issue["project_id"]
    pid, uid = values["project_id"], values["user_id"]
    exists = bound_issue is not None or bool(pid and db.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone())
    moved = pid != old.get("project_id")
    loggable = bound_issue is not None or (exists and _loggable(db, access, pid))
    if exists and moved and not loggable:
        if creating:
            return WriteResponse(403)
        errors.append(FieldError("project", "invalid"))
        return None
    if uid and not _can_assign(db, access, pid, uid, old):
        # Validate the destination before looking up another worker's dates or daily totals.
        errors.append(FieldError("user", "invalid"))
        return None

    conversion = []
    today = local_day(db, access.uid, now)
    changes = prepare_fields(db, "TimeEntry", pid, old.get("id"), attrs, access.roles.get(pid, []),
                             access.admin, today, errors, field_files=field_files)
    if "comments" in attrs:
        try:
            values["comments"] = _text(attrs["comments"])
        except ValueError as exc:
            raise InvalidProjectQuery from exc
    if "hours" in attrs:
        values["hours"] = duration(attrs["hours"], conversion)
    day = spent_date(attrs.get("spent_on", old.get("spent_on", today.isoformat())), conversion)
    values["spent_on"] = day.isoformat() if day else None
    for name in ("user_id", "activity_id", "project_id", "hours", "spent_on"):
        if values[name] is None:
            errors.append(FieldError(name.removesuffix("_id"), "blank"))
    errors.extend(conversion)
    checked_issue = issue if issue and (not changed_issue or issue["allowed"]) else None
    validate_time(db, values, old, checked_issue, settings, now, errors)

    if not exists:
        errors.append(FieldError("project", "invalid"))
    if uid == 0:
        errors.append(FieldError("user", "invalid"))
    if values["issue_id"] is not None and (
            not issue or issue["project_id"] != pid or
            changed_issue and (not issue["allowed"] or not loggable)):
        errors.append(FieldError("issue", "invalid"))
    check_activity = values["activity_id"] != old.get("activity_id") or moved and values["activity_id"] is not None
    if exists and check_activity and values["activity_id"] not in activities(db, pid):
        errors.append(FieldError("activity", "inclusion"))
    if errors:
        return None
    if creating or "spent_on" in attrs:
        values.update(tyear=day.year, tmonth=day.month, tweek=day.isocalendar().week)
    return values, changes


def time_settings(db):
    return dict(db.execute("""
        SELECT name,value FROM settings WHERE name IN (
            'timelog_required_fields','timelog_accept_0_hours','timelog_max_hours_per_day',
            'timelog_accept_future_dates','timelog_accept_closed_issues','timespan_format','webhooks_enabled')
    """))


def prepare_issue_time(db, access, issue, values, status, attrs, now, errors, field_files):
    """Validate the child against the pending issue, before either record is saved."""
    pid, iid = values["project_id"], issue["id"]
    if not _loggable(db, access, pid):
        return None
    attrs = attrs.copy()
    for name, expected in (("issue_id", iid), ("project_id", pid)):
        if name in attrs and _id(attrs.pop(name)) not in (None, expected):
            raise InvalidProjectQuery
    visible, args = access.visible()
    # Rails also checks visibility as the previous assignee when handing off a task.
    assignee = access.uid if issue["assigned_to_id"] == access.uid else values["assigned_to_id"]
    # Arithmetic gives a NULL assignee an integer type in a PostgreSQL subquery.
    allowed = db.execute(f"""
        SELECT 1 FROM (SELECT ? AS project_id,? AS tracker_id,? AS is_private,? AS author_id,? + 0 AS assigned_to_id) i
        WHERE {visible}
    """, (pid, values["tracker_id"], bool(values["is_private"]), issue["author_id"], assignee, *args)).fetchone()
    pending = dict(project_id=pid, allowed=bool(allowed), is_closed=issue["was_closed"] and status["is_closed"])
    initial = dict(project_id=pid, issue_id=iid, user_id=access.uid, author_id=access.uid,
                   activity_id=default_activity(db, issue["project_id"], access.uid), comments=None, hours=None)
    child_errors = []
    result = time_attributes(db, access, initial, attrs, time_settings(db), now, child_errors,
                             bound_issue=pending, field_files=field_files)
    if child_errors:
        # Issue#save exposes the association error, not the individual time entry errors.
        errors.insert(0, FieldError("time_entries", "invalid"))
    return result


def insert_time_entry(db, values, changes, stamp):
    tid = db.execute("""
        INSERT INTO time_entries(project_id,issue_id,user_id,author_id,activity_id,hours,comments,
                                 spent_on,tyear,tmonth,tweek,created_on,updated_on)
        VALUES(:project_id,:issue_id,:user_id,:author_id,:activity_id,:hours,:comments,
               :spent_on,:tyear,:tmonth,:tweek,:stamp,:stamp)
    """, dict(values, stamp=stamp)).lastrowid
    save_fields(db, "TimeEntry", tid, changes)
    return tid


def remove_time(db, initial, hooks, now, storage, *, limit=None):
    tid = initial["id"]
    if hooks:
        enqueue_time_entry(db, {"id": initial["project_id"]}, tid, "time_entry.deleted", now, limit=limit)
    delete_fields(db, "TimeEntry", tid, storage)
    if db.execute("DELETE FROM time_entries WHERE id=?", (tid,)).rowcount != 1:
        raise ValueError("Time entry deletion failed")


def persist_time(db, initial, result, hooks, now, *, limit=None, field_files=None):
    tid = initial.get("id")
    values, changes = result
    stamp = now.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
    if tid is None:
        tid = insert_time_entry(db, values, changes, stamp)
    elif initial != values or changes:
        db.execute("""
            UPDATE time_entries SET project_id=:project_id,issue_id=:issue_id,user_id=:user_id,
                activity_id=:activity_id,hours=:hours,comments=:comments,spent_on=:spent_on,
                tyear=:tyear,tmonth=:tmonth,tweek=:tweek,updated_on=:stamp WHERE id=:id
        """, dict(values, stamp=stamp))
        save_fields(db, "TimeEntry", tid, changes)
    if field_files is not None:
        field_files.bind(tid)
    if hooks:
        event = "time_entry.created" if "id" not in initial else "time_entry.updated"
        enqueue_time_entry(db, {"id": values["project_id"]}, tid, event, limit=limit)
    return tid


def change_time_entry(path: Path, route: re.Match, method: str, credential: tuple[bytes, bytes],
                      query: bytes, headers: list, body: bytes, language: bytes, *, host: bytes, files=None) -> WriteResponse:
    if query or method == "DELETE" and body:
        raise InvalidProjectQuery
    attrs = decode_record("time_entry", headers, body)
    operation = OPERATIONS[method]
    if files is not None and method != "DELETE":
        operation = (WriteOperation.CREATE_TIME_ENTRY_WITH_FILES if method == "POST"
                     else WriteOperation.UPDATE_TIME_ENTRY_WITH_FILES)
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=operation) as (db, caller)):
        access = project_access(db, caller=caller)
        initial = initial_time(db, route, access)
        if isinstance(initial, WriteResponse):
            return initial
        settings = time_settings(db)
        hooks = settings.get("webhooks_enabled") == "1"
        now = datetime.now(UTC)
        if method == "DELETE":
            remove_time(db, initial, hooks, now, storage)
            return WriteResponse(204)
        errors = []
        field_files = FieldFiles(db, storage, access.uid, _content_settings(db), "TimeEntry")
        result = time_attributes(db, access, initial, attrs, settings, now, errors, field_files=field_files)
        if isinstance(result, WriteResponse):
            return result
        field_files.verify((), errors)
        if errors:
            return validation_errors(db, access.uid, language, errors, route["format"])
        tid = persist_time(db, initial, result, hooks, now, field_files=field_files)
        if method != "POST":
            return WriteResponse(204)
        rows = db.execute(COLUMNS + BASE + " WHERE t.id=?", (tid,)).fetchall()
        if len(rows) != 1:
            raise ValueError("Missing created time entry")
        item = time_items(db, rows, access, language_settings(db), language)[tid]
        location = b"https://" + host + f"/time_entries/{tid}".encode()
        return WriteResponse(201, document("time_entry", item, route["format"]), location)
