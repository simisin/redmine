# SPDX-License-Identifier: GPL-2.0-or-later
"""Check that route exports are usable as migration coverage baselines."""

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from route_coverage import RouteInventoryError, summarize_export  # noqa: E402


def route(number, kind, mount_chain=(), **values):
    return {
        "id": f"{number:032x}",
        "mount_chain": list(mount_chain),
        "ordinal": number - 1,
        "verb": "GET",
        "path": "/example(.:format)",
        "name": None,
        "controller": "issues" if kind == "controller" else None,
        "action": "index" if kind == "controller" else None,
        "kind": kind,
        **values,
    }


def document(routes):
    return {
        "schema_version": 1,
        "redmine_version": "7.0.4.stable",
        "rails_version": "8.1.4.1",
        "routes": routes,
    }


class RouteCoverageTest(unittest.TestCase):
    def test_counts_mounted_and_opaque_routes_without_claiming_full_expansion(self):
        rows = [
            route(1, "mount"),
            route(2, "controller", mount_chain=[f"{1:032x}"], ordinal=0),
            route(3, "opaque", ordinal=1),
        ]
        summary = summarize_export(document(rows))

        self.assertEqual(summary["route_count"], 3)
        self.assertEqual(summary["ruby_owned"], 3)
        self.assertEqual(summary["python_owned"], 0)
        self.assertEqual(summary["mounted_routes"], 1)
        self.assertEqual(summary["opaque_routes"], 1)
        self.assertFalse(summary["fully_expanded"])

    def test_rejects_duplicate_and_unknown_parent_identifiers(self):
        first = route(1, "controller")
        with self.assertRaisesRegex(RouteInventoryError, "duplicate"):
            summarize_export(document([first, first]))
        with self.assertRaisesRegex(RouteInventoryError, "mounted route chain"):
            summarize_export(document([route(2, "controller", mount_chain=[f"{1:032x}"])]))

    def test_rejects_malformed_entries(self):
        with self.assertRaisesRegex(RouteInventoryError, "schema"):
            summarize_export({"schema_version": 2})
        with self.assertRaisesRegex(RouteInventoryError, "schema"):
            summarize_export(document([route(1, "opaque")]) | {"schema_version": True})
        with self.assertRaisesRegex(RouteInventoryError, "controller"):
            summarize_export(document([route(1, "controller", controller=None)]))
        with self.assertRaisesRegex(RouteInventoryError, "route identifier"):
            summarize_export(document([route(1, "opaque", id="broken")]))
        with self.assertRaisesRegex(RouteInventoryError, "ordinal"):
            summarize_export(document([route(1, "opaque", ordinal=True)]))
        with self.assertRaisesRegex(RouteInventoryError, "route kind"):
            summarize_export(document([route(1, ["opaque"])]))

    def test_rejects_nonsequential_ordinals_and_unrelated_mounts(self):
        with self.assertRaisesRegex(RouteInventoryError, "sequential"):
            summarize_export(document([route(1, "opaque", ordinal=2)]))
        rows = [
            route(1, "mount"),
            route(2, "mount", ordinal=1),
            route(3, "controller", mount_chain=[f"{1:032x}", f"{2:032x}"]),
        ]
        with self.assertRaisesRegex(RouteInventoryError, "mounted route chain"):
            summarize_export(document(rows))


if __name__ == "__main__":
    unittest.main()
