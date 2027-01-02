# SPDX-License-Identifier: GPL-2.0-or-later
"""Project resource authorization and standalone category, wiki and version reads."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from python_catalog import MAX_ROWS, LoginRequired, _identity, document
from python_core_auth import Caller
from python_core_locale import caller_language, language_settings, principal_label
from python_core_projects import (
    ProjectNotFound, ProjectUnavailable, assignees, permissions_for,
    project_roles, project_row, query_parameters, require_visible, resource_snapshot, timestamp,
)
from python_core_versions import read_versions
from python_tracker_xml_route import _text
from python_trackers_route import _id

RESOURCE_PATH = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/(?P<index>issue_categories|wiki/index|versions)"
    r"|/issue_categories/(?P<category>[0-9]{1,19})|/versions/(?P<version>[0-9]{1,19}))\.(?P<format>json|xml)"
)


def resource_permissions(db: sqlite3.Connection, project: sqlite3.Row, module: str,
                         caller: Caller | None) -> set[str]:
    pid = _id(project["id"])
    enabled = db.execute(
        "SELECT 1 FROM enabled_modules WHERE project_id = ? AND name = ? LIMIT 1", (pid, module),
    ).fetchone()
    if not enabled:
        raise ProjectUnavailable
    require_visible(db, project, caller, permission=None)
    permission = {"wiki": "view_wiki_pages", "news": "view_news", "boards": "view_messages",
                  "documents": "view_documents", "files": "view_files", "issue_tracking": "view_issues"}[module]
    if caller and caller.admin:
        return {permission, "view_wiki_edits", "export_wiki_pages"} if module == "wiki" else {permission}
    granted = permissions_for(project_roles(db, [pid], caller)[pid])
    if caller and caller.scopes is not None:
        granted.intersection_update(caller.scopes)
    if permission not in granted:
        raise ProjectUnavailable if caller else LoginRequired
    return granted


def authorize_resource(db: sqlite3.Connection, project: sqlite3.Row, module: str, caller: Caller | None) -> dict:
    resource_permissions(db, project, module, caller)
    return _identity(project)


def project_wiki(db: sqlite3.Connection, project: sqlite3.Row) -> sqlite3.Row:
    wikis = db.execute("SELECT id, start_page FROM wikis WHERE project_id = ? LIMIT 2", (project["id"],)).fetchall()
    if not wikis:
        raise ProjectNotFound
    if len(wikis) != 1:
        raise ValueError("Ambiguous project wiki")
    return wikis[0]


def _wiki_pages(db: sqlite3.Connection, project: sqlite3.Row, caller: Caller | None) -> list[dict]:
    wiki = project_wiki(db, project)
    identity = authorize_resource(db, project, "wiki", caller)
    return list(wiki_page_rows(db, _id(wiki["id"]), identity).values())


def wiki_page_rows(db: sqlite3.Connection, wiki_id: int, identity: dict) -> dict[int, dict]:
    # Finish the bounded read before validating rows so errors release the SQLite cursor.
    rows = db.execute(
        """
        SELECT p.id, p.title, p.parent_id, parent.title AS parent_title, p.created_on,
               c.version, c.updated_on
        FROM wiki_pages p
        LEFT JOIN wiki_pages parent ON parent.id = p.parent_id AND parent.wiki_id = p.wiki_id
        LEFT JOIN wiki_contents c ON c.page_id = p.id
        WHERE p.wiki_id = ? ORDER BY lower(p.title) LIMIT ?
        """, (wiki_id, MAX_ROWS + 1),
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
    return pages


def issue_resource_access(db: sqlite3.Connection, route: re.Match[str], caller: Caller | None, *,
                          versions: bool = False, write: bool = False) -> tuple:
    key = route["key"]
    detail = route["version"] if versions else route["category"]
    if detail is not None:
        if int(detail) > 2**63 - 1:
            raise ProjectNotFound
        table = "versions" if versions else "issue_categories"
        owner = db.execute(f"SELECT project_id FROM {table} WHERE id = ?", (detail,)).fetchone()
        if not owner:
            raise ProjectNotFound
        key = str(_id(owner["project_id"]))
    return issue_project_access(db, key, caller, versions=versions, write=write)


def issue_project_access(db: sqlite3.Connection, key: str, caller: Caller | None, *,
                         versions: bool, write: bool) -> tuple:
    project = project_row(db, key, caller)
    pid = _id(project["id"])
    modules = {row[0] for row in db.execute(
        "SELECT DISTINCT name FROM enabled_modules WHERE project_id = ? "
        "AND name IN ('issue_tracking', 'time_tracking')", (pid,),
    )}
    if "issue_tracking" not in modules or write and project["status"] != 1:
        raise ProjectUnavailable
    require_visible(db, project, caller, permission=None)
    roles = project_roles(db, [pid], caller)[pid]
    grants = permissions_for(roles)
    if caller and caller.scopes is not None:
        grants.intersection_update(caller.scopes)
    admin = caller is not None and caller.admin
    if not admin and (write or "view_issues" not in grants):
        manager = "manage_versions" if versions else "manage_categories"
        if (versions and not write) or manager not in grants or not any(
            role["builtin"] == 0 and manager in permissions_for([role]) for role in roles
        ):
            raise ProjectUnavailable if caller else LoginRequired
    return project, roles, modules, grants


def _issue_resource(db: sqlite3.Connection, route: re.Match[str], caller: Caller | None,
                    versions: bool, language: bytes) -> list[dict]:
    project, roles, modules, grants = issue_resource_access(db, route, caller, versions=versions)
    if versions:
        admin = caller is not None and caller.admin
        hours = "time_tracking" in modules and (admin or "view_time_entries" in grants)
        return read_versions(db, project["id"], route["version"], caller, roles, hours)
    return categories(db, _identity(project), route["category"], caller, language)


def categories(db: sqlite3.Connection, project: dict, category: str | None,
               caller: Caller | None, language: bytes) -> list[dict]:
    rows = db.execute(
        "SELECT c.id, c.name, c.assigned_to_id, u.type FROM issue_categories c "
        "LEFT JOIN users u ON u.id=c.assigned_to_id WHERE c.project_id = ? "
        "AND (? IS NULL OR c.id = ?) ORDER BY c.name LIMIT ?",
        (project["id"], category, category, MAX_ROWS + 1),
    ).fetchall()
    if len(rows) > MAX_ROWS or (category is not None and len(rows) != 1):
        raise ValueError("Unexpected category count")
    builtin = {row["assigned_to_id"]: row["type"] for row in rows
               if row["type"] in ("AnonymousUser", "GroupAnonymous", "GroupNonMember")}
    ids = {_id(row["assigned_to_id"]) for row in rows if row["assigned_to_id"] is not None}
    names = assignees(db, ids - builtin.keys())
    if builtin:
        settings = caller_language(db, caller.user["id"] if caller else None, language_settings(db))
        for uid, kind in builtin.items():
            names[uid] = {"id": uid, "name": principal_label(settings, language, kind)}
    items = []
    for row in rows:
        item = {"id": _id(row["id"]), "project": project, "name": _text(row["name"], required=True)}
        if row["assigned_to_id"] in names:
            item["assigned_to"] = names[row["assigned_to_id"]]
        items.append(item)
    return items


@dataclass(frozen=True)
class ResourceQuery:
    route: re.Match[str]
    show_count: bool

    @classmethod
    def parse(cls, route: re.Match[str], query: bytes, nometa: bool) -> ResourceQuery:
        counted = route["index"] in ("issue_categories", "versions")
        params = query_parameters(query, {"nometa"} if counted else set())
        return cls(route, counted and not (nometa or params.get("nometa", "").strip()))


def read_resource(path: Path, route: re.Match[str], query: bytes, nometa: bool,
                  credential: tuple[bytes, bytes] | None = None, language: bytes = b"") -> bytes:
    selection = ResourceQuery.parse(route, query, nometa)
    with resource_snapshot(path, credential) as (db, caller):
        return resource_document(db, selection, caller, language)


def resource_document(db, selection: ResourceQuery, caller: Caller | None, language: bytes) -> bytes:
    """Authorize the target project and resolve shared resources in the caller's snapshot."""
    route = selection.route
    fmt = route["format"]
    versions = route["index"] == "versions" or route["version"] is not None
    if route["index"] == "wiki/index":
        items = _wiki_pages(db, project_row(db, route["key"], caller), caller)
        return document("wiki_pages", items, fmt)
    items = _issue_resource(db, route, caller, versions, language)
    if not route["index"]:
        return document("version" if versions else "issue_category", items[0], fmt)
    metadata = {"total_count": len(items)} if selection.show_count else {}
    return document(route["index"], items, fmt, **metadata)
