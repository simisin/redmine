# SPDX-License-Identifier: GPL-2.0-or-later
"""Tracker and issue status administration using the Rails catalog tables."""

from hashlib import sha256
from html import escape

from python_catalog import WriteOperation
from python_core_issue_bulk_form import page
from python_core_issue_list import _select
from python_core_issue_policy import CORE_FIELDS
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_role_admin import READ, _check
from python_core_time_html import _hidden, _select as multiple
from python_core_tracker_writes import apply_ratios, delete, save, update_fields
from python_core_workflow_forms import END, admin_form, confirm, failure, heading, matrix
from python_core_workflow_writes import MAX_CELLS, ordered_rows
from python_core_writes import WriteResponse, identifier, unique_fields

FIELDS = "/trackers/fields"
RATIOS = "/issue_statuses/update_issue_done_ratio"


def catalog_operation(route, method):
    tracker = route["catalog"] == "trackers"
    if method == "POST" and not route["id"]:
        if route["fields"]:
            return WriteOperation.EDIT_TRACKER_FIELDS
        if route["ratios"]:
            return WriteOperation.APPLY_DONE_RATIOS
        return WriteOperation.CREATE_TRACKER if tracker else WriteOperation.CREATE_ISSUE_STATUS
    if route["id"]:
        if method == "DELETE":
            return WriteOperation.DELETE_TRACKER if tracker else WriteOperation.DELETE_ISSUE_STATUS
        if method in ("PUT", "PATCH"):
            return WriteOperation.UPDATE_TRACKER if tracker else WriteOperation.UPDATE_ISSUE_STATUS
    raise InvalidProjectQuery


def _directory(data, tracker, items, base, writable, revision, session, apply_progress):
    parts = heading("Trackers" if tracker else "Issue statuses")
    if writable:
        title = "New tracker" if tracker else "New status"
        parts.append(f'<a href="{base}/new">{title}</a>')
    if tracker:
        parts.append(f' <a href="{FIELDS}">Tracker fields</a>')
    for key, row in items.items():
        if tracker:
            detail = data.statuses.get(row["default_status_id"], {}).get("name", "No default status")
        else:
            detail = "Closed" if row["is_closed"] else "Open"
            if data.ratios and row["default_done_ratio"] is not None:
                detail += f' · {row["default_done_ratio"]}%'
        parts.append(f'<div class="entry"><div><strong>{escape(row["name"])}</strong>'
                     f'<br><small>{escape(detail)}</small></div>')
        if writable:
            parts.append(f'<a href="{base}/{key}/edit">Edit</a>')
            if tracker:
                parts.append(f'<a href="/trackers/new?copy={key}">Copy</a>')
        parts.append("</div>")
    if not tracker and writable and data.ratios and apply_progress:
        parts += [admin_form(RATIOS, revision, session), confirm(f"Apply status percentages to {data.affected_count} issues"),
                  "<button>Update issue done ratios</button></form>"]
    return page(parts)


def _fields(data, writable, revision, session):
    if (len(CORE_FIELDS) + len(data.custom)) * len(data.trackers) > MAX_CELLS:
        raise InvalidProjectQuery
    parts = heading("Tracker fields")
    if writable:
        parts.append(admin_form(FIELDS, revision, session))
        for tid in data.trackers:
            parts.extend(_hidden(f"trackers[{tid}][{key}][]", "") for key in ("core_fields", "custom_field_ids"))
    parts.append(matrix("Field", (r["name"] for r in data.trackers.values())))
    linked = set(data.fields)
    for key in (*CORE_FIELDS, *data.custom):
        custom = key in data.custom
        title = data.custom[key]["name"] if custom else key.replace("_", " ").capitalize()
        attr = "custom_field_ids" if custom else "core_fields"
        parts.append(f'<tr><th scope="row">{escape(title)}</th>')
        for tid, row in data.trackers.items():
            enabled = (tid, key) in linked if custom else not ((row["fields_bits"] or 0) & (1 << CORE_FIELDS.index(key)))
            label = escape(f'{row["name"]}: {title}')
            parts.append(f'<td><input type="checkbox" aria-label="{label}" name="trackers[{tid}][{attr}][]"'
                         f' value="{key}"' + (" checked" if enabled else "") + ("" if writable else " disabled") + "></td>")
        parts.append("</tr>")
    parts.append(END)
    if writable:
        parts.append("<button>Save fields</button></form>")
    return page(parts)


def _tracker_controls(data, row, key, source):
    status = row.get("default_status_id") or next(iter(data.statuses), "")
    parts = [_select("tracker[default_status_id]", "Default status",
                     {str(k): r["name"] for k, r in data.statuses.items()}, str(status))]
    if not key:
        options = {"": "None", **{str(k): r["name"] for k, r in data.trackers.items()}}
        parts.append(_select("copy_workflow_from", "Copy workflow from", options, str(source or "")))
    for field, title, default in (("is_in_roadmap", "Show in roadmap", True), ("private_by_default", "Private by default", False)):
        name = f"tracker[{field}]"
        parts.extend([_hidden(name, 0), _check(name, 1, title, row.get(field, default))])
    parts += ['</fieldset><fieldset><legend>Standard fields</legend>', _hidden("tracker[core_fields][]", "")]
    for i, name in enumerate(CORE_FIELDS):
        parts.append(_check("tracker[core_fields][]", name, name.replace("_", " ").capitalize(),
                            not ((row.get("fields_bits") or 0) & (1 << i))))
    for title, name, options, links in (
        ("Projects", "project_ids", data.projects, data.links),
        ("Custom fields", "custom_field_ids", {k: r["name"] for k, r in data.custom.items()}, data.fields)
    ):
        attr = f"tracker[{name}][]"
        selected = [str(value) for tid, value in links if tid == (key or source)]
        parts.extend([_hidden(attr, ""), multiple(attr, title, options, selected, multiple=True)])
    return parts


def _editor(data, tracker, items, key, base, revision, source, session, deletable):
    row = items.get(key or source, {})
    title = row["name"] if key else "New tracker" if tracker else "New status"
    prefix = "tracker" if tracker else "issue_status"
    name = escape(row["name"]) if key else ""
    desc = escape(row.get("description") or "")
    target = f"{base}/{key}" if key else base
    position = list(items).index(key) + 1 if key else len(items) + 1
    parts = heading(title) + [admin_form(target, revision, session, "patch" if key else "post"),
             '<div class="grid"><fieldset><legend>Details</legend>',
             f'<label>Name<input required maxlength="30" name="{prefix}[name]" value="{name}"></label>',
             f'<label>Description<textarea maxlength="255" name="{prefix}[description]">{desc}</textarea></label>',
             f'<label>Position<input type="number" min="1" name="{prefix}[position]" value="{position}"></label>']
    if tracker:
        parts.extend(_tracker_controls(data, row, key, source))
    else:
        parts.extend([_hidden("issue_status[is_closed]", 0),
                      _check("issue_status[is_closed]", 1, "Closed", row.get("is_closed"))])
        if session and key and not row["is_closed"]:
            parts.append(f"<p>Marking this status closed will set the closing date on {data.affected_count} issues.</p>")
        if data.ratios:
            ratio = row.get("default_done_ratio")
            parts.append('<label>Default done ratio<input type="number" min="0" max="100" '
                         f'name="issue_status[default_done_ratio]" value="{ratio if ratio is not None else ""}"></label>')
    parts.append("</fieldset></div><button>Save</button></form>")
    if key and deletable:
        parts += [admin_form(target, revision, session, "delete"), confirm("Delete this item and its workflow rules"),
                  "<button>Delete</button></form>"]
    return page(parts)


def _affected_issues(data, rows):
    digest = sha256()
    data.affected_count = 0
    for row in rows:
        digest.update(repr(tuple(row)).encode())
        data.affected_count += 1
    data.affected = digest.hexdigest()


def catalog_admin(db, data, actor, route, method, pairs, writable, token, session, deletable, apply_progress):
    tracker = route["catalog"] == "trackers" or bool(route["fields"])
    base = "/trackers" if tracker else "/issue_statuses"
    items = data.trackers if tracker else data.statuses
    key = identifier(route["id"]) if route["id"] else None
    writing = method not in READ
    if key and key not in items:
        raise ProjectNotFound
    if tracker and not route["fields"]:
        data.projects = dict(bounded_rows(db, "SELECT id,name FROM projects ORDER BY lft,id", ()))
        data.links = [tuple(r) for r in bounded_rows(db, """
            SELECT tracker_id,project_id FROM projects_trackers ORDER BY 1,2
        """, (), MAX_CELLS)]
    if not tracker:
        data.ratios = bool(db.execute("""
            SELECT 1 FROM settings WHERE name='issue_done_ratio' AND value='issue_status'
        """).fetchone())
        if session and not data.ratios and any(name == "issue_status[default_done_ratio]" for name, _ in pairs):
            raise ProjectUnavailable
    if route["fields"]:
        stage = "fields"
    elif route["new"] or writing and not (key or route["ratios"]):
        stage = "new"
    else:
        stage = key or "index"
    if not tracker and writable and stage == "index" and data.ratios and apply_progress:
        _affected_issues(data, ordered_rows(db, """
            SELECT i.status_id,i.done_ratio,i.lock_version,i.id FROM issues i
            JOIN issue_statuses s ON s.id=i.status_id AND s.default_done_ratio BETWEEN 0 AND 100
        """, "i.id"))
    elif session and not tracker and key and not items[key]["is_closed"]:
        _affected_issues(data, ordered_rows(db, "SELECT lock_version,id FROM issues", "id",
                                            condition="status_id=? AND closed_on IS NULL", params=(key,)))
    revision = data.revision(actor, base, stage)
    if not writing:
        params = unique_fields(pairs)
        source = identifier(params.pop("copy")) if tracker and route["new"] and "copy" in params else None
        if params:
            raise InvalidProjectQuery
        if source and source not in items:
            raise ProjectNotFound
        if route["fields"]:
            return _fields(data, writable, revision, session)
        if key or route["new"]:
            return _editor(data, tracker, items, key, base, revision, source, session, deletable)
        return _directory(data, tracker, items, base, writable, revision, session, apply_progress)
    if token != revision:
        return failure("This catalog has changed. Reload the form.", 409)
    error = None
    if method == "DELETE" or route["ratios"]:
        if pairs != [("confirm", "1")]:
            return failure("Confirm the operation first.")
        if method == "DELETE":
            error = delete(db, tracker, items, key)
        elif not data.ratios:
            return failure("Enable status-based done ratios first.")
        else:
            apply_ratios(db)
    elif route["fields"]:
        update_fields(db, data, pairs)
        base = FIELDS
    else:
        error = save(db, data, tracker, items, key, pairs)
    return failure(error) if error else WriteResponse(302, location=base.encode())
