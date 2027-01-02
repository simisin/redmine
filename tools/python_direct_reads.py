# SPDX-License-Identifier: GPL-2.0-or-later
"""Re-render verified public API responses without making a new Puma request."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from email.utils import formatdate
import hashlib
from pathlib import Path
import sqlite3
import time
import uuid

from python_catalog import ApiDisabled, ENUMERATIONS, LoginRequired, catalog_document, public_snapshot
from python_core_memberships import ROLE_PATH, read_roles
from python_core_projects import ProjectNotFound, ProjectUnavailable
from python_project_route import _owned_file, _sqlite_file


MAX_OBSERVATIONS = 256
LIFETIME_SECONDS = 30
_CATALOG = {
    f"/{prefix}{name}.{fmt}".encode(): (name, fmt)
    for prefix, names in (("", ("issue_statuses", "trackers")), ("enumerations/", ENUMERATIONS))
    for name in names for fmt in ("json", "xml")
}
_SECURITY = {
    b"x-frame-options": b"SAMEORIGIN",
    b"x-xss-protection": b"1; mode=block",
    b"x-content-type-options": b"nosniff",
    b"x-download-options": b"noopen",
    b"x-permitted-cross-domain-policies": b"none",
    b"referrer-policy": b"strict-origin-when-cross-origin",
}
_DYNAMIC = {b"date", b"x-request-id", b"x-runtime"}


@dataclass(frozen=True)
class ReadKey:
    target: bytes
    profile: bytes
    version: int


@dataclass(frozen=True)
class Observation:
    digest: bytes
    expires: float


def _render(database: Path, target: bytes) -> bytes:
    # Both standalone readers authorize and select in a fresh read-only transaction.
    if target in _CATALOG:
        with public_snapshot(database) as db:
            return catalog_document(db, *_CATALOG[target])
    route = ROLE_PATH.fullmatch(target.decode("ascii"))
    if route is None:
        raise ValueError("Unknown reference target")
    return read_roles(database, route, b"")


def _stable(target: bytes, body: bytes, digest: bytes) -> dict[bytes, bytes]:
    media_type = b"application/json" if target.endswith(b".json") else b"application/xml"
    return {
        **_SECURITY,
        b"content-type": media_type + b"; charset=utf-8",
        b"content-length": str(len(body)).encode("ascii"),
        b"cache-control": b"max-age=0, private, must-revalidate",
        b"etag": b'W/"' + digest.hex()[:32].encode("ascii") + b'"',
    }


class DirectReads:
    """Bound to one protected boot and one idle WAL connection on the event loop."""

    def __init__(self, database: Path, reader: sqlite3.Connection):
        self.database = database
        self.reader = reader
        self._identity = _sqlite_file(database)
        self._paths = (database, Path(f"{database}-wal"), Path(f"{database}-shm"))
        self._known: OrderedDict[ReadKey, Observation] = OrderedDict()
        # Never wait for a writer on the event loop. A busy observer disables reuse.
        reader.execute("PRAGMA busy_timeout = 0")
        reader.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)

    def login_denial(self) -> tuple[int, list[tuple[bytes, bytes]]] | None:
        """Reject a successful fallback if Rails still has a stale login setting."""
        try:
            rows = self.reader.execute(
                "SELECT name, value FROM settings WHERE name IN ('login_required', 'rest_api_enabled') LIMIT 3"
            ).fetchall()
        except sqlite3.Error as error:
            raise OSError("Cannot verify anonymous login policy") from error
        settings = dict(rows)
        if len(settings) != len(rows):
            raise OSError("Ambiguous anonymous login policy")
        if settings.get("login_required", "0") == "0":
            return None
        headers = [*_SECURITY.items(), (b"cache-control", b"no-store"), (b"content-length", b"0")]
        if settings.get("rest_api_enabled") == "1":
            headers.append((b"www-authenticate", b'Basic realm="Redmine API"'))
            return 401, headers
        return 403, headers

    def _version(self) -> int | None:
        if len(self._identity) != 3:
            return None
        if tuple(_owned_file(path) for path in self._paths) != self._identity:
            raise OSError("Supervised SQLite files changed")
        try:
            if not self.reader.in_transaction:
                return self.reader.execute("PRAGMA data_version").fetchone()[0]
        except sqlite3.Error:
            pass
        self._known.clear()
        return None

    def begin(self, target: bytes, peer: bytes, headers: list[tuple[bytes, bytes]]) -> ReadKey | None:
        version = self._version()
        if version is None:
            return None
        profile = hashlib.sha256(peer)
        for name, value in headers:
            profile.update(b"\0" + name + b"\0" + value)
        return ReadKey(target, profile.digest(), version)

    def remember(self, key: ReadKey, headers: list[tuple[bytes, bytes]], body: bytes) -> None:
        """Called only after both approvals and a complete, successfully sent response."""
        digest = hashlib.sha256(body).digest()
        stable = {name: value for name, value in headers if name not in _DYNAMIC}
        if len(dict(headers)) != len(headers) or stable != _stable(key.target, body, digest):
            return
        if self._version() != key.version:
            return
        self._known[key] = Observation(digest, time.monotonic() + LIFETIME_SECONDS)
        self._known.move_to_end(key)
        if len(self._known) > MAX_OBSERVATIONS:
            self._known.popitem(last=False)

    async def read(self, key: ReadKey, timeout: float) -> tuple[list[tuple[bytes, bytes]], bytes] | None:
        started = time.monotonic()
        known = self._known.get(key)
        if known is None:
            return None
        if started >= known.expires:
            self._known.pop(key, None)
            return None
        try:
            body = await asyncio.wait_for(asyncio.to_thread(_render, self.database, key.target), timeout)
        except (ApiDisabled, LoginRequired, ProjectNotFound, ProjectUnavailable, sqlite3.Error,
                OSError, ValueError, OverflowError, TypeError):
            body = None
        # A concurrent request may already have established a new observation.
        if self._known.get(key) is not known:
            return None
        if (body is None or hashlib.sha256(body).digest() != known.digest
                or self._version() != key.version or time.monotonic() >= known.expires):
            self._known.pop(key, None)
            return None
        headers = _stable(key.target, body, known.digest)
        headers[b"date"] = formatdate(usegmt=True).encode("ascii")
        headers[b"x-request-id"] = str(uuid.uuid4()).encode("ascii")
        headers[b"x-runtime"] = f"{time.monotonic() - started:.6f}".encode("ascii")
        return list(headers.items()), body
