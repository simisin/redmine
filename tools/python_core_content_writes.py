# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated news, document and project file changes on plugin-free SQLite copies."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from python_catalog import WriteOperation, _identity
from python_core_attachments import extension_allowed, sanitize_filename
from python_core_auth import authenticated_snapshot
from python_core_content_mail import enqueue as enqueue_notice, enqueue_comment
from python_core_custom_fields import _list_values
from python_core_documents import document_detail
from python_core_file_mail import enqueue as enqueue_files
from python_core_project_tree import permitted
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, permissions_for, project_roles, project_row,
    query_parameters, require_visible,
)
from python_core_storage import FileChanges
from python_core_time_policy import local_day
from python_core_webhooks import enqueue_news
from python_core_write_fields import decode_files, decode_record, delete_fields, prepare_fields, save_fields
from python_core_writes import MAX_BODY, FieldError, WriteResponse, identifier, validation_errors
from python_documents_route import MAX_DESCRIPTION_BYTES as DOCUMENT_LIMIT
from python_news_detail_xml_route import _text
from python_news_route import MAX_DESCRIPTION_BYTES as NEWS_LIMIT
from python_trackers_route import _id

DOCUMENT_ATTACHMENT_PATH = re.compile(r"/documents/(?P<id>[0-9]{1,19})/add_attachment")
NEWS_COMMENT_PATH = re.compile(r"/news/(?P<id>[0-9]{1,19})/comments(?:/(?P<comment_id>[0-9]{1,19}))?")
OPERATIONS = {
    "news": {
        "create": (WriteOperation.CREATE_NEWS, "manage_news"),
        "update": (WriteOperation.UPDATE_NEWS, "manage_news"),
        "delete": (WriteOperation.DELETE_NEWS, "manage_news"),
    },
    "documents": {
        "create": (WriteOperation.CREATE_DOCUMENT, "add_documents"),
        "update": (WriteOperation.UPDATE_DOCUMENT, "edit_documents"),
        "delete": (WriteOperation.DELETE_DOCUMENT, "delete_documents"),
    },
}


def _authorize(db, caller, key, module, permission, *alternatives):
    project = project_row(db, key, caller)
    pid = project["id"]
    require_visible(db, project, caller, None)
    if project["status"] != 1 or not db.execute(
        "SELECT 1 FROM enabled_modules WHERE project_id=? AND name=?", (pid, module),
    ).fetchone():
        raise ProjectUnavailable
    if permission == "manage_news":
        if not permitted(db, caller, pid, permission):
            raise ProjectUnavailable
        return project, []
    roles = project_roles(db, [pid], caller)[pid]
    granted = permissions_for(roles)
    if not caller.admin and not any(p in granted and caller.permits_scope(p) for p in (permission, *alternatives)):
        raise ProjectUnavailable
    return project, roles


def _text_field(value):
    try:
        return _text(value, MAX_BODY)
    except ValueError as exc:
        raise InvalidProjectQuery from exc


def _category(db, value, errors):
    if value is None or value == "":
        row = None
    else:
        row = db.execute("SELECT id FROM enumerations WHERE type='DocumentCategory' AND id=?",
                         (identifier(value),)).fetchone()
    if not row:
        errors.append(FieldError("category", "blank"))
        return None
    return row[0]


def _attributes(db, news, attrs, record, errors):
    title = _text_field(attrs.get("title", record["title"] if record else None))
    if record and "description" not in attrs:
        description = _text(record["description"], NEWS_LIMIT if news else DOCUMENT_LIMIT)
    else:
        description = _text_field(attrs.get("description"))
    if not (title or "").strip():
        errors.append(FieldError("title", "blank"))
    if news:
        extra = _text_field(attrs.get("summary", record["summary"] if record else ""))
        if not (description or "").strip():
            errors.append(FieldError("description", "blank"))
    else:
        if "category_id" in attrs:
            category = attrs["category_id"]
        elif record:
            category = record["category_id"]
        else:
            default = db.execute("""
                SELECT id FROM enumerations WHERE type='DocumentCategory' AND is_default=1 ORDER BY position,id LIMIT 1
            """).fetchone()
            category = default[0] if default else None
        extra = _category(db, category, errors)
    limit = 60 if news else 255
    if title and len(title) > limit:
        errors.append(FieldError("title", "too_long", limit))
    if news and extra and len(extra) > 255:
        errors.append(FieldError("summary", "too_long", 255))
    return title, description, extra


def _upload(db, uid, item, settings):
    if not isinstance(item, dict) or item.keys() - {"token", "filename", "content_type", "description"}:
        raise InvalidProjectQuery
    token = _text_field(item.get("token"))
    if not token or len(token.encode()) > 128:
        raise InvalidProjectQuery
    filename = _text_field(item.get("filename"))
    media = _text_field(item.get("content_type"))
    description = (_text_field(item.get("description")) or "").strip()
    match = re.fullmatch(r"([1-9][0-9]{0,18})\.([0-9a-f]{1,64})", token)
    if not match:
        return None
    row = db.execute("""
        SELECT id,filename,content_type,filesize FROM attachments
        WHERE id=? AND digest=? AND author_id=? AND container_type IS NULL AND container_id IS NULL
    """, (identifier(match[1]), match[2], uid)).fetchone()
    if not row:
        return None
    size = row["filesize"]
    if type(size) is not int or size < 0:
        raise ValueError("Invalid staged file size")
    if size > int(settings.get("attachment_max_size") or "5120") * 1024:
        return None
    if filename and filename.strip():
        filename = sanitize_filename(filename)
    else:
        filename = _text(row["filename"], MAX_BODY, required=True)
    if filename != row["filename"] and not extension_allowed(filename, settings):
        return None
    if not media or not media.strip():
        media = _text(row["content_type"], MAX_BODY)
    if (not filename.strip() or filename in (".", "..") or "/" in filename or "\\" in filename
            or len(filename) > 255 or len(description) > 255
            or media and (len(media) > 255 or "\n" in media or "\r" in media)):
        return None
    return row["id"], filename, media, description


def _uploads(db, uid, raw, settings, errors, *, file_request=False):
    if isinstance(raw, dict):
        if not all(re.fullmatch("[0-9]{1,19}", key) for key in raw):
            raise InvalidProjectQuery
        raw = [raw[key] for key in sorted(raw, key=int)]
    if not isinstance(raw, list):
        raise InvalidProjectQuery
    files = {}
    for item in raw:
        # FilesController ignores blank file controls before checking for any saved files.
        if file_request and isinstance(item, dict) and item.get("token") in (None, ""):
            continue
        result = _upload(db, uid, item, settings)
        if result:
            files[result[0]] = result[1:]
    if len(files) != len(raw):
        errors.append(FieldError("base", "warning_attachments_not_saved",
                                 substitutions=(("count", str(len(raw) - len(files))),)))
    return files


def _bind(db, uid, model, rid, uploads):
    for aid, metadata in uploads.items():
        changed = db.execute("""
            UPDATE attachments SET container_type=?,container_id=?,filename=?,content_type=?,description=?
            WHERE id=? AND author_id=? AND container_type IS NULL AND container_id IS NULL
        """, (model, rid, *metadata, aid, uid))
        if changed.rowcount != 1:
            raise ValueError("Staged attachment changed")


def _content_settings(db):
    return dict(db.execute("""
        SELECT name,value FROM settings WHERE name IN
            ('notified_events','webhooks_enabled','attachment_max_size',
             'attachment_extensions_allowed','attachment_extensions_denied')
    """))


def _delete(db, news, model, rid, storage):
    storage.remove_container(db, model, rid)
    if news:
        db.execute("DELETE FROM watchers WHERE watchable_type='News' AND watchable_id=?", (rid,))
        db.execute("DELETE FROM reactions WHERE reactable_type='News' AND reactable_id=?", (rid,))
        # News uses dependent: :delete_all for comments, so Comment callbacks do not run.
        db.execute("DELETE FROM comments WHERE commented_type='News' AND commented_id=?", (rid,))
        db.execute("DELETE FROM news WHERE id=?", (rid,))
    else:
        delete_fields(db, "Document", rid, storage)
        if db.execute("DELETE FROM documents WHERE id=?", (rid,)).rowcount != 1:
            raise ValueError("Incomplete owner deletion")


def _save(db, news, rid, pid, uid, values, now):
    if rid is not None:
        if news:
            db.execute("UPDATE news SET title=?,description=?,summary=? WHERE id=?", (*values, rid))
        else:
            db.execute("UPDATE documents SET title=?,description=?,category_id=? WHERE id=?", (*values, rid))
        return rid
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    if news:
        rid = db.execute("""
            INSERT INTO news(title,description,summary,project_id,created_on,author_id) VALUES(?,?,?,?,?,?)
        """, (*values, pid, stamp, uid)).lastrowid
        db.execute("INSERT INTO watchers(watchable_type,watchable_id,user_id) VALUES('News',?,?)", (rid, uid))
        return rid
    return db.execute("""
        INSERT INTO documents(title,description,category_id,project_id,created_on) VALUES(?,?,?,?,?)
    """, (*values, pid, stamp)).lastrowid


def create_files(path, route, method, credential, query, headers, body, language, *, files):
    params = query_parameters(query, {"version_id"})
    with authenticated_snapshot(path, credential, operation=WriteOperation.CREATE_FILES) as (db, caller):
        project, _ = _authorize(db, caller, route["key"], "files", "manage_files")
        pid, uid = project["id"], caller.user["id"]
        version, raw = decode_files(headers, body, params)
        if version and not db.execute("SELECT 1 FROM versions WHERE id=? AND project_id=?", (version, pid)).fetchone():
            raise InvalidProjectQuery
        settings = _content_settings(db)
        errors = []
        uploads = _uploads(db, uid, raw, settings, errors, file_request=True)
        # FilesController falls through to a missing API template when no file was saved.
        if not uploads:
            raise ProjectNotFound
        if errors:
            raise InvalidProjectQuery
        FileChanges(path, files).inventory(db, uploads)
        bind_files(db, project, version, uid, uploads, settings)
        return WriteResponse(204)


def bind_files(db, project, version, uid, uploads, settings):
    pid = project["id"]
    _bind(db, uid, "Version" if version else "Project", version or pid, uploads)
    if "file_added" in _list_values(settings.get("notified_events")):
        enqueue_files(db, project, version, uid, uploads)


def add_document_attachments(path, route, method, credential, query, headers, body, language, *, files, host):
    if query:
        raise InvalidProjectQuery
    rid = identifier(route["id"])
    with authenticated_snapshot(path, credential, operation=WriteOperation.ADD_DOCUMENT_ATTACHMENTS) as (db, caller):
        doc = db.execute("SELECT project_id FROM documents WHERE id=?", (rid,)).fetchone()
        if not doc:
            raise ProjectNotFound
        project, _ = _authorize(db, caller, str(_id(doc[0])), "documents", "add_documents", "edit_documents")
        _, raw = decode_files(headers, body, {}, attachments_only=True)
        attach_documents(db, caller, project, rid, raw, FileChanges(path, files))
        return WriteResponse(302, location=b"https://" + host + f"/documents/{rid}".encode())


def attach_documents(db, caller, project, rid, raw, storage):
    settings = _content_settings(db)
    errors = []
    uid = caller.user["id"]
    uploads = _uploads(db, uid, raw, settings, errors)
    if errors or not uploads:
        raise InvalidProjectQuery
    storage.inventory(db, uploads)
    _bind(db, uid, "Document", rid, uploads)
    if "document_added" in _list_values(settings.get("notified_events")):
        enqueue_notice(db, project, uid, "attachments", rid, uploads)


def change_news_comment(path, route, method, credential, query, headers, body, language, *, host):
    deleting = method == "DELETE"
    if query or deleting and body:
        raise InvalidProjectQuery
    rid = identifier(route["id"])
    operation = WriteOperation.DELETE_NEWS_COMMENT if deleting else WriteOperation.CREATE_NEWS_COMMENT
    permission = "manage_news" if deleting else "comment_news"
    redirect = WriteResponse(302, location=b"https://" + host + f"/news/{rid}".encode())
    with authenticated_snapshot(path, credential, operation=operation) as (db, caller):
        news = db.execute("SELECT project_id,created_on FROM news WHERE id=?", (rid,)).fetchone()
        if not news:
            raise ProjectNotFound
        project, _ = _authorize(db, caller, str(_id(news["project_id"])), "news", permission)
        cid = identifier(route["comment_id"]) if deleting else None
        content = None if deleting else decode_record("comment", headers, body).get("comments")
        save_comment(db, caller, project, rid, news["created_on"], cid, content)
    return redirect


def save_comment(db, caller, project, rid, created_on, cid, content, *, notify=True):
    if cid is not None:
        deleted = db.execute("DELETE FROM comments WHERE id=? AND commented_type='News' AND commented_id=?",
                             (cid, rid))
        if not deleted.rowcount:
            raise ProjectNotFound
        db.execute("DELETE FROM reactions WHERE reactable_type='Comment' AND reactable_id=?", (cid,))
        db.execute("UPDATE news SET comments_count=comments_count-1 WHERE id=?", (rid,))
    else:
        content = _text_field(content)
        if not (content or "").strip():
            return
        uid = caller.user["id"]
        stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
        cid = db.execute("""
            INSERT INTO comments(commented_type,commented_id,author_id,content,created_on,updated_on)
            VALUES('News',?,?,?,?,?)
        """, (rid, uid, content, stamp, stamp)).lastrowid
        # Counter changes bypass News update callbacks in Rails.
        db.execute("UPDATE news SET comments_count=comments_count+1 WHERE id=?", (rid,))
        if notify and "news_comment_added" in _list_values(_content_settings(db).get("notified_events")):
            # Queue the stored precision, which can differ from the application clock.
            saved = db.execute("SELECT created_on FROM comments WHERE id=?", (cid,)).fetchone()
            enqueue_comment(db, project, uid, rid, created_on, cid, saved[0])


def change_content(path: Path, route: re.Match, method: str, credential: tuple[bytes, bytes],
                   query: bytes, headers: list, body: bytes, language: bytes, *,
                   news: bool, host: bytes, thumbnails: str, files: Path | None = None) -> WriteResponse:
    module, model = ("news", "News") if news else ("documents", "Document")
    action = "create" if method == "POST" else "delete" if method == "DELETE" else "update"
    operation, permission = OPERATIONS[module][action]
    allowed = {"project_id"} if news and not route["key"] else {"include"} if not news else set()
    params = query_parameters(query, allowed if action == "create" else set())
    if params.get("include", "attachments") != "attachments" or action == "delete" and body:
        raise InvalidProjectQuery
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=operation) as (db, caller)):
        rid = record = None
        key = route["key"] or params.get("project_id")
        if action != "create":
            rid = identifier(route["id"])
            record = db.execute(f"SELECT * FROM {module} WHERE id=?", (rid,)).fetchone()
            if not record:
                raise ProjectNotFound
            key = str(_id(record["project_id"]))
        if not key or not re.fullmatch("[a-zA-Z0-9_-]{1,100}", key):
            raise InvalidProjectQuery
        project, roles = _authorize(db, caller, key, module, permission)
        attrs = {} if action == "delete" else decode_record(model.lower(), headers, body)
        rid, error = save_content(db, caller, project, roles, news, action, record, attrs, storage, language, route["format"])
        if error:
            return error
        if not news and action == "create":
            origin = "https://" + host.decode("ascii")
            result = document_detail(db, _identity(project), rid, route["format"], "include" in params,
                                     origin, thumbnails, language, caller)
            return WriteResponse(201, result, f"{origin}/documents/{rid}".encode())
        return WriteResponse(204)


def save_content(db, caller, project, roles, news, action, record, attrs, storage, language, fmt):
    module, model = ("news", "News") if news else ("documents", "Document")
    rid = record["id"] if record else None
    uid = caller.uid
    pid = project["id"]
    settings = _content_settings(db)
    hooks = news and settings.get("webhooks_enabled") == "1"
    now = datetime.now(UTC)
    if action == "delete":
        if hooks:
            enqueue_news(db, project, rid, "deleted", now)
        _delete(db, news, model, rid, storage)
        return rid, None
    errors = []
    uploads = _uploads(db, uid, attrs.get("uploads", []), settings, errors)
    values = _attributes(db, news, attrs, record, errors)
    if not news:
        fields = prepare_fields(db, model, pid, rid, attrs, roles, caller.admin, local_day(db, uid, now), errors)
    if errors:
        return rid, validation_errors(db, uid, language, errors, fmt)
    notify = action == "create" and model.lower() + "_added" in _list_values(settings.get("notified_events"))
    if notify and uploads:
        storage.inventory(db, uploads)
    rid = _save(db, news, rid, pid, uid, values, now)
    if not news:
        save_fields(db, model, rid, fields)
    _bind(db, uid, model, rid, uploads)
    if notify:
        enqueue_notice(db, project, uid, module, rid)
    if hooks:
        enqueue_news(db, project, rid, "created" if action == "create" else "updated", now)
    return rid, None
