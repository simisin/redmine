# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated project jump menu for the Redmine JavaScript client."""

from html import escape
import json
import re
from urllib.parse import urlencode

from python_core_activity import base
from python_core_issues import _marks
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery, project_visibility, query_parameters
from python_core_search import _bookmarks, jump_ids
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT


def _projects(db, caller, condition, args):
    visible, bindings = project_visibility("p", caller)
    return bounded_rows(db, f"""
        SELECT p.id,p.name,p.identifier,p.lft,p.rgt FROM projects p
        WHERE p.status IN (1,5) AND ({visible}) AND ({condition}) ORDER BY p.lft
    """, (*bindings, *args))


def _recent(db, caller):
    ids = jump_ids(db, caller, "recently_used_project_ids")
    if not ids:
        return []
    raw = db.execute("SELECT others FROM user_preferences WHERE user_id=?", (caller.uid,)).fetchone()[0]
    count = re.search(r"^:recently_used_projects: ([0-9]{1,6})$", raw, re.M)
    ids = ids[:int(count[1]) if count else 3]
    rows = _projects(db, caller, f"p.id IN ({_marks(ids)})", ids)
    index = {row["id"]: row for row in rows}
    return [index[pid] for pid in ids if pid in index]


def _sections(db, caller, term):
    if term:
        literal = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = "%" + literal + "%"
        matches = _projects(db, caller, r"""
            LOWER(p.name) LIKE LOWER(?) ESCAPE '\' OR LOWER(p.identifier) LIKE LOWER(?) ESCAPE '\'
        """, (pattern, pattern))
        yield "Results", matches, True
        return
    mine = _projects(db, caller, "p.id IN (SELECT project_id FROM members WHERE user_id=?)", (caller.uid,))
    if mine:
        ids = _bookmarks(db, caller)
        yield "Bookmarks", _projects(db, caller, f"p.id IN ({_marks(ids)})", ids), True
        yield "Recently used", _recent(db, caller), False
        yield "All Projects", mine, True


def autocomplete(db, caller, query):
    params = query_parameters(query, {"q", "jump", "_"})
    term = params.get("q", "").strip()
    jump = params.get("jump", "")
    if "\0" in term or jump and not re.fullmatch("[a-zA-Z0-9_-]{1,100}", jump):
        raise InvalidProjectQuery
    suffix = "?" + urlencode({"jump": jump}) if jump else ""
    parts = []
    remaining = MAX_OUTPUT
    for title, rows, tree in _sections(db, caller, term):
        if not rows:
            continue
        parts.append(f"<strong>{title}</strong>")
        ends = []
        for row in rows:
            while ends and row["lft"] > ends[-1]:
                ends.pop()
            name = escape(row["name"])
            link = (f'<a title="{name}" href="{base(row)}{suffix}">'
                    f'<span style="padding-inline-start:{16 * len(ends)}px;">{name}</span></a>')
            remaining -= len(link.encode())
            if remaining < 0:
                raise ValueError("Project menu exceeds response limit")
            parts.append(link)
            if tree:
                ends.append(row["rgt"])
    if not parts and term:
        parts.append("<span>No data to display</span>")
    # Keep markup inside a single JavaScript string, including line separators.
    html = json.dumps("".join(parts), ensure_ascii=True).replace("<", "\\u003c")
    content = f"$('#project-jump .drdn-items.projects').html({html});\n".encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Project script exceeds response limit")
    return WikiDocument(content, "js", None)
