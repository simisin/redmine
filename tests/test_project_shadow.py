# SPDX-License-Identifier: GPL-2.0-or-later
"""Boundary tests for the read-only SQLite project shadow."""

import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from redmine_shadow.projects import (
    ShadowError,
    compare_project_projection,
    project_projection,
    readonly_snapshot,
)


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools" / "compare_project_shadow.py"


class ProjectShadowTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "test.sqlite3"
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute(
                "CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, identifier TEXT, "
                "description TEXT, homepage TEXT, status INTEGER, is_public INTEGER, "
                "inherit_members INTEGER)"
            )
            connection.execute(
                "INSERT INTO projects VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (1, "Sensitive project value", "project-one", None, "", 1, 1, 0),
            )
            connection.commit()
        self.project = {
            "id": 1,
            "name": "Sensitive project value",
            "identifier": "project-one",
            "description": None,
            "homepage": "",
            "status": 1,
            "is_public": True,
            "inherit_members": False,
        }

    def test_snapshot_is_read_only_and_does_not_change_source(self):
        before = hashlib.sha256(self.database.read_bytes()).digest()
        names_before = {path.name for path in self.database.parent.iterdir()}
        with readonly_snapshot(self.database) as snapshot:
            with self.assertRaises(sqlite3.OperationalError):
                snapshot.execute("UPDATE projects SET name = 'changed' WHERE id = 1")
        self.assertEqual(self.project, project_projection(self.database, 1))
        self.assertEqual(before, hashlib.sha256(self.database.read_bytes()).digest())
        self.assertEqual(names_before, {path.name for path in self.database.parent.iterdir()})

    def test_serialized_wal_snapshot_does_not_touch_live_source(self):
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.commit()
            snapshot_path = Path(self.directory.name) / "snapshot.sqlite3"
            snapshot_path.write_bytes(connection.serialize())

            sources = [self.database, Path(f"{self.database}-wal"), Path(f"{self.database}-shm")]
            before = {
                path: (hashlib.sha256(path.read_bytes()).digest(), path.stat().st_mtime_ns)
                for path in sources
            }
            self.assertEqual(self.project, project_projection(snapshot_path, 1))
            self.assertEqual(
                before,
                {
                    path: (hashlib.sha256(path.read_bytes()).digest(), path.stat().st_mtime_ns)
                    for path in sources
                },
            )
            self.assertFalse(Path(f"{snapshot_path}-wal").exists())
            self.assertFalse(Path(f"{snapshot_path}-shm").exists())

            with self.assertRaisesRegex(ShadowError, "must be self-contained"):
                project_projection(self.database, 1)

    def test_mismatch_reports_field_names_only(self):
        oracle = {"project": dict(self.project, name="Different private value")}
        mismatches = compare_project_projection(self.project, json.dumps(oracle))
        self.assertEqual(("name",), mismatches)

        process = subprocess.run(
            [sys.executable, str(CLI), "--sqlite-snapshot", str(self.database), "--project-id", "1"],
            input=json.dumps(oracle),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(1, process.returncode)
        self.assertIn("name", process.stderr)
        self.assertNotIn("Sensitive project value", process.stderr)
        self.assertNotIn("Different private value", process.stderr)

    def test_invalid_oracle_and_unknown_id_fail_closed(self):
        with self.assertRaises(ShadowError):
            compare_project_projection(self.project, "not json")
        nested = "[" * 2000 + "0" + "]" * 2000
        with self.assertRaises(ShadowError):
            compare_project_projection(self.project, nested)
        process = subprocess.run(
            [sys.executable, str(CLI), "--sqlite-snapshot", str(self.database), "--project-id", "1"],
            input=nested,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(2, process.returncode)
        self.assertNotIn("Traceback", process.stderr)
        with self.assertRaises(ShadowError):
            compare_project_projection(self.project, json.dumps({"projects": []}))
        with self.assertRaises(ShadowError):
            project_projection(self.database, 2)
        with self.assertRaises(ShadowError):
            project_projection(self.database, -1)

    def test_matching_oracle_succeeds(self):
        process = subprocess.run(
            [sys.executable, str(CLI), "--sqlite-snapshot", str(self.database), "--project-id", "1"],
            input=json.dumps({"project": self.project}),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(0, process.returncode, process.stderr)
        self.assertIn("8 fields", process.stdout)


if __name__ == "__main__":
    unittest.main()
