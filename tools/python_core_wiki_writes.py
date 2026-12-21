# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated page, hierarchy and revision writes for the standalone Wiki API."""

import re
import zlib
from datetime import UTC, datetime
from urllib.parse import quote

from python_catalog import MAX_ROWS, WriteOperation, document
from python_core_attachments import add_attachments, author_resolver
from python_core_auth import authenticated_snapshot
from python_core_content_writes import _authorize, _bind, _content_settings, _text_field, _uploads
from python_core_custom_fields import _list_values
from python_core_project_tree import permitted
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, permissions_for, query_parameters
from python_core_resources import project_wiki
from python_core_storage import FileChanges
from python_core_webhooks import DeliveryLimit, enqueue_wiki
from python_core_wiki import SEGMENT_SAFE, _one, _page, _redirect, _titleize, wiki_item
from python_core_wiki_mail import enqueue
from python_core_write_fields import decode_record
from python_core_writes import FieldError, WriteResponse, identifier, validation_errors

FIELDS = {"text", "comments", "version", "title", "parent_id", "parent_title", "wiki_id",
          "is_start_page", "redirect_existing_links", "uploads", "deleted_attachment_ids"}


def _lookup(db, wid, title):
    page = _page(db, wid, title)
    if page:
        return page
    target = _one(db.execute("""
        SELECT redirects_to_wiki_id,redirects_to FROM wiki_redirects
        WHERE wiki_id=? AND lower(title)=lower(?) LIMIT 2
    """, (wid, _titleize(title))).fetchall())
    if not target:
        return None
    if target[0] != wid:
        raise ProjectUnavailable
    page = _page(db, wid, target[1])
    if not page:
        raise ProjectNotFound
    return page


def _parent(db, wid, page_id, attrs):
    if "parent_title" in attrs:
        name = _text_field(attrs["parent_title"])
        if not name or not name.strip():
            return None
        parent = _lookup(db, wid, name)
        if not parent:
            return False
        parent_id = parent["id"]
    else:
        value = attrs["parent_id"]
        if value in (None, ""):
            return None
        parent_id = identifier(value)
    seen = {page_id}
    current = parent_id
    while current is not None:
        if current in seen:
            return False
        if len(seen) > MAX_ROWS:
            raise ValueError("Wiki hierarchy too deep")
        seen.add(current)
        row = db.execute("SELECT parent_id FROM wiki_pages WHERE id=? AND wiki_id=?", (current, wid)).fetchone()
        if not row:
            return False
        current = row[0]
    return parent_id


def _redirects(db, wid, old, title, keep, stamp):
    db.execute("DELETE FROM wiki_redirects WHERE wiki_id=? AND title=?", (wid, title))
    db.execute("UPDATE wiki_redirects SET redirects_to=? WHERE redirects_to_wiki_id=? AND redirects_to=?",
               (title, wid, old))
    if keep:
        db.execute("""
            INSERT INTO wiki_redirects(wiki_id,title,redirects_to_wiki_id,redirects_to,created_on) VALUES(?,?,?,?,?)
        """, (wid, old, wid, title, stamp))


def _revision(db, page_id, uid, current, text, comments, version, stamp):
    if current:
        content_id = current["id"]
        changed = db.execute("""
            UPDATE wiki_contents SET text=?,comments=?,author_id=?,version=?,updated_on=? WHERE id=? AND version=?
        """, (text, comments, uid, version, stamp, content_id, current["version"]))
        if changed.rowcount != 1:
            raise ValueError("Wiki content changed during update")
    else:
        content_id = db.execute("""
            INSERT INTO wiki_contents(page_id,text,comments,author_id,version,updated_on) VALUES(?,?,?,?,?,?)
        """, (page_id, text, comments, uid, version, stamp)).lastrowid
    compressed = db.execute("SELECT 1 FROM settings WHERE name='wiki_compression' AND value='gzip'").fetchone()
    # WikiContentVersion uses a zlib stream even though the setting is named gzip.
    data = zlib.compress(text.encode(), 9) if compressed else text.encode()
    db.execute("""
        INSERT INTO wiki_content_versions(wiki_content_id,page_id,author_id,data,compression,comments,updated_on,version)
        VALUES(?,?,?,?,?,?,?,?)
    """, (content_id, page_id, uid, data, "gzip" if compressed else "", comments, stamp, version))


def _children(db, root, wid, recursive):
    # Rails lists siblings first, then the descendants of each sibling in order.
    pages = []
    pending = [root["id"]]
    seen = set(pending)
    while pending:
        children = db.execute("""
            SELECT id,title,wiki_id FROM wiki_pages WHERE parent_id=? ORDER BY title,id LIMIT ?
        """, (pending.pop(), MAX_ROWS + 1)).fetchall()
        for child in children:
            if child["wiki_id"] != wid or child["id"] in seen or len(seen) >= MAX_ROWS:
                raise ValueError("Inconsistent or oversized Wiki subtree")
            seen.add(child["id"])
            pages.append(child)
        if recursive:
            pending.extend(child["id"] for child in reversed(children))
    return pages


def _snapshot(db, wid, entry):
    page = _page(db, wid, entry["title"])
    if not page or page["id"] != entry["id"]:
        raise ValueError("Wiki page identity changed")
    return page


def _delete(db, storage, project, wid, page, params, hooks, now, protect):
    action = params.get("todo", "nullify")
    if action not in ("nullify", "destroy", "reassign") or ("reassign_to_id" in params) != (action == "reassign"):
        raise InvalidProjectQuery
    parent = None
    if action == "reassign":
        parent = _parent(db, wid, page["id"], {"parent_id": params["reassign_to_id"]})
        if not parent:
            raise InvalidProjectQuery
    children = _children(db, page, wid, action == "destroy")
    limit = DeliveryLimit()
    if parent:
        for child in children:
            db.execute("UPDATE wiki_pages SET parent_id=? WHERE id=?", (parent, child["id"]))
            if hooks:
                enqueue_wiki(db, project, _snapshot(db, wid, child), "wiki_page.updated", limit=limit)
    pages = children if action == "destroy" else []
    for entry in pages + [page]:
        page_id = entry["id"]
        if not protect and db.execute("SELECT 1 FROM wiki_pages WHERE id=? AND protected=1", (page_id,)).fetchone():
            raise ProjectUnavailable
        if hooks:
            enqueue_wiki(db, project, _snapshot(db, wid, entry), "wiki_page.deleted", now, limit=limit)
        storage.remove_container(db, "WikiPage", page_id)
        db.execute("DELETE FROM watchers WHERE watchable_type='WikiPage' AND watchable_id=?", (page_id,))
        db.execute("DELETE FROM wiki_redirects WHERE redirects_to_wiki_id=? AND redirects_to=?", (wid, entry["title"]))
        db.execute("DELETE FROM wiki_content_versions WHERE wiki_content_id IN (SELECT id FROM wiki_contents WHERE page_id=?)",
                   (page_id,))
        db.execute("DELETE FROM wiki_contents WHERE page_id=?", (page_id,))
        db.execute("UPDATE wiki_pages SET parent_id=NULL WHERE parent_id=? AND wiki_id=?", (page_id, wid))
        db.execute("DELETE FROM wiki_pages WHERE id=? AND wiki_id=?", (page_id, wid))
    return WriteResponse(204)


def _save_page(db, wiki, page, title, parent, protected, stamp, attrs, start):
    wid = wiki["id"]
    page_id = page["id"] if page else None
    if not page:
        page_id = db.execute("""
            INSERT INTO wiki_pages(wiki_id,title,parent_id,protected,created_on) VALUES(?,?,?,?,?)
        """, (wid, title, parent, protected, stamp)).lastrowid
    else:
        if title != page["title"]:
            _redirects(db, wid, page["title"], title, attrs.get("redirect_existing_links") != "0", stamp)
        db.execute("UPDATE wiki_pages SET title=?,parent_id=? WHERE id=?", (title, parent, page_id))
    if start and title != wiki["start_page"]:
        db.execute("UPDATE wikis SET start_page=? WHERE id=?", (title, wid))
    return page_id


def _remove_selected(db, storage, page_id, ids):
    if not isinstance(ids, list) or len(ids) > MAX_ROWS:
        raise InvalidProjectQuery
    storage.remove(db, [aid for aid in {identifier(value) for value in ids} if db.execute(
        "SELECT 1 FROM attachments WHERE id=? AND container_type='WikiPage' AND container_id=?", (aid, page_id)
    ).fetchone()])


def change_wiki(path, route, method, credential, query, headers, body, language, *, host, files, thumbnails):
    delete = method == "DELETE"
    params = query_parameters(query, {"todo", "reassign_to_id"} if delete else {"include"})
    if delete and body or params.get("include", "attachments") != "attachments":
        raise InvalidProjectQuery
    origin = "https://" + host.decode("ascii")
    operation = WriteOperation.DELETE_WIKI if delete else WriteOperation.SAVE_WIKI
    permission = "delete_wiki_pages" if delete else "edit_wiki_pages"
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=operation) as (db, caller)):
        project, roles = _authorize(db, caller, route["key"], "wiki", permission)
        pid, uid = project["id"], caller.user["id"]
        if delete and not permitted(db, caller, pid, permission):
            raise ProjectUnavailable
        wiki = project_wiki(db, project)
        wid = wiki["id"]
        title = _titleize(route["title"] if route["title"].strip() else wiki["start_page"])
        page = _page(db, wid, title)
        if not page and delete:
            redirect = _redirect(db, wid, title, origin, None, caller)
            if redirect:
                return WriteResponse(302, location=redirect.location)
            raise ProjectNotFound
        if not page:
            page = _lookup(db, wid, title)
        page_id = page["id"] if page else None
        grants = permissions_for(roles)
        protect = caller.admin or "protect_wiki_pages" in grants and caller.permits_scope("protect_wiki_pages")
        protected = (db.execute("SELECT protected FROM wiki_pages WHERE id=?", (page_id,)).fetchone()[0]
                     if page else title.lower() == "sidebar")
        if protected and not protect:
            raise ProjectUnavailable
        settings = _content_settings(db)
        hooks = settings.get("webhooks_enabled") == "1"
        now = datetime.now(UTC)
        if delete:
            return _delete(db, storage, project, wid, page, params, hooks, now, protect)
        attrs = decode_record("wiki_page", headers, body)
        if attrs.keys() - FIELDS or "wiki_id" in attrs and identifier(attrs["wiki_id"]) != wid:
            raise InvalidProjectQuery
        current = _one(db.execute("SELECT id,text,version FROM wiki_contents WHERE page_id=? LIMIT 2", (page_id,)).fetchall())
        text, comments = _text_field(attrs.get("text")), _text_field(attrs.get("comments"))
        errors = []
        if not text or not text.strip():
            errors.append(FieldError("text", "blank"))
        if comments and len(comments) > 1024:
            errors.append(FieldError("comments", "too_long", 1024))
        uploads = _uploads(db, uid, attrs.get("uploads", []), settings, errors)
        parent = page["parent_id"] if page else None
        title = page["title"] if page else title
        if not page or permitted(db, caller, pid, "rename_wiki_pages"):
            if "title" in attrs:
                title = _titleize(_text_field(attrs["title"]) or "")
            if "parent_id" in attrs or "parent_title" in attrs:
                parent = _parent(db, wid, page_id, attrs)
        duplicate = _page(db, wid, title)
        if (errors or parent is False or not re.fullmatch(r"[^./\\\x00-\x1f\x7f]{1,255}", title)
                or duplicate and duplicate["id"] != page_id):
            return validation_errors(db, uid, language, errors, route["format"])
        changed = not current or current["text"] != text
        version = current["version"] if current else 1
        supplied = identifier(attrs["version"]) if attrs.get("version") is not None else version
        if current and changed and supplied != version:
            return WriteResponse(409)
        stamp = now.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
        if uploads:
            storage.inventory(db, uploads)
        start = page and wiki["start_page"] == page["title"]
        if "is_start_page" in attrs and permitted(db, caller, pid, "manage_wiki"):
            start = attrs["is_start_page"] in ("1", True)
        page_id = _save_page(db, wiki, page, title, parent, protected, stamp, attrs, start)
        if "deleted_attachment_ids" in attrs and (caller.admin or
                "delete_wiki_pages_attachments" in grants and caller.permits_scope("delete_wiki_pages_attachments")):
            _remove_selected(db, storage, page_id, attrs["deleted_attachment_ids"])
        if changed:
            _revision(db, page_id, uid, current, text, comments, supplied + int(bool(current)), stamp)
        _bind(db, uid, "WikiPage", page_id, uploads)
        saved = _page(db, wid, title)
        event = "wiki_content_updated" if current else "wiki_content_added"
        if changed and event in _list_values(settings.get("notified_events")):
            enqueue(db, project, caller, wid, saved, event, current["text"] if current else None)
        if hooks:
            submitted = None if changed else (uid, comments, supplied)
            enqueue_wiki(db, project, saved, "wiki_page.updated" if page else "wiki_page.created", submitted=submitted)
        if page:
            return WriteResponse(204)
        resolve = author_resolver(db, language, caller)
        item = wiki_item(db, project, saved, resolve)
        if "include" in params:
            add_attachments(db, "WikiPage", {page_id: item}, origin, thumbnails, resolve)
        key = project["identifier"] or str(pid)
        location = f'/projects/{pid if key.isdigit() else key}/wiki/{quote(title, safe=SEGMENT_SAFE)}'
        return WriteResponse(201, document("wiki_page", item, route["format"]), location.encode("ascii"))
