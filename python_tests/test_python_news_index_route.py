# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded project News index renderer."""

import hashlib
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
from python_news_index_route import news_index_json
from python_news_route import NewsRouteUnavailable


class PythonNewsIndexRouteTest(unittest.TestCase):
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
        self.database = Path(self.directory.name) / "news-index.sqlite3"
        self.permissions = "---\n- :view_news\n"
        self.digest = hashlib.sha256(self.permissions.encode()).hexdigest()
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
                "CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, permissions TEXT)"
            )
            db.execute(
                "CREATE TABLE members (id INTEGER PRIMARY KEY, project_id INTEGER, user_id INTEGER)"
            )
            db.execute(
                "CREATE TABLE news (id INTEGER PRIMARY KEY, project_id INTEGER, author_id INTEGER, title TEXT, summary TEXT, description TEXT, created_on TEXT)"
            )
            db.execute("INSERT INTO settings VALUES (1, 'rest_api_enabled', '1')")
            db.execute("INSERT INTO projects VALUES (2, 'Project & <Two>', 1, 1)")
            db.execute("INSERT INTO enabled_modules VALUES (1, 2, 'news')")
            db.execute("INSERT INTO users VALUES (3, 'User', '花子', 'Smith')")
            db.execute("INSERT INTO users VALUES (6, 'AnonymousUser', '', 'Anonymous')")
            db.execute(
                "INSERT INTO users VALUES (13, 'GroupAnonymous', '', 'Anonymous users')"
            )
            db.execute("INSERT INTO roles VALUES (?, 2, ?)", (5, self.permissions))
            db.execute(
                "INSERT INTO news VALUES (7, 2, 3, 'Title & <One>', NULL, 'Body', '2024-01-01 00:00:00')"
            )

    def render(self, **bindings):
        return news_index_json(
            self.database,
            2,
            expected_project_id=bindings.get("project_id", 2),
            expected_anonymous_id=bindings.get("anonymous_id", 6),
            expected_group_id=bindings.get("group_id", 13),
            expected_role_id=bindings.get("role_id", 5),
            expected_role_digest=bindings.get("role_digest", self.digest),
        )

    def update(self, sql, args=()):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(sql, args)

    def test_complete_default_page_and_null_summary_without_writes(self):
        before = self.database.read_bytes()
        body = self.render()
        self.assertEqual(before, self.database.read_bytes())
        page = json.loads(body)
        self.assertEqual(["news", "total_count", "offset", "limit"], list(page))
        self.assertEqual(
            (1, 0, 25), (page["total_count"], page["offset"], page["limit"])
        )
        self.assertIsNone(page["news"][0]["summary"])
        self.assertEqual("花子 Smith", page["news"][0]["author"]["name"])
        self.assertIn(b"\\u0026 \\u003cTwo\\u003e", body)
        self.update("UPDATE news SET summary = ''")
        self.assertEqual("", json.loads(self.render())["news"][0]["summary"])

    def test_membership_role_settings_and_project_races_fail_closed(self):
        changes = (
            ("INSERT INTO members VALUES (1, 2, 6)", "DELETE FROM members"),
            ("INSERT INTO members VALUES (2, 2, 13)", "DELETE FROM members"),
            (
                "UPDATE roles SET permissions = '---\\n- :view_issues\\n'",
                "UPDATE roles SET permissions = ?",
            ),
            ("UPDATE projects SET status = 5", "UPDATE projects SET status = 1"),
            ("UPDATE projects SET is_public = 0", "UPDATE projects SET is_public = 1"),
            (
                "DELETE FROM enabled_modules",
                "INSERT INTO enabled_modules VALUES (1, 2, 'news')",
            ),
        )
        for change, restore in changes:
            with self.subTest(change=change):
                self.update(change)
                with self.assertRaises(NewsRouteUnavailable):
                    self.render()
                self.update(
                    restore, (self.permissions,) if restore.endswith("?") else ()
                )
        self.update("UPDATE news SET project_id = 3")
        self.assertEqual([], json.loads(self.render())["news"])
        self.update("UPDATE news SET project_id = 2")
        for name, value in (
            ("login_required", "1"),
            ("user_format", "lastname_firstname"),
        ):
            with self.subTest(name=name):
                self.update("INSERT INTO settings VALUES (10, ?, ?)", (name, value))
                with self.assertRaises(NewsRouteUnavailable):
                    self.render()
                self.update("DELETE FROM settings WHERE id = 10")

    def test_invalid_binding_ties_and_page_boundary_fail_closed(self):
        for bindings in (
            {"project_id": 3},
            {"group_id": 14},
            {"role_digest": "0" * 64},
        ):
            with (
                self.subTest(bindings=bindings),
                self.assertRaises(NewsRouteUnavailable),
            ):
                self.render(**bindings)
        self.update(
            "INSERT INTO news VALUES (8, 2, 3, 'Other', '', 'Body', '2024-01-01 00:00:00')"
        )
        with self.assertRaisesRegex(NewsRouteUnavailable, "ambiguous"):
            self.render()
        self.update("DELETE FROM news WHERE id = 8")
        for number in range(8, 34):
            self.update(
                "INSERT INTO news VALUES (?, 2, 3, 'Other', '', 'Body', ?)",
                (number, f"2024-01-{number - 6:02d} 00:00:00"),
            )
        page = json.loads(self.render())
        self.assertEqual(27, page["total_count"])
        self.assertEqual(25, len(page["news"]))
        self.update("UPDATE news SET created_on = '2024-01-03 00:00:00' WHERE id = 8")
        with self.assertRaisesRegex(NewsRouteUnavailable, "ambiguous"):
            self.render()

    def test_empty_page_ambiguous_settings_and_unsafe_file(self):
        self.update("DELETE FROM news")
        page = json.loads(self.render())
        self.assertEqual([], page["news"])
        self.assertEqual(0, page["total_count"])
        self.update("INSERT INTO settings VALUES (20, 'rest_api_enabled', '1')")
        with self.assertRaises(NewsRouteUnavailable):
            self.render()
        self.update("DELETE FROM settings WHERE id = 20")
        self.update("DELETE FROM users WHERE id = 13")
        with self.assertRaises(NewsRouteUnavailable):
            self.render()
        self.update(
            "INSERT INTO users VALUES (13, 'GroupAnonymous', '', 'Anonymous users')"
        )
        alias = Path(self.directory.name) / "alias.sqlite3"
        alias.symlink_to(self.database)
        with self.assertRaises(NewsRouteUnavailable):
            news_index_json(
                alias,
                2,
                expected_project_id=2,
                expected_anonymous_id=6,
                expected_group_id=13,
                expected_role_id=5,
                expected_role_digest=self.digest,
            )
