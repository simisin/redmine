# SPDX-License-Identifier: GPL-2.0-or-later
"""Caller-specific saved query listings and a bounded subset of Rails issue filters."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

from python_core_auth import Caller
from python_core_issue_links import HISTORY, RELATION_LABELS, validate_history
import python_core_project_filters as project_filters
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, pagination
from python_core_ranges import QueryDates, RANGE_FIELDS, range_condition, short_filter
from python_core_search_filters import searchable
from python_core_text import JOURNAL_USERS, MATCH, TEXT_FIELDS, issue_text, text_expression, text_match
from python_tracker_xml_route import _text
from python_trackers_route import _id

QUERY_PATH = re.compile(r"/queries\.(json|xml)")
# Limit Rails' subclass inflections to the built-in query types.
QUERY_TYPES = {
    alias: kind
    for prefix, kind in (("issue", "IssueQuery"), ("time_entry", "TimeEntryQuery"),
                         ("project", "ProjectQuery"), ("project_admin", "ProjectAdminQuery"), ("user", "UserQuery"))
    for alias in (kind, prefix + "_query", prefix + "_queries")
}
ADMIN_QUERIES = {"ProjectAdminQuery", "UserQuery"}
CUSTOM_FIELD = re.compile(r"cf_([1-9][0-9]{0,17})")
PRIMARY_FIELD = r"cf_[1-9][0-9]{0,17}(?:\.(?:status|due_date|cf_[1-9][0-9]{0,17}))?"
ISSUE_FILTER = re.compile(
    PRIMARY_FIELD + r"|(?:project|author|assigned_to|fixed_version)\.cf_[1-9][0-9]{0,17}"
    r"|fixed_version\.(?:due_date|status)|fixed_version_id|project\.status"
    r"|author\.(?:group|role)|member_of_group|assigned_to_role|spent_time"
    r"|category_id|parent_id|child_id|" + "|".join(RELATION_LABELS)
)
ID_FILTERS = {"status_id", "tracker_id", "priority_id", "author_id", "assigned_to_id", "watcher_id", "is_private"}
ISSUE_DATES = {"created_on": "Created", "updated_on": "Updated", "closed_on": "Closed",
               "start_date": "Start date", "due_date": "Due date"}
CONDITIONS = TEXT_FIELDS | JOURNAL_USERS | RANGE_FIELDS.keys() | {"issue_id"}


@dataclass
class SavedIssueQuery:
    params: dict[str, str]
    conditions: dict[str, tuple[str, list[str]]]
    group_by: str | None
    projects: dict[str, tuple[str, list[str]]]


def query_scope(kind: str, caller: Caller | None, projects: set[int], *, catalog=False) -> tuple[str, list]:
    """Apply Rails class visibility before counting, paging or building menus."""
    where = " FROM queries q WHERE q.type=?"
    args = [kind]
    if kind in ADMIN_QUERIES:
        # These classes override Query.visible. Their sidebars still require global queries.
        if not caller or not caller.admin:
            return where + " AND 1=0", args
        return (where if catalog else where + " AND q.project_id IS NULL"), args
    if projects:
        marks = ",".join("?" for _ in projects)
        where += f" AND (q.project_id IS NULL OR q.project_id IN ({marks}))"
        args.extend(projects)
    else:
        where += " AND q.project_id IS NULL"
    # Query.visible excludes other users' private queries even for administrators.
    if not caller:
        where += " AND q.visibility=2"
    elif caller.admin:
        where += " AND (q.visibility<>0 OR q.user_id=?)"
        args.append(caller.uid)
    else:
        where += """ AND (q.visibility=2 OR q.user_id=? OR (q.visibility=1 AND EXISTS (
            SELECT 1 FROM queries_roles qr JOIN member_roles mr ON mr.role_id=qr.role_id
            JOIN members m ON m.id=mr.member_id JOIN projects p ON p.id=m.project_id
            WHERE qr.query_id=q.id AND m.user_id=? AND p.status<>9
            AND (q.project_id IS NULL OR q.project_id=m.project_id))))"""
        args.extend([caller.uid] * 2)
    return where, args


def query_page(db: sqlite3.Connection, params: dict, projects: set[int], nometa: bool,
               caller: Caller | None) -> tuple[list, dict]:
    offset, limit = pagination(params)
    where, args = query_scope(params.get("type", "IssueQuery"), caller, projects, catalog=True)
    metadata = {}
    if not (nometa or params.get("nometa", "").strip()):
        total = db.execute("SELECT count(*)" + where, args).fetchone()[0]
        metadata = {"total_count": total, "offset": offset, "limit": limit}
    rows = db.execute("SELECT id, name, project_id, visibility" + where + " ORDER BY name, id LIMIT ? OFFSET ?",
                      (*args, limit, offset))
    items = [{"id": _id(r["id"]), "name": _text(r["name"], required=True), "is_public": r["visibility"] != 0,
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
    if re.fullmatch(r"[\w+-][\w .,:/@+'()%&-]*", raw):
        return raw
    raise ValueError("Unsupported saved filter scalar")


TIME_CUSTOM_FIELD = re.compile(PRIMARY_FIELD + r"|(?:issue|project|user)\.cf_[1-9][0-9]{0,17}")
QUERY_FIELD = re.compile(ISSUE_FILTER.pattern + "|" + TIME_CUSTOM_FIELD.pattern)
ISSUE_TIME_FILTERS = frozenset({
    "issue.fixed_version_id", "issue.status_id", "issue.tracker_id",
    "issue.category_id", "issue.parent_id", "issue.subject",
})


def saved_filters(value: str, *, time_entries: bool = False) -> dict[str, tuple[str, list[str]]]:
    """Decode a limited set of literal YAML values without constructing Ruby objects."""
    if value == "--- {}\n":
        return {}
    filters = {}
    lines = iter(_lines(value))
    line = next(lines, None)
    while line is not None:
        field = line.removesuffix(":")
        related = time_entries and (field in ("user.group", "user.role", "project.status")
                                    or field in ISSUE_TIME_FILTERS or TIME_CUSTOM_FIELD.fullmatch(field))
        valid = related or (not time_entries and ISSUE_FILTER.fullmatch(field)) or re.fullmatch(r"[a-z_][a-z0-9_]*", field)
        if line != field + ":" or field in filters or not valid:
            raise ValueError("Malformed or duplicate saved filter")
        line = next(lines, None)
        operator, values = None, None
        for _ in range(2):
            if line == "  :values:" and values is None:
                values = []
                line = next(lines, None)
                while line and line.startswith("  - "):
                    scalar = _scalar(line[4:])
                    if len(values) >= 100:
                        raise ValueError("Unsupported saved filter value")
                    values.append(scalar)
                    line = next(lines, None)
                if not values:
                    raise ValueError("Missing saved filter list")
            elif (time_entries or field == "subproject_id") and line == "  :values: []" and values is None:
                values = []
                line = next(lines, None)
            elif line and operator is None:
                match = re.fullmatch(r"""  :operator: (['"]?)(l2w|[a-z=!*<>+~^$-]{1,4})\1""", line)
                if not match:
                    raise ValueError("Unsupported saved filter operator")
                operator = match[2]
                line = next(lines, None)
            else:
                raise ValueError("Incomplete saved filter")
        # An empty values array normally makes Rails skip the predicate. Allow
        # the default time query and the separately evaluated project scope.
        if values == [] and (
            (time_entries and field == "spent_on" and operator == "*")
            or (field == "subproject_id" and operator in ("*", "!*"))
        ):
            values = [""]
        if not values:
            raise ValueError("Missing saved filter values")
        filters[field] = (operator, values)
    return filters


def issue_filters(filters: dict) -> tuple[dict[str, str], dict[str, tuple[str, list[str]]]]:
    result = {}
    conditions = {}
    for field, (operator, values) in filters.items():
        is_custom = ISSUE_FILTER.fullmatch(field) is not None
        if is_custom and sum(bool(ISSUE_FILTER.fullmatch(key)) for key in conditions) >= 16:
            raise ValueError("Too many custom filters")
        if is_custom or field in CONDITIONS or field == "any_searchable":
            conditions[field] = (operator, values)
        elif operator in HISTORY:
            validate_history(field, operator, values)
            result[field] = operator + "|".join(values)
        elif field not in ID_FILTERS or not all(
            re.fullmatch(r"[0-9]{0,18}", v) or (field in ("author_id", "assigned_to_id", "watcher_id") and v == "me")
            for v in values
        ):
            raise ValueError("Unsupported saved issue filter")
        elif field == "status_id" and operator in {"o", "c", "*"}:
            result[field] = operator
        elif field == "assigned_to_id" and operator in {"*", "!*"}:
            result[field] = operator
        elif operator in {"=", "!"} and all(values):
            result[field] = operator + "|".join(values)
        else:
            raise ValueError("Unsupported saved filter combination")
    # An explicit query without a status filter includes closed issues too.
    result.setdefault("status_id", "*")
    return result, conditions


def saved_sort(value: str | None, default: str, *, user_query: bool = False) -> str:
    if value in (None, "--- []\n"):
        return default
    lines = _lines(value)
    if len(lines) % 2 or len(lines) > 6:
        raise ValueError("Unsupported saved sort")
    terms = []
    for field, direction in zip(lines[::2], lines[1::2]):
        valid = (re.fullmatch(r"- - (?:[a-z_]+|cf_[1-9][0-9]{0,17})", field)
                 or user_query and field == "- - auth_source.name")
        if not valid or direction not in ("  - asc", "  - desc"):
            raise ValueError("Invalid saved sort")
        terms.append(field[4:] + ":" + direction[4:])
    return ",".join(terms)


def _query_id(identifier: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,18}", identifier) or int(identifier) > 2**63 - 1:
        raise InvalidProjectQuery
    return int(identifier)


def saved_query(db: sqlite3.Connection, kind: str, identifier: str, project_id: int | None,
                caller: Caller | None, roles: dict) -> sqlite3.Row:
    """Check Query#visible? when applying a saved query to an authorized project or global list."""
    row = db.execute("""
        SELECT id, project_id, user_id, visibility, filters, sort_criteria, group_by FROM queries
        WHERE type=? AND id=? AND (project_id IS NULL OR project_id=?)
    """, (kind, _query_id(identifier), project_id)).fetchone()
    if row is None:
        raise ProjectNotFound
    if row["visibility"] == 2 or (caller and caller.admin):
        return row
    if not caller:
        raise ProjectNotFound
    uid = caller.user["id"]
    if row["visibility"] == 0 and row["user_id"] == uid:
        return row
    if row["visibility"] == 1:
        if row["project_id"] is None:
            shared = db.execute("""
                SELECT 1 FROM queries_roles qr JOIN member_roles mr ON mr.role_id=qr.role_id
                JOIN members m ON m.id=mr.member_id JOIN projects p ON p.id=m.project_id
                WHERE qr.query_id=? AND m.user_id=? AND p.status<>9 LIMIT 1
            """, (row["id"], uid)).fetchone()
        else:
            ids = [r["id"] for r in roles[project_id]]
            marks = ",".join("?" for _ in ids) or "NULL"
            shared = db.execute(f"SELECT 1 FROM queries_roles WHERE query_id=? AND role_id IN ({marks}) LIMIT 1",
                                (row["id"], *ids)).fetchone()
        if shared:
            return row
    raise ProjectUnavailable


def saved_issue_query(db: sqlite3.Connection, identifier: str, project_id: int | None,
                      caller: Caller | None, roles: dict, *, ignore_order=False) -> SavedIssueQuery:
    row = saved_query(db, "IssueQuery", identifier, project_id, caller, roles)
    filters = saved_filters(row["filters"])
    projects = project_filters.extract(filters, row["project_id"])
    params, conditions = issue_filters(filters)
    if not ignore_order:
        params["sort"] = saved_sort(row["sort_criteria"], "id:desc")
    return SavedIssueQuery(params, conditions, _text(row["group_by"]) or None, projects)


def _field(db: sqlite3.Connection, name: str, project_id: int | None) -> sqlite3.Row:
    match = CUSTOM_FIELD.fullmatch(name)
    if not match:
        raise ValueError("Unsupported grouping column")
    field = db.execute("""
        SELECT f.id, f.field_format, f.is_filter, f.multiple
        FROM custom_fields f WHERE f.type='IssueCustomField' AND f.id=? AND f.visible=TRUE
          AND (? IS NULL OR f.is_for_all=TRUE OR EXISTS (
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
      AND (f.is_for_all=TRUE OR EXISTS (SELECT 1 FROM custom_fields_projects cp
        WHERE cp.custom_field_id=f.id AND cp.project_id=i.project_id))
"""
FIELD_VALUES = """
    FROM custom_fields f LEFT JOIN custom_values v ON v.customized_type='Issue'
      AND v.customized_id=i.id AND v.custom_field_id=f.id
""" + FIELD_SCOPE
GROUP_VALUE = """COALESCE((SELECT v.value FROM custom_values v WHERE v.customized_type='Issue'
    AND v.customized_id=i.id AND v.custom_field_id=? ORDER BY v.id DESC LIMIT 1), '')"""


def custom_expression(kind, raw):
    return text_expression(raw, kind) if kind in ("string", "text") else short_filter(kind, raw)


def custom_condition(field, expression, args, today, *, column="v.value"):
    kind = field["field_format"]
    if field["is_filter"] != 1 or kind not in ("list", "string", "text", "bool", "int", "float", "date"):
        raise ValueError("Unsupported custom field filter")
    if isinstance(expression, str):
        expression = custom_expression(kind, expression)
    operator, values = expression
    if not 1 <= len(values) <= 100:
        raise ValueError("Invalid custom field value count")
    args.append(field["id"])
    if kind in ("string", "text") and operator in MATCH:
        condition = text_match(column, operator, values, args)
        if operator == "!~":
            condition += f" OR {column} IS NULL"
    elif kind in ("int", "float", "date") or operator in ("*", "!*"):
        condition = range_condition(kind, column, operator, values, args, today, custom=True)
    elif operator in ("=", "!") and all(values):
        condition = column + " IN (" + ",".join("?" for _ in values) + ")"
        args.extend(values)
    else:
        raise ValueError("Unsupported custom field comparison")
    # Exclude a record if any of its values matches an excluded value.
    prefix = "NOT " if operator == "!" else ""
    return prefix, condition


def issue_numbers(raw):
    if not re.fullmatch(r"[0-9]{1,18}(?:,[0-9]{1,18}){0,99}", raw):
        raise ValueError("Invalid issue IDs")
    return [int(number) for number in raw.split(",")]


def issue_expression(name, raw):
    return short_filter("int" if name == "issue_id" else RANGE_FIELDS[name], raw)


def issue_range(name, operator, values, args, today):
    if name == "issue_id":
        if operator == "=":
            if len(values) != 1:
                raise ValueError("Expected one issue ID list")
            numbers = issue_numbers(values[0])
            args.extend(numbers)
            return "i.id IN (" + ",".join("?" for _ in numbers) + ")"
        return range_condition("int", "i.id", operator, values, args, today)
    if name == "updated_on" and operator in ("*", "!*") and values == [""]:
        return "i.updated_on > i.created_on" if operator == "*" else "i.updated_on = i.created_on"
    return range_condition(RANGE_FIELDS[name], "i." + name, operator, values, args, today)


def apply_conditions(db: sqlite3.Connection, conditions: dict, project_id: int | None, access,
                     clauses: list, args: list, *, language: bytes, projects=None) -> None:
    from python_core_time_filters import issue_references

    today = QueryDates(db, access.uid, language)
    linked = issue_references(db, access, project_id, conditions, clauses, args, today)
    for name, expression in conditions.items():
        if name in linked:
            continue
        if name == "any_searchable":
            scope = None
            if not project_id and projects and "project_id" in projects:
                selection = projects["project_id"]
                if len(selection[1]) > 1 and project_filters.DYNAMIC.keys() & set(selection[1]):
                    scope = project_filters.project_match(db, access, selection, args, search=True)
            clauses.append(searchable(access, *expression, args, scope=scope))
            continue
        if name in TEXT_FIELDS or name in JOURNAL_USERS:
            clauses.append(issue_text(name, expression, access.roles, args, access.caller))
            continue
        if name in RANGE_FIELDS or name == "issue_id":
            operator, values = issue_expression(name, expression) if isinstance(expression, str) else expression
            clauses.append(issue_range(name, operator, values, args, today))
            continue
        field = _field(db, name, project_id)
        prefix, condition = custom_condition(field, expression, args, today)
        clauses.append(f"{prefix}EXISTS (SELECT 1 {FIELD_VALUES} AND ({condition}))")


def custom_group(db: sqlite3.Connection, group: str | None, project_id: int | None,
                 clauses: list, args: list) -> tuple[str, int] | None:
    if not group or not CUSTOM_FIELD.fullmatch(group):
        return None
    field = _field(db, group, project_id)
    if field["multiple"] != 0 or field["field_format"] not in ("list", "bool", "date", "int"):
        raise ValueError("Unsupported custom field group")
    # Rails excludes inapplicable issues even when the group has a blank bucket.
    clauses.append(f"EXISTS (SELECT 1 FROM custom_fields f {FIELD_SCOPE})")
    args.append(field["id"])
    if field["field_format"] == "int":
        return f"CAST(NULLIF({GROUP_VALUE}, '') AS decimal(30,3))", field["id"]
    return GROUP_VALUE, field["id"]
