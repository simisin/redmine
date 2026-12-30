# SPDX-License-Identifier: GPL-2.0-or-later
"""Changeset model callbacks for operator-trusted local repositories only."""

from datetime import UTC, datetime
import re

from python_core_auth import Caller, _utc
from python_core_duplicates import close_duplicates, duplicate_closures
from python_core_git_changesets import commit_settings
from python_core_git_worker_common import require, stamp
from python_core_issue_policy import CORE_FIELDS, board_slots
from python_core_issue_tree import IssueTree
from python_core_issues import access_for_projects
from python_core_locale import anonymous_locale, label
from python_core_site_repositories import RULES, decode
from python_core_time_policy import activities, assignable, default_activity, duration, local_day, validate_time
from python_core_time_writes import insert_time_entry, time_settings
from python_core_webhooks import enqueue_issue, enqueue_time_entry
from python_core_write_fields import materialize_issue_fields, prepare_fields


def _rules(raw):
    for words, tracker, status, ratio in decode(RULES, raw or ""):
        keywords = {word.strip().lower() for word in words.split(",") if word.strip()}
        if not keywords:
            continue
        for field in (tracker, status):
            require(not field or re.fullmatch("[0-9]{1,18}", field))
        require(not ratio or re.fullmatch("[0-9]{1,3}", ratio) and int(ratio) <= 100)
        yield keywords, int(tracker) if tracker else None, int(status or 0), int(ratio) if ratio else None


def _user(db, uid):
    if uid:
        user = db.execute("SELECT id,login,admin,status FROM users WHERE id=? AND type='User'", (uid,)).fetchone()
        require(user)
        return user
    rows = db.execute("SELECT id,login,admin,status FROM users WHERE type='AnonymousUser' LIMIT 2").fetchall()
    require(len(rows) == 1 and not rows[0]["admin"])
    return rows[0]


def _message(locale, key, tag):
    try:
        text = label(locale, key)
    except ValueError:
        text = label("en", key)
    return text.replace("%{value}", tag)


def _tag(repo, revision, pid):
    prefix = repo["identifier"] + "|" if repo["identifier"] else ""
    tag = "commit:" + prefix + revision.sha if repo["type"] == "Repository::Git" else prefix + "r" + revision.sha
    return tag if pid == repo["project_id"] else repo["project_identifier"] + ":" + tag


def _lock_repository(db, repo):
    # The repository file lock is held before the write snapshot. Lock the
    # row as well, matching the direct Rails Changeset callback.
    suffix = " FOR UPDATE" if hasattr(db, "engine") else ""
    row = db.execute("""
        SELECT project_id,url,type,git_host_reference_only FROM repositories WHERE id=?
    """ + suffix, (repo["id"],)).fetchone()
    require(row and tuple(row) == (repo["project_id"], repo["url"], repo["type"], 0))
    require(not repo["connected"] and not repo["reserved"])


class CommitEffects:
    def __init__(self, db, repo):
        _lock_repository(db, repo)
        self.db, self.repo = db, repo
        self.created = _utc(repo["created_on"]) if repo["created_on"] else None
        self.settings = time_settings(db)
        self.settings.update(commit_settings(db, (
            RULES, "commit_logtime_enabled", "commit_logtime_activity_id", "default_language",
            "issue_done_ratio", "close_duplicate_issues", "parent_issue_dates", "parent_issue_priority",
            "parent_issue_done_ratio",
        )))
        self.rules = list(_rules(self.settings.get(RULES)))
        self.locale = anonymous_locale(self.settings, b"")

    def __call__(self, revision, uid, iid, keyword, hours):
        if self.created and revision.committed < self.created:
            return
        log = uid and hours and self.settings.get("commit_logtime_enabled") == "1"
        matching = [rule for rule in self.rules if keyword in rule[0]]
        if not matching and not log:
            return
        # A prior annotation in the same message can already have closed a duplicate.
        issue = self.db.execute("""
            SELECT i.*,s.is_closed AS was_closed,s.default_done_ratio AS previous_ratio,t.fields_bits
            FROM issues i JOIN issue_statuses s ON i.status_id=s.id JOIN trackers t ON i.tracker_id=t.id
            WHERE i.id=?
        """, (iid,)).fetchone()
        require(issue)
        pid = issue["project_id"]
        tag = _tag(self.repo, revision, pid)
        now = datetime.now(UTC)
        user = _user(self.db, uid)
        if not issue["was_closed"]:
            for _, tracker, status, ratio in matching:
                if tracker is None or tracker == issue["tracker_id"]:
                    self._update(issue, Caller(user, None), status or issue["status_id"], ratio, tag, now)
                    break
        if log and user["status"] == 1:
            self._log(issue, uid, revision.committed.date(), hours, tag, now)

    def _update(self, issue, actor, sid, ratio, tag, now):
        db = self.db
        iid, pid = issue["id"], issue["project_id"]
        changing = sid != issue["status_id"]
        # Rails checks dirty attributes before its status-based progress callback.
        if not changing and ratio in (None, issue["done_ratio"]):
            return
        status = db.execute("SELECT id,is_closed,default_done_ratio FROM issue_statuses WHERE id=?", (sid,)).fetchone()
        if not status or changing and board_slots(db, pid, sid) < 1:
            return
        previous = issue["done_ratio"]
        if ratio is None:
            ratio = previous
        if self.settings.get("issue_done_ratio") == "issue_status":
            if issue["previous_ratio"] is not None:
                previous = issue["previous_ratio"]
            if status["default_done_ratio"] is not None:
                ratio = status["default_done_ratio"]
        if not issue["priority_id"] or not (issue["subject"] or "").strip() or len(issue["subject"]) > 255:
            return
        if issue["fixed_version_id"] and not db.execute(
                "SELECT 1 FROM versions WHERE id=?", (issue["fixed_version_id"],)).fetchone():
            return
        if issue["category_id"] and not db.execute(
                "SELECT 1 FROM issue_categories WHERE id=? AND project_id=?", (issue["category_id"], pid)).fetchone():
            return
        errors = []
        closures = duplicate_closures(db, issue, pid, status, self.settings, errors)
        if errors:
            return
        # Commit rules are a trusted model callback, independent of browser transitions.
        access = access_for_projects(db, [pid], actor, issue_projects={pid}, time_projects=set())
        tree = IssueTree(db, access, self.settings, now, issue)
        notes = _message(self.locale, "text_status_changed_by_changeset", tag)
        close_duplicates(db, tree, closures, status, notes, False)
        closed = tree.stamp if status["is_closed"] else issue["closed_on"]
        saved = db.execute("""
            UPDATE issues SET status_id=?,done_ratio=?,updated_on=?,closed_on=?,lock_version=lock_version+1
            WHERE id=? AND lock_version=?
        """, (sid, ratio, tree.stamp, closed, iid, issue["lock_version"]))
        require(saved.rowcount == 1)
        materialize_issue_fields(db, iid)
        tree.apply(iid)
        details = []
        if changing:
            details.append(("attr", "status_id", str(issue["status_id"]), str(sid)))
        if previous != ratio and not (issue["fields_bits"] or 0) & (1 << CORE_FIELDS.index("done_ratio")):
            details.append(("attr", "done_ratio", str(previous), str(ratio)))
        jid = tree.journal_update(iid, issue["assigned_to_id"], details, notes, False)
        if self.settings.get("webhooks_enabled") == "1":
            enqueue_issue(db, {"id": pid}, iid, journal=jid, event="issue.updated")
        tree.notify_rollups()

    def _log(self, issue, uid, day, hours, tag, now):
        db = self.db
        pid, iid = issue["project_id"], issue["id"]
        # In the private service User.current is anonymous. The committer
        # must independently be an active project member allowed to log time.
        if not assignable(db, pid, uid):
            return
        author = _user(db, None)["id"]
        configured = int(self.settings.get("commit_logtime_activity_id") or 0)
        activity = next((aid for aid, parent in activities(db, pid).items() if configured in (aid, parent)), None)
        activity = activity or default_activity(db, pid, author)
        errors = []
        amount = duration(hours, errors)
        if not activity or not amount or errors:
            return
        values = dict(project_id=pid, issue_id=iid, user_id=uid, author_id=author, activity_id=activity,
                      hours=amount, spent_on=day.isoformat(), tyear=day.year, tmonth=day.month, tweek=day.isocalendar().week,
                      comments=_message(self.locale, "text_time_logged_by_changeset", tag))
        current = db.execute("""
            SELECT s.is_closed FROM issues i JOIN issue_statuses s ON i.status_id=s.id WHERE i.id=?
        """, (iid,)).fetchone()
        validate_time(db, values, {}, current, self.settings, now, errors)
        fields = prepare_fields(db, "TimeEntry", pid, None, {}, [], False, local_day(db, author, now), errors)
        if errors:
            return
        tid = insert_time_entry(db, values, fields, stamp(now))
        if self.settings.get("webhooks_enabled") == "1":
            enqueue_time_entry(db, {"id": pid}, tid)
