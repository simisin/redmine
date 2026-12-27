# SPDX-License-Identifier: GPL-2.0-or-later
"""Project version lists and individual versions for the standalone SQLite core."""

from __future__ import annotations

import math
import sqlite3

from python_catalog import MAX_ROWS, _boolean
from python_core_auth import Caller
from python_core_issues import project_access
from python_core_projects import (
    VERSION_SHARING, ProjectNotFound, add_custom_fields, project_roles, project_visibility, timestamp,
)
from python_tracker_xml_route import _text
from python_trackers_route import _id
from python_versions_route import _date

SELECT = """
    SELECT v.id, v.name, v.description, v.status, v.effective_date, v.sharing,
           v.wiki_page_title, v.created_on, v.updated_on, v.project_id,
           owner.name AS project_name, ({visible}) AS owner_visible
    FROM versions v JOIN projects owner ON owner.id = v.project_id
"""


def _hours(db: sqlite3.Connection, version_id: int, caller: Caller | None) -> dict:
    # Rails scopes estimates to visible issues but sums time entries across the version.
    visible, args = project_access(db, caller=caller, version_id=version_id).visible()
    estimate = db.execute(
        f"SELECT coalesce(sum(i.estimated_hours),0.0) FROM issues i WHERE i.fixed_version_id=? AND {visible}",
        (version_id, *args),
    ).fetchone()[0]
    spent = db.execute(
        "SELECT coalesce(sum(t.hours),0.0) FROM time_entries t JOIN issues i ON i.id = t.issue_id "
        "WHERE i.fixed_version_id = ?", (version_id,),
    ).fetchone()[0]
    if not all(isinstance(v, float) and math.isfinite(v) for v in (estimate, spent)):
        raise ValueError("Invalid version hours")
    return {"estimated_hours": estimate, "spent_hours": spent}


def read_versions(db: sqlite3.Connection, pid: int, version: str | None, caller: Caller | None,
                  target_roles: list[sqlite3.Row], hours: bool) -> list[dict]:
    visible, args = project_visibility("owner", caller, permission=None)
    select = SELECT.format(visible=visible)
    roles = {pid: target_roles}
    if version is None:
        # Sharing grants a list entry on the target, even for a private owner.
        rows = db.execute(
            select + " JOIN projects target ON target.id = ? WHERE owner.status <> 9 "
            + VERSION_SHARING + " ORDER BY v.id LIMIT ?", (*args, pid, MAX_ROWS + 1),
        ).fetchall()
    else:
        rows = db.execute(select + " WHERE v.id = ? AND owner.id = ?", (*args, version, pid)).fetchall()
        if not rows:
            raise ProjectNotFound
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many shared versions")

    other_owners = {_id(r["project_id"]) for r in rows if _boolean(r["owner_visible"])} - {pid}
    if other_owners:
        roles.update(project_roles(db, sorted(other_owners), caller))
    items = {}
    field_roles = {}
    for row in rows:
        vid = _id(row["id"])
        owner_id = _id(row["project_id"])
        field_roles[vid] = roles.get(owner_id, [])
        items[vid] = {
            "id": vid,
            "project": {"id": owner_id, "name": _text(row["project_name"], required=True)},
            "name": _text(row["name"], required=True),
            "description": _text(row["description"]),
            "status": _text(row["status"], required=True),
            "due_date": _date(row["effective_date"]),
            "sharing": _text(row["sharing"], required=True),
            "wiki_page_title": _text(row["wiki_page_title"]),
        }
        if version is not None and hours:
            items[vid].update(_hours(db, vid, caller))
    add_custom_fields(db, "Version", items, field_roles, admin=caller is not None and caller.admin)
    for row in rows:
        items[row["id"]].update(created_on=timestamp(row["created_on"]), updated_on=timestamp(row["updated_on"]))
    return list(items.values())
