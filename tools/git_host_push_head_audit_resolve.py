#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve an exact stopped audit run or retry terminal proof retirement."""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import uuid
from pathlib import Path

if __name__ == "__main__":
    source = Path(__file__)
    if (not sys.flags.isolated or not sys.flags.no_site
            or not source.is_absolute() or source.resolve(strict=True) != source
            or any(item.lstat().st_uid != 0 or item.lstat().st_mode & 0o022
                   or stat.S_ISLNK(item.lstat().st_mode)
                   for item in (source, *source.parents))):
        raise SystemExit(2)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_rails_broker_client as broker  # noqa: E402
from tools.git_host_push_head_audit_state import (  # noqa: E402
    ACTOR, AuditStateError, HEX_256, call_state,
)


def _uuid4(value: str) -> bool:
    try:
        parsed = uuid.UUID(value)
    except (TypeError, ValueError, AttributeError):
        return False
    return parsed.version == 4 and str(parsed) == value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--abort-run-id")
    mode.add_argument("--release-run-id")
    parser.add_argument("--fingerprint", required=True)
    parser.add_argument("--actor")
    parser.add_argument("--evidence-sha256")
    args = parser.parse_args()
    try:
        policy = broker.load_policy()
        broker._check_source()
        run_id = args.abort_run_id or args.release_run_id
        if (policy.version != 2 or os.geteuid() != policy.resolver_uid
                or not _uuid4(run_id) or HEX_256.fullmatch(args.fingerprint) is None):
            raise AuditStateError("request_invalid")
        if args.abort_run_id is not None:
            if (not isinstance(args.actor, str) or ACTOR.fullmatch(args.actor) is None
                    or not isinstance(args.evidence_sha256, str)
                    or HEX_256.fullmatch(args.evidence_sha256) is None):
                raise AuditStateError("request_invalid")
            result = call_state("admin", {"operation": "abort", "run_id": run_id,
                                          "fingerprint": args.fingerprint,
                                          "actor": args.actor,
                                          "evidence_sha256": args.evidence_sha256})
            if result != {"status": "aborted", "run_id": run_id,
                          "request_fingerprint": args.fingerprint}:
                raise AuditStateError("resolution_unavailable")
        else:
            if args.actor is not None or args.evidence_sha256 is not None:
                raise AuditStateError("request_invalid")
            result = broker.release_terminal(run_id, args.fingerprint)
        print(json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
        return 0
    except (AuditStateError, broker.BrokerError, OSError, ValueError, TypeError) as exc:
        code = str(exc) if isinstance(exc, AuditStateError) else "resolution_unavailable"
        print(f"Push-head audit resolution refused: {code}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
