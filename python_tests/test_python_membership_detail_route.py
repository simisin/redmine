# SPDX-License-Identifier: GPL-2.0-or-later
"""Check membership detail snapshot rendering and fail-closed boundaries."""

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
from python_membership_detail_route import (  # noqa: E402
    MembershipDetailRouteUnavailable,
    _digest,
    membership_detail_json,
)


class MembershipDetailRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "membership.sqlite3"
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
                INSERT INTO members VALUES (2, 1, 8);
                INSERT INTO roles VALUES (9, 0, 'Developer');
                INSERT INTO member_roles VALUES (10, 2, 9, NULL);
            """)

    def restore_tz(self):
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()

    def digest(self, *, firstname="A", lastname="Tester", role="Developer"):
        return _digest((
            2, 1, "Project", 1, 1, 8, firstname, lastname, 1,
            10, 9, role, 0, 7, 1, 1, "firstname_lastname",
        ))

    def render(self, digest=None):
        return membership_detail_json(
            self.database, 2, expected_project_id=1, expected_admin_id=7,
            expected_digest=self.digest() if digest is None else digest,
        )

    def test_renders_template_order_and_escapes_without_writes(self):
        original = self.database.read_bytes()
        body = self.render()
        self.assertEqual(
            b'{"membership":{"id":2,"project":{"id":1,"name":"Project"},'
            b'"user":{"id":8,"name":"A Tester"},"roles":[{"id":9,"name":"Developer"}]}}',
            body,
        )
        self.assertEqual(original, self.database.read_bytes())
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE users SET firstname = ? WHERE id = 8", ("日本語 & <>",))
            db.execute("UPDATE roles SET name = ? WHERE id = 9", ("Dev\u2028Role",))
        body = self.render(self.digest(firstname="日本語 & <>", role="Dev\u2028Role"))
        self.assertIn("日本語 \\u0026 \\u003c\\u003e".encode(), body)
        self.assertIn(b"Dev\\u2028Role", body)
        self.assertEqual(9, json.loads(body)["membership"]["roles"][0]["id"])

    def test_eligibility_and_snapshot_changes_fail_closed(self):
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
        )
        original = self.database.read_bytes()
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(mutation)
                with self.assertRaises(MembershipDetailRouteUnavailable):
                    self.render()
                self.database.write_bytes(original)

    def test_invalid_approval_and_unsafe_database_fail_closed(self):
        for digest in ("", "f" * 63, "F" * 64, "f" * 64):
            with self.subTest(digest=digest):
                with self.assertRaises(MembershipDetailRouteUnavailable):
                    self.render(digest)
        with self.assertRaises(MembershipDetailRouteUnavailable):
            membership_detail_json(
                self.database, 0, expected_project_id=1, expected_admin_id=7,
                expected_digest=self.digest(),
            )
        link = Path(self.directory.name) / "link.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(MembershipDetailRouteUnavailable):
            membership_detail_json(
                link, 2, expected_project_id=1, expected_admin_id=7,
                expected_digest=self.digest(),
            )


if __name__ == "__main__":
    unittest.main()
