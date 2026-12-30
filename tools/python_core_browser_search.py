# SPDX-License-Identifier: GPL-2.0-or-later
"""Session-authenticated global and project search."""

import re
import secrets
from dataclasses import replace
from html import escape
from pathlib import Path
from urllib.parse import urlencode

from python_core_activity import base
from python_core_issue_bulk_form import page
from python_core_issues import _marks, project_access
from python_core_projects import InvalidProjectQuery, global_permission, query_parameters, visible_project
from python_core_repositories import ELIGIBLE, NUMBER, SHA, registered
from python_core_search import PROJECT_KEY, SOURCES, _access, _results, hit_query, selected_types
from python_core_search_filters import issue_link
from python_core_text import search_tokens
from python_core_wiki_export import WIKI_VIEW_PATH
from python_core_wiki_render import _start
from python_core_writes import WriteResponse
from python_tracker_xml_route import _text
from python_trackers_route import _id

BROWSER_SEARCH = re.compile(rf"(?:/projects/(?P<key>{PROJECT_KEY}))?/search")
SCOPES = {"all": "All projects", "my_projects": "My projects", "bookmarks": "Bookmarks"}
LOCAL = {"": "This project", "subprojects": "This project and subprojects"}
ATTACHMENTS = {"0": "Exclude attachments", "1": "Include attachments", "only": "Attachments only"}
FLAGS = set(SOURCES) | {"titles_only", "open_issues", "all_words"}
FIELDS = FLAGS | {"q", "scope", "attachments", "page"}
SCRIPT = Path(__file__).with_suffix(".js")
STYLE = """
#suggestions{background:white;border:1px solid #8299ae;max-height:15rem;overflow:auto}
#suggestions [role=option]{padding:.6rem;cursor:pointer}
#suggestions [aria-selected=true],#suggestions [role=option]:hover{background:#13547c;color:white}
form,article{background:#f6f8fa;padding:1rem;border-radius:.65rem;margin:.8rem 0;overflow-wrap:anywhere}
fieldset{min-width:0;border:0;padding:0;margin:.8rem 0}legend{font-weight:bold;padding:0}
input,select,button{font:inherit;max-width:100%;padding:.4rem;box-sizing:border-box}
input[type=search]{width:100%}label,select{display:inline-block;margin:.25rem .5rem .25rem 0}
button{background:#13547c;color:white;border:0;border-radius:.4rem;padding:.5rem 1rem;cursor:pointer}
article h3,article p{margin:.35rem 0}small{color:#40566b}mark{background:#ffe496;color:#172335}
"""


def _parameters(query, scopes):
    params = query_parameters(query, FIELDS, max_fields=len(FIELDS))
    if "" not in scopes:
        params["scope"] = params.get("scope") or "all"
    if (params.get("scope", "") not in scopes or params.get("attachments", "0") not in ATTACHMENTS
            or any(params[key] not in ("", "1") for key in FLAGS & params.keys())
            or not re.fullmatch("[1-9][0-9]{0,8}", params.get("page", "1"))):
        raise InvalidProjectQuery
    question = params.get("q", "")
    if len(question) > 256 or any(ord(c) < 32 or ord(c) == 127 for c in question):
        raise InvalidProjectQuery
    params["q"] = question.strip()
    # Leave enough room for the page number after canonical URL encoding.
    if len(urlencode({**params, "page": 999999999})) > 2048:
        raise InvalidProjectQuery
    return params


def _shortcut(db, caller, question):
    match = re.fullmatch(r"#?([0-9]{1,19})", question)
    if match and 0 < (iid := int(match[1])) < 2**63:
        visible, args = project_access(db, caller=caller).visible()
        if db.execute(f"SELECT 1 FROM issues i WHERE i.id=? AND {visible}", (iid, *args)).fetchone():
            return WriteResponse(302, location=f"/issues/{iid}".encode())
    return None


def _limit(db):
    rows = db.execute("SELECT value FROM settings WHERE name='search_results_per_page' LIMIT 2").fetchall()
    if len(rows) > 1:
        raise ValueError("Ambiguous search page size")
    raw = str(rows[0][0]) if rows else ""
    return min(100, int(raw)) if re.fullmatch("[1-9][0-9]{0,8}", raw) else 10


def _matches(db, access, selected, params, words, number, limit):
    file_projects = None
    if selected.get("projects") and params.get("attachments", "0") != "0":
        projects = selected["projects"]
        rows = db.execute(f"""SELECT DISTINCT project_id FROM enabled_modules
            WHERE name='files' AND project_id IN ({_marks(projects)})""", tuple(projects))
        file_projects = [pid for pid, in rows if access.permits(pid, "view_files")]
    hits, args = hit_query(selected, access, words, params, file_projects=file_projects,
                           engine=getattr(db, "engine", "sqlite"))
    if not hits:
        return {}, []
    counts = dict(db.execute(f"SELECT kind,count(*) FROM ({hits}) hits GROUP BY kind ORDER BY min(priority)", args))
    offset = (number - 1) * limit
    if offset >= sum(counts.values()):
        return counts, []
    rows = db.execute(f"""SELECT kind,id FROM ({hits}) hits
        ORDER BY hit_time DESC,id DESC,priority LIMIT ? OFFSET ?""", (*args, limit, offset))
    return counts, [(kind, _id(iid)) for kind, iid in rows]


def _registered(db, repos, registry):
    if not repos:
        return set()
    from python_core_repository_git import worker

    try:
        mapping = worker.read_registry(registry)
    except worker.SyncError:
        return set()
    rows = db.execute(f"""SELECT r.id,r.url,r.git_host_checkpoint_sha,r.type FROM repositories r
        WHERE r.id IN ({_marks(repos)}) AND {ELIGIBLE}""", tuple(repos))
    return {rid for rid, url, head, kind in rows if registered(mapping.get(rid), url, kind)
            and (kind == "Repository::Subversion" or re.fullmatch(SHA, head or ""))}


def _events(db, caller, hits, language, enabled, registry):
    if not hits:
        return []

    def decorate(event, kind, row):
        event["project_id"] = _id(row["project_id"])
        event["kind"] = kind
        if kind not in enabled:
            event["url"] = None
        elif "identifier" in row.keys() and not re.fullmatch(PROJECT_KEY, row["identifier"] or str(event["project_id"])):
            event["url"] = None
        elif kind == "changesets":
            event["repo"] = _id(row["repo_id"])
            svn = row["type"] == "Repository::Subversion"
            ref = row["revision"] if svn else row["scmid"]
            event["ref"] = ref if re.fullmatch(NUMBER if svn else SHA, ref or "") else None
        elif kind == "wiki_pages":
            match = WIKI_VIEW_PATH.fullmatch(f'/projects/{event["project_id"]}/wiki/{row["title"]}')
            if not match or match["title"] != row["title"]:
                event["url"] = None

    events = _results(db, hits, "", language, caller, decorate=decorate)
    pids = {e["project_id"] for e in events}
    projects = {row["id"]: row for row in db.execute(
        f"SELECT id,identifier,name FROM projects WHERE id IN ({_marks(pids)})", tuple(pids))}
    repos = {e["repo"] for e in events if "repo" in e}
    eligible = _registered(db, repos, registry)
    for event in events:
        project = projects[event["project_id"]]
        event["project"] = _text(project["name"], required=True)
        if "repo" in event:
            prefix = base(project)
            repo, ref = event["repo"], event["ref"]
            event["url"] = (f"{prefix}/repository/{repo}/revisions/{ref}"
                            if repo in eligible and ref else None)
    return events


def _select(name, label, choices, value):
    options = "".join(f'<option value="{key}"{" selected" if key == value else ""}>{text}</option>'
                      for key, text in choices.items())
    return f'<label>{label} <select name="{name}">{options}</select></label>'


def _check(key, label, active):
    return f'<label><input type="checkbox" name="{key}" value="1"{" checked" if active else ""}> {label}</label>'


def _label(kind):
    return kind.replace("_", " ").capitalize()


def _form(target, params, scopes, allowed, selected, pid, issues, wiki):
    suggestions = ""
    attrs = ""
    if issues or wiki:
        tips = " · ".join(t for t in ("# for issues" if issues else "", "[[ for Wiki pages" if wiki else "") if t)
        attrs = (f' data-project="{pid or ""}" data-issues="{int(issues)}" data-wiki="{int(wiki)}"'
                 ' role="combobox" autocomplete="off" aria-autocomplete="list" aria-controls="suggestions"'
                 ' aria-expanded="false" aria-describedby="search-tips"')
        suggestions = ('<div id="suggestions" role="listbox" aria-label="Suggestions" hidden></div>'
                       f'<small id="search-tips">{tips}</small><br>')
    return "".join([
        f'<form method="get" action="{target}" role="search"><label for="q">Search terms or issue number</label>',
        f'<input type="search" id="q" name="q" maxlength="256" value="{escape(params["q"])}"{attrs}>', suggestions,
        _select("scope", "Scope", scopes, params.get("scope", "")),
        _select("all_words", "Match", {"1": "All words", "": "Any word"}, params.get("all_words", "1")),
        _select("attachments", "Files", ATTACHMENTS, params.get("attachments", "0")),
        '<fieldset><legend>Search in</legend>',
        *(_check(k, _label(k), k in selected) for k in allowed),
        '</fieldset><fieldset><legend>Options</legend>',
        _check("titles_only", "Titles only", params.get("titles_only")),
        _check("open_issues", "Open issues only", params.get("open_issues")),
        '</fieldset><button>Search</button></form>',
    ])


def _highlight(value, pattern, size):
    text = value or ""
    match = pattern.search(text)
    start = max(0, match.start() - 70) if match else 0
    excerpt = text[start:start + size]
    parts = pattern.split(excerpt)
    html = "".join(f"<mark>{escape(s)}</mark>" if i % 2 else escape(s) for i, s in enumerate(parts))
    return ("…" if start else "") + html + ("…" if start + size < len(text) else "")


def _results_html(target, params, words, counts, events, number, limit, pid, show_list):
    total = sum(counts.values())
    parts = [f'<h2>Results ({total})</h2>']
    if not total:
        return parts + ["<p>No matching results.</p>"]
    if show_list:
        parts.append(f'<p><a href="{escape(issue_link(pid, params))}">Apply issues filter</a></p>')
    if len(counts) > 1:
        filters = {k: v for k, v in params.items() if k not in SOURCES and k != "page"}
        parts.append('<nav aria-label="Result types">')
        for kind, count in counts.items():
            query = escape(urlencode({**filters, kind: "1"}))
            parts.append(f'<a href="{target}?{query}">{_label(kind)} ({count})</a>')
        parts.append("</nav>")
    pattern = re.compile("(" + "|".join(map(re.escape, sorted(words, key=len, reverse=True))) + ")", re.I)
    parts.append('<section id="search-results">')
    for event in events:
        title = _highlight(event["title"], pattern, 255)
        if event["url"]:
            title = f'<a href="{escape(event["url"])}">{title}</a>'
        parts.extend([
            f'<article data-type="{event["type"]}" data-id="{event["id"]}">',
            f'<small>{escape(event["project"])} · {_label(event["kind"])}</small><h3>{title}</h3>',
            f'<p>{_highlight(event["description"], pattern, 360)}</p>',
            f'<time>{escape(event["datetime"])}</time>' if event["datetime"] else "",
            "</article>",
        ])
    parts.append('</section><nav aria-label="Pages">')
    last = (total + limit - 1) // limit
    for index, label in ((min(number - 1, last), "Previous"), (number + 1, "Next")):
        if 1 <= index <= last:
            query = escape(urlencode({**params, "page": index}))
            parts.append(f'<a href="{target}?{query}">{label}</a>')
    return parts + ["</nav>"]


def browser_search_page(path, session, route, query, language, *, issues, content, registry):
    with session.snapshot(path) as (db, caller):
        key = route["key"]
        project = visible_project(db, key, caller, permission="search_project") if key else None
        pid = _id(project["id"]) if project else None
        scopes = LOCAL | SCOPES if project else SCOPES
        params = _parameters(query, scopes)
        if issues and (redirect := _shortcut(db, caller, params["q"])):
            return redirect
        allowed, access = _access(db, pid, params, caller)
        selected = selected_types(allowed, params)
        target = base(project) + "/search"
        heading = "Search" + (" · " + project["name"] if project else "")
        wiki = bool(pid and session.wiki_mode != "off" and pid in allowed.get("wiki_pages", set()))
        parts = [_start(heading, STYLE), session.workspace_nav(), f"<h1>{escape(heading)}</h1>",
                 _form(target, params, scopes, allowed, selected, pid, issues, wiki)]
        words = search_tokens(params["q"])
        if words:
            enabled = {"projects", *content}
            if issues:
                enabled.add("issues")
            if registry is not None:
                enabled.add("changesets")
            if session.wiki_mode != "off":
                enabled.add("wiki_pages")
            number, limit = int(params.get("page", "1")), _limit(db)
            counts, hits = _matches(db, access, selected, params, words, number, limit)
            events = _events(db, caller, hits, language, enabled, registry)
            show_list = issues and counts.get("issues") and params.get("attachments", "0") == "0"
            if show_list:
                local = params.get("scope", "") in ("", "subprojects")
                show_list = pid in access.trackers if local else global_permission(db, caller, "view_issues")
            parts.extend(_results_html(target, params, words, counts, events, number, limit, pid, show_list))
        elif params["q"]:
            parts.append("<p>Enter a longer search term.</p>")
        if not issues and not wiki:
            return page(parts)
        nonce = secrets.token_urlsafe(24)
        parts.append(f'<script nonce="{nonce}">{SCRIPT.read_text(encoding="utf-8")}</script>')
        document = page(parts)
        policy = document.policy + f"; connect-src 'self'; script-src 'nonce-{nonce}'".encode()
        return replace(document, policy=policy)
