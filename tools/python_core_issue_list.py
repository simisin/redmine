# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated global and project issue lists for the standalone core."""

import json
import re
import secrets
from functools import partial
from html import escape
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

import python_core_filter_arrays as arrays
import python_core_issue_atom as atom
import python_core_issue_export as export
import python_core_issue_totals as totals
import python_core_search_filters as search_filters
from python_core_issue_columns import LABELS, PRIVATE_COLUMN, TIME_COLUMNS, choices, table
from python_core_issue_deletion import selected_ids
from python_core_issue_form import destination_choices
from python_core_issue_includes import _rows
from python_core_issue_links import HISTORY, history_expression
from python_core_issue_menu import MENU_SCRIPT, MENU_STYLE
from python_core_issue_order import GROUPS, SORTS, custom_keys, valid_issue_order
from python_core_issues import export_limit, gantt_allowed, read_issues, schedule_allowed
from python_core_projects import InvalidProjectQuery
from python_core_queries import ISSUE_DATES, ISSUE_FILTER, issue_numbers, query_page
import python_core_time_filters as record_filters
from python_core_query_writes import rights
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument, _render as render_fragments
from python_core_wiki_render import MAX_OUTPUT, _start
from python_tracker_xml_route import _text
from python_trackers_route import _id

ISSUE_LIST_PATH = re.compile(
    r"(?:(?P<changes>/issues/changes)(?=\.atom\Z)|(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100}))?/issues)"
    r"(?:\.(?P<format>html|csv|pdf|atom))?"
)
SCRIPT = Path(__file__).with_suffix(".js")
FILTERS = {*ISSUE_DATES, "q", "status_id", "assigned_to_id", "watcher_id", "tracker_id", "priority_id"}
REPORT_FILTERS = {"subproject_id": "Subprojects"}
LIST_OPTIONS = {"page", "limit", "per_page", "sort", "group_by", "without_default"}
LIST_EXTRA = ("without_default", "author_id", "group_by", *REPORT_FILTERS)
SORT = {"id:desc": "Newest first", "id": "Oldest first", "updated_on:desc": "Recently updated",
        "priority:desc": "Highest priority", "subject": "Subject A–Z", "status": "Status",
        "due_date": "Due date", "done_ratio:desc": "Most complete",
        "parent": "Parent task", "parent:desc": "Parent task · newest first"}
COLUMN_NAMES = LABELS | PRIVATE_COLUMN | TIME_COLUMNS | {"id": "ID"}
for key in SORTS:
    for suffix, caption in (("", "ascending"), (":desc", "descending")):
        SORT.setdefault(key + suffix, f"{COLUMN_NAMES[key]} · {caption}")


def order_options(available, custom):
    sorts = {key: title for key, title in SORT.items() if key.split(":")[0] in available or key in ("id", "id:desc")}
    groups = {"": "No grouping", **{key: COLUMN_NAMES[key] for key in sorted(GROUPS) if key in available}}
    for key in custom_keys(custom):
        sorts[key] = f"{available[key]} · ascending"
        sorts[key + ":desc"] = f"{available[key]} · descending"
    groups.update({key: available[key] for key in custom_keys(custom, grouping=True)})
    return sorts, groups


STYLE = """
body{max-width:74rem;background:#f5f8fb;margin-block:1.5rem}
header,nav,form{display:flex;flex-wrap:wrap;align-items:center;gap:.75rem}
header,nav{justify-content:space-between;border:0}h1{margin:.3rem 0;font-size:1.8rem}
header>a,button{background:#135e58;color:white;text-decoration:none;border:0;cursor:pointer;font-weight:650}
form,.results,details{background:white;border:1px solid #d6e0ea;border-radius:.75rem}
form{padding:1rem;align-items:end;margin:.75rem 0}details{padding:.6rem 1rem}summary{cursor:pointer}
details a{display:inline-block;margin:.5rem 1.5rem 0 0}
label{display:grid;min-width:0;font-size:.875rem;font-weight:600;gap:.25rem}
.search{flex:1 1 11rem}label.watch{display:flex;align-items:center;min-height:2.5rem}
input,select,button,header>a{font:inherit;box-sizing:border-box;border-radius:.45rem;padding:.5rem .75rem}
input,select{background:white;color:inherit;border:1px solid #8299ae;min-width:0;max-width:100%}
button,header>a{font-weight:650}button:hover,header>a:hover{background:#104946}
:focus-visible{outline:3px solid #216ba6;outline-offset:3px}
.issue-group th{background:#e0f2ef;color:#104946;font-size:1rem;overflow-wrap:anywhere}
.watchers{margin:0;padding-left:1.1rem}.issue-block>td{background:#f7fbfe;overflow-wrap:anywhere}
.issue-block .wiki{max-width:65rem;overflow:auto}.issue-block .wiki>:last-child{margin-bottom:0}
.files{overflow-wrap:anywhere}.results{overflow:auto}table{width:100%;font-size:.9rem}
td,th{text-align:left;border:0;padding:.85rem .75rem;border-bottom:1px solid #dde6ee;min-width:5rem}
thead{background:#e8f0f7;color:#365066}tbody tr:hover{background:#f7fbfe}
[data-column=subject]{min-width:15rem}td[data-column$="_on"],td[data-column$="_date"]{white-space:nowrap}
.subject{font-weight:650}.state,.private{display:inline-block;border-radius:1rem;background:#dcf3ed;
color:#135e58;padding:.08rem .6rem}.closed .state{background:#e9edf3;color:#42566e}
.private{background:#fff1d9;color:#713b15;font-size:.8rem}
progress{width:5rem;accent-color:#12675c}nav{font-size:.875rem}nav a{font-weight:650}
.picker{min-width:0}.picker[open]{flex-basis:100%}.picker summary{font-weight:600;color:#155e9c}
.total-options{display:flex;flex-wrap:wrap;gap:.5rem 1rem;padding:.6rem 0}
.total-options label{display:flex;align-items:center;gap:.35rem;overflow-wrap:anywhere}
.total-options input[type=checkbox]{flex:none;width:1rem;height:1rem}
.issue-totals{padding:.75rem 1rem;border-left:4px solid #135e58;background:#e8f5f1;overflow-wrap:anywhere}
#columns{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(16rem,100%),1fr));gap:.4rem 1rem;
padding:.6rem 0}#columns div,#columns label{display:flex;align-items:center;gap:.35rem}
#columns label{flex:1;cursor:pointer}#columns button{background:#e8f0f7;color:#224f73;padding:.3rem .7rem}
.downloads{display:flex;flex-wrap:wrap;align-items:center;gap:.5rem;flex-basis:100%;border-top:1px solid #dde6ee;padding-top:.75rem}
.downloads button{background:#e8f0f7;color:#224f73}
.batch{display:block;padding:.6rem}.batch .results{border:0}.batch input{margin-right:.6rem;vertical-align:middle}
.batch [data-action=delete]{background:#a32a23;color:white}.batch footer{display:flex;align-items:center;gap:1rem;flex-wrap:wrap;padding:.6rem}
output{font-size:.875rem;color:#435c72}
@media(max-width:46rem){label{flex:1 1 8rem}.search{flex-basis:100%}
.results{background:none;border:0}table,tbody,tr{display:block}thead{position:absolute;
width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
tbody tr{background:white;border:1px solid #d6e0ea;border-radius:.75rem;margin-bottom:.75rem;padding:.75rem}
tbody th{padding:.25rem 0;display:flex;gap:.5rem}td,td[data-column]{border:0;padding:.25rem 0;
min-width:0;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.6fr);gap:.5rem}
td::before{content:attr(data-label);color:#435c72}td:empty{display:none}td .state{justify-self:start}
.issue-block>td{display:block;background:none}.issue-block>td::before{display:none}
.issue-block{margin-top:-.75rem;border-top:0;border-radius:0 0 .75rem .75rem}}
"""


def _select(name, label, choices, selected):
    options = "".join(
        f'<option value="{escape(value)}"{" selected" if value == selected else ""}>{escape(title)}</option>'
        for value, title in choices.items()
    )
    return f'<label>{label}<select name="{name}">{options}</select></label>'


def _column_picker(available, selected, *, include_id=True):
    hidden = '<input type="hidden" name="c[]" value="id">' if include_id else ""
    parts = [f'<details class="picker"><summary>Columns</summary>{hidden}'
             '<div id="columns">']
    for name, label in (selected | available).items():
        checked = " checked" if name in selected else ""
        parts.append(f'<div><label><input type="checkbox" name="c[]" value="{name}"{checked}>'
                     f'{escape(label)}</label></div>')
    parts.append('</div><output aria-live="polite"></output></details>')
    return "".join(parts)


def _history_select(name, label, choices, selected):
    try:
        change = history_expression(name, selected)
    except ValueError as error:
        raise InvalidProjectQuery from error
    if not change and selected not in choices:
        raise InvalidProjectQuery
    options = dict(choices)
    for op, caption in HISTORY.items():
        for value, title in choices.items():
            if value.isdigit() or value == "me":
                options[op + value] = f"{caption} · {title}"
    if change and selected not in options:
        # Preserve combinations and IDs of records that are no longer selectable.
        op, values = change
        names = [choices.get(value, "#" + value) for value in values]
        options[selected] = HISTORY[op] + " · " + ", ".join(names)
    return _select(name, label, options, selected)


def bulk_selection(params):
    # Plain IDs come from the selection menu. Explicit comparisons are editable filters.
    return params.get("issue_id", "")[:1].isdigit()


def filter_controls(db, params, trackers, *, editor=False):
    if "f[]" in params:
        return arrays.controls(params)
    parts = []
    statuses = {"open": "Open", "*": "Any status", "closed": "Closed"}
    for row in _rows(db, "SELECT id,name FROM issue_statuses ORDER BY position,id", ()):
        statuses[str(_id(row["id"]))] = _text(row["name"], required=True)
    status = params.get("status_id", "open")
    label, maximum = "Subject", 128
    if "search_field" in params:
        label, maximum = "Search terms", 256
        if not editor:
            scopes = search_filters.LOCAL if params["project_scope"] in search_filters.LOCAL else search_filters.GLOBAL
            parts.append(_select("project_scope", "Scope", scopes, params["project_scope"]))
        parts.append(_select("search_field", "Search in", search_filters.TARGETS, params["search_field"]))
        parts.append(_select("match_words", "Match", search_filters.WORDS, params["match_words"]))
    parts.append(f'<label class="search">{label}<input type="search" name="q" maxlength="{maximum}" '
                 f'value="{escape(params.get("q", ""))}"></label>')
    parts.append(_history_select("status_id", "Status", statuses, status))
    priorities = _rows(db, "SELECT id,name FROM enumerations WHERE type='IssuePriority' ORDER BY position,id", ())
    priority_names = {str(_id(r["id"])): _text(r["name"], required=True) for r in priorities}
    for name, label, values in (("tracker_id", "Tracker", trackers), ("priority_id", "Priority", priority_names)):
        value = params.get(name, "")
        parts.append(_history_select(name, label, {"": "Any", **values}, value))
    assignees = {"": "Anyone", "me": "Me", "!*": "Unassigned", "*": "Assigned"}
    assigned = params.get("assigned_to_id", "")
    if assigned[:1].isdigit():
        assignees[assigned] = f"#{assigned.split('|')[0]} and groups" if "|" in assigned else f"#{assigned}"
    parts.append(_history_select("assigned_to_id", "Assignee", assignees, assigned))
    if params.get("author_id", "").isdigit():
        author = params["author_id"]
        parts.append(_select("author_id", "Author", {"": "Anyone", author: f"#{author}"}, author))
    elif "author_id" in params:
        parts.append('<label class="watch"><input type="checkbox" name="author_id" value="me" checked>Reported by me</label>')
    checked = " checked" if "watcher_id" in params else ""
    parts.append(f'<label class="watch"><input type="checkbox" name="watcher_id" value="me"{checked}>Watching</label>')
    if editor or not bulk_selection(params):
        parts.append(f'<label>Issue ID<input name="issue_id" maxlength="1900" '
                     f'placeholder="=1,2 or &gt;=10" value="{escape(params.get("issue_id", ""))}"></label>')
    opened = " open" if any(params.get(key) for key in ISSUE_DATES) else ""
    parts.append(f"<details{opened}><summary>Issue dates</summary>")
    for key, caption in ISSUE_DATES.items():
        parts.append(f'<label>{caption}<input name="{key}" maxlength="64" '
                     f'value="{escape(params.get(key, ""))}"></label>')
    parts.append("<p>Use YYYY-MM-DD, &gt;=YYYY-MM-DD or t for today. Use w for this week, lw for last week, "
                 "l2w for the previous two weeks or nw for next week on start and due dates. Under Updated, "
                 "* finds issues changed since creation and !* finds unchanged issues.</p></details>")
    return "".join(parts)


def record_controls(db, access, pid, params):
    if "f[]" in params:
        return ""
    fields = record_filters.available(db, access, pid, params, issue=True)
    return record_filters.controls(fields, params)


def _controls(db, access, pid, base, params, limit, group, page_sizes, trackers, available, selected, custom, save_action, total, total_picker):
    parts = [f'<form method="get" action="{base}">']
    if bulk_selection(params):
        parts.append(f'<input type="hidden" name="issue_id" value="{escape(params["issue_id"])}">'
                     f'<span>Selected issues · <a href="{base}">Show all</a></span>')
    sorts, groups = order_options(available, custom)
    if "query_id" in params:
        identifier = escape(params["query_id"])
        parts.append(f'<input type="hidden" name="query_id" value="{identifier}"><span>Saved query #{identifier}</span>')
        sorts = {"": "Saved order", **sorts}
    else:
        parts.append(filter_controls(db, params, trackers))
        parts.append(record_controls(db, access, pid, params))
        for field, label in REPORT_FILTERS.items():
            if field in params:
                value = params[field]
                parts.append(_select(field, label, {"": "Any", "!*": "Excluded"}, value))
        if group and group not in groups:
            raise InvalidProjectQuery
        parts.append(_select("group_by", "Group by", groups, group))
    sizes = {str(n): str(n) for n in sorted({*page_sizes, limit})}
    sort = params.get("sort", "" if "query_id" in params else "id:desc")
    if sort not in sorts:
        sorts = {sort: sort, **sorts}
    parts.append(_select("sort", "Sort within groups" if group else "Sort by", sorts, sort))
    parts.append(_select("per_page", "Per page", sizes, str(limit)))
    parts.append(_column_picker(available, selected))
    parts.append(total_picker)
    parts.append('<button type="submit">Apply</button>')
    if save_action:
        parts.append(f'<button type="submit" formaction="{save_action}">Save query</button>')
    parts.append(f'<a href="{base}?without_default=1">Reset</a>')
    maximum = export_limit(db)
    if maximum is not None:
        parts.append('<div class="downloads" role="group" aria-label="Download issues">Export results')
        for fmt in ("csv", "pdf"):
            parts.append(f'<button type="submit" formaction="{base}.{fmt}">{fmt.upper()}</button>')
        if total > maximum:
            parts.append(f'<span>Only the first {maximum} of {total} issues will be exported.</span>')
        parts.append("</div>")
    parts.append("</form>")
    return "".join(parts)


def _navigation(base, params, total_count, offset, limit):
    page = offset // limit + 1
    interval = f"{offset + 1}–{min(offset + limit, total_count)}" if offset < total_count else "0"
    unit = "issue" if total_count == 1 else "issues"
    links = [f'<nav aria-label="Issue pages"><span>{interval} of {total_count} {unit}</span>']
    for rel, label, number in (("prev", "Previous", page - 1), ("next", "Next", page + 1)):
        if number > 0 and (rel == "prev" or offset + limit < total_count):
            query = escape(urlencode(dict(params, page=number), doseq=True))
            links.append(f'<a rel="{rel}" href="{base}?{query}">{label}</a>')
    return "".join(links) + "</nav>"


def saved_links(db, access, pid, target, *, suffix="", css=""):
    items, _ = query_page(db, {"limit": "100"}, {pid} if pid else set(), True, access.caller)
    if not items:
        return ""
    links = "".join(f'<a href="{target}?query_id={item["id"]}{suffix}">{escape(item["name"])}</a>' for item in items)
    return f'<details{css}><summary>Saved queries</summary>{links}</details>'


def _render(db, access, pid, rows, settings, resolve, metadata, group, page_sizes, *,
            selection, params, creation_enabled, queries_enabled, query_writes, bulk_enabled, delete_enabled,
            thumbnails, actions_enabled, session, language):
    base = f"/projects/{pid}/issues" if pid else "/issues"
    title = "Issues"
    if pid:
        name = db.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()[0]
        title = _text(name, required=True) + " · Issues"
    menus = actions_enabled and (not session or bool(session.issue_actions))
    parts = [_start(title, STYLE + MENU_STYLE if menus else STYLE)]
    if session:
        parts.append(session.workspace_nav())
    if pid:
        parts.append('<a href="/issues">All projects</a>')
    parts.append(f'<header><h1>{escape(title)}</h1>')
    if pid:
        parts.append(f'<a href="{base}/report">Reports</a>')
    report_filters = bool(REPORT_FILTERS.keys() & params.keys()) or any(
        params.get(field, "")[:1].isdigit() for field in ("author_id", "assigned_to_id")
    )
    for changes, caption in ((False, "Issues Atom"), (True, "Changes Atom")):
        url = atom.feed_path(pid, params, changes)
        parts.append(f'<a href="{escape(url)}" type="application/atom+xml">{caption}</a>')
    if pid and (not session or session.agile):
        parts.append(f'<a href="{base}/board">Kanban</a><a href="{base}/backlog">Backlog</a>')
    schedules = session.schedules if session else "author_id" not in params
    if schedules and not report_filters and ("query_id" not in params or queries_enabled):
        filters = {k: v for k, v in params.items() if ISSUE_FILTER.fullmatch(k)
                   or k in FILTERS | search_filters.FIELDS | {"query_id", "issue_id", "author_id"}}
        filters.update({k: params[k] for k in arrays.array_keys(params)})
        if schedule_allowed(db, access, pid, "calendar"):
            suffix = "?" + escape(urlencode(filters, doseq=True)) if filters else ""
            parts.append(f'<a href="{base}/calendar{suffix}">Calendar</a>')
        if gantt_allowed(db, access, pid):
            if "c[]" in params:
                filters.update({"c[]": params["c[]"], "draw_selected_columns": "1"})
            suffix = "?" + escape(urlencode(filters, doseq=True)) if filters else ""
            parts.append(f'<a href="{base}/gantt{suffix}">Gantt</a>')
    projects = {}
    if creation_enabled:
        projects, _, creation_access = destination_choices(db, access.caller)
        if projects and (not pid or pid in projects):
            parts.append(f'<a href="{base}/new">New issue</a>')
            if (not session or "issues" in session.imports) and any(
                    creation_access.permits(p, "import_issues") for p in ([pid] if pid else projects)):
                suffix = f"?project_id={pid}" if pid else ""
                parts.append(f'<a href="/issues/imports/new{suffix}">Import CSV</a>')
    save_action = None
    if queries_enabled and query_writes and not report_filters and (session or "f[]" not in params):
        if "query_id" in params:
            row = db.execute("SELECT project_id,user_id,visibility FROM queries WHERE id=?",
                             (params["query_id"],)).fetchone()
            if rights(db, access, row["project_id"], row)[0]:
                parts.append(f'<a href="/queries/{params["query_id"]}/edit">Edit query</a>')
        elif (not bulk_selection(params) and rights(db, access, pid)[0]
              and (session or "author_id" not in params and params.get("sort", "id") in SORT)):
            save_action = f"/projects/{pid}/queries/new" if pid else "/queries/new"
    parts.append("</header>")
    if queries_enabled:
        parts.append(saved_links(db, access, pid, base))
    trackers, available, selected, custom = choices(db, access, pid, params)
    total_picker, total_fields = totals.picker(db, params, available, custom)
    parts.append(_controls(db, access, pid, base, params, metadata["limit"], group, page_sizes, trackers, available,
                           selected, custom, save_action, metadata["total_count"], total_picker))
    parts.append(totals.summary(db, access, total_fields, custom, *selection))
    parts.append(_navigation(base, params, **metadata))
    blocks = {}
    if rows:
        parts.extend(table(db, access, rows, settings, resolve, selected, custom, base=base, blocks=blocks, group=group,
                           bulk_enabled=bulk_enabled, copy_enabled=bool(projects), delete_enabled=delete_enabled,
                           thumbnails=thumbnails, menus=menus, time_links=bool(session and session.time_mode != "off")))
    else:
        parts.append("<p>No issues on this page.</p>")
    nonce = secrets.token_urlsafe(24)
    parts.append(f'<script nonce="{nonce}">{SCRIPT.read_text(encoding="utf-8")}</script>')
    if menus:
        parts.append(f'<script nonce="{nonce}">{MENU_SCRIPT.read_text(encoding="utf-8")}</script>')
    parts.append("</main></body></html>")
    payload = None
    if blocks:
        # Detail forms also import the list controls during startup.
        from python_core_issue_view import issue_markup
        # Do not share project Wiki pages or attachment names between issues.
        payload = issue_markup(db, access.caller, pid, blocks, [], language, wiki_enabled=False,
                               wiki_downloads=False, thumbnails=None)
    policy = FORM_POLICY + f"; connect-src 'self'; script-src 'nonce-{nonce}'".encode()
    return parts, payload, policy, access.uid, pid, metadata["limit"]


def _parameters(query, *, form=False, fmt=None, extra=(), search=False, dynamic=None, array_options=None, issue_totals=False):
    if len(query) > (32768 if form else 8192):
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl(query.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=600 if form else 300, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    pairs, requested = totals.parameters(pairs) if issue_totals else (pairs, {})
    if array_options is not None and any(k in ("f[]", "fields[]") for k, _ in pairs):
        options = array_options.copy()
        if fmt in ("csv", "pdf"):
            options.add("query_name")
        if fmt == "csv":
            options.update(("encoding", "field_separator"))
        selection = arrays.browser_parameters(query, pairs, options, editor=form)
        if not search or ("set_filter", "1") not in pairs:
            return selection | requested
        try:
            pairs = search_filters.normalize(pairs)
        except InvalidProjectQuery:
            # A validated list need not have the SearchHelper shape.
            return selection | requested
    allowed = FILTERS | {"sort", "page", "per_page", "limit", "project_id", "query_id", "issue_id", "set_filter"}
    if fmt in ("csv", "pdf"):
        allowed.add("query_name")
    if fmt == "csv":
        allowed.update(("encoding", "field_separator"))
    repeated = {"c[]"}
    if form:
        allowed = FILTERS | {"sort", "group_by", "default_columns", "query[name]", "query[description]",
                             "query[visibility]", "revision", "_method", "keep_definition"}
        repeated.add("query[role_ids][]")
        if "project_values[]" in extra:
            repeated.add("project_values[]")
    allowed.update(extra)
    if search:
        allowed.update(search_filters.FIELDS)
    params = requested
    for name, value in pairs:
        if name in repeated:
            if name == "project_values[]" and not value:
                raise InvalidProjectQuery
            if value:
                columns = params.setdefault(name, [])
                if value in columns:
                    raise InvalidProjectQuery
                columns.append(value)
        elif name not in params and (name in allowed or dynamic and dynamic.fullmatch(name)):
            params[name] = value
        else:
            raise InvalidProjectQuery
    return params


def read_issue_list(path, route, query, nometa, origin, thumbnails, language, *,
                    credential, creation_enabled, queries_enabled, query_writes=False, bulk_enabled=False,
                    delete_enabled=False, downloads=False, actions_enabled=True, session=None, navigation=None):
    fmt = route["format"]
    params = _parameters(query, fmt=fmt, extra=LIST_EXTRA, dynamic=ISSUE_FILTER, issue_totals=fmt != "atom",
                         search=session and session.search, array_options=LIST_OPTIONS | {"project_id"})
    record_filters.strip_empty(params, issue=True)
    for name in (*REPORT_FILTERS, *ISSUE_DATES, "issue_id", "author_id"):
        if params.get(name) == "":
            del params[name]
    bypass = params.pop("without_default", None)
    reset = params.pop("set_filter", None)
    if bypass not in (None, "1") or reset not in (None, "1"):
        raise InvalidProjectQuery
    selection = FILTERS | search_filters.FIELDS | REPORT_FILTERS.keys() | {"f[]", "query_id", "issue_id", "author_id"}
    selection |= record_filters.names(params, issue=True)
    explicit = params.keys() & selection
    csv_options = export.options(params) if fmt == "csv" else None
    title = params.pop("query_name", "").strip()
    if len(title) > 255 or any(not char.isprintable() for char in title):
        raise InvalidProjectQuery
    key, query_bytes, issue_ids = list_query(route, params, dashboard=True, profiles=session and session.user_directory)
    defaults = None if explicit or bypass or reset else params
    if defaults is None and not params.keys() & selection:
        params["without_default"] = "1"
    if fmt == "atom":
        prepare = partial(atom.collection, origin, key, params, bool(route["changes"]), language)
        payload = read_issues(path, {"id": None, "key": key}, query_bytes, True, origin, thumbnails,
                              language, credential=credential, session=session, issue_ids=issue_ids,
                              default_list=defaults, search=search_filters.filters(params),
                              explicit=arrays.conditions(params), render_feed=prepare)
        return atom.document(*payload)
    if fmt in ("csv", "pdf"):
        table = read_issues(path, {"id": None, "key": key}, query_bytes, False, origin, thumbnails,
                            language, credential=credential, session=session, exporting=True, issue_ids=issue_ids,
                            default_list=defaults, search=search_filters.filters(params), explicit=arrays.conditions(params),
                            render_list=partial(export.snapshot, params=params, title=title))
        return export.document(table, fmt, csv_options)
    # Preserve only user-supplied filters in links, never a saved query's expanded predicates.
    render = partial(_render, params=params, creation_enabled=creation_enabled, queries_enabled=queries_enabled,
                     query_writes=query_writes, bulk_enabled=bulk_enabled, delete_enabled=delete_enabled,
                     thumbnails=thumbnails if downloads else None, actions_enabled=actions_enabled,
                     session=session, language=language)
    parts, payload, policy, uid, pid, limit = read_issues(
        path, {"id": None, "key": key}, query_bytes, False, origin, thumbnails, language,
        credential=credential, render_list=render, issue_ids=issue_ids, default_list=defaults,
        session=session, search=search_filters.filters(params), explicit=arrays.conditions(params),
    )
    # Run the isolated markup renderer after closing the snapshot. Only tuple slots accept markup.
    fragments = json.loads(render_fragments(payload)) if payload else {}
    content = "".join(fragments[part[0]] if isinstance(part, tuple) else part for part in parts).encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive issue list output")
    document = WikiDocument(content, "html", None, policy)
    if navigation:
        navigation.remember(session, uid, pid, params, limit)
    return document


def list_query(route, params, *, dashboard=False, profiles=False):
    if route["key"] and "project_id" in params:
        raise InvalidProjectQuery
    key = params.pop("project_id", route["key"])
    search_filters.validate(params, key)
    if key == "":
        raise InvalidProjectQuery
    if "per_page" in params:
        if "limit" in params:
            raise InvalidProjectQuery
        params["limit"] = params.pop("per_page")
    if "set_filter" in params and (params.pop("set_filter") != "1" or "issue_id" not in params):
        raise InvalidProjectQuery
    record_filters.strip_empty(params, issue=True)
    if "query_id" in params and params.keys() & (FILTERS | REPORT_FILTERS.keys() | {"issue_id", "author_id"}
                                               | record_filters.names(params, issue=True)):
        raise InvalidProjectQuery
    for name in (*ISSUE_DATES, "issue_id", "assigned_to_id", "q", "sort", "group_by", "priority_id", "tracker_id"):
        if params.get(name) == "":
            del params[name]
    for name in REPORT_FILTERS.keys() & params.keys():
        if not dashboard or not key or "search_field" in params or params[name] != "!*":
            raise InvalidProjectQuery

    def principal(name):
        if not dashboard or not (key or profiles):
            return False
        pattern = r"[1-9][0-9]{0,17}"
        if not key and name == "assigned_to_id":
            pattern += r"(?:\|[1-9][0-9]{0,17}){0,99}"
        return re.fullmatch(pattern, params.get(name, ""))

    sort = params.get("sort", "id:desc")
    if (sort not in SORT and not (dashboard and valid_issue_order(sort))
            or params.get("watcher_id", "me") != "me"
            or params.get("author_id", "me") != "me" and not principal("author_id")
            or (params.get("assigned_to_id", "me") not in ("me", "*", "!*")
                and not params.get("assigned_to_id", "").startswith(tuple(HISTORY)) and not principal("assigned_to_id"))
            or len(params.get("q", "")) > (256 if "search_field" in params else 128)):
        raise InvalidProjectQuery
    omitted = {*arrays.array_keys(params), "c[]", "t[]"}
    api = {k: v for k, v in params.items() if k not in omitted}
    # A full selection of 100 IDs can exceed the API query budget even before filtering.
    issue_ids = ()
    if bulk_selection(api):
        issue_ids = selected_ids({"ids": api.pop("issue_id").split(",")})
    elif api.get("issue_id", "").startswith("="):
        try:
            issue_ids = issue_numbers(api.pop("issue_id")[1:])
        except ValueError as error:
            raise InvalidProjectQuery from error
    subject = api.pop("q", "").strip()
    if "search_field" in params:
        for name in search_filters.FIELDS:
            del api[name]
    elif subject:
        api["subject"] = subject
    return key, urlencode(api).encode(), issue_ids
