# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify application and installed dependency identity for supervised boots."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import python_puma_release as release  # noqa: E402


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = self.root = Path(folder.name).resolve()
        for name in ("app", "config", "plugins", "vendor", "lib", "gems", "bundle", "other"):
            (root / name).mkdir()
        self.files = ("Gemfile", "Gemfile.lock", "config.ru", "ruby", "app/controller.rb",
                      "lib/plugin_loader.rb", "config/database.yml", "bundle/rack.rb",
                      "gems/native.so", "other/native.so")
        for name in self.files:
            (root / name).write_bytes(b"original")
        self.paths = dict(root=root, ruby=root / "ruby", bundle_path=root / "bundle",
                          gem_paths=(root / "gems", root / "other"))
        self.digest = release.release_digest(**self.paths, protected=False)
        self.pin = release.ReleasePin(self.digest, protected=False)

    @unittest.skipUnless(sys.platform == "linux", "Linux executable identity")
    def test_running_interpreter_mismatch_and_exit(self):
        paths = self.paths | {"ruby": Path(sys.executable).resolve()}
        pin = release.ReleasePin(release.release_digest(**paths, protected=False),
                                 protected=False)
        with subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"],
                              stdin=subprocess.PIPE) as child:
            try:
                pin.verify_child(child, **paths)
                with self.assertRaisesRegex(ValueError, "approved interpreter"):
                    self.pin.verify_child(child, **self.paths)
            finally:
                child.communicate(timeout=5)
        with self.assertRaisesRegex(ValueError, "exited"):
            pin.verify_child(child, **paths)

    def test_pending_siblings_count_toward_the_entry_limit(self):
        nested = self.root / "app/a"
        nested.mkdir()
        (nested / "one").write_bytes(b"fixture")
        (nested / "two").write_bytes(b"fixture")
        inventory = release._Inventory(False)
        with mock.patch.object(release, "_MAX_ENTRIES", 4), \
             mock.patch.object(os, "read") as read:
            with self.assertRaisesRegex(ValueError, "limits"):
                inventory.add("rails", self.root / "app", directory=True)
            read.assert_not_called()

    def test_rejects_ambiguous_arguments(self):
        with self.assertRaises(ValueError):
            release.release_digest(**self.paths, protected=None)
        with self.assertRaises(ValueError):
            self.pin.verify(**(self.paths | {"gem_paths": iter(self.paths["gem_paths"])}))

    def test_deterministic_and_independent_of_runtime_data(self):
        (self.root / "db.sqlite3").write_bytes(b"fixture")
        for name in reversed(self.files):
            path = self.root / name
            path.unlink()
            path.write_bytes(b"original")
        self.pin.verify(**self.paths)

    def test_changed_application_ruby_manifest_or_installed_dependency(self):
        for name in self.files:
            with self.subTest(name=name):
                path = self.root / name
                path.write_bytes(b"modified")
                with self.assertRaisesRegex(ValueError, "differs"):
                    self.pin.verify(**self.paths)
                path.write_bytes(b"original")

    def test_new_hooks_rename_and_mode_change(self):
        hook = self.root / "config" / "new.rb"
        hook.touch()
        with self.assertRaisesRegex(ValueError, "differs"):
            self.pin.verify(**self.paths)
        hook.unlink()
        source = self.root / "app/controller.rb"
        source.rename(hook)
        with self.assertRaisesRegex(ValueError, "differs"):
            self.pin.verify(**self.paths)
        hook.rename(source)
        source.chmod(0o700)
        with self.assertRaisesRegex(ValueError, "differs"):
            self.pin.verify(**self.paths)

    def test_search_order_and_path_roles_matter(self):
        first, second = self.paths["gem_paths"]
        for override in ({"gem_paths": (second, first)},
                         {"bundle_path": first, "gem_paths": (self.root / "bundle", second)},
                         {"gem_paths": (), "bundle_path": None}):
            with self.assertRaises(ValueError):
                self.pin.verify(**(self.paths | override))

    def test_strict_default_denies_mutable_fixture(self):
        with self.assertRaisesRegex(ValueError, "protected paths"):
            release.ReleasePin(self.digest).verify(**self.paths)
        with self.assertRaises(ValueError):
            release.ReleasePin(self.digest, protected=None)
        with self.assertRaises(ValueError):
            release.ReleasePin("")

    def test_rejects_links_special_files_and_oversized_trees(self):
        item = self.root / "lib/extra"
        item.symlink_to(self.root / "app")
        with self.assertRaises(ValueError):
            self.pin.verify(**self.paths)
        item.unlink()
        os.mkfifo(item)
        with self.assertRaises(ValueError):
            self.pin.verify(**self.paths)
        item.unlink()
        for limit in ("_MAX_BYTES", "_MAX_ENTRIES", "_MAX_DEPTH"):
            with mock.patch.object(release, limit, 0), self.assertRaises(ValueError):
                self.pin.verify(**self.paths)

    def test_replacement_during_read_is_detected_even_with_equal_bytes(self):
        original_read = os.read
        ruby = self.paths["ruby"]

        def replace(fd, count):
            result = original_read(fd, count)
            temporary = self.root / "replacement"
            temporary.write_bytes(result)
            temporary.replace(ruby)
            return result

        with mock.patch.object(os, "read", side_effect=replace):
            with self.assertRaisesRegex(ValueError, "during measurement"):
                self.pin.verify(**self.paths)
