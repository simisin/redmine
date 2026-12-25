# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the temporary dependency policy and both real renderer entry points."""

import io
import json
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import audit_python_dependencies as audit
import install_python_wiki as installer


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

    def _audit(self, *reports, installed=installer.BACKPORT):
        responses = [subprocess.CompletedProcess([], code, json.dumps({"dependencies": deps}).encode())
                     for code, deps in reports]
        with patch.object(audit, "version", return_value=installed), patch.object(audit, "datetime") as clock, \
                patch.object(audit.subprocess, "run", side_effect=responses) as run, patch("builtins.print"):
            clock.now.return_value.date.return_value = date(2026, 12, 24)
            result = audit.main()
            self.assertEqual(len(reports), run.call_count)
            for call in run.call_args_list:
                self.assertIn("--strict", call.args[0])
                self.assertNotIn("--ignore-vuln", call.args[0])
            return result

    def test_clean_report_still_requires_the_installed_renderer(self):
        pillow = {"name": "Pillow", "version": "13.0.0", "vulns": []}
        # Synthetic future version for the clean path. No patched release is assumed.
        future = dict(pillow, version="13.0.1")
        self.assertEqual(0, self._audit((0, [future]), installed="13.0.1"))
        self.assertEqual(1, self._audit((0, [dict(future, vulns=[{"id": "other"}])]), installed="13.0.1"))
        self.assertEqual(1, self._audit((0, [pillow])))
        for release in ("12.0.0", "13.0.1rc1"):
            self.assertEqual(1, self._audit((0, [dict(pillow, version=release)]), installed=release))
        with self.assertRaises(ValueError):
            self._audit((0, [pillow]), installed="12.0.0")
        for deps in ([], [pillow, dict(pillow, name="pillow")], [pillow, {"name": "other", "skip_reason": "unknown"}]):
            with self.subTest(deps=deps), self.assertRaises(ValueError):
                self._audit((0, deps))

    def test_both_audits_must_support_the_same_exception(self):
        vuln = {"id": audit.ADVISORY, "fix_versions": []}
        pillow = {"name": "pillow", "version": "13.0.0", "vulns": [vuln]}
        other = {"name": "other", "version": "1", "vulns": []}
        first = (1, [pillow, other])
        self.assertEqual(0, self._audit(first, (1, [other, pillow])))
        for changed in ((1, [pillow, dict(other, version="2")]),
                        (1, [pillow, dict(other, vulns=[dict(vuln, id="other")])]),
                        (1, [dict(pillow, vulns=[dict(vuln, fix_versions=["13.0.1"])]), other]),
                        (0, [dict(pillow, vulns=[]), other])):
            with self.subTest(changed=changed):
                self.assertEqual(1, self._audit(first, changed))
        self.assertEqual(1, self._audit((0, [pillow])))
        self.assertEqual(2, self._audit((2, [])))

    def test_affected_base_requires_the_exact_local_build(self):
        dep = {"name": "pillow", "version": "13.0.0", "vulns": [{"id": audit.CVE, "fix_versions": []}]}
        for release in ("13.0.0", "13.0.0+other", "13.0.1"):
            with self.subTest(release=release), self.assertRaises(ValueError):
                self._audit((1, [dep]), installed=release)

    def test_renderer_sources_are_size_and_digest_checked(self):
        digest = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        with patch.object(installer, "urlopen", return_value=io.BytesIO(b"abc")):
            self.assertEqual(b"abc", installer.verified(installer.FIX, digest, 3))
        for data, limit in ((b"bad", 3), (b"abc", 2), (b"abcd", 3)):
            with patch.object(installer, "urlopen", return_value=io.BytesIO(data)), self.assertRaises(ValueError):
                installer.verified(installer.FIX, digest, limit)

    def test_renderer_image_formats_and_font_support(self):
        from PIL import Image, ImageFont, features

        self.assertTrue(features.check("raqm"))
        self.assertGreater(ImageFont.load_default(size=14).getlength("Issue"), 0)
        image = Image.new("RGB", (12, 8), "blue")
        for fmt in ("AVIF", "BMP", "GIF", "JPEG", "PNG", "WEBP"):
            with self.subTest(fmt=fmt), io.BytesIO() as buf:
                image.save(buf, fmt)
                with Image.open(buf, formats=[fmt]) as decoded:
                    decoded.load()
                    self.assertEqual(image.size, decoded.size)

    def test_image_workers_block_image_math_before_reading_input(self):
        probe = """
import importlib, runpy, sys

class Input:
    @property
    def buffer(self):
        return self

    def read(self, *args):
        self.check_restrictions()
        from PIL import Image, ImageOps
        if sys.argv[1].endswith("python_core_wiki_render.py"):
            from PIL import ImageDraw, ImageFont
            from weasyprint import HTML
        self.check_restrictions()
        raise SystemExit(0)

    def check_restrictions(self):
        for name in ("PIL.ImageMath", "PIL._imagingmath"):
            if name not in sys.modules or sys.modules[name] is not None:
                raise RuntimeError("Worker did not restrict " + name)
            try:
                importlib.import_module(name)
            except ModuleNotFoundError:
                continue
            raise RuntimeError("Unexpected import of " + name)

sys.stdin = Input()
runpy.run_path(sys.argv[1], run_name="__main__")
raise RuntimeError("Worker did not read input")
"""
        for filename in ("python_core_thumbnail.py", "python_core_wiki_render.py"):
            with self.subTest(worker=filename):
                subprocess.run([sys.executable, "-I", "-c", probe, str(TOOLS / filename)], check=True, timeout=10)
