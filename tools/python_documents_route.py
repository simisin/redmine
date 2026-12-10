# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded project documents API page after Rails authorization."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp

MAX_DOCUMENTS_JSON_BYTES = 128 * 1024
MAX_DOCUMENTS = 256
PAGE_LIMIT = 25
MAX_ATTACHMENTS_PER_DOCUMENT = 256
MAX_NAME_BYTES = 4096
MAX_DESCRIPTION_BYTES = 16 * 1024
SQLITE_READ_SECONDS = 0.25
MAX_ID = 2**63 - 1


class DocumentsRouteUnavailable(ValueError):
    """Rails must render this documents response."""


def _identifier(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise DocumentsRouteUnavailable("Document identifier is invalid")
    return value


def _text(value: object, limit: int, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value):
        raise DocumentsRouteUnavailable("Document text is invalid")
    if len(value) > limit or len(value.encode("utf-8")) > limit:
        raise DocumentsRouteUnavailable("Document text exceeds the limit")
    return value


def _date(value: object) -> str | None:
    try:
        return _timestamp(value)
    except ProjectRouteUnavailable as exc:
        raise DocumentsRouteUnavailable("Document timestamp is unsupported") from exc


def documents_json(database_path: Path, project_id: int) -> bytes:
    """Build the default JSON page from one guarded read-only SQLite snapshot."""
    _identifier(project_id)
    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)) as database:
            database.execute("PRAGMA query_only = ON")
            database.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            database.row_factory = sqlite3.Row
            if database.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal"
            }:
                raise DocumentsRouteUnavailable("Document database journal mode is unsupported")
            database.execute("BEGIN")
            project = database.execute(
                "SELECT id, substr(name, 1, ?) AS name FROM projects WHERE id = ?",
                (MAX_NAME_BYTES + 1, project_id),
            ).fetchone()
            if project is None or _identifier(project["id"]) != project_id:
                raise DocumentsRouteUnavailable("Project is unavailable")
            project_name = _text(project["name"], MAX_NAME_BYTES, required=True)
            if database.execute(
                "SELECT 1 FROM custom_fields WHERE type = 'DocumentCustomField' LIMIT 1"
            ).fetchone():
                raise DocumentsRouteUnavailable("Document custom fields require Rails")
            count = database.execute(
                "SELECT COUNT(*) FROM documents WHERE project_id = ?", (project_id,)
            ).fetchone()[0]
            if type(count) is not int or not 0 <= count <= MAX_DOCUMENTS:
                raise DocumentsRouteUnavailable("Document count exceeds the limit")
            rows = database.execute(
                "SELECT id, project_id, category_id, "
                "substr(title, 1, ?) AS title, "
                "substr(description, 1, ?) AS description, "
                "substr(created_on, 1, 42) AS created_on "
                "FROM documents WHERE project_id = ? "
                "ORDER BY documents.created_on DESC, documents.id DESC LIMIT ?",
                (MAX_NAME_BYTES + 1, MAX_DESCRIPTION_BYTES + 1, project_id, PAGE_LIMIT),
            ).fetchall()
            if len(rows) != min(count, PAGE_LIMIT):
                raise DocumentsRouteUnavailable("Document page differs from count")
            documents: list[dict[str, object]] = []
            for row in rows:
                document_id = _identifier(row["id"])
                if _identifier(row["project_id"]) != project_id:
                    raise DocumentsRouteUnavailable("Document project differs")
                category_id = _identifier(row["category_id"])
                category = database.execute(
                    "SELECT id, type, substr(name, 1, ?) AS name "
                    "FROM enumerations WHERE id = ?",
                    (MAX_NAME_BYTES + 1, category_id),
                ).fetchone()
                if category is None or category["type"] != "DocumentCategory":
                    raise DocumentsRouteUnavailable("Document category requires Rails")
                if _identifier(category["id"]) != category_id:
                    raise DocumentsRouteUnavailable("Document category differs")
                attachments = database.execute(
                    "SELECT id, substr(created_on, 1, 42) AS created_on "
                    "FROM attachments WHERE container_type = 'Document' AND container_id = ? "
                    "ORDER BY created_on ASC, id ASC LIMIT ?",
                    (document_id, MAX_ATTACHMENTS_PER_DOCUMENT + 1),
                ).fetchall()
                if len(attachments) > MAX_ATTACHMENTS_PER_DOCUMENT:
                    raise DocumentsRouteUnavailable("Document attachments exceed the limit")
                for attachment in attachments:
                    _identifier(attachment["id"])
                created_on = _date(row["created_on"])
                attachment_created_on = (
                    _date(attachments[-1]["created_on"]) if attachments else None
                )
                updated_on = attachment_created_on or created_on
                documents.append(
                    {
                        "id": document_id,
                        "project": {"id": project_id, "name": project_name},
                        "category": {
                            "id": category_id,
                            "name": _text(category["name"], MAX_NAME_BYTES, required=True),
                        },
                        "title": _text(row["title"], MAX_NAME_BYTES, required=True),
                        "description": _text(row["description"], MAX_DESCRIPTION_BYTES),
                        "created_on": created_on,
                        "updated_on": updated_on,
                    }
                )
        if _sqlite_file(database_path) != identity:
            raise DocumentsRouteUnavailable("Document database changed during read")
        serialized = json.dumps(
            {"documents": documents, "total_count": count, "offset": 0, "limit": PAGE_LIMIT},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        for character, escape in (
            ("&", "\\u0026"),
            ("<", "\\u003c"),
            (">", "\\u003e"),
            ("\u2028", "\\u2028"),
            ("\u2029", "\\u2029"),
        ):
            serialized = serialized.replace(character, escape)
        body = serialized.encode("utf-8")
        if len(body) > MAX_DOCUMENTS_JSON_BYTES:
            raise DocumentsRouteUnavailable("Document JSON exceeds the limit")
        return body
    except DocumentsRouteUnavailable:
        raise
    except (
        OSError, sqlite3.Error, ProjectRouteUnavailable, RuntimeError,
        UnicodeError, OverflowError, TypeError, ValueError,
    ) as exc:
        raise DocumentsRouteUnavailable("Document database is unavailable") from exc
