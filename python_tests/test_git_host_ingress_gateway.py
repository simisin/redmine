# SPDX-License-Identifier: GPL-2.0-or-later
"""Security boundary tests for the direct-TLS Git host ASGI gateway."""

import base64
import hashlib
import hmac
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from git_host_ingress_gateway import GitHostIngressGateway, read_private_key

HOST = b"redmine.example.test"
COLLECTION = b"/projects/ecookbook/git_host_connections"
DELIVERY = COLLECTION + b"/" + b"a" * 48 + b"/deliveries"
CHANGE_REQUESTS = COLLECTION + b"/42/change_requests"
CHANGE_REQUEST_OBSERVATION = CHANGE_REQUESTS + b"/7/observation"
RECONCILIATION_EVIDENCE = CHANGE_REQUESTS + b"/7/reconciliation_evidence"
ISSUE_LINKS = b"/projects/ecookbook/issues/1/git_host_change_requests"


class GitHostIngressGatewayTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.forwarded = []
        self.key = b"k" * 32

        def forward(method, path, body, headers):
            self.forwarded.append((method, path, body, headers))
            return 202, [(b"content-type", b"text/plain")], b""

        self.gateway = GitHostIngressGateway(
            key=self.key,
            puma_socket=Path("/nonexistent.sock"),
            public_host=HOST.decode(),
            forwarder=forward,
        )

    async def request(self, *, method="POST", path=DELIVERY, headers=None, chunks=None, scheme="https", query=b""):
        scope = {
            "type": "http",
            "scheme": scheme,
            "root_path": "",
            "method": method,
            "raw_path": path,
            "query_string": query,
            "headers": headers if headers is not None else [(b"host", HOST)],
        }
        events = list(chunks if chunks is not None else [b""])
        index = 0
        output = []

        async def receive():
            nonlocal index
            if index >= len(events):
                return {"type": "http.disconnect"}
            body = events[index]
            index += 1
            return {"type": "http.request", "body": body, "more_body": index < len(events)}

        async def send(message):
            output.append(message)

        await self.gateway(scope, receive, send)
        return output[0]["status"]

    def plaintext_envelope(self, value):
        wire = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        encryption_key = hashlib.sha256(b"redmine-git-host-envelope-v1\0" + self.key).digest()
        return wire, AESGCM(encryption_key).decrypt(wire[:12], wire[12:], None)

    async def test_preserves_original_webhook_header_pairs_in_signed_envelope(self):
        headers = [(b"Host", HOST), (b"X-Hub-Signature-256", b"sha256=abc"), (b"X-GitHub-Delivery", b"id-1")]
        self.assertEqual(202, await self.request(headers=headers, chunks=[b"exact ", b"body"]))
        self.assertEqual(1, len(self.forwarded))
        method, path, body, forwarded = self.forwarded[0]
        self.assertEqual(("POST", DELIVERY.decode(), b"exact body"), (method, path, body))
        encoded = forwarded["X-Redmine-Git-Host-Envelope"]
        wire, raw = self.plaintext_envelope(encoded)
        self.assertEqual(hmac.new(self.key, wire, hashlib.sha256).hexdigest(), forwarded["X-Redmine-Git-Host-Signature"])
        self.assertNotIn(b"X-GitHub-Delivery", wire)
        document = json.loads(raw)
        decoded = [(base64.urlsafe_b64decode(n + "=" * (-len(n) % 4)), base64.urlsafe_b64decode(v + "=" * (-len(v) % 4))) for n, v in document["headers"]]
        self.assertEqual(headers, decoded)
        self.assertEqual(hashlib.sha256(body).hexdigest(), document["body_sha256"])
        self.assertNotIn("X-Hub-Signature-256", forwarded)

    async def test_rejects_duplicate_or_reserved_headers_before_forwarding(self):
        duplicate = [(b"Host", HOST), (b"X-GitHub-Delivery", b"one"), (b"x-github-delivery", b"two")]
        self.assertEqual(400, await self.request(headers=duplicate))
        reserved = [(b"Host", HOST), (b"X-Redmine-Git-Host-Envelope", b"forged")]
        self.assertEqual(400, await self.request(headers=reserved))
        non_ascii = [(b"Host", HOST), (b"X-GitHub-Delivery", b"id\xff")]
        self.assertEqual(202, await self.request(headers=non_ascii))
        self.forwarded.clear()
        invalid_type = [(b"Host", HOST), (b"Content-Type", b"text/\xff")]
        self.assertEqual(400, await self.request(headers=invalid_type))
        self.assertEqual([], self.forwarded)

    async def test_requires_direct_tls_and_expected_host(self):
        self.assertEqual(503, await self.request(scheme="http"))
        self.assertEqual(400, await self.request(headers=[(b"host", b"other.example.test")]))
        self.assertEqual([], self.forwarded)

    async def test_rejects_large_declared_and_streamed_bodies(self):
        declared = [(b"host", HOST), (b"content-length", str(1024 * 1024 + 1).encode())]
        self.assertEqual(413, await self.request(headers=declared))
        self.assertEqual(413, await self.request(chunks=[b"x" * (1024 * 1024 + 1)]))
        self.assertEqual([], self.forwarded)

    async def test_management_forwards_only_key_and_json_type(self):
        headers = [(b"host", HOST), (b"x-redmine-api-key", b"example-key"), (b"cookie", b"session=private"), (b"content-type", b"application/json")]
        self.assertEqual(202, await self.request(path=COLLECTION, headers=headers, chunks=[b'{}']))
        forwarded = self.forwarded[0][3]
        self.assertEqual("example-key", forwarded["X-Redmine-API-Key"])
        self.assertEqual("application/json", forwarded["Content-Type"])
        self.assertNotIn("Cookie", forwarded)
        envelope = forwarded["X-Redmine-Git-Host-Envelope"]
        wire, raw = self.plaintext_envelope(envelope)
        document = json.loads(raw)
        self.assertEqual([], document["headers"])
        self.assertEqual(hashlib.sha256(b"example-key").hexdigest(), document["api_key_sha256"])
        self.assertNotIn(b"example-key", wire)
        self.assertNotIn(b"example-key", raw)

    async def test_rejects_management_body_over_eight_kib_and_queries(self):
        self.assertEqual(413, await self.request(path=COLLECTION, chunks=[b"x" * 8193], headers=[(b"host", HOST), (b"x-redmine-api-key", b"key")]))
        self.assertEqual(400, await self.request(path=COLLECTION, query=b"key=leak"))
        self.assertEqual([], self.forwarded)

    async def test_change_request_listing_requires_api_key_and_no_query_or_body(self):
        headers = [(b"host", HOST), (b"x-redmine-api-key", b"example-key")]
        self.assertEqual(202, await self.request(method="GET", path=CHANGE_REQUESTS, headers=headers))
        self.assertEqual(("GET", CHANGE_REQUESTS.decode(), b""), self.forwarded[0][:3])
        self.assertEqual("application/json", self.forwarded[0][3]["Accept"])

        self.forwarded.clear()
        self.assertEqual(401, await self.request(method="GET", path=CHANGE_REQUESTS))
        self.assertEqual(400, await self.request(method="GET", path=CHANGE_REQUESTS, headers=headers, query=b"key=leak"))
        self.assertEqual(413, await self.request(method="GET", path=CHANGE_REQUESTS, headers=headers, chunks=[b"x"]))
        self.assertEqual(404, await self.request(method="GET", path=COLLECTION + b"/../42/change_requests", headers=headers))
        self.assertEqual([], self.forwarded)

    async def test_change_request_observation_is_bounded_management_route(self):
        headers = [(b"host", HOST), (b"x-redmine-api-key", b"example-key")]
        self.assertEqual(202, await self.request(method="GET", path=CHANGE_REQUEST_OBSERVATION, headers=headers))
        self.assertEqual(("GET", CHANGE_REQUEST_OBSERVATION.decode(), b""), self.forwarded[0][:3])
        self.assertEqual("application/json", self.forwarded[0][3]["Accept"])

        self.forwarded.clear()
        self.assertEqual(401, await self.request(method="GET", path=CHANGE_REQUEST_OBSERVATION))
        self.assertEqual(400, await self.request(method="GET", path=CHANGE_REQUEST_OBSERVATION, headers=headers, query=b"key=leak"))
        self.assertEqual(413, await self.request(method="GET", path=CHANGE_REQUEST_OBSERVATION, headers=headers, chunks=[b"x"]))
        self.assertEqual(404, await self.request(method="GET", path=CHANGE_REQUESTS + b"/0/observation", headers=headers))
        self.assertEqual(404, await self.request(method="GET", path=CHANGE_REQUESTS + b"/" + b"9" * 20 + b"/observation", headers=headers))
        self.assertEqual([], self.forwarded)

    async def test_reconciliation_evidence_requires_canonical_bounded_get(self):
        headers = [(b"host", HOST), (b"x-redmine-api-key", b"example-key")]
        self.assertEqual(202, await self.request(method="GET", path=RECONCILIATION_EVIDENCE, headers=headers))
        self.assertEqual(("GET", RECONCILIATION_EVIDENCE.decode(), b""), self.forwarded[0][:3])
        self.assertEqual("application/json", self.forwarded[0][3]["Accept"])
        self.forwarded.clear()
        self.assertEqual(401, await self.request(method="GET", path=RECONCILIATION_EVIDENCE))
        self.assertEqual(400, await self.request(method="GET", path=RECONCILIATION_EVIDENCE, headers=headers, query=b"key=leak"))
        self.assertEqual(413, await self.request(method="GET", path=RECONCILIATION_EVIDENCE, headers=headers, chunks=[b"x"]))
        self.assertEqual(404, await self.request(method="POST", path=RECONCILIATION_EVIDENCE, headers=headers))
        for invalid in (
            CHANGE_REQUESTS + b"/0/reconciliation_evidence",
            CHANGE_REQUESTS + b"/07/reconciliation_evidence",
            CHANGE_REQUESTS + b"/9223372036854775808/reconciliation_evidence",
            COLLECTION + b"/042/change_requests/7/reconciliation_evidence",
            COLLECTION + b"/9223372036854775808/change_requests/7/reconciliation_evidence",
            b"/projects/Ecookbook/git_host_connections/42/change_requests/7/reconciliation_evidence",
            b"/projects/ecookbook%2fother/git_host_connections/42/change_requests/7/reconciliation_evidence",
            CHANGE_REQUESTS + b"/7/reconciliation_evidence/",
        ):
            self.assertEqual(404, await self.request(method="GET", path=invalid, headers=headers), invalid)
        self.assertEqual([], self.forwarded)

    async def test_issue_link_route_is_exact_and_bounded(self):
        headers = [(b"host", HOST), (b"x-redmine-api-key", b"example-key")]
        self.assertEqual(202, await self.request(method="GET", path=ISSUE_LINKS, headers=headers))
        self.assertEqual(("GET", ISSUE_LINKS.decode(), b""), self.forwarded[-1][:3])
        self.assertEqual(
            202,
            await self.request(method="POST", path=ISSUE_LINKS, headers=headers, chunks=[b"{}"]),
        )
        self.assertEqual(("POST", ISSUE_LINKS.decode(), b"{}"), self.forwarded[-1][:3])

        self.forwarded.clear()
        self.assertEqual(401, await self.request(method="GET", path=ISSUE_LINKS))
        self.assertEqual(400, await self.request(method="GET", path=ISSUE_LINKS, headers=headers, query=b"key=leak"))
        self.assertEqual(413, await self.request(method="GET", path=ISSUE_LINKS, headers=headers, chunks=[b"x"]))
        self.assertEqual(413, await self.request(method="POST", path=ISSUE_LINKS, headers=headers, chunks=[b"x" * 1025]))
        for invalid in (
            b"/projects/123/issues/1/git_host_change_requests",
            b"/projects/Ecookbook/issues/1/git_host_change_requests",
            b"/projects/ecookbook/issues/01/git_host_change_requests",
            b"/projects/ecookbook/issues/9223372036854775808/git_host_change_requests",
            b"/projects/ecookbook/issues/%2f/git_host_change_requests",
            b"/projects/ecookbook//issues/1/git_host_change_requests",
            b"/projects/./issues/1/git_host_change_requests",
            ISSUE_LINKS + b"/",
        ):
            self.assertEqual(404, await self.request(method="GET", path=invalid, headers=headers), invalid)
        self.assertEqual([], self.forwarded)

    def test_private_key_file_rejects_world_access(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "secret"
            path.write_bytes(self.key)
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
            self.assertEqual(self.key, read_private_key(str(path)))
            os.chmod(path, stat.S_IRUSR | stat.S_IROTH)
            with self.assertRaises(ValueError):
                read_private_key(str(path))


if __name__ == "__main__":
    unittest.main()
