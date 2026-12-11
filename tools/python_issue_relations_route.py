# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a bounded issue relation list after Rails authorization."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_news_route import _id, _setting
from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_RELATIONS = 256
MAX_JSON_BYTES = 64 * 1024
READ_SECONDS = 0.25
RELATION_ORDER = {
    "relates": 1,
    "duplicates": 2,
    "duplicated": 3,
    "blocks": 4,
    "blocked": 5,
    "precedes": 6,
    "follows": 7,
    "copied_to": 8,
    "copied_from": 9,
}


class IssueRelationsRouteUnavailable(ValueError):
    """Rails must render this issue relation response."""


def _valid_id(value: object) -> int:
    try:
        return _id(value)
    except ValueError as exc:
        raise IssueRelationsRouteUnavailable("Issue relation identifier is invalid") from exc


def _approved_context(
    db: sqlite3.Connection, project_id: int, admin_id: int
) -> None:
    if _setting(db, "rest_api_enabled") != "1":
        raise IssueRelationsRouteUnavailable("REST API setting changed")

    admin = db.execute(
        "SELECT id, type, status, admin FROM users WHERE id = ?", (admin_id,)
    ).fetchone()
    if (
        admin is None
        or _valid_id(admin["id"]) != admin_id
        or admin["type"] != "User"
        or admin["status"] != 1
        or admin["admin"] != 1
    ):
        raise IssueRelationsRouteUnavailable("Administrator changed")

    project = db.execute(
        "SELECT id, status, is_public FROM projects WHERE id = ?", (project_id,)
    ).fetchone()
    if (
        project is None
        or _valid_id(project["id"]) != project_id
        or project["status"] != 1
        or project["is_public"] != 1
    ):
        raise IssueRelationsRouteUnavailable("Project changed")
    modules = db.execute(
        "SELECT id FROM enabled_modules WHERE project_id = ? "
        "AND name = 'issue_tracking' LIMIT 2",
        (project_id,),
    ).fetchall()
    if len(modules) != 1:
        raise IssueRelationsRouteUnavailable("Issue module changed")


def issue_relations_json(
    database_path: Path,
    issue_id: int,
    *,
    expected_issue_id: int,
    expected_project_id: int,
    expected_admin_id: int,
) -> bytes:
    """Read authorization state and all relation rows in one SQLite snapshot."""
    for value in (issue_id, expected_issue_id, expected_project_id, expected_admin_id):
        _valid_id(value)
    if issue_id != expected_issue_id:
        raise IssueRelationsRouteUnavailable("Approved issue changed")

    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal"
            }:
                raise IssueRelationsRouteUnavailable("Unsupported journal mode")
            db.execute("BEGIN")
            _approved_context(db, expected_project_id, expected_admin_id)

            issue = db.execute(
                "SELECT id, project_id, is_private FROM issues WHERE id = ?",
                (issue_id,),
            ).fetchone()
            if (
                issue is None
                or _valid_id(issue["id"]) != issue_id
                or _valid_id(issue["project_id"]) != expected_project_id
                or issue["is_private"] != 0
            ):
                raise IssueRelationsRouteUnavailable("Issue changed")

            rows = db.execute(
                "SELECT id, issue_from_id, issue_to_id, relation_type, delay "
                "FROM issue_relations WHERE issue_from_id = ? OR issue_to_id = ? "
                "LIMIT ?",
                (issue_id, issue_id, MAX_RELATIONS + 1),
            ).fetchall()
            if len(rows) > MAX_RELATIONS:
                raise IssueRelationsRouteUnavailable("Too many relations")
            ids_seen: set[int] = set()
            items: list[dict[str, object]] = []
            for row in rows:
                relation_id = _valid_id(row["id"])
                from_id = _valid_id(row["issue_from_id"])
                to_id = _valid_id(row["issue_to_id"])
                relation_type = row["relation_type"]
                delay = row["delay"]
                if (
                    relation_id in ids_seen
                    or issue_id not in (from_id, to_id)
                    or relation_type not in RELATION_ORDER
                    or (delay is not None and (type(delay) is not int or abs(delay) > 2**63 - 1))
                ):
                    raise IssueRelationsRouteUnavailable("Unsupported relation")
                ids_seen.add(relation_id)
                for endpoint_id in (from_id, to_id):
                    endpoint = db.execute(
                        "SELECT id, project_id, is_private FROM issues WHERE id = ?",
                        (endpoint_id,),
                    ).fetchone()
                    if (
                        endpoint is None
                        or _valid_id(endpoint["id"]) != endpoint_id
                        or _valid_id(endpoint["project_id"]) != expected_project_id
                        or endpoint["is_private"] != 0
                    ):
                        raise IssueRelationsRouteUnavailable("Relation endpoint changed")
                items.append({
                    "id": relation_id,
                    "issue_id": from_id,
                    "issue_to_id": to_id,
                    "relation_type": relation_type,
                    "delay": delay,
                })
        if _sqlite_file(database_path) != identity:
            raise IssueRelationsRouteUnavailable("Database changed during read")
        items.sort(key=lambda row: (RELATION_ORDER[row["relation_type"]], row["id"]))
        body = json.dumps(
            {"relations": items}, ensure_ascii=False, allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(body) > MAX_JSON_BYTES:
            raise IssueRelationsRouteUnavailable("Relation JSON exceeds the limit")
        return body
    except IssueRelationsRouteUnavailable:
        raise
    except (OSError, sqlite3.Error, ProjectRouteUnavailable, RuntimeError,
            UnicodeError, OverflowError, TypeError, ValueError) as exc:
        raise IssueRelationsRouteUnavailable("Relation database is unavailable") from exc


def issue_relation_detail_json(
    database_path: Path,
    relation_id: int,
    *,
    expected_relation_id: int,
    expected_from_id: int,
    expected_to_id: int,
    expected_project_id: int,
    expected_admin_id: int,
) -> bytes:
    """Render one bound relation from a guarded SQLite snapshot."""
    for value in (
        relation_id, expected_relation_id, expected_from_id, expected_to_id,
        expected_project_id, expected_admin_id,
    ):
        _valid_id(value)
    if relation_id != expected_relation_id:
        raise IssueRelationsRouteUnavailable("Approved relation changed")

    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal"
            }:
                raise IssueRelationsRouteUnavailable("Unsupported journal mode")
            db.execute("BEGIN")
            _approved_context(db, expected_project_id, expected_admin_id)

            row = db.execute(
                "SELECT id, issue_from_id, issue_to_id, relation_type, delay "
                "FROM issue_relations WHERE id = ?", (relation_id,)
            ).fetchone()
            if row is None:
                raise IssueRelationsRouteUnavailable("Relation changed")
            from_id = _valid_id(row["issue_from_id"])
            to_id = _valid_id(row["issue_to_id"])
            relation_type = row["relation_type"]
            delay = row["delay"]
            if (
                _valid_id(row["id"]) != relation_id
                or from_id != expected_from_id
                or to_id != expected_to_id
                or relation_type not in RELATION_ORDER
                or (delay is not None and (type(delay) is not int or abs(delay) > 2**63 - 1))
            ):
                raise IssueRelationsRouteUnavailable("Relation changed")

            for endpoint_id in (from_id, to_id):
                endpoint = db.execute(
                    "SELECT id, project_id, is_private FROM issues WHERE id = ?",
                    (endpoint_id,),
                ).fetchone()
                if (
                    endpoint is None
                    or _valid_id(endpoint["id"]) != endpoint_id
                    or _valid_id(endpoint["project_id"]) != expected_project_id
                    or endpoint["is_private"] != 0
                ):
                    raise IssueRelationsRouteUnavailable("Relation endpoint changed")

            item = {
                "id": relation_id,
                "issue_id": from_id,
                "issue_to_id": to_id,
                "relation_type": relation_type,
                "delay": delay,
            }
        if _sqlite_file(database_path) != identity:
            raise IssueRelationsRouteUnavailable("Database changed during read")
        body = json.dumps(
            {"relation": item}, ensure_ascii=False, allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(body) > MAX_JSON_BYTES:
            raise IssueRelationsRouteUnavailable("Relation JSON exceeds the limit")
        return body
    except IssueRelationsRouteUnavailable:
        raise
    except (OSError, sqlite3.Error, ProjectRouteUnavailable, RuntimeError,
            UnicodeError, OverflowError, TypeError, ValueError) as exc:
        raise IssueRelationsRouteUnavailable("Relation database is unavailable") from exc
