# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify the bounded role-detail XML snapshot and native Builder bytes."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_role_detail_xml_route import (  # noqa: E402
    RoleDetailXmlUnavailable, _typed_digest, role_detail_xml,
)


class RoleDetailXmlRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "role.sqlite3"
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz, old_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, name TEXT,
                    assignable INTEGER, issues_visibility TEXT, time_entries_visibility TEXT,
                    users_visibility TEXT, permissions TEXT);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO roles VALUES (3, 0, '日本語 & <Role> "quoted" Ω 😀', 1, 'all', 'own',
                    'members_of_visible_projects', '- :view_issues\n- :add_issues');
            """)
        self.name = '日本語 & <Role> "quoted" Ω 😀'
        self.permissions = '- :view_issues\n- :add_issues'

    @staticmethod
    def restore_tz(old_tz):
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    def digest(self, *, name=None, permissions="__default__"):
        name = self.name if name is None else name
        permissions = self.permissions if permissions == "__default__" else permissions
        parsed = ["view_issues", "add_issues"] if permissions == self.permissions else []
        return _typed_digest([
            "role-detail-xml-v1", 7, 3, "login_required=0", "rest_api_enabled=1", 0,
            name, name, True, "all", "own", "members_of_visible_projects",
            permissions, len(parsed), *parsed,
        ])

    def render(self, *, digest=None):
        return role_detail_xml(
            self.database, 3, expected_anonymous_id=7,
            expected_role_id=3, expected_digest=self.digest() if digest is None else digest,
        )

    def test_native_builder_bytes_and_empty_permission_array(self):
        self.assertEqual(
            ('<?xml version="1.0" encoding="UTF-8"?><role><id>3</id>'
             '<name>日本語 &amp; &lt;Role&gt; "quoted" Ω 😀</name><assignable>true</assignable>'
             '<issues_visibility>all</issues_visibility><time_entries_visibility>own</time_entries_visibility>'
             '<users_visibility>members_of_visible_projects</users_visibility>'
             '<permissions type="array"><permission>view_issues</permission>'
             '<permission>add_issues</permission></permissions></role>').encode(),
            self.render(),
        )
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE roles SET permissions = NULL WHERE id = 3")
        self.assertIn(b'<permissions type="array"></permissions>',
                      self.render(digest=self.digest(permissions=None)))

    def test_stale_or_changed_authority_is_rejected(self):
        for kwargs in (
            {"expected_role_id": 4}, {"expected_anonymous_id": 0},
            {"expected_digest": "bad"}, {"expected_digest": "0" * 64},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(RoleDetailXmlUnavailable):
                role_detail_xml(self.database, 3, expected_anonymous_id=kwargs.get(
                    "expected_anonymous_id", 7), expected_role_id=kwargs.get("expected_role_id", 3),
                    expected_digest=kwargs.get("expected_digest", self.digest()))
        for change, restore in (
            ("UPDATE settings SET value='1' WHERE name='login_required'",
             "UPDATE settings SET value='0' WHERE name='login_required'"),
            ("UPDATE users SET status=1 WHERE id=7", "UPDATE users SET status=0 WHERE id=7"),
            ("UPDATE roles SET assignable=0 WHERE id=3", "UPDATE roles SET assignable=1 WHERE id=3"),
            ("UPDATE roles SET builtin=1 WHERE id=3", "UPDATE roles SET builtin=0 WHERE id=3"),
        ):
            with self.subTest(change=change):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(change)
                with self.assertRaises(RoleDetailXmlUnavailable):
                    self.render()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(restore)

    def test_unsafe_text_permissions_and_missing_wal_sidecars_are_rejected(self):
        for change in (
            "UPDATE roles SET name = 'A' || char(0) || 'B' WHERE id=3",
            "UPDATE roles SET name = char(128) WHERE id=3",
            "UPDATE roles SET name = CAST(x'80' AS TEXT) WHERE id=3",
            "UPDATE roles SET permissions = CAST(x'80' AS TEXT) WHERE id=3",
            "UPDATE roles SET permissions = replace(zeroblob(17000), char(0), 'a') WHERE id=3",
        ):
            with self.subTest(change=change):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(change)
                with self.assertRaises(RoleDetailXmlUnavailable):
                    self.render()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("UPDATE roles SET name=?, permissions=? WHERE id=3",
                               (self.name, self.permissions))
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual("wal", db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
            db.execute("UPDATE roles SET name=name WHERE id=3")
            db.commit()
            self.assertIn(b"<role>", self.render())
        with self.assertRaises(RoleDetailXmlUnavailable):
            self.render()

    def test_permission_count_bound_rejects_even_matching_digest(self):
        raw = "- :view_issues\n" * 257
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE roles SET permissions=? WHERE id=3", (raw,))
        digest = _typed_digest([
            "role-detail-xml-v1", 7, 3, "login_required=0", "rest_api_enabled=1", 0,
            self.name, self.name, True, "all", "own", "members_of_visible_projects",
            raw, 257, *(["view_issues"] * 257),
        ])
        with self.assertRaises(RoleDetailXmlUnavailable):
            self.render(digest=digest)


if __name__ == "__main__":
    unittest.main()
