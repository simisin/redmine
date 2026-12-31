# SPDX-License-Identifier: GPL-2.0-or-later
"""Browser controls and reversible Rails definitions for project searches."""

from html import escape
import json
import re
from urllib.parse import urlencode

from python_catalog import MAX_VALUES
from python_core_date_controls import past_date_input
from python_core_issue_columns import _preferences
from python_core_issue_list import _column_picker, _select
from python_core_project_query import FIELDS, _columns, _condition, _fields, _order, expression
from python_core_projects import PROJECT_FIELD, InvalidProjectQuery, global_permission
from python_core_queries import saved_filters, saved_sort
from python_core_ranges import QueryDates
from python_tracker_xml_route import _text

TARGETS = {"ProjectQuery": ("projects", "Projects"), "ProjectAdminQuery": ("admin/projects", "Manage projects")}
INPUTS = FIELDS | {"display_type"}
DISPLAYS = {"": "Site default", "board": "Board", "list": "List"}
GROUPS = {"": "No grouping", "is_public": "Public"}
STATUS = {"": "All statuses", "1": "Active", "5": "Closed", "1|5": "Active and closed"}
ADMIN_STATUS = {**STATUS, "9": "Archived", "10": "Scheduled for deletion"}


def editable(db, caller, admin, row=None):
    if caller.admin:
        return True
    if admin or row and (row["user_id"] != caller.uid or row["visibility"] != 0):
        return False
    return global_permission(db, caller, "save_queries") or global_permission(db, caller, "manage_public_queries")


def _short(filters, fields):
    params = {"status": ""}
    for key, (op, values) in filters.items():
        raw = ("" if op == "=" else op) + "|".join(values)
        if not raw or key not in FIELDS | fields.keys() or expression(key, raw, fields) != (op, values):
            raise InvalidProjectQuery
        params[key] = raw
    return params


def actions(db, caller, session, result, *, admin=False):
    if not session or not session.query_writes or not editable(db, caller, admin):
        return ""
    kind = "ProjectAdminQuery" if admin else "ProjectQuery"
    new = f'<a href="/queries/new?type={kind}">New query</a>'
    if result.saved:
        edit = ""
        if editable(db, caller, admin, result.saved):
            edit = f'<a href="/queries/{result.saved["id"]}/edit">Edit query</a>'
        return edit + new
    try:
        fields = _fields(db) if any(k.startswith("cf_") for k in result.filters) else {}
        params = _short(result.filters, fields)
    except (ValueError, InvalidProjectQuery):
        return new
    if sum(k.startswith("cf_") for k in params) > 16 or any(len(v) > 256 or v and not v.isprintable() for v in params.values()):
        return new
    query = urlencode({"type": kind, **params, "group_by": result.group, "sort": result.sort,
                       "display_type": result.display, "c[]": list(result.selected)}, doseq=True)
    if len(query) > 8192 or len(result.selected) + len(params) + 4 > 300:
        return new
    return f'<a href="/queries/new?{escape(query)}">Save query</a>'


def _input(key, title, params, hint=""):
    return (f'<label>{escape(title)}<input type="text" name="{key}" maxlength="256" '
            f'value="{escape(params.get(key, ""))}" placeholder="{escape(hint)}"></label>')


def _serialize(filters, sort, columns, group):
    # Only validated keys and sort columns reach this writer. Quote every filter value.
    text = "---\n" if filters else "--- {}\n"
    for key, (op, values) in filters.items():
        text += f"{key}:\n  :operator: {json.dumps(op)}\n  :values:\n"
        text += "".join(f"  - {json.dumps(v, ensure_ascii=False)}\n" for v in values)
    order = None
    if sort:
        order = "---\n"
        for term in sort.split(","):
            key, _, direction = term.partition(":")
            order += f"- - {key}\n  - {direction or 'asc'}\n"
    names = "---\n" + "".join(f"- :{key}\n" for key in columns) if columns else None
    if saved_filters(text) != filters:
        raise InvalidProjectQuery
    return text, order, _text(names), group or None


class Editor:
    def __init__(self, db, caller, admin, language):
        self.admin = admin
        self.fields = _fields(db)
        self.settings = dict(db.execute("""
            SELECT name,value FROM settings WHERE name IN ('project_list_defaults','project_list_display_type')
        """))
        self.dates = QueryDates(db, caller.uid, language)

    def restore(self, row):
        """Avoid replacing a definition the form cannot reproduce exactly."""
        try:
            params = _short(saved_filters(row["filters"]), self.fields)
            params["sort"] = saved_sort(row["sort_criteria"], "")
            params["group_by"] = row["group_by"] or ""
            if row["options"] not in (None, "", "--- {}\n"):
                match = re.fullmatch(r"---\n:display_type: (list|board)\n?", row["options"])
                if not match:
                    return None
                params["display_type"] = match[1]
            if columns := _preferences(row["column_names"]):
                if "all_inline" in columns:
                    return None
                params["c[]"] = columns
            self.definition(params)
            return params
        except (InvalidProjectQuery, ValueError, OverflowError):
            return None

    def definition(self, params):
        try:
            return self._definition(params)
        except (ValueError, OverflowError) as error:
            raise InvalidProjectQuery from error

    def _definition(self, params):
        unknown = params.keys() - INPUTS - {"sort", "group_by", "c[]", "default_columns"}
        if unknown - self.fields.keys() or params.get("default_columns", "1") != "1":
            raise InvalidProjectQuery
        params.setdefault("status", "1")
        display = params.get("display_type", "list" if self.admin else "")
        group, sort = params.get("group_by", ""), params.get("sort", "")
        if display not in DISPLAYS or self.admin and display != "list" or group not in GROUPS:
            raise InvalidProjectQuery
        _order(sort, group, False)
        if "all_inline" in params.get("c[]", ()):
            raise InvalidProjectQuery
        available, selected = _columns(self.settings, params, None, self.fields)
        columns = selected if "c[]" in params and "default_columns" not in params else None
        statuses = ("1", "5", "9", "10") if self.admin else ("1", "5")
        args, filters = [], {}
        for key, raw in params.items():
            if key not in FIELDS and key not in self.fields or not raw:
                continue
            if len(raw) > 256 or not raw.isprintable():
                raise InvalidProjectQuery
            filters[key] = expression(key, raw, self.fields)
            _condition(key, filters[key], args, self.dates, self.fields, set(), (), statuses)
        if len(args) > MAX_VALUES or sum(bool(PROJECT_FIELD.fullmatch(k)) for k in filters) > 16:
            raise InvalidProjectQuery
        fields = _serialize(filters, sort, columns, group)
        controls = self._controls(params, available, selected, display, group)
        options = f"---\n:display_type: {display}\n" if display else "--- {}\n"
        return controls, fields, options

    def _controls(self, params, available, selected, display, group):
        status = params["status"]
        choices = ADMIN_STATUS if self.admin else STATUS
        controls = [
            _select("status", "Status", {status: status, **choices}, status),
            _input("name", "Project name", params, "~text to match part of a name"),
            _input("description", "Project description", params),
            _input("id", "Projects", params, "mine, bookmarks or IDs like 1|2"),
            _input("parent_id", "Parent project", params, "ID or !* for no parent"),
            _select("is_public", "Project visibility", {params.get("is_public", ""): params.get("is_public", ""),
                    "": "Any visibility", "1": "Public", "0": "Private"}, params.get("is_public", "")),
            past_date_input("created_on", "Created", params), past_date_input("updated_on", "Updated", params),
            _input("sort", "Sort by", params, "name,created_on:desc"),
            _select("group_by", "Group by", GROUPS, group),
        ]
        if self.admin:
            controls.append('<input type="hidden" name="display_type" value="list">')
        else:
            controls.append(_select("display_type", "Display", DISPLAYS, display))
        visible = [k for k, field in self.fields.items() if field["is_filter"] and field["field_format"] in
                   ("list", "string", "text", "bool", "int", "float", "date")]
        for key in visible:
            if key in params or key in visible[:64]:
                controls.append(_input(key, self.fields[key]["name"], params))
        checked = " checked" if "c[]" not in params or "default_columns" in params else ""
        controls.append(f'<label class="wide"><input type="checkbox" name="default_columns" value="1"{checked}>'
                        'Use site columns (clear to save the selection below)</label>')
        controls.append(_column_picker(available, selected, include_id=False))
        return "".join(controls)
