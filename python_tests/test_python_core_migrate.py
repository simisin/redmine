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
from datetime import UTC, datetime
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
                CREATE TABLE tokens(id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL, action TEXT,
                                    created_on TEXT, user_id INTEGER DEFAULT 1);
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
                INSERT INTO tokens(value) VALUES('never-emit-this'),('deleted');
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
            "UPDATE tokens SET value='changed'", "UPDATE sqlite_sequence SET seq=1",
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

    def export(self, *, verify=False):
        return migration.migrate(self.dest, self.output / "files", self.root / "rails",
                                 rails_template=self.src, verify=verify)

    def test_return_with_all_queues_preserves_updates_and_round_trips(self):
        original = self.src.read_bytes()
        self.run_copy()
        with closing(sqlite3.connect(self.dest)) as db, db:
            for initialize in migration.QUEUE_GROUPS:
                initialize(db)
            db.executescript("""
                UPDATE users SET login='changed';
                INSERT INTO python_attachment_removals VALUES(1,'','file','x',0,0,0,0);
                DELETE FROM python_attachment_removals;
                INSERT INTO tokens(value,action) VALUES('rotated','api');
                INSERT INTO journals VALUES(2,'New note');
                INSERT INTO python_webhook_deliveries(project_id,webhook_id,user_id,endpoint_hash,event,
                    payload,state,finished_at) VALUES(1,1,1,x'00','update',x'01','sent',CURRENT_TIMESTAMP);
                INSERT INTO python_file_notifications(project_id,author_id,attachments,user_id,address_id,
                    address,message_id,state) VALUES(1,1,'[]',1,1,'nobody@example.invalid','one','skipped');
            """)
        source = self.dest.read_bytes()
        data = self.export()
        self.assertEqual("rails", data["format"])
        self.assertEqual(data, self.export(verify=True))
        self.assertEqual((2, 1, 0), (data["attachments"], data["files"], data["upgraded"]))
        returned = self.root / "rails"
        self.assertFalse((returned / "files" / storage.MARKER).exists())
        db_path = returned / migration.DATABASE
        with migration._offline(db_path) as db:
            self.assertEqual([("changed",)], db.execute("SELECT login FROM users").fetchall())
            self.assertEqual(("New note",), db.execute("SELECT notes FROM journals WHERE id=2").fetchone())
            self.assertEqual([("tokens", 3)], db.execute("SELECT name,seq FROM sqlite_sequence").fetchall())
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_schema WHERE name GLOB 'python_*'").fetchone())
        self.assertEqual(self.src.read_bytes(), original)
        self.assertEqual(self.dest.read_bytes(), source)
        again = self.root / "again"
        copied = migration.migrate(db_path, returned / "files", again)
        self.assertEqual(copied, migration.migrate(db_path, returned / "files", again, verify=True))
        self.assertEqual(data["rows"], copied["rows"])
        self.assertEqual(self.payload, (again / "files/2026/12" / self.name).read_bytes())

    def test_return_leaves_only_expired_standalone_challenges_behind(self):
        self.run_copy()
        with closing(sqlite3.connect(self.dest)) as db, db:
            db.executemany("INSERT INTO tokens(value,action,created_on) VALUES(?,?,?)", [
                (hashlib.sha256(action.encode()).hexdigest()[:40], action, "2001-01-01 00:00:00") for action in (
                    "api", "python_twofa", "twofa_backup_code", "session", "recovery", "python_enroll"
                )
            ])
            retained = db.execute("SELECT id,value,action FROM tokens WHERE id NOT IN (4,8) ORDER BY id").fetchall()
        before = self.dest.read_bytes()
        result = self.export()
        self.assertEqual(2, result["expired_challenges"])
        self.assertEqual(result, self.export(verify=True))
        self.assertEqual(before, self.dest.read_bytes())
        with closing(sqlite3.connect(self.root / "rails" / migration.DATABASE)) as db, db:
            self.assertEqual(retained, db.execute("SELECT id,value,action FROM tokens ORDER BY id").fetchall())
            self.assertEqual((8,), db.execute("SELECT seq FROM sqlite_sequence WHERE name='tokens'").fetchone())
            db.execute("INSERT INTO tokens(value,action) VALUES('extra','python_twofa')")
        with self.assertRaises(ValueError):
            self.export(verify=True)

    def test_return_uses_the_browser_expiry_boundary_and_rejects_ambiguous_proofs(self):
        self.run_copy()
        now = datetime(2026, 12, 30, 12, 2, tzinfo=UTC)
        with closing(sqlite3.connect(self.dest)) as db:
            db.execute("INSERT INTO tokens(value,action,created_on) VALUES(?,'python_twofa','2026-12-30 12:00:00')",
                       ("b" * 40,))
            self.assertEqual(1, migration._expired_challenges(db, now))
            for stamp in ("2026-12-30 12:00:01", "2026-12-30 12:03:00", "2026-12-30", "2026-02-30 12:00:00", None):
                db.execute("UPDATE tokens SET created_on=? WHERE action='python_twofa'", (stamp,))
                with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                    migration._expired_challenges(db, now)
            db.rollback()
        expired, proof = "2001-01-01 00:00:00", "a" * 40
        for action, stamp, uid, verifier in (
            ("python_enroll", "2999-01-01 00:00:00", 1, proof),
            ("python_new", expired, 1, proof),
            (b"python_twofa", expired, 1, proof),
            ("python_twofa", expired, 0, proof),
            ("python_enroll", expired, 1, "invalid"),
        ):
            with closing(sqlite3.connect(self.dest)) as db, db:
                db.execute("DELETE FROM tokens WHERE id>1")
                db.execute("INSERT INTO tokens(action,created_on,user_id,value) VALUES(?,?,?,?)",
                           (action, stamp, uid, verifier))
            with self.subTest(action=action, uid=uid), self.assertRaises(ValueError):
                self.export()
            self.assertFalse((self.root / "rails").exists())

    def test_export_blocks_unresolved_work_and_unrecognized_schema(self):
        self.run_copy()
        with closing(sqlite3.connect(self.dest)) as db, db:
            for initialize in migration.QUEUE_GROUPS:
                initialize(db)
        before = self.dest.read_bytes()
        for sql in (
            "INSERT INTO tokens(value,action) VALUES('temporary','python_twofa')",
            "INSERT INTO python_attachment_removals VALUES(1,'','file','x',0,0,0,0)",
            "INSERT INTO python_project_deletions VALUES(1,1,1,0,'[]','now',NULL,NULL,NULL,NULL,NULL)",
            "INSERT INTO python_issue_notifications VALUES(1,1,'t',1,1,1,'a','m','sending','now',NULL)",
            "INSERT INTO python_webhook_deliveries(project_id,webhook_id,user_id,endpoint_hash,event,payload,state) "
            "VALUES(1,1,1,x'00','u',x'00','uncertain')",
            "INSERT INTO python_forum_notifications VALUES(1,1,1,1,1,1,'t',1,1,'a','m','failed','now',NULL)",
            "UPDATE python_attachment_storage SET inode=0",
            "DROP TABLE python_issue_updates", "DROP TRIGGER protect", "CREATE TABLE python_other(id)",
            "ALTER TABLE python_user_notifications ADD COLUMN other TEXT",
            "CREATE INDEX unexpected ON python_attachment_storage(root)",
            "CREATE TRIGGER unexpected AFTER DELETE ON python_file_notifications BEGIN SELECT 1; END",
            "INSERT INTO settings VALUES('plugin_example','on')",
            f"UPDATE attachments SET digest='{self.md5}'",
        ):
            with self.subTest(sql=sql):
                self.sql(sql, target=True)
                with self.assertRaises(ValueError):
                    self.export()
                self.assertFalse((self.root / "rails").exists())
                self.dest.write_bytes(before)
        self.assertTrue(self.export())

    def test_export_refuses_unreferenced_trial_payloads_without_losing_them(self):
        self.run_copy()
        extra = self.output / "files" / "unexpected"
        extra.write_bytes(self.payload)
        with self.assertRaises(migration.CopyError):
            self.export()
        self.assertEqual(self.payload, extra.read_bytes())
        self.assertFalse((self.root / "rails").exists())
        extra.unlink()
        self.export()
        extra.write_bytes(self.payload)
        with self.assertRaises(migration.CopyError):
            self.export(verify=True)

    def test_return_reverification_detects_schema_file_and_record_changes(self):
        self.run_copy()
        self.export()
        returned = self.root / "rails"
        marker = returned / "files" / storage.MARKER
        marker.write_bytes(b"not for Rails")
        with self.assertRaises(ValueError):
            self.export(verify=True)
        marker.unlink()
        for path in (returned / "files/2026/12" / self.name, self.output / "files" / storage.MARKER,
                     returned / migration.READY):
            data = path.read_bytes()
            path.write_bytes(b"x" * len(data))
            with self.assertRaises(ValueError):
                self.export(verify=True)
            path.write_bytes(data)
        with closing(sqlite3.connect(returned / migration.DATABASE)) as db, db:
            db.execute("UPDATE projects_trackers SET rowid=7 WHERE rowid=8")
        with self.assertRaises(ValueError):
            self.export(verify=True)
        with self.assertRaises(FileExistsError):
            self.export()

    def test_return_cli_requires_template_and_refuses_incompatible_paths(self):
        self.run_copy()
        returned = self.root / "rails"

        def run(action, *args):
            return subprocess.run([sys.executable, "-B", migration.__file__, action, self.dest,
                                   self.output / "files", returned, *args], capture_output=True, timeout=30)

        for args in (("export-rails",), ("copy", "--template", self.src),
                     ("export-rails", "--template", self.dest)):
            self.assertNotEqual(0, run(*args).returncode)
            self.assertFalse(returned.exists())
        self.sql("DROP INDEX project_ref")
        self.assertNotEqual(0, run("export-rails", "--template", self.src).returncode)
        self.sql("CREATE INDEX project_ref ON issues(project_id) WHERE project_id IS NOT NULL")
        created = run("export-rails", "--template", self.src)
        checked = run("verify-rails", "--template", self.src)
        for result in (created, checked):
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertNotIn(b"never-emit-this", result.stdout + result.stderr)
        self.assertEqual(created.stdout, checked.stdout)
