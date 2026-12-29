# SPDX-License-Identifier: GPL-2.0-or-later
"""Standalone project overview, activity timeline and personal filters."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from html import escape
import re
from urllib.parse import urlencode
from xml.etree.ElementTree import Element, SubElement, tostring

from python_catalog import MAX_ROWS, MAX_VALUES, WriteOperation
from python_core_activity import DEFAULT, LABELS, author_filter, base, events, scope, window
from python_core_field_forms import StaleField, revision
from python_core_issue_bulk_form import page
from python_core_issues import editor_snapshot
from python_core_overview import STYLE, overview, render_overview
from python_core_workflow_forms import project_action, project_form
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, query_parameters, visible_project
from python_core_search import PROJECT_KEY, _bookmarks
from python_core_time_html import _hidden
from python_core_user_preferences import _sections, save_options
from python_core_user_writes import _preferences
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start
from python_core_writes import WriteResponse, check_form_request, decode_body, unique_fields
from python_tracker_xml_route import _text

OVERVIEW = re.compile(rf"/projects/(?P<key>(?!(?:new|autocomplete)$){PROJECT_KEY})(?P<bookmark>/bookmark)?")
ACTIVITY = re.compile(rf"(?:/projects/(?P<key>{PROJECT_KEY}))?/activity(?P<atom>\.atom)?")
FILTERS = {"show_" + kind for kind in LABELS} | {"with_subprojects", "from", "user_id"}
TIMELINE_STYLE = STYLE + """
.filters{display:flex;gap:.75rem;flex-wrap:wrap;align-items:end}
.filters label{min-width:0}.filters input,.filters select{max-width:100%;box-sizing:border-box}
.filters input[type=checkbox]{width:auto}.filters .check{display:flex;align-items:center;gap:.4rem}
article h3{font-size:1rem}article p{white-space:pre-wrap}article.related{margin-left:1.25rem}
.activity-day{margin:1.5rem 0 0;padding:.4rem;background:#ebf2f9;color:#183957;font-size:1rem}
"""


def _save(db, uid, policy, changes):
    _preferences(db, uid, {}, policy)
    save_options(db, uid, changes)


def _bookmark(db, caller, policy, project, method, params, raw):
    if set(params) - {"revision", "_method"} or params.get("_method", "delete") != "delete":
        raise InvalidProjectQuery
    pid = project["id"]
    token = revision(params.get("revision", "") if method in ("POST", "DELETE") else None,
                     "bookmark", caller.uid, pid, raw)
    ids = list(_bookmarks(db, caller))
    if method in ("GET", "HEAD"):
        return token, pid in ids
    if method == "DELETE" or "_method" in params:
        changes = {"bookmarked_project_ids": [p for p in ids if p != pid]}
    else:
        ids = list(dict.fromkeys([*ids, pid]))
        if len(ids) > MAX_VALUES:
            raise InvalidProjectQuery
        changes = {"bookmarked_project_ids": ids, "recently_used_project_ids": []}
        recent = _sections(raw).get("recently_used_project_ids")
        if recent:
            value = recent.split(":", 2)[2].strip().strip("'\"")
            if value and not re.fullmatch(r"[1-9]\d{0,18}(,[1-9]\d{0,18})*", value):
                raise ValueError("Unsupported recent projects")
            changes["recently_used_project_ids"] = [int(i) for i in value.split(",") if i and int(i) != pid]
    _save(db, caller.uid, policy, changes)
    return WriteResponse(302, location=base(project).encode())


def atom_feed(origin, target, tail, title, items):
    root = Element("feed", xmlns="http://www.w3.org/2005/Atom")
    url = origin + target
    SubElement(root, "title").text = _text(title)
    SubElement(root, "link", rel="self", href=url + ".atom" + tail)
    SubElement(root, "link", rel="alternate", href=url + tail)
    SubElement(root, "id").text = url + tail
    SubElement(root, "updated").text = items[0]["datetime"] if items else datetime.now(UTC).isoformat(timespec="seconds")
    SubElement(SubElement(root, "author"), "name").text = "Redmine"
    for item in items:
        entry = SubElement(root, "entry")
        SubElement(entry, "id").text = origin + item["entry_id"]
        SubElement(entry, "link", rel="alternate", href=origin + item["url"])
        SubElement(entry, "updated").text = item["datetime"]
        SubElement(entry, "title").text = _text(item["title"])
        SubElement(entry, "content", type="text").text = item["description"] or ""
        if item["author"]:
            SubElement(SubElement(entry, "author"), "name").text = item["author"]
    content = tostring(root, encoding="utf-8", xml_declaration=True)
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive activity feed")
    return WikiDocument(content, "atom", None)


def _timeline(items, zone, pid, *, links=True, issue_links=False, time_links=False):
    groups = defaultdict(lambda: defaultdict(list))
    for event in items:
        when = datetime.fromisoformat(event["datetime"]).astimezone(zone)
        groups[when.date()][event["group"]].append((when, event))
    for day, records in groups.items():
        yield f'<h2 class="activity-day">{day}</h2>'
        for group in records.values():
            for index, (when, event) in enumerate(group):
                project = event["project"]
                prefix = escape(project["name"]) + " · " if pid != project["id"] else ""
                css = event["type"] + (" related" if index else "")
                title = escape(event["title"])
                if (links or (issue_links and event["url"].startswith("/issues/"))
                        or (time_links and event["type"] == "time-entry")):
                    title = f'<a href="{escape(event["url"])}">{title}</a>'
                yield (f'<article class="{css}"><small><time datetime="{event["datetime"]}">{when:%H:%M}</time> '
                       f'{escape(event["author"])}</small><h3>{prefix}{title}</h3>')
                if text := event["description"]:
                    yield "<p>" + escape(text if len(text) <= 500 else text[:497] + "...") + "</p>"
                yield "</article>"


def _filters(target, available, selected, end, author, children, token, session):
    parts = [f'<form class="filters" method="get" action="{target}">',
             f'<label>Through<input name="from" type="date" value="{end}"></label>',
             f'<label>Author ID<input name="user_id" type="number" min="1" value="{author or ""}"></label>']
    if target != "/activity":
        parts.append('<label>Subprojects<select name="with_subprojects">')
        for key, name in (("1", "Include"), ("0", "Exclude")):
            parts.append(f'<option value="{key}"{" selected" if (key == "1") == children else ""}>{name}</option>')
        parts.append("</select></label>")
    for kind in available:
        checked = " checked" if kind in selected else ""
        parts.append(f'<label class="check"><input name="show_{kind}" type="checkbox" value="1"{checked}>'
                     f'{LABELS[kind]}</label>')
    parts.append("<button>Apply</button></form>")
    if token and selected:
        parts.append(project_form(target, token, session))
        parts.extend(_hidden("show_" + kind, "1") for kind in selected)
        parts.extend([_hidden("from", end), _hidden("user_id", author or ""),
                      _hidden("with_subprojects", int(children)), "<button>Save event types</button></form>"])
    return "".join(parts)


def _activity(db, caller, policy, project, params, raw, language, enabled, atom, submit, host, session):
    pid = project["id"] if project else None
    children = params.get("with_subprojects", policy.get("display_subprojects_issues", "1")) == "1"
    context = scope(db, caller, pid, children)
    available = [kind for kind in LABELS if context.allowed[kind]]
    selected = [kind for kind in available if "show_" + kind in params]
    author = author_filter(db, caller, params)
    zone, today, start, stop = window(db, caller.uid, params, policy)
    end = stop - timedelta(days=1)
    target = base(project) + "/activity"
    if not selected:
        if submit:
            raise InvalidProjectQuery
        saved = _sections(raw).get("activity_scope", "")
        choices = set(re.findall(r"^- ([a-z_]+)$", saved, re.M)) & set(available)
        selected = [kind for kind in available if author or kind in (choices or DEFAULT)]
    filters = {"show_" + kind: 1 for kind in selected}
    if author:
        filters["user_id"] = author
    if pid:
        filters["with_subprojects"] = int(children)
    tail = "?" + urlencode(filters) if filters else ""
    token = None
    if "preferences" in enabled:
        token = revision(params.get("revision", "") if submit else None, "activity", caller.uid, pid, raw)
    if submit:
        _save(db, caller.uid, policy, {"activity_scope": selected})
        return WriteResponse(302, location=(target + "?" + urlencode({**filters, "from": end})).encode())
    limit = int(policy.get("feeds_limit", "15")) if atom else MAX_ROWS
    if not 0 <= limit <= MAX_ROWS:
        raise ValueError("Unsupported feed limit")
    items, name, truncated = events(db, context, selected, author, language, policy, limit=limit,
                                    dates=None if atom else (start, stop))
    title = project["name"] if pid else policy.get("app_title", "Redmine")
    if atom:
        label = name or (LABELS[selected[0]] if len(selected) == 1 else "Activity")
        return atom_feed("https://" + host.decode("ascii"), target, tail, f"{title}: {label}", items)
    parts = [_start(title + " · Activity", TIMELINE_STYLE), session.workspace_nav() if session else "", "<nav>"]
    if pid and "overview" in enabled:
        parts.append(f'<a href="{base(project)}">Overview</a>')
    parts += [f'<a href="{target}.atom{escape(tail)}">Atom</a></nav>', f'<h1>{escape(title)} · Activity</h1>',
              _filters(target, available, selected, end, author, children, token, session),
              f'<p>{start} – {end} {escape(name)}</p>', '<nav aria-label="Activity dates">']
    for label, day in (("Previous", start - timedelta(days=1)), ("Next", min(today, end + (stop-start)))):
        if label == "Previous" or end < today:
            parts.append(f'<a href="{target}?{escape(urlencode({**filters, "from": day}))}">{label}</a>')
    parts.append("</nav>")
    if not items:
        parts.append("<p>No activity in this period.</p>")
    if truncated:
        parts.append(f"<p>Showing the latest {limit} events. Narrow the filters to see earlier entries.</p>")
    parts.extend(_timeline(items, zone, pid, links=session is None, issue_links="issues" in enabled,
                           time_links="time_entries" in enabled))
    return page(parts)


def dashboard(path, credential, route, method, query, language, headers, host, body, enabled, *, session=None):
    submit = method in ("POST", "DELETE")
    activity = route.re is ACTIVITY
    if submit:
        if "preferences" not in enabled:
            raise ProjectUnavailable
        check_form_request(headers, host)
        params = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields, max_form_fields=16)
        if session:
            csrf = params.pop("authenticity_token", "")
        if query or activity and params.keys() - FILTERS - {"revision"}:
            raise InvalidProjectQuery
    else:
        params = query_parameters(query, FILTERS | {"submit"} if activity else {"jump"}, max_fields=16)
    op = WriteOperation.SAVE_PROJECT_PREFERENCES if submit else None
    with editor_snapshot(path, credential, session, op) as (db, caller):
        if not caller.permits_scope("view_project"):
            raise ProjectUnavailable
        project = visible_project(db, route["key"], caller) if route["key"] else None
        if session and submit:
            target = base(project) + ("/activity" if activity else "/bookmark")
            action = "delete" if "_method" in params else "post"
            session.check_form_token(project_action(target, action, params.get("revision", "")), csrf)
        policy = dict(db.execute("""SELECT name,value FROM settings WHERE name IN (
            'activity_days_default','display_subprojects_issues','feeds_limit','app_title','timespan_format',
            'default_users_time_zone','ui_theme','new_item_menu_tab',
            'default_users_hide_mail','default_users_auto_watch_on','default_users_no_self_notified')"""))
        prefs = db.execute("SELECT others FROM user_preferences WHERE user_id=? LIMIT 2", (caller.uid,)).fetchall()
        if len(prefs) > 1:
            raise ValueError("Ambiguous preferences")
        raw = prefs[0][0] if prefs else None
        try:
            if activity:
                return _activity(db, caller, policy, project, params, raw, language, enabled, route["atom"], submit, host, session)
            bookmark = None
            if "preferences" in enabled:
                bookmark = _bookmark(db, caller, policy, project, method, params if submit else {}, raw)
                if submit:
                    return bookmark
        except StaleField:
            return page([_start("Preferences changed", STYLE), "<h1>Preferences changed. Reload and try again.</h1>"], 409)
        result = overview(db, caller, project, language, enabled, params.get("jump"), policy, bookmark, session)
    return render_overview(result)
