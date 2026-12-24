# SPDX-License-Identifier: GPL-2.0-or-later
"""Read signed-push checkpoints through the standalone HTTP application."""

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import date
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
            ALTER TABLE changesets ADD COLUMN committer TEXT DEFAULT 'Fixture <private@example.invalid>';
            ALTER TABLE changesets ADD COLUMN commit_date TEXT DEFAULT '2026-01-01';
            CREATE TABLE changes(changeset_id INTEGER);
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
            INSERT INTO changes SELECT id FROM changesets WHERE comments='Initial';
            INSERT INTO changes SELECT id FROM changesets WHERE comments='Initial';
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
