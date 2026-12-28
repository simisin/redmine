# SPDX-License-Identifier: GPL-2.0-or-later
"""Attach a batch of files to an existing Wiki page without editing its content."""

import asyncio
from contextlib import ExitStack
from html import escape
import json
import re

from python_catalog import MAX_ROWS, WriteOperation
from python_core_attachment_writes import _check_upload, receive_upload, stage_file
from python_core_attachments import attachment_type
from python_core_content_writes import _bind, _text_field
from python_core_field_forms import StaleField, related, revision
from python_core_issue_bulk_form import STYLE, page, token_input
from python_core_membership_writes import bounded_rows
from python_core_project_files import MAX_FILES, MAX_REQUEST, multipart_files
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_resources import resource_permissions
from python_core_storage import FileChanges, MAX_UPLOAD
from python_core_time_html import _hidden
from python_core_wiki import WIKI_ROOT, WIKI_TITLE, _one, _page
from python_core_wiki_export import editable
from python_core_wiki_links import wiki_base
from python_core_wiki_render import _path, _pretty, _start
from python_core_wiki_writes import _access
from python_core_workflow_forms import project_action
from python_core_writes import WriteResponse, check_form_request

WIKI_FILES_PATH = re.compile(WIKI_ROOT + "/" + WIKI_TITLE + "/add_attachment")


def _target(db, caller, route, expected=None):
    source = _access(db, caller, route["key"], "edit_wiki_pages")
    grants = resource_permissions(db, source.project, "wiki", caller)
    item = _page(db, source.wid, route["title"])
    if not item:
        raise ProjectNotFound
    if not editable(db, caller, grants, item, item["title"]):
        raise ProjectUnavailable
    pid = item["id"]
    content = _one(db.execute("""
        SELECT c.id,c.version,c.updated_on,p.protected FROM wiki_contents c
        JOIN wiki_pages p ON p.id=c.page_id WHERE c.page_id=? LIMIT 2
    """, (pid,)).fetchall())
    if not content:
        raise ProjectNotFound
    files = bounded_rows(db, """
        SELECT id,filename,filesize,digest,description FROM attachments
        WHERE container_type='WikiPage' AND container_id=? ORDER BY id
    """, (pid,), MAX_ROWS)
    back = wiki_base(source.project) + _path(item["title"])
    # Adding a file does not increment the Wiki content version.
    stamp = revision(expected, caller.uid, source.pid, source.wid, pid, back, tuple(content), related(files))
    return item, back, stamp, MAX_ROWS - len(files)


def _open(path, root, route, session, posting):
    with session.snapshot(path) as (db, caller):
        item, back, stamp, room = _target(db, caller, route)
        FileChanges(path, root).check(db)
    if posting:
        return back, stamp
    url = back + "/add_attachment"
    parts = [_start("Add files", STYLE), f'<h1>Add files to {_pretty(item["title"])}</h1>']
    if room:
        parts.extend([
            f'<form method="post" action="{escape(url)}" enctype="multipart/form-data">',
            token_input(session, project_action(url, "post", stamp)), _hidden("revision", stamp),
            '<label>Files <input type="file" name="files[]" multiple required></label>',
            f'<p>Choose up to {min(room, MAX_FILES)} files ({MAX_UPLOAD // 1048576} MiB total). '
            'Site limits also apply.</p>',
            '<label>Description for all files <input name="description" maxlength="255"></label>',
            '<button type="submit">Add files</button></form>',
        ])
    else:
        parts.append('<p role="alert">This page has reached the attachment limit.</p>')
    parts.append(f'<a href="{escape(back)}">Return to page</a>')
    return page(parts)


def _save(path, root, route, session, back, stamp, headers, data, language):
    fields, files = multipart_files(headers, data, browser=True)
    submitted = fields.pop("revision", "")
    session.check_form_token(project_action(back + "/add_attachment", "post", submitted),
                             fields.pop("authenticity_token", ""))
    description = _text_field(fields.pop("description", "")).strip()
    if fields or len(description) > 255 or any(ord(c) < 32 for c in description):
        raise InvalidProjectQuery
    if stamp != submitted:
        raise StaleField
    with ExitStack() as stack, session.snapshot(path, WriteOperation.UPLOAD_WIKI) as (db, caller):
        item, _, _, room = _target(db, caller, route, stamp)
        if len(files) > room:
            return page([_start("Add files", STYLE), '<p role="alert">Too many files for this page.</p>'], 422)
        for name, content in files:
            error = _check_upload(db, caller, len(content), name, attachment_type(name), "json", language)
            if error:
                if not error.body:
                    return error
                messages = json.loads(error.body)["errors"]
                return page([_start("Add files", STYLE), *[f'<p role="alert">{escape(m)}</p>' for m in messages]], 422)
        uploads = {}
        for name, content in files:
            media = attachment_type(name)
            storage = stack.enter_context(FileChanges(path, root))
            aid, _ = stage_file(db, storage, caller.uid, content, name, media)
            uploads[aid] = (name, media, description)
        _bind(db, caller.uid, "WikiPage", item["id"], uploads)
    return WriteResponse(302, location=back.encode("ascii"))


async def wiki_files(path, root, route, session, method, query, headers, length, language, receive, slots):
    if query:
        raise InvalidProjectQuery
    if method != "POST":
        return await asyncio.to_thread(_open, path, root, route, session, False)
    check_form_request(headers, session.host, content_type=b"multipart/form-data")
    if length > MAX_REQUEST:
        return WriteResponse(413)
    if slots.locked():
        return WriteResponse(503)
    async with slots:
        back, stamp = await asyncio.to_thread(_open, path, root, route, session, True)
        data = await receive_upload(receive, length)
        if not isinstance(data, bytearray):
            return data
        try:
            return await asyncio.to_thread(_save, path, root, route, session, back, stamp, headers, data, language)
        except StaleField:
            return page([_start("Changes detected", STYLE), '<p role="alert">The page or its files changed.</p>',
                         f'<a href="{escape(back)}">Return to page</a>'], 409)
