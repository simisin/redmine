#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Refresh at most two signed-journal-known provider snapshot pages."""

from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_known_audit as known_audit  # noqa: E402
from tools import git_host_change_request_readback as readback  # noqa: E402
from tools import git_host_change_request_snapshot as snapshot  # noqa: E402
from tools.git_host_sync_worker import SyncError, _json_object, run_bounded, safe_git_environment  # noqa: E402


CHILD = readback.ROOT / "tools" / "git_host_change_request_snapshot.py"
MAX_CHILD_SECONDS = 300
MAX_SWEEP_SECONDS = 610
MAX_CHILD_BYTES = snapshot.MAX_OUTPUT_BYTES + 1
MAX_OUTPUT_BYTES = 20 * 1024


def _run_page(config: Path, connection_id: int, after_number: int, run_id: str,
              timeout: float) -> dict[str, object]:
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or timeout <= 0):
        raise readback.ReadbackError("argument_invalid")
    command = [
        sys.executable, str(CHILD), "--config", str(config),
        "--connection-id", str(connection_id), "--after-number", str(after_number),
        "--run-id", run_id, "--fetch", "--persist",
    ]
    try:
        code, output = run_bounded(
            command, timeout=min(MAX_CHILD_SECONDS, timeout), output_limit=MAX_CHILD_BYTES,
            memory_limit=2 * 1024**3, failure_code="snapshot_failed",
            cwd=readback.ROOT, env=safe_git_environment(),
        )
    except SyncError as exc:
        raise readback.ReadbackError("timeout" if exc.code == "timeout" else "snapshot_failed") from exc
    except OSError as exc:
        raise readback.ReadbackError("snapshot_failed") from exc
    if code != 0 or output.count(b"\n") != 1 or not output.endswith(b"\n"):
        raise readback.ReadbackError("snapshot_failed")
    try:
        return _json_object(output, "snapshot_failed")
    except SyncError as exc:
        raise readback.ReadbackError("snapshot_failed") from exc


def _checked_page(raw: dict[str, object], binding: readback.Binding,
                  run_id: str, after_number: int) -> dict[str, object]:
    if not isinstance(raw, dict) or type(raw.get("replayed")) is not bool:
        raise readback.ReadbackError("snapshot_failed")
    response = {"status": "ready", "binding_sha256": snapshot.binding_sha256(binding), "receipt": raw}
    return snapshot._checked_receipt(response, binding, run_id, after_number, raw["replayed"])


def sweep(
    binding: readback.Binding, config: Path, after_number: int,
    first_run_id: str, second_run_id: str, *,
    page_runner: Callable[[Path, int, int, str, float], dict[str, object]] = _run_page,
    binding_recheck: Callable[[], readback.Binding],
) -> dict[str, object]:
    """Compose two independently committed pages without promoting them to current state."""
    readback._validate_binding(binding)
    if (type(after_number) is not int or not 0 <= after_number <= readback.MAX_ID
            or not snapshot.RUN_ID.fullmatch(first_run_id)
            or not snapshot.RUN_ID.fullmatch(second_run_id)
            or first_run_id == second_run_id):
        raise readback.ReadbackError("argument_invalid")
    deadline = time.monotonic() + MAX_SWEEP_SECONDS

    def remaining() -> float:
        value = deadline - time.monotonic()
        if value <= 0:
            raise readback.ReadbackError("timeout")
        return value

    def checked_run(cursor: int, run_id: str) -> dict[str, object]:
        try:
            raw = page_runner(config, binding.connection_id, cursor, run_id,
                              min(MAX_CHILD_SECONDS, remaining()))
            receipt = _checked_page(raw, binding, run_id, cursor)
            if binding_recheck() != binding:
                raise readback.ReadbackError("binding_mismatch")
            remaining()
            return receipt
        except Exception as exc:
            if time.monotonic() >= deadline:
                raise readback.ReadbackError("timeout") from exc
            raise

    first = checked_run(after_number, first_run_id)
    receipts = [first]
    if first["has_more"]:
        cursor = first["next_after_number"]
        second = checked_run(cursor, second_run_id)
        if second["count"] == 0:
            raise readback.ReadbackError("snapshot_changed")
        receipts.append(second)
    last = receipts[-1]
    return {
        "version": 1, "connection_id": binding.connection_id, "after_number": after_number,
        "coverage": "at_most_two_journal_known_pages", "receipts": receipts,
        "has_more": last["has_more"], "next_after_number": last["next_after_number"],
        "authoritative": False, "persisted": True,
    }


def main() -> int:
    try:
        parser = snapshot.SnapshotParser(description=__doc__)
        parser.add_argument("--config", required=True, type=Path)
        parser.add_argument("--connection-id", required=True)
        parser.add_argument("--after-number", required=True)
        parser.add_argument("--first-run-id", required=True)
        parser.add_argument("--second-run-id", required=True)
        parser.add_argument("--fetch", action="store_true")
        parser.add_argument("--persist", action="store_true")
        args = parser.parse_args()
        if (not args.fetch or not args.persist or not snapshot.RUN_ID.fullmatch(args.first_run_id)
                or not snapshot.RUN_ID.fullmatch(args.second_run_id)
                or args.first_run_id == args.second_run_id):
            raise readback.ReadbackError("argument_invalid")
        connection_id = known_audit._decimal(args.connection_id, zero_allowed=False)
        after_number = known_audit._decimal(args.after_number, zero_allowed=True)
        if os.geteuid() == 0:
            raise readback.ReadbackError("config_unavailable")
        binding = readback.read_config(args.config)
        if binding.connection_id != connection_id:
            raise readback.ReadbackError("binding_mismatch")
        result = sweep(
            binding, args.config, after_number, args.first_run_id, args.second_run_id,
            binding_recheck=lambda: readback.read_config(args.config),
        )
        output = json.dumps(result, separators=(",", ":"), ensure_ascii=True)
        if len(output.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise readback.ReadbackError("response_too_large")
    except Exception as exc:
        code = exc.code if isinstance(exc, readback.ReadbackError) else "sweep_failed"
        print(json.dumps({"status": "refused", "code": code}, separators=(",", ":")), file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
