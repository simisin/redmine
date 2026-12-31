# SPDX-License-Identifier: GPL-2.0-or-later
"""Standalone project board, list and exports."""

from collections import defaultdict
from datetime import datetime
from html import escape
import json
import re
from urllib.parse import urlencode

from python_catalog import MAX_ROWS
from python_core_activity import base, last_activity
from python_core_date_controls import past_date_input
from python_core_issue_bulk_form import page
from python_core_issue_export import document, options
from python_core_issue_list import _column_picker, _select
from python_core_issues import editor_snapshot
from python_core_overview import STYLE
from python_core_project_jump import autocomplete
from python_core_project_new import can_create, new_project
from python_core_project_pages import atom_feed
from python_core_project_query import directory, parameters
from python_core_project_query_forms import ADMIN_STATUS, STATUS, actions as query_actions
from python_core_projects import (
    ProjectUnavailable, add_custom_fields, global_permission, project_roles, project_visibility, timestamp,
)
from python_core_time_html import _hidden
from python_core_time_policy import local_zone
from python_core_wiki_export import _render, wiki_format
from python_core_wiki_render import MAX_OUTPUT, _start
from python_core_writes import WriteResponse
from python_news_detail_xml_route import _text as bounded_text

DIRECTORY = re.compile(r"/projects(?:(?P<new>/new)|(?P<jump>/autocomplete(?:\.js)?)|\.(?P<format>csv|atom))?")
CSS = STYLE + """
.filters{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr));gap:.75rem}
.filters label,.filters input,.filters select{min-width:0;max-width:100%;box-sizing:border-box}
.filters details{grid-column:1/-1;margin:0}.filters button{align-self:end}
#columns{display:flex;flex-wrap:wrap;gap:.8rem;padding-top:.6rem}
#columns label{display:flex;flex-direction:row;align-items:center;gap:.35rem}
#columns input{width:auto}.directory{overflow:auto;margin:1rem 0}th,td{min-width:7rem;vertical-align:top}
.tabs{margin-top:1rem}.board{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,20rem),1fr));gap:1rem}
.branch{padding:.75rem 1rem;border:1px solid #bfcfdf;border-radius:.6rem;background:#fbfdff;min-width:0}
.branch article{padding:.7rem 0}.branch article:last-child{border:0}
.branch h3{font-size:1.1rem}.branch .wiki{font-size:.96rem}
.badges{display:flex;flex-wrap:wrap;gap:.4rem;margin:.35rem 0}.badges span{font-size:.82rem}
.saved{display:flex;flex-wrap:wrap;gap:.8rem;margin:1rem 0}
"""
SCOPES = {"": "All projects", "mine": "My projects", "bookmarks": "My bookmarks"}


def methods(route):
    return ("GET", "HEAD") if route["new"] or route["jump"] or route["format"] else ("GET", "HEAD", "POST")


def _jump(db, caller, target, enabled):
    if target not in enabled:
        return None
    if target == "activity":
        return WriteResponse(302, location=b"/activity")
    modules = {"issues": "issue_tracking", "time_entries": "time_tracking", "news": "news"}
    if target in modules and global_permission(db, caller, "view_" + target):
        visible, args = project_visibility("p", caller)
        if db.execute(f"""SELECT 1 FROM projects p JOIN enabled_modules e ON e.project_id=p.id
                WHERE {visible} AND p.status IN (1,5) AND e.name=? LIMIT 1""", (*args, modules[target])).fetchone():
            return WriteResponse(302, location=("/" + target).encode())
    return None


def _short(row):
    text = row["description"] or ""
    if len(text) < 255:
        return text.strip()
    rest = re.split(r"[\r\n]", text[255:], maxsplit=1)[0]
    return (text[:255] + rest + "...").strip()


def _link(path, params, **changes):
    values = {**params, **changes}
    if values.get("f[]") == []:
        values["f[]"] = ""
    query = urlencode(values, doseq=True)
    return path + ("?" + escape(query) if query else "")


def _filters(result, params, *, admin=False):
    path = "/admin/projects" if admin else "/projects"
    statuses = ADMIN_STATUS if admin else STATUS
    parts = [f'<form class="filters" action="{path}" method="get">', _hidden("set_filter", 1)]
    for key, value in params.items():
        if key in ("page", "set_filter", "without_default", "c[]", "display_type", "sort", "group_by",
                   "status", "id", "is_public", "name", "name_match", "per_page", "created_on", "updated_on"):
            continue
        for item in value if isinstance(value, list) else [value]:
            parts.append(_hidden(key, item))
    fields = set(params.get("f[]", []))
    if not fields and (admin or "f[]" in params):
        parts.append(_hidden("f[]", ""))
    if "name" not in fields:
        value = escape(params.get("name", ""))
        parts.append(f'<label>Project name<input name="name" value="{value}" placeholder="Search by name"></label>')
        parts.append(_hidden("name_match", params.get("name_match", "exact" if params.get("name") else "contains")))
    for name, title in (("created_on", "Created"), ("updated_on", "Updated")):
        if name not in fields:
            parts.append(past_date_input(name, title, params))
    default_status = "" if result.saved or "f[]" in params or "set_filter" in params or params.get("without_default") else "1"
    if admin and not result.saved:
        default_status = "" if "f[]" in params else "1"
    blank = "All statuses" if admin and not result.saved else "Query default"
    for key, label, choices, default in (
        ("status", "Status", {**statuses, "": blank}, default_status),
        ("id", "Projects", SCOPES, ""),
        ("is_public", "Visibility", {"": "Any visibility", "1": "Public", "0": "Private"}, ""),
        ("display_type", "Display", {"board": "Board", "list": "List"}, result.display),
        ("sort", "Sort by", {"": "Project tree", "name": "Name", "name:desc": "Name (descending)",
                            "created_on:desc": "Newest", "updated_on:desc": "Recently updated"}, result.sort),
        ("group_by", "Group by", {"": "None", "is_public": "Public"}, result.group),
    ):
        if admin and key == "display_type":
            continue
        if key not in fields:
            current = params.get(key, default)
            parts.append(_select(key, label, {current: current, **choices}, current))
    parts += [f'<label>Rows per page<input type="number" min="1" max="{MAX_ROWS}" name="per_page" '
              f'value="{result.per_page}"></label>',
              _column_picker(result.available, result.selected, include_id=False),
              f'<button>Apply</button><a href="{path}?without_default=1">Clear</a></form>']
    return "".join(parts)


def _badges(row, result):
    pid = row["id"]
    badges = []
    if pid in result.mine:
        badges.append("My projects")
    if pid in result.bookmarks:
        badges.append("Bookmarked")
    if row["status"] != 1:
        badges.append(ADMIN_STATUS[str(row["status"])])
    if not row["is_public"]:
        badges.append("Private")
    return '<div class="badges">' + "".join(f'<span class="count">{b}</span>' for b in badges) + "</div>" if badges else ""


def _name(row, enabled):
    title = escape(row["name"])
    return f'<a href="{base(row)}">{title}</a>' if "overview" in enabled and row["status"] in (1, 5) else title


def _board(result, enabled, descriptions):
    rows = {row["id"]: row for row in result.rows}
    children = defaultdict(list)
    for row in result.rows:
        parent = row["parent_id"]
        children[parent if parent in rows else None].append(row["id"])
    parts = ['<div class="board">']
    visited = set()
    for root in children[None]:
        parts.append('<section class="branch">')
        stack = [(root, 0)]
        while stack:
            pid, depth = stack.pop()
            if pid in visited:
                raise ValueError("Invalid project hierarchy")
            visited.add(pid)
            row = rows[pid]
            level = 3 if depth else 2
            parts.append(f'<article><h{level}>{"↳ " * min(depth, 4)}{_name(row, enabled)}</h{level}>')
            parts.append(_badges(row, result))
            if text := descriptions.get(str(pid)):
                parts.append(f'<div class="wiki">{text}</div>')
            parts.append("</article>")
            stack.extend((child, depth + 1) for child in reversed(children[pid]))
        parts.append("</section>")
    if visited != rows.keys():
        raise ValueError("Invalid project hierarchy")
    return "".join([*parts, "</div>"])


def _table(db, caller, result):
    zone = local_zone(db, caller.uid)
    data = []
    remaining = MAX_OUTPUT
    custom = any(name.startswith("cf_") for name in result.selected)
    for offset in range(0, len(result.rows), MAX_ROWS):
        rows = result.rows[offset:offset + MAX_ROWS]
        items = {r["id"]: {} for r in rows}
        ids = list(items)
        if custom:
            add_custom_fields(db, "Project", items, project_roles(db, ids, caller), admin=caller.admin)
        dates = last_activity(db, caller, ids) if "last_activity_date" in result.selected else {}
        for row in rows:
            values = dict(row)
            values.update(status=ADMIN_STATUS[str(row["status"])], is_public="Yes" if row["is_public"] else "No",
                          short_description=_short(row), parent_id=row["parent_name"], last_activity_date=dates.get(row["id"]))
            for key in ("created_on", "updated_on", "last_activity_date"):
                if key in result.selected and values[key]:
                    local = datetime.fromisoformat(timestamp(values[key])).astimezone(zone)
                    values[key] = local.strftime("%m/%d/%Y" if key == "last_activity_date" else "%m/%d/%Y %I:%M %p")
            for field in items[row["id"]].get("custom_fields", []):
                value = field["value"]
                values[f'cf_{field["id"]}'] = ", ".join(value) if isinstance(value, list) else value
            cells = [values.get(k) or "" for k in result.selected]
            remaining -= sum(len(value.encode()) for value in cells)
            if remaining < 0:
                raise ValueError("Excessive project export data")
            data.append(cells)
    return dict(title="Projects", header=list(result.selected.values()), rows=data, total=result.total)


def _list(result, enabled, table, params, *, path="/projects", actions=None):
    parts = ['<div class="directory" role="region" aria-label="Projects" tabindex="0"><table><thead><tr>']
    for key, label in result.selected.items():
        text = escape(label)
        if key not in ("last_activity_date",) and not key.startswith("cf_"):
            sort = key + ":desc" if result.sort in (key, key + ":asc") else key
            url = _link(path, params, sort=sort)
            text = f'<a href="{url}">{text}</a>'
        parts.append(f'<th scope="col">{text}</th>')
    if actions is not None:
        parts.append('<th scope="col">Actions</th>')
    parts.append("</tr></thead><tbody>")
    group = None
    for row, cells in zip(result.rows, table["rows"]):
        if result.group and group != row["is_public"]:
            group = row["is_public"]
            label = "Public" if group else "Private"
            parts.append(f'<tr><th colspan="{len(cells) + int(actions is not None)}">{label}</th></tr>')
        parts.append("<tr>")
        for key, value in zip(result.selected, cells):
            text = _name(row, enabled) + _badges(row, result) if key == "name" else escape(value)
            parts.append(f"<td>{text}</td>")
        if actions is not None:
            parts.append(f'<td>{actions[row["id"]]}</td>')
        parts.append("</tr>")
    return "".join([*parts, "</tbody></table></div>"])


def _navigation(result, params, path="/projects"):
    parts = ['<nav aria-label="Project pages">']
    if result.page > 1:
        parts.append(f'<a href="{_link(path, params, page=result.page - 1)}">Previous</a>')
    if result.page * result.limit < result.total:
        parts.append(f'<a href="{_link(path, params, page=result.page + 1)}">Next</a>')
    return "".join([*parts, "</nav>"])


def _html(result, params, enabled, create, table, payload, session, actions):
    title = result.saved["name"] if result.saved else "Projects"
    parts = [_start(title, CSS), session.workspace_nav() if session else "", f'<header><h1>{escape(title)}</h1><span class="count">{result.total} projects</span>']
    if session:
        parts.append('<a href="/activity">Activity</a>')
    if "management" in enabled:
        parts.append('<a href="/admin/projects">Manage projects</a>')
    if create:
        parts.append('<a href="/projects/new">New project</a>')
    parts.append("</header>")
    if result.saved and result.saved["description"]:
        parts.append(f'<p>{escape(result.saved["description"])}</p>')
    if result.queries:
        parts.append('<nav class="saved" aria-label="Saved project queries">')
        for qid, label in result.queries.items():
            parts.append(f'<a href="/projects?query_id={qid}">{escape(label)}</a>')
        parts.append("</nav>")
    if actions:
        parts.append(f'<nav class="saved" aria-label="Query actions">{actions}</nav>')
    parts.append(_filters(result, params))
    links = {k: v for k, v in params.items() if k != "page"}
    parts.append('<nav class="tabs" aria-label="Display and exports">')
    for display in ("board", "list"):
        current = ' aria-current="page"' if result.display == display else ""
        parts.append(f'<a href="{_link("/projects", links, display_type=display)}"{current}>{display.title()}</a>')
    parts += [f'<a href="{_link("/projects.csv", links)}">CSV</a>',
              f'<a href="{_link("/projects.atom", links)}">Atom</a></nav>']
    if not result.total:
        parts.append("<p>No projects to display.</p>")
    elif result.display == "list":
        parts.append(_list(result, enabled, table, links))
    else:
        parts.append(_board(result, enabled, json.loads(_render(payload)) if payload else {}))
    if result.total > result.limit or result.page > 1:
        parts.append(_navigation(result, links))
    return page(parts)


def project_directory(path, credential, route, method, query, language, headers, host, body, enabled, *, session=None):
    if route["new"] or method == "POST":
        return new_project(path, credential, method, query, language, headers, host, body, enabled, session=session)
    if route["jump"]:
        if session:
            raise ProjectUnavailable
        with editor_snapshot(path, credential, session) as (db, caller):
            if not caller.permits_scope("view_project"):
                raise ProjectUnavailable
            return autocomplete(db, caller, query)
    fmt = route["format"]
    params = parameters(query, fmt == "csv")
    csv = options(params) if fmt == "csv" else None
    with editor_snapshot(path, credential, session) as (db, caller):
        if not caller.permits_scope("view_project"):
            raise ProjectUnavailable
        if not caller.admin:
            enabled = enabled - {"management"}
        jump = params.pop("jump", None)
        if jump and not fmt:
            redirect = _jump(db, caller, jump, enabled)
            if redirect:
                return redirect
        settings = dict(db.execute("""SELECT name,value FROM settings WHERE name IN (
            'project_list_display_type','project_list_defaults','default_project_query',
            'feeds_limit','app_title')"""))
        result = directory(db, caller, params, fmt, settings, language)
        if fmt == "atom":
            items = [dict(entry_id=base(row), url=base(row), title=row["name"],
                          description=bounded_text(row["description"], 48 * 1024),
                          datetime=timestamp(row["created_on"]), author="")
                     for row in result.rows]
            tail = "?" + urlencode(params, doseq=True) if params else ""
            title = settings.get("app_title", "Redmine") + ": Latest projects"
            return atom_feed("https://" + host.decode("ascii"), "/projects", tail, title, items)
        table = _table(db, caller, result) if fmt == "csv" or result.display == "list" else None
        if fmt == "csv":
            return document(table, fmt, csv)
        actions = query_actions(db, caller, session, result)
        create = "creation" in enabled and can_create(db, caller)
        payload = None
        if result.display == "board":
            blocks = {str(row["id"]): _short(row) for row in result.rows if row["description"]}
            if blocks:
                payload = dict(blocks=blocks, formatting=wiki_format(db), links={}, images={}, attachments={},
                               includes={}, issues={}, recent={})
    return _html(result, params, enabled, create, table, payload, session, actions)
