# SPDX-License-Identifier: GPL-2.0-or-later
"""Validation and storage for tracker and issue status forms."""

import re

from python_catalog import MAX_ROWS
from python_core_issue_policy import CORE_FIELDS
from python_core_projects import InvalidProjectQuery
from python_core_workflow_forms import parameters
from python_core_workflow_writes import MAX_CELLS, choices
from python_core_writes import identifier


def _flag(fields, name, default):
    value = fields.pop(name, str(int(default)))
    if value not in ("0", "1"):
        raise InvalidProjectQuery
    return int(value)


def _bits(selected, default):
    if selected is None:
        return default
    if set(selected) - set(CORE_FIELDS) - {""}:
        raise InvalidProjectQuery
    return sum(1 << i for i, name in enumerate(CORE_FIELDS) if name not in selected)


def _links(db, tid, fields, projects, *, creating=False):
    if fields is not None:
        if not creating:
            db.execute("DELETE FROM custom_fields_trackers WHERE tracker_id=?", (tid,))
        db.executemany("INSERT INTO custom_fields_trackers(tracker_id,custom_field_id) VALUES(?,?)",
                       [(tid, fid) for fid in fields])
    if projects is not None:
        if not creating:
            db.execute("DELETE FROM projects_trackers WHERE tracker_id=?", (tid,))
        db.executemany("INSERT INTO projects_trackers(tracker_id,project_id) VALUES(?,?)",
                       [(tid, pid) for pid in projects])
    if (db.execute("SELECT count(*) FROM custom_fields_trackers").fetchone()[0] > MAX_CELLS or
            db.execute("SELECT count(*) FROM projects_trackers").fetchone()[0] > MAX_CELLS):
        raise InvalidProjectQuery


def update_fields(db, data, pairs):
    arrays = {f"trackers[{tid}][{field}][]" for tid in data.trackers for field in ("core_fields", "custom_field_ids")}
    params = parameters(pairs, arrays)
    if not params or params.keys() - arrays:
        raise InvalidProjectQuery
    for tid in data.trackers:
        core = params.get(f"trackers[{tid}][core_fields][]")
        fields = params.get(f"trackers[{tid}][custom_field_ids][]")
        if core is not None:
            db.execute("UPDATE trackers SET fields_bits=? WHERE id=?", (_bits(core, 0), tid))
        if fields is not None:
            _links(db, tid, choices(fields, data.custom), None)


def _save_tracker(db, data, tid, row, values, attrs, source):
    status = identifier(attrs.pop("default_status_id", row.get("default_status_id")))
    bits = _bits(attrs.pop("core_fields[]", None), row.get("fields_bits", 0))
    fields = choices(attrs.pop("custom_field_ids[]"), data.custom) if "custom_field_ids[]" in attrs else None
    projects = choices(attrs.pop("project_ids[]"), data.projects) if "project_ids[]" in attrs else None
    values += (status, bits, _flag(attrs, "is_in_roadmap", row.get("is_in_roadmap", 1)),
               _flag(attrs, "private_by_default", row.get("private_by_default", 0)))
    if attrs or status not in data.statuses or (source and (tid or source not in data.trackers)):
        raise InvalidProjectQuery
    if tid:
        db.execute("""
            UPDATE trackers SET name=?,description=?,default_status_id=?,fields_bits=?,is_in_roadmap=?,private_by_default=?
            WHERE id=?
        """, (*values, tid))
        _links(db, tid, fields, projects)
        return tid
    tid = db.execute("""
        INSERT INTO trackers(name,description,default_status_id,fields_bits,is_in_roadmap,private_by_default)
        VALUES(?,?,?,?,?,?)
    """, values).lastrowid
    _links(db, tid, fields, projects, creating=True)
    if source and data.eligible:
        data.copy(db, source, None, [(tid, rid) for rid in data.eligible], creating=True)
    return tid


def _save_status(db, sid, row, values, attrs):
    closed = _flag(attrs, "is_closed", row.get("is_closed", 0))
    ratio = attrs.pop("default_done_ratio", row.get("default_done_ratio"))
    if ratio in ("", None):
        ratio = None
    elif not re.fullmatch(r"[0-9]{1,3}", str(ratio)) or int(ratio) > 100:
        raise InvalidProjectQuery
    if attrs:
        raise InvalidProjectQuery
    values += (closed, ratio)
    if sid is None:
        return db.execute("""
            INSERT INTO issue_statuses(name,description,is_closed,default_done_ratio) VALUES(?,?,?,?)
        """, values).lastrowid
    db.execute("UPDATE issue_statuses SET name=?,description=?,is_closed=?,default_done_ratio=? WHERE id=?",
               (*values, sid))
    if closed and not row["is_closed"]:
        db.execute("""
            UPDATE issues SET closed_on=coalesce((
                SELECT max(j.created_on) FROM journals j JOIN journal_details d ON d.journal_id=j.id
                WHERE j.journalized_type='Issue' AND j.journalized_id=issues.id
                AND d.property='attr' AND d.prop_key='status_id' AND d.value=?
            ),created_on) WHERE status_id=? AND closed_on IS NULL
        """, (str(sid), sid))
    return sid


def apply_ratios(db):
    db.execute("""
        UPDATE issues SET done_ratio=(SELECT default_done_ratio FROM issue_statuses WHERE id=issues.status_id),
                          lock_version=coalesce(lock_version,0)+1
        WHERE status_id IN (SELECT id FROM issue_statuses WHERE default_done_ratio BETWEEN 0 AND 100)
    """)


def _positions(db, tracker, items, ordered):
    changes = [(index, key) for index, key in enumerate(ordered, 1)
               if key not in items or items[key]["position"] != index]
    db.executemany("UPDATE trackers SET position=? WHERE id=?" if tracker else
                   "UPDATE issue_statuses SET position=? WHERE id=?", changes)


def delete(db, tracker, items, key):
    if tracker:
        if db.execute("SELECT 1 FROM issues WHERE tracker_id=? LIMIT 1", (key,)).fetchone():
            return "This tracker is used by issues."
        db.execute("DELETE FROM workflows WHERE tracker_id=?", (key,))
        db.execute("DELETE FROM custom_fields_trackers WHERE tracker_id=?", (key,))
        db.execute("DELETE FROM projects_trackers WHERE tracker_id=?", (key,))
        db.execute("DELETE FROM trackers WHERE id=?", (key,))
    else:
        if db.execute("""
            SELECT 1 WHERE EXISTS(SELECT 1 FROM issues WHERE status_id=?)
            OR EXISTS(SELECT 1 FROM trackers WHERE default_status_id=?)
            OR EXISTS(SELECT 1 FROM issue_board_limits WHERE issue_status_id=?)
        """, (key, key, key)).fetchone():
            return "This status is used by issues, trackers or board limits."
        db.execute("DELETE FROM workflows WHERE old_status_id=? OR new_status_id=?", (key, key))
        db.execute("DELETE FROM issue_statuses WHERE id=?", (key,))
    _positions(db, tracker, items, [i for i in items if i != key])


def save(db, data, tracker, items, key, pairs):
    prefix = "tracker" if tracker else "issue_status"
    params = parameters(pairs, ("tracker[project_ids][]", "tracker[core_fields][]", "tracker[custom_field_ids][]"))
    source = params.pop("copy_workflow_from", "") if tracker and not key else ""
    attrs = {}
    for name, value in params.items():
        match = re.fullmatch(prefix + r"\[([a-z_]+)\](\[\])?", name)
        if not match:
            raise InvalidProjectQuery
        attrs[match[1] + (match[2] or "")] = value
    if not attrs or not key and len(items) >= MAX_ROWS:
        raise InvalidProjectQuery
    row = items.get(key, {})
    name = attrs.pop("name", row.get("name", ""))
    desc = attrs.pop("description", row.get("description"))
    if not name.strip() or len(name) > 30 or "\x00" in name or len(desc or "") > 255 or "\x00" in (desc or ""):
        return "Enter a name of up to 30 characters and a description of up to 255 characters."
    if any(other != key and item["name"] == name for other, item in items.items()):
        return "Name has already been taken."
    ordered = [i for i in items if i != key]
    position = identifier(attrs.pop("position", list(items).index(key) + 1 if key else len(items) + 1))
    if tracker:
        key = _save_tracker(db, data, key, row, (name, desc), attrs, identifier(source) if source else None)
    else:
        key = _save_status(db, key, row, (name, desc), attrs)
    ordered.insert(min(position - 1, len(ordered)), key)
    _positions(db, tracker, items, ordered)
