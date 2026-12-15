# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded Rails-approved anonymous Issue category XML index."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_issue_category_detail_xml_route import (
    IssueCategoryDetailXmlUnavailable, _id, _name,
)
from python_news_detail_xml_route import (
    NewsDetailXmlUnavailable, _attribute, _element,
)
from python_project_news_index_xml_route import (
    ProjectNewsIndexXmlUnavailable, _secure_fingerprint,
)

MAX_CATEGORIES = 256
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.issue.categories.index.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class IssueCategoriesIndexXmlUnavailable(ValueError):
    """The request must use the ordinary Rails category index route."""


def _digest(values: list[object]) -> str:
    encoded = bytearray(APPROVAL_PREFIX)
    encoded.extend(len(values).to_bytes(2, "big"))
    for value in values:
        if value is None:
            kind, raw = b"N", b""
        elif type(value) is int and -(2**63 - 1) <= value <= 2**63 - 1:
            kind, raw = b"I", str(value).encode("ascii")
        elif type(value) is str:
            kind, raw = b"S", value.encode("utf-8")
        else:
            raise IssueCategoriesIndexXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def issue_categories_index_xml(
    database_path: Path, *, project_id: int, anonymous_id: int,
    expected_digest: str,
) -> bytes:
    """Verify one typed Rails certificate in a query-only WAL snapshot."""
    try:
        _id(project_id)
        _id(anonymous_id)
        if type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None:
            raise IssueCategoriesIndexXmlUnavailable("Approval digest is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise IssueCategoriesIndexXmlUnavailable("UTC is required")

        deadline = time.monotonic() + READ_SECONDS
        before = _secure_fingerprint(database_path, deadline)
        if not all(Path(f"{database_path}{suffix}").is_file() for suffix in ("-wal", "-shm")):
            raise IssueCategoriesIndexXmlUnavailable("SQLite sidecar is missing")
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True,
            timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise IssueCategoriesIndexXmlUnavailable("SQLite WAL is required")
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
                raise IssueCategoriesIndexXmlUnavailable("API settings changed")
            users = db.execute(
                "SELECT id, type, status FROM users WHERE type = 'AnonymousUser' LIMIT 2"
            ).fetchall()
            if len(users) != 1 or tuple(users[0]) != (anonymous_id, "AnonymousUser", 0):
                raise IssueCategoriesIndexXmlUnavailable("Anonymous principal changed")
            roles = db.execute(
                "SELECT id, builtin, permissions FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            if len(roles) != 1:
                raise IssueCategoriesIndexXmlUnavailable("Anonymous role changed")
            role = roles[0]
            role_id = _id(role["id"])
            permissions = role["permissions"]
            if (type(role["builtin"]) is not int or role["builtin"] != 2
                    or type(permissions) is not str
                    or not 1 <= len(permissions.encode("utf-8")) <= 8192):
                raise IssueCategoriesIndexXmlUnavailable("Role permissions changed")
            projects = db.execute(
                "SELECT id, status, is_public, parent_id, name FROM projects "
                "WHERE id = ? LIMIT 2", (project_id,),
            ).fetchall()
            if len(projects) != 1 or tuple(projects[0])[:4] != (project_id, 1, 1, None):
                raise IssueCategoriesIndexXmlUnavailable("Project changed")
            project = projects[0]
            project_name = _name(project["name"])
            modules = db.execute(
                "SELECT id, name FROM enabled_modules WHERE project_id = ? "
                "AND name = 'issue_tracking' LIMIT 2", (project_id,),
            ).fetchall()
            if len(modules) != 1 or modules[0]["name"] != "issue_tracking":
                raise IssueCategoriesIndexXmlUnavailable("Issue module changed")
            module_id = _id(modules[0]["id"])
            rows = db.execute(
                "SELECT id, project_id, name, assigned_to_id FROM issue_categories "
                "WHERE project_id = ? ORDER BY name LIMIT ?",
                (project_id, MAX_CATEGORIES + 1),
            ).fetchall()
            if len(rows) > MAX_CATEGORIES:
                raise IssueCategoriesIndexXmlUnavailable("Category count exceeds limit")
            categories = []
            names = set()
            for row in rows:
                category_id = _id(row["id"])
                if row["project_id"] != project_id or row["assigned_to_id"] is not None:
                    raise IssueCategoriesIndexXmlUnavailable("Category uses Rails")
                name = _name(row["name"])
                if name in names:
                    raise IssueCategoriesIndexXmlUnavailable("Category order is ambiguous")
                names.add(name)
                categories.append((category_id, row["project_id"], name, row["assigned_to_id"]))
            values: list[object] = [
                "redmine.issue.categories.index.xml.approval.v1",
                project_id, project_name, project["status"], project["is_public"],
                project["parent_id"], module_id, modules[0]["name"],
                anonymous_id, users[0]["type"], users[0]["status"],
                role_id, role["builtin"], permissions,
                rest[0]["value"], login[0]["value"], len(categories),
            ]
            for category in categories:
                values.extend(category)
            if _digest(values) != expected_digest:
                raise IssueCategoriesIndexXmlUnavailable("Approval state changed")
            parts = [
                '<?xml version="1.0" encoding="UTF-8"?>',
                f'<issue_categories total_count="{len(categories)}" type="array">',
            ]
            for category_id, _category_project_id, name, _assigned_to_id in categories:
                parts.extend((
                    "<issue_category>", _element("id", str(category_id)),
                    f'<project id="{project_id}" name="{_attribute(project_name)}"/>',
                    _element("name", name), "</issue_category>",
                ))
            parts.append("</issue_categories>")
            body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES or time.monotonic() > deadline:
                raise IssueCategoriesIndexXmlUnavailable("Category XML exceeds limit")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise IssueCategoriesIndexXmlUnavailable("Database changed during read")
        if _secure_fingerprint(database_path, deadline) != before:
            raise IssueCategoriesIndexXmlUnavailable("Database identity changed")
        return body
    except IssueCategoriesIndexXmlUnavailable:
        raise
    except (IssueCategoryDetailXmlUnavailable, NewsDetailXmlUnavailable,
            ProjectNewsIndexXmlUnavailable, OSError, sqlite3.Error,
            UnicodeError, OverflowError, RuntimeError, TypeError, ValueError) as exc:
        raise IssueCategoriesIndexXmlUnavailable("Category XML is unavailable") from exc
