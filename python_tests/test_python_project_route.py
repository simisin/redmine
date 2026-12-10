# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the bounded read-only SQLite project response candidate."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_project_route import (
    ProjectRouteUnavailable,
    project_json,
    project_json_with_oracle,
)


def create_project_database(path: Path) -> None:
    with closing(sqlite3.connect(path)) as database, database:
        database.execute(
            "CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, "
            "identifier TEXT, description TEXT, homepage TEXT, status INTEGER, "
            "is_public INTEGER, inherit_members INTEGER, created_on TEXT, "
            "updated_on TEXT)"
        )
        database.execute(
            "INSERT INTO projects VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                "Example",
                "example",
                "A project",
                "https://example.test/",
                1,
                1,
                0,
                "2026-12-10 00:00:00",
                "2026-12-10 00:01:00",
            ),
        )


class PythonProjectRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "project.sqlite3"
        create_project_database(self.database)

    def tearDown(self):
        self.directory.cleanup()

    def test_builds_simple_project_json_without_modifying_database(self):
        before = self.database.read_bytes()
        payload = json.loads(project_json(self.database, 1))

        def local_timestamp_as_utc(minute: int) -> str:
            epoch = time.mktime((2026, 12, 10, 0, minute, 0, 0, 0, -1))
            return (
                datetime.fromtimestamp(epoch, UTC)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z")
            )

        self.assertEqual(
            {
                "project": {
                    "id": 1,
                    "name": "Example",
                    "identifier": "example",
                    "description": "A project",
                    "homepage": "https://example.test/",
                    "status": 1,
                    "is_public": True,
                    "inherit_members": False,
                    "created_on": local_timestamp_as_utc(0),
                    "updated_on": local_timestamp_as_utc(1),
                }
            },
            payload,
        )
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_converts_process_local_sqlite_timestamps_to_utc(self):
        script = (
            "import json, sys\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from python_project_route import project_json\n"
            "print(json.loads(project_json(Path(sys.argv[2]), 1))['project']['created_on'])\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(ROOT / "tools"), str(self.database)],
            check=True,
            capture_output=True,
            text=True,
            env={**os.environ, "TZ": "JST-9"},
        )
        self.assertEqual("2026-12-09T15:00:00Z", result.stdout.strip())

    def test_missing_invalid_and_huge_projects_are_unavailable(self):
        for project_id in (0, True, 2, 2**63):
            with (
                self.subTest(project_id=project_id),
                self.assertRaises(ProjectRouteUnavailable),
            ):
                project_json(self.database, project_id)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "UPDATE projects SET description = ? WHERE id = 1", ("x" * 65537,)
            )
        with self.assertRaises(ProjectRouteUnavailable):
            project_json(self.database, 1)

    def test_refuses_symlink_and_inactive_wal_database(self):
        alias = Path(self.directory.name) / "alias.sqlite3"
        alias.symlink_to(self.database)
        with self.assertRaises(ProjectRouteUnavailable):
            project_json(alias, 1)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("PRAGMA journal_mode=WAL")
        with self.assertRaises(ProjectRouteUnavailable):
            project_json(self.database, 1)

    def test_refuses_writable_parent_directory(self):
        directory = Path(self.directory.name)
        directory.chmod(0o777)
        try:
            with self.assertRaises(ProjectRouteUnavailable):
                project_json(self.database, 1)
        finally:
            directory.chmod(0o700)

    def test_fifo_replacement_cannot_block_header_read(self):
        backup = Path(self.directory.name) / "backup.sqlite3"
        real_open = os.open

        def swap_before_open(path, flags, *args, **kwargs):
            self.assertTrue(flags & os.O_NONBLOCK)
            self.assertTrue(flags & os.O_NOFOLLOW)
            self.database.rename(backup)
            os.mkfifo(self.database)
            return real_open(path, flags, *args, **kwargs)

        try:
            with (
                patch("python_project_route.os.open", side_effect=swap_before_open),
                self.assertRaises(ProjectRouteUnavailable),
            ):
                project_json(self.database, 1)
        finally:
            self.database.unlink(missing_ok=True)
            backup.rename(self.database)

    def test_reads_active_wal_database_with_existing_sidecars(self):
        with closing(sqlite3.connect(self.database)) as database:
            database.execute("PRAGMA journal_mode=WAL")
            database.execute("UPDATE projects SET homepage = homepage WHERE id = 1")
            database.commit()
            self.assertTrue(Path(f"{self.database}-wal").exists())
            self.assertTrue(Path(f"{self.database}-shm").exists())
            self.assertEqual(
                1, json.loads(project_json(self.database, 1))["project"]["id"]
            )

    def test_refuses_non_sqlite_and_fractional_timestamp(self):
        self.database.write_bytes(b"not a database")
        with self.assertRaises(ProjectRouteUnavailable):
            project_json(self.database, 1)
        self.database.unlink()
        create_project_database(self.database)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "UPDATE projects SET updated_on = ? WHERE id = 1",
                ("2026-12-10 00:01:00.123",),
            )
        with self.assertRaises(ProjectRouteUnavailable):
            project_json(self.database, 1)

    def test_oracle_extension_fields_are_preserved_when_scalars_match(self):
        original = json.loads(project_json(self.database, 1))
        original["project"]["custom_fields"] = [
            {"id": 3, "name": "Development status", "value": None}
        ]
        oracle = json.dumps(original, separators=(",", ":")).encode()
        self.assertEqual(oracle, project_json_with_oracle(self.database, 1, oracle))

    def test_oracle_scalar_mismatch_and_malformed_json_are_unavailable(self):
        original = json.loads(project_json(self.database, 1))
        original["project"]["name"] = "Altered by Rails"
        with self.assertRaises(ProjectRouteUnavailable):
            project_json_with_oracle(self.database, 1, json.dumps(original).encode())
        for body in (
            b'{"project":{},"project":{}}',
            b'{"project":{"status":NaN}}',
            b'{"project":',
        ):
            with self.subTest(body=body), self.assertRaises(ProjectRouteUnavailable):
                project_json_with_oracle(self.database, 1, body)
