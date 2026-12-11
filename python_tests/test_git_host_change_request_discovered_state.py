# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline tests for a single discovered request's historical provider state."""

from __future__ import annotations

import copy
import time
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest import mock

from tools import git_host_change_request_discovered_state as command
from tools import git_host_change_request_readback as readback
from test_git_host_change_request_readback import FakeResponse, binding, provider_payload

SOURCE_RUN_ID = "12345678-1234-4234-8234-123456789abc"
RUN_ID = "87654321-1234-4234-8234-123456789abc"


class StoredBridge:
    def __init__(self, item: readback.Binding):
        self.item = item
        self.stored: dict | None = None
        self.calls: list[str] = []

    def __call__(
        self, operation: str, connection_id: int, source_run_id: str,
        run_id: str, number: int, *args: str, timeout: float = 60,
    ) -> dict:
        self.calls.append(operation)
        assert (connection_id, source_run_id, run_id, number) == (41, SOURCE_RUN_ID, RUN_ID, 7)
        digest = command.discovery_audit.binding_sha256(self.item)
        if operation == "lookup":
            assert args[-1] == digest
            if self.stored is None:
                return {"status": "eligible", "binding_sha256": digest}
            return {"status": "ready", "binding_sha256": digest,
                    "receipt": {**self.stored, "replayed": True}}
        if operation != "persist" or self.stored is not None:
            raise AssertionError("unexpected write")
        passed_digest, state, fetched_at, input_digest = args[-4:]
        assert passed_digest == digest
        assert input_digest == command.provider_input_sha256(
            self.item, SOURCE_RUN_ID, RUN_ID, 7, state, fetched_at,
        )
        checked_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        result_digest = command.result_sha256(
            input_digest, "missing", None, None, "missing_from_journal", checked_at,
        )
        self.stored = {
            "connection_id": connection_id, "discovery_run_id": source_run_id,
            "run_id": run_id, "number": number, "source": "provider_api",
            "coverage": "one_discovered_request", "provider_state": state,
            "provider_fetched_at": fetched_at, "journal_status": "missing",
            "journal_state": None, "journal_event_at": None,
            "comparison": "missing_from_journal", "checked_at": checked_at,
            "provider_input_sha256": input_digest, "result_sha256": result_digest,
            "authoritative": False, "persisted": True, "replayed": False,
        }
        return {"status": "ready", "binding_sha256": digest, "receipt": self.stored}


class DiscoveredStateTest(unittest.TestCase):
    def test_four_provider_detail_paths_persist_and_replay_without_another_get(self) -> None:
        expected_hosts = {
            "github": "api.github.com", "gitlab": "gitlab.example.test",
            "bitbucket": "api.bitbucket.org", "azure_devops": "dev.azure.com",
        }
        for provider in sorted(readback.PROVIDERS):
            with self.subTest(provider=provider):
                item = binding(provider)
                bridge = StoredBridge(item)
                fetch = mock.Mock(return_value=provider_payload(provider))
                token = mock.Mock(return_value="synthetic-token")
                result = command.discovered_state(
                    item, SOURCE_RUN_ID, RUN_ID, 7, bridge=bridge, fetch=fetch,
                    token_reader=token, binding_recheck=lambda: item,
                )
                self.assertEqual("missing_from_journal", result["comparison"])
                self.assertEqual("open", result["provider_state"])
                self.assertFalse(result["authoritative"])
                self.assertEqual(expected_hosts[provider], fetch.call_args.args[0])
                self.assertEqual(readback._request(item, 7, "synthetic-token")[1], fetch.call_args.args[1])
                self.assertLessEqual(fetch.call_args.kwargs["timeout"], 20)
                self.assertNotIn("Current", str(result))
                replay = command.discovered_state(
                    item, SOURCE_RUN_ID, RUN_ID, 7, bridge=bridge, fetch=fetch,
                    token_reader=token, binding_recheck=lambda: item,
                )
                self.assertTrue(replay["replayed"])
                self.assertEqual(result | {"replayed": True}, replay)
                fetch.assert_called_once()
                token.assert_called_once()
                self.assertEqual(["lookup", "persist", "lookup"], bridge.calls)

    def test_preflight_rejection_reads_no_token_or_provider(self) -> None:
        item = binding("github")
        fetch = mock.Mock()
        token = mock.Mock()
        with self.assertRaises(readback.ReadbackError):
            command.discovered_state(
                item, SOURCE_RUN_ID, RUN_ID, 7,
                bridge=lambda *_a, **_k: {"status": "unavailable"},
                fetch=fetch, token_reader=token, binding_recheck=lambda: item,
            )
        fetch.assert_not_called()
        token.assert_not_called()

    def test_binding_change_and_wrong_provider_identity_do_not_persist(self) -> None:
        item = binding("github")
        bridge = StoredBridge(item)
        with self.assertRaises(readback.ReadbackError):
            command.discovered_state(
                item, SOURCE_RUN_ID, RUN_ID, 7, bridge=bridge,
                fetch=lambda *_a, **_k: provider_payload("github"),
                token_reader=lambda _: "synthetic-token",
                binding_recheck=lambda: replace(item, token_file=item.token_file.with_name("changed")),
            )
        self.assertEqual(["lookup"], bridge.calls)
        bridge = StoredBridge(item)
        wrong = copy.deepcopy(provider_payload("github"))
        wrong["base"]["repo"]["id"] = 999
        with self.assertRaises(readback.ReadbackError):
            command.discovered_state(
                item, SOURCE_RUN_ID, RUN_ID, 7, bridge=bridge,
                fetch=lambda *_a, **_k: wrong,
                token_reader=lambda _: "synthetic-token", binding_recheck=lambda: item,
            )
        self.assertEqual(["lookup"], bridge.calls)

    def test_provider_failure_does_not_retry_or_persist(self) -> None:
        item = binding("github")
        bridge = StoredBridge(item)
        fetch = mock.Mock(side_effect=readback.ReadbackError("provider_unavailable"))
        with self.assertRaises(readback.ReadbackError) as caught:
            command.discovered_state(
                item, SOURCE_RUN_ID, RUN_ID, 7, bridge=bridge, fetch=fetch,
                token_reader=lambda _: "synthetic-token", binding_recheck=lambda: item,
            )
        self.assertEqual("provider_unavailable", caught.exception.code)
        fetch.assert_called_once()
        self.assertEqual(["lookup"], bridge.calls)

    def test_provider_rate_limit_and_server_error_do_not_retry_or_persist(self) -> None:
        item = binding("github")
        for status in (429, 503):
            with self.subTest(status=status):
                bridge = StoredBridge(item)
                connection = mock.Mock()
                connection.getresponse.return_value = FakeResponse(status=status)
                with (mock.patch.object(readback, "_public_ipv4", return_value="93.184.216.34"),
                      mock.patch.object(readback, "PinnedHTTPSConnection", return_value=connection)):
                    with self.assertRaises(readback.ReadbackError) as caught:
                        command.discovered_state(
                            item, SOURCE_RUN_ID, RUN_ID, 7, bridge=bridge,
                            token_reader=lambda _: "synthetic-token", binding_recheck=lambda: item,
                        )
                self.assertEqual("provider_unavailable", caught.exception.code)
                connection.request.assert_called_once()
                self.assertEqual(["lookup"], bridge.calls)

    def test_provider_error_at_total_deadline_is_timeout_without_persist(self) -> None:
        item = binding("github")
        bridge = StoredBridge(item)
        def delayed(*_args, **_kwargs):
            time.sleep(0.02)
            raise readback.ReadbackError("provider_unavailable")
        with mock.patch.object(command, "MAX_PASS_SECONDS", 0.01):
            with self.assertRaises(readback.ReadbackError) as caught:
                command.discovered_state(
                    item, SOURCE_RUN_ID, RUN_ID, 7, bridge=bridge, fetch=delayed,
                    token_reader=lambda _: "synthetic-token", binding_recheck=lambda: item,
                )
        self.assertEqual("timeout", caught.exception.code)
        self.assertEqual(["lookup"], bridge.calls)

    def test_late_bridge_failures_are_timeout_and_early_failures_keep_their_code(self) -> None:
        item = binding("github")
        token = mock.Mock(return_value="synthetic-token")
        fetch = mock.Mock(return_value=provider_payload("github"))

        def late_lookup(*_args, **_kwargs):
            time.sleep(0.02)
            raise readback.ReadbackError("bridge_failed")

        with mock.patch.object(command, "MAX_PASS_SECONDS", 0.01):
            with self.assertRaises(readback.ReadbackError) as caught:
                command.discovered_state(
                    item, SOURCE_RUN_ID, RUN_ID, 7, bridge=late_lookup, fetch=fetch,
                    token_reader=token, binding_recheck=lambda: item,
                )
        self.assertEqual("timeout", caught.exception.code)
        token.assert_not_called()
        fetch.assert_not_called()

        operations: list[str] = []

        def late_persist(operation, *_args, **_kwargs):
            operations.append(operation)
            if operation == "lookup":
                return {"status": "eligible", "binding_sha256": command.discovery_audit.binding_sha256(item)}
            time.sleep(0.06)
            raise readback.ReadbackError("bridge_failed")

        with mock.patch.object(command, "MAX_PASS_SECONDS", 0.05):
            with self.assertRaises(readback.ReadbackError) as caught:
                command.discovered_state(
                    item, SOURCE_RUN_ID, RUN_ID, 7, bridge=late_persist, fetch=fetch,
                    token_reader=token, binding_recheck=lambda: item,
                )
        self.assertEqual("timeout", caught.exception.code)
        self.assertEqual(["lookup", "persist"], operations)
        fetch.assert_called_once()

        def early_failure(*_args, **_kwargs):
            raise readback.ReadbackError("bridge_failed")

        with self.assertRaises(readback.ReadbackError) as caught:
            command.discovered_state(
                item, SOURCE_RUN_ID, RUN_ID, 7, bridge=early_failure, fetch=fetch,
                token_reader=token, binding_recheck=lambda: item,
            )
        self.assertEqual("bridge_failed", caught.exception.code)
        fetch.assert_called_once()

    def test_tampered_replay_receipt_is_rejected(self) -> None:
        item = binding("github")
        bridge = StoredBridge(item)
        command.discovered_state(
            item, SOURCE_RUN_ID, RUN_ID, 7, bridge=bridge,
            fetch=lambda *_a, **_k: provider_payload("github"),
            token_reader=lambda _: "synthetic-token", binding_recheck=lambda: item,
        )
        assert bridge.stored is not None
        bridge.stored["journal_status"] = "observed"
        with self.assertRaises(readback.ReadbackError):
            command.discovered_state(
                item, SOURCE_RUN_ID, RUN_ID, 7, bridge=bridge,
                fetch=lambda *_a, **_k: self.fail("unexpected GET"),
                token_reader=lambda _: self.fail("unexpected token read"), binding_recheck=lambda: item,
            )

    def test_cli_requires_canonical_ids_and_two_explicit_flags(self) -> None:
        item = binding("github")
        argv = ["command", "--config", "/unused/binding", "--connection-id", "041",
                "--discovery-run-id", SOURCE_RUN_ID, "--number", "7", "--run-id", RUN_ID,
                "--fetch", "--persist"]
        with mock.patch("sys.argv", argv), mock.patch.object(readback, "read_config", return_value=item):
            self.assertEqual(2, command.main())
