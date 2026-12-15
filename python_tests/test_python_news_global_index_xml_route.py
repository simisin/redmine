# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify bounded anonymous global News XML snapshots and fallback."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_news_global_index_xml_route import (  # noqa: E402
    NewsGlobalIndexXmlUnavailable, _digest, _readiness, news_global_index_xml,
)


class NewsGlobalIndexXmlRouteTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "news.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.assertEqual("wal", self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        self.db.executescript("""
            CREATE TABLE settings (name TEXT, value TEXT);
            INSERT INTO settings VALUES ('rest_api_enabled','1');
            CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                lastname TEXT, firstname TEXT);
            INSERT INTO users VALUES (2,'User',1,'Smith','John');
            INSERT INTO users VALUES (5,'AnonymousUser',0,'Anonymous','');
            INSERT INTO users VALUES (7,'GroupAnonymous',1,'Anonymous','');
            CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                permissions TEXT, settings TEXT);
            INSERT INTO roles VALUES (6,2,'permissions',NULL);
            CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT,
                status INTEGER, is_public INTEGER, parent_id INTEGER);
            INSERT INTO projects VALUES (1,'Sample',1,1,NULL);
            CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY,
                project_id INTEGER, name TEXT);
            INSERT INTO enabled_modules VALUES (8,1,'news');
            CREATE TABLE members (id INTEGER PRIMARY KEY, user_id INTEGER);
            CREATE TABLE attachments (id INTEGER PRIMARY KEY, container_type TEXT);
            CREATE TABLE comments (id INTEGER PRIMARY KEY, commented_type TEXT);
            CREATE TABLE news (id INTEGER PRIMARY KEY, project_id INTEGER,
                author_id INTEGER, title TEXT, summary TEXT, description TEXT,
                created_on TEXT, comments_count INTEGER NOT NULL DEFAULT 0);
        """)
        self.db.commit()
        self.path.chmod(0o600)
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

    def insert(self, count):
        start = self.db.execute("SELECT COUNT(*) FROM news").fetchone()[0]
        self.db.executemany(
            "INSERT INTO news (id, project_id, author_id, title, summary, "
            "description, created_on) VALUES (?,?,?,?,?,?,?)",
            [(1000 + index, 1, 2, f"Title {index}", None,
              f"Description {index}", f"2026-12-14 00:00:{index:02d}")
             for index in range(start, start + count)],
        )
        self.db.commit()

    def values(self, count):
        project = [1, "Sample", 1, 1, None, 8, "news"] if count else [
            0, None, None, None, None, None, None,
        ]
        values = [
            "redmine.news.global.index.xml.approval.v1",
            "redmine.example.test",
            5, "AnonymousUser", 0, "Anonymous", 7, "GroupAnonymous", 1,
            6, 2, "permissions", None, "1", None, None,
            *project, count, 0, 25,
        ]
        for index in reversed(range(count)):
            values.extend([
                1000 + index, 1, 2, "User", 1, "John", "Smith", "John Smith",
                f"Title {index}", None, f"Description {index}",
                f"2026-12-14T00:00:{index:02d}Z",
            ])
        return values

    def render(self, count):
        return news_global_index_xml(
            self.path, expected_count=count,
            expected_project_id=1 if count else 0,
            expected_digest=_digest(self.values(count)),
            expected_host="redmine.example.test",
        )

    def test_empty_one_two_and_twenty_five(self):
        self.assertTrue(_readiness(self.path))
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<news total_count="0" offset="0" limit="25" type="array"></news>',
            self.render(0),
        )
        self.insert(1)
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<news total_count="1" offset="0" limit="25" type="array">'
            b'<news><id>1000</id><project id="1" name="Sample"/>'
            b'<author id="2" name="John Smith"/><title>Title 0</title>'
            b'<summary/><description>Description 0</description>'
            b'<created_on>2026-12-14T00:00:00Z</created_on></news></news>',
            self.render(1),
        )
        self.insert(24)
        self.assertEqual(25, self.render(25).count(b"<news><id>"))
        self.db.execute("INSERT INTO news (id, project_id, author_id, title, summary, "
                        "description, created_on) VALUES (?,?,?,?,?,?,?)",
                        (1025, 1, 2, "Extra", None, "Extra", "2026-12-14 00:00:25"))
        self.db.commit()
        with self.assertRaises(NewsGlobalIndexXmlUnavailable):
            self.render(25)

    def test_unicode_escaping_nil_and_empty_summary(self):
        self.insert(2)
        self.db.execute("UPDATE projects SET name = '雪 & Ω'")
        self.db.execute("UPDATE news SET title = '東京 <β>', summary = '' WHERE id = 1001")
        self.db.commit()
        values = self.values(2)
        values[17] = "雪 & Ω"
        values[34] = "東京 <β>"
        values[35] = ""
        body = news_global_index_xml(
            self.path, expected_count=2, expected_project_id=1,
            expected_digest=_digest(values), expected_host="redmine.example.test",
        )
        self.assertIn('<summary></summary>'.encode(), body)
        self.assertIn('<summary/>'.encode(), body)
        self.assertIn('東京 &lt;β&gt;'.encode(), body)

    def test_mutation_policy_and_order_fail_closed(self):
        self.insert(2)
        approved = _digest(self.values(2))
        self.db.execute("UPDATE news SET id = 1002 WHERE id = 1001")
        self.db.commit()
        with self.assertRaises(NewsGlobalIndexXmlUnavailable):
            news_global_index_xml(self.path, expected_count=2,
                expected_project_id=1, expected_digest=approved,
                expected_host="redmine.example.test")
        self.db.execute("UPDATE news SET id = 1001 WHERE id = 1002")
        self.db.execute("UPDATE news SET created_on = '2026-12-14 00:00:00' WHERE id = 1001")
        self.db.commit()
        with self.assertRaises(NewsGlobalIndexXmlUnavailable):
            self.render(2)

    def test_first_use_and_policy_changes_fail_closed(self):
        self.insert(1)
        self.db.execute("UPDATE news SET comments_count = 1 WHERE id = 1000")
        self.db.commit()
        with self.assertRaises(NewsGlobalIndexXmlUnavailable):
            self.render(1)
        self.db.execute("UPDATE news SET comments_count = 0 WHERE id = 1000")
        self.db.commit()
        self.db.execute("DELETE FROM users WHERE id = 7")
        self.db.commit()
        self.assertFalse(_readiness(self.path))
        with self.assertRaises(NewsGlobalIndexXmlUnavailable):
            self.render(1)

    def test_oversized_or_wrong_typed_source_fails_before_materialization(self):
        self.insert(1)
        self.db.execute("UPDATE news SET title = ? WHERE id = 1000", ("X" * 100_000,))
        self.db.commit()
        with self.assertRaises(NewsGlobalIndexXmlUnavailable):
            self.render(1)
        self.db.execute("UPDATE news SET title = ? WHERE id = 1000",
                        (sqlite3.Binary(b"Title"),))
        self.db.commit()
        with self.assertRaises(NewsGlobalIndexXmlUnavailable):
            self.render(1)


if __name__ == "__main__":
    unittest.main()
