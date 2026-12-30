#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Fetch and import one signed push or approved missed push through a separate operator."""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import stat
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_sync_worker as worker  # noqa: E402
from tools.git_host_mirror_fetch import _safe_owned_file, schedule_binding  # noqa: E402


MAX_CONFIG_BYTES = 8192
MAX_FRAME_BYTES = 512
MAX_RESPONSE_BYTES = 256
FETCH_WAIT_SECONDS = 75.0
SAME_TARGET = (
    "status", "connection_id", "repository_id", "delivery_id", "provider",
    "ref", "before", "after", "checkpoint_ref", "checkpoint_sha", "identity",
)


@dataclass(frozen=True)
class AutoConfig:
    connection_id: int
    repository_id: int
    provider: str
    ref: str
    identity: str
    socket_path: Path
    operator_uid: int
    socket_gid: int
    version: int = 1


def read_config(path: Path) -> AutoConfig:
    """Read one application-owned binding without loading fetch credentials."""
    payload = worker._json_object(_safe_owned_file(path, MAX_CONFIG_BYTES), "config_unavailable")
    keys = {
        "version", "connection_id", "repository_id", "provider", "ref", "identity",
        "socket_path", "operator_uid", "socket_gid",
    }
    if set(payload) != keys or type(payload["version"]) is not int or payload["version"] not in (1, 2, 3):
        raise worker.SyncError("config_unavailable")
    for key in ("connection_id", "repository_id", "operator_uid", "socket_gid"):
        if type(payload[key]) is not int or not 0 < payload[key] <= worker.MAX_ID:
            raise worker.SyncError("config_unavailable")
    provider, ref, identity = payload["provider"], payload["ref"], payload["identity"]
    socket_path = payload["socket_path"]
    if (
        not isinstance(provider, str) or provider not in worker.PROVIDERS
        or not isinstance(ref, str) or not worker.REF.fullmatch(ref)
        or not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{64}", identity)
        or not isinstance(socket_path, str) or len(socket_path) > 4096
        or not socket_path.startswith("/") or ".." in Path(socket_path).parts
        or payload["operator_uid"] == os.geteuid()
    ):
        raise worker.SyncError("config_unavailable")
    return AutoConfig(
        payload["connection_id"], payload["repository_id"], provider, ref,
        identity, Path(socket_path), payload["operator_uid"], payload["socket_gid"], payload["version"],
    )


def _socket_identity(config: AutoConfig) -> tuple[int, int]:
    path = config.socket_path
    worker._absolute_unsymlinked(path.parent)
    parent = path.parent.lstat()
    if (
        not stat.S_ISDIR(parent.st_mode) or parent.st_uid != config.operator_uid
        or parent.st_gid != config.socket_gid
        or (parent.st_mode & 0o777) not in {0o710, 0o750}
    ):
        raise worker.SyncError("socket_unavailable")
    for ancestor in path.parent.parents:
        info = ancestor.lstat()
        if info.st_uid not in {0, config.operator_uid} or info.st_mode & 0o022:
            raise worker.SyncError("socket_unavailable")
    info = path.lstat()
    if (
        not stat.S_ISSOCK(info.st_mode) or info.st_uid != config.operator_uid
        or info.st_gid != config.socket_gid or (info.st_mode & 0o777) != 0o660
    ):
        raise worker.SyncError("socket_unavailable")
    return info.st_dev, info.st_ino


def _receive_exact(connection: socket.socket, count: int, deadline: float) -> bytes:
    result = bytearray()
    while len(result) < count:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise worker.SyncError("fetch_failed")
        connection.settimeout(remaining)
        try:
            chunk = connection.recv(count - len(result))
        except (OSError, TimeoutError) as exc:
            raise worker.SyncError("fetch_failed") from exc
        if not chunk:
            raise worker.SyncError("fetch_failed")
        result.extend(chunk)
    return bytes(result)


def request_fetch(config: AutoConfig, target: dict[str, object]) -> bool:
    """Send one bounded SHA request to the pinned operator service."""
    message = target if config.version in (2, 3) else {
        "version": 1, "connection_id": target["connection_id"],
        "repository_id": target["repository_id"], "delivery_id": target["delivery_id"],
        "provider": target["provider"], "ref": target["ref"],
        "after": target["after"], "identity": target["identity"],
    }
    raw = json.dumps(message, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if not 0 < len(raw) <= MAX_FRAME_BYTES:
        raise worker.SyncError("request_invalid")
    before = _socket_identity(config)
    deadline = time.monotonic() + FETCH_WAIT_SECONDS
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(2.0)
        try:
            connection.connect(str(config.socket_path))
            peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            _, operator_uid, _ = struct.unpack("3i", peer)
            if operator_uid != config.operator_uid or _socket_identity(config) != before:
                raise worker.SyncError("peer_invalid")
            connection.sendall(struct.pack("!I", len(raw)) + raw)
            connection.shutdown(socket.SHUT_WR)
            size = struct.unpack("!I", _receive_exact(connection, 4, deadline))[0]
            if not 0 < size <= MAX_RESPONSE_BYTES:
                raise worker.SyncError("fetch_failed")
            result = worker._json_object(
                _receive_exact(connection, size, deadline), "fetch_failed"
            )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise worker.SyncError("fetch_failed")
            connection.settimeout(remaining)
            if connection.recv(1) != b"":
                raise worker.SyncError("fetch_failed")
        except (OSError, TimeoutError, ValueError) as exc:
            raise worker.SyncError("fetch_failed") from exc
    if set(result) == {"status", "updated"} and result["status"] == "ready" and type(result["updated"]) is bool:
        return result["updated"]
    if (set(result) == {"status", "code"} and result["status"] == "refused"
            and isinstance(result["code"], str) and re.fullmatch(r"[a-z_]{1,40}", result["code"])):
        raise worker.SyncError("fetch_failed")
    raise worker.SyncError("fetch_failed")


def run_once(
    config: AutoConfig, bridge: worker.Bridge, instance: worker.Worker,
    *, fetch=request_fetch,
) -> dict[str, int]:
    """Process at most one request using only the configured protocol."""
    if config.version == 2:
        native = getattr(bridge, "native", None)
        if not getattr(native, "applications_only", False) or instance.bridge is not bridge:
            raise worker.SyncError("binding_mismatch")
        with native.approved_fetch(config) as selected:
            if selected is None:
                return {"empty": 1, "completed": 0, "retrying": 0, "failed": 0, "errors": 0}
            row = selected.row
            fetch(config, {
                "version": 2, "application_id": row["id"],
                "binding_sha256": schedule_binding(config, selected.remote, selected.mirror),
                "checkpoint_sha": row["checkpoint_sha"], "after": row["observed_head_sha"],
            })
            return {"empty": 0, **instance.run_application(row["id"])}
    if config.version == 3:
        native = getattr(bridge, "native", None)
        if getattr(native, "signed_schedule", None) != config or instance.bridge is not bridge:
            raise worker.SyncError("binding_mismatch")
    elif config.version != 1 or getattr(getattr(bridge, "native", None), "signed_schedule", None) is not None:
        raise worker.SyncError("config_unavailable")
    selected = bridge.call("next", config.connection_id, config.repository_id)
    if selected == {"status": "empty"}:
        return {"empty": 1, "completed": 0, "retrying": 0, "failed": 0, "errors": 0}
    selected_target = worker._validate_next_target(selected, config.connection_id, config.repository_id)
    if (
        selected_target["provider"] != config.provider or selected_target["ref"] != config.ref
        or selected_target["identity"] != config.identity
        or selected_target["checkpoint_ref"] != config.ref
        or not isinstance(selected_target["checkpoint_sha"], str)
        or not worker.SHA.fullmatch(selected_target["checkpoint_sha"])
        or selected_target["checkpoint_sha"] == "0" * 40
    ):
        raise worker.SyncError("binding_mismatch")
    if not selected["already_imported"]:
        if config.version == 3:
            fetch(config, {
                "version": 3, "delivery_id": selected_target["delivery_id"],
                "binding_sha256": schedule_binding(config, native.remote, native.mirror),
                "checkpoint_sha": selected_target["checkpoint_sha"], "after": selected_target["after"],
            })
        else:
            fetch(config, selected_target)
    fresh = bridge.call(
        "target", config.connection_id, config.repository_id, selected_target["delivery_id"]
    )
    if any(fresh[name] != selected_target[name] for name in SAME_TARGET):
        raise worker.SyncError("target_changed")
    if config.version == 3 and selected["already_imported"]:
        result = bridge.call("satisfy", selected_target["delivery_id"])
        if result["status"] != "completed":
            raise worker.SyncError("target_changed")
        return {"empty": 0, "completed": 1, "retrying": 0, "failed": 0, "errors": 0, "reconciled": 0}
    return {"empty": 0, **instance.run_target(
        config.connection_id, config.repository_id, selected_target["delivery_id"],
        expected_target=selected_target,
    )}


def _scheduled_fetch(path: Path, config: AutoConfig, target: dict[str, object]) -> bool:
    # The operator may have moved the mirror while the schedule was being changed.
    if config.version in (2, 3) and read_config(path) != config:
        raise worker.SyncError("binding_mismatch")
    updated = request_fetch(config, target)
    if config.version in (2, 3) and read_config(path) != config:
        raise worker.SyncError("binding_mismatch")
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    registry_name = os.environ.get("REDMINE_GIT_SYNC_REGISTRY", "")
    root_name = os.environ.get("REDMINE_GIT_SYNC_MIRROR_ROOT", "")
    if not registry_name or not root_name:
        print("Automatic Git sync refused: config_unavailable", file=sys.stderr)
        return 2
    try:
        if os.geteuid() == 0:
            raise worker.SyncError("owner_required")
        config = read_config(args.config)
        registry = Path(registry_name)
        mapping = worker.read_registry(registry)
        mirrors = worker.MirrorRoot(Path(root_name))
        if config.repository_id not in mapping:
            raise worker.SyncError("binding_mismatch")
        mirrors.validate(mapping[config.repository_id])
        with worker.single_worker_lock(registry):
            if config.version == 3:
                bridge = worker.Bridge(signed_schedule=config, schedule_loader=lambda: read_config(args.config))
            else:
                bridge = worker.Bridge()
            result = run_once(
                config, bridge, worker.Worker(mapping, mirrors, bridge, worker.LocalGit()),
                fetch=lambda current, target: _scheduled_fetch(args.config, current, target),
            )
    except (OSError, ValueError, worker.SyncError) as exc:
        code = exc.code if isinstance(exc, worker.SyncError) else "auto_failed"
        print(f"Automatic Git sync refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps(result, separators=(",", ":"), ensure_ascii=True))
    return 1 if result["errors"] or (config.version in (2, 3) and result["failed"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
