"""Stage C launcher source map cannot resolve an arbitrary script."""

import hashlib
import json
import os
import signal
import subprocess
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools import git_host_rails_launcher as launcher
from tools import git_host_rails_broker_client as client
from tools import git_host_push_head_apply_policy as apply_policy
from python_tests.test_git_host_push_head_apply_policy import RECORD


def _fifo_launcher_case(case):
    """Exercise the actual leaf open in a disposable, childless launcher gate."""
    key = case.split("_", 1)[1]
    if key == "oserror":
        key = "binding"
    path_key = {"binding": "binding_config_path", "mirror": "mirror_config_path",
                "token": "token_file_path"}[key]
    run_id = "550e8400-e29b-41d4-a716-446655440000"
    uid, gid = os.geteuid(), os.getegid()

    with tempfile.TemporaryDirectory(prefix="stagec-launch-fifo-") as directory:
        paths = {name: Path(directory) / name for name in ("binding", "mirror", "token")}
        for path in paths.values():
            path.write_bytes(b"synthetic-private-file")
            path.chmod(0o600)

        def fixture(request_run_id):
            selected = RECORD.copy()
            for name, key_name, digest_name in (
                    ("binding", "binding_config_path", "binding_metadata_sha256"),
                    ("mirror", "mirror_config_path", "mirror_metadata_sha256"),
                    ("token", "token_file_path", "token_metadata_sha256")):
                selected[key_name] = str(paths[name])
                selected[digest_name] = apply_policy.path_metadata_sha256(
                    paths[name], uid, gid, 8192)
            active = apply_policy.ApplyPolicy(run_id, 7, frozenset({3}), uid,
                                              "a" * 64, (selected,))
            snapshot = json.dumps(
                {"connection_id": 3, "repository_id": 4, "sync_binding": {},
                 "selected_binding": selected,
                 "policy": {"deployment_id": run_id, "generation": 7,
                            "policy_sha256": "a" * 64, "provider_uid": uid}},
                sort_keys=True, separators=(",", ":"))
            argv = ("--supervised-observe", "--binding-config", selected["binding_config_path"],
                    "--mirror-config", selected["mirror_config_path"], "--connection-id", "3",
                    "--repository-id", "4", "--preflight", snapshot,
                    "--preflight-sha256", hashlib.sha256(snapshot.encode()).hexdigest(),
                    "--provider-uid", str(uid))
            request = launcher.LaunchRequest("apply_observe", argv, 30, 8192,
                                             request_run_id, "f" * 64, "a" * 32, run_id)
            return active, request

        active, request = fixture(run_id)
        selected_path = Path(active.binding(3)[path_key])
        state = {"active": active, "followup": False}

        class ReachedJournal(Exception):
            pass

        def prepare(*_args):
            if state["followup"]:
                raise ReachedJournal()

        def mark_reaped(*_args):
            if case.startswith("post_") and case != "post_oserror":
                selected_path.unlink()
                os.mkfifo(selected_path, 0o600)
                selected_path.chmod(0o600)
            return {"state": "reaped"}

        service = object.__new__(launcher.RootLauncherService)
        service.proofs, service.ambiguous = {}, {}
        service.rails_uid = 3002
        service.broker_policy = client.Policy(3000, 3001, 3002, 2, 3003, 3004)
        service.journal = SimpleNamespace(prepare=prepare, mark_reaped=mark_reaped)
        service.instance, service.boot_id = run_id, run_id
        service.cgroup_root = Path("/synthetic/no-cgroup")
        if case.startswith("pre_"):
            selected_path.unlink()
            os.mkfifo(selected_path, 0o600)
            selected_path.chmod(0o600)

        real_metadata = apply_policy.path_metadata_sha256
        metadata_calls = 0

        def metadata_gate(*args, **kwargs):
            nonlocal metadata_calls
            metadata_calls += 1
            if case == "post_oserror" and metadata_calls == 4:
                raise OSError("synthetic metadata fault")
            return real_metadata(*args, **kwargs)

        owned_before = len(os.listdir("/proc/self/fd"))
        with patch.object(launcher, "_trusted_path"), \
             patch.object(apply_policy, "load_policy", side_effect=lambda: state["active"]), \
             patch.object(apply_policy, "path_metadata_sha256", side_effect=metadata_gate), \
             patch.object(launcher.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=gid)), \
             patch.object(launcher, "launch_isolated", return_value=SimpleNamespace()) as launch:
            try:
                service._launch_under_gate(request)
            except launcher.LauncherError:
                pass
            else:
                return 3
            if case.startswith("pre_") and launch.call_count != 0:
                return 4
            if case.startswith("post_") and (launch.call_count != 1 or
                                              (request.run_id, request.nonce) not in service.ambiguous or
                                              launch.call_args.kwargs.get("provider_gid") != gid):
                return 5
            if len(os.listdir("/proc/self/fd")) != owned_before:
                return 6

            selected_path.unlink()
            selected_path.write_bytes(b"synthetic-private-file")
            selected_path.chmod(0o600)
            state["active"], next_request = fixture("550e8400-e29b-41d4-a716-446655440001")
            state["followup"] = True
            try:
                service._launch_under_gate(next_request)
            except ReachedJournal:
                return 0 if launch.call_count == (0 if case.startswith("pre_") else 1) else 7
            return 8


class ApplyLauncherTest(unittest.TestCase):
    def test_reconciliation_archive_is_canonical_exclusive_and_fail_closed(self):
        from tools import git_host_rails_broker as broker_source

        run_id = "550e8400-e29b-41d4-a716-446655440000"
        nonce = "a" * 32
        argv = [""] * 11
        argv[10] = json.dumps({"reconciliation": {"ticket_id": run_id,
                                                   "application_id": 17}})
        request = launcher.LaunchRequest("apply_observe", tuple(argv), 10, 8192,
                                         run_id, "b" * 64, nonce, run_id)
        record = {"state": "reaped", "exit_code": 0, "record_sha256": "c" * 64}
        real_fstat = os.fstat

        def root_like_fstat(descriptor):
            info = real_fstat(descriptor)
            values = {key: getattr(info, key) for key in (
                "st_dev", "st_ino", "st_mode", "st_nlink", "st_size")}
            return SimpleNamespace(**values, st_uid=0, st_gid=os.getegid())

        with tempfile.TemporaryDirectory(prefix="stagec-reconcile-archive-") as directory:
            root = Path(directory) / "proofs"
            root.mkdir(mode=0o750)
            root.chmod(0o750)
            with patch.object(launcher, "RECONCILIATION_PROOF_ROOT", root), \
                 patch.object(launcher, "_trusted_path"), \
                 patch.object(broker_source, "valid_argv", return_value=True), \
                 patch.object(launcher.os, "fstat", side_effect=root_like_fstat), \
                 patch.object(launcher.os, "fchown"):
                receipt = launcher._archive_reconciliation_proof(request, record)
                file = root / f"{receipt['archive_id']}.json"
                raw = file.read_bytes()
                archive = json.loads(raw)
                self.assertEqual(raw, launcher._canonical_json(archive) + b"\n")
                self.assertEqual(archive["attestation"], record)
                self.assertEqual(receipt["archive_sha256"], hashlib.sha256(
                    launcher._canonical_json({key: value for key, value in archive.items()
                                              if key != "archive_sha256"})).hexdigest())
                self.assertEqual(file.stat().st_mode & 0o777, 0o640)
                with self.assertRaises(launcher.LauncherError):
                    launcher._archive_reconciliation_proof(request, record)
                self.assertEqual(file.read_bytes(), raw)

                second = launcher.LaunchRequest("apply_observe", tuple(argv), 10, 8192,
                                                run_id, "b" * 64, "d" * 32, run_id)
                with patch.object(launcher.os, "write", return_value=1):
                    with self.assertRaises(launcher.LauncherError):
                        launcher._archive_reconciliation_proof(second, record)
                orphan = root / f"{second.run_id}-{second.nonce}.json"
                self.assertTrue(orphan.exists())
                self.assertEqual(orphan.stat().st_mode & 0o777, 0o600)

    def test_reconciliation_retire_archives_before_releasing_live_proof(self):
        run_id = "550e8400-e29b-41d4-a716-446655440000"
        nonce = "a" * 32
        fingerprint = "b" * 64
        marker = {"ticket_id": run_id, "application_id": 17}
        argv = [""] * 11
        argv[10] = json.dumps({"reconciliation": marker})
        request = launcher.LaunchRequest("apply_observe", tuple(argv), 10, 8192,
                                         run_id, fingerprint, nonce, run_id)
        proof = SimpleNamespace(pidfd=43)
        record = {"record_sha256": "c" * 64}
        service = object.__new__(launcher.RootLauncherService)
        service.proofs = {(run_id, nonce): (request, proof, record, {})}
        service._live = lambda _identity: (proof, record, {})
        identity = {"operation": "retire", "run_id": run_id, "fingerprint": fingerprint,
                    "nonce": nonce, "broker_instance": run_id}
        order = []

        def archive(_request, _record):
            order.append("archive")
            self.assertIn((run_id, nonce), service.proofs)
            return {"archive_id": f"{run_id}-{nonce}", "archive_sha256": "d" * 64,
                    "record_sha256": "c" * 64}

        with patch.object(launcher, "_archive_reconciliation_proof", side_effect=archive), \
             patch.object(launcher, "release_proof", side_effect=lambda _proof: order.append("release")):
            response, descriptor = service.handle(identity)
        self.assertIsNone(descriptor)
        self.assertEqual(response["archive_sha256"], "d" * 64)
        self.assertEqual(order, ["archive", "release"])
        self.assertEqual(service.proofs, {})

        service.proofs = {(run_id, nonce): (request, proof, record, {})}
        with patch.object(launcher, "_archive_reconciliation_proof",
                          side_effect=launcher.LauncherError("archive_unavailable")), \
             patch.object(launcher, "release_proof", side_effect=lambda _proof: order.append("release")):
            with self.assertRaises(launcher.LauncherError):
                service.handle(identity)
        self.assertEqual(order[-1], "release")
        self.assertEqual(service.proofs, {})

    def test_invalid_provider_gid_rejected_before_fork(self):
        for gid in (0, 4294967295, -1, True, "2001"):
            with self.subTest(gid=gid), \
                 patch.object(launcher.os, "geteuid", return_value=0), \
                 patch.object(launcher, "_check_source") as check_source, \
                 patch.object(launcher.os, "fork") as fork:
                with self.assertRaises(launcher.LauncherError):
                    launcher.launch_isolated(("/usr/bin/true",), {}, 2001,
                                             Path("/synthetic/cgroup"),
                                             "550e8400-e29b-41d4-a716-446655440000",
                                             "f" * 64, "a" * 32, timeout=1,
                                             output_limit=1, provider_gid=gid)
                check_source.assert_not_called()
                fork.assert_not_called()

    def test_provider_child_uses_vetted_gid_without_second_nss_lookup(self):
        def child_case(provider_gid, observed_gid):
            marker_read, marker_write = os.pipe()
            barrier_read, barrier_write = os.pipe()
            output = os.open(os.devnull, os.O_WRONLY)
            os.write(barrier_write, b"1")
            pid = os.fork()
            if pid == 0:
                os.close(marker_read)
                os.close(barrier_write)

                def nss(_uid):
                    os.write(marker_write, b"N")
                    return SimpleNamespace(pw_gid=2002 if provider_gid is None else 0)

                def setgroups(groups):
                    os.write(marker_write, b"S" if groups == [] else b"X")

                def setgid(*args):
                    expected = 2002 if provider_gid is None else provider_gid
                    os.write(marker_write, b"G" if args == (expected,) * 3 else b"X")

                def setuid(*args):
                    os.write(marker_write, b"U" if args == (2001,) * 3 else b"X")

                def execve(*_args):
                    os.write(marker_write, b"E")
                    os._exit(0)

                with patch.object(launcher.pwd, "getpwuid", side_effect=nss), \
                     patch.object(launcher.os, "setgroups", side_effect=setgroups), \
                     patch.object(launcher.os, "setresgid", side_effect=setgid), \
                     patch.object(launcher.os, "getresgid", return_value=(observed_gid,) * 3), \
                     patch.object(launcher.os, "setresuid", side_effect=setuid), \
                     patch.object(launcher.os, "closerange"), \
                     patch.object(launcher.os, "execve", side_effect=execve):
                    launcher._drop_and_exec(("/synthetic/executable",), {}, 2001,
                                            barrier_read, output, provider_gid)
                os._exit(125)

            os.close(marker_write)
            os.close(barrier_read)
            os.close(barrier_write)
            os.close(output)
            deadline = time.monotonic() + 5
            while True:
                done, status = os.waitpid(pid, os.WNOHANG)
                if done:
                    break
                if time.monotonic() >= deadline:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
                    self.fail("synthetic child did not terminate")
                time.sleep(0.01)
            marker = os.read(marker_read, 32)
            os.close(marker_read)
            return os.waitstatus_to_exitcode(status), marker

        self.assertEqual((0, b"SGUE"), child_case(2001, 2001))
        self.assertEqual((126, b"SG"), child_case(2001, 0))
        self.assertEqual((126, b""), child_case(4294967295, 0))
        self.assertEqual((0, b"NSGUE"), child_case(None, 2002))

    def test_fifo_prelaunch_and_postchild_refuse_without_serial_hang(self):
        source_root = str(Path(__file__).resolve().parents[1])
        child = ("import sys; sys.path.insert(0, sys.argv[1]); "
                 "from python_tests.test_git_host_push_head_apply_launcher "
                 "import _fifo_launcher_case; sys.exit(_fifo_launcher_case(sys.argv[2]))")
        for case in ("pre_binding", "pre_mirror", "pre_token",
                     "post_binding", "post_mirror", "post_token", "post_oserror"):
            with self.subTest(case=case):
                proc = subprocess.Popen(
                    [sys.executable, "-I", "-S", "-c", child, source_root, case],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    self.assertEqual(proc.wait(timeout=3), 0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
                    self.fail("FIFO launcher gate blocked")

    def test_fixed_serial_response_after_launcher_error(self):
        class Connection:
            def __init__(self):
                self.sent = None

            def settimeout(self, _timeout):
                pass

            def getsockopt(self, _level, _option, _size):
                return struct.pack("3i", os.getpid(), os.geteuid(), os.getegid())

            def sendall(self, value):
                self.sent = value

        service = SimpleNamespace(handle=lambda _value: (_ for _ in ()).throw(
            launcher.LauncherError("policy_unavailable")))
        policy = SimpleNamespace(broker_uid=os.geteuid())
        refused = Connection()
        with patch.object(launcher, "_recv_frame", return_value={"operation": "launch"}):
            launcher._serve_connection(refused, policy, service)
        self.assertEqual(json.loads(refused.sent), {"ok": False, "error": "launcher_failed"})
        service.handle = lambda _value: ({"ok": True, "result": "next_synthetic_request"}, None)
        accepted = Connection()
        with patch.object(launcher, "_recv_frame", return_value={"operation": "identity"}):
            launcher._serve_connection(accepted, policy, service)
        self.assertEqual(json.loads(accepted.sent),
                         {"ok": True, "result": "next_synthetic_request"})

    def test_selected_private_files_pass_prelaunch_and_token_swap_refuses(self):
        class ReachedJournal(Exception):
            pass

        with tempfile.TemporaryDirectory(prefix="stagec-launch-") as directory:
            paths = {key: Path(directory) / name for key, name in (
                ("binding_config_path", "binding"), ("mirror_config_path", "mirror"),
                ("token_file_path", "token"))}
            selected = RECORD.copy()
            for key, path in paths.items():
                path.write_bytes(b"synthetic-private-file")
                path.chmod(0o600)
                selected[key] = str(path)
            uid, gid = os.geteuid(), os.getegid()
            for path_key, digest_key in (
                    ("binding_config_path", "binding_metadata_sha256"),
                    ("mirror_config_path", "mirror_metadata_sha256"),
                    ("token_file_path", "token_metadata_sha256")):
                selected[digest_key] = apply_policy.path_metadata_sha256(
                    Path(selected[path_key]), uid, gid, 8192)
            run_id = "550e8400-e29b-41d4-a716-446655440000"
            active = apply_policy.ApplyPolicy(run_id, 7, frozenset({3}), uid,
                                              "a" * 64, (selected,))
            snapshot = json.dumps({"connection_id": 3, "repository_id": 4,
                                   "sync_binding": {}, "selected_binding": selected,
                                   "policy": {"deployment_id": run_id, "generation": 7,
                                              "policy_sha256": "a" * 64, "provider_uid": uid}},
                                  sort_keys=True, separators=(",", ":"))
            argv = ("--supervised-observe", "--binding-config", selected["binding_config_path"],
                    "--mirror-config", selected["mirror_config_path"], "--connection-id", "3",
                    "--repository-id", "4", "--preflight", snapshot,
                    "--preflight-sha256", hashlib.sha256(snapshot.encode()).hexdigest(),
                    "--provider-uid", str(uid))
            request = launcher.LaunchRequest("apply_observe", argv, 30, 8192,
                                             run_id, "f" * 64, "a" * 32, run_id)
            service = object.__new__(launcher.RootLauncherService)
            service.proofs, service.ambiguous = {}, {}
            service.rails_uid = 3002
            service.broker_policy = client.Policy(3000, 3001, 3002, 2, 3003, 3004)
            service.journal = SimpleNamespace(prepare=lambda *_: (_ for _ in ()).throw(ReachedJournal()))
            service.instance, service.boot_id = run_id, run_id
            with patch.object(launcher, "_trusted_path"), \
                 patch.object(apply_policy, "load_policy", return_value=active), \
                 patch.object(launcher.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=gid)), \
                 patch.object(launcher, "launch_isolated") as launch:
                with self.assertRaises(ReachedJournal):
                    service._launch_under_gate(request)
                launch.assert_not_called()
                replacement = Path(directory) / "replacement"
                replacement.write_bytes(b"synthetic-private-file")
                replacement.chmod(0o600)
                os.replace(replacement, paths["token_file_path"])
                with self.assertRaises(launcher.LauncherError):
                    service._launch_under_gate(request)
                launch.assert_not_called()

    def test_two_application_ids_map_to_one_fixed_entrypoint(self):
        self.assertEqual(launcher.SCRIPT_IDS["apply_receipt"],
                         "git_host_push_head_apply_bridge.rb")
        self.assertEqual(launcher.SCRIPT_IDS["apply_commit"],
                         "git_host_push_head_apply_bridge.rb")
        self.assertNotIn("apply_admin", launcher.SCRIPT_IDS)
        self.assertNotIn("apply_provider_write", launcher.SCRIPT_IDS)

    def test_same_provider_uid_with_changed_policy_stops_before_child(self):
        run_id = "550e8400-e29b-41d4-a716-446655440000"
        prior = {"deployment_id": run_id, "generation": 7,
                 "policy_sha256": "a" * 64, "provider_uid": 2001}
        snapshot = json.dumps({"connection_id": 3, "repository_id": 4,
                               "sync_binding": {}, "policy": prior},
                              sort_keys=True, separators=(",", ":"))
        argv = ("--supervised-observe", "--binding-config", "/provider/binding.json",
                "--mirror-config", "/provider/mirror.json", "--connection-id", "3",
                "--repository-id", "4", "--preflight", snapshot,
                "--preflight-sha256", hashlib.sha256(snapshot.encode()).hexdigest(),
                "--provider-uid", "2001")
        request = launcher.LaunchRequest("apply_observe", argv, 30, 8192,
                                         run_id, "f" * 64, "a" * 32, run_id)
        service = object.__new__(launcher.RootLauncherService)
        service.proofs = {}
        service.ambiguous = {}
        service.rails_uid = 1002
        service.broker_policy = client.Policy(1000, 1001, 1002, 2, 1003, 1004)
        active = apply_policy.ApplyPolicy(run_id, 8, frozenset({3}), 2001, "b" * 64)
        with patch.object(launcher, "_trusted_path"), \
             patch.object(apply_policy, "load_policy", return_value=active), \
             patch.object(launcher.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=2001)), \
             patch.object(launcher, "launch_isolated") as launch:
            with self.assertRaises(launcher.LauncherError):
                service._launch_under_gate(request)
        launch.assert_not_called()

    def test_provider_primary_gid_refused_before_child_for_root_or_sentinel(self):
        run_id = "550e8400-e29b-41d4-a716-446655440000"
        selected = dict(RECORD)
        active = apply_policy.ApplyPolicy(run_id, 7, frozenset({3}), 2001,
                                          "a" * 64, (selected,))
        snapshot = json.dumps({"connection_id": 3, "repository_id": 4,
                               "sync_binding": {}, "selected_binding": selected,
                               "policy": {"deployment_id": run_id, "generation": 7,
                                          "policy_sha256": "a" * 64, "provider_uid": 2001}},
                              sort_keys=True, separators=(",", ":"))
        argv = ("--supervised-observe", "--binding-config", selected["binding_config_path"],
                "--mirror-config", selected["mirror_config_path"], "--connection-id", "3",
                "--repository-id", "4", "--preflight", snapshot,
                "--preflight-sha256", hashlib.sha256(snapshot.encode()).hexdigest(),
                "--provider-uid", "2001")
        request = launcher.LaunchRequest("apply_observe", argv, 30, 8192,
                                         run_id, "f" * 64, "a" * 32, run_id)
        service = object.__new__(launcher.RootLauncherService)
        service.proofs, service.ambiguous = {}, {}
        service.rails_uid = 1002
        service.broker_policy = client.Policy(1000, 1001, 1002, 2, 1003, 1004)
        for gid in (0, 4294967295, -1, True, None, "2001"):
            with self.subTest(gid=gid), patch.object(launcher, "_trusted_path"), \
                 patch.object(apply_policy, "load_policy", return_value=active), \
                 patch.object(launcher.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=gid)), \
                 patch.object(launcher, "launch_isolated") as launch:
                with self.assertRaises(launcher.LauncherError):
                    service._launch_under_gate(request)
                launch.assert_not_called()

        with patch.object(launcher, "_trusted_path"), \
             patch.object(apply_policy, "load_policy", return_value=active), \
             patch.object(launcher.pwd, "getpwuid", side_effect=KeyError("missing")), \
             patch.object(launcher, "launch_isolated") as launch:
            with self.assertRaises(launcher.LauncherError):
                service._launch_under_gate(request)
            launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
