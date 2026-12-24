# SPDX-License-Identifier: GPL-2.0-or-later
"""Read signed-push checkpoints through the standalone HTTP application."""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from python_tests import test_python_core as core
from python_tests.test_native_git_push import fixture, git
import python_core_repositories as pages
import python_core_repository_git as reader


class RepositoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.core = core.CoreTest()
        self.core.path = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "test.sqlite3"
        self.core.db = sqlite3.connect(self.core.path, check_same_thread=False)
        self.addCleanup(self.core.db.close)
        self.core.db.executescript(core.SCHEMA)
        self.oauth, self.key = self.core._dashboard_credentials()
        self.db = self.core.db
        root = self.core.path.parent
        self.work, self.mirror, self.first = fixture(root)
        folder = self.work / "src"
        folder.mkdir()
        self.name = "src/日本語 #1 & a.txt"
        (self.work / self.name).write_text("<script>alert(1)</script>\n")
        (folder / "*").write_text("literal\\value\r+continued\n")
        (folder / "binary").write_bytes(b"abc\0def")
        (folder / "link").symlink_to("/outside")
        (self.work / "original").write_text("two\n")
        git("add", ".", cwd=self.work)
        git("commit", "-m", "Second", cwd=self.work)
        git("push", "origin", "main", cwd=self.work)
        self.head = git("rev-parse", "HEAD", cwd=self.work)
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :browse_repository\n' WHERE id=9;
            ALTER TABLE repositories ADD COLUMN is_default INTEGER DEFAULT 1;
            ALTER TABLE repositories ADD COLUMN git_host_reference_only INTEGER DEFAULT 1;
            ALTER TABLE repositories ADD COLUMN git_host_checkpoint_ref TEXT DEFAULT 'refs/heads/main';
            ALTER TABLE repositories ADD COLUMN git_host_checkpoint_sha TEXT;
            ALTER TABLE repositories ADD COLUMN url TEXT;
            DELETE FROM changesets;
        """)
        with self.db:
            self.db.execute("UPDATE repositories SET url=?,git_host_checkpoint_sha=?", (str(self.mirror), self.head))
            for sha, text in ((self.first, "Initial"), (self.head, "Second <unsafe>\n\nLonger description")):
                self.insert(sha, text)
        self.registry = root / "registry"
        self.registry.write_text(json.dumps({"version": 1, "repositories": {"1": str(self.mirror)}}))
        self.registry.chmod(0o600)
        # Simulate only the distinct worker UID on a single-user test checkout.
        mirror_root = reader.worker.MirrorRoot(self.mirror.parent, worker_uid=os.geteuid() + 1)
        self.enterContext(patch.object(reader.worker, "MirrorRoot", return_value=mirror_root))
        self.client = await self.enterAsyncContext(self.core._account_client(
            overview_mode="oauth+api-key", repository_mode="oauth+api-key", registry=self.registry,
            mirror_root=self.mirror.parent))
        self.base = "/projects/cookbook/repository"

    def insert(self, sha, message):
        self.db.execute("""INSERT INTO changesets(repository_id,revision,scmid,comments,committed_on)
            VALUES(1,?,?,?,'2026-01-01')""", (sha, sha, message))

    async def get(self, path="", *, headers=None, expected=200):
        response = await self.client.get(self.base + path, headers=self.key if headers is None else headers)
        self.assertEqual(expected, response.status_code, path)
        self.assertNotIn(str(self.mirror).encode(), response.content)
        return response

    async def test_navigation_tree_and_download(self):
        overview = await self.client.get("/projects/cookbook", headers=self.key)
        self.assertIn(f'href="{self.base}"', overview.text)
        root = await self.get()
        self.assertIn(f"/revisions/{self.head}/browse/src", root.text)
        folder = await self.get("/main/show/src")
        self.assertIn(quote(self.name), folder.text)
        path = f"/1/revisions/{self.head}/entry/{quote(self.name)}"
        entry = await self.get(path)
        self.assertIn("&lt;script&gt;", entry.text)
        self.assertNotIn("<script>", entry.text)
        self.assertIn("private, no-store", entry.headers["cache-control"])
        raw = await self.get(path.replace("/entry/", "/raw/"))
        self.assertEqual((self.work / self.name).read_bytes(), raw.content)
        self.assertTrue(raw.headers["content-disposition"].startswith("attachment;"))
        self.assertEqual("nosniff", raw.headers["x-content-type-options"])
        self.assertEqual(b"/outside", (await self.get("/1/raw/src/link")).content)
        self.assertEqual(b"abc\0def", (await self.get("/1/raw/src/binary")).content)
        self.assertIn("Preview unavailable", (await self.get("/1/entry/src/binary")).text)
        head = await self.client.head(self.base + path, headers=self.key)
        self.assertEqual((200, b"", str(len(entry.content))), (head.status_code, head.content, head.headers["content-length"]))

    async def test_history_detail_and_diff(self):
        log = await self.get("/main/revisions")
        self.assertLess(log.text.index("Second &lt;unsafe&gt;"), log.text.index("Initial"))
        self.assertNotIn("Longer description", log.text)
        self.assertIn("Longer description", (await self.get("/1/revisions/" + self.head)).text)
        self.assertNotIn("Initial", (await self.get("/1/changes/src")).text)
        diff = await self.get("/1/diff/original")
        self.assertIn("-one", diff.text)
        self.assertIn("+two", diff.text)
        self.assertNotIn("script", diff.text)
        self.assertIn("+one", (await self.get(f"/1/revisions/{self.first}/diff")).text)
        self.assertEqual(b"one\n", (await self.get("/main/raw/original?rev=" + self.first)).content)
        with patch.object(reader, "PAGE", 1):
            self.assertIn("Older", (await self.get("/1/revisions")).text)
            second = await self.get("/1/revisions?page=2")
            self.assertIn("Newer", second.text)
            self.assertIn("Initial", second.text)
            with patch.object(pages, "LAST_PAGE", 1):
                self.assertNotIn("Older", (await self.get("/1/revisions")).text)

    async def test_literal_paths_patch_lines_and_limits(self):
        self.assertEqual(b"literal\\value\r+continued\n", (await self.get("/1/raw/src/%2A")).content)
        diff = await self.get("/1/diff/src/%2A")
        self.assertIn("literal\\value\r+continued", diff.text)
        self.assertNotIn("binary", diff.text)
        with patch.object(reader, "MAX_BLOB", 2):
            self.assertFalse((await self.get("/1/raw/original", expected=503)).content)

    async def test_role_and_registry_rebinding(self):
        self.db.executescript("UPDATE roles SET permissions='---\n- :view_changesets\n' WHERE id=9;")
        await self.get("/1/raw/original", expected=403)
        await self.get("/1/revisions")
        self.registry.write_text(json.dumps({"version": 1, "repositories": {"1": str(self.work)}}))
        await self.get("/1/revisions", expected=404)

    async def test_separate_module_grants(self):
        await self.get(headers=self.oauth, expected=403)
        self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project view_changesets';")
        self.assertIn("Initial", (await self.get(headers=self.oauth)).text)
        for path in ("browse", "entry/original", "diff", "raw/original", "changes/original"):
            await self.get("/1/" + path, headers=self.oauth, expected=403)
        self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project browse_repository';")
        self.assertNotIn("Revisions", (await self.get(headers=self.oauth)).text)
        await self.get("/1/revisions", headers=self.oauth, expected=403)
        await self.get("/1/revisions/" + self.head, headers=self.oauth, expected=403)
        self.db.executescript("DELETE FROM enabled_modules WHERE name='repository';")
        await self.get(expected=404)
        self.assertNotIn(">Repository</a>", (await self.client.get("/projects/cookbook", headers=self.key)).text)

    async def test_routes_and_identity(self):
        async with self.core._account_client() as disabled:
            self.assertEqual(404, (await disabled.get(self.base)).status_code)
        await self.get(headers={}, expected=401)
        self.assertEqual(405, (await self.client.post(self.base, headers=self.key)).status_code)
        for path in ("/2", "/1/raw/src", "/1/raw/missing", "/1/browse/original", "/1/raw/src%2Fbinary",
                     "/1/entry/%2E%2E/file", "/1/raw/src%5Clink"):
            await self.get(path, expected=404)
        for query in ("rev=HEAD", "rev=--all", "page=0", "rev=abc&rev=abc", "path=.."):
            await self.get("/1/revisions?" + query, expected=400)
        self.db.executescript("UPDATE repositories SET project_id=2;")
        await self.get("/1", expected=404)

    async def test_reject_unimported_and_unreachable_commits(self):
        git("commit", "--allow-empty", "-m", "Future", cwd=self.work)
        git("push", "origin", "main", cwd=self.work)
        future = git("rev-parse", "HEAD", cwd=self.work)
        await self.get("/1/revisions/" + future, expected=404)
        with self.db:
            self.insert(future, "Future")
        await self.get("/1/revisions/" + future, expected=404)
        self.assertNotIn("Future", (await self.get("/1/revisions")).text)
        self.registry.chmod(0o644)
        await self.get(expected=503)

    async def test_recheck_after_git_read(self):
        original = reader.Git.blob

        def changed(git_reader, path):
            data = original(git_reader, path)
            with self.core.db:
                self.core.db.execute("UPDATE projects SET status=9 WHERE id=1")
            return data

        with patch.object(reader.Git, "blob", changed):
            response = await self.get("/1/raw/original", expected=403)
            self.assertFalse(response.content)
