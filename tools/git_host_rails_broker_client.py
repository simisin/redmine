#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Call a fixed Rails bridge through a token-inaccessible local broker."""

from __future__ import annotations

import json
import os
import socket
import stat
import struct
from dataclasses import dataclass
from pathlib import Path


POLICY_PATH = Path("/etc/redmine/git-host-rails-broker/policy.json")
SOCKET_PATH = Path("/run/redmine-git-host-rails-broker/bridge.sock")
MAX_REQUEST = 32 * 1024
MAX_RESPONSE = 128 * 1024


class BrokerError(Exception):
    def __init__(self, code: str = "bridge_failed") -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Policy:
    fetch_uid: int
    broker_uid: int
    ipc_gid: int


def _check_source() -> None:
    """Keep the credentialed Python caller on an immutable installation."""
    source = Path(__file__)
    try:
        installed = (source, *source.parents, *source.parent.glob("git_host_*.py"),
                     *source.parent.glob("git_host_*.rb"))
        for item in installed:
            info = item.lstat()
            if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
                raise BrokerError()
    except OSError as exc:
        raise BrokerError() from exc


def _pairs(values: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in values:
        if key in result:
            raise BrokerError()
        result[key] = value
    return result


def load_policy(path: Path = POLICY_PATH) -> Policy:
    """Read a root-pinned, public policy without trusting a writable path."""
    try:
        if not path.is_absolute() or ".." in path.parts or path.parent.resolve(strict=True) != path.parent:
            raise BrokerError()
        for ancestor in (path.parents if path == POLICY_PATH else (path.parent,)):
            parent = ancestor.lstat()
            if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
                raise BrokerError()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                    or info.st_mode & 0o777 != 0o644 or not 0 < info.st_size <= 1024):
                raise BrokerError()
            raw = os.read(fd, 1025)
        finally:
            os.close(fd)
        data = json.loads(raw.decode("ascii"), object_pairs_hook=_pairs)
        if (not isinstance(data, dict) or set(data) != {"version", "fetch_uid", "broker_uid", "ipc_gid"}
                or type(data["version"]) is not int or data["version"] != 1):
            raise BrokerError()
        ids = (data["fetch_uid"], data["broker_uid"], data["ipc_gid"])
        if any(type(value) is not int or not 0 < value < 2**31 for value in ids) or ids[0] == ids[1]:
            raise BrokerError()
        return Policy(*ids)
    except (OSError, ValueError, UnicodeError, TypeError, RecursionError) as exc:
        raise BrokerError() from exc


def _check_socket_path(path: Path, policy: Policy) -> tuple[int, int]:
    try:
        if path != SOCKET_PATH or path.parent.resolve(strict=True) != path.parent:
            raise BrokerError()
        parent = path.parent.lstat()
        item = path.lstat()
        if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0
                or parent.st_gid != policy.ipc_gid or parent.st_mode & 0o777 != 0o750
                or not stat.S_ISSOCK(item.st_mode) or item.st_uid != 0
                or item.st_gid != policy.ipc_gid or item.st_mode & 0o777 != 0o660):
            raise BrokerError()
        return item.st_dev, item.st_ino
    except OSError as exc:
        raise BrokerError() from exc


def _recv_line(connection: socket.socket, limit: int, *, expected_uid: int | None = None) -> bytes:
    data = bytearray()
    while True:
        if expected_uid is None:
            chunk = connection.recv(min(4096, limit + 1 - len(data)))
        else:
            chunk, controls, _flags, _address = connection.recvmsg(
                min(4096, limit + 1 - len(data)), socket.CMSG_SPACE(12)
            )
            identities = [struct.unpack("3i", value) for level, kind, value in controls
                          if level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS
                          and len(value) == 12]
            if len(identities) != 1 or identities[0][1] != expected_uid:
                raise BrokerError()
        if not chunk:
            raise BrokerError()
        data.extend(chunk)
        if len(data) > limit:
            raise BrokerError()
        if b"\n" in data:
            if data.count(b"\n") != 1 or not data.endswith(b"\n"):
                raise BrokerError()
            return bytes(data[:-1])


def call(script: str, arguments: list[str], *, timeout: float = 60,
         output_limit: int = 8192, policy: Policy | None = None) -> dict[str, object]:
    """Send one typed request; the worker never starts Rails itself."""
    active = policy if policy is not None else load_policy()
    if policy is None:
        _check_source()
    if (os.geteuid() != active.fetch_uid or type(timeout) not in (int, float)
            or not 0 < timeout <= 60 or type(output_limit) is not int
            or not 0 < output_limit <= MAX_RESPONSE or not isinstance(script, str)
            or not isinstance(arguments, list) or not all(isinstance(item, str) for item in arguments)):
        raise BrokerError()
    request = json.dumps({"script": script, "argv": arguments, "timeout": timeout,
                          "output_limit": output_limit}, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
    if len(request) > MAX_REQUEST:
        raise BrokerError()
    socket_identity = _check_socket_path(SOCKET_PATH, active)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout + 5)
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            connection.connect(str(SOCKET_PATH))
            if _check_socket_path(SOCKET_PATH, active) != socket_identity:
                raise BrokerError()
            connection.sendall(request)
            payload = _recv_line(connection, MAX_RESPONSE, expected_uid=active.broker_uid)
        response = json.loads(payload.decode("utf-8"), object_pairs_hook=_pairs)
        if not isinstance(response, dict) or set(response) not in ({"ok", "result"}, {"ok", "error"}):
            raise BrokerError()
        if response.get("ok") is False and response.get("error") in {"bridge_failed", "timeout"}:
            raise BrokerError(response["error"])
        if response.get("ok") is not True or not isinstance(response.get("result"), dict):
            raise BrokerError()
        return response["result"]
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        raise BrokerError() from exc
