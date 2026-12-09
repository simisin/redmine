#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare a private issue snapshot with an authorized Rails API response."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from redmine_shadow.issues import (  # noqa: E402
    ISSUE_FIELDS,
    compare_issue_projection,
    issue_projection,
)
from redmine_shadow.projects import ShadowError  # noqa: E402
from redmine_shadow.portable_snapshot import portable_projection  # noqa: E402


MAX_ORACLE_BYTES = 1024 * 1024


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    snapshots = parser.add_mutually_exclusive_group(required=True)
    snapshots.add_argument("--sqlite-snapshot", type=Path)
    snapshots.add_argument("--row-snapshot", type=Path)
    parser.add_argument("--issue-id", required=True, type=int)
    args = parser.parse_args()

    oracle = sys.stdin.buffer.read(MAX_ORACLE_BYTES + 1)
    if len(oracle) > MAX_ORACLE_BYTES:
        print("Rails response exceeds the comparison limit", file=sys.stderr)
        return 2

    try:
        rendered = (
            portable_projection(args.row_snapshot, "issues", args.issue_id, ISSUE_FIELDS)
            if args.row_snapshot is not None
            else issue_projection(args.sqlite_snapshot, args.issue_id)
        )
        mismatches = compare_issue_projection(rendered, oracle.decode("utf-8"))
    except (ShadowError, UnicodeDecodeError) as exc:
        print(f"Issue shadow comparison unavailable: {exc}", file=sys.stderr)
        return 2

    if mismatches:
        print("Issue projection differs in: " + ", ".join(mismatches), file=sys.stderr)
        return 1

    print(f"Issue projection matches Rails ({len(ISSUE_FIELDS)} fields)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
