# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise native recovery with a real merge, Ed25519 grant and SQLite rollback."""

import json
import os
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

from python_tests import test_native_git_push as push
from python_tests import test_git_host_recovery as signed
from tools import git_host_recovery_apply as importer
from tools import git_host_recovery_binding_snapshot as snapshot
from tools import git_host_recovery_common as common
import python_core_git_links as locks
import python_core_git_recovery as recovery

AUDIT_SCHEMA = """
CREATE TABLE git_host_recovery_runs(id INTEGER PRIMARY KEY,git_host_connection_id,repository_id,
    deployment_id,nonce,grant_sha256 UNIQUE,signer_fingerprint,challenge,snapshot_before_sha256,
    snapshot_after_sha256,observation_sha256,ref,old_sha,target_sha,status,changeset_count,
    issue_link_count,issued_at,completed_at,created_at,updated_at,UNIQUE(deployment_id,nonce));
"""


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.repo = push.NativePushTest()
        self.addCleanup(self.repo.doCleanups)
        self.repo.setUp()
        self.db = self.repo.db
        self.db.executescript(AUDIT_SCHEMA)
        self.worker = self.repo.worker()
        self.assertEqual(1, self.worker.run_target(41, 10, 1)["completed"])
        self.head = push.extend(self.repo.work)
        self.root = self.repo.database.parent
        self.path = self.root / "grant"
        self.signer = signed.RecoveryGrantTest()
        self.signer.setUp()
        self.signer.config["repository_lock_dir"] = str(self.repo.locks)
        self.url = "sqlite3:" + str(self.repo.database)
        self.enterContext(patch.object(common, "_admin_identity", return_value=((1, 2), {})))
        self.enterContext(patch.object(common, "_admin_file", side_effect=self.admin_file))
        self.enterContext(patch.dict(os.environ, REDMINE_GIT_SYNC_NATIVE_SQLITE_DB=str(self.repo.database)))
        self.enterContext(patch.object(push.worker, "Bridge", return_value=self.worker.bridge))
        for module in (snapshot, importer):
            self.enterContext(patch.object(module, "rails_call", side_effect=AssertionError("Unexpected Rails call")))
        self.binding = self.capture()
        now = int(time.time())
        self.data = dict(self.signer.payload, connection_id=41, repository_id=10, project_id=5,
                         binding_sha256=self.binding["binding_sha256"], old_sha=self.repo.first,
                         target_sha=self.head, issued_at=now, expires_at=now + 300)
        common.write_private(self.path, self.signer.envelope(self.data))

    def admin_file(self, path):
        if path == common.VERIFIER_PATH:
            return json.dumps(self.signer.config).encode()
        self.assertEqual(common.LAUNCH_PATH, path)
        return json.dumps(dict(version=1, env=dict(DATABASE_URL=self.url))).encode()

    def capture(self):
        output = self.root / "state"
        snapshot.capture(41, 10, "e" * 32, output)
        return json.loads(output.read_bytes())["binding"]

    def apply(self):
        return importer.apply(41, 10, self.path, self.repo.registry, self.repo.mirror.parent)["status"]

    def unchanged(self):
        self.assertEqual([(self.repo.first,)], self.repo.rows("SELECT scmid FROM changesets"))
        self.assertEqual([(self.repo.first,)], self.repo.rows("SELECT git_host_checkpoint_sha FROM repositories"))
        self.assertEqual([(2,)], self.repo.rows("SELECT count(*) FROM changesets_issues"))
        self.assertFalse(self.repo.rows("SELECT 1 FROM git_host_recovery_runs"))

    def test_import_and_exact_replay(self):
        deliveries = self.repo.rows("SELECT * FROM git_host_deliveries")
        self.assertEqual(self.repo.first, self.binding["checkpoint_sha"])
        self.assertEqual("completed", self.apply())
        self.assertEqual("completed", self.apply())
        self.assertEqual([(self.head,)], self.repo.rows("SELECT git_host_checkpoint_sha FROM repositories"))
        self.assertEqual([(3, 1, "completed")], self.repo.rows(
            "SELECT changeset_count,issue_link_count,status FROM git_host_recovery_runs"))
        self.assertEqual(deliveries, self.repo.rows("SELECT * FROM git_host_deliveries"))
        self.assertEqual([(1,), (1,), (1,)], self.repo.rows("SELECT status_id FROM issues"))
        self.assertEqual([(4,)], self.repo.rows("SELECT count(*) FROM changesets"))

    def test_replay_needs_matching_audit_and_grant(self):
        self.apply()
        self.path.write_bytes(self.signer.envelope(dict(self.data, challenge="7"*32)))
        with self.assertRaises(ValueError):
            self.apply()
        self.path.write_bytes(self.signer.envelope(self.data))
        self.db.executescript("UPDATE git_host_recovery_runs SET observation_sha256='different';")
        with self.assertRaises(ValueError):
            self.apply()
        self.assertEqual([(1,)], self.repo.rows("SELECT count(*) FROM git_host_recovery_runs"))

    def test_later_webhook_supersedes_only_after_import(self):
        self.apply()
        push.git("commit", "--allow-empty", "-m", "Later", cwd=self.repo.work)
        push.git("push", "origin", "main", cwd=self.repo.work)
        new = push.git("rev-parse", "HEAD", cwd=self.repo.work)
        with self.assertRaises(common.SyncError):
            self.apply()
        delivery = self.repo.delivery(new)
        with self.assertRaises(ValueError):
            self.apply()
        worker = push.worker.Worker(self.worker.mapping, self.worker.mirrors, self.worker.bridge, push.worker.LocalGit())
        self.assertEqual(1, worker.run_target(41, 10, delivery)["completed"])
        self.assertEqual("superseded", self.apply())
        self.db.executescript("UPDATE git_host_deliveries SET processed_at='2001-01-01';")
        with self.assertRaises(ValueError):
            self.apply()
        self.assertEqual([(new,)], self.repo.rows("SELECT git_host_checkpoint_sha FROM repositories"))

    def test_block_pending_or_failed_delivery_during_preparation(self):
        def incoming(*args):
            self.repo.delivery(self.head)
            return read(*args)

        read = recovery.history
        with patch.object(recovery, "history", incoming), self.assertRaises(ValueError):
            self.apply()
        self.db.executescript("UPDATE git_host_deliveries SET sync_status='failed' WHERE sync_status='pending';")
        with self.assertRaises(ValueError):
            self.apply()
        self.unchanged()

    def test_grant_expiry_and_admin_rotation_roll_back_audit(self):
        real = recovery._import
        for change in ("expiry", "launch", "verifier", "grant"):
            with self.subTest(change=change):
                def mutate(*args):
                    real(*args)
                    if change == "expiry":
                        clock.return_value = self.data["expires_at"]
                    elif change == "launch":
                        self.url += ".new"
                    elif change == "verifier":
                        self.signer.config["key_id"] = "new"
                    else:
                        self.path.write_bytes(self.signer.envelope(dict(self.data, nonce="1"*32)))

                with patch.object(recovery, "_import", mutate), patch.object(
                        time, "time", return_value=self.data["issued_at"]) as clock:
                    with self.assertRaises((ValueError, common.SyncError)):
                        self.apply()
                self.url = "sqlite3:" + str(self.repo.database)
                self.signer.config["key_id"] = self.data["key_id"]
                self.unchanged()

    def test_wrong_target_binding_or_unsigned_bytes(self):
        for key, value in (("project_id", 6), ("binding_sha256", "1"*64), ("connection_id", 42),
                           ("ref", "refs/heads/other"), ("target_sha", "2"*40)):
            self.path.write_bytes(self.signer.envelope(dict(self.data, **{key: value})))
            with self.assertRaises((ValueError, common.SyncError)):
                self.apply()
        self.path.write_bytes(self.signer.envelope(self.data, signature=b"X"*64))
        with self.assertRaises(common.SyncError):
            self.apply()
        self.unchanged()

    def test_authorized_range_and_storage_limits(self):
        real = recovery.history
        with patch.object(recovery, "history", lambda *args: real(*args)[1:]), self.assertRaises(ValueError):
            self.apply()
        for variable in ("MAX_NEW", "MAX_STORED"):
            with patch.object(recovery, variable, 0), self.assertRaises(ValueError):
                self.apply()
        self.unchanged()

    def test_database_and_plugin_guards(self):
        for url in ("sqlite3:relative", self.url + "?flag=1", "postgres://example.invalid/db"):
            self.url = url
            with self.assertRaises(ValueError):
                self.apply()
        self.url = "sqlite3://" + str(self.repo.database)
        self.db.executescript("INSERT INTO schema_migrations VALUES('1-plugin');")
        with self.assertRaises(ValueError):
            self.apply()
        self.unchanged()

    def test_audit_failure_rolls_back(self):
        self.db.executescript("""CREATE TRIGGER change_delivery AFTER INSERT ON git_host_recovery_runs
            BEGIN UPDATE git_host_deliveries SET sync_status='failed'; END;""")
        with self.assertRaises(common.SyncError):
            self.apply()
        self.unchanged()
        self.assertEqual([("completed",)], self.repo.rows("SELECT sync_status FROM git_host_deliveries"))

    def test_native_lock_requires_admin_parent_and_matching_path(self):
        with patch.object(locks, "RECOVERY", self.root / "state"), patch.object(
                common, "VERIFIER_PATH", self.root / "state"):
            with self.assertRaises(ValueError):
                locks._directory(self.repo.locks)
            self.signer.config["repository_lock_dir"] = str(self.root / "other")
            with self.assertRaises(ValueError):
                locks._directory(self.repo.locks)

    def test_intermediate_commit_required_for_import_and_replay(self):
        save = recovery.save

        def incomplete(db, repo, revisions, ref, target):
            # Preserve the row count and the target while silently losing an intermediate SHA.
            changed = {revisions[0].sha: "1"*40}
            altered = [replace(row, sha=changed.get(row.sha, row.sha),
                               parents=tuple(changed.get(p, p) for p in row.parents)) for row in revisions]
            save(db, repo, altered, ref, target)

        with patch.object(recovery, "save", incomplete), self.assertRaises(ValueError):
            self.apply()
        self.unchanged()
        self.apply()
        with self.db:
            self.db.execute("DELETE FROM changesets WHERE scmid NOT IN (?,?)", (self.head, self.repo.first))
        with self.assertRaises(ValueError):
            self.apply()

    def test_head_change_after_save_rolls_back(self):
        real = recovery._import

        def moved(*args):
            real(*args)
            push.git("commit", "--allow-empty", "-m", "Concurrent", cwd=self.repo.work)
            push.git("push", "origin", "main", cwd=self.repo.work)

        with patch.object(recovery, "_import", moved), self.assertRaises(common.SyncError):
            self.apply()
        self.unchanged()

    def test_invalid_native_configuration_cannot_fall_back(self):
        with patch.object(push.worker, "Bridge") as bridge:
            bridge.return_value.native = None
            with self.assertRaises(common.SyncError):
                self.apply()
        self.unchanged()

    def test_mirror_busy_cannot_write(self):
        with push.worker.mirror_import_lock(self.repo.mirror), self.assertRaises(common.SyncError):
            self.apply()
        self.unchanged()
