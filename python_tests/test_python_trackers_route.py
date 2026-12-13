# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded tracker list candidate against live SQLite data."""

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
from python_trackers_route import (  # noqa: E402
    CORE_FIELDS,
    MAX_TRACKERS_JSON_BYTES,
    TrackersRouteUnavailable,
    _approval_digest,
    tracker_approved_json,
    tracker_scalars,
    trackers_json,
    trackers_json_with_oracle,
)


class PythonTrackersRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "trackers.sqlite3"
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "CREATE TABLE issue_statuses (id INTEGER PRIMARY KEY, name TEXT)"
            )
            database.execute("INSERT INTO issue_statuses VALUES (3, 'In progress')")
            database.execute(
                "CREATE TABLE trackers (id INTEGER PRIMARY KEY, name TEXT, "
                "description TEXT, fields_bits INTEGER, default_status_id INTEGER, "
                "position INTEGER)"
            )
            database.executemany(
                "INSERT INTO trackers VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (1, "Bug", None, 0, 3, 2),
                    (2, "Feature", "Roadmap work", 1 << 1, None, 1),
                ],
            )

    def oracle(self):
        return {
            "trackers": [
                {
                    "id": 2,
                    "name": "Feature",
                    "description": "Roadmap work",
                    "enabled_standard_fields": [
                        field for index, field in enumerate(CORE_FIELDS) if index != 1
                    ],
                },
                {
                    "id": 1,
                    "name": "Bug",
                    "default_status": {"id": 3, "name": "In progress"},
                    "description": None,
                    "enabled_standard_fields": list(CORE_FIELDS),
                },
            ]
        }

    def body(self, value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()

    def test_reads_ordered_live_rows_without_writing_database(self):
        before = self.database.read_bytes()
        self.assertEqual(self.oracle()["trackers"], tracker_scalars(self.database))
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_preserves_plugin_fields_in_nested_and_outer_objects(self):
        oracle = self.oracle()
        oracle["trackers"][1]["default_status"]["plugin_field"] = "kept"
        oracle["trackers"][0]["plugin_label"] = "Extended"
        oracle["plugin_version"] = 3
        body = self.body(oracle)
        self.assertEqual(body, trackers_json_with_oracle(self.database, body))

    def test_null_bitmask_and_missing_default_status_relation_follow_rails(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "UPDATE trackers SET fields_bits = NULL, default_status_id = 99 WHERE id = 2"
            )
        oracle = self.oracle()
        oracle["trackers"][0]["enabled_standard_fields"] = list(CORE_FIELDS)
        body = self.body(oracle)
        self.assertEqual(body, trackers_json_with_oracle(self.database, body))
        oracle["trackers"][0]["default_status"] = {"id": 99, "name": "Absent"}
        with self.assertRaises(TrackersRouteUnavailable):
            trackers_json_with_oracle(self.database, self.body(oracle))

    def test_changed_order_bitmask_and_nested_status_fall_back(self):
        oracle = self.oracle()
        oracle["trackers"].reverse()
        with self.assertRaises(TrackersRouteUnavailable):
            trackers_json_with_oracle(self.database, self.body(oracle))
        oracle = self.oracle()
        oracle["trackers"][0]["enabled_standard_fields"].reverse()
        with self.assertRaises(TrackersRouteUnavailable):
            trackers_json_with_oracle(self.database, self.body(oracle))
        oracle = self.oracle()
        oracle["trackers"][1]["default_status"]["name"] = "Changed"
        with self.assertRaises(TrackersRouteUnavailable):
            trackers_json_with_oracle(self.database, self.body(oracle))

    def test_changed_database_and_noncanonical_bytes_fall_back(self):
        body = self.body(self.oracle())
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE trackers SET description = 'Changed' WHERE id = 2")
        with self.assertRaises(TrackersRouteUnavailable):
            trackers_json_with_oracle(self.database, body)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE trackers SET description = 'Roadmap work' WHERE id = 2")
        pretty = json.dumps(self.oracle(), indent=2).encode()
        self.assertNotEqual(pretty, trackers_json_with_oracle(self.database, pretty))

    def test_rejects_duplicate_json_keys_nonstandard_values_and_large_body(self):
        for body in (
            b'{"trackers":[],"trackers":[]}',
            b'{"trackers":[NaN]}',
            b'{"trackers":{}}',
            b"x" * (MAX_TRACKERS_JSON_BYTES + 1),
        ):
            with self.subTest(body_length=len(body)), self.assertRaises(
                TrackersRouteUnavailable
            ):
                trackers_json_with_oracle(self.database, body)

    def test_rejects_invalid_bitmasks_oversized_text_and_row_count(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE trackers SET fields_bits = -1 WHERE id = 1")
        with self.assertRaises(TrackersRouteUnavailable):
            tracker_scalars(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE trackers SET fields_bits = 1024 WHERE id = 1")
        with self.assertRaises(TrackersRouteUnavailable):
            tracker_scalars(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "UPDATE trackers SET fields_bits = 0, name = ? WHERE id = 1",
                ("x" * 4097,),
            )
        with self.assertRaises(TrackersRouteUnavailable):
            tracker_scalars(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE trackers SET name = 'Bug' WHERE id = 1")
            database.executemany(
                "INSERT INTO trackers VALUES (?, 'Extra', NULL, 0, NULL, ?)",
                [(identifier, identifier) for identifier in range(3, 258)],
            )
        with self.assertRaises(TrackersRouteUnavailable):
            tracker_scalars(self.database)

    def test_rejects_database_symlink(self):
        link = Path(self.directory.name) / "link.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(TrackersRouteUnavailable):
            tracker_scalars(link)

    def test_ambiguous_or_invalid_position_falls_back_to_rails(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE trackers SET position = 2 WHERE id = 2")
        with self.assertRaisesRegex(TrackersRouteUnavailable, "ambiguous"):
            tracker_scalars(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE trackers SET position = 'invalid' WHERE id = 2")
        with self.assertRaisesRegex(TrackersRouteUnavailable, "position is invalid"):
            tracker_scalars(self.database)

    def approved_values(self):
        first_fields = [field for index, field in enumerate(CORE_FIELDS) if index != 1]
        return [
            "tracker-json-v1", 7, "login_required=0", "rest_api_enabled=1", 2,
            2, 1, "Feature", "Roadmap work", 2, None, None, None,
            len(first_fields), *first_fields,
            1, 2, "Bug", None, 0, 3, 3, "In progress",
            len(CORE_FIELDS), *CORE_FIELDS,
        ]

    def approved_body(self):
        return tracker_approved_json(
            self.database, expected_anonymous_id=7, expected_count=2,
            expected_digest=_approval_digest(self.approved_values()),
        )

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

    def test_approved_body_matches_ordered_rows_and_does_not_write(self):
        self.prepare_approval()
        before = self.database.read_bytes()
        self.assertEqual(trackers_json(self.database), self.approved_body())
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())

    def test_approved_empty_list_has_native_json_shape(self):
        self.prepare_approval()
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DELETE FROM trackers")
        digest = _approval_digest([
            "tracker-json-v1", 7, "login_required=0", "rest_api_enabled=1", 0,
        ])
        self.assertEqual(
            b'{"trackers":[]}',
            tracker_approved_json(
                self.database, expected_anonymous_id=7,
                expected_count=0, expected_digest=digest,
            ),
        )

    def test_approval_rejects_status_settings_principal_and_text_drift(self):
        self.prepare_approval()
        for statement in (
            "UPDATE trackers SET default_status_id = 99 WHERE id = 1",
            "UPDATE settings SET value = '1' WHERE name = 'login_required'",
            "UPDATE users SET status = 1 WHERE id = 7",
            "UPDATE trackers SET name = 'Changed' WHERE id = 2",
        ):
            with closing(sqlite3.connect(self.database)) as database, database:
                database.execute(statement)
            with self.assertRaises(TrackersRouteUnavailable):
                self.approved_body()
            with closing(sqlite3.connect(self.database)) as database, database:
                if "default_status_id" in statement:
                    database.execute("UPDATE trackers SET default_status_id = 3 WHERE id = 1")
                elif "login_required" in statement:
                    database.execute("UPDATE settings SET value = '0' WHERE name = 'login_required'")
                elif "users" in statement:
                    database.execute("UPDATE users SET status = 0 WHERE id = 7")
                else:
                    database.execute("UPDATE trackers SET name = 'Feature' WHERE id = 2")

    def test_approval_rejects_nul_truncation_and_ambiguous_position(self):
        self.prepare_approval()
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE trackers SET name = ? WHERE id = 2", ("A\x00B",))
        with self.assertRaises(TrackersRouteUnavailable):
            self.approved_body()
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE trackers SET name = 'Feature', position = 2 WHERE id = 2")
        with self.assertRaises(TrackersRouteUnavailable):
            self.approved_body()

    def test_approval_detects_wal_and_nullable_bitmask_changes(self):
        self.prepare_approval()
        with closing(sqlite3.connect(self.database)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("UPDATE trackers SET description = 'WAL change' WHERE id = 2")
            writer.commit()
            with self.assertRaises(TrackersRouteUnavailable):
                self.approved_body()
            writer.execute("UPDATE trackers SET description = 'Roadmap work', fields_bits = NULL WHERE id = 1")
            writer.commit()
            with self.assertRaises(TrackersRouteUnavailable):
                self.approved_body()


if __name__ == "__main__":
    unittest.main()
