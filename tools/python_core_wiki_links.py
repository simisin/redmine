# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve only referenced Wiki destinations inside the caller's read snapshot."""

import re
from collections import defaultdict
from html import unescape
from urllib.parse import quote

from python_catalog import MAX_BODY, MAX_ROWS
from python_core_projects import ProjectNotFound, ProjectUnavailable, project_row
from python_core_resources import project_wiki, resource_permissions
from python_core_wiki import MAX_TEXT, WIKI_TITLE, bounded_text
from python_core_wiki_names import (
    MAX_INCLUDE_DEPTH, SEGMENT_SAFE, WIKI_LINK, WIKI_MACRO, _titleize, child_options, include_target, link_name, title_key,
)
from python_tracker_xml_route import _text
from python_trackers_route import _id

MAX_PROJECTS = 32
MAX_CHILD_ROWS = 4096


def wiki_base(project):
    key = _text(project["identifier"]) or str(_id(project["id"]))
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
        raise ValueError("Invalid Wiki project identifier")
    return "/projects/" + (str(project["id"]) if key.isdigit() else key) + "/wiki/"


def _references(pages, depths):
    refs = set()
    includes = set()
    for current, text in pages:
        for call in WIKI_MACRO.finditer(text):
            if call["escaped"] or call["block"]:
                continue
            if call["name"].lower() == "include":
                target = include_target(call)
                includes.add(target)
                refs.add(target)
            elif call["name"].lower() == "child_pages":
                target, _, depth = child_options(call, current)
                if target:
                    refs.add(target)
                    depths[target] = max(depths.get(target, 0), min(depth or MAX_ROWS, MAX_ROWS))
            if len(refs) > MAX_ROWS:
                raise ValueError("Too many Wiki link destinations")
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
    return refs, includes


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
    columns = "title, redirects_to_wiki_id, redirects_to" if redirects else "id, title"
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


def _descendants(db, wid, root, depth):
    """Use ordinary snapshot reads, batching all parents at a given level."""
    if not db.execute("SELECT page_id FROM wiki_contents WHERE page_id=? LIMIT 1", (root["id"],)).fetchone():
        return None
    parents = {_id(root["id"]): root["title"]}
    pages = [dict(title=root["title"], level=0)]
    tree = dict(root=root["title"], pages=pages)
    seen = {title_key(root["title"])}
    for level in range(1, depth + 1):
        marks = ",".join("?" for _ in parents)
        rows = db.execute(
            f"SELECT id, title, parent_id FROM wiki_pages WHERE wiki_id=? AND parent_id IN ({marks}) "
            "ORDER BY title LIMIT ?", (wid, *parents, MAX_ROWS + 1 - len(pages)),
        ).fetchall()
        if not rows:
            break
        # Source scanning also sees examples in code. Only the renderer knows
        # whether a call actually needs this level.
        if len(pages) + len(rows) > MAX_ROWS:
            tree["incomplete"] = level
            break
        children = {}
        for row in rows:
            title = _text(row["title"], required=True)
            key = title_key(title)
            if key in seen or not re.fullmatch(WIKI_TITLE, title):
                tree["incomplete"] = level
                return tree
            seen.add(key)
            children[_id(row["id"])] = title
            pages.append(dict(title=title, level=level, parent={"title": parents[row["parent_id"]]}))
        parents = children
    return tree


def _destinations(db, caller, project, wiki):
    """Share project permissions and Wiki metadata across all levels of an inclusion."""
    source = _id(wiki["id"])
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

    return destination, bases, starts


def _resolve_batch(db, caller, refs, source, destination, bases, starts):
    names = {name for name, _ in refs if name}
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
            wid = target[0]
            local = wid == source
        item = {"path": path, "missing": row is None, "local": local}
        if local and row:
            item["title"] = row["title"]
        result[name, page] = item, wid, row
    return result


def _read_includes(db, requested, remaining):
    marks = ",".join("?" for _ in requested)
    pages = {}
    for row in db.execute(f"SELECT page_id, text FROM wiki_contents WHERE page_id IN ({marks})", tuple(requested)):
        pid = row["page_id"]
        text = bounded_text(row["text"], min(MAX_TEXT, remaining))
        if pid in pages or text is None:
            raise ValueError("Invalid included Wiki content")
        remaining -= len(text.encode())
        pages[pid] = dict(text=text, current=requested[pid])
    return pages, remaining


def resolve_links(db, caller, project, wiki, sources):
    """Read only authorized destinations, once per target and once per included page ID."""
    source = _id(wiki["id"])
    destination, bases, starts = _destinations(db, caller, project, wiki)
    pending = [(("", title) if title else None, text) for title, text in sources]
    remaining = MAX_BODY - sum(len(text.encode()) for _, text in pending)
    seen, loaded = set(), set()
    resolved, depths, includes = {}, {}, {}
    for level in range(MAX_INCLUDE_DEPTH + 1):
        refs, calls = _references(pending, depths)
        new = refs - seen
        seen.update(new)
        if len(seen) > MAX_ROWS or len({name for name, _ in seen if name}) > MAX_PROJECTS:
            raise ValueError("Too many Wiki destinations")
        if new:
            resolved.update(_resolve_batch(db, caller, new, source, destination, bases, starts))
        requested = {}
        for target in sorted(calls):
            if target in resolved:
                item, _, row = resolved[target]
                if row:
                    pid = _id(row["id"])
                    item["include"] = pid
                    if pid not in loaded:
                        requested[pid] = target
        # The renderer distinguishes real calls from examples in code at the depth limit.
        if not requested or level == MAX_INCLUDE_DEPTH:
            break
        batch, remaining = _read_includes(db, requested, remaining)
        loaded.update(requested)
        includes.update(batch)
        pending = [(page["current"], page["text"]) for page in batch.values()]

    result = {}
    remaining = MAX_CHILD_ROWS
    for (name, page), (item, wid, row) in resolved.items():
        if row and (name, page) in depths:
            tree = _descendants(db, wid, row, depths[name, page])
            if tree:
                remaining -= len(tree["pages"])
                if remaining < 0:
                    raise ValueError("Excessive Wiki child hierarchies")
                item["children"] = dict(tree, base=bases[wid])
        result.setdefault(name, {})[page] = item
    return result, includes
