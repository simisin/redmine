# SPDX-License-Identifier: GPL-2.0-or-later
"""Boundary tests for the read-only SQLite issue shadow."""

import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from redmine_shadow.issues import compare_issue_projection, issue_projection
from redmine_shadow.projects import ShadowError, readonly_snapshot


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools" / "compare_issue_shadow.py"


class IssueShadowTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "test.sqlite3"
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute(
                "CREATE TABLE issues (id INTEGER PRIMARY KEY, subject TEXT, description TEXT, "
                "start_date TEXT, due_date TEXT, done_ratio INTEGER, is_private INTEGER, "
                "estimated_hours REAL, project_id INTEGER, tracker_id INTEGER, "
                "status_id INTEGER, priority_id INTEGER, author_id INTEGER, assigned_to_id INTEGER)"
            )
            connection.execute(
                "INSERT INTO issues VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    7,
                    "Sensitive issue subject",
                    "Sensitive issue description",
                    "2026-12-01",
                    "2026-12-09",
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
            connection.commit()
        self.issue = {
            "id": 7,
            "subject": "Sensitive issue subject",
            "description": "Sensitive issue description",
            "start_date": "2026-12-01",
            "due_date": "2026-12-09",
            "done_ratio": 35,
            "is_private": True,
            "estimated_hours": 2.5,
            "project_id": 1,
            "tracker_id": 2,
            "status_id": 3,
            "priority_id": 4,
            "author_id": 5,
            "assigned_to_id": None,
        }

    def oracle(self):
        rendered = {field: self.issue[field] for field in (
            "id", "subject", "description", "start_date", "due_date",
            "done_ratio", "is_private", "estimated_hours",
        )}
        for key in ("project", "tracker", "status", "priority", "author"):
            rendered[key] = {"id": self.issue[f"{key}_id"], "name": f"Name of {key}"}
        return {"issue": rendered}

    def run_cli(self, oracle):
        return subprocess.run(
            [sys.executable, str(CLI), "--sqlite-snapshot", str(self.database), "--issue-id", "7"],
            input=json.dumps(oracle),
            text=True,
            capture_output=True,
            check=False,
        )

    def test_matching_issue_projection_and_private_snapshot(self):
        before = hashlib.sha256(self.database.read_bytes()).digest()
        names_before = {path.name for path in self.database.parent.iterdir()}
        with readonly_snapshot(self.database) as snapshot:
            with self.assertRaises(sqlite3.OperationalError):
                snapshot.execute("UPDATE issues SET subject = 'changed' WHERE id = 7")
        self.assertEqual(self.issue, issue_projection(self.database, 7))
        result = self.run_cli(self.oracle())
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("14 fields", result.stdout)
        self.assertEqual(before, hashlib.sha256(self.database.read_bytes()).digest())
        self.assertEqual(names_before, {path.name for path in self.database.parent.iterdir()})

    def test_mismatch_reports_field_names_without_private_values(self):
        oracle = self.oracle()
        oracle["issue"]["description"] = "Different secret description"
        oracle["issue"]["tracker"]["id"] = 99
        result = self.run_cli(oracle)
        self.assertEqual(1, result.returncode)
        self.assertIn("description", result.stderr)
        self.assertIn("tracker_id", result.stderr)
        self.assertNotIn("Sensitive issue description", result.stderr)
        self.assertNotIn("Different secret description", result.stderr)

    def test_optional_association_and_exact_types(self):
        oracle = self.oracle()
        self.assertEqual((), compare_issue_projection(self.issue, json.dumps(oracle)))
        oracle["issue"]["assigned_to"] = {"id": 6}
        self.assertEqual(("assigned_to_id",), compare_issue_projection(self.issue, json.dumps(oracle)))
        oracle["issue"].pop("assigned_to")
        oracle["issue"]["is_private"] = 1
        self.assertEqual(("is_private",), compare_issue_projection(self.issue, json.dumps(oracle)))

    def test_invalid_oracle_and_unknown_issue_fail_closed(self):
        with self.assertRaises(ShadowError):
            compare_issue_projection(self.issue, "invalid json")
        with self.assertRaises(ShadowError):
            compare_issue_projection(self.issue, json.dumps({"issues": []}))
        with self.assertRaises(ShadowError):
            issue_projection(self.database, 8)
        with self.assertRaises(ShadowError):
            issue_projection(self.database, 0)
        with self.assertRaises(ShadowError):
            issue_projection(self.database, "7 OR 1=1")
        with self.assertRaises(ShadowError):
            issue_projection(self.database, True)
        nested = "[" * 2000 + "0" + "]" * 2000
        result = subprocess.run(
            [sys.executable, str(CLI), "--sqlite-snapshot", str(self.database), "--issue-id", "7"],
            input=nested,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(2, result.returncode)
        self.assertNotIn("Traceback", result.stderr)

    def test_oversized_oracle_is_rejected_before_parsing(self):
        result = subprocess.run(
            [sys.executable, str(CLI), "--sqlite-snapshot", str(self.database), "--issue-id", "7"],
            input="x" * (1024 * 1024 + 1),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(2, result.returncode)
        self.assertIn("exceeds the comparison limit", result.stderr)


if __name__ == "__main__":
    unittest.main()
