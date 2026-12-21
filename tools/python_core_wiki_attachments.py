# SPDX-License-Identifier: GPL-2.0-or-later
"""Page-local Wiki attachment selection and verified offline export inputs."""

import base64
import re
from html import unescape
from urllib.parse import unquote_plus

from python_catalog import MAX_ROWS
from python_core_attachments import IMAGE_TYPES, encoded_filename
from python_core_storage import FileChanges
from python_tracker_xml_route import _text
from python_trackers_route import _id

MAX_IMAGE_BYTES = 4 * 1024 * 1024


def image_index(attachments):
    """Rows arrive in ascending (created_on, id) order. The last match wins."""
    images = {}
    for item in attachments:
        name = item["filename"]
        stem, _, extension = name.rpartition(".")
        if not stem or extension.lower() not in IMAGE_TYPES or any(c in name for c in '/\\"'):
            continue
        aid = item["id"]
        path = f"/attachments/download/{aid}"
        # A staged upload may be renamed at save time. Until then only its ID is stable.
        if not item.get("staged"):
            path += "/" + encoded_filename(name)
        images[name.casefold()] = dict(id=aid, src=path, description=item.get("description") or "")
    return images


def preview_images(db, page, staged, excluded):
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
    return image_index(items)


def prepare_images(db, pages, *, storage: FileChanges | None):
    """Restrict each export to verified image candidates from the same Wiki page."""
    candidates = {}
    for pid, page in pages.items():
        images = image_index(page["attachments"])
        if storage is None:
            page["images"] = images
            continue
        page["images"] = {}
        text = page["text"]
        if not images or "!" not in text:
            continue
        decoded = unquote_plus(unescape(text)).casefold()
        for name, item in images.items():
            if name in decoded:
                candidates[item["id"]] = (pid, name, item["description"])
    if not candidates:
        return

    marks = ",".join("?" for _ in candidates)
    rows = db.execute(f"""
        SELECT id, container_id, disk_directory, disk_filename, digest, filesize FROM attachments
        WHERE container_type='WikiPage' AND id IN ({marks})
    """, tuple(candidates)).fetchall()
    remaining = MAX_IMAGE_BYTES
    for row in rows:
        pid, name, description = candidates[row["id"]]
        digest = row["digest"]
        if row["container_id"] != pid or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            continue
        size = row["filesize"]
        if size > remaining:
            raise ValueError("Wiki export image budget exceeded")
        remaining -= size
        chunks = storage.read_verified(db, row, 0, size)
        if chunks:
            data = base64.b64encode(b"".join(chunks)).decode("ascii")
            pages[pid]["images"][name] = dict(description=description, data=data)
