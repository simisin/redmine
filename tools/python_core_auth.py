# SPDX-License-Identifier: GPL-2.0-or-later
"""Share a verified principal and one SQLite transaction across authenticated requests."""

from __future__ import annotations

import hashlib
import hmac
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from python_core_server import TOKEN_UPDATE
from python_catalog import ApiDisabled, WriteOperation, _boolean, account_snapshot
from python_tracker_xml_route import _text
from python_trackers_route import _id

AUTH_MODES = ("off", "oauth", "oauth+api-key")
BEARER = re.compile(rb"Bearer +([a-zA-Z0-9._~+/-]+=*)", re.I)


class InvalidCredential(Exception):
    """The presented credential cannot authenticate an active user."""


class UnknownApiKey(InvalidCredential):
    """Rails treats a key without an active owner as an anonymous request."""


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
    if not rows:
        raise UnknownApiKey
    if len(rows) != 1 or not hmac.compare_digest(rows[0]["value"], key.decode("ascii")):
        raise InvalidCredential
    return rows[0]


def revoke_login_tokens(db: sqlite3.Connection, uid: int) -> None:
    """Keep API keys, feed tokens and OAuth grants when invalidating interactive logins."""
    db.execute("DELETE FROM tokens WHERE user_id=? AND action IN ('session','autologin','recovery','register','python_twofa','python_enroll')", (uid,))


def _record_usage(db: sqlite3.Connection, token: sqlite3.Row, now: datetime) -> None:
    if token["updated_on"] is not None and _utc(token["updated_on"]) > now - timedelta(minutes=1):
        return
    updated = now.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
    count = db.execute(TOKEN_UPDATE, (updated, _id(token["id"]), token["user_id"], token["value"])).rowcount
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
        require_current_password(db, row, now)
    return row


def require_current_password(db, row, now):
    values = db.execute("SELECT value FROM settings WHERE name='password_max_age' LIMIT 2").fetchall()
    if len(values) > 1:
        raise ValueError("Ambiguous password policy")
    days = int(_text(values[0][0], required=True)) if values else 0
    changed = row["passwd_changed_on"]
    if _boolean(row["must_change_passwd"]) or (days and (
        not changed or _utc(changed) < now - timedelta(days=days)
    )):
        raise ApiDisabled


@dataclass(frozen=True)
class Caller:
    user: sqlite3.Row
    scopes: frozenset[str] | None

    @property
    def uid(self) -> int:
        return self.user["id"]

    @property
    def admin(self) -> bool:
        return _boolean(self.user["admin"]) and (self.scopes is None or "admin" in self.scopes)

    def permits_scope(self, permission: str) -> bool:
        return self.admin or self.scopes is None or permission in self.scopes


@contextmanager
def recent_key_snapshot(path: Path, key: bytes) -> Iterator[tuple[sqlite3.Connection, Caller]]:
    """Leave Token.find_active_user's minute-based usage updates to the Rails writer."""
    with account_snapshot(path, record_token_use=False) as db:
        token = _api_token(db, key)
        now = datetime.now(UTC)
        # Leave headroom for the bounded read near the one-minute boundary.
        if token["updated_on"] is None or not now - timedelta(seconds=55) < _utc(token["updated_on"]) <= now:
            raise InvalidCredential
        user = _user(db, _id(token["user_id"]), now)
        yield db, Caller(user, None)


@contextmanager
def authenticated_snapshot(path: Path, credential: tuple[bytes, bytes], *,
                           operation: WriteOperation | None = None, record_usage: bool = True) -> Iterator[tuple[sqlite3.Connection, Caller]]:
    """Commit key usage and any authorized change together."""
    header, value = credential
    key_auth = header == b"x-redmine-api-key"
    with account_snapshot(path, record_token_use=key_auth and record_usage, operation=operation) as db:
        now = datetime.now(UTC)
        if key_auth:
            token = _api_token(db, value)
            uid, scopes = _id(token["user_id"]), None
        elif header == b"authorization":
            uid, granted = _oauth(db, value, now)
            scopes = frozenset(granted)
        else:
            raise InvalidCredential
        try:
            user = _user(db, uid, now)
        except InvalidCredential:
            if key_auth:
                raise UnknownApiKey from None
            raise
        # Self-deletion removes the key. Record usage first in the same transaction.
        if key_auth and record_usage:
            _record_usage(db, token, now)
        yield db, Caller(user, scopes)
