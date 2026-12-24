# SPDX-License-Identifier: GPL-2.0-or-later
"""Read the signed journal and atomically persist one provider comparison page."""

import re

from python_catalog import _boolean
from python_core_auth import _utc
from python_core_git_evidence import iso
from python_core_git_worker_common import MAX_STORED, compare, fresh, latest, metadata, observed, require, stamp
from tools import git_host_change_request_snapshot as pages


def _known(db, cid, cursor):
    numbers = [r[0] for r in db.execute("""SELECT DISTINCT number FROM git_host_change_request_events
        WHERE git_host_connection_id=? AND number>? ORDER BY number LIMIT 11""", (cid, cursor))]
    return numbers[:10], len(numbers) > 10


def read(db, c, args):
    action = args[0]
    cid = c["id"]
    data = dict(status="ready", connection_id=cid, project_id=c["project_id"], provider=c["provider"],
                provider_instance=c["provider_instance"], external_repository_id=c["external_repository_id"])
    if action == "binding":
        return data
    if action == "sync_binding":
        rid = int(args[2])
        if c["repository_id"] != rid:
            return {"status": "unavailable"}
        ref, sha = db.execute("""SELECT git_host_checkpoint_ref,git_host_checkpoint_sha
            FROM repositories WHERE id=?""", (rid,)).fetchone()
        if ref is None and sha is None:
            if db.execute("SELECT 1 FROM changesets WHERE repository_id=? LIMIT 1", (rid,)).fetchone():
                return {"status": "unavailable"}
        elif not (re.fullmatch(r"refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]{0,200}", ref or "")
                  and re.fullmatch("[0-9a-f]{40}", sha or "") and sha != "0" * 40
                  and db.execute("SELECT 1 FROM changesets WHERE repository_id=? AND scmid=? LIMIT 1",
                                 (rid, sha)).fetchone()):
            return {"status": "unavailable"}
        work = db.execute("""SELECT 1 FROM git_host_deliveries WHERE git_host_connection_id=?
            AND sync_status IN ('pending','failed') LIMIT 1""", (cid,)).fetchone()
        return dict(data, repository_id=rid, checkpoint_ref=ref, checkpoint_sha=sha,
                    binding_sha256=c["identity"], work_present=bool(work))
    if action == "observed":
        numbers = [] if args[2] == "-" else [int(i) for i in args[2].split(",")]
        if len(set(numbers)) != len(numbers):
            return {"status": "unavailable"}
        return dict(data, observed_numbers=observed(db, cid, numbers))
    if action == "known_page":
        cursor = int(args[2])
        numbers, more = _known(db, cid, cursor)
        observations = []
        for number in numbers:
            event = latest(db, cid, number)
            observations.append(dict(number=number, status=event["status"], state=event.get("state"),
                                     event_at=event["event_at"]))
        return dict(data, after_number=cursor, numbers=numbers, has_more=more, observations=observations)
    number = int(args[1])
    return dict(data, number=number, observation=latest(db, cid, number))


def _parse(value, cursor):
    rows = []
    for entry in value.split(",") if value else ():
        match = re.fullmatch(r"([1-9][0-9]{0,18}):(open|closed|merged):([0-9]{8}T[0-9]{6}Z)", entry)
        require(match and len(rows) < 10)
        number, state, fetched = match.groups()
        require(cursor < int(number) < 2**63)
        cursor = int(number)
        fresh(fetched)
        rows.append((cursor, state, fetched))
    return rows


def _save(db, c, run_id, digest, cursor, more, rows, page_digest):
    cid = c["id"]
    require(_known(db, cid, cursor) == ([r[0] for r in rows], more))
    require(db.execute("""SELECT count(*) FROM git_host_change_request_provider_snapshot_runs
        WHERE git_host_connection_id=?""", (cid,)).fetchone()[0] < MAX_STORED)
    require(db.execute("""SELECT count(*) FROM git_host_change_request_provider_snapshots s
        JOIN git_host_change_request_provider_snapshot_runs r ON r.id=s.provider_snapshot_run_id
        WHERE r.git_host_connection_id=?""", (cid,)).fetchone()[0] + len(rows) <= MAX_STORED)
    rid = db.execute("""INSERT INTO git_host_change_request_provider_snapshot_runs
        (git_host_connection_id,repository_id,run_id,binding_sha256,db_identity_sha256,after_number,
         has_more,item_count,page_sha256,recorded_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (cid, c["repository_id"], run_id, digest, c["identity"], cursor, more, len(rows), page_digest, stamp())).lastrowid
    for number, state, fetched in rows:
        journal = compare(latest(db, cid, number), state)
        require(journal[0] != "missing")
        db.execute("""INSERT INTO git_host_change_request_provider_snapshots
            (git_host_connection_id,provider_snapshot_run_id,number,provider_state,fetched_at,journal_status,
             journal_state,journal_event_at,comparison) VALUES(?,?,?,?,?,?,?,?,?)""",
            (cid, rid, number, state, stamp(_utc(fetched)), *journal))


def snapshot(db, c, args):
    action, cid, run_id = args[:3]
    b = metadata(c, args[3:9])
    digest = pages.binding_sha256(b)
    require(digest == args[9 if action == "lookup" else 11])
    query = """SELECT * FROM git_host_change_request_provider_snapshot_runs
        WHERE git_host_connection_id=? AND run_id=?"""
    run = db.execute(query, (int(cid), run_id)).fetchone()
    replayed = bool(run)
    if action == "persist":
        cursor, more = int(args[9]), args[10] == "1"
        rows = _parse(args[12], cursor)
        require((not more or len(rows) == 10) and pages.page_sha256(b, run_id, cursor, more, rows) == args[13])
        if not run:
            _save(db, c, run_id, digest, cursor, more, rows, args[13])
            run = db.execute(query, (int(cid), run_id)).fetchone()
        require(run["page_sha256"] == args[13])
    elif not run:
        return {"status": "missing"}

    require(run["repository_id"] == c["repository_id"] and run["binding_sha256"] == digest
            and run["db_identity_sha256"] == c["identity"])
    saved = db.execute("""SELECT * FROM git_host_change_request_provider_snapshots
        WHERE provider_snapshot_run_id=? ORDER BY number LIMIT 11""", (run["id"],)).fetchall()
    require(len(saved) == run["item_count"] <= 10 and all(s["git_host_connection_id"] == c["id"] for s in saved))
    rows = [(r["number"], r["provider_state"], _utc(r["fetched_at"]).strftime("%Y%m%dT%H%M%SZ")) for r in saved]
    cursor, more = run["after_number"], _boolean(run["has_more"])
    require(pages.page_sha256(b, run_id, cursor, more, rows) == run["page_sha256"])
    items = [dict(number=r["number"], provider_state=r["provider_state"], journal_status=r["journal_status"],
                  journal_state=r["journal_state"], journal_event_at=iso(r["journal_event_at"]),
                  comparison=r["comparison"]) for r in saved]
    receipt = dict(connection_id=c["id"], run_id=run_id, coverage="journal_known_page", after_number=cursor,
                   has_more=more, next_after_number=items[-1]["number"] if more else None,
                   checked_at=iso(run["recorded_at"]), count=len(items), requests=items,
                   possible_missed_state_transition_numbers=[r["number"] for r in items if r["comparison"] == "different"],
                   authoritative=False, persisted=True, replayed=replayed)
    result = dict(status="ready", binding_sha256=digest, receipt=receipt)
    pages._checked_receipt(result, b, run_id, cursor, replayed)
    return result
