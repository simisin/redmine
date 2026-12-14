# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded anonymous project XML snapshot."""

import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_projects_xml_route import (  # noqa: E402
    ProjectsXmlUnavailable,
    _digest,
    projects_xml,
)


class ProjectsXmlRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "projects-xml.sqlite3"
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz, old_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                    permissions TEXT);
                CREATE TABLE members (id INTEGER PRIMARY KEY, user_id INTEGER);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE custom_values (id INTEGER PRIMARY KEY,
                    customized_type TEXT, customized_id INTEGER);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT,
                    identifier TEXT, description TEXT, homepage TEXT,
                    status INTEGER, is_public INTEGER, inherit_members INTEGER,
                    created_on TEXT, updated_on TEXT, parent_id INTEGER, lft INTEGER);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO settings VALUES (2, 'login_required', '0');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO users VALUES (8, 'GroupAnonymous', 1, 'Anonymous users');
                INSERT INTO roles VALUES (9, 2, '--- []');
                INSERT INTO projects VALUES (11, 'A & <', 'a', NULL, '',
                    1, 1, 0, '2020-01-01 00:00:00',
                    '2020-02-02 00:00:00', NULL, 1);
            """)

    @staticmethod
    def restore_tz(old_tz):
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    def approval(self, ids=(11,), project_name="A & <"):
        values = [
            "redmine.projects.xml.approval.v1", 7, 9, 8, "--- []",
            "login_required=0", "rest_api_enabled=1", None, len(ids), 0, 25, *ids,
        ]
        for index, project_id in enumerate(ids):
            values.extend((
                project_id, index + 1, project_name if index == 0 else f"P{project_id}",
                "a" if index == 0 else f"p{project_id}", None, "", 1, True, False,
                "2020-01-01T00:00:00Z", "2020-02-02T00:00:00Z", None,
            ))
        values.extend((
            "anonymous_memberships=0", "group_anonymous_memberships=0",
            "project_custom_fields=0", "project_custom_values=0",
        ))
        return _digest(values)

    def render(self, ids=(11,), digest=None):
        return projects_xml(
            self.database, expected_ids=ids, expected_count=len(ids),
            expected_digest=digest or self.approval(ids),
        )

    def test_exact_bytes_and_database_unchanged(self):
        original = self.database.read_bytes()
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<projects total_count="1" offset="0" limit="25" type="array">'
            b'<project><id>11</id><name>A &amp; &lt;</name><identifier>a</identifier>'
            b'<description/><homepage></homepage><status>1</status>'
            b'<is_public>true</is_public><inherit_members>false</inherit_members>'
            b'<created_on>2020-01-01T00:00:00Z</created_on>'
            b'<updated_on>2020-02-02T00:00:00Z</updated_on></project></projects>',
            self.render(),
        )
        self.assertEqual(original, self.database.read_bytes())

    def test_zero_and_twenty_five_projects(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM projects")
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<projects total_count="0" offset="0" limit="25" type="array"></projects>',
            self.render(ids=()),
        )
        with closing(sqlite3.connect(self.database)) as db, db:
            for index in range(25):
                project_id = index + 1
                db.execute(
                    "INSERT INTO projects VALUES (?, ?, ?, NULL, '', 1, 1, 0, "
                    "'2020-01-01 00:00:00', '2020-02-02 00:00:00', NULL, ?)",
                    (project_id, "A & <" if index == 0 else f"P{project_id}",
                     "a" if index == 0 else f"p{project_id}", project_id),
                )
        self.assertEqual(25, self.render(tuple(range(1, 26))).count(b"<project>"))

    def test_authorization_and_snapshot_drifts_refuse(self):
        mutations = (
            "UPDATE settings SET value='0' WHERE name='rest_api_enabled'",
            "UPDATE settings SET value='1' WHERE name='login_required'",
            "UPDATE roles SET permissions='changed' WHERE id=9",
            "UPDATE roles SET permissions=CAST(zeroblob(1048576) AS TEXT) WHERE id=9",
            "INSERT INTO members VALUES (1, 8)",
            "INSERT INTO custom_fields VALUES (1, 'ProjectCustomField')",
            "INSERT INTO custom_values VALUES (1, 'Project', 11)",
            "UPDATE projects SET is_public=0 WHERE id=11",
            "UPDATE projects SET parent_id=3 WHERE id=11",
            "UPDATE projects SET name='Changed' WHERE id=11",
            "UPDATE projects SET lft=2 WHERE id=11",
            "UPDATE projects SET name=CAST(x'80' AS BLOB) WHERE id=11",
            "UPDATE projects SET identifier=NULL WHERE id=11",
            "UPDATE projects SET description=zeroblob(1048576) WHERE id=11",
            "UPDATE projects SET parent_id=CAST(zeroblob(1048576) AS TEXT) WHERE id=11",
            "UPDATE projects SET created_on='invalid' WHERE id=11",
            "UPDATE projects SET updated_on='2020-02-02 00:00:00.123456' WHERE id=11",
            "DELETE FROM projects WHERE id=11",
            "INSERT INTO users VALUES (10, 'AnonymousUser', 0, 'Anonymous')",
            "INSERT INTO roles VALUES (10, 2, '--- []')",
            "INSERT INTO settings VALUES (3, 'rest_api_enabled', '1')",
            "INSERT INTO settings VALUES (4, 'project_list_defaults', 'changed')",
            "UPDATE projects SET name = char(1) WHERE id=11",
            "INSERT INTO projects VALUES (12, 'Extra', 'extra', NULL, '', 1, 1, 0, "
            "'2020-01-01 00:00:00', '2020-02-02 00:00:00', NULL, 2)",
        )
        for statement in mutations:
            with self.subTest(statement=statement):
                original = self.database.read_bytes()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(statement)
                try:
                    with self.assertRaises(ProjectsXmlUnavailable):
                        self.render()
                finally:
                    self.database.write_bytes(original)

    def test_bad_approval_and_path_refuse(self):
        for ids in ((11, 11), (0,), (2**63,), [11]):
            with self.subTest(ids=ids), self.assertRaises(ProjectsXmlUnavailable):
                self.render(ids=ids)
        alias = self.database.with_name("alias.sqlite3")
        alias.symlink_to(self.database)
        with self.assertRaises(ProjectsXmlUnavailable):
            projects_xml(alias, expected_ids=(11,), expected_count=1,
                                expected_digest=self.approval())

    def test_multibyte_text_is_bounded_by_utf8_bytes(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE projects SET name = ? WHERE id = 11", ("海" * 1366,))
        with self.assertRaises(ProjectsXmlUnavailable):
            self.render()

    def test_database_file_replacement_during_read_refuses(self):
        replacement = self.database.with_name("replacement.sqlite3")
        shutil.copyfile(self.database, replacement)
        digest = _digest

        def replace_before_final_identity_check(values):
            result = digest(values)
            os.replace(replacement, self.database)
            return result

        with patch("python_projects_xml_route._digest", side_effect=replace_before_final_identity_check):
            with self.assertRaises(ProjectsXmlUnavailable):
                self.render()

    def test_journal_mode_and_handler_failure_decisions(self):
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual("wal", db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
            db.execute("UPDATE projects SET name = name WHERE id = 11")
            db.commit()
            self.assertIn(b"<project>", self.render())
        with self.assertRaises(ProjectsXmlUnavailable):
            self.render()

        real_connect = sqlite3.connect

        class UnsupportedJournal:
            def __init__(self, connection):
                self.connection = connection

            def __getattr__(self, name):
                return getattr(self.connection, name)

            def __setattr__(self, name, value):
                if name == "connection":
                    object.__setattr__(self, name, value)
                else:
                    setattr(self.connection, name, value)

            def execute(self, statement, *args):
                if statement == "PRAGMA journal_mode":
                    return SimpleNamespace(fetchone=lambda: ("off",))
                return self.connection.execute(statement, *args)

        with patch("python_projects_xml_route.sqlite3.connect", side_effect=lambda *args, **kwargs: UnsupportedJournal(real_connect(*args, **kwargs))):
            with self.assertRaises(ProjectsXmlUnavailable):
                self.render()
        with patch("python_projects_xml_route.sqlite3.connect", side_effect=sqlite3.OperationalError("synthetic failure")):
            with self.assertRaises(ProjectsXmlUnavailable):
                self.render()


if __name__ == "__main__":
    unittest.main()
