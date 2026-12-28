# SPDX-License-Identifier: GPL-2.0-or-later
"""Snapshot selection for the Redmine recent_pages Wiki macro."""

import calendar
import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

from python_catalog import MAX_ROWS
from python_core_auth import _utc
from python_core_projects import permissions_for, project_roles, project_visibility
from python_core_wiki import WIKI_TITLE
from python_core_wiki_links import MAX_PROJECTS, wiki_base
from python_core_wiki_names import macro_options, reference_macros
from python_tracker_xml_route import _text
from python_trackers_route import _id

OPTIONS = {"days", "limit", "time", "project", "include_subprojects"}
MAX_RECENT_ROWS = 4096


def _number(value, default):
    if not value or not value.strip():
        return default
    digits = re.match(r"\s*([+-]?[0-9]+)", value)
    return int(digits[1]) if digits else 0


def _distance(start, end):
    """English Action View distance_of_time_in_words with half-up rounding."""
    start, end = sorted((start, end))
    minutes = (end - start + timedelta(seconds=30)) // timedelta(minutes=1)
    if minutes == 0:
        return "less than a minute"
    if minutes < 45:
        return f"{minutes} minute" + ("s" if minutes != 1 else "")
    if minutes < 1440:
        hours = (minutes + 30) // 60
        return f"about {hours} hour" + ("s" if hours != 1 else "")
    if minutes < 2520:
        return "1 day"
    if minutes < 43200:
        return f"{(minutes + 720) // 1440} days"
    if minutes < 86400:
        return "about 1 month" if minutes < 64800 else "about 2 months"
    if minutes < 525600:
        return f"{(minutes + 21600) // 43200} months"
    leaps = calendar.leapdays(start.year + (start.month >= 3), end.year + (end.month >= 3))
    years, remainder = divmod(minutes - 1440 * leaps, 525600)
    if remainder < 131400:
        prefix = "about"
    elif remainder < 394200:
        prefix = "over"
    else:
        prefix = "almost"
        years += 1
    return f"{prefix} {years} year" + ("s" if years != 1 else "")


def _projects(db, caller, current, identifier, descendants):
    # The macro accepts a project identifier only. A numeric identifier is not a database ID.
    selector = "root.identifier=?" if identifier else "root.id=?"
    relation = "p.lft>=root.lft AND p.rgt<=root.rgt" if descendants else "p.id=root.id"
    visible, params = project_visibility("p", caller, "view_wiki_pages")
    rows = db.execute(f"""
        SELECT p.id, p.identifier FROM projects root JOIN projects p ON {relation}
        WHERE {selector} AND p.status IN (1,5) AND {visible}
          AND EXISTS (SELECT 1 FROM enabled_modules m WHERE m.project_id=p.id AND m.name='wiki')
        LIMIT ?
    """, (identifier or current, *params, MAX_ROWS + 1)).fetchall()
    ids = [_id(row["id"]) for row in rows]
    if len(ids) > MAX_ROWS or len(set(ids)) != len(ids):
        raise ValueError("Excessive or ambiguous Wiki project scope")
    if not ids:
        return {}
    roles = project_roles(db, ids, caller)
    return {row["id"]: wiki_base(row) for row in rows
            if caller.admin or "view_wiki_pages" in permissions_for(roles[row["id"]])}


def _pages(db, projects, current, now, queries):
    window = max(span for span, _, _ in queries)
    limit = max(count for _, count, _ in queries)
    oldest = now.date().toordinal() - window.days
    if not limit or oldest > date.max.toordinal():
        return []
    lower = date.fromordinal(max(oldest, 1)).isoformat()
    marks = ",".join("?" for _ in projects)
    # Compare UTC seconds and fractions separately. Rails can omit a zero fraction,
    # while Python stores six digits. SQLite datetime alone rounds subsecond values.
    order = ("c.updated_on DESC" if hasattr(db, "engine") else
             "datetime(substr(c.updated_on, 1, 19)) DESC, CAST(substr(c.updated_on, 20) AS REAL) DESC")
    rows = db.execute(f"""
        SELECT w.project_id, p.id, p.title, c.updated_on
        FROM wikis w JOIN wiki_pages p ON p.wiki_id=w.id JOIN wiki_contents c ON c.page_id=p.id
        WHERE w.project_id IN ({marks}) AND c.updated_on >= ?
        ORDER BY {order}, p.id DESC LIMIT ?
    """, (*projects, lower, limit)).fetchall()
    seen = set()
    pages = []
    for row in rows:
        updated = _utc(row["updated_on"])
        if now - updated > window:
            break
        pid = _id(row["project_id"])
        title = _text(row["title"], required=True)
        if row["id"] in seen or not re.fullmatch(WIKI_TITLE, title):
            raise ValueError("Invalid recent Wiki page")
        seen.add(row["id"])
        pages.append((now - updated, dict(title=title, base=projects[pid], local=pid == current,
                                          age=_distance(updated, now))))
    return pages


def resolve_recent(db, caller, project, texts):
    """Share one clock and one ordered query per project selection across the document."""
    requests = defaultdict(dict)
    for text in texts:
        for call in reference_macros(text):
            if call["name"].lower() != "recent_pages":
                continue
            raw = call["args"] or ""
            _, options = macro_options(raw, OPTIONS)
            scope = options.get("project", ""), options.get("include_subprojects") == "true"
            days = _number(options.get("days"), 7)
            limit = _number(options.get("limit"), -1)
            span = date.max.toordinal()
            window = timedelta(days=max(-span, min(days, span)))
            count = min(limit, MAX_ROWS + 1) if limit >= 0 else MAX_ROWS + 1
            requests[scope][raw] = window, count, options.get("time") == "true"
            if len(requests) > MAX_PROJECTS or len(requests[scope]) > MAX_ROWS:
                raise ValueError("Too many recent Wiki page queries")

    now = datetime.now(UTC)
    current = _id(project["id"])
    remaining = MAX_RECENT_ROWS
    results = {}
    for scope, queries in requests.items():
        projects = _projects(db, caller, current, *scope)
        if not projects:
            continue
        pages = _pages(db, projects, current, now, queries.values())
        for raw, (window, count, show_time) in queries.items():
            selected = [page for delta, page in pages[:count] if delta <= window]
            if len(selected) > MAX_ROWS:
                # A code sample may refer to a large list without actually rendering it.
                results[raw] = {"overflow": True}
                continue
            remaining -= len(selected)
            if remaining < 0:
                raise ValueError("Excessive recent Wiki page metadata")
            results[raw] = dict(pages=selected, time=show_time)
    return results
