# SPDX-License-Identifier: GPL-2.0-or-later
"""Approved private fetch passes with real Git, SQLite and Unix socket frames."""

import json
import os
import socket
import struct
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from python_tests import test_native_git_applications as fixture
from tools import git_host_mirror_fetch as mirror
from tools import git_host_sync_auto as auto
from tools import git_host_sync_worker as worker


class ApprovedFetchTest(unittest.TestCase):
    def setUp(self):
        app = self.app = fixture.ApplicationTest()
        self.addCleanup(app.doCleanups)
        app.setUp()
        self.db, self.bridge = app.db, app.bridge
        root = app.repo.database.parent
        binding = self.db.execute("SELECT binding_digest FROM git_host_push_head_applications").fetchone()[0]
        # Keep real mirror validation and simulate the separate service owner on a single-UID runner.
        self.config = auto.AutoConfig(41, 10, "github", fixture.REF, binding, root / "socket",
                                      os.geteuid() + 10000, os.getegid() + 1, version=2)
        self.bridge.native.mirrors = Mock(wraps=self.bridge.native.mirrors, owner_uid=self.config.operator_uid)
        self.mirrors = self.bridge.native.mirrors
        remote = app.active.binding(41)["remote"]
        fetch = root / "fetch.json"
        fetch.write_text(json.dumps(dict(version=1, provider="github", remote_url=remote,
                                         ref=fixture.REF, mirror=str(app.repo.mirror))))
        fetch.chmod(0o600)
        self.service = mirror.AutoServiceConfig(fetch, root / "secret", mirror._mirror_binding(app.repo.mirror),
            self.config.socket_path, os.geteuid(), self.config.socket_gid, 41, 10, "github", fixture.REF,
            remote, binding, version=2)

    def process(self, fetch, config=None):
        instance = worker.Worker({10: self.app.repo.mirror}, self.mirrors, self.bridge, worker.LocalGit())
        return auto.run_once(config or self.config, self.bridge, instance, fetch=fetch)

    def frame(self, message, fetcher, service=None):
        server, client = socket.socketpair()
        with server, client:
            raw = json.dumps(message).encode("ascii")
            client.sendall(struct.pack("!I", len(raw)) + raw)
            client.shutdown(socket.SHUT_WR)
            return mirror.handle_auto_connection(server, service or self.service, fetcher=fetcher)

    def rewind(self):
        fixture.push.git("update-ref", fixture.REF, self.app.repo.first, self.app.head, cwd=self.app.repo.mirror)

    def tip(self):
        return fixture.push.git("rev-parse", fixture.REF, cwd=self.app.repo.mirror)

    def advance(self, config, request):
        def local(path, head, **options):
            self.assertEqual(self.service.credential_config, options.pop("credential_config"))
            self.assertEqual(self.app.repo.first, options["expected_checkpoint"])
            return mirror.fetch_and_advance(path, head, **options)

        self.assertEqual(config, self.config)
        self.assertEqual({"version", "binding_sha256", "application_id", "checkpoint_sha", "after"}, set(request))
        with patch.object(mirror, "_public_ipv4", return_value="192.0.2.1"), \
                patch.object(mirror, "_fetch_objects", return_value=self.app.head) as transfer:
            result = self.frame(request, local)
        self.assertEqual("ready", result["status"], result)
        self.assertEqual(int(result["updated"]), transfer.call_count)
        return result["updated"]

    def test_fetch_import_and_empty_repeat(self):
        self.rewind()
        self.assertEqual(1, self.process(self.advance)["completed"])
        self.assertEqual(self.app.head, self.tip())
        self.assertEqual(("completed", 0, None), self.app.state())
        self.assertEqual([(self.app.head,)], self.app.repo.rows("SELECT git_host_checkpoint_sha FROM repositories"))
        self.assertEqual(1, self.process(Mock(side_effect=AssertionError))["empty"])

    def test_lost_response_resumes_without_fetch_or_retry_charge(self):
        self.rewind()

        def lost(config, request):
            self.assertTrue(self.advance(config, request))
            raise worker.SyncError("fetch_failed")

        with self.assertRaises(worker.SyncError):
            self.process(lost)
        self.app.unchanged()
        self.assertEqual(("pending", 0, None), self.app.state())
        self.assertEqual(1, self.process(self.advance)["completed"])

    def test_wrong_binding_or_role_never_dispatches(self):
        for changes in (dict(identity="0"*64), dict(ref="refs/heads/other"), dict(provider="gitlab"),
                        dict(operator_uid=self.app.roles.fetch_uid), dict(repository_id=11), dict(version=1)):
            with self.subTest(changes=changes), self.assertRaises(worker.SyncError):
                self.process(Mock(side_effect=AssertionError), replace(self.config, **changes))
        with self.db:
            self.db.execute("UPDATE git_host_deliveries SET sync_status='pending'")
        with self.assertRaises(worker.SyncError):
            self.process(Mock(side_effect=AssertionError))
        self.app.unchanged()

    def test_no_fallback_to_rails(self):
        with patch.object(self.bridge, "native", None), self.assertRaises(worker.SyncError):
            self.process(Mock(side_effect=AssertionError))

    def test_recheck_after_ipc_does_not_charge_a_changed_application(self):
        def change(*_):
            with self.db:
                self.db.execute("UPDATE git_host_push_head_applications SET attempt_count=1")
        self.assertEqual(1, self.process(change)["errors"])
        self.app.unchanged()
        self.assertEqual(("pending", 1, None), self.app.state())
        self.assertIsNone(self.bridge.native.automatic)

    def test_late_delivery_stops_import(self):
        def change(*_):
            with self.db:
                self.db.execute("UPDATE git_host_deliveries SET sync_status='failed'")
        self.assertEqual(1, self.process(change)["errors"])
        self.app.unchanged()
        self.assertEqual(("pending", 0, None), self.app.state())

    def test_arrival_during_history_scan_preserves_attempts(self):
        original = fixture.apps.history

        def incoming(*args):
            self.app.repo.delivery(self.app.head)
            return original(*args)

        with patch.object(fixture.apps, "history", incoming), self.assertRaises(worker.SyncError):
            self.process(self.advance)
        self.app.unchanged()
        self.assertEqual(("pending", 0, None), self.app.state())

    def test_expired_reconciliation_never_dispatches(self):
        with patch.object(fixture.proof, "_archive_bytes", return_value=self.app.reopen(-10)):
            with self.assertRaises(worker.SyncError):
                self.process(Mock(side_effect=AssertionError))
        self.app.unchanged()

    def test_competing_application_prevents_dispatch(self):
        with self.db:
            fixture.insert(self.db, fixture.proof.APPLICATIONS, git_host_connection_id=41,
                           repository_id=10, status="failed")
        with self.assertRaises(worker.SyncError):
            self.process(Mock(side_effect=AssertionError))
        self.app.unchanged()

    def test_registry_change_during_transfer_prevents_handoff(self):
        def replace_registry(*_):
            self.app.repo.registry.write_text('{"version":1,"repositories":{}}')

        self.assertEqual(1, self.process(replace_registry)["errors"])
        self.app.unchanged()
        self.assertEqual(("pending", 0, None), self.app.state())

    def test_service_refuses_cross_protocol_and_malformed_frames(self):
        with self.bridge.native.approved_fetch(self.config) as item:
            message = dict(version=2, binding_sha256=mirror.application_binding(self.config, item.remote, item.mirror),
                           application_id=self.app.aid, checkpoint_sha=self.app.repo.first, after=self.app.head)
        fetcher = Mock(side_effect=AssertionError)
        for changes in (dict(version=1), dict(version=True), dict(application_id=True), dict(application_id=0),
                        dict(checkpoint_sha="0"*40), dict(after=self.app.repo.first), dict(after="0"*40),
                        dict(binding_sha256="f"*64), dict(remote_url=self.service.remote_url)):
            with self.subTest(changes=changes):
                self.assertEqual("refused", self.frame(dict(message, **changes), fetcher)["status"])
        for changes in (dict(version=1), dict(remote_url="https://github.com/org/other.git"),
                        dict(connection_id=42), dict(peer_uid=os.geteuid()+1)):
            self.assertEqual("refused", self.frame(message, fetcher, replace(self.service, **changes))["status"])

    def test_local_or_fetched_head_drift_prevents_advance(self):
        self.rewind()
        for checkpoint, tip, calls in (("a"*40, self.app.head, 0), (self.app.repo.first, "f"*40, 1)):
            with patch.object(mirror, "_public_ipv4", return_value="192.0.2.1"), \
                    patch.object(mirror, "_fetch_objects", return_value=tip) as transfer:
                with self.assertRaisesRegex(worker.SyncError, "head_mismatch"):
                    mirror.fetch_and_advance(self.service.fetch_config, self.app.head,
                                             existing_head_required=True, expected_checkpoint=checkpoint)
                self.assertEqual(calls, transfer.call_count)
                self.assertEqual(self.app.repo.first, self.tip())
