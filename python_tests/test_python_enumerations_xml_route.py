# SPDX-License-Identifier: GPL-2.0-or-later
"""Check bounded document-category and time-entry-activity XML snapshots."""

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
from python_enumerations_xml_route import (  # noqa: E402
    EnumerationXmlUnavailable,
    document_categories_xml,
    enumeration_xml_digest,
    time_entry_activities_xml,
)


class EnumerationsXmlRouteTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "enumerations.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                INSERT INTO settings VALUES (1, 'login_required', '0'),
                                            (2, 'rest_api_enabled', '1');
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT);
                INSERT INTO users VALUES (1, 'AnonymousUser', 0, 'Anonymous');
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE enumerations (
                    id INTEGER PRIMARY KEY, position INTEGER, name TEXT, type TEXT,
                    project_id INTEGER, parent_id INTEGER, is_default INTEGER, active INTEGER
                );
            """)
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)

    def test_six_cross_language_digest_vectors(self):
        common = [1, "login_required=0", "rest_api_enabled=1"]
        category = ["document-category-xml-v1", *common,
                    "document_categories", "document_category"]
        activity = ["time-entry-activity-xml-v1", *common,
                    "time_entry_activities", "time_entry_activity"]
        name = "日本語 & <Ready>"
        vectors = [
            ([*category, 0, 0], "17cbf92d38d9a69d2e5fa3a67ce4e8ec162e152a895d0e8b144e9dc1f3548ceb"),
            ([*activity, 0, 0], "9d7992c0a7eb23b0c2e3c72668912dc751aa36d710f8f3ade06dcd72d9c1b105"),
            ([*category, 1, 0, 11, 3, "DocumentCategory", None, None, name, True, False, 0],
             "d6f462383e26fa8df4fe9350236368732ce261408cedf492d4265b74db5f57a8"),
            ([*activity, 1, 0, 21, 4, "TimeEntryActivity", None, None, name, False, True, 0],
             "519d8faac0a87b52aa968c4af70e8a9a70f8098f8ccd0ab7c3e326af9c55bb28"),
            ([*activity, 1, 0, 21, 4, "TimeEntryActivity", None, 19, name, False, True, 0],
             "9163972b8043a5d22d072f28fa2361d7d8f2eb13c93508ad176ce36f709df84b"),
            ([*activity, 1, 0, 21, 4, "TimeEntryActivity", None, None, name, True, True, 0],
             "55404fc8f0c2f7f40f7f9dc2618d740a294a9d03daf81b744197f1cd4482690e"),
        ]
        for values, expected in vectors:
            with self.subTest(expected=expected):
                self.assertEqual(expected, enumeration_xml_digest(values))

    def test_exact_empty_and_unicode_xml(self):
        cases = [
            ("DocumentCategory", "document-category-xml-v1", "document_categories",
             "document_category", document_categories_xml),
            ("TimeEntryActivity", "time-entry-activity-xml-v1", "time_entry_activities",
             "time_entry_activity", time_entry_activities_xml),
        ]
        for model, domain, root, child, renderer in cases:
            with self.subTest(model=model):
                empty = [domain, 1, "login_required=0", "rest_api_enabled=1",
                         root, child, 0, 0]
                before = self.database.read_bytes()
                self.assertEqual(
                    f'<?xml version="1.0" encoding="UTF-8"?><{root} type="array"></{root}>'.encode(),
                    renderer(self.database, expected_anonymous_id=1, expected_count=0,
                             expected_digest=enumeration_xml_digest(empty)),
                )
                self.assertEqual(before, self.database.read_bytes())
                name = "日本語 & <Ready>"
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("INSERT INTO enumerations VALUES (?, ?, ?, ?, NULL, NULL, ?, ?)",
                               (11, 3, name, model, 1, 0))
                values = [*empty[:6], 1, 0, 11, 3, model, None, None, name, True, False, 0]
                body = renderer(self.database, expected_anonymous_id=1, expected_count=1,
                                expected_digest=enumeration_xml_digest(values))
                self.assertIn(b"<is_default>true</is_default><active>false</active>", body)
                self.assertIn("日本語 &amp; &lt;Ready&gt;".encode(), body)
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("DELETE FROM enumerations")

    def test_snapshot_refuses_custom_fields_parent_drift_and_ambiguous_order(self):
        values = ["document-category-xml-v1", 1, "login_required=0", "rest_api_enabled=1",
                  "document_categories", "document_category", 1, 0,
                  11, 3, "DocumentCategory", None, None, "One", True, False, 0]
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO enumerations VALUES (11, 3, 'One', 'DocumentCategory', NULL, NULL, 1, 0)")
        kwargs = dict(expected_anonymous_id=1, expected_count=1,
                      expected_digest=enumeration_xml_digest(values))
        self.assertIn(b"<id>11</id>", document_categories_xml(self.database, **kwargs))
        for sql in (
            "INSERT INTO custom_fields VALUES (1, 'DocumentCategoryCustomField')",
            "UPDATE enumerations SET parent_id = 19 WHERE id = 11",
            "UPDATE enumerations SET name = 'Changed' WHERE id = 11",
        ):
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute(sql)
            with self.assertRaises(EnumerationXmlUnavailable):
                document_categories_xml(self.database, **kwargs)
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute("DELETE FROM custom_fields")
                db.execute("UPDATE enumerations SET parent_id = NULL, name = 'One' WHERE id = 11")
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO enumerations VALUES (12, 3, 'Two', 'DocumentCategory', NULL, NULL, 0, 1)")
        with self.assertRaises(EnumerationXmlUnavailable):
            document_categories_xml(self.database, expected_anonymous_id=1,
                                    expected_count=2, expected_digest=enumeration_xml_digest([
                                        *values[:6], 2, 0, *values[8:],
                                        12, 3, "DocumentCategory", None, None, "Two", False, True, 0,
                                    ]))

    def test_invalid_xml_text_and_257_rows_refuse_ownership(self):
        values = ["document-category-xml-v1", 1, "login_required=0", "rest_api_enabled=1",
                  "document_categories", "document_category", 1, 0,
                  11, 3, "DocumentCategory", None, None, "Safe", False, True, 0]
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO enumerations VALUES (11, 3, 'Safe', 'DocumentCategory', NULL, NULL, 0, 1)")
        approval = dict(expected_anonymous_id=1, expected_count=1,
                        expected_digest=enumeration_xml_digest(values))
        for name in ("Bad\x00name", "Bad\x01name", "Bad\u0085name", "x" * 4097):
            with self.subTest(name_length=len(name)):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("UPDATE enumerations SET name=? WHERE id=11", (name,))
                with self.assertRaises(EnumerationXmlUnavailable):
                    document_categories_xml(self.database, **approval)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM enumerations")
            db.executemany(
                "INSERT INTO enumerations (id,position,name,type,project_id,parent_id,is_default,active) "
                "VALUES (?,?,?,'DocumentCategory',NULL,NULL,0,1)",
                [(i, i, f"Row {i}") for i in range(1, 258)],
            )
        with self.assertRaises(EnumerationXmlUnavailable):
            document_categories_xml(self.database, expected_anonymous_id=1,
                                    expected_count=257, expected_digest="a" * 64)

    def test_unavailable_wal_sidecars_fail_closed(self):
        empty = ["document-category-xml-v1", 1, "login_required=0", "rest_api_enabled=1",
                 "document_categories", "document_category", 0, 0]
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual("wal", db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        self.assertFalse(Path(f"{self.database}-wal").exists())
        with self.assertRaises(EnumerationXmlUnavailable):
            document_categories_xml(self.database, expected_anonymous_id=1,
                                    expected_count=0,
                                    expected_digest=enumeration_xml_digest(empty))


if __name__ == "__main__":
    unittest.main()
