# SPDX-License-Identifier: GPL-2.0-or-later
"""Standalone Redmine uploads and attachment metadata mutations."""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

from python_catalog import WriteOperation, document
from python_core_attachment_detail import CONTAINERS, _container_project, _visible_issue
from python_core_attachments import extension_allowed, sanitize_filename
from python_core_auth import authenticated_snapshot
from python_core_journals import IssueJournals
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, global_permission, permissions_for, project_roles,
    project_row, query_parameters, require_visible, tracker_ids,
)
from python_core_storage import FileChanges, MAX_UPLOAD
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
# Preserve the overrides in lib/redmine/mime_type.rb before falling back to common extensions.
TYPES = {
    suffix: media for media, suffixes in {
        "text/plain": "txt tpl properties patch diff ini readme install upgrade sql",
        "text/css": "css", "text/html": "html htm xhtml", "text/jsp": "jsp", "text/x-c": "c cpp cc h hh",
        "text/x-csharp": "cs", "text/x-java": "java", "text/x-html-template": "rhtml", "text/x-perl": "pl pm",
        "text/x-php": "php php3 php4 php5", "text/x-python": "py", "text/x-ruby": "rb rbw ruby rake erb",
        "text/x-csh": "csh", "text/x-sh": "sh", "text/x-textile": "textile", "text/xml": "xml xsd mxml",
        "text/yaml": "yml yaml", "text/csv": "csv", "text/x-po": "po", "image/avif": "avif", "image/gif": "gif",
        "image/jpeg": "jpg jpeg jpe", "image/png": "png", "image/tiff": "tiff tif", "image/webp": "webp",
        "image/x-ms-bmp": "bmp", "application/illustrator": "ai", "application/javascript": "js",
        "application/pdf": "pdf", "video/mp4": "mp4", "video/webm": "webm",
    }.items() for suffix in suffixes.split()
}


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


def _check_upload(db, caller, length, filename, media, fmt, language):
    if not any(global_permission(db, caller, permission) for permission in UPLOAD_GRANTS):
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


def _preflight(path, root, credential, *params):
    with authenticated_snapshot(path, credential, record_usage=False) as (db, caller):
        error = _check_upload(db, caller, *params)
        if not error:
            FileChanges(path, root).check(db)
        return caller.user["id"], error


def _store(path, root, credential, uid, data, filename, media, fmt, language):
    digest = hashlib.sha256(data).hexdigest()
    with (FileChanges(path, root) as storage,
          authenticated_snapshot(path, credential, operation=WriteOperation.UPLOAD) as (db, caller)):
        if caller.user["id"] != uid:
            raise ProjectUnavailable
        error = _check_upload(db, caller, len(data), filename, media, fmt, language)
        if error:
            return error
        now = datetime.now(UTC)
        directory, name = storage.store(db, filename, data, digest, now)
        aid = db.execute("""
            INSERT INTO attachments(author_id,filename,disk_filename,disk_directory,filesize,content_type,
                                    digest,downloads,created_on)
            VALUES(?,?,?,?,?,?,?,0,?)
        """, (uid, filename, name, directory, len(data), media, digest, now.strftime("%Y-%m-%d %H:%M:%S"))).lastrowid
        return WriteResponse(201, document("upload", {"id": aid, "token": f"{aid}.{digest}"}, fmt))


async def upload(path, root, route, credential, query, headers, length, language, receive):
    types = [v.partition(b";")[0].strip().lower() for k, v in headers if k == b"content-type"]
    if types != [b"application/octet-stream"]:
        return WriteResponse(406)
    params = query_parameters(query, {"filename", "content_type"})
    raw = params.get("filename", "")
    filename = _name(raw if raw.strip() else secrets.token_hex(16))
    media = params.get("content_type", "")
    if not media.strip():
        suffix = Path(filename).suffix.lower()
        media = TYPES.get(suffix[1:]) or mimetypes.types_map.get(suffix)
    elif len(media) > 255:
        media = None
    fields = filename, media, route["format"], language
    uid, error = await asyncio.to_thread(_preflight, path, root, credential, length, *fields)
    if error:
        return error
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
    return await asyncio.to_thread(_store, path, root, credential, uid, data, *fields)


def _authorize(db, row, caller, deleting):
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
        _authorize(db, row, caller, deleting)
        storage.check(db)
        settings = _settings(db)
        if deleting:
            if row["container_type"] == "Issue":
                if settings.get("webhooks_enabled") == "1":
                    raise ValueError("Issue webhooks require Rails")
                issue = row["container_id"]
                assigned = db.execute("SELECT assigned_to_id FROM issues WHERE id=?", (issue,)).fetchone()[0]
                stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
                IssueJournals(db, caller, stamp).add(issue, assigned, "attachment", str(aid), row["filename"], None)
            storage.remove(db, [aid])
            return WriteResponse(204)
        attrs = decode_record("attachment", headers, body)
        name = _name(attrs["filename"]) if "filename" in attrs else row["filename"]
        values = name, attrs.get("content_type", row["content_type"]), attrs.get("description", row["description"])
        errors = []
        _validate(values, settings, errors, changed=name != row["filename"])
        if errors:
            return validation_errors(db, caller.user["id"], language, errors, route["format"])
        db.execute("UPDATE attachments SET filename=?,content_type=?,description=? WHERE id=?", (*values, aid))
        return WriteResponse(204)
