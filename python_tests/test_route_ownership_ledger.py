# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the route ledger against Ruby identity vectors and hostile exports."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from route_ownership_ledger import (  # noqa: E402
    LedgerError,
    read_export,
    render_ledger,
    route_id,
    ruby_json_bytes,
)


def route(number: int, *, kind: str = "controller", **changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": "",
        "mount_chain": [],
        "ordinal": number,
        "verb": "GET",
        "path": "/same(.:format)",
        "name": None,
        "controller": "issues" if kind == "controller" else None,
        "action": "index" if kind == "controller" else None,
        "kind": kind,
    }
    row.update(changes)
    row["id"] = route_id(row)
    return row


def document(rows: list[dict[str, object]]) -> dict[str, object]:
    return {
        "schema_version": 1,
        "redmine_version": "7.0.4.stable",
        "rails_version": "8.1.4.1",
        "routes": rows,
    }


class RouteLedgerTest(unittest.TestCase):
    def test_fixed_ruby_json_generate_vectors(self):
        vectors = [
            (
                [[], 0, "GET", "/same(.:format)", None, "issues", "index"],
                '[[],0,"GET","/same(.:format)",null,"issues","index"]',
                "1048405f79e43c7b4ba2c2fafe668405",
            ),
            (
                [[], 1, "GET", '/café/quote"slash\\line\n\t\u2028(.:format)', "名前", None, None],
                '[[],1,"GET","/café/quote\\"slash\\\\line\\n\\t\u2028(.:format)","名前",null,null]',
                "58930d5649435bf9cafcd53a92610191",
            ),
            (
                [
                    ["0123456789abcdef0123456789abcdef"],
                    0,
                    "GET",
                    "/plugin/items(.:format)",
                    "items",
                    "plugin_items",
                    "index",
                ],
                '[["0123456789abcdef0123456789abcdef"],0,"GET","/plugin/items(.:format)","items","plugin_items","index"]',
                "9ede9096641910008064d10aafdc9835",
            ),
        ]
        for identity, ruby_json, expected_id in vectors:
            with self.subTest(identity=identity):
                self.assertEqual(ruby_json.encode(), ruby_json_bytes(identity))
                row = dict(
                    zip(
                        ("mount_chain", "ordinal", "verb", "path", "name", "controller", "action"),
                        identity,
                    )
                )
                self.assertEqual(expected_id, route_id(row))

    def test_duplicate_declaration_paths_have_distinct_ids(self):
        first, second = route(0), route(1)
        rendered = json.loads(render_ledger(document([first, second])))
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(2, rendered["summary"]["ruby_authoritative"])
        self.assertEqual(0, rendered["summary"]["fully_python_core"])
        self.assertEqual(["ruby_authoritative"] * 2, [r["owner"] for r in rendered["routes"]])

    def test_mount_and_opaque_remain_explicit(self):
        mount = route(0, kind="mount")
        child = route(0, mount_chain=[mount["id"]], path="/child(.:format)")
        opaque = route(1, kind="opaque", path="/cable")
        rendered = json.loads(render_ledger(document([mount, child, opaque])))
        self.assertEqual(1, rendered["summary"]["mounted_routes"])
        self.assertEqual(1, rendered["summary"]["opaque_routes"])
        self.assertFalse(rendered["summary"]["fully_expanded"])

    def test_unique_well_formed_but_wrong_id_is_rejected(self):
        row = route(0)
        row["id"] = "f" * 32 if row["id"] != "f" * 32 else "e" * 32
        with self.assertRaisesRegex(LedgerError, "ID does not match"):
            render_ledger(document([row]))
        row["id"] = "not-a-route-id"
        with self.assertRaisesRegex(LedgerError, "route identifier"):
            render_ledger(document([row]))

    def test_changed_mount_id_invalidates_child_chain(self):
        mount = route(0, kind="mount")
        child = route(0, mount_chain=[mount["id"]])
        mount["path"] = "/changed"
        mount["id"] = route_id(mount)
        with self.assertRaisesRegex(LedgerError, "mounted route chain"):
            render_ledger(document([mount, child]))

    def test_malformed_export_and_route_fields_fail(self):
        for rows in (
            [route(0), route(0)],
            [route(0, mount_chain=["0" * 32])],
            [route(0, kind="opaque", action="show")],
        ):
            with self.subTest(rows=rows), self.assertRaises(LedgerError):
                render_ledger(document(rows))
        row = route(0)
        row["extra"] = "unexpected"
        with self.assertRaisesRegex(LedgerError, "unexpected fields"):
            render_ledger(document([row]))
        with self.assertRaisesRegex(LedgerError, "unexpected route export fields"):
            with tempfile.TemporaryDirectory() as temporary:
                export = Path(temporary) / "routes.json"
                export.write_text(json.dumps(document([route(0)]) | {"extra": 1}))
                read_export(export)

    def test_removed_and_reordered_routes_fail(self):
        first, second = route(0), route(1)
        with self.assertRaisesRegex(LedgerError, "ordinals are not sequential"):
            render_ledger(document([second]))
        with self.assertRaisesRegex(LedgerError, "ordinals are not sequential"):
            render_ledger(document([second, first]))

    def test_ledger_is_stable_and_check_rejects_any_change(self):
        export = document([route(0), route(1)])
        first = render_ledger(export)
        self.assertEqual(first, render_ledger(export))
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "routes.json"
            ledger = Path(temporary) / "ledger.json"
            source.write_text(json.dumps(export), encoding="utf-8")
            ledger.write_bytes(first)
            command = [sys.executable, str(ROOT / "tools/route_ownership_ledger.py"), str(source), "--check", str(ledger)]
            self.assertEqual(0, subprocess.run(command, capture_output=True).returncode)
            changed = json.loads(first)
            changed["routes"][0]["owner"] = "fully_python_core"
            ledger.write_text(json.dumps(changed), encoding="utf-8")
            self.assertNotEqual(0, subprocess.run(command, capture_output=True).returncode)
            changed = json.loads(first)
            changed["reference"]["canonical_export_sha256"] = "0" * 64
            ledger.write_text(json.dumps(changed), encoding="utf-8")
            self.assertNotEqual(0, subprocess.run(command, capture_output=True).returncode)
            ledger.write_bytes(first)
            export["routes"].append(route(2))
            source.write_text(json.dumps(export), encoding="utf-8")
            self.assertNotEqual(0, subprocess.run(command, capture_output=True).returncode)

    def test_current_plugin_free_ledger_ids_recompute(self):
        ledger = json.loads((ROOT / "config/route_ownership_ledger.json").read_text())
        self.assertEqual(464, len(ledger["routes"]))
        self.assertEqual(462, ledger["summary"]["controller_routes"])
        export = {
            "schema_version": 1,
            "redmine_version": ledger["reference"]["redmine_version"],
            "rails_version": ledger["reference"]["rails_version"],
            "routes": [{key: value for key, value in row.items() if key != "owner"} for row in ledger["routes"]],
        }
        self.assertEqual((ROOT / "config/route_ownership_ledger.json").read_bytes(), render_ledger(export))


if __name__ == "__main__":
    unittest.main()
