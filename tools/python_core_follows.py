# SPDX-License-Identifier: GPL-2.0-or-later
"""Direct Redmine watcher rows and links to personal subscription forms."""

from html import escape
from urllib.parse import urlencode

from python_trackers_route import _id

WATCH_PATH = "/watchers/watch"
TYPES = {"issue": "Issue", "news": "News", "enabled_module": "EnabledModule",
         "wiki": "Wiki", "wiki_page": "WikiPage", "board": "Board", "message": "Message"}


def watching(db, kind, rid, uid):
    # Rails Watcher.any_watched? counts the user's own row, not group subscriptions.
    return bool(db.execute("SELECT 1 FROM watchers WHERE watchable_type=? AND watchable_id=? AND user_id=?",
                           (kind, rid, uid)).fetchone())


def set_watch(db, kind, rid, uid, enabled):
    if enabled:
        if not watching(db, kind, rid, uid):
            db.execute("INSERT INTO watchers(watchable_type,watchable_id,user_id) VALUES(?,?,?)", (kind, rid, uid))
    else:
        db.execute("DELETE FROM watchers WHERE watchable_type=? AND watchable_id=? AND user_id=?", (kind, rid, uid))


def news_module(db, pid):
    rows = db.execute("SELECT id FROM enabled_modules WHERE project_id=? AND name='news' LIMIT 2", (pid,)).fetchall()
    if len(rows) != 1:
        raise ValueError("Missing or ambiguous news module")
    return _id(rows[0][0])


def subscription_url(key, ids):
    name = "object_id" if len(ids) == 1 else "object_id[]"
    return WATCH_PATH + "?" + urlencode({"object_type": key, name: ids}, doseq=True)


def watcher_url(key, rid, *, editor=False):
    path = "/watchers/new" if editor else "/watchers"
    return path + "?" + urlencode({"object_type": key, "object_id": _id(rid)})


def watcher_link(caller, grants, key, rid, writable):
    view = caller.admin or f"view_{key}_watchers" in grants
    add = writable and (caller.admin or f"add_{key}_watchers" in grants)
    if not (view or add):
        return ""
    edit = add or writable and (caller.admin or f"delete_{key}_watchers" in grants)
    label = "Manage watchers" if edit else "Watchers"
    return f'<a href="{escape(watcher_url(key, rid, editor=True))}">{label}</a>'


def watch_link(db, uid, key, rid):
    url = subscription_url(key, [_id(rid)])
    label = "Unwatch" if watching(db, TYPES[key], rid, uid) else "Watch"
    return f'<a href="{escape(url)}">{label}</a>'
