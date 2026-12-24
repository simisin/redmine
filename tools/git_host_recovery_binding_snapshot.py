#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Capture one nonsecret repository binding for operator-authorized Git recovery."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_readback as readback  # noqa: E402
from tools.git_host_recovery_common import DIGEST, NONCE, native_recovery, rails_call, verifier, write_private  # noqa: E402
from tools.git_host_sync_worker import REF, SHA, SyncError  # noqa: E402

BINDING_KEYS = {
    "status", "connection_id", "repository_id", "project_id", "provider", "provider_instance",
    "external_repository_id", "checkpoint_ref", "checkpoint_sha", "binding_sha256", "work_present",
}
PROVIDERS = {"github", "gitlab", "bitbucket", "azure_devops"}


def validate_binding(data: dict[str, object], connection_id: int, repository_id: int) -> None:
    if (not isinstance(data, dict) or set(data) != BINDING_KEYS or data["status"] != "ready"
            or type(data["connection_id"]) is not int or data["connection_id"] != connection_id
            or type(data["repository_id"]) is not int or data["repository_id"] != repository_id
            or type(data["project_id"]) is not int or data["project_id"] <= 0
            or not isinstance(data["provider"], str) or data["provider"] not in PROVIDERS
            or not isinstance(data["provider_instance"], str) or not data["provider_instance"]
            or not isinstance(data["external_repository_id"], str) or not data["external_repository_id"]
            or not isinstance(data["checkpoint_ref"], str) or not REF.fullmatch(data["checkpoint_ref"])
            or not isinstance(data["checkpoint_sha"], str) or not SHA.fullmatch(data["checkpoint_sha"])
            or data["checkpoint_sha"] == "0" * 40
            or not isinstance(data["binding_sha256"], str) or not DIGEST.fullmatch(data["binding_sha256"])
            or data["work_present"] is not False):
        raise SyncError("binding_mismatch")


def capture(connection_id: int, repository_id: int, challenge: str, output: Path) -> dict[str, str]:
    if (os.geteuid() == 0 or type(connection_id) is not int or connection_id <= 0
            or type(repository_id) is not int or repository_id <= 0
            or not isinstance(challenge, str) or not NONCE.fullmatch(challenge)):
        raise SyncError("argument_invalid")
    config, _, digest = verifier()
    arguments = ["sync_binding", str(connection_id), str(repository_id)]
    native = native_recovery()

    def read():
        if native is not None:
            return native.capture(connection_id, repository_id)
        return rails_call(readback.BRIDGE, arguments)

    before = read()
    validate_binding(before, connection_id, repository_id)
    after = read()
    validate_binding(after, connection_id, repository_id)
    if before != after or verifier()[2] != digest:
        raise SyncError("binding_changed")
    snapshot = {
        "version": 1, "challenge": challenge, "snapshot_id": secrets.token_hex(16),
        "deployment_id": config["deployment_id"], "captured_at_ms": time.time_ns() // 1_000_000,
        "binding": after,
    }
    raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    write_private(output, raw)
    return {"status": "captured", "snapshot_file": str(output)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--connection-id", type=int, required=True)
    parser.add_argument("--repository-id", type=int, required=True)
    parser.add_argument("--challenge", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = capture(args.connection_id, args.repository_id, args.challenge, args.output)
    except (SyncError, OSError, ValueError, TypeError) as exc:
        code = exc.code if isinstance(exc, SyncError) else "snapshot_failed"
        print(f"Binding snapshot refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
