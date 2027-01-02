# SPDX-License-Identifier: GPL-2.0-or-later
"""Issue lists and details from a single caller-specific Redmine snapshot."""

from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from python_catalog import MAX_ROWS, MAX_VALUES, LoginRequired, _boolean, document
from python_core_auth import Caller, authenticated_snapshot
from python_core_filter_arrays import api_parameters
from python_core_issue_includes import add_includes, issue_includes, issue_prose, relation_item, relations_for
from python_core_issue_links import history, history_expression
import python_core_issue_order as ordering
from python_core_locale import anonymous_name, caller_language
import python_core_project_filters as project_filters
from python_core_search_filters import restrict_projects, search_condition
from python_core_query_defaults import default_issue_query
from python_core_queries import (
    CONDITIONS, ISSUE_FILTER, ISSUE_DATES, QUERY_TYPES, apply_conditions, issue_filters, query_page,
    saved_issue_query,
)
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, add_custom_fields, project_roles,
    global_permission, project_visibility, resource_snapshot,
    assignees, pagination, permissions_for, project_row, query_parameters, require_public, timestamp, tracker_ids,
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
FILTERS = {"status_id", "tracker_id", "priority_id", "author_id", "assigned_to_id",
           "watcher_id", "is_private"}
PARAMS = FILTERS | {"project_id", "subproject_id", "issue_id", "sort", "group_by", "page", "offset", "limit", "nometa", "query_id"}
BASE = " FROM issues i JOIN issue_statuses s ON s.id=i.status_id JOIN projects p ON p.id=i.project_id "
LIST_COLUMNS = """
    SELECT i.id, i.is_private, parent.id AS parent_id, i.lft, i.rgt, p.status AS project_status,
           p.identifier AS project_identifier, p.name AS project_name, tr.name AS tracker_name, s.name AS status_name,
           s.is_closed, s.default_done_ratio, pr.name AS priority_name, i.assigned_to_id, i.subject,
           i.done_ratio, i.updated_on, i.author_id, i.project_id, i.tracker_id, i.start_date, i.due_date, i.estimated_hours,
           i.created_on, i.closed_on, c.name AS category_name, v.name AS fixed_version_name,
           i.status_id, i.priority_id, i.category_id, i.fixed_version_id, v.project_id AS version_project
"""
COLUMNS = """
    SELECT i.id, i.is_private, i.project_id, p.name AS project_name, i.tracker_id, tr.name AS tracker_name,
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


@dataclass
class Access:
    roles: dict
    trackers: dict[int, dict[str, set[int] | None]]
    show_hours: set[int]
    time_projects: set[int]
    caller: Caller | None = None

    @property
    def admin(self) -> bool:
        return self.caller is not None and self.caller.admin

    @property
    def uid(self) -> int | None:
        return self.caller.user["id"] if self.caller else None

    def permits(self, pid: int, permission: str) -> bool:
        return self.admin or (
            (self.caller is None or self.caller.permits_scope(permission))
            and permission in permissions_for(self.roles[pid])
        )

    def time_scope(self) -> tuple[str, list[int]]:
        """Use the same grant for rows, counts and issue hour totals."""
        scope = f"t.project_id IN ({_marks(self.time_projects)})"
        args = list(self.time_projects)
        own = self.show_hours - self.time_projects
        if own and self.uid is not None:
            scope += f" OR (t.project_id IN ({_marks(own)}) AND t.user_id=?)"
            args.extend((*own, self.uid))
        return f"({scope})", args

    def resolve_names(self, db, settings, language):
        settings = caller_language(db, self.uid, settings)
        return partial(assignees, db, anonymous=anonymous_name(settings, language))

    def grant_issues(self, pid: int, role: sqlite3.Row, visibility: str = "public") -> None:
        # Never combine a broad privacy grant with another role's tracker IDs.
        ids = tracker_ids(role["settings"])
        grants = self.trackers.setdefault(pid, {})
        if ids is None or visibility not in grants:
            grants[visibility] = ids
        elif grants[visibility] is not None:
            grants[visibility].update(ids)

    def journal_access(self, db, pid, jid):
        """Check relation peers outside this project without changing issue totals."""
        visible, args = project_visibility("p", self.caller, permission=None)
        peers = db.execute(f"""
            SELECT DISTINCT p.id FROM journal_details d JOIN issues i ON CAST(i.id AS CHAR(20))=coalesce(d.value,d.old_value)
            JOIN projects p ON p.id=i.project_id JOIN enabled_modules m ON m.project_id=p.id
            WHERE d.journal_id=? AND d.property='relation' AND p.id<>? AND p.status IN (1,5)
            AND m.name='issue_tracking' AND {visible} LIMIT ?
        """, (jid, pid, *args, MAX_ROWS)).fetchall()
        if not peers:
            return self
        if len(peers) >= MAX_ROWS:
            raise ValueError("Too many related projects")
        projects = [pid, *(_id(row[0]) for row in peers)]
        return access_for_projects(db, projects, self.caller, issue_projects=set(projects), time_projects=set())

    def visible(self, alias="i") -> tuple[str, list[int]]:
        if alias not in ("i", "sub"):
            raise ValueError("Unknown issue table")
        clauses, args = [], []
        for visibility in ("public", "all", "default", "own"):
            projects = [pid for pid, grants in self.trackers.items() if grants.get(visibility, ()) is None]
            scoped = []
            if projects:
                scoped.append(f"{alias}.project_id IN ({_marks(projects)})")
                args.extend(projects)
            for pid, grants in self.trackers.items():
                ids = grants.get(visibility)
                if ids:
                    scoped.append(f"({alias}.project_id=? AND {alias}.tracker_id IN ({_marks(ids)}))")
                    args.extend((pid, *ids))
            if not scoped:
                continue
            condition = "(" + " OR ".join(scoped) + ")"
            if visibility == "public":
                condition += f" AND {alias}.is_private=FALSE"
            elif visibility in ("own", "default"):
                own = f"""{alias}.author_id=? OR {alias}.assigned_to_id=? OR {alias}.assigned_to_id IN (
                    SELECT group_id FROM groups_users WHERE user_id=?)"""
                args.extend([self.uid] * 3)
                condition += " AND (" + (f"{alias}.is_private=FALSE OR " if visibility == "default" else "") + own + ")"
            clauses.append(condition)
        if len(args) > MAX_VALUES:
            raise ValueError("Too many tracker restrictions")
        return "(" + (" OR ".join(clauses) or "FALSE") + ")", args


def editor_snapshot(path, credential, session, operation=None):
    """Authenticate the caller within the same transaction as the form or write."""
    if session is not None:
        if credential is not None:
            raise ProjectUnavailable
        return session.snapshot(path, operation)
    return authenticated_snapshot(path, credential, operation=operation)


def project_access(db: sqlite3.Connection, *, time_only: bool = False, caller: Caller | None = None,
                   version_id: int | None = None, project_id: int | None = None) -> Access:
    modules = ("time_tracking",) if time_only else ("issue_tracking", "time_tracking")
    visible, args = project_visibility("p", caller, permission=None)
    if project_id is not None:
        visible += " AND p.id=?"
        args = (*args, project_id)
    if version_id is not None:
        modules = ("issue_tracking",)
        visible += " AND p.id IN (SELECT project_id FROM issues WHERE fixed_version_id=?)"
        args = (*args, version_id)
    projects = db.execute(
        f"""SELECT p.id, max(CASE WHEN m.name='issue_tracking' THEN 1 ELSE 0 END) AS issues,
                  max(CASE WHEN m.name='time_tracking' THEN 1 ELSE 0 END) AS hours
           FROM projects p JOIN enabled_modules m ON m.project_id=p.id
           WHERE {visible} AND p.status IN (1,5) AND m.name IN ({_marks(modules)})
           GROUP BY p.id LIMIT ?""", (*args, *modules, MAX_ROWS + 1),
    ).fetchall()
    if len(projects) > MAX_ROWS:
        raise ValueError("Too many projects for visibility checks")
    return access_for_projects(
        db, [_id(p["id"]) for p in projects], caller,
        issue_projects={p["id"] for p in projects if p["issues"]},
        time_projects={p["id"] for p in projects if p["hours"]},
    )


def access_for_projects(db: sqlite3.Connection, projects: list[int], caller: Caller | None,
                        *, issue_projects: set[int], time_projects: set[int]) -> Access:
    """Apply role policies to a bounded set of projects already visible to this caller."""
    roles = project_roles(db, projects, caller)
    role_ids = {_id(r["id"]) for entries in roles.values() for r in entries}
    column = "issues_visibility" if caller else "'public'"
    policies = {r[0]: (r[1], r[2]) for r in db.execute(
        f"SELECT id, {column}, time_entries_visibility FROM roles WHERE id IN ({_marks(role_ids)})",
        tuple(role_ids),
    )}
    access = Access(roles, {}, set(), set(), caller)
    for pid in projects:
        if access.admin:
            if pid in issue_projects:
                access.trackers[pid] = {"all": None}
            if pid in time_projects:
                access.show_hours.add(pid)
                access.time_projects.add(pid)
            continue
        for role in roles[pid]:
            grants = permissions_for([role])
            if caller and caller.scopes is not None:
                grants.intersection_update(caller.scopes)
            issues, hours = policies[role["id"]]
            if pid in time_projects and "view_time_entries" in grants:
                if hours not in ("all", "own"):
                    raise ValueError("Invalid time visibility")
                access.show_hours.add(pid)
                if hours == "all":
                    access.time_projects.add(pid)
            if pid in issue_projects and "view_issues" in grants:
                if caller and issues not in ("all", "default", "own"):
                    raise ValueError("Invalid issue visibility")
                access.grant_issues(pid, role, issues)
    return access


def _principal_filter(field: str, value: str, args: list, access: Access) -> str:
    if not re.fullmatch(r"[!=]?(?:me|[0-9]{1,18})(?:\|(?:me|[0-9]{1,18})){0,99}", value):
        raise InvalidProjectQuery
    parts = value.lstrip("!=").split("|")
    uid = access.uid or 0
    ids = [uid if v == "me" else int(v) for v in parts]
    column = "w.user_id" if field == "watcher_id" else f"i.{field}"
    match = f"{column} IN ({_marks(ids)})"
    args.extend(ids)
    groups = "SELECT group_id FROM groups_users WHERE user_id=?"
    if uid and "me" in parts and field != "author_id":
        match += f" OR {column} IN ({groups})"
        args.append(uid)
    if field == "watcher_id":
        if not uid:
            raise InvalidProjectQuery
        # Own and group subscriptions are visible even without permission to list other watchers.
        allowed = [pid for pid in access.trackers if access.permits(pid, "view_issue_watchers")]
        args.extend((uid, uid, *allowed))
        predicate = f"""EXISTS (SELECT 1 FROM watchers w WHERE w.watchable_type='Issue'
            AND w.watchable_id=i.id AND ({match})
            AND (w.user_id=? OR w.user_id IN ({groups}) OR i.project_id IN ({_marks(allowed)})))"""
        return ("NOT " if value.startswith("!") else "") + predicate
    return f"({column} IS NULL OR NOT ({match}))" if value.startswith("!") else f"({match})"


def _filter(db, params: dict, clauses: list, args: list, access: Access) -> None:
    for field in sorted(FILTERS):
        value = params.get(field, "open" if field == "status_id" else None)
        if value is None:
            continue
        try:
            change = history_expression(field, value)
        except ValueError as error:
            raise InvalidProjectQuery from error
        if change:
            clauses.append(history(db, access, field, *change, args))
            continue
        if field == "status_id" and value in ("o", "open", "c", "closed", "*"):
            if value != "*":
                clauses.append("s.is_closed=?")
                args.append(value.startswith("c"))
            continue
        if field == "assigned_to_id" and value in ("*", "!*"):
            clauses.append(f"i.{field} IS " + ("NULL" if value == "!*" else "NOT NULL"))
            continue
        if field in ("author_id", "assigned_to_id", "watcher_id"):
            clauses.append(_principal_filter(field, value, args, access))
            continue
        if field == "is_private":
            if not access.caller or not re.fullmatch(r"[!=]?[01](?:\|[01])?", value):
                raise InvalidProjectQuery
            # Rails ignores short filters that are unavailable to this user.
            if not any(global_permission(db, access.caller, perm) for perm in ("set_issues_private", "set_own_issues_private")):
                continue
        if not re.fullmatch(r"[!=]?[0-9]{1,18}(?:\|[0-9]{1,18}){0,99}", value):
            raise InvalidProjectQuery
        ids = value.lstrip("!=").split("|")
        if value.startswith("!"):
            clauses.append(f"(i.{field} IS NULL OR i.{field} NOT IN ({_marks(ids)}))")
        else:
            clauses.append(f"i.{field} IN ({_marks(ids)})")
        args.extend(bool(int(v)) if field == "is_private" else int(v) for v in ids)


def project_scope(db, key, access, *, time_entries=False):
    permission = "view_time_entries" if time_entries else "view_issues"
    module = "time_tracking" if time_entries else "issue_tracking"
    projects = access.show_hours if time_entries else access.trackers
    if not key:
        if not global_permission(db, access.caller, permission):
            raise ProjectUnavailable if access.caller else LoginRequired
        return
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
        raise InvalidProjectQuery
    try:
        project = project_row(db, key)
    except ProjectNotFound as error:
        if access.caller:
            raise
        raise LoginRequired from error
    pid = project["id"]
    if not db.execute("SELECT 1 FROM enabled_modules WHERE project_id=? AND name=?",
                      (pid, module)).fetchone():
        raise ProjectUnavailable
    if not access.caller:
        require_public(project)
    if pid not in projects:
        raise ProjectUnavailable if access.caller else LoginRequired
    return pid


def descendant_estimates(db, rows, access):
    estimates = {}
    for row in rows:
        if _id(row["lft"]) >= _id(row["rgt"]):
            raise ValueError("Invalid issue tree")
    parents = [r["id"] for r in rows if r["rgt"] != r["lft"] + 1]
    if parents:
        visible, args = access.visible()
        estimates = dict(db.execute(
            "SELECT parent.id, coalesce(sum(i.estimated_hours),0.0)" + DESCENDANTS +
            f" WHERE parent.id IN ({_marks(parents)}) AND {visible} GROUP BY parent.id",
            (*parents, *args),
        ))
    return estimates


def spent_by_issue(db, rows, access, *, descendants=True):
    """Use TimeEntry visibility independently of the estimate's issue visibility."""
    timed = [r["id"] for r in rows if r["project_id"] in access.show_hours]
    if not timed or not (access.time_projects or access.caller):
        return {}
    scope, args = access.time_scope()
    if descendants:
        sql = ("SELECT parent.id, coalesce(sum(CASE WHEN i.id=parent.id THEN t.hours END),0.0), "
               "coalesce(sum(t.hours),0.0)" + DESCENDANTS + " JOIN time_entries t ON t.issue_id=i.id "
               f"WHERE parent.id IN ({_marks(timed)}) AND {scope} GROUP BY parent.id")
    else:
        sql = ("SELECT t.issue_id, coalesce(sum(t.hours),0.0), NULL FROM time_entries t "
               f"WHERE t.issue_id IN ({_marks(timed)}) AND {scope} GROUP BY t.issue_id")
    return {key: (direct, total) for key, direct, total in db.execute(sql, (*timed, *args))}


def _hours(value):
    if value is not None and (type(value) not in (float, int) or not math.isfinite(value)):
        raise ValueError("Invalid hours")
    return float(value) if value is not None else None


def done_ratio(row, settings):
    if settings.get("issue_done_ratio") == "issue_status" and row["default_done_ratio"] is not None:
        return row["default_done_ratio"]
    return row["done_ratio"]


def weighted_progress(rows):
    """Retain fractional progress for Gantt geometry."""
    return version_progress(rows)[1]


def version_progress(rows):
    """Return the closed share and overall completion using the same mean estimate."""
    # Rails divides the closed and open contributions separately. Combining
    # them first can change which pixel contains a fractional progress date.
    weighted = [0.0, 0.0]
    unestimated = [0, 0]
    hours = 0.0
    count = estimated = 0
    all_closed = True
    for row in rows:
        count += 1
        weight = _hours(row["weight"]) or 0
        closed = bool(row["is_closed"])
        all_closed = all_closed and closed
        ratio = 100 if closed else row["done_ratio"] or 0
        if type(ratio) is not int or not 0 <= ratio <= 100:
            raise ValueError("Invalid version progress")
        if weight > 0:
            hours += weight
            weighted[closed] += weight * ratio
            estimated += 1
        else:
            unestimated[closed] += ratio
    if not count:
        return 0, 0
    if all_closed:
        return 100, 100
    average = hours / estimated if estimated else 1
    total = average * count
    partial, closed = ((value + missing * average) / total for value, missing in zip(weighted, unestimated))
    return min(closed, 100), min(partial + closed, 100)


def _items(db, rows, access, settings, resolve, *, extended_prose=False):
    estimates = descendant_estimates(db, rows, access)
    times = spent_by_issue(db, rows, access)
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
        item.update(subject=_text(row["subject"], required=True), description=issue_prose(row["description"], extended_prose),
                    start_date=_date(row["start_date"]), due_date=_date(row["due_date"]),
                    done_ratio=done_ratio(row, settings), is_private=_boolean(row["is_private"]), estimated_hours=_hours(row["estimated_hours"]),
                    total_estimated_hours=_hours(estimates.get(iid, row["estimated_hours"])))
        if row["project_id"] in access.show_hours:
            spent, total = times.get(iid, (0.0, 0.0))
            item.update(spent_hours=_hours(spent), total_spent_hours=_hours(total))
        items[iid] = item
    add_custom_fields(db, "Issue", items, {r["id"]: access.roles[r["project_id"]] for r in rows}, admin=access.admin)
    for row in rows:
        items[row["id"]].update(created_on=timestamp(row["created_on"]), updated_on=timestamp(row["updated_on"]),
                                closed_on=timestamp(row["closed_on"]))
    return list(items.values())


def issue_row(db, iid):
    row = db.execute(COLUMNS + BASE + LINKS + " WHERE i.id=?", (iid,)).fetchone()
    if not row:
        raise ProjectNotFound
    return row


def issue_item(db, iid, access, *, language=b"", requested=(), origin="", thumbnails="", created_row=None):
    """Render an issue inside the caller's transaction after checking access."""
    settings = dict(db.execute("""
        SELECT name,value FROM settings WHERE name IN
        ('issue_done_ratio','default_language','force_default_language_for_anonymous')
    """))
    row = created_row if created_row is not None else issue_row(db, iid)
    resolve = access.resolve_names(db, settings, language)
    # Mail and webhooks read persisted issue text. Creation responses retain their API limits.
    items = _items(db, [row], access, settings, resolve, extended_prose=created_row is None)
    if requested:
        add_includes(db, access, items, requested, True, origin, thumbnails, resolve)
    return items[0]


def read_relations(path: Path, route: re.Match[str], query: bytes,
                   credential: tuple[bytes, bytes] | None = None) -> bytes:
    if query:
        raise InvalidProjectQuery
    with resource_snapshot(path, credential) as (db, caller):
        return relation_document(db, route, caller)


def relation_document(db: sqlite3.Connection, route: re.Match[str], caller: Caller | None) -> bytes:
    """Check both endpoints and the separate relation-list grant in this snapshot."""
    identifier = int(route["issue"] or route["id"])
    if not 0 < identifier <= 2**63 - 1:
        raise ProjectNotFound
    access = project_access(db, caller=caller)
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
            raise ProjectUnavailable if caller else LoginRequired
        # The index has an additional controller authorization check. It is
        # mapped to a non-read permission, which closed projects disallow.
        if issue["status"] != 1:
            raise ProjectUnavailable
        if not access.permits(issue["project_id"], "manage_issue_relations"):
            raise ProjectUnavailable if caller else LoginRequired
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
        raise ProjectUnavailable if caller else LoginRequired
    return document("relation", relation_item(row), route["format"])


@dataclass(frozen=True)
class QueryCatalog:
    extension: str
    params: dict[str, str]
    nometa: bool

    @classmethod
    def parse(cls, extension: str, query: bytes, nometa: bool) -> QueryCatalog:
        params = query_parameters(query, {"type", "page", "offset", "limit", "nometa"})
        kind = QUERY_TYPES.get(params.get("type", "IssueQuery"))
        if kind is None:
            raise InvalidProjectQuery
        params["type"] = kind
        pagination(params)
        return cls(extension, params, nometa)


def read_queries(path: Path, extension: str, query: bytes, nometa: bool,
                 credential: tuple[bytes, bytes] | None = None) -> bytes:
    selection = QueryCatalog.parse(extension, query, nometa)
    with resource_snapshot(path, credential) as (db, caller):
        return query_document(db, selection, caller)


def query_document(db, selection: QueryCatalog, caller: Caller | None) -> bytes:
    """Apply the query subclass visibility before counting or rendering results."""
    kind = selection.params["type"]
    projects = set()
    if kind in ("IssueQuery", "TimeEntryQuery"):
        access = project_access(db, time_only=kind == "TimeEntryQuery", caller=caller)
        projects = set(access.trackers) if kind == "IssueQuery" else access.show_hours
    items, metadata = query_page(db, selection.params, projects, selection.nometa, caller)
    return document("queries", items, selection.extension, **metadata)


def export_limit(db):
    """Return None to disable exports without interrupting ordinary list navigation."""
    rows = db.execute("SELECT value FROM settings WHERE name='issues_export_limit' LIMIT 2").fetchall()
    if not rows:
        return 500
    raw = rows[0][0]
    if len(rows) != 1 or not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,9}", raw):
        return None
    limit = int(raw)
    return limit if limit <= 5000 else None


def schedule_allowed(db, access, pid, module):
    if module not in ("calendar", "gantt"):
        raise ValueError("Unknown issue schedule")
    permission = "view_" + module
    if pid is None:
        return global_permission(db, access.caller, permission)
    return access.permits(pid, permission) and bool(db.execute(
        "SELECT 1 FROM enabled_modules WHERE project_id=? AND name=?", (pid, module)
    ).fetchone())


def gantt_allowed(db, access, pid):
    return schedule_allowed(db, access, pid, "gantt")


def _gantt_limit(db):
    row = db.execute("SELECT value FROM settings WHERE name='gantt_items_limit'").fetchone()
    if not row or row[0] in (None, ""):
        return 500
    return min(500, max(0, int(row[0])))


def _list_sizes(db):
    row = db.execute("SELECT value FROM settings WHERE name='per_page_options'").fetchone()
    raw = _text(row[0]) if row else "25,50,100"
    sizes = {min(int(n), 100) for n in re.split(r"[\s,]+", raw or "") if re.fullmatch("[0-9]{1,9}", n)}
    return sorted(sizes - {0}) or [25]


def _issue_settings(db):
    policy = db.execute(
        "SELECT name, value FROM settings WHERE name IN ('display_subprojects_issues','issue_done_ratio',"
        "'default_language','force_default_language_for_anonymous') LIMIT 5"
    ).fetchall()
    settings = dict(policy)
    if len(settings) != len(policy):
        raise ValueError("Ambiguous issue settings")
    return settings


def _direct_conditions(params, literal_subject):
    direct = {k: v for k, v in params.items() if k in CONDITIONS or ISSUE_FILTER.fullmatch(k)}
    if literal_subject and "subject" in direct:
        # The search box accepts one literal operand, including pipes and leading operators.
        direct["subject"] = ("~", [params["subject"]])
    return direct


def _collection_scope(db, access, settings, project_id, params, direct, clauses, args, *,
                      issue_ids, session, search, language, default_list=None, gantt=False, calendar=False, explicit=None):
    # Global profile links and their previous/next navigation require a live administrator.
    if session and project_id is None and any(params.get(k, "")[:1].isdigit() for k in ("author_id", "assigned_to_id")):
        if not session.user_directory or not access.caller.admin:
            raise ProjectUnavailable
    group = params.get("group_by") or None
    if group and ("query_id" in params or gantt or calendar or
                  (group not in ordering.GROUPS and not ordering.CUSTOM_FIELD.fullmatch(group))):
        raise InvalidProjectQuery
    if default_list is not None and not group:
        selected = default_issue_query(db, access, project_id)
        if selected:
            # Carry the authorized ID to column selection, pagination and exports.
            default_list["query_id"] = params["query_id"] = selected
    if search is not None:
        if not session or not session.search or "query_id" in params:
            raise InvalidProjectQuery
        for name, (operator, question) in search_condition(search).items():
            direct[name] = (operator, [question])
    if issue_ids:
        clauses.append(f"i.id IN ({_marks(issue_ids)})")
        args.extend(issue_ids)
    projects = {}
    if "query_id" in params:
        saved = saved_issue_query(db, params["query_id"], project_id, access.caller, access.roles,
                                  ignore_order=calendar)
        params = {**saved.params, **params}
        group = None if gantt or calendar else saved.group_by
        projects = saved.projects
        apply_conditions(db, saved.conditions, project_id, access, clauses, args, language=language, projects=projects)
    elif explicit is not None or direct:
        try:
            if explicit is not None:
                projects = project_filters.extract(explicit, project_id, explicit=True)
                for name in ("status_id", "assigned_to_id"):
                    if name in explicit:
                        operator, values = explicit[name]
                        if operator in ("o", "c", "*", "!*") and values != [""]:
                            raise InvalidProjectQuery
                selected, conditions = issue_filters(explicit)
                if conditions.keys() & direct.keys():
                    raise InvalidProjectQuery
                direct.update(conditions)
                params.update(selected)
            apply_conditions(db, direct, project_id, access, clauses, args, language=language, projects=projects)
        except (ValueError, OverflowError) as error:
            raise InvalidProjectQuery from error
    if search is not None:
        scope, owners = [], []
        restrict_projects(db, access, project_id, search, scope, owners)
    else:
        scope, owners = project_filters.conditions(db, access, project_id, params, settings, projects)
    clauses.extend(scope)
    args.extend(owners)
    _filter(db, params, clauses, args, access)
    group_field = ordering.custom_group(db, access, group, project_id, clauses, args, saved="query_id" in params)
    return params, group, group_field, scope, owners


def _issue_parameters(query, allowed, limit):
    params = query_parameters(query, allowed, extra=ISSUE_FILTER, max_fields=limit + 16)
    if len(allowed & params.keys()) > limit or len(params.keys() - allowed) > 16:
        raise InvalidProjectQuery
    return params


def ordered_issue_ids(db, access, session, project_id, query, issue_ids, search, language, *, explicit=None):
    """Reapply a browser list in the detail snapshot, including the lookahead row."""
    key = str(project_id) if project_id else None
    if project_scope(db, key, access) != project_id:
        raise ProjectUnavailable
    params = _issue_parameters(query, PARAMS | CONDITIONS, 11 + len(ISSUE_DATES))
    visible, args = access.visible()
    clauses = [visible]
    params, group, field, _, _ = _collection_scope(
        db, access, _issue_settings(db), project_id, params, _direct_conditions(params, True), clauses, args,
        issue_ids=issue_ids, session=session, search=search, language=language, explicit=explicit,
    )
    order = ordering.build(db, access, params.get("sort", "id:desc"), group, field, project_id)
    sql = "SELECT i.id" + BASE + LINKS + order.joins + " WHERE " + " AND ".join(clauses)
    return [_id(row[0]) for row in db.execute(sql + " ORDER BY " + order.sql + " LIMIT 501",
                                               (*order.join_args, *args, *order.args))]


@dataclass(frozen=True)
class IssueQuery:
    route: re.Match[str] | dict
    params: dict
    direct: dict
    explicit: dict | None
    requested: set[str]
    offset: int
    limit: int
    nometa: bool

    @classmethod
    def parse(cls, route, query: bytes, nometa: bool, *, listing=False, gantt=False, calendar=False,
              session=None, explicit=None) -> IssueQuery:
        detail = route["id"]
        allowed = {"include"} if detail else PARAMS | {"include"} | CONDITIONS
        # Browser schedules can combine list filters, the current author, issue IDs and date ranges.
        fields = 10 if calendar or listing else 8
        if session and (gantt or calendar):
            fields = 11
        if listing or gantt or calendar:
            fields += len(ISSUE_DATES) + 1
        if detail:
            params = query_parameters(query, allowed)
        elif listing or gantt or calendar:
            params = _issue_parameters(query, allowed, fields)
        else:
            params, explicit = api_parameters(query, allowed, ISSUE_FILTER, fields)
        direct = _direct_conditions(params, listing or calendar)
        requested = issue_includes(params.pop("include", ""), bool(detail))
        if (not detail and route["key"] and "project_id" in params) or params.get("project_id") == "":
            raise InvalidProjectQuery
        offset, limit = pagination(params)
        if "query_id" in params and (direct or params.keys() & (FILTERS | {"issue_id", "subproject_id"})):
            raise InvalidProjectQuery
        return cls(route, params, direct, explicit, requested, offset, limit, nometa)


def read_issues(path: Path, route: re.Match[str], query: bytes, nometa: bool,
                origin: str, thumbnails: str, language: bytes = b"",
                *, credential: tuple[bytes, bytes] | None = None, render_detail=None, render_list=None, exporting=False,
                render_feed=None,
                issue_ids=(), gantt=False, render_calendar=None, default_list=None, session=None, search=None, explicit=None):
    listing = render_list or render_feed
    selection = IssueQuery.parse(route, query, nometa, listing=listing, gantt=gantt, calendar=render_calendar,
                                 session=session, explicit=explicit)
    authenticated = render_detail or listing or render_calendar
    if session is not None and (credential is not None or not authenticated):
        raise ProjectUnavailable
    source = session.snapshot(path) if session is not None else resource_snapshot(path, credential)
    with source as (db, caller):
        if authenticated and caller is None:
            raise LoginRequired
        return issue_document(
            db, selection, caller, origin, thumbnails, language,
            render_detail=render_detail, render_list=render_list, exporting=exporting, render_feed=render_feed,
            issue_ids=issue_ids, gantt=gantt, render_calendar=render_calendar, default_list=default_list,
            session=session, search=search,
        )


def issue_document(db, selection: IssueQuery, caller: Caller | None, origin: str, thumbnails: str | None,
                   language: bytes, *, render_detail=None, render_list=None, exporting=False, render_feed=None,
                   issue_ids=(), gantt=False, render_calendar=None, default_list=None, session=None, search=None):
    """Scope the entire response to the caller and one authorized database transaction."""
    route = selection.route
    detail = route["id"]
    offset, limit = selection.offset, selection.limit
    requested, nometa = selection.requested, selection.nometa
    # Scope construction consumes project predicates and expands saved filters.
    params, direct = selection.params.copy(), selection.direct.copy()
    explicit = selection.explicit.copy() if selection.explicit is not None else None
    metadata = {}
    project_id = group = group_field = None
    if gantt:
        sizes = ()
        limit = _gantt_limit(db)
    elif render_list:
        sizes = _list_sizes(db)
        if "limit" not in params:
            offset, limit = pagination(dict(params, limit=str(sizes[0])))
    settings = _issue_settings(db)
    access = project_access(db, caller=caller)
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
        if render_calendar and not schedule_allowed(db, access, project_id, "calendar"):
            raise ProjectUnavailable
        if gantt and not gantt_allowed(db, access, project_id):
            raise ProjectUnavailable
        params, group, group_field, scope, owners = _collection_scope(
            db, access, settings, project_id, params, direct, clauses, args, issue_ids=issue_ids,
            session=session, search=search, language=language, default_list=default_list, gantt=gantt,
            calendar=render_calendar is not None, explicit=explicit,
        )
        if render_calendar:
            # Calendar dates, milestone scope and issue selection must share the same snapshot.
            return render_calendar(db, access, project_id, settings, clauses, args, language, scope, owners)
    if exporting:
        offset, limit = 0, export_limit(db)
        if limit is None:
            raise ValueError("Unsupported issue export limit")
    if gantt:
        order = ordering.Order("p.lft, i.id")
    else:
        order = ordering.build(db, access, params.get("sort", "id:desc"), group, group_field, project_id)
    source = BASE + LINKS + order.joins
    bindings = (*order.join_args, *args)
    where = " WHERE " + " AND ".join(clauses)
    if render_feed:
        # Feed limits apply to the entire authorized query, independently of list pagination.
        return render_feed(db, access, project_id, settings, source, where, bindings, order.sql, order.args)
    if not (detail or nometa or params.get("nometa", "").strip()):
        total = db.execute("SELECT count(*)" + BASE + where, args).fetchone()[0]
        metadata = {"total_count": total, "offset": offset, "limit": limit}
    columns = LIST_COLUMNS if render_list else COLUMNS
    if gantt:
        columns += ", v.effective_date, v.status AS version_status"
    cursor = db.execute(columns + source + where + " ORDER BY " + order.sql + " LIMIT ? OFFSET ?",
                        (*bindings, *order.args, limit, offset))
    rows = cursor if exporting else cursor.fetchall()
    if detail and not rows:
        raise ProjectUnavailable if caller else LoginRequired
    resolve = access.resolve_names(db, settings, language)
    if render_list:
        scope = {} if exporting or gantt else {"selection": (where, args)}
        return render_list(db, access, project_id, rows, settings, resolve, metadata, group, sizes, **scope)
    items = _items(db, rows, access, settings, resolve, extended_prose=render_detail is not None)
    if items and requested:
        add_includes(db, access, items, requested, bool(detail), origin, thumbnails, resolve,
                     numbered=render_detail is not None)
    if detail:
        if render_detail:
            return render_detail(db, caller, items[0], language, access=access)
        return document("issue", items[0], route["format"])
    return document("issues", items, route["format"], **metadata)
