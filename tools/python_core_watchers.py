# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated watcher changes on existing Redmine issues."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import parse_qsl
from xml.etree import ElementTree

from python_core_auth import Caller, authenticated_snapshot
from python_core_issues import access_for_projects
from python_core_projects import InvalidProjectQuery, project_visibility
from python_core_users import principal_visible

WATCHER_PATH = re.compile(r"/issues/(?P<issue>[1-9][0-9]{0,18})/watchers(?:/(?P<user>[1-9][0-9]{0,18}))?\.(json|xml)")
MAX_BODY = 8192
MAX_USERS = 100


def _identifier(value) -> int:
    if isinstance(value, str) and re.fullmatch("[1-9][0-9]{0,18}", value):
        value = int(value)
    if type(value) is not int or not 0 < value < 2**63:
        raise InvalidProjectQuery
    return value


def _single_field(pairs):
    if len(pairs) != 1:
        raise InvalidProjectQuery
    return dict(pairs)


def _json_ids(text: str) -> list:
    data = json.loads(text, object_pairs_hook=_single_field)
    if isinstance(data, dict) and "user_id" in data:
        return [data["user_id"]]
    watcher = data.get("watcher") if isinstance(data, dict) else None
    if isinstance(watcher, dict):
        if "user_id" in watcher:
            return [watcher["user_id"]]
        if isinstance(watcher.get("user_ids"), list):
            return watcher["user_ids"]
    raise InvalidProjectQuery


def _xml_ids(text: str) -> list:
    if "<!" in text or "\x00" in text:
        raise InvalidProjectQuery
    root = ElementTree.fromstring(text)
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


def _form_ids(text: str) -> list:
    pairs = parse_qsl(text, keep_blank_values=True, strict_parsing=True, max_num_fields=MAX_USERS)
    if len(pairs) == 1 and pairs[0][0] in ("user_id", "watcher[user_id]"):
        return [pairs[0][1]]
    if any(name != "watcher[user_ids][]" for name, _ in pairs):
        raise InvalidProjectQuery
    return [value for _, value in pairs]


def _targets(headers: list, body: bytes) -> list[int]:
    types = [v.lower() for k, v in headers if k == b"content-type"]
    if len(types) != 1:
        raise InvalidProjectQuery
    media, _, charset = types[0].partition(b";")
    if charset.strip() not in (b"", b"charset=utf-8"):
        raise InvalidProjectQuery
    parser = {b"application/json": _json_ids, b"application/xml": _xml_ids,
              b"text/xml": _xml_ids, b"application/x-www-form-urlencoded": _form_ids}.get(media.strip())
    if not parser:
        raise InvalidProjectQuery
    try:
        values = parser(body.decode("utf-8"))
    except (ValueError, RecursionError, ElementTree.ParseError) as exc:
        raise InvalidProjectQuery from exc
    if not 1 <= len(values) <= MAX_USERS:
        raise InvalidProjectQuery
    return list(dict.fromkeys(map(_identifier, values)))


def _visible(db: sqlite3.Connection, issue: int, caller: Caller, permission: str | None = None) -> bool:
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


def _eligible(db: sqlite3.Connection, issue: int, caller: Caller, uid: int) -> bool:
    user = db.execute("""
        SELECT id, type, admin FROM users WHERE id=? AND status=1 AND type IN ('User','Group')
    """, (uid,)).fetchone()
    return bool(user and principal_visible(db, uid, caller)
                and (user["type"] == "Group" or _visible(db, issue, Caller(user, None))))


def change_watchers(path: Path, match: re.Match, credential: tuple[bytes, bytes], headers: list, body: bytes) -> int:
    issue = _identifier(match["issue"])
    remove = match["user"] is not None
    targets = [_identifier(match["user"])] if remove else _targets(headers, body)
    action = sqlite3.SQLITE_DELETE if remove else sqlite3.SQLITE_INSERT
    permission = "delete_issue_watchers" if remove else "add_issue_watchers"
    with authenticated_snapshot(path, credential, watcher_action=action) as (db, caller):
        # Return denials before any change so a valid API key still records its use.
        if not _visible(db, issue, caller, permission):
            return 403
        if remove:
            uid = targets[0]
            if not db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
                return 404
            db.execute("DELETE FROM watchers WHERE watchable_type='Issue' AND watchable_id=? AND user_id=?",
                       (issue, uid))
        else:
            for uid in targets:
                if _eligible(db, issue, caller, uid):
                    # Rails checks uniqueness in the model. BEGIN IMMEDIATE serializes the check and insert.
                    db.execute("""
                        INSERT INTO watchers(watchable_type, watchable_id, user_id)
                        SELECT 'Issue', ?, ? WHERE NOT EXISTS (
                            SELECT 1 FROM watchers WHERE watchable_type='Issue' AND watchable_id=? AND user_id=?)
                    """, (issue, uid, issue, uid))
    return 204
