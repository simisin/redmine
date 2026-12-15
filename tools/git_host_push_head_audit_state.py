#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Canonical identity and durable state for a bounded push-head audit."""

from __future__ import annotations

import hashlib
import array
import ctypes
import fcntl
import json
import os
import re
import select
import socket
import stat
import struct
import sys
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextlib import ExitStack
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Callable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


DOMAIN = b"redmine.git_host.push_head_audit.request.v1\0"
FILE_IDENTITY_DOMAIN = b"redmine.git_host.push_head_audit.file_identity.v1\0"
HEX_256 = re.compile(r"[0-9a-f]{64}\Z")
HEX_160 = re.compile(r"[0-9a-f]{40}\Z")
REF = re.compile(r"refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]{0,200}\Z")
ACTOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}\Z")
PROVIDERS = frozenset({"github", "gitlab", "bitbucket", "azure_devops"})
MAX_STRING_BYTES = 4096
MAX_CONFIG_BYTES = 64 * 1024
MAX_DB_ID = 2**63 - 1
SIX_HOURS_NS = 6 * 60 * 60 * 1_000_000_000
DAY_NS = 24 * 60 * 60 * 1_000_000_000
MAX_LEDGER_BYTES = 64 * 1024 * 1024
POLICY_PATH = Path("/etc/redmine/git-host-push-head-audit/policy.json")
STATE_ROOT = Path("/var/lib/redmine-git-host-push-head-audit/private")
SOCKET_ROOT = Path("/run/redmine-git-host-push-head-audit")
SOCKETS = {
    "worker": SOCKET_ROOT / "worker.sock",
    "broker": SOCKET_ROOT / "broker-status.sock",
    "admin": SOCKET_ROOT / "admin.sock",
}
MAX_STATE_REQUEST = 8192
MAX_STATE_RESPONSE = 16 * 1024
ROLE_WORKERS = {"worker": 4, "broker": 4, "admin": 2}


class AuditStateError(ValueError):
    """A state or identity boundary failed closed."""


@dataclass(frozen=True)
class ConfigIdentity:
    raw_sha256: str
    file_identity_sha256: str


@dataclass(frozen=True)
class AuditRequest:
    run_id: str
    deployment_id: str
    policy_generation: int
    policy_sha256: str
    connection_id: int
    repository_id: int
    project_id: int
    provider: str
    provider_instance: str
    external_project_id: str | None
    external_repository_id: str
    repository_path: str
    remote: str
    ref: str
    binding_sha256: str
    checkpoint_ref: str | None
    checkpoint_sha: str | None
    work_present: bool
    binding_config_sha256: str
    mirror_config_sha256: str
    binding_config_identity_sha256: str
    mirror_config_identity_sha256: str


@dataclass(frozen=True)
class AuditPolicy:
    deployment_id: str
    generation: int
    connection_ids: frozenset[int]
    sha256: str


def _unique_pairs(values: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in values:
        if key in result:
            raise AuditStateError("policy_unavailable")
        result[key] = value
    return result


def parse_policy(raw: bytes) -> AuditPolicy:
    """Bind one enabled deployment and its canonical configured ID set."""
    try:
        if not 0 < len(raw) <= 4096:
            raise AuditStateError("policy_unavailable")
        data = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_pairs)
        if (not isinstance(data, dict)
                or set(data) != {"version", "enabled", "deployment_id", "generation", "connection_ids"}
                or type(data["version"]) is not int or data["version"] != 1
                or data["enabled"] is not True):
            raise AuditStateError("policy_unavailable")
        _uuid4(data["deployment_id"])
        _signed_db_id(data["generation"])
        values = data["connection_ids"]
        if (not isinstance(values, list) or not 1 <= len(values) <= 32
                or any(type(value) is not int or not 0 < value <= MAX_DB_ID for value in values)
                or values != sorted(set(values))):
            raise AuditStateError("policy_unavailable")
        return AuditPolicy(data["deployment_id"], data["generation"],
                           frozenset(values), hashlib.sha256(raw).hexdigest())
    except (KeyError, ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise AuditStateError("policy_unavailable") from exc


def load_policy(path: Path = POLICY_PATH) -> AuditPolicy:
    """Read an exact root-owned policy before any credential or provider I/O."""
    try:
        if not path.is_absolute() or ".." in path.parts or path.resolve(strict=True) != path:
            raise AuditStateError("policy_unavailable")
        for parent in path.parents:
            info = parent.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                    or info.st_mode & 0o022):
                raise AuditStateError("policy_unavailable")
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o644 or not 0 < info.st_size <= 4096):
            raise AuditStateError("policy_unavailable")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            if not _same_file(info, os.fstat(fd)):
                raise AuditStateError("policy_unavailable")
            raw = os.read(fd, 4097)
            if len(raw) != info.st_size or not _same_file(info, os.fstat(fd)):
                raise AuditStateError("policy_unavailable")
        finally:
            os.close(fd)
        return parse_policy(raw)
    except (OSError, ValueError, OverflowError) as exc:
        raise AuditStateError("policy_unavailable") from exc


def _u64(value: object, *, positive: bool = False) -> bytes:
    if type(value) is not int or not (1 if positive else 0) <= value < 2**64:
        raise AuditStateError("request_invalid")
    return value.to_bytes(8, "big")


def _signed_db_id(value: object) -> bytes:
    if type(value) is not int or not 0 < value <= MAX_DB_ID:
        raise AuditStateError("request_invalid")
    return _u64(value)


def _uuid4(value: object) -> bytes:
    if not isinstance(value, str):
        raise AuditStateError("request_invalid")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise AuditStateError("request_invalid") from exc
    if parsed.version != 4 or str(parsed) != value:
        raise AuditStateError("request_invalid")
    return parsed.bytes


def _hex(value: object, pattern: re.Pattern[str], size: int) -> bytes:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise AuditStateError("request_invalid")
    raw = bytes.fromhex(value)
    if len(raw) != size or (size == 20 and not any(raw)):
        raise AuditStateError("request_invalid")
    return raw


def _string(value: object) -> bytes:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise AuditStateError("request_invalid")
    try:
        raw = value.encode("utf-8", "strict")
    except UnicodeEncodeError as exc:
        raise AuditStateError("request_invalid") from exc
    if len(raw) > MAX_STRING_BYTES:
        raise AuditStateError("request_invalid")
    return raw


def canonical_request_bytes(request: AuditRequest) -> bytes:
    """Encode the fixed 22-field, typed request without implicit coercion."""
    if type(request) is not AuditRequest:
        raise AuditStateError("request_invalid")
    if request.provider not in PROVIDERS or not REF.fullmatch(request.ref):
        raise AuditStateError("request_invalid")
    from tools import git_host_sync_provider_head as provider_head

    try:
        provider_head._check_ref(request.ref)
    except provider_head.readback.ReadbackError as exc:
        raise AuditStateError("request_invalid") from exc
    if (request.checkpoint_ref is None) != (request.checkpoint_sha is None):
        raise AuditStateError("request_invalid")
    if request.checkpoint_ref is not None and request.checkpoint_ref != request.ref:
        raise AuditStateError("request_invalid")
    values: tuple[tuple[bytes, bytes], ...] = (
        (b"V", _uuid4(request.run_id)),
        (b"V", _uuid4(request.deployment_id)),
        (b"U", _signed_db_id(request.policy_generation)),
        (b"H", _hex(request.policy_sha256, HEX_256, 32)),
        (b"U", _signed_db_id(request.connection_id)),
        (b"U", _signed_db_id(request.repository_id)),
        (b"U", _signed_db_id(request.project_id)),
        (b"S", _string(request.provider)),
        (b"S", _string(request.provider_instance)),
        (b"N", b"") if request.external_project_id is None else (b"S", _string(request.external_project_id)),
        (b"S", _string(request.external_repository_id)),
        (b"S", _string(request.repository_path)),
        (b"S", _string(request.remote)),
        (b"S", _string(request.ref)),
        (b"H", _hex(request.binding_sha256, HEX_256, 32)),
        (b"N", b"") if request.checkpoint_ref is None else (b"S", _string(request.checkpoint_ref)),
        (b"N", b"") if request.checkpoint_sha is None else (b"O", _hex(request.checkpoint_sha, HEX_160, 20)),
        (b"B", b"\x01" if request.work_present else b"\x00"),
        (b"H", _hex(request.binding_config_sha256, HEX_256, 32)),
        (b"H", _hex(request.mirror_config_sha256, HEX_256, 32)),
        (b"H", _hex(request.binding_config_identity_sha256, HEX_256, 32)),
        (b"H", _hex(request.mirror_config_identity_sha256, HEX_256, 32)),
    )
    if type(request.work_present) is not bool or len(values) != 22:
        raise AuditStateError("request_invalid")
    encoded = bytearray(DOMAIN)
    encoded.extend(len(values).to_bytes(2, "big"))
    for number, (kind, raw) in enumerate(values, 1):
        encoded.extend(number.to_bytes(2, "big"))
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return bytes(encoded)


def request_fingerprint(request: AuditRequest) -> str:
    return hashlib.sha256(canonical_request_bytes(request)).hexdigest()


def file_identity_sha256(info: os.stat_result) -> str:
    fields = (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode,
              info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return hashlib.sha256(FILE_IDENTITY_DOMAIN + b"".join(_u64(v) for v in fields)).hexdigest()


def _same_file(left: os.stat_result, right: os.stat_result) -> bool:
    return file_identity_sha256(left) == file_identity_sha256(right)


def capture_config_identity(path: Path, *, owner_uid: int | None = None) -> ConfigIdentity:
    """Hash a bounded owner-only config through a stable directory descriptor."""
    if not path.is_absolute() or ".." in path.parts or path.name in ("", ".", ".."):
        raise AuditStateError("config_unavailable")
    uid = os.geteuid() if owner_uid is None else owner_uid
    if type(uid) is not int or uid <= 0:
        raise AuditStateError("config_unavailable")
    directory_fd = -1
    file_fd = -1
    try:
        directory_before = path.parent.lstat()
        if (not stat.S_ISDIR(directory_before.st_mode) or directory_before.st_uid != uid
                or stat.S_IMODE(directory_before.st_mode) != 0o700
                or path.parent.resolve(strict=True) != path.parent):
            raise AuditStateError("config_unavailable")
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        if not _same_file(directory_before, os.fstat(directory_fd)):
            raise AuditStateError("config_unavailable")
        before = os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
        file_fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory_fd)
        opened = os.fstat(file_fd)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != uid
                or stat.S_IMODE(opened.st_mode) != 0o600 or opened.st_nlink != 1
                or not 0 < opened.st_size <= MAX_CONFIG_BYTES or not _same_file(before, opened)):
            raise AuditStateError("config_unavailable")
        raw = os.read(file_fd, MAX_CONFIG_BYTES + 1)
        after = os.fstat(file_fd)
        at_path = os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
        if (len(raw) != opened.st_size or not _same_file(opened, after)
                or not _same_file(opened, at_path)
                or not _same_file(directory_before, os.fstat(directory_fd))
                or not _same_file(directory_before, path.parent.lstat())):
            raise AuditStateError("config_unavailable")
        return ConfigIdentity(hashlib.sha256(raw).hexdigest(), file_identity_sha256(opened))
    except (OSError, ValueError, OverflowError) as exc:
        raise AuditStateError("config_unavailable") from exc
    finally:
        if file_fd >= 0:
            os.close(file_fd)
        if directory_fd >= 0:
            os.close(directory_fd)


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _checked_regular(path: Path, uid: int) -> None:
    try:
        info = path.lstat()
    except OSError as exc:
        raise AuditStateError("state_unavailable") from exc
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600):
        raise AuditStateError("state_unavailable")


def _checked_directory(path: Path, uid: int) -> None:
    try:
        info = path.lstat()
    except OSError as exc:
        raise AuditStateError("state_unavailable") from exc
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise AuditStateError("state_unavailable")


def _read_file(path: Path, uid: int, limit: int) -> bytes:
    _checked_regular(path, uid)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or info.st_size > limit):
            raise AuditStateError("state_unavailable")
        result = os.read(fd, limit + 1)
        if len(result) != info.st_size or len(result) > limit:
            raise AuditStateError("state_unavailable")
        return result
    finally:
        os.close(fd)


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_json(path: Path, value: dict[str, object], uid: int) -> None:
    _checked_directory(path.parent, uid)
    temporary = path.with_name("." + path.name + "." + uuid.uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            raw = _json_bytes(value) + b"\n"
            if len(raw) > 4096 or os.write(fd, raw) != len(raw):
                raise AuditStateError("state_unavailable")
            os.fsync(fd)
        finally:
            os.close(fd)
        if path.exists():
            _checked_regular(path, uid)
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        if temporary.exists():
            temporary.unlink()


@dataclass(frozen=True)
class Reservation:
    run_id: str
    fingerprint: str
    deployment_id: str
    policy_generation: int
    connection_id: int
    repository_id: int
    wall_ns: int
    monotonic_ns: int
    boot_id: str
    sequence: int
    replayed: bool


class ReservationLedger:
    """Append-only budget core; socket and peer authorization live in the service."""

    def __init__(self, root: Path, deployment_id: str, *, owner_uid: int | None = None,
                 require_root_parent: bool = True) -> None:
        self.root = root
        self.deployment_id = deployment_id
        self.owner_uid = os.geteuid() if owner_uid is None else owner_uid
        self.require_root_parent = require_root_parent
        _uuid4(deployment_id)
        if not root.is_absolute() or ".." in root.parts or self.owner_uid <= 0:
            raise AuditStateError("state_unavailable")
        if require_root_parent:
            try:
                if root.parent.resolve(strict=True) != root.parent:
                    raise AuditStateError("state_unavailable")
                for parent in root.parents:
                    info = parent.lstat()
                    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                            or info.st_mode & 0o022):
                        raise AuditStateError("state_unavailable")
            except OSError as exc:
                raise AuditStateError("state_unavailable") from exc

    def provision_empty(self) -> None:
        """Create a new ledger only while the caller controls an empty state root."""
        try:
            if not self.root.exists():
                self.root.mkdir(mode=0o700)
            _checked_directory(self.root, self.owner_uid)
            if any(self.root.iterdir()):
                raise AuditStateError("state_unavailable")
            for name in ("connections", "runs", "resolutions"):
                (self.root / name).mkdir(mode=0o700)
            for name in ("ledger.jsonl", "global.lock"):
                fd = os.open(self.root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            _sync_directory(self.root)
        except (OSError, ValueError) as exc:
            raise AuditStateError("state_unavailable") from exc

    def _check_root(self) -> None:
        _checked_directory(self.root, self.owner_uid)
        _checked_directory(self.root / "connections", self.owner_uid)
        _checked_directory(self.root / "runs", self.owner_uid)
        _checked_directory(self.root / "resolutions", self.owner_uid)
        _checked_regular(self.root / "ledger.jsonl", self.owner_uid)
        _checked_regular(self.root / "global.lock", self.owner_uid)

    @contextmanager
    def _locks(self, connection_id: int) -> Iterator[None]:
        self._check_root()
        global_fd = os.open(self.root / "global.lock", os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        connection_fd = -1
        try:
            fcntl.flock(global_fd, fcntl.LOCK_EX)
            lock_path = self.root / "connections" / f"{connection_id}.lock"
            if not lock_path.exists():
                try:
                    created = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                except FileExistsError:
                    pass
                else:
                    os.close(created)
                    _sync_directory(lock_path.parent)
            _checked_regular(lock_path, self.owner_uid)
            connection_fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
            fcntl.flock(connection_fd, fcntl.LOCK_EX)
            yield
        finally:
            if connection_fd >= 0:
                fcntl.flock(connection_fd, fcntl.LOCK_UN)
                os.close(connection_fd)
            fcntl.flock(global_fd, fcntl.LOCK_UN)
            os.close(global_fd)

    def _entries(self) -> list[dict[str, object]]:
        raw = _read_file(self.root / "ledger.jsonl", self.owner_uid, MAX_LEDGER_BYTES)
        entries: list[dict[str, object]] = []
        prior = "0" * 64
        seen: set[str] = set()
        if raw and not raw.endswith(b"\n"):
            raise AuditStateError("ledger_corrupt")
        try:
            for line in raw.splitlines():
                entry = json.loads(line)
                if not isinstance(entry, dict) or set(entry) != {
                    "sequence", "previous_sha256", "entry_sha256", "run_id", "fingerprint",
                    "deployment_id", "policy_generation", "connection_id", "wall_ns",
                    "repository_id", "monotonic_ns", "boot_id", "reserved_gets",
                }:
                    raise AuditStateError("ledger_corrupt")
                digest = entry.pop("entry_sha256")
                expected = hashlib.sha256(_json_bytes(entry)).hexdigest()
                if (digest != expected or line != _json_bytes({**entry, "entry_sha256": digest})
                        or entry["sequence"] != len(entries) + 1
                        or entry["previous_sha256"] != prior
                        or entry["deployment_id"] != self.deployment_id
                        or entry["reserved_gets"] != 3
                        or entry["run_id"] in seen):
                    raise AuditStateError("ledger_corrupt")
                _uuid4(entry["run_id"])
                _uuid4(entry["boot_id"])
                _hex(entry["fingerprint"], HEX_256, 32)
                for key in ("sequence", "policy_generation", "connection_id", "repository_id",
                            "wall_ns", "monotonic_ns"):
                    _u64(entry[key], positive=True)
                if entries and entry["wall_ns"] < entries[-1]["wall_ns"]:
                    raise AuditStateError("ledger_corrupt")
                entry["entry_sha256"] = digest
                entries.append(entry)
                seen.add(entry["run_id"])
                prior = digest
        except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
            raise AuditStateError("ledger_corrupt") from exc
        return entries

    def reserve(self, request: AuditRequest, *, wall_ns: int, monotonic_ns: int,
                boot_id: str, configured_connection_ids: frozenset[int]) -> Reservation:
        """Spend three GET units before any provider call; never refund on failure."""
        if type(request) is not AuditRequest:
            raise AuditStateError("reservation_invalid")
        try:
            for value in (request.policy_generation, request.connection_id,
                          request.repository_id, request.project_id):
                _signed_db_id(value)
        except AuditStateError as exc:
            raise AuditStateError("reservation_invalid") from exc
        fingerprint = request_fingerprint(request)
        if (request.deployment_id != self.deployment_id
                or type(configured_connection_ids) is not frozenset
                or not 1 <= len(configured_connection_ids) <= 32
                or request.connection_id not in configured_connection_ids
                or any(type(value) is not int or not 0 < value <= MAX_DB_ID
                       for value in configured_connection_ids)
                or type(wall_ns) is not int
                or type(monotonic_ns) is not int or wall_ns <= 0 or monotonic_ns <= 0):
            raise AuditStateError("reservation_invalid")
        _uuid4(boot_id)
        with self._locks(request.connection_id):
            entries = self._entries()
            self._verify_all_states(entries)
            for entry in entries:
                if entry["run_id"] == request.run_id:
                    if (entry["fingerprint"] != fingerprint or entry["connection_id"] != request.connection_id
                            or entry["repository_id"] != request.repository_id
                            or entry["deployment_id"] != self.deployment_id
                            or entry["policy_generation"] != request.policy_generation):
                        raise AuditStateError("run_id_conflict")
                    state = self._read_run(request.run_id)
                    if state["fingerprint"] != fingerprint or state["sequence"] != entry["sequence"]:
                        raise AuditStateError("state_unavailable")
                    return Reservation(request.run_id, fingerprint, self.deployment_id,
                                       request.policy_generation, request.connection_id, request.repository_id,
                                       entry["wall_ns"], entry["monotonic_ns"], entry["boot_id"],
                                       entry["sequence"], True)
            if entries:
                last = entries[-1]
                if (last["policy_generation"] != request.policy_generation or wall_ns < last["wall_ns"]):
                    raise AuditStateError("reservation_paused")
                if last["boot_id"] != boot_id and wall_ns - last["wall_ns"] < DAY_NS:
                    raise AuditStateError("reservation_paused")
            recent = [e for e in entries if wall_ns - e["wall_ns"] < DAY_NS]
            same = [e for e in recent if e["connection_id"] == request.connection_id]
            if len(same) >= 4 or len(recent) * 3 + 3 > 384:
                raise AuditStateError("budget_exhausted")
            prior = next((e for e in reversed(entries) if e["connection_id"] == request.connection_id), None)
            if prior is not None:
                self._verify_connection_state(prior)
                if (wall_ns - prior["wall_ns"] < SIX_HOURS_NS or
                    (prior["boot_id"] == boot_id and monotonic_ns - prior["monotonic_ns"] < SIX_HOURS_NS)):
                    raise AuditStateError("rate_limited")
            entry: dict[str, object] = {
                "sequence": len(entries) + 1, "previous_sha256": entries[-1]["entry_sha256"] if entries else "0" * 64,
                "run_id": request.run_id, "fingerprint": fingerprint,
                "deployment_id": self.deployment_id, "policy_generation": request.policy_generation,
                "connection_id": request.connection_id, "repository_id": request.repository_id,
                "wall_ns": wall_ns,
                "monotonic_ns": monotonic_ns, "boot_id": boot_id, "reserved_gets": 3,
            }
            entry["entry_sha256"] = hashlib.sha256(_json_bytes(entry)).hexdigest()
            line = _json_bytes(entry) + b"\n"
            fd = os.open(self.root / "ledger.jsonl", os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                if os.write(fd, line) != len(line):
                    raise AuditStateError("state_unavailable")
                os.fsync(fd)
            finally:
                os.close(fd)
            state = {"run_id": request.run_id, "fingerprint": fingerprint,
                     "deployment_id": self.deployment_id, "policy_generation": request.policy_generation,
                     "connection_id": request.connection_id, "repository_id": request.repository_id,
                     "sequence": entry["sequence"],
                     "status": "inflight"}
            _atomic_json(self.root / "runs" / f"{request.run_id}.json", state, self.owner_uid)
            _atomic_json(self.root / "connections" / f"{request.connection_id}.json", state, self.owner_uid)
            return Reservation(request.run_id, fingerprint, self.deployment_id,
                               request.policy_generation, request.connection_id, request.repository_id,
                               wall_ns, monotonic_ns,
                               boot_id, entry["sequence"], False)

    def _read_run(self, run_id: str) -> dict[str, object]:
        try:
            value = json.loads(_read_file(self.root / "runs" / f"{run_id}.json", self.owner_uid, 4096))
            if not isinstance(value, dict):
                raise AuditStateError("state_unavailable")
            return value
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise AuditStateError("state_unavailable") from exc

    def _exact_state(self, run_id: str, fingerprint: str) -> tuple[dict[str, object], dict[str, object]]:
        _uuid4(run_id)
        _hex(fingerprint, HEX_256, 32)
        hint = self._read_run(run_id)
        connection_id = hint.get("connection_id")
        if type(connection_id) is not int or not 0 < connection_id < 2**63:
            raise AuditStateError("state_unavailable")
        with self._locks(connection_id):
            entries = self._entries()
            self._verify_all_states(entries)
            entry = next((item for item in entries if item["run_id"] == run_id), None)
            state = self._read_run(run_id)
            if (entry is None or state["connection_id"] != connection_id
                    or state["fingerprint"] != fingerprint
                    or entry["fingerprint"] != fingerprint):
                raise AuditStateError("run_id_conflict")
            return entry, state

    def exact_status(self, run_id: str, fingerprint: str) -> dict[str, object]:
        """Expose only one verified nonsecret state to the broker status socket."""
        _entry, state = self._exact_state(run_id, fingerprint)
        return state.copy()

    def _transition(self, run_id: str, fingerprint: str, *, allowed: frozenset[str],
                    target: str, db_result: dict[str, object] | None = None) -> dict[str, object]:
        _uuid4(run_id)
        _hex(fingerprint, HEX_256, 32)
        hint = self._read_run(run_id)
        connection_id = hint.get("connection_id")
        if type(connection_id) is not int or not 0 < connection_id < 2**63:
            raise AuditStateError("state_unavailable")
        with self._locks(connection_id):
            entries = self._entries()
            self._verify_all_states(entries)
            entry = next((item for item in entries if item["run_id"] == run_id), None)
            state = self._read_run(run_id)
            if (entry is None or entry["fingerprint"] != fingerprint
                    or state["fingerprint"] != fingerprint
                    or state["connection_id"] != connection_id
                    or state["status"] not in allowed):
                raise AuditStateError("state_unavailable")
            if target in {"completed", "aborted"}:
                if (not isinstance(db_result, dict)
                        or db_result.get("status") != ("committed" if target == "completed" else "aborted")
                        or db_result.get("run_id") != run_id
                        or db_result.get("request_fingerprint") != fingerprint
                        or (target == "completed" and
                            (db_result.get("connection_id") != connection_id
                             or db_result.get("repository_id") != entry["repository_id"]
                             or db_result.get("authoritative") is not False))):
                    raise AuditStateError("receipt_invalid")
            if state["status"] == target:
                return state.copy()
            latest = next(item for item in reversed(entries)
                          if item["connection_id"] == connection_id)
            if latest["sequence"] != entry["sequence"]:
                raise AuditStateError("state_unavailable")
            next_state = {**state, "status": target}
            _atomic_json(self.root / "runs" / f"{run_id}.json", next_state, self.owner_uid)
            _atomic_json(self.root / "connections" / f"{connection_id}.json", next_state, self.owner_uid)
            self._verify_connection_state(entry, allow_inflight=True)
            return next_state.copy()

    def request_abort(self, run_id: str, fingerprint: str) -> dict[str, object]:
        return self._transition(run_id, fingerprint,
                                allowed=frozenset({"inflight", "abort_requested"}),
                                target="abort_requested")

    def record_resolution_intent(self, run_id: str, fingerprint: str,
                                 actor: str, evidence_sha256: str) -> dict[str, object]:
        """Fsync an immutable operator/evidence reference before requesting abort."""
        _uuid4(run_id)
        _hex(fingerprint, HEX_256, 32)
        if (not isinstance(actor, str) or ACTOR.fullmatch(actor) is None
                or not isinstance(evidence_sha256, str)
                or HEX_256.fullmatch(evidence_sha256) is None):
            raise AuditStateError("resolution_invalid")
        hint = self._read_run(run_id)
        connection_id = hint.get("connection_id")
        if type(connection_id) is not int or not 0 < connection_id < 2**63:
            raise AuditStateError("state_unavailable")
        with self._locks(connection_id):
            entries = self._entries()
            self._verify_all_states(entries)
            state = self._read_run(run_id)
            if (state["fingerprint"] != fingerprint or state["connection_id"] != connection_id
                    or state["status"] not in {"inflight", "abort_requested"}):
                raise AuditStateError("state_unavailable")
            path = self.root / "resolutions" / f"{run_id}.json"
            if path.exists():
                existing = self._read_resolution(path)
                if (existing["fingerprint"] != fingerprint or existing["actor"] != actor
                        or existing["evidence_sha256"] != evidence_sha256):
                    raise AuditStateError("resolution_invalid")
                return existing
            body: dict[str, object] = {
                "run_id": run_id, "fingerprint": fingerprint,
                "actor": actor, "evidence_sha256": evidence_sha256,
                "recorded_wall_ns": time.time_ns(),
            }
            record = {**body, "record_sha256": hashlib.sha256(_json_bytes(body)).hexdigest()}
            raw = _json_bytes(record) + b"\n"
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                     os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                try:
                    if os.write(descriptor, raw) != len(raw):
                        raise AuditStateError("state_unavailable")
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
                _sync_directory(path.parent)
            except OSError as exc:
                raise AuditStateError("state_unavailable") from exc
            return self._read_resolution(path)

    def _read_resolution(self, path: Path) -> dict[str, object]:
        try:
            raw = _read_file(path, self.owner_uid, 4096)
            record = json.loads(raw)
            if (not isinstance(record, dict) or set(record) != {
                    "run_id", "fingerprint", "actor", "evidence_sha256",
                    "recorded_wall_ns", "record_sha256"}):
                raise AuditStateError("resolution_invalid")
            body = {key: value for key, value in record.items() if key != "record_sha256"}
            if (raw != _json_bytes(record) + b"\n"
                    or record["record_sha256"] != hashlib.sha256(_json_bytes(body)).hexdigest()
                    or path.name != f'{record["run_id"]}.json'
                    or not ACTOR.fullmatch(record["actor"])
                    or not HEX_256.fullmatch(record["fingerprint"])
                    or not HEX_256.fullmatch(record["evidence_sha256"])
                    or type(record["recorded_wall_ns"]) is not int
                    or record["recorded_wall_ns"] <= 0):
                raise AuditStateError("resolution_invalid")
            return record
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError) as exc:
            raise AuditStateError("resolution_invalid") from exc

    def mark_completed(self, run_id: str, fingerprint: str,
                       db_receipt: dict[str, object]) -> dict[str, object]:
        return self._transition(run_id, fingerprint,
                                allowed=frozenset({"inflight", "abort_requested", "completed"}),
                                target="completed", db_result=db_receipt)

    def mark_aborted(self, run_id: str, fingerprint: str,
                     db_receipt: dict[str, object]) -> dict[str, object]:
        return self._transition(run_id, fingerprint,
                                allowed=frozenset({"abort_requested", "aborted"}),
                                target="aborted", db_result=db_receipt)

    def _verify_all_states(self, entries: list[dict[str, object]]) -> None:
        latest: dict[int, dict[str, object]] = {}
        expected_runs: set[str] = set()
        for entry in entries:
            run_id = entry["run_id"]
            expected_runs.add(run_id)
            latest[entry["connection_id"]] = entry
            state = self._read_run(run_id)
            if (set(state) != {"run_id", "fingerprint", "deployment_id", "policy_generation",
                               "connection_id", "repository_id", "sequence", "status"}
                    or any(state[key] != entry[key] for key in (
                        "run_id", "fingerprint", "deployment_id", "policy_generation",
                        "connection_id", "repository_id", "sequence"))
                    or state["status"] not in {"inflight", "abort_requested", "completed", "aborted"}):
                raise AuditStateError("state_unavailable")
        actual_runs = {path.name for path in (self.root / "runs").iterdir()}
        actual_connections = {path.name for path in (self.root / "connections").glob("*.json")}
        actual_resolutions = {path.name for path in (self.root / "resolutions").iterdir()}
        if (actual_runs != {f"{run_id}.json" for run_id in expected_runs}
                or actual_connections != {f"{key}.json" for key in latest}):
            raise AuditStateError("state_unavailable")
        if not actual_resolutions <= {f"{run_id}.json" for run_id in expected_runs}:
            raise AuditStateError("state_unavailable")
        for name in actual_resolutions:
            resolution = self._read_resolution(self.root / "resolutions" / name)
            matching = next(entry for entry in entries if entry["run_id"] == resolution["run_id"])
            if resolution["fingerprint"] != matching["fingerprint"]:
                raise AuditStateError("state_unavailable")
        for entry in latest.values():
            self._verify_connection_state(entry, allow_inflight=True)

    def _verify_connection_state(self, entry: dict[str, object], *, allow_inflight: bool = False) -> None:
        path = self.root / "connections" / f"{entry['connection_id']}.json"
        try:
            state = json.loads(_read_file(path, self.owner_uid, 4096))
            run = self._read_run(entry["run_id"])
            if (not isinstance(state, dict) or state != run
                    or set(state) != {"run_id", "fingerprint", "deployment_id", "policy_generation",
                                          "connection_id", "repository_id", "sequence", "status"}
                    or state["sequence"] != entry["sequence"]
                    or state["fingerprint"] != entry["fingerprint"]
                    or state["run_id"] != entry["run_id"]
                    or state["deployment_id"] != entry["deployment_id"]
                    or state["policy_generation"] != entry["policy_generation"]
                    or state["connection_id"] != entry["connection_id"]
                    or state["repository_id"] != entry["repository_id"]
                    or state["status"] not in ({"completed", "aborted", "inflight", "abort_requested"}
                                                    if allow_inflight else {"completed", "aborted"})):
                raise AuditStateError("state_unavailable")
        except (KeyError, ValueError, UnicodeError, RecursionError) as exc:
            raise AuditStateError("state_unavailable") from exc


def _broker_receipt(script: str, argv: list[str]) -> dict[str, object]:
    from tools import git_host_rails_broker_client as broker

    try:
        return broker.call(script, argv, timeout=60,
                           output_limit=8192 if script == "audit_receipt" else 2048)
    except broker.BrokerError as exc:
        raise AuditStateError("bridge_unavailable") from exc


def _broker_release(run_id: str, fingerprint: str) -> dict[str, object]:
    from tools import git_host_rails_broker_client as broker

    try:
        return broker.release_terminal(run_id, fingerprint)
    except broker.BrokerError as exc:
        raise AuditStateError("release_unavailable") from exc


class StateCoordinator:
    """Authorize one nonsecret request before any broker or provider operation."""

    def __init__(self, ledger: ReservationLedger, *,
                 policy_loader: Callable[[], AuditPolicy] = load_policy,
                 broker_call: Callable[[str, list[str]], dict[str, object]] = _broker_receipt,
                 release_call: Callable[[str, str], dict[str, object]] = _broker_release,
                 clock: Callable[[], tuple[int, int, str]] | None = None) -> None:
        self.ledger = ledger
        self.policy_loader = policy_loader
        self.broker_call = broker_call
        self.release_call = release_call
        self.clock = clock or self._clock

    @staticmethod
    def _clock() -> tuple[int, int, str]:
        return time.time_ns(), time.monotonic_ns(), Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    def _request(self, data: object) -> tuple[AuditPolicy, AuditRequest, str]:
        if not isinstance(data, dict) or set(data) != {field.name for field in fields(AuditRequest)}:
            raise AuditStateError("request_invalid")
        try:
            request = AuditRequest(**data)
            fingerprint = request_fingerprint(request)
            policy = self.policy_loader()
        except (TypeError, KeyError) as exc:
            raise AuditStateError("request_invalid") from exc
        if (type(policy) is not AuditPolicy
                or policy.deployment_id != request.deployment_id
                or policy.generation != request.policy_generation
                or policy.sha256 != request.policy_sha256
                or request.connection_id not in policy.connection_ids
                or self.ledger.deployment_id != request.deployment_id):
            raise AuditStateError("policy_changed")
        return policy, request, fingerprint

    def reserve(self, data: object) -> dict[str, object]:
        policy, request, fingerprint = self._request(data)
        wall_ns, monotonic_ns, boot_id = self.clock()
        reservation = self.ledger.reserve(request, wall_ns=wall_ns,
                                          monotonic_ns=monotonic_ns, boot_id=boot_id,
                                          configured_connection_ids=policy.connection_ids)
        if reservation.fingerprint != fingerprint:
            raise AuditStateError("state_unavailable")
        state = self.ledger.exact_status(request.run_id, fingerprint)
        return {"status": "existing" if reservation.replayed else "reserved",
                "run_id": request.run_id, "request_fingerprint": fingerprint,
                "connection_id": request.connection_id, "repository_id": request.repository_id,
                "sequence": reservation.sequence, "state": state["status"]}

    def broker_status(self, run_id: str, fingerprint: str) -> dict[str, object]:
        state = self.ledger.exact_status(run_id, fingerprint)
        return {"status": state["status"], "run_id": run_id,
                "request_fingerprint": fingerprint,
                "deployment_id": state["deployment_id"],
                "policy_generation": state["policy_generation"],
                "connection_id": state["connection_id"],
                "repository_id": state["repository_id"]}

    def committed_receipt(self, data: object) -> dict[str, object]:
        _policy, request, fingerprint = self._request(data)
        state = self.ledger.exact_status(request.run_id, fingerprint)
        if (state["connection_id"] != request.connection_id
                or state["repository_id"] != request.repository_id
                or state["status"] not in {"inflight", "abort_requested", "completed"}):
            raise AuditStateError("state_unavailable")
        result = self.broker_call("audit_receipt", [
            "receipt", request.run_id, fingerprint, request.deployment_id,
            str(request.policy_generation),
        ])
        self.ledger.mark_completed(request.run_id, fingerprint, result)
        self._release(request.run_id, fingerprint)
        return result

    def manual_abort(self, run_id: str, fingerprint: str,
                     actor: str, evidence_sha256: str) -> dict[str, object]:
        """Keep the operator intent even if child proof or DB outcome is uncertain."""
        self.ledger.record_resolution_intent(run_id, fingerprint, actor, evidence_sha256)
        state = self.ledger.request_abort(run_id, fingerprint)
        result = self.broker_call("audit_abort", [
            "abort", run_id, fingerprint, state["deployment_id"],
            str(state["policy_generation"]), str(state["repository_id"]),
        ])
        self.ledger.mark_aborted(run_id, fingerprint, result)
        self._release(run_id, fingerprint)
        return result

    def _release(self, run_id: str, fingerprint: str) -> None:
        state = self.ledger.exact_status(run_id, fingerprint)
        if state["status"] not in {"completed", "aborted"}:
            raise AuditStateError("release_unavailable")
        result = self.release_call(run_id, fingerprint)
        if result != {"status": "released", "run_id": run_id,
                       "request_fingerprint": fingerprint}:
            raise AuditStateError("release_unavailable")


class StateService:
    """Route each exact operation only from its dedicated Unix-socket peer."""

    def __init__(self, coordinator: StateCoordinator) -> None:
        self.coordinator = coordinator

    def dispatch(self, role: str, request: object) -> dict[str, object]:
        if not isinstance(request, dict) or not isinstance(request.get("operation"), str):
            raise AuditStateError("request_invalid")
        operation = request["operation"]
        if role == "worker" and operation in {"reserve", "commit", "replay"}:
            if set(request) != {"operation", "request"}:
                raise AuditStateError("request_invalid")
            if operation == "reserve":
                return self.coordinator.reserve(request["request"])
            return self.coordinator.committed_receipt(request["request"])
        if role == "broker" and operation == "status_final":
            if set(request) != {"operation", "run_id", "fingerprint", "policy_sha256"}:
                raise AuditStateError("request_invalid")
            state = self.coordinator.broker_status(request["run_id"], request["fingerprint"])
            active = self.coordinator.policy_loader()
            if (state["status"] != "inflight" or not isinstance(request["policy_sha256"], str)
                    or type(active) is not AuditPolicy or active.sha256 != request["policy_sha256"]
                    or active.deployment_id != state["deployment_id"]
                    or active.generation != state["policy_generation"]
                    or state["connection_id"] not in active.connection_ids):
                raise AuditStateError("state_unavailable")
            return state
        if role == "broker" and operation == "status_abort":
            if set(request) != {"operation", "run_id", "fingerprint"}:
                raise AuditStateError("request_invalid")
            state = self.coordinator.broker_status(request["run_id"], request["fingerprint"])
            if state["status"] != "abort_requested":
                raise AuditStateError("state_unavailable")
            return state
        if role == "broker" and operation == "status_terminal":
            if set(request) != {"operation", "run_id", "fingerprint"}:
                raise AuditStateError("request_invalid")
            state = self.coordinator.broker_status(request["run_id"], request["fingerprint"])
            if state["status"] not in {"completed", "aborted"}:
                raise AuditStateError("state_unavailable")
            return state
        if role == "admin" and operation == "abort":
            if set(request) != {"operation", "run_id", "fingerprint", "actor", "evidence_sha256"}:
                raise AuditStateError("request_invalid")
            return self.coordinator.manual_abort(request["run_id"], request["fingerprint"],
                                                 request["actor"], request["evidence_sha256"])
        raise AuditStateError("request_invalid")


def _socket_identity(path: Path, ipc_gid: int) -> tuple[int, int]:
    """Pin a root-created socket and its parent before and after connect."""
    try:
        if path not in SOCKETS.values() or path.parent.resolve(strict=True) != SOCKET_ROOT:
            raise AuditStateError("socket_unavailable")
        parent = SOCKET_ROOT.lstat()
        item = path.lstat()
        if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0
                or parent.st_gid != ipc_gid or stat.S_IMODE(parent.st_mode) != 0o750
                or not stat.S_ISSOCK(item.st_mode) or item.st_uid != 0
                or item.st_gid != ipc_gid or stat.S_IMODE(item.st_mode) != 0o660):
            raise AuditStateError("socket_unavailable")
        for ancestor in SOCKET_ROOT.parents:
            info = ancestor.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise AuditStateError("socket_unavailable")
        return item.st_dev, item.st_ino
    except OSError as exc:
        raise AuditStateError("socket_unavailable") from exc


def _recv_frame(connection: socket.socket, limit: int, expected_uid: int) -> bytes:
    """Reject ancillary descriptors and every nonmatching per-chunk credential."""
    data = bytearray()
    while True:
        chunk, controls, flags, _address = connection.recvmsg(
            min(4096, limit + 1 - len(data)), socket.CMSG_SPACE(12) + socket.CMSG_SPACE(4 * 4)
        )
        credentials = 0
        invalid = bool(flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC))
        for level, kind, value in controls:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                descriptors = array.array("i")
                width = descriptors.itemsize
                descriptors.frombytes(value[:len(value) // width * width])
                for descriptor in descriptors:
                    os.close(descriptor)
                invalid = True
            elif level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS and len(value) == 12:
                _pid, uid, _gid = struct.unpack("3i", value)
                credentials += 1
                invalid |= uid != expected_uid
            else:
                invalid = True
        if invalid or credentials != 1 or not chunk:
            raise AuditStateError("frame_invalid")
        data.extend(chunk)
        if len(data) > limit:
            raise AuditStateError("frame_invalid")
        if b"\n" in data:
            if data.count(b"\n") != 1 or not data.endswith(b"\n"):
                raise AuditStateError("frame_invalid")
            return bytes(data[:-1])


def call_state(role: str, request: dict[str, object]) -> dict[str, object]:
    """Use only the dedicated socket for the current nonroot caller UID."""
    from tools import git_host_rails_broker_client as broker

    policy = broker.load_policy()
    broker._check_source()
    expected = {"worker": policy.fetch_uid, "broker": policy.broker_uid,
                "admin": policy.resolver_uid}.get(role)
    if (policy.version != 2 or expected is None or os.geteuid() != expected
            or not isinstance(request, dict)):
        raise AuditStateError("socket_unavailable")
    path = SOCKETS[role]
    raw = _json_bytes(request) + b"\n"
    if len(raw) > MAX_STATE_REQUEST:
        raise AuditStateError("request_invalid")
    original = _socket_identity(path, policy.ipc_gid)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(65)
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            connection.connect(str(path))
            peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            # systemd creates the listener as root; the reply frame authenticates the resolver.
            if (struct.unpack("3i", peer)[1] != 0
                    or _socket_identity(path, policy.ipc_gid) != original):
                raise AuditStateError("socket_unavailable")
            connection.sendall(raw)
            payload = _recv_frame(connection, MAX_STATE_RESPONSE, policy.resolver_uid)
        response = json.loads(payload.decode("ascii"), object_pairs_hook=_unique_pairs)
        if not isinstance(response, dict) or set(response) not in ({"ok", "result"}, {"ok", "error"}):
            raise AuditStateError("frame_invalid")
        if response.get("ok") is not True or not isinstance(response.get("result"), dict):
            raise AuditStateError("state_unavailable")
        return response["result"]
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise AuditStateError("socket_unavailable") from exc


def _respond(connection: socket.socket, role: str, service: StateService,
             broker_policy: object) -> None:
    connection.settimeout(65)
    try:
        peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        _pid, uid, _gid = struct.unpack("3i", peer)
        allowed = {"worker": broker_policy.fetch_uid, "broker": broker_policy.broker_uid,
                   "admin": broker_policy.resolver_uid}[role]
        if uid != allowed:
            raise AuditStateError("peer_invalid")
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        raw = _recv_frame(connection, MAX_STATE_REQUEST, uid)
        request = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_pairs)
        result = service.dispatch(role, request)
        response = {"ok": True, "result": result}
    except (AuditStateError, OSError, ValueError, UnicodeError, TypeError, KeyError, RecursionError):
        response = {"ok": False, "error": "state_unavailable"}
    encoded = _json_bytes(response) + b"\n"
    if len(encoded) <= MAX_STATE_RESPONSE:
        try:
            connection.sendall(encoded)
        except OSError:
            pass


def _serve_connection(connection: socket.socket, role: str, service: StateService,
                      policy: object, admission: threading.BoundedSemaphore) -> bool:
    try:
        with connection:
            _respond(connection, role, service, policy)
        return True
    except Exception:
        return False
    finally:
        admission.release()


def _serve(listeners: dict[socket.socket, str], service: StateService,
           policy: object, *, stop: threading.Event | None = None,
           limits: dict[str, int] = ROLE_WORKERS,
           identities: dict[str, tuple[int, int]] | None = None) -> None:
    """Keep broker status responsive while an administrator waits on the broker."""
    if (len(listeners) != 3 or set(listeners.values()) != set(ROLE_WORKERS)
            or set(limits) != set(ROLE_WORKERS)
            or any(type(limit) is not int or limit <= 0 or limit > 8 for limit in limits.values())):
        raise AuditStateError("runtime_unavailable")
    admissions = {role: threading.BoundedSemaphore(limits[role]) for role in ROLE_WORKERS}
    pending: set[Future[bool]] = set()
    with ExitStack() as stack:
        executors = {role: stack.enter_context(ThreadPoolExecutor(max_workers=limits[role]))
                     for role in ROLE_WORKERS}
        while stop is None or not stop.is_set():
            for future in tuple(pending):
                if future.done():
                    pending.remove(future)
                    if future.result() is not True:
                        raise AuditStateError("runtime_unavailable")
            ready, _write, _error = select.select(tuple(listeners), (), (), 0.1 if stop else 60)
            for listener in ready:
                if (identities is not None
                        and _socket_identity(SOCKETS[listeners[listener]], policy.ipc_gid)
                        != identities[listeners[listener]]):
                    raise AuditStateError("socket_unavailable")
                connection, _address = listener.accept()
                role = listeners[listener]
                admission = admissions[role]
                if not admission.acquire(blocking=False):
                    connection.close()
                    continue
                pending.add(executors[role].submit(_serve_connection, connection, role,
                                                    service, policy, admission))
        for future in pending:
            if future.result() is not True:
                raise AuditStateError("runtime_unavailable")


def check_service_runtime(policy: object) -> None:
    """Require resolver UID, isolated Python and root-owned import paths."""
    from tools import git_host_rails_broker_client as broker
    from tools import git_host_rails_launcher as launcher

    root = Path(__file__).resolve().parents[1]
    if (not isinstance(policy, broker.Policy) or policy.version != 2
            or os.geteuid() != policy.resolver_uid or os.geteuid() == 0
            or not sys.flags.isolated or not sys.flags.no_site
            or os.getcwd() != str(root)
            or set(os.environ) - launcher.ALLOWED_SERVICE_ENV):
        raise AuditStateError("runtime_unavailable")
    try:
        for path in (root, Path(__file__), Path(sys.executable)):
            launcher._trusted_path(path, regular=path.is_file())
        for entry in sys.path:
            if not entry or not Path(entry).is_absolute():
                raise AuditStateError("runtime_unavailable")
            path = Path(entry)
            launcher._trusted_path(path if path.exists() else path.parent,
                                   regular=path.is_file())
        libc = ctypes.CDLL(None, use_errno=True)
        if (libc.prctl(launcher.PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0
                or libc.prctl(launcher.PR_SET_DUMPABLE, 0, 0, 0, 0) != 0):
            raise AuditStateError("runtime_unavailable")
        os.umask(0o077)
    except (OSError, launcher.LauncherError) as exc:
        raise AuditStateError("runtime_unavailable") from exc


def main() -> int:
    """Accept three root-created sockets; never create a weaker local fallback."""
    from tools import git_host_rails_broker_client as broker
    from tools import git_host_rails_launcher as launcher

    try:
        policy = broker.load_policy()
        broker._check_source()
        check_service_runtime(policy)
        if (policy.version != 2 or os.geteuid() != policy.resolver_uid or os.geteuid() == 0
                or sys.argv[1:] or os.environ.get("LISTEN_PID") != str(os.getpid())
                or os.environ.get("LISTEN_FDS") != "3"):
            raise AuditStateError("runtime_unavailable")
        audit_policy = load_policy()
        ledger = ReservationLedger(STATE_ROOT, audit_policy.deployment_id,
                                   owner_uid=policy.resolver_uid)
        ledger._check_root()
        service = StateService(StateCoordinator(ledger))
        listeners: dict[socket.socket, str] = {}
        identities: dict[str, tuple[int, int]] = {}
        for descriptor, role in enumerate(("worker", "broker", "admin"), 3):
            path = SOCKETS[role]
            identities[role] = _socket_identity(path, policy.ipc_gid)
            listener = socket.socket(fileno=descriptor)
            if not launcher.inherited_listener_matches(listener, path, identities[role]):
                raise AuditStateError("socket_unavailable")
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            listeners[listener] = role
        _serve(listeners, service, policy, identities=identities)
    except (AuditStateError, broker.BrokerError, OSError, ValueError, TypeError):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
