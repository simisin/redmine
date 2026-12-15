#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Load the disabled-by-default root policy for one push-head application."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path


POLICY_PATH = Path("/etc/redmine/git-host-push-head-apply/policy.json")
MAX_ID = 2**63 - 1
MAX_POLICY_BYTES = 32 * 1024
MAX_CONFIG_BYTES = 8192
MAX_TOKEN_BYTES = 2048
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
REF = re.compile(r"refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]{0,200}\Z")
RECORD_KEYS = frozenset({
    "connection_id", "project_id", "repository_id", "provider", "provider_instance",
    "external_project_id", "external_repository_id", "repository_path", "mirror", "remote", "ref",
    "binding_config_path", "mirror_config_path", "token_file_path",
    "binding_config_sha256", "binding_metadata_sha256", "mirror_config_sha256",
    "mirror_metadata_sha256", "token_metadata_sha256",
})


class ApplyPolicyError(ValueError):
    """The Stage C opt-in is absent or cannot be trusted."""


@dataclass(frozen=True)
class ApplyPolicy:
    deployment_id: str
    generation: int
    connection_ids: frozenset[int]
    provider_uid: int
    sha256: str
    bindings: tuple[dict[str, object], ...] = ()

    def binding(self, connection_id: int) -> dict[str, object]:
        for record in self.bindings:
            if record["connection_id"] == connection_id:
                return record.copy()
        raise ApplyPolicyError("policy_unavailable")


def _canonical_path(value: object) -> bool:
    return (isinstance(value, str) and value.isascii() and 1 < len(value) <= 512
            and value.startswith("/") and "//" not in value
            and all(part not in ("", ".", "..") for part in value.split("/")[1:]))


def _record(value: object) -> dict[str, object]:
    from tools import git_host_change_request_readback as readback

    if not isinstance(value, dict) or set(value) != RECORD_KEYS:
        raise ApplyPolicyError("policy_unavailable")
    if any(type(value[key]) is not int or not 0 < value[key] <= MAX_ID
           for key in ("connection_id", "project_id", "repository_id")):
        raise ApplyPolicyError("policy_unavailable")
    if any(not _canonical_path(value[key]) for key in (
            "mirror", "binding_config_path", "mirror_config_path", "token_file_path")):
        raise ApplyPolicyError("policy_unavailable")
    if len({value[key] for key in ("mirror", "binding_config_path", "mirror_config_path",
                                   "token_file_path")}) != 4:
        raise ApplyPolicyError("policy_unavailable")
    if (any(type(value[key]) is not str or SHA256.fullmatch(value[key]) is None
            for key in RECORD_KEYS if key.endswith("_sha256"))
            or type(value["remote"]) is not str or type(value["ref"]) is not str
            or REF.fullmatch(value["ref"]) is None):
        raise ApplyPolicyError("policy_unavailable")
    binding = readback.Binding(
        connection_id=value["connection_id"], project_id=value["project_id"],
        provider=value["provider"], provider_instance=value["provider_instance"],
        external_repository_id=value["external_repository_id"],
        repository_path=value["repository_path"],
        token_file=Path(value["token_file_path"]), external_project_id=value["external_project_id"],
    )
    try:
        readback._validate_binding(binding)
    except readback.ReadbackError as exc:
        raise ApplyPolicyError("policy_unavailable") from exc
    if binding.provider == "gitlab" and binding.provider_instance != "gitlab.com":
        raise ApplyPolicyError("policy_unavailable")
    if binding.provider == "azure_devops":
        organization, project, repository = binding.repository_path.split("/")
        expected_remote = f"https://dev.azure.com/{organization}/{project}/_git/{repository}"
    else:
        host = {"github": "github.com", "gitlab": "gitlab.com",
                "bitbucket": "bitbucket.org"}[binding.provider]
        expected_remote = f"https://{host}/{binding.repository_path}.git"
    if value["remote"] != expected_remote:
        raise ApplyPolicyError("policy_unavailable")
    return value.copy()


def path_metadata_sha256(path: Path, owner_uid: int, owner_gid: int,
                         size_limit: int, *, held_fd: int | None = None) -> str:
    """Pin a no-follow ancestor chain and leaf without reading file contents."""
    if not _canonical_path(str(path)) or owner_uid <= 0 or owner_gid < 0:
        raise ApplyPolicyError("policy_unavailable")
    directory_fds: list[int] = []
    leaf_fd = -1
    try:
        current = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        directory_fds.append(current)
        ancestor_paths = [Path("/")]
        for part in path.parts[1:-1]:
            current = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                              dir_fd=current)
            directory_fds.append(current)
            ancestor_paths.append(ancestor_paths[-1] / part)
        ancestors = []
        for ancestor_path, directory_fd in zip(ancestor_paths, directory_fds):
            info = os.fstat(directory_fd)
            live = ancestor_path.lstat()
            if (not stat.S_ISDIR(info.st_mode) or not stat.S_ISDIR(live.st_mode)
                    or (info.st_dev, info.st_ino, info.st_uid, info.st_gid,
                        info.st_mode, info.st_ctime_ns) !=
                       (live.st_dev, live.st_ino, live.st_uid, live.st_gid,
                        live.st_mode, live.st_ctime_ns)):
                raise ApplyPolicyError("policy_unavailable")
            ancestors.append((str(ancestor_path), info.st_dev, info.st_ino, info.st_uid,
                              info.st_gid, info.st_mode, info.st_ctime_ns))
        parent = os.fstat(current)
        if parent.st_uid != owner_uid or stat.S_IMODE(parent.st_mode) != 0o700:
            raise ApplyPolicyError("policy_unavailable")
        leaf_fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW |
                          os.O_CLOEXEC, dir_fd=current)
        leaf = os.fstat(leaf_fd)
        live_leaf = os.stat(path.name, dir_fd=current, follow_symlinks=False)
        if (leaf.st_dev, leaf.st_ino, leaf.st_uid, leaf.st_gid, leaf.st_mode,
                leaf.st_nlink, leaf.st_size, leaf.st_mtime_ns, leaf.st_ctime_ns) != (
                live_leaf.st_dev, live_leaf.st_ino, live_leaf.st_uid, live_leaf.st_gid,
                live_leaf.st_mode, live_leaf.st_nlink, live_leaf.st_size,
                live_leaf.st_mtime_ns, live_leaf.st_ctime_ns):
            raise ApplyPolicyError("policy_unavailable")
        if held_fd is not None:
            held = os.fstat(held_fd)
            if (held.st_dev, held.st_ino, held.st_uid, held.st_gid, held.st_mode,
                    held.st_nlink, held.st_size, held.st_mtime_ns, held.st_ctime_ns) != (
                    leaf.st_dev, leaf.st_ino, leaf.st_uid, leaf.st_gid, leaf.st_mode,
                    leaf.st_nlink, leaf.st_size, leaf.st_mtime_ns, leaf.st_ctime_ns):
                raise ApplyPolicyError("policy_unavailable")
        if (not stat.S_ISREG(leaf.st_mode) or leaf.st_uid != owner_uid
                or leaf.st_gid != owner_gid or stat.S_IMODE(leaf.st_mode) != 0o600
                or leaf.st_nlink != 1 or not 0 < leaf.st_size <= size_limit):
            raise ApplyPolicyError("policy_unavailable")
        wire = json.dumps({"path": str(path), "ancestors": ancestors,
                           "file": (leaf.st_dev, leaf.st_ino, leaf.st_uid, leaf.st_gid,
                                    leaf.st_mode, leaf.st_nlink, leaf.st_size,
                                    leaf.st_mtime_ns, leaf.st_ctime_ns)},
                          sort_keys=True, separators=(",", ":")).encode("ascii")
        result = hashlib.sha256(b"redmine-stagec-path-metadata-v1\0" + wire).hexdigest()
        for ancestor_path, directory_fd in zip(ancestor_paths, directory_fds):
            info = os.fstat(directory_fd)
            live = ancestor_path.lstat()
            if (info.st_dev, info.st_ino, info.st_ctime_ns) != (
                    live.st_dev, live.st_ino, live.st_ctime_ns):
                raise ApplyPolicyError("policy_unavailable")
        final_leaf = os.stat(path.name, dir_fd=current, follow_symlinks=False)
        if (final_leaf.st_dev, final_leaf.st_ino, final_leaf.st_ctime_ns) != (
                leaf.st_dev, leaf.st_ino, leaf.st_ctime_ns):
            raise ApplyPolicyError("policy_unavailable")
        return result
    except (OSError, ValueError, UnicodeError) as exc:
        raise ApplyPolicyError("policy_unavailable") from exc
    finally:
        if leaf_fd >= 0:
            os.close(leaf_fd)
        for directory_fd in reversed(directory_fds):
            os.close(directory_fd)


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ApplyPolicyError("policy_unavailable")
        result[key] = value
    return result


def parse_policy(raw: bytes) -> ApplyPolicy:
    try:
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_POLICY_BYTES:
            raise ApplyPolicyError("policy_unavailable")
        data = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_pairs)
        if (not isinstance(data, dict)
                or set(data) != {"version", "enabled", "deployment_id", "generation",
                                 "connection_ids", "provider_uid", "bindings"}
                or type(data["version"]) is not int or data["version"] != 2
                or data["enabled"] is not True):
            raise ApplyPolicyError("policy_unavailable")
        deployment = data["deployment_id"]
        if (not isinstance(deployment, str) or uuid.UUID(deployment).version != 4
                or str(uuid.UUID(deployment)) != deployment):
            raise ApplyPolicyError("policy_unavailable")
        generation = data["generation"]
        values = data["connection_ids"]
        provider_uid = data["provider_uid"]
        bindings = data["bindings"]
        if (type(generation) is not int or not 0 < generation <= MAX_ID
                or type(provider_uid) is not int or not 0 < provider_uid < 2**31
                or not isinstance(values, list) or not 1 <= len(values) <= 32
                or any(type(value) is not int or not 0 < value <= MAX_ID for value in values)
                or values != sorted(set(values))
                or not isinstance(bindings, list) or len(bindings) != len(values)):
            raise ApplyPolicyError("policy_unavailable")
        records = tuple(_record(record) for record in bindings)
        if [record["connection_id"] for record in records] != values:
            raise ApplyPolicyError("policy_unavailable")
        all_paths = [record[key] for record in records for key in (
            "binding_config_path", "mirror_config_path", "token_file_path")]
        if len(all_paths) != len(set(all_paths)):
            raise ApplyPolicyError("policy_unavailable")
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        if raw != canonical:
            raise ApplyPolicyError("policy_unavailable")
        return ApplyPolicy(deployment, generation, frozenset(values), provider_uid,
                           hashlib.sha256(raw).hexdigest(), records)
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, OverflowError) as exc:
        raise ApplyPolicyError("policy_unavailable") from exc


def load_policy(path: Path = POLICY_PATH) -> ApplyPolicy:
    """Inspect only an exact root-owned regular file before token or provider I/O."""
    try:
        if not path.is_absolute() or ".." in path.parts or path.resolve(strict=True) != path:
            raise ApplyPolicyError("policy_unavailable")
        for parent in path.parents:
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ApplyPolicyError("policy_unavailable")
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o644 or not 0 < info.st_size <= MAX_POLICY_BYTES):
            raise ApplyPolicyError("policy_unavailable")
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            held = os.fstat(fd)
            if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != (
                    held.st_dev, held.st_ino, held.st_size, held.st_mtime_ns):
                raise ApplyPolicyError("policy_unavailable")
            raw = os.read(fd, MAX_POLICY_BYTES + 1)
            if len(raw) != info.st_size or os.fstat(fd).st_mtime_ns != held.st_mtime_ns:
                raise ApplyPolicyError("policy_unavailable")
        finally:
            os.close(fd)
        return parse_policy(raw)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ApplyPolicyError("policy_unavailable") from exc
