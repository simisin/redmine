# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a bounded issue API candidate after Rails has authorized the request."""

from __future__ import annotations

import json
import math
import sqlite3
import time
from contextlib import closing
from datetime import date
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ISSUE_JSON_BYTES = 64 * 1024
MAX_FIELD_CHARACTERS = MAX_ISSUE_JSON_BYTES + 1
SQLITE_READ_SECONDS = 0.25

SCALAR_FIELDS = (
    "id",
    "subject",
    "description",
    "start_date",
    "due_date",
    "done_ratio",
    "is_private",
    "estimated_hours",
)
ASSOCIATION_FIELDS = {
    "project_id": "project",
    "tracker_id": "tracker",
    "status_id": "status",
    "priority_id": "priority",
    "author_id": "author",
    "assigned_to_id": "assigned_to",
}


class IssueRouteUnavailable(ValueError):
    """The Python issue candidate cannot safely replace the Rails response."""


def _text(value: object, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if (
        not isinstance(value, str)
        or (required and not value)
        or len(value) >= MAX_FIELD_CHARACTERS
        or len(value.encode("utf-8")) > MAX_ISSUE_JSON_BYTES
    ):
        raise IssueRouteUnavailable("Issue text is unsupported")
    return value


def _date(value: object) -> str | None:
    value = _text(value)
    if value is None:
        return None
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except ValueError as exc:
        raise IssueRouteUnavailable("Issue date is unsupported") from exc
    return value


def _optional_id(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise IssueRouteUnavailable("Issue association ID is invalid")
    return value


def issue_scalars(database_path: Path, issue_id: int) -> dict[str, object]:
    """Read a small issue projection from a guarded, read-only live SQLite file."""
    if type(issue_id) is not int or not 0 < issue_id <= 2**63 - 1:
        raise IssueRouteUnavailable("Issue ID is invalid")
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
                raise IssueRouteUnavailable("Issue database journal mode is unsupported")
            row = database.execute(
                "SELECT id, substr(subject, 1, ?) AS subject, "
                "substr(description, 1, ?) AS description, "
                "substr(start_date, 1, ?) AS start_date, "
                "substr(due_date, 1, ?) AS due_date, done_ratio, is_private, "
                "estimated_hours, project_id, tracker_id, status_id, priority_id, "
                "author_id, assigned_to_id FROM issues WHERE id = ?",
                (MAX_FIELD_CHARACTERS,) * 4 + (issue_id,),
            ).fetchone()
        if row is None:
            raise IssueRouteUnavailable("Issue is absent")
        if _sqlite_file(database_path) != identity:
            raise IssueRouteUnavailable("Issue database changed during read")
        if type(row["id"]) is not int or row["id"] != issue_id:
            raise IssueRouteUnavailable("Issue ID differs")
        if type(row["done_ratio"]) is not int or not 0 <= row["done_ratio"] <= 100:
            raise IssueRouteUnavailable("Issue completion ratio is invalid")
        if type(row["is_private"]) is not int or row["is_private"] not in (0, 1):
            raise IssueRouteUnavailable("Issue privacy value is invalid")
        estimated = row["estimated_hours"]
        if estimated is not None and (
            type(estimated) not in (int, float)
            or not math.isfinite(estimated)
            or estimated < 0
        ):
            raise IssueRouteUnavailable("Issue estimate is invalid")
        result: dict[str, object] = {
            "id": row["id"],
            "subject": _text(row["subject"], required=True),
            "description": _text(row["description"]),
            "start_date": _date(row["start_date"]),
            "due_date": _date(row["due_date"]),
            "done_ratio": row["done_ratio"],
            "is_private": bool(row["is_private"]),
            "estimated_hours": estimated,
        }
        result.update(
            (foreign_key, _optional_id(row[foreign_key]))
            for foreign_key in ASSOCIATION_FIELDS
        )
        return result
    except (ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError, OverflowError, RuntimeError) as exc:
        raise IssueRouteUnavailable("Issue database is unavailable") from exc


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise IssueRouteUnavailable("Rails issue JSON has duplicate keys")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise IssueRouteUnavailable("Rails issue JSON has a nonstandard value")


def issue_json_with_oracle(
    database_path: Path, issue_id: int, oracle_body: bytes
) -> bytes:
    """Keep Rails-owned fields while rebuilding verified issue fields in Python."""
    if len(oracle_body) > MAX_ISSUE_JSON_BYTES:
        raise IssueRouteUnavailable("Rails issue JSON exceeds the candidate limit")
    try:
        oracle = json.loads(
            oracle_body,
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
        scalars = issue_scalars(database_path, issue_id)
    except (ValueError, UnicodeError, RecursionError, TypeError) as exc:
        raise IssueRouteUnavailable("Rails issue JSON is unavailable") from exc
    if not isinstance(oracle, dict) or not isinstance(oracle.get("issue"), dict):
        raise IssueRouteUnavailable("Rails issue object is unavailable")
    issue = oracle["issue"]
    for key in SCALAR_FIELDS:
        value = scalars[key]
        if key not in issue or type(issue[key]) is not type(value) or issue[key] != value:
            raise IssueRouteUnavailable("Rails issue scalar values differ")
        issue[key] = value
    for foreign_key, association in ASSOCIATION_FIELDS.items():
        expected = scalars[foreign_key]
        actual = issue.get(association)
        if expected is None:
            if actual is not None:
                raise IssueRouteUnavailable("Rails issue association differs")
        elif (
            not isinstance(actual, dict)
            or type(actual.get("id")) is not int
            or actual["id"] != expected
        ):
            raise IssueRouteUnavailable("Rails issue association differs")
        else:
            actual["id"] = expected
    try:
        rebuilt = json.dumps(oracle, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    except (ValueError, UnicodeError, RecursionError, TypeError, OverflowError) as exc:
        raise IssueRouteUnavailable("Python issue JSON is unavailable") from exc
    if len(rebuilt) > MAX_ISSUE_JSON_BYTES:
        raise IssueRouteUnavailable("Python issue JSON exceeds the candidate limit")
    return rebuilt
