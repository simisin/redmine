#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Process at most one authenticated change-request refresh queue item."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_known_audit as known_audit  # noqa: E402
from tools import git_host_change_request_readback as readback  # noqa: E402
from tools import git_host_change_request_snapshot as snapshot  # noqa: E402
from tools import git_host_change_request_snapshot_sweep as sweep  # noqa: E402
from tools.git_host_sync_worker import SyncError, _json_object, run_bounded, safe_git_environment  # noqa: E402


BRIDGE = readback.ROOT / "tools" / "git_host_change_request_refresh_bridge.rb"
LOCK_ROOT = readback.ROOT / "tmp" / "git_host_change_request_refresh_locks"
MAX_BRIDGE_SECONDS = 60
MAX_PASS_SECONDS = 430
MAX_BRIDGE_BYTES = 2048
MAX_OUTPUT_BYTES = 1024
SHA256 = snapshot.SHA256
FAIL_CODES = frozenset({"snapshot_failed", "timeout", "binding_mismatch", "lock_unavailable", "bridge_failed"})


def bridge_call(command: str, connection_id: int, *args: int | str, timeout: float) -> dict[str, object]:
    if command not in {"next", "complete", "fail", "retry_failed", "inspect_failed"} or type(connection_id) is not int or not 0 < connection_id <= readback.MAX_ID:
        raise readback.ReadbackError("argument_invalid")
    try:
        code, output = run_bounded(
            [str(readback.RAILS), "runner", str(BRIDGE), command, str(connection_id), *(str(arg) for arg in args)],
            timeout=timeout, output_limit=MAX_BRIDGE_BYTES, memory_limit=2 * 1024**3,
            failure_code="bridge_failed", cwd=readback.ROOT, env=safe_git_environment(),
        )
        if code != 0 or output.count(b"\n") != 1 or not output.endswith(b"\n"):
            raise readback.ReadbackError("bridge_failed")
        return _json_object(output, "bridge_failed")
    except SyncError as exc:
        raise readback.ReadbackError("timeout" if exc.code == "timeout" else "bridge_failed") from exc
    except OSError as exc:
        raise readback.ReadbackError("bridge_failed") from exc


def _checked_next(payload: dict[str, object], connection_id: int) -> dict[str, object] | None:
    if payload == {"status": "idle"}:
        return None
    keys = {
        "status", "connection_id", "repository_id", "request_id", "event_id", "number",
        "run_id", "db_identity_sha256",
    }
    if not isinstance(payload, dict) or set(payload) != keys or payload["status"] != "ready":
        raise readback.ReadbackError("bridge_failed")
    if (type(payload["connection_id"]) is not int or payload["connection_id"] != connection_id
            or any(type(payload[key]) is not int or not 0 < payload[key] <= readback.MAX_ID
                   for key in ("repository_id", "request_id", "event_id", "number"))
            or not isinstance(payload["run_id"], str) or not snapshot.RUN_ID.fullmatch(payload["run_id"])
            or not isinstance(payload["db_identity_sha256"], str)
            or not SHA256.fullmatch(payload["db_identity_sha256"])):
        raise readback.ReadbackError("bridge_failed")
    return payload


@contextmanager
def _worker_lock(config: Path, connection_id: int) -> Iterator[None]:
    """Serialize passes for a connection across different owner config paths."""
    del config
    parent = LOCK_ROOT.parent
    if not parent.is_absolute() or ".." in parent.parts or not LOCK_ROOT.is_absolute():
        raise readback.ReadbackError("lock_unavailable")
    try:
        if parent.resolve(strict=True) != parent:
            raise OSError("unsafe lock directory")
        directory = parent.stat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid() or directory.st_mode & 0o022:
            raise OSError("unsafe lock directory")
        try:
            LOCK_ROOT.mkdir(mode=0o700)
        except FileExistsError:
            pass
        lock_directory = LOCK_ROOT.lstat()
        if (not stat.S_ISDIR(lock_directory.st_mode) or lock_directory.st_uid != os.geteuid()
                or lock_directory.st_mode & 0o777 != 0o700 or LOCK_ROOT.resolve(strict=True) != LOCK_ROOT):
            raise OSError("unsafe lock directory")
        path = LOCK_ROOT / f"connection-{connection_id}.lock"
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except (OSError, RuntimeError) as exc:
        raise readback.ReadbackError("lock_unavailable") from exc
    try:
        opened = os.fstat(fd)
        current = path.lstat()
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != os.geteuid()
                or opened.st_mode & 0o777 != 0o600 or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
                or (directory.st_dev, directory.st_ino) != (parent.lstat().st_dev, parent.lstat().st_ino)
                or (lock_directory.st_dev, lock_directory.st_ino) !=
                (LOCK_ROOT.lstat().st_dev, LOCK_ROOT.lstat().st_ino)):
            raise readback.ReadbackError("lock_unavailable")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as exc:
            raise readback.ReadbackError("lock_unavailable") from exc
        yield
    except OSError as exc:
        raise readback.ReadbackError("lock_unavailable") from exc
    finally:
        os.close(fd)


def process_one(
    binding: readback.Binding, config: Path, *,
    bridge: Callable[..., dict[str, object]] = bridge_call,
    page_runner: Callable[[Path, int, int, str, float], dict[str, object]] = sweep._run_page,
    binding_recheck: Callable[[], readback.Binding],
) -> dict[str, object]:
    """Refresh one queued event, preserving its UUID across failed passes."""
    readback._validate_binding(binding)
    deadline = time.monotonic() + MAX_PASS_SECONDS

    def remaining() -> float:
        value = deadline - time.monotonic()
        if value <= 0:
            raise readback.ReadbackError("timeout")
        return value

    def call(command: str, *args: int | str) -> dict[str, object]:
        try:
            result = bridge(command, binding.connection_id, *args, timeout=min(MAX_BRIDGE_SECONDS, remaining()))
            remaining()
            return result
        except Exception as exc:
            if time.monotonic() >= deadline:
                raise readback.ReadbackError("timeout") from exc
            raise

    item = _checked_next(call("next"), binding.connection_id)
    if item is None:
        return {"status": "idle", "authoritative": False}

    request_id = item["request_id"]
    run_id = item["run_id"]
    try:
        raw = page_runner(config, binding.connection_id, item["number"] - 1,
                          run_id, min(sweep.MAX_CHILD_SECONDS, remaining()))
        receipt = sweep._checked_page(raw, binding, run_id, item["number"] - 1)
        if receipt["count"] < 1 or receipt["requests"][0]["number"] != item["number"]:
            raise readback.ReadbackError("snapshot_changed")
        if binding_recheck() != binding:
            raise readback.ReadbackError("binding_mismatch")
        result = call("complete", request_id, run_id)
        if result != {"status": "completed"}:
            raise readback.ReadbackError("bridge_failed")
        remaining()
        return {
            "status": "completed", "connection_id": binding.connection_id,
            "request_id": request_id, "event_id": item["event_id"], "number": item["number"],
            "run_id": run_id, "replayed": receipt["replayed"], "authoritative": False,
        }
    except Exception as exc:
        code = ("timeout" if time.monotonic() >= deadline else
                exc.code if isinstance(exc, readback.ReadbackError) and exc.code in FAIL_CODES else "snapshot_failed")
        try:
            response = call("fail", request_id, run_id, code)
            if response != {"status": "pending"} and response != {"status": "failed"} and response != {"status": "completed"}:
                raise readback.ReadbackError("bridge_failed")
        except readback.ReadbackError:
            pass
        raise readback.ReadbackError(code) from exc


def main() -> int:
    try:
        parser = snapshot.SnapshotParser(description=__doc__)
        parser.add_argument("--config", required=True, type=Path)
        parser.add_argument("--connection-id", required=True)
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--fetch", action="store_true")
        parser.add_argument("--persist", action="store_true")
        args = parser.parse_args()
        if not args.once or not args.fetch or not args.persist:
            raise readback.ReadbackError("argument_invalid")
        connection_id = known_audit._decimal(args.connection_id, zero_allowed=False)
        if os.geteuid() == 0:
            raise readback.ReadbackError("config_unavailable")
        binding = readback.read_config(args.config)
        if binding.connection_id != connection_id:
            raise readback.ReadbackError("binding_mismatch")
        with _worker_lock(args.config, connection_id):
            result = process_one(binding, args.config, binding_recheck=lambda: readback.read_config(args.config))
        output = json.dumps(result, separators=(",", ":"), ensure_ascii=True)
        if len(output.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise readback.ReadbackError("response_too_large")
    except Exception as exc:
        code = exc.code if isinstance(exc, readback.ReadbackError) else "refresh_failed"
        print(json.dumps({"status": "refused", "code": code}, separators=(",", ":")), file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
