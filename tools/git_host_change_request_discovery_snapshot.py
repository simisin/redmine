#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Persist a bounded historical discovery audit for an operator-bound Git host."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_discover as discover  # noqa: E402
from tools import git_host_change_request_readback as readback  # noqa: E402
from tools import git_host_change_request_snapshot as snapshot  # noqa: E402
from tools.git_host_sync_worker import SyncError, _json_object, run_bounded, safe_git_environment  # noqa: E402

BRIDGE = readback.ROOT / "tools" / "git_host_change_request_discovery_snapshot_bridge.rb"
MAX_OUTPUT_BYTES = 8192
MAX_BRIDGE_BYTES = 8192
MAX_PASS_SECONDS = 300


class DiscoverySnapshotParser(argparse.ArgumentParser):
    def error(self, _message: str) -> None:
        raise readback.ReadbackError("argument_invalid")


def _sha(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()


def _binding_values(binding: readback.Binding) -> list[object]:
    token_path = str(binding.token_file)
    if not token_path.isascii() or not 1 <= len(token_path) <= 4096:
        raise readback.ReadbackError("binding_invalid")
    return [*snapshot._binding_values(binding), token_path]


def binding_sha256(binding: readback.Binding) -> str:
    return _sha(_binding_values(binding))


def result_sha256(
    binding: readback.Binding, run_id: str, state: str, listed_count: int,
    checked_at: str, rows: list[tuple[int, int, bool]],
) -> str:
    coverage = "first_page_only" if state == "open" else "first_provider_filter_page_only"
    return _sha([*_binding_values(binding), run_id, state, coverage, listed_count,
                 listed_count == discover.MAX_PAGE_ITEMS, checked_at,
                 [list(row) for row in rows]])


def result_sha256_two(
    binding: readback.Binding, run_id: str, first_count: int, second_count: int,
    continuation_digest: str, checked_at: str, rows: list[tuple[int, int, bool]],
) -> str:
    return _sha(["two_provider_pages_v1", *_binding_values(binding), run_id, "open",
                 "bounded_two_provider_pages_only", first_count,
                 first_count == discover.MAX_PAGE_ITEMS, second_count,
                 continuation_digest, checked_at, [list(row) for row in rows]])


def _metadata_args(binding: readback.Binding) -> tuple[str, ...]:
    return (
        str(binding.project_id), binding.provider, binding.provider_instance,
        binding.external_repository_id, binding.repository_path,
        binding.external_project_id or "-", str(binding.token_file),
    )


def bridge_call(command: str, connection_id: int, run_id: str, *args: str, timeout: float = 60) -> dict[str, object]:
    if command not in {"lookup", "persist"} or not 0 < connection_id <= readback.MAX_ID or not snapshot.RUN_ID.fullmatch(run_id):
        raise readback.ReadbackError("argument_invalid")
    try:
        code, output = run_bounded(
            [str(readback.RAILS), "runner", str(BRIDGE), command, str(connection_id), run_id, *args],
            timeout=timeout, output_limit=MAX_BRIDGE_BYTES, memory_limit=2 * 1024**3,
            failure_code="bridge_failed", cwd=readback.ROOT, env=safe_git_environment(),
        )
        if code != 0 or output.count(b"\n") != 1:
            raise readback.ReadbackError("bridge_failed")
        return _json_object(output, "bridge_failed")
    except (SyncError, OSError) as exc:
        raise readback.ReadbackError("bridge_failed") from exc


def _checked_receipt(
    response: dict[str, object], binding: readback.Binding,
    run_id: str, state: str, replayed: bool, *, pages: int = 1,
) -> dict[str, object]:
    if set(response) != {"status", "binding_sha256", "receipt"} or response["status"] != "ready":
        raise readback.ReadbackError("bridge_failed")
    if response["binding_sha256"] != binding_sha256(binding):
        raise readback.ReadbackError("binding_mismatch")
    receipt = response["receipt"]
    keys = {
        "connection_id", "run_id", "requested_state", "coverage", "provider_checked_at", "checked_at",
        "provider_page_listed_count", "provider_page_full", "count", "requests",
        "possible_missing_event_numbers", "authoritative", "persisted", "replayed",
    }
    if pages == 2:
        keys |= {"second_page_listed_count", "second_page_request_sha256"}
    if not isinstance(receipt, dict) or set(receipt) != keys:
        raise readback.ReadbackError("bridge_failed")
    coverage = ("bounded_two_provider_pages_only" if pages == 2 else
                "first_page_only" if state == "open" else "first_provider_filter_page_only")
    listed = receipt["provider_page_listed_count"]
    second = receipt["second_page_listed_count"] if pages == 2 else 0
    total = listed + second if type(listed) is int and type(second) is int else -1
    rows = receipt["requests"]
    if (type(receipt["connection_id"]) is not int or receipt["connection_id"] != binding.connection_id
            or receipt["run_id"] != run_id or receipt["requested_state"] != state
            or receipt["coverage"] != coverage or type(listed) is not int
            or not 0 <= listed <= discover.MAX_PAGE_ITEMS or type(receipt["provider_page_full"]) is not bool
            or receipt["provider_page_full"] != (listed == discover.MAX_PAGE_ITEMS)
            or (pages == 2 and (state != "open" or type(second) is not int
                                or not 0 <= second <= discover.MAX_PAGE_ITEMS
                                or not isinstance(receipt["second_page_request_sha256"], str)
                                or not snapshot.SHA256.fullmatch(receipt["second_page_request_sha256"])))
            or type(receipt["count"]) is not int or not 0 <= receipt["count"] <= total
            or (state == "open" and receipt["count"] != total)
            or not isinstance(rows, list) or len(rows) != receipt["count"]
            or receipt["authoritative"] is not False or receipt["persisted"] is not True
            or receipt["replayed"] is not replayed):
        raise readback.ReadbackError("bridge_failed")
    snapshot._require_time(receipt["checked_at"])
    snapshot._require_time(receipt["provider_checked_at"])
    previous = -1
    missing: list[int] = []
    numbers: set[int] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"ordinal", "number", "journal_event_present"}:
            raise readback.ReadbackError("bridge_failed")
        ordinal = row["ordinal"]
        number = row["number"]
        present = row["journal_event_present"]
        if (type(ordinal) is not int or not previous < ordinal < total
                or type(number) is not int or not 0 < number <= readback.MAX_ID
                or number in numbers or type(present) is not bool):
            raise readback.ReadbackError("bridge_failed")
        previous = ordinal
        numbers.add(number)
        if not present:
            missing.append(number)
    if receipt["possible_missing_event_numbers"] != missing:
        raise readback.ReadbackError("bridge_failed")
    if pages == 2 and [row["ordinal"] for row in rows] != list(range(total)):
        raise readback.ReadbackError("bridge_failed")
    return receipt


def _bounded_discover(
    binding: readback.Binding, state: str, pages: list[dict[str, object]], remaining: Callable[[], float],
    *, page_count: int = 1, token_capture: list[str] | None = None,
) -> dict[str, object]:
    def bridge_binding(connection_id: int) -> dict[str, object]:
        return discover._bridge("binding", str(connection_id), timeout=min(60, remaining()))

    def bridge_observed(connection_id: int, numbers: list[int]) -> dict[str, object]:
        encoded = ",".join(map(str, numbers)) if numbers else "-"
        return discover._bridge("observed", str(connection_id), encoded, timeout=min(60, remaining()))

    def fetch_list(host: str, path: str, headers: dict[str, str]) -> object:
        return readback.fetch_json_value(host, path, headers, timeout=min(20, remaining()))

    def fetch_detail(host: str, path: str, headers: dict[str, str]) -> dict[str, object]:
        return readback.fetch_json(host, path, headers, timeout=min(20, remaining()))

    audit_options: dict[str, object] = {}
    if page_count == 2:
        if token_capture is None:
            raise readback.ReadbackError("argument_invalid")

        def capture_token(path: Path) -> str:
            token = readback._read_token(path)
            token_capture.append(token)
            return token

        audit_options = {"audit_two_page": True, "token_reader": capture_token}

    return discover.discover(
        binding, pages=page_count, state=state, capture_pages=pages,
        binding_bridge=bridge_binding, observed_bridge=bridge_observed,
        fetch_list=fetch_list, fetch_detail=fetch_detail,
        **audit_options,
    )


def _discovery_snapshot_two(
    binding: readback.Binding, run_id: str, bridge: Callable[..., dict[str, object]],
    binding_recheck: Callable[[], readback.Binding],
) -> dict[str, object]:
    readback._validate_binding(binding)
    if not snapshot.RUN_ID.fullmatch(run_id):
        raise readback.ReadbackError("argument_invalid")
    deadline = time.monotonic() + MAX_PASS_SECONDS

    def remaining() -> float:
        value = deadline - time.monotonic()
        if value <= 0:
            raise readback.ReadbackError("timeout")
        return value

    def confirm_binding() -> None:
        if binding_recheck() != binding:
            raise readback.ReadbackError("binding_mismatch")

    try:
        digest = binding_sha256(binding)
        prior = bridge("lookup", binding.connection_id, run_id, *_metadata_args(binding),
                       "open", digest, "2", timeout=min(60, remaining()))
        if prior.get("status") == "ready":
            receipt = _checked_receipt(prior, binding, run_id, "open", True, pages=2)
            confirm_binding()
            remaining()
            return receipt
        if prior != {"status": "missing"}:
            raise readback.ReadbackError("bridge_failed")

        captured: list[dict[str, object]] = []
        tokens: list[str] = []
        result = _bounded_discover(binding, "open", captured, remaining, page_count=2, token_capture=tokens)
        remaining()
        if len(captured) != 2 or len(tokens) != 1 or not isinstance(result, dict):
            raise readback.ReadbackError("discovery_failed")
        first, second = captured
        counts: list[int] = []
        rows: list[tuple[int, int, bool]] = []
        listed_pages: list[list[int]] = []
        for page in (first, second):
            listed = page.get("listed_count")
            numbers = page.get("listed_numbers")
            raw_rows = page.get("rows")
            if (type(listed) is not int or not 0 <= listed <= discover.MAX_PAGE_ITEMS
                    or not isinstance(numbers, list) or len(numbers) != listed
                    or not isinstance(raw_rows, list) or len(raw_rows) != listed
                    or any(type(number) is not int or not 0 < number <= readback.MAX_ID for number in numbers)
                    or len(set(numbers)) != listed):
                raise readback.ReadbackError("discovery_failed")
            offset = len(rows)
            for ordinal, row in enumerate(raw_rows):
                if (not isinstance(row, tuple) or len(row) != 3 or row !=
                        (ordinal, numbers[ordinal], row[2]) or type(row[2]) is not bool):
                    raise readback.ReadbackError("discovery_failed")
                rows.append((offset + ordinal, numbers[ordinal], row[2]))
            counts.append(listed)
            listed_pages.append(numbers)
        if len(set(listed_pages[0] + listed_pages[1])) != len(rows):
            raise readback.ReadbackError("discovery_failed")

        first_host, first_path, first_headers = discover._list_request(binding, tokens[0], 1, "open")
        second_path = first.get("continuation_path")
        if not isinstance(second_path, str) or not second_path.isascii():
            raise readback.ReadbackError("discovery_failed")
        if binding.provider == "bitbucket":
            link = first.get("continuation_link")
            continuation = discover._audit_bitbucket_next(binding, {"next": link}, listed_pages[0])
            if continuation != (second_path, link):
                raise readback.ReadbackError("discovery_failed")
        else:
            _, expected_path, _ = discover._list_request(binding, tokens[0], 2, "open")
            if counts[0] != discover.MAX_PAGE_ITEMS or second_path != expected_path or first.get("continuation_link") is not None:
                raise readback.ReadbackError("discovery_failed")
        if (result.get("coverage") != "bounded_pages_only" or result.get("pages_fetched") != 2
                or result.get("max_pages") != discover.MAX_PAGES or result.get("verified_open") != len(rows)
                or result.get("authoritative") is not False or result.get("persisted") is not False
                or result.get("connection_id") != binding.connection_id or result.get("source") != "provider_api"
                or result.get("requests") != [
                    {"number": number, "journal_event_present": present} for _, number, present in rows
                ] or result.get("possible_missing_event_numbers") != [
                    number for _, number, present in rows if not present
                ]):
            raise readback.ReadbackError("discovery_failed")
        snapshot._require_time(result.get("checked_at"))

        rechecked = readback.fetch_json_value(first_host, first_path, first_headers,
                                              timeout=min(20, remaining()))
        if discover._list_numbers(binding.provider, rechecked) != listed_pages[0]:
            raise readback.ReadbackError("discovery_failed")
        if binding.provider == "bitbucket":
            continuation = discover._audit_bitbucket_next(binding, rechecked, listed_pages[0])
            if continuation != (second_path, first["continuation_link"]):
                raise readback.ReadbackError("discovery_failed")

        checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        continuation_digest = hashlib.sha256(second_path.encode("ascii")).hexdigest()
        result_digest = result_sha256_two(binding, run_id, counts[0], counts[1],
                                          continuation_digest, checked_at, rows)
        encoded = ",".join(f"{ordinal}:{number}:{int(present)}" for ordinal, number, present in rows)
        remaining()
        confirm_binding()
        response = bridge("persist", binding.connection_id, run_id, *_metadata_args(binding), "open",
                          str(counts[0]), checked_at, digest, encoded, result_digest,
                          "2", str(counts[1]), continuation_digest, timeout=min(60, remaining()))
        receipt = _checked_receipt(response, binding, run_id, "open", False, pages=2)
        expected_requests = [
            {"ordinal": ordinal, "number": number, "journal_event_present": present}
            for ordinal, number, present in rows
        ]
        if (receipt["provider_page_listed_count"] != counts[0]
                or receipt["second_page_listed_count"] != counts[1]
                or receipt["second_page_request_sha256"] != continuation_digest
                or receipt["provider_checked_at"] != checked_at
                or receipt["requests"] != expected_requests):
            raise readback.ReadbackError("bridge_failed")
        confirmed = bridge("lookup", binding.connection_id, run_id, *_metadata_args(binding),
                           "open", digest, "2", timeout=min(60, remaining()))
        stored = _checked_receipt(confirmed, binding, run_id, "open", True, pages=2)
        if {**stored, "replayed": False} != receipt:
            raise readback.ReadbackError("bridge_failed")
        remaining()
        return receipt
    except Exception as exc:
        if time.monotonic() >= deadline:
            raise readback.ReadbackError("timeout") from exc
        raise


def discovery_snapshot(
    binding: readback.Binding, state: str, run_id: str, *,
    bridge: Callable[..., dict[str, object]] = bridge_call,
    discover_page: Callable[..., dict[str, object]] | None = None,
    binding_recheck: Callable[[], readback.Binding],
    pages: int = 1,
) -> dict[str, object]:
    """Persist one operator audit; injected discovery is supported only for legacy one-page tests."""
    if pages == 2:
        if state != "open":
            raise readback.ReadbackError("page_invalid")
        if discover_page is not None:
            raise readback.ReadbackError("argument_invalid")
        return _discovery_snapshot_two(binding, run_id, bridge, binding_recheck)
    if pages != 1:
        raise readback.ReadbackError("page_invalid")
    readback._validate_binding(binding)
    if state not in discover.REQUEST_STATES or not snapshot.RUN_ID.fullmatch(run_id):
        raise readback.ReadbackError("argument_invalid")
    deadline = time.monotonic() + MAX_PASS_SECONDS

    def remaining() -> float:
        value = deadline - time.monotonic()
        if value <= 0:
            raise readback.ReadbackError("timeout")
        return value

    def confirm_binding() -> None:
        if binding_recheck() != binding:
            raise readback.ReadbackError("binding_mismatch")

    digest = binding_sha256(binding)
    prior = bridge("lookup", binding.connection_id, run_id, *_metadata_args(binding), state, digest,
                   timeout=min(60, remaining()))
    if prior.get("status") == "ready":
        receipt = _checked_receipt(prior, binding, run_id, state, True)
        confirm_binding()
        return receipt
    if prior != {"status": "missing"}:
        raise readback.ReadbackError("bridge_failed")

    pages: list[dict[str, object]] = []
    try:
        result = (
            _bounded_discover(binding, state, pages, remaining) if discover_page is None
            else discover_page(binding, pages=1, state=state, capture_pages=pages)
        )
    except (readback.ReadbackError, TimeoutError) as exc:
        if time.monotonic() >= deadline:
            raise readback.ReadbackError("timeout") from exc
        raise
    remaining()
    if len(pages) != 1 or not isinstance(result, dict):
        raise readback.ReadbackError("discovery_failed")
    page = pages[0]
    listed = page.get("listed_count")
    raw_rows = page.get("rows")
    if (type(listed) is not int or not 0 <= listed <= discover.MAX_PAGE_ITEMS
            or not isinstance(raw_rows, list) or len(raw_rows) > listed):
        raise readback.ReadbackError("discovery_failed")
    rows: list[tuple[int, int, bool]] = []
    previous = -1
    for row in raw_rows:
        if (not isinstance(row, tuple) or len(row) != 3
                or type(row[0]) is not int or not previous < row[0] < listed
                or type(row[1]) is not int or not 0 < row[1] <= readback.MAX_ID
                or type(row[2]) is not bool):
            raise readback.ReadbackError("discovery_failed")
        rows.append(row)
        previous = row[0]
    if state == "open" and len(rows) != listed:
        raise readback.ReadbackError("discovery_failed")
    expected_coverage = "first_page_only" if state == "open" else "first_provider_filter_page_only"
    if (result.get("coverage") != expected_coverage or result.get("authoritative") is not False
            or result.get("persisted") is not False or result.get("connection_id") != binding.connection_id
            or result.get("source") != "provider_api"
            or result.get("requests") != [
                {"number": number, "journal_event_present": present} for _, number, present in rows
            ] or result.get("possible_missing_event_numbers") != [
                number for _, number, present in rows if not present
            ] or result.get("listed_terminal", listed) != listed):
        raise readback.ReadbackError("discovery_failed")
    checked_at = result.get("checked_at")
    if not isinstance(checked_at, str):
        raise readback.ReadbackError("discovery_failed")
    snapshot._require_time(checked_at)
    encoded_rows = ",".join(f"{ordinal}:{number}:{int(present)}" for ordinal, number, present in rows)
    result_digest = result_sha256(binding, run_id, state, listed, checked_at, rows)
    remaining()
    confirm_binding()
    response = bridge(
        "persist", binding.connection_id, run_id, *_metadata_args(binding), state,
        str(listed), checked_at, digest, encoded_rows, result_digest,
        timeout=min(60, remaining()),
    )
    receipt = _checked_receipt(response, binding, run_id, state, False)
    if (receipt["provider_page_listed_count"] != listed
            or receipt["requests"] != [
                {"ordinal": ordinal, "number": number, "journal_event_present": present}
                for ordinal, number, present in rows
            ]):
        raise readback.ReadbackError("bridge_failed")
    confirmed = bridge("lookup", binding.connection_id, run_id, *_metadata_args(binding), state, digest,
                       timeout=min(60, remaining()))
    stored = _checked_receipt(confirmed, binding, run_id, state, True)
    if {**stored, "replayed": False} != receipt:
        raise readback.ReadbackError("bridge_failed")
    return receipt


def main() -> int:
    try:
        parser = DiscoverySnapshotParser(description=__doc__)
        parser.add_argument("--config", required=True, type=Path)
        parser.add_argument("--connection-id", required=True)
        parser.add_argument("--state", required=True, choices=sorted(discover.REQUEST_STATES))
        parser.add_argument("--pages", choices=("1", "2"), default="1")
        parser.add_argument("--run-id", required=True)
        parser.add_argument("--fetch", action="store_true")
        parser.add_argument("--persist", action="store_true")
        args = parser.parse_args()
        if not args.fetch or not args.persist or not snapshot.RUN_ID.fullmatch(args.run_id):
            raise readback.ReadbackError("argument_invalid")
        if args.pages == "2" and (args.state != "open" or not args.connection_id.isascii()
                                  or not args.connection_id.isdecimal()
                                  or not 1 <= len(args.connection_id) <= 19
                                  or args.connection_id.startswith("0")):
            raise readback.ReadbackError("argument_invalid")
        if os.geteuid() == 0:
            raise readback.ReadbackError("config_unavailable")
        connection_id = readback._positive_id(int(args.connection_id))
        with snapshot._operator_lock(connection_id):
            binding = readback.read_config(args.config)
            if binding.connection_id != connection_id:
                raise readback.ReadbackError("binding_mismatch")
            receipt = discovery_snapshot(
                binding, args.state, args.run_id,
                binding_recheck=lambda: readback.read_config(args.config),
                pages=int(args.pages),
            )
        output = json.dumps(receipt, separators=(",", ":"), ensure_ascii=True)
        if len(output.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise readback.ReadbackError("response_too_large")
    except Exception as exc:
        code = exc.code if isinstance(exc, readback.ReadbackError) else "discovery_snapshot_failed"
        print(json.dumps({"status": "refused", "code": code}, separators=(",", ":")), file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
