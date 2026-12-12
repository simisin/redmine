# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one Rails-approved anonymous user detail from a guarded SQLite snapshot."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp

MAX_ID = 2**63 - 1
MAX_TEXT_BYTES = 4096
MAX_BODY_BYTES = 24 * 1024
SQLITE_READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class UsersDetailRouteUnavailable(ValueError):
    """The user detail cannot safely replace the Rails response."""


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise UsersDetailRouteUnavailable("User identifier is invalid")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_TEXT_BYTES:
        raise UsersDetailRouteUnavailable("User text is invalid")
    return value


def _digest(values: tuple[object, ...]) -> str:
    encoded = bytearray()
    for value in values:
        if type(value) is int and value >= 0:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif isinstance(value, str):
            part = value.encode("utf-8")
            encoded.extend(f"S{len(part)}:".encode("ascii") + part)
        else:
            raise UsersDetailRouteUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def users_detail_json(
    database_path: Path,
    user_id: int,
    *,
    expected_anonymous_id: int,
    expected_digest: str,
) -> bytes:
    """Read a user only after Rails has approved anonymous visibility."""
    _positive_id(user_id)
    _positive_id(expected_anonymous_id)
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise UsersDetailRouteUnavailable("Approval digest is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise UsersDetailRouteUnavailable("User owner requires UTC")

    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise UsersDetailRouteUnavailable("Journal mode is unsupported")
            db.execute("BEGIN")

            settings = db.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('rest_api_enabled', 'login_required', 'gravatar_enabled') LIMIT 4"
            ).fetchall()
            values_by_name: dict[str, str] = {}
            for row in settings:
                if row["name"] in values_by_name:
                    raise UsersDetailRouteUnavailable("Setting is ambiguous")
                values_by_name[row["name"]] = row["value"]
            if (
                values_by_name.get("rest_api_enabled") != "1"
                or values_by_name.get("login_required", "0") != "0"
                or values_by_name.get("gravatar_enabled", "0") != "0"
            ):
                raise UsersDetailRouteUnavailable("API policy changed")

            anonymous_rows = db.execute(
                "SELECT id, type, status, lastname FROM users WHERE "
                "type = 'AnonymousUser' AND lastname = 'Anonymous' LIMIT 2"
            ).fetchall()
            if len(anonymous_rows) != 1 or (
                anonymous_rows[0]["id"] != expected_anonymous_id
                or anonymous_rows[0]["status"] != 0
            ):
                raise UsersDetailRouteUnavailable("Anonymous principal changed")
            role_rows = db.execute(
                "SELECT id, users_visibility FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            group_rows = db.execute(
                "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
            ).fetchall()
            if (
                len(role_rows) != 1 or role_rows[0]["users_visibility"] != "all"
                or len(group_rows) != 1
            ):
                raise UsersDetailRouteUnavailable("Anonymous visibility changed")
            role_id = _positive_id(role_rows[0]["id"])
            group_id = _positive_id(group_rows[0]["id"])
            if db.execute(
                "SELECT id FROM members WHERE user_id = ? LIMIT 1",
                (expected_anonymous_id,),
            ).fetchone() is not None:
                raise UsersDetailRouteUnavailable("Anonymous membership changed")

            if db.execute(
                "SELECT id FROM custom_fields WHERE type = 'UserCustomField' LIMIT 1"
            ).fetchone() is not None:
                raise UsersDetailRouteUnavailable("User custom fields changed")
            if db.execute(
                "SELECT id FROM custom_values WHERE customized_id = ? AND "
                "customized_type IN ('User', 'Principal') LIMIT 1",
                (user_id,),
            ).fetchone() is not None:
                raise UsersDetailRouteUnavailable("User custom values changed")

            user = db.execute(
                "SELECT id, type, status, login, firstname, lastname, "
                "created_on, updated_on, last_login_on, passwd_changed_on "
                "FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            if user is None or user["id"] != user_id or (
                user["type"] != "User" or user["status"] != 1
            ):
                raise UsersDetailRouteUnavailable("User changed")
            attributes = [_text(user[key]) for key in ("login", "firstname", "lastname")]
            dates = [_timestamp(user[key]) for key in (
                "created_on", "updated_on", "last_login_on", "passwd_changed_on",
            )]
            if dates[0] is None or dates[1] is None:
                raise UsersDetailRouteUnavailable("User timestamps changed")

            preferences = db.execute(
                "SELECT id, hide_mail FROM user_preferences WHERE user_id = ? LIMIT 2",
                (user_id,),
            ).fetchall()
            if len(preferences) != 1 or preferences[0]["hide_mail"] != 1:
                raise UsersDetailRouteUnavailable("Mail preference changed")
            preference_id = _positive_id(preferences[0]["id"])
            addresses = db.execute(
                "SELECT id, address, is_default FROM email_addresses "
                "WHERE user_id = ? AND is_default = 1 LIMIT 2",
                (user_id,),
            ).fetchall()
            if len(addresses) != 1 or addresses[0]["is_default"] != 1:
                raise UsersDetailRouteUnavailable("Default email changed")
            address_id = _positive_id(addresses[0]["id"])
            address = _text(addresses[0]["address"])

            values = (
                "users-detail-v1", expected_anonymous_id, role_id, group_id, "all",
                "rest_api_enabled=1", "login_required=0", "gravatar_enabled=0",
                user_id, "User", 1, *attributes,
                *(value if value is not None else "nil" for value in dates),
                preference_id, 1, address_id, address, 1,
                "user_custom_fields=0", "target_custom_values=0",
                "anonymous_memberships=0",
            )
            if _digest(values) != expected_digest:
                raise UsersDetailRouteUnavailable("User approval changed")
            serialized = json.dumps(
                {"user": {
                    "id": user_id,
                    "login": attributes[0],
                    "firstname": attributes[1],
                    "lastname": attributes[2],
                    "created_on": dates[0],
                    "updated_on": dates[1],
                    "last_login_on": dates[2],
                    "passwd_changed_on": dates[3],
                }},
                ensure_ascii=False, allow_nan=False, separators=(",", ":"),
            )
            for character, escape in (
                ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
            ):
                serialized = serialized.replace(character, escape)
            body = serialized.encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise UsersDetailRouteUnavailable("User JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise UsersDetailRouteUnavailable("Database changed during read")
        return body
    except UsersDetailRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise UsersDetailRouteUnavailable("User database is unavailable") from exc
