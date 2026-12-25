# SPDX-License-Identifier: GPL-2.0-or-later
"""Standalone Wiki draft, preview and editor save actions."""

from __future__ import annotations

import re
import secrets
from contextlib import contextmanager
from html import escape
from pathlib import Path
from urllib.parse import quote

from python_catalog import MAX_ROWS, document
from python_core_attachment_writes import receive_and_store
from python_core_content_writes import _content_settings, _uploads
from python_core_issues import editor_snapshot
from python_core_project_tree import permitted
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, query_parameters
from python_core_resources import resource_permissions
from python_core_user_preferences import toolbar_languages
from python_core_wiki import encoded_wiki_path
from python_core_wiki import WIKI_ROOT, WIKI_TITLE, WikiRedirect, _content, _page, _redirect, _titleize, bounded_text, MAX_TEXT
from python_core_wiki_attachments import prepare_images, preview_images
from python_core_wiki_export import WikiDocument, _render, editable, wiki_format
from python_core_wiki_issues import resolve_issues
from python_core_wiki_links import resolve_links, wiki_base
from python_core_wiki_recent import resolve_recent
from python_core_wiki_render import _path, _pretty, _start
from python_core_wiki_sections import extract_sections, section_hash
from python_core_wiki_writes import _access, change_wiki, editor_text, has_wiki_alias
from python_core_write_fields import decode_wiki
from python_core_writes import check_editor_post, check_form_request, decode_body, identifier, unique_fields
from python_tracker_xml_route import _text
from python_trackers_route import _id

EDIT_LIMIT = 128 * 1024
WIKI_UPLOAD_PATH = re.compile(WIKI_ROOT + "/" + WIKI_TITLE + "/uploads")
WIKI_EDITOR_PATH = re.compile(
    WIKI_ROOT + r"/(?:(?P<new>new)|" + WIKI_TITLE + r"/(?:edit(?:\.(?P<format>json))?|(?P<preview>preview)))"
)
FORM_POLICY = b"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'"
EDITOR_SCRIPT = Path(__file__).with_suffix(".js")
EDITOR_STYLE = """
body{background:#f5f8fb;margin:1.5rem auto}main{background:white;padding:clamp(.85rem,3vw,2rem);border-radius:1rem}
form{display:grid;gap:1rem}label{font-weight:600;display:block}
input,textarea,button,select{box-sizing:border-box;font:inherit;max-width:100%;border:1px solid #889caf;border-radius:.4rem;padding:.48rem}
input:not([type=checkbox]),textarea,select{width:100%}textarea{font-family:monospace;min-height:18rem;resize:vertical;line-height:1.55}
button{cursor:pointer;background:white;color:#154776;font-weight:600;padding-inline:1rem}
button[type=submit]{background:#145992;border-color:#145992;color:white}button:disabled{opacity:.55}
.actions{display:flex;gap:.8rem;align-items:center;flex-wrap:wrap}fieldset{border:1px solid #dbe4ec;min-width:0}
#message{color:#8e3216}#preview{border-left:3px solid #1466a5;padding:0 1rem}#preview table{display:block;overflow:auto}
"""


async def wiki_upload(path, root, route, session, query, headers, length, language, receive):
    check_editor_post(session, headers, encoded_wiki_path(route).decode("ascii"), b"application/octet-stream")

    @contextmanager
    def snapshot(operation):
        with session.snapshot(path, operation) as (db, caller):
            access = _access(db, caller, route["key"], "edit_wiki_pages")
            grants = resource_permissions(db, access.project, "wiki", caller)
            title = _titleize(route["title"])
            if not route["title"].strip() or not re.fullmatch(WIKI_TITLE, title):
                raise InvalidProjectQuery
            page = _page(db, access.wid, title)
            if not page and has_wiki_alias(db, access.wid, title):
                raise ProjectNotFound
            if not editable(db, caller, grants, page, title):
                raise ProjectUnavailable
            yield db, caller

    return await receive_and_store(path, root, snapshot, "json", query, headers, length, language, receive)


def _new_page(db, access, caller, grants, base, method, query, headers, body, session):
    params = query_parameters(query, {"parent", "title"})
    if method == "POST":
        def reject(_):
            raise InvalidProjectQuery

        if session:
            check_form_request(headers, session.host)
        fields = decode_body(headers, body, json_fields=lambda data: data, xml_fields=reject, form_fields=unique_fields)
        if session:
            session.check_form_token(base + "new", fields.pop("authenticity_token", ""))
        if not isinstance(fields, dict) or fields.keys() - {"parent", "title"} or params.keys() & fields.keys():
            raise InvalidProjectQuery
        params.update(fields)
    title = editor_text(params.get("title")) or ""
    parent = editor_text(params.get("parent")) or ""
    error = ""
    if method == "POST":
        name = _titleize(title.strip())
        if not re.fullmatch(WIKI_TITLE, name):
            error = "Choose a valid page title."
        elif _page(db, access.wid, name) or has_wiki_alias(db, access.wid, name):
            error = "This title is already in use. Choose another title."
        elif not editable(db, caller, grants, None, name):
            raise ProjectUnavailable
        else:
            url = base + _path(name) + "/edit"
            if parent:
                url += "?parent=" + quote(parent, safe="")
            return WikiRedirect(url.encode("ascii"))
    token = (f'<input type="hidden" name="authenticity_token" value="{session.form_token(base + "new")}">'
             if session else "")
    html = _start("New Wiki page") + f"""
<style>{EDITOR_STYLE}</style><h1>New Wiki page</h1>
<form method="post" action="{base}new">{token}
<div role="alert">{error}</div>
<label>Page title<input name="title" maxlength="255" value="{escape(title)}" required autofocus></label>
<input type="hidden" name="parent" value="{escape(parent)}">
<div class="actions"><button type="submit">Continue</button><a href="{base}index">Cancel</a></div>
</form></main></body></html>"""
    return WikiDocument(html.encode(), "html", None, FORM_POLICY, status=422 if error else 200)


def _parents(db, wid, page_id):
    rows = db.execute("SELECT id,title,parent_id FROM wiki_pages WHERE wiki_id=? ORDER BY lower(title) LIMIT ?",
                      (wid, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many parent options")
    parents = {row["id"]: row["parent_id"] for row in rows}
    options = []
    for row in rows:
        current, seen = row["id"], set()
        while current and current != page_id:
            if current in seen or current not in parents:
                raise ValueError("Invalid Wiki tree")
            seen.add(current)
            current = parents[current]
        if not current:
            options.append(dict(id=_id(row["id"]), title=_text(row["title"], required=True)))
    return options


def _attachments(db, page):
    if not page:
        return []
    rows = db.execute("""
        SELECT id,filename FROM attachments WHERE container_type='WikiPage' AND container_id=?
        ORDER BY created_on, id LIMIT ?
    """, (page["id"], MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many Wiki files")
    return [dict(id=_id(row["id"]), filename=_text(row["filename"], required=True)) for row in rows]


def _preview(db, caller, access, page, title, body, headers, files, downloads, thumbnails, issue_links, language):
    params = {}
    data = decode_wiki(headers, body, params, preview=True)
    if data.keys() - {"text", "comments", "version", "uploads", "deleted_attachment_ids"}:
        raise InvalidProjectQuery
    text = editor_text(data.get("text")) or ""
    uploads = data.get("uploads", [])
    if uploads and files is None:
        raise ProjectUnavailable
    errors = []
    staged = _uploads(db, caller.user["id"], uploads, _content_settings(db), errors)
    if errors:
        raise InvalidProjectQuery
    removed = data.get("deleted_attachment_ids", [])
    if not isinstance(removed, list) or len(removed) > MAX_ROWS:
        raise InvalidProjectQuery
    excluded = {identifier(value) for value in removed}
    images = preview_images(db, page, staged, excluded, thumbnails) if downloads else {}
    links, includes = resolve_links(db, caller, access.project, access.wiki, [(title if page else None, text)])
    if downloads and includes:
        prepare_images(db, {}, includes, storage=None, thumbnails=thumbnails)
    texts = [text, *(page["text"] for page in includes.values())]
    formatting = wiki_format(db)
    return dict(preview=True, title=title, text=text, formatting=formatting, images=images,
                links=links, includes=includes, parent=title if page else None,
                issues=resolve_issues(db, caller, texts, language, formatting) if issue_links else {},
                recent=resolve_recent(db, caller, access.project, texts))


def _draft(db, caller, access, page, title, params, grants, uploads):
    version, section = params.get("version"), params.get("section")
    if version and "view_wiki_edits" not in grants:
        raise ProjectUnavailable
    if version is not None:
        identifier(version)
    formatting = wiki_format(db)
    parent = None
    if page:
        pid = _id(page["id"])
        current, text = _content(db, pid, None)
        lock = _id(current["version"])
        if version:
            _, text = _content(db, pid, version)
        parent = page["parent_id"]
    else:
        if version or section is not None:
            raise ProjectNotFound
        pid, lock, text = 0, 0, ""
        if params.get("parent"):
            match = _page(db, access.wid, params["parent"])
            if match:
                parent = match["id"]
    text = bounded_text(text, MAX_TEXT)
    if not text or not text.strip():
        text = {"common_mark": "# ", "textile": "h1. "}.get(formatting, "") + title.replace("_", " ")
    draft = dict(title=title, page_id=pid, version=lock, comments="", text=text, formatting=formatting,
                 attachments=_attachments(db, page), uploads=uploads, parent_id=parent,
                 can_delete=uploads and (caller.admin or "delete_wiki_pages_attachments" in grants))
    if version:
        draft["source_version"] = int(version)
    if section is not None:
        if version:
            raise InvalidProjectQuery
        number = identifier(section)
        _, selected, _ = extract_sections(text, formatting, number)
        if not selected:
            raise ProjectNotFound
        draft.update(section=number, section_hash=section_hash(selected), text=selected)
    if not page or permitted(db, caller, access.pid, "rename_wiki_pages"):
        draft["parents"] = _parents(db, access.wid, pid)
    return draft


def wiki_editor(path, route, method, credential, query, headers, body, language,
                *, host, files, thumbnails, downloads, issue_links=False, session=None):
    if session and method == "POST" and not route["new"]:
        check_editor_post(session, headers, encoded_wiki_path(route).decode("ascii"), b"application/json")
    if method == "POST" and not route["new"] and not route["preview"]:
        if query:
            raise InvalidProjectQuery
        target = {"key": route["key"], "title": route["title"], "format": "json"}
        return change_wiki(path, target, method, credential, query, headers, body, language,
                           host=host, files=files, thumbnails=thumbnails, editor=True, session=session)
    with editor_snapshot(path, credential, session) as (db, caller):
        access = _access(db, caller, route["key"], "edit_wiki_pages")
        grants = resource_permissions(db, access.project, "wiki", caller)
        base = wiki_base(access.project)
        if route["new"]:
            return _new_page(db, access, caller, grants, base, method, query, headers, body, session)
        params = query_parameters(query, set() if route["preview"] else {"parent", "version", "section"})
        title = _titleize(route["title"])
        if not route["title"].strip() or not re.fullmatch(WIKI_TITLE, title):
            raise InvalidProjectQuery
        page = _page(db, access.wid, title)
        if page:
            title = _text(page["title"], required=True)
        else:
            redirect = _redirect(db, access.wid, title, "https://" + host.decode("ascii"), "edit", caller,
                                 check_wiki=True)
            if redirect:
                if route["preview"]:
                    raise ProjectNotFound
                return redirect
        if not editable(db, caller, grants, page, title):
            raise ProjectUnavailable
        if route["preview"]:
            payload = _preview(db, caller, access, page, title, body, headers, files, downloads, thumbnails,
                               issue_links, language)
        else:
            draft = _draft(db, caller, access, page, title, params, grants, files is not None)
            languages = (toolbar_languages(db, caller.uid)
                         if not route["format"] and draft["formatting"] == "common_mark" else ())
    if route["preview"]:
        return WikiDocument(_render(payload), "html", None, FORM_POLICY + b"; img-src 'self'")
    if route["format"]:
        return WikiDocument(document("wiki_edit", draft, "json"), "json", None)
    return _editor_html(base, draft, languages, session)


def _code_toolbar(languages):
    if not languages:
        return ""
    options = "".join(f'<option>{escape(name)}</option>' for name in languages)
    return ('<div class="actions"><label for="code_language">Code language</label>'
            '<select id="code_language" style="width:auto"><option value="">Plain text</option>'
            f'{options}</select><button type="button" id="insert_code" disabled>Insert code block</button></div>')


def _editor_html(base, draft, languages, session):
    page = base + _path(draft["title"])
    cancel = page if draft["page_id"] else base + "index"
    nonce = secrets.token_urlsafe(24)
    policy = FORM_POLICY + f"; script-src 'nonce-{nonce}'; connect-src 'self'; img-src 'self'".encode()
    context = f'Current version {draft["version"]}' if draft["page_id"] else "New page"
    if "source_version" in draft:
        context += f' · Restoring version {draft["source_version"]}'
    if "section" in draft:
        context += f' · Section {draft["section"]}'
    tokens = ""
    if session:
        tokens = (f' data-save-token="{session.form_token(page + "/edit")}"'
                  f' data-preview-token="{session.form_token(page + "/preview")}"')
        if draft["uploads"]:
            tokens += f' data-upload-token="{session.form_token(page + "/uploads")}"'
    parts = [_start("Edit " + draft["title"]), session.workspace_nav() if session else "", f"""
<style>{EDITOR_STYLE}</style>
<small>Wiki / {context}</small><h1>{_pretty(draft["title"])}</h1>
<form id="wiki_form" method="post" action="{escape(page)}/edit" data-page="{escape(page)}"
 data-id="{draft["page_id"]}" data-version="{draft["version"]}"{tokens}>
{_code_toolbar(languages)}
<div><label for="content_text">Page content</label>
<textarea id="content_text" name="content[text]" rows="16" accesskey="e">
{escape(draft["text"])}</textarea></div>
<div class="actions"><button type="button" id="show_preview" aria-controls="preview" disabled>Preview</button>
<small>{escape(draft["formatting"])} · <span id="size"></span></small></div>
<section id="preview" aria-label="Preview" hidden></section>"""]
    if "section" in draft:
        parts.append(f'<input type="hidden" name="section" value="{draft["section"]}">'
                     f'<input type="hidden" name="section_hash" value="{draft["section_hash"]}">')
    if draft.get("parents"):
        parts.append('<label>Parent page<select name="parent_id"><option value="">No parent</option>')
        for option in draft["parents"]:
            selected = " selected" if option["id"] == draft["parent_id"] else ""
            parts.append(f'<option value="{option["id"]}"{selected}>{_pretty(option["title"])}</option>')
        parts.append("</select></label>")
    if draft["attachments"] or draft["uploads"]:
        parts.append("<fieldset><legend>Attachments</legend>")
        for item in draft["attachments"]:
            name = escape(item["filename"])
            if draft["can_delete"]:
                parts.append(f'<label><input type="checkbox" name="remove" value="{item["id"]}"> Remove {name}</label>')
            else:
                parts.append(f"<div>{name}</div>")
        if draft["uploads"]:
            parts.append('<label>Add files<input id="files" type="file" multiple></label>')
        parts.append("</fieldset>")
    parts.append(f"""
<label>Change summary<input name="comments" maxlength="1024" autocomplete="off"></label>
<div id="message" role="status" aria-live="polite"></div>
<div class="actions"><button type="submit" disabled>Save</button><a href="{escape(cancel)}">Cancel</a></div>
<noscript>Enable JavaScript to preview and save changes.</noscript></form></main>
<script nonce="{nonce}">{EDITOR_SCRIPT.read_text(encoding="utf-8")}</script></body></html>""")
    return WikiDocument("".join(parts).encode(), "html", None, policy)
