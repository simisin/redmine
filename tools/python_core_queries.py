# SPDX-License-Identifier: GPL-2.0-or-later
"""Public saved query listings and a bounded subset of Rails issue filters."""

from __future__ import annotations

import re
import sqlite3

from python_core_projects import InvalidProjectQuery, ProjectNotFound, pagination
from python_tracker_xml_route import _text
from python_trackers_route import _id

QUERY_PATH = re.compile(r"/queries\.(json|xml)")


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


def _filters(value: str) -> dict[str, str]:
    if value == "--- {}\n":
        return {"status_id": "*"}
    result = {}
    lines = iter(_lines(value))
    line = next(lines, None)
    while line is not None:
        field = line.removesuffix(":")
        if (line != field + ":" or field in result
                or field not in {"status_id", "tracker_id", "priority_id", "author_id", "assigned_to_id"}):
            raise ValueError("Unsupported saved issue filter")
        line = next(lines, None)
        operator, values = None, None
        for _ in range(2):
            if line == "  :values:" and values is None:
                values = []
                line = next(lines, None)
                while line and line.startswith("  - "):
                    number = re.fullmatch(r"""  - (['"]?)([0-9]{0,18})\1""", line)
                    if not number or len(values) >= 100:
                        raise ValueError("Unsupported saved filter value")
                    values.append(number[2])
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
        if field == "status_id" and operator in {"o", "c", "*"}:
            result[field] = operator
        elif field == "assigned_to_id" and operator in {"*", "!*"}:
            result[field] = operator
        elif operator in {"=", "!"} and all(values):
            result[field] = operator + "|".join(values)
        else:
            raise ValueError("Unsupported saved filter combination")
    # A stored query without a status filter includes closed issues too.
    result.setdefault("status_id", "*")
    return result


def _sort_terms(value: str | None) -> str:
    if value in (None, "--- []\n"):
        return "id:desc"
    lines = _lines(value)
    if len(lines) % 2 or len(lines) > 6:
        raise ValueError("Unsupported saved sort")
    terms = []
    for field, direction in zip(lines[::2], lines[1::2]):
        if not re.fullmatch(r"- - [a-z_]+", field) or direction not in ("  - asc", "  - desc"):
            raise ValueError("Invalid saved sort")
        terms.append(field[4:] + ":" + direction[4:])
    return ",".join(terms)


def saved_issue_query(db: sqlite3.Connection, identifier: str, project_id: int | None) -> dict:
    if not re.fullmatch(r"[1-9][0-9]{0,18}", identifier) or int(identifier) > 2**63 - 1:
        raise InvalidProjectQuery
    row = db.execute("""
        SELECT filters, sort_criteria, group_by FROM queries
        WHERE type='IssueQuery' AND id=? AND visibility=2 AND (project_id IS NULL OR project_id=?)
    """, (int(identifier), project_id)).fetchone()
    if row is None:
        raise ProjectNotFound
    if row["group_by"]:
        raise ValueError("Grouped queries require Rails")
    return {**_filters(row["filters"]), "sort": _sort_terms(row["sort_criteria"])}
