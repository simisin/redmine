# SPDX-License-Identifier: GPL-2.0-or-later
"""Drive all four providers through the standalone gateway with disposable credentials."""

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from git_host_ingress_gateway import GitHostIngressGateway
from python_tests import test_python_core as core
import python_core_git_ingress as ingress

INDEX = "/projects/cookbook/git_host_connections"
GUID = "12345678-1234-4234-8234-123456789abc"
PROVIDERS = {
    "github": ("github.com", "123"),
    "gitlab": ("gitlab.example.test", "123"),
    "bitbucket": ("bitbucket.org", "{" + GUID + "}"),
    "azure_devops": ("dev.azure.com/example", GUID),
}
NOW = "2026-12-01T12:34:56.123456+02:00"


def message(provider, uid, push):
    before, after, ref = "a" * 40, "b" * 40, "refs/heads/main"
    if provider == "github":
        repo = dict(id=123, full_name="group/project", html_url="https://github.com/group/project")
        if push:
            return dict(repository=repo, after=after, ref=ref, forced=False, deleted=False)
        return dict(repository=repo, action="opened", number=7,
                    pull_request=dict(number=7, title="Review A", merged=False, state="open", updated_at=NOW))
    if provider == "gitlab":
        repo = dict(id=123, path_with_namespace="team/group/project",
                    web_url="https://gitlab.example.test/team/group/project")
        if push:
            return dict(project=repo, project_id=123, object_kind="push", event_name="push", ref=ref,
                        before=before, after=after, checkout_sha=after)
        return dict(project=repo, project_id=123, object_kind="merge_request", event_type="merge_request",
                    object_attributes=dict(iid=7, title="Review B", state="merged", action="merge", updated_at=NOW))
    if provider == "bitbucket":
        repo = dict(uuid="{" + GUID + "}", full_name="group/project", scm="git",
                    links={"html": {"href": "https://bitbucket.org/group/project/"}})
        if push:
            old = dict(type="branch", name="main", target={"hash": before})
            new = dict(type="branch", name="main", target={"hash": after})
            return dict(repository=repo, push={"changes": [dict(new=new, old=old, forced=False, closed=False, created=False)]})
        return dict(repository=repo, pullrequest=dict(id=7, title="Review C", state="MERGED", updated_on=NOW))
    repo = dict(id=GUID, remoteUrl="https://dev.azure.com/example/team/_git/project")
    data = dict(id=uid, publisherId="tfs", createdDate=NOW, resourceContainers={"account": {"baseUrl": "https://dev.azure.com/example/"}})
    if push:
        return dict(data, eventType="git.push", resource=dict(repository=repo, refUpdates=[
            dict(name=ref, oldObjectId=before, newObjectId=after)]))
    return dict(data, eventType="git.pullrequest.created", resource=dict(
        repository=repo, pullRequestId=7, title="Review D", status="active"))


def signed(provider, secret, uid, push=False, value=None, timestamp=None):
    value = message(provider, uid, push) if value is None else value
    body = value if isinstance(value, bytes) else json.dumps(value).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if provider == "github":
        headers = {"X-Hub-Signature-256": signature, "X-GitHub-Delivery": uid,
                   "X-GitHub-Event": "push" if push else "pull_request"}
    elif provider == "gitlab":
        stamp = str(int(time.time()) if timestamp is None else timestamp)
        key = base64.b64decode(secret[6:])
        digest = hmac.digest(key, f"{uid}.{stamp}.".encode() + body, "sha256")
        headers = {"webhook-id": uid, "webhook-timestamp": stamp,
                   "webhook-signature": "v1," + base64.b64encode(digest).decode(),
                   "X-Gitlab-Event": "Push Hook" if push else "Merge Request Hook"}
    elif provider == "bitbucket":
        headers = {"X-Hub-Signature": signature, "X-Request-UUID": uid,
                   "X-Event-Key": "repo:push" if push else "pullrequest:fulfilled"}
    else:
        headers = {"Authorization": "Basic " + base64.b64encode(secret.encode()).decode()}
    return dict(headers=headers, content=body)


class NativeIngressTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = core.CoreTest()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixture.path = Path(directory.name).resolve() / "redmine.sqlite3"
        self.db = self.fixture.db = sqlite3.connect(self.fixture.path)
        self.addCleanup(self.db.close)
        self.db.executescript(core.SCHEMA)
        self.key = self.fixture._git_data()
        self.db.executescript("""
            DELETE FROM git_host_connections;
            DELETE FROM git_host_change_request_events;
            DELETE FROM git_host_change_request_refresh_requests;
            ALTER TABLE repositories ADD COLUMN git_host_checkpoint_ref TEXT;
            ALTER TABLE repositories ADD COLUMN git_host_checkpoint_sha TEXT;
            ALTER TABLE changesets ADD COLUMN scmid TEXT;
            UPDATE repositories SET git_host_reference_only=0;
            ALTER TABLE git_host_connections ADD COLUMN created_at TEXT;
            ALTER TABLE git_host_connections ADD COLUMN updated_at TEXT;
            CREATE TABLE git_host_deliveries(id INTEGER PRIMARY KEY,git_host_connection_id,delivery_id,body_sha256,
                replay_key,received_at,sync_status,ref,before_sha,after_sha,UNIQUE(git_host_connection_id,delivery_id),
                UNIQUE(git_host_connection_id,replay_key));
            ALTER TABLE git_host_change_request_events ADD COLUMN git_host_delivery_id INTEGER;
            ALTER TABLE git_host_change_request_refresh_requests ADD COLUMN number INTEGER;
            ALTER TABLE git_host_change_request_refresh_requests ADD COLUMN run_id TEXT;
            ALTER TABLE git_host_change_request_refresh_requests ADD COLUMN db_identity_sha256 TEXT;
            ALTER TABLE git_host_change_request_refresh_requests ADD COLUMN enqueued_at TEXT;
        """)
        self.master = secrets.token_bytes(32)
        self.app = GitHostIngressGateway(key=None, puma_socket=None, public_host="redmine.example",
                                         native_database=self.fixture.path, native_secret_key=self.master,
                                         native_link_locks=self.fixture.locks, native_reconciliation=True)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="https://redmine.example")
        self.addAsyncCleanup(self.client.aclose)
        self.secrets = dict(github=secrets.token_hex(16), gitlab="whsec_" + base64.b64encode(secrets.token_bytes(32)).decode(),
                            bitbucket=secrets.token_hex(16), azure_devops="user:" + secrets.token_hex(16))

    def attributes(self, provider, rid=10):
        host, external = PROVIDERS[provider]
        return dict(secret=self.secrets[provider], provider=provider, repository_id=rid,
                    provider_instance=host, external_repository_id=external, sync_enabled=True)

    async def bind(self, provider="github", rid=10):
        self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
        result = await self.client.post(INDEX, headers=self.key, json={"connection": self.attributes(provider, rid)})
        self.assertEqual(201, result.status_code)
        self.assertNotIn("secret", result.text)
        self.assertEqual((1,), self.db.execute("SELECT git_host_reference_only FROM repositories WHERE id=?", (rid,)).fetchone())
        return result.json()["delivery_path"]

    async def test_push_change_request_and_replay_on_each_provider(self):
        with self.db:
            self.db.executemany("INSERT INTO repositories VALUES(?,1,'Repository::Git',0,NULL,NULL)", [(11,), (12,), (13,)])
        for rid, (provider, secret) in enumerate(self.secrets.items(), 10):
            with self.subTest(provider=provider):
                path = await self.bind(provider, rid)
                for push in (True, False):
                    params = signed(provider, secret, "push" if push else "request", push)
                    responses = await asyncio.gather(*(self.client.post(path, **params) for _ in range(2)))
                    self.assertEqual([200, 202], sorted(r.status_code for r in responses))
                    self.assertTrue(all(not r.content and r.headers["cache-control"] == "no-store" for r in responses))
                self.assertEqual(401, (await self.client.post(path, content=params["content"])).status_code)
                requests = INDEX + f"/{rid - 9}/change_requests"
                observation = (await self.client.get(requests + "/7/observation", headers=self.key)).json()
                self.assertEqual("2026-12-01T10:34:56.123456Z", observation["event_at"])
                self.assertEqual("observed", observation["status"])
        pushes = self.db.execute("SELECT ref,before_sha,after_sha FROM git_host_deliveries WHERE sync_status='pending' ORDER BY id").fetchall()
        self.assertEqual([("refs/heads/main", before, "b" * 40) for before in (None, "a" * 40, "a" * 40, "a" * 40)], pushes)
        self.assertEqual([("open",), ("merged",), ("merged",), ("open",)],
                         self.db.execute("SELECT state FROM git_host_change_request_events ORDER BY id").fetchall())
        self.assertEqual(4, self.db.execute("SELECT count(DISTINCT run_id) FROM git_host_change_request_refresh_requests "
                                            "WHERE length(db_identity_sha256)=64").fetchone()[0])

    async def test_manager_receipt_only_and_disabled_rest_api(self):
        data = self.attributes("github")
        self.assertEqual(403, (await self.client.post(INDEX, headers=self.key, json={"connection": data})).status_code)
        form = {"connection[provider]": "github", "connection[secret]": data["secret"]}
        result = await self.client.post(INDEX, data=form, headers=self.key)
        self.assertEqual(201, result.status_code)
        self.assertNotIn(data["secret"], result.text)
        path = result.json()["delivery_path"]
        self.db.executescript("UPDATE settings SET value='0' WHERE name='rest_api_enabled';")
        self.assertEqual(401, (await self.client.get(INDEX, headers=self.key)).status_code)
        for uid, status in (("id1", 202), ("id2", 200)):
            response = await self.client.post(path, **signed("github", data["secret"], uid))
            self.assertEqual(status, response.status_code)
        self.assertEqual(409, (await self.client.post(path, **signed("github", data["secret"], "id1", True))).status_code)
        self.assertEqual([("ignored",)], self.db.execute("SELECT sync_status FROM git_host_deliveries").fetchall())
        self.assertIsNone(self.db.execute("SELECT 1 FROM git_host_change_request_events").fetchone())
        self.db.executescript("INSERT INTO settings VALUES('plugin_fixture','1');")
        self.assertEqual(503, (await self.client.post(path, **signed("github", data["secret"], "id3"))).status_code)

    async def test_gitlab_replay_uses_signed_delivery_id_and_time(self):
        path = await self.bind("gitlab")
        token = self.secrets["gitlab"]
        old = signed("gitlab", token, "old", timestamp=int(time.time()) - 320)
        self.assertEqual(401, (await self.client.post(path, **old)).status_code)
        for uid in ("one", "two"):
            self.assertEqual(202, (await self.client.post(path, **signed("gitlab", token, uid))).status_code)
        self.assertEqual(409, (await self.client.post(path, **signed("gitlab", token, "one", True))).status_code)

    async def test_wrong_repository_invalid_ref_and_ignored_updates(self):
        path = await self.bind()
        data = message("github", "one", True)
        token = self.secrets["github"]
        for value, status in (
            (dict(data, repository=dict(data["repository"], id=777)), 403),
            (dict(data, ref="refs/heads/../main"), 400), (dict(data, deleted=True), 202),
            (dict(data, forced=True), 202), (b'{"deleted":true,"deleted":false}', 400),
            (json.dumps(dict(data, x=42)).replace('"x": 42', '"x": 1e400').encode(), 400),
            (dict(data, extra={"\ud800": "invalid key"}), 400),
            (b"[" * 33 + b"0" + b"]" * 33, 400),
        ):
            result = await self.client.post(path, **signed("github", token, secrets.token_hex(4), True, value))
            self.assertEqual(status, result.status_code)
        self.assertEqual([("ignored",)] * 2, self.db.execute("SELECT sync_status FROM git_host_deliveries").fetchall())

    async def test_unbound_repository_cannot_accept_new_work(self):
        path = await self.bind()
        self.db.executescript("UPDATE repositories SET git_host_reference_only=0 WHERE id=10;")
        for push in (True, False):
            delivery = signed("github", self.secrets["github"], str(push), push)
            self.assertEqual(503, (await self.client.post(path, **delivery)).status_code)
        for table in ("deliveries", "change_request_events", "change_request_refresh_requests"):
            self.assertIsNone(self.db.execute(f"SELECT 1 FROM git_host_{table}").fetchone())

    async def test_secret_change_before_insert_and_queue_rollback(self):
        path = await self.bind()
        params = signed("github", self.secrets["github"], "one")
        original = ingress._verified
        ciphertext = ingress.encrypt_secret(self.master, secrets.token_hex(32))

        def rotate(*args):
            result = original(*args)
            db = sqlite3.connect(self.fixture.path)
            try:
                with db:
                    db.execute("UPDATE git_host_connections SET secret_ciphertext=?", (ciphertext,))
            finally:
                db.close()
            return result

        with patch.object(ingress, "_verified", rotate):
            self.assertEqual(401, (await self.client.post(path, **params)).status_code)
        with self.db:
            self.db.execute("UPDATE git_host_connections SET secret_ciphertext=?",
                            (ingress.encrypt_secret(self.master, self.secrets["github"]),))
        self.db.executescript("""CREATE TRIGGER reject_queue BEFORE INSERT ON git_host_change_request_refresh_requests
            BEGIN SELECT RAISE(ABORT,'Queue failed'); END;""")
        self.assertEqual(503, (await self.client.post(path, **params)).status_code)
        for table in ("git_host_deliveries", "git_host_change_request_events", "git_host_change_request_refresh_requests"):
            self.assertIsNone(self.db.execute(f"SELECT 1 FROM {table}").fetchone())

    async def test_repository_activation_and_protected_delete(self):
        self.db.executescript("UPDATE users SET admin=1 WHERE id=21; UPDATE repositories SET git_host_checkpoint_sha='abc';")
        data = self.attributes("github")
        self.assertEqual(422, (await self.client.post(INDEX, headers=self.key, json={"connection": data})).status_code)
        self.db.executescript("UPDATE repositories SET git_host_checkpoint_sha=NULL;")
        await self.bind()
        self.assertEqual(422, (await self.client.post(INDEX, headers=self.key, json={"connection": data})).status_code)
        self.db.executescript("UPDATE users SET admin=0 WHERE id=21;")
        self.assertEqual(403, (await self.client.delete(INDEX + "/1", headers=self.key)).status_code)
        self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
        # This simplified schema deliberately omits the cascade and restrict constraints.
        self.assertEqual(503, (await self.client.delete(INDEX + "/1", headers=self.key)).status_code)
        self.assertEqual(1, self.db.execute("SELECT count(*) FROM git_host_connections").fetchone()[0])
