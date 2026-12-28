# SPDX-License-Identifier: GPL-2.0-or-later
"""Native backend for signed push inspection, import and retry."""

import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from python_catalog import WriteOperation, _snapshot
from python_core_server import ServerDatabase
from python_core_git_changesets import history, save
from python_core_git_links import _directory, _lock
from python_core_git_worker_common import connection, require, stamp
from python_core_git_worker_pages import read

DUE = "sync_status='pending' AND (next_retry_at IS NULL OR next_retry_at<=?)"
MAX_ATTEMPTS = 12


def _item(row, c, repo):
    return dict(id=row["id"], connection_id=c["id"], repository_id=repo["id"], provider=c["provider"],
                ref=row["ref"], before=row["before_sha"], after=row["after_sha"],
                checkpoint_ref=repo["git_host_checkpoint_ref"], checkpoint_sha=repo["git_host_checkpoint_sha"])


def _pin(row, c, repo):
    return (c["identity"], repo["url"], row["id"], row["delivery_id"], row["body_sha256"], row["received_at"],
            row["ref"], row["before_sha"], row["after_sha"], row["attempt_count"], row["next_retry_at"])


def _repo(db, rid):
    return db.execute("""SELECT id,project_id,url,root_url,path_encoding,extra_info,
        git_host_checkpoint_ref,git_host_checkpoint_sha FROM repositories WHERE id=?""", (rid,)).fetchone()


def _exists(db, rid, sha):
    return bool(db.execute("SELECT 1 FROM changesets WHERE repository_id=? AND scmid=? LIMIT 1",
                           (rid, sha)).fetchone())


def _finish(db, delivery):
    updated = db.execute("""UPDATE git_host_deliveries SET sync_status='completed',processed_at=?,
        next_retry_at=NULL,last_error_code=NULL WHERE id=? AND sync_status='pending'""", (stamp(), delivery))
    require(updated.rowcount == 1)
    return {"status": "completed"}


def _fail(db, row, code):
    attempts = row["attempt_count"] + 1
    require(1 <= attempts <= MAX_ATTEMPTS and code not in ("policy_changed", "preimport_retryable"))
    terminal = attempts == MAX_ATTEMPTS
    status = "failed" if terminal else "pending"
    delay = min(30 * 2**(attempts - 1), 3600)
    due = None if terminal else stamp(datetime.now(UTC) + timedelta(seconds=delay))
    db.execute("""UPDATE git_host_deliveries SET sync_status=?,attempt_count=?,next_retry_at=?,last_error_code=?
        WHERE id=?""", (status, attempts, due, code, row["id"]))
    return {"status": status}


class NativeSync:
    """Retain the selection made by this worker until its guarded write."""

    def __init__(self, worker, database, locks, registry, mirrors):
        require(database.writer if isinstance(database, ServerDatabase) else database.is_absolute())
        _directory(locks)
        self.worker = worker
        self.database = database
        self.locks = locks
        self.registry = registry
        self.mirrors = mirrors
        self.selected = {}

    def _mirror(self, repo, locked=None):
        path = self.worker.read_registry(self.registry).get(repo["id"])
        require(path is not None and str(path) == repo["url"])
        self.mirrors.validate(path)
        if locked:
            require(path == locked[0] and os.path.samestat(path.lstat(), os.fstat(locked[1])))
        return path

    def _open(self, operation=None):
        server = isinstance(self.database, ServerDatabase)
        return _snapshot(self.database, anonymous=False, record_token_use=False, operation=operation,
                         git_worker="push" if server else None, delivery=not server)

    @contextmanager
    def _transaction(self, rid, operation=None):
        with _lock(self.locks, rid) as check:
            with self._open(operation) as db:
                yield db
                check()

    def _page(self, cursor):
        self.selected.clear()
        pending = []
        with self._open() as db:
            rows = db.execute(f"""SELECT d.* FROM git_host_deliveries d
                JOIN git_host_connections c ON c.id=d.git_host_connection_id
                JOIN projects p ON p.id=c.project_id AND p.status=1
                JOIN repositories r ON r.id=c.repository_id AND r.project_id=p.id
                WHERE c.active=TRUE AND c.sync_enabled=TRUE AND r.type='Repository::Git' AND r.git_host_reference_only=TRUE
                AND EXISTS (SELECT 1 FROM enabled_modules WHERE project_id=p.id AND name='repository')
                AND (SELECT count(*) FROM git_host_connections
                     WHERE repository_id=r.id AND active=TRUE AND sync_enabled=TRUE)=1
                AND d.id>? AND {DUE} ORDER BY d.id LIMIT ?""", (cursor, stamp(), self.worker.PAGE_SIZE))
            for row in rows:
                c = connection(db, row["git_host_connection_id"])
                require(c)
                repo = _repo(db, c["repository_id"])
                self.selected[row["id"]] = _pin(row, c, repo)
                pending.append(_item(row, c, repo))
        return dict(pending=pending, repositories=[], next_repository_cursor=None,
                    next_pending_cursor=pending[-1]["id"] if len(pending) == self.worker.PAGE_SIZE else None)

    def _inspect(self, command, cid, rid, delivery=None):
        with self._transaction(rid) as db:
            c = connection(db, cid)
            require(c and c["repository_id"] == rid)
            repo = _repo(db, rid)
            self._mirror(repo)
            state = read(db, c, ["sync_binding", str(cid), str(rid)])
            require(state["status"] == "ready")
            ref = state["checkpoint_ref"]
            if command == "inspect":
                cursor = db.execute("SELECT max(id) FROM git_host_deliveries WHERE git_host_connection_id=?",
                                    (cid,)).fetchone()[0]
                return dict(connection_id=cid, repository_id=rid, provider=c["provider"], identity=c["identity"],
                            checkpoint_ref=ref, checkpoint_sha=state["checkpoint_sha"],
                            delivery_cursor=cursor, work_present=state["work_present"])
            if command == "next":
                if ref is None:
                    return {"status": "empty"}
                row = db.execute(f"""SELECT * FROM git_host_deliveries WHERE git_host_connection_id=?
                    AND ref=? AND {DUE} ORDER BY id LIMIT 1""", (cid, ref, stamp())).fetchone()
                if not row:
                    return {"status": "empty"}
            else:
                row = db.execute(f"""SELECT * FROM git_host_deliveries WHERE git_host_connection_id=?
                    AND id=? AND {DUE}""", (cid, delivery, stamp())).fetchone()
                require(row)
            self.selected = {row["id"]: _pin(row, c, repo)}
            target = _item(row, c, repo)
            target.update(status="ready", delivery_id=target.pop("id"), identity=c["identity"],
                          observed_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), authoritative=False)
            if command == "next":
                target["already_imported"] = _exists(db, rid, row["after_sha"])
            return target

    def _write(self, command, delivery, value, deadline, locked):
        with self._open() as db:
            row = db.execute("SELECT * FROM git_host_deliveries WHERE id=?", (delivery,)).fetchone()
            if not row:
                return {"status": "skipped"}
            cid = row["git_host_connection_id"]
            c = connection(db, cid)
            if not c:
                return {"status": "skipped"}
            rid = c["repository_id"]
            repo = _repo(db, rid)
            pin = _pin(row, c, repo)
            if command != "retry":
                require(self.selected.get(delivery) == pin)
            if row["sync_status"] == "completed" and command != "retry":
                return {"status": "completed"}
            if row["sync_status"] != ("failed" if command == "retry" else "pending"):
                return {"status": "skipped"}

        importing = command == "import"
        if importing:
            require(locked)
            if (repo["git_host_checkpoint_sha"] or "-") != value or repo["git_host_checkpoint_ref"] not in (None, row["ref"]):
                return {"status": "skipped"}
            path = self._mirror(repo, locked)
            revisions = history(self.worker, path, row["after_sha"], repo["git_host_checkpoint_sha"], deadline)
            # A mirror update outside the operator lock must not commit a stale selection.
            self.worker.LocalGit().verify_push(
                path, row["ref"], row["after_sha"], repo["git_host_checkpoint_ref"],
                repo["git_host_checkpoint_sha"], row["before_sha"], deadline=deadline)
        operation = WriteOperation.IMPORT_GIT_PUSH if importing else WriteOperation.UPDATE_GIT_PUSH
        with self._transaction(rid, operation) as db:
            current = db.execute("SELECT * FROM git_host_deliveries WHERE id=?", (delivery,)).fetchone()
            require(current and current["git_host_connection_id"] == cid and connection(db, cid) == c)
            live = _repo(db, rid)
            require(_pin(current, c, live) == pin and current["sync_status"] == row["sync_status"])
            if command == "retry":
                db.execute("""UPDATE git_host_deliveries SET sync_status='pending',attempt_count=0,
                    next_retry_at=NULL,last_error_code=NULL WHERE id=?""", (delivery,))
                return {"status": "pending"}
            if command == "fail":
                return _fail(db, current, value)
            self._mirror(live, locked)
            if command == "satisfy":
                if not _exists(db, rid, current["after_sha"]):
                    return {"status": "pending"}
            else:
                checkpoint = read(db, c, ["sync_binding", str(cid), str(rid)])
                require(checkpoint["status"] == "ready")
                if ((checkpoint["checkpoint_sha"] or "-") != value
                        or checkpoint["checkpoint_ref"] not in (None, current["ref"])):
                    return {"status": "skipped"}
                save(db, live, revisions, current["ref"], current["after_sha"])
                require(_exists(db, rid, current["after_sha"]))
                self._mirror(live, locked)
            self.worker._remaining_timeout(deadline, 180)
            return _finish(db, delivery)

    def call(self, command, args, deadline, locked):
        try:
            deadline = time.monotonic() + self.worker._remaining_timeout(deadline, 180)
            _directory(self.locks)
            if command == "list":
                return self._page(args[0])
            if command == "reconcile":
                return {"status": "skipped"}
            if command in ("inspect", "next", "target"):
                return self._inspect(command, *args)
            if command in ("fail", "retry", "import", "satisfy"):
                return self._write(command, args[0], args[1] if len(args) > 1 else None, deadline, locked)
            raise self.worker.SyncError("bridge_failed")
        except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError, LookupError) as exc:
            raise self.worker.SyncError("bridge_failed") from exc
