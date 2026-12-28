# SPDX-License-Identifier: GPL-2.0-or-later
"""Reopen a blocked application only under a fresh operator ticket and archived observation."""

import hashlib
import json
import os
import time
from datetime import timedelta
from pathlib import Path

import python_core_git_application_proof as proof
from python_catalog import WriteOperation
from python_core_auth import _utc
from python_core_git_evidence import iso
from python_core_git_worker_common import require, stamp
from python_trackers_route import _id
from tools import git_host_push_head_apply_policy as policy
from tools import git_host_push_head_reconcile_ticket as tickets
from tools import git_host_sync_worker as sync
from tools.git_host_rails_launcher import _canonical_json

TICKET_KEYS = {"version", "ticket_id", "application_id", "run_id", "target_digest", "status", "last_error_code",
               "attempt_count", "fresh_audit_run_id", "reason", "operator_id", "issued_at", "expires_at"}
BINDING = ("connection_id", "project_id", "provider", "provider_instance", "external_project_id",
           "external_repository_id", "repository_path")
MIRROR = ("mirror", "provider", "remote", "ref")
METADATA = ("binding_metadata_sha256", "mirror_metadata_sha256", "token_metadata_sha256")
ARCHIVE = ("proof_run_id", "proof_fingerprint", "proof_record_sha256", "archive_id", "archive_sha256",
           "observation_output_sha256", "provider_uid", "provider_gid", "application_id", "ticket_id")


def _ticket(db, ticket_id, aid, *, replay=False):
    require(tickets._uuid(ticket_id))
    raw = proof.root_file(tickets.TICKET_DIRECTORY, ticket_id, 0o755, 0o644, 0, 2048)
    ticket = json.loads(raw)
    require(type(ticket) is dict and set(ticket) == TICKET_KEYS and _canonical_json(ticket) == raw
            and type(ticket["version"]) is int and ticket["version"] == 1 and ticket["ticket_id"] == ticket_id
            and _id(ticket["application_id"]) == aid and ticket["status"] == "blocked"
            and tickets._uuid(ticket["run_id"]) and tickets._uuid(ticket["fresh_audit_run_id"])
            and ticket["run_id"] != ticket["fresh_audit_run_id"] and tickets.SHA256.fullmatch(ticket["target_digest"])
            and tickets.OPERATOR.fullmatch(ticket["operator_id"]) and ticket["last_error_code"] in tickets.REASONS)
    reason, count = tickets.REASONS[ticket["last_error_code"]]
    require(reason == ticket["reason"] and _id(ticket["attempt_count"]) <= 3
            and (count is None or ticket["attempt_count"] == count))
    issued, expires = (proof.whole_seconds(ticket[key]) for key in ("issued_at", "expires_at"))
    now = proof.db_now(db)
    require(issued < expires <= issued + timedelta(seconds=120)
            and issued <= now + timedelta(seconds=5) and (replay or expires > now))
    return ticket, hashlib.sha256(raw).hexdigest(), expires


def _application(db, aid):
    proof.guards(db)
    proof.reconciliation_guards(db)
    row = db.execute(f"SELECT * FROM {proof.APPLICATIONS} WHERE id=?", (aid,)).fetchone()
    require(row)
    return row


def _receipt(db, ticket_id, aid):
    row = _application(db, aid)
    ticket, digest, _ = _ticket(db, ticket_id, aid, replay=True)
    record = db.execute(f"SELECT * FROM {proof.RECONCILIATIONS} WHERE ticket_id=?", (ticket_id,)).fetchone()
    if not record:
        return dict(status="absent", ticket_id=ticket_id, application_id=aid)
    require(record["ticket_id"] == ticket_id and record["application_id"] == aid and record["ticket_sha256"] == digest
            and row["run_id"] == ticket["run_id"] and row["target_digest"] == ticket["target_digest"])
    require(all(record[k] == row[k] for k in ("observed_head_sha", "binding_digest", "provider_uid")))
    latest, _ = proof.window(db, row)
    if latest != record["id"]:
        proof._archive(record)
    return dict(status="already_recorded", ticket_id=ticket_id, application_id=aid,
                reconciliation_id=record["id"], valid_until=iso(record["valid_until"], "seconds"))


def _preflight(worker, db, row, ticket_id):
    aid, cid, rid = row["id"], row["git_host_connection_id"], row["repository_id"]
    ticket, digest, expires = _ticket(db, ticket_id, aid)
    require(row["processed_at"] is None and all(row[key] == ticket[key] for key in
            ("status", "run_id", "target_digest", "last_error_code", "attempt_count")))
    original = proof.checked_audit(db, row["run_id"], cid, rid)
    proof.receipt(row, original)
    _, expired = proof.window(db, row)
    require(row["last_error_code"] != "reconciliation_expired" or expired)
    fresh = proof.checked_audit(db, ticket["fresh_audit_run_id"], cid, rid)
    require(fresh["id"] != original["id"] and fresh["provider_head_sha"] == row["observed_head_sha"]
            and fresh["binding_digest"] == row["binding_digest"] and fresh["ref"] == row["ref"]
            and fresh["checkpoint_sha"] == row["checkpoint_sha"] and fresh["provider"] == original["provider"]
            and all(fresh[key.removeprefix("audit_")] == original[key.removeprefix("audit_")]
                    for key in proof.PROVENANCE[:4]))
    require(not db.execute(f"SELECT 1 FROM {proof.APPLICATIONS} WHERE run_id=?", (fresh["run_id"],)).fetchone())
    require(not db.execute(f"""SELECT 1 FROM {proof.RECONCILIATIONS}
        WHERE ticket_id=? OR fresh_audit_id=?""", (ticket_id, fresh["id"])).fetchone())
    snapshot, active = worker.preflight(db, fresh)
    require((active.deployment_id, active.generation, active.sha256, active.provider_uid)
            == (row["policy_deployment_id"], row["policy_generation"], row["policy_sha256"], row["provider_uid"]))
    del snapshot["run_id"]
    snapshot.update(ticket_id=ticket_id, application_id=aid, fresh_audit_id=_id(fresh["id"]))
    return snapshot, active, fresh, ticket, digest, expires


def _observation(data, row, selected):
    observed = data["observed"]
    require(data["provider_uid"] == row["provider_uid"] and 0 < data["provider_gid"] < 2**31)
    expected = dict(source="provider_api", authoritative=False, persisted=False, checked_at=observed["checked_at"],
                    connection_id=row["git_host_connection_id"], repository_id=row["repository_id"],
                    provider=selected["provider"], ref=row["ref"], provider_head_sha=row["observed_head_sha"],
                    binding_semantic={key: selected[key] for key in BINDING},
                    mirror_semantic={key: selected[key] for key in MIRROR})
    expected.update({key: row[key] for key in proof.PROVENANCE[4:]})
    expected.update({"provider_" + key: selected[key] for key in METADATA})
    require(_canonical_json(expected) == _canonical_json(observed)
            and row["provider_binding_config_sha256"] == selected["binding_config_sha256"]
            and row["provider_mirror_config_sha256"] == selected["mirror_config_sha256"]
            and hashlib.sha256(_canonical_json(observed) + b"\n").hexdigest() == data["observation_output_sha256"])
    proof._archive(data)
    return proof.whole_seconds(observed["checked_at"])


def _reopen(db, row, data, state):
    snapshot, active, fresh, ticket, digest, expires = state
    require(snapshot["fresh_audit_id"] == data["fresh_audit_id"])
    observed = _observation(data, row, active.binding(row["git_host_connection_id"]))
    checked, recorded = _utc(fresh["checked_at"]), _utc(fresh["recorded_at"])
    now = proof.db_now(db)
    deadline = min(expires, checked + timedelta(seconds=120), observed + timedelta(seconds=120))
    require(now < deadline and checked <= observed and all(
        now - timedelta(seconds=120) <= t <= now + timedelta(seconds=5) for t in (observed, checked, recorded)))
    values = {key: data[key] for key in ARCHIVE}
    values.update({key: row[key] for key in (*proof.PROVENANCE[4:], "binding_digest", "observed_head_sha")})
    values.update({"provider_" + key: data["observed"]["provider_" + key] for key in METADATA})
    values.update(ticket_sha256=digest, fresh_audit_id=fresh["id"], reason_code=ticket["reason"],
                  operator_id=ticket["operator_id"], prior_status=row["status"], prior_attempt_count=row["attempt_count"],
                  prior_error_code=row["last_error_code"], provider_observed_at=stamp(observed),
                  accepted_at=stamp(now), valid_until=stamp(deadline), created_at=stamp(now), updated_at=stamp(now))
    ledger = proof.insert(db, proof.RECONCILIATIONS, values)
    changed = db.execute(f"""UPDATE {proof.APPLICATIONS} SET status='pending',attempt_count=0,
        last_error_code=NULL,updated_at=? WHERE id=? AND status='blocked' AND processed_at IS NULL""",
                         (stamp(now), row["id"]))
    require(changed.rowcount == 1 and active == policy.load_policy() and proof.db_now(db) < deadline)
    return dict(status="reopened", application_id=row["id"], reconciliation_id=ledger,
                valid_until=iso(stamp(deadline), "seconds"))


def dispatch(worker, args):
    action = args[0]
    if action == "reconcile_commit":
        data = json.loads(args[1])
        ticket_id, aid = data["ticket_id"], data["application_id"]
    else:
        ticket_id, aid = args[1], int(args[2])
    with worker.snapshot() as db:
        worker.check_identity()
        if action == "reconcile_receipt":
            return _receipt(db, ticket_id, aid)
        rid = _id(_application(db, aid)["repository_id"])
    with worker.transaction(rid) as db:
        row = _application(db, aid)
        require(row["repository_id"] == rid)
        before = _preflight(worker, db, row, ticket_id)
        if action == "reconcile_preflight":
            return before[0]
        mirror = Path(before[0]["mirror"])
        identity = mirror.lstat()
    # Match the importer lock order. Do not hold SQLite's writer while walking Git history.
    with sync.mirror_import_lock(mirror) as fd:
        require(os.path.samestat(identity, os.fstat(fd)))
        sync.LocalGit().verify_push(mirror, row["ref"], row["observed_head_sha"], row["ref"],
                                    row["checkpoint_sha"], deadline=time.monotonic() + 20)
        with worker.transaction(rid, WriteOperation.REOPEN_GIT_APPLICATION) as db:
            current = _application(db, aid)
            require(current == row)
            after = _preflight(worker, db, current, ticket_id)
            require(after == before and os.path.samestat(os.fstat(fd), mirror.lstat()))
            result = _reopen(db, row, data, after)
            require(worker.mirror(db, rid) == mirror and os.path.samestat(os.fstat(fd), mirror.lstat()))
            return result
