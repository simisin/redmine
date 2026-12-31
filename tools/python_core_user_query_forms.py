# SPDX-License-Identifier: GPL-2.0-or-later
"""Administrator-only directory searches shared by the browser and Rails."""

from html import escape
from urllib.parse import urlencode

from python_core_date_controls import past_date_input
from python_core_issue_columns import _preferences
from python_core_issue_list import _column_picker, _select
from python_core_locale import label
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery
from python_core_queries import CUSTOM_FIELD, custom_expression, query_scope, saved_filters, saved_sort
from python_core_query_writes import directory_definition
from python_core_text import text_expression
from python_core_user_export import BASE, MAX_COLUMNS, _columns
from python_core_user_query import FILTERS, _short, user_query
from python_tracker_xml_route import _text

INPUTS = FILTERS | {"name"}
STATES = {"1": "Active", "2": "Registered", "3": "Locked", "*": "All statuses"}
STRINGS = {"name": "Name, login or email", "login": "Login", "firstname": "First name",
           "lastname": "Last name", "mail": "Email"}


def actions(db, caller, params, saved, writable, editor, explicit):
    links = []
    if writable:
        new = '<a href="/queries/new?type=UserQuery">New query</a>'
        if saved:
            links.extend([f'<a href="/queries/{saved["id"]}/edit">Edit query</a>', new])
        else:
            fields = editor.prefill(params, explicit)
            if fields is None:
                links.append(new)
            else:
                query = urlencode({"type": "UserQuery", **fields})
                links.append(f'<a href="/queries/new?{escape(query)}">Save query</a>' if len(query) <= 8192 else new)
    where, args = query_scope("UserQuery", caller, set())
    for qid, name in db.execute("SELECT q.id,q.name" + where + " ORDER BY q.name,q.id LIMIT 100", args):
        links.append(f'<a href="/users?query_id={qid}">{escape(_text(name, required=True))}</a>')
    return '<nav class="toolbar" aria-label="Saved user queries">' + "".join(links) + "</nav>" if links else ""


def _input(key, title, params, hint=""):
    return (f'<label>{escape(title)}<input type="text" name="{key}" maxlength="256" '
            f'value="{escape(params.get(key, ""))}" placeholder="{escape(hint)}"></label>')


def _choice(key, title, choices, value):
    return _select(key, title, {value: value, **choices}, value)


class Editor:
    def __init__(self, db, caller, language, *, filters_only=False):
        self.db, self.caller, self.language = db, caller, language
        settings = dict(db.execute("SELECT name,value FROM settings WHERE name IN ('user_format','twofa')"))
        self.defaults, _ = _columns(db, [], settings)
        self.available = {k: label("en", "field_" + k.split(".")[0]) for k in BASE}
        if settings.get("twofa", "1") in ("1", "2", "3"):
            self.available["twofa_scheme"] = label("en", "field_twofa_scheme")
        self.custom = {}
        fields = "SELECT id,name,field_format,is_filter FROM custom_fields WHERE type='UserCustomField'"
        if filters_only:
            fields += " AND is_filter=TRUE"
        for fid, name, kind, enabled in bounded_rows(db, fields + " ORDER BY position,id", ()):
            key = f"cf_{fid}"
            if kind in ("string", "text", "link", "progressbar", "list", "int", "float", "date", "bool",
                        "enumeration", "attachment"):
                self.available[key] = _text(name, required=True)
            if enabled and kind in ("string", "text", "list", "int", "float", "date", "bool"):
                self.custom[key] = kind

    def _expression(self, key, raw):
        if key == "name":
            op, values = text_expression(raw, "text")
            # The combined name search takes one literal, including any vertical bars.
            return ("~" if op == "=" else op), ["|".join(values)]
        if key in self.custom:
            return custom_expression(self.custom[key], raw)
        if key in FILTERS:
            return _short(key, raw)
        raise InvalidProjectQuery

    def _compact(self, filters):
        params = {"status": ""}
        for key, (op, values) in filters.items():
            raw = ("" if op == "=" else op) + "|".join(values)
            if not raw or self._expression(key, raw) != (op, values):
                raise InvalidProjectQuery
            params[key] = raw
        return params

    def prefill(self, params, explicit):
        """Offer Save only when the editor can reproduce the selected rows."""
        fields = {k: v for k, v in params.items() if k in INPUTS or k == "sort" or CUSTOM_FIELD.fullmatch(k)}
        if explicit is not None:
            try:
                fields.update(self._compact(explicit))
            except (InvalidProjectQuery, ValueError, OverflowError):
                return None
        if params.get("name", "").strip():
            fields["name"] = "~" + params["name"]
        elif "name" in params and (explicit is None or "name" not in explicit):
            fields.pop("name", None)
        if params.get("group_id", "").strip():
            fields["is_member_of_group"] = params["group_id"]
        if any(len(v) > 256 or not v.isprintable() for v in fields.values() if v):
            return None
        return fields

    def restore(self, row):
        """Keep the full stored definition when any part cannot round-trip."""
        if row["group_by"] or row["options"] not in (None, "", "--- {}\n", "---\n:display_type: list\n"):
            return None
        try:
            filters = saved_filters(row["filters"]) if row["filters"] is not None else {"status": ("=", ["1"])}
            params = self._compact(filters)
            params["sort"] = saved_sort(row["sort_criteria"], "login", user_query=True)
            if columns := _preferences(row["column_names"]):
                params["c[]"] = columns
            self.definition(params)
            return params
        except (InvalidProjectQuery, ValueError, OverflowError):
            return None

    def definition(self, params):
        if params.keys() - INPUTS - self.custom.keys() - {"sort", "c[]", "default_columns"}:
            raise InvalidProjectQuery
        columns = params.get("c[]", self.defaults)
        if (len(columns) > MAX_COLUMNS or len(set(columns)) != len(columns) or set(columns) - self.available.keys()
                or params.get("default_columns", "1") != "1"):
            raise InvalidProjectQuery
        sort = params.setdefault("sort", "login")
        params.setdefault("status", "1")
        filters = {}
        try:
            for key, value in params.items():
                if key in ("sort", "c[]", "default_columns") or not value:
                    continue
                if len(value) > 256 or not value.isprintable():
                    raise InvalidProjectQuery
                filters[key] = self._expression(key, value)
            # Reuse the actual predicate builder so editor and result validation stay aligned.
            user_query(self.db, self.caller, {"sort": sort}, self.language, explicit=filters)
            defaults = "default_columns" in params or columns == self.defaults
            fields = directory_definition(filters, sort, None if defaults else columns)
        except (ValueError, OverflowError) as error:
            raise InvalidProjectQuery from error
        return self._controls(params, columns), fields, None

    def filter_controls(self, params, *, editing=False):
        controls = [_choice("admin", "Administrator", {"": "Either", "1": "Yes", "0": "No"}, params.get("admin", ""))]
        for key, title in STRINGS.items():
            if key != "name" or editing:
                controls.append(_input(key, title, params, "Contains text" if key == "name" else "Exact or ~partial"))
        for key, title in (("auth_source_id", "Authentication source"), ("is_member_of_group", "Group")):
            controls.append(_input(key, title, params, "IDs like 1|2, * for any, !* for none"))
        if "twofa_scheme" in self.available:
            controls.append(_input("twofa_scheme", "Two-factor authentication", params, "totp, * or !*"))
        controls.extend([past_date_input("created_on", "Created", params),
                         past_date_input("last_login_on", "Last sign-in", params)])
        for index, key in enumerate(self.custom):
            if index < 64 or key in params:
                controls.append(_input(key, self.available[key], params))
        return "".join(controls)

    def _controls(self, params, columns):
        controls = [
            _choice("status", "Status", {"": "No status filter", **STATES}, params["status"]),
            self.filter_controls(params, editing=True),
            _input("sort", "Sort by", params, "lastname,firstname,login"),
        ]
        checked = " checked" if "c[]" not in params or "default_columns" in params else ""
        controls.append(f'<label class="wide"><input type="checkbox" name="default_columns" value="1"{checked}>'
                        'Use default columns (clear to save the selection below)</label>')
        selected = {key: self.available[key] for key in columns}
        controls.append(_column_picker(self.available, selected, include_id=False))
        return "".join(controls)
