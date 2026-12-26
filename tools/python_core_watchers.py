# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated watcher changes on existing Redmine issues."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from python_catalog import WriteOperation
from python_core_auth import Caller, authenticated_snapshot
from python_core_issues import access_for_projects
from python_core_projects import InvalidProjectQuery, project_visibility
from python_core_users import principal_visible
from python_core_writes import decode_body, identifier

WATCHER_PATH = re.compile(r"/issues/(?P<issue>[1-9][0-9]{0,18})/watchers(?:/(?P<user>[1-9][0-9]{0,18}))?\.(json|xml)")
MAX_USERS = 100


def _json_ids(data) -> list:
    if not isinstance(data, dict) or len(data) != 1:
        raise InvalidProjectQuery
    if "user_id" in data:
        return [data["user_id"]]
    watcher = data.get("watcher")
    if isinstance(watcher, dict) and len(watcher) == 1:
        if "user_id" in watcher:
            return [watcher["user_id"]]
        if isinstance(watcher.get("user_ids"), list):
            return watcher["user_ids"]
    raise InvalidProjectQuery


def _xml_ids(root) -> list:
    if root.tag != "watcher" or root.attrib or len(root) != 1 or (root.text or "").strip():
        raise InvalidProjectQuery
    field = root[0]
    if (field.tail or "").strip():
        raise InvalidProjectQuery
    nodes = [field]
    if field.tag == "user_ids":
        if field.attrib != {"type": "array"} or (field.text or "").strip():
            raise InvalidProjectQuery
        nodes = list(field)
    if any(n.tag != "user_id" or n.attrib or len(n) or (n.tail or "").strip() for n in nodes):
        raise InvalidProjectQuery
    return [n.text for n in nodes]


def _form_ids(pairs) -> list:
    if len(pairs) == 1 and pairs[0][0] in ("user_id", "watcher[user_id]"):
        return [pairs[0][1]]
    if any(name != "watcher[user_ids][]" for name, _ in pairs):
        raise InvalidProjectQuery
    return [value for _, value in pairs]


def _targets(headers: list, body: bytes) -> list[int]:
    values = decode_body(headers, body, json_fields=_json_ids, xml_fields=_xml_ids, form_fields=_form_ids)
    if not 1 <= len(values) <= MAX_USERS:
        raise InvalidProjectQuery
    return list(dict.fromkeys(map(identifier, values)))


def watcher_visible(db: sqlite3.Connection, issue: int, caller: Caller, permission: str | None = None) -> bool:
    visible, args = project_visibility("p", caller, permission=None)
    project = db.execute(f"""
        SELECT p.id FROM issues i JOIN projects p ON p.id=i.project_id
        WHERE i.id=? AND p.status=1 AND {visible} AND EXISTS (
            SELECT 1 FROM enabled_modules WHERE project_id=p.id AND name='issue_tracking')
    """, (issue, *args)).fetchone()
    if project is None:
        return False
    pid = project["id"]
    access = access_for_projects(db, [pid], caller, issue_projects={pid}, time_projects=set())
    if permission and not access.permits(pid, permission):
        return False
    condition, args = access.visible()
    return db.execute(f"SELECT 1 FROM issues i WHERE i.id=? AND {condition}", (issue, *args)).fetchone() is not None


def eligible_watcher(db: sqlite3.Connection, issue: int, caller: Caller, uid: int) -> bool:
    user = db.execute("""
        SELECT id, type, admin FROM users WHERE id=? AND status=1 AND type IN ('User','Group')
    """, (uid,)).fetchone()
    return bool(user and principal_visible(db, uid, caller)
                and (user["type"] == "Group" or watcher_visible(db, issue, Caller(user, None))))


def insert_watcher(db: sqlite3.Connection, issue: int, uid: int) -> None:
    # Rails checks uniqueness in the model. BEGIN IMMEDIATE serializes the check and insert.
    db.execute("""
        INSERT INTO watchers(watchable_type, watchable_id, user_id)
        SELECT 'Issue', ?, ? WHERE NOT EXISTS (
            SELECT 1 FROM watchers WHERE watchable_type='Issue' AND watchable_id=? AND user_id=?)
    """, (issue, uid, issue, uid))


def remove_watcher(db: sqlite3.Connection, issue: int, uid: int) -> None:
    db.execute("DELETE FROM watchers WHERE watchable_type='Issue' AND watchable_id=? AND user_id=?",
               (issue, uid))


def change_watchers(path: Path, match: re.Match, credential: tuple[bytes, bytes], headers: list, body: bytes) -> int:
    issue = identifier(match["issue"])
    remove = match["user"] is not None
    targets = [identifier(match["user"])] if remove else _targets(headers, body)
    action = WriteOperation.REMOVE_WATCHER if remove else WriteOperation.ADD_WATCHER
    permission = "delete_issue_watchers" if remove else "add_issue_watchers"
    with authenticated_snapshot(path, credential, operation=action) as (db, caller):
        # Return denials before any change so a valid API key still records its use.
        if not watcher_visible(db, issue, caller, permission):
            return 403
        if remove:
            uid = targets[0]
            if not db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
                return 404
            remove_watcher(db, issue, uid)
        else:
            for uid in targets:
                if eligible_watcher(db, issue, caller, uid):
                    insert_watcher(db, issue, uid)
    return 204
