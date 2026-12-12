#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Fetch one fixed-host HTTPS branch into an operator mirror without remote writes."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shlex
import stat
import sys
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
HOSTS = {
    "github": "github.com",
    "gitlab": "gitlab.com",
    "bitbucket": "bitbucket.org",
    "azure_devops": "dev.azure.com",
}
PATH_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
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


def _valid_remote(provider: str, remote: str) -> str:
    """Accept only canonical, credential-free URLs on fixed public Git hosts."""
    host = HOSTS.get(provider)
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


def read_config(path: Path) -> tuple[Path, str, str, str]:
    """Load one trusted operator binding; no webhook field becomes a URL."""
    raw = _safe_owned_file(path, MAX_CONFIG_BYTES)
    if len(raw) > MAX_CONFIG_BYTES:
        raise SyncError("config_unavailable")
    payload = _json_object(raw, "config_unavailable")
    if (
        set(payload) != {"version", "mirror", "provider", "remote_url", "ref"}
        or type(payload["version"]) is not int or payload["version"] != 1
    ):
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
) -> bool:
    """Fetch a configured branch and advance only a safe local head."""
    if not isinstance(expected_sha, str) or not SHA.fullmatch(expected_sha):
        raise SyncError("commit_missing")
    mirror, provider, remote, ref = read_config(config_path)
    host = _valid_remote(provider, remote)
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
        _validate_mirror(mirror)
        _validate_local_git_config(mirror, git)
        try:
            current = current_head_locked(mirror, ref, git)
        except SyncError as exc:
            if exc.code != "ref_missing":
                raise
            require_empty_head_locked(mirror, ref, git)
            current = None
        if current == expected_sha:
            return False
        address = _public_ipv4(host)
        fetched_tip = _fetch_objects(mirror, remote, ref, host, address, credential)
        _require_expected_on_fetched_branch(mirror, expected_sha, fetched_tip, git)
        if credential is not None:
            try:
                fresh, _, _ = credentials.read_credential(credential.path, provider, remote, mirror)
            except credentials.CredentialError as exc:
                raise SyncError(str(exc)) from exc
            if fresh != credential:
                raise SyncError("credential_unavailable")
        if current is None:
            if fetched_tip != expected_sha:
                raise SyncError("head_mismatch")
            return bootstrap_head_locked(mirror, ref, expected_sha, git)
        return advance_head_locked(mirror, ref, expected_sha, git)


def main(*, private_bootstrap: bool = False) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--credential-config", type=Path)
    args = parser.parse_args()
    try:
        if args.credential_config is not None and not private_bootstrap:
            raise SyncError("helper_unavailable")
        updated = fetch_and_advance(args.config, args.expected_sha, credential_config=args.credential_config)
    except (OSError, SyncError) as exc:
        code = exc.code if isinstance(exc, SyncError) else "mirror_unavailable"
        print(f"Mirror fetch refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps({"updated": updated}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
