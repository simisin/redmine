#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Import verified Git-host pushes from operator-managed local Git mirrors."""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import re
import resource
import selectors
import signal
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


ROOT = Path(__file__).resolve().parents[1]
RAILS = ROOT / "bin" / "rails"
BRIDGE = ROOT / "tools" / "git_host_sync_bridge.rb"
GIT = Path("/usr/bin/git")
MAX_ID = 2**63 - 1
MAX_REGISTRY_BYTES = 64 * 1024
MAX_BRIDGE_BYTES = 128 * 1024
MAX_GIT_BYTES = 64 * 1024
MAX_REFS = 1_000
MAX_COMMITS = 10_000
PAGE_SIZE = 100
SHA = re.compile(r"[0-9a-f]{40}\Z")
REF = re.compile(r"refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]{0,200}\Z")
FAIL_CODES = frozenset({
    "mirror_unavailable", "ref_missing", "commit_missing", "not_ancestor",
    "git_failed", "bridge_failed", "import_failed", "timeout",
    "capacity_exceeded", "sha_missing", "head_mismatch", "mirror_scope",
    "policy_changed", "preimport_retryable",
})
STATUSES = frozenset({"completed", "pending", "failed", "skipped"})
PROVIDERS = frozenset({"github", "gitlab", "bitbucket", "azure_devops"})
TARGET_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
TARGET_FIELDS = frozenset({
    "status", "connection_id", "repository_id", "delivery_id", "provider",
    "ref", "before", "after", "checkpoint_ref", "checkpoint_sha",
    "identity", "observed_at", "authoritative",
})


class SyncError(Exception):
    """A bounded operation failed without exposing a path or record value."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class WorkerBusy(SyncError):
    """Another worker holds the local single-worker lock."""

    def __init__(self):
        super().__init__("worker_busy")


def safe_git_environment() -> dict[str, str]:
    """Disable Git environment overrides and implicit network object fetches."""
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    environment.update({
        "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.allow",
        "GIT_CONFIG_VALUE_0": "never",
    })
    return environment


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise SyncError("bridge_failed")
    return value


def _remaining_timeout(deadline: float | None, cap: float) -> float:
    if deadline is None:
        return cap
    if type(deadline) not in (float, int) or not math.isfinite(deadline):
        raise SyncError("timeout")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SyncError("timeout")
    return min(cap, remaining)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _json_object(data: bytes, failure_code: str) -> dict[str, object]:
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise SyncError(failure_code) from exc
    if not isinstance(value, dict):
        raise SyncError(failure_code)
    return value


def _absolute_unsymlinked(path: Path) -> Path:
    if not path.is_absolute() or ".." in path.parts:
        raise SyncError("mirror_unavailable")
    try:
        resolved = path.resolve(strict=True)
        if resolved != path:
            raise SyncError("mirror_unavailable")
        for component in (path, *path.parents):
            if stat.S_ISLNK(component.lstat().st_mode):
                raise SyncError("mirror_unavailable")
    except (OSError, RuntimeError, ValueError) as exc:
        raise SyncError("mirror_unavailable") from exc
    return path


def read_registry(path: Path) -> dict[int, Path]:
    """Load an owner-only operator mapping without following its file symlink."""
    try:
        _absolute_unsymlinked(path.parent)
    except SyncError as exc:
        raise SyncError("registry_unavailable") from exc
    try:
        parent = path.parent.stat()
    except OSError as exc:
        raise SyncError("registry_unavailable") from exc
    if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
        raise SyncError("registry_unavailable")
    if not path.is_absolute() or ".." in path.parts:
        raise SyncError("registry_unavailable")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise SyncError("registry_unavailable") from exc
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or (info.st_mode & 0o777) != 0o600
            or info.st_nlink != 1
            or not 0 < info.st_size <= MAX_REGISTRY_BYTES
        ):
            raise SyncError("registry_unavailable")
        data = os.read(fd, MAX_REGISTRY_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_REGISTRY_BYTES:
        raise SyncError("registry_unavailable")
    payload = _json_object(data, "registry_unavailable")
    if (
        set(payload) != {"version", "repositories"}
        or type(payload.get("version")) is not int
        or payload["version"] != 1
        or not isinstance(payload.get("repositories"), dict)
    ):
        raise SyncError("registry_unavailable")
    repositories = payload["repositories"]
    if len(repositories) > 10_000:
        raise SyncError("registry_unavailable")
    mapping: dict[int, Path] = {}
    for raw_id, raw_path in repositories.items():
        if (
            not isinstance(raw_id, str)
            or len(raw_id) > 19
            or not re.fullmatch(r"[1-9][0-9]*", raw_id)
            or int(raw_id) > MAX_ID
            or not isinstance(raw_path, str)
            or not raw_path.startswith("/")
            or "\x00" in raw_path
            or raw_path != os.path.normpath(raw_path)
        ):
            raise SyncError("registry_unavailable")
        try:
            if len(raw_path.encode("utf-8")) > 4096:
                raise SyncError("registry_unavailable")
        except UnicodeEncodeError as exc:
            raise SyncError("registry_unavailable") from exc
        mapping[int(raw_id)] = Path(raw_path)
    return mapping


@contextmanager
def single_worker_lock(registry_path: Path) -> Iterator[None]:
    """Hold one owner-only lock for the complete list/import/reconcile pass."""
    lock_path = registry_path.parent / ".git_host_sync_worker.lock"
    try:
        fd = os.open(
            lock_path,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
    except OSError as exc:
        raise SyncError("lock_unavailable") from exc
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or (info.st_mode & 0o777) != 0o600
            or info.st_nlink != 1
        ):
            raise SyncError("lock_unavailable")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WorkerBusy() from exc
        except OSError as exc:
            raise SyncError("lock_unavailable") from exc
        yield
    finally:
        os.close(fd)


class MirrorRoot:
    """Validate every mapped bare mirror against an operator-owned root."""

    def __init__(self, path: Path, *, worker_uid: int | None = None):
        self.path = _absolute_unsymlinked(path)
        self.worker_uid = os.geteuid() if worker_uid is None else worker_uid
        info = self.path.stat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or self.worker_uid == 0
            or info.st_uid == self.worker_uid
            or info.st_mode & 0o022
        ):
            raise SyncError("mirror_unavailable")
        self.owner_uid = info.st_uid

    def validate(self, path: Path) -> Path:
        path = _absolute_unsymlinked(path)
        try:
            relative = path.relative_to(self.path)
        except ValueError as exc:
            raise SyncError("mirror_unavailable") from exc
        if not relative.parts:
            raise SyncError("mirror_unavailable")
        current = self.path
        for part in relative.parts:
            current = current / part
            try:
                info = current.stat()
            except OSError as exc:
                raise SyncError("mirror_unavailable") from exc
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != self.owner_uid
                or info.st_mode & 0o022
            ):
                raise SyncError("mirror_unavailable")
        for name, directory in (("HEAD", False), ("objects", True), ("refs", True)):
            try:
                entry = (path / name).lstat()
            except OSError as exc:
                raise SyncError("mirror_unavailable") from exc
            if (
                (not stat.S_ISDIR(entry.st_mode) if directory else not stat.S_ISREG(entry.st_mode))
                or entry.st_uid != self.owner_uid
                or entry.st_mode & 0o022
            ):
                raise SyncError("mirror_unavailable")
        for name in ("config", "packed-refs"):
            optional = path / name
            if os.path.lexists(optional):
                entry = optional.lstat()
                if (
                    not stat.S_ISREG(entry.st_mode)
                    or entry.st_uid != self.owner_uid
                    or entry.st_mode & 0o022
                ):
                    raise SyncError("mirror_unavailable")
        if os.path.lexists(path / "objects" / "info" / "alternates"):
            raise SyncError("mirror_unavailable")
        return path


@contextmanager
def mirror_import_lock(mirror: Path) -> Iterator[int]:
    """Hold the mirror directory lock shared with the operator updater."""
    try:
        fd = os.open(
            mirror, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        )
    except OSError as exc:
        raise SyncError("mirror_unavailable") from exc
    try:
        actual = os.fstat(fd)
        expected = os.stat(mirror, follow_symlinks=False)
        if (
            not stat.S_ISDIR(actual.st_mode)
            or (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino)
        ):
            raise SyncError("mirror_unavailable")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as exc:
            raise SyncError("mirror_unavailable") from exc
        yield fd
    except OSError as exc:
        raise SyncError("mirror_unavailable") from exc
    finally:
        os.close(fd)


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def run_bounded(
    argv: list[str], *, timeout: float, output_limit: int, memory_limit: int,
    failure_code: str, cwd: Path | None = None, env: dict[str, str] | None = None,
    file_size_limit: int | None = None,
) -> tuple[int, bytes]:
    """Run fixed argv with bounded resources, output, and process-group lifetime."""
    if len(argv) >= 2 and argv[0] == str(RAILS) and argv[1] == "runner":
        from tools import git_host_rails_broker_client as broker

        try:
            policy = broker.load_policy()
        except broker.BrokerError as exc:
            raise SyncError("bridge_failed") from exc
        if os.geteuid() in {0, policy.fetch_uid}:
            raise SyncError("bridge_failed")

    def limits() -> None:
        cpu = max(2, int(timeout) + 1)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        resource.setrlimit(resource.RLIMIT_AS, (memory_limit, memory_limit))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if file_size_limit is not None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (file_size_limit, file_size_limit))

    try:
        process = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd=cwd, env=env,
            start_new_session=True, preexec_fn=limits, close_fds=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SyncError(failure_code) from exc
    return bounded_output(process, timeout, output_limit, failure_code)


def bounded_output(process: subprocess.Popen[bytes], timeout: float, output_limit: int, failure_code: str) -> tuple[int, bytes]:
    """Drain one isolated process group with a deadline and a hard output limit."""
    assert process.stdout is not None
    output = bytearray()
    deadline = time.monotonic() + timeout
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SyncError("timeout")
                for key, _ in selector.select(remaining):
                    chunk = os.read(key.fd, min(4096, output_limit + 1 - len(output)))
                    if not chunk:
                        selector.unregister(process.stdout)
                        break
                    output.extend(chunk)
                    if len(output) > output_limit:
                        raise SyncError("capacity_exceeded")
        remaining = deadline - time.monotonic()
        return process.wait(timeout=max(0, remaining)), bytes(output)
    except subprocess.TimeoutExpired as exc:
        _kill_group(process)
        raise SyncError("timeout") from exc
    except (SyncError, KeyboardInterrupt, SystemExit):
        _kill_group(process)
        raise
    except OSError as exc:
        _kill_group(process)
        raise SyncError(failure_code) from exc
    finally:
        process.stdout.close()


NATIVE_PREFIX = "REDMINE_GIT_SYNC_NATIVE_"


def native_requested() -> bool:
    return any(key.startswith(NATIVE_PREFIX) for key in os.environ)


def _isolated_driver(directory: str, engine: str) -> None:
    """Allow the isolated service to load one administrator-installed driver without site startup."""
    from importlib.util import find_spec
    from tools import git_host_rails_broker as broker

    root = Path(directory)
    if (not sys.flags.isolated or not sys.flags.no_site or not sys.flags.dont_write_bytecode
            or root.anchor != "/" or not root.name or ".." in root.parts or str(root) != directory):
        raise SyncError("bridge_failed")
    broker._check_driver_tree(root, engine)
    package = "psycopg" if engine == "postgresql" else "pymysql"
    added = directory not in sys.path
    if added:
        sys.path.append(directory)
    try:
        spec = find_spec(package)
        if spec is None or spec.origin != str(root / package / "__init__.py"):
            raise SyncError("bridge_failed")
    except (ImportError, ValueError, SyncError) as exc:
        if added:
            sys.path.remove(directory)
        raise SyncError("bridge_failed") from exc


class Bridge:
    """Validate the same request and response contracts for both storage backends."""

    def __init__(self, *, signed_schedule=None, schedule_loader=None):
        self.native = None
        native = native_requested()
        if signed_schedule is not None and not native:
            raise SyncError("bridge_failed")
        if native:
            sys.path[:0] = [str(p) for p in (ROOT / "tools", ROOT) if str(p) not in sys.path]
            from tools import git_host_rails_broker_client as broker
            from python_core_git_sync import NativeSync
            from python_core_server import ServerDatabase, configured_database

            try:
                policy = broker.load_policy()
                owner = policy.rails_uid if policy.version == 2 else policy.broker_uid
                if policy.version not in (1, 2) or os.geteuid() != owner or owner in (0, policy.fetch_uid):
                    raise SyncError("bridge_failed")
                keys = {k.removeprefix(NATIVE_PREFIX) for k in os.environ if k.startswith(NATIVE_PREFIX)}
                server_keys = {"DB_ENGINE", "DB_NAME", "DB_SOCKET", "DB_USER", "DB_WRITER"}
                if keys not in ({"SQLITE_DB"}, server_keys, server_keys | {"DRIVER_DIR"}):
                    raise SyncError("bridge_failed")
                database = configured_database(prefix=NATIVE_PREFIX)
                if isinstance(database, ServerDatabase) and not database.writer:
                    raise SyncError("bridge_failed")
                if "DRIVER_DIR" in keys:
                    if policy.version != 2:
                        raise SyncError("bridge_failed")
                    _isolated_driver(os.environ[NATIVE_PREFIX + "DRIVER_DIR"], database.engine)
                options = (sys.modules[__name__], database,
                           Path(os.environ["REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR"]),
                           Path(os.environ["REDMINE_GIT_SYNC_REGISTRY"]),
                           MirrorRoot(Path(os.environ["REDMINE_GIT_SYNC_MIRROR_ROOT"])))
                if signed_schedule is not None:
                    if policy.version != 2 or signed_schedule.version != 3:
                        raise SyncError("bridge_failed")
                    from python_core_git_scheduled_push import ScheduledPush
                    self.native = ScheduledPush(*options, roles=policy, config=signed_schedule, loader=schedule_loader)
                elif policy.version == 2:
                    from python_core_git_applications import NativeApplications
                    self.native = NativeApplications(*options, roles=policy)
                else:
                    self.native = NativeSync(*options)
            except (broker.BrokerError, OSError, ValueError, KeyError) as exc:
                raise SyncError("bridge_failed") from exc

    def call(
        self, command: str, *args: int | str, deadline: float | None = None,
        locked: tuple[Path, int] | None = None,
    ) -> dict[str, object]:
        if command not in {"list", "import", "satisfy", "reconcile", "fail", "retry", "inspect", "target", "next",
                           "application_target", "application_import", "application_fail", "application_receipt"}:
            raise SyncError("bridge_failed")
        if command == "list":
            if len(args) != 2 or any(type(arg) is not int or not 0 <= arg <= MAX_ID for arg in args):
                raise SyncError("bridge_failed")
        elif command in {"import", "application_import"}:
            if (
                len(args) != 2 or type(args[0]) is not int
                or not 0 < args[0] <= MAX_ID
                or type(args[1]) is not str
                or (args[1] != "-" and not SHA.fullmatch(args[1]))
            ):
                raise SyncError("bridge_failed")
        elif command in {"fail", "application_fail"}:
            if (
                len(args) != 2 or type(args[0]) is not int
                or not 0 < args[0] <= MAX_ID or type(args[1]) is not str
                or args[1] not in FAIL_CODES
            ):
                raise SyncError("bridge_failed")
        elif command == "inspect":
            if len(args) != 2 or any(
                type(arg) is not int or not 0 < arg <= MAX_ID for arg in args
            ):
                raise SyncError("bridge_failed")
        elif command == "application_receipt":
            if (len(args) != 3 or type(args[0]) is not str or
                    re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", args[0]) is None or
                    any(type(arg) is not int or not 0 < arg <= MAX_ID for arg in args[1:])):
                raise SyncError("bridge_failed")
        elif command == "target":
            if len(args) != 3 or any(
                type(arg) is not int or not 0 < arg <= MAX_ID for arg in args
            ):
                raise SyncError("bridge_failed")
        elif command == "next":
            if len(args) != 2 or any(
                type(arg) is not int or not 0 < arg <= MAX_ID for arg in args
            ):
                raise SyncError("bridge_failed")
        elif len(args) != 1 or type(args[0]) is not int or not 0 < args[0] <= MAX_ID:
            raise SyncError("bridge_failed")

        if self.native is not None:
            payload = self.native.call(command, args, deadline, locked)
        else:
            code, output = run_bounded(
                [str(RAILS), "runner", str(BRIDGE), command, *(str(arg) for arg in args)],
                timeout=_remaining_timeout(deadline, 180), output_limit=MAX_BRIDGE_BYTES,
                memory_limit=2 * 1024**3, failure_code="bridge_failed", cwd=ROOT,
                env=safe_git_environment(),
            )
            if code != 0 or output.count(b"\n") != 1:
                raise SyncError("bridge_failed")
            payload = _json_object(output, "bridge_failed")
        if command == "list":
            _validate_page(payload, args[0], args[1])
        elif command == "inspect":
            _validate_inspection(payload, args[0], args[1])
        elif command == "target":
            _validate_target(payload, args[0], args[1], args[2])
        elif command == "next":
            if payload != {"status": "empty"}:
                _validate_next_target(payload, args[0], args[1])
        elif command == "application_target":
            if (type(payload.get("application_id")) is int
                    and payload == {"status": "blocked", "application_id": args[0]}):
                return payload
            if (set(payload) != {"status", "application_id", "connection_id", "repository_id",
                                 "ref", "checkpoint_sha", "observed_head_sha", "target_digest",
                                 "policy_deployment_id", "policy_generation", "policy_sha256"}
                    or payload["status"] != "ready"
                    or type(payload["application_id"]) is not int
                    or payload["application_id"] != args[0]
                    or any(type(payload[key]) is not int or not 0 < payload[key] <= MAX_ID
                           for key in ("connection_id", "repository_id"))
                    or not isinstance(payload["ref"], str) or not REF.fullmatch(payload["ref"])
                    or any(not isinstance(payload[key], str) or not SHA.fullmatch(payload[key])
                           for key in ("checkpoint_sha", "observed_head_sha"))
                    or not isinstance(payload["target_digest"], str)
                    or re.fullmatch(r"[0-9a-f]{64}", payload["target_digest"]) is None
                    or type(payload["policy_generation"]) is not int
                    or not 0 < payload["policy_generation"] <= MAX_ID
                    or not isinstance(payload["policy_deployment_id"], str)
                    or not isinstance(payload["policy_sha256"], str)
                    or re.fullmatch(r"[0-9a-f]{64}", payload["policy_sha256"]) is None):
                raise SyncError("bridge_failed")
        elif command == "application_receipt":
            if (payload.get("run_id") != args[0] or payload.get("status") not in
                    {"absent", "pending", "completed", "blocked", "failed"}):
                raise SyncError("bridge_failed")
        elif command in {"application_import", "application_fail"}:
            allowed = ({"pending", "blocked", "failed", "completed"}
                       if command == "application_fail" else {"pending", "completed"})
            if (set(payload) != {"status", "application_id"}
                    or type(payload["application_id"]) is not int
                    or payload["application_id"] != args[0]
                    or payload["status"] not in allowed):
                raise SyncError("bridge_failed")
        elif payload.get("status") not in STATUSES:
            raise SyncError("bridge_failed")
        return payload


def _validate_inspection(
    payload: dict[str, object], connection_id: int, repository_id: int
) -> None:
    if set(payload) != {
        "connection_id", "repository_id", "provider", "identity",
        "checkpoint_ref", "checkpoint_sha", "delivery_cursor", "work_present",
    }:
        raise SyncError("bridge_failed")
    ref = payload["checkpoint_ref"]
    sha = payload["checkpoint_sha"]
    cursor = payload["delivery_cursor"]
    if (
        payload["connection_id"] != connection_id
        or type(payload["connection_id"]) is not int
        or payload["repository_id"] != repository_id
        or type(payload["repository_id"]) is not int
        or not isinstance(payload["provider"], str)
        or payload["provider"] not in PROVIDERS
        or not isinstance(payload["identity"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", payload["identity"])
        or not ((ref is None and sha is None) or (
            isinstance(ref, str) and REF.fullmatch(ref)
            and len(ref.encode("utf-8")) <= 255
            and isinstance(sha, str) and SHA.fullmatch(sha)
        ))
        or (cursor is not None and (
            type(cursor) is not int or not 0 < cursor <= MAX_ID
        ))
        or type(payload["work_present"]) is not bool
    ):
        raise SyncError("bridge_failed")


def _validate_target(
    payload: dict[str, object], connection_id: int, repository_id: int, delivery_id: int
) -> None:
    if set(payload) != TARGET_FIELDS:
        raise SyncError("bridge_failed")
    ref = payload["ref"]
    before = payload["before"]
    after = payload["after"]
    checkpoint_ref = payload["checkpoint_ref"]
    checkpoint_sha = payload["checkpoint_sha"]
    provider = payload["provider"]
    if (
        payload["status"] != "ready"
        or type(payload["connection_id"]) is not int or payload["connection_id"] != connection_id
        or type(payload["repository_id"]) is not int or payload["repository_id"] != repository_id
        or type(payload["delivery_id"]) is not int or payload["delivery_id"] != delivery_id
        or not isinstance(provider, str) or provider not in PROVIDERS
        or not isinstance(ref, str) or not REF.fullmatch(ref)
        or len(ref.encode("utf-8")) > 255
        or not isinstance(after, str) or not SHA.fullmatch(after) or after == "0" * 40
        or not ((provider == "github" and before is None) or
                (provider != "github" and isinstance(before, str) and SHA.fullmatch(before)))
        or not ((checkpoint_ref is None and checkpoint_sha is None) or
                (isinstance(checkpoint_ref, str) and checkpoint_ref == ref
                 and isinstance(checkpoint_sha, str) and SHA.fullmatch(checkpoint_sha)))
        or not isinstance(payload["identity"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", payload["identity"])
        or not isinstance(payload["observed_at"], str)
        or not TARGET_TIME.fullmatch(payload["observed_at"])
        or payload["authoritative"] is not False
    ):
        raise SyncError("bridge_failed")


def _validate_next_target(
    payload: dict[str, object], connection_id: int, repository_id: int,
) -> dict[str, object]:
    if set(payload) != TARGET_FIELDS | {"already_imported"} or type(payload["already_imported"]) is not bool:
        raise SyncError("bridge_failed")
    delivery_id = _positive_id(payload["delivery_id"])
    target = {name: payload[name] for name in TARGET_FIELDS}
    _validate_target(target, connection_id, repository_id, delivery_id)
    return target


def _validate_page(payload: dict[str, object], pending_cursor: int, repository_cursor: int) -> None:
    pending = payload.get("pending")
    repositories = payload.get("repositories")
    if not isinstance(pending, list) or not isinstance(repositories, list):
        raise SyncError("bridge_failed")
    if len(pending) > PAGE_SIZE or len(repositories) > PAGE_SIZE:
        raise SyncError("bridge_failed")
    prior = pending_cursor
    for item in pending:
        if not isinstance(item, dict):
            raise SyncError("bridge_failed")
        record_id = _positive_id(item.get("id"))
        _positive_id(item.get("connection_id"))
        _positive_id(item.get("repository_id"))
        checkpoint_ref = item.get("checkpoint_ref")
        checkpoint_sha = item.get("checkpoint_sha")
        if (
            record_id <= prior or not isinstance(item.get("provider"), str)
            or item["provider"] not in PROVIDERS
            or not isinstance(item.get("ref"), str)
            or not isinstance(item.get("after"), str)
            or not {"before", "checkpoint_ref", "checkpoint_sha"}.issubset(item)
            or (item["before"] is not None and (
                not isinstance(item["before"], str)
                or not SHA.fullmatch(item["before"])
            ))
            or not (
                (checkpoint_ref is None and checkpoint_sha is None)
                or (
                    isinstance(checkpoint_ref, str) and REF.fullmatch(checkpoint_ref)
                    and isinstance(checkpoint_sha, str) and SHA.fullmatch(checkpoint_sha)
                )
            )
        ):
            raise SyncError("bridge_failed")
        prior = record_id
    next_pending = payload.get("next_pending_cursor")
    if (len(pending) == PAGE_SIZE) != (next_pending is not None):
        raise SyncError("bridge_failed")
    if next_pending is not None and (
        type(next_pending) is not int or next_pending != prior
    ):
        raise SyncError("bridge_failed")
    if repositories or payload.get("next_repository_cursor") is not None:
        raise SyncError("bridge_failed")


class LocalGit:
    """Inspect one already-updated bare mirror without network operations."""

    def _run(
        self, mirror: Path, *args: str, limit: int = MAX_GIT_BYTES,
        deadline: float | None = None,
    ) -> tuple[int, str]:
        code, output = run_bounded(
            [str(GIT), "-c", "protocol.allow=never", f"--git-dir={mirror}", *args],
            timeout=_remaining_timeout(deadline, 20), output_limit=limit,
            memory_limit=512 * 1024**2,
            failure_code="git_failed", env=safe_git_environment(),
        )
        try:
            return code, output.decode("ascii")
        except UnicodeDecodeError as exc:
            raise SyncError("git_failed") from exc

    def check_capacity(self, mirror: Path, *, deadline: float | None = None) -> None:
        for relative in ("info/grafts", "shallow", "commondir", "refs/replace"):
            if os.path.lexists(mirror / relative):
                raise SyncError("mirror_unavailable")
        code, output = self._run(mirror, "rev-parse", "--is-bare-repository", deadline=deadline)
        if code != 0 or output.strip() != "true":
            raise SyncError("mirror_unavailable")
        code, output = self._run(
            mirror, "for-each-ref", "--count=1", "--format=%(refname)",
            "refs/replace", deadline=deadline,
        )
        if code != 0 or output.strip():
            raise SyncError("mirror_unavailable")
        code, output = self._run(
            mirror, "for-each-ref", f"--count={MAX_REFS + 1}",
            "--format=%(objectname)", "refs/heads", deadline=deadline,
        )
        if code != 0:
            raise SyncError("git_failed")
        if len(output.splitlines()) > MAX_REFS:
            raise SyncError("capacity_exceeded")
        code, output = self._run(
            mirror, "rev-list", "--count", f"--max-count={MAX_COMMITS + 1}", "--all",
            deadline=deadline,
        )
        if code != 0 or not output.strip().isdigit():
            raise SyncError("git_failed")
        if int(output.strip()) > MAX_COMMITS:
            raise SyncError("capacity_exceeded")

    def verify_push(
        self, mirror: Path, ref: str, expected: str,
        checkpoint_ref: str | None = None, checkpoint_sha: str | None = None,
        before: str | None = None,
        *, deadline: float | None = None,
    ) -> None:
        if not isinstance(ref, str) or not isinstance(expected, str):
            raise SyncError("ref_missing")
        try:
            ref_length = len(ref.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise SyncError("ref_missing") from exc
        if (
            not REF.fullmatch(ref)
            or ref_length > 255
            or "\x00" in ref
        ):
            raise SyncError("ref_missing")
        if not SHA.fullmatch(expected):
            raise SyncError("commit_missing")
        code, _ = self._run(mirror, "check-ref-format", ref, deadline=deadline)
        if code != 0:
            raise SyncError("ref_missing")
        code, output = self._run(
            mirror, "for-each-ref", "--count=2", "--format=%(refname)", "refs/heads",
            deadline=deadline,
        )
        if code != 0 or output.splitlines() != [ref]:
            raise SyncError("ref_missing")
        code, output = self._run(
            mirror, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}",
            deadline=deadline,
        )
        if code != 0 or not SHA.fullmatch(output.strip()):
            raise SyncError("ref_missing")
        head = output.strip()
        code, output = self._run(
            mirror, "rev-parse", "--verify", "--end-of-options", f"{expected}^{{commit}}",
            deadline=deadline,
        )
        if code != 0 or output.strip() != expected:
            raise SyncError("commit_missing")
        if head != expected:
            raise SyncError("head_mismatch")
        if checkpoint_ref is not None or checkpoint_sha is not None:
            if (
                checkpoint_ref != ref
                or not isinstance(checkpoint_sha, str)
                or not SHA.fullmatch(checkpoint_sha)
            ):
                raise SyncError("not_ancestor")
            code, _ = self._run(
                mirror, "merge-base", "--is-ancestor", checkpoint_sha, head,
                deadline=deadline,
            )
            if code != 0:
                raise SyncError("not_ancestor" if code == 1 else "git_failed")
        if before is not None:
            if not isinstance(before, str) or not SHA.fullmatch(before):
                raise SyncError("commit_missing")
            if before != "0" * 40:
                code, output = self._run(
                    mirror, "rev-parse", "--verify", "--end-of-options",
                    f"{before}^{{commit}}", deadline=deadline,
                )
                if code != 0 or output.strip() != before:
                    raise SyncError("commit_missing")
                code, _ = self._run(
                    mirror, "merge-base", "--is-ancestor", before, head,
                    deadline=deadline,
                )
                if code != 0:
                    raise SyncError("not_ancestor" if code == 1 else "git_failed")


class Worker:
    """Handle due deliveries without unsigned full-repository reconciliation."""

    def __init__(
        self, mapping: dict[int, Path], mirrors: MirrorRoot, bridge: Bridge,
        git: LocalGit,
    ):
        self.mapping = mapping
        self.mirrors = mirrors
        self.bridge = bridge
        self.git = git
        self.completed = 0
        self.retrying = 0
        self.failed = 0
        self.reconciled = 0
        self.errors = 0
        self.checkpoints: dict[int, tuple[str | None, str | None]] = {}

    def _mirror(self, repository_id: int) -> Path:
        path = self.mapping.get(repository_id)
        if path is None:
            raise SyncError("mirror_unavailable")
        return self.mirrors.validate(path)

    def _pending(self, item: dict[str, object]) -> None:
        delivery_id = _positive_id(item["id"])
        try:
            if item["provider"] != "github" and item["before"] is None:
                raise SyncError("mirror_scope")
            repository_id = _positive_id(item["repository_id"])
            checkpoint_ref, checkpoint_sha = self.checkpoints.get(
                repository_id, (item["checkpoint_ref"], item["checkpoint_sha"])
            )
            mirror = self._mirror(repository_id)
            with mirror_import_lock(mirror) as mirror_fd:
                self.git.check_capacity(mirror)
                if item.get("before") is None:
                    self.git.verify_push(
                        mirror, item["ref"], item["after"],
                        checkpoint_ref, checkpoint_sha,
                    )
                else:
                    self.git.verify_push(
                        mirror, item["ref"], item["after"],
                        checkpoint_ref, checkpoint_sha, before=item["before"],
                    )
                try:
                    options = {"locked": (mirror, mirror_fd)} if getattr(self.bridge, "native", None) else {}
                    result = self.bridge.call("import", delivery_id, checkpoint_sha or "-", **options)
                except SyncError as exc:
                    raise SyncError("timeout" if exc.code == "timeout" else "import_failed") from exc
            if result["status"] == "completed":
                self.checkpoints[repository_id] = (item["ref"], item["after"])
                self.completed += 1
                return
            if result["status"] == "skipped":
                return
            raise SyncError("sha_missing" if result["status"] == "pending" else "import_failed")
        except SyncError as exc:
            if exc.code in {"head_mismatch", "ref_missing", "commit_missing", "not_ancestor"}:
                try:
                    result = self.bridge.call("satisfy", delivery_id)
                    if result["status"] == "completed":
                        self.completed += 1
                        return
                    if result["status"] == "skipped":
                        return
                except SyncError:
                    self.errors += 1
                    return
            code = exc.code if exc.code in FAIL_CODES else "bridge_failed"
            try:
                result = self.bridge.call("fail", delivery_id, code)
                if result["status"] == "pending":
                    self.retrying += 1
                elif result["status"] == "failed":
                    self.failed += 1
                elif result["status"] == "completed":
                    self.completed += 1
            except SyncError:
                self.errors += 1

    def _reconcile(self, repository_id: int) -> None:
        try:
            mirror = self._mirror(_positive_id(repository_id))
            self.git.check_capacity(mirror)
            result = self.bridge.call("reconcile", repository_id)
            if result["status"] in {"completed", "skipped"}:
                self.reconciled += 1
            else:
                self.errors += 1
        except SyncError:
            self.errors += 1

    def run(self) -> dict[str, int]:
        pending_cursor = 0
        repository_cursor = 0
        while True:
            page = self.bridge.call("list", pending_cursor, repository_cursor)
            for item in page["pending"]:
                self._pending(item)
            for repository_id in page["repositories"]:
                self._reconcile(repository_id)
            next_pending = page["next_pending_cursor"]
            next_repository = page["next_repository_cursor"]
            if next_pending is None and next_repository is None:
                break
            pending_cursor = MAX_ID if next_pending is None else next_pending
            repository_cursor = MAX_ID if next_repository is None else next_repository
        return {
            "completed": self.completed, "retrying": self.retrying,
            "failed": self.failed,
            "reconciled": self.reconciled, "errors": self.errors,
        }

    def run_target(
        self, connection_id: int, repository_id: int, delivery_id: int,
        *, expected_target: dict[str, object] | None = None,
    ) -> dict[str, int]:
        target = self.bridge.call("target", connection_id, repository_id, delivery_id)
        _validate_target(target, connection_id, repository_id, delivery_id)
        if expected_target is not None:
            fields = (
                "status", "connection_id", "repository_id", "delivery_id", "provider",
                "ref", "before", "after", "checkpoint_ref", "checkpoint_sha", "identity",
            )
            if not isinstance(expected_target, dict) or any(
                name not in expected_target or target[name] != expected_target[name]
                for name in fields
            ):
                raise SyncError("target_changed")
        self._pending({
            "id": delivery_id,
            "connection_id": connection_id,
            "repository_id": repository_id,
            "provider": target["provider"],
            "ref": target["ref"],
            "before": target["before"],
            "after": target["after"],
            "checkpoint_ref": target["checkpoint_ref"],
            "checkpoint_sha": target["checkpoint_sha"],
        })
        return {
            "completed": self.completed, "retrying": self.retrying,
            "failed": self.failed, "reconciled": 0, "errors": self.errors,
        }

    def run_application(self, application_id: int) -> dict[str, int]:
        """Process one approved application without any provider fetch."""
        from tools import git_host_push_head_apply_policy as apply_policy

        _positive_id(application_id)
        def exact_result(value: object, status: str) -> bool:
            return (type(value) is dict and type(value.get("application_id")) is int
                    and value == {"status": status, "application_id": application_id})

        def summary() -> dict[str, int]:
            return {"completed": self.completed, "retrying": self.retrying,
                    "failed": self.failed, "reconciled": 0, "errors": self.errors}

        try:
            try:
                policy = apply_policy.load_policy()
            except apply_policy.ApplyPolicyError as exc:
                raise SyncError("policy_unavailable") from exc
            target = self.bridge.call("application_target", application_id)
            if exact_result(target, "blocked"):
                self.failed += 1
                return summary()
            if (target["connection_id"] not in policy.connection_ids
                    or target["policy_deployment_id"] != policy.deployment_id
                    or target["policy_generation"] != policy.generation
                    or target["policy_sha256"] != policy.sha256):
                raise SyncError("policy_changed")
            repository_id = _positive_id(target["repository_id"])
            mirror = self._mirror(repository_id)
        except SyncError as exc:
            code = "policy_changed" if exc.code == "policy_changed" else "preimport_retryable"
            try:
                outcome = self.bridge.call("application_fail", application_id, code)
            except SyncError:
                self.errors += 1
                return summary()
            if exact_result(outcome, "pending") and code == "preimport_retryable":
                self.retrying += 1
            elif exact_result(outcome, "blocked"):
                self.failed += 1
            else:
                self.errors += 1
            return summary()
        try:
            with mirror_import_lock(mirror) as mirror_fd:
                self.git.check_capacity(mirror)
                self.git.verify_push(mirror, target["ref"], target["observed_head_sha"],
                                     target["ref"], target["checkpoint_sha"])
                try:
                    refreshed = apply_policy.load_policy()
                except apply_policy.ApplyPolicyError as exc:
                    raise SyncError("policy_changed") from exc
                if refreshed != policy:
                    raise SyncError("policy_changed")
                options = {"locked": (mirror, mirror_fd)} if getattr(self.bridge, "native", None) else {}
                result = self.bridge.call("application_import", application_id, target["checkpoint_sha"], **options)
            if not exact_result(result, "completed"):
                raise SyncError("sha_missing")
            self.completed += 1
        except SyncError as exc:
            code = exc.code if exc.code in FAIL_CODES else "bridge_failed"
            outcome = self.bridge.call("application_fail", application_id, code)
            if exact_result(outcome, "pending"):
                self.retrying += 1
            elif exact_result(outcome, "failed") or exact_result(outcome, "blocked"):
                self.failed += 1
            else:
                self.errors += 1
        return summary()


def _cli_id(value: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > MAX_ID:
        raise SyncError("target_invalid")
    return int(value)


def main() -> int:
    def terminate(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--connection-id")
    parser.add_argument("--repository-id")
    parser.add_argument("--delivery-id")
    parser.add_argument("--application-id")
    parser.add_argument("--retry-delivery-id")
    args = parser.parse_args()
    raw_target = (args.connection_id, args.repository_id, args.delivery_id)
    try:
        retry_id = _cli_id(args.retry_delivery_id) if args.retry_delivery_id is not None else None
        if retry_id is not None and (args.application_id is not None or any(v is not None for v in raw_target)):
            raise SyncError("target_invalid")
        if args.application_id is not None and any(value is not None for value in raw_target):
            raise SyncError("target_invalid")
        if any(value is not None for value in raw_target):
            if any(value is None for value in raw_target):
                raise SyncError("target_invalid")
            target = tuple(_cli_id(value) for value in raw_target)
        else:
            target = None
        application_id = _cli_id(args.application_id) if args.application_id is not None else None
    except SyncError as exc:
        print(f"Git sync worker failed: {exc.code}", file=sys.stderr)
        return 2
    registry_name = os.environ.get("REDMINE_GIT_SYNC_REGISTRY", "")
    root_name = os.environ.get("REDMINE_GIT_SYNC_MIRROR_ROOT", "")
    if not registry_name or not root_name:
        print("Git sync worker configuration is unavailable", file=sys.stderr)
        return 2
    registry_path = Path(registry_name)
    try:
        mapping = read_registry(registry_path)
        mirrors = MirrorRoot(Path(root_name))
        with single_worker_lock(registry_path):
            worker = Worker(mapping, mirrors, Bridge(), LocalGit())
            if retry_id is not None:
                result = worker.bridge.call("retry", retry_id)
                print(json.dumps(result, separators=(",", ":")))
                return 0 if result["status"] == "pending" else 1
            if application_id is not None:
                summary = worker.run_application(application_id)
            else:
                summary = worker.run() if target is None else worker.run_target(*target)
    except WorkerBusy:
        print("Git sync worker is already running", file=sys.stderr)
        return 75
    except SyncError as exc:
        print(f"Git sync worker failed: {exc.code}", file=sys.stderr)
        return 2
    print(json.dumps(summary, separators=(",", ":")))
    return 1 if summary["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
