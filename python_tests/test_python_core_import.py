# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the conversion and comparison path without requiring running servers."""

import datetime
import io
import os
import socket
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import python_core_import as importer
import python_core_migrate as offline


class Source:
    def __init__(self, template):
        self.columns, self.keys, self.counters, self.data = {}, {}, {}, {}
        for table, in template.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name!='sqlite_sequence'"):
            fields = template.execute("SELECT name,type,pk FROM pragma_table_info(?)", (table,)).fetchall()
            self.keys[table] = [n for n, _, pk in fields if pk]
            self.columns[table] = {n: t.lower() for n, t, _ in fields}
            if self.keys[table] == ["id"]:
                self.counters[table] = 100
            self.data[table] = []
        self.columns["wiki_contents"]["body"] = "bytea"
        self.columns["issues"]["created"] = "timestamp without time zone"
        self.data["schema_migrations"] = list(template.execute("SELECT version FROM schema_migrations ORDER BY version"))
        self.data["users"] = [(4, "日本語", True)]
        self.data["projects"] = [(3, "Private")]
        self.data["projects_trackers"] = [(3, 2), (3, 2), (3, 5)]
        self.data["wiki_contents"] = [(9, b"\0\xff")]
        self.data["issues"] = [(8, 3, datetime.datetime(2026, 10, 5, 12, 30, 15, 9), datetime.date(2026, 10, 6), 1.25)]
        self.data["tokens"] = [(2, "never-display-this")]

    def layout(self):
        return self.columns, self.keys, dict(self.counters)

    def rows(self, table, fields, order):
        for row in self.data[table]:
            yield tuple(importer._convert(v, k) for v, k in zip(row, fields.values(), strict=True))


@unittest.skipUnless(os.name == "posix", "The standalone store requires POSIX")
class ServerImportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.args = SimpleNamespace(template=self.root / "template", output=self.root / "copy",
                                    files=self.root / "files", operation="copy")
        self.args.files.mkdir(mode=0o700)
        with closing(sqlite3.connect(self.args.template)) as db, db:
            db.executescript("""
                CREATE TABLE schema_migrations(version TEXT PRIMARY KEY);
                CREATE TABLE settings(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT,value TEXT);
                CREATE TABLE users(id INTEGER PRIMARY KEY AUTOINCREMENT,login TEXT,admin BOOLEAN);
                CREATE UNIQUE INDEX user_login ON users(login);
                CREATE TABLE tokens(id INTEGER PRIMARY KEY AUTOINCREMENT,secret TEXT);
                CREATE TABLE projects(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT);
                CREATE TABLE issues(id INTEGER PRIMARY KEY AUTOINCREMENT,project_id INTEGER REFERENCES projects(id),
                                    created DATETIME,due DATE,hours FLOAT);
                CREATE TABLE journals(id INTEGER PRIMARY KEY AUTOINCREMENT);
                CREATE TABLE attachments(id INTEGER PRIMARY KEY AUTOINCREMENT, disk_directory TEXT,
                                         disk_filename TEXT,filesize INTEGER,digest TEXT);
                CREATE TABLE versions(id INTEGER PRIMARY KEY AUTOINCREMENT);
                CREATE TABLE wiki_pages(id INTEGER PRIMARY KEY AUTOINCREMENT);
                CREATE TABLE wiki_contents(id INTEGER PRIMARY KEY AUTOINCREMENT,body BLOB);
                CREATE TABLE projects_trackers(project_id INTEGER,tracker_id INTEGER);
                CREATE TRIGGER protect BEFORE DELETE ON users BEGIN SELECT raise(ABORT,'protected'); END;
                INSERT INTO users VALUES(99,'template',0);
            """)
            db.executemany("INSERT INTO schema_migrations VALUES(?)", [
                (str(int(p.name.split("_")[0])),) for p in offline.MIGRATIONS.glob("[0-9]*_*.rb")
            ])
            self.source = Source(db)
        self.original = self.args.template.read_bytes()

    def run_import(self, verify=False):
        self.args.operation = "verify" if verify else "copy"
        with patch.object(importer, "_connect", return_value=nullcontext(self.source)):
            return importer.import_backup(self.args, "")

    def rejected(self):
        with self.assertRaises((ValueError, sqlite3.Error, OverflowError)):
            self.run_import()
        self.assertEqual({self.args.template, self.args.files}, set(self.root.iterdir()))
        self.assertEqual(self.original, self.args.template.read_bytes())

    def test_readback_and_high_water_marks(self):
        self.assertEqual(self.run_import(), self.run_import(verify=True))
        self.assertEqual(self.original, self.args.template.read_bytes())
        with closing(sqlite3.connect(self.args.output / offline.DATABASE)) as db:
            self.assertEqual([(4, "日本語", 1)], list(db.execute("SELECT * FROM users")))
            self.assertEqual([(9, b"\0\xff")], list(db.execute("SELECT * FROM wiki_contents")))
            self.assertEqual([(3, 2), (3, 2), (3, 5)], list(db.execute("SELECT * FROM projects_trackers")))
            self.assertEqual(("2026-10-05 12:30:15.000009", "2026-10-06", 1.25),
                             db.execute("SELECT created,due,hours FROM issues").fetchone())
            self.assertEqual(101, db.execute("INSERT INTO tokens(secret) VALUES('new')").lastrowid)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM users")

    def test_fresh_verification_detects_changed_server_rows_and_counters(self):
        self.run_import()
        self.source.data["projects_trackers"].pop(0)
        with self.assertRaises(ValueError):
            self.run_import(verify=True)
        self.source.data["projects_trackers"].insert(0, (3, 2))
        self.source.counters["users"] += 1
        with self.assertRaises(ValueError):
            self.run_import(verify=True)
        self.assertTrue((self.args.output / offline.READY).is_file())

    def test_rejects_table_field_key_and_sequence_drift(self):
        for mapping, key, value in [
            (self.source.columns, "new_plugin", {}), (self.source.columns["users"], "login", "bytea"),
            (self.source.keys, "projects", []), (self.source.counters, "users", 3),
            (self.source.counters, "tokens", 2**63), (self.source.columns["issues"], "extra", "integer")
        ]:
            with self.subTest(key=key), patch.dict(mapping, {key: value}):
                self.rejected()

    def test_inconsistent_snapshot_or_failed_integrity_never_publishes_output(self):
        for table, data in [("settings", [(1, "plugin_x", "x")]), ("projects", []),
                            ("schema_migrations", []), ("users", [(1, "a", True), (2, "a", False)])]:
            with self.subTest(table=table), patch.dict(self.source.data, {table: data}):
                self.rejected()
        old = self.source.layout()
        new = self.source.layout()
        new[2]["tokens"] += 2
        with patch.object(self.source, "layout", side_effect=[old, new]):
            self.rejected()

    def test_second_stream_catches_changed_body(self):
        original = self.source.rows
        seen = set()

        def rows(table, fields, order):
            if table == "wiki_contents" and table in seen:
                yield (9, b"different")
            else:
                seen.add(table)
                yield from original(table, fields, order)
        with patch.object(self.source, "rows", rows):
            self.rejected()

    def test_fail_closed_on_unrepresentable_values(self):
        for kind, value in [("datetime", "0000-00-00"), ("datetime", datetime.datetime.now(datetime.UTC)),
                            ("boolean", 2), ("integer", True), ("blob", "binary"), ("float", float("inf")),
                            ("date", datetime.datetime.now()), ("text", b"invalid")]:
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                importer._convert(value, kind)
        self.assertIsNone(importer._convert(None, "date"))

    def test_local_server_socket_cannot_be_redirected(self):
        endpoint = self.root / ".s.PGSQL.5432"
        with socket.socket(socket.AF_UNIX) as server, patch.dict(os.environ, {"PGHOSTADDR": "", "PGSERVICE": ""}):
            server.bind(str(endpoint))
            importer._socket(self.root, True)
            importer._socket(endpoint, False)
            for name in ("PGHOSTADDR", "PGSERVICE"):
                with patch.dict(os.environ, {name: "override"}), self.assertRaises(ValueError):
                    importer._socket(self.root, True)
            link = self.root / "link"
            link.symlink_to(endpoint)
            with self.assertRaises(ValueError):
                importer._socket(link, False)

    def test_command_hides_driver_errors_and_passwords(self):
        args = ["import", "copy", "mysql", str(self.args.template), str(self.args.files), str(self.args.output),
                "--database", "redmine", "--user", "tester", "--socket", "/tmp/socket", "--password-stdin"]
        output = io.StringIO()
        with patch.object(sys, "argv", args), patch.object(sys, "stdin", io.StringIO("private-input\n")), \
                patch.object(importer, "_connect", side_effect=RuntimeError("sensitive row")) as connect, \
                redirect_stderr(output), redirect_stdout(output):
            self.assertEqual(1, importer.main())
            self.assertEqual("private-input", connect.call_args.args[1])
        self.assertNotIn("private-input", output.getvalue())
        self.assertNotIn("sensitive row", output.getvalue())
        self.assertFalse(self.args.output.exists())
