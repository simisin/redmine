# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline tests for the operator's bounded public HTTPS mirror fetch."""

from __future__ import annotations

import io
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tools import git_host_mirror_fetch as fetch
from tools import git_host_mirror_update as updater
from tools import git_host_sync_worker as worker


class GitHostMirrorFetchTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config_dir = self.root / "operator"
        self.config_dir.mkdir(mode=0o700)
        self.config_path = self.config_dir / "mirror.json"
        self.mirror = self.root / "mirror.git"
        self.work = self.root / "work"
        self._git("init", "--bare", "-q", str(self.mirror))
        self._git("init", "-q", str(self.work))
        self._git("config", "user.name", "Synthetic Test", cwd=self.work)
        self._git("config", "user.email", "synthetic@example.test", cwd=self.work)
        self._git("checkout", "-q", "-b", "main", cwd=self.work)
        (self.work / "file.txt").write_text("one\n", encoding="ascii")
        self._git("add", "file.txt", cwd=self.work)
        self._git("commit", "-qm", "one", cwd=self.work)
        self.first = self._git("rev-parse", "HEAD", cwd=self.work)
        self._git("remote", "add", "origin", str(self.mirror), cwd=self.work)
        self._git("push", "-q", "origin", "main", cwd=self.work)
        (self.work / "file.txt").write_text("two\n", encoding="ascii")
        self._git("commit", "-qam", "two", cwd=self.work)
        self.second = self._git("rev-parse", "HEAD", cwd=self.work)
        self._write_config()

    def _git(self, *args, cwd=None):
        result = subprocess.run(
            [str(worker.GIT), *args], cwd=cwd, check=True, capture_output=True,
            text=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )
        return result.stdout.strip()

    def _write_config(self, **changes):
        payload = {
            "version": 1,
            "mirror": str(self.mirror),
            "provider": "github",
            "remote_url": "https://github.com/example/repo.git",
            "ref": "refs/heads/main",
        }
        payload.update(changes)
        self.config_path.write_text(json.dumps(payload), encoding="utf-8")
        self.config_path.chmod(0o600)

    def _write_credential(self, **changes):
        self.credential_path = self.config_dir / "credential.json"
        payload = {
            "version": 1, "provider": "github",
            "remote_url": "https://github.com/example/repo.git",
            "username": "operator", "token": "synthetic-private-fetch-token",
        }
        payload.update(changes)
        self.credential_path.write_text(json.dumps(payload), encoding="utf-8")
        self.credential_path.chmod(0o600)

    def _write_public_gitlab_config(self, **changes):
        payload = {
            "version": 2,
            "mirror": str(self.mirror),
            "provider": "gitlab",
            "provider_instance": "gitlab.example.org",
            "remote_url": "https://gitlab.example.org/group/repo.git",
            "ref": "refs/heads/main",
        }
        payload.update(changes)
        self.config_path.write_text(json.dumps(payload), encoding="ascii")
        self.config_path.chmod(0o600)

    def _use_empty_mirror(self, name="empty", branch="main"):
        self.mirror = self.root / f"{name}.git"
        self._git("init", "--bare", "-q", f"--initial-branch={branch}", str(self.mirror))
        self._write_config()

    def test_automatic_fetch_refuses_unbootstrapped_mirror_before_dns(self):
        self._use_empty_mirror()
        with mock.patch.object(fetch, "_public_ipv4", side_effect=AssertionError("DNS called")):
            with self.assertRaisesRegex(worker.SyncError, "ref_missing"):
                fetch.fetch_and_advance(self.config_path, self.first, existing_head_required=True)

    def test_automatic_fetch_refuses_changed_mirror_path_or_inode_before_dns(self):
        pinned = fetch._mirror_binding(self.mirror)
        other = self.root / "other.git"
        self._git("init", "--bare", "-q", str(other))
        self._write_config(mirror=str(other))
        with mock.patch.object(fetch, "_public_ipv4", side_effect=AssertionError("DNS called")):
            with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
                fetch.fetch_and_advance(self.config_path, self.second, expected_mirror=pinned)

        self._write_config()
        old = self.root / "old.git"
        self.mirror.rename(old)
        self._git("init", "--bare", "-q", str(self.mirror))
        with mock.patch.object(fetch, "_public_ipv4", side_effect=AssertionError("DNS called")):
            with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
                fetch.fetch_and_advance(self.config_path, self.second, expected_mirror=pinned)

    def test_automatic_fetch_refuses_replaced_mirror_before_ref_update(self):
        pinned = fetch._mirror_binding(self.mirror)
        old = self.root / "old.git"

        def swap(*_args, **_kwargs):
            self.mirror.rename(old)
            self._git("init", "--bare", "-q", str(self.mirror))
            return self.second

        with mock.patch.object(fetch, "_public_ipv4", return_value="8.8.8.8"), \
                mock.patch.object(fetch, "_fetch_objects", side_effect=swap), \
                mock.patch.object(fetch, "_require_expected_on_fetched_branch"):
            with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
                fetch.fetch_and_advance(self.config_path, self.second, expected_mirror=pinned)
        self.assertEqual(self.first, self._git("rev-parse", "refs/heads/main", cwd=old))
        self.assertEqual("", self._git("for-each-ref", "--format=%(refname)", cwd=self.mirror))

    def test_auto_service_startup_pins_full_fetch_binding(self):
        self._write_credential()
        path = self.config_dir / "service.json"
        payload = {
            "version": 1, "fetch_config": str(self.config_path),
            "credential_config": str(self.credential_path),
            "mirror_path": str(self.mirror),
            "socket_path": str(self.root / "socket" / "operator.sock"),
            "peer_uid": os.geteuid() + 1, "socket_gid": os.getegid() or 1,
            "connection_id": 3, "repository_id": 2, "provider": "github",
            "ref": "refs/heads/main", "remote_url": "https://github.com/example/repo.git",
            "identity": "a" * 64,
        }
        path.write_text(json.dumps(payload), encoding="ascii")
        path.chmod(0o600)
        with mock.patch.object(fetch, "_socket_parent"):
            pinned = fetch.read_auto_service_config(path)
            self.assertEqual(fetch._mirror_binding(self.mirror), pinned.mirror_binding)
            payload["mirror_path"] = str(self.root / "other.git")
            path.write_text(json.dumps(payload), encoding="ascii")
            with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
                fetch.read_auto_service_config(path)

    def test_automatic_fetch_refuses_config_swap_inside_lock_and_before_ref_update(self):
        expected = fetch.read_config(self.config_path)
        mirror_identity = fetch._mirror_binding(self.mirror)
        original_lock = fetch.mirror_import_lock

        @contextmanager
        def changed_under_lock(mirror):
            with original_lock(mirror):
                self._write_config(remote_url="https://github.com/other/repo.git")
                yield

        with mock.patch.object(fetch, "mirror_import_lock", side_effect=changed_under_lock), \
                mock.patch.object(fetch, "_public_ipv4", side_effect=AssertionError("DNS called")):
            with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
                fetch.fetch_and_advance(
                    self.config_path, self.second, expected_mirror=mirror_identity,
                    expected_fetch_binding=expected,
                )

        self._write_config()

        def change_during_fetch(*_args, **_kwargs):
            self._write_config(remote_url="https://github.com/other/repo.git")
            return self.second

        with mock.patch.object(fetch, "_public_ipv4", return_value="8.8.8.8"), \
                mock.patch.object(fetch, "_fetch_objects", side_effect=change_during_fetch), \
                mock.patch.object(fetch, "_require_expected_on_fetched_branch"):
            with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
                fetch.fetch_and_advance(
                    self.config_path, self.second, expected_mirror=mirror_identity,
                    expected_fetch_binding=expected,
                )
        self.assertEqual(self.first, self._git("rev-parse", "refs/heads/main", cwd=self.mirror))

    def _offline_runner(self, *, host="github.com", dns=None, version=b"git version 2.53.0\n"):
        dns = dns or f"8.8.8.8 STREAM {host}\n"
        original = fetch.run_bounded
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if argv == [str(worker.GIT), "--version"]:
                return 0, version
            if argv[:2] == ["/usr/bin/getent", "ahostsv4"]:
                return 0, dns.encode("ascii")
            if "fetch" in argv:
                self.assertIn(f"http.curloptResolve={host}:443:8.8.8.8", argv)
                self.assertIn("protocol.allow=never", argv)
                self.assertIn("protocol.https.allow=always", argv)
                self.assertIn("core.hooksPath=/dev/null", argv)
                self.assertIn("http.followRedirects=false", argv)
                self.assertIn("http.proxy=", argv)
                self.assertIn("http.sslVerify=true", argv)
                self.assertIn("credential.helper=", argv)
                self.assertIn("--no-tags", argv)
                self.assertNotIn("--no-write-fetch-head", argv)
                self.assertIn("--no-recurse-submodules", argv)
                self.assertIn("--no-auto-maintenance", argv)
                self.assertEqual(fetch.MAX_FETCH_FILE_BYTES, kwargs["file_size_limit"])
                self.assertNotIn("HTTPS_PROXY", kwargs["env"])
                self.assertNotIn("ALL_PROXY", kwargs["env"])
                self.assertNotIn("GIT_CONFIG_COUNT", kwargs["env"])
                self.assertNotIn("GIT_CONFIG_KEY_0", kwargs["env"])
                self.assertNotIn("GIT_TRACE", kwargs["env"])
                self.assertEqual(os.devnull, kwargs["env"]["HOME"])
                self.assertEqual(os.devnull, kwargs["env"]["XDG_CONFIG_HOME"])
                self.assertEqual(os.devnull, kwargs["env"]["CURL_HOME"])
                self._git(
                    "-c", "core.hooksPath=/dev/null", f"--git-dir={self.mirror}",
                    "fetch", "-q", "--no-tags",
                    str(self.work), "refs/heads/main",
                )
                return 0, b""
            return original(argv, **kwargs)

        return run, calls

    def test_public_remote_shapes_and_url_rejections(self):
        for provider, url in (
            ("github", "https://github.com/example/repo.git"),
            ("gitlab", "https://gitlab.com/group/subgroup/repo.git"),
            ("bitbucket", "https://bitbucket.org/workspace/repo.git"),
            ("azure_devops", "https://dev.azure.com/example/project/_git/repo"),
        ):
            with self.subTest(provider=provider):
                self.assertEqual(fetch.HOSTS[provider], fetch._valid_remote(provider, url))
        for url in (
            "http://github.com/example/repo.git",
            "https://github.com:443/example/repo.git",
            "https://user:pass@github.com/example/repo.git",
            "https://github.com/example/repo.git?token=value",
            "https://github.com/example/%2e%2e/repo.git",
            "https://github.com/example/../repo.git",
            "https://127.0.0.1/example/repo.git",
            "https://github.com.evil.example/example/repo.git",
            "https://github.com/example//repo.git",
            "https://github.com/example/repo.git#fragment",
            "https://github.com/example/repo.git\n",
        ):
            with self.subTest(url=url):
                with self.assertRaisesRegex(worker.SyncError, "remote_unsafe"):
                    fetch._valid_remote("github", url)

    def test_public_gitlab_config_is_manual_v2_only_and_host_bound(self):
        self._write_public_gitlab_config()
        binding = (
            self.mirror, "gitlab", "https://gitlab.example.org/group/repo.git",
            "refs/heads/main",
        )
        self.assertEqual(binding, fetch.read_config(self.config_path, public_gitlab=True))
        with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
            fetch.read_config(self.config_path)
        for change in (
            {"provider_instance": "other.example.org"},
            {"provider_instance": "GITLAB.example.org"},
            {"provider_instance": "gitlab.example.org."},
            {"provider_instance": "127.0.0.1"},
            {"provider_instance": "xn--evil.example.org"},
            {"provider_instance": "gitlab.com"},
            {"provider_instance": "github.com", "remote_url": "https://github.com/group/repo.git"},
            {"provider_instance": "bitbucket.org", "remote_url": "https://bitbucket.org/group/repo.git"},
            {"provider_instance": "dev.azure.com", "remote_url": "https://dev.azure.com/group/repo.git"},
            {"provider": "github"},
            {"version": True},
            {"remote_url": "https://user@gitlab.example.org/group/repo.git"},
            {"remote_url": "https://gitlab.example.org:443/group/repo.git"},
            {"remote_url": "https://gitlab.example.org/group/%2e%2e/repo.git"},
            {"remote_url": "https://gitlab.example.org/group//repo.git"},
            {"remote_url": "https://gitlab.example.org/group/repo.git?x=1"},
        ):
            with self.subTest(change=change):
                self._write_public_gitlab_config(**change)
                with self.assertRaises(worker.SyncError), mock.patch.object(
                    fetch, "_public_instance_ipv4", side_effect=AssertionError("DNS called")
                ):
                    fetch.fetch_and_advance(self.config_path, self.second, public_gitlab=True)
        self._write_public_gitlab_config()

    def test_public_gitlab_rejects_private_bootstrap_and_credentials_before_read(self):
        self._write_public_gitlab_config()
        with mock.patch.object(fetch, "read_config", side_effect=AssertionError("config read")):
            with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
                fetch.fetch_and_advance(
                    self.config_path, self.second, public_gitlab=True,
                    credential_config=self.config_dir / "credential.json",
                )
        argv = ["fetch", "--public-gitlab", "--config", str(self.config_path),
                "--expected-sha", self.second]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(
            fetch, "read_config", side_effect=AssertionError("config read")
        ):
            self.assertEqual(2, fetch.main(private_bootstrap=True))
        result = subprocess.run(
            [sys.executable, "-c",
             "from tools import git_host_mirror_fetch as fetch; raise SystemExit(fetch.main(private_bootstrap=True))",
             *argv[1:]], cwd=Path(__file__).resolve().parents[1], capture_output=True,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(2, result.returncode)
        self.assertEqual(b"Mirror fetch refused: config_unavailable\n", result.stderr)

    def test_public_gitlab_cli_passes_explicit_manual_mode(self):
        self._write_public_gitlab_config()
        argv = ["fetch", "--public-gitlab", "--config", str(self.config_path),
                "--expected-sha", self.second]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(
            fetch, "fetch_and_advance", return_value=True,
        ) as run, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, fetch.main())
        run.assert_called_once_with(
            self.config_path, self.second, credential_config=None, public_gitlab=True,
        )
        self.assertEqual({"updated": True}, json.loads(output.getvalue()))

    def test_public_gitlab_config_cannot_enter_private_auto_service(self):
        self._write_public_gitlab_config()
        self._write_credential(
            provider="gitlab", remote_url="https://gitlab.com/group/repo.git",
        )
        path = self.config_dir / "service.json"
        payload = {
            "version": 1, "fetch_config": str(self.config_path),
            "credential_config": str(self.credential_path),
            "mirror_path": str(self.mirror),
            "socket_path": str(self.root / "socket" / "operator.sock"),
            "peer_uid": os.geteuid() + 1, "socket_gid": os.getegid() or 1,
            "connection_id": 3, "repository_id": 2, "provider": "gitlab",
            "ref": "refs/heads/main", "remote_url": "https://gitlab.com/group/repo.git",
            "identity": "a" * 64,
        }
        path.write_text(json.dumps(payload), encoding="ascii")
        path.chmod(0o600)
        with mock.patch.object(fetch, "_public_instance_ipv4", side_effect=AssertionError("DNS called")):
            with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
                fetch.read_auto_service_config(path)

    def test_public_gitlab_resolver_inspects_all_address_families(self):
        def resolve(rows):
            with mock.patch.object(fetch, "run_bounded", return_value=(0, json.dumps(rows).encode())) as run:
                try:
                    return fetch._public_instance_ipv4("gitlab.example.org")
                finally:
                    argv = run.call_args.args[0]
                    self.assertEqual("/usr/bin/python3", argv[0])
                    self.assertIn("socket.AF_UNSPEC", argv[4])
                    self.assertIn("socket.SOCK_STREAM", argv[4])
                    self.assertEqual("gitlab.example.org", argv[-1])
                    self.assertEqual(5, run.call_args.kwargs["timeout"])
                    self.assertEqual(8192, run.call_args.kwargs["output_limit"])

        self.assertEqual("8.8.8.8", resolve([[socket.AF_INET, "8.8.8.8"]]))
        self.assertEqual("8.8.8.8", resolve([
            [socket.AF_INET, "8.8.8.8"], [socket.AF_INET6, "2606:4700:4700::1111"],
        ]))
        for rows in (
            [[socket.AF_INET, "8.8.8.8"], [socket.AF_INET6, "fd00::1"]],
            [[socket.AF_INET, "8.8.8.8"], [socket.AF_INET6, "::1"]],
            [[socket.AF_INET, "8.8.8.8"], [socket.AF_INET6, "ff02::1"]],
            [[socket.AF_INET, "224.0.0.1"]],
            [[socket.AF_INET, "239.255.255.250"]],
            [[socket.AF_INET6, "ff0e::1"]],
            [[socket.AF_INET, "127.0.0.1"]],
            [[socket.AF_INET6, "2606:4700:4700::1111"]],
            [[socket.AF_UNIX, "8.8.8.8"]],
            [],
        ):
            with self.subTest(rows=rows), self.assertRaises(worker.SyncError):
                resolve(rows)

    def test_public_gitlab_resolver_faults_refuse_before_git_fetch(self):
        self._write_public_gitlab_config()
        oversized = [[socket.AF_INET, "8.8.8.8"]] * 65
        cases = (
            ("child_failed", (1, b"")),
            ("malformed_json", (0, b"{")),
            ("wrong_top_level", (0, b"{}")),
            ("malformed_row", (0, b"[[2]]")),
            ("wrong_family", (0, b'[["2","8.8.8.8"]]')),
            ("too_many_rows", (0, json.dumps(oversized).encode("ascii"))),
            ("oversized_output", (0, b" " * 8193 + b"[]")),
            ("multicast_a", (0, b'[[2,"224.0.0.1"]]')),
            ("mixed_multicast_aaaa", (0, b'[[2,"8.8.8.8"],[10,"ff02::1"]]')),
        )
        original = self._git("rev-parse", "refs/heads/main", cwd=self.mirror)
        for label, result in cases:
            with self.subTest(label=label), mock.patch.object(fetch, "_require_git_version"), \
                    mock.patch.object(fetch, "run_bounded", return_value=result), \
                    mock.patch.object(fetch, "_fetch_objects") as git_fetch:
                with self.assertRaises(worker.SyncError):
                    fetch.fetch_and_advance(self.config_path, self.second, public_gitlab=True)
                git_fetch.assert_not_called()
                self.assertEqual(original, self._git("rev-parse", "refs/heads/main", cwd=self.mirror))
        with mock.patch.object(fetch, "_require_git_version"), mock.patch.object(
            fetch, "run_bounded", side_effect=worker.SyncError("timeout"),
        ), mock.patch.object(fetch, "_fetch_objects") as git_fetch:
            with self.assertRaisesRegex(worker.SyncError, "timeout"):
                fetch.fetch_and_advance(self.config_path, self.second, public_gitlab=True)
            git_fetch.assert_not_called()
            self.assertEqual(original, self._git("rev-parse", "refs/heads/main", cwd=self.mirror))

    def test_public_gitlab_bootstrap_and_config_swap_are_fail_closed(self):
        self._use_empty_mirror("public-gitlab")
        self._write_public_gitlab_config()
        run, calls = self._offline_runner(host="gitlab.example.org")
        with mock.patch.object(fetch, "run_bounded", side_effect=run), mock.patch.object(
            fetch, "_public_instance_ipv4", return_value="8.8.8.8"
        ):
            self.assertTrue(fetch.fetch_and_advance(self.config_path, self.second, public_gitlab=True))
        self.assertEqual(self.second, self._git("rev-parse", "refs/heads/main", cwd=self.mirror))
        self.assertEqual(1, sum("fetch" in argv for argv, _ in calls))

        self._write_public_gitlab_config()
        with mock.patch.object(fetch, "_public_instance_ipv4", side_effect=AssertionError("DNS called")):
            self.assertFalse(fetch.fetch_and_advance(self.config_path, self.second, public_gitlab=True))

        original_lock = fetch.mirror_import_lock

        @contextmanager
        def changed_under_lock(mirror):
            with original_lock(mirror):
                self._write_public_gitlab_config(remote_url="https://gitlab.example.org/group/other.git")
                yield

        with mock.patch.object(fetch, "mirror_import_lock", side_effect=changed_under_lock), \
                mock.patch.object(fetch, "_public_instance_ipv4", side_effect=AssertionError("DNS called")):
            with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
                fetch.fetch_and_advance(self.config_path, self.first, public_gitlab=True)

        self._write_public_gitlab_config()
        initial = self._git("rev-parse", "refs/heads/main", cwd=self.mirror)

        def changed_fetch(*_args, **_kwargs):
            self._write_public_gitlab_config(remote_url="https://gitlab.example.org/group/other.git")
            return self.second

        with mock.patch.object(fetch, "_public_instance_ipv4", return_value="8.8.8.8"), \
                mock.patch.object(fetch, "_fetch_objects", side_effect=changed_fetch), \
                mock.patch.object(fetch, "_require_expected_on_fetched_branch"):
            with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
                fetch.fetch_and_advance(self.config_path, self.first, public_gitlab=True)
        self.assertEqual(initial, self._git("rev-parse", "refs/heads/main", cwd=self.mirror))

    def test_public_gitlab_refuses_mirror_inode_swap_before_head_update(self):
        self._write_public_gitlab_config()
        old = self.root / "old-public.git"

        def swapped_fetch(*_args, **_kwargs):
            self.mirror.rename(old)
            self._git("init", "--bare", "-q", str(self.mirror))
            return self.second

        with mock.patch.object(fetch, "_public_instance_ipv4", return_value="8.8.8.8"), \
                mock.patch.object(fetch, "_fetch_objects", side_effect=swapped_fetch), \
                mock.patch.object(fetch, "_require_expected_on_fetched_branch"):
            with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
                fetch.fetch_and_advance(self.config_path, self.second, public_gitlab=True)
        self.assertEqual(self.first, self._git("rev-parse", "refs/heads/main", cwd=old))
        self.assertEqual("", self._git("for-each-ref", "--format=%(refname)", cwd=self.mirror))

    def test_public_gitlab_config_binding_drift_refuses_each_phase(self):
        self._write_public_gitlab_config()
        other_mirror = self.root / "other-public.git"
        self._git("init", "--bare", "-q", str(other_mirror))
        changes = (
            ("remote", {"remote_url": "https://gitlab.example.org/group/other.git"}),
            ("host", {"provider_instance": "other.example.org",
                      "remote_url": "https://other.example.org/group/repo.git"}),
            ("ref", {"ref": "refs/heads/other"}),
            ("mirror", {"mirror": str(other_mirror)}),
        )
        original = self._git("rev-parse", "refs/heads/main", cwd=self.mirror)
        original_lock = fetch.mirror_import_lock
        for label, change in changes:
            with self.subTest(phase="under_lock", field=label):
                self._write_public_gitlab_config()

                @contextmanager
                def changed_under_lock(mirror):
                    with original_lock(mirror):
                        self._write_public_gitlab_config(**change)
                        yield

                with mock.patch.object(fetch, "mirror_import_lock", side_effect=changed_under_lock), \
                        mock.patch.object(fetch, "_public_instance_ipv4", side_effect=AssertionError("DNS called")), \
                        mock.patch.object(fetch, "_fetch_objects") as git_fetch:
                    with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
                        fetch.fetch_and_advance(self.config_path, self.second, public_gitlab=True)
                    git_fetch.assert_not_called()
                    self.assertEqual(original, self._git("rev-parse", "refs/heads/main", cwd=self.mirror))

            with self.subTest(phase="after_fetch", field=label):
                self._write_public_gitlab_config()

                def changed_after_fetch(*_args, **_kwargs):
                    self._write_public_gitlab_config(**change)
                    return self.second

                with mock.patch.object(fetch, "_public_instance_ipv4", return_value="8.8.8.8"), \
                        mock.patch.object(fetch, "_fetch_objects", side_effect=changed_after_fetch) as git_fetch, \
                        mock.patch.object(fetch, "_require_expected_on_fetched_branch"):
                    with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
                        fetch.fetch_and_advance(self.config_path, self.second, public_gitlab=True)
                    git_fetch.assert_called_once()
                    self.assertEqual(original, self._git("rev-parse", "refs/heads/main", cwd=self.mirror))

    def test_real_git_tls_refuses_redirect_and_dumb_http_alternate(self):
        cert = self.root / "fixture.crt"
        key = self.root / "fixture.key"
        subprocess.run(
            ["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", str(key), "-out", str(cert), "-days", "1",
             "-subj", "/CN=gitlab.example.org",
             "-addext", "subjectAltName=DNS:gitlab.example.org,IP:127.0.0.1"],
            check=True, capture_output=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )
        key.chmod(0o600)
        cert.chmod(0o600)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)

        class Listener(ThreadingHTTPServer):
            def __init__(self, handler):
                super().__init__(("127.0.0.1", 0), handler)
                self.paths = []
                self.connections = 0

            def get_request(self):
                connection, address = super().get_request()
                self.connections += 1
                try:
                    return context.wrap_socket(connection, server_side=True), address
                except ssl.SSLError:
                    connection.close()
                    raise

        class OtherHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.paths.append(self.path)
                self.send_response(404)
                self.end_headers()

            def log_message(self, *_args):
                pass

        with Listener(OtherHandler) as other:
            other_thread = threading.Thread(target=other.serve_forever, daemon=True)
            other_thread.start()

            def exercise(mode):
                class SourceHandler(BaseHTTPRequestHandler):
                    def do_GET(self):
                        self.server.paths.append(self.path)
                        if mode == "redirect":
                            self.send_response(302)
                            self.send_header("Location", f"https://127.0.0.1:{other.server_port}/repo.git/info/refs?service=git-upload-pack")
                            # Complete the response before TLS close so older Git can follow it.
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                        elif self.path.startswith("/group/repo.git/info/refs"):
                            body = f"{self.server.test_sha}\trefs/heads/main\n".encode("ascii")
                            self.send_response(200)
                            self.send_header("Content-Type", "text/plain")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                        elif self.path.endswith("/objects/info/http-alternates"):
                            body = f"https://127.0.0.1:{other.server_port}/repo.git/objects\n".encode("ascii")
                            self.send_response(200)
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                        else:
                            self.send_response(404)
                            self.end_headers()

                    def log_message(self, *_args):
                        pass

                with Listener(SourceHandler) as source:
                    source.test_sha = self.second
                    source_thread = threading.Thread(target=source.serve_forever, daemon=True)
                    source_thread.start()
                    self.addCleanup(source_thread.join, timeout=5)
                    self.addCleanup(source.shutdown)
                    captured = []

                    def capture(argv, **_kwargs):
                        captured.append(argv)
                        return 1, b""

                    with mock.patch.object(fetch, "run_bounded", side_effect=capture):
                        with self.assertRaises(worker.SyncError):
                            fetch._fetch_objects(
                                self.mirror, "https://gitlab.example.org/group/repo.git",
                                "refs/heads/main", "gitlab.example.org", "127.0.0.1",
                            )
                    self.assertEqual(1, len(captured))
                    self.assertEqual(1, sum("http.curloptResolve=" in item for item in captured[0]))
                    argv = [
                        item.replace("gitlab.example.org:443:127.0.0.1",
                                     f"gitlab.example.org:{source.server_port}:127.0.0.1")
                        .replace("https://gitlab.example.org/group/repo.git",
                                 f"https://gitlab.example.org:{source.server_port}/group/repo.git")
                        for item in captured[0]
                    ]
                    argv[argv.index(f"--git-dir={self.mirror}"):argv.index(f"--git-dir={self.mirror}")] = [
                        "-c", f"http.sslCAInfo={cert}",
                    ]

                    def git_fetch(command):
                        result = subprocess.run(
                            command, capture_output=True, timeout=15, env=fetch._fetch_environment(),
                        )
                        return result.returncode

                    before = self._git("rev-parse", "refs/heads/main", cwd=self.mirror)
                    self.assertNotEqual(0, git_fetch(argv))
                    self.assertTrue(source.paths)
                    if mode == "alternate":
                        self.assertTrue(any("objects/info/http-alternates" in path for path in source.paths))
                    self.assertEqual([], other.paths)
                    self.assertEqual(0, other.connections)
                    self.assertEqual(before, self._git("rev-parse", "refs/heads/main", cwd=self.mirror))
                    control = [item.replace("http.followRedirects=false", "http.followRedirects=true") for item in argv]
                    git_fetch(control)
                    self.assertTrue(other.paths)
                    self.assertGreater(other.connections, 0)
                    source.shutdown()
                    source_thread.join(timeout=5)

            try:
                exercise("redirect")
                other.paths.clear()
                other.connections = 0
                exercise("alternate")
            finally:
                other.shutdown()
                other_thread.join(timeout=5)

    def test_operator_config_requires_owner_only_file_and_canonical_binding(self):
        self.assertEqual(
            (self.mirror, "github", "https://github.com/example/repo.git", "refs/heads/main"),
            fetch.read_config(self.config_path),
        )
        self.config_path.chmod(0o644)
        with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
            fetch.read_config(self.config_path)
        self.config_path.chmod(0o600)
        self._write_config(remote_url="https://github.com:443/example/repo.git")
        with self.assertRaisesRegex(worker.SyncError, "remote_unsafe"):
            fetch.read_config(self.config_path)
        self._write_config(version=True)
        with self.assertRaisesRegex(worker.SyncError, "config_unavailable"):
            fetch.read_config(self.config_path)

    def test_fetches_objects_without_remote_write_or_unverified_ref_update(self):
        hook = self.mirror / "hooks" / "reference-transaction"
        hook.write_text("#!/bin/sh\nexit 99\n", encoding="ascii")
        hook.chmod(0o700)
        run, calls = self._offline_runner()
        with mock.patch.object(fetch, "run_bounded", side_effect=run), mock.patch.dict(
            os.environ, {
                "HTTPS_PROXY": "http://127.0.0.1:8080",
                "ALL_PROXY": "socks5://127.0.0.1:1080",
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "url.https://invalid.example/.insteadOf",
                "GIT_TRACE": "1",
                "HOME": str(self.root),
                "XDG_CONFIG_HOME": str(self.root),
                "CURL_HOME": str(self.root),
            }
        ):
            self.assertTrue(fetch.fetch_and_advance(self.config_path, self.second))
        self.assertEqual(self.second, self._git(f"--git-dir={self.mirror}", "rev-parse", "refs/heads/main"))
        self.assertFalse((self.mirror / "FETCH_HEAD").exists())
        self.assertEqual(1, sum("fetch" in argv for argv, _ in calls))
        with mock.patch.object(fetch, "run_bounded", side_effect=run):
            self.assertFalse(fetch.fetch_and_advance(self.config_path, self.second))
        self.assertEqual(1, sum("fetch" in argv for argv, _ in calls))

    def test_bootstraps_exact_first_head_on_each_public_host(self):
        for provider, url, host in (
            ("github", "https://github.com/example/repo.git", "github.com"),
            ("gitlab", "https://gitlab.com/group/repo.git", "gitlab.com"),
            ("bitbucket", "https://bitbucket.org/workspace/repo.git", "bitbucket.org"),
            ("azure_devops", "https://dev.azure.com/example/project/_git/repo", "dev.azure.com"),
        ):
            with self.subTest(provider=provider):
                self._use_empty_mirror(provider)
                self._write_config(provider=provider, remote_url=url)
                hook = self.mirror / "hooks" / "reference-transaction"
                hook.write_text("#!/bin/sh\nexit 99\n", encoding="ascii")
                hook.chmod(0o700)
                run, calls = self._offline_runner(host=host)
                with mock.patch.object(fetch, "run_bounded", side_effect=run):
                    self.assertTrue(fetch.fetch_and_advance(self.config_path, self.second))
                    self.assertFalse(fetch.fetch_and_advance(self.config_path, self.second))
                self.assertEqual(self.second, self._git(f"--git-dir={self.mirror}", "rev-parse", "refs/heads/main"))
                self.assertEqual("refs/heads/main", self._git(f"--git-dir={self.mirror}", "symbolic-ref", "HEAD"))
                self.assertEqual("refs/heads/main", self._git(f"--git-dir={self.mirror}", "for-each-ref", "--format=%(refname)"))
                worker.LocalGit().verify_push(self.mirror, "refs/heads/main", self.second, before=self.first)
                self.assertFalse((self.mirror / "FETCH_HEAD").exists())
                self.assertEqual(1, sum("fetch" in argv for argv, _ in calls))

    def test_bootstrap_rejects_stale_expected_sha_without_creating_a_ref(self):
        self._use_empty_mirror()
        run, _ = self._offline_runner()
        with mock.patch.object(fetch, "run_bounded", side_effect=run):
            with self.assertRaisesRegex(worker.SyncError, "head_mismatch"):
                fetch.fetch_and_advance(self.config_path, self.first)
            with self.assertRaisesRegex(worker.SyncError, "commit_missing"):
                fetch.fetch_and_advance(self.config_path, "f" * 40)
        self.assertEqual("", self._git(f"--git-dir={self.mirror}", "for-each-ref", "--format=%(refname)"))
        self.assertFalse((self.mirror / "FETCH_HEAD").exists())

    def test_bootstrap_rechecks_refs_after_fetch(self):
        self._use_empty_mirror()
        run, _ = self._offline_runner()

        def intervening_ref(argv, **kwargs):
            result = run(argv, **kwargs)
            if "fetch" in argv:
                self._git(f"--git-dir={self.mirror}", "update-ref", "refs/heads/main", self.first)
            return result

        with mock.patch.object(fetch, "run_bounded", side_effect=intervening_ref):
            with self.assertRaisesRegex(worker.SyncError, "ref_missing"):
                fetch.fetch_and_advance(self.config_path, self.second)
        self.assertEqual(self.first, self._git(f"--git-dir={self.mirror}", "rev-parse", "refs/heads/main"))
        self.assertFalse((self.mirror / "FETCH_HEAD").exists())

    def test_bootstrap_fetch_failure_creates_no_ref(self):
        self._use_empty_mirror()
        original = fetch.run_bounded

        def run(argv, **kwargs):
            if argv == [str(worker.GIT), "--version"]:
                return 0, b"git version 2.53.0\n"
            if argv[:2] == ["/usr/bin/getent", "ahostsv4"]:
                return 0, b"8.8.8.8 STREAM github.com\n"
            if "fetch" in argv:
                return 128, b""
            return original(argv, **kwargs)

        with mock.patch.object(fetch, "run_bounded", side_effect=run):
            with self.assertRaisesRegex(worker.SyncError, "fetch_failed"):
                fetch.fetch_and_advance(self.config_path, self.second)
        self.assertEqual("", self._git(f"--git-dir={self.mirror}", "for-each-ref", "--format=%(refname)"))
        self.assertFalse((self.mirror / "FETCH_HEAD").exists())

    def test_bootstrap_ref_and_head_guards_run_before_network(self):
        for kind in ("tag", "other_branch", "wrong_head"):
            with self.subTest(kind=kind):
                self._use_empty_mirror(kind, branch="other" if kind == "wrong_head" else "main")
                if kind == "tag":
                    self._git(f"--git-dir={self.mirror}", "fetch", "-q", "--no-write-fetch-head", str(self.work), "refs/heads/main")
                    self._git(f"--git-dir={self.mirror}", "update-ref", "refs/tags/other", self.first)
                elif kind == "other_branch":
                    self._git(f"--git-dir={self.mirror}", "fetch", "-q", "--no-write-fetch-head", str(self.work), "refs/heads/main")
                    self._git(f"--git-dir={self.mirror}", "update-ref", "refs/heads/other", self.first)
                run, calls = self._offline_runner()
                with mock.patch.object(fetch, "run_bounded", side_effect=run):
                    with self.assertRaisesRegex(worker.SyncError, "ref_missing"):
                        fetch.fetch_and_advance(self.config_path, self.second)
                self.assertNotIn("refs/heads/main", self._git(f"--git-dir={self.mirror}", "for-each-ref", "--format=%(refname)"))
                self.assertFalse(any("fetch" in argv for argv, _ in calls))

    def test_bootstrap_lock_and_capacity_refuse_without_creating_a_ref(self):
        self._use_empty_mirror()
        run, calls = self._offline_runner()
        with worker.mirror_import_lock(self.mirror):
            with mock.patch.object(fetch, "run_bounded", side_effect=run):
                with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
                    fetch.fetch_and_advance(self.config_path, self.second)
        self.assertFalse(any("fetch" in argv for argv, _ in calls))
        with mock.patch.object(fetch, "run_bounded", side_effect=run), mock.patch.object(updater, "MAX_COMMITS", 1):
            with self.assertRaisesRegex(worker.SyncError, "capacity_exceeded"):
                fetch.fetch_and_advance(self.config_path, self.second)
        self.assertEqual("", self._git(f"--git-dir={self.mirror}", "for-each-ref", "--format=%(refname)"))
        self.assertFalse((self.mirror / "FETCH_HEAD").exists())

    def test_rejects_configured_include_hooks_filters_and_transport_overrides(self):
        for name, value in (
            ("include.path", "/tmp/other.gitconfig"),
            ("includeIf.gitdir:*.path", "/tmp/other.gitconfig"),
            ("core.hooksPath", "/tmp/hooks"),
            ("filter.external.smudge", "/usr/bin/true"),
            ("http.proxy", "http://127.0.0.1:8080"),
            ("remote.origin.url", "https://invalid.example/repo.git"),
        ):
            with self.subTest(name=name):
                self._git(f"--git-dir={self.mirror}", "config", name, value)
                run, calls = self._offline_runner()
                try:
                    with mock.patch.object(fetch, "run_bounded", side_effect=run):
                        with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
                            fetch.fetch_and_advance(self.config_path, self.second)
                    self.assertFalse(any("fetch" in argv for argv, _ in calls))
                finally:
                    self._git(f"--git-dir={self.mirror}", "config", "--unset", name)

    def test_failed_fetch_does_not_advance_head(self):
        original = fetch.run_bounded

        def run(argv, **kwargs):
            if argv == [str(worker.GIT), "--version"]:
                return 0, b"git version 2.53.0\n"
            if argv[:2] == ["/usr/bin/getent", "ahostsv4"]:
                return 0, b"8.8.8.8 STREAM github.com\n"
            if "fetch" in argv:
                return 128, b""
            return original(argv, **kwargs)

        with mock.patch.object(fetch, "run_bounded", side_effect=run):
            with self.assertRaisesRegex(worker.SyncError, "fetch_failed"):
                fetch.fetch_and_advance(self.config_path, self.second)
        self.assertEqual(self.first, self._git(f"--git-dir={self.mirror}", "rev-parse", "refs/heads/main"))

    def test_stale_fetch_head_is_replaced_and_unsafe_residue_is_rejected(self):
        (self.mirror / "FETCH_HEAD").write_text("stale\n", encoding="ascii")
        run, _ = self._offline_runner()
        with mock.patch.object(fetch, "run_bounded", side_effect=run):
            self.assertTrue(fetch.fetch_and_advance(self.config_path, self.second))
        self.assertFalse((self.mirror / "FETCH_HEAD").exists())

        (self.mirror / "FETCH_HEAD").symlink_to(self.config_path)
        with mock.patch.object(fetch, "run_bounded", side_effect=run):
            with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
                fetch._fetch_objects(
                    self.mirror, "https://github.com/example/repo.git",
                    "refs/heads/main", "github.com", "8.8.8.8",
                )

    def test_rejects_expected_commit_not_on_fetched_remote_branch(self):
        self._git(
            f"--git-dir={self.mirror}", "fetch", "-q", "--no-tags",
            "--no-write-fetch-head", str(self.work), "refs/heads/main",
        )
        self._git("checkout", "-q", "--orphan", "rewritten", cwd=self.work)
        self._git("rm", "-q", "--cached", "file.txt", cwd=self.work)
        (self.work / "file.txt").write_text("rewritten\n", encoding="ascii")
        self._git("add", "file.txt", cwd=self.work)
        self._git("commit", "-qm", "rewritten", cwd=self.work)
        rewritten = self._git("rev-parse", "HEAD", cwd=self.work)
        self._git("branch", "-f", "main", rewritten, cwd=self.work)
        run, _ = self._offline_runner()
        with mock.patch.object(fetch, "run_bounded", side_effect=run):
            with self.assertRaisesRegex(worker.SyncError, "not_ancestor"):
                fetch.fetch_and_advance(self.config_path, self.second)
        self.assertEqual(self.first, self._git(f"--git-dir={self.mirror}", "rev-parse", "refs/heads/main"))
        self.assertFalse((self.mirror / "FETCH_HEAD").exists())

    def test_rejects_private_dns_and_old_git_before_fetch(self):
        for kwargs, expected in (
            ({"dns": "127.0.0.1 STREAM github.com\n"}, "remote_unsafe"),
            ({"dns": "8.8.8.8 STREAM github.com\n10.0.0.1 STREAM github.com\n"}, "remote_unsafe"),
            ({"version": b"git version 2.36.3\n"}, "git_version"),
        ):
            with self.subTest(expected=expected):
                run, calls = self._offline_runner(**kwargs)
                with mock.patch.object(fetch, "run_bounded", side_effect=run):
                    with self.assertRaisesRegex(worker.SyncError, expected):
                        fetch.fetch_and_advance(self.config_path, self.second)
                self.assertFalse(any("fetch" in argv for argv, _ in calls))
        self.assertEqual(self.first, self._git(f"--git-dir={self.mirror}", "rev-parse", "refs/heads/main"))

    def test_rejects_git_url_rewrites_and_lock_contention_before_network(self):
        self._git(
            f"--git-dir={self.mirror}", "config", "url.https://evil.example/.insteadOf",
            "https://github.com/",
        )
        run, calls = self._offline_runner()
        with mock.patch.object(fetch, "run_bounded", side_effect=run):
            with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
                fetch.fetch_and_advance(self.config_path, self.second)
        self.assertFalse(any("fetch" in argv for argv, _ in calls))
        self._git(f"--git-dir={self.mirror}", "config", "--unset", "url.https://evil.example/.insteadOf")
        with worker.mirror_import_lock(self.mirror):
            with mock.patch.object(fetch, "run_bounded", side_effect=run):
                with self.assertRaisesRegex(worker.SyncError, "mirror_unavailable"):
                    fetch.fetch_and_advance(self.config_path, self.second)

    def test_rejects_force_rewrite_after_object_fetch(self):
        self._git("checkout", "-q", "--orphan", "rewritten", cwd=self.work)
        self._git("rm", "-q", "--cached", "file.txt", cwd=self.work)
        (self.work / "file.txt").write_text("rewritten\n", encoding="ascii")
        self._git("add", "file.txt", cwd=self.work)
        self._git("commit", "-qm", "rewritten", cwd=self.work)
        rewritten = self._git("rev-parse", "HEAD", cwd=self.work)
        self._git("branch", "-f", "main", rewritten, cwd=self.work)
        run, _ = self._offline_runner()
        with mock.patch.object(fetch, "run_bounded", side_effect=run):
            with self.assertRaisesRegex(worker.SyncError, "not_ancestor"):
                fetch.fetch_and_advance(self.config_path, rewritten)
        self.assertEqual(self.first, self._git(f"--git-dir={self.mirror}", "rev-parse", "refs/heads/main"))

    def test_file_size_limit_is_enforced_by_bounded_runner(self):
        output = self.root / "oversize.bin"
        script = "import pathlib,sys;pathlib.Path(sys.argv[1]).write_bytes(b'x'*1000000)"
        code, _ = worker.run_bounded(
            [sys.executable, "-c", script, str(output)], timeout=5,
            output_limit=100, memory_limit=128 * 1024**2,
            file_size_limit=65536, failure_code="fetch_failed",
        )
        self.assertNotEqual(0, code)
        self.assertLessEqual(output.stat().st_size, 65536)

    def test_private_fetch_uses_one_fixed_helper_without_exposing_token(self):
        self._write_credential()
        run, calls = self._offline_runner()
        with mock.patch.object(fetch.credentials, "require_trusted_sources"), mock.patch.object(
            fetch.credentials, "require_trusted_helper"
        ), mock.patch.object(
            fetch, "run_bounded", side_effect=run,
        ), mock.patch.dict(os.environ, {
            "HTTPS_PROXY": "http://127.0.0.1:8080", "GIT_TRACE": "1",
            "REDMINE_GIT_FETCH_CREDENTIAL_PATH": "/wrong/file",
        }):
            self.assertTrue(fetch.fetch_and_advance(
                self.config_path, self.second, credential_config=self.credential_path,
            ))
        fetch_calls = [(argv, options) for argv, options in calls if "fetch" in argv]
        self.assertEqual(1, len(fetch_calls))
        argv, options = fetch_calls[0]
        helper_option = [value for value in argv if value.startswith("credential.helper=")]
        self.assertEqual(2, len(helper_option))
        self.assertEqual("credential.helper=", helper_option[0])
        self.assertEqual(
            f"credential.helper={fetch.credentials.__file__}", helper_option[1],
        )
        self.assertIn("credential.useHttpPath=true", argv)
        self.assertIn("http.extraHeader=", argv)
        self.assertNotIn("synthetic-private-fetch-token", repr(argv) + repr(options["env"]))
        self.assertEqual(str(self.credential_path), options["env"]["REDMINE_GIT_FETCH_CREDENTIAL_PATH"])
        self.assertNotIn("GIT_TRACE", options["env"])
        self.assertNotIn("HTTPS_PROXY", options["env"])
        self.assertEqual(self.second, self._git(f"--git-dir={self.mirror}", "rev-parse", "refs/heads/main"))
        with mock.patch.object(fetch.credentials, "require_trusted_sources"), mock.patch.object(
            fetch.credentials, "require_trusted_helper"
        ):
            self.assertFalse(fetch.fetch_and_advance(
                self.config_path, self.second, credential_config=self.credential_path,
            ))

    def test_private_fetch_rejects_credential_rotation_before_ref_update(self):
        self._write_credential()
        run, _ = self._offline_runner()

        def changed_during_fetch(argv, **kwargs):
            result = run(argv, **kwargs)
            if "fetch" in argv:
                self.credential_path.rename(self.config_dir / "old-credential.json")
                self._write_credential(token="replacement-synthetic-token")
            return result

        with mock.patch.object(fetch.credentials, "require_trusted_sources"), mock.patch.object(
            fetch.credentials, "require_trusted_helper"
        ), mock.patch.object(
            fetch, "run_bounded", side_effect=changed_during_fetch,
        ):
            with self.assertRaisesRegex(worker.SyncError, "credential_unavailable"):
                fetch.fetch_and_advance(self.config_path, self.second, credential_config=self.credential_path)
        self.assertEqual(self.first, self._git(f"--git-dir={self.mirror}", "rev-parse", "refs/heads/main"))

    def test_private_fetch_refuses_untrusted_helper_before_network(self):
        self._write_credential()
        run, calls = self._offline_runner()
        with mock.patch.object(fetch, "run_bounded", side_effect=run):
            with self.assertRaisesRegex(worker.SyncError, "helper_unavailable"):
                fetch.fetch_and_advance(self.config_path, self.second, credential_config=self.credential_path)
        self.assertFalse(any("fetch" in argv for argv, _ in calls))


if __name__ == "__main__":
    unittest.main()
