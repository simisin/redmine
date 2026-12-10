# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a bounded issue status API candidate after Rails has handled a request."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ISSUE_STATUS_JSON_BYTES = 64 * 1024
MAX_FIELD_CHARACTERS = MAX_ISSUE_STATUS_JSON_BYTES + 1
MAX_STATUSES = 256
SQLITE_READ_SECONDS = 0.25


class IssueStatusRouteUnavailable(ValueError):
    """The Python issue status candidate cannot replace the Rails response."""


def _text(value: object, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if (
        not isinstance(value, str)
        or (required and not value)
        or len(value) >= MAX_FIELD_CHARACTERS
        or len(value.encode("utf-8")) > MAX_ISSUE_STATUS_JSON_BYTES
    ):
        raise IssueStatusRouteUnavailable("Issue status text is unsupported")
    return value


def issue_status_scalars(database_path: Path) -> list[dict[str, object]]:
    """Read a small ordered list from a guarded, read-only live SQLite file."""
    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(
            sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)
        ) as database:
            database.execute("PRAGMA query_only = ON")
            database.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            database.row_factory = sqlite3.Row
            if database.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete",
                "persist",
                "truncate",
                "wal",
            }:
                raise IssueStatusRouteUnavailable(
                    "Issue status database journal mode is unsupported"
                )
            rows = database.execute(
                "SELECT id, substr(name, 1, ?) AS name, is_closed, "
                "substr(description, 1, ?) AS description "
                "FROM issue_statuses ORDER BY position LIMIT ?",
                (MAX_FIELD_CHARACTERS, MAX_FIELD_CHARACTERS, MAX_STATUSES + 1),
            ).fetchall()
        if len(rows) > MAX_STATUSES:
            raise IssueStatusRouteUnavailable("Issue status count exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise IssueStatusRouteUnavailable(
                "Issue status database changed during read"
            )
        result: list[dict[str, object]] = []
        for row in rows:
            identifier = row["id"]
            is_closed = row["is_closed"]
            if (
                type(identifier) is not int
                or not 0 < identifier <= 2**63 - 1
                or type(is_closed) is not int
                or is_closed not in (0, 1)
            ):
                raise IssueStatusRouteUnavailable("Issue status values are invalid")
            result.append(
                {
                    "id": identifier,
                    "name": _text(row["name"], required=True),
                    "is_closed": bool(is_closed),
                    "description": _text(row["description"]),
                }
            )
        return result
    except (
        ProjectRouteUnavailable,
        OSError,
        sqlite3.Error,
        UnicodeError,
        OverflowError,
        RuntimeError,
    ) as exc:
        raise IssueStatusRouteUnavailable("Issue status database is unavailable") from exc


def issue_status_json(database_path: Path) -> bytes:
    """Render the complete core issue-status API document without a Rails body."""
    try:
        serialized = json.dumps(
            {"issue_statuses": issue_status_scalars(database_path)},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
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
    except IssueStatusRouteUnavailable:
        raise
    except (ValueError, UnicodeError, RecursionError, TypeError, OverflowError) as exc:
        raise IssueStatusRouteUnavailable("Python issue status JSON is unavailable") from exc
    if len(body) > MAX_ISSUE_STATUS_JSON_BYTES:
        raise IssueStatusRouteUnavailable("Python issue status JSON exceeds the limit")
    return body


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise IssueStatusRouteUnavailable("Rails issue status JSON has duplicate keys")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise IssueStatusRouteUnavailable("Rails issue status JSON has a nonstandard value")


def issue_status_json_with_oracle(database_path: Path, oracle_body: bytes) -> bytes:
    """Preserve Rails-owned fields while rebuilding verified issue status fields."""
    if len(oracle_body) > MAX_ISSUE_STATUS_JSON_BYTES:
        raise IssueStatusRouteUnavailable("Rails issue status JSON exceeds the limit")
    try:
        oracle = json.loads(
            oracle_body,
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
        scalars = issue_status_scalars(database_path)
    except (ValueError, UnicodeError, RecursionError, TypeError) as exc:
        raise IssueStatusRouteUnavailable("Rails issue status JSON is unavailable") from exc
    if not isinstance(oracle, dict) or not isinstance(
        oracle.get("issue_statuses"), list
    ):
        raise IssueStatusRouteUnavailable("Rails issue status list is unavailable")
    statuses = oracle["issue_statuses"]
    if len(statuses) != len(scalars):
        raise IssueStatusRouteUnavailable("Rails issue status count differs")
    for actual, expected in zip(statuses, scalars, strict=True):
        if not isinstance(actual, dict):
            raise IssueStatusRouteUnavailable("Rails issue status entry is invalid")
        for key, value in expected.items():
            if key not in actual or type(actual[key]) is not type(value) or actual[key] != value:
                raise IssueStatusRouteUnavailable("Rails issue status values differ")
            actual[key] = value
    try:
        rebuilt = json.dumps(
            oracle, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError, TypeError, OverflowError) as exc:
        raise IssueStatusRouteUnavailable("Python issue status JSON is unavailable") from exc
    if len(rebuilt) > MAX_ISSUE_STATUS_JSON_BYTES:
        raise IssueStatusRouteUnavailable("Python issue status JSON exceeds the limit")
    return rebuilt
