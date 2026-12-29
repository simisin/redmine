# SPDX-License-Identifier: GPL-2.0-or-later
"""Complete, bounded setting forms with checkbox groups and ordered columns."""

import re
from html import escape

from python_catalog import MAX_ROWS
from python_core_projects import InvalidProjectQuery
from python_core_writes import unique_fields


def fields(pairs, names, groups):
    lists = {key: [] for key in groups}
    scalar = []
    for key, value in pairs:
        if key in lists:
            lists[key].append(value)
        else:
            scalar.append((key, value))
    values = unique_fields(scalar)
    if values.keys() != set(names):
        raise InvalidProjectQuery
    for key, items in lists.items():
        if not items or items[0] != "" or "" in items[1:] or len(set(items)) != len(items):
            raise InvalidProjectQuery
        values[key] = tuple(items[1:])
    return values


def position_name(setting, key):
    return f"settings[{setting}][column_names][{key}]"


def column_controls(setting, choices, selected):
    positions = {key: index for index, key in enumerate(selected, 1)}
    parts = ['<p>Number the columns in display order. Leave a field blank to hide that column.</p>']
    for key, label in choices.items():
        parts.append(f'<label>{escape(label)}<input type="number" min="1" max="{MAX_ROWS}" '
                     f'name="{position_name(setting, key)}" value="{positions.get(key, "")}"></label>')
    return parts


def ordered_columns(setting, choices, form, *, optional=False):
    positions = {}
    for key in choices:
        position = form[position_name(setting, key)]
        if not position:
            continue
        if not re.fullmatch(r"[1-9][0-9]{0,2}", position) or int(position) > MAX_ROWS or int(position) in positions:
            return None, [f"Use unique column positions from 1 to {MAX_ROWS}."]
        positions[int(position)] = key
    if not positions and not optional:
        return None, ["Choose at least one column."]
    return tuple(positions[n] for n in sorted(positions)), []


def yaml_array(items):
    # Only allowlisted identifiers from the live form catalogs reach storage.
    return "\n" + "".join(f"- {key}\n" for key in items) if items else " []\n"


def service_key(name, present):
    hint = "Leave blank to keep the saved key." if present else "Set a key before enabling the service."
    return (f'<label>New service key<input type="password" name="settings[{name}]" autocomplete="new-password" '
            f'minlength="20" maxlength="255"></label><p>{hint} Use 20 to 255 visible ASCII characters.</p>')


def validate_key(values, prefix, present):
    name = prefix + "_key"
    if not values[name]:
        del values[name]
        if not present and values[prefix + "_enabled"] == "1":
            return ["Supply a service key before enabling the service."]
    elif not re.fullmatch(r"[!-~]{20,255}", values[name]):
        return ["Use 20 to 255 visible ASCII characters for the service key."]
    return []


def multiline(values, names):
    for name in names:
        text = values[name].replace("\r\n", "\n").replace("\r", "\n")
        if len(text.encode()) > 16384 or any(not c.isprintable() and c not in "\n\t" for c in text):
            return ["Use at most 16 KiB per text field without control characters."]
        values[name] = text
    return []
