# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare one bounded attachment metadata projection with Rails JSON bytes."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_files_index_shadow import (
    DIGEST,
    FILENAME,
    FilesIndexShadowUnavailable,
    _author,
    _certified_digest,
    _certified_policy,
    _nonnegative_int,
    _origin,
    _positive_id,
    _text,
)
from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp

MAX_BODY_BYTES = 16 * 1024
READ_SECONDS = 0.5


class AttachmentMetadataShadowUnavailable(ValueError):
    """The narrow Python projection cannot reproduce the Rails response."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise AttachmentMetadataShadowUnavailable("Oracle JSON contains duplicate keys")
        result[key] = value
    return result


def _oracle_id(body: bytes) -> int:
    if type(body) is not bytes or not 0 < len(body) <= MAX_BODY_BYTES:
        raise AttachmentMetadataShadowUnavailable("Oracle JSON size is unsupported")
    value = json.loads(body, object_pairs_hook=_unique_object)
    if type(value) is not dict or set(value) != {"attachment"}:
        raise AttachmentMetadataShadowUnavailable("Oracle JSON envelope is unsupported")
    attachment = value["attachment"]
    if type(attachment) is not dict or set(attachment) != {
        "id", "filename", "filesize", "content_type", "description",
        "content_url", "author", "created_on",
    }:
        raise AttachmentMetadataShadowUnavailable("Oracle attachment shape is unsupported")
    return _positive_id(attachment["id"])


def _render(value: dict[str, object]) -> bytes:
    rendered = json.dumps(
        {"attachment": value}, ensure_ascii=False, allow_nan=False,
        separators=(",", ":"),
    )
    for character, escape in (
        ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
        ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
    ):
        rendered = rendered.replace(character, escape)
    body = rendered.encode("utf-8")
    if len(body) > MAX_BODY_BYTES:
        raise AttachmentMetadataShadowUnavailable("Python attachment JSON exceeds the limit")
    return body


def _attachment(db: sqlite3.Connection, attachment_id: int, origin: str) -> dict[str, object]:
    rows = db.execute(
        "SELECT id, substr(filename, 1, 129) AS filename, filesize, "
        "substr(content_type, 1, 65) AS content_type, "
        "substr(description, 1, 4097) AS description, author_id, "
        "substr(created_on, 1, 41) AS created_on, "
        "typeof(filename) AS filename_type, length(CAST(filename AS BLOB)) AS filename_bytes, "
        "typeof(filesize) AS filesize_type, "
        "typeof(content_type) AS content_type_type, "
        "length(CAST(content_type AS BLOB)) AS content_type_bytes, "
        "typeof(description) AS description_type, "
        "length(CAST(description AS BLOB)) AS description_bytes, "
        "typeof(author_id) AS author_id_type, "
        "typeof(created_on) AS created_on_type, "
        "length(CAST(created_on AS BLOB)) AS created_on_bytes "
        "FROM attachments WHERE id = ? LIMIT 2",
        (attachment_id,),
    ).fetchall()
    if len(rows) != 1 or rows[0]["id"] != attachment_id:
        raise AttachmentMetadataShadowUnavailable("Attachment selection changed")
    row = rows[0]
    filename = _text(row, "filename", 128, required=True)
    if not FILENAME.fullmatch(filename):
        raise AttachmentMetadataShadowUnavailable("Attachment filename is unsupported")
    if row["filesize_type"] != "integer" or row["author_id_type"] != "integer":
        raise AttachmentMetadataShadowUnavailable("Attachment numeric shape is unsupported")
    filesize = _nonnegative_int(row["filesize"])
    content_type = _text(row, "content_type", 64, required=True)
    if content_type not in {"application/zip", "application/octet-stream"}:
        raise AttachmentMetadataShadowUnavailable("Attachment content type is unsupported")
    description = _text(row, "description", 4096)
    author = _author(db, _positive_id(row["author_id"]))
    created_on = _text(row, "created_on", 40, required=True)
    timestamp = _timestamp(created_on)
    if timestamp is None:
        raise AttachmentMetadataShadowUnavailable("Attachment timestamp is unsupported")
    return {
        "id": attachment_id,
        "filename": filename,
        "filesize": filesize,
        "content_type": content_type,
        "description": description,
        "content_url": f"{origin}/attachments/download/{attachment_id}/{filename}",
        "author": author,
        "created_on": timestamp,
    }


def attachment_metadata_shadow_json(
    database_path: Path, attachment_id: int, trusted_origin: str,
    oracle_body: bytes, *, user_format: str,
) -> bytes:
    """Require exact Rails parity; this function does not authorize or serve traffic."""
    try:
        attachment_id = _positive_id(attachment_id)
        if _oracle_id(oracle_body) != attachment_id:
            raise AttachmentMetadataShadowUnavailable("Oracle attachment ID differs")
        if user_format != "firstname_lastname":
            raise AttachmentMetadataShadowUnavailable("User name format is unsupported")
        origin = _origin(trusted_origin)
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise AttachmentMetadataShadowUnavailable("Attachment shadow requires UTC")
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise AttachmentMetadataShadowUnavailable("SQLite journal mode is unsupported")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            attachment = _attachment(db, attachment_id, origin)
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise AttachmentMetadataShadowUnavailable("Attachment database changed during read")
        if _sqlite_file(database_path) != identity:
            raise AttachmentMetadataShadowUnavailable("Attachment database changed during read")
        candidate = _render(attachment)
        if candidate != oracle_body:
            raise AttachmentMetadataShadowUnavailable("Python attachment differs from Rails")
        return candidate
    except AttachmentMetadataShadowUnavailable:
        raise
    except (
        FilesIndexShadowUnavailable, ProjectRouteUnavailable, OSError, sqlite3.Error,
        UnicodeError, OverflowError, RuntimeError, json.JSONDecodeError, TypeError,
        ValueError, RecursionError, AttributeError,
    ) as exc:
        raise AttachmentMetadataShadowUnavailable("Attachment shadow is unavailable") from exc


def attachment_metadata_certified_json(
    database_path: Path, attachment_id: int, trusted_origin: str,
    approval: dict[str, str],
) -> bytes:
    """Verify a private Rails approval against one read-only SQLite snapshot."""
    prefix = "X-Redmine-Python-Attachment-Metadata-"
    expected = {
        prefix + field for field in (
            "Preflight", "Attachment-ID", "Project-ID", "Anonymous-ID",
            "Role-ID", "Origin", "Digest",
        )
    }
    if type(approval) is not dict or set(approval) != expected:
        raise AttachmentMetadataShadowUnavailable("Rails approval fields are unsupported")
    fields = {
        key.removeprefix(prefix): value for key, value in approval.items()
    }
    if set(fields) != {
        "Preflight", "Attachment-ID", "Project-ID", "Anonymous-ID",
        "Role-ID", "Origin", "Digest",
    } or fields["Preflight"] != "approved":
        raise AttachmentMetadataShadowUnavailable("Rails approval shape is unsupported")
    try:
        attachment_id = _positive_id(attachment_id)
        principals = []
        for name in ("Attachment-ID", "Project-ID", "Anonymous-ID", "Role-ID"):
            value = fields[name]
            if not re.fullmatch(r"[1-9][0-9]{0,18}", value):
                raise AttachmentMetadataShadowUnavailable("Rails approval ID is invalid")
            parsed = _positive_id(int(value))
            if str(parsed) != value:
                raise AttachmentMetadataShadowUnavailable("Rails approval ID is not canonical")
            principals.append(parsed)
        approved_id, project_id, anonymous_id, role_id = principals
        if approved_id != attachment_id:
            raise AttachmentMetadataShadowUnavailable("Rails approval attachment differs")
        origin = _origin(trusted_origin)
        if fields["Origin"] != origin or not re.fullmatch(r"[0-9a-f]{64}", fields["Digest"]):
            raise AttachmentMetadataShadowUnavailable("Rails approval origin or digest is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise AttachmentMetadataShadowUnavailable("Attachment certification requires UTC")
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise AttachmentMetadataShadowUnavailable("SQLite journal mode is unsupported")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            policy = _certified_policy(db, project_id, anonymous_id, role_id)
            attachment = _attachment(db, attachment_id, origin)
            rows = db.execute(
                "SELECT container_type, container_id, digest, downloads, "
                "typeof(container_type) AS container_type_type, "
                "length(CAST(container_type AS BLOB)) AS container_type_bytes, "
                "typeof(container_id) AS container_id_type, "
                "typeof(digest) AS digest_type, length(CAST(digest AS BLOB)) AS digest_bytes, "
                "typeof(downloads) AS downloads_type FROM attachments WHERE id = ? LIMIT 2",
                (attachment_id,),
            ).fetchall()
            if len(rows) != 1:
                raise AttachmentMetadataShadowUnavailable("Attachment selection changed")
            row = rows[0]
            if (
                row["container_type_type"] != "text" or row["container_type_bytes"] != 7
                or row["container_type"] != "Project"
                or row["container_id_type"] != "integer"
                or row["container_id"] != project_id
                or row["digest_type"] != "text"
                or row["downloads_type"] != "integer"
            ):
                raise AttachmentMetadataShadowUnavailable("Attachment container changed")
            digest = _text(row, "digest", 64, required=True)
            if not DIGEST.fullmatch(digest):
                raise AttachmentMetadataShadowUnavailable("Attachment digest is unsupported")
            downloads = _nonnegative_int(row["downloads"])
            author = attachment["author"]
            values = [
                "attachment-metadata-v1", *policy, origin, attachment_id,
                "Project", project_id, attachment["filename"], attachment["filesize"],
                attachment["content_type"], attachment["description"],
                attachment["content_url"], author["id"], author["name"],
                attachment["created_on"], digest, downloads,
            ]
            if _certified_digest(values) != fields["Digest"]:
                raise AttachmentMetadataShadowUnavailable("Approved attachment changed")
            body = _render(attachment)
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise AttachmentMetadataShadowUnavailable("Attachment database changed during read")
        if _sqlite_file(database_path) != identity:
            raise AttachmentMetadataShadowUnavailable("Attachment database changed during read")
        return body
    except AttachmentMetadataShadowUnavailable:
        raise
    except (
        FilesIndexShadowUnavailable, ProjectRouteUnavailable, OSError, sqlite3.Error,
        UnicodeError, OverflowError, RuntimeError, TypeError, ValueError,
        RecursionError, AttributeError,
    ) as exc:
        raise AttachmentMetadataShadowUnavailable("Attachment certification is unavailable") from exc
