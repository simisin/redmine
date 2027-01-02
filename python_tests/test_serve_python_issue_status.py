# SPDX-License-Identifier: GPL-2.0-or-later
"""Direct HTTPS entry point and cold SQLite startup checks."""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import signal
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import serve_python_issue_status as service  # noqa: E402
from python_issue_status_supervisor import _database_reader  # noqa: E402
from python_front_controller import ProxyLimits  # noqa: E402


class ServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.db = root / "app.db"
        self.secret = root / "secret"
        self.key = root / "key"
        self.secret.write_bytes(b"a" * 128 + b"\n")
        self.key.touch()
        self.secret.chmod(0o600)
        self.key.chmod(0o600)
        self.argv = [
            "--root", str(root), "--ruby", "/usr/bin/ruby", "--public-host", "example.test",
            "--database", str(self.db), "--socket", str(root / "puma.sock"),
            "--cert-file", str(self.key), "--key-file", str(self.key),
            "--secret-file", str(self.secret), "--release-sha256", "1" * 64,
            "--gemfile-sha256", "2" * 64, "--lock-sha256", "3" * 64,
            "--gem-path", "/opt/gems",
        ]

    def test_cold_wal_reader_allows_writes_and_checkpoints(self):
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("CREATE TABLE example (id INTEGER)")
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        wal = Path(str(self.db) + "-wal")
        self.assertFalse(wal.exists())
        info = self.db.stat()
        with _database_reader(self.db, (info.st_dev, info.st_ino)):
            self.assertTrue(wal.exists())
            with closing(sqlite3.connect(self.db, timeout=0)) as writer:
                writer.execute("INSERT INTO example VALUES (1)")
                writer.commit()
                self.assertEqual(writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone(),
                                 (0, 0, 0))

    def test_missing_database_and_linked_sidecars_are_rejected(self):
        with self.assertRaises(OSError), _database_reader(self.db, (0, 0)):
            self.fail("missing file")
        self.assertFalse(self.db.exists())
        self.db.touch()
        info = self.db.stat()
        Path(str(self.db) + "-wal").symlink_to(self.secret)
        with self.assertRaises(ValueError), _database_reader(self.db, (info.st_dev, info.st_ino)):
            self.fail("unexpected WAL")

    @mock.patch.object(service, "supervised_issue_status_front")
    def test_configuration_errors_do_not_start_rails(self, launch):
        with mock.patch.object(sys, "stderr"):
            for extra in (["--port", "0"], ["--listen", "invalid"]):
                with self.assertRaises(SystemExit):
                    service.main(self.argv + extra)
            with self.assertRaises(SystemExit):
                service.main(self.argv[:-2])
            self.key.chmod(0o644)
            with self.assertRaises(ValueError):
                service.main(self.argv)
            self.key.chmod(0o600)
            self.secret.chmod(0o644)
            with self.assertRaises(ValueError):
                service.main(self.argv)
            self.secret.chmod(0o600)
            self.secret.write_bytes(b"z" * 128)
            with self.assertRaises(ValueError):
                service.main(self.argv)
        launch.assert_not_called()

    def test_protected_default_and_explicit_rollback(self):
        default = service._options(self.argv)
        self.assertTrue(default.direct and default.reference_json and default.reference_xml and default.roles)
        old = service._options(self.argv + ["--status-only"])
        self.assertFalse(old.direct or old.reference_json or old.reference_xml or old.roles)
        for option in ("--reference-json", "--reference-xml", "--roles"):
            self.assertFalse(service._options(self.argv + [option]).direct)
            with mock.patch.object(sys, "stderr"), self.assertRaises(SystemExit):
                service._options(self.argv + ["--status-only", option])

    def test_termination_during_launch_or_server_exit_always_reaps(self):
        previous = signal.getsignal(signal.SIGTERM)
        for early in (True, False):
            stopped = []

            @contextmanager
            def launch(**options):
                self.assertTrue(options["release_pin"].protected)
                self.assertEqual(options["reference_json"], not early)
                self.assertEqual(options["reference_xml"], early)
                self.assertEqual(options["roles"], early)
                self.assertEqual(options["gem_paths"], (Path("/opt/gems"),))
                if early:
                    signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
                try:
                    yield mock.Mock(limits=ProxyLimits(), issue_status_owned_responses=0)
                finally:
                    stopped.append(True)

            with (mock.patch.object(service, "supervised_issue_status_front", launch),
                  mock.patch.object(service.uvicorn, "Server") as server,
                  mock.patch.object(sys, "stderr")):
                server.return_value.run.side_effect = lambda: signal.getsignal(
                    signal.SIGTERM)(signal.SIGTERM, None)
                service.main(self.argv + (["--reference-xml", "--roles"] if early else ["--reference-json"]))
                config = server.call_args.args[0]
                self.assertFalse(config.proxy_headers)
                self.assertFalse(config.access_log)
                self.assertTrue(config.is_ssl)
                self.assertEqual((config.host, config.port, config.workers), ("127.0.0.1", 8443, 1))
                self.assertEqual(server.return_value.run.call_count, int(not early))
            self.assertEqual(stopped, [True])
            self.assertEqual(signal.getsignal(signal.SIGTERM), previous)
