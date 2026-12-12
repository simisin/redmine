# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a narrow project API response from a read-only live SQLite database."""

from __future__ import annotations

import json
import hashlib
import os
import sqlite3
import stat
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

MAX_PROJECT_JSON_BYTES = 64 * 1024
MAX_FIELD_CHARACTERS = MAX_PROJECT_JSON_BYTES + 1
SQLITE_READ_SECONDS = 0.25


class ProjectRouteUnavailable(ValueError):
    """The Python project response cannot safely replace the Rails response."""


def _owned_file(path: Path) -> tuple[int, int]:
    details = path.lstat()
    if not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid():
        raise ProjectRouteUnavailable("Project database file is not process-owned")
    return details.st_dev, details.st_ino


def _sqlite_file(path: Path) -> tuple[tuple[int, int], ...]:
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ProjectRouteUnavailable("Project database path is not canonical")
    parent = path.parent.lstat()
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid not in (0, os.geteuid())
        or parent.st_mode & 0o022
    ):
        raise ProjectRouteUnavailable("Project database directory is not private")
    descriptor = os.open(
        path,
        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
    )
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid():
            raise ProjectRouteUnavailable("Project database file is not process-owned")
        identity = details.st_dev, details.st_ino
        header = os.read(descriptor, 100)
    finally:
        os.close(descriptor)
    if len(header) != 100 or not header.startswith(b"SQLite format 3\x00"):
        raise ProjectRouteUnavailable("Project database is not SQLite")
    sidecars = tuple(Path(f"{path}{suffix}") for suffix in ("-wal", "-shm"))
    if header[18:20] == b"\x01\x01":
        if any(sidecar.exists() for sidecar in sidecars):
            raise ProjectRouteUnavailable("Unexpected SQLite WAL sidecar")
        return (identity,)
    if header[18:20] == b"\x02\x02":
        try:
            return (identity,) + tuple(_owned_file(sidecar) for sidecar in sidecars)
        except FileNotFoundError as exc:
            raise ProjectRouteUnavailable(
                "SQLite WAL sidecars are unavailable"
            ) from exc
    raise ProjectRouteUnavailable("Project database journal mode is unsupported")


def _timestamp(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 40:
        raise ProjectRouteUnavailable("Project timestamp is invalid")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ProjectRouteUnavailable("Project timestamp is invalid") from exc
    if parsed.microsecond or (
        parsed.tzinfo is not None and parsed.utcoffset() != timedelta(0)
    ):
        raise ProjectRouteUnavailable("Project timestamp precision is unsupported")
    # Redmine stores SQLite timestamps in the Rails process's local time zone.
    return parsed.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _project_json(
    database_path: Path, project_id: int, *, owned: bool,
    expected_version_digest: str | None = None,
) -> bytes:
    """Read one bounded project without making an authorization decision."""
    if type(project_id) is not int or not 0 < project_id <= 2**63 - 1:
        raise ProjectRouteUnavailable("Project ID is invalid")
    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(
            sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)
        ) as database:
            database.execute("PRAGMA query_only = ON")
            database.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            database.row_factory = sqlite3.Row
            if database.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete",
                "persist",
                "truncate",
                "wal",
            }:
                raise ProjectRouteUnavailable(
                    "Project database journal mode is unsupported"
                )
            if owned:
                database.execute("BEGIN")
                if database.execute(
                    "SELECT 1 FROM custom_fields WHERE type = ? LIMIT 1",
                    ("ProjectCustomField",),
                ).fetchone():
                    raise ProjectRouteUnavailable("Project custom fields require Rails")
            owner_columns = (
                ", parent_id, default_version_id, default_assigned_to_id"
                if owned else ""
            )
            row = database.execute(
                "SELECT id, substr(name, 1, ?) AS name, "
                "substr(identifier, 1, ?) AS identifier, "
                "substr(description, 1, ?) AS description, "
                "substr(homepage, 1, ?) AS homepage, status, is_public, "
                "inherit_members, substr(created_on, 1, 41) AS created_on, "
                "substr(updated_on, 1, 41) AS updated_on "
                + owner_columns + " "
                "FROM projects WHERE id = ?",
                (MAX_FIELD_CHARACTERS,) * 4 + (project_id,),
            ).fetchone()
            version = None
            if owned and row is not None and row["default_version_id"] is not None:
                version_id = row["default_version_id"]
                if (
                    type(version_id) is not int or not 0 < version_id <= 2**63 - 1
                    or expected_version_digest is None
                ):
                    raise ProjectRouteUnavailable("Project version approval is missing")
                shape = database.execute(
                    "SELECT typeof(project_id), typeof(name), "
                    "length(CAST(name AS BLOB)) FROM versions WHERE id = ?",
                    (version_id,),
                ).fetchone()
                if shape is None or tuple(shape)[:2] != ("integer", "text") or (
                    type(shape[2]) is not int or not 0 < shape[2] <= 4096
                ):
                    raise ProjectRouteUnavailable("Project version shape changed")
                version = database.execute(
                    "SELECT id, project_id, substr(name, 1, 4097) AS name "
                    "FROM versions WHERE id = ?", (version_id,),
                ).fetchone()
        if row is None:
            raise ProjectRouteUnavailable("Project is absent")
        if _sqlite_file(database_path) != identity:
            raise ProjectRouteUnavailable("Project database changed during read")
        if (
            type(row["id"]) is not int
            or row["id"] != project_id
            or type(row["status"]) is not int
            or row["is_public"] not in (0, 1)
            or row["inherit_members"] not in (0, 1)
        ):
            raise ProjectRouteUnavailable("Project scalar values are invalid")
        if owned and (
            row["status"] != 1
            or row["is_public"] != 1
            or any(
                row[column] is not None
                for column in (
                    "parent_id", "default_assigned_to_id"
                )
            )
        ):
            raise ProjectRouteUnavailable("Project requires Rails rendering")
        if owned and row["default_version_id"] is None and expected_version_digest is not None:
            raise ProjectRouteUnavailable("Project version approval changed")
        if version is not None:
            version_name = version["name"]
            if (
                type(version["id"]) is not int
                or version["id"] != row["default_version_id"]
                or type(version["project_id"]) is not int
                or version["project_id"] != project_id
                or type(version_name) is not str
                or not version_name
                or len(version_name.encode("utf-8")) > 4096
            ):
                raise ProjectRouteUnavailable("Project version changed")
            values = ("project-version-v1", str(project_id), str(version["id"]), version_name)
            digest = hashlib.sha256(
                b"".join(
                    str(len(value.encode("utf-8"))).encode("ascii") + b":" + value.encode("utf-8")
                    for value in values
                )
            ).hexdigest()
            if digest != expected_version_digest:
                raise ProjectRouteUnavailable("Project version approval changed")
        fields = {}
        for name in ("name", "identifier", "description", "homepage"):
            value = row[name]
            if value is not None and (
                not isinstance(value, str)
                or len(value) >= MAX_FIELD_CHARACTERS
                or len(value.encode("utf-8")) > MAX_PROJECT_JSON_BYTES
            ):
                raise ProjectRouteUnavailable("Project text is unsupported")
            fields[name] = value
        if fields["name"] is None or fields["identifier"] is None:
            raise ProjectRouteUnavailable("Project identity is missing")
        payload = {
            "project": {
                "id": row["id"],
                "name": fields["name"],
                "identifier": fields["identifier"],
                "description": fields["description"],
                "homepage": fields["homepage"],
                "status": row["status"],
                "is_public": bool(row["is_public"]),
                "inherit_members": bool(row["inherit_members"]),
                **({"default_version": {"id": version["id"], "name": version["name"]}}
                   if version is not None else {}),
                "created_on": _timestamp(row["created_on"]),
                "updated_on": _timestamp(row["updated_on"]),
            }
        }
        serialized = json.dumps(
            payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        if owned:
            for character, escape in (
                ("&", "\\u0026"),
                ("<", "\\u003c"),
                (">", "\\u003e"),
                ("\u2028", "\\u2028"),
                ("\u2029", "\\u2029"),
            ):
                serialized = serialized.replace(character, escape)
        result = serialized.encode("utf-8")
        if len(result) > MAX_PROJECT_JSON_BYTES:
            raise ProjectRouteUnavailable(
                "Project response exceeds the candidate limit"
            )
        return result
    except (OSError, sqlite3.Error, UnicodeError, OverflowError, RuntimeError) as exc:
        raise ProjectRouteUnavailable("Project database is unavailable") from exc


def project_json(database_path: Path, project_id: int) -> bytes:
    """Return a Rails-oracle project scalar candidate."""
    return _project_json(database_path, project_id, owned=False)


def project_owned_json(
    database_path: Path, project_id: int, *, expected_version_digest: str | None = None
) -> bytes:
    """Render an eligible public project after private Rails authorization."""
    return _project_json(
        database_path, project_id, owned=True,
        expected_version_digest=expected_version_digest,
    )


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ProjectRouteUnavailable("Rails project JSON has duplicate keys")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise ProjectRouteUnavailable("Rails project JSON has a nonstandard value")


def project_json_with_oracle(
    database_path: Path, project_id: int, oracle_body: bytes
) -> bytes:
    """Preserve Rails-owned fields while rebuilding verified scalar fields in Python."""
    if len(oracle_body) > MAX_PROJECT_JSON_BYTES:
        raise ProjectRouteUnavailable("Rails project JSON exceeds the candidate limit")
    try:
        oracle = json.loads(
            oracle_body,
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
        candidate = json.loads(project_json(database_path, project_id))
    except (ValueError, UnicodeError, RecursionError, TypeError) as exc:
        raise ProjectRouteUnavailable("Rails project JSON is unavailable") from exc
    if (
        not isinstance(oracle, dict)
        or not isinstance(oracle.get("project"), dict)
        or not isinstance(candidate, dict)
    ):
        raise ProjectRouteUnavailable("Rails project object is unavailable")
    project = oracle["project"]
    scalars = candidate["project"]
    if any(
        key not in project
        or type(project[key]) is not type(value)
        or project[key] != value
        for key, value in scalars.items()
    ):
        raise ProjectRouteUnavailable("Rails project scalar values differ")
    oracle["project"] = {key: scalars.get(key, value) for key, value in project.items()}
    rebuilt = json.dumps(oracle, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    if len(rebuilt) > MAX_PROJECT_JSON_BYTES:
        raise ProjectRouteUnavailable("Python project JSON exceeds the candidate limit")
    return rebuilt
