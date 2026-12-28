# SPDX-License-Identifier: GPL-2.0-or-later
"""Apply Redmine membership and role inheritance changes in one transaction."""

from __future__ import annotations

import re
import sqlite3
from hashlib import sha256
from pathlib import Path

from python_catalog import MAX_ROWS, MAX_VALUES, WriteOperation, _boolean, _identity, document
from python_core_auth import authenticated_snapshot
from python_core_memberships import PRINCIPALS, membership_items
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, permissions_for, project_row,
)
from python_core_writes import FieldError, WriteResponse, decode_body, identifier, unique_fields, validation_errors

OPERATIONS = {
    "POST": WriteOperation.CREATE_MEMBERSHIP,
    "PUT": WriteOperation.UPDATE_MEMBERSHIP,
    "PATCH": WriteOperation.UPDATE_MEMBERSHIP,
    "DELETE": WriteOperation.DELETE_MEMBERSHIP,
}


def _json(data):
    if not isinstance(data, dict) or set(data) != {"membership"} or not isinstance(data["membership"], dict):
        raise InvalidProjectQuery
    return data["membership"]


def _scalar(node):
    if len(node) or (node.tail or "").strip() or node.attrib not in ({}, {"type": "integer"}):
        raise InvalidProjectQuery
    return node.text or ""


def _xml(root):
    if root.tag != "membership" or root.attrib or (root.text or "").strip():
        raise InvalidProjectQuery
    pairs = []
    for node in root:
        if node.tag == "user_id":
            value = _scalar(node)
        elif (node.tag in ("role_ids", "user_ids") and node.attrib == {"type": "array"}
              and not (node.text or "").strip() and not (node.tail or "").strip()
              and all(child.tag in (node.tag[:-1], "id") for child in node)):
            value = [_scalar(child) for child in node]
        else:
            raise InvalidProjectQuery
        pairs.append((node.tag, value))
    return unique_fields(pairs)


def _form(pairs):
    result = {}
    for key, value in pairs:
        if key == "membership[user_id]" and "user_id" not in result:
            result["user_id"] = value
        elif match := re.fullmatch(r"membership\[(role_ids|user_ids)\]\[\]", key):
            result.setdefault(match[1], []).append(value)
        else:
            raise InvalidProjectQuery
    return result


def _parameters(method, headers, body):
    if method == "DELETE":
        if body:
            raise InvalidProjectQuery
        return [], []
    attrs = decode_body(headers, body, json_fields=_json, xml_fields=_xml, form_fields=_form)
    if attrs.keys() - {"role_ids", "user_id", "user_ids"} or "user_ids" in attrs and "user_id" in attrs:
        raise InvalidProjectQuery
    roles = attrs.get("role_ids", [])
    users = attrs.get("user_ids", [attrs.get("user_id")])
    if not isinstance(roles, list) or not isinstance(users, list) or max(len(roles), len(users)) > MAX_ROWS:
        raise InvalidProjectQuery
    if method != "POST" and ("role_ids" not in attrs or "user_ids" in attrs):
        raise InvalidProjectQuery
    ids = [identifier(v) for v in roles if v not in ("", None, "0") and not (type(v) is int and v == 0)]
    return [identifier(v) if v not in (None, "") else None for v in users or [None]], list(dict.fromkeys(ids))


def bounded_rows(db, sql, args, limit=MAX_VALUES):
    rows = db.execute(sql + " LIMIT ?", (*args, limit + 1)).fetchall()
    if len(rows) > limit:
        raise ValueError("Membership operation exceeds row limit")
    return rows


def assignment_revision(db, revision):
    """Expire open browser assignments when a role's effective permissions change."""
    digest = sha256(revision.encode())
    for sql in (
        """SELECT id,builtin,name,assignable,permissions,settings,issues_visibility,
                  users_visibility,time_entries_visibility,all_roles_managed FROM roles ORDER BY id""",
        "SELECT role_id,managed_role_id FROM roles_managed_roles ORDER BY role_id,managed_role_id",
    ):
        for row in bounded_rows(db, sql, ()):
            digest.update(repr(tuple(row)).encode())
    return digest.hexdigest()


def _editable(db, caller, project):
    if project["status"] != 1 or not caller.permits_scope("manage_members"):
        raise ProjectUnavailable
    sql = "SELECT id FROM roles WHERE builtin=0"
    args = ()
    if not caller.admin:
        rows = bounded_rows(db, """
            SELECT DISTINCT r.id,r.permissions,r.all_roles_managed FROM members m
            JOIN member_roles mr ON mr.member_id=m.id JOIN roles r ON r.id=mr.role_id
            WHERE m.project_id=? AND m.user_id=? AND r.builtin=0
        """, (project["id"], caller.user["id"]), MAX_ROWS)
        managers = [r for r in rows if "manage_members" in permissions_for([r])]
        if not managers:
            raise ProjectUnavailable
        if not any(_boolean(r["all_roles_managed"]) for r in managers):
            args = tuple(r["id"] for r in managers)
            marks = ",".join("?" for _ in args)
            sql += f" AND id IN (SELECT managed_role_id FROM roles_managed_roles WHERE role_id IN ({marks}))"
    return {row[0] for row in bounded_rows(db, sql, args)}


def _member(db, pid, uid):
    row = db.execute("SELECT id FROM members WHERE project_id=? AND user_id=?", (pid, uid)).fetchone()
    return row[0] if row else None


def _validate_batch(db, pid, users, roles):
    occupied = set()
    for uid in users:
        errors = []
        principal = db.execute("SELECT type FROM users WHERE id=?", (uid,)).fetchone()
        if not principal or principal[0] not in PRINCIPALS:
            errors.append(FieldError("principal", "blank"))
        elif uid in occupied or _member(db, pid, uid):
            errors.append(FieldError("user", "taken"))
        if not roles:
            errors.append(FieldError("role", "empty"))
        if errors:
            return errors
        occupied.add(uid)
        if principal[0] == "Group":
            # A group earlier in the batch can create a later user's membership.
            occupied.update(r[0] for r in bounded_rows(db, "SELECT user_id FROM groups_users WHERE group_id=?", (uid,)))
            if len(occupied) > MAX_VALUES:
                raise ValueError("Too many group members")
    return []


class GrantChanges:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.remaining = MAX_VALUES

    def add(self, pid, uid, role, *, inherited_from=None):
        # Match MemberRole callbacks in depth-first order. Only a direct group
        # grant expands users. Each user's grant reaches subprojects separately.
        stack = [(pid, uid, inherited_from)]
        while stack:
            project, principal, origin = stack.pop()
            self.remaining -= 1
            if self.remaining < 0:
                raise ValueError("Too many inherited grants")
            mid = _member(self.db, project, principal)
            if mid is None:
                mid = self.db.execute(
                    "INSERT INTO members(project_id,user_id,created_on) VALUES(?,?,CURRENT_TIMESTAMP)",
                    (project, principal),
                ).lastrowid
            grant = self.db.execute(
                "INSERT INTO member_roles(member_id,role_id,inherited_from) VALUES(?,?,?)", (mid, role, origin),
            ).lastrowid
            children = bounded_rows(self.db, """
                SELECT id FROM projects WHERE parent_id=? AND inherit_members=TRUE ORDER BY lft
            """, (project,), self.remaining - len(stack))
            stack.extend((r[0], principal, grant) for r in reversed(children))
            if origin is None and self.db.execute(
                "SELECT 1 FROM users WHERE id=? AND type='Group'", (principal,),
            ).fetchone():
                users = bounded_rows(self.db, """
                    SELECT gu.user_id,u.type FROM groups_users gu LEFT JOIN users u ON u.id=gu.user_id
                    WHERE gu.group_id=? ORDER BY gu.user_id
                """, (principal,), self.remaining - len(stack))
                if any(r["type"] != "User" for r in users):
                    raise ValueError("Invalid group membership")
                stack.extend((project, r[0], grant) for r in reversed(users))

    def remove(self, grants):
        stack = list(grants)
        while stack:
            row = stack.pop()
            self.remaining -= 1
            if self.remaining < len(stack):
                raise ValueError("Too many grant removals")
            mid, pid, uid = row["member_id"], row["project_id"], row["user_id"]
            children = bounded_rows(self.db, GRANTS + " WHERE mr.inherited_from=?", (row["id"],),
                                self.remaining - len(stack))
            for child in children:
                # Group#user_added also grants roles from inherited groups to later joiners.
                group = (row["kind"] == "Group" and child["project_id"] == pid and child["kind"] == "User"
                         and self.db.execute("SELECT 1 FROM groups_users WHERE group_id=? AND user_id=?",
                                             (uid, child["user_id"])).fetchone())
                subproject = (child["parent_id"] == pid and child["user_id"] == uid
                              and child["kind"] == row["kind"] and child["inherit_members"] == 1)
                if child["role_id"] != row["role_id"] or not (group or subproject):
                    raise ValueError("Inconsistent inherited role")
            stack.extend(children)
            self.db.execute("DELETE FROM member_roles WHERE id=?", (row["id"],))
            if not self.db.execute("SELECT 1 FROM member_roles WHERE member_id=?", (mid,)).fetchone():
                self.remove_member(mid, pid, uid)

    def remove_member(self, mid, pid, uid):
        self.db.execute("UPDATE issue_categories SET assigned_to_id=NULL WHERE project_id=? AND assigned_to_id=?",
                        (pid, uid))
        self.db.execute("UPDATE projects SET default_assigned_to_id=NULL WHERE id=? AND default_assigned_to_id=?",
                        (pid, uid))
        self.db.execute("DELETE FROM members WHERE id=?", (mid,))


GRANTS = """
    SELECT mr.id,mr.role_id,mr.inherited_from,mr.member_id,m.user_id,m.project_id,
           p.parent_id,p.inherit_members,u.type AS kind
    FROM member_roles mr LEFT JOIN members m ON m.id=mr.member_id
    LEFT JOIN projects p ON p.id=m.project_id LEFT JOIN users u ON u.id=m.user_id
"""


def change_membership(path: Path, route: re.Match, method: str, credential: tuple[bytes, bytes],
                      query: bytes, headers: list, body: bytes, language: bytes, *, host: bytes) -> WriteResponse:
    if query:
        raise InvalidProjectQuery
    users, requested = _parameters(method, headers, body)
    with authenticated_snapshot(path, credential, operation=OPERATIONS[method]) as (db, caller):
        key = route["key"]
        if route["id"]:
            mid = identifier(route["id"])
            member = db.execute("""
                SELECT m.project_id,m.user_id,u.type FROM members m LEFT JOIN users u ON u.id=m.user_id WHERE m.id=?
            """, (mid,)).fetchone()
            if not member:
                raise ProjectNotFound
            key = str(member["project_id"])
        project = project_row(db, key, caller)
        pid = project["id"]
        editable = _editable(db, caller, project)
        roles = [role for role in requested if role in editable]
        grants = GrantChanges(db)
        if method == "POST":
            errors = _validate_batch(db, pid, users, roles)
            if errors:
                return validation_errors(db, caller.user["id"], language, errors, route["format"])
            for uid in users:
                for role in roles:
                    grants.add(pid, uid, role)
            mid = _member(db, pid, users[0])
            item, = membership_items(db, _identity(project), mid, 0, 1, language, caller.user["id"])
            location = b"https://" + host + f"/memberships/{mid}".encode()
            return WriteResponse(201, document("membership", item, route["format"]), location)

        if not apply_roles(db, grants, mid, member, pid, editable, roles, method):
            if method == "DELETE":
                return WriteResponse(422)
            return validation_errors(db, caller.uid, language, [FieldError("role", "empty")], route["format"])
        return WriteResponse(204)


def apply_roles(db, grants, mid, member, pid, editable, roles, method):
    """Keep inherited and unmanaged roles when editing an existing membership."""
    rows = bounded_rows(db, GRANTS + " WHERE mr.member_id=?", (mid,))
    if member["type"] not in PRINCIPALS:
        raise ValueError("Missing membership principal")
    existing = {r["role_id"] for r in rows}
    protected = (existing - editable) | {r["role_id"] for r in rows if r["inherited_from"] is not None}
    if method == "DELETE":
        if protected:
            return False
        if rows:
            grants.remove(rows)
        else:
            grants.remove_member(mid, pid, member["user_id"])
    else:
        keep = protected | set(roles)
        if not keep:
            return False
        for role in roles:
            if role not in existing:
                grants.add(pid, member["user_id"], role)
        grants.remove(r for r in rows if r["role_id"] not in keep)
    return True
