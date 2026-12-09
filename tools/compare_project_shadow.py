#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare a private project snapshot with an authorized Rails API response."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from redmine_shadow.projects import (  # noqa: E402
    PROJECT_FIELDS,
    ShadowError,
    compare_project_projection,
    project_projection,
)
from redmine_shadow.portable_snapshot import portable_projection  # noqa: E402


MAX_ORACLE_BYTES = 1024 * 1024


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    snapshots = parser.add_mutually_exclusive_group(required=True)
    snapshots.add_argument("--sqlite-snapshot", type=Path)
    snapshots.add_argument("--row-snapshot", type=Path)
    parser.add_argument("--project-id", required=True, type=int)
    args = parser.parse_args()

    oracle = sys.stdin.buffer.read(MAX_ORACLE_BYTES + 1)
    if len(oracle) > MAX_ORACLE_BYTES:
        print("Rails response exceeds the comparison limit", file=sys.stderr)
        return 2

    try:
        rendered = (
            portable_projection(args.row_snapshot, "projects", args.project_id, PROJECT_FIELDS)
            if args.row_snapshot is not None
            else project_projection(args.sqlite_snapshot, args.project_id)
        )
        mismatches = compare_project_projection(rendered, oracle.decode("utf-8"))
    except (ShadowError, UnicodeDecodeError) as exc:
        print(f"Project shadow comparison unavailable: {exc}", file=sys.stderr)
        return 2

    if mismatches:
        print("Project projection differs in: " + ", ".join(mismatches), file=sys.stderr)
        return 1

    print(f"Project projection matches Rails ({len(PROJECT_FIELDS)} fields)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
