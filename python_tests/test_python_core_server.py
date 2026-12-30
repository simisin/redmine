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
from python_catalog import WriteOperation, project_worker_snapshot
from python_core import PythonCore, create_app

ENV = {"REDMINE_PYTHON_CORE_" + k: v for k, v in {
    "DB_ENGINE": "postgresql", "DB_NAME": "redmine", "DB_USER": "reader",
    "DB_SOCKET": "/private/socket", "PUBLIC_HOST": "redmine.example", "CATALOG_MODE": "oauth+api-key",
}.items()}


class ServerTest(unittest.TestCase):
    def test_git_gateway_selects_its_own_database_and_requires_a_writer_for_links(self):
        from git_host_ingress_gateway import native_database
        from python_core_git_host import GitHostCore

        prefix = "REDMINE_GIT_HOST_NATIVE_"
        settings = {k.replace("REDMINE_PYTHON_CORE_", prefix): v for k, v in ENV.items() if "_DB_" in k}
        with patch.dict(os.environ, ENV, clear=True):
            self.assertIsNone(native_database())
            with patch.dict(os.environ, {prefix + "SQLITE_DB": "/db"}):
                self.assertEqual(native_database(), Path("/db"))
            for key in ("DB_NAME", "DB_UNKNOWN", "DB_WRITER"):
                with patch.dict(os.environ, {prefix + key: "reader"}), self.assertRaises(ValueError):
                    native_database()
            os.environ.update(settings)
            db = native_database()
            self.assertEqual(db, server.configured_database())
            self.assertEqual(db, GitHostCore(db).database)
            with self.assertRaisesRegex(ValueError, "dedicated server writer"):
                GitHostCore(db, link_locks=Path("/locks"))
            with patch.dict(os.environ, {prefix + "SQLITE_DB": "/db"}), self.assertRaises(ValueError):
                native_database()
            os.environ[prefix + "DB_WRITER"] = "git_writer"
            self.assertEqual(native_database().writer, "git_writer")

    def test_git_revoke_requires_every_foreign_key_and_its_delete_rule(self):
        from python_catalog import GIT_DELETE_KEYS

        for engine, enabled, disabled in (("postgresql", "origin", "replica"), ("mysql", 1, 0)):
            db = MagicMock(engine=engine)
            db.execute.return_value.fetchone.return_value = (disabled,)
            with self.assertRaisesRegex(ValueError, "require foreign keys"):
                server.check_git_constraints(db, deleting=False, expected=GIT_DELETE_KEYS)
            db.execute.return_value.fetchone.return_value = (enabled,)
            db.execute.return_value.__iter__.return_value = list(GIT_DELETE_KEYS)
            server.check_git_constraints(db, deleting=True, expected=GIT_DELETE_KEYS)
            for key in GIT_DELETE_KEYS:
                rule = "CASCADE" if key[-1] == "RESTRICT" else "RESTRICT"
                db.execute.return_value.__iter__.return_value = list(GIT_DELETE_KEYS - {key}) + [(*key[:-1], rule)]
                with self.subTest(engine=engine, table=key[0]), self.assertRaisesRegex(ValueError, "Incomplete"):
                    server.check_git_constraints(db, deleting=True, expected=GIT_DELETE_KEYS)

    @patch.object(server, "_open")
    def test_git_delivery_exemption_is_limited_to_provider_requests(self, connect):
        from python_catalog import _snapshot

        config = server.ServerDatabase("postgresql", Path("/private/db"), "redmine", "reader", "writer")
        for operation in (WriteOperation.CREATE_GIT_CONNECTION, WriteOperation.DELETE_GIT_CONNECTION,
                          WriteOperation.LINK_GIT_REQUEST, WriteOperation.CREATE_PROJECT):
            with self.assertRaises(ValueError), _snapshot(config, anonymous=False, record_token_use=False,
                                                         operation=operation, delivery=True):
                self.fail("Provider authentication cannot manage a project")
        connect.assert_not_called()

    @patch.object(server, "_open")
    def test_git_refresh_scope_is_private_and_excludes_delivery_and_token_use(self, connect):
        from python_catalog import _snapshot

        config = server.ServerDatabase("mysql", Path("/private/db"), "redmine", "reader", "worker")
        for name in server.GIT_REFRESH_OPERATIONS:
            for options in ({}, {"delivery": True}, {"local": True}, {"git_worker": "refresh", "delivery": True},
                            {"git_worker": "refresh", "record_token_use": True}, {"git_worker": "refresh", "anonymous": True}):
                kwargs = dict(anonymous=False, record_token_use=False, operation=WriteOperation[name])
                with self.subTest(name=name, options=options), self.assertRaises(ValueError), _snapshot(
                        config, **(kwargs | options)):
                    self.fail("Invalid refresh context")
        for operation in (WriteOperation.RECEIVE_GIT_DELIVERY, WriteOperation.CREATE_GIT_CONNECTION,
                          WriteOperation.CREATE_PROJECT, WriteOperation.IMPORT_GIT_PUSH):
            with self.assertRaises(ValueError), _snapshot(config, anonymous=False, record_token_use=False,
                                                         operation=operation, git_worker="refresh"):
                self.fail("Broker scope must not allow other writes")
        connect.assert_not_called()

    @patch.object(server, "_open")
    def test_push_transactions_are_private_and_cannot_write_refresh_or_issue_data(self, connect):
        from python_catalog import _snapshot

        config = server.ServerDatabase("postgresql", Path("/private/socket"), "redmine", "reader", "writer")
        for name in server.GIT_PUSH_OPERATIONS:
            for options in ({}, {"delivery": True}, {"local": True}, {"git_worker": "refresh"},
                            {"git_worker": "audit"}, {"git_worker": "push", "delivery": True},
                            {"git_worker": "push", "record_token_use": True}, {"git_worker": "push", "anonymous": True}):
                kwargs = dict(anonymous=False, record_token_use=False, operation=WriteOperation[name])
                with self.subTest(name=name, options=options), self.assertRaises(ValueError), _snapshot(
                        config, **(kwargs | options)):
                    self.fail("Invalid push context")
            writer = server.Writer(None, "postgresql", False, WriteOperation[name])
            forbidden = ["UPDATE issues SET status_id=3 WHERE id=1", "INSERT INTO time_entries(hours) VALUES(1)"]
            if name == "RECOVER_GIT_PUSH":
                forbidden.append("UPDATE git_host_deliveries SET sync_status='completed' WHERE id=1")
            else:
                forbidden.append("INSERT INTO git_host_recovery_runs(status) VALUES('completed')")
            for sql in forbidden:
                with self.assertRaisesRegex(ValueError, "Unsupported server mutation"):
                    writer.execute(sql)
        for operation in (WriteOperation.UPDATE_GIT_REFRESH, WriteOperation.IMPORT_GIT_APPLICATION,
                          WriteOperation.RECEIVE_GIT_DELIVERY, WriteOperation.UPDATE_ISSUE):
            with self.assertRaises(ValueError), _snapshot(config, anonymous=False, record_token_use=False,
                                                         operation=operation, git_worker="push"):
                self.fail("Unrelated push operation")
        connect.assert_not_called()

    def test_application_requires_reconciliation_guards_before_the_first_retry(self):
        import python_core_git_application_proof as proof

        db = server.Reader(None, "postgresql", False)
        with patch.object(proof, "_check_server_table", side_effect=[None, ValueError]) as check:
            with self.assertRaises(ValueError):
                proof.guards(db)
            self.assertEqual([proof.APPLICATIONS, proof.RECONCILIATIONS],
                             [call.args[1] for call in check.call_args_list])
        with patch.object(proof, "_check_server_table") as check:
            proof.guards(db)
            proof.reconciliation_guards(db)
            self.assertEqual(check.call_count, 2)

    @patch.object(server, "_open")
    def test_private_git_operations_have_one_worker_each(self, connect):
        from python_catalog import _snapshot

        self.assertEqual(set(WriteOperation.__members__), server.SERVER_OPERATIONS)
        config = server.ServerDatabase("mysql", Path("/private/db"), "redmine", "reader", "writer")
        for scope, names in server.GIT_WORKERS.items():
            for name in names:
                for other in (None, *server.GIT_WORKERS):
                    if other == scope:
                        continue
                    with self.subTest(operation=name, other=other), self.assertRaises(ValueError), _snapshot(
                            config, anonymous=False, record_token_use=False, operation=WriteOperation[name],
                            git_worker=other):
                        self.fail("Private operation accepted outside its worker")
                    with self.assertRaises(ValueError), server.server_snapshot(
                            config, False, WriteOperation[name], git_worker=other):
                        self.fail("Server opened a connection for the wrong worker")
        connect.assert_not_called()

    @patch.object(server, "_open")
    def test_audit_scope_cannot_be_shared_with_rest_or_other_workers(self, connect):
        from python_catalog import _snapshot

        config = server.ServerDatabase("mysql", Path("/private/db"), "redmine", "reader", "writer")
        for name in server.GIT_AUDIT_OPERATIONS:
            for options in ({}, {"delivery": True}, {"local": True}, {"git_worker": "refresh"},
                            {"git_worker": "push"}, {"git_worker": "audit", "delivery": True},
                            {"git_worker": "audit", "record_token_use": True}, {"git_worker": "audit", "anonymous": True}):
                kwargs = dict(anonymous=False, record_token_use=False, operation=WriteOperation[name])
                with self.subTest(name=name, options=options), self.assertRaises(ValueError), _snapshot(
                        config, **(kwargs | options)):
                    self.fail("Invalid audit context")
            writer = server.Writer(None, "mysql", False, WriteOperation[name])
            for sql in ("UPDATE repositories SET git_host_checkpoint_sha=? WHERE id=?",
                        "INSERT INTO git_host_push_head_applications(run_id) VALUES(?)",
                        "UPDATE git_host_push_head_audit_fences SET request_fingerprint=? WHERE id=?"):
                with self.assertRaisesRegex(ValueError, "Unsupported server mutation"):
                    writer.execute(sql)
        for scope in ("audit", "", "unknown"):
            with self.assertRaises(ValueError), _snapshot(config, anonymous=False, record_token_use=False,
                                                         operation=WriteOperation.IMPORT_GIT_PUSH, git_worker=scope):
                self.fail("Unknown scope or unrelated operation")
        connect.assert_not_called()

    def test_configuration(self):
        with patch.dict(os.environ, ENV, clear=True):
            db = server.configured_database()
            self.assertEqual(db, server.ServerDatabase("postgresql", Path("/private/socket"), "redmine", "reader"))
            for key, value in (("SQLITE_DB", "/db"), ("DB_ENGINE", "sqlite"), ("DB_NAME", ""),
                               ("DB_SOCKET", "relative"), ("DB_USER", "wrong name")):
                with self.subTest(key=key), patch.dict(os.environ, {"REDMINE_PYTHON_CORE_" + key: value}):
                    with self.assertRaises(ValueError):
                        create_app()
            with self.assertRaisesRegex(ValueError, "Invalid browser authentication mode"):
                PythonCore(db, "redmine.example", browser_mode="read")
            with self.assertRaisesRegex(ValueError, "dedicated writer"):
                PythonCore(db, "redmine.example", browser_mode="local")
            target = replace(db, writer="writer")
            with self.assertRaisesRegex(ValueError, "local browser authentication"):
                PythonCore(target, "redmine.example", browser_project_mode="read")
            for feature in ("project_settings", "membership", "roadmap", "project_file", "wiki"):
                with self.assertRaisesRegex(ValueError, "requires browser projects"):
                    PythonCore(target, "redmine.example", browser_mode="local", **{f"browser_{feature}_mode": "edit"})
            with self.assertRaisesRegex(ValueError, "attachment directory"):
                PythonCore(target, "redmine.example", browser_mode="local", browser_project_mode="read",
                           browser_project_file_mode="read")
            for feature in ("news", "document", "forum"):
                with self.assertRaisesRegex(ValueError, "requires browser projects"):
                    PythonCore(target, "redmine.example", browser_mode="local", **{f"browser_{feature}_mode": "read"})
                with self.assertRaisesRegex(ValueError, "attachment storage"):
                    PythonCore(target, "redmine.example", browser_mode="local", browser_project_mode="read",
                               **{f"browser_{feature}_mode": "edit+files"})
            with self.assertRaisesRegex(ValueError, "local browser authentication"):
                PythonCore(target, "redmine.example", browser_issue_mode="read")
            local = {"browser_mode": "local", "browser_project_mode": "read"}
            with self.assertRaisesRegex(ValueError, "attachment directory"):
                PythonCore(target, "redmine.example", **local, browser_wiki_mode="edit+files")
            with self.assertRaisesRegex(ValueError, "requires the browser editor"):
                PythonCore(target, "redmine.example", **local, browser_wiki_mode="read", browser_wiki_admin_mode="manage")
            for name in ("wiki_write_mode", "wiki_action_mode"):
                with self.assertRaisesRegex(ValueError, "dedicated writer"):
                    PythonCore(db, "redmine.example", **{name: "oauth"})
            with self.assertRaisesRegex(ValueError, "Browser search requires"):
                PythonCore(target, "redmine.example", browser_mode="local", browser_search_mode="read")
            with self.assertRaisesRegex(ValueError, "require browser issue reads"):
                PythonCore(target, "redmine.example", **local, browser_repository_mode="read+links")
            with self.assertRaisesRegex(ValueError, "registry and a mirror root"):
                PythonCore(target, "redmine.example", **local, browser_repository_mode="read")
            with self.assertRaisesRegex(ValueError, "dedicated writer"):
                PythonCore(db, "redmine.example", repository_write_mode="oauth")
            for mode in ("read", "edit", "edit+files"):
                with self.assertRaisesRegex(ValueError, "requires browser authentication"):
                    PythonCore(target, "redmine.example", browser_time_mode=mode)
            with self.assertRaisesRegex(ValueError, "attachment directory"):
                PythonCore(target, "redmine.example", browser_mode="local", browser_time_mode="edit+files")
            for key in ("account_write_mode", "account_email_mode"):
                with self.assertRaisesRegex(ValueError, "dedicated writer"):
                    PythonCore(db, "redmine.example", account_mode="oauth+api-key", **{key: "api-key"})
            transfers = ("download_mode", "file_write_mode", "attachment_write_mode", "document_attachment_mode")
            for key in (*transfers, "forum_write_mode", "news_write_mode", "news_comment_mode", "document_write_mode",
                        "time_entry_write_mode", "membership_write_mode", "group_write_mode",
                        "user_write_mode", "user_delete_mode", "role_write_mode", "workflow_write_mode", "watcher_mode"):
                with self.assertRaisesRegex(ValueError, "dedicated writer"):
                    PythonCore(db, "redmine.example", **{key: "oauth"})
                if key in transfers:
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

    def test_reaction_switch_uses_integer_prefix_without_sql_casts(self):
        from python_core_reactions import _enabled

        db = MagicMock()
        for value, expected in (("1", True), ("2", True), (" +002", True), ("0.8", False), ("", False),
                                (None, False), ("-1", False), ("disabled", False)):
            with self.subTest(value=value):
                db.execute.return_value.fetchall.return_value = [(value,)]
                self.assertEqual(_enabled(db), expected)

    def test_local_project_worker_rejects_unrelated_writes(self):
        config = server.ServerDatabase("mysql", Path("/private/mysql.sock"), "redmine", "reader", "writer")
        with patch.object(server, "_open") as connect:
            for operation in (None, WriteOperation.DELETE_ISSUE, WriteOperation.BROWSER_SESSION):
                with self.assertRaisesRegex(ValueError, "Unsupported local project worker"):
                    with project_worker_snapshot(config, operation, local=True):
                        self.fail("Unexpected local worker access")
            connect.assert_not_called()

    def test_browser_session_refresh_is_separate_from_rest_token_use(self):
        config = server.ServerDatabase("mysql", Path("/private/mysql.sock"), "redmine", "reader", "writer")
        with patch.object(server, "_open") as connect:
            for operation in (None, WriteOperation.DELIVER_PROJECT, WriteOperation.RECEIVE_GIT_DELIVERY,
                              WriteOperation.DELETE_PROJECT,
                              WriteOperation.DELIVER_USERS, WriteOperation.CREATE_USER, WriteOperation.UPDATE_USER):
                with self.assertRaisesRegex(ValueError, "Unsupported local server operation"):
                    with server.server_snapshot(config, True, operation, browser=True):
                        self.fail("Unexpected browser access")
            connect.assert_not_called()

        db = MagicMock()
        for operation in (WriteOperation.CREATE_TIME_ENTRY, WriteOperation.UPDATE_TIME_ENTRY_UPLOAD,
                          WriteOperation.DELETE_TIME_ENTRY, WriteOperation.CREATE_QUERY,
                          WriteOperation.PROJECT_STATUS, WriteOperation.COPY_PROJECT, WriteOperation.SCHEDULE_PROJECT,
                          WriteOperation.CREATE_USER_FORM, WriteOperation.UPDATE_USER_FORM,
                          WriteOperation.LOCK_USER, WriteOperation.DELETE_USER, WriteOperation.CREATE_GROUP,
                          WriteOperation.UPDATE_GROUP, WriteOperation.DELETE_GROUP, WriteOperation.ADD_GROUP_USERS,
                          WriteOperation.REMOVE_GROUP_USERS, WriteOperation.CREATE_ROLE, WriteOperation.UPDATE_ROLE,
                          WriteOperation.UPDATE_PERMISSIONS, WriteOperation.DELETE_ROLE, WriteOperation.EDIT_WORKFLOWS,
                          WriteOperation.CREATE_GIT_CONNECTION, WriteOperation.DELETE_GIT_CONNECTION,
                          WriteOperation.LINK_GIT_REQUEST, WriteOperation.UPDATE_ATTACHMENT, WriteOperation.DELETE_ATTACHMENT,
                          WriteOperation.STAGE_IMPORT, WriteOperation.RUN_ISSUE_IMPORT,
                          WriteOperation.RUN_TIME_IMPORT, WriteOperation.RUN_USER_IMPORT,
                          WriteOperation.CREATE_FIELD, WriteOperation.UPDATE_FIELD,
                          WriteOperation.DELETE_FIELD, WriteOperation.CREATE_FIELD_CHOICE,
                          WriteOperation.UPDATE_FIELD_CHOICES, WriteOperation.DELETE_FIELD_CHOICE,
                          WriteOperation.CREATE_ENUMERATION, WriteOperation.UPDATE_ENUMERATION,
                          WriteOperation.DELETE_ENUMERATION, WriteOperation.UPDATE_ACTIVITIES,
                          WriteOperation.RESET_ACTIVITIES,
                          WriteOperation.CREATE_TRACKER, WriteOperation.UPDATE_TRACKER, WriteOperation.DELETE_TRACKER,
                          WriteOperation.EDIT_TRACKER_FIELDS, WriteOperation.CREATE_ISSUE_STATUS,
                          WriteOperation.UPDATE_ISSUE_STATUS, WriteOperation.DELETE_ISSUE_STATUS, WriteOperation.APPLY_DONE_RATIOS):
            browser = server.Writer(db, "mysql", True, operation, browser=True)
            browser.execute(server.SESSION_UPDATE, ("2026-01-01 01:02:03", 1))
            for sql in (server.TOKEN_UPDATE, "UPDATE tokens SET updated_on=? WHERE id=?"):
                with self.assertRaises(ValueError):
                    browser.execute(sql)
            rest = server.Writer(db, "mysql", True, operation)
            with self.assertRaises(ValueError):
                rest.execute(server.SESSION_UPDATE)

    def test_repository_lifecycle_operation_boundaries(self):
        config = server.ServerDatabase("postgresql", Path("/private/db"), "redmine", "reader", "writer")
        insert = "INSERT INTO repositories(project_id) VALUES(?)"
        delete = "DELETE FROM repositories WHERE id=?"
        for op, allowed, forbidden in ((WriteOperation.BROWSER_CREATE_REPOSITORY, insert, delete),
                                       (WriteOperation.BROWSER_DELETE_REPOSITORY, delete, insert)):
            with patch.object(server, "_open") as connect:
                with self.assertRaisesRegex(ValueError, "local browser"):
                    with server.server_snapshot(config, False, op):
                        self.fail("Unexpected REST access")
                connect.assert_not_called()
            writer = server.Writer(MagicMock(), "mysql", False, op, browser=True)
            writer.execute(allowed, (1,))
            for denied in (forbidden, "DELETE FROM issues WHERE id=?", "DELETE FROM git_host_connections WHERE id=?",
                           "UPDATE repositories SET git_host_reference_only=FALSE WHERE id=?"):
                with self.assertRaises(ValueError):
                    writer.execute(denied, (1,))

    def test_repository_administration_has_separate_browser_grants(self):
        config = server.ServerDatabase("postgresql", Path("/private/db"), "redmine", "reader", "writer")
        attrib = "UPDATE changesets SET user_id=? WHERE repository_id=? AND committer=?"
        metadata = "UPDATE repositories SET identifier=?,is_default=? WHERE id=?"
        for op, allowed, other in ((WriteOperation.BROWSER_REPOSITORY, metadata, attrib),
                                   (WriteOperation.BROWSER_COMMITTERS, attrib, metadata)):
            with patch.object(server, "_open") as connect:
                with self.assertRaisesRegex(ValueError, "local browser"):
                    with server.server_snapshot(config, False, op):
                        self.fail("Unexpected REST access")
                connect.assert_not_called()
            db = MagicMock()
            writer = server.Writer(db, "postgresql", False, op, browser=True)
            writer.execute(allowed, (1, 2, 3))
            for denied in (other, "UPDATE repositories SET url=? WHERE id=?",
                           "UPDATE repositories SET git_host_reference_only=FALSE WHERE id=?",
                           "UPDATE changesets SET committer=? WHERE id=?", "DELETE FROM repositories WHERE id=?"):
                with self.assertRaises(ValueError):
                    writer.execute(denied)
            self.assertEqual(1, db.cursor.call_count)

    def test_site_admin_general_settings_grants_are_browser_only(self):
        config = server.ServerDatabase("mysql", Path("/private/mysql.sock"), "redmine", "reader", "writer")
        op = WriteOperation.BROWSER_GENERAL_SETTINGS
        with patch.object(server, "_open") as connect:
            with self.assertRaisesRegex(ValueError, "local browser"):
                with server.server_snapshot(config, False, op):
                    self.fail("Unexpected REST access")
            connect.assert_not_called()
        db = MagicMock()
        writer = server.Writer(db, "mysql", False, op, browser=True)
        writer.execute("UPDATE settings SET value=?,updated_on=? WHERE name=?", ("Site", None, "app_title"))
        writer.execute("INSERT INTO settings(name,value,updated_on) VALUES(?,?,?)", ("app_title", "Site", None))
        for query in ("UPDATE settings SET name=? WHERE name=?", "DELETE FROM settings WHERE name=?",
                      "UPDATE users SET admin=? WHERE id=?", "INSERT INTO tokens(value) VALUES(?)"):
            with self.assertRaises(ValueError):
                writer.execute(query)
        session = server.Writer(db, "mysql", False, WriteOperation.BROWSER_SESSION, browser=True)
        with self.assertRaises(ValueError):
            session.execute("UPDATE settings SET value=? WHERE name=?", ("Site", "app_title"))
        self.assertEqual(2, db.cursor.call_count)

    def test_site_admin_security_settings_keep_factor_removal_separate(self):
        config = server.ServerDatabase("mysql", Path("/private/mysql.sock"), "redmine", "reader", "writer")
        for op in (WriteOperation.BROWSER_SECURITY_SETTINGS, WriteOperation.BROWSER_DISABLE_TWOFA):
            with patch.object(server, "_open") as connect:
                with self.assertRaisesRegex(ValueError, "local browser"):
                    with server.server_snapshot(config, False, op):
                        self.fail("Unexpected REST access")
                connect.assert_not_called()
            db = MagicMock()
            writer = server.Writer(db, "mysql", False, op, browser=True)
            writer.execute("UPDATE settings SET value=? WHERE name=?", ("1", "login_required"))
            writer.execute("INSERT INTO python_user_notifications(kind) VALUES(?)", ("settings",))
            for query in ("INSERT INTO tokens(value) VALUES(?)", "UPDATE users SET admin=TRUE WHERE id=?",
                          "DELETE FROM settings WHERE name=?"):
                with self.assertRaises(ValueError):
                    writer.execute(query, (1,))
            for query in ("UPDATE users SET twofa_scheme=NULL WHERE id=?", "DELETE FROM tokens WHERE user_id=?"):
                if op is WriteOperation.BROWSER_DISABLE_TWOFA:
                    writer.execute(query, (1,))
                else:
                    with self.assertRaises(ValueError):
                        writer.execute(query, (1,))
        general = server.Writer(MagicMock(), "mysql", False, WriteOperation.BROWSER_GENERAL_SETTINGS, browser=True)
        with self.assertRaises(ValueError):
            general.execute("INSERT INTO python_user_notifications(kind) VALUES(?)", ("settings",))

    def test_browser_self_delete_grants_only_add_factor_replay_protection(self):
        db = MagicMock()
        writer = server.Writer(db, "mysql", True, WriteOperation.BROWSER_SELF_DELETE, browser=True)
        writer.execute(server.SESSION_UPDATE, ("2026-01-01 01:02:03", 1))
        writer.execute("UPDATE users SET twofa_totp_last_used_at=? WHERE id=?", (123, 1))
        for column in ("admin", "status", "hashed_password", "twofa_scheme", "twofa_totp_key", "auth_source_id"):
            with self.assertRaises(ValueError):
                writer.execute(f"UPDATE users SET {column}=? WHERE id=?", (0, 1))
        self.assertEqual(2, db.cursor.call_count)

    def test_browser_registration_grants_separate_activation_and_recovery(self):
        db = MagicMock()
        for operation in (WriteOperation.BROWSER_REGISTER, WriteOperation.BROWSER_ACTIVATE, WriteOperation.BROWSER_SEND_LINK):
            writer = server.Writer(db, "mysql", True, operation, browser=True)
            for column in ("admin", "hashed_password", "twofa_scheme", "auth_source_id"):
                with self.assertRaises(ValueError):
                    writer.execute(f"UPDATE users SET {column}=? WHERE id=?", (0, 1))
            if operation != WriteOperation.BROWSER_REGISTER:
                with self.assertRaises(ValueError):
                    writer.execute("INSERT INTO users(login) VALUES(?)", ("test",))
            if operation != WriteOperation.BROWSER_ACTIVATE:
                with self.assertRaises(ValueError):
                    writer.execute("UPDATE users SET status=1 WHERE id=?", (1,))
        self.assertEqual(0, db.cursor.call_count)

    def test_browser_pairing_grants_exclude_password_and_role_changes(self):
        db = MagicMock()
        writer = server.Writer(db, "mysql", True, WriteOperation.BROWSER_PAIRING, browser=True)
        for column in ("twofa_scheme", "twofa_totp_key", "twofa_totp_last_used_at"):
            writer.execute(f"UPDATE users SET {column}=? WHERE id=?", (None, 1))
        for column in ("hashed_password", "salt", "admin", "auth_source_id"):
            with self.assertRaises(ValueError):
                writer.execute(f"UPDATE users SET {column}=? WHERE id=?", (None, 1))
        self.assertEqual(3, db.cursor.call_count)

    def test_browser_twofa_grants_are_separate_from_password_login(self):
        db = MagicMock()
        sql = "UPDATE users SET twofa_totp_last_used_at=? WHERE id=?"
        for operation in (WriteOperation.BROWSER_LOGIN, WriteOperation.BROWSER_SESSION):
            with self.assertRaises(ValueError):
                server.Writer(db, "mysql", True, operation, browser=True).execute(sql, (30, 1))
        writer = server.Writer(db, "mysql", True, WriteOperation.BROWSER_TWOFA, browser=True)
        writer.execute(sql, (30, 1))
        for column in ("hashed_password", "twofa_scheme", "twofa_totp_key", "admin"):
            with self.assertRaises(ValueError):
                writer.execute(sql.replace("twofa_totp_last_used_at", column), (30, 1))
        self.assertEqual(1, db.cursor.call_count)

    def test_catalog_updates_check_every_column_and_reject_unknown_subqueries(self):
        from python_core_tracker_writes import APPLY_RATIOS, CLOSE_ISSUES

        db = MagicMock()
        writer = server.Writer(db, "mysql", True, WriteOperation.APPLY_DONE_RATIOS)
        writer.execute(APPLY_RATIOS)
        with self.assertRaises(ValueError):
            writer.execute(CLOSE_ISSUES, ("1", 1))
        with self.assertRaises(ValueError):
            writer.execute(APPLY_RATIOS.replace("lock_version=", "status_id="))
        for column in ("lock_version", "done_ratio"):
            writer.permissions = {grant for grant in WriteOperation.APPLY_DONE_RATIOS.value if grant[2] != column}
            with self.assertRaises(ValueError):
                writer.execute(APPLY_RATIOS)
        self.assertEqual(db.cursor.call_count, 1)

    def test_workflow_pages_include_noncontiguous_ids_and_partial_final_pages(self):
        import sqlite3
        from python_core_workflow_writes import ordered_rows

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE rows_for_revision(value TEXT, id INTEGER PRIMARY KEY)")
        db.executemany("INSERT INTO rows_for_revision VALUES('row', ?)", [(9,), (3,), (7,), (1,)])
        with patch.object(server, "MAX_READ_ROWS", 2):
            def ids():
                return [row[-1] for row in ordered_rows(db, "SELECT value,id FROM rows_for_revision", "id")]

            self.assertEqual(ids(), [1, 3, 7, 9])
            db.execute("DELETE FROM rows_for_revision WHERE id=7")
            self.assertEqual(ids(), [1, 3, 9])

    def test_workflow_snapshot_rejects_excess_rules_instead_of_truncating(self):
        import python_core_workflow_writes as workflows

        row = (1, 2, 0, 1, 0, 0, "WorkflowTransition", None, None, 1)
        db = server.Reader(MagicMock(), "postgresql", False)
        with patch.object(workflows, "MAX_RULES", 1), patch.object(workflows, "ordered_rows") as rows:
            rows.return_value = [row]
            self.assertEqual([workflows.Rule(*row)], list(workflows.workflow_rules(db)))
            self.assertEqual("id", rows.call_args.args[-1])
            rows.return_value = [row, (*row[:-1], 2)]
            with self.assertRaisesRegex(ValueError, "rule limit"):
                list(workflows.workflow_rules(db))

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

    def test_repeated_numbered_arguments_preserve_order_and_trailing_limit(self):
        sql = "SELECT ?1,?2,?1,? LIMIT ?"
        self.assertEqual(server._numbered(sql, ("?2", 2, 3, 4)), ("SELECT ?,?,?,? LIMIT ?", ("?2", 2, "?2", 3, 4)))
        for invalid in ("SELECT ?0", "SELECT ?2", "SELECT ?1,?"):
            with self.assertRaises(ValueError):
                server._numbered(invalid, (1,))
        with self.assertRaises(ValueError):
            server._numbered("SELECT ?1", (1, 2))

    def test_schedule_checks_encoded_size_before_changing_project_status(self):
        from python_core_project_jobs import Deletion

        db = server.Writer(MagicMock(), "postgresql", True, WriteOperation.SCHEDULE_PROJECT)
        caller, tree = MagicMock(admin=True), MagicMock()
        tree.rows = {7: dict(id=7, lft=1, parent_id=None, identifier="root", created_on=None, status=1, name="Root")}
        tree.subtree.return_value = [tree.rows[7]]
        with patch("python_core_project_jobs.ProjectContent"), patch.object(db, "execute") as execute:
            execute.return_value.rowcount = 1
            plan = Deletion(db, tree, [7], caller, None)
            plan.trees = {7: "雪" * 21845 + "x"}
            with self.assertRaisesRegex(ValueError, "server queue limit"):
                plan.schedule(db, caller, "2026-01-01", None)
            execute.assert_not_called()
            plan.trees = {7: "雪" * 21845}
            plan.schedule(db, caller, "2026-01-01", None)
            self.assertEqual(2, execute.call_count)

    def test_project_removal_savepoint_is_worker_only(self):
        worker = server.Writer(MagicMock(), "mysql", False, WriteOperation.DELETE_PROJECT)
        service = server.Writer(MagicMock(), "mysql", True, WriteOperation.SCHEDULE_PROJECT)
        for verb in ("SAVEPOINT", "ROLLBACK TO", "RELEASE SAVEPOINT"):
            sql = verb + " project_removal"
            worker.execute(sql)
            with self.assertRaises(ValueError):
                worker.execute(verb + " other")
            with self.assertRaises(ValueError):
                service.execute(sql)
        with self.assertRaises(ValueError):
            service.execute("DELETE FROM projects WHERE id=?", (1,))

    def test_import_writers_isolate_row_savepoints_and_table_grants(self):
        for operation in (WriteOperation.STAGE_IMPORT, WriteOperation.RUN_ISSUE_IMPORT,
                          WriteOperation.RUN_TIME_IMPORT, WriteOperation.RUN_USER_IMPORT):
            with self.subTest(operation=operation.name):
                writer = server.Writer(MagicMock(), "postgresql", True, operation)
                writer.execute("UPDATE imports SET finished=TRUE WHERE id=?", (1,))
                for verb in ("SAVEPOINT", "ROLLBACK TO", "RELEASE SAVEPOINT"):
                    with self.assertRaises(ValueError):
                        writer.execute(verb + " project_removal")
                    if operation == WriteOperation.RUN_ISSUE_IMPORT:
                        writer.execute(verb + " issue_row")
                    else:
                        with self.assertRaises(ValueError):
                            writer.execute(verb + " issue_row")
                for table, required in (("issues", WriteOperation.RUN_ISSUE_IMPORT),
                                        ("time_entries", WriteOperation.RUN_TIME_IMPORT),
                                        ("users", WriteOperation.RUN_USER_IMPORT)):
                    if operation != required:
                        with self.assertRaises(ValueError):
                            writer.execute(f"INSERT INTO {table}(id) VALUES(?)", (1,))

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
                                  (replace(config, writer="writer"), WriteOperation.IMPORT_GIT_APPLICATION)):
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

    @patch.object(server, "_check_schema")
    def test_writer_releases_only_after_transaction_end(self, _):
        for engine in ("mysql", "postgresql"):
            config = server.ServerDatabase(engine, Path("/private/socket"), "redmine", "reader", "writer")
            for failure in ("none", "body", "unlock", "rollback", "busy"):
                with self.subTest(engine=engine, failure=failure):
                    db = MagicMock()
                    cursor = db.cursor.return_value.__enter__.return_value
                    cursor.fetchone.return_value = (int(failure != "busy"),)
                    steps = []

                    def execute(sql):
                        if "RELEASE_LOCK" in sql or "pg_advisory_unlock" in sql:
                            steps.append("unlock")
                            if failure == "unlock":
                                raise OSError("Connection lost")

                    def rollback():
                        steps.append("rollback")
                        if failure == "rollback" and len(steps) > 1:
                            raise OSError("Rollback failed")

                    cursor.execute.side_effect = execute
                    db.rollback.side_effect = rollback
                    db.commit.side_effect = lambda: steps.append("commit")
                    db.close.side_effect = lambda: steps.append("close")

                    def claim():
                        with server.server_snapshot(config, False, WriteOperation.DELIVER_USERS):
                            steps.append("claim")
                            if failure in ("body", "rollback"):
                                raise LookupError

                    with patch.object(server, "_open", return_value=(db, OSError)):
                        if failure == "busy":
                            with self.assertRaisesRegex(ValueError, "busy"):
                                claim()
                            self.assertEqual(["rollback", "close"], steps)
                        elif failure == "rollback":
                            with self.assertRaisesRegex(ValueError, "transaction unavailable"):
                                claim()
                            self.assertEqual(["rollback", "claim", "rollback", "close"], steps)
                        elif failure == "body":
                            with self.assertRaises(LookupError):
                                claim()
                            self.assertEqual(["rollback", "claim", "rollback", "unlock", "close"], steps)
                        else:
                            claim()
                            self.assertEqual(["rollback", "claim", "commit", "unlock", "close"], steps)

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
                         issue_update_mode="oauth")
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
            for path, expected in (("/projects.json", "GET, HEAD, POST"), ("/projects/1.xml", "GET, HEAD, PUT, PATCH"),
                                   ("/projects/1/close.json", "POST, PUT"), ("/issues.json", "GET, HEAD, POST"),
                                   ("/issues/1.xml", "GET, HEAD, PUT, PATCH"), ("/memberships/1.json", "GET, HEAD")):
                with self.subTest(path=path):
                    response = await client.delete(path)
                    self.assertEqual(response.status_code, 405)
                    self.assertEqual(response.headers["allow"], expected)

    async def test_group_and_membership_modes_are_independent(self):
        config = server.ServerDatabase("mysql", Path("/private/db.sock"), "redmine", "reader", "writer")
        for groups, members in (("off", "oauth"), ("oauth", "off")):
            app = PythonCore(config, "redmine.example", group_write_mode=groups, membership_write_mode=members)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                for path, mode, disabled in (("/groups/3.json", groups, 405), ("/groups/3/users/1.xml", groups, 404),
                                             ("/memberships/2.xml", members, 405), ("/users/2.json", "off", 405)):
                    with self.subTest(groups=groups, path=path), patch.object(server, "_open") as connect:
                        result = await client.delete(path, headers={"X-Redmine-API-Key": "key"})
                        self.assertEqual(result.status_code, disabled if mode == "off" else 403)
                        connect.assert_not_called()

    async def test_personal_writes_require_opt_in_and_one_https_api_key(self):
        config = server.ServerDatabase("mysql", Path("/private/db.sock"), "redmine", "reader", "writer")
        key = {"X-Redmine-API-Key": "key"}
        oauth = {"Authorization": "Bearer token"}
        aliases = "/users/3/email_addresses"
        for mode, write, email in (("oauth", "api-key", "api-key"), ("oauth+api-key", "off", "api-key"),
                                   ("oauth+api-key", "api-key", "off"), ("oauth+api-key", "api-key", "api-key")):
            app = PythonCore(config, "redmine.example", account_mode=mode, account_write_mode=write,
                             account_email_mode=email)
            active = mode == "oauth+api-key" and write == "api-key"
            transport = httpx.ASGITransport(app=app)
            with self.subTest(mode=mode, write=write, email=email), patch.object(server, "_open") as connect:
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    self.assertEqual((await client.get("/my/account")).status_code, 401 if active else 404)
                    self.assertEqual((await client.get(aliases)).status_code, 401 if active and email == "api-key" else 404)
                    for path in ("/my/account.json", "/my/account.xml"):
                        result = await client.put(path, headers=oauth, json={})
                        self.assertEqual(result.status_code, 403 if active else 405)
                    self.assertEqual((await client.get("/my/password", headers=key)).status_code, 404)
                    if active and email == "api-key":
                        for path in ("/my/account", aliases):
                            for headers in (oauth, oauth | key, key | {"Cookie": "sid=test"}):
                                self.assertEqual((await client.get(path, headers=headers)).status_code, 403)
                            result = await client.get("http://redmine.example" + path, headers=key)
                            self.assertEqual(result.status_code, 403)
                            self.assertEqual((await client.post(path, headers=key, data={"x": "y"})).status_code, 403)
                connect.assert_not_called()

    async def test_server_role_and_workflow_forms_require_matching_modes(self):
        config = server.ServerDatabase("mysql", Path("/private/db.sock"), "redmine", "reader", "writer")
        key = {"X-Redmine-API-Key": "key"}
        for roles, workflows in (("off", "oauth"), ("oauth+api-key", "off"), ("oauth", "oauth+api-key")):
            app = PythonCore(config, "redmine.example", role_mode=roles, workflow_mode=workflows,
                             role_write_mode="oauth", workflow_write_mode="oauth")
            with self.subTest(roles=roles, workflows=workflows), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    for path, mode in (("/roles", roles), ("/roles/permissions.csv", roles),
                                       ("/workflows", workflows), ("/trackers/fields", workflows),
                                       ("/issue_statuses", workflows)):
                        self.assertEqual((await client.get(path)).status_code, 404 if mode == "off" else 401)
                    for path, mode in (("/roles/new", roles), ("/roles/2/edit", roles),
                                       ("/workflows/copy", workflows), ("/trackers/new", workflows),
                                       ("/issue_statuses/1/edit", workflows)):
                        self.assertEqual((await client.get(path, headers=key)).status_code, 404 if mode == "off" else 403)
                    for path, mode in (("/roles/permissions", roles), ("/workflows/duplicate", workflows)):
                        result = await client.post(path, headers={"Authorization": "Bearer token"}, data={"x": "y"})
                        self.assertEqual(result.status_code, 404 if mode == "off" else 403)
                connect.assert_not_called()

    async def test_server_agile_and_issue_editors_check_independent_credentials(self):
        config = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader")
        with self.assertRaisesRegex(ValueError, "dedicated writer"):
            PythonCore(config, "redmine.example", agile_write_mode="oauth")
        key = {"X-Redmine-API-Key": "key"}
        base = "/projects/demo/issues"
        for read, edit in (("off", "oauth"), ("oauth", "off"), ("oauth+api-key", "oauth")):
            app = PythonCore(replace(config, writer="writer"), "redmine.example",
                             issue_mode=read, issue_update_mode=edit, agile_write_mode=edit,
                             issue_write_mode="oauth+api-key")
            with self.subTest(read=read, edit=edit), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    for suffix in ("/board", "/backlog.html", "/board/limits", "/sprints/1"):
                        result = await client.get(base + suffix)
                        self.assertEqual(result.status_code, 404 if read == "off" else 401)
                        if read == "oauth":
                            self.assertEqual((await client.get(base + suffix, headers=key)).status_code, 403)
                    for method, path in (("GET", base + "/sprints/new"), ("GET", base + "/sprints/1/edit"),
                                         ("POST", base + "/sprints"), ("PATCH", base + "/sprints/1/close"),
                                         ("PATCH", base + "/board/limits/2"), ("PATCH", base + "/1/sprint"),
                                         ("GET", "/issues/1/edit"), ("POST", "/issues/preview?issue_id=1")):
                        result = await client.request(method, path, headers=key,
                                                      data=None if method == "GET" else {"revision": "old"})
                        self.assertEqual(result.status_code, 404 if "off" in (read, edit) else 403, path)
                    self.assertEqual((await client.get(base + "/preview", headers=key)).status_code, 404)
                connect.assert_not_called()

    async def test_server_issue_forms_require_read_and_create_with_the_same_credential(self):
        config = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader", "writer")
        key = {"X-Redmine-API-Key": "key"}
        for read, create in (("off", "oauth+api-key"), ("oauth+api-key", "off"), ("oauth+api-key", "oauth"),
                             ("oauth", "oauth+api-key")):
            app = PythonCore(config, "redmine.example", issue_mode=read, issue_write_mode=create,
                             issue_update_mode="oauth", issue_delete_mode="oauth+api-key")
            with self.subTest(read=read, create=create), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    for base in ("/issues", "/projects/demo/issues"):
                        for suffix in ("/new", "/1/copy"):
                            result = await client.get(base + suffix, headers=key)
                            self.assertEqual(result.status_code, 404 if "off" in (read, create) else 403)
                        result = await client.post(base, headers=key, json={"issue": {"subject": "Create"}})
                        self.assertEqual(result.status_code, 405 if "off" in (read, create) else 403)
                        for suffix in ("", ".html", ".atom", ".csv", ".pdf"):
                            result = await client.delete(base + suffix, headers=key)
                            self.assertEqual(result.status_code, 405)
                            methods = "GET, HEAD" if suffix or "off" in (read, create) else "GET, HEAD, POST"
                            self.assertEqual(result.headers["allow"], methods)
                    for path in ("/issues/1", "/issues/1.html", "/issues/1.atom", "/issues/1.pdf"):
                        self.assertEqual((await client.get(path)).status_code, 404 if read == "off" else 401)
                        for method in ("POST", "PUT", "PATCH", "DELETE"):
                            result = await client.request(method, path, headers=key)
                            self.assertEqual(result.status_code, 404 if read == "off" else 405)
                connect.assert_not_called()

    async def test_server_issue_actions_apply_credential_and_method_checks_before_connecting(self):
        db = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader", "writer")
        key = {"X-Redmine-API-Key": "key"}
        for read, write in (("off", "oauth"), ("oauth+api-key", "off"), ("oauth+api-key", "oauth"),
                            ("oauth", "oauth+api-key")):
            app = PythonCore(db, "redmine.example", issue_mode=read, issue_write_mode=write,
                             issue_update_mode=write, issue_delete_mode=write, watcher_mode=write)
            with self.subTest(read=read, write=write), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    menu = "/issues/context_menu"
                    result = await client.get(menu)
                    self.assertEqual(result.status_code, 404 if read == "off" else 401)
                    for suffix in ("bulk_edit", "bulk_update", "bulk_delete", "context_menu/watchers"):
                        path = "/issues/" + suffix
                        result = await client.post(path, headers=key, data={"ids[]": "1"})
                        enabled = "off" not in (read, write)
                        self.assertEqual(result.status_code, 403 if enabled else 404)
                        self.assertEqual((await client.delete(path, headers=key)).status_code, 405 if enabled else 404)
                    if write != "oauth+api-key":
                        result = await client.post("/issues/1/watchers.json", headers=key, json={"user_id": 2})
                        self.assertEqual(result.status_code, 404 if write == "off" else 403)
                connect.assert_not_called()

    async def test_csv_imports_require_the_matching_reader_and_writer_before_connecting(self):
        config = server.ServerDatabase("mysql", Path("/private/db.sock"), "redmine", "reader")
        with self.assertRaisesRegex(ValueError, "dedicated writer"):
            PythonCore(config, "redmine.example", user_import_mode="oauth")
        key = {"X-Redmine-API-Key": "key", "Origin": "https://redmine.example"}
        domains = (("issues", 48, "issue_mode", "issue_write_mode"),
                   ("time_entries", 40, "time_entry_mode", "time_entry_write_mode"),
                   ("users", 56, "user_index_mode", "user_import_mode"))
        modes = {field: "oauth+api-key" for _, _, read, write in domains for field in (read, write)}
        for name, width, read, write in domains:
            for option in (read, write):
                with patch("python_core.load_cipher"):
                    app = PythonCore(replace(config, writer="writer"), "redmine.example", **{**modes, option: "oauth"})
                with self.subTest(option=option), patch.object(server, "_open") as connect:
                    transport = httpx.ASGITransport(app=app)
                    async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                        path = f"/{name}/imports/new"
                        self.assertEqual((await client.get(path)).status_code, 401)
                        self.assertEqual((await client.get(path, headers=key)).status_code, 403)
                        run = "/imports/" + "a" * width + "/run"
                        result = await client.post(run, headers=key, data={"next": "1"})
                        self.assertEqual(result.status_code, 403)
                        self.assertEqual((await client.delete(run, headers=key)).status_code, 405)
                    connect.assert_not_called()

    async def test_server_lists_and_forms_require_read_modes(self):
        config = server.ServerDatabase("mysql", Path("/private/db.sock"), "redmine", "reader", "writer")
        key = {"X-Redmine-API-Key": "key"}
        for mode in ("off", "oauth"):
            app = PythonCore(config, "redmine.example", issue_mode=mode, time_entry_mode=mode,
                             issue_write_mode="oauth+api-key", issue_delete_mode="oauth+api-key",
                             time_entry_write_mode="oauth+api-key")
            with self.subTest(mode=mode), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    for path in ("/issues", "/projects/demo/issues.csv", "/issues/changes.atom",
                                 "/projects/demo/issues/report/tracker", "/time_entries", "/time_entries/report.csv"):
                        self.assertEqual((await client.get(path)).status_code, 404 if mode == "off" else 401)
                        self.assertEqual((await client.head(path, headers=key)).status_code, 404 if mode == "off" else 403)
                    for path in ("/issues", "/projects/demo/issues", "/time_entries", "/projects/demo/time_entries"):
                        for method in ("POST", "DELETE"):
                            result = await client.request(method, path, headers=key, data={"id": "1"})
                            if method == "POST" and mode != "off":
                                self.assertEqual(result.status_code, 403)
                            else:
                                self.assertIn(result.status_code, (404, 405))
                    for path in ("/time_entries/1/edit", "/time_entries/new", "/time_entries/context_menu",
                                 "/issues/1/time_entries/new"):
                        self.assertEqual((await client.get(path, headers=key)).status_code, 404 if mode == "off" else 403)
                connect.assert_not_called()

    async def test_server_time_forms_require_matching_write_credentials_before_connecting(self):
        config = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader", "writer")
        key = {"X-Redmine-API-Key": "key", "Origin": "https://redmine.example"}
        for mode in ("off", "oauth"):
            app = PythonCore(config, "redmine.example", time_entry_mode="oauth+api-key", time_entry_write_mode=mode)
            with self.subTest(mode=mode), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    for path in ("/time_entries/1/edit", "/time_entries/new", "/projects/demo/time_entries/new",
                                 "/issues/1/time_entries/new", "/time_entries/context_menu?ids[]=1",
                                 "/time_entries/bulk_edit?ids[]=1", "/time_entries/destroy?ids[]=1"):
                        self.assertEqual((await client.get(path, headers=key)).status_code, 403)
                    for path in ("/time_entries", "/projects/demo/time_entries", "/issues/1/time_entries",
                                 "/time_entries/bulk_update", "/time_entries/destroy"):
                        self.assertEqual((await client.post(path, headers=key, data={"ids[]": "1"})).status_code, 403)
                    self.assertEqual((await client.post("/time_entries/report", headers=key)).status_code, 405)
                    self.assertEqual((await client.get("/issues/1/time_entries", headers=key)).status_code, 405)
                connect.assert_not_called()

    async def test_server_query_editor_requires_reader_writer_and_domain_modes(self):
        config = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader")
        with self.assertRaisesRegex(ValueError, "dedicated writer"):
            PythonCore(config, "redmine.example", query_write_mode="oauth")
        key = {"X-Redmine-API-Key": "key"}
        for mode in ("off", "oauth"):
            for option in ("issue_mode", "query_mode", "query_write_mode"):
                modes = dict(issue_mode="oauth+api-key", query_mode="oauth+api-key", query_write_mode="oauth+api-key")
                modes[option] = mode
                app = PythonCore(replace(config, writer="writer"), "redmine.example", **modes)
                with self.subTest(option=option, mode=mode), patch.object(server, "_open") as connect:
                    transport = httpx.ASGITransport(app=app)
                    async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                        for method, path in (("GET", "/queries/new"), ("GET", "/queries/1/edit"),
                                             ("POST", "/projects/demo/queries"), ("PATCH", "/queries/1"),
                                             ("DELETE", "/queries/1")):
                            result = await client.request(method, path, headers=key,
                                                          data=None if method == "GET" else {"revision": "old"})
                            self.assertEqual(result.status_code, 404 if mode == "off" else 403)
                    connect.assert_not_called()

    async def test_server_schedules_keep_read_relation_and_preference_modes_separate(self):
        config = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader")
        key = {"X-Redmine-API-Key": "key"}
        for name in ("relation_write_mode", "preference_write_mode"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "dedicated writer"):
                PythonCore(config, "redmine.example", **{name: "oauth"})
        for read, edit in (("off", "oauth"), ("oauth", "off"), ("oauth", "oauth")):
            app = PythonCore(replace(config, writer="writer"), "redmine.example",
                             issue_mode=read, relation_write_mode=edit, preference_write_mode=edit)
            with self.subTest(read=read, edit=edit), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    for path in ("/issues/gantt", "/issues/gantt.pdf", "/projects/demo/issues/calendar"):
                        self.assertEqual((await client.get(path)).status_code, 404 if read == "off" else 401)
                        self.assertEqual((await client.head(path, headers=key)).status_code, 404 if read == "off" else 403)
                    for verb, path in (("POST", "/issues/2/relations.json"), ("DELETE", "/relations/2.xml")):
                        result = await client.request(verb, path, headers=key, json={} if verb == "POST" else None)
                        self.assertEqual(result.status_code, 405 if edit == "off" else 403)
                    result = await client.post("/issues/gantt/preferences", headers=key, data={"view": "x"})
                    self.assertEqual(result.status_code, 404 if "off" in (read, edit) else 403)
                    menu = await client.get("/issues/context_menu", headers=key)
                    self.assertEqual(menu.status_code, 404 if read == "off" else 403)
                connect.assert_not_called()

    async def test_server_release_writes_need_their_own_modes_and_writer(self):
        config = server.ServerDatabase("mysql", Path("/private/db.sock"), "redmine", "reader")
        key = {"X-Redmine-API-Key": "key"}
        for name in ("category", "version", "roadmap"):
            modes = {name + "_write_mode": "oauth"}
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "dedicated writer"):
                PythonCore(config, "redmine.example", **modes)
            app = PythonCore(replace(config, writer="writer"), "redmine.example",
                             roadmap_mode="oauth+api-key", project_mode="oauth+api-key", **modes)
            with self.subTest(name=name), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    for resource, item in (("category", "issue_categories"), ("version", "versions")):
                        for verb, path in (("POST", f"/projects/demo/{item}.xml"), ("PATCH", f"/{item}/2.json"),
                                           ("DELETE", f"/{item}/2.xml")):
                            result = await client.request(verb, path, headers=key, json={})
                            self.assertEqual(result.status_code, 403 if name == resource else 405)
                    for path in ("/versions/2", "/projects/demo/issue_categories", "/projects/demo/versions/close_completed"):
                        self.assertEqual((await client.post(path, headers=key, data={"x": "y"})).status_code, 403)
                    for tab in ("members", "activities", "boards", "categories&tab=versions"):
                        result = await client.get("/projects/demo/settings?tab=" + tab, headers=key)
                        self.assertEqual(result.status_code, 404)
                connect.assert_not_called()

    async def test_server_administrative_projects_validate_each_mode_before_connecting(self):
        config = server.ServerDatabase("postgresql", Path("/private/db"), "redmine", "reader", "writer")
        key = {"X-Redmine-API-Key": "key"}
        for admin, write in (("off", "oauth+api-key"), ("oauth", "oauth+api-key"),
                             ("oauth+api-key", "off"), ("oauth+api-key", "oauth")):
            app = PythonCore(config, "redmine.example", project_admin_mode=admin, project_write_mode=write)
            with self.subTest(admin=admin, write=write), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    missing = 404 if admin == "off" else 401
                    denied = 404 if admin == "off" else 403
                    for path in ("/admin/projects", "/projects/demo/copy"):
                        self.assertEqual((await client.get(path)).status_code, missing, path)
                    for action in ("copy", "close", "reopen", "archive", "unarchive"):
                        path = "/projects/demo/" + action
                        post = await client.post(path, headers=key, data={"revision": "old"})
                        self.assertEqual(post.status_code, denied, path)
                        result = await client.delete(path, headers=key)
                        self.assertEqual(result.status_code, 404 if admin == "off" else 405)
                    self.assertEqual((await client.head("/projects/demo/copy", headers=key)).status_code, denied)
                    self.assertEqual((await client.get("/projects/demo/copy/all", headers=key)).status_code, 404)
                connect.assert_not_called()

    async def test_server_project_settings_require_read_and_write_credentials(self):
        config = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader", "writer")
        key = {"X-Redmine-API-Key": "key"}
        path = "/projects/demo"
        for mode in ("off", "oauth", "oauth+api-key"):
            app = PythonCore(config, "redmine.example", project_mode=mode, project_write_mode="oauth",
                             membership_mode="oauth+api-key", overview_mode="oauth+api-key",
                             project_delete_mode="oauth+api-key")
            with self.subTest(mode=mode), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    for suffix in ("/edit", "/settings", "/settings/info", "/settings/issues",
                                   "/settings?tab=info", "/settings?tab=%69ssues"):
                        self.assertEqual((await client.get(path + suffix)).status_code, 404 if mode == "off" else 401)
                        if mode == "oauth":
                            self.assertEqual((await client.head(path + suffix, headers=key)).status_code, 403)
                    for verb in ("POST", "PUT", "PATCH"):
                        result = await client.request(verb, path, headers=key, data={"tab": "info"})
                        self.assertEqual(result.status_code, 404 if mode == "off" else 403)
                    for verb in ("GET", "HEAD", "DELETE"):
                        self.assertEqual((await client.request(verb, path, headers=key)).status_code, 404)
                    result = await client.patch(path + "/settings/info", headers=key, data={"tab": "info"})
                    self.assertEqual(result.status_code, 404 if mode == "off" else 405)
                connect.assert_not_called()

    async def test_server_field_modes_check_editor_credentials_and_activity_tab(self):
        config = server.ServerDatabase("postgresql", Path("/private/db"), "redmine", "reader")
        with self.assertRaisesRegex(ValueError, "dedicated writer"):
            PythonCore(config, "redmine.example", field_admin_write_mode="oauth")
        key = {"X-Redmine-API-Key": "key"}
        settings = "/projects/demo/settings"
        for mode in ("off", "oauth", "oauth+api-key"):
            app = PythonCore(replace(config, writer="writer"), "redmine.example",
                             project_mode="oauth+api-key", membership_mode="oauth+api-key",
                             field_admin_mode=mode, field_admin_write_mode="oauth")
            with self.subTest(mode=mode), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    for path in ("/custom_fields", "/custom_fields/1/enumerations", "/enumerations",
                                 settings + "?tab=activities", settings + "?tab=%61ctivities", settings + "/activities"):
                        self.assertEqual((await client.get(path)).status_code, 404 if mode == "off" else 401, path)
                        if mode == "oauth":
                            self.assertEqual((await client.head(path, headers=key)).status_code, 403, path)
                    for path in ("/custom_fields/1/edit", "/enumerations/new?type=DocumentCategory"):
                        self.assertEqual((await client.get(path, headers=key)).status_code, 404 if mode == "off" else 403)
                    for path in ("/custom_fields", "/enumerations", "/projects/demo/enumerations",
                                 "/custom_fields/1/enumerations/2"):
                        result = await client.post(path, headers=key, data={"revision": "test"})
                        self.assertEqual(result.status_code, 404 if mode == "off" else 403, path)
                    for query in ("?tab=activities&tab=members", "?tab=activities&tab=activities"):
                        self.assertEqual((await client.get(settings + query, headers=key)).status_code, 404)
                    result = await client.delete(settings + "/activities", headers=key)
                    self.assertEqual(result.status_code, 404 if mode == "off" else 405)
                connect.assert_not_called()

    async def test_server_group_and_member_forms_check_the_route_and_credential(self):
        config = server.ServerDatabase("mysql", Path("/private/db.sock"), "redmine", "reader", "writer")
        key = {"X-Redmine-API-Key": "key"}
        settings = "/projects/demo/settings"
        for mode in ("off", "oauth", "oauth+api-key"):
            app = PythonCore(config, "redmine.example", group_mode=mode, membership_mode=mode,
                             project_mode="oauth+api-key", field_admin_mode="oauth+api-key",
                             roadmap_mode="oauth+api-key", forum_mode="oauth+api-key",
                             group_write_mode="oauth", membership_write_mode="oauth")
            with self.subTest(mode=mode), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    for suffix in ("?tab=issues&tab=info", "?tab=members&tab=members", "?tab=activities&tab=info",
                                   "?tab=boards&tab=members", "?tab=versions&tab=members"):
                        result = await client.get(settings + suffix, headers=key)
                        self.assertEqual(result.status_code, 404, suffix)
                    for suffix in ("?tab=versions", "?tab=categories", "?tab=activities",
                                   "/versions", "/categories", "/activities"):
                        self.assertEqual((await client.get(settings + suffix)).status_code, 401)
                    for path in ("/groups", "/groups/new", settings + "?tab=members", settings + "/members",
                                 "/projects/demo/memberships.csv", "/memberships/1/edit"):
                        self.assertEqual((await client.get(path)).status_code, 404 if mode == "off" else 401, path)
                    for path in ("/groups/new", "/groups/1/users/new", "/groups/2/memberships/new",
                                 "/projects/demo/memberships/new", "/memberships/1/edit"):
                        result = await client.get(path, headers=key)
                        self.assertEqual(result.status_code, 404 if mode == "off" else 403, path)
                    if mode != "off":
                        for path in ("/groups", "/projects/demo/memberships"):
                            result = await client.post(path, headers={"Authorization": "Bearer token"}, data={"x": "y"})
                            self.assertEqual(result.status_code, 403, path)
                connect.assert_not_called()

    async def test_user_directory_checks_each_mode_before_opening_a_server(self):
        config = server.ServerDatabase("mysql", Path("/private/db.sock"), "redmine", "reader", "writer")
        key = {"X-Redmine-API-Key": "key"}
        for mode in ("off", "oauth", "oauth+api-key"):
            app = PythonCore(config, "redmine.example", user_index_mode=mode, user_write_mode="oauth",
                             membership_mode="oauth")
            with self.subTest(mode=mode), patch.object(server, "_open") as connect:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                    for path in ("/groups", "/users/imports/new"):
                        self.assertEqual((await client.get(path, headers=key)).status_code, 404)
                    for path in ("/users", "/users.csv", "/users/new"):
                        self.assertEqual((await client.get(path)).status_code, 404 if mode == "off" else 401)
                    for path in ("/users/new", "/users/2/edit", "/users/2/edit?tab=memberships"):
                        self.assertEqual((await client.get(path, headers=key)).status_code, 404 if mode == "off" else 403)
                    if mode != "off":
                        for path in ("/users", "/users/bulk_lock", "/users/bulk_destroy", "/users/2/memberships"):
                            result = await client.post(path, headers=key, data={"ids[]": "2"})
                            self.assertEqual(result.status_code, 403)
                        result = await client.post("/users", headers={"Authorization": "Bearer token"}, data={"x": "y"})
                        self.assertEqual(result.status_code, 403)
                connect.assert_not_called()

    async def test_user_write_and_delete_modes_are_independent(self):
        config = server.ServerDatabase("mysql", Path("/private/db.sock"), "redmine", "reader", "writer")
        for write, delete in (("oauth", "off"), ("off", "oauth")):
            app = PythonCore(config, "redmine.example", user_write_mode=write, user_delete_mode=delete)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://redmine.example") as client:
                for verb, path, mode in (("POST", "/users.json", write), ("PATCH", "/users/current.xml", write),
                                         ("DELETE", "/users/2.json?lock=1", delete), ("DELETE", "/users/2.xml", delete)):
                    with self.subTest(write=write, path=path), patch.object(server, "_open") as connect:
                        body = b"{}" if verb != "DELETE" else b""
                        response = await client.request(verb, path, content=body, headers={"X-Redmine-API-Key": "key"})
                        self.assertEqual(response.status_code, 405 if mode == "off" else 403)
                        connect.assert_not_called()

    async def test_project_delete_requires_both_modes_for_the_same_credential(self):
        config = server.ServerDatabase("mysql", Path("/private/db.sock"), "redmine", "reader", "writer")
        for write, delete, status in (("off", "oauth", 405), ("oauth", "off", 405),
                                      ("oauth+api-key", "oauth", 403), ("oauth", "oauth+api-key", 403)):
            app = PythonCore(config, "redmine.example", project_write_mode=write, project_delete_mode=delete)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://redmine.example") as client:
                with patch.object(server, "_open") as connect:
                    response = await client.delete("/projects/1.json", headers={"X-Redmine-API-Key": "key"})
                    self.assertEqual(response.status_code, status)
                    connect.assert_not_called()

    async def test_browser_server_checks_credentials_and_transport_before_database_access(self):
        config = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader", "writer")
        app = PythonCore(config, "redmine.example", browser_mode="local", browser_dashboard_mode="read",
                         account_mode="oauth+api-key", account_write_mode="api-key", account_email_mode="api-key",
                         issue_mode="oauth+api-key")
        transport = httpx.ASGITransport(app=app)
        with patch.object(server, "_open") as connect:
            async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                for path in ("/", "/login", "/my/account", "/my/password", "/logout", "/my/page",
                             "/users/1/email_addresses", "/robots.txt"):
                    self.assertEqual((await client.get("http://redmine.example" + path)).status_code, 403, path)
                    mixed = {"X-Redmine-API-Key": "key", "Cookie": "foreign=1"}
                    expected = 404 if path == "/my/page" else 403
                    self.assertEqual((await client.get(path, headers=mixed)).status_code, expected, path)
                for path in ("/login", "/my/account", "/my/page", "/issues.json", "/my/account.json"):
                    self.assertEqual((await client.get(path, headers={"Cookie": "foreign=1"})).status_code, 403)
                self.assertEqual((await client.post("/my/page", data={"id": "1"})).status_code, 405)
                self.assertEqual((await client.post("/login", data={"id": "1"})).status_code, 403)
            connect.assert_not_called()

    async def test_server_search_and_git_modes_check_credentials_before_connecting(self):
        config = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader")
        enabled = replace(config, writer="writer")
        mirror = {"registry": Path("/private/registry"), "mirror_root": Path("/private/mirrors")}
        local = {"browser_mode": "local", "browser_project_mode": "read", "browser_search_mode": "read"}
        basic = PythonCore(enabled, "redmine.example", **local)
        browser = PythonCore(enabled, "redmine.example", **local, **mirror,
                             browser_issue_mode="read", browser_repository_mode="read+links")
        api = PythonCore(config, "redmine.example", **mirror, repository_mode="oauth")
        repo = "/projects/demo/repository"
        link = repo + "/1/revisions/" + "a" * 40 + "/issues"
        key = {"X-Redmine-API-Key": "key"}
        with patch.object(server, "_open") as connect:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=basic), base_url="https://redmine.example") as client:
                for path in (repo, "/issues/auto_complete.json", "/wiki_pages/auto_complete"):
                    self.assertEqual((await client.get(path)).status_code, 404, path)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=browser), base_url="https://redmine.example") as client:
                for path in ("/search", "/projects/demo/search", "/issues/auto_complete.json", repo):
                    self.assertEqual((await client.get("http://redmine.example" + path)).status_code, 403, path)
                    self.assertEqual((await client.get(path, headers=key)).status_code, 404, path)
                    self.assertEqual((await client.post(path)).status_code, 405, path)
                self.assertEqual((await client.get(link)).status_code, 405)
                self.assertEqual((await client.post(link + ".json")).status_code, 404)
                self.assertEqual((await client.delete(link + "/1")).status_code, 405)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="https://redmine.example") as client:
                self.assertEqual((await client.get(repo)).status_code, 401)
                self.assertEqual((await client.get(repo, headers=key)).status_code, 403)
                self.assertEqual((await client.get(repo, headers={**key, "Cookie": "foreign=1"})).status_code, 403)
                self.assertEqual((await client.post(link + ".json", headers=key)).status_code, 404)
                self.assertEqual((await client.get("/search")).status_code, 404)
            connect.assert_not_called()

    async def test_server_content_modes_separate_header_and_browser_routes(self):
        config = server.ServerDatabase("postgresql", Path("/private/db"), "redmine", "reader", "writer")
        local = PythonCore(config, "redmine.example", browser_mode="local", browser_project_mode="read",
                           browser_news_mode="edit", browser_document_mode="edit", browser_forum_mode="edit")
        api = PythonCore(config, "redmine.example", news_mode="oauth", forum_mode="oauth", document_mode="oauth")
        key = {"X-Redmine-API-Key": "unused"}
        paths = ("/news/1", "/projects/demo/news", "/documents/1", "/projects/demo/documents",
                 "/projects/demo/boards", "/projects/demo/settings?tab=boards", "/boards/1/topics/1")
        with patch.object(server, "_open") as connect:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=local), base_url="https://redmine.example") as client:
                for path in paths:
                    self.assertEqual((await client.get("http://redmine.example" + path)).status_code, 403, path)
                    self.assertEqual((await client.get(path, headers=key)).status_code, 404, path)
                    self.assertEqual((await client.delete(path)).status_code, 405, path)
                for path in ("/news/1/comments", "/documents/1/add_attachment"):
                    self.assertEqual((await client.post(path, data={"x": "1"})).status_code, 404)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="https://redmine.example") as client:
                for path in paths:
                    self.assertEqual((await client.get(path)).status_code, 401, path)
                    self.assertEqual((await client.get(path, headers=key)).status_code, 403, path)
                for path in ("/news/1.json", "/documents/1.xml"):
                    self.assertEqual((await client.delete(path, headers=key)).status_code, 405)
            connect.assert_not_called()

    async def test_server_wiki_methods_and_authentication_are_separate(self):
        config = server.ServerDatabase("postgresql", Path("/private/db"), "redmine", "reader", "writer")
        local = PythonCore(config, "redmine.example", browser_mode="local", browser_project_mode="read",
                           browser_wiki_mode="edit+files", browser_wiki_admin_mode="manage", files=Path("/private/files"))
        api = PythonCore(config, "redmine.example", wiki_mode="oauth")
        path = "/projects/demo/wiki/Start"
        key = {"X-Redmine-API-Key": "unused"}
        with patch.object(server, "_open") as connect:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=local), base_url="https://redmine.example") as client:
                for suffix in ("", "/history", "/1/annotate", "/edit", "/protect", "/rename", "/1/delete"):
                    url = path + suffix
                    self.assertEqual((await client.get("http://redmine.example" + url)).status_code, 403, url)
                    self.assertEqual((await client.get(url, headers=key)).status_code, 404, url)
                    self.assertEqual((await client.delete(url)).status_code, 405, url)
                for suffix in ("/uploads", "/preview"):
                    self.assertEqual((await client.get(path + suffix)).status_code, 405)
                self.assertEqual((await client.get(path + "/edit.json")).status_code, 404)
                self.assertEqual((await client.delete(path + "/1.json")).status_code, 405)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="https://redmine.example") as client:
                for suffix in ("", "/history.json", "/2/diff", ".html"):
                    url = path + suffix
                    self.assertEqual((await client.get(url)).status_code, 401, url)
                    self.assertEqual((await client.get(url, headers=key)).status_code, 403, url)
                self.assertEqual((await client.put(path + ".json", headers=key)).status_code, 405)
                self.assertEqual((await client.post(path + "/protect", headers=key)).status_code, 404)
            connect.assert_not_called()

    async def test_server_file_pages_separate_browser_and_header_credentials(self):
        config = server.ServerDatabase("mysql", Path("/private/mysql.sock"), "redmine", "reader", "writer")
        local = PythonCore(config, "redmine.example", files=Path("/private/files"), browser_mode="local",
                           browser_project_mode="read", browser_project_file_mode="edit")
        api = PythonCore(config, "redmine.example", file_mode="oauth")
        path = "/projects/demo/files"
        key = {"X-Redmine-API-Key": "unused"}
        with patch.object(server, "_open") as connect:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=local), base_url="https://redmine.example") as client:
                for url in (path, path + "/new"):
                    self.assertEqual((await client.get("http://redmine.example" + url)).status_code, 403)
                    self.assertEqual((await client.get(url, headers=key)).status_code, 404)
                    self.assertEqual((await client.delete(url)).status_code, 405)
                self.assertEqual((await client.post(path + "/new")).status_code, 405)
                self.assertEqual((await client.get(path + "/1/delete")).status_code, 405)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="https://redmine.example") as client:
                self.assertEqual((await client.get(path)).status_code, 401)
                self.assertEqual((await client.get(path, headers=key)).status_code, 403)
                mixed = {"Cookie": "foreign=1", "Authorization": "Bearer unused"}
                self.assertEqual((await client.get(path, headers=mixed)).status_code, 403)
            connect.assert_not_called()

    async def test_browser_projects_check_routes_and_credentials_before_connecting(self):
        config = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader", "writer")
        basic = PythonCore(config, "redmine.example", browser_mode="local", browser_project_mode="read")
        full = PythonCore(config, "redmine.example", browser_mode="local", browser_project_mode="read+preferences+create",
                          browser_project_settings_mode="edit", browser_membership_mode="edit", browser_roadmap_mode="edit",
                          browser_project_admin_mode="edit")
        with patch.object(server, "_open") as connect:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=basic), base_url="https://redmine.example") as client:
                for path in ("/admin/projects", "/projects/demo/copy", "/projects/demo/close",
                             "/projects/autocomplete", "/projects/1/settings", "/projects/demo/settings/members",
                             "/projects/demo/roadmap", "/projects/demo/files", "/projects/demo/wiki"):
                    self.assertEqual((await client.get(path)).status_code, 404, path)
                self.assertEqual((await client.delete("/projects/demo/bookmark")).status_code, 405)
                self.assertEqual((await client.post("/projects.csv")).status_code, 405)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=full), base_url="https://redmine.example") as client:
                for path in ("/admin/projects", "/projects/demo/copy", "/projects", "/projects/new",
                             "/projects/demo", "/projects/demo/activity", "/activity.atom",
                             "/projects/demo/settings?tab=info", "/projects/demo/settings?tab=members",
                             "/projects/demo/roadmap", "/versions/1", "/projects/demo/settings/categories"):
                    self.assertEqual((await client.get("http://redmine.example" + path)).status_code, 403, path)
                    self.assertEqual((await client.get(path, headers={"Cookie": "foreign=1"})).status_code, 403, path)
                    headers = {"Cookie": "foreign=1", "X-Redmine-API-Key": "key"}
                    self.assertIn((await client.get(path, headers=headers)).status_code, (403, 404), path)
                self.assertEqual((await client.patch("/projects/demo")).status_code, 405)
                self.assertEqual((await client.delete("/memberships/1")).status_code, 405)
            connect.assert_not_called()

    async def test_browser_issue_modes_restrict_route_and_credential_access_before_connecting(self):
        config = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader", "writer")
        read = PythonCore(config, "redmine.example", browser_mode="local", browser_issue_mode="read")
        edit = PythonCore(config, "redmine.example", browser_mode="local", browser_issue_mode="read+schedule",
                          browser_issue_write_mode="create+update", browser_issue_actions="menu+watch+delete",
                          browser_watcher_mode="edit", browser_journal_mode="edit", browser_reaction_mode="edit",
                          browser_relation_mode="edit", browser_agile_mode="edit", issue_mode="oauth+api-key")
        optional = ("/issues/1/edit", "/projects/1/issues/new", "/issues/bulk_edit", "/issues/bulk_delete",
                    "/issues/1/watchers", "/issues/1/relations", "/issues/1/reaction", "/journals/1/edit",
                    "/issues/1/quoted", "/projects/1/issues/board", "/issues/gantt")
        with patch.object(server, "_open") as connect:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=read), base_url="https://redmine.example") as client:
                for path in optional:
                    self.assertEqual((await client.get(path)).status_code, 404, path)
                self.assertEqual((await client.post("/issues/1")).status_code, 405)
                self.assertEqual((await client.post("/projects/1/issues")).status_code, 405)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=edit), base_url="https://redmine.example") as client:
                for path in (*optional, "/issues/1", "/issues", "/journals/1/diff"):
                    self.assertEqual((await client.get("http://redmine.example" + path)).status_code, 403, path)
                    self.assertEqual((await client.get(path, headers={"Cookie": "foreign=1"})).status_code, 403, path)
                for path in ("/issues/1", "/issues", "/issues/gantt", "/projects/1/issues/board"):
                    headers = {"X-Redmine-API-Key": "key", "Cookie": "foreign=1"}
                    self.assertEqual((await client.get(path, headers=headers)).status_code, 403, path)
                self.assertEqual((await client.patch("/issues/bulk_update")).status_code, 405)
                self.assertEqual((await client.post("/issues/1/edit/uploads")).status_code, 404)
            connect.assert_not_called()

    async def test_time_session_transport_and_method_limits_apply_before_connecting(self):
        config = server.ServerDatabase("postgresql", Path("/private/db.sock"), "redmine", "reader", "writer")
        app = PythonCore(config, "redmine.example", browser_mode="local", browser_time_mode="read",
                         time_entry_mode="oauth+api-key", time_entry_write_mode="oauth+api-key")
        transport = httpx.ASGITransport(app=app)
        with patch.object(server, "_open") as connect:
            async with httpx.AsyncClient(transport=transport, base_url="https://redmine.example") as client:
                for path in ("/time_entries", "/time_entries/report", "/projects/demo/time_entries",
                             "/time_entries/1/edit", "/issues/1/time_entries/new"):
                    self.assertEqual((await client.get("http://redmine.example" + path)).status_code, 403, path)
                    mixed = {"X-Redmine-API-Key": "key", "Cookie": "foreign=1"}
                    self.assertEqual((await client.get(path, headers=mixed)).status_code, 403, path)
                for path in ("/time_entries", "/time_entries/bulk_update", "/time_entries/destroy"):
                    self.assertEqual((await client.post(path, data={"id": "1"})).status_code, 405, path)
                self.assertEqual((await client.delete("/time_entries/destroy")).status_code, 405)
            connect.assert_not_called()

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
