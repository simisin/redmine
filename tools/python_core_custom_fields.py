# SPDX-License-Identifier: GPL-2.0-or-later
"""Administrator reads of Redmine's custom field definitions."""

from __future__ import annotations

import base64
import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

from python_catalog import MAX_ROWS, MAX_VALUES, LoginRequired, _boolean, _identity, document
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_projects import ProjectUnavailable, resource_snapshot
from python_tracker_xml_route import _text
from python_trackers_route import _id

FIELD_PATH = re.compile(r"/custom_fields\.(?P<format>json|xml)")
TYPES = {
    "IssueCustomField": "issue", "TimeEntryCustomField": "time_entry", "ProjectCustomField": "project",
    "VersionCustomField": "version", "UserCustomField": "user", "GroupCustomField": "group",
    "TimeEntryActivityCustomField": "time_entry_activity", "IssuePriorityCustomField": "issue_priority",
    "DocumentCategoryCustomField": "document_category", "DocumentCustomField": "document",
}
ROLE_TYPES = {"issue", "time_entry", "project", "version"}
FORMATS = {"string", "text", "link", "int", "float", "date", "list", "bool", "enumeration",
           "user", "version", "attachment", "progressbar"}


def _psych_escape(match: re.Match[str]) -> str:
    escape = match[1]
    if escape == "\\":
        return match[0]
    if escape[0] in ("U", "x"):
        code = int(escape[1:], 16)
        if code > 0x10ffff:
            raise ValueError("Invalid Unicode escape")
        return json.dumps(chr(code))[1:-1]
    return {"L": "\u2028", "P": "\u2029", "_": "\u00a0", " ": " "}[escape]


def _literal(raw: str) -> str:
    """Read a single Psych string without interpreting YAML objects or references."""
    if raw.startswith('"'):
        # Psych emits eight-digit escapes for non-BMP characters. Keep literal backslashes paired.
        raw = json.loads(re.sub(r"\\(\\|U[\da-fA-F]{8}|x[\da-fA-F]{2}|[LP_ ])", _psych_escape, raw))
    elif re.fullmatch(r"'(?:[^']|'')*'", raw):
        raw = re.sub(r"([\u2028\u2029])  ", r"\1", raw[1:-1].replace("''", "'"))
    elif not raw or raw[0] in "'!&*{}[]|>#%" or ": " in raw or " #" in raw:
        raise ValueError("Unsupported field scalar")
    return _text(raw, required=True)


def _list_values(raw: str | None) -> list[str]:
    if raw in (None, "", "--- []\n"):
        return []
    lines = _text(raw, required=True).split("\n")
    if lines.pop(0).rstrip() != "---":
        raise ValueError("Unsupported field list")
    if lines and not lines[-1]:
        lines.pop()
    values = []
    i = 0
    while i < len(lines):
        if not lines[i].startswith("- "):
            raise ValueError("Malformed list entry")
        value = lines[i][2:]
        i += 1
        start = i
        while i < len(lines) and lines[i].startswith("  "):
            i += 1
        continuation = [line[2:] for line in lines[start:i]]
        if re.fullmatch(r"!!?binary \|[-+]?", value):
            data = base64.b64decode("".join(continuation), validate=True)
            values.append(_text(data.decode("utf-8"), required=True))
        else:
            values.append(_literal(" ".join([value, *continuation])))
    return values


def _settings(raw: str | None) -> dict:
    """Read flat format_store settings and the optional version status sequence."""
    if raw in (None, "", "--- {}\n"):
        return {}
    lines = _text(raw, required=True).splitlines()
    if lines[0].rstrip() != "---":
        raise ValueError("Unsupported field settings")
    settings = {}
    key = None
    for line in lines[1:]:
        if line.startswith("- ") and key and isinstance(settings[key], list):
            settings[key].append(_literal(line[2:]))
            continue
        match = re.fullmatch(r":?([a-z_]+):(?: (.*))?", line)
        if not match or match[1] in settings:
            raise ValueError("Malformed field setting")
        key, value = match.groups()
        settings[key] = [] if value in (None, "", "[]", "''", '""') else _literal(value)
    return settings


def _definition(row: sqlite3.Row) -> dict:
    item = _identity(row)
    item["description"] = _text(row["description"])
    kind = row["type"]
    if kind not in (None, "", "CustomField"):
        if kind not in TYPES:
            raise ValueError("Unknown custom field type")
        item["customized_type"] = TYPES[kind]
    if row["field_format"] not in FORMATS:
        raise ValueError("Unknown field format")
    item.update(field_format=row["field_format"], regexp=_text(row["regexp"]))
    for key in ("min_length", "max_length"):
        if row[key] is not None and type(row[key]) is not int:
            raise ValueError("Invalid field length")
        item[key] = row[key]
    for key in ("is_required", "is_for_all", "is_filter", "searchable", "multiple"):
        item[key] = _boolean(row[key]) if row[key] is not None else (None if key == "searchable" else False)
    item["default_value"] = _text(row["default_value"])
    if item["field_format"] == "date":
        mode = _settings(row["format_store"]).get("default_value_mode") or "fixed_date"
        if mode not in ("fixed_date", "date_offset"):
            raise ValueError("Unknown date default mode")
        item["default_value_mode"] = mode
    for key in ("visible", "editable"):
        item[key] = row[key] is not None and _boolean(row[key])
    return item


def _versions(db: sqlite3.Connection) -> list[sqlite3.Row]:
    # Version.visible still requires issue tracking for administrators.
    rows = db.execute("""
        SELECT v.id,v.name,v.status FROM versions v JOIN projects p ON p.id=v.project_id
        WHERE v.sharing='system' AND p.status IN (1,5)
          AND EXISTS (SELECT 1 FROM enabled_modules m WHERE m.project_id=p.id AND m.name='issue_tracking')
        ORDER BY v.effective_date IS NULL,v.effective_date,v.name,v.id LIMIT ?
    """, (MAX_VALUES + 1,)).fetchall()
    if len(rows) > MAX_VALUES:
        raise ValueError("Too many shared versions")
    return rows


def _options(db: sqlite3.Connection, rows: list[sqlite3.Row], items: dict, uid: int, language: bytes) -> int:
    enumerations = defaultdict(list)
    if any(row["field_format"] == "enumeration" for row in rows):
        for index, row in enumerate(db.execute("""
            SELECT e.custom_field_id,e.id,e.name FROM custom_field_enumerations e
            JOIN custom_fields f ON f.id=e.custom_field_id
            WHERE f.field_format='enumeration' AND e.active=1
            ORDER BY e.custom_field_id,e.position,e.id LIMIT ?
        """, (MAX_VALUES + 1,))):
            if index >= MAX_VALUES:
                raise ValueError("Too many enumeration choices")
            enumerations[row["custom_field_id"]].append(_option(row))
    versions = None
    booleans = None
    remaining = MAX_VALUES
    for row in rows:
        item = items[row["id"]]
        fmt = item["field_format"]
        if fmt == "list":
            options = [{"value": value, "label": value} for value in _list_values(row["possible_values"])]
        elif fmt == "bool":
            if booleans is None:
                settings = caller_language(db, uid, language_settings(db))
                locale = anonymous_locale(settings, language)
                booleans = [{"value": "1", "label": label(locale, "general_text_Yes")},
                            {"value": "0", "label": label(locale, "general_text_No")}]
            options = booleans
        elif fmt == "enumeration":
            options = enumerations[row["id"]]
        elif fmt == "version":
            if versions is None:
                versions = _versions(db)
            statuses = _settings(row["format_store"]).get("version_status")
            if statuses and not isinstance(statuses, list):
                raise ValueError("Unsupported version status list")
            options = [_option(v) for v in versions if not statuses or v["status"] in statuses]
        else:
            continue
        remaining -= len(options)
        if remaining < 0:
            raise ValueError("Too many custom field choices")
        if options:
            item["possible_values"] = options
    return remaining


def _option(row: sqlite3.Row) -> dict:
    return {"value": str(_id(row["id"])), "label": _text(row["name"], required=True)}


def _associations(db: sqlite3.Connection, items: dict, remaining: int) -> None:
    for table, foreign, kinds in (("projects", "project_id", {"issue"}), ("trackers", "tracker_id", {"issue"}),
                                  ("roles", "role_id", ROLE_TYPES)):
        ids = [uid for uid, item in items.items() if item.get("customized_type") in kinds]
        if not ids:
            continue
        for uid in ids:
            items[uid][table] = []
        marks = ",".join("?" for _ in ids)
        for row in db.execute(
            f"SELECT j.custom_field_id,t.id,t.name FROM custom_fields_{table} j JOIN {table} t ON t.id=j.{foreign} "
            f"WHERE j.custom_field_id IN ({marks}) ORDER BY j.custom_field_id,t.id LIMIT ?", (*ids, remaining + 1),
        ):
            remaining -= 1
            if remaining < 0:
                raise ValueError("Too many custom field associations")
            items[row["custom_field_id"]][table].append(_identity(row))


def read_custom_fields(path: Path, extension: str, credential: tuple[bytes, bytes] | None, language: bytes) -> bytes:
    with resource_snapshot(path, credential) as (db, caller):
        if caller is None:
            raise LoginRequired
        if not caller.admin:
            raise ProjectUnavailable
        rows = db.execute("""
            SELECT id,type,name,description,field_format,regexp,min_length,max_length,is_required,is_for_all,
                   is_filter,searchable,multiple,default_value,format_store,visible,editable,possible_values
            FROM custom_fields ORDER BY id LIMIT ?
        """, (MAX_ROWS + 1,)).fetchall()
        if len(rows) > MAX_ROWS:
            raise ValueError("Too many custom fields")
        items = {row["id"]: _definition(row) for row in rows}
        remaining = _options(db, rows, items, caller.user["id"], language)
        _associations(db, items, remaining)
        return document("custom_fields", list(items.values()), extension)
