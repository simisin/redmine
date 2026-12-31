# SPDX-License-Identifier: GPL-2.0-or-later
"""Issue edits and subtree transfers with optimistic locks and transactional Redmine history."""

from datetime import UTC, datetime
import re

from python_catalog import WriteOperation
from python_core_content_writes import _bind, _content_settings, _uploads
from python_core_field_files import FieldFiles
from python_core_issue_fields import check_custom, custom_controls
from python_core_issue_form import can_edit, check_submission
from python_core_issue_includes import _allowed_statuses, _rows, issue_prose, workflow_roles
from python_core_duplicates import close_duplicates, duplicate_closures
from python_core_issue_moves import (
    after_project_change, allowed, destination, editable, move_subtasks, prepare_subtasks,
)
from python_core_issue_policy import CORE_FIELDS, _optional, _rules, board_slots, flag_value, values_for
from python_core_issue_tree import IssueTree, protect_derived_fields
from python_core_issues import editor_snapshot, project_access
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_row,
)
from python_core_storage import FileChanges
from python_core_time_policy import local_day
from python_core_time_writes import insert_time_entry, prepare_issue_time
from python_core_webhooks import enqueue_issue, enqueue_time_entry
from python_core_write_fields import decode_issue_update, prepare_fields, save_fields
from python_core_writes import FieldError, WriteResponse, identifier, validation_errors


def _check_visible(db, access, issue):
    visible, args = access.visible()
    if not db.execute(f"SELECT 1 FROM issues i WHERE i.id=? AND {visible}", (issue["id"], *args)).fetchone():
        raise ProjectUnavailable


def issue_source(db, caller, iid, *, copying=False):
    project, access, issue = visible_source(db, caller, iid)
    if project["status"] != 1:
        raise ProjectUnavailable
    pid = issue["project_id"]
    permissions = ("copy_issues",) if copying else ("edit_issues", "edit_own_issues", "add_issue_notes")
    if not any(access.permits(pid, p) for p in permissions):
        raise ProjectUnavailable
    return project, access, issue


def _attributes(access, issue, attrs):
    pid = issue["project_id"]
    edit = editable(access, issue)
    comment = allowed(access, issue, "add_issue_notes")
    if not edit:
        attrs = {k: v for k, v in attrs.items() if k in ("notes", "private_notes", "uploads", "is_private")}
    if not comment:
        attrs.pop("notes", None)
    if not edit and not comment:
        attrs.pop("uploads", None)
    if not access.permits(pid, "set_notes_private"):
        attrs.pop("private_notes", None)
    return attrs


def _transition(db, access, issue, attrs):
    pid, tid = issue["project_id"], issue["tracker_id"]
    roles = workflow_roles(db, access, pid)
    old = issue["status_id"]
    rules = _rules(db, roles, tid, old)
    selected = old
    requested = _optional(attrs.get("status_id"))
    if requested and requested != old and rules.get("status_id") != "readonly":
        item = {"id": issue["id"], "project": {"id": pid}}
        _allowed_statuses(db, access, item, tracker=tid, initial=old)
        if any(s["id"] == requested for s in item["allowed_statuses"]):
            selected = requested
            rules = _rules(db, roles, tid, selected)
    status = db.execute("SELECT * FROM issue_statuses WHERE id=?", (selected,)).fetchone()
    if not status:
        raise ValueError("Missing issue status")
    return status, rules


def editor_context(db, project, access, issue, attrs):
    """Resolve the same draft on refresh and save, rejecting ignored API attributes."""
    requested = {k: identifier(attrs[k]) for k in ("project_id", "tracker_id", "status_id") if k in attrs}
    if requested and not editable(access, issue):
        raise ProjectUnavailable
    # Keep every non-context input for strict destination validation, including the original category.
    selection = {k: attrs.pop(k) for k in ("project_id", "tracker_id") if k in attrs}
    project, access, target, tracker = destination(db, project, access, issue, selection, editor=True)
    if any(target[k] != v for k, v in requested.items() if k != "status_id"):
        raise ProjectUnavailable
    target["previous_bits"] = tracker["fields_bits"] or 0
    status, rules = _transition(db, access, target, attrs)
    if "status_id" in requested:
        if not editable(access, target) or requested["status_id"] != status["id"]:
            raise ProjectUnavailable
        attrs.pop("status_id")
    return project, access, target, tracker, status, rules


def _check_reopening(db, issue, values, status, errors):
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
    previous = {name for bit, name in enumerate(CORE_FIELDS) if issue["previous_bits"] & (1 << bit)}
    names = [name for name in issue.keys() if name in values]
    for name in sorted(names, key=disabled.__contains__):
        if name in disabled and name in previous:
            continue
        old, new = None if name in previous else issue[name], values[name]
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


def _removals(db, iid, requested):
    if not isinstance(requested, list):
        raise InvalidProjectQuery
    ids = {identifier(value) for value in requested if value not in ("", None)}
    if not ids:
        return {}
    return {
        aid: name for aid, name in _rows(db, """
            SELECT id,filename FROM attachments WHERE container_type='Issue' AND container_id=? ORDER BY created_on,id
        """, (iid,)) if aid in ids
    }


def _save(db, storage, project, access, issue, attrs, values, fields, tracker, status, uploads,
          settings, tree, subtasks, closures, entry, field_files, time_files):
    iid = issue["id"]
    if entry:
        tid = insert_time_entry(db, *entry, tree.stamp)
        time_files.bind(tid)
        if settings.get("webhooks_enabled") == "1":
            enqueue_time_entry(db, project, tid)
    try:
        notes = issue_prose(attrs.get("notes", ""), True)
    except ValueError as exc:
        raise InvalidProjectQuery from exc
    has_notes = bool(notes and notes.strip())
    private = has_notes and flag_value(attrs.get("private_notes"))
    removals = _removals(db, iid, attrs.get("deleted_attachment_ids", []))
    details = [("attachment", str(aid), None, data[0]) for aid, data in uploads.items()]
    removed = [("attachment", str(aid), name, None) for aid, name in removals.items()]
    # The first removal saves the current journal, including pending attribute changes.
    details.extend(removed[:1])
    before = issue
    if settings.get("issue_done_ratio") == "issue_status" and issue["previous_ratio"] is not None:
        before = dict(issue, done_ratio=issue["previous_ratio"])
    details.extend(_details(before, values, tracker, fields))
    stamp = tree.stamp
    changes = {k: v for k, v in values.items() if issue[k] != v}
    if not issue["was_closed"] and status["is_closed"]:
        changes["closed_on"] = stamp
        close_duplicates(db, tree, closures, status, notes, private)
    # ActsAsCustomizable touches the issue when a saved custom value is the only change.
    saved_custom_value = any(
        not multiple or set(after).difference(row["value"] for row in rows)
        for rows, after, multiple in fields.values()
    )
    # An unchanged timestamp alone does not dirty a Rails issue during a note-only save.
    touched = (has_notes or uploads) and (
        not issue["updated_on"] or datetime.fromisoformat(issue["updated_on"]) != datetime.fromisoformat(stamp)
    )
    if changes or touched or saved_custom_value:
        changes["updated_on"] = stamp
    if changes:
        # Keys come from the fixed issue policy field set, never from request parameters.
        columns = ",".join(f"{name}=?" for name in changes)
        saved = db.execute(f"""
            UPDATE issues SET {columns},lock_version=lock_version+1 WHERE id=? AND lock_version=?
        """, (*changes.values(), iid, issue["lock_version"]))
        if saved.rowcount != 1:
            raise ValueError("Issue changed during update")
    if "project_id" in changes:
        after_project_change(db, iid, issue["project_id"], project["id"], settings, stamp)
    save_fields(db, "Issue", iid, fields)
    field_files.bind(iid)
    move_subtasks(db, project["id"], subtasks, tree)
    if changes.keys() & {"start_date", "due_date"}:
        tree.schedule.successors(iid, values["start_date"], values["due_date"])
    tree.apply(iid, parents=(child.parent for child in reversed(subtasks)))
    _bind(db, access.uid, "Issue", iid, uploads)
    storage.remove(db, removals)
    journal = tree.journal_update(iid, values["assigned_to_id"], details, notes, private,
                                  later_removals=removed[1:])
    tree.journal_parents(iid)
    if settings.get("webhooks_enabled") == "1" and (changes or journal or entry):
        enqueue_issue(db, project, iid, journal=journal, event="issue.updated",
                      removal_callbacks=0 if changes else len(removed))
    tree.notify_rollups()
    if changes.keys() & {"status_id", "project_id"}:
        affected = {status["id"]} | {child.status for child in subtasks}
        if any(board_slots(db, project["id"], sid) < 0 for sid in affected):
            raise ValueError("Board capacity changed during issue update")
    return WriteResponse(204)


def _logs_time(attrs):
    # Numeric zero is present and must go through the configured zero-hour policy.
    for name in ("hours", "comments"):
        value = attrs.get(name)
        if value is not None and value is not False and str(value).strip():
            return True
    return False


def visible_source(db, caller, iid):
    issue = db.execute("""
        SELECT i.*,s.is_closed AS was_closed,s.default_done_ratio AS previous_ratio,
               coalesce(t.fields_bits,0) AS previous_bits
        FROM issues i JOIN issue_statuses s ON s.id=i.status_id JOIN trackers t ON t.id=i.tracker_id WHERE i.id=?
    """, (iid,)).fetchone()
    if not issue:
        raise ProjectNotFound
    pid = issue["project_id"]
    project = project_row(db, str(pid), caller)
    access = project_access(db, caller=caller, project_id=pid)
    _check_visible(db, access, issue)
    return project, access, issue


def update_issue(path, route, method, credential, query, headers, body, language, *,
                 files, allow_time=False, editor=False, session=None):
    if query or method not in ("PUT", "PATCH"):
        raise InvalidProjectQuery
    iid = identifier(route["id"])
    operation = WriteOperation.UPDATE_ISSUE_WITH_TIME if allow_time else WriteOperation.UPDATE_ISSUE
    with (FileChanges(path, files) as storage,
          editor_snapshot(path, credential, session, operation) as (db, caller)):
        project, access, issue = issue_source(db, caller, iid)
        attrs, time = decode_issue_update(headers, body)
        if time and not _logs_time(time):
            time = None
        if time and not allow_time:
            raise InvalidProjectQuery
        return apply_update(db, storage, caller, project, access, issue, attrs, language, route["format"],
                            editor=editor, files=files is not None, allow_time=allow_time, time=time)


def apply_update(db, storage, caller, project, access, issue, attrs, language, fmt, *,
                 editor, files=False, allow_time=False, time=None, bulk=False):
    """Validate before saving a single authorized issue in the caller's transaction."""
    iid = issue["id"]
    move_lock = attrs.get("lock_version", issue["lock_version"])
    if editor:
        if not can_edit(access, issue):
            raise ProjectUnavailable
        lock = attrs.get("lock_version")
        if type(lock) not in (int, str) or not re.fullmatch(r"[0-9]{1,19}", str(lock)):
            raise InvalidProjectQuery
        if int(lock) != issue["lock_version"]:
            return WriteResponse(409)
        source_access = access
        project, access, target, tracker, status, rules = editor_context(db, project, access, issue, attrs)
        if bulk and not editable(access, target):
            raise ProjectUnavailable
        if "custom_field_values" in attrs:
            controls = custom_controls(db, access, target, source_access, issue, rules, files=files and not bulk)
            check_custom(controls, attrs)
        check_submission(db, access, target, attrs, time, files, allow_time, rules)
    else:
        attrs = {key: "" if value == "none" else value for key, value in attrs.items()}
        project, access, target, tracker = destination(db, project, access, issue, attrs)
        attrs = _attributes(access, target, attrs)
        status, rules = _transition(db, access, target, attrs)
    pid, tid = target["project_id"], target["tracker_id"]
    original = (issue["project_id"], issue["tracker_id"])
    if (pid, status["id"]) != (issue["project_id"], issue["status_id"]):
        if board_slots(db, pid, status["id"]) < 1:
            return validation_errors(db, access.uid, language,
                                     [FieldError("status", "error_kanban_wip_limit_reached")], fmt)
    settings = _content_settings(db)
    settings.update(db.execute("""
        SELECT name,value FROM settings WHERE name IN
            ('issue_group_assignment','issue_done_ratio','close_duplicate_issues','cross_project_issue_relations',
             'cross_project_subtasks','parent_issue_dates','parent_issue_priority','parent_issue_done_ratio')
    """))
    now = datetime.now(UTC)
    today = local_day(db, access.uid, now)
    errors = []
    protect_derived_fields(attrs, issue, settings)
    values = values_for(db, project, access, attrs, tracker, status, rules, today, settings, errors, current=target)
    tree = IssueTree(db, access, settings, now, issue)
    values.update(project_id=pid, tracker_id=tid, status_id=status["id"],
                  parent_id=tree.select(attrs, pid, tracker, status, rules, errors))
    tree.check_start(values["start_date"], errors)
    field_files = FieldFiles(db, storage, access.uid, settings, "Issue")
    fields = prepare_fields(db, "Issue", pid, iid, attrs, access.roles[pid], caller.admin, today, errors,
                            tracker=tid, rules=rules, moved_from=original if original != (pid, tid) else None,
                            field_files=None if bulk else field_files)
    uploads = _uploads(db, access.uid, attrs.get("uploads", []), settings, errors)
    _check_reopening(db, issue, values, status, errors)
    lock = str(move_lock if original != (pid, tid) else attrs.get("lock_version", issue["lock_version"]))
    if not re.fullmatch(r"[0-9]{1,19}", lock):
        raise InvalidProjectQuery
    entry = time_files = None
    if time:
        time_files = FieldFiles(db, storage, access.uid, settings, "TimeEntry", uploads=field_files.uploads)
        entry = prepare_issue_time(db, access, issue, values, status, time, now, errors, time_files)
    if int(lock) == issue["lock_version"]:
        field_files.verify(uploads, errors)
    if errors or int(lock) != issue["lock_version"]:
        return validation_errors(db, access.uid, language, errors, fmt)
    tree.validate(values)
    closures = duplicate_closures(db, issue, pid, status, settings, errors)
    if errors:
        return validation_errors(db, access.uid, language, errors, fmt)
    subtasks = prepare_subtasks(db, project, access, issue, status, today, settings, language, errors)
    if errors:
        return validation_errors(db, access.uid, language, errors, fmt)
    return _save(db, storage, project, access, issue, attrs, values, fields, tracker, status, uploads,
                 settings, tree, subtasks, closures, entry, field_files, time_files)
