# SPDX-License-Identifier: GPL-2.0-or-later
"""Read project memberships and role definitions in the standalone Redmine API."""

from __future__ import annotations

from dataclasses import dataclass
import re
import sqlite3
from pathlib import Path

from python_catalog import MAX_ROWS, MAX_VALUES, _boolean, _identity, _ordered, document
from python_core_locale import anonymous_locale, caller_language, label, language_settings, principal_label
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, display_name, pagination, query_parameters, resource_snapshot, visible_project,
)
from python_role_detail_xml_route import VISIBILITIES
from python_roles_route import MAX_PERMISSION_RAW_BYTES, MAX_PERMISSIONS, PERMISSION_PATTERN
from python_tracker_xml_route import _text
from python_trackers_route import _id

MEMBERSHIP_PATH = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/memberships|/memberships/(?P<id>[0-9]{1,19}))"
    r"\.(?P<format>json|xml)"
)
ROLE_PATH = re.compile(r"/roles(?:/(?P<id>[0-9]{1,19}))?\.(?P<format>json|xml)")
PRINCIPALS = {
    "User": "user", "Group": "group", "AnonymousUser": "anonymous_user",
    "GroupAnonymous": "group_anonymous", "GroupNonMember": "group_non_member",
}


def _identifier(value: str) -> int:
    identifier = int(value)
    if not 0 < identifier <= 2**63 - 1:
        raise ProjectNotFound
    return identifier


def add_member_roles(db: sqlite3.Connection, items: dict[int, dict]) -> None:
    if not items:
        return
    marks = ",".join("?" for _ in items)
    # Rails iterates member_roles, preserving distinct grants of the same role.
    rows = db.execute(f"""
        SELECT mr.member_id, r.id, r.name, mr.inherited_from
        FROM member_roles mr JOIN roles r ON r.id=mr.role_id
        WHERE mr.member_id IN ({marks}) ORDER BY mr.member_id, mr.id LIMIT ?
    """, (*items, MAX_VALUES + 1)).fetchall()
    if len(rows) > MAX_VALUES:
        raise ValueError("Too many membership role assignments")
    for row in rows:
        role = _identity(row)
        if row["inherited_from"] is not None:
            role["inherited"] = True
        items[row["member_id"]]["roles"].append(role)


def membership_items(db: sqlite3.Connection, project: dict, identifier: int | None,
                     offset: int, limit: int, language: bytes, uid: int | None) -> list[dict]:
    condition = "m.project_id=?"
    args = [project["id"]]
    if identifier is not None:
        condition += " AND m.id=?"
        args.append(identifier)
    # MembersController uses all memberships, including locked accounts.
    rows = db.execute(f"""
        SELECT m.id AS membership_id, u.id, u.type, u.firstname, u.lastname, u.login
        FROM members m LEFT JOIN users u ON u.id=m.user_id
        WHERE {condition} ORDER BY m.id LIMIT ? OFFSET ?
    """, (*args, limit, offset)).fetchall()
    if not rows:
        return []
    policy = db.execute("""
        SELECT name, value FROM settings
        WHERE name IN ('user_format','default_language','force_default_language_for_anonymous') LIMIT 4
    """).fetchall()
    settings = dict(policy)
    if len(settings) != len(policy):
        raise ValueError("Ambiguous membership display settings")
    settings = caller_language(db, uid, settings)
    items = {}
    for row in rows:
        mid = _id(row["membership_id"])
        kind = row["type"]
        if kind not in PRINCIPALS or mid in items:
            raise ValueError("Unsupported or ambiguous membership")
        if kind in ("User", "Group"):
            principal = display_name(row, settings.get("user_format", "firstname_lastname"))
        else:
            principal = {"id": _id(row["id"]), "name": principal_label(settings, language, kind)}
        items[mid] = {"id": mid, "project": project, PRINCIPALS[kind]: principal, "roles": []}
    add_member_roles(db, items)
    return list(items.values())


@dataclass(frozen=True)
class MembershipQuery:
    key: str | None
    detail: str | None
    format_name: str
    offset: int
    limit: int
    nometa: bool

    @classmethod
    def parse(cls, route: re.Match[str], query: bytes, nometa: bool) -> MembershipQuery:
        allowed = set() if route["id"] else {"offset", "page", "limit", "nometa"}
        params = query_parameters(query, allowed)
        return cls(route["key"], route["id"], route["format"], *pagination(params),
                   nometa or bool(params.get("nometa", "").strip()))


def membership_document(db: sqlite3.Connection, query: MembershipQuery, caller, language: bytes) -> bytes:
    """Authorize the owning project before counting or rendering any membership."""
    key = query.key
    identifier = None
    if query.detail:
        identifier = _identifier(query.detail)
        owner = db.execute("SELECT project_id FROM members WHERE id=?", (identifier,)).fetchone()
        if owner is None:
            raise ProjectNotFound
        key = str(_id(owner["project_id"]))
    project = visible_project(db, key, caller, "view_members")
    metadata = {}
    if not query.detail and not query.nometa:
        total = db.execute("SELECT count(*) FROM members WHERE project_id=?", (project["id"],)).fetchone()[0]
        metadata = {"total_count": total, "offset": query.offset, "limit": query.limit}
    items = membership_items(db, _identity(project), identifier, query.offset, query.limit,
                             language, caller.uid if caller else None)
    if query.detail:
        if len(items) != 1:
            raise ValueError("Inconsistent membership lookup")
        return document("membership", items[0], query.format_name)
    return document("memberships", items, query.format_name, **metadata)


def read_memberships(path: Path, route: re.Match[str], query: bytes, nometa: bool, language: bytes,
                     credential: tuple[bytes, bytes] | None = None) -> bytes:
    selection = MembershipQuery.parse(route, query, nometa)
    with resource_snapshot(path, credential) as (db, caller):
        return membership_document(db, selection, caller, language)


def read_roles(path: Path, route: re.Match[str], query: bytes,
               credential: tuple[bytes, bytes] | None = None, language: bytes = b"") -> bytes:
    if query:
        raise InvalidProjectQuery
    # RolesController accepts API reads without a project or administrator grant.
    with resource_snapshot(path, credential) as (db, caller):
        return role_document(db, route, caller, language)


def _ordinary_name(name: str) -> None:
    if not name.strip() or any(c in name for c in "\t\n\r"):
        raise ValueError("Unsupported ordinary role name")


def role_document(db: sqlite3.Connection, route: re.Match[str], caller, language: bytes,
                  *, ordinary_only: bool = False) -> bytes:
    """Render role data inside the caller's authorized transaction."""
    if not route["id"]:
        rows = db.execute(
            "SELECT id, name, position FROM roles WHERE builtin=0 ORDER BY position, id LIMIT ?", (MAX_ROWS + 1,),
        ).fetchall()
        if len(rows) > MAX_ROWS:
            raise ValueError("Too many roles")
        items = [_identity(row) for row in (_ordered(rows) if ordinary_only else rows)]
        if ordinary_only:
            for item in items:
                _ordinary_name(item["name"])
        return document("roles", items, route["format"])
    row = db.execute("""
        SELECT id, name, builtin, assignable, issues_visibility, time_entries_visibility, users_visibility, permissions
        FROM roles WHERE id=?
    """, (_identifier(route["id"]),)).fetchone()
    if row is None:
        raise ProjectNotFound
    item = _identity(row)
    if ordinary_only:
        _ordinary_name(item["name"])
        if row["builtin"] != 0 or row["assignable"] is None:
            raise ValueError("Role requires native handling")
    if row["builtin"] in (1, 2):
        uid = caller.user["id"] if caller else None
        settings = caller_language(db, uid, language_settings(db))
        key = "label_role_non_member" if row["builtin"] == 1 else "label_role_anonymous"
        item["name"] = label(anonymous_locale(settings, language), key)
    item["assignable"] = None if row["assignable"] is None else _boolean(row["assignable"])
    visibility = ("issues_visibility", "time_entries_visibility", "users_visibility")
    for name, choices in zip(visibility, VISIBILITIES, strict=True):
        item[name] = _text(row[name])
        if ordinary_only and item[name] not in choices:
            raise ValueError("Unsupported role visibility")
    raw = row["permissions"] if row["permissions"] is not None else ""
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_PERMISSION_RAW_BYTES:
        raise ValueError("Invalid role permissions")
    permissions = PERMISSION_PATTERN.findall(raw)
    if len(permissions) > MAX_PERMISSIONS or any(len(p) > 128 for p in permissions):
        raise ValueError("Too many or oversized permissions")
    item["permissions"] = permissions
    return document("role", item, route["format"])
