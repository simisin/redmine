# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded Redmine issue number, duration and calendar filters for SQLite."""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import cached_property

RANGE_FIELDS = {
    "start_date": "date", "due_date": "date", "created_on": "date_past",
    "updated_on": "date_past", "closed_on": "date_past", "estimated_hours": "hour",
    "done_ratio": "int",
}
COMPARISONS = ("=", ">=", "<=", "><")
WEEKS = {"w": (0, 6), "lw": (-7, -1), "l2w": (-14, -1), "nw": (7, 13)}
PERIODS = (*WEEKS, "ld", "nd", "lm", "nm", "t", "m", "y")
OFFSETS = ("><t-", "><t+", ">t-", ">t+", "<t-", "<t+", "t-", "t+")


def week_bounds(today: date, first: int, operator: str) -> tuple[date, date]:
    if not 1 <= first <= 7:
        raise ValueError("Invalid first weekday")
    start = today - timedelta(days=(today.isoweekday() - first) % 7)
    low, high = WEEKS[operator]
    return start + timedelta(days=low), start + timedelta(days=high)


@dataclass
class QueryDates:
    """Resolve the query week once per snapshot, only when a week filter is present."""

    db: object
    uid: int | None
    language: bytes = b""
    now: datetime = field(default_factory=lambda: datetime.now(UTC))

    @cached_property
    def zone(self):
        from python_core_time_policy import local_zone

        # A blank preference means server local time, including at a DST boundary.
        return local_zone(self.db, self.uid, fallback=None) if self.uid else None

    @cached_property
    def day(self) -> date:
        return self.now.astimezone(self.zone).date()

    @cached_property
    def week(self) -> tuple[date, int]:
        from python_core_locale import anonymous_locale, caller_language, label, language_settings

        settings = caller_language(self.db, self.uid, language_settings(self.db))
        locale = anonymous_locale(settings, self.language)
        # Rails Query uses the locale even if the calendar display has an override.
        first = int(label(locale, "general_first_day_of_week"))
        return self.day, first


def short_filter(kind: str, raw: str) -> tuple[str, list[str]]:
    operators = ("!*", "*", "=")
    if kind in ("date", "date_past"):
        operators = OFFSETS + PERIODS + operators
    if kind in ("list", "bool"):
        operators += ("!",)
    else:
        operators += (">=", "<=", "><")
    operator = next((op for op in operators if raw.startswith(op)), "")
    values = raw[len(operator):].split("|")
    if len(values) > 100:
        raise ValueError("Too many filter values")
    return operator or "=", values


def parse_hours(value: str) -> float:
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,12}(?:[.,][0-9]{1,12})?h?", value):
        return float(value.removesuffix("h").replace(",", "."))
    hours = re.fullmatch(r"([0-9]{1,12})\s*(?:h|hours?)", value, re.I)
    if hours:
        return float(hours[1])
    match = re.fullmatch(r"([0-9]{1,12}):([0-9]{1,12})", value)
    if not match:
        match = re.fullmatch(r"(?:([0-9]{1,12})\s*(?:h|hours?))?\s*([0-9]{1,12})\s*(?:m|min)?", value, re.I)
    if not match:
        raise ValueError("Invalid hour filter")
    return int(match[1] or 0) + int(match[2]) / 60.0


def _numeric(kind: str, column: str, operator: str, values: list[str], args: list) -> str:
    if operator not in COMPARISONS or len(values) != (2 if operator == "><" else 1):
        raise ValueError("Invalid numeric comparison")
    if kind == "int":
        parts = values[0].split(",") if operator == "=" else values
        if len(parts) > 100 or not all(re.fullmatch(r"[+-]?[0-9]{1,18}", part) for part in parts):
            raise ValueError("Invalid integer filter")
        numbers = list(map(int, parts))
    elif kind == "hour":
        numbers = [parse_hours(value) for value in values]
    else:
        if not all(re.fullmatch(r"[+-]?[0-9]{1,18}(?:\.[0-9]{0,18})?", value) for value in values):
            raise ValueError("Invalid decimal filter")
        numbers = list(map(float, values))
    if operator == "=":
        if kind == "int":
            args.extend(numbers)
            return column + " IN (" + ",".join("?" for _ in numbers) + ")"
        # Match Query#sql_for_field for floating point values and durations.
        args.extend((numbers[0] - 1e-5, numbers[0] + 1e-5))
        return column + " BETWEEN ? AND ?"
    args.extend(numbers)
    if operator == "><":
        return column + " BETWEEN ? AND ?"
    return column + (" >= ?" if operator == ">=" else " <= ?")


def _days(operator: str, values: list[str], today: date | QueryDates) -> tuple[date | None, date | None]:
    if operator in WEEKS:
        if values != [""] or not isinstance(today, QueryDates):
            raise ValueError("Invalid week filter")
        return week_bounds(*today.week, operator)
    if isinstance(today, QueryDates) and operator in PERIODS + OFFSETS:
        today = today.day
    if operator in PERIODS:
        if values != [""]:
            raise ValueError("Unexpected period value")
        if operator == "y":
            return date(today.year, 1, 1), date(today.year, 12, 31)
        if operator in ("m", "lm", "nm"):
            first = today.replace(day=1)
            if operator == "lm":
                first = (first - timedelta(days=1)).replace(day=1)
            elif operator == "nm":
                first = (first + timedelta(days=31)).replace(day=1)
            return first, first.replace(day=calendar.monthrange(first.year, first.month)[1])
        target = today + timedelta(days={"ld": -1, "t": 0, "nd": 1}[operator])
        return target, target
    if operator in OFFSETS:
        if len(values) != 1 or not re.fullmatch(r"[0-9]{1,5}", values[0]):
            raise ValueError("Invalid relative date")
        delta = int(values[0]) * (-1 if operator.endswith("-") else 1)
        target = today + timedelta(days=delta)
        if operator.startswith("><"):
            return min(today, target), max(today, target)
        return (None if operator.startswith("<") else target, None if operator.startswith(">") else target)
    if (operator not in COMPARISONS or len(values) != (2 if operator == "><" else 1)
            or not all(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", v) for v in values)):
        raise ValueError("Invalid date comparison")
    days = [date.fromisoformat(v) for v in values]
    return (None if operator == "<=" else days[0], None if operator == ">=" else days[-1])


def range_condition(kind: str, column: str, operator: str, values: list[str], args: list,
                    today: date | QueryDates, *, custom: bool = False, timestamp: bool = False) -> str:
    if operator in ("*", "!*"):
        if values != [""]:
            raise ValueError("Unexpected presence value")
        if operator == "*":
            return column + " IS NOT NULL" + (f" AND {column}<>''" if custom else "")
        return column + " IS NULL" + (f" OR {column}=''" if custom else "")
    if kind in ("date", "date_past"):
        if kind == "date_past" and (operator.endswith("+") or operator in ("nd", "nm", "nw")):
            raise ValueError("Unsupported future date filter")
        start, end = _days(operator, values, today)
        conditions = []
        if custom:
            conditions.append(column + "<>''")
        # Redmine stores local wall time (config.active_record.default_timezone = :local).
        for day, comparison in ((start, ">"), (end, "<=")):
            if day is not None:
                if comparison == ">":
                    day -= timedelta(days=1)
                boundary = datetime.combine(day, time.max)
                if timestamp and isinstance(today, QueryDates):
                    # User timestamps are stored in UTC. Resolve each endpoint independently across DST.
                    boundary = boundary.replace(tzinfo=today.zone).astimezone(UTC).replace(tzinfo=None)
                args.append(boundary.isoformat(" ", timespec="seconds" if custom else "microseconds"))
                conditions.append(f"{column} {comparison} ?")
        return " AND ".join(conditions)
    if custom:
        return column + "<>'' AND " + _numeric(kind, f"CAST({column} AS decimal(30,3))", operator, values, args)
    return _numeric(kind, column, operator, values, args)
