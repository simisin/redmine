# SPDX-License-Identifier: GPL-2.0-or-later
"""HTML for authenticated time lists, actions, editing and deletion reviews."""

import secrets
from html import escape
from urllib.parse import urlencode

import python_core_filter_arrays as arrays
import python_core_time_filters as custom
from python_core_issue_bulk_form import STYLE, page
from python_core_issue_fields import custom_html
from python_core_issue_list import SCRIPT, _column_picker, _select as dropdown
from python_core_issue_menu import MENU_SCRIPT, MENU_STYLE, choice_buttons
from python_core_projects import global_permission
from python_core_queries import query_page
from python_core_date_controls import past_date_input
from python_core_query_writes import rights
from python_core_time_form import log_projects
from python_core_time_queries import GROUP_MENU, ISSUE_LABELS, LABELS
from python_core_time_writes import _loggable
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start

TIME_STYLE = STYLE + MENU_STYLE + """
input[type=file]{max-width:100%}#time-form label{overflow-wrap:anywhere}
main{max-width:72rem}.picker{width:100%}summary{cursor:pointer;font-weight:600;color:#135e58}
#columns{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(16rem,100%),1fr));gap:.5rem}
#columns div,#columns label{display:flex;align-items:center;gap:.35rem}#columns label{flex:1}
#columns button{background:#e8f0f7;color:#224f73;padding:.25rem .65rem}
.saved a{display:inline-block;margin:.6rem 1.2rem 0 0}.saved{overflow-wrap:anywhere}
h1{margin-block:.5rem}form.batch{display:block}
.filters,footer,nav{display:flex;flex-wrap:wrap;align-items:end;gap:.8rem;margin:1rem 0}
.filters label{display:grid;gap:.3rem}.filters input{max-width:11rem}nav{justify-content:space-between}
.time-table{overflow:auto}th,td{text-align:left;border:0;border-bottom:1px solid #dce4ed;padding:.7rem}
td:last-child{overflow-wrap:anywhere;min-width:9rem}th:first-child,td:first-child{white-space:nowrap}
tr:hover,thead{background:#f1f6fb}.group th{background:#e6f2f3;white-space:normal;overflow-wrap:anywhere}.hours{font-variant-numeric:tabular-nums}
[role=alert]{overflow-wrap:anywhere}button.danger{color:white;background:#a32a23}
:focus-visible{outline:3px solid #216ba6;outline-offset:2px}
@media(max-width:42rem){
thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
tr,tbody,table{display:block}tr{border:1px solid #dce4ed;margin:.65rem 0;border-radius:.5rem}
td{display:grid;grid-template-columns:6rem minmax(0,1fr);overflow-wrap:anywhere;border:none;padding:.32rem .6rem}
td::before{content:attr(data-label);font-weight:600;color:#42566e}td:first-child{display:block;background:#edf3fa}
#time-report td:first-child,[aria-label="CSV preview"] td:first-child{display:grid;white-space:normal}
[aria-label="CSV preview"] th{display:none}[aria-label="CSV preview"] caption{display:block;text-align:left}
#time-report td{column-gap:.5rem}#time-report .total{font-weight:700;background:#edf3fa}
}
"""


def time_controls(db, access, pid, params):
    if "f[]" in params:
        return arrays.controls(params)
    status = ""
    if custom.project_status_available(db, pid):
        value = escape(params.get("project.status", ""))
        status = f'<label>{LABELS["project.status"]}<input type="text" name="project.status" value="{value}"></label>'
    dates = past_date_input("spent_on", LABELS["spent_on"], params)
    return (dates + "<small>Leave the date filter empty when using From or To.</small>"
            + status + issue_controls(pid, params) + custom.controls(custom.available(db, access, pid, params), params))


def retained_filters(params, excluded):
    visible = set(ISSUE_LABELS) | custom.names(params) | {"project.status", "spent_on"} | excluded
    visible.update(arrays.array_keys(params))
    return "".join(_hidden(key, value) for key, value in params.items() if key not in visible)


def issue_controls(pid, params):
    fields = [key for key in ISSUE_LABELS if pid or key != "issue.category_id"]
    opened = " open" if any(key in params for key in fields) else ""
    controls = "".join(
        f'<label>{ISSUE_LABELS[key]}<input type="text" name="{key}" maxlength="256" '
        f'value="{escape(params.get(key, ""))}"></label>' for key in fields
    )
    return (f'<details{opened}><summary>Issue filters</summary>{controls}'
            '<p>Use ~ for text or descendants, commas for parent IDs and | for other ID lists.</p></details>')


def _hidden(key, value):
    return f'<input type="hidden" name="{escape(key)}" value="{escape(str(value))}">'


def _csrf(session, action):
    return _hidden("authenticity_token", session.form_token(action)) if session else ""


def _home(title, session=None):
    return [_start(title, TIME_STYLE), session.workspace_nav() if session else "",
            '<a href="/time_entries">Spent time</a>', f"<h1>{escape(title)}</h1>"]


def _count(size):
    return "1 entry" if size == 1 else f"{size} entries"


def listing(db, access, pid, items, params, metadata, available, selected, saved, headings, *,
            writable, queries, query_writes, actions_enabled=True, session=None):
    base = f"/projects/{pid}/time_entries" if pid else "/time_entries"
    parts = [_start("Spent time", TIME_STYLE)]
    if session:
        parts.append(session.workspace_nav())
    if pid:
        parts.append('<a href="/time_entries">All projects</a>')
        project = db.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()[0]
        parts.append(f'<h1>{escape(project)} · Spent time</h1>')
    else:
        parts.append("<h1>Spent time</h1>")
    params = {k: v for k, v in params.items() if k not in ("project_id", "page", "offset")}
    filters = {k: v for k, v in params.items() if k != "limit"}
    report_filters = {k: v for k, v in filters.items() if k not in ("c[]", "group_by")}
    tail = "?" + urlencode(report_filters, doseq=True) if report_filters else ""
    report = base + "/report" + tail
    download = base + ".csv?" + urlencode(dict(filters, encoding="UTF-8"), doseq=True)
    if saved:
        parts.append(f'<h2>{escape(saved["name"])}</h2>')
    parts.append(f'<nav aria-label="Spent time"><a href="{escape(report)}">Report</a>')
    parts.append(f'<a href="{escape(download)}">CSV</a>')
    parts.append(f'<a href="{escape(base + ".atom" + tail)}" type="application/atom+xml">Atom</a>')
    if saved and query_writes and rights(db, access, saved["project_id"], saved, time=True)[0]:
        parts.append(f'<a href="/queries/{saved["id"]}/edit">Edit query</a>')
    if writable and (_loggable(db, access, pid) if pid else log_projects(db, access)):
        parts.append(f'<a href="{base}/new">Log time</a>')
        if (not session or "time" in session.imports) and global_permission(db, access.caller, "import_time_entries"):
            suffix = f"?project_id={pid}" if pid else ""
            parts.append(f'<a href="/time_entries/imports/new{suffix}">Import CSV</a>')
    parts.append("</nav>")
    if queries:
        menu, _ = query_page(db, {"type": "TimeEntryQuery", "limit": "100"}, {pid} if pid else set(), True, access.caller)
        if menu:
            parts.append('<details class="saved"><summary>Saved time queries</summary>')
            for item in menu:
                parts.append(f'<a href="{base}?query_id={item["id"]}">{escape(item["name"])}</a>')
            parts.append("</details>")
    if saved:
        parts.append(f'<a href="{base}">Clear query</a>')
    else:
        parts.append(f'<form class="filters" action="{base}" method="get">')
        filters = {} if "f[]" in params else {"issue_id": "Issue ID", "from": "From", "to": "To"}
        for name, label in filters.items():
            kind = "text" if name == "issue_id" else "date"
            parts.append(f'<label>{label}<input type="{kind}" name="{name}" '
                         f'value="{escape(params.get(name, ""))}"></label>')
        parts.append(time_controls(db, access, pid, params))
        parts.append(dropdown("group_by", "Group by", GROUP_MENU, params.get("group_by", "")))
        parts.append(retained_filters(params, filters.keys() | {"c[]", "group_by"}))
        parts.append(_column_picker(available, selected, include_id=False))
        parts.append('<button type="submit">Apply</button>')
        if (session or "f[]" not in params) and query_writes and rights(db, access, pid, time=True)[0]:
            action = f"/projects/{pid}/queries/new" if pid else "/queries/new"
            parts.append(f'<button type="submit" formaction="{action}" name="type" value="TimeEntryQuery">Save query</button>')
        parts.append(f'<a href="{base}">Reset</a></form>')
    count, offset, limit = (metadata[k] for k in ("total_count", "offset", "limit"))
    parts.append(f'<nav aria-label="Time entry pages"><span>{_count(count)}{metadata["summary"]}</span>')
    for delta, rel, label in ((-limit, "prev", "Previous"), (limit, "next", "Next")):
        if (delta < 0 and offset) or (delta > 0 and offset + limit < count):
            query = urlencode(dict(params, offset=max(0, offset + delta)), doseq=True)
            parts.append(f'<a rel="{rel}" href="{base}?{escape(query)}">{label}</a>')
    parts.append("</nav>")
    if not items:
        return page(parts + ["<p>No time entries on this page.</p>"])
    labels = [escape(title) for title in selected.values()]
    if actions_enabled:
        parts.append('<form class="batch" method="get" action="/time_entries/context_menu">')
    parts.append('<div class="time-table" tabindex="0" role="region" aria-label="Time entries">'
                 '<table data-time-entries><thead><tr><th scope="col">Entry</th>')
    parts.extend(f'<th scope="col">{label}</th>' for label in labels)
    parts.append("</tr></thead><tbody>")
    for tid, values in items.items():
        if tid in headings:
            name, size, summary = headings[tid]
            parts.append(f'<tr class="group"><th scope="rowgroup" colspan="{len(labels)+1}">'
                         f'<span class="name">{escape(name)}</span> · {_count(size)}{summary}</th></tr>')
        entry = f"#{tid}"
        if actions_enabled:
            entry = (f'<input type="checkbox" data-actions="menu" name="ids[]" value="{tid}" aria-label="Select entry #{tid}">'
                     f'<a class="open-menu" href="/time_entries/context_menu?ids%5B%5D={tid}" '
                     f'aria-label="Actions for entry #{tid}">#{tid} ⋯</a>')
        parts.append(f'<tr class="time-entry" id="time-entry-{tid}"><td>{entry}</td>')
        for label, value in zip(labels, values):
            parts.append(f'<td data-label="{label}">{escape(str(value))}</td>')
        parts.append("</tr>")
    nonce = secrets.token_urlsafe(24)
    parts.append('</tbody></table></div>')
    if actions_enabled:
        parts.append('<footer><button type="submit" data-action="menu">Actions</button><output aria-live="polite"></output>'
                     f'</footer></form><script nonce="{nonce}">{MENU_SCRIPT.read_text(encoding="utf-8")}</script>')
    if not saved:
        parts.append(f'<script nonce="{nonce}">{SCRIPT.read_text(encoding="utf-8")}</script>')
    parts.append('</main></body></html>')
    content = "".join(parts).encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive time list output")
    policy = FORM_POLICY + f"; connect-src 'self'; script-src 'nonce-{nonce}'".encode()
    return WikiDocument(content, "html", None, policy)


def selection_inputs(ids, revision):
    return "".join(_hidden("ids[]", tid) for tid in ids) + _hidden("revision", revision)


def menu(ids, revision, editable, activities, fields, current, session=None):
    single = len(ids) == 1
    title = f"Time entry #{ids[0]}" if single else f"{len(ids)} time entries"
    parts = [_start(title, TIME_STYLE), '<a href="/time_entries">Spent time</a>',
             f'<section id="time-actions"><h2>{title}</h2>']
    if not editable:
        return page(parts + ["<p>This selection is read-only.</p></section>"])
    query = escape(urlencode({"ids[]": ids}, doseq=True))
    link = f"/time_entries/{ids[0]}/edit" if single else f"/time_entries/bulk_edit?{query}"
    parts.append(f'<nav><a href="{link}">{"Edit" if single else "Bulk edit"}</a>'
                 f'<a class="delete" href="/time_entries/destroy?{query}">Delete…</a></nav>')
    parts.append('<form method="post" action="/time_entries/bulk_update">')
    parts.extend([_csrf(session, "/time_entries/bulk_update"), selection_inputs(ids, revision)])
    if activities:
        parts.append(choice_buttons("time_entry[activity_id]", "Activity", activities,
                                    str(current["activity_id"]) if single else None))
    for fid, (field, choices, values) in fields.items():
        if field["multiple"] or not choices:
            continue
        options = dict(choices)
        if not field["is_required"]:
            options["__none__"] = "None"
        selected = values[0] if values else "__none__"
        parts.append(choice_buttons(f"time_entry[custom_field_values][{fid}]", field["name"], options,
                                    selected if single else None))
    return page(parts + ["</form></section>"])


def _select(name, title, options, selected=None, *, multiple=False, clear=False, blank="No change"):
    parts = [f'<label>{escape(title)}<select name="{name}"{" multiple" if multiple else ""}>']
    if not multiple:
        parts.append(f'<option value="">{escape(blank)}</option>')
    if clear:
        parts.append('<option value="__none__">Clear</option>')
    for key, label in options.items():
        active = str(key) in selected if isinstance(selected, list) else str(key) == selected
        mark = " selected" if active else ""
        parts.append(f'<option value="{escape(str(key))}"{mark}>{escape(label)}</option>')
    return "".join(parts) + "</select></label>"


def _summary(rows):
    parts = ["<ul>"]
    for row in rows:
        issue = f' · Issue #{row["issue_id"]}' if row["issue_id"] else ""
        parts.append(f'<li>#{row["id"]} · {escape(row["spent_on"])} · {escape(row["project_name"])}'
                     f' · {escape(row["person"])}{issue} · {row["hours"]} h · {escape(row["comments"] or "")}</li>')
    return "".join(parts) + "</ul>"


def review(rows, ids, revision, session=None):
    parts = _home("Delete time entries", session)
    parts.extend([_summary(rows), '<p>This permanently deletes the selected entries and their custom values.</p>',
                  '<form method="post" action="/time_entries/destroy">', _csrf(session, "/time_entries/destroy"),
                  selection_inputs(ids, revision),
                  '<div class="actions"><button type="submit" name="confirm" value="1" class="danger">'
                  'Permanently delete</button><a href="/time_entries">Cancel</a></div></form>'])
    return page(parts)


def time_editor_form(action, fields, session=None):
    files = any(field["field_format"] == "attachment" for field, _, _ in fields.values())
    encoding = ' enctype="multipart/form-data"' if files else ""
    return f'<form id="time-form" action="{escape(action)}" method="post"{encoding}>' + _csrf(session, action)


def custom_inputs(parts, fields, single, *, creating=False, session=None):
    for fid, (field, choices, values) in fields.items():
        name = f"time_entry[custom_field_values][{fid}]"
        label = field["name"]
        if field["field_format"] == "attachment":
            if session and field["filename"]:
                parts.append(f'<a href="/attachments/download/{int(values[0])}">Download {escape(field["filename"])}</a>')
            controls = {fid: (field, choices, values, field["is_required"])}
            parts.append(custom_html(controls, model="time_entry"))
        elif choices is not None:
            multiple = bool(field["multiple"])
            selected = values[0] if values and single and not multiple else None
            if creating and multiple:
                parts.append(_hidden(name + "[]", ""))
                selected = values
            parts.append(_select(name + ("[]" if multiple else ""), label, choices, selected,
                                 clear=not creating and not field["is_required"], multiple=multiple,
                                 blank="" if creating else "No change"))
        else:
            value = escape(values[0]) if values and single else ""
            kind = "date" if field["field_format"] == "date" else "text"
            if field["field_format"] == "text":
                parts.append(f'<div><label>{escape(label)}<textarea name="{name}" rows="3">\n{value}</textarea></label>')
            else:
                parts.append(f'<div><label>{escape(label)}<input type="{kind}" name="{name}" value="{value}"></label>')
            if not single and not field["is_required"]:
                parts.append(f'<label><input type="checkbox" name="clear[]" value="{fid}"> Clear {escape(label)}</label>')
            parts.append("</div>")


def editor(rows, ids, revision, projects, target, activities, fields, assign, session=None):
    single = len(rows) == 1
    parts = _home(f"Edit time entry #{ids[0]}" if single else "Bulk edit time entries", session)
    hidden = selection_inputs(ids, revision)
    parts.append(_summary(rows))
    if projects:
        parts.extend(['<form method="post" action="/time_entries/bulk_edit">',
                      _csrf(session, "/time_entries/bulk_edit"), hidden,
                      _select("time_entry[project_id]", "Project", projects, target),
                      '<button type="submit">Review destination</button></form>'])
    parts.extend([time_editor_form("/time_entries/bulk_update", fields, session), hidden])
    if target:
        parts.extend([_hidden("time_entry[project_id]", target), f'<strong>Project · {escape(projects[int(target)])}</strong>'])
    if not single:
        parts.append("<small>Leave a field blank to keep its value on each entry.</small>")
    parts.append('<div class="grid">')
    current = rows[0] if single else {}
    for key, label, kind in (("issue_id", "Issue ID", "text"), ("spent_on", "Date", "date"),
                             ("hours", "Hours", "text"), ("comments", "Comment", "text"),
                             ("user_id", "User ID", "text")):
        if key == "user_id" and not assign:
            continue
        value = current.get(key)
        text = escape(str(value)) if value is not None else ""
        if key == "comments":
            parts.append(f'<div><label>{label}<textarea name="time_entry[comments]" rows="3">\n{text}</textarea></label>')
        else:
            parts.append(f'<div><label>{label}<input type="{kind}" name="time_entry[{key}]" value="{text}"></label>')
        if key in ("issue_id", "comments") and not single:
            parts.append(f'<label><input type="checkbox" name="clear[]" value="{key}"> Clear {label}</label>')
        parts.append("</div>")
    if activities:
        parts.append(_select("time_entry[activity_id]", "Activity", activities, str(current.get("activity_id"))))
    custom_inputs(parts, fields, single, session=session)
    parts.append('</div><div class="actions"><button type="submit">Save changes</button>'
                 '<a href="/time_entries">Cancel</a></div></form>')
    return page(parts)


def failures(total, errors):
    query = escape(urlencode({"ids[]": list(errors)}, doseq=True))
    parts = _home("Time entry results")
    parts.append(f'<p role="alert">Saved {total - len(errors)} of {total} entries.</p><ul>')
    for tid, messages in errors.items():
        parts.append(f'<li>#{tid} · {escape(" ".join(messages))}</li>')
    parts.append(f'</ul><a href="/time_entries/bulk_edit?{query}">Review failed entries</a>')
    return page(parts, 422)
