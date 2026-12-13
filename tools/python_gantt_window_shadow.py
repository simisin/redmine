# SPDX-License-Identifier: GPL-2.0-or-later
"""Read-only parity shadow for bounded Redmine Gantt month navigation."""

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
