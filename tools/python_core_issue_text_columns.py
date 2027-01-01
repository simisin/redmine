# SPDX-License-Identifier: GPL-2.0-or-later
"""Render permitted issue fields and keep export text separate from HTML."""

import math
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from html import escape
from urllib.parse import quote, urlsplit

from python_core_custom_fields import _settings
from python_tracker_xml_route import _text
from python_trackers_route import _id

FORMATS = {"string", "text", "link"}
SCALARS = {"list", "int", "float", "bool", "date"}
TOKEN = re.compile(r"%([a-zA-Z_][a-zA-Z_0-9]*)%")
MAX_URL = 4096


def options(field):
    kind = field["field_format"]
    if kind == "list" or (kind in (FORMATS | SCALARS) and not field["multiple"]):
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


def _anchor(label, url):
    if not url:
        return escape(label)
    return f'<a href="{escape(url)}" rel="noreferrer">{escape(label)}</a>'


def _float_token(number):
    # Ruby uses an explicit fractional part in scientific notation.
    token = str(number)
    if "e" not in token and number.is_integer() and abs(number) >= 1e15:
        token = format(Decimal(token).normalize(), "e")
    if "e" in token:
        mantissa, exponent = token.split("e")
        return mantissa + ("" if "." in mantissa else ".0") + "e" + exponent
    return token


@dataclass(frozen=True)
class ScalarValue:
    text: str
    items: tuple[tuple[str, str], ...]
    pattern: str | None = None

    def display(self, row, links):
        return ", ".join(_anchor(label, _destination(self.pattern, token, row) if self.pattern and links else None)
                         for label, token in self.items)


def scalar_value(kind, value, settings):
    """Format each selection before joining. A list option may itself contain commas."""
    pattern = settings.get("url_pattern") or None
    if kind == "list":
        choices = sorted(value) if isinstance(value, list) else [value]
        return ScalarValue(", ".join(choices), tuple((item, item) for item in choices), pattern)
    if not value.strip():
        return None
    delimiter = settings.get("thousands_delimiter") == "1"
    raw = value.strip()
    if kind == "int" and re.fullmatch(r"[+-]?[0-9]+", raw):
        number = int(raw)
        token = str(number)
        text = f"{number:,}" if delimiter else token
        label = token if pattern else text
    elif kind == "float" and raw.isascii() and "_" not in raw:
        try:
            number = float(raw)
        except ValueError:
            return value
        if not math.isfinite(number):
            return value
        token = _float_token(number)
        # Match Ruby sprintf at two decimal places. Outside 1 to 14 significant
        # output digits, round the binary value directly.
        amount = Decimal(str(number)) if 0.01 <= abs(number) < 1e12 else number
        text = f"{amount:.2f}"
        label = f"{amount:,.2f}" if delimiter and not pattern else text
    elif kind == "bool" and raw in ("0", "1"):
        token = "true" if raw == "1" else "false"
        text = label = "Yes" if raw == "1" else "No"
    elif kind == "date" and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        try:
            day = date.fromisoformat(raw)
        except ValueError:
            return value
        token = day.isoformat()
        text = label = f"{day.month:02}/{day.day:02}/{day.year:04}"
    else:
        return value
    return ScalarValue(text, ((label, token),), pattern)


@dataclass(frozen=True)
class TextValue:
    text: str
    kind: str
    settings: dict

    def display(self, row, links, blocks, key):
        pattern = self.settings.get("url_pattern")
        if self.kind == "link" or (self.kind == "string" and pattern):
            url = _destination(pattern, self.text, row) if links else None
            label = self.text[:37] + "..." if url and self.kind == "link" and len(self.text) > 40 else self.text
            return _anchor(label, url)
        if blocks is not None and self.settings.get("text_formatting") == "full":
            anchor = f'issue-{_id(row["id"])}-{key}'
            blocks[anchor] = self.text
            return (anchor,)
        if self.kind == "text":
            body = escape(self.text).replace("\r\n", "\n").replace("\r", "\n")
            return "".join("<p>" + part.replace("\n", "<br>") + "</p>" for part in re.split(r"\n{2,}", body) if part)
        return escape(self.text)
