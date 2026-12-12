# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one Rails-approved prior wiki revision from bounded SQLite state."""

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
MAX_ROLE_BYTES = 16_384
MAX_TEXT_BYTES = 4096
MAX_CONTENT_BYTES = 16_384
MAX_BODY_BYTES = 64 * 1024
READ_SECONDS = 0.25
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
IDENTIFIER = re.compile(r"(?![0-9]+\Z)[a-z0-9_-]{1,100}\Z", re.ASCII)
TITLE = re.compile(r"[A-Z][A-Za-z0-9_-]{0,99}\Z", re.ASCII)


class WikiRevisionRouteUnavailable(ValueError):
    """The current wiki page snapshot cannot replace the Rails response."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise WikiRevisionRouteUnavailable("Wiki revision identifier is invalid")
    return value


def _text(value: object, *, nullable: bool = False, limit: int = MAX_TEXT_BYTES) -> str | None:
    if value is None and nullable:
        return None
    if type(value) is not str or len(value.encode("utf-8")) > limit:
        raise WikiRevisionRouteUnavailable("Wiki revision text is invalid")
    return value


def _wiki_timestamp(value: object) -> str | None:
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
            raise WikiRevisionRouteUnavailable("Approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def _check_lengths(db: sqlite3.Connection, table: str, key: str,
                   row_id: int, fields: dict[str, int]) -> None:
    sizes = ", ".join(
        f"length(CAST({field} AS BLOB)) AS {field}_bytes" for field in fields
    )
    rows = db.execute(
        f"SELECT {key}, {sizes} FROM {table} WHERE {key} = ? LIMIT 2", (row_id,)
    ).fetchall()
    if len(rows) != 1:
        raise WikiRevisionRouteUnavailable("Approved row is missing or ambiguous")
    for field, limit in fields.items():
        size = rows[0][f"{field}_bytes"]
        if size is not None and (type(size) is not int or size > limit):
            raise WikiRevisionRouteUnavailable("Wiki revision scalar is oversized")


def wiki_revision_json(
    database_path: Path, *, project_identifier: str, page_title: str, version: int,
    expected_project_id: int, expected_wiki_id: int, expected_page_id: int,
    expected_content_id: int, expected_row_id: int, expected_version: int,
    expected_author_id: int, expected_digest: str,
) -> bytes:
    """Check a prior revision approval against one read-only SQLite snapshot."""
    if (type(project_identifier) is not str or not IDENTIFIER.fullmatch(project_identifier)
            or type(page_title) is not str or not TITLE.fullmatch(page_title)):
        raise WikiRevisionRouteUnavailable("Wiki revision path is invalid")
    for value in (expected_project_id, expected_wiki_id, expected_page_id,
                  expected_content_id, expected_row_id, expected_version):
        _id(value)
    if type(version) is not int or version != expected_version:
        raise WikiRevisionRouteUnavailable("Revision path version changed")
    if (type(expected_author_id) is not int or not 0 <= expected_author_id <= MAX_ID
            or type(expected_digest) is not str or not DIGEST.fullmatch(expected_digest)):
        raise WikiRevisionRouteUnavailable("Wiki revision approval is invalid")
    if os.environ.get("TZ") != "UTC" or time.timezone != 0:
        raise WikiRevisionRouteUnavailable("Wiki revision owner requires UTC")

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
                raise WikiRevisionRouteUnavailable("Journal mode is unsupported")
            db.execute("BEGIN")
            settings = db.execute(
                "SELECT name, CASE WHEN length(CAST(value AS BLOB)) <= 16 "
                "THEN value END AS value, length(CAST(value AS BLOB)) AS bytes "
                "FROM settings WHERE name IN "
                "('rest_api_enabled', 'login_required', 'user_format') LIMIT 4"
            ).fetchall()
            setting_values: dict[str, str] = {}
            for row in settings:
                if row["bytes"] is not None and row["bytes"] > 16:
                    raise WikiRevisionRouteUnavailable("Setting is oversized")
                if row["name"] in setting_values:
                    raise WikiRevisionRouteUnavailable("Setting is ambiguous")
                setting_values[row["name"]] = row["value"]
            if (setting_values.get("rest_api_enabled") != "1"
                    or setting_values.get("login_required", "0") != "0"
                    or "user_format" in setting_values):
                raise WikiRevisionRouteUnavailable("API or name policy changed")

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
                raise WikiRevisionRouteUnavailable("Builtin identity changed")
            anonymous_id = _id(anonymous[0]["id"])
            role_id = _id(roles[0]["id"])
            group_id = _id(groups[0]["id"])
            role_size = roles[0]["permission_bytes"]
            if (roles[0]["permission_type"] not in {"text", "null"}
                    or role_size is not None and role_size > MAX_ROLE_BYTES):
                raise WikiRevisionRouteUnavailable("Role permissions are oversized")
            raw_permissions = db.execute(
                "SELECT permissions FROM roles WHERE id = ?", (role_id,)
            ).fetchone()[0]
            if (raw_permissions is not None and
                    (type(raw_permissions) is not str
                     or len(raw_permissions.encode("utf-8")) > MAX_ROLE_BYTES)):
                raise WikiRevisionRouteUnavailable("Role permissions are invalid")
            if db.execute(
                "SELECT id FROM members WHERE user_id IN (?, ?) LIMIT 1",
                (anonymous_id, group_id),
            ).fetchone() is not None:
                raise WikiRevisionRouteUnavailable("Anonymous memberships changed")

            _check_lengths(db, "projects", "id", expected_project_id, {
                "identifier": MAX_TEXT_BYTES, "name": MAX_TEXT_BYTES,
                "status": 20, "is_public": 20, "parent_id": 20,
                "inherit_members": 20,
            })
            project = db.execute(
                "SELECT id, identifier, name, status, is_public, parent_id, inherit_members "
                "FROM projects WHERE id = ?", (expected_project_id,),
            ).fetchone()
            if (project is None or project["identifier"] != project_identifier
                    or project["status"] != 1 or project["is_public"] != 1
                    or project["parent_id"] is not None
                    or project["inherit_members"] not in (0, 1)):
                raise WikiRevisionRouteUnavailable("Project visibility changed")
            project_name = _text(project["name"])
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
                raise WikiRevisionRouteUnavailable("Wiki module changed")

            matching = db.execute(
                "SELECT id FROM wiki_pages WHERE wiki_id = ? AND "
                "LOWER(title) = LOWER(?) LIMIT 2", (expected_wiki_id, page_title),
            ).fetchall()
            if len(matching) != 1 or _id(matching[0]["id"]) != expected_page_id:
                raise WikiRevisionRouteUnavailable("Wiki page title changed")
            _check_lengths(db, "wiki_pages", "id", expected_page_id, {
                "wiki_id": 20, "title": MAX_TEXT_BYTES,
                "parent_id": 20, "created_on": 64,
            })
            page = db.execute(
                "SELECT id, wiki_id, title, parent_id, created_on "
                "FROM wiki_pages WHERE id = ?", (expected_page_id,),
            ).fetchone()
            if page["wiki_id"] != expected_wiki_id or page["title"] != page_title:
                raise WikiRevisionRouteUnavailable("Wiki page moved")
            parent_id = page["parent_id"]
            parent_title = None
            if parent_id is not None:
                _id(parent_id)
                if parent_id == expected_page_id:
                    raise WikiRevisionRouteUnavailable("Wiki page is its own parent")
                _check_lengths(db, "wiki_pages", "id", parent_id, {
                    "wiki_id": 20, "title": MAX_TEXT_BYTES,
                })
                parent = db.execute(
                    "SELECT wiki_id, title FROM wiki_pages WHERE id = ?", (parent_id,)
                ).fetchone()
                if parent["wiki_id"] != expected_wiki_id:
                    raise WikiRevisionRouteUnavailable("Wiki parent moved")
                parent_title = _text(parent["title"])

            content_ids = db.execute(
                "SELECT id FROM wiki_contents WHERE page_id = ? LIMIT 2",
                (expected_page_id,),
            ).fetchall()
            if len(content_ids) != 1 or _id(content_ids[0]["id"]) != expected_content_id:
                raise WikiRevisionRouteUnavailable("Wiki content changed")
            _check_lengths(db, "wiki_contents", "id", expected_content_id, {
                "page_id": 20, "version": 20,
            })
            content = db.execute(
                "SELECT id, page_id, version "
                "FROM wiki_contents WHERE id = ?", (expected_content_id,),
            ).fetchone()
            if content["page_id"] != expected_page_id:
                raise WikiRevisionRouteUnavailable("Wiki content moved")
            current_version = _id(content["version"])
            if expected_version >= current_version:
                raise WikiRevisionRouteUnavailable("Revision is not prior to current")
            revisions = db.execute(
                "SELECT id FROM wiki_content_versions WHERE wiki_content_id = ? "
                "AND version = ? LIMIT 2", (expected_content_id, expected_version),
            ).fetchall()
            if len(revisions) != 1 or _id(revisions[0]["id"]) != expected_row_id:
                raise WikiRevisionRouteUnavailable("Revision row changed")
            _check_lengths(db, "wiki_content_versions", "id", expected_row_id, {
                "wiki_content_id": 20, "page_id": 20, "version": 20,
                "data": MAX_CONTENT_BYTES, "compression": 16,
                "author_id": 20, "comments": MAX_TEXT_BYTES, "updated_on": 64,
            })
            revision = db.execute(
                "SELECT id, wiki_content_id, page_id, version, data, compression, "
                "author_id, comments, updated_on FROM wiki_content_versions WHERE id = ?",
                (expected_row_id,),
            ).fetchone()
            if (revision["wiki_content_id"] != expected_content_id
                    or revision["page_id"] != expected_page_id
                    or revision["version"] != expected_version
                    or revision["compression"] != ""):
                raise WikiRevisionRouteUnavailable("Revision relation changed")
            raw_data = revision["data"]
            if type(raw_data) is not bytes:
                raise WikiRevisionRouteUnavailable("Revision data type is unsupported")
            text = _text(raw_data.decode("utf-8"), limit=MAX_CONTENT_BYTES)
            comments = _text(revision["comments"], nullable=True)
            author_id = revision["author_id"]
            if author_id is None:
                if expected_author_id != 0:
                    raise WikiRevisionRouteUnavailable("Wiki author changed")
            elif _id(author_id) != expected_author_id:
                raise WikiRevisionRouteUnavailable("Wiki author changed")
            author_firstname = author_lastname = author_name = None
            if author_id is not None:
                _check_lengths(db, "users", "id", author_id, {
                    "type": 32, "firstname": MAX_TEXT_BYTES,
                    "lastname": MAX_TEXT_BYTES,
                })
                author = db.execute(
                    "SELECT type, firstname, lastname FROM users WHERE id = ?", (author_id,)
                ).fetchone()
                if author["type"] != "User":
                    raise WikiRevisionRouteUnavailable("Wiki author class changed")
                author_firstname = _text(author["firstname"])
                author_lastname = _text(author["lastname"])
                author_name = _text(f"{author_firstname} {author_lastname}")

            created_on = _wiki_timestamp(page["created_on"])
            updated_on = _wiki_timestamp(revision["updated_on"])
            values: list[object] = [
                "wiki-revision-v1", anonymous_id, role_id, group_id, raw_permissions,
                "rest_api_enabled=1", "login_required=0", "user_format=default",
                expected_project_id, project_identifier, project_name, 1, 1,
                project["inherit_members"], expected_wiki_id, "wiki_module=1",
                expected_page_id, expected_wiki_id, page_title, parent_id, parent_title,
                created_on, expected_content_id, expected_page_id, current_version,
                expected_row_id, expected_content_id, expected_page_id,
                expected_version, text, "",
                author_id, comments, updated_on, author_id, author_firstname,
                author_lastname, author_name, "anonymous_memberships=0",
                "group_anonymous_memberships=0", "wiki_show_hooks=0",
            ]
            if _digest(values) != expected_digest:
                raise WikiRevisionRouteUnavailable("Wiki revision approval is stale")
            if time.monotonic() > deadline or _sqlite_file(database_path) != identity:
                raise WikiRevisionRouteUnavailable("Wiki revision snapshot changed")
            wiki_page: dict[str, object] = {"title": page_title}
            if parent_id is not None:
                wiki_page["parent"] = {"title": parent_title}
            wiki_page["text"] = text
            wiki_page["version"] = expected_version
            if author_id is not None:
                wiki_page["author"] = {"id": author_id, "name": author_name}
            wiki_page["comments"] = comments
            wiki_page["project"] = {"id": expected_project_id, "name": project_name}
            wiki_page["created_on"] = created_on
            wiki_page["updated_on"] = updated_on
            body = json.dumps({"wiki_page": wiki_page}, ensure_ascii=False,
                              separators=(",", ":")).replace("&", "\\u0026").replace(
                                  "<", "\\u003c").replace(">", "\\u003e").replace(
                                  "\u2028", "\\u2028").replace("\u2029", "\\u2029").encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise WikiRevisionRouteUnavailable("Wiki revision response is oversized")
            return body
    except (OSError, sqlite3.Error, UnicodeError, ProjectRouteUnavailable,
            OverflowError, TypeError, KeyError, IndexError) as exc:
        raise WikiRevisionRouteUnavailable("Wiki revision snapshot is unavailable") from exc
