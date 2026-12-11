# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded Python role-list renderer."""

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_roles_route import (  # noqa: E402
    MAX_ROLES, RolesRouteUnavailable, _role_detail_digest, role_detail_json, roles_json,
)


class PythonRolesRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "roles.sqlite3"
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, "
                "position INTEGER, name TEXT)"
            )
            database.executemany(
                "INSERT INTO roles VALUES (?, ?, ?, ?)",
                [
                    (1, 0, 2, "Developer"),
                    (2, 0, 1, "Manager"),
                    (3, 1, 3, "Non member"),
                    (4, 2, 4, "Anonymous"),
                ],
            )

    def test_renders_givable_roles_in_position_order_without_writes(self):
        before = self.database.read_bytes()
        self.assertEqual(
            b'{"roles":[{"id":2,"name":"Manager"},{"id":1,"name":"Developer"}]}',
            roles_json(self.database),
        )
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_renders_empty_list_and_rails_compatible_escaping(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DELETE FROM roles WHERE builtin = 0")
        self.assertEqual(b'{"roles":[]}', roles_json(self.database))
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "INSERT INTO roles VALUES (5, 0, 1, ?)", ('日本語 "&<>\u2028\u2029',)
            )
        body = roles_json(self.database)
        self.assertIn(b"\\u0026\\u003c\\u003e\\u2028\\u2029", body)
        self.assertEqual(["id", "name"], list(json.loads(body)["roles"][0]))

    def test_declines_duplicate_null_or_invalid_positions(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE roles SET position = 1 WHERE id = 1")
        with self.assertRaisesRegex(RolesRouteUnavailable, "ambiguous"):
            roles_json(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE roles SET position = NULL WHERE id = 1")
        with self.assertRaisesRegex(RolesRouteUnavailable, "ambiguous"):
            roles_json(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE roles SET position = 0 WHERE id = 1")
        with self.assertRaisesRegex(RolesRouteUnavailable, "ambiguous"):
            roles_json(self.database)

    def test_declines_empty_oversized_or_nontext_name(self):
        for value in ("", "日" * 1500, sqlite3.Binary(b"binary")):
            with closing(sqlite3.connect(self.database)) as database, database:
                database.execute("UPDATE roles SET name = ? WHERE id = 1", (value,))
            with self.subTest(value_type=type(value)), self.assertRaises(RolesRouteUnavailable):
                roles_json(self.database)

    def test_declines_excess_rows_and_symlink(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executemany(
                "INSERT INTO roles VALUES (?, 0, ?, ?)",
                [(index + 10, index + 10, f"Extra {index}") for index in range(MAX_ROLES)],
            )
        with self.assertRaisesRegex(RolesRouteUnavailable, "count"):
            roles_json(self.database)
        link = Path(self.directory.name) / "link.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(RolesRouteUnavailable):
            roles_json(link)

    def test_declines_missing_table_without_writing(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DROP TABLE roles")
        before = self.database.read_bytes()
        with self.assertRaises(RolesRouteUnavailable):
            roles_json(self.database)
        self.assertEqual(before, self.database.read_bytes())

    def prepare_detail(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            for column in (
                "assignable INTEGER", "issues_visibility TEXT", "time_entries_visibility TEXT",
                "users_visibility TEXT", "permissions TEXT",
            ):
                database.execute(f"ALTER TABLE roles ADD COLUMN {column}")
            database.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT)")
            database.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, admin INTEGER)"
            )
            database.execute("INSERT INTO settings VALUES (1, 'rest_api_enabled', '1')")
            database.execute("INSERT INTO users VALUES (7, 'User', 1, 1)")
            database.execute(
                "UPDATE roles SET name = ?, assignable = 1, issues_visibility = 'default', "
                "time_entries_visibility = 'all', users_visibility = 'all', "
                "permissions = ? WHERE id = 1",
                ('日本語 "Role" & <>\u2028\u2029', "---\n- :view_issues\n- :edit_issues\n- :view_issues\n"),
            )
        values = (
            '日本語 "Role" & <>\u2028\u2029', True, "default", "all", "all", 3,
            "view_issues", "edit_issues", "view_issues",
        )
        return _role_detail_digest(values)

    def detail(self, digest):
        return role_detail_json(
            self.database, 1, expected_role_id=1, expected_admin_id=7,
            expected_digest=digest,
        )

    def test_detail_preserves_permission_order_duplicates_and_json_escaping(self):
        digest = self.prepare_detail()
        before = self.database.read_bytes()
        body = self.detail(digest)
        self.assertEqual(
            ["view_issues", "edit_issues", "view_issues"],
            json.loads(body)["role"]["permissions"],
        )
        self.assertIn(b"\\u0026 \\u003c\\u003e\\u2028\\u2029", body)
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())

    def test_detail_accepts_null_and_empty_permission_text_and_false_assignable(self):
        digest = self.prepare_detail()
        for raw in (None, "", "--- []\n"):
            with self.subTest(raw=raw), closing(sqlite3.connect(self.database)) as database, database:
                database.execute(
                    "UPDATE roles SET assignable = 0, permissions = ? WHERE id = 1", (raw,)
                )
            current = _role_detail_digest((
                '日本語 "Role" & <>\u2028\u2029', False, "default", "all", "all", 0,
            ))
            role = json.loads(self.detail(current))["role"]
            self.assertIs(role["assignable"], False)
            self.assertEqual([], role["permissions"])
        with self.assertRaises(RolesRouteUnavailable):
            self.detail(digest)

    def test_detail_rejects_changed_role_admin_setting_and_malformed_binding(self):
        digest = self.prepare_detail()
        for statement, restore, value in (
            ("UPDATE roles SET name = 'Changed' WHERE id = 1",
             "UPDATE roles SET name = ? WHERE id = 1", '日本語 "Role" & <>\u2028\u2029'),
            ("UPDATE roles SET builtin = 1 WHERE id = 1",
             "UPDATE roles SET builtin = ? WHERE id = 1", 0),
            ("UPDATE users SET admin = 0 WHERE id = 7",
             "UPDATE users SET admin = ? WHERE id = 7", 1),
            ("UPDATE settings SET value = '0' WHERE id = 1",
             "UPDATE settings SET value = ? WHERE id = 1", "1"),
        ):
            with closing(sqlite3.connect(self.database)) as database, database:
                database.execute(statement)
            with self.assertRaises(RolesRouteUnavailable):
                self.detail(digest)
            with closing(sqlite3.connect(self.database)) as database, database:
                database.execute(restore, (value,))
            self.detail(digest)
        for wrong in ("x", "F" * 64):
            with self.assertRaises(RolesRouteUnavailable):
                self.detail(wrong)
        with self.assertRaises(RolesRouteUnavailable):
            role_detail_json(
                self.database, 1, expected_role_id=2, expected_admin_id=7,
                expected_digest=digest,
            )

    def test_detail_rejects_oversized_and_nontext_fields(self):
        digest = self.prepare_detail()
        for column, value in (
            ("name", "x" * 4097), ("permissions", "x" * 16385),
            ("issues_visibility", "x" * 129), ("assignable", 2),
            ("permissions", sqlite3.Binary(b"binary")),
        ):
            with self.subTest(column=column, type=type(value)):
                with closing(sqlite3.connect(self.database)) as database, database:
                    database.execute(f"UPDATE roles SET {column} = ? WHERE id = 1", (value,))
                with self.assertRaises(RolesRouteUnavailable):
                    self.detail(digest)
                with closing(sqlite3.connect(self.database)) as database, database:
                    database.execute(
                        "UPDATE roles SET name = ?, permissions = ?, issues_visibility = 'default', "
                        "assignable = 1 WHERE id = 1",
                        ('日本語 "Role" & <>\u2028\u2029', "---\n- :view_issues\n- :edit_issues\n- :view_issues\n"),
                    )


if __name__ == "__main__":
    unittest.main()
