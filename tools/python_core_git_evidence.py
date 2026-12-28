# SPDX-License-Identifier: GPL-2.0-or-later
"""Read the signed event journal and historical provider snapshots in one authorized transaction."""

import hashlib
import re
from datetime import timedelta

from python_catalog import _boolean
from python_core_auth import _utc
from python_core_project_tree import permitted
from python_git_host_connections_index_shadow import PROVIDERS, PUBLIC_ID
from python_trackers_route import _id

STATES = {"open", "closed", "merged"}
ERROR_CODES = {"snapshot_failed", "timeout", "binding_mismatch", "lock_unavailable", "bridge_failed"}
DIGEST = re.compile("[a-f0-9]{64}")
CONNECTION_FIELDS = """id,project_id,repository_id,provider,provider_instance,external_repository_id,
                       active,sync_enabled,public_id"""


class Refused(Exception):
    def __init__(self, status, code=None):
        super().__init__(status)
        self.status = status
        self.code = code


def iso(value, precision="microseconds"):
    return _utc(value).isoformat(timespec=precision).replace("+00:00", "Z")


def manager(db, caller, project, *, checking=False):
    row = db.execute("""SELECT id,status,EXISTS(SELECT 1 FROM enabled_modules
        WHERE project_id=projects.id AND name='repository') FROM projects WHERE identifier=?""", (project,)).fetchone()
    if not row or checking and row[1] != 1:
        raise Refused(404)
    pid = _id(row[0])
    if row[1] != 1 or not row[2] or not permitted(db, caller, pid, "manage_repository"):
        raise Refused(403)
    return pid


def connections(db, pid, project):
    rows = db.execute(f"SELECT {CONNECTION_FIELDS} FROM git_host_connections WHERE project_id=? ORDER BY id", (pid,))
    for c in rows:
        yield connection_payload(c, project)


def connection_payload(c, project):
    public = c["public_id"]
    if c["provider"] not in PROVIDERS or not isinstance(public, str) or not PUBLIC_ID.fullmatch(public):
        raise ValueError("Invalid connection")
    item = {"id": _id(c["id"]), "provider": c["provider"], "active": _boolean(c["active"]),
            "sync_enabled": _boolean(c["sync_enabled"]), "public_id": public,
            "repository_id": _id(c["repository_id"]) if c["repository_id"] is not None else None,
            "delivery_path": f"/projects/{project}/git_host_connections/{public}/deliveries"}
    for key, limit in (("external_repository_id", 64), ("provider_instance", 255)):
        value = c[key]
        if value is not None and (not isinstance(value, str) or len(value) > limit):
            raise ValueError("Invalid provider field")
        item[key] = value
    return item


def connection(db, pid, cid):
    return db.execute(f"SELECT {CONNECTION_FIELDS} FROM git_host_connections WHERE project_id=? AND id=?",
                      (pid, cid)).fetchone()


def binding(db, c):
    """Match DbIdentity's typed wire encoding and the Rails reference-only repository rule."""
    if c["repository_id"] is None or c["provider"] not in PROVIDERS:
        return None, False
    wire = bytearray(b"redmine-git-host-db-identity-v1\0")
    for field in ("id", "project_id", "repository_id"):
        raw = str(_id(c[field])).encode()
        wire.extend(b"I%d:" % len(raw) + raw)
    for field in ("provider", "provider_instance", "external_repository_id"):
        value = c[field]
        if value is None:
            wire.extend(b"N")
        elif isinstance(value, str) and value.isascii():
            wire.extend(b"S%d:" % len(value) + value.encode())
        else:
            return None, False
    bound = _boolean(c["active"]) and _boolean(c["sync_enabled"]) and db.execute("""
        SELECT 1 FROM repositories r WHERE id=? AND project_id=? AND type='Repository::Git'
        AND git_host_reference_only=TRUE AND (SELECT count(*) FROM git_host_connections
        WHERE repository_id=r.id AND active=TRUE AND sync_enabled=TRUE)=1""",
        (c["repository_id"], c["project_id"])).fetchone() is not None
    return hashlib.sha256(wire).hexdigest(), bound


def _event(row):
    if row["state"] not in STATES or row["action"] not in {"opened", "updated", "merged", "closed"}:
        raise ValueError("Invalid event")
    for name, limit in (("title", 255), ("url", 2048)):
        if not isinstance(row[name], str) or not 1 <= len(row[name]) <= limit:
            raise ValueError("Invalid event text")
    return {name: row[name] for name in ("state", "title", "url")}


def events(db, cid):
    rows = db.execute("""
        SELECT e.id,e.number,e.state,e.title,e.url,e.action,e.event_at,
               r.id AS refresh_id,r.status,r.attempt_count,r.next_retry_at,r.processed_at,r.last_error_code
        FROM git_host_change_request_events e LEFT JOIN git_host_change_request_refresh_requests r
        ON r.git_host_connection_id=e.git_host_connection_id AND r.git_host_change_request_event_id=e.id
        WHERE e.git_host_connection_id=? ORDER BY e.id DESC LIMIT 100""", (cid,))
    result = []
    for row in rows:
        refresh = None
        if row["refresh_id"] is not None:
            attempts = row["attempt_count"]
            if (row["status"] not in {"pending", "completed", "failed"}
                    or type(attempts) is not int or not 0 <= attempts <= 4
                    or row["last_error_code"] is not None and row["last_error_code"] not in ERROR_CODES):
                raise ValueError("Invalid refresh state")
            refresh = {k: row[k] for k in ("status", "attempt_count", "last_error_code")}
            for key in ("next_retry_at", "processed_at"):
                refresh[key] = iso(row[key], "seconds") if row[key] is not None else None
        result.append(dict(_event(row), id=_id(row["id"]), number=_id(row["number"]), action=row["action"],
                           event_at=iso(row["event_at"], "seconds"), refresh=refresh))
    return result


def observation(db, cid, number):
    rows = db.execute("""
        SELECT id,state,title,url,action,event_at,latest_signal_at FROM git_host_change_request_events
        WHERE git_host_connection_id=? AND number=? AND event_at=(
            SELECT max(event_at) FROM git_host_change_request_events WHERE git_host_connection_id=? AND number=?
        ) ORDER BY id DESC LIMIT 101""", (cid, number, cid, number)).fetchall()
    if not rows:
        raise Refused(404)
    data = dict(number=number, authoritative=False, source="signed_event_journal", event_at=iso(rows[0]["event_at"]))
    if len(rows) > 100:
        data["status"] = "indeterminate"
    elif any(_event(r) != _event(rows[0]) for r in rows):
        data["status"] = "conflict"
    else:
        data.update(_event(rows[0]), status="observed")
    return data, [tuple(r) for r in rows]


def snapshot(db, cid, number):
    """Never substitute an older result when the newest run is missing or has an ambiguous owner."""
    unknown = db.execute("""SELECT 1 FROM git_host_change_request_provider_snapshots
                            WHERE git_host_connection_id IS NULL AND number=? LIMIT 1""", (number,)).fetchone()
    if unknown:
        return "unknown", None
    row = db.execute("""
        SELECT s.id,s.provider_snapshot_run_id,s.provider_state,s.journal_status,s.journal_state,s.journal_event_at,
               s.comparison,s.fetched_at,r.repository_id,r.db_identity_sha256,r.binding_sha256,r.recorded_at,
               r.git_host_connection_id AS owner
        FROM git_host_change_request_provider_snapshots s LEFT JOIN git_host_change_request_provider_snapshot_runs r
          ON s.provider_snapshot_run_id=r.id
        WHERE s.git_host_connection_id=? AND s.number=? ORDER BY s.fetched_at DESC,s.provider_snapshot_run_id DESC
        LIMIT 1""", (cid, number)).fetchone()
    if not row:
        return "absent", None
    return ("identified" if row["owner"] == cid else "unidentified"), dict(row)


def signals(db, cid, number):
    row = db.execute("""
        SELECT count(*),count(latest_signal_at),max(latest_signal_at) FROM git_host_change_request_events
        WHERE git_host_connection_id=? AND number=?""", (cid, number)).fetchone()
    return row[0] != row[1], _utc(row[2]) if row[2] is not None else None


def fresh(now, fetched):
    return now - timedelta(seconds=600) <= fetched <= now + timedelta(seconds=30)


def matches(row, c, digest):
    return (row and row["owner"] == c["id"] and row["repository_id"] == c["repository_id"]
            and digest and row["db_identity_sha256"] == digest)


def _valid(row, c, digest):
    if not (matches(row, c, digest) and row["recorded_at"] and row["fetched_at"] and row["journal_event_at"]
            and row["provider_state"] in STATES and isinstance(row["binding_sha256"], str)
            and DIGEST.fullmatch(row["binding_sha256"])):
        return False
    if row["journal_status"] == "observed" and row["journal_state"] in STATES:
        return row["comparison"] == ("same" if row["provider_state"] == row["journal_state"] else "different")
    return (row["journal_status"] in ("conflict", "indeterminate") and row["journal_state"] is None
            and row["comparison"] == "indeterminate")


def evidence(db, c, number, now):
    digest, bound = binding(db, c)
    if not bound:
        raise Refused(404)
    journal, peers = observation(db, c["id"], number)
    missing, latest = signals(db, c["id"], number)
    kind, row = snapshot(db, c["id"], number)
    data = dict(version=1, number=number, journal_status=journal["status"], journal_state=journal.get("state"),
                journal_event_at=journal["event_at"], provider_state=None, provider_fetched_at=None, comparison=None,
                checked_at=None, binding_scope="historical_db_identity_only", operator_config_verified=False,
                authoritative=False)
    if journal["status"] != "observed":
        status = "indeterminate"
    elif missing or kind == "unknown":
        status = "unavailable"
    elif kind == "absent":
        status = "not_polled"
    elif not _valid(row, c, digest):
        status = "unavailable"
    elif (row["journal_status"], row["journal_state"], iso(row["journal_event_at"])) != (
            journal["status"], journal["state"], journal["event_at"]):
        raise Refused(409)
    else:
        fetched = _utc(row["fetched_at"])
        data["checked_at"] = iso(row["recorded_at"])
        if latest > fetched:
            status = "needs_refresh"
        elif not fresh(now, fetched):
            status = "stale"
        else:
            status = "possible_missed_transition" if row["comparison"] == "different" else "observed_match"
            data.update(provider_state=row["provider_state"], provider_fetched_at=iso(row["fetched_at"]),
                        comparison=row["comparison"])
    data["evidence_status"] = status
    return data, (digest, peers, missing, latest, kind, row)
