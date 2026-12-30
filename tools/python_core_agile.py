# SPDX-License-Identifier: GPL-2.0-or-later
"""Project Kanban, backlog and sprint pages for the standalone issue reader."""

import json
import re
from collections import defaultdict
from html import escape
from urllib.parse import urlencode

from python_core_agile_writes import (
    FIELDS, MAX_SPRINTS, TRANSITIONS, FormError, assign, save_limit, save_sprint, sprint_revision, submission,
)
from python_core_auth import authenticated_snapshot
from python_core_field_forms import StaleField, revision
from python_core_issue_includes import _rows
from python_core_issue_list import _select
from python_core_issue_form import can_edit, controls
from python_core_issue_updates import apply_update, issue_source
from python_core_issue_moves import editable
from python_core_issues import project_access
from python_core_project_tree import permitted
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_row, query_parameters
from python_core_storage import FileChanges
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start
from python_core_writes import WriteResponse, identifier
from python_tracker_xml_route import _text
from python_trackers_route import _id
from python_versions_route import _date

AGILE = re.compile(
    r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/issues/"
    r"(?:(?P<board>board)(?P<limits>/limits(?:/(?P<status>[1-9][0-9]{0,18}))?)?"
    r"|board/(?P<card>[1-9][0-9]{0,18})/status"
    r"|(?P<backlog>backlog)|(?P<issue>[1-9][0-9]{0,18})/sprint"
    r"|sprints(?:/(?:(?P<new>new)|(?P<sid>[1-9][0-9]{0,18})(?:/(?P<action>edit|start|close|reopen))?))?)"
    r"(?:\.html)?"
)
PAGE_SIZE = 100
STYLE = """
body{max-width:94rem;margin:1.4rem auto;background:#f4f7fa;color:#172f48}
nav,.row,.actions,.filters,.entry{display:flex;align-items:center;flex-wrap:wrap;gap:.65rem}
nav{padding:0 0 .9rem;margin-bottom:1.25rem}
nav strong{margin-right:auto}a{color:#115e79;text-decoration-thickness:1px;font-weight:600}
nav a,button,.action{border-radius:.5rem;padding:.48rem .8rem;font-size:.94rem;text-decoration:none}
nav a[aria-current=page],.action{color:#114b51;background:#d6efeb}
button,.primary{border:0;color:white;background:#11665f;font-weight:650;cursor:pointer}
nav a:hover,.action:hover{background:#c3e4e1;color:#113d46}button:hover{background:#094b46}
:focus-visible{outline:3px solid #1c72bd;outline-offset:3px}
h1,h2,h3,p,form,ol,ul,dl{margin:0}h1{font-size:1.75rem;letter-spacing:-.02em}
h2{font-size:1.08rem}h3{font-size:1rem}p,.muted,dt,small{color:#496078;font-size:.89rem}
.row,.filters{justify-content:space-between}.filters{margin:.65rem 0 1.3rem}
form{min-width:0}label{font-size:.9rem;font-weight:600}
select,input{border:1px solid #8299ae;background:white;border-radius:.42rem;color:#15314b;
padding:.45rem;max-width:100%;min-width:0;box-sizing:border-box;font:inherit}
.lanes{display:grid;grid-auto-flow:column;grid-auto-columns:minmax(17rem,1fr);
gap:1rem;overflow-x:auto;padding:.15rem .12rem 1rem;scroll-snap-type:x proximity}
.lane{padding:.85rem;background:#e5edf4;border-radius:.7rem;min-width:0;scroll-snap-align:start}
.lane h2:before{display:inline-block;content:"";border-radius:100%;width:.65rem;height:.65rem;
background:#3b79b3;margin-right:.5rem}.done h2:before{background:#108269}
.badge{border-radius:1rem;display:inline-block;background:white;color:#324e67;font-size:.86rem;
padding:.12rem .6rem;font-weight:700;font-variant-numeric:tabular-nums}
.excess{background:#ffead8}.excess h2:before{background:#bb470d}
[role=alert],.excess p{color:#8a330d;font-weight:650}
ul,ol{list-style:none;padding:0}.card,.panel,.entry{background:white;border-radius:.6rem;
padding:1rem;border:1px solid #d3dfeb;margin-top:.8rem}
.card>a,.entry a{display:block;color:#143a59;text-decoration:none;font-weight:650}
.card>a:hover,.entry a:hover{text-decoration:underline}.card .row{margin-top:.55rem}
.card:target{outline:2px solid #11665f}.card .actions{margin-top:.6rem}.card label{width:100%}
.card select{display:block;width:100%;margin-top:.3rem}
.card small{display:block;margin-bottom:.35rem}.card .row a{font-size:.85rem}
.panel{margin:1rem 0;padding:1.1rem}.panel .badge{background:#eaf1f6}
.panel h2{font-size:1.18rem}.state{padding:.1rem .62rem;border-radius:.4rem;
color:#234767;background:#e3effc;font-size:.85rem;font-weight:650}
.active{color:#135846;background:#d6f3e7}.closed{color:#535d69;background:#eee}
.entry{margin:0;padding:.8rem 0;border:none;border-radius:0;border-top:1px solid #dde6ee}
.entry>div{flex:1 1 16rem;min-width:0}.entry select{max-width:min(100%,18rem)}
.panel ul,.panel ol{margin-top:1rem}.panel .actions{margin-top:.6rem}
.narrow{max-width:50rem;margin:0 auto}.stack{display:grid;gap:1rem}
.stack label{display:grid;gap:.3rem;min-width:0}.stack button{justify-self:start}
dd{margin:0}dl{display:grid;grid-template-columns:6rem minmax(0,1fr);gap:.3rem}
.pager{margin:1rem 0;justify-content:center}.notice{padding-top:.6rem}
@media(max-width:42rem){
body{margin:.75rem auto;padding:0 .7rem}nav{gap:.35rem}nav strong{flex-basis:100%}
nav a{padding:.4rem .5rem}h1{font-size:1.45rem}.lanes{display:grid;grid-auto-flow:row;grid-template-columns:100%}
.panel{padding:.85rem}.entry>div,.entry form{flex-basis:100%}.entry select{flex:1}
input,button,select{min-height:2.6rem}.actions select{min-width:6rem}
}
"""


def agile_methods(route, writable, *, browser=False):
    read = ("GET", "HEAD")
    patch = ("POST",) if browser else ("POST", "PATCH")
    if not writable:
        patch = ()
    if route["card"]:
        return ("POST",) if writable else ()
    if route["status"] or route["issue"] or route["action"] in TRANSITIONS:
        return patch
    if route["new"] or route["action"] == "edit":
        return read if writable else ()
    if route["sid"]:
        return read + patch
    if route["board"] or route["backlog"]:
        return read
    return ("POST",) if writable else ()


def _name(value):
    return escape(_text(value, required=True))


def _page(project, base, title, content, session, *, current="", manage=False, status=200):
    links = [("", "Issues"), ("/board", "Kanban"), ("/backlog", "Backlog")]
    if manage:
        links.append(("/board/limits", "WIP limits"))
    parts = [_start(title, STYLE)]
    if session:
        parts.append(session.workspace_nav())
    parts.append(f'<nav aria-label="Project"><strong>{_name(project["name"])}</strong>')
    for path, label in links:
        active = ' aria-current="page"' if path == current else ""
        parts.append(f'<a href="{base}{path}"{active}>{label}</a>')
    parts.append(f'</nav>{content}</main></body></html>')
    body = "".join(parts).encode()
    if len(body) > MAX_OUTPUT:
        raise ValueError("Excessive agile page size")
    return WikiDocument(body, "html", None, FORM_POLICY, status)


def _form(path, session, token=None):
    opening = (f'<form class="actions" action="{path}" method="post">' if token else
               f'<form method="post" action="{path}">')
    if session:
        opening += f'<input type="hidden" name="authenticity_token" value="{session.form_token(path)}">'
    if token:
        opening += ('<input type="hidden" name="_method" value="patch">'
                    f'<input type="hidden" name="revision" value="{token}">')
    return opening


def _statuses(db, pid):
    return _rows(db, """SELECT s.id,s.name,s.is_closed,l.maximum_issues FROM issue_statuses s
                       LEFT JOIN issue_board_limits l ON l.issue_status_id=s.id AND l.project_id=?
                       ORDER BY s.position,s.id""", (pid,))


def _work(db, access, pid, board, selected, page, page_size=PAGE_SIZE, *, ids_only=False):
    visible, args = access.visible()
    source = """ FROM issues i JOIN issue_statuses st ON i.status_id=st.id
        LEFT JOIN issue_sprint_assignments a ON a.issue_id=i.id
        LEFT JOIN project_sprints sp ON sp.id=a.project_sprint_id AND sp.project_id=i.project_id
        WHERE i.project_id=? AND """ + visible
    args = [pid, *args]
    wip = {}
    if board:
        # The counts span all visible issues, even when cards are filtered by sprint.
        if not ids_only:
            wip = dict(db.execute("SELECT i.status_id,count(*)" + source + " GROUP BY i.status_id", args))
        group = "i.status_id"
        if selected == "unassigned":
            source += " AND sp.id IS NULL"
        elif selected:
            source += " AND sp.id=?"
            args.append(int(selected))
    else:
        source += " AND (st.is_closed=FALSE OR sp.id IS NOT NULL)"
        group = "sp.id"
    ordered = source + " ORDER BY i.id DESC LIMIT ? OFFSET ?"
    window = (*args, page_size, (page - 1) * page_size)
    if ids_only:
        return {row[0] for row in db.execute("SELECT i.id" + ordered, window)}
    totals = wip if board and not selected else dict(db.execute(
        f"SELECT {group},count(*)" + source + f" GROUP BY {group}", args))
    items = defaultdict(list)
    rows = db.execute("""SELECT i.id,i.subject,i.status_id,i.tracker_id,i.author_id,i.project_id,
        st.name AS status_name,st.is_closed,sp.id AS sprint_id,sp.name AS sprint_name,sp.state AS sprint_state"""
                      + ordered, window)
    for issue in rows:
        items[issue["status_id" if board else "sprint_id"]].append(issue)
    return items, totals, wip


def _pager(path, total, page, selected, page_size=PAGE_SIZE):
    start = (page - 1) * page_size
    if page > 1 and start >= total:
        raise ProjectNotFound
    if total <= page_size:
        return ""
    links = []
    for target, label in ((page - 1, "Previous"), (page + 1, "Next")):
        if 0 <= (target - 1) * page_size < total:
            params = {"page": target}
            if selected:
                params["sprint"] = selected
            links.append(f'<a href="{path}?{escape(urlencode(params))}">{label}</a>')
    return (f'<nav class="pager" aria-label="Pages">{start + 1}–{min(total, start + page_size)} of {total}'
            f'{"".join(links)}</nav>')


def _card_url(base, iid, page, selected, *, move=False):
    params = {}
    if page > 1:
        params["page"] = page
    if selected:
        params["sprint"] = selected
    if move:
        params["move"] = iid
    query = "?" + urlencode(params) if params else ""
    return f"{base}/board{query}#card-{iid}"


def _card_revision(issue, token=None):
    return revision(token, issue["project_id"], issue["id"], issue["status_id"], issue["lock_version"])


def _move_form(db, access, base, iid, page, selected, session):
    _, _, issue = issue_source(db, access.caller, iid)
    fields = controls(db, access, issue, False, False, requested={"status_id"})
    options = {str(k): v for k, v in fields.get("status_id", {}).items() if k != issue["status_id"]}
    cancel = escape(_card_url(base, iid, page, selected))
    if not options:
        return f'<p class="notice">No available transitions. <a href="{cancel}">Cancel</a></p>'
    return (_form(f"{base}/board/{iid}/status", session, _card_revision(issue))
            + f'<input type="hidden" name="page" value="{page}">'
            + f'<input type="hidden" name="sprint" value="{escape(selected)}">'
            + _select("status_id", f"Move #{iid} to", options, "")
            + f'<button>Move</button><a href="{cancel}">Cancel</a></form>')


def _move_card(db, storage, caller, project, base, iid, form, page, session):
    _, access, issue = issue_source(db, caller, iid)
    pid = project["id"]
    if issue["project_id"] != pid or not editable(access, issue):
        raise ProjectUnavailable
    selected = form["sprint"]
    if selected and selected != "unassigned":
        identifier(selected)
    target = identifier(form["status_id"])
    try:
        _card_revision(issue, form["revision"])
        if iid not in _work(db, access, pid, True, selected, page, ids_only=True):
            raise StaleField
        if target == issue["status_id"]:
            raise InvalidProjectQuery
        attrs = {"status_id": target, "lock_version": issue["lock_version"]}
        result = apply_update(db, storage, caller, project, access, issue, attrs, b"en", "json", editor=True)
        if result.status == 204:
            return WriteResponse(303, location=_card_url(base, iid, page, selected).encode("ascii"))
        if result.status != 422:
            return result
        message = " ".join(json.loads(result.body)["errors"])
        status = 422
    except StaleField:
        message = "The issue or board changed. Reload the board before moving this issue."
        status = 409
    content = (f'<h1>Cannot move #{iid}</h1><p role="alert">{escape(message)}</p>'
               f'<div class="actions"><a href="{base}/board">Reload board</a>'
               f'<a href="/issues/{iid}/edit">Edit issue</a></div>')
    return _page(project, base, "Cannot move issue", content, session, status=status)


def _board(db, project, access, base, sprints, selected, page, manage, editor, session, writable, move):
    pid = project["id"]
    options = {"": "All issues", "unassigned": "Unassigned"}
    options.update({str(sid): s["name"] for sid, s in sprints.items()})
    if selected not in options:
        raise ProjectNotFound
    groups, counts, wip = _work(db, access, pid, True, selected, page)
    if move and not any(row["id"] == move for rows in groups.values() for row in rows):
        raise ProjectNotFound
    total = sum(counts.values())
    parts = [f'<h1>Kanban</h1><div class="filters"><p>Issues: {total} · Newest first</p>',
             f'<form class="actions" action="{base}/board" method="get">',
             _select("sprint", "Sprint ", options, selected), '<button>Apply</button></form></div>',
             '<div class="lanes" role="region" aria-label="Status columns" tabindex="0">']
    for status in _statuses(db, pid):
        key = _id(status["id"])
        count, used = counts.get(key, 0), wip.get(key, 0)
        limit = status["maximum_issues"]
        excess = limit and used > limit
        kind = " done" if status["is_closed"] else ""
        if excess:
            kind += " excess"
        parts.append(f'<section class="lane{kind}" data-status="{key}" aria-labelledby="status-{key}">'
                     f'<div class="row"><h2 id="status-{key}">{_name(status["name"])}</h2>'
                     f'<span class="badge">{count}</span></div>')
        if limit:
            parts.append(f'<p>Project WIP · {used} / {_id(limit)}</p>')
        if excess:
            parts.append('<p role="status">Above WIP limit</p>')
        parts.append("<ul>")
        for issue in groups[key]:
            iid = _id(issue["id"])
            sprint = _name(issue["sprint_name"]) if issue["sprint_id"] else "Unassigned"
            edit = f'<a href="/issues/{iid}/edit">Edit issue</a>' if editor and can_edit(access, issue) else ""
            actions = ""
            if editor and writable and editable(access, issue):
                if move == iid:
                    actions = _move_form(db, access, base, iid, page, selected, session)
                else:
                    path = _card_url(base, iid, page, selected, move=True)
                    edit += f'<a class="action" href="{escape(path)}" aria-label="Move issue #{iid}">Move</a>'
            parts.append(f'<li class="card" data-issue="{iid}" id="card-{iid}"><a href="/issues/{iid}">'
                         f'<small>#{iid}</small>{_name(issue["subject"])}</a>'
                         f'<div class="row"><small>{sprint}</small>{edit}</div>{actions}</li>')
        parts.append("</ul>" + _notice(count, groups[key]) + "</section>")
    parts.append("</div>" + _pager(base + "/board", total, page, selected))
    return _page(project, base, "Kanban", "".join(parts), session, current="/board", manage=manage)


def _notice(count, items):
    if not count:
        return '<p class="notice">No issues</p>'
    if count > len(items):
        return '<p class="notice">More issues on other pages</p>'
    return ""


def _summary(base, sprint, manage, writable, session, *, history=False):
    sid, state = _id(sprint["id"]), sprint["state"]
    name = _name(sprint["name"])
    path = f"{base}/sprints/{sid}"
    parts = [f'<div class="row"><span class="state {escape(state)}">{_name(state.capitalize())}</span>'
             f'<p>{_date(sprint["starts_on"])} – {_date(sprint["ends_on"])}</p></div>',
             f'<div class="actions"><a href="{base}/board?sprint={sid}">Board</a>']
    if manage and not history:
        parts.append(f'<a href="{path}">History</a>')
    if manage and writable:
        if state != "closed":
            parts.append(f'<a href="{path}/edit">Edit sprint</a>')
        for action, (expected, _, _) in TRANSITIONS.items():
            if state == expected:
                label = action.capitalize()
                parts.append(_form(path + "/" + action, session, sprint_revision(sprint)) +
                             f'<button aria-label="{label} {name}">{label}</button></form>')
    return "".join(parts) + "</div>"


def _backlog(db, project, access, base, sprints, page, manage, writable, session):
    pid = project["id"]
    options = {"": "Unassigned"}
    page_size = PAGE_SIZE
    if writable:
        options.update({str(key): s["name"] for key, s in sprints.items() if s["state"] != "closed"})
        # Reserve most of the response for sprint panels, issue text and controls.
        menu_bytes = len(_select("project_sprint_id", "Sprint for #", options, "").encode()) + 20
        page_size = max(1, min(PAGE_SIZE, MAX_OUTPUT // 4 // menu_bytes))
    groups, counts, _ = _work(db, access, pid, False, "", page, page_size)
    total = sum(counts.values())
    parts = ['<div class="row"><h1>Scrum backlog</h1>']
    if manage and writable:
        parts.append(f'<a class="action primary" href="{base}/sprints/new">New sprint</a>')
    parts.append(f'</div><p>Issues: {total} · Open work and assigned issues</p>')
    for sid, sprint in {None: None, **sprints}.items():
        count = counts.get(sid, 0)
        name = _name(sprint["name"]) if sprint else "Unassigned"
        key = sid or "unassigned"
        parts.append(f'<section class="panel" data-sprint="{key}" aria-labelledby="sprint-{key}">'
                     f'<h2 id="sprint-{key}">{name} <span class="badge">{count}</span></h2>')
        if sprint:
            parts.append(_summary(base, sprint, manage, writable, session))
        parts.append("<ul>")
        for issue in groups[sid]:
            iid = _id(issue["id"])
            parts.append(f'<li class="entry" data-issue="{iid}"><div><a href="/issues/{iid}">'
                         f'#{iid} {_name(issue["subject"])}</a><small>{_name(issue["status_name"])}</small></div>')
            if writable and not issue["is_closed"] and issue["sprint_state"] != "closed" and editable(access, issue):
                select = _select("project_sprint_id", f"Sprint for #{iid} ", options, str(sid or ""))
                parts.append(_form(f"{base}/{iid}/sprint", session, revision(None, pid, iid, sid)) +
                             select + f'<button aria-label="Save sprint for #{iid}">Save</button></form>')
            parts.append("</li>")
        parts.append("</ul>" + _notice(count, groups[sid]) + "</section>")
    parts.append(_pager(base + "/backlog", total, page, "", page_size))
    return _page(project, base, "Scrum backlog", "".join(parts), session, current="/backlog", manage=manage)


def _limits(project, base, statuses, writable, session, *, invalid=None, submitted="", error=""):
    parts = ['<div class="narrow"><h1>WIP limits</h1>',
             '<p>Limits apply to the entire project, including private issues. Leave blank for no limit.</p>']
    for status in statuses:
        key, name, limit = _id(status["id"]), _name(status["name"]), status["maximum_issues"]
        parts.append(f'<section class="panel"><h2>{name}</h2>')
        if key == invalid:
            parts.append(f'<p role="alert">{escape(error)}</p>')
        if writable:
            path = f"{base}/board/limits/{key}"
            value = escape(submitted) if key == invalid else str(_id(limit)) if limit is not None else ""
            parts.append(_form(path, session, revision(None, project["id"], key, limit)) +
                         f'<label>Maximum issues <input name="maximum_issues" type="number" min="1" max="10000" '
                         f'aria-label="Limit for {name}" value="{value}"></label>'
                         f'<button aria-label="Save limit for {name}">Save</button></form>')
        else:
            parts.append(f'<p>{_id(limit) if limit else "No limit"}</p>')
        parts.append("</section>")
    return _page(project, base, "WIP limits", "".join(parts) + "</div>", session, current="/board/limits",
                 manage=True, status=422 if error else 200)


def _edit(project, base, sprint, form, session, error=""):
    if sprint and sprint["state"] == "closed":
        raise ProjectUnavailable
    title = "Edit sprint" if sprint else "New sprint"
    path = base + "/sprints"
    parts = [f'<div class="narrow"><h1>{title}</h1><div class="panel">']
    if error:
        parts.append(f'<p role="alert">{escape(error)}</p>')
    if sprint:
        path += f'/{_id(sprint["id"])}'
    parts.append(_form(path, session, sprint_revision(sprint) if sprint else None))
    parts.append('<div class="stack">')
    for key, label in (("name", "Sprint name"), ("starts_on", "Start date"), ("ends_on", "End date")):
        field = f"project_sprint[{key}]"
        value = escape(form.get(field, sprint[key] if sprint else ""))
        kind = 'type="text" maxlength="100"' if key == "name" else 'type="date"'
        parts.append(f'<label>{label}<input {kind} required name="{field}" value="{value}"></label>')
    parts.append('<button>Save sprint</button></div></form></div></div>')
    return _page(project, base, title, "".join(parts), session, manage=True, status=422 if error else 200)


def _history(db, project, base, sprint, writable, session):
    sid = sprint["id"]
    title = _text(sprint["name"], required=True)
    count = db.execute("SELECT count(*) FROM project_sprint_events WHERE project_sprint_id=?", (sid,)).fetchone()[0]
    parts = [f'<div class="narrow"><h1>{escape(title)}</h1><section class="panel">',
             _summary(base, sprint, True, writable, session, history=True), '</section>',
             f'<section class="panel"><h2>Sprint history <span class="badge">{count}</span></h2>']
    if count > PAGE_SIZE:
        parts.append(f'<p>Showing the latest {PAGE_SIZE} events</p>')
    if not count:
        parts.append("<p>No events</p>")
    parts.append("<ol>")
    events = db.execute("SELECT event_type,actor_login,created_at,changes_json FROM project_sprint_events "
                        "WHERE project_sprint_id=? ORDER BY id DESC LIMIT ?", (sid, PAGE_SIZE))
    for event in events:
        parts.append(f'<li class="entry"><div><h3>{_name(event["event_type"].capitalize())}</h3>'
                     f'<p>{_name(event["actor_login"])} · {_name(event["created_at"])} UTC</p></div><dl>')
        changes = json.loads(event["changes_json"])
        if not isinstance(changes, dict) or changes.keys() - set(FIELDS):
            raise ValueError("Unknown sprint fields")
        for field, pair in changes.items():
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError("Invalid sprint change")
            old, new = (_name(v) if v else "—" for v in pair)
            parts.append(f'<dt>{field.replace("_", " ").capitalize()}</dt><dd>{old} → {new}</dd>')
        parts.append("</dl></li>")
    return _page(project, base, title, "".join(parts) + "</ol></section></div>", session, manage=True)


def agile_page(path, route, method, credential, query, headers, body, *, host, writable, editor, session=None):
    if session and (credential is not None or not session.agile):
        raise ProjectUnavailable
    operation, form = None, {}
    if method not in ("GET", "HEAD"):
        if not writable or (route["card"] and not editor):
            raise ProjectUnavailable
        operation, form = submission(route, method, headers, body, host, session=session)
    listing = route["backlog"] or (route["board"] and not route["limits"])
    if query and not listing:
        raise InvalidProjectQuery
    params = query_parameters(query, {"page", "sprint", "move"} if route["board"] else {"page"})
    move = identifier(params["move"]) if "move" in params else None
    if move and not (writable and editor):
        raise ProjectUnavailable
    page = identifier(form["page"] if route["card"] else params.get("page", "1"))
    if page > 1_000_000:
        raise InvalidProjectQuery
    try:
        source = session.snapshot(path, operation) if session else authenticated_snapshot(path, credential, operation=operation)
        with FileChanges(path, None) as storage, source as (db, caller):
            project = project_row(db, route["key"], caller)
            pid = _id(project["id"])
            access = project_access(db, caller=caller, project_id=pid)
            if pid not in access.trackers:
                raise ProjectUnavailable
            active = project["status"] == 1
            manage = active and permitted(db, caller, pid, "edit_project")
            base = f"/projects/{pid}/issues"
            if listing:
                sprints = {_id(row["id"]): row for row in _rows(
                    db, "SELECT id,project_id,name,starts_on,ends_on,state,updated_at FROM project_sprints "
                    "WHERE project_id=? ORDER BY starts_on,id", (pid,), limit=MAX_SPRINTS
                )}
                if route["board"]:
                    return _board(db, project, access, base, sprints, params.get("sprint", ""), page,
                                  manage, active and editor, session, writable, move)
                return _backlog(db, project, access, base, sprints, page, manage, active and writable, session)
            if route["card"]:
                if not operation or not active:
                    raise ProjectUnavailable
                return _move_card(db, storage, caller, project, base, identifier(route["card"]), form, page, session)
            if route["issue"]:
                if not active:
                    raise ProjectUnavailable
                return assign(db, access, pid, identifier(route["issue"]), form, base)
            if not manage:
                raise ProjectUnavailable
            if route["limits"]:
                statuses = _statuses(db, pid)
                if not operation:
                    return _limits(project, base, statuses, writable, session)
                key = identifier(route["status"])
                if not any(s["id"] == key for s in statuses):
                    raise ProjectNotFound
                try:
                    return save_limit(db, pid, key, form, base)
                except FormError as error:
                    return _limits(project, base, statuses, writable, session, invalid=key,
                                   submitted=form["maximum_issues"], error=str(error))
            sprint = None
            if route["sid"]:
                sprint = db.execute("SELECT * FROM project_sprints WHERE id=? AND project_id=?",
                                    (identifier(route["sid"]), pid)).fetchone()
                if not sprint:
                    raise ProjectNotFound
            if operation:
                try:
                    return save_sprint(db, caller, pid, sprint, route["action"], form, base)
                except FormError as error:
                    return _edit(project, base, sprint, form, session, str(error))
            if route["new"] or route["action"] == "edit":
                return _edit(project, base, sprint, form, session)
            return _history(db, project, base, sprint, writable, session)
    except StaleField:
        return WriteResponse(409)
