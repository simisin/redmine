# SPDX-License-Identifier: GPL-2.0-or-later
"""Read signed-push checkpoints through the standalone HTTP application."""

import asyncio
import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from python_tests import test_python_core as core
from python_tests.test_native_git_push import DELIVERY_SCHEMA, fixture, git, native_worker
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
            ALTER TABLE changesets ADD COLUMN committer TEXT DEFAULT 'Fixture <private@example.invalid>';
            ALTER TABLE changesets ADD COLUMN commit_date TEXT DEFAULT '2026-01-01';
            CREATE TABLE changes(changeset_id INTEGER,action TEXT,path TEXT);
            CREATE TABLE changeset_parents(changeset_id INTEGER,parent_id INTEGER);
            DELETE FROM changesets;
        """)
        with self.db:
            self.db.execute("UPDATE repositories SET url=?,git_host_checkpoint_sha=?", (str(self.mirror), self.head))
            for sha, text in ((self.first, "Initial"), (self.head, "Second <unsafe>\n\nLonger description")):
                self.insert(sha, text)
            self.change = self.db.execute("SELECT id FROM changesets WHERE scmid=?", (self.head,)).fetchone()[0]
            self.db.execute("INSERT INTO changeset_parents SELECT ?,id FROM changesets WHERE scmid=?",
                            (self.change, self.first))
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
        self.detail = f"{self.base}/1/revisions/{self.head}"
        self.endpoint = self.detail + "/issues"

    async def enable_links(self, mode="oauth+api-key"):
        self.db.executescript("UPDATE roles SET permissions=permissions || '- :manage_related_issues\n' WHERE id=9;")
        self.client = await self.enterAsyncContext(self.core._account_client(
            issue_mode="oauth+api-key", overview_mode="oauth+api-key", repository_mode="oauth+api-key",
            repository_write_mode=mode, registry=self.registry, mirror_root=self.mirror.parent))

    def linked(self):
        return list(self.db.execute("SELECT changeset_id,issue_id FROM changesets_issues ORDER BY 1,2"))

    def insert(self, sha, message):
        self.db.execute("""INSERT INTO changesets(repository_id,revision,scmid,comments,committed_on)
            VALUES(1,?,?,?,'2026-01-01')""", (sha, sha, message))

    async def get(self, path="", *, headers=None, expected=200):
        response = await self.client.get(self.base + path, headers=self.key if headers is None else headers)
        self.assertEqual(expected, response.status_code, path)
        self.assertNotIn(str(self.mirror).encode(), response.content)
        return response

    def browser_password(self):
        self.db.executescript("""
            ALTER TABLE users ADD COLUMN hashed_password TEXT;
            ALTER TABLE users ADD COLUMN salt TEXT;
            ALTER TABLE users ADD COLUMN mail_notification TEXT DEFAULT 'only_assigned';
            UPDATE roles SET permissions=permissions || '- :manage_related_issues\n' WHERE id=9;
            UPDATE settings SET value='0' WHERE name='rest_api_enabled';
        """)
        return self.core._local_password()

    def browser(self, mode="read", *, issues="read", **options):
        return self.core._browser(browser_project_mode="read", browser_issue_mode=issues,
                                  browser_repository_mode=mode, registry=self.registry,
                                  mirror_root=self.mirror.parent, **options)

    async def test_browser_modes_login_and_api_separation(self):
        password = self.browser_password()
        with self.assertRaises(ValueError):
            self.browser("write")
        with self.assertRaises(ValueError):
            self.browser("read+links", issues="off")
        for settings in ({"registry": self.registry, "mirror_root": self.mirror.parent},
                         {"browser_project_mode": "read", "registry": self.registry}):
            with self.assertRaises(ValueError):
                self.core._browser(browser_repository_mode="read", **settings)
        async with self.browser("off") as client:
            self.assertEqual(404, (await client.get(self.base)).status_code)
        async with self.browser(scheme="http") as client:
            self.assertEqual(403, (await client.get(self.base)).status_code)
        async with self.browser(repository_mode="oauth+api-key") as client:
            self.assertEqual("/login", (await client.get(self.base)).headers["location"])
            await self.core._sign_in(client, password)
            for headers in (self.oauth, self.key, {"Sec-Fetch-Site": "cross-site"}):
                self.assertEqual(403, (await client.get(self.base, headers=headers)).status_code)
            overview = await client.get("/projects/cookbook")
            self.assertIn(f'href="{self.base}"', overview.text)
            self.assertNotIn("Link issue", (await client.get(self.detail)).text)
            self.assertEqual(404, (await client.post(self.endpoint, data={"issue_id": "1"})).status_code)
            self.db.executescript("UPDATE settings SET value='1' WHERE name='rest_api_enabled'")
            client.cookies.clear()
            api = await client.get(self.base, headers=self.key)
            self.assertEqual(200, api.status_code)
            self.assertNotIn('aria-label="Workspace"', api.text)
            self.assertEqual("/login", (await client.get(self.base)).headers["location"])

    async def test_browser_search_revision_link_requires_synchronized_git(self):
        password = self.browser_password()
        async with self.browser(browser_search_mode="read") as client:
            await self.core._sign_in(client, password)
            path = "/search?q=Second&changesets=1"
            result = await client.get(path)
            self.assertIn(f'href="{self.detail}"', result.text)
            self.assertIn("&lt;unsafe&gt;", result.text)
            self.assertEqual(200, (await client.get(self.detail)).status_code)
            self.db.executescript("UPDATE projects SET identifier='old.name' WHERE id=1;")
            legacy = await client.get(path)
            self.assertIn("Results (1)", legacy.text)
            self.assertNotIn("/repository/", legacy.text)
            self.db.executescript("""
                UPDATE projects SET identifier='cookbook' WHERE id=1;
                UPDATE repositories SET url='unregistered';
            """)
            response = await client.get(path)
            self.assertIn("Results (1)", response.text)
            self.assertNotIn(self.detail, response.text)
            with self.db:
                self.db.execute("UPDATE repositories SET url=?,git_host_checkpoint_sha=NULL", (str(self.mirror),))
            text = (await client.get(path)).text
            self.assertIn("Results (1)", text)
            self.assertNotIn(self.detail, text)

    async def test_browser_files_history_comparison_and_statistics(self):
        password = self.browser_password()
        async with self.browser() as client:
            await self.core._sign_in(client, password)
            name = quote(self.name)
            for path, expected in (("", "original"), ("/1/browse/src", name), ("/1/entry/" + name, "&lt;script&gt;"),
                                   ("/1/annotate/original", 'id="L1"'), ("/main/revisions", "Compare"),
                                   ("/1/changes/original", "Initial"), ("/1/statistics", "Commits per month"),
                                   (f"/1/diff?rev={self.head}&rev_to={self.first}&type=sbs", 'class="split"')):
                page = await client.get(self.base + path)
                self.assertEqual(200, page.status_code, path)
                self.assertIn('aria-label="Workspace"', page.text)
                self.assertIn('href="/projects/cookbook"', page.text)
                self.assertIn(expected, page.text)
                self.assertNotIn(str(self.mirror), page.text)
                self.assertEqual("same-origin", page.headers["referrer-policy"])
                self.assertFalse((await client.head(self.base + path)).content)
            graph = await client.get(self.base + "/1/graph.json?graph=commits_per_author")
            self.assertEqual(2, sum(graph.json()["commits"]))
            raw = await client.get(self.detail + "/raw/" + name)
            self.assertEqual((self.work / self.name).read_bytes(), raw.content)
            patch_file = await client.get(self.detail + "/diff.diff/original")
            self.assertIn(b"-one\n+two", patch_file.content)
            for download in (raw, patch_file):
                self.assertTrue(download.headers["content-disposition"].startswith("attachment;"))
                self.assertNotIn(b"Workspace", download.content)
            self.db.executescript("UPDATE roles SET permissions='---\n- :view_changesets\n' WHERE id=9")
            self.assertIn("Initial", (await client.get(self.base)).text)
            self.assertEqual(403, (await client.get(self.detail + "/raw/original")).status_code)

    def svn_fixture(self):
        import time
        from python_core_sys_sources import Source, save

        repo = self.mirror.parent / "svn project"
        subprocess.run(["/usr/bin/svnadmin", "create", repo], check=True, timeout=10, capture_output=True)
        wc = self.work / "checkout"

        def svn(*args):
            subprocess.run(["/usr/bin/svn", *args, "--non-interactive", "--no-auth-cache",
                            "--config-dir", "/nonexistent"], cwd=self.work, check=True, timeout=10, capture_output=True)

        svn("checkout", repo.as_uri(), wc)
        folder = wc / "src"
        folder.mkdir()
        file = folder / "名前 @ #1.txt"
        self.svn_path = quote("src/" + file.name)
        file.write_text("first\n")
        (folder / "gone").write_text("removed\n")
        svn("add", folder)
        svn("commit", wc, "-m", "Initial import")
        file.write_text("first\n<second>\n")
        svn("delete", folder / "gone")
        svn("commit", wc, "-m", "Revised <unsafe>")
        self.db.executescript(DELIVERY_SCHEMA + """
            ALTER TABLE repositories ADD COLUMN root_url TEXT;
            ALTER TABLE changes ADD COLUMN from_path TEXT;
            ALTER TABLE changes ADD COLUMN from_revision TEXT;
            DELETE FROM changeset_parents;
            DELETE FROM changesets;
        """)
        source = Source(repo, "Subversion")
        with self.db:
            self.db.execute("""UPDATE repositories SET type='Repository::Subversion',url=?,root_url=?,
                git_host_checkpoint_ref=NULL,git_host_checkpoint_sha=NULL,git_host_reference_only=0""",
                (source.url, source.url))
            revisions = source.read({"last": 0}, 2, time.monotonic() + 10)
            save(self.db, {"id": 1, "type": "Repository::Subversion"}, 2, revisions)
        file.write_text("not yet imported\n")
        (folder / "newfile").write_text("private\n")
        svn("add", folder / "newfile")
        svn("commit", wc, "-m", "Ahead")
        self.registry.write_text(json.dumps({"version": 1, "repositories": {"1": str(repo)}}))
        return repo

    async def test_subversion_imported_tree_revisions_annotation_and_diffs(self):
        repo = self.svn_fixture()
        path = self.svn_path
        self.assertIn("Subversion · 2", (await self.get()).text)
        tree = await self.get("/main/browse/src")
        self.assertIn(path, tree.text)
        self.assertNotIn("newfile", tree.text)
        self.assertNotIn("gone", tree.text)
        self.assertIn("&lt;second&gt;", (await self.get("/1/entry/" + path)).text)
        self.assertEqual(b"first\n", (await self.get("/main/revisions/1/raw/" + path)).content)
        self.assertEqual(b"first\n<second>\n", (await self.get("/1/raw/" + path)).content)
        blame = await self.get("/1/annotate/" + path)
        self.assertIn("&lt;second&gt;", blame.text)
        for revision in ("1", "2"):
            self.assertIn(f'/revisions/{revision}"', blame.text)
        for page in ("revisions", "changes/" + path):
            listing = await self.get("/1/" + page)
            self.assertIn("Initial import", listing.text)
            self.assertIn("Revised &lt;unsafe&gt;", listing.text)
            self.assertNotIn("Ahead", listing.text)
        detail = await self.get("/main/revisions/2")
        self.assertIn("Previous", detail.text)
        self.assertNotIn(">Next<", detail.text)
        self.assertIn("Next", (await self.get("/1/revisions/1")).text)
        self.assertIn("commits_per_author", (await self.get("/1/statistics")).text)
        graph = (await self.get("/1/graph.json?graph=commits_per_author")).json()
        self.assertEqual(2, sum(graph["commits"]))
        for diff, expected in (("/1/diff.diff", "+<second>"), ("/1/diff.diff/" + path + "?rev_to=1", "+<second>"),
                               ("/1/diff.diff/src/gone", "-removed"), ("/1/revisions/1/diff.diff/" + path, "+first")):
            patch_data = (await self.get(diff)).text
            self.assertIn(expected, patch_data)
            self.assertNotIn(str(repo), patch_data)
            self.assertNotIn(repo.as_uri(), patch_data)
            self.assertNotIn("not yet imported", patch_data)
        for target in ("/1/revisions/3", "/1/raw/src/newfile", "/1/revisions/" + self.head, "/1/diff?rev_to=3"):
            await self.get(target, expected=404)
        for target in (f"/1/revisions/{self.head}/diff", f"/1/diff?rev={self.head}", f"/1/diff?rev_to={self.head}"):
            await self.get(target, expected=404)
        await self.get("/1/browse?rev=02", expected=400)
        await self.get("/1/browse/" + path, expected=404)
        reverse = await self.get("/1/revisions/1/diff.diff/" + path + "?rev_to=2")
        self.assertIn("-<second>", reverse.text)
        self.db.executescript("DELETE FROM changesets WHERE revision='1'")
        await self.get("/1/diff.diff", expected=404)
        await self.get("/1/diff.diff?rev_to=1", expected=404)
        self.assertIn("Subversion · 2", (await self.get()).text)

    async def test_subversion_browser_switches_to_and_from_git(self):
        repo = self.svn_fixture()
        with self.db:
            self.db.execute("""INSERT INTO repositories
                (id,project_id,type,identifier,url,is_default,git_host_checkpoint_sha)
                VALUES(2,1,'Repository::Git','git',?,0,?)""", (str(self.mirror), self.head))
            self.db.execute("INSERT INTO changesets(repository_id,scmid) VALUES(2,?)", (self.head,))
        self.registry.write_text(json.dumps({"version": 1, "repositories": {"1": str(repo), "2": str(self.mirror)}}))
        async with self.browser() as client:
            await self.core._sign_in(client, self.browser_password())
            self.assertIn(f'href="{self.base}/2">git</a>', (await client.get(self.base)).text)
            self.assertIn(f'href="{self.base}/1">main</a>', (await client.get(self.base + "/2")).text)
            self.assertEqual(404, (await client.get(self.base + "/2/revisions/1")).status_code)
            self.assertEqual(404, (await client.get(self.base + "/1/revisions/" + self.head)).status_code)

    async def test_subversion_browser_search_related_issues_and_grants(self):
        self.svn_fixture()
        password = self.browser_password()
        detail = self.base + "/1/revisions/2"
        async with self.browser("read+links", browser_search_mode="read") as client:
            await self.core._sign_in(client, password)
            self.assertIn(f'href="{detail}"', (await client.get("/search?q=Revised&changesets=1")).text)
            form = self.core._project_form_fields(await client.get(detail)) | {"issue_id": "#1"}
            result = await client.post(detail + "/issues", data=form, headers={"Origin": "https://redmine.example"})
            self.assertEqual(302, result.status_code)
            self.assertEqual([(2, 1)], self.linked())
            self.assertIn('href="/projects/1/repository/1/revisions/2"', (await client.get("/issues/1")).text)
            self.db.executescript("UPDATE roles SET permissions=replace(permissions,':browse_repository',':other')")
            self.assertEqual(403, (await client.get(detail + "/raw/" + self.svn_path)).status_code)
            self.assertEqual(200, (await client.get(detail)).status_code)
            self.db.executescript("UPDATE roles SET permissions=replace(permissions,':view_changesets',':other')")
            self.assertEqual(403, (await client.get(detail)).status_code)

    async def test_subversion_rechecks_binding_and_imported_revision(self):
        from python_core_repository_svn import Subversion

        self.svn_fixture()
        self.db.executescript("INSERT INTO git_host_connections(id,repository_id) VALUES(99,1)")
        await self.get(expected=404)
        self.db.executescript("DELETE FROM git_host_connections")
        with patch.object(Subversion, "tree", side_effect=lambda _: self.db.executescript(
                "DELETE FROM changesets WHERE revision='2'")):
            await self.get(expected=403)
        with patch.object(Subversion, "tree", side_effect=lambda _: self.registry.write_text(
                json.dumps({"version": 1, "repositories": {}}))):
            await self.get(expected=404)

    def add_repository(self):
        other = self.mirror.parent / "other.git"
        git("clone", "--bare", str(self.mirror), str(other), cwd=self.work)
        with self.db:
            for rid, pid, label in ((2, 1, "Next & <test>"), (3, 1, "Unregistered"), (4, 2, "Elsewhere")):
                self.db.execute("""INSERT INTO repositories
                    (id,project_id,type,identifier,url,is_default,git_host_checkpoint_sha)
                    VALUES(?,?,'Repository::Git',?,?,0,?)""", (rid, pid, label, str(other), self.head))
                self.db.execute("INSERT INTO changesets(repository_id,scmid) VALUES(?,?)", (rid, self.head))
        self.registry.write_text(json.dumps({"version": 1, "repositories": {
            "1": str(self.mirror), "2": str(other), "4": str(other),
        }}))

    async def test_browser_switches_only_between_registered_project_repositories(self):
        self.add_repository()
        async with self.browser() as client:
            await self.core._sign_in(client, self.browser_password())
            initial = await client.get(self.base)
            self.assertIn(f'href="{self.base}/2">Next &amp; &lt;test&gt;</a>', initial.text)
            self.assertNotIn("Elsewhere", initial.text)
            self.assertNotIn("Unregistered", initial.text)
            self.assertIn(f'href="{self.base}/1">main</a>', (await client.get(self.base + "/2")).text)
            for rid in ("3", "4"):
                self.assertEqual(404, (await client.get(self.base + "/" + rid)).status_code)
            self.db.executescript("UPDATE repositories SET git_host_reference_only=0 WHERE id=2")
            self.assertNotIn("Switch repository", (await client.get(self.base)).text)

    async def test_browser_without_default_uses_first_repository_before_eligibility(self):
        self.add_repository()
        self.db.executescript("UPDATE repositories SET is_default=0")
        await self.get(expected=404)
        async with self.browser() as client:
            await self.core._sign_in(client, self.browser_password())
            overview = await client.get("/projects/cookbook")
            self.assertIn(f'href="{self.base}"', overview.text)
            page = await client.get(self.base)
            self.assertEqual(200, page.status_code)
            self.assertIn(f'href="{self.detail}/browse"', page.text)
            self.db.executescript("UPDATE repositories SET is_default=1 WHERE id=2")
            self.assertIn(f'href="{self.base}/2/revisions/{self.head}/browse"', (await client.get(self.base)).text)
            self.db.executescript("UPDATE repositories SET is_default=1 WHERE id=1")
            self.assertEqual(404, (await client.get(self.base)).status_code)
            self.db.executescript("""
                UPDATE repositories SET is_default=0 WHERE id=1;
                UPDATE repositories SET git_host_reference_only=0 WHERE id=2;
            """)
            self.assertEqual(404, (await client.get(self.base)).status_code)
            self.assertEqual(200, (await client.get(self.base + "/1")).status_code)
            self.assertNotIn(f'href="{self.base}"', (await client.get("/projects/cookbook")).text)

    async def test_browser_link_unlink_stale_forms_and_visibility(self):
        password = self.browser_password()
        origin = {"Origin": "https://redmine.example"}
        async with self.browser("read+links") as client:
            await self.core._sign_in(client, password)
            form = self.core._project_form_fields(await client.get(self.detail)) | {"issue_id": "#1"}
            self.assertEqual(403, (await client.post(self.endpoint, data=form)).status_code)
            missing = {"revision": form["revision"], "issue_id": "1"}
            self.assertEqual(403, (await client.post(self.endpoint, headers=origin, data=missing)).status_code)
            for suffix in (".json", ".xml"):
                self.assertEqual(404, (await client.post(self.endpoint + suffix, headers=origin, data=form)).status_code)
            invalid = await client.post(self.endpoint, headers=origin, data=form | {"issue_id": "999"})
            self.assertEqual(422, invalid.status_code)
            self.assertIn("Return to revision", invalid.text)
            result = await client.post(self.endpoint, headers=origin, data=form)
            self.assertEqual(self.detail, result.headers["location"])
            self.assertEqual([(self.change, 1)], self.linked())
            self.assertEqual(409, (await client.post(self.endpoint, headers=origin, data=form)).status_code)
            issue = await client.get("/issues/1")
            self.assertIn(f'href="/projects/1/repository/1/revisions/{self.head}"', issue.text)
            page = await client.get(self.detail)
            self.assertIn('href="/issues/1"', page.text)
            target = self.endpoint + "/1"
            self.assertEqual(405, (await client.delete(target, headers=origin)).status_code)
            wrong = self.core._project_form_fields(page, 1) | {"_method": "delete"}
            self.assertEqual(403, (await client.post(target, headers=origin, data=wrong)).status_code)
            valid = self.core._project_form_fields(page) | {"_method": "delete"}
            self.assertEqual(302, (await client.post(target, headers=origin, data=valid)).status_code)
            self.assertFalse(self.linked())
            self.db.executescript("UPDATE roles SET issues_visibility='default'")
            private = await client.post(self.endpoint, headers=origin, data=form | {"issue_id": "2"})
            self.assertEqual(422, private.status_code)
            self.assertNotIn("Sensitive issue", private.text)
        async with self.browser(issues="off") as client:
            with self.db:
                self.db.execute("INSERT INTO changesets_issues VALUES (?,1)", (self.change,))
            await self.core._sign_in(client, password)
            self.assertNotIn("Related issues", (await client.get(self.detail)).text)

    async def test_browser_rechecks_session_after_git_and_grants_before_link(self):
        password = self.browser_password()
        original = reader.Git.run

        def expire(instance, *args, **kwargs):
            data = original(instance, *args, **kwargs)
            self.db.executescript("DELETE FROM tokens WHERE action='session'")
            return data

        def revoke(instance, *args, **kwargs):
            data = original(instance, *args, **kwargs)
            self.db.executescript("UPDATE roles SET permissions='---\n- :view_changesets\n' WHERE id=9")
            return data

        async with self.browser("read+links") as client:
            await self.core._sign_in(client, password)
            with patch.object(reader.Git, "run", expire):
                result = await client.get(self.detail + "/raw/original")
                self.assertEqual("/login", result.headers["location"])
                self.assertFalse(result.content)
            await self.core._sign_in(client, password)
            data = self.core._project_form_fields(await client.get(self.detail)) | {"issue_id": "1"}
            with patch.object(reader.Git, "run", revoke):
                result = await client.post(self.endpoint, headers={"Origin": "https://redmine.example"}, data=data)
                self.assertEqual(403, result.status_code)
            self.assertFalse(self.linked())

    def admin_client(self, mode="edit"):
        return self.core._browser(browser_project_mode="read", browser_repository_admin_mode=mode,
                                  browser_membership_mode="edit", browser_project_settings_mode="edit")

    def allow_repository_admin(self):
        self.db.executescript("UPDATE roles SET permissions=permissions || '- :manage_repository\n' WHERE id=9")

    async def test_repository_admin_settings_modes_and_authority(self):
        password = self.browser_password()
        tab = "/projects/cookbook/settings/repositories"
        path = "/repositories/1/committers"
        with self.assertRaises(ValueError):
            self.core._browser(browser_repository_admin_mode="edit")
        async with self.admin_client("off") as client:
            await self.core._sign_in(client, password)
            self.assertEqual(404, (await client.get(tab)).status_code)
        async with self.admin_client("read") as client:
            self.assertEqual("/login", (await client.get(tab)).headers["location"])
            await self.core._sign_in(client, password)
            self.assertEqual(403, (await client.get(tab)).status_code)
            self.assertEqual(403, (await client.get(path)).status_code)
            self.allow_repository_admin()
            self.assertIn(f'href="{tab}"', (await client.get("/projects/cookbook")).text)
            for url in (tab, "/projects/1/settings?tab=repositories"):
                result = await client.get(url)
                self.assertEqual(200, result.status_code)
                self.assertIn(f'href="{path}"', result.text)
                self.assertNotIn(str(self.mirror), result.text)
                self.assertNotIn("/edit", result.text)
            self.assertEqual(200, (await client.head(path)).status_code)
            self.assertNotIn("<form", (await client.get(path)).text)
            self.assertEqual(405, (await client.post(path, data={"action": "save"})).status_code)
            self.assertEqual(404, (await client.get("/repositories/1/edit")).status_code)
            self.assertEqual(404, (await client.get(path, headers=self.key)).status_code)
            self.db.executescript("DELETE FROM enabled_modules WHERE name='repository'")
            self.assertEqual(403, (await client.get(path)).status_code)

    async def test_repository_admin_default_and_frozen_identifier(self):
        password = self.browser_password()
        self.allow_repository_admin()
        self.add_repository()
        self.db.executescript("UPDATE repositories SET identifier='' WHERE id=2")
        path = "/repositories/2"
        origin = {"Origin": "https://redmine.example"}
        async with self.admin_client() as client:
            await self.core._sign_in(client, password)
            fields = self.core._project_form_fields(await client.get(path + "/edit"))
            fields.update({"_method": "put", "repository[is_default]": "1"})
            for value in ("main", "entry", "123", "a.b", "a" * 256):
                data = fields | {"repository[identifier]": value}
                self.assertEqual(422, (await client.post(path, data=data, headers=origin)).status_code)
            longest = "a" * 255
            data = fields | {"repository[identifier]": longest}
            forged = data | {"repository[url]": "/unapproved"}
            self.assertEqual(400, (await client.post(path, data=forged, headers=origin)).status_code)
            self.assertEqual(403, (await client.post(path, data=data)).status_code)
            result = await client.post(path, data=data, headers=origin)
            self.assertEqual("/projects/cookbook/settings/repositories", result.headers["location"])
            self.assertEqual([(2, longest)], self.db.execute(
                "SELECT id,identifier FROM repositories WHERE is_default=1 AND project_id=1").fetchall())
            self.assertEqual(409, (await client.post(path, data=data, headers=origin)).status_code)
            data.update(self.core._project_form_fields(await client.get(path + "/edit")))
            data["repository[identifier]"] = "renamed"
            self.assertEqual(400, (await client.post(path, data=data, headers=origin)).status_code)
            self.assertEqual(longest, self.db.execute("SELECT identifier FROM repositories WHERE id=2").fetchone()[0])
        async with self.browser() as client:
            await self.core._sign_in(client, password)
            self.assertEqual(200, (await client.get(f"{self.base}/{longest}")).status_code)
            self.assertEqual(404, (await client.get(f"{self.base}/{longest}a")).status_code)

    async def test_repository_admin_committer_scope_mixed_and_stale(self):
        password = self.browser_password()
        self.allow_repository_admin()
        self.add_repository()
        self.db.executescript("""UPDATE changesets SET committer='A <script>';
            UPDATE changesets SET user_id=23 WHERE id=(SELECT MIN(id) FROM changesets);""")
        path = "/repositories/1/committers"
        origin = {"Origin": "https://redmine.example"}
        async with self.admin_client() as client:
            await self.core._sign_in(client, password)
            result = await client.get(path)
            self.assertIn("Mixed assignments", result.text)
            self.assertIn("(#21)", result.text)
            self.assertIn("A &lt;script&gt;", result.text)
            self.assertNotIn('value="23"', result.text)
            fields = self.core._project_form_fields(result)
            field = re.search(r'name="(committers\[\d+\])"', result.text)[1]
            for value in ("23", "22", "999"):
                response = await client.post(path, data=fields | {field: value}, headers=origin)
                self.assertEqual(403, response.status_code)
            self.assertEqual(302, (await client.post(path, data=fields | {field: "keep"}, headers=origin)).status_code)
            self.assertEqual(1, self.db.execute("SELECT COUNT(*) FROM changesets WHERE user_id=23").fetchone()[0])
            data = fields | {field: "21"}
            self.assertEqual(403, (await client.post(path, data={field: "21", "revision": fields["revision"]},
                                                     headers=origin)).status_code)
            self.assertEqual(302, (await client.post(path, data=data, headers=origin)).status_code)
            self.assertEqual([(1, 2)], self.db.execute(
                "SELECT repository_id,COUNT(*) FROM changesets WHERE user_id=21 GROUP BY repository_id").fetchall())
            self.assertEqual(409, (await client.post(path, data=data, headers=origin)).status_code)
            blank = self.core._project_form_fields(await client.get(path)) | {field: ""}
            self.assertEqual(302, (await client.post(path, data=blank, headers=origin)).status_code)
            self.assertFalse(self.db.execute("SELECT 1 FROM changesets WHERE user_id IS NOT NULL").fetchone())
            updated = self.core._project_form_fields(await client.get(path)) | {field: "21"}
            self.db.executescript("INSERT INTO changesets(repository_id,committer) VALUES(1,'A <script>')")
            self.assertEqual(409, (await client.post(path, data=updated, headers=origin)).status_code)
            updated = self.core._project_form_fields(await client.get(path)) | {field: "21"}
            self.db.executescript("INSERT INTO members(id,user_id,project_id) VALUES(99,23,1)")
            self.assertEqual(409, (await client.post(path, data=updated, headers=origin)).status_code)
            self.db.executescript("UPDATE roles SET permissions='---\n- :view_changesets\n' WHERE id=9")
            self.assertEqual(403, (await client.post(path, data=updated, headers=origin)).status_code)

    async def test_repository_admin_committer_pagination_and_future_git_attribution(self):
        password, options = self.local_fetch()
        self.db.executescript("UPDATE changesets SET committer='Fixture <test@example.invalid>'")
        with self.db:
            self.db.executemany("INSERT INTO changesets(repository_id,committer) VALUES(1,?)",
                                [(f"Author {i}",) for i in range(25)])
        path = "/repositories/1/committers"
        async with self.browser(browser_repository_admin_mode="edit", **options) as client:
            await self.core._sign_in(client, password)
            result = await client.get(path)
            self.assertIn("?page=2", result.text)
            self.assertNotIn("Author 24", result.text)
            self.assertEqual(404, (await client.get(path + "?page=3")).status_code)
            other = await client.get(path + "?page=2")
            self.assertIn("Author 24", other.text)
            fields = self.core._project_form_fields(result)
            names = re.findall(r'name="(committers\[\d+\])"', result.text)
            self.assertEqual(25, len(names))
            fields.update(dict.fromkeys(names, "keep"))
            fields[names[0]] = "21"
            origin = {"Origin": "https://redmine.example"}
            self.assertEqual(403, (await client.post(path + "?page=2", data=fields, headers=origin)).status_code)
            self.assertEqual(302, (await client.post(path, data=fields, headers=origin)).status_code)
            self.assertEqual(200, (await client.get(self.base)).status_code)
            self.assertEqual((21,), self.db.execute("SELECT user_id FROM changesets WHERE scmid=?", (self.new_head,)).fetchone())

    def lifecycle(self):
        password = self.browser_password()
        self.allow_repository_admin()
        self.db.executescript(DELIVERY_SCHEMA + """
            ALTER TABLE repositories ADD COLUMN root_url TEXT;
            ALTER TABLE repositories ADD COLUMN created_on TEXT;
            UPDATE repositories SET git_host_reference_only=0;
            INSERT INTO changes SELECT id,'M','original' FROM changesets;
            INSERT INTO changesets_issues SELECT id,1 FROM changesets;
        """)
        locks = self.registry.parent / "locks"
        locks.mkdir(mode=0o700)
        return password, {"browser_repository_admin_mode": "edit", "repository_delete_mode": "confirm",
                          "fetch_locks": locks}

    def approve_project(self, path):
        registry = self.registry.parent / (path.name + ".json")
        registry.write_text(json.dumps({"version": 1, "repositories": {"1": str(path)}}))
        registry.chmod(0o600)
        return registry

    async def test_repository_lifecycle_registers_local_sources_only(self):
        password, options = self.lifecycle()
        other = self.mirror.parent / "other.git"
        git("clone", "--bare", str(self.mirror), str(other), cwd=self.work)
        svn = self.mirror.parent / "svn"
        subprocess.run(["/usr/bin/svnadmin", "create", svn], timeout=10, capture_output=True, check=True)
        options.update(repository_git_projects=self.approve_project(other), repository_svn_projects=self.approve_project(svn))
        origin = {"Origin": "https://redmine.example"}
        path = "/projects/cookbook/repositories"
        async with self.browser(**options) as client:
            await self.core._sign_in(client, password)
            listing = await client.get("/projects/cookbook/settings/repositories")
            self.assertIn(path + "/new", listing.text)
            result = await client.get(path + "/new")
            self.assertNotIn(str(other), result.text)
            fields = self.core._project_form_fields(result)
            data = fields | {"repository[scm]": "Git", "repository[identifier]": "second", "repository[is_default]": "1"}
            self.assertEqual(403, (await client.post(path, data=data)).status_code)
            self.assertEqual(400, (await client.post(path, data=data | {"repository[url]": "/tmp"},
                                                     headers=origin)).status_code)
            self.assertEqual(422, (await client.post(path, data=data | {"repository[identifier]": "main"},
                                                     headers=origin)).status_code)
            self.assertEqual(403, (await client.post(path, data=data | {"repository[scm]": "Cvs"},
                                                     headers=origin)).status_code)
            self.assertEqual(302, (await client.post(path, data=data, headers=origin)).status_code)
            self.assertEqual(409, (await client.post(path, data=data, headers=origin)).status_code)
            form = await client.get(path + "/new")
            self.assertNotIn('value="Git"', form.text)
            fields = self.core._project_form_fields(form)
            data = fields | {"repository[scm]": "Subversion", "repository[identifier]": "svn", "repository[is_default]": "0"}
            self.assertEqual(302, (await client.post(path, data=data, headers=origin)).status_code)
            self.assertEqual([(str(self.mirror), 0), (str(other), 1), (svn.as_uri(), 0)],
                             self.db.execute("SELECT url,is_default FROM repositories ORDER BY id").fetchall())
            self.assertNotIn("<form", (await client.get(path + "/new")).text)

    async def test_repository_lifecycle_rechecks_authority_and_source_after_probe(self):
        from python_core_sys_sources import Source

        password, options = self.lifecycle()
        other = self.mirror.parent / "other.git"
        git("clone", "--bare", str(self.mirror), str(other), cwd=self.work)
        with self.assertRaises(ValueError):
            self.browser(**options, repository_git_projects=self.registry)
        options["repository_git_projects"] = self.approve_project(other)
        origin = {"Origin": "https://redmine.example"}
        path = "/projects/cookbook/repositories"
        async with self.browser(**options) as client:
            await self.core._sign_in(client, password)
            self.db.executescript("INSERT INTO settings(name,value) VALUES('enabled_scm','--- []\n')")
            self.assertNotIn("<form", (await client.get(path + "/new")).text)
            self.db.executescript("DELETE FROM settings WHERE name='enabled_scm'")
            options["repository_git_projects"].write_text(json.dumps(
                {"version": 1, "repositories": {"1": str(other), "2": str(other)}}))
            self.assertNotIn("<form", (await client.get(path + "/new")).text)
            self.approve_project(other)
            fields = self.core._project_form_fields(await client.get(path + "/new"))
            data = fields | {"repository[scm]": "Git", "repository[identifier]": "", "repository[is_default]": "1"}
            with patch("python_core_repository_lifecycle.RepositoryLifecycle._binding_changed", return_value=True):
                self.assertEqual(409, (await client.post(path, data=data, headers=origin)).status_code)
            self.assertEqual([(1, 1)], self.db.execute("SELECT id,is_default FROM repositories").fetchall())
            with patch.object(Source, "tip", side_effect=lambda _: options["repository_git_projects"].write_text(
                    json.dumps({"version": 1, "repositories": {}}))):
                self.assertEqual(409, (await client.post(path, data=data, headers=origin)).status_code)
            self.approve_project(other)
            with patch.object(Source, "tip", side_effect=lambda _: self.db.executescript(
                    "DELETE FROM enabled_modules WHERE name='repository'")):
                self.assertEqual(403, (await client.post(path, data=data, headers=origin)).status_code)
            self.assertEqual([(1, 1)], self.db.execute("SELECT id,is_default FROM repositories").fetchall())

    async def test_repository_lifecycle_confirm_and_remove_only_scoped_rows(self):
        password, options = self.lifecycle()
        self.add_repository()
        path = "/repositories/1"
        origin = {"Origin": "https://redmine.example"}
        async with self.admin_client() as client:
            await self.core._sign_in(client, password)
            self.assertEqual(404, (await client.get(path + "/delete")).status_code)
            self.assertEqual(404, (await client.get("/projects/1/repositories/new")).status_code)
        async with self.browser(**options) as client:
            await self.core._sign_in(client, password)
            result = await client.get(path + "/delete")
            self.assertIn("<dt>Changesets</dt><dd>2", result.text)
            self.assertNotIn(str(self.mirror), result.text)
            fields = self.core._project_form_fields(result) | {"_method": "delete"}
            self.assertEqual(400, (await client.post(path, data=fields, headers=origin)).status_code)
            fields["confirm"] = "1"
            self.assertEqual(403, (await client.post(path, data=fields)).status_code)
            self.assertEqual(403, (await client.post("/repositories/2", data=fields, headers=origin)).status_code)
            self.db.executescript("UPDATE changesets SET comments='changed' WHERE repository_id=1")
            self.assertEqual(409, (await client.post(path, data=fields, headers=origin)).status_code)
            fields.update(self.core._project_form_fields(await client.get(path + "/delete")))
            self.db.executescript("""CREATE TRIGGER stop_removal BEFORE DELETE ON repositories
                BEGIN SELECT RAISE(ABORT,'test rollback'); END;""")
            self.assertEqual(503, (await client.post(path, data=fields, headers=origin)).status_code)
            self.assertEqual(2, self.db.execute("SELECT COUNT(*) FROM changesets_issues").fetchone()[0])
            self.db.executescript("DROP TRIGGER stop_removal")
            self.assertEqual(302, (await client.post(path, data=fields, headers=origin)).status_code)
            self.assertEqual(404, (await client.post(path, data=fields, headers=origin)).status_code)
            self.assertTrue(self.mirror.is_dir())
            self.assertEqual(self.head, git("rev-parse", "HEAD", cwd=self.mirror))
            for table in ("changesets_issues", "changes", "changeset_parents"):
                self.assertEqual(0, self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            self.assertEqual([(2,), (3,), (4,)], self.db.execute("SELECT repository_id FROM changesets ORDER BY id").fetchall())
            self.assertTrue(self.db.execute("SELECT id FROM issues WHERE id=1").fetchone())

    async def test_repository_lifecycle_preserves_host_evidence_and_cross_repository_dependencies(self):
        password, options = self.lifecycle()
        path = "/repositories/1/delete"
        async with self.browser(**options) as client:
            await self.core._sign_in(client, password)
            fields = self.core._project_form_fields(await client.get(path)) | {"_method": "delete", "confirm": "1"}
            with patch("python_core_repository_lifecycle.MAX_RECORDS", 1):
                self.assertEqual(409, (await client.get(path)).status_code)
            for setup, cleanup in (
                ("CREATE TABLE extra_history(changeset_id)", "DROP TABLE extra_history"),
                ("UPDATE repositories SET git_host_reference_only=1", "UPDATE repositories SET git_host_reference_only=0"),
                ("INSERT INTO git_host_connections(id,repository_id) VALUES(12,1)", "DELETE FROM git_host_connections"),
                ("CREATE TABLE git_host_recovery_runs(repository_id); INSERT INTO git_host_recovery_runs VALUES(1)",
                 "DROP TABLE git_host_recovery_runs"),
                ("CREATE TABLE extra_binding(repository_id)", "DROP TABLE extra_binding"),
                ("INSERT INTO changeset_parents SELECT 999,id FROM changesets", "DELETE FROM changeset_parents WHERE changeset_id=999"),
            ):
                self.db.executescript(setup)
                result = await client.get(path)
                self.assertEqual(409, result.status_code)
                self.assertNotIn("<form", result.text)
                post = await client.post("/repositories/1", data=fields, headers={"Origin": "https://redmine.example"})
                self.assertEqual(409, post.status_code)
                self.db.executescript(cleanup)
            self.assertEqual(200, (await client.get(path)).status_code)

    def local_fetch(self):
        password = self.browser_password()
        self.db.executescript(DELIVERY_SCHEMA + """
            ALTER TABLE repositories ADD COLUMN root_url TEXT DEFAULT '';
            ALTER TABLE repositories ADD COLUMN path_encoding TEXT;
            ALTER TABLE repositories ADD COLUMN created_on TEXT;
            ALTER TABLE repositories ADD COLUMN extra_info TEXT;
            UPDATE repositories SET git_host_reference_only=0;
            UPDATE roles SET permissions=permissions || '- :manage_repository\n' WHERE id=9;
        """)
        locks = self.registry.parent / "locks"
        locks.mkdir(mode=0o700)
        approval = self.registry.parent / "trusted"
        approval.write_bytes(self.registry.read_bytes())
        approval.chmod(0o600)
        (self.work / "original").write_text("three")
        git("commit", "-am", "Third", cwd=self.work)
        git("push", "origin", "main", cwd=self.work)
        self.new_head = git("rev-parse", "HEAD", cwd=self.work)
        return password, {"fetch_registry": approval, "fetch_locks": locks}

    def checkpoint(self):
        return self.db.execute("SELECT git_host_checkpoint_sha FROM repositories WHERE id=1").fetchone()[0]

    async def test_browser_repository_fetch_automatic_scope(self):
        password, options = self.local_fetch()
        with self.assertRaises(ValueError):
            self.browser(fetch_registry=self.registry, fetch_locks=options["fetch_locks"])
        async with self.browser() as client:
            await self.core._sign_in(client, password)
            self.assertEqual(404, (await client.get(self.base)).status_code)
        async with self.browser(**options) as client:
            await self.core._sign_in(client, password)
            self.assertIn(f'href="{self.base}"', (await client.get("/projects/cookbook")).text)
            self.assertEqual(200, (await client.head(self.base)).status_code)
            self.assertEqual("two\n", (await client.get(self.base + "/1/raw/original")).text)
            self.assertEqual(200, (await client.get(self.detail + "/browse")).status_code)
            self.assertEqual(400, (await client.get(self.base + "?page=1")).status_code)
            self.assertEqual(self.head, self.checkpoint())
            page = await client.get(self.base)
            self.assertEqual(200, page.status_code)
            self.assertNotIn("Fetch changesets", page.text)
            self.assertIn(self.new_head, page.text)
            self.assertEqual(self.new_head, self.checkpoint())
            self.assertEqual(200, (await client.get(self.base + "/1/show")).status_code)
            self.assertEqual("three", (await client.get(self.base + "/1/raw/original")).text)
            self.assertEqual(3, self.db.execute("SELECT COUNT(*) FROM changesets").fetchone()[0])

    async def test_browser_repository_fetch_manual_and_revocation(self):
        from python_core_sys_sources import Source

        password, options = self.local_fetch()
        self.db.executescript("INSERT INTO settings(name,value) VALUES('autofetch_changesets','0')")
        endpoint = self.base + "/1/fetch_changesets"
        origin = {"Origin": "https://redmine.example"}
        original = Source.read

        def expire(instance, *args, **kwargs):
            rows = original(instance, *args, **kwargs)
            self.db.executescript("DELETE FROM tokens WHERE action='session'")
            return rows

        async with self.browser(**options) as client:
            await self.core._sign_in(client, password)
            form = self.core._project_form_fields(await client.get(self.base))
            self.assertEqual(405, (await client.get(endpoint)).status_code)
            self.assertEqual(403, (await client.post(endpoint, data=form)).status_code)
            self.assertEqual(403, (await client.post(endpoint, data={"revision": form["revision"]}, headers=origin)).status_code)
            with patch.object(Source, "read", expire):
                self.assertEqual(401, (await client.post(endpoint, data=form, headers=origin)).status_code)
            self.assertEqual(self.head, self.checkpoint())
            await self.core._sign_in(client, password)
            form = self.core._project_form_fields(await client.get(self.base))
            self.db.executescript("UPDATE settings SET value='1' WHERE name='autofetch_changesets'")
            self.assertEqual(403, (await client.post(endpoint, data=form, headers=origin)).status_code)
            self.db.executescript("UPDATE settings SET value='0' WHERE name='autofetch_changesets'")
            self.assertEqual(self.head, self.checkpoint())
            result = await client.post(endpoint, data=form, headers=origin)
            self.assertEqual(302, result.status_code)
            self.assertEqual(self.base + "/1", result.headers["location"])
            self.assertEqual(self.new_head, self.checkpoint())
            self.assertEqual(409, (await client.post(endpoint, data=form, headers=origin)).status_code)

    async def test_browser_repository_fetch_approval_removed_during_read(self):
        from python_core_sys_sources import Source

        password, options = self.local_fetch()
        original = Source.read

        def withdraw(instance, *args, **kwargs):
            rows = original(instance, *args, **kwargs)
            options["fetch_registry"].write_text(json.dumps({"version": 1, "repositories": {}}))
            return rows

        async with self.browser(**options) as client:
            await self.core._sign_in(client, password)
            with patch.object(Source, "read", withdraw):
                self.assertEqual(404, (await client.get(self.base)).status_code)
            self.assertEqual(self.head, self.checkpoint())
            self.assertEqual(2, self.db.execute("SELECT COUNT(*) FROM changesets").fetchone()[0])

    async def test_browser_repository_fetch_rejects_reserved_sources(self):
        password, options = self.local_fetch()
        async with self.browser(**options) as client:
            await self.core._sign_in(client, password)
            self.db.executescript("""INSERT INTO repositories(id,project_id,type,url,identifier,is_default)
                SELECT 2,1,type,url,'alias',0 FROM repositories WHERE id=1""")
            self.assertEqual(404, (await client.get(self.base)).status_code)
            self.db.executescript("""UPDATE repositories SET git_host_reference_only=0 WHERE id=2;
                INSERT INTO git_host_connections VALUES(41,1,2,1,1,'github','github.com','12345')""")
            self.assertEqual(404, (await client.get(self.base)).status_code)
            self.db.executescript("UPDATE repositories SET git_host_reference_only=1 WHERE id=1")
            self.assertEqual(200, (await client.get(self.base)).status_code)
            self.assertEqual(self.head, self.checkpoint())

    async def test_browser_follows_completed_native_pushes_only(self):
        password = self.browser_password()
        self.db.executescript(DELIVERY_SCHEMA + """
            ALTER TABLE repositories ADD COLUMN root_url TEXT DEFAULT '';
            ALTER TABLE repositories ADD COLUMN path_encoding TEXT;
            ALTER TABLE repositories ADD COLUMN extra_info TEXT;
            INSERT INTO git_host_connections VALUES(41,1,1,1,1,'github','github.com','12345');
        """)
        locks = self.core.path.parent / "locks"
        locks.mkdir(mode=0o700)
        before = self.head
        async with self.browser() as client:
            await self.core._sign_in(client, password)
            for provider, host in (("github", "github.com"), ("gitlab", "gitlab.com"),
                                   ("bitbucket", "bitbucket.org"), ("azure_devops", "dev.azure.com")):
                (self.work / "original").write_text(provider)
                git("commit", "-am", f"{provider} refs #1", cwd=self.work)
                git("push", "origin", "main", cwd=self.work)
                head = git("rev-parse", "HEAD", cwd=self.work)
                with self.db:
                    self.db.execute("UPDATE git_host_connections SET provider=?,provider_instance=?", (provider, host))
                    delivery = self.db.execute("""INSERT INTO git_host_deliveries
                        (git_host_connection_id,delivery_id,body_sha256,received_at,sync_status,ref,before_sha,after_sha)
                        VALUES(41,?,?,CURRENT_TIMESTAMP,'pending','refs/heads/main',?,?)""",
                        (provider, "a" * 64, None if provider == "github" else before, head)).lastrowid
                detail = self.base + "/1/revisions/" + head
                self.assertEqual(404, (await client.get(detail)).status_code)
                self.assertNotEqual(provider, (await client.get(self.base + "/1/raw/original")).text)
                worker = native_worker(self.core.path, self.registry, locks, self.mirror.parent)
                outcome = await asyncio.to_thread(worker.run_target, 41, 1, delivery)
                self.assertEqual(1, outcome["completed"], provider)
                self.assertEqual(provider, (await client.get(self.base + "/1/raw/original")).text)
                revision = await client.get(detail)
                self.assertIn(f"{provider} refs #1", revision.text)
                self.assertIn('href="/issues/1"', revision.text)
                self.assertIn(head, (await client.get("/issues/1")).text)
                before = head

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

    async def test_repository_display_settings(self):
        self.db.executescript("""
            DELETE FROM settings WHERE name IN ('repository_log_display_limit','commit_logs_formatting','text_formatting');
            INSERT INTO settings(name,value) VALUES('repository_log_display_limit','1'),
                ('commit_logs_formatting','1'),('text_formatting','common_mark');
            UPDATE changesets SET comments='**Review** <script>alert(1)</script>' WHERE comments LIKE 'Second%';
        """)
        with patch.object(reader, "PAGE", 1):
            history = await self.get("/1/changes/original")
            self.assertNotIn("Older", history.text)
            self.assertIn("Older", (await self.get("/1/revisions")).text)
            await self.get("/1/changes/original?page=2", expected=404)
        self.assertNotIn("Initial", (await self.get("/1/changes/original")).text)
        detail = "/1/revisions/" + self.head
        rendered = (await self.get(detail)).text
        self.assertNotIn("<script>", rendered)
        if importlib.util.find_spec("markdown_it"):
            self.assertIn("<strong>Review</strong>", rendered)
        self.db.executescript("UPDATE settings SET value='0' WHERE name='commit_logs_formatting';")
        plain = (await self.get(detail)).text
        self.assertIn("**Review** &lt;script&gt;", plain)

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
        for path in ("browse", "entry/original", "diff", "raw/original", "changes/original",
                     "diff.diff", "annotate/original", "statistics", "graph?graph=commits_per_month"):
            await self.get("/1/" + path, headers=self.oauth, expected=403)
        self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project browse_repository';")
        self.assertNotIn("Revisions", (await self.get(headers=self.oauth)).text)
        lines = await self.get("/1/annotate/original", headers=self.oauth)
        self.assertNotIn(f'href="{self.base}/1/revisions/{self.head}"', lines.text)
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
        await self.get("/1/diff?rev_to=" + future, expected=404)
        self.assertNotIn("Future", (await self.get("/1/revisions")).text)
        self.assertNotIn(future, (await self.get("/1/revisions/" + self.head)).text)
        self.assertEqual(2, sum((await self.get("/1/graph?graph=commits_per_author")).json()["commits"]))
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

    async def test_compare_both_directions_and_download_patch(self):
        log = await self.get("/main/changes/original")
        self.assertIn('action="/projects/cookbook/repository/1/diff/original"', log.text)
        self.assertIn(f'<option value="{self.first}" selected>', log.text)
        target = f"/main/diff/original?rev={self.head}&rev_to={self.first}"
        inline = await self.get(target)
        self.assertIn("-one", inline.text)
        self.assertIn("+two", inline.text)
        reverse = await self.get(f"/1/revisions/{self.first}/diff?rev_to={self.head}")
        self.assertIn("+one", reverse.text)
        self.assertIn("-two", reverse.text)
        self.assertIn("No changes", (await self.get("/1/diff?rev_to=" + self.head)).text)
        split = await self.get(target + "&type=sbs")
        self.assertIn('class="split"', split.text)
        self.assertIn('<td class="code del"><code>one</code>', split.text)
        self.assertIn('<td class="code add"><code>two</code>', split.text)
        self.assertIn(f"rev_to={self.first}&amp;format=diff", split.text)
        raw = await self.get(target + "&format=diff")
        self.assertEqual("text/x-patch", raw.headers["content-type"])
        self.assertIn("attachment;", raw.headers["content-disposition"])
        expected = git("diff", self.first, self.head, "--", "original", cwd=self.work)
        self.assertEqual(expected + "\n", raw.text)
        self.assertEqual(raw.content, (await self.get(target.replace("/diff/", "/diff.diff/"))).content)
        full = await self.get("/1/diff?type=sbs")
        self.assertIn("&lt;script&gt;", full.text)
        self.assertNotIn("<script>", full.text)

    async def test_annotation_previous_revision_unicode_and_limits(self):
        current = await self.get("/1/annotate/original")
        self.assertIn(f'href="{self.base}/1/revisions/{self.first}/annotate/original"', current.text)
        self.assertIn('<code>two</code>', current.text)
        self.assertIn('href="#L1"', current.text)
        self.assertIn("Fixture", current.text)
        self.assertNotIn("@example", current.text)
        old = await self.get(f"/1/revisions/{self.first}/annotate/original")
        self.assertIn("<code>one</code>", old.text)
        self.assertNotIn(">Previous<", old.text)
        escaped = await self.get("/1/annotate/" + quote(self.name))
        self.assertIn("&lt;script&gt;", escaped.text)
        self.assertNotIn("<script>", escaped.text)
        self.assertIn("literal\\value\r+continued", (await self.get("/1/annotate/src/%2A")).text)
        self.assertIn("No annotation", (await self.get("/1/annotate/src/binary")).text)
        self.db.executescript("INSERT INTO settings VALUES('file_max_size_displayed','0');")
        self.assertIn("No annotation", (await self.get("/1/annotate/original")).text)
        await self.get("/1/annotate", expected=404)
        await self.get("/1/annotate/src", expected=404)

    async def test_repository_display_settings_preserve_original_bytes(self):
        raw = "先頭\n<日本語>\n".encode("cp932")
        (self.work / "original").write_bytes(raw)
        git("commit", "-am", "Legacy", cwd=self.work)
        git("push", "origin", "main", cwd=self.work)
        latest = git("rev-parse", "HEAD", cwd=self.work)
        with self.db:
            self.insert(latest, "Legacy")
            self.db.execute("UPDATE repositories SET git_host_checkpoint_sha=?", (latest,))
            self.db.execute("INSERT INTO settings VALUES('repositories_encodings','UTF-8, Windows-31J')")
        for action in ("entry", "annotate", "diff"):
            response = await self.get(f"/1/{action}/original")
            self.assertIn("先頭", response.text)
            self.assertIn("&lt;日本語&gt;", response.text)
        patch_file = await self.get("/1/diff.diff/original")
        self.assertIn("+<日本語>".encode("cp932"), patch_file.content)
        self.db.executescript("""
            INSERT INTO settings VALUES('file_max_size_displayed','0'),('diff_max_lines_displayed','2');
        """)
        self.assertIn("Preview unavailable", (await self.get("/1/entry/original")).text)
        self.assertIn("No annotation", (await self.get("/1/annotate/original")).text)
        for style in ("inline", "sbs"):
            response = await self.get("/1/diff/original?type=" + style)
            self.assertIn("Diff truncated to 2 lines", response.text)
            self.assertNotIn("先頭", response.text)
        self.assertEqual(raw, (await self.get("/1/raw/original")).content)
        self.assertEqual(patch_file.content, (await self.get("/1/diff.diff/original")).content)

    async def test_annotation_rechecks_display_policy_after_git(self):
        original = reader.Git.blob

        def changed(instance, path):
            data = original(instance, path)
            self.db.executescript("INSERT INTO settings VALUES('file_max_size_displayed','0');")
            return data

        with patch.object(reader.Git, "blob", changed):
            await self.get("/1/annotate/original", expected=403)

    async def test_annotation_tracks_renamed_source(self):
        name = "src/renamed file.txt"
        git("mv", "original", name, cwd=self.work)
        (self.work / name).write_text("two\nok\n")
        git("commit", "-am", "Rename", cwd=self.work)
        git("push", "origin", "main", cwd=self.work)
        latest = git("rev-parse", "HEAD", cwd=self.work)
        with self.db:
            self.insert(latest, "Rename")
            self.db.execute("UPDATE repositories SET git_host_checkpoint_sha=?", (latest,))
        response = await self.get("/1/annotate/" + quote(name))
        self.assertIn('id="L2"', response.text)
        self.assertIn(f"/revisions/{self.head}/annotate/original", response.text)
        self.assertIn(f"/revisions/{self.first}/annotate/original", response.text)

    async def test_statistics_use_calendar_days_and_distinct_commits(self):
        self.db.executescript("""
            UPDATE changesets SET commit_date='2025-12-31' WHERE comments='Initial';
            UPDATE changesets SET user_id=21 WHERE comments<>'Initial';
            UPDATE users SET firstname='Mapped',lastname='User' WHERE id=21;
            INSERT INTO changes(changeset_id) SELECT id FROM changesets WHERE comments='Initial';
            INSERT INTO changes(changeset_id) SELECT id FROM changesets WHERE comments='Initial';
        """)
        with patch("python_core_repository_stats.local_day", return_value=date(2026, 1, 12)):
            response = await self.get("/1/graph.json?graph=commits_per_month")
            self.assertTrue(response.headers["content-type"].startswith("application/json"))
            data = response.json()
            self.assertEqual(12, len(data["labels"]))
            self.assertEqual(["December", "January"], data["labels"][-2:])
            self.assertEqual([1, 1], data["commits"][-2:])
            self.assertEqual([2, 0], data["changes"][-2:])
        by_author = (await self.get("/1/graph?graph=commits_per_author")).json()
        self.assertEqual(10, len(by_author["labels"]))
        self.assertEqual(["Fixture", "Mapped User"], by_author["labels"][-2:])
        self.assertEqual([2, 0], by_author["changes"][-2:])
        chart = await self.get("/1/statistics")
        self.assertIn("Commits per month", chart.text)
        self.assertIn("Mapped User", chart.text)
        self.assertNotIn("@example", chart.text)

    async def test_strict_comparison_and_graph_parameters(self):
        for query in ("rev_to=HEAD", "rev_to=", "type=unknown", "format=zip", "rev_to=abc&rev_to=abc"):
            await self.get("/1/diff?" + query, expected=400)
        await self.get("/1/diff?rev_to=" + "1" * 40, expected=404)
        await self.get("/1/entry/original?rev_to=" + self.first, expected=400)
        await self.get("/1/graph?graph=unknown", expected=404)
        await self.get("/1/statistics/other", expected=404)
        await self.get("/1/raw.diff/original", expected=404)

    async def test_recheck_comparison_base_after_git(self):
        original = reader.Git.diff

        def changed(git_reader, path, rev_to):
            data = original(git_reader, path, rev_to)
            with self.db:
                self.db.execute("DELETE FROM changesets WHERE scmid=?", (rev_to,))
            return data

        with patch.object(reader.Git, "diff", changed):
            result = await self.get("/1/diff?format=diff&rev_to=" + self.first, expected=404)
            self.assertFalse(result.content)

    async def test_attribution_and_statistics_require_imported_history(self):
        with self.db:
            self.db.execute("DELETE FROM changesets WHERE scmid=?", (self.first,))
        await self.get("/1/annotate/original", expected=404)
        await self.get("/1/statistics", expected=503)
        await self.get("/1/graph?graph=commits_per_month", expected=503)
        await self.get("/1/diff?rev_to=" + self.first, expected=404)

    async def test_final_line_replacement_and_author_labels(self):
        git("config", "user.name", "unknown@example.invalid", cwd=self.work)
        (self.work / "original").write_text("after")
        git("commit", "-am", "No newline", cwd=self.work)
        source = git("rev-parse", "HEAD", cwd=self.work)
        (self.work / "original").write_text("replacement")
        git("commit", "-am", "Replace", cwd=self.work)
        git("push", "origin", "main", cwd=self.work)
        target = git("rev-parse", "HEAD", cwd=self.work)
        with self.db:
            self.insert(source, "No newline")
            self.insert(target, "Replace")
            self.db.execute("UPDATE repositories SET git_host_checkpoint_sha=?", (target,))
        split = await self.get("/1/diff/original?type=sbs")
        self.assertEqual(2, split.text.count("No newline at end of file"))
        row = next(part for part in split.text.split("</tr>") if '<td class="code del">' in part)
        self.assertIn("after", row)
        self.assertIn("replacement", row)
        lines = await self.get("/1/annotate/original")
        self.assertIn("Unknown", lines.text)
        self.assertNotIn("@example", lines.text)
        self.assertIn("replacement", lines.text)

    async def test_revision_metadata_and_visible_files(self):
        with self.db:
            self.db.executemany("INSERT INTO changes VALUES(?,?,?)",
                                [(self.change, "A", self.name), (self.change, "D", "removed")])
        detail = await self.get("/1/revisions/" + self.head)
        self.assertIn(f"Parent {self.first[:12]}", detail.text)
        self.assertIn(">Previous</a>", detail.text)
        self.assertIn("Fixture", detail.text)
        self.assertNotIn("private@example.invalid", detail.text)
        self.assertIn("/entry/" + quote(self.name), detail.text)
        self.assertIn("/diff/removed", detail.text)
        first = await self.get("/main/revisions/" + self.first)
        self.assertIn(f"Child {self.head[:12]}", first.text)
        self.assertIn(">Next</a>", first.text)
        self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project view_changesets';")
        limited = await self.get("/main/revisions/" + self.head, headers=self.oauth)
        self.assertNotIn("Changed files", limited.text)

    async def test_manual_links_json_xml_and_issue_backlinks(self):
        await self.enable_links()
        before = self.db.execute("SELECT * FROM issues ORDER BY id").fetchall()
        result = await self.client.post(self.endpoint + ".json", headers=self.key, json={"issue_id": "#1"})
        self.assertEqual(204, result.status_code)
        self.assertEqual([(self.change, 1)], self.linked())
        entry = await self.get("/main/revisions/" + self.head)
        self.assertIn('href="/issues/1"', entry.text)
        self.assertIn('</nav><div class="references"', entry.text)
        self.assertIn("Lunch &amp; dinner", entry.text)
        issue = await self.client.get("/issues/1", headers=self.key)
        self.assertEqual(200, issue.status_code)
        self.assertIn(f'href="/projects/1/repository/1/revisions/{self.head}"', issue.text)
        self.assertIn("Second &lt;unsafe&gt;", issue.text)
        self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project view_issues';")
        restricted = await self.client.get("/issues/1", headers=self.oauth)
        self.assertEqual(200, restricted.status_code)
        self.assertNotIn("Associated revisions", restricted.text)
        duplicate = await self.client.post(self.endpoint + ".json", headers=self.key, data={"issue_id": "1"})
        self.assertEqual(422, duplicate.status_code)
        self.assertEqual({"errors": ["Issue is invalid"]}, duplicate.json())
        for _ in range(2):
            result = await self.client.delete(self.endpoint + "/1.xml", headers=self.key)
            self.assertEqual(204, result.status_code)
        self.assertFalse(self.linked())
        xml = {**self.key, "Content-Type": "application/xml"}
        result = await self.client.post(self.endpoint + ".xml", headers=xml, content="<issue_id>#1</issue_id>")
        self.assertEqual(204, result.status_code)
        self.assertEqual([(self.change, 1)], self.linked())
        self.assertEqual(204, (await self.client.delete(self.endpoint + "/1.json", headers=self.key)).status_code)
        self.assertFalse(self.linked())
        self.assertEqual(before, self.db.execute("SELECT * FROM issues ORDER BY id").fetchall())

    async def test_link_policy_and_private_issues(self):
        await self.enable_links()
        self.db.executescript("UPDATE roles SET issues_visibility='default';")
        for value in (2, 3, 9999, "#x", None, True):
            response = await self.client.post(self.endpoint + ".xml", headers=self.key, json={"issue_id": value})
            self.assertEqual(422, response.status_code, value)
            self.assertIn("<error>Issue is invalid</error>", response.text)
        self.assertFalse(self.linked())
        with self.db:
            self.db.execute("INSERT INTO changesets_issues VALUES(?,2)", (self.change,))
        self.assertNotIn("Sensitive issue", (await self.get("/1/revisions/" + self.head)).text)
        self.assertEqual(204, (await self.client.delete(self.endpoint + "/2.json", headers=self.key)).status_code)
        self.assertEqual([(self.change, 2)], self.linked())
        child = await self.client.post(self.endpoint + ".xml", headers=self.key, data={"issue_id": "#4"})
        self.assertEqual(204, child.status_code)
        self.db.executescript("INSERT INTO settings VALUES('commit_cross_project_ref','1');")
        other = await self.client.post(self.endpoint + ".json", headers=self.key, json={"issue_id": 3})
        self.assertEqual(204, other.status_code)
        self.assertEqual([(self.change, i) for i in (2, 3, 4)], self.linked())

    async def test_write_mode_scope_and_closed_projects(self):
        path = self.endpoint + ".json"
        body = {"issue_id": 1}
        self.assertEqual(404, (await self.client.post(path, headers=self.key, json=body)).status_code)
        await self.enable_links("oauth")
        self.assertEqual(403, (await self.client.post(path, headers=self.key, json=body)).status_code)
        self.assertEqual(401, (await self.client.post(path, json=body)).status_code)
        self.assertEqual(403, (await self.client.post(path, headers=self.oauth, json=body)).status_code)
        self.db.executescript("UPDATE oauth_access_tokens SET scopes='manage_related_issues view_issues';")
        self.assertEqual(204, (await self.client.post(path, headers=self.oauth, json=body)).status_code)
        self.db.executescript("UPDATE projects SET status=5 WHERE id=1;")
        self.assertEqual(403, (await self.client.delete(self.endpoint + "/1.json", headers=self.oauth)).status_code)
        self.assertEqual([(self.change, 1)], self.linked())

    async def test_link_form_origin_staleness_and_remove(self):
        await self.enable_links()
        headers = {**self.key, "Origin": "https://redmine.example"}

        async def token():
            detail = await self.client.get(self.detail, headers=self.key)
            return re.search(r'name="revision" value="([0-9a-f]{64})"', detail.text)[1]

        data = {"revision": await token(), "issue_id": "1"}
        for origin in ("https://other.example", ""):
            response = await self.client.post(self.endpoint, headers={**headers, "Origin": origin}, data=data)
            self.assertEqual(403, response.status_code)
        result = await self.client.post(self.endpoint, headers=headers, data=data)
        self.assertEqual(302, result.status_code)
        self.assertEqual(self.detail, result.headers["location"])
        self.assertEqual(409, (await self.client.post(self.endpoint, headers=headers, data=data)).status_code)
        unlink = {"revision": await token(), "_method": "delete"}
        self.assertEqual(302, (await self.client.post(self.endpoint + "/1", headers=headers, data=unlink)).status_code)
        self.assertFalse(self.linked())

    async def test_duplicate_requests_and_transaction_failure(self):
        await self.enable_links()
        path = self.endpoint + ".json"
        responses = await asyncio.gather(*(self.client.post(path, headers=self.key, json={"issue_id": 1})
                                           for _ in range(2)))
        self.assertEqual([204, 422], sorted(response.status_code for response in responses))
        self.assertEqual([(self.change, 1)], self.linked())
        self.db.executescript("""CREATE TRIGGER unrelated AFTER DELETE ON changesets_issues
            BEGIN UPDATE issues SET subject='Unexpected' WHERE id=OLD.issue_id; END;""")
        response = await self.client.delete(self.endpoint + "/1.json", headers=self.key)
        self.assertEqual(503, response.status_code)
        self.assertEqual([(self.change, 1)], self.linked())

    async def test_large_collections_still_allow_navigation_and_removal(self):
        await self.enable_links()
        with self.db:
            for iid in range(100, 357):
                self.db.execute("INSERT INTO issues(id,project_id,subject,is_private) VALUES(?,1,'Extra',0)", (iid,))
                self.db.execute("INSERT INTO changesets_issues VALUES(?,?)", (self.change, iid))
                self.insert(f"{iid:040x}", "Past")
                self.db.execute("INSERT INTO changesets_issues VALUES(last_insert_rowid(),1)")
            self.db.execute("INSERT INTO changes VALUES(?, 'A', ?)", (self.change, 'x' * 12000))
        with patch.object(reader, "MAX_HISTORY", 1):
            detail = await self.get("/1/revisions/" + self.head)
            self.assertIn("Showing the first 256 related issues.", detail.text)
            self.assertNotIn('href="/issues/356"', detail.text)
            self.assertNotIn("x" * 1025, detail.text)
            self.assertIn("Child " + self.head[:12], (await self.get("/1/revisions/" + self.first)).text)
        issue = await self.client.get("/issues/1", headers=self.key)
        self.assertEqual(200, issue.status_code)
        self.assertIn("Showing the latest 256 revisions.", issue.text)
        result = await self.client.delete(self.endpoint + "/100.json", headers=self.key)
        self.assertEqual(204, result.status_code)
        updated = await self.get("/1/revisions/" + self.head)
        self.assertIn('href="/issues/356"', updated.text)
        self.assertNotIn('href="/issues/100"', updated.text)

    async def test_revalidate_checkpoint_before_writing(self):
        await self.enable_links()
        original = reader.Git.run

        def replace_checkpoint(instance, *args, **kwargs):
            result = original(instance, *args, **kwargs)
            with self.db:
                self.db.execute("UPDATE repositories SET git_host_checkpoint_sha=?", (self.first,))
            return result

        with patch.object(reader.Git, "run", replace_checkpoint):
            result = await self.client.post(self.endpoint + ".json", headers=self.key, json={"issue_id": 1})
            self.assertEqual(403, result.status_code)
        self.assertFalse(self.linked())

    async def test_revalidate_role_before_writing(self):
        await self.enable_links()
        original = reader.Git.run

        def revoke(instance, *args, **kwargs):
            result = original(instance, *args, **kwargs)
            self.db.executescript("UPDATE roles SET permissions='--- []' WHERE id=9;")
            return result

        with patch.object(reader.Git, "run", revoke):
            result = await self.client.post(self.endpoint + ".json", headers=self.key, json={"issue_id": 1})
            self.assertEqual(403, result.status_code)
        self.assertFalse(self.linked())

    async def test_link_rejects_malformed_inputs_and_wrong_methods(self):
        await self.enable_links()
        api = self.endpoint + ".json"
        self.assertEqual(405, (await self.client.get(api, headers=self.key)).status_code)
        self.assertEqual(405, (await self.client.post(self.endpoint + "/1.xml", headers=self.key, data={"x": "1"})).status_code)
        for content in ('{"issue_id":1,"issue_id":2}', '{"issue_id":1,"admin":true}', '[]'):
            result = await self.client.post(api, headers={**self.key, "Content-Type": "application/json"}, content=content)
            self.assertEqual(400, result.status_code)
        self.assertEqual(400, (await self.client.post(api + "?issue_id=1", headers=self.key, json={"issue_id": 1})).status_code)
        self.assertFalse(self.linked())
