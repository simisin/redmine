#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run allowlisted Redmine Git bridges under a token-inaccessible service UID."""

from __future__ import annotations

import array
import ctypes
import fcntl
import hashlib
import json
import os
import pwd
import re
import secrets
import select
import socket
import stat
import struct
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_rails_broker_client as client  # noqa: E402
from tools import git_host_rails_launcher as launcher  # noqa: E402
from tools.git_host_sync_worker import RAILS, ROOT, SyncError, _json_object, run_bounded  # noqa: E402


ID = re.compile(r"[1-9][0-9]{0,18}\Z")
CURSOR = re.compile(r"(?:0|[1-9][0-9]{0,18})\Z")
RUN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
SHA1 = re.compile(r"(?!0{40}\Z)[0-9a-f]{40}\Z")
AUDIT_REF = re.compile(r"refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]{0,200}\Z")
UTC_SECONDS = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
UTC_MICROS = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z\Z")
AUDIT_FINAL_KEYS = frozenset({
    "policy_sha256", "connection_id", "repository_id", "project_id", "provider", "provider_instance",
    "external_project_id", "external_repository_id", "repository_path", "remote",
    "ref", "binding_sha256", "checkpoint_ref", "checkpoint_sha",
    "work_present", "binding_config_sha256", "mirror_config_sha256",
    "binding_file_identity_sha256", "mirror_file_identity_sha256", "classification",
    "provider_head_sha", "checked_at", "config_checked_at",
})
PROVIDERS = frozenset({"github", "gitlab", "bitbucket", "azure_devops"})
STATES = frozenset({"open", "closed", "merged"})
REFRESH_ERRORS = frozenset({"snapshot_failed", "timeout", "binding_mismatch",
                            "lock_unavailable", "bridge_failed"})
COUNT = re.compile(r"(?:0|10|[1-9])\Z")
SCRIPTS = {
    "readback": ("git_host_change_request_readback_bridge.rb", 8192),
    "known_audit": ("git_host_change_request_readback_bridge.rb", 32 * 1024),
    "snapshot": ("git_host_change_request_snapshot_bridge.rb", 8192),
    "discovery_snapshot": ("git_host_change_request_discovery_snapshot_bridge.rb", 8192),
    "refresh": ("git_host_change_request_refresh_bridge.rb", 2048),
    "discovered_state": ("git_host_change_request_discovered_state_bridge.rb", 8192),
    "audit_reserve": ("git_host_push_head_audit_bridge.rb", 2048),
    "audit_receipt": ("git_host_push_head_audit_bridge.rb", 8192),
    "audit_abort": ("git_host_push_head_audit_bridge.rb", 2048),
    "audit_final": ("git_host_push_head_audit_bridge.rb", 8192),
    "apply_receipt": ("git_host_push_head_apply_bridge.rb", 8192),
    "apply_commit": ("git_host_push_head_apply_bridge.rb", 8192),
    "apply_preflight": ("git_host_push_head_apply_bridge.rb", 8192),
    "apply_internal": ("git_host_push_head_apply_bridge.rb", 8192),
    "apply_observe": ("git_host_push_head_apply_once.py", 8192),
}
LEGACY_SCRIPTS = frozenset({"readback", "known_audit", "snapshot", "discovery_snapshot",
                            "refresh", "discovered_state"})
BROKER_JOURNAL_ROOT = Path("/var/lib/redmine-git-host-rails-broker/private")
BROKER_RECORD_FIELDS = frozenset({
    "state", "run_id", "fingerprint", "nonce", "broker_instance",
    "launcher_instance", "boot_id", "root_marker_sha256", "terminal_sha256",
    "child_pid", "pidfd_inode", "cgroup_dev", "cgroup_inode", "cgroup_path",
    "record_sha256",
})


def _sync_dir(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class BrokerRunJournal:
    """Private per-run gate and durable supervisor identity for v2 operations."""

    def __init__(self, policy: client.Policy, root: Path = BROKER_JOURNAL_ROOT,
                 *, require_root_parent: bool = True) -> None:
        if policy.version != 2 or os.geteuid() != policy.broker_uid:
            raise client.BrokerError()
        self.uid = policy.broker_uid
        self.root = root
        self.require_root_parent = require_root_parent
        self.instance = str(uuid.uuid4())
        self.boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        self.held: set[str] = set()
        self.ambiguous: set[str] = set()
        self.pidfds: dict[str, int] = {}
        self.abort_pidfds: dict[str, int] = {}
        self.released: set[str] = set()
        if not _uuid4(self.boot_id):
            raise client.BrokerError()
        self._check_root()

    def _check_root(self) -> None:
        try:
            if not self.root.is_absolute() or self.root.resolve(strict=True) != self.root:
                raise client.BrokerError()
            info = self.root.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != self.uid
                    or stat.S_IMODE(info.st_mode) != 0o700):
                raise client.BrokerError()
            if self.require_root_parent:
                for ancestor in self.root.parents:
                    parent = ancestor.lstat()
                    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0
                            or parent.st_mode & 0o022):
                        raise client.BrokerError()
        except OSError as exc:
            raise client.BrokerError() from exc

    def _path(self, run_id: str) -> Path:
        if not isinstance(run_id, str) or RUN_ID.fullmatch(run_id) is None:
            raise client.BrokerError()
        return self.root / f"{run_id}.json"

    @contextmanager
    def gate(self, run_id: str):
        self._check_root()
        self._path(run_id)
        if run_id in self.held:
            raise client.BrokerError()
        path = self.root / f"{run_id}.lock"
        try:
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                info = os.fstat(descriptor)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != self.uid
                        or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
                    raise client.BrokerError()
                _sync_dir(self.root)
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.held.add(run_id)
                try:
                    yield
                finally:
                    self.held.remove(run_id)
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)
        except OSError as exc:
            raise client.BrokerError() from exc

    def _bytes(self, body: dict[str, object]) -> bytes:
        return _canonical_json({**body, "record_sha256": hashlib.sha256(_canonical_json(body)).hexdigest()}) + b"\n"

    def _validate_record(self, value: dict[str, object]) -> None:
        if (set(value) != BROKER_RECORD_FIELDS
                or value["state"] not in {"not_launched", "launch_prepared", "reaped"}
                or type(value["run_id"]) is not str or RUN_ID.fullmatch(value["run_id"]) is None
                or type(value["fingerprint"]) is not str
                or SHA256.fullmatch(value["fingerprint"]) is None
                or type(value["nonce"]) is not str
                or launcher.NONCE.fullmatch(value["nonce"]) is None
                or not all(_uuid4(value[key]) for key in
                           ("broker_instance", "launcher_instance", "boot_id"))
                or type(value["record_sha256"]) is not str
                or SHA256.fullmatch(value["record_sha256"]) is None):
            raise client.BrokerError()
        root_marker = value["root_marker_sha256"]
        terminal = value["terminal_sha256"]
        if (root_marker is not None and (type(root_marker) is not str or SHA256.fullmatch(root_marker) is None)
                or terminal is not None and (type(terminal) is not str or SHA256.fullmatch(terminal) is None)):
            raise client.BrokerError()
        child_fields = ("child_pid", "pidfd_inode", "cgroup_dev", "cgroup_inode")
        if value["state"] == "reaped":
            if (root_marker is not None or terminal is None
                    or any(type(value[key]) is not int or value[key] <= 0 for key in child_fields)
                    or value["cgroup_path"] != str(launcher.CGROUP_ROOT / f'{value["run_id"]}-{value["nonce"]}')):
                raise client.BrokerError()
        elif (terminal is not None or any(value[key] is not None for key in child_fields)
              or value["cgroup_path"] is not None
              or value["state"] == "launch_prepared" and root_marker is not None):
            raise client.BrokerError()

    def load(self, run_id: str) -> dict[str, object]:
        path = self._path(run_id)
        if run_id not in self.held or run_id in self.ambiguous:
            raise client.BrokerError()
        self._check_root()
        try:
            if any(self.root.glob(f"{run_id}.*.tmp")):
                raise client.BrokerError()
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != self.uid or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 4096):
                raise client.BrokerError()
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                raw = os.read(descriptor, 4097)
                if len(raw) != info.st_size or os.fstat(descriptor).st_ino != info.st_ino:
                    raise client.BrokerError()
            finally:
                os.close(descriptor)
            value = json.loads(raw, object_pairs_hook=client._pairs)
            if not isinstance(value, dict) or "record_sha256" not in value:
                raise client.BrokerError()
            self._validate_record(value)
            body = {key: item for key, item in value.items() if key != "record_sha256"}
            if (raw != self._bytes(body) or value.get("run_id") != run_id
                    or value.get("broker_instance") != self.instance
                    or value.get("boot_id") != self.boot_id):
                raise client.BrokerError()
            return value
        except (OSError, ValueError, UnicodeError, TypeError, RecursionError) as exc:
            raise client.BrokerError() from exc

    def exists(self, run_id: str) -> bool:
        path = self._path(run_id)
        if run_id not in self.held or run_id in self.ambiguous:
            raise client.BrokerError()
        self._check_root()
        if any(self.root.glob(f"{run_id}.*.tmp")):
            raise client.BrokerError()
        try:
            path.lstat()
        except FileNotFoundError:
            return False
        return bool(self.load(run_id))

    def begin_abort(self, request: launcher.LaunchRequest,
                    launcher_instance: str) -> None:
        if (type(request) is not launcher.LaunchRequest
                or request.script != "audit_abort" or request.run_id not in self.held
                or request.broker_instance != self.instance
                or not _uuid4(launcher_instance) or request.run_id in self.abort_pidfds):
            raise client.BrokerError()
        final = self.load(request.run_id)
        if (final["fingerprint"] != request.fingerprint
                or final["launcher_instance"] != launcher_instance):
            raise client.BrokerError()
        path = self.root / f"{request.run_id}.abort.json"
        body = {
            "run_id": request.run_id, "fingerprint": request.fingerprint,
            "nonce": request.nonce, "broker_instance": self.instance,
            "launcher_instance": launcher_instance, "boot_id": self.boot_id,
        }
        raw = self._bytes(body)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                 os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                if os.write(descriptor, raw) != len(raw):
                    raise client.BrokerError()
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            _sync_dir(self.root)
        except (OSError, client.BrokerError) as exc:
            self.ambiguous.add(request.run_id)
            raise client.BrokerError() from exc

    def abort_record(self, run_id: str, fingerprint: str) -> dict[str, object] | None:
        if run_id not in self.held or run_id in self.ambiguous:
            raise client.BrokerError()
        final = self.load(run_id)
        path = self.root / f"{run_id}.abort.json"
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        try:
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != self.uid
                    or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                    or not 0 < info.st_size <= 4096):
                raise client.BrokerError()
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                raw = os.read(descriptor, 4097)
                if len(raw) != info.st_size or os.fstat(descriptor).st_ino != info.st_ino:
                    raise client.BrokerError()
            finally:
                os.close(descriptor)
            value = json.loads(raw, object_pairs_hook=client._pairs)
            if not isinstance(value, dict) or set(value) != {
                    "run_id", "fingerprint", "nonce", "broker_instance",
                    "launcher_instance", "boot_id", "record_sha256"}:
                raise client.BrokerError()
            body = {key: item for key, item in value.items() if key != "record_sha256"}
            if (raw != self._bytes(body) or value["run_id"] != run_id
                    or value["fingerprint"] != fingerprint
                    or value["fingerprint"] != final["fingerprint"]
                    or value["nonce"] == final["nonce"]
                    or not isinstance(value["nonce"], str)
                    or launcher.NONCE.fullmatch(value["nonce"]) is None
                    or value["broker_instance"] != self.instance
                    or value["launcher_instance"] != final["launcher_instance"]
                    or value["boot_id"] != self.boot_id):
                raise client.BrokerError()
            return value
        except (OSError, ValueError, UnicodeError, TypeError, RecursionError) as exc:
            raise client.BrokerError() from exc

    def begin(self, request: launcher.LaunchRequest, launcher_instance: str) -> dict[str, object]:
        if (type(request) is not launcher.LaunchRequest or request.run_id not in self.held
                or not SHA256.fullmatch(request.fingerprint)
                or not launcher.NONCE.fullmatch(request.nonce)
                or request.broker_instance != self.instance or not _uuid4(launcher_instance)):
            raise client.BrokerError()
        path = self._path(request.run_id)
        body = {
            "state": "not_launched", "run_id": request.run_id,
            "fingerprint": request.fingerprint, "nonce": request.nonce,
            "broker_instance": self.instance,
            "launcher_instance": launcher_instance, "boot_id": self.boot_id,
            "root_marker_sha256": None, "terminal_sha256": None,
            "child_pid": None, "pidfd_inode": None,
            "cgroup_dev": None, "cgroup_inode": None, "cgroup_path": None,
        }
        raw = self._bytes(body)
        created = False
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            created = True
            try:
                if os.write(descriptor, raw) != len(raw):
                    raise client.BrokerError()
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            _sync_dir(self.root)
            return self.load(request.run_id)
        except (OSError, client.BrokerError) as exc:
            if created:
                self.ambiguous.add(request.run_id)
            raise client.BrokerError() from exc

    def _match(self, record: dict[str, object], request: launcher.LaunchRequest) -> None:
        if (type(request) is not launcher.LaunchRequest
                or record.get("run_id") != request.run_id
                or record.get("fingerprint") != request.fingerprint
                or record.get("nonce") != request.nonce
                or record.get("broker_instance") != request.broker_instance
                or record.get("boot_id") != self.boot_id):
            raise client.BrokerError()

    def _replace(self, previous: dict[str, object], body: dict[str, object]) -> dict[str, object]:
        run_id = previous["run_id"]
        if self.load(run_id) != previous:
            raise client.BrokerError()
        path = self._path(run_id)
        temporary = self.root / f"{run_id}.{secrets.token_hex(16)}.tmp"
        raw = self._bytes(body)
        created = False
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                 os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            created = True
            try:
                if os.write(descriptor, raw) != len(raw):
                    raise client.BrokerError()
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.replace(temporary, path)
            _sync_dir(self.root)
            return self.load(run_id)
        except (OSError, client.BrokerError) as exc:
            if created:
                self.ambiguous.add(run_id)
            raise client.BrokerError() from exc

    def mark_prepared(self, request: launcher.LaunchRequest) -> dict[str, object]:
        current = self.load(request.run_id)
        self._match(current, request)
        if current["state"] != "not_launched" or current["root_marker_sha256"] is not None:
            raise client.BrokerError()
        body = {key: item for key, item in current.items() if key != "record_sha256"}
        body["state"] = "launch_prepared"
        return self._replace(current, body)

    def mark_no_launch_barred(self, request: launcher.LaunchRequest,
                             root_record: dict[str, object]) -> dict[str, object]:
        current = self.load(request.run_id)
        self._match(current, request)
        if current["state"] != "not_launched" or current["root_marker_sha256"] is not None:
            raise client.BrokerError()
        verify_no_launch_attestation(root_record, request, current["launcher_instance"],
                                     current["boot_id"])
        body = {key: item for key, item in current.items() if key != "record_sha256"}
        body["root_marker_sha256"] = root_record["record_sha256"]
        return self._replace(current, body)

    def mark_reaped(self, request: launcher.LaunchRequest,
                    root_record: dict[str, object], pidfd: int) -> dict[str, object]:
        current = self.load(request.run_id)
        self._match(current, request)
        if current["state"] != "launch_prepared" or request.run_id in self.pidfds:
            raise client.BrokerError()
        if verify_launcher_attestation(root_record, request, pidfd, current["boot_id"]) != current["launcher_instance"]:
            raise client.BrokerError()
        body = {key: item for key, item in current.items() if key != "record_sha256"}
        body.update({
            "state": "reaped", "terminal_sha256": root_record["record_sha256"],
            "child_pid": root_record["child_pid"],
            "pidfd_inode": root_record["pidfd_inode"],
            "cgroup_dev": root_record["cgroup_dev"],
            "cgroup_inode": root_record["cgroup_inode"],
            "cgroup_path": root_record["cgroup_path"],
        })
        self.pidfds[request.run_id] = pidfd
        return self._replace(current, body)



def _canonical_json(value: dict[str, object]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _uuid4(value: object) -> bool:
    try:
        parsed = uuid.UUID(value)
    except (TypeError, ValueError, AttributeError):
        return False
    return parsed.version == 4 and str(parsed) == value


def verify_launcher_attestation(record: object, request: launcher.LaunchRequest,
                                pidfd: int, boot_id: str,
                                expected_uid: int | None = None,
                                expected_gid: int | None = None) -> str:
    """Check the root launcher identity and a live duplicate of its reaped pidfd."""
    keys = {
        "state", "run_id", "fingerprint", "nonce", "broker_instance", "launcher_instance",
        "boot_id", "child_pid", "pidfd_inode", "cgroup_path", "exit_code",
        "cgroup_dev", "cgroup_inode", "output_sha256", "record_sha256",
    }
    if type(request) is launcher.LaunchRequest and request.script == "apply_observe":
        keys.update({"target_uid", "target_gid"})
    if (not isinstance(record, dict) or set(record) != keys
            or type(request) is not launcher.LaunchRequest or type(pidfd) is not int
            or pidfd < 0 or not _uuid4(boot_id)):
        raise client.BrokerError()
    body = {key: value for key, value in record.items() if key != "record_sha256"}
    if (record["state"] != "reaped" or record["run_id"] != request.run_id
            or record["fingerprint"] != request.fingerprint
            or record["nonce"] != request.nonce
            or record["broker_instance"] != request.broker_instance
            or not _uuid4(record["launcher_instance"])
            or record["boot_id"] != boot_id or type(record["child_pid"]) is not int
            or record["child_pid"] <= 0 or type(record["pidfd_inode"]) is not int
            or record["pidfd_inode"] <= 0 or type(record["exit_code"]) is not int
            or not 0 <= record["exit_code"] <= 255
            or type(record["cgroup_dev"]) is not int or record["cgroup_dev"] <= 0
            or type(record["cgroup_inode"]) is not int or record["cgroup_inode"] <= 0
            or record["cgroup_path"] != str(launcher.CGROUP_ROOT / f"{request.run_id}-{request.nonce}")
            or not isinstance(record["output_sha256"], str)
            or SHA256.fullmatch(record["output_sha256"]) is None
            or not isinstance(record["record_sha256"], str)
            or record["record_sha256"] != hashlib.sha256(_canonical_json(body)).hexdigest()):
        raise client.BrokerError()
    if request.script == "apply_observe":
        if (type(expected_uid) is not int or type(expected_gid) is not int
                or not 0 < expected_gid < 2**31
                or type(record["target_uid"]) is not int
                or record["target_uid"] != expected_uid
                or type(record["target_gid"]) is not int
                or record["target_gid"] != expected_gid):
            raise client.BrokerError()
    try:
        if (os.fstat(pidfd).st_ino != record["pidfd_inode"]
                or os.readlink(f"/proc/self/fd/{pidfd}") != "anon_inode:[pidfd]"):
            raise client.BrokerError()
        poller = select.poll()
        poller.register(pidfd, select.POLLIN)
        events = poller.poll(0)
        if (len(events) != 1 or events[0][0] != pidfd
                or not events[0][1] & select.POLLIN
                or events[0][1] & (select.POLLERR | select.POLLNVAL)):
            raise client.BrokerError()
    except OSError as exc:
        raise client.BrokerError() from exc
    return record["launcher_instance"]


def verify_no_launch_attestation(record: object, request: launcher.LaunchRequest,
                                 launcher_instance: str, boot_id: str) -> None:
    """Accept only the live root service's durable bar for this launch nonce."""
    keys = {"state", "run_id", "fingerprint", "nonce", "broker_instance",
            "launcher_instance", "boot_id", "record_sha256"}
    if (not isinstance(record, dict) or set(record) != keys
            or type(request) is not launcher.LaunchRequest
            or not _uuid4(launcher_instance) or not _uuid4(boot_id)):
        raise client.BrokerError()
    body = {key: value for key, value in record.items() if key != "record_sha256"}
    if (record["state"] != "not_launched" or record["run_id"] != request.run_id
            or record["fingerprint"] != request.fingerprint
            or record["nonce"] != request.nonce
            or record["broker_instance"] != request.broker_instance
            or record["launcher_instance"] != launcher_instance
            or record["boot_id"] != boot_id
            or record["record_sha256"] != hashlib.sha256(_canonical_json(body)).hexdigest()):
        raise client.BrokerError()


def _launcher_reply(connection: socket.socket, operation: str,
                    *, expected_uid: int = 0) -> tuple[dict[str, object], int | None]:
    """Receive one bounded root response and at most one terminal pidfd."""
    limit = launcher.MAX_OUTPUT + 8192
    data = bytearray()
    received: list[int] = []
    try:
        while True:
            chunk, controls, flags, _address = connection.recvmsg(
                min(4096, limit + 1 - len(data)), socket.CMSG_SPACE(4 * 4) + socket.CMSG_SPACE(12),
                socket.MSG_CMSG_CLOEXEC,
            )
            credentials = 0
            invalid_control = False
            for level, kind, value in controls:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    width = array.array("i").itemsize
                    descriptors = array.array("i")
                    descriptors.frombytes(value[:len(value) // width * width])
                    received.extend(descriptors)
                    invalid_control |= len(value) == 0 or len(value) % width != 0
                elif level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS and len(value) == 12:
                    _pid, uid, _gid = struct.unpack("3i", value)
                    invalid_control |= uid != expected_uid
                    credentials += 1
                else:
                    invalid_control = True
            if (flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC) or not chunk
                    or invalid_control or credentials != 1 or len(received) > 1):
                raise client.BrokerError()
            data.extend(chunk)
            if len(data) > limit:
                raise client.BrokerError()
            if b"\n" not in chunk:
                continue
            if data.count(b"\n") != 1 or not data.endswith(b"\n"):
                raise client.BrokerError()
            response = json.loads(bytes(data[:-1]).decode("utf-8"), object_pairs_hook=client._pairs)
            if (not isinstance(response, dict) or response.get("ok") is not True
                    or (operation in {"launch", "status"}
                        and (set(response) != {"ok", "result", "attestation"}
                             or not isinstance(response["result"], dict)
                             or not isinstance(response["attestation"], dict)
                             or len(received) != 1))
                    or (operation == "retire"
                        and (received or response != {"ok": True, "retired": True}
                             and (set(response) != {"ok", "retired", "archive_id",
                                                    "archive_sha256", "record_sha256"}
                                  or response["retired"] is not True
                                  or type(response["archive_id"]) is not str
                                  or re.fullmatch(
                                      rf"{RUN_ID.pattern[:-2]}-[0-9a-f]{{32}}",
                                      response["archive_id"]) is None
                                  or any(type(response[key]) is not str
                                         or SHA256.fullmatch(response[key]) is None
                                         for key in ("archive_sha256", "record_sha256")))))
                    or (operation == "identity"
                        and (set(response) != {"ok", "broker_instance", "launcher_instance", "boot_id"}
                             or received))
                    or (operation == "no_launch"
                        and (set(response) != {"ok", "attestation"}
                             or not isinstance(response["attestation"], dict) or received))):
                raise client.BrokerError()
            pidfd = received.pop() if received else None
            return response, pidfd
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        raise client.BrokerError() from exc
    finally:
        for descriptor in received:
            os.close(descriptor)


def call_launcher(value: dict[str, object], policy: client.Policy) -> tuple[dict[str, object], int | None]:
    """Use only the pinned root socket and exact launcher operation shapes."""
    if (policy.version != 2 or os.geteuid() != policy.broker_uid
            or not isinstance(value, dict)
            or value.get("operation") not in {"launch", "status", "retire", "identity", "no_launch"}):
        raise client.BrokerError()
    operation = value["operation"]
    try:
        if operation == "identity":
            if set(value) != {"operation", "broker_instance"} or not _uuid4(value["broker_instance"]):
                raise client.BrokerError()
        elif operation == "no_launch":
            if (set(value) != {"operation", "script", "run_id", "fingerprint", "nonce",
                               "broker_instance", "launcher_instance", "boot_id"}
                    or not _uuid4(value["launcher_instance"])
                    or not _uuid4(value["boot_id"])):
                raise client.BrokerError()
            launcher.parse_no_launch_request(value, value["launcher_instance"], value["boot_id"])
        elif operation == "launch":
            launcher.parse_launch_request({key: item for key, item in value.items()
                                           if key != "operation"})
        else:
            launcher._exact_identity(value)
        raw = _canonical_json(value) + b"\n"
        if len(raw) > launcher.MAX_FRAME:
            raise client.BrokerError()
        identity = launcher._check_socket(launcher.SOCKET_PATH, policy.ipc_gid)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(65)
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            connection.connect(str(launcher.SOCKET_PATH))
            peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            if (struct.unpack("3i", peer)[1] != 0
                    or launcher._check_socket(launcher.SOCKET_PATH, policy.ipc_gid) != identity):
                raise client.BrokerError()
            connection.sendall(raw)
            response, pidfd = _launcher_reply(connection, operation)
            if (operation == "identity"
                    and (response["broker_instance"] != value["broker_instance"]
                         or not _uuid4(response["launcher_instance"])
                         or not _uuid4(response["boot_id"]))):
                raise client.BrokerError()
            if (operation == "no_launch"
                    and response["attestation"].get("launcher_instance") != value["launcher_instance"]):
                raise client.BrokerError()
            return response, pidfd
    except (launcher.LauncherError, OSError, ValueError, UnicodeError, RecursionError) as exc:
        raise client.BrokerError() from exc


def _id(value: str, *, zero: bool = False) -> bool:
    return bool((CURSOR if zero else ID).fullmatch(value)) and int(value) <= (2**63 - 1)


def _audit_ref(value: object) -> bool:
    return (isinstance(value, str) and AUDIT_REF.fullmatch(value) is not None
            and ".." not in value and "//" not in value and not value.endswith((".", "/"))
            and all(not part.startswith(".") and not part.endswith(".lock")
                    for part in value.split("/")))


def _audit_final_payload(raw: str) -> bool:
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return False
    if (not isinstance(data, dict) or set(data) != AUDIT_FINAL_KEYS
            or any(type(value) not in (str, int, bool, type(None)) for value in data.values())
            or any(not value.isascii() or any(ord(char) < 32 or ord(char) > 126 for char in value)
                   for value in data.values() if isinstance(value, str))
            or json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True) != raw):
        return False
    if (any(type(data[key]) is not int or data[key] <= 0 or data[key] > (2**63 - 1)
            for key in ("connection_id", "repository_id", "project_id"))
            or data["provider"] not in PROVIDERS
            or not isinstance(data["provider_instance"], str) or not 1 <= len(data["provider_instance"]) <= 255
            or data["external_project_id"] is not None and
            (not isinstance(data["external_project_id"], str) or not data["external_project_id"])
            or not isinstance(data["external_repository_id"], str)
            or not 1 <= len(data["external_repository_id"]) <= 64
            or not isinstance(data["repository_path"], str) or not data["repository_path"]
            or not isinstance(data["remote"], str) or not data["remote"]
            or not _audit_ref(data["ref"])
            or data["work_present"] not in (True, False)
            or type(data["work_present"]) is not bool
            or data["classification"] not in {"queued_work", "uninitialized",
                                               "matching_at_read", "head_diverged_at_read"}):
        return False
    for key in ("policy_sha256", "binding_sha256", "binding_config_sha256", "mirror_config_sha256",
                "binding_file_identity_sha256", "mirror_file_identity_sha256"):
        if not isinstance(data[key], str) or SHA256.fullmatch(data[key]) is None:
            return False
    if data["checkpoint_ref"] is not None and not _audit_ref(data["checkpoint_ref"]):
        return False
    for key in ("checkpoint_sha", "provider_head_sha"):
        if data[key] is not None and (not isinstance(data[key], str) or SHA1.fullmatch(data[key]) is None):
            return False
    return (isinstance(data["config_checked_at"], str)
            and UTC_MICROS.fullmatch(data["config_checked_at"]) is not None
            and (data["checked_at"] is None or
                 (isinstance(data["checked_at"], str)
                  and UTC_SECONDS.fullmatch(data["checked_at"]) is not None)))


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def valid_argv(script: str, argv: object) -> bool:
    """Mirror the Ruby entrypoint's fixed dispatch and bounded argument shape."""
    # Empty pages have one empty row list. All other arguments must be nonempty.
    rows_index = {"snapshot": 12, "discovery_snapshot": 14}.get(script)
    if (script not in SCRIPTS or not isinstance(argv, list) or not argv
            or not all(isinstance(item, str) and item.isascii() and len(item) <= 4096
                       and (item or (index == rows_index and argv[0] == "persist"))
                       and "\x00" not in item and not any(ord(char) < 32 for char in item)
                       for index, item in enumerate(argv))):
        return False
    first = argv[0]
    if script == "apply_receipt":
        if first == "reconcile_receipt":
            return (len(argv) == 3 and RUN_ID.fullmatch(argv[1]) is not None
                    and _id(argv[2]))
        return (first == "receipt" and len(argv) == 4
                and RUN_ID.fullmatch(argv[1]) is not None
                and _id(argv[2]) and _id(argv[3]))
    if script == "apply_commit":
        if first == "reconcile":
            return (len(argv) == 5 and RUN_ID.fullmatch(argv[1]) is not None
                    and _id(argv[2])
                    and all(Path(path).is_absolute() and ".." not in Path(path).parts
                            for path in argv[3:5]))
        return (first == "apply" and len(argv) == 6
                and RUN_ID.fullmatch(argv[1]) is not None
                and _id(argv[2]) and _id(argv[3])
                and all(Path(path).is_absolute() and ".." not in Path(path).parts
                        for path in argv[4:6]))
    if script == "apply_preflight":
        if first == "reconcile_preflight":
            return (len(argv) == 3 and RUN_ID.fullmatch(argv[1]) is not None
                    and _id(argv[2]))
        return (first == "preflight" and len(argv) == 4
                and RUN_ID.fullmatch(argv[1]) is not None
                and _id(argv[2]) and _id(argv[3]))
    if script == "apply_observe":
        from tools import git_host_push_head_apply_policy as apply_policy

        flags = ("--supervised-observe", "--binding-config", "--mirror-config",
                 "--connection-id", "--repository-id", "--preflight",
                 "--preflight-sha256", "--provider-uid")
        if (len(argv) != 15 or argv[0] != flags[0]
                or any(argv[1 + 2 * index] != flag for index, flag in enumerate(flags[1:]))
                or not all(Path(argv[index]).is_absolute() and ".." not in Path(argv[index]).parts
                            for index in (2, 4))
                or not _id(argv[6]) or not _id(argv[8]) or not _id(argv[14])
                or SHA256.fullmatch(argv[12]) is None):
            return False
        try:
            data = json.loads(argv[10], object_pairs_hook=_unique_object)
        except (ValueError, RecursionError):
            return False
        ordinary = {"connection_id", "repository_id", "sync_binding",
                    "policy", "selected_binding"}
        marker = data.get("reconciliation") if isinstance(data, dict) else None
        return (isinstance(data, dict) and
                (set(data) == ordinary or
                 (set(data) == ordinary | {"reconciliation"}
                  and type(marker) is dict
                  and set(marker) == {"ticket_id", "application_id"}
                  and type(marker["ticket_id"]) is str
                  and RUN_ID.fullmatch(marker["ticket_id"]) is not None
                  and type(marker["application_id"]) is int
                  and _id(str(marker["application_id"]))))
                and data["connection_id"] == int(argv[6])
                and data["repository_id"] == int(argv[8])
                and isinstance(data["sync_binding"], dict)
                and isinstance(data["policy"], dict)
                and isinstance(data["selected_binding"], dict)
                and set(data["selected_binding"]) == apply_policy.RECORD_KEYS
                and data["selected_binding"].get("connection_id") == int(argv[6])
                and data["selected_binding"].get("repository_id") == int(argv[8])
                and data["selected_binding"].get("binding_config_path") == argv[2]
                and data["selected_binding"].get("mirror_config_path") == argv[4]
                and hashlib.sha256(argv[10].encode("ascii")).hexdigest() == argv[12]
                and _canonical_json(data).decode("ascii") == argv[10])
    if script == "apply_internal":
        if first not in {"apply", "reconcile_commit"} or len(argv) != 2:
            return False
        try:
            data = json.loads(argv[1], object_pairs_hook=_unique_object)
        except (ValueError, RecursionError):
            return False
        if first == "reconcile_commit":
            keys = {"ticket_id", "application_id", "fresh_audit_id", "provider_uid",
                    "provider_gid", "observed", "proof_run_id", "proof_fingerprint",
                    "proof_record_sha256", "archive_id", "archive_sha256",
                    "observation_output_sha256"}
            return (type(data) is dict and set(data) == keys
                    and type(data["ticket_id"]) is str
                    and type(data["proof_run_id"]) is str
                    and RUN_ID.fullmatch(data["ticket_id"]) is not None
                    and RUN_ID.fullmatch(data["proof_run_id"]) is not None
                    and all(type(data[key]) is int and _id(str(data[key]))
                            for key in ("application_id", "fresh_audit_id",
                                        "provider_uid", "provider_gid"))
                    and type(data["observed"]) is dict
                    and all(type(data[key]) is str and SHA256.fullmatch(data[key]) is not None
                            for key in ("proof_fingerprint", "proof_record_sha256",
                                        "archive_sha256", "observation_output_sha256"))
                    and type(data["archive_id"]) is str
                    and data["archive_id"].startswith(data["proof_run_id"] + "-")
                    and launcher.NONCE.fullmatch(data["archive_id"][-32:]) is not None
                    and _canonical_json(data).decode("ascii") == argv[1])
        keys = {"run_id", "connection_id", "repository_id", "observed_head_sha",
                "provider_observed_at", "deployment_id", "generation", "policy_sha256",
                "provider_uid",
                "audit_binding_config_sha256", "audit_binding_file_identity_sha256",
                "audit_mirror_config_sha256", "audit_mirror_file_identity_sha256",
                "provider_binding_config_sha256", "provider_binding_file_identity_sha256",
                "provider_mirror_config_sha256", "provider_mirror_file_identity_sha256"}
        return (isinstance(data, dict) and set(data) == keys
                and all(isinstance(data[key], str) for key in (
                    "run_id", "deployment_id", "observed_head_sha",
                    "policy_sha256", "provider_observed_at"))
                and RUN_ID.fullmatch(data["run_id"]) is not None
                and RUN_ID.fullmatch(data["deployment_id"]) is not None
                and _id(str(data["connection_id"])) and type(data["connection_id"]) is int
                and _id(str(data["repository_id"])) and type(data["repository_id"]) is int
                and _id(str(data["generation"])) and type(data["generation"]) is int
                and type(data["provider_uid"]) is int
                and 0 < data["provider_uid"] < 2**31
                and SHA1.fullmatch(data["observed_head_sha"]) is not None
                and SHA256.fullmatch(data["policy_sha256"]) is not None
                and all(type(data[key]) is str and SHA256.fullmatch(data[key]) is not None
                        for key in keys if key.endswith("_sha256") and key != "policy_sha256")
                and UTC_SECONDS.fullmatch(data["provider_observed_at"]) is not None
                and json.dumps(data, sort_keys=True, separators=(",", ":")) == argv[1])
    if script in {"audit_reserve", "audit_receipt", "audit_abort", "audit_final"}:
        expected = {"audit_reserve": ("reserve", 5), "audit_receipt": ("receipt", 5),
                    "audit_abort": ("abort", 6), "audit_final": ("final", 6)}[script]
        return (first == expected[0] and len(argv) == expected[1]
                and RUN_ID.fullmatch(argv[1]) is not None
                and SHA256.fullmatch(argv[2]) is not None
                and RUN_ID.fullmatch(argv[3]) is not None
                and _id(argv[4])
                and (script != "audit_abort" or _id(argv[5]))
                and (script != "audit_final" or _audit_final_payload(argv[5])))
    if script == "readback":
        return ((len(argv) == 2 and _id(first) and _id(argv[1]))
                or (len(argv) == 2 and first == "binding" and _id(argv[1]))
                or (len(argv) == 3 and first == "sync_binding" and _id(argv[1]) and _id(argv[2]))
                or (len(argv) == 3 and first == "known_page" and _id(argv[1]) and _id(argv[2], zero=True))
                or (len(argv) == 3 and first == "observed" and _id(argv[1])
                    and (argv[2] == "-" or (len(argv[2].split(",")) <= 10
                                            and all(_id(item) for item in argv[2].split(","))))))
    if script == "known_audit":
        return len(argv) == 3 and first == "known_page" and _id(argv[1]) and _id(argv[2], zero=True)
    if script == "snapshot":
        if not ((first == "lookup" and len(argv) == 10)
                or (first == "persist" and len(argv) == 14)):
            return False
        if (not _id(argv[1]) or RUN_ID.fullmatch(argv[2]) is None or not _id(argv[3])
                or argv[4] not in PROVIDERS
                or any(len(item.encode("utf-8")) > 512 for item in argv)):
            return False
        if first == "lookup":
            return SHA256.fullmatch(argv[9]) is not None
        return (_id(argv[9], zero=True) and argv[10] in {"0", "1"}
                and SHA256.fullmatch(argv[11]) is not None
                and SHA256.fullmatch(argv[13]) is not None)
    if script == "discovery_snapshot":
        if not ((first == "lookup" and len(argv) in {12, 13})
                or (first == "persist" and len(argv) in {16, 19})):
            return False
        if (not _id(argv[1]) or RUN_ID.fullmatch(argv[2]) is None or not _id(argv[3])
                or argv[4] not in PROVIDERS or not argv[9].startswith("/")
                or ".." in Path(argv[9]).parts or argv[10] not in STATES):
            return False
        if first == "lookup":
            return (SHA256.fullmatch(argv[11]) is not None
                    and (len(argv) == 12 or (argv[10] == "open" and argv[12] == "2")))
        if (COUNT.fullmatch(argv[11]) is None or SHA256.fullmatch(argv[13]) is None
                or SHA256.fullmatch(argv[15]) is None):
            return False
        return (len(argv) == 16 or (argv[10] == "open" and argv[16] == "2"
                                    and COUNT.fullmatch(argv[17]) is not None
                                    and SHA256.fullmatch(argv[18]) is not None))
    if script == "refresh":
        counts = {"next": 2, "complete": 4, "fail": 5, "retry_failed": 9, "inspect_failed": 7}
        if first not in counts or len(argv) != counts[first] or not _id(argv[1]):
            return False
        if first == "next":
            return True
        if not _id(argv[2]):
            return False
        if first in {"complete", "fail"}:
            return (RUN_ID.fullmatch(argv[3]) is not None
                    and (first != "fail" or argv[4] in REFRESH_ERRORS))
        if first == "retry_failed":
            return (RUN_ID.fullmatch(argv[3]) is not None and RUN_ID.fullmatch(argv[4]) is not None
                    and _id(argv[5]) and argv[6] in PROVIDERS)
        return _id(argv[3]) and argv[4] in PROVIDERS
    if script == "discovered_state":
        return ((first == "lookup" and len(argv) == 13
                 or first == "persist" and len(argv) == 16)
                and _id(argv[1]) and RUN_ID.fullmatch(argv[2]) is not None
            and RUN_ID.fullmatch(argv[3]) is not None and argv[2] != argv[3]
            and _id(argv[4]) and _id(argv[5]) and argv[6] in PROVIDERS
            and argv[11].startswith("/") and ".." not in Path(argv[11]).parts
            and SHA256.fullmatch(argv[12]) is not None
            and (first == "lookup" or (argv[13] in STATES and SHA256.fullmatch(argv[15]) is not None)))
    return False


def _environment() -> dict[str, str]:
    environment = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LANG": "C.UTF-8",
                   "RAILS_ENV": "production", "GIT_NO_LAZY_FETCH": "1",
                   "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0",
                   "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
                   "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": "1",
                   "GIT_CONFIG_KEY_0": "protocol.allow", "GIT_CONFIG_VALUE_0": "never"}
    return environment


def _check_driver_tree(directory: Path, engine: str) -> None:
    """Trust the complete isolated driver directory, including any cached bytecode."""
    package = "psycopg" if engine == "postgresql" else "pymysql"
    try:
        launcher._trusted_path(directory / package / "__init__.py", regular=True)
        pending = [directory]
        while pending:
            for entry in pending.pop().iterdir():
                info = entry.lstat()
                if info.st_uid != 0 or info.st_mode & 0o022:
                    raise client.BrokerError()
                if stat.S_ISDIR(info.st_mode):
                    pending.append(entry)
                elif not stat.S_ISREG(info.st_mode):
                    raise client.BrokerError()
    except (OSError, RuntimeError, launcher.LauncherError) as exc:
        raise client.BrokerError() from exc


def _v1_command(script, argv, policy, check_source):
    env = _environment()
    prefix = "REDMINE_GIT_BROKER_"
    keys = {prefix + k for k in ("DB_ENGINE", "DB_NAME", "DB_USER", "DB_WRITER", "DB_SOCKET", "DRIVER_DIR")}
    settings = {k: v for k, v in os.environ.items() if k.startswith(prefix + "DB_") or k == prefix + "DRIVER_DIR"}
    database = os.environ.get("REDMINE_GIT_BROKER_SQLITE_DB")
    locks = os.environ.get("REDMINE_GIT_BROKER_LOCK_DIR")
    if database is None and locks is None and not settings:
        path = ROOT / "tools" / SCRIPTS[script][0]
        if check_source and not _safe_script(path):
            raise client.BrokerError()
        return [str(RAILS), "runner", str(path), *argv], env

    if (not locks or not Path(locks).is_absolute()
            or os.geteuid() != policy.broker_uid or os.geteuid() in {0, policy.fetch_uid}):
        raise client.BrokerError()
    path = ROOT / "tools" / "python_core_git_worker.py"
    if check_source and not _safe_script(path, native=True):
        raise client.BrokerError()
    if settings:
        if set(settings) != keys or not all(settings.values()) or database is not None:
            raise client.BrokerError()
        engine = settings[prefix + "DB_ENGINE"]
        drivers = Path(settings[prefix + "DRIVER_DIR"])
        if (engine not in ("postgresql", "mysql") or not drivers.is_absolute()
                or not Path(settings[prefix + "DB_SOCKET"]).is_absolute()
                or settings[prefix + "DB_USER"] == settings[prefix + "DB_WRITER"]):
            raise client.BrokerError()
        if check_source:
            _check_driver_tree(drivers, engine)
        env.update(settings)
        database = "--server"
    elif not database or not Path(database).is_absolute():
        raise client.BrokerError()
    return ["/usr/bin/python3", "-I", "-S", "-B", str(path), database, locks, script, *argv], env


def _safe_script(path: Path, *, native=False) -> bool:
    try:
        tools = ROOT / "tools"
        if native:
            # -B disables cache writes, but the interpreter can read existing bytecode.
            files = [*tools.glob("*.py"), *tools.glob("*.pyc")]
            cache = tools / "__pycache__"
            try:
                info = cache.lstat()
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISDIR(info.st_mode):
                    return False
                files.extend((cache, *cache.iterdir()))
        else:
            files = [ROOT / "bin", RAILS, *tools.glob("git_host_*.py"), *tools.glob("git_host_*.rb")]
        for item in (ROOT, *ROOT.parents, tools, path, *files):
            info = item.lstat()
            if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
                return False
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def validate_v2_request(request: object, peer_uid: int,
                        policy: client.Policy) -> tuple[str, list[str], float, int]:
    """Bind each v2 peer to an exact bridge before any Rails child can start."""
    if (not isinstance(policy, client.Policy) or policy.version != 2 or not isinstance(request, dict)
            or set(request) != {"script", "argv", "timeout", "output_limit"}):
        raise client.BrokerError()
    script = request["script"]
    argv = request["argv"]
    timeout = request["timeout"]
    output_limit = request["output_limit"]
    if (not client._allowed_script(policy, peer_uid, script)
            or script not in SCRIPTS or not valid_argv(script, argv)
            or type(timeout) not in (int, float) or not 0 < timeout <= 60
            or type(output_limit) is not int or not 0 < output_limit <= SCRIPTS[script][1]):
        raise client.BrokerError()
    return script, argv, timeout, output_limit


def supervised_v2_read(script: str, argv: list[str], timeout: float, output_limit: int,
                       policy: client.Policy, journal: BrokerRunJournal, *,
                       root_call: Callable[[dict[str, object], client.Policy],
                                           tuple[dict[str, object], int | None]] = call_launcher,
                       check_source: bool = True,
                       expected_uid: int | None = None,
                       expected_gid: int | None = None,
                       archive_reconciliation: bool = False) -> dict[str, object] | tuple[dict[str, object], dict[str, object]]:
    """Run nonfinal bridge operations only through the distinct-UID root launcher."""
    if (policy.version != 2 or os.geteuid() != policy.broker_uid
            or script not in SCRIPTS or script in {"audit_final", "audit_abort"}
            or (archive_reconciliation and script != "apply_observe")
            or not valid_argv(script, argv)
            or type(timeout) not in (int, float) or not 0 < timeout <= 60
            or type(output_limit) is not int or not 0 < output_limit <= SCRIPTS[script][1]):
        raise client.BrokerError()
    path = ROOT / "tools" / SCRIPTS[script][0]
    if check_source and not _safe_script(path):
        raise client.BrokerError()
    identity, unexpected_fd = root_call({"operation": "identity",
                                         "broker_instance": journal.instance}, policy)
    if (unexpected_fd is not None or not isinstance(identity, dict) or identity.get("ok") is not True
            or identity.get("broker_instance") != journal.instance
            or not _uuid4(identity.get("launcher_instance"))
            or identity.get("boot_id") != journal.boot_id):
        raise client.BrokerError()
    run_id = argv[1] if script.startswith("audit_") else str(uuid.uuid4())
    fingerprint = argv[2] if script.startswith("audit_") else hashlib.sha256(
        _canonical_json({"script": script, "argv": argv})).hexdigest()
    value = {
        "script": script, "argv": argv, "timeout": timeout, "output_limit": output_limit,
        "run_id": run_id, "fingerprint": fingerprint,
        "nonce": secrets.token_hex(16), "broker_instance": journal.instance,
    }
    request = launcher.parse_launch_request(value)
    response, pidfd = root_call({"operation": "launch", **value}, policy)
    if type(pidfd) is not int or pidfd < 0:
        raise client.BrokerError()
    try:
        attestation = response.get("attestation")
        result = response.get("result")
        if (response.get("ok") is not True or not isinstance(attestation, dict)
                or not isinstance(result, dict)
                or verify_launcher_attestation(attestation, request, pidfd,
                                               journal.boot_id,
                                               expected_uid or policy.rails_uid,
                                               expected_gid) != identity["launcher_instance"]):
            raise client.BrokerError()
        retired, other_fd = root_call({
            "operation": "retire", "run_id": request.run_id,
            "fingerprint": request.fingerprint, "nonce": request.nonce,
            "broker_instance": journal.instance,
        }, policy)
        if archive_reconciliation:
            if (type(retired) is not dict
                    or set(retired) != {"ok", "retired", "archive_id",
                                        "archive_sha256", "record_sha256"}
                    or retired["ok"] is not True or retired["retired"] is not True
                    or retired["archive_id"] != f"{request.run_id}-{request.nonce}"
                    or retired["record_sha256"] != attestation["record_sha256"]
                    or type(retired["archive_sha256"]) is not str
                    or SHA256.fullmatch(retired["archive_sha256"]) is None
                    or hashlib.sha256(_canonical_json(result) + b"\n").hexdigest()
                    != attestation["output_sha256"] or other_fd is not None):
                raise client.BrokerError()
        elif retired != {"ok": True, "retired": True} or other_fd is not None:
            raise client.BrokerError()
        if attestation["exit_code"] != 0:
            raise client.BrokerError()
        if archive_reconciliation:
            return result, {
                "proof_run_id": request.run_id, "proof_fingerprint": request.fingerprint,
                "proof_record_sha256": attestation["record_sha256"],
                "observation_output_sha256": attestation["output_sha256"],
                "archive_id": retired["archive_id"],
                "archive_sha256": retired["archive_sha256"],
            }
        return result
    finally:
        os.close(pidfd)


def supervised_v2_apply(argv: list[str], policy: client.Policy,
                        journal: BrokerRunJournal, *,
                        root_call: Callable[[dict[str, object], client.Policy],
                                            tuple[dict[str, object], int | None]] = call_launcher,
                        check_source: bool = True) -> dict[str, object]:
    """Never accept a fetch-UID observation; attest a distinct-UID read."""
    from tools import git_host_push_head_apply_policy as apply_policy

    if not valid_argv("apply_commit", argv) or policy.version != 2:
        raise client.BrokerError()
    reconcile = argv[0] == "reconcile"
    if reconcile:
        _operation, ticket_id, raw_application_id, binding_path, mirror_path = argv
        application_id = int(raw_application_id)
        run_id = ""
        connection_id = repository_id = 0
    else:
        _operation, run_id, raw_connection_id, raw_repository_id, binding_path, mirror_path = argv
        connection_id, repository_id = int(raw_connection_id), int(raw_repository_id)
    deadline = time.monotonic() + 58

    def read(script: str, arguments: list[str], limit: int = 8192,
             expected_uid: int | None = None,
             expected_gid: int | None = None,
             archive_reconciliation: bool = False) -> dict[str, object] | tuple[dict[str, object], dict[str, object]]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise client.BrokerError("timeout")
        return supervised_v2_read(
            script, arguments, min(remaining, 50), limit, policy, journal,
            root_call=root_call, check_source=check_source,
            expected_uid=expected_uid, expected_gid=expected_gid,
            archive_reconciliation=archive_reconciliation,
        )

    receipt_args = (["reconcile_receipt", ticket_id, raw_application_id] if reconcile else
                    ["receipt", run_id, raw_connection_id, raw_repository_id])
    prior = read("apply_receipt", receipt_args)
    if reconcile:
        if type(prior) is not dict:
            raise client.BrokerError()
        if prior != {"status": "absent", "ticket_id": ticket_id,
                     "application_id": application_id}:
            if (set(prior) != {"status", "ticket_id", "application_id",
                               "reconciliation_id", "valid_until"}
                    or prior["status"] != "already_recorded"
                    or prior["ticket_id"] != ticket_id
                    or type(prior["application_id"]) is not int
                    or prior["application_id"] != application_id
                    or type(prior["reconciliation_id"]) is not int
                    or not 0 < prior["reconciliation_id"] < 2**63
                    or type(prior["valid_until"]) is not str):
                raise client.BrokerError()
            return prior
    else:
        if prior.get("status") != "absent":
            if (prior.get("run_id") != run_id or prior.get("connection_id") != connection_id
                    or prior.get("repository_id") != repository_id):
                raise client.BrokerError()
            return prior
        if prior != {"status": "absent", "run_id": run_id}:
            raise client.BrokerError()
    try:
        active = apply_policy.load_policy()
        account = pwd.getpwuid(active.provider_uid)
    except (apply_policy.ApplyPolicyError, KeyError, OSError) as exc:
        raise client.BrokerError() from exc
    provider_gid = account.pw_gid
    if (active.provider_uid in {policy.fetch_uid, policy.broker_uid,
                                       policy.rails_uid, policy.resolver_uid}
            or type(provider_gid) is not int or not 0 < provider_gid < 2**31
            or provider_gid == policy.ipc_gid):
        raise client.BrokerError()
    if not reconcile:
        try:
            selected = active.binding(connection_id)
        except apply_policy.ApplyPolicyError as exc:
            raise client.BrokerError() from exc
        if (binding_path != selected["binding_config_path"]
                or mirror_path != selected["mirror_config_path"]):
            raise client.BrokerError()
    preflight_args = (["reconcile_preflight", ticket_id, raw_application_id] if reconcile else
                      ["preflight", run_id, raw_connection_id, raw_repository_id])
    before = read("apply_preflight", preflight_args)
    if reconcile:
        if (type(before) is not dict
                or set(before) != {"status", "ticket_id", "application_id", "fresh_audit_id",
                                   "connection_id", "repository_id", "sync_binding", "mirror",
                                   "audit", "policy"}
                or before["status"] != "ready" or before["ticket_id"] != ticket_id
                or type(before["application_id"]) is not int
                or before["application_id"] != application_id
                or type(before["fresh_audit_id"]) is not int
                or not 0 < before["fresh_audit_id"] < 2**63
                or type(before["connection_id"]) is not int
                or type(before["repository_id"]) is not int):
            raise client.BrokerError()
        connection_id, repository_id = before["connection_id"], before["repository_id"]
        raw_connection_id, raw_repository_id = str(connection_id), str(repository_id)
    else:
        if type(before) is not dict:
            raise client.BrokerError()
    if connection_id not in active.connection_ids:
        raise client.BrokerError()
    if reconcile:
        try:
            selected = active.binding(connection_id)
        except apply_policy.ApplyPolicyError as exc:
            raise client.BrokerError() from exc
        if (binding_path != selected["binding_config_path"]
                or mirror_path != selected["mirror_config_path"]):
            raise client.BrokerError()
    if (set(before) != ({"status", "ticket_id", "application_id", "fresh_audit_id",
                         "connection_id", "repository_id", "sync_binding", "mirror", "audit", "policy"}
                        if reconcile else
                        {"status", "run_id", "connection_id", "repository_id",
                         "sync_binding", "mirror", "audit", "policy"})
            or before["status"] != "ready" or (not reconcile and before["run_id"] != run_id)
            or before["connection_id"] != connection_id
            or before["repository_id"] != repository_id
            or not isinstance(before["sync_binding"], dict)
            or not isinstance(before["audit"], dict)
            or before["policy"] != {
                "deployment_id": active.deployment_id, "generation": active.generation,
                "policy_sha256": active.sha256, "provider_uid": active.provider_uid,
            }):
        raise client.BrokerError()
    audit = before["audit"]
    rails_binding = before["sync_binding"]
    if (not isinstance(rails_binding, dict)
            or any(rails_binding.get(key) != selected[key] for key in (
                "connection_id", "project_id", "repository_id", "provider",
                "provider_instance", "external_repository_id"))
            or before["mirror"] != selected["mirror"]):
        raise client.BrokerError()
    if (set(audit) != {"provider", "ref", "checkpoint_sha", "provider_head_sha",
                       "checked_at", "request_fingerprint", "binding_digest",
                       "binding_config_sha256", "binding_file_identity_sha256",
                       "mirror_config_sha256", "mirror_file_identity_sha256"}
            or type(audit["provider"]) is not str
            or audit["provider"] not in PROVIDERS
            or type(audit["provider_head_sha"]) is not str
            or SHA1.fullmatch(audit["provider_head_sha"]) is None
            or type(audit["checkpoint_sha"]) is not str
            or SHA1.fullmatch(audit["checkpoint_sha"]) is None
            or type(audit["binding_digest"]) is not str
            or SHA256.fullmatch(audit["binding_digest"]) is None
            or any(type(audit[key]) is not str or SHA256.fullmatch(audit[key]) is None
                   for key in ("binding_config_sha256", "binding_file_identity_sha256",
                               "mirror_config_sha256", "mirror_file_identity_sha256",
                               "request_fingerprint"))
            or type(audit["checked_at"]) is not str):
        raise client.BrokerError()
    if audit["provider"] != selected["provider"] or audit["ref"] != selected["ref"]:
        raise client.BrokerError()
    snapshot_data = {
        "connection_id": connection_id, "repository_id": repository_id,
        "sync_binding": rails_binding, "policy": before["policy"],
        "selected_binding": selected,
    }
    if reconcile:
        snapshot_data["reconciliation"] = {"ticket_id": ticket_id,
                                             "application_id": application_id}
    snapshot = _canonical_json(snapshot_data).decode("ascii")
    observe_args = [
        "--supervised-observe", "--binding-config", selected["binding_config_path"],
        "--mirror-config", selected["mirror_config_path"], "--connection-id", raw_connection_id,
        "--repository-id", raw_repository_id, "--preflight", snapshot,
        "--preflight-sha256", hashlib.sha256(snapshot.encode("ascii")).hexdigest(),
        "--provider-uid", str(active.provider_uid),
    ]
    observation_reply = read("apply_observe", observe_args,
                             expected_uid=active.provider_uid,
                             expected_gid=provider_gid,
                             archive_reconciliation=reconcile)
    if reconcile:
        if (type(observation_reply) is not tuple or len(observation_reply) != 2):
            raise client.BrokerError()
        observed, proof = observation_reply
    else:
        observed = observation_reply
    if (set(observed) != {"connection_id", "repository_id", "provider", "ref",
                          "provider_head_sha", "checked_at", "source", "authoritative",
                          "persisted", "binding_semantic", "mirror_semantic",
                          "provider_binding_config_sha256",
                          "provider_binding_file_identity_sha256",
                          "provider_mirror_config_sha256",
                          "provider_mirror_file_identity_sha256",
                          "provider_binding_metadata_sha256",
                          "provider_mirror_metadata_sha256",
                          "provider_token_metadata_sha256"}
            or observed["connection_id"] != connection_id
            or observed["repository_id"] != repository_id
            or observed["provider"] != audit["provider"]
            or observed["ref"] != audit["ref"]
            or observed["provider_head_sha"] != audit["provider_head_sha"]
            or observed["source"] != "provider_api"
            or observed["authoritative"] is not False
            or observed["persisted"] is not False
            or not isinstance(observed["binding_semantic"], dict)
            or not isinstance(observed["mirror_semantic"], dict)
            or observed["mirror_semantic"].get("mirror") != selected["mirror"]
            or observed["mirror_semantic"].get("provider") != selected["provider"]
            or observed["mirror_semantic"].get("remote") != selected["remote"]
            or observed["mirror_semantic"].get("ref") != selected["ref"]
            or not UTC_SECONDS.fullmatch(observed["checked_at"])):
        raise client.BrokerError()
    binding_semantic = observed["binding_semantic"]
    sync_binding = before["sync_binding"]
    mirror_semantic = observed["mirror_semantic"]
    if (set(binding_semantic) != {"connection_id", "project_id", "provider",
                                 "provider_instance", "external_project_id",
                                 "external_repository_id", "repository_path"}
            or set(mirror_semantic) != {"mirror", "provider", "remote", "ref"}
            or type(binding_semantic["repository_path"]) is not str
            or type(mirror_semantic["remote"]) is not str):
        raise client.BrokerError()
    for key in ("connection_id", "project_id", "provider", "provider_instance",
                "external_project_id", "external_repository_id", "repository_path"):
        if binding_semantic.get(key) != selected.get(key):
            raise client.BrokerError()
    for observed_key, policy_key in (
            ("provider_binding_config_sha256", "binding_config_sha256"),
            ("provider_mirror_config_sha256", "mirror_config_sha256")):
        if observed[observed_key] != selected[policy_key]:
            raise client.BrokerError()
    try:
        from tools import git_host_sync_provider_head as provider_head
        binding = provider_head.readback.Binding(
            connection_id=connection_id,
            project_id=binding_semantic["project_id"],
            provider=binding_semantic["provider"],
            provider_instance=binding_semantic["provider_instance"],
            external_repository_id=binding_semantic["external_repository_id"],
            repository_path=binding_semantic["repository_path"],
            token_file=Path("/dev/null"),
            external_project_id=binding_semantic["external_project_id"],
        )
        provider_head._mirror_binding(
            binding, (Path(before["mirror"]), mirror_semantic["provider"],
                      mirror_semantic["remote"], mirror_semantic["ref"]),
        )
    except (ValueError, TypeError, KeyError, provider_head.readback.ReadbackError) as exc:
        raise client.BrokerError() from exc
    for key in ("provider_binding_config_sha256", "provider_binding_file_identity_sha256",
                "provider_mirror_config_sha256", "provider_mirror_file_identity_sha256"):
        if type(observed[key]) is not str or SHA256.fullmatch(observed[key]) is None:
            raise client.BrokerError()
    for observed_key, policy_key in (
            ("provider_binding_metadata_sha256", "binding_metadata_sha256"),
            ("provider_mirror_metadata_sha256", "mirror_metadata_sha256"),
            ("provider_token_metadata_sha256", "token_metadata_sha256")):
        if observed[observed_key] != selected[policy_key]:
            raise client.BrokerError()
    after = read("apply_preflight", preflight_args)
    if after != before or apply_policy.load_policy() != active:
        raise client.BrokerError()
    if reconcile:
        data = {
            "ticket_id": ticket_id, "application_id": application_id,
            "fresh_audit_id": before["fresh_audit_id"],
            "provider_uid": active.provider_uid, "provider_gid": provider_gid,
            "observed": observed, **proof,
        }
        result = read("apply_internal", ["reconcile_commit",
                                         _canonical_json(data).decode("ascii")])
        if (type(result) is not dict
                or set(result) != {"status", "application_id", "reconciliation_id",
                                   "valid_until"}
                or result["status"] != "reopened"
                or type(result["application_id"]) is not int
                or result["application_id"] != application_id
                or type(result["reconciliation_id"]) is not int
                or not 0 < result["reconciliation_id"] < 2**63
                or type(result["valid_until"]) is not str):
            raise client.BrokerError()
        return result
    data = {
        "run_id": run_id, "connection_id": connection_id,
        "repository_id": repository_id,
        "observed_head_sha": observed["provider_head_sha"],
        "provider_observed_at": observed["checked_at"],
        "deployment_id": active.deployment_id, "generation": active.generation,
        "policy_sha256": active.sha256, "provider_uid": active.provider_uid,
        "audit_binding_config_sha256": audit["binding_config_sha256"],
        "audit_binding_file_identity_sha256": audit["binding_file_identity_sha256"],
        "audit_mirror_config_sha256": audit["mirror_config_sha256"],
        "audit_mirror_file_identity_sha256": audit["mirror_file_identity_sha256"],
    }
    for key in ("provider_binding_config_sha256", "provider_binding_file_identity_sha256",
                "provider_mirror_config_sha256", "provider_mirror_file_identity_sha256"):
        data[key] = observed[key]
    result = read("apply_internal", ["apply", _canonical_json(data).decode("ascii")])
    if (result.get("run_id") != run_id or result.get("connection_id") != connection_id
            or result.get("repository_id") != repository_id):
        raise client.BrokerError()
    return result


def _state_call(role: str, request: dict[str, object]) -> dict[str, object]:
    from tools.git_host_push_head_audit_state import call_state

    try:
        return call_state(role, request)
    except ValueError as exc:
        raise client.BrokerError() from exc


def _launcher_identity(journal: BrokerRunJournal, policy: client.Policy,
                       root_call: Callable[[dict[str, object], client.Policy],
                                           tuple[dict[str, object], int | None]]) -> str:
    response, descriptor = root_call({"operation": "identity",
                                      "broker_instance": journal.instance}, policy)
    if (descriptor is not None or not isinstance(response, dict)
            or set(response) != {"ok", "broker_instance", "launcher_instance", "boot_id"}
            or response["ok"] is not True or response["broker_instance"] != journal.instance
            or not _uuid4(response["launcher_instance"])
            or response["boot_id"] != journal.boot_id):
        raise client.BrokerError()
    return response["launcher_instance"]


def _audit_state(run_id: str, fingerprint: str, deployment_id: str, generation: int,
                 repository_id: int, *, operation: str, policy_sha256: str | None,
                 state_call: Callable[[str, dict[str, object]], dict[str, object]]) -> dict[str, object]:
    request: dict[str, object] = {"operation": operation, "run_id": run_id,
                                  "fingerprint": fingerprint}
    if operation == "status_final":
        request["policy_sha256"] = policy_sha256
    result = state_call("broker", request)
    if (not isinstance(result, dict) or set(result) != {
            "status", "run_id", "request_fingerprint", "deployment_id",
            "policy_generation", "connection_id", "repository_id"}
            or result["status"] != ("inflight" if operation == "status_final" else "abort_requested")
            or result["run_id"] != run_id or result["request_fingerprint"] != fingerprint
            or result["deployment_id"] != deployment_id
            or type(result["policy_generation"]) is not int or result["policy_generation"] != generation
            or type(result["repository_id"]) is not int or result["repository_id"] != repository_id
            or type(result["connection_id"]) is not int or result["connection_id"] <= 0):
        raise client.BrokerError()
    return result


def _valid_final_receipt(result: object, run_id: str, fingerprint: str,
                         data: dict[str, object]) -> bool:
    keys = {"status", "run_id", "request_fingerprint", "connection_id", "repository_id",
            "provider", "ref", "classification", "checkpoint_sha", "provider_head_sha",
            "work_present", "checked_at", "config_checked_at", "recorded_at", "authoritative"}
    return (isinstance(result, dict) and set(result) == keys
            and result["status"] == "committed" and result["run_id"] == run_id
            and result["request_fingerprint"] == fingerprint and result["authoritative"] is False
            and type(result["connection_id"]) is int and type(result["repository_id"]) is int
            and type(result["work_present"]) is bool
            and all(result[key] == data[key] for key in (
                "connection_id", "repository_id", "provider", "ref", "classification",
                "checkpoint_sha", "provider_head_sha", "work_present", "checked_at",
                "config_checked_at"))
            and isinstance(result["recorded_at"], str)
            and UTC_MICROS.fullmatch(result["recorded_at"]) is not None)


def supervised_v2_final(argv: list[str], timeout: float, output_limit: int,
                        policy: client.Policy, journal: BrokerRunJournal, *,
                        root_call: Callable[[dict[str, object], client.Policy],
                                            tuple[dict[str, object], int | None]] = call_launcher,
                        state_call: Callable[[str, dict[str, object]], dict[str, object]] = _state_call,
                        check_source: bool = True) -> dict[str, object]:
    """Hold one broker run gate through the exact final child and terminal proof."""
    if (policy.version != 2 or os.geteuid() != policy.broker_uid
            or not valid_argv("audit_final", argv)
            or type(timeout) not in (int, float) or not 0 < timeout <= 60
            or type(output_limit) is not int or not 0 < output_limit <= SCRIPTS["audit_final"][1]):
        raise client.BrokerError()
    if check_source and not _safe_script(ROOT / "tools" / SCRIPTS["audit_final"][0]):
        raise client.BrokerError()
    run_id, fingerprint, deployment_id, generation = argv[1:5]
    data = json.loads(argv[5])
    with journal.gate(run_id):
        state = _audit_state(run_id, fingerprint, deployment_id, int(generation),
                             data["repository_id"], operation="status_final",
                             policy_sha256=data["policy_sha256"], state_call=state_call)
        if state["connection_id"] != data["connection_id"]:
            raise client.BrokerError()
        launcher_instance = _launcher_identity(journal, policy, root_call)
        value = {"script": "audit_final", "argv": argv, "timeout": timeout,
                 "output_limit": output_limit, "run_id": run_id,
                 "fingerprint": fingerprint, "nonce": secrets.token_hex(16),
                 "broker_instance": journal.instance}
        request = launcher.parse_launch_request(value)
        journal.begin(request, launcher_instance)
        journal.mark_prepared(request)
        response, pidfd = root_call({"operation": "launch", **value}, policy)
        if type(pidfd) is not int or pidfd < 0:
            raise client.BrokerError()
        try:
            if not isinstance(response, dict):
                raise client.BrokerError()
            attestation = response.get("attestation")
            result = response.get("result")
            if (response.get("ok") is not True
                    or not isinstance(attestation, dict) or not isinstance(result, dict)
                    or verify_launcher_attestation(attestation, request, pidfd,
                                                   journal.boot_id) != launcher_instance):
                raise client.BrokerError()
            journal.mark_reaped(request, attestation, pidfd)
        except Exception as exc:
            journal.ambiguous.add(run_id)
            journal.pidfds.setdefault(run_id, pidfd)
            raise client.BrokerError() from exc
        if (attestation["exit_code"] != 0
                or not _valid_final_receipt(result, run_id, fingerprint, data)):
            raise client.BrokerError()
        return result


def _live_child_status(request: launcher.LaunchRequest, retained: int,
                       launcher_instance: str, boot_id: str,
                       policy: client.Policy,
                       root_call: Callable[[dict[str, object], client.Policy],
                                           tuple[dict[str, object], int | None]],
                       *, terminal_sha256: str | None = None,
                       ) -> tuple[dict[str, object], dict[str, object]]:
    response, duplicate = root_call({
        "operation": "status", "run_id": request.run_id,
        "fingerprint": request.fingerprint, "nonce": request.nonce,
        "broker_instance": request.broker_instance,
    }, policy)
    if type(duplicate) is not int or duplicate < 0:
        raise client.BrokerError()
    try:
        if (not isinstance(response, dict)
                or set(response) != {"ok", "result", "attestation"}
                or response["ok"] is not True
                or not isinstance(response["result"], dict)
                or not isinstance(response["attestation"], dict)
                or terminal_sha256 is not None
                and response["attestation"].get("record_sha256") != terminal_sha256
                or verify_launcher_attestation(response["attestation"], request,
                                               duplicate, boot_id) != launcher_instance
                or verify_launcher_attestation(response["attestation"], request,
                                               retained, boot_id) != launcher_instance):
            raise client.BrokerError()
        return response["result"], response["attestation"]
    finally:
        os.close(duplicate)


def _prove_final_inactive(run_id: str, fingerprint: str, journal: BrokerRunJournal,
                          launcher_instance: str, policy: client.Policy,
                          root_call: Callable[[dict[str, object], client.Policy],
                                              tuple[dict[str, object], int | None]],
                          ) -> tuple[dict[str, object], dict[str, object]] | None:
    if journal.exists(run_id):
        record = journal.load(run_id)
        if (record["fingerprint"] != fingerprint
                or record["launcher_instance"] != launcher_instance
                or record["boot_id"] != journal.boot_id):
            raise client.BrokerError()
        nonce = record["nonce"]
    else:
        nonce = secrets.token_hex(16)
        placeholder = launcher.LaunchRequest("audit_final", (), 1, 1, run_id, fingerprint,
                                              nonce, journal.instance)
        record = journal.begin(placeholder, launcher_instance)
    final_request = launcher.LaunchRequest("audit_final", (), 1, 1, run_id,
                                           fingerprint, nonce, journal.instance)
    if record["state"] == "not_launched":
        result, descriptor = root_call({
            "operation": "no_launch", "script": "audit_final", "run_id": run_id,
            "fingerprint": fingerprint, "nonce": nonce,
            "broker_instance": journal.instance,
            "launcher_instance": launcher_instance, "boot_id": journal.boot_id,
        }, policy)
        if (descriptor is not None or not isinstance(result, dict) or set(result) != {"ok", "attestation"}
                or result["ok"] is not True or not isinstance(result["attestation"], dict)):
            raise client.BrokerError()
        root_record = result["attestation"]
        verify_no_launch_attestation(root_record, final_request,
                                     launcher_instance, journal.boot_id)
        if record["root_marker_sha256"] is None:
            journal.mark_no_launch_barred(final_request, root_record)
        elif record["root_marker_sha256"] != root_record["record_sha256"]:
            raise client.BrokerError()
        return
    if record["state"] != "reaped":
        raise client.BrokerError()
    retained = journal.pidfds.get(run_id)
    if type(retained) is not int or retained < 0:
        raise client.BrokerError()
    return _live_child_status(final_request, retained, launcher_instance,
                              journal.boot_id, policy, root_call,
                              terminal_sha256=record["terminal_sha256"])


def supervised_v2_abort(argv: list[str], timeout: float, output_limit: int,
                        policy: client.Policy, journal: BrokerRunJournal, *,
                        root_call: Callable[[dict[str, object], client.Policy],
                                            tuple[dict[str, object], int | None]] = call_launcher,
                        state_call: Callable[[str, dict[str, object]], dict[str, object]] = _state_call,
                        check_source: bool = True) -> dict[str, object]:
    """Prove the exact final child cannot commit before launching abort."""
    if (policy.version != 2 or os.geteuid() != policy.broker_uid
            or not valid_argv("audit_abort", argv)
            or type(timeout) not in (int, float) or not 0 < timeout <= 60
            or type(output_limit) is not int or not 0 < output_limit <= SCRIPTS["audit_abort"][1]):
        raise client.BrokerError()
    if check_source and not _safe_script(ROOT / "tools" / SCRIPTS["audit_abort"][0]):
        raise client.BrokerError()
    run_id, fingerprint, deployment_id, generation = argv[1:5]
    repository_id = int(argv[5])
    with journal.gate(run_id):
        _audit_state(run_id, fingerprint, deployment_id, int(generation), repository_id,
                     operation="status_abort", policy_sha256=None, state_call=state_call)
        launcher_instance = _launcher_identity(journal, policy, root_call)
        _prove_final_inactive(run_id, fingerprint, journal, launcher_instance,
                              policy, root_call)
        value = {"script": "audit_abort", "argv": argv, "timeout": timeout,
                 "output_limit": output_limit, "run_id": run_id,
                 "fingerprint": fingerprint, "nonce": secrets.token_hex(16),
                 "broker_instance": journal.instance}
        request = launcher.parse_launch_request(value)
        final_record = journal.load(run_id)
        if request.nonce == final_record["nonce"]:
            raise client.BrokerError()
        journal.begin_abort(request, launcher_instance)
        response, pidfd = root_call({"operation": "launch", **value}, policy)
        if type(pidfd) is not int or pidfd < 0:
            raise client.BrokerError()
        try:
            if not isinstance(response, dict):
                raise client.BrokerError()
            attestation = response.get("attestation")
            result = response.get("result")
            if (response.get("ok") is not True or not isinstance(attestation, dict)
                    or not isinstance(result, dict)
                    or verify_launcher_attestation(attestation, request, pidfd,
                                                   journal.boot_id) != launcher_instance):
                raise client.BrokerError()
            journal.abort_pidfds[run_id] = pidfd
        except Exception as exc:
            journal.ambiguous.add(run_id)
            journal.abort_pidfds.setdefault(run_id, pidfd)
            raise client.BrokerError() from exc
        if (attestation["exit_code"] != 0 or result != {
                "status": "aborted", "run_id": run_id,
                "request_fingerprint": fingerprint}):
            raise client.BrokerError()
        return result


def _terminal_state(run_id: str, fingerprint: str,
                    state_call: Callable[[str, dict[str, object]], dict[str, object]],
                    ) -> dict[str, object]:
    state = state_call("broker", {"operation": "status_terminal", "run_id": run_id,
                                   "fingerprint": fingerprint})
    if (not isinstance(state, dict) or set(state) != {
            "status", "run_id", "request_fingerprint", "deployment_id",
            "policy_generation", "connection_id", "repository_id"}
            or type(state["status"]) is not str
            or state["status"] not in {"completed", "aborted"}
            or state["run_id"] != run_id
            or state["request_fingerprint"] != fingerprint
            or not _uuid4(state["deployment_id"])
            or type(state["policy_generation"]) is not int
            or not 0 < state["policy_generation"] <= 2**63 - 1
            or type(state["connection_id"]) is not int
            or not 0 < state["connection_id"] <= 2**63 - 1
            or type(state["repository_id"]) is not int
            or not 0 < state["repository_id"] <= 2**63 - 1):
        raise client.BrokerError()
    return state


def _committed_release_receipt(result: object, run_id: str, fingerprint: str,
                               state: dict[str, object]) -> bool:
    keys = {"status", "run_id", "request_fingerprint", "connection_id", "repository_id",
            "provider", "ref", "classification", "checkpoint_sha", "provider_head_sha",
            "work_present", "checked_at", "config_checked_at", "recorded_at", "authoritative"}
    if (not isinstance(result, dict) or set(result) != keys
            or result["status"] != "committed" or result["run_id"] != run_id
            or result["request_fingerprint"] != fingerprint
            or result["connection_id"] != state["connection_id"]
            or result["repository_id"] != state["repository_id"]
            or type(result["provider"]) is not str
            or result["provider"] not in PROVIDERS
            or not _audit_ref(result["ref"])
            or type(result["classification"]) is not str
            or result["classification"] not in {"queued_work", "uninitialized",
                                                 "matching_at_read", "head_diverged_at_read"}
            or type(result["work_present"]) is not bool
            or result["authoritative"] is not False):
        return False
    for key in ("checkpoint_sha", "provider_head_sha"):
        value = result[key]
        if value is not None and (not isinstance(value, str) or SHA1.fullmatch(value) is None):
            return False
    if (not isinstance(result["config_checked_at"], str)
            or UTC_MICROS.fullmatch(result["config_checked_at"]) is None
            or not isinstance(result["recorded_at"], str)
            or UTC_MICROS.fullmatch(result["recorded_at"]) is None
            or result["checked_at"] is not None
            and (not isinstance(result["checked_at"], str)
                 or UTC_SECONDS.fullmatch(result["checked_at"]) is None)):
        return False
    classification = result["classification"]
    if classification == "queued_work":
        return (result["work_present"] is True and result["provider_head_sha"] is None
                and result["checked_at"] is None)
    if classification == "uninitialized":
        return (result["work_present"] is False and result["checkpoint_sha"] is None
                and result["provider_head_sha"] is None and result["checked_at"] is None)
    return (result["work_present"] is False and result["checkpoint_sha"] is not None
            and result["provider_head_sha"] is not None and result["checked_at"] is not None
            and (result["provider_head_sha"] == result["checkpoint_sha"])
            == (classification == "matching_at_read"))


def supervised_v2_release(run_id: str, fingerprint: str, policy: client.Policy,
                          journal: BrokerRunJournal, *,
                          root_call: Callable[[dict[str, object], client.Policy],
                                              tuple[dict[str, object], int | None]] = call_launcher,
                          state_call: Callable[[str, dict[str, object]], dict[str, object]] = _state_call,
                          ) -> dict[str, object]:
    """Retire only exact root proofs after a durable terminal state is verified."""
    if (policy.version != 2 or os.geteuid() != policy.broker_uid
            or not isinstance(run_id, str) or RUN_ID.fullmatch(run_id) is None
            or not isinstance(fingerprint, str) or SHA256.fullmatch(fingerprint) is None):
        raise client.BrokerError()
    with journal.gate(run_id):
        state = _terminal_state(run_id, fingerprint, state_call)
        result = {"status": "released", "run_id": run_id,
                  "request_fingerprint": fingerprint}
        if not journal.exists(run_id):
            raise client.BrokerError()
        final = journal.load(run_id)
        if final["fingerprint"] != fingerprint:
            raise client.BrokerError()
        if run_id in journal.released:
            return result
        launcher_instance = _launcher_identity(journal, policy, root_call)
        if final["launcher_instance"] != launcher_instance:
            raise client.BrokerError()
        if (final["state"] == "not_launched"
                and final["root_marker_sha256"] is None):
            raise client.BrokerError()
        final_proof = _prove_final_inactive(run_id, fingerprint, journal,
                                            launcher_instance, policy, root_call)
        proofs: list[tuple[str, int, dict[str, int]]] = []
        if final["state"] == "reaped":
            if final_proof is None:
                raise client.BrokerError()
            final_result, final_attestation = final_proof
            if state["status"] == "completed":
                if (final_attestation["exit_code"] != 0
                        or not _committed_release_receipt(final_result, run_id,
                                                          fingerprint, state)):
                    raise client.BrokerError()
            elif (final_attestation["exit_code"] != 1
                  or final_result != {"status": "unavailable"}):
                raise client.BrokerError()
            proofs.append((final["nonce"], journal.pidfds[run_id], journal.pidfds))
        elif (final["state"] != "not_launched" or final_proof is not None
              or state["status"] != "aborted"):
            raise client.BrokerError()
        marker = journal.abort_record(run_id, fingerprint)
        if state["status"] == "aborted" and marker is None:
            raise client.BrokerError()
        if marker is None:
            if run_id in journal.abort_pidfds:
                raise client.BrokerError()
        else:
            retained = journal.abort_pidfds.get(run_id)
            if type(retained) is not int or retained < 0:
                raise client.BrokerError()
            abort_request = launcher.LaunchRequest("audit_abort", (), 1, 1, run_id,
                                                   fingerprint, marker["nonce"], journal.instance)
            abort_result, abort_attestation = _live_child_status(
                abort_request, retained, launcher_instance, journal.boot_id,
                policy, root_call)
            if state["status"] == "aborted":
                if (abort_attestation["exit_code"] != 0
                        or abort_result != {"status": "aborted", "run_id": run_id,
                                            "request_fingerprint": fingerprint}):
                    raise client.BrokerError()
            elif (abort_attestation["exit_code"] != 1
                  or abort_result != {"status": "unavailable"}):
                raise client.BrokerError()
            proofs.append((marker["nonce"], retained, journal.abort_pidfds))
        for nonce, retained, owned in proofs:
            retired, other_fd = root_call({
                "operation": "retire", "run_id": run_id,
                "fingerprint": fingerprint, "nonce": nonce,
                "broker_instance": journal.instance,
            }, policy)
            if retired != {"ok": True, "retired": True} or other_fd is not None:
                if other_fd is not None:
                    os.close(other_fd)
                raise client.BrokerError()
            os.close(retained)
            del owned[run_id]
        journal.released.add(run_id)
        return result


def dispatch(request: object, peer_uid: int, policy: client.Policy,
             runner: Callable[..., tuple[int, bytes]] = run_bounded,
             *, check_source: bool = True, journal: BrokerRunJournal | None = None,
             root_call: Callable[[dict[str, object], client.Policy],
                                 tuple[dict[str, object], int | None]] = call_launcher,
             state_call: Callable[[str, dict[str, object]], dict[str, object]] = _state_call) -> dict[str, object]:
    """Reject unknown roles and operations before launching Rails."""
    if policy.version == 2:
        if isinstance(request, dict) and request.get("operation") == "audit_release":
            if (peer_uid != policy.resolver_uid or set(request) != {
                    "operation", "run_id", "fingerprint"} or journal is None):
                raise client.BrokerError()
            return supervised_v2_release(request["run_id"], request["fingerprint"],
                                         policy, journal, root_call=root_call,
                                         state_call=state_call)
        script, argv, timeout, output_limit = validate_v2_request(request, peer_uid, policy)
        if journal is None:
            raise client.BrokerError()
        if script == "audit_final":
            return supervised_v2_final(argv, timeout, output_limit, policy, journal,
                                       root_call=root_call, state_call=state_call,
                                       check_source=check_source)
        if script == "audit_abort":
            return supervised_v2_abort(argv, timeout, output_limit, policy, journal,
                                       root_call=root_call, state_call=state_call,
                                       check_source=check_source)
        if script == "apply_commit":
            return supervised_v2_apply(argv, policy, journal, root_call=root_call,
                                       check_source=check_source)
        return supervised_v2_read(script, argv, timeout, output_limit, policy, journal,
                                  root_call=root_call, check_source=check_source)
    if policy.version != 1 or peer_uid != policy.fetch_uid or not isinstance(request, dict) or set(request) != {
        "script", "argv", "timeout", "output_limit"
    }:
        raise client.BrokerError()
    script = request["script"]
    argv = request["argv"]
    timeout = request["timeout"]
    output_limit = request["output_limit"]
    if (not isinstance(script, str) or script not in LEGACY_SCRIPTS or not valid_argv(script, argv)
            or type(timeout) not in (int, float) or not 0 < timeout <= 60
            or type(output_limit) is not int or not 0 < output_limit <= SCRIPTS[script][1]):
        raise client.BrokerError()
    command, environment = _v1_command(script, argv, policy, check_source)
    try:
        code, output = runner(command, timeout=timeout,
                              output_limit=output_limit, memory_limit=2 * 1024**3,
                              failure_code="bridge_failed", cwd=ROOT, env=environment)
        if code != 0 or output.count(b"\n") != 1 or not output.endswith(b"\n"):
            raise client.BrokerError()
        return _json_object(output, "bridge_failed")
    except SyncError as exc:
        raise client.BrokerError("timeout" if exc.code == "timeout" else "bridge_failed") from exc


def check_v2_service_runtime(policy: client.Policy) -> None:
    """Pin the broker's non-dumpable isolated Python and root-owned imports."""
    if (type(policy) is not client.Policy or policy.version != 2
            or os.geteuid() != policy.broker_uid or os.geteuid() == 0
            or not sys.flags.isolated or not sys.flags.no_site
            or os.getcwd() != str(ROOT)
            or set(os.environ) - launcher.ALLOWED_SERVICE_ENV):
        raise client.BrokerError()
    try:
        for path in (ROOT, Path(__file__), Path(sys.executable)):
            launcher._trusted_path(path, regular=path.is_file())
        for entry in sys.path:
            if not entry or not Path(entry).is_absolute():
                raise client.BrokerError()
            path = Path(entry)
            launcher._trusted_path(path if path.exists() else path.parent,
                                   regular=path.is_file())
        libc = ctypes.CDLL(None, use_errno=True)
        if (libc.prctl(launcher.PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0
                or libc.prctl(launcher.PR_SET_DUMPABLE, 0, 0, 0, 0) != 0):
            raise client.BrokerError()
        os.umask(0o077)
    except (OSError, launcher.LauncherError) as exc:
        raise client.BrokerError() from exc


def _response(connection: socket.socket, policy: client.Policy,
              journal: BrokerRunJournal | None = None) -> None:
    connection.settimeout(65)
    try:
        credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        _pid, peer_uid, _gid = struct.unpack("3i", credentials)
        if policy.version == 2:
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        raw = client._recv_line(connection, client.MAX_REQUEST,
                                expected_uid=peer_uid if policy.version == 2 else None)
        request = json.loads(raw.decode("utf-8"), object_pairs_hook=client._pairs)
        result = dispatch(request, peer_uid, policy, journal=journal)
        payload = {"ok": True, "result": result}
    except client.BrokerError as exc:
        payload = {"ok": False, "error": exc.code}
    except (OSError, ValueError, UnicodeError, TypeError, RecursionError):
        payload = {"ok": False, "error": "bridge_failed"}
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
    if len(encoded) <= client.MAX_RESPONSE:
        try:
            connection.sendall(encoded)
        except OSError:
            pass


def main() -> int:
    """Accept the root-created broker socket under the selected strict policy."""
    try:
        policy = client.load_policy()
        if os.geteuid() != policy.broker_uid or os.geteuid() == 0:
            raise client.BrokerError()
        journal = None
        if policy.version == 2:
            check_v2_service_runtime(policy)
            journal = BrokerRunJournal(policy)
            _launcher_identity(journal, policy, call_launcher)
        socket_identity = client._check_socket_path(client.SOCKET_PATH, policy)
        if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
            raise client.BrokerError()
        with socket.socket(fileno=3) as listener:
            if not launcher.inherited_listener_matches(listener, client.SOCKET_PATH, socket_identity):
                raise client.BrokerError()
            if policy.version == 2:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            while True:
                connection, _address = listener.accept()
                with connection:
                    if (policy.version == 2
                            and (client._check_socket_path(client.SOCKET_PATH, policy) != socket_identity
                                 or connection.getsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED) != 1)):
                        raise client.BrokerError()
                    _response(connection, policy, journal)
    except (client.BrokerError, OSError):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
