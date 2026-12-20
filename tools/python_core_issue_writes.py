# SPDX-License-Identifier: GPL-2.0-or-later
"""Create standalone Redmine issues inside the authenticated SQLite transaction."""

from datetime import UTC, datetime
import re

from python_catalog import WriteOperation, document
from python_core_auth import Caller, authenticated_snapshot
from python_core_content_writes import _authorize, _bind, _content_settings, _uploads
from python_core_issue_includes import issue_includes
from python_core_issue_mail import enqueue as enqueue_mail, mail_enabled
from python_core_issue_policy import values_for, workflow
from python_core_issues import access_for_projects, issue_item
from python_core_journals import _auto_watch
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, global_permission, query_parameters,
)
from python_core_storage import FileChanges
from python_core_time_policy import local_day
from python_core_watchers import MAX_USERS, _eligible, insert_watcher
from python_core_webhooks import enqueue_issue
from python_core_write_fields import decode_record, prepare_fields, save_fields
from python_core_writes import FieldError, WriteResponse, identifier, validation_errors


def _over_limit(db, pid, status, *, new_slots):
    row = db.execute("""
        SELECT maximum_issues FROM issue_board_limits WHERE project_id=? AND issue_status_id=?
    """, (pid, status)).fetchone()
    if not row:
        return False
    if type(row[0]) is not int or not 1 <= row[0] <= 10000:
        raise ValueError("Invalid board limit")
    # BEGIN IMMEDIATE serializes writers. Private issues consume capacity as well.
    occupied = db.execute("""
        SELECT count(*) FROM (SELECT id FROM issues WHERE project_id=? AND status_id=? LIMIT ?)
    """, (pid, status, row[0] + 1)).fetchone()[0]
    return occupied + new_slots > row[0]


def _watchers(db, access, pid, iid, assigned, requested):
    if access.permits(pid, "add_issue_watchers"):
        if not isinstance(requested, list) or len(requested) > MAX_USERS:
            raise InvalidProjectQuery
        for uid in dict.fromkeys(identifier(v) for v in requested if v not in ("", None)):
            if _eligible(db, iid, access.caller, uid):
                insert_watcher(db, iid, uid)
    auto_watchers(db, access.uid, iid, assigned, "issue_created")


def auto_watchers(db, actor, iid, assigned, action):
    for uid, event in ((actor, action), (assigned, "issue_assigned_to_me")):
        if not uid or db.execute("""
            SELECT 1 FROM watchers WHERE watchable_type='Issue' AND watchable_id=?
            AND user_id IN (SELECT group_id FROM groups_users WHERE user_id=?)
        """, (iid, uid)).fetchone():
            continue
        user = db.execute("SELECT id,admin FROM users WHERE type='User' AND status=1 AND id=?", (uid,)).fetchone()
        if user:
            _auto_watch(db, iid, Caller(user, None), event)


def _insert(db, pid, uid, tracker, status, values, now):
    stamp = now.strftime("%Y-%m-%d %H:%M:%S.%f")
    iid = db.execute("""
        INSERT INTO issues(project_id,tracker_id,status_id,author_id,subject,description,priority_id,
            assigned_to_id,category_id,fixed_version_id,start_date,due_date,estimated_hours,done_ratio,
            is_private,lft,rgt,lock_version,created_on,updated_on,closed_on)
        VALUES(:pid,:tracker,:status,:uid,:subject,:description,:priority_id,:assigned_to_id,:category_id,
            :fixed_version_id,:start_date,:due_date,:estimated_hours,:done_ratio,:is_private,1,2,1,:stamp,:stamp,:closed)
    """, dict(values, pid=pid, uid=uid, tracker=tracker["id"], status=status["id"], stamp=stamp,
              closed=stamp if status["is_closed"] else None)).lastrowid
    db.execute("UPDATE issues SET root_id=? WHERE id=?", (iid, iid))
    return iid


def create_issue(path, route, method, credential, query, headers, body, language, *, files, host, thumbnails):
    params = query_parameters(query, {"project_id", "include"})
    requested = issue_includes(params.get("include", ""), True)
    if method != "POST" or requested - {"watchers", "attachments"}:
        raise InvalidProjectQuery
    attrs = decode_record("issue", headers, body)
    if attrs.get("parent_issue_id") or attrs.get("notes") or attrs.get("copy_from"):
        raise InvalidProjectQuery
    keys = [str(v) for v in (route["key"], params.get("project_id"), attrs.get("project_id")) if v is not None]
    if keys and (len(set(keys)) != 1 or not re.fullmatch("[a-zA-Z0-9_-]{1,100}", keys[0])):
        raise InvalidProjectQuery
    fmt = route["format"]
    origin = "https://" + host.decode("ascii")
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=WriteOperation.CREATE_ISSUE) as (db, caller)):
        try:
            if not keys:
                raise ProjectNotFound
            project, roles = _authorize(db, caller, keys[0], "issue_tracking", "add_issues")
        except ProjectNotFound:
            if route["key"] or "project_id" in params:
                raise
            if not global_permission(db, caller, "add_issues"):
                raise ProjectUnavailable from None
            errors = [FieldError(name, "blank") for name in ("project", "tracker", "status")]
            if not attrs.get("subject"):
                errors.insert(0, FieldError("subject", "blank"))
            return validation_errors(db, caller.user["id"], language, errors, fmt)
        pid = project["id"]
        hours = db.execute("SELECT 1 FROM enabled_modules WHERE project_id=? AND name='time_tracking'", (pid,))
        access = access_for_projects(db, [pid], caller, issue_projects={pid},
                                     time_projects={pid} if hours.fetchone() else set())
        tracker, status, rules = workflow(db, access, pid, attrs)
        if not tracker or not status:
            raise ProjectUnavailable
        uid = access.uid
        if _over_limit(db, pid, status["id"], new_slots=1):
            return validation_errors(db, uid, language, [FieldError("status", "error_kanban_wip_limit_reached")], fmt)
        settings = _content_settings(db)
        settings.update(db.execute("""
            SELECT name,value FROM settings WHERE name IN ('default_issue_start_date_to_creation_date',
                'default_issue_due_date_offset','issue_group_assignment','issue_done_ratio')
        """))
        now = datetime.now(UTC)
        today = local_day(db, uid, now)
        errors = []
        values = values_for(db, project, access, attrs, tracker, status, rules, today, settings, errors)
        fields = prepare_fields(db, "Issue", pid, None, attrs, roles, caller.admin, today, errors,
                                tracker=tracker["id"], rules=rules)
        uploads = _uploads(db, uid, attrs.get("uploads", []), settings, errors)
        if errors:
            return validation_errors(db, uid, language, errors, fmt)
        if uploads:
            storage.inventory(db, uploads)
        iid = _insert(db, pid, uid, tracker, status, values, now)
        save_fields(db, "Issue", iid, fields)
        _bind(db, uid, "Issue", iid, uploads)
        _watchers(db, access, pid, iid, values["assigned_to_id"], attrs.get("watcher_user_ids", []))
        if mail_enabled(db):
            enqueue_mail(db, iid, caller)
        if settings.get("webhooks_enabled") == "1":
            enqueue_issue(db, project, iid)
        if _over_limit(db, pid, status["id"], new_slots=0):
            raise ValueError("Board capacity changed during issue creation")
        item = issue_item(db, iid, access, language=language, requested=requested, origin=origin, thumbnails=thumbnails)
        return WriteResponse(201, document("issue", item, fmt), f"{origin}/issues/{iid}".encode())
