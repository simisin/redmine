# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated page, hierarchy and revision writes for the standalone Wiki API."""

import re
import sqlite3
import zlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

from python_catalog import MAX_ROWS, WriteOperation, document
from python_core_attachments import add_attachments, author_resolver
from python_core_auth import authenticated_snapshot
from python_core_content_writes import _authorize, _bind, _content_settings, _text_field, _uploads
from python_core_custom_fields import _list_values
from python_core_issues import editor_snapshot
from python_core_project_tree import permitted
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, permissions_for, query_parameters, timestamp,
)
from python_core_resources import project_wiki
from python_core_storage import FileChanges
from python_core_webhooks import DeliveryLimit, enqueue_wiki
from python_core_wiki import (
    MAX_TEXT, SEGMENT_SAFE, WIKI_TITLE, _content, _one, _page, _redirect, _titleize, bounded_text, wiki_item, wiki_location,
)
from python_core_wiki_mail import enqueue
from python_core_wiki_sections import update_section
from python_core_write_fields import decode_files, decode_record, decode_wiki
from python_core_writes import FieldError, WriteResponse, decode_body, identifier, unique_fields, validation_errors

PAGE_FIELDS = {"title", "parent_id", "parent_title", "wiki_id", "is_start_page",
               "redirect_existing_links", "deleted_attachment_ids"}
FIELDS = PAGE_FIELDS | {"text", "comments", "version", "uploads"}

ACTIONS = {
    "protect": (WriteOperation.PROTECT_WIKI, "protect_wiki_pages"),
    "destroy_version": (WriteOperation.DELETE_WIKI_REVISION, "delete_wiki_pages"),
    "rename": (WriteOperation.RENAME_WIKI, "rename_wiki_pages", "manage_wiki"),
    "add_attachment": (WriteOperation.ADD_WIKI_ATTACHMENTS, "edit_wiki_pages"),
}


@dataclass(frozen=True)
class WikiAccess:
    project: sqlite3.Row
    wiki: sqlite3.Row
    grants: set[str]

    @property
    def wid(self):
        return self.wiki["id"]

    @property
    def pid(self):
        return self.project["id"]


def _access(db, caller, key, permission, *alternatives):
    project, roles = _authorize(db, caller, key, "wiki", permission, *alternatives)
    if permission != "edit_wiki_pages" and not any(
            permitted(db, caller, project["id"], name) for name in (permission, *alternatives)):
        raise ProjectUnavailable
    return WikiAccess(project, project_wiki(db, project), permissions_for(roles))


def _other_wiki(db, caller, wid, permission):
    owner = db.execute("SELECT project_id FROM wikis WHERE id=?", (wid,)).fetchone()
    if not owner:
        raise ProjectNotFound
    access = _access(db, caller, str(owner[0]), permission)
    if access.wid != wid:
        raise ValueError("Inconsistent Wiki owner")
    return access


def _destination(db, caller, source, attrs):
    # WikiPage.safe_attributes= ignores disallowed targets and applies other fields locally.
    if attrs.get("wiki_id") in (None, ""):
        return source
    wid = identifier(attrs["wiki_id"])
    if wid == source.wid:
        return source
    try:
        return _other_wiki(db, caller, wid, "rename_wiki_pages")
    except (ProjectNotFound, ProjectUnavailable):
        return source


def _lookup(db, source, title, *, editor=None):
    page = _page(db, source.wid, title)
    if page:
        return source, page
    target = _one(db.execute("""
        SELECT redirects_to_wiki_id,redirects_to FROM wiki_redirects
        WHERE wiki_id=? AND lower(title)=lower(?) LIMIT 2
    """, (source.wid, _titleize(title))).fetchall())
    if not target:
        return source, None
    wid, name = target
    if not isinstance(name, str) or not name or type(wid) is not int or wid <= 0:
        raise ValueError("Invalid Wiki redirect")
    if wid != source.wid:
        if not editor:
            # A parent must belong to the same Wiki.
            return source, None
        source = _other_wiki(db, editor, wid, "edit_wiki_pages")
    page = _page(db, wid, name)
    if not page:
        raise ProjectNotFound
    return source, page


def _parent(db, target, page_id, attrs):
    if "parent_title" in attrs:
        name = _text_field(attrs["parent_title"])
        if not name or not name.strip():
            return None
        _, parent = _lookup(db, target, name)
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
        row = db.execute("SELECT parent_id FROM wiki_pages WHERE id=? AND wiki_id=?", (current, target.wid)).fetchone()
        if not row:
            return False
        current = row[0]
    return parent_id


def _redirects(db, source, wid, old, title, keep, stamp):
    db.execute("DELETE FROM wiki_redirects WHERE wiki_id=? AND title=?", (wid, title))
    db.execute("""UPDATE wiki_redirects SET redirects_to_wiki_id=?,redirects_to=?
                  WHERE redirects_to_wiki_id=? AND redirects_to=?""", (wid, title, source, old))
    if keep:
        db.execute("""
            INSERT INTO wiki_redirects(wiki_id,title,redirects_to_wiki_id,redirects_to,created_on) VALUES(?,?,?,?,?)
        """, (source, old, wid, title, stamp))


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
            SELECT id,title,wiki_id,parent_id FROM wiki_pages WHERE parent_id=? ORDER BY title,id LIMIT ?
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


def _delete(db, storage, source, page, params, hooks, now, protect):
    project, wid = source.project, source.wid
    action = params.get("todo", "nullify")
    if action not in ("nullify", "destroy", "reassign") or ("reassign_to_id" in params) != (action == "reassign"):
        raise InvalidProjectQuery
    parent = None
    if action == "reassign":
        parent = _parent(db, source, page["id"], {"parent_id": params["reassign_to_id"]})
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
        if not protect and db.execute("SELECT 1 FROM wiki_pages WHERE id=? AND protected=TRUE", (page_id,)).fetchone():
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


def _protection_flag(query, headers, body):
    if body:
        if query:
            raise InvalidProjectQuery

        def xml_flag(root):
            if root.tag != "protected" or root.attrib or len(root):
                raise InvalidProjectQuery
            return {"protected": root.text}

        params = decode_body(headers, body, json_fields=lambda data: data, xml_fields=xml_flag,
                             form_fields=unique_fields)
    else:
        params = query_parameters(query, {"protected"})
    if not isinstance(params, dict) or params.keys() != {"protected"}:
        raise InvalidProjectQuery
    value = params["protected"]
    if type(value) is bool:
        return value
    if type(value) in (int, str) and value in (0, 1, "0", "1"):
        return str(value) == "1"
    raise InvalidProjectQuery


def _delete_revision(db, storage, source, page, number, hooks, protect):
    page_id = page["id"]
    current = _one(db.execute(
        "SELECT id,version FROM wiki_contents WHERE page_id=? LIMIT 2", (page_id,)
    ).fetchall())
    if not current:
        raise ProjectNotFound
    cid = current["id"]
    # The original schema has no uniqueness or foreign key constraints on versions.
    # Both server schemas enforce an integer type. SQLite also needs a storage-class check.
    integer = "" if hasattr(db, "engine") else "AND typeof(version)='integer'"
    history = db.execute(f"""
        SELECT count(*) AS total,count(DISTINCT version) AS versions,max(version) AS latest,
               count(CASE WHEN page_id=? {integer} AND version>0 THEN 1 END) AS valid
        FROM wiki_content_versions WHERE wiki_content_id=?
    """, (page_id, cid)).fetchone()
    if not history["total"]:
        raise ProjectNotFound
    if (history["valid"] != history["total"] or history["versions"] != history["total"]
            or history["latest"] != current["version"]):
        raise ValueError("Inconsistent Wiki revision history")
    removed = db.execute(
        "DELETE FROM wiki_content_versions WHERE wiki_content_id=? AND page_id=? AND version=?",
        (cid, page_id, number),
    )
    if not removed.rowcount:
        raise ProjectNotFound
    if history["total"] == 1:
        # Only the final deletion needs the reverse check on the unindexed page_id.
        if db.execute("SELECT 1 FROM wiki_content_versions WHERE page_id=? LIMIT 1", (page_id,)).fetchone():
            raise ValueError("Wiki page has orphaned revisions")
        # WikiContentVersion#page_update_after_destroy destroys the page on its final revision.
        _delete(db, storage, source, page, {}, hooks, datetime.now(UTC), protect)
    elif current["version"] == number:
        latest = db.execute(
            "SELECT max(version) FROM wiki_content_versions WHERE wiki_content_id=?", (cid,)
        ).fetchone()[0]
        revision, text = _content(db, page_id, str(latest))
        bounded_text(text, MAX_TEXT)
        if not timestamp(revision["updated_on"]):
            raise ValueError("Missing Wiki revision timestamp")
        # Revert in place without invoking a normal save, creating history or sending notices.
        changed = db.execute("""
            UPDATE wiki_contents SET text=?,author_id=?,comments=?,version=?,updated_on=?
            WHERE id=? AND page_id=? AND version=?
        """, (text, revision["author_id"], revision["comments"], latest, revision["updated_on"], cid, page_id, number))
        if changed.rowcount != 1:
            raise ValueError("Wiki content changed during reversion")


def _attach_to_page(db, storage, caller, page, headers, body, settings):
    _, raw = decode_files(headers, body, {}, attachments_only=True, wiki_form=True)
    if isinstance(raw, dict):
        if not all(re.fullmatch(r"p?[0-9]{1,19}", key) for key in raw):
            raise InvalidProjectQuery
        # Rails sorts prefilled slots and zero before positive numeric controls.
        def order(key):
            return (0, key) if key.startswith("p") or not int(key) else (1, int(key))

        raw = [raw[key] for key in sorted(raw, key=order)]
    if isinstance(raw, list):
        raw = [item for item in raw if item != {"token": ""}]
    uid = caller.user["id"]
    # Attachment.attach_files keeps valid staged files when another token is stale.
    uploads = _uploads(db, uid, raw, settings, [])
    if uploads:
        storage.inventory(db, uploads)
        _bind(db, uid, "WikiPage", page["id"], uploads)


def _protect(db, source, page, flag, hooks):
    db.execute("UPDATE wiki_pages SET protected=? WHERE id=?", (flag, page["id"]))
    if hooks:
        enqueue_wiki(db, source.project, page, "wiki_page.updated")


def _rename(db, storage, caller, source, page, protected, attrs, hooks):
    target, title, parent = _placement(db, caller, source, page, page["title"], attrs)
    if not _valid_placement(db, target.wid, page["id"], title, parent):
        return None
    stamp = datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
    saved, moved = _persist_page(db, storage, caller, source, target, page, title, parent, protected, stamp, attrs)
    if hooks:
        _page_events(db, target, saved, moved, "wiki_page.updated")
    return target, saved


def change_wiki_action(path, route, method, credential, query, headers, body, language, *, host, files):
    """Apply Wiki browser actions using standalone credentials."""
    action = route["action"] or "destroy_version"
    if action == "protect":
        flag = _protection_flag(query, headers, body)
    elif query:
        raise InvalidProjectQuery
    elif action == "destroy_version":
        if body:
            raise InvalidProjectQuery
        number = identifier(route["version"])
    operation, *permissions = ACTIONS[action]
    origin = "https://" + host.decode("ascii")
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=operation) as (db, caller)):
        source = _access(db, caller, route["key"], *permissions)
        title = _titleize(route["title"] if route["title"].strip() else source.wiki["start_page"])
        page = _page(db, source.wid, title)
        if not page:
            redirect = _redirect(db, source.wid, title, origin, route["version"] or action, caller)
            if redirect:
                return WriteResponse(302, location=redirect.location)
            raise ProjectNotFound

        protected = db.execute("SELECT protected FROM wiki_pages WHERE id=?", (page["id"],)).fetchone()[0]
        protect = permitted(db, caller, source.pid, "protect_wiki_pages")
        if protected and not protect:
            raise ProjectUnavailable
        settings = _content_settings(db)
        hooks = settings.get("webhooks_enabled") == "1"
        target, suffix = source, None
        if action == "destroy_version":
            _delete_revision(db, storage, source, page, number, hooks, protect)
            suffix = "history"
        elif action == "protect":
            _protect(db, source, page, flag, hooks)
        elif action == "add_attachment":
            _attach_to_page(db, storage, caller, page, headers, body, settings)
        elif action == "rename":
            attrs = decode_record("wiki_page", headers, body)
            if not attrs or attrs.keys() - PAGE_FIELDS:
                raise InvalidProjectQuery
            result = _rename(db, storage, caller, source, page, protected, attrs, hooks)
            if not result:
                return WriteResponse(422)
            target, page = result
        location = wiki_location(origin, target.pid, target.project["identifier"], page, suffix)
        return WriteResponse(302, location=location)


def _move_children(db, source, target, root, children, keep, stamp):
    # Child saves recurse in title order, unlike the sibling-first deletion order.
    branches = defaultdict(list)
    for child in children:
        branches[child["parent_id"]].append(child)
    pending = list(reversed(branches[root["id"]]))
    moved = []
    while pending:
        child = pending.pop()
        title = child["title"]
        if _page(db, target, title):
            # A collision leaves this entire branch in the original Wiki.
            db.execute("UPDATE wiki_pages SET parent_id=NULL WHERE id=?", (child["id"],))
            continue
        _redirects(db, source, target, title, title, keep, stamp)
        db.execute("UPDATE wiki_pages SET wiki_id=? WHERE id=?", (target, child["id"]))
        moved.append(child)
        pending.extend(reversed(branches.get(child["id"], ())))
    return moved


def _placement(db, caller, source, page, title, attrs):
    title = page["title"] if page else title
    parent = page["parent_id"] if page else None
    if page and not permitted(db, caller, source.pid, "rename_wiki_pages"):
        return source, title, parent
    target = _destination(db, caller, source, attrs)
    if "title" in attrs:
        title = _titleize(_text_field(attrs["title"]) or "")
    if "parent_id" in attrs or "parent_title" in attrs:
        parent = _parent(db, target, page["id"] if page else None, attrs)
    elif source.wid != target.wid:
        parent = None
    return target, title, parent


def _save_page(db, source, wiki, page, title, parent, protected, stamp, keep, start):
    wid = wiki["id"]
    page_id = page["id"] if page else None
    if not page:
        page_id = db.execute("""
            INSERT INTO wiki_pages(wiki_id,title,parent_id,protected,created_on) VALUES(?,?,?,?,?)
        """, (wid, title, parent, protected, stamp)).lastrowid
    else:
        if source != wid or title != page["title"]:
            _redirects(db, source, wid, page["title"], title, keep, stamp)
        db.execute("UPDATE wiki_pages SET wiki_id=?,title=?,parent_id=? WHERE id=?", (wid, title, parent, page_id))
    if start and title != wiki["start_page"]:
        db.execute("UPDATE wikis SET start_page=? WHERE id=?", (title, wid))
    return page_id


def _remove_selected(db, storage, page_id, ids):
    if not isinstance(ids, list) or len(ids) > MAX_ROWS:
        raise InvalidProjectQuery
    storage.remove(db, [aid for aid in {identifier(value) for value in ids} if db.execute(
        "SELECT 1 FROM attachments WHERE id=? AND container_type='WikiPage' AND container_id=?", (aid, page_id)
    ).fetchone()])


def _valid_placement(db, wid, page_id, title, parent):
    if parent is False or not re.fullmatch(r"[^./\\\x00-\x1f\x7f]{1,255}", title):
        return False
    duplicate = _page(db, wid, title)
    return duplicate is None or duplicate["id"] == page_id


def _persist_page(db, storage, caller, source, target, page, title, parent, protected, stamp, attrs):
    start = page and target.wiki["start_page"] == page["title"]
    if "is_start_page" in attrs and permitted(db, caller, target.pid, "manage_wiki"):
        start = attrs["is_start_page"] in ("1", True)
    keep = attrs.get("redirect_existing_links") != "0"
    # Inspect the original tree before a move can sever a cyclic parent link.
    moving = page is not None and target.wid != source.wid
    children = _children(db, page, source.wid, True) if moving else []
    page_id = _save_page(db, source.wid, target.wiki, page, title, parent, protected, stamp, keep, start)
    moved = _move_children(db, source.wid, target.wid, page, children, keep, stamp) if children else []
    if "deleted_attachment_ids" in attrs:
        allowed = caller.admin or all(
            name in target.grants and caller.permits_scope(name)
            for name in ("view_wiki_pages", "delete_wiki_pages_attachments")
        )
        if allowed and (not protected or permitted(db, caller, target.pid, "protect_wiki_pages")):
            _remove_selected(db, storage, page_id, attrs["deleted_attachment_ids"])
    return _snapshot(db, target.wid, {"id": page_id, "title": title}), moved


def _page_events(db, target, saved, moved, event, submitted=None):
    limit = DeliveryLimit()
    enqueue_wiki(db, target.project, saved, event, submitted=submitted, limit=limit)
    for child in moved:
        enqueue_wiki(db, target.project, _snapshot(db, target.wid, child), "wiki_page.updated", limit=limit)


def editor_text(value):
    try:
        return bounded_text(value, MAX_TEXT, required=False)
    except ValueError as exc:
        raise InvalidProjectQuery from exc


def has_wiki_alias(db, wid, title):
    return db.execute("SELECT 1 FROM wiki_redirects WHERE wiki_id=? AND lower(title)=lower(?)",
                      (wid, title)).fetchone() is not None


def _editor_submission(db, caller, source, page, title, attrs, params, files):
    """An editor must still target the page and version the user opened."""
    if attrs.keys() - {"page_id", "version", "text", "comments", "parent_id", "deleted_attachment_ids", "uploads"}:
        raise InvalidProjectQuery
    if files is None and (attrs.get("uploads") or attrs.get("deleted_attachment_ids")):
        raise ProjectUnavailable
    if "text" not in attrs:
        raise InvalidProjectQuery
    value = attrs.pop("page_id", None)
    expected = 0 if type(value) is int and value == 0 else identifier(value)
    if page and "parent_id" in attrs and not permitted(db, caller, source.pid, "rename_wiki_pages"):
        raise ProjectUnavailable
    if attrs.get("deleted_attachment_ids") and not caller.admin:
        permission = "delete_wiki_pages_attachments"
        if permission not in source.grants or not caller.permits_scope(permission):
            raise ProjectUnavailable
    if expected != (page["id"] if page else 0):
        return False
    if "section" in params and (not page or not isinstance(params.get("section_hash"), str)
                                or not params["section_hash"].strip()):
        raise InvalidProjectQuery
    if not page:
        version = attrs.pop("version", None)
        if type(version) is not int or version != 0:
            raise InvalidProjectQuery
        if has_wiki_alias(db, source.wid, title):
            return False
    return True


def change_wiki(path, route, method, credential, query, headers, body, language, *, host, files, thumbnails,
                editor=False, session=None):
    delete = method == "DELETE"
    options = {"todo", "reassign_to_id"} if delete else {"include", "section", "section_hash"}
    params = query_parameters(query, options)
    if delete and body or params.get("include", "attachments") != "attachments":
        raise InvalidProjectQuery
    origin = "https://" + host.decode("ascii")
    operation = WriteOperation.DELETE_WIKI if delete else WriteOperation.SAVE_WIKI
    permission = "delete_wiki_pages" if delete else "edit_wiki_pages"
    with (FileChanges(path, files) as storage,
          editor_snapshot(path, credential, session, operation) as (db, caller)):
        source = _access(db, caller, route["key"], permission)
        uid = caller.user["id"]
        title = _titleize(route["title"] if route["title"].strip() else source.wiki["start_page"])
        if delete:
            page = _page(db, source.wid, title)
            if not page:
                redirect = _redirect(db, source.wid, title, origin, None, caller)
                if redirect:
                    return WriteResponse(302, location=redirect.location)
                raise ProjectNotFound
        elif editor:
            if not route["title"].strip() or not re.fullmatch(WIKI_TITLE, title):
                raise InvalidProjectQuery
            if not (caller.admin or "view_wiki_pages" in source.grants and caller.permits_scope("view_wiki_pages")):
                raise ProjectUnavailable
            page = _page(db, source.wid, title)
        else:
            source, page = _lookup(db, source, title, editor=caller)
        page_id = page["id"] if page else None
        protect = caller.admin or "protect_wiki_pages" in source.grants and caller.permits_scope("protect_wiki_pages")
        protected = (db.execute("SELECT protected FROM wiki_pages WHERE id=?", (page_id,)).fetchone()[0]
                     if page else title.lower() == "sidebar")
        if protected and not protect:
            raise ProjectUnavailable
        settings = _content_settings(db)
        hooks = settings.get("webhooks_enabled") == "1"
        now = datetime.now(UTC)
        if delete:
            return _delete(db, storage, source, page, params, hooks, now, protect)
        attrs = decode_wiki(headers, body, params)
        if (not editor and attrs.keys() - FIELDS) or "section_hash" in params and "section" not in params:
            raise InvalidProjectQuery
        if editor and not _editor_submission(db, caller, source, page, title, attrs, params, files):
            return WriteResponse(409)
        target, title, parent = _placement(db, caller, source, page, title, attrs)
        project, wid = target.project, target.wid
        current = _one(db.execute("SELECT id,text,version FROM wiki_contents WHERE page_id=? LIMIT 2", (page_id,)).fetchall())
        if editor and page:
            submitted = identifier(attrs.get("version"))
            if not current or "section" not in params and submitted != current["version"]:
                return WriteResponse(409)
        text = editor_text(attrs.get("text")) if editor else _text_field(attrs.get("text"))
        comments = _text_field(attrs.get("comments"))
        if "section" in params:
            index = identifier(params["section"])
            token = params.get("section_hash", "")
            if text is None or not isinstance(token, str):
                raise InvalidProjectQuery
            if not current:
                raise ProjectNotFound
            setting = db.execute("SELECT value FROM settings WHERE name='text_formatting'").fetchone()
            text = update_section(current["text"], setting[0] if setting else "common_mark", index, text, token)
            if text is None:
                return WriteResponse(409)
            # A concurrent edit elsewhere on this page does not invalidate the section.
            attrs["version"] = current["version"]
        errors = []
        if not text or not text.strip():
            errors.append(FieldError("text", "blank"))
        if comments and len(comments) > 1024:
            errors.append(FieldError("comments", "too_long", 1024))
        uploads = _uploads(db, uid, attrs.get("uploads", []), settings, errors)
        if errors or not _valid_placement(db, wid, page_id, title, parent):
            return validation_errors(db, uid, language, errors, route["format"])
        changed = not current or current["text"] != text
        version = current["version"] if current else 1
        supplied = identifier(attrs["version"]) if attrs.get("version") is not None else version
        if current and changed and supplied != version:
            return WriteResponse(409)
        stamp = now.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
        if uploads:
            storage.inventory(db, uploads)
        saved, moved = _persist_page(db, storage, caller, source, target, page, title, parent, protected, stamp, attrs)
        page_id = saved["id"]
        if changed:
            _revision(db, page_id, uid, current, text, comments, supplied + int(bool(current)), stamp)
        _bind(db, uid, "WikiPage", page_id, uploads)
        event = "wiki_content_updated" if current else "wiki_content_added"
        if changed and event in _list_values(settings.get("notified_events")):
            enqueue(db, project, caller, wid, saved, event, current["text"] if current else None)
        if hooks:
            submitted = None if changed else (uid, comments, supplied)
            event = "wiki_page.updated" if page else "wiki_page.created"
            _page_events(db, target, saved, moved, event, submitted)
        if page:
            return WriteResponse(204)
        resolve = author_resolver(db, language, caller)
        item = wiki_item(db, project, saved, resolve)
        if "include" in params:
            add_attachments(db, "WikiPage", {page_id: item}, origin, thumbnails, resolve)
        # WikiController builds Location from the request project even when the new page belongs elsewhere.
        key = source.project["identifier"] or str(source.pid)
        location = f'/projects/{source.pid if key.isdigit() else key}/wiki/{quote(title, safe=SEGMENT_SAFE)}'
        return WriteResponse(201, document("wiki_page", item, route["format"]), location.encode("ascii"))
