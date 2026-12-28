# SPDX-License-Identifier: GPL-2.0-or-later
"""Use real local Git objects and a disposable Redmine schema for signed push tests."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from tools import git_host_sync_worker as worker
from tools import git_host_rails_broker_client as broker
from python_core_git_sync import NativeSync
from python_core_git_changesets import _heads, _parse, history

DELIVERY_SCHEMA = """
CREATE TABLE git_host_connections(id,project_id,repository_id,active,sync_enabled,provider,
    provider_instance,external_repository_id);
CREATE TABLE git_host_deliveries(id INTEGER PRIMARY KEY,git_host_connection_id,delivery_id,body_sha256,received_at,
    sync_status,ref,before_sha,after_sha,attempt_count INTEGER DEFAULT 0,next_retry_at,processed_at,last_error_code);
"""

SCHEMA = """
CREATE TABLE settings(name,value);
CREATE TABLE schema_migrations(version);
CREATE TABLE projects(id,status,lft,rgt);
CREATE TABLE enabled_modules(project_id,name);
CREATE TABLE users(id,type,login);
CREATE TABLE email_addresses(user_id,address);
CREATE TABLE issues(id,project_id,status_id);
CREATE TABLE repositories(id,project_id,type,url,root_url,path_encoding,extra_info,
    git_host_reference_only,git_host_checkpoint_ref,git_host_checkpoint_sha);
""" + DELIVERY_SCHEMA + """
CREATE TABLE changesets(id INTEGER PRIMARY KEY,repository_id,revision,scmid,committer,committed_on,
    commit_date,comments,user_id,UNIQUE(repository_id,revision));
CREATE TABLE changeset_parents(changeset_id,parent_id);
CREATE TABLE changes(changeset_id,action,path);
CREATE TABLE changesets_issues(changeset_id,issue_id);
INSERT INTO projects VALUES(5,1,1,4),(6,1,2,3),(7,1,5,6);
INSERT INTO enabled_modules VALUES(5,'repository');
INSERT INTO users VALUES(21,'User','test');
INSERT INTO email_addresses VALUES(21,'test@example.invalid');
INSERT INTO issues VALUES(1,5,1),(2,6,1),(3,7,1);
INSERT INTO git_host_connections VALUES(41,5,10,1,1,'github','github.com','12345');
"""


def git(*args, cwd):
    return subprocess.run(["/usr/bin/git", *args], cwd=cwd, capture_output=True, check=True,
                          text=True, timeout=10).stdout.strip()


def fixture(root):
    work, mirror = root / "work", root / "mirrors" / "example.git"
    mirror.parent.mkdir(mode=0o755)
    git("init", "--bare", "--initial-branch=main", str(mirror), cwd=root)
    git("init", "--initial-branch=main", str(work), cwd=root)
    git("config", "user.email", "test@example.invalid", cwd=work)
    git("config", "user.name", "Fixture", cwd=work)
    git("remote", "add", "origin", str(mirror), cwd=work)
    (work / "original").write_text("one\n", encoding="utf-8")
    git("add", ".", cwd=work)
    git("commit", "-m", "Initial refs #1, #2 and refs #3", cwd=work)
    git("push", "origin", "main", cwd=work)
    return work, mirror, git("rev-parse", "HEAD", cwd=work)


def extend(work):
    git("checkout", "-b", "topic", cwd=work)
    git("mv", "original", "renamed", cwd=work)
    git("commit", "-m", "Topic fixes #1 @2h", cwd=work)
    git("checkout", "main", cwd=work)
    git("commit", "--allow-empty", "-m", "Empty", cwd=work)
    git("merge", "--no-ff", "topic", "-m", "Merge", cwd=work)
    git("push", "origin", "main", cwd=work)
    return git("rev-parse", "HEAD", cwd=work)


def native_worker(database, registry, locks, mirrors):
    # The test checkout has one UID. Simulate only the distinct worker UID used by MirrorRoot.
    root = worker.MirrorRoot(mirrors, worker_uid=os.geteuid()+1)
    bridge = worker.Bridge()
    bridge.native = NativeSync(worker, database, locks, registry, root)
    return worker.Worker(worker.read_registry(registry), root, bridge, worker.LocalGit())


class NativePushTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.work, self.mirror, self.first = fixture(root)
        self.database, self.registry, self.locks = root / "test.db", root / "registry", root / "locks"
        self.locks.mkdir(mode=0o700)
        self.registry.write_text(json.dumps({"version": 1, "repositories": {"10": str(self.mirror)}}))
        self.registry.chmod(0o600)
        self.db = sqlite3.connect(self.database)
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        with self.db:
            self.db.execute("INSERT INTO repositories VALUES(10,5,'Repository::Git',?,'',NULL,?,1,NULL,NULL)",
                            (str(self.mirror), "---\nextra_report_last_commit: '1'\n"))
            self.db.execute("INSERT INTO settings VALUES('commit_update_keywords',?)",
                            ("---\n- keywords: fixes,closes\n  status_id: '5'\n",))
        self.delivery(self.first)

    def delivery(self, sha, before=None):
        with self.db:
            return self.db.execute("""INSERT INTO git_host_deliveries
                (git_host_connection_id,delivery_id,body_sha256,received_at,sync_status,ref,before_sha,after_sha)
                VALUES(41,?,?,CURRENT_TIMESTAMP,'pending','refs/heads/main',?,?)""",
                (os.urandom(6).hex(), "a"*64, before, sha)).lastrowid

    def worker(self):
        return native_worker(self.database, self.registry, self.locks, self.mirror.parent)

    def rows(self, query):
        return self.db.execute(query).fetchall()

    def test_target_branch_merge_reference_only_and_stale_delivery(self):
        instance = self.worker()
        self.assertEqual({"status": "empty"}, instance.bridge.call("next", 41, 10))
        self.assertEqual(1, instance.run_target(41, 10, 1)["completed"])
        self.assertEqual([(21, self.first, self.first)], self.rows("SELECT user_id,revision,scmid FROM changesets"))
        self.assertEqual([(1,), (2,)], self.rows("SELECT issue_id FROM changesets_issues ORDER BY issue_id"))
        head = extend(self.work)
        self.delivery(head)
        next_item = self.worker().bridge.call("next", 41, 10)
        self.assertFalse(next_item["already_imported"])
        self.assertEqual(self.first, next_item["checkpoint_sha"])
        self.assertEqual(1, self.worker().run()["completed"])
        self.assertEqual(4, len(self.rows("SELECT id FROM changesets")))
        self.assertEqual(4, len(self.rows("SELECT * FROM changeset_parents")))
        self.assertEqual([("A", "original"), ("A", "renamed"), ("D", "original")],
                         self.rows("SELECT action,path FROM changes ORDER BY action,path"))
        self.assertEqual([(1,), (1,), (2,)], self.rows("SELECT issue_id FROM changesets_issues ORDER BY issue_id"))
        self.assertEqual([(1,)]*3, self.rows("SELECT status_id FROM issues"))
        self.delivery(self.first)
        self.delivery(head)
        self.assertEqual(2, self.worker().run()["completed"])
        self.assertEqual(4, len(self.rows("SELECT id FROM changesets")))
        state = self.worker().bridge.call("inspect", 41, 10)
        self.assertEqual(head, state["checkpoint_sha"])
        self.assertFalse(state["work_present"])
        self.assertNotIn(str(self.mirror), json.dumps(state))
        info = self.rows("SELECT extra_info FROM repositories")[0][0]
        self.assertIn("extra_report_last_commit: '1'", info)
        self.assertIn("ordering: 1", info)
        self.assertIn(head, info)
        self.assertNotIn(self.first, info)

    def test_foreign_paths_and_cross_project_keywords(self):
        self.assertEqual(1, self.worker().run()["completed"])
        self.db.executescript("""INSERT INTO settings VALUES('commit_ref_keywords','*');
            INSERT INTO settings VALUES('commit_cross_project_ref','1');""")
        for name in ("abc"*2, "a"*40, "example\ttext", "改訂.txt"):
            (self.work / name).write_text("sample")
        git("add", ".", cwd=self.work)
        git("commit", "-m", "Changes #3;#2 and #3", cwd=self.work)
        git("push", "origin", "main", cwd=self.work)
        self.delivery(git("rev-parse", "HEAD", cwd=self.work))
        self.assertEqual(1, self.worker().run()["completed"])
        self.assertEqual([(2,), (3,)], self.rows("SELECT issue_id FROM changesets_issues WHERE changeset_id=2 ORDER BY issue_id"))
        self.assertIn(("example\ttext",), self.rows("SELECT path FROM changes"))
        self.assertIn(("改訂.txt",), self.rows("SELECT path FROM changes"))

    def test_cloud_pushes_recheck_ancestry_and_checkpoint(self):
        self.assertEqual(1, self.worker().run()["completed"])
        previous = self.first
        for provider in ("bitbucket", "gitlab", "azure_devops"):
            with self.db:
                self.db.execute("UPDATE git_host_connections SET provider=?", (provider,))
            git("commit", "--allow-empty", "-m", provider, cwd=self.work)
            git("push", "origin", "main", cwd=self.work)
            head = git("rev-parse", "HEAD", cwd=self.work)
            delivery = self.delivery(head, previous)
            self.assertEqual(1, self.worker().run_target(41, 10, delivery)["completed"])
            self.assertEqual(head, self.worker().bridge.call("inspect", 41, 10)["checkpoint_sha"])
            previous = head
        self.assertEqual(4, len(self.rows("SELECT id FROM changesets")))

    def test_transaction_rollback_and_operator_retry(self):
        self.db.executescript("""CREATE TRIGGER unexpected AFTER INSERT ON changes
            BEGIN UPDATE issues SET status_id=99; END;""")
        self.assertEqual(1, self.worker().run()["retrying"])
        self.assertEqual([], self.rows("SELECT * FROM changesets"))
        self.assertEqual([(None,)], self.rows("SELECT git_host_checkpoint_sha FROM repositories"))
        self.assertEqual([(1,)]*3, self.rows("SELECT status_id FROM issues"))
        self.assertEqual([(1, "import_failed")], self.rows("SELECT attempt_count,last_error_code FROM git_host_deliveries"))
        self.assertEqual(0, self.worker().run()["retrying"])
        self.db.executescript("UPDATE git_host_deliveries SET next_retry_at=NULL,attempt_count=11;")
        self.assertEqual(1, self.worker().run()["failed"])
        self.db.executescript("DROP TRIGGER unexpected;")
        self.assertEqual({"status": "pending"}, self.worker().bridge.call("retry", 1))
        self.assertEqual({"status": "skipped"}, self.worker().bridge.call("retry", 1))
        self.assertEqual(1, self.worker().run()["completed"])
        self.assertEqual([(0, None)], self.rows("SELECT attempt_count,last_error_code FROM git_host_deliveries"))

    def test_checkpoint_advanced_before_preparation_skips_without_retry(self):
        instance = self.worker()
        selected = instance.bridge.call("list", 0, 0)["pending"][0]
        self.delivery(self.first)
        self.assertEqual(1, self.worker().run_target(41, 10, 2)["completed"])
        instance._pending(selected)
        self.assertEqual([(0, "pending")], self.rows("SELECT attempt_count,sync_status FROM git_host_deliveries WHERE id=1"))
        self.assertEqual(1, self.worker().run()["completed"])
        self.assertEqual(1, len(self.rows("SELECT id FROM changesets")))

    def test_head_changed_after_history_read_does_not_advance_checkpoint(self):
        def advance(*args):
            revisions = history(*args)
            extend(self.work)
            return revisions
        with patch("python_core_git_sync.history", side_effect=advance):
            self.assertEqual(1, self.worker().run()["retrying"])
        self.assertEqual([], self.rows("SELECT id FROM changesets"))
        self.assertEqual([(None,)], self.rows("SELECT git_host_checkpoint_sha FROM repositories"))

    def test_changed_delivery_and_binding_cannot_commit(self):
        for change in ("UPDATE git_host_deliveries SET delivery_id='replacement'",
                       "UPDATE git_host_connections SET external_repository_id='111'",
                       "UPDATE repositories SET git_host_reference_only=0"):
            instance = self.worker()
            selected = instance.bridge.call("list", 0, 0)["pending"][0]
            self.db.executescript(change + ";")
            instance._pending(selected)
            self.assertEqual([], self.rows("SELECT * FROM changesets"))
            self.assertEqual([(0,)], self.rows("SELECT attempt_count FROM git_host_deliveries"))

    def test_mismatched_repository_and_plugins_are_refused(self):
        self.db.executescript("UPDATE repositories SET url='/unrelated';")
        with self.assertRaises(worker.SyncError):
            self.worker().run_target(41, 10, 1)
        self.assertEqual(1, self.worker().run()["retrying"])
        self.db.executescript("INSERT INTO settings VALUES('plugin_example','1');")
        with self.assertRaises(worker.SyncError):
            self.worker().run()
        self.assertEqual([], self.rows("SELECT * FROM changesets"))

    def test_role_and_configuration_guard(self):
        env = dict(REDMINE_GIT_SYNC_NATIVE_SQLITE_DB=str(self.database),
                   REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR=str(self.locks),
                   REDMINE_GIT_SYNC_REGISTRY=str(self.registry),
                   REDMINE_GIT_SYNC_MIRROR_ROOT=str(self.mirror.parent))
        with patch.dict(os.environ, env), patch.object(worker, "run_bounded", side_effect=AssertionError):
            with patch.object(broker, "load_policy", return_value=broker.Policy(os.geteuid(), 2, 3)):
                with self.assertRaises(worker.SyncError):
                    worker.Bridge()
            with patch.object(broker, "load_policy", return_value=broker.Policy(2, os.geteuid(), 3)):
                with self.assertRaises(worker.SyncError):
                    worker.Bridge()  # Same mirror and worker UID.
            with self.assertRaises(worker.SyncError):
                self.worker().bridge.call("application_target", 1)

    def test_server_selection_rejects_partial_settings_before_rails_fallback(self):
        from tools.git_host_recovery_common import native_recovery

        prefix = worker.NATIVE_PREFIX
        config = dict(DB_ENGINE="mysql", DB_SOCKET="/private/mysql", DB_NAME="redmine",
                      DB_USER="reader", DB_WRITER="writer")
        env = dict(REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR=str(self.locks),
                   REDMINE_GIT_SYNC_REGISTRY=str(self.registry),
                   REDMINE_GIT_SYNC_MIRROR_ROOT=str(self.mirror.parent))
        policy = broker.Policy(os.geteuid() + 1, os.geteuid(), os.getegid())
        invalid = [{k: v for k, v in config.items() if k != key} for key in config]
        invalid.extend([{"SQLITE_DB": str(self.database), "DRIVER_DIR": "/drivers"},
                        config | {"DRIVER_DIR": "/drivers"}])
        invalid.extend(config | change for change in ({"SQLITE_DB": str(self.database)}, {"DB_WRITER": "reader"},
                                                       {"DB_SOCKET": "relative"}, {"DB_USER": ""}, {"OTHER": "x"}))
        with patch.object(broker, "load_policy", return_value=policy), patch.object(worker, "MirrorRoot") as mirror:
            for fields in invalid:
                with patch.dict(os.environ, env | {prefix + k: v for k, v in fields.items()}, clear=True):
                    for start in (worker.Bridge, native_recovery):
                        with self.subTest(keys=sorted(fields)), self.assertRaises(worker.SyncError):
                            start()
            mirror.assert_not_called()
            with patch.dict(os.environ, env | {prefix + k: v for k, v in config.items()}, clear=True):
                self.assertEqual("writer", worker.Bridge().native.database.writer)
                roles = broker.Policy(os.geteuid() + 1, os.geteuid() + 2, os.getegid(), 2, os.geteuid())
                with patch.object(broker, "load_policy", return_value=roles), self.assertRaises(worker.SyncError):
                    worker.Bridge()

    def test_isolated_server_driver_requires_a_trusted_matching_package(self):
        from tools import git_host_rails_broker as rails

        flags = dict(isolated=1, no_site=1, dont_write_bytecode=1)
        runtime = SimpleNamespace(path=[], flags=SimpleNamespace(**flags))
        with (patch.object(worker, "sys", runtime), patch.object(rails, "_check_driver_tree") as verify,
              patch("importlib.util.find_spec") as lookup):
            for flag in flags:
                with patch.object(runtime.flags, flag, 0), self.assertRaises(worker.SyncError):
                    worker._isolated_driver("/drivers", "mysql")
            for path in ("", "/", "relative", "/etc/../drivers", "/drivers/"):
                with self.assertRaises(worker.SyncError):
                    worker._isolated_driver(path, "mysql")
            verify.assert_not_called()
            for result in (None, SimpleNamespace(origin="/other/pymysql/__init__.py")):
                lookup.return_value = result
                with self.assertRaises(worker.SyncError):
                    worker._isolated_driver("/drivers", "mysql")
                self.assertEqual([], runtime.path)
            lookup.return_value = SimpleNamespace(origin="/drivers/psycopg/__init__.py")
            for _ in range(2):
                worker._isolated_driver("/drivers", "postgresql")
            verify.assert_called_with(Path("/drivers"), "postgresql")
            self.assertEqual(["/drivers"], runtime.path)

    def test_invalid_history_and_metadata_are_rejected(self):
        with self.assertRaises(ValueError):
            _parse(b"bad\x00", 1)
        with self.assertRaises(ValueError):
            _heads("--- !ruby/object:Example\n", self.first, False)
