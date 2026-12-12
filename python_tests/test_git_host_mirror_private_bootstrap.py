# SPDX-License-Identifier: GPL-2.0-or-later
"""Pre-import and namespace binding checks for private mirror fetch."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from tools import git_host_mirror_private_fetch as bootstrap


ROOT = Path(__file__).resolve().parents[1]


class PrivateBootstrapTest(unittest.TestCase):
    def test_developer_checkout_and_plain_python_refuse_before_import(self):
        script = ROOT / "tools" / "git_host_mirror_private_fetch.py"
        for argv, reason in (
            (["/usr/bin/python3", "-I", "-S", str(script)], "source_unavailable"),
            (["/usr/bin/python3", str(script)], "runtime_unavailable"),
            (["/usr/bin/python3", "-I", str(script)], "runtime_unavailable"),
        ):
            with self.subTest(argv=argv):
                result = subprocess.run(
                    argv, capture_output=True, env={"PATH": "/usr/bin:/bin"}, timeout=5,
                )
                self.assertEqual(2, result.returncode)
                self.assertIn(reason.encode(), result.stderr)
                self.assertEqual(b"", result.stdout)

    def test_legacy_cli_rejects_credential_argument(self):
        result = subprocess.run(
            ["/usr/bin/python3", str(ROOT / "tools" / "git_host_mirror_fetch.py"),
             "--config", "/nonexistent", "--credential-config", "/nonexistent",
             "--expected-sha", "a" * 40],
            capture_output=True, env={"PATH": "/usr/bin:/bin"}, timeout=5,
        )
        self.assertEqual(2, result.returncode)
        self.assertIn(b"helper_unavailable", result.stderr)

    def test_operator_service_refuses_untrusted_entrypoint_before_config_read(self):
        result = subprocess.run(
            ["/usr/bin/python3", str(ROOT / "tools" / "git_host_mirror_fetch.py"),
             "--serve-config", "/nonexistent/private-service.json"],
            capture_output=True, env={"PATH": "/usr/bin:/bin"}, timeout=5,
        )
        self.assertEqual(2, result.returncode)
        self.assertIn(b"config_unavailable", result.stderr)
        self.assertEqual(b"", result.stdout)

    def test_bytecode_cache_and_regular_tools_package_are_rejected(self):
        with tempfile.TemporaryDirectory() as base:
            tools = Path(base) / "tools"
            tools.mkdir()
            (tools / "__pycache__").mkdir()
            with self.assertRaisesRegex(bootstrap.BootstrapError, "bytecode_unavailable"):
                bootstrap._source_only(tools)
            (tools / "__pycache__").rmdir()
            (tools / "other.pyc").write_bytes(b"untrusted")
            with self.assertRaisesRegex(bootstrap.BootstrapError, "bytecode_unavailable"):
                bootstrap._source_only(tools)
            (tools / "other.pyc").unlink()
            (tools / "__init__.py").write_text("\n")
            with self.assertRaisesRegex(bootstrap.BootstrapError, "source_unavailable"):
                bootstrap._source_only(tools)

    def test_verified_namespace_ignores_competing_regular_package(self):
        with tempfile.TemporaryDirectory() as base:
            fake = Path(base) / "fake"
            fake_package = fake / "tools"
            fake_package.mkdir(parents=True)
            marker = Path(base) / "executed"
            (fake_package / "__init__.py").write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).write_text('bad')\n",
                encoding="ascii",
            )
            child = (
                "import importlib.util, pathlib, sys\n"
                f"root=pathlib.Path({str(ROOT)!r})\n"
                f"sys.path.insert(0, {str(fake)!r})\n"
                "spec=importlib.util.spec_from_file_location('private_bootstrap', root/'tools/git_host_mirror_private_fetch.py')\n"
                "b=importlib.util.module_from_spec(spec); spec.loader.exec_module(b)\n"
                "sys.dont_write_bytecode=True\n"
                "tools=root/'tools'\n"
                "paths={name:tools/name for name in b.SOURCES}\n"
                "module=b._load_verified_fetch(tools, paths)\n"
                "assert module.__file__ == str(paths['git_host_mirror_fetch.py'])\n"
                "assert sys.modules['tools'].__path__ == [str(tools)]\n"
            )
            result = subprocess.run(
                ["/usr/bin/python3", "-S", "-c", child], capture_output=True,
                env={"PATH": "/usr/bin:/bin"}, timeout=5,
            )
            self.assertEqual(0, result.returncode, result.stderr.decode()[-500:])
            self.assertFalse(marker.exists())

    def test_preexisting_tools_module_is_rejected(self):
        with tempfile.TemporaryDirectory() as base:
            child = (
                "import importlib.util, pathlib, sys, types\n"
                f"root=pathlib.Path({str(ROOT)!r})\n"
                "spec=importlib.util.spec_from_file_location('private_bootstrap', root/'tools/git_host_mirror_private_fetch.py')\n"
                "b=importlib.util.module_from_spec(spec); spec.loader.exec_module(b)\n"
                "sys.modules['tools']=types.ModuleType('tools')\n"
                "try:\n"
                " b._load_verified_fetch(root/'tools', {name:root/'tools'/name for name in b.SOURCES})\n"
                "except b.BootstrapError as e:\n"
                " assert str(e)=='module_unavailable'\n"
                "else:\n"
                " raise AssertionError('preloaded module accepted')\n"
            )
            result = subprocess.run(
                ["/usr/bin/python3", "-S", "-c", child], capture_output=True,
                env={"PATH": "/usr/bin:/bin"}, timeout=5,
            )
            self.assertEqual(0, result.returncode, result.stderr.decode()[-500:])


if __name__ == "__main__":
    unittest.main()
