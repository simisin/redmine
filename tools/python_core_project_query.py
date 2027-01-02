# SPDX-License-Identifier: GPL-2.0-or-later
"""ProjectQuery selection, saved definitions and visible directory rows."""

from dataclasses import dataclass
import re

from python_catalog import MAX_ROWS, MAX_VALUES
from python_core_filter_arrays import list_parameters
from python_core_issue_columns import _preferences
from python_core_issues import _list_sizes, _marks
from python_core_membership_writes import bounded_rows
from python_core_projects import (
    ALL_PROJECTS, PROJECT_FIELD, PROJECT_FIELDS, SELECT, project_order,
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_visibility,
)
from python_core_queries import custom_condition, custom_expression, query_scope, saved_filters, saved_query, saved_sort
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


def parameters(query, csv):
    allowed = PARAMS | FIELDS | ({"encoding", "field_separator"} if csv else set())
    # Older directory links omit the equality operator. REST lists require it.
    params, columns, explicit = list_parameters(query, allowed, PROJECT_FIELD, allow_columns=True, default_operator="=")
    if columns:
        params["c[]"] = columns
    if explicit is not None:
        params["f[]"] = list(explicit)
        for name, (op, values) in explicit.items():
            params[f"op[{name}]"] = op
            params[f"v[{name}][]"] = values
    return params


def _queries(db, caller, params, settings, admin):
    kind = "ProjectAdminQuery" if admin else "ProjectQuery"
    where, args = query_scope(kind, caller, set())
    rows = bounded_rows(db, "SELECT q.id,q.name" + where + " ORDER BY q.name,q.id", args, MAX_ROWS)
    names = {str(qid): title for qid, title in rows}
    raw = params.get("query_id")
    # Rails checks instance visibility for a known ID, even when it is absent
    # from the sidebar. Only unavailable preferences may fall back silently.
    if raw:
        saved_query(db, kind, raw, None, caller, {})
    elif not admin and "f[]" not in params and "set_filter" not in params and not params.get("without_default"):
        raw = stored_option(db, caller.uid, "default_project_query")
        if raw:
            try:
                saved_query(db, kind, raw, None, caller, {})
            except (InvalidProjectQuery, ProjectNotFound, ProjectUnavailable):
                raw = None
        if not raw:
            site = settings.get("default_project_query")
            if site in names and db.execute("SELECT 1 FROM queries WHERE id=? AND visibility=2", (site,)).fetchone():
                raw = site
    if not raw:
        return names, None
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
    default_active = admin or ("set_filter" not in params and not params.get("without_default"))
    if not saved and "f[]" not in params and default_active:
        filters["status"] = ("=", ["1"])
    allowed = FIELDS | fields.keys()
    keys = params.get("f[]", [])
    if set(keys) - allowed:
        raise InvalidProjectQuery
    for key in params:
        if key.startswith("cf_") and key not in fields:
            raise InvalidProjectQuery
    for name in keys:
        if name in params:
            raise InvalidProjectQuery
        filters[name] = (params[f"op[{name}]"], params[f"v[{name}][]"])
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
        if values != [""]:
            raise InvalidProjectQuery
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
    if op == "!":
        return f"({column} IS NULL OR {column} NOT IN ({_marks(ids)}))"
    return f"{column} IN ({_marks(ids)})"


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
    sort, group = query.sort, query.group
    if query.query_id is None:
        filters = {key: raw if isinstance(raw, str) else (raw[0], list(raw[1]))
                   for key, raw in query.expressions}
    else:
        saved = saved_query(db, "ProjectQuery", query.query_id, None, caller, {})
        filters = saved_filters(saved["filters"])
        group = saved["group_by"] or ""
        if group not in ("", "is_public"):
            raise ValueError("Unsupported saved project group")
        # QueriesHelper only replaces a saved order when the override is present.
        if not sort or sort.isspace():
            sort = saved_sort(saved["sort_criteria"], "")
    order = project_order(sort or "", group)
    dynamic = {key for key in filters if PROJECT_FIELD.fullmatch(key)}
    fields = _fields(db) if dynamic else {}
    if len(dynamic) > 16 or filters.keys() - (FIELDS | fields.keys()):
        if query.query_id is not None:
            raise ValueError("Unsupported saved project filters")
        raise InvalidProjectQuery
    choices = set()
    for key in filters.keys() & {"id", "parent_id"}:
        raw = filters[key]
        if isinstance(raw, str):
            try:
                filters[key] = expression(key, raw, fields)
            except ValueError as error:
                raise InvalidProjectQuery from error
        choices.update(filters[key][1])
    mine = _memberships(db, caller) if caller and "mine" in choices else set()
    bookmarks = _bookmarks(db, caller) if caller and "bookmarks" in choices else ()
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
    order = project_order(sort, group, fmt == "atom")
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
