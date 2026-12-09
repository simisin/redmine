# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare a narrow Redmine project projection with the Rails API oracle."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from redmine_shadow.sqlite_snapshot import ShadowError, readonly_snapshot


PROJECT_FIELDS = (
    "id",
    "name",
    "identifier",
    "description",
    "homepage",
    "status",
    "is_public",
    "inherit_members",
)


def project_projection(snapshot_path: Path, project_id: int) -> dict[str, object]:
    """Read the scoped project columns from a self-contained SQLite snapshot."""
    if type(project_id) is not int or project_id <= 0:
        raise ShadowError("Project ID must be a positive integer")

    with readonly_snapshot(snapshot_path) as snapshot:
        try:
            row = snapshot.execute(
                "SELECT id, name, identifier, description, homepage, status, "
                "is_public, inherit_members FROM projects WHERE id = ?",
                (project_id,),
            ).fetchone()
        except sqlite3.Error as exc:
            raise ShadowError("Project schema is unavailable") from exc

    if row is None:
        raise ShadowError("Project ID is absent from the snapshot")

    result = {field: row[field] for field in PROJECT_FIELDS}
    result["is_public"] = bool(result["is_public"])
    result["inherit_members"] = bool(result["inherit_members"])
    return result


def compare_project_projection(project: dict[str, object], oracle_json: str) -> tuple[str, ...]:
    """Return only names of scoped fields that differ from a Rails JSON response."""
    try:
        payload = json.loads(oracle_json)
    except (ValueError, TypeError, RecursionError) as exc:
        raise ShadowError("Rails response is not valid JSON") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("project"), dict):
        raise ShadowError("Rails response does not contain a project object")

    oracle = payload["project"]
    return tuple(
        field
        for field in PROJECT_FIELDS
        if field not in project
        or field not in oracle
        or type(project[field]) is not type(oracle[field])
        or project[field] != oracle[field]
    )
