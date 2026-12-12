# SPDX-License-Identifier: GPL-2.0-or-later
"""Boundary tests for the owner-operated, local-only Git sync worker."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tools import git_host_sync_worker as worker
from tools import git_host_mirror_update as updater


class GitHostSyncWorkerTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.private = self.root / "private"
        self.private.mkdir(mode=0o700)
        self.registry = self.private / "registry.json"
        self.mirror_root = self.root / "mirrors"
        self.mirror_root.mkdir(mode=0o750)

    def write_registry(self, repositories):
        self.registry.write_text(
            json.dumps({"version": 1, "repositories": repositories}), encoding="utf-8"
        )
        self.registry.chmod(0o600)

    def run_git(self, *args, cwd=None):
        return subprocess.run(
            ["/usr/bin/git", *args], cwd=cwd, capture_output=True,
            text=True, check=True,
        ).stdout.strip()

    def make_mirror(self):
        mirror = self.mirror_root / "project.git"
        self.run_git("init", "--bare", str(mirror))
        work = self.root / "work"
        self.run_git("init", str(work))
        self.run_git("config", "user.email", "test@example.invalid", cwd=work)
        self.run_git("config", "user.name", "Test", cwd=work)
        self.run_git("checkout", "-b", "main", cwd=work)
        (work / "file.txt").write_text("one\n", encoding="utf-8")
        self.run_git("add", "file.txt", cwd=work)
        self.run_git("commit", "-m", "one", cwd=work)
        first = self.run_git("rev-parse", "HEAD", cwd=work)
        self.run_git("remote", "add", "origin", str(mirror), cwd=work)
        self.run_git("push", "origin", "main", cwd=work)
        (work / "file.txt").write_text("two\n", encoding="utf-8")
        self.run_git("commit", "-am", "two", cwd=work)
        second = self.run_git("rev-parse", "HEAD", cwd=work)
        self.run_git("push", "origin", "main", cwd=work)
        return mirror, work, first, second

    def test_registry_requires_private_file_and_rejects_duplicate_keys(self):
        self.write_registry({"17": str(self.mirror_root / "project.git")})
        self.assertEqual(
            {17: self.mirror_root / "project.git"}, worker.read_registry(self.registry)
        )
        self.registry.chmod(0o644)
        with self.assertRaises(worker.SyncError):
            worker.read_registry(self.registry)
        self.registry.write_text(
            '{"version":1,"repositories":{"17":"/a","17":"/b"}}',
            encoding="utf-8",
        )
        self.registry.chmod(0o600)
        with self.assertRaises(worker.SyncError):
            worker.read_registry(self.registry)
        alias = self.private / "alias.json"
        alias.symlink_to(self.registry)
        with self.assertRaises(worker.SyncError):
            worker.read_registry(alias)
        self.registry.write_text(
            '{"version":1,"repositories":{"17":"/mirror/\\ud800"}}',
            encoding="utf-8",
        )
        with self.assertRaises(worker.SyncError):
            worker.read_registry(self.registry)

    def test_single_worker_lock_rejects_overlap_and_unsafe_mode(self):
        self.write_registry({})
        with worker.single_worker_lock(self.registry):
            with self.assertRaises(worker.WorkerBusy):
                with worker.single_worker_lock(self.registry):
                    pass
        lock = self.private / ".git_host_sync_worker.lock"
        self.assertEqual(0o600, lock.stat().st_mode & 0o777)
        lock.chmod(0o666)
        with self.assertRaises(worker.SyncError):
            with worker.single_worker_lock(self.registry):
                pass

    def test_inspect_bridge_requires_exact_ids_schema_and_remaining_budget(self):
        payload = {
            "connection_id": 41, "repository_id": 17, "provider": "github",
            "identity": "a" * 64, "checkpoint_ref": "refs/heads/main",
            "checkpoint_sha": "b" * 40, "delivery_cursor": 3,
            "work_present": False,
        }
        bridge = worker.Bridge()
        with mock.patch.object(worker, "run_bounded", return_value=(0, json.dumps(payload).encode() + b"\n")) as run:
            self.assertEqual(payload, bridge.call("inspect", 41, 17, deadline=time.monotonic() + 1))
            argv = run.call_args.args[0]
            self.assertEqual(["inspect", "41", "17"], argv[-3:])
            self.assertLessEqual(run.call_args.kwargs["timeout"], 1)
        for bad in (0, -1, worker.MAX_ID + 1, True, "41", 1.0):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
                    bridge.call("inspect", bad, 17)
        for changes in (
            {"connection_id": 42}, {"repository_id": 18},
            {"work_present": 0}, {"provider": []},
            {"checkpoint_sha": None}, {"delivery_cursor": True},
            {"unexpected": "value"},
        ):
            with self.subTest(changes=changes):
                invalid = {**payload, **changes}
                with mock.patch.object(worker, "run_bounded", return_value=(0, json.dumps(invalid).encode() + b"\n")):
                    with self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
                        bridge.call("inspect", 41, 17)
        with mock.patch.object(worker, "run_bounded") as run:
            with self.assertRaisesRegex(worker.SyncError, "timeout"):
                bridge.call("inspect", 41, 17, deadline=time.monotonic() - 1)
            run.assert_not_called()

    def test_mirror_path_owner_root_and_symlink_checks(self):
        mirror = self.mirror_root / "project.git"
        self.run_git("init", "--bare", str(mirror))
        mirrors = worker.MirrorRoot(self.mirror_root, worker_uid=os.geteuid() + 1)
        self.assertEqual(mirror, mirrors.validate(mirror))
        with self.assertRaises(worker.SyncError):
            mirrors.validate(self.root / "outside")
        alias = self.mirror_root / "alias.git"
        alias.symlink_to(mirror, target_is_directory=True)
        with self.assertRaises(worker.SyncError):
            mirrors.validate(alias)
        mirror.chmod(0o770)
        with self.assertRaises(worker.SyncError):
            mirrors.validate(mirror)
        mirror.chmod(0o750)
        (mirror / "objects").rename(mirror / "objects-real")
        (mirror / "objects").symlink_to(mirror / "objects-real", target_is_directory=True)
        with self.assertRaises(worker.SyncError):
            mirrors.validate(mirror)
        (mirror / "objects").unlink()
        (mirror / "objects-real").rename(mirror / "objects")
        alternates = mirror / "objects" / "info" / "alternates"
        alternates.write_text("/outside\n", encoding="utf-8")
        with self.assertRaises(worker.SyncError):
            mirrors.validate(mirror)
        alternates.unlink()
        with self.assertRaises(worker.SyncError):
            worker.MirrorRoot(self.mirror_root)
        with self.assertRaises(worker.SyncError):
            worker.MirrorRoot(self.mirror_root, worker_uid=0)

    def test_local_git_requires_exact_sole_head_and_checkpoint_ancestry(self):
        mirror, work, first, second = self.make_mirror()
        mirrors = worker.MirrorRoot(self.mirror_root, worker_uid=os.geteuid() + 1)
        mirror = mirrors.validate(mirror)
        git = worker.LocalGit()
        git.check_capacity(mirror)
        git.verify_push(mirror, "refs/heads/main", second)
        git.verify_push(mirror, "refs/heads/main", second, "refs/heads/main", first)
        git.verify_push(mirror, "refs/heads/main", second, before=first)
        git.verify_push(mirror, "refs/heads/main", second, before="0" * 40)
        with self.assertRaisesRegex(worker.SyncError, "head_mismatch"):
            git.verify_push(mirror, "refs/heads/main", first)
        with self.assertRaisesRegex(worker.SyncError, "ref_missing"):
            git.verify_push(mirror, "refs/heads/missing", first)
        with self.assertRaisesRegex(worker.SyncError, "commit_missing"):
            git.verify_push(mirror, "refs/heads/main", "f" * 40)
        self.run_git("checkout", "--orphan", "other", cwd=work)
        self.run_git("commit", "--allow-empty", "-m", "other", cwd=work)
        unrelated = self.run_git("rev-parse", "HEAD", cwd=work)
        self.run_git("push", "origin", "other", cwd=work)
        with self.assertRaisesRegex(worker.SyncError, "ref_missing"):
            git.verify_push(mirror, "refs/heads/main", second)
        self.run_git("push", "origin", "--delete", "other", cwd=work)
        with self.assertRaisesRegex(worker.SyncError, "not_ancestor"):
            git.verify_push(
                mirror, "refs/heads/main", second, "refs/heads/main", unrelated
            )
        with self.assertRaisesRegex(worker.SyncError, "not_ancestor"):
            git.verify_push(mirror, "refs/heads/main", second, before=unrelated)
        with self.assertRaisesRegex(worker.SyncError, "not_ancestor"):
            git.verify_push(
                mirror, "refs/heads/main", second, "refs/heads/other", first
            )

    def test_replace_refs_and_grafts_cannot_forge_checkpoint_ancestry(self):
        mirror, work, _, second = self.make_mirror()
        self.run_git("checkout", "--orphan", "unrelated", cwd=work)
        self.run_git("commit", "--allow-empty", "-m", "unrelated", cwd=work)
        unrelated = self.run_git("rev-parse", "HEAD", cwd=work)
        self.run_git("--git-dir", str(mirror), "fetch", str(work), "HEAD")
        self.run_git("--git-dir", str(mirror), "update-ref", "refs/heads/main", unrelated)
        self.run_git("--git-dir", str(mirror), "replace", "--graft", unrelated, second)
        git = worker.LocalGit()
        with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
            git.check_capacity(mirror)
        with self.assertRaisesRegex(worker.SyncError, "not_ancestor"):
            git.verify_push(mirror, "refs/heads/main", unrelated, "refs/heads/main", second)
        self.run_git("--git-dir", str(mirror), "pack-refs", "--all")
        with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
            git.check_capacity(mirror)
        self.run_git("--git-dir", str(mirror), "replace", "-d", unrelated)
        grafts = mirror / "info" / "grafts"
        grafts.write_text(f"{unrelated} {second}\n", encoding="ascii")
        with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
            git.check_capacity(mirror)

    def test_mirror_update_helper_uses_same_lock_and_rejects_rewrites(self):
        mirror, work, _, second = self.make_mirror()
        (work / "file.txt").write_text("three\n", encoding="utf-8")
        self.run_git("commit", "-am", "three", cwd=work)
        third = self.run_git("rev-parse", "HEAD", cwd=work)
        self.run_git("--git-dir", str(mirror), "fetch", str(work), "HEAD")

        with worker.mirror_import_lock(mirror):
            with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
                updater.advance_head(mirror, "refs/heads/main", third)
        self.assertTrue(updater.advance_head(mirror, "refs/heads/main", third))
        self.assertFalse(updater.advance_head(mirror, "refs/heads/main", third))
        with self.assertRaisesRegex(worker.SyncError, "not_ancestor"):
            updater.advance_head(mirror, "refs/heads/main", second)

    def test_capacity_limit_is_fail_closed(self):
        git = worker.LocalGit()
        with mock.patch.object(git, "_run", side_effect=[
            (0, "true\n"), (0, ""), (0, "a\n" * (worker.MAX_REFS + 1)),
        ]):
            with self.assertRaisesRegex(worker.SyncError, "capacity_exceeded"):
                git.check_capacity(Path("/unused"))
        with mock.patch.object(git, "_run", side_effect=[
            (0, "true\n"), (0, ""), (0, "a\n"),
            (0, str(worker.MAX_COMMITS + 1) + "\n"),
        ]):
            with self.assertRaisesRegex(worker.SyncError, "capacity_exceeded"):
                git.check_capacity(Path("/unused"))

    def test_cloud_pushes_import_with_repository_checkpoint(self):
        mirror, _, previous, current = self.make_mirror()

        class FakeBridge:
            def __init__(self, provider):
                self.calls = []
                self.provider = provider

            def call(self, command, *args):
                self.calls.append((command, *args))
                if command == "list":
                    return {
                        "pending": [{
                            "id": 7, "connection_id": 3, "repository_id": 2,
                            "provider": self.provider,
                            "ref": "refs/heads/main", "before": previous,
                            "after": current, "checkpoint_ref": "refs/heads/main",
                            "checkpoint_sha": previous,
                        }],
                        "repositories": [], "next_pending_cursor": None,
                        "next_repository_cursor": None,
                    }
                if command == "import" and args == (7, previous):
                    return {"status": "completed"}
                raise AssertionError("Unexpected bridge command")

        class FakeMirrors:
            def validate(self, path):
                return path

        for provider in ("gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                bridge = FakeBridge(provider)
                instance = worker.Worker(
                    {2: mirror}, FakeMirrors(), bridge, worker.LocalGit(),
                )
                self.assertEqual(1, instance.run()["completed"])
                self.assertIn(("import", 7, previous), bridge.calls)
                self.assertEqual(("refs/heads/main", current), instance.checkpoints[2])

    def test_cloud_force_pushes_do_not_reach_import(self):
        mirror, work, _, previous = self.make_mirror()
        self.run_git("checkout", "--orphan", "rewritten", cwd=work)
        self.run_git("commit", "--allow-empty", "-m", "rewritten", cwd=work)
        rewritten = self.run_git("rev-parse", "HEAD", cwd=work)
        self.run_git("push", "origin", "+HEAD:main", cwd=work)

        class FakeBridge:
            def __init__(self, provider):
                self.calls = []
                self.provider = provider

            def call(self, command, *args):
                self.calls.append((command, *args))
                if command == "list":
                    return {
                        "pending": [{
                            "id": 7, "connection_id": 3, "repository_id": 2,
                            "provider": self.provider,
                            "ref": "refs/heads/main", "before": previous,
                            "after": rewritten, "checkpoint_ref": None,
                            "checkpoint_sha": None,
                        }],
                        "repositories": [], "next_pending_cursor": None,
                        "next_repository_cursor": None,
                    }
                if command == "satisfy":
                    return {"status": "pending"}
                if command == "fail":
                    return {"status": "failed"}
                raise AssertionError("Import or reconciliation must not run")

        class FakeMirrors:
            def validate(self, path):
                return path

        for provider in ("gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                bridge = FakeBridge(provider)
                result = worker.Worker(
                    {2: mirror}, FakeMirrors(), bridge, worker.LocalGit(),
                ).run()
                self.assertEqual(1, result["failed"])
                self.assertIn(("fail", 7, "not_ancestor"), bridge.calls)
                self.assertFalse(any(call[0] == "import" for call in bridge.calls))

    def test_bounded_process_kills_group_and_limits_output(self):
        with self.assertRaisesRegex(worker.SyncError, "capacity_exceeded"):
            worker.run_bounded(
                [sys.executable, "-c", "print('x' * 10000)"],
                timeout=2, output_limit=100, memory_limit=256 * 1024**2,
                failure_code="git_failed",
            )
        marker = self.root / "late-marker"
        child = (
            "import pathlib,sys,time;time.sleep(0.5);"
            "pathlib.Path(sys.argv[1]).write_text('late')"
        )
        parent = (
            "import subprocess,sys,time;"
            f"subprocess.Popen([sys.executable,'-c',{child!r},sys.argv[1]]);"
            "time.sleep(10)"
        )
        with self.assertRaisesRegex(worker.SyncError, "timeout"):
            worker.run_bounded(
                [sys.executable, "-c", parent, str(marker)],
                timeout=0.1, output_limit=100, memory_limit=256 * 1024**2,
                failure_code="git_failed",
            )
        time.sleep(0.7)
        self.assertFalse(marker.exists())

    def test_preexec_failure_has_sanitized_worker_error(self):
        with mock.patch.object(worker.resource, "setrlimit", side_effect=ValueError("private detail")):
            with self.assertRaisesRegex(worker.SyncError, "git_failed"):
                worker.run_bounded(
                    [sys.executable, "-c", "pass"], timeout=1,
                    output_limit=100, memory_limit=256 * 1024**2,
                    failure_code="git_failed",
                )

    def test_malformed_ref_fails_without_unicode_traceback(self):
        with self.assertRaisesRegex(worker.SyncError, "ref_missing"):
            worker.LocalGit().verify_push(Path("/unused"), "refs/heads/\ud800", "a" * 40)
        with self.assertRaisesRegex(worker.SyncError, "ref_missing"):
            worker.LocalGit().verify_push(Path("/unused"), "refs/heads/main\x00bad", "a" * 40)
        with self.assertRaisesRegex(worker.SyncError, "commit_missing"):
            worker.LocalGit().verify_push(Path("/unused"), "refs/heads/main", "bad")

    def test_bridge_list_contract_and_fixed_argv(self):
        payload = {
            "pending": [{"id": 1, "connection_id": 3, "repository_id": 2,
                         "provider": "github", "ref": "refs/heads/main",
                         "before": None, "after": "a" * 40,
                         "checkpoint_ref": None, "checkpoint_sha": None}],
            "repositories": [], "next_pending_cursor": None,
            "next_repository_cursor": None,
        }
        with mock.patch.dict(
            os.environ,
            {"GIT_PROTOCOL": "ext", "GIT_GRAFT_FILE": "/untrusted/grafts"},
        ), mock.patch.object(
            worker, "run_bounded", return_value=(0, json.dumps(payload).encode() + b"\n")
        ) as run:
            self.assertEqual(payload, worker.Bridge().call("list", 0, 0))
            argv = run.call_args.args[0]
            environment = run.call_args.kwargs["env"]
            self.assertNotIn("GIT_PROTOCOL", environment)
            self.assertNotIn("GIT_GRAFT_FILE", environment)
            self.assertEqual("1", environment["GIT_NO_LAZY_FETCH"])
            self.assertEqual("1", environment["GIT_NO_REPLACE_OBJECTS"])
            self.assertEqual("never", environment["GIT_CONFIG_VALUE_0"])
            self.assertEqual(
                [str(worker.RAILS), "runner", str(worker.BRIDGE), "list", "0", "0"], argv
            )
        checkpoint = payload["pending"][0].pop("checkpoint_ref")
        with mock.patch.object(
            worker, "run_bounded", return_value=(0, json.dumps(payload).encode() + b"\n")
        ), self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
            worker.Bridge().call("list", 0, 0)
        payload["pending"][0]["checkpoint_ref"] = checkpoint
        before = payload["pending"][0].pop("before")
        with mock.patch.object(worker, "run_bounded", return_value=(0, json.dumps(payload).encode() + b"\n")):
            with self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
                worker.Bridge().call("list", 0, 0)
        payload["pending"][0]["before"] = before
        payload["pending"][0]["before"] = "not-a-sha"
        with mock.patch.object(worker, "run_bounded", return_value=(0, json.dumps(payload).encode() + b"\n")):
            with self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
                worker.Bridge().call("list", 0, 0)
        payload["pending"][0]["before"] = before
        payload["next_pending_cursor"] = 1
        with mock.patch.object(worker, "run_bounded", return_value=(0, json.dumps(payload).encode() + b"\n")):
            with self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
                worker.Bridge().call("list", 0, 0)
        payload["next_pending_cursor"] = None
        payload["pending"][0]["checkpoint_ref"] = "refs/heads/main"
        with mock.patch.object(worker, "run_bounded", return_value=(0, json.dumps(payload).encode() + b"\n")):
            with self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
                worker.Bridge().call("list", 0, 0)

        payload["pending"][0]["checkpoint_ref"] = None
        payload["pending"][0]["provider"] = "unknown"
        with mock.patch.object(worker, "run_bounded", return_value=(0, json.dumps(payload).encode() + b"\n")):
            with self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
                worker.Bridge().call("list", 0, 0)

    def test_target_bridge_requires_exact_non_authoritative_schema(self):
        payload = {
            "status": "ready", "connection_id": 3, "repository_id": 2,
            "delivery_id": 7, "provider": "github", "ref": "refs/heads/main",
            "before": None, "after": "b" * 40, "checkpoint_ref": None,
            "checkpoint_sha": None, "identity": "a" * 64,
            "observed_at": "2026-12-12T00:00:00Z", "authoritative": False,
        }
        bridge = worker.Bridge()
        with mock.patch.object(worker, "run_bounded", return_value=(0, json.dumps(payload).encode() + b"\n")) as run:
            self.assertEqual(payload, bridge.call("target", 3, 2, 7))
            self.assertEqual(["target", "3", "2", "7"], run.call_args.args[0][-4:])
        for bad in (0, -1, worker.MAX_ID + 1, True, "7", 1.0):
            with self.subTest(bad=bad), self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
                bridge.call("target", 3, 2, bad)
        for change in (
            {"status": "completed"}, {"connection_id": 4},
            {"repository_id": 4}, {"delivery_id": 8},
            {"provider": "unknown"}, {"provider": []}, {"after": "0" * 40},
            {"before": "a" * 40}, {"checkpoint_ref": "refs/heads/other"},
            {"identity": "not-a-digest"}, {"observed_at": "invalid"},
            {"authoritative": True}, {"remote_url": "https://example.invalid/secret"},
        ):
            with self.subTest(change=change):
                invalid = {**payload, **change}
                with mock.patch.object(worker, "run_bounded", return_value=(0, json.dumps(invalid).encode() + b"\n")):
                    with self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
                        bridge.call("target", 3, 2, 7)

    def test_next_bridge_requires_exact_empty_or_target_schema(self):
        payload = {
            "status": "ready", "connection_id": 3, "repository_id": 2,
            "delivery_id": 7, "provider": "github", "ref": "refs/heads/main",
            "before": None, "after": "b" * 40, "checkpoint_ref": "refs/heads/main",
            "checkpoint_sha": "c" * 40, "identity": "a" * 64,
            "observed_at": "2026-12-12T00:00:00Z", "authoritative": False,
        }
        bridge = worker.Bridge()
        for response in ({"status": "empty"}, {**payload, "already_imported": False},
                         {**payload, "already_imported": True}):
            with self.subTest(response=response["status"]):
                with mock.patch.object(worker, "run_bounded", return_value=(0, json.dumps(response).encode() + b"\n")) as run:
                    self.assertEqual(response, bridge.call("next", 3, 2))
                    self.assertEqual(["next", "3", "2"], run.call_args.args[0][-3:])
        for response in ({"status": "empty", "extra": 1}, payload,
                         {**payload, "already_imported": 1},
                         {**payload, "already_imported": False, "extra": 1},
                         {**payload, "already_imported": False, "delivery_id": True},
                         {**payload, "already_imported": False, "repository_id": 4}):
            with self.subTest(response=response):
                with mock.patch.object(worker, "run_bounded", return_value=(0, json.dumps(response).encode() + b"\n")):
                    with self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
                        bridge.call("next", 3, 2)
        for bad in (0, True, "3", worker.MAX_ID + 1):
            with self.subTest(bad=bad), self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
                bridge.call("next", bad, 2)

    def test_targeted_worker_refuses_changed_expected_target_before_import(self):
        payload = {
            "status": "ready", "connection_id": 3, "repository_id": 2,
            "delivery_id": 7, "provider": "github", "ref": "refs/heads/main",
            "before": None, "after": "b" * 40, "checkpoint_ref": "refs/heads/main",
            "checkpoint_sha": "c" * 40, "identity": "a" * 64,
            "observed_at": "2026-12-12T00:00:00Z", "authoritative": False,
        }

        class BridgeStub:
            def call(self, command, *ids):
                self.test_case.assertEqual(("target", 3, 2, 7), (command, *ids))
                return payload

        bridge = BridgeStub()
        bridge.test_case = self
        instance = worker.Worker({}, object(), bridge, object())
        with mock.patch.object(instance, "_pending", side_effect=AssertionError("import called")):
            with self.assertRaisesRegex(worker.SyncError, "target_changed"):
                instance.run_target(3, 2, 7, expected_target={**payload, "after": "d" * 40})

    def test_targeted_worker_processes_only_selected_delivery_for_each_provider(self):
        mirror, _, previous, current = self.make_mirror()

        class FakeBridge:
            def __init__(self, provider):
                self.calls = []
                self.provider = provider

            def call(self, command, *args):
                self.calls.append((command, *args))
                if command == "target" and args == (3, 2, 7):
                    return {
                        "status": "ready", "connection_id": 3,
                        "repository_id": 2, "delivery_id": 7,
                        "provider": self.provider, "ref": "refs/heads/main",
                        "before": None if self.provider == "github" else previous,
                        "after": current, "checkpoint_ref": "refs/heads/main",
                        "checkpoint_sha": previous, "identity": "a" * 64,
                        "observed_at": "2026-12-12T00:00:00Z", "authoritative": False,
                    }
                if command == "import" and args == (7, previous):
                    return {"status": "completed"}
                raise AssertionError("Targeted mode must not touch another delivery")

        class FakeMirrors:
            def validate(self, path):
                return path

        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                bridge = FakeBridge(provider)
                instance = worker.Worker({2: mirror}, FakeMirrors(), bridge, worker.LocalGit())
                self.assertEqual(
                    {"completed": 1, "retrying": 0, "failed": 0,
                     "reconciled": 0, "errors": 0},
                    instance.run_target(3, 2, 7),
                )
                self.assertEqual([("target", 3, 2, 7), ("import", 7, previous)], bridge.calls)

    def test_targeted_worker_refuses_stale_target_without_other_delivery_effects(self):
        class FakeBridge:
            def __init__(self):
                self.calls = []

            def call(self, command, *args):
                self.calls.append((command, *args))
                raise worker.SyncError("bridge_failed")

        bridge = FakeBridge()
        instance = worker.Worker({}, object(), bridge, object())
        with self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
            instance.run_target(3, 2, 7)
        self.assertEqual([("target", 3, 2, 7)], bridge.calls)
        self.assertEqual((0, 0, 0), (instance.completed, instance.retrying, instance.failed))

    def test_targeted_cli_requires_three_canonical_ids(self):
        for values in (
            ["--delivery-id", "7"],
            ["--connection-id", "03", "--repository-id", "2", "--delivery-id", "7"],
            ["--connection-id", "3", "--repository-id", "2", "--delivery-id", "0"],
        ):
            with self.subTest(values=values), mock.patch.object(sys, "argv", ["worker", *values]):
                with mock.patch("builtins.print") as output:
                    self.assertEqual(2, worker.main())
                    self.assertIn("target_invalid", str(output.call_args_list))

    def test_worker_pages_retries_without_unsigned_reconciliation(self):
        pending = [
            {"id": index, "connection_id": 3, "repository_id": 2,
             "provider": "github", "ref": "refs/heads/main", "before": None,
             "after": ("b" if index == 3 else "a") * 40,
             "checkpoint_ref": None, "checkpoint_sha": None}
            for index in range(1, 102)
        ]

        class FakeBridge:
            def __init__(self):
                self.calls = []

            def call(self, command, *args):
                self.calls.append((command, *args))
                if command == "list" and args == (0, 0):
                    return {"pending": pending[:100], "repositories": [],
                            "next_pending_cursor": 100, "next_repository_cursor": None}
                if command == "list" and args == (100, worker.MAX_ID):
                    return {"pending": pending[100:], "repositories": [],
                            "next_pending_cursor": None, "next_repository_cursor": None}
                if command == "import":
                    return {"status": "pending" if args[0] == 2 else "completed"}
                if command == "satisfy":
                    return {"status": "pending"}
                if command == "fail":
                    return {"status": "pending"}
                raise AssertionError("Unexpected bridge call")

        class FakeMirrors:
            def validate(self, path):
                return path

        class FakeGit:
            def check_capacity(self, mirror):
                pass

            def verify_push(
                self, mirror, ref, expected, checkpoint_ref=None, checkpoint_sha=None
            ):
                if expected == "b" * 40:
                    raise worker.SyncError("commit_missing")

        bridge = FakeBridge()
        git = FakeGit()
        result = worker.Worker(
            {2: self.mirror_root}, FakeMirrors(), bridge, git
        ).run()
        self.assertEqual(
            {"completed": 99, "retrying": 2, "failed": 0,
             "reconciled": 0, "errors": 0}, result
        )
        self.assertIn(("fail", 2, "sha_missing"), bridge.calls)
        self.assertIn(("satisfy", 3), bridge.calls)
        self.assertIn(("fail", 3, "commit_missing"), bridge.calls)
        self.assertFalse(any(call[0] == "reconcile" for call in bridge.calls))

    def test_worker_advances_checkpoint_only_after_verified_import(self):
        pending = [
            {"id": index, "connection_id": 3, "repository_id": 2,
             "provider": "github", "ref": "refs/heads/main", "before": None,
             "after": letter * 40,
             "checkpoint_ref": "refs/heads/main", "checkpoint_sha": "a" * 40}
            for index, letter in ((1, "b"), (2, "c"))
        ]

        class FakeBridge:
            def __init__(self):
                self.calls = []

            def call(self, command, *args):
                self.calls.append((command, *args))
                if command == "list":
                    return {"pending": pending, "repositories": [],
                            "next_pending_cursor": None, "next_repository_cursor": None}
                if command == "import":
                    return {"status": "completed"}
                raise AssertionError("Unexpected bridge call")

        class FakeGit:
            def __init__(self):
                self.checkpoints = []

            def check_capacity(self, mirror):
                pass

            def verify_push(self, mirror, ref, expected, checkpoint_ref, checkpoint_sha):
                self.checkpoints.append((checkpoint_ref, checkpoint_sha))

        class FakeMirrors:
            def validate(self, path):
                return path

        bridge = FakeBridge()
        git = FakeGit()
        instance = worker.Worker(
            {2: self.mirror_root}, FakeMirrors(), bridge, git,
        )
        self.assertEqual(2, instance.run()["completed"])
        self.assertEqual([
            ("refs/heads/main", "a" * 40),
            ("refs/heads/main", "b" * 40),
        ], git.checkpoints)
        self.assertIn(("import", 1, "a" * 40), bridge.calls)
        self.assertIn(("import", 2, "b" * 40), bridge.calls)

    def test_stale_delivery_satisfies_existing_changeset_without_checkpoint_update(self):
        item = {"id": 1, "connection_id": 3, "repository_id": 2,
                "provider": "github", "ref": "refs/heads/main", "before": None,
                "after": "a" * 40,
                "checkpoint_ref": "refs/heads/main", "checkpoint_sha": "b" * 40}

        class FakeBridge:
            def __init__(self):
                self.calls = []

            def call(self, command, *args):
                self.calls.append((command, *args))
                if command == "list":
                    return {"pending": [item], "repositories": [],
                            "next_pending_cursor": None, "next_repository_cursor": None}
                if command == "satisfy":
                    return {"status": "completed"}
                raise AssertionError("Unexpected bridge call")

        class FakeGit:
            def __init__(self, failure):
                self.failure = failure

            def check_capacity(self, mirror):
                pass

            def verify_push(self, *args):
                raise worker.SyncError(self.failure)

        class FakeMirrors:
            def validate(self, path):
                return path

        for failure in ("head_mismatch", "ref_missing", "commit_missing", "not_ancestor"):
            with self.subTest(failure=failure):
                bridge = FakeBridge()
                instance = worker.Worker(
                    {2: self.mirror_root}, FakeMirrors(), bridge, FakeGit(failure),
                )
                self.assertEqual(1, instance.run()["completed"])
                self.assertEqual({}, instance.checkpoints)
                self.assertIn(("satisfy", 1), bridge.calls)
                self.assertFalse(any(call[0] in {"import", "fail"} for call in bridge.calls))

    def test_cloud_delivery_without_before_fails_before_mirror_access(self):
        class FakeBridge:
            def __init__(self):
                self.calls = []

            def call(self, command, *args):
                self.calls.append((command, *args))
                return {"status": "pending"}

        class NoMirror:
            def validate(self, path):
                raise AssertionError("mirror must not be inspected")

        class NoGit:
            def check_capacity(self, mirror):
                raise AssertionError("Git must not run")

        bridge = FakeBridge()
        instance = worker.Worker({}, NoMirror(), bridge, NoGit())
        for index, provider in enumerate(("gitlab", "bitbucket", "azure_devops"), 1):
            instance._pending({
                "id": index, "repository_id": 2, "provider": provider,
                "ref": "refs/heads/main", "before": None, "after": "a" * 40,
            })
        self.assertEqual(
            [("fail", index, "mirror_scope") for index in range(1, 4)],
            bridge.calls,
        )
        self.assertEqual(3, instance.retrying)


if __name__ == "__main__":
    unittest.main()
