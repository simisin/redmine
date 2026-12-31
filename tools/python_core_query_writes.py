# SPDX-License-Identifier: GPL-2.0-or-later
"""Permissions, literal Rails serialization and transactional saved query changes."""

import hashlib
import json

import python_core_project_filters as project_filters
import python_core_time_filters as custom
from python_core_gantt_query import RANGES, restore_range, saved_display, schedule_filters
from python_core_issue_columns import _preferences
from python_core_issue_includes import _rows
from python_core_issue_links import HISTORY, history_expression, validate_history
from python_core_project_tree import permitted
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, global_permission
from python_core_queries import ISSUE_DATES, issue_expression, issue_range, saved_filters, saved_sort
from python_core_search_filters import restore_search, search_condition
from python_core_writes import identifier
from python_tracker_xml_route import _text


def rights(db, access, pid, row=None, *, time=False):
    """Return edit and sharing rights for the query's own scope."""
    caller = access.caller
    if pid is not None:
        if pid not in (access.show_hours if time else access.trackers) or not db.execute(
            "SELECT 1 FROM projects WHERE id=? AND status=1", (pid,)
        ).fetchone():
            return False, False
        manage = permitted(db, caller, pid, "manage_public_queries")
        save = access.permits(pid, "save_queries") or manage
    else:
        if not global_permission(db, caller, "view_time_entries" if time else "view_issues"):
            return False, False
        manage = caller.admin
        save = global_permission(db, caller, "save_queries") or global_permission(db, caller, "manage_public_queries")
    if row is None:
        return save, manage
    if row["visibility"] == 0:
        return caller.admin or (save and row["user_id"] == access.uid), manage
    return manage, manage


def stored_query(db, raw_id):
    row = db.execute("SELECT * FROM queries WHERE id=?", (identifier(raw_id),)).fetchone()
    if not row:
        raise ProjectNotFound
    return row


def current(db, access, row, *, issues, times):
    if not {"IssueQuery": issues, "TimeEntryQuery": times}.get(row["type"]):
        raise ProjectNotFound
    allowed, share = rights(db, access, row["project_id"], row, time=row["type"] == "TimeEntryQuery")
    if not allowed:
        raise ProjectUnavailable
    return (*query_revision(db, row), share)


def query_revision(db, row):
    roles = [str(role[0]) for role in _rows(
        db, "SELECT role_id FROM queries_roles WHERE query_id=? ORDER BY role_id", (row["id"],)
    )]
    # Queries have no lock_version. Compare the complete stored record and membership on submit.
    revision = hashlib.sha256(json.dumps([dict(row), roles], sort_keys=True).encode()).hexdigest()
    return roles, revision


def read_definition(db, access, row, *, schedule=None, browser=False, search=False):
    """Return None when the form cannot represent the complete saved definition."""
    try:
        params = {"status_id": "*", "group_by": row["group_by"] or ""}
        if schedule == "gantt":
            params.update(saved_display(row["options"], editing=True))
        filters = saved_filters(row["filters"])
        if browser:
            project_filters.restore(filters, params, row["project_id"])
        if search:
            restore_search(filters, params, row["project_id"])
        dynamic = custom.names(filters, issue=True)
        fields = custom.available(db, access, row["project_id"], dynamic, issue=True) if dynamic else {}
        for name, (operator, values) in filters.items():
            if name in dynamic:
                raw = ("" if operator == "=" else operator) + "|".join(values)
                if not raw or custom.expression(fields, name, raw) != (operator, values):
                    return None
                params[name] = raw
                continue
            if operator in HISTORY:
                validate_history(name, operator, values)
                params[name] = operator + "|".join(values)
                continue
            if schedule and name in RANGES and operator in (">=", "<=", "><"):
                restore_range(params, name, operator, values)
                continue
            if name in ISSUE_DATES or name == "issue_id":
                prefix = "" if operator == "=" and name != "issue_id" else operator
                raw = prefix + "|".join(values)
                if not raw or issue_expression(name, raw) != (operator, values):
                    return None
                params[name] = raw
                continue
            if len(values) != 1:
                return None
            value = values[0]
            if name == "status_id" and operator in ("o", "c", "*"):
                params[name] = {"o": "open", "c": "closed", "*": "*"}[operator]
            elif name == "assigned_to_id" and operator in ("*", "!*"):
                params[name] = operator
            elif name == "subject" and operator == "~" and value and value == value.strip():
                params["q"] = value
            elif (name in ("assigned_to_id", "watcher_id") or browser and name == "author_id") and operator == "=" and value == "me":
                params[name] = value
            elif name in ("status_id", "tracker_id", "priority_id") and operator == "=" and value.isdecimal():
                params[name] = value
            else:
                return None
        params["sort"] = saved_sort(row["sort_criteria"], "id:desc").removesuffix(":asc")
        columns = _preferences(row["column_names"])
        if "all_inline" in columns or len(set(columns)) != len(columns):
            # The checkbox picker cannot preserve dynamic or repeated columns.
            return None
        if columns:
            params["c[]"] = columns
        return params
    except ValueError:
        return None


def definition(params, selected, *, use_defaults, schedule=None, projects, dynamic, dates):
    """Write only fixed keys and quoted scalar values read by Rails and the Python reader."""
    status = params.get("status_id", "open")
    operator = {"open": "o", "closed": "c", "*": "*"}.get(status, "=")
    filters = {"status_id": (operator, status if operator == "=" else "")}
    for key in ("tracker_id", "priority_id", "assigned_to_id", "author_id", "watcher_id"):
        value = params.get(key)
        if value:
            filters[key] = (value, "") if value in ("*", "!*") else ("=", value)
    filters.update(search_condition(params))
    conditions = {key: (op, [value]) for key, (op, value) in filters.items()}
    for key in ("status_id", "tracker_id", "priority_id", "assigned_to_id"):
        change = history_expression(key, params.get(key, ""))
        if change:
            conditions[key] = change
    for key in (*ISSUE_DATES, "issue_id"):
        if raw := params.get(key):
            try:
                op, values = issue_expression(key, raw)
                issue_range(key, op, values, [], dates)
            except (ValueError, OverflowError) as error:
                raise InvalidProjectQuery from error
            conditions[key] = op, values
    conditions.update(projects)
    conditions.update(dynamic)
    if schedule:
        conditions.update(schedule_filters(params))
    text = "---\n"
    for key, (operation, values) in conditions.items():
        text += f"{key}:\n  :operator: {json.dumps(operation)}\n  :values:\n"
        text += "".join(f"  - {json.dumps(value, ensure_ascii=False)}\n" for value in values)
    sort = "---\n"
    for term in params.get("sort", "id:desc").split(","):
        name, _, direction = term.partition(":")
        sort += f"- - {name}\n  - {direction or 'asc'}\n"
    columns = None
    if "c[]" in params and "default_columns" not in params and not use_defaults:
        columns = "---\n" + "".join(f"- :{key}\n" for key in (selected or ["id"]))
    try:
        _text(columns)
        _text(text)
    except ValueError as error:
        raise InvalidProjectQuery from error
    return text, sort, columns, params.get("group_by") or None


def literal_definition(filters, sort, columns, group=None, *, time=False):
    # Only validated keys and sort columns reach this writer. Quote every filter value.
    text = "---\n" if filters else "--- {}\n"
    for key, (op, values) in filters.items():
        text += f"{key}:\n  :operator: {json.dumps(op)}\n  :values:\n"
        text += "".join(f"  - {json.dumps(v, ensure_ascii=False)}\n" for v in values)
    order = None
    if sort:
        order = "---\n"
        for term in sort.split(","):
            key, _, direction = term.partition(":")
            order += f"- - {key}\n  - {direction or 'asc'}\n"
    names = "---\n" + "".join(f"- :{key}\n" for key in columns) if columns else None
    if saved_filters(text, time_entries=time) != filters:
        raise InvalidProjectQuery
    return text, order, _text(names), group or None


def _detach(db, qid):
    db.execute("UPDATE projects SET default_issue_query_id=NULL WHERE default_issue_query_id=?", (qid,))


def remove(db, row):
    qid = row["id"]
    if row["type"] == "IssueQuery":
        _detach(db, qid)
    db.execute("DELETE FROM queries_roles WHERE query_id=?", (qid,))
    db.execute("DELETE FROM queries WHERE id=? AND type=?", (qid, row["type"]))


def save(db, caller, pid, row, name, description, visibility, role_ids, fields, kind, *, options=None):
    if row is None:
        qid = db.execute("""
            INSERT INTO queries(type,project_id,user_id,name,description,visibility,filters,sort_criteria,
                                column_names,group_by,options)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
        """, (kind, pid, caller.uid, name, description, visibility, *fields, options)).lastrowid
    else:
        qid = row["id"]
        db.execute("UPDATE queries SET name=?,description=?,visibility=? WHERE id=?",
                   (name, description, visibility, qid))
        if fields is not None:
            db.execute("UPDATE queries SET filters=?,sort_criteria=?,column_names=?,group_by=? WHERE id=?",
                       (*fields, qid))
            if options is not None:
                db.execute("UPDATE queries SET options=? WHERE id=?", (options, qid))
        db.execute("DELETE FROM queries_roles WHERE query_id=?", (qid,))
        if visibility != 2 and kind == "IssueQuery":
            _detach(db, qid)
    if visibility == 1:
        db.executemany("INSERT INTO queries_roles(query_id,role_id) VALUES(?,?)",
                       [(qid, int(role)) for role in role_ids])
    return qid
