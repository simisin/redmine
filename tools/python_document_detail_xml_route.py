# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded Rails-approved Document detail XML response."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_news_detail_xml_route import (
    NewsDetailXmlUnavailable, _attribute, _element, _text,
)
from python_project_news_index_xml_route import (
    ProjectNewsIndexXmlUnavailable, _secure_fingerprint,
)
from python_project_route import ProjectRouteUnavailable, _timestamp

MAX_BODY_BYTES = 64 * 1024
MAX_ID = 2**63 - 1
MAX_ATTACHMENTS = 8
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.document.detail.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class DocumentDetailXmlUnavailable(ValueError):
    """The request must use the ordinary Rails Document route."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise DocumentDetailXmlUnavailable("Document identifier is invalid")
    return value


def _bounded_text(value: object, limit: int, *, required: bool = False) -> str | None:
    try:
        return _text(value, limit, required=required)
    except NewsDetailXmlUnavailable as exc:
        raise DocumentDetailXmlUnavailable("Document text is invalid") from exc


def _date(value: object) -> str:
    try:
        result = _timestamp(value)
    except ProjectRouteUnavailable as exc:
        raise DocumentDetailXmlUnavailable("Document time is invalid") from exc
    if result is None:
        raise DocumentDetailXmlUnavailable("Document time is missing")
    return result


def _digest(values: list[object]) -> str:
    encoded = bytearray(APPROVAL_PREFIX)
    encoded.extend(len(values).to_bytes(2, "big"))
    for value in values:
        if value is None:
            kind, raw = b"N", b""
        elif type(value) is int and value >= 0:
            kind, raw = b"I", str(value).encode("ascii")
        elif type(value) is str:
            kind, raw = b"S", value.encode("utf-8")
        else:
            raise DocumentDetailXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def document_detail_xml(
    database_path: Path, *, document_id: int, project_id: int,
    category_id: int, admin_id: int, expected_digest: str,
) -> bytes:
    """Verify one Rails certificate in a query-only snapshot and emit XML."""
    try:
        for value in (document_id, project_id, category_id, admin_id):
            _id(value)
        if type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None:
            raise DocumentDetailXmlUnavailable("Approval digest is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise DocumentDetailXmlUnavailable("UTC is required")

        deadline = time.monotonic() + READ_SECONDS
        before = _secure_fingerprint(database_path, deadline)
        if not all(Path(f"{database_path}{suffix}").is_file() for suffix in ("-wal", "-shm")):
            raise DocumentDetailXmlUnavailable("SQLite sidecar is missing")
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True,
            timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise DocumentDetailXmlUnavailable("SQLite WAL is required")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            rest = db.execute(
                "SELECT value FROM settings WHERE name = 'rest_api_enabled' LIMIT 2"
            ).fetchall()
            if len(rest) != 1 or rest[0]["value"] != "1":
                raise DocumentDetailXmlUnavailable("REST API setting changed")
            admin = db.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ? LIMIT 2",
                (admin_id,),
            ).fetchall()
            if len(admin) != 1 or tuple(admin[0]) != (admin_id, "User", 1, 1):
                raise DocumentDetailXmlUnavailable("Administrator changed")
            projects = db.execute(
                "SELECT id, substr(name, 1, 4097) AS name, status, is_public, parent_id "
                "FROM projects WHERE id = ? LIMIT 2", (project_id,),
            ).fetchall()
            if len(projects) != 1 or (
                projects[0]["id"], projects[0]["status"],
                projects[0]["is_public"], projects[0]["parent_id"],
            ) != (project_id, 1, 1, None):
                raise DocumentDetailXmlUnavailable("Project policy changed")
            project_name = _bounded_text(projects[0]["name"], 4096, required=True)
            modules = db.execute(
                "SELECT id FROM enabled_modules WHERE project_id = ? "
                "AND name = 'documents' LIMIT 2", (project_id,),
            ).fetchall()
            if len(modules) != 1:
                raise DocumentDetailXmlUnavailable("Documents module changed")
            module_id = _id(modules[0]["id"])
            if db.execute(
                "SELECT 1 FROM custom_fields WHERE type = 'DocumentCustomField' LIMIT 1"
            ).fetchone() is not None:
                raise DocumentDetailXmlUnavailable("Document custom fields require Rails")
            documents = db.execute(
                "SELECT id, project_id, category_id, substr(title, 1, 4097) AS title, "
                "substr(description, 1, 16385) AS description, "
                "substr(created_on, 1, 42) AS created_on "
                "FROM documents WHERE id = ? LIMIT 2", (document_id,),
            ).fetchall()
            if len(documents) != 1 or (
                documents[0]["id"], documents[0]["project_id"],
                documents[0]["category_id"],
            ) != (document_id, project_id, category_id):
                raise DocumentDetailXmlUnavailable("Document identity changed")
            if db.execute(
                "SELECT 1 FROM custom_values WHERE customized_type = 'Document' "
                "AND customized_id = ? LIMIT 1", (document_id,),
            ).fetchone() is not None:
                raise DocumentDetailXmlUnavailable("Document custom values require Rails")
            categories = db.execute(
                "SELECT id, type, substr(name, 1, 4097) AS name "
                "FROM enumerations WHERE id = ? LIMIT 2", (category_id,),
            ).fetchall()
            if len(categories) != 1 or categories[0]["type"] != "DocumentCategory":
                raise DocumentDetailXmlUnavailable("Document category changed")
            category_name = _bounded_text(categories[0]["name"], 4096, required=True)
            title = _bounded_text(documents[0]["title"], 4096, required=True)
            description = _bounded_text(documents[0]["description"], 16_384)
            created = _date(documents[0]["created_on"])
            attachments = db.execute(
                "SELECT id, substr(created_on, 1, 42) AS created_on "
                "FROM attachments WHERE container_type = 'Document' AND container_id = ? "
                "ORDER BY created_on ASC, id ASC LIMIT 9", (document_id,),
            ).fetchall()
            if len(attachments) > MAX_ATTACHMENTS:
                raise DocumentDetailXmlUnavailable("Attachment count changed")
            ordered = [(_id(row["id"]), _date(row["created_on"])) for row in attachments]
            updated = ordered[-1][1] if ordered else created
            values: list[object] = [
                "redmine.document.detail.xml.approval.v1", document_id,
                project_id, project_name, module_id, category_id, category_name,
                admin_id, rest[0]["value"], title, description, created, updated,
                len(ordered),
            ]
            for attachment_id, attachment_time in ordered:
                values.extend((attachment_id, attachment_time))
            if _digest(values) != expected_digest:
                raise DocumentDetailXmlUnavailable("Document approval changed")
            body = "".join((
                '<?xml version="1.0" encoding="UTF-8"?>', "<document>",
                _element("id", str(document_id)),
                f'<project id="{project_id}" name="{_attribute(project_name)}"/>',
                f'<category id="{category_id}" name="{_attribute(category_name)}"/>',
                _element("title", title), _element("description", description),
                _element("created_on", created), _element("updated_on", updated),
                "</document>",
            )).encode("utf-8")
            if len(body) > MAX_BODY_BYTES or time.monotonic() > deadline:
                raise DocumentDetailXmlUnavailable("XML body exceeds limit")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise DocumentDetailXmlUnavailable("Database changed during read")
        if _secure_fingerprint(database_path, deadline) != before:
            raise DocumentDetailXmlUnavailable("Database identity changed")
        return body
    except DocumentDetailXmlUnavailable:
        raise
    except (
        NewsDetailXmlUnavailable, ProjectNewsIndexXmlUnavailable,
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise DocumentDetailXmlUnavailable("Document XML is unavailable") from exc
