# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one bounded Rails-approved Issue relation detail XML response."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_news_detail_xml_route import NewsDetailXmlUnavailable, _element
from python_project_news_index_xml_route import (
    ProjectNewsIndexXmlUnavailable, _secure_fingerprint,
)

MAX_ID = 2**63 - 1
MAX_BODY_BYTES = 4096
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.issue.relation.detail.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
RELATION_TYPES = frozenset({
    "relates", "duplicates", "duplicated", "blocks", "blocked",
    "precedes", "follows", "copied_to", "copied_from",
})


class IssueRelationDetailXmlUnavailable(ValueError):
    """The request must use the ordinary Rails Issue relation route."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise IssueRelationDetailXmlUnavailable("Identifier is invalid")
    return value


def _digest(values: list[object]) -> str:
    encoded = bytearray(APPROVAL_PREFIX)
    encoded.extend(len(values).to_bytes(2, "big"))
    for value in values:
        if value is None:
            kind, raw = b"N", b""
        elif type(value) is int and -MAX_ID <= value <= MAX_ID:
            kind, raw = b"I", str(value).encode("ascii")
        elif type(value) is str:
            kind, raw = b"S", value.encode("utf-8")
        else:
            raise IssueRelationDetailXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def issue_relation_detail_xml(
    database_path: Path, *, relation_id: int, project_id: int,
    admin_id: int, expected_digest: str,
) -> bytes:
    """Verify a Rails certificate in one query-only snapshot and emit XML."""
    try:
        for value in (relation_id, project_id, admin_id):
            _id(value)
        if type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None:
            raise IssueRelationDetailXmlUnavailable("Approval digest is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise IssueRelationDetailXmlUnavailable("UTC is required")

        deadline = time.monotonic() + READ_SECONDS
        before = _secure_fingerprint(database_path, deadline)
        if not all(Path(f"{database_path}{suffix}").is_file() for suffix in ("-wal", "-shm")):
            raise IssueRelationDetailXmlUnavailable("SQLite sidecar is missing")
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True,
            timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise IssueRelationDetailXmlUnavailable("SQLite WAL is required")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            rest = db.execute(
                "SELECT value FROM settings WHERE name = 'rest_api_enabled' LIMIT 2"
            ).fetchall()
            if len(rest) != 1 or rest[0]["value"] != "1":
                raise IssueRelationDetailXmlUnavailable("REST API setting changed")
            admin = db.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ? LIMIT 2",
                (admin_id,),
            ).fetchall()
            if len(admin) != 1 or tuple(admin[0]) != (admin_id, "User", 1, 1):
                raise IssueRelationDetailXmlUnavailable("Administrator changed")
            projects = db.execute(
                "SELECT id, status, is_public, parent_id FROM projects "
                "WHERE id = ? LIMIT 2", (project_id,),
            ).fetchall()
            if len(projects) != 1 or tuple(projects[0]) != (project_id, 1, 1, None):
                raise IssueRelationDetailXmlUnavailable("Project changed")
            modules = db.execute(
                "SELECT id, name FROM enabled_modules WHERE project_id = ? "
                "AND name = 'issue_tracking' LIMIT 2", (project_id,),
            ).fetchall()
            if len(modules) != 1 or modules[0]["name"] != "issue_tracking":
                raise IssueRelationDetailXmlUnavailable("Issue module changed")
            module_id = _id(modules[0]["id"])
            relations = db.execute(
                "SELECT id, issue_from_id, issue_to_id, relation_type, delay "
                "FROM issue_relations WHERE id = ? LIMIT 2", (relation_id,),
            ).fetchall()
            if len(relations) != 1:
                raise IssueRelationDetailXmlUnavailable("Relation changed")
            relation = relations[0]
            if _id(relation["id"]) != relation_id:
                raise IssueRelationDetailXmlUnavailable("Relation changed")
            from_id, to_id = (_id(relation["issue_from_id"]),
                              _id(relation["issue_to_id"]))
            relation_type, delay = relation["relation_type"], relation["delay"]
            if relation_type not in RELATION_TYPES or (
                delay is not None and (type(delay) is not int or abs(delay) > MAX_ID)
            ):
                raise IssueRelationDetailXmlUnavailable("Relation data changed")
            issue_rows = []
            for issue_id in (from_id, to_id):
                issues = db.execute(
                    "SELECT id, project_id, is_private FROM issues "
                    "WHERE id = ? LIMIT 2", (issue_id,),
                ).fetchall()
                if len(issues) != 1 or tuple(issues[0]) != (issue_id, project_id, 0):
                    raise IssueRelationDetailXmlUnavailable("Issue changed")
                issue_rows.append(issues[0])
            values: list[object] = [
                "redmine.issue.relation.detail.xml.approval.v1", relation_id,
                from_id, to_id, project_id, admin_id, rest[0]["value"],
                admin[0]["type"], admin[0]["status"], admin[0]["admin"],
                projects[0]["status"], projects[0]["is_public"],
                projects[0]["parent_id"], module_id, modules[0]["name"],
                issue_rows[0]["project_id"], issue_rows[0]["is_private"],
                issue_rows[1]["project_id"], issue_rows[1]["is_private"],
                relation_type, delay,
            ]
            if _digest(values) != expected_digest:
                raise IssueRelationDetailXmlUnavailable("Relation approval changed")
            body = "".join((
                '<?xml version="1.0" encoding="UTF-8"?>', "<relation>",
                _element("id", str(relation_id)),
                _element("issue_id", str(from_id)),
                _element("issue_to_id", str(to_id)),
                _element("relation_type", relation_type),
                _element("delay", None if delay is None else str(delay)),
                "</relation>",
            )).encode("utf-8")
            if len(body) > MAX_BODY_BYTES or time.monotonic() > deadline:
                raise IssueRelationDetailXmlUnavailable("Relation XML exceeds limit")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise IssueRelationDetailXmlUnavailable("Database changed during read")
        if _secure_fingerprint(database_path, deadline) != before:
            raise IssueRelationDetailXmlUnavailable("Database identity changed")
        return body
    except IssueRelationDetailXmlUnavailable:
        raise
    except (
        NewsDetailXmlUnavailable, ProjectNewsIndexXmlUnavailable, OSError,
        sqlite3.Error, UnicodeError, OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise IssueRelationDetailXmlUnavailable("Relation XML is unavailable") from exc
