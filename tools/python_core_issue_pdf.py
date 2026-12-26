# SPDX-License-Identifier: GPL-2.0-or-later
"""Prepare a permission-filtered issue report in one read transaction."""

import json
import re
from datetime import datetime
from functools import partial

from python_catalog import MAX_BODY, MAX_ROWS
from python_core_custom_fields import _settings
from python_core_issue_file_display import file_values
from python_core_issue_history import _changes, _status_names
from python_core_issue_includes import _changesets, _rows
from python_core_issue_policy import CORE_FIELDS
from python_core_issue_view import issue_markup
from python_core_issues import _marks, read_issues
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_relation_writes import OTHER
from python_core_storage import FileChanges
from python_core_time_policy import _format
from python_core_wiki import user_zone
from python_core_wiki_attachments import issue_images
from python_core_wiki_export import WikiDocument, _render
from python_core_wiki_render import MAX_OUTPUT
from python_tracker_xml_route import _text
from python_trackers_route import _id
from python_versions_route import _date


def _caption(locale, key):
    try:
        return label(locale, key)
    except ValueError:
        return label("en", key)


def _relative(row):
    return dict(id=_id(row["id"]), tracker=_text(row["tracker"], required=True),
                subject=_text(row["subject"], required=True), status=_text(row["status"], required=True))


def _tree(db, access, iid):
    visible, args = access.visible()
    rows = _rows(db, f"""
        SELECT i.id, i.subject, i.lft, i.rgt, t.name AS tracker, s.name AS status, i.lft<base.lft AS ancestor
        FROM issues base JOIN issues i ON i.root_id=base.root_id
        JOIN trackers t ON t.id=i.tracker_id JOIN issue_statuses s ON s.id=i.status_id
        WHERE base.id=? AND ((i.lft<base.lft AND i.rgt>base.rgt) OR (i.lft>base.lft AND i.rgt<base.rgt))
          AND {visible} ORDER BY i.lft
    """, (iid, *args))
    parents, children, ends = [], [], []
    for row in rows:
        if row["ancestor"]:
            parents.append(_relative(row))
            continue
        # Count visible levels only, including descendants below an inaccessible parent.
        while ends and ends[-1] < row["lft"]:
            ends.pop()
        children.append(dict(_relative(row), depth=min(10, len(ends))))
        ends.append(row["rgt"])
    return parents, children


def _relation_label(kind, captions):
    key = {"relates": "relates_to", "blocked": "blocked_by", "duplicated": "duplicated_by"}.get(kind, kind)
    return captions("label_" + key)


def _history_labels(journals, captions):
    labels = {}
    for entry in journals:
        for detail in entry["details"]:
            kind, key = detail["property"], detail["name"]
            if kind == "relation" and key in OTHER:
                labels[kind, key] = _relation_label(key, captions)
            elif kind == "attachment":
                labels[kind, key] = captions("label_attachment")
            elif kind == "attr":
                if key == "parent_id":
                    labels[kind, key] = captions("field_parent_issue")
                elif key == "child_id":
                    labels[kind, key] = captions("label_subtask")
                elif key in CORE_FIELDS or key in ("author_id", "project_id", "status_id", "tracker_id", "subject", "is_private"):
                    labels[kind, key] = captions("field_" + key.removesuffix("_id"))
    return labels


def _relations(db, issue, captions):
    iid = issue["id"]
    links = issue.get("relations", [])
    if len(links) > MAX_ROWS:
        raise ValueError("Too many related issues for a PDF")
    ids = {r["issue_to_id"] if iid == r["issue_id"] else r["issue_id"] for r in links}
    # add_includes has already filtered both directions in this snapshot.
    peers = {row["id"]: row for row in _rows(db, f"""
        SELECT i.id, i.subject, i.start_date, i.due_date, i.project_id, p.name AS project,
               t.name AS tracker, s.name AS status
        FROM issues i JOIN projects p ON p.id=i.project_id
        JOIN trackers t ON t.id=i.tracker_id JOIN issue_statuses s ON s.id=i.status_id
        WHERE i.id IN ({_marks(ids)})
    """, tuple(ids))}
    result = []
    for link in links:
        outgoing = iid == link["issue_id"]
        peer = peers[link["issue_to_id"] if outgoing else link["issue_id"]]
        kind = link["relation_type"] if outgoing else OTHER[link["relation_type"]]
        project = _text(peer["project"]) if peer["project_id"] != issue["project"]["id"] else ""
        result.append(dict(_relative(peer), project=project, relation=_relation_label(kind, captions), delay=link["delay"],
                           start=_date(peer["start_date"]), due=_date(peer["due_date"])))
    return result


def _attributes(issue, disabled, settings, captions):
    pairs = []
    for name in ("status", "priority", "assigned_to", "category", "fixed_version"):
        if name + "_id" not in disabled:
            pairs.append((captions("field_" + name), issue.get(name, {}).get("name")))
    for name in ("start_date", "due_date", "done_ratio", "estimated_hours", "total_spent_hours"):
        if name in disabled or name not in issue:
            continue
        title = captions("label_spent_time" if name == "total_spent_hours" else "field_" + name)
        value = issue[name]
        if value is not None:
            if name.endswith("_hours"):
                value = _format(value, settings)
            elif name == "done_ratio":
                value = f"{value}%"
        pairs.append((title, value))
    return pairs


def _custom(db, issue, attributes, blocks):
    fields = issue.get("custom_fields", [])
    keys = {str(field["id"]) for field in fields}
    keys.update(d["name"] for j in issue["journals"] for d in j["details"] if d["property"] == "cf")
    definitions = {str(row["id"]): row for row in _rows(db, f"""
        SELECT id,name,field_format,format_store FROM custom_fields
        WHERE type='IssueCustomField' AND id IN ({_marks(keys)})
    """, tuple(keys))}
    file_labels = {k: _text(row["name"], required=True) for k, row in definitions.items()
                   if row["field_format"] == "attachment"}
    iid = issue["id"]
    files = file_values(db, {(iid, str(f["id"])): f["value"] for f in fields
                             if str(f["id"]) in file_labels and f.get("value")})
    wide = []
    for field in fields:
        key, name, value = str(field["id"]), field["name"], field.get("value")
        if key in file_labels:
            attachment = files.get((iid, key))
            value = attachment.name if attachment else None
        if isinstance(value, list):
            value = ", ".join(value)
        options = {} if key in file_labels else _settings(definitions[key]["format_store"])
        if options.get("full_width_layout") == "1" or len(value or "") > 150 or len(name) > 48:
            if value:
                block = "custom-" + key
                if options.get("text_formatting") == "full":
                    blocks[block] = value
                    value = None
                wide.append((name, block, value))
        else:
            attributes.append((name, value))
    return wide, file_labels


def _snapshot(origin, storage, thumbnails, revisions, db, caller, issue, language, *, access, wiki_enabled,
              wiki_downloads):
    iid, pid = issue["id"], issue["project"]["id"]
    identifier = db.execute("SELECT identifier FROM projects WHERE id=?", (pid,)).fetchone()[0]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", identifier):
        raise ValueError("Invalid issue PDF filename")
    bits = db.execute("SELECT fields_bits FROM trackers WHERE id=?", (issue["tracker"]["id"],)).fetchone()[0] or 0
    disabled = {name for bit, name in enumerate(CORE_FIELDS) if bits & (1 << bit)}
    settings = caller_language(db, access.uid, language_settings(db))
    settings.update(db.execute("SELECT name,value FROM settings WHERE name='timespan_format'"))
    locale = anonymous_locale(settings, language)
    captions = partial(_caption, locale)
    zone = user_zone(db, access.uid)

    def stamp(value):
        return datetime.fromisoformat(value).astimezone(zone).strftime("%Y-%m-%d %H:%M %Z") if value else ""

    blocks = {}
    if issue.get("description") and "description" not in disabled:
        blocks["description"] = issue["description"]
    attributes = _attributes(issue, disabled, settings, captions)
    wide, file_labels = _custom(db, issue, attributes, blocks)
    parents, children = _tree(db, access, iid)
    related = _relations(db, issue, captions)
    headings = {name: captions("label_" + name) for name in
                ("subtask_plural", "related_issues", "associated_revisions", "revision", "history", "attachment_plural")}
    headings.update({name: captions("field_" + name) for name in ("description", "is_private", "private_notes")})
    statuses = _status_names(db, issue["journals"])
    fields = {str(f["id"]): f["name"] for f in issue.get("custom_fields", [])}
    labels = _history_labels(issue["journals"], captions)
    summary = captions("text_journal_changed_no_detail")
    journals = []
    size = 0
    for entry in issue["journals"]:
        block = f'journal-{entry["id"]}'
        if (entry["notes"] or "").strip():
            blocks[block] = entry["notes"]
        changes = _changes(entry["details"], fields, statuses, file_labels, None, summarize_diffs=True,
                           labels=labels, summary=summary)
        size += len(changes.encode())
        if size > MAX_BODY:
            raise ValueError("Excessive PDF history")
        journals.append(dict(index=entry["note_index"], date=stamp(entry["created_on"]), user=entry.get("user", {}),
                             private=entry["private_notes"], changes=changes, block=block))
    if revisions and access.permits(pid, "view_changesets"):
        _changesets(db, access, issue, access.resolve_names(db, settings, language))
    for change in issue.get("changesets", []):
        change["committed_on"] = stamp(change["committed_on"])
    attachments = [
        dict(id=row["id"], filename=row["filename"], filesize=row["filesize"], author=row.get("author", {}),
             created_on=stamp(row["created_on"]))
        for row in issue.get("attachments", [])
    ]
    markup = issue_markup(db, caller, pid, blocks, [], language, wiki_enabled, False, thumbnails, size)
    if markup:
        markup["origin"] = origin
        if storage:
            pages = markup["includes"] if wiki_downloads else {}
            markup["images"] = issue_images(db, storage, iid, issue.get("attachments", []),
                                            blocks.values(), thumbnails, pages)
    report = dict(locale=locale, headings=headings, project=issue["project"]["name"], id=iid,
                  tracker=issue["tracker"]["name"], subject=issue["subject"], private=issue["is_private"],
                  created=stamp(issue["created_on"]), author=issue.get("author", {}), attributes=attributes,
                  parents=parents, children=children, related=related, wide=wide, journals=journals,
                  revisions=issue.get("changesets", []), attachments=attachments)
    if len(json.dumps(report, ensure_ascii=False).encode()) > MAX_OUTPUT:
        raise ValueError("Excessive issue report")
    return f"{identifier}-{iid}.pdf", dict(issue_pdf=report, markup=markup)


def issue_pdf(path, route, origin, language, credential, session, files, thumbnails, revisions, *,
              downloads, wiki_enabled, wiki_downloads):
    storage = FileChanges(path, files) if downloads or wiki_downloads else None
    includes = b"include=journals,relations" + (b",attachments" if downloads else b"")
    prepare = partial(_snapshot, origin, storage, thumbnails, revisions,
                      wiki_enabled=wiki_enabled, wiki_downloads=wiki_downloads)
    filename, payload = read_issues(path, route, includes, True, origin, thumbnails, language,
                                    credential=credential, render_detail=prepare, session=session)
    return WikiDocument(_render(payload), "pdf", filename)
