# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify bounded anonymous Issue category XML snapshots and fallback."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_issue_category_detail_xml_route import (  # noqa: E402
    IssueCategoryDetailXmlUnavailable, _digest, issue_category_detail_xml,
    principal_ready,
)


class IssueCategoryDetailXmlRouteTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "category.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.assertEqual("wal", self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        self.db.executescript("""
            CREATE TABLE settings (name TEXT, value TEXT);
            INSERT INTO settings VALUES ('rest_api_enabled','1');
            INSERT INTO settings VALUES ('login_required','0');
            CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER);
            INSERT INTO users VALUES (5,'AnonymousUser',0);
            CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                permissions TEXT);
            INSERT INTO roles VALUES (6,2,'---\n- :view_issues\n');
            CREATE TABLE projects (id INTEGER PRIMARY KEY, status INTEGER,
                is_public INTEGER, parent_id INTEGER, name TEXT);
            INSERT INTO projects VALUES (3,1,1,NULL,'A & "B');
            CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY,
                project_id INTEGER, name TEXT);
            INSERT INTO enabled_modules VALUES (7,3,'issue_tracking');
            CREATE TABLE issue_categories (id INTEGER PRIMARY KEY,
                project_id INTEGER, name TEXT, assigned_to_id INTEGER);
            INSERT INTO issue_categories VALUES (9,3,'R <S>',NULL);
        """)
        self.db.commit()
        prior = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore():
            if prior is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = prior
            time.tzset()

        self.addCleanup(restore)
        self.values = [
            "redmine.issue.category.detail.xml.approval.v1", 9, 3, 5,
            "AnonymousUser", 0, 6, 2, "---\n- :view_issues\n", "1", "0",
            1, 1, None, 'A & "B', 7, "issue_tracking", 3, "R <S>", None,
        ]

    def render(self, **options):
        expected = dict(
            category_id=9, project_id=3, anonymous_id=5,
            expected_digest=_digest(self.values),
        )
        expected.update(options)
        return issue_category_detail_xml(self.path, **expected)

    def update(self, statement, parameters=()):
        self.db.execute(statement, parameters)
        self.db.commit()

    def test_exact_xml_and_principal_ready(self):
        self.assertTrue(principal_ready(self.path))
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<issue_category><id>9</id>'
            b'<project id="3" name="A &amp; &quot;B"/>'
            b'<name>R &lt;S&gt;</name></issue_category>', self.render(),
        )

    def test_unicode_names_match_builder_bytes(self):
        self.update("UPDATE projects SET name = ? WHERE id = 3", ("雪 & Ω",))
        self.update("UPDATE issue_categories SET name = ? WHERE id = 9", ("東京 <β>",))
        self.values[14] = "雪 & Ω"
        self.values[18] = "東京 <β>"
        self.assertEqual(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<issue_category><id>9</id>'
            '<project id="3" name="雪 &amp; Ω"/>'
            '<name>東京 &lt;β&gt;</name></issue_category>'.encode("utf-8"),
            self.render(),
        )

    def test_certificate_binds_all_state(self):
        original = _digest(self.values)
        for index in range(1, len(self.values)):
            values = self.values.copy()
            values[index] = 0 if values[index] is None else None
            self.assertNotEqual(original, _digest(values))
            with self.assertRaises(IssueCategoryDetailXmlUnavailable):
                self.render(expected_digest=_digest(values))
        self.update("UPDATE enabled_modules SET id = 8 WHERE id = 7")
        with self.assertRaises(IssueCategoryDetailXmlUnavailable):
            self.render()
        self.values[15] = 8
        self.assertTrue(self.render().endswith(b'</issue_category>'))

    def test_policy_and_data_changes_use_rails(self):
        for change, restore in (
            ("UPDATE roles SET builtin = 0", "UPDATE roles SET builtin = 2"),
            ("UPDATE users SET status = 1", "UPDATE users SET status = 0"),
            ("UPDATE projects SET parent_id = 1", "UPDATE projects SET parent_id = NULL"),
            ("UPDATE projects SET is_public = 0", "UPDATE projects SET is_public = 1"),
            ("UPDATE issue_categories SET assigned_to_id = 8",
             "UPDATE issue_categories SET assigned_to_id = NULL"),
            ("UPDATE issue_categories SET name = char(128)",
             "UPDATE issue_categories SET name = 'R <S>'"),
            ("UPDATE settings SET value = '0' WHERE name = 'rest_api_enabled'",
             "UPDATE settings SET value = '1' WHERE name = 'rest_api_enabled'"),
        ):
            self.update(change)
            with self.assertRaises(IssueCategoryDetailXmlUnavailable):
                self.render()
            self.update(restore)
        self.assertTrue(self.render().endswith(b'</issue_category>'))

    def test_missing_principal_is_detected_before_marked_request(self):
        self.update("DELETE FROM users WHERE id = 5")
        self.assertFalse(principal_ready(self.path))
        with self.assertRaises(IssueCategoryDetailXmlUnavailable):
            self.render()

    def test_invalid_input_and_changed_snapshot_use_rails(self):
        for value in (0, -1, True, 2**63):
            with self.assertRaises(IssueCategoryDetailXmlUnavailable):
                self.render(category_id=value)
        with patch(
            "python_issue_category_detail_xml_route._secure_fingerprint",
            side_effect=[(1,), (2,)],
        ):
            with self.assertRaises(IssueCategoryDetailXmlUnavailable):
                self.render()
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        with self.assertRaises(IssueCategoryDetailXmlUnavailable):
            self.render()


if __name__ == "__main__":
    unittest.main()
