# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticate the caller and render their own account in one SQLite transaction."""

from __future__ import annotations

import hashlib
import hmac
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from python_catalog import MAX_ROWS, ApiDisabled, LoginRequired, _boolean, _identity, account_snapshot, document
from python_core_projects import InvalidProjectQuery, add_custom_fields, timestamp
from python_core_users import default_address, memberships, profile_fields, profile_includes
from python_tracker_xml_route import _text
from python_trackers_route import _id

ACCOUNT_PATH = re.compile(r"/my/account\.(?P<format>json|xml)")
ACCOUNT_MODES = ("off", "oauth", "oauth+api-key")
BEARER = re.compile(rb"Bearer +([a-zA-Z0-9._~+/-]+=*)", re.I)


class InvalidCredential(Exception):
    """The presented credential cannot authenticate an active user."""


def _utc(value: str) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("Invalid account timestamp")
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _oauth(db: sqlite3.Connection, header: bytes, now: datetime) -> tuple[int, set[str]]:
    match = BEARER.fullmatch(header) if len(header) <= 512 else None
    if not match:
        raise InvalidCredential
    # Redmine configures Doorkeeper's Sha256Hash storage without a plaintext fallback.
    digest = hashlib.sha256(match[1]).hexdigest()
    rows = db.execute("""
        SELECT t.token,t.resource_owner_id,t.created_at,t.expires_in,t.scopes
        FROM oauth_access_tokens t JOIN oauth_applications a ON a.id=t.application_id
        WHERE t.token=? AND t.revoked_at IS NULL AND t.resource_owner_id IS NOT NULL LIMIT 2
    """, (digest,)).fetchall()
    if len(rows) != 1 or not hmac.compare_digest(rows[0]["token"], digest):
        raise InvalidCredential
    row = rows[0]
    created = _utc(row["created_at"])
    lifetime = row["expires_in"]
    if lifetime is not None and (type(lifetime) is not int or lifetime <= 0 or
                                 now > created + timedelta(seconds=lifetime)):
        raise InvalidCredential
    return _id(row["resource_owner_id"]), set((_text(row["scopes"]) or "").split())


def _api_token(db: sqlite3.Connection, key: bytes) -> sqlite3.Row:
    if not re.fullmatch(rb"[A-Za-z0-9]{1,255}", key):
        raise InvalidCredential
    rows = db.execute("""
        SELECT id,user_id,value,updated_on FROM tokens
        WHERE action='api' AND value=? LIMIT 2
    """, (key.decode("ascii"),)).fetchall()
    if len(rows) != 1 or not hmac.compare_digest(rows[0]["value"], key.decode("ascii")):
        raise InvalidCredential
    return rows[0]


def _record_usage(db: sqlite3.Connection, token: sqlite3.Row, now: datetime) -> None:
    if token["updated_on"] is not None and _utc(token["updated_on"]) > now - timedelta(minutes=1):
        return
    updated = now.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
    count = db.execute("""
        UPDATE tokens SET updated_on=? WHERE id=? AND user_id=? AND action='api' AND value=?
    """, (updated, _id(token["id"]), token["user_id"], token["value"])).rowcount
    if count != 1:
        raise InvalidCredential


def _user(db: sqlite3.Connection, uid: int, now: datetime) -> sqlite3.Row:
    row = db.execute("""
        SELECT id,login,firstname,lastname,admin,auth_source_id,must_change_passwd,twofa_scheme,
               created_on,updated_on,last_login_on,passwd_changed_on
        FROM users WHERE id=? AND type='User' AND status=1
    """, (uid,)).fetchone()
    if row is None:
        raise InvalidCredential
    if _boolean(row["admin"]) and row["login"] == "admin" and row["auth_source_id"] is None:
        values = db.execute("SELECT value FROM settings WHERE name='password_max_age' LIMIT 2").fetchall()
        if len(values) > 1:
            raise ValueError("Ambiguous password policy")
        days = int(_text(values[0][0], required=True)) if values else 0
        changed = row["passwd_changed_on"]
        if _boolean(row["must_change_passwd"]) or (days and (
            not changed or _utc(changed) < now - timedelta(days=days)
        )):
            raise ApiDisabled
    return row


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
    header, value = credential
    key_auth = header == b"x-redmine-api-key"
    with account_snapshot(path, record_token_use=key_auth) as db:
        now = datetime.now(UTC)
        if key_auth:
            token = _api_token(db, value)
            uid, scopes = _id(token["user_id"]), set()
        elif header == b"authorization":
            uid, scopes = _oauth(db, value, now)
        else:
            raise InvalidCredential
        user = _user(db, uid, now)
        if not account and route["id"] != "current" and int(route["id"]) != uid:
            raise ApiDisabled
        admin = _boolean(user["admin"]) and (key_auth or "admin" in scopes)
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
        if key_auth:
            item["api_key"] = value.decode("ascii")
        if admin and not account:
            item["status"] = 1
        add_custom_fields(db, "User", {uid: item}, {uid: []})
        if admin:
            _admin_includes(db, user, includes, item)
        if "memberships" in includes:
            allowed = admin or key_auth or "view_members" in scopes
            item["memberships"] = memberships(db, uid, own=True, admin=admin) if allowed else []
        body = document("user", item, route["format"])
        if key_auth:
            _record_usage(db, token, now)
        return body
