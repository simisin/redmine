# SPDX-License-Identifier: GPL-2.0-or-later
"""HTML for visible issue changes shared by browser history and Atom."""

from html import escape

from python_tracker_xml_route import _text


def _changes(details, fields, statuses, file_labels, journal, *, summarize_diffs=False, labels=None,
             summary="%{label} updated"):
    labels = labels or {}
    parts = ['<ul class="changes">']
    for change in details:
        key, kind = change["name"], change["property"]
        old, new = change["old_value"], change["new_value"]
        if kind == "cf":
            name = file_labels.get(key) or fields.get(key, "Custom field #" + key)
        elif kind == "relation":
            name = "Relation · " + key
        elif kind == "attachment":
            name = "Attachment"
        else:
            name = key.removesuffix("_id").replace("_", " ").capitalize()
            if key == "status_id":
                old, new = statuses.get(old, old), statuses.get(new, new)
        title = f"<b>{escape(labels.get((kind, key), name))}</b>"
        if (kind == "cf" and key in file_labels) or (summarize_diffs and "detail_id" in change):
            parts.append("<li>" + escape(summary).replace("%{label}", title) + "</li>")
            continue
        parts.append(f"<li>{title} ")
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
