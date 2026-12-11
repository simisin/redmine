#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Allow one explicit local retry of a terminal signed-event refresh."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_known_audit as known_audit  # noqa: E402
from tools import git_host_change_request_readback as readback  # noqa: E402
from tools import git_host_change_request_refresh_worker as refresh  # noqa: E402
from tools import git_host_change_request_snapshot as snapshot  # noqa: E402


MAX_OUTPUT_BYTES = 512


def retry_failed(
    binding: readback.Binding, config: Path, request_id: int,
    expected_run_id: str, new_run_id: str, *,
    bridge: Callable[..., dict[str, object]] = refresh.bridge_call,
    binding_recheck: Callable[[], readback.Binding],
) -> dict[str, object]:
    """Reset one failed request without reading a token or fetching a provider."""
    readback._validate_binding(binding)
    if (type(request_id) is not int or not 0 < request_id <= readback.MAX_ID
            or not snapshot.RUN_ID.fullmatch(expected_run_id)
            or not snapshot.RUN_ID.fullmatch(new_run_id)
            or expected_run_id == new_run_id):
        raise readback.ReadbackError("argument_invalid")

    with refresh._worker_lock(config, binding.connection_id):
        raw = bridge(
            "retry_failed", binding.connection_id, request_id,
            expected_run_id, new_run_id, binding.project_id, binding.provider,
            binding.provider_instance, binding.external_repository_id, timeout=60,
        )
        if (not isinstance(raw, dict) or set(raw) != {"status", "replayed", "authoritative"}
                or raw["status"] not in {"pending", "completed", "failed"}
                or type(raw["replayed"]) is not bool or raw["authoritative"] is not False):
            raise readback.ReadbackError("bridge_failed")
        if binding_recheck() != binding:
            raise readback.ReadbackError("binding_mismatch")
    return {"connection_id": binding.connection_id, "request_id": request_id, **raw}


def main() -> int:
    try:
        parser = snapshot.SnapshotParser(description=__doc__)
        parser.add_argument("--config", required=True, type=Path)
        parser.add_argument("--connection-id", required=True)
        parser.add_argument("--request-id", required=True)
        parser.add_argument("--expected-run-id", required=True)
        parser.add_argument("--new-run-id", required=True)
        parser.add_argument("--retry-failed", action="store_true")
        args = parser.parse_args()
        if (not args.retry_failed or not snapshot.RUN_ID.fullmatch(args.expected_run_id)
                or not snapshot.RUN_ID.fullmatch(args.new_run_id)
                or args.expected_run_id == args.new_run_id):
            raise readback.ReadbackError("argument_invalid")
        connection_id = known_audit._decimal(args.connection_id, zero_allowed=False)
        request_id = known_audit._decimal(args.request_id, zero_allowed=False)
        if os.geteuid() == 0:
            raise readback.ReadbackError("config_unavailable")
        binding = readback.read_config(args.config)
        if binding.connection_id != connection_id:
            raise readback.ReadbackError("binding_mismatch")
        result = retry_failed(
            binding, args.config, request_id, args.expected_run_id, args.new_run_id,
            binding_recheck=lambda: readback.read_config(args.config),
        )
        output = json.dumps(result, separators=(",", ":"), ensure_ascii=True)
        if len(output.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise readback.ReadbackError("response_too_large")
    except Exception as exc:
        code = exc.code if isinstance(exc, readback.ReadbackError) else "retry_failed"
        print(json.dumps({"status": "refused", "code": code}, separators=(",", ":")), file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
