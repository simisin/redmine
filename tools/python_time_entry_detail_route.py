# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved time-entry detail from one guarded SQLite snapshot."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import date
from fractions import Fraction
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp

MAX_ID = 2**63 - 1
MAX_TEXT_BYTES = 4096
MAX_BODY_BYTES = 16 * 1024
SQLITE_READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class TimeEntryDetailRouteUnavailable(ValueError):
    """The entry cannot safely replace the authoritative Rails response."""


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise TimeEntryDetailRouteUnavailable("Time-entry identifier is invalid")
    return value


def _text(value: object, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value):
        raise TimeEntryDetailRouteUnavailable("Time-entry text is invalid")
    if len(value.encode("utf-8")) > MAX_TEXT_BYTES:
        raise TimeEntryDetailRouteUnavailable("Time-entry text exceeds the limit")
    return value


def _date(value: object) -> str:
    if not isinstance(value, str) or len(value) != 10:
        raise TimeEntryDetailRouteUnavailable("Spent date is invalid")
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise TimeEntryDetailRouteUnavailable("Spent date is invalid")
    except ValueError as exc:
        raise TimeEntryDetailRouteUnavailable("Spent date is invalid") from exc
    return value


def _time(value: object) -> str:
    try:
        result = _timestamp(value)
    except ProjectRouteUnavailable as exc:
        raise TimeEntryDetailRouteUnavailable("Timestamp is unsupported") from exc
    if result is None:
        raise TimeEntryDetailRouteUnavailable("Timestamp is missing")
    return result


def _hours(raw: object) -> tuple[int, int, float]:
    if type(raw) is not float or not math.isfinite(raw) or not 0 <= raw <= 1000:
        raise TimeEntryDetailRouteUnavailable("Hours are unsupported")
    minutes = round(raw * 60)
    if abs(raw * 60 - minutes) > 1e-8:
        raise TimeEntryDetailRouteUnavailable("Hours are not exact minutes")
    cents = round(Fraction(minutes * 100, 60))
    return minutes, cents, cents / 100.0


def _digest(values: tuple[object, ...]) -> str:
    encoded = bytearray()
    for value in values:
        if value is None:
            encoded.extend(b"N")
        elif type(value) is int and value >= 0:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif isinstance(value, str):
            part = value.encode("utf-8")
            encoded.extend(f"S{len(part)}:".encode("ascii") + part)
        else:
            raise TimeEntryDetailRouteUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def time_entry_detail_json(
    database_path: Path,
    entry_id: int,
    *,
    expected_project_id: int,
    expected_admin_id: int,
    expected_digest: str,
) -> bytes:
    """Render a bounded entry after Rails authentication and authorization."""
    _positive_id(entry_id)
    _positive_id(expected_project_id)
    _positive_id(expected_admin_id)
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise TimeEntryDetailRouteUnavailable("Approval digest is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise TimeEntryDetailRouteUnavailable("Time-entry owner requires UTC")

    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise TimeEntryDetailRouteUnavailable("Journal mode is unsupported")
            db.execute("BEGIN")
            settings = db.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('rest_api_enabled', 'user_format') ORDER BY id LIMIT 4"
            ).fetchall()
            values_by_name: dict[str, str] = {}
            for row in settings:
                if row["name"] in values_by_name:
                    raise TimeEntryDetailRouteUnavailable("Setting is ambiguous")
                values_by_name[row["name"]] = row["value"]
            if values_by_name.get("rest_api_enabled") != "1" or values_by_name.get(
                "user_format", "firstname_lastname"
            ) != "firstname_lastname":
                raise TimeEntryDetailRouteUnavailable("API or user format changed")
            admin = db.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ?",
                (expected_admin_id,),
            ).fetchone()
            if admin is None or (
                admin["id"] != expected_admin_id or admin["type"] != "User"
                or admin["status"] != 1 or admin["admin"] != 1
            ):
                raise TimeEntryDetailRouteUnavailable("Administrator changed")
            project = db.execute(
                "SELECT id, substr(name, 1, ?) AS name, status, is_public "
                "FROM projects WHERE id = ?",
                (MAX_TEXT_BYTES + 1, expected_project_id),
            ).fetchone()
            if project is None or (
                project["id"] != expected_project_id or project["status"] != 1
                or project["is_public"] != 1
            ):
                raise TimeEntryDetailRouteUnavailable("Project changed")
            project_name = _text(project["name"], required=True)
            modules = db.execute(
                "SELECT id, name FROM enabled_modules WHERE project_id = ? "
                "AND name IN ('time_tracking', 'issue_tracking') ORDER BY name LIMIT 3",
                (expected_project_id,),
            ).fetchall()
            if len(modules) > 2 or len({row["name"] for row in modules}) != len(modules):
                raise TimeEntryDetailRouteUnavailable("Project modules are ambiguous")
            module_ids = {row["name"]: _positive_id(row["id"]) for row in modules}
            time_module_id = module_ids.get("time_tracking")
            if time_module_id is None:
                raise TimeEntryDetailRouteUnavailable("Time tracking changed")
            issue_module_id = module_ids.get("issue_tracking")
            if db.execute(
                "SELECT id FROM custom_fields WHERE type = 'TimeEntryCustomField' LIMIT 1"
            ).fetchone() is not None or db.execute(
                "SELECT id FROM custom_values WHERE customized_type = 'TimeEntry' "
                "AND customized_id = ? LIMIT 1", (entry_id,),
            ).fetchone() is not None:
                raise TimeEntryDetailRouteUnavailable("Custom fields changed")
            entry = db.execute(
                "SELECT id, project_id, issue_id, user_id, activity_id, hours, "
                "substr(comments, 1, ?) AS comments, spent_on, "
                "substr(created_on, 1, 42) AS created_on, "
                "substr(updated_on, 1, 42) AS updated_on "
                "FROM time_entries WHERE id = ?",
                (MAX_TEXT_BYTES + 1, entry_id),
            ).fetchone()
            if entry is None or entry["id"] != entry_id or entry["project_id"] != expected_project_id:
                raise TimeEntryDetailRouteUnavailable("Time entry changed")
            issue_id = entry["issue_id"]
            if issue_id is not None:
                _positive_id(issue_id)
                issue = db.execute(
                    "SELECT id, project_id FROM issues WHERE id = ?", (issue_id,)
                ).fetchone()
                if issue is None or issue["project_id"] != expected_project_id or issue_module_id is None:
                    raise TimeEntryDetailRouteUnavailable("Issue association changed")
            entry_user_id = _positive_id(entry["user_id"])
            entry_user = db.execute(
                "SELECT id, type, status, substr(firstname, 1, ?) AS firstname, "
                "substr(lastname, 1, ?) AS lastname FROM users WHERE id = ?",
                (MAX_TEXT_BYTES + 1, MAX_TEXT_BYTES + 1, entry_user_id),
            ).fetchone()
            if entry_user is None or entry_user["type"] != "User" or entry_user["status"] != 1:
                raise TimeEntryDetailRouteUnavailable("Entry user changed")
            firstname = _text(entry_user["firstname"], required=True)
            lastname = _text(entry_user["lastname"], required=True)
            activity_id = _positive_id(entry["activity_id"])
            activity = db.execute(
                "SELECT id, type, substr(name, 1, ?) AS name, active, project_id "
                "FROM enumerations WHERE id = ?", (MAX_TEXT_BYTES + 1, activity_id),
            ).fetchone()
            if activity is None or (
                activity["type"] != "TimeEntryActivity" or activity["active"] != 1
                or activity["project_id"] is not None
            ):
                raise TimeEntryDetailRouteUnavailable("Activity changed")
            activity_name = _text(activity["name"], required=True)
            minutes, cents, hours = _hours(entry["hours"])
            comments = _text(entry["comments"])
            spent_on = _date(entry["spent_on"])
            created_on = _time(entry["created_on"])
            updated_on = _time(entry["updated_on"])
            values = (
                entry_id, expected_project_id, project_name, 1, 1,
                time_module_id, issue_module_id, issue_id, entry_user_id,
                firstname, lastname, activity_id, activity_name,
                expected_admin_id, minutes, cents, comments, spent_on,
                created_on, updated_on, "firstname_lastname",
            )
            if _digest(values) != expected_digest:
                raise TimeEntryDetailRouteUnavailable("Time-entry approval changed")
            data: dict[str, object] = {
                "id": entry_id,
                "project": {"id": expected_project_id, "name": project_name},
            }
            if issue_id is not None:
                data["issue"] = {"id": issue_id}
            data["user"] = {"id": entry_user_id, "name": f"{firstname} {lastname}"}
            data["activity"] = {"id": activity_id, "name": activity_name}
            data.update({
                "hours": hours, "comments": comments, "spent_on": spent_on,
                "created_on": created_on, "updated_on": updated_on,
            })
            serialized = json.dumps(
                {"time_entry": data}, ensure_ascii=False, allow_nan=False,
                separators=(",", ":"),
            )
            for character, escape in (
                ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
            ):
                serialized = serialized.replace(character, escape)
            body = serialized.encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise TimeEntryDetailRouteUnavailable("Time-entry JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise TimeEntryDetailRouteUnavailable("Database changed during read")
        return body
    except TimeEntryDetailRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise TimeEntryDetailRouteUnavailable("Time-entry database is unavailable") from exc
