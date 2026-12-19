# SPDX-License-Identifier: GPL-2.0-or-later
"""Anonymous project index and detail for the standalone SQLite application."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl

from python_catalog import (
    PROJECT_ASSOCIATIONS, MAX_ROWS, MAX_VALUES, LoginRequired, _boolean, _identity,
    custom_field, document, public_snapshot,
)
from python_tracker_xml_route import _text
from python_trackers_route import _id

PROJECT_PATH = re.compile(r"/projects(?:/([a-zA-Z0-9_-]{1,100}))?\.(json|xml)")
SORT_COLUMNS = {
    "name": "name", "status": "status", "short_description": "description",
    "homepage": "homepage", "identifier": "identifier", "is_public": "is_public",
    "created_on": "created_on", "updated_on": "updated_on",
}
INDEX_PARAMETERS = {"page", "offset", "limit", "sort", "nometa", "status", "include"}
SELECT = """
    SELECT p.id, p.name, p.identifier, p.description, p.homepage, p.status, p.is_public,
           p.inherit_members, p.created_on, p.updated_on, p.default_version_id,
           p.default_assigned_to_id, parent.id AS parent_id, parent.name AS parent_name
    FROM projects p LEFT JOIN projects parent ON parent.id = p.parent_id
        AND parent.is_public = 1 AND parent.status IN (1, 5)
"""


class InvalidProjectQuery(Exception):
    """Unsupported parameters must never turn into an unfiltered query."""


class ProjectNotFound(Exception):
    pass


class ProjectUnavailable(Exception):
    pass


def _number(value: str) -> int:
    if not re.fullmatch(r"-?[0-9]{1,15}", value):
        raise InvalidProjectQuery
    return int(value)


def _order(value: str) -> str:
    order = []
    if value:
        terms = value.split(",")
        if len(terms) > 3:
            raise InvalidProjectQuery
        for term in terms:
            key, _, direction = term.partition(":")
            if key not in SORT_COLUMNS or direction not in ("", "asc", "desc"):
                raise InvalidProjectQuery
            order.append("p." + SORT_COLUMNS[key] + (" DESC" if direction == "desc" else " ASC"))
    order.append("p.lft ASC")
    return ", ".join(order)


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
    order: str

    @classmethod
    def parse(cls, route: re.Match[str], query: bytes, nometa: bool) -> ProjectQuery:
        key, fmt = route.groups()
        params = query_parameters(query, INDEX_PARAMETERS if key is None else {"include"})
        includes = frozenset(v.strip() for v in params.get("include", "").split(",") if v.strip())
        if includes - PROJECT_ASSOCIATIONS.keys():
            raise InvalidProjectQuery
        # Redmine's list filter treats '*' as a literal. Multiple values use '|'.
        status = params.get("status", "1")
        if not re.fullmatch(r"[!=]?(?:[15]|\*)(?:\|(?:[15]|\*))*", status):
            raise InvalidProjectQuery
        values = status.lstrip("!=").split("|")
        statuses = tuple(code for code in (1, 5) if (str(code) in values) != status.startswith("!"))
        offset, limit = pagination(params)
        return cls(key, fmt, includes, offset, limit, nometa or bool(params.get("nometa", "").strip()),
                   statuses, _order(params.get("sort", "")))


def project_row(db: sqlite3.Connection, key: str) -> sqlite3.Row:
    numeric = key.isdigit()
    if numeric and int(key) > 2**63 - 1:
        raise ProjectNotFound
    column = "p.id" if numeric else "p.identifier"
    matches = db.execute(SELECT + f" WHERE {column} = ? LIMIT 2", (key,)).fetchall()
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


def _select(db: sqlite3.Connection, query: ProjectQuery) -> tuple[list[sqlite3.Row], dict]:
    if query.key is not None:
        row = project_row(db, query.key)
        require_public(row)
        return [row], {}

    args = query.statuses
    marks = ",".join("?" for _ in args) or "NULL"
    where = f" WHERE p.is_public = 1 AND p.status IN ({marks})"
    metadata = {}
    if not query.nometa:
        total = db.execute("SELECT count(*) FROM projects p" + where, args).fetchone()[0]
        metadata = {"total_count": total, "offset": query.offset, "limit": query.limit}
    rows = db.execute(SELECT + where + " ORDER BY " + query.order + " LIMIT ? OFFSET ?",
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
    formats = {
        "firstname_lastname": f"{first} {last}",
        "firstname_lastinitial": f"{first} {last[:1]}.",
        "firstinitial_lastname": re.sub(r"([^\W\d_])[^\W\d_]*\.?", r"\1.", first) + " " + last,
        "firstname": first,
        "lastname_firstname": f"{last} {first}",
        "lastnamefirstname": last + first,
        "lastname_comma_firstname": f"{last}, {first}",
        "lastname": last,
        "username": person["login"],
    }
    if fmt not in formats:
        raise ValueError("Unsupported user format")
    return {"id": identifier, "name": _text(formats[fmt], required=True)}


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


def _defaults(db: sqlite3.Connection, row: sqlite3.Row, item: dict) -> None:
    if row["default_version_id"] is not None:
        # Apply Project#shared_versions within the visible project tree.
        version = db.execute(
            "SELECT v.id, v.name FROM versions v JOIN projects owner ON owner.id = v.project_id "
            "JOIN projects target ON target.id = ? "
            "WHERE v.id = ? AND owner.is_public = 1 AND owner.status IN (1, 5) "
            + VERSION_SHARING, (row["id"], _id(row["default_version_id"])),
        ).fetchone()
        if version is None:
            raise ValueError("Unsupported default version")
        item["default_version"] = _identity(version)
    if row["default_assigned_to_id"] is not None:
        identifier = _id(row["default_assigned_to_id"])
        assignee = assignees(db, {identifier}).get(identifier)
        if assignee:
            item["default_assignee"] = assignee


def anonymous_roles(db: sqlite3.Connection, ids: list[int]) -> dict[int, list[sqlite3.Row]]:
    """Resolve the anonymous built-in role or each project's group override."""
    builtin = db.execute("SELECT id, builtin, permissions, settings FROM roles WHERE builtin = 2 LIMIT 2").fetchall()
    groups = db.execute("SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2").fetchall()
    if len(builtin) != 1 or len(groups) != 1:
        raise ValueError("Ambiguous anonymous role or group")
    marks = ",".join("?" for _ in ids)
    rows = db.execute(
        "SELECT m.project_id, m.id AS membership, r.id, r.builtin, r.permissions, r.settings "
        "FROM members m LEFT JOIN member_roles mr ON mr.member_id = m.id "
        "LEFT JOIN roles r ON r.id = mr.role_id "
        f"WHERE m.user_id = ? AND m.project_id IN ({marks}) LIMIT ?",
        (_id(groups[0]["id"]), *ids, MAX_VALUES + 1),
    )
    overrides = defaultdict(list)
    memberships = {}
    for index, row in enumerate(rows):
        pid = row["project_id"]
        if (index >= MAX_VALUES or row["id"] is None or
                memberships.setdefault(pid, row["membership"]) != row["membership"]):
            raise ValueError("Unsupported anonymous group membership")
        overrides[pid].append(row)
    return {pid: overrides.get(pid, builtin) for pid in ids}


def add_custom_fields(db: sqlite3.Connection, model: str, items: dict, roles_by_item: dict) -> None:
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
            "SELECT i.id, f.id FROM issues i JOIN custom_fields f ON f.type = 'IssueCustomField' "
            f"WHERE i.id IN ({marks}) AND EXISTS (SELECT 1 FROM custom_fields_trackers ct "
            "WHERE ct.tracker_id = i.tracker_id AND ct.custom_field_id = f.id) "
            "AND (f.is_for_all = 1 OR EXISTS (SELECT 1 FROM custom_fields_projects cp "
            "WHERE cp.project_id = i.project_id AND cp.custom_field_id = f.id))", tuple(items),
        )))
    visible = {}
    for item_id in items:
        role_ids = {_id(role["id"]) for role in roles_by_item[item_id]}
        visible[item_id] = {
            field["id"]: field for field in fields
            if (model != "Issue" or (item_id, field["id"]) in applicable)
            and (_boolean(field["visible"]) or role_ids & field_roles[field["id"]])
        }
    values = defaultdict(list)
    # User custom fields are stored against the Principal base class.
    owner_type = "Principal" if model == "User" else model
    rows = db.execute(
        "SELECT customized_id, custom_field_id, value FROM custom_values "
        f"WHERE customized_type=? AND customized_id IN ({marks}) ORDER BY id LIMIT ?",
        (owner_type, *items, MAX_VALUES + 1),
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
        "WHERE p.id IN ({ids}) AND e.type = 'TimeEntryActivity' AND e.active = 1 "
        "AND NOT EXISTS (SELECT 1 FROM enumerations override "
        "WHERE override.type = 'TimeEntryActivity' AND override.project_id = p.id "
        "AND override.parent_id = e.id) ORDER BY e.id"
    ),
    "issue_custom_fields": (
        "SELECT p.id, f.id, f.name FROM projects p JOIN custom_fields f "
        "ON f.is_for_all = 1 OR EXISTS (SELECT 1 FROM custom_fields_projects cf "
        "WHERE cf.project_id = p.id AND cf.custom_field_id = f.id) "
        "WHERE p.id IN ({ids}) AND f.type = 'IssueCustomField' ORDER BY f.position"
    ),
}


def permissions_for(roles: list[sqlite3.Row], *, check_trackers: bool = False) -> set[str]:
    # Redmine's Role::PermissionsAttributeCoder extracts Ruby symbol names.
    permissions = set()
    for role in roles:
        raw = role["permissions"]
        if raw is not None and not isinstance(raw, str):
            raise ValueError("Unsupported role permissions")
        granted = re.findall(r":([a-z0-9_]+)", raw or "")
        if (check_trackers and "view_issues" in granted
                and role["settings"] not in (None, "", "--- {}\n")):
            raise ValueError("Tracker-specific permissions require Rails")
        permissions.update(granted)
    return permissions


def _includes(db: sqlite3.Connection, items: dict, roles: dict, requested: frozenset[str]) -> None:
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
    for pid, item in items.items():
        enabled = {entry["name"] for entry in modules[pid]}
        permissions = permissions_for(
            roles[pid], check_trackers="trackers" in requested and "issue_tracking" in enabled,
        )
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
            item[name] = []
            allowed[name].append(pid)

    for name, ids in allowed.items():
        sql = RELATED[name].format(ids=",".join("?" for _ in ids))
        for index, (pid, identifier, label) in enumerate(db.execute(
            sql + " LIMIT ?", (*ids, MAX_VALUES + 1),
        )):
            if index >= MAX_VALUES:
                raise ValueError("Too many related records")
            items[pid][name].append({"id": _id(identifier), "name": _text(label, required=True)})


def _projects(db: sqlite3.Connection, query: ProjectQuery) -> tuple[list[dict], dict]:
    rows, metadata = _select(db, query)
    if not rows:
        return [], metadata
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
            _defaults(db, row, item)
        items[item["id"]] = item
    roles = anonymous_roles(db, list(items))
    add_custom_fields(db, "Project", items, roles)
    _includes(db, items, roles, query.include)
    for row in rows:
        item = items[row["id"]]
        item["created_on"] = timestamp(row["created_on"])
        item["updated_on"] = timestamp(row["updated_on"])
    return list(items.values()), metadata


def read_projects(path: Path, query: ProjectQuery) -> bytes:
    with public_snapshot(path) as db:
        items, metadata = _projects(db, query)
    if query.key is not None:
        return document("project", items[0], query.format_name)
    return document("projects", items, query.format_name, **metadata)
