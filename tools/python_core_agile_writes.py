# SPDX-License-Identifier: GPL-2.0-or-later
"""Rails-compatible sprint events, assignments and board limits in the caller's transaction."""

import json
import re
from datetime import UTC, date, datetime

from python_catalog import WriteOperation
from python_core_field_forms import revision
from python_core_issue_moves import editable
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

MAX_SPRINTS = 4096
FIELDS = ("name", "starts_on", "ends_on", "state")
TRANSITIONS = {"start": ("planned", "active", "started"), "close": ("active", "closed", "closed"),
               "reopen": ("closed", "active", "reopened")}


class FormError(ValueError):
    """A correctable input error reported before any mutation."""


def submission(route, method, headers, body, host, *, session=None):
    check_form_request(headers, host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields,
                         max_form_fields=6 if session else 5)
    if session:
        if method != "POST":
            raise ProjectUnavailable
        session.check_form_token(route.string, fields.pop("authenticity_token", ""))
    if route["card"]:
        if method != "POST":
            raise InvalidProjectQuery
        operation, allowed = WriteOperation.UPDATE_ISSUE, {"status_id", "page", "sprint"}
    elif route["status"]:
        operation, allowed = WriteOperation.SET_BOARD_LIMIT, {"maximum_issues"}
    elif route["issue"]:
        operation, allowed = WriteOperation.ASSIGN_SPRINT, {"project_sprint_id"}
    elif route["action"]:
        operation, allowed = WriteOperation.TRANSITION_SPRINT, set()
    else:
        operation = WriteOperation.EDIT_SPRINT if route["sid"] else WriteOperation.CREATE_SPRINT
        allowed = {f"project_sprint[{field}]" for field in FIELDS[:3]}
    if operation is not WriteOperation.CREATE_SPRINT:
        if method == "POST" and (fields.pop("_method", "") != "patch" or not fields.get("revision")):
            raise InvalidProjectQuery
        if "revision" in fields:
            allowed.add("revision")
    if operation is WriteOperation.EDIT_SPRINT and method == "PATCH":
        if not fields.keys() - {"revision"} or fields.keys() - allowed:
            raise InvalidProjectQuery
    elif fields.keys() != allowed:
        raise InvalidProjectQuery
    return operation, fields


def _stamp():
    return datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")


def sprint_revision(sprint, token=None):
    return revision(token, sprint["project_id"], sprint["id"], *(sprint[k] for k in FIELDS), sprint["updated_at"])


def _dates(values):
    try:
        start, end = (date.fromisoformat(values[field]) for field in FIELDS[1:3])
        if (start.isoformat(), end.isoformat()) != (values["starts_on"], values["ends_on"]):
            raise ValueError
    except ValueError as error:
        raise FormError("Enter both dates in YYYY-MM-DD format.") from error
    if end < start:
        raise FormError("The end date must be on or after the start date.")


def save_sprint(db, caller, pid, sprint, action, form, base):
    before = {}
    now = _stamp()
    if sprint:
        sprint_revision(sprint, form.get("revision"))
        before = {key: sprint[key] for key in FIELDS}
        sid = sprint["id"]
    if action:
        expected, state, event = TRANSITIONS[action]
        if before["state"] != expected:
            return WriteResponse(409)
        after = dict(before, state=state)
        db.execute("UPDATE project_sprints SET state=?,updated_at=? WHERE project_id=? AND id=?",
                   (state, now, pid, sid))
    else:
        if before.get("state") == "closed":
            raise ProjectUnavailable
        after = dict(before)
        for field in FIELDS[:3]:
            key = f"project_sprint[{field}]"
            if key in form:
                after[field] = form[key].strip()
        after["state"] = before.get("state", "planned")
        name = after["name"]
        if not 1 <= len(name) <= 100 or not name.isprintable():
            raise FormError("Use a sprint name of 1 to 100 printable characters.")
        _dates(after)
        if db.execute("SELECT 1 FROM project_sprints WHERE project_id=? AND id<>? AND lower(name)=lower(?)",
                      (pid, sid if sprint else 0, name)).fetchone():
            raise FormError("A sprint with this name already exists.")
        values = (name, after["starts_on"], after["ends_on"])
        if not sprint:
            count = db.execute("SELECT count(*) FROM project_sprints WHERE project_id=?", (pid,)).fetchone()[0]
            if count >= MAX_SPRINTS:
                raise FormError(f"The standalone reader supports up to {MAX_SPRINTS} sprints per project.")
            event = "created"
            sid = db.execute("INSERT INTO project_sprints(project_id,name,starts_on,ends_on,state,created_at,updated_at)"
                             " VALUES(?,?,?,?,'planned',?,?)", (pid, *values, now, now)).lastrowid
        elif before != after:
            event = "edited"
            db.execute("UPDATE project_sprints SET name=?,starts_on=?,ends_on=?,updated_at=? WHERE project_id=? AND id=?",
                       (*values, now, pid, sid))
    changes = {k: [before.get(k), v] for k, v in after.items() if before.get(k) != v}
    if changes:
        db.execute("INSERT INTO project_sprint_events(project_sprint_id,actor_id,actor_login,event_type,"
                   "changes_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                   (sid, caller.uid, caller.user["login"], event,
                    json.dumps(changes, ensure_ascii=False, separators=(",", ":")), now, now))
    target = f"{base}/sprints/{sid}" if sprint else base + "/backlog"
    return WriteResponse(302, location=target.encode())


def save_limit(db, pid, status, form, base):
    current = db.execute("SELECT maximum_issues FROM issue_board_limits WHERE project_id=? AND issue_status_id=?",
                         (pid, status)).fetchone()
    revision(form.get("revision"), pid, status, current[0] if current else None)
    value = form["maximum_issues"].strip()
    if not value:
        db.execute("DELETE FROM issue_board_limits WHERE project_id=? AND issue_status_id=?", (pid, status))
    elif not re.fullmatch("[1-9][0-9]{0,4}", value) or int(value) > 10000:
        raise FormError("Enter a whole number from 1 to 10000, or leave the field blank.")
    elif not current:
        now = _stamp()
        db.execute("INSERT INTO issue_board_limits(project_id,issue_status_id,maximum_issues,created_at,updated_at)"
                   " VALUES(?,?,?,?,?)", (pid, status, int(value), now, now))
    elif int(value) != current[0]:
        db.execute("UPDATE issue_board_limits SET maximum_issues=?,updated_at=? WHERE project_id=? AND issue_status_id=?",
                   (int(value), _stamp(), pid, status))
    return WriteResponse(302, location=(base + "/board/limits").encode())


def assign(db, access, pid, iid, form, base):
    visible, args = access.visible()
    issue = db.execute("SELECT i.id,i.project_id,i.tracker_id,i.author_id,s.is_closed FROM issues i "
                       "JOIN issue_statuses s ON s.id=i.status_id WHERE i.project_id=? AND i.id=? AND " + visible,
                       (pid, iid, *args)).fetchone()
    if not issue:
        raise ProjectNotFound
    if issue["is_closed"] or not editable(access, issue):
        raise ProjectUnavailable
    raw = form["project_sprint_id"].strip()
    target = identifier(raw) if raw else None
    row = db.execute("SELECT project_sprint_id FROM issue_sprint_assignments WHERE issue_id=?", (iid,)).fetchone()
    current = row[0] if row else None
    for sid in {current, target} - {None}:
        sprint = db.execute("SELECT state FROM project_sprints WHERE project_id=? AND id=?", (pid, sid)).fetchone()
        if not sprint:
            raise ProjectNotFound
        if sprint[0] not in ("planned", "active"):
            raise ProjectUnavailable
    revision(form.get("revision"), pid, iid, current)
    now = _stamp()
    if target is None:
        db.execute("DELETE FROM issue_sprint_assignments WHERE issue_id=?", (iid,))
    elif current is None:
        db.execute("INSERT INTO issue_sprint_assignments(issue_id,project_sprint_id,created_at,updated_at)"
                   " VALUES(?,?,?,?)", (iid, target, now, now))
    elif current != target:
        db.execute("UPDATE issue_sprint_assignments SET project_sprint_id=?,updated_at=? WHERE issue_id=?",
                   (target, now, iid))
    return WriteResponse(302, location=(base + "/backlog").encode())
