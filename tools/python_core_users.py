# SPDX-License-Identifier: GPL-2.0-or-later
"""Redmine user profile fields and visible memberships."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path
from urllib.parse import quote_plus

from python_catalog import MAX_ROWS, LoginRequired, _boolean, _identity, document, public_snapshot
from python_core_auth import Caller
from python_core_memberships import add_member_roles
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, add_custom_fields, pagination, project_visibility,
    query_parameters, resource_snapshot, timestamp,
)
from python_core_user_query import INDEX_PARAMETERS, user_query
from python_tracker_xml_route import _text
from python_trackers_route import _id

USER_PATH = re.compile(r"/users(?:/(?P<id>current|[0-9]{1,19}))?\.(?P<format>json|xml)")
DEFAULT_AVATAR_SERVER = "https://www.gravatar.com"


def principal_visible(db: sqlite3.Connection, identifier: int, caller: Caller | None) -> bool:
    """Check Principal.visible for active users and groups."""
    if caller and (caller.admin or caller.uid == identifier):
        return True
    clause, args = principal_scope(db, caller)
    return db.execute(f"SELECT 1 FROM users u WHERE u.id=? AND ({clause})", (identifier, *args)).fetchone() is not None


def principal_scope(db, caller):
    """Restrict a query on users u to visible principals. The caller applies status filters."""
    if caller and caller.admin:
        return "TRUE", ()
    # Principal.visible consults personal memberships before the built-in role.
    uid = caller.user["id"] if caller else None
    direct = db.execute("""
        SELECT count(*), max(CASE WHEN r.users_visibility='all' THEN 1 ELSE 0 END)
        FROM members m
        JOIN projects p ON p.id=m.project_id AND p.status<>9
        LEFT JOIN member_roles mr ON mr.member_id=m.id
        LEFT JOIN roles r ON r.id=mr.role_id
        WHERE m.user_id=coalesce(?, (SELECT id FROM users WHERE type='AnonymousUser'))
    """, (uid,)).fetchone()
    if direct[0]:
        if direct[1] == 1:
            return "TRUE", ()
    else:
        roles = db.execute("SELECT users_visibility FROM roles WHERE builtin=? LIMIT 2", (1 if caller else 2,)).fetchall()
        if len(roles) != 1 or roles[0][0] not in ("all", "members_of_visible_projects"):
            raise ValueError("Invalid principal visibility")
        if roles[0][0] == "all":
            return "TRUE", ()
    visible, args = project_visibility("p", caller)
    return f"""u.id=? OR EXISTS (
        SELECT 1 FROM members m JOIN projects p ON p.id=m.project_id
        WHERE m.user_id=u.id AND p.status IN (1,5) AND {visible})
    """, (uid, *args)


def memberships(db: sqlite3.Connection, user_id: int, caller: Caller | None = None) -> list[dict]:
    visible, args = project_visibility("p", caller, "view_members")
    if caller and not caller.admin and user_id == caller.user["id"]:
        # The current user's membership replaces the non-member role even on public projects.
        visible += """ AND EXISTS (SELECT 1 FROM member_roles mr JOIN roles r ON r.id=mr.role_id
                                   WHERE mr.member_id=m.id)"""
    rows = db.execute(f"""
        SELECT m.id AS membership_id, p.id, p.name FROM members m JOIN projects p ON p.id=m.project_id
        WHERE m.user_id=? AND {visible} AND p.status IN (1,5)
        ORDER BY m.id LIMIT ?
    """, (user_id, *args, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many visible memberships")
    items = {}
    for row in rows:
        mid = _id(row["membership_id"])
        items[mid] = {"id": mid, "project": _identity(row), "roles": []}
    add_member_roles(db, items)
    return list(items.values())


def _mail_policy(db: sqlite3.Connection, user_id: int | None) -> tuple[bool, str | None]:
    rows = db.execute("""
        SELECT name, value FROM settings
        WHERE name IN ('default_users_hide_mail','gravatar_enabled','gravatar_default') LIMIT 4
    """).fetchall()
    settings = dict(rows)
    if len(rows) != len(settings) or settings.get("default_users_hide_mail", "1") not in ("0", "1") or (
        settings.get("gravatar_enabled", "0") not in ("0", "1")
    ):
        raise ValueError("Invalid user profile settings")
    prefs = [] if user_id is None else db.execute(
        "SELECT hide_mail FROM user_preferences WHERE user_id=? LIMIT 2", (user_id,),
    ).fetchall()
    if len(prefs) > 1:
        raise ValueError("Ambiguous user preferences")
    hidden = _boolean(prefs[0][0]) if prefs else settings.get("default_users_hide_mail", "1") == "1"
    avatar = None
    if settings.get("gravatar_enabled") == "1":
        avatar = _text(settings.get("gravatar_default", "identicon"))
        if avatar is None:
            raise ValueError("Missing default avatar")
    return hidden, avatar


def profile_includes(query: bytes) -> set[str]:
    params = query_parameters(query, {"include"})
    return parse_includes(params.get("include", ""))


def parse_includes(raw: str) -> set[str]:
    includes = {value.strip() for value in raw.split(",") if value.strip()}
    if includes - {"memberships", "groups", "auth_source"}:
        raise InvalidProjectQuery
    return includes


def default_address(db: sqlite3.Connection, uid: int) -> str | None:
    addresses = db.execute(
        "SELECT address FROM email_addresses WHERE user_id=? AND is_default=TRUE LIMIT 2", (uid,),
    ).fetchall()
    if len(addresses) > 1:
        raise ValueError("Ambiguous default email address")
    return _text(addresses[0][0]) if addresses else None


def profile_fields(db: sqlite3.Connection, row: sqlite3.Row, avatar_server: str,
                   *, admin: bool | None = None) -> dict:
    uid = _id(row["id"])
    hidden, avatar = _mail_policy(db, uid)
    show_mail = admin or not hidden
    address = default_address(db, uid) if show_mail or avatar is not None else None
    return _profile(row, avatar_server, avatar, address, admin=admin, show_mail=show_mail)


def _profile(row: sqlite3.Row, avatar_server: str, avatar: str | None, address: str | None,
             *, admin: bool | None, show_mail: bool) -> dict:
    item = {"id": _id(row["id"]), "login": _text(row["login"])}
    if admin is not None:
        item["admin"] = admin
    item.update(firstname=_text(row["firstname"]), lastname=_text(row["lastname"]))
    if show_mail:
        item["mail"] = address
    for key in ("created_on", "updated_on", "last_login_on", "passwd_changed_on"):
        item[key] = timestamp(row[key] or None)
    if avatar is not None and address is not None:
        digest = hashlib.sha256(address.encode("utf-8")).hexdigest()
        item["avatar_url"] = f"{avatar_server}/avatar/{digest}?default={quote_plus(avatar)}"
    return item


def read_user_index(path: Path, extension: str, query: bytes, nometa: bool, avatar_server: str,
                    credential: tuple[bytes, bytes], language: bytes) -> bytes:
    """Render an administrator's page without fetching passwords or API keys."""
    with resource_snapshot(path, credential) as (db, caller):
        if not caller:
            raise LoginRequired
        if not caller.admin:
            raise ProjectUnavailable
        params = query_parameters(query, INDEX_PARAMETERS, max_fields=len(INDEX_PARAMETERS))
        if params.get("include", "") not in ("", "auth_source"):
            raise InvalidProjectQuery
        offset, limit = pagination(params)
        where, args, order = user_query(db, caller, params, language)
        metadata = {}
        if not (nometa or params.get("nometa", "").strip()):
            total = db.execute("SELECT count(*)" + where, args).fetchone()[0]
            metadata = {"total_count": total, "offset": offset, "limit": limit}
        rows = db.execute(
            "SELECT u.id,u.login,u.admin,u.firstname,u.lastname,u.created_on,u.updated_on,u.last_login_on,"
            "u.passwd_changed_on,u.twofa_scheme,u.status,u.auth_source_id" + where +
            f" ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset),
        ).fetchall()
        items = _index_items(db, rows, avatar_server, params.get("include") == "auth_source")
        return document("users", items, extension, **metadata)


def _index_items(db: sqlite3.Connection, rows: list[sqlite3.Row], avatar_server: str, include_source: bool) -> list:
    if not rows:
        return []
    _, avatar = _mail_policy(db, None)
    ids = [_id(row["id"]) for row in rows]
    marks = ",".join("?" for _ in ids)
    addresses = {}
    for uid, address in db.execute(
        f"SELECT user_id,address FROM email_addresses WHERE user_id IN ({marks}) AND is_default=TRUE", ids,
    ):
        if uid in addresses:
            raise ValueError("Ambiguous default email address")
        addresses[uid] = _text(address)
    sources = {}
    if include_source:
        sources = {row["id"]: _identity(row) for row in db.execute(
            f"SELECT id,name FROM auth_sources WHERE id IN ({marks})", [row["auth_source_id"] for row in rows],
        )}
    items = {}
    for row in rows:
        uid = row["id"]
        item = _profile(row, avatar_server, avatar, addresses.get(uid), admin=_boolean(row["admin"]), show_mail=True)
        item.update(twofa_scheme=_text(row["twofa_scheme"]), status=row["status"])
        if row["auth_source_id"] in sources:
            item["auth_source"] = sources[row["auth_source_id"]]
        items[uid] = item
    add_custom_fields(db, "User", items, {uid: [] for uid in items})
    return list(items.values())


def admin_includes(db: sqlite3.Connection, user: sqlite3.Row, includes: set[str], item: dict) -> None:
    if "auth_source" in includes and user["auth_source_id"] is not None:
        source = db.execute("SELECT id,name FROM auth_sources WHERE id=?", (user["auth_source_id"],)).fetchone()
        if source:
            item["auth_source"] = _identity(source)
    if "groups" in includes:
        groups = db.execute("""
            SELECT g.id,g.lastname AS name FROM groups_users gu JOIN users g ON g.id=gu.group_id
            WHERE gu.user_id=? AND g.type='Group' ORDER BY g.id LIMIT ?
        """, (user["id"], MAX_ROWS + 1)).fetchall()
        if len(groups) > MAX_ROWS:
            raise ValueError("Too many account groups")
        item["groups"] = [_identity(group) for group in groups]


def profile_document(db: sqlite3.Connection, uid: int, caller: Caller | None, includes: set[str],
                     avatar_server: str, extension: str) -> bytes:
    """Read a visible profile without loading or issuing the subject's credentials."""
    if not 0 < uid <= 2**63 - 1 or not principal_visible(db, uid, caller):
        raise ProjectNotFound
    admin = bool(caller and caller.admin)
    columns = "id,type,login,firstname,lastname,created_on,updated_on,last_login_on,passwd_changed_on"
    if admin:
        columns += ",admin,status,twofa_scheme,auth_source_id"
        condition = "type IN ('User','AnonymousUser')"
    else:
        condition = "type='User' AND status=1"
    row = db.execute(f"SELECT {columns} FROM users WHERE id=? AND {condition}", (uid,)).fetchone()
    if row is None:
        raise ProjectNotFound
    if admin:
        _, avatar = _mail_policy(db, None)
        address = default_address(db, uid) if row["type"] == "User" else None
        item = _profile(row, avatar_server, avatar, address, admin=_boolean(row["admin"]), show_mail=True)
        item.update(twofa_scheme=_text(row["twofa_scheme"]), status=row["status"])
    else:
        item = profile_fields(db, row, avatar_server)
    if row["type"] == "User":
        add_custom_fields(db, "User", {uid: item}, {uid: []})
    if admin:
        admin_includes(db, row, includes, item)
    if "memberships" in includes:
        item["memberships"] = memberships(db, uid, caller)
    return document("user", item, extension)


def read_user(path: Path, route: re.Match[str], query: bytes, avatar_server: str) -> bytes:
    includes = profile_includes(query)
    with public_snapshot(path) as db:
        if route["id"] in (None, "current"):
            raise LoginRequired
        return profile_document(db, int(route["id"]), None, includes, avatar_server, route["format"])
