# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare a bounded global News page with a Rails-authorized JSON oracle."""

from __future__ import annotations

import hashlib
import json
import os
import re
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
    _text,
)
from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp

MAX_NEWS = 25
MAX_ORACLE_BYTES = 256 * 1024
READ_SECONDS = 0.5
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class NewsGlobalIndexShadowUnavailable(ValueError):
    """The narrow Python projection cannot reproduce this Rails page."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise NewsGlobalIndexShadowUnavailable("Oracle JSON contains duplicate keys")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise NewsGlobalIndexShadowUnavailable("Oracle JSON contains an invalid number")


def _bounded_integer(value: str) -> int:
    if len(value) > 19:
        raise NewsGlobalIndexShadowUnavailable("Oracle JSON integer is too large")
    return int(value)


def _oracle_ids(body: bytes) -> list[int]:
    if type(body) is not bytes or len(body) > MAX_ORACLE_BYTES:
        raise NewsGlobalIndexShadowUnavailable("Oracle JSON size is unsupported")
    page = json.loads(
        body, object_pairs_hook=_unique_object, parse_constant=_invalid_constant,
        parse_int=_bounded_integer,
    )
    if type(page) is not dict or set(page) != {"news", "total_count", "offset", "limit"}:
        raise NewsGlobalIndexShadowUnavailable("Oracle metadata is unsupported")
    items = page["news"]
    if (
        type(items) is not list or len(items) > MAX_NEWS
        or type(page["total_count"]) is not int or page["total_count"] != len(items)
        or type(page["offset"]) is not int or page["offset"] != 0
        or type(page["limit"]) is not int or page["limit"] != MAX_NEWS
    ):
        raise NewsGlobalIndexShadowUnavailable("Oracle page is unsupported")
    identifiers = []
    for item in items:
        if type(item) is not dict:
            raise NewsGlobalIndexShadowUnavailable("Oracle item is invalid")
        identifiers.append(_id(item.get("id")))
    if len(identifiers) != len(set(identifiers)):
        raise NewsGlobalIndexShadowUnavailable("Oracle IDs are duplicated")
    return identifiers


def _bounded_text(value: object, kind: object, size: object, limit: int, *, required: bool = False) -> str | None:
    if kind == "null" and value is None and size is None and not required:
        return None
    if kind != "text" or type(size) is not int or size > limit:
        raise NewsGlobalIndexShadowUnavailable("News text shape is unsupported")
    return _text(value, limit, required=required)


def _setting(db: sqlite3.Connection, name: str, allowed: set[str | None], *, required: bool = False) -> None:
    rows = db.execute(
        "SELECT substr(value, 1, 65) AS value, typeof(value) AS kind, "
        "length(CAST(value AS BLOB)) AS size "
        "FROM settings WHERE name = ? LIMIT 2", (name,),
    ).fetchall()
    if (required and len(rows) != 1) or len(rows) > 1:
        raise NewsGlobalIndexShadowUnavailable("News API setting is ambiguous")
    value = None
    if rows:
        row = rows[0]
        value = _bounded_text(row["value"], row["kind"], row["size"], 64)
    if value not in allowed:
        raise NewsGlobalIndexShadowUnavailable("News API setting changed")


def _identity(
    db: sqlite3.Connection, anonymous_id: int, group_id: int,
    role_id: int, role_digest: str,
) -> tuple[str, str | None]:
    anonymous = db.execute(
        "SELECT id, substr(type, 1, 33) AS type, status, "
        "typeof(status) AS status_kind, typeof(type) AS type_kind, "
        "length(CAST(type AS BLOB)) AS type_size FROM users WHERE type = 'AnonymousUser' LIMIT 2"
    ).fetchall()
    groups = db.execute(
        "SELECT id, substr(type, 1, 33) AS type, typeof(type) AS type_kind, "
        "length(CAST(type AS BLOB)) AS type_size FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
    ).fetchall()
    roles = db.execute(
        "SELECT id, builtin, typeof(builtin) AS builtin_kind, "
        "substr(permissions, 1, 16385) AS permissions, "
        "typeof(permissions) AS permission_kind, "
        "length(CAST(permissions AS BLOB)) AS permission_size, "
        "substr(settings, 1, 16385) AS settings, typeof(settings) AS settings_kind, "
        "length(CAST(settings AS BLOB)) AS settings_size "
        "FROM roles WHERE builtin = 2 LIMIT 2"
    ).fetchall()
    if len(anonymous) != 1 or len(groups) != 1 or len(roles) != 1:
        raise NewsGlobalIndexShadowUnavailable("Anonymous identity is ambiguous")
    user, group, role = anonymous[0], groups[0], roles[0]
    if (
        _id(user["id"]) != anonymous_id or user["status_kind"] != "integer" or user["status"] != 0
        or _bounded_text(user["type"], user["type_kind"], user["type_size"], 32) != "AnonymousUser"
        or _id(group["id"]) != group_id
        or _bounded_text(group["type"], group["type_kind"], group["type_size"], 32) != "GroupAnonymous"
        or _id(role["id"]) != role_id or role["builtin_kind"] != "integer" or role["builtin"] != 2
    ):
        raise NewsGlobalIndexShadowUnavailable("Anonymous identity changed")
    permissions = _bounded_text(
        role["permissions"], role["permission_kind"], role["permission_size"],
        16_384, required=True,
    )
    if hashlib.sha256(permissions.encode("utf-8")).hexdigest() != role_digest:
        raise NewsGlobalIndexShadowUnavailable("Anonymous permissions changed")
    settings = _bounded_text(
        role["settings"], role["settings_kind"], role["settings_size"], 16_384,
    )
    return permissions, settings


def _digest(values: list[object]) -> str:
    encoded = bytearray()
    for value in values:
        if value is None:
            encoded.extend(b"N:")
        elif type(value) is int and value >= 0:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif type(value) is str:
            part = value.encode("utf-8")
            encoded.extend(f"S{len(part)}:".encode("ascii") + part)
        else:
            raise NewsGlobalIndexShadowUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def _render(items: list[dict[str, object]]) -> bytes:
    serialized = json.dumps(
        {"news": items, "total_count": len(items), "offset": 0, "limit": MAX_NEWS},
        ensure_ascii=False, allow_nan=False, separators=(",", ":"),
    )
    for character, escape in (
        ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
        ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
    ):
        serialized = serialized.replace(character, escape)
    body = serialized.encode("utf-8")
    if len(body) > MAX_ORACLE_BYTES:
        raise NewsGlobalIndexShadowUnavailable("Python News page is too large")
    return body


def _read_page(
    database_path: Path, oracle_ids: list[int], anonymous_id: int,
    group_id: int, role_id: int, role_digest: str,
    certify: tuple[int, str] | None = None,
) -> bytes:
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise NewsGlobalIndexShadowUnavailable("News shadow requires UTC")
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
            raise NewsGlobalIndexShadowUnavailable("SQLite journal mode is unsupported")
        before_version = db.execute("PRAGMA data_version").fetchone()[0]
        db.execute("BEGIN")
        _setting(db, "rest_api_enabled", {"1"}, required=True)
        _setting(db, "login_required", {None, "0"})
        _setting(db, "user_format", {None, "firstname_lastname"})
        permissions, role_settings = _identity(
            db, anonymous_id, group_id, role_id, role_digest,
        )
        if certify is not None and db.execute(
            "SELECT 1 FROM members WHERE user_id IN (?, ?) LIMIT 1",
            (anonymous_id, group_id),
        ).fetchone():
            raise NewsGlobalIndexShadowUnavailable("Anonymous membership changed")

        count = db.execute("SELECT COUNT(*) FROM news").fetchone()[0]
        if type(count) is not int or count < 0 or count > MAX_NEWS:
            raise NewsGlobalIndexShadowUnavailable("Global News count is unsupported")
        rows = db.execute(
            "SELECT id, project_id, author_id, comments_count, "
            "typeof(project_id) AS project_kind, typeof(author_id) AS author_kind, "
            "typeof(comments_count) AS comments_kind, "
            "substr(title, 1, ?) AS title, typeof(title) AS title_kind, "
            "length(CAST(title AS BLOB)) AS title_size, "
            "substr(summary, 1, ?) AS summary, typeof(summary) AS summary_kind, "
            "length(CAST(summary AS BLOB)) AS summary_size, "
            "substr(description, 1, ?) AS description, typeof(description) AS description_kind, "
            "length(CAST(description AS BLOB)) AS description_size, "
            "substr(created_on, 1, 41) AS created_on, typeof(created_on) AS created_kind, "
            "length(CAST(created_on AS BLOB)) AS created_size "
            "FROM news ORDER BY created_on DESC LIMIT 26",
            (MAX_TITLE_BYTES + 1, MAX_SUMMARY_BYTES + 1, MAX_DESCRIPTION_BYTES + 1),
        ).fetchall()
        if len(rows) != count or [row["id"] for row in rows] != oracle_ids:
            raise NewsGlobalIndexShadowUnavailable("Global News selection changed")
        if db.execute(
            "SELECT 1 FROM attachments WHERE container_type = 'News' LIMIT 1"
        ).fetchone() or db.execute(
            "SELECT 1 FROM comments WHERE commented_type = 'News' LIMIT 1"
        ).fetchone():
            raise NewsGlobalIndexShadowUnavailable("News attachments or comments require Rails")

        project_id = None
        project_name = None
        module_id = 0
        if rows:
            project_ids = {_id(row["project_id"]) for row in rows if row["project_kind"] == "integer"}
            if len(project_ids) != 1 or any(row["project_kind"] != "integer" for row in rows):
                raise NewsGlobalIndexShadowUnavailable("Multiple News projects require Rails")
            project_id = project_ids.pop()
            projects = db.execute(
                "SELECT id, status, is_public, parent_id, "
                "typeof(status) AS status_kind, typeof(is_public) AS public_kind, "
                "typeof(parent_id) AS parent_kind, "
                "substr(name, 1, ?) AS name, typeof(name) AS name_kind, "
                "length(CAST(name AS BLOB)) AS name_size "
                "FROM projects WHERE id = ? LIMIT 2", (MAX_NAME_BYTES + 1, project_id),
            ).fetchall()
            if len(projects) != 1:
                raise NewsGlobalIndexShadowUnavailable("News project changed")
            project = projects[0]
            project_name = _bounded_text(
                project["name"], project["name_kind"], project["name_size"],
                MAX_NAME_BYTES, required=True,
            )
            if (
                _id(project["id"]) != project_id or project["status_kind"] != "integer"
                or project["status"] != 1 or project["public_kind"] != "integer"
                or project["is_public"] != 1 or project["parent_kind"] != "null"
            ):
                raise NewsGlobalIndexShadowUnavailable("News project is unsupported")
            modules = db.execute(
                "SELECT id FROM enabled_modules WHERE project_id = ? AND name = 'news' LIMIT 2",
                (project_id,),
            ).fetchall()
            if len(modules) != 1:
                raise NewsGlobalIndexShadowUnavailable("News module is unsupported")
            module_id = _id(modules[0]["id"])
            if db.execute(
                "SELECT 1 FROM members WHERE project_id = ? AND user_id IN (?, ?) LIMIT 1",
                (project_id, anonymous_id, group_id),
            ).fetchone():
                raise NewsGlobalIndexShadowUnavailable("Anonymous project membership changed")

        items = []
        timestamps = []
        for row in rows:
            identifier = _id(row["id"])
            if (
                row["author_kind"] != "integer" or row["comments_kind"] != "integer"
                or row["comments_count"] != 0
            ):
                raise NewsGlobalIndexShadowUnavailable("News row shape is unsupported")
            author_id = _id(row["author_id"])
            authors = db.execute(
                "SELECT id, status, typeof(status) AS status_kind, "
                "substr(firstname, 1, ?) AS firstname, "
                "typeof(firstname) AS firstname_kind, length(CAST(firstname AS BLOB)) AS firstname_size, "
                "substr(lastname, 1, ?) AS lastname, typeof(lastname) AS lastname_kind, "
                "length(CAST(lastname AS BLOB)) AS lastname_size, "
                "substr(type, 1, 33) AS type, typeof(type) AS type_kind, "
                "length(CAST(type AS BLOB)) AS type_size "
                "FROM users WHERE id = ? LIMIT 2",
                (MAX_NAME_BYTES + 1, MAX_NAME_BYTES + 1, author_id),
            ).fetchall()
            if (
                len(authors) != 1 or _id(authors[0]["id"]) != author_id
                or authors[0]["status_kind"] != "integer" or authors[0]["status"] != 1
            ):
                raise NewsGlobalIndexShadowUnavailable("News author changed")
            author = authors[0]
            if _bounded_text(author["type"], author["type_kind"], author["type_size"], 32) != "User":
                raise NewsGlobalIndexShadowUnavailable("News author is unsupported")
            firstname = _bounded_text(
                author["firstname"], author["firstname_kind"], author["firstname_size"],
                MAX_NAME_BYTES, required=True,
            )
            lastname = _bounded_text(
                author["lastname"], author["lastname_kind"], author["lastname_size"],
                MAX_NAME_BYTES, required=True,
            )
            created = _bounded_text(
                row["created_on"], row["created_kind"], row["created_size"], 40,
                required=True,
            )
            normalized_time = _timestamp(created)
            timestamps.append(normalized_time)
            items.append({
                "id": identifier,
                "project": {"id": project_id, "name": project_name},
                "author": {"id": author_id, "name": f"{firstname} {lastname}"},
                "title": _bounded_text(row["title"], row["title_kind"], row["title_size"], MAX_TITLE_BYTES, required=True),
                "summary": _bounded_text(row["summary"], row["summary_kind"], row["summary_size"], MAX_SUMMARY_BYTES),
                "description": _bounded_text(row["description"], row["description_kind"], row["description_size"], MAX_DESCRIPTION_BYTES, required=True),
                "created_on": normalized_time,
            })
        if timestamps != sorted(set(timestamps), reverse=True):
            raise NewsGlobalIndexShadowUnavailable("News order is ambiguous")
        if certify is not None:
            expected_project_id, expected_digest = certify
            if (project_id or 0) != expected_project_id:
                raise NewsGlobalIndexShadowUnavailable("Approved News project changed")
            values: list[object] = [
                "global-news-index-v1", anonymous_id, group_id, role_id,
                permissions, role_settings, count, 0, MAX_NEWS,
                project_id or 0, project_name, module_id,
            ]
            for item in items:
                project = item["project"]
                author = item["author"]
                values.extend((
                    item["id"], project["id"], author["id"], author["name"],
                    item["title"], item["summary"], item["description"],
                    item["created_on"], 0,
                ))
            if _digest(values) != expected_digest:
                raise NewsGlobalIndexShadowUnavailable("News approval changed")
        db.rollback()
        if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
            raise NewsGlobalIndexShadowUnavailable("News database changed during read")
    if _sqlite_file(database_path) != identity:
        raise NewsGlobalIndexShadowUnavailable("News database changed during read")
    return _render(items)


def news_global_index_shadow_json(
    database_path: Path, oracle_body: bytes, *,
    expected_anonymous_id: int, expected_group_id: int,
    expected_role_id: int, expected_role_digest: str,
    adapter_name: str, canonical_request: bool, plugins_empty: bool,
    rails_view_news: bool,
) -> bytes:
    """Compare a Rails-authorized global page; never use this to authorize serving."""
    if (
        type(adapter_name) is not str or adapter_name.lower() not in {"sqlite", "sqlite3"}
        or canonical_request is not True or plugins_empty is not True
        or rails_view_news is not True
        or type(expected_role_digest) is not str or len(expected_role_digest) != 64
        or any(char not in "0123456789abcdef" for char in expected_role_digest)
    ):
        raise NewsGlobalIndexShadowUnavailable("News oracle context is unsupported")
    try:
        for value in (expected_anonymous_id, expected_group_id, expected_role_id):
            _id(value)
        identifiers = _oracle_ids(oracle_body)
        candidate = _read_page(
            database_path, identifiers, expected_anonymous_id,
            expected_group_id, expected_role_id, expected_role_digest,
        )
        if candidate != oracle_body:
            raise NewsGlobalIndexShadowUnavailable("Python News differs from Rails")
        return candidate
    except NewsGlobalIndexShadowUnavailable:
        raise
    except (
        NewsRouteUnavailable, ProjectRouteUnavailable, OSError, sqlite3.Error,
        json.JSONDecodeError, RuntimeError, UnicodeError, OverflowError,
        TypeError, ValueError, RecursionError,
    ) as exc:
        raise NewsGlobalIndexShadowUnavailable("News shadow is unavailable") from exc


def news_global_index_certified_json(
    database_path: Path, *, expected_ids: tuple[int, ...], expected_count: int,
    expected_project_id: int, expected_anonymous_id: int,
    expected_group_id: int, expected_role_id: int,
    expected_role_digest: str, expected_digest: str,
) -> bytes:
    """Recheck a Rails-approved page without authorizing or serving its request."""
    if (
        type(expected_ids) is not tuple or len(expected_ids) > MAX_NEWS
        or type(expected_count) is not int or expected_count != len(expected_ids)
        or type(expected_project_id) is not int or expected_project_id < 0
        or type(expected_role_digest) is not str or DIGEST.fullmatch(expected_role_digest) is None
        or type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None
    ):
        raise NewsGlobalIndexShadowUnavailable("News approval is invalid")
    try:
        for identifier in (*expected_ids, expected_anonymous_id, expected_group_id, expected_role_id):
            _id(identifier)
        if len(set(expected_ids)) != len(expected_ids):
            raise NewsGlobalIndexShadowUnavailable("Approved News IDs are duplicated")
        if expected_project_id:
            _id(expected_project_id)
        return _read_page(
            database_path, list(expected_ids), expected_anonymous_id,
            expected_group_id, expected_role_id, expected_role_digest,
            (expected_project_id, expected_digest),
        )
    except NewsGlobalIndexShadowUnavailable:
        raise
    except (
        NewsRouteUnavailable, ProjectRouteUnavailable, OSError, sqlite3.Error,
        RuntimeError, UnicodeError, OverflowError, TypeError, ValueError,
    ) as exc:
        raise NewsGlobalIndexShadowUnavailable("News certification is unavailable") from exc
