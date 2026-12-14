# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one Rails-approved public project Versions XML index."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_news_detail_xml_route import (
    NewsDetailXmlUnavailable,
    _attribute,
    _element,
    _text,
)
from python_project_news_index_xml_route import (
    ProjectNewsIndexXmlUnavailable,
    _secure_fingerprint,
)
from python_versions_route import VersionsRouteUnavailable, _date, _time

MAX_BODY_BYTES = 64 * 1024
MAX_ROWS = 25
MAX_TEXT_BYTES = 4096
MAX_ROLE_BYTES = 16_384
READ_SECONDS = 0.25
APPROVAL_PREFIX = b"redmine.versions.index.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
IDENTIFIER = re.compile(r"(?![0-9]+\Z)[a-z0-9_-]{1,100}\Z", re.ASCII)
HOST = re.compile(r"[a-z0-9.-]+(?::[0-9]{1,5})?\Z", re.I | re.ASCII)


class ProjectVersionsIndexXmlUnavailable(ValueError):
    """The request must use the ordinary Rails route."""


def _id(value: object) -> int:
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise ProjectVersionsIndexXmlUnavailable("Identifier is invalid")
    return value


def _bounded_text(value: object, limit: int, *, required: bool = False) -> str | None:
    try:
        return _text(value, limit, required=required)
    except NewsDetailXmlUnavailable as exc:
        raise ProjectVersionsIndexXmlUnavailable("Text is unsupported") from exc


def _digest(values: list[object]) -> str:
    encoded = bytearray(APPROVAL_PREFIX)
    encoded.extend(len(values).to_bytes(2, "big"))
    for value in values:
        if value is None:
            kind, raw = b"N", b""
        elif type(value) is bool:
            kind, raw = b"B", b"\x01" if value else b"\x00"
        elif type(value) is int and value >= 0:
            kind, raw = b"I", str(value).encode("ascii")
        elif isinstance(value, str):
            kind, raw = b"S", value.encode("utf-8")
        else:
            raise ProjectVersionsIndexXmlUnavailable("Approval field is invalid")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def _open_snapshot(path: Path, deadline: float) -> tuple[sqlite3.Connection, object]:
    identity = _secure_fingerprint(path, deadline)
    db = sqlite3.connect(
        path.as_uri() + "?mode=ro&cache=private", uri=True, timeout=READ_SECONDS,
    )
    try:
        db.execute("PRAGMA query_only = ON")
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
            "delete", "persist", "truncate", "wal",
        }:
            raise ProjectVersionsIndexXmlUnavailable("Journal mode is unsupported")
        db.execute("BEGIN")
    except BaseException:
        db.close()
        raise
    return db, identity


def project_versions_index_xml_builtins_present(database_path: Path) -> bool:
    """Check persisted builtins before the front sends a private marker."""
    try:
        deadline = time.monotonic() + READ_SECONDS
        db, identity = _open_snapshot(database_path, deadline)
        with closing(db):
            anonymous = db.execute(
                "SELECT id, status FROM users WHERE type = 'AnonymousUser' "
                "AND lastname = 'Anonymous' LIMIT 2"
            ).fetchall()
            roles = db.execute(
                "SELECT id FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            valid = (
                len(anonymous) == len(roles) == 1
                and anonymous[0]["status"] == 0
                and _id(anonymous[0]["id"]) > 0
                and _id(roles[0]["id"]) > 0
            )
        return valid and time.monotonic() <= deadline and (
            _secure_fingerprint(database_path, deadline) == identity
        )
    except (
        ProjectNewsIndexXmlUnavailable, ProjectVersionsIndexXmlUnavailable,
        OSError, sqlite3.Error, UnicodeError, OverflowError, RuntimeError,
        TypeError, ValueError,
    ):
        return False


def project_versions_index_xml(
    database_path: Path, *, project_id: int, project_identifier: str,
    expected_digest: str, expected_host: str,
) -> bytes:
    """Verify the complete Rails selection in one bounded read-only snapshot."""
    try:
        _id(project_id)
        if not isinstance(project_identifier, str) or not IDENTIFIER.fullmatch(project_identifier):
            raise ProjectVersionsIndexXmlUnavailable("Project identifier is invalid")
        if not isinstance(expected_digest, str) or not DIGEST.fullmatch(expected_digest):
            raise ProjectVersionsIndexXmlUnavailable("Approval digest is invalid")
        if not isinstance(expected_host, str) or not HOST.fullmatch(expected_host):
            raise ProjectVersionsIndexXmlUnavailable("Public host is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise ProjectVersionsIndexXmlUnavailable("UTC is required")

        deadline = time.monotonic() + READ_SECONDS
        db, identity = _open_snapshot(database_path, deadline)
        with closing(db):
            setting_shapes = db.execute(
                "SELECT name, typeof(value) AS kind, "
                "length(CAST(value AS BLOB)) AS size FROM settings "
                "WHERE name IN ('rest_api_enabled', 'login_required') "
                "ORDER BY name, id LIMIT 3"
            ).fetchall()
            if len(setting_shapes) != 2 or any(
                row["kind"] != "text" or row["size"] is None or row["size"] > 32
                for row in setting_shapes
            ):
                raise ProjectVersionsIndexXmlUnavailable("Settings are unsupported")
            settings_rows = db.execute(
                "SELECT name, substr(value, 1, 33) AS value FROM settings "
                "WHERE name IN ('rest_api_enabled', 'login_required') "
                "ORDER BY name, id LIMIT 3"
            ).fetchall()
            settings = {row["name"]: row["value"] for row in settings_rows}
            if len(settings) != 2 or settings != {
                "login_required": "0", "rest_api_enabled": "1",
            }:
                raise ProjectVersionsIndexXmlUnavailable("Policy settings changed")

            anonymous = db.execute(
                "SELECT id, status FROM users WHERE type = 'AnonymousUser' "
                "AND lastname = 'Anonymous' LIMIT 2"
            ).fetchall()
            groups = db.execute(
                "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
            ).fetchall()
            role_shapes = db.execute(
                "SELECT id, typeof(permissions) AS permissions_kind, "
                "typeof(settings) AS settings_kind, "
                "length(CAST(permissions AS BLOB)) AS permissions_size, "
                "length(CAST(settings AS BLOB)) AS settings_size "
                "FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            if len(anonymous) != 1 or len(groups) > 1 or len(role_shapes) != 1:
                raise ProjectVersionsIndexXmlUnavailable("Anonymous policy changed")
            shape = role_shapes[0]
            if (
                anonymous[0]["status"] != 0
                or shape["permissions_kind"] != "text"
                or shape["permissions_size"] is None
                or shape["permissions_size"] > MAX_ROLE_BYTES
                or shape["settings_kind"] not in ("null", "text")
                or (shape["settings_size"] is not None
                    and shape["settings_size"] > MAX_ROLE_BYTES)
            ):
                raise ProjectVersionsIndexXmlUnavailable("Anonymous role is unsupported")
            anonymous_id = _id(anonymous[0]["id"])
            group_id = _id(groups[0]["id"]) if groups else 0
            role_id = _id(shape["id"])
            role = db.execute(
                "SELECT id, substr(permissions, 1, 16385) AS permissions, "
                "substr(settings, 1, 16385) AS settings "
                "FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchone()
            if role is None or role["id"] != role_id:
                raise ProjectVersionsIndexXmlUnavailable("Anonymous role changed")
            permissions = _bounded_text(role["permissions"], MAX_ROLE_BYTES, required=True)
            role_settings = _bounded_text(role["settings"], MAX_ROLE_BYTES)
            if db.execute(
                "SELECT 1 FROM members WHERE user_id IN (?, ?) LIMIT 1",
                (anonymous_id, group_id),
            ).fetchone():
                raise ProjectVersionsIndexXmlUnavailable("Anonymous membership changed")

            project_shape = db.execute(
                "SELECT length(CAST(identifier AS BLOB)) AS identifier_size, "
                "length(CAST(name AS BLOB)) AS name_size "
                "FROM projects WHERE id = ?", (project_id,),
            ).fetchone()
            if project_shape is None or (
                project_shape["identifier_size"] is None
                or project_shape["identifier_size"] > 100
                or project_shape["name_size"] is None
                or project_shape["name_size"] > MAX_TEXT_BYTES
            ):
                raise ProjectVersionsIndexXmlUnavailable("Project shape changed")
            project = db.execute(
                "SELECT id, substr(identifier, 1, 101) AS identifier, "
                "substr(name, 1, 4097) AS name, status, is_public, parent_id "
                "FROM projects WHERE id = ?", (project_id,),
            ).fetchone()
            if project is None or (
                _id(project["id"]) != project_id
                or project["identifier"] != project_identifier
                or project["status"] != 1 or project["is_public"] != 1
                or project["parent_id"] is not None
            ):
                raise ProjectVersionsIndexXmlUnavailable("Project changed")
            project_name = _bounded_text(project["name"], MAX_TEXT_BYTES, required=True)
            modules = db.execute(
                "SELECT id, name FROM enabled_modules WHERE project_id = ? LIMIT 2",
                (project_id,),
            ).fetchall()
            if len(modules) != 1 or modules[0]["name"] != "issue_tracking":
                raise ProjectVersionsIndexXmlUnavailable("Project modules changed")
            module_id = _id(modules[0]["id"])
            global_versions = db.execute(
                "SELECT id, typeof(sharing) AS sharing_kind, "
                "(sharing = 'none') AS direct FROM versions LIMIT 513"
            ).fetchall()
            if len(global_versions) > 512 or any(
                row["sharing_kind"] != "text" or row["direct"] != 1
                for row in global_versions
            ):
                raise ProjectVersionsIndexXmlUnavailable("Sharing policy changed")
            if db.execute(
                "SELECT 1 FROM custom_fields WHERE type = 'VersionCustomField' LIMIT 1"
            ).fetchone():
                raise ProjectVersionsIndexXmlUnavailable("Version custom fields changed")

            count = db.execute(
                "SELECT COUNT(*) FROM versions WHERE project_id = ?", (project_id,),
            ).fetchone()[0]
            if type(count) is not int or not 0 <= count <= MAX_ROWS:
                raise ProjectVersionsIndexXmlUnavailable("Version count exceeds limit")
            if db.execute(
                "SELECT 1 FROM custom_values WHERE customized_type = 'Version' "
                "AND customized_id IN (SELECT id FROM versions WHERE project_id = ?) LIMIT 1",
                (project_id,),
            ).fetchone():
                raise ProjectVersionsIndexXmlUnavailable("Version custom values changed")
            shapes = db.execute(
                "SELECT id, project_id, "
                "length(CAST(name AS BLOB)) AS name_size, "
                "length(CAST(description AS BLOB)) AS description_size, "
                "length(CAST(status AS BLOB)) AS status_size, "
                "length(CAST(effective_date AS BLOB)) AS date_size, "
                "length(CAST(sharing AS BLOB)) AS sharing_size, "
                "length(CAST(wiki_page_title AS BLOB)) AS wiki_size, "
                "length(CAST(created_on AS BLOB)) AS created_size, "
                "length(CAST(updated_on AS BLOB)) AS updated_size "
                "FROM versions WHERE project_id = ? ORDER BY id LIMIT 26",
                (project_id,),
            ).fetchall()
            if len(shapes) != count or any(
                row[field] is not None and row[field] > limit
                for row in shapes
                for field, limit in (
                    ("name_size", MAX_TEXT_BYTES),
                    ("description_size", MAX_TEXT_BYTES),
                    ("status_size", 32), ("date_size", 10),
                    ("sharing_size", 32), ("wiki_size", MAX_TEXT_BYTES),
                    ("created_size", 42), ("updated_size", 42),
                )
            ):
                raise ProjectVersionsIndexXmlUnavailable("Version shape changed")
            rows = db.execute(
                "SELECT id, project_id, substr(name, 1, 4097) AS name, "
                "substr(description, 1, 4097) AS description, "
                "substr(status, 1, 33) AS status, "
                "substr(effective_date, 1, 11) AS effective_date, "
                "substr(sharing, 1, 33) AS sharing, "
                "substr(wiki_page_title, 1, 4097) AS wiki_page_title, "
                "substr(created_on, 1, 43) AS created_on, "
                "substr(updated_on, 1, 43) AS updated_on "
                "FROM versions WHERE project_id = ? ORDER BY id LIMIT 26",
                (project_id,),
            ).fetchall()
            if len(rows) != count:
                raise ProjectVersionsIndexXmlUnavailable("Version selection changed")
            values: list[object] = [
                "redmine.versions.index.xml.approval.v1", expected_host,
                project_id, project_identifier, project_name, project["status"],
                module_id, anonymous_id, group_id, role_id, permissions,
                role_settings, settings["rest_api_enabled"],
                settings["login_required"], count,
            ]
            parts = [
                '<?xml version="1.0" encoding="UTF-8"?><versions ',
                f'total_count="{count}" type="array">',
            ]
            body_size = sum(len(part.encode("utf-8")) for part in parts)
            previous_id = 0
            for shape, row in zip(shapes, rows, strict=True):
                version_id = _id(row["id"])
                if (
                    version_id <= previous_id or version_id != shape["id"]
                    or row["project_id"] != project_id
                    or shape["project_id"] != project_id
                ):
                    raise ProjectVersionsIndexXmlUnavailable("Version order changed")
                previous_id = version_id
                name = _bounded_text(row["name"], MAX_TEXT_BYTES, required=True)
                description = _bounded_text(row["description"], MAX_TEXT_BYTES)
                status = _bounded_text(row["status"], 32, required=True)
                sharing = _bounded_text(row["sharing"], 32, required=True)
                wiki_title = _bounded_text(row["wiki_page_title"], MAX_TEXT_BYTES)
                if status not in {"open", "locked", "closed"} or sharing != "none":
                    raise ProjectVersionsIndexXmlUnavailable("Version status changed")
                due_date = _date(row["effective_date"])
                created_on = _time(row["created_on"])
                updated_on = _time(row["updated_on"])
                if created_on is None or updated_on is None:
                    raise ProjectVersionsIndexXmlUnavailable("Version timestamp is absent")
                values.extend([
                    version_id, name, description, status, due_date, sharing,
                    wiki_title, created_on, updated_on,
                ])
                fragments = [
                    "<version>", _element("id", str(version_id)),
                    f'<project id="{project_id}" name="{_attribute(project_name)}"/>',
                    _element("name", name), _element("description", description),
                    _element("status", status), _element("due_date", due_date),
                    _element("sharing", sharing),
                    _element("wiki_page_title", wiki_title),
                    _element("created_on", created_on),
                    _element("updated_on", updated_on), "</version>",
                ]
                body_size += sum(len(fragment.encode("utf-8")) for fragment in fragments)
                if body_size > MAX_BODY_BYTES:
                    raise ProjectVersionsIndexXmlUnavailable("XML body exceeds limit")
                parts.extend(fragments)
            parts.append("</versions>")
            body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES or time.monotonic() > deadline:
                raise ProjectVersionsIndexXmlUnavailable("XML body exceeds limit")
            if _digest(values) != expected_digest:
                raise ProjectVersionsIndexXmlUnavailable("Approval changed")
        if _secure_fingerprint(database_path, deadline) != identity:
            raise ProjectVersionsIndexXmlUnavailable("Database changed during read")
        return body
    except ProjectVersionsIndexXmlUnavailable:
        raise
    except (
        NewsDetailXmlUnavailable, ProjectNewsIndexXmlUnavailable,
        VersionsRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise ProjectVersionsIndexXmlUnavailable("Database is unavailable") from exc
