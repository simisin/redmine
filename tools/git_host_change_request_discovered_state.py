#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Persist one historical provider state for a recently discovered change request."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_discovery_snapshot as discovery_audit  # noqa: E402
from tools import git_host_change_request_readback as readback  # noqa: E402
from tools import git_host_change_request_snapshot as snapshot  # noqa: E402
from tools.git_host_sync_worker import SyncError, _json_object, run_bounded, safe_git_environment  # noqa: E402

BRIDGE = readback.ROOT / "tools" / "git_host_change_request_discovered_state_bridge.rb"
MAX_OUTPUT_BYTES = 8192
MAX_BRIDGE_BYTES = 8192
MAX_PASS_SECONDS = 180
STATES = frozenset({"open", "closed", "merged"})
JOURNAL_STATUSES = frozenset({"missing", "observed", "conflict", "indeterminate"})
COMPARISONS = frozenset({"missing_from_journal", "same", "different", "indeterminate"})
SECONDS = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
MICROSECONDS = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z\Z")
DECIMAL = re.compile(r"[1-9][0-9]*\Z")


class DiscoveredStateParser(argparse.ArgumentParser):
    def error(self, _message: str) -> None:
        raise readback.ReadbackError("argument_invalid")


def _time(raw: object, pattern: re.Pattern[str]) -> None:
    if not isinstance(raw, str) or not pattern.fullmatch(raw):
        raise readback.ReadbackError("bridge_failed")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise readback.ReadbackError("bridge_failed") from exc
    if parsed.astimezone(timezone.utc).isoformat(timespec="microseconds" if pattern is MICROSECONDS else "seconds").replace("+00:00", "Z") != raw:
        raise readback.ReadbackError("bridge_failed")


def provider_input_sha256(
    binding: readback.Binding, source_run_id: str, run_id: str,
    number: int, state: str, fetched_at: str,
) -> str:
    return discovery_audit._sha([
        *discovery_audit._binding_values(binding), source_run_id, run_id, number, state, fetched_at,
    ])


def result_sha256(input_digest: str, journal_status: str, journal_state: str | None,
                  journal_event_at: str | None, comparison: str, checked_at: str) -> str:
    return discovery_audit._sha([
        input_digest, journal_status, journal_state, journal_event_at, comparison, checked_at,
    ])


def bridge_call(
    command: str, connection_id: int, source_run_id: str, run_id: str,
    number: int, *args: str, timeout: float = 60,
) -> dict[str, object]:
    if (command not in {"lookup", "persist"} or not 0 < connection_id <= readback.MAX_ID
            or not 0 < number <= readback.MAX_ID or not snapshot.RUN_ID.fullmatch(source_run_id)
            or not snapshot.RUN_ID.fullmatch(run_id) or source_run_id == run_id
            or isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or timeout <= 0):
        raise readback.ReadbackError("argument_invalid")
    try:
        code, output = run_bounded(
            [str(readback.RAILS), "runner", str(BRIDGE), command, str(connection_id),
             source_run_id, run_id, str(number), *args],
            timeout=min(60, timeout), output_limit=MAX_BRIDGE_BYTES, memory_limit=2 * 1024**3,
            failure_code="bridge_failed", cwd=readback.ROOT, env=safe_git_environment(),
        )
        if code != 0 or output.count(b"\n") != 1:
            raise readback.ReadbackError("bridge_failed")
        return _json_object(output, "bridge_failed")
    except (SyncError, OSError) as exc:
        raise readback.ReadbackError("bridge_failed") from exc


def _checked_receipt(
    response: dict[str, object], binding: readback.Binding, source_run_id: str,
    run_id: str, number: int, replayed: bool,
) -> dict[str, object]:
    if (not isinstance(response, dict) or set(response) != {"status", "binding_sha256", "receipt"}
            or response["status"] != "ready"
            or response["binding_sha256"] != discovery_audit.binding_sha256(binding)):
        raise readback.ReadbackError("bridge_failed")
    receipt = response["receipt"]
    keys = {
        "connection_id", "discovery_run_id", "run_id", "number", "source", "coverage",
        "provider_state", "provider_fetched_at", "journal_status", "journal_state",
        "journal_event_at", "comparison", "checked_at", "provider_input_sha256",
        "result_sha256", "authoritative", "persisted", "replayed",
    }
    if not isinstance(receipt, dict) or set(receipt) != keys:
        raise readback.ReadbackError("bridge_failed")
    if (type(receipt["connection_id"]) is not int or receipt["connection_id"] != binding.connection_id
            or receipt["discovery_run_id"] != source_run_id or receipt["run_id"] != run_id
            or type(receipt["number"]) is not int or receipt["number"] != number
            or receipt["source"] != "provider_api" or receipt["coverage"] != "one_discovered_request"
            or receipt["provider_state"] not in STATES or receipt["journal_status"] not in JOURNAL_STATUSES
            or receipt["comparison"] not in COMPARISONS or receipt["authoritative"] is not False
            or receipt["persisted"] is not True or receipt["replayed"] is not replayed):
        raise readback.ReadbackError("bridge_failed")
    _time(receipt["provider_fetched_at"], SECONDS)
    _time(receipt["checked_at"], MICROSECONDS)
    journal_status = receipt["journal_status"]
    journal_state = receipt["journal_state"]
    journal_event_at = receipt["journal_event_at"]
    comparison = receipt["comparison"]
    if journal_status == "missing":
        valid = journal_state is None and journal_event_at is None and comparison == "missing_from_journal"
    else:
        _time(journal_event_at, MICROSECONDS)
        if journal_status == "observed":
            valid = journal_state in STATES and comparison == (
                "same" if journal_state == receipt["provider_state"] else "different"
            )
        else:
            valid = journal_state is None and comparison == "indeterminate"
    if not valid:
        raise readback.ReadbackError("bridge_failed")
    input_digest = provider_input_sha256(
        binding, source_run_id, run_id, number, receipt["provider_state"], receipt["provider_fetched_at"],
    )
    result_digest = result_sha256(input_digest, journal_status, journal_state, journal_event_at,
                                  comparison, receipt["checked_at"])
    if receipt["provider_input_sha256"] != input_digest or receipt["result_sha256"] != result_digest:
        raise readback.ReadbackError("bridge_failed")
    return receipt


def discovered_state(
    binding: readback.Binding, source_run_id: str, run_id: str, number: int, *,
    bridge: Callable[..., dict[str, object]] = bridge_call,
    fetch: Callable[..., dict[str, object]] = readback.fetch_json,
    token_reader: Callable[[Path], str] = readback._read_token,
    binding_recheck: Callable[[], readback.Binding],
) -> dict[str, object]:
    readback._validate_binding(binding)
    readback._positive_id(number)
    if (not snapshot.RUN_ID.fullmatch(source_run_id) or not snapshot.RUN_ID.fullmatch(run_id)
            or source_run_id == run_id):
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

    def call_bridge(operation: str, *arguments: str) -> dict[str, object]:
        try:
            response = bridge(
                operation, binding.connection_id, source_run_id, run_id, number,
                *arguments, timeout=min(60, remaining()),
            )
        except (readback.ReadbackError, TimeoutError) as exc:
            if time.monotonic() >= deadline:
                raise readback.ReadbackError("timeout") from exc
            raise
        remaining()
        return response

    metadata = discovery_audit._metadata_args(binding)
    digest = discovery_audit.binding_sha256(binding)
    prior = call_bridge("lookup", *metadata, digest)
    if prior.get("status") == "ready":
        receipt = _checked_receipt(prior, binding, source_run_id, run_id, number, True)
        remaining()
        confirm_binding()
        return receipt
    if prior != {"status": "eligible", "binding_sha256": digest}:
        raise readback.ReadbackError("bridge_failed")

    try:
        token = token_reader(binding.token_file)
        host, path, headers = readback._request(binding, number, token)
        provider = readback.normalize(binding, number, fetch(host, path, headers, timeout=min(20, remaining())))
    except (readback.ReadbackError, TimeoutError) as exc:
        if time.monotonic() >= deadline:
            raise readback.ReadbackError("timeout") from exc
        raise
    remaining()
    state = provider["state"]
    if state not in STATES:
        raise readback.ReadbackError("response_invalid")
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    input_digest = provider_input_sha256(binding, source_run_id, run_id, number, state, fetched_at)
    confirm_binding()
    response = call_bridge("persist", *metadata, digest, state, fetched_at, input_digest)
    receipt = _checked_receipt(response, binding, source_run_id, run_id, number, False)
    if receipt["provider_state"] != state or receipt["provider_fetched_at"] != fetched_at:
        raise readback.ReadbackError("bridge_failed")
    remaining()
    confirm_binding()
    return receipt


def main() -> int:
    try:
        parser = DiscoveredStateParser(description=__doc__)
        parser.add_argument("--config", required=True, type=Path)
        parser.add_argument("--connection-id", required=True)
        parser.add_argument("--discovery-run-id", required=True)
        parser.add_argument("--number", required=True)
        parser.add_argument("--run-id", required=True)
        parser.add_argument("--fetch", action="store_true")
        parser.add_argument("--persist", action="store_true")
        args = parser.parse_args()
        if (not args.fetch or not args.persist or not DECIMAL.fullmatch(args.connection_id)
                or not DECIMAL.fullmatch(args.number) or not snapshot.RUN_ID.fullmatch(args.discovery_run_id)
                or not snapshot.RUN_ID.fullmatch(args.run_id) or args.discovery_run_id == args.run_id):
            raise readback.ReadbackError("argument_invalid")
        if os.geteuid() == 0:
            raise readback.ReadbackError("config_unavailable")
        connection_id = readback._positive_id(int(args.connection_id))
        number = readback._positive_id(int(args.number))
        with snapshot._operator_lock(connection_id):
            binding = readback.read_config(args.config)
            if binding.connection_id != connection_id:
                raise readback.ReadbackError("binding_mismatch")
            receipt = discovered_state(
                binding, args.discovery_run_id, args.run_id, number,
                binding_recheck=lambda: readback.read_config(args.config),
            )
        output = json.dumps(receipt, separators=(",", ":"), ensure_ascii=True)
        if len(output.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise readback.ReadbackError("response_too_large")
    except Exception as exc:
        code = exc.code if isinstance(exc, readback.ReadbackError) else "discovered_state_failed"
        print(json.dumps({"status": "refused", "code": code}, separators=(",", ":")), file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
