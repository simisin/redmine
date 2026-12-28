# SPDX-License-Identifier: GPL-2.0-or-later
"""Standalone group directory, visible profiles and administrator forms."""

import re
from datetime import UTC, datetime
from hashlib import sha256
from html import escape
from urllib.parse import urlencode

from python_core_issues import editor_snapshot
from python_core_principal_projects import project_form, project_options, project_tab, save_projects
from python_core_group_writes import OPERATIONS, USER_OPERATIONS, _change_users, _delete, _form_users, save_group
from python_core_groups import BUILTINS, GROUP_TYPES, group_items
from python_core_issue_bulk_form import page, token_input
from python_core_issue_fields import check_custom, custom_html
from python_core_issue_list import _select
from python_core_locale import anonymous_locale, caller_language, label, language_settings, principal_label
from python_core_membership_writes import OPERATIONS as ROLE_OPERATIONS, assignment_revision
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, assignees, pagination, query_parameters, resource_snapshot,
)
from python_core_storage import FileChanges
from python_core_text import like_literal
from python_core_time_html import _hidden
from python_core_time_policy import local_day
from python_core_user_editor import STYLE as EDITOR_STYLE, YES_NO, admin_confirmation, principal_controls, verify_admin
from python_core_users import principal_scope
from python_core_wiki_render import _start
from python_core_write_fields import _form, _values
from python_core_writes import (
    WriteResponse, check_form_request, decode_body, form_action, identifier, unique_fields, validation_messages,
)

GROUP_ADMIN = re.compile(
    r"/groups(?:/(?P<new>new)|/(?P<id>[1-9][0-9]{0,18})(?P<action>/edit|/delete|/users(?:/new)?"
    r"|/memberships(?:/new|/(?P<mid>[1-9][0-9]{0,18})(?:/edit)?)?)?)?"
)
PAGES = {"limit", "page", "offset", "per_page"}
READ = ("GET", "HEAD")
STYLE = EDITOR_STYLE + """
h1,h2,dd,li,.entry{overflow-wrap:anywhere}header,.entry{display:flex;align-items:center;gap:.8rem;
justify-content:space-between;flex-wrap:wrap}.entry{padding:.9rem .3rem;border-bottom:1px solid #dbe4ec}
.entry div{flex:1;min-width:9rem}.count{font-size:.88rem;background:#e9f1fb;padding:.25rem .65rem;border-radius:1rem}
.filters{padding:.9rem;background:#f2f6fb;border-radius:.6rem}.filters label{flex:1 1 14rem}
.filters input{max-width:none}nav.tabs{align-items:center;border-bottom:1px solid #d7e1ec;gap:.5rem}
.tabs a{padding:.7rem;text-decoration:none}.tabs [aria-current]{border-bottom:.2rem solid #15685e;
color:#15685e;font-weight:bold}.check{display:flex;align-items:center;gap:.6rem;cursor:pointer}
button.danger{background:#97291f;border-color:#97291f}.danger-link{color:#97291f}small{color:#47617c}
@media(max-width:36rem){.filters label{flex-basis:100%}.entry div{flex-basis:100%}.tabs a{padding:.5rem}}
"""


def profile_request(route, method):
    return route["id"] and not route["action"] and method in READ


def group_methods(route, writable):
    action = route["action"]
    if route["new"] or action and action.endswith(("/edit", "/new", "/delete")):
        return READ
    if not writable:
        return () if action else READ
    if action == "/users":
        return ("POST", "DELETE")
    if action == "/memberships":
        return ("POST",)
    writes = ("POST", "PUT", "PATCH", "DELETE") if route["id"] else ("POST",)
    return writes if route["mid"] else READ + writes


def _name(row, settings, language):
    if row["type"] in BUILTINS:
        return principal_label(settings, language, row["type"])
    return row["lastname"]


def _search(term, args):
    if not term.strip():
        return ""
    words = term.split()
    if len(words) > 32 or "\0" in term:
        raise InvalidProjectQuery
    pattern = "%" + like_literal(term) + "%"
    args.extend([pattern, pattern])
    conditions = []
    for word in words:
        args.extend(["%" + like_literal(word) + "%"] * 2)
        conditions.append("(u.firstname LIKE ? ESCAPE '\\' OR u.lastname LIKE ? ESCAPE '\\')")
    return (" AND (u.login LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM email_addresses e "
            "WHERE e.user_id=u.id AND e.address LIKE ? ESCAPE '\\') OR (" + " AND ".join(conditions) + "))")


def _collection(db, columns, where, args, order, url, params):
    if "per_page" in params:
        if "limit" in params:
            raise InvalidProjectQuery
        params["limit"] = params.pop("per_page")
    offset, limit = pagination(params)
    total = db.execute("SELECT count(*) FROM users u WHERE " + where, args).fetchone()[0]
    rows = db.execute(f"SELECT {columns} FROM users u WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                      (*args, limit, offset)).fetchall()
    summary = f"{offset + 1}–{offset + len(rows)} of {total}" if rows else f"{total} results"
    links = [f'<nav aria-label="Pages"><span>{summary}</span>']
    for title, start in (("Previous", max(0, offset - limit)), ("Next", offset + limit)):
        if start != offset and (start < offset or start < total):
            query = urlencode({**params, "offset": start})
            links.append(f'<a href="{url}?{escape(query)}">{title}</a>')
    return rows, "".join(links) + "</nav>"


def _filter(path, name, value, title):
    return (f'<form class="filters" action="{path}" method="get"><label>{title}'
            f'<input type="search" name="{name}" value="{escape(value)}"></label>'
            f'<button type="submit">Apply</button><a href="{path}">Reset</a></form>')


def _directory(db, query, settings, language, writable, users):
    params = query_parameters(query, PAGES | {"name"})
    term = params.get("name", "")
    args = list(GROUP_TYPES)
    where = "u.type IN (?,?,?)" + _search(term, args)
    rows, pages = _collection(db, """u.id,u.lastname,u.type,(SELECT count(*) FROM groups_users gu
        JOIN users member ON member.id=gu.user_id AND member.type='User' WHERE gu.group_id=u.id) AS total""",
        where, args, "u.type,u.lastname,u.id", "/groups", params)
    parts = [_start("Groups", STYLE), '<header><div><small>Administration</small><h1>Groups</h1></div>']
    if users:
        parts.append('<a href="/users">Users</a>')
    if writable:
        parts.append('<a href="/groups/new">New group</a>')
    parts.extend(["</header>", _filter("/groups", "name", term, "Group name")])
    for row in rows:
        gid = row["id"]
        title = escape(_name(row, settings, language))
        count = "Built-in" if row["type"] in BUILTINS else f'{row["total"]} users'
        parts.append(f'<div class="entry" id="group-{gid}"><div><a href="/groups/{gid}">{title}</a></div>'
                     f'<span class="count">{count}</span><a href="/groups/{gid}/edit">Manage</a></div>')
    if not rows:
        parts.append("<p>No groups on this page.</p>")
    return page([*parts, pages])


def _user_order(db):
    setting = db.execute("SELECT value FROM settings WHERE name='user_format'").fetchone()
    fmt = setting[0] if setting else ""
    if fmt in ("lastname_firstname", "lastnamefirstname", "lastname_comma_firstname"):
        return "u.lastname,u.firstname,u.id"
    return {"username": "u.login,u.id", "firstname": "u.firstname,u.id", "lastname": "u.lastname,u.id"}.get(
        fmt, "u.firstname,u.lastname,u.id")


def _profile(path, gid, query, credential, language, session):
    params = query_parameters(query, PAGES)
    snapshot = editor_snapshot(path, credential, session) if session else resource_snapshot(path, credential)
    with snapshot as (db, caller):
        item, = group_items(db, gid, False, caller)
        title = item["name"]
        if "builtin" in item:
            settings = caller_language(db, caller.uid if caller else None, language_settings(db))
            kind = next(k for k, v in BUILTINS.items() if v == item["builtin"])
            title = principal_label(settings, language, kind)
        parts = [_start(title, STYLE), f'<header><h1>{escape(title)}</h1>']
        if caller and caller.admin:
            parts.append(f'<a href="/groups/{gid}/edit">Edit group</a>')
        parts.append("</header><dl>")
        for field in item.get("custom_fields", []):
            value = field["value"]
            if value:
                text = ", ".join(value) if isinstance(value, list) else value
                parts.append(f'<dt>{escape(field["name"])}</dt><dd>{escape(text)}</dd>')
        parts.append("</dl><h2>Members</h2><ul>")
        visible, args = principal_scope(db, caller)
        where = "u.type='User' AND u.id IN (SELECT user_id FROM groups_users WHERE group_id=?)"
        if not caller or not caller.admin:
            where += f" AND u.status=1 AND ({visible})"
        rows, pages = _collection(db, "u.id", where, (gid, *args), _user_order(db), f"/groups/{gid}", params)
        people = assignees(db, {r["id"] for r in rows})
        parts.extend(f'<li>{escape(people[r["id"]]["name"])}</li>' for r in rows)
        return page([*parts, "</ul>", pages])


def _revision(db, caller, group, controls, policy, options):
    # Include inherited grants so a change to a parent project invalidates an open form.
    state = (caller.uid, tuple(group) if group else None, controls, policy, options)
    digest = sha256(repr(state).encode())
    if group:
        for sql in (
            "SELECT gu.user_id,u.login,u.status FROM groups_users gu LEFT JOIN users u ON u.id=gu.user_id "
            "WHERE gu.group_id=? ORDER BY gu.user_id",
            "SELECT m.id,p.id,p.status,mr.id,mr.role_id,mr.inherited_from FROM members m "
            "LEFT JOIN projects p ON p.id=m.project_id LEFT JOIN member_roles mr ON m.id=mr.member_id "
            "WHERE m.user_id=? ORDER BY m.id,mr.id",
        ):
            for row in db.execute(sql, (group["id"],)):
                digest.update(repr(tuple(row)).encode())
    return digest.hexdigest()


def _general(gid, name, controls, policy, required, revision, errors, session, deletable):
    action = f"/groups/{gid}" if gid else "/groups"
    parts = [f'<p role="alert">{escape(message)}</p>' for message in errors]
    parts.extend([f'<form method="post" action="{action}">', _hidden("revision", revision),
                  _hidden("_method", "put") if gid else "", '<fieldset><legend>Group details</legend>',
                  f'<label>Name<input required maxlength="255" name="group[name]" value="{escape(name)}"></label>'])
    if policy in ("1", "3"):
        parts.append(_select("group[twofa_required]", "Require two-factor authentication", YES_NO, str(required or 0)))
    else:
        parts.append("<p>Two-factor authentication is controlled by the site policy.</p>")
    parts.extend(_hidden(f"group[custom_field_values][{fid}][]", "")
                 for fid, (field, *_) in controls.items() if field["multiple"])
    parts.extend([custom_html(controls, model="group"), '</fieldset>',
                  admin_confirmation(session, action, revision, "put" if gid else "post"), '<div class="actions">',
                  '<button type="submit">Save</button>' if gid else '<button type="submit">Create</button>'])
    if not gid:
        parts.append('<button type="submit" name="continue" value="1">Create and continue</button>')
    parts.append('<a href="/groups">Cancel</a></div></form>')
    if gid and deletable:
        parts.append(f'<p><a class="danger-link" href="{action}/delete">Review deletion</a></p>')
    return parts


def _people(db, gid, params, adding, revision, writable, session):
    base = f"/groups/{gid}/users"
    args = [gid]
    where = "u.type='User' AND "
    parts = []
    if adding:
        term = params.get("q", "")
        parts.append(_filter(base + "/new", "q", term, "Name, login or email"))
        where += "u.status=1 AND NOT "
        if "per_page" not in params:
            params.setdefault("limit", "100")
    elif writable:
        parts.append(f'<p><a href="{base}/new">Add users</a></p>')
    where += "EXISTS (SELECT 1 FROM groups_users gu WHERE gu.group_id=? AND gu.user_id=u.id)"
    if adding:
        where += _search(term, args)
    url = base + "/new" if adding else f"/groups/{gid}/edit"
    rows, pages = _collection(db, "u.id,u.login,u.status", where, args, _user_order(db), url, params)
    if not rows:
        return parts + ["<p>No users on this page.</p>", pages]
    people = assignees(db, {r["id"] for r in rows})
    if writable:
        parts.extend([f'<form action="{base}" method="post">', _hidden("revision", revision)])
        if adding:
            parts.append(admin_confirmation(session, base, revision))
        else:
            parts.append(_hidden("_method", "delete"))
            parts.append(token_input(session, form_action(base, "review", revision)))
    for row in rows:
        uid = row["id"]
        name = escape(people[uid]["name"])
        detail = escape(row["login"]) + (" · Inactive" if row["status"] != 1 else "")
        check = f'<input type="checkbox" name="user_ids[]" value="{uid}">' if writable else ""
        tag = "label" if writable else "div"
        parts.append(f'<{tag} class="check">{check}<span>{name} <small>{detail}</small></span></{tag}>')
    if writable:
        title = "Add selected users" if adding else "Review removal"
        parts.append(f'<div><button type="submit">{title}</button></div></form>')
    return parts + [pages]


def _links(db, gid, name, method, pairs, meta, revision, yes, session):
    ids = _form_users(pairs)
    if session and len(ids) != len(pairs):
        raise InvalidProjectQuery
    back = f"/groups/{gid}/edit?tab=users"
    if not ids:
        return _error("Select at least one user.", back)
    marks = ",".join("?" for _ in ids)
    rows = db.execute(f"""
        SELECT u.id,u.login,u.status,gu.user_id FROM users u LEFT JOIN groups_users gu
        ON gu.user_id=u.id AND gu.group_id=? WHERE u.type='User' AND u.id IN ({marks}) ORDER BY u.id
    """, (gid, *ids)).fetchall()
    adding = method == "POST"
    if len(rows) != len(ids) or any((r[3] is not None or r["status"] != 1) if adding else r[3] is None for r in rows):
        raise ProjectNotFound
    if not adding:
        review = sha256(repr((revision, sorted(ids))).encode()).hexdigest()
        if ("confirm" in meta or session and "review" in meta) and meta.get("review") != review:
            return _error("The selection has changed.", back, 409)
        if meta.get("confirm") != yes:
            parts = [_start("Remove users", STYLE), f"<h1>Remove users from {escape(name)}?</h1>",
                     "<p>Users will lose roles granted through this group.</p>",
                     f'<form action="/groups/{gid}/users" method="post">', _hidden("_method", "delete"),
                     _hidden("revision", revision), _hidden("review", review),
                     admin_confirmation(session, f"/groups/{gid}/users", review, "delete")]
            parts.extend(f'<strong>{escape(r["login"])}</strong>' + _hidden("user_ids[]", r["id"]) for r in rows)
            parts.extend([f'<label>Type {escape(yes)} to confirm<input required name="confirm"></label>',
                          f'<div class="actions"><button type="submit" class="danger">Remove users</button>'
                          f'<a href="{back}">Cancel</a></div></form>'])
            return page(parts, 422 if "confirm" in meta else 200)
    _change_users(db, gid, ids if adding else [], [] if adding else ids)
    return WriteResponse(302, location=back.encode())


def _error(message, link, status=422):
    return page([_start("Group", STYLE), f'<p role="alert">{escape(message)}</p><a href="{link}">Back</a>'], status)


def _submission(route, method, headers, host, body, session):
    check_form_request(headers, host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=4096)
    keys = {"revision", "_method", "confirm", "continue", "review"}
    if session:
        keys.update(("authenticity_token", "sudo_password"))
    meta = unique_fields([(k, v) for k, v in fields if k in keys])
    pairs = [(k, v) for k, v in fields if k not in keys]
    if "_method" in meta:
        if method != "POST" or meta["_method"] not in ("put", "patch", "delete"):
            raise InvalidProjectQuery
        method = meta.pop("_method").upper()
    if route["action"] == "/users":
        operations = USER_OPERATIONS
    else:
        operations = ROLE_OPERATIONS if route["action"] else OPERATIONS
        if (method == "POST") == bool(route["mid"] if route["action"] else route["id"]):
            raise InvalidProjectQuery
    allowed = {"revision"}
    if session:
        allowed.update(("authenticity_token", "sudo_password"))
    if method == "DELETE":
        allowed.add("confirm")
        if route["action"] == "/users":
            allowed.add("review")
    elif not route["id"]:
        allowed.add("continue")
    if method not in operations or meta.keys() - allowed or meta.get("continue", "1") != "1":
        raise InvalidProjectQuery
    if session and route["action"] == "/users" and method == "DELETE" and "review" not in meta:
        if "confirm" in meta or "sudo_password" in meta:
            raise InvalidProjectQuery
        session.check_form_token(form_action(route[0], "review", meta.get("revision", "")),
                                 meta.get("authenticity_token", ""))
        return method, None, meta, pairs
    return method, operations[method], meta, pairs


def group_admin(path, route, method, credential, query, headers, body, *, host, language, writable, projects, grants,
                files=None, session=None, attempts=None, users=False, deletable=True):
    gid = identifier(route["id"]) if route["id"] else None
    if profile_request(route, method):
        return _profile(path, gid, query, credential, language, session)
    action = route["action"] or ""
    mid = identifier(route["mid"]) if route["mid"] else None
    role_form = action.startswith("/memberships")
    writing = method not in READ
    operation = None
    changing = writing or route["new"] or action in ("/users/new", "/delete") or role_form
    if (role_form and not (projects and grants)) or (changing and not writable):
        raise ProjectUnavailable
    if writing:
        if query:
            raise InvalidProjectQuery
        method, operation, meta, pairs = _submission(route, method, headers, host, body, session)
    deleting = action == "/delete" or (method == "DELETE" and not action)
    if deleting and not deletable:
        raise ProjectUnavailable
    with (FileChanges(path, files) as storage,
          editor_snapshot(path, credential, session, operation) as (db, caller)):
        if not caller.admin:
            raise ProjectUnavailable
        settings = caller_language(db, caller.uid, language_settings(db))
        if not gid and not route["new"] and not writing:
            return _directory(db, query, settings, language, writable, users)
        group = None
        if gid:
            group = db.execute("SELECT id,type,lastname,twofa_required,updated_on FROM users WHERE id=?", (gid,)).fetchone()
            if not group or group["type"] not in GROUP_TYPES:
                raise ProjectNotFound
        builtin = group and group["type"] in BUILTINS
        name = _name(group, settings, language) if group else ""
        params = query_parameters(query, {"tab"} | PAGES if action == "/edit" else
                                  {"q"} | PAGES if action == "/users/new" else set())
        tab = params.get("tab", "general")
        if action in ("/users/new", "/users"):
            tab = "users"
        if role_form:
            tab = "memberships"
        tabs = {"general": "General"}
        if not builtin and gid:
            tabs["users"] = "Users"
        if projects and gid:
            tabs["memberships"] = "Projects"
        if tab not in tabs or builtin and (writing and not role_form or action == "/delete"):
            raise ProjectUnavailable
        back = f"/groups/{gid}/edit" if gid else "/groups/new"
        options = project_options(db, mid) if role_form else None
        policy = db.execute("SELECT value FROM settings WHERE name='twofa'").fetchone()
        policy = policy[0] if policy else "1"
        controls = {}
        if writable and not builtin and tab == "general":
            controls = principal_controls(db, gid, local_day(db, caller.uid, datetime.now(UTC)), "Group")
        revision = _revision(db, caller, group, controls, policy, (tab, mid, deleting, options)) if writable else ""
        if session and writable and gid and (role_form or tab == "users"):
            revision = assignment_revision(db, revision)
        yes = label(anonymous_locale(settings, language), "general_text_Yes")
        required = group["twofa_required"] if group else 0
        errors = []
        if writing:
            if session and operation:
                approval = dict(meta, revision=meta["review"]) if "review" in meta else meta
                failure = verify_admin(session, attempts, caller, route[0], approval, method.lower())
                if failure:
                    return failure
            if meta.get("revision") != revision:
                return _error("The group has changed. Reload the form before saving.", back, 409)
            if role_form:
                dest = back + "?tab=memberships"
                if method == "DELETE" and meta.get("confirm") != "1":
                    return _error("Confirm the removal first.", dest)
                error = save_projects(db, caller, gid, mid, method, pairs, options)
                return _error(error, dest) if error else WriteResponse(302, location=dest.encode())
            if action == "/users":
                return _links(db, gid, name, method, pairs, meta, revision, yes, session)
            if method == "DELETE":
                if pairs or meta.get("confirm") != yes:
                    return _error("Confirm deletion first.", f"/groups/{gid}/delete")
                _delete(db, gid, storage)
                return WriteResponse(302, location=b"/groups")
            attrs = _form(pairs, "group", multiple_custom=True)
            if attrs.keys() - {"name", "twofa_required", "custom_field_values"}:
                raise InvalidProjectQuery
            if "twofa_required" in attrs:
                if policy not in ("1", "3") or attrs["twofa_required"] not in YES_NO:
                    raise ProjectUnavailable
                required = attrs["twofa_required"]
            check_custom(controls, attrs)
            _, problems = save_group(db, caller, group, attrs)
            if not problems:
                return WriteResponse(302, location=b"/groups/new" if "continue" in meta else b"/groups")
            errors = validation_messages(db, caller.uid, language, problems)
            name = attrs.get("name", name)
            for fid, raw in _values(attrs).items():
                controls[fid][2][:] = raw if isinstance(raw, list) else [raw]

        title = "New group" if not gid else name
        parts = [_start(title, STYLE), '<a href="/groups">Groups</a>', f'<h1>{escape(title)}</h1>']
        if gid:
            parts.append('<nav class="tabs" aria-label="Group settings">')
            for key, caption in tabs.items():
                current = ' aria-current="page"' if key == tab else ""
                parts.append(f'<a href="{back}?tab={key}"{current}>{caption}</a>')
            parts.append("</nav>")
        if action == "/delete":
            parts.extend(['<h2>Delete this group?</h2><p>Group memberships and inherited access will be removed. '
                          'User accounts will remain.</p>', f'<form method="post" action="/groups/{gid}">',
                          _hidden("revision", revision), _hidden("_method", "delete"),
                          admin_confirmation(session, f"/groups/{gid}", revision, "delete"),
                          f'<label>Type {escape(yes)} to confirm<input name="confirm" required></label>',
                          f'<div class="actions"><button type="submit" class="danger">Delete group</button>'
                          f'<a href="{back}">Cancel</a></div></form>'])
        elif role_form:
            parts.extend(project_form(db, gid, mid, revision, options, session=session))
        elif tab == "memberships":
            parts.extend(project_tab(db, caller, gid, writable and grants))
        elif tab == "users":
            parts.extend(_people(db, gid, params, action == "/users/new", revision, writable, session))
        elif builtin or not writable:
            parts.append("<p>Built-in group</p>" if builtin else "<p>Read-only access</p>")
        else:
            parts.extend(_general(gid, name, controls, policy, required, revision, errors, session, deletable))
        return page(parts, 422 if errors else 200)
