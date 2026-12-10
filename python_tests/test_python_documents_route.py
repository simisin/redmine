# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the bounded project documents JSON owner against disposable SQLite."""

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_documents_route import (  # noqa: E402
    MAX_ATTACHMENTS_PER_DOCUMENT,
    MAX_DOCUMENTS,
    DocumentsRouteUnavailable,
    documents_json,
)


class PythonDocumentsRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "documents.sqlite3"
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT)")
            database.execute("CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT)")
            database.execute(
                "CREATE TABLE enumerations (id INTEGER PRIMARY KEY, type TEXT, name TEXT)"
            )
            database.execute(
                "CREATE TABLE documents (id INTEGER PRIMARY KEY, project_id INTEGER, "
                "category_id INTEGER, title TEXT, description TEXT, created_on TEXT)"
            )
            database.execute(
                "CREATE TABLE attachments (id INTEGER PRIMARY KEY, container_type TEXT, "
                "container_id INTEGER, created_on TEXT)"
            )
            database.executemany(
                "INSERT INTO projects VALUES (?, ?)", [(1, "Project"), (2, "Empty")]
            )
            database.execute(
                "INSERT INTO enumerations VALUES (1, 'DocumentCategory', 'Manual')"
            )
            database.executemany(
                "INSERT INTO documents VALUES (?, ?, 1, ?, ?, ?)",
                [
                    (1, 1, "First", "Description", "2024-01-01 00:00:00+00:00"),
                    (2, 1, "Second", None, "2024-01-02 00:00:00+00:00"),
                ],
            )
            database.executemany(
                "INSERT INTO attachments VALUES (?, 'Document', 1, ?)",
                [
                    (2, "2024-01-03 00:00:00+00:00"),
                    (3, "2024-01-03 00:00:00+00:00"),
                    (4, "2024-01-04 00:00:00+00:00"),
                ],
            )
            database.execute(
                "INSERT INTO attachments VALUES (5, 'Issue', 2, '2025-01-01 00:00:00')"
            )

    def test_renders_order_metadata_and_last_document_attachment_without_writes(self):
        before = self.database.read_bytes()
        body = documents_json(self.database, 1)
        self.assertEqual(
            b'{"documents":[{"id":2,"project":{"id":1,"name":"Project"},'
            b'"category":{"id":1,"name":"Manual"},"title":"Second",'
            b'"description":null,"created_on":"2024-01-02T00:00:00Z",'
            b'"updated_on":"2024-01-02T00:00:00Z"},'
            b'{"id":1,"project":{"id":1,"name":"Project"},'
            b'"category":{"id":1,"name":"Manual"},"title":"First",'
            b'"description":"Description","created_on":"2024-01-01T00:00:00Z",'
            b'"updated_on":"2024-01-04T00:00:00Z"}],'
            b'"total_count":2,"offset":0,"limit":25}',
            body,
        )
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_empty_project_and_html_sensitive_unicode(self):
        self.assertEqual(
            {"documents": [], "total_count": 0, "offset": 0, "limit": 25},
            json.loads(documents_json(self.database, 2)),
        )
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE projects SET name = ? WHERE id = 1", ("日本語 & <P>",))
            database.execute(
                "UPDATE documents SET title = ?, description = ? WHERE id = 1",
                ("&<>\u2028\u2029", "Unicode 日本語"),
            )
        body = documents_json(self.database, 1)
        self.assertIn(b"\\u0026 \\u003cP\\u003e", body)
        self.assertIn(b"\\u0026\\u003c\\u003e\\u2028\\u2029", body)
        self.assertEqual("Unicode 日本語", json.loads(body)["documents"][1]["description"])

    def test_last_attachment_with_null_timestamp_uses_document_creation(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DELETE FROM attachments WHERE container_type = 'Document'")
            database.execute("INSERT INTO attachments VALUES (6, 'Document', 1, NULL)")
        self.assertEqual(
            "2024-01-01T00:00:00Z",
            json.loads(documents_json(self.database, 1))["documents"][1]["updated_on"],
        )

    def test_declines_custom_fields_missing_category_and_bad_project(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("INSERT INTO custom_fields VALUES (1, 'DocumentCustomField')")
        with self.assertRaisesRegex(DocumentsRouteUnavailable, "custom fields"):
            documents_json(self.database, 1)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DELETE FROM custom_fields")
            database.execute("UPDATE documents SET category_id = 9 WHERE id = 1")
        with self.assertRaisesRegex(DocumentsRouteUnavailable, "category"):
            documents_json(self.database, 1)
        for value in (0, -1, True, "1", 2**63):
            with self.subTest(value=value), self.assertRaises(DocumentsRouteUnavailable):
                documents_json(self.database, value)

    def test_declines_excess_documents_attachments_and_oversized_text(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executemany(
                "INSERT INTO documents VALUES (?, 1, 1, 'Extra', '', '2024-01-01 00:00:00')",
                [(index + 10,) for index in range(MAX_DOCUMENTS)],
            )
        with self.assertRaisesRegex(DocumentsRouteUnavailable, "count"):
            documents_json(self.database, 1)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DELETE FROM documents WHERE id >= 10")
            database.executemany(
                "INSERT INTO attachments VALUES (?, 'Document', 1, '2024-01-04 00:00:00')",
                [(index + 10,) for index in range(MAX_ATTACHMENTS_PER_DOCUMENT)],
            )
        with self.assertRaisesRegex(DocumentsRouteUnavailable, "attachments"):
            documents_json(self.database, 1)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DELETE FROM attachments WHERE id >= 10")
            database.execute("UPDATE documents SET description = ? WHERE id = 1", ("x" * 16385,))
        with self.assertRaisesRegex(DocumentsRouteUnavailable, "limit"):
            documents_json(self.database, 1)

    def test_missing_table_and_symlink_fail_without_changing_file(self):
        link = Path(self.directory.name) / "linked.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(DocumentsRouteUnavailable):
            documents_json(link, 1)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DROP TABLE documents")
        before = self.database.read_bytes()
        with self.assertRaises(DocumentsRouteUnavailable):
            documents_json(self.database, 1)
        self.assertEqual(before, self.database.read_bytes())

    def test_declines_changed_file_identity_and_invalid_timestamp(self):
        with patch(
            "python_documents_route._sqlite_file",
            side_effect=[((1, 1),), ((1, 2),)],
        ):
            with self.assertRaisesRegex(DocumentsRouteUnavailable, "changed"):
                documents_json(self.database, 1)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE documents SET created_on = 'invalid' WHERE id = 1")
        with self.assertRaisesRegex(DocumentsRouteUnavailable, "timestamp"):
            documents_json(self.database, 1)

    def test_declines_large_response_even_when_individual_fields_fit(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executemany(
                "INSERT INTO documents VALUES (?, 1, 1, 'Extra', ?, '2024-01-01 00:00:00')",
                [(index + 10, "x" * 16000) for index in range(23)],
            )
        with self.assertRaisesRegex(DocumentsRouteUnavailable, "JSON exceeds"):
            documents_json(self.database, 1)


if __name__ == "__main__":
    unittest.main()
