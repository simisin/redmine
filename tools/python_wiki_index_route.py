# SPDX-License-Identifier: GPL-2.0-or-later
"""Render Rails-approved wiki indexes from bounded SQLite snapshots."""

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
MAX_PAGES = 25
MAX_ROLE_BYTES = 16_384
MAX_TEXT_BYTES = 4096
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
IDENTIFIER = re.compile(r"(?![0-9]+\Z)[a-z0-9_-]{1,100}\Z", re.ASCII)


class WikiIndexRouteUnavailable(ValueError):
    """The current snapshot cannot safely replace the Rails response."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise WikiIndexRouteUnavailable("Wiki identifier is invalid")
    return value


def _text(value: object) -> str:
    if type(value) is not str or len(value.encode("utf-8")) > MAX_TEXT_BYTES:
        raise WikiIndexRouteUnavailable("Wiki text is invalid")
    return value


def _wiki_timestamp(value: object) -> str | None:
    # Active Record typecasts an empty SQLite datetime string to nil.
    if value == "":
        return None
    return _timestamp(value)


def _digest(values: list[object]) -> str:
    encoded = bytearray()
    for value in values:
        if type(value) is int and value >= 0:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif type(value) is str:
            raw = value.encode("utf-8")
            encoded.extend(f"S{len(raw)}:".encode("ascii"))
            encoded.extend(raw)
        elif value is None:
            encoded.extend(b"N:")
        else:
            raise WikiIndexRouteUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def _check_lengths(db: sqlite3.Connection, table: str, key: str,
                   ids: tuple[int, ...], fields: dict[str, int]) -> None:
    if not ids:
        return
    placeholders = ",".join("?" for _ in ids)
    sizes = ", ".join(
        f"length(CAST({field} AS BLOB)) AS {field}_bytes" for field in fields
    )
    rows = db.execute(
        f"SELECT {key}, {sizes} FROM {table} WHERE {key} IN ({placeholders})",
        ids,
    ).fetchall()
    if len(rows) != len(ids):
        raise WikiIndexRouteUnavailable("Approved row count changed")
    for row in rows:
        for field, limit in fields.items():
            size = row[f"{field}_bytes"]
            if size is not None and (type(size) is not int or size > limit):
                raise WikiIndexRouteUnavailable("Wiki scalar is oversized")


def wiki_index_json(
    database_path: Path, *, project_identifier: str, expected_project_id: int,
    expected_wiki_id: int, expected_ids: tuple[int, ...], expected_count: int,
    expected_digest: str, expected_admin_id: int | None = None,
) -> bytes:
    """Use Rails' page order and independently validate the complete eligible set."""
    if type(project_identifier) is not str or not IDENTIFIER.fullmatch(project_identifier):
        raise WikiIndexRouteUnavailable("Project identifier is invalid")
    _id(expected_project_id)
    _id(expected_wiki_id)
    private_admin = expected_admin_id is not None
    if private_admin:
        _id(expected_admin_id)
    if (
        type(expected_ids) is not tuple or len(expected_ids) > MAX_PAGES
        or len(set(expected_ids)) != len(expected_ids)
        or any(type(value) is not int or not 0 < value <= MAX_ID for value in expected_ids)
        or type(expected_count) is not int or expected_count != len(expected_ids)
        or type(expected_digest) is not str or not DIGEST.fullmatch(expected_digest)
    ):
        raise WikiIndexRouteUnavailable("Wiki approval is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise WikiIndexRouteUnavailable("Wiki owner requires UTC")

    try:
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
                raise WikiIndexRouteUnavailable("Journal mode is unsupported")
            db.execute("BEGIN")
            settings = db.execute(
                "SELECT name, CASE WHEN length(CAST(value AS BLOB)) <= 16 "
                "THEN value END AS value, length(CAST(value AS BLOB)) AS bytes "
                "FROM settings WHERE name IN ('rest_api_enabled', 'login_required') LIMIT 3"
            ).fetchall()
            setting_values: dict[str, str] = {}
            for row in settings:
                if row["bytes"] is not None and row["bytes"] > 16:
                    raise WikiIndexRouteUnavailable("Setting is oversized")
                if row["name"] in setting_values:
                    raise WikiIndexRouteUnavailable("Setting is ambiguous")
                setting_values[row["name"]] = row["value"]
            login_required = setting_values.get("login_required", "0")
            if (setting_values.get("rest_api_enabled") != "1"
                    or login_required not in {"0", "1"}
                    or not private_admin and login_required != "0"):
                raise WikiIndexRouteUnavailable("API policy changed")

            if private_admin:
                _check_lengths(db, "users", "id", (expected_admin_id,), {
                    "type": 32, "status": 20, "admin": 20,
                })
                admins = db.execute(
                    "SELECT id, type, status, admin FROM users WHERE id = ? LIMIT 2",
                    (expected_admin_id,),
                ).fetchall()
                if (len(admins) != 1 or admins[0]["type"] != "User"
                        or admins[0]["status"] != 1 or admins[0]["admin"] != 1):
                    raise WikiIndexRouteUnavailable("Administrator changed")
            else:
                anonymous = db.execute(
                    "SELECT id, CASE WHEN typeof(status) = 'integer' THEN status END AS status "
                    "FROM users WHERE type = 'AnonymousUser' AND lastname = 'Anonymous' LIMIT 2"
                ).fetchall()
                roles = db.execute(
                    "SELECT id, typeof(permissions) AS permission_type, "
                    "length(CAST(permissions AS BLOB)) AS permission_bytes "
                    "FROM roles WHERE builtin = 2 LIMIT 2"
                ).fetchall()
                groups = db.execute(
                    "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
                ).fetchall()
                if (len(anonymous) != 1 or anonymous[0]["status"] != 0
                        or len(roles) != 1 or len(groups) != 1):
                    raise WikiIndexRouteUnavailable("Builtin identity changed")
                anonymous_id = _id(anonymous[0]["id"])
                role_id = _id(roles[0]["id"])
                group_id = _id(groups[0]["id"])
                role_size = roles[0]["permission_bytes"]
                if (roles[0]["permission_type"] not in {"text", "null"}
                        or role_size is not None and role_size > MAX_ROLE_BYTES):
                    raise WikiIndexRouteUnavailable("Role permissions are oversized")
                raw_permissions = db.execute(
                    "SELECT permissions FROM roles WHERE id = ?", (role_id,)
                ).fetchone()[0]
                if (raw_permissions is not None and
                        (type(raw_permissions) is not str
                         or len(raw_permissions.encode("utf-8")) > MAX_ROLE_BYTES)):
                    raise WikiIndexRouteUnavailable("Role permissions are invalid")
                if db.execute(
                    "SELECT id FROM members WHERE user_id IN (?, ?) LIMIT 1",
                    (anonymous_id, group_id),
                ).fetchone() is not None:
                    raise WikiIndexRouteUnavailable("Anonymous memberships changed")

            _check_lengths(db, "projects", "id", (expected_project_id,), {
                "identifier": MAX_TEXT_BYTES, "name": MAX_TEXT_BYTES,
                "status": 20, "is_public": 20, "parent_id": 20,
                "inherit_members": 20,
            })
            project = db.execute(
                "SELECT id, identifier, name, status, is_public, parent_id, inherit_members "
                "FROM projects WHERE id = ?", (expected_project_id,),
            ).fetchone()
            if (project is None or project["identifier"] != project_identifier
                    or project["status"] != 1
                    or project["is_public"] != (0 if private_admin else 1)
                    or project["parent_id"] is not None
                    or project["inherit_members"] not in (0, 1)):
                raise WikiIndexRouteUnavailable("Project visibility changed")
            name = _text(project["name"])
            wikis = db.execute(
                "SELECT id FROM wikis WHERE project_id = ? LIMIT 2",
                (expected_project_id,),
            ).fetchall()
            modules = db.execute(
                "SELECT id FROM enabled_modules WHERE project_id = ? AND name = 'wiki' LIMIT 2",
                (expected_project_id,),
            ).fetchall()
            if (len(wikis) != 1 or _id(wikis[0]["id"]) != expected_wiki_id
                    or len(modules) != 1):
                raise WikiIndexRouteUnavailable("Wiki module changed")
            actual = db.execute(
                "SELECT id FROM wiki_pages WHERE wiki_id = ? LIMIT 26",
                (expected_wiki_id,),
            ).fetchall()
            actual_ids = [_id(row["id"]) for row in actual]
            if (len(actual_ids) != expected_count
                    or set(actual_ids) != set(expected_ids)):
                raise WikiIndexRouteUnavailable("Wiki page set changed")

            pages: dict[int, sqlite3.Row] = {}
            contents: dict[int, sqlite3.Row] = {}
            if expected_ids:
                _check_lengths(db, "wiki_pages", "id", expected_ids, {
                    "wiki_id": 20, "title": MAX_TEXT_BYTES,
                    "parent_id": 20, "created_on": 64,
                })
                placeholders = ",".join("?" for _ in expected_ids)
                page_rows = db.execute(
                    "SELECT id, wiki_id, title, parent_id, created_on FROM wiki_pages "
                    f"WHERE id IN ({placeholders})", expected_ids,
                ).fetchall()
                pages = {row["id"]: row for row in page_rows}
                content_ids = db.execute(
                    "SELECT id, page_id FROM wiki_contents "
                    f"WHERE page_id IN ({placeholders}) LIMIT 26", expected_ids,
                ).fetchall()
                if (len(pages) != expected_count or len(content_ids) != expected_count
                        or len({row["page_id"] for row in content_ids}) != expected_count):
                    raise WikiIndexRouteUnavailable("Wiki content set changed")
                content_row_ids = tuple(_id(row["id"]) for row in content_ids)
                _check_lengths(db, "wiki_contents", "id", content_row_ids, {
                    "page_id": 20, "version": 20, "updated_on": 64,
                })
                content_rows = db.execute(
                    "SELECT id, page_id, version, updated_on FROM wiki_contents "
                    f"WHERE id IN ({','.join('?' for _ in content_row_ids)})",
                    content_row_ids,
                ).fetchall()
                contents = {row["page_id"]: row for row in content_rows}
                if len(contents) != expected_count:
                    raise WikiIndexRouteUnavailable("Wiki content changed")

            if private_admin:
                values: list[object] = [
                    "wiki-private-index-v1", expected_admin_id, "User", 1, 1,
                    "rest_api_enabled=1", f"login_required={login_required}",
                    expected_project_id, project_identifier, name, 1, 0,
                    project["inherit_members"], expected_wiki_id, "wiki_module=1",
                    expected_count, *expected_ids,
                ]
            else:
                values = [
                    "wiki-index-v1", anonymous_id, role_id, group_id, raw_permissions,
                    "rest_api_enabled=1", "login_required=0", expected_project_id,
                    project_identifier, name, 1, 1, project["inherit_members"],
                    expected_wiki_id, "wiki_module=1", expected_count, *expected_ids,
                ]
            rendered = []
            for page_id in expected_ids:
                page = pages[page_id]
                content = contents[page_id]
                if page["wiki_id"] != expected_wiki_id or content["page_id"] != page_id:
                    raise WikiIndexRouteUnavailable("Wiki page moved")
                title = _text(page["title"])
                parent_id = page["parent_id"]
                if parent_id is not None and (parent_id == page_id or parent_id not in pages):
                    raise WikiIndexRouteUnavailable("Wiki parent changed")
                parent_title = _text(pages[parent_id]["title"]) if parent_id is not None else None
                version = _id(content["version"])
                created_on = _wiki_timestamp(page["created_on"])
                updated_on = _wiki_timestamp(content["updated_on"])
                values.extend((page_id, expected_wiki_id, title, parent_id, parent_title,
                               _id(content["id"]), version, created_on, updated_on))
                entry: dict[str, object] = {"title": title}
                if parent_id is not None:
                    entry["parent"] = {"title": parent_title}
                entry["version"] = version
                entry["project"] = {"id": expected_project_id, "name": name}
                entry["created_on"] = created_on
                entry["updated_on"] = updated_on
                rendered.append(entry)
            if private_admin:
                values.append("plugins=0")
            else:
                values.extend(("anonymous_memberships=0", "group_anonymous_memberships=0"))
            if _digest(values) != expected_digest:
                raise WikiIndexRouteUnavailable("Wiki approval is stale")
            if time.monotonic() > deadline or _sqlite_file(database_path) != identity:
                raise WikiIndexRouteUnavailable("Wiki snapshot changed")
            body = json.dumps({"wiki_pages": rendered}, ensure_ascii=False,
                              separators=(",", ":")).replace("&", "\\u0026").replace(
                                  "<", "\\u003c").replace(">", "\\u003e").replace(
                                  "\u2028", "\\u2028").replace("\u2029", "\\u2029").encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise WikiIndexRouteUnavailable("Wiki response is oversized")
            return body
    except (OSError, sqlite3.Error, UnicodeError, ProjectRouteUnavailable,
            OverflowError, TypeError, KeyError, IndexError) as exc:
        raise WikiIndexRouteUnavailable("Wiki snapshot is unavailable") from exc


def wiki_private_index_json(
    database_path: Path, *, project_identifier: str, expected_admin_id: int,
    expected_project_id: int, expected_wiki_id: int, expected_ids: tuple[int, ...],
    expected_count: int, expected_digest: str,
) -> bytes:
    """Render a Rails-approved private index for one active administrator."""
    return wiki_index_json(
        database_path, project_identifier=project_identifier,
        expected_admin_id=expected_admin_id, expected_project_id=expected_project_id,
        expected_wiki_id=expected_wiki_id, expected_ids=expected_ids,
        expected_count=expected_count, expected_digest=expected_digest,
    )
