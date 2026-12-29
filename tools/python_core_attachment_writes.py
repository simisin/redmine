# SPDX-License-Identifier: GPL-2.0-or-later
"""Standalone Redmine uploads and attachment metadata mutations."""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

from python_catalog import WriteOperation, document
from python_core_attachment_detail import CONTAINERS, _container_project, _visible_issue
from python_core_attachments import attachment_type, extension_allowed, sanitize_filename
from python_core_auth import authenticated_snapshot
from python_core_journals import journal_update
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, global_permission, permissions_for, project_roles,
    project_row, query_parameters, require_visible, tracker_ids,
)
from python_core_storage import FileChanges, MAX_UPLOAD
from python_core_webhooks import enqueue_issue
from python_core_write_fields import decode_record
from python_core_writes import FieldError, WriteResponse, identifier, validation_errors
from python_tracker_xml_route import _text
from python_trackers_route import _id

UPLOAD_PATH = re.compile(r"/uploads\.(?P<format>json|xml)")
UPLOAD_GRANTS = (
    "add_issues", "edit_issues", "edit_own_issues", "copy_issues", "add_issue_notes", "manage_news",
    "add_documents", "edit_documents", "manage_files", "edit_wiki_pages", "add_messages", "edit_messages",
    "edit_own_messages",
)


def _settings(db):
    return dict(db.execute("""
        SELECT name,value FROM settings WHERE name IN
            ('attachment_extensions_allowed','attachment_extensions_denied','attachment_max_size','webhooks_enabled')
    """))


def _name(raw):
    if not isinstance(raw, str):
        raise InvalidProjectQuery
    return sanitize_filename(raw)


def _validate(values, settings, errors, *, changed):
    filename, media, description = values
    try:
        for text in values:
            _text(text)
    except ValueError as exc:
        raise InvalidProjectQuery from exc
    if media and ("\r" in media or "\n" in media or len(media) > 255):
        raise InvalidProjectQuery
    if not filename.strip():
        errors.append(FieldError("filename", "blank"))
    if filename in (".", "..") or "/" in filename or "\\" in filename:
        raise InvalidProjectQuery
    for key, value in (("filename", filename), ("description", description)):
        if value and len(value) > 255:
            errors.append(FieldError(key, "too_long", 255))
    if changed and not extension_allowed(filename, settings):
        errors.append(FieldError("base", "error_attachment_extension_not_allowed",
                                 substitutions=(("extension", Path(filename).suffix),)))


def can_upload(db, caller):
    return any(global_permission(db, caller, permission) for permission in UPLOAD_GRANTS)


def _check_upload(db, caller, length, filename, media, fmt, language):
    if not can_upload(db, caller):
        raise ProjectUnavailable
    settings = _settings(db)
    errors = []
    limit = int(settings.get("attachment_max_size") or "5120") * 1024
    if length > limit:
        errors.append(FieldError("base", "error_attachment_too_big", substitutions=(("max_size", str(limit)),)))
    _validate((filename, media, None), settings, errors, changed=True)
    if errors:
        return validation_errors(db, caller.user["id"], language, errors, fmt)
    if length > MAX_UPLOAD:
        return WriteResponse(413)
    return None


def _preflight(path, root, snapshot, *params):
    with snapshot(None) as (db, caller):
        error = _check_upload(db, caller, *params)
        if not error:
            FileChanges(path, root).check(db)
        return caller.user["id"], error


def _store(path, root, snapshot, uid, data, filename, media, fmt, language):
    with FileChanges(path, root) as storage, snapshot(WriteOperation.UPLOAD) as (db, caller):
        if caller.user["id"] != uid:
            raise ProjectUnavailable
        error = _check_upload(db, caller, len(data), filename, media, fmt, language)
        if error:
            return error
        aid, digest = stage_file(db, storage, uid, data, filename, media)
        return WriteResponse(201, document("upload", {"id": aid, "token": f"{aid}.{digest}"}, fmt))


def stage_file(db, storage, uid, data, filename, media):
    digest = hashlib.sha256(data).hexdigest()
    now = datetime.now(UTC)
    directory, name = storage.store(db, filename, data, digest, now)
    aid = db.execute("""
        INSERT INTO attachments(author_id,filename,disk_filename,disk_directory,filesize,content_type,
                                digest,downloads,created_on)
        VALUES(?,?,?,?,?,?,?,0,?)
    """, (uid, filename, name, directory, len(data), media, digest, now.strftime("%Y-%m-%d %H:%M:%S"))).lastrowid
    return aid, digest


async def upload(path, root, route, credential, query, headers, length, language, receive):
    def snapshot(operation):
        return authenticated_snapshot(path, credential, operation=operation, record_usage=operation is not None)

    return await receive_and_store(path, root, snapshot, route["format"], query, headers, length, language, receive)


async def receive_and_store(path, root, snapshot, fmt, query, headers, length, language, receive):
    """Authorize before receiving bytes and again inside the storage transaction."""
    types = [v.partition(b";")[0].strip().lower() for k, v in headers if k == b"content-type"]
    if types != [b"application/octet-stream"]:
        return WriteResponse(406)
    params = query_parameters(query, {"filename", "content_type"})
    raw = params.get("filename", "")
    filename = _name(raw if raw.strip() else secrets.token_hex(16))
    media = params.get("content_type", "")
    if not media.strip():
        media = attachment_type(filename)
    elif len(media) > 255:
        media = None
    fields = filename, media, fmt, language
    uid, error = await asyncio.to_thread(_preflight, path, root, snapshot, length, *fields)
    if error:
        return error
    data = await receive_upload(receive, length)
    if not isinstance(data, bytearray):
        return data
    return await asyncio.to_thread(_store, path, root, snapshot, uid, data, *fields)


async def receive_upload(receive, length):
    data = bytearray()
    try:
        async with asyncio.timeout(60):
            for _ in range(65536):
                event = await receive()
                if event["type"] == "http.disconnect":
                    return None
                chunk = event.get("body", b"")
                if event["type"] != "http.request" or len(data) + len(chunk) > length:
                    return WriteResponse(400)
                data.extend(chunk)
                if not event.get("more_body"):
                    break
            else:
                return WriteResponse(400)
    except TimeoutError:
        return WriteResponse(408)
    if len(data) != length:
        return WriteResponse(400)
    return data


def authorize_change(db, row, caller, deleting):
    kind = row["container_type"]
    if row["container_id"] is None:
        if kind is not None or row["author_id"] != caller.user["id"]:
            raise ProjectUnavailable
        if not any(global_permission(db, caller, grant) for grant in UPLOAD_GRANTS):
            raise ProjectUnavailable
        return
    owner = _id(row["container_id"])
    if kind == "Issue":
        pid, module = _visible_issue(db, owner, caller), "issue_tracking"
    elif kind in CONTAINERS:
        pid, module = _container_project(db, kind, owner), CONTAINERS[kind][1]
    else:
        raise ProjectUnavailable
    project = project_row(db, str(pid), caller)
    require_visible(db, project, caller, None)
    if project["status"] != 1 or not db.execute(
        "SELECT 1 FROM enabled_modules WHERE project_id=? AND name=?", (pid, module),
    ).fetchone():
        raise ProjectUnavailable
    if caller.admin:
        return
    roles = project_roles(db, [pid], caller)[pid]
    if kind == "Issue":
        tracker, author = db.execute("SELECT tracker_id,author_id FROM issues WHERE id=?", (owner,)).fetchone()
        for permission in ("edit_issues", "edit_own_issues"):
            if permission == "edit_own_issues" and author != caller.user["id"]:
                continue
            for role in roles:
                if caller.permits_scope(permission) and permission in permissions_for([role]):
                    allowed = tracker_ids(role["settings"], permission)
                    if allowed is None or tracker in allowed:
                        return
        raise ProjectUnavailable
    grants = permissions_for(roles)
    permission = {
        "News": "manage_news", "Document": "delete_documents" if deleting else "edit_documents",
        "Project": "manage_files", "Version": "manage_files", "Message": "edit_messages",
        "WikiPage": "delete_wiki_pages_attachments" if deleting else "edit_wiki_pages",
    }[kind]
    if not caller.permits_scope(permission) or permission not in grants:
        raise ProjectUnavailable
    if kind == "WikiPage" and deleting:
        protected = db.execute("SELECT protected FROM wiki_pages WHERE id=?", (owner,)).fetchone()[0]
        if protected and not ("protect_wiki_pages" in grants and caller.permits_scope("protect_wiki_pages")):
            raise ProjectUnavailable


def remove_attachment(db, storage, row, caller, settings):
    """Remove an authorized attachment and record the same callbacks for both transports."""
    aid = row["id"]
    storage.remove(db, [aid])
    if row["container_type"] == "Issue":
        # Direct removal saves the journal without saving or touching the issue.
        iid = row["container_id"]
        pid, assigned = db.execute("SELECT project_id,assigned_to_id FROM issues WHERE id=?", (iid,)).fetchone()
        stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
        jid = journal_update(db, caller, stamp, iid, assigned, [("attachment", str(aid), row["filename"], None)])
        if settings.get("webhooks_enabled") == "1":
            enqueue_issue(db, {"id": pid}, iid, journal=jid, event="issue.updated")


def metadata_values(row, attrs, settings):
    name = _name(attrs["filename"]) if "filename" in attrs else row["filename"]
    values = name, attrs.get("content_type", row["content_type"]), attrs.get("description", row["description"])
    errors = []
    _validate(values, settings, errors, changed=name != row["filename"])
    return values, errors


def update_metadata(db, aid, values):
    db.execute("UPDATE attachments SET filename=?,content_type=?,description=? WHERE id=?", (*values, aid))


def change_attachment(path, route, method, credential, query, headers, body, language, *, files):
    deleting = method == "DELETE"
    if query or deleting and body:
        raise InvalidProjectQuery
    aid = identifier(route["id"])
    operation = WriteOperation.DELETE_ATTACHMENT if deleting else WriteOperation.UPDATE_ATTACHMENT
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=operation) as (db, caller)):
        row = db.execute("SELECT * FROM attachments WHERE id=?", (aid,)).fetchone()
        if not row:
            raise ProjectNotFound
        authorize_change(db, row, caller, deleting)
        storage.check(db)
        settings = _settings(db)
        if deleting:
            remove_attachment(db, storage, row, caller, settings)
            return WriteResponse(204)
        attrs = decode_record("attachment", headers, body)
        values, errors = metadata_values(row, attrs, settings)
        if errors:
            return validation_errors(db, caller.user["id"], language, errors, route["format"])
        update_metadata(db, aid, values)
        return WriteResponse(204)
