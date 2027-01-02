# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one Rails-approved anonymous ordinary-role XML or JSON response."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file
from python_roles_route import role_json_bytes
from python_roles_xml_route import _name

MAX_ID = 2**63 - 1
MAX_PERMISSION_RAW_BYTES = 16 * 1024
MAX_PERMISSIONS = 256
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
PERMISSION = re.compile(r":([a-z0-9_]+)", re.ASCII)
VISIBILITIES = (
    frozenset(("all", "default", "own")),
    frozenset(("all", "own")),
    frozenset(("all", "members_of_visible_projects")),
)


class RoleDetailXmlUnavailable(ValueError):
    """The approved role cannot be reproduced safely."""


def _typed_digest(values: list[object]) -> str:
    data = bytearray()
    for value in values:
        if value is None:
            data.extend(b"N")
        elif value is True:
            data.extend(b"T")
        elif value is False:
            data.extend(b"F")
        elif type(value) is int and value >= 0:
            data.extend(f"I{value}:".encode("ascii"))
        elif isinstance(value, str):
            encoded = value.encode("utf-8")
            data.extend(f"S{len(encoded)}:".encode("ascii") + encoded)
        else:
            raise RoleDetailXmlUnavailable("Invalid approval value")
    return hashlib.sha256(data).hexdigest()


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def role_detail_xml(
    database_path: Path, role_id: int, *, expected_anonymous_id: int,
    expected_role_id: int, expected_digest: str, as_json: bool = False,
) -> bytes:
    """Read one query-only SQLite/WAL snapshot and render native Builder XML."""
    if any(type(value) is not int or not 0 < value <= MAX_ID for value in (
        role_id, expected_anonymous_id, expected_role_id,
    )) or role_id != expected_role_id:
        raise RoleDetailXmlUnavailable("Invalid role or anonymous identity")
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise RoleDetailXmlUnavailable("Invalid approval digest")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise RoleDetailXmlUnavailable("UTC is required")

    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=READ_SECONDS)) as database:
            database.execute("PRAGMA query_only = ON")
            database.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            database.row_factory = sqlite3.Row
            if database.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise RoleDetailXmlUnavailable("Unsupported SQLite journal mode")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('rest_api_enabled', 'login_required') ORDER BY name, id LIMIT 3"
            ).fetchall()
            if [(row["name"], row["value"]) for row in settings] != [
                ("login_required", "0"), ("rest_api_enabled", "1"),
            ]:
                raise RoleDetailXmlUnavailable("API or login setting changed")
            anonymous = database.execute(
                "SELECT id, type, status, lastname FROM users WHERE id = ?",
                (expected_anonymous_id,),
            ).fetchone()
            if anonymous is None or (
                anonymous["id"] != expected_anonymous_id
                or anonymous["type"] != "AnonymousUser"
                or anonymous["status"] != 0
                or anonymous["lastname"] != "Anonymous"
            ):
                raise RoleDetailXmlUnavailable("Anonymous principal changed")
            row = database.execute(
                "SELECT id, builtin, length(CAST(name AS BLOB)) AS name_bytes, "
                "substr(name, 1, 4097) AS name, assignable, "
                "issues_visibility, time_entries_visibility, users_visibility, "
                "length(CAST(permissions AS BLOB)) AS permissions_bytes, "
                "substr(permissions, 1, 16385) AS permissions "
                "FROM roles WHERE id = ?", (role_id,),
            ).fetchone()
            if row is None or row["id"] != role_id or type(row["builtin"]) is not int or row["builtin"] != 0:
                raise RoleDetailXmlUnavailable("Role changed")
            try:
                name = _name(row["name"], row["name_bytes"])
            except ValueError as exc:
                raise RoleDetailXmlUnavailable("Unsupported role name") from exc
            raw_assignable = row["assignable"]
            if type(raw_assignable) is not int or raw_assignable not in (0, 1):
                raise RoleDetailXmlUnavailable("Unsupported assignable value")
            assignable = bool(raw_assignable)
            visibility = [row[key] for key in (
                "issues_visibility", "time_entries_visibility", "users_visibility",
            )]
            if any(type(value) is not str or value not in choices or len(value.encode("utf-8")) > 128
                   for value, choices in zip(visibility, VISIBILITIES, strict=True)):
                raise RoleDetailXmlUnavailable("Unsupported visibility")
            raw_permissions = row["permissions"]
            permission_bytes = row["permissions_bytes"]
            if raw_permissions is None:
                if permission_bytes is not None:
                    raise RoleDetailXmlUnavailable("Invalid null permissions")
                permissions: list[str] = []
            elif (type(raw_permissions) is str and type(permission_bytes) is int
                  and len(raw_permissions.encode("utf-8")) == permission_bytes
                  and permission_bytes <= MAX_PERMISSION_RAW_BYTES):
                permissions = PERMISSION.findall(raw_permissions)
            else:
                raise RoleDetailXmlUnavailable("Unsupported permissions storage")
            if len(permissions) > MAX_PERMISSIONS or any(len(value) > 128 for value in permissions):
                raise RoleDetailXmlUnavailable("Permission list exceeds the bound")
            values: list[object] = [
                "role-detail-json-v1" if as_json else "role-detail-xml-v1", expected_anonymous_id, role_id,
                "login_required=0", "rest_api_enabled=1", 0,
                name, name, assignable, *visibility, raw_permissions,
                len(permissions), *permissions,
            ]
            if _typed_digest(values) != expected_digest:
                raise RoleDetailXmlUnavailable("Approved role changed")
            if as_json:
                body = role_json_bytes({"role": {
                    "id": role_id, "name": name, "assignable": assignable,
                    "issues_visibility": visibility[0], "time_entries_visibility": visibility[1],
                    "users_visibility": visibility[2], "permissions": permissions,
                }})
            else:
                parts = [
                    '<?xml version="1.0" encoding="UTF-8"?><role>',
                    f"<id>{role_id}</id><name>{_escape(name)}</name>",
                    f"<assignable>{str(assignable).lower()}</assignable>",
                    f"<issues_visibility>{visibility[0]}</issues_visibility>",
                    f"<time_entries_visibility>{visibility[1]}</time_entries_visibility>",
                    f"<users_visibility>{visibility[2]}</users_visibility>",
                    '<permissions type="array">',
                ]
                parts.extend(f"<permission>{value}</permission>" for value in permissions)
                parts.append("</permissions></role>")
                body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise RoleDetailXmlUnavailable("Role response body exceeds the bound")
        if _sqlite_file(database_path) != identity:
            raise RoleDetailXmlUnavailable("SQLite identity changed")
        return body
    except RoleDetailXmlUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise RoleDetailXmlUnavailable("Role snapshot unavailable") from exc
