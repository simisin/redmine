# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared Redmine attachment metadata for the standalone SQLite readers."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from functools import partial
from urllib.parse import quote

from python_catalog import MAX_ROWS
from python_core_locale import anonymous_name
from python_core_projects import assignees, timestamp
from python_tracker_xml_route import _text
from python_trackers_route import _id

ResolveNames = Callable[[set[int]], dict[int, dict]]
IMAGE_TYPES = {"avif", "bmp", "gif", "jpg", "jpe", "jpeg", "png", "webp"}


def author_resolver(db: sqlite3.Connection, language: bytes) -> ResolveNames:
    policy = db.execute("SELECT name,value FROM settings WHERE name IN "
                        "('default_language','force_default_language_for_anonymous') LIMIT 3").fetchall()
    settings = dict(policy)
    if len(settings) != len(policy):
        raise ValueError("Ambiguous language settings")
    return partial(assignees, db, anonymous=anonymous_name(settings, language))


def attachment_metadata(row: sqlite3.Row, authors: dict, origin: str, thumbnails: str) -> dict:
    identifier = _id(row["id"])
    filename = _text(row["filename"], required=True)
    if filename in (".", "..") or "/" in filename or "\\" in filename:
        raise ValueError("Invalid attachment name")
    if type(row["filesize"]) is not int or row["filesize"] < 0:
        raise ValueError("Invalid attachment size")
    encoded = quote(filename, safe="!$&'()*+,;=:@")
    attachment = {
        "id": identifier, "filename": filename, "filesize": row["filesize"],
        "content_type": _text(row["content_type"]), "description": _text(row["description"]),
        "content_url": f"{origin}/attachments/download/{identifier}/{encoded}",
    }
    extension = filename.rpartition(".")[2].lower() if "." in filename else ""
    if ((thumbnails != "none" and extension in IMAGE_TYPES)
            or (thumbnails == "images_and_pdf" and extension in ("pdf", "ai"))):
        attachment["thumbnail_url"] = f"{origin}/attachments/thumbnail/{identifier}"
    if row["author_id"] in authors:
        attachment["author"] = authors[row["author_id"]]
    attachment["created_on"] = timestamp(row["created_on"])
    return attachment


def add_attachments(db: sqlite3.Connection, container: str, items: dict, origin: str,
                    thumbnails: str, resolve: ResolveNames) -> None:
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
