# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared choices and strict field decoding for time entry forms."""

import re
from collections import defaultdict
from urllib.parse import parse_qsl

from python_catalog import MAX_VALUES
from python_core_attachment_writes import can_upload
from python_core_custom_fields import FORMATS
from python_core_issue_fields import field_choices
from python_core_issue_includes import _rows
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_time_policy import activities
from python_core_writes import identifier
from python_tracker_xml_route import _text
from python_trackers_route import _id


def form_pairs(raw, session, action):
    try:
        pairs = parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=600, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    if session is not None:
        tokens = [value for key, value in pairs if key == "authenticity_token"]
        if len(tokens) != 1:
            raise ProjectUnavailable
        session.check_form_token(action, tokens[0])
        pairs = [(key, value) for key, value in pairs if key != "authenticity_token"]
    return pairs


CUSTOM = re.compile(r"time_entry\[custom_field_values\]\[([1-9][0-9]{0,18})\](\[\])?")
SCALAR = re.compile(r"time_entry\[(project_id|issue_id|spent_on|hours|activity_id|comments|user_id)\]")


def activity_options(db, projects):
    common = None
    for pid in projects:
        available = activities(db, pid)
        common = available.keys() if common is None else common & available.keys()
        if not common:
            return {}
    marks = ",".join("?" for _ in common)
    return {_id(tid): _text(name, required=True) for tid, name in db.execute(
        f"SELECT id,name FROM enumerations WHERE id IN ({marks}) ORDER BY position,id", tuple(common))}


def time_fields(db, access, projects, stored, *, files=False, entry_id=None):
    grants = defaultdict(set)
    for fid, role in _rows(db, """
        SELECT cr.custom_field_id, cr.role_id FROM custom_fields_roles cr JOIN custom_fields f ON f.id=cr.custom_field_id
        WHERE f.type='TimeEntryCustomField'
    """, (), MAX_VALUES):
        grants[fid].add(role)
    roles = [{r["id"] for r in access.roles[pid]} for pid in projects]
    fields = {}
    count = 0
    upload = None
    for field in _rows(db, """
        SELECT id,name,field_format,visible,multiple,custom_fields.regexp,is_required,default_value,format_store,possible_values
        FROM custom_fields WHERE type='TimeEntryCustomField' ORDER BY position,id
    """, ()):
        fid = _id(field["id"])
        kind = field["field_format"]
        if kind not in FORMATS or field["regexp"]:
            continue
        if not (access.admin or field["visible"] or all(role & grants[fid] for role in roles)):
            continue
        if kind == "attachment":
            if not files or field["multiple"]:
                continue
            if upload is None:
                upload = can_upload(db, access.caller)
            if not upload:
                continue
            field = dict(field, filename="")
            if stored[fid]:
                current = db.execute("""
                    SELECT a.filename FROM attachments a JOIN custom_values v ON a.container_id=v.id
                    WHERE a.container_type='CustomValue' AND v.customized_type='TimeEntry'
                    AND v.customized_id=? AND v.custom_field_id=? AND CAST(a.id AS CHAR(20))=v.value LIMIT 2
                """, (entry_id, fid)).fetchall()
                if len(current) != 1 or len(stored[fid]) != 1:
                    raise ValueError("Invalid time entry field file")
                field["filename"] = _text(current[0][0], required=True)
            fields[fid] = (field, None, stored[fid])
            continue
        choices = None
        for pid in projects:
            options = field_choices(db, access, pid, field)
            if options is None:
                break
            if choices is None:
                choices = {k: v for k, v in options.items() if k and k != "__none__"}
            else:
                choices = {k: v for k, v in choices.items() if k in options}
            if kind not in ("user", "version") or not choices:
                break
        if choices is None and field["multiple"]:
            continue
        count += len(choices or {})
        if count > MAX_VALUES:
            raise ValueError("Too many time field choices")
        fields[fid] = (field, choices, stored[fid])
    return fields


def form_attributes(pairs, single, fields, available, assign, *, creating=False, file_changes=False):
    attrs, custom, clear = {}, {}, set()
    for key, value in pairs:
        if key == "clear[]":
            if value in clear or single:
                raise InvalidProjectQuery
            clear.add(value)
        elif match := SCALAR.fullmatch(key):
            name = match[1]
            if name in attrs or name == "user_id" and not assign:
                raise InvalidProjectQuery
            attrs[name] = value
        else:
            match = CUSTOM.fullmatch(key)
            fid = identifier(match[1])
            if fid not in fields:
                raise ProjectUnavailable
            field, choices, _ = fields[fid]
            if field["field_format"] == "attachment":
                raise InvalidProjectQuery
            if bool(match[2]) != bool(field["multiple"]) or fid in custom and not match[2]:
                raise InvalidProjectQuery
            if choices is not None and value not in ("", "__none__") and value not in choices:
                raise ProjectUnavailable
            if match[2]:
                custom.setdefault(fid, []).append(value)
            else:
                custom[fid] = value
    cleared = set()
    for key in clear:
        if key in ("comments", "issue_id") and attrs.get(key) == "":
            cleared.add(key)
        elif key.isdigit() and custom.get(identifier(key)) == "":
            cleared.add(int(key))
        else:
            raise InvalidProjectQuery
    for key, value in list(attrs.items()):
        if key in cleared:
            attrs[key] = ""
        elif not creating and not value.strip() and (not single or key in ("activity_id", "project_id")):
            del attrs[key]
        elif key == "issue_id" and value == "none":
            attrs[key] = ""
    if attrs.get("activity_id") and identifier(attrs["activity_id"]) not in available:
        raise ProjectUnavailable
    for fid, value in list(custom.items()):
        if isinstance(value, list):
            if creating and value and value[0] == "":
                value.pop(0)
            if len(set(value)) != len(value) or "" in value or "__none__" in value and len(value) > 1:
                raise InvalidProjectQuery
            if value == ["__none__"]:
                custom[fid] = []
        elif fid in cleared:
            custom[fid] = ""
        elif not creating and not value and (not single or fields[fid][1] is not None):
            del custom[fid]
        elif value == "__none__" and fields[fid][1] is not None:
            custom[fid] = ""
    if custom:
        attrs["custom_field_values"] = {str(fid): value for fid, value in custom.items()}
    if not attrs and not creating and not file_changes:
        raise InvalidProjectQuery
    return attrs


def log_projects(db, access):
    return {_id(pid): _text(name, required=True) for pid, name in _rows(db, """
        SELECT p.id,p.name FROM projects p WHERE p.status=1 AND EXISTS
            (SELECT 1 FROM enabled_modules m WHERE m.project_id=p.id AND m.name='time_tracking')
        ORDER BY p.lft,p.id
    """, (), MAX_VALUES) if pid in access.roles and access.permits(pid, "log_time")}
