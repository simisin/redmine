# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise bounded, private row snapshots and both shadow comparison CLIs."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from redmine_shadow.issues import ISSUE_FIELDS
from redmine_shadow.portable_snapshot import portable_projection
from redmine_shadow.projects import PROJECT_FIELDS, ShadowError

ROOT = Path(__file__).resolve().parents[1]

PROJECT = {
    "id": 7,
    "name": "Private project value",
    "identifier": "private-project",
    "description": "Private project description",
    "homepage": "",
    "status": 1,
    "is_public": False,
    "inherit_members": False,
}
ISSUE = {
    "id": 9,
    "subject": "Private issue subject",
    "description": "Private issue description",
    "start_date": "2026-12-01",
    "due_date": None,
    "done_ratio": 35,
    "is_private": True,
    "estimated_hours": 2.5,
    "project_id": 7,
    "tracker_id": 2,
    "status_id": 3,
    "priority_id": 4,
    "author_id": 5,
    "assigned_to_id": None,
}


class PortableShadowTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "row.json"

    def write_snapshot(self, table: str, row: dict, *, record_id: int | None = None):
        payload = {
            "version": 1,
            "table": table,
            "id": row["id"] if record_id is None else record_id,
            "row": row,
        }
        self.path.write_text(json.dumps(payload), encoding="utf-8")
        self.path.chmod(0o600)

    def run_cli(self, script: str, id_option: str, record_id: int, oracle: dict):
        return subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / script),
                "--row-snapshot",
                str(self.path),
                id_option,
                str(record_id),
            ],
            input=json.dumps(oracle),
            text=True,
            capture_output=True,
            check=False,
        )

    def test_project_row_matches_and_mismatch_does_not_print_values(self):
        self.write_snapshot("projects", PROJECT)
        self.assertEqual(PROJECT, portable_projection(self.path, "projects", 7, PROJECT_FIELDS))
        matched = self.run_cli("compare_project_shadow.py", "--project-id", 7, {"project": PROJECT})
        self.assertEqual(0, matched.returncode, matched.stderr)

        different = {"project": dict(PROJECT, name="Different private value")}
        mismatch = self.run_cli("compare_project_shadow.py", "--project-id", 7, different)
        self.assertEqual(1, mismatch.returncode)
        self.assertIn("name", mismatch.stderr)
        self.assertNotIn(PROJECT["name"], mismatch.stderr)
        self.assertNotIn(different["project"]["name"], mismatch.stderr)

    def test_issue_row_matches_nested_rails_associations(self):
        self.write_snapshot("issues", ISSUE)
        self.assertEqual(ISSUE, portable_projection(self.path, "issues", 9, ISSUE_FIELDS))
        oracle = {"issue": {key: ISSUE[key] for key in ISSUE_FIELDS if not key.endswith("_id")}}
        for association in ("project", "tracker", "status", "priority", "author"):
            oracle["issue"][association] = {"id": ISSUE[f"{association}_id"]}
        oracle["issue"]["assigned_to"] = None
        matched = self.run_cli("compare_issue_shadow.py", "--issue-id", 9, oracle)
        self.assertEqual(0, matched.returncode, matched.stderr)

    def test_rejects_wrong_row_identity_and_extra_columns(self):
        self.write_snapshot("projects", PROJECT, record_id=8)
        with self.assertRaises(ShadowError):
            portable_projection(self.path, "projects", 7, PROJECT_FIELDS)
        self.write_snapshot("issues", PROJECT)
        with self.assertRaises(ShadowError):
            portable_projection(self.path, "projects", 7, PROJECT_FIELDS)
        self.write_snapshot("projects", dict(PROJECT, secret_ciphertext="private ciphertext"))
        with self.assertRaises(ShadowError):
            portable_projection(self.path, "projects", 7, PROJECT_FIELDS)

    def test_rejects_untrusted_file_permissions_links_and_invalid_json(self):
        self.write_snapshot("projects", PROJECT)
        self.path.chmod(0o644)
        with self.assertRaises(ShadowError):
            portable_projection(self.path, "projects", 7, PROJECT_FIELDS)
        self.path.chmod(0o600)

        link = self.path.with_name("linked.json")
        os.link(self.path, link)
        with self.assertRaises(ShadowError):
            portable_projection(self.path, "projects", 7, PROJECT_FIELDS)
        link.unlink()

        symlink = self.path.with_name("symlink.json")
        symlink.symlink_to(self.path)
        with self.assertRaises(ShadowError):
            portable_projection(symlink, "projects", 7, PROJECT_FIELDS)

        self.path.write_text("NaN", encoding="utf-8")
        with self.assertRaises(ShadowError):
            portable_projection(self.path, "projects", 7, PROJECT_FIELDS)

    def test_rejects_oversized_snapshot_and_public_directory(self):
        self.path.write_bytes(b"x" * (1024 * 1024 + 1))
        self.path.chmod(0o600)
        with self.assertRaises(ShadowError):
            portable_projection(self.path, "projects", 7, PROJECT_FIELDS)

        self.write_snapshot("projects", PROJECT)
        directory = Path(self.directory.name)
        directory.chmod(0o755)
        try:
            with self.assertRaises(ShadowError):
                portable_projection(self.path, "projects", 7, PROJECT_FIELDS)
        finally:
            directory.chmod(0o700)


if __name__ == "__main__":
    unittest.main()
