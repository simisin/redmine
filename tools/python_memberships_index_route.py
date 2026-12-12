# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved membership collection from a guarded SQLite snapshot."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_ID = 2**63 - 1
MAX_TOTAL = 1000
PAGE_LIMIT = 25
MAX_TEXT_BYTES = 4096
MAX_BODY_BYTES = 128 * 1024
SQLITE_READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class MembershipsIndexRouteUnavailable(ValueError):
    """The membership collection cannot safely replace the Rails response."""


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise MembershipsIndexRouteUnavailable("Membership identifier is invalid")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MembershipsIndexRouteUnavailable("Membership text is invalid")
    if len(value.encode("utf-8")) > MAX_TEXT_BYTES:
        raise MembershipsIndexRouteUnavailable("Membership text exceeds the limit")
    return value


def _digest(values: tuple[object, ...]) -> str:
    encoded = bytearray()
    for value in values:
        if type(value) is int and value >= 0:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif isinstance(value, str):
            part = value.encode("utf-8")
            encoded.extend(f"S{len(part)}:".encode("ascii") + part)
        else:
            raise MembershipsIndexRouteUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def memberships_index_json(
    database_path: Path,
    project_id: int,
    *,
    expected_admin_id: int,
    expected_digest: str,
) -> bytes:
    """Render the default first page after Rails authentication and authorization."""
    _positive_id(project_id)
    _positive_id(expected_admin_id)
    if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
        raise MembershipsIndexRouteUnavailable("Approval digest is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise MembershipsIndexRouteUnavailable("Membership owner requires UTC")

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
                raise MembershipsIndexRouteUnavailable("Journal mode is unsupported")
            db.execute("BEGIN")
            settings = db.execute(
                "SELECT name, value FROM settings WHERE name IN "
                "('rest_api_enabled', 'user_format') ORDER BY id LIMIT 3"
            ).fetchall()
            values_by_name: dict[str, str] = {}
            for row in settings:
                if row["name"] in values_by_name:
                    raise MembershipsIndexRouteUnavailable("Setting is ambiguous")
                values_by_name[row["name"]] = row["value"]
            if values_by_name.get("rest_api_enabled") != "1" or values_by_name.get(
                "user_format", "firstname_lastname"
            ) != "firstname_lastname":
                raise MembershipsIndexRouteUnavailable("API or user format changed")

            admin = db.execute(
                "SELECT id, type, status, admin FROM users WHERE id = ?",
                (expected_admin_id,),
            ).fetchone()
            if admin is None or (
                admin["id"] != expected_admin_id or admin["type"] != "User"
                or admin["status"] != 1 or admin["admin"] != 1
            ):
                raise MembershipsIndexRouteUnavailable("Administrator changed")
            project = db.execute(
                "SELECT id, substr(name, 1, ?) AS name, status, is_public "
                "FROM projects WHERE id = ?",
                (MAX_TEXT_BYTES + 1, project_id),
            ).fetchone()
            if project is None or (
                project["id"] != project_id or project["status"] != 1
                or project["is_public"] != 1
            ):
                raise MembershipsIndexRouteUnavailable("Project changed")
            project_name = _text(project["name"])

            count = db.execute(
                "SELECT COUNT(*) FROM members WHERE project_id = ?", (project_id,)
            ).fetchone()[0]
            if type(count) is not int or not 0 <= count <= MAX_TOTAL:
                raise MembershipsIndexRouteUnavailable("Membership count exceeds the limit")
            rows = db.execute(
                "SELECT id, project_id, user_id FROM members "
                "WHERE project_id = ? ORDER BY id LIMIT ?",
                (project_id, PAGE_LIMIT + 1),
            ).fetchall()
            if len(rows) != min(count, PAGE_LIMIT + 1):
                raise MembershipsIndexRouteUnavailable("Membership page changed")
            page = rows[:PAGE_LIMIT]
            values: list[object] = [
                "memberships-index-v1", project_id, project_name, 1, 1,
                expected_admin_id, 1, 1, "firstname_lastname", count,
                0, PAGE_LIMIT, len(page),
            ]
            memberships = []
            previous_id = 0
            for row in page:
                member_id = _positive_id(row["id"])
                if member_id <= previous_id or row["project_id"] != project_id:
                    raise MembershipsIndexRouteUnavailable("Membership order changed")
                previous_id = member_id
                user_id = _positive_id(row["user_id"])
                user = db.execute(
                    "SELECT id, type, status, substr(firstname, 1, ?) AS firstname, "
                    "substr(lastname, 1, ?) AS lastname FROM users WHERE id = ?",
                    (MAX_TEXT_BYTES + 1, MAX_TEXT_BYTES + 1, user_id),
                ).fetchone()
                if user is None or (
                    user["id"] != user_id or user["type"] != "User"
                    or user["status"] != 1
                ):
                    raise MembershipsIndexRouteUnavailable("Membership user changed")
                firstname = _text(user["firstname"])
                lastname = _text(user["lastname"])
                roles = db.execute(
                    "SELECT mr.id AS member_role_id, mr.role_id, mr.inherited_from, "
                    "r.id AS role_id, r.builtin, substr(r.name, 1, ?) AS role_name "
                    "FROM member_roles mr LEFT JOIN roles r ON r.id = mr.role_id "
                    "WHERE mr.member_id = ? ORDER BY mr.id LIMIT 2",
                    (MAX_TEXT_BYTES + 1, member_id),
                ).fetchall()
                if len(roles) != 1:
                    raise MembershipsIndexRouteUnavailable("Membership roles changed")
                member_role = roles[0]
                member_role_id = _positive_id(member_role["member_role_id"])
                role_id = _positive_id(member_role["role_id"])
                if (member_role["inherited_from"] is not None or member_role["role_id"] != role_id
                        or member_role["builtin"] != 0):
                    raise MembershipsIndexRouteUnavailable("Membership role changed")
                role_name = _text(member_role["role_name"])

                values.extend((
                    member_id, user_id, firstname, lastname, 1,
                    member_role_id, role_id, role_name, 0,
                ))
                memberships.append({
                    "id": member_id,
                    "project": {"id": project_id, "name": project_name},
                    "user": {"id": user_id, "name": f"{firstname} {lastname}"},
                    "roles": [{"id": role_id, "name": role_name}],
                })

            if _digest(tuple(values)) != expected_digest:
                raise MembershipsIndexRouteUnavailable("Membership approval changed")
            serialized = json.dumps(
                {"memberships": memberships, "total_count": count, "offset": 0,
                 "limit": PAGE_LIMIT},
                ensure_ascii=False, allow_nan=False, separators=(",", ":"),
            )
            for character, escape in (
                ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
            ):
                serialized = serialized.replace(character, escape)
            body = serialized.encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise MembershipsIndexRouteUnavailable("Membership JSON exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise MembershipsIndexRouteUnavailable("Database changed during read")
        return body
    except MembershipsIndexRouteUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise MembershipsIndexRouteUnavailable("Membership database is unavailable") from exc
