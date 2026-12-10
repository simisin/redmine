# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a bounded document category API candidate after Rails handled a request."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from python_project_route import ProjectRouteUnavailable, _sqlite_file

MAX_DOCUMENT_CATEGORIES_JSON_BYTES = 64 * 1024
MAX_CATEGORIES = 256
MAX_NAME_BYTES = 4096
MAX_NAME_CHARACTERS = MAX_NAME_BYTES + 1
SQLITE_READ_SECONDS = 0.25


class DocumentCategoriesRouteUnavailable(ValueError):
    """The Python category candidate cannot replace the Rails response."""


def _name(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) >= MAX_NAME_CHARACTERS
        or len(value.encode("utf-8")) > MAX_NAME_BYTES
    ):
        raise DocumentCategoriesRouteUnavailable("Document category name is unsupported")
    return value


def _boolean(value: object) -> bool:
    if type(value) is not int or value not in (0, 1):
        raise DocumentCategoriesRouteUnavailable("Document category boolean is invalid")
    return bool(value)


def document_category_scalars(
    database_path: Path, *, require_no_custom_fields: bool = False
) -> list[dict[str, object]]:
    """Read shared categories, including inactive rows, from guarded SQLite."""
    try:
        identity = _sqlite_file(database_path)
        deadline = time.monotonic() + SQLITE_READ_SECONDS
        uri = database_path.as_uri() + "?mode=ro&cache=private"
        with closing(sqlite3.connect(uri, uri=True, timeout=SQLITE_READ_SECONDS)) as database:
            database.execute("PRAGMA query_only = ON")
            database.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
            database.row_factory = sqlite3.Row
            if database.execute("PRAGMA journal_mode").fetchone()[0] not in {
                "delete", "persist", "truncate", "wal"
            }:
                raise DocumentCategoriesRouteUnavailable(
                    "Document category database journal mode is unsupported"
                )
            database.execute("BEGIN")
            if require_no_custom_fields and database.execute(
                "SELECT 1 FROM custom_fields WHERE type = ? LIMIT 1",
                ("DocumentCategoryCustomField",),
            ).fetchone():
                raise DocumentCategoriesRouteUnavailable(
                    "Document category custom fields require Rails"
                )
            rows = database.execute(
                "SELECT id, position, substr(name, 1, ?) AS name, is_default, active "
                "FROM enumerations WHERE type = ? AND project_id IS NULL "
                "ORDER BY position LIMIT ?",
                (MAX_NAME_CHARACTERS, "DocumentCategory", MAX_CATEGORIES + 1),
            ).fetchall()
        if len(rows) > MAX_CATEGORIES:
            raise DocumentCategoriesRouteUnavailable("Document category count exceeds the limit")
        if _sqlite_file(database_path) != identity:
            raise DocumentCategoriesRouteUnavailable("Document category database changed during read")
        result: list[dict[str, object]] = []
        seen_positions: set[int | None] = set()
        for row in rows:
            identifier = row["id"]
            if type(identifier) is not int or not 0 < identifier <= 2**63 - 1:
                raise DocumentCategoriesRouteUnavailable("Document category ID is invalid")
            if require_no_custom_fields:
                position = row["position"]
                if position is not None and type(position) is not int:
                    raise DocumentCategoriesRouteUnavailable("Document category position is invalid")
                if position in seen_positions:
                    raise DocumentCategoriesRouteUnavailable("Document category ordering is ambiguous")
                seen_positions.add(position)
            result.append(
                {
                    "id": identifier,
                    "name": _name(row["name"]),
                    "is_default": _boolean(row["is_default"]),
                    "active": _boolean(row["active"]),
                }
            )
        return result
    except (
        ProjectRouteUnavailable,
        OSError,
        sqlite3.Error,
        UnicodeError,
        OverflowError,
        RuntimeError,
    ) as exc:
        raise DocumentCategoriesRouteUnavailable("Document category database is unavailable") from exc


def document_categories_json(database_path: Path) -> bytes:
    """Render the core category API body without a Rails JSON oracle."""
    try:
        categories = document_category_scalars(
            database_path, require_no_custom_fields=True
        )
        serialized = json.dumps(
            {"document_categories": categories},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        for character, escape in (
            ("&", "\\u0026"),
            ("<", "\\u003c"),
            (">", "\\u003e"),
            ("\u2028", "\\u2028"),
            ("\u2029", "\\u2029"),
        ):
            serialized = serialized.replace(character, escape)
        body = serialized.encode("utf-8")
    except DocumentCategoriesRouteUnavailable:
        raise
    except (ValueError, UnicodeError, RecursionError, TypeError, OverflowError) as exc:
        raise DocumentCategoriesRouteUnavailable("Python document category JSON is unavailable") from exc
    if len(body) > MAX_DOCUMENT_CATEGORIES_JSON_BYTES:
        raise DocumentCategoriesRouteUnavailable("Python document category JSON exceeds the limit")
    return body


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise DocumentCategoriesRouteUnavailable("Rails document category JSON has duplicate keys")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise DocumentCategoriesRouteUnavailable("Rails document category JSON has a nonstandard value")


def document_categories_json_with_oracle(database_path: Path, oracle_body: bytes) -> bytes:
    """Preserve Rails extensions while rebuilding verified category fields."""
    if len(oracle_body) > MAX_DOCUMENT_CATEGORIES_JSON_BYTES:
        raise DocumentCategoriesRouteUnavailable("Rails document category JSON exceeds the limit")
    try:
        oracle = json.loads(
            oracle_body,
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
        scalars = document_category_scalars(database_path)
    except (ValueError, UnicodeError, RecursionError, TypeError) as exc:
        raise DocumentCategoriesRouteUnavailable("Rails document category JSON is unavailable") from exc
    if not isinstance(oracle, dict) or not isinstance(oracle.get("document_categories"), list):
        raise DocumentCategoriesRouteUnavailable("Rails document category list is unavailable")
    categories = oracle["document_categories"]
    if len(categories) != len(scalars):
        raise DocumentCategoriesRouteUnavailable("Rails document category count differs")
    for actual, expected in zip(categories, scalars, strict=True):
        if not isinstance(actual, dict):
            raise DocumentCategoriesRouteUnavailable("Rails document category entry is invalid")
        for key, value in expected.items():
            if key not in actual or type(actual[key]) is not type(value) or actual[key] != value:
                raise DocumentCategoriesRouteUnavailable("Rails document category values differ")
            actual[key] = value
    try:
        rebuilt = json.dumps(
            oracle, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError, TypeError, OverflowError) as exc:
        raise DocumentCategoriesRouteUnavailable("Python document category JSON is unavailable") from exc
    if len(rebuilt) > MAX_DOCUMENT_CATEGORIES_JSON_BYTES:
        raise DocumentCategoriesRouteUnavailable("Python document category JSON exceeds the limit")
    return rebuilt
