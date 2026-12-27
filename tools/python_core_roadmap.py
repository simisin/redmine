# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated HTML version and category routes for the standalone core."""

import json
import re
from datetime import UTC, date, datetime
from html import escape

from python_catalog import MAX_ROWS, WriteOperation
from python_core_categories import OPERATIONS as CATEGORY_OPERATIONS, save_category
from python_core_field_forms import InvalidField, StaleField, related, revision
from python_core_issue_bulk_form import page
from python_core_issue_fields import check_custom, custom_html
from python_core_issue_list import _select
from python_core_issues import editor_snapshot, project_access
from python_core_membership_writes import bounded_rows
from python_core_project_settings import READ, assignable_members
from python_core_project_tree import permitted
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, query_parameters
from python_core_resources import issue_resource_access
from python_core_roadmap_views import CSS, detail, roadmap, versions
from python_core_role_admin import _check
from python_core_storage import FileChanges
from python_core_time_html import _hidden
from python_core_time_policy import local_day
from python_core_user_editor import principal_controls
from python_core_version_writes import DEFAULTS, OPERATIONS, SHARING, _allowed_sharing, save_version
from python_core_webhooks import enqueue_version
from python_core_wiki_render import _start
from python_core_workflow_forms import confirm, project_action, project_form
from python_core_write_fields import _form
from python_core_writes import WriteResponse, check_form_request, decode_body, unique_fields

ROUTE = re.compile(
    r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/(?:"
    r"(?P<settings>settings)(?:/(?P<tab>versions|categories))?|(?P<roadmap>roadmap)|"
    r"(?P<resource>versions|issue_categories)(?P<action>/new|/close_completed)?)"
    r"|(?:/versions/(?P<version>[1-9][0-9]{0,18})(?P<view>/edit|/status_by|\.txt)?"
    r"|/issue_categories/(?P<category>[1-9][0-9]{0,18})(?P<edit>/edit)?)"
)
STATUSES = {"open": "Open", "locked": "Locked", "closed": "Closed"}


def roadmap_route(path, query):
    match = ROUTE.fullmatch(path)
    if not match or (match["action"] == "/close_completed" and match["resource"] != "versions"):
        return None
    route = match.groupdict()
    if route["settings"] and not route["tab"]:
        try:
            route["tab"] = query_parameters(query, {"tab", "version_name", "version_status"}).get("tab")
        except InvalidProjectQuery:
            return None
        if route["tab"] not in ("versions", "categories"):
            return None
    return route


def roadmap_methods(route):
    if route["action"] == "/close_completed":
        return ("PUT", "POST")
    if route["view"] == "/status_by":
        return ("POST",)
    if route["view"] or route["edit"] or route["settings"] or route["roadmap"] or route["action"]:
        return READ
    return READ + (("POST",) if route["resource"] else ("POST", "PATCH", "PUT", "DELETE"))


def _request(route, method, headers, host, body, query, writable, session):
    if method in READ:
        return method, {}, []
    grouping = route["view"] == "/status_by"
    if not grouping and not writable:
        raise ProjectUnavailable
    if query:
        raise InvalidProjectQuery
    check_form_request(headers, host)
    pairs = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=4096)
    if grouping:
        values = unique_fields(pairs)
        if values.keys() != {"status_by"}:
            raise InvalidProjectQuery
        return "GET", values, []
    keys = {"revision", "_method", "confirm", "todo", "reassign_to_id"}
    if session:
        keys.add("authenticity_token")
    meta = unique_fields([(k, v) for k, v in pairs if k in keys])
    if method == "POST" and "_method" in meta:
        method = meta.pop("_method").upper()
        if method not in ("PUT", "PATCH", "DELETE"):
            raise InvalidProjectQuery
    elif "_method" in meta:
        raise InvalidProjectQuery
    if route["action"]:
        if method != "PUT":
            raise InvalidProjectQuery
    elif bool(route["resource"]) != (method == "POST"):
        raise InvalidProjectQuery
    return method, meta, [(k, v) for k, v in pairs if k not in keys]


def _close_state(db, pid, caller, today, token):
    rows = bounded_rows(db, """
        SELECT v.id,v.status,v.effective_date,v.updated_on,
          NOT EXISTS (SELECT 1 FROM issues i LEFT JOIN issue_statuses s ON s.id=i.status_id
                      WHERE i.fixed_version_id=v.id AND coalesce(s.is_closed,FALSE)=FALSE) AS done
        FROM versions v WHERE v.project_id=? AND v.status IN ('open','locked') ORDER BY v.id
    """, (pid,), MAX_ROWS)
    digest = revision(token, "close", caller.uid, pid, today, related(rows))
    return digest, [vid for vid, _, due, _, done in rows if done and due and date.fromisoformat(due) < today]


def _close(db, project, caller, now, today, meta, pairs):
    if pairs or meta.keys() - {"revision", "confirm"}:
        raise InvalidProjectQuery
    _, ids = _close_state(db, project["id"], caller, today, meta.get("revision", ""))
    if meta.get("confirm") != "1":
        raise InvalidField("Confirm that you want to close completed versions.")
    hooks = db.execute("SELECT 1 FROM settings WHERE name='webhooks_enabled' AND value='1'").fetchone()
    stamp = now.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
    for vid in ids:
        db.execute("UPDATE versions SET status='closed',updated_on=? WHERE id=?", (stamp, vid))
        if hooks:
            enqueue_version(db, project, vid, "version.updated")


def _settings(db, caller, project, tab, query, writable, today, session):
    is_version = tab == "versions"
    params = query_parameters(query, {"tab", "version_name", "version_status"} if is_version else {"tab"})
    if params.get("tab", tab) != tab:
        raise InvalidProjectQuery
    pid = project["id"]
    base = f'/projects/{project["identifier"]}'
    resource = "versions" if is_version else "issue_categories"
    parts = [_start(tab.capitalize(), CSS)]
    if session:
        parts.extend([session.workspace_nav(), f'<a href="{base}">Overview</a>'])
    parts.append(f'<small>{escape(project["name"])}</small><header><h1>{tab.capitalize()}</h1>')
    if writable:
        label = "version" if is_version else "category"
        parts.append(f'<a href="{base}/{resource}/new">New {label}</a>')
    parts.append('</header><nav class="tabs">')
    if permitted(db, caller, pid, "manage_versions"):
        parts.append(f'<a href="{base}/settings/versions">Versions</a>')
    if permitted(db, caller, pid, "manage_categories"):
        parts.append(f'<a href="{base}/settings/categories">Categories</a>')
    parts.append("</nav>")
    if is_version:
        status = params.get("version_status", "open")
        name = params.get("version_name", "")
        if status and status not in STATUSES:
            raise InvalidProjectQuery
        owners = set(project_access(db, caller=caller).trackers)
        entries = versions(db, pid, owners | {pid})
        if pid in owners:
            parts.append(f'<p><a href="{base}/roadmap">View roadmap</a></p>')
        parts.extend([f'<form class="filters options" action="{base}/settings/versions" method="get">',
                      _select("version_status", "Status", {"": "All", **STATUSES}, status),
                      f'<label>Name<input name="version_name" value="{escape(name)}"></label><button>Filter</button></form>'])
        for row in entries:
            if (status and row["status"] != status) or name.strip().casefold() not in row["name"].casefold():
                continue
            vid = row["id"]
            title = escape(row["name"])
            if row["project_id"] in owners:
                title = f'<a href="/versions/{vid}">{title}</a>'
            if row["project_id"] != pid:
                title = escape(row["owner_name"]) + " / " + title
            if project["default_version_id"] == vid:
                title += ' <span class="count">Default</span>'
            parts.append(f'<div class="entry"><div>{title}<br><small>{escape(row["status"])} · '
                         f'{escape(row["sharing"])} · {escape(row["effective_date"] or "No due date")}</small></div>')
            if writable and row["project_id"] == pid:
                parts.append(f'<a href="/versions/{vid}/edit">Edit</a>')
            parts.append("</div>")
        if writable:
            digest, _ = _close_state(db, pid, caller, today, None)
            parts.extend([project_form(base + "/versions/close_completed", digest, session, "put"),
                          confirm("Close all local open or locked versions past due with no open issues."),
                          "<button>Close completed versions</button></form>"])
    else:
        names = assignable_members(db, pid) if caller.permits_scope("view_members") else {}
        for cid, name, uid in _categories(db, pid):
            parts.append(f'<div class="entry"><div>{escape(name)}</div><small>{escape(names.get(str(uid), ""))}</small>')
            if writable:
                parts.append(f'<a href="/issue_categories/{cid}/edit">Edit</a>')
            parts.append("</div>")
    return page(parts)


def _categories(db, pid):
    return bounded_rows(db, "SELECT id,name,assigned_to_id FROM issue_categories WHERE project_id=? ORDER BY name,id",
                        (pid,), MAX_ROWS)


def _target(project, item, is_version):
    resource = "versions" if is_version else "issue_categories"
    return f'/{resource}/{item}' if item else f'/projects/{project["identifier"]}/{resource}'


def _editor(project, item, is_version, current, digest, choices, controls, targets, session):
    model, label = ("version", "version") if is_version else ("issue_category", "category")
    tab = "versions" if is_version else "categories"
    base = f'/projects/{project["identifier"]}'
    url = _target(project, item, is_version)
    title = ("Edit " if item else "New ") + label
    parts = [_start(title, CSS), session.workspace_nav() if session else "",
             f'<nav><a href="{base}/settings/{tab}">{tab.capitalize()}</a></nav>',
             f'<h1>{title}</h1>', project_form(url, digest, session, "patch" if item else "post"),
             f'<label>Name<input name="{model}[name]" required maxlength="60" value="{escape(current["name"])}"></label>']
    if is_version:
        parts.extend([_select("version[status]", "Status", STATUSES, current["status"]),
                      _select("version[sharing]", "Sharing", choices, current["sharing"]),
                      '<label>Description<textarea name="version[description]" maxlength="255" rows="3">'
                      f'\n{escape(current["description"] or "")}</textarea></label>',
                      '<label>Wiki page<input name="version[wiki_page_title]" maxlength="255" '
                      f'value="{escape(current["wiki_page_title"] or "")}"></label>',
                      f'<label>Due date<input type="date" name="version[effective_date]" value="{escape(current["effective_date"] or "")}"></label>'])
        if not item or item != project["default_version_id"]:
            parts.append(_check("version[default_project_version]", "1", "Set as default version", False))
        for fid, (field, _, _, _) in controls.items():
            if field["multiple"]:
                parts.append(_hidden(f"version[custom_field_values][{fid}][]", ""))
        parts.append(custom_html(controls, model="version"))
    elif choices:
        parts.append(_select("issue_category[assigned_to_id]", "Assignee", choices, str(current["assigned_to_id"] or "")))
    parts.append(f'<button>Save {label}</button></form>')
    if item:
        parts.extend(['<details><summary>Delete</summary>', project_form(url, digest, session, "delete")])
        if targets:
            parts.extend([_select("todo", "Related issues", {"nullify": "Clear category", "reassign": "Reassign"}, "nullify"),
                          _select("reassign_to_id", "Replacement", {"": "Choose a category", **targets}, "")])
        parts.extend([confirm(f'Delete this {label}'), f'<button class="danger">Delete {label}</button></form></details>'])
    return page(parts)


def _change(db, caller, access, is_version, item, today, method, meta, pairs, language, host, storage, session):
    project, roles, modules, grants = access
    pid = project["id"]
    controls, choices, targets = {}, {}, {}
    if is_version:
        current = dict(db.execute("SELECT * FROM versions WHERE id=?", (item,)).fetchone()) if item else DEFAULTS
        visible = None if caller.admin else {r["id"] for r in roles}
        controls = principal_controls(db, item, today, "Version", visible_roles=visible)
        choices = {s: s.capitalize() for s in SHARING if s == current["sharing"] or _allowed_sharing(db, pid, caller, s)}
        linked = related(db.execute("SELECT id,lock_version FROM issues WHERE fixed_version_id=? ORDER BY id", (item,)))
        files = related(db.execute("SELECT id FROM attachments WHERE container_type='Version' AND container_id=? ORDER BY id",
                                   (item,)))
        state = (controls, project["default_version_id"], linked, files)
    else:
        categories = _categories(db, pid)
        targets = {str(cid): name for cid, name, _ in categories if cid != item}
        current = next((dict(r) for r in categories if r["id"] == item), {"name": "", "assigned_to_id": None})
        if caller.permits_scope("view_members"):
            choices = {"": "None", **assignable_members(db, pid)}
            if current["assigned_to_id"]:
                choices.setdefault(str(current["assigned_to_id"]), "Current assignee")
        state = (targets, related(db.execute("SELECT id,lock_version FROM issues WHERE category_id=? ORDER BY id", (item,))))
    token = None if method in READ else meta.get("revision", "")
    digest = revision(token, caller.uid, pid, is_version, item, current, choices, state)
    if method in READ:
        return _editor(project, item, is_version, current, digest, choices, controls, targets, session)
    if method == "DELETE":
        if pairs or (is_version and meta.keys() - {"revision", "confirm"}):
            raise InvalidProjectQuery
        if meta.get("confirm") != "1":
            raise InvalidField("Confirm deletion before continuing.")
        if meta.get("todo", "nullify") not in ("nullify", "reassign"):
            raise InvalidProjectQuery
        target = meta.get("reassign_to_id") if meta.get("todo") == "reassign" else None
        if meta.get("todo") == "reassign" and target not in targets:
            raise InvalidField("Choose another category from this project.")
        attrs = {"target": int(target) if target else None}
    else:
        if meta.keys() - {"revision"} or not pairs:
            raise InvalidProjectQuery
        attrs = _form(pairs, "version" if is_version else "issue_category", multiple_custom=True)
        if is_version:
            if attrs.keys() - (DEFAULTS.keys() | {"default_project_version", "custom_field_values", "due_date"}):
                raise InvalidProjectQuery
            if "due_date" in attrs and "effective_date" in attrs:
                raise InvalidProjectQuery
            if "sharing" in attrs and attrs["sharing"] not in choices:
                raise ProjectUnavailable
            check_custom(controls, attrs)
        else:
            if attrs.keys() - {"name", "assigned_to_id"}:
                raise InvalidProjectQuery
            if "assigned_to_id" in attrs:
                uid = attrs["assigned_to_id"]
                if uid not in choices:
                    raise ProjectUnavailable
                attrs["assigned_to_id"] = int(uid) if uid else None
    if is_version:
        result = save_version(db, caller, project, roles, modules, grants, item, attrs, method, language, "json", host, storage)
    else:
        result = save_category(db, caller, project, item, attrs, method, language, "json")
    if result.status == 422:
        errors = json.loads(result.body)["errors"] if result.body else ["This version is still in use."]
        raise InvalidField(" ".join(errors))
    if result.status not in (201, 204):
        raise ProjectUnavailable


def roadmap_admin(path, route, method, credential, query, headers, body, *, host, language, writable, content,
                  files=None, session=None):
    method, meta, pairs = _request(route, method, headers, host, body, query, writable, session)
    writing = method not in READ
    is_version = not (route["category"] or route["resource"] == "issue_categories" or route["tab"] == "categories")
    closing = route["action"] == "/close_completed"
    editing = route["action"] == "/new" or route["view"] == "/edit" or route["edit"]
    if editing and not writable:
        raise ProjectUnavailable
    operation = None
    if writing:
        operation = WriteOperation.CLOSE_VERSIONS if closing else (OPERATIONS if is_version else CATEGORY_OPERATIONS)[method]
    try:
        with (FileChanges(path, files) as storage,
              editor_snapshot(path, credential, session, operation) as (db, caller)):
            manager = writing or editing or route["settings"] or not is_version
            access = issue_resource_access(db, route, caller, versions=is_version, write=bool(manager))
            project, roles, _, _ = access
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", project["identifier"]):
                raise ProjectNotFound
            now = datetime.now(UTC)
            today = local_day(db, caller.uid, now)
            item = int(route["version"] or route["category"] or 0) or None
            tab = "versions" if is_version else "categories"
            if route["settings"]:
                return _settings(db, caller, project, tab, query, writable, today, session)
            if (writing or editing or not is_version) and query:
                raise InvalidProjectQuery
            if writing and session:
                target = _target(project, item, is_version)
                if closing:
                    target += "/close_completed"
                action = project_action(target, method.lower(), meta.get("revision", ""))
                session.check_form_token(action, meta.pop("authenticity_token", ""))
            if closing:
                _close(db, project, caller, now, today, meta, pairs)
            elif writing or editing:
                result = _change(db, caller, access, is_version, item, today, method, meta, pairs, language, host,
                                 storage, session)
                if result:
                    return result
            elif is_version:
                manage = project["status"] == 1 and permitted(db, caller, project["id"], "manage_versions")
                if not item:
                    report = roadmap(db, caller, project, query, today.isoformat(), manage, content, language, session)
                else:
                    text = route["view"] == ".txt"
                    params = meta or query_parameters(query, set() if text else {"status_by"})
                    report = detail(db, caller, project, item, params.get("status_by", "tracker"), today.isoformat(),
                                    language, text=text, manage=manage and writable, content=content, session=session)
            if writing or not is_version:
                return WriteResponse(302, location=f'/projects/{project["identifier"]}/settings/{tab}'.encode())
        return report if route["view"] == ".txt" else report.render()
    except StaleField:
        return page([_start("Changes detected", CSS), "<h1>Reload the form before saving changes.</h1>"], 409)
    except InvalidField as exc:
        return page([_start("Review changes", CSS), f'<p role="alert">{escape(str(exc))}</p>'], 422)
