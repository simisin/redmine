#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check literal Rails-root source pins and their XML guard dependency closure."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath


GUARD_PATTERN = re.compile(r"lib/redmine/[a-z0-9_]+xml_owner_guard\.rb\Z")
ASSIGNMENT = re.compile(r"(?m)^[ \t]*(SOURCE_SHA256)[ \t]*=[ \t]*")
BASE_MAP = re.compile(r"\A\{")
INHERITED_MAP = re.compile(r"\ARedmine::([A-Z][A-Za-z0-9]*)::SOURCE_SHA256\.merge\(")
ENTRY = re.compile(
    r"\s*(['\"])([A-Za-z0-9_./-]+)\1\s*=>\s*(['\"])([0-9a-f]{64})\3\s*(?P<comma>,?)\s*"
)
DIRECT_IMPORT = re.compile(r"Redmine::([A-Z][A-Za-z0-9]*)::SOURCE_SHA256")
ALIAS_IMPORT = re.compile(r"(?<![A-Za-z0-9_:.])([a-z][a-z0-9_]*)::SOURCE_SHA256")
ALIAS_CONSTANT = re.compile(r"(?<![A-Za-z0-9_:.])([a-z][a-z0-9_]*)::[A-Z][A-Z0-9_]*")
SOURCE_TOKEN = re.compile(r"(?<![A-Za-z0-9_])SOURCE_SHA256(?![A-Za-z0-9_])")
OWN_MAP_READ = re.compile(
    r"(?m)^[ \t]*return[ \t]+false[ \t]+unless[ \t]+(SOURCE_SHA256)(?=\.all\?)"
)
OWN_MAP_MERGE_ARG = re.compile(r"(?<=\.merge\()SOURCE_SHA256(?=\))")
ALIAS_ASSIGNMENT = re.compile(r"(?m)^[ \t]*([a-z][a-z0-9_]*)[ \t]*=[ \t]*Redmine::([A-Z][A-Za-z0-9]*)[ \t]*$")
MODULE = re.compile(r"\bmodule[ \t]+Redmine\s+module[ \t]+([A-Z][A-Za-z0-9]*)")


class PinError(ValueError):
    """An XML source map is stale, incomplete, or unsupported."""


def _tracked_files(root: Path) -> set[str]:
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return {item.decode("utf-8") for item in result.stdout.split(b"\0") if item}


def _regular_tracked_file(root: Path, relative: str, tracked: set[str]) -> Path:
    pure = PurePosixPath(relative)
    if (
        not relative
        or pure.is_absolute()
        or str(pure) != relative
        or any(part in (".", "..") for part in relative.split("/"))
        or relative not in tracked
    ):
        raise PinError(f"untracked or noncanonical source path: {relative}")
    current = root
    for part in pure.parts:
        current = current / part
        mode = current.lstat().st_mode
        if stat.S_ISLNK(mode):
            raise PinError(f"symlink in source path: {relative}")
    if not current.is_file() or not stat.S_ISREG(current.stat().st_mode):
        raise PinError(f"source path is not a regular file: {relative}")
    if not current.resolve().is_relative_to(root):
        raise PinError(f"source path escapes root: {relative}")
    return current


def _strip_comments(text: str) -> str:
    """Remove Ruby hash comments without changing quoted literal text."""
    lines: list[str] = []
    for line in text.splitlines():
        quote = ""
        escaped = False
        result = []
        for character in line:
            if escaped:
                result.append(character)
                escaped = False
            elif character == "\\" and quote:
                result.append(character)
                escaped = True
            elif character in ("'", '"') and (not quote or quote == character):
                result.append(character)
                quote = "" if quote else character
            elif character == "#" and not quote:
                break
            else:
                result.append(character)
        lines.append("".join(result))
    return "\n".join(lines)


def _code_only(source: str) -> str:
    """Preserve Ruby code positions while blanking comments and quoted text."""
    result: list[str] = []
    quote = ""
    escaped = False
    comment = False
    for character in source:
        if comment:
            if character == "\n":
                comment = False
            result.append("\n" if character == "\n" else " ")
        elif quote:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = ""
            result.append("\n" if character == "\n" else " ")
        elif character == "#":
            comment = True
            result.append(" ")
        elif character in ("'", '"'):
            quote = character
            result.append(" ")
        else:
            result.append(character)
    return "".join(result)


def _map_body(tail: str, start: int, closing: str, guard: str) -> str:
    """Find the literal map terminator outside Ruby comments and quoted strings."""
    quote = ""
    escaped = False
    comment = False
    for position in range(start, len(tail)):
        character = tail[position]
        if comment:
            if character == "\n":
                comment = False
        elif quote:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = ""
        elif character == "#":
            comment = True
        elif character in ("'", '"'):
            quote = character
        elif character == closing:
            if not tail.startswith(".freeze", position + 1):
                raise PinError(f"{guard}: unsupported SOURCE_SHA256 terminator")
            suffix = tail[position + 1 + len(".freeze") :]
            same_line, separator, later_lines = suffix.partition("\n")
            if _strip_comments(same_line).strip():
                raise PinError(f"{guard}: continued SOURCE_SHA256 expression")
            if separator:
                for line in later_lines.splitlines():
                    next_code = _strip_comments(line).lstrip()
                    if not next_code:
                        continue
                    if next_code.startswith((".", "&", "[", "(", "+", "-", "*", "/", "%", "|", "^", "?", ":", ",", ";", "\\")):
                        raise PinError(f"{guard}: continued SOURCE_SHA256 expression")
                    break
            return _strip_comments(tail[start:position])
    raise PinError(f"{guard}: unterminated SOURCE_SHA256 assignment")


def _source_map(source: str, guard: str) -> dict[str, str]:
    matches = list(ASSIGNMENT.finditer(source))
    if len(matches) != 1:
        raise PinError(f"{guard}: expected one SOURCE_SHA256 assignment")
    tail = source[matches[0].end() :]
    if BASE_MAP.match(tail):
        start = 1
        closing = "}"
    else:
        inherited = INHERITED_MAP.match(tail)
        if not inherited:
            raise PinError(f"{guard}: unsupported SOURCE_SHA256 assignment")
        start = inherited.end()
        closing = ")"
    body = _map_body(tail, start, closing, guard)
    pins: dict[str, str] = {}
    position = 0
    while position < len(body):
        if not body[position:].strip():
            break
        match = ENTRY.match(body, position)
        if not match:
            raise PinError(f"{guard}: unsupported SOURCE_SHA256 entry")
        _, relative, _, digest, comma = match.groups()
        if relative in pins:
            raise PinError(f"{guard}: duplicate SOURCE_SHA256 path: {relative}")
        pins[relative] = digest
        position = match.end()
        if body[position:].strip() and not comma:
            raise PinError(f"{guard}: missing SOURCE_SHA256 separator")
    if not pins:
        raise PinError(f"{guard}: empty SOURCE_SHA256 map")
    return pins


def _imported_modules(source: str, guard: str) -> set[str]:
    code = _code_only(source)
    if any(
        code[match.start() : match.end()] != "SOURCE_SHA256"
        for match in SOURCE_TOKEN.finditer(source)
    ):
        raise PinError(f"{guard}: unsupported source-map reference")
    bindings = list(ALIAS_ASSIGNMENT.finditer(code))
    imports = list(ALIAS_IMPORT.finditer(code))
    direct_imports = list(DIRECT_IMPORT.finditer(code))
    constant_reads = list(ALIAS_CONSTANT.finditer(code))
    modules = {match.group(1) for match in direct_imports}
    for alias in {match.group(1) for match in imports}:
        if "#{" in source:
            raise PinError(f"{guard}: interpolated source-map alias is unsupported: {alias}")
        alias_bindings = [match for match in bindings if match.group(1) == alias]
        if not alias_bindings:
            raise PinError(f"{guard}: unresolved source-map alias: {alias}")
        if len(alias_bindings) != 1:
            raise PinError(f"{guard}: ambiguous or unsupported source-map alias: {alias}")
        allowed = {(alias_bindings[0].start(1), alias_bindings[0].end(1))}
        allowed.update((match.start(1), match.end(1)) for match in constant_reads if match.group(1) == alias)
        tokens = {
            (match.start(), match.end())
            for match in re.finditer(rf"(?<![A-Za-z0-9_]){re.escape(alias)}(?![A-Za-z0-9_])", code)
        }
        if tokens != allowed:
            raise PinError(f"{guard}: ambiguous or unsupported source-map alias: {alias}")
        modules.add(alias_bindings[0].group(2))
    recognized = {
        match.span(1) for match in ASSIGNMENT.finditer(code)
    } | {
        (match.end() - len("SOURCE_SHA256"), match.end()) for match in direct_imports + imports
    } | {
        match.span(1) for match in OWN_MAP_READ.finditer(code)
    } | {
        match.span() for match in OWN_MAP_MERGE_ARG.finditer(code)
    }
    if re.search(r"::\s+SOURCE_SHA256\b", code) or {
        match.span() for match in SOURCE_TOKEN.finditer(code)
    } != recognized:
        raise PinError(f"{guard}: unsupported source-map reference")
    return modules


def check_source_pins(root: Path) -> dict[str, object]:
    root = root.resolve(strict=True)
    tracked = _tracked_files(root)
    guards = sorted(path for path in tracked if GUARD_PATTERN.fullmatch(path))
    if not guards:
        raise PinError("no tracked XML owner guards")
    modules: dict[str, str] = {}
    sources: dict[str, str] = {}
    for guard in guards:
        path = _regular_tracked_file(root, guard, tracked)
        source = path.read_text(encoding="utf-8")
        module = MODULE.search(source)
        if not module or module.group(1) in modules:
            raise PinError(f"{guard}: missing or duplicate guard module")
        modules[module.group(1)] = guard
        sources[guard] = source
    pins: dict[str, dict[str, str]] = {}
    graph: dict[str, set[str]] = {}
    for guard in guards:
        source = sources[guard]
        own_pins = _source_map(source, guard)
        for relative in own_pins:
            _regular_tracked_file(root, relative, tracked)
        imported: set[str] = set()
        for module in _imported_modules(source, guard):
            if module not in modules:
                raise PinError(f"{guard}: unknown source-map module: {module}")
            dependency = modules[module]
            if dependency not in own_pins:
                raise PinError(f"{guard}: map-defining guard is not pinned: {dependency}")
            imported.add(dependency)
        pinned_guards = {path for path in own_pins if path in guards}
        pins[guard] = own_pins
        graph[guard] = pinned_guards | imported
    state: dict[str, int] = {}
    closure: dict[str, set[str]] = {}

    def visit(guard: str) -> set[str]:
        if state.get(guard) == 1:
            raise PinError(f"cyclic XML guard source pins: {guard}")
        if state.get(guard) == 2:
            return closure[guard]
        state[guard] = 1
        result = set(pins[guard])
        for dependency in sorted(graph[guard]):
            result.update(visit(dependency))
        state[guard] = 2
        closure[guard] = result
        return result

    for guard in guards:
        visit(guard)
    for guard in guards:
        for relative, digest in pins[guard].items():
            file = root / relative
            if hashlib.sha256(file.read_bytes()).hexdigest() != digest:
                raise PinError(f"{guard}: stale source pin: {relative}")
    return {
        "guard_count": len(guards),
        "literal_pin_count": sum(map(len, pins.values())),
        "import_edge_count": sum(map(len, graph.values())),
        "closures": {guard: sorted(closure[guard]) for guard in guards},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        report = check_source_pins(args.root)
    except (OSError, UnicodeError, subprocess.CalledProcessError, PinError) as exc:
        print(f"XML source pin closure unavailable: {exc}", file=sys.stderr)
        return 1
    closure_bytes = json.dumps(report["closures"], sort_keys=True, separators=(",", ":")).encode()
    print(
        json.dumps(
            {
                "guard_count": report["guard_count"],
                "literal_pin_count": report["literal_pin_count"],
                "import_edge_count": report["import_edge_count"],
                "closure_sha256": hashlib.sha256(closure_bytes).hexdigest(),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
