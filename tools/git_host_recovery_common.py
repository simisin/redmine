#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Private, bounded grant and Rails-launch primitives for manual Git recovery."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
import time
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tools.git_host_sync_worker import REF, SHA, SyncError, _json_object, run_bounded

VERIFIER_PATH = Path("/etc/redmine/git-host-recovery/verification.json")
LAUNCH_PATH = Path("/etc/redmine/git-host-recovery/rails-launch.json")
ADMIN_DIRECTORY = Path("/etc/redmine/git-host-recovery")
MAX_FILE = 4096
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
NONCE = re.compile(r"[0-9a-f]{32}\Z")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
CONFIG_KEYS = {"deployment_id", "key_id", "public_key_spki", "repository_lock_dir", "version"}
PAYLOAD_KEYS = {
    "binding_sha256", "challenge", "connection_id", "deployment_id", "expires_at", "external_repository_id",
    "issued_at", "key_fingerprint", "key_id", "nonce", "old_sha", "project_id", "provider",
    "provider_instance", "ref", "repository_id", "snapshot_after_sha256", "snapshot_before_sha256",
    "observation_sha256", "target_sha", "version",
}
ENVELOPE_KEYS = {"payload", "signature", "version"}
BOOT_KEYS = {"DATABASE_URL", "RAILS_MASTER_KEY", "SECRET_KEY_BASE"}
MANIFEST_KEYS = {
    "admin_dev", "admin_ino", "admin_mode", "admin_uid", "deployment_id", "importer_gid",
    "importer_uid", "key_fingerprint", "key_id", "launch_dev", "launch_gid", "launch_ino",
    "launch_mode", "launch_size", "launch_uid", "repository_lock_dir", "verification_sha256", "version",
}


def _admin_identity() -> tuple[tuple[int, ...], dict[Path, os.stat_result]]:
    for parent in (Path("/etc"), Path("/etc/redmine")):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise SyncError("config_unavailable")
    admin = ADMIN_DIRECTORY.lstat()
    if not stat.S_ISDIR(admin.st_mode) or admin.st_uid == os.geteuid() or admin.st_mode & 0o022:
        raise SyncError("config_unavailable")
    files = {}
    for path in (VERIFIER_PATH, LAUNCH_PATH):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != admin.st_uid
                or info.st_nlink != 1 or info.st_mode & 0o022
                or not 0 < info.st_size <= MAX_FILE):
            raise SyncError("config_unavailable")
        files[path] = info
    if files[LAUNCH_PATH].st_mode & 0o777 != 0o640:
        raise SyncError("config_unavailable")
    identity = tuple(value for info in (admin, *files.values())
                     for value in (info.st_dev, info.st_ino, info.st_uid, info.st_gid,
                                   info.st_mode, info.st_size))
    return identity, files


def _admin_file(path: Path) -> bytes:
    if path not in {VERIFIER_PATH, LAUNCH_PATH}:
        raise SyncError("config_unavailable")
    try:
        identity, files = _admin_identity()
        if path == LAUNCH_PATH and files[path].st_gid != os.getegid():
            raise SyncError("config_unavailable")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            opened = os.fstat(fd)
            expected = files[path]
            if (opened.st_dev, opened.st_ino, opened.st_mode, opened.st_uid, opened.st_gid, opened.st_size) != (
                    expected.st_dev, expected.st_ino, expected.st_mode, expected.st_uid, expected.st_gid, expected.st_size):
                raise SyncError("config_unavailable")
            raw = os.read(fd, MAX_FILE + 1)
        finally:
            os.close(fd)
        if len(raw) > MAX_FILE or _admin_identity()[0] != identity:
            raise SyncError("config_unavailable")
        return raw
    except (OSError, ValueError) as exc:
        raise SyncError("config_unavailable") from exc


def _verifier_data(raw: bytes) -> tuple[dict[str, Any], bytes, str]:
    data = _json_object(raw, "config_unavailable")
    if set(data) != CONFIG_KEYS or type(data["version"]) is not int or data["version"] != 1:
        raise SyncError("config_unavailable")
    if (not isinstance(data["deployment_id"], str) or not UUID.fullmatch(data["deployment_id"])
            or not isinstance(data["key_id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", data["key_id"])):
        raise SyncError("config_unavailable")
    directory = data["repository_lock_dir"]
    if not isinstance(directory, str) or not directory.startswith("/") or directory != os.path.normpath(directory):
        raise SyncError("config_unavailable")
    if not isinstance(data["public_key_spki"], str):
        raise SyncError("config_unavailable")
    try:
        public_bytes = base64.b64decode(data["public_key_spki"], validate=True)
        public = serialization.load_der_public_key(public_bytes)
    except (ValueError, TypeError) as exc:
        raise SyncError("config_unavailable") from exc
    if not isinstance(public, Ed25519PublicKey):
        raise SyncError("config_unavailable")
    spki = public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if spki != public_bytes:
        raise SyncError("config_unavailable")
    return data, spki, hashlib.sha256(raw).hexdigest()


def pinned_lock_directory() -> str:
    """Check the public verifier without opening confidential launch settings."""
    config, _, _ = _verifier_data(_admin_file(VERIFIER_PATH))
    return config["repository_lock_dir"]


def verifier() -> tuple[dict[str, Any], bytes, str]:
    _admin_file(LAUNCH_PATH)
    return _verifier_data(_admin_file(VERIFIER_PATH))


def _owned_file(path: Path) -> bytes:
    try:
        if not path.is_absolute() or ".." in path.parts or path != Path(os.path.normpath(path)):
            raise SyncError("grant_unavailable")
        parent = path.parent
        for component in (parent, *parent.parents):
            if component.is_symlink():
                raise SyncError("grant_unavailable")
        info = parent.lstat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise SyncError("grant_unavailable")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            opened = os.fstat(fd)
            actual = path.lstat()
            if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != os.geteuid()
                    or opened.st_nlink != 1 or opened.st_mode & 0o777 != 0o600
                    or not 0 < opened.st_size <= MAX_FILE
                    or (opened.st_dev, opened.st_ino, opened.st_mode, opened.st_uid) !=
                    (actual.st_dev, actual.st_ino, actual.st_mode, actual.st_uid)):
                raise SyncError("grant_unavailable")
            raw = os.read(fd, MAX_FILE + 1)
        finally:
            os.close(fd)
        if len(raw) > MAX_FILE:
            raise SyncError("grant_unavailable")
        return raw
    except OSError as exc:
        raise SyncError("grant_unavailable") from exc


def write_private(path: Path, raw: bytes) -> None:
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_FILE:
        raise SyncError("grant_unavailable")
    parent = path.parent
    try:
        if (not path.is_absolute() or ".." in path.parts or path != Path(os.path.normpath(path))
                or parent.resolve(strict=True) != parent):
            raise SyncError("grant_unavailable")
        before = parent.lstat()
        if not stat.S_ISDIR(before.st_mode) or before.st_uid != os.geteuid() or before.st_mode & 0o077:
            raise SyncError("grant_unavailable")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            remaining = memoryview(raw)
            while remaining:
                written = os.write(fd, remaining)
                if written <= 0:
                    raise SyncError("grant_unavailable")
                remaining = remaining[written:]
            os.fsync(fd)
            actual = os.fstat(fd)
            after = parent.lstat()
            if (actual.st_uid != os.geteuid() or actual.st_mode & 0o777 != 0o600 or actual.st_nlink != 1
                    or (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino)):
                raise SyncError("grant_unavailable")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        finally:
            os.close(fd)
    except OSError as exc:
        raise SyncError("grant_unavailable") from exc


def operator_verifier(manifest_path: Path) -> tuple[dict[str, Any], bytes, str, str, tuple[int, ...]]:
    if os.geteuid() == 0:
        raise SyncError("config_unavailable")
    manifest_raw = _owned_file(manifest_path)
    manifest = _json_object(manifest_raw, "config_unavailable")
    if (set(manifest) != MANIFEST_KEYS or type(manifest["version"]) is not int or manifest["version"] != 1
            or json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode() != manifest_raw):
        raise SyncError("config_unavailable")
    if any(type(manifest[key]) is not int or not 0 < manifest[key] <= 2**31 - 1
           for key in ("importer_uid", "importer_gid")):
        raise SyncError("config_unavailable")
    identity, files = _admin_identity()
    admin = ADMIN_DIRECTORY.lstat()
    launch = files[LAUNCH_PATH]
    config, spki, digest = _verifier_data(_admin_file(VERIFIER_PATH))
    expected = {
        "version": 1, "deployment_id": config["deployment_id"], "key_id": config["key_id"],
        "key_fingerprint": hashlib.sha256(spki).hexdigest(), "verification_sha256": digest,
        "repository_lock_dir": config["repository_lock_dir"], "admin_uid": admin.st_uid,
        "admin_dev": admin.st_dev, "admin_ino": admin.st_ino, "admin_mode": admin.st_mode,
        "launch_dev": launch.st_dev, "launch_ino": launch.st_ino, "launch_uid": launch.st_uid,
        "launch_gid": launch.st_gid, "launch_mode": launch.st_mode, "launch_size": launch.st_size,
        "importer_uid": manifest["importer_uid"], "importer_gid": manifest["importer_gid"],
    }
    if (any(type(manifest[key]) is not type(value) or manifest[key] != value for key, value in expected.items())
            or manifest["importer_uid"] in {0, os.geteuid(), admin.st_uid}
            or manifest["importer_gid"] != launch.st_gid
            or manifest["importer_gid"] in {os.getegid(), *os.getgroups()}
            or os.access(LAUNCH_PATH, os.R_OK, effective_ids=True)
            or _admin_identity()[0] != identity):
        raise SyncError("config_unavailable")
    return config, spki, digest, hashlib.sha256(manifest_raw).hexdigest(), identity


def grant(path: Path) -> tuple[dict[str, Any], str]:
    raw = _owned_file(path)
    digest = hashlib.sha256(raw).hexdigest()
    envelope = _json_object(raw, "grant_invalid")
    if set(envelope) != ENVELOPE_KEYS or type(envelope["version"]) is not int or envelope["version"] != 1:
        raise SyncError("grant_invalid")
    try:
        payload_bytes = base64.b64decode(envelope["payload"], validate=True)
        signature = base64.b64decode(envelope["signature"], validate=True)
    except (TypeError, ValueError) as exc:
        raise SyncError("grant_invalid") from exc
    if not 0 < len(payload_bytes) <= 3072 or len(signature) != 64:
        raise SyncError("grant_invalid")
    data = _json_object(payload_bytes, "grant_invalid")
    if set(data) != PAYLOAD_KEYS or json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode() != payload_bytes:
        raise SyncError("grant_invalid")
    config, spki, _ = verifier()
    now = int(time.time())
    ids = (data["connection_id"], data["repository_id"], data["project_id"])
    if (any(type(value) is not int or not 0 < value <= 2**63 - 1 for value in ids)
            or type(data["version"]) is not int or data["version"] != 1
            or data["deployment_id"] != config["deployment_id"]
            or data["key_id"] != config["key_id"]
            or not isinstance(data["binding_sha256"], str) or not DIGEST.fullmatch(data["binding_sha256"])
            or data["key_fingerprint"] != hashlib.sha256(spki).hexdigest()
            or not isinstance(data["nonce"], str) or not NONCE.fullmatch(data["nonce"])
            or not isinstance(data["challenge"], str) or not NONCE.fullmatch(data["challenge"])
            or any(not isinstance(data[key], str) or not DIGEST.fullmatch(data[key]) for key in (
                "snapshot_before_sha256", "snapshot_after_sha256", "observation_sha256"))
            or not isinstance(data["provider"], str)
            or data["provider"] not in {"github", "gitlab", "bitbucket", "azure_devops"}
            or not all(isinstance(data[key], str) and data[key].isascii() for key in ("provider_instance", "external_repository_id"))
            or not isinstance(data["ref"], str) or not REF.fullmatch(data["ref"])
            or ".." in data["ref"] or "//" in data["ref"]
            or not all(isinstance(data[key], str) and SHA.fullmatch(data[key]) and data[key] != "0" * 40 for key in ("old_sha", "target_sha"))
            or data["old_sha"] == data["target_sha"]
            or type(data["issued_at"]) is not int or type(data["expires_at"]) is not int
            or not data["issued_at"] <= now + 30 or not now < data["expires_at"] <= data["issued_at"] + 300):
        raise SyncError("grant_invalid")
    try:
        serialization.load_der_public_key(spki).verify(signature, payload_bytes)
    except (ValueError, InvalidSignature) as exc:
        raise SyncError("grant_invalid") from exc
    return data, digest


def rails_environment(*, registry: str | None = None, root: str | None = None) -> dict[str, str]:
    raw = _admin_file(LAUNCH_PATH)
    data = _json_object(raw, "config_unavailable")
    if (set(data) != {"version", "env"} or type(data["version"]) is not int
            or data["version"] != 1 or not isinstance(data["env"], dict)):
        raise SyncError("config_unavailable")
    if set(data["env"]) - BOOT_KEYS or any(not isinstance(value, str) or "\x00" in value for value in data["env"].values()):
        raise SyncError("config_unavailable")
    result = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C.UTF-8", "HOME": os.devnull,
              "RAILS_ENV": "production", "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1",
              "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
              "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": "1",
              "GIT_CONFIG_KEY_0": "protocol.allow", "GIT_CONFIG_VALUE_0": "never"}
    result.update(data["env"])
    if registry is not None and root is not None:
        result["REDMINE_GIT_SYNC_REGISTRY"] = registry
        result["REDMINE_GIT_SYNC_MIRROR_ROOT"] = root
    if hashlib.sha256(_admin_file(LAUNCH_PATH)).digest() != hashlib.sha256(raw).digest():
        raise SyncError("config_unavailable")
    return result


def native_recovery():
    """Select the same policy-checked SQLite worker as regular signed imports."""
    if "REDMINE_GIT_SYNC_NATIVE_SQLITE_DB" not in os.environ:
        return None
    from tools.git_host_sync_worker import Bridge

    backend = Bridge().native
    if backend is None or getattr(backend, "applications_only", False):
        raise SyncError("config_unavailable")
    from python_core_git_recovery import NativeRecovery
    return NativeRecovery(backend)


def rails_call(script: Path, arguments: list[str], *, timeout: float = 60,
               registry: str | None = None, root: str | None = None,
               bind_launch_digest: bool = False) -> dict[str, Any]:
    from tools.git_host_sync_worker import RAILS, ROOT

    launch_digest = hashlib.sha256(_admin_file(LAUNCH_PATH)).hexdigest()
    environment = rails_environment(registry=registry, root=root)
    if hashlib.sha256(_admin_file(LAUNCH_PATH)).hexdigest() != launch_digest:
        raise SyncError("config_changed")
    command = [str(RAILS), "runner", str(script), *arguments]
    if bind_launch_digest:
        command.append(launch_digest)
    code, output = run_bounded(
        command,
        timeout=timeout, output_limit=8192, memory_limit=2 * 1024**3,
        failure_code="bridge_failed", cwd=ROOT,
        env=environment,
    )
    if hashlib.sha256(_admin_file(LAUNCH_PATH)).hexdigest() != launch_digest:
        raise SyncError("config_changed")
    if code != 0 or output.count(b"\n") != 1:
        raise SyncError("bridge_failed")
    return _json_object(output, "bridge_failed")
