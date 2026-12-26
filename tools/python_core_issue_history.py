# SPDX-License-Identifier: GPL-2.0-or-later
"""HTML for visible issue changes shared by browser history and Atom."""

from html import escape

from python_tracker_xml_route import _text


def _changes(details, fields, statuses, file_labels, journal, *, summarize_diffs=False):
    parts = ['<ul class="changes">']
    for change in details:
        key, kind = change["name"], change["property"]
        old, new = change["old_value"], change["new_value"]
        if kind == "cf":
            if key in file_labels:
                parts.append(f'<li><b>{escape(file_labels[key])}</b> updated</li>')
                continue
            name = fields.get(key, "Custom field #" + key)
        elif kind == "relation":
            name = "Relation · " + key
        elif kind == "attachment":
            name = "Attachment"
        else:
            name = key.removesuffix("_id").replace("_", " ").capitalize()
            if key == "status_id":
                old, new = statuses.get(old, old), statuses.get(new, new)
        parts.append(f'<li><b>{escape(name)}</b> ')
        if summarize_diffs and "detail_id" in change:
            parts.append("updated</li>")
            continue
        if old:
            parts.append(f'<del>{escape(old)}</del>')
        if old and new:
            parts.append(" → ")
        if new:
            parts.append(f'<ins>{escape(new)}</ins>')
        if journal and "detail_id" in change:
            parts.append(f' <a href="/journals/{journal}/diff?detail_id={change["detail_id"]}">View changes</a>')
        parts.append("</li>")
    return "".join(parts) + "</ul>"


def _status_names(db, journals):
    ids = {value for entry in journals for change in entry["details"] if change["name"] == "status_id"
           for value in (change["old_value"], change["new_value"]) if value}
    statuses = {}
    if ids:
        marks = ",".join("?" for _ in ids)
        rows = db.execute(f"SELECT id,name FROM issue_statuses WHERE id IN ({marks})", tuple(ids))
        statuses = {str(row[0]): _text(row[1], required=True) for row in rows}
    return statuses
