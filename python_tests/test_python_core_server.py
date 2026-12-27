# SPDX-License-Identifier: GPL-2.0-or-later
"""Check server REST isolation without requiring either optional database driver."""

import os
import sys
import unittest
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import python_core_server as server
from python_catalog import WriteOperation
from python_core import PythonCore, create_app

ENV = {"REDMINE_PYTHON_CORE_" + k: v for k, v in {
    "DB_ENGINE": "postgresql", "DB_NAME": "redmine", "DB_USER": "reader",
    "DB_SOCKET": "/private/socket", "PUBLIC_HOST": "redmine.example", "CATALOG_MODE": "oauth+api-key",
}.items()}


class ServerTest(unittest.TestCase):
    def test_configuration(self):
        with patch.dict(os.environ, ENV, clear=True):
            db = server.configured_database()
            self.assertEqual(db, server.ServerDatabase("postgresql", Path("/private/socket"), "redmine", "reader"))
            for key, value in (("SQLITE_DB", "/db"), ("DB_ENGINE", "sqlite"), ("DB_NAME", ""),
                               ("DB_SOCKET", "relative"), ("DB_USER", "wrong name")):
                with self.subTest(key=key), patch.dict(os.environ, {"REDMINE_PYTHON_CORE_" + key: value}):
                    with self.assertRaises(ValueError):
                        create_app()
            with self.assertRaisesRegex(ValueError, "REST reads"):
                PythonCore(db, "redmine.example", browser_mode="read")
            for key in ("download_mode", "file_write_mode", "attachment_write_mode", "time_entry_write_mode"):
                with self.assertRaisesRegex(ValueError, "dedicated writer"):
                    PythonCore(db, "redmine.example", **{key: "oauth"})
                if key != "time_entry_write_mode":
                    with self.assertRaisesRegex(ValueError, "bound attachment directory"):
                        PythonCore(replace(db, writer="writer"), "redmine.example", **{key: "oauth"})

    def test_writer_requires_explicit_separate_identity(self):
        with patch.dict(os.environ, ENV, clear=True):
            os.environ["REDMINE_PYTHON_CORE_PROJECT_WRITE_MODE"] = "oauth"
            with self.assertRaisesRegex(ValueError, "dedicated writer"):
                create_app()
            for writer in ("reader", "", "two names"):
                os.environ["REDMINE_PYTHON_CORE_DB_WRITER"] = writer
                with self.assertRaises(ValueError):
                    create_app()
            os.environ["REDMINE_PYTHON_CORE_DB_WRITER"] = "writer"
            self.assertEqual(create_app().database.writer, "writer")

    def test_operation_permissions_cover_batches_and_updates(self):
        db = MagicMock()
        writer = server.Writer(db, "mysql", False, WriteOperation.UPDATE_PROJECT)
        writer.execute("UPDATE projects SET name=?,is_public=? WHERE id=?", ("test", True, 1))
        writer.executemany("INSERT INTO projects_trackers(project_id,tracker_id) VALUES(?,?)", [(1, 2), (1, 3)])
        cursor = db.cursor.return_value.__enter__.return_value
        self.assertEqual(cursor.execute.call_count, 3)
        for sql in ("UPDATE users SET admin=TRUE WHERE id=1",
                    "UPDATE projects SET name='bad',status=9 WHERE id=1",
                    "UPDATE projects SET name='missing scope'",
                    "DELETE FROM projects WHERE id=1", "INSERT INTO issues(id) VALUES(1)",
                    "DELETE FROM enabled_modules WHERE project_id=1; DELETE FROM members",
                    server.TOKEN_UPDATE):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                writer.execute(sql)
        self.assertEqual(cursor.execute.call_count, 3)
        issue = server.Writer(db, "mysql", True, WriteOperation.UPDATE_ISSUE)
        with self.assertRaises(ValueError):
            issue.execute("UPDATE attachments SET container_id=? WHERE id=?", (1, 2))

    def test_only_a_matching_binding_unlocks_permitted_file_columns(self):
        from python_core_storage import MARKER, _binding, _check_binding, _write_marker

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            config = server.ServerDatabase("postgresql", root.parent / "socket", "redmine", "reader", "writer")
            columns = "id engine endpoint db_name nonce root device inode".split()
            binding = _binding(config, root, "a" * 64)
            original = server.Row((1, *binding), {name: i for i, name in enumerate(columns)})
            writer = server.Writer(MagicMock(), config.engine, False, WriteOperation.DOWNLOAD)
            query = "UPDATE attachments SET downloads=coalesce(downloads,0)+1 WHERE id=?"
            with patch.object(writer, "_run") as run:
                run.return_value.fetchone.return_value = original
                with self.assertRaises(FileNotFoundError):
                    _check_binding(writer, config, root)
                _write_marker(root, binding)
                for changed in (replace(config, database="other"), replace(config, socket=root.parent / "other")):
                    with self.assertRaises(ValueError):
                        _check_binding(writer, changed, root)
                copy = _binding(config, root, "b" * 64)
                run.return_value.fetchone.return_value = server.Row((1, *copy), original.columns)
                _write_marker(root, copy)
                with self.assertRaises(ValueError):
                    _check_binding(writer, config, root)
                with self.assertRaises(ValueError):
                    writer.execute(query, (1,))
                run.return_value.fetchone.return_value = original
                _check_binding(writer, config, root)
                writer.execute(query, (1,))
                run.assert_called_with(query, (1,))
                with self.assertRaises(ValueError):
                    writer.execute(query.replace(" WHERE", ",filename='changed' WHERE"), (1,))
                self.assertEqual(64, (root / MARKER).stat().st_size)
            fresh = server.Writer(MagicMock(), config.engine, False, WriteOperation.DOWNLOAD)
            with self.assertRaises(ValueError):
                fresh.execute(query, (1,))

    def test_socket_directory_and_attachment_root_must_be_disjoint(self):
        from python_core_storage import _binding

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for engine, socket in (("postgresql", root), ("mysql", root / "db.sock"),
                                   ("postgresql", root.parent), ("mysql", root / "db" / "db.sock")):
                config = server.ServerDatabase(engine, socket, "redmine", "reader")
                with self.subTest(engine=engine, socket=socket), self.assertRaisesRegex(ValueError, "overlaps"):
                    _binding(config, root, "a" * 64)

    def test_bound_named_parameters_and_returning(self):
        db = MagicMock()
        cursor = db.cursor.return_value.__enter__.return_value
        cursor.description = [("id",)]
        cursor.__iter__.return_value = [(41,)]
        writer = server.Writer(db, "postgresql", False, WriteOperation.CREATE_ISSUE)
        sql = "INSERT INTO issues(subject,description) VALUES(:subject,:subject)"
        result = writer.execute(sql, {"subject": "literal :value? %"})
        cursor.execute.assert_called_once_with(
            "INSERT INTO issues(subject,description) VALUES(%s,%s) RETURNING id", ("literal :value? %",) * 2)
        self.assertEqual(result.lastrowid, 41)
        self.assertEqual(result.fetchmany(3), [])

    @patch.object(server, "_open")
    def test_disabled_and_busy_writes_leave_no_transaction(self, connect):
        config = server.ServerDatabase("postgresql", Path("/private/socket"), "redmine", "reader")
        for target, operation in ((config, WriteOperation.CREATE_PROJECT),
                                  (replace(config, writer="writer"), WriteOperation.DELETE_PROJECT)):
            with self.assertRaises(ValueError), server.server_snapshot(target, False, operation):
                self.fail("A disabled operation must never enter the transaction")
        connect.assert_not_called()
        db = MagicMock()
        connect.return_value = db, OSError
        db.cursor.return_value.__enter__.return_value.fetchone.return_value = (False,)
        target = replace(config, writer="writer")
        with self.assertRaisesRegex(ValueError, "busy"), server.server_snapshot(target, False, WriteOperation.CREATE_ISSUE):
            self.fail("A busy database must reject concurrent writers")
        self.assertEqual(connect.call_args.args[0].user, "writer")
        db.commit.assert_not_called()
        db.close.assert_called_once()

    def test_binding_and_rows(self):
        for engine in ("postgresql", "mysql"):
            db = MagicMock()
            cursor = db.cursor.return_value.__enter__.return_value
            cursor.description = [(name,) for name in ("visible", "start", "created")]
            cursor.__iter__.return_value = [(True, date(2026, 1, 1), datetime(2026, 1, 2, 3, 4, 5))]
            value = "100%?雪"
            result = server.Reader(db, engine, False).execute(
                "SELECT visible,start,created FROM items WHERE name LIKE ? ESCAPE '\\'", (value,))
            sql, args = cursor.execute.call_args.args
            self.assertEqual(args, (value,))
            self.assertIn(" ILIKE %s" if engine == "postgresql" else " LIKE %s ESCAPE '\\\\'", sql)
            row = result.fetchone()
            self.assertEqual(row[0], 1)
            self.assertEqual(row["start"], "2026-01-01")
            self.assertEqual(dict(row)["created"], "2026-01-02 03:04:05")
            self.assertEqual(result.fetchall(), [])

    def test_limits(self):
        cursor = MagicMock()
        cursor.description = [("label",)]
        cursor.__iter__.return_value = [("雪",), ("雪",)]
        for limit, cap in (("MAX_RESULT", 5), ("MAX_READ_ROWS", 1), ("MAX_VALUE", 2)):
            with self.subTest(limit=limit), patch.object(server, limit, cap), self.assertRaises(ValueError):
                server.Result(cursor)

    def test_statement_policy(self):
        db = MagicMock()
        for account in (False, True):
            reader = server.Reader(db, "mysql", account)
            for sql in ("DELETE FROM tokens", "UPDATE tokens SET user_id=1", "SELECT 1; SELECT 2", "SELECT ?"):
                with self.assertRaises(ValueError):
                    reader.execute(sql)
            reader.deadline = 0
            with self.assertRaises(ValueError):
                reader.execute("SELECT 1")
        args = ("2026-01-01", 1, 3, "value")
        with self.assertRaises(ValueError):
            server.Reader(db, "mysql", False).execute(server.TOKEN_UPDATE, args)
        db.cursor.assert_not_called()
        server.Reader(db, "mysql", True).execute(server.TOKEN_UPDATE, args)
        db.cursor.assert_called_once()

    @patch.object(server, "_expected_migrations", return_value={1, 2})
    def test_schema_guard(self, _):
        for engine in ("mysql", "postgresql"):
            reader = MagicMock(engine=engine)
            for versions, invalid in ((["1"], None), (["1", "2-foo"], None), (["1", "2"], (1,))):
                reader.execute.side_effect = [[(v,) for v in versions], MagicMock(fetchone=lambda: invalid)]
                with self.assertRaises(ValueError):
                    server._check_schema(reader)

    @patch.object(server, "_check_schema")
    def test_transaction_lifecycle(self, _):
        config = server.ServerDatabase("mysql", Path("/private/socket"), "redmine", "reader")
        for token, fail in ((False, False), (True, False), (True, True)):
            db = MagicMock()
            with patch.object(server, "_open", return_value=(db, OSError)):
                if fail:
                    with self.assertRaisesRegex(ValueError, "transaction unavailable"):
                        with server.server_snapshot(config, token):
                            raise OSError("driver error")
                else:
                    with server.server_snapshot(config, token) as reader:
                        self.assertEqual(reader.token_use, token)
            self.assertEqual(db.commit.call_count, int(token and not fail))
            self.assertEqual(db.rollback.call_count, int(not token or fail))
            db.close.assert_called_once()


class ServerHttpTest(unittest.IsolatedAsyncioTestCase):
    async def test_allow_header_matches_the_server_write_modes(self):
        config = server.ServerDatabase("mysql", Path("/private/db.sock"), "redmine", "reader", "writer")
        app = PythonCore(config, "redmine.example", project_write_mode="oauth", issue_write_mode="oauth",
                         issue_update_mode="oauth", membership_write_mode="oauth")
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
            for path, expected in (("/projects.json", "GET, HEAD, POST"), ("/projects/1.xml", "GET, HEAD, PUT, PATCH"),
                                   ("/projects/1/close.json", "POST, PUT"), ("/issues.json", "GET, HEAD, POST"),
                                   ("/issues/1.xml", "GET, HEAD, PUT, PATCH"), ("/memberships/1.json", "GET, HEAD")):
                with self.subTest(path=path):
                    response = await client.delete(path)
                    self.assertEqual(response.status_code, 405)
                    self.assertEqual(response.headers["allow"], expected)

    async def test_unavailable_server_and_rejected_routes(self):
        with patch.dict(os.environ, ENV, clear=True):
            app = create_app()
        transport = httpx.ASGITransport(app=app)
        with patch.object(server, "_open", side_effect=RuntimeError("private detail")) as connect, \
                patch("sqlite3.connect") as sqlite:
            async with httpx.AsyncClient(transport=transport, base_url="http://redmine.example") as client:
                for path in ("/login", "/issues/1", "/attachments/download/4"):
                    self.assertEqual((await client.get(path)).status_code, 404)
                for method in ("POST", "PATCH", "PUT", "DELETE"):
                    response = await client.request(method, "/issues.json")
                    self.assertEqual(response.status_code, 405)
                    self.assertEqual(response.headers["allow"], "GET, HEAD")
                denied = await client.get("/trackers.json", headers={"X-Redmine-API-Key": "key"})
                self.assertEqual(denied.status_code, 403)
                connect.assert_not_called()
                response = await client.get("/trackers.json")
                self.assertEqual(response.status_code, 503)
                self.assertFalse(response.content)
                connect.assert_called_once()
                sqlite.assert_not_called()
