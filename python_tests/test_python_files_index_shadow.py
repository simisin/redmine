# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the bounded, read-only project files comparison."""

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
from python_files_index_shadow import FilesIndexShadowUnavailable, files_index_shadow_json


class FilesIndexShadowTest(unittest.TestCase):
    ORIGIN = "https://example.test:8443"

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
                CREATE TABLE enabled_modules (project_id INTEGER, name TEXT);
                INSERT INTO enabled_modules VALUES (3, 'files');
                CREATE TABLE versions (id INTEGER PRIMARY KEY, project_id INTEGER);
                INSERT INTO versions VALUES (9, 3);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    firstname TEXT, lastname TEXT);
                INSERT INTO users VALUES (4, 'User', 1, 'Alice &', 'Example');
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

    def oracle(self, count: int) -> bytes:
        files = []
        for identifier in range(1, count + 1):
            filename = f"file_{identifier:02}.zip"
            files.append({
                "id": identifier,
                "filename": filename,
                "filesize": 320,
                "content_type": "application/octet-stream",
                "description": "Sea & <tag> 日本語" if identifier == 1 else None,
                "content_url": f"{self.ORIGIN}/attachments/download/{identifier}/{filename}",
                "author": {"id": 4, "name": "Alice & Example"},
                "created_on": "2026-12-13T00:00:00Z",
                "digest": "a" * 32,
                "downloads": 0,
            })
        rendered = json.dumps(
            {"files": files}, ensure_ascii=False, separators=(",", ":"),
        )
        for character, escape in (
            ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
        ):
            rendered = rendered.replace(character, escape)
        return rendered.encode("utf-8")

    def compare(self, body: bytes) -> bytes:
        return files_index_shadow_json(self.database, 3, self.ORIGIN, body)

    def test_empty_one_and_full_page_match_without_file_content_or_writes(self) -> None:
        for count in (0, 1, 25):
            with self.subTest(count=count):
                self.insert_files(count)
                before = self.database.read_bytes()
                body = self.oracle(count)
                self.assertEqual(body, self.compare(body))
                self.assertEqual(before, self.database.read_bytes())
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("DELETE FROM attachments")

    def test_changed_values_and_selection_fail_closed(self) -> None:
        self.insert_files(1)
        body = self.oracle(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE attachments SET description = 'Changed' WHERE id = 1")
        with self.assertRaisesRegex(FilesIndexShadowUnavailable, "differ from Rails"):
            self.compare(body)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE attachments SET description = 'Sea & <tag> 日本語' WHERE id = 1")
            db.execute(
                "INSERT INTO attachments VALUES (2, 3, 'Project', 'file_02.zip', 320, "
                "'application/octet-stream', NULL, ?, 0, 4, '2026-12-13 00:00:00')",
                ("a" * 32,),
            )
        with self.assertRaisesRegex(FilesIndexShadowUnavailable, "selection changed"):
            self.compare(body)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE attachments SET filename = 'file_01.zip' WHERE id = 2")
        with self.assertRaisesRegex(FilesIndexShadowUnavailable, "name or order"):
            self.compare(body)

    def test_version_attachment_and_26th_file_are_rejected(self) -> None:
        self.insert_files(25)
        body = self.oracle(25)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "INSERT INTO attachments VALUES (26, 9, 'Version', 'version.zip', 1, "
                "'application/octet-stream', NULL, ?, 0, 4, '2026-12-13 00:00:00')",
                ("a" * 32,),
            )
        with self.assertRaisesRegex(FilesIndexShadowUnavailable, "Version attachments"):
            self.compare(body)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM attachments WHERE id = 26")
            db.execute(
                "INSERT INTO attachments VALUES (26, 3, 'Project', 'file_26.zip', 1, "
                "'application/octet-stream', NULL, ?, 0, 4, '2026-12-13 00:00:00')",
                ("a" * 32,),
            )
        with self.assertRaisesRegex(FilesIndexShadowUnavailable, "count exceeds"):
            self.compare(body)

    def test_policy_author_and_unsupported_metadata_are_rejected(self) -> None:
        self.insert_files(1)
        body = self.oracle(1)
        for table, statement in (
            ("projects", "UPDATE projects SET is_public = 0 WHERE id = 3"),
            ("users", "UPDATE users SET status = 3 WHERE id = 4"),
            ("attachments", "UPDATE attachments SET content_type = 'image/png' WHERE id = 1"),
            ("attachments", "UPDATE attachments SET filename = '../bad.zip' WHERE id = 1"),
        ):
            with self.subTest(table=table, statement=statement):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(statement)
                with self.assertRaises(FilesIndexShadowUnavailable):
                    self.compare(body)
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("DELETE FROM attachments")
                    db.execute("DELETE FROM users")
                    db.execute("DELETE FROM projects")
                    db.execute("INSERT INTO projects VALUES (3, 1, 1, NULL)")
                    db.execute("INSERT INTO users VALUES (4, 'User', 1, 'Alice &', 'Example')")
                self.insert_files(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM enabled_modules")
        with self.assertRaisesRegex(FilesIndexShadowUnavailable, "module is disabled"):
            self.compare(body)

    def test_oracle_and_origin_shape_are_rejected(self) -> None:
        self.insert_files(1)
        body = self.oracle(1)
        for invalid in (
            b'{"files":[],"files":[]}', b'{"files":[{"id":1.0}]}',
            b'{"files":[{"id":true}]}', b'{"files":[],' + b' ' * 65536 + b'}',
            self.oracle(0),
        ):
            with self.subTest(invalid=invalid[:30]):
                with self.assertRaises(FilesIndexShadowUnavailable):
                    self.compare(invalid)
        for origin in (
            "https://example.test/path", "https://user@example.test",
            "javascript://example.test", "https://example..test",
            "https://-bad.example", "https://EXAMPLE.test",
            "https://example.test:08443", "https://example.test:70000",
        ):
            with self.subTest(origin=origin):
                with self.assertRaises(FilesIndexShadowUnavailable):
                    files_index_shadow_json(self.database, 3, origin, body)


if __name__ == "__main__":
    unittest.main()
