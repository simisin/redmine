# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a bounded issue index shadow; Rails remains the serving authority."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_issue_detail_route import (
    IssueDetailRouteUnavailable,
    _bool,
    _date,
    _guard_row,
    _id,
    _row,
    _setting,
    _text,
    _timestamp,
)
from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ISSUES = 25
MAX_ORACLE_BYTES = 256 * 1024
MAX_TEXT_BYTES = 4096
MAX_DESCRIPTION_BYTES = 8192
READ_SECONDS = 0.5


class IssueIndexShadowUnavailable(ValueError):
    """The bounded Python projection cannot match this Rails response."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise IssueIndexShadowUnavailable("Oracle JSON contains duplicate keys")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise IssueIndexShadowUnavailable("Oracle JSON contains a nonstandard number")


def _bounded_integer(value: str) -> int:
    if len(value) > 19:
        raise IssueIndexShadowUnavailable("Oracle JSON integer is too large")
    return int(value)


def _oracle_ids(body: bytes) -> list[int]:
    if type(body) is not bytes or len(body) > MAX_ORACLE_BYTES:
        raise IssueIndexShadowUnavailable("Oracle JSON size is unsupported")
    oracle = json.loads(
        body, object_pairs_hook=_unique_object, parse_constant=_invalid_constant,
        parse_int=_bounded_integer,
    )
    if type(oracle) is not dict or set(oracle) != {
        "issues", "total_count", "offset", "limit",
    }:
        raise IssueIndexShadowUnavailable("Oracle metadata is unsupported")
    issues = oracle["issues"]
    if (
        type(issues) is not list
        or len(issues) > MAX_ISSUES
        or type(oracle["total_count"]) is not int
        or oracle["total_count"] != len(issues)
        or type(oracle["offset"]) is not int
        or oracle["offset"] != 0
        or type(oracle["limit"]) is not int
        or oracle["limit"] != MAX_ISSUES
    ):
        raise IssueIndexShadowUnavailable("Oracle page is unsupported")
    ids: list[int] = []
    for issue in issues:
        if type(issue) is not dict:
            raise IssueIndexShadowUnavailable("Oracle issue is invalid")
        ids.append(_id(issue.get("id")))
    if ids != sorted(set(ids), reverse=True):
        raise IssueIndexShadowUnavailable("Oracle issue order is unsupported")
    return ids


def _no_related_rows(db: sqlite3.Connection, issue_id: int) -> None:
    checks = (
        ("SELECT 1 FROM issues WHERE parent_id = ? LIMIT 1", (issue_id,)),
        ("SELECT 1 FROM attachments WHERE container_type = 'Issue' AND container_id = ? LIMIT 1", (issue_id,)),
        ("SELECT 1 FROM issue_relations WHERE issue_from_id = ? OR issue_to_id = ? LIMIT 1", (issue_id, issue_id)),
        ("SELECT 1 FROM time_entries WHERE issue_id = ? LIMIT 1", (issue_id,)),
        ("SELECT 1 FROM custom_values WHERE customized_type = 'Issue' AND customized_id = ? LIMIT 1", (issue_id,)),
    )
    if any(db.execute(sql, args).fetchone() for sql, args in checks):
        raise IssueIndexShadowUnavailable("Issue has unsupported related rows")


def _issue(db: sqlite3.Connection, issue_id: int) -> dict[str, object]:
    _guard_row(
        db, "issues", issue_id,
        {
            "subject": MAX_TEXT_BYTES,
            "description": MAX_DESCRIPTION_BYTES,
            "start_date": 32,
            "due_date": 32,
            "created_on": 64,
            "updated_on": 64,
            "closed_on": 64,
        },
        (
            "project_id", "tracker_id", "status_id", "priority_id", "author_id",
            "root_id", "lft", "rgt", "done_ratio", "is_private",
        ),
        ("parent_id", "assigned_to_id", "category_id", "fixed_version_id"),
    )
    rows = db.execute(
        "SELECT id, project_id, tracker_id, status_id, priority_id, author_id, "
        "root_id, lft, rgt, done_ratio, is_private, parent_id, assigned_to_id, "
        "category_id, fixed_version_id, subject, description, start_date, "
        "due_date, created_on, updated_on, closed_on, "
        "typeof(estimated_hours) AS estimate_type "
        "FROM issues WHERE id = ? LIMIT 2", (issue_id,),
    ).fetchall()
    if len(rows) != 1 or rows[0]["estimate_type"] != "null":
        raise IssueIndexShadowUnavailable("Issue estimate is unsupported")
    issue = rows[0]
    if (
        issue["id"] != issue_id or issue["root_id"] != issue_id
        or issue["parent_id"] is not None
        or issue["rgt"] != issue["lft"] + 1
        or issue["assigned_to_id"] is not None
        or issue["category_id"] is not None
        or issue["fixed_version_id"] is not None
        or _bool(issue["is_private"])
        or type(issue["done_ratio"]) is not int
        or not 0 <= issue["done_ratio"] <= 100
    ):
        raise IssueIndexShadowUnavailable("Issue is outside the simple public subset")
    _no_related_rows(db, issue_id)

    project_id = _id(issue["project_id"])
    _guard_row(db, "projects", project_id, {"name": MAX_TEXT_BYTES},
               ("status", "is_public"), ("parent_id",))
    project = _row(db, "projects", ("id", "name", "status", "is_public", "parent_id"), project_id)
    if project["status"] != 1 or not _bool(project["is_public"]) or project["parent_id"] is not None:
        raise IssueIndexShadowUnavailable("Issue project is not public and active")

    tracker_id = _id(issue["tracker_id"])
    _guard_row(db, "trackers", tracker_id, {"name": MAX_TEXT_BYTES})
    tracker = _row(db, "trackers", ("id", "name"), tracker_id)

    status_id = _id(issue["status_id"])
    _guard_row(db, "issue_statuses", status_id, {"name": MAX_TEXT_BYTES}, ("is_closed",))
    status = _row(db, "issue_statuses", ("id", "name", "is_closed"), status_id)
    if _bool(status["is_closed"]):
        raise IssueIndexShadowUnavailable("Closed issues are outside the default query")

    priority_id = _id(issue["priority_id"])
    _guard_row(db, "enumerations", priority_id,
               {"type": 32, "name": MAX_TEXT_BYTES})
    priority = _row(db, "enumerations", ("id", "type", "name"), priority_id)
    if priority["type"] != "IssuePriority":
        raise IssueIndexShadowUnavailable("Issue priority type changed")

    author_id = _id(issue["author_id"])
    _guard_row(db, "users", author_id,
               {"type": 32, "firstname": MAX_TEXT_BYTES, "lastname": MAX_TEXT_BYTES},
               ("status",))
    author = _row(db, "users", ("id", "type", "status", "firstname", "lastname"), author_id)
    if author["type"] != "User" or author["status"] != 1:
        raise IssueIndexShadowUnavailable("Issue author is unsupported")
    author_name = f"{_text(author['firstname'], required=True)} {_text(author['lastname'], required=True)}"

    return {
        "id": issue_id,
        "project": {"id": project_id, "name": _text(project["name"], required=True)},
        "tracker": {"id": tracker_id, "name": _text(tracker["name"], required=True)},
        "status": {"id": status_id, "name": _text(status["name"], required=True), "is_closed": False},
        "priority": {"id": priority_id, "name": _text(priority["name"], required=True)},
        "author": {"id": author_id, "name": author_name},
        "subject": _text(issue["subject"], required=True),
        "description": _text(issue["description"], limit=MAX_DESCRIPTION_BYTES),
        "start_date": _date(issue["start_date"]),
        "due_date": _date(issue["due_date"]),
        "done_ratio": issue["done_ratio"],
        "is_private": False,
        "estimated_hours": None,
        "total_estimated_hours": None,
        "created_on": _timestamp(issue["created_on"], required=True),
        "updated_on": _timestamp(issue["updated_on"], required=True),
        "closed_on": _timestamp(issue["closed_on"]),
    }


def issue_index_shadow_json(database_path: Path, oracle_body: bytes) -> bytes:
    """Render a Rails-selected default page without changing its serving owner."""
    try:
        ids = _oracle_ids(oracle_body)
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise IssueIndexShadowUnavailable("Issue shadow requires UTC")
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
                raise IssueIndexShadowUnavailable("Issue journal mode is unsupported")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            _setting(db, "rest_api_enabled", "1", required=True)
            _setting(db, "login_required", "0")
            _setting(db, "user_format", "firstname_lastname")
            if db.execute(
                "SELECT 1 FROM custom_fields WHERE type = 'IssueCustomField' LIMIT 1"
            ).fetchone():
                raise IssueIndexShadowUnavailable("Issue custom fields are unsupported")
            issues = [_issue(db, identifier) for identifier in ids]
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise IssueIndexShadowUnavailable("Issue database changed during read")
        if _sqlite_file(database_path) != identity:
            raise IssueIndexShadowUnavailable("Issue database changed during read")
        rendered = json.dumps(
            {"issues": issues, "total_count": len(issues), "offset": 0, "limit": MAX_ISSUES},
            ensure_ascii=False, allow_nan=False, separators=(",", ":"),
        )
        for character, escape in (
            ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
            ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
        ):
            rendered = rendered.replace(character, escape)
        candidate = rendered.encode("utf-8")
        if len(candidate) > MAX_ORACLE_BYTES or candidate != oracle_body:
            raise IssueIndexShadowUnavailable("Python index differs from Rails")
        return candidate
    except IssueIndexShadowUnavailable:
        raise
    except (
        IssueDetailRouteUnavailable, ProjectRouteUnavailable, OSError, sqlite3.Error,
        UnicodeError, OverflowError, RuntimeError, json.JSONDecodeError, TypeError, ValueError,
        RecursionError,
    ) as exc:
        raise IssueIndexShadowUnavailable("Issue shadow data is unavailable") from exc
