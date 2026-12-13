# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare a bounded time-entry page with a Rails-authorized JSON oracle."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file
from python_time_entry_detail_route import (
    TimeEntryDetailRouteUnavailable,
    _date,
    _hours,
    _positive_id,
    _text,
    _time,
)

MAX_ENTRIES = 25
MAX_ORACLE_BYTES = 128 * 1024
READ_SECONDS = 0.5


class TimeEntryIndexShadowUnavailable(ValueError):
    """The narrow Python projection cannot reproduce this Rails page."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise TimeEntryIndexShadowUnavailable("Oracle JSON contains duplicate keys")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise TimeEntryIndexShadowUnavailable("Oracle JSON contains an invalid number")


def _bounded_integer(value: str) -> int:
    if len(value) > 19:
        raise TimeEntryIndexShadowUnavailable("Oracle JSON integer is too large")
    return int(value)


def _oracle_ids(body: bytes) -> list[int]:
    if type(body) is not bytes or len(body) > MAX_ORACLE_BYTES:
        raise TimeEntryIndexShadowUnavailable("Oracle JSON size is unsupported")
    oracle = json.loads(
        body, object_pairs_hook=_unique_object, parse_constant=_invalid_constant,
        parse_int=_bounded_integer,
    )
    if type(oracle) is not dict or set(oracle) != {
        "time_entries", "total_count", "offset", "limit",
    }:
        raise TimeEntryIndexShadowUnavailable("Oracle metadata is unsupported")
    entries = oracle["time_entries"]
    if (
        type(entries) is not list or len(entries) > MAX_ENTRIES
        or type(oracle["total_count"]) is not int
        or oracle["total_count"] != len(entries)
        or type(oracle["offset"]) is not int or oracle["offset"] != 0
        or type(oracle["limit"]) is not int or oracle["limit"] != MAX_ENTRIES
    ):
        raise TimeEntryIndexShadowUnavailable("Oracle page is unsupported")
    ids: list[int] = []
    for entry in entries:
        if type(entry) is not dict:
            raise TimeEntryIndexShadowUnavailable("Oracle entry is invalid")
        ids.append(_positive_id(entry.get("id")))
    if len(ids) != len(set(ids)):
        raise TimeEntryIndexShadowUnavailable("Oracle entry IDs are duplicated")
    return ids


def _bounded_row(
    db: sqlite3.Connection, table: str, identifier: int,
    columns: str, text_columns: dict[str, int],
) -> sqlite3.Row:
    projection = ", ".join(
        f"typeof({name}) AS {name}_type, length(CAST({name} AS BLOB)) AS {name}_bytes"
        for name in text_columns
    )
    rows = db.execute(
        f"SELECT {columns}, {projection} FROM {table} WHERE id = ? LIMIT 2",
        (identifier,),
    ).fetchall()
    if len(rows) != 1 or type(rows[0]["id"]) is not int or rows[0]["id"] != identifier:
        raise TimeEntryIndexShadowUnavailable("Time-entry association changed")
    row = rows[0]
    for name, limit in text_columns.items():
        kind, size = row[f"{name}_type"], row[f"{name}_bytes"]
        if kind not in {"text", "null"} or (
            kind == "text" and (type(size) is not int or size > limit)
        ) or (kind == "null" and size is not None):
            raise TimeEntryIndexShadowUnavailable("Time-entry text shape is unsupported")
    return row


def _entry(db: sqlite3.Connection, identifier: int) -> tuple[dict[str, object], tuple[str, str]]:
    entry = _bounded_row(
        db, "time_entries", identifier,
        "id, project_id, issue_id, user_id, activity_id, hours, comments, "
        "spent_on, created_on, updated_on, typeof(hours) AS hours_type, "
        "typeof(project_id) AS project_type, typeof(user_id) AS user_type, "
        "typeof(activity_id) AS activity_type, typeof(issue_id) AS issue_type",
        {"comments": 4096, "spent_on": 32, "created_on": 64, "updated_on": 64},
    )
    if (
        entry["hours_type"] != "real" or entry["issue_type"] != "null"
        or any(entry[f"{name}_type"] != "integer" for name in (
            "project", "user", "activity"
        ))
    ):
        raise TimeEntryIndexShadowUnavailable("Time-entry row is outside the simple subset")
    project_id = _positive_id(entry["project_id"])
    project = _bounded_row(
        db, "projects", project_id,
        "id, name, status, is_public, parent_id, "
        "typeof(status) AS status_type, typeof(is_public) AS public_type, "
        "typeof(parent_id) AS parent_type",
        {"name": 4096},
    )
    if (
        project["status_type"] != "integer" or project["status"] != 1
        or project["public_type"] != "integer" or project["is_public"] != 1
        or project["parent_type"] != "null"
    ):
        raise TimeEntryIndexShadowUnavailable("Time-entry project is unsupported")
    if db.execute(
        "SELECT 1 FROM enabled_modules WHERE project_id = ? "
        "AND name = 'time_tracking' LIMIT 1", (project_id,),
    ).fetchone() is None:
        raise TimeEntryIndexShadowUnavailable("Time tracking is disabled")

    user_id = _positive_id(entry["user_id"])
    user = _bounded_row(
        db, "users", user_id,
        "id, type, status, firstname, lastname, typeof(status) AS status_type",
        {"type": 32, "firstname": 4096, "lastname": 4096},
    )
    if user["type"] != "User" or user["status_type"] != "integer" or user["status"] != 1:
        raise TimeEntryIndexShadowUnavailable("Time-entry user is unsupported")

    activity_id = _positive_id(entry["activity_id"])
    activity = _bounded_row(
        db, "enumerations", activity_id,
        "id, type, name, active, project_id, typeof(active) AS active_type, "
        "typeof(project_id) AS project_type",
        {"type": 32, "name": 4096},
    )
    if (
        activity["type"] != "TimeEntryActivity" or activity["active_type"] != "integer"
        or activity["active"] != 1 or activity["project_type"] != "null"
    ):
        raise TimeEntryIndexShadowUnavailable("Time-entry activity is unsupported")
    if db.execute(
        "SELECT 1 FROM custom_values WHERE customized_type = 'TimeEntry' "
        "AND customized_id = ? LIMIT 1", (identifier,),
    ).fetchone() is not None:
        raise TimeEntryIndexShadowUnavailable("Time-entry custom values are unsupported")

    _, _, hours = _hours(entry["hours"])
    spent_on = _date(entry["spent_on"])
    created_on = _time(entry["created_on"])
    data = {
        "id": identifier,
        "project": {"id": project_id, "name": _text(project["name"], required=True)},
        "user": {
            "id": user_id,
            "name": f"{_text(user['firstname'], required=True)} {_text(user['lastname'], required=True)}",
        },
        "activity": {"id": activity_id, "name": _text(activity["name"], required=True)},
        "hours": hours,
        "comments": _text(entry["comments"]),
        "spent_on": spent_on,
        "created_on": created_on,
        "updated_on": _time(entry["updated_on"]),
    }
    return data, (spent_on, created_on)


def time_entry_index_shadow_json(database_path: Path, oracle_body: bytes) -> bytes:
    """Rebuild a Rails-selected first page; never use this to authorize serving."""
    try:
        ids = _oracle_ids(oracle_body)
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise TimeEntryIndexShadowUnavailable("Time-entry shadow requires UTC")
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise TimeEntryIndexShadowUnavailable("SQLite journal mode is unsupported")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            if db.execute(
                "SELECT 1 FROM custom_fields WHERE type = 'TimeEntryCustomField' LIMIT 1"
            ).fetchone() is not None:
                raise TimeEntryIndexShadowUnavailable("Time-entry custom fields are unsupported")
            entries_with_sort = [_entry(db, identifier) for identifier in ids]
            sort_values = [sort_key for _, sort_key in entries_with_sort]
            if sort_values != sorted(set(sort_values), reverse=True):
                raise TimeEntryIndexShadowUnavailable("Time-entry order is ambiguous")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise TimeEntryIndexShadowUnavailable("Time-entry database changed during read")
        if _sqlite_file(database_path) != identity:
            raise TimeEntryIndexShadowUnavailable("Time-entry database changed during read")
        rendered = json.dumps(
            {"time_entries": [item for item, _ in entries_with_sort],
             "total_count": len(ids), "offset": 0, "limit": MAX_ENTRIES},
            ensure_ascii=False, allow_nan=False, separators=(",", ":"),
        )
        for character, escape in (
            ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
            ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
        ):
            rendered = rendered.replace(character, escape)
        candidate = rendered.encode("utf-8")
        if len(candidate) > MAX_ORACLE_BYTES or candidate != oracle_body:
            raise TimeEntryIndexShadowUnavailable("Python index differs from Rails")
        return candidate
    except TimeEntryIndexShadowUnavailable:
        raise
    except (
        ProjectRouteUnavailable, TimeEntryDetailRouteUnavailable, OSError,
        sqlite3.Error, UnicodeError, OverflowError, RuntimeError,
        json.JSONDecodeError, TypeError, ValueError, RecursionError,
    ) as exc:
        raise TimeEntryIndexShadowUnavailable("Time-entry shadow is unavailable") from exc
