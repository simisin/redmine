# SPDX-License-Identifier: GPL-2.0-or-later
"""Open private, self-contained SQLite snapshots without mutating live files."""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator


class ShadowError(ValueError):
    """A shadow record cannot be compared safely or unambiguously."""


def _readonly_uri(path: Path) -> str:
    return path.resolve(strict=True).as_uri() + "?mode=ro&immutable=1"


@contextmanager
def readonly_snapshot(snapshot_path: Path) -> Iterator[sqlite3.Connection]:
    """Read a self-contained SQLite snapshot without touching a live database."""
    try:
        snapshot_path = snapshot_path.resolve(strict=True)
        snapshot_uri = _readonly_uri(snapshot_path)
    except (FileNotFoundError, OSError) as exc:
        raise ShadowError("SQLite snapshot is unavailable") from exc

    if any(Path(f"{snapshot_path}{suffix}").exists() for suffix in ("-wal", "-shm", "-journal")):
        raise ShadowError("SQLite snapshot must be self-contained")

    try:
        with closing(sqlite3.connect(snapshot_uri, uri=True)) as snapshot:
            snapshot.execute("PRAGMA query_only = ON")
            snapshot.row_factory = sqlite3.Row
            yield snapshot
    except sqlite3.Error as exc:
        raise ShadowError("SQLite snapshot could not be read") from exc
