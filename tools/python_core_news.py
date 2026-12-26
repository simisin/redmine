# SPDX-License-Identifier: GPL-2.0-or-later
"""Redmine news lists and details on a single SQLite snapshot."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from python_catalog import MAX_ROWS, LoginRequired, document
from python_core_auth import Caller
from python_core_attachments import ResolveNames, add_attachments, author_resolver
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, global_permission, pagination, permissions_for,
    project_roles, project_row, project_visibility, query_parameters, resource_snapshot, timestamp,
)
from python_core_resources import authorize_resource, resource_permissions
from python_news_detail_xml_route import _text as _news_text
from python_news_route import MAX_DESCRIPTION_BYTES
from python_tracker_xml_route import _text
from python_trackers_route import _id

NEWS_PATH = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/news|/news(?:/(?P<id>[0-9]{1,19}))?)"
    r"\.(?P<format>json|xml)"
)
LIST_PARAMS = {"project_id", "page", "offset", "limit", "nometa"}
SELECT = """
    SELECT n.id, n.project_id, p.name AS project_name, u.id AS author_id,
           n.title, n.summary, n.description, n.created_on
    FROM news n JOIN projects p ON p.id=n.project_id
    LEFT JOIN users u ON u.id=n.author_id AND u.type IN ('User','AnonymousUser')
"""


def browser_news(db, caller, rid):
    """Resolve a news item through its numeric owner before showing or changing it."""
    row = db.execute("SELECT * FROM news WHERE id=?", (rid,)).fetchone()
    if row is None or type(row["project_id"]) is not int or row["project_id"] <= 0:
        raise ProjectNotFound
    project = project_row(db, str(row["project_id"]), caller)
    return project, resource_permissions(db, project, "news", caller), row


def _projects(db: sqlite3.Connection, key: str | None, caller: Caller | None) -> list[int]:
    if key is not None:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
            raise InvalidProjectQuery
        try:
            project = project_row(db, key, caller)
        except ProjectNotFound as error:
            if caller:
                raise
            raise LoginRequired from error
        return [authorize_resource(db, project, "news", caller)["id"]]

    if not global_permission(db, caller, "view_news"):
        raise ProjectUnavailable if caller else LoginRequired
    return visible_news_projects(db, caller)


def visible_news_projects(db: sqlite3.Connection, caller: Caller | None) -> list[int]:
    """News.latest checks project grants even when the global news index is unavailable."""
    visible, args = project_visibility("p", caller, permission="view_news")
    projects = db.execute(f"""
        SELECT p.id FROM projects p WHERE {visible} AND p.status IN (1,5)
        AND EXISTS (SELECT 1 FROM enabled_modules m WHERE m.project_id=p.id AND m.name='news')
        AND EXISTS (SELECT 1 FROM news n WHERE n.project_id=p.id) LIMIT ?
    """, (*args, MAX_ROWS + 1)).fetchall()
    if len(projects) > MAX_ROWS:
        raise ValueError("Too many news projects")
    ids = [_id(row["id"]) for row in projects]
    if caller and caller.admin:
        return ids
    roles = project_roles(db, ids, caller)
    return [pid for pid, grants in roles.items() if "view_news" in permissions_for(grants)]


def news_item(row: sqlite3.Row, authors: dict, detail: bool) -> dict:
    item = {
        "id": _id(row["id"]),
        "project": {"id": _id(row["project_id"]), "name": _text(row["project_name"], required=True)},
    }
    if row["author_id"] in authors:
        item["author"] = authors[row["author_id"]]
    item["title"] = _text(row["title"], required=True)
    summary = _text(row["summary"])
    if not detail or (summary and summary.strip()):
        item["summary"] = summary
    item["description"] = _news_text(row["description"], MAX_DESCRIPTION_BYTES, required=True)
    item["created_on"] = timestamp(row["created_on"])
    return item


def _comments(db: sqlite3.Connection, identifier: int, resolve: ResolveNames) -> list[dict]:
    rows = db.execute("""
        SELECT c.id, u.id AS author_id, c.content FROM comments c
        LEFT JOIN users u ON u.id=c.author_id AND u.type IN ('User','AnonymousUser')
        WHERE c.commented_type='News' AND c.commented_id=? ORDER BY c.created_on, c.id LIMIT ?
    """, (identifier, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many news comments")
    authors = resolve({_id(r["author_id"]) for r in rows if r["author_id"] is not None})
    comments = []
    for row in rows:
        comment = {"id": _id(row["id"])}
        if row["author_id"] in authors:
            comment["author"] = authors[row["author_id"]]
        comment["content"] = _news_text(row["content"], MAX_DESCRIPTION_BYTES)
        comments.append(comment)
    return comments


def read_news(path: Path, route: re.Match[str], query: bytes, nometa: bool,
              origin: str, thumbnails: str, language: bytes,
              credential: tuple[bytes, bytes] | None = None) -> bytes:
    detail = route["id"]
    params = query_parameters(query, {"include"} if detail else LIST_PARAMS)
    if route["key"] and "project_id" in params:
        raise InvalidProjectQuery
    includes = {part.strip() for part in params.get("include", "").split(",") if part.strip()}
    if includes - {"comments", "attachments"}:
        raise InvalidProjectQuery
    metadata = {}
    with resource_snapshot(path, credential) as (db, caller):
        if detail:
            if int(detail) > 2**63 - 1:
                raise ProjectNotFound
            owner = db.execute("SELECT project_id FROM news WHERE id=?", (int(detail),)).fetchone()
            if owner is None:
                raise ProjectNotFound
            project = project_row(db, str(_id(owner["project_id"])), caller)
            authorize_resource(db, project, "news", caller)
            rows = db.execute(SELECT + " WHERE n.id=?", (int(detail),)).fetchall()
        else:
            offset, limit = pagination(params)
            key = route["key"] or params.get("project_id")
            ids = _projects(db, key, caller)
            marks = ",".join("?" for _ in ids) or "NULL"
            where = f" WHERE n.project_id IN ({marks})"
            if not (nometa or params.get("nometa", "").strip()):
                count = db.execute("SELECT count(*) FROM news n" + where, ids).fetchone()[0]
                metadata = {"total_count": count, "offset": offset, "limit": limit}
            # With Redmine's SQLite indexes Rails visits tied global rows in reverse
            # ID order, while a project lookup visits them in ascending ID order.
            order = "n.created_on DESC, n.id " + ("ASC" if key else "DESC")
            rows = db.execute(SELECT + where + " ORDER BY " + order + " LIMIT ? OFFSET ?",
                              (*ids, limit, offset)).fetchall()

        resolve = author_resolver(db, language, caller)
        authors = resolve({_id(r["author_id"]) for r in rows if r["author_id"] is not None})
        items = [news_item(row, authors, bool(detail)) for row in rows]
        if detail:
            item = items[0]
            if "attachments" in includes:
                add_attachments(db, "News", {item["id"]: item}, origin, thumbnails, resolve)
            if "comments" in includes:
                item["comments"] = _comments(db, item["id"], resolve)
        return document("news", items[0] if detail else items, route["format"], **metadata)
