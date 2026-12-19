# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticate the caller and render their own account in one SQLite transaction."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from python_catalog import MAX_ROWS, ApiDisabled, LoginRequired, _identity, account_snapshot, document
from python_core_auth import authenticated_snapshot
from python_core_projects import InvalidProjectQuery, add_custom_fields, timestamp
from python_core_users import default_address, memberships, profile_fields, profile_includes
from python_tracker_xml_route import _text

ACCOUNT_PATH = re.compile(r"/my/account\.(?P<format>json|xml)")


def _admin_includes(db: sqlite3.Connection, user: sqlite3.Row, includes: set[str], item: dict) -> None:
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


def read_account(path: Path, route: re.Match[str], query: bytes, avatar_server: str,
                 credential: tuple[bytes, bytes] | None) -> bytes:
    account = route.re is ACCOUNT_PATH
    if account and query:
        raise InvalidProjectQuery
    includes = set() if account else profile_includes(query)
    if credential is None:
        with account_snapshot(path, record_token_use=False):
            raise LoginRequired
    with authenticated_snapshot(path, credential) as (db, caller):
        user = caller.user
        uid = user["id"]
        if not account and route["id"] != "current" and int(route["id"]) != uid:
            raise ApiDisabled
        admin = caller.admin
        if account:
            item = {
                "id": uid, "login": _text(user["login"]), "admin": admin,
                "firstname": _text(user["firstname"]), "lastname": _text(user["lastname"]),
                "mail": default_address(db, uid), "created_on": timestamp(user["created_on"]),
                "last_login_on": timestamp(user["last_login_on"]),
            }
        else:
            item = profile_fields(db, user, avatar_server, admin=admin)
            item["twofa_scheme"] = _text(user["twofa_scheme"])
        # Never issue a new key or expose a permanent key to an OAuth client.
        if caller.scopes is None:
            item["api_key"] = credential[1].decode("ascii")
        if admin and not account:
            item["status"] = 1
        add_custom_fields(db, "User", {uid: item}, {uid: []})
        if admin:
            _admin_includes(db, user, includes, item)
        if "memberships" in includes:
            allowed = caller.permits_scope("view_members")
            item["memberships"] = memberships(db, uid, own=True, admin=admin) if allowed else []
        return document("user", item, route["format"])
