# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated, permission-scoped issue list exports."""

import re
import unicodedata
from datetime import datetime
from html import escape

from python_core_issue_columns import _extras, choices, value_for
from python_core_projects import InvalidProjectQuery
from python_core_wiki_export import WikiDocument, _render
from python_core_wiki_names import _titleize
from python_core_wiki_render import MAX_OUTPUT
from python_tracker_xml_route import _text
from python_trackers_route import _id

ENCODINGS = {"utf-8": "utf-8-sig", "iso-8859-1": "iso-8859-1"}
CAPTIONS = {"estimated_hours": "Estimated time", "done_ratio": "% Done", "spent_hours": "Spent time",
            "total_estimated_hours": "Total estimated time", "total_spent_hours": "Total spent time"}


def options(params):
    encoding = params.pop("encoding", "UTF-8").lower()
    if encoding not in ENCODINGS:
        raise InvalidProjectQuery
    separator = params.pop("field_separator", ",")
    return ENCODINGS[encoding], separator if separator in (",", ";", ".") else ","


def _format(name, value):
    if value and name in ("created_on", "updated_on", "closed_on"):
        stamp = datetime.fromisoformat(value)
        period = "AM" if stamp.hour < 12 else "PM"
        return f"{stamp:%m/%d/%Y} {stamp.hour % 12 or 12:02}:{stamp.minute:02} {period}"
    if value and name in ("start_date", "due_date"):
        return datetime.fromisoformat(value).strftime("%m/%d/%Y")
    return value


def snapshot(db, access, pid, cursor, settings, resolve, metadata, group, page_sizes, *, params, title):
    """Collect plain cells from one authenticated snapshot. Do not render PDF under the DB lock."""
    _, _, selected, custom = choices(db, access, pid, params)
    if not title and "query_id" in params:
        title = db.execute("SELECT name FROM queries WHERE id=?", (params["query_id"],)).fetchone()[0]
    title = (_text(title) or "").strip()
    if len(title) > 255:
        raise InvalidProjectQuery
    if not title or title == "_":
        title = "Issues"
    header = ["#", *(CAPTIONS.get(k, label) for k, label in selected.items())]
    count = min(metadata["limit"], metadata["total_count"])
    if (count + 1) * len(header) > 100_000:
        raise ValueError("Excessive issue export cells")
    remaining = MAX_OUTPUT - sum(len(label.encode()) for label in header)
    data = []
    while rows := cursor.fetchmany(min(100, 1000 // len(header))):
        people, extras = _extras(db, access, rows, selected, resolve, custom)
        for row in rows:
            cells = [str(_id(row["id"]))]
            for name in selected:
                value = value_for(name, row, settings, people, extras[row["id"]])
                cells.append(_format(name, value))
            remaining -= sum(len(value.encode()) for value in cells if value)
            if remaining < 0:
                raise ValueError("Excessive issue export data")
            data.append(cells)
    return dict(title=title, header=header, rows=data, total=metadata["total_count"])


def _csv_field(value, separator):
    if value is None:
        return '""'
    # Mirror Redmine::Export::CSV for both custom headings and user-supplied cells.
    formula = value.startswith(("\r", "\n", "\t"))
    for char in value:
        if not char.isspace() and unicodedata.category(char) not in ("Cc", "Cf"):
            formula |= char in "=+-@＝＋－＠"
            break
    if formula:
        value = "\t" + value
    if formula or not value or any(c in value for c in (separator, '"', "\r", "\n")):
        return '"' + value.replace('"', '""') + '"'
    return value


def _csv(table, encoding, separator):
    lines = []
    for cells in [table["header"], *table["rows"]]:
        lines.append(separator.join(_csv_field(value, separator) for value in cells) + "\n")
    return "".join(lines).encode(encoding, errors="replace")


def document(table, fmt, csv_options):
    stem = re.sub(r"[^\w-]+", "_", _titleize(table["title"]).lower()).strip("_")[:120] or "issues"
    content = _csv(table, *csv_options) if fmt == "csv" else _render({"issue_table": table})
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive issue export output")
    return WikiDocument(content, fmt, f"{stem}.{fmt}")


PDF_STYLE = """
@page{size:A4 landscape;margin:14mm;@bottom-right{content:counter(page) " / " counter(pages)}}
body{font:10pt sans-serif;color:#18324a}h1{font-size:17pt;margin-bottom:0}
section+section{break-before:page}table{border-collapse:collapse;width:100%;table-layout:fixed}
th,td{padding:5pt;text-align:left;vertical-align:top;white-space:pre-wrap;border-bottom:1px solid #d6e0ea}
th{background:#135e58;color:white}th:first-child{width:12%}tr{break-inside:avoid}
tbody tr:nth-child(even){background:#edf4f7}body{overflow-wrap:anywhere}
"""


def pdf_markup(title, header, rows, total):
    """Render wide tables in groups of seven columns, repeating the ID in every group."""
    parts = ['<!doctype html><meta charset="utf-8"><style>', PDF_STYLE, "</style>"]
    for start in range(1, max(2, len(header)), 7):
        columns = [0, *range(start, min(start + 7, len(header)))]
        parts.append(f"<section><h1>{escape(title)}</h1><p>{len(rows)} of {total} issues</p>")
        parts.append("<table><thead><tr>")
        parts.extend(f"<th>{escape(header[i])}</th>" for i in columns)
        parts.append("</tr></thead><tbody>")
        for row in rows:
            parts.append("<tr>")
            parts.extend(f"<td>{escape(row[i] or '')}</td>" for i in columns)
            parts.append("</tr>")
        parts.append("</tbody></table></section>")
    markup = "".join(parts)
    if len(markup.encode()) > MAX_OUTPUT:
        raise ValueError("Excessive issue PDF markup")
    return markup
