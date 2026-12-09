#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a deterministic, static inventory of a Redmine source tree.

This tool only reads source files. It never loads or executes Redmine code.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path


SOURCE_RELEASE = "7.0.4"
SOURCE_ARCHIVE_SHA256 = (
    "0dbe5ecee80f68df2719e4c46f8cc956000c158ef609e56cde408eddeee533a5"
)

FILE_GROUPS = {
    "models": "app/models/**/*.rb",
    "controllers": "app/controllers/**/*.rb",
    "views": "app/views/**/*",
    "migrations": "db/migrate/*.rb",
    "fixtures": "test/fixtures/**/*",
    "tests": "test/**/*test.rb",
    "locales": "config/locales/*.yml",
}

ROUTE_DECLARATION = re.compile(
    r"^\s*(root|match|get|post|put|patch|delete|resources?|mount|namespace|scope)\b"
)
PERMISSION_DECLARATION = re.compile(r"\bmap\.permission\s+:([a-zA-Z_][a-zA-Z_0-9]*)")
LITERAL_HOOK = re.compile(r"\bcall_hook\s*(?:\(\s*)?:([a-zA-Z_][a-zA-Z_0-9]*)")


def _paths(root: Path, pattern: str) -> list[str]:
    """Return regular source files only, with paths relative to *root*."""
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.glob(pattern)
        if path.is_file() and not path.is_symlink()
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _static_locations(root: Path, files: list[str], pattern: re.Pattern[str]) -> list[dict]:
    locations = []
    for relative_path in files:
        with (root / relative_path).open(encoding="utf-8", errors="replace") as source:
            for line_number, line in enumerate(source, 1):
                for match in pattern.finditer(line):
                    locations.append(
                        {"file": relative_path, "line": line_number, "name": match.group(1)}
                    )
    return locations


def build_inventory(root: Path) -> dict:
    root = root.resolve(strict=True)
    required = ("LICENSE.txt", "doc/COPYING", "config/routes.rb")
    missing = [path for path in required if not (root / path).is_file()]
    if missing:
        raise ValueError(f"not a complete Redmine source tree: {', '.join(missing)}")

    groups = {name: _paths(root, pattern) for name, pattern in FILE_GROUPS.items()}
    route_file = "config/routes.rb"
    ruby_and_views = sorted(
        _paths(root, "app/**/*.rb")
        + _paths(root, "app/**/*.erb")
        + _paths(root, "lib/**/*.rb")
    )
    return {
        "reference": {
            "version": SOURCE_RELEASE,
            "archive_sha256": SOURCE_ARCHIVE_SHA256,
            "file_sha256": {path: _sha256(root / path) for path in required},
        },
        "groups": groups,
        "route_declarations": _static_locations(root, [route_file], ROUTE_DECLARATION),
        "permission_declarations": _static_locations(
            root, ["lib/redmine/preparation.rb"], PERMISSION_DECLARATION
        ),
        "literal_hook_calls": _static_locations(root, ruby_and_views, LITERAL_HOOK),
        "limitations": [
            "Route declarations are static source locations, not expanded Rails routes.",
            "Dynamic hook names and plugin-defined extension points require runtime discovery.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, help="write JSON to this path")
    args = parser.parse_args()
    rendered = json.dumps(build_inventory(args.root), ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
