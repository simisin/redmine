#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Report a historical missed-push candidate from one trusted local mirror."""

from __future__ import annotations

import json
import os
import re
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.git_host_sync_worker import (  # noqa: E402
    MAX_ID, Bridge, LocalGit, MirrorRoot, SyncError, WorkerBusy,
    mirror_import_lock, read_registry, single_worker_lock,
)


PASS_SECONDS = 300
MAX_OUTPUT_BYTES = 4096
CANONICAL_ID = re.compile(r"[1-9][0-9]{0,18}\Z", re.ASCII)
HEAD_LINE = re.compile(r"(refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]{0,200})\t([0-9a-f]{40})\Z")


def parse_id(value: str) -> int:
    if not isinstance(value, str) or not CANONICAL_ID.fullmatch(value):
        raise SyncError("invalid_id")
    result = int(value)
    if result > MAX_ID:
        raise SyncError("invalid_id")
    return result


def _remaining(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise SyncError("timeout")


def inspect_one(
    connection_id: int, repository_id: int, registry_path: Path,
    root_path: Path, *, bridge: Bridge | None = None,
    git: LocalGit | None = None, deadline: float | None = None,
) -> dict[str, object]:
    deadline = time.monotonic() + PASS_SECONDS if deadline is None else deadline
    try:
        _remaining(deadline)
        mapping = read_registry(registry_path)
        mirrors = MirrorRoot(root_path)
        mirror_path = mapping.get(repository_id)
        if mirror_path is None:
            raise SyncError("mirror_unavailable")
        bridge = Bridge() if bridge is None else bridge
        git = LocalGit() if git is None else git
        with single_worker_lock(registry_path):
            mirror = mirrors.validate(mirror_path)
            with mirror_import_lock(mirror):
                first = bridge.call("inspect", connection_id, repository_id, deadline=deadline)
                git.check_capacity(mirror, deadline=deadline)
                code, output = git._run(
                    mirror, "for-each-ref", "--count=2",
                    "--format=%(refname)%09%(objectname)", "refs/heads",
                    deadline=deadline,
                )
                lines = output.splitlines()
                if code != 0 or len(lines) != 1:
                    raise SyncError("ref_missing")
                match = HEAD_LINE.fullmatch(lines[0])
                if match is None:
                    raise SyncError("ref_missing")
                ref, head_sha = match.groups()
                git.verify_push(
                    mirror, ref, head_sha, first["checkpoint_ref"],
                    first["checkpoint_sha"], deadline=deadline,
                )
                second = bridge.call("inspect", connection_id, repository_id, deadline=deadline)
                if first != second:
                    raise SyncError("observation_changed")
                _remaining(deadline)
                if first["work_present"]:
                    status = "queued_work"
                elif first["checkpoint_sha"] is None:
                    status = "uninitialized"
                elif first["checkpoint_sha"] == head_sha:
                    status = "up_to_date_at_mirror"
                else:
                    status = "possible_missed_event"
                return {
                    "status": status, "historical": True, "authoritative": False,
                    "connection_id": connection_id, "repository_id": repository_id,
                    "provider": first["provider"], "checkpoint_sha": first["checkpoint_sha"],
                    "mirror_head_sha": head_sha,
                }
    except SyncError as exc:
        if time.monotonic() >= deadline:
            raise SyncError("timeout") from exc
        raise


def main(argv: list[str] | None = None) -> int:
    def terminate(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) != 2:
            raise SyncError("invalid_id")
        connection_id, repository_id = (parse_id(value) for value in args)
        registry = os.environ.get("REDMINE_GIT_SYNC_REGISTRY", "")
        root = os.environ.get("REDMINE_GIT_SYNC_MIRROR_ROOT", "")
        if not registry or not root:
            raise SyncError("registry_unavailable")
        result = inspect_one(connection_id, repository_id, Path(registry), Path(root))
        data = json.dumps(result, separators=(",", ":"))
        if len(data.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise SyncError("output_exceeded")
    except WorkerBusy:
        print("Git sync inspection failed: worker_busy", file=sys.stderr)
        return 75
    except (SyncError, OSError) as exc:
        code = exc.code if isinstance(exc, SyncError) else "mirror_unavailable"
        print(f"Git sync inspection failed: {code}", file=sys.stderr)
        return 2
    print(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
