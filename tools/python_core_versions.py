# SPDX-License-Identifier: GPL-2.0-or-later
"""Project version lists and individual versions for the standalone SQLite core."""

from __future__ import annotations

import math
import sqlite3

from python_catalog import MAX_ROWS, LoginRequired, _boolean
from python_core_projects import (
    VERSION_SHARING, ProjectNotFound, ProjectUnavailable, add_custom_fields, anonymous_roles,
    permissions_for, project_row, require_public, timestamp,
)
from python_tracker_xml_route import _text
from python_trackers_route import _id
from python_versions_route import _date

SELECT = """
    SELECT v.id, v.name, v.description, v.status, v.effective_date, v.sharing,
           v.wiki_page_title, v.created_on, v.updated_on, v.project_id,
           owner.name AS project_name, owner.is_public
    FROM versions v JOIN projects owner ON owner.id = v.project_id
"""


def _hours(db: sqlite3.Connection, version_id: int) -> dict:
    # Rails scopes estimates to visible issues but sums time entries across the version.
    projects = db.execute(
        """
        SELECT DISTINCT p.id FROM issues i JOIN projects p ON p.id = i.project_id
        WHERE i.fixed_version_id = ? AND i.is_private = 0 AND p.is_public = 1
          AND p.status IN (1, 5) AND EXISTS (
            SELECT 1 FROM enabled_modules m WHERE m.project_id = p.id AND m.name = 'issue_tracking')
        LIMIT ?
        """, (version_id, MAX_ROWS + 1),
    ).fetchall()
    if len(projects) > MAX_ROWS:
        raise ValueError("Too many projects for version estimates")
    estimate = 0.0
    if projects:
        roles = anonymous_roles(db, [_id(row["id"]) for row in projects])
        visible = [
            pid for pid, grants in roles.items()
            if "view_issues" in permissions_for(grants, check_trackers=True)
        ]
        if visible:
            marks = ",".join("?" for _ in visible)
            estimate = db.execute(
                "SELECT total(estimated_hours) FROM issues WHERE fixed_version_id = ? "
                f"AND is_private = 0 AND project_id IN ({marks})", (version_id, *visible),
            ).fetchone()[0]
    spent = db.execute(
        "SELECT total(t.hours) FROM time_entries t JOIN issues i ON i.id = t.issue_id "
        "WHERE i.fixed_version_id = ?", (version_id,),
    ).fetchone()[0]
    if not all(isinstance(v, float) and math.isfinite(v) for v in (estimate, spent)):
        raise ValueError("Invalid version hours")
    return {"estimated_hours": estimate, "spent_hours": spent}


def read_versions(db: sqlite3.Connection, key: str | None, version: str | None) -> list[dict]:
    if version is not None:
        if int(version) > 2**63 - 1:
            raise ProjectNotFound
        owner = db.execute("SELECT project_id FROM versions WHERE id = ?", (version,)).fetchone()
        if owner is None:
            raise ProjectNotFound
        key = str(_id(owner["project_id"]))
    if key is None:
        raise ProjectNotFound
    target = project_row(db, key)
    pid = _id(target["id"])
    modules = {row[0] for row in db.execute(
        "SELECT DISTINCT name FROM enabled_modules WHERE project_id = ? "
        "AND name IN ('issue_tracking', 'time_tracking')", (pid,),
    )}
    if "issue_tracking" not in modules:
        raise ProjectUnavailable
    require_public(target)
    roles = anonymous_roles(db, [pid])
    permissions = permissions_for(roles[pid])
    if "view_issues" not in permissions:
        raise LoginRequired

    if version is None:
        # Sharing grants a list entry on the target, even for a private owner.
        rows = db.execute(
            SELECT + " JOIN projects target ON target.id = ? WHERE owner.status <> 9 "
            + VERSION_SHARING + " ORDER BY v.id LIMIT ?", (pid, MAX_ROWS + 1),
        ).fetchall()
    else:
        rows = db.execute(SELECT + " WHERE v.id = ? AND owner.id = ?", (version, pid)).fetchall()
        if not rows:
            raise ProjectNotFound
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many shared versions")

    other_public = {_id(r["project_id"]) for r in rows if _boolean(r["is_public"])} - {pid}
    if other_public:
        roles.update(anonymous_roles(db, sorted(other_public)))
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
        if version is not None and "time_tracking" in modules and "view_time_entries" in permissions:
            items[vid].update(_hours(db, vid))
    add_custom_fields(db, "Version", items, field_roles)
    for row in rows:
        items[row["id"]].update(created_on=timestamp(row["created_on"]), updated_on=timestamp(row["updated_on"]))
    return list(items.values())
