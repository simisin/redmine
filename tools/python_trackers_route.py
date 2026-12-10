# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a bounded tracker API candidate after Rails has handled a request."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_TRACKERS_JSON_BYTES = 64 * 1024
MAX_TRACKERS = 256
MAX_TEXT_BYTES = 4096
MAX_TEXT_CHARACTERS = MAX_TEXT_BYTES + 1
SQLITE_READ_SECONDS = 0.25

# Keep this order aligned with Tracker::CORE_FIELDS in app/models/tracker.rb.
CORE_FIELDS = (
    "assigned_to_id",
    "category_id",
    "fixed_version_id",
    "parent_issue_id",
    "start_date",
    "due_date",
    "estimated_hours",
    "done_ratio",
    "description",
    "priority_id",
)


class TrackersRouteUnavailable(ValueError):
    """The Python tracker candidate cannot replace the Rails response."""


def _text(value: object, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if (
        not isinstance(value, str)
        or (required and not value)
        or len(value) >= MAX_TEXT_CHARACTERS
        or len(value.encode("utf-8")) > MAX_TEXT_BYTES
    ):
        raise TrackersRouteUnavailable("Tracker text is unsupported")
    return value


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise TrackersRouteUnavailable("Tracker ID is invalid")
    return value


def _core_fields(value: object) -> list[str]:
    bits = 0 if value is None else value
    if type(bits) is not int or not 0 <= bits < 1 << len(CORE_FIELDS):
        raise TrackersRouteUnavailable("Tracker fields bitmask is invalid")
    return [field for position, field in enumerate(CORE_FIELDS) if not bits & (1 << position)]


def tracker_scalars(database_path: Path) -> list[dict[str, object]]:
    """Read a small ordered list from a guarded, read-only live SQLite file."""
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
                raise TrackersRouteUnavailable("Tracker database journal mode is unsupported")
            rows = database.execute(
                "SELECT t.id, t.position, substr(t.name, 1, ?) AS name, "
                "substr(t.description, 1, ?) AS description, t.fields_bits, "
                "s.id AS status_id, substr(s.name, 1, ?) AS status_name "
                "FROM trackers AS t LEFT JOIN issue_statuses AS s "
                "ON s.id = t.default_status_id "
                "ORDER BY t.position LIMIT ?",
                (MAX_TEXT_CHARACTERS,) * 3 + (MAX_TRACKERS + 1,),
            ).fetchall()
        if len(rows) > MAX_TRACKERS:
            raise TrackersRouteUnavailable("Tracker count exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise TrackersRouteUnavailable("Tracker database changed during read")
        result: list[dict[str, object]] = []
        seen_positions = set()
        for row in rows:
            position = row["position"]
            if position is not None and type(position) is not int:
                raise TrackersRouteUnavailable("Tracker position is invalid")
            if position in seen_positions:
                raise TrackersRouteUnavailable("Tracker ordering is ambiguous")
            seen_positions.add(position)
            tracker: dict[str, object] = {
                "id": _id(row["id"]),
                "name": _text(row["name"], required=True),
                "description": _text(row["description"]),
                "enabled_standard_fields": _core_fields(row["fields_bits"]),
            }
            if row["status_id"] is not None:
                tracker["default_status"] = {
                    "id": _id(row["status_id"]),
                    "name": _text(row["status_name"], required=True),
                }
            result.append(tracker)
        return result
    except (
        ProjectRouteUnavailable,
        OSError,
        sqlite3.Error,
        UnicodeError,
        OverflowError,
        RuntimeError,
    ) as exc:
        raise TrackersRouteUnavailable("Tracker database is unavailable") from exc


def trackers_json(database_path: Path) -> bytes:
    """Render the complete core tracker API document without a Rails body."""
    trackers = []
    for scalar in tracker_scalars(database_path):
        tracker = {"id": scalar["id"], "name": scalar["name"]}
        if "default_status" in scalar:
            tracker["default_status"] = scalar["default_status"]
        tracker["description"] = scalar["description"]
        tracker["enabled_standard_fields"] = scalar["enabled_standard_fields"]
        trackers.append(tracker)
    try:
        serialized = json.dumps(
            {"trackers": trackers},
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
    except (ValueError, UnicodeError, RecursionError, TypeError, OverflowError) as exc:
        raise TrackersRouteUnavailable("Python tracker JSON is unavailable") from exc
    if len(body) > MAX_TRACKERS_JSON_BYTES:
        raise TrackersRouteUnavailable("Python tracker JSON exceeds the limit")
    return body


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise TrackersRouteUnavailable("Rails tracker JSON has duplicate keys")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise TrackersRouteUnavailable("Rails tracker JSON has a nonstandard value")


def trackers_json_with_oracle(database_path: Path, oracle_body: bytes) -> bytes:
    """Preserve Rails-owned fields while rebuilding verified tracker fields."""
    if len(oracle_body) > MAX_TRACKERS_JSON_BYTES:
        raise TrackersRouteUnavailable("Rails tracker JSON exceeds the limit")
    try:
        oracle = json.loads(
            oracle_body,
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
        scalars = tracker_scalars(database_path)
    except (ValueError, UnicodeError, RecursionError, TypeError) as exc:
        raise TrackersRouteUnavailable("Rails tracker JSON is unavailable") from exc
    if not isinstance(oracle, dict) or not isinstance(oracle.get("trackers"), list):
        raise TrackersRouteUnavailable("Rails tracker list is unavailable")
    trackers = oracle["trackers"]
    if len(trackers) != len(scalars):
        raise TrackersRouteUnavailable("Rails tracker count differs")
    for actual, expected in zip(trackers, scalars, strict=True):
        if not isinstance(actual, dict):
            raise TrackersRouteUnavailable("Rails tracker entry is invalid")
        for key, value in expected.items():
            if key == "default_status":
                continue
            if key not in actual or type(actual[key]) is not type(value) or actual[key] != value:
                raise TrackersRouteUnavailable("Rails tracker values differ")
            actual[key] = value
        status = expected.get("default_status")
        if status is None:
            if "default_status" in actual:
                raise TrackersRouteUnavailable("Rails tracker status differs")
        else:
            actual_status = actual.get("default_status")
            if not isinstance(actual_status, dict):
                raise TrackersRouteUnavailable("Rails tracker status is invalid")
            for key, value in status.items():
                if key not in actual_status or type(actual_status[key]) is not type(value) or actual_status[key] != value:
                    raise TrackersRouteUnavailable("Rails tracker status differs")
                actual_status[key] = value
    try:
        rebuilt = json.dumps(
            oracle, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError, TypeError, OverflowError) as exc:
        raise TrackersRouteUnavailable("Python tracker JSON is unavailable") from exc
    if len(rebuilt) > MAX_TRACKERS_JSON_BYTES:
        raise TrackersRouteUnavailable("Python tracker JSON exceeds the limit")
    return rebuilt
