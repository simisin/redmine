# SPDX-License-Identifier: GPL-2.0-or-later
"""Read-only parity shadow for a bounded Redmine Gantt coordinate projection."""

from __future__ import annotations

import re
from datetime import date
from fractions import Fraction
from math import floor

NANOSECONDS_PER_DAY = 86_400_000_000_000
MAX_WINDOW_DAYS = 744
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


def _ruby_progress_nanoseconds(days: int, progress: int) -> int:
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
    progress: int | None,
    today: str,
    zoom: int,
) -> dict[str, int]:
    """Match Gantt#coordinates for a bounded caller-selected issue; never authorize it."""
    first = _date(date_from)
    last = _date(date_to)
    start = _date(start_date, optional=True)
    end = _date(end_date, optional=True)
    current = _date(today)
    if (
        type(zoom) is not int or not 1 <= zoom <= 16
        or progress is not None and (type(progress) is not int or not 0 <= progress <= 100)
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
