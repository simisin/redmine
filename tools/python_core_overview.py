# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated project overview panels and module navigation."""

from collections import defaultdict
from html import escape
import json
import re
from urllib.parse import urlsplit

from python_catalog import MAX_ROWS
from python_core_activity import base, hours_text, scope
from python_core_attachments import author_resolver
from python_core_content_pages import CSS
from python_core_issue_bulk_form import page
from python_core_issue_moves import allowed
from python_core_issue_view import issue_markup
from python_core_issues import _marks, schedule_allowed
from python_core_membership_writes import bounded_rows
from python_core_project_lifecycle import controls
from python_core_project_tree import permitted
from python_core_repositories import has_repository
from python_core_projects import _visible_trackers, add_custom_fields
from python_core_time_writes import _loggable
from python_core_wiki_export import _render
from python_core_wiki_render import _start, theme_style
from python_core_workflow_forms import project_form
from python_core_writes import WriteResponse

STYLE = CSS + """
main{max-width:70rem;overflow-wrap:anywhere}
.panels{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr));gap:1rem}
.panels section{border:1px solid #c4d3e1;border-radius:.6rem;padding:1rem;min-width:0}
.panels h2{margin-top:0}dt{font-weight:600}dd{margin:.2rem 0 .8rem}
table{border-collapse:collapse;width:100%}th,td{padding:.45rem;text-align:left;border-bottom:1px solid #cad9e6}
"""


def _metadata(db, project, access):
    pid = project["id"]
    item = {}
    add_custom_fields(db, "Project", {pid: item}, access.roles, admin=access.admin)
    fields = []
    if project["parent_id"]:
        fields.append(f'<dt>Parent project</dt><dd><a href="/projects/{project["parent_id"]}">'
                      f'{escape(project["parent_name"])}</a></dd>')
    home = project["homepage"]
    if home:
        try:
            url = urlsplit(home)
            valid = (url.scheme in ("http", "https") and url.hostname and not url.username and not url.password
                     and not re.search(r"[\s\\\x00-\x1f]", home))
        except ValueError:
            valid = False
        if valid:
            fields.append(f'<dt>Homepage</dt><dd><a rel="noreferrer" href="{escape(home)}">{escape(home)}</a></dd>')
    for field in item.get("custom_fields", []):
        value = field["value"]
        if value:
            text = ", ".join(value) if isinstance(value, list) else value
            fields.append(f'<dt>{escape(field["name"])}</dt><dd>{escape(text)}</dd>')
    return "<dl>" + "".join(fields) + "</dl>" if fields else ""


def _members(db, caller, pid, language):
    if not caller.permits_scope("view_members"):
        return ""
    rows = bounded_rows(db, """
        SELECT DISTINCT r.id,r.name,u.id,r.position,u.lastname,u.firstname FROM members m JOIN users u ON u.id=m.user_id
        JOIN member_roles mr ON mr.member_id=m.id JOIN roles r ON r.id=mr.role_id
        WHERE m.project_id=? AND u.status=1 AND u.type IN ('User','Group') AND r.builtin=0
        ORDER BY r.position,r.id,u.lastname,u.firstname,u.id""", (pid,))
    if not rows:
        return ""
    people = author_resolver(db, language, caller)({r[2] for r in rows})
    roles = defaultdict(list)
    for _, role, uid, *_ in rows:
        roles[role].append(people[uid]["name"])
    body = "".join(f'<dt>{escape(role)}</dt><dd>{escape(", ".join(names))}</dd>' for role, names in roles.items())
    return f"<section><h2>Members</h2><dl>{body}</dl></section>"


def _statistics(db, access, pid, policy):
    parts = []
    visible, args = access.visible()
    if pid in access.trackers:
        permitted = {p: None if access.admin else _visible_trackers(access.roles[p]) for p in access.trackers}
        trackers = {}
        for p, tid, name in bounded_rows(db, f"""
            SELECT pt.project_id,t.id,t.name FROM projects_trackers pt JOIN trackers t ON t.id=pt.tracker_id
            WHERE pt.project_id IN ({_marks(permitted)}) ORDER BY t.position,t.id""", tuple(permitted)):
            if permitted[p] is None or tid in permitted[p]:
                trackers[tid] = name
        counts = {tid: (opened, total) for tid, opened, total in bounded_rows(db, f"""
            SELECT i.tracker_id,sum(CASE WHEN s.is_closed=FALSE THEN 1 ELSE 0 END),count(*) FROM issues i
            JOIN issue_statuses s ON s.id=i.status_id WHERE {visible} GROUP BY i.tracker_id""", args, MAX_ROWS)}
        parts.append("<section><h2>Issue tracking</h2><table><thead><tr><th>Tracker</th><th>Open</th>"
                     "<th>Closed</th><th>Total</th></tr></thead><tbody>")
        for tid, name in trackers.items():
            opened, total = counts.get(tid, (0, 0))
            parts.append(f'<tr><th scope="row">{escape(name)}</th><td>{opened}</td>'
                         f'<td>{total-opened}</td><td>{total}</td></tr>')
        parts.append("</tbody></table></section>")
    if pid in access.time_projects:
        hours, bindings = access.time_scope()
        spent = db.execute(f"SELECT coalesce(sum(t.hours),0.0) FROM time_entries t WHERE {hours}", bindings).fetchone()[0]
        estimate = db.execute(f"SELECT coalesce(sum(i.estimated_hours),0.0) FROM issues i WHERE {visible}", args).fetchone()[0]
        parts.append(f"<section><h2>Time tracking</h2><dl><dt>Estimated time</dt><dd>{hours_text(estimate, policy)}</dd>"
                     f"<dt>Spent time</dt><dd>{hours_text(spent, policy)}</dd></dl></section>")
    return "".join(parts)


def _navigation(db, pid, context, enabled, *, session):
    links = {}
    for kind, label, suffix in (
        ("activity", "Activity", "activity"), ("issues", "Issues", "issues"),
        ("time_entries", "Spent time", "time_entries"), ("news", "News", "news"),
        ("documents", "Documents", "documents"), ("messages", "Forums", "boards"),
        ("files", "Files", "files"), ("wiki", "Wiki", "wiki"), ("roadmap", "Roadmap", "roadmap"),
        ("repository", "Repository", "repository"), ("settings", "Settings", "settings"),
    ):
        if kind not in enabled:
            continue
        if kind == "wiki":
            if not context.access.permits(pid, "view_wiki_pages") or not db.execute(
                    "SELECT 1 FROM enabled_modules WHERE project_id=? AND name='wiki'", (pid,)).fetchone():
                continue
        elif kind == "repository":
            if not has_repository(db, pid, context.access, browser=session is not None,
                                  fetch=session.repository_fetch if session else None):
                continue
        elif kind == "settings":
            if not context.access.permits(pid, "edit_project"):
                continue
        elif kind != "activity" and pid not in context.allowed["issues" if kind == "roadmap" else kind]:
            continue
        links[suffix] = label
    return links


def _new_items(db, caller, pid, url, access, links, enabled, session, mode):
    if mode not in ("1", "2"):
        return ""
    items = {}
    if "issues" in links and "create_issue" in enabled:
        trackers = bounded_rows(db, "SELECT tracker_id FROM projects_trackers WHERE project_id=?", (pid,), MAX_ROWS)
        if any(allowed(access, {"project_id": pid, "tracker_id": tid}, "add_issues") for tid, in trackers):
            items["issues"] = "New issue"
    if mode == "2":
        if "time_entries" in links and session.time_writable and _loggable(db, access, pid):
            items["time_entries"] = "Log time"
        if "wiki" in links and session.wiki_mode.startswith("edit") and access.permits(pid, "edit_wiki_pages"):
            items["wiki"] = "New Wiki page"
        if "news" in links and "create_news" in enabled and permitted(db, caller, pid, "manage_news"):
            items["news"] = "New news"
        if "documents" in links and "create_documents" in enabled and access.permits(pid, "add_documents"):
            items["documents"] = "New document"
    menu = " ".join(f'<a href="{url}/{path}/new">{label}</a>' for path, label in items.items())
    if menu and mode == "2":
        return f'<details><summary>New object</summary>{menu}</details>'
    return menu


def overview(db, caller, project, language, enabled, jump, policy, bookmark, session=None):
    pid = project["id"]
    url = base(project)
    tree = scope(db, caller, pid, True)
    context = tree if policy.get("display_subprojects_issues", "1") == "1" else scope(db, caller, pid, False)
    links = _navigation(db, pid, context, enabled, session=session)
    if session:
        if ((session.git_hosts or "repository_admin" in enabled) and project["status"] == 1
                and permitted(db, caller, pid, "manage_repository")
                and db.execute("SELECT 1 FROM enabled_modules WHERE project_id=? AND name='repository'", (pid,)).fetchone()):
            if "repository_admin" in enabled:
                links["settings/repositories"] = "Repository settings"
            if session.git_hosts:
                links["git_host_connections"] = "Git hosts"
        if session.search:
            links["search"] = "Search project"
        if "settings" in links and (project["status"] != 1 or not permitted(db, caller, pid, "edit_project")):
            links.pop("settings", None)
        if project["status"] == 1 and "members" in enabled and permitted(db, caller, pid, "manage_members"):
            links["settings/members"] = "Members"
        if project["status"] == 1 and "roadmap" in enabled and db.execute(
                "SELECT 1 FROM enabled_modules WHERE project_id=? AND name='issue_tracking'", (pid,)).fetchone():
            for tab in ("versions", "categories"):
                if permitted(db, caller, pid, "manage_" + tab):
                    links["settings/" + tab] = tab.capitalize()
    if session and "issues" in links:
        if session.schedules:
            for module, label in (("gantt", "Gantt"), ("calendar", "Calendar")):
                if schedule_allowed(db, context.access, pid, module):
                    links["issues/" + module] = label
        if session.agile:
            links.update({"issues/board": "Kanban", "issues/backlog": "Backlog"})
    if jump in links:
        return WriteResponse(302, location=f"{url}/{jump}".encode())
    parts = [_start(project["name"], STYLE + theme_style(policy.get("ui_theme"))), session.workspace_nav() if session else "",
             '<header>', f'<h1>{escape(project["name"])}</h1>']
    if session and project["status"] == 1:
        parts.append(_new_items(db, caller, pid, url, context.access, links, enabled, session, policy.get("new_item_menu_tab", "2")))
    if project["status"] == 5:
        parts.append("<strong>Closed</strong>")
    if bookmark:
        token, saved = bookmark
        parts.append(project_form(url + "/bookmark", token, session, "delete" if saved else "post")
                     + ("<button>Remove bookmark</button>" if saved else "<button>Bookmark</button>") + "</form>")
    parts.extend(["</header>", controls(db, caller, project, enabled, session), '<nav aria-label="Project">'])
    if "directory" in enabled:
        if not session:
            parts.append('<a href="/projects">Projects</a>')
        if "creation" in enabled and project["status"] == 1 and permitted(db, caller, pid, "add_subprojects"):
            parts.append(f'<a href="/projects/new?parent_id={pid}">New subproject</a>')
    parts.extend(f'<a href="{url}/{suffix}">{label}</a>' for suffix, label in links.items())
    parts.append("</nav><h2>Overview</h2>")
    payload = None
    if project["description"]:
        payload = issue_markup(db, caller, pid, {"description": project["description"]}, [], language,
                               "wiki" in links, False, "none", issue_links="issues" in links)
        parts.append(None)
    parts += [_metadata(db, project, context.access), '<div class="panels">', _statistics(db, context.access, pid, policy)]
    if pid in context.allowed["news"]:
        headlines = []
        for nid, title in db.execute("SELECT id,title FROM news WHERE project_id=? ORDER BY created_on DESC,id DESC LIMIT 5", (pid,)):
            title = escape(title)
            if "news" in links:
                title = f'<a href="/news/{nid}">{title}</a>'
            headlines.append(f"<li>{title}</li>")
        if headlines:
            parts.extend(["<section><h2>Latest news</h2><ul>", *headlines, "</ul></section>"])
    children = [p for p in tree.projects.values() if p["parent_id"] == pid]
    if children:
        parts.append("<section><h2>Subprojects</h2><ul>")
        parts.extend(f'<li><a href="{base(p)}">{escape(p["name"])}</a></li>' for p in children)
        parts.append("</ul></section>")
    parts += [_members(db, caller, pid, language), "</div>"]
    return parts, payload


def render_overview(result):
    if isinstance(result, WriteResponse):
        return result
    parts, payload = result
    if payload:
        rendered = json.loads(_render(payload))["description"]
        parts[parts.index(None)] = f'<div class="wiki">{rendered}</div>'
    return page(parts)
