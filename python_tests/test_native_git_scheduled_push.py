# SPDX-License-Identifier: GPL-2.0-or-later
"""Signed delivery schedules sharing one broker and mirror with missed push checks."""

import io
import json
import os
import socket
import struct
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from unittest.mock import Mock, patch

from python_tests import test_native_git_head_sync as fixture
from tools import git_host_mirror_fetch as mirror
from tools import git_host_sync_auto as auto
from tools import git_host_sync_worker as worker


@unittest.skipIf(os.geteuid() == 0, "Requires an unprivileged ledger owner")
class SignedScheduleTest(unittest.TestCase):
    def prepare(self, host="github"):
        audit = self.audit = fixture.HeadSyncTest()
        self.addCleanup(audit.doCleanups)
        audit.prepare(host)
        repo = audit.repo
        self.enterContext(patch.dict(os.environ, REDMINE_GIT_SYNC_NATIVE_SQLITE_DB=str(repo.database),
            REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR=str(repo.locks), REDMINE_GIT_SYNC_REGISTRY=str(repo.registry),
            REDMINE_GIT_SYNC_MIRROR_ROOT=str(repo.mirror.parent)))
        self.path = repo.mirror
        self.operator = os.geteuid() + 10000
        mirrors = Mock(wraps=worker.MirrorRoot(self.path.parent), owner_uid=self.operator)
        self.enterContext(patch.object(worker, "MirrorRoot", return_value=mirrors))
        with worker.Bridge().native._open() as db:
            from python_core_git_worker_common import connection
            identity = connection(db, 41)["identity"]
        self.config = auto.AutoConfig(41, 10, host, fixture.apps.REF, identity, audit.root / "socket",
                                      self.operator, os.getegid() or 1, version=3)
        self.service = mirror.AutoServiceConfig(audit.mirror_config, audit.root / "secret",
            mirror._mirror_binding(self.path), self.config.socket_path, os.geteuid(), self.config.socket_gid,
            41, 10, host, fixture.apps.REF, audit.selected["remote"], identity, version=3)
        self.before = None if host == "github" else audit.first
        self.transfer = self.enterContext(patch.object(mirror, "_fetch_objects", return_value=audit.head))
        self.enterContext(patch.object(mirror, "_public_ipv4", return_value="192.0.2.1"))

    def process(self, fetch=None, config=None):
        cfg = config or self.config
        bridge = worker.Bridge(signed_schedule=cfg)
        instance = worker.Worker({10: self.path}, bridge.native.mirrors, bridge, worker.LocalGit())
        return auto.run_once(cfg, bridge, instance, fetch=fetch or self.advance)

    def advance(self, config, request):
        def local(path, head, **options):
            self.assertEqual(self.service.credential_config, options.pop("credential_config"))
            self.assertTrue(options["signed_delivery"])
            return mirror.fetch_and_advance(path, head, **options)

        self.assertEqual(config, self.config)
        self.assertEqual({"version", "binding_sha256", "delivery_id", "checkpoint_sha", "after"}, set(request))
        server, client = socket.socketpair()
        with server, client:
            raw = json.dumps(request).encode("ascii")
            client.sendall(struct.pack("!I", len(raw)) + raw)
            client.shutdown(socket.SHUT_WR)
            result = mirror.handle_auto_connection(server, self.service, fetcher=local)
        self.assertEqual("ready", result["status"], result)
        return result["updated"]

    def checkpoint(self):
        return self.audit.repo.rows("SELECT git_host_checkpoint_sha FROM repositories")[0][0]

    def exercise(self, provider):
        self.prepare(provider)
        self.audit.repo.delivery(self.audit.head, self.before)
        self.assertEqual("queued_work", self.audit.check()["classification"])
        self.assertEqual(1, self.process()["completed"])
        self.assertEqual(self.audit.head, self.checkpoint())
        self.assertEqual(1, self.process(self.fail)["empty"])
        self.assertFalse(self.audit.applications())
        self.assertEqual(1, self.transfer.call_count)

    def test_github(self):
        self.exercise("github")

    def test_gitlab(self):
        self.exercise("gitlab")

    def test_bitbucket(self):
        self.exercise("bitbucket")

    def test_azure(self):
        self.exercise("azure_devops")

    def test_two_deliveries_on_a_newer_remote_and_stale_replay(self):
        self.prepare()
        repo = self.audit.repo
        parent = fixture.push.git("rev-parse", self.audit.head + "^1", cwd=self.path)
        for sha in (parent, self.audit.head, self.audit.first):
            repo.delivery(sha)
        self.assertEqual(1, self.process()["completed"])
        self.assertEqual(parent, self.checkpoint())
        self.assertEqual(1, self.process()["completed"])
        self.assertEqual(1, self.process(self.fail)["completed"])
        self.assertEqual(self.audit.head, self.checkpoint())
        self.assertEqual(2, self.transfer.call_count)
        self.assertEqual([(4,)], repo.rows("SELECT count(*) FROM git_host_deliveries WHERE sync_status='completed'"))

    def test_lost_reply_preserves_delivery_and_resumes_without_network(self):
        self.prepare()
        self.audit.repo.delivery(self.audit.head)

        def lost(config, request):
            self.assertTrue(self.advance(config, request))
            raise worker.SyncError("fetch_failed")

        with self.assertRaises(worker.SyncError):
            self.process(lost)
        self.assertEqual(self.audit.first, self.checkpoint())
        self.assertEqual(1, self.process()["completed"])
        self.assertEqual(1, self.transfer.call_count)

    def test_application_and_delivery_cannot_displace_each_other(self):
        self.prepare()
        self.assertEqual("pending", self.audit.check()["status"])
        self.audit.repo.delivery(self.audit.head)
        with self.assertRaises(worker.SyncError):
            self.process(self.fail)
        self.assertEqual("pending", self.audit.applications()[0][1])
        self.assertEqual(self.audit.first, self.checkpoint())

    def test_changed_receipt_or_policy_stops_before_import(self):
        self.prepare()
        self.audit.repo.delivery(self.audit.head)

        def drift(*_):
            with self.audit.db:
                self.audit.db.execute("UPDATE git_host_deliveries SET body_sha256=?", ("b" * 64,))

        def revoke(*_):
            self.audit.active = replace(self.audit.active, generation=8)

        for change in (drift, revoke):
            with self.assertRaises(worker.SyncError):
                self.process(change)
        self.assertEqual(self.audit.first, self.checkpoint())
        self.assertEqual([("pending", 0)], self.audit.repo.rows(
            "SELECT sync_status,attempt_count FROM git_host_deliveries WHERE id=2"))

    def test_rejects_other_roles_branches_and_commands(self):
        self.prepare()
        self.audit.repo.delivery(self.audit.head)
        for changes in (dict(identity="0"*64), dict(repository_id=11), dict(ref="refs/heads/other"),
                        dict(version=2), dict(operator_uid=self.audit.roles.fetch_uid)):
            with self.subTest(changes=changes), self.assertRaises(worker.SyncError):
                self.process(self.fail, replace(self.config, **changes))
        bridge = worker.Bridge(signed_schedule=self.config)
        for args in (("list", 0, 0), ("retry", 2), ("application_target", 1), ("target", 41, 10, 2)):
            with self.assertRaises(worker.SyncError):
                bridge.call(*args)
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(worker.SyncError):
            worker.Bridge(signed_schedule=self.config)
        self.assertEqual(self.audit.first, self.checkpoint())

    def test_wrong_service_or_replayed_approval_frame(self):
        self.prepare()
        self.audit.repo.delivery(self.audit.head)

        def check(config, request):
            approval = replace(self.service, version=2)
            digest = mirror.schedule_binding(approval, approval.remote_url, approval.mirror_binding)
            for change in (dict(binding_sha256=digest), dict(version=2), dict(application_id=1),
                           dict(delivery_id=True), dict(checkpoint_sha=request["after"])):
                with self.assertRaises(worker.SyncError):
                    mirror._auto_options(request | change, self.service)
            with self.assertRaises(worker.SyncError):
                mirror._auto_options(request, approval)
            return self.advance(config, request)

        self.assertEqual(1, self.process(check)["completed"])

    def schedule_file(self):
        schedule = self.audit.root / "schedule.json"
        values = vars(self.config) | {"socket_path": str(self.config.socket_path)}
        schedule.write_text(json.dumps(values))
        schedule.chmod(0o600)

        def changed(*_):
            schedule.write_text(json.dumps(values | {"ref": "refs/heads/other"}))

        self.enterContext(patch.object(sys, "argv", ["sync", "--config", str(schedule)]))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(redirect_stdout(io.StringIO()))
        return changed

    def test_schedule_revoked_during_save_rolls_back_without_charging_a_retry(self):
        import python_core_git_sync as backend

        self.prepare()
        self.audit.repo.delivery(self.audit.head)
        change = self.schedule_file()
        save = backend.save

        def revoke(*args):
            save(*args)
            change()

        with (patch.object(auto, "request_fetch", side_effect=self.advance),
              patch.object(backend, "save", side_effect=revoke) as saved):
            self.assertEqual(1, auto.main())
            saved.assert_called_once()
        self.assertEqual(self.audit.first, self.checkpoint())
        self.assertEqual([(1,)], self.audit.repo.rows("SELECT count(*) FROM changesets"))
        self.assertEqual([("pending", 0)], self.audit.repo.rows(
            "SELECT sync_status,attempt_count FROM git_host_deliveries WHERE id=2"))

    def test_timer_rechecks_private_config_after_fetch(self):
        self.prepare()
        self.audit.repo.delivery(self.audit.head)
        changed = self.schedule_file()

        with patch.object(auto, "request_fetch", side_effect=changed) as fetch:
            self.assertEqual(2, auto.main())
            fetch.assert_called_once()
        self.assertEqual(self.audit.first, self.checkpoint())
