# SPDX-License-Identifier: GPL-2.0-or-later
"""Translate Redmine's administrator UserQuery into bounded SQLite predicates."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from urllib.parse import parse_qsl

from python_core_auth import Caller
from python_core_projects import InvalidProjectQuery
from python_core_queries import CUSTOM_FIELD, custom_condition, saved_filters, saved_query, saved_sort
from python_core_ranges import QueryDates, range_condition, short_filter
from python_core_text import text_expression, text_match

STRINGS = {"login", "firstname", "lastname", "mail"}
DATES = {"created_on", "last_login_on"}
LISTS = {"status", "admin", "auth_source_id", "is_member_of_group", "twofa_scheme"}
FILTERS = STRINGS | DATES | LISTS
INDEX_PARAMETERS = FILTERS | {"name", "group_id", "sort", "include", "limit", "offset", "page", "nometa", "query_id"}
COLUMNS = {name: "u." + name for name in (
    "login", "firstname", "lastname", "admin", "status", "created_on", "updated_on",
    "last_login_on", "passwd_changed_on", "twofa_scheme",
)}
COLUMNS.update({"auth_source.name": "a.name", "mail": "e.address"})


def index_parameters(query: bytes, target: str):
    """Parse Rails user filters without collapsing repeated values or an explicit empty list."""
    allowed = INDEX_PARAMETERS | {"set_filter", "group_by"}
    if target != "api":
        allowed -= {"include", "nometa"}
    if target == "csv":
        allowed.update({"query_name", "encoding", "field_separator", "per_page"})
    if len(query) > 8192 or re.search(rb"%(?![0-9a-fA-F]{2})", query):
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl(query.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=300, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    params, columns, fields, operators, values = {}, [], None, {}, defaultdict(list)
    aliases = {}
    for name, value in pairs:
        root = name.partition("[")[0]
        canonical = {"fields": "f", "operators": "op", "values": "v", "query": "c"}.get(root, root)
        if aliases.setdefault(canonical, root) != root:
            raise InvalidProjectQuery
        if "\0" in value:
            raise InvalidProjectQuery
        if target == "csv" and name in ("c[]", "query[column_names][]"):
            if value in columns:
                raise InvalidProjectQuery
            if value:
                columns.append(value)
        elif name in ("f[]", "fields[]"):
            if fields is None:
                fields = set()
            if value in fields:
                raise InvalidProjectQuery
            if value:
                fields.add(value)
        elif match := re.fullmatch(r"(?:op|operators)\[([a-z0-9_]+)\]", name):
            if match[1] in operators:
                raise InvalidProjectQuery
            operators[match[1]] = value
        elif match := re.fullmatch(r"(?:v|values)\[([a-z0-9_]+)\]\[\]", name):
            values[match[1]].append(value)
        elif (name in allowed or CUSTOM_FIELD.fullmatch(name)) and name not in params:
            params[name] = value
        else:
            raise InvalidProjectQuery
    if any(len(items) > 100 for items in values.values()):
        raise InvalidProjectQuery
    if (operators.keys() != (fields or set()) or values.keys() - operators.keys()
            or params.get("field_separator", "") not in ("", ",", ";", ".")
            or params.get("group_by") or params.get("set_filter", "1") != "1"):
        raise InvalidProjectQuery
    explicit = None if fields is None else {k: (v, values.get(k, [""])) for k, v in operators.items()}
    if explicit is not None:
        # Legacy parameters replace these predicates. Do not resurrect them in navigation.
        for legacy, field in (("name", "name"), ("group_id", "is_member_of_group")):
            if params.get(legacy, "").strip():
                explicit.pop(field, None)
    elif target == "html" and params.get("set_filter") == "1":
        # Browsers submit unused optional inputs as empty strings.
        params = {k: v for k, v in params.items() if v or not (k in FILTERS or CUSTOM_FIELD.fullmatch(k))}
    if target == "html" and explicit is None and "query_id" not in params:
        group = params.pop("group_id", "")
        if group.strip():
            if not _valid_id(group):
                raise InvalidProjectQuery
            params["is_member_of_group"] = group
    params.pop("set_filter", None)
    params.pop("group_by", None)
    return params, columns, explicit


def filter_pairs(explicit):
    """Rebuild Rails form values for navigation, including the unfiltered state."""
    if explicit is None:
        return
    if not explicit:
        yield "f[]", ""
    for field, (op, values) in explicit.items():
        yield "f[]", field
        yield f"op[{field}]", op
        for value in values:
            yield f"v[{field}][]", value


def _order(sort: str) -> tuple[str, str]:
    joins = ""
    terms = {}
    for term in sort.split(","):
        key, _, direction = term.partition(":")
        if key not in COLUMNS or direction not in ("", "asc", "desc") or key in terms or len(terms) >= 3:
            raise InvalidProjectQuery
        terms[key] = COLUMNS[key] + (" DESC" if direction == "desc" else " ASC")
    if "auth_source.name" in terms:
        joins += " LEFT JOIN auth_sources a ON a.id=u.auth_source_id"
    if "mail" in terms:
        joins += " LEFT JOIN email_addresses e ON e.user_id=u.id AND e.is_default=TRUE"
    return joins, ", ".join(terms.values())


def _choice(column: str, op: str, values: list[str], args: list) -> str:
    if not 1 <= len(values) <= 100 or not all(v.strip() and "\0" not in v for v in values):
        raise ValueError("Invalid list values")
    marks = ",".join("?" for _ in values)
    args.extend(values)
    if op == "!":
        return f"({column} IS NULL OR {column} NOT IN ({marks}))"
    if op != "=":
        raise ValueError("Invalid list operator")
    return f"{column} IN ({marks})"


def _list_filter(field: str, op: str, values: list[str], args: list) -> str:
    present = op in ("*", "!*")
    if present and (values != [""] or field == "admin"):
        raise ValueError("Invalid presence test")
    if field == "is_member_of_group":
        if present:
            condition = "g.group_id IN (SELECT id FROM users WHERE type='Group')"
        else:
            if op not in ("=", "!") or not all(_valid_id(v) for v in values):
                raise ValueError("Invalid group")
            condition = _choice("g.group_id", "=", values, args)
        negate = "NOT " if op.startswith("!") else ""
        return f"{negate}EXISTS (SELECT 1 FROM groups_users g WHERE g.user_id=u.id AND {condition})"
    if present:
        return f"u.{field} IS " + ("NOT NULL" if op == "*" else "NULL")
    if field == "status" and not all(v in ("1", "2", "3") for v in values):
        raise ValueError("Invalid user status")
    if field == "admin" and values not in (["0"], ["1"]):
        raise ValueError("Invalid administrator flag")
    if field == "auth_source_id" and not all(_valid_id(v) for v in values):
        raise ValueError("Invalid authentication source")
    return _choice("u." + field, op, values, args)


def _valid_id(value: str) -> bool:
    return bool(re.fullmatch(r"[1-9][0-9]{0,18}", value)) and int(value) <= 2**63 - 1


def _string_filter(field: str, op: str, values: list[str], args: list) -> str:
    if field == "name":
        if op in ("*", "!*") and values == [""]:
            return "TRUE" if op == "*" else "FALSE"
        if op not in ("~", "!~", "*~", "^", "$"):
            raise ValueError("Unsupported combined name operator")
        matches = [text_match("u." + key, op, values, args) for key in ("login", "firstname", "lastname")]
        address = text_match("m.address", op.removeprefix("!"), values, args)
        negate = "NOT " if op == "!~" else ""
        matches.append(f"{negate}EXISTS (SELECT 1 FROM email_addresses m WHERE m.user_id=u.id AND {address})")
        return "(" + (" AND " if negate else " OR ").join(matches) + ")"
    column = "m.address" if field == "mail" else "u." + field
    missing_mail = field == "mail" and op == "!*"
    if op in ("=", "!"):
        clause = _choice(column, op, values, args)
    else:
        clause = text_match(column, "*" if missing_mail else op, values, args)
    if field == "mail":
        # Rails tests each address independently, including secondary addresses.
        negate = "NOT " if missing_mail else ""
        return f"{negate}EXISTS (SELECT 1 FROM email_addresses m WHERE m.user_id=u.id AND {clause})"
    return clause


def _short(field: str, value: str) -> tuple[str, list[str]]:
    if field in STRINGS:
        return text_expression(value, "string")
    return short_filter("date_past" if field in DATES else "list", value)


def user_query(db: sqlite3.Connection, caller: Caller, params: dict, language: bytes,
               *, explicit: dict | None = None) -> tuple[str, list, str]:
    """Apply saved, structured or short filters, followed by UsersController's legacy overrides."""
    dates = QueryDates(db, caller.uid, language)
    sort = "login"
    custom = {key: value for key, value in params.items() if CUSTOM_FIELD.fullmatch(key)}
    if (explicit is not None or "query_id" in params) and (custom or FILTERS & params.keys()):
        raise InvalidProjectQuery
    if "query_id" in params:
        if explicit is not None:
            raise InvalidProjectQuery
        row = saved_query(db, "UserQuery", params["query_id"], None, caller, {})
        if row["group_by"]:
            raise InvalidProjectQuery
        filters = saved_filters(row["filters"]) if row["filters"] is not None else {"status": ("=", ["1"])}
        sort = saved_sort(row["sort_criteria"], sort, user_query=True)
    elif explicit is not None:
        filters = explicit.copy()
    else:
        filters = {"status": ("=", ["1"]), **custom}
        try:
            filters.update({k: _short(k, v) for k, v in params.items() if k in FILTERS})
        except ValueError as error:
            raise InvalidProjectQuery from error
    if params.get("name", "").strip():
        filters["name"] = ("~", [params["name"]])
    if params.get("group_id", "").strip():
        filters["is_member_of_group"] = ("=", [params["group_id"]])
    sort = params.get("sort", sort)
    joins, order = _order(sort)
    if "twofa_scheme" in filters or "twofa_scheme" in sort:
        setting = db.execute("SELECT value FROM settings WHERE name='twofa'").fetchone()
        if setting and setting[0] not in ("1", "2", "3"):
            raise InvalidProjectQuery
    clauses = ["u.type='User'", "u.status<>0"]
    args = []
    try:
        if sum(key.startswith("cf_") for key in filters) > 16:
            raise InvalidProjectQuery
        for field, expression in filters.items():
            if match := CUSTOM_FIELD.fullmatch(field):
                definition = db.execute("""
                    SELECT id,is_filter,field_format FROM custom_fields WHERE type='UserCustomField' AND id=?
                """, (match[1],)).fetchone()
                if not definition:
                    raise InvalidProjectQuery
                prefix, condition = custom_condition(definition, expression, args, dates)
                clauses.append(f"""{prefix}EXISTS (
                    SELECT 1 FROM custom_fields f LEFT JOIN custom_values v ON v.custom_field_id=f.id
                      AND v.customized_type='Principal' AND v.customized_id=u.id
                    WHERE f.id=? AND ({condition}))""")
                continue
            op, values = expression
            if field in STRINGS or field == "name":
                clauses.append(_string_filter(field, op, values, args))
            elif field in LISTS:
                clauses.append(_list_filter(field, op, values, args))
            elif field in DATES:
                clauses.append(range_condition("date_past", "u." + field, op, values, args, dates, timestamp=True))
            else:
                raise InvalidProjectQuery
    except (ValueError, OverflowError) as error:
        raise InvalidProjectQuery from error
    return " FROM users u" + joins + " WHERE " + " AND ".join(clauses), args, order
