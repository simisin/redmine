# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the bounded Files XML projection and its fallback boundary."""

import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_project_files_index_xml_route import (
    ProjectFilesIndexXmlUnavailable,
    _digest,
    project_files_index_xml,
    project_files_index_xml_builtins_present,
)
import test_python_files_index_certification as files_fixture


class ProjectFilesIndexXmlRouteTest(unittest.TestCase):
    ORIGIN = files_fixture.FilesIndexCertificationTest.ORIGIN
    setUp = files_fixture.FilesIndexCertificationTest.setUp
    insert_files = files_fixture.FilesIndexCertificationTest.insert_files
    expected_file = files_fixture.FilesIndexCertificationTest.expected_file

    def digest(self, count: int, *, first_description: str | None = "Sea & <tag> 日本語") -> str:
        values: list[object] = [
            "redmine.files.index.xml.approval.v1", 2, 0, "Anonymous", 5,
            "--- view_files", None, "all", "all", "0", "1",
            "firstname_lastname", 3, 1, 1, 7, self.ORIGIN, count,
        ]
        for identifier in range(1, count + 1):
            item = self.expected_file(identifier)
            if identifier == 1:
                item["description"] = first_description
            values.extend([
                item["id"], item["filename"], item["filesize"],
                item["content_type"], item["description"], item["content_url"],
                4, "Alice & Example", item["created_on"], item["digest"],
                item["downloads"],
            ])
        return _digest(values)

    def render(self, count: int, *, first_description: str | None = "Sea & <tag> 日本語") -> bytes:
        return project_files_index_xml(
            self.database, project_id=3, anonymous_id=2, role_id=5,
            expected_digest=self.digest(count, first_description=first_description),
            expected_host="example.test:8443",
        )

    def test_zero_one_and_twenty_five_match_xml_shape_without_writes(self) -> None:
        self.assertTrue(project_files_index_xml_builtins_present(self.database))
        for count in (0, 1, 25):
            with self.subTest(count=count):
                self.insert_files(count)
                before = self.database.read_bytes()
                result = self.render(count)
                self.assertTrue(result.startswith(
                    b'<?xml version="1.0" encoding="UTF-8"?><files type="array">'
                ))
                self.assertTrue(result.endswith(b"</files>"))
                self.assertEqual(count, result.count(b"<file>"))
                self.assertEqual(before, self.database.read_bytes())
                if count:
                    self.assertIn(b'<author id="4" name="Alice &amp; Example"/>', result)
                    self.assertIn(b'<description>Sea &amp; &lt;tag&gt; ', result)
                    self.assertIn(b'<created_on>2026-12-13T00:00:00Z</created_on>', result)
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("DELETE FROM attachments")

    def test_certificate_and_unsupported_metadata_fall_back(self) -> None:
        self.insert_files(1)
        with self.assertRaises(ProjectFilesIndexXmlUnavailable):
            project_files_index_xml(
                self.database, project_id=3, anonymous_id=2, role_id=5,
                expected_digest="0" * 64, expected_host="example.test:8443",
            )
        for update in (
            "UPDATE attachments SET filename = '../bad.zip' WHERE id = 1",
            "UPDATE attachments SET filename = 'bad%2f.zip' WHERE id = 1",
            "UPDATE attachments SET filesize = -1 WHERE id = 1",
            "UPDATE attachments SET downloads = -1 WHERE id = 1",
        ):
            with self.subTest(update=update):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(update)
                with self.assertRaises(ProjectFilesIndexXmlUnavailable):
                    self.render(1)
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("DELETE FROM attachments")
                self.insert_files(1)

    def test_missing_builtin_and_26_rows_are_ineligible(self) -> None:
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM roles")
        self.assertFalse(project_files_index_xml_builtins_present(self.database))
        with self.assertRaises(ProjectFilesIndexXmlUnavailable):
            self.render(0)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO roles VALUES (5, 2, '--- view_files', NULL, 'all', 'all')")
        self.insert_files(26)
        with self.assertRaises(ProjectFilesIndexXmlUnavailable):
            self.render(26)

    def test_xml_control_character_is_rejected_even_with_matching_certificate(self) -> None:
        self.insert_files(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE attachments SET description = ? WHERE id = 1", ("\x01",))
        with self.assertRaises(ProjectFilesIndexXmlUnavailable):
            self.render(1, first_description="\x01")


if __name__ == "__main__":
    unittest.main()
