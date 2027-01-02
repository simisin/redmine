# SPDX-License-Identifier: GPL-2.0-or-later
"""Public and authenticated project reads for the standalone SQLite application."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl

from python_catalog import (
    PROJECT_ASSOCIATIONS, MAX_ROWS, MAX_VALUES, LoginRequired, _boolean, _identity,
    custom_field, document, public_snapshot,
)
from python_core_auth import Caller, UnknownApiKey, authenticated_snapshot
from python_core_filter_arrays import InvalidProjectQuery, api_parameters
from python_tracker_xml_route import _text
from python_trackers_route import _id

PROJECT_PATH = re.compile(r"/projects(?:/(?P<key>[a-zA-Z0-9_-]{1,100}))?\.(?P<format>json|xml)")
SORT_COLUMNS = {
    "name": "name", "status": "status", "short_description": "description",
    "homepage": "homepage", "identifier": "identifier", "is_public": "is_public",
    "created_on": "created_on", "updated_on": "updated_on",
}
PROJECT_FIELDS = {"name", "description", "parent_id", "created_on", "updated_on"}
INDEX_PARAMETERS = PROJECT_FIELDS | {"page", "offset", "limit", "sort", "nometa", "status", "include", "id",
                                     "is_public", "query_id", "group_by"}
PROJECT_FIELD = re.compile(r"cf_[1-9][0-9]{0,17}")
ALL_PROJECTS = """
    SELECT p.id, p.name, p.identifier, p.description, p.homepage, p.status, p.is_public,
           p.inherit_members, p.created_on, p.updated_on, p.default_version_id,
           p.default_assigned_to_id, parent.id AS parent_id, parent.name AS parent_name
    FROM projects p LEFT JOIN projects parent ON parent.id = p.parent_id
"""
SELECT = ALL_PROJECTS + " AND parent.status IN (1, 5) AND {parent_visible}"


class ProjectNotFound(Exception):
    pass


class ProjectUnavailable(Exception):
    pass


def _number(value: str) -> int:
    if not re.fullmatch(r"-?[0-9]{1,15}", value):
        raise InvalidProjectQuery
    return int(value)


def project_order(sort: str, group: str = "", atom: bool = False) -> str:
    if atom:
        return "p.created_on DESC,p.lft"
    terms = sort.split(",") if sort else []
    if len(terms) > 3 or group not in ("", "is_public"):
        raise InvalidProjectQuery
    order = []
    group_order = None
    for term in terms:
        key, _, direction = term.partition(":")
        if (key not in SORT_COLUMNS and key != "parent_id") or direction not in ("", "asc", "desc"):
            raise InvalidProjectQuery
        clause = "p.lft" if key == "parent_id" else "p." + SORT_COLUMNS[key] + (" DESC" if direction == "desc" else " ASC")
        if key == group:
            group_order = group_order or clause
        else:
            order.append(clause)
    if group:
        order.insert(0, group_order or "p.is_public ASC")
    return ", ".join([*order, "p.lft ASC"])


def query_parameters(query: bytes, allowed: set[str], *, extra: re.Pattern | None = None,
                     max_fields: int = 8) -> dict[str, str]:
    if len(query) > 2048:
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl(query.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=max_fields, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    params = dict(pairs)
    unknown = params.keys() - allowed
    if len(pairs) != len(params) or any(extra is None or not extra.fullmatch(name) for name in unknown):
        raise InvalidProjectQuery
    return params


def pagination(params: dict[str, str]) -> tuple[int, int]:
    limit = _number(params.get("limit", "25"))
    limit = min(limit, 100) if limit > 0 else 25
    if params.get("offset"):
        offset = max(0, _number(params["offset"]))
    else:
        offset = max(0, _number(params.get("page", "1")) - 1) * limit
    return offset, limit


@dataclass(frozen=True)
class ProjectQuery:
    key: str | None
    format_name: str
    include: frozenset[str]
    offset: int
    limit: int
    nometa: bool
    statuses: tuple[int, ...]
    sort: str | None
    group: str
    filters: tuple[tuple[str, str, tuple[int, ...]], ...]
    expressions: tuple[tuple[str, str | tuple[str, tuple[str, ...]]], ...]
    query_id: str | None

    @classmethod
    def parse(cls, route: re.Match[str], query: bytes, nometa: bool) -> ProjectQuery:
        key, fmt = route.groups()
        explicit = None
        if key is None:
            params, explicit = api_parameters(query, INDEX_PARAMETERS, PROJECT_FIELD, len(INDEX_PARAMETERS))
        else:
            params = query_parameters(query, {"include"})
        if explicit is None:
            expressions = tuple((k, v) for k, v in params.items() if k in PROJECT_FIELDS or PROJECT_FIELD.fullmatch(k))
        else:
            # Keep operands separate, including literal pipes and leading operators.
            expressions = tuple((k, (op, tuple(values))) for k, (op, values) in explicit.items())
        if sum(k.startswith("cf_") for k, _ in expressions) > 16 or any(not value for _, value in expressions):
            raise InvalidProjectQuery
        if "query_id" in params and (expressions or params.keys() & {"status", "id", "is_public", "group_by"}):
            raise InvalidProjectQuery
        includes = frozenset(v.strip() for v in params.get("include", "").split(",") if v.strip())
        if includes - PROJECT_ASSOCIATIONS.keys():
            raise InvalidProjectQuery
        # Redmine's list filter treats '*' as a literal. Multiple values use '|'.
        status = params.get("status", "1|5" if explicit is not None or "query_id" in params else "1")
        if not re.fullmatch(r"[!=]?(?:[15]|\*)(?:\|(?:[15]|\*))*", status):
            raise InvalidProjectQuery
        values = status.lstrip("!=").split("|")
        statuses = tuple(code for code in (1, 5) if (str(code) in values) != status.startswith("!"))
        filters = []
        for name, pattern in (("id", r"[1-9][0-9]{0,18}"), ("is_public", "[01]")):
            if name in params:
                raw = params[name]
                values = raw[1:] if raw.startswith(("!", "=")) else raw
                parts = values.split("|")
                if name == "id" and {"mine", "bookmarks"}.intersection(parts):
                    expressions += ((name, raw),)
                    continue
                if len(parts) > MAX_ROWS or any(not re.fullmatch(pattern, v) or int(v) > 2**63 - 1 for v in parts):
                    raise InvalidProjectQuery
                filters.append((name, "NOT IN" if raw.startswith("!") else "IN", tuple(map(int, parts))))
        offset, limit = pagination(params)
        return cls(key, fmt, includes, offset, limit, nometa or bool(params.get("nometa", "").strip()),
                   statuses, params.get("sort"), params.get("group_by", ""), tuple(filters),
                   expressions, params.get("query_id"))


def project_visibility(alias: str, caller: Caller | None, permission: str | None = "view_project") -> tuple[str, tuple[int, ...]]:
    if caller is None:
        return f"{alias}.is_public=TRUE", ()
    if caller.admin:
        return "TRUE", ()
    if permission and not caller.permits_scope(permission):
        return "FALSE", ()
    # Redmine materializes group and inherited grants on the user's membership.
    return f"""({alias}.is_public=TRUE OR EXISTS (
        SELECT 1 FROM members m JOIN member_roles mr ON mr.member_id=m.id
        JOIN roles r ON r.id=mr.role_id AND r.builtin=0
        WHERE m.project_id={alias}.id AND m.user_id=?))""", (caller.user["id"],)


def project_row(db: sqlite3.Connection, key: str, caller: Caller | None = None) -> sqlite3.Row:
    numeric = key.isdigit()
    if numeric and int(key) > 2**63 - 1:
        raise ProjectNotFound
    column = "p.id" if numeric else "p.identifier"
    parent, args = project_visibility("parent", caller)
    matches = db.execute(SELECT.format(parent_visible=parent) + f" WHERE {column} = ? LIMIT 2",
                         (*args, key)).fetchall()
    if not matches:
        raise ProjectNotFound
    if len(matches) != 1:
        raise ProjectUnavailable
    return matches[0]


def require_public(row: sqlite3.Row) -> None:
    if row["status"] not in (1, 5):
        raise ProjectUnavailable
    if not _boolean(row["is_public"]):
        raise LoginRequired


def visible_project(db: sqlite3.Connection, key: str, caller: Caller | None,
                    permission: str = "view_project") -> sqlite3.Row:
    """Resolve a project for a public read permission independent of project modules."""
    row = project_row(db, key, caller)
    require_visible(db, row, caller, permission)
    return row


def require_visible(db: sqlite3.Connection, row: sqlite3.Row, caller: Caller | None,
                    permission: str | None) -> None:
    if caller is None:
        require_public(row)
    else:
        visible, grants = project_visibility("p", caller, permission)
        if row["status"] not in (1, 5) or not db.execute(
            f"SELECT 1 FROM projects p WHERE p.id=? AND {visible}", (row["id"], *grants),
        ).fetchone():
            raise ProjectUnavailable


def _select(db: sqlite3.Connection, query: ProjectQuery, caller: Caller | None, language: bytes) -> tuple[list[sqlite3.Row], dict]:
    if query.key is not None:
        return [visible_project(db, query.key, caller)], {}

    visible, grants = project_visibility("p", caller)
    args = grants + query.statuses
    marks = ",".join("?" for _ in query.statuses) or "NULL"
    where = f" WHERE {visible} AND p.status IN ({marks})"
    for name, operator, values in query.filters:
        marks = ",".join("?" for _ in values)
        where += f" AND p.{name} {operator} ({marks})"
        args += tuple(map(bool, values)) if name == "is_public" else values
    if query.expressions or query.query_id is not None:
        from python_core_project_query import api_conditions

        conditions, bindings, order = api_conditions(db, caller, query, language)
        for clause in conditions:
            where += f" AND ({clause})"
        args += tuple(bindings)
    else:
        order = project_order(query.sort or "", query.group)
    # Parent filters must use the same visibility join for counts and rows.
    parent, parent_args = project_visibility("parent", caller)
    source = SELECT.format(parent_visible=parent) + where
    args = (*parent_args, *args)
    metadata = {}
    if not query.nometa:
        total = db.execute(f"SELECT count(*) FROM ({source}) matching_projects", args).fetchone()[0]
        metadata = {"total_count": total, "offset": query.offset, "limit": query.limit}
    rows = db.execute(source + " ORDER BY " + order + " LIMIT ? OFFSET ?",
                      (*args, query.limit, query.offset)).fetchall()
    return rows, metadata


def timestamp(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("Invalid project timestamp")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def assignees(db: sqlite3.Connection, ids: set[int], *, anonymous: str | None = None) -> dict[int, dict]:
    if not ids:
        return {}
    setting = db.execute("SELECT value FROM settings WHERE name='user_format' LIMIT 2").fetchall()
    if len(setting) > 1:
        raise ValueError("Ambiguous user format")
    fmt = setting[0][0] if setting else "firstname_lastname"
    marks = ",".join("?" for _ in ids)
    rows = db.execute(
        f"SELECT id, type, firstname, lastname, login FROM users WHERE id IN ({marks})", tuple(ids),
    ).fetchall()
    return {row["id"]: display_name(row, fmt, anonymous) for row in rows}


def display_name(person: sqlite3.Row, fmt: str, anonymous: str | None = None) -> dict:
    identifier = _id(person["id"])
    if person["type"] == "AnonymousUser" and anonymous is not None:
        return {"id": identifier, "name": anonymous}
    last = _text(person["lastname"]) or ""
    if person["type"] == "Group":
        return {"id": identifier, "name": last}
    if person["type"] != "User":
        raise ValueError("Unsupported project assignee")
    first = _text(person["firstname"]) or ""
    return {"id": identifier, "name": _text(format_user_name(first, last, person["login"], fmt), required=True)}


def user_order(fmt: str | None, alias: str) -> tuple[str, ...]:
    """Use the same name components and stable ID as User.fields_for_order_statement."""
    if fmt == "username":
        fields = ("login", "id")
    elif fmt in ("firstname", "lastname"):
        fields = (fmt, "id")
    elif fmt in ("lastname_firstname", "lastnamefirstname", "lastname_comma_firstname"):
        fields = ("lastname", "firstname", "id")
    else:
        fields = ("firstname", "lastname", "id")
    return tuple(f"{alias}.{key}" for key in fields)


def format_user_name(first, last, login, fmt):
    formats = {
        "firstname_lastname": f"{first} {last}",
        "firstname_lastinitial": f"{first} {last[:1]}.",
        "firstinitial_lastname": re.sub(r"([^\W\d_])[^\W\d_]*\.?", r"\1.", first) + " " + last,
        "firstname": first,
        "lastname_firstname": f"{last} {first}",
        "lastnamefirstname": last + first,
        "lastname_comma_firstname": f"{last}, {first}",
        "lastname": last,
        "username": login,
    }
    if fmt not in formats:
        raise ValueError("Unsupported user format")
    return formats[fmt]


# Project#shared_versions applies these sharing modes to a destination project.
VERSION_SHARING = """
AND (owner.id = target.id OR v.sharing = 'system'
  OR (v.sharing IN ('hierarchy', 'descendants')
      AND owner.lft < target.lft AND owner.rgt > target.rgt)
  OR (v.sharing = 'hierarchy' AND owner.lft > target.lft AND owner.rgt < target.rgt)
  OR (v.sharing = 'tree' AND EXISTS (
      SELECT 1 FROM projects root WHERE root.parent_id IS NULL
      AND root.lft <= target.lft AND root.rgt >= target.rgt
      AND root.lft <= owner.lft AND root.rgt >= owner.rgt)))
"""


def default_version(db, pid, vid, caller):
    # Apply Project#shared_versions within the visible project tree.
    visible, args = project_visibility("owner", caller)
    version = db.execute(
        "SELECT v.id, v.name FROM versions v JOIN projects owner ON owner.id = v.project_id "
        "JOIN projects target ON target.id = ? "
        f"WHERE v.id = ? AND {visible} AND owner.status IN (1, 5) "
        + VERSION_SHARING, (pid, _id(vid), *args),
    ).fetchone()
    if version is None:
        raise ValueError("Unsupported default version")
    return version


def _defaults(db: sqlite3.Connection, row: sqlite3.Row, item: dict, caller: Caller | None) -> None:
    if row["default_version_id"] is not None:
        version = default_version(db, row["id"], row["default_version_id"], caller)
        item["default_version"] = _identity(version)
    if row["default_assigned_to_id"] is not None:
        identifier = _id(row["default_assigned_to_id"])
        assignee = assignees(db, {identifier}).get(identifier)
        if assignee:
            item["default_assignee"] = assignee


def anonymous_roles(db: sqlite3.Connection, ids: list[int]) -> dict[int, list[sqlite3.Row]]:
    return project_roles(db, ids, None)


def project_roles(db: sqlite3.Connection, ids: list[int], caller: Caller | None) -> dict[int, list[sqlite3.Row]]:
    """Prefer personal memberships over public group overrides and built-in defaults."""
    if not ids or (caller and caller.admin):
        return {pid: [] for pid in ids}
    code, group = (1, "GroupNonMember") if caller else (2, "GroupAnonymous")
    builtin = db.execute("SELECT id, builtin, permissions, settings FROM roles WHERE builtin=? LIMIT 2", (code,)).fetchall()
    groups = db.execute("SELECT id FROM users WHERE type=? LIMIT 2", (group,)).fetchall()
    if len(builtin) != 1 or len(groups) != 1:
        raise ValueError("Ambiguous built-in role or group")
    group_id = _id(groups[0]["id"])
    uid = caller.user["id"] if caller else group_id
    marks = ",".join("?" for _ in ids)
    rows = db.execute(
        "SELECT m.user_id, m.project_id, m.id AS membership, r.id, r.builtin, r.permissions, r.settings "
        "FROM members m LEFT JOIN member_roles mr ON mr.member_id = m.id "
        "LEFT JOIN roles r ON r.id = mr.role_id "
        f"WHERE m.user_id IN (?,?) AND m.project_id IN ({marks}) LIMIT ?",
        (uid, group_id, *ids, MAX_VALUES + 1),
    )
    overrides = defaultdict(list)
    memberships = {}
    for index, row in enumerate(rows):
        key = row["project_id"], row["user_id"]
        if (index >= MAX_VALUES or row["id"] is None or
                memberships.setdefault(key, row["membership"]) != row["membership"]):
            raise ValueError("Unsupported project membership")
        overrides[key].append(row)
    return {pid: overrides.get((pid, uid)) or overrides.get((pid, group_id)) or builtin for pid in ids}


ISSUE_FIELD_SCOPE = """
    FROM issues i JOIN custom_fields f ON f.type='IssueCustomField'
    WHERE EXISTS (SELECT 1 FROM custom_fields_trackers ct
                  WHERE ct.tracker_id=i.tracker_id AND ct.custom_field_id=f.id)
      AND (f.is_for_all=TRUE OR EXISTS (SELECT 1 FROM custom_fields_projects cp
                                    WHERE cp.project_id=i.project_id AND cp.custom_field_id=f.id))
"""


def field_owner(model: str) -> str:
    """Rails stores the base class name for polymorphic custom values."""
    if model in ("IssuePriority", "TimeEntryActivity", "DocumentCategory"):
        return "Enumeration"
    return "Principal" if model in ("User", "Group") else model


def add_custom_fields(db: sqlite3.Connection, model: str, items: dict, roles_by_item: dict,
                      *, admin: bool = False) -> None:
    """Apply field grants in the owning project of each record."""
    if not items:
        return
    field_type = model + "CustomField"
    fields = db.execute(
        "SELECT id, name, multiple, visible FROM custom_fields WHERE type=? "
        "ORDER BY position LIMIT ?", (field_type, MAX_ROWS + 1,),
    ).fetchall()
    if not fields:
        return
    if len(fields) > MAX_ROWS or len(fields) * len(items) > MAX_VALUES:
        raise ValueError("Too many custom fields")
    field_roles = defaultdict(set)
    for index, (field_id, role_id) in enumerate(db.execute(
        "SELECT custom_field_id, role_id FROM custom_fields_roles cr "
        "JOIN custom_fields f ON f.id = cr.custom_field_id WHERE f.type=? LIMIT ?",
        (field_type, MAX_VALUES + 1,),
    ).fetchall()):
        if index >= MAX_VALUES:
            raise ValueError("Too many field roles")
        field_roles[field_id].add(role_id)

    marks = ",".join("?" for _ in items)
    applicable = set()
    if model == "Issue":
        applicable = set(map(tuple, db.execute(
            f"SELECT i.id, f.id {ISSUE_FIELD_SCOPE} AND i.id IN ({marks})", tuple(items),
        )))
    visible = {}
    for item_id in items:
        role_ids = {_id(role["id"]) for role in roles_by_item[item_id]}
        visible[item_id] = {
            field["id"]: field for field in fields
            if (model != "Issue" or (item_id, field["id"]) in applicable)
            and (admin or _boolean(field["visible"]) or role_ids & field_roles[field["id"]])
        }
    values = defaultdict(list)
    rows = db.execute(
        "SELECT customized_id, custom_field_id, value FROM custom_values "
        f"WHERE customized_type=? AND customized_id IN ({marks}) ORDER BY id LIMIT ?",
        (field_owner(model), *items, MAX_VALUES + 1),
    ).fetchall()
    for index, (item_id, field_id, value) in enumerate(rows):
        if index >= MAX_VALUES:
            raise ValueError("Too many custom values")
        if field_id in visible[item_id]:
            values[item_id, field_id].append(_text(value))
    for item_id, item in items.items():
        if visible[item_id]:
            item["custom_fields"] = [
                custom_field(field, values[item_id, field_id]) for field_id, field in visible[item_id].items()
            ]


# The order here is the order of ProjectsHelper#render_api_includes.
RELATED = {
    "trackers": (
        "SELECT pt.project_id, t.id, t.name FROM projects_trackers pt "
        "JOIN trackers t ON t.id = pt.tracker_id WHERE pt.project_id IN ({ids}) ORDER BY t.position"
    ),
    "issue_categories": (
        "SELECT project_id, id, name FROM issue_categories WHERE project_id IN ({ids}) ORDER BY name"
    ),
    "time_entry_activities": (
        "SELECT p.id, e.id, e.name FROM projects p JOIN enumerations e "
        "ON e.project_id IS NULL OR e.project_id = p.id "
        "WHERE p.id IN ({ids}) AND e.type = 'TimeEntryActivity' AND e.active=TRUE "
        "AND NOT EXISTS (SELECT 1 FROM enumerations override "
        "WHERE override.type = 'TimeEntryActivity' AND override.project_id = p.id "
        "AND override.parent_id = e.id) ORDER BY e.id"
    ),
    "issue_custom_fields": (
        "SELECT p.id, f.id, f.name FROM projects p JOIN custom_fields f "
        "ON f.is_for_all=TRUE OR EXISTS (SELECT 1 FROM custom_fields_projects cf "
        "WHERE cf.project_id = p.id AND cf.custom_field_id = f.id) "
        "WHERE p.id IN ({ids}) AND f.type = 'IssueCustomField' ORDER BY f.position"
    ),
}


def tracker_settings(raw: str | None) -> tuple[dict, dict]:
    """Accept the two tracker maps emitted by Role#set_permission_trackers."""
    if raw in (None, "", "--- {}\n"):
        return {}, {}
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
    return flags, trackers


def tracker_ids(raw: str | None, permission: str = "view_issues") -> set[int] | None:
    flags, trackers = tracker_settings(raw)
    return trackers[permission] if flags.get(permission) == "0" else None


def permissions_for(roles: list[sqlite3.Row]) -> set[str]:
    # Redmine's Role::PermissionsAttributeCoder extracts Ruby symbol names.
    permissions = set()
    for role in roles:
        raw = role["permissions"]
        if raw is not None and not isinstance(raw, str):
            raise ValueError("Unsupported role permissions")
        granted = re.findall(r":([a-z0-9_]+)", raw or "")
        permissions.update(granted)
    return permissions


def global_permission(db: sqlite3.Connection, caller: Caller | None, permission: str) -> bool:
    if caller and caller.admin:
        return True
    if caller and not caller.permits_scope(permission):
        return False
    builtin = db.execute("SELECT permissions FROM roles WHERE builtin=? LIMIT 2", (1 if caller else 2,)).fetchall()
    if len(builtin) != 1:
        raise ValueError("Ambiguous built-in role")
    if permission in permissions_for(builtin):
        return True
    if not caller:
        return False
    # User#roles uses non-member group roles only in the absence of personal roles.
    sql = """SELECT DISTINCT r.id,r.permissions FROM roles r JOIN member_roles mr ON mr.role_id=r.id
             JOIN members m ON m.id=mr.member_id JOIN projects p ON p.id=m.project_id
             WHERE p.status<>9 AND """
    roles = db.execute(sql + "m.user_id=? LIMIT ?", (caller.user["id"], MAX_VALUES + 1)).fetchall()
    if not roles:
        roles = db.execute(sql + """p.is_public=TRUE AND m.user_id IN (
            SELECT id FROM users WHERE type='GroupNonMember') LIMIT ?""", (MAX_VALUES + 1,)).fetchall()
    if len(roles) > MAX_VALUES:
        raise ValueError("Too many global roles")
    return permission in permissions_for(roles)


def _visible_trackers(roles: list[sqlite3.Row]) -> set[int] | None:
    allowed = set()
    for role in roles:
        if "view_issues" in permissions_for([role]):
            ids = tracker_ids(role["settings"])
            if ids is None:
                return None
            allowed.update(ids)
    return allowed


def _includes(db: sqlite3.Connection, items: dict, roles: dict, requested: frozenset[str],
              caller: Caller | None) -> None:
    if not requested:
        return
    modules = defaultdict(list)
    marks = ",".join("?" for _ in items)
    for index, row in enumerate(db.execute(
        f"SELECT project_id, id, name FROM enabled_modules WHERE project_id IN ({marks}) "
        "ORDER BY id LIMIT ?", (*items, MAX_VALUES + 1),
    )):
        if index >= MAX_VALUES:
            raise ValueError("Too many enabled modules")
        modules[row["project_id"]].append(_identity(row))

    allowed = defaultdict(list)
    trackers = {}
    for pid, item in items.items():
        enabled = {entry["name"] for entry in modules[pid]}
        if caller and caller.admin:
            permissions = {"view_issues", "view_time_entries"}
        else:
            permissions = permissions_for(roles[pid])
            if caller and caller.scopes is not None:
                permissions.intersection_update(caller.scopes)
        for name in PROJECT_ASSOCIATIONS:
            if name not in requested:
                continue
            if name == "enabled_modules":
                item[name] = modules[pid]
                continue
            if name == "time_entry_activities":
                if "time_tracking" not in enabled or "view_time_entries" not in permissions:
                    continue
            elif "issue_tracking" not in enabled or "view_issues" not in permissions:
                continue
            if name == "trackers" and not (caller and caller.admin):
                trackers[pid] = _visible_trackers(roles[pid])
            item[name] = []
            allowed[name].append(pid)

    for name, ids in allowed.items():
        sql = RELATED[name].format(ids=",".join("?" for _ in ids))
        for index, (pid, identifier, label) in enumerate(db.execute(
            sql + " LIMIT ?", (*ids, MAX_VALUES + 1),
        )):
            if index >= MAX_VALUES:
                raise ValueError("Too many related records")
            if name == "trackers" and trackers.get(pid) is not None and identifier not in trackers[pid]:
                continue
            items[pid][name].append({"id": _id(identifier), "name": _text(label, required=True)})


def render_projects(db, query, caller, rows, metadata) -> bytes:
    if not rows:
        return document("projects", [], query.format_name, **metadata)
    items = {}
    for row in rows:
        item = _identity(row)
        item["identifier"] = _text(row["identifier"], required=True)
        item["description"] = _text(row["description"])
        item["homepage"] = _text(row["homepage"])
        if row["parent_id"] is not None:
            item["parent"] = {
                "id": _id(row["parent_id"]), "name": _text(row["parent_name"], required=True),
            }
        item["status"] = row["status"]
        item["is_public"] = _boolean(row["is_public"])
        item["inherit_members"] = _boolean(row["inherit_members"])
        if query.key is not None:
            _defaults(db, row, item, caller)
        items[item["id"]] = item
    roles = project_roles(db, list(items), caller)
    add_custom_fields(db, "Project", items, roles, admin=caller is not None and caller.admin)
    _includes(db, items, roles, query.include, caller)
    for row in rows:
        item = items[row["id"]]
        item["created_on"] = timestamp(row["created_on"])
        item["updated_on"] = timestamp(row["updated_on"])
    if query.key is not None:
        return document("project", items[rows[0]["id"]], query.format_name)
    return document("projects", list(items.values()), query.format_name, **metadata)


@contextmanager
def resource_snapshot(path: Path, credential: tuple[bytes, bytes] | None) -> Iterator[tuple[sqlite3.Connection, Caller | None]]:
    """Apply Rails public fallback and key usage accounting to project resources."""
    if credential is not None:
        try:
            with authenticated_snapshot(path, credential) as (db, caller):
                try:
                    yield db, caller
                    return
                except (ProjectUnavailable, ProjectNotFound) as error:
                    # Rails records a valid key use even when the project returns 403 or 404.
                    denial = error
            raise denial
        except UnknownApiKey:
            # Recheck anonymous access in a fresh read-only transaction after closing the writer.
            pass
    with public_snapshot(path) as db:
        yield db, None


def project_document(db: sqlite3.Connection, query: ProjectQuery, caller: Caller | None,
                     language: bytes = b"") -> bytes:
    """Select and render projects under the same authorization snapshot."""
    return render_projects(db, query, caller, *_select(db, query, caller, language))


def read_projects(path: Path, query: ProjectQuery, credential: tuple[bytes, bytes] | None = None,
                  language: bytes = b"") -> bytes:
    with resource_snapshot(path, credential) as (db, caller):
        return project_document(db, query, caller, language)
