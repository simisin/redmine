# SPDX-License-Identifier: GPL-2.0-or-later
"""First-request delivery uses one authorized SQLite WAL snapshot per request."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import python_direct_reads as direct  # noqa: E402
from python_issue_status_supervisor import _database_reader  # noqa: E402


class DirectReadTests(unittest.IsolatedAsyncioTestCase):
    target = b"/issue_statuses.json"

    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(root).resolve() / "test.db"
        self.writer = self.enterContext(closing(sqlite3.connect(self.db)))
        self.writer.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE schema_migrations(version TEXT);
            CREATE TABLE settings(name TEXT, value TEXT);
            CREATE TABLE users(id INTEGER, type TEXT, status INTEGER, admin INTEGER, lastname TEXT);
            CREATE TABLE issue_statuses(id INTEGER, name TEXT, position INTEGER, is_closed INTEGER, description TEXT);
            CREATE TABLE trackers(id INTEGER, name TEXT, position INTEGER, description TEXT, fields_bits INTEGER,
                                  default_status_id INTEGER);
            INSERT INTO trackers VALUES (1,'Bug',1,NULL,0,1);
            CREATE TABLE custom_fields(id INTEGER, name TEXT, position INTEGER, multiple INTEGER,
                                       type TEXT, visible INTEGER);
            CREATE TABLE enumerations(id INTEGER, name TEXT, position INTEGER, is_default INTEGER, active INTEGER,
                                      type TEXT, project_id INTEGER);
            INSERT INTO enumerations VALUES (1,'High',1,1,1,'IssuePriority',NULL);
            CREATE TABLE roles(id INTEGER, name TEXT, builtin INTEGER, position INTEGER, assignable INTEGER,
                               issues_visibility TEXT, time_entries_visibility TEXT, users_visibility TEXT,
                               permissions TEXT);
            INSERT INTO roles VALUES (1,'Developer',0,1,1,'default','own','all','--- :view_issues');
            INSERT INTO roles VALUES (2,'Anonymous',2,2,0,'all','own','all',NULL);
            INSERT INTO settings VALUES ('rest_api_enabled','1'), ('login_required','0');
            INSERT INTO users VALUES (7, 'AnonymousUser', 0, 0, 'Anonymous');
            INSERT INTO issue_statuses VALUES (1, 'Open', 1, 0, NULL);
        """)
        info = self.db.stat()
        self.reader = self.enterContext(_database_reader(self.db, (info.st_dev, info.st_ino)))
        self.delivery = direct.DirectReads(self.db, self.reader)

    async def test_first_request_and_edits_use_fresh_data(self):
        with patch.object(direct, "_render", wraps=direct._render) as render:
            first, body = await self.delivery.read(self.target, 1)
            again, repeated = await self.delivery.read(self.target, 1)
            self.assertEqual(render.call_count, 2)
        self.assertEqual(body, b'{"issue_statuses":[{"id":1,"name":"Open","is_closed":false,"description":null}]}')
        self.assertEqual(repeated, body)
        self.assertNotEqual(dict(first)[b"x-request-id"], dict(again)[b"x-request-id"])
        self.assertEqual(dict(first)[b"etag"], b'W/"' + hashlib.sha256(body).hexdigest()[:32].encode() + b'"')
        with self.writer:
            self.writer.execute("UPDATE issue_statuses SET name='Changed'")
        headers, updated = await self.delivery.read(self.target, 1)
        self.assertIn(b"Changed", updated)
        self.assertNotEqual(dict(first)[b"etag"], dict(headers)[b"etag"])

    def test_login_policy_rechecked_on_native_success(self):
        self.assertIsNone(self.delivery.login_denial())
        with self.writer:
            self.writer.execute("UPDATE settings SET value='1' WHERE name='login_required'")
        status, headers = self.delivery.login_denial()
        self.assertEqual(status, 401)
        self.assertEqual(dict(headers)[b"www-authenticate"], b'Basic realm="Redmine API"')
        self.assertEqual(dict(headers)[b"content-length"], b"0")
        self.assertEqual(dict(headers)[b"cache-control"], b"no-store")
        with self.writer:
            self.writer.execute("UPDATE settings SET value='0' WHERE name='rest_api_enabled'")
        status, headers = self.delivery.login_denial()
        self.assertEqual(status, 403)
        self.assertNotIn(b"www-authenticate", dict(headers))
        with self.writer:
            self.writer.execute("INSERT INTO settings VALUES ('login_required','0')")
        with self.assertRaises(OSError):
            self.delivery.login_denial()
        self.reader.close()
        with self.assertRaises(OSError):
            self.delivery.login_denial()

    async def test_commit_during_snapshot_discards_bytes(self):
        render = direct._render

        def racing_render(database, target):
            body = render(database, target)
            with closing(sqlite3.connect(database)) as writer, writer:
                writer.execute("UPDATE settings SET value='1' WHERE name='login_required'")
            return body

        with patch.object(direct, "_render", side_effect=racing_render):
            self.assertIsNone(await self.delivery.read(self.target, 1))
        self.assertIsNone(await self.delivery.read(self.target, 1))

    async def test_policy_and_identity_must_be_proven_on_first_read(self):
        for statement in (
            "UPDATE settings SET value='1' WHERE name='login_required'",
            "UPDATE settings SET value='0' WHERE name='rest_api_enabled'",
            "INSERT INTO settings VALUES ('login_required','0')",
            "INSERT INTO settings VALUES ('plugin_extra','1')",
            "INSERT INTO schema_migrations VALUES ('1-extra')",
            "UPDATE users SET admin=1",
            "DELETE FROM settings WHERE name='login_required'",
            "UPDATE users SET lastname='Other'",
            "INSERT INTO users SELECT * FROM users",
        ):
            with self.subTest(statement=statement):
                with self.writer:
                    self.writer.execute(statement)
                for target in (self.target, b"/roles/1.xml"):
                    self.assertIsNone(await self.delivery.read(target, 1))
                self.writer.executescript("""
                    DELETE FROM schema_migrations;
                    DELETE FROM users;
                    INSERT INTO users VALUES (7,'AnonymousUser',0,0,'Anonymous');
                    DELETE FROM settings;
                    INSERT INTO settings VALUES ('rest_api_enabled','1'),('login_required','0');
                """)

    async def test_dangling_default_status_and_blank_names_use_rails(self):
        target = b"/trackers.xml"
        self.assertIsNotNone(await self.delivery.read(target, 1))
        with self.writer:
            self.writer.execute("UPDATE trackers SET default_status_id=99")
        self.assertIsNone(await self.delivery.read(target, 1))
        with self.writer:
            self.writer.execute("UPDATE trackers SET default_status_id=NULL")
        self.assertIsNotNone(await self.delivery.read(target, 1))
        with self.writer:
            self.writer.execute("UPDATE trackers SET default_status_id=1")
            self.writer.execute("UPDATE issue_statuses SET name='  '")
            self.writer.execute("UPDATE enumerations SET name='  '")
        for path in (target, self.target, b"/enumerations/issue_priorities.json"):
            self.assertIsNone(await self.delivery.read(path, 1))

    async def test_enumeration_fields_use_rails_even_if_hidden(self):
        target = b"/enumerations/issue_priorities.json"
        self.assertIsNotNone(await self.delivery.read(target, 1))
        with self.writer:
            self.writer.execute("INSERT INTO custom_fields(type,visible) VALUES ('IssuePriorityCustomField',0)")
        self.assertIsNone(await self.delivery.read(target, 1))

    async def test_only_ordinary_roles_and_ordered_lists(self):
        _, body = await self.delivery.read(b"/roles/1.json", 1)
        self.assertEqual(json.loads(body)["role"]["permissions"], ["view_issues"])
        _, xml = await self.delivery.read(b"/roles.xml", 1)
        self.assertIn(b"Developer", xml)
        self.assertNotIn(b"Anonymous", xml)
        for target in (b"/roles/2.xml", b"/roles/100.json", b"/roles/01.xml", b"/other.json"):
            self.assertIsNone(await self.delivery.read(target, 1))
        with self.writer:
            self.writer.execute("UPDATE roles SET builtin=0,position=1 WHERE id=2")
            self.writer.execute("UPDATE roles SET users_visibility='other' WHERE id=1")
        self.assertIsNone(await self.delivery.read(b"/roles.json", 1))
        self.assertIsNone(await self.delivery.read(b"/roles/1.json", 1))

    async def test_read_bounds_and_observer(self):
        with patch.object(direct, "_render", return_value=b"x" * (direct.MAX_BODY_BYTES + 1)):
            self.assertIsNone(await self.delivery.read(self.target, 1))
        with patch.object(direct.asyncio, "to_thread", side_effect=TimeoutError):
            self.assertIsNone(await self.delivery.read(self.target, 1))
        self.reader.execute("BEGIN")
        self.assertIsNone(await self.delivery.read(self.target, 1))
        self.reader.rollback()
        with patch.object(direct, "_owned_file", return_value=(0, 0)):
            with self.assertRaises(OSError):
                await self.delivery.read(self.target, 1)
        self.reader.close()
        self.assertIsNone(await self.delivery.read(self.target, 1))

    async def test_non_wal_files_use_per_request_protocol(self):
        other = self.db.with_name("other.db")
        with closing(sqlite3.connect(other)) as writer:
            writer.execute("CREATE TABLE harmless(id INTEGER)")
        info = other.stat()
        with _database_reader(other, (info.st_dev, info.st_ino)) as reader:
            ordinary = direct.DirectReads(other, reader)
            self.assertIsNone(await ordinary.read(self.target, 1))
