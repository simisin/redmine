#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Discover PRs or MRs and reconcile their provider states with the signed journal."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Callable
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_discovered_state as states  # noqa: E402
from tools import git_host_change_request_discovery_snapshot as discovery  # noqa: E402
from tools import git_host_change_request_readback as readback  # noqa: E402
from tools import git_host_change_request_snapshot as snapshot  # noqa: E402

MAX_PASS_SECONDS = 540
MAX_OUTPUT_BYTES = 8192


def observation_id(binding: readback.Binding, run_id: str, number: int) -> str:
    """Derive a stable retry key in the UUID format accepted by the v1 broker."""
    digest = discovery._sha(["discovery-sync-v1", discovery.binding_sha256(binding), run_id, number])
    return str(UUID(hex=digest[:32], version=4))


def reconcile(
    binding: readback.Binding, state: str, run_id: str, *, pages: int = 1,
    binding_recheck: Callable[[], readback.Binding],
) -> dict[str, object]:
    """Save the discovery first, then one independently replayable observation per request."""
    if (type(pages) is not int or pages not in (1, 2) or (pages == 2 and state != "open")
            or state not in states.STATES or not snapshot.RUN_ID.fullmatch(run_id)):
        raise readback.ReadbackError("argument_invalid")
    deadline = time.monotonic() + MAX_PASS_SECONDS

    def check() -> None:
        if binding_recheck() != binding:
            raise readback.ReadbackError("binding_mismatch")
        if time.monotonic() >= deadline:
            raise readback.ReadbackError("timeout")

    check()
    source = discovery.discovery_snapshot(
        binding, state, run_id, pages=pages, binding_recheck=binding_recheck,
    )
    check()
    batch = [(row["number"], observation_id(binding, run_id, row["number"])) for row in source["requests"]]
    if len({run_id, *(key for _, key in batch)}) != len(batch) + 1:
        raise readback.ReadbackError("argument_invalid")

    comparisons = dict.fromkeys(sorted(states.COMPARISONS), 0)
    observations = []
    for number, key in batch:
        receipt = states.discovered_state(
            binding, run_id, key, number, binding_recheck=binding_recheck, pass_deadline=deadline,
        )
        check()
        comparisons[receipt["comparison"]] += 1
        observations.append({name: receipt[name] for name in (
            "number", "run_id", "provider_state", "provider_fetched_at",
            "journal_status", "journal_state", "comparison", "replayed",
        )})

    return {
        "version": 1, "connection_id": binding.connection_id, "discovery_run_id": run_id,
        "discovery_replayed": source["replayed"], "requested_state": state,
        "coverage": source["coverage"], "provider_checked_at": source["provider_checked_at"],
        "listed": source["provider_page_listed_count"] + source.get("second_page_listed_count", 0),
        "count": len(observations), "comparisons": comparisons, "observations": observations,
        "authoritative": False, "persisted": True,
    }


def main() -> int:
    try:
        parser = discovery.DiscoverySnapshotParser(description=__doc__, allow_abbrev=False)
        parser.add_argument("--config", required=True, type=Path)
        parser.add_argument("--connection-id", required=True)
        parser.add_argument("--state", required=True, choices=sorted(states.STATES))
        parser.add_argument("--pages", choices=("1", "2"), default="1")
        parser.add_argument("--run-id", required=True)
        parser.add_argument("--fetch", action="store_true")
        parser.add_argument("--persist", action="store_true")
        args = parser.parse_args()
        if (not args.fetch or not args.persist or not snapshot.RUN_ID.fullmatch(args.run_id)
                or not readback.DECIMAL_ID.fullmatch(args.connection_id)
                or (args.pages == "2" and args.state != "open")):
            raise readback.ReadbackError("argument_invalid")
        if os.geteuid() == 0:
            raise readback.ReadbackError("config_unavailable")
        connection_id = readback._positive_id(int(args.connection_id))
        with snapshot._operator_lock(connection_id):
            binding = readback.read_config(args.config)
            if binding.connection_id != connection_id:
                raise readback.ReadbackError("binding_mismatch")
            result = reconcile(binding, args.state, args.run_id, pages=int(args.pages),
                               binding_recheck=lambda: readback.read_config(args.config))
        output = json.dumps(result, separators=(",", ":"), ensure_ascii=True)
        if len(output) > MAX_OUTPUT_BYTES:
            raise readback.ReadbackError("response_too_large")
    except Exception as exc:
        code = exc.code if isinstance(exc, readback.ReadbackError) else "discovery_sync_failed"
        print(json.dumps({"status": "refused", "code": code}, separators=(",", ":")), file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
