# SPDX-License-Identifier: GPL-2.0-or-later
"""Create, update and delete Redmine issue categories in one authenticated transaction."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from python_catalog import WriteOperation, _identity, document
from python_core_auth import authenticated_snapshot
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, query_parameters
from python_core_resources import categories, issue_resource_access
from python_core_writes import FieldError, WriteResponse, decode_body, identifier, unique_fields, validation_errors
from python_tracker_xml_route import _text

OPERATIONS = {
    "POST": WriteOperation.CREATE_CATEGORY,
    "PUT": WriteOperation.UPDATE_CATEGORY,
    "PATCH": WriteOperation.UPDATE_CATEGORY,
    "DELETE": WriteOperation.DELETE_CATEGORY,
}


def _json_fields(data) -> dict:
    if not isinstance(data, dict):
        raise InvalidProjectQuery
    return data


def _xml_fields(root) -> dict:
    if root.tag != "issue_category" or root.attrib or (root.text or "").strip():
        raise InvalidProjectQuery
    fields = []
    for field in root:
        if len(field) or (field.tail or "").strip():
            raise InvalidProjectQuery
        if field.attrib == {"nil": "true"} and not field.text:
            value = None
        elif not field.attrib or field.attrib == {"type": "integer"} and field.tag == "assigned_to_id":
            value = field.text or ""
        else:
            raise InvalidProjectQuery
        fields.append((field.tag, value))
    return {"issue_category": unique_fields(fields)}


def _form_fields(pairs) -> dict:
    fields = unique_fields(pairs)
    if all(re.fullmatch(r"issue_category\[[a-z_]+\]", key) for key in fields):
        return {"issue_category": {k.removeprefix("issue_category[")[:-1]: v for k, v in fields.items()}}
    return fields


def _parameters(method: str, query: bytes, headers: list, body: bytes) -> dict:
    params = decode_body(headers, body, json_fields=_json_fields, xml_fields=_xml_fields,
                         form_fields=_form_fields) if body else {}
    if method == "DELETE":
        allowed = {"reassign_to_id", "todo"}
        options = query_parameters(query, allowed)
        if params.keys() - allowed or params.keys() & options.keys():
            raise InvalidProjectQuery
        options.update(params)
        if options.get("todo") not in (None, "", "reassign", "nullify"):
            raise InvalidProjectQuery
        target = options.get("reassign_to_id")
        if target not in (None, ""):
            target = identifier(target)
        return {"target": target if options.get("todo") != "nullify" else None}
    if query or set(params) != {"issue_category"} or not isinstance(params["issue_category"], dict):
        raise InvalidProjectQuery
    # IssueCategory.safe_attributes ignores project_id and other non-editable attributes.
    attrs = params["issue_category"]
    result = {}
    if "name" in attrs:
        try:
            result["name"] = _text(attrs["name"])
        except ValueError as exc:
            raise InvalidProjectQuery from exc
    if "assigned_to_id" in attrs:
        uid = attrs["assigned_to_id"]
        result["assigned_to_id"] = None if uid in (None, "") else identifier(uid)
    return result


def _delete(db: sqlite3.Connection, pid: int, cid: int, target: int | None) -> None:
    # Rails first reassigns within the project, then nullifies any remaining links.
    if target and db.execute("SELECT 1 FROM issue_categories WHERE project_id=? AND id=?", (pid, target)).fetchone():
        db.execute("UPDATE issues SET category_id=?, lock_version=lock_version+1 WHERE category_id=?", (target, cid))
    db.execute("UPDATE issues SET category_id=NULL, lock_version=lock_version+1 WHERE category_id=?", (cid,))
    db.execute("DELETE FROM issue_categories WHERE project_id=? AND id=?", (pid, cid))


def change_category(path: Path, route: re.Match, method: str, credential: tuple[bytes, bytes],
                    query: bytes, headers: list, body: bytes, language: bytes) -> WriteResponse:
    attrs = _parameters(method, query, headers, body)
    with authenticated_snapshot(path, credential, operation=OPERATIONS[method]) as (db, caller):
        try:
            project, _, _, _ = issue_resource_access(db, route, caller, write=True)
        except ProjectNotFound:
            return WriteResponse(404)
        except ProjectUnavailable:
            return WriteResponse(403)
        cid = int(route["category"]) if route["category"] else None
        return save_category(db, caller, project, cid, attrs, method, language, route["format"])


def save_category(db, caller, project, cid, attrs, method, language, format_name):
    pid = project["id"]
    if method == "DELETE":
        _delete(db, pid, cid, attrs["target"])
        return WriteResponse(204)

    current = db.execute("SELECT name,assigned_to_id FROM issue_categories WHERE id=?", (cid,)).fetchone()
    name = attrs.get("name", current["name"] if current else None)
    assignee = attrs.get("assigned_to_id", current["assigned_to_id"] if current else None)
    errors = []
    if not name or not name.strip():
        errors.append(FieldError("name", "blank"))
    if db.execute("SELECT 1 FROM issue_categories WHERE project_id=? AND name=? AND id IS NOT ?",
                  (pid, name, cid)).fetchone():
        errors.append(FieldError("name", "taken"))
    if name and len(name) > 60:
        errors.append(FieldError("name", "too_long", 60))
    if errors:
        return validation_errors(db, caller.user["id"], language, errors, format_name)
    if current:
        if (name, assignee) != tuple(current):
            db.execute("UPDATE issue_categories SET name=?, assigned_to_id=? WHERE id=?", (name, assignee, cid))
        return WriteResponse(204)

    cid = db.execute("INSERT INTO issue_categories(project_id,name,assigned_to_id) VALUES(?,?,?)",
                     (pid, name, assignee)).lastrowid
    item = categories(db, _identity(project), str(cid), caller, language)[0]
    location = f"/issue_categories/{cid}".encode()
    return WriteResponse(201, document("issue_category", item, format_name), location)
