# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise scheduled missed-push checks against local Git, SQLite and the reservation ledger."""

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from python_tests import test_git_host_sync_provider_head as hosts
from python_tests import test_native_git_applications as apps
from python_tests import test_native_git_approval as approvals
from python_tests import test_native_git_audit as audits
from python_tests import test_native_git_push as push
from tools import git_host_push_head_audit_state as state
from tools import git_host_push_head_sync as sync
from tools import git_host_rails_broker as broker
from tools import git_host_sync_auto as auto
from tools import git_host_sync_provider_head as provider
import python_core_git_approval as approval
import python_core_git_audit as audit


@unittest.skipIf(os.geteuid() == 0, "Requires an unprivileged ledger owner")
class HeadSyncTest(unittest.TestCase):
    def prepare(self, host="github"):
        self.repo = push.NativePushTest()
        self.addCleanup(self.repo.doCleanups)
        self.repo.setUp()
        self.assertEqual(1, self.repo.worker().run_target(41, 10, 1)["completed"])
        self.head = push.extend(self.repo.work)
        self.first = self.repo.first
        push.git("update-ref", apps.REF, self.first, self.head, cwd=self.repo.mirror)
        self.db = self.repo.db
        self.root = self.repo.database.parent
        self.item = hosts.binding(host)
        record = json.loads(apps.settings(self.repo.mirror))
        self.selected = record["bindings"][0]
        values = asdict(self.item)
        values.pop("token_file")
        self.selected.update(values, remote=hosts.mirror_config(self.item)[2])
        self.active = apps.policy.parse_policy(approvals.canonical(record))
        self.config = self.root / "binding.json"
        self.mirror_config = self.root / "mirror.json"
        self.config.write_text(json.dumps(dict(version=1, token_file=str(self.root / "audit-token"),
                                               **{k: v for k, v in values.items() if v is not None})))
        self.mirror_config.write_text(json.dumps(dict(version=1, mirror=str(self.repo.mirror), provider=host,
                                                       remote_url=self.selected["remote"], ref=apps.REF)))
        for path in (self.config, self.mirror_config):
            path.chmod(0o600)
        # The approval guard compares SQLite trigger SQL byte for byte.
        self.db.executescript(" ".join(apps.SCHEMA.split()) + audits.FENCE_SCHEMA)
        with self.db:
            self.db.execute("UPDATE git_host_connections SET provider=?,provider_instance=?,external_repository_id=?",
                            (host, self.item.provider_instance, self.item.external_repository_id))
            apps.insert(self.db, "git_host_push_head_apply_policies", git_host_connection_id=41, enabled=1,
                        generation=self.active.generation, deployment_id=self.active.deployment_id,
                        policy_sha256=self.active.sha256)
        self.checks = state.AuditPolicy(apps.DEPLOYMENT, 7, frozenset({41}), "f" * 64)
        self.roles = apps.broker.Policy(1103, 1104, 1201, 2, os.geteuid(), 1105)
        self.enterContext(patch.object(sync, "os", SimpleNamespace(getuid=lambda: 1103, geteuid=lambda: 1103)))
        self.enterContext(patch.object(sync.broker, "_check_source"))
        self.enterContext(patch.object(sync.broker, "load_policy", return_value=self.roles))
        self.enterContext(patch.object(sync.policies, "load_policy", side_effect=lambda: self.active))
        self.enterContext(patch.object(sync.audit, "load_policy", side_effect=lambda: self.checks))
        mirrors = push.worker.MirrorRoot(self.repo.mirror.parent, worker_uid=os.geteuid() + 1)
        self.enterContext(patch.object(push.worker, "MirrorRoot", return_value=mirrors))
        self.worker = approval.Approval(self.repo.database, self.repo.locks, self.repo.registry, self.repo.mirror.parent)
        self.ledger = state.ReservationLedger(self.root / "ledger", apps.DEPLOYMENT, require_root_parent=False)
        self.ledger.provision_empty()
        coordinator = state.StateCoordinator(self.ledger, policy_loader=lambda: self.checks, broker_call=self.bridge,
            release_call=lambda run, digest: dict(status="released", run_id=run, request_fingerprint=digest))
        self.enterContext(patch.object(sync.broker, "call", side_effect=self.bridge))
        self.enterContext(patch.object(broker, "supervised_v2_read", side_effect=self.supervised))
        self.enterContext(patch.object(broker.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=2002)))
        self.enterContext(patch.object(sync.audit, "run_pass", partial(
            sync.audit.run_pass, state_call=state.StateService(coordinator).dispatch, broker_call=self.bridge,
            observe=self.observe, recheck=partial(sync.audit.pre_final_recheck, policy_loader=lambda: self.checks))))
        self.calls = []
        self.observed = self.approved = self.head
        self.lose_reply = False
        self.log = io.StringIO()

    def bridge(self, script, args, **kwargs):
        self.calls.append(script)
        if script == "apply_commit":
            result = broker.supervised_v2_apply(args, self.roles, None)
            if self.lose_reply:
                raise sync.broker.BrokerError()
            return result
        if script == "apply_receipt":
            return self.worker.dispatch(script, args)
        return audit.dispatch(self.repo.database, self.repo.locks, script, args)

    def supervised(self, script, args, *unused, **kwargs):
        if script != "apply_observe":
            return self.worker.dispatch(script, args)
        self.calls.append(script)
        self.assertEqual(2001, kwargs["expected_uid"])
        self.assertIn(self.selected["binding_config_path"], args)
        self.assertIn(self.selected["mirror_config_path"], args)
        return approvals.observation(self.selected, self.approved, approvals.utc(datetime.now(UTC)))

    def observe(self, prepared):
        self.calls.append("observe")
        with patch.object(hosts, "REF", apps.REF), patch.object(hosts, "SHA", self.observed):
            responses = [hosts.metadata(self.item), hosts.branch(self.item), hosts.metadata(self.item)]
        fetch = Mock(side_effect=responses)
        result = provider.observe(self.config, self.mirror_config, 41, 10, fetch=fetch, token_reader=lambda _: "fixture")
        self.assertEqual(3, fetch.call_count)
        return result

    def check(self):
        with redirect_stderr(self.log):
            return sync.run_once(41, self.config, self.mirror_config)

    def applications(self):
        return self.repo.rows("SELECT id,status,observed_head_sha FROM git_host_push_head_applications")

    def exercise(self, host):
        self.prepare(host)
        result = self.check()
        self.assertEqual("head_diverged_at_read", result["classification"])
        self.assertEqual("pending", result["status"])
        self.assertEqual([(result["application_id"], "pending", self.head)], self.applications())
        self.assertEqual([(self.first,)], self.repo.rows("SELECT git_host_checkpoint_sha FROM repositories"))
        self.assertEqual(1, self.calls.count("observe"))
        self.assertEqual(1, self.calls.count("apply_observe"))
        self.assertLess(self.calls.index("audit_receipt"), self.calls.index("apply_commit"))
        self.assertEqual(result["run_id"], json.loads(self.log.getvalue())["run_id"])
        with patch.dict(os.environ, REDMINE_GIT_SYNC_NATIVE_SQLITE_DB=str(self.repo.database),
                        REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR=str(self.repo.locks),
                        REDMINE_GIT_SYNC_REGISTRY=str(self.repo.registry),
                        REDMINE_GIT_SYNC_MIRROR_ROOT=str(self.repo.mirror.parent)):
            bridge = push.worker.Bridge()
            operator = os.geteuid() + 10000
            bridge.native.mirrors = Mock(wraps=bridge.native.mirrors, owner_uid=operator)
            instance = push.worker.Worker({10: self.repo.mirror}, bridge.native.mirrors, bridge, push.worker.LocalGit())
            identity = self.repo.rows("SELECT binding_digest FROM git_host_push_head_applications")[0][0]
            config = auto.AutoConfig(41, 10, host, apps.REF, identity, self.root / "socket", operator, 1202, version=2)

            def advance(_, request):
                self.assertEqual(self.first, request["checkpoint_sha"])
                self.assertEqual(self.head, request["after"])
                self.assertEqual(result["application_id"], request["application_id"])
                push.git("update-ref", apps.REF, request["after"], request["checkpoint_sha"], cwd=self.repo.mirror)
                return True

            self.assertEqual(1, auto.run_once(config, bridge, instance, fetch=advance)["completed"])
            self.assertEqual(1, auto.run_once(config, bridge, instance, fetch=self.fail)["empty"])
        self.assertEqual([(self.head,)], self.repo.rows("SELECT git_host_checkpoint_sha FROM repositories"))
        self.assertEqual([(1,)], self.repo.rows("SELECT count(*) FROM git_host_deliveries"))
        self.assertEqual([(result["application_id"], "completed", self.head)], self.applications())
        with self.assertRaisesRegex(state.AuditStateError, "rate_limited"):
            self.check()
        self.assertEqual(1, self.calls.count("observe"))

    def test_github(self):
        self.exercise("github")

    def test_gitlab(self):
        self.exercise("gitlab")

    def test_bitbucket(self):
        self.exercise("bitbucket")

    def test_azure_devops(self):
        self.exercise("azure_devops")

    def test_queued_delivery_skips_both_provider_reads(self):
        self.prepare()
        self.repo.delivery(self.head, self.first)
        self.assertEqual("queued_work", self.check()["classification"])
        self.assertNotIn("observe", self.calls)
        self.assertNotIn("apply_receipt", self.calls)
        self.assertFalse(self.applications())

    def test_uninitialized_is_not_bootstrapped(self):
        self.prepare()
        with self.db:
            self.db.execute("UPDATE repositories SET git_host_checkpoint_sha=NULL,git_host_checkpoint_ref=NULL")
            self.db.execute("DELETE FROM changesets")
        self.assertEqual("uninitialized", self.check()["classification"])
        self.assertNotIn("observe", self.calls)
        self.assertFalse(self.applications())

    def test_match_only_records_audit(self):
        self.prepare()
        self.observed = self.first
        result = self.check()
        self.assertEqual("matching_at_read", result["classification"])
        self.assertEqual("no_application", result["status"])
        self.assertNotIn("apply_receipt", self.calls)
        self.assertEqual(1, self.calls.count("observe"))
        self.assertFalse(self.applications())

    def test_other_target_or_shared_files_stop_before_reservation(self):
        self.prepare()
        original = self.active
        for changed in ({"mirror": "/other"}, {"token_file_path": str(self.root / "audit-token")},
                        {"binding_config_path": str(self.config)}, {"ref": "refs/heads/other"}):
            self.active = replace(original, bindings=(self.selected | changed,))
            with self.assertRaises(ValueError):
                self.check()
        self.active = replace(original, generation=8)
        with self.assertRaises(ValueError):
            self.check()
        self.active = replace(original, provider_uid=self.roles.fetch_uid)
        with self.assertRaises(ValueError):
            self.check()
        self.assertNotIn("audit_reserve", self.calls)
        self.assertNotIn("observe", self.calls)
        self.assertFalse(self.log.getvalue())

    def test_policy_change_after_audit_stops_handoff(self):
        self.prepare()
        with patch.object(sync.policies, "load_policy", side_effect=lambda:
                replace(self.active, generation=8) if "audit_receipt" in self.calls else self.active):
            with self.assertRaises(ValueError):
                self.check()
        self.assertIn("audit_receipt", self.calls)
        self.assertNotIn("apply_receipt", self.calls)
        self.assertFalse(self.applications())

    def test_disagreement_does_not_queue(self):
        self.prepare()
        self.approved = self.first
        with self.assertRaises((ValueError, sync.broker.BrokerError)):
            self.check()
        self.assertIn("apply_observe", self.calls)
        self.assertFalse(self.applications())

    def test_lost_reply_can_be_recovered_without_another_observation(self):
        self.prepare()
        self.lose_reply = True
        with self.assertRaises(sync.approval.ApplyError):
            self.check()
        trace = json.loads(self.log.getvalue())
        self.assertEqual({"run_id", "request_fingerprint"}, set(trace))
        receipt = sync.approval.run_once(trace["run_id"], 41, 10, Path(self.selected["binding_config_path"]),
                                         Path(self.selected["mirror_config_path"]))
        self.assertEqual("pending", receipt["status"])
        self.assertEqual([(receipt["application_id"], "pending", self.head)], self.applications())
        self.assertEqual(1, self.calls.count("apply_commit"))
        self.assertEqual(1, self.calls.count("apply_observe"))

    def test_explicit_cli_and_redacted_failure(self):
        self.prepare()
        argv = ["head-sync", "--connection-id", "41", "--config", str(self.config),
                "--mirror-config", str(self.mirror_config), "--once", "--queue-divergence"]
        with redirect_stderr(io.StringIO()), patch.object(sys, "argv", argv[:-1]), self.assertRaises(SystemExit):
            sync.main()
        for value in ("0", "041", "+41", "４１", "4_1", str(2**63)):
            with (self.subTest(value=value), redirect_stderr(io.StringIO()),
                  patch.object(sys, "argv", argv[:2] + [value] + argv[3:]), self.assertRaises(SystemExit)):
                sync.main()
        self.assertFalse(self.calls)
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", argv), redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(0, sync.main())
        self.assertEqual("pending", json.loads(output.getvalue())["status"])
        self.assertEqual(json.loads(output.getvalue())["run_id"], json.loads(errors.getvalue())["run_id"])
        with (patch.object(sys, "argv", argv), redirect_stderr(errors),
              patch.object(sync.broker, "load_policy", side_effect=ValueError("private diagnostic"))):
            self.assertEqual(2, sync.main())
        for value in (str(self.root), self.head, self.first, self.selected["remote"], "private diagnostic"):
            self.assertNotIn(value, errors.getvalue() + output.getvalue())
