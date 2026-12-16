# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a bounded Rails-approved Issue relations XML index."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from python_news_detail_xml_route import NewsDetailXmlUnavailable, _element
from python_project_news_index_xml_route import (
    ProjectNewsIndexXmlUnavailable, _secure_fingerprint,
)

MAX_ID = 2**63 - 1
MAX_RELATIONS = 256
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.issue.relations.index.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
KEY = re.compile(rb"[0-9a-f]{40}\Z", re.ASCII)
RELATION_ORDER = {
    "relates": 1, "duplicates": 2, "duplicated": 3,
    "blocks": 4, "blocked": 5, "precedes": 6,
    "follows": 7, "copied_to": 8, "copied_from": 9,
}


class IssueRelationsIndexXmlUnavailable(ValueError):
    """The request cannot use the bounded XML index renderer."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise IssueRelationsIndexXmlUnavailable("Identifier is invalid")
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
            raise IssueRelationsIndexXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def _utc_timestamp(value: object) -> tuple[str, float]:
    if type(value) is not str or not 19 <= len(value) <= 32:
        raise IssueRelationsIndexXmlUnavailable("Token timestamp is invalid")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc)
    return parsed.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), parsed.timestamp()


def issue_relations_index_xml(
    database_path: Path, *, issue_id: int, project_id: int, admin_id: int,
    token_id: int, api_key: bytes, expected_digest: str,
) -> bytes:
    """Verify one approval in a query-only WAL snapshot and emit native XML bytes."""
    try:
        for value in (issue_id, project_id, admin_id, token_id):
            _id(value)
        if type(api_key) is not bytes or KEY.fullmatch(api_key) is None:
            raise IssueRelationsIndexXmlUnavailable("API key is invalid")
        if type(expected_digest) is not str or DIGEST.fullmatch(expected_digest) is None:
            raise IssueRelationsIndexXmlUnavailable("Approval digest is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise IssueRelationsIndexXmlUnavailable("UTC is required")

        deadline = time.monotonic() + READ_SECONDS
        before = _secure_fingerprint(database_path, deadline)
        if not all(Path(f"{database_path}{suffix}").is_file() for suffix in ("-wal", "-shm")):
            raise IssueRelationsIndexXmlUnavailable("SQLite sidecar is missing")
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private", uri=True,
            timeout=READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise IssueRelationsIndexXmlUnavailable("SQLite WAL is required")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")

            rest = db.execute(
                "SELECT value FROM settings WHERE name = 'rest_api_enabled' LIMIT 2"
            ).fetchall()
            if len(rest) != 1 or rest[0]["value"] != "1":
                raise IssueRelationsIndexXmlUnavailable("REST API setting changed")
            users = db.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ? LIMIT 2",
                (admin_id,),
            ).fetchall()
            if len(users) != 1 or tuple(users[0]) != (admin_id, "User", 1, 1):
                raise IssueRelationsIndexXmlUnavailable("Administrator changed")
            tokens = db.execute(
                "SELECT id, user_id, value, updated_on FROM tokens "
                "WHERE id = ? AND action = 'api' LIMIT 2", (token_id,),
            ).fetchall()
            if len(tokens) != 1 or tokens[0]["user_id"] != admin_id:
                raise IssueRelationsIndexXmlUnavailable("API token changed")
            stored_key = tokens[0]["value"]
            if type(stored_key) is not str or not hmac.compare_digest(
                stored_key.encode("ascii"), api_key,
            ):
                raise IssueRelationsIndexXmlUnavailable("API token changed")
            updated, updated_epoch = _utc_timestamp(tokens[0]["updated_on"])
            age = time.time() - updated_epoch
            if not 0 <= age < 55:
                raise IssueRelationsIndexXmlUnavailable("API token is not warm")

            projects = db.execute(
                "SELECT id, status, is_public, parent_id FROM projects "
                "WHERE id = ? LIMIT 2", (project_id,),
            ).fetchall()
            if len(projects) != 1 or tuple(projects[0]) != (project_id, 1, 1, None):
                raise IssueRelationsIndexXmlUnavailable("Project changed")
            modules = db.execute(
                "SELECT id, name FROM enabled_modules WHERE project_id = ? "
                "AND name = 'issue_tracking' LIMIT 2", (project_id,),
            ).fetchall()
            if len(modules) != 1 or modules[0]["name"] != "issue_tracking":
                raise IssueRelationsIndexXmlUnavailable("Issue module changed")
            module_id = _id(modules[0]["id"])
            issues = db.execute(
                "SELECT id, project_id, is_private FROM issues WHERE id = ? LIMIT 2",
                (issue_id,),
            ).fetchall()
            if len(issues) != 1 or tuple(issues[0]) != (issue_id, project_id, 0):
                raise IssueRelationsIndexXmlUnavailable("Source issue changed")

            rows = db.execute(
                "SELECT id, issue_from_id, issue_to_id, relation_type, delay "
                "FROM issue_relations WHERE issue_from_id = ? OR issue_to_id = ? LIMIT ?",
                (issue_id, issue_id, MAX_RELATIONS + 1),
            ).fetchall()
            if len(rows) > MAX_RELATIONS:
                raise IssueRelationsIndexXmlUnavailable("Relation count exceeds limit")
            relations: list[tuple[int, int, int, str, int | None, tuple[int, int], tuple[int, int]]] = []
            seen: set[int] = set()
            for row in rows:
                relation_id = _id(row["id"])
                from_id, to_id = _id(row["issue_from_id"]), _id(row["issue_to_id"])
                relation_type, delay = row["relation_type"], row["delay"]
                if (relation_id in seen or issue_id not in (from_id, to_id)
                        or from_id == to_id or relation_type not in RELATION_ORDER
                        or (delay is not None and (type(delay) is not int or abs(delay) > MAX_ID))):
                    raise IssueRelationsIndexXmlUnavailable("Relation changed")
                seen.add(relation_id)
                endpoints = []
                for endpoint_id in (from_id, to_id):
                    endpoint = db.execute(
                        "SELECT id, project_id, is_private FROM issues "
                        "WHERE id = ? LIMIT 2", (endpoint_id,),
                    ).fetchall()
                    if len(endpoint) != 1 or tuple(endpoint[0]) != (endpoint_id, project_id, 0):
                        raise IssueRelationsIndexXmlUnavailable("Relation endpoint changed")
                    endpoints.append((endpoint[0]["project_id"], endpoint[0]["is_private"]))
                relations.append((relation_id, from_id, to_id, relation_type, delay,
                                  endpoints[0], endpoints[1]))
            relations.sort(key=lambda row: (RELATION_ORDER[row[3]], row[0]))

            values: list[object] = [
                "redmine.issue.relations.index.xml.approval.v1", issue_id,
                project_id, admin_id, token_id, updated, rest[0]["value"],
                users[0]["type"], users[0]["status"], users[0]["admin"],
                projects[0]["status"], projects[0]["is_public"],
                projects[0]["parent_id"], module_id, modules[0]["name"],
                issues[0]["project_id"], issues[0]["is_private"], len(relations),
            ]
            for relation in relations:
                relation_id, from_id, to_id, kind, delay, source, target = relation
                values.extend((relation_id, from_id, to_id, kind, delay,
                               source[0], source[1], target[0], target[1]))
            if _digest(values) != expected_digest:
                raise IssueRelationsIndexXmlUnavailable("Relation approval changed")

            parts = ['<?xml version="1.0" encoding="UTF-8"?>',
                     '<relations type="array">']
            for relation_id, from_id, to_id, kind, delay, _source, _target in relations:
                parts.extend((
                    '<relation>', _element('id', str(relation_id)),
                    _element('issue_id', str(from_id)),
                    _element('issue_to_id', str(to_id)),
                    _element('relation_type', kind),
                    _element('delay', None if delay is None else str(delay)),
                    '</relation>',
                ))
            parts.append('</relations>')
            body = ''.join(parts).encode('utf-8')
            if len(body) > MAX_BODY_BYTES or time.monotonic() > deadline:
                raise IssueRelationsIndexXmlUnavailable("Relation XML exceeds limit")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise IssueRelationsIndexXmlUnavailable("Database changed during read")
        if _secure_fingerprint(database_path, deadline) != before:
            raise IssueRelationsIndexXmlUnavailable("Database identity changed")
        return body
    except IssueRelationsIndexXmlUnavailable:
        raise
    except (NewsDetailXmlUnavailable, ProjectNewsIndexXmlUnavailable, OSError,
            sqlite3.Error, UnicodeError, OverflowError, RuntimeError,
            TypeError, ValueError) as exc:
        raise IssueRelationsIndexXmlUnavailable("Relation XML is unavailable") from exc
