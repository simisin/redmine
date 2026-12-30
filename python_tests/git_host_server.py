# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the direct ASGI gateway against the isolated Rails server fixtures."""

import base64
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

import httpx

from git_host_ingress_gateway import GitHostIngressGateway, native_database
from python_core_server import Writer
from python_tests.test_native_git_host_ingress import PROVIDERS, message, signed


async def requests(headers, data, fail_event):
    for key in ("ENGINE", "SOCKET", "NAME", "USER", "WRITER"):
        os.environ["REDMINE_GIT_HOST_NATIVE_DB_" + key] = os.environ["REDMINE_PYTHON_CORE_DB_" + key]
    if fail_event:
        original = Writer.execute

        def interrupt(self, sql, args=()):
            if sql.lstrip().startswith("INSERT INTO git_host_change_request_refresh_requests"):
                raise ValueError("Simulated refresh failure")
            return original(self, sql, args)

    with tempfile.TemporaryDirectory() as root:
        locks = Path(root).resolve() / "locks"
        locks.mkdir(mode=0o700)
        gateway = GitHostIngressGateway(
            key=None, puma_socket=None, public_host="redmine.example", native_database=native_database(),
            native_secret_key=base64.b64decode(data["key"]), native_link_locks=locks, native_reconciliation=True,
        )
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway), base_url="https://redmine.example") as client:
            with patch.object(Writer, "execute", interrupt if fail_event else Writer.execute):
                return [await request(client, headers, data, *item) for item in data["requests"]]


async def request(client, headers, data, method, path, payload=None):
    if method == "CREATE":
        host, external = PROVIDERS[data["provider"]]
        connection = dict(provider=data["provider"], secret=data["secret"], repository_id=payload,
                          provider_instance=host, external_repository_id=external, sync_enabled=True)
        response = await client.post(path, headers=headers, json={"connection": connection})
    elif method in ("SIGNED_PUSH", "SCHEDULED_PUSH"):
        uid, before, after = payload
        provider = data["provider"]
        value = message(provider, uid, push=True)
        if provider == "github":
            value.update(after=after)
        elif provider == "gitlab":
            value.update(before=before, after=after, checkout_sha=after)
            if method == "SCHEDULED_PUSH":
                value["project"]["web_url"] = "https://gitlab.com/team/group/project"
        elif provider == "bitbucket":
            change = value["push"]["changes"][0]
            change["old"]["target"]["hash"] = before
            change["new"]["target"]["hash"] = after
        else:
            value["resource"]["refUpdates"][0].update(oldObjectId=before, newObjectId=after)
        response = await client.post(path, **signed(provider, data["secret"], uid, push=True, value=value))
    elif method in ("PUSH", "EVENT", "UNSIGNED"):
        params = signed(data["provider"], data["secret"], payload, push=method == "PUSH")
        if method == "UNSIGNED":
            params.pop("headers")
        response = await client.post(path, **params)
    else:
        response = await client.request(method, path, headers=headers, json=payload)
    if data["secret"] in response.text or "secret_ciphertext" in response.text:
        raise AssertionError("Connection material in response")
    return [response.status_code, response.json() if response.content else None]
