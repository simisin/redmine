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
    DIGEST,
    IssueDetailRouteUnavailable,
    _bool,
    _date,
    _digest,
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
    if db.execute(
        "SELECT 1 FROM enabled_modules WHERE project_id = ? "
        "AND name = 'issue_tracking' LIMIT 1", (project_id,),
    ).fetchone() is None:
        raise IssueIndexShadowUnavailable("Issue tracking module changed")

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


def _render(issues: list[dict[str, object]]) -> bytes:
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
    if len(candidate) > MAX_ORACLE_BYTES:
        raise IssueIndexShadowUnavailable("Python index is too large")
    return candidate


def _issue_values(issue: dict[str, object]) -> list[object]:
    project = issue["project"]
    tracker = issue["tracker"]
    status = issue["status"]
    priority = issue["priority"]
    author = issue["author"]
    return [
        issue["id"], project["id"], project["name"],
        tracker["id"], tracker["name"], status["id"], status["name"],
        status["is_closed"], priority["id"], priority["name"],
        author["id"], author["name"], issue["subject"], issue["description"],
        issue["start_date"], issue["due_date"], issue["done_ratio"],
        issue["is_private"], issue["estimated_hours"],
        issue["total_estimated_hours"], issue["created_on"],
        issue["updated_on"], issue["closed_on"],
    ]


def _read_page(
    database_path: Path, ids: list[int], certify: tuple[int, int, str] | None = None,
) -> bytes:
    try:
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
            if certify is not None:
                anonymous_id, role_id, expected_digest = certify
                _guard_row(db, "users", anonymous_id,
                           {"type": 32, "lastname": MAX_TEXT_BYTES}, ("status",))
                anonymous = _row(db, "users", ("id", "type", "status", "lastname"), anonymous_id)
                if (
                    anonymous["type"] != "AnonymousUser" or anonymous["status"] != 0
                    or anonymous["lastname"] != "Anonymous"
                    or [row[0] for row in db.execute(
                        "SELECT id FROM users WHERE type = 'AnonymousUser' LIMIT 2"
                    ).fetchall()] != [anonymous_id]
                ):
                    raise IssueIndexShadowUnavailable("Anonymous principal changed")
                _guard_row(db, "roles", role_id,
                           {"permissions": 16384, "settings": 16384}, ("builtin",))
                role = _row(db, "roles", ("id", "builtin", "permissions", "settings"), role_id)
                if (
                    role["builtin"] != 2
                    or [row[0] for row in db.execute(
                        "SELECT id FROM roles WHERE builtin = 2 LIMIT 2"
                    ).fetchall()] != [role_id]
                    or _text(role["permissions"], required=True, limit=16384) is None
                ):
                    raise IssueIndexShadowUnavailable("Anonymous role changed")
                role_settings = _text(role["settings"], limit=16384)
                if db.execute(
                    "SELECT 1 FROM members INNER JOIN users ON users.id = members.user_id "
                    "WHERE users.type = 'GroupAnonymous' LIMIT 1"
                ).fetchone():
                    raise IssueIndexShadowUnavailable("Anonymous group membership changed")
                current_ids = [row[0] for row in db.execute(
                    "SELECT issues.id FROM issues "
                    "INNER JOIN issue_statuses ON issue_statuses.id = issues.status_id "
                    "INNER JOIN projects ON projects.id = issues.project_id "
                    "WHERE issue_statuses.is_closed = 0 AND projects.status = 1 "
                    "AND projects.is_public = 1 AND issues.is_private = 0 "
                    "AND EXISTS (SELECT 1 FROM enabled_modules WHERE "
                    "enabled_modules.project_id = projects.id "
                    "AND enabled_modules.name = 'issue_tracking') "
                    "ORDER BY issues.id DESC LIMIT 26"
                ).fetchall()]
                if current_ids != ids:
                    raise IssueIndexShadowUnavailable("Approved issue selection changed")
            issues = [_issue(db, identifier) for identifier in ids]
            if certify is not None:
                values: list[object] = [
                    "issue-index-v1", anonymous_id, role_id,
                    role["permissions"], role_settings, len(ids), 0, MAX_ISSUES,
                ]
                for issue in issues:
                    values.extend(_issue_values(issue))
                if _digest(values) != expected_digest:
                    raise IssueIndexShadowUnavailable("Issue index approval changed")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise IssueIndexShadowUnavailable("Issue database changed during read")
        if _sqlite_file(database_path) != identity:
            raise IssueIndexShadowUnavailable("Issue database changed during read")
        return _render(issues)
    except IssueIndexShadowUnavailable:
        raise
    except (
        IssueDetailRouteUnavailable, ProjectRouteUnavailable, OSError, sqlite3.Error,
        UnicodeError, OverflowError, RuntimeError, json.JSONDecodeError, TypeError, ValueError,
        RecursionError,
    ) as exc:
        raise IssueIndexShadowUnavailable("Issue shadow data is unavailable") from exc


def issue_index_shadow_json(database_path: Path, oracle_body: bytes) -> bytes:
    """Render a Rails-selected default page without changing its serving owner."""
    try:
        ids = _oracle_ids(oracle_body)
    except IssueIndexShadowUnavailable:
        raise
    except (
        IssueDetailRouteUnavailable, json.JSONDecodeError, UnicodeError,
        OverflowError, RecursionError, TypeError, ValueError,
    ) as exc:
        raise IssueIndexShadowUnavailable("Oracle JSON is invalid") from exc
    candidate = _read_page(database_path, ids)
    if candidate != oracle_body:
        raise IssueIndexShadowUnavailable("Python index differs from Rails")
    return candidate


def issue_index_certified_json(
    database_path: Path, expected_ids: tuple[int, ...], expected_count: int,
    expected_anonymous_id: int, expected_role_id: int, expected_digest: str,
) -> bytes:
    """Verify a Rails preflight against one read-only SQLite snapshot."""
    if (
        type(expected_ids) is not tuple or len(expected_ids) > MAX_ISSUES
        or any(type(identifier) is not int for identifier in expected_ids)
        or list(expected_ids) != sorted(set(expected_ids), reverse=True)
        or type(expected_count) is not int or expected_count != len(expected_ids)
        or type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None
    ):
        raise IssueIndexShadowUnavailable("Issue index approval is invalid")
    for identifier in (*expected_ids, expected_anonymous_id, expected_role_id):
        try:
            _id(identifier)
        except IssueDetailRouteUnavailable as exc:
            raise IssueIndexShadowUnavailable("Issue index approval is invalid") from exc
    return _read_page(
        database_path, list(expected_ids),
        (expected_anonymous_id, expected_role_id, expected_digest),
    )
