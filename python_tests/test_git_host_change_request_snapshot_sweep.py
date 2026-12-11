# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline tests for a bounded sweep of existing provider snapshot runs."""

from __future__ import annotations

import copy
import io
import json
import os
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tools import git_host_change_request_readback as readback
from tools import git_host_change_request_snapshot_sweep as sweep
from tools.git_host_sync_worker import SyncError
from test_git_host_change_request_readback import binding


FIRST_ID = "12345678-1234-4234-8234-123456789abc"
SECOND_ID = "87654321-1234-4234-8234-123456789abc"
EVENT_AT = "2026-12-11T00:00:00.000000Z"


def receipt(item: readback.Binding, run_id: str, after: int, numbers: list[int], *,
            has_more: bool = False, replayed: bool = False) -> dict[str, object]:
    rows = [
        {"number": number, "provider_state": "open", "journal_status": "observed",
         "journal_state": "open", "journal_event_at": EVENT_AT, "comparison": "same"}
        for number in numbers
    ]
    return {
        "connection_id": item.connection_id, "run_id": run_id,
        "coverage": "journal_known_page", "after_number": after,
        "has_more": has_more, "next_after_number": numbers[-1] if has_more else None,
        "checked_at": EVENT_AT, "count": len(rows), "requests": rows,
        "possible_missed_state_transition_numbers": [],
        "authoritative": False, "persisted": True, "replayed": replayed,
    }


class SweepTest(unittest.TestCase):
    def test_four_provider_two_page_sweep_uses_only_checked_numeric_cursor(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                item = binding(provider)
                calls = []

                def run(config: Path, connection_id: int, after: int, run_id: str,
                        timeout: float) -> dict[str, object]:
                    calls.append((config, connection_id, after, run_id, timeout))
                    if len(calls) == 1:
                        return receipt(item, FIRST_ID, 0, list(range(1, 11)), has_more=True)
                    return receipt(item, SECOND_ID, 10, [11, 12])

                result = sweep.sweep(
                    item, Path("/private/binding.json"), 0, FIRST_ID, SECOND_ID,
                    page_runner=run, binding_recheck=lambda: item,
                )
                self.assertEqual([(0, FIRST_ID), (10, SECOND_ID)], [(c[2], c[3]) for c in calls])
                self.assertTrue(all(0 < c[4] <= 300 for c in calls))
                self.assertEqual(12, sum(page["count"] for page in result["receipts"]))
                self.assertEqual("at_most_two_journal_known_pages", result["coverage"])
                self.assertFalse(result["has_more"])
                self.assertIsNone(result["next_after_number"])
                self.assertIs(result["authoritative"], False)
                self.assertNotIn("token", json.dumps(result))

    def test_terminal_first_page_does_not_use_second_id(self) -> None:
        item = binding("github")
        run = mock.Mock(return_value=receipt(item, FIRST_ID, 4, [7, 8]))
        result = sweep.sweep(item, Path("/private/binding.json"), 4, FIRST_ID, SECOND_ID,
                             page_runner=run, binding_recheck=lambda: item)
        self.assertEqual(1, run.call_count)
        self.assertEqual(1, len(result["receipts"]))
        self.assertIsNone(result["next_after_number"])

    def test_second_page_continuation_and_empty_second_page_refusal(self) -> None:
        item = binding("gitlab")
        first = receipt(item, FIRST_ID, 0, list(range(1, 11)), has_more=True)
        second = receipt(item, SECOND_ID, 10, list(range(11, 21)), has_more=True)
        result = sweep.sweep(item, Path("/private/binding.json"), 0, FIRST_ID, SECOND_ID,
                             page_runner=mock.Mock(side_effect=[first, second]), binding_recheck=lambda: item)
        self.assertTrue(result["has_more"])
        self.assertEqual(20, result["next_after_number"])
        for invalid in (receipt(item, SECOND_ID, 10, []), receipt(item, SECOND_ID, 10, [10])):
            with self.subTest(invalid=invalid["requests"]):
                with self.assertRaises(readback.ReadbackError):
                    sweep.sweep(item, Path("/private/binding.json"), 0, FIRST_ID, SECOND_ID,
                                page_runner=mock.Mock(side_effect=[first, invalid]),
                                binding_recheck=lambda: item)

    def test_crash_retry_replays_first_then_second_without_changing_ids(self) -> None:
        item = binding("bitbucket")
        stored = {}
        fail_second = True
        calls = []

        def run(_config: Path, _connection_id: int, after: int, run_id: str,
                _timeout: float) -> dict[str, object]:
            nonlocal fail_second
            calls.append((after, run_id))
            if run_id in stored:
                return {**stored[run_id], "replayed": True}
            if run_id == SECOND_ID and fail_second:
                fail_second = False
                raise readback.ReadbackError("snapshot_failed")
            value = receipt(item, run_id, after, list(range(1, 11)) if after == 0 else [11],
                            has_more=after == 0)
            stored[run_id] = value
            return value

        for attempt in range(3):
            if attempt == 0:
                with self.assertRaises(readback.ReadbackError):
                    sweep.sweep(item, Path("/private/binding.json"), 0, FIRST_ID, SECOND_ID,
                                page_runner=run, binding_recheck=lambda: item)
            else:
                result = sweep.sweep(item, Path("/private/binding.json"), 0, FIRST_ID, SECOND_ID,
                                     page_runner=run, binding_recheck=lambda: item)
                self.assertEqual([True, attempt == 2], [part["replayed"] for part in result["receipts"]])
        self.assertEqual([(0, FIRST_ID), (10, SECOND_ID)] * 3, calls)
        self.assertEqual(2, len(stored))

    def test_late_second_commit_after_timeout_recovers_with_same_ids(self) -> None:
        item = binding("gitlab")
        saved = {}
        second_attempts = 0
        provider_reads = 0

        def run(_config: Path, _connection_id: int, after: int, run_id: str,
                _timeout: float) -> dict[str, object]:
            nonlocal second_attempts, provider_reads
            if run_id in saved:
                return {**saved[run_id], "replayed": True}
            if run_id == FIRST_ID:
                provider_reads += 10
                saved[run_id] = receipt(item, run_id, after, list(range(1, 11)), has_more=True)
                return saved[run_id]
            second_attempts += 1
            if second_attempts == 1:
                provider_reads += 1
                raise readback.ReadbackError("timeout")
            raise readback.ReadbackError("snapshot_failed")

        for expected in ("timeout", "snapshot_failed"):
            with self.assertRaises(readback.ReadbackError) as context:
                sweep.sweep(item, Path("/private/binding.json"), 0, FIRST_ID, SECOND_ID,
                            page_runner=run, binding_recheck=lambda: item)
            self.assertEqual(expected, context.exception.code)
        self.assertEqual(11, provider_reads)
        self.assertEqual(1, len(saved))
        saved[SECOND_ID] = receipt(item, SECOND_ID, 10, [11])
        result = sweep.sweep(item, Path("/private/binding.json"), 0, FIRST_ID, SECOND_ID,
                             page_runner=run, binding_recheck=lambda: item)
        self.assertEqual([True, True], [page["replayed"] for page in result["receipts"]])
        self.assertEqual(11, provider_reads)
        self.assertEqual(2, len(saved))

    def test_invalid_receipt_or_binding_swap_stops_before_second_child(self) -> None:
        item = binding("azure_devops")
        valid = receipt(item, FIRST_ID, 0, list(range(1, 11)), has_more=True)
        mutations = []
        for key, value in (("connection_id", item.connection_id + 1), ("run_id", SECOND_ID),
                           ("after_number", 1), ("coverage", "first_page_only"),
                           ("authoritative", True), ("next_after_number", 9)):
            changed = copy.deepcopy(valid)
            changed[key] = value
            mutations.append(changed)
        changed = copy.deepcopy(valid)
        changed["requests"][0]["number"] = 10
        mutations.append(changed)
        for invalid in mutations:
            with self.subTest(invalid=invalid):
                runner = mock.Mock(return_value=invalid)
                with self.assertRaises(readback.ReadbackError):
                    sweep.sweep(item, Path("/private/binding.json"), 0, FIRST_ID, SECOND_ID,
                                page_runner=runner, binding_recheck=lambda: item)
                self.assertEqual(1, runner.call_count)
        runner = mock.Mock(return_value=valid)
        changed_binding = replace(item, repository_path="example/renamed")
        with self.assertRaises(readback.ReadbackError) as context:
            sweep.sweep(item, Path("/private/binding.json"), 0, FIRST_ID, SECOND_ID,
                        page_runner=runner, binding_recheck=lambda: changed_binding)
        self.assertEqual("binding_mismatch", context.exception.code)
        self.assertEqual(1, runner.call_count)

    def test_first_failure_does_not_start_second_and_deadline_error_is_normalized(self) -> None:
        item = binding("github")
        runner = mock.Mock(side_effect=readback.ReadbackError("provider_unavailable"))
        with self.assertRaises(readback.ReadbackError) as context:
            sweep.sweep(item, Path("/private/binding.json"), 0, FIRST_ID, SECOND_ID,
                        page_runner=runner, binding_recheck=lambda: item)
        self.assertEqual("provider_unavailable", context.exception.code)
        self.assertEqual(1, runner.call_count)
        with mock.patch.object(sweep, "MAX_SWEEP_SECONDS", 0.01):
            def delayed(*_args: object) -> dict[str, object]:
                time.sleep(0.02)
                raise readback.ReadbackError("provider_unavailable")

            with self.assertRaises(readback.ReadbackError) as context:
                sweep.sweep(item, Path("/private/binding.json"), 0, FIRST_ID, SECOND_ID,
                            page_runner=delayed, binding_recheck=lambda: item)
        self.assertEqual("timeout", context.exception.code)

    def test_child_command_is_fixed_and_refuses_bad_output_or_timeout(self) -> None:
        item = binding("github")
        expected = receipt(item, FIRST_ID, 0, [1])
        with mock.patch.object(sweep, "run_bounded", return_value=(0, json.dumps(expected).encode() + b"\n")) as run:
            result = sweep._run_page(Path("/private/binding.json"), item.connection_id, 0, FIRST_ID, 12.5)
        self.assertEqual(expected, result)
        argv = run.call_args.args[0]
        self.assertEqual(str(sweep.CHILD), argv[1])
        self.assertEqual(["--connection-id", str(item.connection_id), "--after-number", "0"], argv[4:8])
        self.assertEqual(["--fetch", "--persist"], argv[-2:])
        self.assertEqual(12.5, run.call_args.kwargs["timeout"])
        self.assertEqual(sweep.MAX_CHILD_BYTES, run.call_args.kwargs["output_limit"])
        for code, output in ((0, b'{"x":1,"x":2}\n'), (0, b"{}\n{}\n"),
                             (2, b"{}\n"), (0, b"{}")):
            with self.subTest(code=code, output=output):
                with mock.patch.object(sweep, "run_bounded", return_value=(code, output)):
                    with self.assertRaises(readback.ReadbackError):
                        sweep._run_page(Path("/private/binding.json"), item.connection_id, 0, FIRST_ID, 10)
        with mock.patch.object(sweep, "run_bounded", side_effect=SyncError("timeout")):
            with self.assertRaises(readback.ReadbackError) as context:
                sweep._run_page(Path("/private/binding.json"), item.connection_id, 0, FIRST_ID, 10)
        self.assertEqual("timeout", context.exception.code)
        for timeout in (True, 0, -1, float("nan"), float("inf")):
            with self.subTest(timeout=timeout):
                with self.assertRaises(readback.ReadbackError):
                    sweep._run_page(Path("/private/binding.json"), item.connection_id, 0, FIRST_ID, timeout)

    def test_cli_rejects_invalid_arguments_and_root_before_config_or_child(self) -> None:
        item = binding("github")
        valid = ["sweep", "--config", "/private/binding.json", "--connection-id", str(item.connection_id),
                 "--after-number", "0", "--first-run-id", FIRST_ID, "--second-run-id", SECOND_ID,
                 "--fetch", "--persist"]
        variants = [
            (valid[:-1], "argument_invalid"),
            (valid[:4] + ["01"] + valid[5:], "argument_invalid"),
            (valid[:6] + ["00"] + valid[7:], "argument_invalid"),
            (valid[:10] + [FIRST_ID] + valid[11:], "argument_invalid"),
        ]
        for argv, expected_code in variants:
            with self.subTest(argv=argv):
                with (mock.patch.object(sys, "argv", argv), mock.patch.object(os, "geteuid", return_value=1000),
                      mock.patch.object(readback, "read_config", side_effect=AssertionError("config read")),
                      mock.patch.object(sweep, "_run_page", side_effect=AssertionError("child")),
                      redirect_stderr(io.StringIO()) as error):
                    self.assertEqual(2, sweep.main())
                self.assertEqual(expected_code, json.loads(error.getvalue())["code"])
        with (mock.patch.object(sys, "argv", valid), mock.patch.object(os, "geteuid", return_value=0),
              mock.patch.object(readback, "read_config", side_effect=AssertionError("config read")),
              redirect_stderr(io.StringIO()) as error):
            self.assertEqual(2, sweep.main())
        self.assertEqual("config_unavailable", json.loads(error.getvalue())["code"])

    def test_cli_success_and_output_bound(self) -> None:
        item = binding("github")
        argv = ["sweep", "--config", "/private/binding.json", "--connection-id", str(item.connection_id),
                "--after-number", "0", "--first-run-id", FIRST_ID, "--second-run-id", SECOND_ID,
                "--fetch", "--persist"]
        result = {"authoritative": False, "persisted": True}
        with (mock.patch.object(sys, "argv", argv), mock.patch.object(os, "geteuid", return_value=1000),
              mock.patch.object(readback, "read_config", return_value=item),
              mock.patch.object(sweep, "sweep", return_value=result),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(0, sweep.main())
        self.assertEqual(result, json.loads(output.getvalue()))
        with (mock.patch.object(sys, "argv", argv), mock.patch.object(os, "geteuid", return_value=1000),
              mock.patch.object(readback, "read_config", return_value=item),
              mock.patch.object(sweep, "sweep", return_value={"oversized": "x" * sweep.MAX_OUTPUT_BYTES}),
              redirect_stderr(io.StringIO()) as error):
            self.assertEqual(2, sweep.main())
        self.assertEqual("response_too_large", json.loads(error.getvalue())["code"])


if __name__ == "__main__":
    unittest.main()
