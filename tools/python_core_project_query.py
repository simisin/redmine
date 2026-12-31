# SPDX-License-Identifier: GPL-2.0-or-later
"""ProjectQuery selection, saved definitions and visible directory rows."""

from dataclasses import dataclass
import re
from urllib.parse import parse_qsl

from python_catalog import MAX_ROWS, MAX_VALUES
from python_core_issue_columns import _preferences
from python_core_issues import _list_sizes, _marks
from python_core_membership_writes import bounded_rows
from python_core_projects import (
    ALL_PROJECTS, PROJECT_FIELD, PROJECT_FIELDS, SELECT, SORT_COLUMNS,
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_visibility,
)
from python_core_queries import custom_condition, custom_expression, saved_filters, saved_query, saved_sort
from python_core_ranges import QueryDates, range_condition, short_filter
from python_core_search import _bookmarks
from python_core_text import text_expression, text_match
from python_core_user_preferences import stored_option
from python_core_wiki_render import MAX_OUTPUT
from python_core_writes import identifier

COLUMNS = {
    "name": "Project", "status": "Status", "short_description": "Description", "homepage": "Homepage",
    "identifier": "Identifier", "parent_id": "Parent project", "is_public": "Public",
    "created_on": "Created", "updated_on": "Updated", "last_activity_date": "Last activity",
}
DEFAULT_COLUMNS = ["name", "identifier", "short_description"]
FIELDS = PROJECT_FIELDS | {"id", "status", "is_public"}
PARAMS = {"name_match", "jump", "page", "per_page", "sort", "query_id", "without_default", "set_filter", "display_type", "group_by"}
MULTI = re.compile(r"(?:v|op)\[([a-z_0-9]+)\](?:\[\])?")


def parameters(query, csv):
    if len(query) > 8192:
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl(query.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=300, errors="strict")
    except ValueError as exc:
        raise InvalidProjectQuery from exc
    params = {}
    allowed = PARAMS | FIELDS | ({"encoding", "field_separator"} if csv else set())
    for key, value in pairs:
        if key in ("f[]", "c[]") or MULTI.fullmatch(key) and key.startswith("v[") and key.endswith("[]"):
            if key == "f[]" and not value:
                params.setdefault(key, [])
            if value or key.startswith("v["):
                params.setdefault(key, []).append(value)
        elif key in allowed or re.fullmatch(r"cf_[1-9][0-9]*|op\[[a-z_0-9]+\]", key):
            if key in params:
                raise InvalidProjectQuery
            params[key] = value
        else:
            raise InvalidProjectQuery
    return params


def _queries(db, caller, params, settings, admin):
    kind = "ProjectAdminQuery" if admin else "ProjectQuery"
    names = {}
    for qid, title in bounded_rows(db, """
        SELECT id,name FROM queries WHERE type=? AND project_id IS NULL AND (
            ? OR visibility=2 OR (visibility=0 AND user_id=?) OR (visibility=1 AND EXISTS (
                SELECT 1 FROM queries_roles qr JOIN member_roles mr ON mr.role_id=qr.role_id
                JOIN members m ON m.id=mr.member_id JOIN projects p ON p.id=m.project_id
                WHERE qr.query_id=queries.id AND m.user_id=? AND p.status<>9)))
        ORDER BY name,id""", (kind, caller.admin, caller.uid, caller.uid), MAX_ROWS):
        names[str(qid)] = title
    raw = params.get("query_id")
    if not admin and not raw and "set_filter" not in params and not params.get("without_default"):
        personal = stored_option(db, caller.uid, "default_project_query")
        if personal in names:
            raw = personal
        else:
            site = settings.get("default_project_query")
            if site in names and db.execute("SELECT 1 FROM queries WHERE id=? AND visibility=2", (site,)).fetchone():
                raw = site
    if not raw:
        return names, None
    saved_query(db, kind, raw, None, caller, {})
    if raw not in names:
        raise ProjectNotFound
    params["query_id"] = raw
    row = db.execute("SELECT * FROM queries WHERE id=?", (raw,)).fetchone()
    return names, row


def _columns(settings, params, row, fields):
    available = {**COLUMNS, **{name: field["name"] for name, field in fields.items()}}
    columns = params.get("c[]")
    if not columns and row:
        columns = _preferences(row["column_names"])
    if not columns and settings.get("project_list_defaults"):
        raw = settings["project_list_defaults"]
        match = re.search(r"^:?column_names:\s*\n((?:- [^\n]+\n?)+)", raw, re.M)
        if match:
            columns = _preferences("---\n" + match[1])
    columns = columns or DEFAULT_COLUMNS
    if "all_inline" in columns:
        columns = available
    if len(columns) > MAX_ROWS or len(set(columns)) != len(columns):
        raise InvalidProjectQuery
    if "c[]" in params and set(columns) - available.keys():
        raise InvalidProjectQuery
    selected = {k: available[k] for k in columns if k in available}
    return available, selected or {"name": COLUMNS["name"]}


def _filters(params, saved, fields, admin):
    filters = saved_filters(saved["filters"]) if saved and saved["filters"] else {}
    default_active = "f[]" not in params if admin else "set_filter" not in params and not params.get("without_default")
    if not saved and default_active:
        filters["status"] = ("=", ["1"])
    allowed = FIELDS | fields.keys()
    keys = params.get("f[]", [])
    if set(keys) - allowed or len(set(keys)) != len(keys):
        raise InvalidProjectQuery
    for key in params:
        if key.startswith("cf_") and key not in fields:
            raise InvalidProjectQuery
        match = MULTI.fullmatch(key)
        if match and match[1] not in keys:
            raise InvalidProjectQuery
    for name in keys:
        if name in params:
            raise InvalidProjectQuery
        filters[name] = (params.get(f"op[{name}]", "="), params.get(f"v[{name}][]", [""]))
    match = params.get("name_match", "exact")
    if match not in ("exact", "contains"):
        raise InvalidProjectQuery
    for key in allowed:
        if key in params and params[key]:
            filters[key] = ("~", [params[key]]) if key == "name" and match == "contains" else params[key]
    if filters.keys() - allowed:
        raise ProjectUnavailable
    return filters


def expression(key, raw, fields):
    if key in fields:
        return custom_expression(fields[key]["field_format"], raw)
    if key in ("name", "description"):
        return text_expression(raw, "text")
    return short_filter("date_past" if key in ("created_on", "updated_on") else "list", raw)


def _condition(key, expr, args, today, fields, mine, bookmarks, statuses):
    op, values = expression(key, expr, fields) if isinstance(expr, str) else expr
    if key in fields:
        prefix, condition = custom_condition(fields[key], (op, values), args, today)
        return (f"{prefix}EXISTS (SELECT 1 FROM custom_values v WHERE v.customized_type='Project' "
                f"AND v.customized_id=p.id AND v.custom_field_id=? AND ({condition}))")
    if key in ("name", "description"):
        return text_match("p." + key, op, values, args)
    if key in ("created_on", "updated_on"):
        return range_condition("date_past", "p." + key, op, values, args, today)
    column = "parent.id" if key == "parent_id" else "p." + key
    if key == "parent_id" and op in ("*", "!*"):
        return "parent.id IS NOT NULL" if op == "*" else "parent.id IS NULL"
    if op not in ("=", "!") or not 1 <= len(values) <= 100:
        raise InvalidProjectQuery
    ids = set()
    for value in values:
        if key in ("id", "parent_id") and value in ("mine", "bookmarks"):
            ids.update(mine if value == "mine" else bookmarks)
        elif key in ("id", "parent_id"):
            ids.add(identifier(value))
        elif value in (statuses if key == "status" else ("0", "1")):
            ids.add(int(value) if key == "status" else value == "1")
        else:
            raise InvalidProjectQuery
    if not ids:
        return "FALSE" if op == "=" else "TRUE"
    args.extend(ids)
    return f'{column} {"NOT IN" if op == "!" else "IN"} ({_marks(ids)})'


def _order(sort, group, atom):
    if atom:
        return "p.created_on DESC,p.lft"
    order = ["p.is_public"] if group else []
    terms = sort.split(",") if sort else []
    if len(terms) > 3:
        raise InvalidProjectQuery
    for term in terms:
        key, _, direction = term.partition(":")
        if key not in SORT_COLUMNS and key != "parent_id" or direction not in ("", "asc", "desc"):
            raise InvalidProjectQuery
        if key == "parent_id":
            order.append("p.lft")
        else:
            order.append("p." + SORT_COLUMNS[key] + (" DESC" if direction == "desc" else " ASC"))
    return ",".join([*order, "p.lft"])


@dataclass
class Directory:
    rows: list
    total: int
    page: int
    limit: int
    per_page: int
    display: str
    group: str
    sort: str
    available: dict
    selected: dict
    mine: set
    bookmarks: set
    queries: dict
    saved: object
    filters: dict


def _fields(db):
    return {f'cf_{row["id"]}': row for row in bounded_rows(db, """
        SELECT id,name,field_format,is_filter FROM custom_fields
        WHERE type='ProjectCustomField' AND visible=TRUE ORDER BY position,id""", (), MAX_ROWS)}


def _memberships(db, caller):
    return {row[0] for row in bounded_rows(db, "SELECT project_id FROM members WHERE user_id=?", (caller.uid,))}


def api_conditions(db, caller, query, language):
    """Evaluate explicit project searches without consulting browser defaults."""
    order = query.order
    if query.query_id is None:
        filters = dict(query.expressions)
    else:
        saved = saved_query(db, "ProjectQuery", query.query_id, None, caller, {})
        filters = saved_filters(saved["filters"])
        group = saved["group_by"] or ""
        if group not in ("", "is_public"):
            raise ValueError("Unsupported saved project group")
        if order is None:
            order = _order(saved_sort(saved["sort_criteria"], ""), group, False)
        elif group:
            order = "p.is_public," + order
    dynamic = {key for key in filters if PROJECT_FIELD.fullmatch(key)}
    fields = _fields(db) if dynamic else {}
    if len(dynamic) > 16 or filters.keys() - (FIELDS | fields.keys()):
        if query.query_id is not None:
            raise ValueError("Unsupported saved project filters")
        raise InvalidProjectQuery
    scopes = filters.keys() & {"id", "parent_id"}
    mine = _memberships(db, caller) if caller and scopes else set()
    bookmarks = _bookmarks(db, caller) if caller and scopes else ()
    dates = QueryDates(db, caller.uid if caller else None, language)
    args = []
    try:
        clauses = [_condition(key, expr, args, dates, fields, mine, bookmarks, ("1", "5"))
                   for key, expr in filters.items()]
    except (ValueError, OverflowError, InvalidProjectQuery) as error:
        if query.query_id is not None:
            raise ValueError("Unsupported saved project comparison") from error
        raise InvalidProjectQuery from error
    if len(args) > MAX_VALUES:
        raise InvalidProjectQuery
    return clauses, args, order


def directory(db, caller, params, fmt, settings, language, *, admin=False):
    if admin and (not caller.admin or fmt):
        raise ProjectUnavailable
    queries, saved = _queries(db, caller, params, settings, admin)
    fields = _fields(db)
    available, selected = _columns(settings, params, saved, fields)
    display = settings.get("project_list_display_type", "board")
    if saved:
        match = re.search(r"^:display_type: (board|list)$", saved["options"] or "", re.M)
        if match:
            display = match[1]
    display = "list" if admin else params.get("display_type", display)
    group = params.get("group_by", (saved["group_by"] if saved else None) or "")
    sort = params.get("sort", saved_sort(saved["sort_criteria"], "") if saved else "")
    if display not in ("list", "board") or group not in ("", "is_public"):
        raise InvalidProjectQuery
    mine = _memberships(db, caller)
    bookmarks = set(_bookmarks(db, caller))
    parent, parent_args = project_visibility("parent", caller)
    visible, bindings = project_visibility("p", caller)
    args = [*parent_args, *bindings]
    statuses = ("1", "5", "9", "10") if admin else ("1", "5")
    conditions = [visible] if admin else [visible, "p.status IN (1,5)"]
    today = QueryDates(db, caller.uid, language)
    filters = _filters(params, saved, fields, admin)
    try:
        for key, expr in filters.items():
            if isinstance(expr, str):
                filters[key] = expression(key, expr, fields)
            conditions.append(_condition(key, filters[key], args, today, fields, mine, bookmarks, statuses))
    except ValueError as exc:
        raise InvalidProjectQuery from exc
    if len(args) > MAX_VALUES:
        raise InvalidProjectQuery
    order = _order(sort, group, fmt == "atom")
    source = (ALL_PROJECTS if admin else SELECT).format(parent_visible=parent) + " WHERE " + " AND ".join(f"({c})" for c in conditions)
    page = identifier(params.get("page", "1"))
    per_page = identifier(params["per_page"]) if "per_page" in params else _list_sizes(db)[0]
    if per_page > MAX_ROWS or page > 10_000_000:
        raise InvalidProjectQuery
    limit = per_page if display == "list" else MAX_ROWS
    if fmt == "atom":
        limit = int(settings.get("feeds_limit", "15"))
        if not 0 <= limit <= MAX_ROWS:
            raise ValueError("Unsupported project feed limit")
    elif fmt == "csv":
        limit = MAX_VALUES
    offset = (page - 1) * limit if not fmt else 0
    total = db.execute(f"SELECT count(*) FROM ({source}) matching_projects", args).fetchone()[0]
    if fmt == "csv" and (total > limit or total * len(selected) > 100_000):
        raise ValueError("Project directory exceeds the export limit")
    rows = []
    remaining = MAX_OUTPUT
    for row in db.execute(f"{source} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset)):
        remaining -= sum(len(value.encode()) for value in row if isinstance(value, str))
        if remaining < 0:
            raise ValueError("Excessive project directory data")
        rows.append(row)
    return Directory(rows, total, page, limit, per_page, display, group, sort,
                     available, selected, mine, bookmarks, queries, saved, filters)
