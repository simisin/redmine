#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify private 30-plugin smoke evidence without publishing plugin artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
STATUS = re.compile(r"(?:smoke_pass|feature_fail|blocked_[a-z0-9_]+)\Z")
STAGES = {
    "gate", "install_gems", "resolve", "bundle", "core_bootstrap", "database",
    "plugin_migration", "autoload", "feature", "security_probe",
}
REQUIRED_PASS_STAGES = {
    "gate", "resolve", "bundle", "database", "plugin_migration", "autoload", "feature",
}
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_LOG_BYTES = 1024 * 1024
MAX_TOTAL_LOG_BYTES = 64 * 1024 * 1024


class EvidenceError(ValueError):
    """The private plugin evidence is incomplete or inconsistent."""


def _read_json(path: Path) -> dict:
    try:
        with path.open("rb") as source:
            payload = source.read(MAX_JSON_BYTES + 1)
        if len(payload) > MAX_JSON_BYTES:
            raise EvidenceError("evidence JSON exceeds size limit")
        document = json.loads(payload)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceError("evidence JSON is unavailable or invalid") from exc
    if not isinstance(document, dict):
        raise EvidenceError("evidence root is not an object")
    return document


def _pin(value: object) -> bool:
    return isinstance(value, str) and PIN.fullmatch(value) is not None


def _label(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 120 and value.strip() == value


def _manifest(document: dict) -> dict[str, str]:
    if document.get("schema_version") != 1 or isinstance(
        document.get("schema_version"), bool
    ):
        raise EvidenceError("unsupported plugin manifest schema")
    if document.get("reference_redmine_version") != "7.0.4":
        raise EvidenceError("plugin manifest targets a different Redmine release")
    entries = document.get("plugins")
    if not isinstance(entries, list) or len(entries) != 30:
        raise EvidenceError("plugin manifest must contain exactly 30 entries")
    pins = {}
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not _label(entry.get("name"))
            or not _pin(entry.get("source_commit"))
        ):
            raise EvidenceError("plugin manifest has an invalid identity or pin")
        name = entry["name"]
        if name in pins:
            raise EvidenceError("plugin manifest has duplicate identities")
        pins[name] = entry["source_commit"]
    return pins


def _log_digest(path: Path) -> str:
    digest = hashlib.sha256()
    total = 0
    try:
        with path.open("rb") as source:
            while block := source.read(64 * 1024):
                total += len(block)
                if total > MAX_LOG_BYTES:
                    raise EvidenceError("smoke log exceeds size limit")
                digest.update(block)
    except OSError as exc:
        raise EvidenceError("smoke log is unavailable") from exc
    return digest.hexdigest()


def _stages(entries: object, root: Path, seen_paths: set[Path]) -> tuple[dict[str, int], int]:
    if not isinstance(entries, list) or not 1 <= len(entries) <= len(STAGES):
        raise EvidenceError("plugin has an invalid stage list")
    observed = {}
    bytes_read = 0
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("stage"), str)
            or entry["stage"] not in STAGES
        ):
            raise EvidenceError("plugin has an invalid stage")
        stage = entry["stage"]
        code = entry.get("exit_code")
        if (
            stage in observed
            or isinstance(code, bool)
            or not isinstance(code, int)
            or not 0 <= code <= 255
        ):
            raise EvidenceError("plugin stage has a duplicate or invalid exit code")
        relative = entry.get("log_path")
        expected = entry.get("log_sha256")
        if (
            not isinstance(relative, str)
            or not 0 < len(relative) <= 512
            or not isinstance(expected, str)
            or not DIGEST.fullmatch(expected)
        ):
            raise EvidenceError("plugin stage has an invalid log reference")
        candidate = Path(relative)
        if candidate.is_absolute() or ".." in candidate.parts or "\x00" in relative:
            raise EvidenceError("smoke log path escapes the evidence root")
        try:
            path = (root / candidate).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise EvidenceError("smoke log is unavailable") from exc
        if not path.is_relative_to(root) or not path.is_file():
            raise EvidenceError("smoke log path escapes the evidence root")
        if path in seen_paths:
            raise EvidenceError("duplicate smoke log reference")
        seen_paths.add(path)
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise EvidenceError("smoke log is unavailable") from exc
        if size > MAX_LOG_BYTES:
            raise EvidenceError("smoke log exceeds size limit")
        bytes_read += size
        if _log_digest(path) != expected:
            raise EvidenceError("smoke log digest mismatch")
        observed[stage] = code
    return observed, bytes_read


def audit(manifest: dict, results: dict, log_root: Path, current_commit: str) -> dict[str, object]:
    pins = _manifest(manifest)
    if results.get("schema_version") != 1 or isinstance(
        results.get("schema_version"), bool
    ):
        raise EvidenceError("unsupported smoke results schema")
    if results.get("redmine_version") != "7.0.4":
        raise EvidenceError("smoke results target a different Redmine release")
    if not _pin(results.get("baseline_commit")) or not _pin(current_commit):
        raise EvidenceError("invalid baseline commit")
    entries = results.get("results")
    if not isinstance(entries, list) or len(entries) != 30:
        raise EvidenceError("smoke results must contain exactly 30 entries")
    try:
        root = log_root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise EvidenceError("log root is unavailable") from exc
    if not root.is_dir():
        raise EvidenceError("log root is unavailable")

    seen_names: set[str] = set()
    seen_paths: set[Path] = set()
    outcomes: Counter[str] = Counter()
    security_flags = 0
    security_not_assessed = 0
    total_bytes = 0
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not _label(entry.get("name"))
            or not _pin(entry.get("source_commit"))
        ):
            raise EvidenceError("smoke result has an invalid identity or pin")
        name = entry["name"]
        if (
            name in seen_names
            or name not in pins
            or entry["source_commit"] != pins[name]
        ):
            raise EvidenceError("smoke result identity or source pin differs from manifest")
        seen_names.add(name)
        status = entry.get("status")
        if not isinstance(status, str) or not STATUS.fullmatch(status):
            raise EvidenceError("smoke result has an invalid status")
        stages, bytes_read = _stages(entry.get("stages"), root, seen_paths)
        total_bytes += bytes_read
        if total_bytes > MAX_TOTAL_LOG_BYTES:
            raise EvidenceError("smoke logs exceed total size limit")
        if status == "smoke_pass":
            if not REQUIRED_PASS_STAGES.issubset(stages) or any(
                code != 0 for stage, code in stages.items() if stage != "security_probe"
            ):
                raise EvidenceError("smoke pass lacks successful required stages")
            outcomes["smoke_pass"] += 1
        elif status == "feature_fail":
            if stages.get("feature", 0) == 0:
                raise EvidenceError("feature failure lacks a failing feature stage")
            outcomes["feature_fail"] += 1
        else:
            if "feature" in stages or not any(code != 0 for code in stages.values()):
                raise EvidenceError("blocked plugin has inconsistent stage outcomes")
            outcomes["blocked"] += 1
        security = entry.get("security_status")
        if security == "not_assessed":
            security_not_assessed += 1
        elif (
            isinstance(security, str)
            and security.startswith("confirmed_")
            and len(security) <= 120
        ):
            if entry.get("proposed_final_selection") != "exclude":
                raise EvidenceError("confirmed security finding must be excluded")
            security_flags += 1
        else:
            raise EvidenceError("smoke result has an invalid security status")
    if set(pins) != seen_names:
        raise EvidenceError("smoke results do not cover the manifest")

    baseline_matches = results["baseline_commit"] == current_commit
    return {
        "plugin_count": 30,
        "verified_log_count": len(seen_paths),
        "smoke_pass": outcomes["smoke_pass"],
        "feature_fail": outcomes["feature_fail"],
        "blocked": outcomes["blocked"],
        "known_security_findings": security_flags,
        "security_not_assessed": security_not_assessed,
        "baseline_matches_checkout": baseline_matches,
        "full_compatibility_certified": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--log-root", type=Path, required=True)
    args = parser.parse_args()
    try:
        current = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        summary = audit(_read_json(args.manifest), _read_json(args.results), args.log_root, current)
    except (EvidenceError, OSError, subprocess.SubprocessError) as exc:
        message = str(exc) if isinstance(exc, EvidenceError) else "current checkout is unavailable"
        print(f"Plugin evidence rejected: {message}", file=sys.stderr)
        return 1
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["baseline_matches_checkout"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
