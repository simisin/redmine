# SPDX-License-Identifier: GPL-2.0-or-later
"""Group the caller's filtered, unpaginated time entries for HTML and CSV."""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from functools import partial
from html import escape
from urllib.parse import parse_qsl, urlencode

from python_catalog import MAX_VALUES
from python_core_issue_export import _csv_field
from python_core_issue_includes import _rows
from python_core_locale import anonymous_locale, caller_language, label
from python_core_projects import ISSUE_FIELD_SCOPE, InvalidProjectQuery
from python_core_time_entries import BASE, read_time_entries
from python_core_time_html import _hidden, _home, _select, page
from python_core_time_policy import _format, local_day
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT
from python_core_writes import unique_fields

CRITERIA = {
    "project": "label_project", "status": "field_status", "version": "label_version",
    "category": "field_category", "user": "label_user", "tracker": "label_tracker",
    "activity": "field_activity", "issue": "label_issue",
}
OWNERS = {
    "IssueCustomField": ("Issue", "issue"), "TimeEntryCustomField": ("TimeEntry", "id"),
    "ProjectCustomField": ("Project", "project"), "TimeEntryActivityCustomField": ("Enumeration", "activity_id"),
}
PERIODS = {"year": "Year", "month": "Month", "week": "Week", "day": "Day"}
ENCODINGS = {"utf-8", "cp932", "cp949", "gb18030", "big5", "windows-874",
             "iso-8859-1", "iso-8859-2", "iso-8859-8", "iso-8859-9", "iso-8859-13", "iso-8859-15"}


def time_report(path, route, query, language, credential):
    if len(query) > 8192:
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl(query.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=32, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    criteria = list(dict.fromkeys(v for k, v in pairs if k == "criteria[]" and v))
    filters = unique_fields([(k, v) for k, v in pairs if k != "criteria[]"])
    columns = filters.pop("columns", "month")
    encoding = filters.pop("encoding", "").lower()
    if encoding and encoding not in ENCODINGS or filters.pop("set_filter", "1") != "1":
        raise InvalidProjectQuery
    render = partial(_report, requested=criteria, columns=columns if columns in PERIODS else "month",
                     csv=route["suffix"].endswith(".csv"), encoding=encoding, language=language)
    return read_time_entries(path, route, urlencode(filters).encode(), False, language, credential, report=render)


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


def _custom_fields(db, access, pid):
    projects = {pid} if pid else access.show_hours
    roles = {r["id"] for project in projects for r in access.roles[project]}
    grants = defaultdict(set)
    for fid, role in _rows(db, "SELECT custom_field_id,role_id FROM custom_fields_roles", (), MAX_VALUES):
        grants[fid].add(role)
    fields = {}
    for field in _rows(db, """
        SELECT id,name,type,field_format,visible FROM custom_fields f
        WHERE field_format IN ('list','bool') AND multiple=0
          AND (type!='IssueCustomField' OR is_for_all=1 OR EXISTS (
              SELECT 1 FROM custom_fields_projects cp WHERE cp.custom_field_id=f.id AND cp.project_id=?))
        ORDER BY position,id
    """, (pid,)):
        fid = field["id"]
        allowed = None if field["visible"] or access.admin else grants[fid]
        if field["type"] in OWNERS and (allowed is None or roles & allowed):
            fields[f"cf_{fid}"] = (field, allowed)
    return fields


def _values(db, access, rows, field, allowed):
    model, key = OWNERS[field["type"]]
    targets = {}
    for row in rows:
        if not row[key] or model == "Issue" and not row["visible"]:
            continue
        if allowed is not None and not any(r["id"] in allowed for r in access.roles[row["project"]]):
            continue
        targets[row["id"]] = row[key]
    if not targets:
        return {}
    ids = set(targets.values())
    marks = ",".join("?" for _ in ids)
    if model == "Issue":
        scoped = "SELECT i.id " + ISSUE_FIELD_SCOPE + f" AND f.id=? AND i.id IN ({marks})"
        ids = {row[0] for row in db.execute(scoped, (field["id"], *ids))}
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
    values = {}
    for owner, value in _rows(db, f"""
        SELECT customized_id,value FROM custom_values
        WHERE customized_type=? AND custom_field_id=? AND customized_id IN ({marks})
    """, (model, field["id"], *ids), MAX_VALUES):
        if owner in values:
            raise ValueError("Ambiguous time report field")
        values[owner] = value
    return {tid: values.get(owner) for tid, owner in targets.items()}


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
    visible, scope = access.visible()
    rows = _rows(db, f"""
        SELECT t.id,t.spent_on,t.hours,t.user_id AS user,t.project_id AS project,p.name AS project_name,
               t.activity_id,coalesce(a.parent_id,a.id) AS activity,coalesce(parent.name,a.name) AS activity_name,
               i.id AS issue,i.subject,i.tracker_id AS tracker,tr.name AS tracker_name,
               i.status_id AS status,s.name AS status_name,i.category_id AS category,c.name AS category_name,
               i.fixed_version_id AS version,v.name AS version_name,({visible}) AS visible
    """ + BASE + """
        LEFT JOIN enumerations parent ON parent.id=a.parent_id AND parent.type='TimeEntryActivity'
        LEFT JOIN trackers tr ON tr.id=i.tracker_id LEFT JOIN issue_statuses s ON s.id=i.status_id
        LEFT JOIN issue_categories c ON c.id=i.category_id LEFT JOIN versions v ON v.id=i.fixed_version_id
    """ + where + " ORDER BY t.id", (*scope, *args), MAX_VALUES)
    people = {}
    if "user" in criteria:
        people = access.resolve_names(db, settings, language)({row["user"] for row in rows})
    custom = {key: (fields[key][0]["field_format"], _values(db, access, rows, *fields[key]))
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


def _csv(header, lines, locale, encoding):
    encoding = encoding or label(locale, "general_csv_encoding").lower()
    if encoding not in ENCODINGS:
        raise InvalidProjectQuery
    codec = {"utf-8": "utf-8-sig", "windows-874": "cp874"}.get(encoding, encoding)
    separator = label(locale, "general_csv_separator")
    if separator not in (",", ";", "."):
        separator = ","
    decimal = label(locale, "general_csv_decimal_separator")

    def line(cells):
        return separator.join(_csv_field(cell, separator) for cell in cells) + "\n"

    output = bytearray(line(header).encode(codec, errors="replace"))
    row_codec = "utf-8" if codec == "utf-8-sig" else codec
    for _, cells in lines(lambda n: f"{n:.2f}".replace(".", decimal)):
        output.extend(line(cells).encode(row_codec, errors="replace"))
        if len(output) > MAX_OUTPUT:
            raise ValueError("Excessive time report output")
    return WikiDocument(bytes(output), "csv", "timelog.csv")


def _report(db, access, pid, params, settings, where, args, *, requested, columns, csv, encoding, language):
    locale = anonymous_locale(caller_language(db, access.uid, settings), language)
    fields = _custom_fields(db, access, pid)
    choices = {k: label(locale, key) for k, key in CRITERIA.items()}
    choices.update({k: field["name"] for k, (field, _) in fields.items()})
    criteria = [name for name in requested if name in choices][:3]
    if csv and not criteria:
        raise InvalidProjectQuery
    base = f"/projects/{pid}/time_entries" if pid else "/time_entries"
    filters = {k: v for k, v in params.items() if k not in ("project_id", "page", "offset", "limit")}
    parts = _home("Spent time report")
    parts.append(f'<a href="{base}?{escape(urlencode(filters))}">Details</a>')
    parts.append(f'<form method="get" class="filters" action="{base}/report">')
    if "query_id" not in filters:
        for key in ("from", "to"):
            parts.append(f'<label>{key.title()}<input type="date" name="{key}" value="{escape(filters.get(key, ""))}"></label>')
    parts.extend(_hidden(k, v) for k, v in filters.items() if k not in ("from", "to"))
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
        return _csv(header, lines, locale, encoding)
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
