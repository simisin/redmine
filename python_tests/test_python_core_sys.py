# SPDX-License-Identifier: GPL-2.0-or-later
"""Private SysController routes with real local source histories."""

import asyncio
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn

from python_tests.test_native_git_push import SCHEMA, fixture, git
from python_catalog import WriteOperation, _snapshot
from python_core_sys import RepositoryService, Source, create_app, worker


@unittest.skipUnless(sys.platform.startswith("linux"), "Local SCM tools require Linux")
class RepositoryServiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.work, self.mirror, self.head = fixture(root)
        self.path = root / "sys.sqlite"
        self.registry = root / "projects.json"
        self.bind(self.mirror)
        self.locks = root / "locks"
        self.locks.mkdir(mode=0o700)
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA.replace("repositories(id,", "repositories(id INTEGER PRIMARY KEY,") + """
            ALTER TABLE repositories ADD COLUMN is_default INTEGER;
            ALTER TABLE repositories ADD COLUMN identifier TEXT;
            ALTER TABLE repositories ADD COLUMN created_on TEXT;
            ALTER TABLE changes ADD COLUMN from_path TEXT;
            ALTER TABLE changes ADD COLUMN from_revision TEXT;
            ALTER TABLE projects ADD COLUMN name TEXT;
            ALTER TABLE projects ADD COLUMN identifier TEXT;
            ALTER TABLE projects ADD COLUMN is_public INTEGER DEFAULT 0;
            UPDATE projects SET identifier='sample',name='A & B' WHERE id=5;
            UPDATE projects SET status=5 WHERE id=7;
            INSERT INTO enabled_modules VALUES(7,'repository');
            INSERT INTO settings VALUES('sys_api_enabled','1'),('rest_api_enabled','0');
        """)
        self.key = secrets.token_hex(20)
        with self.db:
            self.db.execute("INSERT INTO settings VALUES('sys_api_key',?)", (self.key,))
        self.headers = {"X-Redmine-Sys-API-Key": self.key}
        self.root = worker.MirrorRoot(self.mirror.parent, worker_uid=os.geteuid() + 1)
        self.app = RepositoryService(self.path, "sys.example", self.root, self.registry, self.locks)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="https://sys.example")
        self.addAsyncCleanup(self.client.aclose)
        self.register = "/sys/projects/5/repository.json"
        self.fields = {"vendor": "Git", "repository": {"url": str(self.mirror)}}
        self.fetch = "/sys/fetch_changesets"

    def bind(self, path):
        self.registry.write_text(json.dumps({"version": 1, "repositories": {"5": str(path)}}))
        self.registry.chmod(0o600)

    def rows(self, sql):
        return self.db.execute(sql).fetchall()

    async def test_system_key_scope_and_projection(self):
        path = "/sys/projects.json"
        for params, status in (({}, 403), ({"key": "wrong"}, 403), ({"key": " "}, 403),
                               ({"key": [self.key, self.key]}, 400), ({"key": self.key, "id": "5"}, 400)):
            response = await self.client.get(path, params=params)
            self.assertEqual(status, response.status_code)
            self.assertNotIn(self.key, response.text)
        for header in ("Authorization", "Cookie", "Origin", "X-Redmine-API-Key"):
            result = await self.client.get(path, headers=self.headers | {header: "other"})
            self.assertEqual(403, result.status_code)
        response = await self.client.get(path, params={"key": self.key})
        self.assertEqual([dict(id=5, identifier="sample", name="A & B", status=1, is_public=False)], response.json())
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertFalse((await self.client.head(path, headers=self.headers)).content)
        self.assertEqual(405, (await self.client.head(self.fetch, headers=self.headers)).status_code)
        self.assertEqual(404, (await self.client.get("/projects.json", headers=self.headers)).status_code)
        self.db.executescript("""
            INSERT INTO repositories(project_id,is_default,url,extra_info)
            VALUES(5,0,'secondary','internal'),(5,1,'https://example:secret@example.test/path','private');
        """)
        listing = await self.client.get(path, headers=self.headers)
        self.assertEqual({"id": 2, "url": None}, listing.json()[0]["repository"])
        for change in ("UPDATE settings SET value='0' WHERE name='sys_api_enabled'",
                       "UPDATE settings SET value='1' WHERE name='sys_api_enabled';"
                       "UPDATE settings SET value='' WHERE name='sys_api_key'",
                       "INSERT INTO settings VALUES('sys_api_key','ambiguous')"):
            self.db.executescript(change)
            self.assertEqual(403, (await self.client.get(path, headers=self.headers)).status_code)

    async def test_registration_and_native_history(self):
        created = await self.client.post(self.register, params={"key": self.key, "vendor": "Git",
                                                               "repository[url]": str(self.mirror)})
        self.assertEqual(201, created.status_code)
        self.assertEqual({"repository-git": {"id": 1, "url": str(self.mirror)}}, created.json())
        listing = await self.client.get("/sys/projects", headers=self.headers)
        self.assertEqual(created.json()["repository-git"], listing.json()[0]["repository"])
        duplicate = await self.client.post(self.register, headers=self.headers, json=self.fields)
        self.assertEqual(409, duplicate.status_code)
        for target in ("unknown", "6", "7"):
            result = await self.client.get(self.fetch, headers=self.headers, params={"id": target})
            self.assertEqual(404, result.status_code)
        result = await self.client.get(self.fetch, headers=self.headers, params={"id": "sample"})
        self.assertEqual(200, result.status_code)
        self.assertEqual([(self.head,)], self.rows("SELECT scmid FROM changesets"))
        self.assertEqual([(1,), (2,)], self.rows("SELECT issue_id FROM changesets_issues ORDER BY issue_id"))
        git("commit", "--allow-empty", "-m", "Next refs #1", cwd=self.work)
        git("push", "origin", "main", cwd=self.work)
        for kwargs in ({"json": {"id": 5}}, {"data": {"id": "sample"}}, {}):
            response = await self.client.post(self.fetch, headers=self.headers, **kwargs)
            self.assertEqual(200, response.status_code)
        self.assertEqual([(2, 1)], self.rows("SELECT * FROM changeset_parents"))
        self.assertEqual([(git("rev-parse", "HEAD", cwd=self.work),)],
                         self.rows("SELECT git_host_checkpoint_sha FROM repositories"))
        self.db.executescript("UPDATE git_host_connections SET repository_id=1;")
        self.assertEqual(409, (await self.client.get(self.fetch, headers=self.headers)).status_code)

    async def test_reject_unapproved_sources_and_mixed_input(self):
        for options, code in (({"json": self.fields | {"key": self.key}}, 400),
                              ({"json": self.fields | {"vendor": "Filesystem"}}, 422),
                              ({"json": self.fields | {"repository": {"url": str(self.work)}}}, 422),
                              ({"json": self.fields | {"repository": {"url": str(self.mirror), "login": "a"}}}, 400),
                              ({"content": b"x" * 8200}, 413), ({"content": b"<data/>"}, 415)):
            response = await self.client.post(self.register, headers=self.headers, **options)
            self.assertEqual(code, response.status_code)
        self.db.executescript("INSERT INTO settings VALUES('enabled_scm','---\n- Subversion\n');")
        result = await self.client.post(self.register, headers=self.headers, json=self.fields)
        self.assertEqual(422, result.status_code)
        self.db.executescript("DELETE FROM settings WHERE name='enabled_scm';")
        self.registry.chmod(0o644)
        self.assertEqual(503, (await self.client.post(self.register, headers=self.headers, json=self.fields)).status_code)
        self.assertFalse(self.rows("SELECT id FROM repositories"))

    async def test_stale_authority_during_import(self):
        self.assertEqual(201, (await self.client.post(self.register, headers=self.headers, json=self.fields)).status_code)
        read = Source.read

        def rotate(source, *args):
            result = read(source, *args)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE settings SET value='0' WHERE name='sys_api_enabled'")
            return result

        with patch.object(Source, "read", rotate):
            self.assertEqual(403, (await self.client.get(self.fetch, headers=self.headers)).status_code)
        self.assertFalse(self.rows("SELECT id FROM changesets"))

    async def test_bound_alias_and_atomic_batch_rollback(self):
        created = await self.client.post(self.register, headers=self.headers, json=self.fields)
        self.assertEqual(201, created.status_code)
        with self.db:
            self.db.execute("INSERT INTO repositories(id,project_id,url) VALUES(10,6,?)", (str(self.mirror),))
        self.assertEqual(409, (await self.client.post(self.fetch, headers=self.headers)).status_code)
        second = self.mirror.parent / "second.git"
        git("clone", "--bare", "--no-local", str(self.mirror), str(second), cwd=self.work)
        self.app.repositories = self.registry.parent / "repositories"
        self.app.repositories.write_text(json.dumps({"version": 1, "repositories": {"2": str(second)}}))
        self.app.repositories.chmod(0o600)
        with self.db:
            self.db.execute("DELETE FROM repositories WHERE id=10")
            self.db.execute("""INSERT INTO repositories(id,project_id,type,url,is_default,identifier)
                VALUES(2,5,'Repository::Git',?,0,'secondary')""", (str(second),))
        self.db.executescript("""CREATE TRIGGER fail_second BEFORE INSERT ON changesets
            WHEN NEW.repository_id=2 BEGIN SELECT RAISE(ABORT, 'stop'); END;""")
        self.assertEqual(503, (await self.client.post(self.fetch, headers=self.headers)).status_code)
        self.assertFalse(self.rows("SELECT id FROM changesets"))
        self.assertFalse(self.rows("SELECT id FROM repositories WHERE git_host_checkpoint_sha IS NOT NULL"))
        self.db.executescript("DROP TRIGGER fail_second;")
        self.assertEqual(200, (await self.client.post(self.fetch, headers=self.headers)).status_code)
        self.assertEqual([(1,), (2,)], self.rows("SELECT repository_id FROM changesets ORDER BY id"))

    async def test_recheck_key_after_registration_probe(self):
        probe = Source.tip

        def disable(source, deadline):
            tip = probe(source, deadline)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE settings SET value='0' WHERE name='sys_api_enabled'")
            return tip

        with patch.object(Source, "tip", disable):
            response = await self.client.post(self.register, headers=self.headers, json=self.fields)
        self.assertEqual(403, response.status_code)
        self.assertFalse(self.rows("SELECT id FROM repositories"))

    async def test_svn_history_and_copies(self):
        svn = self.mirror.parent / "svn"
        subprocess.run(["/usr/bin/svnadmin", "create", svn], timeout=10, capture_output=True, check=True)
        self.bind(svn)
        url = svn.as_uri()
        for args in (("mkdir", url + "/one"), ("copy", url + "/one", url + "/two")):
            subprocess.run(["/usr/bin/svn", *args, "--non-interactive", "-m", "refs #1"], timeout=10,
                           capture_output=True, check=True)
        created = await self.client.post(self.register, headers=self.headers,
                                         data={"vendor": "Subversion", "repository[url]": url})
        self.assertEqual(201, created.status_code)
        self.assertEqual(url, created.json()["repository-subversion"]["url"])
        for _ in range(2):
            self.assertEqual(200, (await self.client.get(self.fetch, headers=self.headers)).status_code)
        self.assertEqual([("1",), ("2",)], self.rows("SELECT revision FROM changesets ORDER BY id"))
        self.assertEqual([("/one", "1")], self.rows("SELECT from_path,from_revision FROM changes WHERE path='/two'"))
        self.assertEqual([(1,), (1,)], self.rows("SELECT issue_id FROM changesets_issues"))

    async def test_factory_with_real_http_listener(self):
        settings = {"REDMINE_PYTHON_SYS_SQLITE_DB": str(self.path), "REDMINE_PYTHON_SYS_HOST": "sys.example",
                    "REDMINE_PYTHON_SYS_PROJECTS": str(self.registry),
                    "REDMINE_PYTHON_SYS_ROOT": str(self.mirror.parent),
                    "REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR": str(self.locks)}
        with patch.dict(os.environ, settings), patch.object(worker, "MirrorRoot", return_value=self.root):
            app = create_app()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error", ws="none"))
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(5):
                    while not server.started and not task.done():
                        await asyncio.sleep(0.01)
                async with httpx.AsyncClient(trust_env=False) as client:
                    url = f"http://127.0.0.1:{listener.getsockname()[1]}/sys/projects.json"
                    response = await client.get(url, headers={"Host": "sys.example"} | self.headers)
                    self.assertEqual(200, response.status_code)
                    self.assertEqual("sample", response.json()[0]["identifier"])
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, 5)

    def test_private_database_and_operation_isolation(self):
        with patch.dict(os.environ, {"REDMINE_PYTHON_CORE_SQLITE_DB": str(self.path)}, clear=True):
            with self.assertRaises(KeyError):
                create_app()
        for scope in ("sys", "push", "application"):
            with self.assertRaises(ValueError), _snapshot(self.path, anonymous=False, record_token_use=False,
                                                         operation=WriteOperation.SYS_APPLY, git_worker=scope):
                self.fail("Commit effects accepted outside the trusted service")
        for operation in (WriteOperation.SYS_REGISTER, WriteOperation.SYS_FETCH, WriteOperation.SYS_APPLY):
            with self.assertRaises(ValueError), _snapshot(self.path, anonymous=False, record_token_use=False, operation=operation):
                self.fail("Service operation accepted by REST")
            with self.assertRaises(sqlite3.DatabaseError), self.app.transaction(self.key, operation) as db:
                db.execute("UPDATE settings SET value='1'")
