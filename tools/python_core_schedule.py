# SPDX-License-Identifier: GPL-2.0-or-later
"""Dependency checks and working-day scheduling for issue relations."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from python_catalog import MAX_ROWS
from python_core_custom_fields import _list_values
from python_core_issue_includes import MAX_DEPTH, _rows
from python_core_issue_policy import CORE_FIELDS
from python_core_write_fields import materialize_issue_fields


def circular(db: sqlite3.Connection, source: int, target: int, kind: str) -> bool:
    """Walk outgoing edges, including leaves and inherited precedence constraints."""
    pending = [target]
    seen = {target}
    while pending:
        current = pending.pop()
        edges = _rows(db, "SELECT issue_to_id FROM issue_relations WHERE issue_from_id=? AND relation_type=?",
                      (current, kind))
        if kind == "precedes":
            edges += _rows(db, """
                SELECT leaf.id FROM issues i JOIN issues leaf ON leaf.root_id=i.root_id
                WHERE i.id=? AND leaf.lft>i.lft AND leaf.rgt<i.rgt AND leaf.rgt=leaf.lft+1
                UNION ALL
                SELECT r.issue_to_id FROM issues i JOIN issues a ON a.root_id=i.root_id
                JOIN issue_relations r ON r.issue_from_id=a.id AND r.relation_type='precedes'
                WHERE i.id=? AND a.lft<i.lft AND a.rgt>i.rgt
            """, (current, current))
        for (child,) in edges:
            if child in seen:
                continue
            if child == source:
                return True
            seen.add(child)
            if len(seen) > MAX_ROWS:
                raise ValueError("Too many dependencies")
            pending.append(child)
    return False


class Schedule:
    def __init__(self, db: sqlite3.Connection, stamp: str, record_dates, *, updated=None):
        self.db = db
        self.stamp = stamp
        self.record_dates = record_dates
        self.updated = updated
        settings = dict(db.execute("""
            SELECT name,value FROM settings WHERE name IN ('non_working_week_days','parent_issue_dates')
        """))
        self.derived = settings.get("parent_issue_dates", "derived") == "derived"
        days = settings.get("non_working_week_days")
        self.off = {int(d) for d in _list_values(days)} if days is not None else {6, 7}
        if len(self.off) == 7:
            self.off.clear()
        if not self.off.issubset(range(1, 8)):
            raise ValueError("Invalid weekday")
        self.remaining = MAX_ROWS

    def _next(self, day: date) -> date:
        while day.isoweekday() in self.off:
            day += timedelta(days=1)
        return day

    def _advance(self, day: date, count: int) -> date:
        if count <= 0:
            return day
        weeks, extra = divmod(count, 7 - len(self.off))
        day += timedelta(weeks=weeks)
        for _ in range(extra):
            day = self._next(day + timedelta(days=1))
        return self._next(day)

    def _earliest(self, previous: str, delay: int) -> date:
        if not isinstance(previous, str) or type(delay) is not int:
            raise ValueError("Invalid precedence dates or delay")
        return self._advance(date.fromisoformat(previous), 1 + delay)

    def _duration(self, issue: sqlite3.Row) -> int:
        if not issue["start_date"] or not issue["due_date"]:
            return 0
        start = date.fromisoformat(issue["start_date"])
        days = max(0, (date.fromisoformat(issue["due_date"]) - start).days)
        weeks, extra = divmod(days, 7)
        return weeks * (7 - len(self.off)) + sum(
            (start + timedelta(days=i)).isoweekday() not in self.off for i in range(extra)
        )

    def minimum(self, iid: int | None, parent: int | None) -> date | None:
        # A new or reparented issue must use its requested parent before the tree is persisted.
        rows = _rows(self.db, """
            SELECT coalesce(p.due_date,p.start_date),r.delay
            FROM issue_relations r JOIN issues p ON p.id=r.issue_from_id
            WHERE r.relation_type='precedes' AND r.delay IS NOT NULL AND
                (r.issue_to_id=? OR r.issue_to_id IN (
                    SELECT a.id FROM issues i JOIN issues a ON a.root_id=i.root_id
                    WHERE i.id=? AND a.lft<=i.lft AND a.rgt>=i.rgt
                ))
        """, (iid, parent if self.derived else None))
        return max((self._earliest(previous, delay)
                    for previous, delay in rows if previous), default=None)

    def successors(self, iid, start, due, *, depth=0, journal=True):
        if not (due or start):
            return
        for child, delay in _rows(self.db, """
            SELECT issue_to_id,delay FROM issue_relations
            WHERE issue_from_id=? AND relation_type='precedes' AND delay IS NOT NULL ORDER BY id
        """, (iid,)):
            self.follow(due or start, child, delay, depth + 1, journal)

    def _issue(self, iid: int, depth: int) -> sqlite3.Row:
        self.remaining -= 1
        if self.remaining < 0 or depth > MAX_DEPTH:
            raise ValueError("Excessive schedule propagation")
        issue = self.db.execute("""
            SELECT i.id,i.project_id,i.start_date,i.due_date,i.root_id,i.parent_id,i.lft,i.rgt,i.assigned_to_id,t.fields_bits
            FROM issues i JOIN trackers t ON t.id=i.tracker_id WHERE i.id=?
        """, (iid,)).fetchone()
        if issue is None:
            raise ValueError("Missing scheduled issue")
        return issue

    def follow(self, previous: str | None, iid: int, delay: int, depth=0, journal=True) -> None:
        if not previous:
            return
        day = self._earliest(previous, delay)
        self._move(iid, day, depth, journal)

    def _move(self, iid: int, day: date, depth: int, journal: bool) -> None:
        issue = self._issue(iid, depth)
        if self.derived and issue["rgt"] > issue["lft"] + 1:
            leaves = _rows(self.db, """
                SELECT id,start_date FROM issues WHERE root_id=? AND lft>? AND rgt<? AND rgt=lft+1 ORDER BY lft
            """, (issue["root_id"], issue["lft"], issue["rgt"]))
            for child, start in leaves:
                if not start or start == issue["start_date"] or start < day.isoformat():
                    self._move(child, day, depth + 1, False)
            return
        start = issue["start_date"]
        if start == day.isoformat():
            return
        minimum = max(day, self.minimum(iid, issue["parent_id"]) or day)
        if start and start > day.isoformat():
            day = minimum
        day = self._next(day)
        bits = issue["fields_bits"] or 0
        start_disabled = bits & (1 << CORE_FIELDS.index("start_date"))
        due_disabled = bits & (1 << CORE_FIELDS.index("due_date"))
        if not start_disabled and day < minimum:
            # Rails rejects an invalid date update but retains the new relation.
            return
        start = None if start_disabled else day.isoformat()
        due = None if due_disabled else self._advance(day, self._duration(issue)).isoformat()
        self._save(issue, start, due, depth, journal)

    def _save(self, issue, start, due, depth, journal):
        if (start, due) == (issue["start_date"], issue["due_date"]):
            return
        iid = issue["id"]
        self.db.execute("""
            UPDATE issues SET start_date=?,due_date=?,updated_on=?,lock_version=lock_version+1 WHERE id=?
        """, (start, due, self.stamp, iid))
        materialize_issue_fields(self.db, iid)
        if self.updated is not None:
            self.updated[iid] = issue["project_id"]
        self.successors(iid, start, due, depth=depth, journal=journal)
        if self.derived and issue["parent_id"]:
            parent = self._issue(issue["parent_id"], depth + 1)
            low, high = self.db.execute(
                "SELECT min(start_date),max(due_date) FROM issues WHERE parent_id=?", (parent["id"],)
            ).fetchone()
            if low and high and low > high:
                low, high = high, low
            self._save(parent, low, high, depth + 1, False)
        if journal:
            # Tracker::CORE_FIELDS controls date visibility in issue history.
            details = [("attr", key, issue[key], value)
                       for key, value in (("due_date", due), ("start_date", start))
                       if issue[key] != value and not (issue["fields_bits"] or 0) & (1 << CORE_FIELDS.index(key))]
            if details:
                self.record_dates(iid, issue["assigned_to_id"], details)
