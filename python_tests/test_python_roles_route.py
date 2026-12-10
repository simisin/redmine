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
from python_roles_route import MAX_ROLES, RolesRouteUnavailable, roles_json  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
