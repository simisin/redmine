# SPDX-License-Identifier: GPL-2.0-or-later
"""Public Redmine news lists and details on one read-only SQLite snapshot."""

from __future__ import annotations

import re
import sqlite3
from functools import partial
from pathlib import Path

from python_catalog import MAX_ROWS, LoginRequired, document, public_snapshot
from python_core_issue_includes import ResolveNames, add_attachments
from python_core_locale import anonymous_name
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, anonymous_roles, assignees, pagination, permissions_for,
    project_row, query_parameters, timestamp,
)
from python_core_resources import authorize_resource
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


def _projects(db: sqlite3.Connection, key: str | None) -> list[int]:
    if key is not None:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
            raise InvalidProjectQuery
        try:
            project = project_row(db, key)
        except ProjectNotFound as error:
            raise LoginRequired from error
        return [authorize_resource(db, project, "news")["id"]]

    builtin = db.execute("SELECT permissions FROM roles WHERE builtin=2 LIMIT 2").fetchall()
    if len(builtin) != 1:
        raise ValueError("Ambiguous anonymous role")
    if "view_news" not in permissions_for(builtin):
        raise LoginRequired
    projects = db.execute("""
        SELECT p.id FROM projects p WHERE p.is_public=1 AND p.status IN (1,5)
        AND EXISTS (SELECT 1 FROM enabled_modules m WHERE m.project_id=p.id AND m.name='news')
        AND EXISTS (SELECT 1 FROM news n WHERE n.project_id=p.id) LIMIT ?
    """, (MAX_ROWS + 1,)).fetchall()
    if len(projects) > MAX_ROWS:
        raise ValueError("Too many news projects")
    roles = anonymous_roles(db, [_id(row["id"]) for row in projects])
    return [pid for pid, grants in roles.items() if "view_news" in permissions_for(grants)]


def _item(row: sqlite3.Row, authors: dict, detail: bool) -> dict:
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
        comment["content"] = _text(row["content"])
        comments.append(comment)
    return comments


def read_news(path: Path, route: re.Match[str], query: bytes, nometa: bool,
              origin: str, thumbnails: str, language: bytes) -> bytes:
    detail = route["id"]
    params = query_parameters(query, {"include"} if detail else LIST_PARAMS)
    if route["key"] and "project_id" in params:
        raise InvalidProjectQuery
    includes = {part.strip() for part in params.get("include", "").split(",") if part.strip()}
    if includes - {"comments", "attachments"}:
        raise InvalidProjectQuery
    metadata = {}
    with public_snapshot(path) as db:
        if detail:
            if int(detail) > 2**63 - 1:
                raise ProjectNotFound
            owner = db.execute("SELECT project_id FROM news WHERE id=?", (int(detail),)).fetchone()
            if owner is None:
                raise ProjectNotFound
            project = project_row(db, str(_id(owner["project_id"])))
            authorize_resource(db, project, "news")
            rows = db.execute(SELECT + " WHERE n.id=?", (int(detail),)).fetchall()
        else:
            offset, limit = pagination(params)
            key = route["key"] or params.get("project_id")
            ids = _projects(db, key)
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

        policy = db.execute("SELECT name,value FROM settings WHERE name IN "
                            "('default_language','force_default_language_for_anonymous') LIMIT 3").fetchall()
        settings = dict(policy)
        if len(settings) != len(policy):
            raise ValueError("Ambiguous language settings")
        resolve = partial(assignees, db, anonymous=anonymous_name(settings, language))
        authors = resolve({_id(r["author_id"]) for r in rows if r["author_id"] is not None})
        items = [_item(row, authors, bool(detail)) for row in rows]
        if detail:
            item = items[0]
            if "attachments" in includes:
                add_attachments(db, "News", {item["id"]: item}, origin, thumbnails, resolve)
            if "comments" in includes:
                item["comments"] = _comments(db, item["id"], resolve)
    return document("news", items[0] if detail else items, route["format"], **metadata)
