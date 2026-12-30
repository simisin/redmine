# SPDX-License-Identifier: GPL-2.0-or-later
"""Round-trip editable time queries without deserializing arbitrary YAML."""

import json
from html import escape

import python_core_project_filters as project_filters
import python_core_time_filters as custom
from python_core_issue_columns import _preferences
from python_core_issue_list import _column_picker, _select
from python_core_projects import InvalidProjectQuery
from python_core_queries import saved_filters, saved_sort
from python_core_time_columns import choices
from python_core_time_entries import DEFAULT_SORT, DIRECT, GROUPS, SORTS, _condition, _expression, _order
from python_tracker_xml_route import _text

ISSUE_LABELS = {
    "issue.fixed_version_id": "Target version ID", "issue.tracker_id": "Tracker ID",
    "issue.status_id": "Status ID", "issue.parent_id": "Parent issue ID",
    "issue.subject": "Issue subject", "issue.category_id": "Category ID",
}
LABELS = {
    **ISSUE_LABELS,
    "project.status": "Project status (1 active, 5 closed)",
    "issue_id": "Issue ID", "from": "From", "to": "To", "user_id": "User ID or me",
    "author_id": "Author ID or me", "activity_id": "Activity ID", "hours": "Hours",
    "comments": "Comment", "user.group": "User group ID", "user.role": "User role ID", "spent_on": "Date filter",
}
SORT = {key + suffix: key.replace("_", " ").capitalize() + description
        for key in (*SORTS, "user", "author") for suffix, description in (("", " ↑"), (":desc", " ↓"))}
GROUP_MENU = {"": "No grouping", **{k: k.replace("_", " ").capitalize() for k in sorted(GROUPS)}}


def read_definition(db, access, row, *, browser):
    try:
        params = {"group_by": row["group_by"] or "", "sort": saved_sort(row["sort_criteria"], DEFAULT_SORT)}
        if row["options"] and row["options"].strip() != "--- {}":
            return None
        if "," not in params["sort"]:
            params["sort"] = params["sort"].removesuffix(":asc")
        filters = saved_filters(row["filters"], time_entries=True)
        if browser:
            project_filters.restore(filters, params, row["project_id"])
        dynamic = custom.names(filters)
        fields = custom.available(db, access, row["project_id"]) if dynamic else {}
        for key, (operator, values) in filters.items():
            if key in dynamic:
                raw = ("" if operator == "=" else operator) + "|".join(values)
                if not raw or custom.expression(fields, key, raw) != (operator, values):
                    return None
                params[key] = raw
                continue
            if key not in DIRECT or key in ("from", "to"):
                return None
            if key == "spent_on" and operator == "*" and values == [""]:
                continue
            if key == "spent_on" and operator in (">=", "<=", "><"):
                names = {">=": ["from"], "<=": ["to"], "><": ["from", "to"]}[operator]
                if len(values) != len(names) or any(not v for v in values):
                    return None
                params.update(zip(names, values))
                continue
            raw = ("" if operator == "=" else operator) + "|".join(values)
            if not raw or _expression(key, raw) != (operator, values):
                return None
            params[key] = raw
        columns = _preferences(row["column_names"])
        if len(set(columns)) != len(columns) or "all_inline" in columns:
            return None
        if columns:
            params["c[]"] = columns
        return params
    except ValueError:
        return None


def _filters(db, access, params, pid, fields):
    filters = {}
    if params.get("project.status") and not custom.project_status_available(db, pid):
        raise InvalidProjectQuery
    if not pid and params.get("issue.category_id"):
        raise InvalidProjectQuery
    if params.get("spent_on") and (params.get("from") or params.get("to")):
        raise InvalidProjectQuery
    if params.get("subproject_id"):
        if not pid or params["subproject_id"] not in ("*", "!*"):
            raise InvalidProjectQuery
        filters["subproject_id"] = (params["subproject_id"], [""])
    try:
        for key in LABELS:
            value = params.get(key)
            if not value or key in ("from", "to"):
                continue
            if len(value) > 256 or not value.isprintable():
                raise InvalidProjectQuery
            filters[key] = _expression(key, value)
        dates = [params[k] for k in ("from", "to") if params.get(k)]
        if dates:
            op = "><" if len(dates) == 2 else ">=" if params.get("from") else "<="
            filters["spent_on"] = (op, dates)
        for key, (op, values) in filters.items():
            if key != "subproject_id":
                _condition(key, op, values, [], access.uid)
        dynamic = {}
        for key in sorted(custom.names(params)):
            raw = params[key]
            if raw:
                if len(raw) > 256 or not raw.isprintable():
                    raise InvalidProjectQuery
                dynamic[key] = custom.expression(fields, key, raw)
        if dynamic:
            custom.apply(db, access, fields, dynamic, [], [])
            filters.update(dynamic)
    except (ValueError, OverflowError) as error:
        raise InvalidProjectQuery from error
    return filters


def _definition(params, filters, selected, defaults):
    text = "---\n"
    for key, (operator, values) in filters.items():
        text += f"{key}:\n  :operator: {json.dumps(operator)}\n  :values:\n"
        text += "".join(f"  - {json.dumps(value, ensure_ascii=False)}\n" for value in values)
    if not filters:
        text = "---\nspent_on:\n  :operator: '*'\n  :values: []\n"
    sort = "---\n"
    for term in params.get("sort", DEFAULT_SORT).split(","):
        field, _, direction = term.partition(":")
        sort += f"- - {field}\n  - {direction or 'asc'}\n"
    columns = None
    if not defaults and "default_columns" not in params:
        columns = "---\n" + "".join(f"- :{key}\n" for key in selected)
    try:
        _text(columns)
        _text(text)
    except ValueError as error:
        raise InvalidProjectQuery from error
    return text, sort, columns, params.get("group_by") or None


def options(db, access, pid, params, *, projects):
    group = params.get("group_by", "")
    if group not in GROUP_MENU or params.get("default_columns", "1") != "1":
        raise InvalidProjectQuery
    order = params.get("sort", DEFAULT_SORT)
    _order(order, group, {})
    fields = custom.available(db, access, pid)
    filters = _filters(db, access, params, pid, fields)
    if projects is not None:
        filters.update(projects)
    available, selected, _, defaults = choices(db, access, pid, params)
    controls = []
    for key, title in LABELS.items():
        if key == "project.status" and not custom.project_status_available(db, pid):
            continue
        if key == "issue.category_id" and not pid:
            continue
        kind = "date" if key in ("from", "to") else "text"
        controls.append(f'<label>{title}<input type="{kind}" name="{key}" maxlength="256" '
                        f'value="{escape(params.get(key, ""))}"></label>')
    controls.append(custom.controls(fields, params))
    controls.append('<p>Use ~ for text or descendants, commas for parent IDs and | for other ID lists. '
                    'Leave the date filter empty when using From or To.</p>')
    if pid and projects is None:
        controls.append(_select("subproject_id", "Subprojects", {"": "Site default", "*": "Include", "!*": "Exclude"},
                                params.get("subproject_id", "")))
    controls.append(_select("sort", "Sort by", SORT if order in SORT else {**SORT, order: order}, order))
    controls.append(_select("group_by", "Group by", GROUP_MENU, group))
    checked = " checked" if "default_columns" in params else ""
    controls.append(f'<label class="watch"><input type="checkbox" name="default_columns" value="1"{checked}>'
                    'Reset columns to site defaults on save</label>')
    controls.append(_column_picker(available, selected, include_id=False))
    return "".join(controls), _definition(params, filters, selected, defaults)
