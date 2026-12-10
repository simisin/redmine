# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded group-index candidate against live SQLite data."""

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_groups_route import (  # noqa: E402
    MAX_GROUPS_JSON_BYTES,
    GroupsRouteUnavailable,
    group_detail_json,
    group_scalars,
    groups_json,
    groups_json_with_oracle,
)


class PythonGroupsRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "groups.sqlite3"
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, lastname TEXT)"
            )
            database.execute("CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT)")
            database.executemany(
                "INSERT INTO users VALUES (?, ?, ?)",
                [
                    (10, "Group", "Z Team"),
                    (11, "Group", "A Team"),
                    (12, "GroupAnonymous", "Anonymous users"),
                    (13, "GroupNonMember", "Non member users"),
                    (14, "User", "A user"),
                ],
            )

    def oracle(self):
        return {"groups": [{"id": 11, "name": "A Team"}, {"id": 10, "name": "Z Team"}]}

    def body(self, value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()

    def test_reads_only_ordinary_groups_in_rails_order_without_writes(self):
        before = self.database.read_bytes()
        self.assertEqual(self.oracle()["groups"], group_scalars(self.database))
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_owner_renders_core_json_with_rails_order_and_escaping(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "UPDATE users SET lastname = ? WHERE id = 10",
                ('日本語 "Z" & <team> \u2028 \u2029',),
            )
        body = groups_json(self.database)
        self.assertIn(b'"id":10,"name":', body)
        self.assertIn(b"\\u0026 \\u003cteam\\u003e \\u2028 \\u2029", body)
        self.assertEqual(["id", "name"], list(json.loads(body)["groups"][0]))

    def test_owner_rejects_custom_fields_ambiguous_order_and_missing_table(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("INSERT INTO custom_fields VALUES (1, 'GroupCustomField')")
        with self.assertRaisesRegex(GroupsRouteUnavailable, "custom fields"):
            groups_json(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DELETE FROM custom_fields")
            database.execute("UPDATE users SET lastname = 'A Team' WHERE id = 10")
        with self.assertRaisesRegex(GroupsRouteUnavailable, "ambiguous"):
            groups_json(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE users SET lastname = 'Z Team' WHERE id = 10")
            database.execute("DROP TABLE custom_fields")
        with self.assertRaisesRegex(GroupsRouteUnavailable, "unavailable"):
            groups_json(self.database)

    def test_shadow_preserves_rails_custom_values_and_plugin_fields(self):
        oracle = self.oracle()
        oracle["groups"][0]["custom_fields"] = [{"id": 5, "value": "Kept"}]
        oracle["groups"][1]["plugin_label"] = "Kept"
        oracle["plugin_version"] = 3
        body = self.body(oracle)
        self.assertEqual(body, groups_json_with_oracle(self.database, body))

    def test_shadow_rejects_changed_order_and_values(self):
        oracle = self.oracle()
        oracle["groups"].reverse()
        with self.assertRaises(GroupsRouteUnavailable):
            groups_json_with_oracle(self.database, self.body(oracle))
        oracle = self.oracle()
        oracle["groups"][0]["name"] = "Different"
        with self.assertRaises(GroupsRouteUnavailable):
            groups_json_with_oracle(self.database, self.body(oracle))
        oracle = self.oracle()
        oracle["groups"][0]["id"] = "11"
        with self.assertRaises(GroupsRouteUnavailable):
            groups_json_with_oracle(self.database, self.body(oracle))

    def test_shadow_rejects_duplicate_keys_nonstandard_values_and_large_body(self):
        for body in (
            b'{"groups":[],"groups":[]}',
            b'{"groups":[NaN]}',
            b'{"groups":{}}',
            b"x" * (MAX_GROUPS_JSON_BYTES + 1),
        ):
            with self.subTest(body_length=len(body)), self.assertRaises(GroupsRouteUnavailable):
                groups_json_with_oracle(self.database, body)

    def test_rejects_invalid_row_values_and_oversized_text(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE users SET lastname = '' WHERE id = 10")
        with self.assertRaises(GroupsRouteUnavailable):
            groups_json(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE users SET lastname = ? WHERE id = 10", ("日" * 2000,))
        with self.assertRaises(GroupsRouteUnavailable):
            groups_json(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE users SET lastname = 'Z Team', id = 0 WHERE id = 10")
        with self.assertRaises(GroupsRouteUnavailable):
            groups_json(self.database)

    def test_rejects_excess_rows_and_symlink(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executemany(
                "INSERT INTO users VALUES (?, 'Group', ?)",
                [(identifier, f"Extra {identifier:03d}") for identifier in range(20, 275)],
            )
        with self.assertRaises(GroupsRouteUnavailable):
            groups_json(self.database)
        link = Path(self.directory.name) / "link.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(GroupsRouteUnavailable):
            group_scalars(link)

    def test_owner_rejects_oversized_complete_body(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executemany(
                "INSERT INTO users VALUES (?, 'Group', ?)",
                [
                    (identifier, f"{identifier:04d}" + "x" * 3990)
                    for identifier in range(20, 40)
                ],
            )
        with self.assertRaisesRegex(GroupsRouteUnavailable, "exceeds the limit"):
            groups_json(self.database)

    def test_detail_reads_one_ordinary_group_without_writes(self):
        before = self.database.read_bytes()
        self.assertEqual(
            b'{"group":{"id":10,"name":"Z Team"}}',
            group_detail_json(self.database, group_id=10),
        )
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_detail_escapes_rails_json_and_rejects_invalid_ids_and_types(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "UPDATE users SET lastname = ? WHERE id = 10",
                ('日本語 & <group> \u2028 \u2029',),
            )
        self.assertIn(
            b"\\u0026 \\u003cgroup\\u003e \\u2028 \\u2029",
            group_detail_json(self.database, group_id=10),
        )
        for group_id in (False, 0, -1, 2**63, "10", 12, 14, 999):
            with self.subTest(group_id=group_id), self.assertRaises(GroupsRouteUnavailable):
                group_detail_json(self.database, group_id=group_id)

    def test_detail_falls_back_for_custom_fields_and_malformed_name(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("INSERT INTO custom_fields VALUES (1, 'GroupCustomField')")
        with self.assertRaisesRegex(GroupsRouteUnavailable, "custom fields"):
            group_detail_json(self.database, group_id=10)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DELETE FROM custom_fields")
            database.execute("UPDATE users SET lastname = '' WHERE id = 10")
        with self.assertRaises(GroupsRouteUnavailable):
            group_detail_json(self.database, group_id=10)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE users SET lastname = ? WHERE id = 10", ("日" * 2000,))
        with self.assertRaises(GroupsRouteUnavailable):
            group_detail_json(self.database, group_id=10)

    def test_detail_rejects_unsafe_file_and_changed_identity(self):
        link = Path(self.directory.name) / "link.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(GroupsRouteUnavailable):
            group_detail_json(link, group_id=10)
        from python_groups_route import _sqlite_file
        with patch("python_groups_route._sqlite_file", side_effect=[_sqlite_file(self.database), OSError()]):
            with self.assertRaises(GroupsRouteUnavailable):
                group_detail_json(self.database, group_id=10)

    def test_detail_rejects_missing_schema_and_oversized_body(self):
        with patch("python_groups_route._rails_json_bytes", return_value=b"x" * 65537):
            with self.assertRaisesRegex(GroupsRouteUnavailable, "exceeds the limit"):
                group_detail_json(self.database, group_id=10)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DROP TABLE custom_fields")
        with self.assertRaises(GroupsRouteUnavailable):
            group_detail_json(self.database, group_id=10)

    def test_detail_reads_wal_snapshot_with_owned_sidecars(self):
        with closing(sqlite3.connect(self.database)) as writer:
            self.assertEqual("wal", writer.execute("PRAGMA journal_mode=WAL").fetchone()[0])
            writer.execute("SELECT id FROM users WHERE id = 10").fetchone()
            self.assertEqual(
                b'{"group":{"id":10,"name":"Z Team"}}',
                group_detail_json(self.database, group_id=10),
            )

    def test_detail_read_deadline_declines_large_custom_field_scan(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executemany(
                "INSERT INTO custom_fields VALUES (?, 'Other')",
                [(number,) for number in range(1, 5001)],
            )
        with patch("python_groups_route.time.monotonic", side_effect=[0.0] + [1.0] * 1000):
            with self.assertRaises(GroupsRouteUnavailable):
                group_detail_json(self.database, group_id=10)


if __name__ == "__main__":
    unittest.main()
