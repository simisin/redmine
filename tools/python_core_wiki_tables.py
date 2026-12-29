# SPDX-License-Identifier: GPL-2.0-or-later
"""Add local sorting links to simple tables after Wiki markup sanitization."""

import re
from decimal import Decimal
from html import unescape


MAX_TABLES = MAX_COLUMNS = 64


def valid_selection(value):
    match = re.fullmatch(r"([1-9][0-9]?)-([1-9][0-9]?)-(asc|desc)", value)
    return match is not None and int(match[1]) <= MAX_TABLES and int(match[2]) <= MAX_COLUMNS


def _key(cell):
    text = unescape(re.sub(r"<[^>]*>", "", cell)).strip().casefold()
    if re.fullmatch(r"[+-]?[0-9]{1,24}(?:\.[0-9]{1,24})?", text):
        return (0, Decimal(text))
    return (1, text)


def _cells(row, tag):
    parts = re.split(f"(</?{tag}>)", row)
    if len(parts) < 5 or len(parts) > 4 * MAX_COLUMNS + 1 or len(parts) % 4 != 1:
        return []
    if any(s.strip() for s in parts[::4]) or any(s != f"<{tag}>" for s in parts[1::4]):
        return []
    if any(s != f"</{tag}>" for s in parts[3::4]):
        return []
    return parts[2::4]


def _simple(body, number, selection):
    parts = re.split(r"(</?tr>)", body)
    if not 13 <= len(parts) <= 4 * 512 + 1 or len(parts) % 4 != 1:
        return body
    if any(s != "<tr>" for s in parts[1::4]) or any(s != "</tr>" for s in parts[3::4]):
        return body
    wrappers = [re.sub(r"\s+", "", s) for s in parts[::4]]
    if any(wrappers[2:-1]) or (wrappers[0], wrappers[1], wrappers[-1]) not in (
        ("<thead>", "</thead><tbody>", "</tbody>"), ("", "", ""), ("<tbody>", "", "</tbody>"),
    ):
        return body
    rows = parts[2::4]
    headings = _cells(rows[0], "th")
    records = [_cells(row, "td") for row in rows[1:]]
    if not headings or any(len(cells) != len(headings) for cells in records):
        return body
    header = []
    for column, name in enumerate(headings, 1):
        prefix = f"{number}-{column}-"
        active = selection in (prefix + "asc", prefix + "desc")
        descending = selection == prefix + "desc"
        aria = ""
        if active:
            order = "descending" if descending else "ascending"
            aria = f' aria-sort="{order}"'
            records.sort(key=lambda row: _key(row[column - 1]), reverse=descending)
        toggle = active and not descending
        action, icon = ("desc", "↓") if toggle else ("asc", "↑")
        header.append(f'<th{aria}>{name} <a href="?sort_table={prefix}{action}" '
                      f'aria-label="Sort column {column} {action}ending">{icon}</a></th>')
    parts[2] = "".join(header)
    if selection.startswith(f"{number}-"):
        parts[6::4] = ["".join(f"<td>{cell}</td>" for cell in cells) for cells in records]
    return "".join(parts)


def sortable_tables(markup, selection):
    # Process only complete top-level tables without nested tables or merged cells.
    parts = re.split(r"(</?table>)", markup)
    depth = number = 0
    for index in range(1, len(parts), 2):
        if parts[index] == "<table>":
            depth += 1
            if depth == 1:
                number += 1
                if number <= MAX_TABLES and parts[index + 2:index + 3] == ["</table>"]:
                    parts[index + 1] = _simple(parts[index + 1], number, selection)
        else:
            depth -= 1
    return "".join(parts)
