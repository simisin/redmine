# SPDX-License-Identifier: GPL-2.0-or-later
"""Failure controls for the real first-party plugin bridge probe."""

from __future__ import annotations

import asyncio
import errno
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing, redirect_stderr
from pathlib import Path
from unittest import mock

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import plugin_contract_bridge_probe as bridge  # noqa: E402
from python_issue_status_route import (  # noqa: E402
    IssueStatusRouteUnavailable,
    issue_status_approved_json,
)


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

    def test_test_only_override_does_not_change_production_admission(self) -> None:
        self.assertFalse(bridge.PythonFrontController._owner_admitted(None))
        self.assertTrue(bridge._TestOnlyOwnerFront._owner_admitted(None))
        production_source = (Path(__file__).resolve().parent.parent /
                             "tools/python_front_controller.py").read_text()
        self.assertNotIn("plugin_contract_bridge_probe", production_source)
        self.assertEqual(("GET", bridge.OWNER_PATH, "https", b"identity", b""),
                         (bridge.OWNER_REQUEST.method, bridge.OWNER_REQUEST.path,
                          bridge.OWNER_REQUEST.scheme,
                          bridge.OWNER_REQUEST.accept_encoding,
                          bridge.OWNER_REQUEST.body))

    def test_request_observer_delegates_without_rewriting_response(self) -> None:
        class Native(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                return httpx.Response(200, content=b"native", request=request)

        observed = []
        transport = bridge._ObservedUdsTransport(Native(), observed)
        request = httpx.Request("GET", "http://redmine.example.test/issue_statuses.json")
        response = asyncio.run(transport.handle_async_request(request))
        self.assertEqual((200, b"native"), (response.status_code, response.content))
        self.assertEqual([("GET", b"/issue_statuses.json", (b"host",), False)], observed)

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

        malformed = _response(204, b"", private=True)
        malformed.headers[bridge.ISSUE_STATUS_JSON_DIGEST_HEADER.decode()] = "bad-digest"
        with self.assertRaisesRegex(bridge.ProbeError, "owner-private-shape"):
            bridge.require_positive_owner_control(self.native, malformed, self.front)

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
                self.second = await receive()
                await send({"type": "http.response.start", "status": 200, "headers": []})
                await send({"type": "http.response.body", "body": b"owned"})

        app = App()
        result = asyncio.run(bridge._owner_front(app))
        self.assertEqual(b"/issue_statuses.json", app.scope["raw_path"])
        self.assertEqual("https", app.scope["scheme"])
        self.assertEqual({"type": "http.request", "body": b"", "more_body": False},
                         app.first)
        self.assertEqual({"type": "http.disconnect"}, app.second)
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

    def test_source_and_lock_failures_emit_only_fixed_stages(self) -> None:
        source = Path(__file__).resolve().parent.parent

        def assert_stage(args: list[str], stage: str) -> None:
            output = io.StringIO()
            with redirect_stderr(output):
                self.assertEqual(2, bridge.main(args))
            self.assertEqual(f"plugin-bridge: {stage}\n", output.getvalue())

        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "absent"
            lock = Path(directory) / "Gemfile.lock"
            lock.write_bytes(b"test-only")
            assert_stage(["--source", str(missing), "--lock-file", str(lock)],
                         "source-unavailable")
            with mock.patch.object(bridge.os, "access", return_value=False):
                assert_stage(["--source", str(source), "--lock-file", str(lock)],
                             "source-unavailable")
            assert_stage(["--source", str(source), "--lock-file", str(missing)],
                         "missing-lock-file")
            original_open = Path.open

            def deny_lock(path, *args, **kwargs):
                if path == lock:
                    raise PermissionError(errno.EACCES, "synthetic denial")
                return original_open(path, *args, **kwargs)

            with mock.patch.object(Path, "open", deny_lock):
                assert_stage(["--source", str(source), "--lock-file", str(lock)],
                             "lock-file-unavailable")

    def test_viewer_denial_rejects_write_or_success_response(self) -> None:
        before = (10, "Original", 0, "Original")
        denied = _response(403, b"denied")
        bridge.require_viewer_denial(denied, denied, before, before, before, before,
                                     (1, 1), (1, 1))
        for response, after in (
            (_response(200, b"changed"), before),
            (denied, (10, "Changed", 0, "Changed")),
            (denied, (11, "Original", 1, "Unauthorized bridge change")),
        ):
            with self.subTest(status=response.status_code, after=after):
                with self.assertRaises(bridge.ProbeError):
                    bridge.require_viewer_denial(denied, response, before, before,
                                                 before, after, (1, 1), (1, 1))

    def test_viewer_denial_rejects_unrelated_committed_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "viewer.sqlite3"
            with closing(sqlite3.connect(database)) as writer:
                writer.execute("CREATE TABLE audit (event TEXT)")
                writer.commit()
                with closing(bridge._database_observer(database,
                             time.monotonic() + 5)) as observer:
                    before_version = bridge._data_version(observer, time.monotonic() + 5)
                    writer.execute("INSERT INTO audit VALUES ('unrelated write')")
                    writer.commit()
                    after_version = bridge._data_version(observer, time.monotonic() + 5)
            self.assertNotEqual(before_version, after_version)
            unchanged_issue = (10, "Original", 0, "Original")
            denied = _response(403, b"denied")
            with self.assertRaisesRegex(bridge.ProbeError,
                                        "viewer-no-database-write"):
                bridge.require_viewer_denial(
                    denied, denied, unchanged_issue, unchanged_issue,
                    unchanged_issue, unchanged_issue,
                    (before_version, 1), (after_version, 1),
                )

    def test_final_loaded_boot_rejects_missing_hook_write(self) -> None:
        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

        native = _response(200, self.native.content)
        login = _response(302, b"")
        created = _response(302, b"")
        created.headers["location"] = "/issues/11"
        before = (10, "Original", 0, "Changed by plugin hook")
        after = (11, "Original", 0, "Plugin hook contract")
        app = mock.Mock(issue_status_owned_responses=0)
        with mock.patch.object(bridge, "_direct_client", return_value=Client()), \
             mock.patch.object(bridge, "_front_client", return_value=(app, Client())), \
             mock.patch.object(bridge, "_owner_app"), \
             mock.patch.object(bridge, "_owner_front", new_callable=mock.AsyncMock,
                               return_value=bridge.OwnerResult(200, native.content, (), 0)), \
             mock.patch.object(bridge, "_request", new_callable=mock.AsyncMock,
                               side_effect=[native, native, _response(403, b""),
                                            login, created]) as request, \
             mock.patch.object(bridge, "_database_state", side_effect=[before, after]):
            with self.assertRaisesRegex(bridge.ProbeError, "loaded-hook-write"):
                asyncio.run(bridge.loaded_control(Path("/tmp/unused.sock"),
                                                  Path("/tmp/unused.sqlite3"),
                                                  native.content,
                                                  time.monotonic() + 5))
        self.assertEqual(("POST", "/issues"), request.await_args_list[-1].args[1:3])

    def test_missing_plugin_route_fails_loaded_control(self) -> None:
        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

        native = _response(200, self.native.content)
        missing = _response(404, b"missing")
        fallback = bridge.OwnerResult(200, native.content, (), 0)
        with mock.patch.object(bridge, "_direct_client", return_value=Client()), \
             mock.patch.object(bridge, "_request", new_callable=mock.AsyncMock,
                               side_effect=[native, native, missing]), \
             mock.patch.object(bridge, "_owner_app"), \
             mock.patch.object(bridge, "_owner_front", new_callable=mock.AsyncMock,
                               return_value=fallback):
            with self.assertRaisesRegex(bridge.ProbeError,
                                        "loaded-plugin-route-missing"):
                asyncio.run(bridge.loaded_control(Path("/tmp/unused.sock"),
                                                  Path("/tmp/unused.sqlite3"),
                                                  native.content, time.monotonic() + 5))


class ScratchControlsTest(unittest.TestCase):
    def test_prepare_pins_and_verifies_the_captured_source_commit(self) -> None:
        class StopAfterCheckout(Exception):
            pass

        commit = b"a" * 40
        for checked_out in (commit, b"b" * 40):
            with self.subTest(checked_out=checked_out == commit):
                probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                                     Path(__file__).resolve())
                try:
                    with mock.patch.object(probe, "_capture",
                                           side_effect=[commit, checked_out]) as capture, \
                         mock.patch.object(probe, "_run") as run, \
                         mock.patch.object(bridge.shutil, "copyfile",
                                           side_effect=StopAfterCheckout):
                        expected = (StopAfterCheckout if checked_out == commit
                                    else bridge.ProbeError)
                        with self.assertRaises(expected):
                            probe.prepare()
                    self.assertEqual(commit.decode(), run.call_args.args[1][-1])
                    self.assertEqual(probe.worktree, capture.call_args.kwargs["cwd"])
                    self.assertEqual(2, capture.call_count)
                    self.assertTrue(probe.worktree_added)
                finally:
                    if probe.root is not None:
                        shutil.rmtree(probe.root)

    def test_synchronous_timeout_kills_descendant_group(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                                 Path(__file__).resolve())
            probe.root = Path(directory)
            probe.tree = Path(directory)
            probe.deadline = time.monotonic() + 5
            probe.run_deadline = time.monotonic() + 0.3
            command = [sys.executable, "-c", "import subprocess,sys,time;"
                       "subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
                       "time.sleep(60)"]
            with self.assertRaises(bridge.ProbeError):
                probe._run("timed-command", command)
            self.assertEqual(1, len(probe.processes))
            self.assertFalse(bridge._group_alive(probe.processes[0].pid))
            self.assertFalse(probe.active_groups)

    def test_exited_leader_with_descendant_fails_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                                 Path(__file__).resolve())
            probe.root = Path(directory)
            probe.tree = Path(directory)
            command = [sys.executable, "-c", "import subprocess,sys;"
                       "subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])"]
            with self.assertRaises(bridge.ProbeError):
                probe._run("orphan-command", command, timeout=3)
            self.assertFalse(bridge._group_alive(probe.processes[0].pid))
            self.assertFalse(probe.active_groups)

    def test_stalled_cleanup_workers_are_killed(self) -> None:
        probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                             Path(__file__).resolve())
        probe.deadline = time.monotonic() + 5
        for stage in ("mask-worker", "scratch-remove"):
            with self.subTest(stage=stage):
                self.assertFalse(probe._cleanup_command(
                    stage, [sys.executable, "-c", "import time;time.sleep(60)"],
                    limit=0.1,
                ))
                self.assertFalse(bridge._group_alive(probe.processes[-1].pid))
        self.assertFalse(probe.active_groups)

    def test_cleanup_worker_masks_then_removes_only_private_scratch(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="redmine-plugin-bridge-"))
        try:
            raw = root / "stage.raw"
            bridge._private_file(raw, b"synthetic private line\n")
            self.assertEqual(0, bridge._cleanup_worker("mask", root))
            self.assertEqual(b"X" * raw.stat().st_size,
                             (root / "stage.raw.masked").read_bytes())
            self.assertEqual(0, bridge._cleanup_worker("remove", root))
            self.assertFalse(root.exists())
        finally:
            if root.exists():
                shutil.rmtree(root)

        with tempfile.TemporaryDirectory() as unrelated:
            outside = Path(unrelated)
            self.assertEqual(2, bridge._cleanup_worker("remove", outside))
            self.assertTrue(outside.exists())

    def test_residual_record_is_private_and_contains_no_raw_log(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="redmine-plugin-bridge-"))
        with tempfile.TemporaryDirectory() as manifest_dir:
            probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                                 Path(__file__).resolve())
            probe.root = root
            probe.residual_dir = Path(manifest_dir)
            raw = root / "stage.raw"
            bridge._private_file(raw, b"synthetic marker only in raw log")
            try:
                with mock.patch.object(probe, "_cleanup_command", return_value=False):
                    with self.assertRaisesRegex(bridge.ProbeError, "cleanup"):
                        probe.cleanup()
                manifest = probe.residual_manifest
                self.assertIsNotNone(manifest)
                self.assertTrue(bridge._mode_600(manifest))
                document = json.loads(manifest.read_text())
                self.assertEqual(str(root), document["scratch"])
                self.assertNotIn("synthetic marker only in raw log", manifest.read_text())
            finally:
                shutil.rmtree(root)

    def test_unstoppable_owned_group_creates_private_residual_record(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="redmine-plugin-bridge-"))
        with tempfile.TemporaryDirectory() as manifest_dir:
            probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                                 Path(__file__).resolve())
            probe.root = root
            probe.residual_dir = Path(manifest_dir)
            probe.deadline = time.monotonic() + 10
            child = subprocess.Popen(
                [sys.executable, "-c", "import signal,time;"
                 "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                 "print('ready',flush=True);time.sleep(60)"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                self.assertEqual(b"ready\n", child.stdout.readline())
                probe.processes.append(child)
                probe.active_groups.add(child.pid)
                with mock.patch.object(bridge, "_signal_group",
                                       side_effect=bridge.ProbeError("injected-signal-failure")):
                    with self.assertRaisesRegex(bridge.ProbeError, "cleanup"):
                        probe.cleanup()
                self.assertIsNotNone(probe.residual_manifest)
                self.assertTrue(bridge._mode_600(probe.residual_manifest))
                record = json.loads(probe.residual_manifest.read_text())
                self.assertIn(child.pid, record["active_groups"])
            finally:
                if child.poll() is None:
                    os.killpg(child.pid, bridge.signal.SIGKILL)
                    child.wait(timeout=5)
                child.stdout.close()
                if root.exists():
                    shutil.rmtree(root)

    def test_transient_process_scan_failure_still_cleans_and_records(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="redmine-plugin-bridge-"))
        with tempfile.TemporaryDirectory() as manifest_dir:
            probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                                 Path(__file__).resolve())
            probe.root = root
            probe.residual_dir = Path(manifest_dir)
            probe.deadline = time.monotonic() + 10
            child = subprocess.Popen(
                [sys.executable, "-c", "import signal,time;"
                 "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                 "print('ready',flush=True);time.sleep(60)"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            original = bridge._group_members
            first = True

            def transient(group):
                nonlocal first
                if first:
                    first = False
                    raise OSError("injected process scan race")
                return original(group)

            try:
                self.assertEqual(b"ready\n", child.stdout.readline())
                probe.processes.append(child)
                probe.active_groups.add(child.pid)
                with mock.patch.object(bridge, "_group_members", side_effect=transient):
                    with self.assertRaisesRegex(bridge.ProbeError, "cleanup"):
                        probe.cleanup()
                self.assertIsNotNone(child.poll())
                self.assertFalse(root.exists())
                record = json.loads(probe.residual_manifest.read_text())
                self.assertIn("process-group", record["failures"])
                self.assertTrue(record["cleanup_verified_zero"])
            finally:
                if child.poll() is None:
                    os.killpg(child.pid, bridge.signal.SIGKILL)
                    child.wait(timeout=5)
                child.stdout.close()
                if root.exists():
                    shutil.rmtree(root)

    def test_per_pid_process_scan_errors_fail_closed(self) -> None:
        cases = (("read_text", PermissionError(errno.EACCES, "injected denial")),
                 ("stat", OSError(errno.EIO, "injected I/O error")))
        for operation, injected in cases:
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as directory:
                probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                                     Path(__file__).resolve())
                probe.residual_dir = Path(directory)
                probe.deadline = time.monotonic() + 10
                child = subprocess.Popen(
                    [sys.executable, "-c", "import signal,time;"
                     "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                     "print('ready',flush=True);time.sleep(60)"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                try:
                    self.assertEqual(b"ready\n", child.stdout.readline())
                    probe.processes.append(child)
                    probe.active_groups.add(child.pid)
                    self.assertIn((child.pid, os.geteuid()), bridge._group_members(child.pid))
                    denied_path = Path(f"/proc/{child.pid}")
                    original = getattr(Path, operation)

                    def fail_owned_path(path, *args, **kwargs):
                        if path == (denied_path / "stat" if operation == "read_text"
                                    else denied_path):
                            raise injected
                        return original(path, *args, **kwargs)

                    with mock.patch.object(Path, operation, fail_owned_path):
                        with self.assertRaises(type(injected)):
                            bridge._group_members(child.pid)
                        self.assertTrue(bridge._group_alive(child.pid))
                        with self.assertRaises(type(injected)):
                            bridge._signal_group(child.pid, bridge.signal.SIGTERM)
                        self.assertIsNone(child.poll())
                        with self.assertRaisesRegex(bridge.ProbeError, "cleanup"):
                            probe.cleanup()
                        self.assertIsNone(child.poll())
                    self.assertIsNotNone(probe.residual_manifest)
                    self.assertTrue(bridge._mode_600(probe.residual_manifest))
                    record = json.loads(probe.residual_manifest.read_text())
                    self.assertIn("process-group", record["failures"])
                    self.assertIn(child.pid, record["active_groups"])
                    self.assertFalse(record["cleanup_verified_zero"])
                finally:
                    if child.poll() is None:
                        os.killpg(child.pid, bridge.signal.SIGKILL)
                        child.wait(timeout=5)
                    child.stdout.close()

    @staticmethod
    def _issue_status_database(path: Path) -> None:
        with closing(sqlite3.connect(path)) as database, database:
            database.executescript(
                "CREATE TABLE settings (id INTEGER, name TEXT, value TEXT);"
                "INSERT INTO settings VALUES (1, 'login_required', '0');"
                "INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');"
                "CREATE TABLE users (id INTEGER, type TEXT, status INTEGER, lastname TEXT);"
                "INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');"
                "CREATE TABLE issue_statuses (id INTEGER, position INTEGER, "
                "is_closed INTEGER, name TEXT, description TEXT);"
                "INSERT INTO issue_statuses VALUES (1, 1, 0, 'New', NULL);"
            )
        os.chmod(path, 0o600)

    def test_changed_digest_and_missing_wal_sidecars_fail_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "statuses.sqlite3"
            self._issue_status_database(database)
            previous_tz = os.environ.get("TZ")
            os.environ["TZ"] = "UTC"
            time.tzset()
            try:
                with self.assertRaisesRegex(IssueStatusRouteUnavailable, "changed"):
                    issue_status_approved_json(database, expected_anonymous_id=7,
                                               expected_count=1, expected_digest="a" * 64)
                with closing(sqlite3.connect(database)) as connection, connection:
                    connection.execute("PRAGMA journal_mode=WAL")
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(f"{database}{suffix}")
                    if sidecar.exists():
                        sidecar.unlink()
                with self.assertRaises(IssueStatusRouteUnavailable):
                    issue_status_approved_json(database, expected_anonymous_id=7,
                                               expected_count=1, expected_digest="a" * 64)
            finally:
                if previous_tz is None:
                    os.environ.pop("TZ", None)
                else:
                    os.environ["TZ"] = previous_tz
                time.tzset()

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
            with closing(sqlite3.connect(source)) as database, database:
                database.execute("CREATE TABLE users (login TEXT)")
                database.executemany("INSERT INTO users VALUES (?)",
                                     [("jsmith",), ("someone",)])
            bridge._backup(source, target)
            self.assertTrue(bridge._mode_600(target))
            with closing(sqlite3.connect(target)) as database, database:
                database.execute("INSERT INTO users VALUES ('new')")
                self.assertEqual(3, database.execute(
                    "SELECT count(*) FROM users"
                ).fetchone()[0])
            with closing(sqlite3.connect(source)) as database, database:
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
            probe.run_deadline = probe.deadline - bridge.CLEANUP_RESERVE_SECONDS
            with mock.patch.object(probe, "_spawn") as spawn:
                with self.assertRaises(bridge.ProbeError):
                    probe._run("late", ["true"])
                spawn.assert_not_called()

    def test_expired_run_deadline_still_kills_owned_process(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                                 Path(__file__).resolve())
            probe.run_deadline = time.monotonic() - 1
            socket = Path(directory) / "owned.sock"
            socket.touch()
            child = subprocess.Popen(
                [sys.executable, "-c", "import signal,time;"
                 "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                 "print('ready',flush=True);time.sleep(60)"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                self.assertEqual(b"ready\n", child.stdout.readline())
                probe.stop_puma(child, socket)
                self.assertIsNotNone(child.poll())
                self.assertFalse(socket.exists())
            finally:
                if child.poll() is None:
                    os.killpg(child.pid, bridge.signal.SIGKILL)
                    child.wait(timeout=5)
                child.stdout.close()

    def test_cleanup_failure_is_reported_after_scratch_removal(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="redmine-plugin-bridge-"))
        probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                             Path(__file__).resolve())
        probe.root = root
        raw = root / "bad.raw"
        raw.write_bytes(b"synthetic")
        os.chmod(raw, 0o644)
        probe.logs.append(raw)
        with tempfile.TemporaryDirectory() as manifest_dir:
            probe.residual_dir = Path(manifest_dir)
            with self.assertRaisesRegex(bridge.ProbeError, "cleanup"):
                probe.cleanup()
            self.assertFalse(root.exists())
            self.assertIsNotNone(probe.residual_manifest)
            self.assertTrue(bridge._mode_600(probe.residual_manifest))
            record = json.loads(probe.residual_manifest.read_text())
            self.assertIn("mask-worker", record["failures"])
            self.assertTrue(record["cleanup_verified_zero"])
            self.assertFalse(record["scratch_remaining"])
            self.assertEqual([], record["active_groups"])
            self.assertIs(record["registered_worktree"], False)

    def test_expired_total_deadline_still_kills_process_in_cleanup(self) -> None:
        probe = bridge.Probe(Path(__file__).resolve().parent.parent,
                             Path(__file__).resolve())
        manifest_dir = tempfile.TemporaryDirectory()
        probe.residual_dir = Path(manifest_dir.name)
        child = subprocess.Popen(
            [sys.executable, "-c", "import signal,time;"
             "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
             "print('ready',flush=True);time.sleep(60)"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            self.assertEqual(b"ready\n", child.stdout.readline())
            probe.processes.append(child)
            probe.active_groups.add(child.pid)
            probe.deadline = time.monotonic() - 1
            with self.assertRaisesRegex(bridge.ProbeError, "cleanup"):
                probe.cleanup()
            self.assertIsNotNone(child.poll())
        finally:
            if child.poll() is None:
                os.killpg(child.pid, bridge.signal.SIGKILL)
                child.wait(timeout=5)
            child.stdout.close()
            manifest_dir.cleanup()


if __name__ == "__main__":
    unittest.main()
