# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved anonymous role-list XML or JSON response."""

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

MAX_ROWS = 256
MAX_TEXT_BYTES = 4096
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class RolesXmlUnavailable(ValueError):
    """The approved role-list XML cannot be reproduced safely."""


def _digest(values: list[object]) -> str:
    result = bytearray()
    for value in values:
        if type(value) is int and value >= 0:
            result.extend(f"I{value}:".encode("ascii"))
        elif isinstance(value, str):
            encoded = value.encode("utf-8")
            result.extend(f"S{len(encoded)}:".encode("ascii") + encoded)
        else:
            raise RolesXmlUnavailable("Invalid approval value")
    return hashlib.sha256(result).hexdigest()


def _name(value: object, byte_count: object) -> str:
    if not isinstance(value, str) or not value:
        raise RolesXmlUnavailable("Invalid role name")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as exc:
        raise RolesXmlUnavailable("Invalid role encoding") from exc
    if (
        type(byte_count) is not int or len(encoded) != byte_count
        or len(encoded) > MAX_TEXT_BYTES
        or any(
            not (
                " " <= character <= "\ud7ff"
                or "\ue000" <= character <= "\ufffd"
                or "\U00010000" <= character <= "\U0010ffff"
            ) or "\u0080" <= character <= "\u009f"
            for character in value
        )
    ):
        raise RolesXmlUnavailable("Unsupported role name")
    return value


def roles_xml(
    database_path: Path, *, expected_anonymous_id: int, expected_count: int,
    expected_digest: str, as_json: bool = False,
) -> bytes:
    """Read one bounded query-only SQLite snapshot and emit native Builder XML."""
    if type(expected_anonymous_id) is not int or not 0 < expected_anonymous_id <= 2**63 - 1:
        raise RolesXmlUnavailable("Invalid anonymous identity")
    if type(expected_count) is not int or not 0 <= expected_count <= MAX_ROWS:
        raise RolesXmlUnavailable("Invalid role count")
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise RolesXmlUnavailable("Invalid approval digest")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise RolesXmlUnavailable("UTC is required")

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
                raise RolesXmlUnavailable("Unsupported SQLite journal mode")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('rest_api_enabled', 'login_required') ORDER BY name, id LIMIT 3"
            ).fetchall()
            if [(row["name"], row["value"]) for row in settings] != [
                ("login_required", "0"), ("rest_api_enabled", "1"),
            ]:
                raise RolesXmlUnavailable("API or login setting changed")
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
                raise RolesXmlUnavailable("Anonymous identity changed")
            rows = database.execute(
                "SELECT id, position, builtin, "
                "length(CAST(name AS BLOB)) AS name_bytes, "
                "substr(name, 1, ?) AS name "
                "FROM roles WHERE builtin = 0 ORDER BY position LIMIT ?",
                (MAX_TEXT_BYTES + 1, MAX_ROWS + 1),
            ).fetchall()
            if len(rows) != expected_count or len(rows) > MAX_ROWS:
                raise RolesXmlUnavailable("Role count changed")

            values: list[object] = [
                "roles-json-v1" if as_json else "roles-xml-v1", expected_anonymous_id,
                "login_required=0", "rest_api_enabled=1", len(rows),
            ]
            items = []
            previous_position = -1
            for row in rows:
                identifier = row["id"]
                position = row["position"]
                builtin = row["builtin"]
                if type(identifier) is not int or not 0 < identifier <= 2**63 - 1:
                    raise RolesXmlUnavailable("Invalid role identifier")
                if (
                    type(position) is not int or not 0 <= position <= 2**63 - 1
                    or position <= previous_position or type(builtin) is not int or builtin != 0
                ):
                    raise RolesXmlUnavailable("Invalid role order or type")
                previous_position = position
                name = _name(row["name"], row["name_bytes"])
                values.extend((identifier, position, builtin, name, name))
                items.append({"id": identifier, "name": name})
            if _digest(values) != expected_digest:
                raise RolesXmlUnavailable("Approved role list changed")
            if as_json:
                body = role_json_bytes({"roles": items})
            else:
                parts = ['<?xml version="1.0" encoding="UTF-8"?><roles type="array">']
                for item in items:
                    identifier, name = item["id"], item["name"]
                    escaped = name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                    parts.append(f"<role><id>{identifier}</id><name>{escaped}</name></role>")
                parts.append("</roles>")
                body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise RolesXmlUnavailable("Role response body is too large")
        if _sqlite_file(database_path) != identity:
            raise RolesXmlUnavailable("SQLite file changed during read")
        return body
    except RolesXmlUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise RolesXmlUnavailable("Role snapshot unavailable") from exc
