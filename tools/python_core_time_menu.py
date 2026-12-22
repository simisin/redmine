# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated HTML time entry actions on the standalone SQLite backend."""

import re
from collections import defaultdict
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import parse_qsl

import python_core_time_html as html
from python_catalog import MAX_VALUES, WriteOperation
from python_core_auth import authenticated_snapshot
from python_core_custom_fields import FORMATS
from python_core_issue_deletion import selected_ids
from python_core_issue_fields import field_choices
from python_core_issue_includes import _rows
from python_core_issues import project_access
from python_core_locale import language_settings
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_time_entries import read_time_entries
from python_core_time_policy import activities, rounded_minutes
from python_core_time_writes import (
    editable_time, issue_destination, persist_time, remove_time, time_attributes, time_settings,
)
from python_core_webhooks import DeliveryLimit
from python_core_writes import WriteResponse, check_form_request, identifier, unique_fields, validation_messages
from python_tracker_xml_route import _text
from python_trackers_route import _id

TIME_FORM = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100}))?/time_entries(?:\.html)?"
    r"|/time_entries/(?:(?P<id>[1-9][0-9]{0,18})/edit|(?P<action>context_menu|bulk_edit|bulk_update|destroy))"
)
CUSTOM = re.compile(r"time_entry\[custom_field_values\]\[([1-9][0-9]{0,18})\](\[\])?")
SCALAR = re.compile(r"time_entry\[(project_id|issue_id|spent_on|hours|activity_id|comments|user_id)\]")


def time_methods(route):
    if route["action"] == "bulk_update":
        return ("POST",)
    if route["action"] == "destroy":
        return ("GET", "HEAD", "POST", "DELETE")
    if route["action"]:
        return ("GET", "HEAD", "POST")
    return ("GET", "HEAD")


def _parse(route, raw):
    try:
        pairs = parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=600, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    if route["id"]:
        if pairs:
            raise InvalidProjectQuery
        return [identifier(route["id"])], {}, []
    ids, options, changes = [], [], []
    for key, value in pairs:
        if key == "ids[]":
            ids.append(value)
        elif route["action"] == "bulk_update" and (key == "clear[]" or SCALAR.fullmatch(key) or CUSTOM.fullmatch(key)):
            changes.append((key, value))
        else:
            options.append((key, value))
    if not ids:
        raise ProjectNotFound
    return selected_ids({"ids": ids}), unique_fields(options), changes


def _load(db, access, ids, purpose):
    scope, args = access.time_scope()
    marks = ",".join("?" for _ in ids)
    rows = db.execute(f"""
        SELECT t.* FROM time_entries t WHERE t.id IN ({marks}) AND {scope} ORDER BY t.id
    """, (*ids, *args)).fetchall()
    if len(rows) != len(ids):
        raise ProjectNotFound
    # A revision detects stale forms. It never replaces authorization under the write lock.
    digest = sha256(repr((purpose, access.uid, ids)).encode())
    for row in rows:
        if row["issue_id"] is not None:
            _id(row["issue_id"])
        digest.update(repr(tuple(row)).encode())
    stored = defaultdict(list)
    for value in _rows(db, f"""
        SELECT id,customized_id,custom_field_id,value FROM custom_values
        WHERE customized_type='TimeEntry' AND customized_id IN ({marks}) ORDER BY id
    """, tuple(ids), MAX_VALUES):
        digest.update(repr(tuple(value)).encode())
        if len(ids) == 1 and value["value"]:
            stored[value["custom_field_id"]].append(_text(value["value"]))
    return [dict(row) for row in rows], stored, digest.hexdigest()


def _activities(db, projects):
    common = None
    for pid in projects:
        available = activities(db, pid)
        common = available.keys() if common is None else common & available.keys()
        if not common:
            return {}
    marks = ",".join("?" for _ in common)
    return {_id(tid): _text(name, required=True) for tid, name in db.execute(
        f"SELECT id,name FROM enumerations WHERE id IN ({marks}) ORDER BY position,id", tuple(common))}


def _fields(db, access, projects, stored):
    grants = defaultdict(set)
    for fid, role in _rows(db, """
        SELECT cr.custom_field_id, cr.role_id FROM custom_fields_roles cr JOIN custom_fields f ON f.id=cr.custom_field_id
        WHERE f.type='TimeEntryCustomField'
    """, (), MAX_VALUES):
        grants[fid].add(role)
    roles = [{r["id"] for r in access.roles[pid]} for pid in projects]
    fields = {}
    count = 0
    for field in _rows(db, """
        SELECT id,name,field_format,visible,multiple,regexp,is_required,format_store,possible_values
        FROM custom_fields WHERE type='TimeEntryCustomField' ORDER BY position,id
    """, ()):
        fid = _id(field["id"])
        kind = field["field_format"]
        if kind not in FORMATS or kind == "attachment" or field["regexp"]:
            continue
        if not (access.admin or field["visible"] or all(role & grants[fid] for role in roles)):
            continue
        choices = None
        for pid in projects:
            options = field_choices(db, access, pid, field)
            if options is None:
                break
            if choices is None:
                choices = {k: v for k, v in options.items() if k and k != "__none__"}
            else:
                choices = {k: v for k, v in choices.items() if k in options}
            if kind not in ("user", "version") or not choices:
                break
        if choices is None and field["multiple"]:
            continue
        count += len(choices or {})
        if count > MAX_VALUES:
            raise ValueError("Too many time field choices")
        fields[fid] = (field, choices, stored[fid])
    return fields


def _attributes(pairs, single, fields, available, assign):
    attrs, custom, clear = {}, {}, set()
    for key, value in pairs:
        if key == "clear[]":
            if value in clear or single:
                raise InvalidProjectQuery
            clear.add(value)
        elif match := SCALAR.fullmatch(key):
            name = match[1]
            if name in attrs or name == "user_id" and not assign:
                raise InvalidProjectQuery
            attrs[name] = value
        else:
            match = CUSTOM.fullmatch(key)
            fid = identifier(match[1])
            if fid not in fields:
                raise ProjectUnavailable
            field, choices, _ = fields[fid]
            if bool(match[2]) != bool(field["multiple"]) or fid in custom and not match[2]:
                raise InvalidProjectQuery
            if choices is not None and value not in ("", "__none__") and value not in choices:
                raise ProjectUnavailable
            if match[2]:
                custom.setdefault(fid, []).append(value)
            else:
                custom[fid] = value
    cleared = set()
    for key in clear:
        if key in ("comments", "issue_id") and attrs.get(key) == "":
            cleared.add(key)
        elif key.isdigit() and custom.get(identifier(key)) == "":
            cleared.add(int(key))
        else:
            raise InvalidProjectQuery
    for key, value in list(attrs.items()):
        if key in cleared:
            attrs[key] = ""
        elif not value.strip() and (not single or key in ("activity_id", "project_id")):
            del attrs[key]
        elif key == "issue_id" and value == "none":
            attrs[key] = ""
    if "activity_id" in attrs and identifier(attrs["activity_id"]) not in available:
        raise ProjectUnavailable
    for fid, value in list(custom.items()):
        if isinstance(value, list):
            if len(set(value)) != len(value) or "" in value or "__none__" in value and len(value) > 1:
                raise InvalidProjectQuery
            if value == ["__none__"]:
                custom[fid] = []
        elif fid in cleared:
            custom[fid] = ""
        elif not value and (not single or fields[fid][1] is not None):
            del custom[fid]
        elif value == "__none__" and fields[fid][1] is not None:
            custom[fid] = ""
    if custom:
        attrs["custom_field_values"] = {str(fid): value for fid, value in custom.items()}
    if not attrs:
        raise InvalidProjectQuery
    return attrs


def _describe(db, access, rows, language):
    people = access.resolve_names(db, language_settings(db), language)({row["user_id"] for row in rows})
    projects = {row["project_id"] for row in rows}
    marks = ",".join("?" for _ in projects)
    names = dict(db.execute(f"SELECT id,name FROM projects WHERE id IN ({marks})", tuple(projects)))
    for row in rows:
        rounded_minutes(row["hours"])
        yield dict(row, person=people[row["user_id"]]["name"], project_name=names[row["project_id"]])


def _projects(db, access):
    return {_id(pid): _text(name, required=True) for pid, name in _rows(db, """
        SELECT p.id,p.name FROM projects p WHERE p.status=1 AND EXISTS
            (SELECT 1 FROM enabled_modules m WHERE m.project_id=p.id AND m.name='time_tracking')
        ORDER BY p.lft,p.id
    """, (), MAX_VALUES) if pid in access.roles and access.permits(pid, "log_time")}


def _save(db, access, rows, attrs, language, *, deleting=False):
    settings = time_settings(db)
    hooks = settings.get("webhooks_enabled") == "1"
    now = datetime.now(UTC)
    failed = {}
    destinations = set()
    limit = DeliveryLimit()
    for initial in rows:
        if deleting:
            remove_time(db, initial, hooks, now, limit=limit)
            destinations.add(initial["project_id"])
            continue
        errors = []
        result = time_attributes(db, access, initial, attrs, settings, now, errors)
        if errors:
            failed[initial["id"]] = validation_messages(db, access.uid, language, errors)
            continue
        if isinstance(result, WriteResponse):
            raise ProjectUnavailable
        persist_time(db, initial, result, hooks, now, limit=limit)
        destinations.add(result[0]["project_id"])
    if failed:
        return html.failures(len(rows), failed)
    base = f"/projects/{destinations.pop()}" if len(destinations) == 1 and destinations <= access.show_hours else ""
    return WriteResponse(302, location=(base + "/time_entries").encode())


def time_form(path, route, method, credential, query, headers, body, *, host, language, writable):
    action = route["action"]
    if not action and not route["id"]:
        return read_time_entries(path, route, query, False, language, credential, render_list=html.listing)
    submit = method in ("POST", "DELETE")
    if submit:
        check_form_request(headers, host)
    if (submit and query) or len(query) > 8192:
        raise InvalidProjectQuery
    ids, params, pairs = _parse(route, body if submit else query)
    deleting = action == "destroy"
    saving = submit and action in ("destroy", "bulk_update")
    operation = None
    if saving:
        operation = WriteOperation.DELETE_TIME_ENTRY if deleting else WriteOperation.UPDATE_TIME_ENTRY
    with authenticated_snapshot(path, credential, operation=operation) as (db, caller):
        access = project_access(db, caller=caller)
        rows, stored, revision = _load(db, access, ids, "delete" if deleting else "edit")
        editable = writable and all(editable_time(db, access, row) for row in rows)
        if action == "context_menu":
            params.pop("back_url", None)
            if params:
                raise InvalidProjectQuery
            if not editable:
                return html.menu(ids, revision, False, {}, {}, rows[0])
        elif not editable:
            raise ProjectUnavailable
        if saving or submit and action == "bulk_edit":
            if params.pop("revision", None) != revision:
                return WriteResponse(409)
        if deleting:
            if (saving and params.pop("confirm", None) != "1") or params:
                raise InvalidProjectQuery
            if saving:
                return _save(db, access, rows, {}, language, deleting=True)
            return html.review(list(_describe(db, access, rows, language)), ids, revision)

        projects = {row["project_id"] for row in rows}
        target = params.pop("time_entry[project_id]", "") if submit and action == "bulk_edit" else ""
        if params:
            raise InvalidProjectQuery
        if saving:
            target = next((v for k, v in pairs if k == "time_entry[project_id]"), "")
            issue = next((v for k, v in pairs if k == "time_entry[issue_id]"), "")
            if not target and issue.strip() and issue != "none":
                iid = identifier(issue)
                if any(row["issue_id"] != iid for row in rows):
                    target = issue_destination(db, access, iid)
        destinations = _projects(db, access) if target or not saving and action != "context_menu" else {}
        if target and identifier(target) not in destinations:
            raise ProjectUnavailable
        selected = {int(target)} if target else projects
        available = _activities(db, selected)
        fields = _fields(db, access, projects | selected, stored)
        if action == "context_menu":
            return html.menu(ids, revision, True, available, fields, rows[0])
        assign = len(ids) == 1 and all(access.permits(pid, "log_time_for_other_users") for pid in selected)
        if saving:
            attrs = _attributes(pairs, len(ids) == 1, fields, available, assign)
            return _save(db, access, rows, attrs, language)
        return html.editor(list(_describe(db, access, rows, language)), ids, revision, destinations,
                           target, available, fields, assign)
