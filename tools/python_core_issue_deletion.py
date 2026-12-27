# SPDX-License-Identifier: GPL-2.0-or-later
"""Remove selected Redmine issues and their descendants in one authenticated transaction."""

from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qsl

from python_catalog import MAX_ROWS, MAX_VALUES, WriteOperation
from python_core_auth import authenticated_snapshot
from python_core_custom_attachments import custom_file_filter
from python_core_custom_fields import _list_values
from python_core_issue_includes import _rows
from python_core_issue_moves import allowed
from python_core_issue_tree import IssueTree, _verify
from python_core_issues import project_access
from python_core_project_content import MAX_RECORDS
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_row,
)
from python_core_storage import FileChanges
from python_core_webhooks import DeletionEvents, enqueue_issue, save_deliveries
from python_core_writes import WriteResponse, decode_body, identifier, unique_fields


def selection(pairs):
    ids, options = [], []
    for key, value in pairs:
        if key == "ids[]":
            ids.append(value)
        else:
            options.append((key, value))
    params = unique_fields(options)
    if "ids" in params:
        raise InvalidProjectQuery
    if ids:
        params["ids"] = ids
    return params


def selected_ids(params):
    ids = params.pop("ids", None)
    if not isinstance(ids, list) or not 1 <= len(ids) <= 100:
        raise InvalidProjectQuery
    selected = sorted(identifier(value) for value in ids)
    if len(set(selected)) != len(selected):
        raise InvalidProjectQuery
    return selected


def time_options(params):
    if params.keys() - {"todo", "reassign_to_id"}:
        raise InvalidProjectQuery
    action = params.get("todo", "destroy")
    if action not in ("destroy", "nullify", "reassign"):
        raise InvalidProjectQuery
    if action != "reassign" and "reassign_to_id" in params:
        raise InvalidProjectQuery
    return action, identifier(params["reassign_to_id"]) if "reassign_to_id" in params else None


def _options(route, query, headers, body):
    if len(query) > 8192:
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl(query.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=102, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    params = selection(pairs)
    if body:
        fields = decode_body(headers, body, json_fields=lambda data: data,
                             form_fields=selection, xml_fields=lambda root: None,
                             max_form_fields=100 if route["id"] else 102)
        if not isinstance(fields, dict) or params.keys() & fields.keys():
            raise InvalidProjectQuery
        params.update(fields)
    ids = [identifier(route["id"])] if route["id"] else selected_ids(params)
    return ids, *time_options(params)


def _subtree(db, issue):
    rows = _rows(db, """
        SELECT id,project_id,parent_id,lft,rgt,lock_version FROM issues WHERE root_id=? AND lft>=? AND rgt<=? ORDER BY lft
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


def issue_required(db):
    setting = db.execute("SELECT value FROM settings WHERE name='timelog_required_fields'").fetchone()
    return bool(setting and "issue_id" in _list_values(setting[0]))


def _time_choice(db, batch, action, target):
    # Rails decides once using the sum across all selected branches.
    if action == "destroy" or batch.hours <= 0:
        return 0
    if action == "nullify":
        if issue_required(db):
            return None
        db.execute(f"UPDATE time_entries SET issue_id=NULL WHERE issue_id IN ({batch.marks})", batch.ids)
    else:
        if not batch.pid or target in batch.ids or not db.execute(
                "SELECT 1 FROM issues WHERE id=? AND project_id=?", (target, batch.pid)).fetchone():
            return None
        marks = ",".join("?" for _ in batch.ids)
        db.execute(f"UPDATE time_entries SET issue_id=?,project_id=? WHERE issue_id IN ({marks})",
                   (target, batch.pid, *batch.ids))
    return batch.entries


def dependent_values(marks):
    return (f"(customized_type='Issue' AND customized_id IN ({marks})) OR "
            f"(customized_type='TimeEntry' AND customized_id IN "
            f"(SELECT id FROM time_entries WHERE issue_id IN ({marks})))")


def _remove_dependents(db, storage, ids, marks, retained):
    # Numbered placeholders refer to the same subtree in each nested selection.
    entries = f"issue_id IN ({marks})"
    journals = f"journalized_type='Issue' AND journalized_id IN ({marks})"
    journal_ids = f"SELECT id FROM journals WHERE {journals}"
    values = dependent_values(marks)
    custom = custom_file_filter(db, values, ids)
    if db.execute(f"""
        SELECT 1 FROM active_storage_attachments WHERE record_type='Issue' AND record_id IN ({marks}) LIMIT 1
    """, ids).fetchone():
        raise ValueError("Unsupported issue attachment storage")
    attachments = _rows(db, f"""
        SELECT id FROM attachments WHERE (container_type='Issue' AND container_id IN ({marks}))
            OR ({custom}) ORDER BY id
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
        count = db.execute(f"SELECT count(*) FROM (SELECT 1 FROM {table} WHERE {where} LIMIT ?) AS dependents",
                           (*ids, remaining + 1)).fetchone()[0]
        if count > remaining:
            raise ValueError("Too many dependent records")
        if count and db.execute(f"DELETE FROM {table} WHERE {where}", ids).rowcount != count:
            raise ValueError("Unexpected dependent record count")
        remaining -= count


@dataclass
class Deletion:
    selected: list
    branches: list
    ids: tuple
    marks: str
    pid: int | None
    entries: int
    hours: float


def prepare_deletion(db, caller, selection_ids):
    selected, projects = [], {}
    for iid in selection_ids:
        issue = db.execute("SELECT * FROM issues WHERE id=?", (iid,)).fetchone()
        if not issue:
            raise ProjectNotFound
        pid = issue["project_id"]
        if pid not in projects:
            if project_row(db, str(pid), caller)["status"] != 1:
                raise ProjectUnavailable
            projects[pid] = project_access(db, caller=caller, project_id=pid)
        access = projects[pid]
        visible, args = access.visible()
        if (not db.execute(f"SELECT 1 FROM issues i WHERE i.id=? AND {visible}", (iid, *args)).fetchone()
                or not allowed(access, issue, "delete_issues")):
            raise ProjectUnavailable
        if any(type(issue[key]) is not int for key in ("root_id", "lft", "rgt")):
            raise ValueError("Invalid issue tree coordinates")
        selected.append(issue)

    # Check all explicit selections before dropping descendants covered by their parent.
    # Unselected children are removed by the same cascade as a single issue in Rails.
    for root in {row["root_id"] for row in selected}:
        _verify(db, root)
    covered, branches = set(), []
    for issue in sorted(selected, key=lambda row: (row["root_id"], row["lft"])):
        if issue["id"] in covered:
            continue
        rows = _subtree(db, issue)
        covered.update(row["id"] for row in rows)
        if len(covered) > MAX_ROWS:
            raise ValueError("Too many issues to delete")
        branches.append((projects[issue["project_id"]], rows))
    ids = tuple(sorted(covered))
    marks = ",".join(f"?{n}" for n in range(1, len(ids) + 1))
    count, hours = db.execute(f"""
        SELECT count(*),coalesce(sum(hours),0.0)
        FROM (SELECT hours FROM time_entries WHERE issue_id IN ({marks}) LIMIT ?) AS logged
    """, (*ids, MAX_RECORDS + 1)).fetchone()
    if count > MAX_RECORDS:
        raise ValueError("Too many time entries")
    pid = next(iter(projects)) if len(projects) == 1 else None
    branches.sort(key=lambda branch: branch[1][0]["id"])
    return Deletion(selected, branches, ids, marks, pid, count, hours)


def apply_deletion(db, storage, batch, action, target):
    retained = _time_choice(db, batch, action, target)
    if retained is None:
        return False
    settings = dict(db.execute("""
        SELECT name,value FROM settings WHERE name IN ('webhooks_enabled','parent_issue_priority',
            'parent_issue_dates','parent_issue_done_ratio','issue_done_ratio')
    """))
    now = datetime.now(UTC)
    ids = batch.ids
    events = DeletionEvents(db, ids, now) if settings.get("webhooks_enabled") == "1" else None
    if events and not retained:
        events.capture_time()
    _remove_dependents(db, storage, ids, batch.marks, retained)
    for access, rows in batch.branches:
        # Earlier sibling removals can shift both nested-set coordinates.
        iid = rows[0]["id"]
        issue = db.execute("SELECT * FROM issues WHERE id=?", (iid,)).fetchone()
        tree = IssueTree(db, access, settings, now, issue)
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
    return True


def delete_issue(path, route, method, credential, query, headers, body, language, *, files):
    if method != "DELETE":
        raise InvalidProjectQuery
    ids, action, target = _options(route, query, headers, body)
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=WriteOperation.DELETE_ISSUE) as (db, caller)):
        batch = prepare_deletion(db, caller, ids)
        if not apply_deletion(db, storage, batch, action, target):
            # Rails stops on the confirmation form, which has no API representation.
            return WriteResponse(406)
        return WriteResponse(204)
