#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Audit bounded provider request pages for journal-presence candidates."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_readback as readback  # noqa: E402
from tools.git_host_sync_worker import SyncError, _json_object, run_bounded, safe_git_environment  # noqa: E402


MAX_PAGE_ITEMS = 10
MAX_PAGES = 2
MAX_OUTPUT_BYTES = 8192
REQUEST_STATES = frozenset({"open", "closed", "merged"})


def _bridge(*arguments: str, timeout: float = 60) -> dict[str, object]:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise readback.ReadbackError("argument_invalid")
    try:
        code, output = run_bounded(
            [str(readback.RAILS), "runner", str(readback.BRIDGE), *arguments],
            timeout=min(60, timeout), output_limit=readback.MAX_BRIDGE_BYTES,
            memory_limit=2 * 1024**3, failure_code="bridge_failed", cwd=readback.ROOT,
            env=safe_git_environment(),
        )
        if code != 0 or output.count(b"\n") != 1:
            raise readback.ReadbackError("bridge_failed")
        return _json_object(output, "bridge_failed")
    except (SyncError, OSError) as exc:
        raise readback.ReadbackError("bridge_failed") from exc


def bridge_binding(connection_id: int) -> dict[str, object]:
    return _bridge("binding", str(connection_id))


def bridge_observed(connection_id: int, numbers: list[int]) -> dict[str, object]:
    return _bridge("observed", str(connection_id), ",".join(map(str, numbers)) if numbers else "-")


def _metadata(binding: readback.Binding, result: dict[str, object], numbers: list[int] | None = None) -> set[int]:
    expected = {
        "status": "ready", "connection_id": binding.connection_id,
        "project_id": binding.project_id, "provider": binding.provider,
        "provider_instance": binding.provider_instance,
        "external_repository_id": binding.external_repository_id,
    }
    keys = set(expected) if numbers is None else set(expected) | {"observed_numbers"}
    if not isinstance(result, dict) or set(result) != keys:
        raise readback.ReadbackError("binding_mismatch")
    if any(type(result[key]) is not type(value) or result[key] != value for key, value in expected.items()):
        raise readback.ReadbackError("binding_mismatch")
    if numbers is None:
        return set()
    observed = result["observed_numbers"]
    if (not isinstance(observed, list) or len(observed) > len(numbers)
            or any(type(number) is not int or number not in numbers for number in observed)
            or len(observed) != len(set(observed))):
        raise readback.ReadbackError("bridge_failed")
    return set(observed)


def _list_request(
    binding: readback.Binding, token: str, page: int = 1, state: str = "open"
) -> tuple[str, str, dict[str, str]]:
    host, _, headers = readback._request(binding, 1, token)
    path = binding.repository_path
    if binding.provider == "github":
        query_state = "open" if state == "open" else "closed"
        return host, f"/repos/{path}/pulls?state={query_state}&per_page=10&page={page}", headers
    if binding.provider == "gitlab":
        return host, (
            f"/api/v4/projects/{binding.external_repository_id}/merge_requests"
            f"?state={'opened' if state == 'open' else state}&per_page=10&page={page}"
        ), headers
    if binding.provider == "bitbucket":
        query_state = {
            "open": "state=OPEN",
            "closed": "state=DECLINED&state=SUPERSEDED",
            "merged": "state=MERGED",
        }[state]
        return host, f"/2.0/repositories/{path}/pullrequests?{query_state}&pagelen=10&page={page}", headers
    organization, project, _ = path.split("/")
    query_state = {"open": "active", "closed": "abandoned", "merged": "completed"}[state]
    return host, (
        f"/{organization}/{project}/_apis/git/repositories/"
        f"{binding.external_repository_id}/pullrequests"
        f"?searchCriteria.status={query_state}&$top=10&$skip={(page - 1) * 10}&api-version=7.1"
    ), headers


def _list_numbers(provider: str, payload: object) -> list[int]:
    if provider in {"github", "gitlab"}:
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("values" if provider == "bitbucket" else "value")
    else:
        items = None
    if not isinstance(items, list) or len(items) > MAX_PAGE_ITEMS:
        raise readback.ReadbackError("response_invalid")
    key = {"github": "number", "gitlab": "iid", "bitbucket": "id", "azure_devops": "pullRequestId"}[provider]
    numbers: list[int] = []
    for item in items:
        number = item.get(key) if isinstance(item, dict) else None
        if type(number) is not int or not 0 < number <= readback.MAX_ID or number in numbers:
            raise readback.ReadbackError("response_invalid")
        numbers.append(number)
    return numbers


def _bitbucket_has_next(binding: readback.Binding, payload: object, page: int, numbers: list[int]) -> bool:
    if not isinstance(payload, dict):
        raise readback.ReadbackError("response_invalid")
    for key, expected in (("page", page), ("pagelen", MAX_PAGE_ITEMS)):
        if key in payload and (type(payload[key]) is not int or payload[key] != expected):
            raise readback.ReadbackError("response_invalid")
    if "next" not in payload:
        return False
    link = payload["next"]
    if (not isinstance(link, str) or not 0 < len(link) <= 1024
            or not link.isascii() or "#" in link
            or any(ord(char) < 33 or ord(char) > 126 for char in link)):
        raise readback.ReadbackError("response_invalid")
    try:
        parsed = urlsplit(link)
        pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
        query = dict(pairs)
        expected_path = f"/2.0/repositories/{binding.repository_path}/pullrequests"
        if (parsed.scheme != "https" or parsed.netloc not in {"api.bitbucket.org", "api.bitbucket.org:443"}
                or parsed.username is not None or parsed.password is not None
                or parsed.hostname != "api.bitbucket.org" or parsed.port not in {None, 443}
                or parsed.path != expected_path or parsed.fragment
                or len(pairs) != 3 or len(query) != 3
                or query != {"state": "OPEN", "pagelen": "10", "page": str(page + 1)}
                or not numbers):
            raise readback.ReadbackError("response_invalid")
    except ValueError as exc:
        raise readback.ReadbackError("response_invalid") from exc
    return True


def _audit_bitbucket_next(binding: readback.Binding, payload: object, numbers: list[int]) -> tuple[str, str] | None:
    if not isinstance(payload, dict):
        raise readback.ReadbackError("response_invalid")
    for key, expected in (("page", 1), ("pagelen", MAX_PAGE_ITEMS)):
        if key in payload and (type(payload[key]) is not int or payload[key] != expected):
            raise readback.ReadbackError("response_invalid")
    if "next" not in payload:
        return None
    link = payload["next"]
    if (not isinstance(link, str) or not 0 < len(link) <= 1024 or not link.isascii()
            or "#" in link or any(ord(char) < 33 or ord(char) > 126 for char in link)
            or not numbers):
        raise readback.ReadbackError("response_invalid")
    try:
        parsed = urlsplit(link)
        expected_path = f"/2.0/repositories/{binding.repository_path}/pullrequests"
        match = re.fullmatch(r"state=OPEN&pagelen=10&page=([A-Za-z0-9._~-]{1,128}={0,2})", parsed.query)
        if (parsed.scheme != "https" or parsed.netloc not in {"api.bitbucket.org", "api.bitbucket.org:443"}
                or parsed.username is not None or parsed.password is not None
                or parsed.hostname != "api.bitbucket.org" or parsed.port not in {None, 443}
                or parsed.path != expected_path or parsed.fragment or match is None):
            raise readback.ReadbackError("response_invalid")
        cursor = match.group(1)
        if cursor.isdecimal() and cursor != "2":
            raise readback.ReadbackError("response_invalid")
    except ValueError as exc:
        raise readback.ReadbackError("response_invalid") from exc
    return f"{parsed.path}?{parsed.query}", link


def discover(
    binding: readback.Binding,
    *,
    pages: int = 1,
    state: str = "open",
    binding_bridge: Callable[[int], dict[str, object]] = bridge_binding,
    observed_bridge: Callable[[int, list[int]], dict[str, object]] = bridge_observed,
    fetch_list: Callable[[str, str, dict[str, str]], object] = readback.fetch_json_value,
    fetch_detail: Callable[[str, str, dict[str, str]], dict[str, object]] = readback.fetch_json,
    token_reader: Callable[[Path], str] = readback._read_token,
    capture_pages: list[dict[str, object]] | None = None,
    audit_two_page: bool = False,
) -> dict[str, object]:
    if type(state) is not str or state not in REQUEST_STATES:
        raise readback.ReadbackError("state_invalid")
    if type(pages) is not int or not 1 <= pages <= MAX_PAGES or (state != "open" and pages != 1):
        raise readback.ReadbackError("page_invalid")
    if audit_two_page and (pages != 2 or state != "open"):
        raise readback.ReadbackError("page_invalid")
    readback._validate_binding(binding)
    _metadata(binding, binding_bridge(binding.connection_id))
    token = token_reader(binding.token_file)
    numbers: list[int] = []
    observed: set[int] = set()
    pages_fetched = 0
    listed_terminal = 0
    captured_pages: list[dict[str, object]] = []
    continuation_path: str | None = None
    continuation_link: str | None = None
    for page in range(1, pages + 1):
        host, path, headers = _list_request(binding, token, page, state)
        if audit_two_page and page == 2 and binding.provider == "bitbucket":
            if continuation_path is None:
                raise readback.ReadbackError("response_invalid")
            path = continuation_path
        payload = fetch_list(host, path, headers)
        page_numbers = _list_numbers(binding.provider, payload)
        if audit_two_page:
            if page == 1 and binding.provider == "bitbucket":
                continuation = _audit_bitbucket_next(binding, payload, page_numbers)
                if continuation is not None:
                    continuation_path, continuation_link = continuation
            elif page == 1 and len(page_numbers) == MAX_PAGE_ITEMS:
                _, continuation_path, _ = _list_request(binding, token, 2, state)
            has_next = page == 1 and continuation_path is not None
        else:
            has_next = state == "open" and pages == 2 and (
                _bitbucket_has_next(binding, payload, page, page_numbers)
                if binding.provider == "bitbucket" else len(page_numbers) == MAX_PAGE_ITEMS
            )
        if any(number in numbers for number in page_numbers):
            raise readback.ReadbackError("response_invalid")
        selected_numbers: list[int] = []
        selected_positions: list[int] = []
        for ordinal, number in enumerate(page_numbers):
            detail_host, detail_path, detail_headers = readback._request(binding, number, token)
            current = readback.normalize(binding, number, fetch_detail(detail_host, detail_path, detail_headers))
            if state == "open" and current["state"] != "open":
                raise readback.ReadbackError("response_invalid")
            if state != "open" and (
                current["state"] == "open"
                or (binding.provider != "github" and current["state"] != state)
            ):
                raise readback.ReadbackError("response_invalid")
            if current["state"] == state:
                selected_numbers.append(number)
                selected_positions.append(ordinal)
        page_observed = _metadata(
            binding, observed_bridge(binding.connection_id, selected_numbers), selected_numbers
        )
        numbers.extend(selected_numbers)
        observed.update(page_observed)
        captured = {
            "listed_count": len(page_numbers),
            "rows": [(ordinal, number, number in page_observed)
                     for ordinal, number in zip(selected_positions, selected_numbers)],
        }
        if audit_two_page:
            captured["listed_numbers"] = page_numbers
            if page == 1:
                captured["continuation_path"] = continuation_path
                captured["continuation_link"] = continuation_link
        captured_pages.append(captured)
        pages_fetched += 1
        if state != "open":
            listed_terminal += len(page_numbers)
        if not has_next:
            break
    _metadata(binding, binding_bridge(binding.connection_id))
    if capture_pages is not None:
        capture_pages.extend(captured_pages)
    missing = [number for number in numbers if number not in observed]
    coverage = "first_provider_filter_page_only" if state != "open" else (
        "first_page_only" if pages == 1 else "bounded_pages_only"
    )
    result: dict[str, object] = {
        "connection_id": binding.connection_id,
        "source": "provider_api", "coverage": coverage,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }
    if state == "open":
        result["verified_open"] = len(numbers)
    else:
        result.update({"requested_state": state, "listed_terminal": listed_terminal,
                       f"verified_{state}": len(numbers)})
    result.update({
        "requests": [{"number": number, "journal_event_present": number in observed} for number in numbers],
        "possible_missing_event_numbers": missing,
        "authoritative": False, "persisted": False,
    })
    if pages == 2:
        result.update({"pages_fetched": pages_fetched, "max_pages": MAX_PAGES})
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--connection-id", required=True)
    parser.add_argument("--state", default="open", help="Audit open, closed, or merged requests")
    parser.add_argument("--pages", default="1", help="Explicitly inspect one or two bounded pages")
    parser.add_argument("--fetch", action="store_true", help="Explicitly allow bounded provider API GETs")
    args = parser.parse_args()
    try:
        if not args.fetch:
            raise readback.ReadbackError("fetch_required")
        if args.state not in REQUEST_STATES:
            raise readback.ReadbackError("state_invalid")
        if args.pages not in {"1", "2"} or (args.state != "open" and args.pages != "1"):
            raise readback.ReadbackError("page_invalid")
        if not args.connection_id.isascii() or not args.connection_id.isdecimal():
            raise readback.ReadbackError("binding_invalid")
        connection_id = readback._positive_id(int(args.connection_id))
        binding = readback.read_config(args.config)
        if binding.connection_id != connection_id:
            raise readback.ReadbackError("binding_mismatch")
        result = json.dumps(
            discover(binding, pages=int(args.pages), state=args.state),
            separators=(",", ":"), ensure_ascii=True,
        )
        if len(result.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise readback.ReadbackError("response_too_large")
    except (readback.ReadbackError, UnicodeError, ValueError, OSError) as exc:
        code = exc.code if isinstance(exc, readback.ReadbackError) else "discovery_failed"
        print(f"Change request discovery refused: {code}", file=sys.stderr)
        return 2
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
