# SPDX-License-Identifier: GPL-2.0-or-later
"""Visible project hierarchy and schedules for the standalone Gantt chart."""

from itertools import chain, groupby

from python_catalog import MAX_ROWS
from python_core_issues import _marks, descendant_estimates, done_ratio, weighted_progress
from python_core_projects import VERSION_SHARING, project_visibility
from python_versions_route import _date


def project_tree(db, access, ids, limit):
    """Include visible ancestors even when no issue matches in the ancestor itself."""
    if not ids:
        return
    visible, args = project_visibility("p", access.caller, permission=None)
    projects = db.execute(f"""
        SELECT DISTINCT p.id, p.name, p.lft, p.rgt
        FROM projects p JOIN projects child ON p.lft<=child.lft AND p.rgt>=child.rgt
        WHERE child.id IN ({_marks(ids)}) AND p.status IN (1,5) AND {visible}
        ORDER BY p.lft LIMIT ?
    """, (*ids, *args, limit))
    ends = []
    for project in projects:
        while ends and ends[-1] < project["lft"]:
            ends.pop()
        yield project, len(ends)
        ends.append(project["rgt"])


def project_dates(db, access, ids):
    """Use all visible issues and shared milestones, independent of the chart query."""
    targets = ids.intersection(access.trackers)
    if not targets:
        return {}
    visible, args = access.visible()
    # Keep both reads as top-level statements. The API key transaction only
    # authorizes direct table reads, including when updating the token timestamp.
    dates = {pid: (_date(first), _date(last)) for pid, first, last in db.execute(f"""
        SELECT i.project_id, min(i.start_date), max(i.due_date)
        FROM issues i WHERE i.project_id IN ({_marks(targets)}) AND {visible}
        GROUP BY i.project_id
    """, (*targets, *args))}
    shared = db.execute(f"""
        SELECT target.id, min(v.effective_date), max(v.effective_date), min(i.start_date), max(i.due_date)
        FROM projects target CROSS JOIN versions v JOIN projects owner ON owner.id=v.project_id
        LEFT JOIN issues i ON i.fixed_version_id=v.id AND {visible}
        WHERE target.id IN ({_marks(targets)}) AND owner.id IN ({_marks(access.trackers)})
        {VERSION_SHARING}
        GROUP BY target.id
    """, (*args, *targets, *access.trackers))
    for pid, earliest, latest, first, last in shared:
        start, end = dates.get(pid, (None, None))
        dates[pid] = (
            min(filter(None, (start, _date(earliest), _date(first))), default=None),
            max(filter(None, (end, _date(latest), _date(last))), default=None),
        )
    return dates


def version_schedules(db, access, ids, settings):
    """Weight all visible fixed issues, including those omitted by the current filters."""
    if not ids:
        return {}
    visible, args = access.visible()
    cursor = db.execute(f"""
        SELECT i.id, i.fixed_version_id, i.lft, i.rgt, i.start_date, i.estimated_hours,
               i.done_ratio, s.default_done_ratio, s.is_closed
        FROM issues i JOIN issue_statuses s ON s.id=i.status_id
        WHERE i.fixed_version_id IN ({_marks(ids)}) AND {visible}
        ORDER BY i.fixed_version_id, i.start_date IS NULL, i.start_date, i.id
    """, (*ids, *args))

    def weighted_issues():
        while batch := cursor.fetchmany(MAX_ROWS):
            estimates = descendant_estimates(db, batch, access)
            for row in batch:
                yield dict(row, weight=estimates.get(row["id"], row["estimated_hours"]),
                           done_ratio=done_ratio(row, settings))

    schedules = {}
    for vid, issues in groupby(weighted_issues(), key=lambda row: row["fixed_version_id"]):
        first = next(issues)
        schedules[vid] = _date(first["start_date"]), weighted_progress(chain((first,), issues))
    return schedules
