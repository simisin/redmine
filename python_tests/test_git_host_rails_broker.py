# SPDX-License-Identifier: GPL-2.0-or-later
"""Security boundaries for the credentialed Git host Rails broker."""

from __future__ import annotations

import array
import json
import os
import hashlib
import socket
import threading
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from tools import git_host_rails_broker as server
from tools import git_host_rails_broker_client as client
from tools import git_host_rails_launcher as launcher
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
AUDIT_FINAL_DATA = {
    "policy_sha256": "f" * 64,
    "connection_id": 41, "repository_id": 42, "project_id": 43,
    "provider": "github", "provider_instance": "github.com", "external_project_id": None,
    "external_repository_id": "12345", "repository_path": "owner/repository",
    "remote": "https://github.com/owner/repository.git",
    "ref": "refs/heads/main", "binding_sha256": DIGEST, "checkpoint_ref": None,
    "checkpoint_sha": None, "work_present": False,
    "binding_config_sha256": "b" * 64, "mirror_config_sha256": "c" * 64,
    "binding_file_identity_sha256": "d" * 64,
    "mirror_file_identity_sha256": "e" * 64,
    "classification": "uninitialized", "provider_head_sha": None,
    "checked_at": None, "config_checked_at": "2026-12-14T00:00:00.000001Z",
}


def final_argv(data: dict[str, object] = AUDIT_FINAL_DATA) -> list[str]:
    return ["final", RUN_ID, DIGEST, RUN_ID, "1",
            json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)]


class BrokerTest(unittest.TestCase):
    def test_v2_read_uses_root_proof_and_rejects_nonzero_child_result(self) -> None:
        policy = client.Policy(1001, os.geteuid(), 1005, 2, 1003, 1004)
        broker_instance = "521b90d9-996b-4e75-ac3c-5a3a50fec490"
        launcher_instance = "17d7f042-520d-4199-9712-2cd11e9a35b2"
        boot_id = "a31ca7c5-4b29-4af9-8f55-4ebecdf45076"
        journal = mock.Mock(instance=broker_instance, boot_id=boot_id)
        operations: list[str] = []

        def root_call(value: dict[str, object], _policy: client.Policy,
                      *, child_status: int = 0) -> tuple[dict[str, object], int | None]:
            operations.append(value["operation"])
            if value["operation"] == "identity":
                return ({"ok": True, "broker_instance": broker_instance,
                         "launcher_instance": launcher_instance, "boot_id": boot_id}, None)
            if value["operation"] == "retire":
                return ({"ok": True, "retired": True}, None)
            child = os.fork()
            if child == 0:
                os._exit(child_status)
            pidfd = os.pidfd_open(child)
            os.waitid(os.P_PIDFD, pidfd, os.WEXITED)
            body = {
                "state": "reaped", "run_id": value["run_id"],
                "fingerprint": value["fingerprint"], "nonce": value["nonce"],
                "broker_instance": broker_instance,
                "launcher_instance": launcher_instance, "boot_id": boot_id,
                "child_pid": child, "pidfd_inode": os.fstat(pidfd).st_ino,
                "cgroup_path": str(launcher.CGROUP_ROOT / f'{value["run_id"]}-{value["nonce"]}'),
                "exit_code": child_status, "cgroup_dev": 17, "cgroup_inode": 23,
                "output_sha256": hashlib.sha256(b'{}\n').hexdigest(),
            }
            record = {**body, "record_sha256": hashlib.sha256(server._canonical_json(body)).hexdigest()}
            return ({"ok": True, "result": {"status": "ready"}, "attestation": record}, pidfd)

        self.assertEqual({"status": "ready"}, server.supervised_v2_read(
            "readback", ["sync_binding", "41", "72"], 10, 8192,
            policy, journal, root_call=root_call, check_source=False))
        self.assertEqual(["identity", "launch", "retire"], operations)
        operations.clear()
        with self.assertRaises(client.BrokerError):
            server.supervised_v2_read(
                "readback", ["sync_binding", "41", "72"], 10, 8192,
                policy, journal,
                root_call=lambda value, active: root_call(value, active, child_status=1),
                check_source=False)
        self.assertEqual(["identity", "launch", "retire"], operations)

    def test_v2_final_journals_exact_reaped_child_before_result_decision(self) -> None:
        policy = client.Policy(1001, os.geteuid(), 1005, 2, 1003, 1004)
        launcher_instance = "17d7f042-520d-4199-9712-2cd11e9a35b2"
        argv = final_argv()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "private"
            root.mkdir(mode=0o700)
            journal = server.BrokerRunJournal(policy, root, require_root_parent=False)
            saved_attestation: dict[str, object] = {}
            saved_receipt: dict[str, object] = {}

            def state_call(role: str, request: dict[str, object]) -> dict[str, object]:
                self.assertEqual("broker", role)
                self.assertEqual("status_final", request["operation"])
                return {"status": "inflight", "run_id": RUN_ID,
                        "request_fingerprint": DIGEST, "deployment_id": RUN_ID,
                        "policy_generation": 1, "connection_id": 41, "repository_id": 42}

            def root_call(value: dict[str, object], _policy: client.Policy,
                          *, status: int = 0) -> tuple[dict[str, object], int | None]:
                if value["operation"] == "identity":
                    return ({"ok": True, "broker_instance": journal.instance,
                             "launcher_instance": launcher_instance, "boot_id": journal.boot_id}, None)
                if value["operation"] == "status":
                    return ({"ok": True, "result": saved_receipt,
                             "attestation": saved_attestation}, os.dup(journal.pidfds[RUN_ID]))
                if value["operation"] == "retire":
                    return {"ok": True, "retired": True}, None
                child = os.fork()
                if child == 0:
                    os._exit(status)
                pidfd = os.pidfd_open(child)
                os.waitid(os.P_PIDFD, pidfd, os.WEXITED)
                body = {
                    "state": "reaped", "run_id": value["run_id"],
                    "fingerprint": value["fingerprint"], "nonce": value["nonce"],
                    "broker_instance": journal.instance,
                    "launcher_instance": launcher_instance, "boot_id": journal.boot_id,
                    "child_pid": child, "pidfd_inode": os.fstat(pidfd).st_ino,
                    "cgroup_path": str(launcher.CGROUP_ROOT / f'{value["run_id"]}-{value["nonce"]}'),
                    "exit_code": status, "cgroup_dev": 17, "cgroup_inode": 23,
                    "output_sha256": hashlib.sha256(b'{}\n').hexdigest(),
                }
                record = {**body, "record_sha256": hashlib.sha256(server._canonical_json(body)).hexdigest()}
                saved_attestation.update(record)
                data = AUDIT_FINAL_DATA
                receipt = {"status": "committed", "run_id": RUN_ID,
                           "request_fingerprint": DIGEST, "connection_id": 41,
                           "repository_id": 42, "provider": data["provider"], "ref": data["ref"],
                           "classification": data["classification"],
                           "checkpoint_sha": data["checkpoint_sha"],
                           "provider_head_sha": data["provider_head_sha"],
                           "work_present": data["work_present"], "checked_at": data["checked_at"],
                           "config_checked_at": data["config_checked_at"],
                           "recorded_at": "2026-12-14T00:00:02.000000Z", "authoritative": False}
                saved_receipt.update(receipt)
                return ({"ok": True, "result": receipt if status == 0 else {"status": "unavailable"},
                         "attestation": record}, pidfd)

            try:
                receipt = server.supervised_v2_final(
                    argv, 10, 8192, policy, journal,
                    root_call=root_call, state_call=state_call, check_source=False)
                self.assertEqual("committed", receipt["status"])
                with journal.gate(RUN_ID):
                    self.assertEqual("reaped", journal.load(RUN_ID)["state"])
                    server._prove_final_inactive(RUN_ID, DIGEST, journal, launcher_instance,
                                                 policy, root_call)
                self.assertIn(RUN_ID, journal.pidfds)
                blocked_root = mock.Mock()
                with self.assertRaises(client.BrokerError):
                    server.supervised_v2_final(
                        argv, 10, 8192, policy, journal,
                        root_call=blocked_root,
                        state_call=lambda role, request: dict(state_call(role, request),
                                                              status="abort_requested"),
                        check_source=False)
                blocked_root.assert_not_called()
                with self.assertRaises(client.BrokerError):
                    server.supervised_v2_final(
                        argv, 10, 8192, policy, journal,
                        root_call=root_call, state_call=state_call, check_source=False)
                terminal = lambda role, request: {
                    "status": "completed", "run_id": RUN_ID,
                    "request_fingerprint": DIGEST, "deployment_id": RUN_ID,
                    "policy_generation": 1, "connection_id": 41, "repository_id": 42,
                }
                expected_release = {"status": "released", "run_id": RUN_ID,
                                    "request_fingerprint": DIGEST}
                blocked_root = mock.Mock()
                with self.assertRaises(client.BrokerError):
                    server.supervised_v2_release(
                        RUN_ID, DIGEST, policy, journal, root_call=blocked_root,
                        state_call=lambda role, request: dict(terminal(role, request),
                                                              status="inflight"))
                with self.assertRaises(client.BrokerError):
                    server.supervised_v2_release(
                        RUN_ID, "b" * 64, policy, journal, root_call=blocked_root,
                        state_call=terminal)
                blocked_root.assert_not_called()
                with self.assertRaises(client.BrokerError):
                    server.supervised_v2_release(
                        RUN_ID, DIGEST, policy, journal,
                        root_call=lambda value, active: (
                            ({"ok": False}, None) if value["operation"] == "retire"
                            else root_call(value, active)), state_call=terminal)
                self.assertIn(RUN_ID, journal.pidfds)
                self.assertNotIn(RUN_ID, journal.released)
                self.assertEqual(expected_release, server.supervised_v2_release(
                    RUN_ID, DIGEST, policy, journal, root_call=root_call,
                    state_call=terminal))
                self.assertEqual({}, journal.pidfds)
                self.assertEqual(expected_release, server.supervised_v2_release(
                    RUN_ID, DIGEST, policy, journal, root_call=root_call,
                    state_call=terminal))
            finally:
                for descriptor in journal.pidfds.values():
                    os.close(descriptor)

    def test_v2_abort_bars_unlaunched_final_nonce_before_distinct_child(self) -> None:
        policy = client.Policy(1001, os.geteuid(), 1005, 2, 1003, 1004)
        launcher_instance = "17d7f042-520d-4199-9712-2cd11e9a35b2"
        argv = ["abort", RUN_ID, DIGEST, RUN_ID, "1", "42"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "private"
            root.mkdir(mode=0o700)
            journal = server.BrokerRunJournal(policy, root, require_root_parent=False)
            operations: list[str] = []
            saved_abort_attestation: dict[str, object] = {}

            def state_call(_role: str, _request: dict[str, object]) -> dict[str, object]:
                return {"status": "abort_requested", "run_id": RUN_ID,
                        "request_fingerprint": DIGEST, "deployment_id": RUN_ID,
                        "policy_generation": 1, "connection_id": 41, "repository_id": 42}

            def root_call(value: dict[str, object], _policy: client.Policy) -> tuple[dict[str, object], int | None]:
                operations.append(value["operation"])
                if value["operation"] == "identity":
                    return ({"ok": True, "broker_instance": journal.instance,
                             "launcher_instance": launcher_instance, "boot_id": journal.boot_id}, None)
                if value["operation"] == "no_launch":
                    body = {"state": "not_launched", "run_id": RUN_ID,
                            "fingerprint": DIGEST, "nonce": value["nonce"],
                            "broker_instance": journal.instance,
                            "launcher_instance": launcher_instance, "boot_id": journal.boot_id}
                    record = {**body, "record_sha256": hashlib.sha256(
                        server._canonical_json(body)).hexdigest()}
                    return ({"ok": True, "attestation": record}, None)
                if value["operation"] == "status":
                    return ({"ok": True, "result": {"status": "aborted", "run_id": RUN_ID,
                                                    "request_fingerprint": DIGEST},
                             "attestation": saved_abort_attestation},
                            os.dup(journal.abort_pidfds[RUN_ID]))
                if value["operation"] == "retire":
                    return {"ok": True, "retired": True}, None
                child = os.fork()
                if child == 0:
                    os._exit(0)
                pidfd = os.pidfd_open(child)
                os.waitid(os.P_PIDFD, pidfd, os.WEXITED)
                body = {"state": "reaped", "run_id": RUN_ID,
                        "fingerprint": DIGEST, "nonce": value["nonce"],
                        "broker_instance": journal.instance,
                        "launcher_instance": launcher_instance, "boot_id": journal.boot_id,
                        "child_pid": child, "pidfd_inode": os.fstat(pidfd).st_ino,
                        "cgroup_path": str(launcher.CGROUP_ROOT / f'{RUN_ID}-{value["nonce"]}'),
                        "exit_code": 0, "cgroup_dev": 17, "cgroup_inode": 23,
                        "output_sha256": hashlib.sha256(b'{}\n').hexdigest()}
                record = {**body, "record_sha256": hashlib.sha256(server._canonical_json(body)).hexdigest()}
                saved_abort_attestation.update(record)
                return ({"ok": True, "result": {"status": "aborted", "run_id": RUN_ID,
                                                  "request_fingerprint": DIGEST},
                         "attestation": record}, pidfd)

            try:
                self.assertEqual("aborted", server.supervised_v2_abort(
                    argv, 10, 2048, policy, journal,
                    root_call=root_call, state_call=state_call, check_source=False)["status"])
                self.assertEqual(["identity", "no_launch", "launch"], operations)
                with journal.gate(RUN_ID):
                    record = journal.load(RUN_ID)
                    self.assertEqual("not_launched", record["state"])
                    self.assertIsNotNone(record["root_marker_sha256"])
                self.assertTrue((root / f"{RUN_ID}.abort.json").exists())
                with journal.gate(RUN_ID):
                    marker = journal.abort_record(RUN_ID, DIGEST)
                    self.assertNotEqual(record["nonce"], marker["nonce"])
                    with self.assertRaises(client.BrokerError):
                        journal.abort_record(RUN_ID, "b" * 64)
                self.assertIn(RUN_ID, journal.abort_pidfds)
                with self.assertRaises(client.BrokerError):
                    server.supervised_v2_abort(argv, 10, 2048, policy, journal,
                                               root_call=root_call, state_call=state_call,
                                               check_source=False)
                self.assertEqual(1, operations.count("launch"))
                terminal = lambda role, request: {
                    "status": "aborted", "run_id": RUN_ID,
                    "request_fingerprint": DIGEST, "deployment_id": RUN_ID,
                    "policy_generation": 1, "connection_id": 41, "repository_id": 42,
                }
                self.assertEqual("released", server.supervised_v2_release(
                    RUN_ID, DIGEST, policy, journal, root_call=root_call,
                    state_call=terminal)["status"])
                self.assertEqual({}, journal.abort_pidfds)
                self.assertEqual(1, operations.count("retire"))
            finally:
                for descriptor in journal.abort_pidfds.values():
                    os.close(descriptor)

    def test_client_v2_role_matrix_closes_resolver_and_fetch_operations(self) -> None:
        policy = client.Policy(fetch_uid=1001, broker_uid=1002, ipc_gid=1005,
                               version=2, rails_uid=1003, resolver_uid=1004)
        for script in client.V2_FETCH_SCRIPTS:
            self.assertTrue(client._allowed_script(policy, policy.fetch_uid, script))
            self.assertFalse(client._allowed_script(policy, policy.resolver_uid, script))
        for script in client.V2_RESOLVER_SCRIPTS:
            self.assertTrue(client._allowed_script(policy, policy.resolver_uid, script))
            self.assertFalse(client._allowed_script(policy, policy.fetch_uid, script))
        for uid in (policy.broker_uid, policy.rails_uid, 0):
            for script in client.V2_FETCH_SCRIPTS | client.V2_RESOLVER_SCRIPTS:
                self.assertFalse(client._allowed_script(policy, uid, script))
        self.assertFalse(client._allowed_script(client.Policy(1001, 1002, 1005, 2, 1003, 1003),
                                               1001, "readback"))
        self.assertFalse(client._allowed_script(POLICY, POLICY.fetch_uid, "audit_final"))

    def test_terminal_release_client_requires_resolver_and_exact_identity(self) -> None:
        policy = client.Policy(1001, 1002, 1005, 2, 1003, 1004)
        expected = {"status": "released", "run_id": RUN_ID,
                    "request_fingerprint": DIGEST}
        with (mock.patch.object(client.os, "geteuid", return_value=policy.resolver_uid),
              mock.patch.object(client, "_send_request", return_value=expected) as send):
            self.assertEqual(expected, client.release_terminal(RUN_ID, DIGEST, policy=policy))
            request, active, timeout = send.call_args.args
            self.assertEqual({"operation": "audit_release", "run_id": RUN_ID,
                              "fingerprint": DIGEST}, json.loads(request))
            self.assertEqual(policy, active)
            self.assertEqual(300, timeout)
            for run_id, digest in ((RUN_ID.upper(), DIGEST), (RUN_ID, DIGEST.upper()),
                                   ("not-a-run", DIGEST), (RUN_ID, DIGEST[:-1])):
                with self.assertRaises(client.BrokerError):
                    client.release_terminal(run_id, digest, policy=policy)
            self.assertEqual(1, send.call_count)
        with (mock.patch.object(client.os, "geteuid", return_value=policy.fetch_uid),
              mock.patch.object(client, "_send_request") as send):
            with self.assertRaises(client.BrokerError):
                client.release_terminal(RUN_ID, DIGEST, policy=policy)
            send.assert_not_called()
        with mock.patch.object(client.os, "geteuid", return_value=policy.resolver_uid):
            with self.assertRaises(client.BrokerError):
                client.release_terminal(RUN_ID, DIGEST, policy=POLICY)

    def test_server_v2_request_gate_precedes_rails_execution(self) -> None:
        policy = client.Policy(1001, 1002, 1005, 2, 1003, 1004)
        fetch = {"script": "audit_final", "argv": final_argv(), "timeout": 30,
                 "output_limit": server.SCRIPTS["audit_final"][1]}
        resolver = {"script": "audit_receipt",
                    "argv": ["receipt", RUN_ID, DIGEST, RUN_ID, "1"],
                    "timeout": 30, "output_limit": server.SCRIPTS["audit_receipt"][1]}
        self.assertEqual("audit_final", server.validate_v2_request(fetch, 1001, policy)[0])
        self.assertEqual("audit_receipt", server.validate_v2_request(resolver, 1004, policy)[0])
        for peer, request in ((1004, fetch), (1001, resolver), (1002, fetch),
                              (1003, resolver), (0, fetch)):
            with self.assertRaises(client.BrokerError):
                server.validate_v2_request(request, peer, policy)
        for request in (dict(fetch, argv=final_argv()[:-1]),
                        dict(fetch, output_limit=9000),
                        dict(fetch, timeout=61),
                        dict(fetch, unexpected=True)):
            with self.assertRaises(client.BrokerError):
                server.validate_v2_request(request, 1001, policy)
        with self.assertRaises(client.BrokerError):
            server.validate_v2_request(fetch, 1001, POLICY)

    def test_v2_dispatch_routes_only_nonfinal_allowlisted_roles_to_supervisor(self) -> None:
        policy = client.Policy(1001, 1002, 1005, 2, 1003, 1004)
        journal = mock.Mock()
        request = {"script": "audit_receipt",
                   "argv": ["receipt", RUN_ID, DIGEST, RUN_ID, "1"],
                   "timeout": 10, "output_limit": 8192}
        with mock.patch.object(server, "supervised_v2_read", return_value={"status": "reserved"}) as read:
            self.assertEqual({"status": "reserved"}, server.dispatch(
                request, policy.resolver_uid, policy, journal=journal, check_source=False))
            read.assert_called_once()
            for peer in (policy.fetch_uid, policy.rails_uid, policy.broker_uid):
                with self.assertRaises(client.BrokerError):
                    server.dispatch(request, peer, policy, journal=journal, check_source=False)
            with self.assertRaises(client.BrokerError):
                server.dispatch({"script": "audit_final", "argv": final_argv(),
                                 "timeout": 10, "output_limit": 8192},
                                policy.fetch_uid, policy, journal=journal, check_source=False)
            read.assert_called_once()
        final = {"script": "audit_final", "argv": final_argv(),
                 "timeout": 10, "output_limit": 8192}
        with mock.patch.object(server, "supervised_v2_final", return_value={"status": "committed"}) as write:
            self.assertEqual({"status": "committed"}, server.dispatch(
                final, policy.fetch_uid, policy, journal=journal, check_source=False))
            with self.assertRaises(client.BrokerError):
                server.dispatch(final, policy.resolver_uid, policy,
                                journal=journal, check_source=False)
            write.assert_called_once()
        abort = {"script": "audit_abort",
                 "argv": ["abort", RUN_ID, DIGEST, RUN_ID, "1", "42"],
                 "timeout": 10, "output_limit": 2048}
        with mock.patch.object(server, "supervised_v2_abort", return_value={"status": "aborted"}) as resolve:
            self.assertEqual({"status": "aborted"}, server.dispatch(
                abort, policy.resolver_uid, policy, journal=journal, check_source=False))
            with self.assertRaises(client.BrokerError):
                server.dispatch(abort, policy.fetch_uid, policy,
                                journal=journal, check_source=False)
            resolve.assert_called_once()
        release = {"operation": "audit_release", "run_id": RUN_ID,
                   "fingerprint": DIGEST}
        with mock.patch.object(server, "supervised_v2_release", return_value={"status": "released"}) as done:
            self.assertEqual({"status": "released"}, server.dispatch(
                release, policy.resolver_uid, policy, journal=journal))
            for peer in (policy.fetch_uid, policy.rails_uid, policy.broker_uid):
                with self.assertRaises(client.BrokerError):
                    server.dispatch(release, peer, policy, journal=journal)
            with self.assertRaises(client.BrokerError):
                server.dispatch(dict(release, extra=True), policy.resolver_uid,
                                policy, journal=journal)
            done.assert_called_once()

    def test_v1_cannot_dispatch_new_audit_bridge_operations(self) -> None:
        runner = mock.Mock()
        for script, arguments in (
            ("audit_reserve", ["reserve", RUN_ID, DIGEST, RUN_ID, "1"]),
            ("audit_receipt", ["receipt", RUN_ID, DIGEST, RUN_ID, "1"]),
            ("audit_abort", ["abort", RUN_ID, DIGEST, RUN_ID, "1", "41"]),
            ("audit_final", final_argv()),
        ):
            self.assertTrue(server.valid_argv(script, arguments))
            request = {"script": script, "argv": arguments, "timeout": 10,
                       "output_limit": server.SCRIPTS[script][1]}
            with self.assertRaises(client.BrokerError):
                server.dispatch(request, POLICY.fetch_uid, POLICY, runner, check_source=False)
        runner.assert_not_called()

    def test_audit_final_argv_requires_canonical_exact_typed_payload(self) -> None:
        self.assertTrue(server.valid_argv("audit_final", final_argv()))
        for raw in (
            json.dumps(AUDIT_FINAL_DATA),
            final_argv()[-1].replace('"work_present":false', '"work_present":1'),
            final_argv()[-1].replace('"repository_id":42', '"repository_id":true'),
            final_argv()[-1].replace('"classification":"uninitialized"', '"classification":"other"'),
            final_argv()[-1].replace('"ref":"refs/heads/main"', '"ref":"refs/heads/a..b"'),
            final_argv()[-1][:-1] + ',"work_present":false}',
        ):
            self.assertFalse(server.valid_argv("audit_final", final_argv()[:-1] + [raw]))

    def test_broker_journal_pins_instance_fingerprint_and_run_gate(self) -> None:
        uid = os.geteuid()
        policy = client.Policy(uid + 1, uid, uid + 4, 2, uid + 2, uid + 3)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "private"
            root.mkdir(mode=0o700)
            journal = server.BrokerRunJournal(policy, root, require_root_parent=False)
            request = launcher.LaunchRequest(
                "audit_final", ("final", "41"), 10, 1024,
                RUN_ID, DIGEST, "b" * 32, journal.instance,
            )
            launcher_instance = "17d7f042-520d-4199-9712-2cd11e9a35b2"
            with self.assertRaises(client.BrokerError):
                journal.begin(request, launcher_instance)
            with journal.gate(RUN_ID):
                with self.assertRaises(client.BrokerError):
                    with journal.gate(RUN_ID):
                        pass
                record = journal.begin(request, launcher_instance)
                self.assertEqual("not_launched", record["state"])
                self.assertEqual(DIGEST, record["fingerprint"])
                self.assertEqual(journal.instance, record["broker_instance"])
                self.assertEqual(record, journal.load(RUN_ID))
                with self.assertRaises(client.BrokerError):
                    journal.begin(launcher.LaunchRequest(
                        request.script, request.argv, request.timeout,
                        request.output_limit, request.run_id, "c" * 64,
                        request.nonce, request.broker_instance,
                    ), launcher_instance)
            replaced = server.BrokerRunJournal(policy, root, require_root_parent=False)
            with replaced.gate(RUN_ID), self.assertRaises(client.BrokerError):
                replaced.load(RUN_ID)
            with journal.gate(RUN_ID):
                stale = root / f"{RUN_ID}.stale.tmp"
                stale.write_text("uncertain", encoding="ascii")
                with self.assertRaises(client.BrokerError):
                    journal.load(RUN_ID)
                stale.unlink()
                path = root / f"{RUN_ID}.json"
                malformed = json.loads(path.read_bytes())
                malformed["unexpected"] = True
                body = {key: item for key, item in malformed.items() if key != "record_sha256"}
                malformed["record_sha256"] = hashlib.sha256(server._canonical_json(body)).hexdigest()
                path.write_bytes(server._canonical_json(malformed) + b"\n")
                with self.assertRaises(client.BrokerError):
                    journal.load(RUN_ID)

    def test_broker_journal_excludes_launch_after_no_launch_bar(self) -> None:
        uid = os.geteuid()
        policy = client.Policy(uid + 1, uid, uid + 4, 2, uid + 2, uid + 3)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "private"
            root.mkdir(mode=0o700)
            journal = server.BrokerRunJournal(policy, root, require_root_parent=False)
            instance = str(uuid.uuid4())
            request = launcher.LaunchRequest("audit_final", ("final", "41"), 10, 1024,
                                             RUN_ID, DIGEST, "b" * 32, journal.instance)
            with journal.gate(RUN_ID):
                journal.begin(request, instance)
                body = {
                    "state": "not_launched", "run_id": RUN_ID,
                    "fingerprint": DIGEST, "nonce": request.nonce,
                    "broker_instance": journal.instance,
                    "launcher_instance": instance, "boot_id": journal.boot_id,
                }
                root_record = {**body, "record_sha256": hashlib.sha256(server._canonical_json(body)).hexdigest()}
                barred = journal.mark_no_launch_barred(request, root_record)
                self.assertEqual(root_record["record_sha256"], barred["root_marker_sha256"])
                with self.assertRaises(client.BrokerError):
                    journal.mark_prepared(request)
                with self.assertRaises(client.BrokerError):
                    journal.mark_no_launch_barred(request, root_record)

    def test_broker_journal_reaped_state_keeps_exact_live_pidfd(self) -> None:
        uid = os.geteuid()
        policy = client.Policy(uid + 1, uid, uid + 4, 2, uid + 2, uid + 3)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "private"
            root.mkdir(mode=0o700)
            journal = server.BrokerRunJournal(policy, root, require_root_parent=False)
            instance = str(uuid.uuid4())
            request = launcher.LaunchRequest("audit_final", ("final", "41"), 10, 1024,
                                             RUN_ID, DIGEST, "b" * 32, journal.instance)
            child = os.fork()
            if child == 0:
                os._exit(0)
            pidfd = os.pidfd_open(child)
            os.waitid(os.P_PIDFD, pidfd, os.WEXITED)
            try:
                with journal.gate(RUN_ID):
                    journal.begin(request, instance)
                    self.assertEqual("launch_prepared", journal.mark_prepared(request)["state"])
                    body = {
                        "state": "reaped", "run_id": RUN_ID,
                        "fingerprint": DIGEST, "nonce": request.nonce,
                        "broker_instance": journal.instance,
                        "launcher_instance": instance, "boot_id": journal.boot_id,
                        "child_pid": child, "pidfd_inode": os.fstat(pidfd).st_ino,
                        "cgroup_path": str(launcher.CGROUP_ROOT / f"{RUN_ID}-{request.nonce}"),
                        "exit_code": 0, "cgroup_dev": 17, "cgroup_inode": 23,
                        "output_sha256": hashlib.sha256(b"{}\n").hexdigest(),
                    }
                    root_record = {**body, "record_sha256": hashlib.sha256(server._canonical_json(body)).hexdigest()}
                    saved = journal.mark_reaped(request, root_record, pidfd)
                    self.assertEqual("reaped", saved["state"])
                    self.assertEqual(pidfd, journal.pidfds[RUN_ID])
                    self.assertEqual(body["pidfd_inode"], saved["pidfd_inode"])
                    with self.assertRaises(client.BrokerError):
                        journal.mark_reaped(request, root_record, pidfd)
            finally:
                os.close(pidfd)

    def test_no_launch_attestation_binds_barred_nonce_and_live_instances(self) -> None:
        request = launcher.LaunchRequest(
            "audit_final", ("final", "41"), 10, 1024, RUN_ID,
            DIGEST, "b" * 32, "521b90d9-996b-4e75-ac3c-5a3a50fec490",
        )
        instance = "17d7f042-520d-4199-9712-2cd11e9a35b2"
        boot_id = "a31ca7c5-4b29-4af9-8f55-4ebecdf45076"
        body = {
            "state": "not_launched", "run_id": request.run_id,
            "fingerprint": request.fingerprint, "nonce": request.nonce,
            "broker_instance": request.broker_instance,
            "launcher_instance": instance, "boot_id": boot_id,
        }
        record = {**body, "record_sha256": hashlib.sha256(server._canonical_json(body)).hexdigest()}
        server.verify_no_launch_attestation(record, request, instance, boot_id)
        for changed in (
            dict(record, nonce="c" * 32),
            dict(record, state="launch_prepared"),
            dict(record, launcher_instance=boot_id),
            dict(record, record_sha256="0" * 64),
        ):
            with self.assertRaises(client.BrokerError):
                server.verify_no_launch_attestation(changed, request, instance, boot_id)

    def test_launcher_reply_requires_one_pidfd_and_root_credentials(self) -> None:
        child = os.fork()
        if child == 0:
            os._exit(0)
        pidfd = os.pidfd_open(child)
        os.waitid(os.P_PIDFD, pidfd, os.WEXITED)
        response = {"ok": True, "result": {"status": "synthetic"}, "attestation": {}}
        def exchange(payload: bytes, descriptors: tuple[int, ...], *, accepted: bool) -> None:
            reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
            reader.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            try:
                controls = ([(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                              array.array("i", descriptors).tobytes())] if descriptors else [])
                writer.sendmsg([payload], controls)
                if accepted:
                    result, received = server._launcher_reply(
                        reader, "launch", expected_uid=os.geteuid())
                    self.assertEqual(response, result)
                    self.assertIsNotNone(received)
                    self.assertEqual(os.fstat(pidfd).st_ino, os.fstat(received).st_ino)
                    os.close(received)
                else:
                    before = len(os.listdir("/proc/self/fd"))
                    with self.assertRaises(client.BrokerError):
                        server._launcher_reply(reader, "launch", expected_uid=os.geteuid())
                    self.assertEqual(before, len(os.listdir("/proc/self/fd")))
            finally:
                reader.close()
                writer.close()
        try:
            raw = json.dumps(response).encode("ascii") + b"\n"
            exchange(raw, (pidfd,), accepted=True)
            exchange(raw, (), accepted=False)
            exchange(raw, (pidfd, pidfd), accepted=False)
            exchange(b'{"ok":true,"ok":true}\n', (pidfd,), accepted=False)
            exchange(raw + b'{}\n', (pidfd,), accepted=False)
            reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
            reader.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            try:
                writer.sendmsg([raw], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                        array.array("i", [pidfd]).tobytes())])
                with self.assertRaises(client.BrokerError):
                    server._launcher_reply(reader, "launch", expected_uid=os.geteuid() + 1)
            finally:
                reader.close()
                writer.close()
        finally:
            os.close(pidfd)

    def test_launcher_client_refuses_wrong_uid_and_untyped_operation_before_socket(self) -> None:
        policy = client.Policy(1001, 1002, 1005, 2, 1003, 1004)
        request = {
            "operation": "launch", "script": "readback",
            "argv": ["sync_binding", "41", "72"], "timeout": 10,
            "output_limit": 8192, "run_id": RUN_ID,
            "fingerprint": DIGEST, "nonce": "b" * 32,
            "broker_instance": "521b90d9-996b-4e75-ac3c-5a3a50fec490",
        }
        with mock.patch.object(server.socket, "socket") as connection:
            with self.assertRaises(client.BrokerError):
                server.call_launcher(request, policy)
            connection.assert_not_called()
        with (mock.patch.object(server.os, "geteuid", return_value=policy.broker_uid),
              mock.patch.object(server.socket, "socket") as connection):
            for invalid in (
                dict(request, operation="exec"),
                dict(request, script="../../bin/sh"),
                dict(request, env={"PATH": "/tmp"}),
                dict(request, argv=["sync_binding", "0", "72"]),
                dict(request, nonce="short"),
            ):
                with self.subTest(invalid=invalid), self.assertRaises(client.BrokerError):
                    server.call_launcher(invalid, policy)
            connection.assert_not_called()

    def test_launcher_attestation_requires_exact_live_reaped_pidfd(self) -> None:
        child = os.fork()
        if child == 0:
            os._exit(0)
        pidfd = os.pidfd_open(child)
        try:
            os.waitid(os.P_PIDFD, pidfd, os.WEXITED)
            request = launcher.LaunchRequest(
                "readback", ("sync_binding", "41", "72"), 10, 8192,
                RUN_ID, DIGEST, "b" * 32, "521b90d9-996b-4e75-ac3c-5a3a50fec490",
            )
            boot_id = "a31ca7c5-4b29-4af9-8f55-4ebecdf45076"
            instance = "17d7f042-520d-4199-9712-2cd11e9a35b2"
            body = {
                "state": "reaped", "run_id": request.run_id,
                "fingerprint": request.fingerprint, "nonce": request.nonce,
                "broker_instance": request.broker_instance,
                "launcher_instance": instance, "boot_id": boot_id,
                "child_pid": child, "pidfd_inode": os.fstat(pidfd).st_ino,
                "cgroup_path": str(launcher.CGROUP_ROOT / f"{request.run_id}-{request.nonce}"),
                "exit_code": 0, "cgroup_dev": 17, "cgroup_inode": 23,
                "output_sha256": hashlib.sha256(b"{}\n").hexdigest(),
            }
            record = {**body, "record_sha256": hashlib.sha256(server._canonical_json(body)).hexdigest()}
            self.assertEqual(instance, server.verify_launcher_attestation(record, request, pidfd, boot_id))
            refused_body = dict(body, exit_code=1)
            refused_record = {**refused_body, "record_sha256": hashlib.sha256(
                server._canonical_json(refused_body)).hexdigest()}
            self.assertEqual(instance, server.verify_launcher_attestation(
                refused_record, request, pidfd, boot_id))
            for changed in (
                dict(record, nonce="c" * 32),
                dict(record, fingerprint="c" * 64),
                dict(record, broker_instance=boot_id),
                dict(record, boot_id=instance),
                dict(record, child_pid=0),
                dict(record, pidfd_inode=0),
                dict(record, exit_code=1),
                dict(record, cgroup_path="/tmp/group"),
                dict(record, record_sha256="0" * 64),
                dict(record, extra=True),
            ):
                with self.subTest(changed=changed), self.assertRaises(client.BrokerError):
                    server.verify_launcher_attestation(changed, request, pidfd, boot_id)
            read_fd, write_fd = os.pipe()
            try:
                with self.assertRaises(client.BrokerError):
                    server.verify_launcher_attestation(record, request, read_fd, boot_id)
            finally:
                os.close(read_fd)
                os.close(write_fd)
        finally:
            os.close(pidfd)

    def test_v2_policy_requires_four_distinct_uids_and_disables_legacy_launch(self) -> None:
        data = {"version": 2, "fetch_uid": 1001, "broker_uid": 1002,
                "rails_uid": 1003, "resolver_uid": 1004, "ipc_gid": 1005}
        policy = client._parse_policy(data)
        self.assertEqual((2, 1001, 1002, 1003, 1004),
                         (policy.version, policy.fetch_uid, policy.broker_uid,
                          policy.rails_uid, policy.resolver_uid))
        request = {"script": "readback", "argv": ["sync_binding", "41", "72"],
                   "timeout": 10, "output_limit": 8192}
        runner = mock.Mock(return_value=(0, b'{"status":"ready"}\n'))
        for peer in (policy.fetch_uid, policy.resolver_uid):
            with self.subTest(peer=peer), self.assertRaises(client.BrokerError):
                server.dispatch(request, peer, policy, runner, check_source=False)
        runner.assert_not_called()
        with mock.patch.object(client.os, "geteuid", return_value=policy.fetch_uid):
            with self.assertRaises(client.BrokerError):
                client.call("readback", ["sync_binding", "41", "72"], policy=policy)

        invalid = (
            dict(data, rails_uid=1002),
            dict(data, resolver_uid=1001),
            dict(data, fetch_uid=0),
            dict(data, broker_uid=True),
            dict(data, version=1),
            {key: value for key, value in data.items() if key != "rails_uid"},
            dict(data, unexpected=1),
        )
        for item in invalid:
            with self.subTest(invalid=item), self.assertRaises(client.BrokerError):
                client._parse_policy(item)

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
            ("audit_reserve", ["reserve", RUN_ID, DIGEST, RUN_ID, "1"]),
            ("audit_receipt", ["receipt", RUN_ID, DIGEST, RUN_ID, "1"]),
            ("audit_abort", ["abort", RUN_ID, DIGEST, RUN_ID, "1", "41"]),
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
            ("audit_reserve", ["abort", RUN_ID, DIGEST, RUN_ID, "1"]),
            ("audit_receipt", ["receipt", RUN_ID, DIGEST, RUN_ID, "0"]),
            ("audit_abort", ["abort", RUN_ID, DIGEST, RUN_ID, "1", "0"]),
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

    def test_v2_frame_rejects_ancillary_descriptor_without_leak(self) -> None:
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        read_fd, write_fd = os.pipe()
        try:
            reader.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            before = len(os.listdir("/proc/self/fd"))
            writer.sendmsg([b'{}\n'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                         array.array("i", [write_fd]).tobytes())])
            with self.assertRaises(client.BrokerError):
                client._recv_line(reader, 128, expected_uid=os.geteuid())
            self.assertEqual(before, len(os.listdir("/proc/self/fd")))
        finally:
            os.close(read_fd)
            os.close(write_fd)
            reader.close()
            writer.close()

    def test_v2_broker_response_passes_only_checked_peer_to_journal_dispatch(self) -> None:
        uid = os.geteuid()
        policy = client.Policy(uid, uid + 1, 1005, 2, uid + 2, uid + 3)
        journal = mock.Mock()
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            reader.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            writer.sendall(b'{"script":"readback","argv":["sync_binding","41","72"],'
                           b'"timeout":10,"output_limit":8192}\n')
            with mock.patch.object(server, "dispatch", return_value={"status": "ready"}) as dispatch:
                server._response(reader, policy, journal)
                self.assertEqual({"ok": True, "result": {"status": "ready"}},
                                 json.loads(writer.recv(4096)))
                self.assertEqual(uid, dispatch.call_args.args[1])
                self.assertIs(journal, dispatch.call_args.kwargs["journal"])
        finally:
            reader.close()
            writer.close()

    def test_v2_broker_response_rejects_descriptor_before_dispatch(self) -> None:
        uid = os.geteuid()
        policy = client.Policy(uid, uid + 1, 1005, 2, uid + 2, uid + 3)
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        read_fd, write_fd = os.pipe()
        try:
            reader.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            before = len(os.listdir("/proc/self/fd"))
            writer.sendmsg([b'{}\n'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                         array.array("i", [write_fd]).tobytes())])
            with mock.patch.object(server, "dispatch") as dispatch:
                server._response(reader, policy, mock.Mock())
                self.assertEqual({"ok": False, "error": "bridge_failed"},
                                 json.loads(writer.recv(4096)))
                dispatch.assert_not_called()
            self.assertEqual(before, len(os.listdir("/proc/self/fd")))
        finally:
            os.close(read_fd)
            os.close(write_fd)
            reader.close()
            writer.close()

    def test_v2_broker_runtime_refuses_unisolated_host(self) -> None:
        policy = client.Policy(1001, os.geteuid(), 1005, 2, 1003, 1004)
        with self.assertRaises(client.BrokerError):
            server.check_v2_service_runtime(policy)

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
