# SPDX-License-Identifier: GPL-2.0-or-later
"""Plan duplicate closures in Rails before-save order under the issue write lock."""

from python_catalog import MAX_ROWS
from python_core_issue_includes import MAX_DEPTH, _rows
from python_core_issue_policy import CORE_FIELDS, board_slots
from python_core_write_fields import materialize_issue_fields
from python_core_writes import FieldError


def duplicate_closures(db, issue, pid, status, settings, errors):
    if issue["was_closed"] or not status["is_closed"] or settings.get("close_duplicate_issues", "1") != "1":
        return []

    # A nested save runs its own callbacks before consuming its board slot.
    # Simulate those saves before writing so a rejected primary edit can return 422.
    slots = {}
    active = set()
    closed = {}
    events = []
    visits = 0

    def visit(iid, project):
        nonlocal visits
        if iid in closed:
            return
        if iid in active or len(active) > MAX_DEPTH:
            raise ValueError("Invalid duplicate chain")
        if project not in slots:
            slots[project] = board_slots(db, project, status["id"])
        if slots[project] < 1:
            return
        active.add(iid)
        mark = len(events)
        # After-commit callbacks register on entry. Journals are saved on return.
        events.append((iid, project))
        for child, source in _rows(db, """
            SELECT i.id,i.project_id FROM issue_relations r JOIN issues i ON i.id=r.issue_from_id
            JOIN issue_statuses s ON s.id=i.status_id
            WHERE r.issue_to_id=? AND r.relation_type='duplicates' AND s.is_closed=FALSE ORDER BY r.id
        """, (iid,)):
            visits += 1
            if visits > MAX_ROWS:
                raise ValueError("Too many duplicate relations")
            visit(child, source)
        active.remove(iid)
        if slots[project] < 1:
            # A failed nested save rolls back its own subtree. A sibling may retry it.
            while len(events) > mark:
                child, source = events.pop()
                if source is None:
                    slots[closed.pop(child)] += 1
            return
        slots[project] -= 1
        closed[iid] = project
        events.append((iid, None))

    visit(issue["id"], pid)
    if issue["id"] not in closed:
        errors.append(FieldError("status", "error_kanban_wip_limit_reached"))
        return []
    return events[1:-1]


def close_duplicates(db, tree, closures, status, notes, private):
    """Apply model callbacks without a separate API edit or workflow transition per duplicate."""
    by_status = tree.settings.get("issue_done_ratio") == "issue_status"
    for iid, project in closures:
        if project is not None:
            tree.updated[iid] = project
            continue
        # An earlier save may have recalculated this issue as an ancestor.
        issue = db.execute("""
            SELECT i.parent_id,i.assigned_to_id,i.status_id,i.done_ratio,i.lock_version,
                   s.default_done_ratio,t.fields_bits
            FROM issues i JOIN issue_statuses s ON s.id=i.status_id JOIN trackers t ON t.id=i.tracker_id
            WHERE i.id=? AND s.is_closed=FALSE
        """, (iid,)).fetchone()
        if not issue:
            raise ValueError("Missing open duplicate")
        old_ratio = ratio = issue["done_ratio"]
        if by_status:
            if issue["default_done_ratio"] is not None:
                old_ratio = issue["default_done_ratio"]
            if status["default_done_ratio"] is not None:
                ratio = status["default_done_ratio"]
        saved = db.execute("""
            UPDATE issues SET status_id=?,done_ratio=?,updated_on=?,closed_on=?,lock_version=lock_version+1
            WHERE id=? AND lock_version=?
        """, (status["id"], ratio, tree.stamp, tree.stamp, iid, issue["lock_version"]))
        if saved.rowcount != 1:
            raise ValueError("Duplicate changed during closure")
        materialize_issue_fields(db, iid)
        tree.roll_up(issue["parent_id"])
        details = [("attr", "status_id", str(issue["status_id"]), str(status["id"]))]
        if ratio != old_ratio and not (issue["fields_bits"] or 0) & (1 << CORE_FIELDS.index("done_ratio")):
            details.append(("attr", "done_ratio", str(old_ratio), str(ratio)))
        tree.related_journals[iid] = tree.journal_update(iid, issue["assigned_to_id"], details, notes, private)
