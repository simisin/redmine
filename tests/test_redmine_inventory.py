# SPDX-License-Identifier: GPL-2.0-or-later
"""Reference integrity and static inventory checks for Redmine 7.0.4."""

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from redmine_inventory import build_inventory  # noqa: E402


class RedmineInventoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inventory = build_inventory(ROOT)

    def test_official_license_files_match_verified_release(self):
        digests = self.inventory["reference"]["file_sha256"]
        self.assertEqual(
            digests["LICENSE.txt"],
            "fa97bb1d11138220dcb81088dde52f29b8eeed909dba1c6ec220bc829264a34d",
        )
        self.assertEqual(
            digests["doc/COPYING"],
            "8177f97513213526df2cf6184d8ff986c675afb514d4e68a404010521b880643",
        )

    def test_major_compatibility_surfaces_are_in_inventory(self):
        inventory = self.inventory
        self.assertGreaterEqual(len(inventory["groups"]["migrations"]), 331)
        self.assertIn(
            "db/migrate/20261209020000_add_git_host_sync.rb",
            inventory["groups"]["migrations"],
        )
        self.assertIn("app/models/issue.rb", inventory["groups"]["models"])
        self.assertIn("test/fixtures/issues.yml", inventory["groups"]["fixtures"])
        self.assertGreater(len(inventory["route_declarations"]), 100)
        self.assertIn(
            "view_issues",
            {item["name"] for item in inventory["permission_declarations"]},
        )
        self.assertIn(
            "view_welcome_index_left",
            {item["name"] for item in inventory["literal_hook_calls"]},
        )

    def test_locations_resolve_to_source_files(self):
        for category in ("route_declarations", "permission_declarations", "literal_hook_calls"):
            for item in self.inventory[category]:
                path = ROOT / item["file"]
                self.assertTrue(path.is_file(), path)
                self.assertGreater(item["line"], 0)


if __name__ == "__main__":
    unittest.main()
