# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the bounded issue relations renderer."""

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_issue_relations_route import (
    IssueRelationsRouteUnavailable,
    issue_relation_detail_json,
    issue_relations_json,
)


class PythonIssueRelationsRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "relations.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, admin INTEGER);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, status INTEGER, is_public INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                CREATE TABLE issues (id INTEGER PRIMARY KEY, project_id INTEGER, is_private INTEGER);
                CREATE TABLE issue_relations (id INTEGER PRIMARY KEY, issue_from_id INTEGER,
                    issue_to_id INTEGER, relation_type TEXT, delay INTEGER);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (3, 'User', 1, 1);
                INSERT INTO projects VALUES (2, 1, 1);
                INSERT INTO enabled_modules VALUES (1, 2, 'issue_tracking');
                INSERT INTO issues VALUES (7, 2, 0), (8, 2, 0), (9, 2, 0);
                INSERT INTO issue_relations VALUES (11, 7, 8, 'blocks', NULL);
                INSERT INTO issue_relations VALUES (12, 9, 7, 'relates', 2);
                INSERT INTO issue_relations VALUES (10, 7, 9, 'relates', 0);
            """)

    def render(self, **bindings):
        return issue_relations_json(
            self.database, 7,
            expected_issue_id=bindings.get("issue_id", 7),
            expected_project_id=bindings.get("project_id", 2),
            expected_admin_id=bindings.get("admin_id", 3),
        )

    def render_detail(self, relation_id=11, **bindings):
        return issue_relation_detail_json(
            self.database, relation_id,
            expected_relation_id=bindings.get("relation_id", relation_id),
            expected_from_id=bindings.get("from_id", 7),
            expected_to_id=bindings.get("to_id", 8),
            expected_project_id=bindings.get("project_id", 2),
            expected_admin_id=bindings.get("admin_id", 3),
        )

    def update(self, sql, args=()):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(sql, args)

    def test_complete_response_is_type_then_id_order_and_read_only(self):
        before = self.database.read_bytes()
        body = self.render()
        self.assertEqual(before, self.database.read_bytes())
        self.assertEqual([10, 12, 11], [item["id"] for item in json.loads(body)["relations"]])
        self.assertEqual(
            (b'{"relations":[{"id":10,"issue_id":7,"issue_to_id":9,"relation_type":"relates","delay":0},'
             b'{"id":12,"issue_id":9,"issue_to_id":7,"relation_type":"relates","delay":2},'
             b'{"id":11,"issue_id":7,"issue_to_id":8,"relation_type":"blocks","delay":null}]}'),
            body,
        )

    def test_authorization_binding_and_races_fail_closed(self):
        for bindings in ({"issue_id": 8}, {"project_id": 9}, {"admin_id": 4}):
            with self.assertRaises(IssueRelationsRouteUnavailable):
                self.render(**bindings)
        changes = (
            ("UPDATE users SET admin = 0 WHERE id = 3", "UPDATE users SET admin = 1 WHERE id = 3"),
            ("UPDATE users SET status = 3 WHERE id = 3", "UPDATE users SET status = 1 WHERE id = 3"),
            ("UPDATE projects SET is_public = 0 WHERE id = 2", "UPDATE projects SET is_public = 1 WHERE id = 2"),
            ("UPDATE projects SET status = 5 WHERE id = 2", "UPDATE projects SET status = 1 WHERE id = 2"),
            ("DELETE FROM enabled_modules WHERE id = 1", "INSERT INTO enabled_modules VALUES (1, 2, 'issue_tracking')"),
            ("UPDATE issues SET project_id = 3 WHERE id = 7", "UPDATE issues SET project_id = 2 WHERE id = 7"),
            ("UPDATE issues SET is_private = 1 WHERE id = 7", "UPDATE issues SET is_private = 0 WHERE id = 7"),
            ("UPDATE issues SET project_id = 3 WHERE id = 8", "UPDATE issues SET project_id = 2 WHERE id = 8"),
            ("UPDATE issues SET is_private = 1 WHERE id = 8", "UPDATE issues SET is_private = 0 WHERE id = 8"),
            ("DELETE FROM issues WHERE id = 8", "INSERT INTO issues VALUES (8, 2, 0)"),
            ("DELETE FROM settings WHERE id = 1", "INSERT INTO settings VALUES (1, 'rest_api_enabled', '1')"),
            ("UPDATE settings SET value = '0' WHERE id = 1", "UPDATE settings SET value = '1' WHERE id = 1"),
            ("INSERT INTO settings VALUES (2, 'rest_api_enabled', '1')", "DELETE FROM settings WHERE id = 2"),
        )
        for change, restore in changes:
            with self.subTest(change=change):
                self.update(change)
                with self.assertRaises(IssueRelationsRouteUnavailable):
                    self.render()
                self.update(restore)
                self.render()

    def test_unsupported_rows_and_limit_fail_closed(self):
        self.update("UPDATE issue_relations SET relation_type = 'invalid' WHERE id = 11")
        with self.assertRaises(IssueRelationsRouteUnavailable):
            self.render()
        self.update("UPDATE issue_relations SET relation_type = 'blocks' WHERE id = 11")
        self.update("UPDATE issue_relations SET issue_to_id = 999 WHERE id = 11")
        with self.assertRaises(IssueRelationsRouteUnavailable):
            self.render()
        self.update("UPDATE issue_relations SET issue_to_id = 8 WHERE id = 11")
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany(
                "INSERT INTO issue_relations VALUES (?, 7, 8, 'relates', NULL)",
                [(number,) for number in range(20, 275)],
            )
        with self.assertRaises(IssueRelationsRouteUnavailable):
            self.render()

    def test_committed_relation_changes_produce_consistent_snapshot(self):
        self.update("INSERT INTO issue_relations VALUES (13, 8, 7, 'follows', NULL)")
        self.assertEqual(4, len(json.loads(self.render())["relations"]))
        self.update("UPDATE issue_relations SET delay = 3 WHERE id = 13")
        self.assertEqual(3, json.loads(self.render())["relations"][-1]["delay"])
        self.update("DELETE FROM issue_relations WHERE id = 13")
        self.assertEqual(3, len(json.loads(self.render())["relations"]))

    def test_empty_list(self):
        self.update("DELETE FROM issue_relations")
        self.assertEqual(b'{"relations":[]}', self.render())

    def test_detail_bytes_and_all_relation_types(self):
        before = self.database.read_bytes()
        self.assertEqual(
            b'{"relation":{"id":11,"issue_id":7,"issue_to_id":8,'
            b'"relation_type":"blocks","delay":null}}',
            self.render_detail(),
        )
        self.assertEqual(before, self.database.read_bytes())
        for relation_type in (
            "relates", "duplicates", "duplicated", "blocks", "blocked",
            "precedes", "follows", "copied_to", "copied_from",
        ):
            with self.subTest(relation_type=relation_type):
                self.update(
                    "UPDATE issue_relations SET relation_type = ?, delay = 2 WHERE id = 11",
                    (relation_type,),
                )
                self.assertEqual(
                    relation_type,
                    json.loads(self.render_detail())["relation"]["relation_type"],
                )
                self.assertEqual(2, json.loads(self.render_detail())["relation"]["delay"])

    def test_detail_bindings_and_authorization_changes_fail_closed(self):
        for bindings in (
            {"relation_id": 12}, {"from_id": 9}, {"to_id": 9},
            {"project_id": 9}, {"admin_id": 9},
        ):
            with self.subTest(bindings=bindings), self.assertRaises(IssueRelationsRouteUnavailable):
                self.render_detail(**bindings)
        with self.assertRaises(IssueRelationsRouteUnavailable):
            self.render_detail(relation_id=999)
        changes = (
            ("UPDATE users SET admin = 0 WHERE id = 3", "UPDATE users SET admin = 1 WHERE id = 3"),
            ("UPDATE users SET status = 3 WHERE id = 3", "UPDATE users SET status = 1 WHERE id = 3"),
            ("UPDATE projects SET is_public = 0 WHERE id = 2", "UPDATE projects SET is_public = 1 WHERE id = 2"),
            ("UPDATE projects SET status = 5 WHERE id = 2", "UPDATE projects SET status = 1 WHERE id = 2"),
            ("DELETE FROM enabled_modules WHERE id = 1", "INSERT INTO enabled_modules VALUES (1, 2, 'issue_tracking')"),
            ("UPDATE issues SET is_private = 1 WHERE id = 7", "UPDATE issues SET is_private = 0 WHERE id = 7"),
            ("UPDATE issues SET is_private = 1 WHERE id = 8", "UPDATE issues SET is_private = 0 WHERE id = 8"),
            ("UPDATE issues SET project_id = 3 WHERE id = 8", "UPDATE issues SET project_id = 2 WHERE id = 8"),
            ("DELETE FROM issues WHERE id = 7", "INSERT INTO issues VALUES (7, 2, 0)"),
            ("DELETE FROM settings WHERE id = 1", "INSERT INTO settings VALUES (1, 'rest_api_enabled', '1')"),
            ("UPDATE settings SET value = '0' WHERE id = 1", "UPDATE settings SET value = '1' WHERE id = 1"),
        )
        for change, restore in changes:
            with self.subTest(change=change):
                self.update(change)
                with self.assertRaises(IssueRelationsRouteUnavailable):
                    self.render_detail()
                self.update(restore)
                self.render_detail()

    def test_detail_relation_row_changes_fail_closed(self):
        changes = (
            ("UPDATE issue_relations SET issue_from_id = 9 WHERE id = 11", "UPDATE issue_relations SET issue_from_id = 7 WHERE id = 11"),
            ("UPDATE issue_relations SET issue_to_id = 9 WHERE id = 11", "UPDATE issue_relations SET issue_to_id = 8 WHERE id = 11"),
            ("UPDATE issue_relations SET relation_type = 'invalid' WHERE id = 11", "UPDATE issue_relations SET relation_type = 'blocks' WHERE id = 11"),
            ("UPDATE issue_relations SET delay = 'invalid' WHERE id = 11", "UPDATE issue_relations SET delay = NULL WHERE id = 11"),
        )
        for change, restore in changes:
            with self.subTest(change=change):
                self.update(change)
                with self.assertRaises(IssueRelationsRouteUnavailable):
                    self.render_detail()
                self.update(restore)
                self.render_detail()

    def test_detail_unsafe_file_changed_identity_and_size_fail_closed(self):
        backing = self.database.with_name("backing.sqlite3")
        self.database.rename(backing)
        self.database.symlink_to(backing)
        try:
            with self.assertRaises(IssueRelationsRouteUnavailable):
                self.render_detail()
        finally:
            self.database.unlink()
            backing.rename(self.database)
        self.render_detail()

        with patch("python_issue_relations_route._sqlite_file", side_effect=[(1,), (2,)]):
            with self.assertRaises(IssueRelationsRouteUnavailable):
                self.render_detail()
        with patch("python_issue_relations_route.MAX_JSON_BYTES", 10):
            with self.assertRaises(IssueRelationsRouteUnavailable):
                self.render_detail()


if __name__ == "__main__":
    unittest.main()
