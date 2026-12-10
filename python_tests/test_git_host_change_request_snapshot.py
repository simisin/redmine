# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline tests for bounded, persisted provider-state snapshots."""

from __future__ import annotations

import json
import io
import os
import re
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from dataclasses import replace
from datetime import datetime, timezone
from unittest import mock

from tools import git_host_change_request_snapshot as snapshot
from tools import git_host_change_request_readback as readback
from test_git_host_change_request_known_audit import page, provider_detail
from test_git_host_change_request_readback import binding


RUN_ID = "12345678-1234-4234-8234-123456789abc"
EVENT_AT = "2026-12-10T00:00:00.000000Z"


class StoredBridge:
    def __init__(self, item: readback.Binding, numbers: list[int], states: list[str], *,
                 has_more: bool = False, after_number: int = 0):
        self.item = item
        self.numbers = numbers
        self.states = states
        self.has_more = has_more
        self.after_number = after_number
        self.stored = None
        self.calls = []

    def __call__(self, command: str, connection_id: int, run_id: str, *args: str, timeout: float = 60) -> dict:
        self.calls.append((command, connection_id, run_id, args))
        if command == "lookup":
            expected = (
                str(self.item.project_id), self.item.provider, self.item.provider_instance,
                self.item.external_repository_id, self.item.repository_path,
                self.item.external_project_id or "-", snapshot.binding_sha256(self.item),
            )
            if args != expected:
                raise readback.ReadbackError("binding_mismatch")
            if self.stored is None:
                return {"status": "missing"}
            return {"status": "ready", "binding_sha256": self.stored["binding_sha256"],
                    "receipt": {**self.stored["receipt"], "replayed": True}}
        if command != "persist":
            raise AssertionError("unexpected bridge call")
        assert self.stored is None
        assert len(args) == 11
        assert args[6] == str(self.after_number)
        assert args[7] == ("1" if self.has_more else "0")
        assert args[8] == snapshot.binding_sha256(self.item)
        triples = [] if not args[9] else [part.split(":") for part in args[9].split(",")]
        rows = [(int(number), state, stamp) for number, state, stamp in triples]
        assert args[10] == snapshot.page_sha256(self.item, run_id, self.after_number, self.has_more, rows)
        assert [number for number, _, _ in rows] == self.numbers
        assert [state for _, state, _ in rows] == self.states
        entries = []
        for number, state in zip(self.numbers, self.states):
            entries.append({
                "number": number, "provider_state": state, "journal_status": "observed",
                "journal_state": "open", "journal_event_at": EVENT_AT,
                "comparison": "same" if state == "open" else "different",
            })
        receipt = {
            "connection_id": connection_id, "run_id": run_id,
            "coverage": "journal_known_page", "after_number": self.after_number,
            "has_more": self.has_more,
            "next_after_number": self.numbers[-1] if self.has_more else None,
            "checked_at": datetime.now(timezone.utc).isoformat(), "count": len(entries),
            "requests": entries,
            "possible_missed_state_transition_numbers": [
                row["number"] for row in entries if row["comparison"] == "different"
            ],
            "authoritative": False, "persisted": True, "replayed": False,
        }
        self.stored = {"binding_sha256": args[8], "receipt": receipt}
        return {"status": "ready", **self.stored}


class SnapshotTest(unittest.TestCase):
    def test_main_reads_owner_binding_while_operator_lock_is_held(self) -> None:
        item = binding("github")
        held = False

        @contextmanager
        def locked(_connection_id: int):
            nonlocal held
            held = True
            try:
                yield
            finally:
                held = False

        def read_config(_path: Path) -> readback.Binding:
            self.assertTrue(held)
            return item

        argv = [
            "snapshot", "--config", "/private/binding.json", "--connection-id", str(item.connection_id),
            "--after-number", "0", "--run-id", RUN_ID, "--fetch", "--persist",
        ]
        with (mock.patch.object(sys, "argv", argv), mock.patch.object(os, "geteuid", return_value=1000),
              mock.patch.object(snapshot, "_operator_lock", locked),
              mock.patch.object(readback, "read_config", read_config),
              mock.patch.object(snapshot, "snapshot", return_value={"persisted": True}),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(0, snapshot.main())
        self.assertFalse(held)
        self.assertEqual({"persisted": True}, json.loads(output.getvalue()))

    def test_operator_lock_serializes_configs_for_one_connection(self) -> None:
        with tempfile.TemporaryDirectory(dir=readback.ROOT / "tmp") as temporary:
            directory = Path(temporary) / "locks"
            with mock.patch.object(snapshot, "LOCK_DIRECTORY", directory):
                with snapshot._operator_lock(42):
                    with self.assertRaises(readback.ReadbackError) as context:
                        with snapshot._operator_lock(42):
                            pass
                    self.assertEqual("lock_unavailable", context.exception.code)
                with snapshot._operator_lock(42):
                    pass
            self.assertEqual(0o700, directory.stat().st_mode & 0o777)
            self.assertEqual(0o600, (directory / "connection-42.lock").stat().st_mode & 0o777)

    def test_operator_lock_rejects_symlinked_lock_file(self) -> None:
        with tempfile.TemporaryDirectory(dir=readback.ROOT / "tmp") as temporary:
            directory = Path(temporary) / "locks"
            directory.mkdir(mode=0o700)
            os.symlink("../target", directory / "connection-42.lock")
            with mock.patch.object(snapshot, "LOCK_DIRECTORY", directory):
                with self.assertRaises(readback.ReadbackError):
                    with snapshot._operator_lock(42):
                        pass

    def test_four_provider_detail_reads_persist_and_replay_without_fetch(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                item = binding(provider)
                bridge = StoredBridge(item, [7, 8], ["open", "closed"])
                paths = []

                def fetch(host: str, path: str, headers: dict) -> dict:
                    self.assertTrue(host.endswith(".com") or host.endswith(".org") or host.endswith(".test"))
                    self.assertIn("Authorization" if provider != "gitlab" else "PRIVATE-TOKEN", headers)
                    paths.append(path)
                    number = int(re.search(r"/(?:pulls|merge_requests|pullrequests)/([0-9]+)(?:\?|$)", path)[1])
                    return provider_detail(provider, number, closed=number == 8)

                kwargs = {
                    "page": lambda *_: page(item, [7, 8]), "bridge": bridge,
                    "fetch": fetch, "token_reader": lambda _: "synthetic-token",
                    "binding_recheck": lambda: item,
                }
                result = snapshot.snapshot(item, 0, RUN_ID, **kwargs)
                self.assertEqual(["lookup", "persist", "lookup"], [call[0] for call in bridge.calls])
                self.assertEqual(2, len(paths))
                self.assertEqual([8], result["possible_missed_state_transition_numbers"])
                self.assertFalse(result["authoritative"])
                self.assertTrue(result["persisted"])
                self.assertFalse(result["replayed"])
                self.assertNotIn("synthetic-token", json.dumps(result))
                unavailable_page = mock.Mock(return_value={"status": "unavailable"})
                replayed = snapshot.snapshot(
                    item, 0, RUN_ID,
                    page=unavailable_page, bridge=bridge,
                    fetch=mock.Mock(side_effect=AssertionError("no fetch on replay")),
                    token_reader=mock.Mock(side_effect=AssertionError("no token on replay")),
                    binding_recheck=lambda: item,
                )
                unavailable_page.assert_not_called()
                self.assertTrue(replayed["replayed"])
                self.assertEqual(result["checked_at"], replayed["checked_at"])
                self.assertEqual(["lookup", "persist", "lookup", "lookup"], [call[0] for call in bridge.calls])

    def test_empty_page_is_persisted_and_conflicting_retry_is_refused(self) -> None:
        item = binding("github")
        bridge = StoredBridge(item, [], [])
        result = snapshot.snapshot(
            item, 0, RUN_ID, page=lambda *_: page(item, []), bridge=bridge,
            fetch=mock.Mock(side_effect=AssertionError("empty page must not fetch")),
            token_reader=mock.Mock(side_effect=AssertionError("empty page needs no token")),
            binding_recheck=lambda: item,
        )
        self.assertEqual(0, result["count"])
        self.assertEqual("", bridge.calls[1][3][9])
        with self.assertRaises(readback.ReadbackError) as context:
            snapshot.snapshot(item, 1, RUN_ID, page=lambda *_: page(item, [], after=1), bridge=bridge,
                              binding_recheck=lambda: item)
        self.assertEqual("bridge_failed", context.exception.code)
        self.assertEqual(1, [call[0] for call in bridge.calls].count("persist"))

    def test_changed_operator_binding_rejects_replay_before_token_read(self) -> None:
        item = binding("github")
        bridge = StoredBridge(item, [], [])
        snapshot.snapshot(item, 0, RUN_ID, page=lambda *_: page(item, []), bridge=bridge,
                          binding_recheck=lambda: item)
        changed = replace(item, repository_path="example/renamed")
        with self.assertRaises(readback.ReadbackError) as context:
            snapshot.snapshot(
                changed, 0, RUN_ID, page=lambda *_: page(changed, []), bridge=bridge,
                token_reader=mock.Mock(side_effect=AssertionError("no token")),
                binding_recheck=lambda: changed,
            )
        self.assertEqual("binding_mismatch", context.exception.code)

    def test_binding_file_change_after_provider_reads_refuses_write(self) -> None:
        item = binding("azure_devops")
        changed = replace(item, external_project_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
        bridge = StoredBridge(item, [7], ["open"])
        fetched = mock.Mock(return_value=provider_detail("azure_devops", 7))
        with self.assertRaises(readback.ReadbackError) as context:
            snapshot.snapshot(
                item, 0, RUN_ID, page=lambda *_: page(item, [7]), bridge=bridge,
                fetch=fetched, token_reader=lambda _: "synthetic-token",
                binding_recheck=lambda: changed,
            )
        self.assertEqual("binding_mismatch", context.exception.code)
        self.assertEqual(1, fetched.call_count)
        self.assertEqual(["lookup"], [call[0] for call in bridge.calls])

    def test_changed_journal_page_and_provider_identity_fail_without_persist(self) -> None:
        item = binding("github")
        for failure in ("page", "identity"):
            with self.subTest(failure=failure):
                bridge = StoredBridge(item, [7], ["open"])
                pages = iter([page(item, [7]), page(item, [8]) if failure == "page" else page(item, [7])])
                payload = provider_detail("github", 7)
                if failure == "identity":
                    payload["base"]["repo"]["id"] = 999
                with self.assertRaises(readback.ReadbackError):
                    snapshot.snapshot(
                        item, 0, RUN_ID, page=lambda *_: next(pages), bridge=bridge,
                        fetch=lambda *_: payload, token_reader=lambda _: "synthetic-token",
                        binding_recheck=lambda: item,
                    )
                self.assertEqual(["lookup"], [call[0] for call in bridge.calls])

    def test_rate_limit_or_timeout_failure_does_not_persist(self) -> None:
        item = binding("gitlab")
        for code in ("provider_unavailable", "timeout"):
            with self.subTest(code=code):
                bridge = StoredBridge(item, [7], ["open"])
                with self.assertRaises(readback.ReadbackError) as context:
                    snapshot.snapshot(
                        item, 0, RUN_ID, page=lambda *_: page(item, [7]), bridge=bridge,
                        fetch=mock.Mock(side_effect=readback.ReadbackError(code)),
                        token_reader=lambda _: "synthetic-token",
                        binding_recheck=lambda: item,
                    )
                self.assertEqual(code, context.exception.code)
                self.assertEqual(["lookup"], [call[0] for call in bridge.calls])

    def test_ten_item_page_has_cursor_and_exact_request_bound(self) -> None:
        item = binding("github")
        numbers = list(range(1, 11))
        bridge = StoredBridge(item, numbers, ["open"] * 10, has_more=True)
        fetch = mock.Mock(side_effect=lambda _host, path, _headers: provider_detail("github", int(path.split("/")[-1])))
        result = snapshot.snapshot(
            item, 0, RUN_ID, page=lambda *_: page(item, numbers, has_more=True),
            bridge=bridge, fetch=fetch, token_reader=lambda _: "synthetic-token",
            binding_recheck=lambda: item,
        )
        self.assertEqual(10, fetch.call_count)
        self.assertEqual(10, result["next_after_number"])


if __name__ == "__main__":
    unittest.main()
