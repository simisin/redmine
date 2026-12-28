# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated revision browsing for the standalone SQLite service."""

from __future__ import annotations

import re
from html import escape
from pathlib import Path

from python_catalog import MAX_BODY, MAX_ROWS, LoginRequired, _encode, document
from python_core_attachments import author_resolver
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, pagination, project_row,
    query_parameters, resource_snapshot, timestamp,
)
from python_core_resources import project_wiki, resource_permissions
from python_core_wiki import (
    MAX_TEXT, WIKI_ROOT, WIKI_TITLE, WIKI_VERSION, WikiRedirect, _content, _one, _page, _redirect, _revision_text,
    page_actions,
)
from python_core_wiki_diff import annotate, diff_html
from python_core_wiki_links import wiki_base
from python_core_wiki_render import _path
from python_news_detail_xml_route import _text as bounded_text
from python_tracker_xml_route import _text
from python_trackers_route import _id

WIKI_HISTORY_PATH = re.compile(
    WIKI_ROOT + "/" + WIKI_TITLE + r"/(?:" + WIKI_VERSION + r"/)?"
    r"(?P<operation>(?(version)(?:diff|annotate)|(?:history|diff)))"
    r"(?:\.(?P<format>json|xml))?"
)
VERSIONS = "FROM wiki_content_versions WHERE wiki_content_id=? AND page_id=?"


def _parameters(route, query):
    operation = route["operation"]
    if operation == "history":
        return query_parameters(query, {"page", "limit", "offset"})
    allowed = {"version_from"} if operation == "diff" else set()
    if not route["version"]:
        allowed.add("version")
    params = query_parameters(query, allowed)
    for value in params.values():
        if not re.fullmatch(r"[0-9]{1,19}", value):
            raise InvalidProjectQuery
        if int(value) > 2**63 - 1:
            raise ProjectNotFound
    return params


def _authors(items, resolve):
    names = resolve({_id(item["author_id"]) for item in items if item.get("author_id") is not None})
    for item in items:
        uid = item.pop("author_id", None)
        if uid is not None:
            if uid not in names:
                raise ValueError("Missing Wiki author")
            item["author"] = names[uid]


def _history(db, ids, params, resolve):
    offset, limit = pagination(params)
    count, distinct = db.execute("SELECT count(*), count(DISTINCT version) " + VERSIONS, ids).fetchone()
    if count != distinct:
        raise ValueError("Ambiguous Wiki history")
    rows = db.execute(
        "SELECT version, author_id, updated_on, comments " + VERSIONS + " ORDER BY version DESC LIMIT ? OFFSET ?",
        (*ids, limit, offset),
    ).fetchall()
    revisions = [
        dict(version=_id(row["version"]), author_id=row["author_id"], comments=_text(row["comments"]),
             updated_on=timestamp(row["updated_on"] or None)) for row in rows
    ]
    _authors(revisions, resolve)
    return dict(revisions=revisions, total_count=count, offset=offset, limit=limit)


def _diff(db, ids, version, params):
    first = params.get("version_from")
    if first is None:
        first = db.execute("SELECT max(version) " + VERSIONS + " AND version < ?", (*ids, version)).fetchone()[0]
        if first is None:
            raise ProjectNotFound
    older, newer = sorted((int(first), version))
    _, before = _content(db, ids[1], str(older))
    _, after = _content(db, ids[1], str(newer))
    return dict(version_from=older, version=newer,
                html=diff_html(bounded_text(before, MAX_TEXT), bounded_text(after, MAX_TEXT)))


def _revisions(db, ids, version):
    # Redmine indexes wiki_content_id alone. Sort keys without loading the
    # corresponding blobs, then fetch small batches until attribution is complete.
    key = "id" if hasattr(db, "engine") else "rowid"
    keys = db.execute(
        f"SELECT {key}, version " + VERSIONS + " AND version <= ? ORDER BY version DESC LIMIT ?",
        (*ids, version, MAX_ROWS + 1),
    ).fetchall()
    if not keys or keys[0]["version"] != version:
        raise ProjectNotFound
    if len({row["version"] for row in keys}) != len(keys):
        raise ValueError("Ambiguous Wiki history")
    remaining = MAX_BODY
    for start in range(0, len(keys), 8):
        if start >= MAX_ROWS:
            raise ValueError("Too many Wiki revisions")
        batch = keys[start:min(start + 8, MAX_ROWS)]
        marks = ",".join("?" for _ in batch)
        rows = db.execute(
            f"SELECT version, author_id, data, compression FROM wiki_content_versions WHERE {key} IN ({marks}) "
            "ORDER BY version DESC", tuple(row[0] for row in batch),
        ).fetchall()
        for row in rows:
            text = bounded_text(_revision_text(row["data"], row["compression"]), min(MAX_TEXT, remaining))
            remaining -= len(text.encode("utf-8"))
            yield _id(row["version"]), row["author_id"], text


def read_wiki_history(path: Path, route: re.Match[str], query: bytes, nometa: bool,
                      origin: str, thumbnails: str, language: bytes, credential=None, *, session=None) -> bytes | WikiRedirect:
    params = _parameters(route, query)
    operation, number = route["operation"], route["version"]
    with (session.snapshot(path) if session else resource_snapshot(path, credential)) as (db, caller):
        if caller is None:
            raise LoginRequired
        project = project_row(db, route["key"], caller)
        wiki = _id(project_wiki(db, project)["id"])
        if "view_wiki_edits" not in resource_permissions(db, project, "wiki", caller):
            raise ProjectUnavailable
        page = _page(db, wiki, route["title"])
        if page is None:
            action = f"{number}/{operation}" if number else operation
            redirect = _redirect(db, wiki, route["title"], origin, action, caller, check_wiki=session is not None)
            if redirect:
                return redirect
            raise ProjectNotFound
        pid = _id(page["id"])
        content = _one(db.execute("SELECT id, version FROM wiki_contents WHERE page_id=? LIMIT 2", (pid,)).fetchall())
        if content is None:
            raise ProjectNotFound
        ids = (_id(content["id"]), pid)
        version = int(number or params.get("version") or _id(content["version"]))
        if version > 2**63 - 1:
            raise ProjectNotFound
        if operation == "history":
            data = _history(db, ids, params, author_resolver(db, language, caller))
            if "delete" in page_actions(db, caller, project, page, session):
                data["delete"] = True
            if nometa and route["format"]:
                data = {"revisions": data["revisions"]}
        elif operation == "diff":
            data = _diff(db, ids, version, params)
        else:
            lines = annotate(_revisions(db, ids, version))
            _authors(lines, author_resolver(db, language, caller))
            data = dict(version=version, lines=lines)
        data["title"] = _text(page["title"], required=True)
        if route["format"]:
            return document("wiki_" + operation, data, route["format"])
        return _encode(_html(operation, data, number, base=wiki_base(project) if session else None))


def _html(operation, data, number, *, base=None):
    title = escape(data["title"].replace("_", " "))
    label = {"history": "History", "diff": "Changes", "annotate": "Line authors"}[operation]
    yield f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{label} · {title}</title>
<style>
body{{max-width:68rem;margin:2rem auto;padding:0 1rem;color:#162941;font:1rem/1.6 system-ui;overflow-wrap:anywhere}}
a{{color:#175ba6}} nav{{display:flex;gap:1rem;margin:1rem 0}}
table{{border-collapse:collapse;width:100%}} th,td{{text-align:left;vertical-align:top;border-bottom:1px solid #dae2ed;padding:.55rem}}
thead{{background:#eff4fa}} pre,code{{white-space:pre-wrap}} pre{{padding:1rem;background:#f6f8fa}}
.diff_in{{background:#ccf4db;text-decoration:underline}} .diff_out{{background:#ffe2de;text-decoration:line-through}}
@media(max-width:36rem){{th,td{{padding:.25rem;font-size:.875rem}}}}
</style><main><h1>{title}</h1>"""
    if base:
        yield f'<a href="{escape(base + _path(data["title"]))}">Current page</a> '
    if operation != "history":
        yield '<a href="' + ("../" if number else "") + 'history">History</a>'
    if operation == "diff":
        yield f'<h2>Changes from v{data["version_from"]} to v{data["version"]}</h2><pre>{data["html"]}</pre>'
    elif operation == "annotate":
        yield f'<h2>Line authors · v{data["version"]}</h2>'
        yield '<table><thead><tr><th>Line</th><th>Version</th><th>Author</th><th>Text</th></tr></thead><tbody>'
        for line in data["lines"]:
            author = escape(line.get("author", {}).get("name", "Unknown"))
            yield (f'<tr><th scope="row">{line["line"]}</th><td>{line["version"]}</td><td>{author}</td>'
                   f'<td><code>{escape(line["text"])}</code></td></tr>')
        yield '</tbody></table>'
    else:
        count, offset, limit = data["total_count"], data["offset"], data["limit"]
        yield f'<h2>History · {count} revisions</h2>'
        yield '<table><thead><tr><th>Version</th><th>Updated</th><th>Author</th><th>Comment</th></tr></thead><tbody>'
        for index, revision in enumerate(data["revisions"], offset):
            version = revision["version"]
            yield f'<tr><th scope="row"><a href="{version}/annotate">v{version}</a>'
            if base:
                yield f' · <a href="{version}">View v{version}</a>'
            if index + 1 < count:
                yield f' · <a href="{version}/diff">Changes</a>'
            if data.get("delete"):
                yield f' · <a href="{version}/delete">Delete v{version}</a>'
            author = escape(revision.get("author", {}).get("name", "Unknown"))
            yield (f'</th><td>{escape(revision["updated_on"] or "")}</td><td>{author}</td>'
                   f'<td>{escape(revision["comments"] or "")}</td></tr>')
        yield '</tbody></table><nav aria-label="Revision pages">'
        if offset:
            yield f'<a href="?offset={max(0, offset - limit)}&amp;limit={limit}">Newer</a>'
        if offset + limit < count:
            yield f'<a href="?offset={offset + limit}&amp;limit={limit}">Older</a>'
        yield '</nav>'
    yield '</main></html>'
