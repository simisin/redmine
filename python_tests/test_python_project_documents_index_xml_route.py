# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify bounded project Documents XML snapshots and fail-closed policy."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_project_documents_index_xml_route import (
    ProjectDocumentsIndexXmlUnavailable,
    _digest,
    project_documents_index_xml,
    project_documents_index_xml_builtins_present,
)


class ProjectDocumentsIndexXmlRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "documents.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.assertEqual("wal", self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        self.db.executescript("""
            CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, status INTEGER,
                is_public INTEGER, parent_id INTEGER);
            INSERT INTO projects VALUES (3,'Docs & < 海',1,1,NULL);
            CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER,
                name TEXT);
            INSERT INTO enabled_modules VALUES (7,3,'documents');
            CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                lastname TEXT);
            INSERT INTO users VALUES (2,'AnonymousUser',0,'Anonymous');
            INSERT INTO users VALUES (4,'GroupAnonymous',1,'Anonymous');
            CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                permissions TEXT, settings TEXT);
            INSERT INTO roles VALUES (5,2,'--- view_documents',NULL);
            CREATE TABLE members (user_id INTEGER);
            CREATE TABLE settings (name TEXT, value TEXT);
            INSERT INTO settings VALUES ('login_required','0');
            INSERT INTO settings VALUES ('rest_api_enabled','1');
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
            "redmine.documents.index.xml.approval.v1", 3, "Docs & < 海",
            2, 5, 4, "--- view_documents", None, 7, "0", "1", 1, 0, 25,
            11, 9, "Category & < Q", "A & < 海", None,
            "2020-01-01T00:00:00Z", "2021-02-03T00:00:00Z", 1,
            18, "2021-02-03T00:00:00Z",
        ]

    def render(self, **kwargs):
        options = dict(
            project_id=3, anonymous_id=2, role_id=5, group_id=4,
            expected_count=1, expected_ids=(11,),
            expected_digest=_digest(self.values), expected_host="redmine.example.test",
        )
        options.update(kwargs)
        return project_documents_index_xml(self.path, **options)

    def test_exact_document_with_attachment_and_xml_escaping(self):
        self.assertTrue(project_documents_index_xml_builtins_present(self.path))
        body = self.render()
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<documents total_count="1" offset="0" limit="25" type="array">'
            b'<document><id>11</id><project id="3" name="Docs &amp; &lt; \xe6\xb5\xb7"/>'
            b'<category id="9" name="Category &amp; &lt; Q"/>'
            b'<title>A &amp; &lt; \xe6\xb5\xb7</title><description/>'
            b'<created_on>2020-01-01T00:00:00Z</created_on>'
            b'<updated_on>2021-02-03T00:00:00Z</updated_on></document></documents>',
            body,
        )

    def test_digest_stale_state_and_unsupported_policy_fall_back(self):
        with self.assertRaises(ProjectDocumentsIndexXmlUnavailable):
            self.render(expected_digest="0" * 64)
        for sql, undo in (
            ("UPDATE projects SET is_public=0 WHERE id=3",
             "UPDATE projects SET is_public=1 WHERE id=3"),
            ("UPDATE roles SET permissions='--- no_permission' WHERE id=5",
             "UPDATE roles SET permissions='--- view_documents' WHERE id=5"),
            ("INSERT INTO custom_fields VALUES ('DocumentCustomField')",
             "DELETE FROM custom_fields"),
            ("UPDATE documents SET title=char(1) WHERE id=11",
             "UPDATE documents SET title='A & < 海' WHERE id=11"),
            ("UPDATE attachments SET created_on='2021-02-03 00:00:00.123' WHERE id=18",
             "UPDATE attachments SET created_on='2021-02-03 00:00:00' WHERE id=18"),
        ):
            with self.subTest(sql=sql):
                self.db.execute(sql)
                self.db.commit()
                try:
                    with self.assertRaises(ProjectDocumentsIndexXmlUnavailable):
                        self.render()
                finally:
                    self.db.execute(undo)
                    self.db.commit()

    def test_missing_sidecars_and_invalid_approval_are_rejected(self):
        for options in (
            {"expected_count": 26}, {"expected_ids": (11, 11)},
            {"expected_host": "bad/host"},
        ):
            with self.subTest(options=options), self.assertRaises(ProjectDocumentsIndexXmlUnavailable):
                self.render(**options)
        self.db.close()
        self.assertFalse(Path(f"{self.path}-wal").exists())
        self.assertFalse(project_documents_index_xml_builtins_present(self.path))
        with self.assertRaises(ProjectDocumentsIndexXmlUnavailable):
            self.render()


if __name__ == "__main__":
    unittest.main()
