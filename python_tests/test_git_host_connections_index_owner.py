# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the signed Git host gateway's optional connection index owner."""

import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from git_host_ingress_gateway import GitHostIngressGateway

HOST = b"redmine.example.test"
PATH = b"/projects/ecookbook/git_host_connections"
TOKEN = b"A" * 48
PREFIX = b"x-redmine-python-git-connections-index-"


class GitHostConnectionsIndexOwnerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "owner.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE projects (id INTEGER PRIMARY KEY, identifier TEXT, status INTEGER);
                INSERT INTO projects VALUES (3, 'ecookbook', 1);
                CREATE TABLE git_host_connections (
                    id INTEGER PRIMARY KEY, project_id INTEGER, provider TEXT,
                    active INTEGER, sync_enabled INTEGER, repository_id INTEGER,
                    external_repository_id TEXT, provider_instance TEXT,
                    public_id TEXT, secret_ciphertext TEXT);
            """)
        self.calls = []
        self.plugin_response = False
        self.second_digest_changes = False
        self.malformed_approval = False
        self.native_204_calls: set[int] = set()

    def insert(self, count: int) -> None:
        with closing(sqlite3.connect(self.database)) as db, db:
            for identifier in range(1, count + 1):
                db.execute(
                    "INSERT INTO git_host_connections VALUES "
                    "(?, 3, 'github', 1, 0, NULL, NULL, NULL, ?, 'never-read-secret')",
                    (identifier, f"{identifier:048x}"),
                )

    def body(self, count: int) -> bytes:
        rows = [{
            "id": identifier, "provider": "github", "active": True,
            "sync_enabled": False, "repository_id": None,
            "external_repository_id": None, "provider_instance": None,
            "public_id": f"{identifier:048x}",
            "delivery_path": (
                "/projects/ecookbook/git_host_connections/"
                f"{identifier:048x}/deliveries"
            ),
        } for identifier in range(1, count + 1)]
        return json.dumps(rows, separators=(",", ":")).encode()

    def approval(self, count: int, *, altered: bool = False) -> tuple:
        digest = hashlib.sha256(
            b"git-host-connections-index-v1\x003\x002\x00" + self.body(count)
        ).hexdigest().encode()
        if altered:
            digest = b"b" * 64
        fields = [
            (PREFIX + b"preflight", b"approved"),
            (PREFIX + b"project-id", b"3"),
            (PREFIX + b"actor-id", b"2"),
            (PREFIX + b"count", str(count).encode()),
            (PREFIX + b"ids", b",".join(str(i).encode() for i in range(1, count + 1))),
            (PREFIX + b"digest", digest),
            (b"cache-control", b"private, no-store"),
            (b"content-length", b"0"),
        ]
        if self.malformed_approval:
            fields.append((PREFIX + b"digest", digest))
        return 204, fields, b""

    def gateway(self, count: int) -> GitHostIngressGateway:
        def forward(method: str, path: str, body: bytes, headers: dict) -> tuple:
            self.calls.append((method, path, body, headers))
            if len(self.calls) in self.native_204_calls:
                return 204, [(b"cache-control", b"no-store")], b""
            if (
                "X-Redmine-Python-Git-Connections-Index-Preflight" in headers
                and not self.plugin_response and count <= 25
            ):
                return self.approval(
                    count, altered=self.second_digest_changes and len(self.calls) == 2,
                )
            return 200, [(b"content-type", b"application/json; charset=utf-8")], self.body(count)

        return GitHostIngressGateway(
            key=b"k" * 32, puma_socket=Path("/nonexistent.sock"),
            public_host=HOST.decode(), forwarder=forward,
            connections_index_database=self.database,
            connections_index_owner_mode=True, connections_index_owner_token=TOKEN,
        )

    async def request(self, gateway: GitHostIngressGateway, *, headers=None) -> list[dict]:
        scope = {
            "type": "http", "scheme": "https", "root_path": "", "method": "GET",
            "raw_path": PATH, "query_string": b"",
            "headers": headers if headers is not None else [
                (b"host", HOST), (b"x-redmine-api-key", b"manager-key"),
            ],
        }
        output = []

        async def receive() -> dict:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict) -> None:
            output.append(message)

        await gateway(scope, receive, send)
        return output

    async def test_empty_one_and_25_rows_use_two_fresh_signed_approvals(self) -> None:
        for count in (0, 1, 25):
            with self.subTest(count=count):
                self.insert(count)
                gateway = self.gateway(count)
                output = await self.request(gateway)
                self.assertEqual(200, output[0]["status"])
                self.assertEqual(self.body(count), output[1]["body"])
                self.assertEqual(1, gateway.connections_index_owned_responses)
                self.assertEqual(2, len(self.calls))
                self.assertNotEqual(
                    self.calls[0][3]["X-Redmine-Git-Host-Envelope"],
                    self.calls[1][3]["X-Redmine-Git-Host-Envelope"],
                )
                self.assertFalse(any(name.startswith(PREFIX) for name, _ in output[0]["headers"]))
                self.calls.clear()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("DELETE FROM git_host_connections")

    async def test_plugin_26th_row_and_changed_approval_fall_back_to_rails(self) -> None:
        self.insert(1)
        self.plugin_response = True
        gateway = self.gateway(1)
        output = await self.request(gateway)
        self.assertEqual(self.body(1), output[1]["body"])
        self.assertEqual(0, gateway.connections_index_owned_responses)
        self.assertEqual(1, len(self.calls))

        self.plugin_response = False
        self.second_digest_changes = True
        self.calls.clear()
        gateway = self.gateway(1)
        output = await self.request(gateway)
        self.assertEqual(self.body(1), output[1]["body"])
        self.assertEqual(0, gateway.connections_index_owned_responses)
        self.assertEqual(3, len(self.calls))

        self.calls.clear()
        self.second_digest_changes = False
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM git_host_connections")
        self.insert(26)
        gateway = self.gateway(26)
        output = await self.request(gateway)
        self.assertEqual(self.body(26), output[1]["body"])
        self.assertEqual(0, gateway.connections_index_owned_responses)
        self.assertEqual(1, len(self.calls))

    async def test_bad_approval_and_spoofed_header_never_own(self) -> None:
        self.insert(1)
        self.malformed_approval = True
        gateway = self.gateway(1)
        output = await self.request(gateway)
        self.assertEqual(self.body(1), output[1]["body"])
        self.assertEqual(0, gateway.connections_index_owned_responses)
        self.assertEqual(2, len(self.calls))
        self.calls.clear()
        output = await self.request(gateway, headers=[
            (b"host", HOST), (b"x-redmine-api-key", b"manager-key"),
            (PREFIX + b"preflight", b"forged"),
        ])
        self.assertEqual(400, output[0]["status"])
        self.assertEqual([], self.calls)
        output = await self.request(gateway, headers=[(b"host", HOST)])
        self.assertEqual(401, output[0]["status"])
        self.assertEqual([], self.calls)

    async def test_native_204_uses_one_callback_per_response(self) -> None:
        self.insert(1)
        self.native_204_calls = {1}
        gateway = self.gateway(1)
        output = await self.request(gateway)
        self.assertEqual(204, output[0]["status"])
        self.assertEqual(1, len(self.calls))
        self.assertEqual(0, gateway.connections_index_owned_responses)
        self.assertFalse(any(name.startswith(PREFIX) for name, _ in output[0]["headers"]))

        self.calls.clear()
        self.native_204_calls = {2}
        gateway = self.gateway(1)
        output = await self.request(gateway)
        self.assertEqual(204, output[0]["status"])
        self.assertEqual(2, len(self.calls))
        self.assertEqual(0, gateway.connections_index_owned_responses)
        self.assertFalse(any(name.startswith(PREFIX) for name, _ in output[0]["headers"]))


if __name__ == "__main__":
    unittest.main()
