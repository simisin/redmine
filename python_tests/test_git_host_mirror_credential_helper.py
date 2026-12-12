# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline checks for repository-bound private Git credentials."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import git_host_mirror_credential_helper as helper


TOKEN = "synthetic-private-git-token"
HOSTS = (
    ("github", "https://github.com/example/repo.git"),
    ("gitlab", "https://gitlab.com/group/repo.git"),
    ("bitbucket", "https://bitbucket.org/workspace/repo.git"),
    ("azure_devops", "https://dev.azure.com/example/project/_git/repo"),
)


class PrivateCredentialTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.secret_dir = self.root / "operator-secrets"
        self.secret_dir.mkdir(mode=0o700)
        self.secret = self.secret_dir / "credential.json"
        self.mirror = self.root / "mirror.git"
        self._write("github", HOSTS[0][1])

    def _write(self, base_provider, base_remote, **changes):
        data = {
            "version": 1, "provider": base_provider, "remote_url": base_remote,
            "username": "operator", "token": TOKEN,
        }
        data.update(changes)
        self.secret.write_text(json.dumps(data), encoding="utf-8")
        self.secret.chmod(0o600)

    def _snapshot(self, provider="github", remote=HOSTS[0][1]):
        return helper.read_credential(self.secret, provider, remote, self.mirror)[0]

    def _serve(self, context, provider="github", remote=HOSTS[0][1]):
        snapshot = self._snapshot(provider, remote)
        with mock.patch.object(helper, "require_isolated_runtime"), mock.patch.object(
            helper, "require_trusted_helper"
        ), mock.patch.dict(
            os.environ, snapshot.environment(self.mirror), clear=True,
        ):
            return helper.serve("get", context)

    def test_exact_host_path_for_four_providers(self):
        for provider, remote in HOSTS:
            with self.subTest(provider=provider):
                self._write(provider, remote)
                host = remote.split("/")[2]
                path = remote.split(host + "/", 1)[1]
                result = self._serve(
                    f"protocol=https\nhost={host}\npath={path}\n\n".encode(),
                    provider, remote,
                )
                self.assertEqual(f"username=operator\npassword={TOKEN}\n\n".encode(), result)
                challenged = (
                    f"capability[]=authtype\ncapability[]=state\nprotocol=https\n"
                    f"host={host}\npath={path}\nwwwauth[]=Basic realm=\"Synthetic Git\"\n"
                ).encode()
                self.assertEqual(result, self._serve(challenged, provider, remote))
                self.assertEqual(b"", helper.serve("store", b""))
                self.assertEqual(b"", helper.serve("erase", b""))

    def test_other_repository_or_protocol_never_receives_token(self):
        for context in (
            b"protocol=http\nhost=github.com\npath=example/repo.git\n\n",
            b"protocol=https\nhost=evil.example\npath=example/repo.git\n\n",
            b"protocol=https\nhost=github.com\npath=other/repo.git\n\n",
            b"protocol=https\nhost=github.com\n\n",
            b"protocol=https\nhost=github.com\npath=example/repo.git\nusername=someone-else\n\n",
            b"protocol=https\nhost=github.com\npath=example/repo.git\nextra=value\n\n",
            b"protocol=https\nhost=github.com\npath=example/repo.git\npath=example/repo.git\n\n",
            b"protocol=https\r\nhost=github.com\npath=example/repo.git\n\n",
            b"protocol=https\nhost=github.com\npath=example/repo.git\n\nextra=value\n",
        ):
            with self.subTest(context=context):
                with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
                    self._serve(context)

    def test_file_mode_schema_and_binding_rejections(self):
        self.secret.chmod(0o644)
        with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
            self._snapshot()
        self.secret.chmod(0o600)
        for changes in (
            {"version": True}, {"provider": []}, {"token": "bad\nvalue"},
            {"username": "bad:name"}, {"remote_url": HOSTS[1][1]},
        ):
            with self.subTest(changes=changes):
                self._write("github", HOSTS[0][1], **changes)
                with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
                    self._snapshot()
        self.secret.write_text(
            '{"version":1,"version":1,"provider":"github","remote_url":'
            '"https://github.com/example/repo.git","username":"operator","token":"x"}',
            encoding="ascii",
        )
        with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
            self._snapshot()

    def test_file_swap_and_environment_substitution_are_rejected(self):
        snapshot = self._snapshot()
        context = b"protocol=https\nhost=github.com\npath=example/repo.git\n\n"
        with mock.patch.object(helper, "require_isolated_runtime"), mock.patch.object(
            helper, "require_trusted_helper"
        ), mock.patch.dict(
            os.environ, snapshot.environment(self.mirror), clear=True,
        ):
            self.secret.rename(self.secret_dir / "old.json")
            self._write("github", HOSTS[0][1])
            with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
                helper.serve("get", context)
        snapshot = self._snapshot()
        hostile = snapshot.environment(self.mirror)
        hostile[helper.ENV_PREFIX + "REMOTE"] = HOSTS[1][1]
        with mock.patch.object(helper, "require_isolated_runtime"), mock.patch.object(
            helper, "require_trusted_helper"
        ), mock.patch.dict(
            os.environ, hostile, clear=True,
        ):
            with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
                helper.serve("get", context)

    def test_secret_symlinks_hardlinks_and_open_parent_are_rejected(self):
        self.secret_dir.chmod(0o755)
        with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
            self._snapshot()
        self.secret_dir.chmod(0o700)
        hardlink = self.secret_dir / "hardlink.json"
        os.link(self.secret, hardlink)
        with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
            self._snapshot()
        hardlink.unlink()
        original = self.secret_dir / "original.json"
        self.secret.rename(original)
        self.secret.symlink_to(original)
        with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
            self._snapshot()

    def test_worktrees_bare_mirrors_and_gitignored_secrets_are_rejected(self):
        worktree = self.root / "worktree"
        worktree.mkdir()
        (worktree / ".git").mkdir()
        nested = worktree / "ignored"
        nested.mkdir(mode=0o700)
        target = nested / "secret.json"
        target.write_bytes(self.secret.read_bytes())
        target.chmod(0o600)
        with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
            helper.read_credential(target, "github", HOSTS[0][1], self.mirror)
        (worktree / ".git").rmdir()
        (worktree / ".git").write_text("gitdir: elsewhere\n", encoding="ascii")
        with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
            helper.read_credential(target, "github", HOSTS[0][1], self.mirror)
        bare = self.root / "bare.git"
        bare.mkdir()
        for name in ("HEAD", "objects", "refs"):
            path = bare / name
            path.mkdir() if name != "HEAD" else path.write_text("ref: refs/heads/main\n")
        bare_secrets = bare / "secrets"
        bare_secrets.mkdir(mode=0o700)
        bare_file = bare_secrets / "secret.json"
        bare_file.write_bytes(self.secret.read_bytes())
        bare_file.chmod(0o600)
        with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
            helper.read_credential(bare_file, "github", HOSTS[0][1], self.mirror)
        with self.assertRaisesRegex(helper.CredentialError, "credential_unavailable"):
            helper.read_credential(self.secret, "github", HOSTS[0][1], self.root)

    def test_actual_git_credential_fill_protocol_with_test_only_shim(self):
        shim = self.root / "test-helper"
        source = Path(__file__).resolve().parents[1]
        shim.write_text(
            "#!/usr/bin/python3\n"
            "import sys\n"
            f"sys.path.insert(0, {str(source)!r})\n"
            "from tools import git_host_mirror_credential_helper as h\n"
            "h.require_isolated_runtime = lambda: None\n"
            "h.require_trusted_helper = lambda path: None\n"
            "raise SystemExit(h.main())\n",
            encoding="ascii",
        )
        shim.chmod(0o700)
        for provider, remote in HOSTS:
            with self.subTest(provider=provider):
                self._write(provider, remote)
                snapshot = self._snapshot(provider, remote)
                host = remote.split("/")[2]
                path = remote.split(host + "/", 1)[1]
                environment = {
                    "PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": os.devnull,
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_TERMINAL_PROMPT": "0", **snapshot.environment(self.mirror),
                }
                result = subprocess.run(
                    ["/usr/bin/git", "-c", "credential.helper=", "-c",
                     f"credential.helper={shim}", "-c", "credential.useHttpPath=true",
                     "credential", "fill"],
                    input=f"protocol=https\nhost={host}\npath={path}\n\n".encode(),
                    capture_output=True, env=environment, timeout=5,
                )
                self.assertEqual(0, result.returncode)
                self.assertIn(f"password={TOKEN}\n".encode(), result.stdout)
                self.assertNotIn(TOKEN.encode(), result.stderr)
                other = subprocess.run(
                    ["/usr/bin/git", "-c", "credential.helper=", "-c",
                     f"credential.helper={shim}", "-c", "credential.useHttpPath=true",
                     "credential", "fill"],
                    input=f"protocol=https\nhost={host}\npath=other/repo.git\n\n".encode(),
                    capture_output=True, env=environment, timeout=5,
                )
                self.assertNotEqual(0, other.returncode)
                self.assertNotIn(TOKEN.encode(), other.stdout + other.stderr)

    def test_direct_unisolated_helper_get_refuses(self):
        with self.assertRaisesRegex(helper.CredentialError, "helper_unavailable"):
            helper.require_isolated_runtime()


if __name__ == "__main__":
    unittest.main()
