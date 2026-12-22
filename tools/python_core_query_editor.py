# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated saved issue query forms and actions for the Python core."""

import re
import secrets
from html import escape

from python_catalog import WriteOperation
from python_core_auth import authenticated_snapshot
from python_core_issue_columns import _selection, choices
from python_core_issue_includes import _rows
from python_core_issue_list import FILTERS, SCRIPT, SORT, STYLE, _column_picker, _parameters, _select, filter_controls
from python_core_issues import GROUPS, project_access, project_scope
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_queries import saved_query
from python_core_query_writes import current, definition, read_definition, remove, rights, save
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start
from python_core_writes import WriteResponse
from python_tracker_xml_route import _text
from python_trackers_route import _id

QUERY_FORM_PATH = re.compile(
    r"(?:(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100}))?/queries(?P<new>/new)?"
    r"|/queries/(?P<id>[1-9][0-9]{0,18})(?P<edit>/edit)?)"
)
EDITOR_STYLE = """
body{max-width:58rem}h1{margin-bottom:1rem}form{align-items:end}
.wide,fieldset,.picker{flex-basis:100%;min-width:0}fieldset{border:1px solid #d6e0ea;border-radius:.6rem}
legend{font-weight:650}fieldset label{display:inline-flex;align-items:center;margin:.35rem 1rem .35rem 0}
.picker{padding:.6rem}form p{margin:0;flex-basis:100%}.danger{color:#932c22}
.danger button{background:#932c22}.danger form{padding:0;border:0}form:has([role=alert]){border-color:#932c22}
"""
GROUPS_MENU = {"": "No grouping", **{key: key.replace("_", " ").capitalize() for key in sorted(GROUPS)}}
ROLE_FIELD = "query[role_ids][]"


def _submission(headers, host, body):
    origins = [v.lower() for k, v in headers if k == b"origin"]
    if origins != [b"https://" + host] or any(k == b"sec-fetch-site" and v != b"same-origin" for k, v in headers):
        raise ProjectUnavailable
    media = [v.lower() for k, v in headers if k == b"content-type"]
    if len(media) != 1 or media[0].split(b";")[0].strip() != b"application/x-www-form-urlencoded":
        raise InvalidProjectQuery
    return _parameters(body, form=True)


def _validate_text(value):
    if "\n" in value or "\r" in value or "\u2028" in value or "\u2029" in value:
        raise InvalidProjectQuery
    try:
        _text(value)
    except ValueError as error:
        raise InvalidProjectQuery from error


def _options(db, access, pid, params):
    if (params.get("sort", "id:desc") not in SORT or params.get("group_by", "") not in GROUPS_MENU
            or params.get("assigned_to_id", "") not in ("", "me", "*", "!*")
            or params.get("watcher_id", "me") != "me" or params.get("default_columns", "1") != "1"):
        raise InvalidProjectQuery
    subject = params.get("q", "")
    _validate_text(subject)
    if len(subject) > 128:
        raise InvalidProjectQuery
    trackers, available, selected, _ = choices(db, access, pid, params)
    controls = filter_controls(db, params, trackers)
    controls += _select("sort", "Sort by", SORT, params.get("sort", "id:desc"))
    controls += _select("group_by", "Group by", GROUPS_MENU, params.get("group_by", ""))
    checked = " checked" if "default_columns" in params else ""
    controls += (f'<label class="watch"><input type="checkbox" name="default_columns" value="1"{checked}>'
                 'Reset columns to site defaults on save</label>')
    # Rails stores the default order as nil so future site changes still apply.
    defaults = _selection(db, pid, {}, available)
    fields = definition(params, selected, use_defaults=list(selected) == list(defaults))
    return controls + _column_picker(available, selected), fields


def _draft(db, access, pid, row):
    params = read_definition(row)
    if params is not None:
        try:
            return params, _options(db, access, pid, params)
        except InvalidProjectQuery:
            pass
    return None, (None, None)


def _form(base, row, revision, params, roles, controls, error):
    title = "Edit query" if row else "New query"
    action = f'/queries/{row["id"]}' if row else base + "/queries"
    name = escape(params.get("query[name]", ""))
    description = escape(params.get("query[description]", ""))
    lock = f'<input type="hidden" name="revision" value="{revision}">' if row else ""
    parts = [_start(title, STYLE + EDITOR_STYLE), f'<a href="{base}/issues">Issues</a><h1>{title}</h1>',
             f'<form method="post" action="{action}" id="query-form">{lock}']
    if error:
        parts.append(f'<p class="danger" role="alert">{escape(error)}</p>')
    parts.append(f'<label class="wide">Name<input id="query_name" required maxlength="255" '
                 f'name="query[name]" value="{name}"></label>'
                 f'<label class="wide">Description<input id="query_description" maxlength="255" '
                 f'name="query[description]" value="{description}"></label>')
    if roles is not None:
        parts.append(_select("query[visibility]", "Visibility", {"0": "Private", "1": "Selected roles", "2": "Public"},
                             params.get("query[visibility]", "0")))
        parts.append("<fieldset><legend>Roles for selected visibility</legend>")
        for key, label in roles.items():
            checked = " checked" if key in params.get(ROLE_FIELD, []) else ""
            parts.append(f'<label><input type="checkbox" name="{ROLE_FIELD}" value="{key}"{checked}>{escape(label)}</label>')
        parts.append("</fieldset>")
    if controls is None:
        parts.append('<input type="hidden" name="keep_definition" value="1">'
                     '<p>This query uses advanced settings. Its filters, order and columns will stay unchanged.</p>')
    else:
        parts.append(controls)
    parts.append(f'<button type="submit">Save</button><a href="{base}/issues">Cancel</a></form>')
    if row:
        parts.append(f'<details class="danger"><summary>Delete query</summary><form method="post" action="{action}">'
                     f'{lock}<input type="hidden" name="_method" value="delete">'
                     '<p>This removes the saved query and its role assignments.</p>'
                     '<button type="submit">Confirm deletion</button></form></details>')
    policy = FORM_POLICY
    if controls is not None:
        nonce = secrets.token_urlsafe(24)
        parts.append(f'<script nonce="{nonce}">{SCRIPT.read_text(encoding="utf-8")}</script>')
        policy += f"; script-src 'nonce-{nonce}'".encode()
    parts.append("</main></body></html>")
    content = "".join(parts).encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive query editor output")
    return WikiDocument(content, "html", None, policy, status=422 if error else 200)


def query_editor(path, route, method, credential, query, headers, body, *, host):
    writing = method not in ("GET", "HEAD")
    if query and (writing or route["id"]):
        raise InvalidProjectQuery
    params = _submission(headers, host, body) if writing else _parameters(query)
    if not writing and params.keys() - (FILTERS | {"sort", "c[]", "per_page", "limit", "page"}):
        raise InvalidProjectQuery
    override = params.pop("_method", None)
    if override is not None and (method != "POST" or override != "delete"):
        raise InvalidProjectQuery
    deleting = method == "DELETE" or override == "delete"
    if deleting and (not route["id"] or params.keys() != {"revision"}):
        raise InvalidProjectQuery
    operation = None
    if writing:
        operation = WriteOperation.UPDATE_QUERY if route["id"] else WriteOperation.CREATE_QUERY
        if deleting:
            operation = WriteOperation.DELETE_QUERY
    with authenticated_snapshot(path, credential, operation=operation) as (db, caller):
        access = project_access(db, caller=caller)
        row = revision = None
        if route["id"]:
            row, role_ids, revision, share = current(db, access, route["id"])
            pid = row["project_id"]
            if writing and params.pop("revision", None) != revision:
                return WriteResponse(409)
        else:
            pid = project_scope(db, route["key"], access)
            allowed, share = rights(db, access, pid)
            if not allowed:
                raise ProjectUnavailable
            if "revision" in params:
                raise InvalidProjectQuery
        base = f"/projects/{pid}" if pid else ""
        target = base + "/issues"
        if deleting:
            remove(db, row["id"])
            return WriteResponse(302, location=target.encode())

        roles = None
        if share:
            roles = {str(_id(r["id"])): _text(r["name"], required=True) for r in
                     _rows(db, "SELECT id,name FROM roles WHERE builtin=0 ORDER BY position,id", ())}
        if row:
            original, (controls, fields) = _draft(db, access, pid, row)
            if not writing:
                params = dict(original or {})
                params.update({"query[name]": row["name"], ROLE_FIELD: role_ids})
            params.setdefault("query[description]", row["description"] or "")
            params.setdefault("query[visibility]", str(row["visibility"]))
            if not writing:
                return _form(base, row, revision, params, roles, controls, None)

        if row and original is None:
            metadata = {"query[name]", "query[description]", "query[visibility]", ROLE_FIELD, "keep_definition"}
            if params.get("keep_definition") != "1" or params.keys() - metadata:
                return WriteResponse(409)
        else:
            if "keep_definition" in params or (row and not {"status_id", "sort"} <= params.keys()):
                raise InvalidProjectQuery
            controls, fields = _options(db, access, pid, params)
        if not writing:
            return _form(base, row, revision, params, roles, controls, None)

        name = params.get("query[name]", "").strip()
        description = params.get("query[description]", "")
        visibility = params.get("query[visibility]", "0")
        chosen = params.get(ROLE_FIELD, [])
        _validate_text(params.get("query[name]", ""))
        _validate_text(description)
        if visibility not in ("0", "1", "2"):
            raise InvalidProjectQuery
        if roles is None and (visibility != "0" or chosen):
            raise ProjectUnavailable
        if chosen and any(key not in roles for key in chosen):
            raise InvalidProjectQuery
        error = None
        if not name or max(len(name), len(description)) > 255:
            error = "Enter a name and limit each field to 255 characters."
        elif visibility == "1" and not chosen:
            error = "Select at least one role."
        if error:
            return _form(base, row, revision, params, roles, controls, error)
        qid = save(db, access, pid, row, name, description, int(visibility), chosen, fields)
        if fields is None:
            return WriteResponse(302, location=target.encode())
        try:
            saved_query(db, "IssueQuery", str(qid), pid, caller, access.roles)
        except ProjectUnavailable:
            return WriteResponse(302, location=target.encode())
        return WriteResponse(302, location=f"{target}?query_id={qid}".encode())
