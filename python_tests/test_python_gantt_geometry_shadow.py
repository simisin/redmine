# SPDX-License-Identifier: GPL-2.0-or-later
"""Check bounded Gantt geometry without enabling a Python Gantt route."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_gantt_geometry_shadow import (
    MAX_INPUT_BYTES, MAX_ROWS, GanttGeometryUnavailable, chart_coordinates, gantt_coordinates,
)


class ChartCoordinatesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.chart = {
            "date_from": "2026-02-01", "date_to": "2026-02-28",
            "today": "2026-02-15", "zoom": 4,
            "rows": [["2026-02-10", "2026-02-10", 0],
                     ["2026-02-10", "2026-02-10", True],
                     ["2026-01-10", "2026-03-01", None]],
        }

    def run_worker(self, payload: bytes) -> subprocess.CompletedProcess:
        script = Path(__file__).resolve().parents[1] / "tools/python_gantt_geometry_shadow.py"
        return subprocess.run(
            [sys.executable, "-I", "-S", "-B", script],
            input=payload, capture_output=True, timeout=5,
        )

    def test_batch_keeps_unsupported_rows_in_place(self) -> None:
        result = self.run_worker(json.dumps(self.chart).encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [
            {"start": 36, "bar_start": 36, "end": 40, "bar_end": 40, "bar_late_end": 40},
            None, {"bar_start": 0, "bar_end": 112},
        ])

    def test_batch_limits_and_shape(self) -> None:
        row = self.chart["rows"][0]
        batch = dict(self.chart, rows=[row] * MAX_ROWS)
        result = self.run_worker(json.dumps(batch).encode())
        self.assertEqual(len(json.loads(result.stdout)), MAX_ROWS)
        for rows in ([], [row] * (MAX_ROWS + 1), [row, []], {}, None):
            with self.assertRaises(GanttGeometryUnavailable):
                chart_coordinates(dict(self.chart, rows=rows))
        with self.assertRaises(GanttGeometryUnavailable):
            chart_coordinates(dict(self.chart, subject="unexpected"))
        for payload in (b"{", b" " * MAX_INPUT_BYTES + json.dumps(self.chart).encode()):
            result = self.run_worker(payload)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")

    def test_calendar_and_bars_share_one_bounded_reply(self) -> None:
        chart = dict(self.chart, months=1, rows=[])
        result = self.run_worker(json.dumps(chart).encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout)
        self.assertEqual(response["bars"], [])
        self.assertEqual(response["calendar"]["months"], [[0, 111, 2026, 2]])
        self.assertEqual(response["calendar"]["today"], 59)
        chart.update(date_from="2024-01-01", date_to="2025-12-31", zoom=16, months=24,
                     rows=[["2024-01-01", "2025-12-31", 1]] * MAX_ROWS)
        result = self.run_worker(json.dumps(chart).encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(len(result.stdout), 160 * 1024)
        response = json.loads(result.stdout)
        self.assertEqual(len(response["bars"]), MAX_ROWS)
        self.assertEqual(len(response["calendar"]["days"]), 731)
        self.assertIsNone(response["calendar"]["today"])
        chart["months"] = 23
        result = self.run_worker(json.dumps(chart).encode())
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")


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
