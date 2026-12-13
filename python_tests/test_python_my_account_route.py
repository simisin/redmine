# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded OAuth account snapshot."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_my_account_route import (  # noqa: E402
    MyAccountRouteUnavailable,
    _digest,
    my_account_json,
)


class MyAccountRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "account.sqlite3"
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz, old_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    admin INTEGER, login TEXT, firstname TEXT, lastname TEXT,
                    created_on TEXT, last_login_on TEXT);
                CREATE TABLE user_preferences (id INTEGER PRIMARY KEY, user_id INTEGER);
                CREATE TABLE email_addresses (id INTEGER PRIMARY KEY, user_id INTEGER,
                    address TEXT, is_default INTEGER);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE custom_values (id INTEGER PRIMARY KEY,
                    customized_type TEXT, customized_id INTEGER);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (11, 'User', 1, 0, 'tester', 'A & <',
                    '海', '2020-01-01 00:00:00', NULL);
                INSERT INTO user_preferences VALUES (12, 11);
                INSERT INTO email_addresses VALUES (13, 11, 'private@example.test', 1);
            """)
        self.digest = _digest((
            "my-account-oauth-v1", 11, "User", 1, 0, "tester", "A & <", "海",
            12, 13, "private@example.test", "2020-01-01T00:00:00Z", "nil",
            "rest_api_enabled=1", "user_custom_fields=0", "target_custom_values=0",
        ))

    @staticmethod
    def restore_tz(old_tz):
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    def render(self):
        return my_account_json(
            self.database, expected_user_id=11, expected_digest=self.digest,
        )

    def test_exact_oauth_body_has_no_api_key(self):
        body = self.render()
        self.assertEqual(
            b'{"user":{"id":11,"login":"tester","admin":false,'
            b'"firstname":"A \\u0026 \\u003c","lastname":"\xe6\xb5\xb7",'
            b'"mail":"private@example.test","created_on":"2020-01-01T00:00:00Z",'
            b'"last_login_on":null}}',
            body,
        )
        self.assertNotIn(b"api_key", body)

    def test_rejects_stale_approval_and_policy_changes(self):
        with self.assertRaises(MyAccountRouteUnavailable):
            my_account_json(self.database, expected_user_id=11, expected_digest="a" * 64)
        for sql in (
            "UPDATE users SET admin = 1 WHERE id = 11",
            "UPDATE users SET status = 3 WHERE id = 11",
            "UPDATE email_addresses SET address = 'changed@example.test' WHERE id = 13",
            "INSERT INTO custom_fields VALUES (14, 'UserCustomField')",
            "INSERT INTO custom_values VALUES (15, 'Principal', 11)",
            "INSERT INTO user_preferences VALUES (16, 11)",
            "INSERT INTO email_addresses VALUES (17, 11, 'other@example.test', 1)",
            "UPDATE settings SET value = '0' WHERE id = 1",
        ):
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute(sql)
            with self.assertRaises(MyAccountRouteUnavailable, msg=sql):
                self.render()
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute("DELETE FROM custom_fields WHERE id = 14")
                db.execute("DELETE FROM custom_values WHERE id = 15")
                db.execute("DELETE FROM user_preferences WHERE id = 16")
                db.execute("DELETE FROM email_addresses WHERE id = 17")
                db.execute("UPDATE users SET admin = 0, status = 1 WHERE id = 11")
                db.execute("UPDATE email_addresses SET address = 'private@example.test' WHERE id = 13")
                db.execute("UPDATE settings SET value = '1' WHERE id = 1")


if __name__ == "__main__":
    unittest.main()
