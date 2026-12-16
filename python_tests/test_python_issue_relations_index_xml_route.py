# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify bounded Issue relations XML index snapshots and approval drift."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_issue_relations_index_xml_route import (  # noqa: E402
    IssueRelationsIndexXmlUnavailable, _digest, issue_relations_index_xml,
)


class IssueRelationsIndexXmlRouteTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "relations.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.assertEqual("wal", self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        self.key = b"a" * 40
        updated = datetime.now(timezone.utc)
        self.db.executescript("""
            CREATE TABLE settings (name TEXT, value TEXT);
            INSERT INTO settings VALUES ('rest_api_enabled','1');
            CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                admin INTEGER);
            INSERT INTO users VALUES (5,'User',1,1);
            CREATE TABLE tokens (id INTEGER PRIMARY KEY, user_id INTEGER,
                action TEXT, value TEXT, updated_on TEXT);
            CREATE TABLE projects (id INTEGER PRIMARY KEY, status INTEGER,
                is_public INTEGER, parent_id INTEGER);
            INSERT INTO projects VALUES (3,1,1,NULL);
            CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY,
                project_id INTEGER, name TEXT);
            INSERT INTO enabled_modules VALUES (7,3,'issue_tracking');
            CREATE TABLE issues (id INTEGER PRIMARY KEY, project_id INTEGER,
                is_private INTEGER);
            INSERT INTO issues VALUES (9,3,0),(10,3,0),(11,3,0);
            CREATE TABLE issue_relations (id INTEGER PRIMARY KEY,
                issue_from_id INTEGER, issue_to_id INTEGER,
                relation_type TEXT, delay INTEGER);
            INSERT INTO issue_relations VALUES (21,9,10,'blocks',NULL);
            INSERT INTO issue_relations VALUES (20,11,9,'relates',2);
        """)
        self.db.execute(
            "INSERT INTO tokens VALUES (6,5,'api',?,?)",
            (self.key.decode(), updated.strftime("%Y-%m-%d %H:%M:%S.%f")),
        )
        self.db.commit()
        os.chmod(self.path, 0o600)
        self.updated = updated.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        before = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore():
            if before is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = before
            time.tzset()

        self.addCleanup(restore)

    def values(self):
        return [
            "redmine.issue.relations.index.xml.approval.v1", 9, 3, 5, 6,
            self.updated, "1", "User", 1, 1, 1, 1, None,
            7, "issue_tracking", 3, 0, 2,
            20, 11, 9, "relates", 2, 3, 0, 3, 0,
            21, 9, 10, "blocks", None, 3, 0, 3, 0,
        ]

    def render(self, **overrides):
        expected = dict(issue_id=9, project_id=3, admin_id=5,
                        token_id=6, api_key=self.key,
                        expected_digest=_digest(self.values()))
        expected.update(overrides)
        return issue_relations_index_xml(self.path, **expected)

    def change(self, sql, params=()):
        self.db.execute(sql, params)
        self.db.commit()

    def test_native_order_reverse_endpoint_null_delay_and_empty(self):
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<relations type="array">'
            b'<relation><id>20</id><issue_id>11</issue_id><issue_to_id>9</issue_to_id>'
            b'<relation_type>relates</relation_type><delay>2</delay></relation>'
            b'<relation><id>21</id><issue_id>9</issue_id><issue_to_id>10</issue_to_id>'
            b'<relation_type>blocks</relation_type><delay/></relation>'
            b'</relations>', self.render(),
        )
        self.change("DELETE FROM issue_relations")
        empty = self.values()[:17] + [0]
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<relations type="array"></relations>',
            self.render(expected_digest=_digest(empty)),
        )

    def test_digest_and_auth_state_changes_fail_closed(self):
        values = self.values()
        for index in range(1, len(values)):
            changed = values.copy()
            changed[index] = 0 if changed[index] is None else None
            self.assertNotEqual(_digest(values), _digest(changed))
            with self.assertRaises(IssueRelationsIndexXmlUnavailable):
                self.render(expected_digest=_digest(changed))
        for bad in (b"b" * 40, b"invalid", b"A" * 40):
            with self.assertRaises(IssueRelationsIndexXmlUnavailable):
                self.render(api_key=bad)
        for change, restore in (
            ("UPDATE users SET admin = 0", "UPDATE users SET admin = 1"),
            ("UPDATE projects SET is_public = 0", "UPDATE projects SET is_public = 1"),
            ("UPDATE projects SET parent_id = 1", "UPDATE projects SET parent_id = NULL"),
            ("UPDATE issues SET is_private = 1 WHERE id = 10",
             "UPDATE issues SET is_private = 0 WHERE id = 10"),
            ("UPDATE enabled_modules SET name = 'wiki'",
             "UPDATE enabled_modules SET name = 'issue_tracking'"),
            ("UPDATE tokens SET user_id = 9", "UPDATE tokens SET user_id = 5"),
        ):
            self.change(change)
            with self.assertRaises(IssueRelationsIndexXmlUnavailable):
                self.render()
            self.change(restore)

    def test_count_faults_and_snapshot_changes_fail_closed(self):
        self.change("UPDATE issue_relations SET relation_type = 'unsupported' WHERE id = 20")
        with self.assertRaises(IssueRelationsIndexXmlUnavailable):
            self.render()
        self.change("UPDATE issue_relations SET relation_type = 'relates' WHERE id = 20")
        with patch("python_issue_relations_index_xml_route._secure_fingerprint",
                   side_effect=[(1,), (2,)]):
            with self.assertRaises(IssueRelationsIndexXmlUnavailable):
                self.render()
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        Path(f"{self.path}-shm").unlink()
        with self.assertRaises(IssueRelationsIndexXmlUnavailable):
            self.render()

    def test_exact_256_limit_and_257_rejection(self):
        extra = [(identifier, 9, 10, "blocks", None)
                 for identifier in range(22, 276)]
        self.db.executemany("INSERT INTO issue_relations VALUES (?,?,?,?,?)", extra)
        self.db.commit()
        values = self.values()
        values[17] = 256
        for identifier, source, target, kind, delay in extra:
            values.extend((identifier, source, target, kind, delay, 3, 0, 3, 0))
        body = self.render(expected_digest=_digest(values))
        self.assertEqual(256, body.count(b"<relation>"))
        self.db.execute("INSERT INTO issue_relations VALUES (276,9,10,'blocks',NULL)")
        self.db.commit()
        with self.assertRaises(IssueRelationsIndexXmlUnavailable):
            self.render(expected_digest=_digest(values))

    def test_token_age_revocation_and_deadline_fail_closed(self):
        stale = datetime.fromtimestamp(time.time() - 60, timezone.utc)
        self.change("UPDATE tokens SET updated_on = ? WHERE id = 6",
                    (stale.strftime("%Y-%m-%d %H:%M:%S.%f"),))
        with self.assertRaises(IssueRelationsIndexXmlUnavailable):
            self.render()
        self.change("UPDATE tokens SET updated_on = ? WHERE id = 6",
                    (self.updated.replace("T", " ").removesuffix("Z"),))
        self.assertIn(b"<relations type=", self.render())
        with patch("python_issue_relations_index_xml_route.READ_SECONDS", -1):
            with self.assertRaises(IssueRelationsIndexXmlUnavailable):
                self.render()
        self.change("DELETE FROM tokens WHERE id = 6")
        with self.assertRaises(IssueRelationsIndexXmlUnavailable):
            self.render()


if __name__ == "__main__":
    unittest.main()
