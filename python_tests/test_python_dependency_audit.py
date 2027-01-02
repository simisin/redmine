# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the strict dependency policy and both real renderer entry points."""

import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import audit_python_dependencies as audit
import install_python_wiki as installer


class DependencyAuditTest(unittest.TestCase):
    def test_requires_one_stable_renderer_pin(self):
        with patch.object(installer, "REQUIREMENTS") as manifest:
            manifest.read_text.return_value = "Pillow==13.1.0  # stable"
            self.assertEqual("13.1.0", installer.pillow_pin())
            for pin in ("", "Pillow==13.0.0", "pillow==13.0.0+redmine.f1d7ae1", "Pillow==13.1.0rc1",
                        "Pillow>=13.1.0", "Pillow==13.1.0\npillow==13.2.0"):
                with self.subTest(pin=pin), self.assertRaises(ValueError):
                    manifest.read_text.return_value = pin
                    installer.pillow_pin()

    def test_installer_requires_the_release_and_image_features(self):
        release = installer.pillow_pin()
        with patch.object(installer, "version", return_value=release + "+other"), self.assertRaises(ValueError):
            installer.check_pillow(release)
        for missing in ("avif", "webp", "freetype2", "raqm"):
            with self.subTest(missing=missing), patch.object(installer, "version", return_value=release), \
                    patch("PIL.features.check", side_effect=lambda feature: feature != missing), \
                    self.assertRaisesRegex(ValueError, missing):
                installer.check_pillow(release)

    def _audit(self, code, deps, installed=None):
        response = subprocess.CompletedProcess([], code, json.dumps({"dependencies": deps}).encode())
        with patch.object(audit, "version", return_value=installed or installer.pillow_pin()), \
                patch.object(audit.subprocess, "run", return_value=response) as run, patch("builtins.print"):
            result = audit.main()
            command = run.call_args.args[0]
            self.assertIn("--strict", command)
            for group in ("front-controller", "import", "wiki"):
                self.assertIn(f"requirements-python-{group}.txt", command)
            self.assertNotIn("--ignore-vuln", command)
            return result

    def test_clean_report_requires_matching_renderer_and_complete_inventory(self):
        release = installer.pillow_pin()
        pillow = {"name": "Pillow", "version": release, "vulns": []}
        self.assertEqual(0, self._audit(0, [pillow]))
        for installed in ("13.0.0", release + "+other", release + "rc1"):
            with self.subTest(installed=installed), self.assertRaises(ValueError):
                self._audit(0, [pillow], installed)
        for deps in ([], [dict(pillow, version="13.0.0")], [pillow, dict(pillow, name="pillow")],
                     [pillow, {"name": "other", "skip_reason": "unknown"}], [dict(pillow, vulns=None)]):
            with self.subTest(deps=deps), self.assertRaises(ValueError):
                self._audit(0, deps)

    def test_no_advisory_exception_or_silent_failure(self):
        pillow = {"name": "Pillow", "version": installer.pillow_pin(), "vulns": []}
        for advisory in ("CVE-2026-137940", "GHSA-rr9w-vmjp-9cg9", "other"):
            vulnerable = dict(pillow, vulns=[{"id": advisory, "fix_versions": []}])
            with self.subTest(advisory=advisory):
                self.assertEqual(1, self._audit(1, [vulnerable]))
                self.assertEqual(1, self._audit(0, [vulnerable]))
                self.assertEqual(1, self._audit(1, [pillow, dict(vulnerable, name="other")]))
        self.assertEqual(1, self._audit(1, [pillow]))
        self.assertEqual(2, self._audit(2, []))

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
