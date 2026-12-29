# SPDX-License-Identifier: GPL-2.0-or-later
"""Opt-in project administration for the standalone API."""

import re
from datetime import UTC, datetime
from pathlib import Path

from python_catalog import MAX_ROWS, WriteOperation
from python_core_auth import authenticated_snapshot
from python_core_custom_fields import _list_values
from python_core_membership_writes import GrantChanges, bounded_rows
from python_core_project_jobs import schedule
from python_core_project_tree import ProjectTree, inherit, permitted
from python_core_projects import (
    PROJECT_PATH, InvalidProjectQuery, ProjectNotFound, ProjectQuery, ProjectUnavailable,
    default_version, global_permission, permissions_for, project_roles, project_row, render_projects,
)
from python_core_storage import FileChanges
from python_core_time_policy import local_day
from python_core_version_writes import check_versions
from python_core_write_fields import decode_record, prepare_fields, save_fields
from python_core_writes import FieldError, WriteResponse, identifier, validation_errors
from python_tracker_xml_route import _text

PROJECT_ACTION_PATH = re.compile(
    r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/(?P<action>archive|unarchive|close|reopen)\.(?P<format>json|xml)"
)
OPERATIONS = {
    "POST": WriteOperation.CREATE_PROJECT,
    "PUT": WriteOperation.UPDATE_PROJECT,
    "PATCH": WriteOperation.UPDATE_PROJECT,
    "DELETE": WriteOperation.SCHEDULE_PROJECT,
}
DEFAULT_MODULES = "issue_tracking time_tracking news documents files wiki repository boards calendar gantt".split()
LINKS = {
    "tracker_ids": ("projects_trackers", "tracker_id"),
    "issue_custom_field_ids": ("custom_fields_projects", "custom_field_id"),
    "enabled_module_names": ("enabled_modules", "name"),
}
RESTRICTED = {
    "is_public": "select_project_publicity",
    "enabled_module_names": "select_project_modules",
    "inherit_members": "manage_members",
}
DEFAULT_IDS = ("default_version_id", "default_assigned_to_id", "default_issue_query_id")
ATTRIBUTES = {"identifier", "name", "description", "homepage", "parent_id", "custom_fields",
              "custom_field_values", "status", *LINKS, *RESTRICTED, *DEFAULT_IDS}


def _transition(db, tree, pid, action, caller, language, fmt, stamp):
    row = tree.rows[pid]
    if action in ("archive", "unarchive"):
        if not caller.admin:
            raise ProjectUnavailable
    elif row["status"] not in (1, 5) or not permitted(db, caller, pid, "close_project"):
        raise ProjectUnavailable
    if any(r["status"] == 10 for r in tree.subtree(pid)):
        raise ProjectUnavailable
    bounds = row["lft"], row["rgt"]
    if action == "archive":
        if db.execute("""
            SELECT 1 FROM issues i JOIN projects target ON target.id=i.project_id
            JOIN versions v ON v.id=i.fixed_version_id JOIN projects owner ON owner.id=v.project_id
            WHERE owner.lft BETWEEN ? AND ? AND target.lft NOT BETWEEN ? AND ? LIMIT 1
        """, bounds * 2).fetchone():
            return validation_errors(db, caller.user["id"], language,
                                     [FieldError("base", "error_can_not_archive_project")], fmt)
        # Project#archive! saves each descendant before its parent. The save
        # callback materializes missing custom values even on existing records.
        missing = bounded_rows(db, """
            SELECT p.id,f.id FROM projects p CROSS JOIN custom_fields f
            WHERE p.lft BETWEEN ? AND ? AND f.type='ProjectCustomField'
              AND NOT EXISTS (SELECT 1 FROM custom_values v WHERE v.customized_type='Project'
                              AND v.customized_id=p.id AND v.custom_field_id=f.id)
            ORDER BY p.rgt,f.position,f.id
        """, bounds)
        db.executemany("""
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value)
            VALUES('Project',?,?,NULL)
        """, missing)
        db.execute("UPDATE projects SET status=9,updated_on=? WHERE lft BETWEEN ? AND ? AND status<>9",
                   (stamp, *bounds))
    elif action == "unarchive":
        if row["status"] != 1:
            closed = db.execute("SELECT 1 FROM projects WHERE lft<? AND rgt>? AND status=5", bounds).fetchone()
            db.execute("UPDATE projects SET status=? WHERE lft<=? AND rgt>=? AND status=9",
                       (5 if closed else 1, *bounds))
    else:
        old, new = (1, 5) if action == "close" else (5, 1)
        db.execute("UPDATE projects SET status=? WHERE lft BETWEEN ? AND ? AND status=?", (new, *bounds, old))
    return WriteResponse(204)


def _flag(value):
    if value in ("1", "true", "on", True):
        return True
    if value in ("0", "false", "off", False):
        return False
    raise InvalidProjectQuery


def _string(value):
    try:
        return _text(value)
    except ValueError as exc:
        raise InvalidProjectQuery from exc


def _successor(previous):
    # Ruby String#succ carries across separators only within the same character class.
    chars = list(previous)
    carry = None
    separator = False
    for index in reversed(range(len(chars))):
        ch = chars[index]
        if not ch.isalnum():
            separator = True
            continue
        if separator and carry and ch.isdigit() != carry[1].isdigit():
            break
        separator = False
        if ch not in ("9", "z"):
            chars[index] = chr(ord(ch) + 1)
            return "".join(chars)
        chars[index] = "0" if ch == "9" else "a"
        carry = index, "1" if ch == "9" else "a"
    if carry:
        chars.insert(*carry)
    else:
        chars[-1] = chr(ord(chars[-1]) + 1)
    return "".join(chars)


def tracker_defaults(raw):
    """Rails nil follows the live tracker list. A serialized empty array selects none."""
    if raw is None or raw.strip() in ("", "---", "--- null", "--- ~"):
        return None
    if raw.strip() == "--- []":
        return ()
    header, *lines = raw.splitlines()
    if header.rstrip() != "---" or len(lines) > MAX_ROWS:
        raise ValueError("Invalid default trackers")
    ids = []
    for line in lines:
        match = re.fullmatch(r"""- (['"]?)([1-9][0-9]{0,18})\1""", line)
        if not match:
            raise ValueError("Invalid tracker ID")
        ids.append(match[2])
    return tuple(ids)


def _defaults(db, attrs):
    rows = bounded_rows(db, """
        SELECT name,value FROM settings WHERE name IN ('default_projects_public','default_projects_modules',
            'default_projects_tracker_ids','sequential_project_identifiers','new_project_user_role_id')
    """, (), 5)
    settings = dict(rows)
    if len(settings) != len(rows):
        raise ValueError("Ambiguous project defaults")
    if "identifier" not in attrs and settings.get("sequential_project_identifiers") == "1":
        last = db.execute("SELECT identifier FROM projects ORDER BY id DESC LIMIT 1").fetchone()
        if last and last[0]:
            attrs["identifier"] = _successor(last[0])
    if "enabled_module_names" not in attrs:
        raw = settings.get("default_projects_modules")
        attrs["enabled_module_names"] = DEFAULT_MODULES if raw is None else _list_values(raw)
    if "tracker_ids" not in attrs:
        raw = settings.get("default_projects_tracker_ids")
        selected = tracker_defaults(raw)
        trackers = bounded_rows(db, "SELECT id FROM trackers ORDER BY position,id", (), MAX_ROWS)
        attrs["tracker_ids"] = [n for n, in trackers if selected is None or str(n) in selected]
    return settings.get("default_projects_public", "1")


def _safe_attributes(db, caller, pid, attrs):
    if attrs.keys() - ATTRIBUTES:
        raise InvalidProjectQuery
    if caller.admin:
        return [], None
    if pid:
        roles = project_roles(db, [pid], caller)[pid]
        role = None
        grants = permissions_for(roles)
    else:
        role = db.execute("""
            SELECT id,permissions FROM roles WHERE builtin=0 ORDER BY
            (CAST(id AS CHAR(20))=(SELECT value FROM settings WHERE name='new_project_user_role_id')) DESC,
            position,id LIMIT 1
        """).fetchone()
        if not role:
            raise ValueError("No default project role")
        roles = []
        grants = permissions_for([role])
    for field, permission in RESTRICTED.items():
        if permission not in grants or not caller.permits_scope(permission):
            attrs.pop(field, None)
    return roles, role


def _validate(db, name, slug, homepage, creating):
    errors = []
    for key, value in (("name", name), ("identifier", slug)):
        if not value or not value.strip():
            errors.append(FieldError(key, "blank"))
    if creating and db.execute("SELECT 1 FROM projects WHERE identifier=?", (slug,)).fetchone():
        errors.append(FieldError("identifier", "taken"))
    for key, value, limit in (("name", name, 255), ("homepage", homepage, 255), ("identifier", slug, 100)):
        if value and len(value) > limit:
            errors.append(FieldError(key, "too_long", limit))
    if creating and slug:
        if not re.fullmatch("[a-z0-9_-]+", slug) or slug.isdigit():
            errors.append(FieldError("identifier", "invalid"))
        if slug in ("new", "autocomplete", "bulk_destroy"):
            errors.append(FieldError("identifier", "exclusion"))
    return errors


def _parent_allowed(db, caller, tree, pid, parent):
    if parent is None:
        return global_permission(db, caller, "add_project")
    target = tree.rows.get(parent)
    if not target or target["status"] != 1:
        return False
    if pid and tree.rows[pid]["lft"] <= target["lft"] <= tree.rows[pid]["rgt"]:
        return False
    return permitted(db, caller, parent, "add_subprojects")


def _links(db, attrs):
    changes = {}
    for key in LINKS:
        if key not in attrs:
            continue
        raw = attrs[key]
        if not isinstance(raw, list) or len(raw) > MAX_ROWS:
            raise InvalidProjectQuery
        if key == "enabled_module_names":
            values = [_string(v) for v in raw]
            changes[key] = list(dict.fromkeys(v for v in values if v and v.strip()))
        else:
            values = list(dict.fromkeys(identifier(v) for v in raw if v != ""))
            if values:
                marks = ",".join("?" for _ in values)
                table = "trackers" if key == "tracker_ids" else "custom_fields"
                clause = "" if table == "trackers" else " AND type='IssueCustomField'"
                sql = f"SELECT COUNT(*) FROM {table} WHERE id IN ({marks}){clause}"
                if db.execute(sql, values).fetchone()[0] != len(values):
                    raise ProjectNotFound
            changes[key] = values
    return changes


def _save_links(db, pid, links):
    for key, values in links.items():
        table, column = LINKS[key]
        previous = {v for v, in bounded_rows(db, f"SELECT {column} FROM {table} WHERE project_id=?", (pid,))}
        removed = previous.difference(values)
        if key == "enabled_module_names" and removed:
            for name in removed:
                if db.execute("""
                    SELECT 1 FROM watchers w JOIN enabled_modules e ON e.id=w.watchable_id
                    WHERE w.watchable_type='EnabledModule' AND e.project_id=? AND e.name=?
                """, (pid, name)).fetchone():
                    raise ValueError("Watched module requires Rails")
        if removed:
            db.executemany(f"DELETE FROM {table} WHERE project_id=? AND {column}=?", [(pid, v) for v in removed])
        db.executemany(f"INSERT INTO {table}(project_id,{column}) VALUES(?,?)",
                       [(pid, v) for v in values if v not in previous])
        if key == "enabled_module_names" and "wiki" in values and "wiki" not in previous:
            db.execute("""
                INSERT INTO wikis(project_id,start_page)
                SELECT ?,'Wiki' WHERE NOT EXISTS (SELECT 1 FROM wikis WHERE project_id=?)
            """, (pid, pid))


def _check_defaults(db, pid, caller, values, old):
    changed = {key: values[key] for key in DEFAULT_IDS if values[key] != old.get(key)}
    version = changed.get("default_version_id")
    assignee = changed.get("default_assigned_to_id")
    query = changed.get("default_issue_query_id")
    if version:
        default_version(db, pid, version, caller)
    if assignee and not db.execute("""
        SELECT 1 FROM members m JOIN member_roles mr ON mr.member_id=m.id
        JOIN roles r ON r.id=mr.role_id JOIN users u ON u.id=m.user_id
        WHERE m.project_id=? AND m.user_id=? AND r.assignable=TRUE AND u.status=1
        AND (u.type='User' OR (u.type='Group' AND EXISTS (
            SELECT 1 FROM settings WHERE name='issue_group_assignment' AND value='1')))
    """, (pid, assignee)).fetchone():
        raise ValueError("Unsupported default assignee")
    if query and not db.execute("""
        SELECT 1 FROM queries WHERE id=? AND type='IssueQuery' AND visibility=2
        AND (project_id IS NULL OR project_id=?)
    """, (query, pid)).fetchone():
        raise ValueError("Unsupported default issue query")


def _save(db, tree, pid, caller, attrs, language, fmt, host, now):
    uid = caller.user["id"]
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    if pid:
        if tree.rows[pid]["status"] != 1 or not permitted(db, caller, pid, "edit_project"):
            raise ProjectUnavailable
        old = dict(db.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone())
    else:
        if not (global_permission(db, caller, "add_project") or global_permission(db, caller, "add_subprojects")):
            raise ProjectUnavailable
        old = {}
    roles, creator_role = _safe_attributes(db, caller, pid, attrs)
    public = old["is_public"] if pid else _defaults(db, attrs)
    name = _string(attrs.get("name", old.get("name")))
    slug = old["identifier"] if pid else _string(attrs.get("identifier"))
    homepage = _string(attrs.get("homepage", old.get("homepage", "")))
    description = _string(attrs.get("description", old.get("description")))
    errors = _validate(db, name, slug, homepage, not pid)
    parent = attrs.get("parent_id", old.get("parent_id"))
    parent = identifier(parent) if parent not in (None, "") else None
    moved = parent != old.get("parent_id")
    if (moved or not pid) and not _parent_allowed(db, caller, tree, pid, parent):
        errors.append(FieldError("parent", "invalid"))
    if pid and old["parent_id"] and "inherit_members" in attrs and not caller.admin:
        if project_row(db, str(pid), caller)["parent_id"] is None:
            attrs.pop("inherit_members")
    inherits = _flag(attrs.get("inherit_members", old.get("inherit_members", 0)))
    if pid and (moved or inherits != old["inherit_members"] or name != old["name"]):
        if any(r["status"] == 10 for r in tree.subtree(pid)):
            raise ProjectUnavailable
    values = dict(name=name, homepage=homepage, description=description, parent_id=parent,
                  is_public=_flag(attrs.get("is_public", public)), inherit_members=inherits)
    for key in DEFAULT_IDS:
        value = attrs.get(key, old.get(key))
        values[key] = identifier(value) if value not in (None, "") else None
    links = _links(db, attrs)
    fields = prepare_fields(db, "Project", pid, pid, attrs, roles, caller.admin, local_day(db, uid, now), errors)
    if errors:
        return validation_errors(db, uid, language, errors, fmt)
    if pid:
        changed = {k: v for k, v in values.items() if old[k] != v}
        if changed:
            columns = ",".join(f"{key}=?" for key in changed)
            db.execute(f"UPDATE projects SET {columns},updated_on=? WHERE id=?", (*changed.values(), stamp, pid))
    else:
        values.update(identifier=slug, created_on=stamp, updated_on=stamp, status=1)
        columns = ",".join(values)
        marks = ",".join("?" for _ in values)
        pid = db.execute(f"INSERT INTO projects({columns}) VALUES({marks})", tuple(values.values())).lastrowid
    if moved or name != old.get("name"):
        tree.place(pid, parent, name)
    if moved or inherits != old.get("inherit_members", 0):
        inherit(db, pid, parent if inherits else None)
    if creator_role and not db.execute("SELECT 1 FROM members WHERE project_id=? AND user_id=?", (pid, uid)).fetchone():
        GrantChanges(db).add(pid, uid, creator_role["id"])
    _check_defaults(db, pid, caller, values, old)
    _save_links(db, pid, links)
    save_fields(db, "Project", pid, fields)
    if moved and old:
        check_versions(db, pid, caller, now.strftime("%Y-%m-%d %H:%M:%S.%f"))
    if old:
        return WriteResponse(204)
    query = ProjectQuery.parse(PROJECT_PATH.fullmatch(f"/projects/{pid}.{fmt}"), b"", False)
    body = render_projects(db, query, caller, [project_row(db, str(pid), caller)], {})
    return WriteResponse(201, body, b"https://" + host + f"/projects/{pid}".encode())


def change_project(path: Path, route: re.Match, method: str, credential: tuple[bytes, bytes],
                   query: bytes, headers: list, body: bytes, language: bytes, *, host: bytes, peer=None, files=None) -> WriteResponse:
    action = route.groupdict().get("action")
    if query or body and (action or method == "DELETE"):
        raise InvalidProjectQuery
    attrs = decode_record("project", headers, body)
    operation = WriteOperation.PROJECT_STATUS if action else OPERATIONS[method]
    with authenticated_snapshot(path, credential, operation=operation) as (db, caller):
        pid = project_row(db, route["key"], caller)["id"] if route["key"] else None
        tree = ProjectTree(db)
        now = datetime.now(UTC)
        stamp = now.strftime("%Y-%m-%d %H:%M:%S")
        if action:
            return _transition(db, tree, pid, action, caller, language, route["format"], stamp)
        if method == "DELETE":
            schedule(db, tree, pid, caller, stamp, peer, FileChanges(path, files))
            return WriteResponse(204)
        return _save(db, tree, pid, caller, attrs, language, route["format"], host, now)
