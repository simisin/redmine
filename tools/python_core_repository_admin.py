# SPDX-License-Identifier: GPL-2.0-or-later
"""Browser-only project repository metadata and changeset attribution."""

import re
from html import escape

from python_catalog import MAX_ROWS, WriteOperation
from python_core_activity import base
from python_core_field_forms import revision
from python_core_issue_bulk_form import page
from python_core_issue_list import _select
from python_core_membership_writes import bounded_rows
from python_core_overview import STYLE
from python_core_project_tree import permitted
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, assignees, query_parameters, visible_project,
)
from python_core_workflow_forms import project_action, project_form
from python_core_wiki_render import _start
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

ROUTE = re.compile(
    r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})(?:/settings(?P<tab>/repositories)?|(?P<create>/repositories)(?P<new>/new)?)"
    r"|/repositories/(?P<id>[1-9][0-9]{0,18})(?:/(?P<action>edit|committers|delete))?"
)
RESERVED = {"browse", "show", "entry", "raw", "changes", "annotate", "diff", "statistics", "graph", "revisions", "revision"}
PAGE_SIZE = 25
LAST_PAGE = 9999
CSS = STYLE + """
nav,header{display:flex;align-items:center;flex-wrap:wrap;gap:1rem}
main{max-width:66rem}h1{font-size:1.6rem}label{display:block}select,input{max-width:100%}
form p{margin:1rem 0}td small{display:block;color:#44586c}.scroll{overflow-x:auto}
[role=alert]{padding:.8rem;border-left:4px solid #be462e;background:#fff1ee;color:#722212}
"""


def match(path, query, lifecycle=None):
    route = ROUTE.fullmatch(path)
    if not route:
        return None
    if route["create"]:
        return route if lifecycle and lifecycle.projects else None
    if route["action"] == "delete" and not (lifecycle and lifecycle.removal):
        return None
    if route["key"] and not route["tab"] and query != b"tab=repositories":
        return None
    return route


def methods(route, writable):
    if route["create"]:
        return ("GET", "HEAD") if route["new"] else ("POST",)
    if route["id"] and not route["action"]:
        return ("POST",) if writable else ()
    if writable and route["action"] == "committers":
        return ("GET", "HEAD", "POST")
    return ("GET", "HEAD")


def _scope(db, caller, route):
    key = route["key"]
    if not key:
        row = db.execute("SELECT project_id FROM repositories WHERE id=?", (identifier(route["id"]),)).fetchone()
        if not row:
            raise ProjectNotFound
        key = str(row[0])
    project = visible_project(db, key, caller)
    pid = project["id"]
    if project["status"] != 1 or not permitted(db, caller, pid, "manage_repository") or not db.execute(
            "SELECT 1 FROM enabled_modules WHERE project_id=? AND name='repository'", (pid,)).fetchone():
        raise ProjectUnavailable
    rows = bounded_rows(db, """SELECT id,identifier,type,is_default FROM repositories WHERE project_id=?
        ORDER BY CASE WHEN is_default THEN 0 ELSE 1 END,identifier,id""", (pid,), MAX_ROWS)
    return project, [tuple(row) for row in rows]


def _heading(project, title, *, back=True):
    url = base(project)
    links = f'<nav><a href="{url}">{escape(project["name"])}</a>'
    if back:
        links += f'<a href="{url}/settings/repositories">Repositories</a>'
    return [_start(title, CSS), links + "</nav>", f"<h1>{escape(title)}</h1>"]


def _index(project, rows, writable, lifecycle):
    parts = _heading(project, "Repositories", back=False)
    if lifecycle and lifecycle.projects:
        parts.append(f'<p><a href="{base(project)}/repositories/new">New repository</a></p>')
    if not rows:
        return page(parts + ["<p>No repositories configured.</p>"])
    parts.append('<div class="scroll"><table><thead><tr><th>Identifier</th><th>SCM</th><th>Default</th>'
                 '<th>Actions</th></tr></thead><tbody>')
    for rid, name, kind, default in rows:
        label = escape(name or f"#{rid}")
        vendor = escape(kind.removeprefix("Repository::"))
        url = f"/repositories/{rid}"
        parts.append(f'<tr><th scope="row">{label}</th><td>{vendor}</td><td>{"Yes" if default else "No"}</td>'
                     f'<td><nav aria-label="{label}"><a href="{url}/committers">Committers</a>')
        if writable:
            parts.append(f'<a href="{url}/edit">Edit</a>')
        if lifecycle and lifecycle.removal:
            parts.append(f'<a href="{url}/delete">Remove</a>')
        parts.append("</nav></td></tr>")
    return page(parts + ["</tbody></table></div>"])


def validate_identifier(rows, rid, proposed, *, frozen=False):
    if not frozen and (not re.fullmatch(r"(?![0-9]+$)[a-z0-9_-]{0,255}", proposed) or proposed in RESERVED):
        return "Use lowercase letters, digits, hyphens or underscores. Avoid reserved names and all-digit identifiers."
    if any(other != rid and (existing or "") == proposed for other, existing, _, _ in rows):
        return "That identifier is already in use."
    return ""


def clear_default(db, pid, rid):
    db.execute("UPDATE repositories SET is_default=FALSE WHERE project_id=? AND id<>? AND is_default=TRUE",
               (pid, rid))


def _edit(db, project, rows, repo, session, version, fields):
    rid, name, kind, default = repo
    url = f"/repositories/{rid}"
    parts = _heading(project, f"Edit {name or '#' + str(rid)}")
    proposed = error = ""
    if fields is not None:
        if fields.pop("_method", "") != "put" or fields.keys() != (
                {"repository[is_default]"} if name else {"repository[identifier]", "repository[is_default]"}):
            raise InvalidProjectQuery
        value = fields["repository[is_default]"]
        if value not in ("0", "1"):
            raise InvalidProjectQuery
        default = value == "1"
        proposed = name or fields["repository[identifier]"].strip()
        error = validate_identifier(rows, rid, proposed, frozen=bool(name))
        if not error:
            if default:
                clear_default(db, project["id"], rid)
            db.execute("UPDATE repositories SET identifier=?,is_default=? WHERE id=? AND project_id=?",
                       (proposed, default, rid, project["id"]))
            return _saved(project)
        parts.append(f'<p role="alert">{error}</p>')
    parts.append(project_form(url, version, session, "put"))
    parts.append(f'<p>SCM · {escape(kind.removeprefix("Repository::"))}</p>')
    if name:
        parts.append(f"<p>Identifier · {escape(name)}</p>")
    else:
        parts.append(f'<p><label>Identifier <input name="repository[identifier]" maxlength="255" '
                     f'value="{escape(proposed[:255])}"></label>'
                     '<small>Once set, the identifier cannot be changed.</small></p>')
    parts.append(_select("repository[is_default]", "Default repository", {"1": "Yes", "0": "No"}, str(int(default))))
    return page(parts + ['<p><button>Save changes</button></p></form>'], status=422 if error else 200)


def _groups(db, rid, number):
    # Use the same database equality as the importer, including the repository's
    # MySQL collation. Keep each committer on one page even with mixed past mappings.
    rows = bounded_rows(db, """SELECT g.first_id,g.committer,c.user_id,COUNT(*),MAX(c.id)
        FROM (SELECT MIN(id) AS first_id,committer FROM changesets
              WHERE repository_id=? AND committer IS NOT NULL AND committer<>''
              GROUP BY committer ORDER BY MIN(id) LIMIT ? OFFSET ?) g
        JOIN changesets c ON c.repository_id=? AND c.committer=g.committer
        GROUP BY g.first_id,g.committer,c.user_id ORDER BY g.first_id,c.user_id""",
        (rid, PAGE_SIZE + 1, (number - 1) * PAGE_SIZE, rid), MAX_ROWS)
    groups = {}
    for first, name, uid, count, last in rows:
        groups.setdefault((first, name), []).append((uid, count, last))
    if number > 1 and not groups:
        raise ProjectNotFound
    return list(groups.items())[:PAGE_SIZE], len(groups) > PAGE_SIZE


def _choices(db, pid, groups):
    members = bounded_rows(db, """SELECT DISTINCT u.id FROM users u JOIN members m ON m.user_id=u.id
        WHERE m.project_id=? AND u.type='User' AND u.status=1 ORDER BY u.id""", (pid,), MAX_ROWS)
    current = {uid for _, assignments in groups for uid, _, _ in assignments if uid}
    active = {row[0] for row in members}
    names = assignees(db, active | current)
    labels = {uid: f'{item["name"]} (#{uid})' for uid, item in names.items()}
    options = {str(uid): labels[uid] for uid in sorted(active, key=lambda uid: (names[uid]["name"], uid))}
    return options, {uid: labels[uid] for uid in sorted(current) if uid in labels}


def _assign(db, rid, groups, options, fields):
    if not groups or fields.keys() != {f"committers[{first}]" for (first, _), _ in groups}:
        raise InvalidProjectQuery
    updates = []
    for (first, name), assignments in groups:
        choice = fields[f"committers[{first}]"]
        if choice == "keep":
            continue
        if choice and choice not in options:
            raise ProjectUnavailable
        target = identifier(choice) if choice else None
        if any(uid != target for uid, _, _ in assignments):
            updates.append((target, rid, name))
    for args in updates:
        db.execute("UPDATE changesets SET user_id=? WHERE repository_id=? AND committer=?", args)


def _saved(project):
    return WriteResponse(302, location=(base(project) + "/settings/repositories").encode("ascii"))


def _committers(db, project, repo, session, number, writable, fields, submitted, owner):
    rid, title, _, _ = repo
    groups, more = _groups(db, rid, number)
    options, historical = _choices(db, project["id"], groups)
    version = revision(None, owner, number, groups, options, historical)
    if fields is not None:
        if submitted != version:
            return _stale()
        _assign(db, rid, groups, options, fields)
        return _saved(project)

    parts = _heading(project, f"Committers · {title or '#' + str(rid)}")
    if not groups:
        return page(parts + ["<p>No committers found.</p>"])
    path = f"/repositories/{rid}/committers"
    if writable:
        parts.append("<p>Changing a mapping updates this repository’s existing changesets and can affect future "
                     "commit attribution and time logging. Clearing a mapping still allows automatic matching by login or email.</p>")
        parts.append(project_form(f"{path}?page={number}", version, session))
    parts.append('<div class="scroll"><table><thead><tr><th>Committer</th><th>Changesets</th>'
                 '<th>Redmine user</th></tr></thead><tbody>')
    for (first, name), assignments in groups:
        count = sum(n for _, n, _ in assignments)
        uid = assignments[0][0]
        current = historical.get(uid, "Former user" if uid else "Unassigned")
        if len(assignments) > 1:
            current = "Mixed assignments"
        parts.append(f'<tr><th scope="row">{escape(name)}</th><td>{count}</td><td>')
        if writable:
            choices = {"keep": f"Keep · {current}", "": "Unassigned", **options}
            parts.append(_select(f"committers[{first}]", f"User for {escape(name)}", choices, "keep"))
        else:
            parts.append(escape(current))
        parts.append("</td></tr>")
    parts.append("</tbody></table></div>")
    if writable:
        parts.append('<p><button>Save mappings</button></p></form>')
    parts.append('<nav aria-label="Committer pages">')
    if number > 1:
        parts.append(f'<a href="{path}?page={number-1}">Previous</a>')
    if more and number < LAST_PAGE:
        parts.append(f'<a href="{path}?page={number+1}">Next</a>')
    return page(parts + ["</nav>"])


def _stale():
    return page([_start("Repository changed", CSS), '<p role="alert">Reload the page before saving changes.</p>'], 409)


def repository_admin(database, route, method, session, query, headers, body, *, writable, lifecycle=None):
    mapping = route["action"] == "committers"
    number = 1
    if mapping:
        number = identifier(query_parameters(query, {"page"}).get("page", "1"))
        if number > LAST_PAGE:
            raise InvalidProjectQuery
    elif query and not (route["key"] and not route["create"] and not route["tab"] and query == b"tab=repositories"):
        raise InvalidProjectQuery
    operation = fields = submitted = None
    if method == "POST":
        if not writable:
            raise ProjectUnavailable
        check_form_request(headers, session.host)
        fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields,
                             max_form_fields=PAGE_SIZE + 2)
        submitted = fields.pop("revision", "")
        url = route[0] + (f"?page={number}" if mapping else "")
        verb = "post" if mapping or route["create"] else fields.get("_method", "put")
        if verb not in ("post", "put", "delete"):
            raise InvalidProjectQuery
        action = project_action(url, verb, submitted)
        session.check_form_token(action, fields.pop("authenticity_token", ""))
        operation = WriteOperation.BROWSER_COMMITTERS if mapping else WriteOperation.BROWSER_REPOSITORY
    removing = route["action"] == "delete" or (fields and not route["action"] and fields.get("_method") == "delete")
    if route["create"] or removing:
        if not lifecycle or not writable:
            raise ProjectUnavailable
        return lifecycle.handle(database, route, session, fields, submitted)
    with session.snapshot(database, operation) as (db, caller):
        project, rows = _scope(db, caller, route)
        if route["key"]:
            return _index(project, rows, writable, lifecycle)
        repo = next((row for row in rows if row[0] == identifier(route["id"])), None)
        if not repo:
            raise ProjectNotFound
        owner = (caller.uid, project["id"], repo)
        if mapping:
            return _committers(db, project, repo, session, number, writable, fields, submitted, owner)
        if not writable:
            raise ProjectUnavailable
        version = revision(None, owner, rows)
        if submitted is not None and submitted != version:
            return _stale()
        return _edit(db, project, rows, repo, session, version, fields)
