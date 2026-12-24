# SPDX-License-Identifier: GPL-2.0-or-later
"""Advance the Rails-compatible change request refresh queue."""

from datetime import UTC, datetime, timedelta

from python_core_auth import _utc
from python_core_git_evidence import ERROR_CODES
from python_core_git_worker_common import require, stamp
from tools.git_host_change_request_snapshot import RUN_ID

RETRY_MINUTES = (5, 15, 60)
MAX_ATTEMPTS = len(RETRY_MINUTES) + 1


def _request(db, c, request_id):
    row = db.execute("""SELECT q.*, d.received_at FROM git_host_change_request_refresh_requests q
        JOIN git_host_change_request_events e ON e.id=q.git_host_change_request_event_id
        JOIN git_host_deliveries d ON d.id=e.git_host_delivery_id
        WHERE q.id=? AND q.git_host_connection_id=? AND e.git_host_connection_id=q.git_host_connection_id
        AND d.git_host_connection_id=q.git_host_connection_id AND e.number=q.number""",
        (request_id, c["id"])).fetchone()
    require(row and row["db_identity_sha256"] == c["identity"] and RUN_ID.fullmatch(row["run_id"])
            and 0 < row["number"] < 2**63 and 0 <= row["attempt_count"] <= MAX_ATTEMPTS
            and row["status"] in ("pending", "failed", "completed"))
    return row


def _complete(db, c, row):
    run = db.execute("""SELECT * FROM git_host_change_request_provider_snapshot_runs
        WHERE git_host_connection_id=? AND run_id=?""",
        (c["id"], row["run_id"])).fetchone()
    require(run and run["repository_id"] == c["repository_id"] and run["db_identity_sha256"] == c["identity"]
            and run["after_number"] == row["number"] - 1 and 1 <= run["item_count"] <= 10
            and _utc(run["recorded_at"]) >= _utc(row["received_at"]))
    items = db.execute("""SELECT number,git_host_connection_id FROM git_host_change_request_provider_snapshots
        WHERE provider_snapshot_run_id=? ORDER BY number LIMIT 11""", (run["id"],)).fetchall()
    require(len(items) == run["item_count"] and items[0]["number"] == row["number"]
            and all(item["git_host_connection_id"] == c["id"] for item in items))
    if row["status"] != "completed":
        db.execute("""UPDATE git_host_change_request_refresh_requests SET status='completed',
            processed_at=?, next_retry_at=NULL, last_error_code=NULL WHERE id=?""", (stamp(), row["id"]))
    return {"status": "completed"}


def _fail(db, row, code):
    if row["status"] != "pending":
        return {"status": row["status"]}
    attempts = row["attempt_count"] + 1
    require(attempts <= MAX_ATTEMPTS and code in ERROR_CODES)
    terminal = attempts == MAX_ATTEMPTS
    now = datetime.now(UTC)
    status = "failed" if terminal else "pending"
    retry = None if terminal else stamp(now + timedelta(minutes=RETRY_MINUTES[attempts - 1]))
    db.execute("""UPDATE git_host_change_request_refresh_requests SET status=?, attempt_count=?,
        next_retry_at=?, last_error_code=?, processed_at=? WHERE id=?""",
        (status, attempts, retry, code, stamp(now) if terminal else None, row["id"]))
    return {"status": status}


def _operator(db, c, row, args):
    require(args[-4:] == [str(c["project_id"]), c["provider"], c["provider_instance"], c["external_repository_id"]])
    retry = args[0] == "retry_failed"
    if retry:
        expected, replacement = args[3:5]
        require(expected != replacement)
        if (row["operator_retry_count"] == 1 and row["previous_run_id"] == expected
                and row["run_id"] == replacement):
            require(row["operator_retried_at"] and row["previous_error_code"] in ERROR_CODES)
            return dict(status=row["status"], replayed=True, authoritative=False)
    require(row["status"] == "failed" and row["attempt_count"] == MAX_ATTEMPTS
            and row["operator_retry_count"] == 0 and row["processed_at"] and row["last_error_code"] in ERROR_CODES
            and all(row[k] is None for k in ("previous_run_id", "previous_error_code", "operator_retried_at",
                                             "next_retry_at")))
    if not retry:
        return dict(status="failed", connection_id=c["id"], request_id=row["id"], run_id=row["run_id"],
                    authoritative=False)
    require(row["run_id"] == expected)
    require(not db.execute("""SELECT 1 FROM git_host_change_request_refresh_requests
        WHERE git_host_connection_id=? AND (run_id=? OR previous_run_id=?)
        UNION ALL SELECT 1 FROM git_host_change_request_provider_snapshot_runs
        WHERE git_host_connection_id=? AND run_id=? LIMIT 1""",
        (c["id"], replacement, replacement, c["id"], replacement)).fetchone())
    changed = db.execute("""UPDATE git_host_change_request_refresh_requests SET status='pending', attempt_count=0,
        operator_retry_count=1, previous_run_id=run_id, previous_error_code=last_error_code, operator_retried_at=?,
        run_id=?, next_retry_at=NULL, processed_at=NULL, last_error_code=NULL
        WHERE id=? AND run_id=? AND status='failed' AND operator_retry_count=0""",
        (stamp(), replacement, row["id"], expected))
    require(changed.rowcount == 1)
    return dict(status="pending", replayed=False, authoritative=False)


def refresh(db, c, args):
    action = args[0]
    if action == "next":
        item = db.execute("""SELECT id FROM git_host_change_request_refresh_requests
            WHERE git_host_connection_id=? AND status='pending' AND (next_retry_at IS NULL OR next_retry_at<=?)
            ORDER BY id LIMIT 1""", (c["id"], stamp())).fetchone()
        if not item:
            return {"status": "idle"}
        row = _request(db, c, item[0])
        return dict(status="ready", connection_id=c["id"], repository_id=c["repository_id"], request_id=row["id"],
                    event_id=row["git_host_change_request_event_id"], number=row["number"], run_id=row["run_id"],
                    db_identity_sha256=c["identity"])
    row = _request(db, c, int(args[2]))
    if action in ("inspect_failed", "retry_failed"):
        return _operator(db, c, row, args)
    require(row["run_id"] == args[3])
    if action == "complete":
        return _complete(db, c, row)
    require(action == "fail")
    return _fail(db, row, args[4])
