#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Place a fixed Rails child in a root-owned cgroup before it can exec."""

from __future__ import annotations

import ctypes
import array
import fcntl
import hashlib
import json
import os
import pwd
import re
import resource
import select
import signal
import socket
import stat
import struct
import sys
import time
import uuid
from dataclasses import dataclass
from contextlib import contextmanager
from pathlib import Path


CGROUP2_MAGIC = 0x63677270
PR_SET_DUMPABLE = 4
PR_SET_NO_NEW_PRIVS = 38
RUN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
NONCE = re.compile(r"[0-9a-f]{32}\Z")
MAX_OUTPUT = 128 * 1024
MAX_FRAME = 32 * 1024
MAX_RETAINED_PROOFS = 128
ALLOWED_SERVICE_ENV = frozenset({
    "PATH", "LANG", "LISTEN_PID", "LISTEN_FDS", "INVOCATION_ID",
    "JOURNAL_STREAM", "SYSTEMD_EXEC_PID",
})
SOURCE_ROOT = Path(__file__).resolve().parents[1]
SOCKET_PATH = Path("/run/redmine-git-host-rails-launcher/bridge.sock")
JOURNAL_ROOT = Path("/run/redmine-git-host-rails-launcher/journal")
RECONCILIATION_PROOF_ROOT = Path(
    "/var/lib/redmine-git-host-push-head-apply/reconciliation-proofs")
CGROUP_ROOT = Path("/sys/fs/cgroup/redmine-git-host-rails-launcher")
SCRIPT_IDS = {
    "readback": "git_host_change_request_readback_bridge.rb",
    "known_audit": "git_host_change_request_readback_bridge.rb",
    "snapshot": "git_host_change_request_snapshot_bridge.rb",
    "discovery_snapshot": "git_host_change_request_discovery_snapshot_bridge.rb",
    "refresh": "git_host_change_request_refresh_bridge.rb",
    "discovered_state": "git_host_change_request_discovered_state_bridge.rb",
    "audit_reserve": "git_host_push_head_audit_bridge.rb",
    "audit_receipt": "git_host_push_head_audit_bridge.rb",
    "audit_abort": "git_host_push_head_audit_bridge.rb",
    "audit_final": "git_host_push_head_audit_bridge.rb",
    "apply_receipt": "git_host_push_head_apply_bridge.rb",
    "apply_commit": "git_host_push_head_apply_bridge.rb",
    "apply_preflight": "git_host_push_head_apply_bridge.rb",
    "apply_internal": "git_host_push_head_apply_bridge.rb",
    "apply_observe": "git_host_push_head_apply_once.py",
}


class LauncherError(RuntimeError):
    """The launcher cannot prove an exact, isolated child termination."""


@dataclass(frozen=True)
class ChildProof:
    child_pid: int
    pidfd: int
    cgroup_path: Path
    exit_code: int
    output: bytes


@dataclass(frozen=True)
class LaunchRequest:
    script: str
    argv: tuple[str, ...]
    timeout: int | float
    output_limit: int
    run_id: str
    fingerprint: str
    nonce: str
    broker_instance: str | None = None


def _uuid4(value: object) -> bool:
    try:
        parsed = uuid.UUID(value)
    except (ValueError, TypeError, AttributeError):
        return False
    return parsed.version == 4 and str(parsed) == value


def _canonical_json(value: dict[str, object]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class LaunchJournal:
    """Root-only launch proof; records alone never authorize an abort."""

    def __init__(self, root: Path = JOURNAL_ROOT, cgroup_root: Path = CGROUP_ROOT) -> None:
        self.root = root
        self.cgroup_root = cgroup_root
        _trusted_path(root, regular=False)
        if stat.S_IMODE(root.stat().st_mode) != 0o700:
            raise LauncherError("journal_unavailable")

    def _path(self, request: LaunchRequest) -> Path:
        if (type(request) is not LaunchRequest or not RUN_ID.fullmatch(request.run_id)
                or not SHA256.fullmatch(request.fingerprint) or not NONCE.fullmatch(request.nonce)):
            raise LauncherError("journal_unavailable")
        return self.root / f"{request.run_id}-{request.nonce}.json"

    def _record(self, data: dict[str, object]) -> bytes:
        body = _canonical_json(data)
        return _canonical_json({**data, "record_sha256": hashlib.sha256(body).hexdigest()}) + b"\n"

    def _load(self, path: Path) -> dict[str, object]:
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 4096):
                raise LauncherError("journal_unavailable")
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                raw = os.read(fd, 4097)
                if len(raw) != info.st_size:
                    raise LauncherError("journal_unavailable")
            finally:
                os.close(fd)
            value = json.loads(raw)
            if not isinstance(value, dict) or "record_sha256" not in value:
                raise LauncherError("journal_unavailable")
            digest = value.pop("record_sha256")
            if raw != self._record(value) or digest != hashlib.sha256(_canonical_json(value)).hexdigest():
                raise LauncherError("journal_unavailable")
            value["record_sha256"] = digest
            return value
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError) as exc:
            raise LauncherError("journal_unavailable") from exc

    def prepare(self, request: LaunchRequest, broker_instance: str,
                launcher_instance: str, boot_id: str) -> dict[str, object]:
        for value in (broker_instance, launcher_instance, boot_id):
            try:
                parsed = uuid.UUID(value)
                if str(parsed) != value or parsed.version != 4:
                    raise LauncherError("journal_unavailable")
            except (ValueError, TypeError, AttributeError) as exc:
                raise LauncherError("journal_unavailable") from exc
        path = self._path(request)
        record = {
            "state": "launch_prepared", "run_id": request.run_id,
            "fingerprint": request.fingerprint, "nonce": request.nonce,
            "broker_instance": broker_instance,
            "launcher_instance": launcher_instance, "boot_id": boot_id,
        }
        raw = self._record(record)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                if os.write(fd, raw) != len(raw):
                    raise LauncherError("journal_unavailable")
                os.fsync(fd)
            finally:
                os.close(fd)
            _sync_dir(self.root)
            return self._load(path)
        except OSError as exc:
            raise LauncherError("journal_unavailable") from exc

    def mark_not_launched(self, request: LaunchRequest, broker_instance: str,
                          launcher_instance: str, boot_id: str) -> dict[str, object]:
        """Permanently bar this launch nonce before attesting no child existed."""
        path = self._path(request)
        record = {
            "state": "not_launched", "run_id": request.run_id,
            "fingerprint": request.fingerprint, "nonce": request.nonce,
            "broker_instance": broker_instance,
            "launcher_instance": launcher_instance, "boot_id": boot_id,
        }
        raw = self._record(record)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                if os.write(fd, raw) != len(raw):
                    raise LauncherError("journal_unavailable")
                os.fsync(fd)
            finally:
                os.close(fd)
            _sync_dir(self.root)
            return self._load(path)
        except FileExistsError:
            existing = self._load(path)
            if existing != {**record, "record_sha256": hashlib.sha256(_canonical_json(record)).hexdigest()}:
                raise LauncherError("proof_unavailable")
            return existing
        except OSError as exc:
            raise LauncherError("journal_unavailable") from exc

    def mark_reaped(self, request: LaunchRequest, proof: ChildProof,
                    broker_instance: str, launcher_instance: str, boot_id: str,
                    target_uid: int | None = None,
                    target_gid: int | None = None) -> dict[str, object]:
        path = self._path(request)
        prepared = self._load(path)
        if (prepared.get("state") != "launch_prepared"
                or any(prepared.get(key) != value for key, value in (
                    ("run_id", request.run_id), ("fingerprint", request.fingerprint),
                    ("nonce", request.nonce), ("broker_instance", broker_instance),
                    ("launcher_instance", launcher_instance), ("boot_id", boot_id)))
                or proof.cgroup_path != self.cgroup_root / f"{request.run_id}-{request.nonce}"
                or type(proof.exit_code) is not int or not 0 <= proof.exit_code <= 255
                or not _cgroup_empty(proof.cgroup_path)):
            raise LauncherError("journal_unavailable")
        poller = select.poll()
        poller.register(proof.pidfd, select.POLLIN)
        if not poller.poll(0):
            raise LauncherError("journal_unavailable")
        record = {
            "state": "reaped", "run_id": request.run_id,
            "fingerprint": request.fingerprint, "nonce": request.nonce,
            "broker_instance": broker_instance,
            "launcher_instance": launcher_instance, "boot_id": boot_id,
            "child_pid": proof.child_pid, "pidfd_inode": os.fstat(proof.pidfd).st_ino,
            "cgroup_path": str(proof.cgroup_path), "exit_code": proof.exit_code,
            "cgroup_dev": proof.cgroup_path.stat().st_dev,
            "cgroup_inode": proof.cgroup_path.stat().st_ino,
            "output_sha256": hashlib.sha256(proof.output).hexdigest(),
        }
        if request.script == "apply_observe":
            if (type(target_uid) is not int or target_uid <= 0
                    or type(target_gid) is not int or target_gid <= 0):
                raise LauncherError("journal_unavailable")
            record.update(target_uid=target_uid, target_gid=target_gid)
        temporary = path.with_suffix(".tmp")
        raw = self._record(record)
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                if os.write(fd, raw) != len(raw):
                    raise LauncherError("journal_unavailable")
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temporary, path)
            _sync_dir(self.root)
            return self._load(path)
        except OSError as exc:
            raise LauncherError("journal_unavailable") from exc


def _trusted_path(path: Path, *, regular: bool) -> None:
    try:
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise LauncherError("source_untrusted")
        for item in (path, *path.parents):
            info = item.lstat()
            if (info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode)
                    or (regular and item == path and not stat.S_ISREG(info.st_mode))
                    or (item != path and not stat.S_ISDIR(info.st_mode))):
                raise LauncherError("source_untrusted")
    except OSError as exc:
        raise LauncherError("source_untrusted") from exc


def _archive_reconciliation_proof(request: LaunchRequest,
                                  record: dict[str, object]) -> dict[str, object]:
    """Persist one verified reaped proof before releasing its live pidfd."""
    from tools import git_host_rails_broker as broker

    if request.script != "apply_observe" or not broker.valid_argv("apply_observe", list(request.argv)):
        raise LauncherError("archive_unavailable")
    snapshot = json.loads(request.argv[10], object_pairs_hook=broker._unique_object)
    marker = snapshot.get("reconciliation")
    if (type(marker) is not dict or set(marker) != {"ticket_id", "application_id"}
            or not _uuid4(marker["ticket_id"])
            or type(marker["application_id"]) is not int
            or not 0 < marker["application_id"] < 2**63
            or record.get("state") != "reaped" or record.get("exit_code") != 0):
        raise LauncherError("archive_unavailable")
    archive_id = f"{request.run_id}-{request.nonce}"
    body: dict[str, object] = {
        "version": 1, "ticket_id": marker["ticket_id"],
        "application_id": marker["application_id"],
        "proof_run_id": request.run_id, "proof_nonce": request.nonce,
        "attestation": record,
    }
    digest = hashlib.sha256(_canonical_json(body)).hexdigest()
    raw = _canonical_json({**body, "archive_sha256": digest}) + b"\n"
    if len(raw) > 4096:
        raise LauncherError("archive_unavailable")
    root = RECONCILIATION_PROOF_ROOT
    try:
        _trusted_path(root, regular=False)
        directory = root.stat()
        if stat.S_IMODE(directory.st_mode) != 0o750:
            raise LauncherError("archive_unavailable")
        directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            held = os.fstat(directory_fd)
            if (held.st_dev, held.st_ino, held.st_uid, held.st_gid,
                    stat.S_IMODE(held.st_mode)) != (
                    directory.st_dev, directory.st_ino, 0, directory.st_gid, 0o750):
                raise LauncherError("archive_unavailable")
            filename = f"{archive_id}.json"
            descriptor = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                 os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory_fd)
            try:
                if os.write(descriptor, raw) != len(raw):
                    raise LauncherError("archive_unavailable")
                os.fsync(descriptor)
                os.fchown(descriptor, 0, held.st_gid)
                os.fchmod(descriptor, 0o640)
                os.fsync(descriptor)
                info = os.fstat(descriptor)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                        or info.st_gid != held.st_gid or info.st_nlink != 1
                        or stat.S_IMODE(info.st_mode) != 0o640 or info.st_size != len(raw)):
                    raise LauncherError("archive_unavailable")
            finally:
                os.close(descriptor)
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise LauncherError("archive_unavailable") from exc
    return {"archive_id": archive_id, "archive_sha256": digest,
            "record_sha256": record["record_sha256"]}


@contextmanager
def _run_gate(root: Path, run_id: str):
    """Serialize root launch and no-launch decisions for an audit run."""
    if os.geteuid() != 0 or not RUN_ID.fullmatch(run_id):
        raise LauncherError("gate_unavailable")
    _trusted_path(root, regular=False)
    if stat.S_IMODE(root.stat().st_mode) != 0o700:
        raise LauncherError("gate_unavailable")
    path = root / f"{run_id}.lock"
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise LauncherError("gate_unavailable")
            _sync_dir(root)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)
    except OSError as exc:
        raise LauncherError("gate_unavailable") from exc


def check_service_runtime() -> None:
    """Require isolated Python, fixed cwd and immutable import/executable paths."""
    if (os.geteuid() != 0 or not sys.flags.isolated or not sys.flags.no_site
            or os.getcwd() != str(SOURCE_ROOT)
            or set(os.environ) - ALLOWED_SERVICE_ENV):
        raise LauncherError("runtime_untrusted")
    _trusted_path(SOURCE_ROOT, regular=False)
    _trusted_path(Path(__file__), regular=True)
    _trusted_path(Path(sys.executable), regular=True)
    for entry in sys.path:
        if not entry or not Path(entry).is_absolute():
            raise LauncherError("runtime_untrusted")
        path = Path(entry)
        if path.exists():
            _trusted_path(path, regular=path.is_file())
        else:
            _trusted_path(path.parent, regular=False)


def parse_launch_request(value: object) -> LaunchRequest:
    """Reject arbitrary commands or environments at the root service boundary."""
    if not isinstance(value, dict) or set(value) != {
            "script", "argv", "timeout", "output_limit", "run_id", "fingerprint", "nonce",
            "broker_instance"}:
        raise LauncherError("request_invalid")
    script, argv = value["script"], value["argv"]
    if (not isinstance(script, str) or script not in SCRIPT_IDS
            or not isinstance(argv, list) or type(value["timeout"]) not in (int, float)
            or not 0 < value["timeout"] <= 60 or type(value["output_limit"]) is not int
            or not 0 < value["output_limit"] <= MAX_OUTPUT
            or not isinstance(value["run_id"], str) or RUN_ID.fullmatch(value["run_id"]) is None
            or not isinstance(value["fingerprint"], str)
            or SHA256.fullmatch(value["fingerprint"]) is None
            or not isinstance(value["nonce"], str) or NONCE.fullmatch(value["nonce"]) is None):
        raise LauncherError("request_invalid")
    if not _uuid4(value["broker_instance"]):
        raise LauncherError("request_invalid")
    from tools import git_host_rails_broker as broker

    if not broker.valid_argv(script, argv) or value["output_limit"] > broker.SCRIPTS[script][1]:
        raise LauncherError("request_invalid")
    return LaunchRequest(script, tuple(argv), value["timeout"], value["output_limit"],
                         value["run_id"], value["fingerprint"], value["nonce"],
                         value["broker_instance"])


def parse_no_launch_request(value: object, launcher_instance: str,
                            boot_id: str) -> LaunchRequest:
    """Bar an exact final nonce even when no final payload was ever proposed."""
    if (not isinstance(value, dict)
            or set(value) != {"operation", "script", "run_id", "fingerprint", "nonce",
                              "broker_instance", "launcher_instance", "boot_id"}
            or value["operation"] != "no_launch" or value["script"] != "audit_final"
            or not isinstance(value["run_id"], str) or RUN_ID.fullmatch(value["run_id"]) is None
            or not isinstance(value["fingerprint"], str)
            or SHA256.fullmatch(value["fingerprint"]) is None
            or not isinstance(value["nonce"], str) or NONCE.fullmatch(value["nonce"]) is None
            or not _uuid4(value["broker_instance"])
            or value["launcher_instance"] != launcher_instance or value["boot_id"] != boot_id):
        raise LauncherError("request_invalid")
    return LaunchRequest("audit_final", (), 1, 1, value["run_id"], value["fingerprint"],
                         value["nonce"], value["broker_instance"])


def _unique_pairs(values: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in values:
        if key in result:
            raise LauncherError("request_invalid")
        result[key] = value
    return result


def _recv_frame(connection: socket.socket) -> dict[str, object]:
    data = bytearray()
    while True:
        chunk, controls, flags, _address = connection.recvmsg(
            min(4096, MAX_FRAME + 1 - len(data)), socket.CMSG_SPACE(256),
            socket.MSG_CMSG_CLOEXEC,
        )
        for level, kind, value in controls:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                width = array.array("i").itemsize
                descriptors = array.array("i")
                descriptors.frombytes(value[:len(value) // width * width])
                for descriptor in descriptors:
                    os.close(descriptor)
        if flags & socket.MSG_CTRUNC or controls or not chunk:
            raise LauncherError("request_invalid")
        data.extend(chunk)
        if len(data) > MAX_FRAME:
            raise LauncherError("request_invalid")
        if b"\n" in chunk:
            if data.count(b"\n") != 1 or not data.endswith(b"\n"):
                raise LauncherError("request_invalid")
            try:
                value = json.loads(bytes(data[:-1]).decode("utf-8"), object_pairs_hook=_unique_pairs)
            except (ValueError, UnicodeError, RecursionError) as exc:
                raise LauncherError("request_invalid") from exc
            if not isinstance(value, dict):
                raise LauncherError("request_invalid")
            return value


def _exact_identity(value: object) -> tuple[str, str, str, str]:
    if (not isinstance(value, dict) or set(value) != {
            "operation", "run_id", "fingerprint", "nonce", "broker_instance"}
            or value["operation"] not in {"status", "retire"}
            or not isinstance(value["run_id"], str) or RUN_ID.fullmatch(value["run_id"]) is None
            or not isinstance(value["fingerprint"], str)
            or SHA256.fullmatch(value["fingerprint"]) is None
            or not isinstance(value["nonce"], str) or NONCE.fullmatch(value["nonce"]) is None
            or not _uuid4(value["broker_instance"])):
        raise LauncherError("request_invalid")
    return value["run_id"], value["fingerprint"], value["nonce"], value["broker_instance"]


@dataclass(frozen=True)
class AuditServer:
    """Nonsecret settings selected once by the administrator, never by a socket peer."""

    engine: str
    socket: str
    name: str
    user: str
    writer: str
    driver_dir: str
    lock_dir: str

    def environment(self, prefix="REDMINE_GIT_AUDIT_") -> dict[str, str]:
        values = {prefix + "DB_" + field.upper(): getattr(self, field)
                  for field in ("engine", "socket", "name", "user", "writer")}
        return {**values, prefix + "DRIVER_DIR": self.driver_dir, prefix + "LOCK_DIR": self.lock_dir}


def _audit_server(filename: str) -> AuditServer:
    path = Path(filename)
    if path.anchor != "/" or str(path) != filename or ".." in path.parts:
        raise LauncherError("runtime_untrusted")
    try:
        _trusted_path(path, regular=True)
        with path.open("rb") as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise LauncherError("runtime_untrusted")
        values = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
        version = values.pop("version", None) if isinstance(values, dict) else None
        if (type(version) is not int or version != 1
                or any(type(v) is not str or not v or "\0" in v for v in values.values())):
            raise LauncherError("runtime_untrusted")
        config = AuditServer(**values)
        if (config.engine not in {"postgresql", "mysql"} or config.user == config.writer
                or not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,63}", name)
                           for name in (config.name, config.user, config.writer))):
            raise LauncherError("runtime_untrusted")
        paths = (config.socket, config.driver_dir, config.lock_dir)
        if len(set(paths)) != len(paths) or any(
                Path(p).anchor != "/" or ".." in Path(p).parts or not Path(p).name or str(Path(p)) != p
                for p in paths):
            raise LauncherError("runtime_untrusted")
        return config
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        raise LauncherError("runtime_untrusted") from exc


def _audit_database(args: list[str]) -> Path | AuditServer | None:
    """Only the root service command line selects the database."""
    if not args:
        return None
    if len(args) == 2 and args[0] == "--python-audit-server":
        return _audit_server(args[1])
    if len(args) == 2 and args[0] == "--python-audit-sqlite":
        path = Path(args[1])
        if path.is_absolute() and ".." not in path.parts and str(path) == args[1] and path.name:
            return path
    raise LauncherError("runtime_untrusted")


@dataclass(frozen=True)
class SupervisedServer:
    audit: AuditServer
    approval: AuditServer


WorkerDatabase = Path | AuditServer | SupervisedServer | None


def _worker_paths(args: list[str]) -> tuple[WorkerDatabase, tuple[Path, ...]]:
    server = args[:1] == ["--python-supervised-server"]
    if not server and args[:1] != ["--python-supervised-sqlite"]:
        return _audit_database(args), ()
    if len(args) != (5 if server else 4):
        raise LauncherError("runtime_untrusted")
    paths = tuple(Path(value) for value in args[1:])
    if len(set(paths)) != len(paths) or any(
            path.anchor != "/" or ".." in path.parts or not path.name or str(path) != raw
            for path, raw in zip(paths, args[1:])):
        raise LauncherError("runtime_untrusted")
    if server:
        audit, approval = map(_audit_server, args[1:3])
        if (len({audit.user, audit.writer, approval.user, approval.writer}) != 4
                or any(getattr(audit, key) != getattr(approval, key)
                       for key in ("engine", "socket", "name", "driver_dir", "lock_dir"))):
            raise LauncherError("runtime_untrusted")
        return SupervisedServer(audit, approval), paths[2:]
    return paths[0], paths[1:]


def _audit_command(request: LaunchRequest, database: WorkerDatabase,
                   mirrors: tuple[Path, ...] = ()) -> tuple[str, ...] | None:
    from tools import git_host_rails_broker as broker

    if database is None:
        return None
    worker = SOURCE_ROOT / "tools" / "python_core_git_audit.py"
    if isinstance(database, AuditServer) and mirrors:
        raise LauncherError("runtime_untrusted")
    if isinstance(database, SupervisedServer) and len(mirrors) != 2:
        raise LauncherError("runtime_untrusted")
    paths = (str(database),) if isinstance(database, Path) else ("--server",)
    if mirrors and request.script in {"apply_receipt", "apply_preflight", "apply_internal"}:
        payload = _canonical_json({"script": request.script, "argv": request.argv})
        if len(mirrors) != 2 or hashlib.sha256(payload).hexdigest() != request.fingerprint:
            raise LauncherError("request_invalid")
        worker = SOURCE_ROOT / "tools" / "python_core_git_approval.py"
        paths = (*paths, *map(str, mirrors))
    elif request.script in {"audit_reserve", "audit_receipt", "audit_abort", "audit_final"}:
        if request.argv[1:3] != (request.run_id, request.fingerprint):
            raise LauncherError("request_invalid")
    elif request.script != "readback" or request.argv[0] != "sync_binding":
        return None
    if not broker._safe_script(worker, native=True):
        raise LauncherError("source_untrusted")
    return (sys.executable, "-I", "-S", "-B", str(worker), *paths, request.script, *request.argv)


def _worker_environment(database: WorkerDatabase, native: tuple[str, ...] | None) -> dict[str, str]:
    from tools import git_host_rails_broker as broker

    env = broker._environment()
    prefix = "REDMINE_GIT_AUDIT_"
    if native is not None and isinstance(database, (AuditServer, SupervisedServer)):
        audit = str(SOURCE_ROOT / "tools" / "python_core_git_audit.py")
        approval = str(SOURCE_ROOT / "tools" / "python_core_git_approval.py")
        if native[4:6] == (audit, "--server"):
            if isinstance(database, SupervisedServer):
                database = database.audit
        elif isinstance(database, SupervisedServer) and native[4:6] == (approval, "--server"):
            database = database.approval
            prefix = "REDMINE_GIT_APPROVAL_"
        else:
            raise LauncherError("runtime_untrusted")
        try:
            broker._check_driver_tree(Path(database.driver_dir), database.engine)
        except broker.client.BrokerError as exc:
            raise LauncherError("source_untrusted") from exc
        env.update(database.environment(prefix))
    return env


class RootLauncherService:
    """Retain each live pidfd and cgroup until the broker retires the proof."""

    audit_database: WorkerDatabase = None
    mirror_paths: tuple[Path, ...] = ()

    def __init__(self, rails_uid: int, journal: LaunchJournal,
                 cgroup_root: Path = CGROUP_ROOT,
                 broker_policy: object | None = None) -> None:
        if os.geteuid() != 0 or type(rails_uid) is not int or rails_uid <= 0:
            raise LauncherError("runtime_untrusted")
        self.rails_uid = rails_uid
        self.broker_policy = broker_policy
        self.journal = journal
        self.cgroup_root = cgroup_root
        self.instance = str(uuid.uuid4())
        self.boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if not _uuid4(self.boot_id):
            raise LauncherError("runtime_untrusted")
        self.proofs: dict[tuple[str, str], tuple[LaunchRequest, ChildProof, dict[str, object], dict[str, object] | None]] = {}
        self.ambiguous: dict[tuple[str, str], ChildProof] = {}

    def _live(self, identity: tuple[str, str, str, str]) -> tuple[ChildProof, dict[str, object], dict[str, object] | None]:
        run_id, fingerprint, nonce, broker_instance = identity
        stored = self.proofs.get((run_id, nonce))
        if stored is None:
            raise LauncherError("proof_unavailable")
        request, proof, record, result = stored
        if (request.fingerprint != fingerprint or request.broker_instance != broker_instance
                or record != self.journal._load(self.journal._path(request))
                or record.get("state") != "reaped"
                or record.get("launcher_instance") != self.instance
                or record.get("boot_id") != self.boot_id
                or record.get("pidfd_inode") != os.fstat(proof.pidfd).st_ino
                or record.get("cgroup_dev") != proof.cgroup_path.stat().st_dev
                or record.get("cgroup_inode") != proof.cgroup_path.stat().st_ino
                or not _cgroup_empty(proof.cgroup_path)):
            raise LauncherError("proof_unavailable")
        poller = select.poll()
        poller.register(proof.pidfd, select.POLLIN)
        if not poller.poll(0):
            raise LauncherError("proof_unavailable")
        return proof, record, result

    def _launch(self, request: LaunchRequest) -> tuple[dict[str, object], int]:
        with _run_gate(self.journal.root, request.run_id):
            return self._launch_under_gate(request)

    def _launch_under_gate(self, request: LaunchRequest) -> tuple[dict[str, object], int]:
        from tools import git_host_push_head_apply_policy as apply_policy

        if (len(self.proofs) + len(self.ambiguous) >= MAX_RETAINED_PROOFS
                or (request.run_id, request.nonce) in self.proofs
                or (request.run_id, request.nonce) in self.ambiguous
                or request.broker_instance is None):
            raise LauncherError("launcher_busy")
        script = SOURCE_ROOT / "tools" / SCRIPT_IDS[request.script]
        rails = SOURCE_ROOT / "bin" / "rails"
        _trusted_path(script, regular=True)
        from tools import git_host_rails_broker as broker

        target_uid = self.rails_uid
        held_policy_files: list[tuple[Path, int, str, int]] = []
        native = _audit_command(request, self.audit_database, self.mirror_paths)
        environment = _worker_environment(self.audit_database, native)
        if native is not None:
            argv = native
        elif request.script == "apply_observe":
            from tools import git_host_rails_broker_client as client

            try:
                active = apply_policy.load_policy()
                provider_gid = pwd.getpwuid(active.provider_uid).pw_gid
                selected = active.binding(int(request.argv[6]))
            except (apply_policy.ApplyPolicyError, KeyError, OSError, ValueError, TypeError) as exc:
                raise LauncherError("policy_unavailable") from exc
            peer = self.broker_policy
            snapshot = json.loads(request.argv[10], object_pairs_hook=broker._unique_object)
            expected_policy = {
                "deployment_id": active.deployment_id,
                "generation": active.generation,
                "policy_sha256": active.sha256,
                "provider_uid": active.provider_uid,
            }
            if (not isinstance(peer, client.Policy) or peer.version != 2
                    or active.provider_uid in {peer.fetch_uid, peer.broker_uid,
                                               peer.rails_uid, peer.resolver_uid}
                    or int(request.argv[6]) not in active.connection_ids
                    or snapshot.get("policy") != expected_policy
                    or snapshot.get("selected_binding") != selected
                    or request.argv[2] != selected["binding_config_path"]
                    or request.argv[4] != selected["mirror_config_path"]
                    or active.provider_uid != int(request.argv[-1])
                    or type(provider_gid) is not int or not 0 < provider_gid < 2**31
                    or provider_gid == peer.ipc_gid):
                raise LauncherError("policy_unavailable")
            target_uid = active.provider_uid
            executable = Path(sys.executable).resolve(strict=True)
            _trusted_path(executable, regular=True)
            argv = (str(executable), "-I", "-S", str(script), *request.argv)
            try:
                for path_key, digest_key, limit in (
                        ("binding_config_path", "binding_metadata_sha256", apply_policy.MAX_CONFIG_BYTES),
                        ("mirror_config_path", "mirror_metadata_sha256", apply_policy.MAX_CONFIG_BYTES),
                        ("token_file_path", "token_metadata_sha256", apply_policy.MAX_TOKEN_BYTES + 1)):
                    path = Path(selected[path_key])
                    held_fd = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
                    held_policy_files.append((path, held_fd, selected[digest_key], limit))
                    actual = apply_policy.path_metadata_sha256(
                        path, active.provider_uid, provider_gid, limit, held_fd=held_fd)
                    if actual != selected[digest_key]:
                        raise LauncherError("policy_unavailable")
            except (OSError, apply_policy.ApplyPolicyError, LauncherError) as exc:
                close_failed = False
                for _path, held_fd, _digest, _limit in held_policy_files:
                    try:
                        os.close(held_fd)
                    except OSError:
                        close_failed = True
                held_policy_files.clear()
                if close_failed:
                    raise LauncherError("policy_unavailable") from exc
                raise LauncherError("policy_unavailable") from exc
        else:
            _trusted_path(rails, regular=True)
            argv = (str(rails), "runner", str(script), *request.argv)
        target_gid = provider_gid if request.script == "apply_observe" else None

        proof = None
        try:
            self.journal.prepare(request, request.broker_instance, self.instance, self.boot_id)
            proof = launch_isolated(
                argv, environment, target_uid, self.cgroup_root,
                request.run_id, request.fingerprint, request.nonce,
                timeout=request.timeout, output_limit=request.output_limit,
                provider_gid=target_gid,
            )
            try:
                record = self.journal.mark_reaped(request, proof, request.broker_instance,
                                                  self.instance, self.boot_id,
                                                  target_uid, target_gid)
                for path, held_fd, digest, limit in held_policy_files:
                    if apply_policy.path_metadata_sha256(
                            path, target_uid, target_gid, limit, held_fd=held_fd) != digest:
                        raise LauncherError("policy_unavailable")
            except LauncherError:
                self.ambiguous[(request.run_id, request.nonce)] = proof
                raise
            except (apply_policy.ApplyPolicyError, OSError) as exc:
                self.ambiguous[(request.run_id, request.nonce)] = proof
                raise LauncherError("policy_unavailable") from exc
        finally:
            close_failed = False
            for _path, held_fd, _digest, _limit in held_policy_files:
                try:
                    os.close(held_fd)
                except OSError:
                    close_failed = True
            if close_failed:
                if proof is not None:
                    self.ambiguous[(request.run_id, request.nonce)] = proof
                raise LauncherError("policy_unavailable")
        self.proofs[(request.run_id, request.nonce)] = (request, proof, record, None)
        try:
            if proof.output.count(b"\n") != 1 or not proof.output.endswith(b"\n"):
                raise LauncherError("bridge_failed")
            result = json.loads(proof.output[:-1].decode("utf-8"), object_pairs_hook=_unique_pairs)
            if not isinstance(result, dict):
                raise LauncherError("bridge_failed")
        except (LauncherError, ValueError, UnicodeError, RecursionError) as exc:
            if request.script not in {"audit_final", "audit_abort"}:
                identity = (request.run_id, request.fingerprint, request.nonce,
                            request.broker_instance)
                retained, _record, _result = self._live(identity)
                release_proof(retained)
                del self.proofs[(request.run_id, request.nonce)]
            raise LauncherError("bridge_failed") from exc
        self.proofs[(request.run_id, request.nonce)] = (request, proof, record, result)
        return {"ok": True, "result": result, "attestation": record}, proof.pidfd

    def _no_launch(self, value: dict[str, object]) -> tuple[dict[str, object], None]:
        request = parse_no_launch_request(value, self.instance, self.boot_id)
        with _run_gate(self.journal.root, request.run_id):
            if ((request.run_id, request.nonce) in self.proofs
                    or (request.run_id, request.nonce) in self.ambiguous
                    or (self.cgroup_root / f"{request.run_id}-{request.nonce}").exists()):
                raise LauncherError("proof_unavailable")
            record = self.journal.mark_not_launched(request, request.broker_instance,
                                                    self.instance, self.boot_id)
            return {"ok": True, "attestation": record}, None

    def handle(self, value: dict[str, object]) -> tuple[dict[str, object], int | None]:
        if value.get("operation") == "identity":
            if set(value) != {"operation", "broker_instance"} or not _uuid4(value["broker_instance"]):
                raise LauncherError("request_invalid")
            return {"ok": True, "broker_instance": value["broker_instance"],
                    "launcher_instance": self.instance, "boot_id": self.boot_id}, None
        if value.get("operation") == "no_launch":
            return self._no_launch(value)
        if value.get("operation") == "launch":
            request = parse_launch_request({key: item for key, item in value.items()
                                            if key != "operation"})
            return self._launch(request)
        identity = _exact_identity(value)
        proof, record, result = self._live(identity)
        if value["operation"] == "status":
            return {"ok": True, "result": result, "attestation": record}, proof.pidfd
        request = self.proofs[(identity[0], identity[2])][0]
        archive = None
        try:
            if request.script == "apply_observe":
                snapshot = json.loads(request.argv[10])
                if "reconciliation" in snapshot:
                    archive = _archive_reconciliation_proof(request, record)
        finally:
            release_proof(proof)
            del self.proofs[(identity[0], identity[2])]
        return {"ok": True, "retired": True, **(archive or {})}, None


def _check_socket(path: Path, expected_gid: int) -> tuple[int, int]:
    _trusted_path(path.parent, regular=False)
    parent, info = path.parent.lstat(), path.lstat()
    if (parent.st_uid != 0 or parent.st_gid != expected_gid
            or stat.S_IMODE(parent.st_mode) != 0o750
            or not stat.S_ISSOCK(info.st_mode) or info.st_uid != 0
            or info.st_gid != expected_gid or stat.S_IMODE(info.st_mode) != 0o660):
        raise LauncherError("socket_unavailable")
    return info.st_dev, info.st_ino


def inherited_listener_matches(listener: socket.socket, path: Path,
                               path_identity: tuple[int, int]) -> bool:
    """Bind an inherited AF_UNIX listener to its fixed, separately checked path."""
    try:
        descriptor = os.fstat(listener.fileno())
        current = path.lstat()
        return (stat.S_ISSOCK(descriptor.st_mode)
                and listener.family == socket.AF_UNIX
                and listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) == socket.SOCK_STREAM
                and listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 1
                and listener.getsockname() == str(path)
                and (current.st_dev, current.st_ino) == path_identity)
    except OSError:
        return False


def _serve_connection(connection: socket.socket, policy: object,
                      service: RootLauncherService) -> None:
    connection.settimeout(65)
    try:
        peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        _pid, uid, _gid = struct.unpack("3i", peer)
        if uid != policy.broker_uid:
            raise LauncherError("peer_refused")
        value = _recv_frame(connection)
        payload, pidfd = service.handle(value)
    except (LauncherError, OSError, ValueError, UnicodeError, RecursionError):
        payload, pidfd = {"ok": False, "error": "launcher_failed"}, None
    raw = _canonical_json(payload) + b"\n"
    if len(raw) > MAX_OUTPUT + 8192:
        raw, pidfd = b'{"ok":false,"error":"launcher_failed"}\n', None
    try:
        if pidfd is None:
            connection.sendall(raw)
        else:
            rights = array.array("i", [pidfd]).tobytes()
            if connection.sendmsg([raw], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, rights)]) != len(raw):
                raise LauncherError("response_uncertain")
    except (OSError, LauncherError):
        pass


def main() -> int:
    """Accept one root-created systemd socket at fd 3 under isolated Python."""
    try:
        check_service_runtime()
        audit_database, mirror_paths = _worker_paths(sys.argv[1:])
        sys.path.insert(0, str(SOURCE_ROOT))
        from tools import git_host_rails_broker_client as client

        policy = client.load_policy()
        if policy.version != 2 or policy.rails_uid is None:
            raise LauncherError("policy_unavailable")
        socket_identity = _check_socket(SOCKET_PATH, policy.ipc_gid)
        if (os.environ.get("LISTEN_PID") != str(os.getpid())
                or os.environ.get("LISTEN_FDS") != "1"):
            raise LauncherError("socket_unavailable")
        with socket.socket(fileno=3) as listener:
            if not inherited_listener_matches(listener, SOCKET_PATH, socket_identity):
                raise LauncherError("socket_unavailable")
            journal = LaunchJournal()
            _checked_cgroup_root(CGROUP_ROOT)
            service = RootLauncherService(policy.rails_uid, journal, broker_policy=policy)
            service.audit_database = audit_database
            service.mirror_paths = mirror_paths
            while True:
                connection, _address = listener.accept()
                with connection:
                    if _check_socket(SOCKET_PATH, policy.ipc_gid) != socket_identity:
                        raise LauncherError("socket_replaced")
                    _serve_connection(connection, policy, service)
    except (LauncherError, OSError):
        return 1


def release_proof(proof: ChildProof) -> None:
    """Release a live terminal pidfd only after the exact cgroup stays empty."""
    if (os.geteuid() != 0 or type(proof) is not ChildProof or proof.pidfd < 0
            or not _cgroup_empty(proof.cgroup_path)):
        raise LauncherError("proof_unavailable")
    poller = select.poll()
    poller.register(proof.pidfd, select.POLLIN)
    if not poller.poll(0):
        raise LauncherError("proof_unavailable")
    proof.cgroup_path.rmdir()
    os.close(proof.pidfd)


def _is_cgroup2(path: Path) -> bool:
    words = (ctypes.c_long * 32)()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.statfs(os.fsencode(path), ctypes.byref(words)) != 0:
        return False
    return words[0] == CGROUP2_MAGIC


def _checked_cgroup_root(root: Path) -> None:
    try:
        info = root.lstat()
        if (not root.is_absolute() or ".." in root.parts or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700
                or root.resolve(strict=True) != root or not _is_cgroup2(root)):
            raise LauncherError("cgroup_unavailable")
        for parent in root.parents:
            ancestor = parent.lstat()
            if (not stat.S_ISDIR(ancestor.st_mode) or ancestor.st_uid != 0
                    or ancestor.st_mode & 0o022):
                raise LauncherError("cgroup_unavailable")
    except OSError as exc:
        raise LauncherError("cgroup_unavailable") from exc


def _check_source() -> None:
    _trusted_path(Path(__file__), regular=True)


def _write_cgroup(path: Path, value: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if os.write(fd, value) != len(value):
            raise LauncherError("cgroup_unavailable")
    finally:
        os.close(fd)


def _cgroup_empty(path: Path) -> bool:
    fd = os.open(path / "cgroup.procs", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        return not os.read(fd, 4096).strip()
    finally:
        os.close(fd)


def _drop_and_exec(argv: tuple[str, ...], environment: dict[str, str], rails_uid: int,
                   barrier: int, output: int, provider_gid: int | None = None) -> None:
    try:
        if os.read(barrier, 1) != b"1":
            os._exit(126)
        os.close(barrier)
        null = os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC)
        os.dup2(null, 0)
        os.dup2(output, 1)
        os.dup2(output, 2)
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            os._exit(126)
        if provider_gid is not None and (type(provider_gid) is not int or
                                         not 0 < provider_gid < 2**31):
            os._exit(126)
        target_gid = pwd.getpwuid(rails_uid).pw_gid if provider_gid is None else provider_gid
        os.setgroups([])
        os.setresgid(target_gid, target_gid, target_gid)
        if provider_gid is not None and os.getresgid() != (target_gid, target_gid, target_gid):
            os._exit(126)
        os.setresuid(rails_uid, rails_uid, rails_uid)
        if libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
            os._exit(126)
        nofile = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
        os.closerange(3, 1_048_576 if nofile == resource.RLIM_INFINITY else nofile)
        os.execve(argv[0], argv, environment)
    except BaseException:
        os._exit(126)


def launch_isolated(argv: tuple[str, ...], environment: dict[str, str], rails_uid: int,
                    cgroup_root: Path, run_id: str, fingerprint: str, nonce: str,
                    *, timeout: float, output_limit: int,
                    provider_gid: int | None = None) -> ChildProof:
    """Return an open pidfd only after parent waitid and empty-cgroup proof."""
    if (os.geteuid() != 0 or not RUN_ID.fullmatch(run_id) or not SHA256.fullmatch(fingerprint)
            or not NONCE.fullmatch(nonce) or type(rails_uid) is not int or rails_uid <= 0
            or type(timeout) not in (int, float) or not 0 < timeout <= 60
            or type(output_limit) is not int or not 0 < output_limit <= MAX_OUTPUT
            or (provider_gid is not None and
                (type(provider_gid) is not int or not 0 < provider_gid < 2**31))
            or not argv or any(not isinstance(item, str) or "\x00" in item for item in argv)
            or not Path(argv[0]).is_absolute() or not isinstance(environment, dict)
            or any(not isinstance(key, str) or not isinstance(value, str)
                   for key, value in environment.items())):
        raise LauncherError("launch_invalid")
    _check_source()
    _checked_cgroup_root(cgroup_root)
    group = cgroup_root / f"{run_id}-{nonce}"
    barrier_read = barrier_write = output_read = output_write = pidfd = -1
    child_pid = -1
    reaped = False
    succeeded = False
    try:
        group.mkdir(mode=0o700)
        if group.stat().st_uid != 0 or stat.S_IMODE(group.stat().st_mode) != 0o700:
            raise LauncherError("cgroup_unavailable")
        barrier_read, barrier_write = os.pipe2(os.O_CLOEXEC)
        output_read, output_write = os.pipe2(os.O_CLOEXEC)
        child_pid = os.fork()
        if child_pid == 0:
            os.close(barrier_write)
            os.close(output_read)
            _drop_and_exec(argv, environment, rails_uid, barrier_read, output_write,
                           provider_gid)
            os._exit(126)
        os.close(barrier_read)
        barrier_read = -1
        os.close(output_write)
        output_write = -1
        os.set_blocking(output_read, False)
        pidfd = os.pidfd_open(child_pid)
        _write_cgroup(group / "cgroup.procs", str(child_pid).encode("ascii"))
        if not (Path(f"/proc/{child_pid}/cgroup").read_text().strip().endswith("/" + group.name)):
            raise LauncherError("cgroup_placement_uncertain")
        if os.write(barrier_write, b"1") != 1:
            raise LauncherError("child_release_uncertain")
        os.close(barrier_write)
        barrier_write = -1
        poller = select.poll()
        poller.register(pidfd, select.POLLIN)
        poller.register(output_read, select.POLLIN | select.POLLHUP)
        output = bytearray()
        deadline = time.monotonic() + timeout
        result = None
        while result is None:
            if time.monotonic() >= deadline:
                _write_cgroup(group / "cgroup.kill", b"1")
                raise LauncherError("timeout")
            for fd, _event in poller.poll(50):
                if fd == output_read:
                    try:
                        chunk = os.read(output_read, output_limit + 1 - len(output))
                    except BlockingIOError:
                        continue
                    output.extend(chunk)
                    if len(output) > output_limit:
                        _write_cgroup(group / "cgroup.kill", b"1")
                        raise LauncherError("output_limit")
                elif fd == pidfd:
                    result = os.waitid(os.P_PIDFD, pidfd, os.WEXITED)
                    reaped = True
                    break
        if not _cgroup_empty(group):
            _write_cgroup(group / "cgroup.kill", b"1")
            for _ in range(100):
                if _cgroup_empty(group):
                    break
                time.sleep(0.01)
        if not _cgroup_empty(group):
            raise LauncherError("descendants_present")
        while True:
            try:
                chunk = os.read(output_read, output_limit + 1 - len(output))
            except BlockingIOError as exc:
                raise LauncherError("output_uncertain") from exc
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > output_limit:
                raise LauncherError("output_limit")
        if result.si_code != os.CLD_EXITED or not 0 <= result.si_status <= 255:
            raise LauncherError("child_failed")
        proof = ChildProof(child_pid, pidfd, group, result.si_status, bytes(output))
        pidfd = -1
        succeeded = True
        return proof
    except (OSError, ValueError, OverflowError) as exc:
        raise LauncherError("launch_uncertain") from exc
    finally:
        if barrier_write >= 0:
            os.close(barrier_write)
        if barrier_read >= 0:
            os.close(barrier_read)
        if output_write >= 0:
            os.close(output_write)
        if output_read >= 0:
            os.close(output_read)
        if child_pid > 0 and not reaped:
            try:
                _write_cgroup(group / "cgroup.kill", b"1")
            except OSError:
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                if pidfd >= 0:
                    os.waitid(os.P_PIDFD, pidfd, os.WEXITED)
                else:
                    os.waitpid(child_pid, 0)
            except (OSError, ChildProcessError):
                pass
        if pidfd >= 0:
            os.close(pidfd)
        if not succeeded:
            try:
                if _cgroup_empty(group):
                    group.rmdir()
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
