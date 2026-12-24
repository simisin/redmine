# SPDX-License-Identifier: GPL-2.0-or-later
"""Compute issue bar coordinates for a Rails-selected Gantt chart."""

from __future__ import annotations

import json
import re
import sys
from datetime import date
from fractions import Fraction
from math import floor
from pathlib import Path

if __name__ == "__main__":
    # Isolated Python omits the script directory from the import path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from python_gantt_window_shadow import calendar_grid

NANOSECONDS_PER_DAY = 86_400_000_000_000
MAX_WINDOW_DAYS = 744
MAX_ROWS = 1_000
MAX_INPUT_BYTES = 64 * 1024
DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z", re.ASCII)
GREGORIAN_CUTOVER = date(1582, 10, 15)


class GanttGeometryUnavailable(ValueError):
    """The supplied projection is outside the reviewed Gantt profile."""


def _date(value: str | None, *, optional: bool = False) -> date | None:
    if value is None and optional:
        return None
    if type(value) is not str or DATE_PATTERN.fullmatch(value) is None:
        raise GanttGeometryUnavailable("Gantt date is not canonical")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise GanttGeometryUnavailable("Gantt date is invalid") from exc
    if parsed < GREGORIAN_CUTOVER:
        raise GanttGeometryUnavailable("Gantt date predates the Ruby calendar cutover")
    return parsed


def _ruby_progress_nanoseconds(days: int, progress: int | float) -> int:
    # Ruby Date adds a Float, then rounds the resulting fractional day to a nanosecond.
    binary_days = days * (progress / 100.0)
    nanoseconds = Fraction.from_float(binary_days) * NANOSECONDS_PER_DAY
    return floor(nanoseconds + Fraction(1, 2))


def gantt_coordinates(
    *,
    date_from: str,
    date_to: str,
    start_date: str | None,
    end_date: str | None,
    progress: int | float | None,
    today: str,
    zoom: int,
    version: bool = False,
) -> dict[str, int]:
    """Match Gantt#coordinates for a bounded caller-selected issue; never authorize it."""
    first = _date(date_from)
    last = _date(date_to)
    start = _date(start_date, optional=True)
    end = _date(end_date, optional=True)
    current = _date(today)
    # Only the standalone version schedule uses a fractional percentage.
    progress_types = (int, float) if version else (int,)
    if (
        type(zoom) is not int or not 1 <= zoom <= 16
        or progress is not None and (type(progress) not in progress_types or not 0 <= progress <= 100)
        or last < first or (last - first).days + 1 > MAX_WINDOW_DAYS
        or start is not None and end is not None and start > end
    ):
        raise GanttGeometryUnavailable("Gantt coordinates are outside the reviewed profile")

    if start is None or end is None or start > last or end < first:
        return {}

    window_days = (last - first).days + 1
    coordinates: dict[str, int] = {}
    if start >= first:
        coordinates["start"] = (start - first).days * zoom
        coordinates["bar_start"] = coordinates["start"]
    else:
        coordinates["bar_start"] = 0
    if end <= last:
        coordinates["end"] = ((end - first).days + 1) * zoom
        coordinates["bar_end"] = coordinates["end"]
    else:
        coordinates["bar_end"] = window_days * zoom

    if progress is not None:
        progressed = _ruby_progress_nanoseconds((end - start).days + 1, progress)
        progress_from_window = (start - first).days * NANOSECONDS_PER_DAY + progressed
        if progress_from_window > 0 and progressed > 0:
            if progress_from_window < (last - first).days * NANOSECONDS_PER_DAY:
                coordinates["bar_progress_end"] = floor(
                    Fraction(progress_from_window * zoom, NANOSECONDS_PER_DAY)
                )
            else:
                coordinates["bar_progress_end"] = window_days * zoom

        if start.toordinal() * NANOSECONDS_PER_DAY + progressed <= current.toordinal() * NANOSECONDS_PER_DAY:
            late_date = min(current, end).toordinal() + 1
            if late_date > first.toordinal() and late_date > start.toordinal():
                if late_date < last.toordinal():
                    coordinates["bar_late_end"] = (late_date - first.toordinal()) * zoom
                else:
                    coordinates["bar_late_end"] = window_days * zoom

    return coordinates


def chart_coordinates(chart: object) -> list[dict[str, int] | None]:
    """Keep each result in input order, leaving unsupported bars to Rails."""
    if not isinstance(chart, dict) or chart.keys() != {
        "date_from", "date_to", "today", "zoom", "rows",
    }:
        raise GanttGeometryUnavailable("Invalid Gantt chart")
    rows = chart["rows"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise GanttGeometryUnavailable("Invalid Gantt batch size")
    results = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 3:
            raise GanttGeometryUnavailable("Invalid Gantt row")
        try:
            coords = gantt_coordinates(
                date_from=chart["date_from"], date_to=chart["date_to"],
                today=chart["today"], zoom=chart["zoom"],
                start_date=row[0], end_date=row[1], progress=row[2],
            )
        except GanttGeometryUnavailable:
            results.append(None)
        else:
            results.append(coords)
    return results


def render_chart(chart: object) -> list | dict:
    """Compute a calendar and issue bars together for full HTML renders."""
    if not isinstance(chart, dict) or "months" not in chart:
        return chart_coordinates(chart)
    if chart.keys() != {"date_from", "date_to", "today", "zoom", "months", "rows"}:
        raise GanttGeometryUnavailable("Invalid calendar request")
    bars = {key: value for key, value in chart.items() if key != "months"}
    return {
        "calendar": calendar_grid(
            first=_date(chart["date_from"]), last=_date(chart["date_to"]),
            today=_date(chart["today"]), months=chart["months"], scale=chart["zoom"],
        ),
        "bars": [] if bars["rows"] == [] else chart_coordinates(bars),
    }


def main() -> int:
    payload = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if len(payload) > MAX_INPUT_BYTES:
        return 1
    try:
        results = render_chart(json.loads(payload))
    except (ValueError, RecursionError):
        return 1
    json.dump(results, sys.stdout, separators=(",", ":"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
