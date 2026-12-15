# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded, Rails-approved project Documents XML index."""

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
MAX_DOCUMENTS = 25
MAX_ATTACHMENTS = 8
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.documents.index.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
HOST = re.compile(r"[a-z0-9.-]+(?::[0-9]{1,5})?\Z", re.I | re.ASCII)


class ProjectDocumentsIndexXmlUnavailable(ValueError):
    """The request must use the ordinary Rails Documents route."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise ProjectDocumentsIndexXmlUnavailable("Document identifier is invalid")
    return value


def _bounded_text(value: object, limit: int, *, required: bool = False) -> str | None:
    try:
        return _text(value, limit, required=required)
    except NewsDetailXmlUnavailable as exc:
        raise ProjectDocumentsIndexXmlUnavailable("Document text is invalid") from exc


def _date(value: object) -> str:
    try:
        result = _timestamp(value)
    except ProjectRouteUnavailable as exc:
        raise ProjectDocumentsIndexXmlUnavailable("Document time is invalid") from exc
    if result is None:
        raise ProjectDocumentsIndexXmlUnavailable("Document time is missing")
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
            raise ProjectDocumentsIndexXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def project_documents_index_xml_builtins_present(database_path: Path) -> bool:
    """Check persisted anonymous builtins before sending a private marker."""
    try:
        deadline = time.monotonic() + READ_SECONDS
        before = _secure_fingerprint(database_path, deadline)
        if not all(Path(f"{database_path}{suffix}").is_file() for suffix in ("-wal", "-shm")):
            return False
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True,
            timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                return False
            anonymous = db.execute(
                "SELECT id, status FROM users WHERE type = 'AnonymousUser' "
                "AND lastname = 'Anonymous' LIMIT 2"
            ).fetchall()
            roles = db.execute("SELECT id FROM roles WHERE builtin = 2 LIMIT 2").fetchall()
            groups = db.execute(
                "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
            ).fetchall()
            valid = (
                len(anonymous) == len(roles) == len(groups) == 1
                and anonymous[0][1] == 0
                and all(_id(row[0]) for row in (anonymous[0], roles[0], groups[0]))
            )
        return bool(valid and time.monotonic() <= deadline and
                    _secure_fingerprint(database_path, deadline) == before)
    except (
        ProjectDocumentsIndexXmlUnavailable, ProjectNewsIndexXmlUnavailable,
        OSError, sqlite3.Error, UnicodeError, OverflowError, RuntimeError,
        TypeError, ValueError,
    ):
        return False


def _policy(db: sqlite3.Connection, project_id: int, anonymous_id: int,
            role_id: int, group_id: int) -> tuple[str, int, list[object]]:
    project_rows = db.execute(
        "SELECT id, substr(name, 1, 4097) AS name, status, is_public, parent_id, "
        "typeof(status) AS status_type, typeof(is_public) AS public_type "
        "FROM projects WHERE id = ? LIMIT 2", (project_id,),
    ).fetchall()
    if len(project_rows) != 1 or (
        project_rows[0]["id"], project_rows[0]["status"],
        project_rows[0]["is_public"], project_rows[0]["parent_id"],
        project_rows[0]["status_type"], project_rows[0]["public_type"]
    ) != (project_id, 1, 1, None, "integer", "integer"):
        raise ProjectDocumentsIndexXmlUnavailable("Project policy changed")
    project_name = _bounded_text(project_rows[0]["name"], 4096, required=True)
    modules = db.execute(
        "SELECT id FROM enabled_modules WHERE project_id = ? AND name = 'documents' LIMIT 2",
        (project_id,),
    ).fetchall()
    if len(modules) != 1:
        raise ProjectDocumentsIndexXmlUnavailable("Documents module changed")
    module_id = _id(modules[0][0])
    anonymous = db.execute(
        "SELECT id, status, type, lastname FROM users WHERE type = 'AnonymousUser' LIMIT 2"
    ).fetchall()
    roles = db.execute(
        "SELECT id, builtin, substr(permissions, 1, 16385) AS permissions, "
        "substr(settings, 1, 16385) AS settings FROM roles WHERE builtin = 2 LIMIT 2"
    ).fetchall()
    groups = db.execute(
        "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
    ).fetchall()
    if (
        len(anonymous) != 1 or len(roles) != 1 or len(groups) != 1
        or tuple(anonymous[0]) != (anonymous_id, 0, "AnonymousUser", "Anonymous")
        or roles[0]["id"] != role_id or roles[0]["builtin"] != 2
        or groups[0][0] != group_id
    ):
        raise ProjectDocumentsIndexXmlUnavailable("Anonymous policy changed")
    raw_permissions = _bounded_text(roles[0]["permissions"], 16_384, required=True)
    raw_settings = _bounded_text(roles[0]["settings"], 16_384)
    if db.execute(
        "SELECT 1 FROM members WHERE user_id IN (?, ?) LIMIT 1",
        (anonymous_id, group_id),
    ).fetchone() is not None:
        raise ProjectDocumentsIndexXmlUnavailable("Anonymous membership changed")
    settings = []
    for name in ("login_required", "rest_api_enabled"):
        rows = db.execute(
            "SELECT substr(value, 1, 4097) FROM settings WHERE name = ? LIMIT 2",
            (name,),
        ).fetchall()
        if len(rows) > 1:
            raise ProjectDocumentsIndexXmlUnavailable("Setting is ambiguous")
        settings.append(_bounded_text(rows[0][0], 4096) if rows else None)
    if settings[0] not in (None, "0") or settings[1] != "1":
        raise ProjectDocumentsIndexXmlUnavailable("Document API settings changed")
    if db.execute(
        "SELECT 1 FROM custom_fields WHERE type = 'DocumentCustomField' LIMIT 1"
    ).fetchone() is not None:
        raise ProjectDocumentsIndexXmlUnavailable("Document custom fields require Rails")
    return project_name, module_id, [
        "redmine.documents.index.xml.approval.v1", project_id, project_name,
        anonymous_id, role_id, group_id, raw_permissions, raw_settings,
        module_id, *settings,
    ]


def project_documents_index_xml(
    database_path: Path, *, project_id: int, anonymous_id: int,
    role_id: int, group_id: int, expected_count: int,
    expected_ids: tuple[int, ...], expected_digest: str, expected_host: str,
) -> bytes:
    """Verify the Rails certificate in one query-only snapshot and emit XML."""
    try:
        for identifier in (project_id, anonymous_id, role_id, group_id):
            _id(identifier)
        if type(expected_count) is not int or not 0 <= expected_count <= MAX_DOCUMENTS:
            raise ProjectDocumentsIndexXmlUnavailable("Document count is invalid")
        if (type(expected_ids) is not tuple or len(expected_ids) != expected_count
                or len(set(expected_ids)) != len(expected_ids)):
            raise ProjectDocumentsIndexXmlUnavailable("Document IDs are invalid")
        for identifier in expected_ids:
            _id(identifier)
        if type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None:
            raise ProjectDocumentsIndexXmlUnavailable("Approval digest is invalid")
        if type(expected_host) is not str or HOST.fullmatch(expected_host) is None:
            raise ProjectDocumentsIndexXmlUnavailable("Public host is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise ProjectDocumentsIndexXmlUnavailable("UTC is required")

        deadline = time.monotonic() + READ_SECONDS
        before = _secure_fingerprint(database_path, deadline)
        if not all(Path(f"{database_path}{suffix}").is_file() for suffix in ("-wal", "-shm")):
            raise ProjectDocumentsIndexXmlUnavailable("SQLite sidecar is missing")
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True,
            timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise ProjectDocumentsIndexXmlUnavailable("SQLite WAL is required")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            project_name, _module_id, values = _policy(
                db, project_id, anonymous_id, role_id, group_id,
            )
            count = db.execute(
                "SELECT COUNT(*) FROM documents WHERE project_id = ?", (project_id,),
            ).fetchone()[0]
            if type(count) is not int or count != expected_count:
                raise ProjectDocumentsIndexXmlUnavailable("Document count changed")
            rows = db.execute(
                "SELECT id, project_id, category_id, substr(title, 1, 4097) AS title, "
                "substr(description, 1, 16385) AS description, "
                "substr(created_on, 1, 42) AS created_on "
                "FROM documents WHERE project_id = ? "
                "ORDER BY created_on DESC, id DESC LIMIT 26", (project_id,),
            ).fetchall()
            if tuple(row["id"] for row in rows) != expected_ids:
                raise ProjectDocumentsIndexXmlUnavailable("Document selection changed")
            values.extend((count, 0, 25))
            parts = [
                '<?xml version="1.0" encoding="UTF-8"?>',
                f'<documents total_count="{count}" offset="0" limit="25" type="array">',
            ]
            for row in rows:
                document_id = _id(row["id"])
                if row["project_id"] != project_id:
                    raise ProjectDocumentsIndexXmlUnavailable("Document project changed")
                category_id = _id(row["category_id"])
                categories = db.execute(
                    "SELECT id, type, substr(name, 1, 4097) AS name "
                    "FROM enumerations WHERE id = ? LIMIT 2", (category_id,),
                ).fetchall()
                if len(categories) != 1 or categories[0]["type"] != "DocumentCategory":
                    raise ProjectDocumentsIndexXmlUnavailable("Document category changed")
                category_name = _bounded_text(categories[0]["name"], 4096, required=True)
                if db.execute(
                    "SELECT 1 FROM custom_values WHERE customized_type = 'Document' "
                    "AND customized_id = ? LIMIT 1", (document_id,),
                ).fetchone() is not None:
                    raise ProjectDocumentsIndexXmlUnavailable("Document custom values changed")
                title = _bounded_text(row["title"], 4096, required=True)
                description = _bounded_text(row["description"], 16_384)
                created = _date(row["created_on"])
                attachments = db.execute(
                    "SELECT id, substr(created_on, 1, 42) AS created_on "
                    "FROM attachments WHERE container_type = 'Document' AND container_id = ? "
                    "ORDER BY created_on ASC, id ASC LIMIT 9", (document_id,),
                ).fetchall()
                if len(attachments) > MAX_ATTACHMENTS:
                    raise ProjectDocumentsIndexXmlUnavailable("Attachment count changed")
                attachment_times = [(_id(item["id"]), _date(item["created_on"]))
                                    for item in attachments]
                updated = attachment_times[-1][1] if attachment_times else created
                values.extend((document_id, category_id, category_name, title,
                               description, created, updated, len(attachment_times)))
                for attachment_id, attachment_time in attachment_times:
                    values.extend((attachment_id, attachment_time))
                parts.extend((
                    "<document>", _element("id", str(document_id)),
                    f'<project id="{project_id}" name="{_attribute(project_name)}"/>',
                    f'<category id="{category_id}" name="{_attribute(category_name)}"/>',
                    _element("title", title), _element("description", description),
                    _element("created_on", created), _element("updated_on", updated),
                    "</document>",
                ))
                if sum(len(part.encode("utf-8")) for part in parts) > MAX_BODY_BYTES:
                    raise ProjectDocumentsIndexXmlUnavailable("XML body exceeds limit")
            parts.append("</documents>")
            body = "".join(parts).encode("utf-8")
            if (len(body) > MAX_BODY_BYTES or time.monotonic() > deadline
                    or _digest(values) != expected_digest):
                raise ProjectDocumentsIndexXmlUnavailable("Documents approval changed")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise ProjectDocumentsIndexXmlUnavailable("Database changed during read")
        if _secure_fingerprint(database_path, deadline) != before:
            raise ProjectDocumentsIndexXmlUnavailable("Database identity changed")
        return body
    except ProjectDocumentsIndexXmlUnavailable:
        raise
    except (
        NewsDetailXmlUnavailable, ProjectNewsIndexXmlUnavailable,
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise ProjectDocumentsIndexXmlUnavailable("Documents XML is unavailable") from exc
