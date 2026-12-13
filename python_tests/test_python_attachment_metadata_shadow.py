# SPDX-License-Identifier: GPL-2.0-or-later
"""Check exact Rails JSON parity and fail-closed attachment metadata reads."""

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
from python_attachment_metadata_shadow import (
    AttachmentMetadataShadowUnavailable,
    attachment_metadata_shadow_json,
)


class AttachmentMetadataShadowTest(unittest.TestCase):
    ORIGIN = "https://example.test:8443"

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "attachments.sqlite3"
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
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    firstname TEXT, lastname TEXT);
                INSERT INTO users VALUES (4, 'User', 1, 'Alice &', 'Example');
                CREATE TABLE attachments (id INTEGER PRIMARY KEY, filename TEXT,
                    filesize INTEGER, content_type TEXT, description TEXT,
                    author_id INTEGER, created_on TEXT);
                INSERT INTO attachments VALUES (7, 'archive.zip', 123,
                    'application/zip', 'Sea & <tag> 日本語', 4,
                    '2026-12-13 00:00:00');
            """)

    def oracle(self) -> bytes:
        value = {"attachment": {
            "id": 7, "filename": "archive.zip", "filesize": 123,
            "content_type": "application/zip",
            "description": "Sea & <tag> 日本語",
            "content_url": f"{self.ORIGIN}/attachments/download/7/archive.zip",
            "author": {"id": 4, "name": "Alice & Example"},
            "created_on": "2026-12-13T00:00:00Z",
        }}
        rendered = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        for character, escape in (
            ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
        ):
            rendered = rendered.replace(character, escape)
        return rendered.encode("utf-8")

    def compare(self, body: bytes, **kwargs: object) -> bytes:
        return attachment_metadata_shadow_json(
            self.database, 7, self.ORIGIN, body,
            user_format=kwargs.get("user_format", "firstname_lastname"),
        )

    def test_exact_metadata_bytes_without_database_write(self) -> None:
        before = self.database.read_bytes()
        body = self.oracle()
        self.assertEqual(body, self.compare(body))
        self.assertEqual(before, self.database.read_bytes())

    def test_stale_metadata_and_wrong_identity_fail_closed(self) -> None:
        body = self.oracle()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE attachments SET description = 'Changed' WHERE id = 7")
        with self.assertRaisesRegex(AttachmentMetadataShadowUnavailable, "differs from Rails"):
            self.compare(body)
        with self.assertRaises(AttachmentMetadataShadowUnavailable):
            attachment_metadata_shadow_json(
                self.database, 8, self.ORIGIN, body, user_format="firstname_lastname",
            )

    def test_unsupported_settings_thumbnail_and_duplicate_keys_fail_closed(self) -> None:
        body = self.oracle()
        with self.assertRaisesRegex(AttachmentMetadataShadowUnavailable, "format is unsupported"):
            self.compare(body, user_format="lastname_firstname")
        value = json.loads(body)
        value["attachment"]["thumbnail_url"] = f"{self.ORIGIN}/attachments/thumbnail/7"
        with self.assertRaisesRegex(AttachmentMetadataShadowUnavailable, "shape is unsupported"):
            self.compare(json.dumps(value).encode())
        with self.assertRaisesRegex(AttachmentMetadataShadowUnavailable, "duplicate keys"):
            self.compare(b'{"attachment":{"id":7,"id":7}}')

    def test_unsupported_filename_and_origin_fail_closed(self) -> None:
        body = self.oracle()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE attachments SET filename = '../archive.zip' WHERE id = 7")
        with self.assertRaisesRegex(AttachmentMetadataShadowUnavailable, "filename is unsupported"):
            self.compare(body)
        with self.assertRaises(AttachmentMetadataShadowUnavailable):
            attachment_metadata_shadow_json(
                self.database, 7, "https://example.test@evil.test", body,
                user_format="firstname_lastname",
            )
        with self.assertRaises(AttachmentMetadataShadowUnavailable):
            attachment_metadata_shadow_json(
                None, 7, self.ORIGIN, body, user_format="firstname_lastname",
            )


if __name__ == "__main__":
    unittest.main()
