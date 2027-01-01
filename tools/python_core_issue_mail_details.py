# SPDX-License-Identifier: GPL-2.0-or-later
"""Render the visible journal in plain text and HTML for one issue mail recipient."""

import re
from collections import defaultdict
from html import escape

from python_catalog import MAX_VALUES
from python_core_issue_includes import RELATION_TYPES, _rows
from python_core_issues import _marks
from python_core_locale import format_date
from python_core_projects import project_visibility
from python_core_time_policy import _format
from python_core_users import principal_scope
from python_tracker_xml_route import _text
from python_trackers_route import _id


_NAMES = {"tracker_id": "trackers", "status_id": "issue_statuses", "priority_id": "enumerations",
          "category_id": "issue_categories", "fixed_version_id": "versions", "project_id": "projects"}
_ATTRIBUTES = {*_NAMES, "assigned_to_id", "author_id", "subject", "description", "done_ratio",
               "estimated_hours", "start_date", "due_date", "is_private"}
_RELATIONS = {"relates": "relates_to", "blocked": "blocked_by", "duplicated": "duplicated_by"}


def _fill(template, **values):
    # A value such as a filename can itself contain an interpolation token.
    return re.sub(r"%\{(\w+)\}", lambda m: values.get(m[1], m[0]), template)


def _fields(db, details):
    ids = {int(d["prop_key"]) for d in details if d["property"] == "cf"}
    if not ids:
        return {}
    return {str(fid): (_text(name, required=True), kind, multiple) for fid, name, kind, multiple in _rows(db, f"""
        SELECT id,name,field_format,multiple FROM custom_fields
        WHERE type='IssueCustomField' AND id IN ({_marks(ids)})
    """, tuple(ids), MAX_VALUES)}


def _grouped(details, fields):
    """Redmine lists multi-value additions and then removals after ordinary changes."""
    groups = {}
    for detail in details:
        kind, key = detail["property"], detail["prop_key"]
        old, new = detail["old_value"], detail["value"]
        if kind == "cf" and fields[key][2]:
            added, removed = groups.setdefault(key, ([], []))
            if new:
                added.append(new)
            if old:
                removed.append(old)
        else:
            yield kind, key, [old] if old else [], [new] if new else [], detail.get("detail_id")
    for key, (added, removed) in groups.items():
        if added:
            yield "cf", key, [], added, None
        if removed:
            yield "cf", key, removed, [], None


def _names(db, access, key, ids):
    marks = _marks(ids)
    if key == "assigned_to_id":
        scope, args = principal_scope(db, access.caller)
        allowed = {row[0] for row in _rows(db, f"""
            SELECT u.id FROM users u WHERE u.id IN ({marks}) AND u.type IN ('User','Group') AND ({scope})
        """, (*ids, *args), MAX_VALUES)}
        return {str(uid): user["name"] for uid, user in access.resolve_names(db, {}, b"")(allowed).items()}
    if key == "relation":
        # visible_journal already checked both related issues in this transaction.
        return {str(iid): (tracker, subject) for iid, tracker, subject in _rows(db, f"""
            SELECT i.id,t.name,i.subject FROM issues i JOIN trackers t ON t.id=i.tracker_id
            WHERE i.id IN ({marks})
        """, tuple(ids), MAX_VALUES)}
    table = _NAMES[key]
    sql = f"SELECT r.id,r.name FROM {table} r"
    args = ()
    condition = "TRUE"
    if key in ("project_id", "category_id", "fixed_version_id"):
        project = "r.id" if key == "project_id" else "r.project_id"
        sql += f" JOIN projects p ON p.id={project}"
        visible, args = project_visibility("p", access.caller)
        condition = f"p.status IN (1,5) AND {visible}"
    elif key == "priority_id":
        condition = "r.type='IssuePriority'"
    return {str(rid): _text(name, required=True) for rid, name in _rows(
        db, f"{sql} WHERE r.id IN ({marks}) AND {condition}", (*ids, *args), MAX_VALUES)}


def _references(db, access, details, fields):
    requested = defaultdict(set)
    for detail in details:
        kind, key = detail["property"], detail["prop_key"]
        if kind == "cf":
            key = {"version": "fixed_version_id", "user": "assigned_to_id"}.get(fields[key][1])
        elif kind == "relation":
            key = "relation"
        elif kind != "attr":
            continue
        if key in _NAMES or key in ("assigned_to_id", "relation"):
            for value in (detail["old_value"], detail["value"]):
                if value and re.fullmatch("[1-9][0-9]{0,18}", value) and int(value) < 2**63:
                    requested[key].add(int(value))
    return {key: _names(db, access, key, ids) for key, ids in requested.items()}


def _label(kind, key, fields, translate):
    if kind == "cf":
        return fields[key][0]
    if kind == "attachment":
        return translate("label_attachment")
    if kind == "relation" and key in RELATION_TYPES:
        return translate("label_" + _RELATIONS.get(key, key))
    if kind == "attr":
        if key in ("parent_id", "child_id"):
            return translate("field_parent_issue" if key == "parent_id" else "label_subtask")
        if key in _ATTRIBUTES:
            return translate("field_" + key.removesuffix("_id"))
    return key


def _value(db, locale, translate, policy, names, key, value):
    if key in ("parent_id", "child_id"):
        return "#" + value
    if key in ("is_private", "bool"):
        return translate("general_text_No" if value == "0" else "general_text_Yes")
    if key in ("start_date", "due_date", "date"):
        try:
            return format_date(db, locale, value)
        except ValueError:
            return value
    if key == "estimated_hours":
        try:
            hours = _format(float(value), policy)
        except ValueError:
            return value
        return _fill(translate("label_f_hour_short"), value=hours)
    return names.get(key, {}).get(value, value)


def _line(translate, label, old, new, *, added=False, summary=False, link=None, diff=None):
    if summary:
        template = translate("text_journal_changed_no_detail")
    elif not new:
        template = translate("text_journal_deleted")
    elif old:
        template = translate("text_journal_changed")
    else:
        template = translate("text_journal_added" if added else "text_journal_set_to")
    plain = _fill(template, label=label, old=old, new=new, value=new)
    previous = f"<i>{escape(old)}</i>"
    if not new:
        previous = f"<i>{link}</i>" if link else f"<del>{previous}</del>"
    current = link or f"<i>{escape(new)}</i>"
    html = _fill(escape(template), label=f"<strong>{escape(label)}</strong>",
                 old=previous, new=current, value=current)
    if diff:
        title = escape(translate("label_view_diff"))
        html += f' (<a href="{escape(diff)}" title="{title}">{escape(translate("label_diff"))}</a>)'
    return plain, html


def journal_body(db, access, entry, files, locale, translate, origin, url, number, private):
    details = entry["details"]
    fields = _fields(db, details)
    names = _references(db, access, details, fields)
    policy = dict(db.execute("SELECT name,value FROM settings WHERE name='timespan_format'"))
    prefix = "(" + translate("field_private_notes") + ") " if private else ""
    intro = translate("text_issue_updated")
    author = entry["user"]["name"]
    text = [prefix + _fill(intro, id=number, author=author), ""]
    html = [escape(prefix) + _fill(escape(intro), id=f'<a href="{escape(url)}">{number}</a>', author=escape(author)),
            '<hr /><ul class="journal details">']
    for kind, key, before, after, detail_id in _grouped(details, fields):
        label = _label(kind, key, fields, translate)
        added = kind in ("attachment", "relation") or (kind == "attr" and key == "child_id")
        summary = detail_id is not None
        link = diff = None
        if detail_id is not None:
            diff = f"{origin}/journals/{_id(entry['id'])}/diff?detail_id={_id(detail_id)}"
        if kind == "cf":
            _, fmt, added = fields[key]
            summary = fmt in ("attachment", "text")
            key = {"version": "fixed_version_id", "user": "assigned_to_id"}.get(fmt, fmt)
        if summary:
            old = new = ""
        elif kind == "relation":
            if bool(before) == bool(after):
                raise ValueError("Invalid relation change")
            peer = (after or before)[0]
            tracker, subject = names["relation"][peer]
            title = f"{tracker} #{peer}"
            old, new = ("", f"{title}: {subject}") if after else (f"{title}: {subject}", "")
            link = f'<a href="{origin}/issues/{peer}">{escape(title)}</a>: {escape(subject)}'
        elif kind == "attachment":
            old, new = "".join(before), "".join(after)
            if new and key in files:
                link = f'<a href="{origin}/attachments/{key}">{escape(files[key])}</a>'
        else:
            old, new = (", ".join(_value(db, locale, translate, policy, names, key, v) for v in values)
                        for values in (before, after))
        line, markup = _line(translate, label, old, new, added=added, summary=summary, link=link, diff=diff)
        text.append(line)
        html.append(f"<li>{markup}</li>")
    html.append("</ul>")
    if entry["notes"]:
        text.extend(("", entry["notes"]))
        html.append(f'<pre>{escape(entry["notes"])}</pre>')
    html.append("<hr />")
    return "\n".join(text), "".join(html)
