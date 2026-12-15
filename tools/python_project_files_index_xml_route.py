# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded, Rails-approved project Files XML index."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_files_index_shadow import (
    FilesIndexShadowUnavailable,
    _certified_policy,
    _files,
    _origin,
    _positive_id,
)
from python_news_detail_xml_route import (
    NewsDetailXmlUnavailable, _attribute, _element, _text as _xml_text,
)
from python_project_news_index_xml_route import (
    ProjectNewsIndexXmlUnavailable,
    _secure_fingerprint,
)
from python_project_route import ProjectRouteUnavailable

MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.files.index.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
HOST = re.compile(r"[a-z0-9.-]+(?::[0-9]{1,5})?\Z", re.I | re.ASCII)


class ProjectFilesIndexXmlUnavailable(ValueError):
    """The request must use the ordinary Rails Files route."""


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
            raise ProjectFilesIndexXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def project_files_index_xml_builtins_present(database_path: Path) -> bool:
    """Check persisted anonymous builtins before sending a private Rails marker."""
    try:
        deadline = time.monotonic() + READ_SECONDS
        identity = _secure_fingerprint(database_path, deadline)
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            principals = db.execute(
                "SELECT id, status FROM users WHERE type = 'AnonymousUser' "
                "AND lastname = 'Anonymous' LIMIT 2"
            ).fetchall()
            roles = db.execute(
                "SELECT id FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            valid = (
                len(principals) == len(roles) == 1
                and principals[0][1] == 0
                and 0 < _positive_id(principals[0][0]) <= 2**63 - 1
                and 0 < _positive_id(roles[0][0]) <= 2**63 - 1
            )
        return valid and time.monotonic() <= deadline and (
            _secure_fingerprint(database_path, deadline) == identity
        )
    except (
        FilesIndexShadowUnavailable, ProjectNewsIndexXmlUnavailable,
        OSError, sqlite3.Error, UnicodeError, OverflowError, RuntimeError,
        TypeError, ValueError,
    ):
        return False


def project_files_index_xml(
    database_path: Path, *, project_id: int, anonymous_id: int,
    role_id: int, expected_digest: str, expected_host: str,
) -> bytes:
    """Recheck the complete Rails certificate in one read-only SQLite snapshot."""
    try:
        project_id = _positive_id(project_id)
        anonymous_id = _positive_id(anonymous_id)
        role_id = _positive_id(role_id)
        if type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None:
            raise ProjectFilesIndexXmlUnavailable("Approval digest is invalid")
        if type(expected_host) is not str or HOST.fullmatch(expected_host) is None:
            raise ProjectFilesIndexXmlUnavailable("Public host is invalid")
        origin = _origin(f"https://{expected_host}")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise ProjectFilesIndexXmlUnavailable("UTC is required")

        deadline = time.monotonic() + READ_SECONDS
        identity = _secure_fingerprint(database_path, deadline)
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise ProjectFilesIndexXmlUnavailable("Journal mode is unsupported")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            policy = _certified_policy(db, project_id, anonymous_id, role_id)
            ids, files = _files(db, project_id, origin)
            if len(ids) != len(set(ids)):
                raise ProjectFilesIndexXmlUnavailable("File selection is duplicated")
            values: list[object] = [
                "redmine.files.index.xml.approval.v1", *policy, origin, len(files),
            ]
            parts = ['<?xml version="1.0" encoding="UTF-8"?><files type="array">']
            body_size = len(parts[0].encode("utf-8"))
            for item in files:
                author = item["author"]
                for value, limit, required in (
                    (item["filename"], 128, True),
                    (item["content_type"], 64, True),
                    (item["description"], 4096, False),
                    (item["content_url"], 512, True),
                    (author["name"], 8193, True),
                    (item["created_on"], 32, True),
                    (item["digest"], 64, True),
                ):
                    _xml_text(value, limit, required=required)
                values.extend([
                    item["id"], item["filename"], item["filesize"],
                    item["content_type"], item["description"], item["content_url"],
                    author["id"], author["name"], item["created_on"],
                    item["digest"], item["downloads"],
                ])
                fragments = [
                    "<file>", _element("id", str(item["id"])),
                    _element("filename", item["filename"]),
                    _element("filesize", str(item["filesize"])),
                    _element("content_type", item["content_type"]),
                    _element("description", item["description"]),
                    _element("content_url", item["content_url"]),
                    f'<author id="{author["id"]}" name="{_attribute(author["name"])}"/>',
                    _element("created_on", item["created_on"]),
                    _element("digest", item["digest"]),
                    _element("downloads", str(item["downloads"])), "</file>",
                ]
                parts.extend(fragments)
                body_size += sum(len(part.encode("utf-8")) for part in fragments)
                if body_size > MAX_BODY_BYTES:
                    raise ProjectFilesIndexXmlUnavailable("XML body exceeds limit")
            parts.append("</files>")
            body = "".join(parts).encode("utf-8")
            if (
                len(body) > MAX_BODY_BYTES or time.monotonic() > deadline
                or _digest(values) != expected_digest
            ):
                raise ProjectFilesIndexXmlUnavailable("Files approval changed")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise ProjectFilesIndexXmlUnavailable("Database changed during read")
        if _secure_fingerprint(database_path, deadline) != identity:
            raise ProjectFilesIndexXmlUnavailable("Database identity changed")
        return body
    except ProjectFilesIndexXmlUnavailable:
        raise
    except (
        FilesIndexShadowUnavailable, NewsDetailXmlUnavailable,
        ProjectNewsIndexXmlUnavailable, ProjectRouteUnavailable, OSError,
        sqlite3.Error, UnicodeError, OverflowError, RuntimeError,
        TypeError, ValueError,
    ) as exc:
        raise ProjectFilesIndexXmlUnavailable("Files XML is unavailable") from exc
