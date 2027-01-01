# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared Redmine record visibility for filters, columns and ordering."""

import re

import python_core_issue_links as links
from python_core_projects import VERSION_SHARING, project_visibility
from python_core_queries import custom_condition, custom_expression
from python_core_ranges import range_condition
from python_core_users import principal_scope
from python_tracker_xml_route import _text
from python_trackers_route import _id

RECORDS = ("user", "version", "enumeration")
MAX_CONTROLS = 64


def version_grant(field, project=None):
    owner = f" AND m.project_id={project}" if project else ""
    return f"""EXISTS (SELECT 1 FROM members m JOIN member_roles mr ON mr.member_id=m.id
        JOIN custom_fields_roles cr ON cr.role_id=mr.role_id
        JOIN projects grant_project ON grant_project.id=m.project_id AND grant_project.status IN (1,5)
        WHERE m.user_id=? AND cr.custom_field_id={field}{owner})"""


def field_rows(db, sql, args, requested):
    """Bound discovery without dropping explicit fields outside the first page."""
    ids = sorted({int(part[3:]) for key in requested for part in key.split(".")
                  if re.fullmatch("cf_[1-9][0-9]{0,17}", part)})
    order = "f.position,f.id"
    if ids:
        marks = ",".join("?" for _ in ids)
        order = f"CASE WHEN f.id IN ({marks}) THEN 0 ELSE 1 END," + order
    return db.execute(sql + " ORDER BY " + order + " LIMIT ?", (*args, *ids, MAX_CONTROLS + len(ids))).fetchall()


def attributes():
    return {"user": {}, "version": {
        "status": {"name": "Status", "field_format": "status"},
        "due_date": {"name": "Due date", "field_format": "date"},
    }, "enumeration": {}}


def target_fields(db, access, requested):
    targets = attributes()
    rows = field_rows(db, f"""
        SELECT id,name,type,field_format,is_filter,visible FROM custom_fields f
        WHERE type IN ('UserCustomField','VersionCustomField') AND is_filter=TRUE
          AND (visible=TRUE OR ? OR (type='VersionCustomField' AND {version_grant("f.id")}))
          AND field_format IN ('string','text','int','float','date','list','bool')
    """, (access.admin, access.uid), requested)
    for row in rows:
        kind = "user" if row["type"] == "UserCustomField" else "version"
        targets[kind]["cf_" + str(_id(row["id"]))] = row
    return targets


def expand(db, access, fields, requested, targets=None):
    """Keep the form bounded without dropping explicit or saved conditions."""
    sources = {k: f for k, f in fields.items() if f["field_format"] in RECORDS}
    if not sources:
        return fields
    if targets is None:
        targets = target_fields(db, access, requested)

    def add(key, suffix):
        field = sources[key]
        target = targets[field["field_format"]].get(suffix)
        if target:
            name = _text(field["name"], required=True) + " · " + _text(target["name"], required=True)
            fields[key + "." + suffix] = dict(field, name=name, target=target, attribute=suffix)

    for key in requested:
        source, _, suffix = key.partition(".")
        if source in sources and suffix:
            add(source, suffix)
    for source, field in sources.items():
        if len(fields) >= MAX_CONTROLS:
            break
        for suffix in targets[field["field_format"]]:
            if len(fields) >= MAX_CONTROLS:
                break
            add(source, suffix)
    return fields


def expression(field, raw):
    kind = field.get("target", field)["field_format"]
    if kind in links.OPERATORS:
        return links.expression(kind, raw)
    return custom_expression("list" if kind in (*RECORDS, "status") else kind, raw)


def record_join(db, access, kind, project, args):
    """Resolve a custom_values link against its permitted record in the owning project."""
    # Convert trusted IDs to strings. Legacy values need not be numeric.
    cast = "CHAR" if getattr(db, "engine", None) == "mysql" else "TEXT"
    if kind == "user":
        visible, scope = principal_scope(db, access.caller)
        args.extend(scope)
        return (f"JOIN users u ON link.value=CAST(u.id AS {cast})",
                f"u.type='User' AND u.status=1 AND ({visible})", "Principal", "u.id")
    if kind == "version":
        visible, scope = project_visibility("owner", access.caller)
        args.extend(scope)
        return (f"""JOIN versions v ON link.value=CAST(v.id AS {cast})
                    JOIN projects owner ON owner.id=v.project_id
                    CROSS JOIN projects target""",
                f"target.id={project} AND owner.status IN (1,5) AND (owner.id=target.id OR {visible}) " + VERSION_SHARING,
                "Version", "v.id")
    if kind != "enumeration":
        raise ValueError("Unsupported record format")
    return (f"""JOIN custom_field_enumerations e ON link.value=CAST(e.id AS {cast})
                AND e.custom_field_id=link.custom_field_id""", "TRUE", None, "e.id")


def predicate(db, access, field, value, model, owner, project, args, today):
    kind = field["field_format"]
    op, values = expression(field, value) if isinstance(value, str) else value
    if not 1 <= len(values) <= 100:
        raise ValueError("Invalid record filter")
    args.append(field["id"])
    joins, scope, target, identifier = record_join(db, access, kind, project, args)
    prefix = "NOT " if op == "!" else ""
    attribute = field.get("attribute")
    if attribute == "due_date":
        condition = range_condition("date", "v.effective_date", op, values, args, today)
    elif attribute and attribute != "status":
        joins += f" JOIN custom_values attr ON attr.customized_type='{target}' AND attr.customized_id={identifier}"
        if target == "Version" and not access.admin and not field["target"]["visible"]:
            scope += " AND " + version_grant("attr.custom_field_id", "owner.id")
            args.append(access.uid)
        prefix, comparison = custom_condition(field["target"], (op, values), args, today, column="attr.value")
        condition = "attr.custom_field_id=? AND (" + comparison + ")"
    elif not attribute and op in ("*", "!*") and values == [""]:
        prefix = "NOT " if op == "!*" else ""
        condition = "TRUE"
    else:
        if op not in ("=", "!"):
            raise ValueError("Invalid record operator")
        if attribute == "status":
            if set(values) - {"open", "locked", "closed"}:
                raise ValueError("Invalid version status")
            column = "v.status"
        else:
            if kind == "user" and access.uid:
                values = [str(access.uid) if val == "me" else val for val in values]
            if not all(re.fullmatch(r"[1-9][0-9]{0,17}", val) for val in values):
                raise ValueError("Invalid record ID")
            column = "link.value"
        condition = column + " IN (" + ",".join("?" for _ in values) + ")"
        args.extend(values)
    # Keep each lookup independent. MySQL can flatten multiple EXISTS into
    # a single large join and exhaust the request deadline while planning.
    presence = "IS NULL" if prefix else "IS NOT NULL"
    return f"""(
        SELECT 1 FROM custom_values link {joins}
        WHERE link.customized_type='{model}' AND link.customized_id={owner}
          AND link.custom_field_id=? AND ({scope}) AND ({condition}) LIMIT 1) {presence}"""
