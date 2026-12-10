# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded issue status list candidate against live SQLite data."""

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_issue_status_route import (  # noqa: E402
    IssueStatusRouteUnavailable,
    issue_status_json_with_oracle,
    issue_status_scalars,
)


class PythonIssueStatusRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "statuses.sqlite3"
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "CREATE TABLE issue_statuses (id INTEGER PRIMARY KEY, name TEXT, "
                "is_closed INTEGER, description TEXT, position INTEGER)"
            )
            database.executemany(
                "INSERT INTO issue_statuses VALUES (?, ?, ?, ?, ?)",
                [
                    (1, "New", 0, None, 2),
                    (2, "Resolved", 1, "Ready for review", 1),
                ],
            )

    def oracle(self):
        return {
            "issue_statuses": [
                {
                    "id": 2,
                    "name": "Resolved",
                    "is_closed": True,
                    "description": "Ready for review",
                },
                {"id": 1, "name": "New", "is_closed": False, "description": None},
            ]
        }

    def body(self, value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()

    def test_reads_ordered_live_rows_without_writing_database(self):
        before = self.database.read_bytes()
        self.assertEqual(self.oracle()["issue_statuses"], issue_status_scalars(self.database))
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_preserves_plugin_and_top_level_fields(self):
        oracle = self.oracle()
        oracle["issue_statuses"][0]["plugin_label"] = "Extended"
        oracle["plugin_version"] = 3
        body = self.body(oracle)
        self.assertEqual(body, issue_status_json_with_oracle(self.database, body))

    def test_rejects_changed_order_and_value(self):
        oracle = self.oracle()
        oracle["issue_statuses"].reverse()
        with self.assertRaises(IssueStatusRouteUnavailable):
            issue_status_json_with_oracle(self.database, self.body(oracle))
        oracle = self.oracle()
        oracle["issue_statuses"][0]["is_closed"] = False
        with self.assertRaises(IssueStatusRouteUnavailable):
            issue_status_json_with_oracle(self.database, self.body(oracle))
        oracle = self.oracle()
        del oracle["issue_statuses"][0]["description"]
        with self.assertRaises(IssueStatusRouteUnavailable):
            issue_status_json_with_oracle(self.database, self.body(oracle))

    def test_rejects_duplicate_json_keys_and_nonstandard_values(self):
        for body in (
            b'{"issue_statuses":[],"issue_statuses":[]}',
            b'{"issue_statuses":[NaN]}',
            b'{"issue_statuses":{}}',
        ):
            with self.subTest(body=body), self.assertRaises(IssueStatusRouteUnavailable):
                issue_status_json_with_oracle(self.database, body)

    def test_rejects_invalid_database_values(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE issue_statuses SET is_closed = 2 WHERE id = 1")
        with self.assertRaises(IssueStatusRouteUnavailable):
            issue_status_scalars(self.database)

    def test_rejects_large_fields_and_row_count(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE issue_statuses SET name = ? WHERE id = 1", ("x" * 65537,))
        with self.assertRaises(IssueStatusRouteUnavailable):
            issue_status_scalars(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE issue_statuses SET name = 'New' WHERE id = 1")
            database.executemany(
                "INSERT INTO issue_statuses VALUES (?, 'Extra', 0, NULL, ?)",
                [(identifier, identifier) for identifier in range(3, 258)],
            )
        with self.assertRaises(IssueStatusRouteUnavailable):
            issue_status_scalars(self.database)

    def test_rejects_database_symlink(self):
        link = Path(self.directory.name) / "link.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(IssueStatusRouteUnavailable):
            issue_status_scalars(link)


if __name__ == "__main__":
    unittest.main()
