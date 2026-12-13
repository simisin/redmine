# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved anonymous issue status XML response."""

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
MAX_TEXT_BYTES = 4096
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class IssueStatusXmlUnavailable(ValueError):
    """The approved XML response cannot be reproduced safely."""


def _valid_text(value: object, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or required and not value:
        raise IssueStatusXmlUnavailable("Invalid issue status text")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as exc:
        raise IssueStatusXmlUnavailable("Invalid issue status encoding") from exc
    if len(encoded) > MAX_TEXT_BYTES or any(
        not (character in "\t\n\r" or " " <= character <= "\ud7ff"
             or "\ue000" <= character <= "\ufffd"
             or "\U00010000" <= character <= "\U0010ffff")
        or "\u0080" <= character <= "\u009f"
        for character in value
    ):
        raise IssueStatusXmlUnavailable("Unsupported XML character")
    return value


def _digest(values: tuple[object, ...]) -> str:
    result = bytearray()
    for value in values:
        if value is None:
            result.extend(b"N")
        elif type(value) is int and value >= 0:
            result.extend(f"I{value}:".encode("ascii"))
        elif isinstance(value, str):
            encoded = value.encode("utf-8")
            result.extend(f"S{len(encoded)}:".encode("ascii") + encoded)
        else:
            raise IssueStatusXmlUnavailable("Invalid approval value")
    return hashlib.sha256(result).hexdigest()


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def issue_status_xml(
    database_path: Path, *, expected_anonymous_id: int, expected_digest: str,
) -> bytes:
    """Read one bounded SQLite snapshot and emit Builder 3.3.0 equivalent XML."""
    if type(expected_anonymous_id) is not int or not 0 < expected_anonymous_id <= 2**63 - 1:
        raise IssueStatusXmlUnavailable("Invalid anonymous identity")
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise IssueStatusXmlUnavailable("Invalid approval digest")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise IssueStatusXmlUnavailable("UTC is required")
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
                raise IssueStatusXmlUnavailable("Unsupported SQLite journal mode")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('rest_api_enabled', 'login_required') ORDER BY name, id LIMIT 3"
            ).fetchall()
            if [(row["name"], row["value"]) for row in settings] != [
                ("login_required", "0"), ("rest_api_enabled", "1"),
            ]:
                raise IssueStatusXmlUnavailable("API or login setting changed")
            anonymous = database.execute(
                "SELECT id, type, status, lastname FROM users WHERE id = ?",
                (expected_anonymous_id,),
            ).fetchone()
            if anonymous is None or (
                anonymous["id"] != expected_anonymous_id
                or anonymous["type"] != "AnonymousUser"
                or anonymous["status"] != 0 or anonymous["lastname"] != "Anonymous"
            ):
                raise IssueStatusXmlUnavailable("Anonymous identity changed")
            rows = database.execute(
                "SELECT id, position, is_closed, "
                "length(CAST(name AS BLOB)) AS name_bytes, "
                "substr(name, 1, ?) AS name, "
                "length(CAST(description AS BLOB)) AS description_bytes, "
                "substr(description, 1, ?) AS description "
                "FROM issue_statuses ORDER BY position LIMIT ?",
                (MAX_TEXT_BYTES + 1, MAX_TEXT_BYTES + 1, MAX_ROWS + 1),
            ).fetchall()
            if len(rows) > MAX_ROWS:
                raise IssueStatusXmlUnavailable("Too many issue statuses")
            values: list[object] = [
                "issue-status-xml-v1", expected_anonymous_id,
                "login_required=0", "rest_api_enabled=1", len(rows),
            ]
            parts = ['<?xml version="1.0" encoding="UTF-8"?><issue_statuses type="array">']
            previous_position = -1
            for row in rows:
                identifier, position, closed = row["id"], row["position"], row["is_closed"]
                if (
                    type(identifier) is not int or not 0 < identifier <= 2**63 - 1
                    or type(position) is not int or not 0 <= position <= 2**63 - 1
                    or position <= previous_position
                    or type(closed) is not int or closed not in (0, 1)
                ):
                    raise IssueStatusXmlUnavailable("Invalid issue status scalar")
                previous_position = position
                if (
                    type(row["name_bytes"]) is not int or row["name_bytes"] > MAX_TEXT_BYTES
                    or row["description_bytes"] is not None and
                    (type(row["description_bytes"]) is not int or
                     row["description_bytes"] > MAX_TEXT_BYTES)
                ):
                    raise IssueStatusXmlUnavailable("Issue status text is too large")
                name = _valid_text(row["name"], required=True)
                description = _valid_text(row["description"])
                values.extend((identifier, position, name, closed, description))
                parts.append(
                    f"<issue_status><id>{identifier}</id><name>{_escape(name)}</name>"
                    f"<is_closed>{'true' if closed else 'false'}</is_closed>"
                    + ("<description/>" if description is None else
                       f"<description>{_escape(description)}</description>")
                    + "</issue_status>"
                )
            if _digest(tuple(values)) != expected_digest:
                raise IssueStatusXmlUnavailable("Approved issue statuses changed")
            parts.append("</issue_statuses>")
            body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise IssueStatusXmlUnavailable("XML body is too large")
        if _sqlite_file(database_path) != identity:
            raise IssueStatusXmlUnavailable("SQLite file changed during read")
        return body
    except IssueStatusXmlUnavailable:
        raise
    except (ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
            OverflowError, RuntimeError, TypeError, ValueError) as exc:
        raise IssueStatusXmlUnavailable("Issue status snapshot unavailable") from exc
