# SPDX-License-Identifier: GPL-2.0-or-later
"""Project issue reports for local sessions and authenticated issue readers."""

import re
from collections import Counter, defaultdict
from html import escape
from urllib.parse import urlencode

from python_catalog import MAX_VALUES, _boolean
from python_core_group_admin import _user_order
from python_core_issue_columns import _tracker_choices
from python_core_issue_export import _csv, options
from python_core_issue_includes import _rows
from python_core_issues import _marks, editor_snapshot, project_access, project_scope
from python_core_projects import VERSION_SHARING, assignees, format_user_name, project_visibility, query_parameters
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start
from python_tracker_xml_route import _text
from python_trackers_route import _id

DIMENSIONS = {
    "tracker": ("Tracker", "tracker_id"),
    "priority": ("Priority", "priority_id"),
    "assigned_to": ("Assignee", "assigned_to_id"),
    "author": ("Author", "author_id"),
    "version": ("Version", "fixed_version_id"),
    "subproject": ("Subproject", "project_id"),
    "category": ("Category", "category_id"),
}
REPORT_PATH = re.compile(
    r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/issues/report"
    r"(?!\.csv)(?:/(?P<detail>" + "|".join(DIMENSIONS) + r"))?(?:\.(?P<format>html|csv))?"
)
TOTALS = ("Open", "Closed", "Total")
NONE = (None, "[none]")
MAX_CELLS = 20000


def _labels(rows):
    return [(_id(uid), _text(name, required=True)) for uid, name in rows]


def _statuses(db, trackers):
    # Rails takes both ends of transitions, including those for child trackers.
    if not trackers:
        return []
    return _labels(_rows(db, f"""
        SELECT id,name FROM issue_statuses s WHERE EXISTS (
            SELECT 1 FROM workflows w WHERE w.type='WorkflowTransition'
            AND w.tracker_id IN ({_marks(trackers)}) AND w.old_status_id<>w.new_status_id
            AND s.id IN (w.old_status_id,w.new_status_id))
        ORDER BY position,id
    """, tuple(trackers)))


def _members(db, pid, groups):
    kinds = "('User','Group')" if groups else "('User')"
    order = _user_order(db).removesuffix(",u.id")
    ids = [_id(row[0]) for row in _rows(db, f"""
        SELECT u.id FROM users u WHERE u.status=1 AND u.type IN {kinds}
        AND EXISTS (SELECT 1 FROM members m WHERE m.project_id=? AND m.user_id=u.id)
        ORDER BY u.type DESC,{order},u.lastname,u.id
    """, (pid,), MAX_VALUES)]
    names = assignees(db, set(ids))
    return [(uid, names[uid]["name"]) for uid in ids]


def _dimensions(db, access, pid, requested, settings, include_children):
    trackers, pairs, _ = _tracker_choices(db, access, pid)
    statuses = _statuses(db, list(map(int, trackers)))
    rows = {}
    if "tracker" in requested:
        local = {tid for project, tid in pairs if project == pid}
        rows["tracker"] = [(int(tid), name) for tid, name in trackers.items() if include_children or int(tid) in local]
    if "priority" in requested:
        rows["priority"] = _labels(_rows(db, """
            SELECT id,name FROM enumerations WHERE type='IssuePriority' ORDER BY position DESC,id DESC
        """, ()))
    if "author" in requested:
        rows["author"] = _members(db, pid, False)
    if "assigned_to" in requested:
        # Rails formats a new User with only the first name set to the empty-choice label.
        empty = format_user_name(NONE[1], "", "", settings.get("user_format", "firstname_lastname"))
        rows["assigned_to"] = _members(db, pid, settings.get("issue_group_assignment") == "1") + [(None, empty)]
    if "category" in requested:
        rows["category"] = _labels(_rows(db, """
            SELECT id,name FROM issue_categories WHERE project_id=? ORDER BY name,id
        """, (pid,))) + [NONE]
    if "version" in requested:
        rows["version"] = _labels(_rows(db, """
            SELECT v.id,v.name FROM versions v JOIN projects owner ON owner.id=v.project_id
            JOIN projects target ON target.id=? WHERE owner.status<>9
        """ + VERSION_SHARING + " ORDER BY v.effective_date IS NULL,v.effective_date,v.name,v.id", (pid,))) + [NONE]
    if "subproject" in requested:
        visible, args = project_visibility("p", access.caller, permission=None)
        rows["subproject"] = _labels(_rows(db, f"""
            SELECT p.id,p.name FROM projects p JOIN projects root ON root.id=?
            WHERE p.lft>root.lft AND p.rgt<root.rgt AND p.status IN (1,5) AND {visible} ORDER BY p.lft
        """, (pid, *args)))
    return statuses, rows


def _counts(db, visible, args, pid, dimension, include_children):
    field = DIMENSIONS[dimension][1]
    if dimension == "subproject":
        scope = "p.lft>root.lft AND p.rgt<root.rgt"
    elif include_children:
        scope = "p.lft>=root.lft AND p.rgt<=root.rgt"
    else:
        scope = "i.project_id=root.id"
    grouped = _rows(db, f"""
        SELECT i.{field},s.id,s.is_closed,count(*) FROM issues i
        JOIN issue_statuses s ON s.id=i.status_id JOIN projects p ON p.id=i.project_id
        JOIN projects root ON root.id=? WHERE {scope} AND {visible}
        GROUP BY i.{field},s.id,s.is_closed
    """, (pid, *args), MAX_CELLS)
    counts = defaultdict(Counter)
    totals = Counter()
    for key, status, closed, count in grouped:
        for column in (_id(status), "Closed" if _boolean(closed) else "Open", "Total"):
            counts[key][column] += count
            # Visible issues can have former authors or categories from another project.
            totals[column] += count
    return counts, totals


def _target(pid, dimension, key, column="Total"):
    query = {"status_id": {"Open": "open", "Closed": "closed", "Total": "*"}.get(column, column)}
    if dimension == "subproject":
        pid = key
        query["subproject_id"] = "!*"
    else:
        query[DIMENSIONS[dimension][1]] = key if key is not None else "!*"
    return escape(f"/projects/{pid}/issues?" + urlencode(query))


def _table(pid, dimension, rows, statuses, counts, totals, issue_projects):
    columns = statuses + [(label, label) for label in TOTALS]
    css = "issue-report-detailed" if statuses else "issue-report"
    title = DIMENSIONS[dimension][0]
    out = [f'<div class="scroll" role="region" aria-label="{title}" tabindex="0">',
           f'<table class="list {css}"><thead><tr><th scope="col">{title}</th>']
    out.extend(f'<th scope="col">{escape(label)}</th>' for _, label in columns)
    out.append("</tr></thead><tbody>")
    for key, name in rows:
        label = escape(name or NONE[1])
        if dimension != "subproject" or key in issue_projects:
            href = _target(pid, dimension, key)
            label = f'<a href="{href}">{label}</a>'
        out.append(f'<tr><th scope="row">{label}</th>')
        for column, _ in columns:
            value = counts[key][column]
            if value:
                link = _target(pid, dimension, key, column)
                out.append(f'<td><a href="{link}">{value}</a></td>')
            else:
                out.append("<td>-</td>")
        out.append("</tr>")
    out.append('</tbody><tfoot><tr><th scope="row">Total</th>')
    out.extend(f"<td>{totals[column]}</td>" for column, _ in columns)
    out.append("</tr></tfoot></table></div>")
    return "".join(out)


def _charts(title, rows, statuses, counts):
    """Show the same matrix from both axes without executable chart data."""
    out = ['<div class="charts">']
    remaining = MAX_OUTPUT
    for transpose, groups, series, heading in ((False, rows, statuses, title), (True, statuses, rows, "Status")):
        out.append(f"<section><h2>Issues by {heading}</h2>")
        first = True
        for group, name in groups:
            data = [(label, counts[key][group] if transpose else counts[group][key]) for key, label in series]
            total = sum(value for _, value in data)
            if not total:
                continue
            expanded = " open" if first else ""
            first = False
            out.append(f'<details{expanded}><summary>{escape(name or NONE[1])} · {total}</summary>')
            for label, value in data:
                if value:
                    text = escape(label or NONE[1])
                    remaining -= 2 * len(text.encode()) + 160
                    if remaining < 0:
                        raise ValueError("Excessive issue report chart")
                    out.append(f'<div class="bar"><span>{text}</span>'
                               f'<meter aria-label="{text} out of {total}" min="0" max="{total}" value="{value}"></meter>'
                               f'<strong>{value}</strong></div>')
            out.append("</details>")
        if first:
            out.append("<p>No matching issues</p>")
        out.append("</section>")
    return "".join(out) + "</div>"


STYLE = """
body{max-width:78rem;background:#f2f6f9;color:#152c43}h1{font-size:1.8rem}h2{font-size:1.1rem;margin:.35rem 0 .9rem}
.overview,.charts{display:grid;gap:1rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,29rem),1fr))}
section{background:white;border:1px solid #cfdae4;border-radius:.85rem;padding:1rem;min-width:0;margin-bottom:1rem}
section a,main>a{color:#075e56;text-underline-offset:.2em}section h2 a{float:right;font-size:.9rem}
.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:.6rem;text-align:right;border-bottom:1px solid #d9e1eb}th:first-child{text-align:left;min-width:6rem}
thead,tfoot{background:#eaf1f7}td a{display:block;font-weight:650}td a:hover{background:#ccf1e9}
summary{cursor:pointer;padding:.5rem 0;font-weight:600}details{border-top:1px solid #e0e6ed}
.bar{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr) auto;align-items:center;gap:.8rem}
meter{width:100%;height:1.4rem}select,button{padding:.5rem;font:inherit;border-radius:.4rem;border:1px solid #708495}
form{display:flex;align-items:end;gap:.75rem;flex-wrap:wrap;margin-top:1rem}label{display:grid;gap:.3rem}
button{background:#135e58;color:white;cursor:pointer}main{overflow-wrap:anywhere}
:focus-visible{outline:3px solid #c45108;outline-offset:2px}
"""

EXPORT = """
<form method="get" action="{}.csv">
<label>Encoding<select name="encoding"><option>UTF-8</option><option>ISO-8859-1</option></select></label>
<label>Separator<select name="field_separator"><option value=",">Comma</option>
<option value=";">Semicolon</option><option value=".">Period</option></select></label>
<button>Export CSV</button></form>
"""


def read_issue_report(path, route, query, nometa, origin, thumbnails, language, *, credential, session=None):
    detail = route["detail"]
    csv = route["format"] == "csv"
    params = query_parameters(query, {"encoding", "field_separator"} if csv else set())
    requested = [detail] if detail else DIMENSIONS
    with editor_snapshot(path, credential, session) as (db, caller):
        access = project_access(db, caller=caller)
        pid = project_scope(db, route["key"], access)
        project = db.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()[0]
        policies = _rows(db, """
            SELECT name,value FROM settings WHERE name IN ('display_subprojects_issues','issue_group_assignment','user_format')
        """, (), 3)
        settings = dict(policies)
        if len(settings) != len(policies):
            raise ValueError("Ambiguous report settings")
        children = settings.get("display_subprojects_issues", "1") == "1"
        statuses, rows = _dimensions(db, access, pid, requested, settings, children)
        if sum(map(len, rows.values())) * (3 + (len(statuses) if detail else 0)) > MAX_CELLS:
            raise ValueError("Too many issue report cells")
        visible, args = access.visible()
        results = {key: _counts(db, visible, args, pid, key, children) for key in requested}
    if csv:
        columns = statuses + [("Open", "open"), ("Closed", "closed"), ("Total", "Total")]
        counts, _ = results[detail]
        table = {"header": [""] + [label for _, label in columns],
                 "rows": [[name] + [str(counts[key][col]) for col, _ in columns] for key, name in rows[detail]]}
        params.setdefault("encoding", "ISO-8859-1")
        content = _csv(table, *options(params))
        if len(content) > MAX_OUTPUT:
            raise ValueError("Excessive issue report export")
        return WikiDocument(content, "csv", f"report-{detail}.csv")
    root = f"/projects/{pid}/issues"
    base = root + "/report"
    title = f"{project} · Issue reports"
    parts = [_start(title, STYLE)]
    if session:
        parts.append(session.workspace_nav())
    parts.append(f'<a href="{root}">Issues</a> · <a href="{base}">All reports</a><h1>{escape(title)}</h1>')
    if not detail:
        parts.append('<div class="overview">')
    for key in requested:
        if not detail and key == "subproject" and not rows[key]:
            continue
        label, _ = DIMENSIONS[key]
        link = "" if detail else f'<a href="{base}/{key}">Details</a>'
        parts.append(f'<section id="report-{key}"><h2>{label}{link}</h2>')
        if not statuses or not rows[key]:
            parts.append("<p>No data to display</p></section>")
            continue
        counts, totals = results[key]
        parts.append(_table(pid, key, rows[key], statuses if detail else [], counts, totals, access.trackers))
        if detail:
            parts.append(EXPORT.format(f"{base}/{key}"))
        parts.append("</section>")
        if detail:
            parts.append(_charts(label, rows[key], statuses, counts))
    if not detail:
        parts.append("</div>")
    data = ("".join(parts) + "</main></body></html>").encode()
    if len(data) > MAX_OUTPUT:
        raise ValueError("Excessive issue report output")
    return WikiDocument(data, "html", None, FORM_POLICY)
