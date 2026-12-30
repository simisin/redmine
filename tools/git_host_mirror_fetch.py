#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Fetch one fixed-host HTTPS branch into an operator mirror without remote writes."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import shlex
import signal
import socket
import stat
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.git_host_mirror_update import (  # noqa: E402
    advance_head_locked,
    bootstrap_head_locked,
    current_head_locked,
    require_empty_head_locked,
)
from tools import git_host_mirror_credential_helper as credentials  # noqa: E402
from tools.git_host_sync_worker import (  # noqa: E402
    GIT,
    REF,
    SHA,
    LocalGit,
    SyncError,
    _absolute_unsymlinked,
    _json_object,
    mirror_import_lock,
    run_bounded,
)


MAX_CONFIG_BYTES = 8192
MAX_FETCH_FILE_BYTES = 128 * 1024 * 1024
MAX_FETCH_HEAD_BYTES = 4096
MAX_AUTO_FRAME_BYTES = 512
AUTO_FRAME_SECONDS = 2.0
AUTO_FETCH_INTERVAL = 5.0
HOSTS = {
    "github": "github.com",
    "gitlab": "gitlab.com",
    "bitbucket": "bitbucket.org",
    "azure_devops": "dev.azure.com",
}
PATH_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
AZURE_ORGANIZATION = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,47}[a-z0-9])?\Z")
GIT_VERSION = re.compile(rb"git version ([0-9]+)\.([0-9]+)(?:\.[0-9]+)?(?:\n|\Z)")
SAFE_LOCAL_CONFIG = {
    "core.repositoryformatversion": frozenset({"0"}),
    "core.filemode": frozenset({"true", "false"}),
    "core.bare": frozenset({"true"}),
    "core.logallrefupdates": frozenset({"true", "false"}),
}


def _safe_owned_file(path: Path, size_limit: int) -> bytes:
    """Read a single owner-only regular file without following a final symlink."""
    try:
        parent = _absolute_unsymlinked(path.parent)
        parent_stat = parent.stat()
        if (
            parent_stat.st_uid != os.geteuid()
            or parent_stat.st_mode & 0o077
            or not path.is_absolute()
            or ".." in path.parts
        ):
            raise SyncError("config_unavailable")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or (info.st_mode & 0o777) != 0o600
                or info.st_nlink != 1
                or not 0 < info.st_size <= size_limit
            ):
                raise SyncError("config_unavailable")
            return os.read(fd, size_limit + 1)
        finally:
            os.close(fd)
    except (OSError, RuntimeError, ValueError, SyncError) as exc:
        raise SyncError("config_unavailable") from exc


def _valid_gitlab_instance_host(host: str) -> bool:
    """Accept one canonical public-instance hostname before DNS resolution."""
    return (
        isinstance(host, str) and host.isascii() and 0 < len(host) <= 253
        and host not in HOSTS.values() and "." in host and host == host.lower()
        and not re.fullmatch(r"[0-9.]+", host)
        and all(DNS_LABEL.fullmatch(label) and not label.startswith("xn--")
                for label in host.split("."))
    )


def _valid_remote(provider: str, remote: str, *, instance_host: str | None = None) -> str:
    """Accept only canonical, credential-free URLs on a bound public Git host."""
    if instance_host is not None and (
        provider != "gitlab" or not _valid_gitlab_instance_host(instance_host)
    ):
        raise SyncError("remote_unsafe")
    host = instance_host if instance_host is not None else HOSTS.get(provider)
    if (
        not host or not isinstance(remote, str) or len(remote) > 512
        or not remote.isascii() or any(ord(character) < 33 or ord(character) > 126 for character in remote)
    ):
        raise SyncError("remote_unsafe")
    try:
        url = urlsplit(remote)
    except ValueError as exc:
        raise SyncError("remote_unsafe") from exc
    if (
        url.scheme != "https"
        or url.netloc != host
        or url.query
        or url.fragment
        or not url.path.startswith("/")
        or remote != f"https://{host}{url.path}"
    ):
        raise SyncError("remote_unsafe")

    parts = url.path[1:].split("/")
    if provider in {"github", "bitbucket"} and len(parts) != 2:
        raise SyncError("remote_unsafe")
    if provider == "gitlab" and not 2 <= len(parts) <= 8:
        raise SyncError("remote_unsafe")
    if provider == "azure_devops" and (len(parts) != 4 or parts[2] != "_git"):
        raise SyncError("remote_unsafe")
    if provider != "azure_devops":
        if not parts[-1].endswith(".git"):
            raise SyncError("remote_unsafe")
        parts[-1] = parts[-1][:-4]
    name_parts = parts if provider != "azure_devops" else [parts[0], parts[1], parts[3]]
    if not all(PATH_PART.fullmatch(part) and part not in {".", ".."} for part in name_parts):
        raise SyncError("remote_unsafe")
    if provider == "azure_devops" and not AZURE_ORGANIZATION.fullmatch(parts[0]):
        raise SyncError("remote_unsafe")
    return host


def read_config(path: Path, *, public_gitlab: bool = False) -> tuple[Path, str, str, str]:
    """Load one trusted operator binding; no webhook field becomes a URL."""
    raw = _safe_owned_file(path, MAX_CONFIG_BYTES)
    if len(raw) > MAX_CONFIG_BYTES:
        raise SyncError("config_unavailable")
    payload = _json_object(raw, "config_unavailable")
    keys = {"version", "mirror", "provider", "remote_url", "ref"}
    version = 2 if public_gitlab else 1
    if public_gitlab:
        keys.add("provider_instance")
    if set(payload) != keys or type(payload["version"]) is not int or payload["version"] != version:
        raise SyncError("config_unavailable")
    mirror = payload["mirror"]
    provider = payload["provider"]
    remote = payload["remote_url"]
    ref = payload["ref"]
    if (
        not isinstance(mirror, str) or len(mirror) > 4096
        or not isinstance(ref, str) or not REF.fullmatch(ref)
        or not isinstance(provider, str) or not isinstance(remote, str)
    ):
        raise SyncError("config_unavailable")
    if public_gitlab:
        if provider != "gitlab" or not isinstance(payload["provider_instance"], str):
            raise SyncError("config_unavailable")
        _valid_remote(provider, remote, instance_host=payload["provider_instance"])
    else:
        _valid_remote(provider, remote)
    try:
        return _absolute_unsymlinked(Path(mirror)), provider, remote, ref
    except SyncError as exc:
        raise SyncError("config_unavailable") from exc


def _validate_mirror(mirror: Path) -> None:
    """Reject unowned mirror paths and Git metadata that can redirect fetch."""
    try:
        info = mirror.lstat()
        if (
            os.geteuid() == 0
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o022
        ):
            raise SyncError("mirror_unavailable")
        for name, directory in (("HEAD", False), ("objects", True), ("refs", True), ("config", False)):
            entry = (mirror / name).lstat()
            if (
                (not stat.S_ISDIR(entry.st_mode) if directory else not stat.S_ISREG(entry.st_mode))
                or entry.st_uid != info.st_uid
                or entry.st_mode & 0o022
                or (name == "config" and entry.st_nlink != 1)
            ):
                raise SyncError("mirror_unavailable")
        packed = mirror / "packed-refs"
        if os.path.lexists(packed):
            entry = packed.lstat()
            if not stat.S_ISREG(entry.st_mode) or entry.st_uid != info.st_uid or entry.st_mode & 0o022:
                raise SyncError("mirror_unavailable")
    except OSError as exc:
        raise SyncError("mirror_unavailable") from exc


def _mirror_binding(mirror: Path) -> tuple[Path, int, int]:
    _validate_mirror(mirror)
    try:
        info = mirror.lstat()
    except OSError as exc:
        raise SyncError("mirror_unavailable") from exc
    return mirror, info.st_dev, info.st_ino


def _validate_local_git_config(mirror: Path, git: LocalGit) -> None:
    code, output = git._run(mirror, "config", "--local", "--null", "--list", "--no-includes", limit=4096)
    if code != 0:
        raise SyncError("mirror_unavailable")
    seen: set[str] = set()
    if not output.endswith("\0"):
        raise SyncError("mirror_unavailable")
    for entry in output.split("\0"):
        if not entry:
            continue
        name, separator, value = entry.partition("\n")
        if not separator or name in seen or value not in SAFE_LOCAL_CONFIG.get(name, ()):
            raise SyncError("mirror_unavailable")
        seen.add(name)
    if {"core.repositoryformatversion", "core.bare"} - seen:
        raise SyncError("mirror_unavailable")


def _fetch_environment() -> dict[str, str]:
    """Prevent inherited proxy, Git, credential, trace, and TLS overrides."""
    return {
        "PATH": "/usr/bin:/bin",
        "LC_ALL": "C",
        "HOME": os.devnull,
        "XDG_CONFIG_HOME": os.devnull,
        "CURL_HOME": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/usr/bin/false",
        "GIT_OPTIONAL_LOCKS": "0",
    }


def _require_git_version() -> None:
    code, output = run_bounded(
        [str(GIT), "--version"], timeout=5, output_limit=100,
        memory_limit=128 * 1024**2, failure_code="git_failed",
        env=_fetch_environment(),
    )
    match = GIT_VERSION.fullmatch(output) if code == 0 else None
    if not match or (int(match[1]), int(match[2])) < (2, 37):
        raise SyncError("git_version")


def _public_ipv4(host: str) -> str:
    """Reject any unsafe DNS answer and pin one public IPv4 for libcurl."""
    try:
        code, output = run_bounded(
            ["/usr/bin/getent", "ahostsv4", host], timeout=5, output_limit=4096,
            memory_limit=128 * 1024**2, failure_code="remote_unavailable",
            env=_fetch_environment(),
        )
        if code != 0:
            raise SyncError("remote_unavailable")
        lines = output.decode("ascii").splitlines()
        values = {ipaddress.IPv4Address(line.split()[0]) for line in lines if line.split()}
        if len(lines) != len([line for line in lines if line.split()]):
            raise SyncError("remote_unsafe")
    except (UnicodeDecodeError, ValueError, IndexError) as exc:
        raise SyncError("remote_unavailable") from exc
    if not values or len(values) > 64 or not all(value.is_global for value in values):
        raise SyncError("remote_unsafe")
    return str(sorted(values)[0])


def _public_instance_ipv4(host: str) -> str:
    """Inspect both address families before pinning one public IPv4."""
    program = (
        "import json,socket,sys\n"
        "rows=socket.getaddrinfo(sys.argv[1],443,socket.AF_UNSPEC,"
        "socket.SOCK_STREAM,socket.IPPROTO_TCP,0)\n"
        "print(json.dumps([[row[0],row[4][0]] for row in rows]))\n"
    )
    try:
        code, output = run_bounded(
            ["/usr/bin/python3", "-I", "-S", "-c", program, host],
            timeout=5, output_limit=8192, memory_limit=128 * 1024**2,
            failure_code="remote_unavailable", env=_fetch_environment(),
        )
        if code != 0:
            raise SyncError("remote_unavailable")
        if len(output) > 8192:
            raise SyncError("remote_unsafe")
        rows = json.loads(output)
        if not isinstance(rows, list) or not 0 < len(rows) <= 64:
            raise SyncError("remote_unsafe")
        addresses: list[ipaddress.IPv4Address] = []
        for row in rows:
            if not isinstance(row, list) or len(row) != 2 or type(row[0]) is not int or not isinstance(row[1], str):
                raise SyncError("remote_unsafe")
            family, literal = row
            if family not in {socket.AF_INET, socket.AF_INET6}:
                raise SyncError("remote_unsafe")
            address = ipaddress.ip_address(literal)
            if (address.version != (4 if family == socket.AF_INET else 6)
                    or not address.is_global or address.is_multicast or address.is_reserved):
                raise SyncError("remote_unsafe")
            if isinstance(address, ipaddress.IPv4Address):
                addresses.append(address)
        if not addresses:
            raise SyncError("remote_unsafe")
        return str(sorted(addresses)[0])
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        raise SyncError("remote_unavailable") from exc


def _clear_fetch_head(mirror: Path) -> None:
    """Remove only a safe, owned FETCH_HEAD, including a prior interrupted fetch."""
    path = mirror / "FETCH_HEAD"
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SyncError("mirror_unavailable") from exc
    if (
        not stat.S_ISREG(entry.st_mode)
        or entry.st_uid != os.geteuid()
        or entry.st_mode & 0o022
        or entry.st_nlink != 1
    ):
        raise SyncError("mirror_unavailable")
    try:
        path.unlink()
    except OSError as exc:
        raise SyncError("mirror_unavailable") from exc


def _read_fetch_head(mirror: Path) -> str:
    """Read exactly one freshly fetched branch tip without following links."""
    path = mirror / "FETCH_HEAD"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            entry = os.fstat(fd)
            if (
                not stat.S_ISREG(entry.st_mode)
                or entry.st_uid != os.geteuid()
                or entry.st_mode & 0o022
                or entry.st_nlink != 1
                or not 0 < entry.st_size <= MAX_FETCH_HEAD_BYTES
            ):
                raise SyncError("fetch_failed")
            raw = os.read(fd, MAX_FETCH_HEAD_BYTES + 1)
        finally:
            os.close(fd)
    except OSError as exc:
        raise SyncError("fetch_failed") from exc
    match = re.fullmatch(rb"([0-9a-f]{40})\t(?:not-for-merge)?\t[^\r\n]+\n", raw)
    if not match:
        raise SyncError("fetch_failed")
    return match.group(1).decode("ascii")


def _fetch_objects(
    mirror: Path, remote: str, ref: str, host: str, address: str,
    credential: credentials.CredentialSnapshot | None = None,
) -> str:
    _clear_fetch_head(mirror)
    environment = _fetch_environment()
    argv = [
        str(GIT), "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
        "-c", "core.hooksPath=/dev/null",
        "-c", "http.followRedirects=false", "-c", "http.proxy=",
        "-c", "http.sslVerify=true", "-c", "credential.helper=",
    ]
    if credential is not None:
        helper_path = Path(credentials.__file__).absolute()
        try:
            credentials.require_trusted_helper(helper_path)
        except credentials.CredentialError as exc:
            raise SyncError(str(exc)) from exc
        helper_command = shlex.quote(str(helper_path))
        if shlex.split(helper_command) != [str(helper_path)]:
            raise SyncError("helper_unavailable")
        helper_config = [
            "-c", f"credential.helper={helper_command}",
            "-c", "credential.useHttpPath=true",
            "-c", "http.extraHeader=",
            "-c", "http.cookieFile=",
            "-c", "http.saveCookies=false",
        ]
        argv.extend(helper_config)
        environment.update(credential.environment(mirror))
    argv.extend([
        "-c", "fetch.fsckObjects=true",
        "-c", f"http.curloptResolve={host}:443:{address}",
        f"--git-dir={mirror}", "fetch", "--quiet", "--no-tags",
        "--no-recurse-submodules", "--no-auto-maintenance", remote, ref,
    ])
    try:
        code, _ = run_bounded(
            argv, timeout=60, output_limit=64 * 1024,
            memory_limit=1024 * 1024**2, file_size_limit=MAX_FETCH_FILE_BYTES,
            failure_code="fetch_failed", env=environment,
        )
        if code != 0:
            raise SyncError("fetch_failed")
        return _read_fetch_head(mirror)
    finally:
        _clear_fetch_head(mirror)


def _require_expected_on_fetched_branch(
    mirror: Path, expected_sha: str, fetched_tip: str, git: LocalGit,
) -> None:
    for sha in (expected_sha, fetched_tip):
        code, output = git._run(
            mirror, "rev-parse", "--verify", "--end-of-options", f"{sha}^{{commit}}",
        )
        if code != 0 or output.strip() != sha:
            raise SyncError("commit_missing")
    if expected_sha != fetched_tip:
        code, _ = git._run(mirror, "merge-base", "--is-ancestor", expected_sha, fetched_tip)
        if code != 0:
            raise SyncError("not_ancestor" if code == 1 else "git_failed")


def fetch_and_advance(
    config_path: Path, expected_sha: str, *, credential_config: Path | None = None,
    existing_head_required: bool = False,
    expected_checkpoint: str | None = None,
    signed_delivery: bool = False,
    expected_mirror: tuple[Path, int, int] | None = None,
    expected_fetch_binding: tuple[Path, str, str, str] | None = None,
    public_gitlab: bool = False,
) -> bool:
    """Fetch a configured branch and advance only a safe local head."""
    if not isinstance(expected_sha, str) or not SHA.fullmatch(expected_sha):
        raise SyncError("commit_missing")
    if signed_delivery and expected_checkpoint is None:
        raise SyncError("request_invalid")
    if expected_checkpoint is not None and (
        not existing_head_required or not isinstance(expected_checkpoint, str)
        or not SHA.fullmatch(expected_checkpoint) or expected_checkpoint == expected_sha
        or "0" * 40 in (expected_checkpoint, expected_sha)
    ):
        raise SyncError("request_invalid")
    if public_gitlab and (
        credential_config is not None or existing_head_required
        or expected_mirror is not None or expected_fetch_binding is not None
    ):
        raise SyncError("config_unavailable")
    binding = read_config(config_path, public_gitlab=public_gitlab)
    if public_gitlab:
        expected_fetch_binding = binding
    if expected_fetch_binding is not None and binding != expected_fetch_binding:
        raise SyncError("config_unavailable")
    mirror, provider, remote, ref = binding
    if expected_mirror is not None and mirror != expected_mirror[0]:
        raise SyncError("mirror_unavailable")
    host = _valid_remote(
        provider, remote, instance_host=urlsplit(remote).netloc if public_gitlab else None,
    )
    credential = None
    if credential_config is not None:
        try:
            credentials.require_trusted_sources()
            credentials.require_trusted_helper(Path(credentials.__file__).absolute())
            credential, _, _ = credentials.read_credential(credential_config, provider, remote, mirror)
        except credentials.CredentialError as exc:
            raise SyncError(str(exc)) from exc
    _require_git_version()
    git = LocalGit()
    with mirror_import_lock(mirror):
        if expected_fetch_binding is not None and read_config(
            config_path, public_gitlab=public_gitlab,
        ) != expected_fetch_binding:
            raise SyncError("config_unavailable")
        mirror_identity = _mirror_binding(mirror)
        if expected_mirror is not None and mirror_identity != expected_mirror:
            raise SyncError("mirror_unavailable")
        _validate_local_git_config(mirror, git)
        try:
            current = current_head_locked(mirror, ref, git)
        except SyncError as exc:
            if exc.code != "ref_missing":
                raise
            if existing_head_required:
                raise
            require_empty_head_locked(mirror, ref, git)
            current = None
        if current == expected_sha:
            return False
        if expected_checkpoint is not None and current != expected_checkpoint:
            raise SyncError("head_mismatch")
        address = _public_instance_ipv4(host) if public_gitlab else _public_ipv4(host)
        fetched_tip = _fetch_objects(mirror, remote, ref, host, address, credential)
        if expected_checkpoint is not None and not signed_delivery and fetched_tip != expected_sha:
            raise SyncError("head_mismatch")
        _require_expected_on_fetched_branch(mirror, expected_sha, fetched_tip, git)
        if credential is not None:
            try:
                fresh, _, _ = credentials.read_credential(credential.path, provider, remote, mirror)
            except credentials.CredentialError as exc:
                raise SyncError(str(exc)) from exc
            if fresh != credential:
                raise SyncError("credential_unavailable")
        if public_gitlab and _mirror_binding(mirror) != mirror_identity:
            raise SyncError("mirror_unavailable")
        if expected_mirror is not None and _mirror_binding(mirror) != expected_mirror:
            raise SyncError("mirror_unavailable")
        if expected_fetch_binding is not None and read_config(
            config_path, public_gitlab=public_gitlab,
        ) != expected_fetch_binding:
            raise SyncError("config_unavailable")
        if current is None:
            if fetched_tip != expected_sha:
                raise SyncError("head_mismatch")
            return bootstrap_head_locked(mirror, ref, expected_sha, git)
        if expected_checkpoint is not None and current_head_locked(mirror, ref, git) != expected_checkpoint:
            raise SyncError("head_mismatch")
        return advance_head_locked(mirror, ref, expected_sha, git)


@dataclass(frozen=True)
class AutoServiceConfig:
    fetch_config: Path
    credential_config: Path
    mirror_binding: tuple[Path, int, int]
    socket_path: Path
    peer_uid: int
    socket_gid: int
    connection_id: int
    repository_id: int
    provider: str
    ref: str
    remote_url: str
    identity: str
    version: int = 1


def schedule_binding(config, remote: str, mirror: tuple[Path, int, int]) -> str:
    """Bind a scheduled request to its protocol, remote and local mirror without sending paths."""
    path, device, inode = mirror
    domain = "signed-delivery-v3" if config.version == 3 else "application-v2"
    fields = (domain, config.connection_id, config.repository_id, config.provider,
              config.ref, config.identity, remote, str(path), device, inode)
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode("ascii")).hexdigest()


# Existing application clients use the original helper name.
application_binding = schedule_binding


def read_auto_service_config(path: Path) -> AutoServiceConfig:
    """Pin one operator fetch service to a private binding and one app UID."""
    raw = _safe_owned_file(path, MAX_CONFIG_BYTES)
    payload = _json_object(raw, "config_unavailable")
    keys = {
        "version", "fetch_config", "credential_config", "mirror_path", "socket_path",
        "peer_uid", "socket_gid", "connection_id", "repository_id",
        "provider", "ref", "remote_url", "identity",
    }
    if set(payload) != keys or type(payload["version"]) is not int or payload["version"] not in (1, 2, 3):
        raise SyncError("config_unavailable")
    for key in ("peer_uid", "socket_gid", "connection_id", "repository_id"):
        value = payload[key]
        if type(value) is not int or not 0 < value <= 2**63 - 1:
            raise SyncError("config_unavailable")
    if payload["peer_uid"] == os.geteuid() or os.geteuid() == 0:
        raise SyncError("config_unavailable")
    for key in ("fetch_config", "credential_config", "socket_path"):
        value = payload[key]
        if not isinstance(value, str) or len(value) > 4096 or not value.startswith("/"):
            raise SyncError("config_unavailable")
    provider, ref, remote = payload["provider"], payload["ref"], payload["remote_url"]
    identity = payload["identity"]
    mirror_name = payload["mirror_path"]
    if (not isinstance(provider, str) or not isinstance(ref, str) or not REF.fullmatch(ref)
            or not isinstance(remote, str) or not isinstance(identity, str)
            or not isinstance(mirror_name, str) or len(mirror_name) > 4096
            or not re.fullmatch(r"[0-9a-f]{64}", identity)):
        raise SyncError("config_unavailable")
    _valid_remote(provider, remote)
    fetch_config = Path(payload["fetch_config"])
    credential_config = Path(payload["credential_config"])
    socket_path = Path(payload["socket_path"])
    for item in (fetch_config, credential_config):
        try:
            _safe_owned_file(item, MAX_CONFIG_BYTES)
        except SyncError as exc:
            raise SyncError("config_unavailable") from exc
    mirror, fetch_provider, fetch_remote, fetch_ref = read_config(fetch_config)
    if (str(mirror) != mirror_name or (fetch_provider, fetch_remote, fetch_ref) != (provider, remote, ref)):
        raise SyncError("config_unavailable")
    mirror_binding = _mirror_binding(mirror)
    if socket_path.name in {"", ".", ".."} or ".." in socket_path.parts:
        raise SyncError("config_unavailable")
    _socket_parent(socket_path, payload["socket_gid"])
    return AutoServiceConfig(
        fetch_config, credential_config, mirror_binding, socket_path, payload["peer_uid"],
        payload["socket_gid"], payload["connection_id"], payload["repository_id"],
        provider, ref, remote, identity, payload["version"],
    )


def _socket_parent(path: Path, expected_gid: int) -> None:
    parent = _absolute_unsymlinked(path.parent)
    info = parent.lstat()
    if (
        not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
        or info.st_gid != expected_gid or (info.st_mode & 0o777) not in {0o710, 0o750}
        or expected_gid not in {os.getegid(), *os.getgroups()}
    ):
        raise SyncError("socket_unavailable")
    for ancestor in parent.parents:
        details = ancestor.lstat()
        if details.st_mode & 0o022 or details.st_uid not in {0, os.geteuid()}:
            raise SyncError("socket_unavailable")


def _read_auto_frame(connection: socket.socket) -> dict[str, object]:
    deadline = time.monotonic() + AUTO_FRAME_SECONDS

    def exact(count: int) -> bytes:
        result = bytearray()
        while len(result) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SyncError("request_invalid")
            connection.settimeout(remaining)
            try:
                chunk = connection.recv(count - len(result))
            except (OSError, TimeoutError) as exc:
                raise SyncError("request_invalid") from exc
            if not chunk:
                raise SyncError("request_invalid")
            result.extend(chunk)
        return bytes(result)

    size = struct.unpack("!I", exact(4))[0]
    if not 0 < size <= MAX_AUTO_FRAME_BYTES:
        raise SyncError("request_invalid")
    payload = exact(size)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SyncError("request_invalid")
    connection.settimeout(remaining)
    try:
        if connection.recv(1) != b"":
            raise SyncError("request_invalid")
    except (OSError, TimeoutError) as exc:
        raise SyncError("request_invalid") from exc
    return _json_object(payload, "request_invalid")


def _auto_options(request: dict, config: AutoServiceConfig) -> dict:
    if (type(request.get("version")) is not int or request["version"] != config.version
            or not isinstance(request.get("after"), str) or not SHA.fullmatch(request["after"])):
        raise SyncError("request_invalid")
    if config.version in (2, 3):
        key = "delivery_id" if config.version == 3 else "application_id"
        if (set(request) != {"version", key, "binding_sha256", "checkpoint_sha", "after"}
                or type(request[key]) is not int or not 0 < request[key] <= 2**63 - 1
                or request["binding_sha256"] != schedule_binding(config, config.remote_url, config.mirror_binding)
                or not isinstance(request["checkpoint_sha"], str) or not SHA.fullmatch(request["checkpoint_sha"])
                or request["after"] == request["checkpoint_sha"]
                or "0" * 40 in (request["checkpoint_sha"], request["after"])):
            raise SyncError("request_invalid")
        if config.version == 3:
            return {"expected_checkpoint": request["checkpoint_sha"], "signed_delivery": True}
        return {"expected_checkpoint": request["checkpoint_sha"]}
    if (set(request) != {"version", "connection_id", "repository_id", "delivery_id",
                         "provider", "ref", "after", "identity"}
            or type(request["delivery_id"]) is not int or not 0 < request["delivery_id"] <= 2**63 - 1
            or type(request["connection_id"]) is not int or type(request["repository_id"]) is not int
            or request["connection_id"] != config.connection_id or request["repository_id"] != config.repository_id
            or request["provider"] != config.provider or request["ref"] != config.ref
            or request["identity"] != config.identity):
        raise SyncError("request_invalid")
    return {}


def handle_auto_connection(
    connection: socket.socket, config: AutoServiceConfig,
    *, fetcher=fetch_and_advance,
) -> dict[str, object]:
    """Accept one authenticated, EOF-terminated target and one fixed fetch."""
    try:
        peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        _, peer_uid, _ = struct.unpack("3i", peer)
        if peer_uid != config.peer_uid:
            raise SyncError("peer_invalid")
        request = _read_auto_frame(connection)
        options = _auto_options(request, config)
        if read_config(config.fetch_config) != (
            config.mirror_binding[0], config.provider, config.remote_url, config.ref
        ) or _mirror_binding(config.mirror_binding[0]) != config.mirror_binding:
            raise SyncError("config_unavailable")
        updated = fetcher(
            config.fetch_config, request["after"],
            credential_config=config.credential_config, existing_head_required=True,
            expected_mirror=config.mirror_binding,
            expected_fetch_binding=(
                config.mirror_binding[0], config.provider, config.remote_url, config.ref,
            ),
            **options,
        )
        return {"status": "ready", "updated": updated}
    except (OSError, ValueError, SyncError) as exc:
        code = exc.code if isinstance(exc, SyncError) else "request_invalid"
        return {"status": "refused", "code": code}


def serve_auto(config_path: Path) -> None:
    """Serve bounded fixed-binding fetches under the operator UID."""
    def terminate(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    config = read_auto_service_config(config_path)
    signal.signal(signal.SIGTERM, terminate)
    path = config.socket_path
    if os.path.lexists(path):
        raise SyncError("socket_unavailable")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    identity: tuple[int, int] | None = None
    try:
        old_umask = os.umask(0o117)
        try:
            listener.bind(str(path))
        finally:
            os.umask(old_umask)
        created = path.lstat()
        identity = created.st_dev, created.st_ino
        os.chown(path, -1, config.socket_gid)
        os.chmod(path, 0o660)
        details = path.lstat()
        if (not stat.S_ISSOCK(details.st_mode) or details.st_uid != os.geteuid()
                or details.st_gid != config.socket_gid or (details.st_mode & 0o777) != 0o660
                or (details.st_dev, details.st_ino) != identity):
            raise SyncError("socket_unavailable")
        listener.listen(1)
        last_fetch = 0.0
        while True:
            connection, _ = listener.accept()
            with connection:
                if time.monotonic() - last_fetch < AUTO_FETCH_INTERVAL:
                    result = {"status": "refused", "code": "rate_limited"}
                else:
                    last_fetch = time.monotonic()
                    result = handle_auto_connection(connection, config)
                raw = json.dumps(result, separators=(",", ":"), ensure_ascii=True).encode("ascii")
                try:
                    connection.sendall(struct.pack("!I", len(raw)) + raw)
                except OSError:
                    pass
    finally:
        listener.close()
        if identity is not None:
            try:
                details = path.lstat()
                if (details.st_dev, details.st_ino) == identity:
                    path.unlink()
            except OSError:
                pass


def main(*, private_bootstrap: bool = False) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--expected-sha")
    parser.add_argument("--credential-config", type=Path)
    parser.add_argument("--serve-config", type=Path)
    parser.add_argument("--public-gitlab", action="store_true")
    args = parser.parse_args()
    try:
        if args.public_gitlab and (private_bootstrap or args.credential_config is not None or args.serve_config is not None):
            raise SyncError("config_unavailable")
        if args.serve_config is not None:
            if not private_bootstrap or any(value is not None for value in (
                args.config, args.expected_sha, args.credential_config,
            )):
                raise SyncError("config_unavailable")
            serve_auto(args.serve_config)
            return 0
        if args.config is None or args.expected_sha is None:
            raise SyncError("config_unavailable")
        if args.credential_config is not None and not private_bootstrap:
            raise SyncError("helper_unavailable")
        updated = fetch_and_advance(
            args.config, args.expected_sha, credential_config=args.credential_config,
            public_gitlab=args.public_gitlab,
        )
    except (OSError, SyncError) as exc:
        code = exc.code if isinstance(exc, SyncError) else "mirror_unavailable"
        print(f"Mirror fetch refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps({"updated": updated}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
