# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify bounded Project Versions XML against the sealed native shape."""

from __future__ import annotations

import hashlib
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

from python_project_versions_index_xml_route import (  # noqa: E402
    ProjectVersionsIndexXmlUnavailable,
    _digest,
    project_versions_index_xml,
    project_versions_index_xml_builtins_present,
)

HOST = "localhost:39481"
NATIVE_ONE_SHA256 = "b86af266622f74de87d75f8b28baa5d354fa4ff14525e9c4823b185cc23589ac"


class ProjectVersionsIndexXmlRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "versions.sqlite3"
        self.previous_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript(
                """
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (
                  id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT
                );
                CREATE TABLE roles (
                  id INTEGER PRIMARY KEY, builtin INTEGER,
                  permissions TEXT, settings TEXT
                );
                CREATE TABLE projects (
                  id INTEGER PRIMARY KEY, identifier TEXT, name TEXT,
                  status INTEGER, is_public INTEGER, parent_id INTEGER
                );
                CREATE TABLE enabled_modules (
                  id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT
                );
                CREATE TABLE members (
                  id INTEGER PRIMARY KEY, project_id INTEGER, user_id INTEGER
                );
                CREATE TABLE versions (
                  id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT,
                  description TEXT, status TEXT, effective_date TEXT,
                  sharing TEXT, wiki_page_title TEXT, created_on TEXT,
                  updated_on TEXT
                );
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE custom_values (
                  id INTEGER PRIMARY KEY, customized_type TEXT, customized_id INTEGER
                );
                INSERT INTO settings VALUES (1,'login_required','0');
                INSERT INTO settings VALUES (2,'rest_api_enabled','1');
                INSERT INTO users VALUES (4,'AnonymousUser',0,'Anonymous');
                INSERT INTO roles VALUES (2,2,'permissions',NULL);
                INSERT INTO projects VALUES (1,'versions-parity','Versions parity',1,1,NULL);
                INSERT INTO enabled_modules VALUES (1,1,'issue_tracking');
                """
            )
        os.chmod(self.database, 0o600)

    def restore_tz(self):
        if self.previous_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.previous_tz
        time.tzset()

    def insert_versions(self, count):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany(
                "INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?,?)",
                [
                    (index + 1, 1, f"Release {index + 1:02d}",
                     "Roadmap & <milestones>" if index == 0 else "",
                     "open", f"2024-02-{index + 1:02d}", "none",
                     "Roadmap" if index == 0 else None,
                     f"2024-01-01 00:00:{index:02d}",
                     f"2024-01-01 00:00:{index:02d}")
                    for index in range(count)
                ],
            )

    def approval(self, count):
        values = [
            "redmine.versions.index.xml.approval.v1", HOST,
            1, "versions-parity", "Versions parity", 1,
            1, 4, 0, 2, "permissions", None, "1", "0", count,
        ]
        for index in range(count):
            timestamp = f"2024-01-01T00:00:{index:02d}Z"
            values.extend([
                index + 1, f"Release {index + 1:02d}",
                "Roadmap & <milestones>" if index == 0 else "",
                "open", f"2024-02-{index + 1:02d}", "none",
                "Roadmap" if index == 0 else None,
                timestamp, timestamp,
            ])
        return _digest(values)

    def render(self, count, digest=None):
        return project_versions_index_xml(
            self.database, project_id=1, project_identifier="versions-parity",
            expected_digest=digest or self.approval(count), expected_host=HOST,
        )

    def test_zero_and_one_match_native_xml(self):
        self.assertTrue(project_versions_index_xml_builtins_present(self.database))
        empty = self.render(0)
        self.assertEqual(
            empty, b'<?xml version="1.0" encoding="UTF-8"?>'
                   b'<versions total_count="0" type="array"></versions>',
        )
        self.insert_versions(1)
        before = hashlib.sha256(self.database.read_bytes()).hexdigest()
        body = self.render(1)
        self.assertEqual(hashlib.sha256(body).hexdigest(), NATIVE_ONE_SHA256)
        self.assertEqual(hashlib.sha256(self.database.read_bytes()).hexdigest(), before)

    def test_missing_builtin_never_sends_private_marker(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM roles")
        self.assertFalse(project_versions_index_xml_builtins_present(self.database))
        with self.assertRaises(ProjectVersionsIndexXmlUnavailable):
            self.render(0)

    def test_twenty_six_rows_fall_back(self):
        self.insert_versions(26)
        with self.assertRaises(ProjectVersionsIndexXmlUnavailable):
            self.render(26)

    def test_custom_fields_and_digest_drift_fall_back(self):
        self.insert_versions(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO custom_fields VALUES (1,'VersionCustomField')")
        with self.assertRaises(ProjectVersionsIndexXmlUnavailable):
            self.render(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM custom_fields")
        with self.assertRaises(ProjectVersionsIndexXmlUnavailable):
            self.render(1, digest="0" * 64)

    def test_oversized_field_falls_back_before_materialization(self):
        self.insert_versions(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE versions SET description = ?", ("A" * 4097,))
        with self.assertRaises(ProjectVersionsIndexXmlUnavailable):
            self.render(1)

    def test_builtin_ambiguity_and_policy_drift_fall_back(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO roles VALUES (3,2,'permissions',NULL)")
        self.assertFalse(project_versions_index_xml_builtins_present(self.database))
        with self.assertRaises(ProjectVersionsIndexXmlUnavailable):
            self.render(0)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM roles WHERE id = 3")
            db.execute("UPDATE settings SET value = '1' WHERE name = 'login_required'")
        with self.assertRaises(ProjectVersionsIndexXmlUnavailable):
            self.render(0)

    def test_shared_version_and_aggregate_size_fall_back(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "INSERT INTO versions VALUES (1,2,'Shared','', 'open',NULL,'system',"
                "NULL,'2024-01-01 00:00:00','2024-01-01 00:00:00')"
            )
        with self.assertRaises(ProjectVersionsIndexXmlUnavailable):
            self.render(0)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM versions")
        self.insert_versions(25)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE versions SET description = ?", ("A" * 4096,))
        with self.assertRaises(ProjectVersionsIndexXmlUnavailable):
            self.render(25)

    def test_symlink_database_is_rejected_before_read(self):
        link = Path(self.directory.name) / "linked.sqlite3"
        link.symlink_to(self.database)
        self.assertFalse(project_versions_index_xml_builtins_present(link))
        with self.assertRaises(ProjectVersionsIndexXmlUnavailable):
            project_versions_index_xml(
                link, project_id=1, project_identifier="versions-parity",
                expected_digest=self.approval(0), expected_host=HOST,
            )


if __name__ == "__main__":
    unittest.main()
