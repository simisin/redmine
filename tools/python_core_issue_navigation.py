# SPDX-License-Identifier: GPL-2.0-or-later
"""Session-local issue navigation with live authorization in the detail snapshot."""

from collections import OrderedDict
from dataclasses import dataclass, replace
from hashlib import sha256
from html import escape
from threading import Lock
from time import monotonic
from urllib.parse import urlencode

from python_core_filter_arrays import conditions
from python_core_issue_list import LIST_EXTRA, LIST_OPTIONS, _parameters, list_query
from python_core_issues import ordered_issue_ids
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_queries import ISSUE_FILTER
from python_core_search_filters import filters


@dataclass(frozen=True)
class Neighbors:
    issue: int
    previous: int | None
    following: int | None
    index: int
    count: int


def neighbors(ids, issue):
    if len(ids) < 2 or issue not in ids[:500]:
        return None
    index = ids.index(issue)
    return Neighbors(issue, ids[index - 1] if index else None,
                     ids[index + 1] if index + 1 < len(ids) else None, index, len(ids))


@dataclass(frozen=True)
class Context:
    uid: int
    project: int | None
    query: bytes
    limit: int
    expires: float
    last: Neighbors | None = None
    edited: bool = False


def _link(direction, rel, text, target):
    if target:
        text = f'<a href="/issues/{target}" rel="{rel}" title="#{target}">{text}</a>'
    else:
        text = f'<span aria-disabled="true">{text}</span>'
    return f'<span class="{direction}">{text}</span>'


def _render(context, pair, locale):
    def caption(key):
        try:
            return escape(label(locale, key))
        except ValueError:
            return escape(label("en", key))

    previous = _link("previous", "prev", "« " + caption("label_previous"), pair.previous)
    following = _link("next", "next", caption("label_next") + " »", pair.following)
    position = ""
    if pair.count < 500:
        path = f"/projects/{context.project}/issues" if context.project else "/issues"
        query = context.query.decode("ascii")
        page = pair.index // context.limit + 1
        url = escape(f"{path}?{query}&page={page}")
        text = caption("label_item_position").replace("%{position}", str(pair.index + 1))
        position = f'<span class="position"><a href="{url}">{text.replace("%{count}", str(pair.count))}</a></span>'
    return f'<nav aria-label="Issue results" class="next-prev-links">{previous}{position}{following}</nav>'


def _key(session):
    return sha256(b"issue-list\0" + session.host + b"\0" + session.secret).digest()


class IssueNavigation:
    """Keep at most one hour of list state for the last 256 browser sessions."""

    def __init__(self):
        self._entries = OrderedDict()
        self._lock = Lock()

    def remember(self, session, uid, project, params, limit):
        options = dict(params, per_page=str(limit))
        options.pop("page", None)
        options.pop("t[]", None)
        options.pop("limit", None)
        if "query_id" not in options:
            options["without_default"] = "1"
        query = urlencode(options, doseq=True).encode("ascii")
        key = _key(session)
        with self._lock:
            self._expire()
            self._entries.pop(key, None)
            if len(query) + len("&page=500") <= 8192:
                self._entries[key] = Context(uid, project, query, limit, monotonic() + 3600)
            if len(self._entries) > 256:
                self._entries.popitem(last=False)

    def _expire(self):
        # Only list reads renew the deadline and move a session to the end.
        now = monotonic()
        while self._entries and next(iter(self._entries.values())).expires <= now:
            self._entries.popitem(last=False)

    def _current(self, key):
        self._expire()
        return self._entries.get(key)

    def edited(self, session, issue):
        key = _key(session)
        with self._lock:
            entry = self._current(key)
            if entry and entry.last and entry.last.issue == issue:
                self._entries[key] = replace(entry, edited=True)

    def prepare(self, db, access, session, issue, language):
        key = _key(session)
        with self._lock:
            entry = self._current(key)
        if not entry or entry.uid != access.uid:
            return "", None
        try:
            params = _parameters(entry.query, extra=LIST_EXTRA, dynamic=ISSUE_FILTER,
                                 search=session.search, array_options=LIST_OPTIONS | {"project_id"})
            params.pop("without_default", None)
            project = str(entry.project) if entry.project else None
            _, query, selected = list_query({"key": project}, params, dashboard=True, profiles=session.user_directory)
            ids = ordered_issue_ids(db, access, session, entry.project, query, selected, filters(params), language,
                                    explicit=conditions(params))
            live = pair = neighbors(ids, issue)
            # An edit can move the current issue out of the list. Never replay inaccessible links.
            last = entry.last
            if entry.edited and last and last.issue == issue and all(
                    target is None or target in ids for target in (last.previous, last.following)):
                pair = last
            locale = anonymous_locale(caller_language(db, access.uid, language_settings(db)), language)
            markup = _render(entry, pair, locale) if pair else ""
        except (InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, ValueError):
            # A removed project, revoked query or unsupported filter must not hide the issue.
            live, markup = None, ""

        def commit():
            with self._lock:
                if self._current(key) is entry:
                    self._entries[key] = replace(entry, last=live, edited=False)

        return markup, commit
