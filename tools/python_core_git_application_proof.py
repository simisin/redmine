# SPDX-License-Identifier: GPL-2.0-or-later
"""Validate immutable push-head evidence shared by Rails, Python and the root launcher."""

import hashlib
import json
import os
import stat
from datetime import UTC, datetime

from python_core_auth import _utc
from python_core_server import ServerDatabase
from python_core_git_worker_common import require
from tools import git_host_rails_launcher as launcher

APPLICATIONS = "git_host_push_head_applications"
RECONCILIATIONS = "git_host_push_head_application_reconciliations"
PROVENANCE = tuple(f"{origin}_{kind}_{field}_sha256" for origin in ("audit", "provider")
                   for kind in ("binding", "mirror") for field in ("config", "file_identity"))
IMMUTABLE = (
    "run_id", "git_host_connection_id", "repository_id", "ref", "checkpoint_sha", "observed_head_sha",
    "provider_observed_at", "policy_deployment_id", "policy_generation", "policy_sha256", "provider_uid",
    "binding_digest", "intent_digest", "observation_fingerprint", "target_digest", "recorded_at", "created_at",
    *PROVENANCE,
)
PROOF_KEYS = {
    "boot_id", "broker_instance", "cgroup_dev", "cgroup_inode", "cgroup_path", "child_pid", "exit_code",
    "fingerprint", "launcher_instance", "nonce", "output_sha256", "pidfd_inode", "record_sha256", "run_id",
    "state", "target_gid", "target_uid",
}


def endpoint(database):
    # Do not open another descriptor for a live SQLite database.
    if isinstance(database, ServerDatabase):
        path = database.socket
        if database.engine == "postgresql":
            path = path / ".s.PGSQL.5432"
        info = path.lstat()
        require(stat.S_ISSOCK(info.st_mode))
        return info.st_dev, info.st_ino, info.st_ctime_ns
    info = database.lstat()
    return info.st_dev, info.st_ino


def _mysql_condition(column):
    if column in {"git_host_connection_id", "repository_id", "provider_observed_at", "policy_generation",
                  "provider_uid", "recorded_at", "created_at"}:
        return f"NOT (NEW.{column} <=> OLD.{column})"
    return f"NOT (CAST(NEW.{column} AS BINARY) <=> CAST(OLD.{column} AS BINARY))"


def _server_guards(db):
    # Each server reader is transaction-local. Check both tables even before the first retry.
    if getattr(db, "application_guards_verified", False):
        return
    for table in (APPLICATIONS, RECONCILIATIONS):
        _check_server_table(db, table)
    db.application_guards_verified = True


def _check_server_table(db, table):
    # Match the two Rails migrations, including column order and bytewise text comparisons.
    postgres = db.engine == "postgresql"
    if postgres:
        rows = db.execute("""SELECT t.tgname, t.tgtype, t.tgenabled, t.tgqual IS NULL,
            cardinality(t.tgattr), t.tgnargs, l.lanname, p.prosrc
            FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            JOIN pg_language l ON l.oid=p.prolang
            WHERE t.tgrelid=to_regclass(?) AND NOT t.tgisinternal""", ("public." + table,))
        condition = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in IMMUTABLE)
    else:
        metadata = json.loads(db.execute("SELECT python_git_application_guards()").fetchone()[0])
        require(type(metadata) is list and len(metadata) == 4)
        rows = [tuple(fields[1:]) for fields in metadata if fields[0] == table]
        condition = " OR ".join(map(_mysql_condition, IMMUTABLE))
    expected = set()
    for action in ("UPDATE", "DELETE"):
        if table == APPLICATIONS:
            name = "git_host_app_immutable" if action == "UPDATE" else "git_host_app_no_delete"
            message = "application target immutable" if action == "UPDATE" else "application deletion forbidden"
        else:
            name = "git_host_reconciliation_no_" + action.lower()
            message = "reconciliation evidence immutable"
        body = (f"RAISE EXCEPTION '{message}';" if postgres
                else f"SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}';")
        if table == APPLICATIONS and action == "UPDATE":
            body = f"IF {condition} THEN {body} END IF;"
            if postgres:
                body += " RETURN NEW;"
        if postgres:
            # BEFORE + ROW + UPDATE (19) or DELETE (11), enabled for ordinary sessions.
            expected.add((name, 19 if action == "UPDATE" else 11, "O", 1, 0, 0, "plpgsql", f" BEGIN {body} END "))
        else:
            expected.add((name, action, "BEFORE", "ROW", f"BEGIN {body} END"))
    require(set(rows) == expected)


def _guard(db, table, name, action, message, condition=""):
    expected = (f"CREATE TRIGGER {name} BEFORE {action} ON {table} {condition}"
                f"BEGIN SELECT RAISE(ABORT, '{message}'); END")
    found = db.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? AND name=?",
                       (table, name)).fetchone()
    require(found and found[0] == expected)


def guards(db):
    if hasattr(db, "engine"):
        return _server_guards(db)
    # Check the migration's actual trigger definitions, including every protected column.
    condition = " OR ".join(f"NEW.{key} IS NOT OLD.{key}" for key in IMMUTABLE)
    _guard(db, APPLICATIONS, "git_host_app_immutable", "UPDATE", "application target immutable",
           f"WHEN {condition} ")
    _guard(db, APPLICATIONS, "git_host_app_no_delete", "DELETE", "application deletion forbidden")


def digest(domain, *values):
    """Match PushHeadApplyBridge.digest, whose wire format uses byte lengths."""
    items = [b"-" if value is None else str(value).encode() for value in values]
    encoded = b"|".join(b"%d:" % len(item) + item for item in items)
    return hashlib.sha256(f"redmine.git_host.apply.{domain}.v1\0".encode() + encoded).hexdigest()


def iso(value):
    return _utc(value).isoformat(timespec="microseconds").replace("+00:00", "Z")


def whole_seconds(text):
    value = _utc(text)
    require(value.isoformat(timespec="seconds").replace("+00:00", "Z") == text)
    return value


def db_now(db):
    sql = {
        "postgresql": "SELECT floor(extract(epoch FROM clock_timestamp()))::bigint",
        "mysql": "SELECT UNIX_TIMESTAMP()",
        "sqlite": "SELECT CAST(strftime('%s','now') AS INTEGER)",
    }[getattr(db, "engine", "sqlite")]
    seconds = db.execute(sql).fetchone()[0]
    require(type(seconds) is int and 10**9 <= seconds < 10**12)
    return datetime.fromtimestamp(seconds, UTC)


def insert(db, table, values):
    # Column names come only from the worker's fixed field lists.
    require(table in (APPLICATIONS, RECONCILIATIONS))
    marks = ",".join("?" for _ in values)
    cursor = db.execute(f"INSERT INTO {table} ({','.join(values)}) VALUES({marks})", tuple(values.values()))
    require(cursor.rowcount == 1 and cursor.lastrowid > 0)
    return cursor.lastrowid


def checked_audit(db, run_id, cid, rid):
    audit = db.execute("SELECT * FROM git_host_push_head_audit_runs WHERE run_id=?", (run_id,)).fetchone()
    require(launcher._uuid4(run_id) and audit and audit["run_id"] == run_id
            and audit["git_host_connection_id"] == cid
            and audit["repository_id"] == rid and audit["authoritative"] == 0 and audit["work_present"] == 0
            and audit["classification"] == "head_diverged_at_read" and audit["checkpoint_sha"]
            and audit["provider_head_sha"])
    return audit


def intent_digest(row, audit):
    cid, rid = audit["git_host_connection_id"], audit["repository_id"]
    return digest("intent", audit["run_id"], audit["request_fingerprint"], cid, rid, audit["ref"],
                  audit["checkpoint_sha"], audit["binding_digest"], audit["binding_config_sha256"],
                  audit["mirror_config_sha256"], audit["binding_file_identity_sha256"],
                  audit["mirror_file_identity_sha256"], row["policy_deployment_id"], row["policy_generation"],
                  row["policy_sha256"], row["provider_uid"], *(row[key] for key in PROVENANCE))


def receipt(row, audit):
    cid, rid = audit["git_host_connection_id"], audit["repository_id"]
    require(row["binding_digest"] == audit["binding_digest"]
            and row["target_digest"] == digest("target", cid, row["ref"], row["checkpoint_sha"], row["observed_head_sha"])
            and row["run_id"] == audit["run_id"] and row["git_host_connection_id"] == cid
            and row["repository_id"] == rid and row["ref"] == audit["ref"]
            and row["checkpoint_sha"] == audit["checkpoint_sha"]
            and row["observed_head_sha"] == audit["provider_head_sha"])
    intent = intent_digest(row, audit)
    observed = iso(row["provider_observed_at"])
    require(intent == row["intent_digest"] and row["observation_fingerprint"] == digest(
        "observation", intent, row["observed_head_sha"], observed))
    fields = ("status", "run_id", "repository_id", "ref", "checkpoint_sha", "observed_head_sha",
              "intent_digest", "target_digest", "provider_uid", *PROVENANCE)
    return dict({key: row[key] for key in fields}, application_id=row["id"], connection_id=cid,
                provider_observed_at=observed, recorded_at=iso(row["recorded_at"]))


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _archive_bytes(name):
    return root_file(launcher.RECONCILIATION_PROOF_ROOT, name, 0o750, 0o640, os.getegid(), 4096)


def root_file(root, name, directory_mode, mode, gid, limit):
    path = root / (name + ".json")
    try:
        launcher._trusted_path(path, regular=True)
    except launcher.LauncherError as error:
        raise ValueError("Invalid reconciliation evidence") from error
    parent, before = root.lstat(), path.lstat()
    require(stat.S_IMODE(parent.st_mode) == directory_mode and parent.st_gid == gid == before.st_gid
            and stat.S_IMODE(before.st_mode) == mode and before.st_nlink == 1 and 0 < before.st_size <= limit)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        require(_identity(before) == _identity(os.fstat(fd)))
        raw = os.read(fd, limit + 1)
        require(len(raw) == before.st_size and _identity(before) == _identity(os.fstat(fd)) == _identity(path.lstat()))
        return raw
    finally:
        os.close(fd)


def _archive(ledger):
    run, name = ledger["proof_run_id"], ledger["archive_id"]
    require(launcher._uuid4(run) and isinstance(name, str) and name.startswith(run + "-")
            and launcher.NONCE.fullmatch(name[37:]))
    raw = _archive_bytes(name)
    archive = json.loads(raw)
    require(type(archive) is dict and raw == launcher._canonical_json(archive) + b"\n")
    checksum = archive.pop("archive_sha256")
    require(checksum == ledger["archive_sha256"] == hashlib.sha256(launcher._canonical_json(archive)).hexdigest())
    proof = archive.pop("attestation")
    require(type(archive["version"]) is int and type(archive["application_id"]) is int and
            archive == dict(version=1, ticket_id=ledger["ticket_id"], application_id=ledger["application_id"],
                            proof_run_id=run, proof_nonce=name[37:]))
    require(type(proof) is dict and set(proof) == PROOF_KEYS)
    record = proof.pop("record_sha256")
    require(record == ledger["proof_record_sha256"] == hashlib.sha256(launcher._canonical_json(proof)).hexdigest())
    require(proof["state"] == "reaped" and type(proof["exit_code"]) is int and proof["exit_code"] == 0
            and proof["run_id"] == run and proof["nonce"] == archive["proof_nonce"]
            and proof["cgroup_path"] == str(launcher.CGROUP_ROOT / name)
            and type(proof["target_uid"]) is int and proof["target_uid"] == ledger["provider_uid"]
            and type(proof["target_gid"]) is int and proof["target_gid"] == ledger["provider_gid"]
            and launcher.SHA256.fullmatch(proof["fingerprint"]) and proof["fingerprint"] == ledger["proof_fingerprint"]
            and launcher.SHA256.fullmatch(proof["output_sha256"])
            and proof["output_sha256"] == ledger["observation_output_sha256"])


def window(db, row):
    ledger = db.execute(f"SELECT * FROM {RECONCILIATIONS} WHERE application_id=? ORDER BY id DESC LIMIT 1",
                        (row["id"],)).fetchone()
    if not ledger:
        return None, False
    reconciliation_guards(db)
    require(all(ledger[key] == row[key] for key in ("observed_head_sha", "binding_digest", "provider_uid")))
    _archive(ledger)
    return ledger["id"], db_now(db) >= _utc(ledger["valid_until"])


def reconciliation_guards(db):
    if hasattr(db, "engine"):
        return _server_guards(db)
    for action in ("update", "delete"):
        _guard(db, RECONCILIATIONS, f"git_host_reconciliation_no_{action}", action.upper(),
               "reconciliation evidence immutable")
