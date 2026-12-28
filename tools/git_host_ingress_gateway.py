#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Direct-TLS ASGI gateway for the bounded Redmine Git host routes."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import socket
import stat
import time
from collections.abc import Callable
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from python_core_server import ServerDatabase, configured_database
from python_git_host_connections_index_shadow import (
    GitHostConnectionsIndexShadowUnavailable,
    git_host_connections_index_certified_json,
)

DELIVERY = re.compile(rb"\A/projects/[a-z0-9][a-z0-9_-]{0,99}/git_host_connections/[0-9a-f]{48}/deliveries\Z")
COLLECTION = re.compile(rb"\A/projects/[a-z0-9][a-z0-9_-]{0,99}/git_host_connections\Z")
OWNED_COLLECTION = re.compile(rb"\A/projects/([a-z][a-z0-9_-]{0,49})/git_host_connections\Z")
CONNECTION = re.compile(rb"\A/projects/[a-z0-9][a-z0-9_-]{0,99}/git_host_connections/[0-9]{1,20}\Z")
CHANGE_REQUESTS = re.compile(rb"\A/projects/[a-z0-9][a-z0-9_-]{0,99}/git_host_connections/[0-9]{1,20}/change_requests\Z")
CHANGE_REQUEST_OBSERVATION = re.compile(rb"\A/projects/[a-z0-9][a-z0-9_-]{0,99}/git_host_connections/[0-9]{1,20}/change_requests/[1-9][0-9]{0,18}/observation\Z")
CHANGE_REQUEST_RECONCILIATION_EVIDENCE = re.compile(
    rb"\A/projects/[a-z0-9][a-z0-9_-]{0,99}/git_host_connections/([1-9][0-9]{0,18})/change_requests/([1-9][0-9]{0,18})/reconciliation_evidence\Z"
)
ISSUE_LINKS = re.compile(rb"\A/projects/([a-z0-9_-]{1,100})/issues/([1-9][0-9]{0,18})/git_host_change_requests\Z")
MAX_CANONICAL_ID = (1 << 63) - 1
MAX_ISSUE_LINK_BODY = 1024


def issue_link_path(raw_path: bytes) -> bool:
    match = ISSUE_LINKS.fullmatch(raw_path)
    return bool(match and not match.group(1).isdigit() and int(match.group(2)) <= MAX_CANONICAL_ID)


def reconciliation_evidence_path(raw_path: bytes) -> bool:
    match = CHANGE_REQUEST_RECONCILIATION_EVIDENCE.fullmatch(raw_path)
    return bool(
        match
        and int(match.group(1)) <= MAX_CANONICAL_ID
        and int(match.group(2)) <= MAX_CANONICAL_ID
    )


HEADER_NAME = re.compile(rb"\A[a-z0-9-]+\Z", re.IGNORECASE)
PUBLIC_HOST = re.compile(r"\A[a-z0-9.-]+(?::[0-9]{1,5})?\Z", re.IGNORECASE)
MAX_HEADERS = 64
MAX_HEADER_VALUE = 4096
MAX_HEADER_TOTAL = 8 * 1024
MAX_DELIVERY_BODY = 1024 * 1024
MAX_MANAGEMENT_BODY = 8 * 1024
MAX_RESPONSE_BODY = 2 * 1024 * 1024
BODY_TIMEOUT_SECONDS = 15
RESERVED_HEADERS = {b"x-redmine-git-host-envelope", b"x-redmine-git-host-signature"}
INDEX_PREFIX = b"x-redmine-python-git-connections-index-"
INDEX_FIELDS = (b"preflight", b"project-id", b"actor-id", b"count", b"ids", b"digest")
INDEX_TOKEN = re.compile(rb"[A-Za-z0-9_-]{32,128}\Z")
INDEX_DIGEST = re.compile(rb"[0-9a-f]{64}\Z")
INDEX_ID = re.compile(rb"[1-9][0-9]{0,18}\Z")


def read_private_key(path: str) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid() or details.st_mode & 0o077:
            raise ValueError("Git host ingress key must be a private regular file owned by the process")
        if not 32 <= details.st_size <= 4096:
            raise ValueError("Git host ingress key length is invalid")
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            return source.read()
    finally:
        os.close(descriptor)


def require_private_file(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid() or details.st_mode & 0o077:
            raise ValueError("Git host gateway private key file is not private")
    finally:
        os.close(descriptor)


def encoded(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: Path) -> None:
        super().__init__("localhost", timeout=10)
        self.path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


def native_database() -> Path | ServerDatabase | None:
    """Select the gateway database independently from the main Python service."""
    prefix = "REDMINE_GIT_HOST_NATIVE_"
    keys = {name.removeprefix(prefix) for name in os.environ if name.startswith(prefix + "DB_")}
    if keys:
        if keys - {"DB_ENGINE", "DB_SOCKET", "DB_NAME", "DB_USER", "DB_WRITER"}:
            raise ValueError("Unknown native Git host database setting")
        return configured_database(prefix=prefix)
    path = os.environ.get(prefix + "SQLITE_DB")
    return Path(path) if path else None


class GitHostIngressGateway:
    def __init__(
        self,
        *,
        key: bytes | None,
        puma_socket: Path | None,
        public_host: str,
        forwarder: Callable | None = None,
        native_database: Path | ServerDatabase | None = None,
        native_secret_key: bytes | None = None,
        native_reconciliation: bool = False,
        native_link_locks: Path | None = None,
        connections_index_database: Path | None = None,
        connections_index_owner_mode: bool = False,
        connections_index_owner_token: bytes | None = None,
    ) -> None:
        self._standalone = native_secret_key is not None
        if self._standalone:
            if key is not None or puma_socket is not None or forwarder is not None or native_database is None:
                raise ValueError("Standalone Git host ingress cannot forward to Puma")
        elif not isinstance(key, bytes) or not 32 <= len(key) <= 4096:
            raise ValueError("Git host ingress key length is invalid")
        if not PUBLIC_HOST.fullmatch(public_host):
            raise ValueError("Git host public host is invalid")
        if type(connections_index_owner_mode) is not bool:
            raise ValueError("Git host connections index owner mode is invalid")
        if connections_index_owner_mode and (
            not isinstance(connections_index_database, Path)
            or not connections_index_database.is_absolute()
            or not isinstance(connections_index_owner_token, bytes)
            or not INDEX_TOKEN.fullmatch(connections_index_owner_token)
        ):
            raise ValueError("Git host connections index owner configuration is invalid")
        self._native = None
        if native_database is not None:
            if connections_index_owner_mode:
                raise ValueError("Choose one Git host connection index implementation")
            from python_core_git_host import GitHostCore

            self._native = GitHostCore(native_database, reconciliation=native_reconciliation,
                                       link_locks=native_link_locks, secret_key=native_secret_key)
        elif native_link_locks is not None or native_reconciliation:
            raise ValueError("Native Git host options require a database")
        self._key = key
        self._encryption_key = key and hashlib.sha256(b"redmine-git-host-envelope-v1\0" + key).digest()
        self._puma_socket = puma_socket
        self._public_host = public_host.encode("ascii").lower()
        self._forwarder = forwarder or self._forward_to_puma
        self._slots = asyncio.Semaphore(32)
        self._connections_index_database = connections_index_database
        self._connections_index_owner_mode = connections_index_owner_mode
        self._connections_index_owner_token = connections_index_owner_token
        self.connections_index_owned_responses = 0

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope.get("type") != "http":
            return
        if scope.get("scheme") != "https" or scope.get("root_path") not in (None, ""):
            await self._respond(send, 503)
            return

        method = scope.get("method")
        raw_path = scope.get("raw_path")
        query = scope.get("query_string", b"")
        limit = self._body_limit(method, raw_path)
        if limit is None:
            await self._respond(send, 404)
            return
        if not isinstance(query, bytes) or query:
            await self._respond(send, 400)
            return

        headers = self._validated_headers(scope.get("headers"))
        if headers is None:
            await self._respond(send, 400)
            return
        values = {name.lower(): value for name, value in headers}
        if values.get(b"host", b"").lower() != self._public_host:
            await self._respond(send, 400)
            return
        if self._declared_oversize(values.get(b"content-length"), limit):
            await self._respond(send, 413)
            return

        body, read_status = await self._read_body(receive, limit)
        if read_status:
            await self._respond(send, read_status)
            return
        declared = values.get(b"content-length")
        if declared is not None and int(declared) != len(body):
            await self._respond(send, 400)
            return
        if method != "POST" and body:
            await self._respond(send, 400)
            return

        is_delivery = bool(DELIVERY.fullmatch(raw_path))
        api_key = values.get(b"x-redmine-api-key") if not is_delivery else None
        if not is_delivery and not api_key:
            await self._respond(send, 401)
            return
        if (api_key is not None and not api_key.isascii()) or (
            b"content-type" in values and not values[b"content-type"].isascii()
        ):
            await self._respond(send, 400)
            return

        target = raw_path.decode("ascii")
        owned_match = (
            OWNED_COLLECTION.fullmatch(raw_path)
            if self._connections_index_owner_mode and method == "GET" and not body
            and set(values) <= {
                b"host", b"x-redmine-api-key", b"accept", b"content-length",
                b"user-agent",
            }
            else None
        )

        def signed_headers(*, preflight: bool = False) -> dict[str, str]:
            envelope, signature = self._signed_envelope(
                method, raw_path, query, body, headers if is_delivery else [], api_key
            )
            forwarded = {
                "Host": self._public_host.decode("ascii"),
                "Connection": "close",
                "X-Redmine-Git-Host-Envelope": envelope,
                "X-Redmine-Git-Host-Signature": signature,
            }
            if not is_delivery:
                forwarded["X-Redmine-API-Key"] = api_key.decode("ascii")
                forwarded["Accept"] = "application/json"
            if b"content-type" in values and method == "POST":
                forwarded["Content-Type"] = values[b"content-type"].decode("ascii")
            if preflight:
                forwarded["X-Redmine-Python-Git-Connections-Index-Preflight"] = (
                    self._connections_index_owner_token.decode("ascii")
                )
            return forwarded

        async with self._slots:
            try:
                if self._standalone and is_delivery:
                    status = await asyncio.to_thread(self._native.delivery, target, values, body)
                    await self._respond(send, status, headers=[(b"content-type", b"text/plain")])
                    return
                if self._native and self._native_route(method, raw_path):
                    status, content = await asyncio.to_thread(
                        self._native.handle, method, target, api_key, body,
                        values.get(b"content-type", b""), MAX_RESPONSE_BODY,
                    )
                    media = [(b"content-type", b"application/json; charset=utf-8")] if content else []
                    await self._respond(send, status, content, media)
                    return
                if self._standalone:
                    await self._respond(send, 404)
                    return
                if owned_match is not None:
                    first = await asyncio.to_thread(
                        self._forwarder, method, target, body, signed_headers(preflight=True)
                    )
                    approval = self._connections_index_approval(first)
                    if approval is not None:
                        try:
                            rendered = await asyncio.to_thread(
                                git_host_connections_index_certified_json,
                                self._connections_index_database,
                                owned_match.group(1).decode("ascii"),
                                expected_project_id=approval["project_id"],
                                expected_actor_id=approval["actor_id"],
                                expected_ids=approval["ids"],
                                expected_digest=approval["digest"],
                            )
                        except GitHostConnectionsIndexShadowUnavailable:
                            rendered = None
                        if rendered is not None:
                            second = await asyncio.to_thread(
                                self._forwarder, method, target, body,
                                signed_headers(preflight=True),
                            )
                            if self._connections_index_approval(second) == approval:
                                await self._respond(
                                    send, 200, rendered,
                                    [(b"content-type", b"application/json; charset=utf-8")],
                                )
                                self.connections_index_owned_responses += 1
                                return
                            if second[0] != 204 or not any(
                                name.lower().startswith(INDEX_PREFIX)
                                for name, _ in second[1]
                            ):
                                await self._respond(send, second[0], second[2], second[1])
                                return
                    elif first[0] != 204 or not any(
                        name.lower().startswith(INDEX_PREFIX)
                        for name, _ in first[1]
                    ):
                        await self._respond(send, first[0], first[2], first[1])
                        return
                status, response_headers, response_body = await asyncio.to_thread(
                    self._forwarder, method, target, body, signed_headers()
                )
            except (OSError, TimeoutError, http.client.HTTPException, ValueError):
                await self._respond(send, 502)
                return
        await self._respond(send, status, response_body, response_headers)

    def _native_route(self, method, path):
        if self._standalone and (method == "POST" and COLLECTION.fullmatch(path)
                                 or method == "DELETE" and CONNECTION.fullmatch(path)):
            return True
        if issue_link_path(path):
            return method == "GET" or method == "POST" and self._native.link_locks is not None
        return method == "GET" and (
            COLLECTION.fullmatch(path) or CHANGE_REQUESTS.fullmatch(path)
            or CHANGE_REQUEST_OBSERVATION.fullmatch(path) or reconciliation_evidence_path(path)
        )

    @staticmethod
    def _body_limit(method: object, raw_path: object) -> int | None:
        if not isinstance(raw_path, bytes):
            return None
        if method == "POST" and DELIVERY.fullmatch(raw_path):
            return MAX_DELIVERY_BODY
        if method == "POST" and COLLECTION.fullmatch(raw_path):
            return MAX_MANAGEMENT_BODY
        if method == "GET" and COLLECTION.fullmatch(raw_path):
            return 0
        if method == "GET" and CHANGE_REQUESTS.fullmatch(raw_path):
            return 0
        if method == "GET" and CHANGE_REQUEST_OBSERVATION.fullmatch(raw_path):
            return 0
        if method == "GET" and reconciliation_evidence_path(raw_path):
            return 0
        if method == "GET" and issue_link_path(raw_path):
            return 0
        if method == "POST" and issue_link_path(raw_path):
            return MAX_ISSUE_LINK_BODY
        if method == "DELETE" and CONNECTION.fullmatch(raw_path):
            return 0
        return None

    @staticmethod
    def _validated_headers(pairs: object) -> list[tuple[bytes, bytes]] | None:
        if not isinstance(pairs, (list, tuple)) or len(pairs) > MAX_HEADERS:
            return None
        output = []
        seen = set()
        total = 0
        for pair in pairs:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                return None
            name, value = pair
            if not isinstance(name, bytes) or not isinstance(value, bytes):
                return None
            if not HEADER_NAME.fullmatch(name) or len(value) > MAX_HEADER_VALUE or b"\r" in value or b"\n" in value:
                return None
            lower = name.lower()
            if lower in seen or lower in RESERVED_HEADERS or lower.startswith(INDEX_PREFIX):
                return None
            seen.add(lower)
            total += len(name) + len(value)
            if total > MAX_HEADER_TOTAL:
                return None
            output.append((name, value))
        return output

    @staticmethod
    def _declared_oversize(value: bytes | None, limit: int) -> bool:
        if value is None:
            return False
        return len(value) > 20 or not value.isdigit() or int(value) > limit

    @staticmethod
    async def _read_body(receive: Callable, limit: int) -> tuple[bytes, int | None]:
        body = bytearray()
        deadline = asyncio.get_running_loop().time() + BODY_TIMEOUT_SECONDS
        while True:
            if asyncio.get_running_loop().time() >= deadline:
                return b"", 408
            try:
                remaining = max(0.001, deadline - asyncio.get_running_loop().time())
                event = await asyncio.wait_for(receive(), remaining)
            except TimeoutError:
                return b"", 408
            if event.get("type") != "http.request":
                return b"", 400
            chunk = event.get("body", b"")
            if not isinstance(chunk, bytes):
                return b"", 400
            if len(body) + len(chunk) > limit:
                return b"", 413
            body.extend(chunk)
            if not event.get("more_body", False):
                return bytes(body), None

    @staticmethod
    def _connections_index_approval(reply: object) -> dict[str, object] | None:
        if not isinstance(reply, tuple) or len(reply) != 3:
            return None
        status, headers, body = reply
        if status != 204 or body != b"" or not isinstance(headers, list):
            return None
        private = {}
        cache_controls = []
        lengths = []
        for pair in headers:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                return None
            name, value = pair
            if not isinstance(name, bytes) or not isinstance(value, bytes):
                return None
            lower = name.lower()
            if lower.startswith(INDEX_PREFIX):
                if lower in private or not value.isascii():
                    return None
                private[lower] = value
            elif lower == b"cache-control":
                cache_controls.append(value)
            elif lower == b"content-length":
                lengths.append(value)
            elif lower in {
                b"etag", b"last-modified", b"expires", b"pragma", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            }:
                return None
        if (
            set(private) != {INDEX_PREFIX + field for field in INDEX_FIELDS}
            or private[INDEX_PREFIX + b"preflight"] != b"approved"
            or cache_controls != [b"private, no-store"]
            or lengths not in ([], [b"0"])
        ):
            return None
        project = private[INDEX_PREFIX + b"project-id"]
        actor = private[INDEX_PREFIX + b"actor-id"]
        count = private[INDEX_PREFIX + b"count"]
        raw_ids = private[INDEX_PREFIX + b"ids"]
        digest = private[INDEX_PREFIX + b"digest"]
        if (
            not INDEX_ID.fullmatch(project) or int(project) > MAX_CANONICAL_ID
            or not INDEX_ID.fullmatch(actor) or int(actor) > MAX_CANONICAL_ID
            or not re.fullmatch(rb"(?:0|[1-9]|1[0-9]|2[0-5])", count)
            or not INDEX_DIGEST.fullmatch(digest)
        ):
            return None
        ids = []
        for raw in raw_ids.split(b",") if raw_ids else []:
            if not INDEX_ID.fullmatch(raw) or int(raw) > MAX_CANONICAL_ID:
                return None
            ids.append(int(raw))
        if len(ids) != int(count) or ids != sorted(set(ids)):
            return None
        return {
            "project_id": int(project), "actor_id": int(actor),
            "ids": ids, "digest": digest.decode("ascii"),
        }

    def _signed_envelope(
        self,
        method: str,
        path: bytes,
        query: bytes,
        body: bytes,
        headers: list[tuple[bytes, bytes]],
        api_key: bytes | None,
    ) -> tuple[str, str]:
        document = {
            "api_key_sha256": hashlib.sha256(api_key).hexdigest() if api_key is not None else None,
            "body_sha256": hashlib.sha256(body).hexdigest(),
            "headers": [[encoded(name), encoded(value)] for name, value in headers],
            "issued_at": int(time.time()),
            "method": method,
            "nonce": secrets.token_hex(16),
            "path": path.decode("ascii"),
            "query": query.decode("ascii"),
            "version": 1,
        }
        raw = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("ascii")
        nonce = secrets.token_bytes(12)
        wire = nonce + AESGCM(self._encryption_key).encrypt(nonce, raw, None)
        return encoded(wire), hmac.new(self._key, wire, hashlib.sha256).hexdigest()

    def _forward_to_puma(self, method: str, target: str, body: bytes, headers: dict) -> tuple:
        details = self._puma_socket.lstat()
        if not stat.S_ISSOCK(details.st_mode) or details.st_uid != os.geteuid() or details.st_mode & 0o077:
            raise OSError("Puma socket is not private")
        connection = UnixConnection(self._puma_socket)
        try:
            connection.request(method, target, body=body, headers=headers)
            response = connection.getresponse()
            content = response.read(MAX_RESPONSE_BODY + 1)
            if len(content) > MAX_RESPONSE_BODY:
                raise ValueError("Puma response exceeds the gateway limit")
            allowed = []
            for name, value in response.getheaders():
                if name.lower() in {
                    "content-type", "cache-control", "content-length", "etag",
                    "last-modified", "expires", "pragma", "set-cookie",
                    "transfer-encoding", "content-encoding", "content-range",
                } or name.lower().startswith(INDEX_PREFIX.decode("ascii")):
                    allowed.append((name.lower().encode("ascii"), value.encode("latin-1")))
            return response.status, allowed, content
        finally:
            connection.close()

    @staticmethod
    async def _respond(send: Callable, status: int, body: bytes = b"", headers: list | None = None) -> None:
        output = [(b"cache-control", b"no-store"), (b"content-length", str(len(body)).encode("ascii"))]
        output.extend(
            (name, value) for name, value in (headers or [])
            if name.lower() == b"content-type"
        )
        await send({"type": "http.response.start", "status": status, "headers": output})
        await send({"type": "http.response.body", "body": body})


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Serve only Redmine Git host routes through a direct-TLS ASGI gateway.",
        epilog=(
            "Install pinned runtime packages with: python -m pip install -r requirements-git-host-ingress.txt\n"
            "Run Puma on a private Unix socket, for example: puma -b 'unix:///run/redmine/git-host.sock?umask=0177'\n"
            "Do not expose a direct public Puma listener for these routes. The socket must be owned by the gateway user and mode 0600.\n"
            "Set REDMINE_GIT_HOST_PUMA_SOCKET to that path and REDMINE_GIT_HOST_PUBLIC_HOST to the exact external Host value.\n"
            "Set REDMINE_GIT_HOST_INGRESS_KEY_FILE for both Puma and this gateway to the same 0600 owner-only file\n"
            "containing at least 32 random bytes. Generate it with: openssl rand -out /secure/path/git-host-ingress.key 32\n"
            "Set REDMINE_GIT_HOST_TLS_CERT_FILE and REDMINE_GIT_HOST_TLS_KEY_FILE; the TLS key must be owner-only.\n"
            "REDMINE_GIT_HOST_LISTEN_HOST defaults to 127.0.0.1 and REDMINE_GIT_HOST_LISTEN_PORT to 8443.\n"
            "This runner terminates TLS directly and forces proxy_headers=False. HTTP behind a TLS-terminating proxy\n"
            "does not satisfy the trust boundary and returns 503. Missing or invalid signed metadata also returns 503.\n"
            "The optional connection index owner requires REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER=1,\n"
            "REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER_TOKEN shared with Rails, and\n"
            "REDMINE_GIT_HOST_CONNECTIONS_INDEX_SQLITE_DB set to a private absolute SQLite path.\n"
            "For plugin-free local SQLite, REDMINE_GIT_HOST_NATIVE_SQLITE_DB selects the native reads instead.\n"
            "For PostgreSQL or MySQL set REDMINE_GIT_HOST_NATIVE_DB_ENGINE, _SOCKET, _NAME and _USER\n"
            "under the same DB prefix. Native writes require REDMINE_GIT_HOST_NATIVE_DB_WRITER.\n"
            "Enable native link writes only with REDMINE_GIT_HOST_NATIVE_LINK_WRITES=1 and the same\n"
            "REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR as Puma. See md/MIGRATION.md for deployment limits.\n"
            "For standalone operation set REDMINE_GIT_HOST_NATIVE_ONLY=1 and REDMINE_GIT_HOST_SECRET_KEY_FILE\n"
            "with the native database and shared lock directory. Puma settings are then unnecessary.\n"
            "Restart Puma and the gateway after changing the shared key."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.parse_args()

    import uvicorn

    mode = os.environ.get("REDMINE_GIT_HOST_NATIVE_ONLY", "0")
    if mode not in ("0", "1"):
        raise ValueError("Invalid Git host mode")
    standalone = mode == "1"
    secret_key = read_private_key(os.environ["REDMINE_GIT_HOST_SECRET_KEY_FILE"]) if standalone else None
    key = None if standalone else read_private_key(os.environ["REDMINE_GIT_HOST_INGRESS_KEY_FILE"])
    certificate = Path(os.environ["REDMINE_GIT_HOST_TLS_CERT_FILE"])
    private_key = Path(os.environ["REDMINE_GIT_HOST_TLS_KEY_FILE"])
    puma_socket = None if standalone else Path(os.environ["REDMINE_GIT_HOST_PUMA_SOCKET"])
    host = os.environ["REDMINE_GIT_HOST_PUBLIC_HOST"]
    listen_host = os.environ.get("REDMINE_GIT_HOST_LISTEN_HOST", "127.0.0.1")
    listen_port = int(os.environ.get("REDMINE_GIT_HOST_LISTEN_PORT", "8443"))
    owner_mode = os.environ.get("REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER", "0")
    if owner_mode not in {"0", "1"}:
        raise ValueError("Git host connections index owner mode is invalid")
    owner_database = os.environ.get("REDMINE_GIT_HOST_CONNECTIONS_INDEX_SQLITE_DB")
    owner_token = os.environ.get("REDMINE_GIT_HOST_CONNECTIONS_INDEX_OWNER_TOKEN")
    if not certificate.is_file() or not private_key.is_file() or not 1 <= listen_port <= 65535:
        raise ValueError("Git host gateway TLS or listener configuration is invalid")
    require_private_file(private_key)

    database = native_database()
    locks = os.environ.get("REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR")
    writes = os.environ.get("REDMINE_GIT_HOST_NATIVE_LINK_WRITES", "1" if standalone else "0")
    if writes not in {"0", "1"} or writes == "1" and not locks:
        raise ValueError("Native issue link writes require an explicit repository lock directory")
    application = GitHostIngressGateway(
        key=key, puma_socket=puma_socket, public_host=host,
        native_database=database, native_secret_key=secret_key,
        native_reconciliation=bool(database) and os.environ.get("REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE") == "1",
        native_link_locks=Path(locks) if writes == "1" else None,
        connections_index_database=Path(owner_database) if owner_database else None,
        connections_index_owner_mode=owner_mode == "1",
        connections_index_owner_token=owner_token.encode("ascii") if owner_token else None,
    )
    uvicorn.run(
        application,
        host=listen_host,
        port=listen_port,
        ssl_certfile=str(certificate),
        ssl_keyfile=str(private_key),
        proxy_headers=False,
        forwarded_allow_ips="",
        access_log=False,
        limit_concurrency=64,
        timeout_keep_alive=5,
    )


if __name__ == "__main__":
    main()
