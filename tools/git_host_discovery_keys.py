# SPDX-License-Identifier: GPL-2.0-or-later
"""Stable discovery receipt encodings shared by browser readers and offline workers."""

import hashlib
import json
from uuid import UUID


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()


def observation_key(binding_digest: str, run_id: str, number: int) -> str:
    key = digest(["discovery-sync-v1", binding_digest, run_id, number])
    return str(UUID(hex=key[:32], version=4))


def result_sha256(input_digest: str, journal_status: str, journal_state: str | None,
                  journal_event_at: str | None, comparison: str, checked_at: str) -> str:
    return digest([input_digest, journal_status, journal_state, journal_event_at, comparison, checked_at])
