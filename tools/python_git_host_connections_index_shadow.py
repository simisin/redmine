# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare bounded Git host connection metadata with a Rails-authorized index."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_CONNECTIONS = 25
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.5
MAX_ID = 2**63 - 1
PROJECT_IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]{0,49}\Z")
PUBLIC_ID = re.compile(r"[0-9a-f]{48}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
PROVIDERS = frozenset({"github", "gitlab", "bitbucket", "azure_devops"})
FIELDS = frozenset({
    "id", "provider", "active", "sync_enabled", "repository_id",
    "external_repository_id", "provider_instance", "public_id", "delivery_path",
})


class GitHostConnectionsIndexShadowUnavailable(ValueError):
    """The narrow Python projection cannot reproduce this Rails index."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise GitHostConnectionsIndexShadowUnavailable("Connection identifier is invalid")
    return value


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise GitHostConnectionsIndexShadowUnavailable("Oracle JSON contains duplicate keys")
        result[key] = value
    return result


def _oracle_ids(body: bytes) -> list[int]:
    if type(body) is not bytes or not 0 < len(body) <= MAX_BODY_BYTES:
        raise GitHostConnectionsIndexShadowUnavailable("Oracle JSON size is unsupported")
    rows = json.loads(body, object_pairs_hook=_unique_object)
    if type(rows) is not list or len(rows) > MAX_CONNECTIONS:
        raise GitHostConnectionsIndexShadowUnavailable("Oracle index shape is unsupported")
    ids: list[int] = []
    for row in rows:
        if type(row) is not dict or set(row) != FIELDS:
            raise GitHostConnectionsIndexShadowUnavailable("Oracle connection shape is unsupported")
        ids.append(_id(row["id"]))
    if ids != sorted(set(ids)):
        raise GitHostConnectionsIndexShadowUnavailable("Oracle connection order is unsupported")
    return ids


def _text(row: sqlite3.Row, name: str, limit: int, *, required: bool = False) -> str | None:
    kind, size, value = row[f"{name}_type"], row[f"{name}_bytes"], row[name]
    if kind == "null" and size is None and value is None and not required:
        return None
    if (
        kind != "text" or type(size) is not int or size > limit
        or type(value) is not str or len(value.encode("utf-8")) != size
        or (required and not value)
    ):
        raise GitHostConnectionsIndexShadowUnavailable("Connection text shape is unsupported")
    return value


def _boolean(row: sqlite3.Row, name: str) -> bool:
    if row[f"{name}_type"] != "integer" or row[name] not in (0, 1):
        raise GitHostConnectionsIndexShadowUnavailable("Connection boolean shape is unsupported")
    return bool(row[name])


def _nullable_id(row: sqlite3.Row, name: str) -> int | None:
    if row[f"{name}_type"] == "null" and row[name] is None:
        return None
    if row[f"{name}_type"] != "integer":
        raise GitHostConnectionsIndexShadowUnavailable("Connection ID shape is unsupported")
    return _id(row[name])


def _project_id(db: sqlite3.Connection, identifier: str) -> int:
    rows = db.execute(
        "SELECT id, status, typeof(status) AS status_type FROM projects "
        "WHERE identifier = ? LIMIT 2", (identifier,),
    ).fetchall()
    if (
        len(rows) != 1 or rows[0]["status_type"] != "integer"
        or rows[0]["status"] != 1
    ):
        raise GitHostConnectionsIndexShadowUnavailable("Project selection is unsupported")
    return _id(rows[0]["id"])


def _connections(
    db: sqlite3.Connection, project_id: int, identifier: str,
) -> tuple[list[int], list[dict[str, object]]]:
    rows = db.execute(
        "SELECT id, project_id, substr(provider, 1, 33) AS provider, "
        "active, sync_enabled, repository_id, "
        "substr(external_repository_id, 1, 65) AS external_repository_id, "
        "substr(provider_instance, 1, 256) AS provider_instance, "
        "substr(public_id, 1, 49) AS public_id, "
        "typeof(project_id) AS project_id_type, "
        "typeof(provider) AS provider_type, "
        "length(CAST(provider AS BLOB)) AS provider_bytes, "
        "typeof(active) AS active_type, typeof(sync_enabled) AS sync_enabled_type, "
        "typeof(repository_id) AS repository_id_type, "
        "typeof(external_repository_id) AS external_repository_id_type, "
        "length(CAST(external_repository_id AS BLOB)) AS external_repository_id_bytes, "
        "typeof(provider_instance) AS provider_instance_type, "
        "length(CAST(provider_instance AS BLOB)) AS provider_instance_bytes, "
        "typeof(public_id) AS public_id_type, "
        "length(CAST(public_id AS BLOB)) AS public_id_bytes "
        "FROM git_host_connections WHERE project_id = ? ORDER BY id ASC LIMIT ?",
        (project_id, MAX_CONNECTIONS + 1),
    ).fetchall()
    if len(rows) > MAX_CONNECTIONS:
        raise GitHostConnectionsIndexShadowUnavailable("Connection count exceeds the limit")
    ids: list[int] = []
    payloads: list[dict[str, object]] = []
    for row in rows:
        connection_id = _id(row["id"])
        if row["project_id_type"] != "integer" or row["project_id"] != project_id:
            raise GitHostConnectionsIndexShadowUnavailable("Connection project changed")
        provider = _text(row, "provider", 32, required=True)
        if provider not in PROVIDERS:
            raise GitHostConnectionsIndexShadowUnavailable("Connection provider is unsupported")
        public_id = _text(row, "public_id", 48, required=True)
        if not PUBLIC_ID.fullmatch(public_id):
            raise GitHostConnectionsIndexShadowUnavailable("Connection public ID is unsupported")
        payloads.append({
            "id": connection_id,
            "provider": provider,
            "active": _boolean(row, "active"),
            "sync_enabled": _boolean(row, "sync_enabled"),
            "repository_id": _nullable_id(row, "repository_id"),
            "external_repository_id": _text(row, "external_repository_id", 64),
            "provider_instance": _text(row, "provider_instance", 255),
            "public_id": public_id,
            "delivery_path": (
                f"/projects/{identifier}/git_host_connections/{public_id}/deliveries"
            ),
        })
        ids.append(connection_id)
    return ids, payloads


def _render(payloads: list[dict[str, object]]) -> bytes:
    rendered = json.dumps(payloads, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    for character, escape in (
        ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
        ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
    ):
        rendered = rendered.replace(character, escape)
    body = rendered.encode("utf-8")
    if len(body) > MAX_BODY_BYTES:
        raise GitHostConnectionsIndexShadowUnavailable("Python index JSON exceeds the limit")
    return body


def _snapshot(database_path: Path, project_identifier: str) -> tuple[int, list[int], bytes]:
    try:
        if (
            type(project_identifier) is not str
            or not PROJECT_IDENTIFIER.fullmatch(project_identifier)
        ):
            raise GitHostConnectionsIndexShadowUnavailable("Project identifier is invalid")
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
                raise GitHostConnectionsIndexShadowUnavailable("SQLite journal mode is unsupported")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            project_id = _project_id(db, project_identifier)
            ids, payloads = _connections(db, project_id, project_identifier)
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise GitHostConnectionsIndexShadowUnavailable("Connection database changed during read")
        if _sqlite_file(database_path) != identity:
            raise GitHostConnectionsIndexShadowUnavailable("Connection database changed during read")
        return project_id, ids, _render(payloads)
    except GitHostConnectionsIndexShadowUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError, OverflowError,
        RuntimeError, json.JSONDecodeError, TypeError, ValueError, RecursionError,
        AttributeError,
    ) as exc:
        raise GitHostConnectionsIndexShadowUnavailable("Connection shadow is unavailable") from exc


def git_host_connections_index_shadow_json(
    database_path: Path, project_identifier: str, oracle_body: bytes,
) -> bytes:
    """Require exact Rails parity; this function does not authorize or serve traffic."""
    try:
        expected_ids = _oracle_ids(oracle_body)
        _, ids, candidate = _snapshot(database_path, project_identifier)
        if ids != expected_ids:
            raise GitHostConnectionsIndexShadowUnavailable("Connection selection changed")
        if candidate != oracle_body:
            raise GitHostConnectionsIndexShadowUnavailable("Python connections differ from Rails")
        return candidate
    except GitHostConnectionsIndexShadowUnavailable:
        raise
    except (json.JSONDecodeError, UnicodeError, RecursionError, ValueError) as exc:
        raise GitHostConnectionsIndexShadowUnavailable("Oracle JSON is unavailable") from exc


def git_host_connections_index_certified_json(
    database_path: Path, project_identifier: str, *, expected_project_id: int,
    expected_actor_id: int, expected_ids: list[int], expected_digest: str,
) -> bytes:
    """Bind a Python snapshot to Rails approval; the gateway still owns fallback."""
    project_id = _id(expected_project_id)
    actor_id = _id(expected_actor_id)
    if (
        type(expected_ids) is not list or len(expected_ids) > MAX_CONNECTIONS
        or any(type(value) is not int for value in expected_ids)
        or expected_ids != sorted(set(expected_ids))
    ):
        raise GitHostConnectionsIndexShadowUnavailable("Approved connection IDs are invalid")
    if type(expected_digest) is not str or not DIGEST.fullmatch(expected_digest):
        raise GitHostConnectionsIndexShadowUnavailable("Approved digest is invalid")
    actual_project_id, ids, candidate = _snapshot(database_path, project_identifier)
    if actual_project_id != project_id or ids != expected_ids:
        raise GitHostConnectionsIndexShadowUnavailable("Approved connection selection changed")
    binding = (
        f"git-host-connections-index-v1\0{project_id}\0{actor_id}\0".encode("ascii")
        + candidate
    )
    if hashlib.sha256(binding).hexdigest() != expected_digest:
        raise GitHostConnectionsIndexShadowUnavailable("Approved connection digest changed")
    return candidate
