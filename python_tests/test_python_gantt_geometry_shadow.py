# SPDX-License-Identifier: GPL-2.0-or-later
"""Check bounded Gantt geometry without enabling a Python Gantt route."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_gantt_geometry_shadow import GanttGeometryUnavailable, gantt_coordinates


class GanttGeometryShadowTest(unittest.TestCase):
    def coordinates(self, **overrides: object) -> dict[str, int]:
        values = {
            "date_from": "2026-02-01", "date_to": "2026-02-28",
            "start_date": "2026-02-10", "end_date": "2026-02-10",
            "progress": 0, "today": "2026-02-15", "zoom": 4,
        }
        values.update(overrides)
        return gantt_coordinates(**values)

    def test_one_day_zero_progress_and_missing_dates(self) -> None:
        self.assertEqual(
            {"start": 36, "bar_start": 36, "end": 40, "bar_end": 40,
             "bar_late_end": 40},
            self.coordinates(),
        )
        self.assertEqual({}, self.coordinates(start_date=None))
        self.assertEqual({}, self.coordinates(end_date=None))
        self.assertEqual({}, self.coordinates(start_date="2026-01-01", end_date="2026-01-31"))
        self.assertEqual({}, self.coordinates(start_date="2026-03-01", end_date="2026-03-10"))

    def test_clipped_month_spanning_bar(self) -> None:
        result = self.coordinates(
            start_date="2026-01-20", end_date="2026-03-15", progress=None,
        )
        self.assertEqual({"bar_start": 0, "bar_end": 112}, result)

    def test_ruby_date_nanosecond_rounding_at_pixel_boundaries(self) -> None:
        twenty_five = self.coordinates(
            date_from="2026-01-01", date_to="2026-03-31",
            start_date="2026-01-01", end_date="2026-01-25", progress=29,
        )
        self.assertEqual(29, twenty_five["bar_progress_end"])
        seventy_five = self.coordinates(
            date_from="2026-01-01", date_to="2026-03-31",
            start_date="2026-01-01", end_date="2026-03-16", progress=57,
        )
        self.assertEqual(170, seventy_five["bar_progress_end"])

    def test_calendar_cutover_is_bounded_to_gregorian_dates(self) -> None:
        self.assertEqual(
            {"start": 0, "bar_start": 0, "end": 4, "bar_end": 4,
             "bar_progress_end": 8, "bar_late_end": 8},
            self.coordinates(
                date_from="1582-10-15", date_to="1582-10-16",
                start_date="1582-10-15", end_date="1582-10-15",
                progress=100,
            ),
        )
        for field in ("date_from", "date_to", "start_date", "end_date", "today"):
            with self.subTest(field=field), self.assertRaises(GanttGeometryUnavailable):
                self.coordinates(**{field: "1582-10-04"})

    def test_unreviewed_inputs_fail_closed_without_io(self) -> None:
        invalid = [
            {"date_from": "2026-2-01"}, {"date_to": "2026-02-30"},
            {"date_to": "2026-01-31"}, {"date_to": "2028-02-28"},
            {"zoom": 0}, {"zoom": True}, {"zoom": 17},
            {"progress": -1}, {"progress": 101}, {"progress": False},
            {"start_date": "2026-02-12", "end_date": "2026-02-10"},
        ]
        with patch("builtins.open", side_effect=AssertionError("unexpected file access")):
            for fields in invalid:
                with self.subTest(fields=fields), self.assertRaises(GanttGeometryUnavailable):
                    self.coordinates(**fields)


if __name__ == "__main__":
    unittest.main()
