# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline tests for bounded historical discovery persistence."""

from __future__ import annotations

import unittest
import time
import io
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import datetime, timezone
from unittest import mock

from tools import git_host_change_request_discovery_snapshot as audit
from tools import git_host_change_request_discover as discover
from tools import git_host_change_request_readback as readback
from test_git_host_change_request_discover import bounded_page, detail, list_payload, metadata, terminal_detail
from test_git_host_change_request_readback import binding

RUN_ID = "12345678-1234-4234-8234-123456789abc"


class StoredBridge:
    def __init__(self, item: readback.Binding):
        self.item = item
        self.stored: dict | None = None
        self.calls: list[str] = []

    def __call__(self, command: str, connection_id: int, run_id: str, *args: str, timeout: float = 60) -> dict:
        self.calls.append(command)
        if connection_id != self.item.connection_id or run_id != RUN_ID:
            raise AssertionError("unexpected identity")
        if command == "lookup":
            if self.stored is None:
                return {"status": "missing"}
            if args[-2:] != (self.stored["receipt"]["requested_state"], self.stored["binding_sha256"]):
                raise readback.ReadbackError("binding_mismatch")
            return {"status": "ready", "binding_sha256": self.stored["binding_sha256"],
                    "receipt": {**self.stored["receipt"], "replayed": True}}
        if command != "persist" or self.stored is not None:
            raise AssertionError("unexpected write")
        state, raw_listed, checked_at, digest, encoded, result_digest = args[-6:]
        listed = int(raw_listed)
        rows = [] if not encoded else [part.split(":") for part in encoded.split(",")]
        parsed = [(int(ordinal), int(number), present == "1") for ordinal, number, present in rows]
        assert digest == audit.binding_sha256(self.item)
        assert result_digest == audit.result_sha256(self.item, RUN_ID, state, listed, checked_at, parsed)
        receipt = {
            "connection_id": connection_id, "run_id": run_id,
            "requested_state": state,
            "coverage": "first_page_only" if state == "open" else "first_provider_filter_page_only",
            "provider_checked_at": checked_at,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "provider_page_listed_count": listed, "provider_page_full": listed == 10,
            "count": len(parsed),
            "requests": [{"ordinal": ordinal, "number": number, "journal_event_present": present}
                         for ordinal, number, present in parsed],
            "possible_missing_event_numbers": [number for _, number, present in parsed if not present],
            "authoritative": False, "persisted": True, "replayed": False,
        }
        self.stored = {"binding_sha256": digest, "receipt": receipt}
        return {"status": "ready", **self.stored}


class StoredBridgeTwo:
    def __init__(self, item: readback.Binding):
        self.item = item
        self.stored: dict | None = None
        self.calls: list[str] = []

    def __call__(self, command: str, connection_id: int, run_id: str, *args: str, timeout: float = 60) -> dict:
        self.calls.append(command)
        assert connection_id == self.item.connection_id and run_id == RUN_ID
        if command == "lookup":
            assert args[-3:] == ("open", audit.binding_sha256(self.item), "2")
            if self.stored is None:
                return {"status": "missing"}
            return {"status": "ready", "binding_sha256": self.stored["binding_sha256"],
                    "receipt": {**self.stored["receipt"], "replayed": True}}
        assert command == "persist" and self.stored is None
        state, first, checked_at, digest, encoded, result_digest, mode, second, continuation_digest = args[-9:]
        assert state == "open" and mode == "2" and digest == audit.binding_sha256(self.item)
        rows = [part.split(":") for part in encoded.split(",")]
        parsed = [(int(ordinal), int(number), present == "1") for ordinal, number, present in rows]
        assert result_digest == audit.result_sha256_two(
            self.item, RUN_ID, int(first), int(second), continuation_digest, checked_at, parsed
        )
        receipt = {
            "connection_id": connection_id, "run_id": run_id, "requested_state": state,
            "coverage": "bounded_two_provider_pages_only", "provider_checked_at": checked_at,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "provider_page_listed_count": int(first), "provider_page_full": int(first) == 10,
            "second_page_listed_count": int(second),
            "second_page_request_sha256": continuation_digest,
            "count": len(parsed),
            "requests": [{"ordinal": ordinal, "number": number, "journal_event_present": present}
                         for ordinal, number, present in parsed],
            "possible_missing_event_numbers": [number for _, number, present in parsed if not present],
            "authoritative": False, "persisted": True, "replayed": False,
        }
        self.stored = {"binding_sha256": digest, "receipt": receipt}
        return {"status": "ready", **self.stored}


def fake_discovery(item: readback.Binding, rows: list[tuple[int, int, bool]], listed: int, state: str):
    def run(_binding: readback.Binding, *, pages: int, state: str, capture_pages: list[dict]) -> dict:
        assert pages == 1
        assert _binding == item
        capture_pages.append({"listed_count": listed, "rows": rows})
        result = {
            "connection_id": item.connection_id, "source": "provider_api",
            "coverage": "first_page_only" if state == "open" else "first_provider_filter_page_only",
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "requests": [{"number": number, "journal_event_present": present} for _, number, present in rows],
            "possible_missing_event_numbers": [number for _, number, present in rows if not present],
            "authoritative": False, "persisted": False,
        }
        if state == "open":
            result["verified_open"] = len(rows)
        else:
            result.update({"requested_state": state, "listed_terminal": listed,
                           f"verified_{state}": len(rows)})
        return result
    return run


class DiscoverySnapshotTest(unittest.TestCase):
    def test_two_page_cli_refuses_noncanonical_id_and_terminal_state_before_config(self) -> None:
        for state, connection_id in (("open", "041"), ("open", "0"),
                                     ("open", "9" * 1000), ("closed", "41")):
            with self.subTest(state=state, connection_id=connection_id[:20]):
                stdout, stderr = io.StringIO(), io.StringIO()
                with (mock.patch("sys.argv", ["discovery_snapshot", "--config", "/private/config.json",
                                             "--connection-id", connection_id, "--state", state,
                                             "--pages", "2", "--run-id", RUN_ID,
                                             "--fetch", "--persist"]),
                      mock.patch.object(readback, "read_config") as config,
                      redirect_stdout(stdout), redirect_stderr(stderr)):
                    self.assertEqual(2, audit.main())
                config.assert_not_called()
                self.assertEqual("", stdout.getvalue())
                self.assertIn('"code":"argument_invalid"', stderr.getvalue())

    def test_two_page_injected_discovery_refuses_before_bridge_or_provider(self) -> None:
        item = binding("github")
        bridge, injected, recheck = mock.Mock(), mock.Mock(), mock.Mock()
        with self.assertRaises(readback.ReadbackError) as caught:
            audit.discovery_snapshot(item, "open", RUN_ID, pages=2, bridge=bridge,
                                     discover_page=injected, binding_recheck=recheck)
        self.assertEqual("argument_invalid", caught.exception.code)
        bridge.assert_not_called()
        injected.assert_not_called()
        recheck.assert_not_called()

    def test_two_page_digest_matches_ruby_golden_vector(self) -> None:
        self.assertEqual(
            "60dc38de096ba49298a3244c4fce40a557828b88accf7678e96e698afcda314e",
            audit.result_sha256_two(binding("github"), RUN_ID, 10, 1, "a" * 64,
                                    "2026-12-11T00:00:00Z", [(i, i + 1, False) for i in range(11)]),
        )

    def test_two_page_audit_persists_four_hosts_and_replays_without_provider_io(self) -> None:
        for provider in sorted(readback.PROVIDERS):
            with self.subTest(provider=provider):
                item = binding(provider)
                bridge = StoredBridgeTwo(item)
                first = bounded_page(provider, list(range(1, 11)), 1, next_page=2)
                second = bounded_page(provider, [11, 12], 2)
                if provider == "bitbucket":
                    first["next"] = first["next"].replace("page=2", "page=opaque_cursor_ABC=")
                lists = mock.Mock(side_effect=[first, second, first])

                def inner_bridge(*args, **_kwargs):
                    numbers = [int(value) for value in args[2].split(",")] if args[0] == "observed" else None
                    return metadata(item, [number for number in numbers if number % 2 == 0] if numbers is not None else None)

                def fetch_detail(_host, path, _headers, **_kwargs):
                    return detail(provider, int(path.split("?")[0].split("/")[-1]))

                with (mock.patch.object(discover, "_bridge", side_effect=inner_bridge),
                      mock.patch.object(readback, "_read_token", return_value="synthetic-token") as token,
                      mock.patch.object(readback, "fetch_json_value", lists),
                      mock.patch.object(readback, "fetch_json", side_effect=fetch_detail) as details):
                    created = audit.discovery_snapshot(
                        item, "open", RUN_ID, pages=2, bridge=bridge, binding_recheck=lambda: item
                    )
                    replayed = audit.discovery_snapshot(
                        item, "open", RUN_ID, pages=2, bridge=bridge, binding_recheck=lambda: item
                    )
                self.assertEqual("bounded_two_provider_pages_only", created["coverage"])
                self.assertEqual([10, 2], [created["provider_page_listed_count"], created["second_page_listed_count"]])
                self.assertEqual(list(range(12)), [row["ordinal"] for row in created["requests"]])
                self.assertEqual(12, created["count"])
                self.assertFalse(created["authoritative"])
                self.assertTrue(replayed["replayed"])
                self.assertEqual(created["requests"], replayed["requests"])
                self.assertEqual(["lookup", "persist", "lookup", "lookup"], bridge.calls)
                self.assertEqual(3, lists.call_count)
                self.assertEqual(12, details.call_count)
                token.assert_called_once()
                if provider == "bitbucket":
                    self.assertIn("page=opaque_cursor_ABC=", lists.call_args_list[1].args[1])

    def test_two_page_audit_rejects_missing_second_page_and_recheck_drift(self) -> None:
        item = binding("github")
        for first, second, rechecked in (
            (list_payload("github", [7]), None, None),
            (list_payload("github", list(range(1, 11))), list_payload("github", [11]),
             list_payload("github", list(range(1, 10)) + [21])),
        ):
            bridge = StoredBridgeTwo(item)
            lists = [first] if second is None else [first, second, rechecked]
            with (mock.patch.object(discover, "_bridge", side_effect=lambda *args, **kwargs:
                                    metadata(item, [] if args[0] == "observed" else None)),
                  mock.patch.object(readback, "_read_token", return_value="synthetic-token"),
                  mock.patch.object(readback, "fetch_json_value", side_effect=lists),
                  mock.patch.object(readback, "fetch_json", side_effect=lambda _, path, __, **kwargs:
                                    detail("github", int(path.split("/")[-1])))):
                with self.assertRaises(readback.ReadbackError):
                    audit.discovery_snapshot(item, "open", RUN_ID, pages=2, bridge=bridge,
                                             binding_recheck=lambda: item)
            self.assertEqual(["lookup"], bridge.calls)

    def test_two_page_full_capacity_stays_at_twenty_details_and_three_lists(self) -> None:
        item = binding("github")
        bridge = StoredBridgeTwo(item)
        first = list_payload("github", list(range(1, 11)))
        second = list_payload("github", list(range(11, 21)))
        lists = mock.Mock(side_effect=[first, second, first])
        details = mock.Mock(side_effect=lambda _host, path, _headers, **_kwargs:
                            detail("github", int(path.split("/")[-1])))
        with (mock.patch.object(discover, "_bridge", side_effect=lambda *args, **_kwargs:
                                metadata(item, [] if args[0] == "observed" else None)),
              mock.patch.object(readback, "_read_token", return_value="synthetic-token"),
              mock.patch.object(readback, "fetch_json_value", lists),
              mock.patch.object(readback, "fetch_json", details)):
            receipt = audit.discovery_snapshot(item, "open", RUN_ID, pages=2, bridge=bridge,
                                               binding_recheck=lambda: item)
        self.assertEqual(20, receipt["count"])
        self.assertEqual(3, lists.call_count)
        self.assertEqual(20, details.call_count)
        self.assertEqual(23, lists.call_count + details.call_count)

    def test_two_page_duplicate_and_provider_failure_leave_no_run(self) -> None:
        item = binding("github")
        first = list_payload("github", list(range(1, 11)))
        for second in (list_payload("github", [10]), readback.ReadbackError("provider_unavailable")):
            with self.subTest(second=type(second).__name__):
                bridge = StoredBridgeTwo(item)
                with (mock.patch.object(discover, "_bridge", side_effect=lambda *args, **_kwargs:
                                        metadata(item, [] if args[0] == "observed" else None)),
                      mock.patch.object(readback, "_read_token", return_value="synthetic-token"),
                      mock.patch.object(readback, "fetch_json_value", side_effect=[first, second]),
                      mock.patch.object(readback, "fetch_json", side_effect=lambda _host, path, _headers, **_kwargs:
                                        detail("github", int(path.split("/")[-1])))):
                    with self.assertRaises(readback.ReadbackError):
                        audit.discovery_snapshot(item, "open", RUN_ID, pages=2, bridge=bridge,
                                                 binding_recheck=lambda: item)
                self.assertEqual(["lookup"], bridge.calls)

    def test_two_page_provider_error_at_total_deadline_is_timeout_without_persist(self) -> None:
        item = binding("github")
        bridge = StoredBridgeTwo(item)

        def expired(*_args, **_kwargs):
            time.sleep(0.02)
            raise readback.ReadbackError("provider_unavailable")

        with (mock.patch.object(audit, "MAX_PASS_SECONDS", 0.01),
              mock.patch.object(discover, "_bridge", return_value=metadata(item)),
              mock.patch.object(readback, "_read_token", return_value="synthetic-token"),
              mock.patch.object(readback, "fetch_json_value", side_effect=expired)):
            with self.assertRaises(readback.ReadbackError) as caught:
                audit.discovery_snapshot(item, "open", RUN_ID, pages=2, bridge=bridge,
                                         binding_recheck=lambda: item)
        self.assertEqual("timeout", caught.exception.code)
        self.assertEqual(["lookup"], bridge.calls)

    def test_bounded_discovery_passes_remaining_budget_to_every_inner_operation(self) -> None:
        item = binding("github")
        def drive_callbacks(_binding, **kwargs):
            kwargs["binding_bridge"](item.connection_id)
            kwargs["fetch_list"]("api.github.com", "/list", {})
            kwargs["fetch_detail"]("api.github.com", "/detail", {})
            kwargs["observed_bridge"](item.connection_id, [7])
            kwargs["binding_bridge"](item.connection_id)
            return {"finished": True}
        with (mock.patch.object(discover, "discover", side_effect=drive_callbacks),
              mock.patch.object(discover, "_bridge", return_value={}) as inner_bridge,
              mock.patch.object(readback, "fetch_json_value", return_value=[]) as list_get,
              mock.patch.object(readback, "fetch_json", return_value={}) as detail_get):
            remaining = mock.Mock(side_effect=[100, 80, 10, 5, 2])
            confirm = mock.Mock()
            self.assertEqual({"finished": True}, audit._bounded_discover(
                item, "open", [], remaining, confirm_binding=confirm,
            ))
            self.assertEqual(2, confirm.call_count)
            self.assertEqual([
                mock.call("binding", "41", timeout=60),
                mock.call("observed", "41", "7", timeout=5),
                mock.call("binding", "41", timeout=2),
            ], inner_bridge.call_args_list)
            list_get.assert_called_once_with("api.github.com", "/list", {}, timeout=20)
            detail_get.assert_called_once_with("api.github.com", "/detail", {}, timeout=10)

    def test_cumulative_discovery_budget_expires_before_another_provider_get_or_persist(self) -> None:
        item = binding("github")
        bridge = StoredBridge(item)
        def slow_bridge(*_args, **_kwargs):
            time.sleep(0.02)
            return {}
        def slow_list(*_args, **_kwargs):
            time.sleep(0.02)
            return []
        def drive_callbacks(_binding, **kwargs):
            kwargs["binding_bridge"](item.connection_id)
            kwargs["fetch_list"]("api.github.com", "/fixed", {})
            kwargs["fetch_detail"]("api.github.com", "/fixed", {})
            raise AssertionError("the detail request must not start")
        with (mock.patch.object(audit, "MAX_PASS_SECONDS", 0.03),
              mock.patch.object(discover, "discover", side_effect=drive_callbacks),
              mock.patch.object(discover, "_bridge", side_effect=slow_bridge) as inner_bridge,
              mock.patch.object(readback, "fetch_json_value", side_effect=slow_list) as list_get,
              mock.patch.object(readback, "fetch_json") as detail_get):
            with self.assertRaises(readback.ReadbackError) as caught:
                audit.discovery_snapshot(item, "open", RUN_ID, bridge=bridge, binding_recheck=lambda: item)
            self.assertEqual("timeout", caught.exception.code)
            self.assertEqual(["lookup"], bridge.calls)
            inner_bridge.assert_called_once()
            list_get.assert_called_once()
            detail_get.assert_not_called()

    def test_provider_error_at_total_deadline_is_reported_as_timeout_without_persist(self) -> None:
        item = binding("github")
        bridge = StoredBridge(item)
        def expired(_binding, **_kwargs):
            time.sleep(0.02)
            raise readback.ReadbackError("provider_unavailable")
        with mock.patch.object(audit, "MAX_PASS_SECONDS", 0.01):
            with self.assertRaises(readback.ReadbackError) as caught:
                audit.discovery_snapshot(item, "open", RUN_ID, bridge=bridge,
                                         discover_page=expired, binding_recheck=lambda: item)
        self.assertEqual("timeout", caught.exception.code)
        self.assertEqual(["lookup"], bridge.calls)

    def test_persists_and_replays_original_order_for_four_hosts(self) -> None:
        for provider in sorted(readback.PROVIDERS):
            with self.subTest(provider=provider):
                item = binding(provider)
                bridge = StoredBridge(item)
                rows = [(0, 9, False), (2, 7, True)]
                source = mock.Mock(side_effect=fake_discovery(item, rows, 3, "merged"))
                created = audit.discovery_snapshot(
                    item, "merged", RUN_ID, bridge=bridge, discover_page=source,
                    binding_recheck=lambda: item,
                )
                self.assertEqual([9], created["possible_missing_event_numbers"])
                self.assertEqual([0, 2], [row["ordinal"] for row in created["requests"]])
                self.assertEqual(3, created["provider_page_listed_count"])
                self.assertFalse(created["provider_page_full"])
                self.assertFalse(created["authoritative"])
                replayed = audit.discovery_snapshot(
                    item, "merged", RUN_ID, bridge=bridge, discover_page=source,
                    binding_recheck=lambda: item,
                )
                self.assertTrue(replayed["replayed"])
                self.assertEqual(created["requests"], replayed["requests"])
                source.assert_called_once()
                self.assertEqual(["lookup", "persist", "lookup", "lookup"], bridge.calls)

    def test_full_terminal_page_can_have_no_selected_requests(self) -> None:
        item = binding("github")
        bridge = StoredBridge(item)
        result = audit.discovery_snapshot(
            item, "merged", RUN_ID, bridge=bridge,
            discover_page=fake_discovery(item, [], 10, "merged"), binding_recheck=lambda: item,
        )
        self.assertEqual(10, result["provider_page_listed_count"])
        self.assertTrue(result["provider_page_full"])
        self.assertEqual([], result["requests"])
        self.assertEqual("first_provider_filter_page_only", result["coverage"])

    def test_binding_change_and_result_mismatch_emit_no_persist(self) -> None:
        item = binding("github")
        bridge = StoredBridge(item)
        with self.assertRaises(readback.ReadbackError):
            audit.discovery_snapshot(
                item, "open", RUN_ID, bridge=bridge,
                discover_page=fake_discovery(item, [(0, 7, False)], 1, "open"),
                binding_recheck=lambda: replace(item, repository_path="other/repo"),
            )
        self.assertEqual(["lookup"], bridge.calls)

        bridge = StoredBridge(item)
        bad = fake_discovery(item, [(0, 7, False)], 1, "open")
        def mismatch(*args, **kwargs):
            result = bad(*args, **kwargs)
            result["requests"] = []
            return result
        with self.assertRaises(readback.ReadbackError):
            audit.discovery_snapshot(item, "open", RUN_ID, bridge=bridge,
                                     discover_page=mismatch, binding_recheck=lambda: item)
        self.assertEqual(["lookup"], bridge.calls)

    def test_actual_discovery_capture_preserves_terminal_provider_positions(self) -> None:
        for provider in sorted(readback.PROVIDERS):
            with self.subTest(provider=provider):
                item = binding(provider)
                pages: list[dict] = []
                listed = list_payload(provider, [7, 8])
                def detail(_host: str, path: str, _headers: dict) -> dict:
                    number = int(path.split("?")[0].split("/")[-1])
                    requested = "closed" if provider == "github" and number == 7 else "merged"
                    return terminal_detail(provider, number, requested)
                def metadata(observed=None):
                    result = {
                        "status": "ready", "connection_id": item.connection_id,
                        "project_id": item.project_id, "provider": item.provider,
                        "provider_instance": item.provider_instance,
                        "external_repository_id": item.external_repository_id,
                    }
                    if observed is not None:
                        result["observed_numbers"] = observed
                    return result
                result = discover.discover(
                    item, state="merged", capture_pages=pages,
                    binding_bridge=lambda _: metadata(),
                    observed_bridge=lambda _, numbers: metadata(numbers),
                    fetch_list=lambda *_: listed, fetch_detail=detail,
                    token_reader=lambda _: "synthetic-token",
                )
                expected = [8] if provider == "github" else [7, 8]
                self.assertEqual(expected, [row["number"] for row in result["requests"]])
                self.assertEqual(2, pages[0]["listed_count"])
                expected_rows = [(1, 8, True)] if provider == "github" else [(0, 7, True), (1, 8, True)]
                self.assertEqual(expected_rows, pages[0]["rows"])
