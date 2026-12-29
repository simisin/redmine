# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated project and release file management in the standalone Python core."""

import asyncio
from contextlib import ExitStack
from html import escape
import json
import re

from python_catalog import MAX_ROWS, WriteOperation
from python_core_attachment_writes import _check_upload, receive_upload, stage_file
from python_core_attachments import attachment_type, sanitize_filename
from python_core_auth import authenticated_snapshot
from python_core_content_writes import _content_settings, bind_files
from python_core_documents import _file_order, _files
from python_core_field_forms import StaleField, revision
from python_core_group_admin import STYLE
from python_core_issue_bulk_form import page, token_input
from python_core_issue_list import _select
from python_core_issues import editor_snapshot
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_row, query_parameters
from python_core_resources import resource_permissions
from python_core_storage import FileChanges, MAX_UPLOAD
from python_core_time_html import _hidden
from python_core_wiki_render import _start
from python_core_workflow_forms import confirm, project_action, project_form
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

PROJECT_FILES = re.compile(r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/files(?:(?P<new>/new)|/(?P<id>[1-9][0-9]{0,18})/delete)?")
MAX_REQUEST = MAX_UPLOAD + 65536
MAX_FILES = 32
CSS = STYLE + """
.file{padding:1rem 0;border-bottom:1px solid #d7e1ec;overflow-wrap:anywhere}
.file h3,.file p{margin:.35rem 0}.file small{display:block}.file code{font-size:.8rem}
.file summary{cursor:pointer}.file details{margin-top:.5rem}.file .remove{color:#97291f}
input[type=file]{width:100%}.sort{display:flex;gap:.6rem;align-items:end;flex-wrap:wrap}
.sort label{flex:1 1 10rem}.file form{margin:.5rem 0}.file .check{flex-direction:row}
"""


def _access(db, caller, key, writing):
    project = project_row(db, key, caller)
    grants = resource_permissions(db, project, "files", caller)
    manager = project["status"] == 1 and (caller.admin or "manage_files" in grants)
    if writing and not manager:
        raise ProjectUnavailable
    return project, manager


def _base(project):
    key = project["identifier"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
        raise ProjectNotFound
    return f'/projects/{project["id"] if key.isdigit() else key}/files'


def _versions(db, project):
    rows = bounded_rows(db, """
        SELECT id,name FROM versions WHERE project_id=? ORDER BY effective_date IS NULL,effective_date,name,id
    """, (project["id"],), MAX_ROWS)
    return {str(vid): name for vid, name in rows}


def _new(db, project, caller, query, session):
    version = query_parameters(query, {"version_id"}).get("version_id", "")
    choices = {"": "Project", **_versions(db, project)}
    if version not in choices:
        raise InvalidProjectQuery
    base = _base(project)
    digest = revision(None, caller.uid, project["id"], choices)
    return page([_start("Add files", CSS), session.workspace_nav() if session else "",
                 f'<nav><a href="{base}">Files</a></nav>',
                 f'<small>{escape(project["name"])}</small><h1>Add files</h1>',
                 f'<form method="post" action="{base}" enctype="multipart/form-data">',
                 _hidden("revision", digest), token_input(session, project_action(base, "post", digest)),
                 _select("version_id", "Version", choices, version),
                 '<label>Files<input type="file" name="files[]" required multiple></label>',
                 '<small>Choose up to 32 files, 64 MiB total. Site limits also apply.</small>',
                 '<label>Description<input name="description" maxlength="255"></label>',
                 '<button>Add files</button></form>'])


def _token(caller, pid, file):
    return revision(None, caller.uid, pid, file["id"], file.get("version", {}).get("id"), file["filename"],
                    file["digest"], file["description"], file["filesize"], file["created_on"])


def _list(db, project, caller, query, language, downloads, writable, roadmap, session):
    sort = query_parameters(query, {"sort"}).get("sort", "filename")
    rows = _files(db, project["id"], _file_order(sort), "", "none", language, caller)
    base = _base(project)
    parts = [_start("Files", CSS)]
    if session:
        parts.extend([session.workspace_nav(), f'<a href="/projects/{project["id"]}">Overview</a>'])
    parts.append(f'<small>{escape(project["name"])}</small><header><h1>Files</h1>')
    if writable:
        parts.append(f'<a href="{base}/new">Add files</a>')
    parts.append('</header><form method="get" class="sort">')
    choices = {"filename": "Filename", "created_on": "Date", "size": "Size", "downloads": "Downloads"}
    options = {k + ":" + d: v + " · " + label for k, v in choices.items()
               for d, label in (("asc", "Ascending"), ("desc", "Descending"))}
    selected = sort if ":" in sort or "," in sort else sort + ":asc"
    options.setdefault(selected, selected)
    parts.extend([_select("sort", "Sort by", options, selected), "<button>Sort</button></form>"])
    if not rows:
        parts.append("<p>No files yet.</p>")
    previous = None
    for file in rows:
        version = file.get("version")
        vid = version["id"] if version else 0
        if vid != previous:
            title = escape(version["name"]) if version else "Project files"
            if vid and roadmap:
                title = f'<a href="/versions/{vid}">{title}</a>'
            parts.append(f'<h2 id="version-{vid}">{title}</h2>')
            if session and downloads:
                parts.append(session.attachment_link("versions" if vid else "projects", vid or project["id"]))
            previous = vid
        aid = file["id"]
        label = escape(file["filename"])
        if downloads:
            label = f'<a download href="{escape(file["content_url"])}">{label}</a>'
        parts.extend([f'<article class="file"><h3>{label}</h3>',
                      f'<small>{escape(file["created_on"])} · {file["filesize"]:,} B · {file["downloads"]} downloads</small>',
                      f'<p>{escape(file["description"] or "")}</p>'])
        if file["digest"]:
            parts.append(f'<details><summary>Digest</summary><code>{escape(file["digest"])}</code></details>')
        if writable:
            parts.extend(['<details><summary class="remove">Delete</summary>',
                          project_form(f"{base}/{aid}/delete", _token(caller, project["id"], file), session),
                          confirm("Delete this file"), '<button class="danger">Delete file</button></form></details>'])
        parts.append("</article>")
    return page(parts)


def multipart_parts(headers, data, max_parts):
    """Yield bounded file and text parts without discarding duplicate keys."""
    media = next(v for k, v in headers if k == b"content-type")
    match = re.fullmatch(rb'multipart/form-data;\s*boundary=([a-zA-Z0-9_-]{1,70})', media, re.I)
    if not match:
        raise InvalidProjectQuery
    boundary = b"--" + match[1]
    limit = max_parts + 2
    chunks = data.split(boundary, limit)
    if chunks[0] or chunks[-1] not in (b"--", b"--\r\n") or len(chunks) > limit:
        raise InvalidProjectQuery
    for chunk in chunks[1:-1]:
        header, sep, raw = chunk.partition(b"\r\n\r\n")
        if not sep or len(header) > 2048 or not raw.endswith(b"\r\n"):
            raise InvalidProjectQuery
        part = re.fullmatch(
            rb'\r\nContent-Disposition: form-data; name="([a-z0-9_\[\]]{1,64})"'
            rb'(?:; filename="([^"\r\n]{0,1024})"(?:\r\nContent-Type: [^\r\n]{1,256})?)?', header)
        if not part:
            raise InvalidProjectQuery
        try:
            yield part[1].decode(), part[2].decode() if part[2] is not None else None, raw[:-2]
        except UnicodeError as exc:
            raise InvalidProjectQuery from exc


def multipart_files(headers, data, *, form_names=None, browser=False):
    names = form_names if form_names is not None else {"revision", "version_id", "description"}
    if browser:
        names = names | {"authenticity_token"}
    fields, uploads = {}, []
    for key, filename, raw in multipart_parts(headers, data, MAX_FILES + len(names)):
        if (key == "files[]") != (filename is not None):
            raise InvalidProjectQuery
        if filename == "":
            if form_names is None or raw:
                raise InvalidProjectQuery
            continue
        if filename:
            uploads.append((sanitize_filename(filename), raw))
        else:
            if key not in names or key in fields or len(raw) > (32768 if form_names else 2046):
                raise InvalidProjectQuery
            try:
                fields[key] = raw.decode()
            except UnicodeError as exc:
                raise InvalidProjectQuery from exc
    if (not uploads and form_names is None or len(uploads) > MAX_FILES
            or sum(len(data) for _, data in uploads) > MAX_UPLOAD):
        raise InvalidProjectQuery
    return fields, uploads


def _preflight(path, credential, key, root, session):
    snapshot = (editor_snapshot(path, credential, session) if session else
                authenticated_snapshot(path, credential, record_usage=False))
    with snapshot as (db, caller):
        project, _ = _access(db, caller, key, True)
        FileChanges(path, root).check(db)
        return caller.uid, project["id"]


def _create(path, credential, key, root, identity, headers, data, language, session):
    fields, uploads = multipart_files(headers, data, browser=session is not None)
    description = fields.get("description", "").strip()
    if len(description) > 255 or any(ord(c) < 32 for c in description):
        raise InvalidProjectQuery
    with (ExitStack() as stack,
          editor_snapshot(path, credential, session, WriteOperation.UPLOAD_FILES) as (db, caller)):
        project, _ = _access(db, caller, key, True)
        if identity != (caller.uid, project["id"]):
            raise ProjectUnavailable
        choices = {"": "Project", **_versions(db, project)}
        digest = fields.get("revision", "")
        if session:
            session.check_form_token(project_action(_base(project), "post", digest), fields.get("authenticity_token", ""))
        revision(digest, caller.uid, project["id"], choices)
        version = fields.get("version_id", "")
        if version not in choices:
            raise InvalidProjectQuery
        for filename, content in uploads:
            error = _check_upload(db, caller, len(content), filename, attachment_type(filename), "json", language)
            if error:
                if not error.body:
                    return error
                errors = json.loads(error.body)["errors"]
                return page([_start("Review files", CSS), *[f'<p role="alert">{escape(msg)}</p>' for msg in errors]], 422)
        staged = {}
        for filename, content in uploads:
            # Each new blob needs its own rollback record until the shared DB transaction commits.
            storage = stack.enter_context(FileChanges(path, root))
            media = attachment_type(filename)
            aid, _ = stage_file(db, storage, caller.uid, content, filename, media)
            staged[aid] = (filename, media, description)
        bind_files(db, project, int(version) if version else None, caller.uid, staged, _content_settings(db))
        return WriteResponse(302, location=_base(project).encode())


def _remove(path, credential, route, root, language, headers, body, session):
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields)
    if session:
        csrf = fields.pop("authenticity_token", "")
    if set(fields) != {"revision", "confirm"} or fields["confirm"] != "1":
        raise InvalidProjectQuery
    aid = identifier(route["id"])
    with (FileChanges(path, root) as storage,
          editor_snapshot(path, credential, session, WriteOperation.REMOVE_FILE) as (db, caller)):
        project, _ = _access(db, caller, route["key"], True)
        if session:
            session.check_form_token(project_action(f"{_base(project)}/{aid}/delete", "post", fields["revision"]), csrf)
        rows = _files(db, project["id"], _file_order("filename"), "", "none", language, caller)
        file = next((r for r in rows if r["id"] == aid), None)
        if not file:
            raise ProjectNotFound
        if fields["revision"] != _token(caller, project["id"], file):
            raise StaleField
        storage.remove(db, [aid])
        return WriteResponse(302, location=_base(project).encode())


def _read(path, credential, route, query, language, downloads, writable, roadmap, session):
    with editor_snapshot(path, credential, session) as (db, caller):
        project, manager = _access(db, caller, route["key"], bool(route["new"]))
        if route["new"]:
            if not writable:
                raise ProjectUnavailable
            return _new(db, project, caller, query, session)
        if roadmap:
            try:
                resource_permissions(db, project, "issue_tracking", caller)
            except ProjectUnavailable:
                roadmap = False
        return _list(db, project, caller, query, language, downloads and caller.permits_scope("view_project"),
                     manager and writable, roadmap, session)


async def project_files(path, credential, route, method, query, language, headers, host, root,
                        downloads, roadmap, receive, length, slots, body, *, session=None):
    try:
        if method in ("GET", "HEAD"):
            return await asyncio.to_thread(_read, path, credential, route, query, language, downloads,
                                           root is not None, roadmap, session)
        if root is None:
            raise ProjectUnavailable
        if query:
            raise InvalidProjectQuery
        if route["id"]:
            check_form_request(headers, host)
            return await asyncio.to_thread(_remove, path, credential, route, root, language, headers, body, session)
        check_form_request(headers, host, content_type=b"multipart/form-data")
        if length > MAX_REQUEST:
            return WriteResponse(413)
        if slots.locked():
            return WriteResponse(503)
        async with slots:
            identity = await asyncio.to_thread(_preflight, path, credential, route["key"], root, session)
            data = await receive_upload(receive, length)
            if not isinstance(data, bytearray):
                return data
            return await asyncio.to_thread(_create, path, credential, route["key"], root, identity, headers, data,
                                           language, session)
    except StaleField:
        return page([_start("Changes detected", CSS), "<h1>Reload the file list before continuing.</h1>"], 409)
