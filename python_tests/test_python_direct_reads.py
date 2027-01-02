# SPDX-License-Identifier: GPL-2.0-or-later
"""First-request delivery uses one authorized SQLite WAL snapshot per request."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import python_direct_reads as direct  # noqa: E402
from python_issue_status_supervisor import _database_reader  # noqa: E402


class ReferenceRequestTests(unittest.TestCase):
    host = b"redmine.test"
    tag = b'W/"' + b"1" * 32 + b'"'

    def match(self, target=b"/issue_statuses.json", *, method="GET", path=None, body=b"", more=False,
              extra=()):
        return direct.DirectReads.classify(
            method, target, target.partition(b'?')[0].decode() if path is None else path, body, more,
            [(b"host", self.host), *extra], self.host,
        )

    def test_all_counters_and_client_profiles(self):
        routes = {
            "issue_statuses": ("issue_status", "issue_status_xml"),
            "trackers": ("trackers", "tracker_xml"),
            "roles": ("roles_json", "roles_xml"),
            "issues": ("issue_index", "issue_index_xml"),
            "projects/private-child/issues": ("project_issue_index", "project_issue_index_xml"),
            "issues/1": ("issue_detail", "issue_detail_xml"),
            "issues/2/relations": ("issue_relations", "issue_relations_index_xml"),
            "relations/2": ("issue_relation_detail", "issue_relation_detail_xml"),
            "time_entries": ("time_entry_index", "time_entry_index_xml"),
            "projects/1/time_entries": ("project_time_entry_index", "project_time_entry_index_xml"),
            "time_entries/2": ("time_entry_detail", "time_entry_detail_xml"),
            "projects/1/versions": ("versions", "project_versions_index_xml"),
            "versions/3": ("version_detail", "version_detail_xml"),
            "projects/example/issue_categories": ("issue_categories", "issue_categories_index_xml"),
            "issue_categories/4": ("issue_category_detail", "issue_category_detail_xml"),
            "projects/1/wiki/index": ("wiki_index", "wiki_index_xml"),
            "projects/1/wiki": ("wiki_start", "wiki_start_xml"),
            "projects/example/wiki/Intro": ("wiki_detail", "wiki_detail_xml"),
            "projects/example/wiki/Guide/3": ("wiki_revision", "wiki_revision_xml"),
            "queries": ("queries_index", "queries_xml"),
            "projects": ("projects_index", "projects_xml"),
            "projects/1/memberships": ("memberships_index", "memberships_index_xml"),
            "memberships/3": ("membership_detail", "membership_detail_xml"),
            "projects/1": ("project", "project_detail_xml"),
            "projects/private-child": ("project", "project_detail_xml"),
            "roles/1": ("role_detail_json", "role_detail_xml"),
        }
        for name in ("time_entry_activities", "issue_priorities", "document_categories"):
            routes["enumerations/" + name] = (name, name + "_xml")
        for route, counters in routes.items():
            for fmt, counter in zip(("json", "xml"), counters, strict=True):
                target = f"/{route}.{fmt}".encode()
                for method in ("HEAD", "GET"):
                    for extra in (
                        (), ((b"accept", b"application/" + fmt.encode()),),
                        ((b"user-agent", b"curl/8"), (b"accept", b"*/*")),
                        ((b"accept-encoding", b"gzip, deflate, br, zstd"), (b"connection", b"Keep-Alive")),
                        ((b"if-none-match", self.tag), (b"cache-control", b"no-cache")),
                    ):
                        self.assertEqual(self.match(target, method=method, extra=extra).counter, counter)

    def test_one_canonical_key_without_ambient_credentials(self):
        header = b"x-redmine-api-key", secrets.token_hex(20).encode()
        profile = self.match(b"/projects.xml", extra=(header,))
        self.assertEqual(profile.api_key, header[1])
        self.assertNotIn(header[1].decode(), repr(profile))
        for extra in (header, (b"cookie", b"session=x"), (b"authorization", b"Basic dGVzdA=="),
                      (b"x-redmine-switch-user", b"admin")):
            self.assertIsNone(self.match(b"/projects.xml", extra=(header, extra)))
        for key in (b"0", b"01", b"9223372036854775808", b"new", b"autocomplete", b"bulk_destroy",
                    b"UPPER", b"a/b", b"a%20b"):
            self.assertIsNone(self.match(b"/projects/" + key + b".json"))
        self.assertIsNone(self.match(b"/projects.json?key=other", extra=(header,)))

    def test_resource_metadata_and_wiki_revisions(self):
        no_meta = ((b"x-redmine-nometa", b"1"),)
        for target in (b"/projects/1/versions.xml", b"/projects/example/issue_categories.json"):
            self.assertTrue(self.match(target).selection.show_count)
            self.assertFalse(self.match(target + b"?nometa=1").selection.show_count)
            self.assertFalse(self.match(target, extra=no_meta).selection.show_count)
        for path in (b"/versions/1.json", b"/issue_categories/2.xml", b"/projects/1/wiki/index.json",
                     b"/projects/1/wiki.json", b"/projects/1/wiki/Guide/2.xml"):
            self.assertIsNone(self.match(path, extra=no_meta))
            self.assertIsNone(self.match(path + b"?nometa=1"))
        revision = self.match(b"/projects/1/wiki.json?version=2&include=attachments")
        self.assertEqual("wiki_revision", revision.counter)
        self.assertTrue(revision.selection.attachments)
        self.assertEqual("2", revision.selection.version)
        for target in (b"/versions/01.xml", b"/versions/9223372036854775808.json", b"/issue_categories/0.xml",
                       b"/projects/01/versions.json", b"/projects/ONE/wiki.xml", b"/projects/1/wiki/new.xml",
                       b"/projects/1/wiki/date_index.json", b"/projects/1/wiki/export.xml",
                       b"/projects/1/wiki/Guide/0.json", b"/projects/1/wiki/Guide/2.json?version=1",
                       b"/projects/1/wiki.xml?version=01", b"/projects/1/wiki.xml?version=1&version=2",
                       b"/projects/1/wiki.json?include=authors", b"/projects/1/versions.json?limit=1"):
            with self.subTest(target=target):
                self.assertIsNone(self.match(target))

    def test_only_canonical_encoded_wiki_titles_match_the_decoded_request(self):
        target = b"/projects/1/wiki/%E8%A8%AD%E8%A8%88%20A.xml"
        path = "/projects/1/wiki/設計 A.xml"
        self.assertEqual("wiki_detail_xml", self.match(target, path=path).counter)
        self.assertIsNone(self.match(target))
        self.assertIsNone(self.match(target, path=path.replace("A", "B")))
        for encoded, decoded in (("%41", "A"), ("A%2FB", "A/B"), ("%252F", "%2F"), ("%3F", "?"),
                                 ("%5C", "\\"), ("%00", "\x00"), ("%23", "#"), ("%69ndex", "index")):
            with self.subTest(encoded=encoded):
                self.assertIsNone(self.match(f"/projects/1/wiki/{encoded}.json".encode(),
                                             path=f"/projects/1/wiki/{decoded}.json"))

    def test_time_and_saved_query_profiles(self):
        request = self.match(b"/projects/ecookbook/time_entries.xml?user_id=me&limit=5&page=2")
        self.assertEqual("ecookbook", request.selection.route["key"])
        self.assertEqual("me", request.selection.params["user_id"])
        self.assertEqual((5, 5), (request.selection.limit, request.selection.offset))
        for sort in (b"", b"+", b"%20"):
            saved = self.match(b"/time_entries.json?query_id=10&sort=" + sort)
            self.assertEqual({"query_id": "10"}, saved.selection.params)
        catalog = self.match(b"/queries.json?type=time_entry_queries&limit=1")
        self.assertEqual("TimeEntryQuery", catalog.selection.params["type"])
        for path in (b"/time_entries/1.json?offset=1", b"/time_entries/0.xml", b"/time_entries/01.xml",
                     b"/time_entries/9223372036854775808.json", b"/time_entries.json?user_id=2&query_id=1",
                     b"/time_entries.json?user_id=2&user_id=3", b"/projects/1/time_entries.xml?project_id=2",
                     b"/projects/01/time_entries.xml", b"/time_entries.xml?comments=%0A", b"/queries.xml?type=Query",
                     b"/queries.xml?type=Project", b"/queries.json?key=value", b"/queries.json?limit=2&limit=1",
                     b"/queries.json?type=TimeEntryQuery%00", b"/queries.json?limit=bad"):
            with self.subTest(path=path):
                self.assertIsNone(self.match(path))
        self.assertIsNone(self.match(b"/time_entries/1.xml", extra=((b"x-redmine-nometa", b"1"),)))

    def test_queries_bind_to_the_path_and_list_options(self):
        request = self.match(b"/projects.json?limit=2&page=3&status=1%7C5&include=enabled_modules,trackers",
                             extra=((b"x-redmine-nometa", b"1"), (b"accept-language", b"ja")))
        self.assertEqual(request.path, b"/projects.json")
        self.assertEqual(request.language, b"ja")
        self.assertEqual(request.selection.offset, 4)
        self.assertEqual(request.selection.statuses, (1, 5))
        self.assertTrue(request.selection.nometa)
        self.assertEqual(request.selection.include, {"trackers", "enabled_modules"})
        member = self.match(b"/projects/ecookbook/memberships.xml?limit=500&offset=8&page=9&nometa=1")
        self.assertEqual(member.selection.limit, 100)
        self.assertEqual(member.selection.offset, 8)
        self.assertTrue(member.selection.nometa)
        self.assertIsNone(self.match(b"/projects.json?limit=1", path="/projects.xml"))
        self.assertIsNone(self.match(b"/projects.json?limit=1", extra=((b"accept", b"application/xml"),)))
        self.assertNotIn("sensitive", repr(self.match(b"/projects.json?name=sensitive")))

    def test_issue_selection_preserves_scope_and_metadata(self):
        path = b"/projects/example/issues.xml?limit=2&page=3&status_id=*&include=attachments,relations"
        profile = self.match(path, extra=((b"x-redmine-nometa", b"1"),))
        query = profile.selection
        self.assertEqual(profile.origin, "https://redmine.test")
        self.assertEqual(query.route["key"], "example")
        self.assertEqual(query.route["format"], "xml")
        self.assertEqual(query.requested, {"attachments", "relations"})
        self.assertTrue(query.nometa)
        self.assertEqual((query.offset, query.limit), (4, 2))
        self.assertEqual(query.params["status_id"], "*")
        selection = self.match(b"/issues.json?f[]=status_id&op[status_id]=%3D&v[status_id][]=1&v[status_id][]=2")
        self.assertEqual(selection.selection.explicit["status_id"], ("=", ["1", "2"]))
        for path in (b"/issues/0.json", b"/issues/01.json", b"/projects/00/issues.xml",
                     b"/issues.json?key=other", b"/issues.xml?limit=1&limit=2", b"/issues.xml?include=journals",
                     b"/projects/1/issues.json?project_id=2", b"/issues/1.xml?include=unsupported",
                     b"/issues/1.json?limit=1", b"/issues/0/relations.json", b"/relations/01.xml",
                     b"/relations/2.json?key=other", b"/issues/2/relations.xml?limit=2"):
            self.assertIsNone(self.match(path), path)
        for path in (b"/issues/1.json", b"/relations/2.xml", b"/issues/1/relations.xml"):
            self.assertIsNone(self.match(path, extra=((b"x-redmine-nometa", b"1"),)))

    def test_unsupported_query_shapes_stay_native(self):
        for target in (
            b"/projects.json?", b"/projects.xml?%6Bey=x", b"/projects.json?name=%0D",
            b"/projects.json?limit=1&limit=2", b"/projects.xml?limit=1&%6cimit=3",
            b"/projects.xml?name=%ZZ", b"/projects.json?offset=%FF", b"/projects.xml?include=unknown",
            b"/projects.json?f[]=id&op[id]=%3D&v[id][]=1&status=5", b"/projects/1.json?limit=2",
            b"/projects/1/memberships.xml?include=trackers", b"/memberships/1.json?offset=1",
            b"/projects/01/memberships.xml", b"/memberships/9223372036854775808.json",
            b"/memberships/0.xml", b"/roles.json?limit=2", b"/trackers.xml?nometa=1",
        ):
            self.assertIsNone(self.match(target), target)
        for target in (b"/roles.xml", b"/memberships/1.json", b"/projects/1.xml"):
            self.assertIsNone(self.match(target, extra=((b"x-redmine-nometa", b"1"),)))

    def test_noncanonical_or_unsupported_credentials_stay_native(self):
        for path in (b"/issues.atom", b"/roles/0.xml", b"/roles/01.json", b"/roles/-1.xml",
                     b"/roles/9223372036854775808.json", b"/roles.xml?key=other", b"/%72oles.json"):
            self.assertIsNone(self.match(path))
        for args in (dict(method="POST"), dict(path="/other"), dict(body=b"x"), dict(more=True)):
            self.assertIsNone(self.match(**args))
        for header in (b"cookie", b"authorization", b"proxy-authorization", b"x-redmine-api-key",
                       b"x-redmine-switch-user", b"x-redmine-python-owner", b"x-forwarded-for",
                       b"forwarded", b"range", b"if-range", b"if-match", b"if-modified-since",
                       b"transfer-encoding", b"host", b"origin", b"x-http-method-override"):
            self.assertIsNone(self.match(extra=((header, b"test"),)), header)
        for key, value in (
            (b"accept", b"application/xml"), (b"accept", b"application/json;q=0.0, */*"),
            (b"accept", b"application/json;version=2"), (b"connection", b"keep-alive, cookie"),
            (b"content-length", b"1"), (b"if-none-match", b"*"), (b"if-none-match", self.tag[2:]),
            (b"if-none-match", self.tag + b", " + self.tag), (b"accept-encoding", b"identity;q=0"),
            (b"accept-encoding", b"*;q=0"), (b"accept-encoding", b"gzip,deflate,"),
        ):
            self.assertIsNone(self.match(extra=((key, value),)), (key, value))
        self.assertIsNone(self.match(extra=((b"if-none-match", self.tag),) * 2))

    def test_conditional_get_and_head_retain_only_applicable_headers(self):
        cache = [(b"etag", self.tag), (b"cache-control", b"private")]
        headers = cache + [(b"content-length", b"3"), (b"content-type", b"application/json")]
        for method in ("GET", "HEAD"):
            for tag in (self.tag, self.tag.replace(b"1", b"2")):
                request = self.match(method=method, extra=((b"if-none-match", tag),))
                if tag == self.tag:
                    expected = (304, cache, b"")
                elif method == "HEAD":
                    expected = (200, cache + [(b"content-length", b"0"), headers[-1]], b"")
                else:
                    expected = (200, headers, b"abc")
                self.assertEqual(request.response(headers, b"abc"), expected)


class DirectReadTests(unittest.IsolatedAsyncioTestCase):
    target = b"/issue_statuses.json"

    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(root).resolve() / "test.db"
        self.writer = self.enterContext(closing(sqlite3.connect(self.db)))
        self.writer.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE schema_migrations(version TEXT);
            CREATE TABLE settings(name TEXT, value TEXT);
            CREATE TABLE users(id INTEGER, type TEXT, status INTEGER, admin INTEGER, lastname TEXT);
            CREATE TABLE issue_statuses(id INTEGER, name TEXT, position INTEGER, is_closed INTEGER, description TEXT);
            CREATE TABLE trackers(id INTEGER, name TEXT, position INTEGER, description TEXT, fields_bits INTEGER,
                                  default_status_id INTEGER);
            INSERT INTO trackers VALUES (1,'Bug',1,NULL,0,1);
            CREATE TABLE custom_fields(id INTEGER, name TEXT, position INTEGER, multiple INTEGER,
                                       type TEXT, visible INTEGER);
            CREATE TABLE enumerations(id INTEGER, name TEXT, position INTEGER, is_default INTEGER, active INTEGER,
                                      type TEXT, project_id INTEGER);
            INSERT INTO enumerations VALUES (1,'High',1,1,1,'IssuePriority',NULL);
            CREATE TABLE roles(id INTEGER, name TEXT, builtin INTEGER, position INTEGER, assignable INTEGER,
                               issues_visibility TEXT, time_entries_visibility TEXT, users_visibility TEXT,
                               permissions TEXT);
            INSERT INTO roles VALUES (1,'Developer',0,1,1,'default','own','all','--- :view_issues');
            INSERT INTO roles VALUES (2,'Anonymous',2,2,0,'all','own','all',NULL);
            INSERT INTO settings VALUES ('rest_api_enabled','1'), ('login_required','0');
            INSERT INTO users VALUES (7, 'AnonymousUser', 0, 0, 'Anonymous');
            INSERT INTO issue_statuses VALUES (1, 'Open', 1, 0, NULL);
        """)
        info = self.db.stat()
        self.reader = self.enterContext(_database_reader(self.db, (info.st_dev, info.st_ino)))
        self.delivery = direct.DirectReads(self.db, self.reader)

    async def read(self, target, timeout, *, api_key=None, delivery=None):
        headers = [(b"host", b"redmine.test")]
        if api_key is not None:
            headers.append((b"x-redmine-api-key", api_key))
        service = delivery or self.delivery
        request = service.classify("GET", target, target.partition(b"?")[0].decode(), b"", False,
                                   headers, b"redmine.test")
        return await service.read(request, timeout) if request else None

    async def test_recent_key_requires_current_access_and_never_writes(self):
        key = secrets.token_hex(20)
        self.writer.executescript("""
            CREATE TABLE tokens(id INTEGER, action TEXT, user_id INTEGER, value TEXT, updated_on TEXT);
            ALTER TABLE users ADD COLUMN login TEXT;
            ALTER TABLE users ADD COLUMN firstname TEXT;
            ALTER TABLE users ADD COLUMN auth_source_id INTEGER;
            ALTER TABLE users ADD COLUMN must_change_passwd INTEGER;
            ALTER TABLE users ADD COLUMN twofa_scheme TEXT;
            ALTER TABLE users ADD COLUMN created_on TEXT;
            ALTER TABLE users ADD COLUMN updated_on TEXT;
            ALTER TABLE users ADD COLUMN last_login_on TEXT;
            ALTER TABLE users ADD COLUMN passwd_changed_on TEXT;
            INSERT INTO users(id,type,status,admin,login) VALUES (2,'User',1,0,'member');
        """)
        with self.writer:
            self.writer.execute("INSERT INTO tokens VALUES (1,'api',2,?,NULL)", (key,))
        for timestamp in ("NULL", "datetime('now','-56 seconds')", "datetime('now','+1 day')", "'invalid'"):
            with self.writer:
                self.writer.execute(f"UPDATE tokens SET updated_on={timestamp}")
            self.assertIsNone(await self.read(self.target, 1, api_key=key.encode()))
        with self.writer:
            self.writer.execute("UPDATE tokens SET updated_on=CURRENT_TIMESTAMP")
            self.writer.execute("UPDATE settings SET value='1' WHERE name='login_required'")
        version = self.delivery._version()
        self.assertIsNone(await self.read(self.target, 1))
        self.assertIsNotNone(await self.read(self.target, 1, api_key=key.encode()))
        self.assertEqual(self.delivery._version(), version)
        for change in ("UPDATE users SET status=3 WHERE id=2", "DELETE FROM tokens"):
            with self.writer:
                self.writer.execute("UPDATE users SET status=1 WHERE id=2")
                self.writer.execute("UPDATE settings SET value='0' WHERE name='login_required'")
                self.writer.execute(change)
            self.assertIsNone(await self.read(self.target, 1, api_key=key.encode()))
            self.assertIsNotNone(await self.read(self.target, 1))

    async def test_first_request_and_edits_use_fresh_data(self):
        with patch.object(direct, "_render", wraps=direct._render) as render:
            first, body = await self.read(self.target, 1)
            again, repeated = await self.read(self.target, 1)
            self.assertEqual(render.call_count, 2)
        self.assertEqual(body, b'{"issue_statuses":[{"id":1,"name":"Open","is_closed":false,"description":null}]}')
        self.assertEqual(repeated, body)
        self.assertNotEqual(dict(first)[b"x-request-id"], dict(again)[b"x-request-id"])
        self.assertEqual(dict(first)[b"etag"], b'W/"' + hashlib.sha256(body).hexdigest()[:32].encode() + b'"')
        with self.writer:
            self.writer.execute("UPDATE issue_statuses SET name='Changed'")
        headers, updated = await self.read(self.target, 1)
        self.assertIn(b"Changed", updated)
        self.assertNotEqual(dict(first)[b"etag"], dict(headers)[b"etag"])

    def test_login_policy_rechecked_on_native_success(self):
        self.assertIsNone(self.delivery.login_denial())
        with self.writer:
            self.writer.execute("UPDATE settings SET value='1' WHERE name='login_required'")
        status, headers = self.delivery.login_denial()
        self.assertEqual(status, 401)
        self.assertEqual(dict(headers)[b"www-authenticate"], b'Basic realm="Redmine API"')
        self.assertEqual(dict(headers)[b"content-length"], b"0")
        self.assertEqual(dict(headers)[b"cache-control"], b"no-store")
        with self.writer:
            self.writer.execute("UPDATE settings SET value='0' WHERE name='rest_api_enabled'")
        status, headers = self.delivery.login_denial()
        self.assertEqual(status, 403)
        self.assertNotIn(b"www-authenticate", dict(headers))
        with self.writer:
            self.writer.execute("INSERT INTO settings VALUES ('login_required','0')")
        with self.assertRaises(OSError):
            self.delivery.login_denial()
        self.reader.close()
        with self.assertRaises(OSError):
            self.delivery.login_denial()

    async def test_commit_during_snapshot_discards_bytes(self):
        render = direct._render

        def racing_render(database, request):
            body = render(database, request)
            with closing(sqlite3.connect(database)) as writer, writer:
                writer.execute("UPDATE settings SET value='1' WHERE name='login_required'")
            return body

        with patch.object(direct, "_render", side_effect=racing_render):
            self.assertIsNone(await self.read(self.target, 1))
        self.assertIsNone(await self.read(self.target, 1))

    async def test_policy_and_identity_must_be_proven_on_first_read(self):
        for statement in (
            "UPDATE settings SET value='1' WHERE name='login_required'",
            "UPDATE settings SET value='0' WHERE name='rest_api_enabled'",
            "INSERT INTO settings VALUES ('login_required','0')",
            "INSERT INTO settings VALUES ('plugin_extra','1')",
            "INSERT INTO schema_migrations VALUES ('1-extra')",
            "UPDATE users SET admin=1",
            "DELETE FROM settings WHERE name='login_required'",
            "UPDATE users SET lastname='Other'",
            "INSERT INTO users SELECT * FROM users",
        ):
            with self.subTest(statement=statement):
                with self.writer:
                    self.writer.execute(statement)
                for target in (self.target, b"/roles/1.xml"):
                    self.assertIsNone(await self.read(target, 1))
                self.writer.executescript("""
                    DELETE FROM schema_migrations;
                    DELETE FROM users;
                    INSERT INTO users VALUES (7,'AnonymousUser',0,0,'Anonymous');
                    DELETE FROM settings;
                    INSERT INTO settings VALUES ('rest_api_enabled','1'),('login_required','0');
                """)

    async def test_dangling_default_status_and_blank_names_use_rails(self):
        target = b"/trackers.xml"
        self.assertIsNotNone(await self.read(target, 1))
        with self.writer:
            self.writer.execute("UPDATE trackers SET default_status_id=99")
        self.assertIsNone(await self.read(target, 1))
        with self.writer:
            self.writer.execute("UPDATE trackers SET default_status_id=NULL")
        self.assertIsNotNone(await self.read(target, 1))
        with self.writer:
            self.writer.execute("UPDATE trackers SET default_status_id=1")
            self.writer.execute("UPDATE issue_statuses SET name='  '")
            self.writer.execute("UPDATE enumerations SET name='  '")
        for path in (target, self.target, b"/enumerations/issue_priorities.json"):
            self.assertIsNone(await self.read(path, 1))

    async def test_enumeration_fields_use_rails_even_if_hidden(self):
        target = b"/enumerations/issue_priorities.json"
        self.assertIsNotNone(await self.read(target, 1))
        with self.writer:
            self.writer.execute("INSERT INTO custom_fields(type,visible) VALUES ('IssuePriorityCustomField',0)")
        self.assertIsNone(await self.read(target, 1))

    async def test_only_ordinary_roles_and_ordered_lists(self):
        _, body = await self.read(b"/roles/1.json", 1)
        self.assertEqual(json.loads(body)["role"]["permissions"], ["view_issues"])
        _, xml = await self.read(b"/roles.xml", 1)
        self.assertIn(b"Developer", xml)
        self.assertNotIn(b"Anonymous", xml)
        for target in (b"/roles/2.xml", b"/roles/100.json", b"/roles/01.xml", b"/other.json"):
            self.assertIsNone(await self.read(target, 1))
        with self.writer:
            self.writer.execute("UPDATE roles SET builtin=0,position=1 WHERE id=2")
            self.writer.execute("UPDATE roles SET users_visibility='other' WHERE id=1")
        self.assertIsNone(await self.read(b"/roles.json", 1))
        self.assertIsNone(await self.read(b"/roles/1.json", 1))

    async def test_read_bounds_and_observer(self):
        with patch.object(direct, "_render", return_value=b"x" * (direct.MAX_BODY_BYTES + 1)):
            self.assertIsNone(await self.read(self.target, 1))
        with patch.object(direct.asyncio, "to_thread", side_effect=TimeoutError):
            self.assertIsNone(await self.read(self.target, 1))
        self.reader.execute("BEGIN")
        self.assertIsNone(await self.read(self.target, 1))
        self.reader.rollback()
        with patch.object(direct, "_owned_file", return_value=(0, 0)):
            with self.assertRaises(OSError):
                await self.read(self.target, 1)
        self.reader.close()
        self.assertIsNone(await self.read(self.target, 1))

    async def test_non_wal_files_use_per_request_protocol(self):
        other = self.db.with_name("other.db")
        with closing(sqlite3.connect(other)) as writer:
            writer.execute("CREATE TABLE harmless(id INTEGER)")
        info = other.stat()
        with _database_reader(other, (info.st_dev, info.st_ino)) as reader:
            ordinary = direct.DirectReads(other, reader)
            self.assertIsNone(await self.read(self.target, 1, delivery=ordinary))
