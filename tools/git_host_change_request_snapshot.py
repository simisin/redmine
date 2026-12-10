#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Persist one bounded page of journal-known PR/MR provider states."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_known_audit as known_audit  # noqa: E402
from tools import git_host_change_request_readback as readback  # noqa: E402
from tools.git_host_sync_worker import SyncError, _json_object, run_bounded, safe_git_environment  # noqa: E402


BRIDGE = readback.ROOT / "tools" / "git_host_change_request_snapshot_bridge.rb"
LOCK_DIRECTORY = readback.ROOT / "tmp" / "git_host_provider_snapshot_locks"
MAX_BRIDGE_BYTES = 8192
MAX_OUTPUT_BYTES = 8192
MAX_PASS_SECONDS = 300
RUN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
STATES = frozenset({"open", "closed", "merged"})
STATUSES = frozenset({"observed", "conflict", "indeterminate"})
COMPARISONS = frozenset({"same", "different", "indeterminate"})


class SnapshotParser(argparse.ArgumentParser):
    def error(self, _message: str) -> None:
        raise readback.ReadbackError("argument_invalid")


def _sha(value: object) -> str:
    encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _binding_values(binding: readback.Binding) -> list[object]:
    return [
        binding.connection_id, binding.project_id, binding.provider,
        binding.provider_instance, binding.external_repository_id,
        binding.repository_path, binding.external_project_id,
    ]


def binding_sha256(binding: readback.Binding) -> str:
    return _sha(_binding_values(binding))


def _metadata_args(binding: readback.Binding) -> tuple[str, ...]:
    return (
        str(binding.project_id), binding.provider, binding.provider_instance,
        binding.external_repository_id, binding.repository_path,
        binding.external_project_id or "-",
    )


def page_sha256(
    binding: readback.Binding, run_id: str, after_number: int,
    has_more: bool, rows: list[tuple[int, str, str]],
) -> str:
    values = _binding_values(binding)
    return _sha([*values, run_id, after_number, has_more, _sha(values), [list(row) for row in rows]])


def _require_time(raw: object) -> None:
    if not isinstance(raw, str) or len(raw) > 40:
        raise readback.ReadbackError("bridge_failed")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise readback.ReadbackError("bridge_failed") from exc
    if parsed.tzinfo is None:
        raise readback.ReadbackError("bridge_failed")


def _checked_receipt(
    response: dict[str, object], binding: readback.Binding,
    run_id: str, after_number: int, replayed: bool,
) -> dict[str, object]:
    if set(response) != {"status", "binding_sha256", "receipt"} or response["status"] != "ready":
        raise readback.ReadbackError("bridge_failed")
    if response["binding_sha256"] != binding_sha256(binding):
        raise readback.ReadbackError("binding_mismatch")
    receipt = response["receipt"]
    keys = {
        "connection_id", "run_id", "coverage", "after_number", "has_more",
        "next_after_number", "checked_at", "count", "requests",
        "possible_missed_state_transition_numbers", "authoritative", "persisted", "replayed",
    }
    if not isinstance(receipt, dict) or set(receipt) != keys:
        raise readback.ReadbackError("bridge_failed")
    if (type(receipt["connection_id"]) is not int or receipt["connection_id"] != binding.connection_id
            or receipt["run_id"] != run_id or receipt["coverage"] != "journal_known_page"
            or type(receipt["after_number"]) is not int or receipt["after_number"] != after_number
            or type(receipt["has_more"]) is not bool or type(receipt["count"]) is not int
            or not 0 <= receipt["count"] <= 10 or receipt["authoritative"] is not False
            or receipt["persisted"] is not True or receipt["replayed"] is not replayed):
        raise readback.ReadbackError("bridge_failed")
    _require_time(receipt["checked_at"])
    rows = receipt["requests"]
    if not isinstance(rows, list) or len(rows) != receipt["count"] or (receipt["has_more"] and len(rows) != 10):
        raise readback.ReadbackError("bridge_failed")
    previous = after_number
    different = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "number", "provider_state", "journal_status", "journal_state", "journal_event_at", "comparison",
        }:
            raise readback.ReadbackError("bridge_failed")
        number = row["number"]
        if type(number) is not int or not previous < number <= readback.MAX_ID:
            raise readback.ReadbackError("bridge_failed")
        previous = number
        if row["provider_state"] not in STATES or row["journal_status"] not in STATUSES:
            raise readback.ReadbackError("bridge_failed")
        if row["journal_status"] == "observed":
            if row["journal_state"] not in STATES or row["comparison"] != (
                "same" if row["journal_state"] == row["provider_state"] else "different"
            ):
                raise readback.ReadbackError("bridge_failed")
        elif row["journal_state"] is not None or row["comparison"] != "indeterminate":
            raise readback.ReadbackError("bridge_failed")
        if row["comparison"] not in COMPARISONS:
            raise readback.ReadbackError("bridge_failed")
        _require_time(row["journal_event_at"])
        if row["comparison"] == "different":
            different.append(number)
    expected_next = rows[-1]["number"] if receipt["has_more"] else None
    if (receipt["next_after_number"] != expected_next
            or receipt["possible_missed_state_transition_numbers"] != different):
        raise readback.ReadbackError("bridge_failed")
    return receipt


def bridge_call(command: str, connection_id: int, run_id: str, *args: str, timeout: float = 60) -> dict[str, object]:
    if command not in {"lookup", "persist"} or not 0 < connection_id <= readback.MAX_ID or not RUN_ID.fullmatch(run_id):
        raise readback.ReadbackError("argument_invalid")
    try:
        code, output = run_bounded(
            [str(readback.RAILS), "runner", str(BRIDGE), command, str(connection_id), run_id, *args],
            timeout=timeout, output_limit=MAX_BRIDGE_BYTES, memory_limit=2 * 1024**3,
            failure_code="bridge_failed", cwd=readback.ROOT, env=safe_git_environment(),
        )
        if code != 0 or output.count(b"\n") != 1:
            raise readback.ReadbackError("bridge_failed")
        return _json_object(output, "bridge_failed")
    except (SyncError, OSError) as exc:
        raise readback.ReadbackError("bridge_failed") from exc


def bridge_page(connection_id: int, after_number: int, *, timeout: float = 60) -> dict[str, object]:
    try:
        code, output = run_bounded(
            [str(readback.RAILS), "runner", str(readback.BRIDGE),
             "known_page", str(connection_id), str(after_number)],
            timeout=timeout, output_limit=known_audit.MAX_BRIDGE_BYTES,
            memory_limit=2 * 1024**3, failure_code="bridge_failed",
            cwd=readback.ROOT, env=safe_git_environment(),
        )
        if code != 0 or output.count(b"\n") != 1:
            raise readback.ReadbackError("bridge_failed")
        return _json_object(output, "bridge_failed")
    except (SyncError, OSError) as exc:
        raise readback.ReadbackError("bridge_failed") from exc


@contextmanager
def _operator_lock(connection_id: int) -> Iterator[None]:
    """Serialize local operator runs through an owner-only, symlink-free lock."""
    path = LOCK_DIRECTORY / f"connection-{connection_id}.lock"
    try:
        parent = LOCK_DIRECTORY.parent
        if not parent.is_absolute() or ".." in parent.parts or parent.resolve(strict=True) != parent:
            raise OSError("unsafe directory")
        parent_info = parent.stat()
        if not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_uid != os.geteuid() or parent_info.st_mode & 0o022:
            raise OSError("unsafe directory")
        try:
            LOCK_DIRECTORY.mkdir(mode=0o700)
        except FileExistsError:
            pass
        directory = LOCK_DIRECTORY.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
                or directory.st_mode & 0o777 != 0o700 or LOCK_DIRECTORY.resolve(strict=True) != LOCK_DIRECTORY):
            raise OSError("unsafe directory")
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        try:
            fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError as exc:
            raise readback.ReadbackError("lock_unavailable") from exc
    except (OSError, RuntimeError) as exc:
        raise readback.ReadbackError("lock_unavailable") from exc
    try:
        opened = os.fstat(fd)
        current = path.lstat()
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != os.geteuid()
                or opened.st_mode & 0o777 != 0o600 or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
                or (directory.st_dev, directory.st_ino) !=
                (LOCK_DIRECTORY.lstat().st_dev, LOCK_DIRECTORY.lstat().st_ino)):
            raise readback.ReadbackError("lock_unavailable")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise readback.ReadbackError("lock_unavailable") from exc
        yield
    except OSError as exc:
        raise readback.ReadbackError("lock_unavailable") from exc
    finally:
        os.close(fd)


def snapshot(
    binding: readback.Binding, after_number: int, run_id: str, *,
    page: Callable[[int, int], dict[str, object]] | None = None,
    bridge: Callable[..., dict[str, object]] = bridge_call,
    fetch: Callable[[str, str, dict[str, str]], dict[str, object]] = readback.fetch_json,
    token_reader: Callable[[Path], str] = readback._read_token,
    binding_recheck: Callable[[], readback.Binding],
) -> dict[str, object]:
    """Store one exact known page or replay its already committed receipt."""
    readback._validate_binding(binding)
    if type(after_number) is not int or not 0 <= after_number <= readback.MAX_ID or not RUN_ID.fullmatch(run_id):
        raise readback.ReadbackError("argument_invalid")
    deadline = time.monotonic() + MAX_PASS_SECONDS

    def remaining() -> float:
        value = deadline - time.monotonic()
        if value <= 0:
            raise readback.ReadbackError("timeout")
        return value

    def confirm_binding() -> None:
        if binding_recheck() != binding:
            raise readback.ReadbackError("binding_mismatch")

    def checked_page() -> known_audit.JournalPage:
        details = (page(binding.connection_id, after_number) if page is not None else
                   bridge_page(binding.connection_id, after_number, timeout=min(60, remaining())))
        remaining()
        return known_audit._checked_page(binding, after_number, details)

    prior = bridge(
        "lookup", binding.connection_id, run_id,
        *_metadata_args(binding), binding_sha256(binding), timeout=min(60, remaining()),
    )
    if prior.get("status") == "ready":
        receipt = _checked_receipt(prior, binding, run_id, after_number, True)
        confirm_binding()
        return receipt
    if prior != {"status": "missing"}:
        raise readback.ReadbackError("bridge_failed")

    first = checked_page()
    rows: list[tuple[int, str, str]] = []
    if first.numbers:
        token = token_reader(binding.token_file)
        for number in first.numbers:
            if remaining() < 20:
                raise readback.ReadbackError("timeout")
            host, path, headers = readback._request(binding, number, token)
            state = readback.normalize(binding, number, fetch(host, path, headers))["state"]
            fetched_at = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            rows.append((number, state, fetched_at))
    second = checked_page()
    if first.numbers != second.numbers or first.has_more is not second.has_more:
        raise readback.ReadbackError("snapshot_changed")
    encoded_rows = ",".join(f"{number}:{state}:{fetched_at}" for number, state, fetched_at in rows)
    binding_digest = binding_sha256(binding)
    page_digest = page_sha256(binding, run_id, after_number, first.has_more, rows)
    remaining()
    confirm_binding()
    response = bridge(
        "persist", binding.connection_id, run_id,
        *_metadata_args(binding),
        str(after_number), "1" if first.has_more else "0", binding_digest,
        encoded_rows, page_digest,
        timeout=min(60, remaining()),
    )
    receipt = _checked_receipt(response, binding, run_id, after_number, False)
    if [row["number"] for row in receipt["requests"]] != list(first.numbers):
        raise readback.ReadbackError("snapshot_changed")
    confirmed = bridge(
        "lookup", binding.connection_id, run_id,
        *_metadata_args(binding), binding_digest, timeout=min(60, remaining()),
    )
    stored = _checked_receipt(confirmed, binding, run_id, after_number, True)
    if {**stored, "replayed": False} != receipt:
        raise readback.ReadbackError("bridge_failed")
    return receipt


def main() -> int:
    try:
        parser = SnapshotParser(description=__doc__)
        parser.add_argument("--config", required=True, type=Path)
        parser.add_argument("--connection-id", required=True)
        parser.add_argument("--after-number", required=True)
        parser.add_argument("--run-id", required=True)
        parser.add_argument("--fetch", action="store_true")
        parser.add_argument("--persist", action="store_true")
        args = parser.parse_args()
        if not args.fetch or not args.persist or not RUN_ID.fullmatch(args.run_id):
            raise readback.ReadbackError("argument_invalid")
        connection_id = known_audit._decimal(args.connection_id, zero_allowed=False)
        after_number = known_audit._decimal(args.after_number, zero_allowed=True)
        if os.geteuid() == 0:
            raise readback.ReadbackError("config_unavailable")
        with _operator_lock(connection_id):
            binding = readback.read_config(args.config)
            if binding.connection_id != connection_id:
                raise readback.ReadbackError("binding_mismatch")
            receipt = snapshot(
                binding, after_number, args.run_id,
                binding_recheck=lambda: readback.read_config(args.config),
            )
        output = json.dumps(receipt, separators=(",", ":"), ensure_ascii=True)
        if len(output.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise readback.ReadbackError("response_too_large")
    except Exception as exc:
        code = exc.code if isinstance(exc, readback.ReadbackError) else "snapshot_failed"
        print(json.dumps({"status": "refused", "code": code}, separators=(",", ":")), file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
