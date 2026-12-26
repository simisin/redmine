# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated issue relation changes on plugin-free Redmine databases."""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from python_catalog import WriteOperation, document
from python_core_auth import authenticated_snapshot
from python_core_issue_includes import RELATION_TYPES, relation_item
from python_core_issue_mail import enqueue_update
from python_core_issues import project_access
from python_core_journals import IssueJournals
from python_core_projects import InvalidProjectQuery
from python_core_schedule import Schedule, circular
from python_core_webhooks import enqueue_issue
from python_core_writes import FieldError, WriteResponse, decode_body, unique_fields, validation_errors

REVERSE = {"duplicated": "duplicates", "blocked": "blocks", "follows": "precedes", "copied_from": "copied_to"}
OTHER = {**REVERSE, **{v: k for k, v in REVERSE.items()}, "relates": "relates"}


def _json(data):
    if not isinstance(data, dict) or set(data) != {"relation"} or not isinstance(data["relation"], dict):
        raise InvalidProjectQuery
    return data["relation"]


def _xml(root):
    if root.tag != "relation" or root.attrib or (root.text or "").strip():
        raise InvalidProjectQuery
    fields = []
    for node in root:
        if len(node) or (node.tail or "").strip() or node.attrib not in ({}, {"type": "integer"}):
            raise InvalidProjectQuery
        fields.append((node.tag, node.text or ""))
    return unique_fields(fields)


def _form(pairs):
    fields = []
    targets = []
    for key, value in pairs:
        if key == "relation[issue_to_id][]":
            targets.append(value)
            continue
        match = re.fullmatch(r"relation\[([a-z_]+)\]", key)
        if not match:
            raise InvalidProjectQuery
        fields.append((match[1], value))
    if targets:
        fields.append(("issue_to_id", targets))
    return unique_fields(fields)


def _targets(value):
    if isinstance(value, str):
        value = [s for s in value.split(",") if s.strip()]
    if not isinstance(value, list):
        value = [value]
    if len(value) > 100:
        raise InvalidProjectQuery
    targets = []
    for raw in value or [None]:
        if raw is not None and type(raw) not in (int, str):
            raise InvalidProjectQuery
        match = re.fullmatch("#?([0-9]{1,19})", str(raw).strip())
        iid = int(match[1]) if match else 0
        targets.append(iid if 0 < iid < 2**63 else None)
    return targets


def _delay(raw, errors):
    if raw is None or isinstance(raw, str) and not raw.strip():
        return 0
    if type(raw) not in (str, float, int):
        raise InvalidProjectQuery
    try:
        number = Decimal(str(raw))
        if not number.is_finite() or not -(2**31) <= number < 2**31:
            raise InvalidOperation
        return int(number)
    except InvalidOperation:
        errors.append(FieldError("delay", "not_a_number"))
        return 0


def _exists(db, a, b):
    return db.execute("SELECT 1 FROM issue_relations WHERE issue_from_id=? AND issue_to_id=?", (a, b)).fetchone()


def _validate(db, source, target, kind, raw_delay):
    errors = []
    if not target:
        errors.append(FieldError("issue_to", "blank"))
    if not kind or not kind.strip():
        errors.append(FieldError("relation_type", "blank"))
    if kind not in RELATION_TYPES:
        errors.append(FieldError("relation_type", "inclusion"))
    delay = _delay(raw_delay, errors)
    if not target:
        return errors, source, target, kind, delay
    a, b = source["id"], target["id"]
    if _exists(db, a, b):
        errors.append(FieldError("issue_to", "taken"))
    if a == b:
        errors.append(FieldError("issue_to", "invalid"))
    if source["project_id"] != target["project_id"] and not db.execute(
            "SELECT 1 FROM settings WHERE name='cross_project_issue_relations' AND value='1'").fetchone():
        errors.append(FieldError("issue_to", "not_same_project"))
    for issue in (source, target):
        if any(type(issue[key]) is not int for key in ("root_id", "lft", "rgt")) or issue["lft"] >= issue["rgt"]:
            raise ValueError("Invalid issue tree")
    ancestor = source["root_id"] == target["root_id"] and (
        source["lft"] < target["lft"] and source["rgt"] > target["rgt"] or
        target["lft"] < source["lft"] and target["rgt"] > source["rgt"]
    )
    # Rails checks uniqueness in the requested direction before canonicalizing the pair.
    cycle = kind == "relates" and _exists(db, b, a)
    if kind in REVERSE or kind == "relates" and a > b:
        source, target = target, source
        kind = REVERSE.get(kind, kind)
        a, b = b, a
    if cycle or kind in ("precedes", "blocks") and circular(db, a, b, kind):
        errors.append(FieldError("base", "circular_dependency"))
    if ancestor:
        errors.append(FieldError("base", "cant_link_an_issue_with_a_descendant"))
    if not errors and _exists(db, a, b):
        errors.append(FieldError("base", "taken"))
    return errors, source, target, kind, delay if kind == "precedes" else None


def _issue(db, access, iid):
    visible, args = access.visible()
    return db.execute(f"""
        SELECT i.id,i.project_id,i.root_id,i.lft,i.rgt,i.start_date,i.due_date,i.assigned_to_id,
               p.status,({visible}) AS allowed FROM issues i LEFT JOIN projects p ON p.id=i.project_id
        WHERE i.id=?
    """, (*args, iid)).fetchone()


def _manages(access, issue):
    return issue["status"] == 1 and access.permits(issue["project_id"], "manage_issue_relations")


class _RelationHistory(IssueJournals):
    """Keep the controller's source journal across successful targets."""

    def __init__(self, db, caller, source_id=None):
        stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
        super().__init__(db, caller, stamp)
        self.source_id = source_id
        self.source_journal = None
        self.updated = {}
        self.scheduled = {}

    def record_dates(self, issue, assigned, details):
        super().record_dates(issue, assigned, details)
        self.scheduled[issue] = self.ids[issue]

    def record(self, source, target, kind, *, removed=False):
        for issue, other, label in ((source, target, kind), (target, source, OTHER[kind])):
            value = str(other["id"])
            self.add(issue["id"], issue["assigned_to_id"], "relation", label,
                     value if removed else None, None if removed else value)

        # Journal mail runs once per new journal. A relation alone never saves the issue.
        for iid, jid in self.ids.items():
            if jid != self.source_journal:
                enqueue_update(self.db, iid, self.caller, jid)
        if self.updated and self.db.execute(
                "SELECT 1 FROM settings WHERE name='webhooks_enabled' AND value='1'").fetchone():
            for iid, pid in self.updated.items():
                enqueue_issue(self.db, {"id": pid}, iid, event="issue.updated", journal=self.scheduled.get(iid))
        self.updated.clear()
        self.scheduled.clear()
        if self.source_id is not None:
            self.source_journal = self.ids[self.source_id]
            self.ids = {self.source_id: self.source_journal}


def _delete(db, access, caller, rid):
    row = db.execute("SELECT * FROM issue_relations WHERE id=?", (rid,)).fetchone()
    if not row:
        return WriteResponse(404)
    ends = [_issue(db, access, row[key]) for key in ("issue_from_id", "issue_to_id")]
    if not all(i and i["allowed"] for i in ends) or not any(_manages(access, i) for i in ends):
        return WriteResponse(403)
    if row["relation_type"] not in OTHER:
        raise ValueError("Unknown relation type")
    history = _RelationHistory(db, caller)
    db.execute("DELETE FROM issue_relations WHERE id=?", (rid,))
    history.record(*ends, row["relation_type"], removed=True)
    return WriteResponse(204)


def insert_relation(db, history, left, right, stored, delay, schedule=None):
    if stored == "precedes":
        if schedule is None:
            schedule = Schedule(db, history.stamp, history.record_dates, updated=history.updated)
        schedule.follow(left["due_date"] or left["start_date"], right["id"], delay)
    rid = db.execute("""
        INSERT INTO issue_relations(issue_from_id,issue_to_id,relation_type,delay) VALUES(?,?,?,?)
    """, (left["id"], right["id"], stored, delay)).lastrowid
    history.record(left, right, stored)
    return rid, schedule


def create_relations(db, access, caller, issue, targets, kind, raw_delay):
    """Share one source journal and schedule, recording a result for every requested target."""
    history = schedule = None
    results = []
    for iid in targets:
        target = _issue(db, access, iid) if iid else None
        errors, left, right, stored, delay = _validate(
            db, issue, target if target and target["allowed"] else None, kind, raw_delay
        )
        rid = None
        if not errors:
            if history is None:
                history = _RelationHistory(db, caller, issue["id"])
            rid, schedule = insert_relation(db, history, left, right, stored, delay, schedule)
        results.append((rid, errors))
    return results


def change_relation(path: Path, route: re.Match, method: str, credential: tuple[bytes, bytes],
                    query: bytes, headers: list, body: bytes, language: bytes, *, host: bytes) -> WriteResponse:
    if query or method == "DELETE" and body:
        raise InvalidProjectQuery
    attrs = decode_body(headers, body, json_fields=_json, xml_fields=_xml, form_fields=_form) if body else {}
    kind = attrs.get("relation_type", "relates")
    if kind is not None and not isinstance(kind, str):
        raise InvalidProjectQuery
    targets = _targets(attrs.get("issue_to_id"))
    identifier = int(route["id"] or route["issue"])
    operation = WriteOperation.DELETE_RELATION if method == "DELETE" else WriteOperation.CREATE_RELATION
    with authenticated_snapshot(path, credential, operation=operation) as (db, caller):
        if not 0 < identifier < 2**63:
            return WriteResponse(404)
        access = project_access(db, caller=caller)
        if method == "DELETE":
            return _delete(db, access, caller, identifier)
        issue = _issue(db, access, identifier)
        if not issue:
            return WriteResponse(404)
        if not issue["allowed"] or not _manages(access, issue):
            return WriteResponse(403)
        # The API reports the last target. Earlier valid targets survive later validation errors.
        rid, errors = create_relations(db, access, caller, issue, targets, kind, attrs.get("delay"))[-1]
        if errors:
            return validation_errors(db, caller.user["id"], language, errors, route["format"])
        row = db.execute("SELECT * FROM issue_relations WHERE id=?", (rid,)).fetchone()
        location = b"https://" + host + f"/relations/{rid}".encode()
        return WriteResponse(201, document("relation", relation_item(row), route["format"]), location)
