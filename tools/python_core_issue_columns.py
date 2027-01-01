# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve Rails issue list preferences and render authorized table cells."""

import re
from collections import defaultdict
from dataclasses import dataclass
from html import escape

import python_core_issue_text_columns as text_columns
from python_catalog import MAX_BODY, MAX_VALUES, _boolean, custom_field
from python_core_issue_file_display import IssueFile, file_values
from python_core_issue_includes import MAX_ISSUE_PROSE, _rows, issue_prose, relations_for
from python_core_issue_links import OTHER, RELATION_LABELS
from python_core_issue_moves import allowed, editable
from python_core_issue_order import GROUPS, TIMESTAMPS, day, private_allowed
from python_core_issue_policy import CORE_FIELDS
from python_core_issues import (
    BASE, LINKS, LIST_COLUMNS, _hours, _issue_settings, _marks, descendant_estimates, done_ratio, spent_by_issue,
)
from python_core_linked_fields import RECORDS, record_join
from python_core_projects import InvalidProjectQuery, timestamp
from python_core_ranges import QueryDates
from python_core_text import journal_scope
from python_tracker_xml_route import _text
from python_trackers_route import _id
from python_versions_route import _date

DEFAULT = ("tracker", "status", "priority", "subject", "assigned_to", "updated_on")
RELATED_DEFAULT = ("status", "assigned_to", "start_date", "due_date", "done_ratio")
BLOCK_COLUMNS = {"description": "Description", "last_notes": "Last notes"}
TIME_COLUMNS = {"spent_hours": "Spent hours", "total_spent_hours": "Total spent hours"}
PRIVATE_COLUMN = {"is_private": "Private"}
LABELS = {
    "parent": "Parent task", "parent.subject": "Parent task subject", "total_estimated_hours": "Total estimated hours",
    "last_updated_by": "Last updated by", "watcher_users": "Watchers",
    "project": "Project", "tracker": "Tracker", "status": "Status", "priority": "Priority",
    "subject": "Subject", "author": "Author", "assigned_to": "Assignee", "updated_on": "Updated",
    "category": "Category", "fixed_version": "Target version", "start_date": "Start date",
    "due_date": "Due date", "estimated_hours": "Estimated hours", "done_ratio": "Progress",
    "estimated_remaining_hours": "Estimated remaining hours",
    "created_on": "Created", "closed_on": "Closed", "attachments": "Files", "relations": "Related issues",
}


def _preferences(raw):
    """Accept only plain field names and Ruby symbols from a serialized array."""
    raw = _text(raw)
    if not raw or raw.strip() == "--- []":
        return []
    header, *lines = raw.splitlines()
    if header.rstrip() != "---":
        raise ValueError("Invalid column preferences")
    fields = []
    for line in lines:
        match = re.fullmatch(r"- :?([a-z][a-z0-9_.]*)", line.rstrip())
        if not match:
            raise ValueError("Unsupported column preference")
        fields.append(match[1])
    return fields


def block_columns(custom):
    return BLOCK_COLUMNS.keys() | {name for name, (field, _) in custom.items()
                                   if field["options"] and field["options"].get("full_width_layout") == "1"}


def _selection(db, pid, params, available, custom):
    fields = params.get("c[]")
    if fields is None:
        if "query_id" in params:
            # The caller has already authorized this query in the same snapshot.
            row = db.execute("SELECT column_names FROM queries WHERE id=?", (params["query_id"],)).fetchone()
            fields = _preferences(row[0])
        if not fields:
            row = db.execute("SELECT value FROM settings WHERE name='issue_list_default_columns'").fetchone()
            fields = _preferences(row[0]) if row else DEFAULT
            if pid is None:
                fields = ["project", *fields]
    elif any(name not in available and name not in ("id", "all_inline") for name in fields):
        raise InvalidProjectQuery
    if "all_inline" in fields:
        blocks = block_columns(custom)
        fields = [name for name in available if name not in blocks] + list(fields)
    return {name: available[name] for name in fields if name in available}


def _tracker_choices(db, access, pid):
    projects = set(access.trackers)
    if pid:
        projects = {row[0] for row in _rows(db, f"""
            SELECT p.id FROM projects p JOIN projects root ON root.id=?
            WHERE p.id IN ({_marks(projects)}) AND p.lft>=root.lft AND p.rgt<=root.rgt
        """, (pid, *projects))}
    rows = _rows(db, f"""
        SELECT pt.project_id,t.id,t.name,t.fields_bits FROM projects_trackers pt
        JOIN trackers t ON t.id=pt.tracker_id WHERE pt.project_id IN ({_marks(projects)})
        ORDER BY t.position,t.id
    """, tuple(projects), MAX_VALUES)
    trackers, pairs = {}, set()
    disabled = None
    for project, tid, name, bits in rows:
        if not any(ids is None or tid in ids for ids in access.trackers[project].values()):
            continue
        pairs.add((project, tid))
        trackers[str(_id(tid))] = _text(name, required=True)
        disabled = (bits or 0) if disabled is None else disabled & (bits or 0)
    hidden = {name.removesuffix("_id") for i, name in enumerate(CORE_FIELDS) if (disabled or 0) & (1 << i)}
    if "estimated_hours" in hidden:
        hidden.update(("estimated_remaining_hours", "total_estimated_hours"))
    return trackers, pairs, hidden


def _assignments(db, sql, ids):
    result = defaultdict(set)
    for field, value in _rows(db, sql + f" WHERE custom_field_id IN ({_marks(ids)})", tuple(ids), MAX_VALUES):
        result[field].add(value)
    return result


CUSTOM_COLUMN_SQL = """(field_format IN ('string','list','int','float','date','bool','user','version','enumeration')
    OR (field_format IN ('attachment','progressbar','text','link') AND multiple=FALSE))"""


def _custom_columns(db, access, pairs):
    # Read each association once. Joining all three multiplies the result by every role and project.
    fields = _rows(db, f"""
        SELECT id,name,visible,is_for_all,multiple,field_format,format_store FROM custom_fields
        WHERE type='IssueCustomField' AND {CUSTOM_COLUMN_SQL}
        ORDER BY position,id
    """, ())
    if not fields or not pairs:
        return {}
    ids = [_id(field["id"]) for field in fields]
    trackers = _assignments(db, "SELECT custom_field_id,tracker_id FROM custom_fields_trackers", ids)
    projects = _assignments(db, "SELECT custom_field_id,project_id FROM custom_fields_projects", ids)
    roles = _assignments(db, "SELECT custom_field_id,role_id FROM custom_fields_roles", ids)
    grants = {p: {r["id"] for r in access.roles[p]} for p in {pid for pid, _ in pairs}}
    columns = {}
    for field in fields:
        fid = field["id"]
        allowed = {pair for pair in pairs
                   if pair[1] in trackers[fid] and (field["is_for_all"] == 1 or pair[0] in projects[fid])
                   and (field["visible"] == 1 or access.admin or roles[fid] & grants[pair[0]])}
        if allowed:
            columns[f"cf_{fid}"] = (dict(field, options=text_columns.options(field)), allowed)
    return columns


def optional_columns(db, access, projects):
    columns = {}
    if access.show_hours.intersection(projects):
        columns.update(TIME_COLUMNS)
    if private_allowed(db, access):
        columns.update(PRIVATE_COLUMN)
    return columns


def choices(db, access, pid, params):
    trackers, pairs, hidden = _tracker_choices(db, access, pid)
    available = {key: label for key, label in LABELS.items() if key not in hidden}
    available.update(optional_columns(db, access, {pid} if pid else access.trackers))
    custom = _custom_columns(db, access, pairs)
    available.update({name: _text(field["name"], required=True) for name, (field, _) in custom.items()})
    available.update({key: label for key, label in BLOCK_COLUMNS.items() if key not in hidden})
    selected = _selection(db, pid, params, available, custom)
    return trackers, available, selected, custom


def _history(db, access, selected, extras, users):
    # Rails picks the greatest visible journal ID separately for each field.
    args = []
    fields = []
    if "last_updated_by" in selected:
        scope = journal_scope(access.roles, args, access.caller)
        fields.append(f"(SELECT j.user_id {scope} ORDER BY j.id DESC LIMIT 1) AS last_updated_by")
    if "last_notes" in selected:
        scope = journal_scope(access.roles, args, access.caller)
        fields.append(f"(SELECT substr(j.notes,1,{MAX_ISSUE_PROSE + 1}) {scope} "
                      "AND j.notes<>'' ORDER BY j.id DESC LIMIT 1) AS last_notes")
    if "description" in selected:
        fields.append(f"substr(i.description,1,{MAX_ISSUE_PROSE + 1}) AS description")
    if not fields or not extras:
        return
    sql = f"SELECT i.id,{','.join(fields)} FROM issues i WHERE i.id IN ({_marks(extras)})"
    prose = BLOCK_COLUMNS.keys() & selected
    for row in _rows(db, sql, (*args, *extras), MAX_VALUES):
        extra = extras[row["id"]]
        if "last_updated_by" in selected and row["last_updated_by"] is not None:
            extra["last_updated_by"] = uid = _id(row["last_updated_by"])
            users.add(uid)
        for key in prose:
            extra[key] = issue_prose(row[key], True)


def _watcher_ids(db, access, rows):
    visible = [row["id"] for row in rows if access.permits(row["project_id"], "view_issue_watchers")]
    if not visible:
        return {}
    watchers = defaultdict(list)
    for iid, uid in _rows(db, f"""
        SELECT w.watchable_id,u.id FROM users u JOIN watchers w ON w.user_id=u.id
        WHERE w.watchable_type='Issue' AND w.watchable_id IN ({_marks(visible)})
        ORDER BY w.watchable_id,w.id
    """, tuple(visible), MAX_VALUES):
        watchers[iid].append(_id(uid))
    return watchers


def _parents(db, access, rows, extras):
    ids = {_id(row["parent_id"]) for row in rows if row["parent_id"] is not None}
    if not ids:
        return
    visible, args = access.visible()
    parents = {iid: (tracker, subject) for iid, tracker, subject in db.execute(f"""
        SELECT i.id,tr.name,i.subject FROM issues i JOIN trackers tr ON tr.id=i.tracker_id
        WHERE i.id IN ({_marks(ids)}) AND {visible}
    """, (*ids, *args))}
    for row in rows:
        if parent := parents.get(row["parent_id"]):
            tracker, subject = parent
            extra = extras[row["id"]]
            extra["parent_tracker"] = _text(tracker, required=True)
            extra["parent.subject"] = _text(subject, required=True)


@dataclass(frozen=True)
class RecordLabels:
    ids: tuple[int, ...]
    text: str


@dataclass(frozen=True)
class Progress:
    percent: int


def _record_labels(db, access, links, resolve, extras):
    """Read only the permitted links from the current page, in stored value order."""
    for kind, requested in links.items():
        args = list(requested)
        joins, scope, _, identifier = record_join(db, access, kind, "i.project_id", args)
        label = {"user": "NULL", "version": "v.name", "enumeration": "e.name"}[kind]
        rows = _rows(db, f"""
            SELECT link.id,{identifier},{label} FROM custom_values link
            JOIN issues i ON i.id=link.customized_id {joins}
            WHERE link.id IN ({_marks(requested)}) AND ({scope}) ORDER BY link.id
        """, tuple(args), MAX_VALUES)
        users = resolve({_id(row[1]) for row in rows}) if kind == "user" else {}
        values = defaultdict(list)
        for vid, key, title in rows:
            text = users[key]["name"] if kind == "user" else _text(title, required=True)
            values[requested[vid]].append((_id(key), text))
        for (iid, name), records in values.items():
            extras[iid][name] = RecordLabels(tuple(key for key, _ in records), ", ".join(text for _, text in records))


def _extras(db, access, rows, selected, resolve, custom):
    users = {_id(r[key + "_id"]) for r in rows for key in ("assigned_to", "author")
             if key in selected and r[key + "_id"]}
    extras = {r["id"]: {} for r in rows}
    if "parent" in selected or "parent.subject" in selected:
        _parents(db, access, rows, extras)
    _history(db, access, selected, extras, users)
    watchers = _watcher_ids(db, access, rows) if "watcher_users" in selected else {}
    users.update(uid for ids in watchers.values() for uid in ids)
    people = resolve(users)
    for iid, ids in watchers.items():
        extras[iid]["watcher_users"] = tuple(people[uid]["name"] for uid in ids)
    if "relations" in selected and extras:
        for iid, entries in relations_for(db, access, list(extras)).items():
            extras[iid]["relations"] = entries
    if "attachments" in selected:
        for iid, aid, name in _rows(db, f"""
            SELECT container_id,id,filename FROM attachments WHERE container_type='Issue'
            AND container_id IN ({_marks(extras)}) ORDER BY created_on,id
        """, tuple(extras), MAX_VALUES):
            extras[iid].setdefault("attachments", []).append(IssueFile(aid, name))
    if "total_estimated_hours" in selected:
        estimates = descendant_estimates(db, rows, access)
        for row in rows:
            extras[row["id"]]["total_estimated_hours"] = estimates.get(row["id"], row["estimated_hours"])
    if TIME_COLUMNS.keys() & selected:
        times = spent_by_issue(db, rows, access, descendants="total_spent_hours" in selected)
        for row in rows:
            if row["project_id"] in access.show_hours:
                direct, total = times.get(row["id"], (0.0, 0.0))
                extras[row["id"]].update(spent_hours=direct, total_spent_hours=total)
    ids = {custom[name][0]["id"]: name for name in selected if name in custom}
    if ids:
        pairs = {r["id"]: (r["project_id"], r["tracker_id"]) for r in rows}
        values = defaultdict(list)
        links = defaultdict(dict)
        remaining = MAX_BODY
        for vid, iid, fid, value in _rows(db, f"""
            SELECT id,customized_id,custom_field_id,substr(value,1,{MAX_ISSUE_PROSE + 1})
            FROM custom_values WHERE customized_type='Issue'
            AND customized_id IN ({_marks(extras)}) AND custom_field_id IN ({_marks(ids)}) ORDER BY id
        """, (*extras, *ids), MAX_VALUES):
            name = ids[fid]
            if pairs[iid] in custom[name][1]:
                kind = custom[name][0]["field_format"]
                value = issue_prose(value, kind == "text")
                if kind == "text" and value:
                    remaining -= len(value.encode())
                    if remaining < 0:
                        raise ValueError("Excessive issue field text")
                values[iid, name].append(value)
                if kind in RECORDS and value:
                    links[kind][_id(vid)] = (iid, name)
        requested = {}
        for (iid, name), entries in values.items():
            field = custom[name][0]
            value = custom_field(field, entries)["value"]
            kind = field["field_format"]
            if kind in RECORDS:
                continue
            if (kind in text_columns.FORMATS and field["options"] is not None
                    and isinstance(value, str) and value.strip()):
                extras[iid][name] = text_columns.TextValue(value, kind, field["options"])
            elif (kind in text_columns.SCALARS and field["options"] is not None and value
                  and (kind == "list" or not field["multiple"])):
                extras[iid][name] = text_columns.scalar_value(kind, value, field["options"])
            elif kind == "progressbar" and value:
                extras[iid][name] = Progress(max(0, min(100, int(value))))
            elif kind == "attachment":
                if value:
                    requested[iid, field["id"]] = value
            else:
                extras[iid][name] = ", ".join(value) if isinstance(value, list) else value
        _record_labels(db, access, links, resolve, extras)
        for (iid, fid), file in file_values(db, requested).items():
            extras[iid][ids[fid]] = [file]
    return people, extras


def _relations(iid, entries, *, links):
    parts = []
    for relation in entries:
        outgoing = relation["issue_id"] == iid
        peer = relation["issue_to_id"] if outgoing else relation["issue_id"]
        kind = relation["relation_type"]
        label = RELATION_LABELS[kind if outgoing else OTHER[kind]]
        delay = relation["delay"]
        if delay:
            label += f" ({delay} {'day' if abs(delay) == 1 else 'days'})"
        number = f'<a href="/issues/{peer}">#{peer}</a>' if links else f"#{peer}"
        parts.append(f"{label} {number}")
    return ", ".join(parts)


def value_for(name, row, settings, people, extra):
    """Resolve one authorized plain value before HTML or export formatting."""
    if name == "relations":
        return _relations(row["id"], extra[name], links=False)
    if name == "parent":
        return str(_id(row["parent_id"])) if row["parent_id"] is not None else None
    if name == "is_private":
        return "Yes" if _boolean(row["is_private"]) else "No"
    if name in BLOCK_COLUMNS or name == "parent.subject":
        return extra.get(name)
    if name == "last_updated_by":
        return people.get(extra.get(name), {}).get("name")
    if name == "watcher_users":
        return "\n".join(extra.get(name, ()))
    if name == "subject":
        return _text(row["subject"], required=True)
    if name in ("assigned_to", "author"):
        return people.get(row[name + "_id"], {}).get("name")
    if name in ("created_on", "updated_on", "closed_on"):
        return timestamp(row[name])
    if name in ("start_date", "due_date"):
        return _date(row[name])
    if name == "estimated_remaining_hours":
        hours = _hours(row["estimated_hours"]) or 0
        return f'{hours * (100 - (done_ratio(row, settings) or 0)) / 100:.2f}'
    if name in TIME_COLUMNS or name in ("estimated_hours", "total_estimated_hours"):
        hours = _hours(row[name] if name == "estimated_hours" else extra.get(name))
        return f"{hours:.2f}" if hours is not None else None
    if name == "done_ratio":
        ratio = done_ratio(row, settings)
        if type(ratio) is not int or not 0 <= ratio <= 100:
            raise ValueError("Invalid issue progress")
        return str(ratio)
    if name.startswith("cf_") or name == "attachments":
        value = extra.get(name)
        if isinstance(value, (RecordLabels, text_columns.TextValue, text_columns.ScalarValue)):
            return value.text
        if isinstance(value, Progress):
            return str(value.percent)
        return "\n".join(file.name for file in value) if isinstance(value, list) else value
    return _text(row[name + "_name"], required=name == "status")


def _cell(name, row, settings, people, extra, thumbnails, *, links=True, time_links=False, blocks=None):
    if isinstance(extra.get(name), text_columns.ScalarValue):
        return extra[name].display(row, links)
    if isinstance(extra.get(name), text_columns.TextValue):
        return extra[name].display(row, links, blocks, name)
    if name == "relations":
        relations = _relations(row["id"], extra[name], links=links)
        return f"<span>{relations}</span>" if relations else ""
    if name == "watcher_users" and name in extra:
        names = "".join(f"<li>{escape(user)}</li>" for user in extra[name])
        return f'<ul class="watchers">{names}</ul>'
    if isinstance(extra.get(name), list):
        files = "<br>".join(file.html(thumbnails) for file in extra[name])
        return f'<span class="files">{files}</span>'
    value = value_for(name, row, settings, people, extra)
    text = escape(value or "")
    if name == "parent" and value:
        if "parent_tracker" not in extra:
            return f"#{value}"
        label = f'{escape(extra["parent_tracker"])} #{value}'
        subject = extra["parent.subject"]
        title = escape(subject if len(subject) <= 60 else subject[:57] + "...")
        return f'<a href="/issues/{value}" title="{title}">{label}</a>' if links else label
    if name in TIME_COLUMNS and time_links and value and extra[name] > 0:
        prefix = "~" if name == "total_spent_hours" else ""
        url = f'/projects/{_id(row["project_id"])}/time_entries?issue_id={prefix}{_id(row["id"])}'
        return f'<a href="{url}">{text}</a>'
    if name == "subject" and links:
        return f'<a class="subject" href="/issues/{_id(row["id"])}">{text}</a>'
    if name == "status":
        return f'<span class="state">{text}</span>'
    if name == "assigned_to" and value is None:
        return "Unassigned"
    if name in ("created_on", "updated_on", "closed_on") and value:
        return f'<time datetime="{value}">{value[:10]}</time>'
    if name == "done_ratio" or isinstance(extra.get(name), Progress):
        return f'<span><progress aria-label="Progress" value="{value}" max="100"></progress> {value}%</span>'
    return text


def related_table(db, access, links, language, thumbnails):
    """Render only previously authorized child or relation links, in their original order."""
    if not links:
        return ""
    preferences = _rows(db, """SELECT name,value FROM settings WHERE name IN
        ('related_issues_default_columns','display_related_issues_table_headers')""", (), 2)
    prefs = dict(preferences)
    if len(prefs) != len(preferences):
        raise ValueError("Ambiguous related columns")
    names = (_preferences(prefs["related_issues_default_columns"])
             if "related_issues_default_columns" in prefs else RELATED_DEFAULT)
    identifiers = set(iid for iid, _ in links)
    visible, args = access.visible()
    rows = _rows(db, LIST_COLUMNS + BASE + LINKS + f" WHERE {visible} AND i.id IN ({_marks(identifiers)})",
                 (*args, *identifiers), MAX_VALUES)
    by_id = {row["id"]: row for row in rows}
    if by_id.keys() != identifiers:
        raise ValueError("Related issue selection changed")
    pairs = {(row["project_id"], row["tracker_id"]) for row in rows}
    available = dict(LABELS)
    available.update(optional_columns(db, access, {pid for pid, _ in pairs}))
    custom = _custom_columns(db, access, pairs) if any(k.startswith("cf_") for k in names) else {}
    available.update({key: _text(field["name"], required=True) for key, (field, _) in custom.items()})
    selected = {k: available[k] for k in names if k in available and k not in ("subject", "tracker")}
    settings = _issue_settings(db)
    resolve = access.resolve_names(db, settings, language)
    people, extras = _extras(db, access, rows, selected, resolve, custom)
    parts = ['<div class="related" tabindex="0"><table>']
    if prefs.get("display_related_issues_table_headers") == "1":
        parts.append('<thead><tr><th scope="col">Issue</th>')
        parts.extend(f'<th scope="col">{escape(label)}</th>' for label in selected.values())
        parts.append('</tr></thead>')
    parts.append("<tbody>")
    for iid, link in links:
        row = by_id[iid]
        tracker = escape(_text(row["tracker_name"], required=True))
        parts.append(f'<tr><th scope="row">{tracker} {link}</th>')
        for key, label in selected.items():
            cell = _cell(key, row, settings, people, extras[iid], thumbnails)
            parts.append(f'<td data-column="{key}" aria-label="{escape(label)}">{cell}</td>')
        parts.append('</tr>')
    return "".join(parts + ['</tbody></table></div>'])


def _group_value(group, row, settings, people, extra, access, dates, custom):
    if group in TIMESTAMPS:
        label = day(row[group], dates.zone)
        return label, label
    if group == "fixed_version" and row["version_project"] not in access.trackers:
        return None, None
    label = value_for(group, row, settings, people, extra)
    if group in custom:
        if not label or not label.strip():
            return None, None
        kind = custom[group][0]["field_format"]
        if kind in RECORDS:
            return extra[group].ids, label
        if kind == "progressbar":
            return label, f"{label}%"
        if kind == "int" and isinstance(extra[group], text_columns.ScalarValue):
            label = extra[group].items[0][1]
        return label, label
    if group in ("author", "assigned_to", "project", "status", "tracker", "priority", "category", "fixed_version"):
        return row[group + "_id"], label
    return label, label


def table(db, access, rows, settings, resolve, selected, custom, *, base, blocks, group, bulk_enabled=False, copy_enabled=False,
          delete_enabled=False, thumbnails=None, menus=True, time_links=False):
    grouped = group in GROUPS or group in custom
    if grouped:
        label = custom[group][0]["name"] if group in custom else (LABELS | PRIVATE_COLUMN)[group]
        heading = escape(label)
    fields = set(selected) | {group} if grouped else selected
    people, extras = _extras(db, access, rows, fields, resolve, custom)
    dates = QueryDates(db, access.uid)
    previous = object()
    full_width = block_columns(custom)
    inline = {key: label for key, label in selected.items() if key not in full_width}
    prose = [key for key in selected if key in full_width]
    parts = ['<div class="results" tabindex="0" role="region" aria-label="Issues">'
             '<table><thead><tr><th scope="col" data-column="id">#</th>']
    for name, label in inline.items():
        parts.append(f'<th scope="col" data-column="{name}">{escape(label)}</th>')
    parts.append("</tr></thead><tbody>")
    actions = set()
    for row in rows:
        iid = _id(row["id"])
        if grouped:
            key, value = _group_value(group, row, settings, people, extras[iid], access, dates, custom)
            if previous != key:
                previous = key
                parts.append(f'<tr class="issue-group"><th colspan="{len(inline) + 1}">'
                             f'{heading} · {escape(value or "None")}</th></tr>')
        closed = " closed" if row["is_closed"] else ""
        private = '<span class="private">Private</span>' if row["is_private"] else ""
        checkbox = ""
        if menus and row["project_status"] == 1:
            available = ["menu"]
            if bulk_enabled and editable(access, row):
                available.append("edit")
            if copy_enabled and access.permits(row["project_id"], "copy_issues"):
                available.append("copy")
            if delete_enabled and allowed(access, row, "delete_issues"):
                available.append("delete")
            actions.update(available)
            checkbox = (f'<input type="checkbox" name="ids[]" value="{iid}" aria-label="Select issue #{iid}" '
                        f'data-actions="{" ".join(available)}">')
        parts.append(f'<tr id="issue-{iid}" class="ticket{closed}"><th scope="row">'
                     f'{checkbox}<a href="/issues/{iid}">#{iid}</a>{private}')
        if menus:
            parts.append(f' <a class="open-menu" aria-label="Actions for issue #{iid}" '
                         f'href="/issues/context_menu?ids%5B%5D={iid}&amp;back_url={base}">⋯</a>')
        parts.append("</th>")
        for name, label in inline.items():
            content = _cell(name, row, settings, people, extras[iid], thumbnails, time_links=time_links, blocks=blocks)
            parts.append(f'<td data-column="{name}" data-label="{escape(label)}">')
            if isinstance(content, tuple):
                parts.extend(['<div class="wiki">', content, '</div>'])
            else:
                parts.append(content)
            parts.append("</td>")
        parts.append("</tr>")
        for key in prose:
            text = value_for(key, row, settings, people, extras[iid])
            if not text or not text.strip():
                continue
            anchor = f"issue-{iid}-{key}"
            if key in BLOCK_COLUMNS:
                blocks[anchor] = text
                content = (anchor,)
            else:
                content = _cell(key, row, settings, people, extras[iid], thumbnails, blocks=blocks)
            label = escape(selected[key])
            parts.append(f'<tr class="issue-block" id="{anchor}"><td colspan="{len(inline) + 1}" '
                         f'aria-label="{label} for issue #{iid}">')
            if len(prose) > 1:
                parts.append(f'<strong>{label}</strong>')
            parts.extend(['<div class="wiki">', content, '</div></td></tr>'])
    parts.append("</tbody></table></div>")
    if actions:
        parts.insert(0, '<form class="batch" method="get" action="/issues/context_menu">')
        parts.append(f'<footer><button type="submit" data-action="menu" name="back_url" value="{base}">'
                     'Actions</button>')
        if "edit" in actions:
            parts.append('<button type="submit" data-action="edit" formaction="/issues/bulk_edit">Edit selected issues</button>')
        if "copy" in actions:
            parts.append('<button type="submit" data-action="copy" formaction="/issues/bulk_edit" name="copy" value="1">Copy selected issues</button>')
        if "delete" in actions:
            parts.append('<button type="submit" data-action="delete" formaction="/issues/bulk_delete">'
                         'Delete selected issues</button>')
        parts.append('<output aria-live="polite"></output></footer></form>')
    return parts
