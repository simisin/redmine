# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated issue forms and preview fragments for the standalone Python core."""

import json
import re
import secrets
from contextlib import contextmanager
from html import escape
from pathlib import Path

from python_catalog import MAX_ROWS
from python_core_attachment_writes import receive_and_store
from python_core_attachments import thumbnail_kind
from python_core_content_writes import _authorize, _content_settings, _uploads
from python_core_issue_fields import custom_controls, custom_html
from python_core_issue_form import AssigneeChoices, can_edit, controls, destination_choices, parent_value, transfer_choices
from python_core_issue_includes import _rows, issue_prose
from python_core_issue_new import CONTEXT, draft
from python_core_issue_updates import editor_context, issue_source, update_issue, visible_source
from python_core_issue_view import issue_markup
from python_core_issue_writes import create_issue
from python_core_issues import editor_snapshot, project_access
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, query_parameters
from python_core_time_policy import default_activity
from python_core_wiki_editor import EDITOR_STYLE, FORM_POLICY
from python_core_wiki_export import WikiDocument, _render, wiki_format
from python_core_wiki_render import MAX_OUTPUT, _start
from python_core_write_fields import decode_creation
from python_core_writes import WriteResponse, check_editor_post, decode_body, identifier, unique_fields
from python_tracker_xml_route import _text
from python_trackers_route import _id

ISSUE_UPLOAD_PATH = re.compile(
    r"(?:/projects/(?P<project>[1-9][0-9]{0,18})/issues|/issues/(?P<issue>[1-9][0-9]{0,18})/edit)/uploads"
)
ISSUE_EDITOR_PATH = re.compile(r"/issues/(?:(?P<id>[1-9][0-9]{0,18})/edit|(?P<preview>preview))")
ISSUE_NEW_PATH = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100}))?/issues"
    r"(?:/(?P<new>new)|/(?P<copy>[1-9][0-9]{0,18})/copy|/(?P<preview>preview))?"
)
SCRIPT = Path(__file__).with_suffix(".js")
STYLE = """
nav{display:flex;flex-wrap:wrap;gap:1rem;margin-bottom:1rem}main{box-shadow:0 2px 12px #162f4712}header{border-bottom:1px solid #dbe4ec;margin-bottom:1.5rem}
header h1{font-size:1.55rem;margin:.45rem 0 1rem}header a{font-weight:600}
fieldset{border-radius:.65rem;padding:1rem;margin:0}legend{font-weight:700;color:#224f73;padding:0 .35rem}
.grid{display:grid;gap:1rem;grid-template-columns:repeat(auto-fit,minmax(min(15rem,100%),1fr))}
.grid>*{min-width:0}label input,label select{font-weight:400}textarea{min-height:6rem}
.check{display:flex;gap:.55rem;align-items:center;font-weight:500}input[type=checkbox]{width:1.1rem;height:1.1rem}
.prose-field{display:grid;gap:.45rem}.prose-field .actions{justify-content:space-between}
.preview{background:#f7fafc;border-left:3px solid #12675c;padding:0 1rem;overflow:auto;max-height:30rem}
.footer{border-top:1px solid #dbe4ec;padding-top:1rem}#message{margin:0;color:#116352}#message.error{color:#963819}#message:empty{display:none}
:focus-visible{outline:3px solid #155e9c;outline-offset:2px}
@media(max-width:35rem){body{margin:.5rem auto;padding:0 .4rem}fieldset{padding:.7rem}}
"""


async def issue_upload(path, root, route, session, query, headers, length, language, receive):
    check_editor_post(session, headers, route.string, b"application/octet-stream")

    @contextmanager
    def snapshot(operation):
        with session.snapshot(path, operation) as (db, caller):
            if route["project"]:
                projects, _, _ = destination_choices(db, caller)
                if identifier(route["project"]) not in projects:
                    raise ProjectUnavailable
            else:
                _, access, issue = issue_source(db, caller, identifier(route["issue"]))
                if not can_edit(access, issue):
                    raise ProjectUnavailable
            yield db, caller

    return await receive_and_store(path, root, snapshot, "json", query, headers, length, language, receive)


def _preview_files(db, access, issue, data, files, downloads, thumbnails):
    removed = data.get("deleted_attachment_ids", [])
    uploads = data.get("uploads", [])
    if not isinstance(removed, list) or not isinstance(uploads, list) or len(uploads) + len(removed) > MAX_ROWS:
        raise InvalidProjectQuery
    if (removed or uploads) and files is None:
        raise ProjectUnavailable
    excluded = {identifier(aid) for aid in removed}
    if excluded and issue["id"] is None:
        raise ProjectUnavailable
    if excluded:
        available = controls(db, access, issue, True, False, requested=data).get("deleted_attachment_ids", {})
        if not excluded.issubset(available):
            raise ProjectUnavailable
    errors = []
    staged = _uploads(db, access.uid, uploads, _content_settings(db), errors)
    if errors:
        raise InvalidProjectQuery
    if not downloads:
        return []
    items = []
    for row in _rows(db, """
        SELECT id, filename, description FROM attachments
        WHERE container_type='Issue' AND container_id=? ORDER BY created_on,id
    """, (issue["id"],)):
        if row["id"] in excluded:
            continue
        name = _text(row["filename"], required=True)
        if name in (".", "..") or "/" in name or "\\" in name:
            raise ValueError("Invalid attachment name")
        item = dict(id=_id(row["id"]), filename=name, description=_text(row["description"]))
        if thumbnail_kind(name, thumbnails):
            item["thumbnail_url"] = True
        items.append(item)
    for aid, (name, _, description) in staged.items():
        items.append(dict(id=aid, filename=name, description=description, staged=True))
    if len(items) > MAX_ROWS:
        raise InvalidProjectQuery
    return items


def _preview(db, caller, access, issue, headers, body, language, files, downloads, thumbnails, wiki_enabled,
             wiki_downloads):
    def reject(_):
        raise InvalidProjectQuery

    data = decode_body(headers, body, json_fields=lambda data: data, form_fields=unique_fields, xml_fields=reject)
    if not isinstance(data, dict) or data.keys() - {"text", "uploads", "deleted_attachment_ids"}:
        raise InvalidProjectQuery
    text = data.get("text")
    if not isinstance(text, str):
        raise InvalidProjectQuery
    try:
        issue_prose(text, True)
    except ValueError as error:
        raise InvalidProjectQuery from error
    items = _preview_files(db, access, issue, data, files, downloads, thumbnails)
    blocks = {"preview": text} if text.strip() else {}
    return issue_markup(db, caller, issue["project_id"], blocks, items, language, wiki_enabled, wiki_downloads, thumbnails)


def new_preview(query):
    try:
        params = query_parameters(query, {"issue_id", "project_id"})
    except InvalidProjectQuery:
        return False
    return "issue_id" not in params and "project_id" in params


def _new_form(path, route, credential, query, method, headers, body, files, session):
    allowed = {*CONTEXT, "copy_from", "lock_version", "issue[tracker_id]", "issue[status_id]",
               "issue[parent_issue_id]", "issue[fixed_version_id]"}
    if method in ("GET", "HEAD"):
        allowed.update(("watcher_q", "watcher_page", "watcher_ids"))
    params = query_parameters(query, allowed)
    if "watcher_page" in params and "watcher_q" not in params:
        raise InvalidProjectQuery
    parent = params.pop("issue[parent_issue_id]", None)
    version = params.pop("issue[fixed_version_id]", None)
    if version is not None and (method == "POST" or not route["key"] or route["copy"]
                                or "copy_from" in params or parent is not None):
        raise InvalidProjectQuery
    if parent is not None and (method == "POST" or route["copy"] or "copy_from" in params):
        raise InvalidProjectQuery
    for name in ("tracker_id", "status_id"):
        nested = f"issue[{name}]"
        if nested in params:
            if name in params:
                raise InvalidProjectQuery
            params[name] = params.pop(nested)
    if route["copy"]:
        if "copy_from" in params:
            raise InvalidProjectQuery
        params["copy_from"] = route["copy"]
    if method == "POST":
        selected = decode_creation(headers, body, params, {"copy_from"})
        if selected.keys() - {*CONTEXT, "lock_version"} or selected.keys() & params.keys():
            raise InvalidProjectQuery
        params.update(selected)
    key = params.pop("project_id", route["key"])
    if key is not None and (type(key) not in (int, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,100}", str(key))):
        raise InvalidProjectQuery
    if route["key"] and route["key"] != str(key):
        raise InvalidProjectQuery
    with editor_snapshot(path, credential, session) as (db, caller):
        result = draft(db, caller, str(key) if key is not None else None, params, files is not None)
        if result is None:
            return WriteResponse(409)
        project, issue, fields, custom, selection = result
        if version is not None:
            vid = identifier(version)
            if vid not in fields.get("fixed_version_id", {}):
                raise ProjectUnavailable
            issue["fixed_version_id"] = selection["fixed_version_id"] = vid
        if parent is not None:
            _, _, source = visible_source(db, caller, identifier(parent))
            if ("parent_issue_id" not in fields or source["project_id"] != project["id"]
                    or source["was_closed"]):
                raise ProjectUnavailable
            issue["parent_issue_id"] = str(source["id"])
        return _form(project, issue, fields, wiki_format(db), None, custom, selection, session)


def issue_editor(path, route, method, credential, query, headers, body, language, *,
                 host, files, downloads, thumbnails, allow_time, wiki_enabled, creating=False, session=None):
    origins = [value.lower() for name, value in headers if name == b"origin"]
    if origins and origins != [b"https://" + host]:
        raise ProjectUnavailable
    if session is not None and method == "POST":
        if not query.isascii():
            raise ProjectUnavailable
        action = route.string + ("?" + query.decode("ascii") if route["preview"] else "")
        check_editor_post(session, headers, action, b"application/json")
    if creating and not route["preview"]:
        if route["new"] or route["copy"]:
            return _new_form(path, route, credential, query, method, headers, body, files, session)
        return create_issue(path, {"key": route["key"], "format": "json"}, method, credential, query, headers,
                            body, language, files=files, host=host, thumbnails=thumbnails, editor=True, session=session)
    if route["preview"]:
        params = query_parameters(query, {"issue_id", "project_id"})
        iid = None if creating else identifier(params.get("issue_id"))
    else:
        iid = identifier(route["id"])
        if method == "POST":
            return update_issue(path, {"id": iid, "format": "json"}, "PATCH", credential, query, headers,
                                body, language, files=files, allow_time=allow_time, editor=True, session=session)
    with editor_snapshot(path, credential, session) as (db, caller):
        if creating:
            project, _ = _authorize(db, caller, params["project_id"], "issue_tracking", "add_issues")
            access = project_access(db, caller=caller, project_id=project["id"])
            issue = {"project_id": project["id"], "id": None}
        else:
            project, access, issue = issue_source(db, caller, iid)
            if not can_edit(access, issue):
                raise ProjectUnavailable
        if route["preview"]:
            if params.get("project_id") not in (None, project["identifier"], str(project["id"])):
                raise InvalidProjectQuery
            payload = _preview(db, caller, access, issue, headers, body, language, files, downloads,
                               thumbnails, wiki_enabled, session.wiki_mode.endswith("+files") if session else downloads)
        else:
            params = query_parameters(query, {"project_id", "tracker_id", "status_id", "lock_version"})
            if params:
                lock = params.pop("lock_version", "")
                if not re.fullmatch("[0-9]{1,19}", lock):
                    raise InvalidProjectQuery
                if int(lock) != issue["lock_version"]:
                    return WriteResponse(409)
            target_project, dest, target, _, status, rules = editor_context(db, project, access, issue, params.copy())
            fields = controls(db, dest, target, files is not None, allow_time, rules=rules)
            transfer_choices(db, access, issue, target, fields, rules)
            if "parent_issue_id" in fields:
                target["parent_issue_id"] = parent_value(db, caller, target, issue)
            custom = custom_controls(db, dest, target, access, issue, rules, files=files is not None)
            activity = default_activity(db, target_project["id"], dest.uid) if "time_entry" in fields else None
            target["status_id"] = status["id"]
            selection = {k: target[k] for k in ("project_id", "tracker_id") if target[k] != issue[k]}
            if "project_id" in selection:
                selection["tracker_id"] = target["tracker_id"]
            if "status_id" in params and (selection or status["id"] != issue["status_id"]):
                selection["status_id"] = status["id"]
            return _form(target_project, target, fields, wiki_format(db), activity, custom, selection, session)
    fragment = json.loads(_render(payload))["preview"] if payload else ""
    content = fragment.encode() or b'<p class="empty-preview">Nothing to preview</p>'
    return WikiDocument(content, "html", None, FORM_POLICY + b"; img-src 'self'")


def _select(field, label, choices, current, *, optional=True, model="issue"):
    html = [f'<label>{label}<select id="{model}_{field}" name="{model}[{field}]">']
    if optional:
        html.append('<option value="">Unassigned</option>')
    if current and current not in choices:
        html.append(f'<option value="{_id(current)}" selected>Current (#{current})</option>')
    sections = choices.sections if isinstance(choices, AssigneeChoices) else [(None, choices)]
    for title, items in sections:
        if title is not None:
            html.append(f'<optgroup label="{escape(title)}">')
        for key, name in items.items():
            selected = " selected" if key == current else ""
            if selected:
                current = None
            html.append(f'<option value="{key}"{selected}>{escape(name)}</option>')
        if title is not None:
            html.append('</optgroup>')
    return "".join(html) + "</select></label>"


def _textarea(field, label, text, rows):
    return f"""<div class="prose-field">
<div class="actions"><label for="issue_{field}">{label}</label>
<button type="button" data-preview="{field}" aria-controls="preview_{field}" disabled>Preview {label.lower()}</button></div>
<textarea class="wiki-edit" id="issue_{field}" name="issue[{field}]" rows="{rows}">
{escape(text)}</textarea>
<small data-size="{field}"></small>
<section id="preview_{field}" class="preview wiki" aria-label="{label} preview" hidden></section></div>"""


def _form(project, issue, fields, formatting, activity, custom, selection, session):
    creating = issue["id"] is None
    iid = "" if creating else _id(issue["id"])
    source = fields.get("copy_from")
    version = issue["lock_version"]
    if (source or not creating) and (type(version) is not int or version < 0):
        raise ValueError("Invalid lock version")
    nonce = secrets.token_urlsafe(24)
    policy = FORM_POLICY + f"; script-src 'nonce-{nonce}'; connect-src 'self'; img-src 'self'".encode()
    title = escape(_text(issue["subject"] or "", required=not creating))
    name = escape(_text(project["name"], required=True))
    if creating:
        heading = f"Copy issue #{source}" if source else "New issue"
        action = f'/projects/{_id(project["id"])}/issues'
        back = f"/issues/{source}" if source else action + "/new"
        cancel = "Cancel" if source else "Start over"
        caption = name
        save = "Create issue"
    else:
        heading = "Edit issue"
        action = f"/issues/{iid}/edit"
        back = f"/issues/{iid}"
        cancel = "Cancel"
        caption = f"{name} / #{iid}"
        save = "Save changes"
    tokens = nav = ""
    if session is not None:
        if creating and not source:
            back, cancel = action, "Cancel"
        target = f'project_id={_id(project["id"])}' if creating else f"issue_id={iid}"
        preview = session.form_token("/issues/preview?" + target)
        tokens = f' data-save-token="{session.form_token(action)}" data-preview-token="{preview}"'
        if "uploads" in fields:
            upload = session.form_token(action + "/uploads")
            tokens += f' data-upload-token="{upload}"'
        nav = session.workspace_nav()
    parts = [_start(heading, EDITOR_STYLE + STYLE), nav, f"""
<header><a href="{back}">{caption}</a>
<h1>{heading}</h1><p>{title}</p></header>
<form id="issue-form" action="{action}" method="post" data-issue="{iid}" data-copy-from="{source or ''}"
      data-selection="{escape(json.dumps(selection))}"{tokens}>"""]
    if version is not None:
        parts.append(f'<input type="hidden" id="issue_lock_version" name="issue[lock_version]" value="{version}">')
    parts.append("<noscript>Enable JavaScript to preview and save changes.</noscript>")
    context = []
    for key, label in (("project_id", "Project"), ("tracker_id", "Tracker"), ("status_id", "Status")):
        if key in fields:
            context.append(_select(key, label, fields[key], issue[key], optional=False))
    if context:
        parts.append('<div class="grid">' + "".join(context) + '</div>')
    if not creating and ("project_id" in selection or "tracker_id" in selection):
        parts.append("<p>Saving clears fields unavailable at the destination. "
                     "Files in those fields will no longer be accessible.</p>")
    if selection and not creating:
        parts.append('<button type="button" data-reset>Restore original project, tracker and status</button>')
    if "subject" in fields:
        parts.append(f'<label>Subject<input name="issue[subject]" id="issue_subject" value="{title}" '
                     'maxlength="255" required></label>')
    if "is_private" in fields:
        checked = " checked" if issue["is_private"] else ""
        parts.append(f'<label class="check"><input type="checkbox" id="issue_is_private" '
                     f'name="issue[is_private]" value="1"{checked}>Private issue</label>')
    if "description" in fields:
        parts.append(_textarea("description", "Description", issue_prose(issue["description"], True) or "", 10))
    properties = []
    for key, label in (("priority_id", "Priority"), ("assigned_to_id", "Assignee"),
                       ("category_id", "Category"), ("fixed_version_id", "Target version")):
        if key in fields and (fields[key] or issue[key]):
            properties.append(_select(key, label, fields[key], issue[key], optional=key != "priority_id"))
    for key, label, attrs in (("parent_issue_id", "Parent issue", 'type="text" placeholder="#123"'),
                              ("start_date", "Start date", 'type="date"'), ("due_date", "Due date", 'type="date"'),
                              ("estimated_hours", "Estimated hours", 'type="text"'),
                              ("done_ratio", "Progress (%)", 'type="number" min="0" max="100"')):
        if key in fields:
            value = "" if issue[key] is None else escape(str(issue[key]))
            properties.append(f'<label>{label}<input {attrs} id="issue_{key}" name="issue[{key}]" value="{value}"></label>')
    if properties:
        parts.append('<fieldset><legend>Properties</legend><div class="grid">' + "".join(properties) + '</div></fieldset>')
    if custom:
        parts.append('<fieldset><legend>Custom fields</legend>')
        if source and any(field["field_format"] == "attachment" for field, *_ in custom.values()):
            parts.append("<p>File fields start empty on copies. Choose a new file for each required field.</p>")
        parts.append('<div class="grid">' + custom_html(custom) + '</div></fieldset>')
    if "time_entry" in fields:
        parts.append('<fieldset id="log_time"><legend>Log time</legend><div class="grid">'
                     '<label>Hours<input id="time_entry_hours" name="time_entry[hours]" placeholder="1h 30m"></label>')
        parts.append(_select("activity_id", "Activity", fields["time_entry"], activity, model="time_entry"))
        parts.append('<label>Comments<input name="time_entry[comments]" id="time_entry_comments"></label></div></fieldset>')
    if "notes" in fields:
        parts.append(_textarea("notes", "Notes", "", 5))
        if "private_notes" in fields:
            parts.append('<label class="check"><input type="checkbox" id="issue_private_notes" '
                         'name="issue[private_notes]" value="1">Private notes</label>')
    if fields.get("copy_options"):
        parts.append('<fieldset><legend>Copy options</legend>')
        for key, label in fields["copy_options"].items():
            parts.append(f'<label class="check"><input type="checkbox" name="{key}" id="{key}" '
                         f'data-copy-option value="1" checked>{label}</label>')
        parts.append("</fieldset>")
    if fields.get("watchers"):
        parts.append('<fieldset><legend>Watchers</legend>')
        if fields.get("watcher_search"):
            term, number, more, count = fields["watcher_search"]
            parts.append(f'<label>Search project members by name<input type="search" id="watcher-search" '
                         f'maxlength="100" value="{escape(term)}"></label><div class="actions">'
                         '<button type="button" data-watcher-page="1">Search members</button>')
            if number > 1:
                parts.append(f'<button type="button" data-watcher-page="{number - 1}">Previous members</button>')
            if more:
                parts.append(f'<button type="button" data-watcher-page="{number + 1}">Next members</button>')
            parts.append("</div>")
            parts.append(f'<p role="status">Page {number} · {count} matches on this page. '
                         'Your own name and selected watchers stay in the list.</p>')
        parts.append('<div class="grid">')
        for uid, label in fields["watchers"].items():
            checked = " checked" if uid in fields["selected_watchers"] else ""
            parts.append(f'<label class="check"><input type="checkbox" name="issue[watcher_user_ids][]" '
                         f'value="{_id(uid)}"{checked}>{escape(label)}</label>')
        parts.append("</div></fieldset>")
    if "uploads" in fields:
        parts.append('<fieldset><legend>Attachments</legend><label>Upload files<input type="file" multiple id="files"></label>')
        for aid, filename in fields.get("deleted_attachment_ids", {}).items():
            parts.append(f'<label class="check"><input type="checkbox" name="issue[deleted_attachment_ids][]" '
                         f'value="{aid}">Remove {escape(filename)}</label>')
        parts.append("</fieldset>")
    info = escape(formatting) + (f" · Version {version}" if version is not None else "")
    more = '<button type="submit" data-continue disabled>Create and continue</button>' if creating else ""
    parts.append(f"""<p role="status" id="message" aria-live="polite"></p>
<div class="actions footer"><button type="submit" disabled>{save}</button>{more}
<a href="{back}">{cancel}</a><small>{info}</small></div>
</form><script nonce="{nonce}">{SCRIPT.read_text(encoding="utf-8")}</script></main></body></html>""")
    content = "".join(parts).encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Issue form too large")
    return WikiDocument(content, "html", None, policy)
