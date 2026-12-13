# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a bounded time-entry activity API candidate after Rails handled a request."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_TIME_ENTRY_ACTIVITIES_JSON_BYTES = 64 * 1024
MAX_ACTIVITIES = 256
MAX_NAME_BYTES = 4096
MAX_NAME_CHARACTERS = MAX_NAME_BYTES + 1
SQLITE_READ_SECONDS = 0.25
APPROVAL_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class TimeEntryActivitiesRouteUnavailable(ValueError):
    """The Python activity candidate cannot replace the Rails response."""


def _name(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) >= MAX_NAME_CHARACTERS
        or len(value.encode("utf-8")) > MAX_NAME_BYTES
    ):
        raise TimeEntryActivitiesRouteUnavailable("Time-entry activity name is unsupported")
    return value


def _boolean(value: object) -> bool:
    if type(value) is not int or value not in (0, 1):
        raise TimeEntryActivitiesRouteUnavailable("Time-entry activity boolean is invalid")
    return bool(value)


def time_entry_activity_scalars(
    database_path: Path, *, require_no_custom_fields: bool = False
) -> list[dict[str, object]]:
    """Read shared activities, including inactive rows, from guarded SQLite."""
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
                raise TimeEntryActivitiesRouteUnavailable(
                    "Time-entry activity database journal mode is unsupported"
                )
            database.execute("BEGIN")
            if require_no_custom_fields and database.execute(
                "SELECT 1 FROM custom_fields WHERE type = ? LIMIT 1",
                ("TimeEntryActivityCustomField",),
            ).fetchone():
                raise TimeEntryActivitiesRouteUnavailable(
                    "Time-entry activity custom fields require Rails"
                )
            rows = database.execute(
                "SELECT id, position, substr(name, 1, ?) AS name, is_default, active "
                "FROM enumerations WHERE type = ? AND project_id IS NULL "
                "ORDER BY position LIMIT ?",
                (MAX_NAME_CHARACTERS, "TimeEntryActivity", MAX_ACTIVITIES + 1),
            ).fetchall()
        if len(rows) > MAX_ACTIVITIES:
            raise TimeEntryActivitiesRouteUnavailable("Time-entry activity count exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise TimeEntryActivitiesRouteUnavailable("Time-entry activity database changed during read")
        result: list[dict[str, object]] = []
        seen_positions: set[int | None] = set()
        for row in rows:
            identifier = row["id"]
            if type(identifier) is not int or not 0 < identifier <= 2**63 - 1:
                raise TimeEntryActivitiesRouteUnavailable("Time-entry activity ID is invalid")
            if require_no_custom_fields:
                position = row["position"]
                if position is not None and type(position) is not int:
                    raise TimeEntryActivitiesRouteUnavailable("Time-entry activity position is invalid")
                if position in seen_positions:
                    raise TimeEntryActivitiesRouteUnavailable("Time-entry activity ordering is ambiguous")
                seen_positions.add(position)
            result.append(
                {
                    "id": identifier,
                    "name": _name(row["name"]),
                    "is_default": _boolean(row["is_default"]),
                    "active": _boolean(row["active"]),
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
        raise TimeEntryActivitiesRouteUnavailable("Time-entry activity database is unavailable") from exc


def time_entry_activities_json(database_path: Path) -> bytes:
    """Render the core activity API body without a Rails JSON oracle."""
    activities = time_entry_activity_scalars(database_path, require_no_custom_fields=True)
    return _serialize_activities(activities)


def _serialize_activities(activities: list[dict[str, object]]) -> bytes:
    """Apply the pinned ActiveSupport JSON escaping to activity objects."""
    try:
        serialized = json.dumps(
            {"time_entry_activities": activities},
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
    except TimeEntryActivitiesRouteUnavailable:
        raise
    except (ValueError, UnicodeError, RecursionError, TypeError, OverflowError) as exc:
        raise TimeEntryActivitiesRouteUnavailable("Python time-entry activity JSON is unavailable") from exc
    if len(body) > MAX_TIME_ENTRY_ACTIVITIES_JSON_BYTES:
        raise TimeEntryActivitiesRouteUnavailable("Python time-entry activity JSON exceeds the limit")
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
            raise TimeEntryActivitiesRouteUnavailable("Invalid activity approval scalar")
    return hashlib.sha256(framed).hexdigest()


def time_entry_activities_approved_json(
    database_path: Path, *, expected_anonymous_id: int,
    expected_count: int, expected_digest: str,
) -> bytes:
    """Render a Rails-approved activity list from one guarded SQLite snapshot."""
    if type(expected_anonymous_id) is not int or not 0 < expected_anonymous_id <= 2**63 - 1:
        raise TimeEntryActivitiesRouteUnavailable("Invalid anonymous identity")
    if type(expected_count) is not int or not 0 <= expected_count <= MAX_ACTIVITIES:
        raise TimeEntryActivitiesRouteUnavailable("Invalid approved activity count")
    if not isinstance(expected_digest, str) or APPROVAL_DIGEST.fullmatch(expected_digest) is None:
        raise TimeEntryActivitiesRouteUnavailable("Invalid approval digest")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise TimeEntryActivitiesRouteUnavailable("UTC is required")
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
                raise TimeEntryActivitiesRouteUnavailable("Unsupported SQLite journal mode")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('rest_api_enabled', 'login_required') ORDER BY name, id LIMIT 3"
            ).fetchall()
            if [(row["name"], row["value"]) for row in settings] != [
                ("login_required", "0"), ("rest_api_enabled", "1"),
            ]:
                raise TimeEntryActivitiesRouteUnavailable("API or login setting changed")
            anonymous = database.execute(
                "SELECT id, type, status, lastname FROM users WHERE id = ?",
                (expected_anonymous_id,),
            ).fetchone()
            if anonymous is None or (
                anonymous["id"] != expected_anonymous_id
                or anonymous["type"] != "AnonymousUser"
                or anonymous["status"] != 0 or anonymous["lastname"] != "Anonymous"
            ):
                raise TimeEntryActivitiesRouteUnavailable("Anonymous identity changed")
            if database.execute(
                "SELECT 1 FROM custom_fields WHERE type = ? LIMIT 1",
                ("TimeEntryActivityCustomField",),
            ).fetchone():
                raise TimeEntryActivitiesRouteUnavailable("Activity custom fields require Rails")
            rows = database.execute(
                "SELECT id, position, type, project_id, parent_id, "
                "length(CAST(name AS BLOB)) AS name_bytes, "
                "substr(name, 1, ?) AS name, is_default, active "
                "FROM enumerations WHERE type = ? AND project_id IS NULL "
                "ORDER BY position LIMIT ?",
                (MAX_NAME_CHARACTERS, "TimeEntryActivity", MAX_ACTIVITIES + 1),
            ).fetchall()
            if len(rows) != expected_count or len(rows) > MAX_ACTIVITIES:
                raise TimeEntryActivitiesRouteUnavailable("Approved activity count changed")
            values: list[object] = [
                "time-entry-activity-json-v1", expected_anonymous_id,
                "login_required=0", "rest_api_enabled=1", len(rows),
            ]
            activities: list[dict[str, object]] = []
            previous_position = -1
            for row in rows:
                identifier, position = row["id"], row["position"]
                if (
                    type(identifier) is not int or not 0 < identifier <= 2**63 - 1
                    or type(position) is not int or not 0 <= position <= 2**63 - 1
                    or position <= previous_position
                    or row["type"] != "TimeEntryActivity" or row["project_id"] is not None
                    or row["parent_id"] is not None
                ):
                    raise TimeEntryActivitiesRouteUnavailable("Invalid activity scalar")
                previous_position = position
                name, name_bytes = row["name"], row["name_bytes"]
                if (
                    not isinstance(name, str) or type(name_bytes) is not int
                    or name_bytes > MAX_NAME_BYTES
                    or len(name.encode("utf-8")) != name_bytes
                    or "\x00" in name
                ):
                    raise TimeEntryActivitiesRouteUnavailable("Activity name is truncated or unsupported")
                name = _name(name)
                raw_default, raw_active = row["is_default"], row["active"]
                default = _boolean(raw_default)
                active = _boolean(raw_active)
                values.extend((
                    identifier, position, row["type"], row["project_id"], row["parent_id"],
                    name, raw_default, raw_active,
                ))
                activities.append({
                    "id": identifier, "name": name,
                    "is_default": default, "active": active,
                })
            if _approval_digest(values) != expected_digest:
                raise TimeEntryActivitiesRouteUnavailable("Approved activities changed")
            body = _serialize_activities(activities)
        if _sqlite_file(database_path) != identity:
            raise TimeEntryActivitiesRouteUnavailable("SQLite file changed during read")
        return body
    except TimeEntryActivitiesRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise TimeEntryActivitiesRouteUnavailable("Activity snapshot unavailable") from exc


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise TimeEntryActivitiesRouteUnavailable("Rails time-entry activity JSON has duplicate keys")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise TimeEntryActivitiesRouteUnavailable("Rails time-entry activity JSON has a nonstandard value")


def time_entry_activities_json_with_oracle(database_path: Path, oracle_body: bytes) -> bytes:
    """Preserve Rails extensions while rebuilding verified activity fields."""
    if len(oracle_body) > MAX_TIME_ENTRY_ACTIVITIES_JSON_BYTES:
        raise TimeEntryActivitiesRouteUnavailable("Rails time-entry activity JSON exceeds the limit")
    try:
        oracle = json.loads(
            oracle_body,
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
        scalars = time_entry_activity_scalars(database_path)
    except (ValueError, UnicodeError, RecursionError, TypeError) as exc:
        raise TimeEntryActivitiesRouteUnavailable("Rails time-entry activity JSON is unavailable") from exc
    if not isinstance(oracle, dict) or not isinstance(oracle.get("time_entry_activities"), list):
        raise TimeEntryActivitiesRouteUnavailable("Rails time-entry activity list is unavailable")
    activities = oracle["time_entry_activities"]
    if len(activities) != len(scalars):
        raise TimeEntryActivitiesRouteUnavailable("Rails time-entry activity count differs")
    for actual, expected in zip(activities, scalars, strict=True):
        if not isinstance(actual, dict):
            raise TimeEntryActivitiesRouteUnavailable("Rails time-entry activity entry is invalid")
        for key, value in expected.items():
            if key not in actual or type(actual[key]) is not type(value) or actual[key] != value:
                raise TimeEntryActivitiesRouteUnavailable("Rails time-entry activity values differ")
            actual[key] = value
    try:
        rebuilt = json.dumps(
            oracle, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError, TypeError, OverflowError) as exc:
        raise TimeEntryActivitiesRouteUnavailable("Python time-entry activity JSON is unavailable") from exc
    if len(rebuilt) > MAX_TIME_ENTRY_ACTIVITIES_JSON_BYTES:
        raise TimeEntryActivitiesRouteUnavailable("Python time-entry activity JSON exceeds the limit")
    return rebuilt
