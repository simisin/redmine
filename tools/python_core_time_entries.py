# SPDX-License-Identifier: GPL-2.0-or-later
"""Anonymous time entry reads on a Redmine SQLite snapshot."""

from __future__ import annotations

import math
import re
import sqlite3
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from python_catalog import LoginRequired, document, public_snapshot
from python_core_issues import project_access, project_scope
from python_core_locale import anonymous_name
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, add_custom_fields, assignees, pagination, query_parameters, timestamp,
)
from python_core_ranges import range_condition, short_filter
from python_core_text import text_expression, text_match
from python_tracker_xml_route import _text
from python_trackers_route import _id
from python_versions_route import _date

TIME_PATH = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/time_entries|/time_entries(?:/(?P<id>[0-9]{1,19}))?)"
    r"\.(?P<format>json|xml)"
)
FILTERS = {"user_id", "author_id", "activity_id", "issue_id", "spent_on", "hours", "comments"}
PARAMS = FILTERS | {"project_id", "subproject_id", "sort", "page", "offset", "limit", "nometa"}
SORTS = {
    "project": ("p.name",), "spent_on": ("t.spent_on", "t.created_on"), "created_on": ("t.created_on",),
    "hours": ("t.hours",), "activity": ("a.position",),
}
BASE = """
    FROM time_entries t JOIN projects p ON p.id=t.project_id
    JOIN users u ON u.id=t.user_id AND u.type IN ('User','AnonymousUser')
    LEFT JOIN enumerations a ON a.id=t.activity_id AND a.type='TimeEntryActivity'
    LEFT JOIN issues i ON i.id=t.issue_id
"""
COLUMNS = """
    SELECT t.id, t.project_id, p.name AS project_name, i.id AS issue_id, t.user_id,
           t.activity_id, a.name AS activity_name, t.hours, t.comments,
           t.spent_on, t.created_on, t.updated_on
"""


def _order(value: str) -> str:
    terms = value.split(",")
    if len(terms) > 3:
        raise InvalidProjectQuery
    columns = []
    for term in terms:
        field, sep, direction = term.partition(":")
        if field not in SORTS or (sep and direction not in ("asc", "desc")):
            raise InvalidProjectQuery
        suffix = " DESC" if direction == "desc" else " ASC"
        columns.extend(column + suffix for column in SORTS[field])
    return ", ".join([*columns, "t.id ASC"])


def _condition(field: str, raw: str, args: list) -> str:
    if field == "comments":
        return text_match("t.comments", *text_expression(raw, "text"), args)
    if field in ("spent_on", "hours"):
        kind = "date_past" if field == "spent_on" else "hour"
        return range_condition(kind, "t." + field, *short_filter(kind, raw), args, date.today())
    if field == "issue_id" and raw.startswith("~"):
        if not re.fullmatch(r"~[1-9][0-9]{0,17}", raw):
            raise InvalidProjectQuery
        args.append(int(raw[1:]))
        return ("EXISTS (SELECT 1 FROM issues root WHERE root.id=? AND i.root_id=root.root_id "
                "AND i.lft>=root.lft AND i.rgt<=root.rgt)")
    op, values = short_filter("list", raw)
    if op in ("*", "!*") and field != "activity_id" and values == [""]:
        return "t." + field + (" IS NULL" if op == "!*" else " IS NOT NULL")
    if op not in ("=", "!") or field == "issue_id" and (op != "=" or len(values) != 1):
        raise InvalidProjectQuery
    if not all(re.fullmatch(r"[1-9][0-9]{0,17}", value) for value in values):
        raise InvalidProjectQuery
    ids = list(map(int, values))
    marks = ",".join("?" for _ in ids)
    args.extend(ids)
    if field == "activity_id":
        args.extend(ids)
        if op == "!":
            return f"(a.id NOT IN ({marks}) AND (a.parent_id IS NULL OR a.parent_id NOT IN ({marks})))"
        return f"(a.id IN ({marks}) OR a.parent_id IN ({marks}))"
    if op == "!":
        return f"(t.{field} IS NULL OR t.{field} NOT IN ({marks}))"
    return f"t.{field} IN ({marks})"


def _entry(row: sqlite3.Row, people: dict) -> dict:
    hours = row["hours"]
    if not isinstance(hours, (int, float)) or not math.isfinite(hours) or abs(hours) > 1e12:
        raise ValueError("Unsupported time entry duration")
    if any(row[key] is None for key in ("spent_on", "created_on", "updated_on")):
        raise ValueError("Incomplete time entry dates")
    item = {
        "id": _id(row["id"]),
        "project": {"id": _id(row["project_id"]), "name": _text(row["project_name"], required=True)},
    }
    if row["issue_id"] is not None:
        # The Redmine API includes only the issue ID, even for a private issue.
        item["issue"] = {"id": _id(row["issue_id"])}
    item["user"] = people[row["user_id"]]
    if row["activity_name"] is not None:
        item["activity"] = {"id": _id(row["activity_id"]), "name": _text(row["activity_name"], required=True)}
    item["hours"] = float(Decimal(str(hours)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    item["comments"] = _text(row["comments"])
    item["spent_on"] = _date(row["spent_on"])
    item["created_on"] = timestamp(row["created_on"])
    item["updated_on"] = timestamp(row["updated_on"])
    return item


def read_time_entries(path: Path, route: re.Match[str], query: bytes, nometa: bool, language: bytes) -> bytes:
    detail = route["id"]
    params = query_parameters(query, set() if detail else PARAMS)
    if (route["key"] and "project_id" in params) or params.get("project_id") == "":
        raise InvalidProjectQuery
    offset, limit = pagination(params)
    order = _order(params.get("sort", "spent_on:desc"))
    metadata = {}
    with public_snapshot(path) as db:
        policy = db.execute(
            "SELECT name,value FROM settings WHERE name IN ('default_language',"
            "'force_default_language_for_anonymous','display_subprojects_issues') LIMIT 4"
        ).fetchall()
        settings = dict(policy)
        if len(settings) != len(policy):
            raise ValueError("Ambiguous time entry settings")
        access = project_access(db, time_only=True)
        args = list(access.time_projects)
        marks = ",".join("?" for _ in args) or "NULL"
        clauses = [f"t.project_id IN ({marks})"]
        if detail:
            if int(detail) > 2**63 - 1 or not db.execute("SELECT 1 FROM time_entries WHERE id=?", (detail,)).fetchone():
                raise ProjectNotFound
            clauses.append("t.id=?")
            args.append(int(detail))
        else:
            key = route["key"] or params.get("project_id")
            project_scope(db, key, params, access, settings, clauses, args, time_entries=True)
            try:
                for field in params.keys() & FILTERS:
                    clauses.append(_condition(field, params[field], args))
            except (ValueError, OverflowError) as error:
                raise InvalidProjectQuery from error
        where = BASE + " WHERE " + " AND ".join(clauses)
        if not (detail or nometa or params.get("nometa", "").strip()):
            count = db.execute("SELECT count(*)" + where, args).fetchone()[0]
            metadata = {"total_count": count, "offset": offset, "limit": limit}
        rows = db.execute(COLUMNS + where + " ORDER BY " + order + " LIMIT ? OFFSET ?",
                          (*args, limit, offset)).fetchall()
        if detail and not rows:
            raise LoginRequired
        people = assignees(db, {_id(row["user_id"]) for row in rows}, anonymous=anonymous_name(settings, language))
        items = {row["id"]: _entry(row, people) for row in rows}
        roles = {row["id"]: access.roles[row["project_id"]] for row in rows}
        add_custom_fields(db, "TimeEntry", items, roles)
    if detail:
        return document("time_entry", items[int(detail)], route["format"])
    return document("time_entries", list(items.values()), route["format"], **metadata)
