#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Redeem one root-issued reconciliation ticket through the fetch-UID broker."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Callable

from tools import git_host_rails_broker_client as broker


UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
MAX_ID = 2**63 - 1


class ReconcileError(ValueError):
    """The fixed reconciliation request or receipt was refused."""


def _receipt(value: object, ticket_id: str, application_id: int) -> dict[str, object]:
    if type(value) is not dict:
        raise ReconcileError("receipt_invalid")
    if value == {"status": "absent", "ticket_id": ticket_id,
                 "application_id": application_id}:
        return value
    if (set(value) != {"status", "ticket_id", "application_id",
                       "reconciliation_id", "valid_until"}
            or value.get("status") != "already_recorded"
            or value.get("ticket_id") != ticket_id):
        raise ReconcileError("receipt_invalid")
    if (type(value["application_id"]) is not int
            or value["application_id"] != application_id
            or type(value["reconciliation_id"]) is not int
            or not 0 < value["reconciliation_id"] <= MAX_ID
            or type(value["valid_until"]) is not str):
        raise ReconcileError("receipt_invalid")
    return value


def run_once(ticket_id: str, application_id: int, binding_config: Path,
             mirror_config: Path, *,
             call: Callable[[str, list[str]], dict[str, object]] | None = None,
             policy_loader: Callable[[], broker.Policy] = broker.load_policy) -> dict[str, object]:
    if (type(ticket_id) is not str or UUID4.fullmatch(ticket_id) is None
            or type(application_id) is not int or not 0 < application_id <= MAX_ID
            or not all(isinstance(path, Path) and path.is_absolute() and ".." not in path.parts
                       for path in (binding_config, mirror_config))):
        raise ReconcileError("request_invalid")
    policy = policy_loader()
    if type(policy) is not broker.Policy or policy.version != 2 or os.geteuid() != policy.fetch_uid:
        raise ReconcileError("role_refused")
    invoke = call or (lambda script, argv: broker.call(script, argv, timeout=60, output_limit=8192))
    prior = _receipt(invoke("apply_receipt", ["reconcile_receipt", ticket_id,
                                              str(application_id)]), ticket_id, application_id)
    if prior["status"] != "absent":
        return prior
    result = invoke("apply_commit", ["reconcile", ticket_id, str(application_id),
                                      str(binding_config), str(mirror_config)])
    if (type(result) is not dict or set(result) != {"status", "application_id",
                                                    "reconciliation_id", "valid_until"}
            or result.get("status") != "reopened"
            or type(result.get("application_id")) is not int
            or result["application_id"] != application_id
            or type(result.get("reconciliation_id")) is not int
            or not 0 < result["reconciliation_id"] <= MAX_ID
            or type(result.get("valid_until")) is not str):
        raise ReconcileError("receipt_invalid")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticket-id", required=True)
    parser.add_argument("--application-id", required=True, type=int)
    parser.add_argument("--binding-config", required=True, type=Path)
    parser.add_argument("--mirror-config", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = run_once(args.ticket_id, args.application_id,
                          args.binding_config, args.mirror_config)
    except (ReconcileError, broker.BrokerError, OSError, ValueError):
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
