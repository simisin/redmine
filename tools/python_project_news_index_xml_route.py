# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one Rails-approved project News XML index from bounded SQLite."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path

from python_news_detail_xml_route import (
    NewsDetailXmlUnavailable,
    _attribute,
    _database_fingerprint,
    _element,
    _id,
    _text,
)
from python_project_route import ProjectRouteUnavailable, _timestamp

MAX_BODY_BYTES = 64 * 1024
MAX_ROWS = 25
MAX_TEXT_BYTES = 4096
MAX_ROLE_BYTES = 16_384
MAX_DATABASE_BYTES = 128 * 1024 * 1024
MAX_SIDECAR_BYTES = 32 * 1024 * 1024
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.news.index.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class ProjectNewsIndexXmlUnavailable(ValueError):
    """Rails must render this project News index."""


def _digest(values: list[object]) -> str:
    encoded = bytearray(APPROVAL_PREFIX)
    encoded.extend(len(values).to_bytes(2, "big"))
    for value in values:
        if value is None:
            kind, raw = b"N", b""
        elif type(value) is bool:
            kind, raw = b"B", b"\x01" if value else b"\x00"
        elif type(value) is int and value >= 0:
            kind, raw = b"I", str(value).encode("ascii")
        elif isinstance(value, str):
            kind, raw = b"S", value.encode("utf-8")
        else:
            raise ProjectNewsIndexXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def _secure_fingerprint(path: Path, deadline: float) -> tuple[object, ...]:
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ProjectNewsIndexXmlUnavailable("Database path is not canonical")
    parent = path.parent.lstat()
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid not in (0, os.geteuid())
        or parent.st_mode & 0o022
    ):
        raise ProjectNewsIndexXmlUnavailable("Database directory is not private")
    for target, limit in (
        (path, MAX_DATABASE_BYTES),
        (Path(f"{path}-wal"), MAX_SIDECAR_BYTES),
        (Path(f"{path}-shm"), MAX_SIDECAR_BYTES),
    ):
        try:
            named = target.lstat()
        except FileNotFoundError:
            if target == path:
                raise ProjectNewsIndexXmlUnavailable("Database file is missing") from None
            continue
        descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            opened = os.fstat(descriptor)
            identity = lambda row: (
                row.st_dev, row.st_ino, row.st_uid, row.st_gid,
                row.st_mode, row.st_nlink, row.st_size,
            )
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_uid != os.geteuid()
                or opened.st_nlink != 1
                or opened.st_mode & 0o022
                or opened.st_size > limit
                or identity(opened) != identity(named)
            ):
                raise ProjectNewsIndexXmlUnavailable("Database file is unsafe")
        finally:
            os.close(descriptor)
    return _database_fingerprint(path, deadline)


def _bounded_text(value: object, limit: int, *, required: bool = False) -> str | None:
    try:
        return _text(value, limit, required=required)
    except NewsDetailXmlUnavailable as exc:
        raise ProjectNewsIndexXmlUnavailable("News text is unsupported") from exc


def project_news_index_xml(
    database_path: Path, *, project_id: int, expected_digest: str,
    expected_host: str,
) -> bytes:
    """Verify Rails approval against one complete read-only project selection."""
    try:
        _id(project_id)
        if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
            raise ProjectNewsIndexXmlUnavailable("Approval digest is invalid")
        if not isinstance(expected_host, str) or not re.fullmatch(
            r"[a-z0-9.-]+(?::[0-9]{1,5})?", expected_host, re.I,
        ):
            raise ProjectNewsIndexXmlUnavailable("Public host is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise ProjectNewsIndexXmlUnavailable("UTC is required")

        deadline = time.monotonic() + READ_SECONDS
        identity = _secure_fingerprint(database_path, deadline)
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private",
            uri=True, timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise ProjectNewsIndexXmlUnavailable("Journal mode is unsupported")
            db.execute("BEGIN")

            setting_shapes = db.execute(
                "SELECT name, length(CAST(value AS BLOB)) AS size, "
                "typeof(value) AS kind "
                "FROM settings WHERE name IN "
                "('login_required', 'rest_api_enabled', 'user_format') "
                "ORDER BY name, id LIMIT 4"
            ).fetchall()
            if any(row["kind"] != "text" or row["size"] > 32
                   for row in setting_shapes):
                raise ProjectNewsIndexXmlUnavailable("News settings are oversized")
            settings = db.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('login_required', 'rest_api_enabled', 'user_format') "
                "ORDER BY name, id LIMIT 4"
            ).fetchall()
            policy = {row["name"]: row["value"] for row in settings}
            if (
                len(settings) != len(policy) or len(settings) != len(setting_shapes)
                or policy.get("rest_api_enabled") != "1"
                or ("login_required" in policy and policy["login_required"] != "0")
                or ("user_format" in policy and policy["user_format"] != "firstname_lastname")
            ):
                raise ProjectNewsIndexXmlUnavailable("News settings changed")

            anonymous = db.execute(
                "SELECT id, status FROM users "
                "WHERE type = 'AnonymousUser' LIMIT 2"
            ).fetchall()
            groups = db.execute(
                "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
            ).fetchall()
            role_shapes = db.execute(
                "SELECT id, typeof(permissions) AS permissions_kind, "
                "typeof(settings) AS settings_kind, "
                "length(CAST(permissions AS BLOB)) AS permissions_size, "
                "length(CAST(settings AS BLOB)) AS settings_size "
                "FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            if len(anonymous) != 1 or len(groups) != 1 or len(role_shapes) != 1:
                raise ProjectNewsIndexXmlUnavailable("Anonymous policy changed")
            role_shape = role_shapes[0]
            if (
                role_shape["permissions_kind"] != "text"
                or role_shape["settings_kind"] not in ("null", "text")
                or role_shape["permissions_size"] > MAX_ROLE_BYTES
                or (role_shape["settings_size"] is not None
                    and role_shape["settings_size"] > MAX_ROLE_BYTES)
            ):
                raise ProjectNewsIndexXmlUnavailable("Anonymous role is oversized")
            roles = db.execute(
                "SELECT id, permissions, settings FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            anonymous_id = _id(anonymous[0]["id"])
            group_id = _id(groups[0]["id"])
            role_id = _id(roles[0]["id"])
            if (
                anonymous[0]["status"] != 0
                or roles[0]["id"] != role_shape["id"]
            ):
                raise ProjectNewsIndexXmlUnavailable("Anonymous role changed")
            if db.execute(
                "SELECT 1 FROM users WHERE id = ? AND lastname = 'Anonymous'",
                (anonymous_id,),
            ).fetchone() is None:
                raise ProjectNewsIndexXmlUnavailable("Anonymous principal changed")
            raw_permissions = roles[0]["permissions"]
            raw_role_settings = roles[0]["settings"]
            if not isinstance(raw_permissions, str) or (
                raw_role_settings is not None and not isinstance(raw_role_settings, str)
            ):
                raise ProjectNewsIndexXmlUnavailable("Role bytes changed")

            shape = db.execute(
                "SELECT length(CAST(name AS BLOB)) AS size FROM projects WHERE id = ?",
                (project_id,),
            ).fetchone()
            if shape is None or shape["size"] is None or shape["size"] > MAX_TEXT_BYTES:
                raise ProjectNewsIndexXmlUnavailable("Project name is oversized")
            project = db.execute(
                "SELECT id, substr(name, 1, 4097) AS name, status, is_public, parent_id "
                "FROM projects WHERE id = ?", (project_id,),
            ).fetchone()
            if project is None or (
                _id(project["id"]) != project_id or project["status"] != 1
                or project["is_public"] != 1 or project["parent_id"] is not None
            ):
                raise ProjectNewsIndexXmlUnavailable("Project changed")
            project_name = _bounded_text(project["name"], MAX_TEXT_BYTES, required=True)
            modules = db.execute(
                "SELECT id FROM enabled_modules WHERE project_id = ? "
                "AND name = 'news' LIMIT 2", (project_id,),
            ).fetchall()
            if len(modules) != 1:
                raise ProjectNewsIndexXmlUnavailable("News module changed")
            module_id = _id(modules[0]["id"])
            if db.execute(
                "SELECT id FROM members WHERE project_id = ? "
                "AND user_id IN (?, ?) LIMIT 1",
                (project_id, anonymous_id, group_id),
            ).fetchone():
                raise ProjectNewsIndexXmlUnavailable("Anonymous membership changed")

            count = db.execute(
                "SELECT COUNT(*) FROM news WHERE project_id = ?", (project_id,),
            ).fetchone()[0]
            if type(count) is not int or not 0 <= count <= MAX_ROWS:
                raise ProjectNewsIndexXmlUnavailable("News count exceeds limit")
            shapes = db.execute(
                "SELECT id, project_id, author_id, "
                "length(CAST(title AS BLOB)) AS title_size, "
                "length(CAST(summary AS BLOB)) AS summary_size, "
                "length(CAST(description AS BLOB)) AS description_size, "
                "length(CAST(created_on AS BLOB)) AS created_size "
                "FROM news WHERE project_id = ? "
                "ORDER BY created_on DESC LIMIT 26", (project_id,),
            ).fetchall()
            if len(shapes) != count or any(
                row[name] is not None and row[name] > limit
                for row in shapes
                for name, limit in (
                    ("title_size", MAX_TEXT_BYTES),
                    ("summary_size", MAX_TEXT_BYTES),
                    ("description_size", MAX_TEXT_BYTES),
                    ("created_size", 42),
                )
            ):
                raise ProjectNewsIndexXmlUnavailable("News shape is unsupported")
            author_shapes = db.execute(
                "SELECT DISTINCT u.id, length(CAST(u.firstname AS BLOB)) AS first_size, "
                "length(CAST(u.lastname AS BLOB)) AS last_size "
                "FROM news n LEFT JOIN users u ON u.id = n.author_id "
                "WHERE n.project_id = ? LIMIT 26", (project_id,),
            ).fetchall()
            if any(
                row["first_size"] is None or row["first_size"] > MAX_TEXT_BYTES
                or row["last_size"] is None or row["last_size"] > MAX_TEXT_BYTES
                for row in author_shapes
            ):
                raise ProjectNewsIndexXmlUnavailable("Author name is oversized")

            rows = db.execute(
                "SELECT n.id, n.project_id, n.author_id, "
                "substr(n.title, 1, 4097) AS title, "
                "substr(n.summary, 1, 4097) AS summary, "
                "substr(n.description, 1, 4097) AS description, "
                "substr(n.created_on, 1, 43) AS created_on, "
                "(u.type = 'User') AS author_is_user, "
                "substr(u.firstname, 1, 4097) AS firstname, "
                "substr(u.lastname, 1, 4097) AS lastname, "
                "length(CAST(u.firstname AS BLOB)) AS first_size, "
                "length(CAST(u.lastname AS BLOB)) AS last_size "
                "FROM news n LEFT JOIN users u ON u.id = n.author_id "
                "WHERE n.project_id = ? ORDER BY n.created_on DESC LIMIT 26",
                (project_id,),
            ).fetchall()
            if len(rows) != count:
                raise ProjectNewsIndexXmlUnavailable("News selection changed")
            values: list[object] = [
                "redmine.news.index.xml.approval.v1", project_id, expected_host,
                anonymous_id, role_id, group_id, raw_permissions, raw_role_settings,
                module_id, project_name, count, 0, 25,
            ]
            parts = [
                '<?xml version="1.0" encoding="UTF-8"?><news ',
                f'total_count="{count}" offset="0" limit="25" type="array">',
            ]
            body_size = sum(len(part.encode("utf-8")) for part in parts)
            timestamps: set[str] = set()
            for shape, row in zip(shapes, rows, strict=True):
                news_id = _id(row["id"])
                author_id = _id(row["author_id"])
                if (
                    news_id != _id(shape["id"]) or author_id != _id(shape["author_id"])
                    or row["project_id"] != project_id or shape["project_id"] != project_id
                    or row["author_is_user"] != 1
                    or row["first_size"] is None or row["first_size"] > MAX_TEXT_BYTES
                    or row["last_size"] is None or row["last_size"] > MAX_TEXT_BYTES
                ):
                    raise ProjectNewsIndexXmlUnavailable("News row changed")
                title = _bounded_text(row["title"], MAX_TEXT_BYTES, required=True)
                summary = _bounded_text(row["summary"], MAX_TEXT_BYTES)
                description = _bounded_text(row["description"], MAX_TEXT_BYTES, required=True)
                first = _bounded_text(row["firstname"], MAX_TEXT_BYTES, required=True)
                last = _bounded_text(row["lastname"], MAX_TEXT_BYTES, required=True)
                author_name = _bounded_text(f"{first} {last}", 8193, required=True)
                if row["created_on"] in timestamps:
                    raise ProjectNewsIndexXmlUnavailable("News order is ambiguous")
                timestamps.add(row["created_on"])
                try:
                    created_on = _timestamp(row["created_on"])
                except ProjectRouteUnavailable as exc:
                    raise ProjectNewsIndexXmlUnavailable("News timestamp changed") from exc
                values.extend([
                    news_id, author_id, title, summary, description, created_on,
                    first, last, author_name,
                ])
                fragments = [
                    "<news>", _element("id", str(news_id)),
                    f'<project id="{project_id}" name="{_attribute(project_name)}"/>',
                    f'<author id="{author_id}" name="{_attribute(author_name)}"/>',
                    _element("title", title), _element("summary", summary),
                    _element("description", description),
                    _element("created_on", created_on), "</news>",
                ]
                body_size += sum(len(fragment.encode("utf-8")) for fragment in fragments)
                if body_size > MAX_BODY_BYTES:
                    raise ProjectNewsIndexXmlUnavailable("News XML exceeds limit")
                parts.extend(fragments)
            parts.append("</news>")
            body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES or time.monotonic() > deadline:
                raise ProjectNewsIndexXmlUnavailable("News XML exceeds limit")
            if _digest(values) != expected_digest:
                raise ProjectNewsIndexXmlUnavailable("News approval changed")
        if _secure_fingerprint(database_path, deadline) != identity:
            raise ProjectNewsIndexXmlUnavailable("Database changed during read")
        return body
    except ProjectNewsIndexXmlUnavailable:
        raise
    except (
        NewsDetailXmlUnavailable, ProjectRouteUnavailable, OSError,
        sqlite3.Error, UnicodeError, OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise ProjectNewsIndexXmlUnavailable("News database is unavailable") from exc
