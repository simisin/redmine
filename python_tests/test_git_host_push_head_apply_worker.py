"""The explicit application worker is local-only and processes one ID."""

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

    def call(self, command, *args):
        self.calls.append(command)
        if command == "application_target":
            return TARGET
        if command == "application_import":
            return {"status": "completed", "application_id": 17}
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
        worker = worker_source.Worker({4: Path("/synthetic/mirror")}, FakeMirrors(), bridge, git)
        changed = policy_source.ApplyPolicy(POLICY.deployment_id, 8, POLICY.connection_ids,
                                            POLICY.provider_uid, POLICY.sha256)
        with patch.object(policy_source, "load_policy", return_value=changed):
            with self.assertRaises(worker_source.SyncError):
                worker.run_application(17)
        self.assertEqual(bridge.calls, ["application_target"])
        self.assertEqual(git.calls, [])


if __name__ == "__main__":
    unittest.main()
