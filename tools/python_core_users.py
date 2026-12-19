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
    InvalidProjectQuery, ProjectNotFound, add_custom_fields, project_visibility, query_parameters, timestamp,
)
from python_tracker_xml_route import _text
from python_trackers_route import _id

USER_PATH = re.compile(r"/users(?:/(?P<id>current|[0-9]{1,19}))?\.(?P<format>json|xml)")
DEFAULT_AVATAR_SERVER = "https://www.gravatar.com"


def principal_visible(db: sqlite3.Connection, identifier: int, caller: Caller | None) -> bool:
    """Check Principal.visible for active users and groups."""
    if caller and (caller.admin or caller.user["id"] == identifier):
        return True
    # Principal.visible consults personal memberships before the built-in role.
    uid = caller.user["id"] if caller else None
    direct = db.execute("""
        SELECT count(*), max(r.users_visibility='all')
        FROM members m
        JOIN projects p ON p.id=m.project_id AND p.status<>9
        LEFT JOIN member_roles mr ON mr.member_id=m.id
        LEFT JOIN roles r ON r.id=mr.role_id
        WHERE m.user_id=coalesce(?, (SELECT id FROM users WHERE type='AnonymousUser'))
    """, (uid,)).fetchone()
    if direct[0]:
        if direct[1] == 1:
            return True
    else:
        roles = db.execute("SELECT users_visibility FROM roles WHERE builtin=? LIMIT 2", (1 if caller else 2,)).fetchall()
        if len(roles) != 1 or roles[0][0] not in ("all", "members_of_visible_projects"):
            raise ValueError("Invalid principal visibility")
        if roles[0][0] == "all":
            return True
    visible, args = project_visibility("p", caller)
    return db.execute(f"""
        SELECT 1 FROM members m JOIN projects p ON p.id=m.project_id
        WHERE m.user_id=? AND p.status IN (1,5) AND {visible} LIMIT 1
    """, (identifier, *args)).fetchone() is not None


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


def _mail_policy(db: sqlite3.Connection, user_id: int) -> tuple[bool, str | None]:
    rows = db.execute("""
        SELECT name, value FROM settings
        WHERE name IN ('default_users_hide_mail','gravatar_enabled','gravatar_default') LIMIT 4
    """).fetchall()
    settings = dict(rows)
    if len(rows) != len(settings) or settings.get("default_users_hide_mail", "1") not in ("0", "1") or (
        settings.get("gravatar_enabled", "0") not in ("0", "1")
    ):
        raise ValueError("Invalid user profile settings")
    prefs = db.execute("SELECT hide_mail FROM user_preferences WHERE user_id=? LIMIT 2", (user_id,)).fetchall()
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
    includes = {value.strip() for value in params.get("include", "").split(",") if value.strip()}
    if includes - {"memberships", "groups", "auth_source"}:
        raise InvalidProjectQuery
    return includes


def default_address(db: sqlite3.Connection, uid: int) -> str | None:
    addresses = db.execute(
        "SELECT address FROM email_addresses WHERE user_id=? AND is_default=1 LIMIT 2", (uid,),
    ).fetchall()
    if len(addresses) > 1:
        raise ValueError("Ambiguous default email address")
    return _text(addresses[0][0]) if addresses else None


def profile_fields(db: sqlite3.Connection, row: sqlite3.Row, avatar_server: str,
                   *, admin: bool | None = None) -> dict:
    uid = _id(row["id"])
    item = {"id": uid, "login": _text(row["login"])}
    if admin is not None:
        item["admin"] = admin
    item.update(firstname=_text(row["firstname"]), lastname=_text(row["lastname"]))
    hidden, avatar = _mail_policy(db, uid)
    show_mail = admin or not hidden
    address = default_address(db, uid) if show_mail or avatar is not None else None
    if show_mail:
        item["mail"] = address
    for key in ("created_on", "updated_on", "last_login_on", "passwd_changed_on"):
        item[key] = timestamp(row[key] or None)
    if avatar is not None and address is not None:
        digest = hashlib.sha256(address.encode("utf-8")).hexdigest()
        item["avatar_url"] = f"{avatar_server}/avatar/{digest}?default={quote_plus(avatar)}"
    return item


def read_user(path: Path, route: re.Match[str], query: bytes, avatar_server: str) -> bytes:
    includes = profile_includes(query)
    with public_snapshot(path) as db:
        if route["id"] in (None, "current"):
            raise LoginRequired
        uid = int(route["id"])
        if not 0 < uid <= 2**63 - 1:
            raise ProjectNotFound
        if not principal_visible(db, uid, None):
            raise ProjectNotFound
        row = db.execute("""
            SELECT id, login, firstname, lastname, created_on, updated_on, last_login_on, passwd_changed_on
            FROM users WHERE id=? AND type='User' AND status=1
        """, (uid,)).fetchone()
        if row is None:
            raise ProjectNotFound
        item = profile_fields(db, row, avatar_server)
        add_custom_fields(db, "User", {uid: item}, {uid: []})
        # Groups and authentication sources are restricted to administrators.
        if "memberships" in includes:
            item["memberships"] = memberships(db, uid)
        return document("user", item, route["format"])
