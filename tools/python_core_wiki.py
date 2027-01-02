# SPDX-License-Identifier: GPL-2.0-or-later
"""Wiki pages and stored revisions for the standalone SQLite reader."""

from __future__ import annotations

import re
import sqlite3
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from python_catalog import LoginRequired, _identity, document
from python_core_auth import Caller
from python_core_attachments import add_attachments, author_resolver
from python_core_project_tree import permitted
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_row, project_visibility,
    query_parameters, resource_snapshot, timestamp,
)
from python_core_resources import project_wiki, resource_permissions
from python_core_time_policy import ZONES
from python_core_wiki_names import SEGMENT_SAFE, _titleize
from python_news_detail_xml_route import _text as bounded_text
from python_tracker_xml_route import _text
from python_trackers_route import _id

WIKI_ROOT = r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/wiki"
WIKI_TITLE = r"(?P<title>[^./\\\x00-\x1f\x7f]{1,255})"
WIKI_VERSION = r"(?P<version>[0-9]{1,19})"
WIKI_PATH = re.compile(
    WIKI_ROOT + r"(?:/(?!(?:index|new|export|date_index)\.)" + WIKI_TITLE
    + r"(?:/" + WIKI_VERSION + r")?)?\.(?P<format>json|xml)"
)
WIKI_ACTION_PATH = re.compile(
    WIKI_ROOT + "/" + WIKI_TITLE + "/(?:(?P<action>protect|rename|add_attachment)|"
    + WIKI_VERSION + r"(?:\.(?:json|xml))?)"
)
MAX_TEXT = 48 * 1024


@dataclass(frozen=True)
class WikiRedirect:
    location: bytes


def encoded_wiki_path(route: re.Match[str]) -> bytes:
    return quote(route[0], safe="/" + SEGMENT_SAFE).encode("ascii")


def _one(rows: list[sqlite3.Row]) -> sqlite3.Row | None:
    if len(rows) > 1:
        raise ValueError("Ambiguous wiki record")
    return rows[0] if rows else None


def user_zone(db, uid):
    row = _one(db.execute("SELECT time_zone FROM user_preferences WHERE user_id=? LIMIT 2", (uid,)).fetchall())
    if row is None:
        row = _one(db.execute("SELECT value FROM settings WHERE name='default_users_time_zone' LIMIT 2").fetchall())
    name = row[0] if row and row[0] else "UTC"
    try:
        return ZoneInfo(ZONES.get(name, name))
    except ZoneInfoNotFoundError as error:
        raise ValueError("Unknown Wiki timezone") from error


def _page(db: sqlite3.Connection, wiki: int, title: str) -> sqlite3.Row | None:
    return _one(db.execute("""
        SELECT p.id, p.title, p.created_on, p.parent_id, parent.title AS parent_title
        FROM wiki_pages p
        LEFT JOIN wiki_pages parent ON parent.id=p.parent_id AND parent.wiki_id=p.wiki_id
        WHERE p.wiki_id=? AND lower(p.title)=lower(?) LIMIT 2
    """, (wiki, _titleize(title))).fetchall())


def page_actions(db, caller, project, page, session):
    """Return only management links that the current browser user can follow."""
    if not session or not session.wiki_admin or project["status"] != 1:
        return {}
    pid = project["id"]
    protected = db.execute("SELECT protected FROM wiki_pages WHERE id=?", (page["id"],)).fetchone()[0]
    actions = {}
    if permitted(db, caller, pid, "protect_wiki_pages"):
        actions["protect"] = "Unprotect" if protected else "Protect"
    elif protected:
        return actions
    if permitted(db, caller, pid, "rename_wiki_pages"):
        actions["rename"] = "Rename or move"
    elif permitted(db, caller, pid, "manage_wiki"):
        actions["rename"] = "Start page"
    if permitted(db, caller, pid, "delete_wiki_pages"):
        actions["delete"] = "Delete page"
    return actions


def _redirect(db: sqlite3.Connection, wiki: int, title: str, origin: str, action: str | None,
              caller: Caller | None, *, check_wiki=False) -> WikiRedirect | None:
    visible, args = project_visibility("p", caller)
    target = _one(db.execute(f"""
        SELECT r.redirects_to, w.id, p.id AS project_id, p.identifier FROM wiki_redirects r
        LEFT JOIN wikis w ON w.id=r.redirects_to_wiki_id
        LEFT JOIN projects p ON p.id=w.project_id AND {visible} AND p.status IN (1,5)
        WHERE r.wiki_id=? AND lower(r.title)=lower(?) LIMIT 2
    """, (*args, wiki, _titleize(title))).fetchall())
    if target is None:
        return None
    if target["project_id"] is None:
        raise ProjectNotFound
    if check_wiki and target["id"] != wiki:
        try:
            project = project_row(db, str(target["project_id"]), caller)
            resource_permissions(db, project, "wiki", caller)
        except ProjectUnavailable as exc:
            raise ProjectNotFound from exc
    page = _page(db, _id(target["id"]), _text(target["redirects_to"], required=True))
    if page is None:
        raise ProjectNotFound
    # Rails carries the path action into the HTML URL and drops query parameters.
    return WikiRedirect(wiki_location(origin, target["project_id"], target["identifier"], page, action))


def wiki_location(origin, pid, identifier, page, action=None):
    # Project#to_param uses the database ID for legacy numeric and blank identifiers.
    key = _text(identifier) or ""
    if re.fullmatch(r"[0-9]*", key):
        key = str(_id(pid))
    elif not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
        raise ValueError("Invalid redirect project")
    name = _text(page["title"], required=True)
    if not re.fullmatch(r"[^./\\\x00-\x1f\x7f]{1,255}", name):
        raise ValueError("Invalid wiki redirect destination")
    suffix = "/" + action if action else ""
    location = f"{origin}/projects/{key}/wiki/{quote(name, safe=SEGMENT_SAFE)}{suffix}"
    return location.encode("ascii")


def _revision_text(data: bytes | str, compression: str | None) -> str:
    if compression == "gzip" and isinstance(data, bytes):
        # Redmine stores zlib-wrapped deflate streams under the gzip label.
        decoder = zlib.decompressobj()
        try:
            data = decoder.decompress(data, MAX_TEXT + 1)
        except zlib.error as exc:
            raise ValueError("Invalid wiki revision") from exc
        if not decoder.eof or decoder.unused_data or len(data) > MAX_TEXT:
            raise ValueError("Incomplete, trailing or oversized wiki revision")
    elif compression not in (None, ""):
        raise ValueError("Unsupported wiki compression")
    if isinstance(data, bytes):
        data = data.decode("utf-8")
    if not isinstance(data, str):
        raise ValueError("Invalid wiki revision data")
    return data


def _content(db: sqlite3.Connection, page_id: int, version: str | None) -> tuple[sqlite3.Row, str]:
    if version is None:
        row = _one(db.execute("""
            SELECT text, version, author_id, comments, updated_on FROM wiki_contents WHERE page_id=? LIMIT 2
        """, (page_id,)).fetchall())
        if row is None:
            raise ProjectNotFound
        return row, row["text"]
    # Even when the version number matches the current page, Rails reads the stored revision.
    if int(version) > 2**63 - 1:
        raise ProjectNotFound
    row = _one(db.execute("""
        SELECT v.data, v.compression, v.version, v.author_id, v.comments, v.updated_on
        FROM wiki_contents c JOIN wiki_content_versions v ON v.wiki_content_id=c.id AND v.page_id=c.page_id
        WHERE c.page_id=? AND v.version=? LIMIT 2
    """, (page_id, int(version))).fetchall())
    if row is None:
        raise ProjectNotFound
    return row, _revision_text(row["data"], row["compression"])


def wiki_item(db, project, page, resolve, version=None):
    page_id = _id(page["id"])
    content, text = _content(db, page_id, version)
    item = {"title": _text(page["title"], required=True)}
    if page["parent_id"] is not None:
        item["parent"] = {"title": _text(page["parent_title"], required=True)}
    item.update(text=bounded_text(text, MAX_TEXT), version=_id(content["version"]))
    if content["author_id"] is not None:
        author_id = _id(content["author_id"])
        authors = resolve({author_id})
        if author_id not in authors:
            raise ValueError("Missing wiki author")
        item["author"] = authors[author_id]
    item.update(comments=_text(content["comments"]), project=_identity(project),
                created_on=timestamp(page["created_on"] or None), updated_on=timestamp(content["updated_on"] or None))
    return item


@dataclass(frozen=True)
class WikiQuery:
    route: re.Match[str]
    version: str | None
    attachments: bool

    @classmethod
    def parse(cls, route: re.Match[str], query: bytes, *, strict=False) -> WikiQuery:
        params = query_parameters(query, {"version", "include"})
        if strict and route["version"] and "version" in params:
            raise InvalidProjectQuery
        version = route["version"] or params.get("version")
        if version is not None and not re.fullmatch(r"[0-9]{1,19}", version):
            raise InvalidProjectQuery
        includes = {v.strip() for v in params.get("include", "").split(",") if v.strip()}
        if includes - {"attachments"}:
            raise InvalidProjectQuery
        return cls(route, version, "attachments" in includes)


def read_wiki(path: Path, route: re.Match[str], query: bytes, nometa: bool,
              origin: str, thumbnails: str, language: bytes,
              credential: tuple[bytes, bytes] | None = None) -> bytes | WikiRedirect:
    selection = WikiQuery.parse(route, query)
    with resource_snapshot(path, credential) as (db, caller):
        return wiki_document(db, selection, caller, origin, thumbnails, language)


def wiki_document(db, selection: WikiQuery, caller: Caller | None, origin: str,
                  thumbnails: str | None, language: bytes) -> bytes | WikiRedirect:
    """Resolve the current page or the permitted stored revision for this caller."""
    route, version = selection.route, selection.version
    project = project_row(db, route["key"], caller)
    wiki = project_wiki(db, project)
    granted = resource_permissions(db, project, "wiki", caller)
    wiki_id = _id(wiki["id"])
    title = route["title"]
    if not title or not title.strip():
        title = _text(wiki["start_page"], required=True)
    page = _page(db, wiki_id, title)
    if page is None:
        redirect = _redirect(db, wiki_id, title, origin, route["version"], caller)
        if redirect:
            return redirect
    if version is not None and "view_wiki_edits" not in granted:
        raise ProjectUnavailable if caller else LoginRequired
    if page is None:
        raise ProjectNotFound
    page_id = _id(page["id"])
    resolve = author_resolver(db, language, caller)
    item = wiki_item(db, project, page, resolve, version)
    if selection.attachments:
        add_attachments(db, "WikiPage", {page_id: item}, origin, thumbnails, resolve)
    return document("wiki_page", item, route["format"])
