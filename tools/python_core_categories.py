# SPDX-License-Identifier: GPL-2.0-or-later
"""Create, update and delete Redmine issue categories in one authenticated transaction."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from python_catalog import WriteOperation, _identity, document
from python_core_auth import authenticated_snapshot
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, query_parameters
from python_core_resources import categories, issue_resource_access
from python_core_writes import decode_body, identifier, unique_fields
from python_tracker_xml_route import _escape_text, _text

OPERATIONS = {
    "POST": WriteOperation.CREATE_CATEGORY,
    "PUT": WriteOperation.UPDATE_CATEGORY,
    "PATCH": WriteOperation.UPDATE_CATEGORY,
    "DELETE": WriteOperation.DELETE_CATEGORY,
}


@dataclass(frozen=True)
class CategoryResponse:
    status: int
    body: bytes = b""
    location: bytes | None = None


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


def _errors(db: sqlite3.Connection, uid: int, language: bytes, errors: list[str], fmt: str) -> CategoryResponse:
    locale = anonymous_locale(caller_language(db, uid, language_settings(db)), language)
    messages = []
    for key in errors:
        try:
            text = label(locale, key, indent=8)
        except ValueError:
            text = label("en", key, indent=8)
        messages.append(label(locale, "field_name") + " " + text.replace("%{count}", "60"))
    if fmt == "json":
        body = document("errors", messages, fmt)
    else:
        items = "".join(f"<error>{_escape_text(message)}</error>" for message in messages)
        body = f'<?xml version="1.0" encoding="UTF-8"?><errors type="array">{items}</errors>'.encode()
    return CategoryResponse(422, body)


def _delete(db: sqlite3.Connection, pid: int, cid: int, target: int | None) -> None:
    # Rails first reassigns within the project, then nullifies any remaining links.
    if target and db.execute("SELECT 1 FROM issue_categories WHERE project_id=? AND id=?", (pid, target)).fetchone():
        db.execute("UPDATE issues SET category_id=?, lock_version=lock_version+1 WHERE category_id=?", (target, cid))
    db.execute("UPDATE issues SET category_id=NULL, lock_version=lock_version+1 WHERE category_id=?", (cid,))
    db.execute("DELETE FROM issue_categories WHERE project_id=? AND id=?", (pid, cid))


def change_category(path: Path, route: re.Match, method: str, credential: tuple[bytes, bytes],
                    query: bytes, headers: list, body: bytes, language: bytes) -> CategoryResponse:
    attrs = _parameters(method, query, headers, body)
    with authenticated_snapshot(path, credential, operation=OPERATIONS[method]) as (db, caller):
        try:
            project, _, _, _ = issue_resource_access(db, route, caller, write=True)
        except ProjectNotFound:
            return CategoryResponse(404)
        except ProjectUnavailable:
            return CategoryResponse(403)
        pid = project["id"]
        cid = int(route["category"]) if route["category"] else None
        if method == "DELETE":
            _delete(db, pid, cid, attrs["target"])
            return CategoryResponse(204)

        current = db.execute("SELECT name,assigned_to_id FROM issue_categories WHERE id=?", (cid,)).fetchone()
        name = attrs.get("name", current["name"] if current else None)
        assignee = attrs.get("assigned_to_id", current["assigned_to_id"] if current else None)
        errors = []
        if not name or not name.strip():
            errors.append("blank")
        if db.execute("SELECT 1 FROM issue_categories WHERE project_id=? AND name=? AND id IS NOT ?",
                      (pid, name, cid)).fetchone():
            errors.append("taken")
        if name and len(name) > 60:
            errors.append("too_long")
        if errors:
            return _errors(db, caller.user["id"], language, errors, route["format"])
        if current:
            if (name, assignee) != tuple(current):
                db.execute("UPDATE issue_categories SET name=?, assigned_to_id=? WHERE id=?", (name, assignee, cid))
            return CategoryResponse(204)

        cid = db.execute("INSERT INTO issue_categories(project_id,name,assigned_to_id) VALUES(?,?,?)",
                         (pid, name, assignee)).lastrowid
        item = categories(db, _identity(project), str(cid), caller, language)[0]
        location = f"/issue_categories/{cid}".encode()
        return CategoryResponse(201, document("issue_category", item, route["format"]), location)
