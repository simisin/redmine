# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare migrated Rails receipts with isolated native broker operations."""

import json
import sqlite3
import sys
import tempfile
import uuid
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT)]

from python_core_git_worker import dispatch
from tools import git_host_change_request_discovered_state as states
from tools import git_host_change_request_discovery_snapshot as discovery
from tools import git_host_change_request_readback as readback
from tools import git_host_change_request_snapshot as pages


def compare(database, locks):
    cid, project, source_id, observation_id, checked = json.load(sys.stdin)
    b = readback.Binding(cid, project, "github", "github.com", "345", "team/project", Path("/unused/token"))
    meta = discovery._metadata_args(b)
    binding = discovery.binding_sha256(b)

    def call(script, *args):
        return dispatch(database, locks, script, list(map(str, args)))

    queued = call("refresh", "next", cid)
    run = queued["run_id"]
    result = dict(queued=queued, page=call("readback", "known_page", cid, 6),
                  snapshot=call("snapshot", "lookup", cid, run, *pages._metadata_args(b), pages.binding_sha256(b)),
                  discovery=call("discovery_snapshot", "lookup", cid, source_id, *meta, "open", binding),
                  observation=call("discovered_state", "lookup", cid, source_id, observation_id, 7, *meta, binding))
    result["complete"] = call("refresh", "complete", cid, queued["request_id"], run)
    result["next"] = call("refresh", "next", cid)

    # Exercise inserts on the migrated schema as well as replaying the original Rails rows.
    run, source, observation = (str(uuid.uuid4()) for _ in range(3))
    fetched = checked.replace("-", "").replace(":", "")
    page_hash = pages.page_sha256(b, run, 6, False, [(7, "closed", fetched)])
    result["new_page"] = call("snapshot", "persist", cid, run, *pages._metadata_args(b),
                              6, 0, pages.binding_sha256(b), "7:closed:" + fetched, page_hash)
    digest = discovery.result_sha256(b, source, "open", 1, checked, [(0, 7, True)])
    result["new_discovery"] = call("discovery_snapshot", "persist", cid, source, *meta,
                                   "open", 1, checked, binding, "0:7:1", digest)
    digest = states.provider_input_sha256(b, source, observation, 7, "closed", checked)
    result["new_state"] = call("discovered_state", "persist", cid, source, observation, 7, *meta,
                               binding, "closed", checked, digest)
    return result


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        database = Path(folder).resolve() / "worker.sqlite3"
        locks = database.parent / "locks"
        locks.mkdir(mode=0o700)
        with closing(sqlite3.connect(Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(database)) as db:
                source.backup(db)
                db.execute("PRAGMA journal_mode=DELETE")
        print(json.dumps(compare(database, locks)))
