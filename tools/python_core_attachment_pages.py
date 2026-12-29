# SPDX-License-Identifier: GPL-2.0-or-later
"""Session-scoped editing and downloads for a single Redmine attachment container."""

import io
import re
import unicodedata
import zipfile
from html import escape
from pathlib import PurePosixPath
from urllib.parse import parse_qsl

from python_catalog import MAX_ROWS, WriteOperation
from python_core_attachment_detail import authorize_attachment
from python_core_attachment_writes import (
    _settings, authorize_change, metadata_values, remove_attachment, update_metadata,
)
from python_core_downloads import CSP, Download, _browser_file, _disposition, _private_headers, text_preview
from python_core_field_forms import revision
from python_core_issue_bulk_form import STYLE, page
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_storage import FileChanges, MAX_UPLOAD
from python_core_wiki_render import _path, _start
from python_core_workflow_forms import confirm, project_form
from python_core_writes import (
    WriteResponse, check_form_request, form_action, identifier, unique_fields, validation_messages,
)
from python_tracker_xml_route import _text
from python_trackers_route import _id

KINDS = {"issues": "Issue", "projects": "Project", "versions": "Version", "wiki_pages": "WikiPage",
         "news": "News", "documents": "Document", "messages": "Message"}
CONTAINER = r"/attachments/(?P<collection>" + "|".join(KINDS) + r")/(?P<owner>[1-9][0-9]{0,18})"
ARCHIVE_PATH = re.compile(CONTAINER + "/download")
ATTACHMENT_FORM = re.compile(CONTAINER + r"(?P<edit>/edit)?|/attachments/(?P<id>[1-9][0-9]{0,18})")
COLUMNS = """id,container_type,container_id,author_id,created_on,filename,description,
             content_type,filesize,digest,disk_directory,disk_filename"""
CSS = STYLE + """
nav{display:flex;gap:1rem;flex-wrap:wrap;margin-block:1rem}
fieldset,details{overflow-wrap:anywhere;margin:1rem 0;min-width:0}
fieldset{border:1px solid #c6d6e5}input[type=text]{width:100%;box-sizing:border-box}
summary{cursor:pointer;color:#923329}small{display:block;margin:.5rem 0}
"""


def _visible(db, caller, session, row):
    if row["container_type"] not in KINDS.values() or row["container_id"] is None or not _browser_file(db, row, session):
        raise ProjectUnavailable
    authorize_attachment(db, row, caller)


def _files(db, caller, session, route):
    kind = KINDS[route["collection"]]
    owner = identifier(route["owner"])
    rows = db.execute(f"""
        SELECT {COLUMNS} FROM attachments WHERE container_type=? AND container_id=?
        ORDER BY created_on,id LIMIT ?
    """, (kind, owner, MAX_ROWS + 1)).fetchall()
    if not rows:
        raise ProjectNotFound
    if len(rows) > MAX_ROWS or any(row["container_type"] != kind or row["container_id"] != owner for row in rows):
        raise ValueError("Invalid attachment collection")
    # All rows belong to the same parent. File access and change grants are parent-scoped.
    _visible(db, caller, session, rows[0])
    if any(type(row["filesize"]) is not int or row["filesize"] < 0 for row in rows):
        raise ValueError("Invalid attachment size")
    return rows


def _parent(db, row):
    kind, owner = row["container_type"], _id(row["container_id"])
    if kind == "Version":
        pid = db.execute("SELECT project_id FROM versions WHERE id=?", (owner,)).fetchone()[0]
        return f"/projects/{_id(pid)}/files"
    if kind == "Project":
        return f"/projects/{owner}/files"
    if kind == "WikiPage":
        pid, title = db.execute("""
            SELECT w.project_id,p.title FROM wiki_pages p JOIN wikis w ON w.id=p.wiki_id WHERE p.id=?
        """, (owner,)).fetchone()
        return f"/projects/{_id(pid)}/wiki/{_path(title)}"
    if kind == "Message":
        board, topic = db.execute("SELECT board_id,parent_id FROM messages WHERE id=?", (owner,)).fetchone()
        return f"/boards/{_id(board)}/topics/{_id(topic or owner)}#message-{owner}"
    collection = {"News": "news", "Document": "documents", "Issue": "issues"}[kind]
    return f"/{collection}/{owner}"


def _can_change(db, row, caller, session, deleting=False):
    required = ("edit+delete",) if deleting else ("edit", "edit+delete")
    if session.attachment_mode not in required or row["container_type"] not in session.attachment_edits:
        return False
    try:
        authorize_change(db, row, caller, deleting)
    except ProjectUnavailable:
        return False
    return True


def _revision(caller, rows):
    # Counters can change on every download and do not invalidate a metadata edit.
    return revision(None, caller.uid, *(tuple(row) for row in rows))


def _render(db, caller, session, rows, base, editable, values=None, messages=()):
    parent = _parent(db, rows[0])
    parts = [_start("Attachment details", CSS), "<h1>Attachment details</h1>",
             f'<nav><a href="{escape(parent)}">Back to record</a>'
             f'<a download href="{base}/download">Download all as ZIP</a></nav>']
    parts.extend(f'<p role="alert">{escape(message)}</p>' for message in messages)
    if editable:
        parts.append(project_form(base, _revision(caller, rows), session, "patch"))
    for row in rows:
        aid = _id(row["id"])
        label = escape(_text(row["filename"], required=True))
        created = " · " + escape(row["created_on"]) if row["created_on"] else ""
        parts.append(f'<fieldset><legend><a download href="/attachments/download/{aid}">{label}</a></legend>'
                     f'<small>{row["filesize"]:,} B{created}</small>')
        if text_preview(row["filename"]):
            parts.append(f'<a href="/attachments/{aid}">Preview</a>')
        attrs = values[aid] if values else row
        description = escape(attrs["description"] or "")
        if editable:
            prefix = f"attachments[{aid}]"
            parts.append(f'<div class="grid"><label>Filename<input type="text" name="{prefix}[filename]" '
                         f'maxlength="255" required value="{escape(attrs["filename"])}"></label>'
                         f'<label>Description<input type="text" name="{prefix}[description]" '
                         f'maxlength="255" value="{description}"></label></div>')
        elif description:
            parts.append(f'<p>{description}</p>')
        parts.append("</fieldset>")
    if editable:
        parts.append('<button>Save changes</button></form>')
    if _can_change(db, rows[0], caller, session, deleting=True):
        for row in rows:
            label = escape(row["filename"])
            parts.extend([f'<details><summary>Delete {label} (#{row["id"]})</summary>',
                          project_form(f'/attachments/{row["id"]}', _revision(caller, [row]), session, "delete"),
                          confirm(f"Permanently remove {label}"), '<button>Delete attachment</button></form></details>'])
    return page(parts, 422 if messages else 200)


def _submitted(session, action, verb, headers, body):
    check_form_request(headers, session.host)
    try:
        fields = unique_fields(parse_qsl(body.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                                         max_num_fields=2 * MAX_ROWS + 3, errors="strict"))
    except ValueError as exc:
        raise InvalidProjectQuery from exc
    if fields.pop("_method", None) != verb:
        raise InvalidProjectQuery
    token = fields.pop("revision", "")
    session.check_form_token(form_action(action, verb, token), fields.pop("authenticity_token", ""))
    return token, fields


def _save(db, caller, session, rows, base, fields, language):
    settings = _settings(db)
    pending, submitted, invalid = {}, {}, []
    for row in rows:
        aid = row["id"]
        attrs = {}
        for key in ("filename", "description"):
            name = f"attachments[{aid}][{key}]"
            if name not in fields:
                raise InvalidProjectQuery
            attrs[key] = fields.pop(name)
        submitted[aid] = attrs
        if not attrs["description"] and row["description"] is None:
            attrs["description"] = None
        changes = {key: value for key, value in attrs.items() if value != row[key]}
        if not changes:
            continue
        values, errors = metadata_values(row, changes, settings)
        invalid.extend((aid, error) for error in errors)
        pending[aid] = values
    if fields:
        raise InvalidProjectQuery
    if invalid:
        labels = validation_messages(db, caller.uid, language, [error for _, error in invalid])
        messages = [f"#{aid} {label}" for (aid, _), label in zip(invalid, labels, strict=True)]
        return _render(db, caller, session, rows, base, True, submitted, messages)
    for aid, values in pending.items():
        update_metadata(db, aid, values)
    return WriteResponse(302, location=(base + "/edit").encode())


def attachment_page(path, files, route, method, session, query, headers, body, language):
    if query:
        raise InvalidProjectQuery
    deleting = route["id"] is not None
    action = route[0].removesuffix("/edit")
    operation = None
    if method == "POST":
        token, fields = _submitted(session, action, "delete" if deleting else "patch", headers, body)
        operation = WriteOperation.DELETE_ATTACHMENT if deleting else WriteOperation.UPDATE_ATTACHMENT
    with FileChanges(path, files) as storage, session.snapshot(path, operation) as (db, caller):
        if deleting:
            row = db.execute(f"SELECT {COLUMNS} FROM attachments WHERE id=?", (identifier(route["id"]),)).fetchone()
            if row is None:
                raise ProjectNotFound
            _visible(db, caller, session, row)
            if not _can_change(db, row, caller, session, deleting=True):
                raise ProjectUnavailable
            if fields != {"confirm": "1"}:
                raise InvalidProjectQuery
            if token != _revision(caller, [row]):
                return WriteResponse(409)
            parent = _parent(db, row)
            storage.check(db)
            remove_attachment(db, storage, row, caller, _settings(db))
            return WriteResponse(302, location=parent.encode("ascii"))
        rows = _files(db, caller, session, route)
        editable = _can_change(db, rows[0], caller, session)
        storage.check(db)
        if method != "POST":
            return _render(db, caller, session, rows, action, editable)
        if not editable:
            raise ProjectUnavailable
        if token != _revision(caller, rows):
            return WriteResponse(409)
        return _save(db, caller, session, rows, action, fields, language)


def _member_name(name, used):
    if (not name or not name.isprintable() or name.endswith((" ", ".")) or len(name) > 255
            or any(c in name for c in "/\\:")):
        raise ValueError("Invalid archive filename")
    suffix = PurePosixPath(name).suffix
    stem = name.removesuffix(suffix)
    candidate = name
    index = 0
    while (key := unicodedata.normalize("NFC", candidate).casefold()) in used:
        index += 1
        candidate = f"{stem}({index}){suffix}"
    used.add(key)
    return candidate


def prepare_archive(path, files, route, method, session):
    storage = FileChanges(path, files)
    entries, used = [], set()
    with session.snapshot(path) as (db, caller):
        rows = _files(db, caller, session, route)
        settings = db.execute("SELECT value FROM settings WHERE name='bulk_download_max_size' LIMIT 2").fetchall()
        if len(settings) > 1 or settings and not re.fullmatch("[0-9]{1,19}", settings[0][0] or ""):
            raise ValueError("Invalid bulk download size")
        limit = min(int(settings[0][0]) if settings else 102400, 102400) * 1024
        if any(row["filesize"] > MAX_UPLOAD for row in rows) or sum(row["filesize"] for row in rows) > limit:
            return Download(413, [*_private_headers(session), (b"content-length", b"0")], [])
        names = [_member_name(row["filename"], used) for row in rows]
        for row, name in zip(rows, names, strict=True):
            chunks = storage.read_verified(db, row, 0, row["filesize"])
            if chunks is None:
                raise ProjectNotFound
            entries.append((name, chunks))

    # Release the database transaction before compression and the first network write.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, chunks in entries:
            with archive.open(name, "w") as target:
                for chunk in chunks:
                    target.write(chunk)
    data = buffer.getvalue()
    name = f'{KINDS[route["collection"]].lower()}-{route["owner"]}-attachments.zip'
    headers = [*_private_headers(session), (b"content-type", b"application/zip"),
               (b"content-disposition", _disposition(name, "application/zip")),
               (b"x-content-type-options", b"nosniff"), (b"content-security-policy", CSP),
               (b"content-length", str(len(data)).encode())]
    return Download(200, headers, [] if method == "HEAD" else [data])
