# SPDX-License-Identifier: GPL-2.0-or-later
"""Wiki navigation and isolated, offline HTML/PDF rendering."""

from __future__ import annotations

import base64
import io
import json
import re
import secrets
import sys
import unicodedata
from collections import Counter, defaultdict
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote_plus

if __name__ == "__main__":
    # Isolated mode excludes the script directory. Import only from this installed tool directory.
    sys.path.append(str(Path(__file__).resolve().parent))

from python_core_wiki_tables import sortable_tables
from python_core_thumbnail import MAX_PIXELS, RASTERS, restrict_image_math, thumbnail_png, thumbnail_size
from python_core_wiki_names import (
    ISSUE_REFERENCE, MAX_INCLUDE_DEPTH, SEGMENT_SAFE, WIKI_LINK, WIKI_MACRO, child_options, collapse_labels,
    include_target, issue_options, link_name, thumbnail_options, title_key,
)

MAX_OUTPUT = 8 * 1024 * 1024
STYLE = """
@page {size:A4;margin:18mm;@bottom-center{content:counter(page) " / " counter(pages);font-size:9pt}}
body{margin:2rem auto;padding:0 1rem;max-width:64rem;color:#172d42;font:1rem/1.6 system-ui;overflow-wrap:anywhere}
nav{display:flex;flex-wrap:wrap;gap:1rem;padding:.75rem 0;border-block:1px solid #dbe4ec}
a{color:#155e9c;text-underline-offset:.2em}.wiki-page.new{color:#9f361f;text-decoration-style:dashed}
.issue.closed{text-decoration:line-through}.issue.overdue{color:#9f361f}.issue.assigned-to-me{font-weight:700}
.thumbnail{display:inline-block;max-width:100%;vertical-align:middle;border:1px solid #c5d5e3;border-radius:.4rem}
.thumbnail img{display:block;border-radius:.4rem}.thumbnail:focus-visible{outline:3px solid #155e9c;outline-offset:2px}
.section-edit{float:right;font-size:.875rem;margin-left:1rem}img{max-width:100%;height:auto}
h1,h2,h3{line-height:1.25;break-after:avoid}
.wiki-collapse{border:1px solid #c5d5e3;border-radius:.55rem;margin:1rem 0;clear:both}
.wiki-collapse>summary{padding:.65rem 1rem;cursor:pointer;color:#155e9c;background:#f1f6fa;border-radius:.5rem;font-weight:600}
.wiki-collapse>summary:hover{background:#e6eff7}
.wiki-collapse>summary:focus-visible{outline:3px solid #155e9c;outline-offset:2px}
.wiki-collapse[open]>summary>.show-label,.wiki-collapse:not([open])>summary>.hide-label{display:none}
.wiki-collapse>strong{display:block;padding:.5rem 1rem;background:#f1f6fa;break-after:avoid}
.collapsed-text{padding:.1rem 1rem;display:flow-root}
.recent-pages{padding-left:1.25rem}.recent-pages small{margin-left:.3em}
li{padding:.2rem 0}ul.pages-hierarchy{border-left:2px solid #dbe4ec;list-style:none;padding-left:1.2rem}
time,small{color:#536a7a}pre,code{background:#f2f5f8;white-space:pre-wrap}pre{padding:1rem}
table{border-collapse:collapse}td,th{padding:.4rem;border:1px solid #cddae6}
article{display:flow-root;margin:2rem 0;border-top:1px solid #cedbe7}
.wiki-anchor{padding:0 .35em;color:#55718b;text-decoration:none;font-weight:400}
.wiki-anchor::before{content:"¶"}.wiki-anchor:is(:hover,:focus-visible){color:#155e9c;text-decoration:underline}
:target{scroll-margin-top:1rem;background:#fff4cd}
.toc{list-style:none;padding:.85rem 1.15rem;background:#f1f6fa;border-radius:.6rem;overflow-wrap:anywhere}
.toc ul{list-style:none;margin-left:.25rem;border-left:2px solid #d2e0ed;padding-left:.85rem}
.toc li{padding:.12rem 0}.toc a{text-decoration:none}.toc a:is(:hover,:focus-visible){text-decoration:underline}
@media screen and (min-width:46rem){
.toc.left,.toc.right{box-sizing:border-box;width:35%;max-width:22rem}
.toc.left{float:left;margin:0 1.5rem 1rem 0}.toc.right{float:right;margin:0 0 1rem 1.5rem}}
@media print{.wiki-anchor{display:none}}
.flash.error{padding:.8rem 1rem;background:#fff2ec;border-left:3px solid #a54122;color:#842e17}
.attachments{margin-top:2rem;padding:1rem;background:#f3f7fb;border-radius:.6rem}
.attachments h2{margin:0;font-size:1.1rem}.attachments ul{padding:0;list-style:none;margin:0}
.attachments li{display:flex;flex-wrap:wrap;gap:.25rem 1rem;padding:.65rem 0;border-bottom:1px solid #dbe4ec}
.attachments li:last-child{border:0}.attachments li span{flex-basis:100%}
.attachments li small{margin-left:auto}
@media print{body{margin:0;padding:0;font-size:10pt;font-family:"DejaVu Sans","Noto Sans CJK JP",sans-serif}article+article{break-before:page}article{margin:0}}
"""
EMPHASIS = frozenset("em strong b i del s ins sub sup".split())
BLOCKS = frozenset(
    "p blockquote pre code kbd em strong b i del s ins sub sup ul ol li table thead tbody tr th td "
    "h1 h2 h3 h4 h5 h6 a dl dt dd".split()
)


def _pretty(title):
    return escape(title.replace("_", " "))


def _path(title):
    return quote(title, safe=SEGMENT_SAFE)


def theme_style(theme):
    return {
        "alternate": "body{background:#f5f9fb;color:#173950}a{color:#005c72}h1,h2{color:#125566}",
        "classic": "body{font-family:Verdana,sans-serif}a{color:#164e87}h1{border-bottom:3px solid #507aaa}",
    }.get(theme, "")


def _start(title, extra_style="", *, head="", language="en"):
    return (f'<!doctype html><html lang="{escape(language)}"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{escape(title)}</title>{head}<style>{STYLE}{extra_style}</style></head><body><main>')


def _nav(base, export, page=None, edits=False, version=None, create=False, edit=False, actions=None):
    links = [(base + "index", "By title"), (base + "date_index", "By date")]
    if edit:
        url = base + _path(page) + "/edit"
        links.append((url + "?version=" + version, "Restore this version") if version else (url, "Edit"))
    if create:
        links.append((base + "new" + ("?parent=" + quote(page, safe="") if page else ""), "New page"))
    if page and edits:
        links.append((base + _path(page) + "/history", "History"))
    if actions:
        links.extend((base + _path(page) + "/" + action, label) for action, label in actions.items())
    if export:
        stem = base + _path(page) if page else base + "export"
        if version:
            stem += "/" + str(int(version))
        for fmt in ("html", "pdf", "txt" if page else "zip"):
            links.append((stem + "." + fmt, fmt.upper()))
    return '<nav aria-label="Wiki">' + "".join(f'<a href="{escape(url)}">{label}</a>' for url, label in links) + "</nav>"


def _list_href(base, title, suffix):
    return escape(base + _path(title) + suffix if base is not None else "#" + title)


def _hierarchy(pages, base, *, root=None, suffix=""):
    children = defaultdict(list)
    for page in pages:
        children[page.get("parent", {}).get("title")].append(page)
    order = []
    seen = set()

    def branch(parent):
        if parent not in children:
            return ""
        parts = ['<ul class="pages-hierarchy">']
        for page in children[parent]:
            title = page["title"]
            if title in seen:
                raise ValueError("Ambiguous Wiki hierarchy")
            seen.add(title)
            order.append(page)
            href = _list_href(base, title, suffix)
            parts.append(f'<li><a href="{href}">{_pretty(title)}</a>{branch(title)}</li>')
        return "".join(parts) + "</ul>"

    tree = branch(root)
    if len(order) != len(pages):
        raise ValueError("Incomplete Wiki hierarchy")
    return tree, order


def index_html(pages, project, base, index, export, create=False):
    parts = [_start(project), f'<h1>{escape(project)} · Wiki</h1>', _nav(base, export and pages, create=create)]
    if not pages:
        parts.append("<p>No pages yet.</p>")
    elif index == "date_index":
        dates = defaultdict(list)
        for page in pages:
            dates[page["updated_on"][:10]].append(page["title"])
        for day in sorted(dates, reverse=True):
            parts.append(f'<h2><time datetime="{day}">{day}</time></h2><ul>')
            for title in dates[day]:
                parts.append(f'<li><a href="{escape(base + _path(title))}">{_pretty(title)}</a></li>')
            parts.append("</ul>")
    else:
        parts.append(_hierarchy(pages, base)[0])
    return ("".join(parts) + "</main></body></html>").encode()


def _anchor(text):
    # Ruby's Word property includes combining marks and connector punctuation.
    clean = "".join(char for char in text if char in " \t\r\n\f\v-"
                    or unicodedata.category(char) in {"Lu", "Ll", "Lt", "Lm", "Lo", "Mn", "Mc", "Me", "Nd", "Nl", "Pc"})
    return re.sub(r"\s+(?:-+\s*)?", "-", clean, flags=re.ASCII)


DENSITY = re.compile(r"@([1-9]x)\.(?:bmp|gif|jpg|jpe|jpeg|png)$", re.I)


def _embedded_image(data):
    """Accept only raster formats identified by the isolated image decoder."""
    from PIL import Image

    try:
        raw = base64.b64decode(data, validate=True)
        with Image.open(io.BytesIO(raw), formats=RASTERS) as image:
            if image.width * image.height > MAX_PIXELS:
                return None
            media = Image.MIME[image.format]
            image.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None
    return f"data:{media};base64,{data}"


TOC = re.compile(r"<p>\{\{(&lt;|&gt;)?toc\}\}</p>", re.I)
PREVIEW_IDS = ("wiki_form", "content_text", "show_preview", "size", "preview", "files", "message")


def _replace_toc(markup, headings):
    """Expand standalone paragraphs after collecting this page's rendered headings."""
    if not TOC.search(markup):
        return markup
    if not headings:
        return TOC.sub("", markup)
    root = current = min(level for level, _, _ in headings)
    items = ["<li><strong>Table of contents</strong></li><li>"]
    for index, (level, target, label) in enumerate(headings):
        if level > current:
            items.append("<ul><li>" * (level - current))
        elif index:
            items.append("</li></ul>" * (current - level) + "</li><li>")
        items.append(f'<a href="#{target}">{label}</a>')
        current = level
    items.append("</li></ul>" * (current - root + 1))
    body = "".join(items)
    # Charge each copy before substitution so repeated macros cannot multiply a large outline unchecked.
    size = len(body.encode())
    remaining = MAX_OUTPUT - len(markup.encode())

    def table(match):
        nonlocal remaining
        alignment = {"&lt;": " left", "&gt;": " right"}.get((match[1] or "").lower(), "")
        start = f'<ul class="toc{alignment}">'
        remaining -= len(start) + size - len(match[0])
        if remaining < 0:
            raise ValueError("Excessive Wiki table of contents")
        return start + body

    return TOC.sub(table, markup)


class HeadingTargets:
    """Resolve forward references after all pages have claimed their document IDs."""

    def __init__(self, reserved=(), multiple=False, reserved_pattern=None, *, prefix=""):
        self.prefix = prefix
        self.reserved_pattern = reserved_pattern
        self.used = set(reserved)
        self.multiple = multiple
        self.names = {}
        self.references = []
        self.counts = Counter()

    def _base(self, page, anchor):
        return self.prefix + (page + "_" if self.multiple else "") + anchor

    def allocate(self, page, anchor):
        base = self._base(page, anchor or "heading")
        name = base
        while name in self.used or (self.reserved_pattern and self.reserved_pattern.fullmatch(name)):
            self.counts[base] += 1
            name = f"{base}-{self.counts[base] + 1}"
        self.used.add(name)
        self.names.setdefault((page, anchor), name)
        return escape(name)

    def reference(self, page, anchor):
        self.references.append((page, anchor))
        return f'data-wiki-section="{len(self.references) - 1}"'

    def resolve(self, output):
        if not self.references:
            return output

        def href(match):
            key = self.references[int(match[1])]
            target = self.names.get(key, self._base(*key))
            return f'href="#{escape(target)}"'.encode()

        return re.sub(rb'data-wiki-section="([0-9]+)"', href, output)


ATTACHMENT_REFERENCE = re.compile(
    r'(?:^|(?<=[\s(,\[>\-]))(!)?attachment:'
    r'(?:&quot;((?:(?!&quot;)[^<>\r\n]){1,1024})&quot;|([^\s<>]{1,1024}?))'
    r'(?=$|[,\s\]<]|[^\w\s](?:$|[^A-Za-z0-9_/]))'
)


class Expansions:
    """Share expansion limits across the entire document, including repeated sibling calls."""

    def __init__(self, pages, *, pdf=False, issues=None, attachments=None):
        self.attachments = attachments
        self.issues = {int(iid): issue for iid, issue in (issues or {}).items()}
        self.issue_bytes = 0
        self.pdf = pdf
        self.blocks = 256
        self.thumbnails = {}
        self.thumbnail_bytes = 0
        self.pages = {int(pid): page for pid, page in (pages or {}).items()}
        self.calls = 256
        self.source = 1024 * 1024
        self.output = MAX_OUTPUT

    def issue_link(self, markup):
        self.issue_bytes += len(markup.encode())
        if self.issue_bytes > MAX_OUTPUT:
            raise ValueError("Excessive issue link output")
        return markup

    def references(self, prose, origin=None):
        """Link already escaped prose, keeping the original spelling when the issue is unavailable."""
        def replace(match):
            raw, note = match["id"], match["note"]
            if match["escaped"]:
                return match[0][1:]
            if raw == "note" and note:
                return self.issue_link(f'<a href="#note-{note}">#note-{note}</a>')
            if raw == "note" or raw.startswith("0") or len(raw) > 19:
                return match[0]
            item = self.issues.get(int(raw))
            if not item:
                return match[0]
            target = escape(origin or "") + "/issues/" + raw
            if note:
                target += "#note-" + note
            text = "#" + raw + (match["suffix"] or "")
            subject = item["subject"]
            if match["separator"] == "##":
                text = f'{item["tracker"]} {text}: {subject}'
                title = f'{item["status_label"]}: {item["status"]}'
            else:
                if len(subject) > 100:
                    subject = subject[:97] + "..."
                title = f'{item["tracker"]}: {subject} ({item["status"]})'
            return self.issue_link(f'<a class="{escape(item["classes"])}" href="{target}" '
                                   f'title="{escape(title)}">{escape(text)}</a>')

        return ISSUE_REFERENCE.sub(replace, prose) if "#" in prose else prose

    def consume(self, text):
        self.calls -= 1
        self.source -= len(text.encode())
        if self.calls < 0 or self.source < 0:
            raise ValueError("Excessive Wiki inclusions")


class WikiMarkup(HTMLParser):
    """Keep document structure and text, without formatter-supplied styles or embedded resources."""

    def __init__(self, page, links, *, targets=None, origin=None, parent=None, images=None, local_files=False,
                 recent=None, expansions=None, stack=()):
        super().__init__()
        self.page, self.links = page, links
        self.expansions = expansions or Expansions(None)
        self.stack = stack
        self.nested_bytes = 0
        self.targets = targets or HeadingTargets()
        self.origin, self.parent = origin, parent
        self.local_files = local_files
        self.images = images or {}
        self.image_bytes = 0
        self.prose = []
        self.parts = []
        self.literal = 0
        self.tokens = None
        self.calls = []
        self.recent = recent or {}
        self.list_bytes = 0
        self.lists = {}

    def feed_source(self, text, formatting, *, draft=False):
        # Protect macro arguments from emphasis, links and typographic substitutions.
        self.formatting = formatting
        if self.stack:
            self.current = tuple(self.expansions.pages[self.stack[-1]]["current"])
        else:
            self.current = None if draft else ("", self.page)
        if WIKI_MACRO.search(text):
            prefix = "rmmacro" + secrets.token_hex(12)
            self.tokens = re.compile(r"(<p>)?" + prefix + r"([0-9]+)z(?(1)</p>)")

            def reserve(match):
                self.calls.append(match)
                return f"{prefix}{len(self.calls) - 1}z"

            text = WIKI_MACRO.sub(reserve, text)
        self.feed(_format(text, formatting))

    def _literal(self, text):
        if self.tokens and text:
            return self.tokens.sub(lambda match: self.calls[int(match[2])][0], text)
        return text

    def _include(self, call, error):
        project, title = include_target(call)
        pid = self.links.get(project, {}).get(title, {}).get("include")
        if pid in self.stack:
            return error("Circular inclusion detected")
        if pid is not None and len(self.stack) >= MAX_INCLUDE_DEPTH:
            raise ValueError("Excessive Wiki inclusion depth")
        page = self.expansions.pages.get(pid)
        if page is None:
            return error("Page not found")
        self.expansions.consume(page["text"])
        return self._nested(page["text"], page.get("images"), (*self.stack, pid))

    def _collapse(self, call):
        self.expansions.blocks -= 1
        if self.expansions.blocks < 0:
            raise ValueError("Too many collapsed Wiki blocks")
        show, hide = collapse_labels(call)
        text = (call["block"] or "").strip()
        body = self._nested(text, self.images, self.stack) if text else ""
        body = f'<div class="collapsed-text">{body}</div>'
        if self.expansions.pdf:
            label = f'<strong>{escape(show)}</strong>' if call["args"] else ""
            return f'<div class="wiki-collapse">{label}{body}</div>'
        name = ""
        if not show.strip() or not hide.strip():
            name = f' aria-label="{escape(show.strip() or hide.strip() or "Details")}"'
        return (f'<details class="wiki-collapse"><summary{name}><span class="show-label">{escape(show)}</span>'
                f'<span class="hide-label">{escape(hide)}</span></summary>{body}</details>')

    def _nested(self, text, images, stack):
        child = WikiMarkup(self.page, self.links, targets=self.targets, origin=self.origin, parent=self.parent,
                           local_files=self.local_files, images=images, recent=self.recent,
                           expansions=self.expansions, stack=stack)
        child.feed_source(text, self.formatting, draft=self.current is None)
        fragment = child._fragment()
        size = len(fragment.encode())
        self.nested_bytes += size
        self.expansions.output -= size - child.nested_bytes
        if self.expansions.output < 0:
            raise ValueError("Excessive Wiki macro output")
        return fragment

    def _issue(self, call):
        raw, iid, options = issue_options(call)
        item = self.expansions.issues.get(iid)
        if not item:
            return "#" + escape(raw)
        project = escape(item["project"]) + " - " if options.get("project") == "true" else ""
        tracker = "" if options.get("tracker") == "false" else escape(item["tracker"]) + " "
        subject = item["subject"]
        title = suffix = ""
        if options.get("subject") == "false":
            short = subject[:57] + "..." if len(subject) > 60 else subject
            title = f' title="{escape(short)}"'
        else:
            suffix = ": " + escape(subject)
        href = escape(self.origin or "") + f"/issues/{iid}"
        markup = (f'{project}<a class="{escape(item["classes"])}" href="{href}"{title}>'
                  f'{tracker}#{iid}</a>{suffix}')
        return self.expansions.issue_link(markup)

    def _thumbnail(self, call, error):
        filename, size, title = thumbnail_options(call)
        if not filename.strip():
            return error("Filename required")
        if size is None:
            return error("Invalid size parameter")
        image = self.images.get(filename.casefold())
        if not image or not image.get("thumbnail"):
            return error(f"Attachment {escape(filename)} not found")
        aid = image["id"]
        name = image["filename"]
        if title is None:
            description = image["description"]
            title = f"{name} ({description})" if description.strip() else name
        if "data" in image:
            key = aid, thumbnail_size(size)
            cache = self.expansions.thumbnails
            if key not in cache:
                raw = base64.b64decode(image["data"], validate=True)
                png = thumbnail_png(raw, key[1], image["thumbnail"])
                cache[key] = "data:image/png;base64," + base64.b64encode(png).decode() if png else None
            src = cache[key]
            if not src:
                return error(f"Attachment {escape(filename)} not found")
        else:
            src = f"/attachments/thumbnail/{aid}/{size}"
        href = escape(self.origin or "") + f"/attachments/{aid}"
        markup = (f'<a class="thumbnail" href="{href}" title="{escape(title)}">'
                  f'<img src="{src}" alt="{escape(name)}" loading="lazy"></a>')
        self.expansions.thumbnail_bytes += len(markup.encode())
        if self.expansions.thumbnail_bytes > MAX_OUTPUT:
            raise ValueError("Excessive Wiki thumbnail output")
        return markup

    def _macro(self, match):
        call = self.calls[int(match[2])]
        if call["escaped"]:
            literal = escape(call[0][1:])
            return f"<p>{literal}</p>" if match[1] else literal

        name = call["name"].lower()

        def error(message):
            return (f'<div class="flash error">Error executing the <strong>{name}</strong> macro '
                    f'({message})</div>')

        if name == "collapse":
            return self._collapse(call)
        if call["block"]:
            return error("This macro does not accept a block of text")
        if name == "issue":
            markup = self._issue(call)
            return f"<p>{markup}</p>" if match[1] else markup
        if name == "thumbnail":
            markup = self._thumbnail(call, error)
            return f"<p>{markup}</p>" if match[1] and markup.startswith("<a ") else markup
        if name == "include":
            return self._include(call, error)
        if name == "recent_pages":
            raw = call["args"] or ""
            return self._cached_list((name, raw), self._recent_list, self.recent.get(raw))
        target, parent, depth = child_options(call, self.current)
        if target is None:
            return error("With no argument, this macro can be called from wiki pages only")
        project, title = target
        item = self.links.get(project, {}).get(title)
        if not item or "children" not in item:
            return error("Page not found")
        tree = item["children"]
        if "incomplete" in tree and (not depth or depth >= tree["incomplete"]):
            raise ValueError("Incomplete Wiki child hierarchy")
        key = name, target, parent, min(depth or len(tree["pages"]), len(tree["pages"]))
        return self._cached_list(key, self._child_list, tree, item["local"], parent, depth)

    def _cached_list(self, key, render, *args):
        if key not in self.lists:
            markup = render(*args)
            self.lists[key] = markup, len(markup.encode())
        markup, size = self.lists[key]
        self.list_bytes += size
        if self.list_bytes > MAX_OUTPUT:
            raise ValueError("Excessive Wiki list output")
        return markup

    def _list_path(self, base, local):
        if local and self.targets.multiple:
            return None, ""
        if local and self.local_files:
            return "", ".html"
        return (self.origin or "") + base, ""

    def _recent_list(self, result):
        if not result:
            return ""
        if result.get("overflow"):
            raise ValueError("Too many recent Wiki pages")
        parts = ['<ul class="recent-pages">']
        for page in result["pages"]:
            title = page["title"]
            base, suffix = self._list_path(page["base"], page["local"])
            href = _list_href(base, title, suffix)
            age = f' <small>({escape(page["age"])})</small>' if result["time"] else ""
            parts.append(f'<li><a href="{href}">{_pretty(title)}</a>{age}</li>')
        return "".join(parts) + "</ul>"

    def _child_list(self, tree, local, parent, depth):
        base, suffix = self._list_path(tree["base"], local)
        pages = [p for p in tree["pages"] if (parent or p["level"]) and (not depth or p["level"] <= depth)]
        return _hierarchy(pages, base, root=None if parent else tree["root"], suffix=suffix)[0]

    def _image(self, attrs):
        src = attrs.get("src") or ""
        alt = attrs.get("alt") or ""
        title = attrs.get("title") or ""
        try:
            name = unquote_plus(src, errors="strict").casefold()
        except UnicodeError:
            return escape(alt)
        image = self.images.get(name)
        if not image or image.get("thumbnail") == "pdf" or "/" in src or ":" in src:
            return escape(alt)
        if "src" not in image:
            image["src"] = _embedded_image(image["data"])
        url = image["src"]
        if not url:
            return escape(alt)
        self.image_bytes += len(url)
        if self.image_bytes > MAX_OUTPUT:
            raise ValueError("Excessive inline images")
        description = image["description"].replace('"', "")
        if not alt.strip() and description.strip():
            title = alt = description
        result = f'<img src="{escape(url)}" alt="{escape(alt)}" loading="lazy"'
        if title:
            result += f' title="{escape(title)}"'
        density = DENSITY.search(name)
        if density and not url.startswith("data:"):
            result += f' srcset="{escape(url)} {density[1]}"'
        return result + ">"

    def handle_starttag(self, tag, attrs):
        if tag in EMPHASIS and not self.literal:
            self.prose.append(f"<{tag}>")
            return
        self._flush()
        attributes = {name: self._literal(value) for name, value in attrs}
        if tag == "img":
            self.parts.append(self._image(attributes))
            return
        if tag in ("hr", "br"):
            self.parts.append(f"<{tag}>")
        if tag not in BLOCKS:
            return
        if tag in ("code", "pre", "kbd", "a"):
            self.literal += 1
        href = attributes.get("href") or ""
        if tag == "a" and href.startswith(("https://", "http://", "mailto:", "#")):
            self.parts.append(f'<a href="{escape(href)}">')
        elif self.stack and tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            # Only host headings, including those in collapsed blocks, have editable source sections.
            self.parts.append(f"<{tag} data-included>")
        else:
            self.parts.append(f"<{tag}>")

    def handle_endtag(self, tag):
        if tag in EMPHASIS and not self.literal:
            self.prose.append(f"</{tag}>")
            return
        self._flush()
        if tag in ("code", "pre", "kbd", "a"):
            self.literal = max(0, self.literal - 1)
        if tag in BLOCKS:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if self.literal:
            self.parts.append(escape(self._literal(data)))
        else:
            self.prose.append(escape(data))

    def _references(self, text):
        # Included Wiki pages never inherit the host issue's attachment namespace.
        files = self.expansions.attachments
        if self.stack or files is None or "attachment:" not in text:
            return self.expansions.references(text, self.origin)
        parts = []
        start = 0
        for match in ATTACHMENT_REFERENCE.finditer(text):
            parts.append(self.expansions.references(text[start:match.start()], self.origin))
            file = files.get(unescape(match[2] or match[3]).casefold())
            if match[1] or not file:
                parts.append(match[0].removeprefix("!"))
            else:
                link = f'<a class="attachment" href="{escape(file["path"])}">{escape(file["name"])}</a>'
                parts.append(self.expansions.issue_link(link))
            start = match.end()
        parts.append(self.expansions.references(text[start:], self.origin))
        return "".join(parts)

    def _flush(self):
        # Only escaped text and plain emphasis tags can appear in a formatted label.
        if self.prose:
            text = "".join(self.prose)
            start = 0
            for match in WIKI_LINK.finditer(text):
                self.parts.append(self._references(text[start:match.start()]))
                self.parts.append(self._link(match))
                start = match.end()
            self.parts.append(self._references(text[start:]))
            self.prose.clear()

    def _link(self, match):
        if self.tokens and self.tokens.search(match[0]):
            return escape(self._literal(unescape(match[0])))
        if match[1] or "<" in match[2]:
            return match[0].removeprefix("!")
        reference = unescape(match[2])
        project, page, section = link_name(reference)
        anchor = _anchor(section)
        missing = False
        if reference.startswith("#") and section:
            destination = self.targets.reference(self.page, anchor)
            label = reference
        else:
            item = self.links.get(project, {}).get(page)
            if item is None:
                return match[0]
            title = item.get("title")
            label = page if page.strip() else project
            missing = item["missing"]
            if title and anchor and (self.targets.multiple or title == self.page):
                destination = self.targets.reference(title, anchor)
            elif title and self.targets.multiple:
                destination = f'href="#{escape(title)}"'
            else:
                if self.local_files and title:
                    href = _path(title) + ".html"
                else:
                    href = (self.origin or "") + item["path"]
                    if missing and item["local"] and self.parent:
                        href += "?parent=" + quote(self.parent, safe="")
                if anchor:
                    href += "#" + quote(anchor, safe="")
                destination = f'href="{escape(href)}"'
        css = "wiki-page new" if missing else "wiki-page"
        return f'<a class="{css}" {destination}>{match[3] or escape(label)}</a>'

    def _fragment(self):
        self.close()
        self._flush()
        markup = "".join(self.parts)
        return self.tokens.sub(self._macro, markup) if self.tokens else markup

    def result(self, base=None, page=None):
        markup = self._fragment()
        if page and page.get("sections"):
            markup = _section_links(markup, base, page)
        headings = []

        def heading(match):
            level = int(match[1])
            label = unescape(re.sub("<[^>]+>", "", match[2])).strip()
            target = self.targets.allocate(self.page, _anchor(label))
            item = escape(label) or target
            if level <= 4:
                headings.append((level, target, item))
            link = f'<a class="wiki-anchor" href="#{target}" aria-label="Link to {item}"></a>'
            return f'<h{level} id="{target}">{match[2]}{link}</h{level}>'

        markup = re.sub(r"<h([1-6])(?: data-included)?>(.*?)</h\1>", heading, markup, flags=re.S)
        return _replace_toc(markup, headings)


def _format(text, formatting):
    if formatting == "common_mark":
        from markdown_it import MarkdownIt
        return MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"]).render(text)
    if formatting == "textile":
        from textile import Textile
        return Textile(restricted=True, get_sizes=False).parse(text)
    if formatting in ("", "none"):
        paragraphs = re.split(r"\n{2,}", escape(text).replace("\r\n", "\n").replace("\r", "\n"))
        return "\n\n".join("<p>" + part.replace("\n", "<br>") + "</p>" for part in paragraphs if part)
    raise ValueError("Unknown Wiki formatter")


def release_fragments(releases, formatting, issues):
    """Keep each embedded Wiki in its own heading namespace and share expansion limits."""
    expansions = Expansions({}, issues=issues)
    remaining = MAX_OUTPUT
    fragments = {}
    for group in releases:
        expansions.pages = {int(pid): source for pid, source in group["includes"].items()}
        for vid, page_id in group["versions"].items():
            source = group["pages"][str(page_id)]
            targets = HeadingTargets(prefix=f"release-{vid}-")
            parser = WikiMarkup(source["current"][1], group["links"], targets=targets, images=source.get("images"),
                                recent=group["recent"], expansions=expansions)
            parser.feed_source(source["text"], formatting)
            fragment = targets.resolve(parser.result().encode())
            remaining -= len(fragment)
            if remaining < 0:
                raise ValueError("Excessive roadmap markup")
            fragments[vid] = fragment.decode()
    return json.dumps(fragments, ensure_ascii=False).encode()


def issue_fragments(blocks, formatting, links, images, attachments, includes, issues, recent, message_files=None,
                    *, pdf=False, origin=None):
    """Keep headings, attachment scope and expansion limits consistent across a single issue."""
    # Keep hidden journal numbers unavailable as heading targets without passing any hidden IDs.
    reserved = ["history", *blocks]
    if "preview" in blocks:
        reserved.extend(("issue-form", "files", "message", "log_time", "preview_description", "preview_notes",
                         "issue_project_id", "issue_tracker_id", "issue_parent_issue_id",
                         "link_copy", "copy_subtasks", "copy_attachments",
                         "issue_lock_version", "issue_subject", "issue_description", "issue_is_private",
                         "issue_status_id", "issue_priority_id", "issue_assigned_to_id", "issue_fixed_version_id",
                         "issue_category_id", "issue_start_date", "issue_due_date", "issue_done_ratio",
                         "issue_estimated_hours", "issue_notes", "issue_private_notes", "time_entry_hours",
                         "time_entry_activity_id", "time_entry_comments"))
    targets = HeadingTargets(reserved, reserved_pattern=re.compile(r"(?:(?:note|change)-|issue_custom_field_values_)[0-9]+"))
    expansions = Expansions(includes, pdf=pdf, issues=issues, attachments=attachments)
    remaining = MAX_OUTPUT
    result = {}
    for name, text in blocks.items():
        if message_files is not None:
            # Replies can reuse filenames. Only the current message owns its inline references.
            images = message_files[name]["images"]
            expansions.attachments = message_files[name]["attachments"]
        # A fragment has its own section links but can never be a Wiki page title.
        parser = WikiMarkup(("issue", name), links, targets=targets, origin=origin, images=images, recent=recent,
                            expansions=expansions)
        parser.feed_source(text, formatting, draft=True)
        fragment = targets.resolve(parser.result().encode())
        remaining -= len(fragment)
        if remaining < 0:
            raise ValueError("Excessive issue markup")
        result[name] = fragment.decode()
    return json.dumps(result, ensure_ascii=False).encode()


def preview(title, text, formatting, images, links, parent, recent=None, includes=None, issues=None):
    targets = HeadingTargets(PREVIEW_IDS)
    parser = WikiMarkup(title, links, targets=targets, parent=parent, images=images, recent=recent,
                        expansions=Expansions(includes, issues=issues))
    if text.strip():
        parser.feed_source(text, formatting, draft=parent is None)
    return targets.resolve(parser.result().encode()) or b'<p class="empty-preview">Nothing to preview</p>'


def _section_links(markup, base, page):
    headings = list(re.finditer(r'<h([1-6])>', markup))
    if [int(match[1]) for match in headings] != page["sections"]:
        return markup
    url = escape(base + _path(page["title"]) + "/edit?section=")
    parts = []
    offset = 0
    for number, match in enumerate(headings[1:], 2):
        parts.append(markup[offset:match.start()])
        parts.append(f'<a class="section-edit" href="{url}{number}" id="section-{number}" '
                     f'aria-label="Edit section {number}">Edit</a>')
        offset = match.start()
    return "".join(parts) + markup[offset:]


def _file_list(attachments):
    parts = ['<section class="attachments" aria-labelledby="files-heading">',
             f'<h2 id="files-heading">Attachments ({len(attachments)})</h2><ul>']
    for item in attachments:
        name = escape(item["filename"])
        url = escape(item["content_url"])
        parts.append(f'<li><a download href="{url}">{name}</a><small>{item["filesize"]:,} B</small>')
        if item["description"]:
            parts.append(f'<span>{escape(item["description"])}</span>')
        parts.append("</li>")
    return "".join(parts) + "</ul></section>"


def _article(page, formatting, base, targets, pdf, inline, links, origin, version, recent, expansions, table_sort):
    multiple = targets.multiple
    title = page["title"]
    parser = WikiMarkup(title, links, targets=targets, origin=None if inline else origin,
                        parent=title if inline and not version else None, local_files=not inline and not pdf,
                        images=page.get("images"), recent=recent, expansions=expansions)
    parser.feed_source(page["text"], formatting)
    parts = ['<article>']
    if inline and page.get("attachments"):
        targets.used.add("files-heading")
    if page.get("sections"):
        targets.used.update(f"section-{number}" for number in range(2, len(page["sections"]) + 1))
    markup = parser.result(base, page)
    if table_sort is not None:
        markup = sortable_tables(markup, table_sort)
    if multiple:
        parts.append(f'<a name="{escape(title)}"></a>')
    first = re.match(r'\s*<h([1-6]) [^>]+>(.*?)</h\1>', markup, flags=re.S)
    heading = unescape(re.sub("<[^>]+>", "", first[2])).strip() if first else None
    if (multiple or inline or pdf) and heading != title.replace("_", " "):
        tag = "h2" if multiple else "h1"
        parts.append(f'<{tag}>{_pretty(title)}</{tag}>')
    parts.append(markup)
    if inline and page.get("attachments"):
        parts.append(_file_list(page["attachments"]))
        parts.append(page.get("attachment_link", ""))
    if pdf and page.get("attachments"):
        parts.append("<h3>Attachments</h3><table>")
        for item in page["attachments"]:
            author = item.get("author", {}).get("name", "")
            parts.append(f'<tr><td>{escape(item["filename"])}</td><td>{item["filesize"]} B</td>'
                         f'<td>{escape((item["created_on"] or "")[:10])}</td><td>{escape(author)}</td></tr>')
        parts.append("</table>")
    return "".join(parts) + "</article>"


def render(pages, project, base, formatting, pdf, multiple, inline, export, edits, version, links, origin,
           create=False, recent=None, includes=None, issues=None, table_sort=None, theme=None):
    title = project if multiple else pages[0]["title"].replace("_", " ")
    output = bytearray(_start(title, theme_style(theme)).encode())
    if multiple:
        tree, order = _hierarchy(pages, None)
        output.extend(f'<h1>{escape(project)}</h1>'.encode())
        if pdf:
            pages = order
        else:
            output.extend(tree.encode())
    elif inline or pdf:
        output.extend(f'<small>{escape(project)} · v{pages[0]["version"]}</small>'.encode())
        if inline:
            output.extend(_nav(base, export, pages[0]["title"], edits, version, create,
                               pages[0].get("edit"), pages[0].get("actions")).encode())
    if len({title_key(page["title"]) for page in pages}) != len(pages):
        raise ValueError("Ambiguous Wiki link targets")
    targets = HeadingTargets((page["title"] for page in pages) if multiple else (), multiple)
    expansions = Expansions(includes, pdf=pdf, issues=issues)
    for page in pages:
        article = _article(page, formatting, base, targets, pdf, inline, links, origin, version, recent, expansions, table_sort)
        output.extend(article.encode())
        if len(output) > MAX_OUTPUT:
            raise ValueError("Excessive markup")
    output.extend(b"</main></body></html>")
    output = targets.resolve(output)
    if len(output) > MAX_OUTPUT:
        raise ValueError("Excessive markup")
    return offline_pdf(output.decode()) if pdf else bytes(output)


def offline_pdf(markup):
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher
    offline = URLFetcher(allowed_protocols=("data",), allow_redirects=False, fail_on_errors=True)
    return HTML(string=markup, url_fetcher=offline).write_pdf()


if __name__ == "__main__":
    import resource

    restrict_image_math()
    resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
    resource.setrlimit(resource.RLIMIT_AS, (1536 << 20, 1536 << 20))
    payload = json.load(sys.stdin)
    if "gantt" in payload:
        from python_core_gantt_export import render_chart
        result = render_chart(**payload["gantt"], pdf_renderer=offline_pdf, max_output=MAX_OUTPUT)
    elif "issue_pdf" in payload:
        from python_core_issue_print import print_layout
        fragments = json.loads(issue_fragments(**payload["markup"], pdf=True)) if payload["markup"] else {}
        result = offline_pdf(print_layout(payload["issue_pdf"], fragments, MAX_OUTPUT))
    elif "issue_table" in payload:
        from python_core_issue_export import pdf_markup
        result = offline_pdf(pdf_markup(**payload["issue_table"]))
    elif "releases" in payload:
        result = release_fragments(**payload)
    elif "blocks" in payload:
        result = issue_fragments(**payload)
    else:
        result = preview(**payload) if payload.pop("preview", False) else render(**payload)
    if len(result) > MAX_OUTPUT:
        raise ValueError("Excessive Wiki output")
    sys.stdout.buffer.write(result)
