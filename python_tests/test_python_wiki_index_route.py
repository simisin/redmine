# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded wiki index snapshot and stale approval tests."""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_wiki_index_route import (
    WikiIndexRouteUnavailable, _digest, wiki_index_json,
    wiki_private_index_json,
)


class WikiIndexRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "wiki.sqlite3"
        self.old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE settings (name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER, type TEXT, lastname TEXT, status INTEGER);
                CREATE TABLE roles (id INTEGER, builtin INTEGER, permissions TEXT);
                CREATE TABLE members (id INTEGER, user_id INTEGER);
                CREATE TABLE projects (id INTEGER, identifier TEXT, name TEXT,
                    status INTEGER, is_public INTEGER, parent_id INTEGER,
                    inherit_members INTEGER);
                CREATE TABLE wikis (id INTEGER, project_id INTEGER);
                CREATE TABLE enabled_modules (id INTEGER, project_id INTEGER, name TEXT);
                CREATE TABLE wiki_pages (id INTEGER, wiki_id INTEGER, title TEXT,
                    parent_id INTEGER, created_on TEXT);
                CREATE TABLE wiki_contents (id INTEGER, page_id INTEGER,
                    version INTEGER, updated_on TEXT);
                INSERT INTO settings VALUES ('rest_api_enabled', '1');
                INSERT INTO settings VALUES ('login_required', '0');
                INSERT INTO users VALUES (7, 'AnonymousUser', 'Anonymous', 0);
                INSERT INTO users VALUES (8, 'GroupAnonymous', 'Anonymous users', 0);
                INSERT INTO roles VALUES (9, 2, '--- []\n');
                INSERT INTO projects VALUES (1, 'ecookbook', 'A & < 海', 1, 1, NULL, 0);
                INSERT INTO wikis VALUES (2, 1);
                INSERT INTO enabled_modules VALUES (3, 1, 'wiki');
                INSERT INTO wiki_pages VALUES (10, 2, 'Start', NULL,
                    '2020-01-01 00:00:00');
                INSERT INTO wiki_contents VALUES (20, 10, 1,
                    '2020-01-02 00:00:00');
            """)
        self.values = [
            "wiki-index-v1", 7, 9, 8, "--- []\n", "rest_api_enabled=1",
            "login_required=0", 1, "ecookbook", "A & < 海", 1, 1, 0,
            2, "wiki_module=1", 1, 10,
            10, 2, "Start", None, None, 20, 1,
            "2020-01-01T00:00:00Z", "2020-01-02T00:00:00Z",
            "anonymous_memberships=0", "group_anonymous_memberships=0",
        ]

    def restore_tz(self):
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()

    def render(self):
        return wiki_index_json(
            self.path, project_identifier="ecookbook", expected_project_id=1,
            expected_wiki_id=2, expected_ids=(10,), expected_count=1,
            expected_digest=_digest(self.values),
        )

    def test_exact_page_and_stale_state(self):
        body = self.render()
        self.assertEqual(
            {"wiki_pages": [{"title": "Start", "version": 1,
                             "project": {"id": 1, "name": "A & < 海"},
                             "created_on": "2020-01-01T00:00:00Z",
                             "updated_on": "2020-01-02T00:00:00Z"}]},
            json.loads(body),
        )
        self.assertIn(b"\\u0026", body)
        original = Path(self.directory.name) / "original.sqlite3"
        shutil.copyfile(self.path, original)
        for sql in (
            "UPDATE projects SET is_public=0 WHERE id=1",
            "UPDATE roles SET permissions='--- []' WHERE id=9",
            "UPDATE wiki_pages SET title='Changed' WHERE id=10",
            "UPDATE wiki_contents SET version=2 WHERE page_id=10",
            "INSERT INTO wiki_pages VALUES (11, 2, 'Extra', NULL, '2020-01-01 00:00:00')",
            "INSERT INTO members VALUES (1, 7)",
        ):
            with self.subTest(sql=sql):
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute(sql)
                with self.assertRaises(WikiIndexRouteUnavailable):
                    self.render()
                shutil.copyfile(original, self.path)

    def test_oversized_bytes_and_bad_approval(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE wiki_pages SET title=? WHERE id=10", ("海" * 1366,))
        with self.assertRaises(WikiIndexRouteUnavailable):
            self.render()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE wiki_pages SET title='Start' WHERE id=10")
            db.execute("UPDATE roles SET permissions=? WHERE id=9", ("海" * 5462,))
        with self.assertRaises(WikiIndexRouteUnavailable):
            self.render()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE roles SET permissions='--- []' || char(10) WHERE id=9")
            db.execute("UPDATE wiki_contents SET updated_on='invalid' WHERE id=20")
        with self.assertRaises(WikiIndexRouteUnavailable):
            self.render()
        with self.assertRaises(WikiIndexRouteUnavailable):
            wiki_index_json(
                self.path, project_identifier="ecookbook", expected_project_id=1,
                expected_wiki_id=2, expected_ids=(10, 10), expected_count=2,
                expected_digest="a" * 64,
            )

    def test_empty_database_datetime_matches_rails_nil(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE wiki_pages SET created_on='' WHERE id=10")
            db.execute("UPDATE wiki_contents SET updated_on='' WHERE id=20")
        self.values[self.values.index("2020-01-01T00:00:00Z")] = None
        self.values[self.values.index("2020-01-02T00:00:00Z")] = None
        result = json.loads(self.render())
        self.assertIsNone(result["wiki_pages"][0]["created_on"])
        self.assertIsNone(result["wiki_pages"][0]["updated_on"])

    def private_render(self):
        return wiki_private_index_json(
            self.path, project_identifier="ecookbook", expected_admin_id=1,
            expected_project_id=1, expected_wiki_id=2, expected_ids=(10,),
            expected_count=1, expected_digest=_digest(self.private_values),
        )

    def test_private_admin_snapshot_and_state_changes(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE users ADD COLUMN admin INTEGER DEFAULT 0")
            db.execute("INSERT INTO users VALUES (1, 'User', 'Admin', 1, 1)")
            db.execute("UPDATE projects SET is_public=0 WHERE id=1")
        self.private_values = [
            "wiki-private-index-v1", 1, "User", 1, 1, "rest_api_enabled=1",
            "login_required=0", 1, "ecookbook", "A & < 海", 1, 0, 0,
            2, "wiki_module=1", 1, 10, 10, 2, "Start", None, None,
            20, 1, "2020-01-01T00:00:00Z", "2020-01-02T00:00:00Z",
            "plugins=0",
        ]
        self.assertEqual("Start", json.loads(self.private_render())["wiki_pages"][0]["title"])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE settings SET value='1' WHERE name='login_required'")
        self.private_values[self.private_values.index("login_required=0")] = "login_required=1"
        self.assertEqual("Start", json.loads(self.private_render())["wiki_pages"][0]["title"])
        original = Path(self.directory.name) / "private-original.sqlite3"
        shutil.copyfile(self.path, original)
        for sql in (
            "UPDATE users SET admin=0 WHERE id=1",
            "UPDATE users SET status=2 WHERE id=1",
            "UPDATE users SET type='AnonymousUser' WHERE id=1",
            "UPDATE projects SET is_public=1 WHERE id=1",
            "UPDATE projects SET status=5 WHERE id=1",
            "DELETE FROM enabled_modules WHERE project_id=1",
            "UPDATE wiki_pages SET title='Changed' WHERE id=10",
            "INSERT INTO wiki_pages VALUES (11, 2, 'Extra', NULL, '2020-01-01 00:00:00')",
            "UPDATE wiki_contents SET version=2 WHERE id=20",
        ):
            with self.subTest(sql=sql):
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute(sql)
                with self.assertRaises(WikiIndexRouteUnavailable):
                    self.private_render()
                shutil.copyfile(original, self.path)


if __name__ == "__main__":
    unittest.main()
