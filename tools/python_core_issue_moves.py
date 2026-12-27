# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve issue destinations and apply project changes to the affected subtree."""

from contextlib import closing
from dataclasses import dataclass
import re

from python_catalog import MAX_VALUES
from python_core_content_writes import _authorize
from python_core_issue_includes import _rows, workflow_roles
from python_core_issue_policy import _optional, _rules, board_slots, values_for
from python_core_issues import project_access
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, VERSION_SHARING, permissions_for, tracker_ids,
)
from python_core_write_fields import prepare_fields, save_fields
from python_core_writes import FieldError, validation_messages


def allowed(access, issue, permission):
    if access.admin:
        return True
    if not access.caller.permits_scope(permission):
        return False
    for role in access.roles[issue["project_id"]]:
        if permission in permissions_for([role]):
            ids = tracker_ids(role["settings"], permission)
            if ids is None or issue["tracker_id"] in ids:
                return True
    return False


def editable(access, issue):
    return allowed(access, issue, "edit_issues") or (
        issue["author_id"] == access.uid and allowed(access, issue, "edit_own_issues")
    )


def _remap(db, target, attrs):
    pid = target["project_id"]
    category = target["category_id"]
    if category:
        match = db.execute("""
            SELECT dest.id FROM issue_categories src JOIN issue_categories dest ON dest.name=src.name
            WHERE src.id=? AND dest.project_id=? ORDER BY dest.id LIMIT 1
        """, (category, pid)).fetchone()
        target["category_id"] = match[0] if match else None
        if str(attrs.get("category_id")) == str(category):
            attrs.pop("category_id")
    version = target["fixed_version_id"]
    if version and not db.execute("""
        SELECT 1 FROM versions v JOIN projects owner ON owner.id=v.project_id
        JOIN projects target ON target.id=? WHERE v.id=? AND (owner.id=target.id OR owner.status<>9)
    """ + VERSION_SHARING, (pid, version)).fetchone():
        target["fixed_version_id"] = None


def initial_status(db, issue, previous, tracker):
    old = issue["status_id"]
    if previous["id"] == tracker["id"]:
        return old
    if old == previous["default_status_id"] or not db.execute("""
        SELECT 1 FROM workflows WHERE type='WorkflowTransition' AND tracker_id=?
        AND old_status_id<>new_status_id AND ? IN (old_status_id,new_status_id)
    """, (tracker["id"], old)).fetchone():
        return tracker["default_status_id"]
    return old


def _destination(db, access, key):
    if type(key) not in (int, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", str(key)):
        raise InvalidProjectQuery
    try:
        project, _ = _authorize(db, access.caller, str(key), "issue_tracking", "add_issues")
    except (ProjectNotFound, ProjectUnavailable):
        # Rails ignores targets outside allowed_target_projects.
        return None
    trackers = _rows(db, """
        SELECT t.* FROM trackers t JOIN projects_trackers pt ON pt.tracker_id=t.id
        WHERE pt.project_id=? ORDER BY t.position,t.id
    """, (project["id"],))
    if trackers:
        return project, trackers
    return None


def destination(db, project, access, issue, attrs, *, editor=False):
    target = dict(issue)
    tracker = db.execute("SELECT * FROM trackers WHERE id=?", (issue["tracker_id"],)).fetchone()
    if not tracker:
        raise ValueError("Missing issue tracker")
    key = attrs.pop("project_id", None)
    requested = attrs.pop("tracker_id", None)
    move = key not in (None, "", project["identifier"], str(project["id"]), project["id"])
    if not (move or requested) or not editable(access, issue):
        return project, access, target, tracker

    requested = _optional(requested)
    original = tracker
    rules = _rules(db, workflow_roles(db, access, project["id"]), tracker["id"], issue["status_id"])
    found = _destination(db, access, key) if move and rules.get("project_id") != "readonly" else None
    if found:
        project, trackers = found
        target["project_id"] = project["id"]
        access = project_access(db, caller=access.caller, project_id=project["id"])
        _remap(db, target, attrs)
        if editor:
            trackers = [t for t in trackers if allowed(access, dict(target, tracker_id=t["id"]), "add_issues")]
            if not trackers:
                raise ProjectUnavailable
        if not any(t["id"] == tracker["id"] for t in trackers):
            tracker = trackers[0]
            target["tracker_id"] = tracker["id"]
            target["status_id"] = initial_status(db, issue, original, tracker)
        rules = _rules(db, workflow_roles(db, access, project["id"]), target["tracker_id"], target["status_id"])
    if (requested and requested != target["tracker_id"] and rules.get("tracker_id") != "readonly"
            and editable(access, target) and allowed(access, dict(target, tracker_id=requested), "add_issues")):
        selected = db.execute("""
            SELECT t.* FROM trackers t JOIN projects_trackers pt ON pt.tracker_id=t.id
            WHERE pt.project_id=? AND t.id=?
        """, (project["id"], requested)).fetchone()
        if selected:
            tracker = selected
            target["tracker_id"] = tracker["id"]
            target["status_id"] = initial_status(db, issue, original, tracker)
    return project, access, target, tracker


def after_project_change(db, iid, previous, pid, settings, stamp):
    db.execute("DELETE FROM issue_sprint_assignments WHERE issue_id=?", (iid,))
    db.execute("""
        UPDATE git_host_change_request_issue_links SET active=FALSE,last_move_version=version,updated_at=?
        WHERE issue_id=? AND project_id IN (?,?)
    """, (stamp, iid, previous, pid))
    db.execute("UPDATE time_entries SET project_id=? WHERE issue_id=?", (pid, iid))
    if settings.get("cross_project_issue_relations") != "1":
        db.execute("DELETE FROM issue_relations WHERE issue_from_id=? OR issue_to_id=?", (iid, iid))


def _child_error(db, uid, language, path, errors):
    # Rails wraps each failed save in its immediate parent's error collection.
    for iid in reversed(path):
        reason = ", ".join(validation_messages(db, uid, language, errors))
        errors = [FieldError("base", "error_move_of_child_not_possible",
                             substitutions=(("child", f"#{iid}"), ("errors", reason)))]
    return errors[0]


@dataclass(frozen=True)
class SubtaskMove:
    iid: int
    parent: int
    source: int
    status: int
    lock: int
    category: int | None
    version: int | None
    progress: int
    fields: dict


def prepare_subtasks(db, project, access, issue, status, today, settings, language, errors):
    """Validate the complete transfer before any issue or attachment is changed."""
    pid = project["id"]
    if issue["project_id"] == pid or issue["rgt"] == issue["lft"] + 1:
        return []
    roles = workflow_roles(db, access, pid)
    slots = {status["id"]: board_slots(db, pid, status["id"]) - 1}
    paths = {issue["id"]: ()}
    moves = []
    descendants = db.execute("""
        SELECT * FROM issues WHERE root_id=? AND lft>? AND rgt<? ORDER BY lft LIMIT ?
    """, (issue["root_id"], issue["lft"], issue["rgt"], MAX_VALUES + 1))
    # Release the streaming query even if validation raises before the last row.
    with closing(descendants):
        for index, child in enumerate(descendants):
            if index >= MAX_VALUES:
                raise ValueError("Too many descendants")
            if child["project_id"] != issue["project_id"] or child["parent_id"] not in paths:
                # Rails stops at a child in another project, even if its children belong to the source.
                continue
            iid, tid, sid = child["id"], child["tracker_id"], child["status_id"]
            paths[iid] = paths[child["parent_id"]] + (iid,)
            tracker = db.execute("SELECT * FROM trackers WHERE id=?", (tid,)).fetchone()
            state = db.execute("SELECT * FROM issue_statuses WHERE id=?", (sid,)).fetchone()
            if not tracker or not state:
                raise ValueError("Missing child tracker or status")
            target = dict(child, project_id=pid)
            _remap(db, target, {})
            rules = _rules(db, roles, tid, sid)
            failures = []
            values = values_for(db, project, access, {}, tracker, state, rules, today, settings, failures,
                                current=target)
            if not db.execute("SELECT 1 FROM projects_trackers WHERE project_id=? AND tracker_id=?",
                              (pid, tid)).fetchone():
                failures.append(FieldError("tracker", "inclusion"))
            fields = prepare_fields(db, "Issue", pid, iid, {}, access.roles[pid], access.admin, today, failures,
                                    tracker=tid, rules=rules, moved_from=(child["project_id"], tid))
            if failures:
                errors.append(_child_error(db, access.uid, language, paths[iid], failures))
                return []
            # Model validation runs before Issue#create_or_update checks the board.
            if sid not in slots:
                slots[sid] = board_slots(db, pid, sid)
            if slots[sid] < 1:
                full = FieldError("status", "error_kanban_wip_limit_reached")
                errors.append(_child_error(db, access.uid, language, paths[iid], [full]))
                return []
            slots[sid] -= 1
            moves.append(SubtaskMove(iid, child["parent_id"], child["project_id"], sid, child["lock_version"],
                                     values["category_id"], values["fixed_version_id"], values["done_ratio"], fields))
    return moves


def move_subtasks(db, pid, subtasks, tree):
    # Child saves run model callbacks without creating separate user edit journals.
    for child in subtasks:
        iid = child.iid
        saved = db.execute("""
            UPDATE issues SET project_id=?,category_id=?,fixed_version_id=?,done_ratio=?,
            updated_on=?,lock_version=lock_version+1 WHERE id=? AND project_id=? AND lock_version=?
        """, (pid, child.category, child.version, child.progress, tree.stamp, iid, child.source, child.lock))
        if saved.rowcount != 1:
            raise ValueError("Subtask changed during project move")
        after_project_change(db, iid, child.source, pid, tree.settings, tree.stamp)
        save_fields(db, "Issue", iid, child.fields)
        tree.updated[iid] = pid
