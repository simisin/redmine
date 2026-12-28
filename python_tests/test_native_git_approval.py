# SPDX-License-Identifier: GPL-2.0-or-later
"""Run broker requests against a disposable SQLite queue and real local Git mirror."""

import hashlib
import json
import os
import socket
import sqlite3
import sys
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from python_tests import test_native_git_applications as fixtures
from python_tests import test_native_git_push as push
from tools import git_host_push_head_apply_once as apply_once
from tools import git_host_rails_broker as broker
from tools import git_host_rails_launcher as launcher
import python_core_git_approval as approval
import python_core_git_application_proof as proof
import python_core_git_reconciliation as reconcile

RUN = fixtures.RUN
FRESH = "550e8400-e29b-41d4-a716-446655440003"
TICKET = "550e8400-e29b-41d4-a716-446655440004"
canonical = launcher._canonical_json


def utc(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def observation(selected, head, observed):
    return dict(authoritative=False, persisted=False, source="provider_api", checked_at=observed,
                provider_head_sha=head, connection_id=selected["connection_id"], repository_id=selected["repository_id"],
                provider=selected["provider"], ref=selected["ref"],
                binding_semantic={key: selected[key] for key in reconcile.BINDING},
                mirror_semantic={key: selected[key] for key in reconcile.MIRROR},
                provider_binding_file_identity_sha256="b"*64, provider_mirror_file_identity_sha256="d"*64,
                **{"provider_" + k: selected[k] for k in ("binding_config_sha256", "mirror_config_sha256",
                                                         *reconcile.METADATA)})


def archive_for(observed, aid, ticket_id=TICKET, gid=2002):
    run, nonce = str(uuid.uuid4()), "9"*32
    name = run + "-" + nonce
    output = hashlib.sha256(canonical(observed) + b"\n").hexdigest()
    record = dict(boot_id=RUN, broker_instance=RUN, cgroup_dev=1, cgroup_inode=2,
                  cgroup_path=str(launcher.CGROUP_ROOT / name), child_pid=12, exit_code=0,
                  fingerprint="c"*64, launcher_instance=RUN, nonce=nonce, output_sha256=output,
                  pidfd_inode=4, run_id=run, state="reaped", target_gid=gid, target_uid=2001)
    record["record_sha256"] = hashlib.sha256(canonical(record)).hexdigest()
    archive = dict(application_id=aid, attestation=record, proof_nonce=nonce,
                   proof_run_id=run, ticket_id=ticket_id, version=1)
    archive["archive_sha256"] = hashlib.sha256(canonical(archive)).hexdigest()
    fields = dict(proof_run_id=run, proof_fingerprint=record["fingerprint"],
                  proof_record_sha256=record["record_sha256"], observation_output_sha256=output,
                  archive_id=name, archive_sha256=archive["archive_sha256"])
    return fields, canonical(archive) + b"\n"


def block(db, aid, fresh=FRESH):
    with db:
        db.execute(f"""UPDATE {proof.APPLICATIONS} SET status='blocked',attempt_count=3,
            last_error_code='preimport_retryable' WHERE id=?""", (aid,))
        columns = [r[1] for r in db.execute("PRAGMA table_info(git_host_push_head_audit_runs)")
                   if r[1] not in ("id", "run_id")]
        fields = ",".join(columns)
        return db.execute(f"""INSERT INTO git_host_push_head_audit_runs(run_id,{fields})
            SELECT ?,{fields} FROM git_host_push_head_audit_runs WHERE run_id=?""", (fresh, RUN)).lastrowid


@unittest.skipIf(os.geteuid() == 0, "Requires the unprivileged database owner")
class ApprovalTest(unittest.TestCase):
    def setUp(self):
        self.repo = push.NativePushTest()
        self.addCleanup(self.repo.doCleanups)
        self.repo.setUp()
        self.assertEqual(self.repo.worker().run_target(41, 10, 1)["completed"], 1)
        self.head = push.extend(self.repo.work)
        self.db = self.repo.db
        self.db.executescript(" ".join(fixtures.SCHEMA.split()))
        self.active = fixtures.policy.parse_policy(fixtures.settings(self.repo.mirror))
        self.selected = self.active.binding(41)
        with self.db:
            fixtures.seed_audit(self.db, self.active, self.repo.first, self.head)
        self.roles = fixtures.broker.Policy(1103, 1104, 1201, 2, os.geteuid(), 1105)
        self.enterContext(patch.object(fixtures.broker, "load_policy", return_value=self.roles))
        self.enterContext(patch.object(fixtures.policy, "load_policy", return_value=self.active))
        mirrors = push.worker.MirrorRoot(self.repo.mirror.parent, worker_uid=os.geteuid()+1)
        self.enterContext(patch.object(push.worker, "MirrorRoot", return_value=mirrors))
        self.worker = approval.Approval(self.repo.database, self.repo.locks, self.repo.registry, self.repo.mirror.parent)
        self.now = datetime.now(UTC).replace(microsecond=0)
        self.observed = observation(self.selected, self.head, utc(self.now))
        self.observations = 0

    def read(self, script, args, *unused, **options):
        if script != "apply_observe":
            if script == "apply_internal":
                self.internal = args
            return self.worker.dispatch(script, args)
        self.observations += 1
        self.assertTrue(broker.valid_argv(script, args))
        if options["archive_reconciliation"]:
            return self.observed, self.fields
        return self.observed

    def issue(self, retry=False):
        args = ["reconcile", self.ticket["ticket_id"], str(self.aid)] if retry else ["apply", RUN, "41", "10"]
        args.extend([self.selected["binding_config_path"], self.selected["mirror_config_path"]])
        with (patch.object(broker, "supervised_v2_read", self.read),
              patch.object(broker.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=2002))):
            return broker.supervised_v2_apply(args, self.roles, None)

    def blocked(self):
        receipt = self.issue()
        self.aid = receipt["application_id"]
        self.fresh = block(self.db, self.aid)
        self.ticket = dict(version=1, ticket_id=TICKET, application_id=self.aid, run_id=RUN, status="blocked",
                           last_error_code="preimport_retryable", reason="retry_after_transient", operator_id="ops",
                           target_digest=receipt["target_digest"], attempt_count=3, fresh_audit_run_id=FRESH,
                           issued_at=utc(self.now), expires_at=utc(self.now + timedelta(seconds=120)))
        self.fields, self.raw = archive_for(self.observed, self.aid)
        self.enterContext(patch.object(proof, "root_file", side_effect=lambda *a: canonical(self.ticket)))
        self.enterContext(patch.object(proof, "_archive_bytes", side_effect=lambda name: self.raw))

    def state(self):
        return self.db.execute(f"SELECT status,attempt_count,last_error_code FROM {proof.APPLICATIONS}").fetchall()

    def test_broker_approval_then_import_and_replay(self):
        queued = self.issue()
        self.assertEqual("pending", queued["status"])
        self.assertEqual(queued, apply_once._receipt(queued, RUN, 41, 10))
        self.assertEqual(queued, self.worker.dispatch("apply_internal", self.internal))
        self.assertEqual([(self.repo.first,)], self.repo.rows("SELECT git_host_checkpoint_sha FROM repositories"))
        with patch.dict(os.environ, REDMINE_GIT_SYNC_NATIVE_SQLITE_DB=str(self.repo.database),
                        REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR=str(self.repo.locks),
                        REDMINE_GIT_SYNC_REGISTRY=str(self.repo.registry),
                        REDMINE_GIT_SYNC_MIRROR_ROOT=str(self.repo.mirror.parent)):
            mirrors = push.worker.MirrorRoot(self.repo.mirror.parent)
            worker = push.worker.Worker({10: self.repo.mirror}, mirrors, push.worker.Bridge(), push.worker.LocalGit())
            self.assertEqual(1, worker.run_application(queued["application_id"])["completed"])
        with patch.object(fixtures.policy, "load_policy", side_effect=AssertionError):
            self.assertEqual(dict(queued, status="completed"), self.issue())
        self.assertEqual(self.observations, 1)
        self.assertEqual([(self.head,)], self.repo.rows("SELECT git_host_checkpoint_sha FROM repositories"))

    def test_competing_commits_and_changed_intent(self):
        self.pending_request()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.worker.dispatch("apply_internal", self.internal), range(4)))
        self.assertEqual(results, [results[0]]*4)
        self.assertEqual(self.state(), [("pending", 0, None)])
        data = dict(json.loads(self.internal[1]), provider_mirror_file_identity_sha256="8"*64)
        with self.assertRaises(ValueError):
            self.worker.dispatch("apply_internal", ["apply", canonical(data).decode()])

    def test_stale_audit_binding_policy_and_work_refuse(self):
        self.observed["checked_at"] = utc(self.now - timedelta(minutes=3))
        with self.assertRaises(ValueError):
            self.issue()
        with self.worker.snapshot() as db:
            digest = approval._binding(db, 41, 10)["binding_sha256"]
        for change, restore, params in (
            ("UPDATE git_host_push_head_audit_runs SET binding_digest='bad'",
             "UPDATE git_host_push_head_audit_runs SET binding_digest=?", (digest,)),
            ("UPDATE git_host_push_head_apply_policies SET generation=8",
             "UPDATE git_host_push_head_apply_policies SET generation=7", ()),
            ("UPDATE git_host_deliveries SET sync_status='failed'",
             "UPDATE git_host_deliveries SET sync_status='completed'", ()),
            ("INSERT INTO settings VALUES('plugin_test','enabled')", "DELETE FROM settings WHERE name='plugin_test'", ()),
        ):
            with self.subTest(sql=change):
                with self.db:
                    self.db.execute(change)
                try:
                    with self.assertRaises(ValueError):
                        self.worker.dispatch("apply_preflight", ["preflight", RUN, "41", "10"])
                finally:
                    with self.db:
                        self.db.execute(restore, params)
        self.assertEqual([], self.state())

    def test_reopen_once_with_archived_proof(self):
        self.blocked()
        result = self.issue(retry=True)
        self.assertEqual("reopened", result["status"])
        self.assertEqual(self.state(), [("pending", 0, None)])
        self.assertEqual(self.issue(retry=True), dict(result, status="already_recorded", ticket_id=TICKET))
        self.assertEqual(self.observations, 2)
        with self.assertRaises(ValueError):
            self.worker.dispatch("apply_internal", self.internal)
        self.assertEqual([(3, "ops")], self.repo.rows(
            f"SELECT prior_attempt_count,operator_id FROM {proof.RECONCILIATIONS}"))

    def test_ticket_proof_and_observation_changes_do_not_reopen(self):
        self.blocked()
        for key, value in (("attempt_count", 1), ("fresh_audit_run_id", RUN), ("expires_at", utc(self.now)),
                           ("operator_id", "../"), ("target_digest", "f"*64)):
            with patch.dict(self.ticket, {key: value}), self.assertRaises(ValueError):
                self.issue(retry=True)
        with patch.object(self, "raw", self.raw.replace(b"reaped", b"failed")), self.assertRaises(ValueError):
            self.issue(retry=True)
        with patch.dict(self.fields, observation_output_sha256="0"*64), self.assertRaises(ValueError):
            self.issue(retry=True)
        with patch.dict(self.observed, provider_binding_file_identity_sha256="1"*64), self.assertRaises(ValueError):
            self.issue(retry=True)
        self.assertEqual(self.state(), [("blocked", 3, "preimport_retryable")])
        self.assertEqual([], self.repo.rows(f"SELECT id FROM {proof.RECONCILIATIONS}"))

    def test_drift_during_git_walk_and_rejected_update_roll_back(self):
        self.blocked()
        original = push.worker.LocalGit.verify_push

        def drift(*args, **kwargs):
            original(*args, **kwargs)
            self.repo.delivery(self.head)

        with patch.object(push.worker.LocalGit, "verify_push", drift), self.assertRaises(ValueError):
            self.issue(retry=True)
        self.db.executescript(f"""DELETE FROM git_host_deliveries WHERE sync_status='pending';
            CREATE TRIGGER reject_reopen BEFORE UPDATE ON {proof.APPLICATIONS}
            BEGIN SELECT RAISE(ABORT,'rejected'); END;""")
        with self.assertRaises(sqlite3.DatabaseError):
            self.issue(retry=True)
        self.assertEqual(self.state(), [("blocked", 3, "preimport_retryable")])
        self.assertEqual([], self.repo.rows(f"SELECT id FROM {proof.RECONCILIATIONS}"))

    def test_identical_database_replacement_during_git_walk(self):
        self.blocked()
        original = push.worker.LocalGit.verify_push

        def replace(*args, **kwargs):
            original(*args, **kwargs)
            path = self.repo.database.with_suffix(".copy")
            other = sqlite3.connect(path)
            try:
                self.db.backup(other)
            finally:
                other.close()
            os.replace(path, self.repo.database)

        with patch.object(push.worker.LocalGit, "verify_push", replace), self.assertRaises(ValueError):
            self.issue(retry=True)
        with self.worker.snapshot() as db:
            self.assertEqual(db.execute(f"SELECT status FROM {proof.APPLICATIONS}").fetchone()[0], "blocked")
            self.assertIsNone(db.execute(f"SELECT id FROM {proof.RECONCILIATIONS}").fetchone())

    def test_policy_revocation_rolls_back_queue_insert(self):
        args = self.pending_request()
        with patch.object(fixtures.policy, "load_policy", side_effect=[self.active, None]), self.assertRaises(ValueError):
            self.worker.dispatch("apply_internal", args)
        self.assertEqual(self.state(), [])

    def pending_request(self):
        with patch.object(approval, "_enqueue", side_effect=ValueError), self.assertRaises(ValueError):
            self.issue()
        return self.internal

    def test_expired_window_requires_another_ticket_audit_and_proof(self):
        self.blocked()
        initial = self.issue(retry=True)
        next_id = str(uuid.uuid4())
        new_run = str(uuid.uuid4())
        old_archive = self.raw
        later = self.now + timedelta(seconds=122)
        block(self.db, self.aid, new_run)
        with self.db:
            self.db.execute(f"""UPDATE {proof.APPLICATIONS} SET last_error_code='reconciliation_expired',
                attempt_count=1 WHERE id=?""", (self.aid,))
            self.db.execute("""UPDATE git_host_push_head_audit_runs SET checked_at=?,recorded_at=?
                WHERE run_id=?""", (fixtures.stamp(later), fixtures.stamp(later), new_run))
        self.ticket.update(ticket_id=next_id, fresh_audit_run_id=new_run, issued_at=utc(later),
                           expires_at=utc(later + timedelta(seconds=120)), attempt_count=1,
                           last_error_code="reconciliation_expired", reason="retry_after_expired_window")
        self.observed["checked_at"] = utc(later)
        prior_name = self.fields["archive_id"]
        self.fields, self.raw = archive_for(self.observed, self.aid, next_id)
        with (patch.object(proof, "db_now", return_value=later),
              patch.object(proof, "_archive_bytes", side_effect=lambda name: old_archive if name == prior_name else self.raw)):
            result = self.issue(retry=True)
            self.assertEqual(result["status"], "reopened")
            self.assertGreater(result["reconciliation_id"], initial["reconciliation_id"])
            self.assertEqual(self.state(), [("pending", 0, None)])

    def test_missing_guards_and_local_mirror_advancement(self):
        self.blocked()
        push.git("update-ref", fixtures.REF, self.repo.first, cwd=self.repo.mirror)
        with self.assertRaises(push.worker.SyncError):
            self.issue(retry=True)
        self.db.executescript("DROP TRIGGER git_host_reconciliation_no_update;")
        with self.assertRaises(ValueError):
            self.issue(retry=True)

    def test_server_endpoints_are_pinned_through_approval(self):
        from python_core_server import ServerDatabase

        path = self.repo.locks / "db.sock"
        database = ServerDatabase("mysql", path, "redmine", "reader", "writer")
        with socket.socket(socket.AF_UNIX) as first, socket.socket(socket.AF_UNIX) as second:
            first.bind(str(path))
            worker = approval.Approval(database, self.repo.locks, self.repo.registry, self.repo.mirror.parent)
            worker.check_identity()
            path.unlink()
            second.bind(str(path))
            with self.assertRaises(ValueError):
                worker.check_identity()

    def test_supervised_server_separates_audit_and_approval_roles(self):
        root = self.repo.locks
        audit, config = root / "audit", root / "approval"
        settings = dict(version=1, engine="mysql", socket="/srv/socket", name="redmine", user="reader",
                        writer="writer", driver_dir="/srv/drivers", lock_dir="/srv/locks")
        audit.write_bytes(canonical(settings))
        other = settings | dict(user="approver", writer="approval_writer")
        paths = ["--python-supervised-server", str(audit), str(config), "/registry", "/mirrors"]
        with patch.object(launcher, "_trusted_path"):
            for update in (dict(user="writer"), dict(name="other"), dict(lock_dir="/other"), dict(socket="/other")):
                config.write_bytes(canonical(other | update))
                with self.assertRaises(launcher.LauncherError):
                    launcher._worker_paths(paths)
            config.write_bytes(canonical(other))
            database, mirrors = launcher._worker_paths(paths)
            for bad in (paths[:-1], paths + ["/extra"], paths[:-1] + ["/registry"]):
                with self.assertRaises(launcher.LauncherError):
                    launcher._worker_paths(bad)

        args = ("receipt", RUN, "41", "10")
        digest = hashlib.sha256(canonical(dict(script="apply_receipt", argv=args))).hexdigest()
        request = launcher.LaunchRequest("apply_receipt", args, 10, 8192, RUN, digest, "f"*32)
        read = launcher.LaunchRequest("readback", ("sync_binding", "41", "10"), 5, 2048, RUN, digest, "f"*32)
        with patch.object(broker, "_safe_script", return_value=True), patch.object(broker, "_check_driver_tree"):
            command = launcher._audit_command(request, database, mirrors)
            self.assertEqual(command[4:], (approval.__file__, "--server", "/registry", "/mirrors",
                                           "apply_receipt", *args))
            self.assertEqual(launcher._worker_environment(database, command),
                             broker._environment() | database.approval.environment("REDMINE_GIT_APPROVAL_"))
            audit_command = launcher._audit_command(read, database, mirrors)
            self.assertEqual(launcher._worker_environment(database, audit_command),
                             broker._environment() | database.audit.environment())
            self.assertEqual(broker._environment(), launcher._worker_environment(database, None))
            for bad in (command[:4], (*command[:4], "/other", "--server"), (*command[:5], "/db")):
                with self.assertRaises(launcher.LauncherError):
                    launcher._worker_environment(database, bad)
            with self.assertRaises(launcher.LauncherError):
                launcher._worker_environment(database.audit, command)

    def test_launcher_requires_explicit_paths_and_exact_fingerprint(self):
        flag = "--python-supervised-sqlite"
        for args in ([flag], [flag, "/db", "../registry", "/mirrors"], [flag, "/db", "/db", "/mirrors"]):
            with self.assertRaises(launcher.LauncherError):
                launcher._worker_paths(args)
        paths = launcher._worker_paths([flag, "/db", "/registry", "/mirrors"])
        args = ("receipt", RUN, "41", "10")
        digest = hashlib.sha256(canonical(dict(script="apply_receipt", argv=args))).hexdigest()
        request = launcher.LaunchRequest("apply_receipt", args, 10, 8192, RUN, digest, "f"*32)
        self.assertIsNone(launcher._audit_command(request, Path("/db")))
        with patch.object(broker, "_safe_script", return_value=True):
            cmd = launcher._audit_command(request, *paths)
            self.assertEqual(cmd, (sys.executable, "-I", "-S", "-B", approval.__file__,
                                   "/db", "/registry", "/mirrors", "apply_receipt", *args))
            bad = launcher.LaunchRequest("apply_internal", args, 10, 8192, RUN, digest, "f"*32)
            with self.assertRaises(launcher.LauncherError):
                launcher._audit_command(bad, *paths)
