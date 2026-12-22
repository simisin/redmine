# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated global and project issue lists for the standalone core."""

import re
from functools import partial
from html import escape
from urllib.parse import urlencode

from python_core_issue_form import destination_choices
from python_core_issue_includes import _rows
from python_core_issues import done_ratio, read_issues
from python_core_projects import InvalidProjectQuery, query_parameters, timestamp
from python_core_queries import query_page
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start
from python_tracker_xml_route import _text
from python_trackers_route import _id

ISSUE_LIST_PATH = re.compile(r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100}))?/issues(?:\.(?P<format>html))?")
FILTERS = {"q", "status_id", "assigned_to_id", "watcher_id"}
SORT = {"id:desc": "Newest first", "id": "Oldest first", "updated_on:desc": "Recently updated",
        "priority:desc": "Highest priority", "subject": "Subject A–Z", "status": "Status",
        "due_date": "Due date", "done_ratio:desc": "Most complete"}
STYLE = """
body{max-width:74rem;background:#f5f8fb;margin-block:1.5rem}
header,nav,form,.meta{display:flex;flex-wrap:wrap;align-items:center;gap:.75rem}
header,nav{justify-content:space-between;border:0}h1{margin:.3rem 0;font-size:1.8rem}
header>a,button{background:#135e58;color:white;text-decoration:none;border:0;cursor:pointer;font-weight:650}
form,ol,details{background:white;border:1px solid #d6e0ea;border-radius:.75rem}
form{padding:1rem;align-items:end;margin:.75rem 0}details{padding:.6rem 1rem}summary{cursor:pointer}
details a{display:inline-block;margin:.5rem 1.5rem 0 0}
label{display:grid;min-width:0;font-size:.875rem;font-weight:600;gap:.25rem}
.search{flex:1 1 11rem}label.watch{display:flex;align-items:center;min-height:2.5rem}
input,select,button,header>a{font:inherit;box-sizing:border-box;border-radius:.45rem;padding:.5rem .75rem}
input,select{background:white;color:inherit;border:1px solid #8299ae;min-width:0;max-width:100%}
button,header>a{font-weight:650}button:hover,header>a:hover{background:#104946}
:focus-visible{outline:3px solid #216ba6;outline-offset:3px}
ol{list-style:none;padding:0;margin:0}li{padding:1rem 1.25rem;display:grid;align-items:center;
gap:1rem;grid-template-columns:minmax(0,1fr) minmax(0,12rem) 9rem}
li+li{border-top:1px solid #dbe4ec}li:hover{background:#f7fbfe}
.meta,nav{font-size:.875rem}.meta{color:#435c72;gap:.5rem;margin-bottom:.25rem}
.subject{font-weight:650}.state,.private{border-radius:1rem;background:#dcf3ed;color:#135e58;padding:.08rem .6rem}
.closed .state{background:#e9edf3;color:#42566e}.private{background:#fff1d9;color:#713b15}
progress{width:5rem;accent-color:#12675c}small,time{display:block}nav a{font-weight:650}
@media(max-width:46rem){li{grid-template-columns:minmax(0,1fr) auto;gap:.75rem;padding:.9rem}
li>div:first-child{grid-column:1/-1}label{flex:1 1 8rem}.search{flex-basis:100%}}
"""


def _select(name, label, choices, selected):
    options = "".join(
        f'<option value="{escape(value)}"{" selected" if value == selected else ""}>{escape(title)}</option>'
        for value, title in choices.items()
    )
    return f'<label>{label}<select name="{name}">{options}</select></label>'


def _controls(db, base, params, limit, group, page_sizes):
    parts = [f'<form method="get" action="{base}">']
    if "query_id" in params:
        identifier = escape(params["query_id"])
        parts.append(f'<input type="hidden" name="query_id" value="{identifier}"><span>Saved query #{identifier}</span>')
        sorts = {"": "Saved order", **SORT}
    else:
        statuses = {"open": "Open", "*": "Any status", "closed": "Closed"}
        for row in _rows(db, "SELECT id,name FROM issue_statuses ORDER BY position,id", ()):
            statuses[str(_id(row["id"]))] = _text(row["name"], required=True)
        status = params.get("status_id", "open")
        if status not in statuses:
            raise InvalidProjectQuery
        parts.append(f'<label class="search">Subject<input type="search" name="q" maxlength="128" '
                     f'value="{escape(params.get("q", ""))}"></label>')
        parts.append(_select("status_id", "Status", statuses, status))
        parts.append(_select("assigned_to_id", "Assignee", {"": "Anyone", "me": "Me", "!*": "Unassigned",
                                                            "*": "Assigned"}, params.get("assigned_to_id", "")))
        checked = " checked" if "watcher_id" in params else ""
        parts.append(f'<label class="watch"><input type="checkbox" name="watcher_id" value="me"{checked}>Watching</label>')
        sorts = SORT
    sizes = {str(n): str(n) for n in sorted({*page_sizes, limit})}
    sort = params.get("sort", "" if "query_id" in params else "id:desc")
    parts.append(_select("sort", "Sort within groups" if group else "Sort by", sorts, sort))
    parts.append(_select("per_page", "Per page", sizes, str(limit)))
    parts.append(f'<button type="submit">Apply</button><a href="{base}">Reset</a></form>')
    return "".join(parts)


def _navigation(base, params, total_count, offset, limit):
    page = offset // limit + 1
    interval = f"{offset + 1}–{min(offset + limit, total_count)}" if offset < total_count else "0"
    unit = "issue" if total_count == 1 else "issues"
    links = [f'<nav aria-label="Issue pages"><span>{interval} of {total_count} {unit}</span>']
    for rel, label, number in (("prev", "Previous", page - 1), ("next", "Next", page + 1)):
        if number > 0 and (rel == "prev" or offset + limit < total_count):
            query = escape(urlencode(dict(params, page=number)))
            links.append(f'<a rel="{rel}" href="{base}?{query}">{label}</a>')
    return "".join(links) + "</nav>"


def _entry(row, settings, people):
    iid = _id(row["id"])
    ratio = done_ratio(row, settings)
    if type(ratio) is not int or not 0 <= ratio <= 100:
        raise ValueError("Invalid issue progress")
    project, tracker, status, priority, subject = (
        escape(_text(row[name], required=True))
        for name in ("project_name", "tracker_name", "status_name", "priority_name", "subject")
    )
    assignee = escape(people.get(row["assigned_to_id"], {}).get("name", "Unassigned"))
    updated = timestamp(row["updated_on"])
    date = f'<time datetime="{updated}">Updated {updated[:10]}</time>' if updated else ""
    closed = " closed" if row["is_closed"] else ""
    private = '<span class="private">Private</span>' if row["is_private"] else ""
    return (
        f'<li id="issue-{iid}" class="ticket{closed}"><div><div class="meta">{project} · {tracker} #{iid}'
        f'<span class="state">{status}</span>{private}<span>{priority}</span></div>'
        f'<a class="subject" href="/issues/{iid}">{subject}</a></div>'
        f'<div><small>Assignee</small>{assignee}</div><div>'
        f'<progress aria-label="Progress" value="{ratio}" max="100"></progress> {ratio}%'
        f'{date}</div></li>'
    )


def _render(db, access, pid, rows, settings, resolve, metadata, group, page_sizes, *,
            params, creation_enabled, queries_enabled):
    base = f"/projects/{pid}/issues" if pid else "/issues"
    title = "Issues"
    if pid:
        name = db.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()[0]
        title = _text(name, required=True) + " · Issues"
    parts = [_start(title, STYLE)]
    if pid:
        parts.append('<a href="/issues">All projects</a>')
    parts.append(f'<header><h1>{escape(title)}</h1>')
    if creation_enabled:
        projects, _, _ = destination_choices(db, access.caller)
        if projects and (not pid or pid in projects):
            parts.append(f'<a href="{base}/new">New issue</a>')
    parts.append("</header>")
    if queries_enabled:
        queries, _ = query_page(db, {"limit": "100"}, {pid} if pid else set(), True, access.caller)
        if queries:
            parts.append("<details><summary>Saved queries</summary>")
            for item in queries:
                parts.append(f'<a href="{base}?query_id={item["id"]}">{escape(item["name"])}</a>')
            parts.append("</details>")
    parts.append(_controls(db, base, params, metadata["limit"], group, page_sizes))
    parts.append(_navigation(base, params, **metadata))
    if rows:
        people = resolve({_id(row["assigned_to_id"]) for row in rows if row["assigned_to_id"]})
        parts.append('<ol aria-label="Issues">')
        parts.extend(_entry(row, settings, people) for row in rows)
        parts.append("</ol>")
    else:
        parts.append("<p>No issues on this page.</p>")
    parts.append("</main></body></html>")
    content = "".join(parts).encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive issue list output")
    return WikiDocument(content, "html", None, FORM_POLICY)


def read_issue_list(path, route, query, nometa, origin, thumbnails, language, *,
                    credential, creation_enabled, queries_enabled):
    params = query_parameters(query, FILTERS | {"sort", "page", "per_page", "limit", "project_id", "query_id"})
    if route["key"] and "project_id" in params:
        raise InvalidProjectQuery
    key = params.pop("project_id", route["key"])
    if key == "":
        raise InvalidProjectQuery
    if "per_page" in params:
        if "limit" in params:
            raise InvalidProjectQuery
        params["limit"] = params.pop("per_page")
    if "query_id" in params and params.keys() & FILTERS:
        raise InvalidProjectQuery
    for name in ("assigned_to_id", "q", "sort"):
        if params.get(name) == "":
            del params[name]
    if (params.get("sort", "id:desc") not in SORT or params.get("watcher_id", "me") != "me"
            or params.get("assigned_to_id", "me") not in ("me", "*", "!*")
            or len(params.get("q", "")) > 128):
        raise InvalidProjectQuery
    api = params.copy()
    subject = api.pop("q", "").strip()
    if subject:
        api["subject"] = subject
    # Preserve only user-supplied filters in links, never a saved query's expanded predicates.
    render = partial(_render, params=params, creation_enabled=creation_enabled, queries_enabled=queries_enabled)
    return read_issues(path, {"id": None, "key": key}, urlencode(api).encode(), False, origin, thumbnails,
                       language, credential=credential, render_list=render)
