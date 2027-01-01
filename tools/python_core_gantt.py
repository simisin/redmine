# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated Gantt charts and personal display defaults."""

import re
import secrets
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from html import escape
from itertools import islice
from pathlib import Path
from urllib.parse import urlencode

import python_core_filter_arrays as arrays
import python_core_search_filters as search_filters
from python_core_queries import ISSUE_FILTER
from python_catalog import MAX_VALUES, WriteOperation
from python_core_field_forms import StaleField, revision
from python_core_gantt_export import schedule_label
from python_core_gantt_query import (DISPLAY, OPTIONS, RANGE_INPUTS, display_inputs, extract_ranges, saved_display,
                                     schedule_controls, with_ranges)
from python_core_gantt_schedule import project_dates, project_tree, version_schedules
from python_core_issue_bulk_form import page
from python_core_issue_columns import _cell, _extras, block_columns, choices
from python_core_issue_includes import _rows
from python_core_issue_list import SCRIPT as PICKER_SCRIPT, _column_picker, _parameters, _select, bulk_selection, filter_controls, list_query, record_controls, saved_links
from python_core_issue_menu import MENU_SCRIPT, MENU_STYLE
from python_core_issue_policy import CORE_FIELDS
from python_core_issues import (_marks, done_ratio, editor_snapshot, gantt_allowed, project_access, project_scope,
                                read_issues, schedule_allowed)
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_queries import saved_query
from python_core_query_writes import rights
from python_core_time_html import _hidden
from python_core_time_policy import local_day
from python_core_user_preferences import _sections, save_options
from python_core_user_writes import _preferences
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument, _render as render_document
from python_core_wiki_render import MAX_OUTPUT, _start
from python_core_writes import WriteResponse, check_form_request, decode_body, unique_fields
from python_gantt_geometry_shadow import NANOSECONDS_PER_DAY, _ruby_progress_nanoseconds, gantt_coordinates
from python_gantt_window_shadow import calendar_grid, gantt_window
from python_tracker_xml_route import _text
from python_trackers_route import _id
from python_versions_route import _date

GANTT_BASE = r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100}))?/issues/gantt"
GANTT_PATH = re.compile(GANTT_BASE + r"(?:\.(?P<format>html|pdf|png))?")
GANTT_SAVE = re.compile(GANTT_BASE + "/preferences")
SCRIPT = Path(__file__).with_suffix(".js")
STYLE = """
body{background:#f4f7fb;max-width:90rem;margin-block:1.5rem}
header,form,.legend{display:flex;flex-wrap:wrap;gap:.75rem;align-items:center}
header{justify-content:space-between}h1{font-size:1.7rem;margin:.4rem 0}
form,.chart{background:white;border:1px solid #d3dfeb;border-radius:.75rem}
form{padding:1rem;align-items:end;margin-top:.75rem}
.defaults{background:transparent;border:0;padding:0;align-items:center;color:#344e64;font-size:.875rem}
.defaults button{background:white;color:#135e58;border-color:#135e58}
label{display:grid;gap:.25rem;font-weight:600;min-width:0;font-size:.875rem}
label.search{flex:1 1 11rem}label.watch{display:flex;align-items:center;min-height:2.4rem}
button,input,select{border:1px solid #8299ae;border-radius:.4rem;font:inherit;padding:.45rem;
min-width:0;max-width:100%;box-sizing:border-box;color:inherit;background:white}
button{cursor:pointer;background:#135e58;color:white;font-weight:650;padding:.45rem 1.1rem}
details{flex-basis:100%;min-width:0}summary{cursor:pointer;color:#135e58;font-weight:600}
.section,.queries{width:100%;min-width:0;overflow-wrap:anywhere}
.section>summary,.queries>summary{padding:.4rem 0}
.section>div{display:flex;flex-wrap:wrap;align-items:end;gap:.75rem;padding:.5rem 0}
.section{border-bottom:1px solid #dae4ec;padding-bottom:.35rem}
.queries a{display:inline-block;margin:.25rem 1rem .25rem 0}
.query-info{margin:.5rem 0;overflow-wrap:anywhere}
.ranges{display:grid;gap:.6rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,19rem),1fr));margin-top:.6rem}
.ranges fieldset{min-width:0;border:1px solid #d3dfeb;border-radius:.4rem;display:grid;gap:.5rem;
grid-template-columns:repeat(2,minmax(0,1fr))}
nav{border:0;align-items:center;font-size:.92rem;font-weight:600}
nav strong{margin-inline-end:auto}.chart{overflow:auto;max-height:68vh;--label:clamp(10rem,30vw,22rem)}
:focus-visible{outline:3px solid #196aae;outline-offset:2px}
.canvas{position:relative;width:calc(var(--label) + var(--extras) + var(--span))}
#columns{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(16rem,100%),1fr));gap:.4rem 1rem;
padding:.6rem 0}#columns div,#columns label{display:flex;align-items:center;gap:.35rem}
#columns label{flex:1;cursor:pointer;overflow-wrap:anywhere}#columns button{background:#e8f0f7;color:#224f73;padding:.3rem .7rem}
th[data-column]{position:relative}
th[data-column]>div,td[data-column]{padding:.5rem .75rem;overflow-wrap:anywhere;font-size:.875rem}
td[data-column],th[data-column]{border-right:1px solid #cfdae5}
td[data-column] progress{max-width:100%;accent-color:#117265}
.resize{position:absolute;right:0;top:0;bottom:0;width:8px;cursor:ew-resize;touch-action:none}
.resize:hover,.resize:focus{background:#9fc2dc}
tr[id]{scroll-margin-top:6rem}
.batch{display:block;background:none;border:0;padding:0}
.batch footer{display:flex;align-items:center;gap:.6rem;flex-wrap:wrap;margin-bottom:.6rem}
.batch button:disabled{opacity:.6;cursor:default}
.batch input{vertical-align:middle;width:1rem;height:1rem}
.batch tr:has(input:checked) th{background:#dbf3ef}
.batch .open-menu{font-size:1.15rem;line-height:1;margin-inline-end:.5rem;vertical-align:middle;border-radius:.4rem;background:#e8f0f7}
.gantt-tip{position:fixed;z-index:5;pointer-events:none;width:min(21rem,calc(100vw - 1.5rem));
box-sizing:border-box;max-height:calc(100dvh - 1.5rem);overflow:hidden;padding:.75rem 1rem;border-radius:.6rem;
background:#12334b;color:white;font-size:.875rem;line-height:1.5;overflow-wrap:anywhere;box-shadow:0 4px 16px #17344f42}
.gantt-tip strong{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.gantt-tip span{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tree th[scope="row"]>div:not(:has(.expand)){padding-inline-start:2.35rem}
.expand{padding:.1rem;background:transparent;color:inherit;border:0;font-size:1.1rem;width:1.6rem}
.expand[aria-expanded="true"]{transform:rotate(90deg)}
.wide th:first-child{position:static}
.measure,.measure *{white-space:nowrap!important;overflow-wrap:normal!important}
.arrows{position:absolute;inset:0 0 0 auto;width:var(--span);height:100%;pointer-events:none;z-index:1}
.arrows path{fill:none;stroke-width:1.8;stroke-linejoin:round}
.arrows .progress{stroke:#982967;stroke-width:2.25}
.arrows .blocks{stroke:#c73545}.arrows .precedes{stroke:#1263b4}
table{border-collapse:separate;border-spacing:0;table-layout:fixed;width:100%}
th,td{padding:0;border:0;border-bottom:1px solid #dbe4ec;text-align:left}
th:first-child{background:white;position:sticky;left:0;z-index:2;box-shadow:1px 0 #cfdbe5}
th:first-child>div{padding:.5rem .75rem;font-size:.9rem}th small{display:block;font-weight:400}
thead{position:sticky;top:0;z-index:3}thead th,thead th:first-child{background:#e7f0f8}
.project th,.project td{background-color:#eef6f6;color:#11544c}
.version th,.version td{background-color:#f5f8fb;color:#344e64}
tr:target th,tr:hover th{background:#fff5d9}
.axis{position:relative;height:1.65rem;overflow:hidden;font-size:.76rem}
.axis span{position:absolute;text-align:center;border-right:1px solid #bdcddd;overflow:hidden;
white-space:nowrap;line-height:1.65rem;font-variant-numeric:tabular-nums}
.days,.weeks{font-size:.66rem;border-top:1px solid #cfdae5}.weekend{background:#d1dfe9}
td:last-child{position:relative;background-image:repeating-linear-gradient(to right,#dbe4ec 0 1px,transparent 1px var(--tick));
background-position-x:var(--week-start)}
.today td:last-child:after{content:"";position:absolute;left:var(--today);width:2px;inset-block:0;background:#943fa6}
.bar,.late,.done{position:absolute;display:block;border-radius:.2rem;height:.9rem;background:#8bb5db}
.bar{z-index:1;top:calc(50% - .45rem);overflow:hidden;box-shadow:inset 0 0 0 1px #527fa8}
.project .bar,.version .bar{border-radius:0;height:.6rem;top:calc(50% - .3rem);background:#506c86;box-shadow:none}
.project .bar{background:#564e91}
.late{background:#cf6925}.done{background:#117265}
.legend{font-size:.875rem;margin-top:.8rem}.legend span:before{display:inline-block;content:"";
border-radius:.2rem;background:var(--color);width:.85rem;height:.85rem;margin-right:.35rem;vertical-align:middle}
@media(max-width:42rem){body{padding:0 .65rem}label{flex:1 1 7rem}nav strong{flex-basis:100%}
.chart{--label:44vw}.resize{display:none}th:first-child>div{font-size:.8rem;padding:.45rem}nav{gap:.7rem}}
"""


def _preferences_state(db, uid):
    rows = db.execute("SELECT others FROM user_preferences WHERE user_id=? LIMIT 2", (uid,)).fetchall()
    if len(rows) > 1:
        return {}, None
    raw = rows[0][0] if rows else None
    prefs = dict(re.findall(r"^:gantt_(months|zoom): ([0-9]{1,2}) *$", raw, re.M)) if isinstance(raw, str) else {}
    try:
        sections = _sections(raw)
    except ValueError:
        return prefs, None
    for name in ("months", "zoom"):
        section = sections.get("gantt_" + name)
        if section and not re.fullmatch(r":gantt_" + name + r": [0-9]{1,2} *\n?", section):
            return prefs, None
    return prefs, (bool(rows), raw)


def _month_limit(db):
    rows = db.execute("SELECT value FROM settings WHERE name='gantt_months_limit' LIMIT 2").fetchall()
    if len(rows) > 1:
        raise ValueError("Ambiguous Gantt month limit")
    return min(24, max(1, int(rows[0][0]))) if rows else 24


def _window(prefs, maximum, options, today):
    for key, raw in options.items():
        if not re.fullmatch(r"[0-9]{1,4}", raw):
            raise InvalidProjectQuery
    year = int(options.get("year", 0))
    month = int(options.get("month", 1)) if year else today.month
    zoom = int(options.get("zoom", prefs.get("zoom", 2)))
    months = int(options.get("months", prefs.get("months", 6)))
    if year and not 1585 <= year <= 9997:
        raise InvalidProjectQuery
    values = dict(year=year or today.year, month=month if 1 <= month <= 12 else 1,
                  months=months if 1 <= months <= maximum else min(6, maximum),
                  zoom=zoom if 1 <= zoom <= 4 else 2)
    return values, maximum, gantt_window(**values)


@dataclass(frozen=True)
class ChartQuery:
    key: str | None
    filters: bytes
    ids: tuple[int, ...]
    params: dict
    options: dict
    display: dict
    ranges: dict

    def navigation(self):
        return self.params | self.ranges | self.display


def _issue_details(db, access, rows, ids, selected, settings, resolve, custom):
    if not ids:
        return {}, {}
    visible = set(ids)
    displayed = [row for row in rows if row["id"] in visible]
    # Column choices span multiple trackers. Check each issue before adding preview fields.
    trackers = {row["tracker_id"] for row in displayed}
    bits = dict(db.execute(f"SELECT id,coalesce(fields_bits,0) FROM trackers WHERE id IN ({_marks(trackers)})",
                           tuple(trackers)))
    people, extras = _extras(db, access, displayed, set(selected) | {"assigned_to"}, resolve, custom)
    result, details = {}, {}
    size = 0
    for row in displayed:
        disabled = {name.removesuffix("_id") for index, name in enumerate(CORE_FIELDS)
                    if bits.get(row["tracker_id"], -1) & (1 << index)}
        if "estimated_hours" in disabled:
            disabled.update(("total_estimated_hours", "estimated_remaining_hours"))
        fields = [("Project", row["project_name"])]
        if "assigned_to" not in disabled:
            fields.append(("Assignee", people.get(row["assigned_to_id"], {}).get("name")))
        if "priority" not in disabled:
            fields.append(("Priority", row["priority_name"]))
        details[row["id"]] = "".join(f"<span>{key} · {escape(_text(value, required=True))}</span>"
                                     for key, value in fields if value)
        size += len(details[row["id"]].encode())
        if size > MAX_OUTPUT:
            raise ValueError("Excessive Gantt preview output")
        cells = []
        for key in selected:
            if key in disabled or (key == "fixed_version" and row["version_project"] not in access.trackers):
                value = ""
            else:
                value = _cell(key, row, settings, people, extras[row["id"]], None)
            cell = f'<td data-column="{key}">{value}</td>'
            size += len(cell.encode())
            if size > MAX_OUTPUT:
                raise ValueError("Excessive Gantt column output")
            cells.append(cell)
        result[row["id"]] = "".join(cells)
    return result, details


def _controls(db, access, pid, base, chart, values, maximum, window, state, saved, *,
              trackers, picker, query, queries_enabled, query_writes, session):
    def link(target, label, rel=""):
        if not 1585 <= target["year"] <= 9997:
            return ""
        query = escape(urlencode(navigation | target, doseq=True))
        return f'<a {rel}href="{base}/gantt?{query}">{label}</a>'

    params = chart.params
    navigation = chart.navigation()
    suffix = "?" + escape(urlencode(params, doseq=True)) if params else ""
    list_label = "Issue list without schedule filters" if chart.ranges else "Issue list"
    parts = [f'<a href="{base}{suffix}">{list_label}</a>']
    if values["year"] > 1900 and schedule_allowed(db, access, pid, "calendar"):
        selection = {key: value for key, value in params.items() if key != "c[]"}
        selection.update(chart.ranges, year=values["year"], month=values["month"])
        parts.append(f'<a href="{base}/calendar?{escape(urlencode(selection, doseq=True))}">Calendar</a>')
    save_action = None
    if queries_enabled and query_writes:
        if query:
            scope = query["project_id"]
            if rights(db, access, scope, query)[0] and gantt_allowed(db, access, scope):
                parts.append(f'<a href="/queries/{query["id"]}/edit?gantt=1">Edit query</a>')
        elif (session or "f[]" not in params) and not bulk_selection(params) and rights(db, access, pid)[0]:
            save_action = f"/projects/{pid}/queries/new" if pid else "/queries/new"
    parts.append("</header>")
    if queries_enabled:
        parts.append(saved_links(db, access, pid, base + "/gantt", css=' class="queries"'))
    if query and query["description"]:
        parts.append(f'<p class="query-info">{escape(_text(query["description"]))}</p>')
    opened = "" if query else " open"
    parts.append(f'<form method="get" action="{base}/gantt">'
                 f'<details class="section" id="filters"{opened}><summary>Filters</summary><div>')
    if query:
        qid = query["id"]
        parts.append(f'<input type="hidden" name="query_id" value="{qid}">Saved query #{qid}')
    else:
        if bulk_selection(params):
            parts.append(f'<input type="hidden" name="issue_id" value="{escape(params["issue_id"])}">Selected issues')
        parts.append(filter_controls(db, params, trackers))
        parts.append(record_controls(db, access, pid, params))
        parts.append(schedule_controls(chart.ranges))
    parts.append('</div></details><details class="section" id="options"><summary>Options</summary><div>')
    parts.append(picker)
    parts.append('</div></details>')
    parts.append(f'<label>Year<input name="year" type="number" min="1585" max="9997" required '
                 f'value="{values["year"]}"></label>')
    for name, label, count in (("month", "Start month", 12), ("months", "Months", maximum), ("zoom", "Zoom", 4)):
        parts.append(_select(name, label, {str(i): str(i) for i in range(1, count + 1)}, str(values[name])))
    parts.append(f'<button type="submit">Apply</button><a href="{base}/gantt">Reset</a>')
    if save_action:
        parts.append(f'<button type="submit" name="gantt" value="1" formaction="{save_action}">Save query</button>')
    for fmt in ("pdf", "png"):
        parts.append(f'<button type="submit" formaction="{base}/gantt.{fmt}">{fmt.upper()}</button>')
    parts.append("</form>")
    if state is not None:
        view = urlencode(navigation | values, doseq=True)
        token = revision(None, "gantt", access.uid, pid, state, view)
        period = "1 month" if values["months"] == 1 else f'{values["months"]} months'
        label = "Saved defaults" if saved else "Displayed"
        action = f"{base}/gantt/preferences"
        csrf = _hidden("authenticity_token", session.form_token(f"{action}:{token}")) if session else ""
        parts.append(f'<form class="defaults" method="post" action="{action}">'
                     + csrf + _hidden("revision", token) + _hidden("view", view)
                     + f'<span>{label} · {period} at zoom {values["zoom"]}</span>'
                     '<button type="submit">Save as defaults</button></form>')
    parts.append(f'<nav aria-label="Timeline"><strong>{window["date_from"]} – {window["date_to"]}</strong>')
    parts.append(link(window["previous"], "Previous", 'rel="prev" '))
    current = navigation | dict(months=values["months"], zoom=values["zoom"])
    parts.append(f'<a href="{base}/gantt?{escape(urlencode(current, doseq=True))}">Today</a>')
    parts.append(link(window["next"], "Next", 'rel="next" '))
    for delta, label in ((-1, "Zoom out"), (1, "Zoom in")):
        zoom = values["zoom"] + delta
        if 1 <= zoom <= 4:
            parts.append(link(dict(values, zoom=zoom), label))
    return "".join(parts) + "</nav>"


def _header(window, values, today, scale, selected):
    first, last = (date.fromisoformat(window[key]) for key in ("date_from", "date_to"))
    grid = calendar_grid(first=first, last=last, today=today, months=values["months"], scale=scale)
    width = ((last - first).days + 1) * scale
    marker = "" if grid["today"] is None else f'class="today" style="--today:{grid["today"]}px"'
    columns = '<col style="width:160px">' * len(selected)
    headers = "".join(f'<th scope="col" data-column="{name}"><div>{escape(label)}</div></th>'
                      for name, label in selected.items())
    parts = [f'<div role="region" aria-label="Gantt" tabindex="0" class="chart" '
             f'style="--week-start:{-first.weekday() * scale}px;--tick:{scale * 7}px;--span:{width}px;'
             f'--extras:{len(selected) * 160}px"><div class="canvas"><table {marker}>'
             f'<colgroup><col style="width:var(--label)">{columns}<col></colgroup>'
             '<thead><tr><th scope="col" data-column="subjects"><div>Issue and progress</div></th>'
             f'{headers}<th scope="col">']
    for kind in ("months", "weeks", "days"):
        if not grid[kind]:
            continue
        parts.append(f'<div class="axis {kind}">')
        for left, size, *data in grid[kind]:
            css = ""
            if kind == "months":
                label = f"{data[0]}-{data[1]:02}"
            elif kind == "weeks":
                label = data[0] or ""
            else:
                label, size = (size if scale >= 16 else "MTWTFSS"[data[0] - 1]), scale - 1
                if data[0] > 5:
                    css = 'class="weekend" '
            parts.append(f'<span {css}style="left:{left}px;width:{size}px">{label}</span>')
        parts.append("</div>")
    return "".join(parts) + "</th></tr></thead><tbody>"


def _tree(rows):
    """Order visible families without following hidden parents or recursing on database depth."""
    ids = {r["id"] for r in rows}
    children = defaultdict(list)
    for row in sorted(rows, key=lambda r: (r["start_date"] or "", r["id"])):
        parent = row["parent_id"]
        children[parent if parent in ids else None].append(row)
    stack = [(row, 0) for row in reversed(children[None])]
    seen = 0
    while stack:
        row, depth = stack.pop()
        yield row, depth
        seen += 1
        stack.extend((child, depth + 1) for child in reversed(children[row["id"]]))
    if seen != len(rows):
        raise ValueError("Cyclic Gantt hierarchy")


def _lines(db, access, rows, limit):
    projects = defaultdict(list)
    for row in rows:
        projects[row["project_id"]].append(row)
    for project, level in project_tree(db, access, projects, limit):
        yield "project", project, level, None
        versions = defaultdict(list)
        for row in projects[project["id"]]:
            version = ()
            if row["version_project"] in access.trackers:
                due = _date(row["effective_date"])
                version = (due is None, due, row["fixed_version_name"], _id(row["fixed_version_id"]))
            versions[version].append(row)
        for version, issues in sorted(versions.items()):
            if version:
                yield "version", issues[0], level, version[1]
            for row, depth in _tree(issues):
                yield "issue", row, level + depth, (version[1] if version else None)


def _dependencies(db, ids):
    result = defaultdict(list)
    if ids:
        for source, target, kind in _rows(db, f"""
            SELECT issue_from_id,issue_to_id,relation_type FROM issue_relations
            WHERE issue_from_id IN ({_marks(ids)}) AND issue_to_id IN ({_marks(ids)})
            AND relation_type IN ('blocks','precedes') ORDER BY id
        """, (*ids, *ids), MAX_VALUES):
            result[source].append(f'<a data-relation="{kind}" href="#issue-{_id(target)}">{kind} #{target}</a>')
    return result


def _progress_point(item, kind, start, end, ratio, coords, window):
    closed = item["is_closed"] if kind == "issue" else item["version_status"] != "open"
    if closed or not start or not end or start > end:
        return "today"
    first, last = (date.fromisoformat(window[key]) for key in ("date_from", "date_to"))
    begin = date.fromisoformat(start)
    elapsed = _ruby_progress_nanoseconds((date.fromisoformat(end) - begin).days + 1, ratio)
    if ratio and elapsed > (last - begin).days * NANOSECONDS_PER_DAY:
        return "right"
    if elapsed < (first - begin).days * NANOSECONDS_PER_DAY:
        return "left"
    return "done" if "bar_progress_end" in coords else "start"


def _display_lines(db, access, rows, limit, settings, window, today, scale, *, interactive):
    selected = list(islice(_lines(db, access, rows, limit), limit))
    projects = project_dates(db, access, {r["id"] for k, r, *_ in selected if k == "project"})
    versions = version_schedules(db, access, {r["fixed_version_id"] for k, r, *_ in selected if k == "version"},
                                 settings)
    lines = []
    for kind, item, depth, due in selected:
        extra = {}
        if kind == "project":
            label = item["name"]
            start, end = projects.get(item["id"], (None, None))
            ratio = None
        elif kind == "version":
            label = item["fixed_version_name"]
            start, ratio = versions[item["fixed_version_id"]]
            end = due
        else:
            label = item["subject"]
            start = _date(item["start_date"])
            end = _date(item["due_date"]) or due
            ratio = done_ratio(item, settings)
            if type(ratio) is not int or not 0 <= ratio <= 100:
                raise ValueError("Invalid issue progress")
            extra = dict(id=_id(item["id"]), status=_text(item["status_name"], required=True))
        coords = {}
        if start and end and start <= end:
            coords = gantt_coordinates(date_from=window["date_from"], date_to=window["date_to"],
                                       start_date=start, end_date=end, progress=ratio, today=today.isoformat(),
                                       zoom=scale, version=kind == "version")
        if interactive:
            # Retain full hierarchy depth even when visual indentation is capped.
            level = depth + int(kind != "project")
            if kind == "issue" and item["version_project"] in access.trackers:
                level += 1
            extra["level"] = level
            if kind != "project" and window["date_from"] <= today.isoformat() <= window["date_to"]:
                extra["point"] = _progress_point(item, kind, start, end, ratio, coords, window)
        if kind == "version":
            ratio = int(ratio + .5)
        lines.append(dict(kind=kind, label=_text(label, required=True), depth=min(depth, 5),
                          start=start, end=end, ratio=ratio, coords=coords, **extra))
    return lines


def _bar(coords, kind):
    if not coords:
        return ""
    left = coords["bar_start"]
    width = coords["bar_end"] - left
    css = "bar" if kind == "issue" else "bar summary"
    parts = [f'<span class="{css}" style="left:{left}px;width:{width}px">']
    for name, key in (("late", "bar_late_end"), ("done", "bar_progress_end")):
        if key in coords:
            parts.append(f'<span class="{name}" style="left:0;width:{coords[key] - left}px"></span>')
    return "".join(parts) + "</span>"


def _render(db, access, pid, rows, settings, resolve, metadata, group, sizes, *,
            chart, fmt, preferences_enabled, queries_enabled, query_writes, actions_enabled, session):
    today = local_day(db, access.uid, datetime.now(UTC))
    prefs, state = _preferences_state(db, access.uid)
    values, maximum, window = _window(prefs, _month_limit(db), chart.options, today)
    scale = 2 ** values["zoom"]
    base = f"/projects/{pid}/issues" if pid else "/issues"
    title = "Gantt"
    stem = "gantt"
    if pid:
        name, identifier = db.execute("SELECT name,identifier FROM projects WHERE id=?", (pid,)).fetchone()
        title += " · " + _text(name, required=True)
        stem = _text(identifier, required=True) + "-gantt"
    lines = _display_lines(db, access, rows, metadata["limit"], settings, window, today, scale,
                           interactive=fmt not in ("pdf", "png"))
    ids = [line["id"] for line in lines if line["kind"] == "issue"]
    if fmt in ("pdf", "png"):
        if "c[]" in chart.params:
            choices(db, access, pid, chart.params)
        return stem, dict(fmt=fmt, title=title, lines=lines, count=len(ids), total=metadata["total_count"],
                          start=window["date_from"], end=window["date_to"], today=today.isoformat(),
                          months=values["months"], scale=scale)
    trackers, available, selected, custom = choices(db, access, pid, chart.params)
    for name in ("subject", "tracker", *block_columns(custom)):
        available.pop(name, None)
        selected.pop(name, None)
    query = None
    if "query_id" in chart.params:
        # read_issues already checked scope and visibility in this snapshot.
        query = db.execute("SELECT id,name,description,options,project_id,user_id,visibility FROM queries WHERE id=?",
                           (chart.params["query_id"],)).fetchone()
        title = _text(query["name"], required=True)
    flags = saved_display(query["options"] if query else None) | chart.display
    picker = "".join(_select(key, label, {"0": "Hide", "1": "Show"}, flags[key]) for key, label in DISPLAY.items())
    picker += _column_picker(available, selected)
    if flags["draw_selected_columns"] == "0":
        selected = {}
    cells, details = _issue_details(db, access, rows, ids, selected, settings, resolve, custom)
    saved = all(str(values[key]) == prefs.get(key) for key in ("months", "zoom"))
    menus = ids and actions_enabled and (not session or bool(session.issue_actions))
    parts = [_start(title, STYLE + (MENU_STYLE if menus else "")), session.workspace_nav() if session else "",
             f'<header><h1>{escape(title)}</h1>',
             _controls(db, access, pid, base, chart, values, maximum, window,
                       state if preferences_enabled else None, saved, trackers=trackers, picker=picker,
                       query=query, queries_enabled=queries_enabled, query_writes=query_writes, session=session)]
    policy = FORM_POLICY
    links = _dependencies(db, ids)
    points = any("point" in line for line in lines)
    if len(ids) < metadata["total_count"]:
        parts.append(f'<p>Showing {len(ids)} of {metadata["total_count"]} issues. Narrow the filters to see more.</p>')
    if lines:
        tips = []
        if menus:
            parts.append('<form class="batch" method="get" action="/issues/context_menu">'
                         f'<footer><button data-action="menu" name="back_url" value="{base}/gantt">Actions</button>'
                         '<output aria-live="polite">Select up to 100 issues</output></footer>')
        parts.append(_header(window, values, today, scale, selected))
        blank = f'<td colspan="{len(selected)}"></td>' if selected else ""
        for line in lines:
            kind, label, due = line["kind"], escape(line["label"]), line["end"]
            bar = _bar(line["coords"], kind)
            if "point" in line:
                bar += f'<span data-progress="{line["point"]}"></span>'
            level = line["level"]
            indent = min(level, 5) * 6
            if kind != "issue":
                detail = escape(schedule_label(line))
                parts.append(f'<tr class="{kind}"><th scope="row" data-level="{level}"><div style="margin-left:{indent}%">'
                             f'{label}<small>{detail}</small></div></th>{blank}<td aria-hidden="true">{bar}</td></tr>')
                continue
            iid, start, ratio = line["id"], line["start"], line["ratio"]
            status = escape(line["status"])
            relations = " · ".join(links.get(iid, ()))
            summary = f'{status} · {ratio}%'
            dates = f'{start or "No start"} – {due or "No due date"}'
            actions = ""
            if menus:
                actions = (f'<input type="checkbox" name="ids[]" value="{iid}" aria-label="Select issue #{iid}" '
                           f'data-actions="menu"><a class="open-menu" aria-label="Actions for issue #{iid}" '
                           f'href="/issues/context_menu?ids%5B%5D={iid}&amp;back_url={base}/gantt">⋯</a>')
            tips.append(f'<div class="gantt-tip" role="tooltip" id="tip-{iid}" hidden><strong>#{iid} {label}</strong>'
                        f'<span>{summary}</span><span>{dates}</span>{details[iid]}</div>')
            parts.append(f'<tr id="issue-{iid}"><th scope="row" data-level="{level}"><div style="margin-left:{indent}%">'
                         f'<a aria-describedby="tip-{iid}" href="/issues/{iid}">#{iid} {label}</a>'
                         f'<small>{summary}</small><small>{dates}</small>'
                         f'{actions}{relations}</div></th>{cells.get(iid, "")}'
                         f'<td aria-hidden="true">{bar}</td></tr>')
        parts.append('</tbody></table>')
        if links or points:
            parts.append('<svg class="arrows" aria-hidden="true"></svg>')
        nonce = secrets.token_urlsafe(24)
        scripts = [PICKER_SCRIPT, SCRIPT]
        if menus:
            scripts.append(MENU_SCRIPT)
            policy += b"; connect-src 'self'"
        for script in scripts:
            parts.append(f'<script nonce="{nonce}">{script.read_text(encoding="utf-8")}</script>')
        policy += f"; script-src 'nonce-{nonce}'".encode()
        parts.append('</div></div>')
        if menus:
            parts.append('</form>')
        parts.extend(tips)
        parts.append('<div class="legend">')
        for color, label in (("#117265", "Completed"), ("#cf6925", "Late"), ("#8bb5db", "Remaining"),
                             ("#943fa6", "Today")):
            parts.append(f'<span style="--color:{color}">{label}</span>')
        if points:
            parts.append('<span class="progress-key" style="--color:#982967"'
                         + (' hidden' if flags["draw_progress_line"] == "0" else '') + '>Progress line</span>')
        if links:
            parts.append('<span style="--color:#c73545">Blocks</span><span style="--color:#1263b4">Precedes</span>')
        parts.append("</div>")
    elif not rows and not metadata["total_count"]:
        parts.append("<p>No matching issues.</p>")
    content = ("".join(parts) + "</main></body></html>").encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive Gantt output")
    return WikiDocument(content, "html", None, policy)


def _chart_query(route, query, queries_enabled, *, browser=False, search=False):
    extra = (*OPTIONS, *RANGE_INPUTS, *DISPLAY)
    params = _parameters(query, dynamic=ISSUE_FILTER, extra=extra + ("author_id",) if browser else extra, search=search,
                         array_options={"project_id", *extra})
    ranges = extract_ranges(params)
    display = display_inputs(params)
    for name in display:
        del params[name]
    if params.keys() & {"page", "limit", "per_page", "sort"}:
        raise InvalidProjectQuery
    if "query_id" in params and not queries_enabled:
        raise ProjectUnavailable
    if "set_filter" in params and params.pop("set_filter") != "1":
        raise InvalidProjectQuery
    options = {name: params.pop(name) for name in OPTIONS if name in params}
    key, filters, ids = list_query(route, params)
    return ChartQuery(key, with_ranges(filters, ranges), tuple(ids), params, options, display, ranges)


def read_gantt(path, route, query, nometa, origin, thumbnails, language, *, credential, queries_enabled,
               preferences_enabled=False, query_writes=False, actions_enabled=True, session=None):
    chart = _chart_query(route, query, queries_enabled, browser=session is not None, search=session and session.search)
    fmt = route["format"]
    result = read_issues(path, {"id": None, "key": chart.key}, chart.filters, False, origin, thumbnails, language,
                         credential=credential, issue_ids=chart.ids, gantt=True, session=session,
                         search=search_filters.filters(chart.params), explicit=arrays.conditions(chart.params),
                         render_list=partial(_render, chart=chart, fmt=fmt, preferences_enabled=preferences_enabled,
                                             queries_enabled=queries_enabled, query_writes=query_writes,
                                             actions_enabled=actions_enabled, session=session))
    if fmt in ("pdf", "png"):
        # Release the authenticated SQLite snapshot before starting a rendering process.
        stem, document = result
        return WikiDocument(render_document({"gantt": document}), fmt, f"{stem}.{fmt}")
    return result


def save_gantt(path, route, method, credential, query, headers, body, *, host, queries_enabled, session=None):
    check_form_request(headers, host)
    form = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields,
                       max_form_fields=3 if session else 2)
    if session:
        token = form.get("revision", "")
        if not re.fullmatch("[0-9a-f]{64}", token):
            raise InvalidProjectQuery
        session.check_form_token(f"{route.string}:{token}", form.pop("authenticity_token", ""))
    if method != "POST" or query or form.keys() != {"revision", "view"} or not form["view"].isascii():
        raise InvalidProjectQuery
    chart = _chart_query(route, form["view"].encode(), queries_enabled, browser=session is not None,
                         search=session and session.search)
    if chart.key != route["key"] or chart.options.keys() != set(OPTIONS):
        raise InvalidProjectQuery
    with editor_snapshot(path, credential, session, WriteOperation.SAVE_PROJECT_PREFERENCES) as (db, caller):
        access = project_access(db, caller=caller)
        pid = project_scope(db, chart.key, access)
        if not gantt_allowed(db, access, pid):
            raise ProjectUnavailable
        if session and "query_id" in chart.params:
            saved_query(db, "IssueQuery", chart.params["query_id"], pid, caller, access.roles)
        _, state = _preferences_state(db, caller.uid)
        if state is None:
            raise ProjectUnavailable
        # Accept only a canonical displayed view. Never take a redirect target from the request.
        values, _, _ = _window({}, _month_limit(db), chart.options, local_day(db, caller.uid, datetime.now(UTC)))
        view = urlencode(chart.navigation() | values, doseq=True)
        if view != form["view"]:
            raise InvalidProjectQuery
        base = f"/projects/{pid}/issues" if pid else "/issues"
        location = f"{base}/gantt?{view}"
        try:
            revision(form["revision"], "gantt", caller.uid, pid, state, view)
        except StaleField:
            return page([_start("Preferences changed", STYLE), "<h1>Preferences changed</h1>",
                         "<p>Your defaults were not updated. Reload the chart and try again.</p>",
                         f'<a href="{escape(location)}">Reload Gantt chart</a>'], 409)
        policy = dict(db.execute("""SELECT name,value FROM settings WHERE name IN (
            'default_users_time_zone','default_users_hide_mail','default_users_auto_watch_on',
            'default_users_no_self_notified')"""))
        _preferences(db, caller.uid, {}, policy)
        save_options(db, caller.uid, {"gantt_months": chart.options["months"], "gantt_zoom": chart.options["zoom"]})
    return WriteResponse(302, location=location.encode())
