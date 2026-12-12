"""Bounded SQLite renderer for a Rails-approved project versions JSON index."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import date
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp

MAX_ID = 2**63 - 1
MAX_GLOBAL_VERSIONS = 512
MAX_PROJECT_VERSIONS = 128
MAX_TEXT_BYTES = 4096
MAX_BODY_BYTES = 128 * 1024
MAX_DETAIL_BODY_BYTES = 16 * 1024
SQLITE_READ_SECONDS = 0.25
IDENTIFIER = re.compile(r"(?![0-9]+\Z)[a-z0-9_-]{1,100}\Z", re.ASCII)
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class VersionsRouteUnavailable(ValueError):
    """The Python version list cannot safely replace Rails."""


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise VersionsRouteUnavailable("Version identifier is invalid")
    return value


def _text(value: object, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value):
        raise VersionsRouteUnavailable("Version field is invalid")
    if len(value.encode("utf-8")) > MAX_TEXT_BYTES:
        raise VersionsRouteUnavailable("Version field exceeds the limit")
    return value


def _date(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) != 10:
        raise VersionsRouteUnavailable("Version due date is invalid")
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise VersionsRouteUnavailable("Version due date is invalid")
    except ValueError as exc:
        raise VersionsRouteUnavailable("Version due date is invalid") from exc
    return value


def _time(value: object) -> str | None:
    try:
        return _timestamp(value)
    except ProjectRouteUnavailable as exc:
        raise VersionsRouteUnavailable("Version timestamp is unsupported") from exc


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
            raise VersionsRouteUnavailable("Version approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def versions_json(
    database_path: Path,
    project_identifier: str,
    *,
    expected_project_id: int,
    expected_admin_id: int,
    expected_digest: str,
) -> bytes:
    """Render an ordinary version list from one Rails-approved SQLite snapshot."""
    _positive_id(expected_project_id)
    _positive_id(expected_admin_id)
    if not isinstance(project_identifier, str) or IDENTIFIER.fullmatch(project_identifier) is None:
        raise VersionsRouteUnavailable("Project identifier is invalid")
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise VersionsRouteUnavailable("Version approval digest is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise VersionsRouteUnavailable("Version owner requires UTC")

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
                raise VersionsRouteUnavailable("Version database journal mode is unsupported")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT value FROM settings WHERE name = 'rest_api_enabled' "
                "ORDER BY id DESC LIMIT 2"
            ).fetchall()
            if len(settings) != 1 or settings[0]["value"] != "1":
                raise VersionsRouteUnavailable("REST API setting changed")
            admin = database.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ?",
                (expected_admin_id,),
            ).fetchone()
            if admin is None or (
                type(admin["id"]) is not int or admin["id"] != expected_admin_id
                or admin["type"] != "User" or admin["status"] != 1 or admin["admin"] != 1
            ):
                raise VersionsRouteUnavailable("Administrator changed")
            project = database.execute(
                "SELECT id, identifier, substr(name, 1, ?) AS name, status "
                "FROM projects WHERE id = ?",
                (MAX_TEXT_BYTES + 1, expected_project_id),
            ).fetchone()
            if project is None or (
                type(project["id"]) is not int or project["id"] != expected_project_id
                or project["identifier"] != project_identifier or project["status"] != 1
            ):
                raise VersionsRouteUnavailable("Project changed")
            project_name = _text(project["name"], required=True)
            modules = database.execute(
                "SELECT id FROM enabled_modules WHERE project_id = ? "
                "AND name = 'issue_tracking' LIMIT 2", (expected_project_id,),
            ).fetchall()
            if len(modules) != 1:
                raise VersionsRouteUnavailable("Issue tracking module changed")
            module_id = _positive_id(modules[0]["id"])
            if database.execute(
                "SELECT id FROM custom_fields WHERE type = 'VersionCustomField' LIMIT 1"
            ).fetchone() is not None:
                raise VersionsRouteUnavailable("Version custom fields changed")
            global_versions = database.execute(
                "SELECT id, sharing FROM versions ORDER BY id LIMIT ?",
                (MAX_GLOBAL_VERSIONS + 1,),
            ).fetchall()
            if len(global_versions) > MAX_GLOBAL_VERSIONS or any(
                row["sharing"] != "none" for row in global_versions
            ):
                raise VersionsRouteUnavailable("Version sharing changed")
            rows = database.execute(
                "SELECT id, project_id, substr(name, 1, ?) AS name, "
                "substr(description, 1, ?) AS description, status, effective_date, "
                "sharing, substr(wiki_page_title, 1, ?) AS wiki_page_title, "
                "substr(created_on, 1, 42) AS created_on, "
                "substr(updated_on, 1, 42) AS updated_on "
                "FROM versions WHERE project_id = ? ORDER BY id LIMIT ?",
                (MAX_TEXT_BYTES + 1, MAX_TEXT_BYTES + 1, MAX_TEXT_BYTES + 1,
                 expected_project_id, MAX_PROJECT_VERSIONS + 1),
            ).fetchall()
            if len(rows) > MAX_PROJECT_VERSIONS:
                raise VersionsRouteUnavailable("Project version count exceeds the limit")
            values: list[object] = [
                expected_project_id, project_identifier, project_name,
                project["status"], module_id, expected_admin_id, len(rows),
            ]
            versions = []
            previous_id = 0
            for row in rows:
                version_id = _positive_id(row["id"])
                if version_id <= previous_id or row["project_id"] != expected_project_id:
                    raise VersionsRouteUnavailable("Project version order changed")
                previous_id = version_id
                name = _text(row["name"], required=True)
                description = _text(row["description"])
                status = row["status"]
                if status not in {"open", "locked", "closed"} or row["sharing"] != "none":
                    raise VersionsRouteUnavailable("Project version status changed")
                due_date = _date(row["effective_date"])
                wiki_page_title = _text(row["wiki_page_title"])
                created_on = _time(row["created_on"])
                updated_on = _time(row["updated_on"])
                values.extend((
                    version_id, expected_project_id, name, description, status,
                    due_date, "none", wiki_page_title, created_on, updated_on,
                ))
                versions.append({
                    "id": version_id,
                    "project": {"id": expected_project_id, "name": project_name},
                    "name": name, "description": description, "status": status,
                    "due_date": due_date, "sharing": "none",
                    "wiki_page_title": wiki_page_title,
                    "created_on": created_on, "updated_on": updated_on,
                })
            if _digest(tuple(values)) != expected_digest:
                raise VersionsRouteUnavailable("Version approval changed")
            serialized = json.dumps(
                {"versions": versions, "total_count": len(versions)},
                ensure_ascii=False, allow_nan=False, separators=(",", ":"),
            )
            for character, escape in (
                ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
            ):
                serialized = serialized.replace(character, escape)
            body = serialized.encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise VersionsRouteUnavailable("Version JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise VersionsRouteUnavailable("Version database changed during read")
        return body
    except VersionsRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise VersionsRouteUnavailable("Version database is unavailable") from exc


def version_detail_json(
    database_path: Path,
    version_id: int,
    *,
    expected_project_id: int,
    expected_admin_id: int,
    expected_digest: str,
) -> bytes:
    """Render one issue-free version after Rails authorization and approval."""
    _positive_id(version_id)
    _positive_id(expected_project_id)
    _positive_id(expected_admin_id)
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise VersionsRouteUnavailable("Version approval digest is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise VersionsRouteUnavailable("Version detail owner requires UTC")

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
                raise VersionsRouteUnavailable("Version database journal mode is unsupported")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT value FROM settings WHERE name = 'rest_api_enabled' "
                "ORDER BY id DESC LIMIT 2"
            ).fetchall()
            if len(settings) != 1 or settings[0]["value"] != "1":
                raise VersionsRouteUnavailable("REST API setting changed")
            admin = database.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ?",
                (expected_admin_id,),
            ).fetchone()
            if admin is None or (
                type(admin["id"]) is not int or admin["id"] != expected_admin_id
                or admin["type"] != "User" or admin["status"] != 1 or admin["admin"] != 1
            ):
                raise VersionsRouteUnavailable("Administrator changed")
            project = database.execute(
                "SELECT id, substr(name, 1, ?) AS name, status, is_public "
                "FROM projects WHERE id = ?",
                (MAX_TEXT_BYTES + 1, expected_project_id),
            ).fetchone()
            if project is None or (
                type(project["id"]) is not int or project["id"] != expected_project_id
                or project["status"] != 1 or project["is_public"] != 1
            ):
                raise VersionsRouteUnavailable("Project changed")
            project_name = _text(project["name"], required=True)
            modules = database.execute(
                "SELECT id, name FROM enabled_modules WHERE project_id = ? "
                "AND name IN ('issue_tracking', 'time_tracking') ORDER BY name LIMIT 3",
                (expected_project_id,),
            ).fetchall()
            if len(modules) != 2 or {row["name"] for row in modules} != {
                "issue_tracking", "time_tracking",
            }:
                raise VersionsRouteUnavailable("Project module changed")
            module_ids = {row["name"]: _positive_id(row["id"]) for row in modules}
            if database.execute(
                "SELECT id FROM custom_fields WHERE type = 'VersionCustomField' LIMIT 1"
            ).fetchone() is not None:
                raise VersionsRouteUnavailable("Version custom fields changed")
            if database.execute(
                "SELECT id FROM custom_values WHERE customized_type = 'Version' "
                "AND customized_id = ? LIMIT 1", (version_id,),
            ).fetchone() is not None:
                raise VersionsRouteUnavailable("Version custom values changed")
            if database.execute(
                "SELECT id FROM issues WHERE fixed_version_id = ? LIMIT 1", (version_id,)
            ).fetchone() is not None:
                raise VersionsRouteUnavailable("Version fixed issues changed")
            version = database.execute(
                "SELECT id, project_id, substr(name, 1, ?) AS name, "
                "substr(description, 1, ?) AS description, status, effective_date, "
                "sharing, substr(wiki_page_title, 1, ?) AS wiki_page_title, "
                "substr(created_on, 1, 42) AS created_on, "
                "substr(updated_on, 1, 42) AS updated_on "
                "FROM versions WHERE id = ?",
                (MAX_TEXT_BYTES + 1, MAX_TEXT_BYTES + 1, MAX_TEXT_BYTES + 1, version_id),
            ).fetchone()
            if version is None or (
                type(version["id"]) is not int or version["id"] != version_id
                or version["project_id"] != expected_project_id
                or version["sharing"] != "none"
                or version["status"] not in {"open", "locked", "closed"}
            ):
                raise VersionsRouteUnavailable("Version changed")
            name = _text(version["name"], required=True)
            description = _text(version["description"])
            due_date = _date(version["effective_date"])
            wiki_page_title = _text(version["wiki_page_title"])
            created_on = _time(version["created_on"])
            updated_on = _time(version["updated_on"])
            values = (
                version_id, expected_project_id, project_name, project["status"], 1,
                module_ids["issue_tracking"], module_ids["time_tracking"],
                expected_admin_id, name, description, version["status"], due_date,
                "none", wiki_page_title, "0.0", "0.0", created_on, updated_on,
            )
            if _digest(values) != expected_digest:
                raise VersionsRouteUnavailable("Version approval changed")
            serialized = json.dumps(
                {"version": {
                    "id": version_id,
                    "project": {"id": expected_project_id, "name": project_name},
                    "name": name, "description": description, "status": version["status"],
                    "due_date": due_date, "sharing": "none",
                    "wiki_page_title": wiki_page_title,
                    "estimated_hours": 0.0, "spent_hours": 0.0,
                    "created_on": created_on, "updated_on": updated_on,
                }},
                ensure_ascii=False, allow_nan=False, separators=(",", ":"),
            )
            for character, escape in (
                ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
            ):
                serialized = serialized.replace(character, escape)
            body = serialized.encode("utf-8")
            if len(body) > MAX_DETAIL_BODY_BYTES:
                raise VersionsRouteUnavailable("Version detail JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise VersionsRouteUnavailable("Version database changed during read")
        return body
    except VersionsRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise VersionsRouteUnavailable("Version database is unavailable") from exc
