# SPDX-License-Identifier: GPL-2.0-or-later
"""Optional issue collections read under the same visibility policy as the issue page."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from typing import TYPE_CHECKING

from python_catalog import MAX_ROWS, MAX_VALUES, _boolean
from python_core_attachments import ResolveNames, add_attachments
from python_core_issue_links import RELATION_LABELS
from python_core_projects import InvalidProjectQuery, permissions_for, project_roles, project_visibility, timestamp
from python_news_detail_xml_route import _text as bounded_text
from python_tracker_xml_route import _text
from python_trackers_route import _id

if TYPE_CHECKING:
    from python_core_issues import Access

MAX_DEPTH = 32
MAX_ISSUE_PROSE = 48 * 1024
RELATION_TYPES = tuple(RELATION_LABELS)


def issue_includes(value: str, detail: bool) -> set[str]:
    allowed = {"attachments", "relations"}
    if detail:
        allowed.update(("children", "changesets", "journals", "watchers", "allowed_statuses"))
    requested = {part.strip() for part in value.split(",") if part.strip()}
    if requested - allowed:
        raise InvalidProjectQuery
    return requested


def _rows(db: sqlite3.Connection, sql: str, args: tuple, limit: int = MAX_ROWS) -> list[sqlite3.Row]:
    rows = db.execute(sql + " LIMIT ?", (*args, limit + 1)).fetchall()
    if len(rows) > limit:
        raise ValueError("Issue collection exceeds the row limit")
    return rows


def relation_item(row: sqlite3.Row) -> dict:
    delay = row["delay"]
    if delay is not None and type(delay) is not int:
        raise ValueError("Invalid issue relation delay")
    if row["relation_type"] not in RELATION_TYPES:
        raise ValueError("Unknown issue relation type")
    return {
        "id": _id(row["id"]), "issue_id": _id(row["issue_from_id"]),
        "issue_to_id": _id(row["issue_to_id"]), "relation_type": row["relation_type"], "delay": delay,
    }


def relations_for(db: sqlite3.Connection, access: Access, issue_ids: list[int]) -> dict[int, list[dict]]:
    """Group visible relations for already authorized issues, preserving stored direction."""
    visible, args = access.visible()
    marks = ",".join("?" for _ in issue_ids)
    rows = _rows(db, f"""
        SELECT r.* FROM (
            SELECT *, issue_from_id AS owner, issue_to_id AS other FROM issue_relations
            WHERE issue_from_id IN ({marks})
            UNION ALL
            SELECT *, issue_to_id AS owner, issue_from_id AS other FROM issue_relations
            WHERE issue_to_id IN ({marks}) AND issue_from_id<>issue_to_id
        ) r JOIN issues i ON i.id=r.other WHERE {visible}
    """, (*issue_ids, *issue_ids, *args), MAX_VALUES)
    grouped = {issue_id: [] for issue_id in issue_ids}
    for row in rows:
        grouped[row["owner"]].append(relation_item(row))
    for entries in grouped.values():
        entries.sort(key=lambda r: (RELATION_TYPES.index(r["relation_type"]), r["id"]))
    return grouped


def _children(db: sqlite3.Connection, access: Access, item: dict) -> None:
    visible, args = access.visible()
    issue_id = item["id"]
    rows = _rows(db, f"""
        SELECT i.id, i.parent_id, i.lft, i.rgt, i.subject, i.tracker_id, t.name AS tracker_name
        FROM issues root JOIN issues i ON i.root_id=root.root_id
            AND i.lft>=root.lft AND i.rgt<=root.rgt
        LEFT JOIN trackers t ON t.id=i.tracker_id
        WHERE root.id=? AND {visible} ORDER BY i.lft
    """, (issue_id, *args))
    if not rows or rows[0]["id"] != issue_id:
        raise ValueError("Missing issue root")
    # Only attach descendants reached through an unbroken chain of visible parents.
    parents = {}
    for row in rows:
        identifier = _id(row["id"])
        left, right = _id(row["lft"]), _id(row["rgt"])
        if right <= left:
            raise ValueError("Invalid issue hierarchy")
        if identifier == issue_id:
            node, depth = item, 0
        else:
            parent = parents.get(row["parent_id"])
            if parent is None:
                continue
            children, depth, parent_left, parent_right = parent
            if depth > MAX_DEPTH or left <= parent_left or right >= parent_right:
                raise ValueError("Unsupported issue hierarchy")
            node = {
                "id": identifier,
                "tracker": {"id": _id(row["tracker_id"]), "name": _text(row["tracker_name"], required=True)},
                "subject": _text(row["subject"], required=True),
            }
            children.append(node)
        if right > left + 1:
            node["children"] = []
            parents[identifier] = node["children"], depth + 1, left, right


def changeset_projects(db, caller, issue_id, *, preview=False):
    # A linked repository may belong to a project without issue tracking.
    visible, args = project_visibility("p", caller, "view_changesets")
    sql = f"""
        SELECT DISTINCT p.id FROM changesets_issues link
        JOIN changesets c ON c.id=link.changeset_id
        JOIN repositories r ON r.id=c.repository_id JOIN projects p ON p.id=r.project_id
        JOIN enabled_modules m ON m.project_id=p.id AND m.name='repository'
        WHERE link.issue_id=? AND {visible} AND p.status IN (1,5)
    """
    if preview:
        owners = db.execute(sql + " ORDER BY p.id LIMIT ?", (issue_id, *args, MAX_ROWS))
    else:
        owners = _rows(db, sql, (issue_id, *args))
    roles = project_roles(db, [_id(row["id"]) for row in owners], caller)
    return [pid for pid, grants in roles.items()
            if (caller and caller.admin) or "view_changesets" in permissions_for(grants)]


def _changesets(db: sqlite3.Connection, access: Access, item: dict, resolve: ResolveNames) -> None:
    allowed = changeset_projects(db, access.caller, item["id"])
    item["changesets"] = []
    if not allowed:
        return
    rows = _rows(db, f"""
        SELECT c.revision, c.comments, c.committed_on, c.user_id FROM changesets_issues link
        JOIN changesets c ON c.id=link.changeset_id JOIN repositories r ON r.id=c.repository_id
        WHERE link.issue_id=? AND r.project_id IN ({','.join('?' for _ in allowed)})
        ORDER BY c.committed_on, c.id
    """, (item["id"], *allowed))
    users = resolve({_id(r["user_id"]) for r in rows if r["user_id"] is not None})
    for row in rows:
        entry = {"revision": _text(row["revision"], required=True)}
        if row["user_id"] in users:
            entry["user"] = users[row["user_id"]]
        entry.update(comments=_text(row["comments"]), committed_on=timestamp(row["committed_on"]))
        item["changesets"].append(entry)


def _watchers(db: sqlite3.Connection, access: Access, item: dict, resolve: ResolveNames) -> None:
    if not access.permits(item["project"]["id"], "view_issue_watchers"):
        return
    # The Rails watcher_users association uses a users-first join without
    # ordering on these servers. Preserve SQLite's established display order.
    order = "" if hasattr(db, "engine") else " ORDER BY w.id"
    rows = _rows(db, """
        SELECT u.id FROM users u JOIN watchers w ON w.user_id=u.id
        WHERE w.watchable_id=? AND w.watchable_type='Issue'
    """ + order, (item["id"],))
    users = resolve({_id(row["id"]) for row in rows})
    item["watchers"] = [users[row["id"]] for row in rows]


def workflow_roles(db, access, pid):
    if access.admin:
        roles = _rows(db, "SELECT id,permissions FROM roles", (), MAX_VALUES)
    else:
        roles = access.roles[pid]
    return {_id(r["id"]) for r in roles if permissions_for([r]) & {"add_issues", "edit_issues"}}


def _allowed_statuses(db: sqlite3.Connection, access: Access, item: dict, *, tracker=None, initial=None) -> None:
    role_ids = workflow_roles(db, access, item["project"]["id"])
    item["allowed_statuses"] = []
    if not role_ids:
        return
    # A valid transition also adds the current status. Direct joins work with
    # the restricted SQLite authorizer used for API-key tracking.
    rows = _rows(db, f"""
        SELECT DISTINCT s.id, s.name, s.is_closed, s.position
        FROM workflows w JOIN issues i ON i.id=?
        JOIN users actor ON actor.id=coalesce(?, (SELECT id FROM users WHERE type='AnonymousUser'))
        JOIN issue_statuses target ON target.id=w.new_status_id
        JOIN issue_statuses s ON s.id IN (target.id, coalesce(?,i.status_id))
        WHERE w.type='WorkflowTransition' AND w.role_id IN ({','.join('?' for _ in role_ids)})
          AND w.tracker_id=coalesce(?,i.tracker_id) AND w.old_status_id=coalesce(?,i.status_id)
          AND ((w.author=FALSE AND w.assignee=FALSE) OR (w.author=TRUE AND i.author_id=actor.id)
            OR (w.assignee=TRUE AND (i.assigned_to_id=actor.id OR EXISTS (
                SELECT 1 FROM groups_users g WHERE g.group_id=i.assigned_to_id AND g.user_id=actor.id))))
        ORDER BY s.position, s.id
    """, (item["id"], access.uid, initial, *role_ids, tracker, initial))
    if not rows:
        return
    # Rails checks the entire tree and all blockers, including hidden issues.
    constraints = db.execute("""
        SELECT EXISTS (
            SELECT 1 FROM issues d JOIN issue_statuses s ON s.id=d.status_id
            WHERE d.root_id=i.root_id AND d.lft>i.lft AND d.rgt<i.rgt AND s.is_closed=FALSE
        ) OR EXISTS (
            SELECT 1 FROM issue_relations r JOIN issues b ON b.id=r.issue_from_id
            JOIN issue_statuses s ON s.id=b.status_id
            WHERE r.issue_to_id=i.id AND r.relation_type='blocks' AND s.is_closed=FALSE
        ) AS cannot_close, EXISTS (
            SELECT 1 FROM issues a JOIN issue_statuses s ON s.id=a.status_id
            WHERE a.root_id=i.root_id AND a.lft<i.lft AND a.rgt>i.rgt AND s.is_closed=TRUE
        ) AS cannot_reopen FROM issues i WHERE i.id=?
    """, (item["id"],)).fetchone()
    for row in rows:
        closed = _boolean(row["is_closed"])
        if constraints["cannot_close" if closed else "cannot_reopen"]:
            continue
        item["allowed_statuses"].append({
            "id": _id(row["id"]), "name": _text(row["name"], required=True), "is_closed": closed,
        })


def _journal_details(db: sqlite3.Connection, access: Access, roles: list, journals: list, *, extended_prose=False, links=False) -> dict:
    details = defaultdict(list)
    if not journals:
        return details
    visible, args = access.visible()
    journal_ids = [_id(row["id"]) for row in journals]
    role_ids = [_id(role["id"]) for role in roles]
    rows = _rows(db, f"""
        SELECT d.id, d.journal_id, d.property, d.prop_key, d.old_value, d.value
        FROM journal_details d WHERE d.journal_id IN ({','.join('?' for _ in journal_ids)})
          AND (d.property <> 'cf' OR EXISTS (
            SELECT 1 FROM custom_fields f WHERE CAST(f.id AS CHAR(20))=d.prop_key AND f.type='IssueCustomField'
              AND (? OR f.visible=TRUE OR EXISTS (
                SELECT 1 FROM custom_fields_roles cr WHERE cr.custom_field_id=f.id
                AND cr.role_id IN ({','.join('?' for _ in role_ids) or 'NULL'})))))
          AND (d.property <> 'relation' OR EXISTS (
            SELECT 1 FROM issues i WHERE CAST(i.id AS CHAR(20))=coalesce(d.value,d.old_value) AND {visible}))
        ORDER BY d.id
    """, (*journal_ids, access.admin, *role_ids, *args), MAX_VALUES)
    text_fields = set()
    keys = {row["prop_key"] for row in rows if row["property"] == "cf"}
    if links and keys:
        text_fields = {str(fid) for fid, in _rows(db, f"""
            SELECT id FROM custom_fields WHERE type='IssueCustomField' AND field_format='text'
            AND id IN ({','.join('?' for _ in keys)})
        """, tuple(keys), MAX_VALUES)}
    for row in rows:
        text = ((row["property"] == "attr" and row["prop_key"] == "description") or
                (row["property"] == "cf" and row["prop_key"] in text_fields))
        prose = extended_prose and text
        details[row["journal_id"]].append({
            "property": _text(row["property"], required=True), "name": _text(row["prop_key"], required=True),
            **({"detail_id": _id(row["id"])} if links and text else {}),
            "old_value": issue_prose(row["old_value"], prose), "new_value": issue_prose(row["value"], prose),
        })
    return details


def visible_journal(db, access, issue, jid, *, mail=False):
    """Filter one update using the same field and note rules as the journal list."""
    pid = issue["project_id"]
    row = db.execute("""
        SELECT id,user_id,created_on,notes,private_notes FROM journals
        WHERE id=? AND journalized_id=? AND journalized_type='Issue'
    """, (jid, issue["id"])).fetchone()
    if not row:
        return None
    if row["private_notes"] and not access.permits(pid, "view_private_notes") and (mail or access.uid != row["user_id"]):
        return None
    details = _journal_details(db, access.journal_access(db, pid, jid), access.roles[pid], [row],
                               extended_prose=True, links=mail)[jid]
    if mail and not details and not (row["notes"] or "").strip():
        return None
    user = access.resolve_names(db, {}, b"")({row["user_id"]})[row["user_id"]]
    return {
        "id": jid, "created_on": timestamp(row["created_on"]), "notes": row["notes"], "user": user,
        "details": [{"property": d["property"], "prop_key": d["name"],
                     "old_value": d["old_value"], "value": d["new_value"],
                     **({"detail_id": d["detail_id"]} if "detail_id" in d else {})} for d in details],
    }


def issue_prose(value, extended):
    return bounded_text(value, MAX_ISSUE_PROSE) if extended else _text(value)


def _journals(db: sqlite3.Connection, access: Access, item: dict, resolve: ResolveNames, numbered: bool) -> None:
    roles = access.roles[item["project"]["id"]]
    can_read_private = access.permits(item["project"]["id"], "view_private_notes")
    # Rails numbers all entries before filtering private notes and sorting for the viewer.
    number = ", row_number() OVER (ORDER BY created_on, id) AS note_index" if numbered else ""
    journals = _rows(db, f"""
        SELECT * FROM (
            SELECT id, user_id, notes, created_on, updated_on, updated_by_id, private_notes{number}
            FROM journals WHERE journalized_type='Issue' AND journalized_id=?
        ) notes WHERE private_notes=FALSE OR ? OR user_id=?
        ORDER BY created_on, id
    """, (item["id"], can_read_private, access.uid))
    details = _journal_details(db, access, roles, journals, extended_prose=numbered, links=numbered)
    journals = [r for r in journals if (issue_prose(r["notes"], True) or "").strip() or details[r["id"]]]
    users = resolve({_id(r[k]) for r in journals for k in ("user_id", "updated_by_id") if r[k]})
    item["journals"] = []
    for row in journals:
        journal = {"id": _id(row["id"])}
        if numbered:
            journal["note_index"] = _id(row["note_index"])
        if row["user_id"] in users:
            journal["user"] = users[row["user_id"]]
        journal.update(notes=row["notes"], created_on=timestamp(row["created_on"]),
                       updated_on=timestamp(row["updated_on"]))
        if row["updated_by_id"] in users:
            journal["updated_by"] = users[row["updated_by_id"]]
        journal.update(private_notes=_boolean(row["private_notes"]), details=details[row["id"]])
        item["journals"].append(journal)


def add_includes(db: sqlite3.Connection, access: Access, page: list[dict], requested: set[str],
                 detail: bool, origin: str, thumbnails: str | None, resolve: ResolveNames, *, numbered=False) -> None:
    """Match the field order in the Rails index and show templates."""
    items = {item["id"]: item for item in page}
    if "children" in requested:
        _children(db, access, page[0])
    if "attachments" in requested:
        add_attachments(db, "Issue", items, origin, thumbnails, resolve)
    if "relations" in requested:
        for issue_id, entries in relations_for(db, access, list(items)).items():
            if entries or not detail:
                items[issue_id]["relations"] = entries
    if "changesets" in requested:
        _changesets(db, access, page[0], resolve)
    if "journals" in requested:
        _journals(db, access, page[0], resolve, numbered)
    if access.caller and requested & {"changesets", "journals"}:
        preferences = _rows(db, "SELECT others FROM user_preferences WHERE user_id=?", (access.uid,), 1)
        # Read only the top-level scalar written by UserPreference.
        raw = (preferences[0][0] or "") if preferences else ""
        if not isinstance(raw, str):
            raise ValueError("Invalid user preferences")
        if re.search(r"^:comments_sorting: desc$", raw, re.M):
            for name in requested & {"changesets", "journals"}:
                page[0][name].reverse()
    if "watchers" in requested:
        _watchers(db, access, page[0], resolve)
    if "allowed_statuses" in requested:
        _allowed_statuses(db, access, page[0])
