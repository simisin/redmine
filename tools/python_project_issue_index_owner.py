# SPDX-License-Identifier: GPL-2.0-or-later
"""Certify a bounded project issue index against Rails and one SQLite snapshot."""

from __future__ import annotations

import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_issue_detail_route import (
    DIGEST, IssueDetailRouteUnavailable, _bool, _digest, _guard_row,
    _id, _row, _setting, _text,
)
from python_issue_index_shadow import (
    MAX_ISSUES, READ_SECONDS, IssueIndexShadowUnavailable,
    _issue, _issue_values, _render,
)
from python_project_route import ProjectRouteUnavailable, _sqlite_file

PROJECT_IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]{0,49}\Z")


class ProjectIssueIndexOwnerUnavailable(ValueError):
    """The project issue index is outside the certified owner profile."""


def project_issue_index_certified_json(
    database_path: Path, project_identifier: str, *, expected_project_id: int,
    expected_ids: tuple[int, ...], expected_count: int,
    expected_anonymous_id: int, expected_role_id: int, expected_digest: str,
) -> bytes:
    """Render only an exact Rails-approved page; authorization remains with Rails."""
    try:
        if (
            type(project_identifier) is not str
            or PROJECT_IDENTIFIER.fullmatch(project_identifier) is None
            or type(expected_ids) is not tuple
            or len(expected_ids) > MAX_ISSUES
            or any(type(identifier) is not int for identifier in expected_ids)
            or list(expected_ids) != sorted(set(expected_ids), reverse=True)
            or type(expected_count) is not int
            or expected_count != len(expected_ids)
            or type(expected_digest) is not str
            or DIGEST.fullmatch(expected_digest) is None
        ):
            raise ProjectIssueIndexOwnerUnavailable("Project issue approval is invalid")
        for identifier in (
            expected_project_id, expected_anonymous_id,
            expected_role_id, *expected_ids,
        ):
            _id(identifier)
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise ProjectIssueIndexOwnerUnavailable("Project issue owner requires UTC")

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
                raise ProjectIssueIndexOwnerUnavailable("SQLite journal mode is unsupported")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")

            _setting(db, "rest_api_enabled", "1", required=True)
            _setting(db, "login_required", "0")
            _setting(db, "user_format", "firstname_lastname")
            if db.execute(
                "SELECT 1 FROM custom_fields WHERE type = 'IssueCustomField' LIMIT 1"
            ).fetchone():
                raise ProjectIssueIndexOwnerUnavailable("Issue custom fields are unsupported")

            _guard_row(
                db, "projects", expected_project_id,
                {"name": 4096, "identifier": 50},
                ("status", "is_public"), ("parent_id",),
            )
            project = _row(
                db, "projects", ("id", "name", "identifier", "status", "is_public", "parent_id"),
                expected_project_id,
            )
            if (
                project["identifier"] != project_identifier
                or project["status"] != 1
                or not _bool(project["is_public"])
                or project["parent_id"] is not None
                or db.execute(
                    "SELECT 1 FROM projects WHERE parent_id = ? LIMIT 1", (expected_project_id,)
                ).fetchone()
                or db.execute(
                    "SELECT 1 FROM enabled_modules WHERE project_id = ? "
                    "AND name = 'issue_tracking' LIMIT 1", (expected_project_id,)
                ).fetchone() is None
            ):
                raise ProjectIssueIndexOwnerUnavailable("Project scope changed")
            project_name = _text(project["name"], required=True, limit=4096)

            _guard_row(
                db, "users", expected_anonymous_id,
                {"type": 32, "lastname": 4096}, ("status",),
            )
            anonymous = _row(
                db, "users", ("id", "type", "status", "lastname"), expected_anonymous_id,
            )
            if (
                anonymous["type"] != "AnonymousUser"
                or anonymous["status"] != 0
                or anonymous["lastname"] != "Anonymous"
                or [row[0] for row in db.execute(
                    "SELECT id FROM users WHERE type = 'AnonymousUser' LIMIT 2"
                ).fetchall()] != [expected_anonymous_id]
            ):
                raise ProjectIssueIndexOwnerUnavailable("Anonymous principal changed")
            _guard_row(
                db, "roles", expected_role_id,
                {"permissions": 16384, "settings": 16384}, ("builtin",),
            )
            role = _row(
                db, "roles", ("id", "builtin", "permissions", "settings"), expected_role_id,
            )
            if (
                role["builtin"] != 2
                or [row[0] for row in db.execute(
                    "SELECT id FROM roles WHERE builtin = 2 LIMIT 2"
                ).fetchall()] != [expected_role_id]
                or _text(role["permissions"], required=True, limit=16384) is None
                or db.execute(
                    "SELECT 1 FROM members INNER JOIN users ON users.id = members.user_id "
                    "WHERE users.type = 'GroupAnonymous' LIMIT 1"
                ).fetchone()
            ):
                raise ProjectIssueIndexOwnerUnavailable("Anonymous role changed")
            role_settings = _text(role["settings"], limit=16384)

            current_ids = [row[0] for row in db.execute(
                "SELECT issues.id FROM issues "
                "INNER JOIN issue_statuses ON issue_statuses.id = issues.status_id "
                "WHERE issues.project_id = ? AND issue_statuses.is_closed = 0 "
                "AND issues.is_private = 0 ORDER BY issues.id DESC LIMIT 26",
                (expected_project_id,),
            ).fetchall()]
            if current_ids != list(expected_ids):
                raise ProjectIssueIndexOwnerUnavailable("Project issue selection changed")

            issues = [_issue(db, identifier) for identifier in expected_ids]
            if any(issue["project"]["id"] != expected_project_id for issue in issues):
                raise ProjectIssueIndexOwnerUnavailable("Issue project changed")
            values: list[object] = [
                "project-issue-index-v1", expected_project_id,
                project_identifier, project_name,
                expected_anonymous_id, expected_role_id,
                role["permissions"], role_settings,
                len(expected_ids), 0, MAX_ISSUES,
            ]
            for issue in issues:
                values.extend(_issue_values(issue))
            if _digest(values) != expected_digest:
                raise ProjectIssueIndexOwnerUnavailable("Project issue approval changed")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise ProjectIssueIndexOwnerUnavailable("Project issue database changed during read")
        if _sqlite_file(database_path) != identity:
            raise ProjectIssueIndexOwnerUnavailable("Project issue database changed during read")
        return _render(issues)
    except ProjectIssueIndexOwnerUnavailable:
        raise
    except (
        IssueDetailRouteUnavailable, IssueIndexShadowUnavailable,
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError, RecursionError,
    ) as exc:
        raise ProjectIssueIndexOwnerUnavailable("Project issue owner is unavailable") from exc
