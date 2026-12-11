# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline tests for one bounded signed-event refresh pass."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tools import git_host_change_request_readback as readback
from tools import git_host_change_request_refresh_worker as refresh
from tools.git_host_sync_worker import SyncError
from test_git_host_change_request_readback import binding
from test_git_host_change_request_snapshot_sweep import FIRST_ID, receipt


def queued(connection_id: int, *, number: int = 7) -> dict[str, object]:
    return {
        "status": "ready", "connection_id": connection_id, "repository_id": 22,
        "request_id": 33, "event_id": 44, "number": number, "run_id": FIRST_ID,
        "db_identity_sha256": "a" * 64,
    }


class RefreshWorkerTest(unittest.TestCase):
    def test_four_provider_one_event_pass_uses_fixed_target_and_stops(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                item = binding(provider)
                calls = []

                def bridge(command: str, connection_id: int, *args: object,
                           timeout: float) -> dict[str, object]:
                    calls.append((command, connection_id, args, timeout))
                    return queued(item.connection_id) if command == "next" else {"status": "completed"}

                page = mock.Mock(return_value=receipt(item, FIRST_ID, 6, [7, 8]))
                result = refresh.process_one(
                    item, Path("/private/binding.json"), bridge=bridge, page_runner=page,
                    binding_recheck=lambda: item,
                )
                self.assertEqual(["next", "complete"], [call[0] for call in calls])
                self.assertEqual((33, FIRST_ID), calls[1][2])
                self.assertEqual((6, FIRST_ID), page.call_args.args[2:4])
                self.assertTrue(0 < page.call_args.args[4] <= 300)
                self.assertTrue(all(0 < call[3] <= 60 for call in calls))
                self.assertEqual("completed", result["status"])
                self.assertIs(result["authoritative"], False)
                self.assertEqual(7, result["number"])
                self.assertNotIn("token", json.dumps(result))

    def test_idle_never_starts_child(self) -> None:
        item = binding("github")
        page = mock.Mock(side_effect=AssertionError("child"))
        result = refresh.process_one(item, Path("/private/binding.json"),
                                     bridge=lambda *_args, **_kw: {"status": "idle"},
                                     page_runner=page, binding_recheck=lambda: item)
        self.assertEqual({"status": "idle", "authoritative": False}, result)
        page.assert_not_called()

    def test_invalid_bridge_item_refuses_before_child(self) -> None:
        item = binding("github")
        variants = []
        for key, value in (("connection_id", item.connection_id + 1), ("number", True),
                           ("number", 0), ("run_id", "not-a-uuid"),
                           ("db_identity_sha256", "0"), ("event_id", -1)):
            invalid = queued(item.connection_id)
            invalid[key] = value
            variants.append(invalid)
        invalid = queued(item.connection_id)
        invalid["extra"] = 1
        variants.append(invalid)
        for payload in variants:
            with self.subTest(payload=payload):
                page = mock.Mock(side_effect=AssertionError("child"))
                with self.assertRaises(readback.ReadbackError):
                    refresh.process_one(item, Path("/private/binding.json"),
                                        bridge=lambda *_args, **_kw: payload,
                                        page_runner=page, binding_recheck=lambda: item)
                page.assert_not_called()

    def test_wrong_target_and_binding_swap_fail_without_completion(self) -> None:
        item = binding("gitlab")
        for raw, recheck, expected in (
            (receipt(item, FIRST_ID, 6, [8]), item, "snapshot_failed"),
            (receipt(item, FIRST_ID, 6, [7]), replace(item, repository_path="changed/path"),
             "binding_mismatch"),
        ):
            with self.subTest(expected=expected):
                calls = []

                def bridge(command: str, connection_id: int, *args: object,
                           timeout: float) -> dict[str, object]:
                    calls.append((command, args))
                    return queued(connection_id) if command == "next" else {"status": "pending"}

                with self.assertRaises(readback.ReadbackError) as context:
                    refresh.process_one(item, Path("/private/binding.json"), bridge=bridge,
                                        page_runner=lambda *_args: raw, binding_recheck=lambda: recheck)
                self.assertEqual(expected, context.exception.code)
                self.assertEqual(["next", "fail"], [call[0] for call in calls])
                self.assertEqual(expected, calls[1][1][-1])

    def test_timeout_then_late_commit_replays_the_same_uuid(self) -> None:
        item = binding("bitbucket")
        attempts = []
        provider_reads = 0

        def page(_config: Path, _connection_id: int, cursor: int, run_id: str,
                 _timeout: float) -> dict[str, object]:
            nonlocal provider_reads
            attempts.append((cursor, run_id))
            if len(attempts) == 1:
                provider_reads += 1
                raise readback.ReadbackError("timeout")
            return receipt(item, run_id, cursor, [7], replayed=True)

        def bridge(command: str, connection_id: int, *_args: object,
                   timeout: float) -> dict[str, object]:
            return queued(connection_id) if command == "next" else {
                "status": "pending" if command == "fail" else "completed"
            }

        with self.assertRaises(readback.ReadbackError) as context:
            refresh.process_one(item, Path("/private/binding.json"), bridge=bridge,
                                page_runner=page, binding_recheck=lambda: item)
        self.assertEqual("timeout", context.exception.code)
        result = refresh.process_one(item, Path("/private/binding.json"), bridge=bridge,
                                     page_runner=page, binding_recheck=lambda: item)
        self.assertTrue(result["replayed"])
        self.assertEqual([(6, FIRST_ID), (6, FIRST_ID)], attempts)
        self.assertEqual(1, provider_reads)

    def test_child_exception_after_total_deadline_is_normalized(self) -> None:
        item = binding("azure_devops")
        with mock.patch.object(refresh, "MAX_PASS_SECONDS", 0.01):
            def delayed(*_args: object) -> dict[str, object]:
                import time

                time.sleep(0.02)
                raise readback.ReadbackError("snapshot_failed")

            with self.assertRaises(readback.ReadbackError) as context:
                refresh.process_one(item, Path("/private/binding.json"),
                                    bridge=lambda command, connection_id, *_args, **_kw: (
                                        queued(connection_id) if command == "next" else {"status": "pending"}),
                                    page_runner=delayed, binding_recheck=lambda: item)
        self.assertEqual("timeout", context.exception.code)

    def test_bridge_fixed_argv_duplicate_json_and_timeout(self) -> None:
        with mock.patch.object(refresh, "run_bounded", return_value=(0, b'{"status":"idle"}\n')) as run:
            self.assertEqual({"status": "idle"}, refresh.bridge_call("next", 41, timeout=7.5))
        self.assertEqual([str(readback.RAILS), "runner", str(refresh.BRIDGE), "next", "41"],
                         run.call_args.args[0])
        self.assertEqual(7.5, run.call_args.kwargs["timeout"])
        self.assertEqual(refresh.MAX_BRIDGE_BYTES, run.call_args.kwargs["output_limit"])
        for bad in (b'{"status":"idle","status":"ready"}\n', b"{}\n{}\n", b"{}"):
            with self.subTest(bad=bad):
                with mock.patch.object(refresh, "run_bounded", return_value=(0, bad)):
                    with self.assertRaises(readback.ReadbackError):
                        refresh.bridge_call("next", 41, timeout=7.5)
        with mock.patch.object(refresh, "run_bounded", side_effect=SyncError("timeout")):
            with self.assertRaises(readback.ReadbackError) as context:
                refresh.bridge_call("next", 41, timeout=7.5)
        self.assertEqual("timeout", context.exception.code)

    def test_worker_lock_refuses_overlap_across_config_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "first" / "binding.json"
            second = root / "second" / "binding.json"
            first.parent.mkdir()
            second.parent.mkdir()
            first.write_text("{}")
            second.write_text("{}")
            with mock.patch.object(refresh, "LOCK_ROOT", root / "locks"):
                with refresh._worker_lock(first, 41):
                    with self.assertRaises(readback.ReadbackError) as context:
                        with refresh._worker_lock(second, 41):
                            pass
                    with refresh._worker_lock(second, 42):
                        pass
            self.assertEqual("lock_unavailable", context.exception.code)

    def test_worker_lock_rejects_a_redirected_lock_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "target").mkdir(mode=0o700)
            (root / "locks").symlink_to(root / "target")
            with mock.patch.object(refresh, "LOCK_ROOT", root / "locks"):
                with self.assertRaises(readback.ReadbackError) as context:
                    with refresh._worker_lock(root / "binding.json", 41):
                        pass
            self.assertEqual("lock_unavailable", context.exception.code)

    def test_cli_rejects_root_and_incomplete_flags_before_reading_config(self) -> None:
        item = binding("github")
        argv = ["refresh", "--config", "/private/binding.json", "--connection-id", str(item.connection_id),
                "--once", "--fetch", "--persist"]
        for bad in (argv[:-1], argv[:4] + ["01"] + argv[5:]):
            with (mock.patch.object(sys, "argv", bad), mock.patch.object(os, "geteuid", return_value=1000),
                  mock.patch.object(readback, "read_config", side_effect=AssertionError("config read")),
                  redirect_stderr(io.StringIO()) as error):
                self.assertEqual(2, refresh.main())
            self.assertEqual("argument_invalid", json.loads(error.getvalue())["code"])
        with (mock.patch.object(sys, "argv", argv), mock.patch.object(os, "geteuid", return_value=0),
              mock.patch.object(readback, "read_config", side_effect=AssertionError("config read")),
              redirect_stderr(io.StringIO()) as error):
            self.assertEqual(2, refresh.main())
        self.assertEqual("config_unavailable", json.loads(error.getvalue())["code"])


if __name__ == "__main__":
    unittest.main()
