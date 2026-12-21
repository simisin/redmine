# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated, read-only destination for issue links."""

import re
from html import escape

from python_core_downloads import CSP
from python_core_issues import read_issues
from python_core_projects import InvalidProjectQuery
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start

ISSUE_VIEW_PATH = re.compile(r"/issues/(?P<id>[0-9]{1,19})(?:\.(?P<format>html))?")
STYLE = """
header{border-bottom:1px solid #cedbe7;padding-bottom:1rem}
header p{margin:.35rem 0;color:#425b70;font-weight:600}h1{margin:.5rem 0 1rem}
dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(12rem,100%),1fr));gap:1rem;
padding:1rem 1.25rem;background:#f1f6fa;border-radius:.6rem}
dt{font-size:.875rem;color:#425b70}dd{margin:0;font-weight:600}
progress{vertical-align:middle;max-width:55%;margin-right:.6rem;accent-color:#12675c}
.prose{white-space:pre-wrap}section{margin-top:2rem}article{margin:1rem 0;padding-top:1rem}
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


def _summary(issue):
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
        parts.append(f'<section><h2>Description</h2><p class="prose">{escape(issue["description"])}</p></section>')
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
    notes = [entry for entry in issue["journals"] if (entry["notes"] or "").strip()]
    if notes:
        parts.append("<section><h2>Notes</h2>")
        for entry in notes:
            author = escape(entry.get("user", {}).get("name", "Anonymous"))
            label = " · Private" if entry["private_notes"] else ""
            parts.append(f'<article><b>{author}</b> · <time>{escape(entry["created_on"])}</time>{label}'
                         f'<p class="prose">{escape(entry["notes"])}</p></article>')
        parts.append("</section>")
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
