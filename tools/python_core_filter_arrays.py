# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded Rails filter arrays shared by standalone directory and work lists."""

import re
from collections import defaultdict
from html import escape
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
    return _list_pairs(pairs, allowed, extra, allow_columns, default_operator)


def _list_pairs(pairs, allowed, extra, allow_columns, default_operator):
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
        elif (name in allowed or extra and extra.fullmatch(name)) and name not in params:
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


def browser_parameters(query, pairs, options, *, columns=True, editor=False):
    """Keep canonical Rails names on links without flattening individual operands."""
    if query.count(b"&") >= (600 if editor else 300) or re.search(rb"%(?![0-9a-fA-F]{2})", query):
        raise InvalidProjectQuery
    if any("\r" in value or "\n" in value for _, value in pairs):
        raise InvalidProjectQuery
    metadata = {}
    if editor:
        for key, value in pairs:
            if key == "query[role_ids][]":
                roles = metadata.setdefault(key, [])
                if value in roles:
                    raise InvalidProjectQuery
                if value:
                    roles.append(value)
            elif key in ("query[name]", "query[description]", "query[visibility]"):
                if key in metadata:
                    raise InvalidProjectQuery
                metadata[key] = value
        pairs = [(key, value) for key, value in pairs if key not in metadata]
    params, selected, explicit = _list_pairs(pairs, options | {"set_filter"}, None, columns, None)
    if explicit is None:
        raise InvalidProjectQuery
    params.pop("set_filter", None)
    if selected:
        params["c[]"] = selected
    return params | metadata | inputs(explicit)


def inputs(explicit):
    """Use the same input names for a new selection and a stored Rails query."""
    params = {"f[]": list(explicit) or [""]}
    for field, (operator, values) in explicit.items():
        params[f"op[{field}]"] = operator
        if values != [""]:
            params[f"v[{field}][]"] = values
    return params


def array_keys(params):
    return [key for key in params if key == "f[]" or key.startswith(("op[", "v["))]


def conditions(params):
    """Return a fresh mapping because scope extraction consumes project predicates."""
    if "f[]" not in params:
        return None
    return {name: (params[f"op[{name}]"], params.get(f"v[{name}][]", [""]))
            for name in params["f[]"] if name}


def controls(params):
    """Render each value separately so literal separators and range bounds survive Apply."""
    fields = conditions(params)
    if not fields:
        return '<input type="hidden" name="f[]" value=""><span>No filters</span>'
    parts = []
    for field, (operator, values) in fields.items():
        name = escape(field)
        title = name.replace("_", " ").capitalize()
        parts.append(f'<input type="hidden" name="f[]" value="{name}">'
                     f'<input type="hidden" name="op[{name}]" value="{escape(operator)}">')
        caption = f"{title} {escape(operator)}"
        if values == [""]:
            parts.append(f"<span>{caption}</span>")
        else:
            for index, value in enumerate(values, 1):
                suffix = f" ({index})" if len(values) > 1 else ""
                parts.append(f'<label>{caption}{suffix}<input name="v[{name}][]" value="{escape(value)}"></label>')
    return "".join(parts)


def take_arrays(params):
    """Separate the structured selection from scalar options before rescoping a time list."""
    return {key: params.pop(key) for key in array_keys(params)}
