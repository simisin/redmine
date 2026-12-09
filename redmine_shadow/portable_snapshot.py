# SPDX-License-Identifier: GPL-2.0-or-later
"""Read one private, adapter-neutral row exported by the Rails parity tests."""

from __future__ import annotations

import json
import math
import os
import stat
from pathlib import Path

from redmine_shadow.sqlite_snapshot import ShadowError

MAX_SNAPSHOT_BYTES = 1024 * 1024


def _reject_constant(_value: str) -> None:
    raise ValueError("Non-JSON numeric constant")


def portable_projection(
    snapshot_path: Path, table: str, record_id: int, fields: tuple[str, ...]
) -> dict[str, object]:
    """Return the exact scoped row from a private, one-record JSON snapshot."""
    if type(record_id) is not int or record_id <= 0 or table not in {"projects", "issues"}:
        raise ShadowError("Portable snapshot request is invalid")

    path = Path(snapshot_path)
    try:
        parent = path.parent.lstat()
        if (
            not path.is_absolute()
            or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.geteuid()
            or parent.st_mode & 0o077
            or not hasattr(os, "O_NOFOLLOW")
        ):
            raise ShadowError("Portable snapshot is not private")

        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
            details = os.fstat(source.fileno())
            if (
                not stat.S_ISREG(details.st_mode)
                or details.st_uid != os.geteuid()
                or details.st_mode & 0o077
                or details.st_nlink != 1
                or not 1 <= details.st_size <= MAX_SNAPSHOT_BYTES
            ):
                raise ShadowError("Portable snapshot is not private")
            raw = source.read(MAX_SNAPSHOT_BYTES + 1)
        if len(raw) > MAX_SNAPSHOT_BYTES:
            raise ShadowError("Portable snapshot exceeds its limit")
        payload = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise ShadowError("Portable snapshot is unavailable") from exc

    if (
        type(payload) is not dict
        or set(payload) != {"version", "table", "id", "row"}
        or type(payload["version"]) is not int
        or payload["version"] != 1
        or payload["table"] != table
        or type(payload["id"]) is not int
        or payload["id"] != record_id
        or type(payload["row"]) is not dict
        or set(payload["row"]) != set(fields)
    ):
        raise ShadowError("Portable snapshot does not match the requested row")

    row = payload["row"]
    if type(row["id"]) is not int or row["id"] != record_id or any(
        type(value) not in {str, int, float, bool, type(None)}
        or (type(value) is float and not math.isfinite(value))
        for value in row.values()
    ):
        raise ShadowError("Portable snapshot has invalid field types")
    return row
