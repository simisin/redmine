#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Read one configured provider branch head for bounded sync investigation."""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_readback as readback  # noqa: E402
from tools import git_host_rails_broker_client as broker  # noqa: E402
from tools import git_host_mirror_fetch as mirror_fetch  # noqa: E402
from tools.git_host_sync_worker import GIT, REF, SHA, SyncError, run_bounded, safe_git_environment  # noqa: E402


MAX_ELAPSED = 150.0
MAX_OUTPUT_BYTES = 8192


def _remaining(started: float) -> float:
    remaining = MAX_ELAPSED - (time.monotonic() - started)
    if remaining <= 0:
        raise readback.ReadbackError("deadline_exceeded")
    return remaining


def _sync_binding(connection_id: int, repository_id: int, timeout: float) -> dict[str, object]:
    try:
        return broker.call(
            "readback", ["sync_binding", str(connection_id), str(repository_id)],
            timeout=min(60, timeout), output_limit=readback.MAX_BRIDGE_BYTES,
        )
    except broker.BrokerError as exc:
        raise readback.ReadbackError(exc.code) from exc


def _check_binding(
    binding: readback.Binding, repository_id: int, ref: str, details: dict[str, object]
) -> None:
    expected = {
        "status": "ready", "connection_id": binding.connection_id,
        "repository_id": repository_id, "project_id": binding.project_id,
        "provider": binding.provider, "provider_instance": binding.provider_instance,
        "external_repository_id": binding.external_repository_id,
    }
    if not isinstance(details, dict) or set(details) != set(expected) | {
        "checkpoint_ref", "checkpoint_sha", "binding_sha256", "work_present"
    }:
        raise readback.ReadbackError("binding_mismatch")
    if any(type(details[key]) is not type(value) or details[key] != value for key, value in expected.items()):
        raise readback.ReadbackError("binding_mismatch")
    checkpoint_ref, checkpoint_sha = details["checkpoint_ref"], details["checkpoint_sha"]
    digest = details["binding_sha256"]
    if (not isinstance(digest, str) or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)
            or type(details["work_present"]) is not bool):
        raise readback.ReadbackError("binding_mismatch")
    if checkpoint_ref is None and checkpoint_sha is None:
        return
    if (checkpoint_ref != ref or not isinstance(checkpoint_sha, str)
            or not SHA.fullmatch(checkpoint_sha) or checkpoint_sha == "0" * 40):
        raise readback.ReadbackError("binding_mismatch")


def _mirror_binding(binding: readback.Binding, config: tuple[Path, str, str, str]) -> str:
    _, provider, remote, ref = config
    if provider != binding.provider or (
        provider != "azure_devops" and binding.provider_instance != mirror_fetch.HOSTS[provider]
    ):
        raise readback.ReadbackError("binding_mismatch")
    if provider == "azure_devops":
        organization, project, repository = binding.repository_path.split("/")
        expected = f"https://dev.azure.com/{organization}/{project}/_git/{repository}"
    else:
        expected = f"https://{mirror_fetch.HOSTS[provider]}/{binding.repository_path}.git"
    if remote != expected or not REF.fullmatch(ref):
        raise readback.ReadbackError("binding_mismatch")
    return ref


def _check_ref(ref: str) -> None:
    try:
        code, output = run_bounded(
            [str(GIT), "check-ref-format", ref], timeout=5, output_limit=1024,
            memory_limit=128 * 1024**2, failure_code="ref_invalid",
            cwd=readback.ROOT, env=safe_git_environment(),
        )
        if code != 0 or output:
            raise readback.ReadbackError("ref_invalid")
    except (SyncError, OSError) as exc:
        raise readback.ReadbackError("ref_invalid") from exc


def _headers(binding: readback.Binding, token: str) -> dict[str, str]:
    headers = {"Accept": "application/json", "User-Agent": "redmine-git-provider-head/1"}
    if binding.provider == "github":
        headers.update({"Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28"})
    elif binding.provider == "gitlab":
        headers["PRIVATE-TOKEN"] = token
    elif binding.provider == "bitbucket":
        headers["Authorization"] = f"Bearer {token}"
    else:
        headers["Authorization"] = "Basic " + base64.b64encode(f":{token}".encode("ascii")).decode("ascii")
    return headers


def _endpoints(binding: readback.Binding, ref: str) -> tuple[str, str, str]:
    branch = ref.removeprefix("refs/heads/")
    path = binding.repository_path
    if binding.provider == "github":
        return "api.github.com", f"/repos/{path}", f"/repos/{path}/git/ref/heads/{branch}"
    if binding.provider == "gitlab":
        base = f"/api/v4/projects/{binding.external_repository_id}"
        return "gitlab.com", base, f"{base}/repository/branches/{quote(branch, safe='')}"
    if binding.provider == "bitbucket":
        base = f"/2.0/repositories/{path}"
        return "api.bitbucket.org", base, f"{base}/refs/branches/{quote(branch, safe='')}"
    organization, project, _ = path.split("/")
    base = f"/{organization}/{project}/_apis/git/repositories/{binding.external_repository_id}"
    return "dev.azure.com", f"{base}?api-version=7.1", (
        f"{base}/refs?filter={quote('heads/' + branch, safe='')}&$top=2&api-version=7.1"
    )


def _metadata(binding: readback.Binding, payload: dict[str, object]) -> tuple[object, ...]:
    path = binding.repository_path
    identity = binding.external_repository_id
    if binding.provider == "github":
        normalized = (payload.get("id"), payload.get("full_name"))
        expected = (int(identity), path)
    elif binding.provider == "gitlab":
        normalized = (payload.get("id"), payload.get("path_with_namespace"))
        expected = (int(identity), path)
    elif binding.provider == "bitbucket":
        normalized = (payload.get("uuid"), payload.get("full_name"), payload.get("scm"))
        expected = (identity, path, "git")
    else:
        project = payload.get("project")
        if not isinstance(project, dict):
            raise readback.ReadbackError("repository_mismatch")
        _, project_name, repository_name = path.split("/")
        remote = f"https://dev.azure.com/{path.split('/')[0]}/{project_name}/_git/{repository_name}"
        normalized = (
            payload.get("id"), payload.get("name"), project.get("id"),
            project.get("name"), payload.get("remoteUrl"),
        )
        expected = (identity, repository_name, binding.external_project_id, project_name, remote)
    if any(type(value) is not type(want) or value != want for value, want in zip(normalized, expected, strict=True)):
        raise readback.ReadbackError("repository_mismatch")
    return normalized


def _head(provider: str, ref: str, payload: dict[str, object]) -> str:
    branch = ref.removeprefix("refs/heads/")
    if provider == "github":
        item = payload.get("object")
        if payload.get("ref") != ref or not isinstance(item, dict) or item.get("type") != "commit":
            raise readback.ReadbackError("response_invalid")
        sha = item.get("sha")
    elif provider == "gitlab":
        item = payload.get("commit")
        if payload.get("name") != branch or not isinstance(item, dict):
            raise readback.ReadbackError("response_invalid")
        sha = item.get("id")
    elif provider == "bitbucket":
        item = payload.get("target")
        if payload.get("name") != branch or not isinstance(item, dict):
            raise readback.ReadbackError("response_invalid")
        sha = item.get("hash")
    else:
        values = payload.get("value")
        if (type(payload.get("count")) is not int or payload["count"] != 1
                or not isinstance(values, list) or len(values) != 1
                or not isinstance(values[0], dict) or values[0].get("name") != ref):
            raise readback.ReadbackError("response_invalid")
        sha = values[0].get("objectId")
    if not isinstance(sha, str) or not SHA.fullmatch(sha) or sha == "0" * 40:
        raise readback.ReadbackError("response_invalid")
    return sha


def observe(
    binding_config: Path, mirror_config: Path, connection_id: int, repository_id: int,
    *,
    bridge: Callable[[int, int, float], dict[str, object]] = _sync_binding,
    fetch: Callable[..., dict[str, object]] = readback.fetch_json,
    token_reader: Callable[[Path], str] = readback._read_token,
) -> dict[str, object]:
    if os.geteuid() == 0:
        raise readback.ReadbackError("config_unavailable")
    started = time.monotonic()
    binding = readback.read_config(binding_config)
    if binding.connection_id != connection_id:
        raise readback.ReadbackError("binding_mismatch")
    try:
        mirror = mirror_fetch.read_config(mirror_config)
    except SyncError as exc:
        raise readback.ReadbackError("config_unavailable") from exc
    ref = _mirror_binding(binding, mirror)
    _check_ref(ref)
    before = bridge(connection_id, repository_id, min(60, _remaining(started)))
    _check_binding(binding, repository_id, ref, before)
    token = token_reader(binding.token_file)
    host, metadata_path, branch_path = _endpoints(binding, ref)
    headers = _headers(binding, token)
    first = _metadata(binding, fetch(host, metadata_path, headers, timeout=min(20, _remaining(started))))
    sha = _head(binding.provider, ref, fetch(host, branch_path, headers, timeout=min(20, _remaining(started))))
    last = _metadata(binding, fetch(host, metadata_path, headers, timeout=min(20, _remaining(started))))
    if first != last:
        raise readback.ReadbackError("repository_mismatch")
    after = bridge(connection_id, repository_id, min(60, _remaining(started)))
    _check_binding(binding, repository_id, ref, after)
    if after != before or readback.read_config(binding_config) != binding:
        raise readback.ReadbackError("binding_mismatch")
    try:
        if mirror_fetch.read_config(mirror_config) != mirror:
            raise readback.ReadbackError("binding_mismatch")
    except SyncError as exc:
        raise readback.ReadbackError("config_unavailable") from exc
    _remaining(started)
    return {
        "connection_id": connection_id, "repository_id": repository_id,
        "provider": binding.provider, "ref": ref, "provider_head_sha": sha,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "source": "provider_api", "authoritative": False, "persisted": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding-config", required=True, type=Path)
    parser.add_argument("--mirror-config", required=True, type=Path)
    parser.add_argument("--connection-id", required=True)
    parser.add_argument("--repository-id", required=True)
    parser.add_argument("--fetch", action="store_true", help="Explicitly allow three provider API GETs")
    args = parser.parse_args()
    try:
        if not args.fetch:
            raise readback.ReadbackError("fetch_required")
        if not args.connection_id.isdecimal() or not args.repository_id.isdecimal():
            raise readback.ReadbackError("binding_invalid")
        connection_id = readback._positive_id(int(args.connection_id))
        repository_id = readback._positive_id(int(args.repository_id))
        result = json.dumps(
            observe(args.binding_config, args.mirror_config, connection_id, repository_id),
            separators=(",", ":"), ensure_ascii=True,
        )
        if len(result.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise readback.ReadbackError("response_too_large")
    except (readback.ReadbackError, SyncError, OSError, UnicodeError, ValueError) as exc:
        code = exc.code if isinstance(exc, (readback.ReadbackError, SyncError)) else "readback_failed"
        print(f"Provider head readback refused: {code}", file=sys.stderr)
        return 2
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
