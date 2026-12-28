# SPDX-License-Identifier: GPL-2.0-or-later
"""Standalone administrator workflow matrix, overview and copy forms."""

import re
from collections import Counter
from html import escape
from itertools import product
from urllib.parse import parse_qsl, urlencode

from python_catalog import MAX_VALUES, WriteOperation
from python_core_issues import editor_snapshot
from python_core_issue_bulk_form import page, token_input
from python_core_issue_list import _select
from python_core_locale import anonymous_locale, caller_language, language_settings
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_role_admin import READ, _name
from python_core_time_html import _hidden, _select as multiple
from python_core_tracker_admin import catalog_admin, catalog_operation
from python_core_user_editor import verify_admin
from python_core_workflow_forms import END, admin_form, confirm, failure, form, heading, matrix, parameters, project_action
from python_core_workflow_writes import FLAGS, MAX_CELLS, Matrix, WorkflowData, choices
from python_core_writes import WriteResponse, check_form_request, decode_body, unique_fields

WORKFLOW_ADMIN = re.compile(
    r"/(?:workflows(?:/(?P<action>edit|permissions|copy|update|update_permissions|duplicate))?"
    r"|(?P<catalog>trackers|issue_statuses)(?:/(?P<new>new)|/(?P<id>[1-9][0-9]{0,18})(?P<edit>/edit)?)?"
    r"|(?P<fields>trackers/fields)|(?P<ratios>issue_statuses/update_issue_done_ratio))"
)
WORKFLOW_LIMIT = 768 * 1024
UPDATES = {"update": "edit", "update_permissions": "permissions", "duplicate": "copy"}


def workflow_methods(route):
    if route["id"] and not route["edit"]:
        return ("POST", "PUT", "PATCH", "DELETE")
    if route["action"] in ("update", "update_permissions"):
        return ("POST", "PATCH")
    if route["ratios"] or route["action"] == "duplicate":
        return ("POST",)
    if route["new"] or route["edit"] or route["action"]:
        return READ
    return (*READ, "POST") if route["fields"] or route["catalog"] else (*READ, "PATCH", "POST")


def _overview(data, roles, writable, roles_enabled):
    if len(data.trackers) * len(roles) > MAX_CELLS:
        raise InvalidProjectQuery
    counts = Counter((w.tracker, w.role) for w in data.rules if w.kind == "WorkflowTransition")
    parts = heading("Workflow summary")
    parts.append('<nav><a href="/workflows/edit">Status transitions</a>'
                 '<a href="/workflows/permissions">Field permissions</a>')
    if writable:
        parts.append('<a href="/workflows/copy">Copy workflow</a>')
    if roles_enabled:
        parts.append('<a href="/roles">Roles</a>')
    parts.extend(["</nav>", matrix("Tracker", roles.values())])
    for t, row in data.trackers.items():
        parts.append(f'<tr><th scope="row">{escape(row["name"])}</th>')
        for r in roles:
            parts.append(f'<td><a href="/workflows/edit?role_id={r}&amp;tracker_id={t}">{counts[t, r]}</a></td>')
        parts.append("</tr>")
    return page(parts + [END])


COPY_ACTION = "/workflows/duplicate"


def _copy_review(data, sources, targets, combinations, roles, trackers, revision, session):
    replacements, counts = data.replacements(*sources, combinations)
    if not replacements:
        return failure("Select at least one target different from its source.")
    parts = heading("Review workflow replacement")
    parts.append("<p>Each target loses its current transitions and field permissions. "
                 "Matching source and target pairs stay unchanged.</p>")
    parts.append(matrix("Target tracker and role", ["Source tracker and role", "Current rules", "New rules"]))
    for t, r, src_t, src_r in replacements:
        before, after = counts[t, r], counts[src_t, src_r]
        warning = " (empty source)" if not after else ""
        parts.append(f'<tr><th scope="row">{escape(trackers[t])} · {escape(roles[r])}</th>'
                     f'<td>{escape(trackers[src_t])} · {escape(roles[src_r])}</td>'
                     f'<td>{before}</td><td>{after}{warning}</td></tr>')
    parts.extend([END, admin_form(COPY_ACTION, revision, session)])
    for key, source, ids in zip(("tracker", "role"), sources, targets):
        parts.append(_hidden(f"source_{key}_id", source or "any"))
        parts.extend(_hidden(f"target_{key}_ids[]", value) for value in ids)
    parts.extend([confirm("Replace the rules on the targets listed above"),
                  '<button>Copy workflow</button> <a href="/workflows/copy">Cancel</a></form>'])
    return page(parts)


def _copy(db, data, actor, roles, trackers, pairs, writing, token, session, preview):
    params = parameters(pairs, ("target_tracker_ids[]", "target_role_ids[]"))
    revision = data.revision(actor, "copy")
    if writing and (preview or not session) and revision != token:
        return failure("Workflows changed. Reload before copying.", 409)
    parts = heading("Copy workflow")
    parts.append(form(COPY_ACTION, revision))
    if session:
        parts.extend([_hidden("preview", 1), token_input(session, project_action(COPY_ACTION, "review", revision))])
    parts.append('<div class="grid">')
    sources, targets = [], []
    for key, options in (("tracker", trackers), ("role", roles)):
        name = f"source_{key}_id"
        value = params.pop(name, "any" if not writing else "")
        if not value:
            raise InvalidProjectQuery
        sources.append(None if value == "any" else choices([value], options)[0])
        values = {"any": f"Same as target {key}", **{str(k): v for k, v in options.items()}}
        parts.append(_select(name, f"Source {key}", values, value))
        name = f"target_{key}_ids[]"
        ids = choices(params.pop(name, []), options)
        targets.append(ids)
        parts.append(multiple(name, f"Target {key}s", options, list(map(str, ids)), multiple=True))
    approved = params.pop("confirm", None) if writing and not preview else None
    if params:
        raise InvalidProjectQuery
    if writing:
        if not any(sources) or not all(targets):
            return failure("Choose a source and both target dimensions.")
        if len(targets[0]) * len(targets[1]) > MAX_VALUES:
            raise InvalidProjectQuery
        combinations = list(product(*targets))
        if session:
            reviewed = data.revision(actor, "replacement", sources, targets)
            if preview:
                return _copy_review(data, sources, targets, combinations, roles, trackers, reviewed, session)
            if reviewed != token:
                return failure("Workflows or targets changed. Review the replacement again.", 409)
        if approved != "1":
            return failure("Confirm replacement first.")
        data.copy(db, *sources, combinations)
        return WriteResponse(302, location=b"/workflows/copy")
    if session:
        return page(parts + ["</div><button>Review replacement</button></form>"])
    return page(parts + ["</div>", confirm("Replace transitions and field permissions on all selected targets"),
                         "<button>Copy workflow</button></form>"])


def _selection(params, key, options, eligible):
    if key in params:
        ids = [params.pop(key)]
    else:
        ids = params.pop(key + "[]", [])
    if ids == ["all"]:
        return sorted(eligible)
    return choices(ids, options)


def _transitions(parts, model, writable):
    statuses = {k: v["name"] for k, v in model.statuses.items()}
    for flag, title in zip(FLAGS, ("Always", "Issue author", "Assignee")):
        parts.extend([f"<h2>{title}</h2>", matrix("From / To", statuses.values())])
        for old, name in (({0: "New issue"} if flag == "always" else {}) | statuses).items():
            parts.append(f'<tr><th scope="row">{escape(name)}</th>')
            for new, target in statuses.items():
                key = f"transitions[{old}][{new}][{flag}]"
                active = model.current((old, new, flag))
                label = escape(f"{title}: {name} to {target}")
                if active == "no_change" and writable:
                    control = _select(key, "", {"no_change": "No change", "1": "Yes", "0": "No"}, active)
                    control = control.replace("<select ", f'<select aria-label="{label}" ')
                elif active == "no_change":
                    control = "Mixed"
                else:
                    disabled = old == new or not writable
                    control = "" if disabled else _hidden(key, 0)
                    control += (f'<input type="checkbox" aria-label="{label}" name="{key}" value="1"'
                                + (" checked" if active == "1" or old == new else "")
                                + (" disabled" if disabled else "") + ">")
                parts.append(f"<td>{control}</td>")
            parts.append("</tr>")
        parts.append(END)


def _permissions(parts, model, writable):
    parts.append(matrix("Field", (s["name"] for s in model.statuses.values())))
    for field, (title, required, visible) in model.fields.items():
        parts.append(f'<tr><th scope="row">{escape(title)}</th>')
        for sid, status in model.statuses.items():
            options = {"": "Default" if visible else "Hidden", "readonly": "Read only"}
            value = model.current((sid, field)) if visible else ""
            if not required or value == "required":
                options["required"] = "Required"
            if value == "no_change":
                options[value] = "No change"
            disabled = not writable or not visible or (required and value == "required")
            label = escape(f'{title}: {status["name"]}')
            control = _select(f"permissions[{sid}][{field}]", "", options, value)
            attrs = f'aria-label="{label}"' + (" disabled" if disabled else "")
            parts.append("<td>" + control.replace("<select ", f"<select {attrs} ") + "</td>")
        parts.append("</tr>")
    parts.append(END)


def _editor(db, data, actor, names, trackers, pairs, writing, token, permissions, writable, session):
    params = parameters(pairs, ("tracker_id[]", "role_id[]"))
    ts = _selection(params, "tracker_id", trackers, trackers)
    rs = _selection(params, "role_id", data.roles, data.eligible)
    names = {k: name for k, name in names.items() if k in data.eligible or k in rs}
    used = params.pop("used_statuses_only", "1")
    if used not in ("0", "1") or not writing and params:
        raise InvalidProjectQuery
    url = "/workflows/permissions" if permissions else "/workflows/edit"
    selected = {"tracker_id[]": ts, "role_id[]": rs, "used_statuses_only": [used]}
    query = urlencode(selected, doseq=True)
    revision = data.revision(actor, url, ts, rs, used)
    if writing and revision != token:
        return failure("Workflow selection or rules changed. Reload the form.", 409)
    model = Matrix(data, ts, rs, used == "1", permissions) if ts and rs else None
    if writing:
        if not model:
            raise InvalidProjectQuery
        model.apply(db, params)
        return WriteResponse(302, location=f"{url}?{query}".encode())
    parts = heading("Field permissions" if permissions else "Status transitions")
    other = "edit" if permissions else "permissions"
    title = "Status transitions" if permissions else "Field permissions"
    parts += [f'<a href="/workflows/{other}?{escape(query)}">{title}</a>',
              f'<form action="{url}" method="get"><div class="grid">',
              multiple("tracker_id[]", "Trackers", {"all": "All", **trackers}, list(map(str, ts)), multiple=True),
              multiple("role_id[]", "Roles", {"all": "All", **names}, list(map(str, rs)), multiple=True),
              _select("used_statuses_only", "Statuses", {"1": "Used only", "0": "All"}, used),
              "</div><button>Show</button></form>"]
    if model and model.statuses:
        if writable:
            action = "/workflows/update_permissions" if permissions else "/workflows/update"
            parts.append(admin_form(action, revision, session, "patch"))
            parts.extend(_hidden(key, v) for key, values in selected.items() for v in values)
        (_permissions if permissions else _transitions)(parts, model, writable)
        if writable:
            parts.append("<button>Save workflow</button></form>")
    return page(parts)


def workflow_admin(path, route, method, credential, query, headers, body, *, host, language, writable,
                   session=None, attempts=None, roles_enabled=False, catalog_edit=True, deletable=True, apply_progress=True):
    writing = method not in READ
    catalog = route["catalog"] or route["fields"] or route["ratios"]
    if catalog:
        writable = writable and catalog_edit
        if route["ratios"] and not apply_progress:
            raise ProjectUnavailable
    if not writable and (writing or route["new"] or route["edit"] or route["action"] == "copy"):
        raise ProjectUnavailable
    if len(query) > 32768 or writing and query:
        raise InvalidProjectQuery
    action = route["action"]
    preview = False
    operation = token = None
    if writing:
        check_form_request(headers, host)
        pairs = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=18000)
        keys = {"_method", "revision"}
        if session:
            keys.update(("authenticity_token", "sudo_password"))
            if action == "duplicate":
                keys.add("preview")
        meta = unique_fields([(k, v) for k, v in pairs if k in keys])
        pairs = [(k, v) for k, v in pairs if k not in meta]
        token = meta.get("revision")
        if "_method" in meta:
            if method != "POST" or meta["_method"] not in ("patch", "put", "delete"):
                raise InvalidProjectQuery
            method = meta["_method"].upper()
        if catalog:
            operation = catalog_operation(route, method)
            if method == "DELETE" and not deletable:
                raise ProjectUnavailable
        else:
            if method != ("POST" if action == "duplicate" else "PATCH"):
                raise InvalidProjectQuery
            preview = "preview" in meta
            if preview:
                if meta["preview"] != "1" or "sudo_password" in meta:
                    raise InvalidProjectQuery
                session.check_form_token(project_action(route[0], "review", token or ""), meta.get("authenticity_token", ""))
            else:
                operation = WriteOperation.EDIT_WORKFLOWS
            action = UPDATES[action or "update"]
    else:
        try:
            pairs = parse_qsl(query.decode("ascii"), strict_parsing=True, keep_blank_values=True,
                              max_num_fields=1024, errors="strict")
        except ValueError as exc:
            raise InvalidProjectQuery from exc
    with editor_snapshot(path, credential, session, operation) as (db, caller):
        if not caller.admin:
            raise ProjectUnavailable
        if operation and session:
            error = verify_admin(session, attempts, caller, route[0], meta, method.lower())
            if error:
                return error
        data = WorkflowData(db)
        if catalog:
            return catalog_admin(db, data, caller.uid, route, method, pairs, writable, token, session, deletable, apply_progress)
        locale = anonymous_locale(caller_language(db, caller.uid, language_settings(db)), language)
        names = {k: _name(r, locale) for k, r in data.roles.items()}
        roles = {k: names[k] for k in data.eligible}
        trackers = {k: r["name"] for k, r in data.trackers.items()}
        if not action:
            if pairs:
                raise InvalidProjectQuery
            return _overview(data, roles, writable, roles_enabled)
        if action == "copy":
            return _copy(db, data, caller.uid, roles, trackers, pairs, writing, token, session, preview)
        return _editor(db, data, caller.uid, names, trackers, pairs, writing, token, action == "permissions", writable, session)
