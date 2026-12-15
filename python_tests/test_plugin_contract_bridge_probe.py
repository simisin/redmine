# SPDX-License-Identifier: GPL-2.0-or-later
"""Failure controls for the real first-party plugin bridge probe."""

from __future__ import annotations

import asyncio
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import plugin_contract_bridge_probe as bridge  # noqa: E402


def _response(status: int, body: bytes, *, private: bool = False) -> httpx.Response:
    headers: list[tuple[bytes, bytes]] = [(b"content-type", b"application/json")]
    if private:
        headers = [
            (bridge.ISSUE_STATUS_JSON_PREFLIGHT_HEADER, b"approved"),
            (bridge.ISSUE_STATUS_JSON_ANONYMOUS_ID_HEADER, b"7"),
            (bridge.ISSUE_STATUS_JSON_COUNT_HEADER, b"2"),
            (bridge.ISSUE_STATUS_JSON_DIGEST_HEADER, b"a" * 64),
            (b"cache-control", b"private, no-store"),
            (b"content-length", b"0"),
        ]
    return httpx.Response(status, headers=headers, content=body)


class OwnerControlsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.native = _response(200, b'{"issue_statuses":[]}')
        self.private = _response(204, b"", private=True)
        self.front = bridge.OwnerResult(200, self.native.content, (), 1)

    def test_positive_requires_real_private_approval_and_one_promotion(self) -> None:
        bridge.require_positive_owner_control(self.native, self.private, self.front)

        cases = [
            (self.native, _response(200, self.native.content), self.front),
            (self.native, self.private, bridge.OwnerResult(200, self.native.content, (), 0)),
            (self.native, self.private, bridge.OwnerResult(200, b"different", (), 1)),
            (self.native, _response(204, b""), self.front),
            (self.native, _response(204, b"unexpected", private=True), self.front),
            (self.native, self.private, bridge.OwnerResult(
                200, self.native.content,
                ((bridge.ISSUE_STATUS_JSON_PREFLIGHT_HEADER, b"approved"),), 1,
            )),
        ]
        for native, private, front in cases:
            with self.subTest(private_status=private.status_code, promotions=front.promotions):
                with self.assertRaises(bridge.ProbeError):
                    bridge.require_positive_owner_control(native, private, front)

    def test_loaded_fallback_requires_native_bytes_and_zero_promotions(self) -> None:
        ordinary = _response(200, self.native.content)
        bridge.require_loaded_fallback(ordinary, ordinary,
                                       bridge.OwnerResult(200, ordinary.content, (), 0))
        for private, front in (
            (ordinary, bridge.OwnerResult(200, ordinary.content, (), 1)),
            (ordinary, bridge.OwnerResult(200, b"different", (), 0)),
            (self.private, bridge.OwnerResult(200, ordinary.content, (), 0)),
        ):
            with self.subTest(private_status=private.status_code, promotions=front.promotions):
                with self.assertRaises(bridge.ProbeError):
                    bridge.require_loaded_fallback(ordinary, private, front)

    def test_owner_asgi_request_has_one_terminal_body_event(self) -> None:
        class App:
            issue_status_owned_responses = 1

            async def __call__(self, scope, receive, send):
                self.scope = scope
                self.first = await receive()
                await send({"type": "http.response.start", "status": 200, "headers": []})
                await send({"type": "http.response.body", "body": b"owned"})

        app = App()
        result = asyncio.run(bridge._owner_front(app))
        self.assertEqual(b"/issue_statuses.json", app.scope["raw_path"])
        self.assertEqual("https", app.scope["scheme"])
        self.assertEqual({"type": "http.request", "body": b"", "more_body": False},
                         app.first)
        self.assertEqual((200, b"owned", 1), (result.status, result.body,
                                                result.promotions))

    def test_wrong_token_positive_failure_reaches_top_level_exit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / "Gemfile.lock"
            lock.write_bytes(b"test-only")

            async def rejected(probe):
                self.assertTrue(probe.inject_wrong_token)
                bridge.require_positive_owner_control(
                    self.native, self.private,
                    bridge.OwnerResult(200, self.native.content, (), 0),
                )

            with mock.patch.object(bridge, "run_probe", rejected), \
                 mock.patch.object(bridge.Probe, "cleanup"), \
                 mock.patch("builtins.print") as output:
                status = bridge.main([
                    "--source", str(Path(__file__).resolve().parent.parent),
                    "--lock-file", str(lock), "--inject-wrong-token",
                ])
        self.assertEqual(2, status)
        self.assertIn("owner-positive-promotion", output.call_args.args[0])


class ScratchControlsTest(unittest.TestCase):
    def test_http_response_is_bounded_before_buffering(self) -> None:
        async def oversized(request):
            return httpx.Response(200, content=b"X" * (bridge.MAX_RESPONSE_BYTES + 1))

        async def exercise():
            async with httpx.AsyncClient(transport=httpx.MockTransport(oversized),
                                         base_url="https://redmine.example.test") as client:
                await bridge._request(client, "GET", "/too-large")

        with self.assertRaises(bridge.ProbeError):
            asyncio.run(exercise())

    def test_asgi_response_is_bounded_before_buffering(self) -> None:
        class Oversized:
            issue_status_owned_responses = 0

            async def __call__(self, scope, receive, send):
                await receive()
                await send({"type": "http.response.start", "status": 200, "headers": []})
                await send({"type": "http.response.body",
                            "body": b"X" * (bridge.MAX_RESPONSE_BYTES + 1)})

        with self.assertRaises(bridge.ProbeError):
            asyncio.run(bridge._owner_front(Oversized()))

    def test_backup_is_private_and_independent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.sqlite3"
            target = Path(directory) / "target.sqlite3"
            with sqlite3.connect(source) as database:
                database.execute("CREATE TABLE users (login TEXT)")
                database.executemany("INSERT INTO users VALUES (?)",
                                     [("jsmith",), ("someone",)])
            bridge._backup(source, target)
            self.assertTrue(bridge._mode_600(target))
            with sqlite3.connect(target) as database:
                database.execute("INSERT INTO users VALUES ('new')")
                self.assertEqual(3, database.execute(
                    "SELECT count(*) FROM users"
                ).fetchone()[0])
            with sqlite3.connect(source) as database:
                self.assertEqual(2, database.execute(
                    "SELECT count(*) FROM users"
                ).fetchone()[0])

    def test_log_creation_is_exclusive_and_private(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                                 Path(__file__).resolve())
            probe.root = Path(directory)
            with probe._log("stage") as output:
                output.write(b"private test content")
            self.assertTrue(bridge._mode_600(Path(directory) / "stage.raw"))
            with self.assertRaises(FileExistsError):
                probe._log("stage")

    def test_real_log_bytes_are_fully_redacted_and_scanned(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "stage.raw"
            bridge._private_file(raw, b"synthetic private log line\n")
            bridge._redact_and_scan(raw)
            masked = raw.with_suffix(".raw.masked")
            self.assertEqual(b"X" * raw.stat().st_size, masked.read_bytes())
            masked.write_bytes(b"A" + b"X" * (raw.stat().st_size - 1))
            with self.assertRaises(bridge.ProbeError):
                bridge._scan_redacted(masked, raw.stat().st_size)

    def test_expired_deadline_blocks_synchronous_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                                 Path(__file__).resolve())
            probe.root = Path(directory)
            probe.tree = Path(directory)
            probe.deadline = time.monotonic() - 1
            with mock.patch.object(bridge.subprocess, "run") as run:
                with self.assertRaises(bridge.ProbeError):
                    probe._run("late", ["true"])
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
