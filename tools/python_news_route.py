# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a bounded News detail JSON response after Rails authorization."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp

MAX_NEWS_JSON_BYTES = 64 * 1024
MAX_TITLE_BYTES = 4096
MAX_SUMMARY_BYTES = 4096
MAX_DESCRIPTION_BYTES = 48 * 1024
MAX_NAME_BYTES = 4096
SQLITE_READ_SECONDS = 0.25
MAX_ID = 2**63 - 1


class NewsRouteUnavailable(ValueError):
    """Rails must render this News response."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise NewsRouteUnavailable("News identifier is invalid")
    return value


def _text(value: object, limit: int, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value):
        raise NewsRouteUnavailable("News text is invalid")
    if len(value) > limit or len(value.encode("utf-8")) > limit:
        raise NewsRouteUnavailable("News text exceeds the limit")
    return value


def _setting(database: sqlite3.Connection, name: str) -> str | None:
    rows = database.execute(
        "SELECT value FROM settings WHERE name = ? ORDER BY id DESC LIMIT 2", (name,)
    ).fetchall()
    if len(rows) > 1:
        raise NewsRouteUnavailable("News setting is ambiguous")
    value = rows[0][0] if rows else None
    if rows and not isinstance(value, str):
        raise NewsRouteUnavailable("News setting is invalid")
    return value


def news_detail_json(
    database_path: Path,
    news_id: int,
    *,
    expected_project_id: int,
    expected_author_id: int,
) -> bytes:
    """Build one complete core response from a guarded read-only snapshot."""
    _id(news_id)
    _id(expected_project_id)
    _id(expected_author_id)
    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(
            sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)
        ) as database:
            database.execute("PRAGMA query_only = ON")
            database.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            database.row_factory = sqlite3.Row
            if database.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete",
                "persist",
                "truncate",
                "wal",
            }:
                raise NewsRouteUnavailable("News database journal mode is unsupported")
            database.execute("BEGIN")
            if _setting(database, "rest_api_enabled") != "1":
                raise NewsRouteUnavailable("REST API setting requires Rails")
            user_format = _setting(database, "user_format")
            if user_format not in (None, "firstname_lastname"):
                raise NewsRouteUnavailable("User name format requires Rails")
            news = database.execute(
                "SELECT id, project_id, author_id, "
                "substr(title, 1, ?) AS title, "
                "substr(summary, 1, ?) AS summary, "
                "substr(description, 1, ?) AS description, "
                "substr(created_on, 1, 42) AS created_on "
                "FROM news WHERE id = ?",
                (
                    MAX_TITLE_BYTES + 1,
                    MAX_SUMMARY_BYTES + 1,
                    MAX_DESCRIPTION_BYTES + 1,
                    news_id,
                ),
            ).fetchone()
            if news is None or _id(news["id"]) != news_id:
                raise NewsRouteUnavailable("News is unavailable")
            project_id, author_id = _id(news["project_id"]), _id(news["author_id"])
            if project_id != expected_project_id or author_id != expected_author_id:
                raise NewsRouteUnavailable("News authorization binding changed")
            project = database.execute(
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
            modules = database.execute(
                "SELECT id FROM enabled_modules WHERE project_id = ? AND name = 'news' LIMIT 2",
                (project_id,),
            ).fetchall()
            if len(modules) != 1:
                raise NewsRouteUnavailable("News module requires Rails")
            author = database.execute(
                "SELECT id, type, substr(firstname, 1, ?) AS firstname, "
                "substr(lastname, 1, ?) AS lastname FROM users WHERE id = ?",
                (MAX_NAME_BYTES + 1, MAX_NAME_BYTES + 1, author_id),
            ).fetchone()
            if (
                author is None
                or _id(author["id"]) != author_id
                or author["type"] != "User"
            ):
                raise NewsRouteUnavailable("News author requires Rails")
            first = _text(author["firstname"], MAX_NAME_BYTES, required=True)
            last = _text(author["lastname"], MAX_NAME_BYTES, required=True)
            title = _text(news["title"], MAX_TITLE_BYTES, required=True)
            summary = _text(news["summary"], MAX_SUMMARY_BYTES)
            description = _text(
                news["description"], MAX_DESCRIPTION_BYTES, required=True
            )
            if summary and not summary.strip():
                raise NewsRouteUnavailable("News summary requires Rails")
            try:
                created_on = _timestamp(news["created_on"])
            except ProjectRouteUnavailable as exc:
                raise NewsRouteUnavailable("News timestamp requires Rails") from exc
            result: dict[str, object] = {
                "id": news_id,
                "project": {
                    "id": project_id,
                    "name": _text(project["name"], MAX_NAME_BYTES, required=True),
                },
                "author": {"id": author_id, "name": f"{first} {last}"},
                "title": title,
            }
            if summary:
                result["summary"] = summary
            result["description"] = description
            result["created_on"] = created_on
        if _sqlite_file(database_path) != identity:
            raise NewsRouteUnavailable("News database changed during read")
        serialized = json.dumps(
            {"news": result}, ensure_ascii=False, allow_nan=False, separators=(",", ":")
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
        if len(body) > MAX_NEWS_JSON_BYTES:
            raise NewsRouteUnavailable("News JSON exceeds the limit")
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
