# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved anonymous public issue from bounded SQLite data."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ID = 2**63 - 1
MAX_TEXT_BYTES = 4096
MAX_DESCRIPTION_BYTES = 32768
MAX_ROLE_BYTES = 16384
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class IssueDetailRouteUnavailable(ValueError):
    """The current issue snapshot cannot replace the Rails response."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise IssueDetailRouteUnavailable("Issue approval identifier is invalid")
    return value


def _integer(value: object) -> int:
    if type(value) is not int or not -MAX_ID - 1 <= value <= MAX_ID:
        raise IssueDetailRouteUnavailable("Issue scalar is invalid")
    return value


def _bool(value: object) -> bool:
    if type(value) is not int or value not in (0, 1):
        raise IssueDetailRouteUnavailable("Issue boolean is invalid")
    return bool(value)


def _text(value: object, *, required: bool = False, limit: int = MAX_TEXT_BYTES) -> str | None:
    if value is None and not required:
        return None
    if type(value) is not str or (required and not value) or len(value.encode("utf-8")) > limit:
        raise IssueDetailRouteUnavailable("Issue text is invalid")
    return value


def _date(value: object) -> str | None:
    value = _text(value, limit=32)
    if value is None:
        return None
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except ValueError as exc:
        raise IssueDetailRouteUnavailable("Issue date is invalid") from exc
    return value


def _timestamp(value: object, *, required: bool = False) -> str | None:
    raw = _text(value, required=required, limit=64)
    if raw is None:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise IssueDetailRouteUnavailable("Issue timestamp is invalid") from exc
    if parsed.tzinfo is not None and parsed.utcoffset() != timedelta(0):
        raise IssueDetailRouteUnavailable("Issue timestamp timezone is invalid")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.isoformat(timespec="seconds").replace("+00:00", "Z")


def _digest(values: list[object]) -> str:
    encoded = bytearray()
    for value in values:
        if value is None:
            encoded.extend(b"N:")
        elif value is True:
            encoded.extend(b"T:")
        elif value is False:
            encoded.extend(b"F:")
        elif type(value) is int and -MAX_ID - 1 <= value <= MAX_ID:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif type(value) is str:
            raw = value.encode("utf-8")
            encoded.extend(f"S{len(raw)}:".encode("ascii"))
            encoded.extend(raw)
        else:
            raise IssueDetailRouteUnavailable("Issue digest field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def _guard_row(
    db: sqlite3.Connection,
    table: str,
    identifier: int,
    text_columns: dict[str, int],
    integer_columns: tuple[str, ...] = (),
    nullable_integers: tuple[str, ...] = (),
) -> sqlite3.Row:
    columns = (*text_columns, *integer_columns, *nullable_integers)
    projection = ", ".join(
        f"typeof({name}) AS {name}_type, "
        f"length(CAST({name} AS BLOB)) AS {name}_bytes"
        for name in columns
    )
    rows = db.execute(
        f"SELECT {projection} FROM {table} WHERE id = ? LIMIT 2", (identifier,)
    ).fetchall()
    if len(rows) != 1:
        raise IssueDetailRouteUnavailable("Approved issue row changed")
    shape = rows[0]
    for name, limit in text_columns.items():
        kind, size = shape[f"{name}_type"], shape[f"{name}_bytes"]
        if kind not in {"null", "text"} or (
            kind == "null" and size is not None
        ) or (
            kind == "text" and (type(size) is not int or size > limit)
        ):
            raise IssueDetailRouteUnavailable("Issue text shape is invalid")
    for name in integer_columns:
        if shape[f"{name}_type"] != "integer" or (
            type(shape[f"{name}_bytes"]) is not int or shape[f"{name}_bytes"] > 20
        ):
            raise IssueDetailRouteUnavailable("Issue integer shape is invalid")
    for name in nullable_integers:
        kind, size = shape[f"{name}_type"], shape[f"{name}_bytes"]
        if kind not in {"null", "integer"} or (
            kind == "null" and size is not None
        ) or (
            kind == "integer" and (type(size) is not int or size > 20)
        ):
            raise IssueDetailRouteUnavailable("Issue optional integer shape is invalid")
    return shape


def _row(db: sqlite3.Connection, table: str, columns: tuple[str, ...], identifier: int) -> sqlite3.Row:
    rows = db.execute(
        f"SELECT {', '.join(columns)} FROM {table} WHERE id = ? LIMIT 2", (identifier,)
    ).fetchall()
    if len(rows) != 1 or type(rows[0]["id"]) is not int or rows[0]["id"] != identifier:
        raise IssueDetailRouteUnavailable("Approved issue row changed")
    return rows[0]


def _setting(db: sqlite3.Connection, name: str, expected: str, *, required: bool = False) -> None:
    rows = db.execute(
        "SELECT CASE WHEN typeof(value) = 'text' AND "
        "length(CAST(value AS BLOB)) <= 64 THEN value END AS value "
        "FROM settings WHERE name = ? LIMIT 2", (name,),
    ).fetchall()
    if (required and len(rows) != 1) or len(rows) > 1 or (
        rows and rows[0]["value"] != expected
    ):
        raise IssueDetailRouteUnavailable("Issue API policy changed")


def issue_detail_json(
    database_path: Path,
    expected_issue_id: int,
    expected_project_id: int,
    expected_anonymous_id: int,
    expected_role_id: int,
    expected_digest: str,
) -> bytes:
    """Verify one Rails-approved public leaf issue and render its exact API JSON."""
    for value in (
        expected_issue_id, expected_project_id, expected_anonymous_id, expected_role_id,
    ):
        _id(value)
    if type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None:
        raise IssueDetailRouteUnavailable("Issue approval digest is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise IssueDetailRouteUnavailable("Issue owner requires UTC")

    try:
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
                raise IssueDetailRouteUnavailable("Issue journal mode is unsupported")
            db.execute("BEGIN")

            _setting(db, "rest_api_enabled", "1", required=True)
            _setting(db, "login_required", "0")
            _setting(db, "user_format", "firstname_lastname")
            _guard_row(
                db, "users", expected_anonymous_id,
                {"type": 32, "lastname": MAX_TEXT_BYTES}, ("status",),
            )
            anonymous = _row(
                db, "users", ("id", "type", "status", "lastname"),
                expected_anonymous_id,
            )
            anonymous_ids = db.execute(
                "SELECT id FROM users WHERE type = 'AnonymousUser' LIMIT 2"
            ).fetchall()
            if (
                anonymous["type"] != "AnonymousUser"
                or anonymous["status"] != 0
                or anonymous["lastname"] != "Anonymous"
                or len(anonymous_ids) != 1
                or anonymous_ids[0]["id"] != expected_anonymous_id
            ):
                raise IssueDetailRouteUnavailable("Anonymous principal changed")
            _guard_row(
                db, "roles", expected_role_id,
                {"permissions": MAX_ROLE_BYTES, "settings": MAX_ROLE_BYTES},
                ("builtin",),
            )
            role = _row(
                db, "roles", ("id", "builtin", "permissions", "settings"),
                expected_role_id,
            )
            role_ids = db.execute(
                "SELECT id FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            if (
                role["builtin"] != 2
                or len(role_ids) != 1
                or role_ids[0]["id"] != expected_role_id
                or _text(role["permissions"], required=True, limit=MAX_ROLE_BYTES) is None
            ):
                raise IssueDetailRouteUnavailable("Anonymous role changed")
            role_settings = _text(role["settings"], limit=MAX_ROLE_BYTES)

            _guard_row(
                db, "projects", expected_project_id, {"name": MAX_TEXT_BYTES},
                ("status", "is_public"),
            )
            project = _row(
                db, "projects", ("id", "name", "status", "is_public"),
                expected_project_id,
            )
            project_name = _text(project["name"], required=True)
            if project["status"] != 1 or _bool(project["is_public"]) is not True:
                raise IssueDetailRouteUnavailable("Issue project changed")
            if db.execute(
                "SELECT 1 FROM members INNER JOIN users ON users.id = members.user_id "
                "WHERE members.project_id = ? AND users.type = 'GroupAnonymous' LIMIT 1",
                (expected_project_id,),
            ).fetchone() is not None:
                raise IssueDetailRouteUnavailable("Anonymous project role changed")
            if db.execute(
                "SELECT 1 FROM enabled_modules WHERE project_id = ? AND name = 'issue_tracking' LIMIT 1",
                (expected_project_id,),
            ).fetchone() is None:
                raise IssueDetailRouteUnavailable("Issue tracking module changed")
            if db.execute(
                "SELECT 1 FROM custom_fields WHERE type = 'IssueCustomField' LIMIT 1"
            ).fetchone() is not None:
                raise IssueDetailRouteUnavailable("Issue custom fields changed")
            if db.execute(
                "SELECT 1 FROM custom_values WHERE customized_type = 'Issue' "
                "AND customized_id = ? LIMIT 1", (expected_issue_id,),
            ).fetchone() is not None:
                raise IssueDetailRouteUnavailable("Issue custom values changed")

            _guard_row(
                db, "issues", expected_issue_id,
                {"subject": MAX_TEXT_BYTES, "description": MAX_DESCRIPTION_BYTES,
                 "start_date": 32, "due_date": 32, "created_on": 64,
                 "updated_on": 64, "closed_on": 64},
                ("project_id", "tracker_id", "status_id", "priority_id",
                 "author_id", "done_ratio", "is_private", "root_id", "lft", "rgt"),
                ("parent_id", "assigned_to_id", "category_id", "fixed_version_id"),
            )
            estimate_shape = db.execute(
                "SELECT typeof(estimated_hours) AS kind FROM issues WHERE id = ?",
                (expected_issue_id,),
            ).fetchone()
            if estimate_shape is None or estimate_shape["kind"] != "null":
                raise IssueDetailRouteUnavailable("Issue estimate changed")
            issue = _row(
                db, "issues",
                ("id", "project_id", "tracker_id", "status_id", "priority_id",
                 "author_id", "subject", "description", "start_date", "due_date",
                 "done_ratio", "is_private", "estimated_hours", "parent_id",
                 "assigned_to_id", "category_id", "fixed_version_id", "root_id",
                 "lft", "rgt", "created_on", "updated_on", "closed_on"),
                expected_issue_id,
            )
            if (
                issue["project_id"] != expected_project_id
                or issue["is_private"] != 0
                or issue["estimated_hours"] is not None
                or any(issue[name] is not None for name in (
                    "parent_id", "assigned_to_id", "fixed_version_id",
                ))
                or issue["root_id"] != expected_issue_id
                or type(issue["lft"]) is not int or type(issue["rgt"]) is not int
                or issue["rgt"] != issue["lft"] + 1
                or db.execute(
                    "SELECT 1 FROM issues WHERE parent_id = ? LIMIT 1",
                    (expected_issue_id,),
                ).fetchone() is not None
            ):
                raise IssueDetailRouteUnavailable("Issue shape changed")
            tracker_id = _id(issue["tracker_id"])
            status_id = _id(issue["status_id"])
            priority_id = _id(issue["priority_id"])
            author_id = _id(issue["author_id"])
            subject = _text(issue["subject"], required=True)
            description = _text(issue["description"], limit=MAX_DESCRIPTION_BYTES)
            start_date = _date(issue["start_date"])
            due_date = _date(issue["due_date"])
            done_ratio = _integer(issue["done_ratio"])
            if not 0 <= done_ratio <= 100:
                raise IssueDetailRouteUnavailable("Issue completion changed")
            created_on = _timestamp(issue["created_on"], required=True)
            updated_on = _timestamp(issue["updated_on"], required=True)
            closed_on = _timestamp(issue["closed_on"])

            _guard_row(db, "trackers", tracker_id, {"name": MAX_TEXT_BYTES})
            tracker = _row(db, "trackers", ("id", "name"), tracker_id)
            tracker_name = _text(tracker["name"], required=True)
            _guard_row(
                db, "issue_statuses", status_id, {"name": MAX_TEXT_BYTES},
                ("is_closed",),
            )
            status = _row(
                db, "issue_statuses", ("id", "name", "is_closed"), status_id,
            )
            status_name = _text(status["name"], required=True)
            status_closed = _bool(status["is_closed"])
            _guard_row(
                db, "enumerations", priority_id,
                {"name": MAX_TEXT_BYTES, "type": 32},
            )
            priority = _row(
                db, "enumerations", ("id", "name", "type"), priority_id,
            )
            if priority["type"] != "IssuePriority":
                raise IssueDetailRouteUnavailable("Issue priority changed")
            priority_name = _text(priority["name"], required=True)
            _guard_row(
                db, "users", author_id,
                {"type": 32, "firstname": MAX_TEXT_BYTES,
                 "lastname": MAX_TEXT_BYTES},
            )
            author = _row(
                db, "users", ("id", "type", "firstname", "lastname"), author_id,
            )
            if author["type"] != "User":
                raise IssueDetailRouteUnavailable("Issue author changed")
            firstname = _text(author["firstname"], required=True)
            lastname = _text(author["lastname"], required=True)
            author_name = f"{firstname} {lastname}"
            category_id = issue["category_id"]
            category_name = None
            if category_id is not None:
                category_id = _id(category_id)
                _guard_row(
                    db, "issue_categories", category_id,
                    {"name": MAX_TEXT_BYTES}, ("project_id",),
                )
                category = _row(
                    db, "issue_categories", ("id", "project_id", "name"), category_id,
                )
                if category["project_id"] != expected_project_id:
                    raise IssueDetailRouteUnavailable("Issue category project changed")
                category_name = _text(category["name"], required=True)

            values: list[object] = [
                "issue-detail-v2", expected_anonymous_id, expected_role_id,
                expected_project_id, expected_issue_id,
                "rest_api_enabled=1", "login_required=0",
                "user_format=firstname_lastname", project_name, 1, True, 2,
                role["permissions"], role_settings, True,
                expected_issue_id, expected_project_id, project_name,
                tracker_id, tracker_name, status_id, status_name, status_closed,
                priority_id, priority_name, author_id, author_name,
                firstname, lastname, category_id, category_name,
                subject, description, start_date, due_date,
                done_ratio, False, None, None, created_on, updated_on, closed_on,
            ]
            if _digest(values) != expected_digest:
                raise IssueDetailRouteUnavailable("Issue approval changed")

            rendered = json.dumps(
                {"issue": {
                    "id": expected_issue_id,
                    "project": {"id": expected_project_id, "name": project_name},
                    "tracker": {"id": tracker_id, "name": tracker_name},
                    "status": {"id": status_id, "name": status_name,
                               "is_closed": status_closed},
                    "priority": {"id": priority_id, "name": priority_name},
                    "author": {"id": author_id, "name": author_name},
                    **({"category": {"id": category_id, "name": category_name}}
                       if category_id is not None else {}),
                    "subject": subject, "description": description,
                    "start_date": start_date, "due_date": due_date,
                    "done_ratio": done_ratio, "is_private": False,
                    "estimated_hours": None, "total_estimated_hours": None,
                    "created_on": created_on, "updated_on": updated_on,
                    "closed_on": closed_on,
                }},
                ensure_ascii=False, allow_nan=False, separators=(",", ":"),
            )
            for character, escape in (
                ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
            ):
                rendered = rendered.replace(character, escape)
            body = rendered.encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise IssueDetailRouteUnavailable("Issue JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise IssueDetailRouteUnavailable("Issue database changed during read")
        return body
    except IssueDetailRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError, KeyError,
    ) as exc:
        raise IssueDetailRouteUnavailable("Issue database is unavailable") from exc
