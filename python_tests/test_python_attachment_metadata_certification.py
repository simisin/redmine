# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify the private attachment approval against one bounded SQLite snapshot."""

import hashlib
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_attachment_metadata_shadow import (
    AttachmentMetadataShadowUnavailable, attachment_metadata_certified_json,
)


class AttachmentMetadataCertificationTest(unittest.TestCase):
    ORIGIN = "https://example.test:8443"
    PREFIX = "X-Redmine-Python-Attachment-Metadata-"

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "attachment.sqlite3"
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
                INSERT INTO attachments VALUES (8, 3, 'Project', 'archive.zip', 157,
                    'application/zip', 'Sea & <tag> 日本語',
                    'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 0, 4,
                    '2026-12-13 00:00:00');
            """)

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

    def approval(self) -> dict[str, str]:
        values: list[object] = [
            "attachment-metadata-v1", 2, 0, "Anonymous", 5, "--- view_files",
            None, "all", "all", "0", "1", "firstname_lastname", 3, 1, 1, 7,
            self.ORIGIN, 8, "Project", 3, "archive.zip", 157,
            "application/zip", "Sea & <tag> 日本語",
            f"{self.ORIGIN}/attachments/download/8/archive.zip",
            4, "Alice & Example", "2026-12-13T00:00:00Z", "a" * 40, 0,
        ]
        fields = {
            "Preflight": "approved", "Attachment-ID": "8", "Project-ID": "3",
            "Anonymous-ID": "2", "Role-ID": "5", "Origin": self.ORIGIN,
            "Digest": self.digest(values),
        }
        return {self.PREFIX + key: value for key, value in fields.items()}

    def certify(self, approval: dict[str, str]) -> bytes:
        return attachment_metadata_certified_json(
            self.database, 8, self.ORIGIN, approval,
        )

    def test_exact_public_attachment_and_read_only_database(self) -> None:
        before = hashlib.sha256(self.database.read_bytes()).digest()
        body = self.certify(self.approval())
        self.assertEqual(
            b'{"attachment":{"id":8,"filename":"archive.zip","filesize":157,'
            b'"content_type":"application/zip","description":"Sea \\u0026 \\u003ctag\\u003e '
            + "日本語".encode("utf-8") +
            b'","content_url":"https://example.test:8443/attachments/download/8/archive.zip",'
            b'"author":{"id":4,"name":"Alice \\u0026 Example"},'
            b'"created_on":"2026-12-13T00:00:00Z"}}',
            body,
        )
        self.assertEqual(before, hashlib.sha256(self.database.read_bytes()).digest())

    def test_changed_policy_and_attachment_fail_closed(self) -> None:
        changes = (
            ("UPDATE projects SET is_public = 0 WHERE id = 3", "UPDATE projects SET is_public = 1 WHERE id = 3"),
            ("UPDATE roles SET permissions = '--- none' WHERE id = 5",
             "UPDATE roles SET permissions = '--- view_files' WHERE id = 5"),
            ("UPDATE attachments SET description = 'changed' WHERE id = 8",
             "UPDATE attachments SET description = 'Sea & <tag> 日本語' WHERE id = 8"),
            ("UPDATE attachments SET container_type = 'Issue' WHERE id = 8",
             "UPDATE attachments SET container_type = 'Project' WHERE id = 8"),
            ("UPDATE users SET lastname = 'Changed' WHERE id = 4",
             "UPDATE users SET lastname = 'Example' WHERE id = 4"),
        )
        for change, restore in changes:
            with self.subTest(change=change):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(change)
                with self.assertRaises(AttachmentMetadataShadowUnavailable):
                    self.certify(self.approval())
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(restore)

    def test_bad_approval_and_origin_fail_closed(self) -> None:
        approval = self.approval()
        for key, value in (
            ("Attachment-ID", "9"), ("Project-ID", "4"),
            ("Digest", "0" * 64), ("Origin", "https://wrong.example.test"),
        ):
            with self.subTest(key=key):
                changed = dict(approval)
                changed[self.PREFIX + key] = value
                with self.assertRaises(AttachmentMetadataShadowUnavailable):
                    self.certify(changed)
        with self.assertRaises(AttachmentMetadataShadowUnavailable):
            self.certify({**approval, self.PREFIX + "Unknown": "value"})
        with self.assertRaises(AttachmentMetadataShadowUnavailable):
            self.certify({**approval, "X-Unrelated": "value"})
        with self.assertRaises(AttachmentMetadataShadowUnavailable):
            self.certify(None)

    def test_unsupported_shape_and_timezone_fail_closed(self) -> None:
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE attachments SET content_type = 'image/png' WHERE id = 8")
        with self.assertRaises(AttachmentMetadataShadowUnavailable):
            self.certify(self.approval())
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE attachments SET content_type = 'application/zip' WHERE id = 8")
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        with self.assertRaises(AttachmentMetadataShadowUnavailable):
            self.certify(self.approval())


if __name__ == "__main__":
    unittest.main()
