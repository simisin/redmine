# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated version writes and sharing changes for plugin-free Redmine databases."""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

from python_catalog import MAX_ROWS, WriteOperation, document
from python_core_auth import Caller, authenticated_snapshot
from python_core_custom_fields import _list_values
from python_core_projects import VERSION_SHARING, InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_resources import issue_project_access, issue_resource_access
from python_core_version_fields import prepare_fields, save_fields
from python_core_versions import read_versions
from python_core_watchers import insert_watcher, watcher_visible
from python_core_writes import FieldError, WriteResponse, decode_body, unique_fields, validation_errors
from python_tracker_xml_route import _text

SHARING = ("none", "descendants", "hierarchy", "tree", "system")
OPERATIONS = {
    "POST": WriteOperation.CREATE_VERSION, "PUT": WriteOperation.UPDATE_VERSION,
    "PATCH": WriteOperation.UPDATE_VERSION, "DELETE": WriteOperation.DELETE_VERSION,
}
DEFAULTS = {"name": "", "description": "", "status": "open", "sharing": "none",
            "wiki_page_title": None, "effective_date": None}


def _json(data):
    if not isinstance(data, dict) or set(data) != {"version"} or not isinstance(data["version"], dict):
        raise InvalidProjectQuery
    return data["version"]


def _scalar(node):
    if len(node) or (node.tail or "").strip():
        raise InvalidProjectQuery
    if node.attrib == {"nil": "true"} and not node.text:
        return None
    if node.attrib and node.attrib not in ({"type": "date"}, {"type": "string"}):
        raise InvalidProjectQuery
    return node.text or ""


def _xml(root):
    if root.tag != "version" or root.attrib or (root.text or "").strip():
        raise InvalidProjectQuery
    pairs = []
    for node in root:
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
            if value.attrib == {"type": "array"} and all(v.tag == "value" for v in value):
                raw = [_scalar(v) for v in value]
            else:
                raw = _scalar(value)
            fields.append({"id": field.attrib["id"], "value": raw})
        pairs.append((node.tag, fields))
    return unique_fields(pairs)


def _form(pairs):
    fields, custom = [], []
    for key, value in pairs:
        scalar = re.fullmatch(r"version\[([a-z_]+)\]", key)
        field = re.fullmatch(r"version\[custom_field_values\]\[([0-9]+)\]", key)
        if scalar:
            fields.append((scalar[1], value))
        elif field:
            custom.append((field[1], value))
        else:
            raise InvalidProjectQuery
    if custom:
        fields.append(("custom_field_values", unique_fields(custom)))
    return unique_fields(fields)


def _allowed_sharing(db, pid, caller, sharing):
    if sharing in ("none", "descendants"):
        return True
    if sharing == "system":
        return caller.admin
    if sharing not in ("hierarchy", "tree"):
        return False
    root = db.execute("""
        SELECT root.id FROM projects root JOIN projects p ON p.id=?
        WHERE root.parent_id IS NULL AND root.lft<=p.lft AND root.rgt>=p.rgt LIMIT 2
    """, (pid,)).fetchall()
    if len(root) != 1:
        raise ValueError("Ambiguous project root")
    try:
        issue_project_access(db, str(root[0][0]), caller, versions=True, write=True)
    except ProjectUnavailable:
        return False
    return True


def _attributes(db, pid, vid, attrs, caller, errors):
    current = DEFAULTS.copy()
    if vid is not None:
        current.update(db.execute("""
            SELECT name,description,status,sharing,wiki_page_title,effective_date FROM versions WHERE id=?
        """, (vid,)).fetchone())
    values = current.copy()
    for key, value in attrs.items():
        if key == "due_date":
            key = "effective_date"
        if key not in values:
            continue
        if key == "sharing" and (value == current[key] or not _allowed_sharing(db, pid, caller, value)):
            continue
        try:
            values[key] = _text(value)
        except ValueError as exc:
            raise InvalidProjectQuery from exc
    name = values["name"]
    if not name or not name.strip():
        errors.append(FieldError("name", "blank"))
    if db.execute("SELECT 1 FROM versions WHERE project_id=? AND name=? AND id IS NOT ?", (pid, name, vid)).fetchone():
        errors.append(FieldError("name", "taken"))
    for field, limit in (("name", 60), ("description", 255), ("wiki_page_title", 255)):
        if len(values[field] or "") > limit:
            errors.append(FieldError(field, "too_long", limit))
    raw = values["effective_date"]
    if raw and raw.strip():
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}( 00:00:00)?", raw):
                raise ValueError
            values["effective_date"] = date.fromisoformat(raw[:10]).isoformat()
        except ValueError:
            errors.append(FieldError("effective_date", "not_a_date"))
    else:
        values["effective_date"] = None
    if values["status"] not in ("open", "locked", "closed"):
        errors.append(FieldError("status", "inclusion"))
    return current, values


def _delete(db, vid):
    if db.execute("""
        SELECT 1 WHERE EXISTS (SELECT 1 FROM issues WHERE fixed_version_id=?)
        OR EXISTS (SELECT 1 FROM attachments WHERE container_type='Version' AND container_id=?)
        OR EXISTS (SELECT 1 FROM custom_values cv JOIN custom_fields f ON f.id=cv.custom_field_id
                   WHERE f.field_format='version' AND cv.value=?)
    """, (vid, vid, str(vid))).fetchone():
        return WriteResponse(422)
    if db.execute("""
        SELECT 1 FROM custom_values cv JOIN custom_fields f ON f.id=cv.custom_field_id
        WHERE cv.customized_type='Version' AND cv.customized_id=? AND f.field_format='attachment'
          AND cv.value IS NOT NULL AND cv.value<>''
    """, (vid,)).fetchone():
        raise ValueError("Attachment storage requires Rails")
    db.execute("UPDATE projects SET default_version_id=NULL WHERE default_version_id=?", (vid,))
    db.execute("DELETE FROM custom_values WHERE customized_type='Version' AND customized_id=?", (vid,))
    db.execute("DELETE FROM versions WHERE id=?", (vid,))
    return WriteResponse(204)


def _auto_watch(db, issue, user, action):
    if not user or not watcher_visible(db, issue, user, "add_issue_watchers"):
        return
    uid = user.user["id"]
    pref = db.execute("SELECT others FROM user_preferences WHERE user_id=?", (uid,)).fetchone()
    if pref:
        match = re.search(r"^:?auto_watch_on:\n((?:- [a-z_]+\n?)+)", pref[0] or "", re.M)
        options = _list_values("---\n" + match[1]) if match else []
    else:
        default = db.execute("SELECT value FROM settings WHERE name='default_users_auto_watch_on'").fetchone()
        options = _list_values(default[0]) if default else ["issue_created", "issue_contributed_to"]
    if action in options:
        insert_watcher(db, issue, uid)


def _unshare(db, vid, caller, stamp):
    issues = db.execute("""
        SELECT i.id,i.assigned_to_id FROM issues i JOIN projects target ON target.id=i.project_id
        WHERE i.fixed_version_id=? AND NOT EXISTS (
            SELECT 1 FROM versions v JOIN projects owner ON owner.id=v.project_id WHERE v.id=?
    """ + VERSION_SHARING + ") ORDER BY i.id LIMIT ?", (vid, vid, MAX_ROWS + 1)).fetchall()
    if not issues:
        return
    events = db.execute("SELECT value FROM settings WHERE name='notified_events'").fetchone()
    if len(issues) > MAX_ROWS or not events or {"issue_updated", "issue_fixed_version_updated"}.intersection(
            _list_values(events[0])):
        raise ValueError("Bulk issue changes or mail delivery require Rails")
    for issue, assigned in issues:
        db.execute("UPDATE issues SET fixed_version_id=NULL,updated_on=?,lock_version=lock_version+1 WHERE id=?",
                   (stamp, issue))
        journal = db.execute("""
            INSERT INTO journals(journalized_type,journalized_id,user_id,notes,created_on,updated_on,private_notes)
            VALUES('Issue',?,?,'',?,?,0)
        """, (issue, caller.user["id"], stamp, stamp)).lastrowid
        db.execute("""
            INSERT INTO journal_details(journal_id,property,prop_key,old_value,value)
            VALUES(?,'attr','fixed_version_id',?,NULL)
        """, (journal, str(vid)))
        _auto_watch(db, issue, caller, "issue_contributed_to")
        user = db.execute("SELECT id,admin FROM users WHERE id=? AND type='User' AND status=1", (assigned,)).fetchone()
        if user:
            _auto_watch(db, issue, Caller(user, None), "issue_assigned_to_me")


def change_version(path: Path, route: re.Match, method: str, credential: tuple[bytes, bytes],
                   query: bytes, headers: list, body: bytes, language: bytes, *, host: bytes) -> WriteResponse:
    if query or method == "DELETE" and body:
        raise InvalidProjectQuery
    attrs = decode_body(headers, body, json_fields=_json, xml_fields=_xml, form_fields=_form) if body else {}
    with authenticated_snapshot(path, credential, operation=OPERATIONS[method]) as (db, caller):
        try:
            project, roles, modules, grants = issue_resource_access(db, route, caller, versions=True, write=True)
        except ProjectNotFound:
            return WriteResponse(404)
        except ProjectUnavailable:
            return WriteResponse(403)
        if db.execute("SELECT 1 FROM settings WHERE name='webhooks_enabled' AND value='1'").fetchone():
            raise ValueError("Version webhooks require Rails")
        pid = project["id"]
        vid = int(route["version"]) if route["version"] else None
        if method == "DELETE":
            return _delete(db, vid)
        now = datetime.now(UTC)
        stamp = now.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
        errors = []
        changes = prepare_fields(db, pid, vid, attrs, roles, caller.admin, now.date(), errors)
        current, values = _attributes(db, pid, vid, attrs, caller, errors)
        if errors:
            return validation_errors(db, caller.user["id"], language, errors, route["format"])
        if vid is None:
            vid = db.execute("""
                INSERT INTO versions(project_id,name,description,status,sharing,wiki_page_title,effective_date,
                                     created_on,updated_on)
                VALUES(:pid,:name,:description,:status,:sharing,:wiki_page_title,:effective_date,:stamp,:stamp)
            """, dict(values, pid=pid, stamp=stamp)).lastrowid
        elif current != values or changes:
            db.execute("""
                UPDATE versions SET name=:name,description=:description,status=:status,sharing=:sharing,
                    wiki_page_title=:wiki_page_title,effective_date=:effective_date,updated_on=:stamp WHERE id=:vid
            """, dict(values, vid=vid, stamp=stamp))
            if SHARING.index(current["sharing"]) > SHARING.index(values["sharing"]):
                _unshare(db, vid, caller, stamp)
        save_fields(db, vid, changes)
        if attrs.get("default_project_version") == "1" or attrs.get("default_project_version") is True:
            db.execute("UPDATE projects SET default_version_id=? WHERE id=?", (vid, pid))
        if method != "POST":
            return WriteResponse(204)
        hours = "time_tracking" in modules and (caller.admin or "view_time_entries" in grants)
        item = read_versions(db, pid, str(vid), caller, roles, hours)[0]
        location = b"https://" + host + f"/versions/{vid}".encode()
        return WriteResponse(201, document("version", item, route["format"]), location)
