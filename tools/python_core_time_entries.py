# SPDX-License-Identifier: GPL-2.0-or-later
"""Time entry reads on a caller-specific Redmine SQLite snapshot."""

from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from python_catalog import LoginRequired, document
import python_core_project_filters as project_filters
import python_core_time_filters as custom
from python_core_filter_arrays import api_parameters, conditions
from python_core_issue_links import tree
from python_core_issues import Access, project_access, project_scope
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, add_custom_fields, pagination, query_parameters,
    resource_snapshot, timestamp, user_order,
)
from python_core_queries import ISSUE_TIME_FILTERS, TIME_CUSTOM_FIELD, saved_filters, saved_query, saved_sort
from python_core_ranges import QueryDates, range_condition, short_filter
from python_core_text import text_expression, text_match
from python_tracker_xml_route import _text
from python_trackers_route import _id
from python_versions_route import _date

TIME_PATH = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/time_entries|/time_entries(?:/(?P<id>[0-9]{1,19}))?)"
    r"\.(?P<format>json|xml)"
)
FILTERS = {
    "user_id", "author_id", "user.group", "user.role", "activity_id", "issue_id",
    "spent_on", "hours", "comments", "project.status", *ISSUE_TIME_FILTERS,
}
DIRECT = FILTERS | {"subproject_id", "from", "to"}
PARAMS = DIRECT | {"project_id", "sort", "page", "offset", "limit", "nometa", "query_id"}
DEFAULT_SORT = "spent_on:desc"
GROUPS = {"project": "t.project_id", "activity": "t.activity_id", "spent_on": "t.spent_on",
          "user": "t.user_id", "issue": "t.issue_id"}
SORTS = {
    "project": ("p.name",), "spent_on": ("t.spent_on", "t.created_on"), "created_on": ("t.created_on",),
    "hours": ("t.hours",), "issue": ("i.id",), "tweek": ("t.tyear", "t.tweek"), "activity": ("a.position",),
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


def _order(value: str, group: str | None, settings: dict) -> str:
    terms = value.split(",")
    if len(terms) > 3:
        raise InvalidProjectQuery
    if group and group not in GROUPS:
        raise ValueError("Unsupported time entry group")
    # TimeEntryQuery uses the joined user for both its user and author sort columns.
    user = user_order(settings.get("user_format"), "u")
    sorts = {**SORTS, "user": user, "author": user}
    columns = []
    group_direction = None
    for term in terms:
        field, sep, direction = term.partition(":")
        if field not in sorts or (sep and direction not in ("asc", "desc")):
            raise InvalidProjectQuery
        suffix = " DESC" if direction == "desc" else " ASC"
        if group == field:
            group_direction = group_direction or suffix
        else:
            columns.extend(column + suffix for column in sorts[field])
    if group:
        suffix = group_direction or (" DESC" if group == "spent_on" else " ASC")
        columns[:0] = [column + suffix for column in sorts[group]]
    return ", ".join([*columns, "t.id ASC"])


def _expression(field: str, raw: str) -> tuple[str, list[str]]:
    if field in ("comments", "issue.subject"):
        return text_expression(raw, "text")
    if field in ("issue_id", "issue.parent_id") and raw.startswith("~"):
        return "~", [raw[1:]]
    return short_filter({"spent_on": "date_past", "hours": "hour"}.get(field, "list"), raw)


def _membership(field: str, op: str, values: list[str], args: list) -> str:
    if field == "user.role":
        source = "members m"
        predicate = "m.user_id=t.user_id AND m.project_id=t.project_id"
        if op in ("=", "!"):
            source += " JOIN member_roles mr ON mr.member_id=m.id"
        column = "mr.role_id"
    else:
        source = "groups_users g JOIN users u_group ON u_group.id=g.group_id"
        predicate = "g.user_id=t.user_id AND u_group.type='Group'"
        column = "g.group_id"
    if op in ("=", "!") and values and all(re.fullmatch(r"[1-9][0-9]{0,17}", v) for v in values):
        predicate += f" AND {column} IN ({','.join('?' for _ in values)})"
        args.extend(map(int, values))
    elif op not in ("*", "!*") or values != [""]:
        raise ValueError("Invalid time entry membership filter")
    return ("NOT " if op.startswith("!") else "") + f"EXISTS (SELECT 1 FROM {source} WHERE {predicate})"


def _condition(field: str, op: str, values: list[str], args: list, dates: QueryDates,
               visibility=("FALSE", ())) -> str:
    if field == "project.status":
        if op not in ("=", "!") or not values or set(values) - {"1", "5"}:
            raise ValueError("Invalid project status")
        args.extend(map(int, values))
        return f"p.status {'NOT IN' if op == '!' else 'IN'} ({','.join('?' for _ in values)})"
    if field == "issue.parent_id":
        if op == "~" and (len(values) != 1 or "," in values[0]):
            raise ValueError("Expected one parent issue")
        return tree("parent_id", op, values, args, visibility)
    if field == "issue.subject":
        return text_match("i.subject", op, values, args)
    if field == "issue.category_id" and op in ("*", "!*") and values == [""]:
        return "i.category_id IS NULL" if op == "!*" else "i.category_id IS NOT NULL"
    if field in ("user.role", "user.group"):
        return _membership(field, op, values, args)
    if field == "comments":
        return text_match("t.comments", op, values, args)
    if field in ("spent_on", "hours"):
        kind = "date_past" if field == "spent_on" else "hour"
        return range_condition(kind, "t." + field, op, values, args, dates)
    if field == "issue_id" and op == "~":
        if len(values) != 1 or not re.fullmatch(r"[1-9][0-9]{0,17}", values[0]):
            raise ValueError("Invalid issue subtree")
        args.append(int(values[0]))
        return ("EXISTS (SELECT 1 FROM issues root WHERE root.id=? AND i.root_id=root.root_id "
                "AND i.lft>=root.lft AND i.rgt<=root.rgt)")
    if op in ("*", "!*") and field in ("user_id", "author_id", "issue_id") and values == [""]:
        return "t." + field + (" IS NULL" if op == "!*" else " IS NOT NULL")
    if op not in ("=", "!") or field == "issue_id" and (op != "=" or len(values) != 1):
        raise ValueError("Unsupported time entry comparison")
    ids = []
    for value in values:
        if field in ("user_id", "author_id") and value == "me":
            ids.append(dates.uid or 0)
        elif re.fullmatch(r"[1-9][0-9]{0,17}", value):
            ids.append(int(value))
        else:
            raise ValueError("Invalid time entry filter ID")
    marks = ",".join("?" for _ in ids)
    args.extend(ids)
    if field == "activity_id":
        args.extend(ids)
        if op == "!":
            return f"(a.id NOT IN ({marks}) AND (a.parent_id IS NULL OR a.parent_id NOT IN ({marks})))"
        return f"(a.id IN ({marks}) OR a.parent_id IN ({marks}))"
    column = "i." + field.removeprefix("issue.") if field in ISSUE_TIME_FILTERS else "t." + field
    if op == "!":
        return f"({column} IS NULL OR {column} NOT IN ({marks}))"
    return f"{column} IN ({marks})"


def _apply_filters(db, filters, project_id, clauses, args, access, time_only, dates):
    visibility = ("FALSE", ())
    dynamic = {key: filters.pop(key) for key in custom.names(filters)}
    if "project.status" in filters and not custom.project_status_available(db, project_id):
        raise ValueError("Project status requires a project tree or a global query")
    if filters.keys() - FILTERS:
        raise ValueError("Unsupported time entry filter")
    if filters.keys() & ISSUE_TIME_FILTERS or any(key.startswith("issue.") for key in dynamic):
        if not project_id and "issue.category_id" in filters:
            raise ValueError("A category requires a project")
        if time_only:
            access = project_access(db, caller=access.caller)
        visibility = access.visible()
        clauses.extend(("t.project_id=i.project_id", visibility[0]))
        args.extend(visibility[1])
    if dynamic:
        custom.apply(db, access, custom.available(db, access, project_id, dynamic), dynamic, clauses, args, today=dates)
    for field, expression in filters.items():
        clauses.append(_condition(field, *expression, args, dates, visibility))


def _apply_list_query(db, project_id, params, settings, clauses, args, access: Access, time_only, language,
                      explicit=None) -> str:
    dates = QueryDates(db, access.uid, language)
    projects = {}
    if "query_id" in params:
        row = saved_query(db, "TimeEntryQuery", params["query_id"], project_id, access.caller, access.roles)
        filters = saved_filters(row["filters"], time_entries=True)
        projects = project_filters.extract(filters, row["project_id"])
        _apply_filters(db, filters, row["project_id"], clauses, args, access, time_only, dates)
        group = _text(row["group_by"]) or None
        try:
            order = _order(saved_sort(row["sort_criteria"], DEFAULT_SORT), group, settings)
        except InvalidProjectQuery as error:
            raise ValueError("Unsupported saved time entry sort") from error
        if "sort" in params:
            order = _order(params["sort"], group, settings)
    else:
        order = _order(params.get("sort", DEFAULT_SORT), params.get("group_by"), settings)
        try:
            if explicit is not None:
                projects = project_filters.extract(explicit, project_id, explicit=True)
                filters = explicit
            else:
                filters = {field: _expression(field, params[field]) for field in params.keys() & FILTERS}
                filters.update({key: params[key] for key in custom.names(params)})
                if "from" in params or "to" in params:
                    values = [params[key] for key in ("from", "to") if key in params]
                    op = "><" if len(values) == 2 else (">=" if "from" in params else "<=")
                    filters["spent_on"] = (op, values)
            _apply_filters(db, filters, project_id, clauses, args, access, time_only, dates)
        except (ValueError, OverflowError) as error:
            raise InvalidProjectQuery from error
    scope, owners = project_filters.conditions(db, access, project_id, params, settings, projects)
    clauses.extend(scope)
    args.extend(owners)
    return order


def rounded_minutes(hours: float) -> int:
    """TimeEntry#hours rounds the stored float to the nearest minute."""
    if not isinstance(hours, (int, float)) or not math.isfinite(hours) or abs(hours) > 1e12:
        raise ValueError("Unsupported time entry duration")
    return int(Decimal(str(hours * 60)).to_integral_value(rounding=ROUND_HALF_UP))


def _entry(row: sqlite3.Row, people: dict) -> dict:
    hours = row["hours"]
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
    item["hours"] = round(rounded_minutes(hours) / 60, 2)
    item["comments"] = _text(row["comments"])
    item["spent_on"] = _date(row["spent_on"])
    item["created_on"] = timestamp(row["created_on"])
    item["updated_on"] = timestamp(row["updated_on"])
    return item


def time_items(db, rows, access: Access, settings: dict, language: bytes) -> dict:
    resolve = access.resolve_names(db, settings, language)
    people = resolve({_id(row["user_id"]) for row in rows})
    items = {row["id"]: _entry(row, people) for row in rows}
    roles = {row["id"]: access.roles[row["project_id"]] for row in rows}
    add_custom_fields(db, "TimeEntry", items, roles, admin=access.admin)
    return items


@dataclass(frozen=True)
class TimeEntryQuery:
    route: re.Match[str] | dict
    params: dict
    explicit: dict | None
    offset: int
    limit: int
    nometa: bool

    @classmethod
    def parse(cls, route, query: bytes, nometa: bool, *, listing=False, report=False, browser_arrays=None,
              authenticated=False) -> TimeEntryQuery:
        detail = route["id"]
        allowed = PARAMS | {"group_by"} if listing else PARAMS
        explicit = None
        if detail:
            params = query_parameters(query, set())
        elif listing or report:
            explicit = conditions(browser_arrays or {})
            params = query_parameters(query, allowed, extra=TIME_CUSTOM_FIELD, max_fields=len(allowed) + custom.MAX_FILTERS)
        else:
            params, explicit = api_parameters(query, allowed, TIME_CUSTOM_FIELD, len(allowed))
            # Rails applies only nonblank sort overrides, including for saved queries.
            if "sort" in params and not params["sort"].strip():
                del params["sort"]
        if "group_by" in params and (params["group_by"] not in GROUPS or "query_id" in params):
            raise InvalidProjectQuery
        if listing or report:
            if not authenticated:
                raise LoginRequired
            if "nometa" in params:
                raise InvalidProjectQuery
            for field in ("issue_id", "from", "to", "spent_on", "project.status", *ISSUE_TIME_FILTERS):
                if params.get(field) == "":
                    del params[field]
            if "spent_on" in params and ("from" in params or "to" in params):
                raise InvalidProjectQuery
        if (route["key"] and "project_id" in params) or params.get("project_id") == "":
            raise InvalidProjectQuery
        offset, limit = pagination(params)
        if "query_id" in params and (params.keys() & DIRECT or custom.names(params)):
            raise InvalidProjectQuery
        return cls(route, params, explicit, offset, limit, nometa)


def read_time_entries(path: Path, route: re.Match[str], query: bytes, nometa: bool, language: bytes,
                      credential: tuple[bytes, bytes] | None = None, *, render_list=None, report=None, session=None, browser_arrays=None):
    selection = TimeEntryQuery.parse(route, query, nometa, listing=render_list, report=report,
                                     browser_arrays=browser_arrays, authenticated=bool(credential) or session is not None)
    source = session.snapshot(path) if session else resource_snapshot(path, credential)
    with source as (db, caller):
        return time_entry_document(db, selection, caller, language, render_list=render_list,
                                   report=report, browser_arrays=browser_arrays)


def time_entry_document(db, selection: TimeEntryQuery, caller, language: bytes, *,
                        render_list=None, report=None, browser_arrays=None):
    """Use the same caller and snapshot for visibility, counts, entries and custom fields."""
    route = selection.route
    detail = route["id"]
    offset, limit, nometa = selection.offset, selection.limit, selection.nometa
    params = selection.params.copy()
    explicit = selection.explicit.copy() if selection.explicit is not None else None
    metadata = {}
    policy = db.execute(
        "SELECT name,value FROM settings WHERE name IN ('default_language','user_format',"
        "'force_default_language_for_anonymous','display_subprojects_issues') LIMIT 5"
    ).fetchall()
    settings = dict(policy)
    if len(settings) != len(policy):
        raise ValueError("Ambiguous time entry settings")
    time_only = not (render_list or report)
    access = project_access(db, time_only=time_only, caller=caller)
    scope, args = access.time_scope()
    clauses = [scope]
    if detail:
        if int(detail) > 2**63 - 1 or not db.execute("SELECT 1 FROM time_entries WHERE id=?", (detail,)).fetchone():
            raise ProjectNotFound
        clauses.append("t.id=?")
        args.append(int(detail))
        order = "t.id"
    else:
        key = route["key"] or params.get("project_id")
        project_id = project_scope(db, key, access, time_entries=True)
        order = _apply_list_query(db, project_id, params, settings, clauses, args, access, time_only, language,
                                  explicit=explicit)
    if browser_arrays:
        params.update(browser_arrays)
    predicate = " WHERE " + " AND ".join(clauses)
    if report:
        return report(db, access, project_id, params, settings, predicate, args)
    where = BASE + predicate
    if not (detail or nometa or params.get("nometa", "").strip()):
        columns = "count(*), coalesce(sum(t.hours),0.0)" if render_list else "count(*)"
        totals = db.execute("SELECT " + columns + where, args).fetchone()
        metadata = {"total_count": totals[0], "offset": offset, "limit": limit}
        if render_list:
            return render_list(db, access, project_id, params, settings, predicate, args, order,
                               dict(metadata, hours=totals[1]))
    rows = db.execute(COLUMNS + where + " ORDER BY " + order + " LIMIT ? OFFSET ?",
                      (*args, limit, offset)).fetchall()
    if detail and not rows:
        raise ProjectUnavailable if caller else LoginRequired
    items = time_items(db, rows, access, settings, language)
    if detail:
        return document("time_entry", items[int(detail)], route["format"])
    return document("time_entries", list(items.values()), route["format"], **metadata)
