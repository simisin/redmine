# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded project News index after Rails authorization."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_news_route import (
    MAX_DESCRIPTION_BYTES,
    MAX_NAME_BYTES,
    MAX_SUMMARY_BYTES,
    MAX_TITLE_BYTES,
    NewsRouteUnavailable,
    _id,
    _setting,
    _text,
)
from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp

MAX_NEWS_INDEX_JSON_BYTES = 256 * 1024
MAX_NEWS_COUNT = 10_000
PAGE_SIZE = 25
SQLITE_READ_SECONDS = 0.25


def news_index_json(
    database_path: Path,
    project_id: int,
    *,
    expected_project_id: int,
    expected_anonymous_id: int,
    expected_group_id: int,
    expected_role_id: int,
    expected_role_digest: str,
) -> bytes:
    """Build a complete default News page from one guarded SQLite snapshot."""
    for value in (
        project_id,
        expected_project_id,
        expected_anonymous_id,
        expected_group_id,
        expected_role_id,
    ):
        _id(value)
    if project_id != expected_project_id:
        raise NewsRouteUnavailable("News project authorization binding changed")
    if (
        not isinstance(expected_role_digest, str)
        or len(expected_role_digest) != 64
        or any(
            character not in "0123456789abcdef" for character in expected_role_digest
        )
    ):
        raise NewsRouteUnavailable("News role digest is invalid")

    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete",
                "persist",
                "truncate",
                "wal",
            }:
                raise NewsRouteUnavailable("News database journal mode is unsupported")
            db.execute("BEGIN")
            if _setting(db, "rest_api_enabled") != "1":
                raise NewsRouteUnavailable("REST API setting requires Rails")
            if _setting(db, "login_required") not in (None, "0"):
                raise NewsRouteUnavailable("Login policy requires Rails")
            if _setting(db, "user_format") not in (None, "firstname_lastname"):
                raise NewsRouteUnavailable("User name format requires Rails")

            project = db.execute(
                "SELECT id, substr(name, 1, ?) AS name, status, is_public "
                "FROM projects WHERE id = ?",
                (MAX_NAME_BYTES + 1, project_id),
            ).fetchone()
            if (
                project is None
                or _id(project["id"]) != project_id
                or project["status"] != 1
                or project["is_public"] != 1
            ):
                raise NewsRouteUnavailable("News project requires Rails")
            project_name = _text(project["name"], MAX_NAME_BYTES, required=True)
            modules = db.execute(
                "SELECT id FROM enabled_modules WHERE project_id = ? AND name = 'news' LIMIT 2",
                (project_id,),
            ).fetchall()
            if len(modules) != 1:
                raise NewsRouteUnavailable("News module requires Rails")

            anonymous = db.execute(
                "SELECT id, type FROM users WHERE id = ?", (expected_anonymous_id,)
            ).fetchone()
            group_rows = db.execute(
                "SELECT id, type FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
            ).fetchall()
            role_rows = db.execute(
                "SELECT id, builtin, permissions FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            if (
                anonymous is None
                or _id(anonymous["id"]) != expected_anonymous_id
                or anonymous["type"] != "AnonymousUser"
                or len(group_rows) != 1
                or _id(group_rows[0]["id"]) != expected_group_id
                or group_rows[0]["type"] != "GroupAnonymous"
                or len(role_rows) != 1
                or _id(role_rows[0]["id"]) != expected_role_id
                or role_rows[0]["builtin"] != 2
                or not isinstance(role_rows[0]["permissions"], str)
                or hashlib.sha256(
                    role_rows[0]["permissions"].encode("utf-8")
                ).hexdigest()
                != expected_role_digest
            ):
                raise NewsRouteUnavailable("News authorization binding changed")
            if db.execute(
                "SELECT 1 FROM members WHERE project_id = ? AND user_id IN (?, ?) LIMIT 1",
                (project_id, expected_anonymous_id, expected_group_id),
            ).fetchone():
                raise NewsRouteUnavailable("News project role override requires Rails")

            count = db.execute(
                "SELECT COUNT(*) FROM news WHERE project_id = ?", (project_id,)
            ).fetchone()[0]
            if type(count) is not int or count < 0 or count > MAX_NEWS_COUNT:
                raise NewsRouteUnavailable("News count exceeds the limit")
            rows = db.execute(
                "SELECT n.id, n.project_id, n.author_id, "
                "substr(n.title, 1, ?) AS title, "
                "substr(n.summary, 1, ?) AS summary, "
                "substr(n.description, 1, ?) AS description, "
                "substr(n.created_on, 1, 42) AS created_on, "
                "u.type AS author_type, "
                "substr(u.firstname, 1, ?) AS firstname, "
                "substr(u.lastname, 1, ?) AS lastname "
                "FROM news n LEFT JOIN users u ON u.id = n.author_id "
                "WHERE n.project_id = ? ORDER BY n.created_on DESC LIMIT ?",
                (
                    MAX_TITLE_BYTES + 1,
                    MAX_SUMMARY_BYTES + 1,
                    MAX_DESCRIPTION_BYTES + 1,
                    MAX_NAME_BYTES + 1,
                    MAX_NAME_BYTES + 1,
                    project_id,
                    PAGE_SIZE + 1,
                ),
            ).fetchall()
            if len(rows) != min(count, PAGE_SIZE + 1):
                raise NewsRouteUnavailable("News page changed")
            timestamps = [row["created_on"] for row in rows]
            if len(timestamps) != len(set(timestamps)):
                raise NewsRouteUnavailable("News order is ambiguous")
            items: list[dict[str, object]] = []
            for row in rows[:PAGE_SIZE]:
                news_id = _id(row["id"])
                if _id(row["project_id"]) != project_id:
                    raise NewsRouteUnavailable("News project changed")
                author_id = _id(row["author_id"])
                if row["author_type"] != "User":
                    raise NewsRouteUnavailable("News author requires Rails")
                first = _text(row["firstname"], MAX_NAME_BYTES, required=True)
                last = _text(row["lastname"], MAX_NAME_BYTES, required=True)
                try:
                    created_on = _timestamp(row["created_on"])
                except ProjectRouteUnavailable as exc:
                    raise NewsRouteUnavailable("News timestamp requires Rails") from exc
                items.append(
                    {
                        "id": news_id,
                        "project": {"id": project_id, "name": project_name},
                        "author": {"id": author_id, "name": f"{first} {last}"},
                        "title": _text(row["title"], MAX_TITLE_BYTES, required=True),
                        "summary": _text(row["summary"], MAX_SUMMARY_BYTES),
                        "description": _text(
                            row["description"], MAX_DESCRIPTION_BYTES, required=True
                        ),
                        "created_on": created_on,
                    }
                )
        if _sqlite_file(database_path) != identity:
            raise NewsRouteUnavailable("News database changed during read")
        serialized = json.dumps(
            {"news": items, "total_count": count, "offset": 0, "limit": PAGE_SIZE},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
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
        if len(body) > MAX_NEWS_INDEX_JSON_BYTES:
            raise NewsRouteUnavailable("News index JSON exceeds the limit")
        return body
    except NewsRouteUnavailable:
        raise
    except (
        OSError,
        sqlite3.Error,
        ProjectRouteUnavailable,
        RuntimeError,
        UnicodeError,
        OverflowError,
        TypeError,
        ValueError,
    ) as exc:
        raise NewsRouteUnavailable("News database is unavailable") from exc
