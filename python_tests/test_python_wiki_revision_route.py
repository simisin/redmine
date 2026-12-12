# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the bounded anonymous wiki prior-revision snapshot."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_wiki_revision_route import (  # noqa: E402
    WikiRevisionRouteUnavailable,
    _digest,
    wiki_revision_json,
)


class WikiRevisionRouteTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "wiki.sqlite3"
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz, old_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT, firstname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, permissions TEXT);
                CREATE TABLE members (id INTEGER PRIMARY KEY, user_id INTEGER);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, identifier TEXT, name TEXT,
                    status INTEGER, is_public INTEGER, parent_id INTEGER,
                    inherit_members INTEGER);
                CREATE TABLE wikis (id INTEGER PRIMARY KEY, project_id INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                CREATE TABLE wiki_pages (id INTEGER PRIMARY KEY, wiki_id INTEGER,
                    title TEXT, parent_id INTEGER, created_on TEXT);
                CREATE TABLE wiki_contents (id INTEGER PRIMARY KEY, page_id INTEGER,
                    version INTEGER);
                CREATE TABLE wiki_content_versions (id INTEGER PRIMARY KEY,
                    wiki_content_id INTEGER, page_id INTEGER, version INTEGER,
                    data BLOB, compression TEXT, author_id INTEGER, comments TEXT,
                    updated_on TEXT);
                INSERT INTO settings VALUES ('rest_api_enabled', '1');
                INSERT INTO settings VALUES ('login_required', '0');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous', '');
                INSERT INTO users VALUES (8, 'GroupAnonymous', 1, 'Anonymous users', '');
                INSERT INTO users VALUES (11, 'User', 1, 'Tester', 'A');
                INSERT INTO roles VALUES (9, 2, 'view_wiki_pages view_wiki_edits');
                INSERT INTO projects VALUES (1, 'guide', 'A & <', 1, 1, NULL, 0);
                INSERT INTO wikis VALUES (2, 1);
                INSERT INTO enabled_modules VALUES (3, 1, 'wiki');
                INSERT INTO wiki_pages VALUES (4, 2, 'Parent', NULL, '2020-01-01 00:00:00');
                INSERT INTO wiki_pages VALUES (5, 2, 'Page', 4, '2020-02-01 00:00:00');
                INSERT INTO wiki_contents VALUES (6, 5, 3);
                INSERT INTO wiki_content_versions VALUES
                    (12, 6, 5, 2, CAST('A & <' AS BLOB), '', 11,
                     'C > &', '2020-02-02 00:00:00');
            """)

    @staticmethod
    def restore_tz(old_tz):
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    def digest(self, *, text="A & <", parent="Parent", author_id=11,
               created="2020-02-01T00:00:00Z", updated="2020-02-02T00:00:00Z"):
        return _digest([
            "wiki-revision-v1", 7, 9, 8, "view_wiki_pages view_wiki_edits",
            "rest_api_enabled=1", "login_required=0", "user_format=default",
            1, "guide", "A & <", 1, 1, 0, 2, "wiki_module=1",
            5, 2, "Page", 4, parent, created, 6, 5, 3,
            12, 6, 5, 2, text, "", author_id, "C > &", updated,
            author_id, "A" if author_id else None,
            "Tester" if author_id else None,
            "A Tester" if author_id else None,
            "anonymous_memberships=0", "group_anonymous_memberships=0",
            "wiki_show_hooks=0",
        ])

    def render(self, *, digest=None, version=2):
        return wiki_revision_json(
            self.database, project_identifier="guide", page_title="Page",
            version=version, expected_project_id=1, expected_wiki_id=2,
            expected_page_id=5, expected_content_id=6, expected_row_id=12,
            expected_version=2, expected_author_id=11,
            expected_digest=digest or self.digest(),
        )

    def test_exact_bytes_and_read_only_database(self):
        original = self.database.read_bytes()
        self.assertEqual(
            b'{"wiki_page":{"title":"Page","parent":{"title":"Parent"},'
            b'"text":"A \\u0026 \\u003c","version":2,'
            b'"author":{"id":11,"name":"A Tester"},'
            b'"comments":"C \\u003e \\u0026",'
            b'"project":{"id":1,"name":"A \\u0026 \\u003c"},'
            b'"created_on":"2020-02-01T00:00:00Z",'
            b'"updated_on":"2020-02-02T00:00:00Z"}}',
            self.render(),
        )
        self.assertEqual(original, self.database.read_bytes())

    def test_nil_author_and_empty_datetime(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE wiki_content_versions SET author_id=NULL, updated_on='' WHERE id=12")
            db.execute("UPDATE wiki_pages SET created_on='' WHERE id=5")
        body = wiki_revision_json(
            self.database, project_identifier="guide", page_title="Page",
            version=2, expected_project_id=1, expected_wiki_id=2,
            expected_page_id=5, expected_content_id=6, expected_row_id=12,
            expected_version=2, expected_author_id=0,
            expected_digest=self.digest(author_id=None, created=None, updated=None),
        )
        self.assertNotIn(b'"author"', body)
        self.assertIn(b'"created_on":null,"updated_on":null', body)

    def test_snapshot_drift_and_bounded_fields_refuse(self):
        mutations = (
            "UPDATE settings SET value='0' WHERE name='rest_api_enabled'",
            "INSERT INTO settings VALUES ('user_format', 'lastname_firstname')",
            "INSERT INTO members VALUES (1, 7)",
            "UPDATE roles SET permissions='other' WHERE id=9",
            "UPDATE roles SET permissions='" + "A" * 16_385 + "' WHERE id=9",
            "UPDATE projects SET is_public=0 WHERE id=1",
            "UPDATE projects SET name='changed' WHERE id=1",
            "UPDATE wiki_pages SET title='Changed' WHERE id=5",
            "UPDATE wiki_pages SET title='" + "A" * 4097 + "' WHERE id=4",
            "UPDATE wiki_pages SET wiki_id=3 WHERE id=4",
            "UPDATE wiki_contents SET version=2 WHERE id=6",
            "DELETE FROM wiki_contents WHERE id=6",
            "UPDATE wiki_content_versions SET data=CAST('changed' AS BLOB) WHERE id=12",
            "UPDATE wiki_content_versions SET data=zeroblob(16385) WHERE id=12",
            "UPDATE wiki_content_versions SET compression='gzip' WHERE id=12",
            "UPDATE wiki_content_versions SET wiki_content_id=9 WHERE id=12",
            "UPDATE wiki_content_versions SET page_id=9 WHERE id=12",
            "UPDATE wiki_content_versions SET version=1 WHERE id=12",
            "UPDATE wiki_content_versions SET updated_on='bad' WHERE id=12",
            "UPDATE users SET firstname='changed' WHERE id=11",
            "INSERT INTO wiki_content_versions VALUES (13, 6, 5, 2, x'41', '', 11, '', NULL)",
            "INSERT INTO wiki_pages VALUES (13, 2, 'page', NULL, NULL)",
        )
        for statement in mutations:
            with self.subTest(statement=statement[:80]):
                original = self.database.read_bytes()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(statement)
                try:
                    with self.assertRaises(WikiRevisionRouteUnavailable):
                        self.render()
                finally:
                    self.database.write_bytes(original)

    def test_bad_approval_and_path_refuse(self):
        with self.assertRaises(WikiRevisionRouteUnavailable):
            self.render(digest="0" * 64)
        with self.assertRaises(WikiRevisionRouteUnavailable):
            self.render(version=3)
        link = self.database.with_name("link.sqlite3")
        link.symlink_to(self.database)
        with self.assertRaises(WikiRevisionRouteUnavailable):
            wiki_revision_json(
                link, project_identifier="guide", page_title="Page", version=2,
                expected_project_id=1, expected_wiki_id=2, expected_page_id=5,
                expected_content_id=6, expected_row_id=12, expected_version=2,
                expected_author_id=11, expected_digest=self.digest(),
            )


if __name__ == "__main__":
    unittest.main()
