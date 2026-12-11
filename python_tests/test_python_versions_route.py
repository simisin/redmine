# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify the guarded project versions renderer and its Rails fallback boundary."""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_versions_route import (  # noqa: E402
    MAX_GLOBAL_VERSIONS, VersionsRouteUnavailable, _digest, versions_json,
)


class PythonVersionsRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "versions.sqlite3"
        self.old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, admin INTEGER);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, identifier TEXT, name TEXT, status INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE versions (
                    id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, description TEXT,
                    status TEXT, effective_date TEXT, sharing TEXT, wiki_page_title TEXT,
                    created_on TEXT, updated_on TEXT
                );
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'User', 1, 1);
                INSERT INTO projects VALUES (1, 'ecookbook', 'Roadmap & <One>', 1);
                INSERT INTO enabled_modules VALUES (4, 1, 'issue_tracking');
                INSERT INTO versions VALUES (
                    2, 1, 'Release 日本語', 'Milestone & <>', 'open', '2026-12-31',
                    'none', 'Roadmap', '2026-12-11 00:00:00', '2026-12-11 01:00:00'
                );
            """)

    def restore_tz(self):
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()

    @staticmethod
    def digest(identifier="ecookbook"):
        return _digest((
            1, identifier, "Roadmap & <One>", 1, 4, 7, 1,
            2, 1, "Release 日本語", "Milestone & <>", "open", "2026-12-31",
            "none", "Roadmap", "2026-12-11T00:00:00Z", "2026-12-11T01:00:00Z",
        ))

    def render(self, digest=None, identifier="ecookbook"):
        return versions_json(
            self.database, identifier, expected_project_id=1,
            expected_admin_id=7, expected_digest=digest or self.digest(),
        )

    def test_renders_ordered_core_json_without_writing_or_leaking_fields(self):
        before = self.database.read_bytes()
        body = self.render()
        self.assertEqual(
            ["versions", "total_count"], list(json.loads(body))
        )
        version = json.loads(body)["versions"][0]
        self.assertEqual(2, version["id"])
        self.assertEqual("2026-12-31", version["due_date"])
        self.assertEqual("2026-12-11T00:00:00Z", version["created_on"])
        self.assertIn(b"\\u0026 \\u003cOne\\u003e", body)
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())

    def test_declines_mutable_data_and_authorization_races(self):
        cases = (
            "UPDATE versions SET name = 'Changed' WHERE id = 2",
            "UPDATE versions SET sharing = 'system' WHERE id = 2",
            "INSERT INTO versions VALUES (3, 1, 'New', NULL, 'open', NULL, 'none', NULL, NULL, NULL)",
            "INSERT INTO custom_fields VALUES (1, 'VersionCustomField')",
            "UPDATE settings SET value = '0' WHERE id = 1",
            "UPDATE users SET admin = 0 WHERE id = 7",
            "UPDATE projects SET status = 9 WHERE id = 1",
            "DELETE FROM enabled_modules WHERE id = 4",
        )
        original_database = self.database
        for index, statement in enumerate(cases):
            with self.subTest(statement=statement):
                self.database = Path(self.directory.name) / f"candidate-{index}.sqlite3"
                shutil.copyfile(original_database, self.database)
                with closing(sqlite3.connect(self.database)) as database, database:
                    database.execute(statement)
                with self.assertRaises(VersionsRouteUnavailable):
                    self.render()
        self.database = original_database

    def test_declines_global_sharing_and_excess_global_rows(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "INSERT INTO versions VALUES (3, 99, 'Other', NULL, 'open', NULL, "
                "'system', NULL, NULL, NULL)"
            )
        with self.assertRaises(VersionsRouteUnavailable):
            self.render()
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DELETE FROM versions WHERE id = 3")
            database.executemany(
                "INSERT INTO versions VALUES (?, 99, 'Other', NULL, 'open', NULL, "
                "'none', NULL, NULL, NULL)",
                [(index + 100,) for index in range(MAX_GLOBAL_VERSIONS)],
            )
        with self.assertRaisesRegex(VersionsRouteUnavailable, "sharing"):
            self.render()

    def test_declines_invalid_path_time_and_sqlite_identity(self):
        for identifier in ("123", "ECookBook", "a" * 101, "e%63ookbook"):
            with self.subTest(identifier=identifier), self.assertRaises(VersionsRouteUnavailable):
                self.render(identifier=identifier)
        with self.assertRaises(VersionsRouteUnavailable):
            self.render(digest="F" * 64)
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        with self.assertRaisesRegex(VersionsRouteUnavailable, "UTC"):
            self.render()
        os.environ["TZ"] = "UTC"
        time.tzset()
        link = Path(self.directory.name) / "linked.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(VersionsRouteUnavailable):
            versions_json(
                link, "ecookbook", expected_project_id=1,
                expected_admin_id=7, expected_digest=self.digest(),
            )

    def test_accepts_valid_numeric_prefix_and_maximum_identifier_length(self):
        for identifier in ("1a", "a" * 100):
            with self.subTest(identifier=identifier):
                with closing(sqlite3.connect(self.database)) as database, database:
                    database.execute(
                        "UPDATE projects SET identifier = ? WHERE id = 1", (identifier,)
                    )
                body = self.render(digest=self.digest(identifier), identifier=identifier)
                self.assertEqual(1, json.loads(body)["total_count"])

    def test_declines_unsupported_timestamp_or_text(self):
        original_database = self.database
        for index, statement in enumerate((
            "UPDATE versions SET created_on = '2026-12-11 00:00:00.123456' WHERE id = 2",
            "UPDATE versions SET effective_date = '2026-99-99' WHERE id = 2",
            "UPDATE versions SET description = '" + ("x" * 4100) + "' WHERE id = 2",
        )):
            with self.subTest(statement=statement[:80]):
                self.database = Path(self.directory.name) / f"invalid-{index}.sqlite3"
                shutil.copyfile(original_database, self.database)
                with closing(sqlite3.connect(self.database)) as database, database:
                    database.execute(statement)
                with self.assertRaises(VersionsRouteUnavailable):
                    self.render()
        self.database = original_database
