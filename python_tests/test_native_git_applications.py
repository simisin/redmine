# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the version 2 worker with real Git objects and rollback-capable SQLite."""

import hashlib
import json
import os
import shutil
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from python_tests import test_native_git_push as push
from python_tests.test_git_host_push_head_apply_policy import RECORD
from tools import git_host_push_head_apply_policy as policy
from tools import git_host_rails_broker_client as broker
import python_core_git_applications as apps
import python_core_git_application_proof as proof
from python_core_git_worker_common import connection, stamp

RUN = "550e8400-e29b-41d4-a716-446655440000"
DEPLOYMENT = "550e8400-e29b-41d4-a716-446655440001"
REF = "refs/heads/main"
SCHEMA = f"""
CREATE TABLE git_host_push_head_applications(id INTEGER PRIMARY KEY,{','.join(proof.IMMUTABLE)},
    updated_at,processed_at,status,attempt_count,last_error_code);
CREATE TABLE git_host_push_head_apply_policies(git_host_connection_id,enabled,generation,
    deployment_id,policy_sha256,created_at,updated_at);
CREATE TABLE git_host_push_head_audit_runs(id INTEGER PRIMARY KEY,run_id UNIQUE,git_host_connection_id,repository_id,authoritative,
    work_present,classification,ref,checkpoint_sha,provider_head_sha,request_fingerprint,binding_digest,
    binding_config_sha256,mirror_config_sha256,binding_file_identity_sha256,mirror_file_identity_sha256,
    deployment_id,policy_generation,provider,checked_at,config_checked_at,recorded_at,created_at,updated_at);
CREATE TABLE git_host_push_head_application_reconciliations(id INTEGER PRIMARY KEY,application_id,
    observed_head_sha,binding_digest,provider_uid,provider_gid,valid_until,archive_id,archive_sha256,
    ticket_id UNIQUE,proof_run_id,proof_fingerprint,proof_record_sha256,observation_output_sha256,
    ticket_sha256,fresh_audit_id UNIQUE,reason_code,operator_id,prior_status,prior_attempt_count,
    prior_error_code,provider_observed_at,accepted_at,created_at,updated_at,
    provider_binding_metadata_sha256,provider_mirror_metadata_sha256,provider_token_metadata_sha256,
    {','.join(proof.PROVENANCE[4:])});
CREATE TRIGGER git_host_app_immutable BEFORE UPDATE ON git_host_push_head_applications WHEN
    {' OR '.join(f'NEW.{k} IS NOT OLD.{k}' for k in proof.IMMUTABLE)}
    BEGIN SELECT RAISE(ABORT, 'application target immutable'); END;
CREATE TRIGGER git_host_app_no_delete BEFORE DELETE ON git_host_push_head_applications
    BEGIN SELECT RAISE(ABORT, 'application deletion forbidden'); END;
CREATE TRIGGER git_host_reconciliation_no_update BEFORE UPDATE ON git_host_push_head_application_reconciliations
    BEGIN SELECT RAISE(ABORT, 'reconciliation evidence immutable'); END;
CREATE TRIGGER git_host_reconciliation_no_delete BEFORE DELETE ON git_host_push_head_application_reconciliations
    BEGIN SELECT RAISE(ABORT, 'reconciliation evidence immutable'); END;
"""


def insert(db, table, **values):
    return db.execute(f"INSERT INTO {table}({','.join(values)}) VALUES({','.join('?' for _ in values)})",
                      tuple(values.values())).lastrowid


def settings(mirror, cid=41, rid=10, pid=5, external="12345"):
    entry = dict(RECORD, connection_id=cid, repository_id=rid, project_id=pid,
                 external_repository_id=external, mirror=str(mirror))
    return proof.launcher._canonical_json(dict(version=2, deployment_id=DEPLOYMENT, generation=7,
        connection_ids=[cid], bindings=[entry], enabled=True, provider_uid=2001))


def seed_audit(db, active, old, head, cid=41, rid=10):
    previous = db.row_factory
    db.row_factory = sqlite3.Row
    binding = connection(db, cid)["identity"]
    db.row_factory = previous
    now = stamp(datetime.now(UTC).replace(microsecond=0))
    common = dict(git_host_connection_id=cid, created_at=now, updated_at=now)
    insert(db, "git_host_push_head_apply_policies", **common, enabled=1, policy_sha256=active.sha256,
           deployment_id=DEPLOYMENT, generation=7)
    common.update(run_id=RUN, repository_id=rid, ref=REF, checkpoint_sha=old, binding_digest=binding,
                  recorded_at=now, policy_generation=7)
    insert(db, "git_host_push_head_audit_runs", **common, authoritative=0, work_present=0,
           classification="head_diverged_at_read", provider_head_sha=head, request_fingerprint="a"*64,
           deployment_id=DEPLOYMENT, provider="github", checked_at=now, config_checked_at=now,
           binding_config_sha256="b"*64, mirror_config_sha256="d"*64,
           binding_file_identity_sha256="c"*64, mirror_file_identity_sha256="e"*64)
    return common, binding, now


def seed(db, active, old, head, cid=41, rid=10):
    common, binding, now = seed_audit(db, active, old, head, cid, rid)
    provenance = [letter*64 for letter in "bcdeabcd"]
    intent = proof.digest("intent", RUN, "a"*64, cid, rid, REF, old, binding, "b"*64, "d"*64, "c"*64,
                          "e"*64, DEPLOYMENT, 7, active.sha256, active.provider_uid, *provenance)
    return insert(db, proof.APPLICATIONS, **common, **dict(zip(proof.PROVENANCE, provenance, strict=True)),
                  policy_deployment_id=DEPLOYMENT, policy_sha256=active.sha256, provider_uid=active.provider_uid,
                  observed_head_sha=head, provider_observed_at=now, status="pending", attempt_count=0,
                  intent_digest=intent, target_digest=proof.digest("target", cid, REF, old, head),
                  observation_fingerprint=proof.digest("observation", intent, head, proof.iso(now)))


class ApplicationTest(unittest.TestCase):
    def setUp(self):
        self.repo = push.NativePushTest()
        self.addCleanup(self.repo.doCleanups)
        self.repo.setUp()
        self.assertEqual(1, self.repo.worker().run_target(41, 10, 1)["completed"])
        self.head = push.extend(self.repo.work)
        self.active = policy.parse_policy(settings(self.repo.mirror))
        self.db = self.repo.db
        self.db.executescript(" ".join(SCHEMA.split()))
        with self.db:
            self.aid = seed(self.db, self.active, self.repo.first, self.head)
        self.roles = broker.Policy(1103, 1104, 1201, version=2, rails_uid=os.geteuid(), resolver_uid=1105)
        self.enterContext(patch.object(broker, "load_policy", return_value=self.roles))
        self.enterContext(patch.object(policy, "load_policy", return_value=self.active))
        self.enterContext(patch.dict(os.environ, REDMINE_GIT_SYNC_NATIVE_SQLITE_DB=str(self.repo.database),
            REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR=str(self.repo.locks), REDMINE_GIT_SYNC_REGISTRY=str(self.repo.registry),
            REDMINE_GIT_SYNC_MIRROR_ROOT=str(self.repo.mirror.parent)))
        mirrors = push.worker.MirrorRoot(self.repo.mirror.parent, worker_uid=os.geteuid()+1)
        self.enterContext(patch.object(push.worker, "MirrorRoot", return_value=mirrors))
        self.bridge = push.worker.Bridge()

    def process(self):
        return push.worker.Worker({10: self.repo.mirror}, self.bridge.native.mirrors, self.bridge,
                                  push.worker.LocalGit()).run_application(self.aid)

    def state(self):
        return self.db.execute(f"SELECT status,attempt_count,last_error_code FROM {proof.APPLICATIONS}").fetchone()

    def unchanged(self):
        self.assertEqual([(self.repo.first,)], self.repo.rows("SELECT scmid FROM changesets"))
        self.assertEqual([(self.repo.first,)], self.repo.rows("SELECT git_host_checkpoint_sha FROM repositories"))
        self.assertEqual([(2,)], self.repo.rows("SELECT count(*) FROM changesets_issues"))

    def test_receipt_and_merge_import(self):
        deliveries = self.repo.rows("SELECT * FROM git_host_deliveries")
        before = self.bridge.call("application_receipt", RUN, 41, 10)
        self.assertEqual("pending", before["status"])
        self.assertEqual(self.head, before["observed_head_sha"])
        self.assertTrue(before["provider_observed_at"].endswith(".000000Z"))
        self.assertEqual(1, self.process()["completed"])
        self.assertEqual(dict(before, status="completed"), self.bridge.call("application_receipt", RUN, 41, 10))
        self.assertEqual(("completed", 0, None), self.state())
        self.assertEqual([(self.head,)], self.repo.rows("SELECT git_host_checkpoint_sha FROM repositories"))
        for table, count in (("changesets", 4), ("changeset_parents", 4), ("changesets_issues", 3), ("changes", 3)):
            self.assertEqual([(count,)], self.repo.rows(f"SELECT count(*) FROM {table}"))
        self.assertEqual(deliveries, self.repo.rows("SELECT * FROM git_host_deliveries"))
        self.assertEqual([(1,)]*3, self.repo.rows("SELECT status_id FROM issues"))
        self.assertEqual("completed", self.bridge.call("application_fail", self.aid, "git_failed")["status"])

    def test_absent_receipt_requires_an_eligible_audit(self):
        with self.assertRaises(push.worker.SyncError):
            self.bridge.call("application_receipt", DEPLOYMENT, 41, 10)
        with self.db:
            self.db.execute("""INSERT INTO git_host_push_head_audit_runs
                (run_id,git_host_connection_id,repository_id,classification,work_present,authoritative,
                 checkpoint_sha,provider_head_sha) VALUES(?,41,10,'head_diverged_at_read',0,0,?,?)""",
                (DEPLOYMENT, self.repo.first, self.head))
        self.assertEqual(dict(status="absent", run_id=DEPLOYMENT),
                         self.bridge.call("application_receipt", DEPLOYMENT, 41, 10))

    def test_replaced_database_between_commands(self):
        self.bridge.call("application_target", self.aid)
        moved = self.repo.database.parent / "original.db"
        self.repo.database.rename(moved)
        shutil.copyfile(moved, self.repo.database)
        with self.assertRaises(push.worker.SyncError):
            self.bridge.call("application_fail", self.aid, "git_failed")
        with closing(sqlite3.connect(self.repo.database)) as db:
            self.assertEqual(("pending", 0), db.execute(
                "SELECT status,attempt_count FROM git_host_push_head_applications").fetchone())
        self.unchanged()

    def test_replaced_mirror_between_target_and_lock(self):
        self.bridge.call("application_target", self.aid)
        moved = self.repo.database.parent / "original.git"
        self.repo.mirror.rename(moved)
        shutil.copytree(moved, self.repo.mirror)
        with push.worker.mirror_import_lock(self.repo.mirror) as fd, self.assertRaises(push.worker.SyncError):
            self.bridge.call("application_import", self.aid, self.repo.first, locked=(self.repo.mirror, fd))
        self.unchanged()

    def test_partial_history_cannot_commit_the_head(self):
        save = apps.save

        def only_head(db, repo, revisions, ref, head):
            save(db, repo, [replace(revisions[-1], parents=())], ref, head)

        with patch.object(apps, "save", only_head):
            self.assertEqual(1, self.process()["retrying"])
        self.unchanged()

    def test_isolated_role_and_command_sets(self):
        from tools import git_host_recovery_common as recovery

        with patch.object(broker, "load_policy", return_value=broker.Policy(1103, os.geteuid(), 1201, 2, 1104, 1105)):
            with self.assertRaises(push.worker.SyncError):
                push.worker.Bridge()
            with self.assertRaises(push.worker.SyncError):
                self.bridge.call("application_receipt", RUN, 41, 10)
        with self.assertRaises(push.worker.SyncError):
            self.bridge.call("list", 0, 0)
        with self.assertRaises(push.worker.SyncError):
            recovery.native_recovery()
        self.unchanged()

    def test_disabled_policy_blocks(self):
        self.db.executescript("UPDATE git_host_push_head_apply_policies SET enabled=0;")
        self.assertEqual(1, self.process()["failed"])
        self.assertEqual(("blocked", 1, "policy_changed"), self.state())
        self.unchanged()

    def test_project_drift(self):
        self.db.executescript("UPDATE projects SET status=5 WHERE id=5;")
        self.assertEqual(1, self.process()["failed"])
        self.assertEqual(("blocked", 1, "preimport_drift"), self.state())
        self.unchanged()

    def test_outstanding_delivery_retries_then_blocks(self):
        self.repo.delivery(self.head)
        for count in (1, 2, 3):
            self.assertEqual(1, self.process()["retrying" if count < 3 else "failed"])
        self.assertEqual(("blocked", 3, "preimport_retryable"), self.state())
        self.unchanged()

    def test_trigger_and_audit_guards(self):
        self.db.executescript("UPDATE git_host_push_head_audit_runs SET request_fingerprint='bad';")
        with self.assertRaises(push.worker.SyncError):
            self.bridge.call("application_receipt", RUN, 41, 10)
        self.db.executescript("""DROP TRIGGER git_host_app_immutable;
            CREATE TRIGGER git_host_app_immutable BEFORE UPDATE ON git_host_push_head_applications
            BEGIN SELECT 1; END;""")
        with self.assertRaises(push.worker.SyncError):
            self.bridge.call("application_fail", self.aid, "git_failed")
        self.assertEqual(("pending", 0, None), self.state())
        self.unchanged()

    def test_no_mutation_of_delivery_from_trigger(self):
        self.db.executescript("""CREATE TRIGGER other AFTER UPDATE ON git_host_push_head_applications
            WHEN NEW.status='completed' BEGIN UPDATE git_host_deliveries SET sync_status='failed'; END;""")
        with self.assertRaises(push.worker.SyncError):
            self.process()
        self.assertEqual(("pending", 0, None), self.state())
        self.assertEqual([("completed",)], self.repo.rows("SELECT sync_status FROM git_host_deliveries"))
        self.unchanged()

    def test_policy_change_after_save_aborts_transaction(self):
        save = apps.save

        def drift(*args):
            save(*args)
            policy.load_policy.side_effect = policy.ApplyPolicyError()

        with patch.object(apps, "save", drift):
            self.assertEqual(1, self.process()["retrying"])
        self.unchanged()

    def test_delivery_during_git_scan_and_failure_exhaustion(self):
        original = apps.history

        def incoming(*args):
            self.repo.delivery(self.head)
            return original(*args)

        with patch.object(apps, "history", incoming):
            self.assertEqual(1, self.process()["retrying"])
        for attempt in ("pending", "failed"):
            self.assertEqual(attempt, push.worker.Bridge().call("application_fail", self.aid, "git_failed")["status"])
        self.unchanged()

    def test_import_needs_selection_and_held_mirror(self):
        with self.assertRaises(push.worker.SyncError):
            self.bridge.call("application_import", self.aid, self.repo.first)
        self.bridge.call("application_target", self.aid)
        with self.assertRaises(push.worker.SyncError):
            self.bridge.call("application_import", self.aid, self.repo.first)
        self.unchanged()

    def reopen(self, seconds):
        canonical = proof.launcher._canonical_json
        nonce = "9"*32
        name = RUN + "-" + nonce
        record = dict(boot_id=RUN, broker_instance=RUN, cgroup_dev=1, cgroup_inode=2,
                      cgroup_path=str(proof.launcher.CGROUP_ROOT / name), child_pid=12, exit_code=0,
                      fingerprint="c"*64, launcher_instance=RUN, nonce=nonce, output_sha256="d"*64,
                      pidfd_inode=4, run_id=RUN, state="reaped", target_gid=2002, target_uid=2001)
        record["record_sha256"] = hashlib.sha256(canonical(record)).hexdigest()
        archive = dict(application_id=self.aid, attestation=record, proof_nonce=nonce,
                       proof_run_id=RUN, ticket_id=DEPLOYMENT, version=1)
        archive["archive_sha256"] = hashlib.sha256(canonical(archive)).hexdigest()
        binding = self.db.execute(f"SELECT binding_digest FROM {proof.APPLICATIONS}").fetchone()[0]
        with self.db:
            insert(self.db, proof.RECONCILIATIONS, application_id=self.aid, observed_head_sha=self.head,
                   binding_digest=binding, provider_uid=2001, provider_gid=2002, archive_id=name,
                   valid_until=stamp(datetime.now(UTC)+timedelta(seconds=seconds)), ticket_id=DEPLOYMENT,
                   proof_run_id=RUN, proof_fingerprint=record["fingerprint"], proof_record_sha256=record["record_sha256"],
                   observation_output_sha256=record["output_sha256"], archive_sha256=archive["archive_sha256"])
        return canonical(archive) + b"\n"

    def test_reopened_application_needs_matching_proof(self):
        raw = self.reopen(120)
        with patch.object(proof, "_archive_bytes", return_value=raw.replace(b"reaped", b"failed")):
            with self.assertRaises(push.worker.SyncError):
                self.bridge.call("application_target", self.aid)
        self.unchanged()
        with patch.object(proof, "_archive_bytes", return_value=raw):
            self.assertEqual(1, self.process()["completed"])

    def test_expired_reconciliation_blocks(self):
        with patch.object(proof, "_archive_bytes", return_value=self.reopen(-10)):
            self.assertEqual(1, self.process()["failed"])
        self.assertEqual(("blocked", 1, "reconciliation_expired"), self.state())
        self.unchanged()

    def test_old_failure_cannot_charge_reopened_attempt(self):
        self.bridge.call("application_target", self.aid)
        with patch.object(proof, "_archive_bytes", return_value=self.reopen(120)):
            with self.assertRaises(push.worker.SyncError):
                self.bridge.call("application_fail", self.aid, "bridge_failed")
        self.assertEqual(("pending", 0, None), self.state())
        self.unchanged()
