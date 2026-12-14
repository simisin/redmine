# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one Rails-approved anonymous News detail XML response."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp

MAX_ID = 2**63 - 1
MAX_BODY_BYTES = 64 * 1024
MAX_DATABASE_BYTES = 128 * 1024 * 1024
MAX_SIDECAR_BYTES = 32 * 1024 * 1024
MAX_ROLE_BYTES = 16_384
SQLITE_READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.news.detail.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class NewsDetailXmlUnavailable(ValueError):
    """Rails must render this News detail response."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise NewsDetailXmlUnavailable("News detail identifier is invalid")
    return value


def _file_fingerprint(path: Path, limit: int, deadline: float) -> tuple[object, ...]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid()
            or before.st_size > limit
        ):
            raise NewsDetailXmlUnavailable("Database file is not bounded and owned")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            if time.monotonic() > deadline:
                raise NewsDetailXmlUnavailable("Database fingerprint timed out")
            digest.update(chunk)
        after = os.fstat(descriptor)
        def metadata(value):
            return (value.st_dev, value.st_ino, value.st_size,
                    value.st_mtime_ns, value.st_ctime_ns)
        if metadata(before) != metadata(after):
            raise NewsDetailXmlUnavailable("Database file changed during fingerprint")
        return (*metadata(after), digest.digest())
    finally:
        os.close(descriptor)


def _shm_fingerprint(path: Path, deadline: float) -> tuple[int, ...]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        before = os.fstat(descriptor)
        after = os.fstat(descriptor)
        current = path.lstat()

        def identity(details):
            return (details.st_dev, details.st_ino, details.st_uid, details.st_gid,
                    details.st_mode & 0o7777, details.st_size)

        if any(
            not stat.S_ISREG(details.st_mode)
            or details.st_uid != os.geteuid()
            or details.st_mode & 0o022
            or not 0 < details.st_size <= MAX_SIDECAR_BYTES
            for details in (before, after, current)
        ) or identity(before) != identity(after) or identity(after) != identity(current):
            raise NewsDetailXmlUnavailable("SQLite shared memory identity changed")
        if time.monotonic() > deadline:
            raise NewsDetailXmlUnavailable("SQLite shared memory check timed out")
        return identity(current)
    finally:
        os.close(descriptor)


def _database_fingerprint(path: Path, deadline: float) -> tuple[object, ...]:
    identity = _sqlite_file(path)
    fingerprints = (_file_fingerprint(path, MAX_DATABASE_BYTES, deadline),)
    if len(identity) != 1:
        fingerprints += (
            _file_fingerprint(Path(f"{path}-wal"), MAX_SIDECAR_BYTES, deadline),
            _shm_fingerprint(Path(f"{path}-shm"), deadline),
        )
    if _sqlite_file(path) != identity:
        raise NewsDetailXmlUnavailable("Database identity changed")
    return identity, fingerprints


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
            raise NewsDetailXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def _text(value: object, limit: int, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value):
        raise NewsDetailXmlUnavailable("News detail text is invalid")
    if len(value.encode("utf-8")) > limit or any(
        not (point in (9, 10, 13)
             or 32 <= point <= 0xD7FF and not 0x80 <= point <= 0x9F
             or 0xE000 <= point <= 0xFFFD
             or 0x10000 <= point <= 0x10FFFF)
        for point in map(ord, value)
    ):
        raise NewsDetailXmlUnavailable("News detail text exceeds the contract")
    return value


def _xml_text(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _element(name: str, value: str | None) -> str:
    return f"<{name}/>" if value is None else f"<{name}>{_xml_text(value)}</{name}>"


def _attribute(value: str) -> str:
    return (_xml_text(value).replace("\n", "&#10;").replace("\r", "&#13;")
            .replace('"', "&quot;"))


def news_detail_xml(
    database_path: Path, *, news_id: int, expected_digest: str,
    expected_host: str,
) -> bytes:
    """Check one bounded read-only snapshot against two Rails approvals."""
    try:
        _id(news_id)
        if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
            raise NewsDetailXmlUnavailable("Approval digest is invalid")
        if not isinstance(expected_host, str) or not re.fullmatch(
            r"[a-z0-9.-]+(?::[0-9]{1,5})?", expected_host, re.I,
        ):
            raise NewsDetailXmlUnavailable("Public host is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise NewsDetailXmlUnavailable("News XML owner requires UTC")
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        identity = _database_fingerprint(database_path, deadline)
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private",
            uri=True, timeout=SQLITE_READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise NewsDetailXmlUnavailable("Journal mode is unsupported")
            db.execute("BEGIN")

            settings = db.execute(
                "SELECT name, value, length(CAST(value AS BLOB)) AS size FROM settings "
                "WHERE name IN ('login_required', 'rest_api_enabled', "
                "'reactions_enabled', 'user_format') ORDER BY name, id LIMIT 5"
            ).fetchall()
            if len(settings) != 4 or any(
                row["size"] is None or row["size"] > 32 for row in settings
            ):
                raise NewsDetailXmlUnavailable("News setting is ambiguous")
            policy = [(row["name"], row["value"]) for row in settings]
            if policy not in (
                [("login_required", "0"), ("reactions_enabled", "0"),
                 ("rest_api_enabled", "1"), ("user_format", "firstname_lastname")],
                [("login_required", "0"), ("reactions_enabled", "1"),
                 ("rest_api_enabled", "1"), ("user_format", "firstname_lastname")],
            ):
                raise NewsDetailXmlUnavailable("News policy changed")

            anonymous = db.execute(
                "SELECT id, status FROM users WHERE type = 'AnonymousUser' "
                "AND lastname = 'Anonymous' LIMIT 2"
            ).fetchall()
            roles = db.execute(
                "SELECT id, permissions, length(CAST(permissions AS BLOB)) AS size "
                "FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            groups = db.execute(
                "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
            ).fetchall()
            if len(anonymous) != 1 or len(roles) != 1 or len(groups) != 1:
                raise NewsDetailXmlUnavailable("Builtin identity changed")
            anonymous_id, role_id, group_id = (
                _id(anonymous[0]["id"]), _id(roles[0]["id"]), _id(groups[0]["id"]),
            )
            permissions = roles[0]["permissions"]
            if (
                type(anonymous[0]["status"]) is not int or anonymous[0]["status"] != 0
                or roles[0]["size"] is not None and roles[0]["size"] > MAX_ROLE_BYTES
                or permissions is not None and not isinstance(permissions, str)
            ):
                raise NewsDetailXmlUnavailable("Builtin policy changed")
            if db.execute(
                "SELECT id FROM members WHERE user_id IN (?, ?) LIMIT 1",
                (anonymous_id, group_id),
            ).fetchone() is not None:
                raise NewsDetailXmlUnavailable("Anonymous membership changed")

            shape = db.execute(
                "SELECT length(CAST(title AS BLOB)) AS title_size, "
                "length(CAST(summary AS BLOB)) AS summary_size, "
                "length(CAST(description AS BLOB)) AS description_size "
                "FROM news WHERE id = ?", (news_id,),
            ).fetchone()
            if shape is None or any(
                shape[name] is not None and shape[name] > limit
                for name, limit in (("title_size", 4096), ("summary_size", 4096),
                                    ("description_size", 48 * 1024))
            ):
                raise NewsDetailXmlUnavailable("News scalar is oversized")
            news = db.execute(
                "SELECT id, project_id, author_id, title, summary, description, "
                "created_on FROM news WHERE id = ?", (news_id,),
            ).fetchone()
            if news is None or _id(news["id"]) != news_id:
                raise NewsDetailXmlUnavailable("News is unavailable")
            project_id, author_id = _id(news["project_id"]), _id(news["author_id"])
            project = db.execute(
                "SELECT id, substr(name, 1, 4097) AS name, status, is_public, "
                "parent_id FROM projects WHERE id = ?", (project_id,),
            ).fetchone()
            if (
                project is None or _id(project["id"]) != project_id
                or project["status"] != 1 or project["is_public"] != 1
                or project["parent_id"] is not None
            ):
                raise NewsDetailXmlUnavailable("News project changed")
            modules = db.execute(
                "SELECT id FROM enabled_modules WHERE project_id = ? AND name = 'news' LIMIT 2",
                (project_id,),
            ).fetchall()
            if len(modules) != 1:
                raise NewsDetailXmlUnavailable("News module changed")
            author = db.execute(
                "SELECT id, type, substr(firstname, 1, 4097) AS firstname, "
                "substr(lastname, 1, 4097) AS lastname FROM users WHERE id = ?",
                (author_id,),
            ).fetchone()
            if author is None or _id(author["id"]) != author_id or author["type"] != "User":
                raise NewsDetailXmlUnavailable("News author changed")
            if db.execute(
                "SELECT id FROM comments WHERE commented_type = 'News' "
                "AND commented_id = ? LIMIT 1", (news_id,),
            ).fetchone() or db.execute(
                "SELECT id FROM attachments WHERE container_type = 'News' "
                "AND container_id = ? LIMIT 1", (news_id,),
            ).fetchone():
                raise NewsDetailXmlUnavailable("News includes changed")

            title = _text(news["title"], 4096, required=True)
            summary = _text(news["summary"], 4096)
            description = _text(news["description"], 48 * 1024, required=True)
            project_name = _text(project["name"], 4096, required=True)
            first = _text(author["firstname"], 4096, required=True)
            last = _text(author["lastname"], 4096, required=True)
            author_name = _text(f"{first} {last}", 8192, required=True)
            try:
                created_on = _timestamp(news["created_on"])
            except ProjectRouteUnavailable as exc:
                raise NewsDetailXmlUnavailable("News timestamp is invalid") from exc
            values = [
                "redmine.news.detail.xml.approval.v1", news_id, expected_host,
                project_id, author_id, anonymous_id, role_id, group_id, permissions,
                "login_required=0", "rest_api_enabled=1",
                "user_format=firstname_lastname",
                f"reactions_enabled={policy[1][1]}", True, True, True, True,
                title, summary, description, project_name, first, last, author_name,
                created_on, "comments=0", "attachments=0",
                "anonymous_memberships=0", "group_anonymous_memberships=0",
            ]
            if _digest(values) != expected_digest:
                raise NewsDetailXmlUnavailable("News approval changed")
            parts = ['<?xml version="1.0" encoding="UTF-8"?><news>']
            parts.append(_element("id", str(news_id)))
            parts.append(f'<project id="{project_id}" name="{_attribute(project_name)}"/>')
            parts.append(f'<author id="{author_id}" name="{_attribute(author_name)}"/>')
            parts.append(_element("title", title))
            if summary is not None and summary.strip():
                parts.append(_element("summary", summary))
            parts.append(_element("description", description))
            parts.append(_element("created_on", created_on))
            parts.append("</news>")
            body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise NewsDetailXmlUnavailable("News XML exceeds the limit")
        if _database_fingerprint(database_path, deadline) != identity:
            raise NewsDetailXmlUnavailable("News database changed during read")
        return body
    except NewsDetailXmlUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise NewsDetailXmlUnavailable("News database is unavailable") from exc
