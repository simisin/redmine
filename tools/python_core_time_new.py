# SPDX-License-Identifier: GPL-2.0-or-later
"""Scoped HTML time entry creation with an explicit project selection step."""

from collections import defaultdict
from datetime import UTC, datetime
from html import escape
from urllib.parse import parse_qsl, urlencode

from python_catalog import WriteOperation
from python_core_auth import authenticated_snapshot
from python_core_content_writes import _content_settings
from python_core_field_files import FieldFiles
from python_core_issue_includes import _rows
from python_core_issues import project_access
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, assignees
from python_core_storage import FileChanges
from python_core_time_form import CUSTOM, SCALAR, activity_options, form_attributes, log_projects, time_fields
from python_core_time_html import _hidden, _home, _select, custom_inputs, page, time_editor_form
from python_core_time_policy import assignable, default_activity, local_day
from python_core_time_uploads import Rejected
from python_core_time_writes import initial_time, member_grant, persist_time, time_attributes, time_settings
from python_core_users import principal_visible
from python_core_write_fields import field_default
from python_core_writes import WriteResponse, check_form_request, identifier, validation_messages


def _parse(raw, saving):
    try:
        pairs = parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=600, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    changes = []
    again = False
    project = None
    for key, value in pairs:
        if key == "continue" and saving and not again:
            again = True
        elif SCALAR.fullmatch(key) or CUSTOM.fullmatch(key):
            if key == "time_entry[project_id]" and value:
                project = identifier(value)
            changes.append((key, value))
        else:
            raise InvalidProjectQuery
    return changes, project, again


def _workers(db, access, pid):
    if not member_grant(access, pid, "log_time_for_other_users"):
        return {}
    ids = {access.uid}
    for (uid,) in _rows(db, "SELECT DISTINCT user_id FROM members WHERE project_id=?", (pid,)):
        if assignable(db, pid, uid) and principal_visible(db, uid, access.caller):
            ids.add(uid)
    people = assignees(db, ids)
    return {uid: people[uid]["name"] for uid in sorted(ids, key=lambda uid: people[uid]["name"])}


def _form(base, project, workers, available, fields, values, today, messages):
    parts = _home("Log time")
    parts.append(f'<h2>{escape(project)}</h2>')
    if messages:
        parts.append('<ul role="alert">' + "".join(f"<li>{escape(m)}</li>" for m in messages) + "</ul>")
    parts.append(time_editor_form(base, fields))
    parts.append(_hidden("time_entry[project_id]", values["project_id"]))
    parts.append('<div class="grid">')
    if workers:
        parts.append(_select("time_entry[user_id]", "User", workers, str(values["user_id"]), blank=""))
    for key, label, kind in (("issue_id", "Issue ID", "text"), ("spent_on", "Date", "date"), ("hours", "Hours", "text")):
        value = escape(str(values.get(key) or ""))
        required = " required" if key != "issue_id" else " readonly" if base.startswith("/issues/") else ""
        parts.append(f'<label>{label}<input type="{kind}" name="time_entry[{key}]" value="{value}"{required}></label>')
    parts.append(_select("time_entry[activity_id]", "Activity", available, str(values["activity_id"]), blank=""))
    comment = escape(values.get("comments") or "")
    parts.append(f'<label>Comment<textarea name="time_entry[comments]" rows="3" maxlength="1024">\n{comment}</textarea></label>')
    custom = values.get("custom_field_values", {})
    for fid, (field, _, stored) in fields.items():
        if field["field_format"] == "attachment":
            continue
        value = custom.get(str(fid), field_default(field, today))
        if value:
            stored.extend(value if isinstance(value, list) else [value])
    custom_inputs(parts, fields, True, creating=True)
    parts.append('</div><div class="actions"><button type="submit">Create</button>'
                 '<button type="submit" name="continue" value="1">Create and continue</button>'
                 f'<a href="/projects/{values["project_id"]}/time_entries">Cancel</a></div></form>')
    return page(parts, status=422 if messages else 200)


def new_time(path, route, method, credential, query, headers, body, host, language, files, submission):
    submit = method == "POST"
    saving = submit and route["suffix"] != "/new"
    if submit and submission is None:
        check_form_request(headers, host)
    if submit and query or len(query) > 8192:
        raise InvalidProjectQuery
    pairs, selected, again = _parse(body if submit else query, saving)
    operation = WriteOperation.CREATE_TIME_ENTRY if saving else None
    if submission:
        operation = WriteOperation.CREATE_TIME_ENTRY_UPLOAD
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=operation) as (db, caller)):
        access = project_access(db, caller=caller)
        initial = initial_time(db, route, access)
        if isinstance(initial, WriteResponse):
            return initial
        projects = log_projects(db, access)
        pid = initial["project_id"] or selected
        if not pid and not saving and projects:
            if pairs and pairs != [("time_entry[project_id]", "")]:
                raise InvalidProjectQuery
            return page(_home("Log time") + ['<form action="/time_entries/new" method="get">',
                        _select("time_entry[project_id]", "Project", projects, blank="Choose a project"),
                        '<button type="submit">Continue</button></form>'])
        if pid not in projects or selected and selected != pid:
            raise ProjectUnavailable
        if not initial["project_id"]:
            initial.update(project_id=pid, activity_id=default_activity(db, pid, access.uid))
        now = datetime.now(UTC)
        today = local_day(db, access.uid, now)
        fields = time_fields(db, access, {pid}, defaultdict(list), files=files is not None)
        available = activity_options(db, {pid})
        workers = _workers(db, access, pid)
        attrs = form_attributes(pairs, True, fields, available, bool(workers), creating=True)
        if "user_id" in attrs and identifier(attrs["user_id"]) not in workers:
            raise ProjectUnavailable
        # Never let automatic issue following change a reviewed project.
        attrs["project_id"] = pid
        base = "/time_entries"
        if route["issue"]:
            if "issue_id" in attrs and attrs["issue_id"] != route["issue"]:
                raise InvalidProjectQuery
            base = f'/issues/{initial["issue_id"]}/time_entries'
        elif route["key"]:
            base = f'/projects/{route["key"]}/time_entries'
        errors = []
        if saving:
            settings = time_settings(db)
            field_files = FieldFiles(db, storage, caller.uid, _content_settings(db), "TimeEntry")
            if submission:
                submission.apply(db, caller, fields, attrs, path, files, language)
            result = time_attributes(db, access, initial, attrs, settings, now, errors, field_files=field_files)
            if isinstance(result, WriteResponse):
                if submission:
                    raise Rejected(result)
                return result
            field_files.verify((), errors)
            if not errors:
                persist_time(db, initial, result, settings.get("webhooks_enabled") == "1", now, field_files=field_files)
                destination = f"/projects/{pid}/time_entries"
                if again:
                    keep = ("project_id", "issue_id", "spent_on", "activity_id")
                    params = {f"time_entry[{k}]": result[0][k] for k in keep if result[0][k] is not None}
                    destination = base + "/new?" + urlencode(params)
                return WriteResponse(302, location=destination.encode())
        values = {**initial, "spent_on": today.isoformat(), **attrs}
        messages = validation_messages(db, access.uid, language, errors) if errors else []
        if submission and any(submission.uploads.values()):
            messages.append("Select your files again before saving.")
        response = _form(base, projects[pid], workers, available, fields, values, today, messages)
        if submission:
            raise Rejected(response)
        return response
