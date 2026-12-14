# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved anonymous public query XML collection."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ID = 2**63 - 1
MAX_ROWS = 25
MAX_NAME_BYTES = 4096
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.queries.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class QueriesXmlUnavailable(ValueError):
    """The approved Rails query XML cannot be reproduced safely."""


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise QueriesXmlUnavailable("Invalid query or principal identifier")
    return value


def queries_xml_digest(values: list[object]) -> str:
    """Hash typed and length-prefixed approval fields, including nil and bool."""
    if not isinstance(values, list) or not 9 <= len(values) <= 134:
        raise QueriesXmlUnavailable("Invalid approval field count")
    framed = bytearray(APPROVAL_PREFIX)
    framed.extend(len(values).to_bytes(2, "big"))
    for value in values:
        if value is None:
            kind, raw = b"N", b""
        elif type(value) is bool:
            kind, raw = b"B", b"\x01" if value else b"\x00"
        elif type(value) is int and value >= 0:
            kind, raw = b"I", str(value).encode("ascii")
        elif type(value) is str:
            kind, raw = b"S", value.encode("utf-8")
        else:
            raise QueriesXmlUnavailable("Invalid approval field")
        framed.extend(kind)
        framed.extend(len(raw).to_bytes(4, "big"))
        framed.extend(raw)
    return hashlib.sha256(framed).hexdigest()


def _xml_name(value: object, byte_count: object) -> str:
    if not isinstance(value, str) or type(byte_count) is not int:
        raise QueriesXmlUnavailable("Invalid query name")
    raw = value.encode("utf-8")
    if (
        not value.strip() or len(raw) != byte_count
        or not 0 < len(raw) <= MAX_NAME_BYTES
        or any(
            not (point in (9, 10, 13)
                 or 32 <= point <= 0xD7FF and not 0x80 <= point <= 0x9F
                 or 0xE000 <= point <= 0xFFFD
                 or 0x10000 <= point <= 0x10FFFF)
            for point in map(ord, value)
        )
    ):
        raise QueriesXmlUnavailable("Unsupported query XML text")
    return value


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def queries_xml(
    database_path: Path, *, expected_anonymous_id: int,
    expected_count: int, expected_digest: str,
) -> bytes:
    """Read one bounded query-only SQLite snapshot and render exact Builder XML."""
    _positive_id(expected_anonymous_id)
    if type(expected_count) is not int or not 0 <= expected_count <= MAX_ROWS:
        raise QueriesXmlUnavailable("Invalid approved count")
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise QueriesXmlUnavailable("Invalid approval digest")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise QueriesXmlUnavailable("UTC is required")

    try:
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
                raise QueriesXmlUnavailable("Unsupported SQLite journal mode")
            db.execute("BEGIN")
            settings = db.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('login_required', 'rest_api_enabled') ORDER BY name, id LIMIT 3"
            ).fetchall()
            if [(row["name"], row["value"]) for row in settings] != [
                ("login_required", "0"), ("rest_api_enabled", "1"),
            ]:
                raise QueriesXmlUnavailable("API policy changed")
            anonymous = db.execute(
                "SELECT id, type, status, lastname FROM users WHERE id = ?",
                (expected_anonymous_id,),
            ).fetchone()
            if anonymous is None or (
                anonymous["id"] != expected_anonymous_id
                or anonymous["type"] != "AnonymousUser"
                or anonymous["status"] != 0 or anonymous["lastname"] != "Anonymous"
            ):
                raise QueriesXmlUnavailable("Anonymous principal changed")
            anonymous_ids = db.execute(
                "SELECT id FROM users WHERE type = 'AnonymousUser' AND "
                "lastname = 'Anonymous' LIMIT 2"
            ).fetchall()
            if len(anonymous_ids) != 1 or anonymous_ids[0][0] != expected_anonymous_id:
                raise QueriesXmlUnavailable("Anonymous principal is ambiguous")
            builtin_ids = []
            for sql in (
                "SELECT id FROM roles WHERE builtin = 2 LIMIT 2",
                "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2",
            ):
                matches = db.execute(sql).fetchall()
                if len(matches) != 1:
                    raise QueriesXmlUnavailable("Builtin principal changed")
                builtin_ids.append(_positive_id(matches[0][0]))

            rows = db.execute(
                "SELECT id, type, visibility, project_id, "
                "length(CAST(name AS BLOB)) AS name_bytes, "
                "substr(name, 1, ?) AS name FROM queries "
                "WHERE type = 'IssueQuery' ORDER BY name LIMIT ?",
                (MAX_NAME_BYTES + 2, MAX_ROWS + 1),
            ).fetchall()
            if len(rows) != expected_count or len(rows) > MAX_ROWS:
                raise QueriesXmlUnavailable("Approved query count changed")
            values: list[object] = [
                "redmine.queries.xml.approval.v1", expected_anonymous_id,
                *builtin_ids, "login_required=0", "rest_api_enabled=1",
                expected_count, 0, MAX_ROWS,
            ]
            parts = [
                '<?xml version="1.0" encoding="UTF-8"?>',
                f'<queries total_count="{expected_count}" offset="0" '
                'limit="25" type="array">',
            ]
            previous_name: str | None = None
            for row in rows:
                query_id = _positive_id(row["id"])
                name = _xml_name(row["name"], row["name_bytes"])
                if (
                    row["type"] != "IssueQuery" or row["visibility"] != 2
                    or row["project_id"] is not None
                    or previous_name is not None and name <= previous_name
                ):
                    raise QueriesXmlUnavailable("Query row is unsupported")
                previous_name = name
                values.extend((query_id, name, 2, None, True))
                parts.extend((
                    f"<query><id>{query_id}</id><name>{_escape(name)}</name>",
                    "<is_public>true</is_public><project_id/></query>",
                ))
            if queries_xml_digest(values) != expected_digest:
                raise QueriesXmlUnavailable("Query approval changed")
            parts.append("</queries>")
            body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise QueriesXmlUnavailable("Query XML exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise QueriesXmlUnavailable("Database changed during read")
        return body
    except QueriesXmlUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise QueriesXmlUnavailable("Query database is unavailable") from exc
