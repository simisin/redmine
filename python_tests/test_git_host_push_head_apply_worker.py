"""The explicit application worker is local-only and processes one ID."""

import json
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from tools import git_host_sync_worker as worker_source
from tools import git_host_push_head_apply_policy as policy_source


POLICY = policy_source.ApplyPolicy("550e8400-e29b-41d4-a716-446655440000", 7,
                                   frozenset({3}), 2001, "a" * 64)
TARGET = {
    "status": "ready", "application_id": 17, "connection_id": 3,
    "repository_id": 4, "ref": "refs/heads/main",
    "checkpoint_sha": "b" * 40, "observed_head_sha": "c" * 40,
    "target_digest": "d" * 64, "policy_deployment_id": POLICY.deployment_id,
    "policy_generation": POLICY.generation, "policy_sha256": POLICY.sha256,
}


class FakeMirrors:
    def validate(self, path):
        return path


class FakeGit:
    def __init__(self):
        self.calls = []

    def check_capacity(self, mirror):
        self.calls.append("capacity")

    def verify_push(self, mirror, ref, expected, checkpoint_ref, checkpoint_sha):
        self.calls.append((ref, expected, checkpoint_ref, checkpoint_sha))


class FakeBridge:
    def __init__(self):
        self.calls = []
        self.target = TARGET
        self.target_error = None
        self.fail_result = {"status": "pending", "application_id": 17}
        self.fail_error = None
        self.import_result = {"status": "completed", "application_id": 17}

    def call(self, command, *args):
        self.calls.append(command)
        if command == "application_target":
            if self.target_error:
                raise self.target_error
            return self.target
        if command == "application_import":
            return self.import_result
        if command == "application_fail":
            if self.fail_error:
                raise self.fail_error
            self.fail_code = args[1]
            return self.fail_result
        raise AssertionError(command)


class ApplyWorkerTest(unittest.TestCase):
    def test_one_application_uses_existing_local_mirror_only(self):
        bridge, git = FakeBridge(), FakeGit()
        worker = worker_source.Worker({4: Path("/synthetic/mirror")}, FakeMirrors(), bridge, git)
        with patch.object(policy_source, "load_policy", return_value=POLICY), \
             patch.object(worker_source, "mirror_import_lock", return_value=nullcontext()):
            result = worker.run_application(17)
        self.assertEqual(result["completed"], 1)
        self.assertEqual(bridge.calls, ["application_target", "application_import"])
        self.assertEqual(git.calls[0], "capacity")
        self.assertEqual(git.calls[1][1], "c" * 40)

    def test_policy_drift_stops_before_git_and_import(self):
        bridge, git = FakeBridge(), FakeGit()
        bridge.fail_result = {"status": "blocked", "application_id": 17}
        worker = worker_source.Worker({4: Path("/synthetic/mirror")}, FakeMirrors(), bridge, git)
        changed = policy_source.ApplyPolicy(POLICY.deployment_id, 8, POLICY.connection_ids,
                                            POLICY.provider_uid, POLICY.sha256)
        with patch.object(policy_source, "load_policy", return_value=changed):
            self.assertEqual(worker.run_application(17)["failed"], 1)
        self.assertEqual(bridge.calls, ["application_target", "application_fail"])
        self.assertEqual(bridge.fail_code, "policy_changed")
        self.assertEqual(git.calls, [])

    def test_terminal_target_is_exact_and_never_imports(self):
        bridge, git = FakeBridge(), FakeGit()
        bridge.target = {"status": "blocked", "application_id": 17}
        worker = worker_source.Worker({4: Path("/synthetic/mirror")}, FakeMirrors(), bridge, git)
        with patch.object(policy_source, "load_policy", return_value=POLICY):
            self.assertEqual(worker.run_application(17),
                             {"completed": 0, "retrying": 0, "failed": 1,
                              "reconciled": 0, "errors": 0})
        self.assertEqual(bridge.calls, ["application_target"])
        self.assertEqual(git.calls, [])

    def test_expired_reconciliation_blocked_after_import_counts_failed_once(self):
        for receipt, expected_failed, expected_errors in (
            ({"status": "blocked", "application_id": 17}, 1, 0),
            ({"status": "blocked", "application_id": True}, 0, 1),
            ({"status": "blocked", "application_id": 17, "extra": True}, 0, 1),
        ):
            bridge, git = FakeBridge(), FakeGit()
            bridge.import_result = {"status": "blocked", "application_id": 17}
            bridge.fail_result = receipt
            worker = worker_source.Worker({4: Path("/synthetic/mirror")},
                                          FakeMirrors(), bridge, git)
            with self.subTest(receipt=receipt), \
                 patch.object(policy_source, "load_policy", return_value=POLICY), \
                 patch.object(worker_source, "mirror_import_lock", return_value=nullcontext()):
                summary = worker.run_application(17)
            self.assertEqual(summary["failed"], expected_failed)
            self.assertEqual(summary["errors"], expected_errors)
            self.assertEqual(bridge.calls,
                             ["application_target", "application_import", "application_fail"])

    def test_transient_target_and_mirror_failures_retry_same_id(self):
        for failure in ("target", "mirror"):
            with self.subTest(failure=failure):
                bridge, git = FakeBridge(), FakeGit()
                if failure == "target":
                    bridge.target_error = worker_source.SyncError("bridge_failed")
                mapping = {} if failure == "mirror" else {4: Path("/synthetic/mirror")}
                worker = worker_source.Worker(mapping, FakeMirrors(), bridge, git)
                with patch.object(policy_source, "load_policy", return_value=POLICY), \
                     patch.object(worker_source, "mirror_import_lock", return_value=nullcontext()):
                    self.assertEqual(worker.run_application(17)["retrying"], 1)
                    self.assertEqual(bridge.fail_code, "preimport_retryable")
                    bridge.target_error = None
                    worker.mapping[4] = Path("/synthetic/mirror")
                    self.assertEqual(worker.run_application(17)["completed"], 1)
                self.assertEqual(git.calls[0], "capacity")
                self.assertEqual(bridge.calls.count("application_import"), 1)

    def test_retry_exhaustion_and_transition_uncertainty_are_fixed(self):
        for result in ({"status": "blocked", "application_id": 17},
                       {"status": "pending", "application_id": 18},
                       {"status": "blocked", "application_id": 17, "extra": True}):
            with self.subTest(result=result):
                bridge, git = FakeBridge(), FakeGit()
                bridge.target_error = worker_source.SyncError("bridge_failed")
                bridge.fail_result = result
                worker = worker_source.Worker({}, FakeMirrors(), bridge, git)
                with patch.object(policy_source, "load_policy", return_value=POLICY):
                    summary = worker.run_application(17)
                self.assertEqual(summary["failed"], int(result == {"status": "blocked", "application_id": 17}))
                self.assertEqual(summary["errors"], int(result != {"status": "blocked", "application_id": 17}))
                self.assertEqual(summary["completed"], 0)
                self.assertEqual(git.calls, [])
        bridge, git = FakeBridge(), FakeGit()
        bridge.target_error = worker_source.SyncError("bridge_failed")
        bridge.fail_error = worker_source.SyncError("bridge_failed")
        worker = worker_source.Worker({}, FakeMirrors(), bridge, git)
        with patch.object(policy_source, "load_policy", return_value=POLICY):
            self.assertEqual(worker.run_application(17)["errors"], 1)
        self.assertEqual(git.calls, [])

    def test_boolean_one_is_not_an_exact_application_id(self):
        for command, payload, args in (
            ("application_target", {"status": "blocked", "application_id": True}, (1,)),
            ("application_target", dict(TARGET, application_id=True), (1,)),
            ("application_fail", {"status": "pending", "application_id": True},
             (1, "preimport_retryable")),
            ("application_import", {"status": "completed", "application_id": True},
             (1, "b" * 40)),
        ):
            with self.subTest(command=command, status=payload["status"]), \
                 patch.object(worker_source, "run_bounded",
                              return_value=(0, json.dumps(payload).encode() + b"\n")):
                with self.assertRaises(worker_source.SyncError):
                    worker_source.Bridge().call(command, *args)

        bridge, git = FakeBridge(), FakeGit()
        bridge.target_error = worker_source.SyncError("bridge_failed")
        bridge.fail_result = {"status": "pending", "application_id": True}
        worker = worker_source.Worker({}, FakeMirrors(), bridge, git)
        with patch.object(policy_source, "load_policy", return_value=POLICY):
            self.assertEqual(worker.run_application(1)["errors"], 1)

    def test_real_bridge_accepts_only_exact_blocked_failure_receipt(self):
        payload = {"status": "blocked", "application_id": 1}
        with patch.object(worker_source, "run_bounded",
                          return_value=(0, json.dumps(payload).encode() + b"\n")):
            self.assertEqual(worker_source.Bridge().call(
                "application_fail", 1, "preimport_retryable"), payload)
            self.assertEqual(worker_source.Bridge().call("application_target", 1), payload)
        for wrong in ({"status": "blocked", "application_id": True},
                      {"status": "blocked", "application_id": 2},
                      {"status": "blocked", "application_id": 1, "extra": 1}):
            with self.subTest(wrong=wrong), \
                 patch.object(worker_source, "run_bounded",
                              return_value=(0, json.dumps(wrong).encode() + b"\n")):
                with self.assertRaises(worker_source.SyncError):
                    worker_source.Bridge().call("application_fail", 1,
                                                "preimport_retryable")


if __name__ == "__main__":
    unittest.main()
