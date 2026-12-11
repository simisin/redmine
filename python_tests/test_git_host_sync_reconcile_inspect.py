# SPDX-License-Identifier: GPL-2.0-or-later
"""Read-only operator inspection of one trusted Git mirror."""

import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tools import git_host_sync_reconcile_inspect as inspector
from tools import git_host_sync_worker as worker


class FakeBridge:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = []

    def call(self, command, *args, deadline=None):
        self.calls.append((command, args, deadline))
        return self.payloads.pop(0)


class GitHostSyncReconcileInspectTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.private = self.root / "private"
        self.private.mkdir(mode=0o700)
        self.registry = self.private / "registry.json"
        self.mirror_root = self.root / "mirrors"
        self.mirror_root.mkdir(mode=0o750)
        self.mirror = self.mirror_root / "project.git"
        self.work = self.root / "work"
        self.git("init", "--bare", str(self.mirror))
        self.git("init", str(self.work))
        self.git("config", "user.email", "test@example.invalid", cwd=self.work)
        self.git("config", "user.name", "Test", cwd=self.work)
        self.git("checkout", "-b", "main", cwd=self.work)
        (self.work / "file.txt").write_text("one\n", encoding="utf-8")
        self.git("add", "file.txt", cwd=self.work)
        self.git("commit", "-m", "one", cwd=self.work)
        self.first = self.git("rev-parse", "HEAD", cwd=self.work)
        self.git("remote", "add", "origin", str(self.mirror), cwd=self.work)
        self.git("push", "origin", "main", cwd=self.work)
        (self.work / "file.txt").write_text("two\n", encoding="utf-8")
        self.git("commit", "-am", "two", cwd=self.work)
        self.second = self.git("rev-parse", "HEAD", cwd=self.work)
        self.git("push", "origin", "main", cwd=self.work)
        self.registry.write_text(
            json.dumps({"version": 1, "repositories": {"17": str(self.mirror)}}),
            encoding="utf-8",
        )
        self.registry.chmod(0o600)
        owner = os.geteuid() + 1
        patch = mock.patch.object(
            inspector, "MirrorRoot",
            side_effect=lambda root: worker.MirrorRoot(root, worker_uid=owner),
        )
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["/usr/bin/git", *args], cwd=cwd, capture_output=True,
            text=True, check=True,
        ).stdout.strip()

    def payload(self, checkpoint=None, *, work=False, cursor=3):
        return {
            "connection_id": 41, "repository_id": 17, "provider": "github",
            "identity": "a" * 64,
            "checkpoint_ref": "refs/heads/main" if checkpoint else None,
            "checkpoint_sha": checkpoint, "delivery_cursor": cursor,
            "work_present": work,
        }

    def inspect(self, payloads):
        bridge = FakeBridge(payloads)
        result = inspector.inspect_one(
            41, 17, self.registry, self.mirror_root, bridge=bridge,
            git=worker.LocalGit(),
        )
        self.assertEqual(2, len(bridge.calls))
        self.assertTrue(all(call[0] == "inspect" and call[1] == (41, 17) for call in bridge.calls))
        return result

    def test_equal_ahead_uninitialized_and_pending_are_historical(self):
        for checkpoint, work, expected in (
            (self.second, False, "up_to_date_at_mirror"),
            (self.first, False, "possible_missed_event"),
            (None, False, "uninitialized"),
            (self.first, True, "queued_work"),
        ):
            with self.subTest(expected=expected):
                result = self.inspect([self.payload(checkpoint, work=work)] * 2)
                self.assertEqual(expected, result["status"])
                self.assertTrue(result["historical"])
                self.assertFalse(result["authoritative"])
                self.assertEqual(self.second, result["mirror_head_sha"])
        self.assertEqual(
            self.inspect([self.payload(self.first)] * 2),
            self.inspect([self.payload(self.first)] * 2),
        )

    def test_canonical_ids_fail_before_registry_or_bridge(self):
        for value in ("0", "01", "-1", "+1", " 1", "1 ", "1.0", "\u0661", "9223372036854775808"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(worker.SyncError, "invalid_id"):
                    inspector.parse_id(value)
        with mock.patch.object(inspector, "inspect_one") as inspect:
            for value in ("01", "+1", "\u0661", "9223372036854775808"):
                self.assertEqual(2, inspector.main([value, "17"]))
            inspect.assert_not_called()

    def test_changed_database_sample_and_bad_history_fail_closed(self):
        with self.assertRaisesRegex(worker.SyncError, "observation_changed"):
            self.inspect([self.payload(self.first), self.payload(self.first, cursor=4)])
        self.git("checkout", "--orphan", "unrelated", cwd=self.work)
        self.git("commit", "--allow-empty", "-m", "unrelated", cwd=self.work)
        unrelated = self.git("rev-parse", "HEAD", cwd=self.work)
        self.git("--git-dir", str(self.mirror), "fetch", str(self.work), "HEAD")
        with self.assertRaisesRegex(worker.SyncError, "not_ancestor"):
            self.inspect([self.payload(unrelated)] * 2)
        self.git("--git-dir", str(self.mirror), "branch", "other", self.first)
        with self.assertRaisesRegex(worker.SyncError, "ref_missing"):
            self.inspect([self.payload(self.first)] * 2)

    def test_local_locks_and_unsafe_registry_fail_closed(self):
        with worker.single_worker_lock(self.registry):
            with self.assertRaises(worker.WorkerBusy):
                self.inspect([self.payload(self.first)] * 2)
        with worker.mirror_import_lock(self.mirror):
            with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
                self.inspect([self.payload(self.first)] * 2)
        self.registry.chmod(0o644)
        with self.assertRaisesRegex(worker.SyncError, "registry_unavailable"):
            self.inspect([self.payload(self.first)] * 2)

    def test_symlink_mirror_and_network_calls_are_rejected(self):
        alias = self.mirror_root / "alias.git"
        alias.symlink_to(self.mirror, target_is_directory=True)
        self.registry.write_text(
            json.dumps({"version": 1, "repositories": {"17": str(alias)}}),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
            self.inspect([self.payload(self.first)] * 2)
        self.registry.write_text(
            json.dumps({"version": 1, "repositories": {"17": str(self.mirror)}}),
            encoding="utf-8",
        )
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network attempted")):
            self.assertEqual(
                "possible_missed_event",
                self.inspect([self.payload(self.first)] * 2)["status"],
            )

    def test_expired_deadline_does_not_start_bridge_or_git(self):
        bridge = FakeBridge([self.payload(self.first)] * 2)
        with self.assertRaisesRegex(worker.SyncError, "timeout"):
            inspector.inspect_one(
                41, 17, self.registry, self.mirror_root,
                bridge=bridge, deadline=time.monotonic() - 1,
            )
        self.assertEqual([], bridge.calls)

    def test_bridge_error_after_deadline_is_normalized(self):
        class SlowBridge:
            def call(self, *_args, **_kwargs):
                time.sleep(0.02)
                raise worker.SyncError("bridge_failed")

        with self.assertRaisesRegex(worker.SyncError, "timeout"):
            inspector.inspect_one(
                41, 17, self.registry, self.mirror_root,
                bridge=SlowBridge(), deadline=time.monotonic() + 0.01,
            )

    def test_git_error_after_deadline_is_normalized(self):
        class SlowGit(worker.LocalGit):
            def check_capacity(self, *_args, **_kwargs):
                time.sleep(0.02)
                raise worker.SyncError("git_failed")

        with self.assertRaisesRegex(worker.SyncError, "timeout"):
            inspector.inspect_one(
                41, 17, self.registry, self.mirror_root,
                bridge=FakeBridge([self.payload(self.first)] * 2),
                git=SlowGit(), deadline=time.monotonic() + 0.01,
            )

    def test_cli_output_is_bounded(self):
        with mock.patch.dict(os.environ, {
            "REDMINE_GIT_SYNC_REGISTRY": str(self.registry),
            "REDMINE_GIT_SYNC_MIRROR_ROOT": str(self.mirror_root),
        }), mock.patch.object(inspector, "inspect_one", return_value={"padding": "x" * 5000}), \
                mock.patch("builtins.print") as output:
            self.assertEqual(2, inspector.main(["41", "17"]))
            self.assertEqual("Git sync inspection failed: output_exceeded", output.call_args.args[0])
