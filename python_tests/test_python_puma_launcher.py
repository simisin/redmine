# SPDX-License-Identifier: GPL-2.0-or-later
"""Production child launch contract. The bridge separately runs real Puma."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from python_puma_launcher import launch_puma  # noqa: E402
from python_puma_release import ReleasePin, release_digest  # noqa: E402


@unittest.skipUnless(sys.platform == "linux", "Linux supervision only")
class LauncherTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = root = Path(folder.name).resolve()
        (root / "plugins").mkdir()
        (root / "plugins/README").touch()
        (root / "config").mkdir()
        (root / "config/database.yml").write_text("test:\n  adapter: sqlite3\n")
        (root / "Gemfile").write_text("gem 'puma'")
        (root / "Gemfile.lock").write_text("pinned")
        (root / "app.db").touch(mode=0o600)
        self.options = dict(
            root=root, database=root / "app.db", socket=root / "app.sock",
            ruby=Path(sys.executable).resolve(), gem_paths=(root,), bundle_path=root,
            gemfile_sha256=hashlib.sha256(b"gem 'puma'").hexdigest(),
            lock_sha256=hashlib.sha256(b"pinned").hexdigest(),
            secret_key_base="ab" * 64, output=subprocess.DEVNULL,
        )
        if not os.geteuid():
            self.skipTest("Requires unprivileged filesystem ownership")
        popen = mock.patch("subprocess.Popen")
        self.spawn = popen.start()
        self.addCleanup(popen.stop)

    def refused(self, **options):
        with self.assertRaises((OSError, ValueError)):
            launch_puma(**(self.options | options))
        self.spawn.assert_not_called()

    def test_child_uses_a_fresh_frozen_environment(self):
        ambient = dict.fromkeys((
            "RUBYOPT", "RUBYLIB", "LD_PRELOAD", "BUNDLE_GEMFILE", "BUNDLE_WITHOUT",
            "RAILS_MASTER_KEY", "REDMINE_PLUGINS_DIRECTORY", "WEB_CONCURRENCY",
            "REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER_TOKEN", "PUMA_CONFIG_FILE",
            "GEM_PATH", "DATABASE_URL", "PATH",
        ), "ambient")
        with mock.patch.dict(os.environ, ambient):
            child = launch_puma(**self.options)
        self.assertIs(child, self.spawn.return_value)
        argv, = self.spawn.call_args.args
        args = self.spawn.call_args.kwargs
        env = args["env"]
        self.assertNotIn("ambient", env.values())
        self.assertNotIn(self.options["secret_key_base"], str(argv))
        self.assertEqual(argv[0], str(self.options["ruby"]))
        self.assertIn("--no-config", argv)
        self.assertEqual(argv[argv.index("-w") + 1], "0")
        self.assertEqual(argv[-1], f"unix://{self.root}/app.sock?umask=0177")
        self.assertEqual(env["RAILS_ENV"], "production")
        self.assertEqual(env["BUNDLE_FROZEN"], "true")
        self.assertEqual(env["BUNDLE_IGNORE_CONFIG"], "1")
        self.assertEqual(env["DATABASE_URL"], f"sqlite3:{self.root}/app.db")
        self.assertEqual(env["GEM_PATH"], str(self.root))
        self.assertTrue(args["start_new_session"] and args["close_fds"])
        self.assertEqual(args["umask"], 0o077)

    def test_changed_gem_blocks_launch_before_ruby_runs(self):
        for directory in ("app", "lib", "vendor", "deps"):
            (self.root / directory).mkdir()
        (self.root / "config.ru").touch()
        gem = self.root / "deps/puma.rb"
        gem.write_text("original")
        self.options.update(bundle_path=self.root / "deps", gem_paths=())
        digest = release_digest(root=self.root, ruby=self.options["ruby"],
                                bundle_path=self.root / "deps", protected=False)
        pin = ReleasePin(digest, protected=False)
        gem.write_text("changed")
        self.refused(release_pin=pin)
        gem.write_text("original")
        launch_puma(**self.options, release_pin=pin)
        self.spawn.assert_called_once()

    def test_private_approval_requires_protected_release(self):
        approval = ("example.test", b"s" * 64)
        self.refused(status_approval=approval)
        self.refused(status_approval=approval, release_pin=ReleasePin("0" * 64, protected=False))

    def test_reference_credentials_are_exact_distinct_and_private(self):
        names = ("trackers", "issue_priorities", "time_entry_activities", "document_categories")
        tokens = {name: bytes([65 + index]) * 64 for index, name in enumerate(names)}
        approval = ("example.test", b"s" * 64)
        pin = ReleasePin("0" * 64)
        self.refused(reference_tokens=tokens, release_pin=pin)
        self.refused(reference_tokens=tokens, status_approval=approval)
        for bad in ({}, tokens | {"projects": b"p" * 64}, tokens | {"trackers": b"x"},
                    tokens | {"trackers": tokens["issue_priorities"]},
                    tokens | {"trackers": approval[1]}):
            self.refused(reference_tokens=bad, status_approval=approval, release_pin=pin)
        with mock.patch.object(ReleasePin, "verify"):
            launch_puma(**self.options, reference_tokens=tokens,
                        status_approval=approval, release_pin=pin)
        env = self.spawn.call_args.kwargs["env"]
        for name, token in tokens.items():
            prefix = f"REDMINE_PYTHON_FRONT_{name.upper()}"
            self.assertEqual(env[prefix + "_PUBLIC_HOST"], approval[0])
            self.assertEqual(env[prefix + "_OWNER_TOKEN"], token.decode())
            self.assertEqual(env[prefix + "_OWNER"], "1")
            self.assertNotIn(token.decode(), str(self.spawn.call_args.args))

    def test_xml_credentials_require_complete_distinct_route_groups(self):
        xml_names = ("tracker_xml", "issue_status_xml", "issue_priorities_xml",
                     "time_entry_activities_xml", "document_categories_xml")
        json_names = ("trackers", "issue_priorities", "time_entry_activities", "document_categories")
        xml = {name: bytes([65 + i]) * 64 for i, name in enumerate(xml_names)}
        extra = {name: bytes([75 + i]) * 64 for i, name in enumerate(json_names)}
        options = dict(status_approval=("example.test", b"s" * 64), release_pin=ReleasePin("0" * 64))
        for bad in (dict(list(xml.items())[1:]), xml | {"trackers": extra["trackers"]},
                    xml | extra | {"trackers": xml["tracker_xml"]}):
            self.refused(reference_tokens=bad, **options)
        for credentials in (xml, xml | extra):
            with mock.patch.object(ReleasePin, "verify"):
                launch_puma(**self.options, reference_tokens=credentials, **options)
            env = self.spawn.call_args.kwargs["env"]
            for name, token in credentials.items():
                setting = "TRACKERS_XML" if name == "tracker_xml" else name.upper()
                prefix = f"REDMINE_PYTHON_FRONT_{setting}"
                self.assertEqual(env[prefix + "_OWNER_TOKEN"], token.decode())
                self.assertEqual(env[prefix + "_PUBLIC_HOST"], "example.test")
                self.assertEqual(env[prefix + "_OWNER"], "1")
            self.assertNotIn("REDMINE_PYTHON_FRONT_TRACKER_XML_OWNER", env)

    def test_role_credentials_are_independent_and_never_enable_legacy_json(self):
        names = ("roles_json", "roles_xml", "role_detail_json", "role_detail_xml")
        tokens = {name: bytes([65 + i]) * 64 for i, name in enumerate(names)}
        options = dict(status_approval=("example.test", b"s" * 64), release_pin=ReleasePin("0" * 64))
        for bad in (dict(list(tokens.items())[1:]), tokens | {"roles": b"p" * 64},
                    tokens | {"role_detail_json": tokens["role_detail_xml"]}):
            self.refused(reference_tokens=bad, **options)
        with mock.patch.object(ReleasePin, "verify"):
            launch_puma(**self.options, reference_tokens=tokens, **options)
        env = self.spawn.call_args.kwargs["env"]
        for name, token in tokens.items():
            self.assertEqual(env[f"REDMINE_PYTHON_FRONT_{name.upper()}_OWNER_TOKEN"], token.decode())
        for legacy in ("ROLES", "ROLE_DETAIL"):
            self.assertNotIn(f"REDMINE_PYTHON_FRONT_{legacy}_OWNER", env)

    def test_rejects_plugins_and_implicit_code(self):
        for name in ("plugins/example", "plugins/.hidden", "Gemfile.local",
                     "config/additional_environment.rb"):
            with self.subTest(name=name):
                path = self.root / name
                path.symlink_to(self.root / "missing")
                self.refused()
                path.unlink()
        (self.root / "plugins/example").mkdir()
        self.refused()

    def test_rejects_manifest_and_adapter_drift(self):
        self.refused(lock_sha256="0" * 64)
        self.refused(gemfile_sha256="0" * 64)
        (self.root / "config/database.yml").write_text("adapter: <%= adapter %>")
        self.refused()

    def test_requires_private_literal_paths(self):
        self.refused(socket=self.root / "app?option.sock")
        self.refused(socket=self.root / "app.db")
        self.refused(secret_key_base="")
        alias = self.root / "alias"
        alias.symlink_to(self.options["database"])
        self.refused(database=alias)
        (self.root / "app.db").chmod(0o644)
        self.refused()
        (self.root / "app.db").chmod(0o600)
        self.root.chmod(0o755)
        self.refused()

    def test_rejects_privileged_process(self):
        with mock.patch("os.geteuid", return_value=0):
            self.refused()
