# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify private files approvals against bounded, read-only SQLite snapshots."""

import hashlib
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
from python_files_index_shadow import FilesIndexShadowUnavailable, files_index_certified_json


class FilesIndexCertificationTest(unittest.TestCase):
    ORIGIN = "https://example.test:8443"
    PREFIX = "X-Redmine-Python-Files-Index-"

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "files.sqlite3"
        saved_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz() -> None:
            if saved_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = saved_tz
            time.tzset()

        self.addCleanup(restore_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE projects (id INTEGER PRIMARY KEY, status INTEGER,
                    is_public INTEGER, parent_id INTEGER);
                INSERT INTO projects VALUES (3, 1, 1, NULL);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                INSERT INTO enabled_modules VALUES (7, 3, 'files');
                CREATE TABLE versions (id INTEGER PRIMARY KEY, project_id INTEGER);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    firstname TEXT, lastname TEXT);
                INSERT INTO users VALUES (2, 'AnonymousUser', 0, '', 'Anonymous');
                INSERT INTO users VALUES (4, 'User', 1, 'Alice &', 'Example');
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                    permissions TEXT, settings TEXT, issues_visibility TEXT,
                    time_entries_visibility TEXT);
                INSERT INTO roles VALUES (5, 2, '--- view_files', NULL, 'all', 'all');
                CREATE TABLE members (user_id INTEGER);
                CREATE TABLE settings (name TEXT, value TEXT);
                INSERT INTO settings VALUES ('login_required', '0');
                INSERT INTO settings VALUES ('rest_api_enabled', '1');
                INSERT INTO settings VALUES ('user_format', 'firstname_lastname');
                CREATE TABLE attachments (id INTEGER PRIMARY KEY, container_id INTEGER,
                    container_type TEXT, filename TEXT, filesize INTEGER,
                    content_type TEXT, description TEXT, digest TEXT,
                    downloads INTEGER, author_id INTEGER, created_on TEXT);
            """)

    def insert_files(self, count: int) -> None:
        with closing(sqlite3.connect(self.database)) as db, db:
            for identifier in range(1, count + 1):
                db.execute(
                    "INSERT INTO attachments VALUES (?, 3, 'Project', ?, 320, "
                    "'application/octet-stream', ?, ?, 0, 4, '2026-12-13 00:00:00')",
                    (identifier, f"file_{identifier:02}.zip",
                     "Sea & <tag> 日本語" if identifier == 1 else None, "a" * 32),
                )

    def expected_file(self, identifier: int) -> dict[str, object]:
        filename = f"file_{identifier:02}.zip"
        return {
            "id": identifier, "filename": filename, "filesize": 320,
            "content_type": "application/octet-stream",
            "description": "Sea & <tag> 日本語" if identifier == 1 else None,
            "content_url": f"{self.ORIGIN}/attachments/download/{identifier}/{filename}",
            "author": {"id": 4, "name": "Alice & Example"},
            "created_on": "2026-12-13T00:00:00Z", "digest": "a" * 32,
            "downloads": 0,
        }

    def expected_body(self, count: int) -> bytes:
        rendered = json.dumps(
            {"files": [self.expected_file(identifier) for identifier in range(1, count + 1)]},
            ensure_ascii=False, separators=(",", ":"),
        )
        for character, escape in (
            ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
        ):
            rendered = rendered.replace(character, escape)
        return rendered.encode("utf-8")

    @staticmethod
    def digest(values: list[object]) -> str:
        encoded = bytearray()
        for value in values:
            if value is None:
                encoded.extend(b"N:")
            elif type(value) is int:
                encoded.extend(f"I{value}:".encode("ascii"))
            elif type(value) is str:
                part = value.encode("utf-8")
                encoded.extend(f"S{len(part)}:".encode("ascii") + part)
            else:
                raise AssertionError("Unexpected fixture value")
        return hashlib.sha256(encoded).hexdigest()

    def approval(self, count: int) -> dict[str, str]:
        values: list[object] = [
            "files-index-v1", 2, 0, "Anonymous", 5, "--- view_files", None,
            "all", "all", "0", "1", "firstname_lastname", 3, 1, 1, 7,
            self.ORIGIN, count,
        ]
        for identifier in range(1, count + 1):
            file = self.expected_file(identifier)
            values.extend([
                file["id"], file["filename"], file["filesize"], file["content_type"],
                file["description"], file["content_url"], 4, "Alice & Example",
                file["created_on"], file["digest"], file["downloads"],
            ])
        headers = {
            "Preflight": "approved", "IDs": ",".join(str(i) for i in range(1, count + 1)),
            "Count": str(count), "Project-ID": "3", "Anonymous-ID": "2",
            "Role-ID": "5", "Origin": self.ORIGIN, "Digest": self.digest(values),
        }
        return {self.PREFIX + name: value for name, value in headers.items()}

    def certify(self, approval: dict[str, str]) -> bytes:
        return files_index_certified_json(self.database, 3, self.ORIGIN, approval)

    def test_empty_one_and_full_page_match_without_disk_columns_or_writes(self) -> None:
        for count in (0, 1, 25):
            with self.subTest(count=count):
                self.insert_files(count)
                before = self.database.read_bytes()
                self.assertEqual(self.expected_body(count), self.certify(self.approval(count)))
                self.assertEqual(before, self.database.read_bytes())
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("DELETE FROM attachments")

    def test_selection_value_and_policy_drift_fail_closed(self) -> None:
        self.insert_files(1)
        approval = self.approval(1)
        for statement, restore in (
            ("UPDATE attachments SET description = 'Changed' WHERE id = 1",
             "UPDATE attachments SET description = 'Sea & <tag> 日本語' WHERE id = 1"),
            ("UPDATE attachments SET filesize = '320x' WHERE id = 1",
             "UPDATE attachments SET filesize = 320 WHERE id = 1"),
            ("UPDATE projects SET is_public = 0 WHERE id = 3",
             "UPDATE projects SET is_public = 1 WHERE id = 3"),
            ("UPDATE projects SET is_public = '1x' WHERE id = 3",
             "UPDATE projects SET is_public = 1 WHERE id = 3"),
            ("UPDATE roles SET permissions = '--- no_view_files' WHERE id = 5",
             "UPDATE roles SET permissions = '--- view_files' WHERE id = 5"),
            ("UPDATE roles SET permissions = CAST('--- view_files' AS BLOB) WHERE id = 5",
             "UPDATE roles SET permissions = '--- view_files' WHERE id = 5"),
            ("UPDATE settings SET value = '0' WHERE name = 'rest_api_enabled'",
             "UPDATE settings SET value = '1' WHERE name = 'rest_api_enabled'"),
            ("INSERT INTO versions VALUES (9, 3)",
             "DELETE FROM versions WHERE id = 9"),
            ("INSERT INTO enabled_modules VALUES (8, 3, 'files')",
             "DELETE FROM enabled_modules WHERE id = 8"),
        ):
            with self.subTest(statement=statement):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(statement)
                with self.assertRaises(FilesIndexShadowUnavailable):
                    self.certify(approval)
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(restore)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM attachments")
        self.insert_files(26)
        with self.assertRaises(FilesIndexShadowUnavailable):
            self.certify(self.approval(25))

    def test_headers_and_origin_must_be_exact(self) -> None:
        self.insert_files(1)
        approval = self.approval(1)
        for mutation in (
            {"Digest": "0" * 64}, {"IDs": "01"}, {"Count": "01"},
            {"Origin": "https://other.example.test"}, {"Preflight": "denied"},
        ):
            with self.subTest(mutation=mutation):
                changed = approval | {self.PREFIX + key: value for key, value in mutation.items()}
                with self.assertRaises(FilesIndexShadowUnavailable):
                    self.certify(changed)
        with self.assertRaises(FilesIndexShadowUnavailable):
            self.certify(approval | {"Extra": "header"})
        with self.assertRaises(FilesIndexShadowUnavailable):
            files_index_certified_json(self.database, 3, "https://other.example.test", approval)


if __name__ == "__main__":
    unittest.main()
