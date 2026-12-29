# SPDX-License-Identifier: GPL-2.0-or-later
"""Time entry policies, list columns and aggregate settings."""

import re
from html import escape

from python_catalog import MAX_ROWS
from python_core_custom_fields import _list_values
from python_core_issue_list import _select
from python_core_locale import label
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery
from python_core_site_fields import column_controls, fields, ordered_columns, position_name, yaml_array
from python_core_time_columns import COLUMN_KEYS, DEFAULT_COLUMNS, read_lists
from python_core_user_editor import YES_NO, _checks
from python_trackers_route import _id, _text

REQUIRED = "timelog_required_fields"
MAXIMUM = "timelog_max_hours_per_day"
LIST = "time_entry_list_defaults"
REQUIRED_INPUT = f"settings[{REQUIRED}][]"
TOTALS_INPUT = f"settings[{LIST}][totalable_names][]"
NULLABLE = set()
DEFAULTS = {
    REQUIRED: (), MAXIMUM: "999", "timelog_accept_0_hours": "1", "timelog_accept_future_dates": "1",
    "timelog_accept_closed_issues": "1", LIST: (tuple(DEFAULT_COLUMNS), ("hours",)),
}
REQUIREMENTS = {"issue_id": "Issue", "comments": "Comment"}
LABELS = {"timelog_accept_0_hours": "Allow zero hours", "timelog_accept_future_dates": "Allow future dates",
          "timelog_accept_closed_issues": "Allow time on closed issues"}


def choices(db, current):
    columns = {key: label("en", title) for key, title in COLUMN_KEYS.items()}
    totals = {"hours": columns["hours"]}
    owners = {"ProjectCustomField": ("project.", "Project"), "IssueCustomField": ("issue.", "Issue"),
              "TimeEntryCustomField": ("", "Time entry")}
    rows = bounded_rows(db, """
        SELECT id,type,name,field_format FROM custom_fields WHERE visible=TRUE
        AND type IN ('TimeEntryCustomField','ProjectCustomField','IssueCustomField')
        AND (type!='IssueCustomField' OR is_for_all=TRUE)
        AND field_format IN ('string','text','int','float','date','list','bool')
        ORDER BY position,id""", (), MAX_ROWS)
    for fid, kind, name, fmt in rows:
        prefix, owner = owners[kind]
        key = f"{prefix}cf_{_id(fid)}"
        columns[key] = f"{owner} / {_text(name, required=True)}"
        if kind != "IssueCustomField" and fmt in ("int", "float"):
            totals[key] = columns[key]
    return columns, totals


def decode(name, raw):
    if name == REQUIRED:
        return tuple(_list_values(raw))
    if name == LIST:
        lists = read_lists(raw)
        return tuple(lists.get("column_names") or DEFAULT_COLUMNS), tuple(lists.get("totalable_names", ["hours"]))
    return raw


def encode(name, value):
    if name == LIST:
        columns, totals = value
        return "---\ncolumn_names:" + yaml_array(columns) + "totalable_names:" + yaml_array(totals)
    return "---" + yaml_array(value) if name == REQUIRED else value


def unchanged(name, before, after):
    if name == LIST:
        return before[0] == after[0] and set(before[1]) == set(after[1])
    return set(before) == set(after) if name == REQUIRED else before == after


def supported(values, options):
    def known(items, available):
        return len(items) <= MAX_ROWS and len(items) == len(set(items)) and set(items) <= available.keys()

    columns, totals = values[LIST]
    return (all(values[key] in YES_NO for key in LABELS) and known(values[REQUIRED], REQUIREMENTS)
            and known(columns, options[0]) and known(totals, options[1]))


def controls(values, options, disabled):
    columns, totals = values[LIST]
    parts = ['<div class="panels">', f'<fieldset{disabled}><legend>Time entries</legend>',
             '<fieldset><legend>Required fields</legend>', _checks(REQUIRED_INPUT, REQUIREMENTS, values[REQUIRED]),
             '</fieldset>', '<label>Maximum hours per day (0 for no limit)'
             f'<input type="number" min="0" max="999999999" name="settings[{MAXIMUM}]" '
             f'value="{escape(values[MAXIMUM])}" required></label>']
    for key, title in LABELS.items():
        parts.append(_select(f"settings[{key}]", title, YES_NO, values[key]))
    parts.extend(['<fieldset><legend>Totals</legend>', _checks(TOTALS_INPUT, options[1], totals), '</fieldset></fieldset>',
                  f'<fieldset{disabled}><legend>Time entry columns</legend>'])
    parts.extend(column_controls(LIST, options[0], columns))
    return parts + ['</fieldset></div>']


def submitted(pairs, options):
    names = {f"settings[{key}]" for key in (*LABELS, MAXIMUM)}
    names.update(position_name(LIST, key) for key in options[0])
    form = fields(pairs, names, [REQUIRED_INPUT, TOTALS_INPUT])
    values = {key: form[f"settings[{key}]"] for key in (*LABELS, MAXIMUM)}
    columns, errors = ordered_columns(LIST, options[0], form)
    if errors:
        return None, errors
    values[REQUIRED] = form[REQUIRED_INPUT]
    values[LIST] = columns, form[TOTALS_INPUT]
    if not supported(values, options):
        raise InvalidProjectQuery
    if len(encode(LIST, values[LIST]).encode()) > 4096:
        return None, ["Choose fewer columns or totals."]
    if not re.fullmatch(r"0|[1-9][0-9]{0,8}", values[MAXIMUM]):
        return values, ["Use a whole number between 0 and 999999999 for maximum hours per day."]
    return values, []
