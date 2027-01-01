# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise discovery synchronization with the native broker and offline HTTP responses."""

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from test_git_host_change_request_discover import bounded_page, detail, list_payload, terminal_detail
from test_git_host_change_request_readback import binding
from test_native_git_host_workers import SCHEMA

from python_core_git_worker import dispatch
from tools import git_host_change_request_discovery_sync as sync
from tools import git_host_change_request_readback as readback


class DiscoverySyncTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.database = self.root / "test.db"
        self.locks = self.root / "locks"
        self.locks.mkdir(mode=0o700)
        self.db = sqlite3.connect(self.database)
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.token = self.root / "token"
        self.token.write_text("offline-value")
        self.token.chmod(0o600)
        self.config = self.root / "binding.json"
        self.configure("github")
        self.get = self.enterContext(patch.object(readback, "fetch_json_value"))
        self.enterContext(patch.object(readback.broker, "call", side_effect=self.call))
        self.enterContext(patch.object(sync.snapshot, "LOCK_DIRECTORY", self.root / "operators"))

    def configure(self, provider):
        self.b = replace(binding(provider), token_file=self.token)
        self.run_id = str(uuid4())
        config = {k: v for k, v in asdict(self.b).items() if v is not None}
        self.config.write_text(json.dumps(dict(config, version=1), default=str))
        self.config.chmod(0o600)
        with self.db:
            self.db.execute("UPDATE git_host_connections SET provider=?,provider_instance=?,external_repository_id=?",
                            (provider, self.b.provider_instance, self.b.external_repository_id))

    def call(self, script, args, *, timeout, output_limit):
        self.assertTrue(0 < timeout <= 60)
        result = dispatch(self.database, self.locks, script, args)
        self.assertLess(len(json.dumps(result)), output_limit)
        return result

    def reconcile(self, state="open", pages=1):
        return sync.reconcile(self.b, state, self.run_id, pages=pages, binding_recheck=lambda: self.b)

    def rows(self):
        return self.db.execute("""SELECT number,run_id,provider_state,comparison
            FROM git_host_change_request_discovered_state_observations ORDER BY id""").fetchall()

    def test_compare_known_and_missing_requests_across_providers(self):
        for provider in sorted(readback.PROVIDERS):
            with self.subTest(provider=provider):
                self.configure(provider)
                self.get.side_effect = [
                    list_payload(provider, [8, 7]), detail(provider, 8), detail(provider, 7),
                    detail(provider, 8), terminal_detail(provider, 7, "merged"),
                ]
                result = self.reconcile()
                self.assertEqual({"missing_from_journal": 1, "different": 1, "same": 0, "indeterminate": 0},
                                 result["comparisons"])
                self.assertFalse(result["authoritative"])
                self.assertFalse(result["discovery_replayed"])
                self.assertEqual([(8, "open", None), (7, "merged", "open")], [
                    (o["number"], o["provider_state"], o["journal_state"]) for o in result["observations"]
                ])
                self.assertEqual([(o["number"], o["run_id"], o["provider_state"], o["comparison"])
                                  for o in result["observations"]], self.rows()[-2:])
                self.assertEqual(5, self.get.call_count)
                self.assertTrue(all(0 < c.kwargs["timeout"] <= 20 for c in self.get.call_args_list))
                self.get.reset_mock()
        self.assertEqual([(7, "open")], self.db.execute(
            "SELECT number,state FROM git_host_change_request_events").fetchall())

    def test_terminal_filter_and_empty_page(self):
        self.get.side_effect = [list_payload("github", [7, 8]), terminal_detail("github", 7, "closed"),
                                terminal_detail("github", 8, "merged"), terminal_detail("github", 8, "merged")]
        result = self.reconcile("merged")
        self.assertEqual((2, 1, 8), (result["listed"], result["count"], result["observations"][0]["number"]))
        self.run_id = str(uuid4())
        self.get.side_effect = [[]]
        empty = self.reconcile("closed")
        self.assertEqual((0, []), (empty["listed"], empty["observations"]))
        self.assertEqual(1, len(self.rows()))

    def test_partial_retry_skips_committed_requests_and_full_replay_needs_no_token(self):
        seven, eight = detail("github", 7), detail("github", 8)
        self.get.side_effect = [list_payload("github", [7, 8]), seven, eight, seven,
                                readback.ReadbackError("provider_unavailable")]
        with self.assertRaisesRegex(readback.ReadbackError, "provider_unavailable"):
            self.reconcile()
        original = self.rows()
        self.assertEqual(1, len(original))
        self.get.reset_mock()
        self.get.side_effect = [eight]
        result = self.reconcile()
        self.assertTrue(result["discovery_replayed"])
        self.assertEqual([True, False], [o["replayed"] for o in result["observations"]])
        self.assertEqual(1, self.get.call_count)
        self.assertEqual(original, self.rows()[:1])
        self.token.unlink()
        repeated = self.reconcile()
        self.assertTrue(all(o["replayed"] for o in repeated["observations"]))
        self.assertEqual(1, self.get.call_count)
        self.assertEqual(2, len(self.rows()))
        self.assertEqual((1,), self.db.execute("SELECT COUNT(*) FROM git_host_change_request_discovery_runs").fetchone())

    def test_binding_change_or_id_collision_stops_before_state_fetch(self):
        self.get.side_effect = [list_payload("github", [7]), detail("github", 7)]
        with patch.object(sync, "observation_id", return_value=self.run_id):
            with self.assertRaisesRegex(readback.ReadbackError, "argument_invalid"):
                self.reconcile()
        recheck = Mock(side_effect=[self.b, self.b, replace(self.b, token_file=self.root / "other")])
        with self.assertRaisesRegex(readback.ReadbackError, "binding_mismatch"):
            sync.reconcile(self.b, "open", self.run_id, binding_recheck=recheck)
        self.assertEqual(2, self.get.call_count)
        self.assertEqual([], self.rows())

    def test_retry_key_is_stable_across_versions(self):
        key = sync.observation_id(binding("github"), "12345678-1234-4234-8234-123456789abc", 7)
        self.assertEqual("af9282c4-d18f-422c-b02f-f919f7349e6b", key)

    def test_binding_drift_during_lookup_prevents_next_get(self):
        original = self.b
        active = original

        def change_binding(script, args, **kwargs):
            nonlocal active
            result = self.call(script, args, **kwargs)
            if (script, args[0]) == change_at:
                active = replace(original, token_file=self.root / "changed")
            return result

        for change_at, expected in ((("readback", "binding"), 0), (("discovered_state", "lookup"), 2)):
            active = original
            self.get.reset_mock()
            self.get.side_effect = [list_payload("github", [7]), detail("github", 7), detail("github", 7)]
            with patch.object(readback.broker, "call", side_effect=change_binding):
                with self.assertRaisesRegex(readback.ReadbackError, "binding_mismatch"):
                    sync.reconcile(original, "open", self.run_id, binding_recheck=lambda: active)
            self.assertEqual(expected, self.get.call_count)
            self.assertEqual([], self.rows())

    def test_pass_budget_bounds_provider_and_prevents_late_commit(self):
        clock = Mock()
        clock.monotonic.return_value = 0

        def provider(*args, timeout):
            if self.get.call_count == 1:
                return list_payload("github", [7])
            if self.get.call_count == 2:
                clock.monotonic.return_value = sync.MAX_PASS_SECONDS - 2
            else:
                self.assertEqual(2, timeout)
                clock.monotonic.return_value += 3
            return detail("github", 7)

        self.get.side_effect = provider
        with patch.object(sync, "time", clock), patch.object(sync.states, "time", clock):
            with self.assertRaisesRegex(readback.ReadbackError, "timeout"):
                self.reconcile()
        self.assertEqual(3, self.get.call_count)
        self.assertEqual([], self.rows())

    def cli(self, *options):
        command = ["sync", "--config", str(self.config), "--connection-id", "41", "--run-id", self.run_id,
                   "--state", "open", *options]
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", command), redirect_stdout(out), redirect_stderr(err):
            code = sync.main()
        return code, out.getvalue(), err.getvalue()

    @unittest.skipIf(os.geteuid() == 0, "The fetch account must be unprivileged")
    def test_cli_two_pages_in_order_and_no_raw_provider_data(self):
        self.configure("bitbucket")
        first, second = list(range(1, 11)), list(range(11, 21))
        page = bounded_page("bitbucket", first, 1, next_page=2)
        details = [detail("bitbucket", i) for i in first + second]
        self.get.side_effect = [page, *details[:10], bounded_page("bitbucket", second, 2), *details[10:], page, *details]
        code, output, err = self.cli("--pages", "2", "--fetch", "--persist")
        self.assertEqual((0, ""), (code, err))
        self.assertLessEqual(len(output), sync.MAX_OUTPUT_BYTES + 1)
        for private in ("offline-value", "Current", "https://", str(self.root)):
            self.assertNotIn(private, output)
        result = json.loads(output)
        self.assertEqual("bounded_two_provider_pages_only", result["coverage"])
        self.assertEqual(first + second, [r[0] for r in self.rows()])
        self.assertEqual(43, self.get.call_count)
        self.assertEqual(1, result["comparisons"]["same"])

    def test_history_preserves_two_page_order_and_missing_events(self):
        from types import SimpleNamespace
        from python_core_git_discovery import history

        first, second = list(range(20, 10, -1)), list(range(10, 0, -1))
        page = list_payload("github", first)
        details = [detail("github", n) for n in first + second]
        self.get.side_effect = [page, *details[:10], list_payload("github", second), *details[10:], page, *details]
        self.reconcile(pages=2)
        self.db.executescript("""
            ALTER TABLE projects ADD COLUMN identifier DEFAULT 'cookbook';
            ALTER TABLE git_host_connections ADD COLUMN public_id;
        """)
        self.db.row_factory = sqlite3.Row
        data, _ = history(self.db, SimpleNamespace(admin=True), "cookbook", 41, run_id=1)
        self.assertEqual(2, data["run"]["pages"])
        self.assertEqual(first + second, [item["number"] for item in data["items"]])
        self.assertEqual([7], [item["number"] for item in data["items"] if item["present"]])
        self.assertEqual(19, sum(item["result"]["comparison"] == "missing_from_journal" for item in data["items"]))

    def test_cli_refuses_incomplete_approval_and_root(self):
        for args in (("--fetch",), ("--persist",), ("--fet", "--persist"), ("--pages", "3", "--fetch", "--persist")):
            code, out, err = self.cli(*args)
            self.assertEqual((2, "", "argument_invalid"), (code, out, json.loads(err)["code"]))
        with patch.object(os, "geteuid", return_value=0):
            code, out, err = self.cli("--fetch", "--persist")
            self.assertEqual((2, "", "config_unavailable"), (code, out, json.loads(err)["code"]))
        self.get.assert_not_called()
