# SPDX-License-Identifier: GPL-2.0-or-later
"""Rails default query choices and precedence in the caller's database snapshot."""

import re

from python_catalog import MAX_ROWS
from python_core_projects import ProjectNotFound, ProjectUnavailable
from python_core_queries import saved_query
from python_core_user_preferences import QUERY_KEYS, stored_option
from python_tracker_xml_route import _text
from python_trackers_route import _id


def query_choices(db, uid):
    choices = {}
    for key, kind in QUERY_KEYS.items():
        rows = db.execute("""
            SELECT id,name,visibility FROM queries
            WHERE type=? AND project_id IS NULL AND (visibility=2 OR user_id=?)
            ORDER BY visibility=2 DESC,name,id LIMIT ?
        """, (kind, uid, MAX_ROWS + 1)).fetchall()
        if len(rows) <= MAX_ROWS:
            choices[key] = {str(_id(i)): (_text(name, required=True), visibility == 2)
                            for i, name, visibility in rows}
    return choices


def _identifier(raw):
    return bool(re.fullmatch(r"[1-9][0-9]{0,18}", raw or "") and int(raw) < 2**63)


def default_issue_query(db, access, pid):
    caller = access.caller
    personal = stored_option(db, caller.uid, "default_issue_query")
    if _identifier(personal):
        # A saved preference is not a grant. The query may have been moved,
        # deleted or restricted since the last account update.
        try:
            saved_query(db, "IssueQuery", personal, None, caller, access.roles)
        except (ProjectNotFound, ProjectUnavailable):
            pass
        else:
            return personal
    if pid is not None:
        row = db.execute("""
            SELECT q.id FROM projects p JOIN queries q ON q.id=p.default_issue_query_id
            WHERE p.id=? AND q.type='IssueQuery' AND q.visibility=2
            AND (q.project_id IS NULL OR q.project_id=p.id)
        """, (pid,)).fetchone()
        if row:
            return str(_id(row[0]))
    rows = db.execute("SELECT value FROM settings WHERE name='default_issue_query' LIMIT 2").fetchall()
    if len(rows) > 1:
        raise ValueError("Ambiguous default issue query")
    site = rows[0][0] if rows else None
    if _identifier(site) and db.execute("""
        SELECT 1 FROM queries WHERE type='IssueQuery' AND id=? AND visibility=2 AND project_id IS NULL
    """, (site,)).fetchone():
        return site
    return None
