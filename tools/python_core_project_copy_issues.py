# SPDX-License-Identifier: GPL-2.0-or-later
"""Recreate issue trees and map project-local references during project copy."""

from python_core_issue_copy import custom_values
from python_core_issue_mail import enqueue, mail_enabled
from python_core_issue_policy import _assignable
from python_core_issue_tree import IssueTree
from python_core_issue_writes import _insert
from python_core_issues import access_for_projects
from python_core_journals import auto_watchers
from python_core_membership_writes import bounded_rows
from python_core_projects import VERSION_SHARING, ProjectUnavailable
from python_core_time_policy import local_day
from python_core_watchers import insert_watcher
from python_core_webhooks import enqueue_issue
from python_core_write_fields import prepare_fields, save_fields


def _relations(db, old, ids, cross_project):
    rows = bounded_rows(db, """
        SELECT r.* FROM issue_relations r JOIN issues a ON a.id=r.issue_from_id
        JOIN issues b ON b.id=r.issue_to_id WHERE a.project_id=? OR b.project_id=? ORDER BY r.id
    """, (old, old))
    for row in rows:
        left, right = row["issue_from_id"], row["issue_to_id"]
        if not cross_project and (left not in ids or right not in ids):
            continue
        db.execute("""
            INSERT INTO issue_relations(issue_from_id,issue_to_id,relation_type,delay) VALUES(?,?,?,?)
        """, (ids.get(left, left), ids.get(right, right), row["relation_type"], row["delay"]))


def copy_issues(db, caller, old, project, versions, categories, now, settings, attach, notify):
    pid = project["id"]
    rows = bounded_rows(db, "SELECT * FROM issues WHERE project_id=? ORDER BY root_id,lft,id", (old,))
    if not rows:
        return
    local = {r[0] for r in bounded_rows(db, "SELECT id FROM versions WHERE project_id=?", (old,))}
    shared = {r[0] for r in bounded_rows(db, """
        SELECT v.id FROM versions v JOIN projects owner ON owner.id=v.project_id
        JOIN projects target ON target.id=? WHERE owner.status<>9
        AND v.id IN (SELECT fixed_version_id FROM issues WHERE project_id=?)
    """ + VERSION_SHARING, (pid, old))}
    version_fields = {r[0] for r in bounded_rows(db, """
        SELECT id FROM custom_fields WHERE type='IssueCustomField' AND field_format='version'
    """, ())}
    trackers = {r[0] for r in bounded_rows(db, "SELECT tracker_id FROM projects_trackers WHERE project_id=?", (pid,))}
    statuses = {s["id"]: s for s in bounded_rows(db, "SELECT id,is_closed FROM issue_statuses", ())}
    access = access_for_projects(db, [pid], caller, issue_projects={pid}, time_projects=set())
    today = local_day(db, caller.uid, now)
    groups = settings.get("issue_group_assignment") == "1"
    ids = {}
    source_ids = {row["id"] for row in rows}
    for row in rows:
        tracker, status = row["tracker_id"], statuses.get(row["status_id"])
        if tracker not in trackers or not status:
            raise ProjectUnavailable
        parent = row["parent_id"]
        if parent in source_ids and parent not in ids:
            raise ProjectUnavailable
        category = categories.get(row["category_id"])
        default = db.execute("SELECT assigned_to_id FROM issue_categories WHERE id=?", (category,)).fetchone()
        candidates = (row["assigned_to_id"], default and default[0], project["default_assigned_to_id"])
        assigned = next((uid for uid in candidates if uid and _assignable(
            db, pid, tracker, uid, caller.uid, groups)), None)
        version = row["fixed_version_id"]
        if version in local:
            version = versions.get(version)
        elif version not in shared:
            version = None
        values = dict(row, is_private=bool(row["is_private"]), category_id=category, fixed_version_id=version,
                      assigned_to_id=assigned, parent_id=ids.get(parent))
        copied = custom_values(db, row)
        for fid in version_fields.intersection(copied):
            mapped = []
            for value in copied[fid]:
                if value and int(value) in local:
                    if int(value) in versions:
                        mapped.append(str(versions[int(value)]))
                else:
                    mapped.append(value)
            copied[fid] = mapped
        # CustomFieldValue#value= normalizes a missing value to an empty string.
        copied = {fid: list(dict.fromkeys(filter(None, values))) or [""] for fid, values in copied.items()}
        errors = []
        fields = prepare_fields(db, "Issue", pid, None, {}, [], True, today, errors, tracker=tracker, copied=copied)
        if errors:
            raise ProjectUnavailable
        iid = _insert(db, pid, caller.uid, {"id": tracker}, status, values, now, row["lock_version"])
        ids[row["id"]] = iid
        save_fields(db, "Issue", iid, fields)
        if values["parent_id"]:
            tree = IssueTree(db, access, settings, now)
            tree.new = values["parent_id"]
            tree.apply(iid)
        attach("Issue", row["id"], iid)
        for uid, in bounded_rows(db, """
            SELECT w.user_id FROM watchers w JOIN users u ON u.id=w.user_id
            WHERE w.watchable_type='Issue' AND w.watchable_id=? AND u.status=1 ORDER BY w.id
        """, (row["id"],)):
            insert_watcher(db, iid, uid)
        auto_watchers(db, caller.uid, iid, assigned, "issue_created")
    _relations(db, old, ids, settings.get("cross_project_issue_relations") == "1")
    mail = notify and mail_enabled(db)
    for iid in ids.values():
        if mail:
            enqueue(db, iid, caller)
        if settings.get("webhooks_enabled") == "1":
            enqueue_issue(db, project, iid)
