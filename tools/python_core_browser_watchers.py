# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared browser watcher lists, candidate searches and issue watcher actions."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from html import escape
from urllib.parse import parse_qsl, urlencode

from python_catalog import WriteOperation
from python_core_auth import Caller
from python_core_field_forms import revision
from python_core_group_admin import _user_order
from python_core_issue_bulk_form import page, token_input
from python_core_issue_includes import _rows
from python_core_issue_updates import visible_source
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, assignees, query_parameters
from python_core_text import like_literal
from python_core_time_html import _hidden
from python_core_users import principal_scope
from python_core_watchers import MAX_USERS, eligible_watcher, insert_watcher, remove_watcher, watcher_visible
from python_core_wiki_render import _start
from python_core_workflow_forms import form, project_action
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

WATCHER_FORM = re.compile(r"/issues/(?P<issue>[1-9][0-9]{0,18})/watchers(?:/(?P<user>me|[1-9][0-9]{0,18}))?")
STYLE = """
nav,.filters,li,.choice{display:flex;align-items:center;gap:.75rem;flex-wrap:wrap}
.filters{padding:1rem;background:#f2f7fa;border-radius:.5rem;margin-bottom:1rem}
.filters label{display:grid;gap:.4rem;max-width:100%;flex:1 1 15rem}
input,button{box-sizing:border-box;font:inherit;border-radius:.4rem;min-width:0;max-width:100%;
padding:.5rem .7rem;border:1px solid #8098ae}
button{cursor:pointer;color:white;background:#115b54;border:0;font-weight:600}
ul{list-style:none;padding:0}li,.choice{padding:.6rem 0;border-bottom:1px solid #d8e3ec;overflow-wrap:anywhere}
li{justify-content:space-between}li button{background:#fbe7df;color:#893614}
fieldset{min-width:0;margin:1rem 0;border:1px solid #d8e3ec;border-radius:.5rem}
.choice{cursor:pointer}input[type=checkbox]{width:1.2rem;height:1.2rem;accent-color:#115b54}
:focus-visible{outline:3px solid #2671ad;outline-offset:2px}[role=alert],.warning{color:#933c1b}
"""


@dataclass(frozen=True)
class Watchers:
    view: bool
    add: bool
    remove: bool
    watching: bool
    number: int
    total: int
    members: tuple[tuple[int, int, str], ...]

    def form(self, url, version, session, verb="post"):
        hidden = _hidden("watcher_page", self.number) if self.number > 1 else ""
        action = project_action(url, verb, version)
        return form(escape(url), version, verb) + token_input(session, action) + hidden

    def pages(self, url):
        links = []
        for label, number in (("Previous watchers", self.number - 1), ("Next watchers", self.number + 1)):
            if 0 < number and (number - 1) * MAX_USERS < self.total:
                href = url + ("&" if "?" in url else "?") + f"watcher_page={number}#watchers"
                links.append(f'<a href="{escape(href)}">{label}</a>')
        return " ".join(links)

    def names(self, db):
        return _names(db, {uid: kind for _, uid, kind in self.members})

    def version(self, uid, iid, pid):
        return revision(None, "issue-watchers", uid, iid, pid, self)


def watcher_page(raw):
    if not re.fullmatch("[1-9][0-9]{0,8}", raw):
        raise InvalidProjectQuery
    return int(raw)


def _state(db, access, iid, pid, number=1):
    return watcher_state(db, "Issue", iid, access.uid, number, view=access.permits(pid, "view_issue_watchers"),
                         add=access.permits(pid, "add_issue_watchers"), remove=access.permits(pid, "delete_issue_watchers"))


def watcher_state(db, kind, rid, uid, number, *, view, add, remove):
    # When the list is private, other subscriptions must not affect the form revision.
    if not view and number != 1:
        raise ProjectUnavailable
    scope = """FROM watchers w JOIN users u ON u.id=w.user_id
               WHERE w.watchable_type=? AND w.watchable_id=? AND (? OR w.user_id=?)"""
    args = (kind, rid, view, uid)
    total, watching = db.execute("SELECT count(*),max(CASE WHEN w.user_id=? THEN 1 ELSE 0 END) " + scope,
                                 (uid, *args)).fetchone()
    rows = db.execute(f"""SELECT w.id,w.user_id,u.type {scope}
        ORDER BY u.type DESC,{_user_order(db)},w.id LIMIT ? OFFSET ?
    """, (*args, MAX_USERS, (number - 1) * MAX_USERS)).fetchall()
    members = tuple((row["id"], row["user_id"], row["type"]) for row in rows)
    return Watchers(view, add, view and remove, bool(watching), number, total, members)


def _names(db, principals):
    names = assignees(db, set(principals))
    labels = {uid: names[uid]["name"] + (" (group)" if kind == "Group" else "") for uid, kind in principals.items()}
    return labels.items()


def _status(state):
    return "You are watching this issue." if state.watching else "You are not watching this issue."


def watcher_panel(db, access, issue, mode, query):
    iid, pid = issue["id"], issue["project"]["id"]
    params = query_parameters(query, {"watcher_page"})
    state = _state(db, access, iid, pid, watcher_page(params.get("watcher_page", "1")))
    parts = [f'<section id="watchers"><h2>Watchers</h2><p>{_status(state)}</p>']
    if state.view:
        items = "".join(f"<li>{escape(name)}</li>" for _, name in state.names(db))
        parts.append(f"<ul>{items}</ul>" if items else "<p>No watchers on this page.</p>")
        parts.append(state.pages(f"/issues/{iid}"))
    if mode == "edit" and db.execute("SELECT 1 FROM projects WHERE id=? AND status=1", (pid,)).fetchone():
        suffix = f"?watcher_page={state.number}" if state.number > 1 else ""
        parts.append(f' <a href="/issues/{iid}/watchers{suffix}">Manage watchers</a>')
    return "".join(parts) + "</section>"


@dataclass(frozen=True)
class Directory:
    kind: str
    rid: int
    pid: int
    caller: Caller
    view_members: bool
    visible: Callable[[Caller], bool]
    editor: str
    action: str

    def removal(self, uid):
        return self.action + (f"&user_id={uid}" if "?" in self.action else f"/{uid}")


def watcher_picker(db, directory, state, version, session, params, *, fragment=False):
    term = params.get("q", "").strip()
    if len(term) > 100 or "\0" in term or not re.fullmatch("[0-9]{1,9}", params.get("offset", "0")):
        raise InvalidProjectQuery
    offset = int(params.get("offset", "0"))
    path, _, query = directory.editor.partition("?")
    # GET replaces the action query. Carry the target in hidden fields.
    hidden = "".join(_hidden(key, value) for key, value in parse_qsl(query))
    parts = ["<h2>Add watchers</h2>",
             f'<form class="filters" method="get" action="{escape(path)}">{hidden}',
             '<label>Search users and groups by name',
             f'<input type="search" name="q" value="{escape(term)}"></label>',
             f'<button>Apply</button><a href="{escape(directory.editor)}">Reset</a></form>']
    visible, values = principal_scope(db, directory.caller)
    where = ["u.status=1", "u.type IN ('User','Group')", f"({visible})", "u.id<>?"]
    args = [*values, directory.caller.uid]
    if term:
        for word in term.split():
            where.append("(u.firstname LIKE ? ESCAPE '\\' OR u.lastname LIKE ? ESCAPE '\\')")
            args.extend(["%" + like_literal(word) + "%"] * 2)
    elif directory.view_members:
        where.append("EXISTS (SELECT 1 FROM members m WHERE m.project_id=? AND m.user_id=u.id)")
        args.append(directory.pid)
    else:
        return "" if fragment else "".join(parts)
    if state.view:
        where.append("NOT EXISTS (SELECT 1 FROM watchers w WHERE w.watchable_type=? "
                     "AND w.watchable_id=? AND w.user_id=u.id)")
        args.extend((directory.kind, directory.rid))
    # Page before checking individual visibility to bound the number of policy lookups.
    rows = db.execute(f"""
        SELECT u.id,u.type,u.admin FROM users u WHERE {" AND ".join(where)}
        ORDER BY u.type DESC,{_user_order(db)} LIMIT ? OFFSET ?
    """, (*args, MAX_USERS + 1, offset)).fetchall()
    choices = {row["id"]: row["type"] for row in rows[:MAX_USERS]
               if row["type"] == "Group" or directory.visible(Caller(row, None))}
    boxes = "".join(f'<label class="choice"><input type="checkbox" name="watcher[user_ids][]" '
                    f'value="{uid}">{escape(name)}</label>' for uid, name in _names(db, choices))
    if fragment:
        return boxes
    if choices:
        parts.extend([state.form(directory.action, version, session), "<fieldset><legend>Select watchers</legend>",
                      boxes, "</fieldset><button>Add selected watchers</button></form>"])
    else:
        parts.append("<p>No eligible matches on this page.</p>")
    for label, start in (("Previous", max(0, offset - MAX_USERS)), ("Next", offset + MAX_USERS)):
        if start < offset or start > offset and len(rows) > MAX_USERS:
            target = urlencode({"q": term, "offset": start})
            href = directory.editor + ("&" if query else "?") + target
            parts.append(f'<a href="{escape(href)}">{label}</a> ')
    return "".join(parts)


def _heading(session, iid):
    return [_start(f"Watchers · #{iid}", STYLE), session.workspace_nav(),
            f'<h1>Watchers · #{iid}</h1><a href="/issues/{iid}#watchers">Back to issue #{iid}</a>']


def _editor(db, access, pid, iid, state, url, version, session, params):
    if params and not state.add:
        raise ProjectUnavailable
    parts = _heading(session, iid)
    verb, label = ("delete", "Unwatch") if state.watching else ("post", "Watch")
    parts.append(f"<p>{_status(state)}</p>" + state.form(url + "/me", version, session, verb)
                 + f"<button>{label}</button></form>")
    directory = Directory("Issue", iid, pid, access.caller, access.permits(pid, "view_members"),
                          lambda user: watcher_visible(db, iid, user), url, url)
    return watcher_directory(db, directory, state, version, session, params, parts, "issue")


def watcher_directory(db, directory, state, version, session, params, parts, label):
    if state.view:
        names = state.names(db)
        ids = [uid for _, uid, kind in state.members if kind == "User"]
        marks = ",".join("?" for _ in ids) or "NULL"
        users = _rows(db, f"SELECT id,status,admin FROM users WHERE id IN ({marks})", tuple(ids))
        unavailable = {row["id"] for row in users
                       if row["status"] != 1 or not directory.visible(Caller(row, None))}
        parts.append(f'<h2 id="watchers">Current watchers ({state.total})</h2><ul>')
        for uid, name in names:
            warning = f' <span class="warning">Cannot view this {label}</span>' if uid in unavailable else ""
            parts.append(f"<li><span>{escape(name)}{warning}</span>")
            if state.remove and uid != directory.caller.uid:
                parts.append(state.form(directory.removal(uid), version, session, "delete")
                             + f'<button aria-label="Remove {escape(name)}">Remove</button></form>')
            parts.append("</li>")
        parts.append("</ul>" + state.pages(directory.editor))
    if state.add:
        parts.append(watcher_picker(db, directory, state, version, session, params))
    return page(parts)


def watcher_submission(session, url, user, headers, body, method="POST"):
    check_form_request(headers, session.host)
    pairs = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list,
                        max_form_fields=MAX_USERS + 3)
    key = "watcher[user_ids][]"
    fields = unique_fields([(k, v) for k, v in pairs if k != key])
    targets = [identifier(v) for k, v in pairs if k == key]
    number = watcher_page(fields.pop("watcher_page", "1"))
    version = fields.pop("revision", "")
    verb = "delete" if method == "DELETE" else "post"
    if method == "POST" and fields.get("_method") == "delete":
        verb = fields.pop("_method")
    if fields.keys() != {"authenticity_token"} or len(targets) > MAX_USERS:
        raise InvalidProjectQuery
    if (user and targets) or (not user and verb != "post") or (user and user != "me" and verb != "delete"):
        raise InvalidProjectQuery
    session.check_form_token(project_action(url, verb, version), fields["authenticity_token"])
    operation = WriteOperation.REMOVE_WATCHER if verb == "delete" else WriteOperation.ADD_WATCHER
    return version, operation, number, list(dict.fromkeys(targets))


def watcher_request(path, session, route, method, query, headers, body):
    iid = identifier(route["issue"])
    url = f"/issues/{iid}/watchers"
    user = route["user"]
    submitted = operation = None
    params = query_parameters(query, {"q", "offset", "watcher_page"})
    number = watcher_page(params.pop("watcher_page", "1"))
    if method == "POST":
        if query:
            raise InvalidProjectQuery
        submitted, operation, number, targets = watcher_submission(session, route.string, user, headers, body)
    elif user or method not in ("GET", "HEAD"):
        raise InvalidProjectQuery
    with session.snapshot(path, operation) as (db, caller):
        project, access, _ = visible_source(db, caller, iid)
        if project["status"] != 1:
            raise ProjectUnavailable
        pid = project["id"]
        state = _state(db, access, iid, pid, number)
        version = state.version(caller.uid, iid, pid)
        if submitted is None:
            return _editor(db, access, pid, iid, state, url, version, session, params)
        if (not user and not state.add) or (user and user != "me" and not state.remove):
            raise ProjectUnavailable
        if submitted != version:
            return page(_heading(session, iid) + ['<p role="alert">Watchers changed. No changes were saved.</p>',
                        f'<a href="{url}">Reload watchers</a>'], 409)
        if user == "me":
            if state.watching != (operation is WriteOperation.REMOVE_WATCHER):
                raise InvalidProjectQuery
            if state.watching:
                remove_watcher(db, iid, caller.uid)
            else:
                insert_watcher(db, iid, caller.uid)
        elif user:
            uid = identifier(user)
            if uid == caller.uid or uid not in {member[1] for member in state.members}:
                raise ProjectUnavailable
            remove_watcher(db, iid, uid)
        else:
            if not targets:
                return page(_heading(session, iid) + ['<p role="alert">Select at least one watcher.</p>',
                            f'<a href="{url}">Choose watchers</a>'], 422)
            if any(uid == caller.uid or not eligible_watcher(db, iid, caller, uid) for uid in targets):
                raise ProjectUnavailable
            for uid in targets:
                insert_watcher(db, iid, uid)
    return WriteResponse(302, location=f"/issues/{iid}#watchers".encode())
