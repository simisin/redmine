# SPDX-License-Identifier: GPL-2.0-or-later
"""Permission-checked downloads from a bound Redmine attachment store."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from html import escape
from urllib.parse import quote

import python_core_file_preview as file_preview
from python_catalog import WriteOperation
from python_core_attachment_detail import authorize_attachment
from python_core_attachments import attachment_type, encoded_filename, thumbnail_kind
from python_core_auth import authenticated_snapshot
from python_core_projects import ProjectNotFound, ProjectUnavailable
from python_core_storage import FileChanges, MAX_UPLOAD
from python_core_thumbnail import render_thumbnail, thumbnail_size
from python_tracker_xml_route import _text

DOWNLOAD_PATH = re.compile(r"/attachments/download/(?P<id>[0-9]{1,19})(?:/(?P<filename>[^/\\]{1,255}))?")
PREVIEW_PATH = re.compile(
    r"/attachments/(?:(?P<thumbnail>thumbnail)/)?(?P<id>[0-9]{1,19})(?(thumbnail)(?:/(?P<size>[0-9]{1,1024}))?)"
)
CSP = b"default-src 'none'; style-src 'unsafe-inline'; sandbox"


def encoded_download_path(route):
    path = "/attachments/download/" + route["id"]
    if route["filename"]:
        path += "/" + encoded_filename(route["filename"])
    return path.encode("ascii")


@dataclass
class Download:
    status: int
    headers: list[tuple[bytes, bytes]]
    chunks: list[bytes]

    async def send(self, send):
        await send({"type": "http.response.start", "status": self.status, "headers": self.headers})
        for chunk in self.chunks:
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b""})


def _disposition(name, media, *, attachment=False):
    kind = "inline" if not attachment and name.lower().endswith(".pdf") and media.lower() == "application/pdf" else "attachment"
    # ActionDispatch supplies both an ASCII fallback and the original UTF-8 filename.
    normalized = unicodedata.normalize("NFKD", name)
    fallback = "".join(c for c in normalized if not unicodedata.combining(c)).encode("ascii", "replace")
    ascii_name = quote(fallback, safe=" !#$+.^_`|~-")
    utf8_name = quote(name, safe="!#$&+.^_`|~-")
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}".encode("ascii")


def _not_modified(headers, tag):
    return any(item.strip() in (b"*", tag, tag[2:]) for k, v in headers if k == b"if-none-match" for item in v.split(b","))


def _interval(method, headers, size, tag):
    if _not_modified(headers, tag):
        return 304, 0, 0
    ranges = [v for k, v in headers if k == b"range"]
    # A weak validator cannot satisfy If-Range, and there is no Last-Modified validator.
    if method != "GET" or len(ranges) != 1 or any(k == b"if-range" for k, _ in headers):
        return 200, 0, size
    match = re.fullmatch(rb"bytes=([0-9]{0,19})-([0-9]{0,19})", ranges[0].strip(), re.I)
    if not match or not any(match.groups()):
        return 200, 0, size
    first, last = match.groups()
    start = int(first) if first else max(0, size - int(last))
    stop = min(int(last) + 1, size) if first and last else size
    if start >= stop:
        return 416, 0, 0
    return 206, start, stop


def _browser_file(db, row, session):
    """Check each browser file mode before applying visibility and author checks."""
    kind, owner = row["container_type"], row["container_id"]
    if owner is None:
        return kind is None and (session.issue_files == "read+write" or session.wiki_mode == "edit+files")
    if kind in ("News", "Document", "Message"):
        return {"News": "news", "Document": "documents", "Message": "messages"}[kind] in session.content_files
    if kind == "WikiPage":
        return session.wiki_mode.endswith("+files")
    if kind in ("Project", "Version"):
        return session.project_files
    if kind == "CustomValue":
        value = db.execute("SELECT customized_type FROM custom_values WHERE id=?", (owner,)).fetchone()
        kind = value[0] if value else None
        if kind == "TimeEntry":
            return session.time_mode == "edit+files"
    return kind == "Issue" and session.issue_files != "off"


def _attachment(db, caller, identifier, filename=None, *, session=None):
    if not 0 < identifier <= 2**63 - 1:
        raise ProjectNotFound
    row = db.execute("""
        SELECT id, container_type, container_id, author_id, filename, disk_directory,
               disk_filename, filesize, digest, content_type
        FROM attachments WHERE id=?
    """, (identifier,)).fetchone()
    # Public browser access never extends to uploads or to other enabled file modes.
    if caller is None and (not row or row["container_type"] != "News" or row["container_id"] is None):
        raise ProjectNotFound
    if row is None or filename and filename != row["filename"]:
        raise ProjectNotFound
    if session is not None and not _browser_file(db, row, session):
        raise ProjectUnavailable
    authorize_attachment(db, row, caller)
    size = row["filesize"]
    if type(size) is not int or not 0 <= size <= MAX_UPLOAD:
        raise ValueError("Unsupported attachment size")
    return row


def _preview_size(db, requested):
    size = int(requested or 0)
    if size:
        return thumbnail_size(size)
    rows = db.execute("SELECT value FROM settings WHERE name='thumbnails_size' LIMIT 2").fetchall()
    if len(rows) > 1:
        raise ValueError("Ambiguous thumbnail size")
    value = _text(rows[0]["value"]) if rows else None
    return thumbnail_size(0, int(value) if value and re.fullmatch(r"[0-9]{1,19}", value) else 100)


def text_preview(filename):
    media = attachment_type(filename) or ""
    return media.startswith("text/") or media in ("application/json", "application/xml", "application/javascript")


def _preview_page(identifier, filename, kind, *, use_thumbnail=False, content=None):
    name = escape(filename)
    download = f"/attachments/download/{identifier}"
    src = download if kind == "image" and not use_thumbnail else f"/attachments/thumbnail/{identifier}/800"
    if content is None:
        content = f'<img src="{src}" alt="{name}">'
    return (f'<!doctype html><html lang="en"><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{name}</title>'
            '<style>body{max-width:70rem;margin:2rem auto;padding:0 1rem;color:#172d42;font:1rem/1.5 system-ui}'
            'h1{font-size:1.25rem;overflow-wrap:anywhere}a{color:#155e9c}'
            'img{display:block;max-width:100%;margin:1rem auto}pre{overflow:auto}'
            'pre span{display:block}.add{background:#dbf6e6}.del{background:#ffebec}</style>'
            f'<main><h1>{name}</h1><a download href="{download}">Download original</a>'
            f'{content}</main></html>').encode()


def _snapshot(path, credential, session, operation=None):
    if session is not None:
        if session.visitor and "news" in session.content_files:
            return session.public_read(path)
        return session.snapshot(path, operation if session.project_files else None)
    return authenticated_snapshot(path, credential, operation=operation)


def _private_headers(session):
    vary = b"Authorization, X-Redmine-API-Key" + (b", Cookie" if session else b"")
    return [(b"cache-control", b"private, no-store"), (b"vary", vary)]


def prepare_preview(path, files, route, method, credential, headers, thumbnails, *, session=None) -> Download:
    identifier = int(route["id"])
    thumbnail = bool(route["thumbnail"])
    content = None
    with _snapshot(path, credential, session) as (db, caller):
        row = _attachment(db, caller, identifier, session=session)
        name = _text(row["filename"], required=True)
        kind = thumbnail_kind(name, thumbnails)
        if "/" in name or "\\" in name or not name.isprintable():
            raise ProjectNotFound
        size = _preview_size(db, route["size"]) if thumbnail else None
        length = row["filesize"] if thumbnail else 0
        if not kind:
            if (thumbnail or not session or session.visitor or session.attachment_mode == "off"
                    or row["container_id"] is None or row["container_type"] in (None, "CustomValue")
                    or not text_preview(name)):
                raise ProjectNotFound
            display = file_preview.policy(db)
            mode = "inline" if name.lower().endswith((".diff", ".patch")) else None
            if row["filesize"] > (file_preview.MAX_BYTES if mode else display.size):
                content = "<p>File exceeds the preview limit.</p>"
            else:
                length = row["filesize"]
        chunks = FileChanges(path, files).read_verified(db, row, 0, length)
        if chunks is None:
            raise ProjectNotFound

    # Release the snapshot before decoding. Previews never count as downloads.
    result = _private_headers(session)
    if thumbnail:
        body = render_thumbnail(b"".join(chunks), size, kind)
        if not body:
            raise ProjectNotFound
        tag = b'W/"' + hashlib.sha256(body).hexdigest().encode() + b'"'
        result.append((b"etag", tag))
        if _not_modified(headers, tag):
            return Download(304, result, [])
        filename = name if name.lower().endswith(".png") else name.rpartition(".")[0] + ".png"
        result.extend([(b"content-type", b"image/png"), (b"content-disposition", _disposition(filename, "image/png"))])
        policy = CSP
    else:
        if not kind and content is None:
            from python_core_repository_views import preview

            content = preview(b"".join(chunks), display, mode)
        body = _preview_page(identifier, name, kind, use_thumbnail=session is not None, content=content)
        result.append((b"content-type", b"text/html; charset=utf-8"))
        policy = CSP + (b" allow-same-origin" if session and kind else b"") + b" allow-downloads; img-src 'self'"
    result.extend([(b"content-security-policy", policy), (b"x-content-type-options", b"nosniff"),
                   (b"content-length", str(len(body)).encode())])
    return Download(200, result, [] if method == "HEAD" else [body])


def prepare_download(path, files, route, method, credential, headers, *, session=None) -> Download:
    with _snapshot(path, credential, session, WriteOperation.DOWNLOAD) as (db, caller):
        identifier = int(route["id"])
        row = _attachment(db, caller, identifier, route["filename"], session=session)
        size = row["filesize"]
        digest = _text(row["digest"], required=True)
        # Rails uses a weak cache validator derived from the stored digest.
        tag = b'W/"' + hashlib.md5(digest.encode(), usedforsecurity=False).hexdigest().encode() + b'"'
        status, start, stop = _interval(method, headers, size, tag)
        chunks = FileChanges(path, files).read_verified(db, row, start, 0 if method == "HEAD" else stop)
        if chunks is None:
            raise ProjectNotFound
        if status == 416:
            return Download(status, [(b"content-range", f"bytes */{size}".encode()), (b"content-length", b"0"),
                                     (b"cache-control", b"no-store")], [])
        result = [(b"etag", tag), *_private_headers(session)]
        if status != 304:
            name = _text(row["filename"], required=True)
            if name in (".", "..") or "/" in name or "\\" in name or not name.isprintable():
                raise ValueError("Unsupported attachment name")
            media = (_text(row["content_type"]) or "").strip()
            if not media or media.lower() == "application/octet-stream":
                media = attachment_type(name) or "application/octet-stream"
            if not media.isascii() or not media.isprintable():
                raise ValueError("Unsupported attachment media type")
            result.extend([
                (b"content-type", media.encode()), (b"content-disposition", _disposition(name, media)),
                (b"content-length", str(stop - start).encode()), (b"accept-ranges", b"bytes"),
                (b"x-content-type-options", b"nosniff"), (b"content-security-policy", CSP),
            ])
            if status == 206:
                result.append((b"content-range", f"bytes {start}-{stop - 1}/{size}".encode()))
        # Rails counts project and version transfers even on HEAD and cache hits.
        if row["container_id"] is not None and row["container_type"] in ("Project", "Version"):
            db.execute("UPDATE attachments SET downloads=coalesce(downloads,0)+1 WHERE id=?", (identifier,))
        return Download(status, result, chunks)
