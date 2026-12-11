# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded project documents API page after Rails authorization."""

from __future__ import annotations

import hashlib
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


def _detail_digest(values: tuple[str | None, ...]) -> str:
    encoded = bytearray()
    for value in values:
        if value is None:
            encoded.extend(b"-1:")
        elif isinstance(value, str):
            part = value.encode("utf-8")
            encoded.extend(str(len(part)).encode("ascii") + b":" + part)
        else:
            raise DocumentsRouteUnavailable("Document approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def _json_bytes(payload: dict[str, object]) -> bytes:
    serialized = json.dumps(
        payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    for character, escape in (
        ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
        ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
    ):
        serialized = serialized.replace(character, escape)
    body = serialized.encode("utf-8")
    if len(body) > MAX_DOCUMENTS_JSON_BYTES:
        raise DocumentsRouteUnavailable("Document JSON exceeds the limit")
    return body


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
        return _json_bytes({
            "documents": documents, "total_count": count, "offset": 0,
            "limit": PAGE_LIMIT,
        })
    except DocumentsRouteUnavailable:
        raise
    except (
        OSError, sqlite3.Error, ProjectRouteUnavailable, RuntimeError,
        UnicodeError, OverflowError, TypeError, ValueError,
    ) as exc:
        raise DocumentsRouteUnavailable("Document database is unavailable") from exc


def document_detail_json(
    database_path: Path,
    document_id: int,
    *,
    expected_document_id: int,
    expected_project_id: int,
    expected_category_id: int,
    expected_admin_id: int,
    expected_digest: str,
) -> bytes:
    """Render one Rails-approved document from a bounded SQLite snapshot."""
    for value in (
        document_id, expected_document_id, expected_project_id,
        expected_category_id, expected_admin_id,
    ):
        _identifier(value)
    if document_id != expected_document_id:
        raise DocumentsRouteUnavailable("Approved document differs")
    if not isinstance(expected_digest, str) or len(expected_digest) != 64 or any(
        character not in "0123456789abcdef" for character in expected_digest
    ):
        raise DocumentsRouteUnavailable("Approved digest is invalid")

    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)) as database:
            database.execute("PRAGMA query_only = ON")
            database.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            database.row_factory = sqlite3.Row
            if database.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise DocumentsRouteUnavailable("Unsupported journal mode")
            database.execute("BEGIN")
            settings = database.execute(
                "SELECT value FROM settings WHERE name = 'rest_api_enabled' "
                "ORDER BY id DESC LIMIT 2"
            ).fetchall()
            if len(settings) != 1 or settings[0]["value"] != "1":
                raise DocumentsRouteUnavailable("REST API setting changed")
            admin = database.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ?",
                (expected_admin_id,),
            ).fetchone()
            if admin is None or (
                _identifier(admin["id"]) != expected_admin_id
                or admin["type"] != "User" or admin["status"] != 1
                or admin["admin"] != 1
            ):
                raise DocumentsRouteUnavailable("Administrator changed")
            project = database.execute(
                "SELECT id, status, is_public, substr(name, 1, ?) AS name "
                "FROM projects WHERE id = ?",
                (MAX_NAME_BYTES + 1, expected_project_id),
            ).fetchone()
            if project is None or (
                _identifier(project["id"]) != expected_project_id
                or project["status"] != 1 or project["is_public"] != 1
            ):
                raise DocumentsRouteUnavailable("Project changed")
            modules = database.execute(
                "SELECT id FROM enabled_modules WHERE project_id = ? "
                "AND name = 'documents' LIMIT 2", (expected_project_id,)
            ).fetchall()
            if len(modules) != 1 or _identifier(modules[0]["id"]) <= 0:
                raise DocumentsRouteUnavailable("Document module changed")
            if database.execute(
                "SELECT 1 FROM custom_fields WHERE type = 'DocumentCustomField' LIMIT 1"
            ).fetchone():
                raise DocumentsRouteUnavailable("Document custom fields require Rails")
            document = database.execute(
                "SELECT id, project_id, category_id, substr(title, 1, ?) AS title, "
                "substr(description, 1, ?) AS description, "
                "substr(created_on, 1, 42) AS created_on "
                "FROM documents WHERE id = ?",
                (MAX_NAME_BYTES + 1, MAX_DESCRIPTION_BYTES + 1, document_id),
            ).fetchone()
            if document is None or (
                _identifier(document["id"]) != document_id
                or _identifier(document["project_id"]) != expected_project_id
                or _identifier(document["category_id"]) != expected_category_id
            ):
                raise DocumentsRouteUnavailable("Document binding changed")
            category = database.execute(
                "SELECT id, type, substr(name, 1, ?) AS name "
                "FROM enumerations WHERE id = ?",
                (MAX_NAME_BYTES + 1, expected_category_id),
            ).fetchone()
            if category is None or (
                _identifier(category["id"]) != expected_category_id
                or category["type"] != "DocumentCategory"
            ):
                raise DocumentsRouteUnavailable("Document category changed")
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
            created_on = _date(document["created_on"])
            last_created_on = _date(attachments[-1]["created_on"]) if attachments else None
            updated_on = last_created_on or created_on
            project_name = _text(project["name"], MAX_NAME_BYTES, required=True)
            category_name = _text(category["name"], MAX_NAME_BYTES, required=True)
            title = _text(document["title"], MAX_NAME_BYTES, required=True)
            description = _text(document["description"], MAX_DESCRIPTION_BYTES)
            if _detail_digest((
                project_name, category_name, title, description, created_on, updated_on,
            )) != expected_digest:
                raise DocumentsRouteUnavailable("Document approval changed")
            payload = {
                "document": {
                    "id": document_id,
                    "project": {"id": expected_project_id, "name": project_name},
                    "category": {"id": expected_category_id, "name": category_name},
                    "title": title,
                    "description": description,
                    "created_on": created_on,
                    "updated_on": updated_on,
                }
            }
        if _sqlite_file(database_path) != identity:
            raise DocumentsRouteUnavailable("Document database changed during read")
        return _json_bytes(payload)
    except DocumentsRouteUnavailable:
        raise
    except (
        OSError, sqlite3.Error, ProjectRouteUnavailable, RuntimeError,
        UnicodeError, OverflowError, TypeError, ValueError,
    ) as exc:
        raise DocumentsRouteUnavailable("Document database is unavailable") from exc
