# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated, read-only destination for issue links."""

import re
from html import escape

from python_core_downloads import CSP
from python_core_issues import read_issues
from python_core_projects import InvalidProjectQuery
from python_core_wiki_export import WikiDocument
from python_core_wiki_issues import resolve_issues
from python_core_wiki_render import MAX_OUTPUT, Expansions, _start
from python_tracker_xml_route import _text

ISSUE_VIEW_PATH = re.compile(r"/issues/(?P<id>[0-9]{1,19})(?:\.(?P<format>html))?")
STYLE = """
header{border-bottom:1px solid #cedbe7;padding-bottom:1rem}
header p{margin:.35rem 0;color:#425b70;font-weight:600}h1{margin:.5rem 0 1rem}
dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(12rem,100%),1fr));gap:1rem;
padding:1rem 1.25rem;background:#f1f6fa;border-radius:.6rem}
dt{font-size:.875rem;color:#425b70}dd{margin:0;font-weight:600}
progress{vertical-align:middle;max-width:55%;margin-right:.6rem;accent-color:#12675c}
.prose{white-space:pre-wrap}section{margin-top:2rem}article{margin:0;padding:1rem}
article:target{border-left:4px solid #d18e21}article:has(:target){background:#fff4cd}
article time{display:block;font-size:.875rem;font-variant-numeric:tabular-nums}
.journal-link{float:right;margin-left:1rem;font-weight:600}
.changes{margin:.5rem 0;padding-left:1.25rem}.changes del{color:#814236}.changes ins{color:#116352}
.private{display:inline-block;color:#713b15;background:#fff1d9;padding:0 .5rem;border-radius:.4rem}
"""


def _fields(issue):
    for key, label in (("status", "Status"), ("priority", "Priority"), ("assigned_to", "Assignee"),
                       ("author", "Author"), ("category", "Category"), ("fixed_version", "Target version")):
        if key in issue:
            yield label, issue[key]["name"]
    for key, label in (("start_date", "Start date"), ("due_date", "Due date"), ("estimated_hours", "Estimated hours"),
                       ("spent_hours", "Spent hours"), ("updated_on", "Updated")):
        if issue.get(key) is not None:
            yield label, str(issue[key])
    for field in issue.get("custom_fields", []):
        value = field.get("value")
        if value:
            yield field["name"], ", ".join(map(str, value)) if isinstance(value, list) else str(value)


def _changes(details, fields, statuses):
    parts = ['<ul class="changes">']
    for change in details:
        key, kind = change["name"], change["property"]
        old, new = change["old_value"], change["new_value"]
        if kind == "cf":
            name = fields.get(key, "Custom field #" + key)
        elif kind == "relation":
            name = "Relation · " + key
        elif kind == "attachment":
            name = "Attachment"
        else:
            name = key.removesuffix("_id").replace("_", " ").capitalize()
            if key == "status_id":
                old, new = statuses.get(old, old), statuses.get(new, new)
        parts.append(f'<li><b>{escape(name)}</b> ')
        if old:
            parts.append(f'<del>{escape(old)}</del>')
        if old and new:
            parts.append(" → ")
        if new:
            parts.append(f'<ins>{escape(new)}</ins>')
        parts.append("</li>")
    return "".join(parts) + "</ul>"


def _history(db, issue, links):
    journals = issue["journals"]
    if not journals:
        return ""
    fields = {str(field["id"]): field["name"] for field in issue.get("custom_fields", [])}
    ids = {value for entry in journals for change in entry["details"] if change["name"] == "status_id"
           for value in (change["old_value"], change["new_value"]) if value}
    statuses = {}
    if ids:
        marks = ",".join("?" for _ in ids)
        rows = db.execute(f"SELECT id,name FROM issue_statuses WHERE id IN ({marks})", tuple(ids))
        statuses = {str(row[0]): _text(row[1], required=True) for row in rows}
    parts = ['<section id="history"><h2>History</h2>']
    for entry in journals:
        index = entry["note_index"]
        author = escape(entry.get("user", {}).get("name", "Anonymous"))
        stamp = escape(entry["created_on"])
        date = stamp.replace("T", " ").replace("Z", " UTC")
        parts.append(f'<article id="change-{entry["id"]}"><div class="note" id="note-{index}">'
                     f'<a class="journal-link" href="#note-{index}">#{index}</a>'
                     f'<b>{author}</b>')
        if entry["private_notes"]:
            parts.append(' <span class="private">Private</span>')
        parts.append(f'<time datetime="{stamp}">{date}</time>')
        if entry["details"]:
            parts.append(_changes(entry["details"], fields, statuses))
        if (entry["notes"] or "").strip():
            parts.append(f'<p class="prose">{links.references(escape(entry["notes"]))}</p>')
        parts.append("</div></article>")
    return "".join(parts) + "</section>"


def _summary(db, caller, issue, language):
    texts = [issue["description"] or "", *(entry["notes"] or "" for entry in issue["journals"])]
    links = Expansions(None, issues=resolve_issues(db, caller, texts, language, formatting=None))
    reference = f'{issue["tracker"]["name"]} #{issue["id"]}'
    subject = escape(issue["subject"])
    badge = " · Private" if issue["is_private"] else ""
    ratio = issue["done_ratio"]
    if type(ratio) is not int or not 0 <= ratio <= 100:
        raise ValueError("Invalid issue progress")
    parts = [
        _start(f'{reference} · {issue["subject"]}', STYLE),
        f'<header><p>{escape(issue["project"]["name"])} · {escape(reference)}{badge}</p><h1>{subject}</h1>',
        f'<progress aria-label="Progress" max="100" value="{ratio}"></progress>{ratio}% complete</header><dl>',
    ]
    for label, value in _fields(issue):
        parts.append(f"<div><dt>{escape(label)}</dt><dd>{escape(value)}</dd></div>")
    parts.append("</dl>")
    if issue["description"]:
        parts.append(f'<section><h2>Description</h2><p class="prose">{links.references(escape(issue["description"]))}</p></section>')
    if issue.get("children"):
        parts.append("<section><h2>Subtasks</h2><ul>")
        for child in issue["children"]:
            parts.append(f'<li><a href="/issues/{child["id"]}">#{child["id"]} {escape(child["subject"])}</a></li>')
        parts.append("</ul></section>")
    if issue.get("attachments"):
        parts.append("<section><h2>Files</h2><ul>")
        for file in issue["attachments"]:
            parts.append(f'<li><a href="{escape(file["content_url"])}">{escape(file["filename"])}</a></li>')
        parts.append("</ul></section>")
    parts.append(_history(db, issue, links))
    parts.append("</main></body></html>")
    content = "".join(parts).encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive issue output")
    policy = CSP + b" allow-downloads" if issue.get("attachments") else CSP
    return WikiDocument(content, "html", None, policy)


def read_issue_view(path, route, query, nometa, origin, thumbnails, language, *, credential, downloads):
    if query:
        raise InvalidProjectQuery
    includes = b"include=children,journals" + (b",attachments" if downloads else b"")
    return read_issues(path, route, includes, nometa, origin, thumbnails, language,
                       credential=credential, render_detail=_summary)
