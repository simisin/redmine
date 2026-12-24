#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Apply one signed missed-push grant through the configured importer."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.git_host_recovery_common import grant, native_recovery, rails_call, verifier  # noqa: E402
from tools import git_host_change_request_readback as readback  # noqa: E402
from tools.git_host_sync_reconcile_inspect import parse_id  # noqa: E402
from tools.git_host_sync_worker import (  # noqa: E402
    LocalGit, MirrorRoot, SyncError, WorkerBusy, mirror_import_lock,
    read_registry, single_worker_lock,
)

ROOT = Path(__file__).resolve().parents[1]
RECOVERY_BRIDGE = ROOT / "tools" / "git_host_recovery_bridge.rb"
MAX_NEW = 1000


def apply(connection_id: int, repository_id: int, grant_path: Path,
          registry_path: Path, mirror_root: Path) -> dict[str, object]:
    if os.geteuid() == 0:
        raise SyncError("grant_unavailable")
    native = native_recovery()
    if native is not None:
        return native.apply(connection_id, repository_id, grant_path, registry_path, mirror_root)
    data, digest = grant(grant_path)
    if data["connection_id"] != connection_id or data["repository_id"] != repository_id:
        raise SyncError("binding_mismatch")
    config, _, config_digest = verifier()
    mapping = read_registry(registry_path)
    mirrors = MirrorRoot(mirror_root)
    mirror_path = mapping.get(repository_id)
    if mirror_path is None:
        raise SyncError("mirror_unavailable")
    with single_worker_lock(registry_path):
        binding = rails_call(readback.BRIDGE, ["sync_binding", str(connection_id), str(repository_id)])
        if (set(binding) != {"status", "connection_id", "repository_id", "project_id",
                             "provider", "provider_instance", "external_repository_id",
                             "checkpoint_ref", "checkpoint_sha", "binding_sha256", "work_present"}
                or binding["status"] != "ready"
                or binding["connection_id"] != connection_id or binding["repository_id"] != repository_id
                or binding["project_id"] != data["project_id"]
                or binding["binding_sha256"] != data["binding_sha256"]
                or binding["provider"] != data["provider"]
                or binding["provider_instance"] != data["provider_instance"]
                or binding["external_repository_id"] != data["external_repository_id"]
                or binding["checkpoint_ref"] != data["ref"]
                or binding["work_present"] is not False):
            raise SyncError("binding_mismatch")
        if binding["checkpoint_sha"] == data["old_sha"]:
            mirror = mirrors.validate(mirror_path)
            git = LocalGit()
            with mirror_import_lock(mirror):
                git.check_capacity(mirror)
                git.verify_push(mirror, data["ref"], data["target_sha"],
                                data["ref"], data["old_sha"])
                code, output = git._run(mirror, "rev-list", "--count",
                                        f"--max-count={MAX_NEW + 1}",
                                        f"{data['old_sha']}..{data['target_sha']}")
                if code != 0 or not output.strip().isdigit() or not 1 <= int(output.strip()) <= MAX_NEW:
                    raise SyncError("capacity_exceeded")
        if verifier()[2] != config_digest or int(time.time()) >= data["expires_at"]:
            raise SyncError("grant_invalid")
        result = rails_call(RECOVERY_BRIDGE, [str(grant_path), digest], timeout=180,
                            registry=str(registry_path), root=str(mirror_root),
                            bind_launch_digest=True)
        if set(result) != {"status"} or result["status"] not in {"completed", "superseded"}:
            raise SyncError("bridge_failed")
        return result


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) != 3:
            raise SyncError("invalid_id")
        connection_id, repository_id = (parse_id(value) for value in args[:2])
        registry = os.environ.get("REDMINE_GIT_SYNC_REGISTRY")
        root = os.environ.get("REDMINE_GIT_SYNC_MIRROR_ROOT")
        if not registry or not root:
            raise SyncError("registry_unavailable")
        result = apply(connection_id, repository_id, Path(args[2]), Path(registry), Path(root))
    except WorkerBusy:
        print("Recovery apply refused: worker_busy", file=sys.stderr)
        return 75
    except (SyncError, OSError, ValueError, TypeError) as exc:
        code = exc.code if isinstance(exc, SyncError) else "recovery_failed"
        print(f"Recovery apply refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
