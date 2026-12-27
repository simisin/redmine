# SPDX-License-Identifier: GPL-2.0-or-later
"""Accept time entry file controls in the same transaction as their owner."""

import asyncio
from contextlib import ExitStack
from dataclasses import dataclass
from html import escape
import json
import re
from urllib.parse import urlencode

from python_core_attachment_writes import _check_upload, can_upload, receive_upload, stage_file
from python_core_attachments import attachment_type, sanitize_filename
from python_core_auth import authenticated_snapshot
from python_core_issue_bulk_form import page
from python_core_project_files import MAX_FILES, MAX_REQUEST, multipart_parts
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, global_permission
from python_core_storage import FileChanges, MAX_UPLOAD
from python_core_time_form import CUSTOM
from python_core_time_html import _home
from python_core_wiki_editor import EDIT_LIMIT
from python_core_writes import WriteResponse, check_form_request, identifier


def multipart(route, method, headers):
    return (route and method == "POST" and not route["suffix"] and route["action"] in (None, "bulk_update")
            and any(k == b"content-type" and v.lower().startswith(b"multipart/form-data") for k, v in headers))


class Rejected(Exception):
    """Propagate validation errors through database and file rollback before rendering."""


def _parse(headers, data):
    pairs, uploads, clear = [], {}, set()
    total = text_size = 0
    for key, filename, raw in multipart_parts(headers, data, 600):
        if filename is not None:
            match = CUSTOM.fullmatch(key)
            if not match or match[2]:
                raise InvalidProjectQuery
            fid = identifier(match[1])
            if fid in uploads or not filename and raw:
                raise InvalidProjectQuery
            uploads[fid] = (sanitize_filename(filename), raw) if filename else None
            total += len(raw)
        elif match := re.fullmatch(r"clear_file_([1-9][0-9]{0,18})", key):
            fid = identifier(match[1])
            if raw != b"on" or fid in clear:
                raise InvalidProjectQuery
            clear.add(fid)
        else:
            text_size += len(key) + len(raw)
            if text_size > EDIT_LIMIT:
                raise InvalidProjectQuery
            pairs.append((key, bytes(raw)))
    body = urlencode(pairs).encode()
    files = {fid: item for fid, item in uploads.items() if item is not None}
    if len(body) > EDIT_LIMIT or len(files) > MAX_FILES or total > MAX_UPLOAD or files.keys() & clear:
        raise InvalidProjectQuery
    return body, uploads, clear


@dataclass
class Submission:
    uid: int
    uploads: dict
    clear: set
    stack: ExitStack

    def apply(self, db, caller, fields, attrs, path, root, language):
        if caller.uid != self.uid or not can_upload(db, caller):
            raise ProjectUnavailable
        for fid in self.uploads.keys() | self.clear:
            if fid not in fields or fields[fid][0]["field_format"] != "attachment":
                raise ProjectUnavailable
        values = attrs.setdefault("custom_field_values", {})
        for fid in self.clear:
            field = fields[fid][0]
            if field["is_required"] or not field["filename"]:
                raise InvalidProjectQuery
            values[str(fid)] = ""
        for fid, item in self.uploads.items():
            if item is None:
                continue
            filename, content = item
            media = attachment_type(filename)
            error = _check_upload(db, caller, len(content), filename, media, "json", language)
            if error:
                if not error.body:
                    raise Rejected(error)
                parts = _home("Review time entry")
                parts.extend(f'<p role="alert">{escape(msg)}</p>' for msg in json.loads(error.body)["errors"])
                raise Rejected(page(parts, 422))
            storage = self.stack.enter_context(FileChanges(path, root))
            aid, digest = stage_file(db, storage, caller.uid, content, filename, media)
            values[str(fid)] = {"token": f"{aid}.{digest}"}
        if not values:
            del attrs["custom_field_values"]


def _preflight(path, credential, root, creating, session):
    grants = ("log_time",) if creating else ("edit_own_time_entries", "edit_time_entries")
    source = session.snapshot(path) if session else authenticated_snapshot(path, credential, record_usage=False)
    with source as (db, caller):
        if not can_upload(db, caller) or not any(global_permission(db, caller, grant) for grant in grants):
            raise ProjectUnavailable
        FileChanges(path, root).check(db)
        return caller.uid


def _submit(handler, uid, credential, headers, host, data):
    body, files, clear = _parse(headers, data)
    try:
        with ExitStack() as stack:
            submission = Submission(uid, files, clear, stack)
            return handler("POST", credential, b"", headers, body, host=host, submission=submission)
    except Rejected as error:
        return error.args[0]


async def submit_files(handler, path, route, credential, query, headers, host, root, writable, receive, length, slots,
                       *, session=None):
    check_form_request(headers, host, content_type=b"multipart/form-data")
    if query or root is None or not writable:
        raise ProjectUnavailable
    if length > MAX_REQUEST:
        return WriteResponse(413)
    if slots.locked():
        return WriteResponse(503)
    async with slots:
        uid = await asyncio.to_thread(_preflight, path, credential, root, not route["action"], session)
        data = await receive_upload(receive, length)
        if not isinstance(data, bytearray):
            return data
        return await asyncio.to_thread(_submit, handler, uid, credential, headers, host, data)
