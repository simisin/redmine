# SPDX-License-Identifier: GPL-2.0-or-later
"""Direct reads require a fresh matching snapshot on one live WAL generation."""

from contextlib import closing
import hashlib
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
    peer = b"127.0.0.1"
    headers = [(b"host", b"redmine.example"), (b"accept-encoding", b"identity")]

    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(root).resolve() / "test.db"
        self.writer = self.enterContext(closing(sqlite3.connect(self.db)))
        self.writer.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE schema_migrations(version TEXT);
            CREATE TABLE settings(name TEXT, value TEXT);
            CREATE TABLE users(id INTEGER, type TEXT, status INTEGER, admin INTEGER);
            CREATE TABLE issue_statuses(id INTEGER, name TEXT, position INTEGER, is_closed INTEGER, description TEXT);
            INSERT INTO settings VALUES ('rest_api_enabled','1'), ('login_required','0');
            INSERT INTO users VALUES (7, 'AnonymousUser', 0, 0);
            INSERT INTO issue_statuses VALUES (1, 'Open', 1, 0, NULL);
        """)
        info = self.db.stat()
        self.reader = self.enterContext(_database_reader(self.db, (info.st_dev, info.st_ino)))
        self.delivery = direct.DirectReads(self.db, self.reader)
        self.body = direct._render(self.db, self.target)
        self.stable = list(direct._stable(self.target, self.body, hashlib.sha256(self.body).digest()).items())

    def key(self):
        key = self.delivery.begin(self.target, self.peer, self.headers)
        self.assertIsNotNone(key)
        return key

    async def test_same_request_recomputes_bytes_but_never_extends_lifetime(self):
        key = self.key()
        self.assertIsNone(await self.delivery.read(key, 1))
        self.delivery.remember(key, self.stable, self.body)
        expiry = self.delivery._known[key].expires
        with patch.object(direct, "_render", wraps=direct._render) as render:
            headers, body = await self.delivery.read(self.key(), 1)
            again, other = await self.delivery.read(self.key(), 1)
            self.assertEqual(render.call_count, 2)
        self.assertEqual(body, self.body)
        self.assertEqual(other, self.body)
        self.assertNotEqual(dict(headers)[b"x-request-id"], dict(again)[b"x-request-id"])
        self.assertEqual(dict(headers)[b"etag"], dict(self.stable)[b"etag"])
        self.assertEqual(expiry, self.delivery._known[key].expires)
        with patch.object(direct, "LIFETIME_SECONDS", -1):
            self.delivery.remember(key, self.stable, self.body)
        self.assertIsNone(await self.delivery.read(key, 1))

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

    async def test_profile_isolation_and_bounded_entries(self):
        key = self.key()
        self.delivery.remember(key, self.stable, self.body)
        for path, peer, extras in (
            (b"/issue_statuses.xml", self.peer, []),
            (self.target, b"127.0.0.2", []),
            (self.target, self.peer, [(b"user-agent", b"another")]),
        ):
            changed = self.delivery.begin(path, peer, self.headers + extras)
            self.assertIsNone(await self.delivery.read(changed, 1))
        for i in range(direct.MAX_OBSERVATIONS):
            new = self.delivery.begin(self.target, self.peer, self.headers + [(b"user-agent", str(i).encode())])
            self.delivery.remember(new, self.stable, self.body)
        self.assertNotIn(key, self.delivery._known)
        self.assertEqual(len(self.delivery._known), direct.MAX_OBSERVATIONS)

    async def test_changed_content_or_commit_during_read_requires_new_approval(self):
        key = self.key()
        self.delivery.remember(key, self.stable, self.body)
        with patch.object(direct, "_render", return_value=b"other"):
            self.assertIsNone(await self.delivery.read(key, 1))
        self.assertIsNone(await self.delivery.read(key, 1))
        self.delivery.remember(key, self.stable, self.body)
        with self.writer:
            self.writer.execute("INSERT INTO schema_migrations VALUES ('100')")
        self.assertNotEqual(self.key(), key)
        self.assertIsNone(await self.delivery.read(key, 1))
        self.delivery.remember(key, self.stable, self.body)
        self.assertIsNone(await self.delivery.read(self.key(), 1))

    async def test_failed_read_preserves_newer_concurrent_approval(self):
        key = self.key()
        self.delivery.remember(key, self.stable, self.body)

        async def replace_observation(*args):
            self.delivery.remember(key, self.stable, self.body)
            raise ValueError

        with patch.object(direct.asyncio, "to_thread", new=replace_observation):
            self.assertIsNone(await self.delivery.read(key, 1))
        self.assertIsNotNone(await self.delivery.read(key, 1))

    async def test_invalid_policy_blocks_even_if_a_digest_is_known(self):
        for statement in (
            "UPDATE settings SET value='1' WHERE name='login_required'",
            "UPDATE settings SET value='0' WHERE name='rest_api_enabled'",
            "INSERT INTO settings VALUES ('login_required','0')",
            "INSERT INTO settings VALUES ('plugin_extra','1')",
            "INSERT INTO schema_migrations VALUES ('1-extra')",
            "UPDATE users SET admin=1",
        ):
            with self.subTest(statement=statement):
                with self.writer:
                    self.writer.execute(statement)
                key = self.key()
                self.delivery.remember(key, self.stable, self.body)
                self.assertIsNone(await self.delivery.read(key, 1))
                with self.writer:
                    self.writer.executescript("""
                        DELETE FROM schema_migrations;
                        UPDATE users SET admin=0;
                        DELETE FROM settings;
                        INSERT INTO settings VALUES ('rest_api_enabled','1'),('login_required','0');
                    """)

    async def test_unknown_headers_or_non_wal_files_do_not_enable_reuse(self):
        key = self.key()
        for headers in (self.stable[:-1], self.stable * 2, self.stable + [(b"set-cookie", b"x")]):
            self.delivery.remember(key, headers, self.body)
            self.assertIsNone(await self.delivery.read(key, 1))
        other = self.db.with_name("other.db")
        with closing(sqlite3.connect(other)) as writer:
            writer.execute("CREATE TABLE harmless(id INTEGER)")
        info = other.stat()
        with _database_reader(other, (info.st_dev, info.st_ino)) as reader:
            ordinary = direct.DirectReads(other, reader)
            self.assertIsNone(ordinary.begin(self.target, self.peer, self.headers))
