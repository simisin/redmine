# SPDX-License-Identifier: GPL-2.0-or-later
"""Disposable Linux UID proof for the Git host Rails broker boundary."""

from __future__ import annotations

import os
import json
import shutil
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools import git_host_rails_broker as server
from tools import git_host_rails_broker_client as client


@unittest.skipUnless(
    os.environ.get("REDMINE_GIT_BROKER_OS_TEST") == "1" and os.geteuid() == 0 and shutil.which("ruby"),
    "requires an explicitly enabled disposable root container with Ruby",
)
class BrokerOsBoundaryTest(unittest.TestCase):
    def test_root_policy_rejects_mutable_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            os.chmod(directory, 0o755)
            path = Path(directory) / "policy.json"
            path.write_text(json.dumps({"version": 1, "fetch_uid": 1001,
                                        "broker_uid": 1002, "ipc_gid": 1003}), encoding="ascii")
            os.chmod(path, 0o644)
            self.assertEqual(client.Policy(1001, 1002, 1003), client.load_policy(path))
            os.chmod(path, 0o664)
            with self.assertRaises(client.BrokerError):
                client.load_policy(path)

    def test_plugin_cannot_read_token_and_separate_uid_ipc_works(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            os.chmod(directory, 0o755)
            credential = Path(directory) / "credentials"
            credential.mkdir(mode=0o700)
            os.chown(credential, 1001, 1001)
            token = credential / "token"
            token.write_text("synthetic-marker-only", encoding="ascii")
            os.chown(token, 1001, 1001)
            os.chmod(token, 0o600)

            def ruby_probe(uid: int) -> str:
                def drop() -> None:
                    os.setgroups([])
                    os.setgid(uid)
                    os.setuid(uid)

                result = subprocess.run(
                    ["ruby", "-e", "begin; File.read(ARGV.fetch(0)); puts 'allowed'; "
                     "rescue Errno::EACCES; puts 'denied'; end", str(token)],
                    capture_output=True, text=True, check=True, preexec_fn=drop,
                )
                return result.stdout.strip()

            self.assertEqual("allowed", ruby_probe(1001))
            self.assertEqual("denied", ruby_probe(1002))

            policy = client.Policy(1001, 1002, 1003)
            parent = client.SOCKET_PATH.parent
            if parent.exists():
                self.skipTest("broker runtime path already exists")
            parent.mkdir(mode=0o750)
            os.chown(parent, 0, 1003)
            os.chmod(parent, 0o750)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(str(client.SOCKET_PATH))
                os.chown(client.SOCKET_PATH, 0, 1003)
                os.chmod(client.SOCKET_PATH, 0o660)
                listener.listen(1)
                listener.settimeout(5)
                server_pid = os.fork()
                if server_pid == 0:
                    try:
                        os.setgroups([])
                        os.setgid(1002)
                        os.setuid(1002)
                        server.dispatch = lambda request, peer, _policy: (
                            {"status": "ready"} if peer == 1001 and server.valid_argv(
                                request["script"], request["argv"]
                            ) else (_ for _ in ()).throw(client.BrokerError())
                        )
                        connection, _ = listener.accept()
                        with connection:
                            server._response(connection, policy)
                        os._exit(0)
                    except BaseException:
                        os._exit(7)
                fetch_pid = os.fork()
                if fetch_pid == 0:
                    try:
                        os.setgroups([1003])
                        os.setgid(1001)
                        os.setuid(1001)
                        assert client.call("readback", ["sync_binding", "41", "72"], policy=policy) == {
                            "status": "ready"
                        }
                        os._exit(0)
                    except BaseException:
                        os._exit(8)
                _, fetch_status = os.waitpid(fetch_pid, 0)
                _, server_status = os.waitpid(server_pid, 0)
                self.assertEqual(0, fetch_status)
                self.assertEqual(0, server_status)
            client.SOCKET_PATH.unlink()


if __name__ == "__main__":
    unittest.main()
