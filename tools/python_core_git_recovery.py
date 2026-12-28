# SPDX-License-Identifier: GPL-2.0-or-later
"""Operator-authorized fast-forward recovery on the native importer."""

import hashlib
import os
import re
import sqlite3
import time
from datetime import UTC, datetime

from python_catalog import WriteOperation
from python_core_auth import _utc
from python_core_git_changesets import history, save
from python_core_git_sync import _repo
from python_core_git_worker_common import MAX_STORED, connection, require, stamp
from python_core_git_worker_pages import read
from python_core_server import ServerDatabase
from python_project_route import _sqlite_file
from tools import git_host_recovery_common as common
from tools.git_host_sync_worker import LocalGit, SHA, SyncError, mirror_import_lock, single_worker_lock

MAX_NEW = 1000
BINDING = ("connection_id", "repository_id", "project_id", "provider", "provider_instance",
           "external_repository_id", "binding_sha256")
AUDIT = ("repository_id", "deployment_id", "nonce", "challenge", "snapshot_before_sha256",
         "snapshot_after_sha256", "observation_sha256", "ref", "old_sha", "target_sha")


def _database_identity(database, url):
    if isinstance(database, ServerDatabase):
        from python_core_import import _socket

        postgres = database.engine == "postgresql"
        path = str(database.socket)
        require(re.fullmatch(r"/[A-Za-z0-9_./-]+", path))
        expected = (f"postgresql:///{database.database}?host={path}&port=5432" if postgres
                    else f"mysql2:///{database.database}?socket={path}")
        require(url == expected)
        _socket(database.socket, postgres)
        endpoint = database.socket / ".s.PGSQL.5432" if postgres else database.socket
        info = endpoint.lstat()
        return database, info.st_dev, info.st_ino
    path = str(database)
    require(re.fullmatch(r"/[A-Za-z0-9_./-]+", path) and url in ("sqlite3:" + path, "sqlite3://" + path))
    return _sqlite_file(database)


def _deployment(sync):
    """The operator signs a deployment ID. Only the administrator selects its database."""
    identity, _ = common._admin_identity()
    config, _, verifier = common.verifier()
    launch = common._admin_file(common.LAUNCH_PATH)
    url = common.rails_environment().get("DATABASE_URL")
    database = _database_identity(sync.database, url)
    require(config["repository_lock_dir"] == str(sync.locks))
    require(common._admin_file(common.LAUNCH_PATH) == launch and common._admin_identity()[0] == identity)
    return identity, verifier, hashlib.sha256(launch).digest(), database


def _state(db, cid, rid):
    current = connection(db, cid)
    require(current and current["repository_id"] == rid)
    state = read(db, current, ["sync_binding", str(cid), str(rid)])
    require(state["status"] == "ready" and state["checkpoint_sha"] and not state["work_present"])
    return state


def _range(git, mirror, data, head, deadline):
    ref, old, target = data["ref"], data["old_sha"], data["target_sha"]
    expected = target if head == old else head
    git.verify_push(mirror, ref, expected, ref, target, before=old, deadline=deadline)
    code, actual = git._run(mirror, "rev-parse", "--verify", "--end-of-options", ref, deadline=deadline)
    require(code == 0 and actual.strip() == expected)
    code, _ = git._run(mirror, "merge-base", "--is-ancestor", old, target, deadline=deadline)
    require(code == 0)
    code, output = git._run(mirror, "rev-list", f"--max-count={MAX_NEW + 1}",
                            f"{old}..{target}", "--", deadline=deadline)
    ids = output.splitlines()
    require(code == 0 and 1 <= len(ids) <= MAX_NEW and target in ids
            and len(set(ids)) == len(ids) and all(SHA.fullmatch(sha) for sha in ids))
    return set(ids)


def _stored(db, rid, allowed):
    marks = ",".join("?" for _ in allowed)
    rows = db.execute(f"""SELECT scmid FROM changesets
        WHERE repository_id=? AND scmid IN ({marks}) LIMIT ?""", (rid, *allowed, MAX_NEW + 1))
    ids = [row[0] for row in rows]
    require(len(set(ids)) == len(ids))
    return set(ids)


def _audit(data, digest):
    return dict({key: data[key] for key in AUDIT}, git_host_connection_id=data["connection_id"],
                grant_sha256=digest, signer_fingerprint=data["key_fingerprint"], status="completed")


def _replay(db, audit, issued, expires, head, allowed):
    records = db.execute("""SELECT * FROM git_host_recovery_runs
        WHERE (deployment_id=? AND nonce=?) OR grant_sha256=? LIMIT 2""",
        (audit["deployment_id"], audit["nonce"], audit["grant_sha256"])).fetchall()
    if not records:
        require(head == audit["old_sha"])
        return None
    row = records[0]
    require(len(records) == 1 and all(row[key] == value for key, value in audit.items()))
    completed = _utc(row["completed_at"])
    require(_utc(row["issued_at"]).timestamp() == issued and issued - 30 <= completed.timestamp() < expires
            and 1 <= row["changeset_count"] <= len(allowed) and 0 <= row["issue_link_count"] <= MAX_NEW)
    if head == audit["target_sha"]:
        return "completed"
    delivery = db.execute("""SELECT processed_at FROM git_host_deliveries WHERE git_host_connection_id=?
        AND sync_status='completed' AND ref=? AND after_sha=? ORDER BY processed_at DESC LIMIT 1""",
        (audit["git_host_connection_id"], audit["ref"], head)).fetchone()
    require(delivery and _utc(delivery[0]) > completed)
    return "superseded"


def _import(db, repo, revisions, allowed, audit, issued):
    rid = repo["id"]
    inserted = len(allowed) - len(_stored(db, rid, allowed))
    require(inserted > 0)
    count = db.execute("SELECT count(*) FROM changesets WHERE repository_id=?", (rid,)).fetchone()[0]
    require(count <= MAX_STORED)
    links = """SELECT count(*) FROM changesets c JOIN changesets_issues i ON i.changeset_id=c.id
        WHERE c.repository_id=?"""
    previous = db.execute(links, (rid,)).fetchone()[0]
    save(db, repo, revisions, audit["ref"], audit["target_sha"])
    require(db.execute("SELECT count(*) FROM changesets WHERE repository_id=?", (rid,)).fetchone()[0]
            == count + inserted)
    added = db.execute(links, (rid,)).fetchone()[0] - previous
    require(0 <= added <= MAX_NEW)
    now = stamp()
    values = dict(audit, changeset_count=inserted, issue_link_count=added,
                  issued_at=stamp(datetime.fromtimestamp(issued, UTC)), completed_at=now, created_at=now, updated_at=now)
    db.execute(f"INSERT INTO git_host_recovery_runs ({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
               tuple(values.values()))


class NativeRecovery:
    def __init__(self, sync):
        self.sync = sync
        self.deployment = _deployment(sync)

    def _select(self, cid, rid):
        try:
            with self.sync._transaction(rid) as db:
                state = _state(db, cid, rid)
                mirror = self.sync._mirror(_repo(db, rid))
                require(_deployment(self.sync) == self.deployment)
                return state, mirror, mirror.lstat()
        except sqlite3.Error as error:
            raise SyncError("binding_mismatch") from error

    def capture(self, cid, rid):
        return self._select(cid, rid)[0]

    def apply(self, cid, rid, grant_path, registry, root):
        require(self.sync.registry == registry and self.sync.mirrors.path == root)
        data, digest = common.grant(grant_path)
        require(data["connection_id"] == cid and data["repository_id"] == rid)
        with single_worker_lock(registry):
            selected, mirror, identity = self._select(cid, rid)
            require(all(data[key] == selected[key] for key in BINDING) and data["ref"] == selected["checkpoint_ref"])
            with mirror_import_lock(mirror) as fd:
                require(os.path.samestat(identity, os.fstat(fd)))
                try:
                    return self._apply_locked(grant_path, data, digest, selected, mirror, fd)
                except (sqlite3.Error, OverflowError, LookupError) as error:
                    raise SyncError("recovery_failed") from error

    def _apply_locked(self, grant_path, data, digest, selected, mirror, fd):
        deadline = time.monotonic() + 180
        git = LocalGit()
        git.check_capacity(mirror, deadline=deadline)
        head = selected["checkpoint_sha"]
        cid, rid = data["connection_id"], data["repository_id"]
        target, old = data["target_sha"], data["old_sha"]
        allowed = _range(git, mirror, data, head, deadline)
        revisions = []
        if head == old:
            revisions = history(self.sync.worker, mirror, target, old, deadline)
            require(len(revisions) == len(allowed) and {revision.sha for revision in revisions} == allowed)
        audit = _audit(data, digest)
        with self.sync._transaction(rid, WriteOperation.RECOVER_GIT_PUSH) as db:
            require(_state(db, cid, rid) == selected)
            repo = _repo(db, rid)
            self.sync._mirror(repo, (mirror, fd))
            status = _replay(db, audit, data["issued_at"], data["expires_at"], head, allowed)
            if status is None:
                _import(db, repo, revisions, allowed, audit, data["issued_at"])
                status = "completed"
            require(_stored(db, rid, allowed) == allowed)
            require(_state(db, cid, rid) == dict(selected, checkpoint_sha=head if status == "superseded" else target))
            # Bound the final local verification while the database writer is held.
            require(_range(git, mirror, data, head, min(deadline, time.monotonic() + 5)) == allowed)
            self.sync._mirror(repo, (mirror, fd))
            require(common.grant(grant_path) == (data, digest) and _deployment(self.sync) == self.deployment)
            require(time.monotonic() < deadline and int(time.time()) < data["expires_at"])
            return {"status": status}
