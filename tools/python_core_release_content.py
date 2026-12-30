# SPDX-License-Identifier: GPL-2.0-or-later
"""Prepare authorized release content before sending Wiki text to the isolated renderer."""

from collections import defaultdict
from dataclasses import dataclass, replace
from html import escape
import json
from urllib.parse import quote

from python_catalog import MAX_BODY
from python_core_attachments import add_attachments, author_resolver
from python_core_issue_bulk_form import page
from python_core_projects import ProjectNotFound, ProjectUnavailable, add_custom_fields, project_row
from python_core_resources import project_wiki, resource_permissions
from python_core_wiki_attachments import prepare_images
from python_core_wiki_export import _render, wiki_format
from python_core_wiki_issues import resolve_issues
from python_core_wiki_links import MAX_PROJECTS, _destinations, _read_includes, _resolve_batch, resolve_links, wiki_base
from python_core_wiki_names import SEGMENT_SAFE
from python_core_wiki_recent import resolve_recent
from python_core_wiki_render import MAX_OUTPUT


@dataclass(frozen=True)
class ReleaseOptions:
    wiki: bool
    issues: bool
    files: bool
    upload: bool
    downloads: bool
    thumbnails: str
    wiki_downloads: bool
    create_issues: bool = False
    time_entries: bool = False


@dataclass
class ReleasePage:
    parts: list
    extras: dict
    payload: dict

    def render(self):
        # The caller has released its SQLite snapshot before starting the renderer.
        fragments = json.loads(_render(self.payload)) if self.payload else {}
        rendered = []
        for part in self.parts:
            if isinstance(part, str):
                rendered.append(part)
                continue
            rendered.append(self.extras[part])
            if str(part) in fragments:
                rendered.append(f'<div class="wiki wiki-page">{fragments[str(part)]}</div>')
        document = page(rendered)
        return replace(document, policy=document.policy + b"; img-src 'self'") if fragments else document


def _wiki_sources(db, caller, entries):
    """Resolve Version#wiki_page titles in the owning Wiki, following one authorized redirect."""
    by_owner = defaultdict(dict)
    for vid, row in entries.items():
        title = row["wiki_page_title"]
        if title and title.strip():
            by_owner[row["project_id"]][vid] = ("", title)
    if len(by_owner) > MAX_PROJECTS:
        raise ValueError("Too many Wiki projects")
    sources = defaultdict(dict)
    for pid, refs in by_owner.items():
        try:
            owner = project_row(db, str(pid), caller)
            resource_permissions(db, owner, "wiki", caller)
            wiki = project_wiki(db, owner)
        except (ProjectNotFound, ProjectUnavailable):
            continue
        resolved = _resolve_batch(db, caller, set(refs.values()), wiki["id"], *_destinations(db, caller, owner, wiki))
        for vid, ref in refs.items():
            if ref in resolved:
                _, wid, row = resolved[ref]
                if row:
                    sources[wid][vid] = row
    if len(sources) > MAX_PROJECTS:
        raise ValueError("Too many redirected Wikis")
    return sources


def _wiki_payload(db, caller, entries, extras, options, language):
    groups, texts = [], []
    remaining = MAX_BODY
    for wid, refs in _wiki_sources(db, caller, entries).items():
        pid = db.execute("SELECT project_id FROM wikis WHERE id=?", (wid,)).fetchone()[0]
        owner = project_row(db, str(pid), caller)
        wiki = project_wiki(db, owner)
        requested = {r["id"]: ("", r["title"]) for r in refs.values()}
        pages, remaining = _read_includes(db, requested, remaining)
        if not pages:
            continue
        links, includes = resolve_links(db, caller, owner, wiki,
                                        ((p["current"][1], p["text"]) for p in pages.values()))
        remaining -= sum(len(p["text"].encode()) for p in includes.values())
        if remaining < 0:
            raise ValueError("Excessive release Wiki content")
        if options.wiki_downloads:
            prepare_images(db, {}, pages | includes, storage=None, thumbnails=options.thumbnails)
            for page_id in pages.keys() & includes.keys():
                pages[page_id]["images"] = includes[page_id]["images"]
        sources = [p["text"] for group in (pages, includes) for p in group.values()]
        texts.extend(sources)
        versions = {}
        for vid, row in refs.items():
            if row["id"] not in pages:
                continue
            title = row["title"]
            versions[vid] = row["id"]
            url = wiki_base(owner) + quote(title, safe=SEGMENT_SAFE)
            extras[vid] += f'<p><a href="{escape(url)}">Wiki · {escape(title.replace("_", " "))}</a></p>'
        groups.append(dict(versions=versions, pages=pages, links=links, includes=includes,
                           recent=resolve_recent(db, caller, owner, sources)))
    if not groups:
        return {}
    formatting = wiki_format(db)
    issues = resolve_issues(db, caller, texts, language, formatting) if options.issues else {}
    payload = dict(releases=groups, formatting=formatting, issues=issues)
    remaining = MAX_OUTPUT
    for chunk in json.JSONEncoder(ensure_ascii=False).iterencode(payload):
        remaining -= len(chunk.encode())
        if remaining < 0:
            raise ValueError("Excessive release rendering input")
    return payload


def _release_files(db, caller, entries, extras, options, language):
    allowed = {}
    owners = {}
    for vid, row in entries.items():
        pid = row["project_id"]
        if pid not in owners:
            try:
                owner = project_row(db, str(pid), caller)
                grants = resource_permissions(db, owner, "files", caller)
                owners[pid] = options.upload and owner["status"] == 1 and (caller.admin or "manage_files" in grants)
            except (ProjectNotFound, ProjectUnavailable):
                owners[pid] = None
        if owners[pid] is not None:
            allowed[vid] = {}
    if not allowed:
        return
    add_attachments(db, "Version", allowed, "", options.thumbnails, author_resolver(db, language, caller))
    for vid, item in allowed.items():
        pid = entries[vid]["project_id"]
        if owners[pid]:
            extras[vid] += f'<p><a href="/projects/{pid}/files/new?version_id={vid}">Add release files</a></p>'
        if not item["attachments"]:
            continue
        lines = [f'<section class="release-files"><h3><a href="/projects/{pid}/files#version-{vid}">Release files</a></h3><ul>']
        for attachment in item["attachments"]:
            name = escape(attachment["filename"])
            if options.downloads:
                name = f'<a download href="{escape(attachment["content_url"])}">{name}</a>'
            lines.append(f'<li>{name} <small>{attachment["filesize"]:,} B</small></li>')
        extras[vid] += "".join(lines) + "</ul></section>"


def release_page(db, caller, access, entries, parts, options, language):
    roles = {vid: access.roles[v["project_id"]] for vid, v in entries.items()}
    items = {vid: {} for vid in entries}
    add_custom_fields(db, "Version", items, roles, admin=caller.admin)
    extras = {}
    for vid, item in items.items():
        fields = []
        for field in item.get("custom_fields", []):
            value = field.get("value")
            label = ", ".join(map(str, value)) if isinstance(value, list) else str(value or "")
            fields.append(f'<dt>{escape(field["name"])}</dt><dd>{escape(label)}</dd>')
        extras[vid] = "<dl>" + "".join(fields) + "</dl>" if fields else ""
    if options.files and caller.permits_scope("view_files") and caller.permits_scope("view_project"):
        _release_files(db, caller, entries, extras, options, language)
    payload = {}
    if options.wiki and caller.permits_scope("view_wiki_pages"):
        payload = _wiki_payload(db, caller, entries, extras, options, language)
    return ReleasePage(parts, extras, payload)
