#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Render or check the plugin-free, Ruby-authoritative route ledger."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from route_coverage import MAX_EXPORT_BYTES, RouteInventoryError, summarize_export


ROUTE_KEYS = frozenset(
    {"id", "mount_chain", "ordinal", "verb", "path", "name", "controller", "action", "kind"}
)
EXPORT_KEYS = frozenset({"schema_version", "redmine_version", "rails_version", "routes"})
LEDGER_SCHEMA = 1


class LedgerError(ValueError):
    """The route export or committed ledger cannot establish ownership."""


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise LedgerError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_export(path: Path) -> dict[str, object]:
    with path.open("rb") as source:
        payload = source.read(MAX_EXPORT_BYTES + 1)
    if len(payload) > MAX_EXPORT_BYTES:
        raise LedgerError("route export exceeds the size limit")
    try:
        document = json.loads(payload, object_pairs_hook=_no_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LedgerError(f"invalid route export JSON: {exc}") from exc
    if not isinstance(document, dict) or document.keys() != EXPORT_KEYS:
        raise LedgerError("unexpected route export fields")
    return document


def ruby_json_bytes(value: object) -> bytes:
    """Encode the seven exporter identity fields as Ruby JSON.generate does."""
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode(
            "utf-8", errors="strict"
        )
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise LedgerError("route identity cannot be encoded as canonical UTF-8 JSON") from exc


def route_id(route: dict[str, object]) -> str:
    identity = [
        route[key]
        for key in ("mount_chain", "ordinal", "verb", "path", "name", "controller", "action")
    ]
    return hashlib.sha256(ruby_json_bytes(identity)).hexdigest()[:32]


def render_ledger(document: dict[str, object]) -> bytes:
    try:
        summary = summarize_export(document)
    except RouteInventoryError as exc:
        raise LedgerError(str(exc)) from exc
    routes = document["routes"]
    assert isinstance(routes, list)
    for ordinal, row in enumerate(routes):
        if not isinstance(row, dict) or row.keys() != ROUTE_KEYS:
            raise LedgerError(f"route {ordinal}: unexpected fields")
        if row["kind"] != "controller" and row["action"] is not None:
            raise LedgerError(f"route {ordinal}: non-controller action")
        if route_id(row) != row["id"]:
            raise LedgerError(f"route {ordinal}: ID does not match its identity fields")
    canonical_export = ruby_json_bytes(document)
    ledger = {
        "schema_version": LEDGER_SCHEMA,
        "reference": {
            "redmine_version": document["redmine_version"],
            "rails_version": document["rails_version"],
            "canonical_export_sha256": hashlib.sha256(canonical_export).hexdigest(),
        },
        "summary": {
            "route_count": summary["route_count"],
            "controller_routes": summary["controller_routes"],
            "mounted_routes": summary["mounted_routes"],
            "opaque_routes": summary["opaque_routes"],
            "ruby_authoritative": summary["ruby_owned"],
            "fully_python_core": 0,
            "fully_expanded": summary["fully_expanded"],
        },
        "routes": [dict(row, owner="ruby_authoritative") for row in routes],
    }
    return (json.dumps(ledger, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path, help="plugin-free disposable Rails route export")
    parser.add_argument("--check", type=Path, help="compare against a committed ledger")
    parser.add_argument("--output", type=Path, help="write the canonical ledger")
    args = parser.parse_args()
    if args.check and args.output:
        parser.error("--check and --output are mutually exclusive")
    try:
        rendered = render_ledger(read_export(args.export))
        if args.check:
            if args.check.read_bytes() != rendered:
                raise LedgerError("committed route ledger differs from the validated export")
            print(f"route ledger verified: {len(json.loads(rendered)['routes'])} Ruby-authoritative routes")
        elif args.output:
            args.output.write_bytes(rendered)
        else:
            sys.stdout.buffer.write(rendered)
    except (OSError, LedgerError) as exc:
        print(f"Route ledger unavailable: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
