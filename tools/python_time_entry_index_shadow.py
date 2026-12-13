# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare a bounded time-entry page with a Rails-authorized JSON oracle."""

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
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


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
    bounds = " AND ".join(
        f"({name} IS NULL OR (typeof({name}) = 'text' "
        f"AND length(CAST({name} AS BLOB)) <= ?))"
        for name in text_columns
    )
    projection = ", ".join(
        f"typeof({name}) AS {name}_type, length(CAST({name} AS BLOB)) AS {name}_bytes"
        for name in text_columns
    )
    rows = db.execute(
        f"SELECT {columns}, {projection} FROM {table} WHERE id = ? AND {bounds} LIMIT 2",
        (identifier, *text_columns.values()),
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


def _entry(db: sqlite3.Connection, identifier: int) -> tuple[dict[str, object], tuple[str, str], int]:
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
    modules = db.execute(
        "SELECT id FROM enabled_modules WHERE project_id = ? "
        "AND name = 'time_tracking' LIMIT 2", (project_id,),
    ).fetchall()
    if len(modules) != 1:
        raise TimeEntryIndexShadowUnavailable("Time tracking is disabled")
    module_id = _positive_id(modules[0][0])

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
    return data, (spent_on, created_on), module_id


def _digest(values: list[object]) -> str:
    encoded = bytearray()
    for value in values:
        if value is None:
            encoded.extend(b"N:")
        elif type(value) is int and value >= 0:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif type(value) is str:
            part = value.encode("utf-8")
            encoded.extend(f"S{len(part)}:".encode("ascii") + part)
        else:
            raise TimeEntryIndexShadowUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def _entry_values(entry: dict[str, object], module_id: int) -> list[object]:
    project = entry["project"]
    user = entry["user"]
    activity = entry["activity"]
    return [
        entry["id"], project["id"], project["name"], module_id,
        user["id"], user["name"], activity["id"], activity["name"],
        round(entry["hours"] * 100), entry["comments"], entry["spent_on"],
        entry["created_on"], entry["updated_on"],
    ]


def _setting(db: sqlite3.Connection, name: str, expected: str, *, required: bool = False) -> None:
    rows = db.execute(
        "SELECT CASE WHEN typeof(value) = 'text' AND "
        "length(CAST(value AS BLOB)) <= 64 THEN value END AS value "
        "FROM settings WHERE name = ? LIMIT 2", (name,),
    ).fetchall()
    if (required and len(rows) != 1) or len(rows) > 1 or (
        rows and rows[0]["value"] != expected
    ):
        raise TimeEntryIndexShadowUnavailable("Time-entry API policy changed")


def _render(entries: list[dict[str, object]]) -> bytes:
    rendered = json.dumps(
        {"time_entries": entries, "total_count": len(entries), "offset": 0, "limit": MAX_ENTRIES},
        ensure_ascii=False, allow_nan=False, separators=(",", ":"),
    )
    for character, escape in (
        ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
        ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
    ):
        rendered = rendered.replace(character, escape)
    candidate = rendered.encode("utf-8")
    if len(candidate) > MAX_ORACLE_BYTES:
        raise TimeEntryIndexShadowUnavailable("Python index is too large")
    return candidate


def _read_page(
    database_path: Path, ids: list[int], certify: tuple[int, int, str] | None = None,
) -> bytes:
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
        if certify is not None:
            anonymous_id, role_id, expected_digest = certify
            _setting(db, "rest_api_enabled", "1", required=True)
            _setting(db, "login_required", "0")
            _setting(db, "user_format", "firstname_lastname")
            anonymous = _bounded_row(
                db, "users", anonymous_id, "id, type, status, lastname",
                {"type": 32, "lastname": 4096},
            )
            if (
                anonymous["type"] != "AnonymousUser" or anonymous["status"] != 0
                or anonymous["lastname"] != "Anonymous"
                or [row[0] for row in db.execute(
                    "SELECT id FROM users WHERE type = 'AnonymousUser' LIMIT 2"
                ).fetchall()] != [anonymous_id]
            ):
                raise TimeEntryIndexShadowUnavailable("Anonymous principal changed")
            role = _bounded_row(
                db, "roles", role_id,
                "id, builtin, permissions, settings, time_entries_visibility",
                {"permissions": 16384, "settings": 16384, "time_entries_visibility": 32},
            )
            if (
                role["builtin"] != 2 or role["time_entries_visibility"] != "all"
                or [row[0] for row in db.execute(
                    "SELECT id FROM roles WHERE builtin = 2 LIMIT 2"
                ).fetchall()] != [role_id]
                or type(role["permissions"]) is not str or not role["permissions"]
            ):
                raise TimeEntryIndexShadowUnavailable("Anonymous role changed")
            if db.execute(
                "SELECT 1 FROM members INNER JOIN users ON users.id = members.user_id "
                "WHERE users.type IN ('AnonymousUser', 'GroupAnonymous') LIMIT 1"
            ).fetchone():
                raise TimeEntryIndexShadowUnavailable("Anonymous project membership changed")
            current_ids = [row[0] for row in db.execute(
                "SELECT time_entries.id FROM time_entries "
                "INNER JOIN projects ON projects.id = time_entries.project_id "
                "INNER JOIN users ON users.id = time_entries.user_id "
                "WHERE projects.status IN (1, 5) AND projects.is_public = 1 "
                "AND EXISTS (SELECT 1 FROM enabled_modules WHERE "
                "enabled_modules.project_id = projects.id "
                "AND enabled_modules.name = 'time_tracking') "
                "ORDER BY time_entries.spent_on DESC, time_entries.created_on DESC, "
                "time_entries.id ASC LIMIT 26"
            ).fetchall()]
            if current_ids != ids:
                raise TimeEntryIndexShadowUnavailable("Approved time-entry selection changed")
        entries_with_sort = [_entry(db, identifier) for identifier in ids]
        sort_values = [sort_key for _, sort_key, _ in entries_with_sort]
        if sort_values != sorted(set(sort_values), reverse=True):
            raise TimeEntryIndexShadowUnavailable("Time-entry order is ambiguous")
        if certify is not None:
            values: list[object] = [
                "time-entry-index-v1", anonymous_id, role_id,
                role["permissions"], role["settings"],
                role["time_entries_visibility"], len(ids), 0, MAX_ENTRIES,
            ]
            for entry, _, module_id in entries_with_sort:
                values.extend(_entry_values(entry, module_id))
            if _digest(values) != expected_digest:
                raise TimeEntryIndexShadowUnavailable("Time-entry approval changed")
        db.rollback()
        if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
            raise TimeEntryIndexShadowUnavailable("Time-entry database changed during read")
    if _sqlite_file(database_path) != identity:
        raise TimeEntryIndexShadowUnavailable("Time-entry database changed during read")
    return _render([entry for entry, _, _ in entries_with_sort])


def time_entry_index_shadow_json(database_path: Path, oracle_body: bytes) -> bytes:
    """Rebuild a Rails-selected first page; never use this to authorize serving."""
    try:
        ids = _oracle_ids(oracle_body)
        candidate = _read_page(database_path, ids)
        if candidate != oracle_body:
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


def time_entry_index_certified_json(
    database_path: Path, expected_ids: tuple[int, ...], expected_count: int,
    expected_anonymous_id: int, expected_role_id: int, expected_digest: str,
) -> bytes:
    """Verify a Rails-approved anonymous first page without serving HTTP."""
    if (
        type(expected_ids) is not tuple or len(expected_ids) > MAX_ENTRIES
        or any(type(identifier) is not int for identifier in expected_ids)
        or len(set(expected_ids)) != len(expected_ids)
        or type(expected_count) is not int or expected_count != len(expected_ids)
        or type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None
    ):
        raise TimeEntryIndexShadowUnavailable("Time-entry approval is invalid")
    for identifier in (*expected_ids, expected_anonymous_id, expected_role_id):
        try:
            _positive_id(identifier)
        except TimeEntryDetailRouteUnavailable as exc:
            raise TimeEntryIndexShadowUnavailable("Time-entry approval is invalid") from exc
    try:
        return _read_page(
            database_path, list(expected_ids),
            (expected_anonymous_id, expected_role_id, expected_digest),
        )
    except TimeEntryIndexShadowUnavailable:
        raise
    except (
        ProjectRouteUnavailable, TimeEntryDetailRouteUnavailable, OSError,
        sqlite3.Error, UnicodeError, OverflowError, RuntimeError,
        json.JSONDecodeError, TypeError, ValueError, RecursionError,
    ) as exc:
        raise TimeEntryIndexShadowUnavailable("Time-entry certification is unavailable") from exc
