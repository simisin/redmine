# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline native database recovery checks without external services."""

import datetime
import io
import sqlite3
import sys
import unittest
from contextlib import closing, redirect_stderr
from graphlib import CycleError
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import python_core_restore as restore


class ServerRestoreTest(unittest.TestCase):
    def test_conversion_preserves_types_and_precision(self):
        for raw, kind, expected in (
            (None, "text", None), (1, "boolean", True), (0, "boolean", False),
            (42, "integer", 42), (2**62, "bigint", 2**62), (1.25, "float", 1.25),
            ("日本語", "varchar", "日本語"), (b"\x00\xff", "blob", b"\x00\xff"),
            ("2026-12-01", "date", datetime.date(2026, 12, 1)),
            ("2026-12-01 00:00:00.123", "datetime", datetime.datetime(2026, 12, 1, microsecond=123000)),
        ):
            value = restore._native(raw, kind)
            self.assertIs(type(value), type(expected))
            self.assertEqual(value, expected)
        for raw, kind in (
            ("2026-01-01 00:00:00.1234567", "datetime"), ("2026-01-01 00:00:00+02:00", "datetime"),
            ("2026-02-29", "date"), (1, "date"), (2, "boolean"), (1.5, "integer"),
            (float("nan"), "float"), ("bytes", "blob"), (b"binary", "text"),
        ):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                restore._native(raw, kind)

    def test_sequences_include_unused_and_deleted_ids_and_reject_ambiguity(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""
                CREATE TABLE a(id INTEGER PRIMARY KEY AUTOINCREMENT);
                CREATE TABLE b(id INTEGER PRIMARY KEY AUTOINCREMENT);
                INSERT INTO a VALUES(1),(5);
                DELETE FROM a WHERE id=5;
            """)
            self.assertEqual({"a": 5, "b": 0}, restore._counters(db, ["a", "b"]))
            for sql in ("UPDATE sqlite_sequence SET seq=0", "UPDATE sqlite_sequence SET seq=9223372036854775807",
                        "INSERT INTO sqlite_sequence VALUES('a',2)", "INSERT INTO sqlite_sequence VALUES('other',1)"):
                db.execute(sql)
                with self.assertRaises(ValueError):
                    restore._counters(db, ["a", "b"])
                db.rollback()

    def test_join_order_and_duplicate_multiplicity_are_checked(self):
        snapshot = Mock()
        fields = {"issue_id": "integer", "project_id": "integer"}
        plan = {"pairs": (fields, list(fields))}
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("CREATE TABLE pairs(issue_id,project_id); INSERT INTO pairs VALUES(3,4),(1,2),(1,2);")
            snapshot.rows.return_value = (row for row in [(1, 2), (1, 2), (3, 4)])
            self.assertEqual(3, restore._compare(db, snapshot, plan, plan))
            snapshot.rows.return_value = (row for row in [(1, 2), (3, 4)])
            with self.assertRaises(ValueError):
                restore._compare(db, snapshot, plan, plan)

    def test_parents_precede_children_and_external_or_circular_keys_stop_restore(self):
        snapshot = Mock()
        plan = ["comments", "issues", "projects", "schema_migrations"]
        links = [("comments", "issue_id", "issues", "id", True), ("issues", "project_id", "projects", "id", True)]
        expected = {row[:4] for row in links}
        snapshot.query.return_value = links
        self.assertEqual(("projects", "issues", "comments"), restore._order(snapshot, plan, expected))
        for invalid in (links[:1], [links[0], (*links[1][:4], False)],
                        [links[0], ("issues", "other", "projects", "id", True)]):
            snapshot.query.return_value = invalid
            with self.assertRaises(ValueError):
                restore._order(snapshot, plan, expected)
        cycle = ("projects", "issue_id", "issues", "id")
        snapshot.query.return_value = links + [(*cycle, True)]
        with self.assertRaises(CycleError):
            restore._order(snapshot, plan, expected | {cycle})

    def test_mysql_preflight_only_widens_plain_fields_with_subseconds_when_requested(self):
        snapshot = Mock(mysql=True)
        fields = {"id": "integer", "updated_on": "datetime"}
        plan = {"issues": (fields, ["id"])}
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("CREATE TABLE issues(id,updated_on); INSERT INTO issues VALUES(1,'2026-12-31 00:00:00.000001');")
            column = ("issues", "updated_on", "timestamp", 0, "YES", None, "", "")
            snapshot.query.return_value = [column]
            with self.assertRaises(ValueError):
                restore._preflight(db, snapshot, plan, plan, False)
            for bad in ("custom", "CURRENT_TIMESTAMP"):
                snapshot.query.return_value = [(*column[:5], bad, "", "")]
                with self.assertRaises(ValueError):
                    restore._preflight(db, snapshot, plan, plan, True)
            snapshot.query.side_effect = [[column], [(1,)]]
            self.assertEqual(["ALTER TABLE `issues` MODIFY COLUMN `updated_on` timestamp(6) NULL DEFAULT NULL"],
                             restore._preflight(db, snapshot, plan, plan, True))
            db.execute("UPDATE issues SET updated_on='2026-12-31 00:00:00'")
            self.assertEqual([], restore._preflight(db, snapshot, plan, plan, False))

    def test_wrong_database_lock_conflict_and_insert_trigger_stop_restore(self):
        for mysql in (True, False):
            snapshot = Mock(mysql=mysql)
            target = ("fresh_restore", 1, 1) if mysql else ("fresh_restore", "origin")
            for replies in ([[]], [[target], [(0,)]], [[target], [(1,)], [(1,)]]):
                snapshot.query.side_effect = replies
                with self.assertRaises(ValueError):
                    restore._destination(snapshot, "fresh_restore", writing=True)

    def test_cli_refuses_unmarked_target_and_hides_driver_details(self):
        argv = ["restore", "restore", "mysql", "/a", "/b", "/c", "/d", "--socket", "/socket",
                "--user", "example", "--password-stdin", "--database", "redmine"]
        output = io.StringIO()
        with patch.object(sys, "argv", argv), patch.object(sys, "stdin", io.StringIO("private-input\nprivate-input\n")), \
                patch.object(restore.offline, "_private", side_effect=RuntimeError("sensitive")) as check, \
                redirect_stderr(output):
            self.assertEqual(1, restore.main())
            check.assert_not_called()
            argv[-1] = "redmine_restore"
            self.assertEqual(1, restore.main())
            check.assert_called_once()
        self.assertNotIn("private-input", output.getvalue())
        self.assertNotIn("sensitive", output.getvalue())
