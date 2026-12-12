# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one Rails-approved anonymous project collection from SQLite."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp

MAX_ID = 2**63 - 1
MAX_PROJECTS = 25
MAX_TEXT_BYTES = 4096
MAX_ROLE_PERMISSION_BYTES = 16_384
MAX_SETTING_BYTES = 16
MAX_TIMESTAMP_BYTES = 64
MAX_NUMERIC_BYTES = 20
MAX_BODY_BYTES = 64 * 1024
SQLITE_READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class ProjectsIndexRouteUnavailable(ValueError):
    """The collection cannot safely replace the Rails response."""


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise ProjectsIndexRouteUnavailable("Identifier is invalid")
    return value


def _text(value: object, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ProjectsIndexRouteUnavailable("Project text is invalid")
    return value


def _digest(values: tuple[object, ...]) -> str:
    encoded = bytearray()
    for value in values:
        if type(value) is int and value >= 0:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif isinstance(value, str):
            raw = value.encode("utf-8")
            encoded.extend(f"S{len(raw)}:".encode("ascii"))
            encoded.extend(raw)
        elif value is None:
            encoded.extend(b"N:")
        else:
            raise ProjectsIndexRouteUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def projects_index_json(
    database_path: Path, *, expected_ids: tuple[int, ...],
    expected_count: int, expected_digest: str,
) -> bytes:
    """Use Rails' approved order and verify the complete eligible set."""
    if (
        not isinstance(expected_ids, tuple) or len(expected_ids) > MAX_PROJECTS
        or len(set(expected_ids)) != len(expected_ids)
    ):
        raise ProjectsIndexRouteUnavailable("Project list is invalid")
    for project_id in expected_ids:
        _positive_id(project_id)
    if type(expected_count) is not int or expected_count != len(expected_ids):
        raise ProjectsIndexRouteUnavailable("Project count is invalid")
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise ProjectsIndexRouteUnavailable("Approval digest is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise ProjectsIndexRouteUnavailable("Project owner requires UTC")

    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise ProjectsIndexRouteUnavailable("Journal mode is unsupported")
            db.execute("BEGIN")

            settings = db.execute(
                "SELECT name, CASE WHEN length(CAST(value AS BLOB)) <= 16 "
                "THEN value END AS value, "
                "length(CAST(value AS BLOB)) AS value_bytes "
                "FROM settings WHERE name IN "
                "('rest_api_enabled', 'login_required') LIMIT 3"
            ).fetchall()
            setting_values: dict[str, str] = {}
            for row in settings:
                if row["value_bytes"] is not None and row["value_bytes"] > MAX_SETTING_BYTES:
                    raise ProjectsIndexRouteUnavailable("Setting is oversized")
                if row["name"] in setting_values:
                    raise ProjectsIndexRouteUnavailable("Setting is ambiguous")
                setting_values[row["name"]] = row["value"]
            if (
                setting_values.get("rest_api_enabled") != "1"
                or setting_values.get("login_required", "0") != "0"
            ):
                raise ProjectsIndexRouteUnavailable("API policy changed")

            anonymous = db.execute(
                "SELECT id, CASE WHEN typeof(status) = 'integer' "
                "THEN status END AS status FROM users WHERE type = 'AnonymousUser' "
                "AND lastname = 'Anonymous' LIMIT 2"
            ).fetchall()
            roles = db.execute(
                "SELECT id, typeof(permissions) AS permission_type, "
                "length(CAST(permissions AS BLOB)) AS permission_bytes "
                "FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            groups = db.execute(
                "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
            ).fetchall()
            if (
                len(anonymous) != 1 or anonymous[0]["status"] != 0
                or len(roles) != 1 or len(groups) != 1
            ):
                raise ProjectsIndexRouteUnavailable("Builtin identity changed")
            anonymous_id = _positive_id(anonymous[0]["id"])
            role_id = _positive_id(roles[0]["id"])
            group_id = _positive_id(groups[0]["id"])
            permission_bytes = roles[0]["permission_bytes"]
            if (
                roles[0]["permission_type"] not in {"text", "null"}
                or permission_bytes is not None and permission_bytes > MAX_ROLE_PERMISSION_BYTES
            ):
                raise ProjectsIndexRouteUnavailable("Role permissions are oversized")
            raw_permissions = db.execute(
                "SELECT permissions FROM roles WHERE id = ?", (role_id,)
            ).fetchone()[0]
            if raw_permissions is not None and not isinstance(raw_permissions, str):
                raise ProjectsIndexRouteUnavailable("Role permissions are invalid")
            if raw_permissions is not None and len(raw_permissions.encode("utf-8")) > MAX_ROLE_PERMISSION_BYTES:
                raise ProjectsIndexRouteUnavailable("Role permissions are oversized")
            if db.execute(
                "SELECT id FROM members WHERE user_id IN (?, ?) LIMIT 1",
                (anonymous_id, group_id),
            ).fetchone() is not None:
                raise ProjectsIndexRouteUnavailable("Anonymous memberships changed")
            if db.execute(
                "SELECT id FROM custom_fields WHERE type = 'ProjectCustomField' LIMIT 1"
            ).fetchone() is not None:
                raise ProjectsIndexRouteUnavailable("Project custom fields changed")

            eligible = db.execute(
                "SELECT id FROM projects WHERE status = 1 AND is_public = 1 LIMIT 26"
            ).fetchall()
            eligible_ids = [_positive_id(row["id"]) for row in eligible]
            if len(eligible_ids) != expected_count or set(eligible_ids) != set(expected_ids):
                raise ProjectsIndexRouteUnavailable("Visible project set changed")

            rows: dict[int, sqlite3.Row] = {}
            if expected_ids:
                placeholders = ",".join("?" for _ in expected_ids)
                field_limits = {
                    "name": MAX_TEXT_BYTES, "identifier": MAX_TEXT_BYTES,
                    "description": MAX_TEXT_BYTES, "homepage": MAX_TEXT_BYTES,
                    "created_on": MAX_TIMESTAMP_BYTES,
                    "updated_on": MAX_TIMESTAMP_BYTES,
                    "status": MAX_NUMERIC_BYTES, "is_public": MAX_NUMERIC_BYTES,
                    "inherit_members": MAX_NUMERIC_BYTES,
                    "parent_id": MAX_NUMERIC_BYTES, "lft": MAX_NUMERIC_BYTES,
                }
                sizes = ", ".join(
                    f"length(CAST({field} AS BLOB)) AS {field}_bytes"
                    for field in field_limits
                )
                metadata = db.execute(
                    f"SELECT id, {sizes} FROM projects WHERE id IN ({placeholders})",
                    expected_ids,
                ).fetchall()
                if len(metadata) != expected_count:
                    raise ProjectsIndexRouteUnavailable("Approved project is missing")
                for row in metadata:
                    for field, limit in field_limits.items():
                        size = row[f"{field}_bytes"]
                        if size is not None and (type(size) is not int or size > limit):
                            raise ProjectsIndexRouteUnavailable("Project scalar is oversized")
                selected = db.execute(
                    "SELECT id, name, identifier, description, homepage, status, "
                    "is_public, inherit_members, created_on, updated_on, parent_id, lft "
                    f"FROM projects WHERE id IN ({placeholders})",
                    expected_ids,
                ).fetchall()
                rows = {row["id"]: row for row in selected}
                if len(rows) != expected_count:
                    raise ProjectsIndexRouteUnavailable("Approved project is missing")
                if db.execute(
                    "SELECT id FROM custom_values WHERE customized_type = 'Project' "
                    f"AND customized_id IN ({placeholders}) LIMIT 1",
                    expected_ids,
                ).fetchone() is not None:
                    raise ProjectsIndexRouteUnavailable("Project custom values changed")

            values: list[object] = [
                "projects-index-v1", anonymous_id, role_id, group_id, raw_permissions,
                "rest_api_enabled=1", "login_required=0", expected_count, 0, 25,
                *expected_ids,
            ]
            projects = []
            for project_id in expected_ids:
                row = rows[project_id]
                if (
                    row["status"] != 1 or row["is_public"] != 1
                    or row["parent_id"] is not None
                ):
                    raise ProjectsIndexRouteUnavailable("Project visibility changed")
                lft = _positive_id(row["lft"])
                name = _text(row["name"], required=True)
                identifier = _text(row["identifier"], required=True)
                description = _text(row["description"])
                homepage = _text(row["homepage"])
                if row["inherit_members"] not in (0, 1):
                    raise ProjectsIndexRouteUnavailable("Project membership value changed")
                created_on = _timestamp(row["created_on"])
                updated_on = _timestamp(row["updated_on"])
                values.extend((
                    project_id, lft, name, identifier, description, homepage, 1,
                    1, row["inherit_members"], created_on, updated_on, None,
                ))
                projects.append({
                    "id": project_id, "name": name, "identifier": identifier,
                    "description": description, "homepage": homepage, "status": 1,
                    "is_public": True, "inherit_members": bool(row["inherit_members"]),
                    "created_on": created_on, "updated_on": updated_on,
                })
            values.extend((
                "anonymous_memberships=0", "group_anonymous_memberships=0",
                "project_custom_fields=0", "project_custom_values=0",
            ))
            if _digest(tuple(values)) != expected_digest:
                raise ProjectsIndexRouteUnavailable("Project approval changed")

            serialized = json.dumps(
                {"projects": projects, "total_count": expected_count,
                 "offset": 0, "limit": MAX_PROJECTS},
                ensure_ascii=False, allow_nan=False, separators=(",", ":"),
            )
            for character, escape in (
                ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
            ):
                serialized = serialized.replace(character, escape)
            body = serialized.encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise ProjectsIndexRouteUnavailable("Project JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise ProjectsIndexRouteUnavailable("Database changed during read")
        return body
    except ProjectsIndexRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise ProjectsIndexRouteUnavailable("Project database is unavailable") from exc
