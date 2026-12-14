# SPDX-License-Identifier: GPL-2.0-or-later
"""Render one Rails-approved anonymous public project XML response."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp
from python_projects_xml_route import _element, _positive_id, _text

MAX_TEXT_BYTES = 4096
MAX_BODY_BYTES = 64 * 1024
MAX_ROLE_PERMISSION_BYTES = 16_384
SQLITE_READ_SECONDS = 0.25
MAX_DATABASE_BYTES = 128 * 1024 * 1024
MAX_SIDECAR_BYTES = 32 * 1024 * 1024
APPROVAL_PREFIX = b"redmine.project.detail.xml.approval.v1\x00"
DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


class ProjectDetailXmlUnavailable(ValueError):
    """The project detail cannot safely replace the Rails response."""


def _file_fingerprint(path: Path, limit: int, deadline: float) -> tuple[object, ...]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid()
            or before.st_size > limit
        ):
            raise ProjectDetailXmlUnavailable("Database file is not bounded and owned")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            if time.monotonic() > deadline:
                raise ProjectDetailXmlUnavailable("Database fingerprint timed out")
            digest.update(chunk)
        after = os.fstat(descriptor)
        def metadata(value):
            return (value.st_dev, value.st_ino, value.st_size,
                    value.st_mtime_ns, value.st_ctime_ns)
        if metadata(before) != metadata(after):
            raise ProjectDetailXmlUnavailable("Database file changed during fingerprint")
        return (*metadata(after), digest.digest())
    finally:
        os.close(descriptor)


def _shm_fingerprint(path: Path, deadline: float) -> tuple[int, ...]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        before = os.fstat(descriptor)
        after = os.fstat(descriptor)
        current = path.lstat()

        def identity(details):
            return (details.st_dev, details.st_ino, details.st_uid, details.st_gid,
                    details.st_mode & 0o7777, details.st_size)

        if any(
            not stat.S_ISREG(details.st_mode)
            or details.st_uid != os.geteuid()
            or details.st_mode & 0o022
            or not 0 < details.st_size <= MAX_SIDECAR_BYTES
            for details in (before, after, current)
        ) or identity(before) != identity(after) or identity(after) != identity(current):
            raise ProjectDetailXmlUnavailable("SQLite shared memory identity changed")
        if time.monotonic() > deadline:
            raise ProjectDetailXmlUnavailable("SQLite shared memory check timed out")
        return identity(current)
    finally:
        os.close(descriptor)


def _database_fingerprint(path: Path, deadline: float) -> tuple[object, ...]:
    identity = _sqlite_file(path)
    fingerprints = (_file_fingerprint(path, MAX_DATABASE_BYTES, deadline),)
    if len(identity) != 1:
        fingerprints += (
            _file_fingerprint(Path(f"{path}-wal"), MAX_SIDECAR_BYTES, deadline),
            _shm_fingerprint(Path(f"{path}-shm"), deadline),
        )
    if _sqlite_file(path) != identity:
        raise ProjectDetailXmlUnavailable("Database identity changed")
    return identity, fingerprints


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
            raise ProjectDetailXmlUnavailable("Approval field is invalid")
        if len(raw) > 2**32 - 1:
            raise ProjectDetailXmlUnavailable("Approval field is oversized")
        encoded.extend(kind)
        encoded.extend(len(raw).to_bytes(4, "big"))
        encoded.extend(raw)
    return hashlib.sha256(encoded).hexdigest()


def project_detail_xml(
    database_path: Path, *, project_id: int, expected_digest: str,
    expected_host: str,
) -> bytes:
    """Check one bounded read-only snapshot against Rails' approval."""
    try:
        _positive_id(project_id)
        if not isinstance(expected_digest, str) or DIGEST.fullmatch(expected_digest) is None:
            raise ProjectDetailXmlUnavailable("Approval digest is invalid")
        if not isinstance(expected_host, str) or not re.fullmatch(
            r"[a-z0-9.-]+(?::[0-9]{1,5})?", expected_host, re.I,
        ):
            raise ProjectDetailXmlUnavailable("Public host is invalid")
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise ProjectDetailXmlUnavailable("Project XML owner requires UTC")

        deadline = time.monotonic() + SQLITE_READ_SECONDS
        identity = _database_fingerprint(database_path, deadline)
        with closing(sqlite3.connect(
            database_path.as_uri() + "?mode=ro&cache=private",
            uri=True, timeout=SQLITE_READ_SECONDS,
        )) as db:
            db.execute("PRAGMA query_only = ON")
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal",
            }:
                raise ProjectDetailXmlUnavailable("Journal mode is unsupported")
            db.execute("BEGIN")

            settings = db.execute(
                "SELECT name, value, length(CAST(value AS BLOB)) AS size "
                "FROM settings WHERE name IN ('rest_api_enabled', 'login_required') LIMIT 3"
            ).fetchall()
            policy = {}
            for row in settings:
                if row["name"] in policy or row["size"] is None or row["size"] > 16:
                    raise ProjectDetailXmlUnavailable("API setting is ambiguous")
                policy[row["name"]] = row["value"]
            if policy != {"rest_api_enabled": "1", "login_required": "0"}:
                raise ProjectDetailXmlUnavailable("API policy changed")

            anonymous = db.execute(
                "SELECT id, status FROM users WHERE type = 'AnonymousUser' "
                "AND lastname = 'Anonymous' LIMIT 2"
            ).fetchall()
            roles = db.execute(
                "SELECT id, permissions, length(CAST(permissions AS BLOB)) AS size "
                "FROM roles WHERE builtin = 2 LIMIT 2"
            ).fetchall()
            groups = db.execute(
                "SELECT id FROM users WHERE type = 'GroupAnonymous' LIMIT 2"
            ).fetchall()
            if len(anonymous) != 1 or len(roles) != 1 or len(groups) != 1:
                raise ProjectDetailXmlUnavailable("Builtin identity changed")
            anonymous_id = _positive_id(anonymous[0]["id"])
            role_id = _positive_id(roles[0]["id"])
            group_id = _positive_id(groups[0]["id"])
            if type(anonymous[0]["status"]) is not int or anonymous[0]["status"] != 0 or (
                roles[0]["size"] is not None and roles[0]["size"] > MAX_ROLE_PERMISSION_BYTES
            ):
                raise ProjectDetailXmlUnavailable("Builtin policy changed")
            permissions = roles[0]["permissions"]
            if permissions is not None and not isinstance(permissions, str):
                raise ProjectDetailXmlUnavailable("Role permissions are invalid")
            if db.execute(
                "SELECT id FROM members WHERE user_id IN (?, ?) LIMIT 1",
                (anonymous_id, group_id),
            ).fetchone() is not None:
                raise ProjectDetailXmlUnavailable("Anonymous membership changed")
            if db.execute(
                "SELECT id FROM custom_fields WHERE type = 'ProjectCustomField' LIMIT 1"
            ).fetchone() is not None:
                raise ProjectDetailXmlUnavailable("Project custom fields changed")
            if db.execute(
                "SELECT id FROM custom_values WHERE customized_type = 'Project' "
                "AND customized_id = ? LIMIT 1", (project_id,),
            ).fetchone() is not None:
                raise ProjectDetailXmlUnavailable("Project custom values changed")

            fields = (
                "name", "identifier", "description", "homepage", "status", "is_public",
                "inherit_members", "created_on", "updated_on", "parent_id",
                "default_version_id", "default_assigned_to_id",
            )
            sizes = ", ".join(
                f"length(CAST({name} AS BLOB)) AS {name}_bytes" for name in fields
            )
            shape = db.execute(
                f"SELECT {sizes} FROM projects WHERE id = ? LIMIT 1", (project_id,),
            ).fetchone()
            if shape is None or any(
                shape[f"{name}_bytes"] is not None and (
                    type(shape[f"{name}_bytes"]) is not int
                    or shape[f"{name}_bytes"] > (MAX_TEXT_BYTES if name in fields[:4] else 64)
                ) for name in fields
            ):
                raise ProjectDetailXmlUnavailable("Project scalar is oversized")
            row = db.execute(
                "SELECT id, name, identifier, description, homepage, status, "
                "is_public, inherit_members, created_on, updated_on, parent_id, "
                "default_version_id, default_assigned_to_id FROM projects WHERE id = ?",
                (project_id,),
            ).fetchone()
            if row is None or type(row["id"]) is not int or row["id"] != project_id or (
                type(row["status"]) is not int or row["status"] != 1
                or type(row["is_public"]) is not int or row["is_public"] != 1
                or type(row["inherit_members"]) is not int
                or row["inherit_members"] not in (0, 1)
                or any(row[name] is not None for name in (
                    "parent_id", "default_version_id", "default_assigned_to_id",
                ))
            ):
                raise ProjectDetailXmlUnavailable("Project visibility changed")
            name = _text(row["name"], required=True)
            identifier = _text(row["identifier"], required=True)
            description = _text(row["description"])
            homepage = _text(row["homepage"])
            created_on = _timestamp(row["created_on"])
            updated_on = _timestamp(row["updated_on"])
            values = [
                "redmine.project.detail.xml.approval.v1", project_id, expected_host,
                anonymous_id, role_id, group_id, permissions,
                "login_required=0", "rest_api_enabled=1",
                name, identifier, description, homepage, 1, True,
                bool(row["inherit_members"]), created_on, updated_on,
                None, None, None, "anonymous_memberships=0",
                "group_anonymous_memberships=0", "project_custom_fields=0",
                "project_custom_values=0",
            ]
            if _digest(values) != expected_digest:
                raise ProjectDetailXmlUnavailable("Project approval changed")
            parts = ['<?xml version="1.0" encoding="UTF-8"?><project>']
            parts.append(_element("id", str(project_id)))
            for field, value in (
                ("name", name), ("identifier", identifier),
                ("description", description), ("homepage", homepage),
            ):
                parts.append(_element(field, value))
            parts.extend((
                _element("status", "1"), _element("is_public", "true"),
                _element("inherit_members", "true" if row["inherit_members"] else "false"),
                _element("created_on", created_on), _element("updated_on", updated_on),
                "</project>",
            ))
            body = "".join(parts).encode("utf-8")
            if len(body) > MAX_BODY_BYTES:
                raise ProjectDetailXmlUnavailable("Project XML exceeds the limit")
        if _database_fingerprint(database_path, deadline) != identity:
            raise ProjectDetailXmlUnavailable("Project database changed during read")
        return body
    except ProjectDetailXmlUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError,
        OverflowError, RuntimeError, TypeError, ValueError,
    ) as exc:
        raise ProjectDetailXmlUnavailable("Project database is unavailable") from exc
