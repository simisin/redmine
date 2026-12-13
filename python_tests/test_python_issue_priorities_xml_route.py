# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the Rails-approved issue-priority XML snapshot boundary."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_issue_priorities_xml_route import (  # noqa: E402
    IssuePrioritiesXmlUnavailable, _digest, issue_priorities_xml,
)


class IssuePrioritiesXmlRouteTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "priorities.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT)")
            db.executemany("INSERT INTO settings VALUES (?, ?, ?)", [
                (1, "login_required", "0"), (2, "rest_api_enabled", "1"),
            ])
            db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT)")
            db.execute("INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous')")
            db.execute("CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT)")
            db.execute("CREATE TABLE enumerations (id INTEGER PRIMARY KEY, position INTEGER, name TEXT, "
                       "type TEXT, project_id INTEGER, is_default INTEGER, active INTEGER)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)

    @staticmethod
    def values(rows):
        result = ["issue-priority-xml-v1", 7, "login_required=0", "rest_api_enabled=1",
                  "issue_priorities", "issue_priority", len(rows), 0]
        for identifier, position, name, default, active in rows:
            result.extend((identifier, position, "IssuePriority", None,
                           name, default, active, 0))
        return result

    def render(self, rows):
        return issue_priorities_xml(
            self.database, expected_anonymous_id=7, expected_count=len(rows),
            expected_digest=_digest(self.values(rows)),
        )

    def insert(self, rows):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany("INSERT INTO enumerations VALUES (?, ?, ?, 'IssuePriority', NULL, ?, ?)",
                           [(identifier, position, name, default, active)
                            for identifier, position, name, default, active in rows])

    def test_empty_and_ordered_inactive_xml_are_exact_and_read_only(self):
        empty = b'<?xml version="1.0" encoding="UTF-8"?><issue_priorities type="array"></issue_priorities>'
        before = self.database.read_bytes()
        self.assertEqual(empty, self.render([]))
        self.assertEqual(before, self.database.read_bytes())
        rows = [(2, 1, "Low", 0, 1), (1, 2, '日本語 & <high> "quote" 😀', 1, 0)]
        self.insert(rows)
        body = self.render(rows)
        self.assertIn(b'<is_default>true</is_default><active>false</active>', body)
        self.assertIn('日本語 &amp; &lt;high&gt; "quote" 😀'.encode(), body)
        self.assertLess(body.index(b"<id>2</id>"), body.index(b"<id>1</id>"))
        self.assertFalse(Path(f"{self.database}-wal").exists())

    def test_rejects_custom_fields_drift_and_unsupported_text(self):
        rows = [(1, 1, "Normal", 1, 1)]
        self.insert(rows)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO custom_fields VALUES (1, 'IssuePriorityCustomField')")
        with self.assertRaises(IssuePrioritiesXmlUnavailable):
            self.render(rows)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM custom_fields")
            db.execute("UPDATE enumerations SET name = 'Changed' WHERE id = 1")
        with self.assertRaises(IssuePrioritiesXmlUnavailable):
            self.render(rows)
        for name in ("Bad\x00name", "Bad\x01name", "Bad\u0085name", "x" * 4097):
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute("UPDATE enumerations SET name = ? WHERE id = 1", (name,))
            with self.assertRaises(IssuePrioritiesXmlUnavailable):
                self.render([(1, 1, name, 1, 1)])

    def test_rejects_ambiguous_order_and_wrong_settings(self):
        rows = [(1, 1, "One", 0, 1), (2, 1, "Two", 0, 1)]
        self.insert(rows)
        with self.assertRaises(IssuePrioritiesXmlUnavailable):
            self.render(rows)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE enumerations SET position = 2 WHERE id = 2")
            db.execute("UPDATE settings SET value = '1' WHERE name = 'login_required'")
        with self.assertRaises(IssuePrioritiesXmlUnavailable):
            self.render([(1, 1, "One", 0, 1), (2, 2, "Two", 0, 1)])


if __name__ == "__main__":
    unittest.main()
