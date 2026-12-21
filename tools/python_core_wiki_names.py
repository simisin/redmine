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
