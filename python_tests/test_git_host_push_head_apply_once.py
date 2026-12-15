"""Receipt-first application never accepts a caller-provided observation."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools import git_host_push_head_apply_once as apply
from tools.git_host_push_head_apply_policy import ApplyPolicy, ApplyPolicyError
from tools import git_host_push_head_apply_policy as policy_source
from python_tests.test_git_host_push_head_apply_policy import RECORD


RUN = "550e8400-e29b-41d4-a716-446655440000"
SELECTED = dict(RECORD, binding_config_path="/synthetic/config",
                mirror_config_path="/synthetic/mirror")
POLICY = ApplyPolicy(RUN, 7, frozenset({3}), 2001, "a" * 64, (SELECTED,))


def receipt():
    return {
        "status": "pending", "run_id": RUN, "application_id": 17,
        "connection_id": 3, "repository_id": 4, "ref": "refs/heads/main",
        "checkpoint_sha": "b" * 40, "observed_head_sha": "c" * 40,
        "intent_digest": "d" * 64, "target_digest": "e" * 64,
        "provider_observed_at": "2026-12-15T00:00:00.000000Z",
        "recorded_at": "2026-12-15T00:00:01.000000Z",
        "provider_uid": 2001,
        "audit_binding_config_sha256": "1" * 64,
        "audit_binding_file_identity_sha256": "2" * 64,
        "audit_mirror_config_sha256": "3" * 64,
        "audit_mirror_file_identity_sha256": "4" * 64,
        "provider_binding_config_sha256": "5" * 64,
        "provider_binding_file_identity_sha256": "6" * 64,
        "provider_mirror_config_sha256": "7" * 64,
        "provider_mirror_file_identity_sha256": "8" * 64,
    }


class ApplyOnceTest(unittest.TestCase):
    def test_committed_replay_returns_before_policy_or_provider(self):
        calls = []

        def call(script, argv):
            calls.append((script, argv))
            return receipt()

        result = apply.run_once(RUN, 3, 4, Path("/missing"), Path("/missing"),
                                call=call, load_policy=lambda: self.fail("policy read"))
        self.assertEqual(result, receipt())
        self.assertEqual([item[0] for item in calls], ["apply_receipt"])

    def test_first_call_passes_only_ids_and_config_paths_to_trusted_broker(self):
        calls = []
        arguments = []

        def call(script, argv):
            calls.append(script)
            if script == "apply_receipt":
                return {"status": "absent", "run_id": RUN}
            arguments.append(argv)
            return receipt()

        result = apply.run_once(
            RUN, 3, 4, Path("/synthetic/config"), Path("/synthetic/mirror"),
            call=call, load_policy=lambda: POLICY,
        )
        self.assertEqual(result["status"], "pending")
        self.assertEqual(calls, ["apply_receipt", "apply_commit"])
        self.assertEqual(arguments, [["apply", RUN, "3", "4", "/synthetic/config", "/synthetic/mirror"]])

    def test_absent_policy_refuses_without_provider(self):
        def missing_policy():
            raise ApplyPolicyError("policy_unavailable")

        with self.assertRaises(apply.ApplyError):
            apply.run_once(RUN, 3, 4, Path("/x"), Path("/y"),
                           call=lambda *_: {"status": "absent", "run_id": RUN},
                           load_policy=missing_policy)

    def test_supervised_observation_uses_snapshot_without_nested_broker(self):
        selected = dict(RECORD, binding_config_path="/provider/binding",
                        mirror_config_path="/provider/mirror",
                        binding_config_sha256="a" * 64,
                        mirror_config_sha256="c" * 64)
        snapshot = {"connection_id": 3, "repository_id": 4,
                    "sync_binding": {"status": "ready", "connection_id": 3,
                                     "project_id": 5, "repository_id": 4,
                                     "provider": "github", "provider_instance": "github.com",
                                     "external_repository_id": "123"},
                    "selected_binding": selected, "policy": {"provider_uid": 2001}}
        raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
        binding = apply.provider.readback.Binding(
            3, 5, "github", "github.com", "123", "org/repo", Path("/provider/token"), None,
        )
        binding_identity = SimpleNamespace(raw_sha256="a" * 64,
                                           file_identity_sha256="b" * 64)
        mirror_identity = SimpleNamespace(raw_sha256="c" * 64,
                                          file_identity_sha256="d" * 64)
        mirror = (Path("/synthetic/mirror.git"), "github",
                  "https://github.com/org/repo.git", "refs/heads/main")

        def observe(_binding, _mirror, connection_id, repository_id, *, bridge, token_reader):
            self.assertEqual(bridge(connection_id, repository_id, 30), snapshot["sync_binding"])
            self.assertTrue(callable(token_reader))
            return {"connection_id": 3, "repository_id": 4, "provider": "github",
                    "ref": "refs/heads/main", "provider_head_sha": "2" * 40,
                    "checked_at": "2026-12-15T00:00:00Z", "source": "provider_api",
                    "authoritative": False, "persisted": False}

        with patch.object(apply, "_supervised_runtime"), \
             patch.object(apply, "_metadata_gate"), \
             patch.object(apply.audit_state, "capture_config_identity",
                          side_effect=[binding_identity, mirror_identity,
                                       binding_identity, mirror_identity]), \
             patch.object(apply.provider.readback, "read_config", return_value=binding), \
             patch.object(apply.provider.mirror_fetch, "read_config", return_value=mirror), \
             patch.object(apply.provider, "observe", side_effect=observe), \
             patch.object(apply.broker, "call", side_effect=AssertionError("nested broker")):
            result = apply.supervised_observe(Path("/provider/binding"), Path("/provider/mirror"),
                                              3, 4, raw, hashlib.sha256(raw.encode()).hexdigest(), 2001)
        self.assertEqual(result["provider_binding_config_sha256"], "a" * 64)
        self.assertEqual(result["provider_mirror_file_identity_sha256"], "d" * 64)
        self.assertEqual(result["binding_semantic"]["repository_path"], "org/repo")
        self.assertEqual(result["provider_token_metadata_sha256"], selected["token_metadata_sha256"])
        with patch.object(apply, "_supervised_runtime"), \
             patch.object(apply, "_metadata_gate"), \
             patch.object(apply.audit_state, "capture_config_identity",
                          side_effect=[binding_identity, mirror_identity]), \
             patch.object(apply.provider.readback, "read_config",
                          return_value=replace(binding, token_file=Path("/provider/unapproved-token"))), \
             patch.object(apply.provider.mirror_fetch, "read_config", return_value=mirror), \
             patch.object(apply.provider, "observe") as forbidden_observe:
            with self.assertRaises(apply.ApplyError):
                apply.supervised_observe(Path("/provider/binding"), Path("/provider/mirror"),
                                         3, 4, raw, hashlib.sha256(raw.encode()).hexdigest(), 2001)
            forbidden_observe.assert_not_called()
        changed = (
            (SimpleNamespace(raw_sha256="e" * 64, file_identity_sha256="b" * 64), mirror_identity),
            (SimpleNamespace(raw_sha256="a" * 64, file_identity_sha256="e" * 64), mirror_identity),
            (binding_identity, SimpleNamespace(raw_sha256="e" * 64, file_identity_sha256="d" * 64)),
            (binding_identity, SimpleNamespace(raw_sha256="c" * 64, file_identity_sha256="e" * 64)),
        )
        for after_binding, after_mirror in changed:
            with self.subTest(after=(after_binding, after_mirror)), \
                 patch.object(apply, "_supervised_runtime"), \
                 patch.object(apply, "_metadata_gate"), \
                 patch.object(apply.audit_state, "capture_config_identity",
                              side_effect=[binding_identity, mirror_identity,
                                           after_binding, after_mirror]), \
                 patch.object(apply.provider.readback, "read_config", return_value=binding), \
                 patch.object(apply.provider.mirror_fetch, "read_config", return_value=mirror), \
                 patch.object(apply.provider, "observe", side_effect=observe):
                with self.assertRaises(apply.ApplyError):
                    apply.supervised_observe(Path("/provider/binding"), Path("/provider/mirror"),
                                             3, 4, raw, hashlib.sha256(raw.encode()).hexdigest(), 2001)

    def test_held_token_fd_requires_policy_identity_before_first_byte(self):
        with tempfile.TemporaryDirectory(prefix="stagec-token-") as root:
            token_path = Path(root) / "token"
            token_path.write_bytes(b"synthetic-token-only\n")
            token_path.chmod(0o600)
            selected = dict(RECORD, token_file_path=str(token_path))
            uid, gid = os.geteuid(), os.getegid()
            selected["token_metadata_sha256"] = policy_source.path_metadata_sha256(
                token_path, uid, gid, policy_source.MAX_TOKEN_BYTES + 1)
            self.assertEqual(apply._pinned_token_reader(token_path, selected, uid, gid),
                             "synthetic-token-only")
            read_count = 0
            real_read = os.read

            def counted(fd, size):
                nonlocal read_count
                read_count += 1
                return real_read(fd, size)

            with patch.object(apply.os, "read", side_effect=counted):
                for changed in (dict(selected, token_file_path=str(Path(root) / "other")),
                                dict(selected, token_metadata_sha256="f" * 64)):
                    with self.subTest(changed=changed), \
                         self.assertRaises(apply.provider.readback.ReadbackError):
                        apply._pinned_token_reader(token_path, changed, uid, gid)
            self.assertEqual(read_count, 0)

            swapped_in_callback = Path(root) / "swapped-in-callback"
            swapped_in_callback.write_bytes(b"third-synthetic-token\n")
            swapped_in_callback.chmod(0o600)
            # Re-pin the current file, then change its inode after the initial metadata gate.
            selected["token_metadata_sha256"] = policy_source.path_metadata_sha256(
                token_path, uid, gid, policy_source.MAX_TOKEN_BYTES + 1)
            original_metadata = policy_source.path_metadata_sha256
            metadata_calls = 0

            def swap_between_gate_and_read(*args, **kwargs):
                nonlocal metadata_calls
                metadata_calls += 1
                if metadata_calls == 2:
                    os.replace(swapped_in_callback, token_path)
                return original_metadata(*args, **kwargs)

            with patch.object(policy_source, "path_metadata_sha256",
                              side_effect=swap_between_gate_and_read), \
                 patch.object(apply.os, "read", side_effect=counted), \
                 self.assertRaises(apply.provider.readback.ReadbackError):
                apply._pinned_token_reader(token_path, selected, uid, gid)
            self.assertEqual(read_count, 0)
            replacement = Path(root) / "replacement"
            replacement.write_bytes(b"other-synthetic-token\n")
            replacement.chmod(0o600)
            os.replace(replacement, token_path)
            with patch.object(apply.os, "read", side_effect=counted), \
                 self.assertRaises(apply.provider.readback.ReadbackError):
                apply._pinned_token_reader(token_path, selected, uid, gid)
            self.assertEqual(read_count, 0)
            selected["token_metadata_sha256"] = policy_source.path_metadata_sha256(
                token_path, uid, gid, policy_source.MAX_TOKEN_BYTES + 1)
            with patch.object(apply.os, "read", return_value=b""), \
                 self.assertRaises(apply.provider.readback.ReadbackError):
                apply._pinned_token_reader(token_path, selected, uid, gid)
            token_path.write_bytes(b"x" * (policy_source.MAX_TOKEN_BYTES + 2))
            with patch.object(apply.os, "read", side_effect=counted), \
                 self.assertRaises(apply.provider.readback.ReadbackError):
                apply._pinned_token_reader(token_path, selected, uid, gid)
            self.assertEqual(read_count, 0)

    def test_fifo_swap_at_token_open_refuses_before_first_byte(self):
        source_root = str(Path(__file__).resolve().parents[1])
        child = """
import os, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[2])
from tools import git_host_push_head_apply_once as apply
from tools import git_host_push_head_apply_policy as policy
path = Path(sys.argv[1])
fifo = path.with_name('replacement-fifo')
selected = {'token_file_path': str(path),
            'token_metadata_sha256': policy.path_metadata_sha256(
                path, os.geteuid(), os.getegid(), policy.MAX_TOKEN_BYTES + 1)}
real_open = os.open
leaf_opens = 0
read_count = 0
def opened(name, flags, *args, **kwargs):
    global leaf_opens
    if name == path.name and kwargs.get('dir_fd') is not None:
        leaf_opens += 1
        if leaf_opens == 2:
            os.replace(fifo, path)
    return real_open(name, flags, *args, **kwargs)
def read_forbidden(_fd, _size):
    global read_count
    read_count += 1
    raise AssertionError('token byte read')
with patch.object(apply.os, 'open', side_effect=opened), \\
     patch.object(apply.os, 'read', side_effect=read_forbidden):
    try:
        apply._pinned_token_reader(path, selected, os.geteuid(), os.getegid())
    except apply.provider.readback.ReadbackError:
        sys.exit(0 if leaf_opens >= 2 and read_count == 0 else 3)
    sys.exit(4)
"""
        with tempfile.TemporaryDirectory(prefix="stagec-token-fifo-") as directory:
            token_path = Path(directory) / "token"
            token_path.write_bytes(b"synthetic-token-only\n")
            token_path.chmod(0o600)
            fifo = Path(directory) / "replacement-fifo"
            os.mkfifo(fifo, 0o600)
            fifo.chmod(0o600)
            proc = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", child, str(token_path), source_root],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                self.assertEqual(proc.wait(timeout=3), 0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
                self.fail("FIFO token open blocked")

    def test_three_private_files_bind_observation_before_synthetic_provider(self):
        with tempfile.TemporaryDirectory(prefix="stagec-provider-") as directory:
            private = Path(directory)
            mirror = private / "mirror.git"
            mirror.mkdir(mode=0o700)
            binding_path, mirror_path, token_path = (
                private / "binding.json", private / "mirror.json", private / "token")
            token_path.write_bytes(b"synthetic-token-only\n")
            token_path.chmod(0o600)
            binding_data = {"version": 1, "connection_id": 3, "project_id": 5,
                            "provider": "github", "provider_instance": "github.com",
                            "external_repository_id": "123", "repository_path": "org/repo",
                            "token_file": str(token_path)}
            mirror_data = {"version": 1, "mirror": str(mirror), "provider": "github",
                           "remote_url": "https://github.com/org/repo.git", "ref": "refs/heads/main"}

            def write_config(path, value):
                raw_bytes = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
                path.write_bytes(raw_bytes)
                path.chmod(0o600)
                return hashlib.sha256(raw_bytes).hexdigest()

            binding_sha = write_config(binding_path, binding_data)
            mirror_sha = write_config(mirror_path, mirror_data)
            uid, gid = os.geteuid(), os.getegid()
            selected = dict(RECORD, mirror=str(mirror),
                            binding_config_path=str(binding_path),
                            mirror_config_path=str(mirror_path), token_file_path=str(token_path),
                            binding_config_sha256=binding_sha, mirror_config_sha256=mirror_sha)

            def repin():
                for path, key, limit in (
                        (binding_path, "binding_metadata_sha256", policy_source.MAX_CONFIG_BYTES),
                        (mirror_path, "mirror_metadata_sha256", policy_source.MAX_CONFIG_BYTES),
                        (token_path, "token_metadata_sha256", policy_source.MAX_TOKEN_BYTES + 1)):
                    selected[key] = policy_source.path_metadata_sha256(path, uid, gid, limit)

            def snapshot():
                value = {"connection_id": 3, "repository_id": 4,
                         "sync_binding": {"status": "ready", "connection_id": 3,
                                          "project_id": 5, "repository_id": 4,
                                          "provider": "github", "provider_instance": "github.com",
                                          "external_repository_id": "123"},
                         "policy": {"provider_uid": uid}, "selected_binding": selected}
                raw_value = json.dumps(value, sort_keys=True, separators=(",", ":"))
                return raw_value, hashlib.sha256(raw_value.encode()).hexdigest()

            repin()
            raw, digest = snapshot()
            provider_calls = []

            def observe(_binding, _mirror, _connection, _repository, *, bridge, token_reader):
                provider_calls.append(token_reader(token_path))
                self.assertEqual(bridge(3, 4, 30)["connection_id"], 3)
                return {"connection_id": 3, "repository_id": 4, "provider": "github",
                        "ref": "refs/heads/main", "provider_head_sha": "2" * 40,
                        "checked_at": "2026-12-15T00:00:00Z", "source": "provider_api",
                        "authoritative": False, "persisted": False}

            with patch.object(apply, "_supervised_runtime"), \
                 patch.object(apply.provider, "observe", side_effect=observe):
                result = apply.supervised_observe(binding_path, mirror_path, 3, 4,
                                                  raw, digest, uid)
            self.assertEqual(provider_calls, ["synthetic-token-only"])
            self.assertEqual(result["provider_token_metadata_sha256"],
                             selected["token_metadata_sha256"])
            binding_data["token_file"] = str(private / "unapproved-token")
            selected["binding_config_sha256"] = write_config(binding_path, binding_data)
            repin()
            raw, digest = snapshot()
            provider_calls.clear()
            with patch.object(apply, "_supervised_runtime"), \
                 patch.object(apply.provider, "observe", side_effect=observe), \
                 self.assertRaises(apply.ApplyError):
                apply.supervised_observe(binding_path, mirror_path, 3, 4, raw, digest, uid)
            self.assertEqual(provider_calls, [])


if __name__ == "__main__":
    unittest.main()
