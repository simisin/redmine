# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved anonymous IssueQuery index from guarded SQLite."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ID = 2**63 - 1
MAX_QUERIES = 25
MAX_NAME_BYTES = 4096
MAX_BODY_BYTES = 64 * 1024
SQLITE_READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class QueriesIndexRouteUnavailable(ValueError):
    """The collection cannot safely replace the Rails response."""


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise QueriesIndexRouteUnavailable("Query identifier is invalid")
    return value


def _digest(values: tuple[object, ...]) -> str:
    encoded = bytearray()
    for value in values:
        if type(value) is int and value >= 0:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif isinstance(value, str):
            raw = value.encode("utf-8")
            encoded.extend(f"S{len(raw)}:".encode("ascii"))
            encoded.extend(raw)
        else:
            raise QueriesIndexRouteUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def queries_index_json(
    database_path: Path, *, expected_anonymous_id: int,
    expected_count: int, expected_digest: str,
) -> bytes:
    """Render the complete default page after Rails approves anonymous access."""
    _positive_id(expected_anonymous_id)
    if type(expected_count) is not int or not 0 <= expected_count <= MAX_QUERIES:
        raise QueriesIndexRouteUnavailable("Query count is invalid")
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise QueriesIndexRouteUnavailable("Approval digest is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise QueriesIndexRouteUnavailable("Query owner requires UTC")

    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise QueriesIndexRouteUnavailable("Journal mode is unsupported")
            db.execute("BEGIN")
            settings = db.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('login_required', 'rest_api_enabled') ORDER BY id LIMIT 3"
            ).fetchall()
            values_by_name: dict[str, str] = {}
            for setting in settings:
                if setting["name"] in values_by_name:
                    raise QueriesIndexRouteUnavailable("Setting is ambiguous")
                values_by_name[setting["name"]] = setting["value"]
            if values_by_name.get("login_required", "0") != "0" or values_by_name.get(
                "rest_api_enabled", "0"
            ) != "1":
                raise QueriesIndexRouteUnavailable("API policy changed")

            anonymous = db.execute(
                "SELECT id, type, status, lastname FROM users WHERE id = ?",
                (expected_anonymous_id,),
            ).fetchone()
            if anonymous is None or (
                anonymous["id"] != expected_anonymous_id
                or anonymous["type"] != "AnonymousUser" or anonymous["status"] != 0
                or anonymous["lastname"] != "Anonymous"
            ):
                raise QueriesIndexRouteUnavailable("Anonymous principal changed")
            matches = db.execute(
                "SELECT id FROM users WHERE type = 'AnonymousUser' AND "
                "lastname = 'Anonymous' LIMIT 2"
            ).fetchall()
            if len(matches) != 1 or matches[0][0] != expected_anonymous_id:
                raise QueriesIndexRouteUnavailable("Anonymous principal changed")
            builtin_ids = []
            for sql in (
                "SELECT id FROM roles WHERE builtin = 2 LIMIT 2",
                "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2",
            ):
                matches = db.execute(sql).fetchall()
                if len(matches) != 1:
                    raise QueriesIndexRouteUnavailable("Builtin principal changed")
                builtin_ids.append(_positive_id(matches[0][0]))

            rows = db.execute(
                "SELECT id, type, name, visibility, project_id FROM queries "
                "WHERE type = 'IssueQuery' ORDER BY name LIMIT ?",
                (MAX_QUERIES + 1,),
            ).fetchall()
            if len(rows) != expected_count or len(rows) > MAX_QUERIES:
                raise QueriesIndexRouteUnavailable("Query set changed")
            values: list[object] = [
                "queries-index-v1", expected_anonymous_id, "Anonymous", 0, *builtin_ids,
                expected_count, 0, MAX_QUERIES,
                "login_required=0", "rest_api_enabled=1",
            ]
            result = []
            previous_name: str | None = None
            for row in rows:
                query_id = _positive_id(row["id"])
                name = row["name"]
                if (
                    row["type"] != "IssueQuery" or row["visibility"] != 2
                    or row["project_id"] is not None
                    or not isinstance(name, str) or not name.strip()
                    or len(name.encode("utf-8")) > MAX_NAME_BYTES
                    or previous_name is not None and name <= previous_name
                ):
                    raise QueriesIndexRouteUnavailable("Query row is unsupported")
                previous_name = name
                values.extend((query_id, name, 2, "project:nil"))
                result.append({
                    "id": query_id, "name": name, "is_public": True,
                    "project_id": None,
                })
            if _digest(tuple(values)) != expected_digest:
                raise QueriesIndexRouteUnavailable("Query approval changed")
            serialized = json.dumps(
                {"queries": result, "total_count": expected_count,
                 "offset": 0, "limit": MAX_QUERIES},
                ensure_ascii=False, allow_nan=False, separators=(",", ":"),
            )
            for character, escape in (
                ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
            ):
                serialized = serialized.replace(character, escape)
            body = serialized.encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise QueriesIndexRouteUnavailable("Query JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise QueriesIndexRouteUnavailable("Database changed during read")
        return body
    except QueriesIndexRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise QueriesIndexRouteUnavailable("Query database is unavailable") from exc
