# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved simple custom-field index from guarded SQLite."""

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
MAX_FIELDS = 25
MAX_TEXT_BYTES = 4096
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
TEXT_COLUMNS = ("type", "name", "description", "field_format", "regexp", "default_value")
NUMERIC_COLUMNS = (
    "min_length", "max_length", "is_required", "is_for_all", "is_filter",
    "searchable", "multiple", "visible", "editable",
)
FIELD_COLUMNS = (
    "id", "type", "name", "description", "field_format", "regexp", "min_length",
    "max_length", "is_required", "is_for_all", "is_filter", "searchable", "multiple",
    "default_value", "visible", "editable",
)


class CustomFieldsRouteUnavailable(ValueError):
    """The current snapshot cannot safely replace the Rails response."""


def _digest(values: list[object]) -> str:
    encoded = bytearray()
    for value in values:
        if value is None:
            encoded.extend(b"N:")
        elif value is True:
            encoded.extend(b"T:")
        elif value is False:
            encoded.extend(b"F:")
        elif type(value) is int and -MAX_ID - 1 <= value <= MAX_ID:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif type(value) is str:
            raw = value.encode("utf-8")
            encoded.extend(f"S{len(raw)}:".encode("ascii"))
            encoded.extend(raw)
        else:
            raise CustomFieldsRouteUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise CustomFieldsRouteUnavailable("Custom field identifier is invalid")
    return value


def _text(value: object, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if (
        type(value) is not str or (required and not value)
        or len(value.encode("utf-8")) > MAX_TEXT_BYTES
    ):
        raise CustomFieldsRouteUnavailable("Custom field text is invalid")
    return value


def _integer(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not -MAX_ID - 1 <= value <= MAX_ID:
        raise CustomFieldsRouteUnavailable("Custom field integer is invalid")
    return value


def _boolean(value: object, *, predicate: bool) -> bool | None:
    if value is None:
        return False if predicate else None
    if type(value) is not int or value not in (0, 1):
        raise CustomFieldsRouteUnavailable("Custom field boolean is invalid")
    return bool(value)


def _check_text_lengths(db: sqlite3.Connection, ids: tuple[int, ...]) -> None:
    if not ids:
        return
    placeholders = ",".join("?" for _ in ids)
    sizes = ", ".join(
        f"length(CAST({column} AS BLOB)) AS {column}_bytes" for column in TEXT_COLUMNS
    )
    rows = db.execute(
        f"SELECT id, {sizes} FROM custom_fields WHERE id IN ({placeholders})", ids
    ).fetchall()
    if len(rows) != len(ids):
        raise CustomFieldsRouteUnavailable("Approved custom field set changed")
    for row in rows:
        for column in TEXT_COLUMNS:
            size = row[f"{column}_bytes"]
            if size is not None and (type(size) is not int or size > MAX_TEXT_BYTES):
                raise CustomFieldsRouteUnavailable("Custom field text exceeds the limit")


def _check_admin_shapes(db: sqlite3.Connection, admin_id: int) -> None:
    rows = db.execute(
        "SELECT typeof(type) AS type_type, length(CAST(type AS BLOB)) AS type_bytes, "
        "typeof(status) AS status_type, length(CAST(status AS BLOB)) AS status_bytes, "
        "typeof(admin) AS admin_type, length(CAST(admin AS BLOB)) AS admin_bytes "
        "FROM users WHERE id = ? LIMIT 2", (admin_id,),
    ).fetchall()
    if len(rows) != 1:
        raise CustomFieldsRouteUnavailable("Administrator changed")
    row = rows[0]
    if row["type_type"] != "text" or type(row["type_bytes"]) is not int or row["type_bytes"] > 32:
        raise CustomFieldsRouteUnavailable("Administrator type shape is invalid")
    for column in ("status", "admin"):
        size = row[f"{column}_bytes"]
        if row[f"{column}_type"] != "integer" or type(size) is not int or size > 20:
            raise CustomFieldsRouteUnavailable("Administrator scalar shape is invalid")


def _check_numeric_shapes(db: sqlite3.Connection, ids: tuple[int, ...]) -> None:
    if not ids:
        return
    placeholders = ",".join("?" for _ in ids)
    shapes = ", ".join(
        f"typeof({column}) AS {column}_type, "
        f"length(CAST({column} AS BLOB)) AS {column}_bytes"
        for column in NUMERIC_COLUMNS
    )
    rows = db.execute(
        f"SELECT id, {shapes} FROM custom_fields WHERE id IN ({placeholders})", ids,
    ).fetchall()
    if len(rows) != len(ids):
        raise CustomFieldsRouteUnavailable("Approved custom field set changed")
    for row in rows:
        for column in NUMERIC_COLUMNS:
            kind = row[f"{column}_type"]
            size = row[f"{column}_bytes"]
            if kind not in {"null", "integer"} or (
                kind == "null" and size is not None
            ) or (
                kind == "integer" and (type(size) is not int or size > 20)
            ):
                raise CustomFieldsRouteUnavailable("Custom field scalar shape is invalid")


def custom_fields_index_json(
    database_path: Path,
    expected_admin_id: int,
    expected_ids: tuple[int, ...],
    expected_count: int,
    expected_digest: str,
) -> bytes:
    """Verify one complete Rails-approved collection and render exact API JSON."""
    _id(expected_admin_id)
    if (
        type(expected_ids) is not tuple or len(expected_ids) > MAX_FIELDS
        or any(type(value) is not int or not 0 < value <= MAX_ID for value in expected_ids)
        or len(set(expected_ids)) != len(expected_ids)
        or type(expected_count) is not int or expected_count != len(expected_ids)
        or type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None
    ):
        raise CustomFieldsRouteUnavailable("Custom field approval is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise CustomFieldsRouteUnavailable("Custom field owner requires UTC")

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
                raise CustomFieldsRouteUnavailable("Custom field journal mode is unsupported")
            db.execute("BEGIN")

            settings = db.execute(
                "SELECT CASE WHEN typeof(value) = 'text' AND "
                "length(CAST(value AS BLOB)) <= 16 THEN value END AS value "
                "FROM settings WHERE name = 'rest_api_enabled' LIMIT 2"
            ).fetchall()
            if len(settings) != 1 or settings[0]["value"] != "1":
                raise CustomFieldsRouteUnavailable("REST API policy changed")
            _check_admin_shapes(db, expected_admin_id)
            admin = db.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ? LIMIT 2",
                (expected_admin_id,),
            ).fetchall()
            if (
                len(admin) != 1 or type(admin[0]["id"]) is not int
                or admin[0]["id"] != expected_admin_id
                or admin[0]["type"] != "User"
                or type(admin[0]["status"]) is not int or admin[0]["status"] != 1
                or type(admin[0]["admin"]) is not int or admin[0]["admin"] != 1
            ):
                raise CustomFieldsRouteUnavailable("Administrator changed")

            actual_ids = db.execute("SELECT id FROM custom_fields LIMIT ?", (MAX_FIELDS + 1,)).fetchall()
            if (
                len(actual_ids) != expected_count
                or len(actual_ids) > MAX_FIELDS
                or any(type(row["id"]) is not int for row in actual_ids)
                or {row["id"] for row in actual_ids} != set(expected_ids)
            ):
                raise CustomFieldsRouteUnavailable("Complete custom field set changed")
            _check_text_lengths(db, expected_ids)
            _check_numeric_shapes(db, expected_ids)
            if expected_ids:
                placeholders = ",".join("?" for _ in expected_ids)
                if db.execute(
                    f"SELECT 1 FROM custom_fields_roles WHERE custom_field_id IN "
                    f"({placeholders}) LIMIT 1", expected_ids
                ).fetchone():
                    raise CustomFieldsRouteUnavailable("Custom field role assignment changed")
                rows = db.execute(
                    f"SELECT {', '.join(FIELD_COLUMNS)} FROM custom_fields "
                    f"WHERE id IN ({placeholders})", expected_ids
                ).fetchall()
                if len(rows) != expected_count:
                    raise CustomFieldsRouteUnavailable("Approved custom field set changed")
                by_id = {row["id"]: row for row in rows}
                if len(by_id) != expected_count:
                    raise CustomFieldsRouteUnavailable("Custom field identifiers are ambiguous")
            else:
                by_id = {}

            fields: list[dict[str, object]] = []
            approved: list[object] = [expected_admin_id, expected_count]
            for identifier in expected_ids:
                row = by_id[identifier]
                if row["type"] != "UserCustomField" or row["field_format"] != "string":
                    raise CustomFieldsRouteUnavailable("Custom field type changed")
                name = _text(row["name"], required=True)
                description = _text(row["description"])
                regexp = _text(row["regexp"])
                default_value = _text(row["default_value"])
                min_length = _integer(row["min_length"])
                max_length = _integer(row["max_length"])
                is_required = _boolean(row["is_required"], predicate=True)
                is_for_all = _boolean(row["is_for_all"], predicate=True)
                is_filter = _boolean(row["is_filter"], predicate=True)
                searchable = _boolean(row["searchable"], predicate=False)
                multiple = _boolean(row["multiple"], predicate=True)
                visible = _boolean(row["visible"], predicate=True)
                editable = _boolean(row["editable"], predicate=True)
                fields.append({
                    "id": identifier,
                    "name": name,
                    "description": description,
                    "customized_type": "user",
                    "field_format": "string",
                    "regexp": regexp,
                    "min_length": min_length,
                    "max_length": max_length,
                    "is_required": is_required,
                    "is_for_all": is_for_all,
                    "is_filter": is_filter,
                    "searchable": searchable,
                    "multiple": multiple,
                    "default_value": default_value,
                    "visible": visible,
                    "editable": editable,
                })
                approved.extend((
                    identifier, name, description, "user", "string", regexp,
                    min_length, max_length, is_required, is_for_all, is_filter,
                    searchable, multiple, default_value, visible, editable,
                ))
            if _digest(approved) != expected_digest:
                raise CustomFieldsRouteUnavailable("Custom field approval changed")

            serialized = json.dumps(
                {"custom_fields": fields}, ensure_ascii=False, allow_nan=False,
                separators=(",", ":"),
            )
            for character, escape in (
                ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
            ):
                serialized = serialized.replace(character, escape)
            body = serialized.encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise CustomFieldsRouteUnavailable("Custom field JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise CustomFieldsRouteUnavailable("Custom field database changed during read")
        return body
    except CustomFieldsRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError, KeyError,
    ) as exc:
        raise CustomFieldsRouteUnavailable("Custom field database is unavailable") from exc
