# SPDX-License-Identifier: GPL-2.0-or-later
"""Wiki section boundaries and optimistic locking compatible with Redmine's SectionHelper."""

import argparse
import hashlib
import json
import re
import sys

from python_core_projects import InvalidProjectQuery, ProjectNotFound
from python_core_wiki import MAX_TEXT, bounded_text

# A reference such as ##123 is not an ATX heading. A Setext match may
# itself start with a code fence, which takes precedence in SectionHelper.
MARK = re.compile(
    r"^(?:(?![ \t\r\f\v]*$|#).+\n\r?(?P<underline>=+|-+)[ \t\r\f\v]*$"
    r"|(?P<atx>#+) .+|(?P<fence>~~~.*|```.*))", re.M | re.ASCII)
FENCE = re.compile(r"(?:~{3,}|`{3,})(?:\s*(\S+))?\s*$", re.ASCII | re.M)

# RedCloth alignment, optional class, style and language in supported orders.
ALIGN = r"(?:[<>=()]+[-^~]?|[-^~][<>=()]*)?"
CLASS = r'(?:\([^)("]+\))?'
STYLE = r'(?:\{[^{][^"}]+\})?'
LANG = r"(?:\[[a-z_-]+\])?"
ATTRS = f"(?:{CLASS}{STYLE}{LANG}|{STYLE}{LANG}{CLASS}|{LANG}{STYLE}{CLASS})"
TEXTILE = re.compile(
    rf"(?:\A|(?<=\n)[ \t\r\f\v]*\n)(?P<title>h([0-9]+){ALIGN}{ATTRS}\.(?::\S+)?[ \t])", re.ASCII)
OFF_TAG = re.compile(r"<(/?)(code|pre|kbd|notextile)\b([^<>]*)>", re.I | re.ASCII)
CODE_CLASS = re.compile(r"""class=(?:"[^"]+"|'[^']+')""", re.I | re.ASCII)
STRIP = " \n\r\t\v\f"


def _markdown(text):
    inside = False
    for match in MARK.finditer(text):
        fence = FENCE.match(match[0])
        if fence:
            if not inside or not fence[1]:
                inside = not inside
        elif not inside and not match["fence"]:
            if match["atx"]:
                yield match.start(), len(match["atx"])
            else:
                yield match.start(), 1 if match["underline"][0] == "=" else 2


def _textile(text):
    # RedCloth hides protected blocks and retains only the class of a code tag.
    # Use NUL markers here because bounded_text excludes them from the input.
    protected = []
    tags = set()
    depth = 0
    pieces = []
    block = []
    offset = 0
    for tag in OFF_TAG.finditer(text):
        if tag[1]:
            if depth:
                depth -= 1
                if not depth:
                    tags.clear()
                    protected.append("".join(block) + text[offset:tag.end()])
                    pieces.append(f"\0{len(protected) - 1}\0")
                    offset = tag.end()
            continue
        if not depth:
            pieces.append(text[offset:tag.start()])
            block.clear()
        else:
            block.append(text[offset:tag.start()])
        tags.add(tag[2])
        depth += 1
        if depth > len(tags):
            block.append(tag[0])
        else:
            style = CODE_CLASS.search(tag[3]) if tag[2] == "code" else None
            block.append(f"<{tag[2]}{' ' + style[0] if style else ''}>")
        offset = tag.end()
    if depth:
        protected.append("".join(block) + text[offset:])
        pieces.append(f"\0{len(protected) - 1}\0")
    else:
        pieces.append(text[offset:])
    return "".join(pieces), protected


def _textile_headings(text):
    for match in TEXTILE.finditer(text):
        # Compare decimal levels without converting arbitrarily long strings to int.
        digits = match[2].lstrip("0")
        yield match.start("title"), (len(digits), digits)


def section_levels(text, formatting):
    """Only offer section links when the rendered heading levels agree."""
    if formatting == "common_mark":
        return [level for _, level in _markdown(text)]
    if formatting == "textile":
        clean, _ = _textile(text)
        return [int(digits) if size == 1 else 0 for _, (size, digits) in _textile_headings(clean)]
    return []


def extract_sections(text, formatting, index):
    if formatting not in ("common_mark", "textile") or index < 1:
        raise InvalidProjectQuery
    bounded_text(text, MAX_TEXT, required=True)
    protected = []
    if formatting == "textile":
        text, protected = _textile(text)
        headings = _textile_headings(text)
    else:
        headings = _markdown(text)
    start = end = len(text)
    for number, (offset, level) in enumerate(headings, 1):
        if number == index:
            start, selected = offset, level
        elif number > index and level <= selected:
            end = offset
            break
    parts = [part.strip(STRIP) for part in (text[:start], text[start:end], text[end:])]
    if protected:
        parts = [re.sub(r"\0(\d+)\0", lambda m: protected[int(m[1])], part) for part in parts]
    return tuple(parts)


def section_hash(section):
    # This application's ActiveSupport::Digest default is an edit token only.
    return hashlib.md5(section.encode("utf-8"), usedforsecurity=False).hexdigest()


def update_section(text, formatting, index, replacement, token):
    before, section, after = extract_sections(text, formatting, index)
    if token.strip() and token != section_hash(section):
        return None
    if not section:
        raise ProjectNotFound
    merged = "\n\n".join(part for part in (before, replacement, after) if part.strip())
    try:
        return bounded_text(merged, MAX_TEXT)
    except ValueError as exc:
        raise InvalidProjectQuery from exc


def main():
    parser = argparse.ArgumentParser(description="Read a UTF-8 Wiki page from stdin and extract a section.")
    parser.add_argument("formatting", choices=("common_mark", "textile"))
    parser.add_argument("section", type=int)
    args = parser.parse_args()
    try:
        text = sys.stdin.buffer.read(MAX_TEXT + 1).decode("utf-8")
        _, section, _ = extract_sections(text, args.formatting, args.section)
    except (ValueError, InvalidProjectQuery):
        parser.error("Invalid page or section number")
    if not section:
        parser.error("Section not found")
    print(json.dumps({"section": args.section, "section_hash": section_hash(section), "content": {"text": section}}))


if __name__ == "__main__":
    main()
