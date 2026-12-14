# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify bounded project News XML ownership against a real SQLite file."""

from __future__ import annotations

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

from python_project_news_index_xml_route import (  # noqa: E402
    ProjectNewsIndexXmlUnavailable,
    _digest,
    project_news_index_xml,
)

HOST = "redmine.example.test:19443"


class ProjectNewsIndexXmlRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "news.sqlite3"
        self.previous_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript(
                """
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (
                  id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                  lastname TEXT, firstname TEXT
                );
                CREATE TABLE roles (
                  id INTEGER PRIMARY KEY, builtin INTEGER,
                  permissions TEXT, settings TEXT
                );
                CREATE TABLE projects (
                  id INTEGER PRIMARY KEY, name TEXT, status INTEGER,
                  is_public INTEGER, parent_id INTEGER
                );
                CREATE TABLE enabled_modules (
                  id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT
                );
                CREATE TABLE members (
                  id INTEGER PRIMARY KEY, project_id INTEGER, user_id INTEGER
                );
                CREATE TABLE news (
                  id INTEGER PRIMARY KEY, project_id INTEGER, author_id INTEGER,
                  title TEXT, summary TEXT, description TEXT, created_on TEXT
                );
                INSERT INTO settings VALUES (1,'rest_api_enabled','1');
                INSERT INTO users VALUES (2,'User',1,'Smith','John');
                INSERT INTO users VALUES (5,'AnonymousUser',0,'Anonymous','');
                INSERT INTO users VALUES (7,'GroupAnonymous',1,'Anonymous','');
                INSERT INTO roles VALUES (6,2,'permissions',NULL);
                INSERT INTO projects VALUES (1,'Sample',1,1,NULL);
                INSERT INTO enabled_modules VALUES (8,1,'news');
                """
            )
        os.chmod(self.database, 0o600)

    def restore_tz(self):
        if self.previous_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.previous_tz
        time.tzset()

    def insert_news(self, count):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany(
                "INSERT INTO news VALUES (?,?,?,?,?,?,?)",
                [
                    (
                        1000 + number, 1, 2, f"Title {number}", None,
                        f"Description {number}",
                        f"2026-12-14 00:00:{number:02d}",
                    )
                    for number in range(count)
                ],
            )

    def approval(self, count):
        values = [
            "redmine.news.index.xml.approval.v1", 1, HOST, 5, 6, 7,
            "permissions", None, 8, "Sample", count, 0, 25,
        ]
        for number in reversed(range(count)):
            values.extend([
                1000 + number, 2, f"Title {number}", None,
                f"Description {number}",
                f"2026-12-14T00:00:{number:02d}Z",
                "John", "Smith", "John Smith",
            ])
        return _digest(values)

    def render(self, count):
        return project_news_index_xml(
            self.database, project_id=1, expected_digest=self.approval(count),
            expected_host=HOST,
        )

    def test_empty_and_one_row_have_native_xml_shape(self):
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<news total_count="0" offset="0" limit="25" type="array"></news>',
            self.render(0),
        )
        self.insert_news(1)
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<news total_count="1" offset="0" limit="25" type="array">'
            b'<news><id>1000</id><project id="1" name="Sample"/>'
            b'<author id="2" name="John Smith"/><title>Title 0</title>'
            b'<summary/><description>Description 0</description>'
            b'<created_on>2026-12-14T00:00:00Z</created_on></news></news>',
            self.render(1),
        )

    def test_25_rows_and_26th_row_boundary(self):
        self.insert_news(25)
        body = self.render(25)
        self.assertEqual(25, body.count(b"<news><id>"))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "INSERT INTO news VALUES (?,?,?,?,?,?,?)",
                (1025, 1, 2, "Title 25", None, "Description 25",
                 "2026-12-14 00:00:25"),
            )
        with self.assertRaises(ProjectNewsIndexXmlUnavailable):
            self.render(25)

    def test_approval_and_ambiguous_order_fail_closed(self):
        self.insert_news(2)
        with self.assertRaises(ProjectNewsIndexXmlUnavailable):
            project_news_index_xml(
                self.database, project_id=1, expected_digest="0" * 64,
                expected_host=HOST,
            )
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "UPDATE news SET created_on = ? WHERE id = 1001",
                ("2026-12-14 00:00:00",),
            )
        with self.assertRaises(ProjectNewsIndexXmlUnavailable):
            self.render(2)

    def test_oversized_and_unsafe_text_fail_closed(self):
        self.insert_news(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE news SET title = ? WHERE id = 1000", ("a" * 4097,))
        with self.assertRaises(ProjectNewsIndexXmlUnavailable):
            self.render(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE news SET title = ? WHERE id = 1000", ("bad\x01",))
        with self.assertRaises(ProjectNewsIndexXmlUnavailable):
            self.render(1)

    def test_database_hardlink_and_policy_change_fail_closed(self):
        self.insert_news(1)
        link = self.database.with_name("linked.sqlite3")
        os.link(self.database, link)
        with self.assertRaises(ProjectNewsIndexXmlUnavailable):
            self.render(1)
        link.unlink()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO settings VALUES (2,'login_required','1')")
        with self.assertRaises(ProjectNewsIndexXmlUnavailable):
            self.render(1)

    def test_oversized_anonymous_name_fails_closed(self):
        self.insert_news(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE users SET lastname = ? WHERE id = 5", ("x" * 65536,))
        with self.assertRaises(ProjectNewsIndexXmlUnavailable):
            self.render(1)

    def test_oversized_author_type_fails_closed(self):
        self.insert_news(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE users SET type = ? WHERE id = 2", ("X" * 65536,))
        with self.assertRaises(ProjectNewsIndexXmlUnavailable):
            self.render(1)


if __name__ == "__main__":
    unittest.main()
