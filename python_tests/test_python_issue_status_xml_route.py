# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify the bounded XML renderer and fail-closed snapshot checks."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_issue_status_xml_route import (  # noqa: E402
    IssueStatusXmlUnavailable,
    _digest,
    _valid_text,
    issue_status_xml,
)


class IssueStatusXmlRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "statuses.sqlite3"
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz, old_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT);
                CREATE TABLE issue_statuses (id INTEGER PRIMARY KEY, position INTEGER,
                    name TEXT, is_closed INTEGER, description TEXT);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO issue_statuses VALUES (3, 1, 'A & <B> "', 0, NULL);
                INSERT INTO issue_statuses VALUES (4, 2, '日本語', 1, 'A > B');
            """)
        self.digest = _digest((
            "issue-status-xml-v1", 7, "login_required=0", "rest_api_enabled=1", 2,
            3, 1, 'A & <B> "', 0, None, 4, 2, "日本語", 1, "A > B",
        ))

    @staticmethod
    def restore_tz(old_tz):
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    def render(self, digest=None):
        return issue_status_xml(
            self.database, expected_anonymous_id=7,
            expected_digest=self.digest if digest is None else digest,
        )

    def test_exact_xml_declaration_order_empty_element_and_escape(self):
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?><issue_statuses type="array">'
            b'<issue_status><id>3</id><name>A &amp; &lt;B&gt; "</name>'
            b'<is_closed>false</is_closed><description/></issue_status>'
            b'<issue_status><id>4</id><name>\xe6\x97\xa5\xe6\x9c\xac\xe8\xaa\x9e</name>'
            b'<is_closed>true</is_closed><description>A &gt; B</description></issue_status>'
            b'</issue_statuses>',
            self.render(),
        )

    def test_empty_status_list_matches_builder_shape(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM issue_statuses")
        self.digest = _digest((
            "issue-status-xml-v1", 7, "login_required=0", "rest_api_enabled=1", 0,
        ))
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?><issue_statuses type="array"></issue_statuses>',
            self.render(),
        )

    def test_empty_description_uses_explicit_open_and_close_tags(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE issue_statuses SET description = '' WHERE id = 3")
        self.digest = _digest((
            "issue-status-xml-v1", 7, "login_required=0", "rest_api_enabled=1", 2,
            3, 1, 'A & <B> "', 0, "", 4, 2, "日本語", 1, "A > B",
        ))
        self.assertIn(b"<description></description>", self.render())

    def test_c1_text_is_rejected_before_digest_comparison(self):
        with self.assertRaises(IssueStatusXmlUnavailable):
            _valid_text("legacy \u0080", required=True)

    def test_stale_or_unsafe_state_is_refused(self):
        with self.assertRaises(IssueStatusXmlUnavailable):
            self.render("0" * 64)
        for sql in (
            "UPDATE settings SET value = '1' WHERE name = 'login_required'",
            "UPDATE users SET status = 1 WHERE id = 7",
            "UPDATE issue_statuses SET name = 'changed' WHERE id = 3",
            "UPDATE issue_statuses SET name = char(1) WHERE id = 3",
            "UPDATE issue_statuses SET position = 1 WHERE id = 4",
        ):
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute(sql)
            with self.assertRaises(IssueStatusXmlUnavailable, msg=sql):
                self.render()
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute("UPDATE settings SET value = '0' WHERE name = 'login_required'")
                db.execute("UPDATE users SET status = 0 WHERE id = 7")
                db.execute("UPDATE issue_statuses SET name = 'A & <B> \"' WHERE id = 3")
                db.execute("UPDATE issue_statuses SET position = 2 WHERE id = 4")

    def test_wal_snapshot_requires_live_owned_sidecars(self):
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual("wal", db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
            db.execute("UPDATE issue_statuses SET name = name WHERE id = 3")
            db.commit()
            self.assertTrue(Path(f"{self.database}-wal").exists())
            self.assertTrue(Path(f"{self.database}-shm").exists())
            self.assertIn(b"<issue_statuses type=", self.render())
        with self.assertRaises(IssueStatusXmlUnavailable):
            self.render()


if __name__ == "__main__":
    unittest.main()
