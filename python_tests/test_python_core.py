# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the standalone HTTP application with no Rails process."""

import asyncio
import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_core import CATALOG, PythonCore, create_app


SCHEMA = """
CREATE TABLE schema_migrations(version TEXT PRIMARY KEY);
CREATE TABLE settings(name TEXT,value TEXT);
INSERT INTO settings VALUES('login_required','0'),('rest_api_enabled','1');
CREATE TABLE users(id INTEGER PRIMARY KEY,type TEXT,status INTEGER,admin INTEGER);
INSERT INTO users VALUES(6,'AnonymousUser',0,0);
CREATE TABLE issue_statuses(
    id INTEGER PRIMARY KEY,position INTEGER,name TEXT,is_closed INTEGER,description TEXT
);
INSERT INTO issue_statuses VALUES(1,2,'Closed',1,NULL),(2,1,'Open & <new>',0,'新規');
CREATE TABLE trackers(
    id INTEGER PRIMARY KEY,position INTEGER,name TEXT,description TEXT,
    default_status_id INTEGER,fields_bits INTEGER
);
INSERT INTO trackers VALUES(1,1,'Bug',NULL,2,1),(2,2,'Task','',NULL,NULL);
CREATE TABLE enumerations(
    id INTEGER PRIMARY KEY,position INTEGER,type TEXT,project_id INTEGER,
    name TEXT,is_default INTEGER,active INTEGER
);
INSERT INTO enumerations VALUES
    (1,1,'TimeEntryActivity',NULL,'Development',1,1),
    (2,1,'TimeEntryActivity',23,'Project override',0,1),
    (3,2,'TimeEntryActivity',NULL,'Old activity',0,0),
    (4,1,'DocumentCategory',NULL,'Specs',0,1);
CREATE TABLE custom_fields(
    id INTEGER PRIMARY KEY,position INTEGER,type TEXT,name TEXT,visible INTEGER,multiple INTEGER
);
INSERT INTO custom_fields VALUES
    (10,1,'TimeEntryActivityCustomField','Billable',1,0),
    (11,2,'TimeEntryActivityCustomField','Hidden',0,0),
    (12,3,'TimeEntryActivityCustomField','Multi',1,1);
CREATE TABLE custom_values(
    id INTEGER PRIMARY KEY,customized_type TEXT,customized_id INTEGER,custom_field_id INTEGER,value TEXT
);
INSERT INTO custom_values VALUES
    (1,'Enumeration',1,10,'1'),(2,'Enumeration',1,11,'Hidden value'),
    (3,'Enumeration',1,12,'alpha'),(4,'Enumeration',1,12,' '),(5,'Enumeration',1,12,'beta'),
    (6,'Issue',1,10,'Unrelated');
"""


class CoreTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name).resolve() / "redmine.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.app = PythonCore(self.path, "redmine.example")
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://redmine.example"
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_every_catalog_is_read_only_and_supports_head_and_revalidation(self):
        before = self.path.read_bytes()
        for path in CATALOG:
            with self.subTest(path=path):
                result = await self.client.get(path)
                self.assertEqual(200, result.status_code)
                if path.endswith(".xml"):
                    self.assertEqual(CATALOG[path][0], ElementTree.fromstring(result.content).tag)
                else:
                    self.assertEqual([CATALOG[path][0]], list(result.json()))
                tag = 'W/"' + hashlib.sha256(result.content).hexdigest()[:32] + '"'
                self.assertEqual(tag, result.headers["etag"])
                head = await self.client.head(path)
                self.assertEqual(result.headers, head.headers)
                self.assertEqual(b"", head.content)
                cached = await self.client.get(path, headers={"If-None-Match": tag})
                self.assertEqual(304, cached.status_code)
                self.assertNotIn("content-length", cached.headers)
                self.assertEqual(b"", cached.content)
        self.assertEqual(before, self.path.read_bytes())

    async def test_order_linked_status_field_mask_and_live_updates(self):
        response = await self.client.get("/trackers.json")
        first, second = response.json()["trackers"]
        self.assertEqual({"id": 2, "name": "Open & <new>"}, first["default_status"])
        self.assertNotIn("assigned_to_id", first["enabled_standard_fields"])
        self.assertNotIn("default_status", second)
        self.assertIn(b"Open \\u0026 \\u003cnew\\u003e", response.content)
        statuses = (await self.client.get("/issue_statuses.json")).json()["issue_statuses"]
        self.assertEqual([2, 1], [status["id"] for status in statuses])
        with self.db:
            self.db.execute("UPDATE issue_statuses SET name='Updated' WHERE id=2")
        updated = await self.client.get("/trackers.json", headers={"If-None-Match": response.headers["etag"]})
        self.assertEqual(200, updated.status_code)
        self.assertEqual("Updated", updated.json()["trackers"][0]["default_status"]["name"])

    async def test_only_shared_enumerations_and_visible_values_are_returned(self):
        for fmt in ("json", "xml"):
            response = await self.client.get("/enumerations/time_entry_activities." + fmt)
            self.assertNotIn("Project override", response.text)
            self.assertNotIn("Hidden", response.text)
            self.assertNotIn("Unrelated", response.text)
        active, inactive = (await self.client.get(
            "/enumerations/time_entry_activities.json"
        )).json()["time_entry_activities"]
        self.assertFalse(inactive["active"])
        self.assertEqual("1", active["custom_fields"][0]["value"])
        self.assertEqual(["alpha", "beta"], active["custom_fields"][1]["value"])
        self.assertIsNone(inactive["custom_fields"][0]["value"])
        self.assertEqual([], inactive["custom_fields"][1]["value"])

    async def test_changed_policy_precedes_conditional_requests(self):
        reference = sqlite3.connect(":memory:")
        self.addCleanup(reference.close)
        self.db.backup(reference)
        for sql, status in [
            ("UPDATE settings SET value='1' WHERE name='login_required'", 401),
            ("UPDATE settings SET value='0' WHERE name='rest_api_enabled'", 403),
            ("DELETE FROM settings", 403),
            ("INSERT INTO settings VALUES('login_required', '0')", 403),
            ("INSERT INTO users VALUES(8,'AnonymousUser',0,0)", 503),
            ("INSERT INTO schema_migrations VALUES('01-example')", 503),
            ("INSERT INTO settings VALUES('plugin_example','1')", 503),
            ("UPDATE issue_statuses SET position=1", 503),
            ("UPDATE issue_statuses SET name=NULL", 503),
        ]:
            with self.subTest(sql=sql):
                reference.backup(self.db)
                with self.db:
                    self.db.execute(sql)
                response = await self.client.get("/issue_statuses.json", headers={"If-None-Match": "*"})
                self.assertEqual(status, response.status_code)
                self.assertEqual(b"", response.content)
                self.assertNotIn("etag", response.headers)

    async def test_requests_outside_the_native_api(self):
        for path, code in [("/projects.json", 404), ("/trackers.json?limit=1", 400)]:
            self.assertEqual(code, (await self.client.get(path)).status_code)
        self.assertEqual(405, (await self.client.post("/trackers.json")).status_code)
        self.assertEqual(400, (await self.client.get("/up", headers={"host": "other.example"})).status_code)
        for name in ("cookie", "authorization", "x-redmine-api-key", "x-redmine-switch-user"):
            response = await self.client.get("/trackers.json", headers={name: "unsupported"})
            self.assertEqual(403, response.status_code)
        with patch("python_catalog.PLUGIN_DIR", self.path.parent):
            self.assertEqual(503, (await self.client.get("/trackers.json")).status_code)

    async def test_health_and_explicit_startup(self):
        with patch.dict(os.environ, {"REDMINE_PYTHON_CORE_SQLITE_DB": str(self.path),
                                    "REDMINE_PYTHON_CORE_PUBLIC_HOST": "redmine.example"}):
            self.assertEqual(self.path, create_app().database)
        self.path.unlink()
        self.assertEqual("up", (await self.client.get("/up.json")).json()["status"])
        self.assertIn(b"green", (await self.client.get("/up")).content)
        self.assertEqual(503, (await self.client.get("/trackers.json")).status_code)
        events = iter(["lifespan.startup", "lifespan.shutdown"])
        sent = []

        async def receive():
            return {"type": next(events)}

        async def send(event):
            sent.append(event["type"])

        await self.app({"type": "lifespan"}, receive, send)
        self.assertEqual(["lifespan.startup.complete", "lifespan.shutdown.complete"], sent)

    async def test_standalone_uvicorn_without_a_ruby_runtime(self):
        socket = self.path.parent / "core.sock"
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "uvicorn", "--app-dir", str(Path(__file__).resolve().parents[1] / "tools"),
            "python_core:create_app", "--factory", "--uds", str(socket), "--no-access-log",
            "--no-proxy-headers", "--log-level", "warning", "--ws", "none",
            env={"PATH": "/nonexistent", "REDMINE_PYTHON_CORE_SQLITE_DB": str(self.path),
                 "REDMINE_PYTHON_CORE_PUBLIC_HOST": "redmine.example"},
        )
        try:
            async with asyncio.timeout(10):
                while not socket.exists():
                    self.assertIsNone(process.returncode)
                    await asyncio.sleep(0.05)
            async with httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=str(socket)), base_url="http://redmine.example"
            ) as client:
                for path in ("/up", "/up.json", *CATALOG):
                    response = await client.get(path)
                    self.assertEqual(200, response.status_code, path)
                    self.assertTrue(response.content)
                    head = await client.head(path)
                    self.assertEqual(200, head.status_code)
                    self.assertEqual(b"", head.content)
                with self.db:
                    self.db.execute("UPDATE settings SET value='1' WHERE name='login_required'")
                self.assertEqual(401, (await client.get("/trackers.json")).status_code)
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 5)
                except TimeoutError:
                    process.kill()
                    await process.wait()

    async def test_concurrent_reads_use_independent_snapshots(self):
        responses = await asyncio.gather(*(self.client.get("/trackers.json") for _ in range(6)))
        self.assertEqual([200] * 6, [r.status_code for r in responses])
        self.assertEqual(1, len({r.content for r in responses}))

    async def test_encoded_size_limit_never_returns_a_partial_document(self):
        for path in ("/issue_statuses.json", "/issue_statuses.xml"):
            original = await self.client.get(path)
            self.assertEqual(200, original.status_code)
            with patch("python_catalog.MAX_BODY", len(original.content)):
                self.assertEqual(original.content, (await self.client.get(path)).content)
            with patch("python_catalog.MAX_BODY", len(original.content) - 1):
                rejected = await self.client.get(path)
                self.assertEqual(503, rejected.status_code)
                self.assertNotIn("etag", rejected.headers)
                self.assertEqual(b"", rejected.content)
