# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded CSV uploads, format settings and mapping previews."""

import base64
import csv
import io
import re
from datetime import datetime
from html import escape

from python_core_projects import InvalidProjectQuery
from python_core_time_columns import ENCODINGS
from python_core_time_html import _select
from python_tracker_xml_route import _text

DATES = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d.%m.%Y", "%d-%m-%Y")
CODECS = {name.upper(): name for name in sorted(ENCODINGS)}
CODECS.update({"UTF-8": "utf-8-sig", "WINDOWS-874": "cp874", "WINDOWS-1252": "cp1252",
               "SHIFT_JIS": "shift_jis", "EUC-JP": "euc_jp"})
OPTIONS = {
    "encoding": ("Encoding", {name: name for name in CODECS}),
    "separator": ("Separator", {",": "Comma", ";": "Semicolon", "\t": "Tab", "|": "Vertical bar"}),
    "wrapper": ("Quote", {'"': "Double quote", "'": "Single quote"}),
    "date_format": ("Date format", {fmt: fmt.replace("%Y", "YYYY").replace("%m", "MM").replace("%d", "DD")
                                    for fmt in DATES}),
}
MAX_FILE = 36 * 1024


def upload(headers, body, *, browser):
    """Parse one bounded upload without interpreting the client filename as a path."""
    media = next(v for k, v in headers if k == b"content-type")
    match = re.fullmatch(rb'multipart/form-data;\s*boundary=([a-zA-Z0-9_-]{1,70})', media, re.I)
    if not match:
        raise InvalidProjectQuery
    boundary = b"--" + match[1]
    chunks = body.split(boundary, 6)
    if len(chunks) not in (4, 5, 6) or chunks[0] or chunks[-1] not in (b"--", b"--\r\n"):
        raise InvalidProjectQuery
    values = {}
    for chunk in chunks[1:-1]:
        head, sep, raw = chunk.partition(b"\r\n\r\n")
        field = re.fullmatch(
            rb'\r\nContent-Disposition: form-data; name="(type|project_id|file|authenticity_token)"'
            rb'(; filename="[^"\r\n]{1,1024}")?(?:\r\nContent-Type: [^\r\n]{1,256})?', head, re.I)
        if not sep or not field or not raw.endswith(b"\r\n"):
            raise InvalidProjectQuery
        name = field[1]
        if name in values or bool(field[2]) != (name == b"file"):
            raise InvalidProjectQuery
        values[name] = raw[:-2]
    data = values.get(b"file", b"")
    pid = values.get(b"project_id", b"")
    if values.get(b"type") not in (b"TimeEntryImport", b"IssueImport", b"UserImport") or not 0 < len(data) <= MAX_FILE:
        raise InvalidProjectQuery
    if pid and (not pid.isdigit() or values[b"type"] == b"UserImport"):
        raise InvalidProjectQuery
    token = values.get(b"authenticity_token", b"")
    if not token.isascii() or not browser and b"authenticity_token" in values:
        raise InvalidProjectQuery
    return data, pid.decode(), values[b"type"].decode("ascii"), token.decode("ascii")


def guess(data):
    head = data[:4096]
    encoding = "UTF-8"
    try:
        data.decode("utf-8")
    except UnicodeError:
        encoding = "CP932"
    return dict(encoding=encoding, separator=";" if head.count(b";") > head.count(b",") else ",",
                wrapper="'" if head.count(b"'") > head.count(b'"') else '"', date_format=DATES[0])


def settings_form(settings):
    return [_select(f"import_settings[{key}]", label, values, settings[key], blank="Select")
            for key, (label, values) in OPTIONS.items()]


def configure(params):
    selected = {}
    for key, (_, values) in OPTIONS.items():
        value = params.pop(f"import_settings[{key}]", None)
        if value not in values:
            raise InvalidProjectQuery
        selected[key] = value
    if params:
        raise InvalidProjectQuery
    return selected


class InvalidCSV(Exception):
    pass


def parse(settings, *, raw=None):
    try:
        if raw is None:
            raw = base64.b64decode(settings["data"], validate=True)
        stream = io.StringIO(raw.decode(CODECS[settings["encoding"]]), newline="")
        rows = []
        for row in csv.reader(stream, delimiter=settings["separator"], quotechar=settings["wrapper"], strict=True):
            if len(rows) > 2048 or len(row) > 128 or any(len(cell.encode()) > 4096 for cell in row):
                raise InvalidCSV("Use at most 2,048 rows, 128 columns and 4,096 UTF-8 bytes per cell.")
            rows.append([_text(cell) for cell in row])
    except (UnicodeError, csv.Error, ValueError) as error:
        raise InvalidCSV("Check the encoding, separator, quoting and control characters.") from error
    if len(rows) < 2 or not rows[0] or not any(cell.strip() for cell in rows[0]):
        raise InvalidCSV("Include a header and at least one data row.")
    return rows


def preview(rows):
    parts = ['<div class="time-table" tabindex="0" role="region" aria-label="CSV preview"><table>'
             '<caption>File preview</caption>']
    for index, row in enumerate(rows[:4]):
        tag = "td" if index else "th"
        parts.append("<tr>")
        for col, value in enumerate(row):
            title = rows[0][col] if col < len(rows[0]) else str(col + 1)
            parts.append(f'<{tag} data-label="{escape(title[:80])}">{escape(value)}</{tag}>')
        parts.append("</tr>")
    parts.append("</table></div>")
    return "".join(parts)


def convert_date(value, fmt):
    try:
        return datetime.strptime(value, fmt).date().isoformat()
    except ValueError:
        return value
