# SPDX-License-Identifier: GPL-2.0-or-later
"""Security boundaries for the credentialed Git host Rails broker."""

from __future__ import annotations

import os
import socket
import threading
import unittest
from pathlib import Path
from unittest import mock

from tools import git_host_rails_broker as server
from tools import git_host_rails_broker_client as client
from tools import git_host_sync_worker as worker
from tools import git_host_change_request_readback as readback
from tools import git_host_change_request_discover as discover
from tools import git_host_change_request_snapshot as snapshot
from tools import git_host_change_request_discovery_snapshot as discovery_snapshot
from tools import git_host_change_request_refresh_worker as refresh
from tools import git_host_change_request_discovered_state as discovered_state
from tools import git_host_sync_provider_head as provider_head


POLICY = client.Policy(fetch_uid=1001, broker_uid=1002, ipc_gid=1003)
RUN_ID = "12345678-1234-4234-8234-123456789abc"
DIGEST = "a" * 64


class BrokerTest(unittest.TestCase):
    def test_fixed_dispatch_accepts_existing_entrypoint_shapes(self) -> None:
        cases = (
            ("readback", ["41", "7"]),
            ("readback", ["binding", "41"]),
            ("readback", ["sync_binding", "41", "72"]),
            ("readback", ["observed", "41", "7,8"]),
            ("known_audit", ["known_page", "41", "0"]),
            ("snapshot", ["lookup", "41", RUN_ID, "5", "github", "github.com",
                          "12345", "example/sync", "-", DIGEST]),
            ("snapshot", ["persist", "41", RUN_ID, "5", "github", "github.com",
                          "12345", "example/sync", "-", "0", "1", DIGEST, "[]", DIGEST]),
            ("discovery_snapshot", ["lookup", "41", RUN_ID, "5", "github", "github.com",
                                    "12345", "example/sync", "-", "/private/token", "open", DIGEST]),
            ("discovery_snapshot", ["persist", "41", RUN_ID, "5", "github", "github.com",
                                    "12345", "example/sync", "-", "/private/token", "open",
                                    "1", "time", DIGEST, "[]", DIGEST]),
            ("discovery_snapshot", ["lookup", "41", RUN_ID, "5", "github", "github.com",
                                    "12345", "example/sync", "-", "/private/token", "open", DIGEST, "2"]),
            ("discovery_snapshot", ["persist", "41", RUN_ID, "5", "github", "github.com",
                                    "12345", "example/sync", "-", "/private/token", "open",
                                    "1", "time", DIGEST, "[]", DIGEST, "2", "1", DIGEST]),
            ("refresh", ["next", "41"]),
            ("refresh", ["complete", "41", "7", RUN_ID]),
            ("refresh", ["fail", "41", "7", RUN_ID, "timeout"]),
            ("discovered_state", ["lookup", "41", RUN_ID, "87654321-1234-4234-8234-123456789abc",
                                  "7", "5", "github", "github.com", "12345", "example/sync", "-",
                                  "/private/token", DIGEST]),
            ("discovered_state", ["persist", "41", RUN_ID,
                                  "87654321-1234-4234-8234-123456789abc", "7", "5", "github",
                                  "github.com", "12345", "example/sync", "-", "/private/token",
                                  DIGEST, "open", "time", DIGEST]),
        )
        for script, argv in cases:
            with self.subTest(script=script, argv=argv):
                self.assertTrue(server.valid_argv(script, argv))

    def test_unknown_role_script_operation_and_shape_cannot_launch_rails(self) -> None:
        invalid = (
            ("readback", ["sync_binding", "0", "72"]),
            ("readback", ["sync_binding", "41", "72", "x"]),
            ("readback", ["../../other.rb", "41"]),
            ("readback", ["observed", "41", "7,"]),
            ("snapshot", ["persist", "41", RUN_ID, "5"]),
            ("snapshot", ["persist", "41", RUN_ID, "5", "github", "github.com",
                          "12345", "example/sync", "-", "cursor", "1", DIGEST, "[]", DIGEST]),
            ("snapshot", ["persist", "41", RUN_ID, "5", "github", "github.com",
                          "12345", "example/sync", "-", "0", "yes", DIGEST, "[]", DIGEST]),
            ("discovery_snapshot", ["lookup", "41", RUN_ID, "5", "github", "github.com",
                                    "12345", "example/sync", "-", "/private/token", "open", DIGEST, "3"]),
            ("discovery_snapshot", ["lookup", "41", RUN_ID, "5", "github", "github.com",
                                    "12345", "example/sync", "-", "/private/token", "closed", DIGEST, "2"]),
            ("discovery_snapshot", ["persist", "41", RUN_ID, "5", "github", "github.com",
                                    "12345", "example/sync", "-", "/private/token", "open",
                                    "11", "time", DIGEST, "[]", DIGEST]),
            ("discovery_snapshot", ["persist", "41", RUN_ID, "5", "github", "github.com",
                                    "12345", "example/sync", "-", "/private/token", "open",
                                    "1", "time", DIGEST, "[]", DIGEST, "3", "1", DIGEST]),
            ("discovery_snapshot", ["persist", "41", RUN_ID, "5", "github", "github.com",
                                    "12345", "example/sync", "-", "/private/token", "open",
                                    "1", "time", DIGEST, "[]", DIGEST, "2", "11", DIGEST]),
            ("refresh", ["fail", "41", "7", RUN_ID, "unknown"]),
            ("discovered_state", ["persist", "41", RUN_ID,
                                  "87654321-1234-4234-8234-123456789abc", "7", "5", "github",
                                  "github.com", "12345", "example/sync", "-", "/private/token",
                                  DIGEST, "unknown", "time", DIGEST]),
            ("refresh", ["delete", "41"]),
            ("unknown", ["sync_binding", "41", "72"]),
        )
        runner = mock.Mock(return_value=(0, b'{"status":"ready"}\n'))
        for script, argv in invalid:
            with self.subTest(script=script, argv=argv):
                self.assertFalse(server.valid_argv(script, argv))
                request = {"script": script, "argv": argv, "timeout": 10,
                           "output_limit": 8192 if script != "refresh" else 2048}
                with self.assertRaises(client.BrokerError):
                    server.dispatch(request, POLICY.fetch_uid, POLICY, runner, check_source=False)
        request = {"script": "readback", "argv": ["sync_binding", "41", "72"],
                   "timeout": 10, "output_limit": 8192}
        with self.assertRaises(client.BrokerError):
            server.dispatch(request, 2000, POLICY, runner, check_source=False)
        with self.assertRaises(client.BrokerError):
            server.dispatch(dict(request, script="../../other.rb"), POLICY.fetch_uid,
                            POLICY, runner, check_source=False)
        runner.assert_not_called()

    def test_dispatch_uses_fixed_rails_file_and_sanitized_environment(self) -> None:
        request = {"script": "readback", "argv": ["sync_binding", "41", "72"],
                   "timeout": 10, "output_limit": 8192}
        runner = mock.Mock(return_value=(0, b'{"status":"ready"}\n'))
        self.assertEqual({"status": "ready"},
                         server.dispatch(request, POLICY.fetch_uid, POLICY, runner, check_source=False))
        argv = runner.call_args.args[0]
        self.assertEqual([str(worker.RAILS), "runner",
                          str(worker.ROOT / "tools" / "git_host_change_request_readback_bridge.rb"),
                          "sync_binding", "41", "72"], argv)
        environment = runner.call_args.kwargs["env"]
        self.assertNotIn("GITHUB_TOKEN", environment)
        self.assertEqual("production", environment["RAILS_ENV"])

    def test_direct_rails_subprocess_refuses_credential_uid_and_missing_policy(self) -> None:
        with (mock.patch.object(client, "load_policy", return_value=client.Policy(
                fetch_uid=os.geteuid(), broker_uid=os.geteuid() + 1, ipc_gid=os.getegid())),
              mock.patch.object(worker.subprocess, "Popen") as popen):
            with self.assertRaises(worker.SyncError):
                worker.run_bounded([str(worker.RAILS), "runner", "/fake.rb"],
                                   timeout=1, output_limit=1024, memory_limit=1024,
                                   failure_code="bridge_failed")
            popen.assert_not_called()
        with (mock.patch.object(client, "load_policy", side_effect=client.BrokerError()),
              mock.patch.object(worker.subprocess, "Popen") as popen):
            with self.assertRaises(worker.SyncError):
                worker.run_bounded([str(worker.RAILS), "runner", "/fake.rb"],
                                   timeout=1, output_limit=1024, memory_limit=1024,
                                   failure_code="bridge_failed")
            popen.assert_not_called()

    def test_response_sender_credentials_are_checked(self) -> None:
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            reader.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            thread = threading.Thread(target=lambda: writer.sendall(b'{"ok":true}\n'))
            thread.start()
            self.assertEqual(b'{"ok":true}', client._recv_line(reader, 128, expected_uid=os.geteuid()))
            thread.join()
        finally:
            reader.close()
            writer.close()

    def test_missing_broker_blocks_existing_routes_before_token_and_provider(self) -> None:
        binding = readback.Binding(
            connection_id=41, project_id=5, provider="github", provider_instance="github.com",
            external_repository_id="12345", repository_path="example/sync",
            token_file=Path("/private/token"),
        )
        token = mock.Mock(return_value="synthetic-only")
        fetch = mock.Mock()
        with mock.patch.object(client, "call", side_effect=client.BrokerError()):
            with self.assertRaises(readback.ReadbackError):
                readback.readback(binding, 7, token_reader=token, fetch=fetch)
            with self.assertRaises(readback.ReadbackError):
                discover.discover(binding, token_reader=token, fetch_list=fetch,
                                  fetch_detail=fetch)
            with (mock.patch.object(provider_head.os, "geteuid", return_value=1000),
                  mock.patch.object(readback, "read_config", return_value=binding),
                  mock.patch.object(provider_head.mirror_fetch, "read_config", return_value=(
                      Path("/private/mirror.git"), "github", "https://github.com/example/sync.git",
                      "refs/heads/main",
                  )),
                  mock.patch.object(provider_head, "_check_ref")):
                with self.assertRaises(readback.ReadbackError):
                    provider_head.observe(Path("/private/binding.json"), Path("/private/mirror.json"),
                                          41, 72, token_reader=token, fetch=fetch)
        token.assert_not_called()
        fetch.assert_not_called()

    def test_existing_bridge_callers_fit_broker_allowlist(self) -> None:
        binding = readback.Binding(
            connection_id=41, project_id=5, provider="github", provider_instance="github.com",
            external_repository_id="12345", repository_path="example/sync",
            token_file=Path("/private/token"),
        )
        seen: list[tuple[str, list[str]]] = []

        def broker_call(script: str, argv: list[str], **_kwargs: object) -> dict[str, object]:
            self.assertTrue(server.valid_argv(script, argv), (script, argv))
            seen.append((script, argv))
            return {"status": "missing"}

        with mock.patch.object(client, "call", side_effect=broker_call):
            snapshot.bridge_call("lookup", 41, RUN_ID, *snapshot._metadata_args(binding),
                                 snapshot.binding_sha256(binding))
            discovery_snapshot.bridge_call("lookup", 41, RUN_ID,
                                           *discovery_snapshot._metadata_args(binding),
                                           "open", discovery_snapshot.binding_sha256(binding))
            refresh.bridge_call("next", 41, timeout=10)
            discovered_state.bridge_call(
                "lookup", 41, RUN_ID, "87654321-1234-4234-8234-123456789abc", 7,
                *discovery_snapshot._metadata_args(binding),
                discovery_snapshot.binding_sha256(binding),
            )
        self.assertEqual(["snapshot", "discovery_snapshot", "refresh", "discovered_state"],
                         [script for script, _argv in seen])
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            reader.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            writer.sendall(b'{"ok":true}\n')
            with self.assertRaises(client.BrokerError):
                client._recv_line(reader, 128, expected_uid=os.geteuid() + 1)
        finally:
            reader.close()
            writer.close()


if __name__ == "__main__":
    unittest.main()
