# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared priorities, document categories, time activities and project overrides."""

import re
from collections import defaultdict
from datetime import UTC, datetime
from html import escape

from python_catalog import MAX_ROWS, MAX_VALUES
from python_core_field_forms import (
    InvalidField, checkbox, checked_name, deletion, flag, heading, inputs, ordered, related, replacement, revision, text_input,
)
from python_core_issue_bulk_form import page
from python_core_issue_fields import check_custom, custom_html
from python_core_membership_writes import bounded_rows
from python_core_project_tree import permitted
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_row
from python_core_time_html import _hidden
from python_core_time_policy import local_day
from python_core_user_editor import principal_controls
from python_core_workflow_forms import admin_form, confirm, project_form
from python_core_write_fields import _form, _values, delete_fields, prepare_fields, save_fields
from python_core_writes import WriteResponse, identifier

ACTIVITY = "TimeEntryActivity"
PRIORITY = "IssuePriority"
CATEGORY = "DocumentCategory"
TITLES = {PRIORITY: "Issue priorities", CATEGORY: "Document categories", ACTIVITY: "Time tracking activities"}
ORDER = "UPDATE enumerations SET position=? WHERE id=?"


def _rows(db, pid=None):
    return {r["id"]: dict(r) for r in bounded_rows(db, """
        SELECT id,type,name,is_default,active,position,position_name,project_id,parent_id
        FROM enumerations WHERE (project_id IS NULL OR project_id=?) AND type IN
        ('IssuePriority','DocumentCategory','TimeEntryActivity') ORDER BY position,id
    """, (pid,), MAX_VALUES)}


def _directory(rows, writable):
    parts = heading("Enumerations")
    for kind, title in TITLES.items():
        parts.append(f"<h2>{title}</h2>")
        if writable:
            parts.append(f'<a href="/enumerations/new?type={kind}">New {title.lower()} item</a>')
        for key, row in rows.items():
            if row["type"] != kind:
                continue
            status = "Active" if row["active"] else "Inactive"
            if row["is_default"]:
                status += " · Default"
            parts.append(f'<div class="entry"><div><strong>{escape(row["name"])}</strong><br><small>{status}</small></div>')
            if writable:
                parts.append(f'<a href="/enumerations/{key}/edit">Edit</a>')
            parts.append("</div>")
    return page(parts)


def _usage(db, kind, key):
    if kind == PRIORITY:
        return related(db.execute("SELECT id,lock_version FROM issues WHERE priority_id=? ORDER BY id", (key,)))
    if kind == CATEGORY:
        return related(db.execute("SELECT id FROM documents WHERE category_id=? ORDER BY id", (key,)))
    return related(db.execute("""
        SELECT id,project_id,activity_id FROM time_entries WHERE activity_id=? OR activity_id IN
        (SELECT id FROM enumerations WHERE parent_id=? AND type='TimeEntryActivity') ORDER BY id
    """, (key, key)))


def _priorities(db):
    rows = db.execute("""
        SELECT id,is_default,position,active FROM enumerations WHERE type='IssuePriority' ORDER BY position,id
    """).fetchall()
    active = [r for r in rows if r["active"]]
    if not active:
        return
    base = next((r["position"] for r in rows if r["is_default"]), active[(len(active) - 1) // 2]["position"])
    for i, row in enumerate(active):
        name = "default"
        if row["position"] < base:
            name = "lowest" if not i else f"low{i + 1}"
        elif row["position"] > base:
            name = "highest" if i == len(active) - 1 else f"high{len(active) - i}"
        db.execute("UPDATE enumerations SET position_name=? WHERE id=?", (name, row["id"]))


def _remove(db, kind, key, items, children, target, storage):
    if target:
        if kind == PRIORITY:
            db.execute("UPDATE issues SET priority_id=?,lock_version=lock_version+1 WHERE priority_id=?", (target, key))
        elif kind == CATEGORY:
            db.execute("UPDATE documents SET category_id=? WHERE category_id=?", (target, key))
        else:
            db.execute("""
                UPDATE time_entries SET activity_id=? WHERE activity_id=? OR activity_id IN
                (SELECT id FROM enumerations WHERE parent_id=? AND type='TimeEntryActivity')
            """, (target, key, key))
    for item in [*children, key]:
        if kind == ACTIVITY:
            db.execute("UPDATE roles SET default_time_entry_activity_id=? WHERE default_time_entry_activity_id=?", (target, item))
        delete_fields(db, kind, item, storage)
        if db.execute("DELETE FROM enumerations WHERE id=?", (item,)).rowcount != 1:
            raise ValueError("Incomplete owner deletion")
    ordered(db, ORDER, items, key, deleting=True)


def _attrs(pairs):
    flags = {"enumeration[active]", "enumeration[is_default]"}
    switches = inputs([(k, v) for k, v in pairs if k in flags], flags=flags)
    rest = [(k, v) for k, v in pairs if k not in switches]
    return _form(rest + list(switches.items()), "enumeration", multiple_custom=True)


def _widgets(controls, prefix):
    markers = [_hidden(f"{prefix}[custom_field_values][{fid}][]", "")
               for fid, (field, _, _, _) in controls.items() if field["multiple"]]
    return "".join(markers) + custom_html(controls, model=prefix)


def _changes(db, kind, key, controls, attrs, today, *, delegated=False):
    check_custom(controls, attrs)
    errors = []
    changes = prepare_fields(db, kind, None, key, attrs, [], not delegated, today, errors)
    if delegated:
        changes = {fid: change for fid, change in changes.items() if fid in controls}
    if errors:
        raise InvalidField("Check the custom field values.")
    return changes


def _save(db, kind, key, items, controls, attrs, today):
    if not attrs or attrs.keys() - {"name", "position", "active", "is_default", "custom_field_values"}:
        raise InvalidProjectQuery
    row = items.get(key, {})
    name = checked_name(attrs.get("name", row.get("name")))
    if any(k != key and r["name"] == name for k, r in items.items()):
        raise InvalidField("Name has already been taken.")
    active = bool(flag(attrs.get("active", row.get("active", 1))))
    default = bool(flag(attrs.get("is_default", row.get("is_default", 0))))
    changes = _changes(db, kind, key, controls, attrs, today)
    if default and not row.get("is_default"):
        db.execute("UPDATE enumerations SET is_default=FALSE WHERE type=?", (kind,))
    if key:
        db.execute("UPDATE enumerations SET name=?,active=?,is_default=? WHERE id=?", (name, active, default, key))
        if kind == ACTIVITY and name != row["name"]:
            db.execute("UPDATE enumerations SET name=? WHERE type=? AND parent_id=? AND name=?",
                       (name, kind, key, row["name"]))
    else:
        if len(items) >= MAX_ROWS:
            raise InvalidField("Too many enumerations.")
        key = db.execute("INSERT INTO enumerations(type,name,active,is_default) VALUES(?,?,?,?)",
                         (kind, name, active, default)).lastrowid
    ordered(db, ORDER, items, key, attrs.get("position"))
    save_fields(db, kind, key, changes)


def enumerations(db, actor, key, method, query, meta, pairs, writable, token, new, storage, *,
                 session=None, deletable=True):
    rows = _rows(db)
    if not key and not new and token is None:
        if query:
            raise InvalidProjectQuery
        return _directory(rows, writable)
    attrs = _attrs(pairs)
    if key:
        if key not in rows:
            raise ProjectNotFound
        kind = rows[key]["type"]
    else:
        kind = query.pop("type", None) if new else attrs.pop("type", None)
        if kind not in TITLES:
            raise ProjectNotFound
    if query or meta and method != "DELETE":
        raise InvalidProjectQuery
    items = {i: row for i, row in rows.items() if row["type"] == kind}
    children = dict(bounded_rows(db, "SELECT id,project_id FROM enumerations WHERE parent_id=? AND type=? ORDER BY id",
                                 (key, kind)))
    used = _usage(db, kind, key) if key else (0, None)
    today = local_day(db, actor, datetime.now(UTC))
    controls = principal_controls(db, key, today, kind)
    dependencies = []
    if key:
        dependencies.append(related(db.execute("""
            SELECT id,customized_id,custom_field_id,value FROM custom_values
            WHERE customized_type='Enumeration' AND (customized_id=? OR customized_id IN
                (SELECT id FROM enumerations WHERE parent_id=? AND type=?)) ORDER BY id
        """, (key, key, kind))))
        if kind == ACTIVITY:
            dependencies.append(related(db.execute("""
                SELECT id,default_time_entry_activity_id FROM roles WHERE default_time_entry_activity_id=? OR
                default_time_entry_activity_id IN (SELECT id FROM enumerations WHERE parent_id=? AND type=?)
                ORDER BY id
            """, (key, key, kind))))
    rev = revision(token, actor, kind, key, items, controls, children, used, dependencies)
    if token is None:
        row = items.get(key, {})
        url = f"/enumerations/{key}" if key else "/enumerations"
        parts = heading(TITLES[kind]) + [admin_form(url, rev, session, "patch" if key else "post")]
        if not key:
            parts.append(_hidden("enumeration[type]", kind))
        position = list(items).index(key) + 1 if key else len(items) + 1
        parts.extend(['<div class="grid">', text_input("enumeration[name]", "Name", row.get("name"), required=True),
                      text_input("enumeration[position]", "Position", position),
                      checkbox("enumeration[active]", "Active", row.get("active", 1)),
                      checkbox("enumeration[is_default]", "Default", row.get("is_default"))])
        parts.append(_widgets(controls, "enumeration"))
        parts.append("</div><button>Save</button></form>")
        if key and deletable:
            targets = {str(i): r["name"] for i, r in items.items() if i != key}
            message = f"Delete this item and {len(children)} project overrides. Linked records: {used[0]}."
            if kind == ACTIVITY:
                message += f" Role defaults to transfer or clear: {dependencies[-1][0]}."
            parts.extend(deletion(url, rev, message, targets, session=session, admin=True))
        return page(parts)
    if method == "DELETE":
        if attrs:
            raise InvalidProjectQuery
        target = replacement(meta, items, key, used[0])
        _remove(db, kind, key, items, children, target, storage)
    else:
        _save(db, kind, key, items, controls, attrs, today)
    if kind == PRIORITY:
        _priorities(db)
    if kind == ACTIVITY:
        # Read the final order once, then update all overrides of each shared activity together.
        parents = bounded_rows(db, """
            SELECT id,position FROM enumerations WHERE type='TimeEntryActivity' AND project_id IS NULL
            AND id IN (SELECT parent_id FROM enumerations WHERE type='TimeEntryActivity' AND parent_id IS NOT NULL)
        """, ())
        db.executemany("UPDATE enumerations SET position=? WHERE type='TimeEntryActivity' AND parent_id=?",
                       [(position, parent) for parent, position in parents])
    return WriteResponse(302, location=b"/enumerations")


def _overrides(db, pid, items, selected, controls, pairs, today, delegated):
    grouped = defaultdict(list)
    for key, value in pairs:
        match = re.fullmatch(r"enumerations\[([0-9]+)\](\[.+\])", key)
        if not match or identifier(match[1]) not in selected:
            raise InvalidProjectQuery
        grouped[int(match[1])].append(("enumeration" + match[2], value))
    if not grouped:
        raise InvalidProjectQuery
    for item, group in grouped.items():
        row = items[item]
        attrs = _attrs(group)
        if attrs.keys() - {"parent_id", "active", "custom_field_values"}:
            raise InvalidProjectQuery
        active = bool(flag(attrs.get("active", row["active"])))
        current = controls[item]
        check_custom(current, attrs)
        if row["project_id"] is None:
            if identifier(attrs.pop("parent_id", None)) != item:
                raise InvalidProjectQuery
            requested = _values(attrs)
            changed = active != row["active"]
            for fid, (field, _, old, _) in current.items():
                if fid in requested:
                    value = requested[fid]
                    new = [v for v in value if v] if isinstance(value, list) else [value] if value else []
                    changed |= new != old
                elif old:
                    attrs.setdefault("custom_field_values", {})[str(fid)] = old if field["multiple"] else old[0]
            if not changed:
                continue
            if len(items) >= MAX_VALUES or any(
                    child["project_id"] == pid and child["name"] == row["name"] for child in items.values()):
                raise InvalidField("Cannot create another override for this activity.")
            changes = _changes(db, ACTIVITY, None, current, attrs, today, delegated=delegated)
            new_id = db.execute("""
                INSERT INTO enumerations(type,name,position,project_id,parent_id,active,is_default)
                VALUES('TimeEntryActivity',?,?,?,?,?,FALSE)
            """, (row["name"], row["position"], pid, item, active)).lastrowid
            db.execute("UPDATE time_entries SET activity_id=? WHERE project_id=? AND activity_id=?", (new_id, pid, item))
            save_fields(db, ACTIVITY, new_id, changes)
            items[new_id] = dict(row, id=new_id, project_id=pid, parent_id=item)
            if delegated:
                # Retain private activity values without including them in the project form.
                db.execute("""
                    INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value)
                    SELECT 'Enumeration',?,v.custom_field_id,v.value FROM custom_values v
                    JOIN custom_fields f ON f.id=v.custom_field_id
                    WHERE v.customized_type='Enumeration' AND v.customized_id=? AND f.visible=FALSE
                    AND f.type='TimeEntryActivityCustomField' AND f.field_format<>'attachment'
                """, (new_id, item))
        else:
            if "parent_id" in attrs:
                raise InvalidProjectQuery
            changes = _changes(db, ACTIVITY, item, current, attrs, today, delegated=delegated)
            db.execute("UPDATE enumerations SET active=? WHERE id=? AND project_id=?", (active, item, pid))
            save_fields(db, ACTIVITY, item, changes)


def activities(db, caller, project_key, method, meta, pairs, writable, token, storage, *, session=None, reset=True):
    project = project_row(db, project_key, caller)
    pid = project["id"]
    if (project["status"] != 1 or not permitted(db, caller, pid, "manage_project_activities")
            or not db.execute("SELECT 1 FROM enabled_modules WHERE project_id=? AND name='time_tracking'", (pid,)).fetchone()):
        raise ProjectUnavailable
    items = {i: row for i, row in _rows(db, pid).items() if row["type"] == ACTIVITY}
    children = {r["parent_id"]: i for i, r in items.items() if r["project_id"] == pid}
    parents = [i for i, r in items.items() if r["project_id"] is None]
    if len(children) != len(items) - len(parents) or children.keys() - set(parents):
        raise InvalidField("Use Rails to resolve ambiguous project activities.")
    selected = [children.get(i, i) for i in parents]
    today = local_day(db, caller.uid, datetime.now(UTC))
    controls = {}
    size = 0
    for i in selected:
        controls[i] = principal_controls(db, i, today, ACTIVITY, visible_roles=None if caller.admin else set())
        size += sum(1 + len(options or {}) for _, options, *_ in controls[i].values())
        if size > MAX_VALUES or len(selected) > MAX_ROWS:
            raise InvalidField("Too many activity controls.")
    usage = related(db.execute("SELECT id,activity_id FROM time_entries WHERE project_id=? ORDER BY id", (pid,)))
    stored = related(db.execute("""
        SELECT v.id,v.customized_id,v.custom_field_id,v.value FROM custom_values v
        JOIN enumerations e ON e.id=v.customized_id WHERE v.customized_type='Enumeration'
        AND e.type='TimeEntryActivity' AND (e.project_id IS NULL OR e.project_id=?) ORDER BY v.id
    """, (pid,)))
    rev = revision(token, caller.uid, pid, items, controls, usage, stored)
    base = f"/projects/{project_key}"
    url = base + "/enumerations"
    if token is None:
        parts = heading(project["name"] + " · Activities", admin=False)
        if writable:
            parts.append(project_form(url, rev, session, "put"))
        parts.append('<div class="grid">')
        for i in selected:
            row = items[i]
            prefix = f"enumerations[{i}]"
            label = "Project" if row["project_id"] else "Shared"
            parts.append(f'<fieldset{"" if writable else " disabled"}><legend>{escape(row["name"])} · {label}</legend>')
            if not row["project_id"]:
                parts.append(_hidden(prefix + "[parent_id]", i))
            parts.append(checkbox(prefix + "[active]", "Active", row["active"]))
            parts.append(_widgets(controls[i], prefix))
            parts.append("</fieldset>")
        parts.append("</div>")
        if writable:
            parts.append("<button>Save activities</button></form>")
            if children and reset:
                parts.extend([project_form(url, rev, session, "delete"),
                              confirm("Transfer time entries back to shared activities"),
                              "<button>Reset activities</button></form>"])
        return page(parts)
    if method == "DELETE":
        if pairs or meta != {"confirm": "1"}:
            raise InvalidField("Confirm the project reset first.")
        for parent, child in children.items():
            if db.execute("SELECT 1 FROM time_entries WHERE activity_id=? AND project_id<>? LIMIT 1", (child, pid)).fetchone():
                raise InvalidField("Activity has time entries in another project.")
            db.execute("UPDATE time_entries SET activity_id=? WHERE project_id=? AND activity_id=?", (parent, pid, child))
            if db.execute("SELECT 1 FROM roles WHERE default_time_entry_activity_id=? LIMIT 1", (child,)).fetchone():
                raise InvalidField("Change the role default before resetting this activity.")
            delete_fields(db, ACTIVITY, child, storage)
            if db.execute("DELETE FROM enumerations WHERE id=? AND project_id=?", (child, pid)).rowcount != 1:
                raise ValueError("Incomplete owner deletion")
    else:
        if meta:
            raise InvalidProjectQuery
        _overrides(db, pid, items, selected, controls, pairs, today, not caller.admin)
    return WriteResponse(302, location=(base + "/settings/activities").encode())
