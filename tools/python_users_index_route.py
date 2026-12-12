# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved administrator users index from guarded SQLite."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ID = 2**63 - 1
MAX_USERS = 25
MAX_TEXT_BYTES = 4096
MAX_BODY_BYTES = 128 * 1024
READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
USER_TEXT_COLUMNS = (
    "type", "login", "firstname", "lastname", "created_on", "updated_on",
    "last_login_on", "passwd_changed_on", "twofa_scheme",
)
USER_NUMBER_COLUMNS = ("status", "admin")
USER_COLUMNS = (
    "id", "type", "status", "login", "admin", "firstname", "lastname",
    "created_on", "updated_on", "last_login_on", "passwd_changed_on", "twofa_scheme",
)


class UsersIndexRouteUnavailable(ValueError):
    """The current snapshot cannot safely replace the Rails users index."""


def _digest(values: list[object]) -> str:
    encoded = bytearray()
    for value in values:
        if value is None:
            encoded.extend(b"N:")
        elif value is True:
            encoded.extend(b"T:")
        elif value is False:
            encoded.extend(b"F:")
        elif type(value) is int and -MAX_ID - 1 <= value <= MAX_ID:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif type(value) is str:
            raw = value.encode("utf-8")
            encoded.extend(f"S{len(raw)}:".encode("ascii"))
            encoded.extend(raw)
        else:
            raise UsersIndexRouteUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise UsersIndexRouteUnavailable("User identifier is invalid")
    return value


def _text(value: object, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if (
        type(value) is not str or (required and not value)
        or len(value.encode("utf-8")) > MAX_TEXT_BYTES
    ):
        raise UsersIndexRouteUnavailable("User text is invalid")
    return value


def _integer(value: object) -> int:
    if type(value) is not int or not -MAX_ID - 1 <= value <= MAX_ID:
        raise UsersIndexRouteUnavailable("User integer is invalid")
    return value


def _boolean(value: object) -> bool:
    if type(value) is not int or value not in (0, 1):
        raise UsersIndexRouteUnavailable("User boolean is invalid")
    return bool(value)


def _timestamp(value: object) -> str | None:
    if value is None:
        return None
    raw = _text(value, required=True)
    if len(raw.encode("utf-8")) > 64:
        raise UsersIndexRouteUnavailable("User timestamp is invalid")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise UsersIndexRouteUnavailable("User timestamp is invalid") from exc
    if parsed.tzinfo is not None and parsed.utcoffset() != timedelta(0):
        raise UsersIndexRouteUnavailable("User timestamp timezone is unsupported")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.isoformat(timespec="seconds").replace("+00:00", "Z")


def _check_shapes(
    db: sqlite3.Connection,
    table: str,
    ids: tuple[int, ...],
    text_columns: tuple[str, ...],
    number_columns: tuple[str, ...] = (),
) -> None:
    if not ids:
        return
    placeholders = ",".join("?" for _ in ids)
    columns = (*text_columns, *number_columns)
    projection = ", ".join(
        f"typeof({name}) AS {name}_type, "
        f"length(CAST({name} AS BLOB)) AS {name}_bytes" for name in columns
    )
    rows = db.execute(
        f"SELECT id, {projection} FROM {table} WHERE id IN ({placeholders})",
        ids,
    ).fetchall()
    if len(rows) != len(ids):
        raise UsersIndexRouteUnavailable("Approved row set changed")
    for row in rows:
        for name in text_columns:
            kind, size = row[f"{name}_type"], row[f"{name}_bytes"]
            if kind not in {"null", "text"} or (
                kind == "null" and size is not None
            ) or (
                kind == "text" and (type(size) is not int or size > MAX_TEXT_BYTES)
            ):
                raise UsersIndexRouteUnavailable("User text shape is invalid")
        for name in number_columns:
            kind, size = row[f"{name}_type"], row[f"{name}_bytes"]
            if kind != "integer" or type(size) is not int or size > 20:
                raise UsersIndexRouteUnavailable("User scalar shape is invalid")


def users_index_json(
    database_path: Path,
    expected_admin_id: int,
    expected_ids: tuple[int, ...],
    expected_count: int,
    expected_offset: int,
    expected_limit: int,
    expected_digest: str,
) -> bytes:
    """Verify the complete default page and render the exact users API JSON."""
    _id(expected_admin_id)
    if (
        type(expected_ids) is not tuple or not 1 <= len(expected_ids) <= MAX_USERS
        or any(type(value) is not int or not 0 < value <= MAX_ID for value in expected_ids)
        or len(set(expected_ids)) != len(expected_ids)
        or expected_admin_id not in expected_ids
        or type(expected_count) is not int or expected_count != len(expected_ids)
        or type(expected_offset) is not int or expected_offset != 0
        or type(expected_limit) is not int or expected_limit != 25
        or type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None
    ):
        raise UsersIndexRouteUnavailable("Users index approval is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise UsersIndexRouteUnavailable("Users index owner requires UTC")

    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise UsersIndexRouteUnavailable("Users index journal mode is unsupported")
            db.execute("BEGIN")

            settings = db.execute(
                "SELECT name, CASE WHEN typeof(value) = 'text' AND "
                "length(CAST(value AS BLOB)) <= 16 THEN value END AS value "
                "FROM settings WHERE name IN ('rest_api_enabled', 'gravatar_enabled') LIMIT 3"
            ).fetchall()
            if len(settings) > 2 or len({row["name"] for row in settings}) != len(settings):
                raise UsersIndexRouteUnavailable("API settings are ambiguous")
            policy = {row["name"]: row["value"] for row in settings}
            if policy.get("rest_api_enabled") != "1" or policy.get("gravatar_enabled", "0") != "0":
                raise UsersIndexRouteUnavailable("API policy changed")
            if db.execute(
                "SELECT id FROM custom_fields WHERE type = 'UserCustomField' LIMIT 1"
            ).fetchone() is not None:
                raise UsersIndexRouteUnavailable("User custom fields changed")

            actual = db.execute(
                "SELECT id FROM users WHERE type = 'User' AND status = 1 LIMIT ?",
                (MAX_USERS + 1,),
            ).fetchall()
            if (
                len(actual) != expected_count or len(actual) > MAX_USERS
                or any(type(row["id"]) is not int for row in actual)
                or {row["id"] for row in actual} != set(expected_ids)
            ):
                raise UsersIndexRouteUnavailable("Complete user set changed")
            _check_shapes(db, "users", expected_ids, USER_TEXT_COLUMNS, USER_NUMBER_COLUMNS)
            placeholders = ",".join("?" for _ in expected_ids)
            users = db.execute(
                f"SELECT {', '.join(USER_COLUMNS)} FROM users "
                f"WHERE id IN ({placeholders})", expected_ids,
            ).fetchall()
            if len(users) != expected_count:
                raise UsersIndexRouteUnavailable("Approved user set changed")
            by_id = {row["id"]: row for row in users}
            if len(by_id) != expected_count:
                raise UsersIndexRouteUnavailable("User identifiers are ambiguous")
            admin = by_id[expected_admin_id]
            if admin["type"] != "User" or admin["status"] != 1 or admin["admin"] != 1:
                raise UsersIndexRouteUnavailable("Administrator changed")

            email_ids = db.execute(
                f"SELECT id FROM email_addresses WHERE user_id IN ({placeholders}) "
                "AND is_default = 1 LIMIT ?", (*expected_ids, MAX_USERS + 1),
            ).fetchall()
            if len(email_ids) != expected_count or any(
                type(row["id"]) is not int for row in email_ids
            ):
                raise UsersIndexRouteUnavailable("Default email set changed")
            approved_email_ids = tuple(row["id"] for row in email_ids)
            _check_shapes(db, "email_addresses", approved_email_ids, ("address",), ("user_id", "is_default"))
            email_placeholders = ",".join("?" for _ in approved_email_ids)
            emails = db.execute(
                f"SELECT id, user_id, address, is_default FROM email_addresses "
                f"WHERE id IN ({email_placeholders})", approved_email_ids,
            ).fetchall()
            email_by_user: dict[int, sqlite3.Row] = {}
            for email in emails:
                user_id = _id(email["user_id"])
                if (
                    user_id not in by_id or user_id in email_by_user
                    or email["is_default"] != 1
                ):
                    raise UsersIndexRouteUnavailable("Default email changed")
                email_by_user[user_id] = email
            if len(email_by_user) != expected_count:
                raise UsersIndexRouteUnavailable("Default email set changed")

            entries: list[dict[str, object]] = []
            approved: list[object] = [
                "users-index-v1", expected_admin_id, expected_count,
                expected_offset, expected_limit, "rest_api_enabled=1",
                "gravatar_enabled=0", "user_custom_fields=0",
            ]
            for identifier in expected_ids:
                user = by_id[identifier]
                if user["type"] != "User" or _integer(user["status"]) != 1:
                    raise UsersIndexRouteUnavailable("User type or status changed")
                login = _text(user["login"], required=True)
                firstname = _text(user["firstname"])
                lastname = _text(user["lastname"])
                mail = _text(email_by_user[identifier]["address"], required=True)
                admin_flag = _boolean(user["admin"])
                dates = tuple(_timestamp(user[name]) for name in (
                    "created_on", "updated_on", "last_login_on", "passwd_changed_on",
                ))
                twofa_scheme = _text(user["twofa_scheme"])
                email_id = _id(email_by_user[identifier]["id"])
                approved.extend((
                    identifier, "User", 1, login, admin_flag, firstname, lastname,
                    mail, *dates, twofa_scheme, email_id, 1,
                ))
                entries.append({
                    "id": identifier,
                    "login": login,
                    "admin": admin_flag,
                    "firstname": firstname,
                    "lastname": lastname,
                    "mail": mail,
                    "created_on": dates[0],
                    "updated_on": dates[1],
                    "last_login_on": dates[2],
                    "passwd_changed_on": dates[3],
                    "twofa_scheme": twofa_scheme,
                    "status": 1,
                })
            if _digest(approved) != expected_digest:
                raise UsersIndexRouteUnavailable("Users index approval changed")
            serialized = json.dumps(
                {"users": entries, "total_count": expected_count,
                 "offset": expected_offset, "limit": expected_limit},
                ensure_ascii=False, allow_nan=False, separators=(",", ":"),
            )
            for character, escape in (
                ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
            ):
                serialized = serialized.replace(character, escape)
            body = serialized.encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise UsersIndexRouteUnavailable("Users index JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise UsersIndexRouteUnavailable("Users index database changed during read")
        return body
    except UsersIndexRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError, KeyError,
    ) as exc:
        raise UsersIndexRouteUnavailable("Users index database is unavailable") from exc
