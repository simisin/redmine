# SPDX-License-Identifier: GPL-2.0-or-later
"""Standalone user project assignments, project members and role exports."""

import re
from hashlib import sha256
from html import escape

from python_catalog import MAX_ROWS, MAX_VALUES, _identity
from python_core_group_admin import PAGES, READ, STYLE, _collection, _filter, _name, _search, _user_order
from python_core_issue_bulk_form import page
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_membership_writes import (
    OPERATIONS, GrantChanges, _editable, _form, _validate_batch, apply_roles, assignment_revision, bounded_rows,
)
from python_core_memberships import PRINCIPALS, membership_items
from python_core_issues import editor_snapshot
from python_core_workflow_forms import project_action, project_form as action_form
from python_core_principal_projects import (
    checkboxes, distinct_roles, project_form, project_options, project_tab, role_choices, role_labels, save_projects,
)
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, display_name, project_row, query_parameters, visible_project,
)
from python_core_time_columns import CSVTooLarge, csv_document
from python_core_user_editor import verify_admin
from python_core_users import principal_scope
from python_core_wiki_render import _start
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

MEMBER_ADMIN = re.compile(
    r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/(?:(?P<settings>settings(?:/members)?)|"
    r"memberships(?P<action>\.csv|/new|/autocomplete)?)|/memberships/(?P<mid>[1-9][0-9]{0,18})(?P<edit>/edit)?"
)


def member_methods(route):
    if route["action"] or route["edit"] or route["settings"]:
        return READ
    return ("POST", "PUT", "PATCH", "DELETE") if route["mid"] else ("POST",)


def _submission(mid, method, query, headers, host, body, session=None, *, admin=False):
    if method in READ:
        return method, None, {}, []
    if query:
        raise InvalidProjectQuery
    check_form_request(headers, host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=4096)
    keys = {"revision", "_method", "confirm"}
    if session:
        keys.add("authenticity_token")
        if admin:
            keys.add("sudo_password")
    meta = unique_fields([(k, v) for k, v in fields if k in keys])
    pairs = [(k, v) for k, v in fields if k not in keys]
    if "_method" in meta:
        if method != "POST" or meta["_method"] not in ("put", "patch", "delete"):
            raise InvalidProjectQuery
        method = meta.pop("_method").upper()
    if method not in OPERATIONS or (method == "POST") == bool(mid):
        raise InvalidProjectQuery
    if (pairs and method == "DELETE") or ("confirm" in meta and method != "DELETE"):
        raise InvalidProjectQuery
    return method, OPERATIONS[method], meta, pairs


def _revision(db, caller, target, mid, options, *, user=False):
    digest = sha256(repr((caller.uid, user, tuple(target), mid, options)).encode())
    condition = "m.user_id=?" if user else "m.project_id=?"
    for row in bounded_rows(db, f"""
        SELECT m.id,m.user_id,m.project_id,m.mail_notification,p.status,mr.id,mr.role_id,mr.inherited_from
        FROM members m JOIN projects p ON m.project_id=p.id LEFT JOIN member_roles mr ON m.id=mr.member_id
        WHERE {condition} ORDER BY m.id,mr.id
    """, (target["id"],)):
        digest.update(repr(tuple(row)).encode())
    return digest.hexdigest()


def _error(message, back, status=422):
    return page([_start("Membership", STYLE), f'<p role="alert">{escape(message)}</p><a href="{back}">Back</a>'], status)


def _change(method, meta, revision, back, save):
    if meta.get("revision") != revision:
        return _error("Memberships have changed. Reload the form before saving.", back, 409)
    if method == "DELETE" and meta.get("confirm") != "1":
        return _error("Confirm the removal first.", back)
    error = save()
    return _error(error, back) if error else WriteResponse(302, location=back.encode())


def user_projects(path, route, method, credential, query, headers, body, host, writable, grants, session=None, attempts=None):
    uid = identifier(route["id"])
    mid = identifier(route["mid"]) if route["mid"] else None
    if route["roles"] and not (writable and grants):
        raise ProjectUnavailable
    if route["roles"] and query:
        raise InvalidProjectQuery
    method, operation, meta, pairs = _submission(mid, method, query, headers, host, body, session, admin=True)
    with editor_snapshot(path, credential, session, operation) as (db, caller):
        if not caller.admin:
            raise ProjectUnavailable
        user = db.execute("""
            SELECT id,login,status,mail_notification FROM users WHERE id=? AND type='User' AND status IN (1,2,3)
        """, (uid,)).fetchone()
        if not user:
            raise ProjectNotFound
        back = f"/users/{uid}/edit?tab=memberships"
        parts = [_start("Projects", STYLE), '<a href="/users">Users</a>', f'<h1>{escape(user["login"])}</h1>']
        if writable:
            parts.append(f'<nav class="tabs"><a href="/users/{uid}/edit">Account</a>'
                         f'<a href="{back}" aria-current="page">Projects</a></nav>')
        if not route["roles"]:
            return page(parts + project_tab(db, caller, uid, writable and grants, user=user))
        options = project_options(db, mid)
        revision = _revision(db, caller, user, mid, options, user=True)
        if session:
            revision = assignment_revision(db, revision)
        if operation:
            if session:
                failure = verify_admin(session, attempts, caller, route[0], meta, method.lower())
                if failure:
                    return failure
            return _change(method, meta, revision, back,
                           lambda: save_projects(db, caller, uid, mid, method, pairs, options))
        return page(parts + project_form(db, uid, mid, revision, options, user=True, session=session))


def _principal(item):
    for key in PRINCIPALS.values():
        if key in item:
            return key, item[key]
    raise ValueError("Missing principal")


def _csv(items, project, settings, language, query):
    params = query_parameters(query, {"encoding"})
    locale = anonymous_locale(settings, language)
    header = [label(locale, key) for key in ("field_principal", "field_type", "label_role", "label_project")]
    group, user = label(locale, "label_group"), label(locale, "label_user")
    rows = []
    for item in items:
        kind, principal = _principal(item)
        for role in distinct_roles(item):
            rows.append([principal["name"], group if kind.startswith("group") else user, role["name"], project["name"]])
    name = project["identifier"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", name):
        raise ProjectUnavailable
    return csv_document(header, rows, locale, params.get("encoding", "").lower(), filename=name + "-members.csv")


def _candidates(db, caller, pid):
    visible, args = principal_scope(db, caller)
    return (f"""u.status=1 AND u.type IN ('User','Group','GroupAnonymous','GroupNonMember') AND ({visible})
                 AND NOT EXISTS (SELECT 1 FROM members m WHERE m.user_id=u.id AND m.project_id=?)""", [*args, pid])


def _picker(db, caller, pid, settings, language, query, url):
    params = query_parameters(query, PAGES | {"q"})
    term = params.get("q", "")
    where, args = _candidates(db, caller, pid)
    where += _search(term, args)
    fmt = db.execute("SELECT value FROM settings WHERE name='user_format'").fetchone()
    columns = "u.id,u.firstname,u.lastname,u.login,u.type"
    rows, links = _collection(db, columns, where, args, "u.type DESC," + _user_order(db), url, params)
    choices = {}
    for row in rows:
        if row["type"] == "User":
            choices[row["id"]] = display_name(row, fmt[0] if fmt else "firstname_lastname")["name"]
        else:
            choices[row["id"]] = _name(row, settings, language) + " (group)"
    return _filter(url, "q", term, "Search users and groups") + links, choices


def _save(db, caller, pid, mid, member, method, pairs, editable):
    fields = _form(pairs)
    if (mid and fields.keys() - {"role_ids"}) or ("user_id" in fields and "user_ids" in fields):
        raise InvalidProjectQuery
    roles = [identifier(v) for v in fields.get("role_ids", []) if v]
    users = [identifier(v) for v in fields.get("user_ids", [fields.get("user_id")]) if v]
    if any(len(ids) > MAX_ROWS or len(set(ids)) != len(ids) for ids in (roles, users)):
        raise InvalidProjectQuery
    if set(roles) - editable:
        raise ProjectUnavailable
    grants = GrantChanges(db)
    if mid:
        if not apply_roles(db, grants, mid, member, pid, editable, roles, method):
            return "Select a role. Inherited and unmanaged roles cannot be removed here."
    else:
        if not users or not roles:
            return "Select at least one user or group and one role."
        where, args = _candidates(db, caller, pid)
        marks = ",".join("?" for _ in users)
        count = db.execute(f"SELECT COUNT(*) FROM users u WHERE {where} AND u.id IN ({marks})",
                           (*args, *users)).fetchone()[0]
        if count != len(users):
            raise ProjectUnavailable
        if _validate_batch(db, pid, users, roles):
            return "Check for overlapping memberships and try again."
        for uid in users:
            for rid in roles:
                grants.add(pid, uid, rid)
    return None


def _form_parts(item, base, back, revision, choices, editable, roles, session):
    selected, protected = set(), set()
    title = "Add members"
    if item:
        title = "Edit roles for " + escape(_principal(item)[1]["name"])
        for role in item["roles"]:
            selected.add(role["id"])
            if role.get("inherited") or role["id"] not in editable:
                protected.add(role["id"])
    parts = [f'<h2>{title}</h2>', action_form(base, revision, session, "put" if item else "post")]
    if not item:
        parts.append(checkboxes("Users and groups", "user_ids", choices))
    available = {rid: name for rid, name in roles.items() if rid in editable or rid in selected}
    parts.extend([checkboxes("Roles", "role_ids", available, selected, protected, "inherited or restricted"),
                  f'<div class="actions"><button type="submit">Save roles</button><a href="{back}">Cancel</a></div></form>'])
    if item and not protected:
        parts.extend([action_form(base, revision, session, "delete"),
                      '<label class="check"><input type="checkbox" required name="confirm" value="1">'
                      'Revoke this membership and its inherited grants</label>'
                      '<button class="danger" type="submit">Remove member</button></form>'])
    return parts


def member_admin(path, route, method, credential, query, headers, body, *, host, language, writable, session=None):
    if route["settings"] == "settings":
        if query_parameters(query, {"tab"}) != {"tab": "members"}:
            raise ProjectNotFound
    elif route["settings"] and query:
        raise InvalidProjectQuery
    export = route["action"] == ".csv"
    if not (export or route["settings"] or writable):
        raise ProjectUnavailable
    mid = identifier(route["mid"]) if route["mid"] else None
    method, operation, meta, pairs = _submission(mid, method, query, headers, host, body, session)
    with editor_snapshot(path, credential, session, operation) as (db, caller):
        key, member = route["key"], None
        if mid:
            member = db.execute("""
                SELECT m.project_id,m.user_id,u.type FROM members m JOIN users u ON u.id=m.user_id WHERE m.id=?
            """, (mid,)).fetchone()
            if not member:
                raise ProjectNotFound
            key = str(member["project_id"])
        settings = caller_language(db, caller.uid, language_settings(db))
        if export:
            project = visible_project(db, key, caller, "view_members")
        else:
            project = project_row(db, key, caller)
            editable = _editable(db, caller, project)
        pid = project["id"]
        base = f"/projects/{key}/memberships"
        back = f"/projects/{key}/settings/members"
        parts = [_start("Members", STYLE)]
        if session:
            parts.extend([session.workspace_nav(), f'<a href="/projects/{key}">Overview</a>'])
        parts.append(f'<h1>{escape(project["name"])} · Members</h1>')
        if export or route["settings"]:
            count = db.execute("SELECT count(*) FROM members WHERE project_id=?", (pid,)).fetchone()[0]
            if count > MAX_VALUES:
                return _error("Too many members for this view.", back)
            items = membership_items(db, _identity(project), None, 0, MAX_VALUES, language, caller.uid)
            if export:
                try:
                    return _csv(items, project, settings, language, query)
                except CSVTooLarge:
                    return _error("The member export is too large.", back)
            # Match Member.sorted without changing the ID order used for CSV and API reads.
            sorted_ids = db.execute(f"""
                SELECT m.id FROM members m JOIN users u ON u.id=m.user_id
                LEFT JOIN member_roles mr ON mr.member_id=m.id LEFT JOIN roles r ON r.id=mr.role_id
                WHERE m.project_id=? GROUP BY m.id,u.id ORDER BY min(r.position),u.type DESC,{_user_order(db)}
            """, (pid,))
            items = {item["id"]: item for item in items}
            order = {rid: i for i, rid in enumerate(role_choices(db))}
            if writable:
                parts.append(f'<a href="{base}/new">Add members</a> ')
            if caller.permits_scope("view_members"):
                parts.append(f'<a href="{base}.csv">Download CSV</a>')
            for mid, in sorted_ids:
                item = items[mid]
                name = escape(_principal(item)[1]["name"])
                parts.append(f'<div class="entry" id="member-{item["id"]}"><div><strong>{name}</strong>'
                             f'<br>{role_labels(item, order)}</div>')
                if writable:
                    parts.append(f'<a href="/memberships/{item["id"]}/edit">Edit roles</a>')
                parts.append("</div>")
            return page(parts if items else parts + ["<p>No members.</p>"])
        if mid:
            base = f"/memberships/{mid}"
        if operation and session:
            action = project_action(base, method.lower(), meta.get("revision", ""))
            session.check_form_token(action, meta.get("authenticity_token", ""))
        roles = role_choices(db)
        revision = _revision(db, caller, project, mid, (roles, sorted(editable)))
        if session:
            revision = assignment_revision(db, revision)
        if operation:
            return _change(method, meta, revision, back,
                           lambda: _save(db, caller, pid, mid, member, method, pairs, editable))
        parts.append(f'<a href="{back}">Members</a>')
        item, choices = None, {}
        if mid:
            if query:
                raise InvalidProjectQuery
            item, = membership_items(db, _identity(project), mid, 0, 1, language, caller.uid)
        else:
            filters, choices = _picker(db, caller, pid, settings, language, query, base + "/new")
            parts.append(filters)
        return page(parts + _form_parts(item, base, back, revision, choices, editable, roles, session))
