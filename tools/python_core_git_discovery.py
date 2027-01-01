# SPDX-License-Identifier: GPL-2.0-or-later
"""Read historical discovery runs without access to the operator's config or provider token."""

from git_host_discovery_keys import observation_key, result_sha256
from python_catalog import _boolean
from python_core_git_events import require
from python_core_git_evidence import DIGEST, STATES, binding, connection, iso, manager
from python_core_git_links import UUID
from python_trackers_route import _id

PAGE_SIZE = 20
RUN_COLUMNS = """id,repository_id,run_id,db_identity_sha256,operator_binding_sha256,requested_state,
    coverage,provider_checked_at,recorded_at,item_count,provider_page_listed_count,provider_page_full,
    second_page_listed_count,second_page_request_sha256,result_sha256"""


def _digest(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def _summary(run, c, identity):
    require(run["repository_id"] == c["repository_id"] and run["db_identity_sha256"] == identity, 409)
    state = run["requested_state"]
    first, second = run["provider_page_listed_count"], run["second_page_listed_count"]
    continuation = run["second_page_request_sha256"]
    require(isinstance(run["run_id"], str) and UUID.fullmatch(run["run_id"]) and state in STATES
            and _digest(run["operator_binding_sha256"]) and _digest(run["result_sha256"])
            and type(first) is int and 0 <= first <= 10 and _boolean(run["provider_page_full"]) == (first == 10), 409)
    if second is None:
        coverage = "first_page_only" if state == "open" else "first_provider_filter_page_only"
        require(continuation is None, 409)
    else:
        coverage = "bounded_two_provider_pages_only"
        require(state == "open" and type(second) is int and 0 <= second <= 10
                and (first == 10 or c["provider"] == "bitbucket") and _digest(continuation), 409)
    listed = first + (second or 0)
    count = run["item_count"]
    require(run["coverage"] == coverage and type(count) is int and 0 <= count <= listed
            and (state != "open" or count == listed), 409)
    return dict(id=_id(run["id"]), state=state, pages=1 if second is None else 2,
                listed=listed, count=count, checked=iso(run["provider_checked_at"], "seconds"))


def _comparison(row, run, number):
    require(row["discovery_run_id"] == run["id"] and row["number"] == number
            and row["repository_id"] == run["repository_id"]
            and row["db_identity_sha256"] == run["db_identity_sha256"]
            and row["operator_binding_sha256"] == run["operator_binding_sha256"]
            and _digest(row["provider_input_sha256"]) and row["provider_state"] in STATES, 409)
    status, journal = row["journal_status"], row["journal_state"]
    event = iso(row["journal_event_at"]) if row["journal_event_at"] is not None else None
    if status == "missing":
        require(journal is None and event is None, 409)
        comparison = "missing_from_journal"
    elif status == "observed":
        require(journal in STATES and event is not None, 409)
        comparison = "same" if journal == row["provider_state"] else "different"
    else:
        require(status in ("indeterminate", "conflict") and event is not None and journal is None, 409)
        comparison = "indeterminate"
    expected = result_sha256(row["provider_input_sha256"], status, journal, event, comparison, iso(row["recorded_at"]))
    require(row["comparison"] == comparison and row["result_sha256"] == expected, 409)
    return dict(provider=row["provider_state"], journal=journal or status,
                comparison=comparison, fetched=iso(row["provider_fetched_at"], "seconds"))


def _items(db, cid, run, summary):
    rows = db.execute("""SELECT ordinal,number,journal_event_present FROM git_host_change_request_discovery_items
        WHERE discovery_run_id=? ORDER BY ordinal LIMIT 21""", (run["id"],)).fetchall()
    require(len(rows) == summary["count"], 409)
    if not rows:
        return [], []
    items = {}
    previous = -1
    for ordinal, raw_number, present in rows:
        number = _id(raw_number)
        key = observation_key(run["operator_binding_sha256"], run["run_id"], number)
        require(type(ordinal) is int and previous < ordinal < summary["listed"]
                and key not in items and key != run["run_id"], 409)
        items[key] = dict(number=number, present=_boolean(present), result=None)
        previous = ordinal

    # A manual observation for the same request must not fill a gap in a partial sync.
    marks = ",".join("?" for _ in items)
    saved = db.execute(f"""SELECT run_id,number,repository_id,discovery_run_id,db_identity_sha256,
        operator_binding_sha256,provider_state,provider_fetched_at,journal_status,journal_state,
        journal_event_at,comparison,provider_input_sha256,result_sha256,recorded_at
        FROM git_host_change_request_discovered_state_observations
        WHERE git_host_connection_id=? AND run_id IN ({marks}) ORDER BY run_id LIMIT 21""",
        (cid, *items)).fetchall()
    for row in saved:
        item = items.get(row["run_id"])
        require(item and item["result"] is None, 409)
        item["result"] = _comparison(row, run, item["number"])
    return list(items.values()), [tuple(row) for row in saved]


def history(db, caller, project, cid, *, run_id=None, before=None, state=None):
    pid = manager(db, caller, project, checking=True)
    c = connection(db, pid, cid)
    require(c, 404)
    identity, bound = binding(db, c)
    require(bound, 404)
    base = f"SELECT {RUN_COLUMNS} FROM git_host_change_request_discovery_runs WHERE git_host_connection_id=?"
    if run_id is not None:
        run = db.execute(base + " AND id=?", (cid, run_id)).fetchone()
        require(run, 404)
        summary = _summary(run, c, identity)
        items, saved = _items(db, cid, run, summary)
        return dict(provider=c["provider"], run=summary, items=items), (identity, tuple(run), saved)

    args = (cid, c["repository_id"], identity)
    query = base + " AND repository_id=? AND db_identity_sha256=?"
    if state is not None:
        require(state in STATES, 404)
        query += " AND requested_state=?"
        args += (state,)
    if before is not None:
        query += " AND id<?"
        args += (before,)
    query += " ORDER BY id DESC LIMIT 21"
    rows = db.execute(query, args).fetchall()
    if state is not None:
        require(all(row["requested_state"] == state for row in rows), 409)
    runs = [_summary(row, c, identity) for row in rows[:PAGE_SIZE]]
    older = runs[-1]["id"] if len(rows) > PAGE_SIZE else None
    return dict(provider=c["provider"], runs=runs, older=older, state=state), (identity, [tuple(row) for row in rows])
