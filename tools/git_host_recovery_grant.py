#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Issue one operator grant from fresh provider and importer binding observations."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import stat
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_readback as readback  # noqa: E402
from tools import git_host_sync_provider_head as provider_head  # noqa: E402
from tools.git_host_recovery_common import (  # noqa: E402
    NONCE, _owned_file, operator_verifier, write_private,
)
from tools.git_host_sync_worker import SHA, SyncError, _json_object  # noqa: E402

SNAPSHOT_KEYS = {"binding", "captured_at_ms", "challenge", "deployment_id", "snapshot_id", "version"}


def _snapshot(path: Path, challenge: str, deployment_id: str) -> tuple[dict[str, object], str]:
    raw = _owned_file(path)
    data = _json_object(raw, "snapshot_invalid")
    if (set(data) != SNAPSHOT_KEYS or type(data["version"]) is not int or data["version"] != 1
            or data["challenge"] != challenge or data["deployment_id"] != deployment_id
            or not isinstance(data["snapshot_id"], str) or not NONCE.fullmatch(data["snapshot_id"])
            or type(data["captured_at_ms"]) is not int or data["captured_at_ms"] <= 0
            or not isinstance(data["binding"], dict)
            or json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii") != raw):
        raise SyncError("snapshot_invalid")
    return data, hashlib.sha256(raw).hexdigest()


def _absent_after(path: Path) -> None:
    parent = path.parent
    try:
        if (not path.is_absolute() or ".." in path.parts or path != Path(os.path.normpath(path))
                or parent.resolve(strict=True) != parent or path.exists() or path.is_symlink()):
            raise SyncError("snapshot_invalid")
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise SyncError("snapshot_invalid")
    except OSError as exc:
        raise SyncError("snapshot_invalid") from exc


class SnapshotBridge:
    def __init__(self, before_path: Path, after_path: Path, challenge: str, deployment_id: str):
        self.before, self.before_digest = _snapshot(before_path, challenge, deployment_id)
        _absent_after(after_path)
        self.after_path = after_path
        self.challenge = challenge
        self.deployment_id = deployment_id
        self.after_digest = None
        self.calls = 0

    def __call__(self, connection_id: int, repository_id: int, timeout: float) -> dict[str, object]:
        if self.calls == 0:
            self.calls = 1
            captured = self.before["captured_at_ms"]
            now = time.time_ns() // 1_000_000
            if captured > now or now - captured > 60_000:
                raise SyncError("snapshot_stale")
            binding = self.before["binding"]
        elif self.calls == 1:
            self.calls = 2
            started_ms = time.time_ns() // 1_000_000
            wait = min(60.0, timeout)
            if wait <= 0:
                raise SyncError("snapshot_timeout")
            deadline = time.monotonic() + wait
            print(json.dumps({"status": "awaiting_after_snapshot", "challenge": self.challenge,
                              "deadline_utc": int(time.time() + wait)}, separators=(",", ":")),
                  file=sys.stderr, flush=True)
            while True:
                if self.after_path.exists() or self.after_path.is_symlink():
                    after, digest = _snapshot(self.after_path, self.challenge, self.deployment_id)
                    now = time.time_ns() // 1_000_000
                    if (after["captured_at_ms"] < started_ms or after["captured_at_ms"] > now
                            or after["snapshot_id"] == self.before["snapshot_id"]
                            or after["binding"] != self.before["binding"]):
                        raise SyncError("snapshot_mismatch")
                    self.after_digest = digest
                    binding = after["binding"]
                    break
                if time.monotonic() >= deadline:
                    raise SyncError("snapshot_timeout")
                time.sleep(0.05)
        else:
            raise SyncError("snapshot_invalid")
        if (binding.get("connection_id") != connection_id or binding.get("repository_id") != repository_id
                or binding.get("work_present") is not False):
            raise SyncError("binding_mismatch")
        return binding


def issue(binding_path: Path, mirror_path: Path, key_path: Path, manifest_path: Path,
          before_path: Path, after_path: Path, output_path: Path, challenge: str,
          connection_id: int, repository_id: int, expected_head: str) -> dict[str, object]:
    if (os.geteuid() == 0 or not isinstance(challenge, str) or not NONCE.fullmatch(challenge)
            or not isinstance(expected_head, str) or not SHA.fullmatch(expected_head)
            or expected_head == "0" * 40):
        raise SyncError("grant_invalid")
    verifier_identity = operator_verifier(manifest_path)
    config, spki = verifier_identity[:2]
    binding = readback.read_config(binding_path)
    mirror_binding = provider_head.mirror_fetch.read_config(mirror_path)
    if binding.connection_id != connection_id:
        raise SyncError("binding_mismatch")
    reader = SnapshotBridge(before_path, after_path, challenge, config["deployment_id"])
    observation = provider_head.observe(
        binding_path, mirror_path, connection_id, repository_id, bridge=reader
    )
    if (reader.calls != 2 or reader.after_digest is None
            or not isinstance(observation, dict)
            or observation.get("provider_head_sha") != expected_head
            or readback.read_config(binding_path) != binding
            or provider_head.mirror_fetch.read_config(mirror_path) != mirror_binding
            or operator_verifier(manifest_path) != verifier_identity):
        raise SyncError("observation_changed")
    details = reader.before["binding"]
    provider_head._check_binding(binding, repository_id, provider_head._mirror_binding(binding, mirror_binding), details)
    if details["work_present"] or not isinstance(details["checkpoint_sha"], str):
        raise SyncError("grant_unavailable")
    key = serialization.load_pem_private_key(_owned_file(key_path), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SyncError("key_invalid")
    if key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) != spki:
        raise SyncError("key_invalid")
    now = int(time.time())
    observation_raw = json.dumps(observation, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    payload = {
        "version": 1, "connection_id": connection_id, "repository_id": repository_id,
        "project_id": binding.project_id, "provider": binding.provider,
        "provider_instance": binding.provider_instance,
        "external_repository_id": binding.external_repository_id,
        "binding_sha256": details["binding_sha256"], "deployment_id": config["deployment_id"],
        "ref": details["checkpoint_ref"], "old_sha": details["checkpoint_sha"],
        "target_sha": expected_head, "key_id": config["key_id"],
        "key_fingerprint": hashlib.sha256(spki).hexdigest(), "nonce": secrets.token_hex(16),
        "challenge": challenge, "snapshot_before_sha256": reader.before_digest,
        "snapshot_after_sha256": reader.after_digest,
        "observation_sha256": hashlib.sha256(observation_raw).hexdigest(),
        "issued_at": now, "expires_at": now + 300,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    signature = key.sign(raw)
    envelope = json.dumps({"version": 1, "payload": base64.b64encode(raw).decode("ascii"),
                           "signature": base64.b64encode(signature).decode("ascii")},
                          sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(envelope) > 4096 or operator_verifier(manifest_path) != verifier_identity:
        raise SyncError("config_changed")
    write_private(output_path, envelope)
    return {"status": "issued", "grant_file": str(output_path)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("binding-config", "mirror-config", "key-file", "manifest", "before-snapshot", "after-snapshot", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--challenge", required=True)
    parser.add_argument("--connection-id", required=True, type=int)
    parser.add_argument("--repository-id", required=True, type=int)
    parser.add_argument("--expected-head", required=True)
    args = parser.parse_args()
    try:
        result = issue(args.binding_config, args.mirror_config, args.key_file, args.manifest,
                       args.before_snapshot, args.after_snapshot, args.output, args.challenge,
                       args.connection_id, args.repository_id, args.expected_head)
    except (SyncError, readback.ReadbackError, OSError, ValueError, TypeError) as exc:
        code = exc.code if isinstance(exc, (SyncError, readback.ReadbackError)) else "grant_failed"
        print(f"Recovery grant refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
