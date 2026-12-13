# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the bounded, read-only time-entry index comparison."""

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_time_entry_index_shadow import (
    TimeEntryIndexShadowUnavailable,
    time_entry_index_shadow_json,
)


class TimeEntryIndexShadowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "time-entries.sqlite3"
        previous_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz() -> None:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

        self.addCleanup(restore_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT,
                    status INTEGER, is_public INTEGER, parent_id INTEGER);
                INSERT INTO projects VALUES (3, 'Sample project', 1, 1, NULL);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY,
                    project_id INTEGER, name TEXT);
                INSERT INTO enabled_modules VALUES (1, 3, 'time_tracking');
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT,
                    status INTEGER, firstname TEXT, lastname TEXT);
                INSERT INTO users VALUES (4, 'User', 1, 'Alice', 'Example');
                CREATE TABLE enumerations (id INTEGER PRIMARY KEY, type TEXT,
                    name TEXT, active INTEGER, project_id INTEGER);
                INSERT INTO enumerations VALUES (2, 'TimeEntryActivity', 'Design', 1, NULL);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE custom_values (id INTEGER PRIMARY KEY,
                    customized_type TEXT, customized_id INTEGER);
                CREATE TABLE time_entries (id INTEGER PRIMARY KEY, project_id INTEGER,
                    issue_id INTEGER, user_id INTEGER, activity_id INTEGER,
                    hours REAL, comments TEXT, spent_on TEXT, created_on TEXT,
                    updated_on TEXT);
            """)

    def insert_entries(self, count: int) -> list[int]:
        with closing(sqlite3.connect(self.database)) as db, db:
            for identifier in range(1, count + 1):
                db.execute(
                    "INSERT INTO time_entries VALUES (?, 3, NULL, 4, 2, 1.5, ?, ?, ?, ?)",
                    (identifier, "Sea & <tag> 日本語" if identifier == 1 else "Work",
                     f"2026-12-{identifier:02d}",
                     f"2026-12-{identifier:02d} 00:00:00",
                     f"2026-12-{identifier:02d} 01:00:00"),
                )
        return list(range(count, 0, -1))

    def oracle(self, ids: list[int]) -> bytes:
        entries = []
        for identifier in ids:
            day = f"2026-12-{identifier:02d}"
            entries.append({
                "id": identifier,
                "project": {"id": 3, "name": "Sample project"},
                "user": {"id": 4, "name": "Alice Example"},
                "activity": {"id": 2, "name": "Design"},
                "hours": 1.5,
                "comments": "Sea & <tag> 日本語" if identifier == 1 else "Work",
                "spent_on": day,
                "created_on": f"{day}T00:00:00Z",
                "updated_on": f"{day}T01:00:00Z",
            })
        rendered = json.dumps(
            {"time_entries": entries, "total_count": len(ids), "offset": 0, "limit": 25},
            ensure_ascii=False, separators=(",", ":"),
        )
        for character, escape in (("&", "\\u0026"), ("<", "\\u003c"),
                                  (">", "\\u003e")):
            rendered = rendered.replace(character, escape)
        return rendered.encode("utf-8")

    def test_empty_one_and_full_first_page_match_without_writes(self) -> None:
        for count in (0, 1, 25):
            with self.subTest(count=count):
                if count:
                    self.insert_entries(count)
                before = self.database.read_bytes()
                body = self.oracle(list(range(count, 0, -1)))
                self.assertEqual(body, time_entry_index_shadow_json(self.database, body))
                self.assertEqual(before, self.database.read_bytes())
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("DELETE FROM time_entries")

    def test_changed_value_or_unsupported_row_fails_closed(self) -> None:
        self.insert_entries(1)
        body = self.oracle([1])
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE time_entries SET comments = 'Changed' WHERE id = 1")
        with self.assertRaisesRegex(TimeEntryIndexShadowUnavailable, "differs from Rails"):
            time_entry_index_shadow_json(self.database, body)

        for statement in (
            "UPDATE time_entries SET issue_id = 7 WHERE id = 1",
            "UPDATE time_entries SET issue_id = NULL, hours = 1.1 WHERE id = 1",
        ):
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute(statement)
            with self.assertRaises(TimeEntryIndexShadowUnavailable):
                time_entry_index_shadow_json(self.database, body)

        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE time_entries SET hours = 1.5 WHERE id = 1")
            db.execute("UPDATE time_entries SET comments = 'Sea & <tag> 日本語' WHERE id = 1")
            db.execute("INSERT INTO custom_values VALUES (1, 'TimeEntry', 1)")
        with self.assertRaisesRegex(TimeEntryIndexShadowUnavailable, "custom values"):
            time_entry_index_shadow_json(self.database, body)

        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM custom_values")
            db.execute("INSERT INTO custom_fields VALUES (1, 'TimeEntryCustomField')")
        with self.assertRaisesRegex(TimeEntryIndexShadowUnavailable, "custom fields"):
            time_entry_index_shadow_json(self.database, body)

    def test_malformed_oracle_and_ambiguous_order_fail_closed(self) -> None:
        for body in (
            b"{}", b'{"time_entries":[],"total_count":1,"offset":0,"limit":25}',
            b'{"time_entries":[],"time_entries":[],"total_count":0,"offset":0,"limit":25}',
            b'{"time_entries":[],"total_count":0,"offset":0,"limit":999999999999999999999}',
            b" " * (128 * 1024 + 1),
        ):
            with self.subTest(body=body[:40]):
                with self.assertRaises(TimeEntryIndexShadowUnavailable):
                    time_entry_index_shadow_json(self.database, body)

        self.insert_entries(2)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE time_entries SET spent_on = '2026-12-02', "
                       "created_on = '2026-12-02 00:00:00' WHERE id = 1")
        with self.assertRaisesRegex(TimeEntryIndexShadowUnavailable, "ambiguous"):
            time_entry_index_shadow_json(self.database, self.oracle([2, 1]))

    def test_more_than_one_default_page_is_unsupported(self) -> None:
        ids = self.insert_entries(26)
        with self.assertRaisesRegex(TimeEntryIndexShadowUnavailable, "Oracle page is unsupported"):
            time_entry_index_shadow_json(self.database, self.oracle(ids))


if __name__ == "__main__":
    unittest.main()
