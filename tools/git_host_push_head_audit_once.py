#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Prepare one bounded, historical push-head audit under the existing binding."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

if __name__ == "__main__":
    source = Path(__file__)
    if (not sys.flags.isolated or not sys.flags.no_site
            or not source.is_absolute() or source.resolve(strict=True) != source
            or any(item.lstat().st_uid != 0 or item.lstat().st_mode & 0o022
                   or stat.S_ISLNK(item.lstat().st_mode)
                   for item in (source, *source.parents))):
        raise SystemExit(2)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_readback as readback
from tools import git_host_mirror_fetch as mirror_fetch
from tools import git_host_sync_provider_head as provider_head
from tools import git_host_rails_broker_client as broker_client
from tools.git_host_push_head_audit_state import (
    AuditPolicy, AuditRequest, AuditStateError, ConfigIdentity,
    call_state, capture_config_identity, load_policy, request_fingerprint,
)
from tools.git_host_sync_worker import ROOT, SyncError, run_bounded


UTC_SECONDS = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
UTC_MICROS = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z\Z")
SHA1 = re.compile(r"(?!0{40}\Z)[0-9a-f]{40}\Z")


@dataclass(frozen=True)
class PreparedAudit:
    request: AuditRequest
    fingerprint: str
    binding: readback.Binding
    mirror: tuple[Path, str, str, str]
    first_db_binding: dict[str, object]
    binding_config: Path
    mirror_config: Path


def _capture_pair(binding_path: Path, mirror_path: Path) -> tuple[ConfigIdentity, ConfigIdentity]:
    return capture_config_identity(binding_path), capture_config_identity(mirror_path)


def _read_pair(binding_path: Path, mirror_path: Path) -> tuple[readback.Binding, tuple[Path, str, str, str]]:
    try:
        return readback.read_config(binding_path), mirror_fetch.read_config(mirror_path)
    except (readback.ReadbackError, SyncError) as exc:
        raise AuditStateError("config_unavailable") from exc


def _checked_db_binding(binding: readback.Binding, repository_id: int, ref: str,
                        bridge: Callable[[int, int, float], dict[str, object]]) -> dict[str, object]:
    try:
        details = bridge(binding.connection_id, repository_id, 60)
        provider_head._check_binding(binding, repository_id, ref, details)
        return details
    except (readback.ReadbackError, TimeoutError) as exc:
        raise AuditStateError("binding_mismatch") from exc


def prepare_audit(policy: AuditPolicy, binding_config: Path, mirror_config: Path,
                  connection_id: int, repository_id: int, run_id: str, *,
                  bridge: Callable[[int, int, float], dict[str, object]] = provider_head._sync_binding,
                  capture: Callable[[Path, Path], tuple[ConfigIdentity, ConfigIdentity]] = _capture_pair,
                  read: Callable[[Path, Path], tuple[readback.Binding, tuple[Path, str, str, str]]] = _read_pair,
                  ) -> PreparedAudit:
    """Stop before token or provider I/O unless the active unique tuple agrees."""
    if (type(policy) is not AuditPolicy or type(connection_id) is not int
            or type(repository_id) is not int or connection_id not in policy.connection_ids):
        raise AuditStateError("binding_mismatch")
    try:
        readback._positive_id(connection_id)
        readback._positive_id(repository_id)
        before = capture(binding_config, mirror_config)
        binding, mirror = read(binding_config, mirror_config)
        if binding.connection_id != connection_id:
            raise AuditStateError("binding_mismatch")
        ref = provider_head._mirror_binding(binding, mirror)
        provider_head._check_ref(ref)
        details = _checked_db_binding(binding, repository_id, ref, bridge)
        if capture(binding_config, mirror_config) != before or read(binding_config, mirror_config) != (binding, mirror):
            raise AuditStateError("config_changed")
        request = AuditRequest(
            run_id=run_id, deployment_id=policy.deployment_id,
            policy_generation=policy.generation, policy_sha256=policy.sha256,
            connection_id=connection_id, repository_id=repository_id,
            project_id=binding.project_id, provider=binding.provider,
            provider_instance=binding.provider_instance,
            external_project_id=binding.external_project_id,
            external_repository_id=binding.external_repository_id,
            repository_path=binding.repository_path, remote=mirror[2], ref=ref,
            binding_sha256=details["binding_sha256"],
            checkpoint_ref=details["checkpoint_ref"], checkpoint_sha=details["checkpoint_sha"],
            work_present=details["work_present"],
            binding_config_sha256=before[0].raw_sha256,
            mirror_config_sha256=before[1].raw_sha256,
            binding_config_identity_sha256=before[0].file_identity_sha256,
            mirror_config_identity_sha256=before[1].file_identity_sha256,
        )
        fingerprint = request_fingerprint(request)
        return PreparedAudit(request, fingerprint, binding, mirror, details,
                             binding_config, mirror_config)
    except (readback.ReadbackError, SyncError, KeyError) as exc:
        raise AuditStateError("binding_mismatch") from exc


def pre_final_recheck(prepared: PreparedAudit, *,
                      policy_loader: Callable[[], AuditPolicy] = load_policy,
                      bridge: Callable[[int, int, float], dict[str, object]] = provider_head._sync_binding,
                      capture: Callable[[Path, Path], tuple[ConfigIdentity, ConfigIdentity]] = _capture_pair,
                      read: Callable[[Path, Path], tuple[readback.Binding, tuple[Path, str, str, str]]] = _read_pair,
                      ) -> str:
    """Record the last config check; the receipt remains historical thereafter."""
    if type(prepared) is not PreparedAudit:
        raise AuditStateError("request_invalid")
    active_policy = policy_loader()
    if (type(active_policy) is not AuditPolicy
            or active_policy.deployment_id != prepared.request.deployment_id
            or active_policy.generation != prepared.request.policy_generation
            or active_policy.sha256 != prepared.request.policy_sha256
            or prepared.request.connection_id not in active_policy.connection_ids):
        raise AuditStateError("policy_changed")
    current = capture(prepared.binding_config, prepared.mirror_config)
    expected = (ConfigIdentity(prepared.request.binding_config_sha256,
                               prepared.request.binding_config_identity_sha256),
                ConfigIdentity(prepared.request.mirror_config_sha256,
                               prepared.request.mirror_config_identity_sha256))
    if current != expected or read(prepared.binding_config, prepared.mirror_config) != (
            prepared.binding, prepared.mirror):
        raise AuditStateError("config_changed")
    binding = _checked_db_binding(prepared.binding, prepared.request.repository_id,
                                  prepared.request.ref, bridge)
    if binding != prepared.first_db_binding or request_fingerprint(prepared.request) != prepared.fingerprint:
        raise AuditStateError("binding_mismatch")
    if capture(prepared.binding_config, prepared.mirror_config) != expected:
        raise AuditStateError("config_changed")
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def classify(prepared: PreparedAudit, observation: dict[str, object] | None) -> str:
    """Use only one historical head observation and the first locked checkpoint."""
    if prepared.request.work_present:
        if observation is not None:
            raise AuditStateError("observation_unexpected")
        return "queued_work"
    if prepared.request.checkpoint_sha is None:
        if observation is not None:
            raise AuditStateError("observation_unexpected")
        return "uninitialized"
    if (not isinstance(observation, dict) or set(observation) != {
            "connection_id", "repository_id", "provider", "ref", "provider_head_sha",
            "checked_at", "source", "authoritative", "persisted"}):
        raise AuditStateError("observation_invalid")
    if (type(observation["connection_id"]) is not int
            or observation["connection_id"] != prepared.request.connection_id
            or type(observation["repository_id"]) is not int
            or observation["repository_id"] != prepared.request.repository_id
            or observation["provider"] != prepared.request.provider
            or observation["ref"] != prepared.request.ref
            or observation["source"] != "provider_api"
            or observation["authoritative"] is not False
            or observation["persisted"] is not False):
        raise AuditStateError("observation_invalid")
    head = observation["provider_head_sha"]
    if (not isinstance(head, str) or len(head) != 40
            or any(character not in "0123456789abcdef" for character in head)
            or head == "0" * 40):
        raise AuditStateError("observation_invalid")
    checked_at = observation["checked_at"]
    if not isinstance(checked_at, str) or not checked_at.endswith("Z"):
        raise AuditStateError("observation_invalid")
    try:
        parsed = datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AuditStateError("observation_invalid") from exc
    if parsed.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z") != checked_at:
        raise AuditStateError("observation_invalid")
    return "matching_at_read" if head == prepared.request.checkpoint_sha else "head_diverged_at_read"


def _unique_pairs(values: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in values:
        if key in result:
            raise AuditStateError("observation_invalid")
        result[key] = value
    return result


def observe_child(prepared: PreparedAudit) -> dict[str, object]:
    """Run the existing three-GET provider reader in one bounded child."""
    command = [sys.executable, "-I", "-S", "-B", str(Path(provider_head.__file__).resolve()),
               "--binding-config", str(prepared.binding_config),
               "--mirror-config", str(prepared.mirror_config),
               "--connection-id", str(prepared.request.connection_id),
               "--repository-id", str(prepared.request.repository_id), "--fetch"]
    environment = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LANG": "C.UTF-8",
                   "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1",
                   "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
                   "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                   "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.allow",
                   "GIT_CONFIG_VALUE_0": "never"}
    try:
        code, output = run_bounded(command, timeout=180, output_limit=provider_head.MAX_OUTPUT_BYTES,
                                   memory_limit=512 * 1024**2, failure_code="observation_invalid",
                                   cwd=ROOT, env=environment)
        if code != 0 or output.count(b"\n") != 1 or not output.endswith(b"\n"):
            raise AuditStateError("observation_invalid")
        result = json.loads(output[:-1].decode("ascii"), object_pairs_hook=_unique_pairs)
        if not isinstance(result, dict):
            raise AuditStateError("observation_invalid")
        return result
    except (SyncError, UnicodeError, ValueError, RecursionError) as exc:
        raise AuditStateError("observation_invalid") from exc


def _final_data(prepared: PreparedAudit, classification: str,
                observation: dict[str, object] | None,
                config_checked_at: str) -> dict[str, object]:
    request = prepared.request
    return {
        "policy_sha256": request.policy_sha256,
        "connection_id": request.connection_id, "repository_id": request.repository_id,
        "project_id": request.project_id, "provider": request.provider,
        "provider_instance": request.provider_instance,
        "external_project_id": request.external_project_id,
        "external_repository_id": request.external_repository_id,
        "repository_path": request.repository_path, "remote": request.remote,
        "ref": request.ref, "binding_sha256": request.binding_sha256,
        "checkpoint_ref": request.checkpoint_ref, "checkpoint_sha": request.checkpoint_sha,
        "work_present": request.work_present,
        "binding_config_sha256": request.binding_config_sha256,
        "mirror_config_sha256": request.mirror_config_sha256,
        "binding_file_identity_sha256": request.binding_config_identity_sha256,
        "mirror_file_identity_sha256": request.mirror_config_identity_sha256,
        "classification": classification,
        "provider_head_sha": observation["provider_head_sha"] if observation else None,
        "checked_at": observation["checked_at"] if observation else None,
        "config_checked_at": config_checked_at,
    }


def _receipt(prepared: PreparedAudit, result: object,
             *, data: dict[str, object] | None = None) -> dict[str, object]:
    request = prepared.request
    keys = {"status", "run_id", "request_fingerprint", "connection_id", "repository_id",
            "provider", "ref", "classification", "checkpoint_sha", "provider_head_sha",
            "work_present", "checked_at", "config_checked_at", "recorded_at", "authoritative"}
    if (not isinstance(result, dict) or set(result) != keys
            or result["status"] != "committed" or result["run_id"] != request.run_id
            or result["request_fingerprint"] != prepared.fingerprint
            or result["connection_id"] != request.connection_id
            or result["repository_id"] != request.repository_id
            or result["provider"] != request.provider or result["ref"] != request.ref
            or result["checkpoint_sha"] != request.checkpoint_sha
            or result["work_present"] is not request.work_present
            or result["authoritative"] is not False
            or type(result["classification"]) is not str
            or result["classification"] not in {"queued_work", "uninitialized",
                                                 "matching_at_read", "head_diverged_at_read"}
            or not isinstance(result["config_checked_at"], str)
            or UTC_MICROS.fullmatch(result["config_checked_at"]) is None
            or not isinstance(result["recorded_at"], str)
            or UTC_MICROS.fullmatch(result["recorded_at"]) is None):
        raise AuditStateError("receipt_invalid")
    head, checked_at = result["provider_head_sha"], result["checked_at"]
    if (head is not None and (not isinstance(head, str) or SHA1.fullmatch(head) is None)
            or checked_at is not None and (not isinstance(checked_at, str)
                                           or UTC_SECONDS.fullmatch(checked_at) is None)):
        raise AuditStateError("receipt_invalid")
    if result["classification"] == "queued_work":
        valid_class = request.work_present and head is None and checked_at is None
    elif result["classification"] == "uninitialized":
        valid_class = (not request.work_present and request.checkpoint_sha is None
                       and head is None and checked_at is None)
    else:
        valid_class = (not request.work_present and request.checkpoint_sha is not None
                       and head is not None and checked_at is not None
                       and (head == request.checkpoint_sha)
                       == (result["classification"] == "matching_at_read"))
    if not valid_class:
        raise AuditStateError("receipt_invalid")
    if data is not None and any(result[key] != data[key] for key in (
            "classification", "provider_head_sha", "checked_at", "config_checked_at")):
        raise AuditStateError("receipt_invalid")
    return {**result, "binding_sha256": request.binding_sha256,
            "coverage": "one_bound_branch"}


def run_pass(policy: AuditPolicy, binding_config: Path, mirror_config: Path,
             connection_id: int, repository_id: int, run_id: str, *, replay: bool = False,
             prepare: Callable[..., PreparedAudit] = prepare_audit,
             state_call: Callable[[str, dict[str, object]], dict[str, object]] = call_state,
             broker_call: Callable[..., dict[str, object]] = broker_client.call,
             observe: Callable[[PreparedAudit], dict[str, object]] = observe_child,
             recheck: Callable[[PreparedAudit], str] = pre_final_recheck,
             ) -> dict[str, object]:
    """Reserve before provider I/O and read terminal replay without a new GET."""
    prepared = prepare(policy, binding_config, mirror_config,
                       connection_id, repository_id, run_id)
    if (type(prepared) is not PreparedAudit or prepared.request.run_id != run_id
            or prepared.request.connection_id != connection_id
            or prepared.request.repository_id != repository_id
            or prepared.fingerprint != request_fingerprint(prepared.request)):
        raise AuditStateError("request_invalid")
    request = prepared.request
    expected = {"run_id": run_id, "request_fingerprint": prepared.fingerprint}
    wire = asdict(request)
    if replay:
        result = state_call("worker", {"operation": "replay", "request": wire})
        return _receipt(prepared, result)
    reserved = state_call("worker", {"operation": "reserve", "request": wire})
    if (not isinstance(reserved, dict) or set(reserved) != {
            "status", "run_id", "request_fingerprint", "connection_id",
            "repository_id", "sequence", "state"}
            or reserved["status"] != "reserved" or reserved["state"] != "inflight"
            or any(reserved[key] != value for key, value in expected.items())
            or reserved["connection_id"] != connection_id
            or reserved["repository_id"] != repository_id
            or type(reserved["sequence"]) is not int or reserved["sequence"] <= 0):
        raise AuditStateError("reservation_invalid")
    identity = [run_id, prepared.fingerprint, request.deployment_id,
                str(request.policy_generation)]
    fence = broker_call("audit_reserve", ["reserve", *identity], timeout=60,
                        output_limit=2048)
    if fence != {"status": "reserved", **expected}:
        raise AuditStateError("fence_unavailable")
    observation = None
    if not request.work_present and request.checkpoint_sha is not None:
        observation = observe(prepared)
    classification = classify(prepared, observation)
    config_checked_at = recheck(prepared)
    data = _final_data(prepared, classification, observation, config_checked_at)
    final = broker_call("audit_final", ["final", *identity,
                                        json.dumps(data, sort_keys=True, separators=(",", ":"),
                                                   ensure_ascii=True)], timeout=60,
                        output_limit=8192)
    output = _receipt(prepared, final, data=data)
    committed = state_call("worker", {"operation": "commit", "request": wire})
    if committed != final:
        raise AuditStateError("receipt_invalid")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--mirror-config", required=True, type=Path)
    parser.add_argument("--connection-id", required=True)
    parser.add_argument("--repository-id", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run-id")
    mode.add_argument("--replay-run-id")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--persist", action="store_true")
    args = parser.parse_args()
    try:
        broker_policy = broker_client.load_policy()
        broker_client._check_source()
        if (broker_policy.version != 2 or os.geteuid() != broker_policy.fetch_uid
                or not args.connection_id.isdecimal() or not args.repository_id.isdecimal()
                or (args.replay_run_id is None and not (args.once and args.fetch and args.persist))
                or (args.replay_run_id is not None and (args.once or args.fetch or args.persist))):
            raise AuditStateError("request_invalid")
        connection_id = readback._positive_id(int(args.connection_id))
        repository_id = readback._positive_id(int(args.repository_id))
        result = run_pass(load_policy(), args.config, args.mirror_config,
                          connection_id, repository_id,
                          args.replay_run_id or args.run_id,
                          replay=args.replay_run_id is not None)
        print(json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
        return 0
    except (AuditStateError, broker_client.BrokerError, readback.ReadbackError,
            SyncError, OSError, ValueError, TypeError) as exc:
        code = str(exc) if isinstance(exc, AuditStateError) else "audit_unavailable"
        print(f"Push-head audit refused: {code}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
