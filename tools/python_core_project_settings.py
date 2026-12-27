# SPDX-License-Identifier: GPL-2.0-or-later
"""Standalone project information and issue tracking settings."""

import json
import re
from datetime import UTC, datetime
from hashlib import sha256
from html import escape

from python_catalog import MAX_ROWS, WriteOperation
from python_core_group_admin import STYLE
from python_core_issue_bulk_form import page, token_input
from python_core_issue_fields import check_custom, custom_html
from python_core_issue_list import _select
from python_core_issues import editor_snapshot
from python_core_membership_writes import bounded_rows
from python_core_workflow_forms import project_action
from python_core_project_tree import ProjectTree, permitted
from python_core_project_writes import DEFAULT_MODULES, LINKS, RESTRICTED, _flag, _parent_allowed, _save
from python_core_projects import (
    VERSION_SHARING, InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, assignees, permissions_for, project_roles,
    project_row, project_visibility, query_parameters,
)
from python_core_time_html import _hidden
from python_core_time_policy import local_day
from python_core_user_editor import principal_controls
from python_core_wiki_render import _start
from python_core_write_fields import _form
from python_core_writes import WriteResponse, check_form_request, decode_body, unique_fields

PROJECT_SETTINGS = re.compile(
    r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})(?P<view>/edit|/settings(?:/(?P<tab>info|issues))?)?"
)
READ = ("GET", "HEAD")


def _current(db, pid, key):
    table, column = LINKS[key]
    return [str(row[0]) for row in bounded_rows(db, f"SELECT {column} FROM {table} WHERE project_id=? ORDER BY {column}",
                                               (pid,), MAX_ROWS)]


def _defaults(db, caller, pid):
    visible, args = project_visibility("owner", caller)
    versions = bounded_rows(db, f"""
        SELECT v.id,v.name FROM versions v JOIN projects owner ON owner.id=v.project_id
        JOIN projects target ON target.id=? WHERE v.status='open' AND owner.status IN (1,5) AND {visible}
    """ + VERSION_SHARING + " ORDER BY v.effective_date,v.name,v.id", (pid, *args), MAX_ROWS)
    queries = bounded_rows(db, """
        SELECT id,name FROM queries WHERE type='IssueQuery' AND visibility=2 AND (project_id IS NULL OR project_id=?)
        ORDER BY name,id
    """, (pid,), MAX_ROWS)
    options = {
        "default_version_id": ("Default version", {str(i): name for i, name in versions}),
        "default_issue_query_id": ("Default issue query", {str(i): name for i, name in queries}),
    }
    if caller.permits_scope("view_members"):
        options["default_assigned_to_id"] = ("Default assignee", assignable_members(db, pid))
    return options


def assignable_members(db, pid):
    rows = bounded_rows(db, """
        SELECT u.id FROM users u WHERE u.status=1 AND EXISTS (
            SELECT 1 FROM members m JOIN member_roles mr ON mr.member_id=m.id
            JOIN roles r ON r.id=mr.role_id
            WHERE m.user_id=u.id AND m.project_id=? AND r.assignable=TRUE
        ) AND (u.type='User' OR
        (u.type='Group' AND EXISTS (SELECT 1 FROM settings WHERE name='issue_group_assignment' AND value='1')))
        ORDER BY u.type DESC,u.lastname,u.firstname,u.id
    """, (pid,), MAX_ROWS)
    names = assignees(db, {r[0] for r in rows})
    return {str(i): names[i]["name"] for i, in rows}



def parent_choices(db, caller, tree, project=None):
    pid = project["id"] if project else None
    parents = {}
    if _parent_allowed(db, caller, tree, pid, None):
        parents[""] = "No parent"
    allowed = set()
    if not caller.admin and caller.permits_scope("add_subprojects") and caller.permits_scope("view_project"):
        grants = bounded_rows(db, """
            SELECT DISTINCT m.project_id,r.permissions FROM members m JOIN member_roles mr ON mr.member_id=m.id
            JOIN roles r ON r.id=mr.role_id WHERE m.user_id=? AND r.builtin=0
        """, (caller.uid,))
        allowed = {r["project_id"] for r in grants if "add_subprojects" in permissions_for([r])}
    for key, row in tree.rows.items():
        if project and project["lft"] <= row["lft"] <= project["rgt"]:
            continue
        if row["status"] == 1 and (caller.admin or key in allowed):
            parents[str(key)] = row["name"]
    return parents


def _information(db, caller, project, tree, today):
    pid = project["id"]
    parents = parent_choices(db, caller, tree, project)
    options = {}
    if parents and str(project["parent_id"] or "") in parents:
        options["parent_id"] = ("Parent project", parents)
    for key, title in (("is_public", "Public"), ("inherit_members", "Inherit members")):
        if permitted(db, caller, pid, RESTRICTED[key]):
            if key == "inherit_members" and project["parent_id"] and not project_row(db, str(pid), caller)["parent_id"]:
                continue
            options[key] = (title, {"1": "Yes", "0": "No"})
    lists = {}
    if permitted(db, caller, pid, "select_project_modules"):
        lists["enabled_module_names"] = ("Modules", {m: m.replace("_", " ").capitalize() for m in DEFAULT_MODULES})
    roles = None if caller.admin else {r["id"] for r in project_roles(db, [pid], caller)[pid]}
    controls = principal_controls(db, pid, today, "Project", visible_roles=roles)
    return options, lists, controls


def _issues(db, caller, pid):
    trackers = bounded_rows(db, "SELECT id,name FROM trackers ORDER BY position,id", (), MAX_ROWS)
    fields = bounded_rows(db, """
        SELECT id,name FROM custom_fields WHERE type='IssueCustomField' AND is_for_all=FALSE ORDER BY position,id
    """, (), MAX_ROWS)
    lists = {
        "tracker_ids": ("Trackers", {str(i): name for i, name in trackers}),
        "issue_custom_field_ids": ("Issue custom fields", {str(i): name for i, name in fields}),
    }
    return _defaults(db, caller, pid), {key: item for key, item in lists.items() if item[1]}, {}


def project_fields(project, tab, options, lists, controls, selected, confirm=False, *, writable=True):
    parts = []
    if tab in ("info", "new"):
        title = escape(project["name"])
        parts.extend([f'<label>Name<input name="project[name]" maxlength="255" required value="{title}"></label>',
                      '<label for="project-description">Description</label><textarea id="project-description" name="project[description]" rows="6">'
                      f'\n{escape(project["description"] or "")}</textarea>',
                      '<label>Homepage<input name="project[homepage]" maxlength="255" '
                      f'value="{escape(project["homepage"] or "")}"></label>'])
    if tab == "new":
        parts.append('<label>Identifier<input name="project[identifier]" required maxlength="100" '
                     f'value="{escape(project["identifier"])}" pattern="[a-z0-9_\\-]+"></label>'
                     '<small>Use lowercase letters, digits, underscores and hyphens. Include a non-digit.</small>')
    for key, (text, choices) in options.items():
        value = project[key]
        current = str(value) if value is not None else ""
        parts.append(_select(f"project[{key}]", text, choices, current))
    if confirm:
        parts.append('<label class="check"><input type="checkbox" name="confirm" value="1">'
                     'I understand that turning off inheritance can revoke my access.</label>')
    for fid, (field, _, _, _) in controls.items():
        if field["multiple"]:
            parts.append(_hidden(f"project[custom_field_values][{fid}][]", ""))
    parts.extend([custom_html(controls, model="project"), "</fieldset>"])
    disabled = "" if writable else " disabled"
    for key, (text, choices) in lists.items():
        name = f"project[{key}][]"
        parts.extend([f'<fieldset{disabled}><legend>{text}</legend><div class="choices">', _hidden(name, "")])
        for value, label in choices.items():
            check = " checked" if value in selected[key] else ""
            parts.append(f'<label><input type="checkbox" name="{name}" value="{value}"{check}>{escape(label)}</label>')
        parts.append("</div></fieldset>")
    return parts


def _render(project, tab, revision, options, lists, controls, selected, tabs, writable, confirm, session, errors=(), status=200):
    path = f'/projects/{project["identifier"]}'
    title = escape(project["name"])
    parts = [_start("Project settings", STYLE)]
    if session:
        parts.extend([session.workspace_nav(), f'<a href="{path}">Overview</a>'])
    parts.append(f'<h1>{title}</h1><nav class="tabs">')
    for key, text in tabs.items():
        current = ' aria-current="page"' if tab == key else ""
        parts.append(f'<a href="{path}/settings/{key}"{current}>{text}</a>')
    parts.append("</nav>")
    parts.extend(f'<p role="alert">{escape(error)}</p>' for error in errors)
    if writable:
        parts.extend([f'<form method="post" action="{path}">', _hidden("_method", "patch"),
                      _hidden("revision", revision), _hidden("tab", tab)])
        if session:
            parts.append(token_input(session, project_action(path, "patch:" + tab, revision)))
    parts.append("<fieldset" + ("" if writable else " disabled") + f"><legend>{tabs[tab]}</legend>")
    parts.extend(project_fields(project, tab, options, lists, controls, selected, confirm, writable=writable))
    if writable:
        parts.append('<button type="submit">Save settings</button></form>')
    return page(parts, status)


def project_settings(path, route, method, credential, query, headers, body, *, host, language, writable, members,
                     activities=False, roadmap=False, session=None):
    writing = method not in READ
    if writing:
        if not writable:
            raise ProjectUnavailable
        if query:
            raise InvalidProjectQuery
        check_form_request(headers, host)
        fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=4096)
        keys = {"_method", "tab", "revision", "confirm"}
        if session:
            keys.add("authenticity_token")
        meta = unique_fields([(k, v) for k, v in fields if k in keys])
        if (method == "POST" and meta.get("_method") not in ("patch", "put")) or (method != "POST" and "_method" in meta):
            raise InvalidProjectQuery
        attrs = _form([(k, v) for k, v in fields if k not in keys], "project", multiple_custom=True)
        tab = meta.get("tab", "info")
    else:
        params = query_parameters(query, {"tab"} if route["view"] == "/settings" else set())
        tab = route["tab"] or params.get("tab", "info")
    if tab not in ("info", "issues"):
        raise ProjectNotFound
    operation = WriteOperation.UPDATE_PROJECT if writing else None
    with editor_snapshot(path, credential, session, operation) as (db, caller):
        pid = project_row(db, route["key"], caller)["id"]
        if not permitted(db, caller, pid, "edit_project"):
            raise ProjectUnavailable
        project = dict(db.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone())
        if project["status"] != 1 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", project["identifier"]):
            raise ProjectUnavailable
        if writing and session:
            if meta.get("_method") != "patch":
                raise InvalidProjectQuery
            action = project_action(f'/projects/{project["identifier"]}', "patch:" + tab, meta.get("revision", ""))
            session.check_form_token(action, meta.get("authenticity_token", ""))
        tabs = {"info": "Project"}
        if members and permitted(db, caller, pid, "manage_members"):
            tabs["members"] = "Members"
        modules = _current(db, pid, "enabled_module_names")
        if activities and "time_tracking" in modules and permitted(db, caller, pid, "manage_project_activities"):
            tabs["activities"] = "Activities"
        if "issue_tracking" in modules:
            tabs["issues"] = "Issue tracking"
            if roadmap and permitted(db, caller, pid, "manage_versions"):
                tabs["versions"] = "Versions"
            if roadmap and permitted(db, caller, pid, "manage_categories"):
                tabs["categories"] = "Categories"
        if tab not in tabs:
            raise ProjectUnavailable
        tree, now = ProjectTree(db), datetime.now(UTC)
        if tab == "info":
            options, lists, controls = _information(db, caller, project, tree, local_day(db, caller.uid, now))
        else:
            options, lists, controls = _issues(db, caller, pid)
            for key, (_, choices) in options.items():
                current = project[key]
                choices[""] = "None"
                if current:
                    choices.setdefault(str(current), "Current selection")
        selected = {key: _current(db, pid, key) for key in lists}
        state = (caller.uid, project, tab, options, lists, controls, selected)
        revision = sha256(repr(state).encode()).hexdigest()
        confirm = (writable and not caller.admin and "inherit_members" in options
                   and project["parent_id"] and project["inherit_members"])
        form = (project, tab, revision, options, lists, controls, selected, tabs, writable, confirm, session)
        if not writing:
            return _render(*form)
        if meta.get("revision") != revision:
            return _render(*form, ["Project settings changed. Review the current values before saving."], 409)
        allowed = {"name", "homepage", "description", "custom_field_values"} if tab == "info" else set()
        if not attrs or attrs.keys() - (allowed | options.keys() | lists.keys()):
            raise ProjectUnavailable
        check_custom(controls, attrs)
        for key, value in attrs.items():
            if key in options and value not in options[key][1]:
                raise ProjectUnavailable
            if key in lists:
                choices = lists[key][1]
                if not isinstance(value, list) or any(v and v not in choices for v in value):
                    raise ProjectUnavailable
                # Keep unlisted links, including globally required issue fields.
                value.extend(v for v in selected[key] if v not in choices)
        if confirm and not _flag(attrs.get("inherit_members", 1)) and meta.get("confirm") != "1":
            return _render(*form, ["Confirm that you want to stop inheriting members."], 422)
        result = _save(db, tree, pid, caller, attrs, language, "json", host, now)
        if result.status == 422:
            return _render(*form, json.loads(result.body)["errors"], 422)
        return WriteResponse(302, location=f'/projects/{project["identifier"]}/settings/{tab}'.encode())
