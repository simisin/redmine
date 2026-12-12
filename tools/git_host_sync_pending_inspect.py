#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Inspect one retry-ready signed push without fetching or importing it."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_sync_worker as worker


MAX_OUTPUT_BYTES = 2048


def inspect(connection_id: int, repository_id: int, delivery_id: int, *, bridge=None) -> dict[str, object]:
    if bridge is None:
        bridge = worker.Bridge()
    result = bridge.call("target", connection_id, repository_id, delivery_id)
    worker._validate_target(result, connection_id, repository_id, delivery_id)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--connection-id", required=True)
    parser.add_argument("--repository-id", required=True)
    parser.add_argument("--delivery-id", required=True)
    args = parser.parse_args()
    try:
        connection_id = worker._cli_id(args.connection_id)
        repository_id = worker._cli_id(args.repository_id)
        delivery_id = worker._cli_id(args.delivery_id)
        if os.geteuid() == 0:
            raise worker.SyncError("owner_required")
        result = inspect(connection_id, repository_id, delivery_id)
        output = json.dumps(result, separators=(",", ":"), ensure_ascii=True)
        if len(output.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise worker.SyncError("response_too_large")
    except (OSError, ValueError, worker.SyncError) as exc:
        code = exc.code if isinstance(exc, worker.SyncError) else "inspect_failed"
        print(f"Pending delivery inspection refused: {code}", file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
