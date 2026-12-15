# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify bounded Document detail XML snapshots and fail-closed policy."""

import os
import sqlite3
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_document_detail_xml_route import (  # noqa: E402
    DocumentDetailXmlUnavailable, _digest, _secure_fingerprint,
    document_detail_xml,
)


class DocumentDetailXmlRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "document.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.assertEqual("wal", self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        self.db.executescript("""
            CREATE TABLE settings (name TEXT, value TEXT);
            INSERT INTO settings VALUES ('rest_api_enabled','1');
            CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT,
                status INTEGER, admin INTEGER);
            INSERT INTO users VALUES (5,'User',1,1);
            CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT,
                status INTEGER, is_public INTEGER, parent_id INTEGER);
            INSERT INTO projects VALUES (3,'Docs & < 海',1,1,NULL);
            CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY,
                project_id INTEGER, name TEXT);
            INSERT INTO enabled_modules VALUES (7,3,'documents');
            CREATE TABLE custom_fields (type TEXT);
            CREATE TABLE custom_values (customized_type TEXT, customized_id INTEGER);
            CREATE TABLE documents (id INTEGER PRIMARY KEY, project_id INTEGER,
                category_id INTEGER, title TEXT, description TEXT, created_on TEXT);
            INSERT INTO documents VALUES
                (11,3,9,'A & < 海',NULL,'2020-01-01 00:00:00');
            CREATE TABLE enumerations (id INTEGER PRIMARY KEY, type TEXT, name TEXT);
            INSERT INTO enumerations VALUES (9,'DocumentCategory','Category & < Q');
            CREATE TABLE attachments (id INTEGER PRIMARY KEY, container_type TEXT,
                container_id INTEGER, created_on TEXT);
            INSERT INTO attachments VALUES (18,'Document',11,'2021-02-03 00:00:00');
        """)
        self.db.commit()
        previous = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_timezone():
            if previous is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous
            time.tzset()

        self.addCleanup(restore_timezone)
        self.values = [
            "redmine.document.detail.xml.approval.v1", 11, 3, "Docs & < 海", 7,
            9, "Category & < Q", 5, "1", "A & < 海", None,
            "2020-01-01T00:00:00Z", "2021-02-03T00:00:00Z", 1,
            18, "2021-02-03T00:00:00Z",
        ]

    def render(self, **kwargs):
        options = dict(
            document_id=11, project_id=3, category_id=9, admin_id=5,
            expected_digest=_digest(self.values),
        )
        options.update(kwargs)
        return document_detail_xml(self.path, **options)

    def test_exact_detail_with_attachment_updated_on_and_escaping(self):
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<document><id>11</id><project id="3" name="Docs &amp; &lt; \xe6\xb5\xb7"/>'
            b'<category id="9" name="Category &amp; &lt; Q"/>'
            b'<title>A &amp; &lt; \xe6\xb5\xb7</title><description/>'
            b'<created_on>2020-01-01T00:00:00Z</created_on>'
            b'<updated_on>2021-02-03T00:00:00Z</updated_on></document>',
            self.render(),
        )

    def test_changed_policy_or_document_cannot_reuse_approval(self):
        for sql, undo in (
            ("UPDATE users SET admin=0 WHERE id=5", "UPDATE users SET admin=1 WHERE id=5"),
            ("UPDATE projects SET is_public=0 WHERE id=3",
             "UPDATE projects SET is_public=1 WHERE id=3"),
            ("DELETE FROM enabled_modules WHERE id=7",
             "INSERT INTO enabled_modules VALUES (7,3,'documents')"),
            ("INSERT INTO custom_fields VALUES ('DocumentCustomField')",
             "DELETE FROM custom_fields"),
            ("UPDATE documents SET title='Changed' WHERE id=11",
             "UPDATE documents SET title='A & < 海' WHERE id=11"),
            ("INSERT INTO custom_values VALUES ('Document',11)",
             "DELETE FROM custom_values"),
            ("UPDATE attachments SET created_on='2021-02-03 00:00:00.123' WHERE id=18",
             "UPDATE attachments SET created_on='2021-02-03 00:00:00' WHERE id=18"),
        ):
            with self.subTest(sql=sql):
                self.db.execute(sql)
                self.db.commit()
                try:
                    with self.assertRaises(DocumentDetailXmlUnavailable):
                        self.render()
                finally:
                    self.db.execute(undo)
                    self.db.commit()

    def test_attachment_order_and_count_are_bound(self):
        self.db.execute(
            "INSERT INTO attachments VALUES (19,'Document',11,'2021-02-03 00:00:00')"
        )
        self.db.commit()
        with self.assertRaises(DocumentDetailXmlUnavailable):
            self.render()
        self.values[12] = "2021-02-03T00:00:00Z"
        self.values[13] = 2
        self.values.extend((19, "2021-02-03T00:00:00Z"))
        self.assertIn(b"<updated_on>2021-02-03T00:00:00Z</updated_on>", self.render())
        for identifier in range(20, 27):
            self.db.execute(
                "INSERT INTO attachments VALUES (?,'Document',11,'2021-02-03 00:00:00')",
                (identifier,),
            )
        self.db.commit()
        with self.assertRaises(DocumentDetailXmlUnavailable):
            self.render()

    def test_invalid_certificate_and_missing_sidecars_fall_back(self):
        for options in (
            {"expected_digest": "0" * 64}, {"admin_id": 0},
            {"category_id": 10}, {"document_id": 2**63},
        ):
            with self.subTest(options=options), self.assertRaises(DocumentDetailXmlUnavailable):
                self.render(**options)
        self.db.close()
        self.assertFalse(Path(f"{self.path}-wal").exists())
        with self.assertRaises(DocumentDetailXmlUnavailable):
            self.render()

    def test_escaped_body_above_limit_falls_back(self):
        description = "&" * 16_384
        self.db.execute(
            "UPDATE documents SET description = ? WHERE id = 11", (description,)
        )
        self.db.commit()
        self.values[10] = description
        with self.assertRaisesRegex(DocumentDetailXmlUnavailable, "XML body exceeds limit"):
            self.render()

    def assert_replaced_file_falls_back(self, suffix):
        target = Path(f"{self.path}{suffix}")
        original_inode = target.stat().st_ino
        calls = 0

        def replace_at_second_fingerprint(path, deadline):
            nonlocal calls
            calls += 1
            if calls == 2:
                replacement = target.with_name(f"{target.name}.replacement")
                replacement.write_bytes(target.read_bytes())
                replacement.chmod(stat.S_IMODE(target.stat().st_mode))
                os.replace(replacement, target)
            return _secure_fingerprint(path, deadline)

        with patch("python_document_detail_xml_route._secure_fingerprint",
                   side_effect=replace_at_second_fingerprint):
            with self.assertRaises(DocumentDetailXmlUnavailable):
                self.render()
        self.assertEqual(2, calls)
        self.assertNotEqual(original_inode, target.stat().st_ino)

    def test_database_replacement_after_read_falls_back(self):
        self.assert_replaced_file_falls_back("")

    def test_wal_replacement_after_read_falls_back(self):
        self.assert_replaced_file_falls_back("-wal")

    def test_shm_replacement_after_read_falls_back(self):
        self.assert_replaced_file_falls_back("-shm")

    def test_expired_renderer_deadline_falls_back(self):
        with patch("python_document_detail_xml_route.READ_SECONDS", 0.0):
            with self.assertRaises(DocumentDetailXmlUnavailable):
                self.render()


if __name__ == "__main__":
    unittest.main()
