#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run one bounded, historical Git-host change-request reconciliation pass."""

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
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_discovery_snapshot as discovery  # noqa: E402
from tools import git_host_change_request_readback as readback  # noqa: E402
from tools import git_host_change_request_snapshot as snapshot  # noqa: E402
from tools.git_host_sync_worker import (  # noqa: E402
    SyncError, _json_object, run_bounded, safe_git_environment,
)


POLICY_PATH = Path("/etc/redmine/git-host-reconcile/policy.json")
ROOT = readback.ROOT
MAX_POLICY_BYTES = 32 * 1024
MAX_STATE_BYTES = 8192
MAX_OUTPUT_BYTES = 4096
DAY_NS = 86_400 * 1_000_000_000
DISCOVERY_ENVELOPE_NS = 480 * 1_000_000_000
KNOWN_ENVELOPE_NS = 1090 * 1_000_000_000
MAX_CLOCK_NS = 4_102_444_800 * 1_000_000_000
STATE_KEYS = ("open", "closed", "merged", "known")
HEX64 = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
CANONICAL_ID = re.compile(r"[1-9][0-9]{0,18}\Z", re.ASCII)
POLICY_KEYS = frozenset({
    "version", "deployment_id", "generation", "source_root", "state_root",
    "state_dev", "state_ino", "connections",
})
CONNECTION_KEYS = frozenset({"config_path", "lock_dev", "lock_ino", "state_ids"})
STATE_FIELDS = frozenset({
    "version", "state_id", "deployment_id", "generation", "connection_id",
    "key", "config_path", "binding_sha256", "phase", "cursor", "run_ids",
    "started_ns", "next_eligible_ns", "last_wall_ns", "receipt_sha256", "budget_gets",
    "candidate_numbers",
})


class ReconcileError(Exception):
    """A refusal code that contains no path, credential, or provider data."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ConnectionPolicy:
    config_path: Path
    lock_dev: int
    lock_ino: int
    state_ids: dict[str, str]


@dataclass(frozen=True)
class Policy:
    deployment_id: str
    generation: int
    source_root: Path
    state_root: Path
    state_dev: int
    state_ino: int
    connections: dict[int, ConnectionPolicy]


class Parser(argparse.ArgumentParser):
    def error(self, _message: str) -> None:
        raise ReconcileError("argument_invalid")


def _canonical_path(value: object) -> Path:
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value or len(value) > 4096:
        raise ReconcileError("policy_invalid")
    path = Path(value)
    if ".." in path.parts or str(path) != value:
        raise ReconcileError("policy_invalid")
    return path


def _positive(value: object) -> int:
    if type(value) is not int or not 0 < value <= readback.MAX_ID:
        raise ReconcileError("policy_invalid")
    return value


def _parse_policy(raw: bytes) -> Policy:
    try:
        payload = _json_object(raw, "policy_invalid")
        if set(payload) != POLICY_KEYS or type(payload["version"]) is not int or payload["version"] != 1:
            raise ReconcileError("policy_invalid")
        deployment = payload["deployment_id"]
        if not isinstance(deployment, str) or not snapshot.RUN_ID.fullmatch(deployment):
            raise ReconcileError("policy_invalid")
        generation = _positive(payload["generation"])
        source_root = _canonical_path(payload["source_root"])
        state_root = _canonical_path(payload["state_root"])
        if source_root != ROOT or source_root == state_root or state_root.is_relative_to(source_root):
            raise ReconcileError("policy_invalid")
        state_dev = _positive(payload["state_dev"])
        state_ino = _positive(payload["state_ino"])
        connections = payload["connections"]
        if not isinstance(connections, dict) or not 1 <= len(connections) <= 1000:
            raise ReconcileError("policy_invalid")
        parsed: dict[int, ConnectionPolicy] = {}
        for raw_id, row in connections.items():
            if not isinstance(raw_id, str) or not CANONICAL_ID.fullmatch(raw_id) or not isinstance(row, dict) or set(row) != CONNECTION_KEYS:
                raise ReconcileError("policy_invalid")
            identifier = int(raw_id)
            _positive(identifier)
            config_path = _canonical_path(row["config_path"])
            if config_path.is_relative_to(source_root) or config_path.is_relative_to(state_root):
                raise ReconcileError("policy_invalid")
            state_ids = row["state_ids"]
            if (not isinstance(state_ids, dict) or set(state_ids) != set(STATE_KEYS)
                    or any(not isinstance(value, str) or not HEX64.fullmatch(value) for value in state_ids.values())):
                raise ReconcileError("policy_invalid")
            parsed[identifier] = ConnectionPolicy(
                config_path, _positive(row["lock_dev"]), _positive(row["lock_ino"]), state_ids
            )
        return Policy(deployment, generation, source_root, state_root, state_dev, state_ino, parsed)
    except (KeyError, TypeError, ValueError, SyncError) as exc:
        raise ReconcileError("policy_invalid") from exc


def _check_ancestors(path: Path, *, admin_uid: int, stop: Path = Path("/")) -> None:
    if not path.is_absolute() or ".." in path.parts or not stop.is_absolute():
        raise ReconcileError("path_unsafe")
    try:
        for component in (path, *path.parents):
            info = component.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != admin_uid or info.st_mode & 0o022:
                raise ReconcileError("path_unsafe")
            if component == stop:
                return
    except OSError as exc:
        raise ReconcileError("path_unsafe") from exc
    raise ReconcileError("path_unsafe")


def _read_regular(path: Path | str, limit: int, owner: int, *, max_mode: int,
                  exact_mode: int | None = None, directory_fd: int | None = None) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory_fd)
        try:
            opened = os.fstat(fd)
            current = (Path(path).lstat() if directory_fd is None else
                       os.stat(path, dir_fd=directory_fd, follow_symlinks=False))
            if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != owner
                    or opened.st_nlink != 1 or opened.st_mode & 0o777 & ~max_mode
                    or (exact_mode is not None and opened.st_mode & 0o777 != exact_mode)
                    or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
                    or opened.st_size > limit):
                raise ReconcileError("file_unsafe")
            raw = os.read(fd, limit + 1)
            if len(raw) > limit:
                raise ReconcileError("file_unsafe")
            return raw
        finally:
            os.close(fd)
    except OSError as exc:
        raise ReconcileError("file_unsafe") from exc


def read_policy(path: Path = POLICY_PATH, *, admin_uid: int = 0, stop: Path = Path("/")) -> Policy:
    _check_ancestors(path.parent, admin_uid=admin_uid, stop=stop)
    policy = _parse_policy(_read_regular(path, MAX_POLICY_BYTES, admin_uid, max_mode=0o644))
    if policy.state_root.parent == policy.state_root:
        raise ReconcileError("policy_invalid")
    return policy


@dataclass
class HeldPolicy:
    policy: Policy
    path: Path
    fd: int
    owner: int
    stop: Path
    dev: int
    ino: int
    digest: str

    def check(self) -> None:
        """Refuse a replaced or modified administrator policy during a pass."""
        _check_ancestors(self.path.parent, admin_uid=self.owner, stop=self.stop)
        try:
            opened = os.fstat(self.fd)
            current = self.path.lstat()
            if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != self.owner
                    or opened.st_nlink != 1 or opened.st_mode & 0o777 & ~0o644
                    or (opened.st_dev, opened.st_ino) != (self.dev, self.ino)
                    or (current.st_dev, current.st_ino) != (self.dev, self.ino)
                    or hashlib.sha256(os.pread(self.fd, MAX_POLICY_BYTES + 1, 0)).hexdigest() != self.digest):
                raise ReconcileError("policy_changed")
        except OSError as exc:
            raise ReconcileError("policy_changed") from exc


@contextmanager
def held_policy(path: Path = POLICY_PATH, *, admin_uid: int = 0,
                stop: Path = Path("/")) -> Iterator[HeldPolicy]:
    _check_ancestors(path.parent, admin_uid=admin_uid, stop=stop)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise ReconcileError("policy_invalid") from exc
    try:
        opened = os.fstat(fd)
        current = path.lstat()
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != admin_uid
                or opened.st_nlink != 1 or opened.st_mode & 0o777 & ~0o644
                or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
                or opened.st_size > MAX_POLICY_BYTES):
            raise ReconcileError("policy_invalid")
        raw = os.pread(fd, MAX_POLICY_BYTES + 1, 0)
        if len(raw) > MAX_POLICY_BYTES:
            raise ReconcileError("policy_invalid")
        policy = _parse_policy(raw)
        guard = HeldPolicy(policy, path, fd, admin_uid, stop,
                           opened.st_dev, opened.st_ino, hashlib.sha256(raw).hexdigest())
        guard.check()
        yield guard
    except OSError as exc:
        raise ReconcileError("policy_invalid") from exc
    finally:
        os.close(fd)


def _state_root(policy: Policy, *, directory_fd: int | None = None,
                operator_uid: int, admin_uid: int = 0, stop: Path = Path("/")) -> None:
    _check_ancestors(policy.state_root.parent, admin_uid=admin_uid, stop=stop)
    try:
        info = policy.state_root.lstat()
        held = os.fstat(directory_fd) if directory_fd is not None else info
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != operator_uid
                or info.st_mode & 0o777 != 0o700
                or (info.st_dev, info.st_ino) != (policy.state_dev, policy.state_ino)
                or not stat.S_ISDIR(held.st_mode) or held.st_uid != operator_uid
                or held.st_mode & 0o777 != 0o700
                or (held.st_dev, held.st_ino) != (policy.state_dev, policy.state_ino)):
            raise ReconcileError("state_unsafe")
    except OSError as exc:
        raise ReconcileError("state_unsafe") from exc


@contextmanager
def held_state_root(policy: Policy, *, operator_uid: int, admin_uid: int = 0,
                    stop: Path = Path("/")) -> Iterator[int]:
    _state_root(policy, operator_uid=operator_uid, admin_uid=admin_uid, stop=stop)
    try:
        fd = os.open(policy.state_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise ReconcileError("state_unsafe") from exc
    try:
        _state_root(policy, directory_fd=fd, operator_uid=operator_uid, admin_uid=admin_uid, stop=stop)
        yield fd
    finally:
        os.close(fd)


def _state_path(policy: Policy, connection_id: int, key: str) -> Path:
    return policy.state_root / f"connection-{connection_id}-{key}.json"


def _lock_path(policy: Policy, connection_id: int) -> Path:
    return policy.state_root / f"connection-{connection_id}.lock"


@contextmanager
def _connection_lock(policy: Policy, connection_id: int, *, directory_fd: int,
                     operator_uid: int) -> Iterator[None]:
    row = policy.connections[connection_id]
    name = _lock_path(policy, connection_id).name
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory_fd)
        opened = os.fstat(fd)
        current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != operator_uid
                or opened.st_mode & 0o777 != 0o600 or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
                or (opened.st_dev, opened.st_ino) != (row.lock_dev, row.lock_ino)):
            raise ReconcileError("lock_unavailable")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as exc:
            raise ReconcileError("lock_unavailable") from exc
        yield
    except OSError as exc:
        raise ReconcileError("lock_unavailable") from exc
    finally:
        if "fd" in locals():
            os.close(fd)


def _state_id_digest(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _validate_state(data: dict[str, object], policy: Policy, connection_id: int, key: str,
                    binding: readback.Binding) -> dict[str, object]:
    row = policy.connections[connection_id]
    if set(data) != STATE_FIELDS or type(data["version"]) is not int or data["version"] != 1:
        raise ReconcileError("state_invalid")
    state_id = data["state_id"]
    if not isinstance(state_id, str) or not HEX64.fullmatch(state_id) or _state_id_digest(state_id) != row.state_ids[key]:
        raise ReconcileError("state_invalid")
    if (data["deployment_id"] != policy.deployment_id
            or type(data["generation"]) is not int or data["generation"] != policy.generation
            or type(data["connection_id"]) is not int or data["connection_id"] != connection_id
            or data["key"] != key or data["config_path"] != str(row.config_path)
            or data["binding_sha256"] != discovery.binding_sha256(binding)):
        raise ReconcileError("state_invalid")
    phase = data["phase"]
    if phase not in {"ready", "inflight", "retry_ready", "complete"}:
        raise ReconcileError("state_invalid")
    for name in ("cursor", "started_ns", "next_eligible_ns", "last_wall_ns", "budget_gets"):
        value = data[name]
        if type(value) is not int or not 0 <= value <= MAX_CLOCK_NS:
            raise ReconcileError("state_invalid")
    if (data["cursor"] > readback.MAX_ID or data["last_wall_ns"] < data["started_ns"]
            or data["next_eligible_ns"] < data["started_ns"]):
        raise ReconcileError("state_invalid")
    expected_budget = 20 if key == "known" else 11
    envelope = KNOWN_ENVELOPE_NS if key == "known" else DISCOVERY_ENVELOPE_NS
    started = data["started_ns"]
    finished = data["last_wall_ns"]
    gate = data["next_eligible_ns"]
    if phase == "ready":
        if started != 0 or finished != 0 or data["budget_gets"] != 0 or data["cursor"] != 0:
            raise ReconcileError("state_invalid")
    elif (started == 0 or data["budget_gets"] != expected_budget
          or (phase == "inflight" and (finished != started or gate < started + envelope + DAY_NS))
          or (phase == "retry_ready" and
              (finished < started + envelope or gate < max(started + envelope + DAY_NS,
                                                            finished + DAY_NS)))
          or (phase == "complete" and gate < finished + DAY_NS)):
        raise ReconcileError("state_invalid")
    run_ids = data["run_ids"]
    if (not isinstance(run_ids, list) or len(run_ids) > 2
            or any(not isinstance(value, str) or not snapshot.RUN_ID.fullmatch(value) for value in run_ids)
            or len(set(run_ids)) != len(run_ids)
            or (phase == "ready" and run_ids)
            or (phase != "ready" and len(run_ids) != (2 if key == "known" else 1))
            or (key != "known" and data["cursor"] != 0)):
        raise ReconcileError("state_invalid")
    digest = data["receipt_sha256"]
    if digest is not None and (not isinstance(digest, str) or not HEX64.fullmatch(digest)):
        raise ReconcileError("state_invalid")
    if (phase == "complete" and digest is None) or (phase != "complete" and digest is not None):
        raise ReconcileError("state_invalid")
    candidates = data["candidate_numbers"]
    if (not isinstance(candidates, list) or len(candidates) > 20
            or any(type(value) is not int or not 0 < value <= readback.MAX_ID for value in candidates)
            or len(set(candidates)) != len(candidates)
            or (phase != "complete" and candidates)):
        raise ReconcileError("state_invalid")
    return data


def _read_state(policy: Policy, connection_id: int, key: str, binding: readback.Binding,
                *, directory_fd: int, operator_uid: int) -> dict[str, object]:
    name = _state_path(policy, connection_id, key).name
    try:
        data = _json_object(_read_regular(name, MAX_STATE_BYTES, operator_uid,
                                          max_mode=0o600, exact_mode=0o600,
                                          directory_fd=directory_fd), "state_invalid")
        return _validate_state(data, policy, connection_id, key, binding)
    except SyncError as exc:
        raise ReconcileError("state_invalid") from exc


def _write_state(policy: Policy, connection_id: int, key: str, data: dict[str, object],
                 binding: readback.Binding, *, directory_fd: int, operator_uid: int,
                 admin_uid: int = 0, trust_stop: Path = Path("/")) -> None:
    _validate_state(data, policy, connection_id, key, binding)
    _state_root(policy, directory_fd=directory_fd, operator_uid=operator_uid,
                admin_uid=admin_uid, stop=trust_stop)
    name = _state_path(policy, connection_id, key).name
    _read_regular(name, MAX_STATE_BYTES, operator_uid, max_mode=0o600,
                  exact_mode=0o600, directory_fd=directory_fd)
    raw = json.dumps(data, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(raw) > MAX_STATE_BYTES:
        raise ReconcileError("state_invalid")
    temporary = f".connection-{connection_id}-{key}-{uuid.uuid4().hex}.tmp"
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=directory_fd)
        try:
            view = memoryview(raw)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise ReconcileError("state_write_failed")
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        _state_root(policy, directory_fd=directory_fd, operator_uid=operator_uid,
                    admin_uid=admin_uid, stop=trust_stop)
        os.replace(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
    except OSError as exc:
        raise ReconcileError("state_write_failed") from exc
    finally:
        try:
            os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def _candidate_receipt(raw: bytes, limit: int) -> dict[str, object]:
    if len(raw) > limit or not raw.endswith(b"\n") or raw.count(b"\n") != 1:
        raise ReconcileError("receipt_invalid")
    try:
        return _json_object(raw, "receipt_invalid")
    except SyncError as exc:
        raise ReconcileError("receipt_invalid") from exc


def _checked_discovery(payload: dict[str, object], binding: readback.Binding, key: str,
                       run_id: str) -> tuple[str, list[int], int]:
    if type(payload.get("replayed")) is not bool:
        raise ReconcileError("receipt_invalid")
    try:
        receipt = discovery._checked_receipt(
            {"status": "ready", "binding_sha256": discovery.binding_sha256(binding), "receipt": payload},
            binding, run_id, key, payload.get("replayed"), pages=1,
        )
        return receipt["coverage"], receipt["possible_missing_event_numbers"], 0
    except (readback.ReadbackError, KeyError, TypeError, ValueError) as exc:
        raise ReconcileError("receipt_invalid") from exc


def _checked_known(payload: dict[str, object], binding: readback.Binding, cursor: int,
                   run_ids: list[str]) -> tuple[str, list[int], int]:
    expected = {
        "version", "connection_id", "after_number", "coverage", "receipts",
        "has_more", "next_after_number", "authoritative", "persisted",
    }
    if (set(payload) != expected or type(payload["version"]) is not int or payload["version"] != 1
            or type(payload["connection_id"]) is not int or payload["connection_id"] != binding.connection_id
            or type(payload["after_number"]) is not int or payload["after_number"] != cursor
            or payload["coverage"] != "at_most_two_journal_known_pages"
            or payload["authoritative"] is not False or payload["persisted"] is not True
            or type(payload["has_more"]) is not bool):
        raise ReconcileError("receipt_invalid")
    rows = payload["receipts"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 2:
        raise ReconcileError("receipt_invalid")
    checked: list[dict[str, object]] = []
    expected_cursor = cursor
    try:
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or type(row.get("replayed")) is not bool:
                raise ReconcileError("receipt_invalid")
            valid = snapshot._checked_receipt(
                {"status": "ready", "binding_sha256": snapshot.binding_sha256(binding), "receipt": row},
                binding, run_ids[index], expected_cursor, row.get("replayed"),
            )
            next_number = valid["next_after_number"]
            if (type(valid["after_number"]) is not int or valid["after_number"] != expected_cursor
                    or (valid["has_more"] and
                        (type(next_number) is not int or not expected_cursor < next_number <= readback.MAX_ID))
                    or (not valid["has_more"] and next_number is not None)):
                raise ReconcileError("receipt_invalid")
            checked.append(valid)
            if index == 0 and valid["has_more"]:
                expected_cursor = next_number
        if (len(checked) == 2 and (not checked[0]["has_more"] or checked[1]["count"] == 0
                                   or checked[1]["after_number"] != checked[0]["next_after_number"])):
            raise ReconcileError("receipt_invalid")
        if len(checked) == 1 and checked[0]["has_more"]:
            raise ReconcileError("receipt_invalid")
        last = checked[-1]
        top_next = payload["next_after_number"]
        if ((payload["has_more"] and
             (type(top_next) is not int or not cursor < top_next <= readback.MAX_ID))
                or (not payload["has_more"] and top_next is not None)
                or payload["has_more"] != last["has_more"]
                or type(top_next) is not type(last["next_after_number"])
                or top_next != last["next_after_number"]):
            raise ReconcileError("receipt_invalid")
        candidates = [number for row in checked for number in row["possible_missed_state_transition_numbers"]]
        return "at_most_two_journal_known_pages", candidates, last["next_after_number"] or 0
    except (readback.ReadbackError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise ReconcileError("receipt_invalid") from exc


def _child_command(binding: readback.Binding, key: str, cursor: int, run_ids: list[str],
                   config: Path) -> tuple[list[str], int, int]:
    if key == "known":
        return ([sys.executable, str(ROOT / "tools" / "git_host_change_request_snapshot_sweep.py"),
                 "--config", str(config), "--connection-id", str(binding.connection_id),
                 "--after-number", str(cursor), "--first-run-id", run_ids[0],
                 "--second-run-id", run_ids[1], "--fetch", "--persist"], 620, 20 * 1024 + 1)
    return ([sys.executable, str(ROOT / "tools" / "git_host_change_request_discovery_snapshot.py"),
             "--config", str(config), "--connection-id", str(binding.connection_id),
             "--state", key, "--pages", "1",
             "--run-id", run_ids[0], "--fetch", "--persist"], 310, 8192 + 1)


def _run_child(command: list[str], timeout: int, output_limit: int) -> tuple[int, bytes]:
    try:
        return run_bounded(
            command, timeout=timeout, output_limit=output_limit, memory_limit=2 * 1024**3,
            failure_code="child_failed", cwd=ROOT, env=safe_git_environment(),
        )
    except (SyncError, OSError) as exc:
        raise ReconcileError("child_uncertain") from exc


def _clock(value: int) -> int:
    if type(value) is not int or not 0 < value <= MAX_CLOCK_NS:
        raise ReconcileError("clock_invalid")
    return value


def recovery_gate(state: dict[str, object], *, now_ns: int, quiescent_at_ns: int | None,
                  descendants_absent: bool, audit_preserved: bool) -> int:
    """Calculate a manual recovery gate; this never changes a live state file."""
    now = _clock(now_ns)
    if (state.get("phase") != "inflight" or not descendants_absent or not audit_preserved
            or quiescent_at_ns is None):
        raise ReconcileError("recovery_required")
    quiescent_at = _clock(quiescent_at_ns)
    started = state.get("started_ns")
    key = state.get("key")
    if (type(started) is not int or key not in STATE_KEYS
            or now < quiescent_at or quiescent_at < started
            or now < started + (KNOWN_ENVELOPE_NS if key == "known" else DISCOVERY_ENVELOPE_NS)):
        raise ReconcileError("recovery_required")
    return max(state["next_eligible_ns"], quiescent_at + DAY_NS)


def run_once(
    policy: Policy, binding: readback.Binding, key: str, *,
    policy_check: Callable[[], None],
    runner: Callable[[list[str], int, int], tuple[int, bytes]] = _run_child,
    clock: Callable[[], int] = time.time_ns,
    operator_uid: int | None = None,
    admin_uid: int = 0,
    trust_stop: Path = Path("/"),
) -> dict[str, object]:
    """Reserve budget, execute one fixed child, and persist a historical receipt."""
    operator_uid = os.geteuid() if operator_uid is None else operator_uid
    if key not in STATE_KEYS or binding.connection_id not in policy.connections:
        raise ReconcileError("binding_invalid")
    row = policy.connections[binding.connection_id]
    if (binding.provider not in readback.PROVIDERS
            or (binding.provider == "gitlab" and binding.provider_instance != "gitlab.com")):
        raise ReconcileError("binding_invalid")
    try:
        readback._validate_binding(binding)
    except readback.ReadbackError as exc:
        raise ReconcileError("binding_invalid") from exc
    with held_state_root(policy, operator_uid=operator_uid, admin_uid=admin_uid, stop=trust_stop) as directory_fd:
        with _connection_lock(policy, binding.connection_id, directory_fd=directory_fd,
                              operator_uid=operator_uid):
            policy_check()
            _state_root(policy, directory_fd=directory_fd, operator_uid=operator_uid,
                        admin_uid=admin_uid, stop=trust_stop)
            state = _read_state(policy, binding.connection_id, key, binding,
                                directory_fd=directory_fd, operator_uid=operator_uid)
            now = _clock(clock())
            if now < state["last_wall_ns"]:
                raise ReconcileError("clock_invalid")
            if state["phase"] == "inflight":
                raise ReconcileError("recovery_required")
            if now < state["next_eligible_ns"]:
                raise ReconcileError("budget_exhausted")
            budget = 20 if key == "known" else 11
            cursor = state["cursor"]
            run_ids = (state["run_ids"] if state["phase"] == "retry_ready" else
                       [str(uuid.uuid4()) for _ in range(2 if key == "known" else 1)])
            reserved = dict(state)
            reserved.update({
                "phase": "inflight", "run_ids": run_ids, "started_ns": now,
                "last_wall_ns": now, "budget_gets": budget,
                "next_eligible_ns": now + DAY_NS + (KNOWN_ENVELOPE_NS if key == "known" else DISCOVERY_ENVELOPE_NS),
                "receipt_sha256": None, "candidate_numbers": [],
            })
            policy_check()
            _write_state(policy, binding.connection_id, key, reserved, binding,
                         directory_fd=directory_fd, operator_uid=operator_uid,
                         admin_uid=admin_uid, trust_stop=trust_stop)
            command, timeout, limit = _child_command(binding, key, cursor, run_ids, row.config_path)
            policy_check()
            _state_root(policy, directory_fd=directory_fd, operator_uid=operator_uid,
                        admin_uid=admin_uid, stop=trust_stop)
            try:
                code, raw = runner(command, timeout, limit)
            except Exception as exc:
                policy_check()
                _state_root(policy, directory_fd=directory_fd, operator_uid=operator_uid,
                            admin_uid=admin_uid, stop=trust_stop)
                raise ReconcileError("child_uncertain") from exc
            policy_check()
            _state_root(policy, directory_fd=directory_fd, operator_uid=operator_uid,
                        admin_uid=admin_uid, stop=trust_stop)
            finished = _clock(clock())
            if finished < now:
                raise ReconcileError("clock_invalid")
            if code != 0:
                raise ReconcileError("child_uncertain")
            payload = _candidate_receipt(raw, limit)
            if key == "known":
                coverage, candidates, next_cursor = _checked_known(payload, binding, cursor, run_ids)
            else:
                coverage, candidates, next_cursor = _checked_discovery(payload, binding, key, run_ids[0])
            outcome = dict(reserved)
            outcome.update({
                "phase": "complete", "cursor": next_cursor,
                "last_wall_ns": finished, "next_eligible_ns": finished + DAY_NS,
                "receipt_sha256": hashlib.sha256(raw).hexdigest(),
                "candidate_numbers": candidates,
            })
            policy_check()
            _write_state(policy, binding.connection_id, key, outcome, binding,
                         directory_fd=directory_fd, operator_uid=operator_uid,
                         admin_uid=admin_uid, trust_stop=trust_stop)
            policy_check()
            _state_root(policy, directory_fd=directory_fd, operator_uid=operator_uid,
                        admin_uid=admin_uid, stop=trust_stop)
            return {
                "connection_id": binding.connection_id, "mode": "known" if key == "known" else "discovery",
                "state": None if key == "known" else key, "coverage": coverage,
                "candidate_numbers": candidates, "next_after_number": next_cursor if key == "known" else None,
                "coverage_limit": (
                    "journal_known_at_most_two_pages" if key == "known" else
                    "github_shared_closed_list_first_ten" if binding.provider == "github" and key in {"closed", "merged"}
                    else "first_provider_page_only"
                ),
                "budget_gets": budget, "authoritative": False, "persisted": True,
            }


def main() -> int:
    parser = Parser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--connection-id", required=True)
    parser.add_argument("--mode", required=True, choices=("discovery", "known"))
    parser.add_argument("--state", choices=("open", "closed", "merged"))
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--persist", action="store_true")
    try:
        args = parser.parse_args()
        if (not args.once or not args.fetch or not args.persist or os.geteuid() == 0
                or not CANONICAL_ID.fullmatch(args.connection_id)
                or (args.mode == "discovery") != (args.state is not None)):
            raise ReconcileError("argument_invalid")
        identifier = int(args.connection_id)
        with held_policy() as guard:
            policy = guard.policy
            if identifier not in policy.connections or policy.connections[identifier].config_path != args.config:
                raise ReconcileError("binding_invalid")
            binding = readback.read_config(args.config)
            if binding.connection_id != identifier:
                raise ReconcileError("binding_invalid")
            result = run_once(policy, binding, args.state if args.mode == "discovery" else "known",
                              policy_check=guard.check)
            output = json.dumps(result, separators=(",", ":"), ensure_ascii=True)
            if len(output.encode("ascii")) > MAX_OUTPUT_BYTES:
                raise ReconcileError("output_exceeded")
            guard.check()
    except (ReconcileError, readback.ReadbackError, OSError, ValueError, TypeError) as exc:
        code = exc.code if isinstance(exc, ReconcileError) else "reconcile_failed"
        print(json.dumps({"status": "refused", "code": code}, separators=(",", ":")), file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
