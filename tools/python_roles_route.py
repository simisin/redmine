# SPDX-License-Identifier: GPL-2.0-or-later
"""Render the bounded Redmine role-list API response from guarded SQLite."""

from __future__ import annotations

import json
import hashlib
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ROLES_JSON_BYTES = 64 * 1024
MAX_ROLES = 256
MAX_NAME_BYTES = 4096
MAX_NAME_CHARACTERS = MAX_NAME_BYTES + 1
MAX_ID = 2**63 - 1
SQLITE_READ_SECONDS = 0.25
MAX_ROLE_DETAIL_JSON_BYTES = 64 * 1024
MAX_PERMISSION_RAW_BYTES = 16 * 1024
MAX_PERMISSIONS = 256
MAX_VISIBILITY_BYTES = 128
PERMISSION_PATTERN = re.compile(r":([a-z0-9_]+)")


class RolesRouteUnavailable(ValueError):
    """The Python role list cannot safely replace Rails."""


def _role_detail_digest(values: tuple[object, ...]) -> str:
    """Bind typed JSON values and the ordered permission count to Rails approval."""
    encoded = bytearray()
    for value in values:
        if value is None:
            encoded.extend(b"N")
        elif value is True:
            encoded.extend(b"T")
        elif value is False:
            encoded.extend(b"F")
        elif type(value) is int and value >= 0:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif isinstance(value, str):
            part = value.encode("utf-8")
            encoded.extend(f"S{len(part)}:".encode("ascii") + part)
        else:
            raise RolesRouteUnavailable("Role approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def role_detail_json(
    database_path: Path,
    role_id: int,
    *,
    expected_role_id: int,
    expected_admin_id: int,
    expected_digest: str,
) -> bytes:
    """Render one Rails-approved ordinary role from a guarded SQLite snapshot."""
    if any(type(value) is not int or not 0 < value <= MAX_ID for value in (
        role_id, expected_role_id, expected_admin_id,
    )) or role_id != expected_role_id:
        raise RolesRouteUnavailable("Approved role identifier is invalid")
    if not isinstance(expected_digest, str) or re.fullmatch(r"[0-9a-f]{64}", expected_digest) is None:
        raise RolesRouteUnavailable("Approved role digest is invalid")

    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)) as database:
            database.execute("PRAGMA query_only = ON")
            database.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            database.row_factory = sqlite3.Row
            if database.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise RolesRouteUnavailable("Role database journal mode is unsupported")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT value FROM settings WHERE name = 'rest_api_enabled' "
                "ORDER BY id DESC LIMIT 2"
            ).fetchall()
            if len(settings) != 1 or settings[0]["value"] != "1":
                raise RolesRouteUnavailable("REST API setting changed")
            admin = database.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ?",
                (expected_admin_id,),
            ).fetchone()
            if admin is None or (
                type(admin["id"]) is not int or admin["id"] != expected_admin_id
                or admin["type"] != "User" or admin["status"] != 1 or admin["admin"] != 1
            ):
                raise RolesRouteUnavailable("Administrator changed")
            role = database.execute(
                "SELECT id, builtin, substr(name, 1, ?) AS name, assignable, "
                "substr(issues_visibility, 1, ?) AS issues_visibility, "
                "substr(time_entries_visibility, 1, ?) AS time_entries_visibility, "
                "substr(users_visibility, 1, ?) AS users_visibility, "
                "substr(permissions, 1, ?) AS permissions "
                "FROM roles WHERE id = ?",
                (MAX_NAME_CHARACTERS, MAX_VISIBILITY_BYTES + 1,
                 MAX_VISIBILITY_BYTES + 1, MAX_VISIBILITY_BYTES + 1,
                 MAX_PERMISSION_RAW_BYTES + 1, role_id),
            ).fetchone()
            if role is None or (
                type(role["id"]) is not int or role["id"] != role_id
                or type(role["builtin"]) is not int or role["builtin"] != 0
            ):
                raise RolesRouteUnavailable("Role changed")
            name = role["name"]
            if not isinstance(name, str) or not name or len(name.encode("utf-8")) > MAX_NAME_BYTES:
                raise RolesRouteUnavailable("Role name is unsupported")
            raw_assignable = role["assignable"]
            if raw_assignable is None:
                assignable = None
            elif type(raw_assignable) is int and raw_assignable in (0, 1):
                assignable = bool(raw_assignable)
            else:
                raise RolesRouteUnavailable("Role assignable flag is unsupported")
            visibility = tuple(role[column] for column in (
                "issues_visibility", "time_entries_visibility", "users_visibility",
            ))
            if any(value is not None and (
                not isinstance(value, str) or len(value.encode("utf-8")) > MAX_VISIBILITY_BYTES
            ) for value in visibility):
                raise RolesRouteUnavailable("Role visibility is unsupported")
            raw_permissions = role["permissions"]
            if raw_permissions is None:
                permissions = []
            elif isinstance(raw_permissions, str) and len(raw_permissions.encode("utf-8")) <= MAX_PERMISSION_RAW_BYTES:
                permissions = PERMISSION_PATTERN.findall(raw_permissions)
            else:
                raise RolesRouteUnavailable("Role permissions are unsupported")
            if len(permissions) > MAX_PERMISSIONS or any(len(p) > 128 for p in permissions):
                raise RolesRouteUnavailable("Role permissions exceed the limit")
            fields = (name, assignable, *visibility, len(permissions), *permissions)
            if _role_detail_digest(fields) != expected_digest:
                raise RolesRouteUnavailable("Role approval changed")
            serialized = json.dumps({"role": {
                "id": role_id, "name": name, "assignable": assignable,
                "issues_visibility": visibility[0],
                "time_entries_visibility": visibility[1],
                "users_visibility": visibility[2], "permissions": permissions,
            }}, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            for character, escape in (
                ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
            ):
                serialized = serialized.replace(character, escape)
            body = serialized.encode("utf-8")
            if len(body) > MAX_ROLE_DETAIL_JSON_BYTES:
                raise RolesRouteUnavailable("Role detail JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise RolesRouteUnavailable("Role database changed during read")
        return body
    except RolesRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise RolesRouteUnavailable("Role database is unavailable") from exc


def roles_json(database_path: Path) -> bytes:
    """Build `Role.givable` core JSON after Rails handles API access policy."""
    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)) as database:
            database.execute("PRAGMA query_only = ON")
            database.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            database.row_factory = sqlite3.Row
            if database.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal"
            }:
                raise RolesRouteUnavailable("Role database journal mode is unsupported")
            database.execute("BEGIN")
            rows = database.execute(
                "SELECT id, position, substr(name, 1, ?) AS name, builtin "
                "FROM roles WHERE builtin = 0 ORDER BY position LIMIT ?",
                (MAX_NAME_CHARACTERS, MAX_ROLES + 1),
            ).fetchall()
        if len(rows) > MAX_ROLES:
            raise RolesRouteUnavailable("Role count exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise RolesRouteUnavailable("Role database changed during read")

        roles: list[dict[str, object]] = []
        seen_positions: set[int] = set()
        for row in rows:
            identifier = row["id"]
            position = row["position"]
            name = row["name"]
            if type(identifier) is not int or not 0 < identifier <= MAX_ID:
                raise RolesRouteUnavailable("Role ID is invalid")
            if type(row["builtin"]) is not int or row["builtin"] != 0:
                raise RolesRouteUnavailable("Role type is invalid")
            if (
                type(position) is not int
                or not 0 < position <= MAX_ID
                or position in seen_positions
            ):
                raise RolesRouteUnavailable("Role order is ambiguous")
            seen_positions.add(position)
            if (
                not isinstance(name, str)
                or not name
                or len(name) >= MAX_NAME_CHARACTERS
                or len(name.encode("utf-8")) > MAX_NAME_BYTES
            ):
                raise RolesRouteUnavailable("Role name is unsupported")
            roles.append({"id": identifier, "name": name})

        serialized = json.dumps(
            {"roles": roles}, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        for character, escape in (
            ("&", "\\u0026"),
            ("<", "\\u003c"),
            (">", "\\u003e"),
            ("\u2028", "\\u2028"),
            ("\u2029", "\\u2029"),
        ):
            serialized = serialized.replace(character, escape)
        body = serialized.encode("utf-8")
        if len(body) > MAX_ROLES_JSON_BYTES:
            raise RolesRouteUnavailable("Role JSON exceeds the limit")
        return body
    except RolesRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable,
        OSError,
        sqlite3.Error,
        UnicodeError,
        OverflowError,
        RuntimeError,
        TypeError,
    ) as exc:
        raise RolesRouteUnavailable("Role database is unavailable") from exc
