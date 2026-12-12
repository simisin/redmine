# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded administrator users-index snapshot and fallback gates."""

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
from python_users_index_route import (  # noqa: E402
    UsersIndexRouteUnavailable, _digest, _timestamp, users_index_json,
)


class PythonUsersIndexRouteTest(unittest.TestCase):
    def setUp(self):
        previous_timezone = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_timezone():
            if previous_timezone is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_timezone
            time.tzset()

        self.addCleanup(restore_timezone)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "users.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("CREATE TABLE settings (name TEXT, value TEXT)")
            db.execute("INSERT INTO settings VALUES ('rest_api_enabled', '1')")
            db.execute("INSERT INTO settings VALUES ('gravatar_enabled', '0')")
            db.execute("CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT)")
            db.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, "
                "login TEXT, admin INTEGER, firstname TEXT, lastname TEXT, "
                "created_on TEXT, updated_on TEXT, last_login_on TEXT, "
                "passwd_changed_on TEXT, twofa_scheme TEXT)"
            )
            db.execute(
                "CREATE TABLE email_addresses (id INTEGER PRIMARY KEY, user_id INTEGER, "
                "address TEXT, is_default INTEGER)"
            )
        self.add_user(1, login="admin", admin=1)

    def add_user(self, identifier, *, login=None, admin=0, firstname="First", lastname="Last"):
        row = {
            "id": identifier, "type": "User", "status": 1,
            "login": login or f"user{identifier:02d}", "admin": admin,
            "firstname": firstname, "lastname": lastname,
            "created_on": "2026-01-02 03:04:05.123456",
            "updated_on": "2026-01-03 04:05:06",
            "last_login_on": None, "passwd_changed_on": None,
            "twofa_scheme": None,
        }
        email = {"id": 100 + identifier, "user_id": identifier,
                 "address": f"user{identifier}@example.invalid", "is_default": 1}
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "INSERT INTO users VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                tuple(row.values()),
            )
            db.execute(
                "INSERT INTO email_addresses VALUES (?, ?, ?, ?)",
                tuple(email.values()),
            )
        return row, email

    @staticmethod
    def approved(rows, emails):
        values = ["users-index-v1", 1, len(rows), 0, 25,
                  "rest_api_enabled=1", "gravatar_enabled=0", "user_custom_fields=0"]
        for row, email in zip(rows, emails):
            values.extend((
                row["id"], "User", 1, row["login"], bool(row["admin"]),
                row["firstname"], row["lastname"], email["address"],
                *(_timestamp(row[name]) for name in (
                    "created_on", "updated_on", "last_login_on", "passwd_changed_on"
                )),
                row["twofa_scheme"], email["id"], 1,
            ))
        return _digest(values)

    def render(self, rows=None, emails=None, *, digest=None):
        if rows is None:
            rows = [self.admin[0]]
            emails = [self.admin[1]]
        if digest is None:
            digest = self.approved(rows, emails)
        return users_index_json(
            self.database, 1, tuple(row["id"] for row in rows),
            len(rows), 0, 25, digest,
        )

    @property
    def admin(self):
        return (
            {"id": 1, "type": "User", "status": 1, "login": "admin",
             "admin": 1, "firstname": "First", "lastname": "Last",
             "created_on": "2026-01-02 03:04:05.123456",
             "updated_on": "2026-01-03 04:05:06", "last_login_on": None,
             "passwd_changed_on": None, "twofa_scheme": None},
            {"id": 101, "user_id": 1, "address": "user1@example.invalid", "is_default": 1},
        )

    def test_typed_digest_distinguishes_null_boolean_integer_and_unicode(self):
        expected = hashlib.sha256(b"N:T:F:I1:S6:\xe6\x97\xa5\xe6\x9c\xac").hexdigest()
        self.assertEqual(expected, _digest([None, True, False, 1, "日本"]))

    def test_single_admin_has_exact_metadata_timestamps_and_no_writes(self):
        before = self.database.read_bytes()
        body = self.render()
        parsed = json.loads(body)
        self.assertEqual(["users", "total_count", "offset", "limit"], list(parsed))
        self.assertEqual((1, 0, 25), tuple(parsed[name] for name in (
            "total_count", "offset", "limit",
        )))
        self.assertEqual("2026-01-02T03:04:05Z", parsed["users"][0]["created_on"])
        self.assertEqual("user1@example.invalid", parsed["users"][0]["mail"])
        self.assertIsNone(parsed["users"][0]["last_login_on"])
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_maximum_rows_and_escaping(self):
        rows, emails = [self.admin[0]], [self.admin[1]]
        for identifier in range(2, 26):
            row, email = self.add_user(
                identifier, firstname="海 & <tag>\u2028" if identifier == 2 else "First",
            )
            rows.append(row)
            emails.append(email)
        body = self.render(rows, emails)
        self.assertEqual(25, len(json.loads(body)["users"]))
        self.assertIn(b"\\u0026 \\u003c", body)
        self.assertIn(b"\\u2028", body)
        self.add_user(26)
        with self.assertRaisesRegex(UsersIndexRouteUnavailable, "set changed"):
            self.render(rows, emails)

    def test_changed_mail_admin_and_custom_field_fall_back(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE email_addresses SET address = 'new@example.invalid' WHERE user_id = 1")
        with self.assertRaisesRegex(UsersIndexRouteUnavailable, "approval changed"):
            self.render()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE email_addresses SET address = 'user1@example.invalid' WHERE user_id = 1")
            db.execute("UPDATE users SET admin = 0 WHERE id = 1")
        with self.assertRaisesRegex(UsersIndexRouteUnavailable, "Administrator changed"):
            self.render()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE users SET admin = 1 WHERE id = 1")
            db.execute("INSERT INTO custom_fields VALUES (1, 'UserCustomField')")
        with self.assertRaisesRegex(UsersIndexRouteUnavailable, "User custom fields changed"):
            self.render()

    def test_changed_status_settings_and_missing_email_fall_back(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE users SET status = 3 WHERE id = 1")
        with self.assertRaisesRegex(UsersIndexRouteUnavailable, "set changed"):
            self.render()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE users SET status = 1 WHERE id = 1")
            db.execute("UPDATE settings SET value = '1' WHERE name = 'gravatar_enabled'")
        with self.assertRaisesRegex(UsersIndexRouteUnavailable, "API policy changed"):
            self.render()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE settings SET value = '0' WHERE name = 'gravatar_enabled'")
            db.execute("DELETE FROM email_addresses WHERE user_id = 1")
        with self.assertRaisesRegex(UsersIndexRouteUnavailable, "Default email set changed"):
            self.render()

    def test_duplicate_default_email_and_oversized_blob_fall_back(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO email_addresses VALUES (999, 1, 'other@example.invalid', 1)")
        with self.assertRaisesRegex(UsersIndexRouteUnavailable, "Default email set changed"):
            self.render()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM email_addresses WHERE id = 999")
            db.execute("UPDATE users SET twofa_scheme = ? WHERE id = 1", (sqlite3.Binary(b'x' * 262144),))
        with self.assertRaisesRegex(UsersIndexRouteUnavailable, "text shape"):
            self.render()

    def test_malformed_approval_and_symlink_fall_back(self):
        digest = self.approved([self.admin[0]], [self.admin[1]])
        for ids, count, offset, limit in (
            ((1, 1), 2, 0, 25), ((1,), 1, 1, 25), ((1,), 1, 0, 100),
        ):
            with self.subTest(ids=ids, offset=offset, limit=limit):
                with self.assertRaises(UsersIndexRouteUnavailable):
                    users_index_json(self.database, 1, ids, count, offset, limit, digest)
        link = self.database.parent / "shortcut.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(UsersIndexRouteUnavailable):
            users_index_json(link, 1, (1,), 1, 0, 25, digest)


if __name__ == "__main__":
    unittest.main()
