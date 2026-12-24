#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Execute one validated v1 broker request without a Rails process or provider credentials."""

import json
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

from python_core_auth import _utc
from python_catalog import WriteOperation, _snapshot, delivery_snapshot
from python_core_git_links import _directory, _lock
from python_core_git_worker_common import connection, require
from python_core_git_worker_discovery import discover, discovered_state
from python_core_git_worker_pages import read, snapshot
from python_core_git_worker_refresh import refresh
from tools.git_host_rails_broker import LEGACY_SCRIPTS, valid_argv

HANDLERS = {
    "snapshot": (snapshot, WriteOperation.SAVE_GIT_PAGE),
    "discovery_snapshot": (discover, WriteOperation.SAVE_GIT_DISCOVERY),
    "discovered_state": (discovered_state, WriteOperation.SAVE_GIT_OBSERVATION),
    "refresh": (refresh, WriteOperation.UPDATE_GIT_REFRESH),
}


def _next(database, cid, args):
    with delivery_snapshot(database) as db:
        candidate = connection(db, cid)
        if not candidate:
            return {"status": "idle"}
        item = refresh(db, candidate, args)
        if item["status"] != "ready":
            return item
        received = db.execute("""SELECT d.received_at FROM git_host_change_request_events e
            JOIN git_host_deliveries d ON d.id=e.git_host_delivery_id WHERE e.id=?""",
            (item["event_id"],)).fetchone()[0]
    # Provider timestamps have whole-second precision. Do not round a new fetch
    # back behind the delivery that queued it. Never sleep inside a transaction.
    delay = int(_utc(received).timestamp()) + 1 - time.time()
    if 0 < delay <= 1:
        time.sleep(delay)
    return item


def dispatch(database, locks, script, args):
    require(script in LEGACY_SCRIPTS and valid_argv(script, args))
    _directory(locks)
    action = args[0]
    cid = int(action if action.isdecimal() else args[1])
    if script == "refresh" and action == "next":
        return _next(database, cid, args)
    with delivery_snapshot(database) as db:
        candidate = connection(db, cid)
        if script in ("readback", "known_audit"):
            return read(db, candidate, args) if candidate else {"status": "unavailable"}
        require(candidate)
    handler, operation = HANDLERS[script]
    if action in ("lookup", "inspect_failed"):
        operation = None
    with _lock(locks, candidate["repository_id"]) as check_lock:
        with _snapshot(database, anonymous=False, record_token_use=False, operation=operation, delivery=True) as db:
            require(connection(db, cid) == candidate)
            result = handler(db, candidate, args)
            check_lock()
            return result


def main():
    try:
        database, locks, script, *args = sys.argv[1:]
        result = dispatch(Path(database), Path(locks), script, args)
        print(json.dumps(result, separators=(",", ":"), ensure_ascii=True))
        return 0
    except Exception:
        # The service protocol must not expose paths, database contents or tracebacks.
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
