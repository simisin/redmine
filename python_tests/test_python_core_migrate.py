# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline migration and independent parity checks on private SQLite copies."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import python_core_migrate as migration
import python_core_storage as storage


@unittest.skipUnless(os.name == "posix", "The standalone file store requires POSIX")
class DataCopyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src = self.root / "source.sqlite3"
        self.files = self.root / "input"
        self.files.mkdir(mode=0o700)
        self.output = self.root / "copy"
        self.dest = self.output / migration.DATABASE
        self.name = "261225111200_r.txt"
        self.payload = "資料\n".encode() + bytes(range(256))
        self.sha = hashlib.sha256(self.payload).hexdigest()
        self.md5 = hashlib.md5(self.payload, usedforsecurity=False).hexdigest()
        self.file = self.files / "2026/12" / self.name
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(self.payload)
        (self.files / "unreferenced").write_bytes(b"do not copy")
        with closing(sqlite3.connect(self.src)) as db, db:
            db.executescript("""
                PRAGMA user_version=71;
                PRAGMA application_id=44;
                CREATE TABLE schema_migrations(version TEXT PRIMARY KEY);
                CREATE TABLE settings(name TEXT, value TEXT);
                CREATE TABLE users(id INTEGER PRIMARY KEY, login TEXT UNIQUE);
                CREATE TABLE tokens(id INTEGER PRIMARY KEY AUTOINCREMENT, secret TEXT NOT NULL);
                CREATE TABLE projects(id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE issues(id INTEGER PRIMARY KEY, project_id INTEGER REFERENCES projects(id));
                CREATE TABLE versions(id INTEGER PRIMARY KEY);
                CREATE TABLE wiki_pages(id INTEGER PRIMARY KEY);
                CREATE TABLE wiki_contents(id INTEGER PRIMARY KEY, body BLOB);
                CREATE TABLE journals(id INTEGER PRIMARY KEY, notes TEXT);
                CREATE TABLE attachments(id INTEGER PRIMARY KEY, disk_directory TEXT, disk_filename TEXT,
                                         filesize INTEGER, digest TEXT);
                CREATE TABLE active_storage_blobs(id INTEGER PRIMARY KEY);
                CREATE TABLE projects_trackers(project_id INTEGER, tracker_id INTEGER);
                CREATE TABLE pairs(a TEXT,b INTEGER,PRIMARY KEY(b,a)) WITHOUT ROWID;
                CREATE TABLE "extra ""table"(id INTEGER PRIMARY KEY, v);
                CREATE INDEX project_ref ON issues(project_id) WHERE project_id IS NOT NULL;
                CREATE TRIGGER protect BEFORE DELETE ON journals BEGIN SELECT raise(ABORT,'protected'); END;
                INSERT INTO users VALUES(1,'owner');
                INSERT INTO tokens(secret) VALUES('never-emit-this'),('deleted');
                DELETE FROM tokens WHERE id=2;
                INSERT INTO projects VALUES(1,'Project ✓');
                INSERT INTO issues VALUES(1,1);
                INSERT INTO projects_trackers(rowid,project_id,tracker_id) VALUES(2,1,4),(8,1,4);
                INSERT INTO pairs VALUES('a',8),('B',7);
                INSERT INTO "extra ""table" VALUES(1,1),(2,1.0);
                INSERT INTO journals VALUES(1,'保存履歴');
                INSERT INTO wiki_contents VALUES(1,x'00ff00');
            """)
            db.executemany("INSERT INTO schema_migrations VALUES(?)", [
                (str(int(p.name.split("_")[0])),) for p in migration.MIGRATIONS.glob("[0-9]*_*.rb")
            ])
            db.executemany("INSERT INTO attachments VALUES(?,'2026/12',?,?,?)", [
                (1, self.name, len(self.payload), self.md5), (2, self.name, len(self.payload), self.sha)
            ])

    def run_copy(self, *, verify=False):
        return migration.migrate(self.src, self.files, self.output, verify=verify)

    def sql(self, statement, *, target=False):
        with closing(sqlite3.connect(self.dest if target else self.src)) as db, db:
            return db.execute(statement).fetchall()

    def command(self, operation):
        return subprocess.run([sys.executable, "-B", migration.__file__, operation, self.src, self.files, self.output],
                              capture_output=True, text=True, timeout=30)

    def rejected(self):
        with self.assertRaises((OSError, ValueError, sqlite3.Error)):
            self.run_copy()
        self.assertFalse(self.output.exists())

    def test_cli_round_trip_keeps_rows_files_and_schema(self):
        before = self.src.read_bytes()
        created = self.command("copy")
        self.assertEqual(0, created.returncode, created.stderr)
        verified = self.command("verify")
        self.assertEqual(0, verified.returncode, verified.stderr)
        self.assertEqual(created.stdout, verified.stdout)
        self.assertNotIn("never-emit-this", created.stdout + created.stderr)
        self.assertNotIn(self.name, created.stdout)
        counts = json.loads(created.stdout)
        self.assertEqual((2, 1, len(self.payload), 1), tuple(counts[k] for k in ("attachments", "files", "bytes", "upgraded")))
        self.assertEqual(before, self.src.read_bytes())
        self.assertEqual(self.payload, self.file.read_bytes())
        self.assertFalse((self.output / "files/unreferenced").exists())
        self.assertEqual([(self.sha,), (self.sha,)], self.sql("SELECT digest FROM attachments ORDER BY id", target=True))
        self.assertEqual([(2,)], self.sql("SELECT seq FROM sqlite_sequence WHERE name='tokens'", target=True))
        self.assertEqual(0o600, self.dest.stat().st_mode & 0o777)
        self.assertEqual(0o700, self.output.stat().st_mode & 0o777)
        self.assertEqual("delete", self.sql("PRAGMA journal_mode", target=True)[0][0])
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("DELETE FROM journals", target=True)
        with self.assertRaises(FileExistsError):
            self.run_copy()
        self.assertEqual(counts, self.run_copy(verify=True))

    def test_empty_and_legacy_flat_directories_and_clean_wal(self):
        self.assertEqual([("wal",)], self.sql("PRAGMA journal_mode=WAL"))
        flat = self.files / "201205020830_empty"
        flat.touch()
        with closing(sqlite3.connect(self.src)) as db, db:
            for uid, directory in ((3, ""), (4, None)):
                db.execute("INSERT INTO attachments VALUES(?,?,?,0,?)",
                           (uid, directory, flat.name, hashlib.sha256(b"").hexdigest()))
        counts = self.run_copy()
        self.assertEqual((4, 2), (counts["attachments"], counts["files"]))
        self.assertEqual(b"", (self.output / "files" / flat.name).read_bytes())
        self.assertEqual([("delete",)], self.sql("PRAGMA journal_mode", target=True))

    def test_checks_typed_values_sequences_and_ddl(self):
        self.run_copy()
        for query in (
            "UPDATE tokens SET secret='changed'", "UPDATE sqlite_sequence SET seq=1",
            "UPDATE projects_trackers SET rowid=5 WHERE rowid=2", "DELETE FROM pairs WHERE b=8",
            'UPDATE "extra ""table" SET v=1.0 WHERE id=1', "UPDATE wiki_contents SET body=x'00ff01'",
            "DROP INDEX project_ref", "DROP TRIGGER protect", "CREATE TABLE extra(id INTEGER)",
            "UPDATE attachments SET digest=lower(hex(randomblob(32)))",
            "INSERT INTO python_attachment_removals VALUES(1,'','file','x',0,0,0,0)",
        ):
            with self.subTest(query=query):
                before = self.dest.read_bytes()
                self.sql(query, target=True)
                with self.assertRaises(ValueError):
                    self.run_copy(verify=True)
                self.dest.write_bytes(before)
                self.assertTrue(self.run_copy(verify=True))

    def test_attachment_damage_aborts_without_publishing(self):
        self.file.write_bytes(b"!" * len(self.payload))
        self.rejected()
        self.file.write_bytes(self.payload)
        self.sql("UPDATE attachments SET filesize=0 WHERE id=2")
        self.rejected()
        self.sql(f"UPDATE attachments SET filesize={len(self.payload)},digest='broken' WHERE id=2")
        self.rejected()
        self.file.unlink()
        self.rejected()
        result = self.command("copy")
        self.assertNotEqual(0, result.returncode)
        self.assertNotIn(self.name, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_incompatible_inputs(self):
        for query in (
            "INSERT INTO schema_migrations VALUES('extra-plugin')", "DELETE FROM schema_migrations",
            "INSERT INTO settings VALUES('plugin_example','x')", "INSERT INTO active_storage_blobs VALUES(1)",
            "CREATE TABLE python_project_jobs(id INTEGER)", "INSERT INTO issues VALUES(2,12345)",
            "UPDATE attachments SET disk_directory='../outside'", "UPDATE attachments SET disk_filename='../outside'",
            "UPDATE attachments SET filesize=67108865", "UPDATE attachments SET disk_directory='2026/13'",
        ):
            with self.subTest(query=query):
                before = self.src.read_bytes()
                self.sql(query)
                self.rejected()
                self.src.write_bytes(before)
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = self.src.with_name(self.src.name + suffix)
            sidecar.touch()
            self.rejected()
            self.assertTrue(sidecar.exists())
            sidecar.unlink()

    def test_rejects_links_and_overlaps(self):
        self.files.chmod(0o755)
        self.rejected()
        self.files.chmod(0o700)
        self.output.symlink_to(self.files)
        with self.assertRaises(FileExistsError):
            self.run_copy()
        self.output.unlink()
        with self.assertRaises(ValueError):
            migration.migrate(self.src, self.files, self.files / "copy")
        shadow = self.root / "original"
        self.file.rename(shadow)
        self.file.symlink_to(shadow)
        self.rejected()
        self.file.unlink()
        os.link(shadow, self.file)
        self.rejected()
        self.file.unlink()
        shadow.rename(self.file)
        self.file.parent.rename(self.root / "month")
        self.file.parent.symlink_to(self.root / "month")
        self.rejected()

    def test_changes_during_copy_and_failure_cleanup(self):
        copy = migration._copy

        def change_source(*args):
            copy(*args)
            self.sql("UPDATE projects SET name='changed'")

        with patch.object(migration, "_copy", change_source):
            self.rejected()
        with patch.object(storage, "initialize", side_effect=OSError("stopped")):
            self.rejected()
        self.assertTrue(self.run_copy())

    def test_rejects_copy_that_cannot_be_opened_by_the_standalone_core(self):
        self.run_copy()
        self.assertEqual([("wal",)], self.sql("PRAGMA journal_mode=WAL", target=True))
        with self.assertRaises(ValueError):
            self.run_copy(verify=True)

    def test_cleanup_preserves_unexpected_output_files(self):
        extra = self.output / "files/2026/12/unrelated"
        copy = migration._copy

        def add_unrelated(*args):
            copy(*args)
            extra.write_bytes(b"unrelated")

        with patch.object(migration, "_copy", add_unrelated), self.assertRaises(ValueError):
            self.run_copy()
        self.assertEqual(b"unrelated", extra.read_bytes())
        self.assertFalse(self.dest.exists())
        self.assertFalse((self.output / migration.READY).exists())
        self.assertFalse(extra.with_name(self.name).exists())

    def test_verification_rechecks_both_trees_and_completion(self):
        self.run_copy()
        extra = self.output / "files/extra"
        extra.touch()
        with self.assertRaises(ValueError):
            self.run_copy(verify=True)
        extra.unlink()
        for path in (self.file, self.output / "files/2026/12" / self.name,
                     self.output / "files" / storage.MARKER, self.output / migration.READY):
            with self.subTest(file=path.name):
                before = path.read_bytes()
                path.write_bytes(b"?" * len(before))
                with self.assertRaises(ValueError):
                    self.run_copy(verify=True)
                path.write_bytes(before)
        self.assertTrue(self.run_copy(verify=True))
