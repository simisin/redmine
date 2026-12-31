# SPDX-License-Identifier: GPL-2.0-or-later
"""Group the caller's filtered, unpaginated time entries for HTML and CSV."""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from functools import partial
from html import escape
from urllib.parse import parse_qsl, urlencode

import python_core_time_filters as custom
from python_catalog import MAX_ROWS
from python_core_filter_arrays import browser_parameters, take_arrays
from python_core_locale import anonymous_locale, caller_language, label
from python_core_projects import InvalidProjectQuery
from python_core_time_columns import ENCODINGS, csv_document, custom_fields, detail_rows, field_values
from python_core_time_entries import read_time_entries
from python_core_time_html import _home, _select, page, retained_filters, time_controls
from python_core_time_policy import _format, local_day
from python_core_wiki_render import MAX_OUTPUT
from python_core_writes import unique_fields

CRITERIA = {
    "project": "label_project", "status": "field_status", "version": "label_version",
    "category": "field_category", "user": "label_user", "tracker": "label_tracker",
    "activity": "field_activity", "issue": "label_issue",
}
PERIODS = {"year": "Year", "month": "Month", "week": "Week", "day": "Day"}


def time_report(path, route, query, language, credential, session=None):
    if len(query) > 8192:
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl(query.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=MAX_ROWS + 48, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    criteria = list(dict.fromkeys(v for k, v in pairs if k == "criteria[]" and v))
    pairs = [(k, v) for k, v in pairs if k != "criteria[]"]
    if any(k in ("f[]", "fields[]") for k, _ in pairs):
        options = {"columns", "encoding", "project_id", "page", "offset", "limit", "sort"}
        filters = browser_parameters(query, pairs, options, columns=False)
        arrays = take_arrays(filters)
    else:
        filters = unique_fields(pairs)
        arrays = {}
    custom.strip_empty(filters)
    columns = filters.pop("columns", "month")
    encoding = filters.pop("encoding", "").lower()
    if encoding and encoding not in ENCODINGS or filters.pop("set_filter", "1") != "1":
        raise InvalidProjectQuery
    render = partial(_report, requested=criteria, columns=columns if columns in PERIODS else "month",
                     csv=route["suffix"].endswith(".csv"), encoding=encoding, language=language, session=session)
    return read_time_entries(path, route, urlencode(filters).encode(), False, language, credential,
                             report=render, session=session, browser_arrays=arrays)


def _period(day, columns):
    if columns == "year":
        return str(day.year)
    if columns == "month":
        return f"{day.year}-{day.month}"
    if columns == "week":
        year, week, _ = day.isocalendar()
        return f"{year}-{week}"
    return day.isoformat()


def _periods(start, end, columns):
    results = []
    while start <= end and len(results) < 100:
        results.append(_period(start, columns))
        if results[-1] == _period(end, columns):
            break
        if columns == "year":
            start = date(start.year + 1, 1, 1)
        elif columns == "month":
            start = date(start.year + start.month // 12, start.month % 12 + 1, 1)
        else:
            start += timedelta(days=7 - start.weekday() if columns == "week" else 1)
    return results


def _group(row, name, people, custom, locale):
    if name in custom:
        kind, values = custom[name]
        value = values.get(row["id"]) or ""
        if value and kind == "bool":
            return value, label(locale, "general_text_Yes" if value == "1" else "general_text_No")
        return value, value
    key = row[name]
    if not key:
        return 0, ""
    if name == "user":
        return key, people[key]["name"]
    if name == "issue":
        title = f'#{key}'
        if row["visible"]:
            title = f'{row["tracker_name"]} {title}: {row["subject"]}'
        return key, title
    if name in ("status", "version", "category", "tracker") and not row["visible"]:
        return 0, ""
    return key, row[name + "_name"] or ""


def _aggregate(db, access, settings, language, locale, where, args, criteria, fields, columns):
    rows = detail_rows(db, access, where, args, "t.id")
    people = {}
    if "user" in criteria:
        people = access.resolve_names(db, settings, language)({row["user"] for row in rows})
    custom = {key: (fields[key][0]["field_format"], field_values(db, access, rows, *fields[key]))
              for key in criteria if key in fields}
    totals = defaultdict(lambda: defaultdict(float))
    days = []
    for row in rows:
        day = date.fromisoformat(row["spent_on"])
        days.append(day)
        period = _period(day, columns)
        keys = tuple(_group(row, key, people, custom, locale) for key in criteria)
        for length in range(len(keys) + 1):
            totals[keys[:length]][period] += row["hours"]
    if not days:
        days.append(local_day(db, access.uid, datetime.now(UTC)))
    periods = _periods(min(days), max(days), columns)
    return totals, periods, periods[-1] != _period(max(days), columns)


def _lines(totals, periods, levels, total, none, number):
    for keys in [*sorted(k for k in totals if k), ()]:
        cells = [""] * levels
        cells[max(0, len(keys) - 1)] = (keys[-1][1] or none) if keys else total
        values = [totals[keys].get(p, 0) for p in periods]
        cells.extend(number(v) if v > 0 else "" for v in values)
        cells.append(number(sum(values)))
        yield ("total" if not keys else "last-level" if len(keys) == levels else "subtotal"), cells


def _report(db, access, pid, params, settings, where, args, *, requested, columns, csv, encoding, language, session):
    locale = anonymous_locale(caller_language(db, access.uid, settings), language)
    fields = custom_fields(db, access, pid, report=True)
    choices = {k: label(locale, key) for k, key in CRITERIA.items()}
    choices.update({k: field["name"] for k, (field, _) in fields.items()})
    criteria = [name for name in requested if name in choices][:3]
    if csv and not criteria:
        raise InvalidProjectQuery
    base = f"/projects/{pid}/time_entries" if pid else "/time_entries"
    filters = {k: v for k, v in params.items() if k not in ("project_id", "page", "offset", "limit")}
    parts = _home("Spent time report", session)
    parts.append(f'<a href="{base}?{escape(urlencode(filters, doseq=True))}">Details</a>')
    parts.append(f'<form method="get" class="filters" action="{base}/report">')
    if "f[]" in filters:
        parts.append(time_controls(db, access, pid, filters))
    elif "query_id" not in filters:
        for key in ("from", "to"):
            parts.append(f'<label>{key.title()}<input type="date" name="{key}" value="{escape(filters.get(key, ""))}"></label>')
        parts.append(time_controls(db, access, pid, filters))
    parts.append(retained_filters(filters, {"from", "to"}))
    parts.append(_select("columns", "Period", PERIODS, columns, blank="Default"))
    for index in range(3):
        selected = criteria[index] if index < len(criteria) else ""
        parts.append(_select("criteria[]", f"Group {index + 1}", choices, selected, blank="None"))
    parts.append('<button type="submit">Apply</button></form>')
    if not criteria:
        return page(parts + ["<p>Select one to three groups to compare spent time.</p>"])
    totals, periods, truncated = _aggregate(db, access, settings, language, locale, where, args, criteria, fields, columns)
    total = label(locale, "label_total_time")
    header = [choices[key] for key in criteria] + periods + [total]
    lines = partial(_lines, totals, periods, len(criteria), total, "[" + label(locale, "label_none") + "]")
    if csv:
        decimal = label(locale, "general_csv_decimal_separator")
        rows = lines(lambda n: f"{n:.2f}".replace(".", decimal))
        return csv_document(header, (cells for _, cells in rows), locale, encoding)
    if not totals:
        return page(parts + [f'<p class="nodata">{escape(label(locale, "label_no_data"))}</p>'])
    if truncated:
        parts.append('<p role="status">Only the first 100 periods are included in the totals and CSV. '
                     'Narrow the dates to see later entries.</p>')
    options = {**filters, "columns": columns, "criteria[]": criteria, "encoding": encoding or "UTF-8"}
    parts.append(f'<a href="{base}/report.csv?{escape(urlencode(options, doseq=True))}">CSV</a>')
    parts.append('<div class="time-table" role="region" tabindex="0" aria-label="Spent time report">'
                 '<table id="time-report"><thead><tr>')
    parts.extend(f'<th scope="col">{escape(name)}</th>' for name in header)
    parts.append("</tr></thead><tbody>")
    settings.update(db.execute("SELECT name,value FROM settings WHERE name='timespan_format'"))
    size = 0
    for kind, cells in lines(lambda n: _format(n, settings)):
        row = [f'<tr class="{kind}">']
        for i, cell in enumerate(cells):
            cls = "name" if i < len(criteria) else "hours"
            row.append(f'<td class="{cls}" data-label="{escape(header[i])}">{escape(cell)}</td>')
        rendered = "".join(row) + "</tr>"
        size += len(rendered.encode())
        if size > MAX_OUTPUT:
            raise ValueError("Excessive time report output")
        parts.append(rendered)
    return page(parts + ["</tbody></table></div>"])
