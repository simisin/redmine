# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated monthly issue and milestone calendars for the standalone core."""

import calendar
import re
import secrets
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from functools import partial
from html import escape
from urllib.parse import urlencode

import python_core_filter_arrays as arrays
import python_core_search_filters as search_filters
from python_core_queries import ISSUE_FILTER
from python_catalog import MAX_ROWS
from python_core_custom_fields import _list_values
from python_core_gantt_query import RANGE_INPUTS, extract_ranges, schedule_controls, with_ranges
from python_core_issue_columns import _tracker_choices
from python_core_issue_list import _parameters, _select, bulk_selection, filter_controls, list_query, record_controls, saved_links
from python_core_issue_menu import MENU_SCRIPT, MENU_STYLE
from python_core_issue_policy import CORE_FIELDS
from python_core_issues import BASE, LINKS, _marks, gantt_allowed, read_issues, schedule_allowed
from python_core_locale import anonymous_locale, caller_language, label
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_query_writes import rights
from python_core_time_policy import local_day
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start
from python_tracker_xml_route import _text
from python_trackers_route import _id
from python_versions_route import _date

CALENDAR_PATH = re.compile(r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100}))?/issues/calendar(?:\.(?P<format>html))?")
DAY = timedelta(days=1)
STYLE = """
body{max-width:92rem;background:#f4f7fa;margin-block:1.5rem;color:#19334c}
header,.filters,.filters>details>div,.batch footer{display:flex;flex-wrap:wrap;gap:.75rem;align-items:center}
header{justify-content:space-between}h1{font-size:1.7rem;margin:.25rem 0}
nav{align-items:center;border:0}nav strong{margin-right:auto;font-size:1.3rem}
.filters,.queries{background:white;border:1px solid #cfdeea;border-radius:.75rem;padding:.85rem;margin:.75rem 0}
.filters,.filters>details>div{align-items:end}.filters>details>div{padding-top:.6rem}
.filters>details>div>label:not(.watch){flex:1 1 8rem}
.filters details{flex-basis:100%;min-width:0}.queries a{display:inline-block;margin:.4rem 1rem 0 0}
summary{color:#11645f;font-weight:650;cursor:pointer}
label{display:grid;gap:.2rem;font-size:.875rem;font-weight:600;min-width:0}
.search{flex:1 1 12rem}.watch{display:flex;gap:.5rem;align-items:center;padding:.4rem}
button,input,select{border:1px solid #8299ae;background:white;color:inherit;padding:.45rem;border-radius:.4rem;
font:inherit;max-width:100%;box-sizing:border-box;min-width:0}
button{cursor:pointer;background:#135e58;color:white;border:0;font-weight:650;padding:.55rem .9rem}
button:disabled{cursor:default;opacity:.6}
:focus-visible{outline:3px solid #1870bd;outline-offset:2px}
.ranges{display:grid;gap:.6rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,19rem),1fr));margin-top:.6rem}
.ranges fieldset{min-width:0;border:1px solid #d3dfeb;border-radius:.5rem;display:grid;gap:.5rem;
grid-template-columns:repeat(2,minmax(0,1fr))}
.batch footer{margin:0 0 .8rem;font-size:.9rem}
.month{table-layout:fixed;width:100%;background:white;border-collapse:collapse;font-variant-numeric:tabular-nums}
.month th,.month td{border:1px solid #d1dfe9;padding:.35rem;vertical-align:top}
.month th{background:#e7eff6;color:#375774;font-size:.85rem;padding-block:.55rem}
.month th:first-child{width:3.5rem;white-space:nowrap}.month td{height:6.25rem}
.month .nwday{background:#f6f8fa}.month .other-month{background:#eaf0f4;color:#536a7d}
.month .today{box-shadow:inset 0 0 0 2px #087269;background:#effbf9}
.month time{display:block;font-weight:650;font-size:.9rem;padding:.15rem .25rem}
.today time{color:#096059}.mobile-date{display:none}
.event,.milestone{display:block;border-radius:.4rem;padding:.4rem;margin-top:.3rem;
background:#e4effc;border-left:4px solid #377abe;font-size:.85rem;line-height:1.35;color:#123450}
.ending{background:#fff0df;border-color:#b56210}.starting.ending{background:#ddf4ed;border-color:#107e6b}
.milestone{background:#f0e9fa;border-color:#7954a2}
.event a,.milestone a{color:inherit;font-weight:650}
.event small,.milestone small{display:block;font-weight:650;margin-bottom:.2rem}
.event summary{font-size:.79rem;padding:.25rem 0}.event details{font-size:.81rem}
.event:has(input:checked){outline:2px solid #235c79}
.event input{vertical-align:middle;width:1rem;height:1rem}
.event .open-menu{border-radius:.35rem;background:#ffffffad;vertical-align:middle;font-size:1rem}
.event .repeat{font-size:.8rem;display:inline-block;cursor:pointer}
.event .closed{text-decoration:line-through}
@media(max-width:62rem){
body{padding:0 .65rem}.month,.month tbody,.month tr,.month th,.month td{display:block}
.month thead{display:none}.month th:first-child{width:auto;text-align:start;padding-inline:.65rem}
.month th:before{content:"Week "}.month td{height:auto;padding:.45rem}
.month tr:not(:has(.event,.milestone,.today)),.month td:not(:has(.event,.milestone)):not(.today){display:none}
.mobile-date{display:inline}.filters label{flex:1 1 7rem}nav{gap:.7rem}
nav strong{flex-basis:100%}.event,.milestone{font-size:.95rem}
}
"""


def _month(db, access, settings, language, options):
    today = local_day(db, access.uid, datetime.now(UTC))
    year = int(options.get("year", 0))
    month = int(options.get("month", 0)) if year > 1900 else 0
    if year > 9998:
        raise InvalidProjectQuery
    current = date(year if year > 1900 else today.year, month if 1 <= month <= 12 else today.month, 1)
    rows = db.execute("SELECT name,value FROM settings WHERE name IN ('start_of_week','non_working_week_days') LIMIT 3").fetchall()
    policy = dict(rows)
    if len(rows) != len(policy):
        raise ValueError("Ambiguous calendar settings")
    first = policy.get("start_of_week")
    if first not in ("1", "6", "7"):
        locale = anonymous_locale(caller_language(db, access.uid, settings), language)
        first = label(locale, "general_first_day_of_week")
    days = list(calendar.Calendar((int(first) - 1) % 7).itermonthdates(current.year, current.month))
    raw = policy.get("non_working_week_days")
    off = {int(day) for day in _list_values(raw)} if raw is not None else {6, 7}
    if not off.issubset(range(1, 8)):
        raise ValueError("Invalid weekday")
    if len(off) == 7:
        off.clear()
    return current, today, days, off


def _project(row, pid):
    return "" if row["project_id"] == pid else escape(_text(row["project_name"], required=True)) + " · "


def _issue(row, pid, people, start, due, day, repeated, base):
    iid = _id(row["id"])
    kind, text = ("starting ending", "Starts and ends") if start == due else (
        ("ending", "Due") if day == due else ("starting", "Starts"))
    subject = escape(_text(row["subject"], required=True))
    tracker = escape(_text(row["tracker_name"], required=True))
    status = escape(_text(row["status_name"], required=True))
    details = [f'{start or "No start"} – {due or "No due date"}']
    for field, caption, value in (("assigned_to_id", "Assignee", people.get(row["assigned_to_id"], {}).get("name")),
                                  ("priority_id", "Priority", row["priority_name"])):
        if value and not (row["disabled"] & (1 << CORE_FIELDS.index(field))):
            details.append(f"{caption} · {escape(_text(value, required=True))}")
    closed = ' class="closed"' if row["is_closed"] else ""
    content = (f'<article class="event {kind}" data-issue="{iid}"><small>{_project(row, pid)}{text}</small>'
               f'<a{closed} href="/issues/{iid}">{tracker} #{iid}</a> {subject}'
               f'<details><summary>{status}</summary>{"<br>".join(details)}</details>')
    if base is None:
        return content + "</article>"
    # One successful control per issue, including when JavaScript is disabled.
    if repeated:
        checkbox = f'<label class="repeat" for="select-{iid}">Select #{iid}</label>'
    else:
        checkbox = (f'<input type="checkbox" id="select-{iid}" name="ids[]" value="{iid}" '
                    f'aria-label="Select issue #{iid}" data-actions="menu">')
    return (f'{content}{checkbox} <a class="open-menu" aria-label="Actions for issue #{iid}" '
            f'href="/issues/context_menu?ids%5B%5D={iid}&amp;back_url={base}/calendar">⋯</a></article>')


def _events(db, access, pid, settings, clauses, args, days, language, roadmap_enabled, menu_base, scope, owners):
    first, last = days[0].isoformat(), days[-1].isoformat()
    events = defaultdict(list)
    size = 0

    def add(bucket, day, item):
        nonlocal size
        size += len(item.encode())
        if size > MAX_OUTPUT:
            raise ValueError("Excessive calendar output")
        bucket[day].append(item)

    # Rails lists due issues first, then versions, then the remaining starts.
    starts = defaultdict(list)
    resolve = access.resolve_names(db, settings, language)
    sql = """SELECT i.id, i.project_id, p.name AS project_name, tr.name AS tracker_name,
                    i.start_date, i.due_date, i.subject, i.assigned_to_id, s.name AS status_name,
                    s.is_closed, pr.name AS priority_name, coalesce(tr.fields_bits,0) AS disabled"""
    cursor = db.execute(sql + BASE + LINKS + " WHERE " + " AND ".join(clauses) +
                        " AND (i.start_date BETWEEN ? AND ? OR i.due_date BETWEEN ? AND ?) ORDER BY i.id DESC",
                        (*args, first, last, first, last))
    count = 0
    while rows := cursor.fetchmany(MAX_ROWS):
        people = resolve({_id(row["assigned_to_id"]) for row in rows if row["assigned_to_id"]})
        for row in rows:
            start, due = _date(row["start_date"]), _date(row["due_date"])
            dates = sorted({day for day in (start, due) if day and first <= day <= last})
            for index, day in enumerate(dates):
                item = _issue(row, pid, people, start, due, day, index > 0, menu_base)
                add(events if day == due else starts, day, item)
            count += 1

    scope = [f"p.id IN ({_marks(access.trackers)})", *scope]
    owners = [*access.trackers, *owners]
    versions = db.execute("SELECT v.id,v.name,v.project_id,v.effective_date,p.name AS project_name "
                          "FROM versions v JOIN projects p ON p.id=v.project_id WHERE " + " AND ".join(scope) +
                          " AND v.effective_date BETWEEN ? AND ? ORDER BY v.id", (*owners, first, last))
    for row in versions:
        name = escape(_text(row["name"], required=True))
        if roadmap_enabled:
            name = f'<a href="/versions/{_id(row["id"])}">{name}</a>'
        add(events, _date(row["effective_date"]), f'<div class="milestone" data-version="{_id(row["id"])}">'
            f'<small>{_project(row, pid)}Version</small>{name}</div>')
    for day, items in starts.items():
        events[day].extend(items)
    return events, count


def _grid(current, today, days, off, events):
    parts = ['<table class="month" data-calendar aria-label="Issue calendar"><thead><tr><th scope="col">Week</th>']
    for day in days[:7]:
        parts.append(f'<th scope="col">{calendar.day_name[day.weekday()]}</th>')
    parts.append("</tr></thead><tbody>")
    for offset in range(0, len(days), 7):
        week = days[offset:offset + 7]
        number = next(day.isocalendar().week for day in week if day.isoweekday() == 4)
        parts.append(f'<tr><th scope="row">{number}</th>')
        for day in week:
            classes = ["this-month" if day.month == current.month else "other-month"]
            if day == today:
                classes.append("today")
            if day.isoweekday() in off:
                classes.append("nwday")
            stamp = day.isoformat()
            month = calendar.month_abbr[day.month]
            weekday = calendar.day_abbr[day.weekday()]
            aria = ' aria-current="date"' if day == today else ""
            parts.append(f'<td class="{" ".join(classes)}"><time datetime="{stamp}"{aria}>'
                         f'{day.day}<span class="mobile-date"> {month} · {weekday}</span></time>')
            parts.extend(events.get(stamp, ()))
            parts.append("</td>")
        parts.append("</tr>")
    return "".join(parts) + "</tbody></table>"


def _controls(db, access, pid, base, current, params, ranges, query, queries_enabled, query_writes, session):
    target = base + "/calendar"
    selection = params | ranges
    window = {"year": current.year, "month": current.month}
    suffix = "?" + escape(urlencode(params, doseq=True)) if params else ""
    caption = "Issue list without schedule filters" if ranges else "Issue list"
    parts = [f'<a href="{base}{suffix}">{caption}</a>']
    if current.year <= 9997 and gantt_allowed(db, access, pid):
        parts.append(f'<a href="{base}/gantt?{escape(urlencode(selection | window, doseq=True))}">Gantt</a>')
    save = ""
    if queries_enabled and query_writes:
        if query:
            scope = query["project_id"]
            if rights(db, access, scope, query)[0] and schedule_allowed(db, access, scope, "calendar"):
                parts.append(f'<a href="/queries/{query["id"]}/edit?calendar=1">Edit query</a>')
        elif (session or "f[]" not in params) and not bulk_selection(params) and rights(db, access, pid)[0]:
            new = f"/projects/{pid}/queries/new" if pid else "/queries/new"
            save = f'<button type="submit" name="calendar" value="1" formaction="{new}">Save query</button>'
    parts.append("</header>")
    if queries_enabled:
        parts.append(saved_links(db, access, pid, target, suffix="&amp;" + escape(urlencode(window)),
                                 css=' class="queries"'))
    if query and query["description"]:
        parts.append(f'<p>{escape(_text(query["description"]))}</p>')
    opened = " open" if not query and (params or ranges) else ""
    parts.append(f'<form class="filters" method="get" action="{target}">'
                 f'<details{opened}><summary>Filters</summary><div>')
    if query:
        parts.append(f'<input type="hidden" name="query_id" value="{query["id"]}">Saved query #{query["id"]}')
    else:
        if bulk_selection(params):
            parts.append(f'<input type="hidden" name="issue_id" value="{escape(params["issue_id"])}">Selected issues')
        trackers, _, _ = _tracker_choices(db, access, pid)
        parts.append(filter_controls(db, params, trackers))
        parts.append(record_controls(db, access, pid, params))
        parts.append(schedule_controls(ranges))
    parts.append("</div></details>")
    parts.append(_select("month", "Month", {str(m): calendar.month_name[m] for m in range(1, 13)}, str(current.month)))
    parts.append(f'<label>Year<input type="number" name="year" min="1901" max="9998" required value="{current.year}"></label>'
                 f'<button type="submit">Apply</button><a href="{target}">Reset</a>{save}</form>')
    parts.append(f'<nav aria-label="Month"><strong>{calendar.month_name[current.month]} {current.year}</strong>')
    for heading, month in (("Previous", current - DAY), ("Today", None), ("Next", current + 31 * DAY)):
        if month and not 1901 <= month.year <= 9998:
            continue
        view = dict(selection, year=month.year, month=month.month) if month else selection
        suffix = "?" + escape(urlencode(view, doseq=True)) if view else ""
        parts.append(f'<a href="{target}{suffix}">{heading}</a>')
    return "".join(parts) + "</nav>"


def _render(db, access, pid, settings, clauses, args, language, scope, owners, *, params, ranges, options,
            queries_enabled, query_writes, roadmap_enabled, actions_enabled, session):
    current, today, days, off = _month(db, access, settings, language, options)
    base = f"/projects/{pid}/issues" if pid else "/issues"
    actions = actions_enabled and (not session or bool(session.issue_actions))
    events, count = _events(db, access, pid, settings, clauses, args, days, language, roadmap_enabled,
                            base if actions else None, scope, owners)
    menus = count and actions
    title = "Calendar"
    query = None
    if "query_id" in params:
        # The issue reader has checked visibility and scope in this transaction.
        query = db.execute("SELECT id,name,description,project_id,user_id,visibility FROM queries WHERE id=?",
                           (params["query_id"],)).fetchone()
        title = _text(query["name"], required=True)
    elif pid:
        name = db.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()[0]
        title += " · " + _text(name, required=True)
    parts = [_start(title, STYLE + (MENU_STYLE if menus else "")), session.workspace_nav() if session else "",
             f'<header><h1>{escape(title)}</h1>',
             _controls(db, access, pid, base, current, params, ranges, query, queries_enabled, query_writes, session)]
    policy = FORM_POLICY
    if not events:
        parts.append("<p>No issues or milestones in these weeks.</p>")
    if menus:
        parts.append('<form class="batch" action="/issues/context_menu" method="get">'
                     f'<footer><button data-action="menu" name="back_url" value="{base}/calendar">Actions</button>'
                     '<output aria-live="polite">Select up to 100 issues</output></footer>')
    parts.append(_grid(current, today, days, off, events))
    if menus:
        nonce = secrets.token_urlsafe(24)
        parts.append(f'</form><script nonce="{nonce}">{MENU_SCRIPT.read_text(encoding="utf-8")}</script>')
        policy += f"; connect-src 'self'; script-src 'nonce-{nonce}'".encode()
    content = ("".join(parts) + "</main></body></html>").encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive calendar output")
    return WikiDocument(content, "html", None, policy)


def read_calendar(path, route, query, nometa, origin, thumbnails, language, *, credential, queries_enabled,
                  query_writes=False, roadmap_enabled=False, actions_enabled=True, session=None):
    extra = ("year", "month", "calendar", *RANGE_INPUTS)
    params = _parameters(query, dynamic=ISSUE_FILTER, extra=extra + ("author_id",) if session else extra, search=session and session.search,
                         array_options={"project_id", *extra})
    if params.pop("calendar", "1") != "1" or params.pop("set_filter", "1") != "1":
        raise InvalidProjectQuery
    if params.keys() & {"page", "limit", "per_page", "sort", "c[]"}:
        raise InvalidProjectQuery
    if "query_id" in params and not queries_enabled:
        raise ProjectUnavailable
    options = {key: params.pop(key) for key in ("year", "month") if key in params}
    if any(not re.fullmatch("[0-9]{1,4}", value) for value in options.values()):
        raise InvalidProjectQuery
    ranges = extract_ranges(params)
    key, filters, ids = list_query(route, params)
    render = partial(_render, params=params, ranges=ranges, options=options, queries_enabled=queries_enabled,
                     query_writes=query_writes, roadmap_enabled=roadmap_enabled,
                     actions_enabled=actions_enabled, session=session)
    return read_issues(path, {"id": None, "key": key}, with_ranges(filters, ranges), False, origin, thumbnails,
                       language, credential=credential, issue_ids=ids, render_calendar=render, session=session,
                       search=search_filters.filters(params), explicit=arrays.conditions(params))
