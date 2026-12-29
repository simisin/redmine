# SPDX-License-Identifier: GPL-2.0-or-later
"""Explicit, versioned issue links to Git host change requests."""

import hashlib
import json
import os
import re
import stat
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from python_catalog import WriteOperation, _boolean
from python_core_auth import _utc, authenticated_snapshot
from python_core_git_evidence import (
    STATES, Refused, binding, connection, fresh, iso, matches, signals, snapshot,
)
from python_core_issues import project_access
from python_trackers_route import _id

MAX_LINKS = 20
MAX_ID = 2**63 - 1
UUID = re.compile("[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
RECOVERY = Path("/etc/redmine/git-host-recovery/verification.json")


def issue_access(db, caller, project, iid):
    row = db.execute("""SELECT id FROM projects WHERE identifier=? AND status=1 AND EXISTS
        (SELECT 1 FROM enabled_modules WHERE project_id=projects.id AND name='repository')""", (project,)).fetchone()
    if not row:
        raise Refused(404)
    pid = _id(row[0])
    access = project_access(db, caller=caller, project_id=pid)
    if pid not in access.trackers:
        raise Refused(404)
    clause, args = access.visible()
    if not db.execute("SELECT 1 FROM issues i WHERE i.project_id=? AND i.id=? AND " + clause,
                      (pid, iid, *args)).fetchone():
        raise Refused(404)
    if not access.permits(pid, "view_changesets"):
        raise Refused(403)
    return pid, access.permits(pid, "manage_issue_relations")


def _project_link(db, item, c, digest, now):
    number = item["number"]
    item.update(provider=c["provider"], last_provider_state=None, fetched_at=None, comparison=None,
                observation_status="unavailable")
    kind, row = snapshot(db, c["id"], number)
    if kind != "identified" or not matches(row, c, digest):
        return kind, row
    if row["provider_state"] not in STATES or row["comparison"] not in {"same", "different", "indeterminate"}:
        raise Refused(409, "refresh_required")
    missing, latest = signals(db, c["id"], number)
    fetched = _utc(row["fetched_at"])
    item.update(last_provider_state=row["provider_state"], fetched_at=iso(row["fetched_at"]),
                comparison=row["comparison"])
    if row["journal_status"] != "observed":
        status = "indeterminate"
    elif missing or (latest and latest > fetched) or row["comparison"] == "different":
        status = "needs_refresh"
    else:
        status = "recent" if fresh(now, fetched) else "stale"
    item["observation_status"] = status
    return kind, row, missing, latest


def list_links(db, caller, project, iid, now):
    pid, correction = issue_access(db, caller, project, iid)
    rows = db.execute("""SELECT id,git_host_connection_id,number,version,active,db_identity_sha256
        FROM git_host_change_request_issue_links WHERE project_id=? AND issue_id=?
        ORDER BY git_host_connection_id,number,id LIMIT ?""", (pid, iid, MAX_LINKS + 1)).fetchall()
    if len(rows) > MAX_LINKS:
        raise Refused(409, "refresh_required")
    items, checks = [], []
    for link in rows:
        cid = _id(link["git_host_connection_id"])
        c = connection(db, pid, cid)
        if not c:
            raise Refused(409, "refresh_required")
        digest, bound = binding(db, c)
        item = dict(connection_id=cid, number=_id(link["number"]), version=_id(link["version"]),
                    active=_boolean(link["active"]), authoritative=False)
        state = None
        if item["active"] and bound and digest == link["db_identity_sha256"]:
            state = _project_link(db, item, c, digest, now)
            items.append(item)
        elif correction:
            items.append(dict(item, correction_required=True))
        checks.append((tuple(link), tuple(c), digest, bound, state))
    return dict(links=items, authoritative=False), (pid, correction, checks)


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate field")
    return dict(pairs)


def _parse(body):
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(data, dict) or data.keys() != {
                "active", "command_id", "connection_id", "expected_version", "number"}:
            raise ValueError
    except (ValueError, RecursionError) as error:
        raise Refused(400) from error
    if (any(type(data[k]) is not int or not 1 <= data[k] <= MAX_ID for k in ("connection_id", "number"))
            or type(data["expected_version"]) is not int or not 0 <= data["expected_version"] <= MAX_ID
            or type(data["active"]) is not bool or not isinstance(data["command_id"], str)
            or not UUID.fullmatch(data["command_id"])):
        raise Refused(400, "invalid_request")
    return data


def _directory(path):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("Noncanonical repository lock directory")
    try:
        RECOVERY.lstat()
    except FileNotFoundError:
        pinned = False
    else:
        from tools import git_host_recovery_common as recovery
        try:
            directory = recovery.pinned_lock_directory()
        except recovery.SyncError as error:
            raise ValueError("Invalid recovery lock configuration") from error
        if str(path) != directory:
            raise ValueError("Repository lock directory does not match the verifier")
        pinned = True
    parent, directory = path.parent.lstat(), path.lstat()
    parent_owned = parent.st_uid == os.geteuid()
    if (pinned and parent_owned) or (not pinned and not parent_owned):
        raise ValueError("Unexpected repository lock parent owner")
    if (parent.st_mode & 0o022 or not stat.S_ISDIR(directory.st_mode)
            or directory.st_uid != os.geteuid() or stat.S_IMODE(directory.st_mode) != 0o700):
        raise ValueError("Unsafe repository lock directory")
    return directory


@contextmanager
def _lock(path, rid, *, wait_timeout=0.5):
    """Match the Rails lock file and permissions, with a bounded wait."""
    import fcntl

    directory = _directory(path)
    root = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if not os.path.samestat(directory, os.fstat(root)):
            raise ValueError("Changed lock directory")
        name = f"repo-{_id(rid)}.lock"
        fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=root)
        try:
            deadline = time.monotonic() + wait_timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
            def check_lock():
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                        or stat.S_IMODE(info.st_mode) != 0o600 or not os.path.samestat(directory, _directory(path))
                        or not os.path.samestat(info, (path / name).lstat())):
                    raise ValueError("Unsafe repository lock")

            check_lock()
            yield check_lock
        finally:
            os.close(fd)
    finally:
        os.close(root)


def _writer(db, caller, project, iid):
    pid, correction = issue_access(db, caller, project, iid)
    if not correction:
        raise Refused(403)
    return pid


def _target(db, pid, cid):
    c = connection(db, pid, cid)
    if not c or not db.execute("SELECT 1 FROM repositories WHERE id=? AND project_id=? AND type='Repository::Git'",
                               (c["repository_id"], pid)).fetchone():
        raise Refused(404, "not_found")
    return c


def git_snapshot(database, credential, session, operation=None):
    if session is not None:
        if credential is not None:
            raise Refused(403)
        return session.snapshot(database, operation)
    return authenticated_snapshot(database, credential, operation=operation, record_usage=operation is not None)


def command(database, credential, project, iid, body, lock_directory, *, session=None):
    with git_snapshot(database, credential, session) as (db, caller):
        pid = _writer(db, caller, project, iid)
        data = _parse(body)
        candidate = _target(db, pid, data["connection_id"])
        rid, uid = _id(candidate["repository_id"]), caller.uid
    with _lock(lock_directory, rid) as check_lock:
        with git_snapshot(database, credential, session, WriteOperation.LINK_GIT_REQUEST) as (db, caller):
            c = _target(db, _writer(db, caller, project, iid), data["connection_id"])
            if (pid, rid, uid) != (c["project_id"], c["repository_id"], caller.uid):
                raise Refused(409, "refresh_required")
            receipt = _apply(db, c, iid, uid, data)
            check_lock()
            return receipt


def _eligible(db, c, number, digest, now):
    kind, row = snapshot(db, c["id"], number)
    missing, latest = signals(db, c["id"], number)
    if (kind != "identified" or not matches(row, c, digest) or row["journal_status"] != "observed"
            or missing or latest is None):
        raise Refused(409, "snapshot_required")
    fetched = _utc(row["fetched_at"])
    if latest > fetched or not fresh(now, fetched):
        raise Refused(409, "snapshot_required")


def _apply(db, c, iid, uid, data):
    pid, cid, number = c["project_id"], c["id"], data["number"]
    active, expected, key = data["active"], data["expected_version"], data["command_id"]
    values = [pid, iid, uid, cid, number, active, expected, key]
    wire = json.dumps(["redmine-git-host-issue-link-command-v1", values], separators=(",", ":"))
    payload = hashlib.sha256(wire.encode()).hexdigest()
    digest, bound = binding(db, c)
    link = db.execute("""SELECT id,project_id,version,active,last_move_version,db_identity_sha256
        FROM git_host_change_request_issue_links WHERE git_host_connection_id=? AND number=? AND issue_id=?""",
                      (cid, number, iid)).fetchone()
    if link and link["project_id"] != pid:
        raise Refused(409, "refresh_required")
    previous = db.execute("""SELECT actor_id,git_host_connection_id,payload_sha256,
        git_host_change_request_issue_link_id,result_active,result_version
        FROM git_host_change_request_issue_link_commands WHERE project_id=? AND command_id=?""", (pid, key)).fetchone()
    if previous:
        if (not link or tuple(previous[:4]) != (uid, cid, payload, link["id"])
                or _boolean(previous["result_active"]) != active):
            raise Refused(409, "command_conflict")
        version = _id(previous["result_version"])
        if (version > _id(link["version"]) or type(link["last_move_version"]) is not int
                or not 0 <= link["last_move_version"] <= link["version"]):
            raise Refused(409, "refresh_required")
        if active and (version <= link["last_move_version"] or not _boolean(c["active"])
                       or not digest or digest != link["db_identity_sha256"]):
            raise Refused(409, "refresh_required")
        return dict(active=active, version=version, replayed=True, authoritative=False)
    if db.execute("""SELECT count(*) FROM git_host_change_request_issue_link_commands
                     WHERE git_host_connection_id=?""", (cid,)).fetchone()[0] >= 100_000:
        raise Refused(409, "capacity_reached")
    version = _id(link["version"]) if link else 0
    if expected != version:
        raise Refused(409, "version_conflict")
    if active and (not bound or (link and link["active"] and digest != link["db_identity_sha256"])):
        raise Refused(409, "refresh_required")
    if not active and not link:
        raise Refused(409, "missing_link")
    now = datetime.now(UTC)
    stamp = now.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
    if not link or active != _boolean(link["active"]):
        if active:
            if not link and db.execute("""SELECT count(*) FROM git_host_change_request_issue_links
                    WHERE project_id=? AND issue_id=?""", (pid, iid)).fetchone()[0] >= MAX_LINKS:
                raise Refused(409, "capacity_reached")
            _eligible(db, c, number, digest, now)
        if version >= MAX_ID:
            raise Refused(409, "version_conflict")
        version += 1
        if link:
            db.execute("""UPDATE git_host_change_request_issue_links SET active=?,version=?,last_actor_id=?,
                db_identity_sha256=?,updated_at=? WHERE id=?""",
                       (active, version, uid, digest if active else link["db_identity_sha256"], stamp, link["id"]))
        else:
            link_id = db.execute("""INSERT INTO git_host_change_request_issue_links
                (project_id,git_host_connection_id,number,issue_id,active,version,db_identity_sha256,
                 last_actor_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                                 (pid, cid, number, iid, active, version, digest, uid, stamp, stamp)).lastrowid
    db.execute("""INSERT INTO git_host_change_request_issue_link_commands
        (project_id,git_host_connection_id,git_host_change_request_issue_link_id,command_id,actor_id,payload_sha256,
         result_active,result_version,recorded_at) VALUES(?,?,?,?,?,?,?,?,?)""",
               (pid, cid, link["id"] if link else link_id, key, uid, payload, active, version, stamp))
    return dict(active=active, version=version, replayed=False, authoritative=False)
