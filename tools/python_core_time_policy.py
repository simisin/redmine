# SPDX-License-Identifier: GPL-2.0-or-later
"""Redmine activity choices, worker dates and time logging limits."""

from __future__ import annotations

import math
import re
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from python_catalog import MAX_ROWS
from python_core_custom_fields import _list_values
from python_core_projects import InvalidProjectQuery, permissions_for
from python_core_ranges import parse_hours
from python_core_time_entries import rounded_minutes
from python_core_writes import FieldError

# Rails accepts both friendly names and IANA identifiers.
ZONES = {
    "Tokyo": "Asia/Tokyo", "Osaka": "Asia/Tokyo", "Sapporo": "Asia/Tokyo",
    "Seoul": "Asia/Seoul", "Beijing": "Asia/Shanghai", "Hong Kong": "Asia/Hong_Kong",
    "Singapore": "Asia/Singapore", "Mumbai": "Asia/Kolkata", "Sydney": "Australia/Sydney",
    "London": "Europe/London", "Berlin": "Europe/Berlin", "Paris": "Europe/Paris",
    "Eastern Time (US & Canada)": "America/New_York", "Central Time (US & Canada)": "America/Chicago",
    "Mountain Time (US & Canada)": "America/Denver", "Pacific Time (US & Canada)": "America/Los_Angeles",
}


def local_day(db, uid: int, now: datetime) -> date:
    return now.astimezone(local_zone(db, uid)).date()


def local_zone(db, uid: int):
    row = db.execute("SELECT time_zone FROM user_preferences WHERE user_id=?", (uid,)).fetchone()
    if not row:
        row = db.execute("SELECT value FROM settings WHERE name='default_users_time_zone'").fetchone()
    if not row or row[0] in (None, "", "UTC", "Etc/UTC"):
        return UTC
    try:
        return ZoneInfo(ZONES.get(row[0], row[0]))
    except ZoneInfoNotFoundError as exc:
        raise ValueError("Unsupported time zone") from exc


def activities(db, pid):
    rows = db.execute("""
        SELECT id,parent_id FROM enumerations WHERE type='TimeEntryActivity' AND active=TRUE
        AND (project_id IS NULL OR project_id=?) AND id NOT IN (
            SELECT parent_id FROM enumerations WHERE type='TimeEntryActivity'
            AND project_id=? AND parent_id IS NOT NULL
        ) ORDER BY position,id LIMIT ?
    """, (pid, pid, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many time activities")
    return dict(rows)


def default_activity(db, pid, uid):
    choices = activities(db, pid)
    if len(choices) <= 1:
        return next(iter(choices), None)
    defaults = db.execute("""
        SELECT r.default_time_entry_activity_id FROM members m JOIN member_roles mr ON mr.member_id=m.id
        JOIN roles r ON r.id=mr.role_id WHERE m.user_id=? AND m.project_id=?
        AND r.default_time_entry_activity_id IS NOT NULL ORDER BY r.position,r.id LIMIT ?
    """, (uid, pid, MAX_ROWS + 1)).fetchall()
    if len(defaults) > MAX_ROWS:
        raise ValueError("Too many role defaults")
    defaults += db.execute("""
        SELECT id FROM enumerations WHERE type='TimeEntryActivity' AND is_default=TRUE ORDER BY id LIMIT 1
    """).fetchall()
    for (value,) in defaults:
        for activity, parent in choices.items():
            if value in (activity, parent):
                return activity
    return None


def assignable(db, pid, uid):
    roles = db.execute("""
        SELECT r.permissions FROM users u JOIN members m ON m.user_id=u.id
        JOIN member_roles mr ON mr.member_id=m.id JOIN roles r ON r.id=mr.role_id
        WHERE u.id=? AND u.status=1 AND u.type='User' AND m.project_id=? LIMIT ?
    """, (uid, pid, MAX_ROWS + 1)).fetchall()
    if len(roles) > MAX_ROWS:
        raise ValueError("Too many assigned roles")
    return "log_time" in permissions_for(roles)


def duration(raw, errors):
    if raw is None or isinstance(raw, str) and not raw.strip():
        return None
    if type(raw) not in (str, int, float):
        raise InvalidProjectQuery
    try:
        if isinstance(raw, str):
            try:
                value = parse_hours(raw)
            except ValueError:
                value = float(raw.replace(",", "."))
        else:
            value = float(raw)
        if not math.isfinite(value) or abs(value) > 1e12:
            raise ValueError
        return value
    except (ValueError, OverflowError):
        errors.append(FieldError("hours", "invalid"))
        return 0.0


def spent_date(raw, errors):
    if raw is None or isinstance(raw, str) and not raw.strip():
        return None
    if not isinstance(raw, str):
        raise InvalidProjectQuery
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}( 00:00:00)?", raw):
            raise ValueError
        return date.fromisoformat(raw[:10])
    except ValueError:
        errors.append(FieldError("spent_on", "not_a_date"))
        return None


def _format(hours, settings):
    minutes = rounded_minutes(hours)
    if settings.get("timespan_format", "minutes") != "minutes":
        return f"{minutes / 60:.2f}"
    h, m = divmod(abs(minutes), 60)
    return f"{'-' if minutes < 0 else ''}{h}:{m:02}"


def validate_time(db, values, old, issue, settings, now, errors):
    hours, day, uid = values["hours"], values["spent_on"], values["user_id"]
    needed = _list_values(settings.get("timelog_required_fields"))
    for name in ("issue_id", "comments"):
        if name in needed and not str(values[name] or "").strip():
            errors.append(FieldError(name.removesuffix("_id"), "blank"))
    if len(values["comments"] or "") > 1024:
        errors.append(FieldError("comments", "too_long", 1024))
    if hours is not None:
        changed = hours != old.get("hours")
        moved = day != old.get("spent_on") or uid != old.get("user_id")
        minutes = rounded_minutes(hours)
        if minutes < 0 or minutes == 0 and changed and settings.get("timelog_accept_0_hours") == "0":
            errors.append(FieldError("hours", "invalid"))
        limit = float(settings.get("timelog_max_hours_per_day", "999"))
        if not math.isfinite(limit):
            raise ValueError("Invalid daily limit")
        if (changed or moved) and limit > 0 and day and uid:
            total = db.execute("""
                SELECT coalesce(sum(hours),0) FROM time_entries
                WHERE user_id=? AND spent_on=? AND (? IS NULL OR id<>?)
            """, (uid, day, old.get("id"), old.get("id"))).fetchone()[0]
            if total + minutes / 60 > limit:
                errors.append(FieldError("base", "error_exceeds_maximum_hours_per_day", substitutions=(
                    ("max_hours", _format(limit, settings)), ("logged_hours", _format(total, settings)))))
    if day and day != old.get("spent_on") and uid and settings.get("timelog_accept_future_dates") == "0":
        if day > local_day(db, uid, now).isoformat():
            errors.append(FieldError("base", "error_spent_on_future_date"))
    if issue and issue["is_closed"] and settings.get("timelog_accept_closed_issues") == "0":
        errors.append(FieldError("base", "error_spent_on_closed_issue"))
