# SPDX-License-Identifier: GPL-2.0-or-later
"""Administrative project lists and status changes in the standalone core."""

from datetime import UTC, datetime
from html import escape
import json
import re

from python_catalog import WriteOperation
from python_core_activity import base
from python_core_auth import authenticated_snapshot
from python_core_field_forms import related
from python_core_issue_bulk_form import page
from python_core_project_copy import copy_project
from python_core_project_directory import CSS, _filters, _list, _navigation, _table
from python_core_project_lifecycle import status_form, status_token
from python_core_project_query import directory, parameters
from python_core_project_tree import ProjectTree, permitted
from python_core_project_writes import _transition
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, project_row, visible_project
from python_core_search import PROJECT_KEY
from python_core_wiki_render import _start
from python_core_writes import WriteResponse, check_form_request, decode_body, unique_fields

INDEX = "/admin/projects"
MANAGEMENT = re.compile(rf"{INDEX}|/projects/(?P<key>{PROJECT_KEY})/(?P<action>copy|archive|unarchive|close|reopen)")
ACTIONS = {1: ("close", "archive"), 5: ("reopen", "archive"), 9: ("unarchive",), 10: ()}
STYLE = CSS + """
.directory td>a+a{margin-inline-start:.8rem}.directory form{margin:.6rem 0}.directory details{min-width:10rem}
.directory summary{cursor:pointer}.directory button{margin-top:.4rem}
"""


def _actions(row, caller, snapshot, enabled):
    parts = []
    if row["status"] in (1, 5) and "settings" in enabled:
        parts.append(f'<a href="{base(row)}/settings">Settings</a>')
    if snapshot and row["status"] != 10:
        parts.append(f'<a href="{base(row)}/copy">Copy</a>')
        if "deletion" in enabled:
            parts += [f'<a href="{base(row)}/destroy">Delete</a>',
                      f'<label><input type="checkbox" name="ids[]" value="{row["id"]}" form="bulk-delete">'
                      f'Select {escape(row["name"])}</label>']
        for action in ACTIONS[row["status"]]:
            parts.append(status_form(row, caller, action, snapshot))
    return "".join(parts)


def _index(db, caller, query, enabled):
    params = parameters(query, False)
    if "jump" in params:
        raise InvalidProjectQuery
    settings = dict(db.execute("SELECT name,value FROM settings WHERE name='project_list_defaults'"))
    result = directory(db, caller, params, None, settings, admin=True)
    title = result.saved["name"] if result.saved else "Manage projects"
    parts = [_start(title, STYLE), f'<header><h1>{escape(title)}</h1><span class="count">{result.total} projects</span>']
    if "directory" in enabled:
        parts.append('<a href="/projects">Projects</a>')
        if "creation" in enabled:
            parts.append('<a href="/projects/new">New project</a>')
    parts.append("</header>")
    if result.saved and result.saved["description"]:
        parts.append(f'<p>{escape(result.saved["description"])}</p>')
    if result.queries:
        parts.append('<nav class="saved" aria-label="Saved administrative queries">')
        for qid, label in result.queries.items():
            parts.append(f'<a href="{INDEX}?query_id={qid}">{escape(label)}</a>')
        parts.append("</nav>")
    parts.append(_filters(result, params, admin=True))
    links = {k: v for k, v in params.items() if k != "page"}
    if result.rows:
        snapshot = related(ProjectTree(db).rows.values()) if "creation" in enabled else None
        if snapshot and "deletion" in enabled:
            parts.append('<form id="bulk-delete" method="post" action="/projects/bulk_destroy">'
                         '<input type="hidden" name="_method" value="delete">'
                         '<button>Review selected projects for deletion</button></form>')
        actions = {r["id"]: _actions(r, caller, snapshot, enabled) for r in result.rows}
        parts.append(_list(result, enabled, _table(db, caller, result), links, path=INDEX, actions=actions))
    else:
        parts.append("<p>No projects to display.</p>")
    if result.total > result.limit or result.page > 1:
        parts.append(_navigation(result, links, INDEX))
    return page(parts)


def _error(status, messages, url):
    parts = [_start("Project status", STYLE), "<h1>Project status</h1>"]
    parts.extend(f'<p role="alert">{escape(message)}</p>' for message in messages)
    parts.append(f'<a href="{escape(url)}">Review projects</a>')
    return page(parts, status)


def project_management(path, credential, route, method, query, language, headers, host, body, enabled, *, files=None):
    action = route["action"]
    if action == "copy":
        return copy_project(path, credential, route["key"], method, query, language, headers, host, body, enabled, files=files)
    if action:
        if "creation" not in enabled:
            raise ProjectUnavailable
        check_form_request(headers, host)
        params = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields)
        if query or params.keys() != {"revision"}:
            raise InvalidProjectQuery
    operation = WriteOperation.PROJECT_STATUS if action else None
    with authenticated_snapshot(path, credential, operation=operation) as (db, caller):
        if caller.admin:
            if not action:
                return _index(db, caller, query, enabled)
            pid = project_row(db, route["key"], caller)["id"]
            url = INDEX + "?set_filter=1&f%5B%5D="
        else:
            if action not in ("close", "reopen") or not caller.permits_scope("view_project"):
                raise ProjectUnavailable
            project = visible_project(db, route["key"], caller)
            pid = project["id"]
            if not permitted(db, caller, pid, "close_project"):
                raise ProjectUnavailable
            url = base(project)
        tree = ProjectTree(db)
        rows = tree.rows.values() if caller.admin else tree.subtree(pid)
        token = status_token(caller, pid, action, related(rows))
        if params["revision"] != token or action not in ACTIONS[tree.rows[pid]["status"]]:
            return _error(409, ["Projects changed. Reload the list and review the action."], url)
        stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
        result = _transition(db, tree, pid, action, caller, language, "json", stamp)
        if result.status == 422:
            return _error(422, json.loads(result.body)["errors"], url)
        return WriteResponse(302, location=url.encode())
