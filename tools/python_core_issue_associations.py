# SPDX-License-Identifier: GPL-2.0-or-later
"""IssueQuery filters on the project, target version, author and assignee."""

import re

import python_core_issue_links as links
import python_core_linked_fields as linked
from python_core_projects import VERSION_SHARING
from python_core_queries import custom_condition
from python_core_ranges import parse_hours, range_condition
from python_core_users import principal_scope

LABELS = {
    "fixed_version": "Target version", "author": "Author", "assigned_to": "Assignee",
    "project": "Project", "issue": "Issue",
}
MEMBERSHIPS = {
    "author.group": ("author", "Group ID"),
    "author.role": ("author", "Role ID"),
    "member_of_group": ("assigned_to", "Group ID"),
    "assigned_to_role": ("assigned_to", "Role ID"),
}


def fields(targets, pid, project_status, access):
    options = {"fixed_version_id": {"association": "fixed_version", "name": "ID", "field_format": "list"}}
    options.update(links.fields(pid))
    for key, (owner, name) in MEMBERSHIPS.items():
        options[key] = {"association": owner, "name": name, "field_format": "list"}
    projects = access.show_hours & access.trackers.keys()
    if projects and (pid is None or pid in projects):
        options["spent_time"] = {"association": "issue", "name": "Spent hours", "field_format": "hour"}
    if project_status:
        options["project.status"] = {"association": "project", "name": "Status (1 active, 5 closed)",
                                     "field_format": "list"}
    for association in ("fixed_version", "author", "assigned_to"):
        for suffix, field in targets["version" if association == "fixed_version" else "user"].items():
            options[association + "." + suffix] = dict(field, association=association, project_id=pid)
    return options


def _selection(column, op, values, args, *, numeric=False):
    if op not in ("=", "!") or not 1 <= len(values) <= 100:
        raise ValueError("Invalid association filter")
    args.extend(map(int, values) if numeric else values)
    marks = ",".join("?" for _ in values)
    return f"{column} {'NOT IN' if op == '!' else 'IN'} ({marks})"


def _version_scope(access, pid, args):
    # A project query uses versions shared with that project, including
    # when an issue belongs to a descendant. Global queries use visible versions.
    projects = sorted(access.trackers)
    marks = ",".join("?" for _ in projects) or "NULL"
    args.extend(projects)
    scope = "FROM versions v JOIN projects owner ON owner.id=v.project_id"
    if pid:
        scope += " CROSS JOIN projects target"
    scope += f" WHERE v.id=i.fixed_version_id AND owner.id IN ({marks})"
    if pid:
        args.append(pid)
        scope += " AND target.id=? " + VERSION_SHARING
    return scope


def _custom(field, model, owner, expression, args, today):
    prefix, comparison = custom_condition(field, expression, args, today, column="attr.value")
    return f"""{prefix}EXISTS (
        SELECT 1 FROM custom_fields f LEFT JOIN custom_values attr
          ON attr.custom_field_id=f.id AND attr.customized_type='{model}' AND attr.customized_id={owner}
        WHERE f.id=? AND ({comparison}))"""


def _membership(db, access, key, op, values, args):
    assignee = MEMBERSHIPS[key][0] == "assigned_to"
    owner = "i.assigned_to_id" if assignee else "i.author_id"
    presence = assignee and op in ("*", "!*") and values == [""]
    if not presence and (op not in ("=", "!") or not all(re.fullmatch("[1-9][0-9]{0,17}", v) for v in values)):
        raise ValueError("Invalid membership filter")

    visible, bindings = principal_scope(db, access.caller)
    args.extend(bindings)
    allowed = f"EXISTS (SELECT 1 FROM users u WHERE u.id={owner} AND ({visible}))"
    if key in ("author.group", "member_of_group"):
        # A group can also be the assignee itself.
        source = f"""users u WHERE u.type='Group' AND ({visible}) AND
            (u.id={owner} OR EXISTS (SELECT 1 FROM groups_users gu
             WHERE gu.group_id=u.id AND gu.user_id={owner}))"""
        args.extend(bindings)
        column = "u.id"
    else:
        source = "members m"
        if not presence:
            source += " JOIN member_roles mr ON mr.member_id=m.id"
        source += f" WHERE m.project_id=i.project_id AND m.user_id={owner}"
        column = "mr.role_id"
    if not presence:
        source += " AND " + _selection(column, "=", values, args, numeric=True)
    match = f"EXISTS (SELECT 1 FROM {source})"
    if op.startswith("!"):
        return f"({owner} IS NULL OR ({allowed} AND NOT {match}))"
    return f"({allowed} AND {match})"


def _spent_time(access, op, values, args, today):
    # A missing grant must never be interpreted as zero hours.
    projects = sorted(access.show_hours & access.trackers.keys())
    args.extend(projects)
    eligible = f"i.project_id IN ({','.join('?' for _ in projects)})"
    scope, bindings = access.time_scope()
    args.extend(bindings)
    hours = f"""COALESCE((SELECT ROUND(CAST(SUM(t.hours) AS DECIMAL(30,3)), 2)
        FROM time_entries t WHERE t.issue_id=i.id AND t.project_id=i.project_id AND {scope}), 0)"""
    if op in ("*", "!*") and values == [""]:
        comparison = hours + (" > 0" if op == "*" else " = 0")
    elif op == "=" and len(values) == 1:
        args.append(parse_hours(values[0]))
        comparison = hours + " = ?"
    else:
        comparison = range_condition("hour", hours, op, values, args, today)
    return f"({eligible} AND {comparison})"


def predicate(db, access, key, field, value, args, today):
    op, values = linked.expression(field, value) if isinstance(value, str) else value
    if field["field_format"] in links.OPERATORS:
        return links.predicate(access, key, op, values, args)
    if key in MEMBERSHIPS:
        return _membership(db, access, key, op, values, args)
    if key == "spent_time":
        return _spent_time(access, op, values, args, today)
    if key == "fixed_version_id":
        if op in ("*", "!*") and values == [""]:
            return "i.fixed_version_id IS NULL" if op == "!*" else "i.fixed_version_id IS NOT NULL"
        if not all(re.fullmatch("[1-9][0-9]{0,17}", v) for v in values):
            raise ValueError("Invalid version ID")
        ids = _selection("i.fixed_version_id", op, values, args, numeric=True)
        return f"(i.fixed_version_id IS NULL OR {ids})" if op == "!" else ids
    if key == "project.status":
        if set(values) - {"1", "5"}:
            raise ValueError("Invalid project status")
        return _selection("p.status", op, values, args, numeric=True)

    association = field["association"]
    if association == "fixed_version":
        owner = "i.fixed_version_id"
        scope = _version_scope(access, field["project_id"], args)
        if key == "fixed_version.status":
            if set(values) - {"open", "locked", "closed"}:
                raise ValueError("Invalid version status")
            comparison = _selection("v.status", op, values, args)
        elif key == "fixed_version.due_date":
            comparison = range_condition("date", "v.effective_date", op, values, args, today)
        else:
            if not access.admin and not field["visible"]:
                scope += " AND " + linked.version_grant("?", "owner.id")
                args.extend((access.uid, field["id"]))
            comparison = _custom(field, "Version", "v.id", (op, values), args, today)
    else:
        owner = "i.author_id" if association == "author" else "i.assigned_to_id"
        visible, bindings = principal_scope(db, access.caller)
        args.extend(bindings)
        scope = f"FROM users u WHERE u.id={owner} AND u.type='User' AND u.status=1 AND ({visible})"
        comparison = _custom(field, "Principal", "u.id", (op, values), args, today)

    # Missing associations have different semantics from missing field values.
    # Restrict the owner before evaluating exclusions on its fields.
    match = f"(SELECT 1 {scope} AND ({comparison}) LIMIT 1) IS NOT NULL"
    if op == "!" or (key == "fixed_version.due_date" and op == "!*"):
        return f"({owner} IS NULL OR {match})"
    return match
