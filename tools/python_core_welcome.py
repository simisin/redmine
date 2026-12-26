# SPDX-License-Identifier: GPL-2.0-or-later
"""Standalone browser home and anonymous crawler policy."""

import json
import re
from datetime import UTC, datetime
from html import escape

from python_catalog import MAX_ROWS, WriteOperation, anonymous_id, browser_snapshot
from python_core_attachments import author_resolver
from python_core_auth import Caller
from python_core_browser_sessions import BrowserRedirect, password_due, session_user, settings
from python_core_downloads import CSP
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_news import visible_news_projects
from python_core_projects import global_permission, timestamp
from python_core_wiki import MAX_TEXT
from python_core_wiki_export import WikiDocument, _render, wiki_format
from python_core_wiki_issues import resolve_issues
from python_core_wiki_render import _start
from python_news_detail_xml_route import _text as bounded_text
from python_tracker_xml_route import _text
from python_trackers_route import _id

DEFAULT_TEXT = (
    "Welcome to Redmine, an open-source, flexible project management software.\n\n"
    'Note: You can modify this message in the "Welcome text" setting (Administration > Settings > General).'
)
DISALLOW = (
    "/issues/gantt", "/issues/calendar", "/activity", "/search", "/issues?*sort=",
    "/issues?*query_id=", "/issues?*set_filter=", "/issues/*.pdf$", "/projects/*.pdf$",
    "/login", "/account/register", "/account/lost_password",
)
STYLE = """
body{max-width:72rem;background:#f5f8fc}
header{padding:1.5rem 2rem;background:#123653;color:white;border-radius:1rem}
header h1{margin:.25rem 0 1rem}header nav{border:0;padding:0;gap:.5rem 1.25rem}
header a{color:white;font-weight:600}a:focus-visible{outline:3px solid currentColor;outline-offset:3px}
.columns{display:grid;gap:1.25rem;margin-top:1.25rem;align-items:start}
.wiki,.news{border:1px solid #d9e3ed;border-radius:1rem;background:white;padding:1.5rem;min-width:0}
.wiki{overflow:auto}.wiki>:first-child,.news h2{margin-top:0}.wiki>:last-child{margin-bottom:0}
article{padding:1rem 0;border-top:1px solid #e0e9f1}article h3,article p{margin:.35rem 0}
article small{display:block}article time{font-variant-numeric:tabular-nums}
@media(min-width:50rem){.columns:has(.wiki+.news){grid-template-columns:minmax(0,3fr) minmax(0,2fr)}}
@media(max-width:32rem){body{margin:1rem auto}header,.wiki,.news{padding:1rem}}
"""


def _robots(db, private):
    paths = []
    if private:
        paths.append("/")
    else:
        anonymous_id(db)
        rows = db.execute("""
            SELECT id,identifier FROM projects WHERE is_public=1 AND status IN (1,5) ORDER BY id LIMIT ?
        """, (MAX_ROWS + 1,)).fetchall()
        if len(rows) > MAX_ROWS:
            raise ValueError("Too many public projects")
        for row in rows:
            identifier = _text(row["identifier"], required=True)
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", identifier):
                raise ValueError("Unsupported project identifier")
            for key in (identifier, _id(row["id"])):
                paths.extend(f"/projects/{key}/{suffix}" for suffix in ("repository", "issues", "activity"))
        paths.extend(DISALLOW)
    policy = "User-agent: *\n" + "".join(f"Disallow: {path}\n" for path in paths)
    return WikiDocument(policy.encode(), "txt", None)


def _label(locale, key, form=None):
    try:
        return escape(label(locale, key, form=form))
    except ValueError:
        return escape(label("en", key, form=form))


def _news(db, caller, language, locale):
    ids = visible_news_projects(db, caller)
    if not ids:
        return ""
    marks = ",".join("?" for _ in ids)
    rows = db.execute(f"""
        SELECT n.id,n.project_id,p.name AS project,n.title,n.summary,n.created_on,n.comments_count,u.id AS author
        FROM news n JOIN projects p ON p.id=n.project_id
        LEFT JOIN users u ON u.id=n.author_id AND u.type IN ('User','AnonymousUser')
        WHERE n.project_id IN ({marks}) ORDER BY n.created_on DESC,n.id DESC LIMIT 5
    """, ids).fetchall()
    authors = author_resolver(db, language, caller)({r["author"] for r in rows if r["author"]})
    parts = [f'<section class="news"><h2>{_label(locale, "label_news_latest")}</h2>']
    for row in rows:
        project = escape(_text(row["project"], required=True))
        title = escape(_text(row["title"], required=True))
        if caller:
            project = f'<a href="/projects/{_id(row["project_id"])}">{project}</a>'
            title = f'<a href="/news/{_id(row["id"])}">{title}</a>'
        count = row["comments_count"]
        if count:
            comments = _label(locale, "label_x_comments", "one" if count == 1 else "other")
            title += f' <small>({comments.replace("%{count}", str(_id(count)))})</small>'
        parts.append(f"<article>{project}<h3>{title}</h3>")
        summary = _text(row["summary"])
        if summary and summary.strip():
            parts.append(f'<p>{escape(summary)}</p>')
        author = authors.get(row["author"], {}).get("name")
        when = timestamp(row["created_on"])
        byline = f"{escape(author)} · " if author else ""
        parts.append(f'<small>{byline}<time datetime="{when}">{when}</time></small></article>')
    if caller and global_permission(db, caller, "view_news"):
        parts.append(f'<a href="/news">{_label(locale, "label_news_view_all")}</a>')
    return "".join(parts) + "</section>"


def _navigation(session, issues, locale):
    if not session:
        return f'<nav><a href="/login">{_label(locale, "label_login")}</a></nav>'
    links = []
    if issues:
        links.append(("/issues", "Issues"))
    if session.schedules:
        links.extend([("/issues/gantt", "Gantt"), ("/issues/calendar", "Calendar")])
    if session.time_mode != "off":
        links.append(("/time_entries", "Spent time"))
    links.extend(session.navigation(home=False))
    return '<nav aria-label="Workspace">' + "".join(f'<a href="{url}">{name}</a>' for url, name in links) + "</nav>"


def welcome(database, session, path, language, *, news, issues):
    with browser_snapshot(database, WriteOperation.BROWSER_SESSION) as db:
        rows = db.execute("""
            SELECT name,value FROM settings WHERE name IN ('login_required','welcome_text','app_title') LIMIT 4
        """).fetchall()
        site = dict(rows)
        if len(rows) != len(site) or site.get("login_required", "1") not in ("0", "1"):
            raise ValueError("Invalid home settings")
        private = site.get("login_required") != "0"
        if path == "/robots.txt":
            return _robots(db, private)

        now = datetime.now(UTC)
        policy = settings(db)
        user = session_user(db, session.host, session.secret, policy, now)
        if not user and (private or session.secret.startswith(b"s")):
            return BrowserRedirect("/login", b"" if session.secret.startswith(b"s") else None)
        if user and password_due(user, policy, now):
            return BrowserRedirect("/my/password")
        if not user:
            anonymous_id(db)
        caller = Caller(user, None) if user else None
        preferences = caller_language(db, caller.uid if caller else None, language_settings(db))
        locale = anonymous_locale(preferences, language)
        title = _text(site.get("app_title")) or "Redmine"
        text = bounded_text(site.get("welcome_text", DEFAULT_TEXT), MAX_TEXT) or ""
        latest = _news(db, caller, language, locale) if news else ""
        formatting = wiki_format(db)
        references = resolve_issues(db, caller, [text], language, formatting) if caller and issues else {}

    # The isolated formatter must never hold the session transaction open.
    home = _label(locale, "label_home")
    nav = _navigation(session if caller else None, issues, locale)
    parts = [_start(title, STYLE).replace('lang="en"', f'lang="{escape(locale)}"', 1),
             f"<header>{home}<h1>{escape(title)}</h1>{nav}</header>", '<div class="columns">']
    if text.strip():
        payload = dict(blocks={"welcome": text}, formatting=formatting, issues=references,
                       links={}, includes={}, recent={}, images={}, attachments={})
        fragment = json.loads(_render(payload))["welcome"]
        parts.append(f'<div id="welcome" class="wiki">{fragment}</div>')
    parts.extend([latest, "</div></main></body></html>"])
    policy = CSP + b" allow-same-origin; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
    return WikiDocument("".join(parts).encode(), "html", None, policy)
