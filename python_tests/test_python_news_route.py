# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded Python News detail renderer."""

import json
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
from python_news_route import NewsRouteUnavailable, news_detail_json


class PythonNewsRouteTest(unittest.TestCase):
    def setUp(self):
        previous_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        if hasattr(time, "tzset"):
            time.tzset()

        def restore_tz():
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            if hasattr(time, "tzset"):
                time.tzset()

        self.addCleanup(restore_tz)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "news.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT)"
            )
            db.execute(
                "CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, status INTEGER, is_public INTEGER)"
            )
            db.execute(
                "CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT)"
            )
            db.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, firstname TEXT, lastname TEXT)"
            )
            db.execute(
                "CREATE TABLE news (id INTEGER PRIMARY KEY, project_id INTEGER, author_id INTEGER, title TEXT, summary TEXT, description TEXT, created_on TEXT)"
            )
            db.execute("INSERT INTO settings VALUES (1, 'rest_api_enabled', '1')")
            db.execute("INSERT INTO projects VALUES (2, 'Project & <Two>', 1, 1)")
            db.execute("INSERT INTO enabled_modules VALUES (1, 2, 'news')")
            db.execute("INSERT INTO users VALUES (3, 'User', '花子', 'Smith')")
            db.execute(
                "INSERT INTO news VALUES (7, 2, 3, 'Title & <One>  ', 'Summary  ', 'Description', '2024-01-01 00:00:00')"
            )

    def render(self, news_id=7, **bindings):
        return news_detail_json(
            self.database,
            news_id,
            expected_project_id=bindings.get("project_id", 2),
            expected_author_id=bindings.get("author_id", 3),
        )

    def update(self, sql, parameters=()):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(sql, parameters)

    def test_renders_core_json_in_rails_order_and_escaping_without_writes(self):
        before = self.database.read_bytes()
        body = self.render(7)
        self.assertEqual(before, self.database.read_bytes())
        self.assertEqual(
            [
                "id",
                "project",
                "author",
                "title",
                "summary",
                "description",
                "created_on",
            ],
            list(json.loads(body)["news"]),
        )
        self.assertIn(b"\\u0026 \\u003cTwo\\u003e", body)
        self.assertIn(b"\\u2028", body)
        self.assertIn(b"\\u2029", body)
        self.assertEqual("花子 Smith", json.loads(body)["news"]["author"]["name"])
        self.assertEqual("2024-01-01T00:00:00Z", json.loads(body)["news"]["created_on"])

    def test_empty_or_missing_summary_is_omitted_and_whitespace_falls_back(self):
        for summary in (None, ""):
            self.update("UPDATE news SET summary = ?", (summary,))
            self.assertNotIn("summary", json.loads(self.render(7))["news"])
        self.update("UPDATE news SET summary = '   '")
        with self.assertRaises(NewsRouteUnavailable):
            self.render(7)

    def test_settings_are_strict_and_duplicates_fail_closed(self):
        self.assertIn(b'"news":', self.render(7))
        self.update(
            "INSERT INTO settings VALUES (2, 'user_format', 'firstname_lastname')"
        )
        self.assertIn(b'"news":', self.render(7))
        self.update("UPDATE settings SET value = 'lastname_firstname' WHERE id = 2")
        with self.assertRaises(NewsRouteUnavailable):
            self.render(7)
        self.update("UPDATE settings SET value = 'firstname_lastname' WHERE id = 2")
        self.update(
            "INSERT INTO settings VALUES (3, 'user_format', 'firstname_lastname')"
        )
        with self.assertRaises(NewsRouteUnavailable):
            self.render(7)
        self.update("DELETE FROM settings WHERE name = 'user_format'")
        for value in ("0", "2", "broken"):
            self.update(
                "UPDATE settings SET value = ? WHERE name = 'rest_api_enabled'",
                (value,),
            )
            with self.assertRaises(NewsRouteUnavailable):
                self.render(7)
        self.update("UPDATE settings SET value = '1' WHERE name = 'rest_api_enabled'")
        self.update("INSERT INTO settings VALUES (4, 'rest_api_enabled', '1')")
        with self.assertRaises(NewsRouteUnavailable):
            self.render(7)
        self.update("DELETE FROM settings WHERE name = 'rest_api_enabled'")
        with self.assertRaises(NewsRouteUnavailable):
            self.render(7)

    def test_status_module_author_and_missing_rows_fail_closed(self):
        mutations = (
            ("UPDATE projects SET is_public = 0", "UPDATE projects SET is_public = 1"),
            ("UPDATE projects SET status = 5", "UPDATE projects SET status = 1"),
            (
                "DELETE FROM enabled_modules",
                "INSERT INTO enabled_modules VALUES (1, 2, 'news')",
            ),
            (
                "UPDATE users SET type = 'AnonymousUser'",
                "UPDATE users SET type = 'User'",
            ),
            ("UPDATE news SET project_id = 99", "UPDATE news SET project_id = 2"),
            ("UPDATE news SET author_id = 99", "UPDATE news SET author_id = 3"),
        )
        for mutation, restore in mutations:
            with self.subTest(mutation=mutation):
                self.update(mutation)
                with self.assertRaises(NewsRouteUnavailable):
                    self.render(7)
                self.update(restore)
        with self.assertRaises(NewsRouteUnavailable):
            self.render(99)

    def test_preflight_project_and_author_binding_survive_public_reparent(self):
        self.update("INSERT INTO projects VALUES (4, 'Other public project', 1, 1)")
        self.update("INSERT INTO enabled_modules VALUES (2, 4, 'news')")
        self.update("INSERT INTO users VALUES (5, 'User', 'Other', 'Author')")
        self.update("UPDATE news SET project_id = 4")
        with self.assertRaisesRegex(NewsRouteUnavailable, "binding changed"):
            self.render()
        self.update("UPDATE news SET project_id = 2, author_id = 5")
        with self.assertRaisesRegex(NewsRouteUnavailable, "binding changed"):
            self.render()
        for bindings in ({"project_id": 0}, {"author_id": 2**63}):
            with (
                self.subTest(bindings=bindings),
                self.assertRaises(NewsRouteUnavailable),
            ):
                self.render(**bindings)

    def test_unsafe_file_timestamp_and_oversized_data_fail_closed(self):
        alias = Path(self.directory.name) / "alias.sqlite3"
        alias.symlink_to(self.database)
        with self.assertRaises(NewsRouteUnavailable):
            news_detail_json(alias, 7, expected_project_id=2, expected_author_id=3)
        self.update("UPDATE news SET created_on = 'invalid'")
        with self.assertRaises(NewsRouteUnavailable):
            self.render(7)
        self.update("UPDATE news SET created_on = '2024-01-01 00:00:00'")
        self.update("UPDATE news SET description = ?", ("x" * 50000,))
        with self.assertRaises(NewsRouteUnavailable):
            self.render(7)

    def test_fifo_replacement_and_unavailable_wal_sidecars_fail_closed(self):
        replacement = Path(self.directory.name) / "replacement.sqlite3"
        replacement.write_bytes(self.database.read_bytes())
        self.database.unlink()
        os.mkfifo(self.database)
        with self.assertRaises(NewsRouteUnavailable):
            self.render(7)
        self.database.unlink()
        replacement.replace(self.database)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA journal_mode = WAL")
        with self.assertRaises(NewsRouteUnavailable):
            self.render(7)


if __name__ == "__main__":
    unittest.main()
