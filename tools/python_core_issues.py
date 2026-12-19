# SPDX-License-Identifier: GPL-2.0-or-later
"""Anonymous issue index and detail on a read-only Redmine SQLite snapshot."""

from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from python_catalog import MAX_ROWS, MAX_VALUES, LoginRequired, _boolean, document, public_snapshot
from python_core_issue_includes import add_includes, issue_includes, relation_item, relations_for
from python_core_locale import anonymous_name
from python_core_queries import CONDITIONS, CUSTOM_FIELD, apply_conditions, custom_group, query_page, saved_issue_query
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, add_custom_fields, anonymous_roles,
    assignees, pagination, permissions_for, project_row, query_parameters, require_public, timestamp,
)
from python_tracker_xml_route import _text
from python_trackers_route import _id
from python_versions_route import _date

ISSUE_PATH = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/issues|/issues(?:/(?P<id>[0-9]{1,19}))?)"
    r"\.(?P<format>json|xml)"
)
RELATION_PATH = re.compile(
    r"(?:/issues/(?P<issue>[0-9]{1,19})/relations|/relations/(?P<id>[0-9]{1,19}))\.(?P<format>json|xml)"
)
FILTERS = {"status_id", "tracker_id", "priority_id", "author_id", "assigned_to_id", "fixed_version_id"}
PARAMS = FILTERS | {"project_id", "subproject_id", "issue_id", "sort", "page", "offset", "limit", "nometa", "query_id"}
SORTS = {
    "id": "i.id", "subject": "i.subject", "project": "p.name", "tracker": "tr.position",
    "status": "s.position", "priority": "pr.position", "created_on": "i.created_on",
    "updated_on": "i.updated_on", "start_date": "i.start_date", "due_date": "i.due_date",
    "estimated_hours": "i.estimated_hours", "category": "c.name", "done_ratio": "i.done_ratio",
}
GROUPS = {"project", "tracker", "status", "priority", "category", "start_date", "due_date", "done_ratio"}
BASE = " FROM issues i JOIN issue_statuses s ON s.id=i.status_id JOIN projects p ON p.id=i.project_id "
COLUMNS = """
    SELECT i.id, i.project_id, p.name AS project_name, i.tracker_id, tr.name AS tracker_name,
           i.status_id, s.name AS status_name, s.is_closed, s.default_done_ratio,
           i.priority_id, pr.name AS priority_name, i.author_id, i.assigned_to_id,
           i.category_id, c.name AS category_name, i.fixed_version_id, v.name AS fixed_version_name,
           parent.id AS parent_id, i.subject, i.description, i.start_date, i.due_date, i.done_ratio,
           i.estimated_hours, i.lft, i.rgt, i.created_on, i.updated_on, i.closed_on
"""
LINKS = """
    LEFT JOIN trackers tr ON tr.id=i.tracker_id
    LEFT JOIN enumerations pr ON pr.id=i.priority_id AND pr.type='IssuePriority'
    LEFT JOIN issue_categories c ON c.id=i.category_id
    LEFT JOIN versions v ON v.id=i.fixed_version_id
    LEFT JOIN issues parent ON parent.id=i.parent_id
"""
DESCENDANTS = """
    FROM issues parent JOIN issues i ON i.root_id=parent.root_id
        AND i.lft>=parent.lft AND i.rgt<=parent.rgt
"""


def _marks(values) -> str:
    return ",".join("?" for _ in values) or "NULL"


def _tracker_ids(raw: str | None) -> set[int] | None:
    """Accept the two tracker maps emitted by Role#set_permission_trackers."""
    if raw in (None, "", "--- {}\n"):
        return None
    if not isinstance(raw, str) or not raw.startswith("---\n") or len(raw) > 16384:
        raise ValueError("Unsupported role settings")
    flags = {}
    trackers = {}
    section = current = None
    seen = set()
    for line in raw.splitlines()[1:]:
        if line in ("permissions_all_trackers:", "permissions_tracker_ids:") and line not in seen:
            seen.add(line)
            section, current = line, None
            continue
        flag = re.fullmatch(r"  ([a-z_]+): '([01])'", line)
        field = re.fullmatch(r"  ([a-z_]+):( \[\])?", line)
        value = re.fullmatch(r"  - ('?)([1-9][0-9]{0,18})\1", line)
        if section == "permissions_all_trackers:" and flag and flag[1] not in flags:
            flags[flag[1]] = flag[2]
        elif section == "permissions_tracker_ids:" and field and field[1] not in trackers:
            trackers[field[1]] = set()
            current = None if field[2] else field[1]
        elif current and value:
            trackers[current].add(_id(int(value[2])))
        else:
            raise ValueError("Unsupported tracker settings")
    if flags.keys() != trackers.keys() or not flags:
        raise ValueError("Incomplete tracker settings")
    return trackers["view_issues"] if flags.get("view_issues") == "0" else None


@dataclass
class Access:
    roles: dict
    trackers: dict[int, set[int] | None]
    show_hours: set[int]
    time_projects: set[int]

    def visible(self) -> tuple[str, list[int]]:
        args = [pid for pid, ids in self.trackers.items() if ids is None]
        clauses = [f"i.project_id IN ({_marks(args)})"]
        for pid, ids in self.trackers.items():
            if ids:
                clauses.append(f"(i.project_id=? AND i.tracker_id IN ({_marks(ids)}))")
                args.extend((pid, *ids))
        if len(args) > MAX_VALUES:
            raise ValueError("Too many tracker restrictions")
        return "i.is_private=0 AND (" + " OR ".join(clauses) + ")", args


def project_access(db: sqlite3.Connection, *, time_only: bool = False) -> Access:
    modules = ("time_tracking",) if time_only else ("issue_tracking", "time_tracking")
    projects = db.execute(
        f"""SELECT p.id, max(m.name='issue_tracking') AS issues, max(m.name='time_tracking') AS hours
           FROM projects p JOIN enabled_modules m ON m.project_id=p.id
           WHERE p.is_public=1 AND p.status IN (1,5) AND m.name IN ({_marks(modules)})
           GROUP BY p.id LIMIT ?""", (*modules, MAX_ROWS + 1),
    ).fetchall()
    if len(projects) > MAX_ROWS:
        raise ValueError("Too many projects for visibility checks")
    roles = anonymous_roles(db, [_id(p["id"]) for p in projects])
    role_ids = {_id(r["id"]) for entries in roles.values() for r in entries}
    all_time = {row[0] for row in db.execute(
        f"SELECT id FROM roles WHERE time_entries_visibility='all' AND id IN ({_marks(role_ids)})",
        tuple(role_ids),
    )}
    access = Access(roles, {}, set(), set())
    for project in projects:
        pid = project["id"]
        for role in roles[pid]:
            grants = permissions_for([role])
            if project["hours"] and "view_time_entries" in grants:
                access.show_hours.add(pid)
                if role["id"] in all_time:
                    access.time_projects.add(pid)
            if project["issues"] and "view_issues" in grants:
                ids = _tracker_ids(role["settings"])
                if ids is None:
                    access.trackers[pid] = None
                elif pid not in access.trackers:
                    access.trackers[pid] = ids
                elif access.trackers[pid] is not None:
                    access.trackers[pid].update(ids)
    return access


def _sort(raw: str, group: str | None, group_field: tuple[str, int] | None) -> tuple[str, list]:
    terms = raw.split(",")
    if len(terms) > 3:
        raise InvalidProjectQuery
    order, bindings = [], []
    group_direction = None
    for term in terms:
        field, _, direction = term.partition(":")
        if direction not in ("asc", "desc", ""):
            raise InvalidProjectQuery
        suffix = " DESC" if direction == "desc" else " ASC"
        if field == group:
            group_direction = group_direction or suffix
        elif field in SORTS:
            order.append(SORTS[field] + suffix)
        else:
            raise InvalidProjectQuery
    if group:
        if group in GROUPS:
            expression = SORTS[group]
        elif group_field is not None:
            expression, field_id = group_field
            bindings.append(field_id)
        else:
            raise ValueError("Unsupported grouping column")
        default = " DESC" if group == "priority" else " ASC"
        order.insert(0, expression + (group_direction or default))
    if not any(term.startswith("i.id ") for term in order):
        order.append("i.id DESC")
    return ", ".join(order), bindings


def _filter(params: dict, clauses: list, args: list) -> None:
    for field in sorted(FILTERS | {"issue_id"}):
        value = params.get(field, "open" if field == "status_id" else None)
        if value is None:
            continue
        if field == "status_id" and value in ("o", "open", "c", "closed", "*"):
            if value != "*":
                clauses.append("s.is_closed=?")
                args.append(int(value.startswith("c")))
            continue
        if field in ("assigned_to_id", "fixed_version_id") and value in ("*", "!*"):
            clauses.append(f"i.{field} IS " + ("NULL" if value == "!*" else "NOT NULL"))
            continue
        if field == "issue_id":
            if not re.fullmatch(r"=?[0-9]{1,18}(?:,[0-9]{1,18}){0,99}", value):
                raise InvalidProjectQuery
            column, separator = "id", ","
        else:
            if not re.fullmatch(r"[!=]?[0-9]{1,18}(?:\|[0-9]{1,18}){0,99}", value):
                raise InvalidProjectQuery
            column, separator = field, "|"
        ids = value.lstrip("!=").split(separator)
        if value.startswith("!"):
            clauses.append(f"(i.{column} IS NULL OR i.{column} NOT IN ({_marks(ids)}))")
        else:
            clauses.append(f"i.{column} IN ({_marks(ids)})")
        args.extend(map(int, ids))


def project_scope(db, key, access, *, time_entries=False):
    permission = "view_time_entries" if time_entries else "view_issues"
    module = "time_tracking" if time_entries else "issue_tracking"
    projects = access.show_hours if time_entries else access.trackers
    if not key:
        builtin = db.execute("SELECT permissions FROM roles WHERE builtin=2").fetchone()
        if permission not in permissions_for([builtin]):
            raise LoginRequired
        return
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
        raise InvalidProjectQuery
    try:
        project = project_row(db, key)
    except ProjectNotFound as error:
        raise LoginRequired from error
    pid = project["id"]
    if not db.execute("SELECT 1 FROM enabled_modules WHERE project_id=? AND name=?",
                      (pid, module)).fetchone():
        raise ProjectUnavailable
    require_public(project)
    if pid not in projects:
        raise LoginRequired
    return pid


def apply_subprojects(pid, params, settings, clauses, args):
    if pid is None:
        if "subproject_id" in params:
            raise InvalidProjectQuery
        return
    sub = params.get("subproject_id", "*" if settings.get("display_subprojects_issues", "1") == "1" else "!*")
    if sub == "!*":
        clauses.append("p.id=?")
        args.append(pid)
    elif sub == "*":
        clauses.append("p.lft >= (SELECT lft FROM projects WHERE id=?) AND "
                       "p.rgt <= (SELECT rgt FROM projects WHERE id=?)")
        args.extend((pid, pid))
    else:
        raise InvalidProjectQuery


def _totals(db, rows, access):
    estimates, times = {}, {}
    for row in rows:
        if _id(row["lft"]) >= _id(row["rgt"]):
            raise ValueError("Invalid issue tree")
    parents = [r["id"] for r in rows if r["rgt"] != r["lft"] + 1]
    if parents:
        visible, args = access.visible()
        estimates = dict(db.execute(
            "SELECT parent.id, total(i.estimated_hours)" + DESCENDANTS +
            f" WHERE parent.id IN ({_marks(parents)}) AND {visible} GROUP BY parent.id",
            (*parents, *args),
        ))
    timed = [r["id"] for r in rows if r["project_id"] in access.show_hours]
    if timed and access.time_projects:
        results = db.execute(
            "SELECT parent.id, total(CASE WHEN i.id=parent.id THEN t.hours END), total(t.hours)" +
            DESCENDANTS + " JOIN time_entries t ON t.issue_id=i.id "
            f"WHERE parent.id IN ({_marks(timed)}) AND t.project_id IN ({_marks(access.time_projects)}) "
            "GROUP BY parent.id", (*timed, *access.time_projects),
        )
        times = {key: (direct, total) for key, direct, total in results}
    return estimates, times


def _hours(value):
    if value is not None and (type(value) not in (float, int) or not math.isfinite(value)):
        raise ValueError("Invalid hours")
    return float(value) if value is not None else None


def _items(db, rows, access, settings, resolve):
    estimates, times = _totals(db, rows, access)
    people = resolve({_id(r[k]) for r in rows for k in ("author_id", "assigned_to_id") if r[k]})
    items = {}
    for row in rows:
        iid = _id(row["id"])
        item = {"id": iid}
        for name in ("project", "tracker", "status", "priority", "author", "assigned_to",
                     "category", "fixed_version"):
            key = row[name + "_id"]
            if name in ("author", "assigned_to"):
                if key in people:
                    item[name] = people[key]
            elif key is not None:
                item[name] = {"id": _id(key), "name": _text(row[name + "_name"], required=True)}
        item["status"]["is_closed"] = _boolean(row["is_closed"])
        if row["parent_id"] is not None:
            item["parent"] = {"id": _id(row["parent_id"])}
        ratio = row["done_ratio"]
        if settings.get("issue_done_ratio") == "issue_status" and row["default_done_ratio"] is not None:
            ratio = row["default_done_ratio"]
        item.update(subject=_text(row["subject"], required=True), description=_text(row["description"]),
                    start_date=_date(row["start_date"]), due_date=_date(row["due_date"]),
                    done_ratio=ratio, is_private=False, estimated_hours=_hours(row["estimated_hours"]),
                    total_estimated_hours=_hours(estimates.get(iid, row["estimated_hours"])))
        if row["project_id"] in access.show_hours:
            spent, total = times.get(iid, (0.0, 0.0))
            item.update(spent_hours=_hours(spent), total_spent_hours=_hours(total))
        items[iid] = item
    add_custom_fields(db, "Issue", items, {r["id"]: access.roles[r["project_id"]] for r in rows})
    for row in rows:
        items[row["id"]].update(created_on=timestamp(row["created_on"]), updated_on=timestamp(row["updated_on"]),
                                closed_on=timestamp(row["closed_on"]))
    return list(items.values())


def read_relations(path: Path, route: re.Match[str], query: bytes) -> bytes:
    if query:
        raise InvalidProjectQuery
    identifier = int(route["issue"] or route["id"])
    with public_snapshot(path) as db:
        if not 0 < identifier <= 2**63 - 1:
            raise ProjectNotFound
        access = project_access(db)
        visible, args = access.visible()
        if route["issue"]:
            issue = db.execute(
                f"""SELECT i.project_id, p.status, ({visible}) AS allowed
                    FROM issues i LEFT JOIN projects p ON p.id=i.project_id WHERE i.id=?""",
                (*args, identifier),
            ).fetchone()
            if issue is None:
                raise ProjectNotFound
            if not issue["allowed"]:
                raise LoginRequired
            # The index has an additional controller authorization check. It is
            # mapped to a non-read permission, which closed projects disallow.
            if issue["status"] != 1:
                raise ProjectUnavailable
            if "manage_issue_relations" not in permissions_for(access.roles[issue["project_id"]]):
                raise LoginRequired
            entries = relations_for(db, access, [identifier])[identifier]
            return document("relations", entries, route["format"])

        row = db.execute(
            "SELECT id, issue_from_id, issue_to_id, relation_type, delay FROM issue_relations WHERE id=?",
            (identifier,),
        ).fetchone()
        if row is None:
            raise ProjectNotFound
        # IssueRelation#visible? checks each endpoint that still exists.
        endpoints = db.execute(
            f"SELECT ({visible}) FROM issues i WHERE i.id IN (?,?)",
            (*args, row["issue_from_id"], row["issue_to_id"]),
        ).fetchall()
        if not all(endpoint[0] for endpoint in endpoints):
            raise LoginRequired
        return document("relation", relation_item(row), route["format"])


def read_queries(path: Path, extension: str, query: bytes, nometa: bool) -> bytes:
    params = query_parameters(query, {"type", "page", "offset", "limit", "nometa"})
    kind = params.get("type", "IssueQuery")
    if kind not in {"IssueQuery", "TimeEntryQuery"}:
        raise InvalidProjectQuery
    with public_snapshot(path) as db:
        access = project_access(db)
        projects = set(access.trackers) if kind == "IssueQuery" else access.show_hours
        items, metadata = query_page(db, params, projects, nometa)
    return document("queries", items, extension, **metadata)


def read_issues(path: Path, route: re.Match[str], query: bytes, nometa: bool,
                origin: str, thumbnails: str, language: bytes = b"") -> bytes:
    detail = route["id"]
    allowed = {"include"} if detail else PARAMS | {"include"} | CONDITIONS
    params = query_parameters(query, allowed, extra=None if detail else CUSTOM_FIELD)
    direct = {k: v for k, v in params.items() if k in CONDITIONS or CUSTOM_FIELD.fullmatch(k)}
    requested = issue_includes(params.pop("include", ""), bool(detail))
    if (route["key"] and "project_id" in params) or params.get("project_id") == "":
        raise InvalidProjectQuery
    offset, limit = pagination(params)
    if "query_id" in params and (direct or params.keys() & (FILTERS | {"issue_id", "subproject_id"})):
        raise InvalidProjectQuery
    metadata = {}
    group = group_field = None
    with public_snapshot(path) as db:
        policy = db.execute(
            "SELECT name, value FROM settings WHERE name IN ('display_subprojects_issues','issue_done_ratio',"
            "'default_language','force_default_language_for_anonymous') LIMIT 5"
        ).fetchall()
        settings = dict(policy)
        if len(settings) != len(policy):
            raise ValueError("Ambiguous issue settings")
        access = project_access(db)
        visible, args = access.visible()
        clauses = [visible]
        if detail:
            if int(detail) > 2**63 - 1 or not db.execute("SELECT 1 FROM issues WHERE id=?", (detail,)).fetchone():
                raise ProjectNotFound
            clauses.append("i.id=?")
            args.append(int(detail))
        else:
            key = route["key"] or params.get("project_id")
            project_id = project_scope(db, key, access)
            apply_subprojects(project_id, params, settings, clauses, args)
            if "query_id" in params:
                saved = saved_issue_query(db, params["query_id"], project_id)
                params = {**saved.params, **params}
                group = saved.group_by
                apply_conditions(db, saved.conditions, project_id, access.roles, clauses, args)
                group_field = custom_group(db, group, project_id, clauses, args)
            elif direct:
                try:
                    apply_conditions(db, direct, project_id, access.roles, clauses, args)
                except (ValueError, OverflowError) as error:
                    raise InvalidProjectQuery from error
            _filter(params, clauses, args)
        order, order_args = _sort(params.get("sort", "id:desc"), group, group_field)
        where = " WHERE " + " AND ".join(clauses)
        if not (detail or nometa or params.get("nometa", "").strip()):
            total = db.execute("SELECT count(*)" + BASE + where, args).fetchone()[0]
            metadata = {"total_count": total, "offset": offset, "limit": limit}
        rows = db.execute(COLUMNS + BASE + LINKS + where + " ORDER BY " + order + " LIMIT ? OFFSET ?",
                          (*args, *order_args, limit, offset)).fetchall()
        if detail and not rows:
            raise LoginRequired
        resolve = partial(assignees, db, anonymous=anonymous_name(settings, language))
        items = _items(db, rows, access, settings, resolve)
        if items and requested:
            add_includes(db, access, items, requested, bool(detail), origin, thumbnails, resolve)
    if detail:
        return document("issue", items[0], route["format"])
    return document("issues", items, route["format"], **metadata)
