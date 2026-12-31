# SPDX-License-Identifier: GPL-2.0-or-later
"""Project filters shared by issue and time entry queries."""

import re
from html import escape

from python_core_projects import InvalidProjectQuery
from python_core_ranges import short_filter
from python_tracker_xml_route import _text

VALUES = "project_values[]"
DYNAMIC = {"mine": "My projects", "bookmarks": "Bookmarks"}
GLOBAL = {"all": "All projects", **DYNAMIC}
LOCAL = {"default": "Site default", "current": "This project", "subprojects": "Include all subprojects"}
MODES = {"include": "Include selected", "exclude": "Exclude selected"}


def _validate(field, operator, values):
    if field == "subproject_id" and operator in ("*", "!*") and values == [""]:
        return
    if operator not in ("=", "!") or not 1 <= len(values) <= 100:
        raise ValueError("Unsupported project selection")
    for value in values:
        if field == "project_id" and value in DYNAMIC:
            continue
        if not re.fullmatch("[1-9][0-9]{0,17}", value):
            raise ValueError("Invalid project ID")


def extract(filters, pid, *, explicit=False):
    """Remove project conditions before dispatching ordinary model filters."""
    selection = {}
    for field in ("project_id", "subproject_id"):
        if field in filters:
            if field == "subproject_id" and pid is None:
                raise ValueError("Missing project scope")
            if explicit and field == "project_id" and pid is not None:
                raise ValueError("Project filter requires a global query")
            _validate(field, *filters[field])
            selection[field] = filters.pop(field)
    return selection


def direct(pid, raw):
    try:
        if pid is None:
            raise ValueError("Missing project")
        expression = short_filter("list", raw)
        _validate("subproject_id", *expression)
        return expression
    except ValueError as error:
        raise InvalidProjectQuery from error


def _membership(ids, exclude, args):
    if not ids:
        return "TRUE" if exclude else "FALSE"
    args.extend(ids)
    marks = ",".join("?" for _ in ids)
    return f"p.id {'NOT IN' if exclude else 'IN'} ({marks})"


def project_match(db, access, expression, args, *, search=False):
    from python_core_search import _projects

    operator, values = expression
    # Rails' IssueQuery search fetcher expands only the first dynamic choice.
    # Query#statement still applies the complete set to the final issue list.
    if search:
        values = values[:1] if values[0] in DYNAMIC else [v for v in values if v not in DYNAMIC]
    ids = {int(v) for v in values if v not in DYNAMIC}
    for key in DYNAMIC.keys() & set(values):
        scope = "my_projects" if key == "mine" else key
        ids.update(_projects(db, None, scope, access.caller))
    return _membership(sorted(ids), operator == "!", args)


def conditions(db, access, pid, params, settings, selection):
    """Intersect saved filters with the route. A selected child can never expand its parent."""
    clauses, args = [], []
    if "project_id" in selection:
        clauses.append(project_match(db, access, selection["project_id"], args))
    sub = selection.get("subproject_id")
    if "subproject_id" in params:
        sub = direct(pid, params["subproject_id"])
    if pid is None:
        return clauses, args
    if sub is None:
        sub = ("*" if settings.get("display_subprojects_issues", "1") == "1" else "!*", [""])
    operator, values = sub
    if operator == "!*":
        clauses.append("p.id=?")
        args.append(pid)
    else:
        clauses.append("p.lft >= (SELECT lft FROM projects WHERE id=?) AND "
                       "p.rgt <= (SELECT rgt FROM projects WHERE id=?)")
        args.extend((pid, pid))
        if operator in ("=", "!"):
            args.append(pid)
            match = _membership([int(v) for v in values], operator == "!", args)
            clauses.append(f"(p.id=? OR {match})")
    return clauses, args


def restore(filters, params, pid):
    selection = extract(filters, pid)
    if not selection:
        return
    field = "subproject_id" if pid else "project_id"
    if set(selection) != {field}:
        raise ValueError("Mixed project scopes")
    operator, values = selection[field]
    if operator in ("*", "!*"):
        mode = "subprojects" if operator == "*" else "current"
    elif operator == "=" and len(values) == 1 and values[0] in DYNAMIC:
        mode = values[0]
    else:
        mode = "include" if operator == "=" else "exclude"
        params[VALUES] = values
    params["project_scope"] = mode


def _choices(db, access, pid, time):
    from python_core_issues import _marks

    allowed = access.show_hours if time else access.trackers
    sql = f"SELECT p.id,p.name FROM projects p WHERE p.id IN ({_marks(allowed)})"
    args = list(allowed)
    if pid:
        sql += " AND EXISTS (SELECT 1 FROM projects root WHERE root.id=? AND p.lft>root.lft AND p.rgt<root.rgt)"
        args.append(pid)
    choices = {} if pid else DYNAMIC.copy()
    for key, name in db.execute(sql + " ORDER BY p.lft,p.id", args):
        choices[str(key)] = f"{_text(name, required=True)} (#{key})"
    return choices


def editor(db, access, pid, params, time):
    from python_core_issue_list import _select

    choices = _choices(db, access, pid, time)
    modes = LOCAL if pid else GLOBAL
    if choices:
        modes = modes | MODES
    mode = params.get("project_scope", "default" if pid else "all")
    values = params.get(VALUES, [])
    if (mode not in modes or bool(values) != (mode in MODES) or len(values) > 100
            or len(values) != len(set(values)) or set(values) - choices.keys()):
        raise InvalidProjectQuery
    selection = {}
    if mode in MODES:
        key = "subproject_id" if pid else "project_id"
        selection[key] = ("=" if mode == "include" else "!", values)
    elif mode in DYNAMIC:
        selection["project_id"] = ("=", [mode])
    elif mode in ("current", "subprojects"):
        selection["subproject_id"] = ("!*" if mode == "current" else "*", [""])
    for field, expression in selection.items():
        try:
            _validate(field, *expression)
        except ValueError as error:
            raise InvalidProjectQuery from error
    parts = [_select("project_scope", "Project scope", modes, mode)]
    if choices:
        label = "Subprojects" if pid else "Projects"
        opened = " open" if values else ""
        parts.append(f'<details class="wide"{opened}><summary>Select {label.lower()}</summary>'
                     '<fieldset class="projects"><legend>Choose up to 100 for Include selected or Exclude selected</legend>')
        parts.append("<noscript>Clear all selections before choosing another scope.</noscript>")
        if pid:
            parts.append("<p>The current project is always included.</p>")
        # Preserve the original order when Rails distinguishes the first search value.
        for key in dict.fromkeys([*values, *choices]):
            title = choices[key]
            checked = " checked" if key in values else ""
            parts.append(f'<label><input type="checkbox" name="{VALUES}" value="{key}"{checked}>{escape(title)}</label>')
        parts.append("</fieldset></details>")
    return "".join(parts), selection
