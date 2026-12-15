# SPDX-License-Identifier: GPL-2.0-or-later
"""Tests for the push-head audit request and config identity boundary."""

from __future__ import annotations

import os
import array
import json
import socket
import struct
import tempfile
import threading
import unittest
from dataclasses import asdict, fields, replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tools.git_host_push_head_audit_state import (
    AuditRequest, AuditStateError, canonical_request_bytes, capture_config_identity,
    request_fingerprint, ReservationLedger, SIX_HOURS_NS, DAY_NS, MAX_DB_ID, parse_policy,
    AuditPolicy, StateCoordinator, StateService,
)
from tools import git_host_push_head_audit_state as state_module
from tools.git_host_rails_broker_client import Policy


def request() -> AuditRequest:
    return AuditRequest(
        run_id="e0bf87a7-d8c4-4cf6-8d2c-1bf6d6cab053",
        deployment_id="521b90d9-996b-4e75-ac3c-5a3a50fec490",
        policy_generation=7,
        policy_sha256="11" * 32,
        connection_id=1,
        repository_id=2,
        project_id=3,
        provider="github",
        provider_instance="github.com",
        external_project_id=None,
        external_repository_id="12345",
        repository_path="owner/repository",
        remote="https://github.com/owner/repository.git",
        ref="refs/heads/main",
        binding_sha256="22" * 32,
        checkpoint_ref="refs/heads/main",
        checkpoint_sha="a1" * 20,
        work_present=False,
        binding_config_sha256="33" * 32,
        mirror_config_sha256="44" * 32,
        binding_config_identity_sha256="55" * 32,
        mirror_config_identity_sha256="66" * 32,
    )


class RequestFingerprintTest(unittest.TestCase):
    def test_fixed_byte_fixture(self) -> None:
        encoded = canonical_request_bytes(request())
        self.assertTrue(encoded.startswith(b"redmine.git_host.push_head_audit.request.v1\0\x00\x16"))
        self.assertEqual(len(fields(AuditRequest)), 22)
        self.assertEqual(request_fingerprint(request()), "cfd8c172ff3962f971cf4493863e7a1483c56d7fda13985ee1b47f1356ca5656")

    def test_every_field_changes_fingerprint(self) -> None:
        original = request()
        changed = {
            "run_id": "e0bf87a7-d8c4-4cf6-8d2c-1bf6d6cab054",
            "deployment_id": "521b90d9-996b-4e75-ac3c-5a3a50fec491",
            "policy_generation": 8,
            "policy_sha256": "12" * 32,
            "connection_id": 4,
            "repository_id": 5,
            "project_id": 6,
            "provider": "gitlab",
            "provider_instance": "gitlab.com",
            "external_project_id": "project-1",
            "external_repository_id": "12346",
            "repository_path": "owner/other",
            "remote": "https://github.com/owner/other.git",
            "ref": "refs/heads/release",
            "binding_sha256": "23" * 32,
            "checkpoint_ref": None,
            "checkpoint_sha": None,
            "work_present": True,
            "binding_config_sha256": "34" * 32,
            "mirror_config_sha256": "45" * 32,
            "binding_config_identity_sha256": "56" * 32,
            "mirror_config_identity_sha256": "67" * 32,
        }
        for name, value in changed.items():
            with self.subTest(field=name):
                update = {name: value}
                if name == "ref":
                    update["checkpoint_ref"] = value
                if name in {"checkpoint_ref", "checkpoint_sha"}:
                    update["checkpoint_ref"] = None
                    update["checkpoint_sha"] = None
                self.assertNotEqual(request_fingerprint(original), request_fingerprint(replace(original, **update)))

    def test_database_identity_fields_use_signed_63_bit_domain(self) -> None:
        for field in ("policy_generation", "connection_id", "repository_id", "project_id"):
            with self.subTest(field=field):
                accepted = replace(request(), **{field: MAX_DB_ID})
                encoded = canonical_request_bytes(accepted)
                self.assertTrue(encoded.startswith(b"redmine.git_host.push_head_audit.request.v1\0\x00\x16"))
                self.assertIn(MAX_DB_ID.to_bytes(8, "big"), encoded)
                for rejected in (False, 0, -1, 2**63, 2**64):
                    with self.subTest(field=field, rejected=rejected):
                        with self.assertRaisesRegex(AuditStateError, "request_invalid"):
                            canonical_request_bytes(replace(request(), **{field: rejected}))

    def test_rejects_noncanonical_or_ambiguous_fields(self) -> None:
        bad = (
            {"run_id": request().run_id.upper()},
            {"run_id": "e0bf87a7-d8c4-1cf6-8d2c-1bf6d6cab053"},
            {"connection_id": True},
            {"connection_id": "1"},
            {"policy_generation": -1},
            {"policy_sha256": "AA" * 32},
            {"checkpoint_sha": "0" * 40},
            {"checkpoint_ref": None},
            {"work_present": 0},
            {"provider_instance": "x" * 4097},
            {"provider_instance": "\ud800"},
            {"provider_instance": "host\x00suffix"},
        )
        for values in bad:
            with self.subTest(fields=tuple(values)):
                with self.assertRaises(AuditStateError):
                    canonical_request_bytes(replace(request(), **values))

    def test_null_and_empty_are_distinct(self) -> None:
        with self.assertRaises(AuditStateError):
            canonical_request_bytes(replace(request(), external_project_id=""))
        self.assertNotEqual(request_fingerprint(request()), request_fingerprint(
            replace(request(), external_project_id="project-1")))

    def test_existing_git_ref_parser_rejects_noncanonical_refs(self) -> None:
        for ref in ("refs/heads/a..b", "refs/heads/a//b", "refs/heads/a.lock", "refs/heads/a/"):
            with self.subTest(ref=ref):
                with self.assertRaises(AuditStateError):
                    canonical_request_bytes(replace(request(), ref=ref, checkpoint_ref=ref))

    def test_policy_binds_enabled_generation_and_configured_ids(self) -> None:
        data = {"version": 1, "enabled": True, "deployment_id": request().deployment_id,
                "generation": 7, "connection_ids": [1, 2]}
        raw = json.dumps(data, sort_keys=True).encode()
        policy = parse_policy(raw)
        self.assertEqual(frozenset({1, 2}), policy.connection_ids)
        self.assertEqual(7, policy.generation)
        self.assertEqual(MAX_DB_ID, parse_policy(json.dumps(
            dict(data, generation=MAX_DB_ID, connection_ids=[MAX_DB_ID])).encode()).generation)
        for invalid in (
            dict(data, enabled=False), dict(data, generation=0),
            dict(data, generation=2**63), dict(data, generation=2**64),
            dict(data, connection_ids=[2**63]),
            dict(data, connection_ids=[2, 1]), dict(data, connection_ids=[1, 1]),
            dict(data, connection_ids=[True]), dict(data, connection_ids=list(range(1, 34))),
            dict(data, token_path="/private/credential"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(AuditStateError):
                parse_policy(json.dumps(invalid).encode())
        with self.assertRaises(AuditStateError):
            parse_policy(raw.replace(b'"enabled": true', b'"enabled": true, "enabled": true'))


class ConfigIdentityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name) / "private"
        self.directory.mkdir(mode=0o700)
        self.path = self.directory / "binding.json"
        self.path.write_bytes(b'{"one":1,"two":2}\n')
        self.path.chmod(0o600)

    def capture(self):
        return capture_config_identity(self.path, owner_uid=os.geteuid())

    def test_raw_rewrite_and_inode_replacement_change_identity(self) -> None:
        first = self.capture()
        self.path.write_bytes(b'{"two":2,"one":1}\n')
        second = self.capture()
        self.assertNotEqual(first.raw_sha256, second.raw_sha256)
        replacement = self.directory / "replacement"
        replacement.write_bytes(self.path.read_bytes())
        replacement.chmod(0o600)
        os.replace(replacement, self.path)
        third = self.capture()
        self.assertEqual(second.raw_sha256, third.raw_sha256)
        self.assertNotEqual(second.file_identity_sha256, third.file_identity_sha256)

    def test_refuses_symlink_and_wrong_mode(self) -> None:
        self.path.chmod(0o644)
        with self.assertRaises(AuditStateError):
            self.capture()
        self.path.chmod(0o600)
        target = self.directory / "target"
        self.path.rename(target)
        self.path.symlink_to(target)
        with self.assertRaises(AuditStateError):
            self.capture()


class StateSocketFrameTest(unittest.TestCase):
    def test_state_client_checks_root_listener_and_resolver_reply_separately(self) -> None:
        policy = Policy(os.geteuid(), os.geteuid() + 1, 1005, 2,
                        os.geteuid() + 2, os.geteuid() + 3)
        connection = mock.MagicMock()
        connection.__enter__.return_value = connection
        connection.getsockopt.return_value = struct.pack("3i", 1, 0, 0)
        response = b'{"ok":true,"result":{"status":"reserved"}}'
        with (mock.patch("tools.git_host_rails_broker_client.load_policy", return_value=policy),
              mock.patch("tools.git_host_rails_broker_client._check_source"),
              mock.patch.object(state_module, "_socket_identity", return_value=(1, 2)),
              mock.patch.object(state_module.socket, "socket", return_value=connection),
              mock.patch.object(state_module, "_recv_frame", return_value=response) as read):
            self.assertEqual({"status": "reserved"}, state_module.call_state(
                "worker", {"operation": "reserve", "request": {}}))
            read.assert_called_once_with(connection, state_module.MAX_STATE_RESPONSE,
                                         policy.resolver_uid)
            connection.getsockopt.return_value = struct.pack("3i", 1, policy.broker_uid, 0)
            with self.assertRaises(AuditStateError):
                state_module.call_state("worker", {"operation": "reserve", "request": {}})

    def test_state_service_runtime_refuses_unisolated_host(self) -> None:
        policy = Policy(1001, 1002, 1005, 2, 1003, os.geteuid())
        with self.assertRaises(AuditStateError):
            state_module.check_service_runtime(policy)

    def test_frame_requires_exact_peer_credentials_and_rejects_descriptors(self) -> None:
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(reader.close)
        self.addCleanup(writer.close)
        reader.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        writer.sendall(b'{"operation":"status_abort"}\n')
        self.assertEqual(b'{"operation":"status_abort"}',
                         state_module._recv_frame(reader, 1024, os.geteuid()))
        writer.sendall(b'{}\n')
        with self.assertRaises(AuditStateError):
            state_module._recv_frame(reader, 1024, os.geteuid() + 1)
        descriptor = os.open('/dev/null', os.O_RDONLY)
        try:
            writer.sendmsg([b'{}\n'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                         array.array('i', [descriptor]))])
            with self.assertRaises(AuditStateError):
                state_module._recv_frame(reader, 1024, os.geteuid())
        finally:
            os.close(descriptor)

    def test_response_binds_listener_role_to_peer_uid(self) -> None:
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(reader.close)
        self.addCleanup(writer.close)
        reader.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        service = mock.Mock()
        service.dispatch.return_value = {"status": "inflight"}
        policy = SimpleNamespace(fetch_uid=os.geteuid(), broker_uid=os.geteuid() + 1,
                                 resolver_uid=os.geteuid() + 2)
        writer.sendall(b'{"operation":"reserve","request":{}}\n')
        state_module._respond(reader, 'worker', service, policy)
        self.assertEqual({"ok": True, "result": {"status": "inflight"}},
                         json.loads(writer.recv(1024)))
        service.dispatch.assert_called_once()
        writer.sendall(b'{}\n')
        state_module._respond(reader, 'broker', service, policy)
        self.assertEqual({"ok": False, "error": "state_unavailable"},
                         json.loads(writer.recv(1024)))
        service.dispatch.assert_called_once()


class StateSocketIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.paths = {role: str(Path(self.temp.name) / f"{role}.sock")
                      for role in ("worker", "broker", "admin")}
        self.listeners = {}
        for role, path in self.paths.items():
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(path)
            listener.listen(8)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            self.listeners[listener] = role
        self.policy = SimpleNamespace(fetch_uid=os.geteuid(), broker_uid=os.geteuid(),
                                      resolver_uid=os.geteuid())
        self.stop = threading.Event()
        self.failures: list[Exception] = []

    def tearDown(self) -> None:
        self.stop.set()
        self.thread.join(timeout=5)
        for listener in self.listeners:
            listener.close()
        self.assertFalse(self.thread.is_alive())
        self.assertEqual([], self.failures)

    def start(self, service: StateService, limits: dict[str, int] | None = None) -> None:
        def run() -> None:
            try:
                state_module._serve(self.listeners, service, self.policy, stop=self.stop,
                                    limits=limits or state_module.ROLE_WORKERS)
            except Exception as exc:
                self.failures.append(exc)

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def call(self, role: str, message: dict[str, object]) -> dict[str, object]:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(5)
            connection.connect(self.paths[role])
            connection.sendall(json.dumps(message, sort_keys=True, separators=(",", ":")).encode() + b"\n")
            return json.loads(connection.recv(16 * 1024))

    def test_admin_abort_broker_status_chain_completes_without_deadlock(self) -> None:
        value = request()
        fingerprint = request_fingerprint(value)
        root = Path(self.temp.name) / "state"
        ledger = ReservationLedger(root, value.deployment_id, require_root_parent=False)
        ledger.provision_empty()
        policy = AuditPolicy(value.deployment_id, value.policy_generation,
                             frozenset({1}), value.policy_sha256)

        def broker(script: str, argv: list[str]) -> dict[str, object]:
            self.assertEqual("audit_abort", script)
            self.assertEqual("2", argv[-1])
            result = self.call("broker", {"operation": "status_abort", "run_id": value.run_id,
                                          "fingerprint": fingerprint})
            self.assertEqual("abort_requested", result["result"]["status"])
            return {"status": "aborted", "run_id": value.run_id,
                    "request_fingerprint": fingerprint}

        def release(run_id: str, digest: str) -> dict[str, object]:
            result = self.call("broker", {"operation": "status_terminal", "run_id": run_id,
                                          "fingerprint": digest})
            self.assertEqual("aborted", result["result"]["status"])
            return {"status": "released", "run_id": run_id,
                    "request_fingerprint": digest}

        coordinator = StateCoordinator(
            ledger, policy_loader=lambda: policy, broker_call=broker,
            release_call=release,
            clock=lambda: (1_000_000_000_000_000_000, 1_000_000_000_000,
                           ReservationLedgerTest.BOOT_A),
        )
        self.start(StateService(coordinator))
        reserved = self.call("worker", {"operation": "reserve", "request": asdict(value)})
        self.assertEqual("reserved", reserved["result"]["status"])
        aborted = self.call("admin", {"operation": "abort", "run_id": value.run_id,
                                      "fingerprint": fingerprint, "actor": "operator-1",
                                      "evidence_sha256": "c" * 64})
        self.assertEqual("aborted", aborted["result"]["status"])
        self.assertEqual("aborted", ledger.exact_status(value.run_id, fingerprint)["status"])

    def test_busy_worker_admission_closes_extra_connection(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        service = mock.Mock()

        def hold(_role: str, _request: object) -> dict[str, object]:
            entered.set()
            self.assertTrue(release.wait(60))
            return {"status": "ready"}

        service.dispatch.side_effect = hold
        self.start(service, limits={"worker": 1, "broker": 1, "admin": 1})
        first = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(first.close)
        first.settimeout(5)
        try:
            first.connect(self.paths["worker"])
            first.sendall(b'{"operation":"hold"}\n')
            self.assertTrue(entered.wait(5))
            second = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.addCleanup(second.close)
            second.settimeout(5)
            second.connect(self.paths["worker"])
            try:
                self.assertEqual(b"", second.recv(1024))
            except ConnectionResetError:
                pass
        finally:
            release.set()
        self.assertEqual("ready", json.loads(first.recv(1024))["result"]["status"])
        service.dispatch.assert_called_once_with("worker", {"operation": "hold"})


class ReservationLedgerTest(unittest.TestCase):
    BOOT_A = "200699e3-6f9b-46d3-8d31-fd9b68e89760"
    BOOT_B = "5240ed3a-407d-4b1e-b897-cf3b54842a30"

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "state"
        self.ledger = ReservationLedger(self.root, request().deployment_id,
                                        require_root_parent=False)
        self.ledger.provision_empty()

    def reserve(self, value: AuditRequest | None = None, *, wall_ns: int = 1_000_000_000_000_000_000,
                monotonic_ns: int = 1_000_000_000_000, boot_id: str = BOOT_A):
        return self.ledger.reserve(value or request(), wall_ns=wall_ns,
                                   monotonic_ns=monotonic_ns, boot_id=boot_id,
                                   configured_connection_ids=frozenset({1, 2}))

    def test_invalid_database_ids_refuse_before_ledger_or_lock_write(self) -> None:
        def inventory() -> list[tuple[str, bytes | None]]:
            return [(str(path.relative_to(self.root)), path.read_bytes() if path.is_file() else None)
                    for path in sorted(self.root.rglob("*"))]

        before = inventory()
        for field in ("policy_generation", "connection_id", "repository_id", "project_id"):
            for invalid in (False, 0, -1, 2**63, 2**64):
                with self.subTest(field=field, invalid=invalid):
                    value = replace(request(), **{field: invalid})
                    with self.assertRaises(AuditStateError) as raised:
                        self.reserve(value)
                    self.assertEqual("reservation_invalid", str(raised.exception))
                    self.assertEqual(before, inventory())

    def test_signed_maximum_can_abort_and_replay_without_new_reservation(self) -> None:
        value = replace(request(), policy_generation=MAX_DB_ID, connection_id=MAX_DB_ID,
                        repository_id=MAX_DB_ID, project_id=MAX_DB_ID)
        kwargs = {"wall_ns": 1_000_000_000_000_000_000,
                  "monotonic_ns": 1_000_000_000_000, "boot_id": self.BOOT_A,
                  "configured_connection_ids": frozenset({MAX_DB_ID})}
        first = self.ledger.reserve(value, **kwargs)
        self.assertFalse(first.replayed)
        fingerprint = request_fingerprint(value)
        self.assertEqual("abort_requested",
                         self.ledger.request_abort(value.run_id, fingerprint)["status"])
        receipt = {"status": "aborted", "run_id": value.run_id,
                   "request_fingerprint": fingerprint}
        self.assertEqual("aborted",
                         self.ledger.mark_aborted(value.run_id, fingerprint, receipt)["status"])
        before = (self.root / "ledger.jsonl").read_bytes()
        self.assertTrue(self.ledger.reserve(value, **kwargs).replayed)
        self.assertEqual(before, (self.root / "ledger.jsonl").read_bytes())

    def test_state_rpc_rejects_out_of_domain_before_ledger_or_broker(self) -> None:
        baseline = request()
        ledger = mock.Mock()
        ledger.deployment_id = baseline.deployment_id
        broker = mock.Mock()
        for field in ("policy_generation", "connection_id", "repository_id", "project_id"):
            with self.subTest(field=field):
                value = replace(baseline, **{field: 2**63})
                policy = AuditPolicy(value.deployment_id, value.policy_generation,
                                     frozenset({baseline.connection_id}), value.policy_sha256)
                coordinator = StateCoordinator(ledger, policy_loader=lambda: policy,
                                               broker_call=broker)
                with self.assertRaisesRegex(AuditStateError, "request_invalid"):
                    StateService(coordinator).dispatch(
                        "worker", {"operation": "reserve", "request": asdict(value)})
                ledger.reserve.assert_not_called()
                broker.assert_not_called()

    def mark_completed(self, value: AuditRequest) -> None:
        run_path = self.root / "runs" / f"{value.run_id}.json"
        connection_path = self.root / "connections" / f"{value.connection_id}.json"
        state = json.loads(run_path.read_bytes())
        state["status"] = "completed"
        raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        run_path.write_bytes(raw)
        connection_path.write_bytes(raw)

    def test_spent_reservation_replays_without_new_ledger_entry(self) -> None:
        first = self.reserve()
        original = (self.root / "ledger.jsonl").read_bytes()
        second = self.reserve()
        self.assertFalse(first.replayed)
        self.assertTrue(second.replayed)
        self.assertEqual(second.sequence, first.sequence)
        self.assertEqual(second.fingerprint, first.fingerprint)
        self.assertEqual((self.root / "ledger.jsonl").read_bytes(), original)
        with self.assertRaisesRegex(AuditStateError, "run_id_conflict"):
            self.reserve(replace(request(), mirror_config_sha256="77" * 32))
        with self.assertRaisesRegex(AuditStateError, "run_id_conflict"):
            self.reserve(replace(request(), repository_id=3))

    def test_exact_status_and_db_backed_terminal_transitions(self) -> None:
        value = request()
        fingerprint = request_fingerprint(value)
        self.reserve(value)
        self.assertEqual("inflight", self.ledger.exact_status(value.run_id, fingerprint)["status"])
        with self.assertRaisesRegex(AuditStateError, "run_id_conflict"):
            self.ledger.exact_status(value.run_id, "0" * 64)
        with self.assertRaisesRegex(AuditStateError, "receipt_invalid"):
            self.ledger.mark_completed(value.run_id, fingerprint, {"status": "committed"})
        self.assertEqual("abort_requested", self.ledger.request_abort(value.run_id, fingerprint)["status"])
        receipt = {"status": "committed", "run_id": value.run_id,
                   "request_fingerprint": fingerprint, "connection_id": value.connection_id,
                   "repository_id": value.repository_id,
                   "authoritative": False}
        with self.assertRaisesRegex(AuditStateError, "receipt_invalid"):
            self.ledger.mark_completed(value.run_id, fingerprint,
                                       dict(receipt, repository_id=value.repository_id + 1))
        self.assertEqual("completed", self.ledger.mark_completed(value.run_id, fingerprint, receipt)["status"])
        self.assertEqual("completed", self.ledger.mark_completed(value.run_id, fingerprint, receipt)["status"])
        with self.assertRaises(AuditStateError):
            self.ledger.request_abort(value.run_id, fingerprint)
        with self.assertRaises(AuditStateError):
            self.ledger.mark_aborted(value.run_id, fingerprint,
                                     dict(receipt, status="aborted"))

    def test_abort_terminal_requires_exact_db_result_and_blocks_later_commit(self) -> None:
        value = request()
        fingerprint = request_fingerprint(value)
        self.reserve(value)
        self.ledger.request_abort(value.run_id, fingerprint)
        with self.assertRaisesRegex(AuditStateError, "receipt_invalid"):
            self.ledger.mark_aborted(value.run_id, fingerprint,
                                     {"status": "aborted", "run_id": value.run_id,
                                      "request_fingerprint": "0" * 64})
        receipt = {"status": "aborted", "run_id": value.run_id,
                   "request_fingerprint": fingerprint}
        self.assertEqual("aborted", self.ledger.mark_aborted(value.run_id, fingerprint, receipt)["status"])
        with self.assertRaises(AuditStateError):
            self.ledger.mark_completed(value.run_id, fingerprint,
                                       dict(receipt, status="committed",
                                            connection_id=value.connection_id,
                                            repository_id=value.repository_id,
                                            authoritative=False))

    def test_interrupted_two_file_transition_blocks_new_reservation(self) -> None:
        value = request()
        fingerprint = request_fingerprint(value)
        self.reserve(value)
        run_path = self.root / "runs" / f"{value.run_id}.json"
        state = json.loads(run_path.read_bytes())
        state["status"] = "abort_requested"
        run_path.write_bytes(json.dumps(state, sort_keys=True, separators=(",", ":")).encode() + b"\n")
        with self.assertRaises(AuditStateError):
            self.ledger.exact_status(value.run_id, fingerprint)
        next_run = replace(value, run_id="6c6c5f23-e79a-4fb4-8fe1-8b6fa7c3c124", connection_id=2)
        with self.assertRaises(AuditStateError):
            self.reserve(next_run, wall_ns=1_000_000_000_000_000_000 + DAY_NS,
                         monotonic_ns=1_000_000_000_000 + DAY_NS)

    def test_coordinator_binds_policy_and_db_receipt_without_provider_replay(self) -> None:
        value = request()
        policy = AuditPolicy(value.deployment_id, value.policy_generation,
                             frozenset({1, 2}), value.policy_sha256)
        fingerprint = request_fingerprint(value)
        calls: list[tuple[str, list[str]]] = []

        def broker(script: str, argv: list[str]) -> dict[str, object]:
            calls.append((script, argv))
            return {"status": "committed", "run_id": value.run_id,
                    "request_fingerprint": fingerprint,
                    "connection_id": value.connection_id,
                    "repository_id": value.repository_id, "authoritative": False}

        coordinator = StateCoordinator(
            self.ledger, policy_loader=lambda: policy, broker_call=broker,
            release_call=lambda run_id, digest: {
                "status": "released", "run_id": run_id, "request_fingerprint": digest},
            clock=lambda: (1_000_000_000_000_000_000, 1_000_000_000_000, self.BOOT_A),
        )
        first = coordinator.reserve(asdict(value))
        self.assertEqual("reserved", first["status"])
        self.assertEqual("inflight", coordinator.broker_status(value.run_id, fingerprint)["status"])
        self.assertEqual("existing", coordinator.reserve(asdict(value))["status"])
        with self.assertRaises(AuditStateError):
            coordinator.committed_receipt(asdict(replace(value, repository_id=3)))
        self.assertEqual("committed", coordinator.committed_receipt(asdict(value))["status"])
        self.assertEqual("completed", coordinator.broker_status(value.run_id, fingerprint)["status"])
        self.assertEqual(1, len(calls))

    def test_manual_abort_uses_stored_repository_and_preserves_operator_evidence(self) -> None:
        value = request()
        fingerprint = request_fingerprint(value)
        self.reserve(value)
        calls: list[tuple[str, list[str]]] = []

        def broker(script: str, argv: list[str]) -> dict[str, object]:
            calls.append((script, argv))
            return {"status": "aborted", "run_id": value.run_id,
                    "request_fingerprint": fingerprint}

        coordinator = StateCoordinator(
            self.ledger, broker_call=broker,
            release_call=lambda run_id, digest: {
                "status": "released", "run_id": run_id, "request_fingerprint": digest})
        result = coordinator.manual_abort(value.run_id, fingerprint, "operator-1", "c" * 64)
        self.assertEqual("aborted", result["status"])
        self.assertEqual("aborted", self.ledger.exact_status(value.run_id, fingerprint)["status"])
        self.assertEqual([("audit_abort", ["abort", value.run_id, fingerprint,
                                           value.deployment_id, "7", "2"])], calls)
        path = self.root / "resolutions" / f"{value.run_id}.json"
        self.assertEqual(0o600, path.stat().st_mode & 0o777)
        self.assertEqual("operator-1", json.loads(path.read_bytes())["actor"])
        with self.assertRaises(AuditStateError):
            coordinator.manual_abort(value.run_id, fingerprint, "operator-2", "c" * 64)

    def test_release_failure_preserves_durable_completed_state(self) -> None:
        value = request()
        fingerprint = request_fingerprint(value)
        self.reserve(value)

        def broker(_script: str, _argv: list[str]) -> dict[str, object]:
            return {"status": "committed", "run_id": value.run_id,
                    "request_fingerprint": fingerprint,
                    "connection_id": value.connection_id,
                    "repository_id": value.repository_id, "authoritative": False}

        def release(run_id: str, digest: str) -> dict[str, object]:
            self.assertEqual("completed", self.ledger.exact_status(run_id, digest)["status"])
            raise AuditStateError("release_unavailable")

        policy = AuditPolicy(value.deployment_id, value.policy_generation,
                             frozenset({1, 2}), value.policy_sha256)
        coordinator = StateCoordinator(self.ledger, policy_loader=lambda: policy,
                                       broker_call=broker, release_call=release)
        with self.assertRaisesRegex(AuditStateError, "release_unavailable"):
            coordinator.committed_receipt(asdict(value))
        self.assertEqual("completed", self.ledger.exact_status(value.run_id, fingerprint)["status"])

    def test_release_failure_preserves_durable_aborted_state(self) -> None:
        value = request()
        fingerprint = request_fingerprint(value)
        self.reserve(value)

        def broker(_script: str, _argv: list[str]) -> dict[str, object]:
            return {"status": "aborted", "run_id": value.run_id,
                    "request_fingerprint": fingerprint}

        def release(run_id: str, digest: str) -> dict[str, object]:
            self.assertEqual("aborted", self.ledger.exact_status(run_id, digest)["status"])
            raise AuditStateError("release_unavailable")

        coordinator = StateCoordinator(self.ledger, broker_call=broker,
                                       release_call=release)
        with self.assertRaisesRegex(AuditStateError, "release_unavailable"):
            coordinator.manual_abort(value.run_id, fingerprint, "operator-1", "c" * 64)
        self.assertEqual("aborted", self.ledger.exact_status(value.run_id, fingerprint)["status"])

    def test_ambiguous_abort_keeps_requested_state_and_exact_evidence(self) -> None:
        value = request()
        fingerprint = request_fingerprint(value)
        self.reserve(value)

        def unavailable(_script: str, _argv: list[str]) -> dict[str, object]:
            raise AuditStateError("bridge_unavailable")

        coordinator = StateCoordinator(self.ledger, broker_call=unavailable)
        with self.assertRaisesRegex(AuditStateError, "bridge_unavailable"):
            coordinator.manual_abort(value.run_id, fingerprint, "operator-1", "c" * 64)
        self.assertEqual("abort_requested", self.ledger.exact_status(value.run_id, fingerprint)["status"])
        with self.assertRaisesRegex(AuditStateError, "resolution_invalid"):
            coordinator.manual_abort(value.run_id, fingerprint, "operator-1", "d" * 64)
        self.assertEqual("abort_requested", self.ledger.exact_status(value.run_id, fingerprint)["status"])

    def test_state_service_separates_worker_broker_and_admin_operations(self) -> None:
        value = request()
        fingerprint = request_fingerprint(value)
        policy = AuditPolicy(value.deployment_id, value.policy_generation,
                             frozenset({1, 2}), value.policy_sha256)

        def broker(_script: str, _argv: list[str]) -> dict[str, object]:
            return {"status": "aborted", "run_id": value.run_id,
                    "request_fingerprint": fingerprint}

        coordinator = StateCoordinator(
            self.ledger, policy_loader=lambda: policy, broker_call=broker,
            release_call=lambda run_id, digest: {
                "status": "released", "run_id": run_id, "request_fingerprint": digest},
            clock=lambda: (1_000_000_000_000_000_000, 1_000_000_000_000, self.BOOT_A),
        )
        service = StateService(coordinator)
        reserve = {"operation": "reserve", "request": asdict(value)}
        self.assertEqual("reserved", service.dispatch("worker", reserve)["status"])
        final = {"operation": "status_final", "run_id": value.run_id,
                 "fingerprint": fingerprint, "policy_sha256": value.policy_sha256}
        self.assertEqual("inflight", service.dispatch("broker", final)["status"])
        terminal = {"operation": "status_terminal", "run_id": value.run_id,
                    "fingerprint": fingerprint}
        with self.assertRaises(AuditStateError):
            service.dispatch("broker", terminal)
        for role, message in (("admin", reserve), ("broker", reserve),
                              ("worker", final), ("admin", final),
                              ("broker", dict(final, policy_sha256="0" * 64)),
                              ("broker", dict(final, unexpected=True))):
            with self.assertRaises(AuditStateError):
                service.dispatch(role, message)
        abort = {"operation": "abort", "run_id": value.run_id,
                 "fingerprint": fingerprint, "actor": "operator-1", "evidence_sha256": "c" * 64}
        self.assertEqual("aborted", service.dispatch("admin", abort)["status"])
        self.assertEqual("aborted", service.dispatch("broker", terminal)["status"])
        for role, changed in (("worker", terminal), ("admin", terminal),
                              ("broker", dict(terminal, fingerprint="0" * 64)),
                              ("broker", dict(terminal, connection_id=value.connection_id))):
            with self.assertRaises(AuditStateError):
                service.dispatch(role, changed)
        with self.assertRaises(AuditStateError):
            service.dispatch("broker", final)

    def test_unfinished_connection_and_unconfigured_id_refuse(self) -> None:
        self.reserve()
        second = replace(request(), run_id="6c6c5f23-e79a-4fb4-8fe1-8b6fa7c3c124")
        with self.assertRaisesRegex(AuditStateError, "state_unavailable"):
            self.reserve(second, wall_ns=1_000_000_000_000_000_000 + DAY_NS,
                         monotonic_ns=1_000_000_000_000 + DAY_NS)
        third = replace(second, connection_id=3)
        with self.assertRaisesRegex(AuditStateError, "reservation_invalid"):
            self.reserve(third)

    def test_ledger_only_crash_blocks_every_connection(self) -> None:
        self.reserve()
        (self.root / "connections" / "1.json").unlink()
        second = replace(request(), run_id="6c6c5f23-e79a-4fb4-8fe1-8b6fa7c3c124", connection_id=2)
        with self.assertRaises(AuditStateError):
            self.reserve(second)

    def test_state_only_or_old_run_loss_blocks_new_reservation(self) -> None:
        first = request()
        self.reserve(first)
        self.mark_completed(first)
        second = replace(first, run_id="6c6c5f23-e79a-4fb4-8fe1-8b6fa7c3c124")
        self.reserve(second, wall_ns=1_000_000_000_000_000_000 + SIX_HOURS_NS,
                     monotonic_ns=1_000_000_000_000 + SIX_HOURS_NS)
        (self.root / "runs" / f"{first.run_id}.json").unlink()
        third = replace(first, run_id="66cd6abd-3293-41ee-adce-8c2836dd8f9f", connection_id=2)
        with self.assertRaises(AuditStateError):
            self.reserve(third, wall_ns=1_000_000_000_000_000_000 + SIX_HOURS_NS + 1,
                         monotonic_ns=1_000_000_000_000 + SIX_HOURS_NS + 1)
        (self.root / "runs" / f"{first.run_id}.json").write_text("{}\n")
        with self.assertRaises(AuditStateError):
            self.reserve(third, wall_ns=1_000_000_000_000_000_000 + SIX_HOURS_NS + 1,
                         monotonic_ns=1_000_000_000_000 + SIX_HOURS_NS + 1)

    def test_six_hour_and_policy_generation_gates(self) -> None:
        start = request()
        self.reserve(start)
        self.mark_completed(start)
        second = replace(start, run_id="6c6c5f23-e79a-4fb4-8fe1-8b6fa7c3c124")
        with self.assertRaisesRegex(AuditStateError, "rate_limited"):
            self.reserve(second, wall_ns=1_000_000_000_000_000_000 + SIX_HOURS_NS - 1,
                         monotonic_ns=1_000_000_000_000 + SIX_HOURS_NS - 1)
        with self.assertRaisesRegex(AuditStateError, "reservation_paused"):
            self.reserve(replace(second, policy_generation=8),
                         wall_ns=1_000_000_000_000_000_000 + SIX_HOURS_NS,
                         monotonic_ns=1_000_000_000_000 + SIX_HOURS_NS)
        result = self.reserve(second, wall_ns=1_000_000_000_000_000_000 + SIX_HOURS_NS,
                              monotonic_ns=1_000_000_000_000 + SIX_HOURS_NS)
        self.assertEqual(result.sequence, 2)

    def test_boot_change_pauses_automatic_pass(self) -> None:
        start = request()
        self.reserve(start)
        self.mark_completed(start)
        second = replace(start, run_id="6c6c5f23-e79a-4fb4-8fe1-8b6fa7c3c124")
        with self.assertRaisesRegex(AuditStateError, "reservation_paused"):
            self.reserve(second, wall_ns=1_000_000_000_000_000_000 + SIX_HOURS_NS,
                         monotonic_ns=1, boot_id=self.BOOT_B)
        result = self.reserve(second, wall_ns=1_000_000_000_000_000_000 + DAY_NS,
                              monotonic_ns=2, boot_id=self.BOOT_B)
        self.assertEqual(result.sequence, 2)

    def test_corrupt_ledger_fails_closed(self) -> None:
        self.reserve()
        path = self.root / "ledger.jsonl"
        path.write_bytes(path.read_bytes().replace(b'"reserved_gets":3', b'"reserved_gets":2'))
        with self.assertRaisesRegex(AuditStateError, "ledger_corrupt"):
            self.reserve()


if __name__ == "__main__":
    unittest.main()
