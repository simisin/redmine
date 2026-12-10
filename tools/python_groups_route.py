#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Build bounded group-index and group-detail JSON from guarded SQLite reads."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_GROUPS_JSON_BYTES = 64 * 1024
MAX_GROUP_DETAIL_JSON_BYTES = 64 * 1024
MAX_GROUPS = 256
MAX_NAME_BYTES = 4096
MAX_NAME_CHARACTERS = MAX_NAME_BYTES + 1
SQLITE_READ_SECONDS = 0.25


class GroupsRouteUnavailable(ValueError):
    """The Python group candidate cannot replace the Rails response."""


def _name(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) >= MAX_NAME_CHARACTERS
        or len(value.encode("utf-8")) > MAX_NAME_BYTES
    ):
        raise GroupsRouteUnavailable("Group name is unsupported")
    return value


def group_scalars(
    database_path: Path, *, require_no_custom_fields: bool = False
) -> list[dict[str, object]]:
    """Read ordinary groups in Rails order from guarded, read-only SQLite."""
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
                raise GroupsRouteUnavailable("Group database journal mode is unsupported")
            database.execute("BEGIN")
            if require_no_custom_fields and database.execute(
                "SELECT 1 FROM custom_fields WHERE type = ? LIMIT 1",
                ("GroupCustomField",),
            ).fetchone():
                raise GroupsRouteUnavailable("Group custom fields require Rails")
            rows = database.execute(
                "SELECT id, substr(lastname, 1, ?) AS name "
                "FROM users WHERE type = ? ORDER BY lastname LIMIT ?",
                (MAX_NAME_CHARACTERS, "Group", MAX_GROUPS + 1),
            ).fetchall()
        if len(rows) > MAX_GROUPS:
            raise GroupsRouteUnavailable("Group count exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise GroupsRouteUnavailable("Group database changed during read")
        result: list[dict[str, object]] = []
        seen_names: set[str] = set()
        for row in rows:
            identifier = row["id"]
            if type(identifier) is not int or not 0 < identifier <= 2**63 - 1:
                raise GroupsRouteUnavailable("Group ID is invalid")
            name = _name(row["name"])
            if require_no_custom_fields and name in seen_names:
                raise GroupsRouteUnavailable("Group ordering is ambiguous")
            seen_names.add(name)
            result.append({"id": identifier, "name": name})
        return result
    except (
        ProjectRouteUnavailable,
        OSError,
        sqlite3.Error,
        UnicodeError,
        OverflowError,
        RuntimeError,
    ) as exc:
        raise GroupsRouteUnavailable("Group database is unavailable") from exc


def groups_json(database_path: Path) -> bytes:
    """Render the complete ordinary-group JSON body without a Rails oracle."""
    try:
        body = _rails_json_bytes(
            {"groups": group_scalars(database_path, require_no_custom_fields=True)},
        )
    except GroupsRouteUnavailable:
        raise
    except (ValueError, UnicodeError, RecursionError, TypeError, OverflowError) as exc:
        raise GroupsRouteUnavailable("Python group JSON is unavailable") from exc
    if len(body) > MAX_GROUPS_JSON_BYTES:
        raise GroupsRouteUnavailable("Python group JSON exceeds the limit")
    return body


def group_detail_json(database_path: Path, *, group_id: int) -> bytes:
    """Render one ordinary group from a guarded, read-only SQLite snapshot."""
    if type(group_id) is not int or not 0 < group_id <= 2**63 - 1:
        raise GroupsRouteUnavailable("Group ID is invalid")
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
                raise GroupsRouteUnavailable("Group database journal mode is unsupported")
            database.execute("BEGIN")
            if database.execute(
                "SELECT 1 FROM custom_fields WHERE type = ? LIMIT 1",
                ("GroupCustomField",),
            ).fetchone():
                raise GroupsRouteUnavailable("Group custom fields require Rails")
            rows = database.execute(
                "SELECT id, type, substr(lastname, 1, ?) AS name "
                "FROM users WHERE id = ? LIMIT 2",
                (MAX_NAME_CHARACTERS, group_id),
            ).fetchall()
        if _sqlite_file(database_path) != identity:
            raise GroupsRouteUnavailable("Group database changed during read")
        if len(rows) != 1 or type(rows[0]["id"]) is not int or rows[0]["id"] != group_id:
            raise GroupsRouteUnavailable("Ordinary group is unavailable")
        if rows[0]["type"] != "Group":
            raise GroupsRouteUnavailable("Ordinary group is unavailable")
        body = _rails_json_bytes({"group": {"id": group_id, "name": _name(rows[0]["name"])}})
    except GroupsRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable,
        OSError,
        sqlite3.Error,
        UnicodeError,
        OverflowError,
        RuntimeError,
        ValueError,
        TypeError,
    ) as exc:
        raise GroupsRouteUnavailable("Group detail database is unavailable") from exc
    if len(body) > MAX_GROUP_DETAIL_JSON_BYTES:
        raise GroupsRouteUnavailable("Group detail JSON exceeds the limit")
    return body


def _rails_json_bytes(value: object) -> bytes:
    serialized = json.dumps(
        value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    for character, escape in (
        ("&", "\\u0026"),
        ("<", "\\u003c"),
        (">", "\\u003e"),
        ("\u2028", "\\u2028"),
        ("\u2029", "\\u2029"),
    ):
        serialized = serialized.replace(character, escape)
    return serialized.encode("utf-8")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise GroupsRouteUnavailable("Rails group JSON has duplicate keys")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise GroupsRouteUnavailable("Rails group JSON has a nonstandard value")


def groups_json_with_oracle(database_path: Path, oracle_body: bytes) -> bytes:
    """Preserve Rails extensions while rebuilding verified group fields."""
    if len(oracle_body) > MAX_GROUPS_JSON_BYTES:
        raise GroupsRouteUnavailable("Rails group JSON exceeds the limit")
    try:
        oracle = json.loads(
            oracle_body,
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
        scalars = group_scalars(database_path)
    except (ValueError, UnicodeError, RecursionError, TypeError) as exc:
        raise GroupsRouteUnavailable("Rails group JSON is unavailable") from exc
    if not isinstance(oracle, dict) or not isinstance(oracle.get("groups"), list):
        raise GroupsRouteUnavailable("Rails group list is unavailable")
    groups = oracle["groups"]
    if len(groups) != len(scalars):
        raise GroupsRouteUnavailable("Rails group count differs")
    for actual, expected in zip(groups, scalars, strict=True):
        if not isinstance(actual, dict):
            raise GroupsRouteUnavailable("Rails group entry is invalid")
        for key, value in expected.items():
            if key not in actual or type(actual[key]) is not type(value) or actual[key] != value:
                raise GroupsRouteUnavailable("Rails group values differ")
            actual[key] = value
    try:
        rebuilt = json.dumps(
            oracle, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError, TypeError, OverflowError) as exc:
        raise GroupsRouteUnavailable("Python group JSON is unavailable") from exc
    if len(rebuilt) > MAX_GROUPS_JSON_BYTES:
        raise GroupsRouteUnavailable("Python group JSON exceeds the limit")
    return rebuilt
