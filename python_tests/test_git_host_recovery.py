# SPDX-License-Identifier: GPL-2.0-or-later
"""Grant authorization and Rails-launch boundary tests for manual recovery."""

import base64
import contextlib
import hashlib
import io
import json
import os
import stat
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import git_host_recovery_common as common
from tools.git_host_sync_worker import SyncError


class RecoveryGrantTest(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.spki = self.key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        self.config = {
            "version": 1, "deployment_id": "00000000-0000-4000-8000-000000000001",
            "key_id": "synthetic", "public_key_spki": base64.b64encode(self.spki).decode(),
            "repository_lock_dir": "/private/locks",
        }
        self.payload = {
            "version": 1, "connection_id": 2, "repository_id": 3, "project_id": 4,
            "provider": "github", "provider_instance": "github.com",
            "external_repository_id": "12345", "binding_sha256": "a" * 64,
            "deployment_id": self.config["deployment_id"], "ref": "refs/heads/main",
            "old_sha": "b" * 40, "target_sha": "c" * 40,
            "key_id": "synthetic", "key_fingerprint": hashlib.sha256(self.spki).hexdigest(),
            "nonce": "d" * 32, "issued_at": int(time.time()),
            "challenge": "e" * 32, "snapshot_before_sha256": "f" * 64,
            "snapshot_after_sha256": "a" * 64, "observation_sha256": "b" * 64,
            "expires_at": int(time.time()) + 300,
        }

    def envelope(self, payload=None, *, raw=None, signature=None):
        raw = raw or json.dumps(payload or self.payload, sort_keys=True,
                                separators=(",", ":"), ensure_ascii=True).encode()
        signature = signature or self.key.sign(raw)
        return json.dumps({"version": 1, "payload": base64.b64encode(raw).decode(),
                           "signature": base64.b64encode(signature).decode()},
                          sort_keys=True, separators=(",", ":")).encode()

    def read(self, envelope):
        config_bytes = json.dumps(self.config, sort_keys=True, separators=(",", ":")).encode()
        with patch.object(common, "_owned_file", return_value=envelope), \
             patch.object(common, "_admin_file", return_value=config_bytes):
            return common.grant(Path("/private/grant.json"))

    def test_signed_raw_payload_and_deployment_binding(self):
        data, digest = self.read(self.envelope())
        self.assertEqual(self.payload, data)
        self.assertEqual(hashlib.sha256(self.envelope()).hexdigest(), digest)

    def test_wrong_signature_key_id_and_duplicate_json_fail(self):
        with self.assertRaises(SyncError):
            self.read(self.envelope(signature=b"0" * 64))
        wrong = {**self.payload, "key_id": "replacement"}
        with self.assertRaises(SyncError):
            self.read(self.envelope(wrong))
        duplicate = b'{"version":1,"version":1}'
        with self.assertRaises(SyncError):
            self.read(self.envelope(raw=duplicate))

    def test_expired_grant_fails(self):
        expired = {**self.payload, "issued_at": int(time.time()) - 400,
                   "expires_at": int(time.time()) - 100}
        with self.assertRaises(SyncError):
            self.read(self.envelope(expired))

    def test_signed_boolean_payload_version_is_rejected(self):
        payload = {**self.payload, "version": True}
        with self.assertRaises(SyncError):
            self.read(self.envelope(payload))

    def test_signed_nonstring_provider_is_rejected(self):
        for provider in ([], {}):
            with self.subTest(provider=provider), self.assertRaises(SyncError):
                self.read(self.envelope({**self.payload, "provider": provider}))

    def test_loader_environment_is_not_inherited(self):
        launch = json.dumps({"version": 1, "env": {"DATABASE_URL": "sqlite3:db/test.sqlite3"}},
                            separators=(",", ":")).encode()
        hostile = {"RUBYOPT": "-r/tmp/evil", "RUBYLIB": "/tmp/evil",
                   "BUNDLE_GEMFILE": "/tmp/evil", "LD_PRELOAD": "/tmp/evil.so",
                   "RAILS_ENV": "test", "REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR": "/tmp/evil"}
        with patch.dict(os.environ, hostile), patch.object(common, "_admin_file", return_value=launch):
            environment = common.rails_environment(registry="/private/registry.json", root="/operator/mirrors")
        self.assertEqual("production", environment["RAILS_ENV"])
        self.assertEqual("sqlite3:db/test.sqlite3", environment["DATABASE_URL"])
        self.assertEqual("/private/registry.json", environment["REDMINE_GIT_SYNC_REGISTRY"])
        for name in hostile.keys() - {"RAILS_ENV"}:
            self.assertNotIn(name, environment)
        with patch.dict(os.environ, hostile), patch.object(common, "_admin_file", return_value=launch), \
             patch.object(common, "run_bounded", return_value=(0, b'{"status":"ready"}\n')) as invoked:
            self.assertEqual({"status": "ready"}, common.rails_call(Path("/fixed/bridge.rb"), []))
        launched = invoked.call_args.kwargs["env"]
        self.assertEqual("production", launched["RAILS_ENV"])
        for name in hostile.keys() - {"RAILS_ENV"}:
            self.assertNotIn(name, launched)

    def test_boolean_launch_version_is_rejected(self):
        launch = b'{"env":{},"version":true}'
        with patch.object(common, "_admin_file", return_value=launch):
            with self.assertRaises(SyncError):
                common.rails_environment()

    def test_fixed_admin_chain_rejects_other_owners(self):
        def info(mode, uid, gid=1000):
            return SimpleNamespace(st_mode=mode, st_uid=uid, st_gid=gid, st_nlink=1,
                                   st_size=100, st_dev=1, st_ino=1)

        safe = {
            Path("/etc"): info(stat.S_IFDIR | 0o755, 0),
            Path("/etc/redmine"): info(stat.S_IFDIR | 0o755, 0),
            common.ADMIN_DIRECTORY: info(stat.S_IFDIR | 0o755, 2001),
            common.VERIFIER_PATH: info(stat.S_IFREG | 0o644, 2001),
            common.LAUNCH_PATH: info(stat.S_IFREG | 0o640, 2001),
        }
        with patch.object(common.os, "geteuid", return_value=1000), \
             patch.object(Path, "lstat", new=lambda path: safe[path]):
            self.assertEqual(2001, common._admin_identity()[1][common.VERIFIER_PATH].st_uid)
            for path, replacement in (
                (Path("/etc/redmine"), info(stat.S_IFDIR | 0o755, 2003)),
                (common.ADMIN_DIRECTORY, info(stat.S_IFDIR | 0o755, 1000)),
                (common.VERIFIER_PATH, info(stat.S_IFREG | 0o644, 2003)),
                (common.LAUNCH_PATH, info(stat.S_IFREG | 0o644, 2003)),
                (common.LAUNCH_PATH, info(stat.S_IFREG | 0o644, 2001)),
                (common.ADMIN_DIRECTORY, info(stat.S_IFDIR | 0o777, 2001)),
            ):
                with self.subTest(path=path, replacement=replacement):
                    previous = safe[path]
                    safe[path] = replacement
                    try:
                        with self.assertRaises(SyncError):
                            common._admin_identity()
                    finally:
                        safe[path] = previous

    def test_operator_manifest_checks_fixed_verifier_without_reading_launch(self):
        admin = SimpleNamespace(st_uid=2001, st_dev=1, st_ino=2, st_mode=stat.S_IFDIR | 0o755)
        launch = SimpleNamespace(st_uid=2001, st_gid=1000, st_dev=1, st_ino=3,
                                 st_mode=stat.S_IFREG | 0o640, st_size=100)
        config_raw = json.dumps(self.config, sort_keys=True, separators=(",", ":")).encode()
        manifest = {
            "version": 1, "deployment_id": self.config["deployment_id"], "key_id": "synthetic",
            "key_fingerprint": hashlib.sha256(self.spki).hexdigest(),
            "verification_sha256": hashlib.sha256(config_raw).hexdigest(),
            "repository_lock_dir": "/private/locks", "admin_uid": 2001,
            "admin_dev": 1, "admin_ino": 2, "admin_mode": admin.st_mode,
            "importer_uid": 1000, "importer_gid": 1000, "launch_dev": 1, "launch_ino": 3,
            "launch_uid": 2001, "launch_gid": 1000, "launch_mode": launch.st_mode,
            "launch_size": 100,
        }
        raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        with patch.object(common.os, "geteuid", return_value=3000), \
             patch.object(common.os, "getegid", return_value=3000), \
             patch.object(common.os, "getgroups", return_value=[]), \
             patch.object(common.os, "access", return_value=False) as access, \
             patch.object(common, "_owned_file", return_value=raw), \
             patch.object(common, "_admin_identity", return_value=((1, 2, 3), {common.LAUNCH_PATH: launch})), \
             patch.object(common, "_admin_file", return_value=config_raw) as opened, \
             patch.object(Path, "lstat", new=lambda path: admin):
            self.assertEqual(self.config, common.operator_verifier(Path("/private/manifest"))[0])
            opened.assert_called_once_with(common.VERIFIER_PATH)
            access.assert_called_once_with(common.LAUNCH_PATH, os.R_OK, effective_ids=True)
            with patch.object(common, "_owned_file", return_value=json.dumps(
                    {**manifest, "launch_gid": 3000}, sort_keys=True, separators=(",", ":")).encode()):
                with self.assertRaises(SyncError):
                    common.operator_verifier(Path("/private/manifest"))
            for malformed in (True, [], {}):
                with self.subTest(malformed=malformed), patch.object(common, "_owned_file", return_value=json.dumps(
                        {**manifest, "importer_uid": malformed}, sort_keys=True, separators=(",", ":")).encode()):
                    with self.assertRaises(SyncError):
                        common.operator_verifier(Path("/private/manifest"))
            access.reset_mock()
            access.return_value = True
            with self.assertRaises(SyncError):
                common.operator_verifier(Path("/private/manifest"))


class RecoveryIssueFourHostTest(unittest.TestCase):
    def test_fresh_expected_head_is_signed_for_each_fixed_host(self):
        import tempfile
        import threading
        from tools import git_host_change_request_readback as readback
        from tools import git_host_recovery_grant as issuer
        from tools import git_host_sync_provider_head as provider_head

        key = Ed25519PrivateKey.generate()
        spki = key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        pem = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        config = {"version": 1, "deployment_id": "00000000-0000-4000-8000-000000000001",
                  "key_id": "synthetic", "public_key_spki": base64.b64encode(spki).decode(),
                  "repository_lock_dir": "/private/locks"}
        verifier = (config, spki, "d" * 64, "e" * 64, (1, 2, 3))
        cases = [
            readback.Binding(2, 4, "github", "github.com", "12345", "owner/repo", Path("/private/token")),
            readback.Binding(2, 4, "gitlab", "gitlab.com", "45678", "group/repo", Path("/private/token")),
            readback.Binding(2, 4, "bitbucket", "bitbucket.org", "{a8d2eb16-f8d4-4c65-9008-602f5b12a422}",
                             "workspace/repo", Path("/private/token")),
            readback.Binding(2, 4, "azure_devops", "dev.azure.com/example",
                             "a8d2eb16-f8d4-4c65-9008-602f5b12a422", "example/project/repo",
                             Path("/private/token"), "b8d2eb16-f8d4-4c65-9008-602f5b12a422"),
        ]
        for binding in cases:
            with self.subTest(provider=binding.provider), tempfile.TemporaryDirectory() as directory:
                private = Path(directory)
                output = private / "grant.json"
                before_path, after_path = private / "before.json", private / "after.json"
                key_path = private / "key.pem"
                key_path.write_bytes(pem)
                key_path.chmod(0o600)
                challenge = "a" * 32
                ref = "refs/heads/main"
                if binding.provider == "azure_devops":
                    remote = "https://dev.azure.com/example/project/_git/repo"
                else:
                    host = "bitbucket.org" if binding.provider == "bitbucket" else binding.provider_instance
                    remote = f"https://{host}/{binding.repository_path}.git"
                details = {
                    "status": "ready", "connection_id": 2, "repository_id": 3,
                    "project_id": 4, "provider": binding.provider,
                    "provider_instance": binding.provider_instance,
                    "external_repository_id": binding.external_repository_id,
                    "checkpoint_ref": ref, "checkpoint_sha": "b" * 40,
                    "binding_sha256": "a" * 64, "work_present": False,
                }
                def snapshot(snapshot_id):
                    return json.dumps({"version": 1, "challenge": challenge,
                                       "snapshot_id": snapshot_id, "deployment_id": config["deployment_id"],
                                       "captured_at_ms": time.time_ns() // 1_000_000,
                                       "binding": details}, sort_keys=True, separators=(",", ":")).encode()
                before_path.write_bytes(snapshot("b" * 32))
                before_path.chmod(0o600)
                def observe(*_args, bridge):
                    self.assertEqual(details, bridge(2, 3, 1))
                    def transfer():
                        time.sleep(0.06)
                        temporary = private / "after.tmp"
                        temporary.write_bytes(snapshot("c" * 32))
                        temporary.chmod(0o600)
                        os.replace(temporary, after_path)
                    thread = threading.Thread(target=transfer)
                    thread.start()
                    try:
                        self.assertEqual(details, bridge(2, 3, 1))
                    finally:
                        thread.join()
                    return {"provider_head_sha": "c" * 40, "provider": binding.provider,
                            "source": "provider_api", "authoritative": False}
                with patch.object(readback, "read_config", return_value=binding), \
                     patch.object(provider_head.mirror_fetch, "read_config",
                                  return_value=(Path("/private/mirror.git"), binding.provider, remote, ref)), \
                     patch.object(provider_head, "observe", side_effect=observe), \
                     patch.object(issuer, "operator_verifier", return_value=verifier):
                    status = io.StringIO()
                    with contextlib.redirect_stderr(status):
                        result = issuer.issue(Path("/private/binding"), Path("/private/mirror"),
                                              key_path, private / "manifest", before_path, after_path,
                                              output, challenge, 2, 3, "c" * 40)
                    notification = json.loads(status.getvalue())
                    self.assertEqual("awaiting_after_snapshot", notification["status"])
                    self.assertEqual(challenge, notification["challenge"])
                    self.assertNotIn("provider_head_sha", status.getvalue())
                self.assertEqual("issued", result["status"])
                self.assertEqual(0o600, output.stat().st_mode & 0o777)
                with patch.object(common, "verifier", return_value=(config, spki, "d" * 64)):
                    payload, _ = common.grant(output)
                self.assertEqual(binding.provider, payload["provider"])
                self.assertEqual(binding.external_repository_id, payload["external_repository_id"])
                self.assertEqual("c" * 40, payload["target_sha"])
                self.assertEqual(challenge, payload["challenge"])
                self.assertEqual(hashlib.sha256(before_path.read_bytes()).hexdigest(),
                                 payload["snapshot_before_sha256"])
                self.assertEqual(hashlib.sha256(after_path.read_bytes()).hexdigest(),
                                 payload["snapshot_after_sha256"])


class RecoveryBindingSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.details = {"status": "ready", "connection_id": 2, "repository_id": 3,
                        "project_id": 4, "provider": "github", "provider_instance": "github.com",
                        "external_repository_id": "12345", "checkpoint_ref": "refs/heads/main",
                        "checkpoint_sha": "b" * 40, "binding_sha256": "a" * 64,
                        "work_present": False}
        self.deployment = "00000000-0000-4000-8000-000000000001"
        self.challenge = "c" * 32

    def raw(self, snapshot_id, *, captured_at_ms=None, challenge=None, binding=None):
        data = {"version": 1, "snapshot_id": snapshot_id, "challenge": challenge or self.challenge,
                "deployment_id": self.deployment,
                "captured_at_ms": captured_at_ms if captured_at_ms is not None else time.time_ns() // 1_000_000,
                "binding": binding or self.details}
        return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()

    def test_importer_capture_reads_binding_twice_and_writes_nonsecret_artifact(self):
        import tempfile
        from tools import git_host_recovery_binding_snapshot as snapshot

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "binding.json"
            with patch.object(snapshot, "verifier", return_value=({"deployment_id": self.deployment}, b"", "d" * 64)), \
                 patch.object(snapshot, "rails_call", side_effect=[self.details, self.details]) as read:
                result = snapshot.capture(2, 3, self.challenge, output)
            self.assertEqual("captured", result["status"])
            self.assertEqual(2, read.call_count)
            self.assertEqual(0o600, output.stat().st_mode & 0o777)
            artifact = json.loads(output.read_text())
            self.assertEqual(self.details, artifact["binding"])
            self.assertEqual(self.challenge, artifact["challenge"])
            self.assertNotIn("DATABASE_URL", output.read_text())
            with patch.object(snapshot, "verifier", return_value=({"deployment_id": self.deployment}, b"", "d" * 64)), \
                 patch.object(snapshot, "rails_call", side_effect=[self.details, {**self.details, "work_present": True}]):
                with self.assertRaises(SyncError):
                    snapshot.capture(2, 3, self.challenge, Path(directory) / "changed.json")
            self.assertFalse((Path(directory) / "changed.json").exists())

    def test_after_snapshot_must_follow_notification_and_timeout_is_bounded(self):
        import tempfile
        from tools import git_host_recovery_grant as issuer

        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory)
            before, after = private / "before", private / "after"
            before.write_bytes(self.raw("d" * 32))
            before.chmod(0o600)
            bridge = issuer.SnapshotBridge(before, after, self.challenge, self.deployment)
            self.assertEqual(self.details, bridge(2, 3, 1))
            status = io.StringIO()
            with contextlib.redirect_stderr(status), self.assertRaises(SyncError) as failure:
                bridge(2, 3, 0.01)
            self.assertEqual("snapshot_timeout", failure.exception.code)
            self.assertEqual("awaiting_after_snapshot", json.loads(status.getvalue())["status"])
            self.assertFalse(after.exists())

        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory)
            before, after = private / "before", private / "after"
            before.write_bytes(self.raw("d" * 32))
            before.chmod(0o600)
            bridge = issuer.SnapshotBridge(before, after, self.challenge, self.deployment)
            bridge(2, 3, 1)
            after.write_bytes(self.raw("e" * 32, captured_at_ms=time.time_ns() // 1_000_000 - 2000))
            after.chmod(0o600)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SyncError) as failure:
                bridge(2, 3, 1)
            self.assertEqual("snapshot_mismatch", failure.exception.code)

    def test_changed_challenge_binding_or_snapshot_id_refuses(self):
        import tempfile
        from tools import git_host_recovery_grant as issuer

        cases = [
            {"challenge": "e" * 32},
            {"binding": {**self.details, "checkpoint_sha": "f" * 40}},
            {"snapshot_id": "d" * 32},
        ]
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                private = Path(directory)
                before, after = private / "before", private / "after"
                before.write_bytes(self.raw("d" * 32))
                before.chmod(0o600)
                bridge = issuer.SnapshotBridge(before, after, self.challenge, self.deployment)
                bridge(2, 3, 1)
                kwargs = {key: value for key, value in case.items() if key != "snapshot_id"}
                after.write_bytes(self.raw(case.get("snapshot_id", "e" * 32), **kwargs))
                after.chmod(0o600)
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SyncError):
                    bridge(2, 3, 1)


class RecoveryApplyCLITest(unittest.TestCase):
    def test_precheck_releases_mirror_flock_before_write_bridge(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        from tools import git_host_recovery_apply as worker

        state = {"mirror_held": False, "bridge_calls": 0}
        data = {"connection_id": 2, "repository_id": 3, "project_id": 4,
                "binding_sha256": "a" * 64, "provider": "github",
                "provider_instance": "github.com", "external_repository_id": "12345",
                "ref": "refs/heads/main", "old_sha": "b" * 40,
                "target_sha": "c" * 40, "expires_at": int(time.time()) + 300}
        binding = {"status": "ready", "connection_id": 2, "repository_id": 3,
                   "project_id": 4, "provider": "github", "provider_instance": "github.com",
                   "external_repository_id": "12345", "binding_sha256": "a" * 64,
                   "checkpoint_ref": "refs/heads/main", "checkpoint_sha": "b" * 40,
                   "work_present": False}

        @contextmanager
        def worker_lock(_path):
            yield

        @contextmanager
        def mirror_lock(_path):
            state["mirror_held"] = True
            try:
                yield
            finally:
                state["mirror_held"] = False

        def bridge(script, args, **_kwargs):
            state["bridge_calls"] += 1
            if state["bridge_calls"] == 1:
                return binding
            self.assertFalse(state["mirror_held"])
            return {"status": "completed"}

        git = SimpleNamespace(check_capacity=lambda _mirror: None,
                              verify_push=lambda *_args: None,
                              _run=lambda *_args: (0, "1\n"))
        mirrors = SimpleNamespace(validate=lambda mirror: mirror)
        with patch.object(worker.os, "geteuid", return_value=1000), \
             patch.object(worker, "grant", return_value=(data, "d" * 64)), \
             patch.object(worker, "verifier", return_value=({}, b"spki", "e" * 64)), \
             patch.object(worker, "read_registry", return_value={3: Path("/operator/mirror.git")}), \
             patch.object(worker, "MirrorRoot", return_value=mirrors), \
             patch.object(worker, "LocalGit", return_value=git), \
             patch.object(worker, "single_worker_lock", side_effect=worker_lock), \
             patch.object(worker, "mirror_import_lock", side_effect=mirror_lock), \
             patch.object(worker, "rails_call", side_effect=bridge):
            result = worker.apply(2, 3, Path("/private/grant"), Path("/private/registry"),
                                  Path("/operator"))
        self.assertEqual({"status": "completed"}, result)
        self.assertEqual(2, state["bridge_calls"])

    def test_moved_mirror_blocks_write_bridge(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        from tools import git_host_recovery_apply as worker

        data = {"connection_id": 2, "repository_id": 3, "project_id": 4,
                "binding_sha256": "a" * 64, "provider": "github",
                "provider_instance": "github.com", "external_repository_id": "12345",
                "ref": "refs/heads/main", "old_sha": "b" * 40,
                "target_sha": "c" * 40, "expires_at": int(time.time()) + 300}
        binding = {"status": "ready", "connection_id": 2, "repository_id": 3,
                   "project_id": 4, "provider": "github", "provider_instance": "github.com",
                   "external_repository_id": "12345", "binding_sha256": "a" * 64,
                   "checkpoint_ref": "refs/heads/main", "checkpoint_sha": "b" * 40,
                   "work_present": False}

        @contextmanager
        def lock(_path):
            yield

        def moved(*_args):
            raise SyncError("head_mismatch")

        git = SimpleNamespace(check_capacity=lambda _mirror: None, verify_push=moved)
        with patch.object(worker.os, "geteuid", return_value=1000), \
             patch.object(worker, "grant", return_value=(data, "d" * 64)), \
             patch.object(worker, "verifier", return_value=({}, b"spki", "e" * 64)), \
             patch.object(worker, "read_registry", return_value={3: Path("/operator/mirror.git")}), \
             patch.object(worker, "MirrorRoot", return_value=SimpleNamespace(validate=lambda mirror: mirror)), \
             patch.object(worker, "LocalGit", return_value=git), \
             patch.object(worker, "single_worker_lock", side_effect=lock), \
             patch.object(worker, "mirror_import_lock", side_effect=lock), \
             patch.object(worker, "rails_call", return_value=binding) as bridge:
            with self.assertRaises(SyncError):
                worker.apply(2, 3, Path("/private/grant"), Path("/private/registry"),
                             Path("/operator"))
        self.assertEqual(1, bridge.call_count)


if __name__ == "__main__":
    unittest.main()
