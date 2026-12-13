# SPDX-License-Identifier: GPL-2.0-or-later
"""Render the Rails-certified empty global search response."""

from pathlib import Path


def empty_search_json(_database: Path) -> bytes:
    """Return the exact empty global search JSON after Rails approval."""
    return b'{"results":[],"total_count":null,"offset":0,"limit":25}'
