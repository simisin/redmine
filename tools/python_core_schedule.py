# SPDX-License-Identifier: GPL-2.0-or-later
"""Dependency checks and working-day scheduling for issue relations."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from python_catalog import MAX_ROWS
from python_core_custom_fields import _list_values
from python_core_issue_includes import MAX_DEPTH, _rows
from python_core_journals import IssueJournals
from python_core_projects import ISSUE_FIELD_SCOPE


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
    def __init__(self, db: sqlite3.Connection, history: IssueJournals):
        self.db = db
        self.history = history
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

    def _duration(self, issue: sqlite3.Row) -> int:
        if not issue["start_date"] or not issue["due_date"]:
            return 0
        start = date.fromisoformat(issue["start_date"])
        days = max(0, (date.fromisoformat(issue["due_date"]) - start).days)
        weeks, extra = divmod(days, 7)
        return weeks * (7 - len(self.off)) + sum(
            (start + timedelta(days=i)).isoweekday() not in self.off for i in range(extra)
        )

    def _minimum(self, iid: int, day: date) -> date:
        rows = _rows(self.db, """
            SELECT coalesce(p.due_date,p.start_date),r.delay
            FROM issues i JOIN issues a ON a.root_id=i.root_id
            JOIN issue_relations r ON r.issue_to_id=a.id AND r.relation_type='precedes'
            JOIN issues p ON p.id=r.issue_from_id
            WHERE i.id=? AND (a.id=i.id OR (? AND a.lft<i.lft AND a.rgt>i.rgt))
        """, (iid, self.derived))
        for previous, delay in rows:
            if previous and delay is not None:
                day = max(day, self._advance(date.fromisoformat(previous), 1 + delay))
        return day

    def _issue(self, iid: int, depth: int) -> sqlite3.Row:
        self.remaining -= 1
        if self.remaining < 0 or depth > MAX_DEPTH:
            raise ValueError("Excessive schedule propagation")
        issue = self.db.execute("""
            SELECT i.id,i.start_date,i.due_date,i.root_id,i.parent_id,i.lft,i.rgt,i.assigned_to_id,t.fields_bits
            FROM issues i JOIN trackers t ON t.id=i.tracker_id WHERE i.id=?
        """, (iid,)).fetchone()
        if issue is None:
            raise ValueError("Missing scheduled issue")
        return issue

    def follow(self, previous: str | None, iid: int, delay: int, depth=0, journal=True) -> None:
        if not previous:
            return
        day = self._advance(date.fromisoformat(previous), 1 + delay)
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
        minimum = self._minimum(iid, day)
        if start and start > day.isoformat():
            day = minimum
        day = self._next(day)
        if day < minimum:
            # Rails rejects an invalid date update but retains the new relation.
            return
        due = self._advance(day, self._duration(issue))
        self._save(issue, day.isoformat(), due.isoformat(), depth, journal)

    def _save(self, issue, start, due, depth, journal):
        if (start, due) == (issue["start_date"], issue["due_date"]):
            return
        iid = issue["id"]
        self.db.execute("""
            UPDATE issues SET start_date=?,due_date=?,updated_on=?,lock_version=lock_version+1 WHERE id=?
        """, (start, due, self.history.stamp, iid))
        # Saving an existing issue materializes missing rows without new-issue defaults.
        missing = _rows(self.db, f"""
            SELECT f.id {ISSUE_FIELD_SCOPE} AND i.id=? AND NOT EXISTS (
                SELECT 1 FROM custom_values v WHERE v.customized_type='Issue'
                AND v.customized_id=i.id AND v.custom_field_id=f.id
            ) ORDER BY f.position,f.id
        """, (iid,))
        self.db.executemany("""
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value)
            VALUES('Issue',?,?,NULL)
        """, [(iid, fid) for fid, in missing])
        for child, delay in _rows(self.db, """
            SELECT issue_to_id,delay FROM issue_relations
            WHERE issue_from_id=? AND relation_type='precedes' AND delay IS NOT NULL ORDER BY id
        """, (iid,)):
            self.follow(due or start, child, delay, depth + 1, journal)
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
            for key, value, bit in (("due_date", due, 5), ("start_date", start, 4)):
                if issue[key] != value and not (issue["fields_bits"] or 0) & (1 << bit):
                    self.history.add(iid, issue["assigned_to_id"], "attr", key, issue[key], value)
