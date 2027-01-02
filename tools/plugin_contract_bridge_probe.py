# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise an unchanged first-party Ruby plugin through real Puma and the Python front."""

from __future__ import annotations

import argparse
import asyncio
import errno
import hashlib
import json
import os
import secrets
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path
from unittest import mock
from urllib.parse import quote, unquote, urlsplit

import httpx

from python_issue_status_route import issue_status_json
from python_puma_launcher import launch_puma
from python_issue_status_supervisor import supervised_issue_status_front
from python_puma_release import ReleasePin, release_digest
from python_front_controller import (
    ISSUE_STATUS_XML_PREFLIGHT_HEADER,
    ROLE_DETAIL_JSON_PREFLIGHT_HEADER,
    ROLE_DETAIL_XML_PREFLIGHT_HEADER,
    ROLES_JSON_PREFLIGHT_HEADER,
    ROLES_XML_PREFLIGHT_HEADER,
    TRACKER_XML_PREFLIGHT_HEADER,
    ISSUE_PRIORITIES_XML_PREFLIGHT_HEADER,
    DOCUMENT_CATEGORIES_XML_PREFLIGHT_HEADER,
    TIME_ENTRY_ACTIVITIES_XML_PREFLIGHT_HEADER,
    DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER,
    ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER,
    TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER,
    TRACKER_JSON_PREFLIGHT_HEADER,
    ISSUE_STATUS_JSON_ANONYMOUS_ID_HEADER,
    ISSUE_STATUS_JSON_COUNT_HEADER,
    ISSUE_STATUS_JSON_DIGEST_HEADER,
    ISSUE_STATUS_JSON_PREFLIGHT_HEADER,
    ISSUE_STATUS_JSON_PREFIX,
    ProxyLimits,
    PythonFrontController,
)

HOST = "redmine.example.test"
TOKEN = b"BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
WRONG_TOKEN = b"CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC"
PLUGIN_DIRECTORY = "test/fixtures/plugin_contract_plugins"
ROUTE = "/plugin_contract/issues/1"
OWNER_PATH = "/issue_statuses.json"
TIMEOUT = 20.0
PROBE_SECONDS = 300.0
CLEANUP_RESERVE_SECONDS = 60.0
MAX_RESPONSE_BYTES = 256 * 1024
MAX_ASGI_EVENTS = 64
MAX_CAPTURE_BYTES = 16 * 1024 * 1024
MASK_BYTE = b"X"
PROBE_LIMITS = ProxyLimits(request_bytes=64 * 1024,
                           response_bytes=MAX_RESPONSE_BYTES,
                           request_seconds=20, response_seconds=20)


class ProbeError(RuntimeError):
    """A fixed stage failed without exposing private response or log content."""


@dataclass(frozen=True)
class OwnerResult:
    status: int
    body: bytes
    headers: tuple[tuple[bytes, bytes], ...]
    promotions: int


@dataclass(frozen=True)
class OwnerRequestSpec:
    method: str = "GET"
    path: str = OWNER_PATH
    scheme: str = "https"
    host: bytes = HOST.encode()
    accept_encoding: bytes | None = b"identity"
    body: bytes = b""
    peer: tuple[str, int] = ("203.0.113.9", 1234)
    extra_headers: tuple[tuple[bytes, bytes], ...] = ()

    def scope(self) -> dict:
        path, _, query = self.path.partition("?")
        headers = [(b"host", self.host)]
        if self.accept_encoding is not None:
            headers.append((b"accept-encoding", self.accept_encoding))
        return {
            "type": "http", "scheme": self.scheme, "root_path": "",
            "method": self.method, "raw_path": path.encode(),
            "path": unquote(path), "query_string": query.encode(),
            "headers": [*headers, *self.extra_headers],
            "client": self.peer,
        }


OWNER_REQUEST = OwnerRequestSpec()


class _ObservedUdsTransport(httpx.AsyncBaseTransport):
    """Record actual front-to-Puma sends without changing their responses."""

    def __init__(self, inner: httpx.AsyncBaseTransport, observed: list[tuple]):
        self.inner = inner
        self.observed = observed

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        names = tuple(name.lower() for name, _ in request.headers.raw)
        self.observed.append((
            request.method, request.url.raw_path, names,
            ISSUE_STATUS_JSON_PREFLIGHT_HEADER in names,
        ))
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


class _TestOnlyOwnerFront(PythonFrontController):
    """Retain the old private owner protocol only inside this probe."""

    def _owner_admitted(self) -> bool:
        return True


def require(condition: bool, stage: str) -> None:
    if not condition:
        raise ProbeError(stage)


def _duration(deadline: float | None, limit: float, stage: str) -> float:
    if deadline is None:
        return limit
    remaining = deadline - time.monotonic()
    require(remaining > 0, stage)
    return min(limit, remaining)


def _private_file(path: Path, content: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(content)


def _mode_600(path: Path) -> bool:
    details = path.lstat()
    return (stat.S_ISREG(details.st_mode) and details.st_uid == os.geteuid()
            and stat.S_IMODE(details.st_mode) == 0o600)


def _scan_redacted(path: Path, expected_size: int) -> None:
    """Accept only a same-size, fully redacted private copy."""
    require(_mode_600(path) and path.stat().st_size == expected_size, "masked-log-mode")
    with path.open("rb") as stream:
        while chunk := stream.read(64 * 1024):
            require(chunk.count(MASK_BYTE) == len(chunk), "masked-log-scan")


def _redact_and_scan(raw: Path) -> None:
    """Replace every raw byte before inspecting only the masked copy."""
    require(_mode_600(raw), "raw-log-mode")
    require(raw.stat().st_size <= MAX_CAPTURE_BYTES, "raw-log-size")
    masked = raw.with_suffix(raw.suffix + ".masked")
    fd = os.open(masked, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    with raw.open("rb") as source, os.fdopen(fd, "wb") as target:
        while chunk := source.read(64 * 1024):
            target.write(MASK_BYTE * len(chunk))
    _scan_redacted(masked, raw.stat().st_size)


def _signal_owned(process: subprocess.Popen[bytes], action: signal.Signals) -> None:
    """Signal only the process group created by this probe."""
    _signal_group(process.pid, action)


def _group_members(group: int) -> list[tuple[int, int]]:
    """Return live PID/UID pairs from an owned Linux process group."""
    members = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            fields = (entry / "stat").read_text().rpartition(") ")[2].split()
            require(len(fields) > 2, "process-stat-format")
            if int(fields[2]) == group and fields[0] not in {"Z", "X"}:
                members.append((int(entry.name), entry.stat().st_uid))
        except OSError as exc:
            if exc.errno in {errno.ENOENT, errno.ESRCH}:
                continue
            raise
        except ValueError as exc:
            raise ProbeError("process-stat-format") from exc
    return members


def _group_alive(group: int) -> bool:
    try:
        return bool(_group_members(group))
    except OSError:
        return True


def _signal_group(group: int, action: signal.Signals) -> None:
    members = _group_members(group)
    if not members:
        return
    require(all(uid == os.geteuid() for _, uid in members), "process-group-owner")
    try:
        os.killpg(group, action)
    except ProcessLookupError:
        pass


def _stop_owned_group(process: subprocess.Popen[bytes], deadline: float,
                      *, graceful: bool = True) -> bool:
    """Stop descendants even when the group leader already exited."""
    group = process.pid
    if graceful and time.monotonic() < deadline:
        _signal_group(group, signal.SIGTERM)
        grace_end = min(time.monotonic() + 1, deadline)
        while _group_alive(group) and time.monotonic() < grace_end:
            time.sleep(0.05)
    if _group_alive(group):
        _signal_group(group, signal.SIGKILL)
    try:
        process.wait(timeout=max(0.05, min(2, deadline - time.monotonic())))
    except subprocess.TimeoutExpired:
        pass
    return process.poll() is not None and not _group_alive(group)


def _safe_scratch(path: Path) -> bool:
    try:
        details = path.lstat()
        return (path.is_absolute() and path.resolve(strict=True) == path
                and path.parent == Path(tempfile.gettempdir()).resolve()
                and path.name.startswith("redmine-plugin-bridge-")
                and stat.S_ISDIR(details.st_mode)
                and stat.S_IMODE(details.st_mode) == 0o700
                and details.st_uid == os.geteuid())
    except (OSError, ValueError):
        return False


def _cleanup_worker(kind: str, scratch: Path) -> int:
    """Run blocking cleanup I/O only inside a disposable owned process group."""
    if not _safe_scratch(scratch):
        return 2
    try:
        if kind == "mask":
            logs = list(scratch.glob("*.raw"))
            for name in ("test.log", "production.log"):
                rails_log = scratch / "source/log" / name
                if rails_log.exists():
                    logs.append(rails_log)
            require(len(logs) <= 32, "raw-log-count")
            for path in logs:
                _redact_and_scan(path)
        elif kind == "remove":
            shutil.rmtree(scratch)
        else:
            return 2
    except (OSError, ProbeError):
        return 2
    return 0


def _wal_worker(scratch: Path, database: Path) -> int:
    if not _safe_scratch(scratch):
        return 2
    try:
        require(database.resolve(strict=True) == database and
                database.is_relative_to(scratch) and _mode_600(database),
                "wal-database")
        with closing(sqlite3.connect(database, timeout=5)) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("BEGIN")
            connection.execute("SELECT count(*) FROM issue_statuses").fetchone()
            _private_file(scratch / "wal-ready", b"ready\n")
            while True:
                time.sleep(60)
    except (OSError, ProbeError, sqlite3.Error):
        return 2


def _database_state(path: Path, deadline: float | None = None) -> tuple[int, str, int, str]:
    with closing(sqlite3.connect(path, timeout=_duration(deadline, 5, "database-deadline"))) as database:
        database.set_progress_handler(
            lambda: int(deadline is not None and time.monotonic() >= deadline), 100,
        )
        issue = database.execute("SELECT subject FROM issues WHERE id = 1").fetchone()
        count = database.execute("SELECT count(*) FROM issues").fetchone()[0]
        newest = database.execute("SELECT subject FROM issues ORDER BY id DESC LIMIT 1").fetchone()
        unauthorized = database.execute(
            "SELECT count(*) FROM issues WHERE subject = 'Unauthorized bridge change'"
        ).fetchone()[0]
    require(issue is not None and newest is not None, "database-state")
    return count, issue[0], unauthorized, newest[0]


def _database_observer(path: Path, deadline: float) -> sqlite3.Connection:
    observer = sqlite3.connect(path, timeout=_duration(deadline, 5, "observer-deadline"),
                               isolation_level=None)
    observer.set_progress_handler(lambda: int(time.monotonic() >= deadline), 100)
    return observer


def _data_version(observer: sqlite3.Connection, deadline: float) -> int:
    _duration(deadline, 5, "observer-deadline")
    result = observer.execute("PRAGMA data_version").fetchone()
    _duration(deadline, 5, "observer-deadline")
    require(result is not None and isinstance(result[0], int), "observer-state")
    return result[0]


def _backup(source: Path, target: Path, deadline: float | None = None) -> None:
    timeout = _duration(deadline, 5, "backup-deadline")
    with closing(sqlite3.connect(source, timeout=timeout)) as origin, closing(
        sqlite3.connect(target, timeout=timeout)
    ) as copy:
        origin.backup(copy, pages=64, progress=lambda *_: _duration(
            deadline, 5, "backup-deadline"
        ))
        require(copy.execute("PRAGMA integrity_check").fetchone() == ("ok",), "backup-integrity")
        logins = {row[0] for row in copy.execute(
            "SELECT login FROM users WHERE login IN ('jsmith', 'someone')"
        )}
        require(logins == {"jsmith", "someone"}, "backup-fixtures")
    os.chmod(target, 0o600)
    require(_mode_600(target), "backup-mode")


def require_positive_owner_control(native: httpx.Response, private: httpx.Response,
                                   front: OwnerResult) -> None:
    """The test-only owner protocol must promote an exact private approval."""
    raw = [(name.lower(), value) for name, value in private.headers.raw]
    private_headers = [(name, value) for name, value in raw
                       if name.startswith(ISSUE_STATUS_JSON_PREFIX)]
    expected = {
        ISSUE_STATUS_JSON_PREFLIGHT_HEADER,
        ISSUE_STATUS_JSON_ANONYMOUS_ID_HEADER,
        ISSUE_STATUS_JSON_COUNT_HEADER,
        ISSUE_STATUS_JSON_DIGEST_HEADER,
    }
    require(native.status_code == 200 and bool(native.content), "owner-native")
    require(private.status_code == 204 and private.content == b"", "owner-private-204")
    require(len(private_headers) == 4 and {name for name, _ in private_headers} == expected,
            "owner-private-headers")
    require(dict(private_headers)[ISSUE_STATUS_JSON_PREFLIGHT_HEADER] == b"approved",
            "owner-private-approval")
    require(PythonFrontController._issue_status_json_approval(
        private.status_code, private.headers.raw, private.content,
    ) is not None, "owner-private-shape")
    require(front.status == 200 and front.body == native.content and front.promotions == 1,
            "owner-positive-promotion")
    require(not any(name.lower().startswith(b"x-redmine-python-")
                    for name, _ in front.headers), "owner-private-leak")


def require_loaded_fallback(native: httpx.Response, private: httpx.Response,
                            front: OwnerResult) -> None:
    require(native.status_code == private.status_code == front.status == 200,
            "loaded-status")
    require(native.content == private.content == front.body and bool(front.body),
            "loaded-native-bytes")
    require(not any(name.lower().startswith(b"x-redmine-python-")
                    for name, _ in private.headers.raw), "loaded-private-marker")
    require(front.promotions == 0, "loaded-promotion")


def require_viewer_denial(direct: httpx.Response, front: httpx.Response,
                          before_direct: tuple, before_front: tuple,
                          after_direct: tuple, after_front: tuple,
                          before_versions: tuple[int, int],
                          after_versions: tuple[int, int]) -> None:
    require(direct.status_code == front.status_code == 403, "viewer-denial")
    require(before_direct == before_front == after_direct == after_front and
            after_direct[2] == 0, "viewer-no-write")
    require(before_versions == after_versions, "viewer-no-database-write")


class Probe:
    def __init__(self, source: Path, lock_file: Path, *, inject_wrong_token: bool = False):
        self.source = source.resolve(strict=True)
        self.lock_file = lock_file.resolve(strict=True)
        require(self.lock_file.is_file() and self.lock_file.stat().st_size <= 1024 * 1024,
                "lock-file-size")
        self.inject_wrong_token = inject_wrong_token
        self.deadline = time.monotonic() + PROBE_SECONDS
        self.run_deadline = self.deadline - CLEANUP_RESERVE_SECONDS
        self.root: Path | None = None
        self.tree: Path | None = None
        self.processes: list[subprocess.Popen[bytes]] = []
        self.active_groups: set[int] = set()
        self.logs: list[Path] = []
        self.worktree_added = False
        self.wal_keeper: subprocess.Popen[bytes] | None = None
        self.residual_dir = Path("/dev/shm")
        self.residual_manifest: Path | None = None
        self.source_commit = "unverified"
        self.production_pin: ReleasePin | None = None
        self.cleanup_stage = "not-started"

    @property
    def scratch(self) -> Path:
        assert self.root is not None
        return self.root

    @property
    def worktree(self) -> Path:
        assert self.tree is not None
        return self.tree

    def _log(self, name: str):
        path = self.scratch / f"{name}.raw"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
        self.logs.append(path)
        return os.fdopen(fd, "wb", buffering=0)

    def _spawn(self, command: list[str], *, cwd: Path,
               env: dict[str, str] | None = None, output=None,
               capture: bool = False) -> subprocess.Popen[bytes]:
        process = subprocess.Popen(
            command, cwd=cwd, env=env,
            stdout=subprocess.PIPE if capture else
            (output if output is not None else subprocess.DEVNULL),
            stderr=subprocess.STDOUT, start_new_session=True,
        )
        self.processes.append(process)
        self.active_groups.add(process.pid)
        return process

    def _run(self, name: str, command: list[str], *, env: dict[str, str] | None = None,
             cwd: Path | None = None, timeout: float = 180.0) -> None:
        timeout = _duration(self.run_deadline, timeout, "whole-probe-deadline")
        with self._log(name) as output:
            try:
                process = self._spawn(command, cwd=cwd or self.worktree,
                                      env=env, output=output)
                result = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                if _stop_owned_group(process, self.deadline):
                    self.active_groups.discard(process.pid)
                raise ProbeError(name) from exc
            except OSError as exc:
                raise ProbeError(name) from exc
        if _group_alive(process.pid):
            if _stop_owned_group(process, self.deadline):
                self.active_groups.discard(process.pid)
            raise ProbeError(name)
        self.active_groups.discard(process.pid)
        require(result == 0, name)

    def _capture(self, name: str, command: list[str], *, deadline: float,
                 limit: int = 1024 * 1024, cwd: Path | None = None) -> bytes:
        process = self._spawn(command, cwd=cwd or self.source, capture=True)
        try:
            output, _ = process.communicate(timeout=_duration(deadline, 10, name))
        except subprocess.TimeoutExpired as exc:
            if _stop_owned_group(process, self.deadline):
                self.active_groups.discard(process.pid)
            raise ProbeError(name) from exc
        if _group_alive(process.pid):
            if _stop_owned_group(process, self.deadline):
                self.active_groups.discard(process.pid)
            raise ProbeError(name)
        self.active_groups.discard(process.pid)
        require(process.returncode == 0 and len(output) <= limit, name)
        return output

    def _env(self, database: Path, *, plugin: bool) -> dict[str, str]:
        env = os.environ.copy()
        env.update({
            "RAILS_ENV": "test", "TZ": "UTC", "SCMS": "filesystem",
            "DATABASE_URL": f"sqlite3:{database}",
            "REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER": "1",
            "REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER_TOKEN": TOKEN.decode("ascii"),
            "REDMINE_PYTHON_FRONT_ISSUE_STATUS_PUBLIC_HOST": HOST,
        })
        if plugin:
            env["REDMINE_PLUGINS_DIRECTORY"] = PLUGIN_DIRECTORY
        else:
            env.pop("REDMINE_PLUGINS_DIRECTORY", None)
        return env

    def prepare(self) -> tuple[Path, Path]:
        os.umask(0o077)
        self.root = Path(tempfile.mkdtemp(prefix="redmine-plugin-bridge-"))
        require(stat.S_IMODE(self.root.stat().st_mode) == 0o700, "scratch-mode")
        commit = self._capture("source-commit", ["git", "rev-parse", "HEAD"],
                               deadline=self.run_deadline, limit=64).strip()
        require(len(commit) == 40 and all(byte in b"0123456789abcdef" for byte in commit),
                "source-commit")
        self.source_commit = commit.decode("ascii")
        self.tree = self.root / "source"
        self._run("worktree-add", ["git", "worktree", "add", "--detach",
                                   str(self.tree), self.source_commit],
                  cwd=self.source, timeout=30)
        self.worktree_added = True
        checked_out = self._capture("worktree-commit", ["git", "rev-parse", "HEAD"],
                                    deadline=self.run_deadline, limit=64,
                                    cwd=self.worktree).strip()
        require(checked_out == commit, "worktree-commit-drift")
        shutil.copyfile(self.lock_file, self.tree / "Gemfile.lock")
        os.chmod(self.tree / "Gemfile.lock", 0o600)
        database = self.tree / "db/bridge-setup.sqlite3"
        _private_file(self.tree / "config/database.yml", (
            "test:\n  adapter: sqlite3\n  database: " + str(database) + "\n"
        ).encode())
        require(_mode_600(self.tree / "config/database.yml"), "database-config-mode")
        # Disposable CI trees are mutable. Record a consistency baseline before
        # any Rails tasks run, never a trusted production release digest.
        self.production_pin = ReleasePin(
            release_digest(**self._production_paths(), protected=False), protected=False,
        )
        env = self._env(database, plugin=True)
        self._run("rails-setup", ["bundle", "exec", "rake", "ci:setup"], env=env)
        self._run("rails-fixtures", ["bundle", "exec", "rake", "db:fixtures:load"], env=env)
        runner = self.root / "setup.rb"
        _private_file(runner, (
            "Setting.rest_api_enabled = '1'\n"
            "Setting.login_required = '0'\n"
            "issue = Issue.find(1)\n"
            "viewer = User.find(7)\n"
            "role = Role.create!(name: 'Bridge viewer', permissions: [:view_issues])\n"
            "Member.create!(user: viewer, project: issue.project, role_ids: [role.id])\n"
            "viewer.pref.save!\n"
            "raise 'viewer preference missing' unless viewer.pref.persisted?\n"
            "raise 'viewer cannot see issue' unless issue.visible?(viewer)\n"
            "raise 'viewer may edit issue' if viewer.allowed_to?(:edit_issues, issue.project)\n"
        ).encode())
        self._run("rails-viewer", ["bundle", "exec", "rails", "runner", str(runner)],
                  env=env)
        require(_mode_600(database), "setup-database-mode")
        direct = self.tree / "db/bridge-direct.sqlite3"
        front = self.tree / "db/bridge-front.sqlite3"
        _backup(database, direct, self.run_deadline)
        _backup(database, front, self.run_deadline)
        require(direct.stat().st_ino != front.stat().st_ino, "backup-identity")
        require(_database_state(direct, self.run_deadline) ==
                _database_state(front, self.run_deadline), "backup-state")
        require(_mode_600(self.tree / "log/test.log"), "rails-log-mode")
        return direct, front

    def start_puma(self, name: str, database: Path, *, plugin: bool,
                   socket: Path) -> subprocess.Popen[bytes]:
        _duration(self.run_deadline, 45, "whole-probe-deadline")
        require(not socket.exists(), "socket-stale")
        with self._log(name) as output:
            process = self._spawn(
                ["bundle", "exec", "puma", "-b", f"unix://{socket}", "-e", "test"],
                cwd=self.worktree, env=self._env(database, plugin=plugin),
                output=output,
            )
        return self._wait_for_puma(process, socket)

    def _production_paths(self) -> dict:
        ruby = shutil.which("ruby")
        require(ruby is not None, "ruby-unavailable")
        bundle = os.environ.get("BUNDLE_PATH")
        paths = os.environ.get("GEM_PATH", "").split(os.pathsep)
        return {
            "root": self.worktree, "ruby": Path(ruby).resolve(strict=True),
            "bundle_path": Path(bundle).resolve(strict=True) if bundle else None,
            "gem_paths": tuple(Path(p).resolve() for p in paths if p and Path(p).is_dir()),
        }

    def start_production(self, database: Path, socket: Path) -> subprocess.Popen[bytes]:
        _duration(self.run_deadline, 45, "whole-probe-deadline")
        require(self.production_pin is not None, "missing-release-pin")
        paths = self._production_paths()
        with self._log("puma-production") as output:
            process = launch_puma(
                **paths, release_pin=self.production_pin, database=database,
                socket=socket, output=output, secret_key_base=secrets.token_hex(64),
                gemfile_sha256=hashlib.sha256((self.source / "Gemfile").read_bytes()).hexdigest(),
                lock_sha256=hashlib.sha256(self.lock_file.read_bytes()).hexdigest(),
            )
        self.processes.append(process)
        self.active_groups.add(process.pid)
        self._wait_for_puma(process, socket, production=True)
        self.production_pin.verify_child(process, **paths)
        return process

    def _wait_for_puma(self, process: subprocess.Popen[bytes],
                       socket: Path, *, production: bool = False) -> subprocess.Popen[bytes]:
        deadline = time.monotonic() + _duration(
            self.run_deadline, 45, "whole-probe-deadline"
        )
        while time.monotonic() < deadline:
            require(process.poll() is None, "puma-exited")
            if socket.exists():
                details = socket.lstat()
                require(stat.S_ISSOCK(details.st_mode), "socket-kind")
                if production:
                    require(details.st_uid == os.geteuid() and
                            stat.S_IMODE(details.st_mode) == 0o600, "production-socket-mode")
                else:
                    os.chmod(socket, 0o600)
                return process
            time.sleep(0.1)
        raise ProbeError("puma-start-timeout")

    def stop_puma(self, process: subprocess.Popen[bytes], socket: Path) -> None:
        stopped = _stop_owned_group(
            process, self.deadline, graceful=time.monotonic() < self.run_deadline,
        )
        if stopped:
            self.active_groups.discard(process.pid)
        if socket.exists():
            socket.unlink()
        require(stopped and not socket.exists(), "puma-cleanup")

    def keep_wal(self, database: Path) -> None:
        ready = self.scratch / "wal-ready"
        self.wal_keeper = self._spawn(
            [sys.executable, str(self.source / "tools/plugin_contract_bridge_probe.py"),
             "--wal-keeper", "--scratch", str(self.scratch), "--database", str(database)],
            cwd=self.source,
        )
        deadline = time.monotonic() + _duration(
            self.run_deadline, 5, "whole-probe-deadline"
        )
        while time.monotonic() < deadline:
            require(self.wal_keeper.poll() is None, "wal-keeper-exited")
            if ready.exists() and all(Path(f"{database}{suffix}").is_file()
                                      for suffix in ("-wal", "-shm")):
                require(_mode_600(ready), "wal-ready-mode")
                return
            time.sleep(0.05)
        raise ProbeError("wal-sidecars")

    def verify_plugin_free_registration(self, database: Path) -> None:
        runner = self.scratch / "verify-plugin-free.rb"
        _private_file(runner, (
            "raise 'plugin registered' unless Redmine::Plugin.registered_plugins.empty?\n"
            "raise 'plugin directory loaded' unless Redmine::PluginLoader.directories.empty?\n"
        ).encode())
        self._run("plugin-free-registration", ["bundle", "exec", "rails", "runner",
                                                str(runner)],
                  env=self._env(database, plugin=False))

    def _cleanup_command(self, name: str, command: list[str], *, limit: float) -> bool:
        process: subprocess.Popen[bytes] | None = None
        try:
            process = self._spawn(command, cwd=self.source)
            result = process.wait(timeout=_duration(self.deadline, limit, name))
        except (OSError, subprocess.TimeoutExpired, ProbeError):
            if process is not None:
                try:
                    if _stop_owned_group(process, self.deadline):
                        self.active_groups.discard(process.pid)
                except (OSError, ProbeError):
                    pass
            return False
        if _group_alive(process.pid):
            try:
                if _stop_owned_group(process, self.deadline):
                    self.active_groups.discard(process.pid)
            except (OSError, ProbeError):
                pass
            return False
        self.active_groups.discard(process.pid)
        return result == 0

    def _registered_worktree(self) -> bool | None:
        if self.tree is None:
            return False
        try:
            listing = self._capture("worktree-list", ["git", "worktree", "list",
                                                      "--porcelain"],
                                    deadline=self.deadline)
        except (OSError, ProbeError):
            return None
        target = b"worktree " + os.fsencode(self.tree)
        return target in listing.splitlines()

    def _write_residual(self, failures: list[str], registered: bool | None) -> None:
        active = sorted(group for group in self.active_groups if _group_alive(group))
        scratch_remaining = self.root is not None and self.root.exists()
        details = {
            "schema": "redmine-plugin-bridge-residual-v1",
            "source_commit": self.source_commit,
            "source": str(self.source),
            "scratch": str(self.root) if self.root is not None else None,
            "owner_uid": os.geteuid(),
            "active_groups": active,
            "registered_worktree": registered,
            "scratch_remaining": scratch_remaining,
            "cleanup_verified_zero": (not scratch_remaining and registered is False
                                      and not active),
            "failures": sorted(set(failures)),
        }
        path = self.residual_dir / (
            "redmine-plugin-bridge-residual-" + secrets.token_hex(12) + ".json"
        )
        _private_file(path, (json.dumps(details, sort_keys=True) + "\n").encode())
        require(_mode_600(path), "residual-manifest-mode")
        self.residual_manifest = path

    def cleanup(self) -> None:
        failures: list[str] = []
        self.cleanup_stage = "process-stop"
        for group in tuple(self.active_groups):
            try:
                _signal_group(group, signal.SIGTERM)
            except (OSError, ProbeError):
                failures.append("process-group")
        grace_end = min(time.monotonic() + 3, self.deadline - 45)
        while time.monotonic() < grace_end and any(
            _group_alive(group) for group in self.active_groups
        ):
            time.sleep(0.05)
        for group in tuple(self.active_groups):
            if _group_alive(group):
                try:
                    _signal_group(group, signal.SIGKILL)
                except (OSError, ProbeError):
                    failures.append("process-kill")
        self.cleanup_stage = "process-reap"
        reap_end = min(time.monotonic() + 3, self.deadline - 40)
        for process in self.processes:
            if process.poll() is None:
                try:
                    process.wait(timeout=max(0.05, reap_end - time.monotonic()))
                except (OSError, subprocess.TimeoutExpired):
                    failures.append("process-leftover")
        for group in tuple(self.active_groups):
            if _group_alive(group):
                failures.append("process-leftover")
            else:
                self.active_groups.discard(group)
        worker = str(self.source / "tools/plugin_contract_bridge_probe.py")
        self.cleanup_stage = "mask"
        if self.root is not None and self.root.exists():
            if not self._cleanup_command(
                "mask-worker", [sys.executable, worker, "--cleanup-worker", "mask",
                                "--scratch", str(self.root)], limit=20,
            ):
                failures.append("mask-worker")
        self.cleanup_stage = "worktree-remove"
        if self.tree is not None and (self.worktree_added or self.tree.exists()):
            if not self._cleanup_command(
                "worktree-remove", ["git", "worktree", "remove", "--force",
                                    str(self.tree)], limit=20,
            ):
                failures.append("worktree-remove")
        self.cleanup_stage = "scratch-remove"
        if self.root is not None and self.root.exists():
            if not self._cleanup_command(
                "scratch-remove", [sys.executable, worker, "--cleanup-worker", "remove",
                                   "--scratch", str(self.root)], limit=15,
            ):
                failures.append("scratch-remove")
        self.cleanup_stage = "verify"
        registered = self._registered_worktree()
        if registered is not False:
            failures.append("worktree-registered")
        if self.root is not None and self.root.exists():
            failures.append("scratch-leftover")
        for group in tuple(self.active_groups):
            if _group_alive(group):
                failures.append("process-leftover")
            else:
                self.active_groups.discard(group)
        if time.monotonic() > self.deadline:
            failures.append("cleanup-deadline")
        if failures:
            self.cleanup_stage = "manifest"
            try:
                self._write_residual(failures, registered)
            except (OSError, ProbeError):
                failures.append("residual-manifest")
        if failures:
            raise ProbeError("cleanup")


async def _request(client: httpx.AsyncClient, method: str, path: str,
                   *, deadline: float | None = None, **kwargs) -> httpx.Response:
    """Read at most one bounded decoded HTTP response body."""
    chunks: list[bytes] = []
    size = 0
    async with asyncio.timeout(_duration(deadline, TIMEOUT, "request-deadline")):
        async with client.stream(method, path, **kwargs) as response:
            length = response.headers.get("content-length")
            if length is not None:
                require(length.isdecimal() and int(length) <= MAX_RESPONSE_BYTES,
                        "response-length")
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                require(size <= MAX_RESPONSE_BYTES, "response-body-limit")
                chunks.append(chunk)
            return httpx.Response(response.status_code, headers=response.headers.raw,
                                  content=b"".join(chunks), request=response.request)


def _direct_client(socket: Path) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(socket),
                              trust_env=False), base_url=f"http://{HOST}",
                             timeout=TIMEOUT, follow_redirects=False, trust_env=False)


def _front_client(socket: Path) -> tuple[PythonFrontController, httpx.AsyncClient]:
    app = PythonFrontController(puma_socket=socket, public_host=HOST,
                                 limits=PROBE_LIMITS)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                               base_url=f"https://{HOST}", timeout=TIMEOUT,
                               follow_redirects=False, trust_env=False)
    return app, client


async def differential(direct_socket: Path, front_socket: Path,
                       direct_db: Path, front_db: Path, deadline: float) -> None:
    app, front = _front_client(front_socket)
    async with _direct_client(direct_socket) as direct, front:
        dlogin = await _request(direct, "POST", "/login", deadline=deadline,
                                data={"username": "jsmith", "password": "jsmith"})
        flogin = await _request(front, "POST", "/login", deadline=deadline,
                                data={"username": "jsmith", "password": "jsmith"})
        require(dlogin.status_code == flogin.status_code == 302, "authorized-login")
        before_direct, before_front = (_database_state(direct_db, deadline),
                                       _database_state(front_db, deadline))
        require(before_direct == before_front, "authorized-before-state")
        data = {"subject": "Bridge differential route"}
        dpatch = await _request(direct, "PATCH", ROUTE, deadline=deadline, data=data)
        fpatch = await _request(front, "PATCH", ROUTE, deadline=deadline, data=data)
        require(dpatch.status_code == fpatch.status_code == 200 and
                dpatch.content == fpatch.content and
                dpatch.headers.get("content-type") == fpatch.headers.get("content-type") and
                "application/json" in dpatch.headers.get("content-type", ""),
                "authorized-route")
        after_direct, after_front = (_database_state(direct_db, deadline),
                                     _database_state(front_db, deadline))
        require(after_direct == after_front and
                after_direct[1] == "Bridge differential route" and
                after_direct[0] == before_direct[0], "authorized-write")

        issue_data = {"project_id": "1", "issue[tracker_id]": "2",
                      "issue[subject]": "Plugin hook contract",
                      "issue[description]": "Bridge differential hook"}
        dpost = await _request(direct, "POST", "/issues", deadline=deadline,
                               data=issue_data)
        fpost = await _request(front, "POST", "/issues", deadline=deadline,
                               data=issue_data)
        dlocation = urlsplit(dpost.headers.get("location", ""))
        flocation = urlsplit(fpost.headers.get("location", ""))
        require(dpost.status_code == fpost.status_code == 302 and
                dlocation.path == flocation.path and dlocation.path.startswith("/issues/") and
                dlocation.scheme in ("", "http", "https") and
                flocation.scheme in ("", "http", "https"), "hook-redirect")
        hook_direct, hook_front = (_database_state(direct_db, deadline),
                                   _database_state(front_db, deadline))
        require(hook_direct == hook_front and hook_direct[0] == after_direct[0] + 1 and
                hook_direct[3] == "Changed by plugin hook", "hook-write")
    require(app.issue_status_owned_responses == 0, "plugin-route-promotion")

    _, front = _front_client(front_socket)
    async with _direct_client(direct_socket) as direct, front:
        dlogin = await _request(direct, "POST", "/login", deadline=deadline,
                                data={"username": "someone", "password": "foo"})
        flogin = await _request(front, "POST", "/login", deadline=deadline,
                                data={"username": "someone", "password": "foo"})
        require(dlogin.status_code == flogin.status_code == 302, "viewer-login")
        before_direct, before_front = (_database_state(direct_db, deadline),
                                       _database_state(front_db, deadline))
        require(before_direct == before_front, "viewer-before-state")
        data = {"subject": "Unauthorized bridge change"}
        with closing(_database_observer(direct_db, deadline)) as direct_observer, \
             closing(_database_observer(front_db, deadline)) as front_observer:
            before_versions = (_data_version(direct_observer, deadline),
                               _data_version(front_observer, deadline))
            dpatch = await _request(direct, "PATCH", ROUTE, deadline=deadline, data=data)
            fpatch = await _request(front, "PATCH", ROUTE, deadline=deadline, data=data)
            after_versions = (_data_version(direct_observer, deadline),
                              _data_version(front_observer, deadline))
        after_direct, after_front = (_database_state(direct_db, deadline),
                                     _database_state(front_db, deadline))
        require_viewer_denial(dpatch, fpatch, before_direct, before_front,
                              after_direct, after_front,
                              before_versions, after_versions)


def _owner_app(socket: Path, database: Path, token: bytes,
               *, child: subprocess.Popen | None = None,
               test_only: bool = True) -> PythonFrontController:
    front_type = _TestOnlyOwnerFront if test_only else PythonFrontController
    return front_type(puma_socket=socket, public_host=HOST, http_puma_child=child,
                      issue_status_database=database,
                      issue_status_owner_mode=True,
                      issue_status_owner_token=token,
                      limits=PROBE_LIMITS)


async def _owner_front(app: PythonFrontController,
                       deadline: float | None = None,
                       observed: list[tuple] | None = None,
                       spec: OwnerRequestSpec = OWNER_REQUEST) -> OwnerResult:
    scope = spec.scope()
    start: dict | None = None
    body = bytearray()
    events = 0
    request_events = 0

    async def receive() -> dict:
        nonlocal request_events
        if request_events:
            return {"type": "http.disconnect"}
        request_events += 1
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(event: dict) -> None:
        nonlocal start, events
        events += 1
        require(events <= MAX_ASGI_EVENTS, "owner-asgi-events")
        if event.get("type") == "http.response.start":
            require(start is None and not body, "owner-asgi-start")
            start = event
        elif event.get("type") == "http.response.body":
            chunk = event.get("body", b"")
            require(start is not None and isinstance(chunk, bytes), "owner-asgi-body")
            require(len(body) + len(chunk) <= MAX_RESPONSE_BYTES, "owner-body-limit")
            body.extend(chunk)
        else:
            raise ProbeError("owner-asgi-event")

    async with asyncio.timeout(_duration(deadline, TIMEOUT, "owner-front-deadline")):
        if observed is None:
            await app(scope, receive, send)
        else:
            transport = app._http_transport
            with mock.patch.object(app, "_http_transport", side_effect=lambda: (
                _ObservedUdsTransport(transport(), observed)
            )):
                await app(scope, receive, send)
    require(request_events == 1, "owner-asgi-request-count")
    require(start is not None, "owner-front-start")
    return OwnerResult(start["status"], bytes(body),
                       tuple(start.get("headers", ())),
                       app.issue_status_owned_responses)


def _owner_headers(token: bytes | None = None) -> dict[str, str]:
    headers = {"host": HOST, "accept-encoding": "identity",
               "x-forwarded-proto": "https", "x-forwarded-host": HOST,
               "x-forwarded-port": "443", "x-forwarded-for": "203.0.113.9"}
    if token is not None:
        headers[ISSUE_STATUS_JSON_PREFLIGHT_HEADER.decode()] = token.decode()
    return headers


async def owner_control(socket: Path, database: Path,
                        *, child: subprocess.Popen, deadline: float,
                        inject_wrong_token: bool = False) -> bytes:
    """Prove test-only promotion and production default deny on one Puma boot."""
    app = _owner_app(socket, database, WRONG_TOKEN if inject_wrong_token else TOKEN, child=child)
    async with _direct_client(socket) as direct:
        missing_route = await _request(direct, "PATCH", ROUTE, deadline=deadline,
                                       data={"subject": "No plugin route"})
        require(missing_route.status_code == 404, "plugin-free-route")
        # A bounded ordinary request warms Rails' anonymous and status caches.
        for _ in range(3):
            native = await _request(direct, "GET", OWNER_PATH, deadline=deadline,
                                    headers=_owner_headers())
        private = await _request(direct, "GET", OWNER_PATH, deadline=deadline,
                                 headers=_owner_headers(TOKEN))
    positive_observed: list[tuple] = []
    front = await _owner_front(app, deadline, positive_observed, OWNER_REQUEST)
    require_positive_owner_control(native, private, front)
    require(len(positive_observed) == 2 and all(
        item[0:2] == (OWNER_REQUEST.method, OWNER_PATH.encode()) and item[3]
        for item in positive_observed
    ), "test-only-private-send")

    production = _owner_app(socket, database, TOKEN, child=child, test_only=False)
    production_observed: list[tuple] = []
    ordinary = await _owner_front(production, deadline, production_observed, OWNER_REQUEST)
    require(ordinary.status == native.status_code == 200 and
            ordinary.body == native.content and ordinary.promotions == 0,
            "production-owner-disabled-native")
    ordinary_headers = dict((name.lower(), value) for name, value in ordinary.headers)
    require(all(
        ordinary_headers.get(name) == native.headers.get(name.decode(), "").encode()
        for name in (b"content-type", b"etag", b"cache-control")
        if name.decode() in native.headers
    ), "production-owner-disabled-headers")
    require(len(production_observed) == 1 and
            production_observed[0][0:2] == (OWNER_REQUEST.method, OWNER_PATH.encode()) and
            not production_observed[0][3] and
            not any(name.startswith(b"x-redmine-python-")
                    for name in production_observed[0][2]),
            "production-owner-disabled-one-unmarked")
    require(not any(name.lower().startswith(b"x-redmine-python-")
                    for name, _ in ordinary.headers), "production-owner-disabled-no-leak")

    wrong = _owner_app(socket, database, WRONG_TOKEN, child=child)
    wrong_front = await _owner_front(wrong, deadline)
    require(wrong_front.status == 200 and wrong_front.body == native.content and
            wrong_front.promotions == 0, "wrong-token-native-fallback")
    try:
        require_positive_owner_control(native, private, wrong_front)
    except ProbeError:
        pass
    else:
        raise ProbeError("wrong-token-positive-accepted")
    return native.content


async def loaded_control(socket: Path, database: Path, positive_native: bytes,
                         deadline: float, *, child: subprocess.Popen | None = None) -> None:
    app = _owner_app(socket, database, TOKEN, child=child)
    async with _direct_client(socket) as direct:
        native = await _request(direct, "GET", OWNER_PATH, deadline=deadline,
                                headers=_owner_headers())
        private = await _request(direct, "GET", OWNER_PATH, deadline=deadline,
                                 headers=_owner_headers(TOKEN))
        plugin_route = await _request(direct, "PATCH", ROUTE, deadline=deadline,
                                      data={"subject": "Anonymous denied"})
    front = await _owner_front(app, deadline)
    require_loaded_fallback(native, private, front)
    require(native.content == positive_native, "loaded-positive-native-difference")
    require(plugin_route.status_code in (302, 403), "loaded-plugin-route-missing")
    before = _database_state(database, deadline)
    hook_app, hook_front = _front_client(socket)
    async with hook_front:
        login = await _request(hook_front, "POST", "/login", deadline=deadline,
                               data={"username": "jsmith", "password": "jsmith"})
        require(login.status_code == 302, "loaded-hook-login")
        created = await _request(hook_front, "POST", "/issues", deadline=deadline,
                                 data={"project_id": "1", "issue[tracker_id]": "2",
                                       "issue[subject]": "Plugin hook contract",
                                       "issue[description]": "Final boot hook probe"})
    location = urlsplit(created.headers.get("location", ""))
    require(created.status_code == 302 and location.path.startswith("/issues/") and
            location.scheme in ("", "http", "https"), "loaded-hook-redirect")
    after = _database_state(database, deadline)
    require(after[0] == before[0] + 1 and after[1:3] == before[1:3] and
            after[3] == "Changed by plugin hook", "loaded-hook-write")
    require(hook_app.issue_status_owned_responses == 0, "loaded-hook-promotion")


async def production_status_control(probe: Probe, database: Path, socket: Path) -> None:
    child = probe.start_production(database, socket)
    app = PythonFrontController(puma_socket=socket, public_host=HOST,
                                http_puma_child=child, limits=PROBE_LIMITS)
    async with _direct_client(socket) as direct:
        native = await _request(direct, "GET", OWNER_PATH, deadline=probe.run_deadline,
                                headers=_owner_headers())
    observed: list[tuple] = []
    forwarded = await _owner_front(app, probe.run_deadline, observed)
    require(native.status_code == forwarded.status == 200, "production-status-code")
    require(native.content == forwarded.body == issue_status_json(database),
            "production-status-bytes")
    require(len(observed) == 1 and forwarded.promotions == 0 and
            not any(name.startswith(b"x-redmine-python-") for name in observed[0][2]),
            "production-status-ownership")
    probe.stop_puma(child, socket)


async def supervised_reference_control(front: PythonFrontController, socket: Path,
                                       deadline: float) -> None:
    # The standard fixtures contain an activity custom field. Rails must
    # render that response even when the supervisor offers private approval.
    cases = (
        ("roles_json", "/roles.json", ROLES_JSON_PREFLIGHT_HEADER, True),
        ("role_detail_json", "/roles/1.json", ROLE_DETAIL_JSON_PREFLIGHT_HEADER, True),
        ("roles_xml", "/roles.xml", ROLES_XML_PREFLIGHT_HEADER, True),
        ("role_detail_xml", "/roles/1.xml", ROLE_DETAIL_XML_PREFLIGHT_HEADER, True),
        ("trackers", "/trackers.json", TRACKER_JSON_PREFLIGHT_HEADER, True),
        ("issue_priorities", "/enumerations/issue_priorities.json",
         ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER, True),
        ("document_categories", "/enumerations/document_categories.json",
         DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER, True),
        ("time_entry_activities", "/enumerations/time_entry_activities.json",
         TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER, False),
        ("issue_status_xml", "/issue_statuses.xml", ISSUE_STATUS_XML_PREFLIGHT_HEADER, True),
        ("tracker_xml", "/trackers.xml", TRACKER_XML_PREFLIGHT_HEADER, True),
        ("issue_priorities_xml", "/enumerations/issue_priorities.xml",
         ISSUE_PRIORITIES_XML_PREFLIGHT_HEADER, True),
        ("document_categories_xml", "/enumerations/document_categories.xml",
         DOCUMENT_CATEGORIES_XML_PREFLIGHT_HEADER, True),
        ("time_entry_activities_xml", "/enumerations/time_entry_activities.xml",
         TIME_ENTRY_ACTIVITIES_XML_PREFLIGHT_HEADER, False),
    )
    async with _direct_client(socket) as direct:
        for name, path, marker, eligible in cases:
            native = await _request(direct, "GET", path, deadline=deadline, headers=_owner_headers())
            observed: list[tuple] = []
            response = await _owner_front(front, deadline, observed, OwnerRequestSpec(path=path))
            require(native.status_code == response.status == 200 and response.body == native.content,
                    f"reference-{name}-parity")
            require(len(observed) == (0 if eligible else 1) and all(
                item[:2] == ("GET", path.encode("ascii")) and
                [key for key in item[2] if key.startswith(b"x-redmine-python-")] == [marker]
                for item in observed
            ), f"reference-{name}-first-read")
            headers = httpx.Headers(response.headers)
            require(all(headers.get(key) == native.headers.get(key) for key in
                        ("etag", "content-type", "content-length", "cache-control")) and
                    not any(key.startswith("x-redmine-python-") for key in headers),
                    f"reference-{name}-headers")
            observed.clear()
            before = front.direct_responses
            repeated = await _owner_front(front, deadline, observed, OwnerRequestSpec(path=path))
            require(len(observed) == (0 if eligible else 1) and
                    front.direct_responses == before + int(eligible) and
                    repeated.status == 200 and repeated.body == native.content,
                    f"reference-{name}-direct")
            repeated_headers = httpx.Headers(repeated.headers)
            require(all(repeated_headers.get(key) == native.headers.get(key) for key in
                        ("etag", "content-type", "content-length", "cache-control", "x-frame-options",
                         "x-xss-protection", "x-content-type-options", "x-download-options",
                         "x-permitted-cross-domain-policies", "referrer-policy")) and
                    repeated_headers.get("x-request-id") != headers.get("x-request-id") and
                    not any(key.startswith("x-redmine-python-") for key in repeated_headers),
                    f"reference-{name}-direct-headers")
            observed.clear()
            cookie = OwnerRequestSpec(path=path, extra_headers=((b"cookie", b"fixture=1"),))
            ordinary = await _owner_front(front, deadline, observed, cookie)
            require(ordinary.status == 200 and ordinary.body == native.content and
                    len(observed) == 1 and not any(
                        key.startswith(b"x-redmine-python-") for key in observed[0][2]
                    ), f"reference-{name}-cookie")
            require(getattr(front, f"{name}_owned_responses") == 2 * int(eligible),
                    f"reference-{name}-count")
        for suffix in ("json", "xml"):
            for role_id, status in ((4, 200), (99999999, 404)):
                path = f"/roles/{role_id}.{suffix}"
                native = await _request(direct, "GET", path, deadline=deadline, headers=_owner_headers())
                observed = []
                reply = await _owner_front(front, deadline, observed, OwnerRequestSpec(path=path))
                require(reply.status == native.status_code == status and reply.body == native.content
                        and len(observed) == 1 and getattr(front, f"role_detail_{suffix}_owned_responses") == 2,
                        f"role-{suffix}-native-{status}")


def supervised_checker(compare, label):
    """Number fixture cases without logging credentials or response bodies."""
    case = 0

    async def check(path, headers=(), status=200, *, direct=True, method="GET"):
        nonlocal case
        case += 1
        spec = OwnerRequestSpec(path=path, method=method, extra_headers=headers)
        try:
            return await compare(spec, status, expected_direct=direct)
        except ProbeError as error:
            raise ProbeError(f"{label} case {case} {error}") from error

    return check


async def supervised_resource_control(compare, writer: sqlite3.Connection, key: str) -> None:
    """Verify the target project's lists and the owning project's detail permissions."""
    check = supervised_checker(compare, "resource")
    auth = ((b"x-redmine-api-key", key.encode()),)
    for path in (
        "/projects/1/versions.json", "/projects/subproject1/versions.xml?nometa=1",
        "/versions/1.json", "/versions/2.xml", "/projects/ecookbook/issue_categories.xml",
        "/projects/1/issue_categories.json?nometa=1", "/issue_categories/1.json", "/issue_categories/2.xml",
        "/projects/ecookbook/wiki/index.xml", "/projects/1/wiki/index.json", "/projects/1/wiki.json",
        "/projects/1/wiki.xml", "/projects/1/wiki/CookBook%20documentation.xml",
        "/projects/1/wiki/Another_page.json", "/projects/1/wiki/CookBook_documentation/2.xml",
        "/projects/1/wiki.json?version=2", f"/projects/1/wiki/{quote('Этика_менеджмента')}.json",
    ):
        await check(path)
    await check("/projects/1/versions.xml", ((b"x-redmine-nometa", b"1"),))
    await check("/projects/1/wiki/CookBook%20documentation.xml?include=attachments", direct=False)
    await check("/projects/1/wiki/Page_with_an_inline_image.json?include=attachments", direct=False)
    await check("/projects/1/wiki/Missing.xml", status=404, direct=False)
    await check("/versions/999999.json", status=404, direct=False)
    # Version 7 is shared with project 1 but belongs to private project 2.
    private = {}
    for path in ("/versions/7.xml", "/issue_categories/3.json", "/projects/2/wiki/index.json",
                 "/projects/onlinestore/wiki.xml"):
        await check(path, status=401, direct=False)
        response = await check(path, auth)
        conditional = auth + ((b"if-none-match", response["etag"].encode()),)
        private[path] = conditional
        await check(path, auth, method="HEAD")
        await check(path, conditional, 304)

    versions = "/projects/1/versions.json"
    category = "/issue_categories/1.xml"
    revision = "/projects/1/wiki/CookBook_documentation/2.json"
    shared = await check(versions)
    assigned = await check(category)
    history = await check(revision)
    permissions = writer.execute("SELECT permissions FROM roles WHERE id=5").fetchone()[0]
    require("- :view_wiki_edits" in permissions, "wiki-history-fixture")
    with writer:
        redirect = writer.execute(
            "INSERT INTO wiki_redirects(wiki_id,title,redirects_to,created_on,redirects_to_wiki_id) "
            "VALUES (1,'Moved_page','Another_page',CURRENT_TIMESTAMP,1)"
        ).lastrowid
    try:
        with writer:
            # Move the fixture text attachment to a page that has no thumbnail candidates.
            moved = writer.execute(
                "UPDATE attachments SET container_type='WikiPage', container_id=2 "
                "WHERE id=1 AND container_type='Issue' AND container_id=3"
            )
            require(moved.rowcount == 1, "wiki-attachment-fixture")
            writer.execute("UPDATE versions SET sharing='none' WHERE id=7")
            writer.execute("UPDATE issue_categories SET assigned_to_id=NULL WHERE id=1")
            writer.execute("UPDATE roles SET permissions=? WHERE id=5", (permissions.replace("- :view_wiki_edits", ""),))
            writer.execute("UPDATE tokens SET user_id=3 WHERE value=?", (key,))
        for path, previous in ((versions, shared), (category, assigned)):
            result = await check(path, ((b"if-none-match", previous["etag"].encode()),))
            require(previous["etag"] != result["etag"], "resource-visibility")
        await check(revision, ((b"if-none-match", history["etag"].encode()),), 401, direct=False)
        await check("/projects/1/wiki/CookBook_documentation.json")
        await check("/projects/1/wiki/Another_page.json?include=attachments")
        await check("/projects/1/wiki/Moved_page.json", status=302, direct=False)
        for path, headers in private.items():
            await check(path, headers, 403, direct=False)
    finally:
        with writer:
            writer.execute("UPDATE attachments SET container_type='Issue', container_id=3 WHERE id=1")
            writer.execute("DELETE FROM wiki_redirects WHERE id=?", (redirect,))
            writer.execute("UPDATE versions SET sharing='system' WHERE id=7")
            writer.execute("UPDATE issue_categories SET assigned_to_id=2 WHERE id=1")
            writer.execute("UPDATE roles SET permissions=? WHERE id=5", (permissions,))
            writer.execute("UPDATE tokens SET user_id=2 WHERE value=?", (key,))


async def supervised_time_control(compare, writer: sqlite3.Connection, key: str) -> None:
    """Compare catalog grants and time visibility before and after access changes."""
    check = supervised_checker(compare, "time")
    auth = ((b"x-redmine-api-key", key.encode()),)
    for path in (
        "/time_entries.json", "/time_entries.xml?limit=2&page=2", "/time_entries/1.json", "/time_entries/4.xml",
        "/projects/ecookbook/time_entries.json?subproject_id=!*", "/projects/1/time_entries.xml?sort=hours:desc",
        "/time_entries.json?spent_on=2007-03-23&hours=4:15", "/time_entries.xml?issue_id=1&nometa=1",
        "/queries.json", "/queries.xml?limit=2&page=2", "/queries.xml?type=TimeEntryQuery",
    ):
        await check(path, ((b"accept-language", b"ja,en;q=0.9"),))
    await check("/time_entries.json?limit=2", ((b"x-redmine-nometa", b"1"),))
    await check("/time_entries/999999.xml", status=404, direct=False)
    await check("/queries.json?limit=1&limit=2", direct=False)
    with writer:
        query_id = writer.execute(
            "INSERT INTO queries(type,name,user_id,visibility,filters,sort_criteria) "
            "VALUES ('TimeEntryQuery','Private hours',2,0,?,?)", ("--- {}\n", "---\n- - hours\n  - desc\n"),
        ).lastrowid
    try:
        catalog = "/queries.json?type=time_entry_queries"
        saved = f"/time_entries.xml?query_id={query_id}"
        before = await check(catalog, auth)
        ordered = await check(saved, auth)
        for suffix in ("&sort=", "&sort=+"):
            blank = await check(saved + suffix, auth)
            require(ordered["etag"] == blank["etag"], "time-saved-order")
        reversed_order = await check(saved + "&sort=hours:asc", auth)
        require(ordered["etag"] != reversed_order["etag"], "time-sort-override")
        for path in (saved, "/time_entries.json?user_id=me", "/time_entries/1.xml",
                     "/projects/1/time_entries.json?activity_id=9", "/queries.xml?type=ProjectQuery"):
            result = await check(path, auth)
            await check(path, auth, method="HEAD")
            await check(path, auth + ((b"if-none-match", result["etag"].encode()),), 304)

        # Keep the creator unchanged. Only the worker qualifies under the own-hours role.
        with writer:
            writer.execute("UPDATE roles SET time_entries_visibility='own' WHERE id=1")
        detail = "/time_entries/1.json"
        prior = await check(detail, auth)
        listing = "/projects/1/time_entries.xml?subproject_id=!*"
        page = await check(listing, auth)
        with writer:
            writer.execute("UPDATE time_entries SET user_id=3 WHERE id=1")
        await check(detail, auth + ((b"if-none-match", prior["etag"].encode()),), 403, direct=False)
        changed = await check(listing, auth + ((b"if-none-match", page["etag"].encode()),))
        require(changed["etag"] != page["etag"], "time-worker")
        with writer:
            writer.execute("UPDATE queries SET user_id=3 WHERE id=?", (query_id,))
        after = await check(catalog, auth + ((b"if-none-match", before["etag"].encode()),))
        require(before["etag"] != after["etag"], "time-catalog-grant")
        await check(saved, auth, 403, direct=False)
    finally:
        with writer:
            writer.execute("DELETE FROM queries WHERE id=?", (query_id,))
            writer.execute("UPDATE time_entries SET user_id=2 WHERE id=1")
            writer.execute("UPDATE roles SET time_entries_visibility='all' WHERE id=1")


async def supervised_issue_control(compare, writer: sqlite3.Connection, key: str) -> None:
    """Check real API responses and revoke visibility without changing the cached issue."""
    auth = ((b"x-redmine-api-key", key.encode()),)
    language = ((b"accept-language", b"ja,en;q=0.9"),)
    check = supervised_checker(compare, "issue")

    for path in (
        "/issues.json", "/issues.xml?limit=2&offset=1&nometa=1",
        "/projects/ecookbook/issues.json?status_id=*&subproject_id=!*",
        "/projects/1/issues.xml?limit=2&page=2&include=relations",
        "/issues.json?status_id=1%7C2&sort=priority:desc,subject",
        "/issues.xml?project_id=1&tracker_id=1", "/issues/1.json", "/issues/2.xml",
        "/issues/1.xml?include=children,journals,relations", "/issues/3.json?include=attachments",
        "/issues/3.xml?include=attachments,relations", "/relations/2.json", "/relations/2.xml",
    ):
        await check(path, language)
    await check("/issues.json?limit=2", ((b"x-redmine-nometa", b"1"),))
    await check("/issues/2.json?include=attachments", direct=False)
    await check("/issues.json?limit=1&limit=2", direct=False)
    await check("/issues/2/relations.xml", status=401, direct=False)
    await check("/issues/4.json", status=401, direct=False)
    await check("/issues/999999.xml", status=404, direct=False)

    for path in (
        "/issues.json?assigned_to_id=me", "/issues.xml?status_id=*&limit=3",
        "/projects/2/issues.json", "/projects/onlinestore/issues.xml",
        "/issues/4.json", "/issues/4.xml", "/issues/2/relations.json", "/issues/2/relations.xml",
        "/issues/1.json?include=journals,watchers,changesets,allowed_statuses",
    ):
        result = await check(path, auth)
        await check(path, auth, method="HEAD")
        await check(path, auth + ((b"if-none-match", result["etag"].encode()),), 304)

    notes = "/issues/1.json?include=journals"
    before = await check(notes)
    relation = await check("/relations/2.xml")
    try:
        with writer:
            writer.execute("UPDATE journals SET private_notes=1 WHERE id=2")
            writer.execute("UPDATE issues SET is_private=1 WHERE id=3")
        stale = ((b"if-none-match", before["etag"].encode()),)
        after = await check(notes, stale)
        require(after["etag"] != before["etag"], "journal-visibility")
        await check("/relations/2.xml", ((b"if-none-match", relation["etag"].encode()),), 401, direct=False)
        await check("/issues/2.json?include=relations")
        await check("/issues/3.xml", status=401, direct=False)
        await check("/issues/3.xml", auth)
        # User 3 can see this private issue only while assigned to it.
        with writer:
            writer.execute("UPDATE tokens SET user_id=3 WHERE value=?", (key,))
        current = await check("/issues/3.json", auth)
        with writer:
            writer.execute("UPDATE issues SET assigned_to_id=NULL WHERE id=3")
        await check("/issues/3.json", auth + ((b"if-none-match", current["etag"].encode()),), 403, direct=False)
        await check("/issues.xml?status_id=*&limit=5", auth)
    finally:
        with writer:
            writer.execute("UPDATE tokens SET user_id=2 WHERE value=?", (key,))
            writer.execute("UPDATE issues SET assigned_to_id=3, is_private=0 WHERE id=3")
            writer.execute("UPDATE journals SET private_notes=0 WHERE id=2")


async def supervised_http_control(front: PythonFrontController, socket: Path, database: Path, deadline: float) -> None:
    """Compare direct HTTP semantics against the unmarked production Rails peer."""
    browser = (
        (b"accept", b"text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"),
        (b"accept-language", b"ja,en;q=0.9"), (b"connection", b"keep-alive"),
        (b"sec-fetch-mode", b"navigate"), (b"upgrade-insecure-requests", b"1"),
    )
    observed: list[tuple] = []
    async with _direct_client(socket) as peer:
        peer.headers.clear()

        async def send_once(spec: OwnerRequestSpec, expected_direct: bool) -> OwnerResult:
            before = front.direct_responses
            observed.clear()
            actual = await _owner_front(front, deadline, observed, spec)
            require(front.direct_responses == before + int(expected_direct), "http-reference-counter")
            require(len(observed) == int(not expected_direct) and
                    not any(key.startswith(b"x-redmine-python-") for item in observed for key in item[2]),
                    "http-reference-upstream")
            if observed:
                require(observed[0][1] == spec.path.encode(), "fallback-target")
            return actual

        async def compare(spec: OwnerRequestSpec, status: int, *, expected_direct: bool) -> httpx.Headers:
            headers = _owner_headers()
            headers.pop("accept-encoding")
            headers.update({k.decode(): v.decode() for k, v in spec.scope()["headers"]})
            actual = await send_once(spec, expected_direct)
            result = httpx.Headers(actual.headers)
            async with peer.stream(spec.method, spec.path, headers=headers) as native:
                require(actual.status == native.status_code == status, "http-reference-status")
                for name in ("etag", "location", "content-type", "content-length", "content-encoding", "cache-control",
                             "x-frame-options", "x-content-type-options", "referrer-policy"):
                    require(result.get(name) == native.headers.get(name), f"http-reference-{spec.method}-{status}-{name}")
                content = bytearray()
                async for chunk in native.aiter_bytes():
                    require(len(content) + len(chunk) <= MAX_RESPONSE_BYTES, "http-reference-size")
                    content.extend(chunk)
                require(actual.body == content, "http-reference-body")
            return result

        for path in (OWNER_PATH, "/trackers.xml", "/roles.json", "/roles/1.xml"):
            initial = await compare(OwnerRequestSpec(path=path, accept_encoding=None), 200, expected_direct=True)
            tag = ((b"if-none-match", initial["etag"].encode()),)
            for method, extra, status in (("HEAD", (), 200), ("GET", tag, 304), ("HEAD", tag, 304),
                                           ("GET", ((b"if-none-match", b'W/"' + b"0" * 32 + b'"'),), 200)):
                spec = OwnerRequestSpec(method=method, path=path, accept_encoding=b"gzip, deflate, br, zstd",
                                        extra_headers=browser + extra)
                await compare(spec, status, expected_direct=True)
        await compare(OwnerRequestSpec(path="/enumerations/time_entry_activities.json", accept_encoding=None),
                      200, expected_direct=False)
        await compare(OwnerRequestSpec(accept_encoding=b"gzip", extra_headers=((b"cookie", b"fixture=1"),)),
                      200, expected_direct=False)

        for path in ("/projects.json", "/projects.xml", "/projects/1.json", "/projects/ecookbook.xml"):
            await compare(OwnerRequestSpec(path=path), 200, expected_direct=True)
        await compare(OwnerRequestSpec(path="/projects/2.json"), 401, expected_direct=False)

        includes = "trackers,issue_categories,time_entry_activities,enabled_modules,issue_custom_fields"
        for path in (
            "/projects.json?limit=2&page=2", "/projects.xml?offset=1&limit=2&sort=name:desc",
            "/projects.json?status=1%7C5&is_public=1", "/projects.xml?id=!1%7C3&nometa=1",
            "/projects.json?name=~cook", "/projects.xml?f[]=name&op[name]=~&v[name][]=cook",
            f"/projects/ecookbook.json?include={includes}", f"/projects.xml?include={includes}",
            "/projects/ecookbook/memberships.json?limit=1&page=2", "/projects/1/memberships.xml",
            "/memberships/1.json", "/memberships/1.xml",
        ):
            await compare(OwnerRequestSpec(path=path, extra_headers=browser), 200, expected_direct=True)
        for path in ("/projects.json?limit=1", "/projects/ecookbook/memberships.xml?offset=1"):
            await compare(OwnerRequestSpec(path=path, extra_headers=((b"x-redmine-nometa", b"1"),)),
                          200, expected_direct=True)
        for path in ("/projects.json?limit=1&limit=2", "/projects.xml?include=unknown",
                     "/projects/1/memberships.xml?sort=name"):
            await compare(OwnerRequestSpec(path=path), 200, expected_direct=False)
        await compare(OwnerRequestSpec(path="/memberships/3.json"), 401, expected_direct=False)
        await compare(OwnerRequestSpec(path="/memberships/999999.xml"), 404, expected_direct=False)

        # A cold key needs the native timestamp update. Subsequent requests
        # must authorize in Python, including requests for a private project.
        key = secrets.token_hex(20)
        auth = ((b"x-redmine-api-key", key.encode()),)
        private = "/projects/onlinestore.json"
        with closing(sqlite3.connect(database)) as writer:
            with writer:
                query_id = writer.execute(
                    "INSERT INTO queries(type,name,user_id,visibility,filters,sort_criteria) "
                    "VALUES ('ProjectQuery','Private directory',2,0,?,?)",
                    ("--- {}\n", "---\n- - name\n  - desc\n"),
                ).lastrowid
                writer.execute("INSERT INTO tokens(action,user_id,value,created_on) VALUES ('api',2,?,CURRENT_TIMESTAMP)",
                               (key,))
            try:
                cold = await send_once(OwnerRequestSpec(path=private, extra_headers=auth), expected_direct=False)
                require(cold.status == 200 and b"x-redmine-api-key" in observed[0][2], "project-cold-key")
                used = writer.execute("SELECT updated_on FROM tokens WHERE value=?", (key,)).fetchone()[0]
                require(used is not None, "project-key-usage")
                # Restrict the fixture project field to the member's role in project 1.
                with writer:
                    writer.execute("UPDATE custom_fields SET visible=0 WHERE id=3 AND type='ProjectCustomField'")
                    writer.execute("INSERT INTO custom_fields_roles(custom_field_id,role_id) VALUES (3,1)")
                public = "/projects/1.json"
                guest = await compare(OwnerRequestSpec(path=public), 200, expected_direct=True)
                member = await compare(OwnerRequestSpec(path=public, extra_headers=auth), 200, expected_direct=True)
                require(guest["etag"] != member["etag"], "project-field-grant")
                tag = httpx.Headers(cold.headers)["etag"].encode()
                cached = OwnerRequestSpec(path=private, extra_headers=auth + ((b"if-none-match", tag),))
                saved = f"/projects.json?query_id={query_id}&limit=2"
                default_order = await compare(OwnerRequestSpec(path=saved, extra_headers=auth),
                                              200, expected_direct=True)
                for suffix in ("&sort=", "&sort=+"):
                    blank = await compare(OwnerRequestSpec(path=saved + suffix, extra_headers=auth),
                                          200, expected_direct=True)
                    require(default_order["etag"] == blank["etag"], "project-saved-order")
                await compare(OwnerRequestSpec(path=saved + "&sort=name:asc", extra_headers=auth),
                              200, expected_direct=True)
                private_member = "/memberships/3.xml"
                private_list = "/projects/onlinestore/memberships.json?limit=1&page=2"
                for path in ("/projects.json", "/projects.xml", "/projects/2.xml", private,
                             "/roles/1.xml", "/issue_statuses.json", private_list, private_member,
                             "/projects/2/memberships.xml?nometa=1", "/memberships/3.json",
                             f"/projects.json?is_public=0&include={includes}",
                             f"/projects/2.xml?include={includes}"):
                    reply = await compare(OwnerRequestSpec(path=path, extra_headers=auth), 200, expected_direct=True)
                    conditional = auth + ((b"if-none-match", reply["etag"].encode()),)
                    await compare(OwnerRequestSpec(path=path, method="HEAD", extra_headers=auth),
                                  200, expected_direct=True)
                    await compare(OwnerRequestSpec(path=path, extra_headers=conditional), 304, expected_direct=True)
                previous = await compare(OwnerRequestSpec(path=private_member, extra_headers=auth),
                                         200, expected_direct=True)
                cached_member = OwnerRequestSpec(path=private_member, extra_headers=auth + (
                    (b"if-none-match", previous["etag"].encode()),
                ))
                require(writer.execute("SELECT updated_on FROM tokens WHERE value=?", (key,)).fetchone()[0] == used,
                        "project-key-reuse")
                await supervised_issue_control(compare, writer, key)
                await supervised_time_control(compare, writer, key)
                await supervised_resource_control(compare, writer, key)
                # Switch the disposable key to an active nonmember, then revoke it.
                with writer:
                    writer.execute("UPDATE tokens SET user_id=3 WHERE value=?", (key,))
                await compare(cached, 403, expected_direct=False)
                await compare(cached_member, 403, expected_direct=False)
                await compare(OwnerRequestSpec(path=saved, extra_headers=auth), 403, expected_direct=False)
                await compare(OwnerRequestSpec(path=private_list, extra_headers=auth), 403, expected_direct=False)
                await compare(OwnerRequestSpec(path="/projects.json", extra_headers=auth), 200, expected_direct=True)
            finally:
                with writer:
                    writer.execute("DELETE FROM queries WHERE id=?", (query_id,))
                    writer.execute("DELETE FROM tokens WHERE value=?", (key,))
                    writer.execute("DELETE FROM custom_fields_roles WHERE custom_field_id=3 AND role_id=1")
                    writer.execute("UPDATE custom_fields SET visible=1 WHERE id=3 AND type='ProjectCustomField'")
            await compare(cached, 401, expected_direct=False)
            await compare(cached_member, 401, expected_direct=False)


async def supervised_status_control(probe: Probe, database: Path, socket: Path) -> None:
    """Exercise the production supervisor with only fixture ownership simulated."""
    require(probe.production_pin is not None, "missing-production-pin")
    paths = probe._production_paths()
    pin = ReleasePin(probe.production_pin.sha256)
    with probe._log("puma-status") as output:
        def service():
            return supervised_issue_status_front(
                **paths, database=database, socket=socket, public_host=HOST,
                release_pin=pin, output=output, secret_key_base=secrets.token_hex(64),
                gemfile_sha256=hashlib.sha256((probe.source / "Gemfile").read_bytes()).hexdigest(),
                lock_sha256=hashlib.sha256(probe.lock_file.read_bytes()).hexdigest(),
                limits=PROBE_LIMITS, direct=True,
            )

        # A writable disposable tree must fail the actual protected check.
        try:
            with service():
                raise ProbeError("writable-production-admitted")
        except ValueError as error:
            require("protected paths" in str(error), "writable-production-refusal")

        with ExitStack() as stack:
            with mock.patch("python_puma_release._protected", new=lambda _info: None):
                front = stack.enter_context(service())
            child = front._http_puma_child
            probe.processes.append(child)
            probe.active_groups.add(child.pid)
            async with _direct_client(socket) as direct:
                native = await _request(direct, "GET", OWNER_PATH, deadline=probe.run_deadline,
                                        headers=_owner_headers())
            observed: list[tuple] = []
            promoted = await _owner_front(front, probe.run_deadline, observed)
            require(native.status_code == promoted.status == 200 and
                    promoted.body == native.content and promoted.promotions == 1,
                    "supervised-status-promotion")
            require(not observed and front.direct_responses == 1, "supervised-status-first-read")
            headers = httpx.Headers(promoted.headers)
            require(all(headers.get(name) == native.headers.get(name) for name in
                        ("etag", "content-type", "content-length", "cache-control")) and
                    not any(name.startswith("x-redmine-python-") for name in headers),
                    "supervised-status-headers")
            for spec in (OwnerRequestSpec(extra_headers=((b"cookie", b"fixture=1"),)),
                         OwnerRequestSpec(path="/issue_statuses.xml",
                                          extra_headers=((b"accept", b"application/json"),)),
                         OwnerRequestSpec(path="/trackers.xml",
                                          extra_headers=((b"accept", b"application/json"),))):
                observed.clear()
                ordinary = await _owner_front(front, probe.run_deadline, observed, spec)
                require(ordinary.status == 200 and ordinary.promotions == 1 and
                        len(observed) == 1 and not any(
                            name.startswith(b"x-redmine-python-") for name in observed[0][2]
                        ), "supervised-status-fallback")
            observed.clear()
            again = await _owner_front(front, probe.run_deadline, observed)
            require(not observed and again.promotions == 2 and again.body == native.content
                    and front.direct_responses == 2, "supervised-status-direct")
            await supervised_reference_control(front, socket, probe.run_deadline)
            require(front.direct_responses == 24, "supervised-direct-count")
            observed.clear()
            other = OwnerRequestSpec(extra_headers=((b"user-agent", b"other-client"),))
            alternate = await _owner_front(front, probe.run_deadline, observed, other)
            require(not observed and alternate.body == native.content and front.direct_responses == 25,
                    "supervised-new-client")
            # Compare a fresh database generation against an unmarked native response.
            with closing(sqlite3.connect(database)) as writer:
                original = writer.execute("SELECT name FROM issue_statuses WHERE id=1").fetchone()[0]
                try:
                    with writer:
                        writer.execute("UPDATE issue_statuses SET name=? WHERE id=1", ('進行中 & <open> "Ω"',))
                    async with _direct_client(socket) as direct:
                        updated = await _request(direct, "GET", OWNER_PATH, deadline=probe.run_deadline,
                                                 headers=_owner_headers())
                    refreshed = await _owner_front(front, probe.run_deadline, observed)
                    require(not observed and refreshed.body == updated.content != native.content
                            and front.direct_responses == 26, "supervised-generation-change")
                finally:
                    with writer:
                        writer.execute("UPDATE issue_statuses SET name=? WHERE id=1", (original,))
            # The existing supervised protocol still handles an unavailable direct read.
            with mock.patch.object(front._direct_reads, "read", return_value=None):
                fallback = await _owner_front(front, probe.run_deadline, observed)
            require(len(observed) == 2 and all(item[3] for item in observed) and fallback.body == native.content
                    and front.direct_responses == 26, "supervised-status-approvals")
            # A maintenance write without updated_on must override a stale Rails cache.
            with closing(sqlite3.connect(database)) as writer:
                try:
                    with writer:
                        writer.execute("UPDATE settings SET value='1' WHERE name='login_required'")
                    observed.clear()
                    denied = await _owner_front(front, probe.run_deadline, observed)
                    require(denied.status == 401 and not denied.body and
                            httpx.Headers(denied.headers).get("www-authenticate") == 'Basic realm="Redmine API"'
                            and denied.promotions == fallback.promotions and front.direct_responses == 26,
                            "supervised-login-required")
                    for method in ("HEAD", "GET"):
                        conditional = OwnerRequestSpec(
                            method=method, accept_encoding=None,
                            extra_headers=((b"if-none-match", headers["etag"].encode()),),
                        )
                        observed.clear()
                        reply = await _owner_front(front, probe.run_deadline, observed, conditional)
                        require(reply.status == 401 and not reply.body and len(observed) == 1
                                and not any(k.startswith(b"x-redmine-python-") for k in observed[0][2])
                                and front.direct_responses == 26, "supervised-conditional-denial")
                finally:
                    with writer:
                        writer.execute("UPDATE settings SET value='0' WHERE name='login_required'")
            await supervised_http_control(front, socket, database, probe.run_deadline)
        require(child.poll() is not None and not _group_alive(child.pid) and
                not socket.exists(), "supervised-status-cleanup")
        probe.active_groups.discard(child.pid)


async def run_probe(probe: Probe) -> None:
    direct_db, front_db = probe.prepare()
    sockets = probe.scratch / "sockets"
    sockets.mkdir(mode=0o700)
    direct_socket = sockets / "direct.sock"
    front_socket = sockets / "front.sock"
    direct_puma = probe.start_puma("puma-direct", direct_db, plugin=True,
                                   socket=direct_socket)
    front_puma = probe.start_puma("puma-front", front_db, plugin=True,
                                  socket=front_socket)
    await differential(direct_socket, front_socket, direct_db, front_db, probe.run_deadline)
    probe.stop_puma(front_puma, front_socket)
    probe.keep_wal(front_db)
    probe.verify_plugin_free_registration(front_db)
    plugin_free = probe.start_puma("puma-plugin-free", front_db, plugin=False,
                                    socket=front_socket)
    positive_native = await owner_control(front_socket, front_db, child=plugin_free,
                                          deadline=probe.run_deadline,
                                          inject_wrong_token=probe.inject_wrong_token)
    probe.stop_puma(plugin_free, front_socket)
    await production_status_control(probe, front_db, front_socket)
    await supervised_status_control(probe, front_db, front_socket)
    plugin_loaded = probe.start_puma("puma-plugin-loaded", front_db, plugin=True,
                                      socket=front_socket)
    stale = _owner_app(front_socket, front_db, TOKEN, child=plugin_free, test_only=False)
    refused = await _owner_front(stale, probe.run_deadline)
    require(refused.status == 502 and not refused.body and refused.promotions == 0,
            "stale-puma-listener")
    await loaded_control(front_socket, front_db, positive_native, probe.run_deadline,
                         child=plugin_loaded)
    probe.stop_puma(plugin_loaded, front_socket)
    probe.stop_puma(direct_puma, direct_socket)
    require(_mode_600(probe.worktree / "log/test.log"), "rails-log-mode")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path,
                        default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--lock-file", type=Path)
    parser.add_argument("--inject-wrong-token", action="store_true",
                        help="Failure injection for the test-only positive owner protocol")
    parser.add_argument("--cleanup-worker", choices=("mask", "remove"),
                        help=argparse.SUPPRESS)
    parser.add_argument("--wal-keeper", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--scratch", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--database", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.cleanup_worker is not None:
        return _cleanup_worker(args.cleanup_worker, args.scratch) if args.scratch else 2
    if args.wal_keeper:
        return _wal_worker(args.scratch, args.database) if args.scratch and args.database else 2
    probe: Probe | None = None
    stage = "passed"
    try:
        try:
            source = args.source.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ProbeError("source-unavailable") from exc
        require(source.is_dir() and os.access(source, os.R_OK | os.X_OK),
                "source-unavailable")
        lock_file = args.lock_file or source / "Gemfile.lock"
        try:
            lock_file = lock_file.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ProbeError("missing-lock-file") from exc
        require(lock_file.is_file(), "missing-lock-file")
        try:
            with lock_file.open("rb"):
                pass
        except OSError as exc:
            raise ProbeError("lock-file-unavailable") from exc
        os.environ["TZ"] = "UTC"
        if hasattr(time, "tzset"):
            time.tzset()
        probe = Probe(source, lock_file, inject_wrong_token=args.inject_wrong_token)
        asyncio.run(asyncio.wait_for(
            run_probe(probe), timeout=_duration(probe.run_deadline, PROBE_SECONDS,
                                                "whole-probe-deadline"),
        ))
    except (ProbeError, OSError, ValueError, sqlite3.Error, httpx.HTTPError,
            asyncio.TimeoutError, subprocess.SubprocessError) as exc:
        stage = exc.args[0] if isinstance(exc, ProbeError) else type(exc).__name__
    finally:
        if probe is not None:
            try:
                probe.cleanup()
            except Exception as exc:
                failed_stage = probe.cleanup_stage
                try:
                    probe.cleanup()
                except Exception:
                    pass
                if probe.residual_manifest is None:
                    try:
                        registered = probe._registered_worktree()
                    except Exception:
                        registered = None
                    try:
                        probe._write_residual(
                            ["cleanup-unexpected", "stage-" + failed_stage,
                             "exception-" + type(exc).__name__], registered,
                        )
                    except Exception:
                        pass
                stage = "cleanup"
    print(f"plugin-bridge: {stage}", file=sys.stderr if stage != "passed" else sys.stdout)
    return 0 if stage == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
