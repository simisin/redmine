# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded comparisons matching Redmine's WikiDiff and WikiAnnotate."""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from html import escape


@dataclass
class Comparison:
    remaining: int = 250_000

    def changes(self, before: list[str], after: list[str]) -> Iterator[tuple[int, int, int, int]]:
        """Yield half-open ranges between consecutive matches in the two sequences."""
        start, left, right = 0, len(before), len(after)
        while start < min(left, right) and before[start] == after[start]:
            start += 1
        while start < min(left, right) and before[left - 1] == after[right - 1]:
            left -= 1
            right -= 1

        # Match the tie order of lib/redmine/string_array_diff/diff.rb
        # (Copyright 2001 Lars Christensen), including repeated words and lines.
        occurrences = defaultdict(list)
        for j in range(start, right):
            occurrences[after[j]].append(j)
        ends, links = [], []
        for i in range(start, left):
            candidates = occurrences.get(before[i], ())
            self.remaining -= len(candidates)
            if self.remaining < 0:
                raise ValueError("Wiki comparison exceeds the match budget")
            for j in reversed(candidates):
                k = bisect_left(ends, j)
                if k < len(ends) and ends[k] == j:
                    continue
                link = (i, j, links[k - 1] if k else None)
                if k == len(ends):
                    ends.append(j)
                    links.append(link)
                else:
                    ends[k], links[k] = j, link

        matches = [(left, right)]
        link = links[-1] if links else None
        while link:
            i, j, link = link
            matches.append((i, j))
        a = b = start
        for i, j in reversed(matches):
            if i != a or j != b:
                yield a, i, b, j
            a, b = i + 1, j + 1


def _split(pattern: str, text: str) -> list[str]:
    parts = re.split(pattern, text, flags=re.ASCII)
    while parts and not parts[-1]:
        parts.pop()
    return parts


def _words(text: str) -> list[str]:
    return [word for word in _split(r"(\s+)", text) if word != " "]


def _escaped(text: str) -> str:
    return escape(text).replace("&#x27;", "&#39;")


def diff_html(older: str, newer: str) -> str:
    before, after = _words(older), _words(newer)
    parts = []
    offset = 0
    for a, i, b, j in Comparison().changes(before, after):
        parts.extend(map(_escaped, after[offset:b]))
        if b != j:
            parts.append('<span class="diff_in">' + _escaped(" ".join(after[b:j])) + '</span>')
        if a != i:
            # Rails appends separators only after the deletion buffer becomes nonempty.
            removed = before[a:i]
            if not removed[0]:
                removed.pop(0)
            parts.append('<span class="diff_out">' + _escaped(" ".join(removed)) + '</span>')
        offset = j
    parts.extend(map(_escaped, after[offset:]))
    return " ".join(parts)


def _lines(text: str) -> list[str]:
    lines = _split(r"\r?\n", text)
    if len(lines) > 4096:
        raise ValueError("Too many Wiki lines")
    return lines


def annotate(revisions: Iterator[tuple[int, int | None, str]]) -> list[dict]:
    """Walk newest to oldest, retaining the original display order and line text."""
    version, author, text = next(revisions)
    current = _lines(text)
    lines = [{"line": n, "text": value} for n, value in enumerate(current, 1)]
    positions = list(range(len(lines)))
    comparison = Comparison()
    for previous, previous_author, text in revisions:
        earlier = _lines(text)
        changes = list(comparison.changes(earlier, current))
        for _, _, b, j in changes:
            for index in positions[b:j]:
                if index != -1 and "version" not in lines[index]:
                    lines[index].update(version=version, author_id=author)
        if all("version" in line for line in lines):
            break
        # WikiAnnotate first records additions and only then adjusts positions.
        # Preserve its mixed replacement ordering and compact once per revision.
        for a, i, b, j in changes:
            if a < i:
                positions.extend([None] * max(0, a - len(positions)))
                positions[a:a] = [-1] * (i - a)
            if b < j:
                positions.extend([None] * max(0, j - len(positions)))
                positions[b:j] = [None] * (j - b)
        positions = [p for p in positions if p is not None]
        version, author, current = previous, previous_author, earlier

    for line in lines:
        line.setdefault("version", version)
        if line.get("author_id") is None and version == 1:
            line["author_id"] = author
    return lines
