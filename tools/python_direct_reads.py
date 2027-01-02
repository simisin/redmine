# SPDX-License-Identifier: GPL-2.0-or-later
"""Render eligible public reference APIs without a Rails round trip."""

from __future__ import annotations

import asyncio
from email.utils import formatdate
import hashlib
from pathlib import Path
import sqlite3
import time
import uuid

from python_catalog import ApiDisabled, ENUMERATIONS, LoginRequired, catalog_document, public_snapshot
from python_core_memberships import ROLE_PATH, role_document
from python_core_projects import ProjectNotFound
from python_project_route import _owned_file, _sqlite_file


MAX_BODY_BYTES = 64 * 1024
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


def _render(database: Path, target: bytes) -> bytes:
    # Authorize, check native-only cases and render in one read-only transaction.
    with public_snapshot(database) as db:
        user = db.execute("SELECT lastname FROM users WHERE type='AnonymousUser' LIMIT 1").fetchone()
        if user is None or user["lastname"] != "Anonymous":
            raise ValueError("Unsupported anonymous principal")
        if target in _CATALOG:
            return catalog_document(db, *_CATALOG[target], supervised=True)
        route = ROLE_PATH.fullmatch(target.decode("ascii"))
        if route is None or (route["id"] and route["id"].startswith("0")):
            raise ValueError("Unknown reference target")
        return role_document(db, route, None, b"", ordinary_only=True)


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
        # Never wait for a writer on the event loop. A busy observer disables direct reads.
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
        return None

    async def read(self, target: bytes, timeout: float) -> tuple[list[tuple[bytes, bytes]], bytes] | None:
        started = time.monotonic()
        version = self._version()
        if version is None:
            return None
        try:
            body = await asyncio.wait_for(asyncio.to_thread(_render, self.database, target), timeout)
        except (ApiDisabled, LoginRequired, ProjectNotFound, sqlite3.Error, OSError, ValueError,
                OverflowError, TypeError):
            return None
        if len(body) > MAX_BODY_BYTES or self._version() != version:
            return None
        headers = _stable(target, body, hashlib.sha256(body).digest())
        headers[b"date"] = formatdate(usegmt=True).encode("ascii")
        headers[b"x-request-id"] = str(uuid.uuid4()).encode("ascii")
        headers[b"x-runtime"] = f"{time.monotonic() - started:.6f}".encode("ascii")
        return list(headers.items()), body
