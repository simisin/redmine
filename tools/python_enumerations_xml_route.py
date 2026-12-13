# SPDX-License-Identifier: GPL-2.0-or-later
"""Render approved document-category and time-entry-activity XML lists."""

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
PREFIX = b"redmine.enumeration.xml.approval.v1\x00"


class EnumerationXmlUnavailable(ValueError):
    """The approved Rails XML cannot be reproduced safely."""


def enumeration_xml_digest(values: list[object]) -> str:
    """Hash the canonical typed, length-prefixed approval scalar list."""
    if not isinstance(values, list) or not 8 <= len(values) <= 2312:
        raise EnumerationXmlUnavailable("Invalid approval scalar count")
    framed = bytearray(PREFIX)
    framed.extend(len(values).to_bytes(2, "big"))
    for value in values:
        if value is None:
            kind, payload = b"N", b""
        elif type(value) is bool:
            kind, payload = b"B", b"\x01" if value else b"\x00"
        elif type(value) is int and value >= 0:
            kind, payload = b"I", str(value).encode("ascii")
        elif type(value) is str:
            kind, payload = b"S", value.encode("utf-8")
        else:
            raise EnumerationXmlUnavailable("Invalid approval scalar")
        if len(payload) > 2**32 - 1:
            raise EnumerationXmlUnavailable("Approval scalar is too large")
        framed.extend(kind)
        framed.extend(len(payload).to_bytes(4, "big"))
        framed.extend(payload)
    return hashlib.sha256(framed).hexdigest()


def _name(value: object, byte_count: object) -> str:
    if not isinstance(value, str) or not value or type(byte_count) is not int:
        raise EnumerationXmlUnavailable("Invalid enumeration name")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as exc:
        raise EnumerationXmlUnavailable("Invalid enumeration encoding") from exc
    if (
        len(encoded) != byte_count or not 0 < byte_count <= MAX_NAME_BYTES
        or not value.strip()
        or any(
            not (character in "\t\n\r" or " " <= character <= "\ud7ff"
                 or "\ue000" <= character <= "\ufffd"
                 or "\U00010000" <= character <= "\U0010ffff")
            or "\u0080" <= character <= "\u009f"
            for character in value
        )
    ):
        raise EnumerationXmlUnavailable("Unsupported enumeration XML text")
    return value


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _render(
    database_path: Path, *, expected_anonymous_id: int,
    expected_count: int, expected_digest: str, domain: str,
    model: str, custom_field_model: str, root: str, child: str,
) -> bytes:
    if type(expected_anonymous_id) is not int or not 0 < expected_anonymous_id <= 2**63 - 1:
        raise EnumerationXmlUnavailable("Invalid anonymous identity")
    if type(expected_count) is not int or not 0 <= expected_count <= MAX_ROWS:
        raise EnumerationXmlUnavailable("Invalid approved count")
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise EnumerationXmlUnavailable("Invalid approval digest")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise EnumerationXmlUnavailable("UTC is required")
    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + READ_SECONDS
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True, timeout=READ_SECONDS,
        )) as database:
            database.execute("PRAGMA query_only = ON")
            database.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            database.row_factory = sqlite3.Row
            if database.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise EnumerationXmlUnavailable("Unsupported SQLite journal mode")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('rest_api_enabled', 'login_required') ORDER BY name, id LIMIT 3"
            ).fetchall()
            if [(row["name"], row["value"]) for row in settings] != [
                ("login_required", "0"), ("rest_api_enabled", "1"),
            ]:
                raise EnumerationXmlUnavailable("API or login setting changed")
            anonymous = database.execute(
                "SELECT id, type, status, lastname FROM users WHERE id = ?",
                (expected_anonymous_id,),
            ).fetchone()
            if anonymous is None or (
                anonymous["id"] != expected_anonymous_id
                or anonymous["type"] != "AnonymousUser"
                or anonymous["status"] != 0 or anonymous["lastname"] != "Anonymous"
            ):
                raise EnumerationXmlUnavailable("Anonymous identity changed")
            if database.execute(
                "SELECT 1 FROM custom_fields WHERE type = ? LIMIT 1",
                (custom_field_model,),
            ).fetchone():
                raise EnumerationXmlUnavailable("Enumeration custom fields require Rails")
            rows = database.execute(
                "SELECT id, position, type, project_id, parent_id, "
                "length(CAST(name AS BLOB)) AS name_bytes, "
                "substr(name, 1, ?) AS name, is_default, active "
                "FROM enumerations WHERE type = ? AND project_id IS NULL "
                "ORDER BY position LIMIT ?",
                (MAX_NAME_BYTES + 2, model, MAX_ROWS + 1),
            ).fetchall()
            if len(rows) != expected_count or len(rows) > MAX_ROWS:
                raise EnumerationXmlUnavailable("Approved row count changed")
            values: list[object] = [
                domain, expected_anonymous_id, "login_required=0", "rest_api_enabled=1",
                root, child, len(rows), 0,
            ]
            parts = [f'<?xml version="1.0" encoding="UTF-8"?><{root} type="array">']
            previous_position = -1
            for row in rows:
                identifier, position = row["id"], row["position"]
                if (
                    type(identifier) is not int or not 0 < identifier <= 2**63 - 1
                    or type(position) is not int or not 0 <= position <= 2**63 - 1
                    or position <= previous_position
                    or row["type"] != model or row["project_id"] is not None
                    or row["parent_id"] is not None
                    or type(row["is_default"]) is not int or row["is_default"] not in (0, 1)
                    or type(row["active"]) is not int or row["active"] not in (0, 1)
                ):
                    raise EnumerationXmlUnavailable("Invalid enumeration scalar")
                previous_position = position
                name = _name(row["name"], row["name_bytes"])
                default, active = bool(row["is_default"]), bool(row["active"])
                values.extend((identifier, position, model, None, None, name,
                               default, active, 0))
                parts.append(
                    f"<{child}><id>{identifier}</id><name>{_escape(name)}</name>"
                    f"<is_default>{'true' if default else 'false'}</is_default>"
                    f"<active>{'true' if active else 'false'}</active></{child}>"
                )
            if len(values) != 8 + 9 * len(rows) or enumeration_xml_digest(values) != expected_digest:
                raise EnumerationXmlUnavailable("Approved enumeration changed")
            parts.append(f"</{root}>")
            body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise EnumerationXmlUnavailable("XML body is too large")
        if _sqlite_file(database_path) != identity:
            raise EnumerationXmlUnavailable("SQLite file changed during read")
        return body
    except EnumerationXmlUnavailable:
        raise
    except (ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
            OverflowError, RuntimeError, TypeError, ValueError) as exc:
        raise EnumerationXmlUnavailable("Enumeration snapshot unavailable") from exc


def document_categories_xml(
    database_path: Path, *, expected_anonymous_id: int,
    expected_count: int, expected_digest: str,
) -> bytes:
    """Render a guarded anonymous document-category XML list."""
    return _render(
        database_path, expected_anonymous_id=expected_anonymous_id,
        expected_count=expected_count, expected_digest=expected_digest,
        domain="document-category-xml-v1", model="DocumentCategory",
        custom_field_model="DocumentCategoryCustomField",
        root="document_categories", child="document_category",
    )


def time_entry_activities_xml(
    database_path: Path, *, expected_anonymous_id: int,
    expected_count: int, expected_digest: str,
) -> bytes:
    """Render a guarded anonymous time-entry-activity XML list."""
    return _render(
        database_path, expected_anonymous_id=expected_anonymous_id,
        expected_count=expected_count, expected_digest=expected_digest,
        domain="time-entry-activity-xml-v1", model="TimeEntryActivity",
        custom_field_model="TimeEntryActivityCustomField",
        root="time_entry_activities", child="time_entry_activity",
    )
