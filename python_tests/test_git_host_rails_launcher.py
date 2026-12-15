# SPDX-License-Identifier: GPL-2.0-or-later
"""Root launcher request boundary before any child can start."""

from __future__ import annotations

import unittest
import array
import json
import os
import socket
import tempfile
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tools import git_host_rails_launcher as launcher


REQUEST = {
    "script": "readback", "argv": ["sync_binding", "41", "72"],
    "timeout": 10, "output_limit": 8192,
    "run_id": "e0bf87a7-d8c4-4cf6-8d2c-1bf6d6cab053",
    "fingerprint": "a" * 64, "nonce": "b" * 32,
    "broker_instance": "521b90d9-996b-4e75-ac3c-5a3a50fec490",
}


class LauncherRequestTest(unittest.TestCase):
    def test_inherited_unix_listener_uses_path_identity_not_sockfs_inode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bridge.sock"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(str(path))
                listener.listen()
                info = path.lstat()
                identity = (info.st_dev, info.st_ino)
                self.assertNotEqual(identity, (os.fstat(listener.fileno()).st_dev,
                                               os.fstat(listener.fileno()).st_ino))
                self.assertTrue(launcher.inherited_listener_matches(listener, path, identity))
                self.assertFalse(launcher.inherited_listener_matches(listener, path, (0, 0)))
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as unbound:
                    self.assertFalse(launcher.inherited_listener_matches(unbound, path, identity))
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp:
                    tcp.bind(("127.0.0.1", 0))
                    tcp.listen()
                    self.assertFalse(launcher.inherited_listener_matches(tcp, path, identity))
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as other:
                    other_path = Path(directory) / "other.sock"
                    other.bind(str(other_path))
                    other.listen()
                    self.assertFalse(launcher.inherited_listener_matches(other, path, identity))
                path.unlink()
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as replacement:
                    replacement.bind(str(path))
                    replacement.listen()
                    self.assertFalse(launcher.inherited_listener_matches(listener, path, identity))

    def test_malformed_nonfinal_output_retires_only_exact_root_proof(self) -> None:
        service = object.__new__(launcher.RootLauncherService)
        service.instance = str(uuid.uuid4())
        service.boot_id = str(uuid.uuid4())
        service.rails_uid = 2303
        service.cgroup_root = launcher.CGROUP_ROOT
        service.journal = SimpleNamespace(prepare=mock.Mock(), mark_reaped=mock.Mock(
            return_value={"state": "reaped"}))
        service.proofs = {}
        service.ambiguous = {}
        failures = (b"", b"junk\n", b'{"a":1,"a":2}\n', b"\xff\n", b"[]\n")
        with (mock.patch.object(launcher, "_trusted_path"),
              mock.patch.object(launcher, "launch_isolated") as launch,
              mock.patch.object(launcher, "release_proof") as release,
              mock.patch.object(service, "_live", side_effect=lambda identity: (
                  service.proofs[(identity[0], identity[2])][1], {"state": "reaped"}, None))):
            for index in range(129):
                output = failures[index % len(failures)]
                proof = SimpleNamespace(pidfd=100 + index, output=output, exit_code=1)
                launch.return_value = proof
                request = launcher.LaunchRequest(
                    "readback", ("sync_binding", "41", "72"), 10, 8192,
                    str(uuid.uuid4()), "a" * 64, os.urandom(16).hex(), str(uuid.uuid4()))
                with self.assertRaises(launcher.LauncherError):
                    service._launch_under_gate(request)
                self.assertEqual({}, service.proofs)
            self.assertEqual(129, release.call_count)
            self.assertEqual(129, launch.call_count)

    def test_final_and_abort_malformed_output_keep_terminal_proof(self) -> None:
        service = object.__new__(launcher.RootLauncherService)
        service.instance = str(uuid.uuid4())
        service.boot_id = str(uuid.uuid4())
        service.rails_uid = 2303
        service.cgroup_root = launcher.CGROUP_ROOT
        service.journal = SimpleNamespace(prepare=mock.Mock(), mark_reaped=mock.Mock(
            return_value={"state": "reaped"}))
        service.proofs = {}
        service.ambiguous = {}
        proof = SimpleNamespace(pidfd=123, output=b"invalid\n", exit_code=1)
        with (mock.patch.object(launcher, "_trusted_path"),
              mock.patch.object(launcher, "launch_isolated", return_value=proof),
              mock.patch.object(launcher, "release_proof") as release):
            for script in ("audit_final", "audit_abort"):
                request = launcher.LaunchRequest(
                    script, ("synthetic",), 10, 1024, str(uuid.uuid4()),
                    "a" * 64, os.urandom(16).hex(), str(uuid.uuid4()))
                with self.assertRaises(launcher.LauncherError):
                    service._launch_under_gate(request)
                self.assertIn((request.run_id, request.nonce), service.proofs)
            release.assert_not_called()

    def test_nonfinal_retirement_failure_keeps_proof_and_refuses(self) -> None:
        service = object.__new__(launcher.RootLauncherService)
        service.instance = str(uuid.uuid4())
        service.boot_id = str(uuid.uuid4())
        service.rails_uid = 2303
        service.cgroup_root = launcher.CGROUP_ROOT
        service.journal = SimpleNamespace(prepare=mock.Mock(), mark_reaped=mock.Mock(
            return_value={"state": "reaped"}))
        service.proofs = {}
        service.ambiguous = {}
        proof = SimpleNamespace(pidfd=123, output=b"invalid\n", exit_code=1)
        request = launcher.LaunchRequest(
            "audit_reserve", ("reserve", REQUEST["run_id"], "a" * 64,
                              REQUEST["broker_instance"], "1"),
            10, 1024, str(uuid.uuid4()), "a" * 64, os.urandom(16).hex(),
            str(uuid.uuid4()))
        with (mock.patch.object(launcher, "_trusted_path"),
              mock.patch.object(launcher, "launch_isolated", return_value=proof),
              mock.patch.object(launcher, "release_proof", side_effect=launcher.LauncherError()),
              mock.patch.object(service, "_live", return_value=(proof, {"state": "reaped"}, None))):
            with self.assertRaises(launcher.LauncherError):
                service._launch_under_gate(request)
        self.assertIn((request.run_id, request.nonce), service.proofs)

    def test_no_launch_identity_requires_exact_final_nonce_without_payload(self) -> None:
        instance = "1c5931be-c375-49d5-8729-4ad0f4e70c8b"
        boot = "844fe3af-c5d6-4e0e-879c-d74bb60b9236"
        value = {
            "operation": "no_launch", "script": "audit_final",
            "run_id": REQUEST["run_id"], "fingerprint": REQUEST["fingerprint"],
            "nonce": REQUEST["nonce"], "broker_instance": REQUEST["broker_instance"],
            "launcher_instance": instance, "boot_id": boot,
        }
        parsed = launcher.parse_no_launch_request(value, instance, boot)
        self.assertEqual("audit_final", parsed.script)
        self.assertEqual((), parsed.argv)
        for changed in (dict(value, argv=["final"]), dict(value, script="audit_abort"),
                        dict(value, nonce="0"), dict(value, launcher_instance=boot),
                        dict(value, broker_instance=boot.upper())):
            with self.assertRaises(launcher.LauncherError):
                launcher.parse_no_launch_request(changed, instance, boot)

    def test_only_fixed_bridge_id_and_typed_arguments_are_accepted(self) -> None:
        parsed = launcher.parse_launch_request(REQUEST)
        self.assertEqual("readback", parsed.script)
        self.assertEqual(("sync_binding", "41", "72"), parsed.argv)
        invalid = (
            dict(REQUEST, script="../../bin/sh"),
            dict(REQUEST, argv=["sync_binding", "0", "72"]),
            dict(REQUEST, argv=["sync_binding", "41", "72", "extra"]),
            dict(REQUEST, argv=["/bin/sh", "-c", "id"]),
            dict(REQUEST, timeout=True),
            dict(REQUEST, timeout=float("nan")),
            dict(REQUEST, output_limit=8193),
            dict(REQUEST, run_id=REQUEST["run_id"].upper()),
            dict(REQUEST, fingerprint="A" * 64),
            dict(REQUEST, nonce="g" * 32),
            dict(REQUEST, broker_instance="521b90d9-996b-1e75-ac3c-5a3a50fec490"),
            dict(REQUEST, env={"PATH": "/tmp"}),
            dict(REQUEST, command="/bin/sh"),
        )
        for value in invalid:
            with self.subTest(keys=tuple(value)), self.assertRaises(launcher.LauncherError):
                launcher.parse_launch_request(value)

    def test_unprivileged_runtime_fails_before_child_launch(self) -> None:
        with self.assertRaises(launcher.LauncherError):
            launcher.check_service_runtime()
        with self.assertRaises(launcher.LauncherError):
            launcher.launch_isolated(("/usr/bin/true",), {}, 2303,
                Path("/sys/fs/cgroup/redmine-stageb-launcher"),
                REQUEST["run_id"], REQUEST["fingerprint"], REQUEST["nonce"],
                timeout=1, output_limit=1024)

    def test_frame_rejects_duplicate_keys_and_descriptor_injection(self) -> None:
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            writer.sendall(b'{"a":1,"a":2}\n')
            with self.assertRaises(launcher.LauncherError):
                launcher._recv_frame(reader)
        finally:
            reader.close()
            writer.close()
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        read_fd, write_fd = os.pipe()
        try:
            before = len(os.listdir("/proc/self/fd"))
            writer.sendmsg([b'{}\n'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                         array.array("i", [write_fd]).tobytes())])
            with self.assertRaises(launcher.LauncherError):
                launcher._recv_frame(reader)
            self.assertEqual(before, len(os.listdir("/proc/self/fd")))
        finally:
            os.close(read_fd)
            os.close(write_fd)
            reader.close()
            writer.close()

    def test_terminal_response_passes_exact_pidfd_only_to_broker_uid(self) -> None:
        child = os.fork()
        if child == 0:
            os._exit(0)
        pidfd = os.pidfd_open(child)
        os.waitid(os.P_PIDFD, pidfd, os.WEXITED)
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        class Service:
            called = False

            def handle(self, value):
                self.called = True
                return {"ok": True, "result": {"status": "synthetic"}}, pidfd

        service = Service()
        thread = threading.Thread(target=launcher._serve_connection,
                                  args=(writer, SimpleNamespace(broker_uid=os.geteuid()), service))
        try:
            thread.start()
            reader.sendall(b'{}\n')
            payload, controls, flags, _address = reader.recvmsg(4096, socket.CMSG_SPACE(4))
            descriptors = []
            for level, kind, value in controls:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    received = array.array("i")
                    received.frombytes(value[:received.itemsize])
                    descriptors.extend(received)
            self.assertEqual(0, flags & socket.MSG_CTRUNC)
            self.assertTrue(service.called)
            self.assertEqual({"ok": True, "result": {"status": "synthetic"}}, json.loads(payload))
            self.assertEqual(1, len(descriptors))
            self.assertEqual(os.fstat(pidfd).st_ino, os.fstat(descriptors[0]).st_ino)
            os.close(descriptors[0])
        finally:
            reader.close()
            writer.close()
            thread.join(timeout=2)
            os.close(pidfd)


if __name__ == "__main__":
    unittest.main()
