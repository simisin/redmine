# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared Redmine Wiki title and URL rules for readers, writers and offline rendering."""

import re
import string

SEGMENT_SAFE = "!$&'()*+,;=:@"
ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _titleize(title: str) -> str:
    title = re.sub(r"\s+", "_", title, flags=re.ASCII).translate(str.maketrans("", "", ",./?;|:"))
    return title[:1].upper() + title[1:]


def title_key(title: str) -> str:
    """Match SQLite lower(title) without folding non-ASCII letters."""
    return title.translate(ASCII_LOWER)


# Permit single square brackets in project names, but never cross a closing pair.
_LINK_PART = r"(?:(?!\]\])[^\n|]){1,1024}"
WIKI_LINK = re.compile(r"(!)?\[\[(" + _LINK_PART + r")(?:\|(" + _LINK_PART + r"))?\]\]")


def link_name(reference):
    """Split a Wiki target without treating a project colon inside an anchor as a prefix."""
    target, mark, section = reference.partition("#")
    if mark and not section:
        target = reference
    project, colon, page = target.partition(":")
    if not colon or not project:
        project, page = "", target
    return project, page, section


CHILD_PAGES = re.compile(
    r"(!)?\{\{child_pages(?:\(([^\r\n]{0,1024}?)\))?(\r?\n[\s\S]*?\r?\n)?\}\}", re.I | re.ASCII
)


def _macro_args(raw):
    """Split at commas outside double quotes, retaining whitespace inside quoted names."""
    args = []
    quotes = raw.count('"')
    partial = []
    for piece in raw.split(","):
        partial.append(piece)
        quotes -= piece.count('"')
        if quotes % 2 == 0:
            args.append(",".join(partial).strip())
            partial.clear()
    while args and not args[-1]:
        args.pop()
    return [re.sub(r'^"(.*)"$', r'\1', arg).replace('""', '"') for arg in args]


def child_options(match, current):
    """Mirror Redmine's trailing options and the depth semantics of acts_as_tree."""
    args = _macro_args(match[2] or "")
    options = {}
    while args:
        key, _, value = args[-1].partition("=")
        if key.lower() not in ("depth", "parent") or not value:
            break
        options[key.lower()] = re.sub(r'^"(.*)"$', r'\1', value)
        args.pop()
    number = re.match(r"\s*\+?([0-9]+)", options.get("depth", ""))
    depth = int(number[1]) if number else 0
    if args:
        project, sep, page = args[0].partition(":")
        target = (project, page) if project and sep else ("", args[0])
    else:
        target = ("", current) if current else None
    return target, "parent" in options, depth
