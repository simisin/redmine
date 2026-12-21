# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated downloads from a bound Redmine attachment store."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import quote

from python_catalog import WriteOperation
from python_core_attachment_detail import authorize_attachment
from python_core_attachments import attachment_type, encoded_filename
from python_core_auth import authenticated_snapshot
from python_core_projects import ProjectNotFound
from python_core_storage import FileChanges, MAX_UPLOAD
from python_tracker_xml_route import _text

DOWNLOAD_PATH = re.compile(r"/attachments/download/(?P<id>[0-9]{1,19})(?:/(?P<filename>[^/\\]{1,255}))?")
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


def _interval(method, headers, size, tag):
    if any(item.strip() in (b"*", tag, tag[2:]) for k, v in headers if k == b"if-none-match" for item in v.split(b",")):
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


def prepare_download(path, files, route, method, credential, headers) -> Download:
    with authenticated_snapshot(path, credential, operation=WriteOperation.DOWNLOAD) as (db, caller):
        identifier = int(route["id"])
        if not 0 < identifier <= 2**63 - 1:
            raise ProjectNotFound
        row = db.execute("""
            SELECT id, container_type, container_id, author_id, filename, disk_directory,
                   disk_filename, filesize, digest, content_type
            FROM attachments WHERE id=?
        """, (identifier,)).fetchone()
        if row is None or route["filename"] and route["filename"] != row["filename"]:
            raise ProjectNotFound
        authorize_attachment(db, row, caller)
        size = row["filesize"]
        if type(size) is not int or not 0 <= size <= MAX_UPLOAD:
            raise ValueError("Unsupported attachment size")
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
        result = [(b"etag", tag), (b"cache-control", b"private, no-store"),
                  (b"vary", b"Authorization, X-Redmine-API-Key")]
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
