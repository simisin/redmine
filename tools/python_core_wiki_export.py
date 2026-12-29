# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated Wiki navigation and download snapshots for the Python core."""

from __future__ import annotations

import io
import json
import re
import struct
import subprocess
import sys
import zipfile
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from python_catalog import MAX_BODY, LoginRequired, _identity
from python_core_attachments import add_attachments, author_resolver
from python_core_downloads import CSP, _disposition
from python_core_follows import watch_link, watcher_link
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_row, query_parameters, resource_snapshot,
)
from python_core_resources import project_wiki, resource_permissions, wiki_page_rows
from python_core_storage import FileChanges
from python_core_wiki import (
    MAX_TEXT, WIKI_ROOT, WIKI_TITLE, WIKI_VERSION, WikiRedirect, _content, _one, _page, _redirect, page_actions, user_zone,
)
from python_core_wiki_attachments import prepare_images
from python_core_wiki_issues import resolve_issues
from python_core_wiki_links import resolve_links, wiki_base
from python_core_wiki_names import SEGMENT_SAFE, _titleize
from python_core_wiki_recent import resolve_recent
from python_core_wiki_render import MAX_OUTPUT, index_html
from python_core_wiki_tables import valid_selection
from python_core_wiki_sections import section_levels
from python_news_detail_xml_route import _text as bounded_text
from python_tracker_xml_route import _text
from python_trackers_route import _id

WIKI_VIEW_PATH = re.compile(
    WIKI_ROOT + r"(?:/(?:(?P<index>date_index|index|export)|(?!(?:index|new|date_index|export)(?:[/.]|$))"
    + WIKI_TITLE + r"(?:/" + WIKI_VERSION + r")?))?(?:\.(?P<format>html|pdf|zip|txt))?"
)
MEDIA = {
    "js": b"text/javascript; charset=utf-8",
    "json": b"application/json; charset=utf-8",
    "html": b"text/html; charset=utf-8", "txt": b"text/plain; charset=utf-8",
    "atom": b"application/atom+xml; charset=utf-8",
    "csv": b"text/csv; header=present",
    "zip": b"application/zip", "pdf": b"application/pdf", "png": b"image/png",
}


@dataclass(frozen=True)
class WikiDocument:
    content: bytes
    format: str
    filename: str | None
    policy: bytes = CSP
    status: int = 200

    def headers(self):
        media = MEDIA[self.format]
        headers = [
            (b"content-type", media), (b"cache-control", b"private, no-store"),
            (b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"SAMEORIGIN"),
            (b"content-security-policy", self.policy),
        ]
        if self.filename:
            disposition = _disposition(self.filename, media.decode(), attachment=True)
            if self.format == "png":
                # Only generated charts use this type. Uploaded files have their own download policy.
                disposition = b"inline;" + disposition.split(b";", 1)[1]
            headers.append((b"content-disposition", disposition))
        return headers


def _zip(pages, zone):
    output = io.BytesIO()
    used = set()
    with zipfile.ZipFile(output, "w") as archive:
        for page in pages:
            stem = re.sub(r"""[/?%*:|"'<>\n\r\x00]+""", "_", page["title"].replace("\\", "_"))
            filename = stem + ".txt"
            count = 0
            while filename in used:
                count += 1
                filename = f"{stem}({count}).txt"
            used.add(filename)
            stamp = datetime.fromisoformat(page["updated_on"])
            local = stamp.astimezone(zone)
            if not 1980 <= local.year <= 2107 or not 0 <= stamp.timestamp() <= 0xffffffff:
                raise ValueError("Wiki timestamp outside ZIP range")
            entry = zipfile.ZipInfo(filename, local.timetuple()[:6])
            # Info-ZIP universal time (UTC) complements the DOS local wall clock.
            entry.extra = struct.pack("<HHBI", 0x5455, 5, 1, int(stamp.timestamp()))
            archive.writestr(entry, page["text"].encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
    return output.getvalue()


def _texts(db, wiki_id, pages):
    remaining = MAX_BODY
    with closing(db.execute("""
        SELECT c.page_id, c.text FROM wiki_contents c JOIN wiki_pages p ON c.page_id=p.id WHERE p.wiki_id=?
    """, (wiki_id,))) as rows:
        for row in rows:
            text = bounded_text(row["text"], min(MAX_TEXT, remaining))
            if text is None:
                raise ValueError("Missing Wiki page body")
            remaining -= len(text.encode("utf-8"))
            pages[row["page_id"]]["text"] = text


def _render(payload):
    worker = Path(__file__).with_name("python_core_wiki_render.py")
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(worker)], input=json.dumps(payload, ensure_ascii=False).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True,
        )
    except subprocess.SubprocessError as error:
        raise ValueError("Wiki rendering unavailable") from error
    if not result.stdout or len(result.stdout) > MAX_OUTPUT:
        raise ValueError("Invalid Wiki output size")
    return result.stdout


def wiki_format(db):
    setting = _one(db.execute("SELECT value FROM settings WHERE name='text_formatting' LIMIT 2").fetchall())
    return setting[0] if setting else "common_mark"


def editable(db, caller, grants, page, title):
    if caller.admin:
        return True
    protected = (db.execute("SELECT protected FROM wiki_pages WHERE id=?", (page["id"],)).fetchone()[0]
                 if page else title.lower() == "sidebar")
    return "edit_wiki_pages" in grants and (not protected or "protect_wiki_pages" in grants)


def read_wiki_view(path: Path, route: re.Match[str], query: bytes, nometa: bool, origin: str,
                   thumbnails: str, language: bytes, credential=None, *, editor_enabled=False, issue_links=False,
                   files: Path | None = None, session=None) -> WikiDocument | WikiRedirect:
    index, fmt = route["index"], route["format"] or "html"
    listing = index in ("index", "date_index")
    if (listing and fmt != "html") or (index == "export" and fmt == "txt") or (not index and fmt == "zip"):
        raise ProjectNotFound
    allowed = set() if index or route["version"] else {"version"}
    if not index and not route["version"] and not route["format"]:
        allowed.add("parent")
        if session:
            allowed.add("sort_table")
    params = query_parameters(query, allowed)
    preferences = {}
    if "sort_table" in params and (len(params) != 1 or not valid_selection(params["sort_table"])):
        raise InvalidProjectQuery
    if "version" in params and "parent" in params:
        raise InvalidProjectQuery
    version = route["version"] or params.get("version")
    if version is not None and not re.fullmatch(r"[0-9]{1,19}", version):
        raise InvalidProjectQuery
    download = index == "export" or (not index and route["format"] is not None)
    filename = None
    subscription = ""
    with (session.snapshot(path) if session else resource_snapshot(path, credential)) as (db, caller):
        if caller is None:
            raise LoginRequired
        project = project_row(db, route["key"], caller)
        wiki = project_wiki(db, project)
        wiki_id = _id(wiki["id"])
        grants = resource_permissions(db, project, "wiki", caller)
        export = "export_wiki_pages" in grants
        edits = "view_wiki_edits" in grants
        if (download and not export) or (version and not edits):
            raise ProjectUnavailable
        key = _text(project["identifier"]) or str(_id(project["id"]))
        base = wiki_base(project)
        create = editor_enabled and project["status"] == 1 and (caller.admin or "edit_wiki_pages" in grants)
        name = _text(project["name"], required=True)
        if index:
            pages = wiki_page_rows(db, wiki_id, _identity(project))
            if any(not page["updated_on"] for page in pages.values()):
                raise ValueError("Missing Wiki update time")
            if not listing:
                _texts(db, wiki_id, pages)
                filename = {"html": "wiki.html", "zip": key + "-wiki.zip", "pdf": key + ".pdf"}[fmt]
        else:
            title = route["title"] or _text(wiki["start_page"], required=True)
            page = _page(db, wiki_id, title)
            if page is None:
                redirect = _redirect(db, wiki_id, title, origin, route["version"], caller, check_wiki=True)
                if redirect:
                    return redirect
                normalized = _titleize(title)
                if (create and not download and not version and title.strip() and re.fullmatch(WIKI_TITLE, normalized)
                        and editable(db, caller, grants, None, normalized)):
                    location = base + quote(normalized, safe=SEGMENT_SAFE) + "/edit"
                    if params.get("parent"):
                        location += "?parent=" + quote(params["parent"], safe="")
                    return WikiRedirect(location.encode("ascii"))
                raise ProjectNotFound
            pid = _id(page["id"])
            row, text = _content(db, pid, version)
            title = _text(page["title"], required=True)
            body = bounded_text(text, MAX_TEXT)
            if body is None:
                raise ValueError("Missing Wiki page body")
            pages = {pid: dict(title=title, version=_id(row["version"]), text=body)}
            if download:
                filename = title + "." + fmt
            elif create and editable(db, caller, grants, page, title):
                pages[pid]["edit"] = True
            if not download and not version and session:
                actions = page_actions(db, caller, project, page, session)
                if files is not None and pages[pid].get("edit") and session.wiki_mode == "edit+files":
                    actions = {"add_attachment": "Add files", **actions}
                pages[pid]["actions"] = actions
                if files is not None:
                    pages[pid]["attachment_link"] = session.attachment_link("wiki_pages", pid)
        if session and not download and not version and project["status"] == 1:
            if listing:
                if editor_enabled:
                    subscription = watch_link(db, caller.uid, "wiki", wiki_id)
            else:
                personal = watch_link(db, caller.uid, "wiki_page", pid) if pages[pid].get("edit") else ""
                delegated = watcher_link(caller, grants, "wiki_page", pid, editor_enabled)
                subscription = " ".join(filter(None, (personal, delegated)))
        if fmt == "zip":
            zone = user_zone(db, caller.user["id"])
        elif not listing and fmt in ("html", "pdf"):
            links, includes = resolve_links(db, caller, project, wiki, ((p["title"], p["text"]) for p in pages.values()))
            if fmt == "pdf" or files is not None:
                add_attachments(db, "WikiPage", pages, "", thumbnails, author_resolver(db, language, caller))
            if files is not None:
                storage = FileChanges(path, files) if download else None
                prepare_images(db, pages, includes, storage=storage, thumbnails=thumbnails)
            formatting = wiki_format(db)
            if session and not download and not version:
                site = dict(db.execute("SELECT name,value FROM settings WHERE name IN ('ui_theme','wiki_tablesort_enabled')"))
                if site.get("ui_theme"):
                    preferences["theme"] = site["ui_theme"]
                if site.get("wiki_tablesort_enabled") == "1":
                    preferences["table_sort"] = params.get("sort_table", "")
                elif "sort_table" in params:
                    raise InvalidProjectQuery
            texts = [page["text"] for group in (pages, includes) for page in group.values()]
            issues = resolve_issues(db, caller, texts, language, formatting) if issue_links else {}
            recent = resolve_recent(db, caller, project, texts)

    # Release the snapshot and token-use transaction before compression or layout.
    items = list(pages.values())
    if listing:
        content = index_html(items, name, base, index, export, create)
    elif fmt == "zip":
        content = _zip(items, zone)
    elif fmt == "txt":
        content = items[0]["text"].encode("utf-8")
    else:
        if not download and not version and items[0].get("edit"):
            items[0]["sections"] = section_levels(items[0]["text"], formatting)
        content = _render(dict(pages=items, project=name, base=base, formatting=formatting, pdf=fmt == "pdf",
                               create=create and not download, links=links, includes=includes, recent=recent, origin=origin,
                               issues=issues, multiple=bool(index), inline=not download, export=export,
                               edits=edits, version=version, **preferences))
    if subscription:
        # Only a navigation link enters the sandbox. The form lives on its own page.
        content = content.replace(b"<main>", f"<main><nav>{subscription}</nav>".encode(), 1)
    policy = CSP
    if files is not None and fmt == "html" and not listing:
        if download:
            policy += b"; img-src data:"
        elif items[0].get("attachments"):
            policy += b" allow-downloads; img-src 'self'"
        elif any(page.get("images") for page in includes.values()):
            policy += b"; img-src 'self'"
    return WikiDocument(content, fmt, filename, policy)
