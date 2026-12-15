# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify bounded Version detail XML snapshots and fail-closed policy."""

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
from python_version_detail_xml_route import (  # noqa: E402
    VersionDetailXmlUnavailable, _digest, _secure_fingerprint,
    version_detail_xml,
)


class VersionDetailXmlRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "version.sqlite3"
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
            INSERT INTO projects VALUES (3,'Roadmap & < 海',1,1,NULL);
            CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY,
                project_id INTEGER, name TEXT);
            INSERT INTO enabled_modules VALUES (7,3,'issue_tracking');
            INSERT INTO enabled_modules VALUES (8,3,'time_tracking');
            CREATE TABLE custom_fields (type TEXT);
            CREATE TABLE custom_values (customized_type TEXT, customized_id INTEGER);
            CREATE TABLE issues (fixed_version_id INTEGER);
            CREATE TABLE versions (id INTEGER PRIMARY KEY, project_id INTEGER,
                name TEXT, description TEXT, status TEXT, effective_date TEXT,
                sharing TEXT, wiki_page_title TEXT, created_on TEXT, updated_on TEXT);
            INSERT INTO versions VALUES (11,3,'A & < 海',NULL,'open',NULL,
                'none','Roadmap','2020-01-01 00:00:00','2021-02-03 00:00:00');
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
            "redmine.version.detail.xml.approval.v1", 11, 3,
            "Roadmap & < 海", 7, 8, 5, "1", "A & < 海", None,
            "open", None, "none", "Roadmap", "0.0", "0.0",
            "2020-01-01T00:00:00Z", "2021-02-03T00:00:00Z",
        ]

    def render(self, **kwargs):
        options = dict(version_id=11, project_id=3, admin_id=5,
                       expected_digest=_digest(self.values))
        options.update(kwargs)
        return version_detail_xml(self.path, **options)

    def test_exact_xml_with_nil_fields_and_escaping(self):
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<version><id>11</id>'
            b'<project id="3" name="Roadmap &amp; &lt; \xe6\xb5\xb7"/>'
            b'<name>A &amp; &lt; \xe6\xb5\xb7</name><description/>'
            b'<status>open</status><due_date/><sharing>none</sharing>'
            b'<wiki_page_title>Roadmap</wiki_page_title>'
            b'<estimated_hours>0.0</estimated_hours><spent_hours>0.0</spent_hours>'
            b'<created_on>2020-01-01T00:00:00Z</created_on>'
            b'<updated_on>2021-02-03T00:00:00Z</updated_on></version>',
            self.render(),
        )

    def test_changed_policy_version_or_related_work_cannot_reuse_approval(self):
        for sql, undo in (
            ("UPDATE users SET admin=0 WHERE id=5", "UPDATE users SET admin=1 WHERE id=5"),
            ("UPDATE projects SET is_public=0 WHERE id=3",
             "UPDATE projects SET is_public=1 WHERE id=3"),
            ("DELETE FROM enabled_modules WHERE id=7",
             "INSERT INTO enabled_modules VALUES (7,3,'issue_tracking')"),
            ("INSERT INTO custom_fields VALUES ('VersionCustomField')",
             "DELETE FROM custom_fields"),
            ("INSERT INTO custom_values VALUES ('Version',11)",
             "DELETE FROM custom_values"),
            ("INSERT INTO issues VALUES (11)", "DELETE FROM issues"),
            ("UPDATE versions SET name='Changed' WHERE id=11",
             "UPDATE versions SET name='A & < 海' WHERE id=11"),
            ("UPDATE versions SET sharing='system' WHERE id=11",
             "UPDATE versions SET sharing='none' WHERE id=11"),
        ):
            with self.subTest(sql=sql):
                self.db.execute(sql)
                self.db.commit()
                try:
                    with self.assertRaises(VersionDetailXmlUnavailable):
                        self.render()
                finally:
                    self.db.execute(undo)
                    self.db.commit()

    def test_invalid_certificate_and_missing_sidecars_fall_back(self):
        for options in (
            {"expected_digest": "0" * 64}, {"admin_id": 0},
            {"project_id": 10}, {"version_id": 2**63},
        ):
            with self.subTest(options=options), self.assertRaises(VersionDetailXmlUnavailable):
                self.render(**options)
        self.db.close()
        self.assertFalse(Path(f"{self.path}-wal").exists())
        with self.assertRaises(VersionDetailXmlUnavailable):
            self.render()

    def test_escaped_body_above_limit_falls_back(self):
        name = "&" * 4096
        self.db.execute("UPDATE versions SET name = ? WHERE id = 11", (name,))
        self.db.commit()
        self.values[8] = name
        with self.assertRaisesRegex(VersionDetailXmlUnavailable, "XML exceeds limit"):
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

        with patch("python_version_detail_xml_route._secure_fingerprint",
                   side_effect=replace_at_second_fingerprint):
            with self.assertRaises(VersionDetailXmlUnavailable):
                self.render()
        self.assertEqual(2, calls)
        self.assertNotEqual(original_inode, target.stat().st_ino)

    def test_database_wal_and_shm_replacement_fall_back(self):
        for suffix in ("", "-wal", "-shm"):
            with self.subTest(suffix=suffix):
                self.assert_replaced_file_falls_back(suffix)

    def test_expired_renderer_deadline_falls_back(self):
        with patch("python_version_detail_xml_route.READ_SECONDS", 0.0):
            with self.assertRaises(VersionDetailXmlUnavailable):
                self.render()


if __name__ == "__main__":
    unittest.main()
