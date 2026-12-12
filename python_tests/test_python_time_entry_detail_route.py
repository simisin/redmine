# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the guarded time-entry detail renderer and its fallback boundaries."""

import json
import itertools
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_time_entry_detail_route import (
    TimeEntryDetailRouteUnavailable,
    _digest,
    time_entry_detail_json,
)


class TimeEntryDetailRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "time-entry.sqlite3"
        self.old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    admin INTEGER, firstname TEXT, lastname TEXT);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT,
                    status INTEGER, is_public INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE custom_values (id INTEGER PRIMARY KEY, customized_type TEXT,
                    customized_id INTEGER);
                CREATE TABLE issues (id INTEGER PRIMARY KEY, project_id INTEGER);
                CREATE TABLE enumerations (id INTEGER PRIMARY KEY, type TEXT, name TEXT,
                    active INTEGER, project_id INTEGER);
                CREATE TABLE time_entries (id INTEGER PRIMARY KEY, project_id INTEGER,
                    issue_id INTEGER, user_id INTEGER, activity_id INTEGER, hours REAL,
                    comments TEXT, spent_on TEXT, created_on TEXT, updated_on TEXT);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO settings VALUES (2, 'user_format', 'firstname_lastname');
                INSERT INTO users VALUES (7, 'User', 1, 1, 'Redmine', 'Admin');
                INSERT INTO users VALUES (8, 'User', 1, 0, 'A', 'Tester');
                INSERT INTO projects VALUES (1, 'Project', 1, 1);
                INSERT INTO enabled_modules VALUES (4, 1, 'time_tracking');
                INSERT INTO enabled_modules VALUES (5, 1, 'issue_tracking');
                INSERT INTO issues VALUES (9, 1);
                INSERT INTO enumerations VALUES (10, 'TimeEntryActivity', 'Design', 1, NULL);
                INSERT INTO time_entries VALUES (2, 1, 9, 8, 10, 7.65,
                    'A & <B>  ', '2026-12-11',
                    '2026-12-11 00:00:00', '2026-12-11 01:00:00');
            """)

    def restore_tz(self):
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()

    def digest(self, *, issue_id=9, comments="A & <B> \u2028", minutes=459, cents=765):
        return _digest((
            2, 1, "Project", 1, 1, 4, 5, issue_id, 8, "A", "Tester",
            10, "Design", 7, minutes, cents, comments, "2026-12-11",
            "2026-12-11T00:00:00Z", "2026-12-11T01:00:00Z",
            "firstname_lastname",
        ))

    def render(self, digest=None):
        return time_entry_detail_json(
            self.database, 2, expected_project_id=1, expected_admin_id=7,
            expected_digest=self.digest() if digest is None else digest,
        )

    def test_renders_exact_template_order_and_escapes_without_writes(self):
        original = self.database.read_bytes()
        body = self.render()
        self.assertEqual(
            ["id", "project", "issue", "user", "activity", "hours", "comments",
             "spent_on", "created_on", "updated_on"],
            list(json.loads(body)["time_entry"]),
        )
        self.assertEqual(7.65, json.loads(body)["time_entry"]["hours"])
        self.assertIn(b"\\u0026 \\u003cB\\u003e \\u2028", body)
        self.assertEqual(original, self.database.read_bytes())

    def test_allows_null_issue_and_comments_and_minute_rounding(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE time_entries SET issue_id = NULL, comments = NULL, hours = ?", (23 / 60,))
        body = self.render(self.digest(issue_id=None, comments=None, minutes=23, cents=38))
        self.assertNotIn(b'"issue"', body)
        self.assertIn(b'"hours":0.38', body)
        self.assertIn(b'"comments":null', body)

    def test_rejects_authorization_and_data_drift(self):
        original = self.database
        cases = (
            "UPDATE users SET admin = 0 WHERE id = 7",
            "UPDATE users SET status = 3 WHERE id = 8",
            "UPDATE settings SET value = '0' WHERE name = 'rest_api_enabled'",
            "UPDATE settings SET value = 'lastname_firstname' WHERE name = 'user_format'",
            "UPDATE projects SET is_public = 0 WHERE id = 1",
            "DELETE FROM enabled_modules WHERE id = 4",
            "UPDATE issues SET project_id = 3 WHERE id = 9",
            "UPDATE enumerations SET name = 'Changed' WHERE id = 10",
            "UPDATE time_entries SET hours = 7.66 WHERE id = 2",
            "UPDATE time_entries SET comments = 'Changed' WHERE id = 2",
            "UPDATE time_entries SET spent_on = '2026-99-99' WHERE id = 2",
            "UPDATE time_entries SET hours = 0.125 WHERE id = 2",
            "UPDATE enumerations SET project_id = 1 WHERE id = 10",
            "INSERT INTO custom_fields VALUES (11, 'TimeEntryCustomField')",
            "INSERT INTO custom_values VALUES (12, 'TimeEntry', 2)",
            "INSERT INTO settings VALUES (3, 'rest_api_enabled', '1')",
        )
        for index, statement in enumerate(cases):
            with self.subTest(statement=statement):
                self.database = Path(self.directory.name) / f"changed-{index}.sqlite3"
                shutil.copyfile(original, self.database)
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(statement)
                with self.assertRaises(TimeEntryDetailRouteUnavailable):
                    self.render()
        self.database = original

    def test_rejects_bad_identity_digest_timestamp_and_file(self):
        for digest in ("", "f" * 64, "F" * 64):
            with self.subTest(digest=digest), self.assertRaises(TimeEntryDetailRouteUnavailable):
                self.render(digest)
        with self.assertRaises(TimeEntryDetailRouteUnavailable):
            time_entry_detail_json(
                self.database, 0, expected_project_id=1, expected_admin_id=7,
                expected_digest=self.digest(),
            )
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE time_entries SET created_on = '2026-12-11 00:00:00.1' WHERE id = 2")
        with self.assertRaises(TimeEntryDetailRouteUnavailable):
            self.render()
        self.database.unlink()
        with self.assertRaises(TimeEntryDetailRouteUnavailable):
            self.render()

    def test_rejects_symlink_wal_without_sidecars_and_read_deadline(self):
        link = Path(self.directory.name) / "linked.sqlite3"
        link.symlink_to(self.database)
        self.database = link
        with self.assertRaises(TimeEntryDetailRouteUnavailable):
            self.render()
        self.database = link.resolve()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany(
                "INSERT INTO settings VALUES (?, ?, 'x')",
                ((index, f"other_{index}") for index in range(100, 2100)),
            )
        with patch("python_time_entry_detail_route.time.monotonic", side_effect=itertools.count()):
            with self.assertRaises(TimeEntryDetailRouteUnavailable):
                self.render()
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA journal_mode = WAL")
        with self.assertRaises(TimeEntryDetailRouteUnavailable):
            self.render()


if __name__ == "__main__":
    unittest.main()
