# SPDX-License-Identifier: GPL-2.0-or-later
"""Manage other users' subscriptions to issues, Wiki pages and forum topics."""

from html import escape

from python_core_auth import Caller
from python_core_browser_watchers import (
    STYLE, Directory, watcher_directory, watcher_page, watcher_picker, watcher_state, watcher_submission,
)
from python_core_field_forms import revision
from python_core_follows import TYPES, set_watch, watcher_url
from python_core_issue_bulk_form import page
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, query_parameters
from python_core_resources import resource_permissions
from python_core_subscriptions import watchable_source
from python_core_users import principal_visible
from python_core_watchers import watcher_visible
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import _start
from python_core_writes import WriteResponse, identifier

PICKER = "/watchers/autocomplete_for_user"
ACTIONS = {"/watchers", "/watchers/new", PICKER}
LABELS = {"wiki_page": "Wiki page", "message": "topic", "issue": "issue"}


def _visible(db, project, key, rid, candidate):
    if key == "issue":
        return watcher_visible(db, rid, candidate)
    try:
        resource_permissions(db, project, "wiki" if key == "wiki_page" else "boards", candidate)
    except ProjectUnavailable:
        return False
    return True


def _eligible(db, directory, uid):
    if uid == directory.caller.uid or not principal_visible(db, uid, directory.caller):
        return False
    row = db.execute("""
        SELECT id,type,admin FROM users WHERE id=? AND status=1 AND type IN ('User','Group')
    """, (uid,)).fetchone()
    return bool(row and (row["type"] == "Group" or directory.visible(Caller(row, None))))


def _heading(label, title, back):
    return [_start("Watchers", STYLE), "<h1>Watchers</h1>",
            f'<p><a href="{escape(back)}">Back to {label}</a> · {escape(title)}</p>']


def delegated_watchers(path, session, modes, action, method, query, headers, body):
    write = action == "/watchers"
    allowed = {"object_type", "object_id"} | ({"user_id"} if write else {"q", "offset", "watcher_page"})
    params = query_parameters(query, allowed)
    key = params.pop("object_type", None)
    mode = modes.get(key, "off")
    if mode == "off":
        raise ProjectNotFound
    rid = identifier(params.pop("object_id", None))
    writable = mode.startswith("edit")
    editor = watcher_url(key, rid, editor=True)
    url = watcher_url(key, rid)
    operation = submitted = user = None
    if write:
        if not writable:
            raise ProjectUnavailable
        if "user_id" in params:
            user = identifier(params["user_id"])
        target = url + f"&user_id={user}" if user else url
        submitted, operation, number, targets = watcher_submission(session, target, user, headers, body, method)
    else:
        number = watcher_page(params.pop("watcher_page", "1"))

    with session.snapshot(path, operation) as (db, caller):
        project, title, back, grants = watchable_source(db, caller, key, rid)
        if project["status"] != 1:
            raise ProjectUnavailable
        view = caller.admin or f"view_{key}_watchers" in grants
        add = writable and (caller.admin or f"add_{key}_watchers" in grants)
        remove = writable and view and (caller.admin or f"delete_{key}_watchers" in grants)
        if not (view or add):
            raise ProjectUnavailable
        if write:
            if not (remove if user else add):
                raise ProjectUnavailable
        elif (params or action == PICKER) and not add:
            raise ProjectUnavailable

        directory = Directory(TYPES[key], rid, project["id"], caller, caller.admin or "view_members" in grants,
                              lambda candidate: _visible(db, project, key, rid, candidate), editor, url)
        state = watcher_state(db, directory.kind, rid, caller.uid, number, view=view, add=add, remove=remove)
        version = revision(None, "delegated-watchers", key, rid, project["id"], title, back, caller.uid, state)
        if action == PICKER:
            boxes = watcher_picker(db, directory, state, version, session, params, fragment=True)
            return WikiDocument(boxes.encode(), "html", None)
        parts = _heading(LABELS[key], title, back)
        if not write:
            return watcher_directory(db, directory, state, version, session, params, parts, LABELS[key])
        if version != submitted:
            return page(parts + ['<p role="alert">Watchers changed. No changes were saved.</p>',
                                 f'<a href="{escape(editor)}">Reload watchers</a>'], 409)
        if user:
            if user == caller.uid or user not in {member[1] for member in state.members}:
                raise ProjectUnavailable
            set_watch(db, directory.kind, rid, user, False)
        else:
            if not targets:
                return page(parts + ['<p role="alert">Select at least one watcher.</p>',
                                     f'<a href="{escape(editor)}">Choose watchers</a>'], 422)
            if not all(_eligible(db, directory, uid) for uid in targets):
                raise ProjectUnavailable
            for uid in targets:
                set_watch(db, directory.kind, rid, uid, True)
    return WriteResponse(302, location=editor.encode("ascii"))
