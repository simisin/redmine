#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Read one bound change request from a provider API and compare the event journal."""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import math
import os
import re
import signal
import socket
import ssl
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.git_host_mirror_fetch import _public_ipv4, _safe_owned_file  # noqa: E402
from tools.git_host_sync_worker import (  # noqa: E402
    MAX_ID, RAILS, ROOT, SyncError, _json_object, _unique_object, run_bounded, safe_git_environment,
)


BRIDGE = ROOT / "tools" / "git_host_change_request_readback_bridge.rb"
MAX_CONFIG_BYTES = 8192
MAX_TOKEN_BYTES = 2048
MAX_BRIDGE_BYTES = 8192
MAX_RESPONSE_BYTES = 256 * 1024
MAX_HEADER_BYTES = 8192
MAX_JSON_DEPTH = 32
MAX_OUTPUT_BYTES = 8192
PATH_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
DECIMAL_ID = re.compile(r"[1-9][0-9]{0,19}\Z")
GUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
BITBUCKET_UUID = re.compile(r"\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}\Z")
PROVIDERS = frozenset({"github", "gitlab", "bitbucket", "azure_devops"})


class ReadbackError(Exception):
    """A readback refusal with no credential or provider response detail."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Binding:
    connection_id: int
    project_id: int
    provider: str
    provider_instance: str
    external_repository_id: str
    repository_path: str
    token_file: Path
    external_project_id: str | None = None


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise ReadbackError("binding_invalid")
    return value


def _canonical_gitlab_host(value: str) -> bool:
    if not isinstance(value, str) or not 1 < len(value) <= 253 or value.lower() != value:
        return False
    parts = value.split(".")
    return len(parts) >= 2 and not value.replace(".", "").isdigit() and all(
        HOST_LABEL.fullmatch(part) for part in parts
    )


def _validate_binding(binding: Binding) -> None:
    _positive_id(binding.connection_id)
    _positive_id(binding.project_id)
    if not isinstance(binding.provider, str) or binding.provider not in PROVIDERS or not isinstance(binding.external_repository_id, str) or not isinstance(binding.provider_instance, str):
        raise ReadbackError("binding_invalid")
    expected_instance = {"github": "github.com", "bitbucket": "bitbucket.org"}.get(binding.provider)
    if expected_instance and binding.provider_instance != expected_instance:
        raise ReadbackError("binding_invalid")
    if binding.provider == "gitlab" and not _canonical_gitlab_host(binding.provider_instance):
        raise ReadbackError("binding_invalid")
    if binding.provider == "azure_devops":
        if not GUID.fullmatch(binding.external_repository_id) or not isinstance(binding.external_project_id, str) or not GUID.fullmatch(binding.external_project_id):
            raise ReadbackError("binding_invalid")
    elif binding.external_project_id is not None:
        raise ReadbackError("binding_invalid")
    elif binding.provider == "bitbucket":
        if not BITBUCKET_UUID.fullmatch(binding.external_repository_id):
            raise ReadbackError("binding_invalid")
    elif not DECIMAL_ID.fullmatch(binding.external_repository_id):
        raise ReadbackError("binding_invalid")

    path = binding.repository_path
    if not isinstance(path, str) or len(path) > 255 or not path.isascii():
        raise ReadbackError("binding_invalid")
    parts = path.split("/")
    count = len(parts)
    if ((binding.provider in {"github", "bitbucket"} and count != 2)
            or (binding.provider == "gitlab" and not 2 <= count <= 8)
            or (binding.provider == "azure_devops" and count != 3)):
        raise ReadbackError("binding_invalid")
    if not all(PATH_PART.fullmatch(part) and part not in {".", ".."} for part in parts):
        raise ReadbackError("binding_invalid")
    if binding.provider == "azure_devops" and binding.provider_instance != f"dev.azure.com/{parts[0]}":
        raise ReadbackError("binding_invalid")


def read_config(path: Path) -> Binding:
    """Read an exact owner-only binding without loading a credential yet."""
    if os.geteuid() == 0:
        raise ReadbackError("config_unavailable")
    try:
        payload = _json_object(_safe_owned_file(path, MAX_CONFIG_BYTES), "config_unavailable")
        common = {
            "version", "connection_id", "project_id", "provider", "provider_instance",
            "external_repository_id", "repository_path", "token_file",
        }
        if payload.get("provider") == "azure_devops":
            common.add("external_project_id")
        if set(payload) != common or type(payload["version"]) is not int or payload["version"] != 1:
            raise ReadbackError("config_unavailable")
        if any(not isinstance(payload[key], str) for key in common - {"version", "connection_id", "project_id"}):
            raise ReadbackError("config_unavailable")
        token_file = Path(payload["token_file"])
        binding = Binding(
            connection_id=_positive_id(payload["connection_id"]),
            project_id=_positive_id(payload["project_id"]),
            provider=payload["provider"],
            provider_instance=payload["provider_instance"],
            external_repository_id=payload["external_repository_id"],
            repository_path=payload["repository_path"],
            token_file=token_file,
            external_project_id=payload.get("external_project_id"),
        )
        _validate_binding(binding)
        if not token_file.is_absolute() or ".." in token_file.parts:
            raise ReadbackError("config_unavailable")
        return binding
    except (KeyError, TypeError, ValueError, SyncError, OSError, ReadbackError) as exc:
        raise ReadbackError("config_unavailable") from exc


def _read_token(path: Path) -> str:
    try:
        raw = _safe_owned_file(path, MAX_TOKEN_BYTES + 1)
        token = raw.removesuffix(b"\n")
        if not 8 <= len(token) <= MAX_TOKEN_BYTES or not all(33 <= byte <= 126 for byte in token):
            raise ReadbackError("credential_unavailable")
        return token.decode("ascii")
    except (OSError, UnicodeDecodeError, SyncError, ReadbackError) as exc:
        raise ReadbackError("credential_unavailable") from exc


def bridge_details(connection_id: int, number: int) -> dict[str, object]:
    """Read a bounded active binding and journal snapshot from Rails."""
    try:
        code, output = run_bounded(
            [str(RAILS), "runner", str(BRIDGE), str(connection_id), str(number)],
            timeout=60, output_limit=MAX_BRIDGE_BYTES,
            memory_limit=2 * 1024**3, failure_code="bridge_failed", cwd=ROOT,
            env=safe_git_environment(),
        )
        if code != 0 or output.count(b"\n") != 1:
            raise ReadbackError("bridge_failed")
        return _json_object(output, "bridge_failed")
    except (SyncError, OSError) as exc:
        raise ReadbackError("bridge_failed") from exc


def _check_bridge(binding: Binding, number: int, details: dict[str, object]) -> dict[str, object] | None:
    expected = {
        "status": "ready", "connection_id": binding.connection_id,
        "project_id": binding.project_id, "provider": binding.provider,
        "provider_instance": binding.provider_instance,
        "external_repository_id": binding.external_repository_id, "number": number,
    }
    if not isinstance(details, dict) or set(details) != set(expected) | {"observation"}:
        raise ReadbackError("binding_mismatch")
    if any(type(details[key]) is not type(value) or details[key] != value for key, value in expected.items()):
        raise ReadbackError("binding_mismatch")
    observation = details["observation"]
    if observation is None:
        return None
    if not isinstance(observation, dict) or observation.get("number") != number or observation.get("authoritative") is not False:
        raise ReadbackError("bridge_failed")
    if not isinstance(observation.get("status"), str) or observation["status"] not in {"observed", "conflict", "indeterminate"}:
        raise ReadbackError("bridge_failed")
    if observation["status"] == "observed":
        if observation.get("state") not in {"open", "closed", "merged"} or not all(
            isinstance(observation.get(key), str) for key in ("title", "url", "event_at")
        ):
            raise ReadbackError("bridge_failed")
    return observation


def _request(binding: Binding, number: int, token: str) -> tuple[str, str, dict[str, str]]:
    common = {"Accept": "application/json", "User-Agent": "redmine-change-request-readback/1"}
    path = binding.repository_path
    if binding.provider == "github":
        common.update({"Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28"})
        return "api.github.com", f"/repos/{path}/pulls/{number}", common
    if binding.provider == "gitlab":
        common["PRIVATE-TOKEN"] = token
        return binding.provider_instance, f"/api/v4/projects/{binding.external_repository_id}/merge_requests/{number}", common
    if binding.provider == "bitbucket":
        common["Authorization"] = f"Bearer {token}"
        return "api.bitbucket.org", f"/2.0/repositories/{path}/pullrequests/{number}", common
    organization, project, _ = path.split("/")
    common["Authorization"] = "Basic " + base64.b64encode(f":{token}".encode("ascii")).decode("ascii")
    return "dev.azure.com", (
        f"/{organization}/{project}/_apis/git/repositories/"
        f"{binding.external_repository_id}/pullrequests/{number}?api-version=7.1"
    ), common


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to one vetted address while verifying the original DNS name."""

    def __init__(self, host: str, address: str, context: ssl.SSLContext | None = None):
        super().__init__(host, port=443, timeout=8, context=context or _system_tls_context())
        self.address = address

    def connect(self) -> None:
        raw = socket.create_connection((self.address, 443), timeout=self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def _system_tls_context() -> ssl.SSLContext:
    """Load compiled system CA paths without SSL environment overrides or key logs."""
    paths = ssl.get_default_verify_paths()
    cafile = paths.openssl_cafile if paths.openssl_cafile and os.path.isfile(paths.openssl_cafile) else None
    capath = paths.openssl_capath if paths.openssl_capath and os.path.isdir(paths.openssl_capath) else None
    if cafile is None and capath is None:
        raise ReadbackError("provider_unavailable")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cafile=cafile, capath=capath)
    return context


@contextmanager
def _deadline(seconds: float) -> Iterator[None]:
    def expired(_signum: int, _frame: object) -> None:
        raise TimeoutError("readback deadline")

    previous_handler = signal.signal(signal.SIGALRM, expired)
    previous_timer = signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, *previous_timer)
        signal.signal(signal.SIGALRM, previous_handler)


def _check_json_depth(value: object) -> None:
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if depth > MAX_JSON_DEPTH:
            raise ReadbackError("response_invalid")
        if isinstance(item, dict):
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)


def fetch_json_value(host: str, path: str, headers: dict[str, str], *, timeout: float = 20) -> object:
    """Make one bounded GET without redirects, proxies, or inherited TLS options."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ReadbackError("argument_invalid")
    connection = None
    try:
        with _deadline(min(20, timeout)):
            address = _public_ipv4(host)
            connection = PinnedHTTPSConnection(host, address)
            connection.request("GET", path, headers={**headers, "Accept-Encoding": "identity"})
            response = connection.getresponse()
            if response.status != 200:
                raise ReadbackError("provider_unavailable")
            response_headers = response.getheaders()
            if len(response_headers) > 32 or sum(len(k) + len(v) for k, v in response_headers) > MAX_HEADER_BYTES:
                raise ReadbackError("response_too_large")
            content_type = response.getheader("Content-Type", "").lower().split(";", 1)[0].strip()
            if content_type != "application/json" or response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise ReadbackError("response_invalid")
            declared = response.getheader("Content-Length")
            if declared is not None and (not declared.isdigit() or int(declared) > MAX_RESPONSE_BYTES):
                raise ReadbackError("response_too_large")
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ReadbackError("response_too_large")
            if declared is not None and len(raw) != int(declared):
                raise ReadbackError("response_invalid")
            try:
                payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
            except (ValueError, UnicodeDecodeError, RecursionError) as exc:
                raise ReadbackError("response_invalid") from exc
            _check_json_depth(payload)
            return payload
    except ReadbackError:
        raise
    except (SyncError, OSError, TimeoutError, ValueError, ssl.SSLError, http.client.HTTPException) as exc:
        raise ReadbackError("provider_unavailable") from exc
    finally:
        if connection is not None:
            connection.close()


def fetch_json(host: str, path: str, headers: dict[str, str], *, timeout: float = 20) -> dict[str, object]:
    """Fetch a detail response that must contain one JSON object."""
    payload = fetch_json_value(host, path, headers, timeout=timeout)
    if not isinstance(payload, dict):
        raise ReadbackError("response_invalid")
    return payload


def _value(payload: dict[str, object], *keys: str) -> object:
    item: object = payload
    for key in keys:
        if not isinstance(item, dict):
            return None
        item = item.get(key)
    return item


def _normalized(number: int, title: object, state: object, url: object) -> dict[str, object]:
    try:
        title_size = len(title.encode("utf-8")) if isinstance(title, str) else 0
    except UnicodeError as exc:
        raise ReadbackError("response_invalid") from exc
    if not isinstance(title, str) or not title.strip() or not 0 < title_size <= 255 or "\0" in title:
        raise ReadbackError("response_invalid")
    if not isinstance(state, str) or state not in {"open", "closed", "merged"}:
        raise ReadbackError("response_invalid")
    if url is not None and (not isinstance(url, str) or not 0 < len(url) <= 2048):
        raise ReadbackError("response_invalid")
    return {"number": number, "title": title, "state": state, "url": url}


def normalize(binding: Binding, number: int, payload: dict[str, object]) -> dict[str, object]:
    """Validate provider identity independently of the HTTP request path."""
    if not isinstance(payload, dict):
        raise ReadbackError("response_invalid")
    path = binding.repository_path
    identity = binding.external_repository_id
    if binding.provider == "github":
        repository_id = _value(payload, "base", "repo", "id")
        if (type(repository_id) is not int or repository_id != int(identity)
                or _value(payload, "base", "repo", "full_name") != path
                or type(payload.get("number")) is not int or payload["number"] != number):
            raise ReadbackError("repository_mismatch")
        url = f"https://github.com/{path}/pull/{number}"
        if payload.get("html_url") != url or not isinstance(payload.get("state"), str) or payload["state"] not in {"open", "closed"} or type(payload.get("merged")) is not bool:
            raise ReadbackError("response_invalid")
        state = "merged" if payload["merged"] else payload["state"]
        if state == "merged" and payload["state"] != "closed":
            raise ReadbackError("response_invalid")
        return _normalized(number, payload.get("title"), state, url)

    if binding.provider == "gitlab":
        if (type(payload.get("project_id")) is not int or payload["project_id"] != int(identity)
                or type(payload.get("target_project_id")) is not int or payload["target_project_id"] != int(identity)
                or type(payload.get("iid")) is not int or payload["iid"] != number):
            raise ReadbackError("repository_mismatch")
        url = f"https://{binding.provider_instance}/{path}/-/merge_requests/{number}"
        if payload.get("web_url") != url:
            raise ReadbackError("response_invalid")
        raw_state = payload.get("state")
        state = {"opened": "open", "locked": "open", "closed": "closed", "merged": "merged"}.get(raw_state) if isinstance(raw_state, str) else None
        return _normalized(number, payload.get("title"), state, url)

    if binding.provider == "bitbucket":
        repository = _value(payload, "destination", "repository")
        if (not isinstance(repository, dict)
                or repository.get("uuid") != identity
                or repository.get("full_name") != path
                or type(payload.get("id")) is not int or payload["id"] != number):
            raise ReadbackError("repository_mismatch")
        url = f"https://bitbucket.org/{path}/pull-requests/{number}"
        if _value(payload, "links", "html", "href") != url:
            raise ReadbackError("response_invalid")
        raw_state = payload.get("state")
        state = {"OPEN": "open", "DECLINED": "closed", "SUPERSEDED": "closed", "MERGED": "merged"}.get(raw_state) if isinstance(raw_state, str) else None
        return _normalized(number, payload.get("title"), state, url)

    organization, project, repository_name = path.split("/")
    repository = payload.get("repository")
    if (not isinstance(repository, dict)
            or repository.get("id") != identity
            or _value(repository, "project", "id") != binding.external_project_id
            or _value(repository, "project", "name") != project
            or repository.get("name") != repository_name
            or type(payload.get("pullRequestId")) is not int or payload["pullRequestId"] != number):
        raise ReadbackError("repository_mismatch")
    remote = f"https://dev.azure.com/{organization}/{project}/_git/{repository_name}"
    if repository.get("remoteUrl") != remote:
        raise ReadbackError("repository_mismatch")
    link = _value(payload, "_links", "web", "href")
    expected_link = f"{remote}/pullrequest/{number}"
    if link is not None and link != expected_link:
        raise ReadbackError("response_invalid")
    raw_state = payload.get("status")
    state = {"active": "open", "abandoned": "closed", "completed": "merged"}.get(raw_state) if isinstance(raw_state, str) else None
    return _normalized(number, payload.get("title"), state, link)


def _comparison(observation: dict[str, object] | None, provider_state: dict[str, object]) -> str:
    if observation is None:
        return "missing_from_journal"
    if observation["status"] != "observed":
        return "journal_indeterminate"
    fields = ("state", "title") + (("url",) if provider_state["url"] is not None else ())
    return "different" if any(observation[field] != provider_state[field] for field in fields) else "same"


def readback(
    binding: Binding, number: int,
    *,
    bridge: Callable[[int, int], dict[str, object]] = bridge_details,
    fetch: Callable[[str, str, dict[str, str]], dict[str, object]] = fetch_json,
    token_reader: Callable[[Path], str] = _read_token,
) -> dict[str, object]:
    _validate_binding(binding)
    _positive_id(number)
    observation = _check_bridge(binding, number, bridge(binding.connection_id, number))
    token = token_reader(binding.token_file)
    host, path, headers = _request(binding, number, token)
    provider_state = normalize(binding, number, fetch(host, path, headers))
    checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return {
        "connection_id": binding.connection_id, "number": number,
        "source": "provider_api", "checked_at": checked_at,
        "provider_state": provider_state, "journal_observation": observation,
        "comparison": _comparison(observation, provider_state),
        "url_comparison": "unavailable" if provider_state["url"] is None else "included",
        "persisted": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--connection-id", required=True)
    parser.add_argument("--number", required=True)
    parser.add_argument("--fetch", action="store_true", help="Explicitly allow one provider API GET")
    args = parser.parse_args()
    try:
        if not args.fetch:
            raise ReadbackError("fetch_required")
        if not args.connection_id.isdecimal() or not args.number.isdecimal():
            raise ReadbackError("binding_invalid")
        connection_id = _positive_id(int(args.connection_id))
        number = _positive_id(int(args.number))
        binding = read_config(args.config)
        if binding.connection_id != connection_id:
            raise ReadbackError("binding_mismatch")
        result = json.dumps(readback(binding, number), separators=(",", ":"), ensure_ascii=True)
        if len(result.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise ReadbackError("response_too_large")
    except (ReadbackError, UnicodeError, ValueError, OSError) as exc:
        code = exc.code if isinstance(exc, ReadbackError) else "readback_failed"
        print(f"Change request readback refused: {code}", file=sys.stderr)
        return 2
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
