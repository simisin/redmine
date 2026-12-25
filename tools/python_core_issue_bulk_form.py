# SPDX-License-Identifier: GPL-2.0-or-later
"""Build the intersection of editable fields without prefilling one issue's values on another."""

from html import escape
from urllib.parse import urlencode

from python_core_issue_fields import custom_controls
from python_core_issue_form import controls, transfer_choices
from python_core_issue_moves import editable
from python_core_issue_updates import editor_context
from python_core_projects import ProjectUnavailable
from python_core_wiki_editor import EDITOR_STYLE, FORM_POLICY
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start
from python_tracker_xml_route import _text

TARGET = {"project_id": "Project", "tracker_id": "Tracker"}
LABELS = {
    "status_id": "Status", "priority_id": "Priority", "assigned_to_id": "Assignee",
    "category_id": "Category", "fixed_version_id": "Target version", "parent_issue_id": "Parent issue",
    "start_date": "Start date", "due_date": "Due date", "estimated_hours": "Estimated hours",
    "done_ratio": "Progress (%)", "is_private": "Private",
}
CLEARABLE = {"assigned_to_id", "category_id", "fixed_version_id", "parent_issue_id",
             "estimated_hours", "start_date", "due_date"}
STYLE = EDITOR_STYLE + """
main{max-width:58rem;margin:auto}h1{font-size:1.6rem}ul{max-height:12rem;overflow:auto}
fieldset{border-radius:.6rem;padding:1rem}legend{font-weight:bold}label{min-width:0}
.grid+button{margin-top:1rem}.grid{display:grid;gap:1rem;grid-template-columns:repeat(auto-fit,minmax(min(15rem,100%),1fr))}
label>span{display:block;font-size:.9rem}textarea{min-height:6rem}form+form{margin-top:1rem}
[role=alert]{color:#932c22}.clear{font-weight:400;font-size:.85rem}small{color:#44586c}
"""


def page(parts, status=200):
    content = ("".join(parts) + "</main></body></html>").encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive bulk edit output")
    return WikiDocument(content, "html", None, FORM_POLICY, status=status)


def failures(count, errors, *, copying=False):
    query = urlencode({"ids[]": list(errors)}, doseq=True)
    if copying:
        query += "&copy=1"
    title = "Bulk copy results" if copying else "Bulk edit results"
    parts = [_start(title, STYLE), f'<h1>{title}</h1>',
             f'<p role="alert">Saved {count - len(errors)} of {count} issues. Review the remaining issues.</p><ul>']
    for iid, messages in errors.items():
        parts.append(f'<li>#{iid} · {escape(" ".join(messages))}</li>')
    action = "Copy" if copying else "Edit"
    parts.append(f'</ul><div class="actions"><a href="/issues/bulk_edit?{escape(query)}">{action} failed issues</a>'
                 '<a href="/issues">Back to issues</a></div>')
    return page(parts, 422)


def _intersection(left, right):
    if left is None:
        return right
    return {key: label for key, label in left.items() if key in right}


def edit_controls(db, sources, context, *, menu_trackers=None):
    for project, access, issue in sources:
        _, dest, target, _, _, rules = editor_context(db, project, access, issue, context.copy())
        if not editable(dest, target):
            raise ProjectUnavailable
        current = controls(db, dest, target, False, False, requested=LABELS, rules=rules)
        if menu_trackers is None:
            transfer_choices(db, access, issue, target, current, rules)
        elif rules.get("tracker_id") != "readonly":
            # The menu only changes trackers within the current project.
            current["tracker_id"] = {tid: label for tid, label in menu_trackers.get(project["id"], {}).items()
                                     if editable(access, dict(issue, tracker_id=tid))}
        yield current, custom_controls(db, dest, target, access, issue, rules)


def shared_fields(items):
    fields = custom = None
    for current, definitions in items:
        if fields is None:
            fields = current
        else:
            fields = {key: _intersection(fields[key], current[key]) for key in fields if key in current}
        common = {}
        for fid, (field, choices, _, _) in definitions.items():
            if custom is None or fid in custom:
                common[fid] = (field, _intersection(custom[fid][1], choices) if custom else choices)
        custom = common
    return fields, custom


def _widget(name, label, choices, *, selected=None, clear=None, kind="text", multiple=False):
    label = escape(label)
    if choices is not None:
        options = [] if multiple else ['<option value="">No change</option>']
        if clear:
            options.append(f'<option value="{clear}">Clear</option>')
        for key, value in choices.items():
            mark = " selected" if str(key) == selected else ""
            options.append(f'<option value="{escape(str(key))}"{mark}>{escape(value)}</option>')
        control = f'<select name="{name}"{" multiple" if multiple else ""}>{"".join(options)}</select>'
    elif kind == "textarea":
        control = f'<textarea name="{name}" rows="3"></textarea>'
    else:
        control = f'<input name="{name}" type="{kind}">'
    html = f'<label><span>{label}</span>{control}</label>'
    if choices is None and clear:
        html += f'<label class="clear"><input type="checkbox" name="clear[]" value="{name}"> Clear {label}</label>'
    return f"<div>{html}</div>"


def token_input(session, action):
    if not session:
        return ""
    return f'<input type="hidden" name="authenticity_token" value="{session.form_token(action)}">'


def bulk_action(locks, copying, saving):
    route = "bulk_update" if saving else "bulk_edit"
    selection = ",".join(f"{iid}:{version}" for iid, version in sorted(locks.items()))
    return f"/issues/{route}:{'copy' if copying else 'edit'}:{selection}"


def form(db, sources, context, *, empty=False, copy_fields=None, options=None, review_only=False, session=None):
    copying = copy_fields is not None
    fields, custom = shared_fields(copy_fields if copying else edit_controls(db, sources, context))
    title = "Bulk copy issues" if copying else "Bulk edit issues"
    parts = [_start(title, STYLE), session.workspace_nav() if session else "", '<a href="/issues">Issues</a>',
             f'<h1>{title} ({len(sources)})</h1>', '<ul>']
    if empty:
        parts.insert(-1, '<p role="alert">Choose at least one change or enter a note.</p>')
    ids = []
    for _, _, row in sources:
        if type(row["lock_version"]) is not int or row["lock_version"] < 0:
            raise ValueError("Invalid issue lock version")
        iid = row["id"]
        subject = escape(_text(row["subject"], required=True))
        parts.append(f'<li><a href="/issues/{iid}">#{iid}</a> {subject}</li>')
        ids.append(f'<input type="hidden" name="ids[]" value="{iid}">'
                   f'<input type="hidden" name="lock_versions[{iid}]" value="{row["lock_version"]}">')
    parts.append("</ul>")
    locks = {row["id"]: row["lock_version"] for _, _, row in sources}
    hidden = "".join(ids)
    if copying:
        hidden += '<input type="hidden" name="copy" value="1">'
    if any(fields.get(name) for name in TARGET):
        warning = ("Copies start with the destination workflow's initial status." if copying else
                   "A move can also move subtasks. Fields unavailable at the destination are cleared, including file fields.")
        if review_only:
            warning = "Choose an available project or tracker to continue. The current selection cannot be copied as is."
        token = token_input(session, bulk_action(locks, copying, False))
        parts.append(f'<form action="/issues/bulk_edit" method="post">{hidden}{token}<fieldset><legend>Destination</legend>'
                     f'<p>Review the destination before filling in changes below. {warning}</p><div class="grid">')
        for name, label in TARGET.items():
            if fields.get(name):
                parts.append(_widget(f"issue[{name}]", label, fields[name], selected=context.get(name)))
        parts.append('</div><button type="submit">Review destination</button></fieldset></form>')
    if review_only:
        parts.append('<a href="/issues">Cancel</a>')
        return page(parts)
    token = token_input(session, bulk_action(locks, copying, True))
    parts.append(f'<form id="bulk_edit_form" action="/issues/bulk_update" method="post">{hidden}{token}')
    for key, value in context.items():
        label = fields.get(key, {}).get(int(value))
        if not label:
            raise ProjectUnavailable
        parts.append(f'<input type="hidden" name="issue[{key}]" value="{value}">'
                     f'<strong>{TARGET[key]} on save · {escape(label)}</strong>')
    parts.append('<small>Only shared fields are shown. Leave fields blank to keep their current values.</small>'
                 '<fieldset><legend>Changes</legend><div class="grid">')
    if "is_private" in fields:
        fields["is_private"] = {"1": "Yes", "0": "No"}
    for name, label in LABELS.items():
        if name in fields:
            parts.append(_widget(f"issue[{name}]", label, fields[name],
                                 clear="none" if name in CLEARABLE else None,
                                 kind="date" if name.endswith("_date") else "text"))
    parts.append("</div></fieldset>")
    if custom:
        parts.append('<fieldset><legend>Custom fields</legend><div class="grid">')
        for fid, (field, choices) in custom.items():
            multiple = bool(field["multiple"])
            name = f'issue[custom_field_values][{fid}]' + ("[]" if multiple else "")
            kind = {"text": "textarea", "date": "date"}.get(field["field_format"], "text")
            parts.append(_widget(name, _text(field["name"], required=True), choices,
                                 multiple=multiple, clear="__none__", kind=kind))
        parts.append("</div></fieldset>")
    if options:
        parts.append('<fieldset><legend>Copy options</legend>')
        for key, label in options.items():
            parts.append(f'<label><input type="checkbox" name="{key}" value="1" checked> {label}</label>')
        parts.append('</fieldset>')
    if "notes" in fields:
        parts.append('<label>Notes<textarea name="notes" rows="4"></textarea></label>')
        if "private_notes" in fields:
            parts.append('<label><input type="checkbox" name="issue[private_notes]" value="1"> Private notes</label>')
    parts.append('<div class="actions">')
    if copying:
        parts.append('<button type="submit">Copy issues</button>'
                     '<button type="submit" name="follow" value="1">Copy and follow</button>')
    else:
        parts.append('<button type="submit">Save changes</button>')
    parts.append('<a href="/issues">Cancel</a></div></form>')
    return page(parts, 422 if empty else 200)
