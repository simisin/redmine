# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded, read-only issue JSON candidate."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from redmine_shadow.issues import (  # noqa: E402
    ASSOCIATION_FIELDS as SHADOW_ASSOCIATION_FIELDS,
    SCALAR_FIELDS as SHADOW_SCALAR_FIELDS,
)
from python_issue_route import (  # noqa: E402
    ASSOCIATION_FIELDS,
    SCALAR_FIELDS,
    IssueRouteUnavailable,
    issue_json_with_oracle,
    issue_scalars,
)


class PythonIssueRouteTest(unittest.TestCase):
    def test_projection_fields_remain_aligned_with_issue_shadow(self):
        self.assertEqual(SHADOW_SCALAR_FIELDS, SCALAR_FIELDS)
        self.assertEqual(SHADOW_ASSOCIATION_FIELDS, ASSOCIATION_FIELDS)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "issues.sqlite3"
        self.create_database()

    def create_database(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "CREATE TABLE issues (id INTEGER PRIMARY KEY, subject TEXT, "
                "description TEXT, start_date TEXT, due_date TEXT, "
                "done_ratio INTEGER, is_private INTEGER, estimated_hours REAL, "
                "project_id INTEGER, tracker_id INTEGER, status_id INTEGER, "
                "priority_id INTEGER, author_id INTEGER, assigned_to_id INTEGER)"
            )
            database.execute(
                "INSERT INTO issues VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    7,
                    "A test issue",
                    "A description",
                    "2026-12-01",
                    None,
                    35,
                    1,
                    2.5,
                    1,
                    2,
                    3,
                    4,
                    5,
                    None,
                ),
            )

    def oracle(self):
        issue = {
            key: value
            for key, value in issue_scalars(self.database, 7).items()
            if not key.endswith("_id")
        }
        for key, value in issue_scalars(self.database, 7).items():
            if key.endswith("_id") and value is not None:
                issue[key.removesuffix("_id")] = {"id": value, "name": key}
        return {"issue": issue}

    def test_reads_live_issue_without_writing_database(self):
        before = self.database.read_bytes()
        result = issue_scalars(self.database, 7)
        self.assertEqual(7, result["id"])
        self.assertEqual("A test issue", result["subject"])
        self.assertEqual(True, result["is_private"])
        self.assertEqual(2.5, result["estimated_hours"])
        self.assertEqual(1, result["project_id"])
        self.assertIsNone(result["assigned_to_id"])
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_preserves_plugin_and_optional_fields_byte_for_byte(self):
        oracle = self.oracle()
        oracle["issue"]["plugin_extra"] = {"enabled": True}
        oracle["issue"]["custom_fields"] = [{"id": 2, "value": "ok"}]
        oracle["issue"]["spent_hours"] = 1.5
        body = json.dumps(oracle, ensure_ascii=False, separators=(",", ":")).encode()
        self.assertEqual(body, issue_json_with_oracle(self.database, 7, body))

    def test_scalar_and_association_mismatch_falls_back(self):
        oracle = self.oracle()
        oracle["issue"]["subject"] = "Changed by a plugin"
        with self.assertRaises(IssueRouteUnavailable):
            issue_json_with_oracle(self.database, 7, json.dumps(oracle).encode())
        oracle = self.oracle()
        oracle["issue"]["tracker"]["id"] = 99
        with self.assertRaises(IssueRouteUnavailable):
            issue_json_with_oracle(self.database, 7, json.dumps(oracle).encode())

    def test_missing_invalid_and_huge_issue_ids_are_unavailable(self):
        for issue_id in (0, True, 8, 2**63):
            with self.subTest(issue_id=issue_id), self.assertRaises(IssueRouteUnavailable):
                issue_scalars(self.database, issue_id)

    def test_rejects_symlink_writable_parent_and_fifo_replacement(self):
        alias = self.database.with_name("alias.sqlite3")
        alias.symlink_to(self.database)
        with self.assertRaises(IssueRouteUnavailable):
            issue_scalars(alias, 7)
        directory = self.database.parent
        directory.chmod(0o777)
        try:
            with self.assertRaises(IssueRouteUnavailable):
                issue_scalars(self.database, 7)
        finally:
            directory.chmod(0o700)

        backup = self.database.with_name("backup.sqlite3")
        real_open = os.open

        def swap_before_open(path, flags, *args, **kwargs):
            self.assertTrue(flags & os.O_NONBLOCK)
            self.database.rename(backup)
            os.mkfifo(self.database)
            return real_open(path, flags, *args, **kwargs)

        try:
            with (
                patch("python_project_route.os.open", side_effect=swap_before_open),
                self.assertRaises(IssueRouteUnavailable),
            ):
                issue_scalars(self.database, 7)
        finally:
            self.database.unlink(missing_ok=True)
            backup.rename(self.database)

    def test_rejects_unsupported_text_date_and_estimate(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE issues SET subject = ? WHERE id = 7", ("x" * 65537,))
        with self.assertRaises(IssueRouteUnavailable):
            issue_scalars(self.database, 7)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "UPDATE issues SET subject = 'ok', start_date = 'not-a-date' WHERE id = 7"
            )
        with self.assertRaises(IssueRouteUnavailable):
            issue_scalars(self.database, 7)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "UPDATE issues SET start_date = NULL, estimated_hours = 'NaN' WHERE id = 7"
            )
        with self.assertRaises(IssueRouteUnavailable):
            issue_scalars(self.database, 7)

    def test_rejects_duplicate_keys_nonstandard_values_and_oversized_json(self):
        for body in (
            b'{"issue":{},"issue":{}}',
            b'{"issue":{"done_ratio":NaN}}',
            b'{"issue":',
            b"x" * (64 * 1024 + 1),
        ):
            with self.subTest(body_length=len(body)), self.assertRaises(
                IssueRouteUnavailable
            ):
                issue_json_with_oracle(self.database, 7, body)


if __name__ == "__main__":
    unittest.main()
