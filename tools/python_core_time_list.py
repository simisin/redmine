# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a permission-scoped time table for the HTML list and CSV export."""

import re
from datetime import date
from functools import partial
from urllib.parse import urlencode

import python_core_time_filters as custom
from python_core_filter_arrays import take_arrays
from python_core_issue_list import _parameters
from python_core_queries import TIME_CUSTOM_FIELD
from python_core_locale import anonymous_locale, caller_language, label
from python_core_projects import InvalidProjectQuery
from python_core_time_atom import feed
from python_core_time_columns import choices, csv_document, date_cells, detail_rows, field_values, list_defaults
from python_core_time_entries import DIRECT, PARAMS, read_time_entries, rounded_minutes
from python_core_time_html import listing
from python_core_time_policy import _format
from python_core_time_totals import summaries
from python_core_wiki_names import _titleize
from python_core_wiki_render import MAX_OUTPUT
from python_tracker_xml_route import _text
from python_trackers_route import _id


def time_list(path, route, query, language, credential, *, host, session=None, **modes):
    csv = route["suffix"] == ".csv"
    params = _parameters(query, fmt="csv" if csv else None, extra=DIRECT | {"offset", "group_by"},
                         dynamic=TIME_CUSTOM_FIELD,
                         array_options={"project_id", "page", "offset", "limit", "per_page", "sort", "group_by"})
    arrays = take_arrays(params)
    custom.strip_empty(params)
    filename = params.pop("query_name", "").strip()
    if len(filename) > 255 or filename and not filename.isprintable():
        raise InvalidProjectQuery
    columns = params.pop("c[]", None)
    options = {"encoding": params.pop("encoding", "").lower(), "separator": params.pop("field_separator", None)}
    if "per_page" in params:
        if "limit" in params:
            raise InvalidProjectQuery
        params["limit"] = params.pop("per_page")
    if params.get("group_by") == "":
        del params["group_by"]
    if params.pop("set_filter", "1") != "1" or params.keys() - PARAMS - {"group_by"} - custom.names(params):
        raise InvalidProjectQuery
    if "query_id" in params and columns:
        raise InvalidProjectQuery
    if route["suffix"] == ".atom":
        target = f"/projects/{route['key']}/time_entries" if route["key"] else "/time_entries"
        origin = "https://" + host.decode("ascii")
        return read_time_entries(path, route, urlencode(params).encode(), False, language, credential,
                                 report=partial(feed, origin, target, language), session=session, browser_arrays=arrays)
    render = partial(_table, language=language, csv=csv, options=options, filename=filename,
                     columns=columns, modes=dict(modes, session=session))
    return read_time_entries(path, route, urlencode(params).encode(), False, language, credential,
                             render_list=render, session=session, browser_arrays=arrays)


def _parents(db, access, rows):
    ids = {r["parent_id"] for r in rows if r["visible"] and r["parent_id"]}
    if not ids:
        return {}
    visible, scope = access.visible()
    marks = ",".join("?" for _ in ids)
    return {iid: f"{tracker} #{iid}: {subject}" for iid, tracker, subject in db.execute(f"""
        SELECT i.id,tr.name,i.subject FROM issues i JOIN trackers tr ON tr.id=i.tracker_id
        WHERE i.id IN ({marks}) AND {visible}
    """, (*ids, *scope))}


def _cells(db, access, rows, settings, language, locale, selected, fields, csv):
    resolve = access.resolve_names(db, settings, language)
    people = resolve({_id(row[key]) for row in rows for key in selected.keys() & {"user", "author"} if row[key]})
    parents = _parents(db, access, rows) if "issue.parent" in selected else {}
    custom = {key: field_values(db, access, rows, *fields[key]) for key in selected if key in fields}
    decimal = label(locale, "general_csv_decimal_separator")
    day, moment = date_cells(db, access.uid, settings, locale)

    def cell(row, key):
        if key in custom:
            value = custom[key].get(row["id"], "")
            if value and fields[key][0]["field_format"] == "bool":
                return label(locale, "general_text_Yes" if value == "1" else "general_text_No")
            if value and fields[key][0]["field_format"] == "date":
                return day(value)
            return value
        if key == "spent_on":
            return day(row[key])
        if key == "created_on":
            return moment(row[key])
        if key == "tweek":
            return str(date.fromisoformat(row["spent_on"]).isocalendar().week)
        if key in ("user", "author"):
            return people[row[key]]["name"] if row[key] else ""
        if key == "project":
            return row["project_name"]
        if key == "activity":
            return row["entry_activity"] or ""
        if key == "hours":
            if csv:
                return f'{rounded_minutes(row["hours"]) / 60:.2f}'.replace(".", decimal)
            return _format(row[key], settings)
        if key == "comments":
            return _text(row[key]) or ""
        if not row["issue"]:
            return ""
        if key == "issue":
            number = f'#{row["issue"]}'
            return f'{row["tracker_name"]} {number}: {row["subject"]}' if row["visible"] else number
        if not row["visible"]:
            return ""
        if key == "issue.parent":
            return parents.get(row["parent_id"], "")
        attribute = key.removeprefix("issue.").removeprefix("fixed_")
        return row[attribute + "_name"] or ""

    size = 0
    for row in rows:
        values = [cell(row, key) for key in selected]
        size += sum(len(value) for value in values)
        if size > MAX_OUTPUT:
            raise ValueError("Excessive time table output")
        yield _id(row["id"]), values


def _table(db, access, pid, params, settings, where, args, order, metadata, *,
           language, csv, options, filename, columns, modes):
    if columns:
        params["c[]"] = columns
    locale = anonymous_locale(caller_language(db, access.uid, settings), language)
    settings.update(db.execute("SELECT name,value FROM settings WHERE name IN ('time_format','timespan_format')"))
    lists = list_defaults(db)
    available, selected, fields, _ = choices(db, access, pid, params, locale, lists=lists)
    saved = None
    if "query_id" in params:
        saved = db.execute("SELECT * FROM queries WHERE id=? AND type='TimeEntryQuery'", (params["query_id"],)).fetchone()
    group = None
    if not csv:
        group = saved["group_by"] if saved else params.get("group_by")
    rows = detail_rows(db, access, where, args, order, None if csv else metadata, group)
    display = selected if not group or group in selected else {**selected, group: available[group]}
    cells = _cells(db, access, rows, settings, language, locale, display, fields, csv)
    if csv:
        title = filename or (saved["name"] if saved else "")
        stem = re.sub(r"[^\w-]+", "_", _titleize(title).lower()).strip("_") or "timelog"
        return csv_document(selected.values(), (values for _, values in cells), locale,
                            filename=stem + ".csv", **options)
    metadata["summary"], subtotals = summaries(db, access, fields, saved, settings, where, args, group,
                                                rows, metadata["hours"], lists)
    items = dict(cells)
    headings = {}
    if group:
        previous = object()
        index = list(display).index(group)
        for row in rows:
            tid = row["id"]
            if previous != row["group_id"]:
                previous = row["group_id"]
                name = items[tid][index] or "[" + label(locale, "label_none") + "]"
                headings[tid] = (name, row["group_count"], subtotals[row["group_id"]])
            if group not in selected:
                items[tid].pop()
    return listing(db, access, pid, items, params, metadata, available, selected, saved, headings, **modes)
