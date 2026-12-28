# SPDX-License-Identifier: GPL-2.0-or-later
"""Consume an approved version 2 push-head application without a Rails subprocess."""

import os
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import python_core_git_application_proof as evidence
from python_catalog import WriteOperation, _snapshot
from python_core_server import ServerDatabase
from python_core_git_changesets import history, save
from python_core_git_sync import NativeSync, _exists, _repo
from python_core_git_worker_common import connection, require, stamp
from python_project_route import _owned_file, _sqlite_file
from tools import git_host_push_head_apply_policy as policy
from tools import git_host_rails_broker_client as broker

MAX_ATTEMPTS = 3
TARGET_FIELDS = ("repository_id", "ref", "checkpoint_sha", "observed_head_sha", "target_digest",
                 "policy_deployment_id", "policy_generation", "policy_sha256")


def _application(db, aid):
    evidence.guards(db)
    row = db.execute("SELECT * FROM git_host_push_head_applications WHERE id=?", (aid,)).fetchone()
    require(row and row["status"] in ("pending", "failed", "completed", "blocked")
            and 0 <= row["attempt_count"] <= MAX_ATTEMPTS)
    return row


def _verify_saved(db, rid, revisions):
    expected = [revision.sha for revision in revisions]
    require(len(set(expected)) == len(expected))
    for offset in range(0, len(expected), 500):
        batch = expected[offset:offset+500]
        marks = ",".join("?" for _ in batch)
        rows = db.execute(f"""SELECT scmid FROM changesets WHERE repository_id=? AND scmid IN ({marks})
            GROUP BY scmid HAVING count(*)=1""", (rid, *batch))
        require({row[0] for row in rows} == set(batch))


def _fail(db, row, code):
    attempts = min(row["attempt_count"] + 1, MAX_ATTEMPTS)
    if code in ("policy_changed", "preimport_drift", "reconciliation_expired"):
        status = "blocked"
    elif attempts < MAX_ATTEMPTS:
        status = "pending"
    else:
        status = "blocked" if code == "preimport_retryable" else "failed"
    result = db.execute("""UPDATE git_host_push_head_applications SET attempt_count=?,last_error_code=?,status=?,updated_at=? WHERE id=? AND status='pending'""",
        (attempts, code, status, stamp(), row["id"]))
    require(result.rowcount == 1)
    return dict(status=status, application_id=row["id"])


def _approved(db, row, roles):
    cid = row["git_host_connection_id"]
    operator = policy.load_policy()
    saved = db.execute("""SELECT deployment_id,generation,policy_sha256 FROM git_host_push_head_apply_policies
        WHERE git_host_connection_id=? AND enabled=TRUE""", (cid,)).fetchone()
    version = (row["policy_deployment_id"], row["policy_generation"], row["policy_sha256"])
    if (not saved or tuple(saved) != version or cid not in operator.connection_ids
            or (operator.deployment_id, operator.generation, operator.sha256) != version
            or row["provider_uid"] != operator.provider_uid
            or operator.provider_uid in (roles.broker_uid, roles.fetch_uid, roles.resolver_uid, roles.rails_uid)):
        return None
    return operator.binding(cid)


def _current(db, row, record, *, imported=False):
    cid, rid = row["git_host_connection_id"], row["repository_id"]
    c = connection(db, cid)
    repo = _repo(db, rid)
    checkpoint = row["observed_head_sha"] if imported else row["checkpoint_sha"]
    if (not c or not repo or c["repository_id"] != rid or c["identity"] != row["binding_digest"]
            or repo["git_host_checkpoint_ref"] != row["ref"] or repo["git_host_checkpoint_sha"] != checkpoint
            or not _exists(db, rid, checkpoint) or record["mirror"] != repo["url"] or record["ref"] != row["ref"]
            or any(c[key] != record[key] for key in ("project_id", "repository_id", "provider",
                                                    "provider_instance", "external_repository_id"))):
        return None
    require(not db.execute("""SELECT 1 FROM git_host_deliveries WHERE git_host_connection_id=?
        AND sync_status IN ('pending','failed') LIMIT 1""", (cid,)).fetchone())
    audit = evidence.checked_audit(db, row["run_id"], cid, rid)
    evidence.receipt(row, audit)
    require(audit["binding_digest"] == c["identity"] and audit["provider"] == c["provider"]
            and audit["deployment_id"] == row["policy_deployment_id"]
            and audit["policy_generation"] == row["policy_generation"]
            and all(row[key] == audit[key.removeprefix("audit_")] for key in evidence.PROVENANCE[:4])
            and row["provider_binding_config_sha256"] == record["binding_config_sha256"]
            and row["provider_mirror_config_sha256"] == record["mirror_config_sha256"]
            and row["target_digest"] == evidence.digest(
                "target", cid, row["ref"], row["checkpoint_sha"], row["observed_head_sha"]))
    return repo


@dataclass(frozen=True)
class FetchSelection:
    row: sqlite3.Row
    window: int | None
    remote: str
    mirror: tuple[Path, int, int]
    repo: sqlite3.Row


class NativeApplications(NativeSync):
    """Version 2 owns only the import side of the supervised approval protocol."""

    applications_only = True

    def __init__(self, *args, roles):
        super().__init__(*args)
        self.roles = roles
        self.database_identity = (evidence.endpoint(self.database) if isinstance(self.database, ServerDatabase)
                                  else _sqlite_file(self.database))
        self.automatic = None
        self.attempt = self.mirror_identity = None

    def _open(self, operation=None):
        return _snapshot(self.database, anonymous=False, record_token_use=False,
                         operation=operation, git_worker="application")

    def _roles(self, *, in_transaction=False):
        require(self.roles.version == 2 and self.roles.rails_uid == os.geteuid() != 0
                and broker.load_policy() == self.roles)
        if isinstance(self.database, ServerDatabase):
            require(self.database_identity == evidence.endpoint(self.database))
            return
        # Closing another descriptor for this file would release SQLite's process locks.
        paths = (self.database, self.database.with_name(self.database.name + "-wal"),
                 self.database.with_name(self.database.name + "-shm"))
        identity = (tuple(map(_owned_file, paths[:len(self.database_identity)]))
                    if in_transaction else _sqlite_file(self.database))
        require(identity == self.database_identity)

    @contextmanager
    def _locked(self, aid, operation):
        with self._open() as db:
            rid = _application(db, aid)["repository_id"]
        with self._transaction(rid, operation) as db:
            row = _application(db, aid)
            require(row["repository_id"] == rid)
            yield db, row
            self._roles(in_transaction=True)

    def _selection(self, db, config):
        self._roles(in_transaction=True)
        roles = self.roles
        require(config.operator_uid == self.mirrors.owner_uid
                and config.operator_uid not in (0, roles.broker_uid, roles.fetch_uid, roles.rails_uid, roles.resolver_uid))
        rows = db.execute("""SELECT id,status FROM git_host_push_head_applications
            WHERE (git_host_connection_id=? OR repository_id=?) AND status IN ('pending','failed') LIMIT 2""",
            (config.connection_id, config.repository_id)).fetchall()
        if not rows:
            return None
        require(len(rows) == 1 and rows[0]["status"] == "pending")
        row = _application(db, rows[0]["id"])
        require(row["git_host_connection_id"] == config.connection_id and row["repository_id"] == config.repository_id
                and row["binding_digest"] == config.identity and row["ref"] == config.ref
                and row["provider_uid"] != config.operator_uid and row["attempt_count"] < MAX_ATTEMPTS)
        record = _approved(db, row, roles)
        require(record and record["provider"] == config.provider)
        repo = _current(db, row, record)
        window, expired = evidence.window(db, row)
        require(repo and not expired)
        path = self._mirror(repo)
        info = path.lstat()
        return FetchSelection(row, window, record["remote"], (path, info.st_dev, info.st_ino), repo)

    @contextmanager
    def approved_fetch(self, config):
        """Release the database before IPC and pin the selection through the guarded import."""
        try:
            require(self.automatic is None)
            self._roles()
            with self._transaction(config.repository_id) as db:
                selected = self._selection(db, config)
        except (broker.BrokerError, sqlite3.Error, OSError, TypeError, ValueError, LookupError,
                OverflowError, RecursionError) as error:
            raise self.worker.SyncError("binding_mismatch") from error
        self.attempt = None
        self.automatic = (config, selected)
        try:
            yield selected
        finally:
            self.automatic = None

    def _check_selection(self, db, row):
        config, selected = self.automatic
        require(selected and selected.row == row and self._selection(db, config) == selected)
        return selected

    def _receipt(self, run_id, cid, rid):
        with self._transaction(rid) as db:
            audit = evidence.checked_audit(db, run_id, cid, rid)
            row = db.execute("SELECT * FROM git_host_push_head_applications WHERE run_id=?", (run_id,)).fetchone()
            self._roles(in_transaction=True)
            return evidence.receipt(row, audit) if row else dict(status="absent", run_id=run_id)

    def _verify(self, path, row, deadline):
        self.worker.LocalGit().verify_push(path, row["ref"], row["observed_head_sha"], row["ref"],
                                           row["checkpoint_sha"], before=row["checkpoint_sha"], deadline=deadline)

    def _target(self, aid, deadline):
        self.attempt = self.mirror_identity = None
        with self._locked(aid, WriteOperation.UPDATE_GIT_APPLICATION) as (db, row):
            require(row["status"] == "pending")
            if self.automatic is not None:
                selected = self._check_selection(db, row)
                self.attempt = (row, selected.window)
                path = selected.mirror[0]
            else:
                window, expired = evidence.window(db, row)
                self.attempt = (row, window)
                if expired:
                    return _fail(db, row, "reconciliation_expired")
                record = _approved(db, row, self.roles)
                if not record:
                    return _fail(db, row, "policy_changed")
                repo = _current(db, row, record)
                if not repo:
                    return _fail(db, row, "preimport_drift")
                path = self._mirror(repo)
            self.mirror_identity = path.lstat()
        self._verify(path, row, deadline)
        return dict({key: row[key] for key in TARGET_FIELDS}, status="ready", application_id=aid,
                    connection_id=row["git_host_connection_id"])

    def _failure(self, aid, code):
        require(code in self.worker.FAIL_CODES and (self.automatic is None or self.attempt is not None))
        with self._locked(aid, WriteOperation.UPDATE_GIT_APPLICATION) as (db, row):
            if row["status"] != "pending":
                return dict(status=row["status"], application_id=aid)
            if self.automatic is not None:
                self._check_selection(db, row)
                return _fail(db, row, code)
            window, expired = evidence.window(db, row)
            require(self.attempt is None or self.attempt == (row, window))
            return _fail(db, row, "reconciliation_expired" if expired else code)

    def _import(self, aid, checkpoint, deadline, locked):
        require(locked)
        with self._open() as db:
            row = _application(db, aid)
            if row["status"] == "completed":
                return dict(status="completed", application_id=aid)
            require(row["status"] == "pending" and row["checkpoint_sha"] == checkpoint)
            record = _approved(db, row, self.roles)
            require(record)
            repo = _current(db, row, record)
            window, expired = evidence.window(db, row)
            require(repo and not expired and self.attempt == (row, window))
            path = self._mirror(repo, locked)
            require(self.mirror_identity and os.path.samestat(self.mirror_identity, os.fstat(locked[1])))
        head = row["observed_head_sha"]
        revisions = history(self.worker, path, head, checkpoint, deadline)
        require(revisions)
        self._verify(path, row, deadline)
        with self._locked(aid, WriteOperation.IMPORT_GIT_APPLICATION) as (db, live):
            if self.automatic is not None:
                selected = self._check_selection(db, live)
                require(live == row and selected.repo == repo and selected.window == window)
            else:
                require(live == row and _approved(db, live, self.roles) == record)
                require(_current(db, live, record) == repo and evidence.window(db, live) == (window, False))
            self._mirror(repo, locked)
            save(db, repo, revisions, row["ref"], head)
            _verify_saved(db, repo["id"], revisions)
            self._verify(path, live, min(deadline, time.monotonic() + 5))
            require(_current(db, live, record, imported=True))
            self._mirror(repo, locked)
            now = stamp()
            result = db.execute("""UPDATE git_host_push_head_applications SET status='completed',processed_at=?,last_error_code=NULL,updated_at=?
                WHERE id=? AND status='pending'""", (now, now, aid))
            require(result.rowcount == 1 and _approved(db, live, self.roles) == record
                    and evidence.window(db, live) == (window, False))
            self.worker._remaining_timeout(deadline, 180)
            return dict(status="completed", application_id=aid)

    def call(self, command, args, deadline, locked):
        try:
            self._roles()
            deadline = time.monotonic() + self.worker._remaining_timeout(deadline, 180)
            if command == "application_receipt":
                return self._receipt(*args)
            if command == "application_target":
                return self._target(*args, deadline)
            if command == "application_import":
                return self._import(*args, deadline, locked)
            if command == "application_fail":
                return self._failure(*args)
            raise self.worker.SyncError("bridge_failed")
        except (broker.BrokerError, sqlite3.Error, OSError, TypeError, ValueError, LookupError,
                OverflowError, RecursionError) as error:
            raise self.worker.SyncError("bridge_failed") from error
