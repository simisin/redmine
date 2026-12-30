# SPDX-License-Identifier: GPL-2.0-or-later
"""Filter issues and spent time using the caller's current custom field grants."""

from datetime import date
from html import escape

import python_core_linked_fields as linked
from python_core_issue_includes import _rows
from python_core_queries import CUSTOM_FIELD, TIME_CUSTOM_FIELD, custom_condition
from python_core_users import principal_scope
from python_tracker_xml_route import _text
from python_trackers_route import _id

# Rails stores User values under its base class, Principal.
OWNERS = {
    "TimeEntryCustomField": ("", "Time entry", "TimeEntry", "t.id"),
    "IssueCustomField": ("issue.", "Issue", "Issue", "i.id"),
    "ProjectCustomField": ("project.", "Project", "Project", "p.id"),
    "UserCustomField": ("user.", "Worker", "Principal", "u.id"),
}
MAX_FILTERS = 16


def names(params):
    return {key for key in params if TIME_CUSTOM_FIELD.fullmatch(key)}


def strip_empty(params):
    for key in names(params):
        if params[key] == "":
            del params[key]


def project_status_available(db, pid):
    return pid is None or db.execute("SELECT 1 FROM projects WHERE id=? AND rgt>lft+1", (pid,)).fetchone() is not None


def _scope(access, project, args):
    # Used for field discovery and for each time entry before applying comparisons.
    permission = "TRUE" if access.admin else "f.visible=TRUE"
    if not access.admin and access.uid:
        permission += f""" OR (f.type<>'UserCustomField' AND EXISTS (
            SELECT 1 FROM members m JOIN member_roles mr ON mr.member_id=m.id
            JOIN custom_fields_roles cf ON cf.role_id=mr.role_id
            WHERE m.user_id=? AND m.project_id={project} AND cf.custom_field_id=f.id))"""
        args.append(access.uid)
    return f"""({permission}) AND (f.type<>'IssueCustomField' OR f.is_for_all=TRUE OR EXISTS (
        SELECT 1 FROM custom_fields_projects cp WHERE cp.custom_field_id=f.id AND cp.project_id={project}))"""


def available(db, access, pid, requested=(), *, issue=False):
    projects = sorted(access.trackers if issue else access.show_hours)
    if not projects:
        return {}
    scope = f"p.id IN ({','.join('?' for _ in projects)})"
    args = list(projects)
    if pid:
        scope += " AND EXISTS (SELECT 1 FROM projects root WHERE root.id=? AND p.lft>=root.lft AND p.rgt<=root.rgt)"
        args.append(pid)
    if issue:
        kinds = "f.field_format IN ('user','version','enumeration')"
        # Retain explicit scalar filters when submitting a list or editing a query.
        scalar = [int(m[1]) for key in requested if (m := CUSTOM_FIELD.fullmatch(key))]
        if scalar:
            marks = ",".join("?" for _ in scalar)
            kinds += f""" OR (f.visible=TRUE AND f.id IN ({marks})
                         AND f.field_format IN ('string','text','int','float','date','list','bool'))"""
            args = scalar + args
        formats = f"f.type='IssueCustomField' AND ({kinds})"
    else:
        issues = sorted(access.trackers.keys() & access.show_hours)
        marks = ",".join("?" for _ in issues) or "NULL"
        scope += f" AND (f.type<>'IssueCustomField' OR p.id IN ({marks}))"
        args.extend(issues)
        formats = """f.type IN ('TimeEntryCustomField','IssueCustomField','ProjectCustomField','UserCustomField')
            AND (f.field_format IN ('string','text','int','float','date','list','bool')
              OR (f.type='TimeEntryCustomField' AND f.field_format IN ('user','version','enumeration')))"""
    scope += " AND " + _scope(access, "p.id", args)
    rows = _rows(db, f"""
        SELECT f.id,f.name,f.type,f.field_format,f.is_filter,f.visible,f.is_for_all FROM custom_fields f
        WHERE f.is_filter=TRUE AND {formats}
          AND EXISTS (SELECT 1 FROM projects p WHERE {scope})
        ORDER BY f.position,f.id
    """, tuple(args))
    fields = {("" if issue else OWNERS[f["type"]][0]) + "cf_" + str(_id(f["id"])): dict(f) for f in rows}
    return linked.expand(db, access, fields, requested)


def issue_references(db, access, pid, conditions, clauses, args):
    keys = names(conditions)
    if not keys:
        return {}
    if len(keys) > MAX_FILTERS:
        raise ValueError("Too many custom filters")
    fields = available(db, access, pid, keys, issue=True)
    selected = {k: conditions[k] for k in conditions if k in fields and fields[k]["field_format"] in linked.RECORDS}
    apply(db, access, fields, selected, clauses, args, issue=True)
    return selected


def expression(fields, key, raw):
    if key not in fields:
        raise ValueError("Unavailable query field")
    return linked.expression(fields[key], raw)


def form_filters(db, access, fields, params, *, issue=False):
    dynamic = {}
    for key in sorted(names(params)):
        raw = params[key]
        if raw:
            if len(raw) > 256 or not raw.isprintable():
                raise ValueError("Invalid filter text")
            dynamic[key] = expression(fields, key, raw)
    if dynamic:
        apply(db, access, fields, dynamic, [], [], issue=issue)
    return dynamic


def apply(db, access, fields, filters, clauses, args, *, issue=False):
    project = "i.project_id" if issue else "t.project_id"
    if len(filters) > MAX_FILTERS or filters.keys() - fields.keys():
        raise ValueError("Unavailable query fields")
    if any(key.startswith("user.") for key in filters):
        visible, scope = principal_scope(db, access.caller)
        clauses.append(f"(u.type='User' AND u.status=1 AND ({visible}))")
        args.extend(scope)
    today = date.today()
    for key, value in filters.items():
        field = fields[key]
        _, _, model, owner = OWNERS[field["type"]]
        # Restrict applicability before NOT EXISTS, including missing values.
        if (not field["visible"] and not access.admin) or (model == "Issue" and not field["is_for_all"]):
            args.append(field["id"])
            scope = _scope(access, project, args)
            clauses.append(f"EXISTS (SELECT 1 FROM custom_fields f WHERE f.id=? AND {scope})")
        if model == "Issue":
            clauses.append("EXISTS (SELECT 1 FROM custom_fields_trackers ct "
                           "WHERE ct.custom_field_id=? AND ct.tracker_id=i.tracker_id)")
            args.append(field["id"])
        if field["field_format"] in linked.RECORDS:
            clauses.append(linked.predicate(db, access, field, value, model, owner, project, args, today))
            continue
        prefix, condition = custom_condition(field, value, args, today)
        clauses.append(f"""{prefix}EXISTS (
            SELECT 1 FROM custom_fields f LEFT JOIN custom_values v
              ON v.custom_field_id=f.id AND v.customized_type='{model}' AND v.customized_id={owner}
            WHERE f.id=? AND ({condition}))""")


def controls(fields, params):
    if not fields:
        return ""
    opened = " open" if any(params.get(key) for key in fields) else ""
    parts = [f"<details{opened}><summary>Custom field filters</summary>"]
    for index, (key, field) in enumerate(fields.items()):
        if index >= linked.MAX_CONTROLS and not params.get(key):
            continue
        owner = OWNERS[field["type"]][1]
        name = escape(_text(field["name"], required=True))
        parts.append(f'<label>{owner} · {name}<input type="text" name="{key}" maxlength="256" '
                     f'value="{escape(params.get(key, ""))}"></label>')
    parts.append("<p>Use ~ for text, | for alternatives, * for set or !* for empty.</p></details>")
    return "".join(parts)
