# SPDX-License-Identifier: GPL-2.0-or-later
"""Script-free Git annotation, comparison and statistics views."""

import json
import re
from html import escape
from itertools import zip_longest
from urllib.parse import quote

import python_core_file_preview as files
from python_core_wiki_render import MAX_OUTPUT

HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
STYLE = """
.compare,.actions{display:flex;align-items:end;flex-wrap:wrap;gap:.75rem;padding:1rem;background:#edf4fc}
.compare label{font-weight:600;display:grid;gap:.25rem;flex:1;min-width:min(100%,15rem)}
.compare select,.compare button,.actions a{padding:.5rem;border-radius:.4rem;box-sizing:border-box;font:inherit}
.compare select{background:white;border:1px solid #93a9c0;width:100%;min-width:0;color:#19324b}
.compare button,.actions a[aria-current]{background:#115b54;border:none;color:white;cursor:pointer}
.actions{align-items:center;gap:.3rem}.actions strong{margin-right:auto}
.scroller{overflow:auto;max-height:75vh}table{border-collapse:collapse;text-align:left;width:100%}
th,td{padding:.2rem .65rem;vertical-align:top}.scroller thead th{white-space:nowrap}
thead th{position:sticky;top:0;background:#e8f0fa;z-index:1}
pre{white-space:pre}td code{display:block;tab-size:4;white-space:pre;font-size:.9rem;background:transparent}
.origin code{display:inline}
td.num{font:normal .8rem/1.75 monospace;text-align:right;color:#435d72;user-select:none}
td.num,td.origin{width:1%;white-space:nowrap;background:#f5f8fc;border-right:1px solid #dbe4ec}
.origin{font-size:.85rem}.origin a,.origin span{margin-right:.55rem}
tr:target td{background:#fff3b8}tr.group td{border-top:1px solid #c8d7e6}
.split{table-layout:fixed}.split col.gutter{width:3.75rem}
.split td.code code{white-space:pre-wrap;overflow-wrap:anywhere}
.split .meta{background:#edf3fb;white-space:pre-wrap;overflow-wrap:anywhere}
.split .meta code{white-space:pre-wrap}.charts{padding:1rem;display:grid;gap:1.25rem;
grid-template-columns:repeat(auto-fit,minmax(min(100%,27rem),1fr))}
.charts h2{font-size:1.15rem;margin:.2rem 0 .8rem}
.charts td,.charts th{padding:.35rem;font-size:.85rem}.charts tbody th{font-weight:500}
.charts td{font-variant-numeric:tabular-nums;text-align:right;width:30%}
.charts td span{display:block;padding:.1rem .3rem;border-radius:.25rem;
background:linear-gradient(to right,#c6e9df var(--value),#f0f5f8 var(--value))}
.charts td:last-child span{background:linear-gradient(to right,#cfe2ff var(--value),#f0f5f8 var(--value))}
@media(max-width:42rem){.scroller td,.scroller th{padding:.22rem .35rem}.split col.gutter{width:2.8rem}
.origin span{display:block;max-width:9rem;overflow-wrap:anywhere;white-space:normal}
.actions strong{width:100%}.actions a{font-size:.87rem}.charts{padding:.6rem}}
"""


def author_label(value):
    name = (value or "").partition("<")[0].strip()
    return name if name and "@" not in name else "Unknown"


def _previous_link(previous, base, valid_path):
    if not previous:
        return ""
    sha, raw = previous
    try:
        path = raw.decode("utf-8")
        if path.startswith('"'):
            path = json.loads(path)
        if not valid_path(path):
            return ""
    except (UnicodeError, ValueError):
        return ""
    return f'<a href="{base}/revisions/{sha}/annotate/{quote(path)}">Previous</a>'


def annotations(lines, base, history, valid_path):
    if not lines:
        return '<div class="row">No annotation available for empty, binary or oversized files.</div>'
    parts = ['<div class="scroller" tabindex="0"><table><thead><tr><th>Line</th>'
             '<th>Last change</th><th>Source</th></tr></thead><tbody>']
    last = None
    remaining = MAX_OUTPUT
    for number, (sha, author, previous, source) in enumerate(lines, 1):
        origin = style = ""
        if (sha, previous) != last:
            style = ' class="group"'
            short = f"<code>{sha[:12]}</code>"
            link = f'<a href="{base}/revisions/{sha}">{short}</a>' if history else short
            origin = f'{link} <span>{escape(author_label(author))}</span>' + _previous_link(previous, base, valid_path)
            last = (sha, previous)
        row = (f'<tr id="L{number}"{style}><td class="num"><a href="#L{number}">{number}</a></td>'
               f'<td class="origin">{origin}</td><td><code>{escape(source, quote=False)}</code></td></tr>')
        remaining -= len(row.encode())
        if remaining < 0:
            raise ValueError("Annotation too large")
        parts.append(row)
    return "".join(parts) + "</tbody></table></div>"


def comparison(base, path, ids, messages):
    if len(ids) < 2:
        return ""
    target = base + "/diff" + ("/" + quote(path) if path else "")
    parts = [f'<form class="compare" method="get" action="{target}">']
    for field, title, default in (("rev_to", "Base revision", 1), ("rev", "Target revision", 0)):
        parts.append(f'<label>{title}<select name="{field}">')
        for i, sha in enumerate(ids):
            subject = escape(messages[sha][1].partition("\n")[0][:80])
            selected = " selected" if i == default else ""
            parts.append(f'<option value="{sha}"{selected}>{sha[:12]} · {subject}</option>')
        parts.append("</select></label>")
    return "".join(parts) + '<button type="submit">Compare</button></form>'


def diff_actions(revision, request):
    target = revision + "/diff" + ("/" + quote(request.path) if request.path else "")
    base = request.rev_to[:12] if request.rev_to else "First parent"
    query = f"?rev_to={request.rev_to}&amp;" if request.rev_to else "?"
    parts = [f'<div class="actions"><strong>{base} → {revision.split("/")[-1][:12]}</strong>']
    for kind, text in (("inline", "Unified"), ("sbs", "Side by side")):
        current = ' aria-current="page"' if kind == request.mode else ""
        parts.append(f'<a href="{target}{query}type={kind}"{current}>{text}</a>')
    return "".join(parts) + f'<a href="{target}{query}format=diff">Save patch</a></div>'


def _side(item, style=""):
    if item is None:
        return '<td class="num"></td><td></td>'
    number, text = item
    return f'<td class="num">{number}</td><td class="code {style}"><code>{text}</code></td>'


def _split(lines):
    """Pair removed and added runs without interpreting code as patch headers."""
    parts = ['<div class="scroller" tabindex="0"><table class="split">'
             '<colgroup><col class="gutter"><col><col class="gutter"><col></colgroup><thead><tr>'
             '<th colspan="2">Before</th><th colspan="2">After</th></tr></thead><tbody>']
    old, new = [], []
    left = right = 0
    in_hunk = False

    def flush():
        for a, b in zip_longest(old, new):
            parts.append("<tr>" + _side(a, "del") + _side(b, "add") + "</tr>")
        old.clear()
        new.clear()

    for line in lines:
        if in_hunk and line.startswith("-"):
            old.append((left, line[1:]))
            left += 1
        elif in_hunk and line.startswith("+"):
            new.append((right, line[1:]))
            right += 1
        elif in_hunk and line.startswith("\\ ") and (old or new):
            # Git inserts this marker between the last removal and its replacement.
            side = new or old
            number, text = side[-1]
            side[-1] = (number, text + f"\n<small>{line}</small>")
        elif in_hunk and line.startswith(" "):
            flush()
            parts.append("<tr>" + _side((left, line[1:])) + _side((right, line[1:])) + "</tr>")
            left += 1
            right += 1
        else:
            flush()
            if hunk := HUNK.match(line):
                left, right = map(int, hunk.groups())
                in_hunk = True
            elif line.startswith("diff --git "):
                in_hunk = False
            parts.append(f'<tr><td class="meta" colspan="4"><code>{line}</code></td></tr>')
    flush()
    return "".join(parts) + "</tbody></table></div>"


def preview(data, policy, mode=None):
    if not data:
        return '<div class="row">No changes</div>' if mode else '<div class="row">Empty file</div>'
    size = files.MAX_BYTES if mode else policy.size
    count = data.count(b"\n") + (not data.endswith(b"\n"))
    if b"\0" in data or len(data) > size or (not mode and count > files.MAX_LINES):
        return '<div class="row">Preview unavailable for binary or large content.</div>'
    notice = ""
    if not mode:
        text = escape(files.decode(data, policy.codecs), quote=False)
    else:
        if count > policy.lines:
            notice = f'<p role="status">Diff truncated to {policy.lines:,} lines.</p>'
        raw = data.removesuffix(b"\n").split(b"\n", policy.lines)[:policy.lines]
        lines = [escape(files.decode(line, policy.codecs), quote=False) for line in raw]
        if mode == "sbs":
            return notice + _split(lines)
        styles = {"+": "add", "-": "del"}
        spans = []
        for line in lines:
            style = "hunk" if line.startswith("@@") else styles.get(line[:1], "")
            spans.append(f'<span class="{style}">{line or " "}</span>')
        text = "".join(spans)
    return notice + f'<pre tabindex="0"><code>{text}</code></pre>'
