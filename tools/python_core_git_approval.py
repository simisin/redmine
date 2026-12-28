#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Supervised v2 push-head approvals under the database owner's isolated identity."""

import json
import os
import sys
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "tools"), str(ROOT)]

import python_core_git_application_proof as proof
import python_core_git_reconciliation as reconciliation
from python_catalog import WriteOperation, _snapshot
from python_core_auth import _utc
from python_core_git_audit import _binding, check_locks, server_paths
from python_core_server import ServerDatabase
from python_core_git_evidence import iso
from python_core_git_links import _lock
from python_core_git_worker_common import require, stamp
from tools import git_host_push_head_apply_policy as policy
from tools import git_host_rails_broker as broker
from tools import git_host_rails_broker_client as client
from tools import git_host_sync_worker as sync

AUDIT_HASHES = ("request_fingerprint", "binding_digest", *(key.removeprefix("audit_") for key in proof.PROVENANCE[:4]))
AUDIT_FIELDS = ("provider", "ref", "checkpoint_sha", "provider_head_sha", *AUDIT_HASHES)


def _existing(db, run):
    return db.execute(f"SELECT * FROM {proof.APPLICATIONS} WHERE run_id=?", (run,)).fetchone()


def _same_request(row, data):
    return (row["policy_deployment_id"] == data["deployment_id"] and row["policy_generation"] == data["generation"]
            and iso(row["provider_observed_at"], "seconds") == data["provider_observed_at"]
            and all(row[key] == data[key] for key in ("policy_sha256", "provider_uid", "observed_head_sha",
                                                       *proof.PROVENANCE)))


def _enqueue(db, data, audit, now):
    run, cid, rid = data["run_id"], data["connection_id"], data["repository_id"]
    checked, observed = _utc(audit["checked_at"]), proof.whole_seconds(data["provider_observed_at"])
    require(now - timedelta(seconds=120) <= checked <= observed <= now + timedelta(seconds=5))
    require(data["observed_head_sha"] == audit["provider_head_sha"]
            and all(data[k] == audit[k.removeprefix("audit_")] for k in proof.PROVENANCE[:4]))
    target = proof.digest("target", cid, audit["ref"], audit["checkpoint_sha"], data["observed_head_sha"])
    require(not db.execute(f"SELECT 1 FROM {proof.APPLICATIONS} WHERE target_digest=?", (target,)).fetchone())
    values = dict(run_id=run, git_host_connection_id=cid, repository_id=rid, ref=audit["ref"],
                  checkpoint_sha=audit["checkpoint_sha"], observed_head_sha=data["observed_head_sha"],
                  provider_observed_at=stamp(observed), recorded_at=stamp(now), created_at=stamp(now),
                  updated_at=stamp(now), policy_deployment_id=data["deployment_id"],
                  policy_generation=data["generation"], policy_sha256=data["policy_sha256"],
                  provider_uid=data["provider_uid"], binding_digest=audit["binding_digest"],
                  target_digest=target, status="pending", attempt_count=0,
                  **{key: data[key] for key in proof.PROVENANCE})
    intent = proof.intent_digest(values, audit)
    values.update(intent_digest=intent, observation_fingerprint=proof.digest(
        "observation", intent, data["observed_head_sha"], proof.iso(values["provider_observed_at"])))
    aid = proof.insert(db, proof.APPLICATIONS, values)
    row = _existing(db, run)
    require(row and row["id"] == aid and row["status"] == "pending" and _same_request(row, data))
    return proof.receipt(row, audit)


class Approval:
    def __init__(self, database, locks, registry, mirror_root):
        self.database, self.locks = database, locks
        self.registry, self.mirror_root = registry, mirror_root
        self.roles = client.load_policy()
        require(self.roles.version == 2 and self.roles.rails_uid == os.geteuid() != 0)
        check_locks(locks)
        self.identity = proof.endpoint(database)

    def check_identity(self):
        # Closing a second SQLite descriptor could release the live connection's locks.
        require(self.identity == proof.endpoint(self.database) and client.load_policy() == self.roles)

    def snapshot(self, operation=None):
        return _snapshot(self.database, anonymous=False, record_token_use=False,
                         operation=operation, git_worker="approval")

    @contextmanager
    def transaction(self, rid, operation=None):
        with _lock(self.locks, rid, wait_timeout=5) as check:
            with self.snapshot(operation) as db:
                self.check_identity()
                proof.guards(db)
                yield db
                self.check_identity()
                check()

    def mirror(self, db, rid):
        path = sync.read_registry(self.registry).get(rid)
        row = db.execute("SELECT url FROM repositories WHERE id=?", (rid,)).fetchone()
        require(path and row and row[0] == str(path))
        sync.MirrorRoot(self.mirror_root).validate(path)
        require((path / "config").is_file())
        return path

    def preflight(self, db, audit):
        cid, rid = audit["git_host_connection_id"], audit["repository_id"]
        active = policy.load_policy()
        selected = active.binding(cid)
        saved = db.execute("""SELECT deployment_id,generation,policy_sha256 FROM git_host_push_head_apply_policies
            WHERE git_host_connection_id=? AND enabled=TRUE""", (cid,)).fetchone()
        require(saved and tuple(saved) == (active.deployment_id, active.generation, active.sha256)
                and active.provider_uid not in (self.roles.fetch_uid, self.roles.broker_uid, self.roles.rails_uid,
                                                self.roles.resolver_uid)
                and audit["deployment_id"] == active.deployment_id and audit["policy_generation"] == active.generation)
        binding = _binding(db, cid, rid)
        require(binding["status"] == "ready" and not binding["work_present"]
                and all(binding[k] == selected[k] for k in ("connection_id", "repository_id", "project_id",
                        "provider", "provider_instance", "external_repository_id"))
                and binding["binding_sha256"] == audit["binding_digest"] and binding["provider"] == audit["provider"]
                and binding["checkpoint_ref"] == audit["ref"] == selected["ref"]
                and binding["checkpoint_sha"] == audit["checkpoint_sha"] != audit["provider_head_sha"]
                and broker._audit_ref(audit["ref"]) and broker.SHA1.fullmatch(audit["provider_head_sha"]))
        require(not db.execute(f"""SELECT 1 FROM {proof.APPLICATIONS}
            WHERE git_host_connection_id=? AND status IN ('pending','failed') LIMIT 1""", (cid,)).fetchone())
        require(all(broker.SHA256.fullmatch(audit[key]) for key in AUDIT_HASHES))
        mirror = self.mirror(db, rid)
        require(selected["mirror"] == str(mirror))
        version = dict(deployment_id=active.deployment_id, generation=active.generation,
                       policy_sha256=active.sha256, provider_uid=active.provider_uid)
        details = dict({key: audit[key] for key in AUDIT_FIELDS}, checked_at=iso(audit["checked_at"], "seconds"))
        return dict(status="ready", run_id=audit["run_id"], connection_id=cid, repository_id=rid,
                    sync_binding=binding, mirror=str(mirror), audit=details, policy=version), active

    def dispatch(self, script, args):
        require(script in {"apply_receipt", "apply_preflight", "apply_internal"} and broker.valid_argv(script, args))
        action = args[0]
        if action.startswith("reconcile_"):
            return reconciliation.dispatch(self, args)
        if action == "apply":
            data = json.loads(args[1])
            run, cid, rid = data["run_id"], data["connection_id"], data["repository_id"]
            operation = WriteOperation.QUEUE_GIT_APPLICATION
        else:
            run, cid, rid = args[1], int(args[2]), int(args[3])
            operation = None
        with self.transaction(rid, operation) as db:
            audit = proof.checked_audit(db, run, cid, rid)
            row = _existing(db, run)
            if action == "receipt":
                return proof.receipt(row, audit) if row else dict(status="absent", run_id=run)
            if row:
                require(action == "apply" and _same_request(row, data))
                return proof.receipt(row, audit)
            snapshot, active = self.preflight(db, audit)
            if action == "preflight":
                return snapshot
            selected = active.binding(cid)
            require(all(data[key] == val for key, val in snapshot["policy"].items())
                    and data["provider_binding_config_sha256"] == selected["binding_config_sha256"]
                    and data["provider_mirror_config_sha256"] == selected["mirror_config_sha256"])
            result = _enqueue(db, data, audit, proof.db_now(db))
            require(active == policy.load_policy() and str(self.mirror(db, rid)) == snapshot["mirror"])
            return result


def main():
    try:
        database, registry, mirrors, script, *args = sys.argv[1:]
        database, locks = server_paths(database, "REDMINE_GIT_APPROVAL_")
        worker = Approval(database, locks, Path(registry), Path(mirrors))
        print(json.dumps(worker.dispatch(script, args), separators=(",", ":"), ensure_ascii=True))
        return 0
    except Exception:
        print('{"status":"unavailable"}')
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
