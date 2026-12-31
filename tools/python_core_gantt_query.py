# SPDX-License-Identifier: GPL-2.0-or-later
"""Schedule filters and Rails IssueQuery display options shared by charts and forms."""

import re
from datetime import date
from decimal import Decimal
from html import escape
from urllib.parse import urlencode

from python_core_projects import InvalidProjectQuery
from python_core_user_preferences import _sections

OPTIONS = ("year", "month", "months", "zoom")
RANGES = {"start_date": "Start date", "due_date": "Due date", "estimated_hours": "Estimated hours",
          "done_ratio": "Stored completion (%)"}
BOUNDS = ("min", "max")
RANGE_INPUTS = tuple(f"{key}_{bound}" for key in RANGES for bound in BOUNDS)
DISPLAY = {"draw_relations": "Dependency arrows", "draw_progress_line": "Progress line",
           "draw_selected_columns": "Issue columns"}
DEFAULTS = {"draw_relations": "1", "draw_progress_line": "0", "draw_selected_columns": "0"}


def _range_value(key, value):
    if key in ("start_date", "due_date"):
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            try:
                return date.fromisoformat(value)
            except ValueError as error:
                raise InvalidProjectQuery from error
    elif key == "done_ratio":
        if re.fullmatch(r"[0-9]{1,3}", value) and int(value) <= 100:
            return int(value)
    elif re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,12})?", value):
        return Decimal(value)
    raise InvalidProjectQuery


def schedule_filters(ranges):
    filters = {}
    for key in RANGES:
        low, high = (ranges.get(f"{key}_{bound}") for bound in BOUNDS)
        if ranges.get(key) and (low or high):
            raise InvalidProjectQuery
        minimum = _range_value(key, low) if low else None
        maximum = _range_value(key, high) if high else None
        if low and high:
            if minimum > maximum:
                raise InvalidProjectQuery
            filters[key] = ("><", [low, high])
        elif low:
            filters[key] = (">=", [low])
        elif high:
            filters[key] = ("<=", [high])
    return filters


def extract_ranges(params):
    ranges = {key: params.pop(key) for key in RANGE_INPUTS if key in params}
    if any(params.get(key) and any(ranges.get(f"{key}_{bound}") for bound in BOUNDS) for key in RANGES):
        raise InvalidProjectQuery
    if "query_id" in params and ranges:
        raise InvalidProjectQuery
    return {key: value for key, value in ranges.items() if value}


def with_ranges(filters, ranges):
    if not ranges:
        return filters
    conditions = {key: op + "|".join(values) for key, (op, values) in schedule_filters(ranges).items()}
    return b"&".join(filter(None, (filters, urlencode(conditions).encode())))


def schedule_controls(ranges):
    opened = " open" if any(ranges.get(name) for name in RANGE_INPUTS) else ""
    parts = [f'<details{opened}><summary>Schedule filters</summary><div class="ranges">']
    for key, label in RANGES.items():
        attrs = 'type="date"'
        if key == "done_ratio":
            attrs = 'type="number" min="0" max="100"'
        elif key == "estimated_hours":
            attrs = 'type="number" min="0" step="any"'
        parts.append(f"<fieldset><legend>{label}</legend>")
        for bound, title in zip(BOUNDS, ("From", "Through")):
            name = f"{key}_{bound}"
            value = escape(ranges.get(name, ""))
            parts.append(f'<label>{title}<input {attrs} name="{name}" value="{value}"></label>')
        parts.append("</fieldset>")
    return "".join(parts) + "</div></details>"


def restore_range(params, name, operator, values):
    bounds = {">=": ("min",), "<=": ("max",), "><": BOUNDS}.get(operator)
    if not bounds or len(values) != len(bounds) or not all(values):
        raise ValueError("Unsupported Gantt comparison")
    for bound, value in zip(bounds, values):
        params[f"{name}_{bound}"] = value


def display_inputs(params):
    flags = {key: params[key] for key in DISPLAY if key in params}
    if any(value not in ("0", "1") for value in flags.values()):
        raise InvalidProjectQuery
    return flags


def saved_display(raw, *, editing=False):
    try:
        sections = _sections(raw)
    except ValueError:
        if editing:
            raise
        return DEFAULTS.copy()
    flags = DEFAULTS.copy()
    for key in DISPLAY:
        if key not in sections:
            continue
        value = sections[key].partition(": ")[2].strip()
        if sections[key].strip() == f":{key}:":
            continue
        if value in ("'1'", '"1"', "1", "'0'", '"0"', "0"):
            flags[key] = value.strip("'\"")
        elif editing:
            raise ValueError("Unsupported Gantt option")
    return flags


def serialize_display(raw, params):
    sections = _sections(raw)
    flags = DEFAULTS | display_inputs(params)
    # Preserve unrelated query options. Rails uses nil for defaults.
    for key, value in flags.items():
        sections[key] = f":{key}:\n" if value == DEFAULTS[key] else f":{key}: '{value}'\n"
    result = "---\n" + "".join(value if value.endswith("\n") else value + "\n" for value in sections.values())
    if len(result) > 131072:
        raise InvalidProjectQuery
    return result
