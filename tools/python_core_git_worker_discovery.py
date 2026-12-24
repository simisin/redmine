# SPDX-License-Identifier: GPL-2.0-or-later
"""Persist bounded provider discovery pages and observations of individual requests."""

import re

from python_catalog import _boolean
from python_core_git_evidence import STATES, iso
from python_core_git_worker_common import MAX_STORED, compare, fresh, latest, metadata, observed, require, stamp
from tools import git_host_change_request_discovered_state as states
from tools import git_host_change_request_discovery_snapshot as discovery

TWO = "bounded_two_provider_pages_only"


def _checked_time(value):
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value))
    return stamp(fresh(value))


def _digest(b, run_id, state, count, second, continuation, checked, rows):
    require(state in STATES and 0 <= count <= 10)
    if second is not None:
        require(state == "open" and (b.provider == "bitbucket" or count == 10)
                and 0 <= second <= 10 and re.fullmatch("[0-9a-f]{64}", continuation))
        return discovery.result_sha256_two(b, run_id, count, second, continuation, checked, rows)
    require(continuation is None)
    return discovery.result_sha256(b, run_id, state, count, checked, rows)


def _run(db, cid, run_id):
    return db.execute("""SELECT * FROM git_host_change_request_discovery_runs
        WHERE git_host_connection_id=? AND run_id=?""", (cid, run_id)).fetchone()


def _verified(db, c, b, run, replayed):
    require(run and run["repository_id"] == c["repository_id"] and run["db_identity_sha256"] == c["identity"]
            and run["operator_binding_sha256"] == discovery.binding_sha256(b))
    state, run_id = run["requested_state"], run["run_id"]
    count, second = run["provider_page_listed_count"], run["second_page_listed_count"]
    checked, continuation = iso(run["provider_checked_at"], "seconds"), run["second_page_request_sha256"]
    rows = [(r[0], r[1], _boolean(r[2])) for r in db.execute("""SELECT ordinal,number,journal_event_present
        FROM git_host_change_request_discovery_items WHERE discovery_run_id=? ORDER BY ordinal LIMIT 21""",
        (run["id"],))]
    require(len(rows) == run["item_count"] <= 20 and run["result_sha256"] ==
            _digest(b, run_id, state, count, second, continuation, checked, rows))
    receipt = dict(connection_id=c["id"], run_id=run_id, requested_state=state, coverage=run["coverage"],
                   provider_checked_at=checked, checked_at=iso(run["recorded_at"]), count=len(rows),
                   provider_page_listed_count=count, provider_page_full=_boolean(run["provider_page_full"]),
                   requests=[dict(ordinal=i, number=n, journal_event_present=p) for i, n, p in rows],
                   possible_missing_event_numbers=[n for _, n, p in rows if not p],
                   authoritative=False, persisted=True, replayed=replayed)
    if second is not None:
        receipt.update(second_page_listed_count=second, second_page_request_sha256=continuation)
    result = dict(status="ready", binding_sha256=run["operator_binding_sha256"], receipt=receipt)
    discovery._checked_receipt(result, b, run_id, state, replayed, pages=2 if second is not None else 1)
    return result


def _parse(raw, total, state, two):
    require(len(raw) <= (1024 if two else 512))
    rows = []
    for entry in raw.split(",") if raw else ():
        match = re.fullmatch(r"(0|[1-9]|1[0-9]):([1-9][0-9]{0,18}):([01])", entry)
        require(match)
        ordinal, number, present = map(int, match.groups())
        require(ordinal < total and number < 2**63 and (not rows or ordinal > rows[-1][0]))
        rows.append((ordinal, number, bool(present)))
    require(len(set(n for _, n, _ in rows)) == len(rows) and (state != "open" or len(rows) == total))
    return rows


def _insert(db, c, args, checked, second, continuation, rows):
    cid, first, state = c["id"], int(args[11]), args[10]
    require(observed(db, cid, [n for _, n, _ in rows]) == sorted(n for _, n, present in rows if present))
    require(db.execute("""SELECT count(*) FROM git_host_change_request_discovery_runs
        WHERE git_host_connection_id=?""", (cid,)).fetchone()[0] < MAX_STORED)
    require(db.execute("""SELECT count(*) FROM git_host_change_request_discovery_items i
        JOIN git_host_change_request_discovery_runs r ON r.id=i.discovery_run_id
        WHERE r.git_host_connection_id=?""", (cid,)).fetchone()[0] + len(rows) <= MAX_STORED)
    coverage = TWO if second is not None else ("first_page_only" if state == "open" else "first_provider_filter_page_only")
    rid = db.execute("""INSERT INTO git_host_change_request_discovery_runs
        (git_host_connection_id,repository_id,run_id,requested_state,coverage,operator_binding_sha256,
         db_identity_sha256,provider_checked_at,recorded_at,item_count,provider_page_listed_count,
         provider_page_full,result_sha256,second_page_listed_count,second_page_request_sha256)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (cid, c["repository_id"], args[2], state, coverage, args[13], c["identity"], checked, stamp(),
         len(rows), first, first == 10, args[15], second, continuation)).lastrowid
    db.executemany("""INSERT INTO git_host_change_request_discovery_items
        (discovery_run_id,ordinal,number,journal_event_present) VALUES(?,?,?,?)""",
        [(rid, *row) for row in rows])


def discover(db, c, args):
    b = metadata(c, args[3:10], discovery=True)
    run_id, state, lookup = args[2], args[10], args[0] == "lookup"
    require(discovery.binding_sha256(b) == args[11 if lookup else 13])
    two = len(args) in (13, 19)
    run = _run(db, c["id"], run_id)
    replayed = bool(run)
    if not lookup:
        checked, first = _checked_time(args[12]), int(args[11])
        second, continuation = (int(args[17]), args[18]) if two else (None, None)
        rows = _parse(args[14], first + (second or 0), state, two)
        require(_digest(b, run_id, state, first, second, continuation, args[12], rows) == args[15])
        if not run:
            _insert(db, c, args, checked, second, continuation, rows)
            run = _run(db, c["id"], run_id)
        require(run["result_sha256"] == args[15])
    elif not run:
        return {"status": "missing"}
    require(run["requested_state"] == state and (run["coverage"] == TWO) == two)
    return _verified(db, c, b, run, replayed)


def discovered_state(db, c, args):
    b = metadata(c, args[5:12], discovery=True)
    source_id, run_id, number, digest = args[2], args[3], int(args[4]), args[12]
    require(discovery.binding_sha256(b) == digest)
    source = _run(db, c["id"], source_id)
    saved = _verified(db, c, b, source, True)
    require(any(r["number"] == number for r in saved["receipt"]["requests"]))
    query = """SELECT * FROM git_host_change_request_discovered_state_observations
        WHERE git_host_connection_id=? AND run_id=?"""
    row = db.execute(query, (c["id"], run_id)).fetchone()
    replayed = bool(row)
    if not row:
        fresh(source["provider_checked_at"], seconds=600)
        if args[0] == "lookup":
            return dict(status="eligible", binding_sha256=digest)
    if args[0] == "persist":
        state, fetched, input_digest = args[13:]
        time = _checked_time(fetched)
        require(states.provider_input_sha256(b, source_id, run_id, number, state, fetched) == input_digest)
        if not row:
            require(db.execute("""SELECT count(*) FROM git_host_change_request_discovered_state_observations
                WHERE git_host_connection_id=?""", (c["id"],)).fetchone()[0] < MAX_STORED)
            status, journal, event_at, comparison = compare(latest(db, c["id"], number), state)
            now = stamp()
            result_digest = states.result_sha256(input_digest, status, journal, iso(event_at) if event_at else None,
                                                 comparison, iso(now))
            db.execute("""INSERT INTO git_host_change_request_discovered_state_observations
                (git_host_connection_id,repository_id,discovery_run_id,run_id,number,provider_state,
                 provider_fetched_at,journal_status,journal_state,journal_event_at,comparison,operator_binding_sha256,
                 db_identity_sha256,provider_input_sha256,result_sha256,recorded_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (c["id"], c["repository_id"], source["id"], run_id, number, state, time, status, journal, event_at,
                 comparison, digest, c["identity"], input_digest, result_digest, now))
            row = db.execute(query, (c["id"], run_id)).fetchone()
        require(row["provider_input_sha256"] == input_digest)
    require(row["repository_id"] == c["repository_id"] and row["discovery_run_id"] == source["id"]
            and row["operator_binding_sha256"] == digest and row["db_identity_sha256"] == c["identity"])
    receipt = {key: row[key] for key in ("number", "provider_state", "journal_status", "journal_state",
                                         "comparison", "provider_input_sha256", "result_sha256")}
    receipt.update(connection_id=c["id"], discovery_run_id=source_id, run_id=run_id,
                   source="provider_api", coverage="one_discovered_request",
                   provider_fetched_at=iso(row["provider_fetched_at"], "seconds"),
                   journal_event_at=iso(row["journal_event_at"]) if row["journal_event_at"] else None,
                   checked_at=iso(row["recorded_at"]), authoritative=False, persisted=True, replayed=replayed)
    result = dict(status="ready", binding_sha256=digest, receipt=receipt)
    states._checked_receipt(result, b, source_id, run_id, number, replayed)
    return result
