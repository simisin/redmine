# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify the bounded roles XML renderer and approval snapshot checks."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_roles_xml_route import RolesXmlUnavailable, _digest, _name, roles_xml  # noqa: E402


class RolesXmlRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "roles.sqlite3"
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz, old_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, position INTEGER,
                    builtin INTEGER, name TEXT);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO roles VALUES (3, 1, 0, 'A & <B> "');
                INSERT INTO roles VALUES (4, 2, 0, '日本語 Ω 😀');
            """)
        self.digest = _digest([
            "roles-xml-v1", 7, "login_required=0", "rest_api_enabled=1", 2,
            3, 1, 0, 'A & <B> "', 'A & <B> "',
            4, 2, 0, "日本語 Ω 😀", "日本語 Ω 😀",
        ])

    @staticmethod
    def restore_tz(old_tz):
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    def render(self, *, count=2, digest=None):
        return roles_xml(
            self.database, expected_anonymous_id=7, expected_count=count,
            expected_digest=self.digest if digest is None else digest,
        )

    def test_exact_builder_xml_bytes(self):
        self.assertEqual(
            ('<?xml version="1.0" encoding="UTF-8"?><roles type="array">'
             '<role><id>3</id><name>A &amp; &lt;B&gt; "</name></role>'
             '<role><id>4</id><name>日本語 Ω 😀</name></role></roles>').encode(),
            self.render(),
        )

    def test_empty_roles_have_array_shape(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM roles")
        digest = _digest([
            "roles-xml-v1", 7, "login_required=0", "rest_api_enabled=1", 0,
        ])
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?><roles type="array"></roles>',
            self.render(count=0, digest=digest),
        )

    def test_stale_approval_and_authority_change_are_rejected(self):
        with self.assertRaises(RolesXmlUnavailable):
            self.render(digest="0" * 64)
        with self.assertRaises(RolesXmlUnavailable):
            self.render(count=1)
        for change in (
            "UPDATE settings SET value = '1' WHERE name = 'login_required'",
            "UPDATE users SET status = 1 WHERE id = 7",
            "UPDATE roles SET name = 'Changed' WHERE id = 3",
        ):
            with self.subTest(change=change):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(change)
                with self.assertRaises(RolesXmlUnavailable):
                    self.render()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("UPDATE settings SET value = '0' WHERE name = 'login_required'")
                    db.execute("UPDATE users SET status = 0 WHERE id = 7")
                    db.execute("""UPDATE roles SET name = 'A & <B> "' WHERE id = 3""")

    def test_unsafe_text_and_ambiguous_order_are_rejected(self):
        for change in (
            "UPDATE roles SET name = 'A' || char(0) || 'B' WHERE id = 3",
            "UPDATE roles SET name = char(128) WHERE id = 3",
            "UPDATE roles SET name = CAST(x'80' AS TEXT) WHERE id = 3",
            "UPDATE roles SET position = 1 WHERE id = 4",
        ):
            with self.subTest(change=change):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(change)
                with self.assertRaises(RolesXmlUnavailable):
                    self.render()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("""UPDATE roles SET name = 'A & <B> "', position = 1 WHERE id = 3""")
                    db.execute("UPDATE roles SET position = 2 WHERE id = 4")
        for value in ("\u0080", "\x00", "\n", "\ud800"):
            with self.assertRaises(RolesXmlUnavailable):
                _name(value, len(value))

    def test_bounds_and_invalid_approval_are_rejected(self):
        for kwargs in (
            {"expected_anonymous_id": 0, "expected_count": 2, "expected_digest": self.digest},
            {"expected_anonymous_id": 7, "expected_count": 257, "expected_digest": self.digest},
            {"expected_anonymous_id": 7, "expected_count": 2, "expected_digest": "bad"},
        ):
            with self.assertRaises(RolesXmlUnavailable):
                roles_xml(self.database, **kwargs)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM roles")
            db.executemany(
                "INSERT INTO roles VALUES (?, ?, 0, 'A')",
                ((identifier, identifier) for identifier in range(1, 258)),
            )
        with self.assertRaises(RolesXmlUnavailable):
            self.render(count=256)

    def test_wal_requires_live_owned_sidecars(self):
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual("wal", db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
            db.execute("UPDATE roles SET name = name WHERE id = 3")
            db.commit()
            self.assertTrue(Path(f"{self.database}-wal").exists())
            self.assertTrue(Path(f"{self.database}-shm").exists())
            self.assertIn(b"<roles type=", self.render())
        with self.assertRaises(RolesXmlUnavailable):
            self.render()


if __name__ == "__main__":
    unittest.main()
