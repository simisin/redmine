# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the temporary dependency policy and both real renderer entry points."""

import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import audit_python_dependencies as audit


class DependencyAuditTest(unittest.TestCase):
    def test_only_one_unfixed_advisory_on_the_exact_pin_before_expiry(self):
        today = date(2026, 12, 22)
        vuln = {"id": audit.CVE, "fix_versions": []}
        dep = {"name": "pillow", "version": "13.0.0", "vulns": [vuln]}
        report = {"dependencies": [dep]}
        self.assertTrue(audit.mitigated(report, "13.0.0", today))
        self.assertFalse(audit.mitigated(report, "13.0.0", audit.EXPIRES))
        self.assertFalse(audit.mitigated(report, "13.0.1", today))
        for change in ({"name": "other"}, {"version": "12.0.0"}, {"vulns": []},
                       {"vulns": [vuln, vuln]}, {"vulns": [dict(vuln, id="other")]},
                       {"vulns": [dict(vuln, fix_versions=["13.0.1"])]}):
            self.assertFalse(audit.mitigated({"dependencies": [{**dep, **change}]}, "13.0.0", today))

    def test_image_workers_block_image_math_before_reading_input(self):
        probe = """
import importlib, runpy, sys

class Input:
    @property
    def buffer(self):
        return self

    def read(self, *args):
        for name in ("PIL.ImageMath", "PIL._imagingmath"):
            if name not in sys.modules or sys.modules[name] is not None:
                raise RuntimeError("Worker did not restrict " + name)
            try:
                importlib.import_module(name)
            except ModuleNotFoundError:
                continue
            raise RuntimeError("Unexpected import of " + name)
        raise SystemExit(0)

sys.stdin = Input()
runpy.run_path(sys.argv[1], run_name="__main__")
raise RuntimeError("Worker did not read input")
"""
        for filename in ("python_core_thumbnail.py", "python_core_wiki_render.py"):
            with self.subTest(worker=filename):
                subprocess.run([sys.executable, "-I", "-c", probe, str(TOOLS / filename)], check=True, timeout=10)
