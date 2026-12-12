# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded anonymous user detail snapshot."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_users_detail_route import (  # noqa: E402
    UsersDetailRouteUnavailable,
    _digest,
    users_detail_json,
)


class UsersDetailRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "users.sqlite3"
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz, old_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT, login TEXT, firstname TEXT, created_on TEXT,
                    updated_on TEXT, last_login_on TEXT, passwd_changed_on TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                    users_visibility TEXT);
                CREATE TABLE members (id INTEGER PRIMARY KEY, user_id INTEGER);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE custom_values (id INTEGER PRIMARY KEY,
                    customized_type TEXT, customized_id INTEGER);
                CREATE TABLE user_preferences (id INTEGER PRIMARY KEY,
                    user_id INTEGER, hide_mail INTEGER);
                CREATE TABLE email_addresses (id INTEGER PRIMARY KEY,
                    user_id INTEGER, address TEXT, is_default INTEGER);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous',
                    '', '', NULL, NULL, NULL, NULL);
                INSERT INTO users VALUES (8, 'GroupAnonymous', 1, 'Anonymous users',
                    '', '', NULL, NULL, NULL, NULL);
                INSERT INTO users VALUES (11, 'User', 1, 'Tester', 'tester',
                    'A & <', '2020-01-01 00:00:00', '2020-02-02 00:00:00',
                    NULL, NULL);
                INSERT INTO roles VALUES (9, 2, 'all');
                INSERT INTO user_preferences VALUES (12, 11, 1);
                INSERT INTO email_addresses VALUES (13, 11, 'private@example.test', 1);
            """)

    @staticmethod
    def restore_tz(old_tz):
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    def digest(self):
        return _digest((
            "users-detail-v1", 7, 9, 8, "all",
            "rest_api_enabled=1", "login_required=0", "gravatar_enabled=0",
            11, "User", 1, "tester", "A & <", "Tester",
            "2020-01-01T00:00:00Z", "2020-02-02T00:00:00Z", "nil", "nil",
            12, 1, 13, "private@example.test", 1,
            "user_custom_fields=0", "target_custom_values=0",
            "anonymous_memberships=0",
        ))

    def render(self):
        return users_detail_json(
            self.database, 11, expected_anonymous_id=7,
            expected_digest=self.digest(),
        )

    def test_exact_bytes_and_database_unchanged(self):
        original = self.database.read_bytes()
        self.assertEqual(
            b'{"user":{"id":11,"login":"tester","firstname":"A \\u0026 \\u003c",'
            b'"lastname":"Tester","created_on":"2020-01-01T00:00:00Z",'
            b'"updated_on":"2020-02-02T00:00:00Z","last_login_on":null,'
            b'"passwd_changed_on":null}}',
            self.render(),
        )
        self.assertEqual(original, self.database.read_bytes())

    def test_authorization_and_output_drifts_refuse(self):
        mutations = (
            "UPDATE settings SET value='0' WHERE name='rest_api_enabled'",
            "INSERT INTO settings VALUES (2, 'login_required', '1')",
            "INSERT INTO settings VALUES (2, 'gravatar_enabled', '1')",
            "UPDATE users SET status=1 WHERE id=7",
            "INSERT INTO users VALUES (17, 'AnonymousUser', 0, 'Anonymous', '', '', NULL, NULL, NULL, NULL)",
            "UPDATE roles SET users_visibility='members_of_visible_projects' WHERE id=9",
            "INSERT INTO members VALUES (1, 7)",
            "UPDATE users SET status=3 WHERE id=11",
            "UPDATE users SET firstname='Changed' WHERE id=11",
            "INSERT INTO custom_fields VALUES (1, 'UserCustomField')",
            "INSERT INTO custom_values VALUES (1, 'User', 11)",
            "UPDATE user_preferences SET hide_mail=0 WHERE id=12",
            "UPDATE email_addresses SET address='changed@example.test' WHERE id=13",
            "UPDATE users SET created_on='2020-01-01 00:00:00.123456' WHERE id=11",
        )
        for statement in mutations:
            with self.subTest(statement=statement):
                original = self.database.read_bytes()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(statement)
                try:
                    with self.assertRaises(UsersDetailRouteUnavailable):
                        self.render()
                finally:
                    self.database.write_bytes(original)

    def test_bad_identity_and_path_refuse(self):
        with self.assertRaises(UsersDetailRouteUnavailable):
            users_detail_json(self.database, 11, expected_anonymous_id=8,
                              expected_digest=self.digest())
        link = self.database.with_name("link.sqlite3")
        link.symlink_to(self.database)
        with self.assertRaises(UsersDetailRouteUnavailable):
            users_detail_json(link, 11, expected_anonymous_id=7,
                              expected_digest=self.digest())


if __name__ == "__main__":
    unittest.main()
