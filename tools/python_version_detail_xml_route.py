# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded Rails-approved Version detail XML response."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import date
from pathlib import Path

from python_news_detail_xml_route import (
    NewsDetailXmlUnavailable, _attribute, _element, _text,
)
from python_project_news_index_xml_route import (
    ProjectNewsIndexXmlUnavailable, _secure_fingerprint,
)
from python_project_route import ProjectRouteUnavailable, _timestamp

MAX_ID = 2**63 - 1
MAX_BODY_BYTES = 16 * 1024
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.version.detail.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class VersionDetailXmlUnavailable(ValueError):
    """The request must use the ordinary Rails Version route."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise VersionDetailXmlUnavailable("Version identifier is invalid")
    return value


def _bounded_text(value: object, *, required: bool = False) -> str | None:
    try:
        return _text(value, 4096, required=required)
    except NewsDetailXmlUnavailable as exc:
        raise VersionDetailXmlUnavailable("Version text is invalid") from exc


def _time(value: object) -> str:
    try:
        rendered = _timestamp(value)
    except ProjectRouteUnavailable as exc:
        raise VersionDetailXmlUnavailable("Version time is invalid") from exc
    if rendered is None:
        raise VersionDetailXmlUnavailable("Version time is missing")
    return rendered


def _date(value: object) -> str | None:
    if value is None:
        return None
    if type(value) is not str or len(value) != 10:
        raise VersionDetailXmlUnavailable("Version due date is invalid")
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise VersionDetailXmlUnavailable("Version due date is invalid")
    except ValueError as exc:
        raise VersionDetailXmlUnavailable("Version due date is invalid") from exc
    return value


def _digest(values: list[object]) -> str:
    encoded = bytearray(APPROVAL_PREFIX)
    encoded.extend(len(values).to_bytes(2, "big"))
    for value in values:
        if value is None:
            kind, raw = b"N", b""
        elif type(value) is int and value >= 0:
            kind, raw = b"I", str(value).encode("ascii")
        elif type(value) is str:
            kind, raw = b"S", value.encode("utf-8")
        else:
            raise VersionDetailXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def version_detail_xml(
    database_path: Path, *, version_id: int, project_id: int,
    admin_id: int, expected_digest: str,
) -> bytes:
    """Verify a Rails certificate in one query-only snapshot and emit XML."""
    try:
        for value in (version_id, project_id, admin_id):
            _id(value)
        if type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None:
            raise VersionDetailXmlUnavailable("Approval digest is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise VersionDetailXmlUnavailable("UTC is required")

        deadline = time.monotonic() + READ_SECONDS
        before = _secure_fingerprint(database_path, deadline)
        if not all(Path(f"{database_path}{suffix}").is_file() for suffix in ("-wal", "-shm")):
            raise VersionDetailXmlUnavailable("SQLite sidecar is missing")
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True,
            timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise VersionDetailXmlUnavailable("SQLite WAL is required")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            rest = db.execute(
                "SELECT value FROM settings WHERE name = 'rest_api_enabled' LIMIT 2"
            ).fetchall()
            if len(rest) != 1 or rest[0]["value"] != "1":
                raise VersionDetailXmlUnavailable("REST API setting changed")
            admin = db.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ? LIMIT 2",
                (admin_id,),
            ).fetchall()
            if len(admin) != 1 or tuple(admin[0]) != (admin_id, "User", 1, 1):
                raise VersionDetailXmlUnavailable("Administrator changed")
            projects = db.execute(
                "SELECT id, substr(name, 1, 4097) AS name, status, is_public, parent_id "
                "FROM projects WHERE id = ? LIMIT 2", (project_id,),
            ).fetchall()
            if len(projects) != 1 or (
                projects[0]["id"], projects[0]["status"],
                projects[0]["is_public"], projects[0]["parent_id"],
            ) != (project_id, 1, 1, None):
                raise VersionDetailXmlUnavailable("Project policy changed")
            project_name = _bounded_text(projects[0]["name"], required=True)
            modules = db.execute(
                "SELECT id, name FROM enabled_modules WHERE project_id = ? "
                "AND name IN ('issue_tracking', 'time_tracking') LIMIT 3",
                (project_id,),
            ).fetchall()
            module_ids = {row["name"]: _id(row["id"]) for row in modules}
            if len(modules) != 2 or set(module_ids) != {"issue_tracking", "time_tracking"}:
                raise VersionDetailXmlUnavailable("Version modules changed")
            if db.execute(
                "SELECT 1 FROM custom_fields WHERE type = 'VersionCustomField' LIMIT 1"
            ).fetchone() is not None:
                raise VersionDetailXmlUnavailable("Version custom fields require Rails")
            if db.execute(
                "SELECT 1 FROM custom_values WHERE customized_type = 'Version' "
                "AND customized_id = ? LIMIT 1", (version_id,),
            ).fetchone() is not None:
                raise VersionDetailXmlUnavailable("Version custom values require Rails")
            if db.execute(
                "SELECT 1 FROM issues WHERE fixed_version_id = ? LIMIT 1", (version_id,),
            ).fetchone() is not None:
                raise VersionDetailXmlUnavailable("Version work requires Rails")
            versions = db.execute(
                "SELECT id, project_id, substr(name, 1, 4097) AS name, "
                "substr(description, 1, 4097) AS description, status, effective_date, "
                "sharing, substr(wiki_page_title, 1, 4097) AS wiki_page_title, "
                "substr(created_on, 1, 42) AS created_on, "
                "substr(updated_on, 1, 42) AS updated_on "
                "FROM versions WHERE id = ? LIMIT 2", (version_id,),
            ).fetchall()
            if len(versions) != 1 or (
                versions[0]["id"], versions[0]["project_id"], versions[0]["sharing"],
            ) != (version_id, project_id, "none"):
                raise VersionDetailXmlUnavailable("Version binding changed")
            version = versions[0]
            name = _bounded_text(version["name"], required=True)
            description = _bounded_text(version["description"])
            status = version["status"]
            if status not in {"open", "locked", "closed"}:
                raise VersionDetailXmlUnavailable("Version status changed")
            due_date = _date(version["effective_date"])
            wiki_page_title = _bounded_text(version["wiki_page_title"])
            created = _time(version["created_on"])
            updated = _time(version["updated_on"])
            values: list[object] = [
                "redmine.version.detail.xml.approval.v1", version_id,
                project_id, project_name, module_ids["issue_tracking"],
                module_ids["time_tracking"], admin_id, rest[0]["value"],
                name, description, status, due_date, "none", wiki_page_title,
                "0.0", "0.0", created, updated,
            ]
            if _digest(values) != expected_digest:
                raise VersionDetailXmlUnavailable("Version approval changed")
            body = "".join((
                '<?xml version="1.0" encoding="UTF-8"?>', "<version>",
                _element("id", str(version_id)),
                f'<project id="{project_id}" name="{_attribute(project_name)}"/>',
                _element("name", name), _element("description", description),
                _element("status", status), _element("due_date", due_date),
                _element("sharing", "none"), _element("wiki_page_title", wiki_page_title),
                _element("estimated_hours", "0.0"), _element("spent_hours", "0.0"),
                _element("created_on", created), _element("updated_on", updated),
                "</version>",
            )).encode("utf-8")
            if len(body) > MAX_BODY_BYTES or time.monotonic() > deadline:
                raise VersionDetailXmlUnavailable("Version XML exceeds limit")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise VersionDetailXmlUnavailable("Database changed during read")
        if _secure_fingerprint(database_path, deadline) != before:
            raise VersionDetailXmlUnavailable("Database identity changed")
        return body
    except VersionDetailXmlUnavailable:
        raise
    except (
        NewsDetailXmlUnavailable, ProjectNewsIndexXmlUnavailable,
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise VersionDetailXmlUnavailable("Version XML is unavailable") from exc
