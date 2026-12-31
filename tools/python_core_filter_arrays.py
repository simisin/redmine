# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded Rails filter arrays shared by standalone directory and work lists."""

import re
from collections import defaultdict
from urllib.parse import parse_qsl


class InvalidProjectQuery(Exception):
    """Unsupported parameters must never turn into an unfiltered query."""


def list_parameters(query: bytes, allowed: set[str], extra: re.Pattern, *, allow_columns=False, default_operator=None):
    """Preserve repeated operands and distinguish no array from an empty array."""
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
        if allow_columns and name in ("c[]", "query[column_names][]"):
            if value in columns:
                raise InvalidProjectQuery
            if value:
                columns.append(value)
        elif name in ("f[]", "fields[]"):
            if fields is None:
                fields = {}
            if value in fields:
                raise InvalidProjectQuery
            if value:
                fields[value] = None
        elif match := re.fullmatch(r"(?:op|operators)\[([a-z0-9_.]+)\]", name):
            if match[1] in operators:
                raise InvalidProjectQuery
            operators[match[1]] = value
        elif match := re.fullmatch(r"(?:v|values)\[([a-z0-9_.]+)\]\[\]", name):
            values[match[1]].append(value)
        elif (name in allowed or extra.fullmatch(name)) and name not in params:
            params[name] = value
        else:
            raise InvalidProjectQuery
    if any(len(items) > 100 for items in values.values()):
        raise InvalidProjectQuery
    if default_operator is not None and fields:
        for field in fields:
            operators.setdefault(field, default_operator)
    if (operators.keys() != (fields or {}).keys() or values.keys() - operators.keys()
            or params.get("set_filter", "1") != "1"):
        raise InvalidProjectQuery
    explicit = None if fields is None else {k: (operators[k], values.get(k, [""])) for k in fields}
    return params, columns, explicit


def api_parameters(query, allowed, extra, limit):
    """Keep list options separate from explicit project, issue and time entry predicates."""
    params, _, explicit = list_parameters(query, allowed | {"set_filter"}, extra)
    params.pop("set_filter", None)
    if explicit is None:
        if len(query) > 2048 or len(params.keys() & allowed) > limit or len(params.keys() - allowed) > 16:
            raise InvalidProjectQuery
    elif params.keys() - {"project_id", "include", "sort", "offset", "page", "limit", "nometa", "group_by"}:
        raise InvalidProjectQuery
    return params, explicit
