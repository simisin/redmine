# SPDX-License-Identifier: GPL-2.0-or-later
"""Render bounded Git host discovery history for repository managers."""

from html import escape

from python_core_issue_bulk_form import STYLE, page
from python_core_wiki_render import _start

PROVIDERS = {"github": "GitHub", "gitlab": "GitLab", "azure_devops": "Azure DevOps", "bitbucket": "Bitbucket Cloud"}
RESULTS = {"same": "Matched", "different": "State differed", "indeterminate": "Inconclusive",
           "missing_from_journal": "No event", "pending": "Not compared"}

HISTORY_STYLE = STYLE + """
.history{list-style:none;padding:0;margin:1.3rem 0}
.history li{padding:1rem 0;border-top:1px solid #dbe4ec}
.history li:last-child{border-bottom:1px solid #dbe4ec}
.history h2{font-size:1.08rem;margin:0}.history p{margin:.35rem 0 0}
.run-line,.metrics{display:flex;align-items:baseline;gap:.4rem 1rem;flex-wrap:wrap}
.run-line{justify-content:space-between}.run-line time{font-size:.9rem}.history time{display:inline-block}
.metrics{margin:1.2rem 0}.metrics div{flex:1 1 7rem;padding:.8rem;background:#f0f5fa;border-radius:.5rem}
.metrics dt{font-size:.9rem;color:#395268}.metrics dd{font-size:1.45rem;font-weight:700;margin:0}
.outcome{display:inline-block;background:#eef2f6;color:#3c5164;padding:.15rem .65rem;border-radius:1rem;
font-weight:600;font-size:.9rem}.same{background:#e0f4ed;color:#10543e}
.different,.missing_from_journal{background:#fff0d8;color:#803808}
.filters{align-items:center;gap:.35rem .65rem}.filters a{padding:.35rem .6rem;border-radius:.4rem}
.filters a[aria-current]{background:#164977;color:#fff;text-decoration:none;font-weight:600}
.filters a:focus-visible,.history a:focus-visible{outline:3px solid #155e9c;outline-offset:3px}
"""


def _time(value):
    return f'<time datetime="{value}">{value[:10]} · {value[11:19]} UTC</time>'


def _scope(run):
    pages = "First two pages" if run["pages"] == 2 else "First page"
    return (f'{run["state"].capitalize()} filter · {pages} · {run["listed"]} listed · '
            f'{run["count"]} selected')


def _filtered(base, state):
    return f"{base}/{state}" if state else base


def _list(parts, base, data):
    parts.append('<nav class="filters" aria-label="Discovery filter"><strong>Requested state</strong>')
    for state in (None, "open", "closed", "merged"):
        current = ' aria-current="page"' if state == data["state"] else ""
        label = state.capitalize() if state else "All"
        parts.append(f'<a href="{_filtered(base, state)}"{current}>{label}</a>')
    parts.append("</nav>")
    if not data["runs"]:
        parts.append("<p>No discovery runs match this filter.</p>" if data["state"] else
                     "<p>No discovery runs recorded.</p>")
        return
    parts.append('<ol class="history">')
    for run in data["runs"]:
        parts.append(f'<li><div class="run-line"><h2><a href="{base}/{run["id"]}">Run #{run["id"]}</a></h2>'
                     f'{_time(run["checked"])}</div><p>{_scope(run)}</p></li>')
    parts.append("</ol>")
    if data["older"]:
        path = _filtered(base, data["state"])
        parts.append(f'<a href="{path}/before/{data["older"]}">Older runs</a>')


def _detail(parts, data):
    run, items = data["run"], data["items"]
    checked = [item["result"] for item in items if item["result"]]
    matched = sum(result["comparison"] == "same" for result in checked)
    parts.append(f'<p>{_time(run["checked"])}<br>{_scope(run)}</p>')
    if not items:
        parts.append("<p>No requests matched the filter on the checked page.</p>")
        return
    parts.append('<dl class="metrics">')
    for label, count in (("Selected", len(items)), ("Matched", matched), ("Review", len(checked) - matched),
                         ("Not compared", len(items) - len(checked))):
        parts.append(f"<div><dt>{label}</dt><dd>{count}</dd></div>")
    parts.append('</dl><p>Event presence was recorded during discovery. State comparisons were saved separately.</p>'
                 '<ol class="history">')
    for item in items:
        result = item["result"]
        outcome = result["comparison"] if result else "pending"
        presence = "Event recorded at discovery" if item["present"] else "No event at discovery"
        parts.append(f'<li><div class="run-line"><h2>Request #{item["number"]}</h2>'
                     f'<span class="outcome {outcome}">{RESULTS[outcome]}</span></div>')
        if result:
            parts.append(f'<p>Provider <strong>{result["provider"]}</strong> · '
                         f'Journal <strong>{result["journal"]}</strong></p>'
                         f'<p><small>{presence} · Fetched {_time(result["fetched"])}</small></p>')
        else:
            parts.append(f'<p><small>{presence}</small></p>')
    parts.append("</ol>")


def render(project, cid, data, *, older=False):
    events = f"/projects/{project}/git_host_connections/{cid}/change_requests"
    base = events + "/discovery_runs"
    title = f'Discovery run #{data["run"]["id"]}' if "run" in data else "Discovery history"
    parts = [_start(title, HISTORY_STYLE),
             f'<nav aria-label="Project navigation"><a href="/projects/{project}">{escape(project)}</a>'
             f'<a href="{events}">Change requests</a>']
    if "run" in data or older:
        parts.append(f'<a href="{_filtered(base, data.get("state"))}">Latest runs</a>')
    parts.append(f'</nav><h1>{title}</h1><strong>{PROVIDERS[data["provider"]]} · Connection #{cid}</strong>'
                 '<p>Historical results cover only the pages checked. Provider and journal states may have changed.</p>')
    if "run" in data:
        _detail(parts, data)
    else:
        _list(parts, base, data)
    return page(parts)
