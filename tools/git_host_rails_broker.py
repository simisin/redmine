#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run allowlisted Redmine Git bridges as a token-inaccessible Rails UID."""

from __future__ import annotations

import json
import os
import re
import socket
import stat
import struct
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_rails_broker_client as client  # noqa: E402
from tools.git_host_sync_worker import RAILS, ROOT, SyncError, _json_object, run_bounded  # noqa: E402


ID = re.compile(r"[1-9][0-9]{0,18}\Z")
CURSOR = re.compile(r"(?:0|[1-9][0-9]{0,18})\Z")
RUN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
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
}


def _id(value: str, *, zero: bool = False) -> bool:
    return bool((CURSOR if zero else ID).fullmatch(value)) and int(value) <= (2**63 - 1)


def valid_argv(script: str, argv: object) -> bool:
    """Mirror the Ruby entrypoint's fixed dispatch and bounded argument shape."""
    if (script not in SCRIPTS or not isinstance(argv, list) or not argv
            or not all(isinstance(item, str) and 0 < len(item.encode("utf-8")) <= 4096
                       and "\x00" not in item and not any(ord(char) < 32 for char in item)
                       for item in argv)):
        return False
    first = argv[0]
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


def _safe_script(path: Path) -> bool:
    try:
        for item in (ROOT, *ROOT.parents, ROOT / "tools", ROOT / "bin", RAILS, path,
                     *ROOT.joinpath("tools").glob("git_host_*.py"),
                     *ROOT.joinpath("tools").glob("git_host_*.rb")):
            info = item.lstat()
            if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
                return False
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def dispatch(request: object, peer_uid: int, policy: client.Policy,
             runner: Callable[..., tuple[int, bytes]] = run_bounded,
             *, check_source: bool = True) -> dict[str, object]:
    """Reject unknown roles and operations before launching Rails."""
    if peer_uid != policy.fetch_uid or not isinstance(request, dict) or set(request) != {
        "script", "argv", "timeout", "output_limit"
    }:
        raise client.BrokerError()
    script = request["script"]
    argv = request["argv"]
    timeout = request["timeout"]
    output_limit = request["output_limit"]
    if (not isinstance(script, str) or not valid_argv(script, argv)
            or type(timeout) not in (int, float) or not 0 < timeout <= 60
            or type(output_limit) is not int or not 0 < output_limit <= SCRIPTS[script][1]):
        raise client.BrokerError()
    path = ROOT / "tools" / SCRIPTS[script][0]
    if check_source and not _safe_script(path):
        raise client.BrokerError()
    try:
        code, output = runner([str(RAILS), "runner", str(path), *argv], timeout=timeout,
                              output_limit=output_limit, memory_limit=2 * 1024**3,
                              failure_code="bridge_failed", cwd=ROOT, env=_environment())
        if code != 0 or output.count(b"\n") != 1 or not output.endswith(b"\n"):
            raise client.BrokerError()
        return _json_object(output, "bridge_failed")
    except SyncError as exc:
        raise client.BrokerError("timeout" if exc.code == "timeout" else "bridge_failed") from exc


def _response(connection: socket.socket, policy: client.Policy) -> None:
    connection.settimeout(65)
    try:
        credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        _pid, peer_uid, _gid = struct.unpack("3i", credentials)
        raw = client._recv_line(connection, client.MAX_REQUEST)
        request = json.loads(raw.decode("utf-8"), object_pairs_hook=client._pairs)
        result = dispatch(request, peer_uid, policy)
        payload = {"ok": True, "result": result}
    except client.BrokerError as exc:
        payload = {"ok": False, "error": exc.code}
    except (OSError, ValueError, UnicodeError, RecursionError):
        payload = {"ok": False, "error": "bridge_failed"}
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
    if len(encoded) <= client.MAX_RESPONSE:
        try:
            connection.sendall(encoded)
        except OSError:
            pass


def main() -> int:
    """Accept the root-created systemd socket at fd 3 as the Rails service UID."""
    try:
        policy = client.load_policy()
        if os.geteuid() != policy.broker_uid or os.geteuid() == 0:
            raise client.BrokerError()
        client._check_socket_path(client.SOCKET_PATH, policy)
        if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
            raise client.BrokerError()
        with socket.socket(fileno=3) as listener:
            if (listener.family != socket.AF_UNIX
                    or listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
                    or listener.getsockname() != str(client.SOCKET_PATH)):
                raise client.BrokerError()
            while True:
                connection, _address = listener.accept()
                with connection:
                    _response(connection, policy)
    except (client.BrokerError, OSError):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
