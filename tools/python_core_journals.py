# SPDX-License-Identifier: GPL-2.0-or-later
"""Persist issue history and automatic subscriptions inside the parent mutation."""

from __future__ import annotations

import re
import sqlite3

from python_core_auth import Caller
from python_core_custom_fields import _list_values
from python_core_issue_mail import enqueue_update
from python_core_watchers import insert_watcher, watcher_visible


def _auto_watch(db, issue, user, action):
    if not user or not watcher_visible(db, issue, user, "add_issue_watchers"):
        return
    uid = user.user["id"]
    pref = db.execute("SELECT others FROM user_preferences WHERE user_id=?", (uid,)).fetchone()
    if pref:
        match = re.search(r"^:?auto_watch_on:\n((?:- [a-z_]+\n?)+)", pref[0] or "", re.M)
        options = _list_values("---\n" + match[1]) if match else []
    else:
        default = db.execute("SELECT value FROM settings WHERE name='default_users_auto_watch_on'").fetchone()
        options = _list_values(default[0]) if default else ["issue_created", "issue_contributed_to"]
    if action in options:
        insert_watcher(db, issue, uid)


def auto_watchers(db, actor, iid, assigned, action):
    for uid, event in ((actor, action), (assigned, "issue_assigned_to_me")):
        if not uid or db.execute("""
            SELECT 1 FROM watchers WHERE watchable_type='Issue' AND watchable_id=?
            AND user_id IN (SELECT group_id FROM groups_users WHERE user_id=?)
        """, (iid, uid)).fetchone():
            continue
        user = db.execute("SELECT id,admin FROM users WHERE type='User' AND status=1 AND id=?", (uid,)).fetchone()
        if user:
            _auto_watch(db, iid, Caller(user, None), event)


def record_journal(db, issue, uid, stamp, notes, private, details):
    jid = db.execute("""
        INSERT INTO journals(journalized_type,journalized_id,user_id,notes,created_on,updated_on,private_notes)
        VALUES('Issue',?,?,?,?,?,?)
    """, (issue, uid, notes, stamp, stamp, private)).lastrowid
    db.executemany("""
        INSERT INTO journal_details(journal_id,property,prop_key,old_value,value) VALUES(?,?,?,?,?)
    """, [(jid, *row) for row in details])
    return jid


def journal_update(db, caller, stamp, iid, assigned, details, notes="", private=False):
    uid = caller.user["id"]
    journals = []
    if private and details:
        journals.append(record_journal(db, iid, uid, stamp, None, False, details))
        details = []
    if details or notes and notes.strip():
        journals.append(record_journal(db, iid, uid, stamp, notes, private, details))
    if not journals:
        return None
    auto_watchers(db, uid, iid, assigned, "issue_contributed_to")
    for jid in journals:
        enqueue_update(db, iid, caller, jid)
    return journals[-1]


class IssueJournals:
    """Reuse an endpoint's journal for all details in the same request."""

    def __init__(self, db: sqlite3.Connection, caller: Caller, stamp: str, *, fixed_version=False):
        events = db.execute("SELECT value FROM settings WHERE name='notified_events'").fetchone()
        blocked = {"issue_updated"}
        if fixed_version:
            blocked.add("issue_fixed_version_updated")
        if not events or blocked.intersection(_list_values(events[0])):
            raise ValueError("Issue mail delivery requires Rails")
        self.db = db
        self.caller = caller
        self.stamp = stamp
        self.ids = {}

    def record_dates(self, issue, assigned, details):
        for detail in details:
            self.add(issue, assigned, *detail)

    def add(self, issue: int, assigned: int | None, prop: str, key: str, old: str | None, new: str | None):
        if issue not in self.ids:
            self.ids[issue] = self.db.execute("""
                INSERT INTO journals(journalized_type,journalized_id,user_id,notes,created_on,updated_on,private_notes)
                VALUES('Issue',?,?,'',?,?,0)
            """, (issue, self.caller.user["id"], self.stamp, self.stamp)).lastrowid
            _auto_watch(self.db, issue, self.caller, "issue_contributed_to")
            user = self.db.execute(
                "SELECT id,admin FROM users WHERE id=? AND type='User' AND status=1", (assigned,)
            ).fetchone()
            if user:
                _auto_watch(self.db, issue, Caller(user, None), "issue_assigned_to_me")
        self.db.execute("""
            INSERT INTO journal_details(journal_id,property,prop_key,old_value,value)
            VALUES(?,?,?,?,?)
        """, (self.ids[issue], prop, key, old, new))
