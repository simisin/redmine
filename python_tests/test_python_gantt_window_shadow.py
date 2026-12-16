# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded Gantt month-window parity and rejection cases."""

import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_gantt_window_shadow import GanttWindowUnavailable, calendar_grid, gantt_window


class GanttWindowShadowTest(unittest.TestCase):
    def test_grid_uses_iso_weeks_and_clips_both_ends(self) -> None:
        grid = calendar_grid(first=date(2021, 1, 1), last=date(2021, 2, 28),
                             today=date(2021, 1, 1), months=2, scale=16)
        self.assertEqual(grid["weeks"][:2], [[0, 47, 0], [48, 111, 1]])
        self.assertEqual(grid["months"], [[0, 495, 2021, 1], [496, 447, 2021, 2]])
        self.assertEqual(grid["days"][-1], [928, 28, 7])
        self.assertEqual(grid["today"], 15)
        self.assertEqual(grid["previous"], [2020, 11])
        self.assertEqual(grid["next"], [2021, 3])
        grid = calendar_grid(first=date(2024, 12, 1), last=date(2024, 12, 31),
                             today=date(2025, 1, 1), months=1, scale=4)
        self.assertEqual(grid["weeks"][-1], [116, 7, 1])
        self.assertEqual(grid["days"], [])
        self.assertIsNone(grid["today"])

    def test_grid_hides_weeks_at_minimum_zoom_and_handles_leap_day(self) -> None:
        values = dict(first=date(2024, 2, 1), last=date(2024, 2, 29),
                      today=date(2024, 2, 29), months=1)
        grid = calendar_grid(**values, scale=2)
        self.assertEqual(grid["weeks"], [])
        self.assertEqual(grid["today"], 57)
        self.assertEqual(calendar_grid(**values, scale=8)["days"][-1], [224, 29, 4])
        for scale in (1, 3, True, 16.0, 32):
            with self.assertRaises(GanttWindowUnavailable):
                calendar_grid(**values, scale=scale)

    def test_leap_month_and_navigation(self) -> None:
        self.assertEqual(gantt_window(year=2024, month=2, months=1, zoom=2), {
            "date_from": "2024-02-01",
            "date_to": "2024-02-29",
            "previous": {"year": 2024, "month": 1, "months": 1, "zoom": 2},
            "next": {"year": 2024, "month": 3, "months": 1, "zoom": 2},
        })

    def test_long_window_and_year_rollover(self) -> None:
        self.assertEqual(gantt_window(year=2025, month=12, months=24, zoom=4), {
            "date_from": "2025-12-01",
            "date_to": "2027-11-30",
            "previous": {"year": 2023, "month": 12, "months": 24, "zoom": 4},
            "next": {"year": 2027, "month": 12, "months": 24, "zoom": 4},
        })

    def test_admitted_year_edges(self) -> None:
        self.assertEqual(
            gantt_window(year=1585, month=1, months=24, zoom=1)["previous"]["year"],
            1583,
        )
        self.assertEqual(
            gantt_window(year=9997, month=12, months=24, zoom=4)["next"]["year"],
            9999,
        )

    def test_rejects_non_integer_and_out_of_range_values(self) -> None:
        valid = {"year": 2026, "month": 5, "months": 6, "zoom": 2}
        for field, values in {
            "year": (1584, 9998, "2026", True),
            "month": (0, 13, "5", True),
            "months": (0, 25, "6", True),
            "zoom": (0, 5, "2", True),
        }.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    with self.assertRaises(GanttWindowUnavailable):
                        gantt_window(**(valid | {field: value}))


if __name__ == "__main__":
    unittest.main()
