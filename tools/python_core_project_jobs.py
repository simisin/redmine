# SPDX-License-Identifier: GPL-2.0-or-later
"""Explicit, local deletion queue for project trees and their notifications."""

import argparse
import ipaddress
import json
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
        for column in ("content_digest", "remote_ip"):
            if column not in columns:
                db.execute(f"ALTER TABLE python_project_deletions ADD COLUMN {column} TEXT")
        db.execute("""
            CREATE TABLE IF NOT EXISTS python_project_notifications(
                id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, address_id INTEGER NOT NULL,
                address TEXT NOT NULL, message_id TEXT NOT NULL UNIQUE,
                state TEXT NOT NULL DEFAULT 'pending', sent_on TEXT, UNIQUE(job_id,address_id))
        """)
        db.commit()


def _inspect(db, tree, pid, caller, *, queued):
    rows = tree.subtree(pid)
    if not caller.admin and (len(rows) != 1 or not permitted(db, caller, pid, "delete_project")
                             or not queued and rows[0]["status"] not in (1, 5)):
        raise ProjectUnavailable
    if len(rows) > MAX_ROWS or any((row["status"] == 10) != queued for row in rows):
        raise ValueError("Unsupported deletion state")
    ids = [r["id"] for r in rows]
    marks = ",".join("?" for _ in ids)
    fingerprint = json.dumps([[r["id"], r["parent_id"], r["identifier"], r["created_on"], r["name"]]
                              for r in rows], ensure_ascii=False)
    return ids, marks, fingerprint


def schedule(db, tree, pid, caller, stamp, peer=None, storage=None):
    ids, marks, fingerprint = _inspect(db, tree, pid, caller, queued=False)
    content = ProjectContent(db, ids, storage=storage)
    remote_ip = str(ipaddress.ip_address(peer[0])) if peer and peer[0] else None
    db.execute("""
        INSERT INTO python_project_deletions(project_id,user_id,as_admin,tree_json,created_on,content_digest,remote_ip)
        VALUES(?,?,?,?,?,?,?)
    """, (pid, caller.user["id"], caller.admin, fingerprint, stamp, content.digest, remote_ip))
    db.execute(f"UPDATE projects SET status=10 WHERE id IN ({marks})", ids)


def run_next(path, files=None):
    """Leave a blocked job pending and the entire scheduled tree intact."""
    with (FileChanges(path, files) as storage,
          account_snapshot(path, record_token_use=False, operation=WriteOperation.DELETE_PROJECT) as db):
        job = db.execute("SELECT * FROM python_project_deletions WHERE completed_on IS NULL ORDER BY id LIMIT 1").fetchone()
        if not job:
            return False
        user = db.execute("SELECT id,admin FROM users WHERE type='User' AND status=1 AND id=?",
                          (job["user_id"],)).fetchone()
        if not user:
            raise ProjectUnavailable
        caller = Caller(user, None if job["as_admin"] else frozenset({"delete_project"}))
        tree = ProjectTree(db)
        pid = job["project_id"]
        if pid not in tree.rows:
            raise ValueError("Missing scheduled project")
        ids, marks, fingerprint = _inspect(db, tree, pid, caller, queued=True)
        if fingerprint != job["tree_json"]:
            raise ValueError("Scheduled project tree changed")
        expected = job["content_digest"]
        content = ProjectContent(db, ids, legacy=expected is None, storage=storage)
        if expected is not None and expected != content.digest:
            raise ValueError("Scheduled project content changed")
        content.remove(db)
        if db.execute(f"DELETE FROM projects WHERE id IN ({marks})", ids).rowcount != len(ids):
            raise ValueError("Incomplete subtree deletion")
        tree.remove(pid)
        outcome = ("mail_destroy_project_with_subprojects_successful" if len(ids) > 1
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
