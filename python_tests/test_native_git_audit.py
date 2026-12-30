# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the v2 broker protocol against real SQLite transactions."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from python_tests import test_native_git_push as push
from tools import git_host_push_head_audit_once as producer
from tools import git_host_push_head_audit_state as state
from tools import git_host_rails_launcher as launcher
import python_core_git_audit as audit

FENCE_SCHEMA = """
CREATE TABLE git_host_push_head_audit_fences(run_id PRIMARY KEY,request_fingerprint,
    deployment_id,policy_generation,status,created_at,updated_at);
"""
SCHEMA = FENCE_SCHEMA + """
CREATE TABLE git_host_push_head_audit_runs(run_id PRIMARY KEY,git_host_connection_id,repository_id,
    authoritative,work_present,classification,ref,checkpoint_sha,provider_head_sha,request_fingerprint,
    binding_digest,binding_config_sha256,mirror_config_sha256,binding_file_identity_sha256,
    mirror_file_identity_sha256,deployment_id,policy_generation,provider,checked_at,
    config_checked_at,recorded_at,created_at,updated_at);
INSERT INTO repositories VALUES(10,5,'Repository::Git','/git','',NULL,NULL,1,NULL,NULL);
"""
REF = "refs/heads/main"
CONFIG_TIME = "2026-12-14T00:00:00.000001Z"
HEAD_TIME = "2026-12-14T00:00:01Z"


def wire(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def request(binding, path="owner/repo", project=None):
    fields = dict(binding)
    assert fields.pop("status") == "ready"
    remote = f"https://{fields['provider_instance']}/{path}.git"
    if project:
        org, name, repo = path.split("/")
        remote = f"https://dev.azure.com/{org}/{name}/_git/{repo}"
    return audit.AuditRequest(
        str(uuid.uuid4()), str(uuid.uuid4()), 1, "f"*64, **fields, repository_path=path,
        external_project_id=project, remote=remote, ref=REF, binding_config_sha256="b"*64,
        mirror_config_sha256="c"*64, binding_config_identity_sha256="d"*64,
        mirror_config_identity_sha256="e"*64)


def payload(req, classification="uninitialized", head=None):
    observation = None if head is None else dict(provider_head_sha=head, checked_at=HEAD_TIME)
    prepared = producer.PreparedAudit(req, audit.request_fingerprint(req), None, None, {}, None, None)
    args = [req.run_id, prepared.fingerprint, req.deployment_id, str(req.policy_generation)]
    return args, producer._final_data(prepared, classification, observation, CONFIG_TIME)


class NativeAuditTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.database, self.locks = root / "test.db", root / "locks"
        self.locks.mkdir(mode=0o700)
        self.db = sqlite3.connect(self.database, isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.executescript(push.SCHEMA + SCHEMA)
        self.args, self.data = payload(request(self.binding()))

    def binding(self):
        return audit.dispatch(self.database, self.locks, "readback", ["sync_binding", "41", "10"])

    def call(self, action, *extra):
        return audit.dispatch(self.database, self.locks, "audit_" + action, [action, *self.args, *extra])

    def test_four_hosts_and_existing_reservation(self):
        guid = str(uuid.uuid4())
        for host, instance, external, path, project in (
            ("github", "github.com", "12345", "org/repo", None),
            ("gitlab", "gitlab.com", "555", "org/group/repo", None),
            ("bitbucket", "bitbucket.org", "{" + guid + "}", "org/repo", None),
            ("azure_devops", "dev.azure.com/org", guid, "org/team/repo", str(uuid.uuid4())),
        ):
            with self.subTest(provider=host):
                self.db.execute("UPDATE git_host_connections SET provider=?,provider_instance=?,"
                                "external_repository_id=?", (host, instance, external))
                self.args, self.data = payload(request(self.binding(), path, project))
                self.assertEqual(self.call("reserve")["status"], "reserved")
                self.assertEqual(self.call("reserve")["fence_status"], "reserved")
                result = self.call("final", wire(self.data))
                self.assertTrue(audit.broker._valid_final_receipt(result, *self.args[:2], self.data))
                self.assertEqual(result, self.call("receipt"))
                self.assertEqual(self.call("reserve")["fence_status"], "committed")
                with self.assertRaises(ValueError):
                    self.call("abort", "10")
                with self.assertRaises(ValueError):
                    self.call("final", wire(self.data))

    def test_checkpoint_observations_and_backlog(self):
        head = "a"*40
        self.db.execute("UPDATE repositories SET git_host_checkpoint_ref=?,git_host_checkpoint_sha=?", (REF, head))
        self.db.execute("INSERT INTO changesets(repository_id,scmid) VALUES(10,?)", (head,))
        for classification, sha in (("matching_at_read", head), ("head_diverged_at_read", "b"*40),
                                    ("queued_work", None)):
            if sha is None:
                self.db.execute("INSERT INTO git_host_deliveries(git_host_connection_id,sync_status) VALUES(41,'failed')")
            req = request(self.binding())
            self.args, data = payload(req, classification, sha)
            self.call("reserve")
            result = self.call("final", wire(data))
            self.assertTrue(audit.broker._valid_final_receipt(result, *self.args[:2], data))
            self.assertEqual(result, self.call("receipt"))
            self.assertIs(result["authoritative"], False)
            self.assertEqual(self.binding()["checkpoint_sha"], head)

    def test_malformed_stale_or_inconsistent_final_rolls_back(self):
        self.call("reserve")
        for changes in (dict(remote="https://github.com/owner/other.git"), dict(work_present=1),
                        dict(policy_sha256="8"*64), dict(config_checked_at="2026-02-31T00:00:00.000000Z"),
                        dict(classification="queued_work"), dict(checked_at=HEAD_TIME)):
            with self.assertRaises((ValueError, audit.readback.ReadbackError)):
                self.call("final", wire(dict(self.data, **changes)))
        self.db.execute("INSERT INTO git_host_deliveries(git_host_connection_id,sync_status) VALUES(41,'pending')")
        with self.assertRaises(ValueError):
            self.call("final", wire(self.data))
        self.assertEqual(self.call("receipt")["status"], "reserved")
        self.assertEqual(self.db.execute("SELECT count(*) FROM git_host_push_head_audit_runs").fetchone()[0], 0)
        self.assertEqual(self.call("abort", "10"), self.call("receipt"))
        self.assertEqual(self.call("reserve")["fence_status"], "aborted")
        with self.assertRaises(ValueError):
            self.call("abort", "10")

    def test_rejects_wrong_identity_foreign_operations_and_plugins(self):
        self.call("reserve")
        self.args[-1] = "2"
        for action in ("reserve", "receipt"):
            with self.assertRaises(ValueError):
                self.call(action)
        self.args[-1] = "1"
        with self.assertRaises(ValueError):
            audit.dispatch(self.database, self.locks, "readback", ["binding", "41"])
        with patch.object(audit, "RECOVERY", self.database):
            with self.assertRaises(ValueError):
                self.call("receipt")
        self.db.execute("INSERT INTO settings VALUES('plugin_test','enabled')")
        with self.assertRaises(ValueError):
            self.call("abort", "10")
        self.db.execute("DELETE FROM settings")
        self.assertEqual(self.call("receipt")["status"], "reserved")

    def test_ignored_reservation_is_not_success(self):
        self.db.executescript("""CREATE TRIGGER ignored BEFORE INSERT ON git_host_push_head_audit_fences
            BEGIN SELECT RAISE(IGNORE); END;""")
        with self.assertRaises((ValueError, sqlite3.DatabaseError)):
            self.call("reserve")
        self.assertEqual(self.db.execute("SELECT count(*) FROM git_host_push_head_audit_fences").fetchone()[0], 0)

    @unittest.skipIf(os.geteuid() == 0, "The reservation ledger requires an unprivileged owner")
    def test_producer_and_ledger_replay_without_another_observation(self):
        self.db.execute("UPDATE repositories SET git_host_checkpoint_ref=?,git_host_checkpoint_sha=?", (REF, "a"*40))
        self.db.execute("INSERT INTO changesets(repository_id,scmid) VALUES(10,?)", ("a"*40,))
        binding = self.binding()
        req = request(binding)
        policy = state.AuditPolicy(req.deployment_id, 1, frozenset({41}), req.policy_sha256)
        ledger = state.ReservationLedger(self.database.parent / "ledger", req.deployment_id, require_root_parent=False)
        ledger.provision_empty()
        calls = []

        def bridge(script, args, **limits):
            calls.append(script)
            return audit.dispatch(self.database, self.locks, script, args)

        def observe(prepared):
            calls.append("observe")
            return dict(connection_id=41, repository_id=10, provider="github", ref=REF,
                        provider_head_sha="b"*40, checked_at=HEAD_TIME, source="provider_api",
                        authoritative=False, persisted=False)

        coordinator = state.StateCoordinator(
            ledger, policy_loader=lambda: policy, broker_call=bridge,
            release_call=lambda run, digest: dict(status="released", run_id=run, request_fingerprint=digest))
        prepared = producer.PreparedAudit(req, audit.request_fingerprint(req), None, None, binding, None, None)
        options = dict(prepare=lambda *args: prepared, state_call=state.StateService(coordinator).dispatch,
                       broker_call=bridge, observe=observe, recheck=lambda p: CONFIG_TIME)
        result = producer.run_pass(policy, None, None, 41, 10, req.run_id, **options)
        self.assertEqual(result["classification"], "head_diverged_at_read")
        self.assertEqual(result, producer.run_pass(policy, None, None, 41, 10, req.run_id, replay=True, **options))
        self.assertEqual(calls, ["audit_reserve", "observe", "audit_final", "audit_receipt", "audit_receipt"])

    def test_abort_and_final_cannot_both_commit(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.call, ["reserve"] * 4))
            self.assertEqual([r["status"] for r in results].count("reserved"), 1)
            attempts = [pool.submit(self.call, "abort", "10"), pool.submit(self.call, "final", wire(self.data))]
            self.assertEqual(sum(isinstance(f.exception(), ValueError) for f in attempts), 1)
            winner, = [f.result() for f in attempts if not f.exception()]
            self.assertEqual(winner, self.call("receipt"))
            self.assertEqual(self.db.execute("SELECT count(*) FROM git_host_push_head_audit_runs").fetchone()[0],
                             int(winner["status"] == "committed"))

    def test_rollback_if_lock_replaced_or_authorizer_rejects_hook(self):
        self.call("reserve")
        original = audit._insert

        def replace(*args):
            original(*args)
            (self.locks / "repo-10.lock").unlink()

        with patch.object(audit, "_insert", replace), self.assertRaises(ValueError):
            self.call("final", wire(self.data))
        self.db.executescript("""CREATE TRIGGER unexpected AFTER INSERT ON git_host_push_head_audit_runs
            BEGIN UPDATE git_host_connections SET active=0; END;""")
        with self.assertRaises(sqlite3.DatabaseError):
            self.call("final", wire(self.data))
        self.assertEqual(self.call("receipt")["status"], "reserved")
        self.assertEqual(self.binding()["status"], "ready")

    def test_audit_server_requires_a_bounded_trusted_configuration(self):
        path = self.locks / "server.json"
        option = "--python-audit-server"
        settings = dict(version=1, engine="postgresql", socket="/srv/private/db", name="redmine",
                        user="reader", writer="writer", driver_dir="/srv/drivers", lock_dir="/srv/private/locks")
        path.write_text(wire(settings))
        with self.assertRaises(launcher.LauncherError):
            launcher._worker_paths([option, str(path)])
        with patch.object(launcher, "_trusted_path") as trusted:
            for args in ([option], [option, "relative"], [option, "/etc/../settings"], [option, str(path), "extra"]):
                with self.assertRaises(launcher.LauncherError):
                    launcher._worker_paths(args)
            trusted.assert_not_called()
            server, mirrors = launcher._worker_paths([option, str(path)])
            trusted.assert_called_once_with(path, regular=True)
            self.assertEqual((), mirrors)
            self.assertEqual("postgresql", server.engine)
            malformed = [b"[]", b"\xff", b" " * 4096 + path.read_bytes(),
                         b'{"version":1,' + path.read_bytes()[1:]]
            malformed.extend(wire(settings | update).encode() for update in (
                {"version": 2}, {"version": True}, {"socket": "relative"}, {"driver_dir": "/tmp/../other"},
                {"lock_dir": "/srv/private/db"}, {"name": 1}, {"engine": "sqlite"}, {"user": "writer"},
                {"writer": ""}, {"name": "bad name"}, {"extra": "unexpected"}))
            malformed.extend(wire({k: v for k, v in settings.items() if k != key}).encode() for key in settings)
            for index, raw in enumerate(malformed):
                path.write_bytes(raw)
                with self.subTest(case=index), self.assertRaises(launcher.LauncherError):
                    launcher._worker_paths([option, str(path)])

    def test_audit_launcher_keeps_server_settings_out_of_other_children(self):
        config = launcher.AuditServer("mysql", "/socket", "redmine", "reader", "writer", "/drivers", "/locks")
        launch = launcher.LaunchRequest("audit_reserve", ("reserve", *self.args), 5, 2048, *self.args[:2], "0"*32)
        with patch.object(audit.broker, "_safe_script", return_value=True):
            native = launcher._audit_command(launch, config)
            self.assertEqual((sys.executable, "-I", "-S", "-B", audit.__file__, "--server",
                              "audit_reserve", *launch.argv), native)
            with self.assertRaises(launcher.LauncherError):
                launcher._audit_command(launch, config, (Path("/registry"), Path("/mirrors")))
            other = launcher.LaunchRequest("readback", ("binding", "41"), 5, 2048, *self.args[:2], "0"*32)
            self.assertIsNone(launcher._audit_command(other, config))
        with patch.object(audit.broker, "_check_driver_tree") as check:
            clean = audit.broker._environment()
            self.assertEqual(clean, launcher._worker_environment(config, None))
            self.assertEqual(clean, launcher._worker_environment(self.database, native))
            check.assert_not_called()
            self.assertEqual(clean | config.environment(), launcher._worker_environment(config, native))
            check.assert_called_once_with(Path("/drivers"), "mysql")
            check.side_effect = audit.broker.client.BrokerError()
            with self.assertRaises(launcher.LauncherError):
                launcher._worker_environment(config, native)

    def test_launcher_only_selects_explicit_audits_and_sync_binding(self):
        option = "--python-audit-sqlite"
        self.assertIsNone(launcher._audit_database([]))
        for args in ([option], [option, "db"], [option, "/db/../db"], [option, "/db", "extra"]):
            with self.assertRaises(launcher.LauncherError):
                launcher._audit_database(args)
        path = launcher._audit_database([option, str(self.database)])
        launch = launcher.LaunchRequest("audit_reserve", ("reserve", *self.args), 5, 2048, *self.args[:2], "0"*32)
        self.assertIsNone(launcher._audit_command(launch, None))
        with patch.object(audit.broker, "_safe_script", return_value=False), self.assertRaises(launcher.LauncherError):
            launcher._audit_command(launch, path)
        with patch.object(audit.broker, "_safe_script", return_value=True):
            cmd = launcher._audit_command(launch, path)
            self.assertEqual(cmd[:5], (sys.executable, "-I", "-S", "-B", audit.__file__))
            self.assertEqual(cmd[5:], (str(path), "audit_reserve", *launch.argv))
            for action in ("binding", "sync_binding"):
                item = launcher.LaunchRequest("readback", (action, "41", "10"), 5, 2048, *self.args[:2], "0"*32)
                self.assertEqual(launcher._audit_command(item, path) is None, action == "binding")
            bad = launcher.LaunchRequest("audit_reserve", launch.argv, 5, 2048, launch.run_id, "0"*64, "0"*32)
            with self.assertRaises(launcher.LauncherError):
                launcher._audit_command(bad, path)
        failed = subprocess.run([*cmd[:5], "/missing/private.db", *cmd[6:]], capture_output=True, timeout=10)
        self.assertEqual((failed.returncode, failed.stdout, failed.stderr), (1, b'{"status":"unavailable"}\n', b''))
