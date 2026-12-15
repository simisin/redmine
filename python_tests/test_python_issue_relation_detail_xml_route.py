# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify bounded Issue relation XML snapshots and fail-closed policy."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_issue_relation_detail_xml_route import (  # noqa: E402
    IssueRelationDetailXmlUnavailable, _digest, issue_relation_detail_xml,
)


class IssueRelationDetailXmlRouteTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "relation.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.assertEqual("wal", self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        self.db.executescript("""
            CREATE TABLE settings (name TEXT, value TEXT);
            INSERT INTO settings VALUES ('rest_api_enabled','1');
            CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT,
                status INTEGER, admin INTEGER);
            INSERT INTO users VALUES (5,'User',1,1);
            CREATE TABLE projects (id INTEGER PRIMARY KEY, status INTEGER,
                is_public INTEGER, parent_id INTEGER);
            INSERT INTO projects VALUES (3,1,1,NULL);
            CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY,
                project_id INTEGER, name TEXT);
            INSERT INTO enabled_modules VALUES (7,3,'issue_tracking');
            CREATE TABLE issues (id INTEGER PRIMARY KEY, project_id INTEGER,
                is_private INTEGER);
            INSERT INTO issues VALUES (11,3,0);
            INSERT INTO issues VALUES (12,3,0);
            CREATE TABLE issue_relations (id INTEGER PRIMARY KEY,
                issue_from_id INTEGER, issue_to_id INTEGER,
                relation_type TEXT, delay INTEGER);
            INSERT INTO issue_relations VALUES (9,11,12,'blocks',NULL);
        """)
        self.db.commit()
        prior = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore():
            if prior is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = prior
            time.tzset()

        self.addCleanup(restore)
        self.values = [
            "redmine.issue.relation.detail.xml.approval.v1",
            9, 11, 12, 3, 5, "1",
            "User", 1, 1, 1, 1, None, 7, "issue_tracking",
            3, 0, 3, 0, "blocks", None,
        ]

    def render(self, **options):
        expected = dict(
            relation_id=9, project_id=3, admin_id=5,
            expected_digest=_digest(self.values),
        )
        expected.update(options)
        return issue_relation_detail_xml(self.path, **expected)

    def update(self, statement, parameters=()):
        self.db.execute(statement, parameters)
        self.db.commit()

    def test_exact_xml_and_signed_delay(self):
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<relation><id>9</id><issue_id>11</issue_id>'
            b'<issue_to_id>12</issue_to_id><relation_type>blocks</relation_type>'
            b'<delay/></relation>', self.render(),
        )
        for relation_type in (
            "relates", "duplicates", "duplicated", "blocks", "blocked",
            "precedes", "follows", "copied_to", "copied_from",
        ):
            for delay in (-2, 0, 2):
                self.update(
                    "UPDATE issue_relations SET relation_type = ?, delay = ? WHERE id = 9",
                    (relation_type, delay),
                )
                self.values[-2:] = [relation_type, delay]
                fragment = (
                    f"<relation_type>{relation_type}</relation_type>"
                    f"<delay>{delay}</delay>"
                ).encode()
                self.assertIn(fragment, self.render())

    def test_certificate_and_policy_drift_fall_back(self):
        with self.assertRaises(IssueRelationDetailXmlUnavailable):
            self.render(expected_digest="0" * 64)
        self.update("UPDATE issue_relations SET relation_type = 'relates' WHERE id = 9")
        with self.assertRaises(IssueRelationDetailXmlUnavailable):
            self.render()
        self.update("UPDATE issue_relations SET relation_type = 'blocks' WHERE id = 9")
        for change, restore in (
            ("UPDATE projects SET parent_id = 1", "UPDATE projects SET parent_id = NULL"),
            ("UPDATE projects SET status = 0", "UPDATE projects SET status = 1"),
            ("UPDATE users SET admin = 0", "UPDATE users SET admin = 1"),
            ("UPDATE issues SET is_private = 1 WHERE id = 12",
             "UPDATE issues SET is_private = 0 WHERE id = 12"),
            ("UPDATE issues SET project_id = 4 WHERE id = 12",
             "UPDATE issues SET project_id = 3 WHERE id = 12"),
            ("UPDATE settings SET value = '0'", "UPDATE settings SET value = '1'"),
        ):
            self.update(change)
            with self.assertRaises(IssueRelationDetailXmlUnavailable):
                self.render()
            self.update(restore)
        self.assertTrue(self.render().endswith(b"<delay/></relation>"))

    def test_certificate_binds_authorization_state(self):
        original_digest = _digest(self.values)
        for index in range(7, 19):
            changed_values = self.values.copy()
            changed_values[index] = 0 if self.values[index] is None else None
            self.assertNotEqual(original_digest, _digest(changed_values))
            with self.assertRaises(IssueRelationDetailXmlUnavailable):
                self.render(expected_digest=_digest(changed_values))

        state_changes = (
            ("users", "type", "User", "ServiceUser", "id = 5"),
            ("users", "status", 1, 2, "id = 5"),
            ("users", "admin", 1, 0, "id = 5"),
            ("projects", "status", 1, 0, "id = 3"),
            ("projects", "is_public", 1, 0, "id = 3"),
            ("projects", "parent_id", None, 1, "id = 3"),
            ("enabled_modules", "id", 7, 8, "project_id = 3"),
            ("issues", "project_id", 3, 4, "id = 11"),
            ("issues", "is_private", 0, 1, "id = 12"),
        )
        for table, field, original, changed, where in state_changes:
            with self.subTest(table=table, field=field, where=where):
                self.update(f"UPDATE {table} SET {field} = ? WHERE {where}", (changed,))
                with self.assertRaises(IssueRelationDetailXmlUnavailable):
                    self.render()
                self.update(f"UPDATE {table} SET {field} = ? WHERE {where}", (original,))
                self.assertTrue(self.render().endswith(b"<delay/></relation>"))

    def test_unsupported_data_and_snapshot_changes_fall_back(self):
        for value in ("unexpected", "<bad>", "" ):
            self.update("UPDATE issue_relations SET relation_type = ?", (value,))
            with self.assertRaises(IssueRelationDetailXmlUnavailable):
                self.render()
        self.update("UPDATE issue_relations SET relation_type = 'blocks'")
        self.update("UPDATE issue_relations SET delay = 'two'")
        with self.assertRaises(IssueRelationDetailXmlUnavailable):
            self.render()
        self.update("UPDATE issue_relations SET delay = NULL")
        with patch(
            "python_issue_relation_detail_xml_route._secure_fingerprint",
            side_effect=[(1,), (2,)],
        ):
            with self.assertRaises(IssueRelationDetailXmlUnavailable):
                self.render()

    def test_invalid_request_or_timezone_falls_back(self):
        for value in (0, -1, True, 2**63):
            with self.assertRaises(IssueRelationDetailXmlUnavailable):
                self.render(relation_id=value)
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        with self.assertRaises(IssueRelationDetailXmlUnavailable):
            self.render()


if __name__ == "__main__":
    unittest.main()
