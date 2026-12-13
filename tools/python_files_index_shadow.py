# SPDX-License-Identifier: GPL-2.0-or-later
"""Compare a bounded project files page with a Rails-authorized JSON oracle."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from python_project_route import ProjectRouteUnavailable, _sqlite_file, _timestamp

MAX_FILES = 25
MAX_ORACLE_BYTES = 64 * 1024
READ_SECONDS = 0.5
MAX_ID = 2**63 - 1
MAX_TEXT_BYTES = 4096
FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.zip\Z")
DIGEST = re.compile(r"(?:[0-9a-f]{32}|[0-9a-f]{40}|[0-9a-f]{64})\Z")
HOST = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\Z"
)
APPROVAL_PREFIX = "X-Redmine-Python-Files-Index-"
APPROVAL_FIELDS = {
    "Preflight", "IDs", "Count", "Project-ID", "Anonymous-ID", "Role-ID",
    "Origin", "Digest",
}


class FilesIndexShadowUnavailable(ValueError):
    """The narrow Python projection cannot reproduce this Rails page."""


def _positive_id(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise FilesIndexShadowUnavailable("File identifier is invalid")
    return value


def _nonnegative_int(value: object) -> int:
    if type(value) is not int or not 0 <= value <= MAX_ID:
        raise FilesIndexShadowUnavailable("File integer is unsupported")
    return value


def _text(row: sqlite3.Row, name: str, limit: int, *, required: bool = False) -> str | None:
    kind, size, value = row[f"{name}_type"], row[f"{name}_bytes"], row[name]
    if kind == "null" and size is None and value is None and not required:
        return None
    if (
        kind != "text" or type(size) is not int or size > limit
        or type(value) is not str or len(value.encode("utf-8")) != size
        or (required and not value)
    ):
        raise FilesIndexShadowUnavailable("File text shape is unsupported")
    return value


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise FilesIndexShadowUnavailable("Oracle JSON contains duplicate keys")
        result[key] = value
    return result


def _reject_number(_value: str) -> None:
    raise FilesIndexShadowUnavailable("Oracle JSON number is unsupported")


def _bounded_integer(value: str) -> int:
    if len(value) > 19:
        raise FilesIndexShadowUnavailable("Oracle JSON integer is too large")
    return int(value)


def _oracle_ids(body: bytes) -> list[int]:
    if type(body) is not bytes or len(body) > MAX_ORACLE_BYTES:
        raise FilesIndexShadowUnavailable("Oracle JSON size is unsupported")
    oracle = json.loads(
        body, object_pairs_hook=_unique_object, parse_int=_bounded_integer,
        parse_float=_reject_number, parse_constant=_reject_number,
    )
    if type(oracle) is not dict or set(oracle) != {"files"}:
        raise FilesIndexShadowUnavailable("Oracle metadata is unsupported")
    files = oracle["files"]
    if type(files) is not list or len(files) > MAX_FILES:
        raise FilesIndexShadowUnavailable("Oracle file count is unsupported")
    ids: list[int] = []
    for item in files:
        if type(item) is not dict:
            raise FilesIndexShadowUnavailable("Oracle file is invalid")
        ids.append(_positive_id(item.get("id")))
    if len(ids) != len(set(ids)):
        raise FilesIndexShadowUnavailable("Oracle file IDs are duplicated")
    return ids


def _origin(value: str) -> str:
    if type(value) is not str or len(value) > 256 or not value.isascii():
        raise FilesIndexShadowUnavailable("Trusted origin is invalid")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise FilesIndexShadowUnavailable("Trusted origin is invalid") from exc
    host = parsed.hostname or ""
    if (
        parsed.scheme not in {"http", "https"} or not parsed.netloc
        or parsed.path or parsed.query or parsed.fragment or parsed.username is not None
        or parsed.password is not None or not HOST.fullmatch(host)
        or parsed.netloc != host + (f":{port}" if port is not None else "")
    ):
        raise FilesIndexShadowUnavailable("Trusted origin is invalid")
    if port is not None and not 0 < port <= 65535:
        raise FilesIndexShadowUnavailable("Trusted origin port is invalid")
    if value != f"{parsed.scheme}://{parsed.netloc}":
        raise FilesIndexShadowUnavailable("Trusted origin is not canonical")
    return value


def _json_bytes(files: list[dict[str, object]]) -> bytes:
    rendered = json.dumps(
        {"files": files}, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
    )
    for character, escape in (
        ("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
        ("\u2028", "\\u2028"), ("\u2029", "\\u2029"),
    ):
        rendered = rendered.replace(character, escape)
    body = rendered.encode("utf-8")
    if len(body) > MAX_ORACLE_BYTES:
        raise FilesIndexShadowUnavailable("Python file JSON exceeds the limit")
    return body


def _project_is_supported(db: sqlite3.Connection, project_id: int) -> None:
    rows = db.execute(
        "SELECT id, status, is_public, parent_id, typeof(status), typeof(is_public), "
        "typeof(parent_id) FROM projects WHERE id = ? LIMIT 2", (project_id,),
    ).fetchall()
    if len(rows) != 1 or tuple(rows[0]) != (
        project_id, 1, 1, None, "integer", "integer", "null",
    ):
        raise FilesIndexShadowUnavailable("Files project is unsupported")
    if db.execute(
        "SELECT 1 FROM enabled_modules WHERE project_id = ? AND name = 'files' LIMIT 1",
        (project_id,),
    ).fetchone() is None:
        raise FilesIndexShadowUnavailable("Files module is disabled")
    if db.execute(
        "SELECT 1 FROM attachments AS a JOIN versions AS v ON v.id = a.container_id "
        "WHERE a.container_type = 'Version' AND v.project_id = ? LIMIT 1",
        (project_id,),
    ).fetchone() is not None:
        raise FilesIndexShadowUnavailable("Version attachments are unsupported")


def _author(db: sqlite3.Connection, author_id: int) -> dict[str, object]:
    rows = db.execute(
        "SELECT id, substr(type, 1, 33) AS type, status, "
        "substr(firstname, 1, 4097) AS firstname, "
        "substr(lastname, 1, 4097) AS lastname, "
        "typeof(type) AS type_type, length(CAST(type AS BLOB)) AS type_bytes, "
        "typeof(firstname) AS firstname_type, length(CAST(firstname AS BLOB)) AS firstname_bytes, "
        "typeof(lastname) AS lastname_type, length(CAST(lastname AS BLOB)) AS lastname_bytes, "
        "typeof(status) AS status_type FROM users WHERE id = ? LIMIT 2",
        (author_id,),
    ).fetchall()
    if len(rows) != 1 or rows[0]["id"] != author_id:
        raise FilesIndexShadowUnavailable("File author changed")
    row = rows[0]
    if (
        _text(row, "type", 32, required=True) != "User"
        or row["status_type"] != "integer" or row["status"] != 1
    ):
        raise FilesIndexShadowUnavailable("File author is unsupported")
    first = _text(row, "firstname", MAX_TEXT_BYTES, required=True)
    last = _text(row, "lastname", MAX_TEXT_BYTES, required=True)
    return {"id": author_id, "name": f"{first} {last}"}


def _files(db: sqlite3.Connection, project_id: int, origin: str) -> tuple[list[int], list[dict[str, object]]]:
    rows = db.execute(
        "SELECT id, container_id, substr(filename, 1, 129) AS filename, filesize, "
        "substr(content_type, 1, 65) AS content_type, "
        "substr(description, 1, 4097) AS description, "
        "substr(digest, 1, 65) AS digest, downloads, author_id, "
        "substr(created_on, 1, 41) AS created_on, "
        "typeof(container_id) AS container_id_type, "
        "typeof(filename) AS filename_type, length(CAST(filename AS BLOB)) AS filename_bytes, "
        "typeof(filesize) AS filesize_type, "
        "typeof(content_type) AS content_type_type, "
        "length(CAST(content_type AS BLOB)) AS content_type_bytes, "
        "typeof(description) AS description_type, "
        "length(CAST(description AS BLOB)) AS description_bytes, "
        "typeof(digest) AS digest_type, length(CAST(digest AS BLOB)) AS digest_bytes, "
        "typeof(downloads) AS downloads_type, typeof(author_id) AS author_id_type, "
        "typeof(created_on) AS created_on_type, "
        "length(CAST(created_on AS BLOB)) AS created_on_bytes "
        "FROM attachments WHERE container_type = 'Project' AND container_id = ? "
        "ORDER BY filename COLLATE BINARY ASC, id ASC LIMIT ?",
        (project_id, MAX_FILES + 1),
    ).fetchall()
    if len(rows) > MAX_FILES:
        raise FilesIndexShadowUnavailable("File count exceeds the limit")
    ids: list[int] = []
    files: list[dict[str, object]] = []
    seen_names: set[str] = set()
    for row in rows:
        identifier = _positive_id(row["id"])
        if row["container_id_type"] != "integer" or row["container_id"] != project_id:
            raise FilesIndexShadowUnavailable("File project changed")
        filename = _text(row, "filename", 128, required=True)
        if not FILENAME.fullmatch(filename) or filename in seen_names:
            raise FilesIndexShadowUnavailable("File name or order is unsupported")
        seen_names.add(filename)
        if (
            row["filesize_type"] != "integer"
            or row["downloads_type"] != "integer"
            or row["author_id_type"] != "integer"
        ):
            raise FilesIndexShadowUnavailable("File numeric shape is unsupported")
        filesize = _nonnegative_int(row["filesize"])
        downloads = _nonnegative_int(row["downloads"])
        author_id = _positive_id(row["author_id"])
        content_type = _text(row, "content_type", 64, required=True)
        if content_type not in {"application/octet-stream", "application/zip"}:
            raise FilesIndexShadowUnavailable("File content type is unsupported")
        description = _text(row, "description", MAX_TEXT_BYTES)
        digest = _text(row, "digest", 64, required=True)
        if not DIGEST.fullmatch(digest):
            raise FilesIndexShadowUnavailable("File digest is unsupported")
        created_on = _text(row, "created_on", 40, required=True)
        rendered_time = _timestamp(created_on)
        if rendered_time is None:
            raise FilesIndexShadowUnavailable("File timestamp is unsupported")
        files.append({
            "id": identifier,
            "filename": filename,
            "filesize": filesize,
            "content_type": content_type,
            "description": description,
            "content_url": f"{origin}/attachments/download/{identifier}/{filename}",
            "author": _author(db, author_id),
            "created_on": rendered_time,
            "digest": digest,
            "downloads": downloads,
        })
        ids.append(identifier)
    return ids, files


def files_index_shadow_json(
    database_path: Path, project_id: int, trusted_origin: str, oracle_body: bytes,
) -> bytes:
    """Rebuild one Rails-selected page; never use this function to authorize serving."""
    try:
        expected_ids = _oracle_ids(oracle_body)
        project_id = _positive_id(project_id)
        origin = _origin(trusted_origin)
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise FilesIndexShadowUnavailable("Files shadow requires UTC")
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
                raise FilesIndexShadowUnavailable("SQLite journal mode is unsupported")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            _project_is_supported(db, project_id)
            ids, files = _files(db, project_id, origin)
            if ids != expected_ids:
                raise FilesIndexShadowUnavailable("Approved file selection changed")
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise FilesIndexShadowUnavailable("Files database changed during read")
        if _sqlite_file(database_path) != identity:
            raise FilesIndexShadowUnavailable("Files database changed during read")
        candidate = _json_bytes(files)
        if candidate != oracle_body:
            raise FilesIndexShadowUnavailable("Python files differ from Rails")
        return candidate
    except FilesIndexShadowUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError, OverflowError,
        RuntimeError, json.JSONDecodeError, TypeError, ValueError, RecursionError,
    ) as exc:
        raise FilesIndexShadowUnavailable("Files shadow is unavailable") from exc


def _approval(approval: dict[str, str], project_id: int, trusted_origin: str) -> tuple[list[int], int, int, str]:
    if type(approval) is not dict or set(approval) != {
        APPROVAL_PREFIX + field for field in APPROVAL_FIELDS
    } or any(type(value) is not str or not value.isascii() for value in approval.values()):
        raise FilesIndexShadowUnavailable("Files approval headers are invalid")
    fields = {field: approval[APPROVAL_PREFIX + field] for field in APPROVAL_FIELDS}
    if fields["Preflight"] != "approved" or fields["Origin"] != trusted_origin:
        raise FilesIndexShadowUnavailable("Files approval origin is invalid")
    if fields["Project-ID"] != str(project_id) or not re.fullmatch(r"[0-9]{1,2}", fields["Count"]):
        raise FilesIndexShadowUnavailable("Files approval project or count is invalid")
    count = int(fields["Count"])
    if count > MAX_FILES or fields["Count"] != str(count):
        raise FilesIndexShadowUnavailable("Files approval count is invalid")
    ids_raw = fields["IDs"].split(",") if fields["IDs"] else []
    if len(ids_raw) != count or any(
        not re.fullmatch(r"[1-9][0-9]{0,18}", value) for value in ids_raw
    ):
        raise FilesIndexShadowUnavailable("Files approval IDs are invalid")
    ids = [_positive_id(int(value)) for value in ids_raw]
    if ids != list(dict.fromkeys(ids)) or fields["IDs"] != ",".join(map(str, ids)):
        raise FilesIndexShadowUnavailable("Files approval IDs are duplicated")
    principals: list[int] = []
    for field in ("Anonymous-ID", "Role-ID"):
        value = fields[field]
        if not re.fullmatch(r"[1-9][0-9]{0,18}", value):
            raise FilesIndexShadowUnavailable("Files approval principal is invalid")
        principals.append(_positive_id(int(value)))
        if value != str(principals[-1]):
            raise FilesIndexShadowUnavailable("Files approval principal is not canonical")
    digest = fields["Digest"]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise FilesIndexShadowUnavailable("Files approval digest is invalid")
    return ids, principals[0], principals[1], digest


def _certified_policy(db: sqlite3.Connection, project_id: int, anonymous_id: int, role_id: int) -> list[object]:
    _project_is_supported(db, project_id)
    if db.execute(
        "SELECT 1 FROM versions WHERE project_id = ? LIMIT 1", (project_id,),
    ).fetchone() is not None:
        raise FilesIndexShadowUnavailable("Files project has versions")
    modules = db.execute(
        "SELECT id, typeof(id) AS id_type FROM enabled_modules "
        "WHERE project_id = ? AND name = 'files' LIMIT 2", (project_id,),
    ).fetchall()
    if len(modules) != 1 or modules[0]["id_type"] != "integer":
        raise FilesIndexShadowUnavailable("Files module is ambiguous")
    module_id = _positive_id(modules[0]["id"])

    anonymous = db.execute(
        "SELECT id, substr(type, 1, 33) AS type, status, "
        "substr(lastname, 1, 33) AS lastname, typeof(type) AS type_type, "
        "length(CAST(type AS BLOB)) AS type_bytes, "
        "typeof(status) AS status_type, typeof(lastname) AS lastname_type, "
        "length(CAST(lastname AS BLOB)) AS lastname_bytes "
        "FROM users WHERE id = ? LIMIT 2", (anonymous_id,),
    ).fetchall()
    if len(anonymous) != 1 or tuple(anonymous[0][name] for name in (
        "id", "type", "status", "lastname", "type_type", "type_bytes",
        "status_type", "lastname_type", "lastname_bytes",
    )) != (anonymous_id, "AnonymousUser", 0, "Anonymous", "text", 13, "integer", "text", 9):
        raise FilesIndexShadowUnavailable("Anonymous principal changed")
    unique_anonymous = db.execute(
        "SELECT id, substr(lastname, 1, 33) AS lastname, "
        "length(CAST(lastname AS BLOB)) AS lastname_bytes "
        "FROM users WHERE type = 'AnonymousUser' LIMIT 2",
    ).fetchall()
    if [tuple(row) for row in unique_anonymous] != [(anonymous_id, "Anonymous", 9)]:
        raise FilesIndexShadowUnavailable("Anonymous principal is ambiguous")

    roles = db.execute(
        "SELECT id, builtin, substr(permissions, 1, 16385) AS permissions, "
        "substr(settings, 1, 16385) AS settings, "
        "substr(issues_visibility, 1, 33) AS issues_visibility, "
        "substr(time_entries_visibility, 1, 33) AS time_entries_visibility, "
        "typeof(builtin) AS builtin_type, "
        "typeof(permissions) AS permissions_type, "
        "length(CAST(permissions AS BLOB)) AS permissions_bytes, "
        "typeof(settings) AS settings_type, length(CAST(settings AS BLOB)) AS settings_bytes, "
        "typeof(issues_visibility) AS issues_visibility_type, "
        "length(CAST(issues_visibility AS BLOB)) AS issues_visibility_bytes, "
        "typeof(time_entries_visibility) AS time_entries_visibility_type, "
        "length(CAST(time_entries_visibility AS BLOB)) AS time_entries_visibility_bytes "
        "FROM roles WHERE id = ? LIMIT 2", (role_id,),
    ).fetchall()
    if len(roles) != 1 or roles[0]["id"] != role_id or roles[0]["builtin_type"] != "integer" or roles[0]["builtin"] != 2:
        raise FilesIndexShadowUnavailable("Anonymous role changed")
    role = roles[0]
    permissions = _text(role, "permissions", 16_384, required=True)
    settings = _text(role, "settings", 16_384)
    issue_visibility = _text(role, "issues_visibility", 32)
    time_visibility = _text(role, "time_entries_visibility", 32)
    if [row[0] for row in db.execute("SELECT id FROM roles WHERE builtin = 2 LIMIT 2")] != [role_id]:
        raise FilesIndexShadowUnavailable("Anonymous role is ambiguous")
    if db.execute(
        "SELECT 1 FROM members JOIN users ON users.id = members.user_id "
        "WHERE users.type IN ('AnonymousUser', 'GroupAnonymous') LIMIT 1",
    ).fetchone() is not None:
        raise FilesIndexShadowUnavailable("Anonymous membership changed")

    settings_rows = db.execute(
        "SELECT name, substr(value, 1, 4097) AS value, typeof(value) AS value_type, "
        "length(CAST(value AS BLOB)) AS value_bytes FROM settings "
        "WHERE name IN ('login_required', 'rest_api_enabled', 'user_format') "
        "ORDER BY name LIMIT 4",
    ).fetchall()
    if len(settings_rows) > 3 or len({row["name"] for row in settings_rows}) != len(settings_rows):
        raise FilesIndexShadowUnavailable("Files settings are ambiguous")
    setting_values = {
        row["name"]: _text(row, "value", 4096) for row in settings_rows
    }
    if (
        setting_values.get("login_required") not in {None, "0"}
        or setting_values.get("rest_api_enabled") != "1"
        or setting_values.get("user_format") not in {None, "firstname_lastname"}
    ):
        raise FilesIndexShadowUnavailable("Files settings changed")
    return [
        anonymous_id, 0, "Anonymous", role_id, permissions, settings,
        issue_visibility, time_visibility,
        setting_values.get("login_required"), setting_values.get("rest_api_enabled"),
        setting_values.get("user_format"), project_id, 1, 1, module_id,
    ]


def _certified_digest(values: list[object]) -> str:
    encoded = bytearray()
    for value in values:
        if value is None:
            encoded.extend(b"N:")
        elif type(value) is int and value >= 0:
            encoded.extend(f"I{value}:".encode("ascii"))
        elif type(value) is str:
            part = value.encode("utf-8")
            encoded.extend(f"S{len(part)}:".encode("ascii") + part)
        else:
            raise FilesIndexShadowUnavailable("Files approval field is invalid")
    return hashlib.sha256(encoded).hexdigest()


def files_index_certified_json(
    database_path: Path, project_id: int, trusted_origin: str, approval: dict[str, str],
) -> bytes:
    """Verify a private Rails approval against one read-only snapshot; never authorize serving."""
    try:
        project_id = _positive_id(project_id)
        origin = _origin(trusted_origin)
        ids, anonymous_id, role_id, expected_digest = _approval(approval, project_id, origin)
        if os.environ.get("TZ") != "UTC" or time.timezone != 0:
            raise FilesIndexShadowUnavailable("Files certification requires UTC")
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
                raise FilesIndexShadowUnavailable("SQLite journal mode is unsupported")
            before_version = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            policy_values = _certified_policy(db, project_id, anonymous_id, role_id)
            actual_ids, files = _files(db, project_id, origin)
            if actual_ids != ids:
                raise FilesIndexShadowUnavailable("Approved file selection changed")
            values: list[object] = ["files-index-v1", *policy_values, origin, len(files)]
            for file in files:
                author = file["author"]
                values.extend([
                    file["id"], file["filename"], file["filesize"],
                    file["content_type"], file["description"], file["content_url"],
                    author["id"], author["name"], file["created_on"],
                    file["digest"], file["downloads"],
                ])
            if _certified_digest(values) != expected_digest:
                raise FilesIndexShadowUnavailable("Approved files changed")
            body = _json_bytes(files)
            db.rollback()
            if db.execute("PRAGMA data_version").fetchone()[0] != before_version:
                raise FilesIndexShadowUnavailable("Files database changed during certification")
        if _sqlite_file(database_path) != identity:
            raise FilesIndexShadowUnavailable("Files database changed during certification")
        return body
    except FilesIndexShadowUnavailable:
        raise
    except (
        ProjectRouteUnavailable, OSError, sqlite3.Error, UnicodeError, OverflowError,
        RuntimeError, TypeError, ValueError, RecursionError,
    ) as exc:
        raise FilesIndexShadowUnavailable("Files certification is unavailable") from exc
