# SPDX-License-Identifier: GPL-2.0-or-later
"""Calendar layout and month navigation for bounded Redmine Gantt charts."""

from __future__ import annotations

from datetime import date, timedelta


class GanttWindowUnavailable(ValueError):
    """The requested Gantt window is outside the reviewed profile."""


def _month_start(year: int, month: int, offset: int) -> date:
    shifted_year, shifted_month = divmod(year * 12 + month - 1 + offset, 12)
    return date(shifted_year, shifted_month + 1, 1)


def gantt_window(*, year: int, month: int, months: int, zoom: int) -> dict:
    """Match Gantt's month bounds and navigation for explicit bounded inputs."""
    if (
        type(year) is not int or not 1585 <= year <= 9997
        or type(month) is not int or not 1 <= month <= 12
        or type(months) is not int or not 1 <= months <= 24
        or type(zoom) is not int or not 1 <= zoom <= 4
    ):
        raise GanttWindowUnavailable("Gantt window is outside the reviewed profile")

    first = date(year, month, 1)
    last = _month_start(year, month, months) - timedelta(days=1)
    previous = _month_start(year, month, -months)
    following = _month_start(year, month, months)
    return {
        "date_from": first.isoformat(),
        "date_to": last.isoformat(),
        "previous": {"year": previous.year, "month": previous.month,
                     "months": months, "zoom": zoom},
        "next": {"year": following.year, "month": following.month,
                 "months": months, "zoom": zoom},
    }


def calendar_grid(*, first: date, last: date, today: date, months: int, scale: int) -> dict:
    """Return numeric cells only. Rails supplies translated labels and links."""
    if type(scale) is not int or scale not in (2, 4, 8, 16):
        raise GanttWindowUnavailable("Invalid pixels per day")
    window = gantt_window(
        year=first.year, month=first.month, months=months, zoom=scale.bit_length() - 1,
    )
    if first.isoformat() != window["date_from"] or last.isoformat() != window["date_to"]:
        raise GanttWindowUnavailable("Calendar must cover complete months")

    month_cells = []
    for index in range(months):
        start = _month_start(first.year, first.month, index)
        end = _month_start(first.year, first.month, index + 1)
        month_cells.append([
            (start - first).days * scale, (end - start).days * scale - 1,
            start.year, start.month,
        ])

    week_cells = []
    if scale >= 4:
        # The initial partial week is an unlabelled cell. Full weeks start on Monday.
        gap = (-first.weekday()) % 7
        if gap:
            week_cells.append([0, gap * scale - 1, 0])
        for offset in range(gap, (last - first).days + 1, 7):
            monday = first + timedelta(days=offset)
            width = min(7, (last - monday).days + 1) * scale - 1
            week_cells.append([offset * scale, width, monday.isocalendar().week])

    day_cells = []
    if scale >= 8:
        for offset in range((last - first).days + 1):
            day = first + timedelta(days=offset)
            day_cells.append([offset * scale, day.day, day.isoweekday()])
    return {
        "months": month_cells, "weeks": week_cells, "days": day_cells,
        "today": ((today - first).days + 1) * scale - 1 if first <= today <= last else None,
        "previous": [window["previous"]["year"], window["previous"]["month"]],
        "next": [window["next"]["year"], window["next"]["month"]],
    }
