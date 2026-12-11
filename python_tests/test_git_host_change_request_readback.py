# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline provider and transport tests for the operator readback command."""

from __future__ import annotations

import copy
from contextlib import nullcontext
from dataclasses import replace
import json
import os
import ssl
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tools import git_host_change_request_readback as readback
from tools import git_host_mirror_fetch
from tools.git_host_sync_worker import SyncError


BITBUCKET_ID = "{673a6070-3421-46c9-9d48-90745f7bfe8e}"
AZURE_ID = "f5f5f5f5-aaaa-bbbb-cccc-d6d6d6d6d6d6"
AZURE_PROJECT_ID = "11111111-2222-3333-4444-555555555555"


def binding(provider: str) -> readback.Binding:
    common = {"connection_id": 41, "project_id": 5, "provider": provider, "token_file": Path("/unused/token")}
    values = {
        "github": ("github.com", "12345", "example/sync", None),
        "gitlab": ("gitlab.example.test", "12345", "group/sync", None),
        "bitbucket": ("bitbucket.org", BITBUCKET_ID, "workspace/repo", None),
        "azure_devops": ("dev.azure.com/example", AZURE_ID, "example/project/repo", AZURE_PROJECT_ID),
    }
    instance, external, path, project = values[provider]
    return readback.Binding(**common, provider_instance=instance,
                            external_repository_id=external, repository_path=path,
                            external_project_id=project)


def provider_payload(provider: str) -> dict:
    if provider == "github":
        return {
            "number": 7, "title": "Current", "state": "open", "merged": False,
            "html_url": "https://github.com/example/sync/pull/7",
            "base": {"repo": {"id": 12345, "full_name": "example/sync"}},
        }
    if provider == "gitlab":
        return {
            "iid": 7, "project_id": 12345, "target_project_id": 12345,
            "title": "Current", "state": "opened",
            "web_url": "https://gitlab.example.test/group/sync/-/merge_requests/7",
        }
    if provider == "bitbucket":
        return {
            "id": 7, "title": "Current", "state": "OPEN",
            "destination": {"repository": {"uuid": BITBUCKET_ID, "full_name": "workspace/repo"}},
            "links": {"html": {"href": "https://bitbucket.org/workspace/repo/pull-requests/7"}},
        }
    return {
        "pullRequestId": 7, "title": "Current", "status": "active",
        "repository": {
            "id": AZURE_ID, "name": "repo",
            "remoteUrl": "https://dev.azure.com/example/project/_git/repo",
            "project": {"id": AZURE_PROJECT_ID, "name": "project"},
        },
    }


def bridge_response(item: readback.Binding, number: int, observation: dict | None = None) -> dict:
    return {
        "status": "ready", "connection_id": item.connection_id, "project_id": item.project_id,
        "provider": item.provider, "provider_instance": item.provider_instance,
        "external_repository_id": item.external_repository_id, "number": number,
        "observation": observation,
    }


class FakeResponse:
    def __init__(self, *, status: int = 200, body: bytes = b"{}", headers: list[tuple[str, str]] | None = None):
        self.status = status
        self.body = body
        self.headers = headers or [("Content-Type", "application/json"), ("Content-Length", str(len(body)))]

    def getheaders(self) -> list[tuple[str, str]]:
        return self.headers

    def getheader(self, name: str, default: str | None = None) -> str | None:
        return next((value for key, value in self.headers if key.lower() == name.lower()), default)

    def read(self, limit: int) -> bytes:
        return self.body[:limit]


class ReadbackTest(unittest.TestCase):
    def test_fractional_transport_deadline_interrupts_a_blocked_read(self) -> None:
        with mock.patch.object(readback, "_public_ipv4", side_effect=lambda _host: time.sleep(1)):
            started = time.monotonic()
            with self.assertRaises(readback.ReadbackError) as caught:
                readback.fetch_json_value("api.github.com", "/fixed", {}, timeout=0.02)
            self.assertEqual("provider_unavailable", caught.exception.code)
            self.assertLess(time.monotonic() - started, 0.5)

    def test_transport_accepts_only_finite_positive_budgets_and_keeps_default(self) -> None:
        deadlines: list[float] = []
        connection = mock.Mock()
        connection.getresponse.return_value = FakeResponse()
        with (mock.patch.object(readback, "_deadline", side_effect=lambda seconds: deadlines.append(seconds) or nullcontext()),
              mock.patch.object(readback, "_public_ipv4", return_value="203.0.113.1"),
              mock.patch.object(readback, "PinnedHTTPSConnection", return_value=connection)):
            self.assertEqual({}, readback.fetch_json_value("api.github.com", "/fixed", {}))
            self.assertEqual({}, readback.fetch_json_value("api.github.com", "/fixed", {}, timeout=0.25))
            self.assertEqual([20, 0.25], deadlines)
            for invalid in (True, False, 0, -1, float("nan"), float("inf"), -float("inf"), "1"):
                with self.subTest(invalid=invalid), self.assertRaises(readback.ReadbackError) as caught:
                    readback.fetch_json_value("api.github.com", "/fixed", {}, timeout=invalid)
                self.assertEqual("argument_invalid", caught.exception.code)
            self.assertEqual([20, 0.25], deadlines)
        with mock.patch.object(readback, "fetch_json_value", return_value={}) as fetch:
            self.assertEqual({}, readback.fetch_json("api.github.com", "/fixed", {}, timeout=0.5))
            fetch.assert_called_once_with("api.github.com", "/fixed", {}, timeout=0.5)

    def test_all_four_provider_endpoints_and_repository_identity(self) -> None:
        expected_hosts = {
            "github": "api.github.com", "gitlab": "gitlab.example.test",
            "bitbucket": "api.bitbucket.org", "azure_devops": "dev.azure.com",
        }
        expected_paths = {
            "github": "/repos/example/sync/pulls/7",
            "gitlab": "/api/v4/projects/12345/merge_requests/7",
            "bitbucket": "/2.0/repositories/workspace/repo/pullrequests/7",
            "azure_devops": f"/example/project/_apis/git/repositories/{AZURE_ID}/pullrequests/7?api-version=7.1",
        }
        for provider in expected_hosts:
            with self.subTest(provider=provider):
                item = binding(provider)
                calls = []
                def fake_fetch(host: str, path: str, headers: dict[str, str]) -> dict:
                    calls.append((host, path, headers))
                    return provider_payload(provider)

                result = readback.readback(
                    item, 7, bridge=lambda *_: bridge_response(item, 7),
                    fetch=fake_fetch, token_reader=lambda _path: "synthetic-token",
                )
                self.assertEqual(expected_hosts[provider], calls[0][0])
                self.assertEqual(expected_paths[provider], calls[0][1])
                self.assertEqual("open", result["provider_state"]["state"])
                self.assertEqual("missing_from_journal", result["comparison"])
                self.assertFalse(result["persisted"])
                self.assertNotIn("synthetic-token", json.dumps(result))
                self.assertEqual(provider != "azure_devops", result["provider_state"]["url"] is not None)

    def test_provider_identity_number_url_and_state_fail_closed(self) -> None:
        identity_field = {
            "github": ("base", "repo", "id"),
            "gitlab": ("target_project_id",),
            "bitbucket": ("destination", "repository", "uuid"),
            "azure_devops": ("repository", "project", "id"),
        }
        number_field = {"github": "number", "gitlab": "iid", "bitbucket": "id", "azure_devops": "pullRequestId"}
        for provider in identity_field:
            item = binding(provider)
            with self.subTest(provider=provider):
                changed = copy.deepcopy(provider_payload(provider))
                parent = changed
                for key in identity_field[provider][:-1]:
                    parent = parent[key]
                parent[identity_field[provider][-1]] = "wrong"
                with self.assertRaises(readback.ReadbackError):
                    readback.normalize(item, 7, changed)

                changed = provider_payload(provider)
                changed[number_field[provider]] = 8
                with self.assertRaises(readback.ReadbackError):
                    readback.normalize(item, 7, changed)

                changed = provider_payload(provider)
                changed["state" if provider != "azure_devops" else "status"] = []
                with self.assertRaises(readback.ReadbackError):
                    readback.normalize(item, 7, changed)

        for provider, field in (("github", "html_url"), ("gitlab", "web_url")):
            changed = provider_payload(provider)
            changed[field] = "https://invalid.example/pull/7"
            with self.assertRaises(readback.ReadbackError):
                readback.normalize(binding(provider), 7, changed)
        changed = provider_payload("bitbucket")
        changed["links"]["html"]["href"] = "https://invalid.example/pull/7"
        with self.assertRaises(readback.ReadbackError):
            readback.normalize(binding("bitbucket"), 7, changed)
        changed = provider_payload("azure_devops")
        changed["_links"] = {"web": {"href": "https://invalid.example/pull/7"}}
        with self.assertRaises(readback.ReadbackError):
            readback.normalize(binding("azure_devops"), 7, changed)

    def test_azure_optional_web_url_and_journal_comparison(self) -> None:
        item = binding("azure_devops")
        payload = provider_payload("azure_devops")
        observation = {
            "number": 7, "authoritative": False, "source": "signed_event_journal",
            "event_at": "2026-12-10T00:00:00Z", "status": "observed",
            "title": "Current", "state": "open", "url": "https://dev.azure.com/example/project/_git/repo/pullrequest/7",
        }
        result = readback.readback(
            item, 7, bridge=lambda *_: bridge_response(item, 7, observation),
            fetch=lambda *_: payload, token_reader=lambda _: "synthetic-token",
        )
        self.assertEqual("same", result["comparison"])
        self.assertEqual("unavailable", result["url_comparison"])
        payload["_links"] = {"web": {"href": observation["url"]}}
        result = readback.readback(
            item, 7, bridge=lambda *_: bridge_response(item, 7, observation),
            fetch=lambda *_: payload, token_reader=lambda _: "synthetic-token",
        )
        self.assertEqual(observation["url"], result["provider_state"]["url"])

    def test_binding_mismatch_precedes_credential_and_dns(self) -> None:
        item = binding("github")
        altered = bridge_response(item, 7)
        altered["external_repository_id"] = "54321"
        token_reader = mock.Mock(side_effect=AssertionError("token read must not happen"))
        fetch = mock.Mock(side_effect=AssertionError("network must not happen"))
        with self.assertRaises(readback.ReadbackError):
            readback.readback(item, 7, bridge=lambda *_: altered, fetch=fetch, token_reader=token_reader)
        token_reader.assert_not_called()
        fetch.assert_not_called()

    def test_private_config_and_token_file_require_owner_only_permissions(self) -> None:
        item = binding("github")
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory)
            config = private / "binding.json"
            credential = private / "token"
            data = {"version": 1, **{key: value for key, value in vars(item).items() if key != "external_project_id"}}
            data["token_file"] = str(credential)
            config.write_text(json.dumps(data), encoding="utf-8")
            credential.write_text("synthetic-token\n", encoding="ascii")
            os.chmod(config, 0o600)
            os.chmod(credential, 0o600)
            self.assertEqual(item.external_repository_id, readback.read_config(config).external_repository_id)
            self.assertEqual("synthetic-token", readback._read_token(credential))
            os.chmod(credential, 0o644)
            with self.assertRaises(readback.ReadbackError):
                readback._read_token(credential)
            os.chmod(credential, 0o600)
            data["repository_path"] = "../private"
            config.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(readback.ReadbackError):
                readback.read_config(config)
            data["repository_path"] = "example/sync"
            data["provider_instance"] = "http://127.0.0.1:80/path"
            config.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(readback.ReadbackError):
                readback.read_config(config)

    def test_gitlab_host_is_only_a_canonical_dns_name(self) -> None:
        item = binding("gitlab")
        for host in (
            "https://gitlab.example.test", "gitlab.example.test:443",
            "user@gitlab.example.test", "gitlab.example.test/path",
            "gitlab.example.test?x=1", "127.0.0.1", "gitlab.example.test.",
        ):
            with self.subTest(host=host):
                with self.assertRaises(readback.ReadbackError):
                    readback._validate_binding(replace(item, provider_instance=host))

    def test_response_requires_exact_repository_path_and_azure_remote(self) -> None:
        changed = provider_payload("github")
        changed["base"]["repo"]["full_name"] = "other/sync"
        with self.assertRaises(readback.ReadbackError):
            readback.normalize(binding("github"), 7, changed)
        changed = provider_payload("bitbucket")
        changed["destination"]["repository"]["full_name"] = "other/repo"
        with self.assertRaises(readback.ReadbackError):
            readback.normalize(binding("bitbucket"), 7, changed)
        changed = provider_payload("azure_devops")
        changed["repository"]["remoteUrl"] = "https://dev.azure.com/example/other/_git/repo"
        with self.assertRaises(readback.ReadbackError):
            readback.normalize(binding("azure_devops"), 7, changed)

    def test_repeated_reads_are_read_only_and_idempotent_in_state(self) -> None:
        item = binding("github")
        calls = {"bridge": 0, "fetch": 0}
        def fake_bridge(*_args: object) -> dict:
            calls["bridge"] += 1
            return bridge_response(item, 7)
        def fake_fetch(*_args: object) -> dict:
            calls["fetch"] += 1
            return provider_payload("github")
        first = readback.readback(item, 7, bridge=fake_bridge, fetch=fake_fetch,
                                  token_reader=lambda _: "synthetic-token")
        second = readback.readback(item, 7, bridge=fake_bridge, fetch=fake_fetch,
                                   token_reader=lambda _: "synthetic-token")
        self.assertEqual(first["provider_state"], second["provider_state"])
        self.assertEqual({"bridge": 2, "fetch": 2}, calls)
        self.assertFalse(first["persisted"])


class TransportTest(unittest.TestCase):
    def test_list_json_array_uses_same_bounded_transport_and_rejects_duplicates(self) -> None:
        for body, expected in ((b'[{"number":7}]', [{"number": 7}]),
                               (b'{"values":[]}', {"values": []})):
            fake = mock.Mock()
            fake.getresponse.return_value = FakeResponse(body=body)
            with mock.patch.object(readback, "_public_ipv4", return_value="93.184.216.34"):
                with mock.patch.object(readback, "PinnedHTTPSConnection", return_value=fake):
                    self.assertEqual(expected, readback.fetch_json_value("api.github.com", "/fixed", {}))
            fake.request.assert_called_once()
            fake.close.assert_called_once()
        for body in (b'[{"number":7,"number":8}]', b'null'):
            fake = mock.Mock()
            fake.getresponse.return_value = FakeResponse(body=body)
            with mock.patch.object(readback, "_public_ipv4", return_value="93.184.216.34"):
                with mock.patch.object(readback, "PinnedHTTPSConnection", return_value=fake):
                    with self.assertRaises(readback.ReadbackError):
                        if body == b'null':
                            readback.fetch_json("api.github.com", "/fixed", {})
                        else:
                            readback.fetch_json_value("api.github.com", "/fixed", {})

    def test_mixed_private_dns_answer_is_rejected(self) -> None:
        dns_output = b"93.184.216.34 STREAM api.github.com\n127.0.0.1 STREAM api.github.com\n"
        with mock.patch.object(git_host_mirror_fetch, "run_bounded", return_value=(0, dns_output)):
            with self.assertRaises(SyncError):
                git_host_mirror_fetch._public_ipv4("api.github.com")

    def test_pinned_socket_and_original_host_tls_sni_with_proxy_environment(self) -> None:
        class Socket:
            def __init__(self) -> None:
                self.closed = False
            def close(self) -> None:
                self.closed = True
        raw = Socket()
        class Context:
            def wrap_socket(self, sock: object, *, server_hostname: str) -> object:
                self_hostnames.append(server_hostname)
                return sock
        self_hostnames = []
        context = Context()
        context.self_hostnames = self_hostnames
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://127.0.0.1:3128", "HTTP_PROXY": "http://127.0.0.1:3128"}):
            with mock.patch.object(readback.socket, "create_connection", return_value=raw) as connect:
                connection = readback.PinnedHTTPSConnection("api.github.com", "93.184.216.34", context=context)
                connection.connect()
                connect.assert_called_once_with(("93.184.216.34", 443), timeout=8)
        self.assertEqual(["api.github.com"], self_hostnames)
        self.assertIs(raw, connection.sock)
        verified = readback.PinnedHTTPSConnection("api.github.com", "93.184.216.34")
        self.assertTrue(verified._context.check_hostname)
        self.assertEqual(ssl.CERT_REQUIRED, verified._context.verify_mode)

    def test_tls_hostname_failure_closes_socket(self) -> None:
        raw = mock.Mock()
        context = mock.Mock()
        context.wrap_socket.side_effect = ssl.SSLCertVerificationError("hostname mismatch")
        with mock.patch.object(readback.socket, "create_connection", return_value=raw):
            connection = readback.PinnedHTTPSConnection("api.github.com", "93.184.216.34", context=context)
            with self.assertRaises(ssl.SSLCertVerificationError):
                connection.connect()
        raw.close.assert_called_once()

    def test_tls_ca_and_keylog_ignore_inherited_ssl_environment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory)
            keylog = private / "unexpected-keylog"
            with mock.patch.dict(os.environ, {
                "SSL_CERT_FILE": str(private / "untrusted-ca.pem"),
                "SSL_CERT_DIR": str(private / "untrusted-certs"),
                "SSLKEYLOGFILE": str(keylog),
            }):
                context = readback._system_tls_context()
            self.assertTrue(context.check_hostname)
            self.assertEqual(ssl.CERT_REQUIRED, context.verify_mode)
            self.assertGreater(len(context.get_ca_certs()), 0)
            self.assertIsNone(context.keylog_filename)
            self.assertFalse(keylog.exists())

        missing = SimpleNamespace(openssl_cafile="/absent/ca.pem", openssl_capath="/absent/certs")
        with mock.patch.object(readback.ssl, "get_default_verify_paths", return_value=missing):
            with self.assertRaises(readback.ReadbackError):
                readback._system_tls_context()

    def test_redirect_oversized_response_headers_body_and_timeout_fail_closed(self) -> None:
        for response in (
            FakeResponse(status=302, headers=[("Location", "http://127.0.0.1/")]),
            FakeResponse(headers=[("Content-Type", "application/json"), ("X-Large", "x" * 9000)]),
            FakeResponse(headers=[("Content-Type", "application/json"), ("Content-Length", str(readback.MAX_RESPONSE_BYTES + 1))]),
            FakeResponse(body=b"x" * (readback.MAX_RESPONSE_BYTES + 1)),
        ):
            fake = mock.Mock()
            fake.getresponse.return_value = response
            with self.subTest(status=response.status, body_size=len(response.body)):
                with mock.patch.object(readback, "_public_ipv4", return_value="93.184.216.34"):
                    with mock.patch.object(readback, "PinnedHTTPSConnection", return_value=fake):
                        with self.assertRaises(readback.ReadbackError):
                            readback.fetch_json("api.github.com", "/repos/example/sync/pulls/7", {})
                fake.request.assert_called_once()
                fake.close.assert_called_once()
        fake = mock.Mock()
        fake.request.side_effect = TimeoutError("timeout")
        with mock.patch.object(readback, "_public_ipv4", return_value="93.184.216.34"):
            with mock.patch.object(readback, "PinnedHTTPSConnection", return_value=fake):
                with self.assertRaises(readback.ReadbackError):
                    readback.fetch_json("api.github.com", "/repos/example/sync/pulls/7", {})


if __name__ == "__main__":
    unittest.main()
