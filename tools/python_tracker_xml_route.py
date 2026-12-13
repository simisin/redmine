# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved anonymous tracker XML response."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file
from python_trackers_route import CORE_FIELDS

MAX_ROWS = 256
MAX_TEXT_BYTES = 4096
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class TrackerXmlUnavailable(ValueError):
    """The approved tracker XML response cannot be reproduced safely."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise TrackerXmlUnavailable("Invalid tracker identifier")
    return value


def _text(value: object, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or required and not value:
        raise TrackerXmlUnavailable("Invalid tracker text")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as exc:
        raise TrackerXmlUnavailable("Invalid tracker encoding") from exc
    if len(encoded) > MAX_TEXT_BYTES or any(
        not (character in "\t\n\r" or " " <= character <= "\ud7ff"
             or "\ue000" <= character <= "\ufffd"
             or "\U00010000" <= character <= "\U0010ffff")
        or "\u0080" <= character <= "\u009f"
        for character in value
    ):
        raise TrackerXmlUnavailable("Unsupported XML character")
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
            raise TrackerXmlUnavailable("Invalid approval value")
    return hashlib.sha256(result).hexdigest()


def _escape_text(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_attribute(value: str) -> str:
    return (
        _escape_text(value)
        .replace('"', "&quot;")
        .replace("\n", "&#10;")
        .replace("\r", "&#13;")
    )


def tracker_xml(
    database_path: Path, *, expected_anonymous_id: int, expected_count: int,
    expected_digest: str,
) -> bytes:
    """Read one bounded SQLite snapshot and emit Builder 3.3.0 equivalent XML."""
    if type(expected_anonymous_id) is not int or not 0 < expected_anonymous_id <= 2**63 - 1:
        raise TrackerXmlUnavailable("Invalid anonymous identity")
    if type(expected_count) is not int or not 0 <= expected_count <= MAX_ROWS:
        raise TrackerXmlUnavailable("Invalid tracker count")
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise TrackerXmlUnavailable("Invalid approval digest")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise TrackerXmlUnavailable("UTC is required")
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
                raise TrackerXmlUnavailable("Unsupported SQLite journal mode")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('rest_api_enabled', 'login_required') ORDER BY name, id LIMIT 3"
            ).fetchall()
            if [(row["name"], row["value"]) for row in settings] != [
                ("login_required", "0"), ("rest_api_enabled", "1"),
            ]:
                raise TrackerXmlUnavailable("API or login setting changed")
            anonymous = database.execute(
                "SELECT id, type, status, lastname FROM users WHERE id = ?",
                (expected_anonymous_id,),
            ).fetchone()
            if anonymous is None or (
                anonymous["id"] != expected_anonymous_id
                or anonymous["type"] != "AnonymousUser"
                or anonymous["status"] != 0 or anonymous["lastname"] != "Anonymous"
            ):
                raise TrackerXmlUnavailable("Anonymous identity changed")
            rows = database.execute(
                "SELECT t.id, t.position, t.default_status_id, t.fields_bits, "
                "length(CAST(t.name AS BLOB)) AS name_bytes, "
                "substr(t.name, 1, ?) AS name, "
                "length(CAST(t.description AS BLOB)) AS description_bytes, "
                "substr(t.description, 1, ?) AS description, "
                "s.id AS status_id, "
                "length(CAST(s.name AS BLOB)) AS status_name_bytes, "
                "substr(s.name, 1, ?) AS status_name "
                "FROM trackers AS t LEFT JOIN issue_statuses AS s "
                "ON s.id = t.default_status_id "
                "ORDER BY t.position LIMIT ?",
                (MAX_TEXT_BYTES + 1,) * 3 + (MAX_ROWS + 1,),
            ).fetchall()
            if len(rows) != expected_count or len(rows) > MAX_ROWS:
                raise TrackerXmlUnavailable("Tracker count changed")
            values: list[object] = [
                "tracker-xml-v1", expected_anonymous_id,
                "login_required=0", "rest_api_enabled=1", len(rows),
            ]
            parts = ['<?xml version="1.0" encoding="UTF-8"?><trackers type="array">']
            previous_position = -1
            for row in rows:
                identifier = _id(row["id"])
                position = row["position"]
                if (
                    type(position) is not int or not 0 <= position <= 2**63 - 1
                    or position <= previous_position
                ):
                    raise TrackerXmlUnavailable("Invalid tracker position")
                previous_position = position
                for text_name, size_name in (
                    ("name", "name_bytes"),
                    ("description", "description_bytes"),
                    ("status_name", "status_name_bytes"),
                ):
                    value, size = row[text_name], row[size_name]
                    if value is None:
                        if size is not None:
                            raise TrackerXmlUnavailable("Invalid tracker text length")
                    else:
                        if not isinstance(value, str) or type(size) is not int or size > MAX_TEXT_BYTES:
                            raise TrackerXmlUnavailable("Invalid tracker text length")
                        if len(value.encode("utf-8")) != size:
                            raise TrackerXmlUnavailable("Tracker text was truncated")
                name = _text(row["name"], required=True)
                description = _text(row["description"])
                raw_bits = row["fields_bits"]
                bits = 0 if raw_bits is None else raw_bits
                if type(bits) is not int or not 0 <= bits < 1 << len(CORE_FIELDS):
                    raise TrackerXmlUnavailable("Unsupported core-field bitmask")
                fields = tuple(
                    field for bit, field in enumerate(CORE_FIELDS) if not bits & (1 << bit)
                )
                status_fk = row["default_status_id"]
                status_id = row["status_id"]
                if status_fk is not None and _id(status_fk) != status_id:
                    raise TrackerXmlUnavailable("Missing linked default status")
                if status_fk is None and status_id is not None:
                    raise TrackerXmlUnavailable("Unexpected default status")
                status_name = _text(row["status_name"], required=True) if status_id else None
                values.extend((
                    identifier, position, name, description, raw_bits,
                    status_fk, status_id, status_name, len(fields), *fields,
                ))
                parts.append(
                    f"<tracker><id>{identifier}</id><name>{_escape_text(name)}</name>"
                )
                if status_id is not None:
                    parts.append(
                        f'<default_status id="{status_id}" '
                        f'name="{_escape_attribute(status_name)}"/>'
                    )
                parts.append(
                    "<description/>" if description is None else
                    f"<description>{_escape_text(description)}</description>"
                )
                parts.append('<enabled_standard_fields type="array">')
                parts.extend(f"<field>{field}</field>" for field in fields)
                parts.append("</enabled_standard_fields></tracker>")
            if _digest(tuple(values)) != expected_digest:
                raise TrackerXmlUnavailable("Approved trackers changed")
            parts.append("</trackers>")
            body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise TrackerXmlUnavailable("Tracker XML body is too large")
        if _sqlite_file(database_path) != identity:
            raise TrackerXmlUnavailable("SQLite file changed during read")
        return body
    except TrackerXmlUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise TrackerXmlUnavailable("Tracker snapshot unavailable") from exc
