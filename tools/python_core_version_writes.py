# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated version writes and sharing changes for plugin-free Redmine databases."""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

from python_catalog import MAX_ROWS, WriteOperation, document
from python_core_auth import Caller, authenticated_snapshot
from python_core_journals import IssueJournals
from python_core_projects import VERSION_SHARING, InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_resources import issue_project_access, issue_resource_access
from python_core_storage import FileChanges
from python_core_write_fields import decode_record, delete_fields, prepare_fields, save_fields
from python_core_versions import read_versions
from python_core_writes import FieldError, WriteResponse, validation_errors
from python_tracker_xml_route import _text

SHARING = ("none", "descendants", "hierarchy", "tree", "system")
OPERATIONS = {
    "POST": WriteOperation.CREATE_VERSION, "PUT": WriteOperation.UPDATE_VERSION,
    "PATCH": WriteOperation.UPDATE_VERSION, "DELETE": WriteOperation.DELETE_VERSION,
}
DEFAULTS = {"name": "", "description": "", "status": "open", "sharing": "none",
            "wiki_page_title": None, "effective_date": None}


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


def _delete(db, vid, storage):
    if db.execute("""
        SELECT 1 WHERE EXISTS (SELECT 1 FROM issues WHERE fixed_version_id=?)
        OR (? AND EXISTS (SELECT 1 FROM attachments WHERE container_type='Version' AND container_id=?))
        OR EXISTS (SELECT 1 FROM custom_values cv JOIN custom_fields f ON f.id=cv.custom_field_id
                   WHERE f.field_format='version' AND cv.value=?)
    """, (vid, storage.root is None, vid, str(vid))).fetchone():
        return WriteResponse(422)
    storage.remove_container(db, "Version", vid)
    delete_fields(db, "Version", vid)
    db.execute("UPDATE projects SET default_version_id=NULL WHERE default_version_id=?", (vid,))
    db.execute("DELETE FROM versions WHERE id=?", (vid,))
    return WriteResponse(204)


def _unshare(db, vid, caller, stamp):
    issues = db.execute("""
        SELECT i.id,i.assigned_to_id,i.fixed_version_id FROM issues i JOIN projects target ON target.id=i.project_id
        WHERE i.fixed_version_id=? AND NOT EXISTS (
            SELECT 1 FROM versions v JOIN projects owner ON owner.id=v.project_id WHERE v.id=?
    """ + VERSION_SHARING + ") ORDER BY i.id LIMIT ?", (vid, vid, MAX_ROWS + 1)).fetchall()
    unlink_versions(db, issues, caller, stamp)


def unlink_versions(db, issues, caller, stamp):
    if not issues:
        return
    if len(issues) > MAX_ROWS:
        raise ValueError("Bulk issue changes require Rails")
    history = IssueJournals(db, caller, stamp, fixed_version=True)
    for issue, assigned, vid in issues:
        db.execute("UPDATE issues SET fixed_version_id=NULL,updated_on=?,lock_version=lock_version+1 WHERE id=?",
                   (stamp, issue))
        history.add(issue, assigned, "attr", "fixed_version_id", str(vid), None)


def change_version(path: Path, route: re.Match, method: str, credential: tuple[bytes, bytes],
                   query: bytes, headers: list, body: bytes, language: bytes, *, host: bytes, files=None) -> WriteResponse:
    if query or method == "DELETE" and body:
        raise InvalidProjectQuery
    attrs = decode_record("version", headers, body)
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=OPERATIONS[method]) as (db, caller)):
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
            return _delete(db, vid, storage)
        now = datetime.now(UTC)
        stamp = now.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
        errors = []
        changes = prepare_fields(db, "Version", pid, vid, attrs, roles, caller.admin, now.date(), errors)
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
        save_fields(db, "Version", vid, changes)
        if attrs.get("default_project_version") == "1" or attrs.get("default_project_version") is True:
            db.execute("UPDATE projects SET default_version_id=? WHERE id=?", (vid, pid))
        if method != "POST":
            return WriteResponse(204)
        hours = "time_tracking" in modules and (caller.admin or "view_time_entries" in grants)
        item = read_versions(db, pid, str(vid), caller, roles, hours)[0]
        location = b"https://" + host + f"/versions/{vid}".encode()
        return WriteResponse(201, document("version", item, route["format"]), location)
