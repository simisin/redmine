# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline coordinator tests with bounded four-provider fake responses."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import signal
import sqlite3
import sys
import tempfile
import unittest
import uuid
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tools import git_host_change_request_discover as discover
from tools import git_host_change_request_discovery_snapshot as discovery
from tools import git_host_change_request_readback as readback
from tools import git_host_change_request_reconcile_once as reconcile
from tools import git_host_change_request_snapshot_sweep as sweep
from test_git_host_change_request_discover import bounded_page, detail, metadata, terminal_detail
from test_git_host_change_request_readback import FakeResponse, binding


EVENT_AT = "2026-12-11T00:00:00.000000Z"
START = 2_000_000_000_000_000_000
PROVIDERS = ("github", "gitlab", "bitbucket", "azure_devops")


FAKE_STACK_SOURCE = r'''# SPDX-License-Identifier: GPL-2.0-or-later
"""Disposable sweep, snapshot, and Rails-bridge process stack for one test."""
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from tools import git_host_change_request_snapshot_sweep as sweep
from tools import git_host_change_request_readback as readback

kind = sys.argv[2]
database = Path(sys.argv[3])
mode = sys.argv[4]
event_at = '2026-12-11T00:00:00.000000Z'

def receipt(run_id, cursor, replayed):
    numbers = list(range(1, 11)) if cursor == 0 else [11]
    has_more = cursor == 0
    return {
        'connection_id': 41, 'run_id': run_id, 'coverage': 'journal_known_page',
        'after_number': cursor, 'has_more': has_more,
        'next_after_number': 10 if has_more else None,
        'checked_at': event_at, 'count': len(numbers),
        'requests': [
            {'number': number, 'provider_state': 'open', 'journal_status': 'observed',
             'journal_state': 'open', 'journal_event_at': event_at, 'comparison': 'same'}
            for number in numbers
        ],
        'possible_missed_state_transition_numbers': [],
        'authoritative': False, 'persisted': True, 'replayed': replayed,
    }

def bridge(cursor, run_id):
    if cursor == 10 and mode == 'crash':
        (database.parent / 'bridge.pid').write_text(str(os.getpid()))
        time.sleep(30)
    with closing(sqlite3.connect(database, timeout=2)) as connection:
        stored = connection.execute('SELECT receipt FROM runs WHERE run_id = ?', (run_id,)).fetchone()
        if stored is None:
            value = receipt(run_id, cursor, False)
            connection.execute('INSERT INTO runs(run_id, after_number, receipt) VALUES(?,?,?)',
                               (run_id, cursor, json.dumps(value)))
            connection.execute('UPDATE counters SET provider_gets = provider_gets + ? WHERE id = 1',
                               (value['count'],))
            connection.commit()
        else:
            value = json.loads(stored[0])
            value['replayed'] = True
    print(json.dumps(value, separators=(',', ':')), flush=True)

def snapshot(cursor, run_id):
    if cursor == 10:
        (database.parent / 'snapshot.pid').write_text(str(os.getpid()))
    command = [sys.executable, __file__, str(root), 'bridge', str(database), mode,
               str(cursor), run_id]
    child = subprocess.Popen(command, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    output, _ = child.communicate(timeout=40)
    if child.returncode != 0:
        raise RuntimeError('fake bridge failed')
    sys.stdout.buffer.write(output)
    sys.stdout.flush()

def run_sweep(first_id, second_id):
    item = readback.Binding(
        connection_id=41, project_id=5, provider='github', provider_instance='github.com',
        external_repository_id='12345', repository_path='example/sync',
        external_project_id=None, token_file=Path('/unused/fake-token'),
    )
    def page(_config, _connection_id, cursor, run_id, _timeout):
        command = [sys.executable, __file__, str(root), 'snapshot', str(database), mode,
                   str(cursor), run_id]
        child = subprocess.Popen(command, start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if cursor == 10 and mode == 'crash':
            marker = database.parent / 'bridge.pid'
            for _ in range(250):
                if marker.exists():
                    os.kill(os.getpid(), signal.SIGKILL)
                time.sleep(0.02)
            raise RuntimeError('fake bridge did not start')
        output, _ = child.communicate(timeout=10)
        if child.returncode != 0:
            raise RuntimeError('fake snapshot failed')
        return json.loads(output)
    result = sweep.sweep(item, Path('/private/fake-binding.json'), 0, first_id, second_id,
                         page_runner=page, binding_recheck=lambda: item)
    print(json.dumps(result, separators=(',', ':')), flush=True)

if kind == 'bridge':
    bridge(int(sys.argv[5]), sys.argv[6])
elif kind == 'snapshot':
    snapshot(int(sys.argv[5]), sys.argv[6])
elif kind == 'sweep':
    run_sweep(sys.argv[5], sys.argv[6])
else:
    raise SystemExit(2)
'''


def item_for(provider: str):
    item = binding(provider)
    return replace(item, provider_instance="gitlab.com") if provider == "gitlab" else item


def discovery_receipt(item, run_id: str, state: str, numbers: list[int], *,
                      listed: int | None = None, replayed: bool = False) -> dict:
    listed = len(numbers) if listed is None else listed
    rows = [{"ordinal": index, "number": number, "journal_event_present": False}
            for index, number in enumerate(numbers)]
    return {
        "connection_id": item.connection_id, "run_id": run_id, "requested_state": state,
        "coverage": "first_page_only" if state == "open" else "first_provider_filter_page_only",
        "provider_checked_at": EVENT_AT, "checked_at": EVENT_AT,
        "provider_page_listed_count": listed, "provider_page_full": listed == 10,
        "count": len(rows), "requests": rows,
        "possible_missing_event_numbers": numbers,
        "authoritative": False, "persisted": True, "replayed": replayed,
    }


def known_receipt(item, first_id: str, second_id: str, cursor: int = 0, *,
                  malformed: str | None = None) -> dict:
    first = sweep_receipt(item, first_id, cursor, list(range(cursor + 1, cursor + 11)), True)
    second = sweep_receipt(item, second_id, cursor + 10, [cursor + 11], False)
    value = {
        "version": 1, "connection_id": item.connection_id, "after_number": cursor,
        "coverage": "at_most_two_journal_known_pages", "receipts": [first, second],
        "has_more": False, "next_after_number": None,
        "authoritative": False, "persisted": True,
    }
    if malformed == "wrong_run_id":
        second["run_id"] = str(uuid.uuid4())
    elif malformed == "wrong_cursor":
        second["after_number"] = cursor + 9
    elif malformed == "wrong_authority":
        first["authoritative"] = True
    elif malformed == "wrong_continuation":
        value["next_after_number"] = cursor + 11
    elif malformed == "wrong_count":
        first["count"] = 9
    elif malformed == "wrong_order":
        first["requests"][1]["number"] = first["requests"][0]["number"]
    elif malformed == "wrong_connection":
        value["connection_id"] += 1
    elif malformed == "wrong_persistence":
        second["persisted"] = False
    elif malformed == "wrong_coverage":
        value["coverage"] = "complete_inventory"
    return value


def sweep_receipt(item, run_id: str, cursor: int, numbers: list[int], has_more: bool) -> dict:
    return {
        "connection_id": item.connection_id, "run_id": run_id,
        "coverage": "journal_known_page", "after_number": cursor,
        "has_more": has_more, "next_after_number": numbers[-1] if has_more else None,
        "checked_at": EVENT_AT, "count": len(numbers),
        "requests": [{"number": number, "provider_state": "open",
                      "journal_status": "observed", "journal_state": "open",
                      "journal_event_at": EVENT_AT, "comparison": "same"} for number in numbers],
        "possible_missed_state_transition_numbers": [],
        "authoritative": False, "persisted": True, "replayed": False,
    }


class Fixture:
    def __init__(self, provider: str, key: str):
        self.temporary = tempfile.TemporaryDirectory(prefix=".reconcile-test-", dir=reconcile.ROOT.parent)
        self.root = Path(self.temporary.name)
        self.state_root = self.root / "state"
        self.state_root.mkdir(mode=0o700)
        self.item = item_for(provider)
        self.key = key
        self.config = Path("/private/reconcile/binding.json")
        self.deployment = str(uuid.uuid4())
        self.state_id = uuid.uuid4().hex + uuid.uuid4().hex
        self.lock = self.state_root / f"connection-{self.item.connection_id}.lock"
        self.lock.write_bytes(b"")
        self.lock.chmod(0o600)
        self.path = self.state_root / f"connection-{self.item.connection_id}-{key}.json"
        self.record = {
            "version": 1, "state_id": self.state_id, "deployment_id": self.deployment,
            "generation": 1, "connection_id": self.item.connection_id, "key": key,
            "config_path": str(self.config),
            "binding_sha256": discovery.binding_sha256(self.item),
            "phase": "ready", "cursor": 0, "run_ids": [], "started_ns": 0,
            "next_eligible_ns": 0, "last_wall_ns": 0,
            "receipt_sha256": None, "budget_gets": 0, "candidate_numbers": [],
        }
        self.save(self.record)
        state_ids = {name: hashlib.sha256((self.state_id if name == key else "0" * 64).encode()).hexdigest()
                     for name in reconcile.STATE_KEYS}
        info = self.state_root.stat()
        lock_info = self.lock.stat()
        self.policy = reconcile.Policy(
            self.deployment, 1, reconcile.ROOT, self.state_root, info.st_dev, info.st_ino,
            {self.item.connection_id: reconcile.ConnectionPolicy(
                self.config, lock_info.st_dev, lock_info.st_ino, state_ids)},
        )
        self.now = START

    def close(self):
        self.temporary.cleanup()

    def save(self, value: dict):
        self.path.write_text(json.dumps(value), encoding="ascii")
        self.path.chmod(0o600)

    def load(self) -> dict:
        return json.loads(self.path.read_text(encoding="ascii"))

    def policy_file(self) -> Path:
        row = self.policy.connections[self.item.connection_id]
        payload = {
            "version": 1, "deployment_id": self.policy.deployment_id,
            "generation": self.policy.generation, "source_root": str(self.policy.source_root),
            "state_root": str(self.policy.state_root), "state_dev": self.policy.state_dev,
            "state_ino": self.policy.state_ino,
            "connections": {str(self.item.connection_id): {
                "config_path": str(row.config_path), "lock_dev": row.lock_dev,
                "lock_ino": row.lock_ino, "state_ids": row.state_ids,
            }},
        }
        path = self.root / "policy.json"
        path.write_text(json.dumps(payload), encoding="ascii")
        path.chmod(0o644)
        return path

    def clock(self) -> int:
        self.now += 1_000_000_000
        return self.now

    def run(self, runner, *, policy_check=lambda: None):
        return reconcile.run_once(
            self.policy, self.item, self.key, policy_check=policy_check,
            runner=runner, clock=self.clock,
            operator_uid=os.geteuid(), admin_uid=os.geteuid(), trust_stop=reconcile.ROOT.parent,
        )


class ReconcileOnceTest(unittest.TestCase):
    def test_four_provider_fake_api_open_and_terminal_first_pages(self):
        for provider in PROVIDERS:
            for state in ("open", "closed", "merged"):
                with self.subTest(provider=provider, state=state):
                    item = item_for(provider)
                    seen = []
                    def fetch_list(host, path, headers):
                        seen.append(("GET", host, path))
                        return bounded_page(provider, [7], 1)
                    def fetch_detail(host, path, headers):
                        seen.append(("GET", host, path))
                        value = detail(provider, 7) if state == "open" else terminal_detail(provider, 7, state)
                        if provider == "gitlab":
                            value["web_url"] = value["web_url"].replace("gitlab.example.test", "gitlab.com")
                        return value
                    result = discover.discover(
                        item, state=state, binding_bridge=lambda _id: metadata(item),
                        observed_bridge=lambda _id, numbers: metadata(item, []),
                        fetch_list=fetch_list, fetch_detail=fetch_detail,
                        token_reader=lambda _path: "fake-read-token",
                    )
                    self.assertEqual(2, len(seen))
                    self.assertEqual(["GET", "GET"], [entry[0] for entry in seen])
                    self.assertFalse(result["authoritative"])
                    self.assertEqual([7], result["possible_missing_event_numbers"])
                    fixture = Fixture(provider, state)
                    try:
                        def runner(command, timeout, limit):
                            self.assertEqual("1", command[command.index("--pages") + 1])
                            self.assertEqual(310, timeout)
                            receipt = discovery_receipt(item, command[command.index("--run-id") + 1], state, [7])
                            return 0, (json.dumps(receipt) + "\n").encode()
                        output = fixture.run(runner)
                        self.assertEqual([7], output["candidate_numbers"])
                        self.assertEqual(11, output["budget_gets"])
                        self.assertFalse(output["authoritative"])
                        self.assertEqual("complete", fixture.load()["phase"])
                        self.assertEqual([7], fixture.load()["candidate_numbers"])
                    finally:
                        fixture.close()

    def test_short_and_full_open_pages_keep_first_page_coverage(self):
        for count in (1, 10):
            fixture = Fixture("github", "open")
            try:
                def runner(command, _timeout, _limit):
                    receipt = discovery_receipt(fixture.item, command[command.index("--run-id") + 1],
                                                "open", list(range(1, count + 1)))
                    return 0, (json.dumps(receipt) + "\n").encode()
                output = fixture.run(runner)
                self.assertEqual("first_page_only", output["coverage"])
                self.assertEqual(count, len(output["candidate_numbers"]))
            finally:
                fixture.close()

    def test_github_closed_first_page_can_hide_unmerged_closed_requests(self):
        item = item_for("github")
        calls = []
        def fetch_list(host, path, _headers):
            calls.append((host, path))
            return bounded_page("github", list(range(1, 11)), 1)
        def fetch_detail(host, path, _headers):
            calls.append((host, path))
            return terminal_detail("github", int(path.rsplit("/", 1)[1]), "merged")
        result = discover.discover(
            item, state="closed", binding_bridge=lambda _id: metadata(item),
            observed_bridge=lambda _id, numbers: metadata(item, []),
            fetch_list=fetch_list, fetch_detail=fetch_detail,
            token_reader=lambda _path: "fake-read-token",
        )
        self.assertEqual(11, len(calls))
        self.assertEqual("first_provider_filter_page_only", result["coverage"])
        self.assertEqual(10, result["listed_terminal"])
        self.assertEqual([], result["possible_missing_event_numbers"])
        self.assertFalse(result["authoritative"])
        fixture = Fixture("github", "closed")
        try:
            def runner(command, _timeout, _limit):
                receipt = discovery_receipt(fixture.item, command[command.index("--run-id") + 1],
                                            "closed", [], listed=10)
                return 0, (json.dumps(receipt) + "\n").encode()
            output = fixture.run(runner)
            self.assertEqual([], output["candidate_numbers"])
            self.assertEqual("github_shared_closed_list_first_ten", output["coverage_limit"])
        finally:
            fixture.close()

    def test_four_provider_fake_errors_and_identity_mismatch_fail_before_receipt(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                item = item_for(provider)
                calls = []
                def fetch_list(_host, _path, _headers):
                    calls.append("GET")
                    raise readback.ReadbackError("provider_http_error")
                with self.assertRaises(readback.ReadbackError):
                    discover.discover(
                        item, binding_bridge=lambda _id: metadata(item),
                        observed_bridge=lambda _id, numbers: metadata(item, []),
                        fetch_list=fetch_list, token_reader=lambda _path: "fake-read-token",
                    )
                self.assertEqual(["GET"], calls)
                wrong = detail(provider, 7)
                if provider == "github":
                    wrong["base"]["repo"]["id"] = 999
                elif provider == "gitlab":
                    wrong["target_project_id"] = 999
                elif provider == "bitbucket":
                    wrong["destination"]["repository"]["uuid"] = "{00000000-0000-0000-0000-000000000000}"
                else:
                    wrong["repository"]["id"] = "00000000-0000-0000-0000-000000000000"
                with self.assertRaises(readback.ReadbackError):
                    readback.normalize(item, 7, wrong)

    def test_known_two_pages_and_malformed_receipts_retain_cursor_and_ids(self):
        for malformed in (None, "wrong_run_id", "wrong_cursor", "wrong_authority",
                          "wrong_continuation", "wrong_count", "wrong_order",
                          "wrong_connection", "wrong_persistence", "wrong_coverage"):
            with self.subTest(malformed=malformed):
                fixture = Fixture("azure_devops", "known")
                try:
                    def runner(command, timeout, _limit):
                        self.assertEqual(620, timeout)
                        first = command[command.index("--first-run-id") + 1]
                        second = command[command.index("--second-run-id") + 1]
                        value = known_receipt(fixture.item, first, second, malformed=malformed)
                        return 0, (json.dumps(value) + "\n").encode()
                    if malformed is None:
                        result = fixture.run(runner)
                        self.assertEqual(20, result["budget_gets"])
                        self.assertEqual(0, result["next_after_number"])
                        self.assertEqual("complete", fixture.load()["phase"])
                    else:
                        with self.assertRaisesRegex(reconcile.ReconcileError, "receipt_invalid"):
                            fixture.run(runner)
                        record = fixture.load()
                        self.assertEqual("inflight", record["phase"])
                        self.assertEqual(0, record["cursor"])
                        self.assertEqual(2, len(record["run_ids"]))
                finally:
                    fixture.close()

    def test_known_empty_page_and_full_two_page_continuation(self):
        for first_page_empty in (True, False):
            fixture = Fixture("gitlab", "known")
            try:
                def runner(command, _timeout, _limit):
                    first_id = command[command.index("--first-run-id") + 1]
                    second_id = command[command.index("--second-run-id") + 1]
                    first = sweep_receipt(fixture.item, first_id, 0,
                                          [] if first_page_empty else list(range(1, 11)),
                                          not first_page_empty)
                    rows = [first]
                    if not first_page_empty:
                        rows.append(sweep_receipt(fixture.item, second_id, 10, list(range(11, 21)), True))
                    value = {
                        "version": 1, "connection_id": fixture.item.connection_id,
                        "after_number": 0, "coverage": "at_most_two_journal_known_pages",
                        "receipts": rows, "has_more": not first_page_empty,
                        "next_after_number": None if first_page_empty else 20,
                        "authoritative": False, "persisted": True,
                    }
                    return 0, (json.dumps(value) + "\n").encode()
                result = fixture.run(runner)
                self.assertEqual(0 if first_page_empty else 20, result["next_after_number"])
                self.assertEqual(0 if first_page_empty else 20, fixture.load()["cursor"])
            finally:
                fixture.close()

    def test_known_top_level_continuation_requires_exact_integer_or_null(self):
        fixture = Fixture("github", "known")
        try:
            first_id, second_id = str(uuid.uuid4()), str(uuid.uuid4())
            value = known_receipt(fixture.item, first_id, second_id)
            value["receipts"][1] = sweep_receipt(fixture.item, second_id, 10,
                                                   list(range(11, 21)), True)
            value["has_more"] = True
            value["next_after_number"] = 20
            self.assertEqual(20, reconcile._checked_known(value, fixture.item, 0,
                                                            [first_id, second_id])[2])
            for bad in (20.0, True, -1, None, readback.MAX_ID + 1):
                with self.subTest(bad=bad):
                    value["next_after_number"] = bad
                    with self.assertRaisesRegex(reconcile.ReconcileError, "receipt_invalid"):
                        reconcile._checked_known(value, fixture.item, 0, [first_id, second_id])
            value["has_more"] = False
            value["next_after_number"] = 20
            with self.assertRaisesRegex(reconcile.ReconcileError, "receipt_invalid"):
                reconcile._checked_known(value, fixture.item, 0, [first_id, second_id])
        finally:
            fixture.close()

    def test_known_nested_continuation_and_cursor_require_exact_integers(self):
        fixture = Fixture("github", "known")
        try:
            first_id, second_id = str(uuid.uuid4()), str(uuid.uuid4())
            for field, value in (("next_after_number", 10.0), ("next_after_number", True),
                                 ("next_after_number", readback.MAX_ID + 1),
                                 ("after_number", 0.0)):
                with self.subTest(field=field, value=value):
                    receipt = known_receipt(fixture.item, first_id, second_id)
                    receipt["receipts"][0][field] = value
                    with self.assertRaisesRegex(reconcile.ReconcileError, "receipt_invalid"):
                        reconcile._checked_known(receipt, fixture.item, 0, [first_id, second_id])
            receipt = known_receipt(fixture.item, first_id, second_id)
            receipt["receipts"][1]["after_number"] = 10.0
            with self.assertRaisesRegex(reconcile.ReconcileError, "receipt_invalid"):
                reconcile._checked_known(receipt, fixture.item, 0, [first_id, second_id])
        finally:
            fixture.close()

    def test_ready_known_cursor_must_start_at_zero(self):
        fixture = Fixture("github", "known")
        try:
            record = fixture.load()
            record["cursor"] = 10
            fixture.save(record)
            with self.assertRaisesRegex(reconcile.ReconcileError, "state_invalid"):
                fixture.run(lambda *_: self.fail("child invoked"))
        finally:
            fixture.close()

    def test_phase_invariants_reject_zero_budget_and_early_gates(self):
        fixture = Fixture("github", "open")
        try:
            initial = fixture.load()
            variants = []
            variants.append({**initial, "version": True})
            variants.append({**initial, "generation": True})
            variants.append({**initial, "budget_gets": 11})
            variants.append({**initial, "last_wall_ns": START})
            inflight = {**initial, "phase": "inflight", "run_ids": [str(uuid.uuid4())],
                        "started_ns": START, "last_wall_ns": START, "budget_gets": 11,
                        "next_eligible_ns": START + reconcile.DISCOVERY_ENVELOPE_NS + reconcile.DAY_NS}
            reconcile._validate_state(inflight, fixture.policy, fixture.item.connection_id, "open", fixture.item)
            variants.append({**inflight, "next_eligible_ns": START + reconcile.DAY_NS})
            variants.append({**inflight, "budget_gets": 0})
            retry = {**inflight, "phase": "retry_ready",
                     "last_wall_ns": START + reconcile.DISCOVERY_ENVELOPE_NS}
            reconcile._validate_state(retry, fixture.policy, fixture.item.connection_id, "open", fixture.item)
            variants.append({**retry, "last_wall_ns": START + 1})
            variants.append({**retry, "next_eligible_ns": START + reconcile.DAY_NS})
            complete = {**inflight, "phase": "complete", "receipt_sha256": "a" * 64,
                        "last_wall_ns": START + 100, "next_eligible_ns": START + 100 + reconcile.DAY_NS}
            reconcile._validate_state(complete, fixture.policy, fixture.item.connection_id, "open", fixture.item)
            variants.append({**complete, "budget_gets": 0})
            variants.append({**complete, "next_eligible_ns": START + reconcile.DAY_NS})
            for value in variants:
                with self.subTest(phase=value["phase"], field=value):
                    with self.assertRaisesRegex(reconcile.ReconcileError, "state_invalid"):
                        reconcile._validate_state(value, fixture.policy, fixture.item.connection_id, "open", fixture.item)
        finally:
            fixture.close()

    def test_budget_boundary_and_failure_reuse_original_run_id(self):
        fixture = Fixture("github", "open")
        try:
            seen = []
            def runner(command, _timeout, _limit):
                seen.append(command[command.index("--run-id") + 1])
                if len(seen) == 1:
                    return 75, b""
                return 0, (json.dumps(discovery_receipt(fixture.item, seen[-1], "open", [7], replayed=True)) + "\n").encode()
            with self.assertRaisesRegex(reconcile.ReconcileError, "child_uncertain"):
                fixture.run(runner)
            saved = fixture.load()
            self.assertEqual("inflight", saved["phase"])
            self.assertEqual(11, saved["budget_gets"])
            with self.assertRaisesRegex(reconcile.ReconcileError, "recovery_required"):
                fixture.run(runner)
            gate = reconcile.recovery_gate(
                saved, now_ns=saved["next_eligible_ns"] + 1,
                quiescent_at_ns=saved["started_ns"] + reconcile.DISCOVERY_ENVELOPE_NS,
                descendants_absent=True, audit_preserved=True,
            )
            saved["phase"] = "retry_ready"
            saved["next_eligible_ns"] = gate
            saved["last_wall_ns"] = saved["started_ns"] + reconcile.DISCOVERY_ENVELOPE_NS
            fixture.save(saved)
            fixture.now = gate - 1_000_000_000
            fixture.run(runner)
            self.assertEqual(seen[0], seen[1])
        finally:
            fixture.close()

    def test_uncertain_child_and_deleted_or_recreated_state_refuse(self):
        fixture = Fixture("bitbucket", "known")
        try:
            def crash(_command, _timeout, _limit):
                raise RuntimeError("fake crash")
            with self.assertRaisesRegex(reconcile.ReconcileError, "child_uncertain"):
                fixture.run(crash)
            saved = fixture.load()
            fixture.now = saved["next_eligible_ns"] + 1
            with self.assertRaisesRegex(reconcile.ReconcileError, "recovery_required"):
                fixture.run(crash)
            with self.assertRaisesRegex(reconcile.ReconcileError, "recovery_required"):
                reconcile.recovery_gate(saved, now_ns=fixture.now,
                                        quiescent_at_ns=None, descendants_absent=False,
                                        audit_preserved=True)
            gate = reconcile.recovery_gate(saved, now_ns=fixture.now,
                                           quiescent_at_ns=saved["started_ns"] + reconcile.KNOWN_ENVELOPE_NS,
                                           descendants_absent=True, audit_preserved=True)
            self.assertGreaterEqual(gate, saved["next_eligible_ns"])
            self.assertEqual(saved["run_ids"], fixture.load()["run_ids"])
            fixture.path.unlink()
            with self.assertRaisesRegex(reconcile.ReconcileError, "file_unsafe"):
                fixture.run(crash)
            fixture.save(fixture.record)
            fixture.record["state_id"] = uuid.uuid4().hex + uuid.uuid4().hex
            fixture.save(fixture.record)
            with self.assertRaisesRegex(reconcile.ReconcileError, "state_invalid"):
                fixture.run(crash)
        finally:
            fixture.close()

    def test_fixed_lock_and_directory_inode_refuse_parallel_or_recreated_root(self):
        fixture = Fixture("github", "open")
        try:
            with fixture.lock.open("rb") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaisesRegex(reconcile.ReconcileError, "lock_unavailable"):
                    fixture.run(lambda *_: self.fail("child invoked"))
            old = fixture.root / "old-state"
            fixture.state_root.rename(old)
            fixture.state_root.mkdir(mode=0o700)
            with self.assertRaisesRegex(reconcile.ReconcileError, "state_unsafe"):
                fixture.run(lambda *_: self.fail("child invoked"))
        finally:
            fixture.close()

    def test_cli_rejects_caller_state_root_before_reading_policy(self):
        argv = ["reconcile", "--config", "/private/binding.json", "--connection-id", "41",
                "--mode", "known", "--once", "--fetch", "--persist", "--state-dir", "/tmp/other"]
        with mock.patch.object(sys, "argv", argv):
            self.assertEqual(2, reconcile.main())

    def test_fixed_policy_parser_and_preinitialized_state_identity(self):
        fixture = Fixture("github", "open")
        try:
            row = fixture.policy.connections[fixture.item.connection_id]
            payload = {
                "version": 1, "deployment_id": fixture.policy.deployment_id,
                "generation": fixture.policy.generation,
                "source_root": str(fixture.policy.source_root),
                "state_root": str(fixture.policy.state_root),
                "state_dev": fixture.policy.state_dev, "state_ino": fixture.policy.state_ino,
                "connections": {str(fixture.item.connection_id): {
                    "config_path": str(row.config_path), "lock_dev": row.lock_dev,
                    "lock_ino": row.lock_ino, "state_ids": row.state_ids,
                }},
            }
            path = fixture.root / "policy.json"
            path.write_text(json.dumps(payload), encoding="ascii")
            path.chmod(0o644)
            parsed = reconcile.read_policy(path, admin_uid=os.geteuid(), stop=reconcile.ROOT.parent)
            self.assertEqual(fixture.policy, parsed)
            payload["version"] = True
            path.write_text(json.dumps(payload), encoding="ascii")
            with self.assertRaisesRegex(reconcile.ReconcileError, "policy_invalid"):
                reconcile.read_policy(path, admin_uid=os.geteuid(), stop=reconcile.ROOT.parent)
            payload["version"] = 1
            payload["state_root"] = str(fixture.state_root / "..")
            path.write_text(json.dumps(payload), encoding="ascii")
            with self.assertRaisesRegex(reconcile.ReconcileError, "policy_invalid"):
                reconcile.read_policy(path, admin_uid=os.geteuid(), stop=reconcile.ROOT.parent)
        finally:
            fixture.close()

    def test_clock_rollback_and_changed_binding_refuse_before_child(self):
        fixture = Fixture("github", "open")
        try:
            row = fixture.load()
            row.update({
                "phase": "complete", "run_ids": [str(uuid.uuid4())],
                "started_ns": START + 1_000_000_000,
                "last_wall_ns": START + 10_000_000_000,
                "next_eligible_ns": START + 10_000_000_000 + reconcile.DAY_NS,
                "receipt_sha256": "a" * 64, "budget_gets": 11,
            })
            fixture.save(row)
            with self.assertRaisesRegex(reconcile.ReconcileError, "clock_invalid"):
                fixture.run(lambda *_: self.fail("child invoked"))
            row["last_wall_ns"] = START + 1_000_000_000
            fixture.save(row)
            fixture.item = replace(fixture.item, token_file=Path("/other/token"))
            with self.assertRaisesRegex(reconcile.ReconcileError, "state_invalid"):
                fixture.run(lambda *_: self.fail("child invoked"))
        finally:
            fixture.close()

    def test_state_file_symlink_hardlink_and_permission_fail_closed(self):
        for change in ("symlink", "hardlink", "permission"):
            with self.subTest(change=change):
                fixture = Fixture("github", "open")
                try:
                    if change == "symlink":
                        target = fixture.root / "saved"
                        fixture.path.rename(target)
                        fixture.path.symlink_to(target)
                    elif change == "hardlink":
                        os.link(fixture.path, fixture.root / "linked")
                    else:
                        fixture.path.chmod(0o644)
                    with self.assertRaisesRegex(reconcile.ReconcileError, "file_unsafe"):
                        fixture.run(lambda *_: self.fail("child invoked"))
                finally:
                    fixture.close()

    def test_atomic_reservation_failure_never_invokes_child(self):
        fixture = Fixture("github", "open")
        try:
            with mock.patch.object(reconcile.os, "replace", side_effect=OSError("fake disk failure")):
                with self.assertRaisesRegex(reconcile.ReconcileError, "state_write_failed"):
                    fixture.run(lambda *_: self.fail("child invoked"))
            self.assertEqual("ready", fixture.load()["phase"])
        finally:
            fixture.close()

    def test_crash_after_child_receipt_retains_inflight_ids(self):
        fixture = Fixture("github", "open")
        original = reconcile._write_state
        writes = 0
        try:
            def save(*args, **kwargs):
                nonlocal writes
                writes += 1
                if writes == 2:
                    raise reconcile.ReconcileError("state_write_failed")
                return original(*args, **kwargs)
            def runner(command, _timeout, _limit):
                receipt = discovery_receipt(fixture.item, command[command.index("--run-id") + 1], "open", [7])
                return 0, (json.dumps(receipt) + "\n").encode()
            with mock.patch.object(reconcile, "_write_state", side_effect=save):
                with self.assertRaisesRegex(reconcile.ReconcileError, "state_write_failed"):
                    fixture.run(runner)
            record = fixture.load()
            self.assertEqual("inflight", record["phase"])
            self.assertEqual(1, len(record["run_ids"]))
            self.assertEqual([], record["candidate_numbers"])
        finally:
            fixture.close()

    def test_held_policy_refuses_replacement_before_child_and_after_receipt(self):
        for stage in ("after_reservation", "after_child", "after_complete"):
            with self.subTest(stage=stage):
                fixture = Fixture("github", "open")
                try:
                    path = fixture.policy_file()
                    original_write = reconcile._write_state
                    def replace_policy():
                        replacement = fixture.root / "replacement-policy.json"
                        replacement.write_bytes(path.read_bytes())
                        replacement.chmod(0o644)
                        replacement.replace(path)
                    def save(*args, **kwargs):
                        original_write(*args, **kwargs)
                        if ((stage == "after_reservation" and args[3]["phase"] == "inflight")
                                or (stage == "after_complete" and args[3]["phase"] == "complete")):
                            replace_policy()
                    def runner(command, _timeout, _limit):
                        if stage == "after_child":
                            replace_policy()
                        receipt = discovery_receipt(fixture.item, command[command.index("--run-id") + 1],
                                                    "open", [7])
                        return 0, (json.dumps(receipt) + "\n").encode()
                    with reconcile.held_policy(path, admin_uid=os.geteuid(), stop=reconcile.ROOT.parent) as guard:
                        with mock.patch.object(reconcile, "_write_state", side_effect=save):
                            with self.assertRaisesRegex(reconcile.ReconcileError, "policy_changed"):
                                fixture.run(runner, policy_check=guard.check)
                    record = fixture.load()
                    self.assertEqual("complete" if stage == "after_complete" else "inflight", record["phase"])
                    self.assertEqual(1, len(record["run_ids"]))
                    self.assertGreaterEqual(record["next_eligible_ns"],
                                            record["started_ns"] + reconcile.DAY_NS)
                finally:
                    fixture.close()

    def test_held_policy_refuses_in_place_content_change(self):
        fixture = Fixture("github", "open")
        try:
            path = fixture.policy_file()
            def runner(command, _timeout, _limit):
                path.write_text(path.read_text(encoding="ascii") + " ", encoding="ascii")
                receipt = discovery_receipt(fixture.item, command[command.index("--run-id") + 1],
                                            "open", [7])
                return 0, (json.dumps(receipt) + "\n").encode()
            with reconcile.held_policy(path, admin_uid=os.geteuid(), stop=reconcile.ROOT.parent) as guard:
                with self.assertRaisesRegex(reconcile.ReconcileError, "policy_changed"):
                    fixture.run(runner, policy_check=guard.check)
            self.assertEqual("inflight", fixture.load()["phase"])
        finally:
            fixture.close()

    def test_state_root_swap_keeps_relative_reservation_out_of_new_directory(self):
        fixture = Fixture("github", "open")
        original_replace = os.replace
        changed = False
        try:
            def swap_then_replace(src, dst, **kwargs):
                nonlocal changed
                if not changed:
                    changed = True
                    fixture.state_root.rename(fixture.root / "old-state")
                    fixture.state_root.mkdir(mode=0o700)
                self.assertEqual(kwargs["src_dir_fd"], kwargs["dst_dir_fd"])
                return original_replace(src, dst, **kwargs)
            with mock.patch.object(reconcile.os, "replace", side_effect=swap_then_replace):
                with self.assertRaisesRegex(reconcile.ReconcileError, "state_unsafe"):
                    fixture.run(lambda *_: self.fail("child invoked"))
            self.assertTrue(changed)
            self.assertEqual([], list(fixture.state_root.iterdir()))
            old_record = json.loads((fixture.root / "old-state" / fixture.path.name).read_text(encoding="ascii"))
            self.assertEqual("inflight", old_record["phase"])
            self.assertEqual(11, old_record["budget_gets"])
        finally:
            fixture.close()

    def test_state_root_swap_after_child_refuses_without_complete_write(self):
        fixture = Fixture("github", "open")
        try:
            def runner(command, _timeout, _limit):
                fixture.state_root.rename(fixture.root / "old-state")
                fixture.state_root.mkdir(mode=0o700)
                receipt = discovery_receipt(fixture.item, command[command.index("--run-id") + 1],
                                            "open", [7])
                return 0, (json.dumps(receipt) + "\n").encode()
            with self.assertRaisesRegex(reconcile.ReconcileError, "state_unsafe"):
                fixture.run(runner)
            self.assertEqual([], list(fixture.state_root.iterdir()))
            old_record = json.loads((fixture.root / "old-state" / fixture.path.name).read_text(encoding="ascii"))
            self.assertEqual("inflight", old_record["phase"])
        finally:
            fixture.close()

    def test_four_provider_http_failures_leave_original_inflight_budget(self):
        for provider in PROVIDERS:
            for status in (401, 403, 429, 500):
                with self.subTest(provider=provider, status=status):
                    fixture = Fixture(provider, "open")
                    try:
                        connection = mock.Mock()
                        connection.getresponse.return_value = FakeResponse(status=status)
                        def runner(_command, _timeout, _limit):
                            with (mock.patch.object(readback, "_public_ipv4", return_value="93.184.216.34"),
                                  mock.patch.object(readback, "PinnedHTTPSConnection", return_value=connection)):
                                with self.assertRaisesRegex(readback.ReadbackError, "provider_unavailable"):
                                    discover.discover(
                                        fixture.item, binding_bridge=lambda _id: metadata(fixture.item),
                                        observed_bridge=lambda _id, numbers: metadata(fixture.item, []),
                                        fetch_list=readback.fetch_json_value,
                                        token_reader=lambda _path: "fake-read-token",
                                    )
                            return 1, b""
                        with self.assertRaisesRegex(reconcile.ReconcileError, "child_uncertain"):
                            fixture.run(runner)
                        saved = fixture.load()
                        self.assertEqual("inflight", saved["phase"])
                        self.assertEqual(11, saved["budget_gets"])
                        self.assertEqual(1, len(saved["run_ids"]))
                        self.assertEqual(1, connection.request.call_count)
                        self.assertEqual("GET", connection.request.call_args.args[0])
                        connection.close.assert_called_once()
                        fixture.now = saved["next_eligible_ns"] + 1
                        with self.assertRaisesRegex(reconcile.ReconcileError, "recovery_required"):
                            fixture.run(lambda *_: self.fail("unexpected retry"))
                    finally:
                        fixture.close()

    def test_real_local_child_orphan_partial_commit_and_same_id_replay(self):
        fixture = Fixture("github", "known")
        descendants = []
        try:
            database = fixture.root / "fake-history.sqlite3"
            with closing(sqlite3.connect(database)) as connection:
                connection.executescript(
                    "CREATE TABLE runs(run_id TEXT PRIMARY KEY, after_number INTEGER NOT NULL, receipt TEXT NOT NULL);"
                    "CREATE TABLE counters(id INTEGER PRIMARY KEY, provider_gets INTEGER NOT NULL);"
                    "INSERT INTO counters VALUES(1,0);"
                )
            script = fixture.root / "fake-stack.py"
            script.write_text(FAKE_STACK_SOURCE, encoding="ascii")
            mode = {"value": "crash"}
            def fake_command(_item, _key, _cursor, ids, _config):
                return [sys.executable, str(script), str(reconcile.ROOT), "sweep",
                        str(database), mode["value"], ids[0], ids[1]], 10, 20 * 1024 + 1
            with mock.patch.object(reconcile, "_child_command", side_effect=fake_command):
                with self.assertRaisesRegex(reconcile.ReconcileError, "child_uncertain"):
                    fixture.run(reconcile._run_child)
                descendants = [int((fixture.root / name).read_text(encoding="ascii"))
                               for name in ("snapshot.pid", "bridge.pid")]
                self.assertEqual(2, len(set(descendants)))
                self.assertTrue(all(os.getpgid(pid) == pid for pid in descendants))
                saved = fixture.load()
                self.assertEqual("inflight", saved["phase"])
                with closing(sqlite3.connect(database)) as connection:
                    self.assertEqual((1, 10), connection.execute(
                        "SELECT (SELECT COUNT(*) FROM runs), provider_gets FROM counters WHERE id=1"
                    ).fetchone())
                    self.assertEqual((saved["run_ids"][0], 0), connection.execute(
                        "SELECT run_id, after_number FROM runs"
                    ).fetchone())
                with self.assertRaisesRegex(reconcile.ReconcileError, "recovery_required"):
                    reconcile.recovery_gate(saved, now_ns=saved["next_eligible_ns"] + 1,
                                            quiescent_at_ns=None, descendants_absent=False,
                                            audit_preserved=True)
                for pid in descendants:
                    os.killpg(pid, signal.SIGKILL)
                descendants = []
                gate = reconcile.recovery_gate(
                    saved, now_ns=saved["next_eligible_ns"] + 1,
                    quiescent_at_ns=saved["started_ns"] + reconcile.KNOWN_ENVELOPE_NS,
                    descendants_absent=True, audit_preserved=True,
                )
                saved["phase"] = "retry_ready"
                saved["last_wall_ns"] = saved["started_ns"] + reconcile.KNOWN_ENVELOPE_NS
                saved["next_eligible_ns"] = gate
                fixture.save(saved)
                fixture.now = gate - 1_000_000_000
                mode["value"] = "resume"
                result = fixture.run(reconcile._run_child)
                self.assertFalse(result["authoritative"])
                self.assertEqual("complete", fixture.load()["phase"])
                with closing(sqlite3.connect(database)) as connection:
                    self.assertEqual((2, 11), connection.execute(
                        "SELECT (SELECT COUNT(*) FROM runs), provider_gets FROM counters WHERE id=1"
                    ).fetchone())
                    self.assertEqual((1,), connection.execute(
                        "SELECT COUNT(*) FROM runs WHERE run_id=?", (saved["run_ids"][0],)
                    ).fetchone())
                    self.assertEqual((1,), connection.execute(
                        "SELECT COUNT(*) FROM runs WHERE run_id=?", (saved["run_ids"][1],)
                    ).fetchone())
        finally:
            for pid in descendants:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            fixture.close()

    def test_new_policy_generation_preserves_old_audit_and_24_hour_gate(self):
        fixture = Fixture("github", "open")
        try:
            with self.assertRaisesRegex(reconcile.ReconcileError, "child_uncertain"):
                fixture.run(lambda *_: (1, b""))
            old = fixture.load()
            audit = fixture.root / "retired-state.json"
            audit.write_bytes(fixture.path.read_bytes())
            gate = reconcile.recovery_gate(
                old, now_ns=old["next_eligible_ns"] + 1,
                quiescent_at_ns=old["started_ns"] + reconcile.DISCOVERY_ENVELOPE_NS,
                descendants_absent=True, audit_preserved=True,
            )
            next_id = uuid.uuid4().hex + uuid.uuid4().hex
            row = fixture.policy.connections[fixture.item.connection_id]
            ids = dict(row.state_ids)
            ids["open"] = hashlib.sha256(next_id.encode("ascii")).hexdigest()
            fixture.policy = replace(
                fixture.policy, generation=2, deployment_id=str(uuid.uuid4()),
                connections={fixture.item.connection_id: replace(row, state_ids=ids)},
            )
            fresh = dict(fixture.record)
            fresh.update({"state_id": next_id, "generation": 2,
                          "deployment_id": fixture.policy.deployment_id,
                          "next_eligible_ns": gate})
            fixture.save(fresh)
            fixture.now = gate - 2_000_000_000
            with self.assertRaisesRegex(reconcile.ReconcileError, "budget_exhausted"):
                fixture.run(lambda *_: self.fail("early provider GET"))
            fixture.now = gate - 1_000_000_000
            def runner(command, _timeout, _limit):
                receipt = discovery_receipt(fixture.item, command[command.index("--run-id") + 1],
                                            "open", [7])
                return 0, (json.dumps(receipt) + "\n").encode()
            fixture.run(runner)
            self.assertNotEqual(old["run_ids"], fixture.load()["run_ids"])
            self.assertEqual(old, json.loads(audit.read_text(encoding="ascii")))
        finally:
            fixture.close()


if __name__ == "__main__":
    unittest.main()
