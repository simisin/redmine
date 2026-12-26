# SPDX-License-Identifier: GPL-2.0-or-later
"""Local browser issue and Wiki reference suggestions."""

import json
import re

from python_core_issues import _marks, project_access
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, query_parameters, visible_project,
)
from python_core_resources import project_wiki, resource_permissions
from python_core_search import PROJECT_KEY, _projects
from python_core_text import text_match
from python_core_wiki_export import WikiDocument
from python_tracker_xml_route import _text
from python_trackers_route import _id

AUTOCOMPLETE = re.compile(r"/(?P<kind>issues|wiki_pages)/auto_complete(?:\.json)?")
SCOPES = {"", "none", "all", "system", "tree", "hierarchy", "descendants", "my_projects", "bookmarks"}


def _short(value):
    return value[:252] + "..." if len(value) > 255 else value


def _wiki(db, caller, project, question):
    if not project:
        return []
    try:
        resource_permissions(db, project, "wiki", caller)
        wiki = project_wiki(db, project)
    except (ProjectUnavailable, ProjectNotFound):
        return []
    rows = db.execute("""SELECT id,title FROM wiki_pages
        WHERE wiki_id=? AND lower(title) LIKE lower(?) ORDER BY id DESC LIMIT 10""",
                      (wiki["id"], "%" + question + "%"))
    return [{"id": _id(iid), "label": _short(_text(title, required=True)), "value": title}
            for iid, title in rows]


def _scope(db, caller, pid, scope, conditions, args):
    if scope in ("my_projects", "bookmarks"):
        ids = _projects(db, None, scope, caller)
        conditions.append(f"p.id IN ({_marks(ids)})")
        args.extend(ids)
    elif pid and scope not in ("all", "system"):
        if scope == "tree":
            conditions.append("""EXISTS (SELECT 1 FROM projects a JOIN projects b ON b.id=?
                WHERE a.lft<=b.lft AND a.rgt>=b.rgt AND a.lft<=p.lft AND a.rgt>=p.rgt)""")
        elif scope in ("hierarchy", "descendants"):
            ancestor = " OR (p.lft<a.lft AND p.rgt>a.rgt)" if scope == "hierarchy" else ""
            conditions.append(f"""EXISTS (SELECT 1 FROM projects a WHERE a.id=?
                AND ((p.lft>=a.lft AND p.rgt<=a.rgt){ancestor}))""")
        else:
            conditions.append("p.id=?")
        args.append(pid)


def _issues(db, caller, project, params, question):
    scope = params.get("scope", "")
    status = params.get("status", "")
    excluded = params.get("issue_id", "")
    if (scope not in SCOPES or status not in ("", "o", "c") or
            excluded and (not re.fullmatch("[0-9]{1,19}", excluded) or int(excluded) >= 2**63)):
        raise InvalidProjectQuery
    pid = project["id"] if project else None
    access = project_access(db, caller=caller, project_id=pid if scope in ("", "none") else None)
    visible, args = access.visible()
    conditions = [visible]
    _scope(db, caller, pid, scope, conditions, args)
    if status:
        conditions.append("s.is_closed=?")
        args.append(int(status == "c"))
    if excluded:
        conditions.append("i.id<>?")
        args.append(int(excluded))

    sql = """SELECT i.id,t.name,i.subject FROM issues i JOIN projects p ON p.id=i.project_id
        JOIN issue_statuses s ON s.id=i.status_id JOIN trackers t ON t.id=i.tracker_id WHERE """
    sql += " AND ".join(conditions)
    rows = []
    match = re.fullmatch(r"#?([0-9]{1,19})", question)
    if match and int(match[1]) < 2**63:
        rows.extend(db.execute(sql + " AND i.id=?", (*args, int(match[1]))))
    if question:
        sql += " AND " + text_match("i.subject", "~", [question], args)
    rows.extend(db.execute(sql + " ORDER BY i.id DESC LIMIT 10", args))
    return [{"id": _id(iid), "value": iid, "label": f"{_text(tracker)} #{iid}: {_short(_text(subject) or '')}"}
            for iid, tracker, subject in rows]


def suggestions(path, session, route, query):
    with session.snapshot(path) as (db, caller):
        wiki = route["kind"] == "wiki_pages"
        fields = {"q", "project_id", "_"}
        if not wiki:
            fields.update(("scope", "term", "issue_id", "status"))
        params = query_parameters(query, fields)
        key = params.get("project_id")
        question = params.get("q", params.get("term", "")).strip()
        if (key and not re.fullmatch(PROJECT_KEY, key) or len(question) > 256
                or any(ord(c) < 32 or ord(c) == 127 for c in question)):
            raise InvalidProjectQuery
        project = visible_project(db, key, caller) if key else None
        items = _wiki(db, caller, project, question) if wiki else _issues(db, caller, project, params, question)
        return WikiDocument(json.dumps(items, ensure_ascii=False).encode(), "json", None)
