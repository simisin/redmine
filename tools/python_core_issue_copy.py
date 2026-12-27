# SPDX-License-Identifier: GPL-2.0-or-later
"""Copy visible issue trees using the same transaction as issue creation."""

from collections import defaultdict

from python_catalog import MAX_VALUES
from python_core_attachments import extension_allowed
from python_core_issue_includes import _rows
from python_core_issue_moves import _remap
from python_core_issue_policy import _assignable, _version
from python_core_issue_tree import _valid_project, _verify, _visible
from python_core_issues import project_access
from python_core_journals import auto_watchers, record_journal
from python_core_projects import ProjectNotFound, ProjectUnavailable
from python_core_watchers import MAX_USERS
from python_core_writes import FieldError, identifier

OPTIONS = {"copy_from", "link_copy", "copy_attachments", "copy_subtasks"}


def sources(db, caller, params):
    """Snapshot descendants before insertion, including when copying under the source."""
    source = db.execute("SELECT * FROM issues WHERE id=?", (identifier(params["copy_from"]),)).fetchone()
    if not source or not _visible(db, caller, source):
        raise ProjectNotFound
    pid = source["project_id"]
    if not project_access(db, caller=caller, project_id=pid).permits(pid, "copy_issues"):
        raise ProjectUnavailable
    return source_tree(db, source, params.get("copy_subtasks"))


def source_tree(db, source, subtasks):
    """Expand an authorized source without reloading its root."""
    if not subtasks or source["rgt"] == source["lft"] + 1:
        return [source]
    _verify(db, source["root_id"])
    return [source, *_rows(db, """
        SELECT * FROM issues WHERE root_id=? AND lft>? AND rgt<? ORDER BY lft
    """, (source["root_id"], source["lft"], source["rgt"]))]


def inherited_fields(db, source, pid, tracker, access, attrs, settings, *, child):
    values = dict(source, project_id=pid)
    moving = pid != source["project_id"]
    if moving:
        _remap(db, values, attrs)
        parent = db.execute("SELECT project_id FROM issues WHERE id=?", (source["parent_id"],)).fetchone()
        if parent and not _valid_project(db, pid, parent[0], settings.get("cross_project_subtasks", "tree")):
            values["parent_id"] = None
    if (moving or child) and values["assigned_to_id"] and not _assignable(
            db, pid, tracker, values["assigned_to_id"], access.uid, settings.get("issue_group_assignment") == "1"):
        values["assigned_to_id"] = None
    if child and values["fixed_version_id"] and not _version(db, pid, values["fixed_version_id"]):
        values["fixed_version_id"] = None
    return values


def custom_values(db, source, *, caller=None):
    # Only carry fields belonging to the original tracker and project.
    result = defaultdict(list)
    hidden = set()
    if caller and not caller.admin:
        pid = source["project_id"]
        roles = project_access(db, caller=caller, project_id=pid).roles[pid]
        marks = ",".join("?" for _ in roles) or "NULL"
        hidden = {row[0] for row in _rows(db, f"""
            SELECT f.id FROM custom_fields f WHERE f.type='IssueCustomField' AND f.visible=FALSE
            AND NOT EXISTS (SELECT 1 FROM custom_fields_roles r WHERE r.custom_field_id=f.id
                            AND r.role_id IN ({marks}))
        """, tuple(r["id"] for r in roles), MAX_VALUES)}
    for fid, kind, multiple, value in _rows(db, """
        SELECT f.id,f.field_format,f.multiple,v.value FROM custom_fields f
        LEFT JOIN custom_values v ON v.custom_field_id=f.id AND v.customized_type='Issue' AND v.customized_id=?
        WHERE f.type='IssueCustomField' AND (f.is_for_all=TRUE OR f.id IN
            (SELECT custom_field_id FROM custom_fields_projects WHERE project_id=?))
        AND f.id IN (SELECT custom_field_id FROM custom_fields_trackers WHERE tracker_id=?)
        ORDER BY f.position,f.id,v.id
    """, (source["id"], source["project_id"], source["tracker_id"]), MAX_VALUES):
        if fid in hidden:
            continue
        if kind == "attachment":
            # AttachmentFormat only accepts a stored ID on the issue that owns it.
            if multiple or fid in result:
                raise ValueError("Ambiguous source attachment field")
            if value is not None:
                value = ""
        result[fid].append(value)
    return result


def watchers(db, source, caller):
    pid = source["project_id"]
    visible = project_access(db, caller=caller, project_id=pid).permits(pid, "view_issue_watchers")
    return [row[0] for row in _rows(db, """
        SELECT w.user_id FROM watchers w JOIN users u ON u.id=w.user_id
        WHERE w.watchable_type='Issue' AND w.watchable_id=? AND u.status=1 AND (? OR w.user_id=?)
        ORDER BY w.id
    """, (source["id"], bool(visible), caller.user["id"]), MAX_USERS)]


def _enabled(setting, option):
    return setting == "yes" or (setting == "ask" and option == "1")


def attachments(db, source, params, settings, errors):
    if not _enabled(settings.get("copy_attachments_on_issue_copy", "ask"), params.get("copy_attachments")):
        return []
    result = []
    for aid, filename in _rows(db, """
        SELECT id,filename FROM attachments WHERE container_type='Issue' AND container_id=? ORDER BY id
    """, (source["id"],)):
        if not extension_allowed(filename, settings):
            errors.append(FieldError("attachments", "invalid"))
            break
        result.append(aid)
    return result


def bind_attachments(db, destination, ids, *, kind="Issue"):
    # Attachment#copy reuses the backing file and resets the download counter.
    db.executemany("""
        INSERT INTO attachments(container_type,container_id,filename,disk_filename,filesize,content_type,
            digest,downloads,author_id,created_on,description,disk_directory)
        SELECT ?,?,filename,disk_filename,filesize,content_type,digest,0,author_id,created_on,
               description,disk_directory FROM attachments WHERE id=?
    """, [(kind, destination, aid) for aid in ids])


def link(db, tree, source, pid, iid, assigned, params, *, notes=""):
    result = _link_original(db, tree, source, pid, iid, params)
    if result or notes:
        # The copy's journal starts before insertion. It does not send a separate update email.
        details = [("relation", "copied_from", None, str(source["id"]))] if result else []
        record_journal(db, iid, tree.access.uid, tree.stamp, notes, False, details)
        auto_watchers(db, tree.access.uid, iid, assigned, "issue_contributed_to")
    return result


def _link_original(db, tree, source, pid, iid, params):
    if not _enabled(tree.settings.get("link_copied_issue", "ask"), params.get("link_copy")):
        return
    if source["project_id"] != pid and tree.settings.get("cross_project_issue_relations") != "1":
        return
    original = source["id"]
    if db.execute("""
        SELECT 1 FROM issues p JOIN issues i ON p.root_id=i.root_id
        WHERE p.id=? AND i.id=? AND p.lft<i.lft AND p.rgt>i.rgt
    """, (original, iid)).fetchone():
        return
    db.execute("""
        INSERT INTO issue_relations(issue_from_id,issue_to_id,relation_type) VALUES(?,?,'copied_to')
    """, (original, iid))
    journal = record_journal(db, original, tree.access.uid, tree.stamp, "", False,
                             [("relation", "copied_to", None, str(iid))])
    auto_watchers(db, tree.access.uid, original, source["assigned_to_id"], "issue_contributed_to")
    return original, journal
