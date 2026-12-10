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

DELIVERY = re.compile(rb"\A/projects/[a-z0-9][a-z0-9_-]{0,99}/git_host_connections/[0-9a-f]{48}/deliveries\Z")
COLLECTION = re.compile(rb"\A/projects/[a-z0-9][a-z0-9_-]{0,99}/git_host_connections\Z")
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


class GitHostIngressGateway:
    def __init__(
        self,
        *,
        key: bytes,
        puma_socket: Path,
        public_host: str,
        forwarder: Callable | None = None,
    ) -> None:
        if not isinstance(key, bytes) or not 32 <= len(key) <= 4096:
            raise ValueError("Git host ingress key length is invalid")
        if not PUBLIC_HOST.fullmatch(public_host):
            raise ValueError("Git host public host is invalid")
        self._key = key
        self._encryption_key = hashlib.sha256(b"redmine-git-host-envelope-v1\0" + key).digest()
        self._puma_socket = puma_socket
        self._public_host = public_host.encode("ascii").lower()
        self._forwarder = forwarder or self._forward_to_puma
        self._slots = asyncio.Semaphore(32)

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

        target = raw_path.decode("ascii")
        async with self._slots:
            try:
                status, response_headers, response_body = await asyncio.to_thread(
                    self._forwarder, method, target, body, forwarded
                )
            except (OSError, TimeoutError, http.client.HTTPException, ValueError):
                await self._respond(send, 502)
                return
        await self._respond(send, status, response_body, response_headers)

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
            if lower in seen or lower in RESERVED_HEADERS:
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
                if name.lower() == "content-type":
                    allowed.append((name.lower().encode("ascii"), value.encode("latin-1")))
            return response.status, allowed, content
        finally:
            connection.close()

    @staticmethod
    async def _respond(send: Callable, status: int, body: bytes = b"", headers: list | None = None) -> None:
        output = [(b"cache-control", b"no-store"), (b"content-length", str(len(body)).encode("ascii"))]
        output.extend(headers or [])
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
            "Restart Puma and the gateway after changing the shared key."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.parse_args()

    import uvicorn

    key = read_private_key(os.environ["REDMINE_GIT_HOST_INGRESS_KEY_FILE"])
    certificate = Path(os.environ["REDMINE_GIT_HOST_TLS_CERT_FILE"])
    private_key = Path(os.environ["REDMINE_GIT_HOST_TLS_KEY_FILE"])
    puma_socket = Path(os.environ["REDMINE_GIT_HOST_PUMA_SOCKET"])
    host = os.environ["REDMINE_GIT_HOST_PUBLIC_HOST"]
    listen_host = os.environ.get("REDMINE_GIT_HOST_LISTEN_HOST", "127.0.0.1")
    listen_port = int(os.environ.get("REDMINE_GIT_HOST_LISTEN_PORT", "8443"))
    if not certificate.is_file() or not private_key.is_file() or not 1 <= listen_port <= 65535:
        raise ValueError("Git host gateway TLS or listener configuration is invalid")
    require_private_file(private_key)

    application = GitHostIngressGateway(key=key, puma_socket=puma_socket, public_host=host)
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
