# SPDX-License-Identifier: GPL-2.0-or-later
"""Render the bounded Redmine role-list API response from guarded SQLite."""

from __future__ import annotations

import json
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


class RolesRouteUnavailable(ValueError):
    """The Python role list cannot safely replace Rails."""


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
