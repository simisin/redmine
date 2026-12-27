# SPDX-License-Identifier: GPL-2.0-or-later
"""Global and project Redmine API searches on a single SQLite snapshot."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from python_catalog import MAX_ROWS, MAX_VALUES, _boolean, document
from python_core_auth import Caller
from python_core_issues import Access, _marks, access_for_projects
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_projects import (
    InvalidProjectQuery, ProjectUnavailable, pagination, project_visibility, query_parameters,
    resource_snapshot, timestamp, visible_project,
)
from python_core_text import journal_scope, like_literal, search_tokens
from python_core_wiki import SEGMENT_SAFE
from python_news_detail_xml_route import _text as bounded_text
from python_tracker_xml_route import _text
from python_trackers_route import _id

PROJECT_KEY = r"[a-zA-Z0-9_-]{1,100}"
SEARCH_PATH = re.compile(rf"(?:/projects/(?P<key>{PROJECT_KEY}))?/search\.(?P<format>json|xml)")


@dataclass(frozen=True)
class Source:
    model: str
    module: str | None
    tables: str
    columns: tuple[str, ...]
    details: str
    project: str = "i.project_id"
    date: str = "i.created_on"


# Registration order breaks ties when two types have the same rank and ID.
SOURCES = {
    "issues": Source("Issue", "issue_tracking",
                     "issues i JOIN issue_statuses s ON s.id=i.status_id JOIN trackers t ON t.id=i.tracker_id",
                     ("i.subject", "i.description"),
                     "i.subject AS title,i.description,s.name AS status,s.is_closed,t.name AS tracker"),
    "news": Source("News", "news", "news i", ("i.title", "i.summary", "i.description"),
                   "i.title,i.description"),
    "documents": Source("Document", "documents", "documents i", ("i.title", "i.description"),
                        "i.title,i.description"),
    "changesets": Source("Changeset", "repository",
                         "changesets i JOIN repositories r ON r.id=i.repository_id JOIN projects p ON p.id=r.project_id",
                         ("i.comments",),
                         "i.revision,i.scmid,i.comments,r.id AS repo_id,r.identifier AS repo,r.type,p.identifier",
                         "r.project_id", "i.committed_on"),
    "wiki_pages": Source("WikiPage", "wiki",
                         "wiki_pages i JOIN wiki_contents c ON c.page_id=i.id JOIN wikis w ON w.id=i.wiki_id "
                         "JOIN projects p ON p.id=w.project_id",
                         ("i.title", "c.text"), "i.title,c.text AS description,p.identifier", "w.project_id"),
    "messages": Source("Message", "boards", "messages i JOIN boards b ON b.id=i.board_id",
                       ("i.subject", "i.content"),
                       "i.subject AS title,i.content AS description,i.parent_id,i.board_id,b.name AS board",
                       "b.project_id"),
    "projects": Source("Project", None, "projects i", ("i.name", "i.identifier", "i.description"),
                       "i.name AS title,i.description,i.identifier", "i.id"),
}
PARAMS = set(SOURCES) | {"q", "id", "scope", "titles_only", "all_words", "open_issues", "attachments",
                         "offset", "limit", "page", "nometa"}


def _bookmarks(db: sqlite3.Connection, caller: Caller | None) -> tuple[int, ...]:
    return jump_ids(db, caller, "bookmarked_project_ids")


def jump_ids(db, caller, key):
    if caller is None:
        return ()
    rows = db.execute("SELECT others FROM user_preferences WHERE user_id=? LIMIT 2", (caller.user["id"],)).fetchall()
    raw = (rows[0][0] or "") if rows else ""
    if len(rows) > 1 or not isinstance(raw, str):
        raise ValueError("Ambiguous user preferences")
    # ProjectJumpBox writes one top-level comma-separated string in UserPreference.
    values = re.findall(rf"^:{re.escape(key)}:[ \t]*(.*)$", raw, re.M)
    if not values:
        return ()
    value = values[0].strip()
    if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
        value = value[1:-1]
    ids = value.split(",", MAX_VALUES) if value else []
    if len(values) != 1 or len(ids) > MAX_VALUES or any(not re.fullmatch("[1-9][0-9]{0,18}", i) for i in ids):
        raise ValueError("Unsupported jump menu preferences")
    return tuple(_id(int(identifier)) for identifier in ids)


def _projects(db: sqlite3.Connection, pid: int | None, scope: str, caller: Caller | None) -> list[int]:
    clause, args = "", ()
    if scope == "bookmarks":
        args = _bookmarks(db, caller)
        if not args:
            return []
        clause = f"AND p.id IN ({_marks(args)})"
    elif scope == "my_projects" and caller:
        clause = "AND p.id IN (SELECT project_id FROM members WHERE user_id=?)"
        args = (caller.user["id"],)
    elif scope == "my_projects":
        clause = "AND p.id IN (SELECT m.project_id FROM members m JOIN users u ON u.id=m.user_id " \
                 "WHERE u.type='AnonymousUser')"
    elif pid is not None and scope == "subprojects":
        clause = "AND EXISTS (SELECT 1 FROM projects root WHERE root.id=? AND p.lft>=root.lft AND p.rgt<=root.rgt)"
        args = (pid,)
    elif pid is not None and scope != "all":
        return [pid]
    visible, bindings = project_visibility("p", caller, permission=None)
    projects = db.execute(
        f"SELECT p.id FROM projects p WHERE {visible} AND p.status IN (1,5) {clause} LIMIT ?",
        (*bindings, *args, MAX_ROWS + 1),
    ).fetchall()
    if len(projects) > MAX_ROWS:
        raise ValueError("Too many search projects")
    return [_id(row[0]) for row in projects]


def _access(db: sqlite3.Connection, pid: int | None, params: dict, caller: Caller | None) -> tuple[dict, Access]:
    scope = params.get("scope", "")
    projects = _projects(db, pid, scope, caller)
    modules = defaultdict(set)
    for project, module in db.execute(
        f"SELECT project_id,name FROM enabled_modules WHERE project_id IN ({_marks(projects)})", projects,
    ):
        modules[module].add(project)
    access = access_for_projects(db, projects, caller, issue_projects=modules["issue_tracking"], time_projects=set())
    allowed = {kind: set() for kind in SOURCES}
    for kind, source in SOURCES.items():
        if kind == "issues":
            allowed[kind] = set(access.trackers)
        elif kind == "projects":
            if caller is None or caller.permits_scope("view_project"):
                allowed[kind] = set(projects)
        else:
            allowed[kind] = {p for p in modules[source.module] if access.permits(p, "view_" + kind)}
    # A single-project search drops unavailable types before applying the requested checkboxes.
    if pid is not None and scope not in ("all", "subprojects", "my_projects", "bookmarks"):
        allowed = {k: v for k, v in allowed.items() if v and k != "projects"}
    return allowed, access


def selected_types(allowed, params):
    return {k: v for k, v in allowed.items() if params.get(k, "").strip()} or allowed


def _matches(columns: tuple[str, ...], words: list[str], all_words: bool, args: list) -> str:
    predicate = " OR ".join(f"{column} LIKE ? ESCAPE '\\'" for column in columns)
    for word in words:
        args.extend(["%" + like_literal(word) + "%"] * len(columns))
    return "(" + (" AND " if all_words else " OR ").join([f"({predicate})"] * len(words)) + ")"


def _predicate(source: Source, words: list[str], params: dict, access: Access, args: list,
               file_projects=None) -> str:
    titles = bool(params.get("titles_only", "").strip())
    all_words = bool(params.get("all_words", "1").strip())
    attachments = params.get("attachments", "").strip() or "0"
    clauses = []
    if attachments != "only":
        clauses.append(_matches(source.columns[:1] if titles else source.columns, words, all_words, args))
        # Rails unions matches per relation. All terms must match the same related record.
        if not titles and source.model in ("Issue", "Project", "Document"):
            args.extend([source.model, source.model + "CustomField"])
            visibility = "TRUE" if access.admin else "f.visible=TRUE"
            if access.caller and not access.admin:
                # CustomField#visibility_by_project_condition uses actual membership rows.
                visibility += f""" OR EXISTS (
                    SELECT 1 FROM members m JOIN member_roles mr ON mr.member_id=m.id
                    JOIN custom_fields_roles cr ON cr.role_id=mr.role_id
                    WHERE m.project_id={source.project} AND m.user_id=? AND cr.custom_field_id=f.id)"""
                args.append(access.uid)
            applicable = ""
            if source.model == "Issue":
                applicable = """
                    AND EXISTS (SELECT 1 FROM custom_fields_trackers ct
                                WHERE ct.custom_field_id=f.id AND ct.tracker_id=i.tracker_id)
                    AND (f.is_for_all=TRUE OR EXISTS (SELECT 1 FROM custom_fields_projects cp
                         WHERE cp.custom_field_id=f.id AND cp.project_id=i.project_id))
                """
            clauses.append(f"""EXISTS (
                SELECT 1 FROM custom_values v JOIN custom_fields f ON f.id=v.custom_field_id
                WHERE v.customized_type=? AND v.customized_id=i.id AND f.type=?
                AND ({visibility}) AND f.searchable=TRUE {applicable}
                AND {_matches(("v.value",), words, all_words, args)})""")
        if not titles and source.model == "Issue":
            # ActsAsSearchable requires view_private_notes even for the author.
            scope = journal_scope(access.roles, args, access.caller, include_own=False)
            clauses.append(f'EXISTS (SELECT 1 {scope} AND {_matches(("j.notes",), words, all_words, args)})')
    if source.model != "Changeset" and (attachments == "only" or (not titles and attachments != "0")):
        guard = ""
        if source.model == "Project" and file_projects is not None:
            guard = f"i.id IN ({_marks(file_projects)}) AND "
            args.extend(file_projects)
        args.append(source.model)
        clauses.append(guard + "EXISTS (SELECT 1 FROM attachments a WHERE a.container_type=? AND a.container_id=i.id "
                       f'AND {_matches(("a.filename", "a.description"), words, all_words, args)})')
    return "(" + " OR ".join(clauses or ["FALSE"]) + ")"


def hit_query(allowed, access, words, params, *, file_projects=None, engine="sqlite"):
    """Build the authorized hit relation before pagination or type counts."""
    queries, args = [], []
    for priority, (kind, projects) in enumerate(allowed.items()):
        if not projects:
            continue
        source = SOURCES[kind]
        if kind == "issues":
            visible, bindings = access.visible()
            args.extend(bindings)
            if params.get("open_issues", "").strip():
                visible += " AND s.is_closed=FALSE"
        else:
            visible = f"{source.project} IN ({_marks(projects)})"
            args.extend(projects)
        condition = _predicate(source, words, params, access, args, file_projects)
        # Rails ranks by epoch seconds. Ignore fractional seconds before comparing IDs.
        score = {
            "sqlite": f"strftime('%s',substr({source.date},1,19)) + 0",
            "postgresql": f"floor(extract(epoch FROM {source.date}))",
            "mysql": f"timestampdiff(SECOND,'1970-01-01',{source.date})",
        }[engine]
        queries.append(f"""
            SELECT '{kind}' AS kind, i.id, {score} AS hit_time,
                   {priority} AS priority FROM {source.tables} WHERE {visible} AND {condition}
        """)
    return " UNION ALL ".join(queries), args


def _page(db: sqlite3.Connection, pid: int | None, words: list[str], params: dict,
          offset: int, limit: int, caller: Caller | None) -> tuple[int, list]:
    allowed, access = _access(db, pid, params, caller)
    hits, args = hit_query(selected_types(allowed, params), access, words, params, engine=getattr(db, "engine", "sqlite"))
    if not hits:
        return 0, []
    # The key-tracking connection permits direct reads and rejects named SQL sources.
    rows = db.execute(f"""
        SELECT count(*) OVER () AS total, kind, id FROM ({hits}) hits
        ORDER BY hit_time DESC,id DESC,priority LIMIT ? OFFSET ?
    """, (*args, limit, offset)).fetchall()
    if not rows:
        total = db.execute(f"SELECT count(*) FROM ({hits}) hits", args).fetchone()[0] if offset else 0
        return total, []
    return rows[0]["total"], [(row["kind"], _id(row["id"])) for row in rows]


def _segment(value: str) -> str:
    return quote(_text(value, required=True), safe=SEGMENT_SAFE)


def _revision(row: sqlite3.Row, locale: str, project: str) -> tuple[str, str, str]:
    revision = _text(row["revision"], required=True)
    ref = revision
    if row["type"] in ("Repository::Git", "Repository::Mercurial"):
        ref = _text(row["scmid"], required=True)
        revision = revision[:8] if row["type"] == "Repository::Git" else f"{revision}:{ref[:12]}"
    name = _text(row["repo"]) or ""
    repo = _segment(name) if name.strip() else str(_id(row["repo_id"]))
    title = f'{label(locale, "label_revision")} {revision}'
    if name.strip():
        title += f" ({name})"
    comments = bounded_text(row["comments"], 48 * 1024) or ""
    split = re.match(r"(.+?)\r?\n(.*)", comments, re.S)
    short, long = (split[1], split[2].strip(" \t\n\r\v\f")) if split else (comments, "")
    if short.strip():
        title += ": " + short
    return title, long, f"/projects/{project}/repository/{repo}/revisions/{_segment(ref)}"


def _event(kind: str, row: sqlite3.Row, origin: str, locale: str) -> dict:
    identifier = _id(row["id"])
    event_type = "wiki-page" if kind == "wiki_pages" else SOURCES[kind].model.lower()
    path = f"/{kind}/{identifier}"
    if kind in ("projects", "wiki_pages", "changesets"):
        key = _text(row["identifier"]) or ""
        project = str(_id(row["project_id"])) if not key or key.isdigit() else _segment(key)
    if kind == "changesets":
        title, description, path = _revision(row, locale, project)
    else:
        title = _text(row["title"], required=True)
        description = bounded_text(row["description"], 48 * 1024)
        if kind == "issues":
            title = f'{_text(row["tracker"])} #{identifier} ({_text(row["status"])}): {title}'
            if _boolean(row["is_closed"]):
                event_type = "issue-closed"
        elif kind == "projects":
            title = f'{label(locale, "label_project")}: {title}'
            path = f"/projects/{project}"
        elif kind == "wiki_pages":
            path = f"/projects/{project}/wiki/{_segment(title)}"
            title = f'{label(locale, "label_wiki")}: {title}'
        elif kind == "documents":
            title = f'{label(locale, "label_document")}: {title}'
        elif kind == "messages":
            title = f'{_text(row["board"])}: {title}'
            path = f'/boards/{_id(row["board_id"])}/topics/'
            if row["parent_id"] is None:
                path += str(identifier)
            else:
                event_type = "reply"
                path += f'{_id(row["parent_id"])}?r={identifier}#message-{identifier}'
    return {"id": identifier, "title": title, "type": event_type, "url": origin + path,
            "description": description, "datetime": timestamp(row["event_date"])}


def _results(db: sqlite3.Connection, page: list, origin: str, language: bytes, caller: Caller | None,
             *, decorate=None) -> list[dict]:
    if not page:
        return []
    settings = caller_language(db, caller.user["id"] if caller else None, language_settings(db))
    locale = anonymous_locale(settings, language)
    groups = defaultdict(list)
    for kind, identifier in page:
        groups[kind].append(identifier)
    events = {}
    for kind, ids in groups.items():
        source = SOURCES[kind]
        for row in db.execute(f"""
            SELECT i.id, {source.project} AS project_id, {source.date} AS event_date, {source.details}
            FROM {source.tables} WHERE i.id IN ({_marks(ids)})
        """, ids):
            key = (kind, row["id"])
            if key in events:
                raise ValueError("Ambiguous search result")
            event = _event(kind, row, origin, locale)
            if decorate:
                decorate(event, kind, row)
            events[key] = event
    if len(events) != len(page):
        raise ValueError("Missing search result")
    return [events[key] for key in page]


def read_search(path: Path, route: re.Match[str], query: bytes, nometa: bool, origin: str,
                thumbnails: str, language: bytes, credential: tuple[bytes, bytes] | None = None) -> bytes:
    params = query_parameters(query, PARAMS, max_fields=len(PARAMS))
    offset, limit = pagination(params)
    key = route["key"] or params.get("id", "")
    if key and not re.fullmatch(PROJECT_KEY, key):
        raise InvalidProjectQuery
    question = params.get("q", "").strip(" \t\n\r\v\f")
    if "\0" in question:
        raise InvalidProjectQuery
    words = search_tokens(question)
    with resource_snapshot(path, credential) as (db, caller):
        pid = None
        if key:
            project = visible_project(db, key, caller, permission="search_project")
            pid = _id(project["id"])
        elif caller and not caller.permits_scope("search_project"):
            raise ProjectUnavailable
        total, page = _page(db, pid, words, params, offset, limit, caller) if words else (None, [])
        metadata = {} if nometa or params.get("nometa", "").strip() else {
            "total_count": total, "offset": offset, "limit": limit,
        }
        return document("results", _results(db, page, origin, language, caller), route["format"], **metadata)
