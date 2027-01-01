# SPDX-License-Identifier: GPL-2.0-or-later
"""Presentation of authorized issue text fields. Exports use the stored value."""

import re
from dataclasses import dataclass
from html import escape
from urllib.parse import quote, urlsplit

from python_core_custom_fields import _settings
from python_tracker_xml_route import _text
from python_trackers_route import _id

FORMATS = {"string", "text", "link"}
TOKEN = re.compile(r"%([a-zA-Z_][a-zA-Z_0-9]*)%")
MAX_URL = 4096


def options(field):
    if field["field_format"] in FORMATS and not field["multiple"]:
        try:
            settings = _settings(field["format_store"])
        except ValueError:
            # A legacy presentation option must not disable unrelated columns.
            return None
        if settings.get("url_pattern") and not isinstance(settings["url_pattern"], str):
            return None
        return settings
    return {}


def _destination(pattern, value, row):
    if pattern:
        # Substitutions are components of an existing path, query or fragment.
        if not (pattern.startswith("/") or re.match(r"https?://[^/?#%]+(?:[/?#]|$)", pattern, re.I)):
            return None
        tokens = TOKEN.findall(pattern)
        if len(tokens) > 16 or set(tokens) - {"value", "id", "project_id", "project_identifier"}:
            return None
        values = {"value": value, "id": str(_id(row["id"])), "project_id": str(_id(row["project_id"])),
                  "project_identifier": _text(row["project_identifier"], required=True)}
        url = TOKEN.sub(lambda match: quote(values[match[1]], safe=""), pattern)
    else:
        url = value
        if not re.match(r"https?://", url, re.I):
            if url.startswith("/") or re.match(r"^[a-z][a-z0-9+.-]*:(?![0-9]+(?:[/?#]|$))", url, re.I):
                return None
            url = "http://" + url
    if len(url.encode()) > MAX_URL or re.search(r"""[\s\\<>"']""", url) or not url.isprintable():
        return None
    if url.startswith("/") and not url.startswith("//"):
        return url
    try:
        parsed = urlsplit(url)
        if (parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
                and "%" not in parsed.netloc and parsed.port != 0):
            return url
    except ValueError:
        pass
    return None


@dataclass(frozen=True)
class TextValue:
    text: str
    kind: str
    settings: dict

    def display(self, row, links, blocks, key):
        pattern = self.settings.get("url_pattern")
        if self.kind == "link" or (self.kind == "string" and pattern):
            url = _destination(pattern, self.text, row) if links else None
            if not url:
                return escape(self.text)
            label = self.text[:37] + "..." if self.kind == "link" and len(self.text) > 40 else self.text
            return f'<a href="{escape(url)}" rel="noreferrer">{escape(label)}</a>'
        if blocks is not None and self.settings.get("text_formatting") == "full":
            anchor = f'issue-{_id(row["id"])}-{key}'
            blocks[anchor] = self.text
            return (anchor,)
        if self.kind == "text":
            body = escape(self.text).replace("\r\n", "\n").replace("\r", "\n")
            return "".join("<p>" + part.replace("\n", "<br>") + "</p>" for part in re.split(r"\n{2,}", body) if part)
        return escape(self.text)
