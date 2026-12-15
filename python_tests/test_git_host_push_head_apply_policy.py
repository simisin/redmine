"""Offline default-off policy checks for Stage C."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools import git_host_push_head_apply_policy as policy


RECORD = {
    "connection_id": 3, "project_id": 5, "repository_id": 4,
    "provider": "github", "provider_instance": "github.com",
    "external_project_id": None, "external_repository_id": "123",
    "repository_path": "org/repo", "mirror": "/synthetic/mirror.git",
    "remote": "https://github.com/org/repo.git", "ref": "refs/heads/main",
    "binding_config_path": "/provider/binding.json",
    "mirror_config_path": "/provider/mirror.json", "token_file_path": "/provider/token",
    "binding_config_sha256": "a" * 64, "binding_metadata_sha256": "b" * 64,
    "mirror_config_sha256": "c" * 64, "mirror_metadata_sha256": "d" * 64,
    "token_metadata_sha256": "e" * 64,
}


class ApplyPolicyTest(unittest.TestCase):
    def setUp(self):
        self.data = {
            "version": 2, "enabled": True,
            "deployment_id": "550e8400-e29b-41d4-a716-446655440000",
            "generation": 7, "connection_ids": [3], "provider_uid": 2001,
            "bindings": [RECORD.copy()],
        }

    def encoded(self):
        return json.dumps(self.data, sort_keys=True, separators=(",", ":")).encode("ascii")

    def test_exact_enabled_canonical_policy(self):
        value = policy.parse_policy(self.encoded())
        self.assertEqual(value.generation, 7)
        self.assertEqual(value.connection_ids, frozenset({3}))
        self.assertEqual(value.provider_uid, 2001)
        self.assertEqual(value.binding(3), RECORD)

    def test_absent_off_unknown_duplicate_and_overwide_refused(self):
        for change in ({"enabled": False}, {"version": 1}, {"connection_ids": [9, 2]},
                       {"provider_uid": 0}, {"provider_uid": True}, {"provider_uid": 2**31},
                       {"generation": 2**63}, {"extra": True}):
            with self.subTest(change=change):
                self.data.update(change)
                with self.assertRaises(policy.ApplyPolicyError):
                    policy.parse_policy(self.encoded())
                self.setUp()
        with self.assertRaises(policy.ApplyPolicyError):
            policy.parse_policy(b'{"enabled":true,"enabled":true}')
        with patch.object(policy, "POLICY_PATH", policy.POLICY_PATH):
            with self.assertRaises(policy.ApplyPolicyError):
                policy.load_policy(policy.POLICY_PATH / "missing")

    def test_policy_pins_paths_semantics_and_token_identity(self):
        for field, bad in (
                ("binding_config_path", "/provider/../alternate.json"),
                ("mirror_config_path", "/provider//other.json"),
                ("token_file_path", "/provider/other/../token"),
                ("binding_config_sha256", "g" * 64),
                ("token_metadata_sha256", "g" * 64),
                ("repository_path", "renamed/repo"),
                ("remote", "https://github.com/other/repo.git")):
            with self.subTest(field=field):
                self.data["bindings"][0][field] = bad
                with self.assertRaises(policy.ApplyPolicyError):
                    policy.parse_policy(self.encoded())
                self.setUp()

    def test_path_metadata_requires_same_held_inode_and_private_file(self):
        with tempfile.TemporaryDirectory(prefix="stagec-config-") as directory:
            path = Path(directory) / "config"
            path.write_bytes(b"synthetic-config")
            path.chmod(0o600)
            uid, gid = os.geteuid(), os.getegid()
            fd = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                pinned = policy.path_metadata_sha256(path, uid, gid, 1024, held_fd=fd)
                self.assertEqual(pinned, policy.path_metadata_sha256(path, uid, gid, 1024))
                original_fstat = os.fstat
                leaf_inode = path.stat().st_ino

                def wrong_identity(descriptor, field):
                    info = original_fstat(descriptor)
                    if info.st_ino != leaf_inode:
                        return info
                    names = ("st_dev", "st_ino", "st_uid", "st_gid", "st_mode", "st_nlink",
                             "st_size", "st_mtime_ns", "st_ctime_ns")
                    values = {name: getattr(info, name) for name in names}
                    values[field] += 1
                    return SimpleNamespace(**values)

                for field in ("st_uid", "st_gid", "st_ctime_ns"):
                    with self.subTest(field=field), \
                         patch.object(policy.os, "fstat", side_effect=lambda fd, f=field: wrong_identity(fd, f)), \
                         self.assertRaises(policy.ApplyPolicyError):
                        policy.path_metadata_sha256(path, uid, gid, 1024)
                sibling = Path(directory) / "hardlink"
                os.link(path, sibling)
                with self.assertRaises(policy.ApplyPolicyError):
                    policy.path_metadata_sha256(path, uid, gid, 1024)
                sibling.unlink()
                path.write_bytes(b"")
                with self.assertRaises(policy.ApplyPolicyError):
                    policy.path_metadata_sha256(path, uid, gid, 1024)
                path.write_bytes(b"x" * 1025)
                with self.assertRaises(policy.ApplyPolicyError):
                    policy.path_metadata_sha256(path, uid, gid, 1024)
                path.write_bytes(b"synthetic-config")
                swapped = Path(directory) / "swapped"
                swapped.write_bytes(b"synthetic-config")
                swapped.chmod(0o600)
                os.replace(swapped, path)
                with self.assertRaises(policy.ApplyPolicyError):
                    policy.path_metadata_sha256(path, uid, gid, 1024, held_fd=fd)
                path.chmod(0o640)
                with self.assertRaises(policy.ApplyPolicyError):
                    policy.path_metadata_sha256(path, uid, gid, 1024)
            finally:
                os.close(fd)

    def test_fifo_leaf_with_held_descriptor_refuses_without_blocking(self):
        source_root = str(Path(__file__).resolve().parents[1])
        child = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from tools import git_host_push_head_apply_policy as policy
path = Path(sys.argv[1])
held = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
try:
    try:
        policy.path_metadata_sha256(path, os.geteuid(), os.getegid(), 8192, held_fd=held)
    except policy.ApplyPolicyError as exc:
        sys.exit(0 if str(exc) == 'policy_unavailable' else 3)
    sys.exit(4)
finally:
    os.close(held)
"""
        with tempfile.TemporaryDirectory(prefix="stagec-fifo-policy-") as directory:
            for name in ("binding", "mirror", "token"):
                with self.subTest(name=name):
                    path = Path(directory) / name
                    os.mkfifo(path, 0o600)
                    path.chmod(0o600)
                    proc = subprocess.Popen(
                        [sys.executable, "-I", "-S", "-c", child, str(path), source_root],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    try:
                        self.assertEqual(proc.wait(timeout=3), 0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3)
                        self.fail("FIFO metadata gate blocked")


if __name__ == "__main__":
    unittest.main()
