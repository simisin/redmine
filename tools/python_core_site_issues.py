# SPDX-License-Identifier: GPL-2.0-or-later
"""Issue tracking settings shared with Rails and the standalone issue browser."""

import re
from html import escape

from python_catalog import MAX_ROWS
from python_core_custom_fields import _list_values
from python_core_issue_columns import (
    BLOCK_COLUMNS, DEFAULT, LABELS, PRIVATE_COLUMN, RELATED_DEFAULT, TIME_COLUMNS, _preferences,
)
from python_core_issue_list import _select
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery
from python_core_site_fields import column_controls, fields, ordered_columns, position_name, yaml_array
from python_core_user_editor import YES_NO, _checks
from python_trackers_route import _id, _text

DAYS = "non_working_week_days"
COLUMNS = "issue_list_default_columns"
TOTALS = "issue_list_default_totals"
RELATED = "related_issues_default_columns"
QUERY = "default_issue_query"
OFFSET = "default_issue_due_date_offset"
NULLABLE = {OFFSET, QUERY}
DEFAULTS = {
    "cross_project_issue_relations": "0", "link_copied_issue": "ask", "copy_attachments_on_issue_copy": "ask",
    "cross_project_subtasks": "tree", "close_duplicate_issues": "1", "issue_group_assignment": "0",
    "assignee_dropdown_display_format": "users_then_groups", "default_issue_start_date_to_creation_date": "0",
    OFFSET: "", "display_subprojects_issues": "1", "issue_done_ratio": "issue_field", "issue_done_ratio_interval": "10",
    DAYS: ("6", "7"), "issues_export_limit": "500", "gantt_items_limit": "500", "gantt_months_limit": "24",
    "parent_issue_dates": "derived", "parent_issue_priority": "derived", "parent_issue_done_ratio": "derived",
    COLUMNS: DEFAULT, TOTALS: (), QUERY: "", RELATED: RELATED_DEFAULT, "display_related_issues_table_headers": "0",
}
COPY = {"ask": "Ask each time", "yes": "Always", "no": "Never"}
PARENT = {"derived": "Calculate from subtasks", "independent": "Set independently"}
WEEK = dict(zip("1234567", ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")))
OPTIONS = {
    "cross_project_issue_relations": ("Allow relations across projects", YES_NO),
    "link_copied_issue": ("Link copied issues", COPY),
    "copy_attachments_on_issue_copy": ("Copy attachments", COPY),
    "cross_project_subtasks": ("Allow subtasks in", {"": "Same project", "system": "Any project",
        "tree": "Project tree", "hierarchy": "Ancestors and descendants", "descendants": "Descendants"}),
    "close_duplicate_issues": ("Close duplicate issues", YES_NO),
    "issue_group_assignment": ("Allow assignment to groups", YES_NO),
    "assignee_dropdown_display_format": ("Assignee order", {"users_then_groups": "Users then groups",
        "groups_then_users": "Groups then users", "users_by_group": "Users by group"}),
    "default_issue_start_date_to_creation_date": ("Start new issues today", YES_NO),
    "display_subprojects_issues": ("Include subproject issues", YES_NO),
    "issue_done_ratio": ("Progress source", {"issue_field": "Issue field", "issue_status": "Issue status"}),
    "issue_done_ratio_interval": ("Progress interval", {"5": "5%", "10": "10%"}),
    "parent_issue_dates": ("Parent dates", PARENT),
    "parent_issue_priority": ("Parent priority", PARENT),
    "parent_issue_done_ratio": ("Parent progress", PARENT),
    "display_related_issues_table_headers": ("Show related issue headers", YES_NO),
}
NUMBERS = {
    OFFSET: ("Due date in days from today (blank for no default)", 0, 365000),
    "issues_export_limit": ("Issues per export", 0, 5000),
    "gantt_items_limit": ("Gantt items", 0, 500),
    "gantt_months_limit": ("Gantt months", 1, 24),
}


def choices(db, current):
    queries = {"": "None"}
    for qid, name in bounded_rows(db, """
        SELECT id,name FROM queries WHERE type='IssueQuery' AND project_id IS NULL AND visibility=2
        ORDER BY name,id""", (), MAX_ROWS):
        queries[str(_id(qid))] = _text(name, required=True)
    columns = LABELS | TIME_COLUMNS | PRIVATE_COLUMN
    totals = {k: columns[k] for k in ("estimated_hours", "estimated_remaining_hours", "spent_hours")}
    for fid, name, fmt in bounded_rows(db, """
        SELECT id,name,field_format FROM custom_fields WHERE type='IssueCustomField' AND visible=TRUE
        AND is_for_all=TRUE AND (field_format IN ('string','list','int','float','date','bool')
            OR (field_format='attachment' AND multiple=FALSE)) ORDER BY position,id""", (), MAX_ROWS - len(columns)):
        key = f"cf_{_id(fid)}"
        columns[key] = _text(name, required=True)
        if fmt in ("int", "float"):
            totals[key] = columns[key]
    related = {k: v for k, v in columns.items() if k not in ("tracker", "subject")}
    columns.update(BLOCK_COLUMNS)
    return {COLUMNS: columns, RELATED: related, TOTALS: totals, DAYS: WEEK, QUERY: queries}


def decode(name, raw):
    if name == DAYS:
        return tuple(_list_values(raw))
    if name in (COLUMNS, RELATED, TOTALS):
        return tuple(_preferences(raw))
    return raw or ""


def encode(name, value):
    if name == DAYS:
        return "---" + yaml_array([f"'{d}'" for d in value])
    return "---" + yaml_array(value) if name in (COLUMNS, RELATED, TOTALS) else value


def unchanged(name, before, after):
    return set(before) == set(after) if name in (DAYS, TOTALS) else before == after


def supported(values, options):
    if values[QUERY] not in options[QUERY] or any(values[k] not in allowed for k, (_, allowed) in OPTIONS.items()):
        return False
    return all(len(values[k]) == len(set(values[k])) and set(values[k]) <= options[k].keys()
               for k in (COLUMNS, RELATED, DAYS, TOTALS))


def controls(values, options, disabled):
    def control(key):
        if key in NUMBERS:
            label, low, high = NUMBERS[key]
            required = "" if key == OFFSET else " required"
            return (f'<label>{label}<input type="number" min="{low}" max="{high}" name="settings[{key}]" '
                    f'value="{escape(values[key])}"{required}></label>')
        label, choices = OPTIONS[key]
        return _select(f"settings[{key}]", label, choices, values[key])

    parts = ['<div class="panels">', f'<fieldset{disabled}><legend>Relations and copies</legend>']
    parts.extend(control(k) for k in ("cross_project_issue_relations", "link_copied_issue",
                 "copy_attachments_on_issue_copy", "cross_project_subtasks", "close_duplicate_issues"))
    parts.append(f'</fieldset><fieldset{disabled}><legend>Assignment and progress</legend>')
    parts.extend(control(k) for k in ("issue_group_assignment", "assignee_dropdown_display_format", "issue_done_ratio",
                 "issue_done_ratio_interval", "parent_issue_dates", "parent_issue_priority", "parent_issue_done_ratio"))
    parts.extend([f'</fieldset><fieldset{disabled}><legend>Dates and limits</legend>',
                  control("default_issue_start_date_to_creation_date"), control(OFFSET),
                  '<fieldset><legend>Non-working days</legend>', _checks(f"settings[{DAYS}][]", WEEK, values[DAYS]),
                  '</fieldset>', control("issues_export_limit"), control("gantt_items_limit"), control("gantt_months_limit"),
                  f'</fieldset><fieldset{disabled}><legend>Issue lists</legend>', control("display_subprojects_issues"),
                  _select(f"settings[{QUERY}]", "Public global default query", options[QUERY], values[QUERY]),
                  '<fieldset><legend>Totals</legend>', _checks(f"settings[{TOTALS}][]", options[TOTALS], values[TOTALS]),
                  '</fieldset></fieldset>'])
    for key, title in ((COLUMNS, "Issue columns"), (RELATED, "Subtasks and related issues")):
        parts.append(f'<fieldset{disabled}><legend>{title}</legend>')
        if key == RELATED:
            parts.extend([control("display_related_issues_table_headers"), '<p>Tracker and subject always appear.</p>'])
        parts.extend(column_controls(key, options[key], values[key]))
        parts.append('</fieldset>')
    return parts + ['</div>']


def submitted(pairs, options):
    scalars = (*OPTIONS, *NUMBERS, QUERY)
    names = {f"settings[{k}]" for k in scalars}
    names.update(position_name(k, column) for k in (COLUMNS, RELATED) for column in options[k])
    form = fields(pairs, names, [f"settings[{k}][]" for k in (DAYS, TOTALS)])
    values = {k: form[f"settings[{k}]"] for k in scalars}
    for k in (DAYS, TOTALS):
        values[k] = form[f"settings[{k}][]"]
    for k in (COLUMNS, RELATED):
        columns, errors = ordered_columns(k, options[k], form, optional=k == RELATED)
        if errors:
            return None, errors
        values[k] = columns
    if not supported(values, options):
        raise InvalidProjectQuery
    errors = []
    if len(values[DAYS]) == 7:
        errors.append("Leave at least one working day.")
    for key, (label, low, high) in NUMBERS.items():
        raw = values[key]
        if key == OFFSET and not raw:
            continue
        if not re.fullmatch("0|[1-9][0-9]{0,5}", raw) or not low <= int(raw) <= high:
            errors.append(f"{label} must be a whole number from {low} to {high}.")
    if any(len(encode(k, values[k]).encode()) > 4096 for k in (COLUMNS, RELATED, TOTALS)):
        errors.append("Choose fewer columns or totals.")
    return values, errors
