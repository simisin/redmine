# SPDX-License-Identifier: GPL-2.0-or-later
"""Read Redmine groups, their users and the caller's visible project associations."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from python_catalog import MAX_ROWS, LoginRequired, _identity, document
from python_core_auth import Caller
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, add_custom_fields, assignees, query_parameters,
    resource_snapshot,
)
from python_core_users import memberships, principal_visible
from python_trackers_route import _id

GROUP_PATH = re.compile(r"/groups(?:/(?P<id>[0-9]{1,19}))?\.(?P<format>json|xml)")
BUILTINS = {"GroupAnonymous": "anonymous", "GroupNonMember": "non_member"}
GROUP_TYPES = ("Group", *BUILTINS)


def group_items(db: sqlite3.Connection, identifier: int | None, builtin: bool, caller: Caller | None) -> list[dict]:
    types = GROUP_TYPES if identifier is not None or builtin else ("Group",)
    where = "type IN (" + ",".join("?" for _ in types) + ")"
    args = list(types)
    if identifier is None:
        if caller is None:
            raise LoginRequired
        if not caller.admin:
            raise ProjectUnavailable
    else:
        if not 0 < identifier <= 2**63 - 1 or not principal_visible(db, identifier, caller):
            raise ProjectNotFound
        where += " AND id=?"
        args.append(identifier)
        if not caller or not caller.admin:
            where += " AND status=1"
    rows = db.execute(
        f"SELECT id,lastname AS name,type FROM users WHERE {where} ORDER BY type,lastname,id LIMIT ?",
        (*args, MAX_ROWS + 1),
    ).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many groups")
    if identifier is not None and not rows:
        raise ProjectNotFound
    result, ordinary = [], {}
    for row in rows:
        item = _identity(row)
        if row["type"] in BUILTINS:
            # The group API uses the stored lastname, while member lists use localized names.
            item["builtin"] = BUILTINS[row["type"]]
        else:
            ordinary[item["id"]] = item
        result.append(item)
    # Group#visible_custom_field_values filters hidden fields even for administrators.
    add_custom_fields(db, "Group", ordinary, dict.fromkeys(ordinary, ()))
    return result


def _users(db: sqlite3.Connection, identifier: int) -> list[dict]:
    rows = db.execute("""
        SELECT u.id FROM groups_users gu JOIN users u ON u.id=gu.user_id
        WHERE gu.group_id=? AND u.type='User' ORDER BY u.id LIMIT ?
    """, (identifier, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many group users")
    names = assignees(db, {_id(r["id"]) for r in rows})
    return [names[r["id"]] for r in rows]


def read_groups(path: Path, route: re.Match[str], query: bytes,
                credential: tuple[bytes, bytes] | None = None) -> bytes:
    identifier = int(route["id"]) if route["id"] else None
    params = query_parameters(query, {"include"} if identifier is not None else {"builtin"})
    includes = {value.strip() for value in params.get("include", "").split(",") if value.strip()}
    if includes - {"users", "memberships"} or params.get("builtin", "0") not in ("0", "1"):
        raise InvalidProjectQuery
    with resource_snapshot(path, credential) as (db, caller):
        items = group_items(db, identifier, params.get("builtin") == "1", caller)
        if identifier is None:
            return document("groups", items, route["format"])
        item = items[0]
        if "users" in includes and "builtin" not in item:
            item["users"] = _users(db, identifier)
        if "memberships" in includes:
            item["memberships"] = memberships(db, identifier, caller)
        return document("group", item, route["format"])
