# SPDX-License-Identifier: GPL-2.0-or-later
"""Prepare, validate and persist custom values for standalone writes."""

from __future__ import annotations

import math
import re
import sqlite3
from collections import defaultdict
from datetime import date, timedelta

from python_catalog import MAX_ROWS, MAX_VALUES
from python_core_custom_attachments import check_issue_move_files, custom_file_filter
from python_core_custom_fields import _list_values, _settings
from python_core_projects import ISSUE_FIELD_SCOPE, VERSION_SHARING, InvalidProjectQuery, field_owner
from python_core_writes import FieldError, decode_body, identifier, unique_fields
from python_tracker_xml_route import _text


ARRAYS = {
    "user": {"group_ids": ("group_id", "id"), "notified_project_ids": ("project_id", "id")},
    "wiki_page": {"deleted_attachment_ids": ("deleted_attachment_id", "attachment_id", "id")},
    "issue": {"watcher_user_ids": ("watcher_user_id", "user_id", "id"),
              "deleted_attachment_ids": ("deleted_attachment_id", "attachment_id", "id")},
    "group": {"user_ids": ("user_id", "id")},
    "project": {"tracker_ids": ("tracker_id", "id"), "issue_custom_field_ids": ("issue_custom_field_id", "id"),
                "enabled_module_names": ("enabled_module_name", "name")},
}
BOOLEANS = {"journal": {"private_notes"}, "user": {"admin", "generate_password", "must_change_passwd", "send_information"}, "pref": {"hide_mail"},
            "issue": {"is_private", "private_notes"}, "group": {"twofa_required"}, "project": {"is_public", "inherit_members"}}
ATTACHABLE = {"wiki_page", "issue", "news", "document"}


def _json(data, name):
    if not isinstance(data, dict) or not isinstance(data.get(name), dict):
        raise InvalidProjectQuery
    if set(data) == {name}:
        return data[name]
    if name in ATTACHABLE and set(data) == {name, "attachments"} and "uploads" not in data[name]:
        return dict(data[name], uploads=data["attachments"])
    raise InvalidProjectQuery


def _scalar(node):
    if len(node) or (node.tail or "").strip():
        raise InvalidProjectQuery
    if node.attrib == {"nil": "true"} and not node.text:
        return None
    if node.attrib and node.attrib not in ({"type": "date"}, {"type": "string"}, {"type": "integer"}, {"type": "float"}):
        raise InvalidProjectQuery
    return node.text or ""


def _xml(root, name):
    if root.tag != name or root.attrib or (root.text or "").strip():
        raise InvalidProjectQuery
    pairs = []
    for node in root:
        if name in ATTACHABLE and node.tag == "uploads":
            if node.attrib != {"type": "array"} or (node.text or "").strip() or (node.tail or "").strip():
                raise InvalidProjectQuery
            uploads = []
            for upload in node:
                if upload.tag != "upload" or upload.attrib or (upload.text or "").strip() or (upload.tail or "").strip():
                    raise InvalidProjectQuery
                uploads.append(unique_fields([(part.tag, _scalar(part)) for part in upload]))
            pairs.append(("uploads", uploads))
            continue
        if node.tag in ARRAYS.get(name, {}):
            pairs.append((node.tag, _array(node, ARRAYS[name][node.tag])))
            continue
        if node.tag in BOOLEANS.get(name, ()) and node.attrib == {"type": "boolean"}:
            if len(node) or (node.tail or "").strip():
                raise InvalidProjectQuery
            pairs.append((node.tag, node.text))
            continue
        if node.tag != "custom_fields":
            pairs.append((node.tag, _scalar(node)))
            continue
        if node.attrib != {"type": "array"} or (node.text or "").strip() or (node.tail or "").strip():
            raise InvalidProjectQuery
        fields = []
        for field in node:
            if field.tag != "custom_field" or "id" not in field.attrib or len(field) != 1 or field[0].tag != "value":
                raise InvalidProjectQuery
            value = field[0]
            if name in ("issue", "time_entry") and len(value) and not value.attrib and not (value.text or "").strip():
                raw = unique_fields([(part.tag, _scalar(part)) for part in value])
            elif value.attrib == {"type": "array"} and all(v.tag == "value" for v in value):
                raw = [_scalar(v) for v in value]
            else:
                raw = _scalar(value)
            fields.append({"id": field.attrib["id"], "value": raw})
        pairs.append((node.tag, fields))
    return unique_fields(pairs)


def user_array(node):
    return _array(node, ARRAYS["group"]["user_ids"])


def _array(node, tags):
    if (node.attrib != {"type": "array"} or (node.text or "").strip() or (node.tail or "").strip()
            or any(child.tag not in tags for child in node)):
        raise InvalidProjectQuery
    return [_scalar(child) for child in node]


def _form(pairs, name, *, multiple_custom=False):
    fields, custom, arrays = [], [], defaultdict(list)
    uploads = defaultdict(list)
    multi = defaultdict(list)
    file_fields = defaultdict(list)
    file_slots = {}
    source = None
    for key, value in pairs:
        if name in ATTACHABLE:
            upload = re.fullmatch(rf"(attachments|{name}\[uploads\])\[([0-9]+)\]\[([a-z_]+)\]", key)
            if upload:
                if source and source != upload[1]:
                    raise InvalidProjectQuery
                source = upload[1]
                uploads[upload[2]].append((upload[3], value))
                continue
        if name in ("issue", "time_entry"):
            part = re.fullmatch(rf"{name}\[custom_field_values\]\[([0-9]+)\](?:\[(p?[0-9]{{1,19}})\])?\[([a-z_]+)\]", key)
            if part:
                fid, slot, key = part.groups()
                if key == "blank":
                    if slot:
                        raise InvalidProjectQuery
                elif file_slots.setdefault(fid, slot) != slot:
                    raise InvalidProjectQuery
                file_fields[fid].append((key, value))
                continue
        scalar = re.fullmatch(rf"{name}\[([a-z_]+)\]", key)
        field = re.fullmatch(rf"{name}\[custom_field_values\]\[([0-9]+)\](\[\])?", key)
        array = re.fullmatch(rf"{name}\[([a-z_]+)\]\[\]", key)
        if array and array[1] in ARRAYS.get(name, {}):
            arrays[array[1]].append(value)
        elif scalar:
            fields.append((scalar[1], value))
        elif field and field[2] and (multiple_custom or name in ("issue", "user")):
            multi[field[1]].append(value)
        elif field and not field[2]:
            custom.append((field[1], value))
        else:
            raise InvalidProjectQuery
    if uploads:
        fields.append(("uploads", {key: unique_fields(parts) for key, parts in uploads.items()}))
    custom.extend(multi.items())
    custom.extend((fid, unique_fields(parts)) for fid, parts in file_fields.items())
    if custom:
        fields.append(("custom_field_values", unique_fields(custom)))
    fields.extend(arrays.items())
    return unique_fields(fields)


def decode_creation(headers, body, params, options):
    """Extract controller options without exposing them as writable issue attributes."""
    def extract(pairs):
        fields = []
        for key, value in pairs:
            if key in options:
                if key in params or type(value) not in (str, int, bool):
                    raise InvalidProjectQuery
                params[key] = value
            else:
                fields.append((key, value))
        return fields

    def json_fields(data):
        if not isinstance(data, dict):
            raise InvalidProjectQuery
        fields = dict(extract(data.items()))
        if "copy_from" in params and not fields:
            return {}
        return _json(fields, "issue")

    if not body:
        return {}
    return decode_body(headers, body, json_fields=json_fields, xml_fields=lambda root: _xml(root, "issue"),
                       form_fields=lambda pairs: _form(extract(pairs), "issue"))


def decode_wiki(headers, body, params, *, preview=False):
    """Keep the controller's section selector separate from page attributes."""
    def fields(pairs, form):
        page, content = [], []
        for key, value in pairs:
            if key in ("section", "section_hash"):
                if key in params:
                    raise InvalidProjectQuery
                params[key] = value
            elif preview and key == "text":
                content.append(("content[text]", value) if form else ("content", {"text": value}))
            elif (form and key.startswith("content[")) or (not form and key == "content"):
                content.append((key, value))
            else:
                page.append((key, value))
        if not content:
            return _form(page, "wiki_page") if form else _json(dict(page), "wiki_page")
        if not preview and "section" not in params:
            raise InvalidProjectQuery
        attrs = _form(page, "wiki_page") if form else _json({"wiki_page": {}, **dict(page)}, "wiki_page")
        edit = _form(content, "content") if form else _json(unique_fields(content), "content")
        names = {"text", "version", "comments"}
        if attrs.keys() & names or edit.keys() - names:
            raise InvalidProjectQuery
        return {**attrs, **edit}

    def json_fields(data):
        if not isinstance(data, dict):
            raise InvalidProjectQuery
        return fields(data.items(), False)

    if not body:
        return {}
    return decode_body(headers, body, json_fields=json_fields, xml_fields=lambda root: _xml(root, "wiki_page"),
                       form_fields=lambda pairs: fields(pairs, True))


def decode_issue_update(headers, body):
    """Rails accepts time_entry alongside issue, never inside its attributes."""
    def json_fields(data):
        if not isinstance(data, dict):
            raise InvalidProjectQuery
        time = data.pop("time_entry", None)
        if time is not None and not isinstance(time, dict):
            raise InvalidProjectQuery
        return (_json(data, "issue") if data or time is None else {}), time

    def form_fields(pairs):
        issue, time = [], []
        for pair in pairs:
            (time if pair[0].startswith("time_entry[") else issue).append(pair)
        return _form(issue, "issue"), _form(time, "time_entry") if time else None

    if not body:
        return {}, None
    return decode_body(headers, body, json_fields=json_fields, xml_fields=lambda root: (_xml(root, "issue"), None),
                       form_fields=form_fields)


def decode_record(name: str, headers: list, body: bytes) -> dict:
    if not body:
        return {}
    return decode_body(headers, body, json_fields=lambda data: _json(data, name),
                       xml_fields=lambda root: _xml(root, name), form_fields=lambda pairs: _form(pairs, name))


def decode_files(headers: list, body: bytes, params: dict, *, attachments_only=False, wiki_form=False):
    """Accept a single file or the indexed attachments used by the Files form."""
    def form(pairs):
        fields, attachments = [], defaultdict(list)
        slot = r"p?[0-9]{1,19}" if wiki_form else r"[0-9]+"
        for key, value in pairs:
            if wiki_form and key == "attachments[dummy][file]" and not value:
                continue
            item = re.fullmatch(rf"attachments\[({slot})\]\[([a-z_]+)\]", key)
            if item:
                attachments[item[1]].append((item[2], value))
            else:
                fields.append((key, value))
        data = unique_fields(fields)
        version = {"version_id": data.pop("version_id")} if "version_id" in data else {}
        if attachments or wiki_form:
            if data:
                raise InvalidProjectQuery
            return dict(version, attachments={key: unique_fields(parts) for key, parts in attachments.items()})
        return dict(version, file=_form(data.items(), "file"))

    data = decode_body(headers, body, json_fields=lambda value: value,
                       xml_fields=lambda root: {"file": _xml(root, "file")}, form_fields=form)
    if not isinstance(data, dict):
        raise InvalidProjectQuery
    if attachments_only and set(data) != {"attachments"}:
        raise InvalidProjectQuery
    versions = [source["version_id"] for source in (params, data) if "version_id" in source]
    if data.keys() - {"version_id"} == {"file"} and isinstance(data["file"], dict):
        item = data["file"]
        if "version_id" in item:
            versions.append(item.pop("version_id"))
        uploads = [item]
    elif data.keys() - {"version_id"} == {"attachments"}:
        uploads = data["attachments"]
    else:
        raise InvalidProjectQuery
    if len(versions) > 1:
        raise InvalidProjectQuery
    version = versions[0] if versions else None
    if isinstance(version, str) and not version.strip():
        version = None
    return (None if version is None else identifier(version)), uploads


def _values(attrs: dict) -> dict:
    if "custom_fields" in attrs:
        rows = attrs["custom_fields"]
        if not isinstance(rows, list) or "custom_field_values" in attrs:
            raise InvalidProjectQuery
        if any(not isinstance(r, dict) or "id" not in r or "value" not in r for r in rows):
            raise InvalidProjectQuery
        return unique_fields([(identifier(r["id"]), r["value"]) for r in rows])
    data = attrs.get("custom_field_values", {})
    if not isinstance(data, dict):
        raise InvalidProjectQuery
    return unique_fields([(identifier(k), v) for k, v in data.items()])


def _string(value) -> str:
    if value is None:
        return ""
    if type(value) in (int, float, bool):
        if isinstance(value, float) and not math.isfinite(value):
            raise InvalidProjectQuery
        return str(value).lower()
    try:
        return _text(value)
    except ValueError as exc:
        raise InvalidProjectQuery from exc


def _valid_record(db, pid, field, value):
    if not re.fullmatch("[1-9][0-9]{0,18}", value):
        return False
    if field["field_format"] == "enumeration":
        return db.execute("SELECT 1 FROM custom_field_enumerations WHERE custom_field_id=? AND active=TRUE AND id=?",
                          (field["id"], value)).fetchone() is not None
    settings = _settings(field["format_store"])
    if field["field_format"] == "user":
        roles = settings.get("user_role")
        return any(not roles or str(row[0]) in roles for row in db.execute("""
            SELECT mr.role_id FROM users u JOIN members m ON m.user_id=u.id
            JOIN member_roles mr ON mr.member_id=m.id
            WHERE u.type='User' AND u.status=1 AND m.project_id=? AND u.id=?
        """, (pid, value)))
    statuses = settings.get("version_status")
    row = db.execute("""
        SELECT v.status FROM versions v JOIN projects owner ON owner.id=v.project_id
        JOIN projects target ON target.id=? WHERE v.id=? AND owner.status<>9
    """ + VERSION_SHARING, (pid, value)).fetchone()
    return row is not None and (not statuses or row[0] in statuses)


def _validate(db, pid, field, values, previous):
    kind = field["field_format"]
    name = field["name"]
    errors = []
    for value in values:
        if value in (None, ""):
            continue
        if kind in ("string", "text", "link"):
            if field["regexp"]:
                raise ValueError("Ruby regular expressions require Rails")
            if field["min_length"] and len(value) < field["min_length"]:
                errors.append(FieldError(name, "too_short", field["min_length"], custom=True))
            if field["max_length"] and len(value) > field["max_length"]:
                errors.append(FieldError(name, "too_long", field["max_length"], custom=True))
        elif kind == "int":
            if not re.fullmatch(r"[+-]?[0-9]+", value.strip()):
                errors.append(FieldError(name, "not_a_number", custom=True))
        elif kind == "progressbar":
            number = value.strip()
            if not re.fullmatch("[0-9]*", number):
                errors.append(FieldError(name, "not_a_number", custom=True))
            prefix = re.match(r"[+-]?[0-9]+", number)
            if prefix and not 0 <= int(prefix[0]) <= 100:
                errors.append(FieldError(name, "invalid", custom=True))
        elif kind == "float":
            try:
                if not math.isfinite(float(value)):
                    raise ValueError
            except ValueError:
                errors.append(FieldError(name, "invalid", custom=True))
        elif kind == "date":
            try:
                if date.fromisoformat(value).isoformat() != value:
                    raise ValueError
            except ValueError:
                errors.append(FieldError(name, "not_a_date", custom=True))
        elif kind == "list":
            if value not in previous and value not in _list_values(field["possible_values"]):
                errors.append(FieldError(name, "inclusion", custom=True))
        elif kind in ("user", "version", "enumeration"):
            if value not in previous and not _valid_record(db, pid, field, value):
                errors.append(FieldError(name, "inclusion", custom=True))
        elif kind != "bool":
            raise ValueError("Unsupported custom field format")
    if not errors and field["is_required"] and not any(v and v.strip() for v in values):
        errors.append(FieldError(name, "blank", custom=True))
    return list(dict.fromkeys(errors))


ISSUE_CUSTOM_SCOPE = """
    AND (is_for_all=TRUE OR id IN (SELECT custom_field_id FROM custom_fields_projects WHERE project_id=?))
    AND id IN (SELECT custom_field_id FROM custom_fields_trackers WHERE tracker_id=?)
"""


def field_default(field, today):
    default = field["default_value"]
    if default and field["field_format"] == "date":
        if _settings(field["format_store"]).get("default_value_mode") == "date_offset":
            return (today + timedelta(days=int(default))).isoformat()
    return default


def prepare_fields(db: sqlite3.Connection, model: str, pid: int | None, record_id: int | None, attrs: dict,
                   roles: list, admin: bool, today: date, errors: list[FieldError], *,
                   tracker=None, rules=None, moved_from=None, copied=None, field_files=None,
                   personal_controls=None) -> dict:
    """Apply field visibility before validating submitted data or replacing stored rows."""
    requested = _values(attrs)
    validate = record_id is None or moved_from is not None or "custom_fields" in attrs or "custom_field_values" in attrs
    scope = ""
    bindings = [model + "CustomField"]
    if personal_controls is not None:
        if model != "User" or record_id is None or requested.keys() - personal_controls.keys():
            raise InvalidProjectQuery
        scope = "AND editable=TRUE"
    if model == "Issue":
        scope = ISSUE_CUSTOM_SCOPE
        bindings.extend((pid, tracker))
    fields = db.execute(f"""
        SELECT id,name,visible,multiple,field_format,default_value,format_store,possible_values,
               is_required,custom_fields.regexp,min_length,max_length
        FROM custom_fields WHERE type=? {scope} ORDER BY position,id LIMIT ?
    """, (*bindings, MAX_ROWS + 1)).fetchall()
    existing = defaultdict(list)
    rows = db.execute("""
        SELECT id,custom_field_id,value FROM custom_values
        WHERE customized_type=? AND customized_id=? ORDER BY id LIMIT ?
    """, (field_owner(model), record_id, MAX_VALUES + 1)).fetchall()
    if len(fields) > MAX_ROWS or len(rows) > MAX_VALUES:
        raise ValueError("Too many custom fields")
    for row in rows:
        existing[row["custom_field_id"]].append(row)
    role_ids = {r["id"] for r in roles}
    changes = {}
    source = {}
    if moved_from is not None:
        # Journal#start snapshots source fields in display order. New fields follow them.
        original = db.execute(f"""
            SELECT id,field_format,multiple FROM custom_fields WHERE type='IssueCustomField' {scope}
            ORDER BY position,id LIMIT ?
        """, (*moved_from, MAX_ROWS + 1)).fetchall()
        if len(original) > MAX_ROWS:
            raise ValueError("Too many source fields")
        source = dict.fromkeys(row["id"] for row in original)
        destination = {field["id"] for field in fields}
        check_issue_move_files(db, original, fields, existing)
        for fid, old in existing.items():
            if fid not in destination:
                if fid not in source:
                    raise ValueError("Unmapped custom values require Rails")
                # No retained choices. save_fields removes only the old row IDs.
                changes[fid] = (old, [], True)
    for field in fields:
        fid = field["id"]
        if personal_controls is not None:
            if fid not in personal_controls:
                continue
            visible = True
        else:
            visible = admin or field["visible"] or any(r[0] in role_ids for r in db.execute(
                "SELECT role_id FROM custom_fields_roles WHERE custom_field_id=?", (fid,)))
        rule = (rules or {}).get(str(fid))
        if rule == "readonly":
            visible = False
        elif rule == "required":
            field = dict(field, is_required=True)
        old = existing[fid]
        previous = [r["value"] for r in old]
        if visible and fid in requested:
            raw = requested[fid]
            if field["field_format"] == "attachment" and field_files is not None:
                # Rails clears a scalar file ID on a copy. Structured uploads still require validation.
                if copied is not None and isinstance(raw, str):
                    raw = ""
                before = len(errors)
                values = [field_files.resolve(field, old, raw, errors)]
                if len(errors) != before:
                    # Rails checks presence only after the file format has passed validation.
                    continue
            elif isinstance(raw, list):
                if not field["multiple"]:
                    errors.append(FieldError(field["name"], "invalid", custom=True))
                    continue
                values = list(dict.fromkeys(filter(None, map(_string, raw)))) or [""]
            else:
                values = [_string(raw)]
        elif copied and fid in copied:
            values = copied[fid]
        elif record_id is None or (moved_from is not None and fid not in source and not old):
            values = [field_default(field, today)]
        else:
            # Rails materializes fields added after creation without applying their defaults.
            values = previous or [None]
        attachment = field["field_format"] == "attachment"
        if attachment and previous != values and any(previous + values):
            if field_files is None or fid not in field_files.changes:
                raise ValueError("Attachment storage requires Rails")
        if (validate or rule == "required") and (visible or model == "Version"):
            if attachment and (field_files is not None or moved_from is not None):
                if field["is_required"] and not any(values):
                    errors.append(FieldError(field["name"], "blank", custom=True))
            else:
                errors.extend(_validate(db, pid, field, values, previous))
        if previous != values:
            changes[fid] = (old, values, field["multiple"])
    if personal_controls is not None:
        delta = sum(len(values) - len(old) for old, values, _ in changes.values())
        if len(rows) + delta > MAX_VALUES:
            raise ValueError("Too many account field values")
    if source:
        changes = {fid: changes[fid] for fid in source if fid in changes} | changes
    return changes


def materialize_issue_fields(db, iid):
    # Saving an existing issue materializes missing rows without new-issue defaults.
    missing = db.execute(f"""
        SELECT f.id {ISSUE_FIELD_SCOPE} AND i.id=? AND NOT EXISTS (
            SELECT 1 FROM custom_values v WHERE v.customized_type='Issue'
            AND v.customized_id=i.id AND v.custom_field_id=f.id
        ) ORDER BY f.position,f.id
    """, (iid,)).fetchmany(MAX_ROWS + 1)
    if len(missing) > MAX_ROWS:
        raise ValueError("Too many missing issue fields")
    db.executemany("""
        INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value)
        VALUES('Issue',?,?,NULL)
    """, [(iid, fid) for fid, in missing])
    return bool(missing)


def save_fields(db: sqlite3.Connection, model: str, record_id: int, changes: dict) -> None:
    for fid, (rows, values, multiple) in changes.items():
        if rows and not multiple:
            if len(rows) != 1:
                raise ValueError("Ambiguous custom value")
            db.execute("UPDATE custom_values SET value=? WHERE id=?", (values[0], rows[0]["id"]))
            continue
        # Redmine preserves the IDs of retained choices in multi-value fields.
        pending = dict.fromkeys(values)
        for row in rows:
            if row["value"] in pending:
                del pending[row["value"]]
            else:
                db.execute("DELETE FROM custom_values WHERE id=?", (row["id"],))
        db.executemany("""
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value) VALUES(?,?,?,?)
        """, [(field_owner(model), record_id, fid, value) for value in pending])


def delete_fields(db: sqlite3.Connection, model: str, record_id: int, storage) -> None:
    values = "customized_type=? AND customized_id=?"
    args = (field_owner(model), record_id)
    custom = custom_file_filter(db, values, args, model=model)
    files = db.execute(f"SELECT id FROM attachments WHERE {custom} ORDER BY id LIMIT ?",
                       (*args, MAX_VALUES + 1))
    storage.remove(db, [row[0] for row in files])
    db.execute(f"DELETE FROM custom_values WHERE {values}", args)
    if db.execute(f"SELECT 1 FROM custom_values WHERE {values} LIMIT 1", args).fetchone():
        raise ValueError("Incomplete custom value deletion")
