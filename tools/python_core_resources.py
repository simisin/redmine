# SPDX-License-Identifier: GPL-2.0-or-later
"""Project resource authorization and standalone category, wiki and version reads."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from python_catalog import MAX_ROWS, LoginRequired, _identity, document, public_snapshot
from python_core_projects import (
    ProjectNotFound, ProjectUnavailable, anonymous_roles, assignees, permissions_for,
    project_row, query_parameters, require_public, timestamp,
)
from python_core_versions import read_versions
from python_tracker_xml_route import _text
from python_trackers_route import _id

RESOURCE_PATH = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/(?P<index>issue_categories|wiki/index|versions)"
    r"|/issue_categories/(?P<category>[0-9]{1,19})|/versions/(?P<version>[0-9]{1,19}))\.(?P<format>json|xml)"
)


def resource_permissions(db: sqlite3.Connection, project: sqlite3.Row, module: str) -> set[str]:
    pid = _id(project["id"])
    enabled = db.execute(
        "SELECT 1 FROM enabled_modules WHERE project_id = ? AND name = ? LIMIT 1", (pid, module),
    ).fetchone()
    if not enabled:
        raise ProjectUnavailable
    require_public(project)
    roles = anonymous_roles(db, [pid])[pid]
    granted = permissions_for(roles)
    if module != "issue_tracking":
        permission = {"wiki": "view_wiki_pages", "news": "view_news", "boards": "view_messages",
                      "documents": "view_documents", "files": "view_files"}[module]
        if permission not in granted:
            raise LoginRequired
    elif "view_issues" not in granted and not any(
        role["builtin"] == 0 and "manage_categories" in permissions_for([role]) for role in roles
    ):
        raise LoginRequired
    return granted


def authorize_resource(db: sqlite3.Connection, project: sqlite3.Row, module: str) -> dict:
    resource_permissions(db, project, module)
    return _identity(project)


def project_wiki(db: sqlite3.Connection, project: sqlite3.Row) -> sqlite3.Row:
    wikis = db.execute("SELECT id, start_page FROM wikis WHERE project_id = ? LIMIT 2", (project["id"],)).fetchall()
    if not wikis:
        raise ProjectNotFound
    if len(wikis) != 1:
        raise ValueError("Ambiguous project wiki")
    return wikis[0]


def _wiki_pages(db: sqlite3.Connection, project: sqlite3.Row) -> list[dict]:
    wiki = project_wiki(db, project)
    identity = authorize_resource(db, project, "wiki")
    # Finish the bounded read before validating rows so errors release the SQLite cursor.
    rows = db.execute(
        """
        SELECT p.id, p.title, p.parent_id, parent.title AS parent_title, p.created_on,
               c.version, c.updated_on
        FROM wiki_pages p
        LEFT JOIN wiki_pages parent ON parent.id = p.parent_id AND parent.wiki_id = p.wiki_id
        LEFT JOIN wiki_contents c ON c.page_id = p.id
        WHERE p.wiki_id = ? ORDER BY lower(p.title) LIMIT ?
        """, (_id(wiki["id"]), MAX_ROWS + 1),
    ).fetchall()
    pages = {}
    for row in rows:
        page_id = _id(row["id"])
        if len(pages) >= MAX_ROWS or page_id in pages:
            raise ValueError("Too many pages or duplicate wiki contents")
        page = {"title": _text(row["title"], required=True)}
        if row["parent_id"] is not None:
            page["parent"] = {"title": _text(row["parent_title"], required=True)}
        page.update(version=_id(row["version"]), project=identity,
                    created_on=timestamp(row["created_on"]), updated_on=timestamp(row["updated_on"]))
        pages[page_id] = page
    return list(pages.values())


def _categories(db: sqlite3.Connection, key: str | None, category: str | None) -> list[dict]:
    if category is not None:
        if int(category) > 2**63 - 1:
            raise ProjectNotFound
        owner = db.execute("SELECT project_id FROM issue_categories WHERE id = ?", (category,)).fetchone()
        if not owner:
            raise ProjectNotFound
        key = str(_id(owner["project_id"]))
    if key is None:
        raise ProjectNotFound
    project = authorize_resource(db, project_row(db, key), "issue_tracking")
    rows = db.execute(
        "SELECT id, name, assigned_to_id FROM issue_categories WHERE project_id = ? "
        "AND (? IS NULL OR id = ?) ORDER BY name LIMIT ?",
        (project["id"], category, category, MAX_ROWS + 1),
    ).fetchall()
    if len(rows) > MAX_ROWS or (category is not None and len(rows) != 1):
        raise ValueError("Unexpected category count")
    names = assignees(db, {_id(row["assigned_to_id"]) for row in rows if row["assigned_to_id"] is not None})
    items = []
    for row in rows:
        item = {"id": _id(row["id"]), "project": project, "name": _text(row["name"], required=True)}
        if row["assigned_to_id"] in names:
            item["assigned_to"] = names[row["assigned_to_id"]]
        items.append(item)
    return items


def read_resource(path: Path, route: re.Match[str], query: bytes, nometa: bool) -> bytes:
    fmt = route["format"]
    has_count = route["index"] in ("issue_categories", "versions")
    params = query_parameters(query, {"nometa"} if has_count else set())
    versions = route["index"] == "versions" or route["version"] is not None
    with public_snapshot(path) as db:
        if versions:
            items = read_versions(db, route["key"], route["version"])
        elif route["index"] == "wiki/index":
            items = _wiki_pages(db, project_row(db, route["key"]))
        else:
            items = _categories(db, route["key"], route["category"])
    if route["index"] == "wiki/index":
        return document("wiki_pages", items, fmt)
    if not has_count:
        return document("version" if versions else "issue_category", items[0], fmt)
    metadata = {} if nometa or params.get("nometa", "").strip() else {"total_count": len(items)}
    return document(route["index"], items, fmt, **metadata)
