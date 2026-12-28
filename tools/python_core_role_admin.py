# SPDX-License-Identifier: GPL-2.0-or-later
"""Administrator role forms, permissions report and localized CSV."""

import re
from hashlib import sha256
from html import escape
from urllib.parse import parse_qsl, urlencode

from python_catalog import MAX_ROWS, WriteOperation
from python_core_issues import editor_snapshot
from python_core_group_admin import STYLE
from python_core_issue_bulk_form import page
from python_core_issue_list import _select
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_membership_writes import bounded_rows
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, permissions_for, query_parameters, tracker_settings,
)
from python_core_role_writes import (
    ANONYMOUS, DEFAULTS, LIMITS, MODULES, NON_MEMBER, TRACKED, VISIBILITY, delete_role, matrix_changes, save_role, update_matrix,
)
from python_core_time_columns import CSVTooLarge, csv_document
from python_core_time_html import _hidden
from python_core_user_editor import admin_confirmation, verify_admin
from python_core_wiki_render import _start
from python_core_workflow_writes import workflow_rules
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

ROLE_ADMIN = re.compile(
    r"/roles(?:/(?P<new>new)|/(?P<matrix>permissions)(?P<csv>\.csv)?|/(?P<id>[1-9][0-9]{0,18})(?P<edit>/edit)?)?"
)
READ = ("GET", "HEAD")
STYLE += """
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,18rem),1fr));gap:1rem}
.grid fieldset{min-width:0}.matrix{overflow:auto;max-height:68vh}.matrix th{position:sticky;top:0;background:#edf4fa}
.matrix th:first-child{left:0;z-index:1;min-width:10rem}.matrix thead th:first-child{z-index:2}
.matrix td,.matrix th{padding:.5rem;overflow-wrap:anywhere}.matrix td{text-align:center}
.matrix input{margin:auto}.matrix table{min-width:100%}form{min-width:0}.grid input{max-width:100%}
"""


def role_methods(route):
    if route["id"] and not route["edit"]:
        return ("POST", "PATCH", "PUT", "DELETE")
    return READ if route["edit"] or route["new"] or route["csv"] else (*READ, "POST")


def _name(row, locale):
    if row["builtin"]:
        return label(locale, "label_role_non_member" if row["builtin"] == NON_MEMBER else "label_role_anonymous")
    return row["name"]


def _translate(locale, prefix, name):
    if not name:
        return ""
    for language in (locale, "en"):
        try:
            return label(language, prefix + name)
        except ValueError:
            pass
    return name.replace("_", " ").capitalize()


def _failure(message, status=422):
    return page([_start("Roles", STYLE), f'<p role="alert">{escape(message)}</p><a href="/roles">Roles</a>'], status)


def _matrix_revision(revision, selected):
    # The form authorizes only the columns that were displayed, including unchecked ones.
    return sha256(repr((revision, sorted(selected))).encode()).hexdigest()


def _report(query, roles, locale, export, writable, revision, session):
    if len(query) > 8192:
        raise InvalidProjectQuery
    try:
        fields = parse_qsl(query.decode("ascii"), strict_parsing=True, keep_blank_values=True,
                           max_num_fields=MAX_ROWS + 1, errors="strict")
    except ValueError as exc:
        raise InvalidProjectQuery from exc
    chosen = {identifier(v) for k, v in fields if k == "ids[]" and v}
    params = unique_fields([(k, v) for k, v in fields if k != "ids[]"])
    if params.keys() - ({"encoding"} if export else set()) or chosen - roles.keys():
        raise InvalidProjectQuery
    selected = {rid: row for rid, row in roles.items() if not chosen or rid in chosen}
    names = {rid: _name(row, locale) for rid, row in selected.items()}
    grants = {rid: permissions_for([row]) for rid, row in selected.items()}
    yes, no = label(locale, "general_text_Yes"), label(locale, "general_text_No")
    header = [label(locale, "field_cvs_module"), label(locale, "label_permissions"), *names.values()]
    rows = []
    for module, permissions in sorted(MODULES.items()):
        title = _translate(locale, "project_module_", module)
        for permission, highest in permissions.items():
            values = [("" if row["builtin"] > highest else yes if permission in grants[rid] else no)
                      for rid, row in selected.items()]
            rows.append((permission, [title, _translate(locale, "permission_", permission), *values]))
    if export:
        try:
            return csv_document(header, (row for _, row in rows), locale, params.get("encoding", "").lower(),
                                filename="permissions.csv")
        except CSVTooLarge:
            return _failure("Select fewer roles for this export.")
    query = urlencode([("ids[]", rid) for rid in selected if chosen])
    url = "/roles/permissions.csv" + ("?" + escape(query) if query else "")
    parts = [_start("Permissions", STYLE), '<a href="/roles">Roles</a><h1>Permissions</h1>',
             f'<a href="{url}">Download CSV</a>', '<form action="/roles/permissions" method="get">',
             '<details><summary>Choose roles</summary><div class="choices">']
    for rid, row in roles.items():
        checked = " checked" if rid in selected else ""
        parts.append(f'<label><input type="checkbox" name="ids[]" value="{rid}"{checked}>{escape(_name(row, locale))}</label>')
    parts.append('</div><button>Apply</button></details></form>')
    if len(selected) > 32:
        return page(parts + ["<p>Select up to 32 roles to compare.</p>"])
    if writable:
        if session:
            revision = _matrix_revision(revision, selected)
        parts += ['<form method="post" action="/roles/permissions">', _hidden("revision", revision)]
        parts.extend(_hidden(f"permissions[{rid}][]", "") for rid in selected)
    parts.append('<div class="matrix" tabindex="0" role="region" aria-label="Permissions"><table><thead><tr>'
                 '<th scope="col">Permission</th>')
    parts.extend(f'<th scope="col">{escape(name)}</th>' for name in names.values())
    parts.append("</tr></thead><tbody>")
    for permission, (title, text, *cells) in rows:
        parts.append(f'<tr><th scope="row"><small>{escape(title)}</small><br>{escape(text)}</th>')
        for (rid, name), cell in zip(names.items(), cells):
            if not cell or not writable:
                parts.append(f"<td>{escape(cell)}</td>")
            else:
                checked = " checked" if cell == yes else ""
                parts.append(f'<td><input type="checkbox" aria-label="{escape(name)} · {escape(text)}" '
                             f'name="permissions[{rid}][]" value="{permission}"{checked}></td>')
        parts.append("</tr>")
    parts.append("</tbody></table></div>")
    if writable:
        parts.append(admin_confirmation(session, "/roles/permissions", revision))
        parts.append('<button type="submit">Save permissions</button></form>')
    return page(parts)


def _directory(db, roles, locale, writable, workflows):
    configured = {r[0] for r in bounded_rows(db, """
        SELECT id FROM roles WHERE EXISTS (SELECT 1 FROM workflows WHERE role_id=roles.id)
    """, (), MAX_ROWS)}
    parts = [_start("Roles", STYLE), '<h1>Roles</h1><nav><a href="/roles/permissions">Permissions</a>']
    if workflows:
        parts.append('<a href="/workflows">Workflows</a>')
    if writable:
        parts.append('<a href="/roles/new">New role</a>')
    parts.append("</nav>")
    for rid, row in roles.items():
        kind = "Built-in" if row["builtin"] else f'Position {row["position"]}'
        if not row["builtin"] and rid not in configured:
            kind += " · No workflow defined"
        parts.append(f'<div class="entry" id="role-{rid}"><div><strong>{escape(_name(row, locale))}</strong>'
                     f'<br><small>{kind} · {len(permissions_for([row]))} permissions</small></div>')
        if writable:
            parts.append(f'<a href="/roles/{rid}/edit">Edit</a><a href="/roles/new?copy={rid}">Copy</a>')
        parts.append("</div>")
    return page(parts)


def _check(key, value, title, selected):
    checked = " checked" if selected else ""
    return f'<label class="check"><input type="checkbox" name="{key}" value="{value}"{checked}>{escape(title)}</label>'


def _editor(db, roles, rid, source, locale, revision, trackers, activities, managed, members, session, deletable):
    row = roles[rid] if rid else DEFAULTS
    parent = roles[source] if source else row
    builtin = row["builtin"]
    title = _name(row, locale) if rid else "New role"
    action = f"/roles/{rid}" if rid else "/roles"
    parts = [_start(title, STYLE), f'<a href="/roles">Roles</a><h1>{escape(title)}</h1>',
             f'<form method="post" action="{action}">', _hidden("revision", revision)]
    if rid:
        parts.append(_hidden("_method", "put"))
    parts.append('<div class="grid"><fieldset><legend>Role</legend>')
    if not builtin:
        parts.append(f'<label>Name<input required maxlength="255" name="role[name]" value="{escape(row["name"])}"></label>')
        parts.append(_select("role[assignable]", "Issues can be assigned", {"1": "Yes", "0": "No"},
                             str(int(bool(parent["assignable"])))))
        if rid:
            count = sum(not r["builtin"] for r in roles.values())
            parts.append(f'<label>Position<input type="number" name="role[position]" min="1" max="{count}" '
                         f'value="{row["position"]}"></label>')
    for key, choices in VISIBILITY.items():
        if builtin != ANONYMOUS or key == "users_visibility":
            parts.append(_select(f"role[{key}]", key.replace("_", " ").capitalize(), choices, parent[key]))
    if builtin != ANONYMOUS:
        current = str(parent["default_time_entry_activity_id"] or "")
        options = {"": "None", **{str(i): name for i, name in activities.items()}}
        options.setdefault(current, "Current activity")
        parts.append(_select("role[default_time_entry_activity_id]", "Default activity", options, current))
    if not rid:
        options = {"": "None", **{str(i): _name(r, locale) for i, r in roles.items()}}
        parts.append(_select("copy_workflow_from", "Copy workflow from", options, str(source or "")))
    parts.append("</fieldset>")
    if not builtin:
        parts.extend(['<fieldset><legend>Member management</legend>',
                      _select("role[all_roles_managed]", "Manage", {"1": "All roles", "0": "Selected roles"},
                              str(int(parent["all_roles_managed"]))), _hidden("role[managed_role_ids][]", ""),
                      '<div class="choices">'])
        for key, other in roles.items():
            if not other["builtin"]:
                parts.append(_check("role[managed_role_ids][]", key, other["name"], (source or rid, key) in managed))
        parts.append("</div></fieldset>")
    parts.append('</div><h2>Permissions</h2><div class="grid">')
    grants = permissions_for([parent])
    if not rid and not source:
        grants = permissions_for([r for r in roles.values() if r["builtin"] == NON_MEMBER])
    for module, perms in sorted(MODULES.items()):
        choices = [key for key, limit in perms.items() if builtin <= limit]
        if not choices:
            continue
        heading = _translate(locale, "project_module_", module) or "Project"
        parts.append(f"<fieldset><legend>{escape(heading)}</legend>")
        for key in choices:
            parts.append(_check("role[permissions][]", key, _translate(locale, "permission_", key), key in grants))
        parts.append("</fieldset>")
    parts.extend([_hidden("role[permissions][]", ""), '</div><h2>Issue trackers</h2><div class="grid">'])
    flags, selected = tracker_settings(parent["settings"])
    for key in TRACKED:
        if LIMITS[key] < builtin:
            continue
        title = _translate(locale, "permission_", key)
        parts.append(f'<fieldset><legend>{escape(title)}</legend>')
        parts.append(_select(f"role[permissions_all_trackers][{key}]", "Apply to",
                             {"1": "All trackers", "0": "Selected trackers"}, flags.get(key, "1")))
        field = f"role[permissions_tracker_ids][{key}][]"
        parts.extend([_hidden(field, ""), '<div class="choices">'])
        for tid, name in trackers.items():
            parts.append(_check(field, tid, name, tid in selected.get(key, set())))
        parts.append("</div></fieldset>")
    parts.append('</div>')
    parts.append(admin_confirmation(session, action, revision, "put" if rid else "post"))
    parts.append('<div class="actions"><button>Save role</button><a href="/roles">Cancel</a></div></form>')
    if rid and not builtin:
        if members is not None:
            parts.append("<h2>Projects using this role</h2>")
            for pid, name in bounded_rows(db, """
                SELECT p.id,p.name FROM projects p WHERE EXISTS (
                    SELECT 1 FROM members m JOIN member_roles mr ON mr.member_id=m.id
                    WHERE m.project_id=p.id AND mr.role_id=?
                ) ORDER BY p.lft,p.id
            """, (rid,)):
                link = f'<a href="/projects/{pid}/settings/members">{escape(name)}</a>'
                parts.append(f'<p>{link if members else escape(name)}</p>')
        elif deletable:
            parts.extend([f'<form action="{action}" method="post">', _hidden("_method", "delete"),
                          _hidden("revision", revision), admin_confirmation(session, action, revision, "delete"),
                          '<label class="check"><input type="checkbox" required '
                          'name="confirm" value="1">Delete this role and its workflow rules</label>',
                          '<button class="danger">Delete role</button></form>'])
    return page(parts)


def _submission(route, method, headers, host, body, session):
    check_form_request(headers, host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=4096)
    keys = {"_method", "revision", "confirm", "copy_workflow_from"}
    if session:
        keys.update(("authenticity_token", "sudo_password"))
    meta = unique_fields([(k, v) for k, v in fields if k in keys])
    pairs = [(k, v) for k, v in fields if k not in keys]
    if "_method" in meta:
        if method != "POST" or meta["_method"] not in ("put", "patch", "delete"):
            raise InvalidProjectQuery
        method = meta["_method"].upper()
    if (method == "POST") == bool(route["id"]):
        raise InvalidProjectQuery
    if "copy_workflow_from" in meta and (route["matrix"] or route["id"]):
        raise InvalidProjectQuery
    if (method == "DELETE" and pairs) or (method != "DELETE" and "confirm" in meta):
        raise InvalidProjectQuery
    if route["matrix"]:
        operation = WriteOperation.UPDATE_PERMISSIONS
    elif method == "DELETE":
        operation = WriteOperation.DELETE_ROLE
    else:
        operation = WriteOperation.UPDATE_ROLE if route["id"] else WriteOperation.CREATE_ROLE
    return method, operation, meta, pairs


def role_admin(path, route, method, credential, query, headers, body, *, host, language, writable, members,
               workflows=False, session=None, attempts=None, deletable=True):
    writing = method not in READ
    if (writing or route["edit"] or route["new"]) and not writable:
        raise ProjectUnavailable
    if writing and query:
        raise InvalidProjectQuery
    rid = identifier(route["id"]) if route["id"] else None
    operation = None
    if writing:
        method, operation, meta, pairs = _submission(route, method, headers, host, body, session)
        if method == "DELETE" and not deletable:
            raise ProjectUnavailable
    with editor_snapshot(path, credential, session, operation) as (db, caller):
        if not caller.admin:
            raise ProjectUnavailable
        if writing and session:
            failure = verify_admin(session, attempts, caller, route[0], meta, method.lower())
            if failure:
                return failure
        locale = anonymous_locale(caller_language(db, caller.uid, language_settings(db)), language)
        roles = {r["id"]: dict(r) for r in bounded_rows(db, """
            SELECT id,name,builtin,position,assignable,permissions,settings,issues_visibility,users_visibility,
                   time_entries_visibility,all_roles_managed,default_time_entry_activity_id
            FROM roles ORDER BY builtin,position,id
        """, (), MAX_ROWS)}
        if rid and rid not in roles:
            raise ProjectNotFound
        stage = "matrix" if route["matrix"] else rid
        digest = sha256(repr((caller.uid, stage, roles)).encode())
        if not route["matrix"]:
            params = query_parameters(query, {"copy"} if route["new"] else set())
            if not writing and not (rid or route["new"]):
                return _directory(db, roles, locale, writable, workflows)
            trackers = dict(bounded_rows(db, "SELECT id,name FROM trackers ORDER BY position,id", (), MAX_ROWS))
            activities = dict(bounded_rows(db, """
                SELECT id,name FROM enumerations WHERE type='TimeEntryActivity' AND active=TRUE
                AND project_id IS NULL ORDER BY position,id
            """, (), MAX_ROWS))
            managed = [tuple(r) for r in bounded_rows(db, """
                SELECT role_id,managed_role_id FROM roles_managed_roles ORDER BY role_id,managed_role_id
            """, ())]
            assigned = rid and db.execute("SELECT 1 FROM member_roles WHERE role_id=?", (rid,)).fetchone() is not None
            digest.update(repr((trackers, activities, managed, assigned)).encode())
            if not rid:
                # A new role can copy the rules of any source selected at submission.
                for rule in workflow_rules(db):
                    digest.update(repr(rule).encode())
            elif session and deletable and not assigned and not roles[rid]["builtin"]:
                # A deletion also removes the role's workflow, field and saved query links.
                for rule in workflow_rules(db):
                    if rule.role == rid:
                        digest.update(repr(rule).encode())
                for table, column in (("custom_fields_roles", "custom_field_id"), ("queries_roles", "query_id")):
                    links = bounded_rows(db, f"SELECT {column} FROM {table} WHERE role_id=? ORDER BY {column}", (rid,))
                    digest.update(repr((table, [row[0] for row in links])).encode())
        revision = digest.hexdigest()
        if not writing:
            if route["matrix"]:
                return _report(query, roles, locale, bool(route["csv"]), writable, revision, session)
            source = identifier(params["copy"]) if params.get("copy") else None
            if source and source not in roles:
                raise ProjectNotFound
            return _editor(db, roles, rid, source, locale, revision, trackers, activities, managed,
                           members if assigned else None, session, deletable)
        if operation == WriteOperation.UPDATE_PERMISSIONS:
            changes = matrix_changes(roles, pairs)
            if session:
                revision = _matrix_revision(revision, changes)
        if meta.get("revision") != revision:
            return _failure("Roles have changed. Reload the form and try again.", 409)
        error = None
        if operation == WriteOperation.UPDATE_PERMISSIONS:
            update_matrix(db, roles, changes)
        elif operation == WriteOperation.DELETE_ROLE:
            if meta.get("confirm") != "1":
                return _failure("Confirm deletion first.")
            error = delete_role(db, roles, rid)
        else:
            workflow = identifier(meta["copy_workflow_from"]) if meta.get("copy_workflow_from") else None
            error = save_role(db, roles, rid, pairs, trackers, activities, workflow)
        return _failure(error) if error else WriteResponse(302, location=b"/roles")
