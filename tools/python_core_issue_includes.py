# SPDX-License-Identifier: GPL-2.0-or-later
"""Optional issue collections read under the same visibility policy as the issue page."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import TYPE_CHECKING
from urllib.parse import quote

from python_catalog import MAX_ROWS, MAX_VALUES, _boolean
from python_core_projects import InvalidProjectQuery, assignees, permissions_for, timestamp
from python_tracker_xml_route import _text
from python_trackers_route import _id

if TYPE_CHECKING:
    from python_core_issues import Access

MAX_DEPTH = 32
RELATION_TYPES = (
    "relates", "duplicates", "duplicated", "blocks", "blocked", "precedes", "follows",
    "copied_to", "copied_from",
)
IMAGE_TYPES = {"avif", "bmp", "gif", "jpg", "jpe", "jpeg", "png", "webp"}


def issue_includes(value: str, detail: bool) -> set[str]:
    allowed = {"attachments", "relations"}
    if detail:
        allowed.update(("children", "journals"))
    requested = {part.strip() for part in value.split(",") if part.strip()}
    if requested - allowed:
        raise InvalidProjectQuery
    return requested


def _rows(db: sqlite3.Connection, sql: str, args: tuple, limit: int = MAX_ROWS) -> list[sqlite3.Row]:
    rows = db.execute(sql + " LIMIT ?", (*args, limit + 1)).fetchall()
    if len(rows) > limit:
        raise ValueError("Issue collection exceeds the row limit")
    return rows


def _relations(db: sqlite3.Connection, access: Access, items: dict, detail: bool) -> None:
    visible, args = access.visible()
    marks = ",".join("?" for _ in items)
    rows = _rows(db, f"""
        SELECT r.* FROM (
            SELECT *, issue_from_id AS owner, issue_to_id AS other FROM issue_relations
            WHERE issue_from_id IN ({marks})
            UNION ALL
            SELECT *, issue_to_id AS owner, issue_from_id AS other FROM issue_relations
            WHERE issue_to_id IN ({marks})
        ) r JOIN issues i ON i.id=r.other WHERE {visible}
    """, (*items, *items, *args), MAX_VALUES)
    if not detail:
        for item in items.values():
            item["relations"] = []
    for row in sorted(rows, key=lambda r: (RELATION_TYPES.index(r["relation_type"]), r["id"])):
        delay = row["delay"]
        if delay is not None and type(delay) is not int:
            raise ValueError("Invalid issue relation delay")
        items[row["owner"]].setdefault("relations", []).append({
            "id": _id(row["id"]), "issue_id": _id(row["issue_from_id"]),
            "issue_to_id": _id(row["issue_to_id"]), "relation_type": row["relation_type"], "delay": delay,
        })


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


def _attachments(db: sqlite3.Connection, items: dict, origin: str, thumbnails: str) -> None:
    marks = ",".join("?" for _ in items)
    rows = _rows(db, f"""
        SELECT id, container_id, filename, filesize, content_type, description, author_id, created_on
        FROM attachments WHERE container_type='Issue' AND container_id IN ({marks})
        ORDER BY created_on, id
    """, tuple(items))
    authors = assignees(db, {_id(r["author_id"]) for r in rows if r["author_id"] is not None})
    for item in items.values():
        item["attachments"] = []
    for row in rows:
        identifier = _id(row["id"])
        filename = _text(row["filename"], required=True)
        if filename in (".", "..") or "/" in filename or "\\" in filename:
            raise ValueError("Invalid attachment name")
        if type(row["filesize"]) is not int or row["filesize"] < 0:
            raise ValueError("Invalid attachment size")
        encoded = quote(filename, safe="!$&'()*+,;=:@")
        attachment = {
            "id": identifier, "filename": filename, "filesize": row["filesize"],
            "content_type": _text(row["content_type"]), "description": _text(row["description"]),
            "content_url": f"{origin}/attachments/download/{identifier}/{encoded}",
        }
        extension = filename.rpartition(".")[2].lower() if "." in filename else ""
        if ((thumbnails != "none" and extension in IMAGE_TYPES)
                or (thumbnails == "images_and_pdf" and extension in ("pdf", "ai"))):
            attachment["thumbnail_url"] = f"{origin}/attachments/thumbnail/{identifier}"
        if row["author_id"] in authors:
            attachment["author"] = authors[row["author_id"]]
        attachment["created_on"] = timestamp(row["created_on"])
        items[row["container_id"]]["attachments"].append(attachment)


def _journal_details(db: sqlite3.Connection, access: Access, roles: list, journals: list) -> dict:
    details = defaultdict(list)
    if not journals:
        return details
    visible, args = access.visible()
    journal_ids = [_id(row["id"]) for row in journals]
    role_ids = [_id(role["id"]) for role in roles]
    rows = _rows(db, f"""
        SELECT d.journal_id, d.property, d.prop_key, d.old_value, d.value
        FROM journal_details d WHERE d.journal_id IN ({','.join('?' for _ in journal_ids)})
          AND (d.property <> 'cf' OR EXISTS (
            SELECT 1 FROM custom_fields f WHERE f.id=d.prop_key AND f.type='IssueCustomField'
              AND (f.visible=1 OR EXISTS (
                SELECT 1 FROM custom_fields_roles cr WHERE cr.custom_field_id=f.id
                AND cr.role_id IN ({','.join('?' for _ in role_ids)})))))
          AND (d.property <> 'relation' OR EXISTS (
            SELECT 1 FROM issues i WHERE i.id=coalesce(d.value,d.old_value) AND {visible}))
        ORDER BY d.id
    """, (*journal_ids, *role_ids, *args), MAX_VALUES)
    for row in rows:
        details[row["journal_id"]].append({
            "property": _text(row["property"], required=True), "name": _text(row["prop_key"], required=True),
            "old_value": _text(row["old_value"]), "new_value": _text(row["value"]),
        })
    return details


def _journals(db: sqlite3.Connection, access: Access, item: dict) -> None:
    roles = access.roles[item["project"]["id"]]
    can_read_private = "view_private_notes" in permissions_for(roles)
    journals = _rows(db, """
        SELECT id, user_id, notes, created_on, updated_on, updated_by_id, private_notes
        FROM journals WHERE journalized_type='Issue' AND journalized_id=?
            AND (private_notes=0 OR ?=1)
        ORDER BY created_on, id
    """, (item["id"], can_read_private))
    details = _journal_details(db, access, roles, journals)
    journals = [r for r in journals if (_text(r["notes"]) or "").strip() or details[r["id"]]]
    users = assignees(db, {_id(r[k]) for r in journals for k in ("user_id", "updated_by_id") if r[k]})
    item["journals"] = []
    for row in journals:
        journal = {"id": _id(row["id"])}
        if row["user_id"] in users:
            journal["user"] = users[row["user_id"]]
        journal.update(notes=row["notes"], created_on=timestamp(row["created_on"]),
                       updated_on=timestamp(row["updated_on"]))
        if row["updated_by_id"] in users:
            journal["updated_by"] = users[row["updated_by_id"]]
        journal.update(private_notes=_boolean(row["private_notes"]), details=details[row["id"]])
        item["journals"].append(journal)


def add_includes(db: sqlite3.Connection, access: Access, page: list[dict], requested: set[str],
                 detail: bool, origin: str, thumbnails: str) -> None:
    """Match the field order in the Rails index and show templates."""
    items = {item["id"]: item for item in page}
    if "children" in requested:
        _children(db, access, page[0])
    if "attachments" in requested:
        _attachments(db, items, origin, thumbnails)
    if "relations" in requested:
        _relations(db, access, items, detail)
    if "journals" in requested:
        _journals(db, access, page[0])
