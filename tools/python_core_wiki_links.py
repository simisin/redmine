# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve only referenced Wiki destinations inside the caller's read snapshot."""

import re
from collections import defaultdict
from html import unescape
from urllib.parse import quote

from python_catalog import MAX_ROWS
from python_core_projects import ProjectNotFound, ProjectUnavailable, project_row
from python_core_resources import project_wiki, resource_permissions
from python_core_wiki import WIKI_TITLE
from python_core_wiki_names import SEGMENT_SAFE, WIKI_LINK, _titleize, link_name, title_key
from python_tracker_xml_route import _text
from python_trackers_route import _id

MAX_PROJECTS = 32


def wiki_base(project):
    key = _text(project["identifier"]) or str(_id(project["id"]))
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
        raise ValueError("Invalid Wiki project identifier")
    return "/projects/" + (str(project["id"]) if key.isdigit() else key) + "/wiki/"


def _references(texts):
    refs = set()
    for text in texts:
        for match in WIKI_LINK.finditer(text):
            if match[1]:
                continue
            # CommonMark decodes character references before passing text to the HTML parser.
            for target in {match[2], unescape(match[2])}:
                if target.startswith("#"):
                    continue
                project, page, _ = link_name(target)
                refs.add((project, page))
                if len(refs) > MAX_ROWS:
                    raise ValueError("Too many Wiki link destinations")
    return refs


def _project_id(db, name):
    matches = db.execute("""
        SELECT id, identifier FROM projects WHERE identifier=? OR name=?
        ORDER BY (identifier=?) DESC LIMIT 2
    """, (name, name, name)).fetchall()
    if not matches or len(matches) == 2 and matches[0]["identifier"] != name:
        return None
    return _id(matches[0]["id"])


def _lookup(db, requested, *, redirects=False):
    """Read titles once per Wiki, even if many pages link to the same target."""
    table = "wiki_redirects" if redirects else "wiki_pages"
    columns = "title, redirects_to_wiki_id, redirects_to" if redirects else "title"
    result = {}
    for wid, keys in requested.items():
        if not keys:
            continue
        marks = ",".join("?" for _ in keys)
        rows = db.execute(
            f"SELECT {columns} FROM {table} WHERE wiki_id=? AND lower(title) IN ({marks}) LIMIT ?",
            (wid, *keys, len(keys) + 1),
        ).fetchall()
        for row in rows:
            key = wid, title_key(_text(row["title"], required=True))
            if key in result:
                raise ValueError("Ambiguous Wiki link")
            result[key] = row
    return result


def resolve_links(db, caller, project, wiki, texts):
    """Return requested paths and local canonical titles, never target content or credentials."""
    refs = _references(texts)
    if not refs:
        return {}
    source = _id(wiki["id"])
    names = {name for name, _ in refs if name}
    if len(names) > MAX_PROJECTS:
        raise ValueError("Too many linked projects")
    projects = {project["id"]: source}
    bases = {source: wiki_base(project)}
    starts = {source: wiki["start_page"]}

    def destination(pid):
        if pid is None:
            return None
        if pid not in projects:
            if len(projects) > MAX_PROJECTS:
                raise ValueError("Too many linked projects")
            try:
                target = project_row(db, str(pid), caller)
                resource_permissions(db, target, "wiki", caller)
                other = project_wiki(db, target)
                wid = _id(other["id"])
                bases[wid] = wiki_base(target)
                starts[wid] = other["start_page"]
                projects[pid] = wid
            except (ProjectNotFound, ProjectUnavailable):
                projects[pid] = None
        return projects[pid]

    wikis = {name: destination(_project_id(db, name)) for name in names}
    wikis[""] = source
    targets = {}
    requested = defaultdict(set)
    for name, page in refs:
        wid = wikis[name]
        if wid is None:
            continue
        title = _titleize(page if page.strip() else starts[wid])
        if not re.fullmatch(WIKI_TITLE, title):
            continue
        key = title_key(title)
        requested[wid].add(key)
        path = bases[wid] + quote(title, safe=SEGMENT_SAFE) if page.strip() else bases[wid].rstrip("/")
        targets[name, page] = (wid, key, path)
    pages = _lookup(db, requested)
    for wid, key in pages:
        requested[wid].discard(key)
    aliases = _lookup(db, requested, redirects=True)
    moved = defaultdict(set)
    next_page = {}
    if aliases and caller.permits_scope("view_project"):
        # WikiRedirect#target_page follows exactly one hop. Check the target Wiki separately.
        ids = {_id(row["redirects_to_wiki_id"]) for row in aliases.values()}
        marks = ",".join("?" for _ in ids)
        owners = db.execute(f"SELECT id, project_id FROM wikis WHERE id IN ({marks})", tuple(ids)).fetchall()
        visible = {wid for wid, pid in owners if destination(pid) == wid}
        for key, row in aliases.items():
            wid = row["redirects_to_wiki_id"]
            if wid in visible:
                name = title_key(_titleize(_text(row["redirects_to"], required=True)))
                moved[wid].add(name)
                next_page[key] = (wid, name)
    redirected = _lookup(db, moved)
    result = {}
    for (name, page), (wid, key, path) in targets.items():
        row = pages.get((wid, key))
        local = wid == source
        if (wid, key) in aliases:
            target = next_page.get((wid, key))
            row = redirected.get(target)
            if row is None:
                continue
            local = target[0] == source
        item = {"path": path, "missing": row is None, "local": local}
        if local and row:
            item["title"] = row["title"]
        result.setdefault(name, {})[page] = item
    return result
