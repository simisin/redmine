# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded project issue-category API response from guarded SQLite."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ISSUE_CATEGORIES_JSON_BYTES = 64 * 1024
MAX_CATEGORIES = 256
MAX_NAME_BYTES = 4096
MAX_NAME_CHARACTERS = MAX_NAME_BYTES + 1
SQLITE_READ_SECONDS = 0.25
MAX_ID = 2**63 - 1


class IssueCategoriesRouteUnavailable(ValueError):
    """The Python route cannot safely replace the Rails response."""


def _valid_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise IssueCategoriesRouteUnavailable("Issue category identifier is invalid")
    return value


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _json_bytes(payload: dict[str, object]) -> bytes:
    serialized = json.dumps(
        payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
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
    if len(body) > MAX_ISSUE_CATEGORIES_JSON_BYTES:
        raise IssueCategoriesRouteUnavailable("Issue category JSON exceeds the limit")
    return body


def _name(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) >= MAX_NAME_CHARACTERS
        or len(value.encode("utf-8")) > MAX_NAME_BYTES
    ):
        raise IssueCategoriesRouteUnavailable("Issue category name is unsupported")
    return value


def issue_categories_json(database_path: Path, project_id: int) -> bytes:
    """Build the core JSON after Rails has authorized the canonical project ID."""
    if type(project_id) is not int or not 0 < project_id <= MAX_ID:
        raise IssueCategoriesRouteUnavailable("Project ID is invalid")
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
                raise IssueCategoriesRouteUnavailable(
                    "Issue category database journal mode is unsupported"
                )
            database.execute("BEGIN")
            project = database.execute(
                "SELECT id, substr(name, 1, ?) AS name FROM projects WHERE id = ?",
                (MAX_NAME_CHARACTERS, project_id),
            ).fetchone()
            if project is None or type(project["id"]) is not int or project["id"] != project_id:
                raise IssueCategoriesRouteUnavailable("Project is unavailable")
            project_name = _name(project["name"])
            rows = database.execute(
                "SELECT id, project_id, substr(name, 1, ?) AS name, assigned_to_id "
                "FROM issue_categories WHERE project_id = ? ORDER BY name LIMIT ?",
                (MAX_NAME_CHARACTERS, project_id, MAX_CATEGORIES + 1),
            ).fetchall()
        if len(rows) > MAX_CATEGORIES:
            raise IssueCategoriesRouteUnavailable("Issue category count exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise IssueCategoriesRouteUnavailable("Issue category database changed during read")

        categories: list[dict[str, object]] = []
        seen_names: set[str] = set()
        for row in rows:
            identifier = row["id"]
            if type(identifier) is not int or not 0 < identifier <= MAX_ID:
                raise IssueCategoriesRouteUnavailable("Issue category ID is invalid")
            if type(row["project_id"]) is not int or row["project_id"] != project_id:
                raise IssueCategoriesRouteUnavailable("Issue category project differs")
            if row["assigned_to_id"] is not None:
                raise IssueCategoriesRouteUnavailable("Assigned categories require Rails")
            name = _name(row["name"])
            if name in seen_names:
                raise IssueCategoriesRouteUnavailable("Issue category order is ambiguous")
            seen_names.add(name)
            categories.append(
                {
                    "id": identifier,
                    "project": {"id": project_id, "name": project_name},
                    "name": name,
                }
            )
        return _json_bytes({"issue_categories": categories, "total_count": len(categories)})
    except IssueCategoriesRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable,
        OSError,
        sqlite3.Error,
        UnicodeError,
        OverflowError,
        RuntimeError,
        TypeError,
    ) as exc:
        raise IssueCategoriesRouteUnavailable("Issue category database is unavailable") from exc


def issue_category_detail_json(
    database_path: Path,
    category_id: int,
    *,
    expected_category_id: int,
    expected_project_id: int,
    expected_admin_id: int,
    expected_category_name_digest: str,
    expected_project_name_digest: str,
) -> bytes:
    """Render a Rails-approved unassigned category from one SQLite snapshot."""
    for value in (category_id, expected_category_id, expected_project_id, expected_admin_id):
        _valid_id(value)
    if category_id != expected_category_id:
        raise IssueCategoriesRouteUnavailable("Approved category changed")
    for digest in (expected_category_name_digest, expected_project_name_digest):
        if not isinstance(digest, str) or len(digest) != 64 or any(
            character not in "0123456789abcdef" for character in digest
        ):
            raise IssueCategoriesRouteUnavailable("Approved name digest is invalid")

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
                raise IssueCategoriesRouteUnavailable("Unsupported journal mode")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT value FROM settings WHERE name = 'rest_api_enabled' ORDER BY id DESC LIMIT 2"
            ).fetchall()
            if len(settings) != 1 or settings[0]["value"] != "1":
                raise IssueCategoriesRouteUnavailable("REST API setting changed")
            admin = database.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ?", (expected_admin_id,)
            ).fetchone()
            if admin is None or (
                _valid_id(admin["id"]) != expected_admin_id or admin["type"] != "User"
                or admin["status"] != 1 or admin["admin"] != 1
            ):
                raise IssueCategoriesRouteUnavailable("Administrator changed")
            project = database.execute(
                "SELECT id, status, is_public, substr(name, 1, ?) AS name "
                "FROM projects WHERE id = ?",
                (MAX_NAME_CHARACTERS, expected_project_id),
            ).fetchone()
            if project is None or (
                _valid_id(project["id"]) != expected_project_id
                or project["status"] != 1 or project["is_public"] != 1
            ):
                raise IssueCategoriesRouteUnavailable("Project changed")
            project_name = _name(project["name"])
            if _digest(project_name) != expected_project_name_digest:
                raise IssueCategoriesRouteUnavailable("Project name changed")
            modules = database.execute(
                "SELECT id FROM enabled_modules WHERE project_id = ? "
                "AND name = 'issue_tracking' LIMIT 2", (expected_project_id,)
            ).fetchall()
            if len(modules) != 1:
                raise IssueCategoriesRouteUnavailable("Issue module changed")
            category = database.execute(
                "SELECT id, project_id, substr(name, 1, ?) AS name, assigned_to_id "
                "FROM issue_categories WHERE id = ?",
                (MAX_NAME_CHARACTERS, category_id),
            ).fetchone()
            if category is None or (
                _valid_id(category["id"]) != category_id
                or _valid_id(category["project_id"]) != expected_project_id
                or category["assigned_to_id"] is not None
            ):
                raise IssueCategoriesRouteUnavailable("Category changed")
            category_name = _name(category["name"])
            if _digest(category_name) != expected_category_name_digest:
                raise IssueCategoriesRouteUnavailable("Category name changed")
        if _sqlite_file(database_path) != identity:
            raise IssueCategoriesRouteUnavailable("Database changed during read")
        return _json_bytes({
            "issue_category": {
                "id": category_id,
                "project": {"id": expected_project_id, "name": project_name},
                "name": category_name,
            }
        })
    except IssueCategoriesRouteUnavailable:
        raise
    except (OSError, sqlite3.Error, ProjectRouteUnavailable, RuntimeError,
            UnicodeError, OverflowError, TypeError, ValueError) as exc:
        raise IssueCategoriesRouteUnavailable("Issue category database is unavailable") from exc
