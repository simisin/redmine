#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Apply one selected historical audit lead to a default-off Rails queue."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_push_head_apply_policy as policy_source  # noqa: E402
from tools import git_host_push_head_audit_state as audit_state  # noqa: E402
from tools import git_host_rails_broker_client as broker  # noqa: E402
from tools import git_host_sync_provider_head as provider  # noqa: E402


RUN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
MAX_ID = 2**63 - 1
RECEIPT_KEYS = frozenset({
    "status", "run_id", "application_id", "connection_id", "repository_id",
    "ref", "checkpoint_sha", "observed_head_sha", "intent_digest", "target_digest",
    "provider_observed_at", "recorded_at", "provider_uid",
    "audit_binding_config_sha256", "audit_binding_file_identity_sha256",
    "audit_mirror_config_sha256", "audit_mirror_file_identity_sha256",
    "provider_binding_config_sha256", "provider_binding_file_identity_sha256",
    "provider_mirror_config_sha256", "provider_mirror_file_identity_sha256",
})
PR_GET_DUMPABLE = 3
PR_SET_DUMPABLE = 4


def _supervised_runtime(provider_uid: int) -> None:
    if os.geteuid() != provider_uid or os.getuid() != provider_uid or os.getegid() == 0:
        raise ApplyError("runtime_untrusted")
    libc = ctypes.CDLL(None, use_errno=True)
    if (libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0
            or libc.prctl(PR_GET_DUMPABLE, 0, 0, 0, 0) != 0):
        raise ApplyError("runtime_untrusted")


def _metadata_gate(path: Path, selected: dict[str, object], key: str,
                   provider_uid: int, provider_gid: int, limit: int) -> None:
    try:
        actual = policy_source.path_metadata_sha256(path, provider_uid, provider_gid, limit)
    except policy_source.ApplyPolicyError as exc:
        raise ApplyError("config_changed") from exc
    if actual != selected[key]:
        raise ApplyError("config_changed")


def _pinned_token_reader(path: Path, selected: dict[str, object],
                         provider_uid: int, provider_gid: int) -> str:
    """Check the held token inode before the first byte and never reopen it."""
    if str(path) != selected["token_file_path"]:
        raise provider.readback.ReadbackError("credential_unavailable")
    expected = selected["token_metadata_sha256"]
    directory_fds: list[int] = []
    token_fd = -1
    try:
        _metadata_gate(path, selected, "token_metadata_sha256", provider_uid,
                       provider_gid, policy_source.MAX_TOKEN_BYTES + 1)
        current = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        directory_fds.append(current)
        for part in path.parts[1:-1]:
            current = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                              dir_fd=current)
            directory_fds.append(current)
        token_fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW |
                           os.O_CLOEXEC,
                           dir_fd=current)
        held = os.fstat(token_fd)
        if (audit_state.file_identity_sha256(held) !=
                audit_state.file_identity_sha256(os.stat(path.name, dir_fd=current,
                                                         follow_symlinks=False))):
            raise ApplyError("config_changed")
        if policy_source.path_metadata_sha256(path, provider_uid, provider_gid,
                                              policy_source.MAX_TOKEN_BYTES + 1,
                                              held_fd=token_fd) != expected:
            raise ApplyError("config_changed")
        chunks = []
        count = 0
        while count < held.st_size:
            part = os.read(token_fd, min(held.st_size - count, 4096))
            if not part:
                raise ApplyError("config_changed")
            chunks.append(part)
            count += len(part)
        raw = b"".join(chunks)
        if (count != held.st_size or audit_state.file_identity_sha256(os.fstat(token_fd)) !=
                audit_state.file_identity_sha256(held)):
            raise ApplyError("config_changed")
        if policy_source.path_metadata_sha256(path, provider_uid, provider_gid,
                                              policy_source.MAX_TOKEN_BYTES + 1,
                                              held_fd=token_fd) != expected:
            raise ApplyError("config_changed")
        token = raw.removesuffix(b"\n")
        if (not 8 <= len(token) <= policy_source.MAX_TOKEN_BYTES
                or not all(33 <= byte <= 126 for byte in token)):
            raise ApplyError("credential_unavailable")
        return token.decode("ascii")
    except (OSError, ValueError, policy_source.ApplyPolicyError) as exc:
        raise provider.readback.ReadbackError("credential_unavailable") from exc
    finally:
        if token_fd >= 0:
            os.close(token_fd)
        for directory_fd in reversed(directory_fds):
            os.close(directory_fd)


def supervised_observe(binding_config: Path, mirror_config: Path,
                       connection_id: int, repository_id: int,
                       preflight_raw: str, preflight_sha256: str,
                       provider_uid: int) -> dict[str, object]:
    """Return one supervised provider result without a nested broker call."""
    _supervised_runtime(provider_uid)
    raw = preflight_raw.encode("ascii")
    if (len(raw) > 8192 or hashlib.sha256(raw).hexdigest() != preflight_sha256):
        raise ApplyError("preflight_invalid")
    preflight = json.loads(raw, object_pairs_hook=policy_source._unique_pairs)
    if (not isinstance(preflight, dict) or preflight.get("connection_id") != connection_id
            or preflight.get("repository_id") != repository_id
            or not isinstance(preflight.get("sync_binding"), dict)
            or not isinstance(preflight.get("policy"), dict)
            or preflight["policy"].get("provider_uid") != provider_uid):
        raise ApplyError("preflight_invalid")
    try:
        selected = policy_source._record(preflight["selected_binding"])
    except (KeyError, policy_source.ApplyPolicyError) as exc:
        raise ApplyError("preflight_invalid") from exc
    if (selected["connection_id"] != connection_id
            or selected["repository_id"] != repository_id
            or str(binding_config) != selected["binding_config_path"]
            or str(mirror_config) != selected["mirror_config_path"]
            or any(preflight["sync_binding"].get(key) != selected[key] for key in (
                "connection_id", "project_id", "repository_id", "provider",
                "provider_instance", "external_repository_id"))):
        raise ApplyError("preflight_invalid")
    provider_gid = os.getegid()
    _metadata_gate(binding_config, selected, "binding_metadata_sha256", provider_uid,
                   provider_gid, policy_source.MAX_CONFIG_BYTES)
    _metadata_gate(mirror_config, selected, "mirror_metadata_sha256", provider_uid,
                   provider_gid, policy_source.MAX_CONFIG_BYTES)
    _metadata_gate(Path(selected["token_file_path"]), selected, "token_metadata_sha256",
                   provider_uid, provider_gid, policy_source.MAX_TOKEN_BYTES + 1)
    before_binding = audit_state.capture_config_identity(binding_config)
    before_mirror = audit_state.capture_config_identity(mirror_config)
    if (before_binding.raw_sha256 != selected["binding_config_sha256"]
            or before_mirror.raw_sha256 != selected["mirror_config_sha256"]):
        raise ApplyError("config_changed")
    binding = provider.readback.read_config(binding_config)
    mirror_path, mirror_provider, remote, ref = provider.mirror_fetch.read_config(mirror_config)
    if (binding.token_file != Path(selected["token_file_path"])
            or any(getattr(binding, key) != selected[key] for key in (
                "connection_id", "project_id", "provider", "provider_instance",
                "external_project_id", "external_repository_id", "repository_path"))
            or (str(mirror_path), mirror_provider, remote, ref) != (
                selected["mirror"], selected["provider"], selected["remote"], selected["ref"])):
        raise ApplyError("config_changed")
    result = provider.observe(
        binding_config, mirror_config, connection_id, repository_id,
        bridge=lambda _connection, _repository, _timeout: preflight["sync_binding"],
        token_reader=lambda path: _pinned_token_reader(path, selected, provider_uid, provider_gid),
    )
    after_binding = audit_state.capture_config_identity(binding_config)
    after_mirror = audit_state.capture_config_identity(mirror_config)
    if (before_binding != after_binding or before_mirror != after_mirror
            or after_binding.raw_sha256 != selected["binding_config_sha256"]
            or after_mirror.raw_sha256 != selected["mirror_config_sha256"]):
        raise ApplyError("config_changed")
    _metadata_gate(binding_config, selected, "binding_metadata_sha256", provider_uid,
                   provider_gid, policy_source.MAX_CONFIG_BYTES)
    _metadata_gate(mirror_config, selected, "mirror_metadata_sha256", provider_uid,
                   provider_gid, policy_source.MAX_CONFIG_BYTES)
    _metadata_gate(Path(selected["token_file_path"]), selected, "token_metadata_sha256",
                   provider_uid, provider_gid, policy_source.MAX_TOKEN_BYTES + 1)
    result.update(
        binding_semantic={
            "connection_id": binding.connection_id,
            "project_id": binding.project_id,
            "provider": binding.provider,
            "provider_instance": binding.provider_instance,
            "external_project_id": binding.external_project_id,
            "external_repository_id": binding.external_repository_id,
            "repository_path": binding.repository_path,
        },
        mirror_semantic={"mirror": str(mirror_path), "provider": mirror_provider,
                         "remote": remote, "ref": ref},
        provider_binding_config_sha256=before_binding.raw_sha256,
        provider_binding_file_identity_sha256=before_binding.file_identity_sha256,
        provider_mirror_config_sha256=before_mirror.raw_sha256,
        provider_mirror_file_identity_sha256=before_mirror.file_identity_sha256,
        provider_binding_metadata_sha256=selected["binding_metadata_sha256"],
        provider_mirror_metadata_sha256=selected["mirror_metadata_sha256"],
        provider_token_metadata_sha256=selected["token_metadata_sha256"],
    )
    return result


class ApplyError(ValueError):
    def __init__(self, code: str = "apply_unavailable") -> None:
        super().__init__(code)
        self.code = code


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise ApplyError("request_invalid")
    return value


def _receipt(value: object, run_id: str, connection_id: int, repository_id: int) -> dict[str, object]:
    if not isinstance(value, dict) or value.get("run_id") != run_id:
        raise ApplyError("bridge_failed")
    if value == {"status": "absent", "run_id": run_id}:
        return value
    if (set(value) != RECEIPT_KEYS or value["status"] not in {"pending", "completed", "blocked", "failed"}
            or type(value["application_id"]) is not int or not 0 < value["application_id"] <= MAX_ID
            or value["connection_id"] != connection_id or value["repository_id"] != repository_id):
        raise ApplyError("bridge_failed")
    return value


def _broker_call(script: str, argv: list[str]) -> dict[str, object]:
    try:
        return broker.call(script, argv, timeout=60, output_limit=8192)
    except broker.BrokerError as exc:
        raise ApplyError("bridge_failed") from exc


def run_once(
    run_id: str, connection_id: int, repository_id: int,
    binding_config: Path, mirror_config: Path, *,
    call: Callable[[str, list[str]], dict[str, object]] = _broker_call,
    load_policy: Callable[[], policy_source.ApplyPolicy] = policy_source.load_policy,
) -> dict[str, object]:
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise ApplyError("request_invalid")
    _id(connection_id)
    _id(repository_id)
    if not isinstance(binding_config, Path) or not isinstance(mirror_config, Path):
        raise ApplyError("request_invalid")
    first = _receipt(call("apply_receipt", ["receipt", run_id, str(connection_id), str(repository_id)]),
                     run_id, connection_id, repository_id)
    if first["status"] != "absent":
        return first
    try:
        policy = load_policy()
    except policy_source.ApplyPolicyError as exc:
        raise ApplyError("policy_unavailable") from exc
    if type(policy) is not policy_source.ApplyPolicy or connection_id not in policy.connection_ids:
        raise ApplyError("policy_unavailable")
    try:
        selected = policy.binding(connection_id)
    except policy_source.ApplyPolicyError as exc:
        raise ApplyError("policy_unavailable") from exc
    if (str(binding_config) != selected["binding_config_path"]
            or str(mirror_config) != selected["mirror_config_path"]):
        raise ApplyError("policy_unavailable")
    final = call("apply_commit", [
        "apply", run_id, str(connection_id), str(repository_id),
        str(binding_config), str(mirror_config),
    ])
    return _receipt(final, run_id, connection_id, repository_id)


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--supervised-observe":
        parser = argparse.ArgumentParser(description="Internal supervised provider read")
        parser.add_argument("--supervised-observe", action="store_true")
        parser.add_argument("--binding-config", required=True, type=Path)
        parser.add_argument("--mirror-config", required=True, type=Path)
        parser.add_argument("--connection-id", required=True, type=int)
        parser.add_argument("--repository-id", required=True, type=int)
        parser.add_argument("--preflight", required=True)
        parser.add_argument("--preflight-sha256", required=True)
        parser.add_argument("--provider-uid", required=True, type=int)
        args = parser.parse_args()
        try:
            result = supervised_observe(
                args.binding_config, args.mirror_config, _id(args.connection_id),
                _id(args.repository_id), args.preflight, args.preflight_sha256,
                args.provider_uid,
            )
            print(json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
            return 0
        except (ApplyError, audit_state.AuditStateError, provider.readback.ReadbackError,
                OSError, ValueError, UnicodeError):
            return 2
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--audit-run-id", required=True)
    parser.add_argument("--connection-id", type=int, required=True)
    parser.add_argument("--repository-id", type=int, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--mirror-config", type=Path, required=True)
    args = parser.parse_args()
    try:
        if not args.apply or os.geteuid() == 0:
            raise ApplyError("request_invalid")
        result = run_once(args.audit_run_id, args.connection_id, args.repository_id,
                          args.config, args.mirror_config)
        print(json.dumps({"status": result["status"],
                          "application_id": result.get("application_id")},
                         sort_keys=True, separators=(",", ":")))
        return 0 if result["status"] != "absent" else 2
    except (ApplyError, KeyError, TypeError, ValueError) as exc:
        code = exc.code if isinstance(exc, ApplyError) else "apply_unavailable"
        print(f"Git host application refused: {code}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
