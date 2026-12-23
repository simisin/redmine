# SPDX-License-Identifier: GPL-2.0-or-later
"""Explicit, local deletion queue for project trees and their notifications."""

import argparse
import ipaddress
import json
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

from python_catalog import MAX_ROWS, WriteOperation, account_snapshot
from python_core_auth import Caller
from python_core_project_content import ProjectContent
from python_core_project_mail import deliver_next, enqueue
from python_core_project_tree import ProjectTree, permitted
from python_core_projects import ProjectUnavailable
from python_core_storage import FileChanges
from python_project_route import _sqlite_file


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

    def schedule(self, db, caller, stamp, peer):
        remote_ip = str(ipaddress.ip_address(peer[0])) if peer and peer[0] else None
        batch = secrets.token_hex(16) if len(self.trees) > 1 else None
        # Keep single-project jobs compatible with installations awaiting the batch upgrade.
        column, value = (",batch_id", ",?") if batch else ("", "")
        for pid, fingerprint in self.trees.items():
            values = (pid, caller.uid, caller.admin, fingerprint, stamp, self.content.digest, remote_ip)
            db.execute(f"""
                INSERT INTO python_project_deletions(
                    project_id,user_id,as_admin,tree_json,created_on,content_digest,remote_ip{column})
                VALUES(?,?,?,?,?,?,?{value})
            """, values + ((batch,) if batch else ()))
        db.execute(f"UPDATE projects SET status=10 WHERE id IN ({self.marks})", self.ids)


def schedule(db, tree, pid, caller, stamp, peer=None, storage=None):
    Deletion(db, tree, [pid], caller, storage).schedule(db, caller, stamp, peer)


def _batch(db, first):
    if "batch_id" not in first.keys() or first["batch_id"] is None:
        return [first]
    jobs = db.execute("SELECT * FROM python_project_deletions WHERE batch_id=? ORDER BY id LIMIT ?",
                      (first["batch_id"], MAX_ROWS + 1)).fetchall()
    if (not 2 <= len(jobs) <= MAX_ROWS or first["content_digest"] is None or
            any(job["completed_on"] is not None or not job["as_admin"] or job["user_id"] != first["user_id"]
                or job["content_digest"] != first["content_digest"] for job in jobs)):
        raise ValueError("Invalid scheduled batch")
    return jobs


def run_next(path, files=None):
    """Leave a blocked job pending and the entire scheduled batch intact."""
    with (FileChanges(path, files) as storage,
          account_snapshot(path, record_token_use=False, operation=WriteOperation.DELETE_PROJECT) as db):
        first = db.execute("SELECT * FROM python_project_deletions WHERE completed_on IS NULL ORDER BY id LIMIT 1").fetchone()
        if not first:
            return False
        jobs = _batch(db, first)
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
        plan.content.remove(db)
        if db.execute(f"DELETE FROM projects WHERE id IN ({plan.marks})", plan.ids).rowcount != len(plan.ids):
            raise ValueError("Incomplete subtree deletion")
        tree.remove(plan.ids)
        for job in jobs:
            outcome = ("mail_destroy_project_with_subprojects_successful" if len(json.loads(job["tree_json"])) > 1
                       else "mail_destroy_project_successful")
            db.execute("UPDATE python_project_deletions SET completed_on=datetime('now'),outcome=? WHERE id=?",
                       (outcome, job["id"]))
            enqueue(db, job)
        return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "run-next", "deliver-next"))
    parser.add_argument("database", type=Path)
    parser.add_argument("--smtp-port", type=int, help="Port of the local SMTP relay on 127.0.0.1")
    parser.add_argument("--files", type=Path, help="Initialized private Redmine attachment directory")
    args = parser.parse_args()
    if args.command == "deliver-next":
        if not args.smtp_port or not 1 <= args.smtp_port <= 65535:
            parser.error("deliver-next requires a valid --smtp-port")
        try:
            print("Sent" if deliver_next(args.database, args.smtp_port) else "Empty")
        except (OSError, ValueError, KeyError):
            parser.exit(1, "Delivery failed. Check the notification state and relay before retrying.\n")
    elif args.command == "init":
        initialize(args.database)
    else:
        print("Completed" if run_next(args.database, args.files) else "Empty")
