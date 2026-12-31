# SPDX-License-Identifier: GPL-2.0-or-later
"""Administrator user selection, status changes and reviewed removal."""

import re
import secrets
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from html import escape
from urllib.parse import parse_qsl, urlencode

from python_catalog import WriteOperation
from python_core_activity import LABELS, events, scope
from python_core_issues import _marks, editor_snapshot, project_access
from python_core_issue_bulk_form import page
from python_core_issue_list import _select
from python_core_issue_columns import _preferences
from python_core_member_admin import user_projects
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_project_pages import _timeline
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, pagination, query_parameters
from python_core_storage import FileChanges
from python_core_time_columns import CSVTooLarge, ENCODINGS
from python_core_time_policy import local_zone
from python_core_time_html import TIME_STYLE, _hidden, _select as multi_select
from python_core_user_deletion import change_status, check_removal_storage, remove_account
from python_core_user_editor import admin_confirmation, edit_user, verify_admin
from python_core_user_export import BASE, MAX_COLUMNS, user_export, user_table
from python_core_user_query_forms import Editor, STATES, actions as query_actions
from python_core_queries import CUSTOM_FIELD
from python_core_user_query import FILTERS, filter_pairs, index_parameters, user_query
from python_core_users import admin_includes, memberships
from python_core_wiki_render import _start
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

USER_ADMIN = re.compile(r"/users(?:(?P<csv>\.csv)|/bulk_(?P<action>lock|unlock|destroy)|/(?P<new>new)|/(?P<id>[1-9][0-9]{0,18})(?:(?P<edit>/edit)|"
                        r"(?P<roles>/memberships(?:/new|/(?P<mid>[1-9][0-9]{0,18})(?:/edit)?)?))?)?")
SORTS = {"login": "Login", "lastname,firstname": "Last name", "created_on:desc": "Newest",
         "last_login_on:desc": "Last sign-in", "status,login": "Status"}
COLUMNS = """
    SELECT u.id,u.login,u.firstname,u.lastname,u.status,u.admin,u.created_on,u.updated_on,u.last_login_on,
           (SELECT address FROM email_addresses WHERE user_id=u.id AND is_default=TRUE) AS address
"""
STYLE = TIME_STYLE + """
header,.toolbar,.pages{display:flex;align-items:center;justify-content:space-between;gap:.8rem;flex-wrap:wrap}
header p{margin:0;font-size:.85rem;color:#3e5b70;font-weight:600}
.filters{padding:1rem;background:#f1f6fb;border-radius:.6rem;align-items:end}
.advanced,.applied{width:100%;overflow-wrap:anywhere}
.advanced>div{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(14rem,100%),1fr));gap:.8rem;margin-top:.8rem}
.advanced label,.advanced input,.advanced select{min-width:0;width:100%;box-sizing:border-box}
.applied{display:flex;gap:.55rem;flex-wrap:wrap;align-items:center}
.applied a{background:#dceae9;color:#145852;padding:.4rem .65rem;border-radius:.5rem;max-width:100%}
.export{margin:1rem 0}.export summary{width:fit-content}.export p{font-size:.9rem}
.export select[multiple]{height:8rem}.export label{min-width:0}.export select{max-width:100%}
.filters label:first-child{flex:1 1 14rem}.filters input{max-width:none}
table{width:100%;border-collapse:collapse}td,th{overflow-wrap:anywhere}
td label{display:flex;align-items:center;gap:.6rem;cursor:pointer;white-space:normal}
input[type=checkbox]{accent-color:#15685e;width:1.15rem;height:1.15rem;flex:none;margin:0}
tbody tr:has(:checked){background:#e6f6f4}
.state{background:#e9eff5;color:#3b5268;font-size:.85rem;padding:.2rem .6rem;border-radius:1rem;font-weight:600}
.s1{background:#d9f3e8;color:#155842}.s2{background:#fff0ce;color:#764800}
.activity-day{padding:.4rem;background:#ebf2f9;font-size:1rem}
article{overflow-wrap:anywhere}article h3{font-size:1rem}article.related{margin-left:1rem}
caption{text-align:left;font-weight:600}th[scope=row]{text-align:left}
.toolbar{padding:.7rem 0}.toolbar [hidden]{display:none}.toolbar label{display:flex;gap:.5rem;align-items:center}
button.danger{background:#97291f;border-color:#97291f}button:disabled{cursor:default}
.pages{margin:1rem 0}.warning{border-left:.3rem solid #ae4429;padding:.6rem 1rem;background:#fff4ea}
#review{max-height:none}#review li{padding:.35rem 0}#confirm{max-width:18rem;display:block;margin-top:.4rem}
@media(max-width:42rem){td:last-child{min-width:0}td:first-child{white-space:normal}
.filters label{flex:1 1 100%}.toolbar{align-items:start}.actions button{flex:1 0 auto}}
"""
SCRIPT = """
const form = document.getElementById('selection');
const boxes = [...form.querySelectorAll('input[name="ids[]"]')];
const all = document.getElementById('all');
const refresh = () => {
  const count = boxes.filter(box => box.checked).length;
  all.checked = count === boxes.length;
  all.indeterminate = count > 0 && count < boxes.length;
  document.getElementById('count').textContent = count + ' selected';
  form.querySelectorAll('button').forEach(button => button.disabled = !count);
};
all.parentElement.hidden = false;
all.addEventListener('change', () => boxes.forEach(box => box.checked = all.checked));
form.addEventListener('change', refresh);
window.addEventListener('pageshow', refresh);
refresh();
"""


def admin_methods(route, writable, *, browser=False):
    if browser:
        if route["roles"]:
            return ("GET", "HEAD") if route["roles"].endswith(("/edit", "/new")) else ("POST",)
        if route["action"]:
            return ("POST",)
        if route["csv"] or route["new"] or route["edit"]:
            return ("GET", "HEAD")
        return ("GET", "HEAD", "POST") if writable else ("GET", "HEAD")
    if route["roles"]:
        if route["roles"].endswith(("/edit", "/new")):
            return ("GET", "HEAD")
        return ("POST", "PATCH", "PUT", "DELETE") if route["mid"] else ("POST",)
    if route["action"]:
        return ("POST", "DELETE") if route["action"] == "destroy" else ("POST",)
    if route["csv"] or route["new"] or route["edit"]:
        return ("GET", "HEAD")
    if route["id"]:
        return ("POST", "PUT", "PATCH")
    return ("GET", "HEAD", "POST") if writable else ("GET", "HEAD")


def _account(row):
    return escape(" ".join(filter(None, (row["firstname"], row["lastname"]))))


def _account_links(row, uid, selectable, writable, projects, session, *, show_login=True):
    login = escape(row["login"]) if show_login else ""
    if row["id"] == uid:
        login += " <small>(you)</small>"
    elif selectable:
        login = (f'<label><input type="checkbox" name="ids[]" value="{row["id"]}" '
                 f'aria-label="Select {login}">{login}</label>')
    if session:
        login += f' <a href="/users/{row["id"]}" aria-label="Details for {escape(row["login"])}">Details</a>'
    if writable:
        login += f' <a href="/users/{row["id"]}/edit" aria-label="Edit {escape(row["login"])}">Edit</a>'
    if projects:
        login += f' <a href="/users/{row["id"]}/edit?tab=memberships">Projects</a>'
    return login


def _row(row, uid, selectable, writable, projects, session):
    login = _account_links(row, uid, selectable, writable, projects, session)
    state = str(row["status"])
    if state not in ("1", "2", "3"):
        raise ValueError("Invalid account status")
    return (f'<tr id="user-{row["id"]}"><td>{login}</td><td data-label="Name">{_account(row)}</td>'
            f'<td data-label="Email">{escape(row["address"] or "")}</td>'
            f'<td data-label="Access">{"Administrator" if row["admin"] else "User"}</td>'
            f'<td data-label="Status"><span class="state s{state}">{STATES[state]}</span></td>'
            f'<td data-label="Last sign-in">{escape((row["last_login_on"] or "—")[:10])}</td></tr>')


def _issue_counts(db, access, uid, groups):
    visible, args = access.visible()
    rows = ['<table><caption>Issues</caption><thead><tr><th scope="col">Role</th>'
            '<th scope="col">Open</th><th scope="col">Closed</th><th scope="col">Total</th></tr></thead><tbody>']
    assigned = [uid, *(group["id"] for group in groups)]
    for label, field, ids in (("Assigned", "assigned_to_id", assigned), ("Reported", "author_id", [uid])):
        counts = dict(db.execute(f"""
            SELECT s.is_closed,COUNT(*) FROM issues i JOIN issue_statuses s ON s.id=i.status_id
            WHERE {visible} AND i.{field} IN ({_marks(ids)}) GROUP BY s.is_closed
        """, (*args, *ids)))
        opened, closed = counts.get(False, 0), counts.get(True, 0)
        rows.append(f'<tr><th scope="row">{label}</th>')
        # The short filter supports up to 100 principals and the query must fit in 2 KiB.
        principals = "|".join(map(str, ids))
        linkable = len(ids) <= 100 and max(ids) < 10**18 and len(urlencode({field: principals})) <= 1800
        for status, count in (("open", opened), ("closed", closed), ("*", opened + closed)):
            if linkable:
                query = urlencode({field: principals, "status_id": status, "sort": "priority:desc,updated_on:desc"})
                rows.append(f'<td><a href="/issues?{escape(query)}">{count}</a></td>')
            else:
                rows.append(f"<td>{count}</td>")
        rows.append("</tr>")
    return "".join(rows) + "</tbody></table>"


def _recent_activity(db, context, user, language, issues, time):
    policy = dict(db.execute("SELECT name,value FROM settings WHERE name='timespan_format'"))
    items, _, _ = events(db, context, LABELS, user["id"], language, policy, limit=10)
    if not items:
        return []
    zone = local_zone(db, context.access.uid)
    heading = "Recent activity"
    if user["status"] == 1:
        day = datetime.fromisoformat(items[0]["datetime"]).astimezone(zone).date()
        heading = f'<a href="/activity?user_id={user["id"]}&amp;from={day}">{heading}</a>'
    return [f"<h2>{heading}</h2>", *_timeline(items, zone, None, links=False, issue_links=issues, time_links=time)]


def _detail(db, caller, uid, writable, session, language, issues, emails):
    row = db.execute(COLUMNS + " FROM users u WHERE u.id=? AND u.type='User' AND u.status IN (1,2,3)", (uid,)).fetchone()
    if not row:
        raise ProjectNotFound
    parts = [_start("User details", STYLE), '<a href="/users">Users</a>',
             f'<header><h1>{escape(row["login"])}</h1>']
    if writable:
        parts.append(f'<a href="/users/{uid}/edit">Edit user</a>')
        if emails and row["address"]:
            parts.append(f'<a href="/users/{uid}/email_addresses">Additional email addresses</a>')
    parts.extend(['</header>', f'<p>{_account(row)} · {escape(row["address"] or "")}</p>',
                  f'<p>{"Administrator" if row["admin"] else "User"} · {STATES[str(row["status"])]}</p>'])
    for key, title in (("created_on", "Created"), ("last_login_on", "Last sign-in")):
        parts.append(f'<p>{title}: {escape(row[key] or "—")}</p>')
    info = {}
    admin_includes(db, row, {"groups"}, info)
    groups = ", ".join(escape(group["name"]) for group in info["groups"])
    parts.append(f'<h2>Groups</h2><p>{groups or "None"}</p><h2>Project roles</h2>')
    grants = memberships(db, uid, caller)
    if grants:
        parts.append("<ul>")
        for grant in grants:
            roles = ", ".join(escape(role["name"]) for role in grant["roles"])
            parts.append(f'<li>{escape(grant["project"]["name"])} · {roles}</li>')
        parts.append("</ul>")
    else:
        parts.append("<p>No visible memberships.</p>")
    context = scope(db, caller, None, False) if session.project_links else None
    if issues:
        access = context.access if context else project_access(db, caller=caller)
        parts.append(_issue_counts(db, access, uid, info["groups"]))
    if context:
        parts.extend(_recent_activity(db, context, row, language, issues, session.time_mode != "off"))
    return page(parts)


def _review_button(action, title, session):
    path = "/users/bulk_" + action
    style = ' class="danger"' if action == "destroy" else ""
    if session:
        token = session.form_token(path + ":review")
        field = f' name="authenticity_token" value="{token}"'
    else:
        field = ' name="_method" value="delete"' if action == "destroy" else ""
    return f'<button{style} formaction="{path}"{field}>{title}</button>'


def _conditions(params, explicit):
    if not explicit:
        return '<div class="applied">All statuses</div>'
    links = ['<div class="applied" aria-label="Applied filters">']
    base = [(k, v) for k, v in params.items() if k not in ("page", "offset")]
    for field, (op, values) in explicit.items():
        rest = {k: v for k, v in explicit.items() if k != field}
        url = "/users?" + urlencode([*base, *filter_pairs(rest)])
        text = f"{field} {op} {', '.join(values)}".strip()
        links.append(f'<a aria-label="Remove {escape(text)}" href="{escape(url)}">{escape(text)} ×</a>')
    return "".join(links) + "</div>"


def _filters(params, explicit, editor):
    parts = ['<form class="filters" action="/users" method="get">',
             f'<label>Name, login or email<input type="search" name="name" value="{escape(params.get("name", ""))}"></label>']
    if explicit is not None:
        parts.append(_conditions(params, explicit))
        parts.extend(_hidden(key, value) for key, value in filter_pairs(explicit))
    elif "query_id" not in params:
        state = params.get("status", "1")
        parts.append(_select("status", "Status", {**STATES, **({state: state} if state not in STATES else {})}, state))
    sort = params.get("sort", "" if "query_id" in params else "login")
    options = dict(SORTS)
    options.setdefault(sort, sort or "Saved order")
    parts.append(_select("sort", "Order by", options, sort))
    visible = {"name", "sort", "status", "offset", "page"}
    if editor and explicit is None:
        advanced = {k for k in params if k in FILTERS or CUSTOM_FIELD.fullmatch(k)} - visible
        visible.update(advanced)
        opened = " open" if advanced else ""
        parts.append(_hidden("set_filter", "1"))
        parts.append(f'<details class="advanced"{opened}><summary>Advanced filters</summary><div>'
                     f'{editor.filter_controls(params)}</div></details>')
    parts.extend(_hidden(key, value) for key, value in params.items() if key not in visible)
    parts.append('<button type="submit">Apply</button><a href="/users">Reset</a></form>')
    return "".join(parts)


def _export_form(db, params, explicit, total):
    parts = ['<details class="export"><summary>Export CSV</summary>',
             f'<p>Download all matching users ({total}), including other pages.</p>',
             '<form class="filters" method="get" action="/users.csv">']
    parts.extend(_hidden(key, value) for key, value in params.items() if key not in ("limit", "offset", "page"))
    parts.extend(_hidden(key, value) for key, value in filter_pairs(explicit))
    if "query_id" not in params:
        options = {"all_inline": "All inline columns"}
        options.update({key: label("en", "field_" + key.split(".")[0]) for key in BASE})
        setting = db.execute("SELECT value FROM settings WHERE name='twofa'").fetchone()
        if not setting or setting[0] in ("1", "2", "3"):
            options["twofa_scheme"] = label("en", "field_twofa_scheme")
        options.update({f"cf_{fid}": name for fid, name in db.execute("""
            SELECT id,name FROM custom_fields WHERE type='UserCustomField' ORDER BY position,id LIMIT ?
        """, (MAX_COLUMNS + 1 - len(options),)) if name})
        parts.append(multi_select("c[]", "Columns (leave blank for defaults)", options, multiple=True))
    else:
        parts.append("<p>Uses the saved query’s columns.</p>")
    parts.append(_select("encoding", "Encoding", {key: key.upper() for key in sorted(ENCODINGS)}, "utf-8"))
    parts.append(_select("field_separator", "Separator", {
        "": "Language default", ",": "Comma", ";": "Semicolon", ".": "Period",
    }, ""))
    parts.append('<button type="submit">Download CSV</button></form></details>')
    return "".join(parts)


def _saved_rows(table, uid, selectable, writable, projects, session):
    rows, columns, header, cells, _ = table
    extra = "login" not in columns and (session or selectable or writable or projects)
    if extra:
        header = [*header, "Actions"]
    yield '<table aria-label="Users"><thead><tr>' + "".join(f"<th>{escape(h)}</th>" for h in header) + "</tr></thead><tbody>"
    for row, values in zip(rows, cells, strict=True):
        items = [escape(value or "") for value in values]
        if "login" in columns or extra:
            links = _account_links(row, uid, selectable, writable, projects, session, show_login=not extra)
            if extra:
                items.append(links)
            else:
                items[columns.index("login")] = links
        yield f'<tr id="user-{row["id"]}">' + "".join(f"<td>{item}</td>" for item in items) + "</tr>"
    yield "</tbody></table>"


def _listing(db, caller, query, language, status, remove, imports, writable, directory, projects, session):
    params, _, explicit = index_parameters(query, "html")
    if not params.get("sort"):
        params.pop("sort", None)
    where, args, order = user_query(db, caller, params, language, explicit=explicit)
    offset, limit = pagination(params)
    total = db.execute("SELECT count(*)" + where, args).fetchone()[0]
    table = saved = None
    if "query_id" in params:
        # The reader above has checked the type, administrator and global scope.
        saved = db.execute("SELECT * FROM queries WHERE id=?", (params["query_id"],)).fetchone()
        table = user_table(db, caller, language, _preferences(saved["column_names"]), where, args, order,
                           page=(limit, offset))
        rows = table[0]
    else:
        rows = db.execute(COLUMNS + where + f" ORDER BY {order},u.id LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
    title = saved["name"] if saved else "Users"
    parts = [_start(title, STYLE), f'<header><div><p>Administration</p><h1>{escape(title)}</h1></div>']
    if directory:
        parts.append('<a href="/groups">Groups</a>')
    if writable:
        parts.append('<a href="/users/new">New user</a>')
    if imports:
        parts.append('<a href="/users/imports/new">Import CSV</a>')
    parts.append("</header>")
    if saved and saved["description"]:
        parts.append(f'<p>{escape(saved["description"])}</p>')
    editor = Editor(db, caller, language, filters_only=True) if session and not saved else None
    if session:
        parts.append(query_actions(db, caller, params, saved, session.query_writes, editor, explicit))
    parts.extend([_filters(params, explicit, editor), _export_form(db, params, explicit, total)])
    selectable = (status or remove) and any(row["id"] != caller.uid for row in rows)
    if selectable:
        parts.append('<form action="/users" method="post" id="selection"><div class="toolbar">'
                     '<label hidden><input type="checkbox" id="all">Select this page</label>'
                     '<output id="count" aria-live="polite"></output><div class="actions">')
        if status:
            parts.append(_review_button("lock", "Lock", session))
            parts.append(_review_button("unlock", "Unlock or activate", session))
        if remove:
            parts.append(_review_button("destroy", "Review deletion", session))
        parts.append('</div></div>')
    if rows and table:
        parts.extend(_saved_rows(table, caller.uid, selectable, writable, projects, session))
    elif rows:
        parts.append('<table aria-label="Users"><thead><tr><th>Login</th><th>Name</th><th>Email</th>'
                     '<th>Access</th><th>Status</th><th>Last sign-in</th></tr></thead><tbody>')
        parts.extend(_row(row, caller.uid, selectable, writable, projects, session) for row in rows)
        parts.append("</tbody></table>")
    else:
        parts.append('<p role="status">No users on this page.</p>')
    if selectable:
        parts.append("</form>")
    parts.append('<nav class="pages" aria-label="User pages">')
    parts.append(f'<span>{offset + 1}–{offset + len(rows)} of {total}</span>' if rows else f'<span>{total} total</span>')
    filters = [(k, v) for k, v in params.items() if k not in ("page", "offset")]
    filters.extend(filter_pairs(explicit))
    for title, start in (("Previous", max(0, offset - limit)), ("Next", offset + limit)):
        if start != offset and (start < offset or start < total):
            url = "/users?" + urlencode([*filters, ("offset", start)])
            parts.append(f'<a href="{escape(url)}">{title}</a>')
    parts.append("</nav>")
    if not selectable:
        return page(parts)
    nonce = secrets.token_urlsafe(24)
    parts.append(f'<script nonce="{nonce}">{SCRIPT}</script>')
    result = page(parts)
    return replace(result, policy=result.policy + f"; script-src 'nonce-{nonce}'".encode())


def _selection(query, body, action, method):
    if len(query) > 8192:
        raise InvalidProjectQuery
    try:
        sources = [parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                             max_num_fields=104, errors="strict") for raw in (query, body)]
    except ValueError as exc:
        raise InvalidProjectQuery from exc
    if all(any(key == "ids[]" for key, _ in pairs) for pairs in sources):
        raise InvalidProjectQuery
    fields = [*sources[0], *sources[1]]
    ids = [identifier(value) for key, value in fields if key == "ids[]"]
    params = unique_fields([(key, value) for key, value in fields if key != "ids[]"])
    if len(ids) > 100 or any(key != "ids[]" for key, _ in sources[0]):
        raise InvalidProjectQuery
    if action == "destroy":
        if method == "POST" and params.pop("_method", None) != "delete":
            raise InvalidProjectQuery
        if params.keys() - {"confirm", "revision"}:
            raise InvalidProjectQuery
    elif params:
        raise InvalidProjectQuery
    return sorted(set(ids)), params


def _browser_selection(session, route, query, headers, body):
    if query:
        raise InvalidProjectQuery
    pairs = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=105)
    ids = [identifier(value) for key, value in pairs if key == "ids[]"]
    params = unique_fields([(key, value) for key, value in pairs if key != "ids[]"])
    if len(ids) > 100 or len(ids) != len(set(ids)):
        raise InvalidProjectQuery
    if "revision" not in params:
        session.check_form_token(route[0] + ":review", params.pop("authenticity_token", ""))
        if params:
            raise InvalidProjectQuery
    else:
        allowed = {"authenticity_token", "revision", "sudo_password"}
        if route["action"] == "destroy":
            if params.pop("_method", None) != "delete":
                raise InvalidProjectQuery
            allowed.add("confirm")
        if params.keys() - allowed:
            raise InvalidProjectQuery
    return sorted(ids), params


def _status_review(rows, revision, action, session):
    title = "Lock users" if action == "lock" else "Unlock or activate users"
    path = "/users/bulk_" + action
    parts = [_start(title, STYLE), f'<h1>{title}</h1>', f'<form action="{path}" method="post">',
             _hidden("revision", revision), "<ul>"]
    for row in rows:
        parts.append(f'<li>{_hidden("ids[]", row["id"])}{escape(row["login"])} · {_account(row)}'
                     f' · {STATES[str(row["status"])]}</li>')
    parts.extend(["</ul>", admin_confirmation(session, path, revision),
                  f'<button type="submit">{title}</button><a href="/users">Cancel</a></form>'])
    return page(parts)


def _review(rows, revision, yes, status, error, session):
    hidden = "".join(_hidden("ids[]", row["id"]) for row in rows)
    parts = [_start("Review user deletion", STYLE), '<a href="/users">Users</a><h1>Review user deletion</h1>',
             '<p class="warning">Deletion is permanent. Shared activity will be attributed to the anonymous user. '
             'Private queries and access will be removed.</p><ul id="review">']
    for row in rows:
        role = " · Administrator" if row["admin"] else ""
        parts.append(f'<li><strong>{escape(row["login"])}</strong> · {_account(row)}{role} · '
                     f'{escape(row["address"] or "")}</li>')
    parts.append('</ul>')
    if error:
        parts.append('<p role="alert">The confirmation did not match. No users were deleted.</p>')
    parts.extend(['<form action="/users/bulk_destroy" method="post">', hidden, _hidden("_method", "delete"),
                  _hidden("revision", revision), f'<label>Type <strong>{escape(yes)}</strong> to confirm'
                  '<input id="confirm" name="confirm" required autocomplete="off"></label>',
                  admin_confirmation(session, "/users/bulk_destroy", revision),
                  '<div class="actions"><button class="danger" type="submit">Delete permanently</button>'
                  '<a href="/users">Cancel</a></div></form>'])
    if status:
        parts.extend(['<form action="/users/bulk_lock" method="post">', hidden,
                      _review_button("lock", "Lock instead", session), '</form>'])
    return page(parts)


def user_admin(path, route, method, credential, query, headers, body, *, host, language, status, remove, imports,
               files, writable, groups, directory, projects, grants, emails, session=None, attempts=None, issues=False):
    if session and route["id"] and not route["roles"] and not route["edit"] and method in ("GET", "HEAD"):
        if query:
            raise InvalidProjectQuery
        with editor_snapshot(path, credential, session) as (db, caller):
            if not caller.admin:
                raise ProjectUnavailable
            return _detail(db, caller, identifier(route["id"]), writable, session, language, issues, emails)
    if route["roles"] or (route["edit"] and query_parameters(query, {"tab"}).get("tab") == "memberships"):
        if not projects:
            raise ProjectUnavailable
        return user_projects(path, route, method, credential, query, headers, body, host, writable, grants, session, attempts)
    action = route["action"]
    if route["new"] or route["id"] or not action and method == "POST":
        if not writable:
            raise ProjectUnavailable
        return edit_user(path, route, method, credential, query, headers, body, host, language, groups, projects, emails,
                         session, attempts)
    operation = None
    if action:
        if not (remove if action == "destroy" else status):
            raise ProjectUnavailable
        check_form_request(headers, host)
        if session:
            ids, params = _browser_selection(session, route, query, headers, body)
        else:
            ids, params = _selection(query, body, action, method)
        if not session or "revision" in params:
            operation = WriteOperation.DELETE_USER if action == "destroy" else WriteOperation.LOCK_USER
    with (FileChanges(path, files) as storage,
          editor_snapshot(path, credential, session, operation) as (db, caller)):
        if not caller.admin:
            raise ProjectUnavailable
        if route["csv"]:
            try:
                return user_export(db, caller, query, language)
            except CSVTooLarge:
                return page([_start("Users", STYLE), '<p role="alert">The export is too large. '
                             'Narrow the filters or select fewer columns.</p><a href="/users">Back to users</a>'], 422)
        if not action:
            return _listing(db, caller, query, language, status, remove, imports, writable, directory, projects, session)
        if not ids:
            return page([_start("Users", STYLE), '<p role="alert">Select at least one user.</p>'
                         '<a href="/users">Back to users</a>'], 422)
        marks = ",".join("?" for _ in ids)
        rows = db.execute(COLUMNS + f"""
            FROM users u WHERE u.type='User' AND u.status<>0 AND u.id<>? AND u.id IN ({marks}) ORDER BY u.id
        """, (caller.uid, *ids)).fetchall()
        if not rows or session and (len(rows) != len(ids) or any(r["status"] not in (1, 2, 3) for r in rows)):
            raise ProjectNotFound
        if session and operation:
            failure = verify_admin(session, attempts, caller, route[0], params)
            if failure:
                return failure
        if action == "destroy" or session:
            revision = sha256(repr((caller.uid, [tuple(row) for row in rows])).encode()).hexdigest()
            if "revision" in params and params["revision"] != revision:
                return page([_start("Review changed", STYLE), '<p role="alert">Accounts changed. No changes were made.</p>'
                             '<a href="/users">Review users again</a>'], 409)
            if action != "destroy" and not operation:
                return _status_review(rows, revision, action, session)
        if action == "destroy":
            locale = anonymous_locale(caller_language(db, caller.uid, language_settings(db)), language)
            yes = label(locale, "general_text_Yes")
            if "revision" not in params or params.get("confirm") != yes:
                return _review(rows, revision, yes, status, "confirm" in params, session)
            if session:
                check_removal_storage(db, ids, storage)
        now = datetime.now(UTC)
        for row in rows:
            if action == "destroy":
                remove_account(db, caller.user["login"], row, storage, now)
            else:
                change_status(db, caller.user["login"], row, 3 if action == "lock" else 1, now)
        return WriteResponse(302, location=b"/users")
