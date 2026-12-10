#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare one bounded page of journal-known PR/MR states with provider APIs."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import git_host_change_request_readback as readback  # noqa: E402
from tools.git_host_sync_worker import SyncError, _json_object, run_bounded, safe_git_environment  # noqa: E402


MAX_PAGE_ITEMS = 10
MAX_BRIDGE_BYTES = 32 * 1024
MAX_OUTPUT_BYTES = 8192
DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,18})\Z")


class AuditParser(argparse.ArgumentParser):
    def error(self, _message: str) -> None:
        raise readback.ReadbackError("argument_invalid")


@dataclass(frozen=True)
class JournalPage:
    numbers: tuple[int, ...]
    has_more: bool
    observations: tuple[dict[str, object], ...]


def _decimal(raw: str, *, zero_allowed: bool) -> int:
    if not isinstance(raw, str) or not DECIMAL.fullmatch(raw):
        raise readback.ReadbackError("argument_invalid")
    value = int(raw)
    if value > readback.MAX_ID or (value == 0 and not zero_allowed):
        raise readback.ReadbackError("argument_invalid")
    return value


def bridge_page(connection_id: int, after_number: int) -> dict[str, object]:
    try:
        code, output = run_bounded(
            [str(readback.RAILS), "runner", str(readback.BRIDGE),
             "known_page", str(connection_id), str(after_number)],
            timeout=60, output_limit=MAX_BRIDGE_BYTES,
            memory_limit=2 * 1024**3, failure_code="bridge_failed", cwd=readback.ROOT,
            env=safe_git_environment(),
        )
        if code != 0 or output.count(b"\n") != 1:
            raise readback.ReadbackError("bridge_failed")
        return _json_object(output, "bridge_failed")
    except (SyncError, OSError) as exc:
        raise readback.ReadbackError("bridge_failed") from exc


def _checked_page(binding: readback.Binding, after_number: int, payload: dict[str, object]) -> JournalPage:
    expected = {
        "status": "ready", "connection_id": binding.connection_id,
        "project_id": binding.project_id, "provider": binding.provider,
        "provider_instance": binding.provider_instance,
        "external_repository_id": binding.external_repository_id,
        "after_number": after_number,
    }
    if not isinstance(payload, dict) or set(payload) != set(expected) | {"numbers", "has_more", "observations"}:
        raise readback.ReadbackError("binding_mismatch")
    if any(type(payload[key]) is not type(value) or payload[key] != value for key, value in expected.items()):
        raise readback.ReadbackError("binding_mismatch")
    numbers = payload["numbers"]
    has_more = payload["has_more"]
    observations = payload["observations"]
    if (not isinstance(numbers, list) or len(numbers) > MAX_PAGE_ITEMS
            or type(has_more) is not bool or (has_more and len(numbers) != MAX_PAGE_ITEMS)
            or not isinstance(observations, list) or len(observations) != len(numbers)):
        raise readback.ReadbackError("bridge_failed")
    previous = after_number
    for number, observation in zip(numbers, observations):
        if type(number) is not int or not previous < number <= readback.MAX_ID:
            raise readback.ReadbackError("bridge_failed")
        previous = number
        if not isinstance(observation, dict) or set(observation) != {"number", "status", "state", "event_at"}:
            raise readback.ReadbackError("bridge_failed")
        status = observation["status"]
        state = observation["state"]
        event_at = observation["event_at"]
        if type(observation["number"]) is not int or observation["number"] != number:
            raise readback.ReadbackError("bridge_failed")
        if not isinstance(status, str) or status not in {"observed", "conflict", "indeterminate"}:
            raise readback.ReadbackError("bridge_failed")
        if (status == "observed" and (not isinstance(state, str) or state not in {"open", "closed", "merged"})) or (
            status != "observed" and state is not None
        ):
            raise readback.ReadbackError("bridge_failed")
        if not isinstance(event_at, str) or not 0 < len(event_at) <= 64:
            raise readback.ReadbackError("bridge_failed")
        try:
            parsed = datetime.fromisoformat(event_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise readback.ReadbackError("bridge_failed") from exc
        if parsed.tzinfo is None:
            raise readback.ReadbackError("bridge_failed")
    return JournalPage(tuple(numbers), has_more, tuple(observations))


def audit(
    binding: readback.Binding,
    after_number: int,
    *,
    bridge: Callable[[int, int], dict[str, object]] = bridge_page,
    fetch: Callable[[str, str, dict[str, str]], dict[str, object]] = readback.fetch_json,
    token_reader: Callable[[Path], str] = readback._read_token,
) -> dict[str, object]:
    readback._validate_binding(binding)
    if type(after_number) is not int or not 0 <= after_number <= readback.MAX_ID:
        raise readback.ReadbackError("argument_invalid")
    first = _checked_page(binding, after_number, bridge(binding.connection_id, after_number))
    states: dict[int, str] = {}
    if first.numbers:
        token = token_reader(binding.token_file)
        for number in first.numbers:
            host, path, headers = readback._request(binding, number, token)
            provider = readback.normalize(binding, number, fetch(host, path, headers))
            states[number] = provider["state"]
    second = _checked_page(binding, after_number, bridge(binding.connection_id, after_number))
    if first.numbers != second.numbers or first.has_more is not second.has_more:
        raise readback.ReadbackError("snapshot_changed")

    entries = []
    candidates = []
    for observation in second.observations:
        number = observation["number"]
        comparison = "indeterminate"
        if observation["status"] == "observed":
            comparison = "same" if observation["state"] == states[number] else "different"
        if comparison == "different":
            candidates.append(number)
        entries.append({
            "number": number, "provider_state": states[number],
            "journal_status": observation["status"], "journal_state": observation["state"],
            "journal_event_at": observation["event_at"], "comparison": comparison,
        })
    return {
        "connection_id": binding.connection_id, "source": "provider_api",
        "coverage": "journal_known_page", "after_number": after_number,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "requests": entries, "has_more": second.has_more,
        "next_after_number": second.numbers[-1] if second.has_more else None,
        "possible_missed_state_transition_numbers": candidates,
        "authoritative": False, "persisted": False,
    }


def main() -> int:
    try:
        parser = AuditParser(description=__doc__)
        parser.add_argument("--config", required=True, type=Path)
        parser.add_argument("--connection-id", required=True)
        parser.add_argument("--after-number", required=True)
        parser.add_argument("--fetch", action="store_true")
        args = parser.parse_args()
        if not args.fetch:
            raise readback.ReadbackError("fetch_required")
        connection_id = _decimal(args.connection_id, zero_allowed=False)
        after_number = _decimal(args.after_number, zero_allowed=True)
        binding = readback.read_config(args.config)
        if binding.connection_id != connection_id:
            raise readback.ReadbackError("binding_mismatch")
        result = json.dumps(audit(binding, after_number), separators=(",", ":"), ensure_ascii=True)
        if len(result.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise readback.ReadbackError("response_too_large")
    except Exception as exc:
        code = exc.code if isinstance(exc, readback.ReadbackError) else "audit_failed"
        print(json.dumps({"status": "refused", "code": code}, separators=(",", ":")), file=sys.stderr)
        return 2
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
