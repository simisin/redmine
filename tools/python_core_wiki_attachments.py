# SPDX-License-Identifier: GPL-2.0-or-later
"""Page-local Wiki attachment selection and verified offline export inputs."""

import base64
import re
from html import unescape
from urllib.parse import unquote_plus

from python_catalog import MAX_ROWS
from python_core_attachments import IMAGE_TYPES, encoded_filename, thumbnail_kind
from python_core_storage import FileChanges
from python_core_wiki_names import reference_macros, thumbnail_options
from python_tracker_xml_route import _text
from python_trackers_route import _id

MAX_IMAGE_BYTES = 4 * 1024 * 1024


def image_index(attachments, thumbnails="none"):
    """Rows arrive in ascending (created_on, id) order. The last match wins."""
    images = {}
    for item in attachments:
        name = item["filename"]
        stem, _, extension = name.rpartition(".")
        kind = thumbnail_kind(name, thumbnails)
        if not stem or (extension.lower() not in IMAGE_TYPES and not kind) or any(c in name for c in '/\\"'):
            continue
        aid = item["id"]
        path = f"/attachments/download/{aid}"
        # A staged upload may be renamed at save time. Until then only its ID is stable.
        if not item.get("staged"):
            path += "/" + encoded_filename(name)
        images[name.casefold()] = dict(id=aid, filename=name, src=path, thumbnail=kind,
                                       description=item.get("description") or "")
    return images


def preview_images(db, page, staged, excluded, thumbnails):
    """Only include staged IDs already validated for the authenticated author."""
    if len(staged) > MAX_ROWS:
        raise ValueError("Too many staged images")
    marks = ",".join("?" for _ in staged) or "NULL"
    rows = db.execute(f"""
        SELECT id, filename, description FROM attachments
        WHERE (container_type='WikiPage' AND container_id=?) OR id IN ({marks})
        ORDER BY created_on, id LIMIT ?
    """, (page["id"] if page else None, *staged, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many Wiki attachments")
    items = []
    for row in rows:
        aid = _id(row["id"])
        if aid in staged:
            filename, _, description = staged[aid]
            items.append(dict(id=aid, filename=filename, description=description, staged=True))
        elif aid not in excluded:
            items.append(dict(id=aid, filename=_text(row["filename"], required=True),
                              description=_text(row["description"])))
    return image_index(items, thumbnails)


def _included_images(db, ids, limit):
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    rows = db.execute(f"""
        SELECT id, container_id, filename, description FROM attachments
        WHERE container_type='WikiPage' AND container_id IN ({marks})
        ORDER BY created_on, id LIMIT ?
    """, (*ids, limit + 1)).fetchall()
    if len(rows) > limit:
        raise ValueError("Too many included Wiki attachments")
    items = {pid: [] for pid in ids}
    for row in rows:
        items[row["container_id"]].append(dict(id=_id(row["id"]), filename=_text(row["filename"], required=True),
                                               description=_text(row["description"])))
    return items


def prepare_images(db, pages, includes, *, storage: FileChanges | None, thumbnails, remaining=None):
    """Restrict each export to verified image candidates from the same Wiki page."""
    candidates = {}
    attachments = {pid: page["attachments"] for pid, page in pages.items()}
    limit = MAX_ROWS - sum(map(len, attachments.values()))
    attachments.update(_included_images(db, includes.keys() - pages.keys(), limit))
    for pid, rows in attachments.items():
        images = image_index(rows, thumbnails)
        # A historical version may include the current version of the same page.
        index = images if storage is None else {}
        sources = [group[pid] for group in (pages, includes) if pid in group]
        for page in sources:
            page["images"] = index
        if storage is None:
            continue
        text = "\n".join(page["text"] for page in sources)
        if not images:
            continue
        _collect_images(candidates, pid, index, images, text, thumbnails)
    _embed_images(db, storage, "WikiPage", candidates, MAX_IMAGE_BYTES if remaining is None else remaining)


def issue_images(db, storage, iid, attachments, blocks, thumbnails, includes):
    """Share one PDF budget across the issue and its independently authorized Wiki pages."""
    candidates, index = {}, {}
    _collect_images(candidates, iid, index, image_index(attachments, thumbnails), "\n".join(blocks), thumbnails)
    remaining = _embed_images(db, storage, "Issue", candidates, MAX_IMAGE_BYTES)
    if includes:
        prepare_images(db, {}, includes, storage=storage, thumbnails=thumbnails, remaining=remaining)
    return index


def _collect_images(candidates, pid, index, images, text, thumbnails):
    requested = set()
    if thumbnails != "none":
        for call in reference_macros(text):
            if call["name"].lower() == "thumbnail":
                filename, size, _ = thumbnail_options(call)
                if size:
                    requested.add(filename.casefold())
    decoded = unquote_plus(unescape(text)).casefold() if "!" in text else ""
    for name, item in images.items():
        if name in requested or (item["thumbnail"] != "pdf" and name in decoded):
            candidates[item["id"]] = (pid, index, name, item)


def _embed_images(db, storage, container, candidates, remaining):
    if not candidates:
        return remaining

    marks = ",".join("?" for _ in candidates)
    rows = db.execute(f"""
        SELECT id, container_id, disk_directory, disk_filename, digest, filesize FROM attachments
        WHERE container_type=? AND id IN ({marks})
    """, (container, *candidates)).fetchall()
    for row in rows:
        pid, index, name, item = candidates[row["id"]]
        digest = row["digest"]
        if row["container_id"] != pid or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            continue
        size = row["filesize"]
        if type(size) is not int or not 0 <= size <= remaining:
            raise ValueError("Wiki export image budget exceeded")
        remaining -= size
        chunks = storage.read_verified(db, row, 0, size)
        if chunks:
            data = base64.b64encode(b"".join(chunks)).decode("ascii")
            index[name] = dict(id=item["id"], filename=item["filename"], thumbnail=item["thumbnail"],
                               description=item["description"], data=data)
    return remaining
