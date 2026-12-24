# SPDX-License-Identifier: GPL-2.0-or-later
"""Redmine My Page layout and block settings in the Rails preference document."""

import re
from dataclasses import dataclass, field

from python_core_issue_columns import LABELS
from python_core_issues import SORTS
from python_core_projects import InvalidProjectQuery
from python_core_user_preferences import _sections, write_sections
from python_core_user_writes import _preferences

GROUPS = ("top", "left", "right")
TITLES = {
    "issuesassignedtome": "Assigned to me", "issuesreportedbyme": "Reported by me",
    "issuesupdatedbyme": "Updated by me", "issueswatched": "Watched issues",
    "issuequery": "Saved issue query", "news": "Latest news", "calendar": "Calendar",
    "documents": "Documents", "timelog": "Spent time", "activity": "My activity",
}
COLUMNS = {k: v for k, v in LABELS.items() if k != "attachments"}
DEFAULT_COLUMNS = ["project", "tracker", "status", "subject"]
BLOCK = r"[a-z][a-z0-9_]{0,60}"
QUERY = re.compile(r"issuequery(?:__([1-9][0-9]{0,8}))?")


def kind(block):
    return "issuequery" if QUERY.fullmatch(block) else block


def _valid(block, key, value):
    if key == "days":
        return block == "timelog" and re.fullmatch("[1-9][0-9]{0,2}", value) and int(value) <= 365
    if key == "query_id":
        return kind(block) == "issuequery" and re.fullmatch("[1-9][0-9]{0,18}", value) and int(value) < 2**63
    if kind(block) not in TITLES or not block.startswith("issue"):
        return False
    if key == "columns":
        return value and len(value) == len(set(value)) and set(value) <= COLUMNS.keys()
    if key == "sort":
        terms = value.split(",")
        return 1 <= len(terms) <= 3 and all(
            term.split(":")[0] in SORTS and re.fullmatch("[a-z_]+(?::asc|:desc)?", term) for term in terms)
    return False


def _entries(section, key, pattern):
    """Read only the indented mappings and sequences emitted by Rails."""
    if section is None or section.rstrip() == f":{key}: {{}}":
        return {}
    header, *lines = section.splitlines()
    if header != f":{key}:" or not 1 <= len(lines) <= 384:
        raise ValueError("Unsupported page preferences")
    entries = {}
    for line in lines:
        match = re.fullmatch(pattern, line)
        if match:
            name, value = match.groups()
            if name in entries:
                raise ValueError("Duplicate page preference")
            entries[name] = [value] if value else []
        elif entries:
            entries[name].append(line)
        else:
            raise ValueError("Invalid page preference")
    return entries


def _options(block, lines, original):
    if lines == ["{}"]:
        return {}
    options = {}
    for line in lines:
        match = re.fullmatch(r"    :(columns|query_id|sort|days):(?: (.+))?", line)
        column = re.fullmatch(r"    - :?([a-z_]+)", line)
        if match:
            key, value = match.groups()
            if key in options:
                raise ValueError("Duplicate block option")
            original[block, key] = line
            if key == "columns" and value in (None, "[]"):
                options[key] = []
            elif key != "columns" and value:
                if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0]:
                    value = value[1:-1]
                options[key] = value
            else:
                raise ValueError("Invalid page option")
        elif column and options and key == "columns":
            options[key].append(column[1])
            original[block, key] += "\n" + line
        else:
            raise ValueError("Unsupported block option")
    if not lines or not all(_valid(block, k, v) or (k == "columns" and not v) for k, v in options.items()):
        raise ValueError("Invalid page settings")
    return options


@dataclass
class Layout:
    groups: dict
    settings: dict
    original: dict = field(default_factory=dict)

    @property
    def blocks(self):
        return [b for group in self.groups.values() for b in group]

    @classmethod
    def read(cls, raw):
        sections = _sections(raw)
        layout = sections.get("my_page_layout")
        if layout is None:
            groups = {"left": ["issuesassignedtome"], "right": ["issuesreportedbyme"]}
        else:
            groups = {}
            for name, lines in _entries(layout, "my_page_layout", r"  (top|left|right):(?: (\[\]))?").items():
                if not lines:
                    raise ValueError("Missing section contents")
                if lines == ["[]"]:
                    lines = []
                if any(not re.fullmatch(r"  - " + BLOCK, line) for line in lines):
                    raise ValueError("Unsupported page layout")
                groups[name] = [line[4:] for line in lines]
        options = _entries(sections.get("my_page_settings"), "my_page_settings", rf"  ({BLOCK}):(?: (\{{\}}))?")
        original = {}
        settings = {block: _options(block, lines, original) for block, lines in options.items()}
        result = cls(groups, settings, original)
        blocks = result.blocks
        if len(blocks) > 24 or len(set(blocks)) != len(blocks) or sum(kind(b) == "issuequery" for b in blocks) > 3:
            raise ValueError("Ambiguous page layout")
        return result

    def available(self):
        blocks = self.blocks
        indexes = [int(m[1] or 0) for b in blocks if (m := QUERY.fullmatch(b))]
        for name in TITLES:
            if name == "issuequery" and indexes:
                if len(indexes) < 3 and max(indexes) < 999999999:
                    yield f"issuequery__{max(indexes)+1}"
            elif name not in blocks:
                yield name

    def change(self, action, form, allowed, queries):
        block = form.get("block")
        if action == "add_block" and form.keys() == {"block"}:
            if block not in self.available() or kind(block) not in allowed or len(self.blocks) >= 24:
                raise InvalidProjectQuery
            self.settings.pop(block, None)
            self.original = {k: v for k, v in self.original.items() if k[0] != block}
            self.groups.setdefault("top", []).insert(0, block)
        elif action == "remove_block" and form.keys() == {"block"} and block in self.blocks:
            self._remove([block])
        elif action == "order_blocks" and form.get("group") in GROUPS:
            group = form["group"]
            if form.keys() == {"group", "blocks[]"}:
                order = form["blocks[]"]
                if (not order or len(order) != len(set(order)) or not set(order) <= set(self.blocks)
                        or not set(self.groups.get(group, [])) <= set(order)):
                    raise InvalidProjectQuery
                self._remove(order)
                self.groups[group] = order
            elif form.keys() == {"group", "block", "position"} and block in self.blocks:
                if not re.fullmatch("[1-9][0-9]?", form["position"]):
                    raise InvalidProjectQuery
                self._remove([block])
                self.groups.setdefault(group, []).insert(int(form["position"]) - 1, block)
            else:
                raise InvalidProjectQuery
        elif action == "page" and form:
            for name, value in form.items():
                m = re.fullmatch(rf"settings\[({BLOCK})\]\[(days|query_id|sort|columns)\](\[\])?", name)
                if not m or (m[2] == "columns") != bool(m[3]):
                    raise InvalidProjectQuery
                block, key = m[1], m[2]
                if key == "columns":
                    value = [item for item in value if item]
                if (block not in self.blocks or kind(block) not in allowed or not _valid(block, key, value)
                        or key == "query_id" and value not in queries):
                    raise InvalidProjectQuery
                self.original.pop((block, key), None)
                self.settings.setdefault(block, {})[key] = value
        else:
            raise InvalidProjectQuery

    def _remove(self, blocks):
        for group, items in self.groups.items():
            self.groups[group] = [b for b in items if b not in blocks]

    def save(self, db, uid, policy):
        _preferences(db, uid, {}, policy)
        previous = db.execute("SELECT others FROM user_preferences WHERE user_id=?", (uid,)).fetchone()[0]
        sections = _sections(previous)
        layout = ""
        for group, blocks in self.groups.items():
            layout += f"\n  {group}:" + ("".join(f"\n  - {b}" for b in blocks) or " []")
        settings = ""
        for block, options in self.settings.items():
            if block not in self.blocks:
                continue
            settings += f"\n  {block}:"
            if not options:
                settings += " {}"
            for key, value in options.items():
                if (block, key) in self.original:
                    settings += "\n" + self.original[block, key]
                    continue
                if key == "columns":
                    body = "".join(f"\n    - {item}" for item in value)
                else:
                    body = f" '{value}'"
                settings += f"\n    :{key}:{body}"
        sections["my_page_layout"] = ":my_page_layout:" + (layout or " {}") + "\n"
        sections["my_page_settings"] = ":my_page_settings:" + (settings or " {}") + "\n"
        write_sections(db, uid, sections, previous)
