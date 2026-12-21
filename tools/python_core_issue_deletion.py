# SPDX-License-Identifier: GPL-2.0-or-later
"""Remove one Redmine issue and its descendants in the authenticated SQLite transaction."""

from datetime import UTC, datetime

from python_catalog import MAX_VALUES, WriteOperation
from python_core_auth import authenticated_snapshot
from python_core_custom_fields import _list_values
from python_core_issue_includes import _rows
from python_core_issue_moves import allowed
from python_core_issue_tree import IssueTree, _verify
from python_core_issues import project_access
from python_core_project_content import MAX_RECORDS
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_row, query_parameters,
)
from python_core_storage import FileChanges
from python_core_webhooks import DeletionEvents, enqueue_issue, save_deliveries
from python_core_writes import WriteResponse, decode_body, identifier, unique_fields


def _options(query, headers, body):
    keys = {"todo", "reassign_to_id"}
    params = query_parameters(query, keys)
    if body:
        fields = decode_body(headers, body, json_fields=lambda data: data,
                             form_fields=unique_fields, xml_fields=lambda root: None)
        if not isinstance(fields, dict) or fields.keys() - keys or params.keys() & fields.keys():
            raise InvalidProjectQuery
        params.update(fields)
    action = params.get("todo", "destroy")
    if action not in ("destroy", "nullify", "reassign"):
        raise InvalidProjectQuery
    if action != "reassign" and "reassign_to_id" in params:
        raise InvalidProjectQuery
    return action, identifier(params["reassign_to_id"]) if "reassign_to_id" in params else None


def _subtree(db, issue):
    _verify(db, issue["root_id"])
    rows = _rows(db, """
        SELECT id,project_id,parent_id,lft,rgt FROM issues WHERE root_id=? AND lft>=? AND rgt<=? ORDER BY lft
    """, (issue["root_id"], issue["lft"], issue["rgt"]))
    ids = [row["id"] for row in rows]
    if not ids or ids[0] != issue["id"] or len(ids) * 2 != issue["rgt"] - issue["lft"] + 1:
        raise ValueError("Incomplete deletion subtree")
    marks = ",".join("?" for _ in ids)
    if db.execute(f"""
        SELECT 1 FROM issues WHERE parent_id IN ({marks}) AND id NOT IN ({marks}) LIMIT 1
    """, (*ids, *ids)).fetchone():
        raise ValueError("Unexpected child outside issue tree")
    return rows


def _time_choice(db, ids, marks, pid, action, target):
    # The controller offers time entry choices only when the subtree has positive hours.
    count, hours = db.execute(f"""
        SELECT count(*),total(hours) FROM (SELECT hours FROM time_entries WHERE issue_id IN ({marks}) LIMIT ?)
    """, (*ids, MAX_RECORDS + 1)).fetchone()
    if count > MAX_RECORDS:
        raise ValueError("Too many time entries")
    if action == "destroy" or hours <= 0:
        return 0
    if action == "nullify":
        setting = db.execute("SELECT value FROM settings WHERE name='timelog_required_fields'").fetchone()
        if setting and "issue_id" in _list_values(setting[0]):
            return None
        db.execute(f"UPDATE time_entries SET issue_id=NULL WHERE issue_id IN ({marks})", ids)
    else:
        if not db.execute("SELECT 1 FROM issues WHERE id=? AND project_id=?", (target, pid)).fetchone():
            return None
        if target in ids:
            return None
        placeholders = ",".join("?" for _ in ids)
        db.execute(f"UPDATE time_entries SET issue_id=?,project_id=? WHERE issue_id IN ({placeholders})",
                   (target, pid, *ids))
    return count


def _remove_dependents(db, storage, ids, marks, retained):
    # Numbered placeholders refer to the same subtree in each nested selection.
    entries = f"issue_id IN ({marks})"
    journals = f"journalized_type='Issue' AND journalized_id IN ({marks})"
    journal_ids = f"SELECT id FROM journals WHERE {journals}"
    values = (f"(customized_type='Issue' AND customized_id IN ({marks})) OR "
              f"(customized_type='TimeEntry' AND customized_id IN (SELECT id FROM time_entries WHERE {entries}))")
    if db.execute(f"""
        SELECT 1 FROM custom_values WHERE ({values}) AND value IS NOT NULL AND value<>''
        AND custom_field_id IN (SELECT id FROM custom_fields WHERE field_format='attachment') LIMIT 1
    """, ids).fetchone() or db.execute(f"""
        SELECT 1 FROM active_storage_attachments WHERE record_type='Issue' AND record_id IN ({marks}) LIMIT 1
    """, ids).fetchone():
        raise ValueError("Unsupported issue attachment storage")
    attachments = _rows(db, f"""
        SELECT id FROM attachments WHERE container_type='Issue' AND container_id IN ({marks}) ORDER BY id
    """, ids, MAX_VALUES)
    storage.remove(db, [row[0] for row in attachments])
    selectors = {
        "journal_details": f"journal_id IN ({journal_ids})",
        "reactions": (f"(reactable_type='Journal' AND reactable_id IN ({journal_ids})) OR "
                      f"(reactable_type='Issue' AND reactable_id IN ({marks}))"),
        "journals": journals,
        "watchers": f"watchable_type='Issue' AND watchable_id IN ({marks})",
        "custom_values": values,
        "issue_relations": f"issue_from_id IN ({marks}) OR issue_to_id IN ({marks})",
        "time_entries": entries,
        "changesets_issues": entries,
        "issue_sprint_assignments": entries,
        "git_host_change_request_issue_links": entries,
    }
    remaining = MAX_RECORDS - len(attachments) - retained
    if remaining < 0:
        raise ValueError("Too many dependent records")
    for table, where in selectors.items():
        count = db.execute(f"SELECT count(*) FROM (SELECT 1 FROM {table} WHERE {where} LIMIT ?)",
                           (*ids, remaining + 1)).fetchone()[0]
        if count > remaining:
            raise ValueError("Too many dependent records")
        if count and db.execute(f"DELETE FROM {table} WHERE {where}", ids).rowcount != count:
            raise ValueError("Unexpected dependent record count")
        remaining -= count


def delete_issue(path, route, method, credential, query, headers, body, language, *, files):
    if method != "DELETE":
        raise InvalidProjectQuery
    iid = identifier(route["id"])
    action, target = _options(query, headers, body)
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=WriteOperation.DELETE_ISSUE) as (db, caller)):
        issue = db.execute("SELECT * FROM issues WHERE id=?", (iid,)).fetchone()
        if not issue:
            raise ProjectNotFound
        pid = issue["project_id"]
        project = project_row(db, str(pid), caller)
        access = project_access(db, caller=caller, project_id=pid)
        visible, args = access.visible()
        if (project["status"] != 1 or
                not db.execute(f"SELECT 1 FROM issues i WHERE i.id=? AND {visible}", (iid, *args)).fetchone()
                or not allowed(access, issue, "delete_issues")):
            raise ProjectUnavailable

        # Rails authorizes the requested issue and destroys children via nested-set callbacks.
        rows = _subtree(db, issue)
        ids = tuple(row["id"] for row in rows)
        marks = ",".join(f"?{n}" for n in range(1, len(ids) + 1))
        retained = _time_choice(db, ids, marks, pid, action, target)
        if retained is None:
            # Rails stops on the confirmation form, which has no API representation.
            return WriteResponse(406)
        settings = dict(db.execute("""
            SELECT name,value FROM settings WHERE name IN ('webhooks_enabled','parent_issue_priority',
                'parent_issue_dates','parent_issue_done_ratio','issue_done_ratio')
        """))
        now = datetime.now(UTC)
        tree = IssueTree(db, access, settings, now, issue)
        events = DeletionEvents(db, ids, now) if settings.get("webhooks_enabled") == "1" else None
        if events and not retained:
            events.capture_time()
        _remove_dependents(db, storage, ids, marks, retained)
        snapshots = {} if events else None
        # Register callbacks on entry. Delete each issue after its children.
        pending = iter(rows)
        for row in sorted(rows, key=lambda child: child["rgt"]):
            if events:
                if row["id"] not in snapshots:
                    for entering in pending:
                        snapshots[entering["id"]] = None
                        if entering["id"] == row["id"]:
                            break
                events.capture(row)
                # Register dependent time callbacks on exit, after the child issues.
                time_key = ("time", row["id"])
                if time_key in events.deliveries:
                    snapshots[time_key] = None
            if db.execute("DELETE FROM issues WHERE id=?", (row["id"],)).rowcount != 1:
                raise ValueError("Incomplete issue deletion")
            if row["id"] != iid:
                tree.roll_up(row["parent_id"], snapshots=snapshots, removing=ids)
        tree.removed(iid, snapshots)
        if events:
            for ancestor, snapshot in snapshots.items():
                if snapshot is None:
                    save_deliveries(db, events.deliveries[ancestor])
                else:
                    enqueue_issue(db, {"id": snapshot["project_id"]}, ancestor, event="issue.updated",
                                  created_row=snapshot)
            tree.notify_rollups(set(snapshots))
        return WriteResponse(204)
