# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved anonymous issue-priority XML response."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ROWS = 256
MAX_NAME_BYTES = 4096
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class IssuePrioritiesXmlUnavailable(ValueError):
    """The approved XML response cannot be reproduced safely."""


def _valid_name(value: object, byte_count: object) -> str:
    if not isinstance(value, str) or not value or type(byte_count) is not int:
        raise IssuePrioritiesXmlUnavailable("Invalid priority name")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as exc:
        raise IssuePrioritiesXmlUnavailable("Invalid priority encoding") from exc
    if len(encoded) != byte_count or not 0 < byte_count <= MAX_NAME_BYTES or any(
        not (character in "\t\n\r" or " " <= character <= "\ud7ff"
             or "\ue000" <= character <= "\ufffd"
             or "\U00010000" <= character <= "\U0010ffff")
        or "\u0080" <= character <= "\u009f"
        for character in value
    ):
        raise IssuePrioritiesXmlUnavailable("Unsupported priority XML text")
    return value


def _digest(values: list[object]) -> str:
    framed = bytearray()
    for value in values:
        if value is None:
            framed.extend(b"N")
        elif type(value) is int and value >= 0:
            framed.extend(f"I{value}:".encode("ascii"))
        elif isinstance(value, str):
            encoded = value.encode("utf-8")
            framed.extend(f"S{len(encoded)}:".encode("ascii") + encoded)
        else:
            raise IssuePrioritiesXmlUnavailable("Invalid approval scalar")
    return hashlib.sha256(framed).hexdigest()


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def issue_priorities_xml(
    database_path: Path, *, expected_anonymous_id: int,
    expected_count: int, expected_digest: str,
) -> bytes:
    """Read one bounded SQLite snapshot and emit the pinned Builder XML."""
    if type(expected_anonymous_id) is not int or not 0 < expected_anonymous_id <= 2**63 - 1:
        raise IssuePrioritiesXmlUnavailable("Invalid anonymous identity")
    if type(expected_count) is not int or not 0 <= expected_count <= MAX_ROWS:
        raise IssuePrioritiesXmlUnavailable("Invalid approved count")
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise IssuePrioritiesXmlUnavailable("Invalid approval digest")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise IssuePrioritiesXmlUnavailable("UTC is required")
    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=READ_SECONDS)) as database:
            database.execute("PRAGMA query_only = ON")
            database.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            database.row_factory = sqlite3.Row
            if database.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise IssuePrioritiesXmlUnavailable("Unsupported SQLite journal mode")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('rest_api_enabled', 'login_required') ORDER BY name, id LIMIT 3"
            ).fetchall()
            if [(row["name"], row["value"]) for row in settings] != [
                ("login_required", "0"), ("rest_api_enabled", "1"),
            ]:
                raise IssuePrioritiesXmlUnavailable("API or login setting changed")
            anonymous = database.execute(
                "SELECT id, type, status, lastname FROM users WHERE id = ?",
                (expected_anonymous_id,),
            ).fetchone()
            if anonymous is None or (
                anonymous["id"] != expected_anonymous_id
                or anonymous["type"] != "AnonymousUser"
                or anonymous["status"] != 0 or anonymous["lastname"] != "Anonymous"
            ):
                raise IssuePrioritiesXmlUnavailable("Anonymous identity changed")
            if database.execute(
                "SELECT 1 FROM custom_fields WHERE type = ? LIMIT 1",
                ("IssuePriorityCustomField",),
            ).fetchone():
                raise IssuePrioritiesXmlUnavailable("Priority custom fields require Rails")
            rows = database.execute(
                "SELECT id, position, type, project_id, "
                "length(CAST(name AS BLOB)) AS name_bytes, "
                "substr(name, 1, ?) AS name, is_default, active "
                "FROM enumerations WHERE type = ? AND project_id IS NULL "
                "ORDER BY position LIMIT ?",
                (MAX_NAME_BYTES + 2, "IssuePriority", MAX_ROWS + 1),
            ).fetchall()
            if len(rows) != expected_count or len(rows) > MAX_ROWS:
                raise IssuePrioritiesXmlUnavailable("Approved count changed")
            values: list[object] = [
                "issue-priority-xml-v1", expected_anonymous_id,
                "login_required=0", "rest_api_enabled=1",
                "issue_priorities", "issue_priority", len(rows), 0,
            ]
            parts = ['<?xml version="1.0" encoding="UTF-8"?><issue_priorities type="array">']
            previous_position = -1
            for row in rows:
                identifier, position = row["id"], row["position"]
                if (
                    type(identifier) is not int or not 0 < identifier <= 2**63 - 1
                    or type(position) is not int or not 0 <= position <= 2**63 - 1
                    or position <= previous_position
                    or row["type"] != "IssuePriority" or row["project_id"] is not None
                    or type(row["is_default"]) is not int or row["is_default"] not in (0, 1)
                    or type(row["active"]) is not int or row["active"] not in (0, 1)
                ):
                    raise IssuePrioritiesXmlUnavailable("Invalid priority scalar")
                previous_position = position
                name = _valid_name(row["name"], row["name_bytes"])
                default, active = row["is_default"], row["active"]
                values.extend((identifier, position, row["type"], None, name, default, active, 0))
                parts.append(
                    f"<issue_priority><id>{identifier}</id><name>{_escape(name)}</name>"
                    f"<is_default>{'true' if default else 'false'}</is_default>"
                    f"<active>{'true' if active else 'false'}</active></issue_priority>"
                )
            if _digest(values) != expected_digest:
                raise IssuePrioritiesXmlUnavailable("Approved priorities changed")
            parts.append("</issue_priorities>")
            body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise IssuePrioritiesXmlUnavailable("XML body is too large")
        if _sqlite_file(database_path) != identity:
            raise IssuePrioritiesXmlUnavailable("SQLite file changed during read")
        return body
    except IssuePrioritiesXmlUnavailable:
        raise
    except (ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
            OverflowError, RuntimeError, TypeError, ValueError) as exc:
        raise IssuePrioritiesXmlUnavailable("Priority snapshot unavailable") from exc
