# SPDX-License-Identifier: GPL-2.0-or-later
"""Public saved query listings and a bounded subset of Rails issue filters."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

from python_core_projects import InvalidProjectQuery, ProjectNotFound, pagination
from python_tracker_xml_route import _text
from python_trackers_route import _id

QUERY_PATH = re.compile(r"/queries\.(json|xml)")
CUSTOM_FIELD = re.compile(r"cf_([1-9][0-9]{0,17})")
ID_FILTERS = {"status_id", "tracker_id", "priority_id", "author_id", "assigned_to_id"}


@dataclass
class SavedIssueQuery:
    params: dict[str, str]
    custom_filters: dict[str, tuple[str, list[str]]]
    group_by: str | None


def query_page(db: sqlite3.Connection, params: dict, projects: set[int], nometa: bool) -> tuple[list, dict]:
    offset, limit = pagination(params)
    marks = ",".join("?" for _ in projects) or "NULL"
    where = f" FROM queries WHERE type=? AND visibility=2 AND (project_id IS NULL OR project_id IN ({marks}))"
    args = (params.get("type", "IssueQuery"), *projects)
    metadata = {}
    if not (nometa or params.get("nometa", "").strip()):
        total = db.execute("SELECT count(*)" + where, args).fetchone()[0]
        metadata = {"total_count": total, "offset": offset, "limit": limit}
    rows = db.execute("SELECT id, name, project_id" + where + " ORDER BY name, id LIMIT ? OFFSET ?",
                      (*args, limit, offset))
    items = [{"id": _id(r["id"]), "name": _text(r["name"], required=True), "is_public": True,
              "project_id": _id(r["project_id"]) if r["project_id"] is not None else None} for r in rows]
    return items, metadata


def _lines(value: str) -> list[str]:
    # Accept only the literal forms written by Redmine, without loading Ruby YAML objects.
    lines = [line.rstrip(" ") for line in _text(value, required=True).split("\n")]
    if lines[-1] == "":
        lines.pop()
    if len(lines) < 2 or lines[0] != "---":
        raise ValueError("Unsupported saved query encoding")
    return lines[1:]


def _scalar(raw: str) -> str:
    """Read one literal string from a Redmine filter value list."""
    if raw.startswith('"'):
        return _text(json.loads(raw), required=False)
    if re.fullmatch(r"'(?:[^']|'')*'", raw):
        return raw[1:-1].replace("''", "'")
    if re.fullmatch(r"[\w][\w ./@+'()-]*", raw):
        return raw
    raise ValueError("Unsupported saved filter scalar")


def _filters(value: str) -> tuple[dict[str, str], dict[str, tuple[str, list[str]]]]:
    if value == "--- {}\n":
        return {"status_id": "*"}, {}
    result = {}
    custom = {}
    lines = iter(_lines(value))
    line = next(lines, None)
    while line is not None:
        field = line.removesuffix(":")
        if line != field + ":" or field in result or field in custom:
            raise ValueError("Malformed or duplicate saved issue filter")
        is_custom = CUSTOM_FIELD.fullmatch(field) is not None
        if is_custom and len(custom) >= 16:
            raise ValueError("Too many custom filters")
        if not is_custom and field not in ID_FILTERS:
            raise ValueError("Unsupported saved issue filter")
        line = next(lines, None)
        operator, values = None, None
        for _ in range(2):
            if line == "  :values:" and values is None:
                values = []
                line = next(lines, None)
                while line and line.startswith("  - "):
                    scalar = _scalar(line[4:])
                    if len(values) >= 100 or not is_custom and not re.fullmatch(r"[0-9]{0,18}", scalar):
                        raise ValueError("Unsupported saved filter value")
                    values.append(scalar)
                    line = next(lines, None)
            elif line and operator is None:
                match = re.fullmatch(r"""  :operator: (['"]?)([oc=!*]|!\*)\1""", line)
                if not match:
                    raise ValueError("Unsupported saved filter operator")
                operator = match[2]
                line = next(lines, None)
            else:
                raise ValueError("Incomplete saved filter")
        if not values:
            raise ValueError("Missing saved filter values")
        if is_custom:
            if operator not in {"=", "!", "*", "!*"} or (operator in {"=", "!"} and not all(values)):
                raise ValueError("Unsupported custom field operator")
            custom[field] = (operator, values)
        elif field == "status_id" and operator in {"o", "c", "*"}:
            result[field] = operator
        elif field == "assigned_to_id" and operator in {"*", "!*"}:
            result[field] = operator
        elif operator in {"=", "!"} and all(values):
            result[field] = operator + "|".join(values)
        else:
            raise ValueError("Unsupported saved filter combination")
    # A stored query without a status filter includes closed issues too.
    result.setdefault("status_id", "*")
    return result, custom


def _sort_terms(value: str | None) -> str:
    if value in (None, "--- []\n"):
        return "id:desc"
    lines = _lines(value)
    if len(lines) % 2 or len(lines) > 6:
        raise ValueError("Unsupported saved sort")
    terms = []
    for field, direction in zip(lines[::2], lines[1::2]):
        if not re.fullmatch(r"- - (?:[a-z_]+|cf_[1-9][0-9]{0,17})", field) or direction not in ("  - asc", "  - desc"):
            raise ValueError("Invalid saved sort")
        terms.append(field[4:] + ":" + direction[4:])
    return ",".join(terms)


def saved_issue_query(db: sqlite3.Connection, identifier: str, project_id: int | None) -> SavedIssueQuery:
    if not re.fullmatch(r"[1-9][0-9]{0,18}", identifier) or int(identifier) > 2**63 - 1:
        raise InvalidProjectQuery
    row = db.execute("""
        SELECT filters, sort_criteria, group_by FROM queries
        WHERE type='IssueQuery' AND id=? AND visibility=2 AND (project_id IS NULL OR project_id=?)
    """, (int(identifier), project_id)).fetchone()
    if row is None:
        raise ProjectNotFound
    params, custom = _filters(row["filters"])
    params["sort"] = _sort_terms(row["sort_criteria"])
    return SavedIssueQuery(params, custom, _text(row["group_by"]) or None)


def _field(db: sqlite3.Connection, name: str, project_id: int | None) -> sqlite3.Row:
    match = CUSTOM_FIELD.fullmatch(name)
    if not match:
        raise ValueError("Unsupported grouping column")
    field = db.execute("""
        SELECT f.id, f.field_format, f.is_filter, f.multiple
        FROM custom_fields f WHERE f.type='IssueCustomField' AND f.id=? AND f.visible=1
          AND (? IS NULL OR f.is_for_all=1 OR EXISTS (
            SELECT 1 FROM custom_fields_projects cp JOIN projects child ON child.id=cp.project_id
            JOIN projects parent ON parent.id=? WHERE cp.custom_field_id=f.id
              AND child.lft>=parent.lft AND child.rgt<=parent.rgt))
    """, (int(match[1]), project_id, project_id)).fetchone()
    if field is None:
        raise ValueError("Unavailable saved query field")
    return field


# Keep rows with no value distinct from issues where the field does not apply.
FIELD_SCOPE = """
    WHERE f.id=? AND EXISTS (SELECT 1 FROM custom_fields_trackers ct
        WHERE ct.custom_field_id=f.id AND ct.tracker_id=i.tracker_id)
      AND (f.is_for_all=1 OR EXISTS (SELECT 1 FROM custom_fields_projects cp
        WHERE cp.custom_field_id=f.id AND cp.project_id=i.project_id))
"""
FIELD_VALUES = """
    FROM custom_fields f LEFT JOIN custom_values v ON v.customized_type='Issue'
      AND v.customized_id=i.id AND v.custom_field_id=f.id
""" + FIELD_SCOPE
GROUP_VALUE = """COALESCE((SELECT v.value FROM custom_values v WHERE v.customized_type='Issue'
    AND v.customized_id=i.id AND v.custom_field_id=? ORDER BY v.id DESC LIMIT 1), '')"""


def apply_custom_fields(db: sqlite3.Connection, saved: SavedIssueQuery, project_id: int | None,
                        clauses: list, args: list) -> int | None:
    for name, (operator, values) in saved.custom_filters.items():
        field = _field(db, name, project_id)
        if field["is_filter"] != 1 or field["field_format"] not in ("list", "string", "bool"):
            raise ValueError("Unsupported custom field filter")
        args.append(field["id"])
        if operator == "*":
            condition = "v.value IS NOT NULL AND v.value<>''"
        elif operator == "!*":
            condition = "v.value IS NULL OR v.value=''"
        else:
            condition = "v.value IN (" + ",".join("?" for _ in values) + ")"
            args.extend(values)
        # Exclude an issue if any of its values matches an excluded value.
        prefix = "NOT " if operator == "!" else ""
        clauses.append(f"{prefix}EXISTS (SELECT 1 {FIELD_VALUES} AND ({condition}))")
    if not saved.group_by or not CUSTOM_FIELD.fullmatch(saved.group_by):
        return None
    field = _field(db, saved.group_by, project_id)
    if field["multiple"] != 0 or field["field_format"] not in ("list", "bool", "date"):
        raise ValueError("Unsupported custom field group")
    # Rails excludes inapplicable issues even when the group has a blank bucket.
    clauses.append(f"EXISTS (SELECT 1 FROM custom_fields f {FIELD_SCOPE})")
    args.append(field["id"])
    return field["id"]
