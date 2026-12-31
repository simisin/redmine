# SPDX-License-Identifier: GPL-2.0-or-later
"""Filter issues and spent time using the caller's current custom field grants."""

from datetime import date
from html import escape

import python_core_issue_associations as associations
import python_core_linked_fields as linked
from python_core_queries import CUSTOM_FIELD, ISSUE_FILTER, TIME_CUSTOM_FIELD, custom_condition
from python_core_ranges import IssueDates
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


def names(params, *, issue=False):
    pattern = ISSUE_FILTER if issue else TIME_CUSTOM_FIELD
    return {key for key in params if pattern.fullmatch(key)}


def strip_empty(params, *, issue=False):
    for key in names(params, issue=issue):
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
        formats = f"""((f.type='IssueCustomField' AND ({kinds})) OR (f.type='ProjectCustomField'
            AND f.field_format IN ('string','text','int','float','date','list','bool')))"""
    else:
        issues = sorted(access.trackers.keys() & access.show_hours)
        marks = ",".join("?" for _ in issues) or "NULL"
        scope += f" AND (f.type<>'IssueCustomField' OR p.id IN ({marks}))"
        args.extend(issues)
        formats = """f.type IN ('TimeEntryCustomField','IssueCustomField','ProjectCustomField','UserCustomField')
            AND (f.field_format IN ('string','text','int','float','date','list','bool')
              OR (f.type='TimeEntryCustomField' AND f.field_format IN ('user','version','enumeration')))"""
    scope += " AND " + _scope(access, "p.id", args)
    rows = linked.field_rows(db, f"""
        SELECT f.id,f.name,f.type,f.field_format,f.is_filter,f.visible,f.is_for_all FROM custom_fields f
        WHERE f.is_filter=TRUE AND {formats}
          AND EXISTS (SELECT 1 FROM projects p WHERE {scope})
    """, args, requested)
    targets = linked.target_fields(db, access, requested) if issue else None
    fields = associations.fields(targets, pid, project_status_available(db, pid), access) if issue else {}
    for row in rows:
        prefix = "" if issue and row["type"] == "IssueCustomField" else OWNERS[row["type"]][0]
        fields[prefix + "cf_" + str(_id(row["id"]))] = dict(row)
    return linked.expand(db, access, fields, requested, targets)


def issue_references(db, access, pid, conditions, clauses, args, today):
    keys = names(conditions, issue=True)
    if not keys:
        return {}
    if len(keys) > MAX_FILTERS:
        raise ValueError("Too many custom filters")
    if any("cf_" in key for key in keys):
        fields = available(db, access, pid, keys, issue=True)
    else:
        status = "project.status" in keys and project_status_available(db, pid)
        fields = associations.fields(linked.attributes(), pid, status, access)
    # Plain scalar issue fields retain their original project and tracker semantics.
    selected = {k: conditions[k] for k in sorted(keys)
                if not CUSTOM_FIELD.fullmatch(k) or k in fields and fields[k]["field_format"] in linked.RECORDS}
    apply(db, access, fields, selected, clauses, args, issue=True, today=today)
    return selected


def expression(fields, key, raw):
    if key not in fields:
        raise ValueError("Unavailable query field")
    return linked.expression(fields[key], raw)


def form_filters(db, access, fields, params, *, issue=False):
    dynamic = {}
    for key in sorted(names(params, issue=issue)):
        raw = params[key]
        if raw:
            if len(raw) > 256 or not raw.isprintable():
                raise ValueError("Invalid filter text")
            dynamic[key] = expression(fields, key, raw)
    if dynamic:
        apply(db, access, fields, dynamic, [], [], issue=issue)
    return dynamic


def apply(db, access, fields, filters, clauses, args, *, issue=False, today=None):
    project = "i.project_id" if issue else "t.project_id"
    if len(filters) > MAX_FILTERS or filters.keys() - fields.keys():
        raise ValueError("Unavailable query fields")
    if any(key.startswith("user.") for key in filters):
        visible, scope = principal_scope(db, access.caller)
        clauses.append(f"(u.type='User' AND u.status=1 AND ({visible}))")
        args.extend(scope)
    if today is None:
        today = IssueDates(db, access.uid) if issue else date.today()
    for key, value in filters.items():
        field = fields[key]
        if "association" in field:
            clauses.append(associations.predicate(db, access, key, field, value, args, today))
            continue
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
    caption = "Related records and custom fields" if "fixed_version_id" in fields else "Custom field filters"
    parts = [f"<details{opened}><summary>{caption}</summary>"]
    for index, (key, field) in enumerate(fields.items()):
        if index >= linked.MAX_CONTROLS and not params.get(key):
            continue
        owner = associations.LABELS[field["association"]] if "association" in field else OWNERS[field["type"]][1]
        name = escape(_text(field["name"], required=True))
        parts.append(f'<label>{owner} · {name}<input type="text" name="{key}" maxlength="256" '
                     f'value="{escape(params.get(key, ""))}"></label>')
    if "fixed_version.status" in fields:
        parts.append("<p>Use open, locked or closed for version status and YYYY-MM-DD for dates.</p>")
        parts.append("<p>Enter group and role IDs. For assignees, * matches any membership and !* matches none.</p>")
        parts.append("<p>Use comma-separated issue IDs for direct links. Prefix a parent or child ID with ~ "
                     "to include deeper levels. For relations, use *o for open issues and !o for none open. "
                     "Use =p3 for project 3, =!p3 for other projects or !p3 for no links to project 3.</p>")
        parts.append("<p>For target version or category history, use ev for ever, !ev for never or cf for "
                     "changed from, followed by IDs.</p>")
    if "spent_time" in fields:
        parts.append("<p>Use decimal hours or hours:minutes for visible time logged directly on each issue.</p>")
    parts.append("<p>Use ~ for text, | for alternatives, * for set or !* for empty.</p></details>")
    return "".join(parts)
