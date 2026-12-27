# SPDX-License-Identifier: GPL-2.0-or-later
"""Transactional group administration for the standalone API."""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from python_catalog import MAX_ROWS, WriteOperation, document
from python_core_auth import authenticated_snapshot
from python_core_groups import GROUP_TYPES, group_items
from python_core_membership_writes import GRANTS, GrantChanges, bounded_rows
from python_core_projects import InvalidProjectQuery, ProjectNotFound
from python_core_storage import FileChanges
from python_core_time_policy import local_day
from python_core_write_fields import decode_record, delete_fields, prepare_fields, save_fields, user_array
from python_core_writes import (
    MAX_BODY, FieldError, WriteResponse, decode_body, identifier, validation_errors,
)
from python_tracker_xml_route import _text

GROUP_USERS_PATH = re.compile(r"/groups/(?P<id>[0-9]{1,19})/users(?:/(?P<user>[0-9]{1,19}))?\.(?P<format>json|xml)")
OPERATIONS = {
    "POST": WriteOperation.CREATE_GROUP,
    "PUT": WriteOperation.UPDATE_GROUP,
    "PATCH": WriteOperation.UPDATE_GROUP,
    "DELETE": WriteOperation.DELETE_GROUP,
}
USER_OPERATIONS = {"POST": WriteOperation.ADD_GROUP_USERS, "DELETE": WriteOperation.REMOVE_GROUP_USERS}
ATTRIBUTES = {"name", "twofa_required", "user_ids", "custom_fields", "custom_field_values"}


def _ids(values):
    if not isinstance(values, list) or len(values) > MAX_ROWS:
        raise InvalidProjectQuery
    return list(dict.fromkeys(identifier(v) for v in values if v != ""))


def _json_users(data):
    if isinstance(data, dict):
        if set(data) == {"user_id"}:
            return _ids([data["user_id"]])
        if set(data) == {"user_ids"}:
            return _ids(data["user_ids"])
    raise InvalidProjectQuery


def _xml_users(root):
    if root.tag == "user_ids":
        return _ids(user_array(root))
    if root.tag == "user_id" and not len(root) and root.attrib in ({}, {"type": "integer"}):
        return _ids([root.text])
    raise InvalidProjectQuery


def _form_users(pairs):
    if len(pairs) == 1 and pairs[0][0] == "user_id":
        return _ids([pairs[0][1]])
    if not all(name == "user_ids[]" for name, _ in pairs):
        raise InvalidProjectQuery
    return _ids([value for _, value in pairs])


def _user_request(route, method, query, headers, body):
    if route["user"]:
        if query or body:
            raise InvalidProjectQuery
        return [identifier(route["user"])]
    if query:
        if body or method != "DELETE" or len(query) > MAX_BODY:
            raise InvalidProjectQuery
        headers, body = [(b"content-type", b"application/x-www-form-urlencoded")], query
    if not body:
        raise InvalidProjectQuery
    return decode_body(headers, body, json_fields=_json_users, xml_fields=_xml_users, form_fields=_form_users)


def _requested_users(db, gid, ids):
    """Resolve only requested principals, even when a group has thousands of users."""
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    return dict(db.execute(f"""
        SELECT u.id,gu.user_id IS NOT NULL FROM users u
        LEFT JOIN groups_users gu ON gu.user_id=u.id AND gu.group_id=?
        WHERE u.type='User' AND u.id IN ({marks}) ORDER BY u.id
    """, (gid, *ids)))


def _change_users(db, gid, additions, removals):
    if not additions and not removals:
        return
    grants = GrantChanges(db)
    roles = bounded_rows(db, """
        SELECT mr.id,p.id AS project_id,r.id AS role_id FROM members m
        JOIN member_roles mr ON mr.member_id=m.id
        LEFT JOIN projects p ON p.id=m.project_id LEFT JOIN roles r ON r.id=mr.role_id AND r.builtin=0
        WHERE m.user_id=? ORDER BY m.id,mr.id
    """, (gid,))
    origins = {r["id"]: (r["project_id"], r["role_id"]) for r in roles}
    if any(None in origin for origin in origins.values()):
        raise ValueError("Missing group project or role")
    for uid in removals:
        # Remove only grants inherited from this group. Direct assignments and
        # grants from other groups can have exactly the same role ID.
        sources = bounded_rows(db, GRANTS + """
            JOIN member_roles source ON source.id=mr.inherited_from
            JOIN members gm ON gm.id=source.member_id
            WHERE gm.user_id=? AND m.user_id=?
        """, (gid, uid), grants.remaining)
        for row in sources:
            if row["kind"] != "User" or origins.get(row["inherited_from"]) != (row["project_id"], row["role_id"]):
                raise ValueError("Inconsistent group grant")
        grants.remove(sources)
        db.execute("DELETE FROM groups_users WHERE group_id=? AND user_id=?", (gid, uid))
    # Group#user_added includes grants already inherited by the group.
    for uid in additions:
        db.execute("INSERT INTO groups_users(group_id,user_id) VALUES(?,?)", (gid, uid))
        for origin, (pid, role) in origins.items():
            grants.add(pid, uid, role, inherited_from=origin)


def _change_links(db, gid, method, ids, uid, language, fmt):
    requested = _requested_users(db, gid, ids)
    if method == "POST":
        new = [user for user, linked in requested.items() if not linked]
        if not new:
            return validation_errors(db, uid, language, [FieldError("user", "invalid")], fmt)
        _change_users(db, gid, new, [])
    else:
        removed = [user for user, linked in requested.items() if linked]
        if not removed:
            return WriteResponse(404)
        _change_users(db, gid, [], removed)
    return WriteResponse(204)


def _delete(db, gid, storage):
    # Keep group links intact until inherited role checks are complete.
    roots = bounded_rows(db, GRANTS + " WHERE m.user_id=? AND mr.inherited_from IS NULL", (gid,))
    GrantChanges(db).remove(roots)
    if db.execute("SELECT 1 FROM members m JOIN member_roles mr ON mr.member_id=m.id WHERE m.user_id=?",
                  (gid,)).fetchone():
        raise ValueError("Unresolved inherited group role")
    db.execute("DELETE FROM members WHERE user_id=?", (gid,))
    db.execute("UPDATE projects SET default_assigned_to_id=NULL WHERE default_assigned_to_id=?", (gid,))
    db.execute("UPDATE issue_categories SET assigned_to_id=NULL WHERE assigned_to_id=?", (gid,))
    db.execute("UPDATE issues SET assigned_to_id=NULL WHERE assigned_to_id=?", (gid,))
    db.execute("DELETE FROM watchers WHERE user_id=?", (gid,))
    db.execute("DELETE FROM groups_users WHERE group_id=?", (gid,))
    delete_fields(db, "Group", gid, storage)
    if db.execute("DELETE FROM users WHERE id=? AND type='Group'", (gid,)).rowcount != 1:
        raise ValueError("Incomplete owner deletion")


def _required(value):
    if type(value) in (bool, int) and value in (0, 1):
        return int(value)
    if value in ("true", "1", "on"):
        return 1
    if value in ("false", "0", "off"):
        return 0
    if value in ("", None):
        return None
    raise InvalidProjectQuery


def save_group(db, caller, group, attrs):
    gid = group["id"] if group else None
    name = attrs.get("name", group["lastname"] if group else None)
    try:
        name = _text(name)
    except ValueError as exc:
        raise InvalidProjectQuery from exc
    required = _required(attrs.get("twofa_required", group["twofa_required"] if group else False))
    users = _ids(attrs["user_ids"]) if "user_ids" in attrs else None
    if users and set(users) != _requested_users(db, gid, users).keys():
        raise ProjectNotFound
    errors = []
    if not name or not name.strip():
        errors.append(FieldError("name", "blank"))
    if db.execute("""
        SELECT 1 FROM users WHERE type IN ('Group','GroupAnonymous','GroupNonMember')
        AND lower(lastname)=lower(?) AND (? IS NULL OR id<>?)
    """, (name, gid, gid)).fetchone():
        errors.append(FieldError("name", "taken"))
    if name and len(name) > 255:
        errors.append(FieldError("name", "too_long", 255))
    uid = caller.user["id"]
    today = local_day(db, uid, datetime.now(UTC))
    fields = prepare_fields(db, "Group", None, gid, attrs, [], True, today, errors)
    if errors:
        return gid, errors
    if required is not None:
        required = bool(required)
    if group:
        if (name, required) != (group["lastname"], group["twofa_required"]):
            db.execute("""
                UPDATE users SET lastname=?,twofa_required=?,updated_on=CURRENT_TIMESTAMP WHERE id=? AND type='Group'
            """, (name, required, gid))
    else:
        gid = db.execute("""
            INSERT INTO users(type,lastname,status,admin,twofa_required,created_on,updated_on)
            VALUES('Group',?,1,FALSE,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)
        """, (name, required)).lastrowid
    save_fields(db, "Group", gid, fields)
    if users is not None:
        current = {r[0] for r in bounded_rows(db, "SELECT user_id FROM groups_users WHERE group_id=?", (gid,))}
        _change_users(db, gid, [user for user in users if user not in current], current.difference(users))
    return gid, []


def _save(db, caller, group, attrs, language, fmt, host):
    try:
        gid, errors = save_group(db, caller, group, attrs)
    except ProjectNotFound:
        return WriteResponse(404)
    if errors:
        return validation_errors(db, caller.uid, language, errors, fmt)
    if group:
        return WriteResponse(204)
    item, = group_items(db, gid, False, caller)
    return WriteResponse(201, document("group", item, fmt), b"https://" + host + f"/groups/{gid}".encode())


def change_group(path: Path, route: re.Match, method: str, credential: tuple[bytes, bytes],
                 query: bytes, headers: list, body: bytes, language: bytes, *, host: bytes, files=None) -> WriteResponse:
    links = route.re is GROUP_USERS_PATH
    if links:
        ids = _user_request(route, method, query, headers, body)
    else:
        if query or method == "DELETE" and body:
            raise InvalidProjectQuery
        attrs = decode_record("group", headers, body)
        if attrs.keys() - ATTRIBUTES:
            raise InvalidProjectQuery
    operation = (USER_OPERATIONS if links else OPERATIONS)[method]
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=operation) as (db, caller)):
        if not caller.admin:
            return WriteResponse(403)
        group = None
        if route["id"]:
            gid = identifier(route["id"])
            group = db.execute("SELECT id,type,lastname,twofa_required FROM users WHERE id=?", (gid,)).fetchone()
            if not group or group["type"] not in GROUP_TYPES:
                raise ProjectNotFound
            if group["type"] != "Group":
                return WriteResponse(403 if links else 204)
        if links:
            return _change_links(db, gid, method, ids, caller.user["id"], language, route["format"])
        if method == "DELETE":
            _delete(db, gid, storage)
            return WriteResponse(204)
        return _save(db, caller, group, attrs, language, route["format"], host)
