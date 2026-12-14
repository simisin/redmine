# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify exact XML and snapshot rejection for approved public queries."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_queries_xml_route import (  # noqa: E402
    QueriesXmlUnavailable,
    queries_xml,
    queries_xml_digest,
)


class QueriesXmlRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "queries.sqlite3"
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz, old_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER);
                CREATE TABLE queries (id INTEGER PRIMARY KEY, type TEXT, name TEXT,
                    visibility INTEGER, project_id INTEGER);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO users VALUES (8, 'GroupAnonymous', 1, 'Anonymous users');
                INSERT INTO roles VALUES (9, 2);
                INSERT INTO queries VALUES (11, 'IssueQuery', 'A & <B> " Ω', 2, NULL);
            """)

    @staticmethod
    def restore_tz(old_tz):
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    @staticmethod
    def digest(rows):
        fields = [
            "redmine.queries.xml.approval.v1", 7, 9, 8,
            "login_required=0", "rest_api_enabled=1", len(rows), 0, 25,
        ]
        for query_id, name in rows:
            fields.extend((query_id, name, 2, None, True))
        return queries_xml_digest(fields)

    def render(self, rows=((11, 'A & <B> " Ω'),)):
        return queries_xml(
            self.database, expected_anonymous_id=7,
            expected_count=len(rows), expected_digest=self.digest(rows),
        )

    def test_native_empty_and_populated_bytes_without_database_write(self):
        original = self.database.read_bytes()
        expected = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<queries total_count="1" offset="0" limit="25" type="array">'
            '<query><id>11</id><name>A &amp; &lt;B&gt; " Ω</name>'
            '<is_public>true</is_public><project_id/></query></queries>'
        ).encode()
        self.assertEqual(expected, self.render())
        self.assertEqual(original, self.database.read_bytes())
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM queries")
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<queries total_count="0" offset="0" limit="25" type="array"></queries>',
            self.render(()),
        )

    def test_twenty_five_rows_and_changed_snapshot(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM queries")
            db.executemany(
                "INSERT INTO queries VALUES (?, 'IssueQuery', ?, 2, NULL)",
                [(100 + index, f"Q{index:02d}") for index in range(25)],
            )
        rows = tuple((100 + index, f"Q{index:02d}") for index in range(25))
        body = self.render(rows)
        self.assertIn(b'total_count="25"', body)
        self.assertEqual(25, body.count(b"<query>"))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO queries VALUES (999, 'IssueQuery', 'Q25', 2, NULL)")
        with self.assertRaises(QueriesXmlUnavailable):
            self.render(rows)

    def test_private_query_duplicate_principal_and_unsupported_text_reject(self):
        mutations = (
            "UPDATE queries SET visibility = 1 WHERE id = 11",
            "UPDATE queries SET project_id = 1 WHERE id = 11",
            "INSERT INTO queries VALUES (12, 'IssueQuery', 'A & <B> \" Ω', 2, NULL)",
            "UPDATE queries SET name = char(129) WHERE id = 11",
            "INSERT INTO users VALUES (17, 'AnonymousUser', 0, 'Anonymous')",
            "INSERT INTO users VALUES (18, 'GroupAnonymous', 1, 'Anonymous users')",
            "INSERT INTO roles VALUES (19, 2)",
            "UPDATE settings SET value = '1' WHERE name = 'login_required'",
        )
        for statement in mutations:
            with self.subTest(statement=statement):
                original = self.database.read_bytes()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(statement)
                try:
                    with self.assertRaises(QueriesXmlUnavailable):
                        self.render()
                finally:
                    self.database.write_bytes(original)

    def test_bad_approval_and_symlink_reject(self):
        for identifier, count, digest in (
            (0, 1, self.digest(((11, 'A & <B> " Ω'),))),
            (7, 26, self.digest(((11, 'A & <B> " Ω'),))),
            (7, 1, "0" * 64),
        ):
            with self.assertRaises(QueriesXmlUnavailable):
                queries_xml(
                    self.database, expected_anonymous_id=identifier,
                    expected_count=count, expected_digest=digest,
                )
        link = self.database.with_name("link.sqlite3")
        link.symlink_to(self.database)
        with self.assertRaises(QueriesXmlUnavailable):
            queries_xml(
                link, expected_anonymous_id=7, expected_count=1,
                expected_digest=self.digest(((11, 'A & <B> " Ω'),)),
            )


if __name__ == "__main__":
    unittest.main()
