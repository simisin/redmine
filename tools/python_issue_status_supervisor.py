# SPDX-License-Identifier: GPL-2.0-or-later
"""Opt-in issue status delivery for a dedicated, verified Rails deployment."""

from __future__ import annotations

from contextlib import closing, contextmanager
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import subprocess
import time
from typing import BinaryIO, Iterator

from python_direct_reads import DirectReads
from python_front_controller import PythonFrontController, ProxyLimits, valid_public_host
from python_project_route import _owned_file, _sqlite_file
from python_puma_launcher import REFERENCE_JSON_ROUTES, REFERENCE_XML_ROUTES, ROLE_ROUTES, launch_puma
from python_puma_release import ReleasePin


def _socket_identity(path: Path) -> tuple[int, int]:
    info = path.lstat()
    if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        raise OSError("Unexpected supervised socket")
    return info.st_dev, info.st_ino


@contextmanager
def _database_reader(database: Path, expected: tuple[int, int]) -> Iterator[sqlite3.Connection]:
    """Keep cold WAL sidecars available without holding a read transaction."""
    parent = database.parent.stat()
    if (not database.is_absolute() or database.resolve(strict=True) != database
            or parent.st_uid not in (0, os.geteuid()) or parent.st_mode & 0o022
            or _owned_file(database) != expected):
        raise OSError("Unexpected supervised database")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{database}{suffix}")
        if os.path.lexists(sidecar):
            _owned_file(sidecar)
    uri = database.as_uri() + "?mode=ro&cache=private"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as reader:
        reader.execute("PRAGMA query_only = ON")
        reader.execute("PRAGMA schema_version").fetchall()
        if _sqlite_file(database)[0] != expected:
            raise OSError("Supervised database changed on startup")
        yield reader


class _StatusFront(PythonFrontController):
    """Use only individually configured reference lists. Keep the shared gate closed."""

    def __init__(self, *, child, ruby, database, socket, host, token, reference_tokens, limits):
        references = {}
        for name, credential in reference_tokens.items():
            if name in ("roles_json", "role_detail_json"):
                continue
            references[f"{name}_database"] = database
            references[f"{name}_owner_mode"] = True
            references[f"{name}_owner_token"] = credential
        super().__init__(puma_socket=socket, http_puma_child=child, public_host=host,
                         issue_status_database=database, issue_status_owner_mode=True,
                         issue_status_owner_token=token, limits=limits, **references)
        self.roles_json_owner_token = reference_tokens.get("roles_json")
        self.role_detail_json_owner_token = reference_tokens.get("role_detail_json")
        self._ruby = ruby
        self._socket_id = _socket_identity(socket)
        self._database_id = _sqlite_file(database)[0]

    def _verify_supervised_peer(self) -> None:
        child = self._http_puma_child
        if (child.poll() is not None
                or not (Path("/proc") / str(child.pid) / "exe").samefile(self._ruby)
                or _socket_identity(self.puma_socket) != self._socket_id
                or _sqlite_file(self.issue_status_database)[0] != self._database_id
                or child.poll() is not None):
            raise OSError("Supervised status peer changed")

    def _supervised_reference_request(self, headers, media_type: bytes) -> bool:
        values = dict(headers)
        if (len(headers) != len(values)
                or values.keys() - {b"host", b"accept", b"accept-encoding", b"user-agent"}
                or values.get(b"host") != self.public_host
                or values.get(b"accept-encoding") != b"identity"
                or values.get(b"accept", b"*/*") not in (b"*/*", media_type)):
            return False
        self._verify_supervised_peer()
        return True


@contextmanager
def supervised_issue_status_front(
    *, root: Path, ruby: Path, database: Path, socket: Path, public_host: str,
    release_pin: ReleasePin, gemfile_sha256: str, lock_sha256: str,
    secret_key_base: str, output: BinaryIO, bundle_path: Path | None = None,
    gem_paths: tuple[Path, ...] = (), limits: ProxyLimits | None = None,
    reference_json: bool = False, reference_xml: bool = False, roles: bool = False, direct: bool = False,
) -> Iterator[PythonFrontController]:
    """Own one production Puma until the caller finishes serving the ASGI front."""
    if any(type(flag) is not bool for flag in (reference_json, reference_xml, roles, direct)):
        raise ValueError("Expected boolean reference list options")
    if (type(release_pin) is not ReleasePin or not release_pin.protected
            or not public_host.isascii() or not valid_public_host(public_host)
            or public_host != public_host.lower() or os.environ.get("TZ") != "UTC"):
        raise ValueError("Expected a protected release, canonical host and UTC")
    if direct:
        reference_json = reference_xml = roles = True
    paths = dict(root=root, ruby=ruby, bundle_path=bundle_path, gem_paths=gem_paths)
    token = secrets.token_urlsafe(48).encode("ascii")
    routes = (REFERENCE_JSON_ROUTES if reference_json else ()) + (
        REFERENCE_XML_ROUTES if reference_xml else ()
    ) + (ROLE_ROUTES if roles else ())
    reference_tokens = {name: secrets.token_urlsafe(48).encode("ascii") for name in routes}
    database_id = database.stat()
    child = launch_puma(
        **paths, database=database, socket=socket, output=output,
        gemfile_sha256=gemfile_sha256, lock_sha256=lock_sha256,
        secret_key_base=secret_key_base, release_pin=release_pin,
        status_approval=(public_host, token), reference_tokens=reference_tokens or None,
    )
    identity = None
    try:
        deadline = time.monotonic() + 45
        while not socket.exists():
            if child.poll() is not None or time.monotonic() >= deadline:
                raise OSError("Supervised Puma startup failed")
            time.sleep(0.05)
        identity = _socket_identity(socket)
        release_pin.verify_child(child, **paths)
        expected = (database_id.st_dev, database_id.st_ino)
        with _database_reader(database, expected) as reader:
            front = _StatusFront(child=child, ruby=ruby, database=database, socket=socket,
                                 host=public_host, token=token, limits=limits,
                                 reference_tokens=reference_tokens)
            if front._socket_id != identity or front._database_id != expected:
                raise OSError("Supervised resources changed on startup")
            if direct:
                front._direct_reads = DirectReads(database, reader)
            yield front
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        if identity is not None and socket.exists() and _socket_identity(socket) == identity:
            socket.unlink()
