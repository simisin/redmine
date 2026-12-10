# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded time-entry activity candidate against live SQLite data."""

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_time_entry_activities_route import (  # noqa: E402
    MAX_TIME_ENTRY_ACTIVITIES_JSON_BYTES,
    TimeEntryActivitiesRouteUnavailable,
    time_entry_activities_json,
    time_entry_activities_json_with_oracle,
    time_entry_activity_scalars,
)


class PythonTimeEntryActivitiesRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "activities.sqlite3"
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
                    (1, "Normal", "TimeEntryActivity", None, 2, 1, 1),
                    (2, "Low", "TimeEntryActivity", None, 1, 0, 1),
                    (3, "Old", "TimeEntryActivity", None, 3, 0, 0),
                    (4, "Project activity", "TimeEntryActivity", 7, 0, 0, 1),
                    (5, "Document", "DocumentCategory", None, 0, 0, 1),
                ],
            )

    def oracle(self):
        return {
            "time_entry_activities": [
                {"id": 2, "name": "Low", "is_default": False, "active": True},
                {"id": 1, "name": "Normal", "is_default": True, "active": True},
                {"id": 3, "name": "Old", "is_default": False, "active": False},
            ]
        }

    def body(self, value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()

    def test_reads_shared_including_inactive_in_position_order_without_writes(self):
        before = self.database.read_bytes()
        self.assertEqual(self.oracle()["time_entry_activities"], time_entry_activity_scalars(self.database))
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_owner_renders_core_json_with_rails_order_and_escaping(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "UPDATE enumerations SET name = ? WHERE id = 1",
                ('日本語 "Normal" & <high> \u2028 \u2029',),
            )
        body = time_entry_activities_json(self.database)
        self.assertIn(
            b'"id":1,"name":', body
        )
        self.assertIn(b"\\u0026 \\u003chigh\\u003e \\u2028 \\u2029", body)
        self.assertEqual(
            ["id", "name", "is_default", "active"],
            list(json.loads(body)["time_entry_activities"][0]),
        )

    def test_owner_rejects_custom_fields_ambiguous_order_and_missing_table(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "INSERT INTO custom_fields VALUES (1, 'TimeEntryActivityCustomField')"
            )
        with self.assertRaisesRegex(TimeEntryActivitiesRouteUnavailable, "custom fields"):
            time_entry_activities_json(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DELETE FROM custom_fields")
            database.execute("UPDATE enumerations SET position = 1 WHERE id = 1")
        with self.assertRaisesRegex(TimeEntryActivitiesRouteUnavailable, "ambiguous"):
            time_entry_activities_json(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE enumerations SET position = 2 WHERE id = 1")
            database.execute("DROP TABLE custom_fields")
        with self.assertRaisesRegex(TimeEntryActivitiesRouteUnavailable, "unavailable"):
            time_entry_activities_json(self.database)

    def test_preserves_rails_custom_values_and_plugin_fields(self):
        oracle = self.oracle()
        oracle["time_entry_activities"][0]["custom_fields"] = [{"id": 10, "value": "A"}]
        oracle["time_entry_activities"][1]["plugin_label"] = "Kept"
        oracle["plugin_version"] = 3
        body = self.body(oracle)
        self.assertEqual(body, time_entry_activities_json_with_oracle(self.database, body))

    def test_rejects_changed_order_value_and_boolean_type(self):
        oracle = self.oracle()
        oracle["time_entry_activities"].reverse()
        with self.assertRaises(TimeEntryActivitiesRouteUnavailable):
            time_entry_activities_json_with_oracle(self.database, self.body(oracle))
        oracle = self.oracle()
        oracle["time_entry_activities"][0]["active"] = False
        with self.assertRaises(TimeEntryActivitiesRouteUnavailable):
            time_entry_activities_json_with_oracle(self.database, self.body(oracle))
        oracle = self.oracle()
        oracle["time_entry_activities"][0]["active"] = 1
        with self.assertRaises(TimeEntryActivitiesRouteUnavailable):
            time_entry_activities_json_with_oracle(self.database, self.body(oracle))

    def test_rejects_duplicate_keys_nonstandard_values_and_large_body(self):
        for body in (
            b'{"time_entry_activities":[],"time_entry_activities":[]}',
            b'{"time_entry_activities":[NaN]}',
            b'{"time_entry_activities":{}}',
            b"x" * (MAX_TIME_ENTRY_ACTIVITIES_JSON_BYTES + 1),
        ):
            with self.subTest(body_length=len(body)), self.assertRaises(
                TimeEntryActivitiesRouteUnavailable
            ):
                time_entry_activities_json_with_oracle(self.database, body)

    def test_rejects_invalid_row_values_and_oversized_text(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE enumerations SET active = 2 WHERE id = 3")
        with self.assertRaises(TimeEntryActivitiesRouteUnavailable):
            time_entry_activity_scalars(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE enumerations SET active = 0, name = ? WHERE id = 3", ("日" * 2000,))
        with self.assertRaises(TimeEntryActivitiesRouteUnavailable):
            time_entry_activity_scalars(self.database)

    def test_rejects_excess_rows_and_symlink(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executemany(
                "INSERT INTO enumerations VALUES (?, 'Extra', 'TimeEntryActivity', NULL, ?, 0, 1)",
                [(identifier, identifier) for identifier in range(6, 260)],
            )
        with self.assertRaises(TimeEntryActivitiesRouteUnavailable):
            time_entry_activity_scalars(self.database)
        link = Path(self.directory.name) / "link.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(TimeEntryActivitiesRouteUnavailable):
            time_entry_activity_scalars(link)


if __name__ == "__main__":
    unittest.main()
