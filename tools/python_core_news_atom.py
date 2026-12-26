# SPDX-License-Identifier: GPL-2.0-or-later
"""Global and project news feeds for the standalone Python core."""

import re
from urllib.parse import urlencode

from python_catalog import MAX_ROWS
from python_core_atom import Event, document, prepare, single_line
from python_core_attachments import author_resolver
from python_core_auth import authenticated_snapshot
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_news import SELECT, _projects
from python_core_projects import InvalidProjectQuery, query_parameters, timestamp
from python_news_detail_xml_route import _text as news_text
from python_news_route import MAX_DESCRIPTION_BYTES
from python_tracker_xml_route import _text
from python_trackers_route import _id


def news_feed(database, credential, route, query, language, host, options):
    params = query_parameters(query, {"page", "project_id"})
    if route["key"] and "project_id" in params:
        raise InvalidProjectQuery
    page = params.get("page", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,14}", page):
        raise InvalidProjectQuery
    key = route["key"] or params.get("project_id")
    origin = "https://" + host.decode("ascii")
    path = route[0] + ("?" + urlencode(params) if params else "")
    snapshot = (options.session.public_read(database) if options.session
                else authenticated_snapshot(database, credential))
    with snapshot as (db, caller):
        ids = _projects(db, key, caller)
        rows = db.execute("SELECT name,value FROM settings WHERE name IN ('app_title','feeds_limit') LIMIT 3").fetchall()
        settings = dict(rows)
        raw = settings.get("feeds_limit", "15")
        if len(settings) != len(rows) or not isinstance(raw, str) or not re.fullmatch("[0-9]{1,3}", raw) or int(raw) > MAX_ROWS:
            raise ValueError("Invalid news feed settings")
        app = _text(settings.get("app_title")) or "Redmine"
        prefix = db.execute("SELECT name FROM projects WHERE id=?", (ids[0],)).fetchone()[0] if key else app
        preferences = caller_language(db, caller.uid if caller else None, language_settings(db))
        locale = anonymous_locale(preferences, language)
        title = single_line(f'{prefix}: {label(locale, "label_news_plural")}')
        # Rails paginates in groups of ten before applying the configured feed limit.
        order = "ASC" if key else "DESC"
        marks = ",".join("?" for _ in ids) or "NULL"
        rows = db.execute(SELECT + f"""
            WHERE n.project_id IN ({marks}) ORDER BY n.created_on DESC,n.id {order} LIMIT ? OFFSET ?
        """, (*ids, min(10, int(raw)), (int(page) - 1) * 10)).fetchall()
        authors = author_resolver(db, language, caller)({_id(r["author_id"]) for r in rows if r["author_id"] is not None})
        events = []
        for row in rows:
            name = _text(row["title"], required=True)
            if not key:
                name = _text(row["project_name"], required=True) + " - " + name
            events.append(Event(f'/news/{_id(row["id"])}', single_line(name), timestamp(row["created_on"]),
                                authors.get(row["author_id"], {}),
                                news_text(row["description"], MAX_DESCRIPTION_BYTES, required=True)))
        alternate = f"/projects/{key}/news" if key else "/news"
        if "page" in params:
            alternate += f"?page={page}"
        payload = prepare(db, caller, language, origin, path, app, title, events,
                          issue_links=options.issues, alternate=alternate)
    return document(*payload)
