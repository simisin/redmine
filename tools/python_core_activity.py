# SPDX-License-Identifier: GPL-2.0-or-later
"""Built-in Redmine activity providers on one authenticated database snapshot."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from heapq import merge
from itertools import islice
import re

from python_catalog import MAX_ROWS
from python_core_attachments import author_resolver, encoded_filename
from python_core_issues import Access, _marks, access_for_projects
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_projects import InvalidProjectQuery, ProjectNotFound, timestamp
from python_core_search import PROJECT_KEY, SOURCES, _event, _projects, _segment
from python_core_text import journal_scope
from python_core_time_policy import _format, local_zone
from python_core_users import principal_visible
from python_core_writes import identifier
from python_news_detail_xml_route import _text
from python_trackers_route import _id

LABELS = {"issues": "Issues", "changesets": "Changesets", "news": "News", "documents": "Documents",
          "files": "Files", "wiki_edits": "Wiki edits", "messages": "Messages", "time_entries": "Spent time"}
DEFAULT = {"issues", "changesets", "news", "documents", "files"}
MODULES = {"files": "files", "wiki_edits": "wiki", "time_entries": "time_tracking",
           **{k: v.module for k, v in SOURCES.items() if k in LABELS}}


def base(project):
    if project is None:
        return ""
    key = project["identifier"]
    if not key or key.isdigit():
        key = str(_id(project["id"]))
    if not re.fullmatch(PROJECT_KEY, key):
        raise ProjectNotFound
    return "/projects/" + key


@dataclass
class Scope:
    projects: dict
    access: Access
    allowed: dict


def scope(db, caller, pid, children):
    ids = _projects(db, pid, "subprojects" if children else "", caller)
    return project_scope(db, caller, ids)


def project_scope(db, caller, ids):
    """Resolve module grants for project IDs already checked for visibility."""
    projects = {p["id"]: p for p in db.execute(
        f"SELECT id,name,identifier,parent_id FROM projects WHERE id IN ({_marks(ids)}) ORDER BY name,id", ids)}
    modules = defaultdict(set)
    for project, name in db.execute(f"SELECT project_id,name FROM enabled_modules WHERE project_id IN ({_marks(ids)})", ids):
        modules[name].add(project)
    access = access_for_projects(db, ids, caller, issue_projects=modules["issue_tracking"],
                                 time_projects=modules["time_tracking"])
    allowed = {kind: {p for p in modules[module] if access.permits(p, "view_" + kind)}
               for kind, module in MODULES.items()}
    allowed["issues"] = set(access.trackers)
    allowed["time_entries"] = access.show_hours
    return Scope(projects, access, allowed)


def window(db, uid, params, policy):
    zone = local_zone(db, uid)
    today = datetime.now(UTC).astimezone(zone).date()
    days = int(policy.get("activity_days_default", "10"))
    if not 1 <= days <= 3660:
        raise ValueError("Invalid activity window")
    try:
        end = date.fromisoformat(params.get("from", ""))
    except ValueError:
        end = today
    if not 100 <= end.year <= 9900:
        raise InvalidProjectQuery
    return zone, today, end + timedelta(days=1-days), end + timedelta(days=1)


def author_filter(db, caller, params):
    if params.get("user_id"):
        uid = identifier(params["user_id"])
        if not db.execute("SELECT 1 FROM users WHERE id=? AND status=1 AND type='User'", (uid,)).fetchone() or \
                not principal_visible(db, uid, caller):
            raise ProjectNotFound
        return uid
    return None


def _providers(db, kind, access, author):
    """Yield a row projection plus the extra row-level restrictions for each provider."""
    if kind in SOURCES and not (kind == "documents" and author):
        src = SOURCES[kind]
        actor = {"changesets": "i.user_id", "documents": (
            "(SELECT a.author_id FROM attachments a WHERE a.container_type='Document' "
            "AND a.container_id=i.id ORDER BY a.created_on,a.id LIMIT 1)")}.get(kind, "i.author_id")
        condition, args = access.visible() if kind == "issues" else ("TRUE", [])
        yield kind, f"""SELECT i.id,{src.project} project_id,{src.date} event_date,{actor} actor,{src.details}
            FROM {src.tables} WHERE {condition}""", args

    if kind == "issues":
        visible, args = access.visible()
        journals = journal_scope(access.roles, args, access.caller)
        yield "journal", f"""
            SELECT x.id,i.project_id,x.created_on event_date,x.user_id actor,x.notes description,
                   i.id issue_id,i.subject,t.name tracker,s.name status,s.is_closed
            FROM journals x JOIN issues i ON x.journalized_type='Issue' AND x.journalized_id=i.id
            JOIN trackers t ON t.id=i.tracker_id
            LEFT JOIN issue_statuses s ON CAST(s.id AS CHAR(20))=(SELECT d.value FROM journal_details d
                WHERE d.journal_id=x.id AND d.property='attr' AND d.prop_key='status_id' ORDER BY d.id LIMIT 1)
            WHERE {visible} AND EXISTS (SELECT 1 {journals} AND j.id=x.id)
              AND (x.notes<>'' OR s.id IS NOT NULL)""", args
    elif kind in ("files", "documents"):
        if kind == "documents":
            project, join = "d.project_id", "JOIN documents d ON a.container_type='Document' AND a.container_id=d.id"
        else:
            project = "CASE WHEN a.container_type='Project' THEN a.container_id ELSE v.project_id END"
            join = "LEFT JOIN versions v ON a.container_type='Version' AND a.container_id=v.id"
        yield "attachment", f"""SELECT a.id,{project} project_id,a.created_on event_date,a.author_id actor,
            a.filename,a.description FROM attachments a {join}""", []
    elif kind == "wiki_edits":
        key = "id" if hasattr(db, "engine") else "rowid"
        yield kind, f"""SELECT v.{key} id,w.project_id,v.updated_on event_date,v.author_id actor,
            v.comments description,p.id page_id,p.title,v.version FROM wiki_content_versions v
            JOIN wiki_pages p ON p.id=v.page_id JOIN wikis w ON w.id=p.wiki_id""", []
    elif kind == "time_entries":
        visible, args = access.visible()
        hours, bindings = access.time_scope()
        yield kind, f"""SELECT t.id,t.project_id,t.created_on event_date,t.user_id actor,t.comments description,
            t.hours,i.id issue_id,i.subject,k.name tracker,s.name status FROM time_entries t
            LEFT JOIN issues i ON i.id=t.issue_id AND i.project_id=t.project_id AND {visible}
            LEFT JOIN trackers k ON k.id=i.tracker_id LEFT JOIN issue_statuses s ON s.id=i.status_id
            WHERE {hours}""", args + bindings


def last_activity(db, caller, ids):
    context = project_scope(db, caller, ids)
    dates = {}
    for kind in DEFAULT:
        projects = context.allowed[kind]
        if projects:
            for _, sql, args in _providers(db, kind, context.access, None):
                query = (f"SELECT project_id,max(event_date) FROM ({sql}) events "
                         f"WHERE project_id IN ({_marks(projects)}) GROUP BY project_id")
                for pid, stamp in db.execute(query, (*args, *projects)):
                    if stamp:
                        dates[pid] = max(dates.get(pid, ""), stamp)
    return dates


def hours_text(hours, policy, locale="en"):
    unit = "label_f_hour" if hours < 2 else "label_f_hour_plural"
    return label(locale, unit).replace("%{value}", _format(hours, policy))


def _item(kind, row, project, locale, policy):
    key = _id(row["id"])
    group = (kind, key)
    if kind in SOURCES:
        event = _event(kind, row, "", locale)
        if kind == "messages" and row["parent_id"]:
            group = (kind, _id(row["parent_id"]))
    else:
        event_type = kind
        if kind == "attachment":
            title = row["filename"]
            url = f"/attachments/{key}/{encoded_filename(title)}"
        elif kind == "wiki_edits":
            version = _id(row["version"])
            title = f'Wiki edit: {row["title"]} (#{version})'
            url = f'{base(project)}/wiki/{_segment(row["title"])}?version={version}'
            event_type, group = "wiki-page", (kind, _id(row["page_id"]))
        else:
            related = project["name"]
            if row["issue_id"]:
                iid = _id(row["issue_id"])
                group = ("issues", iid)
                status = f' ({row["status"]})' if row["status"] else ""
                related = f'{row["tracker"]} #{iid}{status}: {row["subject"]}'
            if kind == "journal":
                title, url = related, f"/issues/{iid}#change-{key}"
                event_type = "issue-closed" if row["is_closed"] else "issue-edit" if row["status"] else "issue-note"
            else:
                title = f'{hours_text(row["hours"], policy, locale)} ({related})'
                url = base(project) + "/time_entries"
                if row["issue_id"]:
                    url += f"?issue_id={iid}"
                event_type = "time-entry"
        event = dict(title=_text(title, 8192, required=True), url=url, type=event_type,
                     description=_text(row["description"], 48 * 1024), datetime=timestamp(row["event_date"]))
    return dict(event, project=project, actor=row["actor"], group=group, entry_id=f"/activity#{kind}-{key}")


def _stream(source, cursor):
    for row in cursor:
        yield source, row


def events(db, context, kinds, author, language, policy, *, dates=None, limit=MAX_ROWS):
    caller = context.access.caller
    locale = anonymous_locale(caller_language(db, caller.uid, language_settings(db)), language)
    streams = []
    for kind in kinds:
        projects = context.allowed[kind]
        if not projects:
            continue
        for name, sql, args in _providers(db, kind, context.access, author):
            query = f"SELECT * FROM ({sql}) events WHERE project_id IN ({_marks(projects)})"
            args.extend(projects)
            if author:
                query += " AND actor=?"
                args.append(author)
            if dates:
                query += " AND event_date>=? AND event_date<?"
                args.extend(d.isoformat() for d in dates)
            query += " ORDER BY event_date DESC,id DESC LIMIT ?"
            streams.append(_stream(name, db.execute(query, (*args, limit + 1))))
    # Keep one head per provider and at most one page plus a lookahead record.
    ordered = merge(*streams, key=lambda pair: pair[1]["event_date"], reverse=True)
    rows = list(islice(ordered, limit + 1))
    items = [_item(name, row, context.projects[row["project_id"]], locale, policy) for name, row in rows[:limit]]
    ids = {_id(item["actor"]) for item in items if item["actor"]}
    if author:
        ids.add(author)
    names = author_resolver(db, language, caller)(ids)
    for item in items:
        item["author"] = names.get(item["actor"], {}).get("name", "")
    return items, names.get(author, {}).get("name", ""), len(rows) > limit
