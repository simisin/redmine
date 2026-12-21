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


# Formatting can insert emphasis or paragraph tags around a reference. Discover candidate
# IDs before formatting, but require Redmine's full boundaries when linking rendered prose.
ISSUE_CANDIDATE = re.compile(r"(?<!#)#{1,2}([1-9][0-9]{0,18})(?![0-9])")
ISSUE_REFERENCE = re.compile(
    r"(?:^|(?<=[\s(,\[>\-]))(?P<escaped>!)?(?:[a-z0-9_-]{1,100}:)?"
    r"(?P<separator>##?)(?P<id>[0-9]+|note)(?P<suffix>(?:#note)?-(?P<note>[0-9]+))?"
    r"(?=$|[,\s\]<]|[^\w\s](?:$|[^A-Za-z0-9_/]))"
)


def link_name(reference):
    """Split a Wiki target without treating a project colon inside an anchor as a prefix."""
    target, mark, section = reference.partition("#")
    if mark and not section:
        target = reference
    project, colon, page = target.partition(":")
    if not colon or not project:
        project, page = "", target
    return project, page, section


MAX_INCLUDE_DEPTH = 16
WIKI_MACRO = re.compile(
    r"(?P<escaped>!)?\{\{(?P<name>child_pages|recent_pages|include|collapse|thumbnail|issue)(?:\((?P<args>[^\r\n]{0,1024}?)\))?"
    r"(?P<block>\r?\n[\s\S]*?\r?\n)?\}\}", re.I | re.ASCII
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


def reference_macros(text):
    """Discover references in the same blocks that will be formatted independently."""
    for call in WIKI_MACRO.finditer(text):
        if call["escaped"]:
            continue
        if call["block"]:
            if call["name"].lower() == "collapse":
                yield from reference_macros(call["block"].strip())
        else:
            yield call


def collapse_labels(call):
    args = _macro_args(call["args"] or "")
    if not args:
        return "Show", "Hide"
    return args[0], args[1] if len(args) > 1 else args[0]


def macro_options(raw, keys):
    """Consume only supported trailing options, as in extract_macro_options."""
    args = _macro_args(raw)
    options = {}
    while args:
        key, _, value = args[-1].partition("=")
        if key.lower() not in keys or not value:
            break
        options[key.lower()] = re.sub(r'^"(.*)"$', r'\1', value)
        args.pop()
    return args, options


def issue_options(call):
    args, options = macro_options(call["args"] or "", ("project", "subject", "tracker"))
    raw = args[0] if args else ""
    number = int(raw) if re.fullmatch(r"[0-9]{1,19}", raw) else 0
    return raw, number if 0 < number < 2**63 else None, options


def thumbnail_options(call):
    args, options = macro_options(call["args"] or "", ("size", "title"))
    filename = args[0] if args else ""
    size = options.get("size", "200")
    if not re.fullmatch(r"[0-9]+", size):
        return filename, None, None
    return filename, int(size) or 200, options.get("title")


def _page_target(name):
    project, sep, page = name.partition(":")
    return (project, page) if project and sep else ("", name)


def include_target(match):
    args = _macro_args(match["args"] or "")
    return _page_target(args[0] if args else "")


def child_options(match, current):
    args, options = macro_options(match["args"] or "", ("depth", "parent"))
    number = re.match(r"\s*\+?([0-9]+)", options.get("depth", ""))
    depth = int(number[1]) if number else 0
    target = _page_target(args[0]) if args else current
    return target, "parent" in options, depth
