# SPDX-License-Identifier: GPL-2.0-or-later
"""Build Atom documents from authorized events after closing their database snapshot."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from xml.etree.ElementTree import Element, SubElement, tostring

from python_catalog import MAX_BODY
from python_core_users import _mail_policy, default_address
from python_core_wiki_export import WikiDocument, _render, wiki_format
from python_core_wiki_issues import resolve_issues
from python_core_wiki_render import MAX_OUTPUT
from python_tracker_xml_route import _text


@dataclass
class Event:
    path: str
    title: str
    updated: str
    author: dict
    text: str | None
    id_suffix: str = ""
    changes: str = ""
    email: str | None = None


def discovery(path, title):
    return f'<link rel="alternate" type="application/atom+xml" href="{escape(path)}" title="{escape(title)}">'


def single_line(title):
    return _text(re.sub(r"[\r\n]+", " ", title if len(title) <= 300 else title[:297] + "..."))


def prepare(db, caller, language, origin, path, app, title, events, *, issue_links=True, alternate=None):
    emails, blocks = {}, {}
    remaining = MAX_BODY
    for index, event in enumerate(events):
        uid = event.author.get("id")
        if caller and uid:
            if uid not in emails:
                hidden, _ = _mail_policy(db, uid)
                emails[uid] = None if hidden else default_address(db, uid)
            event.email = emails[uid]
        if event.text and event.text.strip():
            remaining -= len(event.text.encode())
            if remaining < 0:
                raise ValueError("Excessive feed text")
            blocks[str(index)] = event.text
    payload = None
    if blocks:
        formatting = wiki_format(db)
        issues = resolve_issues(db, caller, list(blocks.values()), language, formatting) if caller and issue_links else {}
        payload = dict(blocks=blocks, formatting=formatting, issues=issues, images={}, attachments={},
                       links={}, includes={}, recent={})
    return origin, path, app, title, events, payload, alternate or path.replace(".atom", "", 1)


def document(origin, path, app, title, events, payload, alternate):
    """Release the database snapshot before running the isolated markup worker."""
    fragments = json.loads(_render(payload)) if payload else {}
    root = Element("feed", xmlns="http://www.w3.org/2005/Atom")
    SubElement(root, "title").text = title
    SubElement(root, "link", rel="self", href=origin + path)
    SubElement(root, "link", rel="alternate", href=origin + alternate)
    SubElement(root, "id").text = origin + "/"
    SubElement(root, "icon").text = origin + "/favicon.ico"
    SubElement(root, "updated").text = events[0].updated if events else datetime.now(UTC).isoformat(timespec="seconds")
    SubElement(SubElement(root, "author"), "name").text = app
    SubElement(root, "generator", uri="https://www.redmine.org/").text = "Redmine"
    for index, event in enumerate(events):
        url = origin + event.path
        item = SubElement(root, "entry")
        SubElement(item, "title").text = event.title
        SubElement(item, "link", rel="alternate", href=url)
        SubElement(item, "id").text = url + event.id_suffix
        SubElement(item, "updated").text = event.updated
        author = SubElement(item, "author")
        SubElement(author, "name").text = event.author.get("name", "Anonymous")
        if event.email:
            SubElement(author, "email").text = event.email
        content = SubElement(item, "content", type="html")
        content.set("{http://www.w3.org/XML/1998/namespace}base", url)
        content.text = event.changes + fragments.get(str(index), "")
    data = tostring(root, encoding="utf-8", xml_declaration=True)
    if len(data) > MAX_OUTPUT:
        raise ValueError("Excessive feed output")
    return WikiDocument(data, "atom", None)
