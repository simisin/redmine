# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare a narrow issue projection with an authorized Rails API response."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from redmine_shadow.sqlite_snapshot import ShadowError, readonly_snapshot


SCALAR_FIELDS = (
    "id",
    "subject",
    "description",
    "start_date",
    "due_date",
    "done_ratio",
    "is_private",
    "estimated_hours",
)
ASSOCIATION_FIELDS = {
    "project_id": "project",
    "tracker_id": "tracker",
    "status_id": "status",
    "priority_id": "priority",
    "author_id": "author",
    "assigned_to_id": "assigned_to",
}
ISSUE_FIELDS = SCALAR_FIELDS + tuple(ASSOCIATION_FIELDS)


def issue_projection(snapshot_path: Path, issue_id: int) -> dict[str, object]:
    """Read one issue row from a self-contained, read-only SQLite snapshot."""
    if type(issue_id) is not int or issue_id <= 0:
        raise ShadowError("Issue ID must be a positive integer")

    with readonly_snapshot(snapshot_path) as snapshot:
        try:
            row = snapshot.execute(
                "SELECT id, subject, description, start_date, due_date, done_ratio, "
                "is_private, estimated_hours, project_id, tracker_id, status_id, "
                "priority_id, author_id, assigned_to_id FROM issues WHERE id = ?",
                (issue_id,),
            ).fetchone()
        except sqlite3.Error as exc:
            raise ShadowError("Issue schema is unavailable") from exc

    if row is None:
        raise ShadowError("Issue ID is absent from the snapshot")

    result = {field: row[field] for field in ISSUE_FIELDS}
    result["is_private"] = bool(result["is_private"])
    return result


def compare_issue_projection(issue: dict[str, object], oracle_json: str) -> tuple[str, ...]:
    """Return only field names that differ from the authorized Rails issue JSON."""
    try:
        payload = json.loads(oracle_json)
    except (ValueError, TypeError, RecursionError) as exc:
        raise ShadowError("Rails response is not valid JSON") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("issue"), dict):
        raise ShadowError("Rails response does not contain an issue object")

    oracle = payload["issue"]
    mismatches = [
        field
        for field in SCALAR_FIELDS
        if field not in issue
        or field not in oracle
        or type(issue[field]) is not type(oracle[field])
        or issue[field] != oracle[field]
    ]
    for foreign_key, association in ASSOCIATION_FIELDS.items():
        if foreign_key not in issue:
            mismatches.append(foreign_key)
            continue
        expected = issue[foreign_key]
        actual = oracle.get(association)
        if expected is None:
            if actual is not None:
                mismatches.append(foreign_key)
        elif (
            not isinstance(actual, dict)
            or type(actual.get("id")) is not type(expected)
            or actual.get("id") != expected
        ):
            mismatches.append(foreign_key)
    return tuple(mismatches)
