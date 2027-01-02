# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared Redmine attachment metadata for the standalone SQLite readers."""

from __future__ import annotations

import mimetypes
import re
import sqlite3
from collections.abc import Callable
from functools import partial
from pathlib import Path
from urllib.parse import quote

from python_catalog import MAX_ROWS
from python_core_auth import Caller
from python_core_locale import anonymous_name, caller_language, language_settings
from python_core_projects import assignees, timestamp
from python_tracker_xml_route import _text
from python_trackers_route import _id

ResolveNames = Callable[[set[int]], dict[int, dict]]
IMAGE_TYPES = {"avif", "bmp", "gif", "jpg", "jpe", "jpeg", "png", "webp"}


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


def attachment_type(filename: str) -> str | None:
    suffix = Path(filename).suffix.lower()
    return TYPES.get(suffix[1:]) or mimetypes.types_map.get(suffix)


def encoded_filename(filename: str) -> str:
    return quote(filename, safe="!$&'()*+,;=:@")


def extension_allowed(filename, settings):
    def extensions(value):
        return {item.strip().lower().lstrip(".") for item in (value or "").split(",")} - {""}

    stem, _, ext = filename.rpartition(".")
    ext = ext.lower() if stem.strip(".") else ""
    allowed = settings.get("attachment_extensions_allowed")
    denied = settings.get("attachment_extensions_denied")
    return ext not in extensions(denied) and (not (allowed or "").strip() or ext in extensions(allowed))


def sanitize_filename(filename):
    filename = re.split(r"[/\\]", filename)[-1]
    return re.sub(r"""[?%*:|"'<>\n\r\x00]+""", "_", filename)


def author_resolver(db: sqlite3.Connection, language: bytes, caller: Caller | None) -> ResolveNames:
    settings = caller_language(db, caller.user["id"] if caller else None, language_settings(db))
    return partial(assignees, db, anonymous=anonymous_name(settings, language))


def thumbnail_kind(filename, mode):
    extension = filename.rpartition(".")[2].lower() if "." in filename else ""
    if mode != "none" and extension in IMAGE_TYPES:
        return "image"
    if mode == "images_and_pdf" and extension in ("pdf", "ai"):
        return "pdf"
    return None


def attachment_metadata(row: sqlite3.Row, authors: dict, origin: str, thumbnails: str | None) -> dict:
    identifier = _id(row["id"])
    filename = _text(row["filename"], required=True)
    if filename in (".", "..") or "/" in filename or "\\" in filename:
        raise ValueError("Invalid attachment name")
    if type(row["filesize"]) is not int or row["filesize"] < 0:
        raise ValueError("Invalid attachment size")
    encoded = encoded_filename(filename)
    attachment = {
        "id": identifier, "filename": filename, "filesize": row["filesize"],
        "content_type": _text(row["content_type"]), "description": _text(row["description"]),
        "content_url": f"{origin}/attachments/download/{identifier}/{encoded}",
    }
    if thumbnails is None and thumbnail_kind(filename, "images_and_pdf"):
        # The protected peer owns the runtime ImageMagick and Ghostscript checks.
        raise ValueError("Native thumbnail capability required")
    if thumbnails is not None and thumbnail_kind(filename, thumbnails):
        attachment["thumbnail_url"] = f"{origin}/attachments/thumbnail/{identifier}"
    if row["author_id"] in authors:
        attachment["author"] = authors[row["author_id"]]
    attachment["created_on"] = timestamp(row["created_on"])
    return attachment


def add_attachments(db: sqlite3.Connection, container: str, items: dict, origin: str,
                    thumbnails: str | None, resolve: ResolveNames) -> None:
    marks = ",".join("?" for _ in items)
    rows = db.execute(f"""
        SELECT id, container_id, filename, filesize, content_type, description, author_id, created_on
        FROM attachments WHERE container_type=? AND container_id IN ({marks})
        ORDER BY created_on, id LIMIT ?
    """, (container, *items, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many attachments")
    authors = resolve({_id(r["author_id"]) for r in rows if r["author_id"] is not None})
    for item in items.values():
        item["attachments"] = []
    for row in rows:
        items[row["container_id"]]["attachments"].append(attachment_metadata(row, authors, origin, thumbnails))
