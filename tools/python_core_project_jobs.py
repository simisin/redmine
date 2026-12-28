# SPDX-License-Identifier: GPL-2.0-or-later
"""Explicit, local deletion queue for project trees and their notifications."""

import argparse
import ipaddress
import json
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

from python_catalog import ApiDisabled, MAX_ROWS, WriteOperation, project_worker_snapshot
from python_core_auth import Caller
from python_core_project_content import ProjectContent, RemovalRejected
from python_core_project_mail import deliver_next, enqueue
from python_core_project_tree import ProjectTree, permitted
from python_core_projects import ProjectUnavailable
from python_core_server import MAX_VALUE, Writer
from python_core_storage import FileChanges
from python_project_route import _sqlite_file


FAILED = "mail_destroy_project_failed"


class DeletionFailed(Exception):
    """The worker rolled back the removal and recorded a failure for each root."""


def initialize(path):
    _sqlite_file(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS python_project_deletions(
                id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                as_admin INTEGER NOT NULL, tree_json TEXT NOT NULL, created_on TEXT NOT NULL,
                completed_on TEXT, outcome TEXT)
        """)

        columns = {row[1] for row in db.execute("PRAGMA table_info(python_project_deletions)")}
        for column in ("content_digest", "remote_ip", "batch_id"):
            if column not in columns:
                db.execute(f"ALTER TABLE python_project_deletions ADD COLUMN {column} TEXT")
        db.execute("""
            CREATE TABLE IF NOT EXISTS python_project_notifications(
                id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, address_id INTEGER NOT NULL,
                address TEXT NOT NULL, message_id TEXT NOT NULL UNIQUE,
                state TEXT NOT NULL DEFAULT 'pending', sent_on TEXT, UNIQUE(job_id,address_id))
        """)
        db.commit()


class Deletion:
    """One inventory for all selected roots, including their shared references."""

    def __init__(self, db, tree, roots, caller, storage, *, queued=False, legacy=False):
        if not roots or not set(roots) <= tree.rows.keys():
            raise ValueError("Missing scheduled project")
        if not caller.admin and (len(roots) != 1 or not permitted(db, caller, roots[0], "delete_project")):
            raise ProjectUnavailable
        self.trees = {}
        self.ids = []
        for pid in sorted(roots, key=lambda p: tree.rows[p]["lft"]):
            if pid in self.ids:
                continue
            rows = tree.subtree(pid)
            if not caller.admin and (len(rows) != 1 or not queued and rows[0]["status"] not in (1, 5)):
                raise ProjectUnavailable
            if len(self.ids) + len(rows) > MAX_ROWS or any((row["status"] == 10) != queued for row in rows):
                raise ValueError("Unsupported deletion state")
            self.ids.extend(r["id"] for r in rows)
            self.trees[pid] = json.dumps([
                [r["id"], r["parent_id"], r["identifier"], r["created_on"], r["name"]] for r in rows
            ], ensure_ascii=False)
        self.marks = ",".join("?" for _ in self.ids)
        self.content = ProjectContent(db, self.ids, legacy=legacy, storage=storage)

    def enqueue_jobs(self, db, caller, stamp, remote_ip):
        batch = secrets.token_hex(16) if len(self.trees) > 1 else None
        # Keep single-project jobs compatible with installations awaiting the batch upgrade.
        column, value = (",batch_id", ",?") if batch else ("", "")
        for pid, fingerprint in self.trees.items():
            # The worker must be able to read back the entire approved tree.
            if isinstance(db, Writer) and len(fingerprint.encode()) > min(MAX_VALUE, 65535):
                raise ValueError("Project tree exceeds the server queue limit")
            values = (pid, caller.uid, caller.admin, fingerprint, stamp, self.content.digest, remote_ip)
            inserted = db.execute(f"""
                INSERT INTO python_project_deletions(
                    project_id,user_id,as_admin,tree_json,created_on,content_digest,remote_ip{column})
                VALUES(?,?,?,?,?,?,?{value})
            """, values + ((batch,) if batch else ()))
            if inserted.rowcount != 1:
                raise ValueError("Incomplete job insertion")

    def schedule(self, db, caller, stamp, peer):
        remote_ip = str(ipaddress.ip_address(peer[0])) if peer and peer[0] else None
        self.enqueue_jobs(db, caller, stamp, remote_ip)
        changed = db.execute(f"UPDATE projects SET status=10 WHERE id IN ({self.marks})", self.ids)
        if changed.rowcount != len(self.ids):
            raise ValueError("Incomplete deletion scheduling")


def schedule(db, tree, pid, caller, stamp, peer=None, storage=None):
    Deletion(db, tree, [pid], caller, storage).schedule(db, caller, stamp, peer)


def _batch(db, first):
    if "batch_id" not in first.keys() or first["batch_id"] is None:
        return [first]
    jobs = db.execute("SELECT * FROM python_project_deletions WHERE batch_id=? ORDER BY id LIMIT ?",
                      (first["batch_id"], MAX_ROWS + 1)).fetchall()
    if (not 2 <= len(jobs) <= MAX_ROWS or first["content_digest"] is None or
            any(not job["as_admin"] or job["user_id"] != first["user_id"]
                or job["remote_ip"] != first["remote_ip"] or job["created_on"] != first["created_on"]
                or job["content_digest"] != first["content_digest"] for job in jobs)):
        raise ValueError("Invalid scheduled batch")
    return jobs


def _validated(db, jobs, storage):
    first = jobs[0]
    user = db.execute("SELECT id,admin FROM users WHERE type='User' AND status=1 AND id=?",
                      (first["user_id"],)).fetchone()
    if not user or first["as_admin"] and not user["admin"]:
        raise ProjectUnavailable
    caller = Caller(user, None if first["as_admin"] else frozenset({"delete_project"}))
    tree = ProjectTree(db)
    expected = first["content_digest"]
    plan = Deletion(db, tree, [j["project_id"] for j in jobs], caller, storage,
                    queued=True, legacy=expected is None)
    if len(plan.trees) != len(jobs) or any(plan.trees[j["project_id"]] != j["tree_json"] for j in jobs):
        raise ValueError("Scheduled project tree changed")
    if expected is not None and expected != plan.content.digest:
        raise ValueError("Scheduled project content changed")
    return plan, tree, caller


def retry_failed(path, job_id, files=None, *, local=False):
    """Requeue a verified failed selection without changing the previous notices."""
    with (FileChanges(path, files) as storage,
          project_worker_snapshot(path, WriteOperation.SCHEDULE_PROJECT, local=local) as db):
        selected = db.execute("SELECT * FROM python_project_deletions WHERE id=?", (job_id,)).fetchone()
        if not selected or selected["content_digest"] is None:
            raise ValueError("Missing job or legacy inventory")
        jobs = _batch(db, selected)
        if any(job["completed_on"] is None or job["outcome"] != FAILED for job in jobs):
            raise ValueError("Only failed deletions can be retried")
        previous = {job["project_id"]: job["id"] for job in jobs}
        marks = ",".join("?" for _ in previous)
        latest = db.execute(f"""
            SELECT project_id,MAX(id) FROM python_project_deletions
            WHERE id>=? AND project_id IN ({marks}) GROUP BY project_id
        """, (jobs[0]["id"], *previous))
        if dict(latest) != previous:
            raise ValueError("A newer deletion attempt exists")
        plan, _, caller = _validated(db, jobs, storage)
        stamp = db.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
        plan.enqueue_jobs(db, caller, stamp, selected["remote_ip"])


def _remove(db, tree, plan, storage):
    constraint_error = db.connection.IntegrityError if isinstance(db, Writer) else sqlite3.IntegrityError
    db.execute("SAVEPOINT project_removal")
    try:
        plan.content.remove(db)
        if db.execute(f"DELETE FROM projects WHERE id IN ({plan.marks})", plan.ids).rowcount != len(plan.ids):
            raise RemovalRejected("Incomplete subtree deletion")
        tree.remove(plan.ids)
        try:
            remaining = ProjectTree(db)
        except ValueError as error:
            raise RemovalRejected("Invalid remaining project hierarchy") from error
        if remaining.edges != tree.edges:
            raise RemovalRejected("Incomplete project hierarchy update")
    except (constraint_error, RemovalRejected):
        # Keep the writer lock through failure notification. If the database already
        # aborted the transaction, rollback fails and no outcome is recorded.
        db.execute("ROLLBACK TO project_removal")
        storage.jobs.clear()
        removed = False
    else:
        removed = True
    db.execute("RELEASE SAVEPOINT project_removal")
    return removed


def run_next(path, files=None, *, local=False):
    """Leave blocked jobs pending. Report a rejected removal only after commit."""
    with (FileChanges(path, files) as storage,
          project_worker_snapshot(path, WriteOperation.DELETE_PROJECT, local=local) as db):
        first = db.execute("SELECT * FROM python_project_deletions WHERE completed_on IS NULL ORDER BY id LIMIT 1").fetchone()
        if not first:
            return False
        jobs = _batch(db, first)
        if any(job["completed_on"] is not None or job["outcome"] is not None for job in jobs):
            raise ValueError("Invalid scheduled batch")
        plan, tree, _ = _validated(db, jobs, storage)
        removed = _remove(db, tree, plan, storage)
        for job in jobs:
            outcome = FAILED
            if removed:
                outcome = ("mail_destroy_project_with_subprojects_successful" if len(json.loads(job["tree_json"])) > 1
                           else "mail_destroy_project_successful")
            changed = db.execute("""
                UPDATE python_project_deletions SET completed_on=CURRENT_TIMESTAMP,outcome=?
                WHERE id=? AND completed_on IS NULL
            """, (outcome, job["id"]))
            if changed.rowcount != 1:
                raise ValueError("Incomplete deletion outcome")
            enqueue(db, job)
    if not removed:
        raise DeletionFailed(first["id"])
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "run-next", "retry-failed", "deliver-next"))
    parser.add_argument("database", type=Path)
    parser.add_argument("--smtp-port", type=int, help="Port of the local SMTP relay on 127.0.0.1")
    parser.add_argument("--files", type=Path, help="Initialized private Redmine attachment directory")
    parser.add_argument("--job-id", type=int, help="ID of a failed root in the deletion queue")
    parser.add_argument("--local-projects", action="store_true", help="Process the project queue even with REST disabled")
    args = parser.parse_args()
    if args.local_projects and args.command == "init":
        parser.error("--local-projects requires a project worker command")
    if args.command != "retry-failed" and args.job_id is not None:
        parser.error("--job-id requires retry-failed")
    if args.command == "deliver-next":
        if not args.smtp_port or not 1 <= args.smtp_port <= 65535:
            parser.error("deliver-next requires a valid --smtp-port")
        try:
            print("Sent" if deliver_next(args.database, args.smtp_port, local=args.local_projects) else "Empty")
        except (ApiDisabled, OSError, ValueError, KeyError):
            parser.exit(1, "Delivery failed. Check the notification state and relay before retrying.\n")
    elif args.command == "init":
        initialize(args.database)
    elif args.command == "retry-failed":
        if not args.job_id or not 1 <= args.job_id < 2**63:
            parser.error("retry-failed requires a positive --job-id")
        try:
            retry_failed(args.database, args.job_id, args.files, local=args.local_projects)
        except (ApiDisabled, OSError, ProjectUnavailable, sqlite3.Error, ValueError):
            parser.exit(1, "Retry refused. Review the failed job, current permissions and project inventory.\n")
        print("Queued")
    else:
        try:
            print("Completed" if run_next(args.database, args.files, local=args.local_projects) else "Empty")
        except DeletionFailed as error:
            parser.exit(1, f"Deletion failed for job {error}. Removal rolled back and failure recorded.\n")
