# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve editable issue custom fields and their permitted form values."""

from collections import defaultdict
from datetime import UTC, datetime
from html import escape

from python_catalog import MAX_VALUES
from python_core_custom_fields import FORMATS, _list_values, _settings
from python_core_issue_includes import _rows
from python_core_issue_moves import editable
from python_core_projects import VERSION_SHARING, InvalidProjectQuery, ProjectUnavailable, assignees, project_visibility
from python_core_time_policy import local_day
from python_core_write_fields import ISSUE_CUSTOM_SCOPE, _values, field_default
from python_tracker_xml_route import _text
from python_trackers_route import _id


def field_choices(db, access, pid, field):
    kind = field["field_format"]
    if kind == "bool":
        return {"1": "Yes", "0": "No"}
    if kind == "list":
        return {v: v for v in _list_values(field["possible_values"]) if v}
    if kind == "enumeration":
        rows = _rows(db, """
            SELECT id,name FROM custom_field_enumerations
            WHERE custom_field_id=? AND active=TRUE ORDER BY position,id
        """, (field["id"],))
        return {str(_id(k)): _text(name, required=True) for k, name in rows}
    if kind == "user":
        roles = _settings(field["format_store"]).get("user_role")
        rows = _rows(db, """
            SELECT u.id,mr.role_id FROM members m JOIN member_roles mr ON m.id=mr.member_id
            JOIN users u ON u.id=m.user_id WHERE u.type='User' AND u.status=1
            AND m.project_id=? AND (? OR u.id=?) ORDER BY u.lastname,u.firstname,u.id
        """, (pid, access.permits(pid, "view_members"), access.uid), MAX_VALUES)
        ids = dict.fromkeys(uid for uid, role in rows if not roles or str(role) in roles)
        names = assignees(db, set(ids))
        return {str(uid): names[uid]["name"] for uid in ids}
    if kind == "version":
        statuses = _settings(field["format_store"]).get("version_status")
        visible, args = project_visibility("owner", access.caller)
        rows = _rows(db, f"""
            SELECT v.id,v.name,v.status FROM versions v JOIN projects owner ON owner.id=v.project_id
            JOIN projects target ON target.id=? WHERE owner.status IN (1,5)
            AND (owner.id=target.id OR {visible})
        """ + VERSION_SHARING + " ORDER BY v.effective_date,v.name,v.id", (pid, *args))
        return {str(_id(k)): _text(name, required=True) for k, name, status in rows if not statuses or status in statuses}
    return None


def _definitions(db, pid, tid):
    return _rows(db, f"""
        SELECT id,name,field_format,visible,is_required,multiple,default_value,custom_fields.regexp,format_store,possible_values
        FROM custom_fields WHERE type='IssueCustomField' {ISSUE_CUSTOM_SCOPE} ORDER BY position,id
    """, (pid, tid))


def custom_controls(db, access, issue, source_access, source, rules, *, creating=False, files=False):
    if not creating and not editable(access, issue):
        return {}
    pid, tid = issue["project_id"], issue["tracker_id"]
    original = (source["project_id"], source["tracker_id"]) if source else None
    fields = _definitions(db, pid, tid)
    prior = fields if original == (pid, tid) else _definitions(db, *original) if source else []
    retained = {field["id"] for field in prior}
    roles = {r["id"] for r in access.roles[pid]}
    previous_roles = {r["id"] for r in source_access.roles[original[0]]} if source else set()
    grants = defaultdict(set)
    for fid, role in _rows(db, """
        SELECT r.custom_field_id,r.role_id FROM custom_fields_roles r JOIN custom_fields f ON f.id=r.custom_field_id
        WHERE f.visible=FALSE AND f.type='IssueCustomField'
    """, (), MAX_VALUES):
        grants[fid].add(role)
    stored = defaultdict(list)
    for fid, value in _rows(db, """
        SELECT custom_field_id,value FROM custom_values WHERE customized_type='Issue' AND customized_id=? ORDER BY id
    """, (source["id"] if source else None,), MAX_VALUES):
        stored[fid].append(value)
    today = local_day(db, access.uid, datetime.now(UTC))
    result = {}
    count = 0
    options = {}
    for field in fields:
        fid = _id(field["id"])
        kind = field["field_format"]
        rule = rules.get(str(fid))
        if kind == "attachment" and (not files or field["multiple"]):
            continue
        if rule == "readonly" or kind not in FORMATS or field["regexp"]:
            continue
        if not access.admin and not field["visible"] and not roles & grants[fid]:
            continue
        if creating and kind == "attachment":
            # A fresh upload requires only the destination grant. Never prefill it from the source.
            values = []
        else:
            if fid in retained and not access.admin and not field["visible"] and not previous_roles & grants[fid]:
                continue
            if fid not in retained and fid in stored:
                # A stale row outside the source field scope is not a destination default.
                continue
            values = stored[fid] if fid in retained else [field_default(field, today)]
        if kind == "attachment":
            field = dict(field, filename="")
            if any(values):
                current = db.execute("""
                    SELECT a.filename FROM attachments a JOIN custom_values v ON a.container_id=v.id
                    WHERE a.container_type='CustomValue' AND v.customized_type='Issue' AND v.customized_id=?
                    AND v.custom_field_id=? AND a.id=v.value
                """, (source["id"] if source else None, fid)).fetchall()
                if len(current) != 1 or len(values) != 1:
                    raise ValueError("Invalid current field file")
                field["filename"] = _text(current[0][0], required=True)
        if kind in ("user", "version"):
            key = kind, field["format_store"]
            if key not in options:
                options[key] = field_choices(db, access, pid, field)
            choices = options[key]
        else:
            choices = field_choices(db, access, pid, field)
        if field["multiple"] and choices is None:
            continue
        count += len(choices or {})
        if count > MAX_VALUES:
            raise ValueError("Too many custom field choices")
        result[fid] = (field, choices, [_text(v) for v in values if v], rule == "required" or field["is_required"])
    return result


def check_custom(controls, attrs):
    for fid, raw in _values(attrs).items():
        if fid not in controls:
            raise ProjectUnavailable
        field, choices, current, _ = controls[fid]
        if field["field_format"] == "attachment" and isinstance(raw, dict):
            continue
        if isinstance(raw, list) and not field["multiple"]:
            raise InvalidProjectQuery
        for value in raw if isinstance(raw, list) else [raw]:
            if not isinstance(value, str):
                raise InvalidProjectQuery
            if choices is not None and value and value not in choices and value not in current:
                raise ProjectUnavailable


def custom_html(controls, *, model="issue"):
    parts = []
    for fid, (field, choices, current, required) in controls.items():
        suffix = "[]" if field["multiple"] else ""
        attrs = (f'id="{model}_custom_field_values_{fid}" data-custom-id="{fid}" '
                 f'name="{model}[custom_field_values][{fid}]{suffix}"')
        label = escape(_text(field["name"], required=True))
        if field["field_format"] == "attachment":
            name = escape(field["filename"])
            caption = label + (" *" if required else "")
            if name:
                caption += " · Replace " + name
            needed = " required" if required and not name else ""
            parts.append(f'<div><label>{caption}<input {attrs} type="file"{needed}></label>')
            if name and not required:
                parts.append(f'<label><input type="checkbox" name="clear_file_{fid}" data-clear-file="{fid}">'
                             f'Remove {name}</label>')
            parts.append("</div>")
            continue
        if required:
            attrs += " required"
            label += " *"
        value = escape(current[0] if current else "")
        if choices is not None:
            multiple = " multiple" if field["multiple"] else ""
            options = [] if multiple else ['<option value=""></option>']
            missing = {v: "Current value" for v in current if v not in choices}
            for key, name in (choices | missing).items():
                selected = " selected" if key in current else ""
                options.append(f'<option value="{escape(key)}"{selected}>{escape(name)}</option>')
            widget = f'<select {attrs}{multiple}>{"".join(options)}</select>'
        elif field["field_format"] == "text":
            widget = f'<textarea {attrs} rows="3">\n{value}</textarea>'
        else:
            kind = "date" if field["field_format"] == "date" else "text"
            widget = f'<input {attrs} type="{kind}" value="{value}">'
        parts.append(f'<label>{label}{widget}</label>')
    return "".join(parts)
