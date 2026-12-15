# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded Rails-approved anonymous global News XML index."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_news_detail_xml_route import (
    NewsDetailXmlUnavailable, _attribute, _element, _id,
)
from python_project_news_index_xml_route import (
    ProjectNewsIndexXmlUnavailable, _bounded_text, _secure_fingerprint,
)
from python_project_route import ProjectRouteUnavailable, _timestamp

MAX_ROWS = 25
MAX_BODY_BYTES = 256 * 1024
MAX_TEXT_BYTES = 4096
MAX_DESCRIPTION_BYTES = 49_152
MAX_ROLE_BYTES = 16_384
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.news.global.index.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class NewsGlobalIndexXmlUnavailable(ValueError):
    """The request must use the ordinary Rails global News index."""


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
            raise NewsGlobalIndexXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def _readiness(database_path: Path) -> bool:
    try:
        deadline = time.monotonic() + READ_SECONDS
        before = _secure_fingerprint(database_path, deadline)
        if not all(Path(f"{database_path}{suffix}").is_file()
                   for suffix in ("-wal", "-shm")):
            return False
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True,
            timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                return False
            db.execute("BEGIN")
            anonymous = db.execute(
                "SELECT id FROM users WHERE type = 'AnonymousUser' LIMIT 2"
            ).fetchall()
            groups = db.execute(
                "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
            ).fetchall()
            roles = db.execute(
                "SELECT id FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            db.rollback()
            ready = len(anonymous) == len(groups) == len(roles) == 1
        return ready and _secure_fingerprint(database_path, deadline) == before
    except (OSError, sqlite3.Error, ProjectNewsIndexXmlUnavailable,
            NewsDetailXmlUnavailable, RuntimeError, ValueError):
        return False


def news_global_index_xml(
    database_path: Path, *, expected_count: int, expected_project_id: int,
    expected_digest: str, expected_host: str,
) -> bytes:
    """Verify the complete global News table in one query-only WAL snapshot."""
    try:
        if type(expected_count) is not int or not 0 <= expected_count <= MAX_ROWS:
            raise NewsGlobalIndexXmlUnavailable("Approved News count is invalid")
        if type(expected_project_id) is not int or not 0 <= expected_project_id <= 2**63 - 1:
            raise NewsGlobalIndexXmlUnavailable("Approved project ID is invalid")
        if type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None:
            raise NewsGlobalIndexXmlUnavailable("Approval digest is invalid")
        if type(expected_host) is not str or re.fullmatch(
            r"[a-z0-9.-]+(?::[0-9]{1,5})?", expected_host, re.I,
        ) is None:
            raise NewsGlobalIndexXmlUnavailable("Public host is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise NewsGlobalIndexXmlUnavailable("UTC is required")

        deadline = time.monotonic() + READ_SECONDS
        before = _secure_fingerprint(database_path, deadline)
        if not all(Path(f"{database_path}{suffix}").is_file()
                   for suffix in ("-wal", "-shm")):
            raise NewsGlobalIndexXmlUnavailable("SQLite sidecar is missing")
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True,
            timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise NewsGlobalIndexXmlUnavailable("SQLite WAL is required")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            count = db.execute("SELECT COUNT(*) FROM news").fetchone()[0]
            if type(count) is not int or count != expected_count or count > MAX_ROWS:
                raise NewsGlobalIndexXmlUnavailable("News count changed")

            if db.execute(
                "SELECT 1 FROM settings WHERE name IN "
                "('rest_api_enabled','login_required','user_format') "
                "AND (typeof(value) NOT IN ('text','null') OR "
                "length(CAST(value AS BLOB)) > 64) LIMIT 1"
            ).fetchone() or db.execute(
                "SELECT 1 FROM users WHERE type = 'AnonymousUser' AND "
                "(typeof(lastname) != 'text' OR "
                "length(CAST(lastname AS BLOB)) > ?) LIMIT 1",
                (MAX_TEXT_BYTES,),
            ).fetchone() or db.execute(
                "SELECT 1 FROM roles WHERE builtin = 2 AND "
                "(typeof(permissions) != 'text' OR "
                "length(CAST(permissions AS BLOB)) > ? OR "
                "(settings IS NOT NULL AND (typeof(settings) != 'text' OR "
                "length(CAST(settings AS BLOB)) > ?))) LIMIT 1",
                (MAX_ROLE_BYTES, MAX_ROLE_BYTES),
            ).fetchone() or db.execute(
                "SELECT 1 FROM projects WHERE id IN "
                "(SELECT project_id FROM news) AND "
                "(typeof(name) != 'text' OR length(CAST(name AS BLOB)) > ?) LIMIT 1",
                (MAX_TEXT_BYTES,),
            ).fetchone() or db.execute(
                "SELECT 1 FROM news WHERE "
                "typeof(title) != 'text' OR length(CAST(title AS BLOB)) > ? OR "
                "(summary IS NOT NULL AND (typeof(summary) != 'text' OR "
                "length(CAST(summary AS BLOB)) > ?)) OR "
                "typeof(description) != 'text' OR "
                "length(CAST(description AS BLOB)) > ? OR "
                "typeof(created_on) != 'text' OR "
                "length(CAST(created_on AS BLOB)) > 32 LIMIT 1",
                (MAX_TEXT_BYTES, MAX_TEXT_BYTES, MAX_DESCRIPTION_BYTES),
            ).fetchone() or db.execute(
                "SELECT 1 FROM users WHERE id IN (SELECT author_id FROM news) "
                "AND (typeof(firstname) != 'text' OR "
                "length(CAST(firstname AS BLOB)) > ? OR "
                "typeof(lastname) != 'text' OR "
                "length(CAST(lastname AS BLOB)) > ?) LIMIT 1",
                (MAX_TEXT_BYTES, MAX_TEXT_BYTES),
            ).fetchone():
                raise NewsGlobalIndexXmlUnavailable("XML source is too large")

            settings = {}
            for name in ("rest_api_enabled", "login_required", "user_format"):
                rows = db.execute(
                    "SELECT value FROM settings WHERE name = ? LIMIT 2", (name,),
                ).fetchall()
                if len(rows) > 1:
                    raise NewsGlobalIndexXmlUnavailable("Setting is ambiguous")
                settings[name] = rows[0]["value"] if rows else None
            if (settings["rest_api_enabled"] != "1"
                    or settings["login_required"] not in (None, "0")
                    or settings["user_format"] not in (None, "firstname_lastname")):
                raise NewsGlobalIndexXmlUnavailable("API settings changed")

            anonymous_rows = db.execute(
                "SELECT id, type, status, lastname FROM users "
                "WHERE type = 'AnonymousUser' LIMIT 2"
            ).fetchall()
            group_rows = db.execute(
                "SELECT id, type, status FROM users "
                "WHERE type = 'GroupAnonymous' LIMIT 2"
            ).fetchall()
            roles = db.execute(
                "SELECT id, builtin, permissions, settings FROM roles "
                "WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            if len(anonymous_rows) != 1 or len(group_rows) != 1 or len(roles) != 1:
                raise NewsGlobalIndexXmlUnavailable("Anonymous principal changed")
            anonymous = anonymous_rows[0]
            group = group_rows[0]
            role = roles[0]
            anonymous_id = _id(anonymous["id"])
            group_id = _id(group["id"])
            role_id = _id(role["id"])
            raw_permissions = role["permissions"]
            raw_role_settings = role["settings"]
            if (tuple(anonymous)[1:] != ("AnonymousUser", 0, "Anonymous")
                    or group["type"] != "GroupAnonymous"
                    or role["builtin"] != 2
                    or type(raw_permissions) is not str
                    or len(raw_permissions.encode("utf-8")) > MAX_ROLE_BYTES
                    or (raw_role_settings is not None and
                        (type(raw_role_settings) is not str or
                         len(raw_role_settings.encode("utf-8")) > MAX_ROLE_BYTES))):
                raise NewsGlobalIndexXmlUnavailable("Anonymous role changed")
            if db.execute(
                "SELECT 1 FROM members WHERE user_id IN (?, ?) LIMIT 1",
                (anonymous_id, group_id),
            ).fetchone():
                raise NewsGlobalIndexXmlUnavailable("Anonymous membership changed")

            if db.execute(
                "SELECT 1 FROM attachments WHERE container_type = 'News' LIMIT 1"
            ).fetchone() or db.execute(
                "SELECT 1 FROM comments WHERE commented_type = 'News' LIMIT 1"
            ).fetchone():
                raise NewsGlobalIndexXmlUnavailable("News includes extensions")

            project_id = 0
            project_name = None
            project_status = None
            project_public = None
            project_parent_id = None
            module_id = None
            if count:
                projects = db.execute(
                    "SELECT DISTINCT project_id FROM news LIMIT 2"
                ).fetchall()
                if len(projects) != 1:
                    raise NewsGlobalIndexXmlUnavailable("News spans projects")
                project_id = _id(projects[0]["project_id"])
                project = db.execute(
                    "SELECT id, name, status, is_public, parent_id FROM projects "
                    "WHERE id = ? LIMIT 2", (project_id,),
                ).fetchall()
                if len(project) != 1 or tuple(project[0])[2:] != (1, 1, None):
                    raise NewsGlobalIndexXmlUnavailable("Project policy changed")
                project_name = _bounded_text(project[0]["name"], MAX_TEXT_BYTES,
                                             required=True)
                project_status = project[0]["status"]
                project_public = project[0]["is_public"]
                project_parent_id = project[0]["parent_id"]
                modules = db.execute(
                    "SELECT id FROM enabled_modules WHERE project_id = ? "
                    "AND name = 'news' LIMIT 2", (project_id,),
                ).fetchall()
                if len(modules) != 1:
                    raise NewsGlobalIndexXmlUnavailable("News module changed")
                module_id = _id(modules[0]["id"])
            if project_id != expected_project_id or (count == 0) != (project_id == 0):
                raise NewsGlobalIndexXmlUnavailable("Approved project changed")

            rows = db.execute(
                "SELECT n.id, n.project_id, n.author_id, n.title, n.summary, "
                "n.description, n.created_on, n.comments_count, u.type AS author_type, "
                "u.status AS author_status, u.firstname, u.lastname "
                "FROM news n LEFT JOIN users u ON u.id = n.author_id "
                "ORDER BY n.created_on DESC LIMIT 26"
            ).fetchall()
            if len(rows) != count:
                raise NewsGlobalIndexXmlUnavailable("News selection changed")
            values: list[object] = [
                "redmine.news.global.index.xml.approval.v1",
                expected_host,
                anonymous_id, anonymous["type"], anonymous["status"],
                anonymous["lastname"], group_id, group["type"], group["status"],
                role_id, role["builtin"], raw_permissions, raw_role_settings,
                settings["rest_api_enabled"], settings["login_required"],
                settings["user_format"], project_id, project_name,
                project_status, project_public, project_parent_id, module_id,
                "news" if count else None, count, 0, 25,
            ]
            parts = [
                '<?xml version="1.0" encoding="UTF-8"?>',
                f'<news total_count="{count}" offset="0" limit="25" type="array">',
            ]
            timestamps = set()
            for row in rows:
                news_id = _id(row["id"])
                author_id = _id(row["author_id"])
                if (row["project_id"] != project_id or row["author_type"] != "User"
                        or type(row["comments_count"]) is not int
                        or row["comments_count"] != 0):
                    raise NewsGlobalIndexXmlUnavailable("News association changed")
                if row["author_status"] != 1:
                    raise NewsGlobalIndexXmlUnavailable("News author changed")
                title = _bounded_text(row["title"], MAX_TEXT_BYTES, required=True)
                summary = _bounded_text(row["summary"], MAX_TEXT_BYTES)
                description = _bounded_text(row["description"],
                                            MAX_DESCRIPTION_BYTES, required=True)
                first = _bounded_text(row["firstname"], MAX_TEXT_BYTES, required=True)
                last = _bounded_text(row["lastname"], MAX_TEXT_BYTES, required=True)
                author_name = _bounded_text(f"{first} {last}", 8193, required=True)
                created_on = _timestamp(row["created_on"])
                if created_on in timestamps:
                    raise NewsGlobalIndexXmlUnavailable("News order is ambiguous")
                timestamps.add(created_on)
                values.extend([
                    news_id, project_id, author_id, row["author_type"],
                    row["author_status"], first, last, author_name,
                    title, summary, description, created_on,
                ])
                parts.extend((
                    "<news>", _element("id", str(news_id)),
                    f'<project id="{project_id}" name="{_attribute(project_name)}"/>',
                    f'<author id="{author_id}" name="{_attribute(author_name)}"/>',
                    _element("title", title), _element("summary", summary),
                    _element("description", description),
                    _element("created_on", created_on), "</news>",
                ))
            parts.append("</news>")
            if _digest(values) != expected_digest:
                raise NewsGlobalIndexXmlUnavailable("Approval state changed")
            body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES or time.monotonic() > deadline:
                raise NewsGlobalIndexXmlUnavailable("News XML exceeds limit")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise NewsGlobalIndexXmlUnavailable("Database changed during read")
        if _secure_fingerprint(database_path, deadline) != before:
            raise NewsGlobalIndexXmlUnavailable("Database identity changed")
        return body
    except NewsGlobalIndexXmlUnavailable:
        raise
    except (NewsDetailXmlUnavailable, ProjectNewsIndexXmlUnavailable,
            ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
            OverflowError, RuntimeError, TypeError, ValueError) as exc:
        raise NewsGlobalIndexXmlUnavailable("News XML is unavailable") from exc
