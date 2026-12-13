# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded issue-priority candidate against live SQLite data."""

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
from python_issue_priorities_route import (  # noqa: E402
    MAX_ISSUE_PRIORITIES_JSON_BYTES,
    IssuePrioritiesRouteUnavailable,
    _approval_digest,
    issue_priorities_approved_json,
    issue_priorities_json,
    issue_priorities_json_with_oracle,
    issue_priority_scalars,
)


class PythonIssuePrioritiesRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "priorities.sqlite3"
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "CREATE TABLE enumerations (id INTEGER PRIMARY KEY, name TEXT, "
                "type TEXT, project_id INTEGER, position INTEGER, "
                "is_default INTEGER, active INTEGER)"
            )
            database.execute("CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT)")
            database.executemany(
                "INSERT INTO enumerations VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (1, "Normal", "IssuePriority", None, 2, 1, 1),
                    (2, "Low", "IssuePriority", None, 1, 0, 1),
                    (3, "Old", "IssuePriority", None, 3, 0, 0),
                    (4, "Project priority", "IssuePriority", 7, 0, 0, 1),
                    (5, "Activity", "TimeEntryActivity", None, 0, 0, 1),
                ],
            )

    def oracle(self):
        return {
            "issue_priorities": [
                {"id": 2, "name": "Low", "is_default": False, "active": True},
                {"id": 1, "name": "Normal", "is_default": True, "active": True},
                {"id": 3, "name": "Old", "is_default": False, "active": False},
            ]
        }

    def body(self, value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()

    def prepare_approval(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT)")
            database.execute("INSERT INTO settings VALUES (1, 'login_required', '0')")
            database.execute("INSERT INTO settings VALUES (2, 'rest_api_enabled', '1')")
            database.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT)"
            )
            database.execute("INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous')")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)

    def approval_values(self):
        values = ["issue-priority-json-v1", 7, "login_required=0", "rest_api_enabled=1", 3]
        for identifier, position, name, default, active in (
            (2, 1, "Low", 0, 1), (1, 2, "Normal", 1, 1), (3, 3, "Old", 0, 0),
        ):
            values.extend((identifier, position, "IssuePriority", None, name, default, active))
        return values

    def approved_body(self, values=None):
        return issue_priorities_approved_json(
            self.database, expected_anonymous_id=7, expected_count=3,
            expected_digest=_approval_digest(self.approval_values() if values is None else values),
        )

    def test_approved_snapshot_matches_rails_bytes_without_writes(self):
        self.prepare_approval()
        before = self.database.read_bytes()
        self.assertEqual(issue_priorities_json(self.database), self.approved_body())
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_approved_snapshot_escapes_controls_and_supplementary_unicode(self):
        self.prepare_approval()
        name = '日本語 & <high> "quote" \x01\n😀'
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE enumerations SET name = ? WHERE id = 1", (name,))
        values = self.approval_values()
        values[16] = name
        body = self.approved_body(values)
        self.assertIn(b"\\u0026 \\u003chigh\\u003e", body)
        self.assertIn(b"\\u0001\\n", body)
        self.assertIn("😀".encode(), body)
        self.assertEqual(issue_priorities_json(self.database), body)

    def test_approved_snapshot_denies_setting_identity_field_and_data_drift(self):
        self.prepare_approval()
        original = self.approval_values()
        for sql, parameters in (
            ("UPDATE settings SET value = '1' WHERE name = 'login_required'", ()),
            ("UPDATE users SET lastname = 'Changed' WHERE id = 7", ()),
            ("INSERT INTO custom_fields VALUES (8, 'IssuePriorityCustomField')", ()),
            ("UPDATE enumerations SET name = 'Changed' WHERE id = 2", ()),
        ):
            with self.subTest(sql=sql):
                with closing(sqlite3.connect(self.database)) as database, database:
                    database.execute(sql, parameters)
                with self.assertRaises(IssuePrioritiesRouteUnavailable):
                    self.approved_body(original)
                with closing(sqlite3.connect(self.database)) as database, database:
                    if sql.startswith("INSERT"):
                        database.execute("DELETE FROM custom_fields")
                    elif "settings" in sql:
                        database.execute("UPDATE settings SET value = '0' WHERE name = 'login_required'")
                    elif "users" in sql:
                        database.execute("UPDATE users SET lastname = 'Anonymous' WHERE id = 7")
                    else:
                        database.execute("UPDATE enumerations SET name = 'Low' WHERE id = 2")

    def test_approved_snapshot_denies_truncated_nul_and_invalid_position(self):
        self.prepare_approval()
        for name, position in (("x" * 4097, 2), ("NUL\x00name", 2), ("Normal", 1)):
            with self.subTest(name=name[:10], position=position):
                with closing(sqlite3.connect(self.database)) as database, database:
                    database.execute(
                        "UPDATE enumerations SET name = ?, position = ? WHERE id = 1",
                        (name, position),
                    )
                with self.assertRaises(IssuePrioritiesRouteUnavailable):
                    self.approved_body()
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE enumerations SET name = 'Normal', position = 2 WHERE id = 1")
            database.execute("UPDATE enumerations SET active = 2 WHERE id = 1")
        with self.assertRaises(IssuePrioritiesRouteUnavailable):
            self.approved_body()

    def test_reads_shared_including_inactive_in_position_order_without_writes(self):
        before = self.database.read_bytes()
        self.assertEqual(self.oracle()["issue_priorities"], issue_priority_scalars(self.database))
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_owner_renders_core_json_with_rails_order_and_escaping(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "UPDATE enumerations SET name = ? WHERE id = 1",
                ('日本語 "Normal" & <high> \u2028 \u2029',),
            )
        body = issue_priorities_json(self.database)
        self.assertIn(
            b'"id":1,"name":', body
        )
        self.assertIn(b"\\u0026 \\u003chigh\\u003e \\u2028 \\u2029", body)
        self.assertEqual(
            ["id", "name", "is_default", "active"],
            list(json.loads(body)["issue_priorities"][0]),
        )

    def test_owner_rejects_custom_fields_ambiguous_order_and_missing_table(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "INSERT INTO custom_fields VALUES (1, 'IssuePriorityCustomField')"
            )
        with self.assertRaisesRegex(IssuePrioritiesRouteUnavailable, "custom fields"):
            issue_priorities_json(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DELETE FROM custom_fields")
            database.execute("UPDATE enumerations SET position = 1 WHERE id = 1")
        with self.assertRaisesRegex(IssuePrioritiesRouteUnavailable, "ambiguous"):
            issue_priorities_json(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE enumerations SET position = 2 WHERE id = 1")
            database.execute("DROP TABLE custom_fields")
        with self.assertRaisesRegex(IssuePrioritiesRouteUnavailable, "unavailable"):
            issue_priorities_json(self.database)

    def test_preserves_rails_custom_values_and_plugin_fields(self):
        oracle = self.oracle()
        oracle["issue_priorities"][0]["custom_fields"] = [{"id": 10, "value": "A"}]
        oracle["issue_priorities"][1]["plugin_label"] = "Kept"
        oracle["plugin_version"] = 3
        body = self.body(oracle)
        self.assertEqual(body, issue_priorities_json_with_oracle(self.database, body))

    def test_rejects_changed_order_value_and_boolean_type(self):
        oracle = self.oracle()
        oracle["issue_priorities"].reverse()
        with self.assertRaises(IssuePrioritiesRouteUnavailable):
            issue_priorities_json_with_oracle(self.database, self.body(oracle))
        oracle = self.oracle()
        oracle["issue_priorities"][0]["active"] = False
        with self.assertRaises(IssuePrioritiesRouteUnavailable):
            issue_priorities_json_with_oracle(self.database, self.body(oracle))
        oracle = self.oracle()
        oracle["issue_priorities"][0]["active"] = 1
        with self.assertRaises(IssuePrioritiesRouteUnavailable):
            issue_priorities_json_with_oracle(self.database, self.body(oracle))

    def test_rejects_duplicate_keys_nonstandard_values_and_large_body(self):
        for body in (
            b'{"issue_priorities":[],"issue_priorities":[]}',
            b'{"issue_priorities":[NaN]}',
            b'{"issue_priorities":{}}',
            b"x" * (MAX_ISSUE_PRIORITIES_JSON_BYTES + 1),
        ):
            with self.subTest(body_length=len(body)), self.assertRaises(
                IssuePrioritiesRouteUnavailable
            ):
                issue_priorities_json_with_oracle(self.database, body)

    def test_rejects_invalid_row_values_and_oversized_text(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE enumerations SET active = 2 WHERE id = 3")
        with self.assertRaises(IssuePrioritiesRouteUnavailable):
            issue_priority_scalars(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE enumerations SET active = 0, name = ? WHERE id = 3", ("日" * 2000,))
        with self.assertRaises(IssuePrioritiesRouteUnavailable):
            issue_priority_scalars(self.database)

    def test_rejects_excess_rows_and_symlink(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executemany(
                "INSERT INTO enumerations VALUES (?, 'Extra', 'IssuePriority', NULL, ?, 0, 1)",
                [(identifier, identifier) for identifier in range(6, 260)],
            )
        with self.assertRaises(IssuePrioritiesRouteUnavailable):
            issue_priority_scalars(self.database)
        link = Path(self.directory.name) / "link.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(IssuePrioritiesRouteUnavailable):
            issue_priority_scalars(link)


if __name__ == "__main__":
    unittest.main()
