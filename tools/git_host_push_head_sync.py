#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Audit one branch and request supervised approval if its head has diverged."""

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
    if (not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode
            or not source.is_absolute() or source.resolve(strict=True) != source
            or any(item.lstat().st_uid != 0 or item.lstat().st_mode & 0o022
                   or stat.S_ISLNK(item.lstat().st_mode) for item in (source, *source.parents))):
        raise SystemExit(2)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_push_head_apply_once as approval
from tools import git_host_push_head_apply_policy as policies
from tools import git_host_push_head_audit_once as audit
from tools import git_host_rails_broker_client as broker


def _policies(connection_id):
    broker._check_source()
    roles = broker.load_policy()
    if roles.version != 2 or not roles.fetch_uid or os.getuid() != roles.fetch_uid or os.geteuid() != roles.fetch_uid:
        raise ValueError("Wrong scheduler identity")
    checks = audit.load_policy()
    active = policies.load_policy()
    if (type(connection_id) is not int or connection_id not in checks.connection_ids
            or connection_id not in active.connection_ids
            or checks.deployment_id != active.deployment_id or checks.generation != active.generation
            or active.provider_uid in (roles.fetch_uid, roles.rails_uid, roles.broker_uid, roles.resolver_uid)):
        raise ValueError("Inconsistent scheduler policies")
    return roles, checks, active


def _check_target(prepared, selected):
    request = prepared.request
    if (any(getattr(request, key) != selected[key] for key in (
            "connection_id", "repository_id", "project_id", "provider", "provider_instance",
            "external_project_id", "external_repository_id", "repository_path", "remote", "ref"))
            or str(prepared.mirror[0]) != selected["mirror"]):
        raise ValueError("Audit and approval targets differ")
    audit_paths = {prepared.binding_config, prepared.mirror_config, prepared.binding.token_file}
    private_paths = {Path(selected[key]) for key in ("binding_config_path", "mirror_config_path", "token_file_path")}
    if len(audit_paths) != 3 or not audit_paths.isdisjoint(private_paths):
        raise ValueError("Separate audit and approval files are required")


def run_once(connection_id: int, config: Path, mirror_config: Path) -> dict:
    """Use the audit ledger for serialization and leave fetching to the importer."""
    initial = _policies(connection_id)
    _, checks, active = initial
    selected = active.binding(connection_id)
    repository_id = selected["repository_id"]
    run_id = str(uuid.uuid4())

    def current():
        if _policies(connection_id) != initial:
            raise ValueError("Scheduler policy changed")
        return active

    def prepare(*args):
        prepared = audit.prepare_audit(*args)
        _check_target(prepared, selected)
        current()
        # Retain the resolver keys even if the worker loses the final reply.
        print(json.dumps(dict(run_id=run_id, request_fingerprint=prepared.fingerprint)),
              file=sys.stderr, flush=True)
        return prepared

    result = audit.run_pass(checks, config, mirror_config, connection_id, repository_id,
                            run_id, prepare=prepare)
    summary = dict(run_id=run_id, connection_id=connection_id, repository_id=repository_id,
                   classification=result["classification"], application_id=None, status="no_application")
    if result["classification"] != "head_diverged_at_read":
        return summary

    # Use the provider UID's paths from policy. The fetch UID cannot read them.
    current()
    receipt = approval.run_once(run_id, connection_id, repository_id,
                                Path(selected["binding_config_path"]), Path(selected["mirror_config_path"]),
                                load_policy=current)
    if (receipt["status"] not in ("pending", "completed") or receipt["provider_uid"] != active.provider_uid
            or receipt["observed_head_sha"] != result["provider_head_sha"]
            or receipt["checkpoint_sha"] != result["checkpoint_sha"] or receipt["ref"] != result["ref"]):
        raise ValueError("Application receipt needs review")
    return dict(summary, status=receipt["status"], application_id=receipt["application_id"])


def _connection_id(value: str) -> int:
    # The systemd instance name also selects the configuration directory.
    if (not value.isascii() or not value.isdecimal() or value.startswith("0")
            or len(value) > 19 or int(value) > approval.MAX_ID):
        raise argparse.ArgumentTypeError("Expected a canonical positive connection ID")
    return int(value)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--mirror-config", required=True, type=Path)
    parser.add_argument("--connection-id", required=True, type=_connection_id)
    parser.add_argument("--once", required=True, action="store_true")
    parser.add_argument("--queue-divergence", required=True, action="store_true")
    args = parser.parse_args()
    try:
        result = run_once(args.connection_id, args.config, args.mirror_config)
    except (broker.BrokerError, audit.SyncError, audit.readback.ReadbackError, OSError, ValueError, TypeError, KeyError):
        print("Provider head check stopped. Inspect the audit and application receipts.", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
