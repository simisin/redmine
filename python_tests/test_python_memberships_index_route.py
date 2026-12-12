# SPDX-License-Identifier: GPL-2.0-or-later
"""Check membership collection snapshot rendering and fail-closed boundaries."""

import json
import itertools
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_memberships_index_route import (  # noqa: E402
    MembershipsIndexRouteUnavailable,
    _digest,
    memberships_index_json,
)


class MembershipsIndexRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "memberships.sqlite3"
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
                CREATE TABLE members (id INTEGER PRIMARY KEY, project_id INTEGER, user_id INTEGER);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, name TEXT);
                CREATE TABLE member_roles (id INTEGER PRIMARY KEY, member_id INTEGER,
                    role_id INTEGER, inherited_from INTEGER);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO settings VALUES (2, 'user_format', 'firstname_lastname');
                INSERT INTO users VALUES (7, 'User', 1, 1, 'Redmine', 'Admin');
                INSERT INTO users VALUES (8, 'User', 1, 0, 'A', 'Tester');
                INSERT INTO projects VALUES (1, 'Project', 1, 1);
                INSERT INTO roles VALUES (9, 0, 'Developer');
                INSERT INTO members VALUES (2, 1, 8);
                INSERT INTO member_roles VALUES (10, 2, 9, NULL);
            """)

    def restore_tz(self):
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()

    def digest(self, count=1, rows=((2, 8, "A", "Tester", 10),), project="Project"):
        values = [
            "memberships-index-v1", 1, project, 1, 1, 7, 1, 1,
            "firstname_lastname", count, 0, 25, min(count, 25),
        ]
        for member_id, user_id, firstname, lastname, member_role_id in rows[:25]:
            values.extend((member_id, user_id, firstname, lastname, 1,
                           member_role_id, 9, "Developer", 0))
        return _digest(tuple(values))

    def render(self, digest=None):
        return memberships_index_json(
            self.database, 1, expected_admin_id=7,
            expected_digest=self.digest() if digest is None else digest,
        )

    def test_default_page_bytes_escaping_and_read_only(self):
        original = self.database.read_bytes()
        body = self.render()
        self.assertEqual(
            b'{"memberships":[{"id":2,"project":{"id":1,"name":"Project"},'
            b'"user":{"id":8,"name":"A Tester"},"roles":[{"id":9,'
            b'"name":"Developer"}]}],"total_count":1,"offset":0,"limit":25}',
            body,
        )
        self.assertEqual(original, self.database.read_bytes())
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE users SET firstname = ? WHERE id = 8", ("日本語 & <>",))
        body = self.render(self.digest(rows=((2, 8, "日本語 & <>", "Tester", 10),)))
        self.assertIn("日本語 \\u0026 \\u003c\\u003e".encode(), body)

    def test_empty_and_26_row_first_page(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM member_roles")
            db.execute("DELETE FROM members")
        self.assertEqual(
            b'{"memberships":[],"total_count":0,"offset":0,"limit":25}',
            self.render(self.digest(count=0, rows=())),
        )
        rows = []
        with closing(sqlite3.connect(self.database)) as db, db:
            for i in range(26):
                user_id = 100 + i
                member_id = 200 + i
                member_role_id = 300 + i
                db.execute("INSERT INTO users VALUES (?, 'User', 1, 0, 'A', 'Tester')", (user_id,))
                db.execute("INSERT INTO members VALUES (?, 1, ?)", (member_id, user_id))
                db.execute("INSERT INTO member_roles VALUES (?, ?, 9, NULL)", (member_role_id, member_id))
                rows.append((member_id, user_id, "A", "Tester", member_role_id))
        body = self.render(self.digest(count=26, rows=tuple(rows)))
        parsed = json.loads(body)
        self.assertEqual(26, parsed["total_count"])
        self.assertEqual(25, parsed["limit"])
        self.assertEqual(0, parsed["offset"])
        self.assertEqual(list(range(200, 225)), [row["id"] for row in parsed["memberships"]])

    def test_changed_state_and_unsupported_shapes_fall_back(self):
        mutations = (
            "UPDATE settings SET value = '0' WHERE name = 'rest_api_enabled'",
            "UPDATE settings SET value = 'lastname_firstname' WHERE name = 'user_format'",
            "UPDATE users SET admin = 0 WHERE id = 7",
            "UPDATE users SET status = 3 WHERE id = 8",
            "UPDATE users SET type = 'Group' WHERE id = 8",
            "UPDATE projects SET status = 5 WHERE id = 1",
            "UPDATE projects SET is_public = 0 WHERE id = 1",
            "UPDATE projects SET name = 'Changed' WHERE id = 1",
            "UPDATE members SET project_id = 3 WHERE id = 2",
            "UPDATE members SET user_id = 7 WHERE id = 2",
            "UPDATE roles SET name = 'Changed' WHERE id = 9",
            "UPDATE roles SET builtin = 1 WHERE id = 9",
            "UPDATE member_roles SET inherited_from = 3 WHERE id = 10",
            "UPDATE member_roles SET role_id = 3 WHERE id = 10",
            "INSERT INTO member_roles VALUES (11, 2, 9, NULL)",
            "DELETE FROM member_roles WHERE id = 10",
            "INSERT INTO members VALUES (3, 1, 7)",
        )
        original = self.database.read_bytes()
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(mutation)
                with self.assertRaises(MembershipsIndexRouteUnavailable):
                    self.render()
                self.database.write_bytes(original)

    def test_invalid_approval_and_database_fall_back(self):
        for digest in ("", "f" * 63, "F" * 64, "f" * 64):
            with self.subTest(digest=digest):
                with self.assertRaises(MembershipsIndexRouteUnavailable):
                    self.render(digest)
        with self.assertRaises(MembershipsIndexRouteUnavailable):
            memberships_index_json(
                self.database, 0, expected_admin_id=7, expected_digest=self.digest(),
            )
        link = Path(self.directory.name) / "link.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(MembershipsIndexRouteUnavailable):
            memberships_index_json(
                link, 1, expected_admin_id=7, expected_digest=self.digest(),
            )
        self.database.write_bytes(b"not a SQLite database")
        with self.assertRaises(MembershipsIndexRouteUnavailable):
            self.render()

    def test_oversized_count_and_deadline_fall_back(self):
        original = self.database.read_bytes()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany(
                "INSERT INTO members VALUES (?, 1, 8)",
                ((i,) for i in range(3, 1004)),
            )
        with self.assertRaises(MembershipsIndexRouteUnavailable):
            self.render()
        self.database.write_bytes(original)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany(
                "INSERT INTO members VALUES (?, 1, 8)",
                ((i,) for i in range(3, 1003)),
            )
        with patch("python_memberships_index_route.time.monotonic", side_effect=itertools.count()):
            with self.assertRaises(MembershipsIndexRouteUnavailable):
                self.render()


if __name__ == "__main__":
    unittest.main()
