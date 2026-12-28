#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Execute a supervised v2 head audit as the database worker, without provider access."""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "tools"), str(ROOT)]

from python_catalog import WriteOperation, _boolean, _snapshot
from python_core_server import ServerDatabase, configured_database
from python_core_auth import _utc
from python_core_git_evidence import iso
from python_core_git_links import RECOVERY, _directory, _lock
from python_core_git_worker_common import MAX_STORED, connection, require, stamp
from python_core_git_worker_pages import read
from python_trackers_route import _id
from tools import git_host_change_request_readback as readback
from tools import git_host_rails_broker as broker
from tools import git_host_sync_provider_head as provider
from tools.git_host_push_head_audit_state import AuditRequest, request_fingerprint

OPERATIONS = {
    "audit_reserve": WriteOperation.RESERVE_GIT_AUDIT,
    "audit_abort": WriteOperation.ABORT_GIT_AUDIT,
    "audit_final": WriteOperation.COMMIT_GIT_AUDIT,
    "audit_receipt": None,
}


def _binding(db, cid, rid):
    candidate = connection(db, cid)
    if not candidate:
        return {"status": "unavailable"}
    return read(db, candidate, ["sync_binding", str(cid), str(rid)])


def _validate(identity, data):
    binding = readback.Binding(
        data["connection_id"], data["project_id"], data["provider"], data["provider_instance"],
        data["external_repository_id"], data["repository_path"], Path("/"), data["external_project_id"])
    readback._validate_binding(binding)
    provider._mirror_binding(binding, (Path("/"), binding.provider, data["remote"], data["ref"]))
    fields = {key: value for key, value in data.items()
              if key not in {"classification", "provider_head_sha", "checked_at", "config_checked_at"}}
    for name in ("binding", "mirror"):
        fields[f"{name}_config_identity_sha256"] = fields.pop(f"{name}_file_identity_sha256")
    run, digest, deployment, generation = identity
    require(request_fingerprint(AuditRequest(run, deployment, generation, **fields)) == digest)
    require(iso(data["config_checked_at"]) == data["config_checked_at"])
    if data["checked_at"] is not None:
        require(iso(data["checked_at"], "seconds") == data["checked_at"])


def _receipt(db, identity, *, reserve=False, expected=None):
    run, digest, deployment, generation = identity
    result = dict(run_id=run, request_fingerprint=digest)
    fence = db.execute("""SELECT request_fingerprint, deployment_id, policy_generation, status, run_id
        FROM git_host_push_head_audit_fences WHERE run_id=?""", (run,)).fetchone()
    row = db.execute("SELECT * FROM git_host_push_head_audit_runs WHERE run_id=?", (run,)).fetchone()
    if not fence:
        require(reserve and not row)
        inserted = db.execute("""INSERT INTO git_host_push_head_audit_fences
            (run_id, request_fingerprint, deployment_id, policy_generation, status, created_at, updated_at)
            VALUES(?,?,?,?,'reserved',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""", identity)
        require(inserted.rowcount == 1)
        return dict(result, status="reserved")
    require(fence["run_id"] == run and fence[:3] == identity[1:])
    status = fence["status"]
    if status in ("reserved", "aborted"):
        require(not row)
    else:
        require(status == "committed" and row and row["run_id"] == run and not _boolean(row["authoritative"]))
        require((row["request_fingerprint"], row["deployment_id"], row["policy_generation"]) == identity[1:])
        checked = row["checked_at"]
        require(checked is None or _utc(checked).microsecond == 0)
        result.update(
            status=status, connection_id=_id(row["git_host_connection_id"]), repository_id=_id(row["repository_id"]),
            provider=row["provider"], ref=row["ref"], classification=row["classification"],
            checkpoint_sha=row["checkpoint_sha"], provider_head_sha=row["provider_head_sha"],
            work_present=_boolean(row["work_present"]), authoritative=False,
            checked_at=iso(checked, "seconds") if checked is not None else None,
            config_checked_at=iso(row["config_checked_at"]), recorded_at=iso(row["recorded_at"]))
        # For replay the external coordinator separately checks its durable reservation.
        require(broker._committed_release_receipt(result, run, digest, expected if expected is not None else result))
        if expected is not None:
            require(broker._valid_final_receipt(result, run, digest, expected))
    if reserve:
        return dict(status="existing", run_id=run, request_fingerprint=digest, fence_status=status)
    return dict(result, status=status)


def _insert(db, identity, data):
    current = _binding(db, data["connection_id"], data["repository_id"])
    require(current.pop("status") == "ready" and all(data[k] == v for k, v in current.items()))
    count = db.execute("SELECT count(*) FROM git_host_push_head_audit_runs WHERE git_host_connection_id=?",
                       (data["connection_id"],)).fetchone()[0]
    require(count < MAX_STORED)
    run, digest, deployment, generation = identity
    values = dict(data, run_id=run, fingerprint=digest, deployment=deployment, generation=generation, now=stamp(),
                  checked_at=stamp(_utc(data["checked_at"])) if data["checked_at"] is not None else None,
                  config_checked_at=stamp(_utc(data["config_checked_at"])))
    inserted = db.execute("""INSERT INTO git_host_push_head_audit_runs
        (run_id, request_fingerprint, deployment_id, policy_generation, git_host_connection_id,
         repository_id, provider, ref, binding_digest, binding_config_sha256, mirror_config_sha256,
         binding_file_identity_sha256, mirror_file_identity_sha256, checkpoint_sha, provider_head_sha,
         work_present, classification, checked_at, config_checked_at, recorded_at, authoritative,
         created_at, updated_at)
        VALUES(:run_id,:fingerprint,:deployment,:generation,:connection_id,
         :repository_id,:provider,:ref,:binding_sha256,:binding_config_sha256,:mirror_config_sha256,
         :binding_file_identity_sha256,:mirror_file_identity_sha256,:checkpoint_sha,:provider_head_sha,
         :work_present,:classification,:checked_at,:config_checked_at,:now,FALSE,
         :now,:now)""", values)
    require(inserted.rowcount == 1)


def check_locks(locks):
    # The isolated interpreter cannot load the pinned recovery verifier.
    try:
        RECOVERY.lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError("Pinned recovery requires the Rails audit worker")
    _directory(locks)


def _transaction(database, operation=None):
    return _snapshot(database, anonymous=False, record_token_use=False, operation=operation, git_worker="audit")


def dispatch(database, locks, script, args):
    require(broker.valid_argv(script, args))
    check_locks(locks)
    if script == "readback":
        require(args[0] == "sync_binding")
        with _transaction(database) as db:
            return _binding(db, int(args[1]), int(args[2]))
    require(script in OPERATIONS)
    identity = (*args[1:4], int(args[4]))
    operation = OPERATIONS[script]
    if script in ("audit_reserve", "audit_receipt"):
        with _transaction(database, operation) as db:
            return _receipt(db, identity, reserve=script == "audit_reserve")

    if script == "audit_final":
        data = json.loads(args[5])
        _validate(identity, data)
        rid = data["repository_id"]
        target = "committed"
    else:
        data = None
        rid = int(args[5])
        target = "aborted"
    with _lock(locks, rid, wait_timeout=5) as check_lock:
        with _transaction(database, operation) as db:
            changed = db.execute("""UPDATE git_host_push_head_audit_fences SET status=?
                WHERE run_id=? AND request_fingerprint=? AND deployment_id=? AND policy_generation=?
                AND status='reserved'""", (target, *identity))
            require(changed.rowcount == 1)
            if data is not None:
                _insert(db, identity, data)
            result = _receipt(db, identity, expected=data)
            require(result["status"] == target)
            check_lock()
            return result


def server_paths(database, prefix):
    if database != "--server":
        return Path(database), ROOT / "tmp" / "git_host_sync_locks"
    database = configured_database(prefix=prefix)
    drivers = Path(os.environ[prefix + "DRIVER_DIR"])
    locks = Path(os.environ[prefix + "LOCK_DIR"])
    require(isinstance(database, ServerDatabase) and database.writer)
    require(drivers.is_absolute() and sys.flags.isolated and sys.flags.no_site)
    # Load the verified drivers only after the launcher has dropped privileges.
    sys.path.append(str(drivers))
    return database, locks


def main():
    try:
        database, script, *args = sys.argv[1:]
        database, locks = server_paths(database, "REDMINE_GIT_AUDIT_")
        result = dispatch(database, locks, script, args)
        print(json.dumps(result, separators=(",", ":"), ensure_ascii=True))
        return 0
    except Exception:
        # Never include paths, audit payloads or database errors in broker output.
        print('{"status":"unavailable"}')
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
