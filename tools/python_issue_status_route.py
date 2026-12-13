# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a bounded issue status API candidate after Rails has handled a request."""

from __future__ import annotations

import json
import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ISSUE_STATUS_JSON_BYTES = 64 * 1024
MAX_FIELD_CHARACTERS = MAX_ISSUE_STATUS_JSON_BYTES + 1
MAX_STATUSES = 256
SQLITE_READ_SECONDS = 0.25
MAX_APPROVED_TEXT_BYTES = 4096
APPROVAL_DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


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
    return _serialize_statuses(issue_status_scalars(database_path))


def _serialize_statuses(statuses: list[dict[str, object]]) -> bytes:
    try:
        serialized = json.dumps(
            {"issue_statuses": statuses},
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


def _approval_digest(values: list[object]) -> str:
    framed = bytearray()
    for value in values:
        if value is None:
            framed.extend(b"N")
        elif type(value) is int and value >= 0:
            framed.extend(f"I{value}:".encode("ascii"))
        elif isinstance(value, str):
            encoded = value.encode("utf-8")
            framed.extend(f"S{len(encoded)}:".encode("ascii") + encoded)
        else:
            raise IssueStatusRouteUnavailable("Invalid approval scalar")
    return hashlib.sha256(framed).hexdigest()


def issue_status_approved_json(
    database_path: Path, *, expected_anonymous_id: int,
    expected_count: int, expected_digest: str,
) -> bytes:
    """Render JSON from one Rails-approved, read-only SQLite snapshot."""
    if type(expected_anonymous_id) is not int or not 0 < expected_anonymous_id <= 2**63 - 1:
        raise IssueStatusRouteUnavailable("Invalid anonymous identity")
    if type(expected_count) is not int or not 0 <= expected_count <= MAX_STATUSES:
        raise IssueStatusRouteUnavailable("Invalid approved count")
    if not isinstance(expected_digest, str) or APPROVAL_DIGEST.fullmatch(expected_digest) is None:
        raise IssueStatusRouteUnavailable("Invalid approval digest")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise IssueStatusRouteUnavailable("UTC is required")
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
                raise IssueStatusRouteUnavailable("Unsupported SQLite journal mode")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('rest_api_enabled', 'login_required') ORDER BY name, id LIMIT 3"
            ).fetchall()
            if [(row["name"], row["value"]) for row in settings] != [
                ("login_required", "0"), ("rest_api_enabled", "1"),
            ]:
                raise IssueStatusRouteUnavailable("API or login setting changed")
            anonymous = database.execute(
                "SELECT id, type, status, lastname FROM users WHERE id = ?",
                (expected_anonymous_id,),
            ).fetchone()
            if anonymous is None or (
                anonymous["id"] != expected_anonymous_id
                or anonymous["type"] != "AnonymousUser"
                or anonymous["status"] != 0 or anonymous["lastname"] != "Anonymous"
            ):
                raise IssueStatusRouteUnavailable("Anonymous identity changed")
            rows = database.execute(
                "SELECT id, position, is_closed, "
                "length(CAST(name AS BLOB)) AS name_bytes, "
                "substr(name, 1, ?) AS name, "
                "length(CAST(description AS BLOB)) AS description_bytes, "
                "substr(description, 1, ?) AS description "
                "FROM issue_statuses ORDER BY position LIMIT ?",
                (MAX_APPROVED_TEXT_BYTES + 1, MAX_APPROVED_TEXT_BYTES + 1, MAX_STATUSES + 1),
            ).fetchall()
            if len(rows) != expected_count:
                raise IssueStatusRouteUnavailable("Approved issue status count changed")
            values: list[object] = [
                "issue-status-json-v1", expected_anonymous_id,
                "login_required=0", "rest_api_enabled=1", len(rows),
            ]
            scalars: list[dict[str, object]] = []
            previous_position = -1
            for row in rows:
                identifier, position, closed = row["id"], row["position"], row["is_closed"]
                if (
                    type(identifier) is not int or not 0 < identifier <= 2**63 - 1
                    or type(position) is not int or not 0 <= position <= 2**63 - 1
                    or position <= previous_position
                    or type(closed) is not int or closed not in (0, 1)
                ):
                    raise IssueStatusRouteUnavailable("Invalid issue status scalar")
                previous_position = position
                if (
                    type(row["name_bytes"]) is not int
                    or row["name_bytes"] > MAX_APPROVED_TEXT_BYTES
                    or row["description_bytes"] is not None and (
                        type(row["description_bytes"]) is not int
                        or row["description_bytes"] > MAX_APPROVED_TEXT_BYTES
                    )
                ):
                    raise IssueStatusRouteUnavailable("Issue status text is too large")
                name = _text(row["name"], required=True)
                description = _text(row["description"])
                values.extend((identifier, position, name, closed, description))
                scalars.append({
                    "id": identifier, "name": name, "is_closed": bool(closed),
                    "description": description,
                })
            if _approval_digest(values) != expected_digest:
                raise IssueStatusRouteUnavailable("Approved issue statuses changed")
            body = _serialize_statuses(scalars)
        if _sqlite_file(database_path) != identity:
            raise IssueStatusRouteUnavailable("SQLite file changed during read")
        return body
    except IssueStatusRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise IssueStatusRouteUnavailable("Issue status snapshot unavailable") from exc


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
