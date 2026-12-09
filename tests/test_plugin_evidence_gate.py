# SPDX-License-Identifier: GPL-2.0-or-later
"""Reject forged, stale, or incomplete plugin smoke evidence."""

import copy
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from plugin_evidence_gate import EvidenceError, audit  # noqa: E402


class PluginEvidenceGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.log_root = Path(cls.directory.name)
        cls.current = "a" * 40
        cls.manifest = {
            "schema_version": 1,
            "reference_redmine_version": "7.0.4",
            "plugins": [],
        }
        cls.results = {
            "schema_version": 1,
            "redmine_version": "7.0.4",
            "baseline_commit": cls.current,
            "results": [],
        }
        stages = (
            "gate", "resolve", "bundle", "database", "plugin_migration", "autoload", "feature"
        )
        for number in range(30):
            name = f"Plugin {number:02d}"
            pin = f"{number:040x}"
            cls.manifest["plugins"].append({"name": name, "source_commit": pin})
            records = []
            for stage in stages:
                relative = f"plugin-{number:02d}/{stage}.log"
                path = cls.log_root / relative
                path.parent.mkdir(exist_ok=True)
                payload = f"{name}: {stage}\n".encode()
                path.write_bytes(payload)
                records.append({
                    "stage": stage,
                    "exit_code": 0,
                    "log_path": relative,
                    "log_sha256": hashlib.sha256(payload).hexdigest(),
                })
            cls.results["results"].append({
                "name": name,
                "source_commit": pin,
                "status": "smoke_pass",
                "security_status": "not_assessed",
                "stages": records,
            })

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_verified_smoke_evidence_is_never_full_compatibility(self):
        summary = audit(self.manifest, self.results, self.log_root, self.current)
        self.assertEqual(30, summary["smoke_pass"])
        self.assertEqual(210, summary["verified_log_count"])
        self.assertTrue(summary["baseline_matches_checkout"])
        self.assertFalse(summary["full_compatibility_certified"])
        stale = audit(self.manifest, self.results, self.log_root, "b" * 40)
        self.assertFalse(stale["baseline_matches_checkout"])

    def test_rejects_wrong_pin_or_missing_candidate(self):
        results = copy.deepcopy(self.results)
        results["results"][0]["source_commit"] = "f" * 40
        with self.assertRaisesRegex(EvidenceError, "source pin"):
            audit(self.manifest, results, self.log_root, self.current)
        manifest = copy.deepcopy(self.manifest)
        manifest["plugins"].pop()
        with self.assertRaisesRegex(EvidenceError, "exactly 30"):
            audit(manifest, self.results, self.log_root, self.current)

    def test_rejects_false_smoke_pass_and_false_feature_failure(self):
        results = copy.deepcopy(self.results)
        results["results"][0]["stages"][-1]["exit_code"] = 1
        with self.assertRaisesRegex(EvidenceError, "smoke pass"):
            audit(self.manifest, results, self.log_root, self.current)
        results["results"][0]["status"] = "feature_fail"
        summary = audit(self.manifest, results, self.log_root, self.current)
        self.assertEqual(1, summary["feature_fail"])
        results["results"][0]["stages"][-1]["exit_code"] = 0
        with self.assertRaisesRegex(EvidenceError, "feature failure"):
            audit(self.manifest, results, self.log_root, self.current)
        results["results"][0]["status"] = "smoke_pass"
        results["results"][0]["stages"][1]["exit_code"] = 1
        with self.assertRaisesRegex(EvidenceError, "smoke pass"):
            audit(self.manifest, results, self.log_root, self.current)

    def test_rejects_modified_or_reused_log(self):
        results = copy.deepcopy(self.results)
        results["results"][0]["stages"][0]["log_sha256"] = "0" * 64
        with self.assertRaisesRegex(EvidenceError, "digest mismatch"):
            audit(self.manifest, results, self.log_root, self.current)
        results = copy.deepcopy(self.results)
        source = results["results"][0]["stages"][0]
        target = results["results"][1]["stages"][0]
        target["log_path"] = source["log_path"]
        target["log_sha256"] = source["log_sha256"]
        with self.assertRaisesRegex(EvidenceError, "duplicate smoke log"):
            audit(self.manifest, results, self.log_root, self.current)

    def test_rejects_log_path_escape(self):
        results = copy.deepcopy(self.results)
        results["results"][0]["stages"][0]["log_path"] = "../other.log"
        with self.assertRaisesRegex(EvidenceError, "escapes"):
            audit(self.manifest, results, self.log_root, self.current)
        results["results"][0]["stages"][0]["stage"] = []
        with self.assertRaisesRegex(EvidenceError, "invalid stage"):
            audit(self.manifest, results, self.log_root, self.current)

    def test_confirmed_security_finding_requires_exclusion(self):
        results = copy.deepcopy(self.results)
        entry = results["results"][0]
        entry["security_status"] = "confirmed_test_finding"
        for selection in (None, "pending", "include"):
            if selection is None:
                entry.pop("proposed_final_selection", None)
            else:
                entry["proposed_final_selection"] = selection
            with self.assertRaisesRegex(EvidenceError, "must be excluded"):
                audit(self.manifest, results, self.log_root, self.current)

        entry["proposed_final_selection"] = "exclude"
        summary = audit(self.manifest, results, self.log_root, self.current)
        self.assertEqual(1, summary["known_security_findings"])


if __name__ == "__main__":
    unittest.main()
