# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise one signed-delivery fetch handoff and its bounded Unix protocol."""

import json
import os
import socket
import struct
import unittest
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tools import git_host_mirror_fetch as mirror_fetch
from tools import git_host_sync_auto as auto
from tools import git_host_sync_worker as worker


IDENTITY = "a" * 64
AFTER = "b" * 40
CHECKPOINT = "c" * 40


def target(**changes):
    result = {
        "status": "ready", "connection_id": 3, "repository_id": 2,
        "delivery_id": 7, "provider": "github", "ref": "refs/heads/main",
        "before": None, "after": AFTER, "checkpoint_ref": "refs/heads/main",
        "checkpoint_sha": CHECKPOINT, "identity": IDENTITY,
        "observed_at": "2026-12-12T00:00:00Z", "authoritative": False,
    }
    result.update(changes)
    return result


def next_target(**changes):
    return {**target(), "already_imported": False, **changes}


class BridgeStub:
    def __init__(self, first, second=None):
        self.first = first
        self.second = second
        self.calls = []

    def call(self, name, *ids):
        self.calls.append((name, *ids))
        return self.first if name == "next" else self.second


class WorkerStub:
    def __init__(self):
        self.calls = []

    def run_target(self, *ids, **options):
        self.calls.append((ids, options))
        return {"completed": 1, "retrying": 0, "failed": 0,
                "reconciled": 0, "errors": 0}


class AutoSyncTest(unittest.TestCase):
    def setUp(self):
        self.config = auto.AutoConfig(
            3, 2, "github", "refs/heads/main", IDENTITY,
            Path("/private/operator.sock"), os.geteuid() + 1, os.getegid(),
        )

    def test_empty_target_does_not_fetch_or_import(self):
        bridge = BridgeStub({"status": "empty"})
        instance = WorkerStub()
        self.assertEqual(
            {"empty": 1, "completed": 0, "retrying": 0, "failed": 0, "errors": 0},
            auto.run_once(self.config, bridge, instance,
                          fetch=lambda *_: self.fail("unexpected fetch")),
        )
        self.assertEqual([("next", 3, 2)], bridge.calls)
        self.assertEqual([], instance.calls)

    def test_other_ref_empty_pass_waits_for_matching_ref_without_fetch(self):
        bridge = BridgeStub({"status": "empty"})
        instance = WorkerStub()
        fetched = []
        fetch = lambda config, item: fetched.append((config, item)) or True

        self.assertEqual(1, auto.run_once(self.config, bridge, instance, fetch=fetch)["empty"])
        self.assertEqual([], fetched)
        self.assertEqual([], instance.calls)

        bridge.first = next_target()
        bridge.second = target()
        self.assertEqual(1, auto.run_once(self.config, bridge, instance, fetch=fetch)["completed"])
        self.assertEqual([(self.config, target())], fetched)
        self.assertEqual([("next", 3, 2), ("next", 3, 2), ("target", 3, 2, 7)], bridge.calls)
        self.assertEqual(1, len(instance.calls))

    def test_one_target_fetches_then_rechecks_before_worker_handoff(self):
        bridge = BridgeStub(next_target(), target(observed_at="2026-12-12T00:00:01Z"))
        instance = WorkerStub()
        fetched = []
        result = auto.run_once(
            self.config, bridge, instance,
            fetch=lambda config, item: fetched.append((config, item)) or True,
        )
        self.assertEqual(1, result["completed"])
        self.assertEqual([(self.config, target())], fetched)
        self.assertEqual([("next", 3, 2), ("target", 3, 2, 7)], bridge.calls)
        self.assertEqual([((3, 2, 7), {"expected_target": target()})], instance.calls)

    def test_coordinator_accepts_all_four_pinned_cloud_provider_bindings(self):
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                config = auto.AutoConfig(3, 2, provider, "refs/heads/main", IDENTITY,
                                         self.config.socket_path, self.config.operator_uid,
                                         self.config.socket_gid)
                item = target(provider=provider, before=None if provider == "github" else CHECKPOINT)
                bridge = BridgeStub({**item, "already_imported": False}, item)
                instance = WorkerStub()
                self.assertEqual(1, auto.run_once(config, bridge, instance,
                                                  fetch=lambda *_: True)["completed"])
                self.assertEqual(1, len(instance.calls))

    def test_pre_handoff_drift_and_fetch_failure_do_not_call_worker(self):
        for first, second, failure in (
            (next_target(identity="d" * 64), target(), "binding_mismatch"),
            (next_target(checkpoint_sha=None), target(), "bridge_failed"),
            (next_target(), target(after="d" * 40), "target_changed"),
        ):
            with self.subTest(failure=failure):
                bridge = BridgeStub(first, second)
                instance = WorkerStub()
                with self.assertRaisesRegex(worker.SyncError, failure):
                    auto.run_once(self.config, bridge, instance, fetch=lambda *_: True)
                self.assertEqual([], instance.calls)
        bridge = BridgeStub(next_target(), target())
        instance = WorkerStub()
        with self.assertRaisesRegex(worker.SyncError, "fetch_failed"):
            auto.run_once(self.config, bridge, instance,
                          fetch=lambda *_: (_ for _ in ()).throw(worker.SyncError("fetch_failed")))
        self.assertEqual([("next", 3, 2)], bridge.calls)
        self.assertEqual([], instance.calls)

    def test_already_imported_target_skips_fetch_and_hands_off_to_worker(self):
        bridge = BridgeStub(next_target(already_imported=True), target())
        instance = WorkerStub()
        result = auto.run_once(
            self.config, bridge, instance, fetch=lambda *_: self.fail("unexpected fetch")
        )
        self.assertEqual(1, result["completed"])
        self.assertEqual([((3, 2, 7), {"expected_target": target()})], instance.calls)

    def test_application_config_requires_exact_private_binding(self):
        with tempfile.TemporaryDirectory() as base:
            directory = Path(base) / "private"
            directory.mkdir(mode=0o700)
            path = directory / "auto.json"
            payload = {
                "version": 1, "connection_id": 3, "repository_id": 2,
                "provider": "github", "ref": "refs/heads/main", "identity": IDENTITY,
                "socket_path": "/run/redmine-sync/operator.sock",
                "operator_uid": os.geteuid() + 1, "socket_gid": os.getegid() or 1,
            }
            path.write_text(json.dumps(payload), encoding="ascii")
            path.chmod(0o600)
            self.assertEqual(IDENTITY, auto.read_config(path).identity)
            for change in ({"connection_id": True}, {"provider": "other"},
                           {"socket_path": "/tmp/../operator.sock"}, {"extra": 1}):
                with self.subTest(change=change):
                    path.write_text(json.dumps({**payload, **change}), encoding="ascii")
                    with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
                        auto.read_config(path)
            path.write_text(json.dumps(payload), encoding="ascii")
            path.chmod(0o644)
            with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
                auto.read_config(path)

    def test_scheduled_fetch_rechecks_the_binding_on_both_sides_of_ipc(self):
        current = replace(self.config, version=2)
        other = replace(current, ref="refs/heads/other")
        for values, calls in (([other], 0), ([current, other], 1)):
            with (patch.object(auto, "read_config", side_effect=values),
                  patch.object(auto, "request_fetch") as fetch,
                  self.assertRaisesRegex(worker.SyncError, "binding_mismatch")):
                auto._scheduled_fetch(Path("/service.json"), current, {})
            self.assertEqual(calls, fetch.call_count)
        with patch.object(auto, "read_config", side_effect=AssertionError), patch.object(
                auto, "request_fetch", return_value=True):
            self.assertTrue(auto._scheduled_fetch(Path("/service.json"), self.config, {}))

    def test_unix_client_half_closes_and_checks_peer_uid(self):
        with tempfile.TemporaryDirectory() as base:
            path = Path(base) / "operator.sock"
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(path))
            listener.listen(1)
            seen = []
            errors = []

            def serve():
                try:
                    connection, _ = listener.accept()
                    with connection:
                        seen.append(mirror_fetch._read_auto_frame(connection))
                        raw = b'{"status":"ready","updated":true}'
                        connection.sendall(struct.pack("!I", len(raw)) + raw)
                except Exception as exc:
                    errors.append(exc)

            thread = threading.Thread(target=serve)
            thread.start()
            config = auto.AutoConfig(3, 2, "github", "refs/heads/main", IDENTITY,
                                     path, os.geteuid(), os.getegid())
            try:
                with patch.object(auto, "_socket_identity", return_value=(1, 2)):
                    self.assertTrue(auto.request_fetch(config, target()))
            finally:
                thread.join(timeout=3)
                listener.close()
            self.assertFalse(thread.is_alive())
            self.assertEqual([], errors)
            self.assertEqual(7, seen[0]["delivery_id"])
            self.assertEqual(AFTER, seen[0]["after"])

            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            path.unlink()
            listener.bind(str(path))
            listener.listen(1)
            wrong = auto.AutoConfig(3, 2, "github", "refs/heads/main", IDENTITY,
                                    path, os.geteuid() + 1, os.getegid())
            try:
                with patch.object(auto, "_socket_identity", return_value=(1, 2)):
                    with self.assertRaisesRegex(worker.SyncError, "peer_invalid"):
                        auto.request_fetch(wrong, target())
            finally:
                listener.close()

    def test_service_requires_eof_and_rejects_extra_frames_before_fetch(self):
        config = mirror_fetch.AutoServiceConfig(
            Path("/private/fetch.json"), Path("/private/credential.json"),
            (Path("/private/mirror"), 1, 2),
            Path("/private/operator.sock"), os.geteuid(), os.getegid(),
            3, 2, "github", "refs/heads/main",
            "https://github.com/example/repository.git", IDENTITY,
        )
        request = {
            "version": 1, "connection_id": 3, "repository_id": 2,
            "delivery_id": 7, "provider": "github", "ref": "refs/heads/main",
            "after": AFTER, "identity": IDENTITY,
        }
        raw = json.dumps(request, separators=(",", ":")).encode()
        cases = (
            (struct.pack("!I", len(raw)) + raw, True, "ready"),
            (struct.pack("!I", len(raw)) + raw + b"X", True, "refused"),
            (struct.pack("!I", len(raw)) + raw + struct.pack("!I", len(raw)) + raw, True, "refused"),
            (struct.pack("!I", len(raw)) + raw[:-1], True, "refused"),
            (struct.pack("!I", 513), True, "refused"),
            (struct.pack("!I", len(raw)) + raw, False, "refused"),
        )
        for frame, half_close, status in cases:
            with self.subTest(status=status, length=len(frame), half_close=half_close):
                server, client = socket.socketpair()
                try:
                    client.sendall(frame)
                    if half_close:
                        client.shutdown(socket.SHUT_WR)
                    fetched = []
                    with patch.object(mirror_fetch, "read_config", return_value=(
                        Path("/private/mirror"), "github",
                        "https://github.com/example/repository.git", "refs/heads/main",
                    )), patch.object(mirror_fetch, "_mirror_binding", return_value=config.mirror_binding), \
                            patch.object(mirror_fetch, "AUTO_FRAME_SECONDS", 0.03):
                        result = mirror_fetch.handle_auto_connection(
                            server, config, fetcher=lambda *args, **kwargs: fetched.append((args, kwargs)) or True,
                        )
                    self.assertEqual(status, result["status"])
                    self.assertEqual(1 if status == "ready" else 0, len(fetched))
                    if fetched:
                        self.assertTrue(fetched[0][1]["existing_head_required"])
                        self.assertEqual(
                            (config.mirror_binding[0], config.provider, config.remote_url, config.ref),
                            fetched[0][1]["expected_fetch_binding"],
                        )
                finally:
                    server.close()
                    client.close()

    def test_service_rejects_wrong_identity_and_duplicate_json(self):
        config = mirror_fetch.AutoServiceConfig(
            Path("/private/fetch.json"), Path("/private/credential.json"),
            (Path("/private/mirror"), 1, 2),
            Path("/private/operator.sock"), os.geteuid(), os.getegid(),
            3, 2, "github", "refs/heads/main",
            "https://github.com/example/repository.git", IDENTITY,
        )
        for raw in (
            b'{"version":1,"version":1}',
            json.dumps({"version": 1, "connection_id": 3, "repository_id": 2,
                        "delivery_id": 7, "provider": "github", "ref": "refs/heads/main",
                        "after": AFTER, "identity": "d" * 64}).encode(),
        ):
            with self.subTest(raw=raw[:40]):
                server, client = socket.socketpair()
                try:
                    client.sendall(struct.pack("!I", len(raw)) + raw)
                    client.shutdown(socket.SHUT_WR)
                    result = mirror_fetch.handle_auto_connection(
                        server, config, fetcher=lambda *args, **kwargs: self.fail("unexpected fetch")
                    )
                    self.assertEqual("refused", result["status"])
                finally:
                    server.close()
                    client.close()

    def test_service_rejects_wrong_peer_and_changed_fetch_binding_before_fetch(self):
        base = mirror_fetch.AutoServiceConfig(
            Path("/private/fetch.json"), Path("/private/credential.json"),
            (Path("/private/mirror"), 1, 2),
            Path("/private/operator.sock"), os.geteuid(), os.getegid(),
            3, 2, "github", "refs/heads/main",
            "https://github.com/example/repository.git", IDENTITY,
        )
        request = {
            "version": 1, "connection_id": 3, "repository_id": 2,
            "delivery_id": 7, "provider": "github", "ref": "refs/heads/main",
            "after": AFTER, "identity": IDENTITY,
        }
        raw = json.dumps(request, separators=(",", ":")).encode()
        for peer_uid, mirror_path, mirror_binding, remote in (
            (os.geteuid() + 1, base.mirror_binding[0], base.mirror_binding, base.remote_url),
            (os.geteuid(), base.mirror_binding[0], base.mirror_binding,
             "https://github.com/other/repository.git"),
            (os.geteuid(), Path("/private/other.git"), base.mirror_binding, base.remote_url),
            (os.geteuid(), base.mirror_binding[0], (base.mirror_binding[0], 1, 3), base.remote_url),
        ):
            with self.subTest(peer_uid=peer_uid, mirror_path=mirror_path, remote=remote):
                server, client = socket.socketpair()
                try:
                    client.sendall(struct.pack("!I", len(raw)) + raw)
                    client.shutdown(socket.SHUT_WR)
                    config = mirror_fetch.AutoServiceConfig(
                        base.fetch_config, base.credential_config, base.mirror_binding, base.socket_path,
                        peer_uid, base.socket_gid, base.connection_id,
                        base.repository_id, base.provider, base.ref,
                        base.remote_url, base.identity,
                    )
                    with patch.object(mirror_fetch, "read_config", return_value=(
                        mirror_path, "github", remote, "refs/heads/main"
                    )), patch.object(mirror_fetch, "_mirror_binding", return_value=mirror_binding):
                        result = mirror_fetch.handle_auto_connection(
                            server, config,
                            fetcher=lambda *args, **kwargs: self.fail("unexpected fetch"),
                        )
                    self.assertEqual("refused", result["status"])
                finally:
                    server.close()
                    client.close()

    def test_service_removes_new_socket_when_permission_setup_fails(self):
        with tempfile.TemporaryDirectory() as base:
            path = Path(base) / "operator.sock"
            config = mirror_fetch.AutoServiceConfig(
                Path("/private/fetch.json"), Path("/private/credential.json"),
                (Path("/private/mirror"), 1, 2),
                path, os.geteuid() + 1, os.getegid(), 3, 2, "github",
                "refs/heads/main", "https://github.com/example/repository.git", IDENTITY,
            )
            with patch.object(mirror_fetch, "read_auto_service_config", return_value=config):
                with patch.object(mirror_fetch.signal, "signal"):
                    with patch.object(mirror_fetch.os, "chown", side_effect=OSError("synthetic")):
                        with self.assertRaises(OSError):
                            mirror_fetch.serve_auto(Path("/unused/config"))
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
