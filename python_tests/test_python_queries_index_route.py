# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the approved public query collection snapshot."""

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_queries_index_route import (  # noqa: E402
    QueriesIndexRouteUnavailable,
    _digest,
    queries_index_json,
)


class QueriesIndexRouteTest(unittest.TestCase):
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
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO users VALUES (8, 'GroupAnonymous', 1, 'Anonymous users');
                INSERT INTO roles VALUES (9, 2);
                INSERT INTO queries VALUES (11, 'IssueQuery', 'A', 2, NULL);
            """)

    @staticmethod
    def restore_tz(old_tz):
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    def digest(self, rows=((11, "A"),)):
        values = ["queries-index-v1", 7, "Anonymous", 0, 9, 8, len(rows), 0, 25,
                  "login_required=0", "rest_api_enabled=1"]
        for query_id, name in rows:
            values.extend((query_id, name, 2, "project:nil"))
        return _digest(tuple(values))

    def render(self, rows=((11, "A"),)):
        return queries_index_json(
            self.database, expected_anonymous_id=7,
            expected_count=len(rows), expected_digest=self.digest(rows),
        )

    def test_exact_bytes_cardinality_and_escaping(self):
        original = self.database.read_bytes()
        self.assertEqual(
            b'{"queries":[{"id":11,"name":"A","is_public":true,'
            b'"project_id":null}],"total_count":1,"offset":0,"limit":25}',
            self.render(),
        )
        self.assertEqual(original, self.database.read_bytes())
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM queries")
        self.assertEqual(
            b'{"queries":[],"total_count":0,"offset":0,"limit":25}',
            self.render(()),
        )
        names = ["A", "B & <> \"", "C 日本語\u2028\u2029"] + [f"Q{i:02d}" for i in range(22)]
        with closing(sqlite3.connect(self.database)) as db, db:
            for index, name in enumerate(names):
                db.execute("INSERT INTO queries VALUES (?, 'IssueQuery', ?, 2, NULL)",
                           (100 + index, name))
        rows = tuple(sorted(((100 + index, name) for index, name in enumerate(names)),
                            key=lambda item: item[1]))
        rendered = self.render(rows)
        self.assertEqual(25, len(json.loads(rendered)["queries"]))
        self.assertIn(b"\\u0026 \\u003c\\u003e", rendered)
        self.assertIn(b"\\u2028\\u2029", rendered)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO queries VALUES (999, 'IssueQuery', 'ZZ', 2, NULL)")
        with self.assertRaisesRegex(QueriesIndexRouteUnavailable, "Query set changed"):
            self.render(rows)

    def test_snapshot_drift_and_unsupported_rows(self):
        mutations = (
            "UPDATE settings SET value = '0' WHERE name = 'rest_api_enabled'",
            "INSERT INTO settings VALUES (2, 'login_required', '1')",
            "UPDATE users SET status = 1 WHERE id = 7",
            "UPDATE users SET lastname = 'Changed' WHERE id = 7",
            "INSERT INTO users VALUES (17, 'AnonymousUser', 1, 'Anonymous')",
            "UPDATE users SET id = 18 WHERE id = 8",
            "UPDATE roles SET id = 19 WHERE id = 9",
            "UPDATE queries SET name = 'B' WHERE id = 11",
            "UPDATE queries SET visibility = 1 WHERE id = 11",
            "UPDATE queries SET project_id = 1 WHERE id = 11",
            "UPDATE queries SET type = 'ProjectQuery' WHERE id = 11",
            "INSERT INTO queries VALUES (12, 'IssueQuery', 'A', 2, NULL)",
        )
        for statement in mutations:
            with self.subTest(statement=statement):
                original = self.database.read_bytes()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(statement)
                try:
                    with self.assertRaises(QueriesIndexRouteUnavailable):
                        self.render()
                finally:
                    self.database.write_bytes(original)

    def test_invalid_approval_and_unsafe_path(self):
        with self.assertRaises(QueriesIndexRouteUnavailable):
            queries_index_json(self.database, expected_anonymous_id=0,
                               expected_count=1, expected_digest=self.digest())
        with self.assertRaises(QueriesIndexRouteUnavailable):
            queries_index_json(self.database, expected_anonymous_id=7,
                               expected_count=26, expected_digest=self.digest())
        link = self.database.with_name("link.sqlite3")
        link.symlink_to(self.database)
        with self.assertRaises(QueriesIndexRouteUnavailable):
            queries_index_json(link, expected_anonymous_id=7,
                               expected_count=1, expected_digest=self.digest())


if __name__ == "__main__":
    unittest.main()
