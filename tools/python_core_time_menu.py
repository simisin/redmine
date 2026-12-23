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
from python_core_content_writes import _content_settings
from python_core_field_files import FieldFiles
from python_core_issue_deletion import selected_ids
from python_core_issue_includes import _rows
from python_core_issues import project_access
from python_core_locale import language_settings
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_storage import FileChanges
from python_core_time_list import time_list
from python_core_time_form import CUSTOM, SCALAR, activity_options, form_attributes, log_projects, time_fields
from python_core_time_new import new_time
from python_core_time_policy import rounded_minutes
from python_core_time_report import time_report
from python_core_time_uploads import Rejected
from python_core_time_writes import (
    editable_time, issue_destination, persist_time, remove_time, time_attributes, time_settings,
)
from python_core_webhooks import DeliveryLimit
from python_core_writes import WriteResponse, check_form_request, identifier, unique_fields, validation_messages
from python_tracker_xml_route import _text
from python_trackers_route import _id

TIME_FORM = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100})|/issues/(?P<issue>[1-9][0-9]{0,18}))?"
    r"/time_entries(?P<suffix>\.html|\.csv|\.atom|/new|/report(?:\.csv|\.html)?)?"
    r"|/time_entries/(?:(?P<id>[1-9][0-9]{0,18})/edit|(?P<action>context_menu|bulk_edit|bulk_update|destroy))"
)


def time_methods(route):
    if route["suffix"] == "/new":
        return ("GET", "HEAD", "POST")
    if not any(route[name] for name in ("id", "action", "suffix")):
        return ("POST",) if route["issue"] else ("GET", "HEAD", "POST")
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


def _describe(db, access, rows, language):
    people = access.resolve_names(db, language_settings(db), language)({row["user_id"] for row in rows})
    projects = {row["project_id"] for row in rows}
    marks = ",".join("?" for _ in projects)
    names = dict(db.execute(f"SELECT id,name FROM projects WHERE id IN ({marks})", tuple(projects)))
    for row in rows:
        rounded_minutes(row["hours"])
        yield dict(row, person=people[row["user_id"]]["name"], project_name=names[row["project_id"]])


def _save(db, access, rows, attrs, language, storage, *, deleting=False, field_files=None):
    settings = time_settings(db)
    hooks = settings.get("webhooks_enabled") == "1"
    now = datetime.now(UTC)
    failed = {}
    destinations = set()
    limit = DeliveryLimit()
    for initial in rows:
        if deleting:
            remove_time(db, initial, hooks, now, storage, limit=limit)
            destinations.add(initial["project_id"])
            continue
        errors = []
        result = time_attributes(db, access, initial, attrs, settings, now, errors, field_files=field_files)
        if field_files:
            field_files.verify((), errors)
        if errors:
            failed[initial["id"]] = validation_messages(db, access.uid, language, errors)
            continue
        if isinstance(result, WriteResponse):
            raise ProjectUnavailable
        persist_time(db, initial, result, hooks, now, limit=limit, field_files=field_files)
        destinations.add(result[0]["project_id"])
    if failed:
        return html.failures(len(rows), failed)
    base = f"/projects/{destinations.pop()}" if len(destinations) == 1 and destinations <= access.show_hours else ""
    return WriteResponse(302, location=(base + "/time_entries").encode())


def time_form(path, route, method, credential, query, headers, body, *, host, language, writable, queries,
              query_writes, files=None, submission=None):
    action = route["action"]
    if not action and not route["id"]:
        if route["suffix"] == "/new" or method == "POST":
            if not writable:
                raise ProjectUnavailable
            return new_time(path, route, method, credential, query, headers, body, host, language, files, submission)
        if route["issue"]:
            raise ProjectNotFound
        if (route["suffix"] or "").startswith("/report"):
            return time_report(path, route, query, language, credential)
        return time_list(path, route, query, language, credential, host=host, writable=writable,
                         queries=queries, query_writes=queries and query_writes)
    submit = method in ("POST", "DELETE")
    if submit and submission is None:
        check_form_request(headers, host)
    if (submit and query) or len(query) > 8192:
        raise InvalidProjectQuery
    ids, params, pairs = _parse(route, body if submit else query)
    if submission and len(ids) != 1:
        raise InvalidProjectQuery
    deleting = action == "destroy"
    saving = submit and action in ("destroy", "bulk_update")
    operation = None
    if saving:
        operation = WriteOperation.DELETE_TIME_ENTRY if deleting else WriteOperation.UPDATE_TIME_ENTRY
        if submission:
            operation = WriteOperation.UPDATE_TIME_ENTRY_UPLOAD
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=operation) as (db, caller)):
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
                return _save(db, access, rows, {}, language, storage, deleting=True)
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
        destinations = log_projects(db, access) if target or not saving and action != "context_menu" else {}
        if target and identifier(target) not in destinations:
            raise ProjectUnavailable
        selected = {int(target)} if target else projects
        available = activity_options(db, selected)
        single = len(ids) == 1
        fields = time_fields(db, access, projects | selected, stored,
                             files=single and files is not None and action != "context_menu", entry_id=ids[0])
        if action == "context_menu":
            return html.menu(ids, revision, True, available, fields, rows[0])
        assign = single and all(access.permits(pid, "log_time_for_other_users") for pid in selected)
        if saving:
            changing = submission and (submission.clear or any(submission.uploads.values()))
            attrs = form_attributes(pairs, single, fields, available, assign, file_changes=changing)
            field_files = FieldFiles(db, storage, caller.uid, _content_settings(db), "TimeEntry") if single else None
            if submission:
                submission.apply(db, caller, fields, attrs, path, files, language)
            response = _save(db, access, rows, attrs, language, storage, field_files=field_files)
            if submission and response.status != 302:
                raise Rejected(response)
            return response
        return html.editor(list(_describe(db, access, rows, language)), ids, revision, destinations,
                           target, available, fields, assign)
