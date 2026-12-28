# SPDX-License-Identifier: GPL-2.0-or-later
"""Delegated project actions and standalone deletion confirmation."""

from datetime import UTC, datetime
from html import escape
import re
import secrets

from python_catalog import MAX_ROWS, WriteOperation
from python_core_activity import base
from python_core_auth import require_current_password
from python_core_field_forms import related, revision
from python_core_issue_bulk_form import page
from python_core_issues import editor_snapshot
from python_core_project_jobs import Deletion
from python_core_project_tree import ProjectTree, permitted
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_row, visible_project
from python_core_search import PROJECT_KEY
from python_core_storage import FileChanges
from python_core_time_html import _hidden
from python_core_user_policy import password_digest
from python_core_wiki_render import _start
from python_core_workflow_forms import CSS, project_action, project_form
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

BULK_REVIEW = "/projects/bulk_destroy:review"
DELETE = re.compile(rf"/projects/(?:(?P<bulk>bulk_destroy)|(?P<key>{PROJECT_KEY})(?P<preview>/destroy)?)")


def deletion_route(path, method):
    route = DELETE.fullmatch(path)
    if route and (route["bulk"] or route["preview"] or method == "DELETE"):
        return route


def status_token(caller, pid, action, snapshot):
    return revision(None, "project status", caller.uid, caller.admin, pid, action, snapshot)


def status_form(row, caller, action, snapshot, session):
    token = status_token(caller, row["id"], action, snapshot)
    label = action.capitalize()
    impact = ("Archived parents may also be restored." if action == "unarchive"
              else "This may also change the status of subprojects.")
    summary = f'{label} {escape(row["name"])}' if session else label
    return (f"<details><summary>{summary}</summary>" + project_form(f"{base(row)}/{action}", token, session)
            + f'<p>{impact}</p><button>{label} {escape(row["name"])}</button></form></details>')


def controls(db, caller, project, enabled, session):
    pid = project["id"]
    url = base(project)
    parts = []
    if "project_status" in enabled and (session or not caller.admin) and permitted(db, caller, pid, "close_project"):
        action = "close" if project["status"] == 1 else "reopen"
        tree = ProjectTree(db)
        rows = tree.subtree(pid)
        if not any(r["status"] == 10 for r in rows):
            snapshot = related(tree.rows.values() if caller.admin else rows)
            parts.append(status_form(project, caller, action, snapshot, session))
    if "deletion" in enabled and (session or "creation" in enabled) and (caller.admin or
            permitted(db, caller, pid, "delete_project") and
            not db.execute("SELECT 1 FROM projects WHERE parent_id=? LIMIT 1", (pid,)).fetchone()):
        parts.append(f'<a href="{url}/destroy">Delete project</a>')
    return "".join(parts)


def _fields(method, headers, host, body, route, session):
    bulk = bool(route["bulk"])
    if method in ("GET", "HEAD"):
        return [], {}
    check_form_request(headers, host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list,
                         max_form_fields=MAX_ROWS + 5)
    ids = [identifier(v) for k, v in fields if k == "ids[]"]
    params = unique_fields([(k, v) for k, v in fields if k != "ids[]"])
    if method == "POST" and params.pop("_method", None) != "delete":
        raise InvalidProjectQuery
    if session:
        received = params.pop("authenticity_token", "")
        if not params and not bulk:
            raise InvalidProjectQuery
        action = project_action(route[0], "delete", params.get("revision", "")) if params else BULK_REVIEW
        session.check_form_token(action, received)
    if (bool(ids) != bulk or len(ids) > MAX_ROWS or len(set(ids)) != len(ids)
            or params and params.keys() != {"revision", "confirm", "sudo_password"}):
        raise InvalidProjectQuery
    return ids, params


def _local_credentials(db, caller):
    if caller.user["auth_source_id"] is not None:
        raise ProjectUnavailable
    require_current_password(db, caller.user, datetime.now(UTC))
    salt, digest = db.execute("SELECT salt,hashed_password FROM users WHERE id=?", (caller.uid,)).fetchone()
    if not isinstance(salt, str) or not salt or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{40}", digest):
        raise ProjectUnavailable
    return salt, digest


def _preview(tree, plan, bulk, token, expected, status, session):
    title = "Delete selected projects" if bulk else "Delete project"
    parts = [_start(title, CSS), session.workspace_nav() if session else "", f"<h1>{title}</h1>"]
    if status == 409:
        parts.append('<p role="alert">Projects changed. Review the updated selection.</p>')
    elif status == 422:
        parts.append('<p role="alert">Confirmation did not match.</p>')
    parts.append("<p>Deletion permanently removes these projects and their contents, including subprojects.</p><ul>")
    for pid in plan.ids:
        row = tree.rows[pid]
        parts.append(f'<li>{escape(row["name"])} ({escape(row["identifier"] or str(pid))})</li>')
    url = "/projects/bulk_destroy" if bulk else base(tree.rows[plan.ids[0]]) + "/destroy"
    parts.extend(["</ul>", project_form(url, token, session, "delete")])
    if bulk:
        parts.extend(_hidden("ids[]", pid) for pid in plan.trees)
    parts += [f'<label>Type <strong>{escape(expected)}</strong> to confirm '
              '<input name="confirm" autocomplete="off" required></label>',
              '<label>Current password <input type="password" name="sudo_password" '
              'autocomplete="current-password" required></label>',
              '<button>Schedule deletion</button></form>']
    return page(parts, status)


def project_deletion(path, credential, route, method, query, headers, host, body, writable, files, peer,
                     *, session=None, attempts=None, admin_index=True):
    if not writable:
        raise ProjectUnavailable
    if query:
        raise InvalidProjectQuery
    bulk = bool(route["bulk"])
    ids, params = _fields(method, headers, host, body, route, session)
    operation = WriteOperation.SCHEDULE_PROJECT if params else None
    with (FileChanges(path, files) as storage,
          editor_snapshot(path, credential, session, operation) as (db, caller)):
        if bulk:
            if not caller.admin:
                raise ProjectUnavailable
        else:
            if not caller.permits_scope("view_project"):
                raise ProjectUnavailable
            project = (project_row if caller.admin else visible_project)(db, route["key"], caller)
            ids = [project["id"]]
        salt, digest = _local_credentials(db, caller)
        tree = ProjectTree(db)
        roots = [pid for pid in ids if pid in tree.rows and tree.rows[pid]["status"] != 10]
        if not roots or session and len(roots) != len(ids):
            raise ProjectNotFound
        plan = Deletion(db, tree, roots, caller, storage)
        token = revision(None, "delete projects", caller.uid, caller.admin, bulk, plan.trees,
                         [tree.rows[pid]["status"] for pid in plan.ids], plan.content.digest)
        expected = "Yes" if bulk else tree.rows[roots[0]]["identifier"]
        if not expected:
            raise ProjectUnavailable
        if not params:
            return _preview(tree, plan, bulk, token, expected, 200, session)
        if params["revision"] != token or set(ids) != plan.trees.keys():
            return _preview(tree, plan, bulk, token, expected, 409, session)
        if params["confirm"] != expected:
            return _preview(tree, plan, bulk, token, expected, 422, session)
        password = params["sudo_password"]
        if not 1 <= len(password) <= 1024:
            raise ProjectUnavailable
        if session:
            result = attempts.verify(caller.user["login"], password, caller.user)
            if result != 200:
                return WriteResponse(429 if result == 429 else 403)
        elif not secrets.compare_digest(password_digest(password, salt), digest):
            raise ProjectUnavailable
        plan.schedule(db, caller, datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"), peer)
        return WriteResponse(302, location=b"/admin/projects" if caller.admin and admin_index else b"/projects")
