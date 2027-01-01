# SPDX-License-Identifier: GPL-2.0-or-later
"""IssueQuery ordering shared by the list, feeds, navigation and personal blocks."""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from python_catalog import MAX_VALUES, _boolean
from python_core_linked_fields import RECORDS, record_join
from python_core_projects import InvalidProjectQuery, global_permission, timestamp, user_order
from python_core_queries import CUSTOM_FIELD
from python_core_ranges import QueryDates
from python_core_text import journal_scope

SIMPLE = {
    "id": "i.id", "subject": "i.subject", "project": "p.name", "tracker": "tr.position",
    "status": "s.position", "priority": "pr.position", "created_on": "i.created_on",
    "updated_on": "i.updated_on", "closed_on": "i.closed_on", "start_date": "i.start_date",
    "due_date": "i.due_date", "estimated_hours": "i.estimated_hours", "category": "c.name",
    "done_ratio": "i.done_ratio", "is_private": "i.is_private",
    "estimated_remaining_hours": "COALESCE(i.estimated_hours,0) * (100 - COALESCE(i.done_ratio,0)) / 100.0",
}
PEOPLE = {"author": "issue_author", "assigned_to": "assignee", "last_updated_by": "last_editor"}
SPENT = ("spent_hours", "total_spent_hours")
TIMESTAMPS = ("created_on", "updated_on", "closed_on")
SORTS = (*SIMPLE, *PEOPLE, "parent", "fixed_version", "total_estimated_hours", *SPENT)
GROUPS = {"project", "tracker", "status", "priority", "category", "start_date", "due_date", "done_ratio",
          "author", "assigned_to", "fixed_version", "is_private", *TIMESTAMPS}


CUSTOM_GROUPS = {"list", "date", "bool", "int", "progressbar", *RECORDS}
CUSTOM_SORTS = CUSTOM_GROUPS | {"string", "float", "text", "link"}


def custom_keys(custom, *, grouping=False):
    formats = CUSTOM_GROUPS if grouping else CUSTOM_SORTS
    return [name for name, (field, _) in custom.items()
            if field["multiple"] == 0 and field["field_format"] in formats]


def valid_issue_order(value):
    terms = value.split(",")
    if not 1 <= len(terms) <= 3:
        return False
    for term in terms:
        name, sep, direction = term.partition(":")
        if (sep and direction not in ("asc", "desc")) or (name not in SORTS and not CUSTOM_FIELD.fullmatch(name)):
            return False
    return True


def _custom_order(db, access, name, pid, *, grouping=False):
    """Restrict each field to the projects where the viewer can see its values."""
    fid = int(CUSTOM_FIELD.fullmatch(name)[1])
    field = db.execute("""
        SELECT field_format, multiple, visible, is_for_all FROM custom_fields
        WHERE type='IssueCustomField' AND id=?
    """, (fid,)).fetchone()
    formats = CUSTOM_GROUPS if grouping else CUSTOM_SORTS
    if not field or field["multiple"] != 0 or field["field_format"] not in formats:
        raise InvalidProjectQuery
    projects = set(access.trackers)
    if not _boolean(field["visible"]) and not access.admin:
        rows = db.execute("SELECT role_id FROM custom_fields_roles WHERE custom_field_id=? LIMIT ?",
                          (fid, MAX_VALUES + 1)).fetchall()
        if len(rows) > MAX_VALUES:
            raise ValueError("Too many custom field roles")
        roles = {r[0] for r in rows}
        projects = {p for p in projects if any(r["id"] in roles for r in access.roles[p])}
    if not projects:
        raise InvalidProjectQuery
    marks = ",".join("?" for _ in projects)
    scope = [f"p.id IN ({marks})"]
    args = list(projects)
    if pid:
        scope.append("EXISTS (SELECT 1 FROM projects root WHERE root.id=? AND p.lft>=root.lft AND p.rgt<=root.rgt)")
        args.append(pid)
    if not _boolean(field["is_for_all"]):
        scope.append("EXISTS (SELECT 1 FROM custom_fields_projects cp WHERE cp.project_id=p.id AND cp.custom_field_id=?)")
        args.append(fid)
    allowed = [r[0] for r in db.execute("SELECT p.id FROM projects p WHERE " + " AND ".join(scope), args)]
    if not allowed:
        raise InvalidProjectQuery
    marks = ",".join("?" for _ in allowed)
    applies = (f"i.project_id IN ({marks}) AND EXISTS (SELECT 1 FROM custom_fields_trackers ct "
               "WHERE ct.custom_field_id=? AND ct.tracker_id=i.tracker_id)")
    return fid, field["field_format"], applies, [*allowed, fid]


def _value_sql(kind, applies=None):
    value = """(SELECT cv.value FROM custom_values cv WHERE cv.customized_type='Issue'
        AND cv.customized_id=i.id AND cv.custom_field_id=? ORDER BY cv.id DESC LIMIT 1)"""
    if applies:
        value = f"CASE WHEN {applies} THEN {value} END"
    if kind in ("int", "float", "progressbar"):
        return f"CAST(NULLIF({value}, '') AS decimal(30,3))"
    return f"COALESCE({value}, '')"


def custom_group(db, access, group, pid, clauses, args, *, saved):
    if not group or not CUSTOM_FIELD.fullmatch(group):
        return None
    try:
        fid, kind, applies, bindings = _custom_order(db, access, group, pid, grouping=True)
    except InvalidProjectQuery as error:
        if saved:
            raise ValueError("Unavailable saved grouping field") from error
        raise
    # Only groups remove inapplicable rows from the count and the selection.
    clauses.append(applies)
    args.extend(bindings)
    return fid, kind


def private_allowed(db, access):
    return any(global_permission(db, access.caller, permission)
               for permission in ("set_issues_private", "set_own_issues_private"))


def day(value, zone):
    if value is None:
        return None
    return datetime.fromisoformat(timestamp(value)).astimezone(zone or UTC).date().isoformat()


def _day_sql(db, uid, column, args):
    zone = QueryDates(db, uid).zone or UTC
    if zone is UTC:
        return f"DATE({column})"
    engine = getattr(db, "engine", None)
    if engine == "postgresql":
        args.append(zone.key)
        return f"CAST(({column} AT TIME ZONE 'UTC') AT TIME ZONE ? AS date)"
    if engine == "mysql":
        if not db.execute("SELECT CONVERT_TZ('2001-01-01 00:00:00','+00:00',?)", (zone.key,)).fetchone()[0]:
            raise ValueError("Missing MySQL time zone tables")
        args.append(zone.key)
        return f"DATE(CONVERT_TZ({column},'+00:00',?))"
    db.create_function("issue_day", 1, lambda stamp: day(stamp, zone), deterministic=True)
    return f"issue_day({column})"


@dataclass
class Order:
    sql: str
    joins: str = ""
    join_args: list = field(default_factory=list)
    args: list = field(default_factory=list)


def _user_format(db):
    settings = db.execute("SELECT value FROM settings WHERE name='user_format' LIMIT 2").fetchall()
    if len(settings) > 1:
        raise ValueError("Ambiguous user format")
    return settings[0][0] if settings else None


def _join_people(db, access, fields, order):
    people = fields & PEOPLE.keys()
    if not people:
        return {}
    fmt = _user_format(db)
    result = {}
    for name, alias in PEOPLE.items():
        if name not in people:
            continue
        if name == "last_updated_by":
            scope = journal_scope(access.roles, order.join_args, access.caller)
            key = f"(SELECT j.user_id {scope} ORDER BY j.id DESC LIMIT 1)"
        else:
            key = f"i.{name}_id"
        order.joins += f" LEFT JOIN users {alias} ON {alias}.id={key} "
        result[name] = user_order(fmt, alias)
    return result


def _version_order(alias):
    return (f"CASE WHEN {alias}.effective_date IS NULL THEN 1 ELSE 0 END",
            f"{alias}.effective_date", f"{alias}.name", f"{alias}.id")


def _join_record(db, access, order, index, kind, fid, applies, bindings):
    alias = f"issue_record_{index}"
    table = {"user": "users", "version": "versions", "enumeration": "custom_field_enumerations"}[kind]
    order.join_args.extend((*bindings, fid))
    joins, scope, _, identifier = record_join(db, access, kind, "i.project_id", order.join_args)
    # Resolve the latest link first so a hidden or retired target cannot revive an older value.
    order.joins += f""" LEFT JOIN {table} {alias} ON {alias}.id=(
        SELECT {identifier} FROM custom_values link {joins}
        WHERE {applies or 'TRUE'} AND link.id=(
            SELECT MAX(cv.id) FROM custom_values cv WHERE cv.customized_type='Issue'
            AND cv.customized_id=i.id AND cv.custom_field_id=?)
        AND ({scope})) """
    if kind == "user":
        return user_order(_user_format(db), alias)
    if kind == "version":
        return _version_order(alias)
    return (f"{alias}.position",)


def _hours_sql(access, name, args):
    subtree = "sub.root_id=i.root_id AND sub.lft>=i.lft AND sub.rgt<=i.rgt"
    if name == "total_estimated_hours":
        visible, bindings = access.visible("sub")
        args.extend(bindings)
        return ("(SELECT COALESCE(SUM(sub.estimated_hours),0) FROM issues sub "
                f"WHERE {subtree} AND {visible})")
    if not access.show_hours:
        raise InvalidProjectQuery
    # Never use a subtree sum to order a row whose time column is unavailable.
    marks = ",".join("?" for _ in access.show_hours)
    args.extend(access.show_hours)
    scope, bindings = access.time_scope()
    args.extend(bindings)
    source = "time_entries t"
    match = "t.issue_id=i.id"
    if name == "total_spent_hours":
        source += " JOIN issues sub ON sub.id=t.issue_id"
        match = subtree
    return (f"CASE WHEN i.project_id IN ({marks}) THEN "
            f"(SELECT COALESCE(SUM(t.hours),0) FROM {source} WHERE {match} AND {scope}) END")


def build(db, access, raw, group, custom, pid):
    if not valid_issue_order(raw):
        raise InvalidProjectQuery
    keys = []
    for term in raw.split(","):
        name, _, direction = term.partition(":")
        keys.append((name, " DESC" if direction == "desc" else " ASC"))
    if group:
        if group not in GROUPS and custom is None:
            raise ValueError("Unsupported grouping column")
        default = " DESC" if group in (*TIMESTAMPS, "priority") else " ASC"
        direction = next((suffix for key, suffix in keys if key == group), default)
        keys = [(group, direction)] + [(key, suffix) for key, suffix in keys if key != group or key in TIMESTAMPS]

    order = Order("")
    fields = {key for key, _ in keys}
    if "is_private" in fields and not private_allowed(db, access):
        raise InvalidProjectQuery
    people = _join_people(db, access, fields, order)
    if "fixed_version" in fields:
        marks = ",".join("?" for _ in access.trackers) or "NULL"
        order.joins += f" LEFT JOIN versions target ON target.id=i.fixed_version_id AND target.project_id IN ({marks}) "
        order.join_args.extend(access.trackers)
    columns = []
    for index, (name, suffix) in enumerate(keys):
        if CUSTOM_FIELD.fullmatch(name):
            if index == 0 and custom:
                fid, kind = custom
                applies, bindings = None, ()
            else:
                fid, kind, applies, bindings = _custom_order(db, access, name, pid)
            if kind in RECORDS:
                keys_for_record = _join_record(db, access, order, index, kind, fid, applies, bindings)
                columns.extend(key + suffix for key in keys_for_record)
                continue
            expression = _value_sql(kind, applies)
            order.args.extend((*bindings, fid))
        elif index == 0 and group in TIMESTAMPS:
            expression = _day_sql(db, access.uid, SIMPLE[group], order.args)
        elif name in people:
            columns.extend(key + suffix for key in people[name])
            continue
        elif name == "fixed_version":
            columns.extend(key + suffix for key in _version_order("target"))
            continue
        elif name == "parent":
            columns.extend(("i.root_id" + suffix, "i.lft ASC"))
            continue
        elif name in SPENT or name == "total_estimated_hours":
            expression = _hours_sql(access, name, order.args)
        else:
            expression = SIMPLE[name]
        columns.append(expression + suffix)
    if "id" not in fields:
        columns.append("i.id DESC")
    order.sql = ", ".join(columns)
    return order
