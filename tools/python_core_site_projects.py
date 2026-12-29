# SPDX-License-Identifier: GPL-2.0-or-later
"""Site-wide defaults for new projects and the project directory."""

import re
from html import escape

from python_catalog import MAX_ROWS
from python_core_custom_fields import _list_values
from python_core_issue_columns import _preferences
from python_core_issue_list import _select
from python_core_membership_writes import bounded_rows
from python_core_project_query import COLUMNS, DEFAULT_COLUMNS
from python_core_project_writes import DEFAULT_MODULES, tracker_defaults
from python_core_projects import InvalidProjectQuery
from python_core_time_html import _hidden
from python_core_user_editor import YES_NO
from python_core_writes import unique_fields
from python_trackers_route import _id, _text

MODULES = "default_projects_modules"
TRACKERS = "default_projects_tracker_ids"
COLUMNS_KEY = "project_list_defaults"
DEFAULTS = {
    "default_projects_public": "1", MODULES: tuple(DEFAULT_MODULES), TRACKERS: None,
    "new_project_user_role_id": "", "sequential_project_identifiers": "0",
    "project_list_display_type": "board", COLUMNS_KEY: tuple(DEFAULT_COLUMNS), "default_project_query": "",
}
LABELS = {
    "default_projects_public": "Public by default", "sequential_project_identifiers": "Sequential project identifiers",
    "new_project_user_role_id": "Role for a non-administrator who creates a project",
    "project_list_display_type": "Project directory layout", "default_project_query": "Default project query",
}


def choices(db):
    def options(sql):
        return {str(_id(key)): _text(name, required=True) for key, name in bounded_rows(db, sql, (), MAX_ROWS)}

    fields = options("""SELECT id,name FROM custom_fields WHERE type='ProjectCustomField'
                        AND visible=TRUE ORDER BY position,id""")
    return {
        "default_projects_public": YES_NO, "sequential_project_identifiers": YES_NO,
        MODULES: {k: k.replace("_", " ").capitalize() for k in DEFAULT_MODULES},
        TRACKERS: options("SELECT id,name FROM trackers ORDER BY position,id"),
        "new_project_user_role_id": {"": "First available role", **options(
            "SELECT id,name FROM roles WHERE builtin=0 ORDER BY position,id")},
        "project_list_display_type": {"board": "Board", "list": "List"},
        COLUMNS_KEY: COLUMNS | {"cf_" + k: v for k, v in fields.items()},
        "default_project_query": {"": "None", **options(
            "SELECT id,name FROM queries WHERE type='ProjectQuery' AND visibility=2 AND project_id IS NULL ORDER BY name,id")},
    }


def decode(name, raw):
    if name == MODULES:
        return tuple(_list_values(raw))
    if name == TRACKERS:
        return tracker_defaults(raw)
    if name == COLUMNS_KEY:
        # Setting.set_from_params uses a symbol key. The installation default uses a string key.
        match = re.fullmatch(r"--- *\n:?column_names:\s*\n((?:- :?[a-z][a-z0-9_]*\n)+)", raw)
        if not match:
            raise ValueError("Unsupported project directory defaults")
        return tuple(_preferences("---\n" + match[1]))
    return raw


def unchanged(name, before, after):
    # Checkboxes follow the live catalog order, which can differ from the saved order.
    if name in (MODULES, TRACKERS) and before is not None and after is not None:
        return set(before) == set(after)
    return before == after


def encode(name, value):
    # Only identifiers from the current catalogs reach this encoder. Numeric IDs are Rails strings.
    if name == COLUMNS_KEY:
        return "---\ncolumn_names:\n" + "".join(f"- {key}\n" for key in value)
    if name in (MODULES, TRACKERS):
        if value is None:
            return "---\n"
        if not value:
            return "--- []\n"
        return "---\n" + "".join(f"- '{key}'\n" if name == TRACKERS else f"- {key}\n" for key in value)
    return value


def supported(values, options):
    for key, value in values.items():
        if key == TRACKERS and value is None:
            continue
        items = value if isinstance(value, tuple) else (value,)
        if len(items) != len(set(items)) or len(items) > MAX_ROWS or set(items) - options[key].keys():
            return False
    return True


def _position(key):
    return f"settings[project_list_defaults][column_names][{key}]"


def _multi(key):
    return f"settings[{key}][]"


def controls(values, options, disabled):
    def select(key):
        return _select(f"settings[{key}]", LABELS[key], options[key], values[key])

    parts = ['<div class="panels">', f'<fieldset{disabled}><legend>New projects</legend>',
             select("default_projects_public"), select("sequential_project_identifiers"), select("new_project_user_role_id")]
    for key, title in ((MODULES, "Modules"), (TRACKERS, "Trackers")):
        selected = values[key]
        parts.extend([f'<fieldset{disabled}><legend>{title}</legend>', _hidden(_multi(key), ""), '<div class="choices">'])
        choices = options[key]
        if key == TRACKERS:
            choices = {"*": "All current and future trackers"} | choices
            if selected is None:
                selected = ("*",)
        for item, label in choices.items():
            mark = " checked" if item in selected else ""
            parts.append(f'<label><input type="checkbox" name="{_multi(key)}" value="{item}"{mark}>{escape(label)}</label>')
        parts.append('</div></fieldset>')
    parts.extend(['</fieldset>', f'<fieldset{disabled}><legend>Project directory</legend>',
                  select("project_list_display_type"), select("default_project_query"),
                  '<p>Number the columns in display order. Leave a field blank to hide that column.</p>'])
    positions = {key: index for index, key in enumerate(values[COLUMNS_KEY], 1)}
    for key, label in options[COLUMNS_KEY].items():
        parts.append(f'<label>{escape(label)}<input type="number" min="1" max="{MAX_ROWS}" name="{_position(key)}" '
                     f'value="{positions.get(key, "")}"></label>')
    return parts + ['</fieldset></div>']


def submitted(pairs, options):
    lists = {_multi(key): [] for key in (MODULES, TRACKERS)}
    for key, value in pairs:
        if key in lists:
            lists[key].append(value)
    scalar = unique_fields([(key, value) for key, value in pairs if key not in lists])
    columns = options[COLUMNS_KEY]
    if scalar.keys() != {f"settings[{key}]" for key in LABELS} | {_position(key) for key in columns}:
        raise InvalidProjectQuery
    values = {k: scalar[f"settings[{k}]"] for k in LABELS}
    for key in (MODULES, TRACKERS):
        items = lists[_multi(key)]
        if not items or items[0] != "" or "" in items[1:]:
            raise InvalidProjectQuery
        values[key] = tuple(items[1:])
    if values[TRACKERS] == ("*",):
        values[TRACKERS] = None
    elif "*" in values[TRACKERS]:
        return None, ["Select all current and future trackers or choose individual trackers."]
    positions = {}
    for key in columns:
        position = scalar[_position(key)]
        if not position:
            continue
        if not re.fullmatch(r"[1-9][0-9]{0,2}", position) or int(position) > MAX_ROWS or int(position) in positions:
            return None, [f"Use unique column positions from 1 to {MAX_ROWS}."]
        positions[int(position)] = key
    if not positions:
        return None, ["Choose at least one project column."]
    values[COLUMNS_KEY] = tuple(positions[n] for n in sorted(positions))
    if not supported(values, options):
        raise InvalidProjectQuery
    if len(encode(COLUMNS_KEY, values[COLUMNS_KEY]).encode()) > 4096:
        return None, ["Choose fewer columns."]
    return values, []
