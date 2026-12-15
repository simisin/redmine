# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded Rails-approved anonymous Issue category detail XML."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_news_detail_xml_route import (
    NewsDetailXmlUnavailable, _attribute, _element, _text,
)
from python_project_news_index_xml_route import (
    ProjectNewsIndexXmlUnavailable, _secure_fingerprint,
)

MAX_ID = 2**63 - 1
MAX_BODY_BYTES = 16 * 1024
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.issue.category.detail.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class IssueCategoryDetailXmlUnavailable(ValueError):
    """The request must use the ordinary Rails Issue category route."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise IssueCategoryDetailXmlUnavailable("Identifier is invalid")
    return value


def _name(value: object) -> str:
    try:
        text = _text(value, 4096, required=True)
        if text is None or len(text) > 4096:
            raise IssueCategoryDetailXmlUnavailable("Name is invalid")
        return text
    except NewsDetailXmlUnavailable as exc:
        raise IssueCategoryDetailXmlUnavailable("Name is invalid") from exc


def _digest(values: list[object]) -> str:
    encoded = bytearray(APPROVAL_PREFIX)
    encoded.extend(len(values).to_bytes(2, "big"))
    for value in values:
        if value is None:
            kind, raw = b"N", b""
        elif type(value) is int and -MAX_ID <= value <= MAX_ID:
            kind, raw = b"I", str(value).encode("ascii")
        elif type(value) is str:
            kind, raw = b"S", value.encode("utf-8")
        else:
            raise IssueCategoryDetailXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def principal_ready(database_path: Path) -> bool:
    """Avoid first-use anonymous user or role creation in a marked Rails request."""
    try:
        deadline = time.monotonic() + READ_SECONDS
        _secure_fingerprint(database_path, deadline)
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True,
            timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            users = db.execute(
                "SELECT id FROM users WHERE type = 'AnonymousUser' LIMIT 2"
            ).fetchall()
            roles = db.execute("SELECT id FROM roles WHERE builtin = 2 LIMIT 2").fetchall()
            return (len(users) == len(roles) == 1
                    and _id(users[0][0]) > 0 and _id(roles[0][0]) > 0
                    and time.monotonic() <= deadline)
    except (IssueCategoryDetailXmlUnavailable, ProjectNewsIndexXmlUnavailable,
            OSError, sqlite3.Error, RuntimeError, TypeError, ValueError):
        return False


def issue_category_detail_xml(
    database_path: Path, *, category_id: int, project_id: int,
    anonymous_id: int, expected_digest: str,
) -> bytes:
    """Verify one typed Rails certificate in a query-only WAL snapshot."""
    try:
        for value in (category_id, project_id, anonymous_id):
            _id(value)
        if type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None:
            raise IssueCategoryDetailXmlUnavailable("Approval digest is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise IssueCategoryDetailXmlUnavailable("UTC is required")

        deadline = time.monotonic() + READ_SECONDS
        before = _secure_fingerprint(database_path, deadline)
        if not all(Path(f"{database_path}{suffix}").is_file() for suffix in ("-wal", "-shm")):
            raise IssueCategoryDetailXmlUnavailable("SQLite sidecar is missing")
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True,
            timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise IssueCategoryDetailXmlUnavailable("SQLite WAL is required")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            rest = db.execute(
                "SELECT value FROM settings WHERE name = 'rest_api_enabled' LIMIT 2"
            ).fetchall()
            login = db.execute(
                "SELECT value FROM settings WHERE name = 'login_required' LIMIT 2"
            ).fetchall()
            if (len(rest) != 1 or rest[0]["value"] != "1"
                    or len(login) != 1 or login[0]["value"] != "0"):
                raise IssueCategoryDetailXmlUnavailable("API settings changed")
            users = db.execute(
                "SELECT id, type, status FROM users WHERE type = 'AnonymousUser' LIMIT 2"
            ).fetchall()
            if len(users) != 1 or tuple(users[0]) != (anonymous_id, "AnonymousUser", 0):
                raise IssueCategoryDetailXmlUnavailable("Anonymous principal changed")
            roles = db.execute(
                "SELECT id, builtin, permissions FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            if len(roles) != 1:
                raise IssueCategoryDetailXmlUnavailable("Anonymous role changed")
            role = roles[0]
            role_id = _id(role["id"])
            permissions = role["permissions"]
            if (type(role["builtin"]) is not int or role["builtin"] != 2
                    or type(permissions) is not str
                    or not 1 <= len(permissions.encode("utf-8")) <= 8192):
                raise IssueCategoryDetailXmlUnavailable("Role permissions changed")
            projects = db.execute(
                "SELECT id, status, is_public, parent_id, name FROM projects "
                "WHERE id = ? LIMIT 2", (project_id,),
            ).fetchall()
            if len(projects) != 1 or tuple(projects[0])[:4] != (project_id, 1, 1, None):
                raise IssueCategoryDetailXmlUnavailable("Project changed")
            project = projects[0]
            project_name = _name(project["name"])
            modules = db.execute(
                "SELECT id, name FROM enabled_modules WHERE project_id = ? "
                "AND name = 'issue_tracking' LIMIT 2", (project_id,),
            ).fetchall()
            if len(modules) != 1 or modules[0]["name"] != "issue_tracking":
                raise IssueCategoryDetailXmlUnavailable("Issue module changed")
            module_id = _id(modules[0]["id"])
            categories = db.execute(
                "SELECT id, project_id, name, assigned_to_id FROM issue_categories "
                "WHERE id = ? LIMIT 2", (category_id,),
            ).fetchall()
            if len(categories) != 1 or tuple(categories[0])[:2] != (category_id, project_id):
                raise IssueCategoryDetailXmlUnavailable("Category changed")
            category = categories[0]
            if category["assigned_to_id"] is not None:
                raise IssueCategoryDetailXmlUnavailable("Assigned category uses Rails")
            category_name = _name(category["name"])
            values: list[object] = [
                "redmine.issue.category.detail.xml.approval.v1", category_id,
                project_id, anonymous_id, users[0]["type"], users[0]["status"],
                role_id, role["builtin"], permissions, rest[0]["value"],
                login[0]["value"], project["status"], project["is_public"],
                project["parent_id"], project_name, module_id, modules[0]["name"],
                category["project_id"], category_name, category["assigned_to_id"],
            ]
            if _digest(values) != expected_digest:
                raise IssueCategoryDetailXmlUnavailable("Approval state changed")
            body = "".join((
                '<?xml version="1.0" encoding="UTF-8"?>', "<issue_category>",
                _element("id", str(category_id)),
                f'<project id="{project_id}" name="{_attribute(project_name)}"/>',
                _element("name", category_name), "</issue_category>",
            )).encode("utf-8")
            if len(body) > MAX_BODY_BYTES or time.monotonic() > deadline:
                raise IssueCategoryDetailXmlUnavailable("Category XML exceeds limit")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise IssueCategoryDetailXmlUnavailable("Database changed during read")
        if _secure_fingerprint(database_path, deadline) != before:
            raise IssueCategoryDetailXmlUnavailable("Database identity changed")
        return body
    except IssueCategoryDetailXmlUnavailable:
        raise
    except (NewsDetailXmlUnavailable, ProjectNewsIndexXmlUnavailable,
            OSError, sqlite3.Error, UnicodeError, OverflowError,
            RuntimeError, TypeError, ValueError) as exc:
        raise IssueCategoryDetailXmlUnavailable("Category XML is unavailable") from exc
