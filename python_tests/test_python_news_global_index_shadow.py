# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the bounded global News shadow against an independent Rails oracle."""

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
from python_news_global_index_shadow import (
    NewsGlobalIndexShadowUnavailable,
    news_global_index_shadow_json,
)


class PythonNewsGlobalIndexShadowTest(unittest.TestCase):
    def setUp(self):
        previous_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        if hasattr(time, "tzset"):
            time.tzset()

        def restore_timezone():
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            if hasattr(time, "tzset"):
                time.tzset()

        self.addCleanup(restore_timezone)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "news.sqlite3"
        self.permissions = "---\n- :view_news\n"
        self.digest = hashlib.sha256(self.permissions.encode()).hexdigest()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, status INTEGER, is_public INTEGER, parent_id INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, firstname TEXT, lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, permissions TEXT, settings TEXT);
                CREATE TABLE members (id INTEGER PRIMARY KEY, project_id INTEGER, user_id INTEGER);
                CREATE TABLE news (id INTEGER PRIMARY KEY, project_id INTEGER, author_id INTEGER, comments_count INTEGER,
                                   title TEXT, summary TEXT, description TEXT, created_on TEXT);
                CREATE TABLE attachments (id INTEGER PRIMARY KEY, container_type TEXT, container_id INTEGER);
                CREATE TABLE comments (id INTEGER PRIMARY KEY, commented_type TEXT, commented_id INTEGER);
            """)
            db.execute("INSERT INTO settings VALUES (1, 'rest_api_enabled', '1')")
            db.execute("INSERT INTO settings VALUES (2, 'login_required', '0')")
            db.execute("INSERT INTO settings VALUES (3, 'user_format', 'firstname_lastname')")
            db.execute("INSERT INTO projects VALUES (2, 'Project', 1, 1, NULL)")
            db.execute("INSERT INTO enabled_modules VALUES (1, 2, 'news')")
            db.execute("INSERT INTO users VALUES (3, 'User', 1, 'Hanako', 'Smith')")
            db.execute("INSERT INTO users VALUES (6, 'AnonymousUser', 0, '', 'Anonymous')")
            db.execute("INSERT INTO users VALUES (13, 'GroupAnonymous', 0, '', 'Anonymous users')")
            db.execute("INSERT INTO roles VALUES (?, 2, ?, NULL)", (5, self.permissions))
            db.execute("INSERT INTO news VALUES (7, 2, 3, 0, 'First', NULL, 'Body', '2026-12-12 00:00:00')")
        self.first = {
            "id": 7,
            "project": {"id": 2, "name": "Project"},
            "author": {"id": 3, "name": "Hanako Smith"},
            "title": "First", "summary": None, "description": "Body",
            "created_on": "2026-12-12T00:00:00Z",
        }

    @staticmethod
    def oracle(items):
        return json.dumps(
            {"news": items, "total_count": len(items), "offset": 0, "limit": 25},
            ensure_ascii=False, separators=(",", ":"),
        ).encode()

    def update(self, sql, arguments=()):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(sql, arguments)

    def compare(self, body=None, **changes):
        options = {
            "expected_anonymous_id": 6,
            "expected_group_id": 13,
            "expected_role_id": 5,
            "expected_role_digest": self.digest,
            "adapter_name": "SQLite",
            "canonical_request": True,
            "plugins_empty": True,
            "rails_view_news": True,
        }
        options.update(changes)
        return news_global_index_shadow_json(
            self.database, self.oracle([self.first]) if body is None else body,
            **options,
        )

    def test_zero_one_and_25_rows_match_without_database_writes(self):
        before = self.database.read_bytes()
        self.assertEqual(self.oracle([self.first]), self.compare())
        self.assertEqual(before, self.database.read_bytes())

        self.update("DELETE FROM news")
        empty = self.oracle([])
        self.assertEqual(empty, self.compare(empty))

        rows = []
        items = []
        for number in range(1, 26):
            identifier = 100 + number
            rows.append((identifier, 2, 3, 0, f"Title {number}", "", "Body", f"2026-12-{number:02d} 00:00:00"))
            items.insert(0, {
                "id": identifier, "project": {"id": 2, "name": "Project"},
                "author": {"id": 3, "name": "Hanako Smith"},
                "title": f"Title {number}", "summary": "", "description": "Body",
                "created_on": f"2026-12-{number:02d}T00:00:00Z",
            })
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany("INSERT INTO news VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        full = self.oracle(items)
        before = self.database.read_bytes()
        self.assertEqual(full, self.compare(full))
        self.assertEqual(before, self.database.read_bytes())
        self.update(
            "INSERT INTO news VALUES (200, 2, 3, 0, 'Extra', '', 'Body', '2026-12-26 00:00:00')"
        )
        with self.assertRaisesRegex(NewsGlobalIndexShadowUnavailable, "count"):
            self.compare(full)

    def test_multiple_projects_comments_attachments_and_ambiguous_order_fail_closed(self):
        self.update("INSERT INTO projects VALUES (4, 'Other', 0, 0, NULL)")
        self.update("INSERT INTO news VALUES (8, 4, 3, 0, 'Private', '', 'Body', '2026-12-13 00:00:00')")
        other = {**self.first, "id": 8, "project": {"id": 4, "name": "Other"},
                 "title": "Private", "summary": "", "created_on": "2026-12-13T00:00:00Z"}
        with self.assertRaisesRegex(NewsGlobalIndexShadowUnavailable, "Multiple News projects"):
            self.compare(self.oracle([other, self.first]))
        self.update("DELETE FROM news WHERE id = 8")
        self.update("INSERT INTO attachments VALUES (1, 'News', 7)")
        with self.assertRaisesRegex(NewsGlobalIndexShadowUnavailable, "attachments or comments"):
            self.compare()
        self.update("DELETE FROM attachments")
        self.update("INSERT INTO comments VALUES (1, 'News', 7)")
        with self.assertRaisesRegex(NewsGlobalIndexShadowUnavailable, "attachments or comments"):
            self.compare()
        self.update("DELETE FROM comments")
        self.update("UPDATE news SET comments_count = 1")
        with self.assertRaisesRegex(NewsGlobalIndexShadowUnavailable, "row shape"):
            self.compare()
        self.update("UPDATE news SET comments_count = 0")
        self.update("INSERT INTO news VALUES (8, 2, 3, 0, 'Second', '', 'Body', '2026-12-12 00:00:00')")
        second = {**self.first, "id": 8, "title": "Second", "summary": ""}
        with self.assertRaisesRegex(NewsGlobalIndexShadowUnavailable, "ambiguous"):
            self.compare(self.oracle([self.first, second]))

    def test_permission_policy_and_oracle_drift_fail_closed(self):
        for options in (
            {"adapter_name": "PostgreSQL"}, {"canonical_request": False},
            {"plugins_empty": False}, {"expected_anonymous_id": 7},
            {"rails_view_news": False},
            {"expected_group_id": 14}, {"expected_role_digest": "0" * 64},
        ):
            with self.subTest(options=options), self.assertRaises(NewsGlobalIndexShadowUnavailable):
                self.compare(**options)
        for changed, restore in (
            ("UPDATE roles SET permissions = '---'", "UPDATE roles SET permissions = ?"),
            ("INSERT INTO members VALUES (1, 2, 6)", "DELETE FROM members"),
            ("UPDATE settings SET value = '1' WHERE name = 'login_required'", "UPDATE settings SET value = '0' WHERE name = 'login_required'"),
            ("UPDATE projects SET is_public = 0", "UPDATE projects SET is_public = 1"),
            ("UPDATE news SET title = 'Changed'", "UPDATE news SET title = 'First'"),
        ):
            with self.subTest(changed=changed):
                self.update(changed)
                with self.assertRaises(NewsGlobalIndexShadowUnavailable):
                    self.compare()
                self.update(restore, (self.permissions,) if restore.endswith("?") else ())
        for body in (
            b'{"news":[],"news":[],"total_count":0,"offset":0,"limit":25}',
            b'{"news":[],"total_count":0,"offset":0,"limit":25}',
            b'{"news":[{"id":7}],"total_count":1,"offset":1,"limit":25}',
            self.oracle([self.first]).replace(b'"First"', b'"Changed"'),
        ):
            with self.subTest(body=body[:40]), self.assertRaises(NewsGlobalIndexShadowUnavailable):
                self.compare(body)

    def test_text_type_size_and_database_path_fail_closed(self):
        self.update("UPDATE news SET title = 10")
        with self.assertRaises(NewsGlobalIndexShadowUnavailable):
            self.compare()
        self.update("UPDATE news SET title = 'First'")
        self.update("UPDATE news SET title = ?", ("x" * 10_000,))
        with self.assertRaises(NewsGlobalIndexShadowUnavailable):
            self.compare()
        alias = self.database.parent / "alias.sqlite3"
        alias.symlink_to(self.database)
        with self.assertRaises(NewsGlobalIndexShadowUnavailable):
            news_global_index_shadow_json(
                alias, self.oracle([self.first]), expected_anonymous_id=6,
                expected_group_id=13, expected_role_id=5,
                expected_role_digest=self.digest, adapter_name="SQLite",
                canonical_request=True, plugins_empty=True,
                rails_view_news=True,
            )

    def test_certified_snapshot_binds_order_project_role_and_rendered_values(self):
        from python_news_global_index_shadow import _digest, news_global_index_certified_json

        values = [
            "global-news-index-v1", 6, 13, 5, self.permissions, None,
            1, 0, 25, 2, "Project", 1,
            7, 2, 3, "Hanako Smith", "First", None, "Body",
            "2026-12-12T00:00:00Z", 0,
        ]
        approval = {
            "expected_ids": (7,), "expected_count": 1,
            "expected_project_id": 2, "expected_anonymous_id": 6,
            "expected_group_id": 13, "expected_role_id": 5,
            "expected_role_digest": self.digest,
            "expected_digest": _digest(values),
        }
        before = self.database.read_bytes()
        self.assertEqual(
            self.oracle([self.first]),
            news_global_index_certified_json(self.database, **approval),
        )
        self.assertEqual(before, self.database.read_bytes())
        for change in (
            {"expected_ids": (8,)}, {"expected_count": 2},
            {"expected_ids": ([],)},
            {"expected_ids": (7, 7), "expected_count": 2},
            {"expected_project_id": 3}, {"expected_role_digest": "0" * 64},
            {"expected_digest": "0" * 64},
        ):
            with self.subTest(change=change), self.assertRaises(NewsGlobalIndexShadowUnavailable):
                news_global_index_certified_json(self.database, **{**approval, **change})
        self.update("UPDATE news SET title = 'After approval'")
        with self.assertRaisesRegex(NewsGlobalIndexShadowUnavailable, "approval changed"):
            news_global_index_certified_json(self.database, **approval)


if __name__ == "__main__":
    unittest.main()
