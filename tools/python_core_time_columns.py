# SPDX-License-Identifier: GPL-2.0-or-later
"""Visibility-aware time entry columns shared by lists, reports and exports."""

import re
from collections import defaultdict
from datetime import datetime
from functools import lru_cache

from python_catalog import MAX_VALUES
from python_core_issue_columns import _preferences
from python_core_issue_export import _csv_field
from python_core_issue_includes import _rows
from python_core_locale import format_date, label
from python_core_projects import ISSUE_FIELD_SCOPE, InvalidProjectQuery, timestamp
from python_core_time_entries import BASE, GROUPS
from python_core_wiki import user_zone
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT
from python_tracker_xml_route import _text

OWNERS = {
    "IssueCustomField": ("Issue", "issue"), "TimeEntryCustomField": ("TimeEntry", "id"),
    "ProjectCustomField": ("Project", "project"), "TimeEntryActivityCustomField": ("Enumeration", "activity_id"),
}
ENCODINGS = {"utf-8", "cp932", "cp949", "gb18030", "big5", "windows-874",
             "iso-8859-1", "iso-8859-2", "iso-8859-8", "iso-8859-9", "iso-8859-13", "iso-8859-15"}


def custom_fields(db, access, pid, *, report=False):
    projects = {pid} if pid else access.show_hours
    roles = {r["id"] for project in projects for r in access.roles[project]}
    grants = defaultdict(set)
    for fid, role in _rows(db, "SELECT custom_field_id,role_id FROM custom_fields_roles", (), MAX_VALUES):
        grants[fid].add(role)
    fields = {}
    for field in _rows(db, """
        SELECT id,name,type,field_format,visible,multiple FROM custom_fields f
        WHERE field_format IN ('string','text','int','float','date','list','bool')
          AND (type!='IssueCustomField' OR is_for_all=TRUE OR EXISTS (
              SELECT 1 FROM custom_fields_projects cp WHERE cp.custom_field_id=f.id AND cp.project_id=?))
        ORDER BY position,id
    """, (pid,)):
        fid = field["id"]
        if report and (field["multiple"] or field["field_format"] not in ("list", "bool")):
            continue
        if not report and field["type"] == "TimeEntryActivityCustomField":
            continue
        allowed = None if field["visible"] or access.admin else grants[fid]
        if field["type"] in OWNERS and (allowed is None or roles & allowed):
            prefix = "" if report else {"IssueCustomField": "issue.", "ProjectCustomField": "project."}.get(field["type"], "")
            fields[f"{prefix}cf_{fid}"] = (field, allowed)
    return fields


def field_values(db, access, rows, field, allowed):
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
    values = defaultdict(list)
    for owner, value in _rows(db, f"""
        SELECT customized_id,value FROM custom_values
        WHERE customized_type=? AND custom_field_id=? AND customized_id IN ({marks}) ORDER BY id
    """, (model, field["id"], *ids), MAX_VALUES):
        if owner in values and not field["multiple"]:
            raise ValueError("Ambiguous time report field")
        values[owner].append(_text(value) or "")
    return {tid: ", ".join(sorted(values[owner])) for tid, owner in targets.items()}


def detail_rows(db, access, where, args, order, page=None, group=None):
    visible, scope = access.visible()
    # Window aggregates count the whole group before LIMIT and OFFSET.
    summary = ""
    if group:
        partition = GROUPS[group]
        summary = (f", {partition} AS group_id, count(*) OVER (PARTITION BY {partition}) AS group_count,"
                   f" sum(t.hours) OVER (PARTITION BY {partition}) AS group_hours")
    statement = f"""
        SELECT t.id,t.spent_on,t.hours,t.author_id AS author,t.user_id AS user,t.project_id AS project,
               p.name AS project_name,p.identifier AS project_key,
               t.created_on,t.comments,i.parent_id,a.name AS entry_activity,t.activity_id,
               coalesce(a.parent_id,a.id) AS activity,coalesce(parent.name,a.name) AS activity_name,
               i.id AS issue,i.subject,i.tracker_id AS tracker,tr.name AS tracker_name,
               i.status_id AS status,s.name AS status_name,i.category_id AS category,c.name AS category_name,
               i.fixed_version_id AS version,v.name AS version_name,({visible}) AS visible {summary}
    """ + BASE + """
        LEFT JOIN enumerations parent ON parent.id=a.parent_id AND parent.type='TimeEntryActivity'
        LEFT JOIN trackers tr ON tr.id=i.tracker_id LEFT JOIN issue_statuses s ON s.id=i.status_id
        LEFT JOIN issue_categories c ON c.id=i.category_id LEFT JOIN versions v ON v.id=i.fixed_version_id
    """ + where + " ORDER BY " + order
    if page is None:
        return _rows(db, statement, (*scope, *args), MAX_VALUES)
    return db.execute(statement + " LIMIT ? OFFSET ?", (*scope, *args, page["limit"], page["offset"])).fetchall()


def date_cells(db, uid, settings, locale):
    """Share cached local dates and lazily resolve the clock for timestamp columns."""
    @lru_cache(maxsize=MAX_VALUES)
    def day(raw):
        return format_date(db, locale, raw)

    @lru_cache(maxsize=1)
    def options():
        clock = settings.get("time_format") or label(locale, "time", indent=6)
        if not re.fullmatch(r"(?:%[HIMSp]|[ .:]){1,24}", clock):
            raise ValueError("Unsupported time format")
        return user_zone(db, uid), clock

    def moment(raw):
        zone, clock = options()
        local = datetime.fromisoformat(timestamp(raw)).astimezone(zone)
        return day(local.date().isoformat()) + " " + local.strftime(clock)

    return day, moment


class CSVTooLarge(ValueError):
    """The complete export would exceed the response budget."""


def csv_document(header, rows, locale, encoding, *, filename="timelog.csv", separator=None):
    encoding = encoding or label(locale, "general_csv_encoding").lower()
    if encoding not in ENCODINGS:
        raise InvalidProjectQuery
    codec = {"utf-8": "utf-8-sig", "windows-874": "cp874"}.get(encoding, encoding)
    separator = separator or label(locale, "general_csv_separator")
    if separator not in (",", ";", "."):
        separator = ","

    def line(cells):
        return separator.join("" if cell is None else _csv_field(cell, separator) for cell in cells) + "\n"

    output = bytearray(line(header).encode(codec, errors="replace"))
    if len(output) > MAX_OUTPUT:
        raise CSVTooLarge
    row_codec = "utf-8" if codec == "utf-8-sig" else codec
    for cells in rows:
        output.extend(line(cells).encode(row_codec, errors="replace"))
        if len(output) > MAX_OUTPUT:
            raise CSVTooLarge
    return WikiDocument(bytes(output), "csv", filename)



COLUMN_KEYS = {
    "project": "field_project", "spent_on": "field_spent_on", "created_on": "field_created_on",
    "tweek": "label_week", "author": "field_author", "user": "field_user", "activity": "field_activity",
    "issue": "field_issue", "issue.tracker": "field_tracker", "issue.parent": "field_parent_issue",
    "issue.status": "field_status", "issue.category": "field_category", "issue.fixed_version": "field_fixed_version",
    "comments": "field_comments", "hours": "field_hours",
}
DEFAULT_COLUMNS = ["spent_on", "user", "activity", "issue", "comments", "hours"]


def read_lists(raw):
    """Read literal Rails list names, including symbol keys and blank hidden controls."""
    header, *lines = _text(raw, required=True).splitlines()
    if header.rstrip() != "---" or not lines:
        raise ValueError("Invalid time entry defaults")
    groups = {}
    current = None
    pending = False
    for line in lines:
        if match := re.fullmatch(r":?(column_names|totalable_names):( \[\])?", line):
            key = match[1]
            if pending or key in groups:
                raise ValueError("Ambiguous time entry defaults")
            groups[key] = []
            current = None if match[2] else key
            pending = current is not None
        elif current and (match := re.fullmatch(r" *- :?([a-z][a-z0-9_.]*)", line)):
            pending = False
            groups[current].append(match[1])
        elif not current or line.strip() not in ("- ''", '- ""'):
            raise ValueError("Unsupported time entry defaults")
        else:
            pending = False
    if pending:
        raise ValueError("Missing time entry list")
    return groups


def list_defaults(db):
    rows = db.execute("SELECT value FROM settings WHERE name='time_entry_list_defaults' LIMIT 2").fetchall()
    if len(rows) > 1:
        raise ValueError("Ambiguous time entry settings")
    return read_lists(rows[0][0]) if rows and rows[0][0] else {}


def _defaults(lists, pid):
    names = lists.get("column_names") or DEFAULT_COLUMNS
    return names if pid else list(dict.fromkeys(["project", *names]))


def choices(db, access, pid, params, locale="en", *, lists=None):
    if lists is None:
        lists = list_defaults(db)
    fields = custom_fields(db, access, pid)
    available = {k: label(locale, key) for k, key in COLUMN_KEYS.items()}
    available.update({key: _text(field["name"], required=True) for key, (field, _) in fields.items()})
    defaults = {k: available[k] for k in _defaults(lists, pid) if k in available}
    selected = params.get("c[]")
    if selected:
        if set(selected) - available.keys() - {"all_inline"}:
            raise InvalidProjectQuery
        if "all_inline" in selected:
            selected = list(available)
    elif "query_id" in params:
        # The time scope has already authorized this record in the same snapshot.
        row = db.execute("SELECT column_names FROM queries WHERE id=? AND type='TimeEntryQuery'",
                         (params["query_id"],)).fetchone()
        selected = _preferences(row[0])
    result = {key: available[key] for key in selected if key in available} if selected else defaults
    if not result:
        raise ValueError("No supported time entry columns")
    return available, result, fields, list(result) == list(defaults)
