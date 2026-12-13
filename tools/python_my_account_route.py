# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved OAuth account from a bounded SQLite snapshot."""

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


class MyAccountRouteUnavailable(ValueError):
    """The account cannot safely replace the Rails response."""


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise MyAccountRouteUnavailable("Account identifier is invalid")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_TEXT_BYTES:
        raise MyAccountRouteUnavailable("Account text is invalid")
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
            raise MyAccountRouteUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def my_account_json(
    database_path: Path, *, expected_user_id: int, expected_digest: str,
) -> bytes:
    """Read account data only after Rails has authenticated the OAuth request."""
    _positive_id(expected_user_id)
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise MyAccountRouteUnavailable("Approval digest is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise MyAccountRouteUnavailable("Account owner requires UTC")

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
                raise MyAccountRouteUnavailable("Journal mode is unsupported")
            db.execute("BEGIN")

            settings = db.execute(
                "SELECT name, value FROM settings WHERE name = 'rest_api_enabled' LIMIT 2"
            ).fetchall()
            if len(settings) != 1 or settings[0]["value"] != "1":
                raise MyAccountRouteUnavailable("API policy changed")
            if db.execute(
                "SELECT id FROM custom_fields WHERE type = 'UserCustomField' LIMIT 1"
            ).fetchone() is not None:
                raise MyAccountRouteUnavailable("Account custom fields changed")
            if db.execute(
                "SELECT id FROM custom_values WHERE customized_id = ? AND "
                "customized_type IN ('User', 'Principal') LIMIT 1",
                (expected_user_id,),
            ).fetchone() is not None:
                raise MyAccountRouteUnavailable("Account custom values changed")

            user = db.execute(
                "SELECT id, type, status, admin, login, firstname, lastname, "
                "created_on, last_login_on FROM users WHERE id = ?",
                (expected_user_id,),
            ).fetchone()
            if user is None or user["id"] != expected_user_id or (
                user["type"] != "User" or user["status"] != 1 or user["admin"] != 0
            ):
                raise MyAccountRouteUnavailable("Account changed")
            login, firstname, lastname = (_text(user[key]) for key in (
                "login", "firstname", "lastname",
            ))
            created_on = _timestamp(user["created_on"])
            last_login_on = _timestamp(user["last_login_on"])
            if created_on is None:
                raise MyAccountRouteUnavailable("Account creation time changed")

            preferences = db.execute(
                "SELECT id FROM user_preferences WHERE user_id = ? LIMIT 2",
                (expected_user_id,),
            ).fetchall()
            if len(preferences) != 1:
                raise MyAccountRouteUnavailable("Account preference changed")
            preference_id = _positive_id(preferences[0]["id"])
            addresses = db.execute(
                "SELECT id, address, is_default FROM email_addresses "
                "WHERE user_id = ? AND is_default = 1 LIMIT 2",
                (expected_user_id,),
            ).fetchall()
            if len(addresses) != 1 or addresses[0]["is_default"] != 1:
                raise MyAccountRouteUnavailable("Default email changed")
            address_id = _positive_id(addresses[0]["id"])
            mail = _text(addresses[0]["address"])

            values = (
                "my-account-oauth-v1", expected_user_id, "User", 1, 0,
                login, firstname, lastname, preference_id, address_id, mail,
                created_on, last_login_on if last_login_on is not None else "nil",
                "rest_api_enabled=1", "user_custom_fields=0", "target_custom_values=0",
            )
            if _digest(values) != expected_digest:
                raise MyAccountRouteUnavailable("Account approval changed")

            serialized = json.dumps(
                {"user": {
                    "id": expected_user_id, "login": login, "admin": False,
                    "firstname": firstname, "lastname": lastname, "mail": mail,
                    "created_on": created_on, "last_login_on": last_login_on,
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
                raise MyAccountRouteUnavailable("Account JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise MyAccountRouteUnavailable("Database changed during read")
        return body
    except MyAccountRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise MyAccountRouteUnavailable("Account snapshot unavailable") from exc
