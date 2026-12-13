# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the approved JSON snapshot against independent fixed Rails evidence."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_issue_status_route import (  # noqa: E402
    IssueStatusRouteUnavailable,
    issue_status_approved_json,
)


class ApprovedIssueStatusRouteTest(unittest.TestCase):
    DIGEST = "288177f4ea570d053c4d52b9b5a4910aeea5cc68598908e71f8aa75cf96c4540"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "statuses.sqlite3"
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
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT);
                CREATE TABLE issue_statuses (id INTEGER PRIMARY KEY, position INTEGER,
                    name TEXT, is_closed INTEGER, description TEXT);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO issue_statuses VALUES (3, 1, 'A & <B>', 0, NULL);
                INSERT INTO issue_statuses VALUES (4, 2, '日本語', 1, '');
            """)

    def render(self, *, anonymous_id=7, count=2, digest=None):
        return issue_status_approved_json(
            self.database, expected_anonymous_id=anonymous_id,
            expected_count=count, expected_digest=self.DIGEST if digest is None else digest,
        )

    def update(self, sql):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(sql)

    def test_exact_empty_description_nil_and_escaped_body(self):
        self.assertEqual(
            ('{"issue_statuses":[{"id":3,"name":"A \\u0026 \\u003cB\\u003e",'
             '"is_closed":false,"description":null},{"id":4,"name":"日本語",'
             '"is_closed":true,"description":""}]}').encode("utf-8"),
            self.render(),
        )

    def test_rejects_bad_approval_identity_count_and_digest(self):
        for kwargs in (
            {"anonymous_id": 8}, {"count": 1}, {"count": 257},
            {"digest": "0" * 64}, {"digest": "invalid"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(IssueStatusRouteUnavailable):
                self.render(**kwargs)

    def test_rejects_changed_settings_and_anonymous_identity(self):
        self.update("UPDATE settings SET value = '1' WHERE name = 'login_required'")
        with self.assertRaises(IssueStatusRouteUnavailable):
            self.render()
        self.update("UPDATE settings SET value = '0' WHERE name = 'login_required'")
        self.update("UPDATE users SET lastname = 'Changed' WHERE id = 7")
        with self.assertRaises(IssueStatusRouteUnavailable):
            self.render()

    def test_rejects_row_and_order_drift(self):
        self.update("UPDATE issue_statuses SET name = 'Changed' WHERE id = 3")
        with self.assertRaises(IssueStatusRouteUnavailable):
            self.render()
        self.update("UPDATE issue_statuses SET name = 'A & <B>' WHERE id = 3")
        self.update("UPDATE issue_statuses SET position = 1 WHERE id = 4")
        with self.assertRaises(IssueStatusRouteUnavailable):
            self.render()
        self.update("UPDATE issue_statuses SET position = 2 WHERE id = 4")
        self.update("DELETE FROM issue_statuses WHERE id = 4")
        with self.assertRaises(IssueStatusRouteUnavailable):
            self.render()

    def test_wal_change_is_visible_and_stale_approval_is_rejected(self):
        with closing(sqlite3.connect(self.database)) as writer:
            self.assertEqual("wal", writer.execute("PRAGMA journal_mode = wal").fetchone()[0])
            writer.execute("UPDATE issue_statuses SET description = 'WAL change' WHERE id = 4")
            writer.commit()
            with self.assertRaises(IssueStatusRouteUnavailable):
                self.render()

    def test_rejects_oversized_text(self):
        self.update("UPDATE issue_statuses SET description = '" + "x" * 4097 + "' WHERE id = 4")
        with self.assertRaises(IssueStatusRouteUnavailable):
            self.render()

    def test_rejects_nul_text_truncated_by_sqlite_substr(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "UPDATE issue_statuses SET name = ? WHERE id = 3", ("NUL \u0000 text",),
            )
        with self.assertRaises(IssueStatusRouteUnavailable):
            self.render()
