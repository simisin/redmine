# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the native v1 broker with real SQLite transactions and synthetic providers."""

import os
import sqlite3
import stat
import sys
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_core_git_worker import dispatch
from python_core_git_worker_common import connection, stamp
from tools import git_host_change_request_discovered_state as states
from tools import git_host_change_request_discovery_snapshot as discovery
from tools import git_host_change_request_refresh_worker as refresh
from tools import git_host_change_request_snapshot as pages
from tools import git_host_rails_broker as broker
from python_tests.test_git_host_change_request_readback import binding, provider_payload

DISCOVERY_SCHEMA = """
CREATE TABLE git_host_change_request_discovery_runs(id INTEGER PRIMARY KEY,git_host_connection_id,repository_id,
    run_id,requested_state,coverage,operator_binding_sha256,db_identity_sha256,provider_checked_at,recorded_at,
    item_count,provider_page_listed_count,provider_page_full,result_sha256,second_page_listed_count,second_page_request_sha256);
CREATE TABLE git_host_change_request_discovery_items(discovery_run_id,ordinal,number,journal_event_present);
CREATE TABLE git_host_change_request_discovered_state_observations(id INTEGER PRIMARY KEY,git_host_connection_id,
    repository_id,discovery_run_id,run_id,number,provider_state,provider_fetched_at,journal_status,journal_state,
    journal_event_at,comparison,operator_binding_sha256,db_identity_sha256,provider_input_sha256,result_sha256,recorded_at);
"""

SCHEMA = DISCOVERY_SCHEMA + """
CREATE TABLE settings(name);
CREATE TABLE schema_migrations(version);
CREATE TABLE projects(id,status);
CREATE TABLE enabled_modules(project_id,name);
CREATE TABLE repositories(id,project_id,type,git_host_reference_only,git_host_checkpoint_ref,git_host_checkpoint_sha);
CREATE TABLE changesets(repository_id,scmid);
CREATE TABLE git_host_connections(id,project_id,repository_id,active,sync_enabled,provider,
    provider_instance,external_repository_id);
CREATE TABLE git_host_deliveries(id,git_host_connection_id,received_at,sync_status);
CREATE TABLE git_host_change_request_events(id,git_host_connection_id,git_host_delivery_id,number,state,
    title,url,action,event_at,latest_signal_at);
CREATE TABLE git_host_change_request_refresh_requests(id INTEGER PRIMARY KEY,git_host_connection_id,
    git_host_change_request_event_id,number,run_id,db_identity_sha256,status,attempt_count,next_retry_at,
    processed_at,last_error_code,operator_retry_count DEFAULT 0,operator_retried_at,previous_run_id,previous_error_code);
CREATE TABLE git_host_change_request_provider_snapshot_runs(id INTEGER PRIMARY KEY,git_host_connection_id,
    repository_id,run_id,binding_sha256,db_identity_sha256,after_number,has_more,item_count,page_sha256,recorded_at);
CREATE TABLE git_host_change_request_provider_snapshots(id INTEGER PRIMARY KEY,git_host_connection_id,number,
    provider_snapshot_run_id,provider_state,journal_status,journal_state,journal_event_at,comparison,fetched_at);
INSERT INTO projects VALUES(5,1);
INSERT INTO enabled_modules VALUES(5,'repository');
INSERT INTO repositories VALUES(10,5,'Repository::Git',1,NULL,NULL);
INSERT INTO git_host_connections VALUES(41,5,10,1,1,'github','github.com','12345');
INSERT INTO git_host_deliveries VALUES(2,41,'2026-01-01 10:00:00','ignored');
INSERT INTO git_host_change_request_events VALUES(3,41,2,7,'open','Example','https://example.test','opened',
    '2026-01-01 10:00:00','2026-01-01 10:00:00');
"""


def uid():
    return str(uuid.uuid4())


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class NativeWorkersTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.database, self.locks = root / "db", root / "locks"
        self.locks.mkdir(mode=0o700)
        self.db = sqlite3.connect(self.database)
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.db.row_factory = sqlite3.Row
        self.run_id = uid()
        self.b = binding("github")
        with self.db:
            self.db.execute("""INSERT INTO git_host_change_request_refresh_requests
                (id,git_host_connection_id,git_host_change_request_event_id,number,run_id,db_identity_sha256,
                 status,attempt_count) VALUES(4,41,3,7,?,?,'pending',0)""",
                (self.run_id, connection(self.db, 41)["identity"]))

    def call(self, script, *args, timeout=60):
        return dispatch(self.database, self.locks, script, list(map(str, args)))

    def page(self, b, run_id, cursor=6, fetch=None):
        return pages.snapshot(b, cursor, run_id, page=lambda *a: self.call("known_audit", "known_page", *a),
                              bridge=lambda *a, **kw: self.call("snapshot", *a, **kw),
                              fetch=fetch or (lambda *_: provider_payload(b.provider)),
                              token_reader=lambda _: "synthetic", binding_recheck=lambda: b)

    @patch.object(broker.os, "geteuid", return_value=1001)
    def test_server_broker_rejects_partial_or_mixed_configuration_and_scrubs_environment(self, uid):
        prefix = "REDMINE_GIT_BROKER_"
        values = {"DB_ENGINE": "postgresql", "DB_USER": "reader", "DB_WRITER": "worker",
                  "DB_NAME": "redmine", "DB_SOCKET": "/socket", "DRIVER_DIR": "/drivers", "LOCK_DIR": "/locks"}
        policy = broker.client.Policy(1002, 1001, 1001)
        req = dict(script="refresh", argv=["next", "41"], timeout=5, output_limit=2048)
        runner = Mock(return_value=(0, b'{"status":"idle"}\n'))

        def send(config):
            env = {prefix + k: v for k, v in config.items()}
            env.update(PGHOSTADDR="unused", PYTHONPATH="/untrusted", REDMINE_PYTHON_CORE_DB_USER="unrelated")
            with patch.dict(os.environ, env, clear=True):
                return broker.dispatch(req, policy.fetch_uid, policy, runner=runner)

        with patch.object(broker, "_safe_script", return_value=True), patch.object(broker, "_check_driver_tree") as check:
            for key in values:
                with self.subTest(key=key), self.assertRaises(broker.client.BrokerError):
                    send({k: v for k, v in values.items() if k != key})
            for invalid in ({"DB_SOCKET": "relative"}, {"DB_ENGINE": "unknown"}, {"DB_WRITER": "reader"},
                            {"DRIVER_DIR": "relative"}, {"DB_NAME": ""}, {"DB_OTHER": "unused"},
                            {"SQLITE_DB": "/sqlite"}):
                with self.subTest(invalid=invalid), self.assertRaises(broker.client.BrokerError):
                    send(values | invalid)
            runner.assert_not_called()
            self.assertEqual({"status": "idle"}, send(values))
            check.assert_called_once_with(Path("/drivers"), "postgresql")
            command, env = runner.call_args.args[0], runner.call_args.kwargs["env"]
            self.assertEqual(["/usr/bin/python3", "-I", "-S", "-B"], command[:4])
            self.assertEqual(["--server", "/locks", "refresh", "next", "41"], command[5:])
            self.assertEqual(broker._environment() | {prefix + k: v for k, v in values.items() if k != "LOCK_DIR"}, env)

    def test_driver_tree_rejects_untrusted_ancestors_and_nested_links(self):
        drivers = self.locks / "drivers"
        package = drivers / "pymysql"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        with self.assertRaises(broker.client.BrokerError):
            broker._check_driver_tree(drivers, "mysql")
        original = Path.lstat

        def owned(path):
            info = original(path)
            return SimpleNamespace(st_mode=info.st_mode, st_uid=0)

        with patch.object(broker.launcher, "_trusted_path"), patch.object(Path, "lstat", owned):
            broker._check_driver_tree(drivers, "mysql")
            child = package / "nested"
            child.mkdir()
            child.chmod(0o777)
            with self.assertRaises(broker.client.BrokerError):
                broker._check_driver_tree(drivers, "mysql")
            child.chmod(0o755)
            (child / "alias").symlink_to(package)
            with self.assertRaises(broker.client.BrokerError):
                broker._check_driver_tree(drivers, "mysql")

    def test_all_providers_refresh_and_replay(self):
        for name in ("github", "gitlab", "bitbucket", "azure_devops"):
            b = binding(name)
            with self.db:
                self.db.execute("""UPDATE git_host_connections SET provider=?,provider_instance=?,
                    external_repository_id=?""", (name, b.provider_instance, b.external_repository_id))
                self.db.execute("""UPDATE git_host_change_request_refresh_requests
                    SET run_id=?,db_identity_sha256=?,status='pending',processed_at=NULL""",
                    (uid(), connection(self.db, 41)["identity"]))
            def process():
                return refresh.process_one(
                    b, Path("/unused"), bridge=lambda *a, **kw: self.call("refresh", *a, **kw),
                    page_runner=lambda _, cid, cursor, run, timeout: self.page(b, run, cursor),
                    binding_recheck=lambda: b)
            result = process()
            self.assertEqual("completed", result["status"])
            self.assertEqual("idle", process()["status"])
            replay = self.page(b, result["run_id"], fetch=self.fail)
            self.assertTrue(replay["replayed"])
            self.assertEqual("same", replay["requests"][0]["comparison"])
            self.assertEqual("completed", self.call("refresh", "fail", 41, 4, result["run_id"], "timeout")["status"])

    def test_new_delivery_waits_for_provider_timestamp_precision_outside_transaction(self):
        delivered = datetime(2026, 12, 1, 8, 45, 15, 250000, tzinfo=UTC)
        with self.db:
            self.db.execute("UPDATE git_host_deliveries SET received_at=?", (stamp(delivered),))

        def advance(seconds):
            self.assertEqual(0.75, seconds)
            self.db.executescript("BEGIN EXCLUSIVE; COMMIT;")

        with patch("python_core_git_worker.time.time", return_value=delivered.timestamp()), \
                patch("python_core_git_worker.time.sleep", side_effect=advance) as sleep:
            self.assertEqual("ready", self.call("refresh", "next", 41)["status"])
        sleep.assert_called_once()

    def test_retry_backoff_terminal_failure_and_one_operator_retry(self):
        for attempt, minutes in enumerate((5, 15, 60, None), 1):
            result = self.call("refresh", "fail", 41, 4, self.run_id, "timeout")
            self.assertEqual("pending" if minutes else "failed", result["status"])
            row = self.db.execute("SELECT * FROM git_host_change_request_refresh_requests").fetchone()
            self.assertEqual(attempt, row["attempt_count"])
            self.assertEqual({"status": "idle"}, self.call("refresh", "next", 41))
            if minutes:
                delay = datetime.fromisoformat(row["next_retry_at"]) - datetime.now(UTC).replace(tzinfo=None)
                self.assertAlmostEqual(minutes * 60, delay.total_seconds(), delta=5)
                self.db.executescript("UPDATE git_host_change_request_refresh_requests SET next_retry_at=NULL;")
                self.assertEqual("ready", self.call("refresh", "next", 41)["status"])
        meta = pages._metadata_args(self.b)[:4]
        self.assertEqual(self.run_id, self.call("refresh", "inspect_failed", 41, 4, *meta)["run_id"])
        replacement = uid()
        collision = uid()
        self.assertEqual(0, self.page(self.b, collision, 7, fetch=self.fail)["count"])
        with self.assertRaises(ValueError):
            self.call("refresh", "retry_failed", 41, 4, self.run_id, collision, *meta)
        for replayed in (False, True):
            result = self.call("refresh", "retry_failed", 41, 4, self.run_id, replacement, *meta)
            self.assertEqual(dict(status="pending", replayed=replayed, authoritative=False), result)
        for run in (replacement, self.run_id):
            with self.assertRaises(ValueError):
                self.call("refresh", "complete", 41, 4, run)
        with self.assertRaises(ValueError):
            self.call("refresh", "retry_failed", 41, 4, replacement, uid(), *meta)

    def test_atomic_rollback_and_identity_checks(self):
        self.db.executescript("""CREATE TRIGGER deny BEFORE INSERT ON git_host_change_request_provider_snapshots
            BEGIN SELECT RAISE(ABORT,'halt'); END;""")
        with self.assertRaises(sqlite3.Error):
            self.page(self.b, self.run_id)
        self.assertFalse(self.db.execute("SELECT 1 FROM git_host_change_request_provider_snapshot_runs").fetchone())
        self.db.executescript("DROP TRIGGER deny; UPDATE git_host_deliveries SET git_host_connection_id=42;")
        with self.assertRaises(ValueError):
            self.call("refresh", "next", 41)
        self.db.executescript("UPDATE repositories SET git_host_reference_only=0;")
        self.assertEqual({"status": "idle"}, self.call("refresh", "next", 41))
        with self.assertRaises(ValueError):
            self.page(self.b, self.run_id)
        self.db.executescript("INSERT INTO settings VALUES('plugin_example');")
        with self.assertRaises(ValueError):
            self.call("readback", "binding", 41)

    def test_invalid_lock_root_refuses_reads_before_provider_access(self):
        self.locks.chmod(0o755)
        for args in (("refresh", "next", 41), ("readback", "binding", 41)):
            with self.assertRaises(ValueError):
                self.call(*args)

    def test_completion_requires_complete_page_with_matching_owner(self):
        self.page(self.b, self.run_id)
        for update in ("UPDATE git_host_change_request_provider_snapshots SET git_host_connection_id=42",
                       "UPDATE git_host_change_request_provider_snapshots SET git_host_connection_id=41;"
                       "UPDATE git_host_change_request_provider_snapshot_runs SET item_count=2"):
            self.db.executescript(update)
            with self.assertRaises(ValueError):
                self.call("refresh", "complete", 41, 4, self.run_id)
            self.assertEqual("ready", self.call("refresh", "next", 41)["status"])

    def test_source_check_includes_cached_python_code(self):
        root = self.database.parent
        tools = root / "tools"
        cache = tools / "__pycache__"
        cache.mkdir(parents=True)
        source = tools / "example.py"
        source.touch()
        bytecode = cache / "example.pyc"
        bytecode.touch()

        def metadata(path):
            mode = stat.S_IFREG if path in (source, bytecode) else stat.S_IFDIR
            return SimpleNamespace(st_uid=1000 if path == bytecode else 0, st_mode=mode | 0o700)

        with patch.object(broker, "ROOT", root), patch.object(Path, "lstat", metadata):
            self.assertFalse(broker._safe_script(source, native=True))
            bytecode.unlink()
            self.assertTrue(broker._safe_script(source, native=True))

    def test_journal_and_checkpoint_rules(self):
        self.assertIsNone(self.call("readback", 41, 99)["observation"])
        self.assertEqual([7], self.call("readback", "observed", 41, "7,9")["observed_numbers"])
        self.assertFalse(self.call("readback", "sync_binding", 41, 10)["work_present"])
        self.db.executescript("""INSERT INTO changesets VALUES(10,'abc');
            INSERT INTO git_host_change_request_events SELECT 4,41,2,7,'closed',title,url,'closed',event_at,
                latest_signal_at FROM git_host_change_request_events;""")
        self.assertEqual({"status": "unavailable"}, self.call("readback", "sync_binding", 41, 10))
        self.assertEqual("conflict", self.call("readback", 41, 7)["observation"]["status"])
        self.assertEqual("indeterminate", self.page(self.b, self.run_id)["requests"][0]["comparison"])
        self.db.executescript("UPDATE git_host_change_request_provider_snapshots SET provider_state='merged';")
        with self.assertRaises(ValueError):
            self.page(self.b, self.run_id)

    def discovery_args(self, numbers, two=False, checked=None):
        checked = checked or now()
        rows = [(i, n, n == 7) for i, n in enumerate(numbers)]
        encoded = ",".join(f"{i}:{n}:{int(p)}" for i, n, p in rows)
        digest = discovery.binding_sha256(self.b)
        common = [41, self.run_id, *discovery._metadata_args(self.b), "open"]
        if two:
            checksum = discovery.result_sha256_two(self.b, self.run_id, 10, len(rows)-10, "a"*64, checked, rows)
            extra = [2, len(rows)-10, "a"*64]
        else:
            checksum = discovery.result_sha256(self.b, self.run_id, "open", len(rows), checked, rows)
            extra = []
        return (["discovery_snapshot", "persist", *common, min(len(rows), 10), checked, digest, encoded, checksum, *extra],
                ["discovery_snapshot", "lookup", *common, digest, *extra[:1]])

    def test_concurrent_two_page_discovery_and_missing_journal(self):
        save, lookup = self.discovery_args(range(1, 13), two=True)
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(lambda _: self.call(*save), range(2)))
        self.assertCountEqual([False, True], [r["receipt"]["replayed"] for r in answers])
        result = self.call(*lookup)["receipt"]
        self.assertEqual(12, result["count"])
        self.assertEqual(11, len(result["possible_missing_event_numbers"]))
        self.assertNotIn(7, result["possible_missing_event_numbers"])
        for n, expected in ((7, "same"), (11, "missing_from_journal")):
            run = uid()
            args = [41, self.run_id, run, n, *discovery._metadata_args(self.b), discovery.binding_sha256(self.b)]
            self.assertEqual("eligible", self.call("discovered_state", "lookup", *args)["status"])
            fetched = now()
            digest = states.provider_input_sha256(self.b, self.run_id, run, n, "open", fetched)
            result = self.call("discovered_state", "persist", *args, "open", fetched, digest)
            self.assertEqual(expected, result["receipt"]["comparison"])
            self.assertTrue(self.call("discovered_state", "lookup", *args)["receipt"]["replayed"])
        self.db.executescript("UPDATE git_host_change_request_discovery_items SET journal_event_present=0;")
        with self.assertRaises(ValueError):
            self.call(*lookup)
        with self.assertRaises(ValueError):
            self.call("discovered_state", "lookup", *args)

    def test_discovery_age_membership_and_live_journal(self):
        old = (datetime.now(UTC) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.assertRaises(ValueError):
            self.call(*self.discovery_args([7], checked=old)[0])
        self.assertEqual(0, self.call(*self.discovery_args([])[0])["receipt"]["count"])
        self.run_id = uid()
        save, lookup = self.discovery_args([7])
        self.call(*save)
        with self.assertRaises(ValueError):
            self.call("discovered_state", "lookup", 41, self.run_id, uid(), 42,
                      *discovery._metadata_args(self.b), discovery.binding_sha256(self.b))
        result = states.discovered_state(
            self.b, self.run_id, uid(), 7, bridge=lambda *a, **kw: self.call("discovered_state", *a, **kw),
            fetch=lambda *a, **kw: provider_payload("github"), token_reader=lambda _: "synthetic",
            binding_recheck=lambda: self.b)
        self.assertEqual("same", result["comparison"])
        self.db.executescript("DELETE FROM git_host_change_request_events;")
        self.assertTrue(self.call(*lookup)["receipt"]["replayed"])
        self.run_id = uid()
        with self.assertRaises(ValueError):
            self.call(*self.discovery_args([7])[0])

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() != 0, "Nonroot Linux broker")
    def test_isolated_broker_process_no_rails_fallback(self):
        policy = broker.client.Policy(os.geteuid()+1, os.geteuid(), os.getegid())
        runner = Mock(wraps=broker.run_bounded)
        def execute(script, *args, check=False):
            req = dict(script=script, argv=list(map(str, args)), output_limit=2048, timeout=10)
            return broker.dispatch(req, policy.fetch_uid, policy, runner=runner, check_source=check)

        with patch.dict(os.environ, REDMINE_GIT_BROKER_SQLITE_DB=str(self.database),
                        REDMINE_GIT_BROKER_LOCK_DIR=str(self.locks)):
            with patch.object(broker, "_safe_script", return_value=False):
                with self.assertRaises(broker.client.BrokerError):
                    execute("refresh", "next", 41, check=True)
            self.assertFalse(runner.called)
            self.assertEqual(self.run_id, execute("refresh", "next", 41)["run_id"])
            save, lookup = self.discovery_args([])
            self.assertFalse(execute(*save)["receipt"]["replayed"])
            self.assertTrue(execute(*lookup)["receipt"]["replayed"])
            self.db.executescript("INSERT INTO settings VALUES('plugin_example');")
            with self.assertRaises(broker.client.BrokerError):
                execute("refresh", "next", 41)
            del os.environ["REDMINE_GIT_BROKER_LOCK_DIR"]
            with self.assertRaises(broker.client.BrokerError):
                execute("refresh", "next", 41)
        self.assertEqual(4, runner.call_count)
        for invocation in runner.call_args_list:
            self.assertEqual(["/usr/bin/python3", "-I", "-S", "-B"], invocation.args[0][:4])
