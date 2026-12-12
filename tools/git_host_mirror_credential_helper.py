#!/usr/bin/env -S /usr/bin/python3 -I -S
# SPDX-License-Identifier: GPL-2.0-or-later
"""Supply one repository-bound HTTPS Git credential from an operator-only file."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

MAX_CONFIG_BYTES = 8192
MAX_CONTEXT_BYTES = 4096
MAX_TOKEN_BYTES = 2048
HOSTS = {
    "github": "github.com",
    "gitlab": "gitlab.com",
    "bitbucket": "bitbucket.org",
    "azure_devops": "dev.azure.com",
}
USERNAME = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
ENV_PREFIX = "REDMINE_GIT_FETCH_CREDENTIAL_"
EXPECTED_ENV = frozenset({
    "PATH", "DIGEST", "DEV", "INO", "UID", "MODE", "SIZE", "PROVIDER", "REMOTE", "MIRROR",
})


class CredentialError(Exception):
    """A private credential refusal with no path or token in the message."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise CredentialError("credential_unavailable")
        result[key] = value
    return result


def _json_object(raw: bytes) -> dict[str, object]:
    try:
        result = json.loads(raw, object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, ValueError) as exc:
        raise CredentialError("credential_unavailable") from exc
    if not isinstance(result, dict):
        raise CredentialError("credential_unavailable")
    return result


def _absolute_unsymlinked(path: Path) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise CredentialError("credential_unavailable")
    for component in (path, *path.parents):
        try:
            if stat.S_ISLNK(component.lstat().st_mode):
                raise CredentialError("credential_unavailable")
        except OSError as exc:
            raise CredentialError("credential_unavailable") from exc


@dataclass(frozen=True)
class CredentialSnapshot:
    path: Path
    digest: str
    dev: int
    ino: int
    uid: int
    mode: int
    size: int
    provider: str
    remote: str

    def environment(self, mirror: Path) -> dict[str, str]:
        return {
            f"{ENV_PREFIX}PATH": str(self.path),
            f"{ENV_PREFIX}DIGEST": self.digest,
            f"{ENV_PREFIX}DEV": str(self.dev),
            f"{ENV_PREFIX}INO": str(self.ino),
            f"{ENV_PREFIX}UID": str(self.uid),
            f"{ENV_PREFIX}MODE": str(self.mode),
            f"{ENV_PREFIX}SIZE": str(self.size),
            f"{ENV_PREFIX}PROVIDER": self.provider,
            f"{ENV_PREFIX}REMOTE": self.remote,
            f"{ENV_PREFIX}MIRROR": str(mirror),
        }


def _trusted_root_path(path: Path, *, regular: bool = False) -> None:
    """Require a root-owned, non-writable code or interpreter path."""
    if not path.is_absolute() or ".." in path.parts:
        raise CredentialError("helper_unavailable")
    for component in reversed((path, *path.parents)):
        try:
            info = component.lstat()
        except OSError as exc:
            raise CredentialError("helper_unavailable") from exc
        allowed_type = stat.S_ISREG(info.st_mode) if component == path and regular else stat.S_ISDIR(info.st_mode)
        if info.st_uid != 0 or info.st_mode & 0o022 or not allowed_type:
            raise CredentialError("helper_unavailable")
        if component == path and regular and info.st_nlink != 1:
            raise CredentialError("helper_unavailable")


def require_trusted_helper(path: Path) -> None:
    """Do not run operator-controlled Python as Git's credential helper."""
    _trusted_root_path(path, regular=True)
    _trusted_root_path(Path("/usr/bin/env"), regular=True)
    interpreter = Path("/usr/bin/python3")
    try:
        target = interpreter.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise CredentialError("helper_unavailable") from exc
    if target == interpreter or interpreter.parent != target.parent:
        raise CredentialError("helper_unavailable")
    link = interpreter.lstat()
    if (
        (not stat.S_ISLNK(link.st_mode) and not stat.S_ISREG(link.st_mode))
        or link.st_uid != 0
        or (stat.S_ISREG(link.st_mode) and link.st_mode & 0o022)
    ):
        raise CredentialError("helper_unavailable")
    _trusted_root_path(target, regular=True)


def require_isolated_runtime() -> None:
    if (
        sys.flags.isolated != 1 or sys.flags.no_site != 1
        or sys.flags.ignore_environment != 1
    ):
        raise CredentialError("helper_unavailable")
    for entry in sys.path:
        path = Path(entry)
        if not entry or not path.is_absolute() or ".." in path.parts:
            raise CredentialError("helper_unavailable")
        if path.exists():
            _trusted_root_path(path, regular=path.is_file())
        else:
            _trusted_root_path(path.parent)


def require_trusted_sources() -> None:
    tools = Path(__file__).absolute().parent
    for name in (
        "git_host_mirror_fetch.py", "git_host_mirror_update.py",
        "git_host_sync_worker.py", "git_host_mirror_credential_helper.py",
    ):
        _trusted_root_path(tools / name, regular=True)


def _outside_git(path: Path, mirror: Path) -> None:
    source_root = Path(__file__).resolve().parents[1]
    if path == source_root or source_root in path.parents or path == mirror or mirror in path.parents:
        raise CredentialError("credential_unavailable")
    for ancestor in path.parents:
        if os.path.lexists(ancestor / ".git") or (
            os.path.lexists(ancestor / "HEAD")
            and os.path.lexists(ancestor / "objects")
            and os.path.lexists(ancestor / "refs")
        ):
            raise CredentialError("credential_unavailable")


def read_credential(path: Path, provider: str, remote: str, mirror: Path) -> tuple[CredentialSnapshot, str, str]:
    """Read a single credential with exact ownership, location, and binding."""
    try:
        if os.geteuid() == 0 or not path.is_absolute() or ".." in path.parts:
            raise CredentialError("credential_unavailable")
        _absolute_unsymlinked(path.parent)
        _outside_git(path, mirror)
        parent = path.parent.stat()
        if parent.st_uid != os.geteuid() or parent.st_mode & 0o777 != 0o700:
            raise CredentialError("credential_unavailable")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o777 != 0o600 or info.st_nlink != 1
                or not 0 < info.st_size <= MAX_CONFIG_BYTES
            ):
                raise CredentialError("credential_unavailable")
            raw = os.read(fd, MAX_CONFIG_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) != info.st_size:
            raise CredentialError("credential_unavailable")
        payload = _json_object(raw)
        if (
            set(payload) != {"version", "provider", "remote_url", "username", "token"}
            or type(payload["version"]) is not int or payload["version"] != 1
            or not isinstance(payload["provider"], str) or payload["provider"] not in HOSTS
            or not isinstance(payload["remote_url"], str)
            or not isinstance(payload["username"], str)
            or not isinstance(payload["token"], str)
            or payload["provider"] != provider or payload["remote_url"] != remote
            or not USERNAME.fullmatch(payload["username"])
            or not 0 < len(payload["token"]) <= MAX_TOKEN_BYTES
            or not payload["token"].isascii()
            or any(ord(char) < 33 or ord(char) > 126 for char in payload["token"])
        ):
            raise CredentialError("credential_unavailable")
        parsed = urlsplit(remote)
        if parsed.scheme != "https" or parsed.netloc != HOSTS[provider] or parsed.query or parsed.fragment:
            raise CredentialError("credential_unavailable")
        snapshot = CredentialSnapshot(
            path, hashlib.sha256(raw).hexdigest(), info.st_dev, info.st_ino,
            info.st_uid, info.st_mode, info.st_size, provider, remote,
        )
        return snapshot, payload["username"], payload["token"]
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, CredentialError) as exc:
        raise CredentialError("credential_unavailable") from exc


def _expected_environment() -> tuple[Path, str, str, Path, tuple[str, ...]]:
    values = {key.removeprefix(ENV_PREFIX): value for key, value in os.environ.items() if key.startswith(ENV_PREFIX)}
    if set(values) != EXPECTED_ENV or not DIGEST.fullmatch(values["DIGEST"]):
        raise CredentialError("credential_unavailable")
    identity = tuple(values[key] for key in ("DIGEST", "DEV", "INO", "UID", "MODE", "SIZE"))
    if any(not re.fullmatch(r"[0-9]{1,20}", value) for value in identity[1:]):
        raise CredentialError("credential_unavailable")
    return Path(values["PATH"]), values["PROVIDER"], values["REMOTE"], Path(values["MIRROR"]), identity


def _context(raw: bytes) -> dict[str, str]:
    if len(raw) > MAX_CONTEXT_BYTES or b"\x00" in raw or b"\r" in raw:
        raise CredentialError("credential_unavailable")
    try:
        lines = raw.decode("ascii").split("\n")
    except UnicodeDecodeError as exc:
        raise CredentialError("credential_unavailable") from exc
    result: dict[str, str] = {}
    auth_headers = 0
    capabilities: set[str] = set()
    for position, line in enumerate(lines):
        if not line:
            if any(lines[position + 1:]):
                raise CredentialError("credential_unavailable")
            break
        key, sep, value = line.partition("=")
        if key == "capability[]" and sep:
            if value not in {"authtype", "state"} or value in capabilities:
                raise CredentialError("credential_unavailable")
            capabilities.add(value)
            continue
        if key == "wwwauth[]" and sep:
            auth_headers += 1
            if auth_headers > 8:
                raise CredentialError("credential_unavailable")
            continue
        if not sep or key in result or key not in {"protocol", "host", "path", "username"}:
            raise CredentialError("credential_unavailable")
        result[key] = value
    return result


def serve(operation: str, raw: bytes) -> bytes:
    if operation != "get":
        return b""
    require_isolated_runtime()
    require_trusted_helper(Path(__file__))
    path, provider, remote, mirror, identity = _expected_environment()
    snapshot, username, token = read_credential(path, provider, remote, mirror)
    if identity != (
        snapshot.digest, str(snapshot.dev), str(snapshot.ino), str(snapshot.uid),
        str(snapshot.mode), str(snapshot.size),
    ):
            raise CredentialError("credential_unavailable")
    context = _context(raw)
    parsed = urlsplit(remote)
    if (
        context.get("protocol") != "https" or context.get("host") != parsed.netloc
        or context.get("path") != parsed.path.lstrip("/")
        or ("username" in context and context["username"] != username)
    ):
        raise CredentialError("credential_unavailable")
    return f"username={username}\npassword={token}\n\n".encode("ascii")


def main() -> int:
    operation = sys.argv[1] if len(sys.argv) == 2 else ""
    if operation != "get":
        return 0
    try:
        raw = sys.stdin.buffer.read(MAX_CONTEXT_BYTES + 1)
        output = serve(operation, raw)
    except (OSError, CredentialError):
        output = b"quit=true\n\n"
    sys.stdout.buffer.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
