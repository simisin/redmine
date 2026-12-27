# SPDX-License-Identifier: GPL-2.0-or-later
"""Read documents and project file metadata from Redmine SQLite data."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from python_catalog import MAX_ROWS, MAX_VALUES, document
from python_core_auth import Caller
from python_core_attachments import add_attachments, attachment_metadata, author_resolver
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, add_custom_fields, pagination, project_row, query_parameters,
    resource_snapshot, timestamp,
)
from python_core_resources import authorize_resource
from python_document_detail_xml_route import _bounded_text
from python_documents_route import MAX_DESCRIPTION_BYTES
from python_tracker_xml_route import _text
from python_trackers_route import _id

DOCUMENT_PATH = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/(?P<index>documents|files)"
    r"|/documents/(?P<id>[0-9]{1,19}))\.(?P<format>json|xml)"
)
FILE_SORTS = {"filename": "a.filename", "created_on": "a.created_on", "size": "a.filesize", "downloads": "a.downloads"}
DOCUMENTS = """
    SELECT d.id, d.title, d.description, d.created_on, c.id AS category_id, c.name AS category_name,
           (SELECT a.created_on FROM attachments a WHERE a.container_type='Document' AND a.container_id=d.id
            ORDER BY a.created_on DESC, a.id DESC LIMIT 1) AS last_attachment
    FROM documents d LEFT JOIN enumerations c ON c.id=d.category_id AND c.type='DocumentCategory'
    WHERE d.project_id=?
"""


def _file_order(value: str) -> str:
    terms = value.split(",")
    if len(terms) > 3:
        raise InvalidProjectQuery
    order = []
    for term in terms:
        field, separator, direction = term.partition(":")
        if field not in FILE_SORTS or (separator and direction not in ("asc", "desc")):
            raise InvalidProjectQuery
        order.append(FILE_SORTS[field] + (" DESC" if direction == "desc" else " ASC"))
    return ", ".join(order)


def _file_rows(db, project_id, order):
    if getattr(db, "engine", None) in ("mysql", "postgresql"):
        # Preserve the two ordered eager loads used by Rails. A single mixed
        # join changes the server order of attachments with equal sort keys.
        fields = """a.id,a.filename,a.filesize,a.content_type,a.description,
                    a.author_id,a.created_on,a.digest,a.downloads"""
        owned = db.execute(f"""
            SELECT {fields}, NULL AS version_id FROM projects p LEFT JOIN attachments a
            ON a.container_type='Project' AND a.container_id=p.id
            WHERE p.id=? ORDER BY {order} LIMIT ?
        """, (project_id, MAX_ROWS + 1)).fetchall()
        versions = db.execute(f"""
            SELECT {fields}, v.id AS version_id, v.name AS version_name, v.effective_date
            FROM versions v LEFT JOIN attachments a ON a.container_type='Version' AND a.container_id=v.id
            WHERE v.project_id=? ORDER BY {order} LIMIT ?
        """, (project_id, MAX_VALUES + 1)).fetchall()
        if len(versions) > MAX_VALUES:
            raise ValueError("Too many version file rows")
        versions.sort(key=lambda r: (r["effective_date"] is None, r["effective_date"] or "",
                                     r["version_name"], r["version_id"]), reverse=True)
        return [row for row in owned + versions if row["id"] is not None]
    return db.execute(f"""
        SELECT a.id, a.filename, a.filesize, a.content_type, a.description, a.author_id,
               a.created_on, a.digest, a.downloads, v.id AS version_id, v.name AS version_name
        FROM attachments a LEFT JOIN versions v ON a.container_type='Version' AND v.id=a.container_id
        WHERE (a.container_type='Project' AND a.container_id=?)
           OR (a.container_type='Version' AND a.container_id IN (SELECT id FROM versions WHERE project_id=?))
        ORDER BY v.id IS NOT NULL, v.effective_date IS NULL DESC, v.effective_date DESC,
                 v.name DESC, v.id DESC, {order}, a.id LIMIT ?
    """, (project_id, project_id, MAX_ROWS + 1)).fetchall()


def _files(db: sqlite3.Connection, project_id: int, order: str,
           origin: str, thumbnails: str, language: bytes, caller: Caller | None) -> list[dict]:
    # FilesController lists the project first, then its own versions in reverse
    # Version#<=> order. The requested sort applies within each container.
    rows = _file_rows(db, project_id, order)
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many project files")
    resolve = author_resolver(db, language, caller)
    authors = resolve({_id(r["author_id"]) for r in rows if r["author_id"] is not None})
    files = []
    for row in rows:
        item = attachment_metadata(row, authors, origin, thumbnails)
        if row["version_id"] is not None:
            item["version"] = {"id": _id(row["version_id"]), "name": _text(row["version_name"], required=True)}
        if type(row["downloads"]) is not int or row["downloads"] < 0:
            raise ValueError("Invalid download count")
        item["digest"] = _text(row["digest"])
        item["downloads"] = row["downloads"]
        files.append(item)
    return files


def _document(row: sqlite3.Row, project: dict) -> dict:
    item = {"id": _id(row["id"]), "project": project}
    if row["category_id"] is not None:
        item["category"] = {"id": _id(row["category_id"]), "name": _text(row["category_name"], required=True)}
    item["title"] = _text(row["title"], required=True)
    item["description"] = _bounded_text(row["description"], MAX_DESCRIPTION_BYTES)
    item["created_on"] = timestamp(row["created_on"])
    item["updated_on"] = timestamp(row["last_attachment"] or row["created_on"])
    return item


def document_detail(db, project, identifier, fmt, attachments, origin, thumbnails, language, caller):
    row = db.execute(DOCUMENTS + " AND d.id=?", (project["id"], identifier)).fetchone()
    if row is None:
        raise ProjectNotFound
    items = {identifier: _document(row, project)}
    add_custom_fields(db, "Document", items, {identifier: []})
    if attachments:
        add_attachments(db, "Document", items, origin, thumbnails, author_resolver(db, language, caller))
    return document("document", items[identifier], fmt)


def read_documents(path: Path, route: re.Match[str], query: bytes, nometa: bool,
                   origin: str, thumbnails: str, language: bytes,
                   credential: tuple[bytes, bytes] | None = None) -> bytes:
    detail = route["id"]
    files = route["index"] == "files"
    allowed = {"sort"} if files else {"include"} if detail else {"limit", "page", "offset", "nometa"}
    params = query_parameters(query, allowed)
    if files:
        order = _file_order(params.get("sort", "filename"))
    elif not detail:
        offset, limit = pagination(params)
    includes = {v.strip() for v in params.get("include", "").split(",") if v.strip()}
    if includes - {"attachments"}:
        raise InvalidProjectQuery
    metadata = {}
    with resource_snapshot(path, credential) as (db, caller):
        key = route["key"]
        if detail:
            if int(detail) > 2**63 - 1:
                raise ProjectNotFound
            owner = db.execute("SELECT project_id FROM documents WHERE id=?", (int(detail),)).fetchone()
            if owner is None:
                raise ProjectNotFound
            key = str(_id(owner["project_id"]))
        project = authorize_resource(db, project_row(db, key, caller), "files" if files else "documents", caller)
        pid = project["id"]
        if files:
            return document("files", _files(db, pid, order, origin, thumbnails, language, caller), route["format"])
        if detail:
            return document_detail(db, project, int(detail), route["format"], includes, origin, thumbnails,
                                   language, caller)
        if not (nometa or params.get("nometa", "").strip()):
            count = db.execute("SELECT count(*) FROM documents WHERE project_id=?", (pid,)).fetchone()[0]
            metadata = {"total_count": count, "offset": offset, "limit": limit}
        rows = db.execute(DOCUMENTS + " ORDER BY d.created_on DESC, d.id DESC LIMIT ? OFFSET ?",
                          (pid, limit, offset)).fetchall()
        items = {row["id"]: _document(row, project) for row in rows}
        # Document serialization checks CustomFieldValue#visible? even for administrators.
        add_custom_fields(db, "Document", items, {identifier: [] for identifier in items})
        return document("documents", list(items.values()), route["format"], **metadata)
