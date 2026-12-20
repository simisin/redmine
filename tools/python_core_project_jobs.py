# SPDX-License-Identifier: GPL-2.0-or-later
"""Explicit, local deletion queue for otherwise empty project trees."""

import argparse
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from python_catalog import MAX_ROWS, WriteOperation, account_snapshot
from python_core_auth import Caller
from python_core_membership_writes import bounded_rows
from python_core_project_tree import ProjectTree, permitted
from python_core_projects import ProjectUnavailable
from python_project_route import _sqlite_file

DEPENDENCIES = {
    "boards", "documents", "enumerations", "issues", "issue_categories", "news", "queries",
    "repositories", "time_entries", "versions", "project_sprints", "projects_webhooks",
    "issue_board_limits", "git_host_connections", "git_host_change_request_issue_link_commands",
    "git_host_change_request_issue_links",
}
LINKS = ("custom_fields_projects", "projects_trackers", "enabled_modules", "members", "wikis")


def initialize(path):
    _sqlite_file(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("""
            CREATE TABLE IF NOT EXISTS python_project_deletions(
                id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                as_admin INTEGER NOT NULL, tree_json TEXT NOT NULL, created_on TEXT NOT NULL,
                completed_on TEXT, outcome TEXT)
        """)


def _check_dependencies(db, ids, marks):
    # Never interpolate names from the database. Unknown project tables need a
    # separate migration decision, even if their plugin is no longer installed.
    known = DEPENDENCIES.union(LINKS, {"python_project_deletions"})
    for name, ddl in bounded_rows(db, "SELECT name,sql FROM sqlite_master WHERE type='table'", ()):
        if name not in known and re.search(r"\bproject_id\b", ddl or "", re.I):
            raise ValueError("Unsupported project table")
    for table in sorted(DEPENDENCIES):
        if db.execute(f"SELECT 1 FROM {table} WHERE project_id IN ({marks}) LIMIT 1", ids).fetchone():
            raise ValueError("Project content requires Rails")
    for sql in (
        "SELECT 1 FROM attachments WHERE container_type='Project' AND container_id",
        "SELECT 1 FROM wiki_pages p JOIN wikis w ON p.wiki_id=w.id WHERE w.project_id",
        "SELECT 1 FROM wiki_redirects r JOIN wikis w ON w.id IN (r.wiki_id,r.redirects_to_wiki_id) WHERE w.project_id",
        "SELECT 1 FROM watchers s JOIN enabled_modules e ON s.watchable_id=e.id "
        "WHERE s.watchable_type='EnabledModule' AND e.project_id",
        "SELECT 1 FROM watchers WHERE watchable_type='Project' AND watchable_id",
        "SELECT 1 FROM custom_values v JOIN custom_fields f ON f.id=v.custom_field_id "
        "WHERE v.customized_type='Project' AND f.field_format='attachment' AND v.customized_id",
    ):
        if db.execute(f"{sql} IN ({marks}) LIMIT 1", ids).fetchone():
            raise ValueError("Project associations require Rails")
    if db.execute(f"""
        SELECT 1 FROM member_roles r JOIN members m ON m.id=r.member_id
        JOIN member_roles child ON child.inherited_from=r.id LEFT JOIN members c ON c.id=child.member_id
        WHERE m.project_id IN ({marks}) AND (c.project_id IS NULL OR c.project_id NOT IN ({marks})) LIMIT 1
    """, (*ids, *ids)).fetchone():
        raise ValueError("External inherited roles")


def _inspect(db, tree, pid, caller, *, queued):
    rows = tree.subtree(pid)
    if not caller.admin and (len(rows) != 1 or not permitted(db, caller, pid, "delete_project")
                             or not queued and rows[0]["status"] not in (1, 5)):
        raise ProjectUnavailable
    if len(rows) > MAX_ROWS or any((row["status"] == 10) != queued for row in rows):
        raise ValueError("Unsupported deletion state")
    ids = [r["id"] for r in rows]
    marks = ",".join("?" for _ in ids)
    _check_dependencies(db, ids, marks)
    fingerprint = json.dumps([[r["id"], r["parent_id"], r["identifier"], r["created_on"], r["name"]]
                              for r in rows], ensure_ascii=False)
    return ids, marks, fingerprint


def schedule(db, tree, pid, caller, stamp):
    ids, marks, fingerprint = _inspect(db, tree, pid, caller, queued=False)
    db.execute("""
        INSERT INTO python_project_deletions(project_id,user_id,as_admin,tree_json,created_on)
        VALUES(?,?,?,?,?)
    """, (pid, caller.user["id"], caller.admin, fingerprint, stamp))
    db.execute(f"UPDATE projects SET status=10 WHERE id IN ({marks})", ids)


def run_next(path):
    """Leave a blocked job pending and the entire scheduled tree intact."""
    with account_snapshot(path, record_token_use=False, operation=WriteOperation.DELETE_PROJECT) as db:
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
        db.execute(f"DELETE FROM member_roles WHERE member_id IN (SELECT id FROM members WHERE project_id IN ({marks}))",
                   ids)
        for table in LINKS:
            db.execute(f"DELETE FROM {table} WHERE project_id IN ({marks})", ids)
        db.execute(f"DELETE FROM custom_values WHERE customized_type='Project' AND customized_id IN ({marks})", ids)
        db.execute(f"DELETE FROM projects WHERE id IN ({marks})", ids)
        tree.remove(pid)
        outcome = ("mail_destroy_project_with_subprojects_successful" if len(ids) > 1
                   else "mail_destroy_project_successful")
        db.execute("UPDATE python_project_deletions SET completed_on=datetime('now'),outcome=? WHERE id=?",
                   (outcome, job["id"]))
        return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "run-next"))
    parser.add_argument("database", type=Path)
    args = parser.parse_args()
    if args.command == "init":
        initialize(args.database)
    else:
        print("Completed" if run_next(args.database) else "Empty")
