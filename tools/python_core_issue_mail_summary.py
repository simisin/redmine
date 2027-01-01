# SPDX-License-Identifier: GPL-2.0-or-later
"""Build the shared issue_add and issue_edit summary for one authorized recipient."""

import json
import re
from collections import defaultdict
from html import escape

from python_catalog import MAX_BODY, MAX_VALUES
from python_core_attachments import encoded_filename
from python_core_content_mail import append_files, notification_files
from python_core_issue_file_display import IssueFile, file_values
from python_core_issue_includes import _rows
from python_core_issue_mail_details import _fill, _names, _value, journal_body
from python_core_issues import _marks, project_access
from python_core_users import principal_visible
from python_core_wiki_export import _render, wiki_format
from python_core_wiki_issues import resolve_issues
from python_tracker_xml_route import _text
from python_trackers_route import _core_fields, _id


def _parent(db, access, item):
    iid = item["parent"]["id"]
    row = db.execute("SELECT project_id FROM issues WHERE id=?", (iid,)).fetchone()
    if not row:
        return None
    if row[0] != item["project"]["id"]:
        access = project_access(db, caller=access.caller, project_id=_id(row[0]))
    scope, args = access.visible()
    parent = db.execute(f"""
        SELECT t.name,i.subject FROM issues i JOIN trackers t ON t.id=i.tracker_id
        WHERE i.id=? AND {scope}
    """, (iid, *args)).fetchone()
    if parent:
        return f"{parent[0]} #{iid}: {parent[1]}"
    return None


def _assignee(db, access, assignee):
    uid = assignee["id"]
    if not principal_visible(db, uid, access.caller):
        return None
    row = db.execute("SELECT type,login FROM users WHERE id=? AND type IN ('User','Group')", (uid,)).fetchone()
    if not row:
        return None
    value = row[1] if row[0] == "User" else f"Group ({assignee['name']})"
    return value if value and value.isprintable() else None


def _custom(db, access, item, locale, translate):
    fields = [field for field in item.get("custom_fields", []) if field.get("value")]
    if not fields:
        return
    ids = [f["id"] for f in fields]
    formats = dict(_rows(db, f"""
        SELECT id,field_format FROM custom_fields WHERE type='IssueCustomField' AND id IN ({_marks(ids)})
    """, ids, MAX_VALUES))
    iid = item["id"]
    files = file_values(db, {(iid, f["id"]): f["value"] for f in fields if formats[f["id"]] == "attachment"})
    references = {"version": "fixed_version_id", "user": "assigned_to_id"}
    requested = defaultdict(set)
    values = {}
    for field in fields:
        fid, raw = field["id"], field["value"]
        fmt = formats[fid]
        values[fid] = raw if isinstance(raw, list) else [raw]
        if fmt in references or fmt == "enumeration":
            for value in values[fid]:
                if re.fullmatch("[1-9][0-9]{0,18}", value) and int(value) < 2**63:
                    requested[fmt].add(int(value))
    options = {}
    if enums := requested.pop("enumeration", None):
        options = {(fid, str(eid)): _text(name, required=True) for fid, eid, name in _rows(db, f"""
            SELECT custom_field_id,id,name FROM custom_field_enumerations WHERE id IN ({_marks(enums)})
        """, tuple(enums), MAX_VALUES)}
    names = {fmt: _names(db, access, references[fmt], keys) for fmt, keys in requested.items()}
    for field in fields:
        fid = field["id"]
        fmt = formats[fid]
        parts = []
        for value in values[fid]:
            if fmt == "attachment":
                file = files.get((iid, fid))
                value = file.name if file else None
            elif fmt in references:
                value = names.get(fmt, {}).get(value)
            elif fmt == "enumeration":
                value = options.get((fid, value))
            elif fmt in ("bool", "date"):
                value = _value(db, locale, translate, {}, {}, fmt, value)
            if value and value.strip():
                parts.append(value)
        if parts:
            yield field["name"], ", ".join(parts)


def _attributes(db, access, item, locale, translate):
    bits = db.execute("SELECT fields_bits FROM trackers WHERE id=?", (item["tracker"]["id"],)).fetchone()[0]
    enabled = {key.removesuffix("_id") for key in _core_fields(bits)}
    attrs = []
    assignee = None
    for key in ("author", "status", "priority", "assigned_to", "category", "fixed_version",
                "start_date", "due_date", "parent_issue"):
        if key not in ("author", "status") and key not in enabled:
            continue
        if key == "parent_issue":
            value = _parent(db, access, item) if item.get("parent") else None
        else:
            value = item.get(key)
        if key == "assigned_to" and value:
            assignee = _assignee(db, access, value)
            if not assignee:
                continue
        if isinstance(value, dict):
            value = value["name"]
        if value and value.strip():
            attrs.append((translate("field_" + key), value))
    attrs.extend(_custom(db, access, item, locale, translate))
    return attrs, assignee


def _markup(db, access, description, notes, files, origin):
    blocks = {k: v for k, v in (("description", description), ("notes", notes)) if v}
    if not blocks:
        return {}
    try:
        if sum(len(text.encode()) for text in blocks.values()) > MAX_BODY:
            raise ValueError("Excessive issue markup")
        formatting = wiki_format(db)
        attachments = {name.casefold(): dict(name=name, path=f"{origin}/attachments/download/{aid}/{encoded_filename(name)}")
                       for aid, name, _ in files}
        issues = resolve_issues(db, access.caller, blocks.values(), b"", formatting)
        return json.loads(_render(dict(blocks=blocks, formatting=formatting, links={}, images={}, includes={},
                                       recent={}, attachments=attachments, issues=issues, origin=origin)))
    except ValueError:
        # An unavailable formatter must never turn user input into raw HTML.
        return {key: f"<pre>{escape(text)}</pre>" for key, text in blocks.items()}


def issue_body(db, access, item, entry, private, locale, translate, origin, url, *, plain_only):
    number = f"#{item['id']}"
    files = notification_files(db, "Issue", item["id"])
    filenames = {str(aid): IssueFile(aid, name).name for aid, name, _ in files}
    description = item["description"] or ""
    fragments = {} if plain_only else _markup(db, access, description, entry and entry["notes"], files, origin)
    if entry:
        intro, html = journal_body(db, access, entry, filenames, locale, translate, origin, url, number,
                                   private, fragments.get("notes", ""))
    else:
        template = translate("text_issue_added")
        author = item["author"]["name"]
        intro = _fill(template, id=number, author=author)
        html = _fill(escape(template), id=f'<a href="{escape(url)}">{number}</a>', author=escape(author)) + "<hr />"
    attrs, assignee = _attributes(db, access, item, locale, translate)
    heading = f"{item['tracker']['name']} {number}: {item['subject']}"
    lines = [intro, "", "-" * 40, heading, url, ""]
    lines.extend(f"* {label}: {value}" for label, value in attrs)
    lines.extend(("-" * 40, description))
    state = "closed" if item["status"]["is_closed"] else "open"
    badge = escape(translate(f"label_{state}_issues"))
    html += (f'<h1><a href="{escape(url)}">{escape(heading)}</a> '
             f'<span class="badge badge-status-{state}">{badge}</span></h1><ul class="details">')
    html += "".join(f"<li><strong>{escape(label)}: </strong>{escape(value)}</li>" for label, value in attrs)
    html += "</ul>" + fragments.get("description", "")
    text, html = append_files(files, "\n".join(lines), html, origin, translate, locale=locale)
    return text, html, assignee
