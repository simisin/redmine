# SPDX-License-Identifier: GPL-2.0-or-later
"""Owner-scoped time imports using Redmine's import records and five-row batches."""

import base64
import json
import secrets
from datetime import UTC, datetime
from html import escape
from urllib.parse import parse_qsl

from python_catalog import WriteOperation
from python_core_auth import authenticated_snapshot
from python_core_import_csv import InvalidCSV, configure, guess, parse, preview, settings_form, upload
from python_core_issues import project_access
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, global_permission
from python_core_time_form import log_projects
from python_core_time_html import _hidden, _home, _select, page
from python_core_time_mapping import BATCH, Choices, mapping_form, run_batch, validate_mapping
from python_core_writes import WriteResponse, check_form_request, identifier, unique_fields


def _pairs(raw):
    try:
        return unique_fields(parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                                       max_num_fields=300, errors="strict"))
    except ValueError as exc:
        raise InvalidProjectQuery from exc


def _redirect(token, stage=""):
    return WriteResponse(302, location=(f"/imports/{token}" + ("/" + stage if stage else "")).encode())


def _new(projects, pid):
    return page(_home("Import time entries") + [
        '<form action="/imports" method="post" enctype="multipart/form-data">',
        _hidden("type", "TimeEntryImport"),
        _select("project_id", "Project", projects, str(pid), blank="Select a project"),
        '<label>CSV file (up to 36 KiB)<input name="file" type="file" accept=".csv,text/csv" required></label>',
        '<p>Uploading replaces your unfinished import. Previously saved time entries will remain.</p>',
        '<button>Upload</button></form>'])


def _encode(settings):
    text = json.dumps(settings, separators=(",", ":"))
    if len(text) > 60 * 1024:
        raise InvalidProjectQuery
    return text


def _create(db, uid, pid, data, now):
    token = secrets.token_hex(20)
    settings = dict(python_time_import=1, data=base64.b64encode(data).decode(), processed=0,
                    stage="settings", revision=secrets.token_hex(16), mapping={"project_id": str(pid)}, **guess(data))
    # Rails creates 32-character filenames. Only retire uploads created by this wizard.
    db.execute("""
        UPDATE imports SET settings=?,finished=1,updated_at=?
        WHERE user_id=? AND type='TimeEntryImport' AND finished=0 AND length(filename)=40
          AND instr(settings, '{"python_time_import":1,')=1 AND filename NOT GLOB '*[^0-9a-f]*'
    """, ('{"python_time_import":1,"cancelled":true}', now, uid))
    db.execute("""
        INSERT INTO imports(user_id,type,filename,settings,created_at,updated_at,finished)
        VALUES(?,'TimeEntryImport',?,?,?,?,0)
    """, (uid, token, _encode(settings), now, now))
    return _redirect(token, "settings")


def _results(db, record, settings):
    parts = _home("Import results")
    if settings.get("cancelled"):
        parts.append("<p>Import cancelled. Previously saved time entries remain.</p>")
    items = db.execute("SELECT position,obj_id,message FROM import_items WHERE import_id=? ORDER BY position LIMIT 2049",
                       (record["id"],)).fetchall()
    count = sum(row["obj_id"] is not None for row in items)
    parts.append(f"<p>{count} saved, {len(items) - count} failed.</p><ol>")
    for position, tid, message in items:
        text = f"Time entry #{tid}" if tid else escape(message or "Invalid row")
        parts.append(f"<li>Row {position} · {text}</li>")
    return page(parts + ['</ol><a href="/time_entries/imports/new">Import another file</a>'])


def _form(db, access, language, token, settings, projects, rows=None, error=None, selections=None):
    stage = settings["stage"]
    pid = identifier(settings["mapping"]["project_id"])
    parts = _home({"settings": "CSV settings", "mapping": "Map columns", "run": "Import time entries"}[stage])
    if error:
        parts.append(f'<p role="alert">{escape(error)}</p>')
    parts.append(f'<form method="post" action="/imports/{token}/{stage}">')
    parts.append(_hidden("revision", settings["revision"]))
    if stage == "settings":
        parts.append(_select("project_id", "Project", projects, str(pid), blank="Select a project"))
        parts.extend(settings_form(settings))
        submit = "Preview"
    else:
        size = len(rows) - 1
        parts.append(f'<h2>{escape(projects[pid])}</h2><p>{size} {"row" if size == 1 else "rows"}</p>')
        parts.append(preview(rows))
        if stage == "mapping":
            choices = Choices.load(db, access, pid)
            parts.append('<div class="grid">')
            parts.extend(mapping_form(db, access, language, rows[0], choices, selections or settings["mapping"]))
            parts.append("</div>")
            submit = "Review"
        else:
            done = settings["processed"]
            parts.append(f'<p>{done} of {len(rows) - 1} processed. Issues use their own project.</p>')
            parts.append("<ul>")
            for key, value in settings["mapping"].items():
                if key == "project_id":
                    continue
                title = value.replace("value:", "#") if value.startswith("value:") else rows[0][int(value)]
                parts.append(f"<li>{escape(key)} → {escape(title)}</li>")
            parts.append("</ul>")
            count = min(BATCH, len(rows) - 1 - done)
            submit = f"Import {count} row" + ("s" if count != 1 else "")
    parts.append(f'<div class="actions"><button name="next" value="1">{submit}</button>')
    if stage != "settings" and not settings["processed"]:
        parts.append('<button name="previous" value="1">Back</button>')
    parts.append('<button name="cancel" value="1">Cancel import</button></div></form>')
    return page(parts, status=422 if error else 200)


def _update(db, access, record, settings, params, projects, now, language):
    token = record["filename"]
    stage = settings["stage"]
    if params.pop("revision", None) != settings["revision"]:
        return WriteResponse(409)
    total = record["total_items"]
    pid = identifier(settings["mapping"]["project_id"])
    finished = False
    if params.pop("cancel", None) == "1":
        settings["cancelled"] = finished = True
    elif params.pop("previous", None) == "1":
        if stage == "settings" or settings["processed"]:
            raise InvalidProjectQuery
        settings["stage"] = "settings" if stage == "mapping" else "mapping"
    else:
        if params.pop("next", None) != "1":
            raise InvalidProjectQuery
        if stage == "settings":
            pid = identifier(params.pop("project_id", str(pid)))
            if pid not in projects:
                raise ProjectUnavailable
            settings["mapping"] = {"project_id": str(pid)}
            settings.update(configure(params))
        try:
            rows = parse(settings)
        except InvalidCSV as exc:
            return _form(db, access, language, token, settings, projects, error=str(exc))
        total = len(rows) - 1
        if stage == "settings":
            settings["stage"] = "mapping"
        elif stage == "mapping":
            choices = Choices.load(db, access, pid)
            selections = {key: params.get(f"import_settings[mapping][{key}]", "") for key in choices.constants()}
            try:
                settings["mapping"] = validate_mapping(params, choices, rows[0], pid)
            except InvalidProjectQuery:
                return _form(db, access, language, token, settings, projects, rows,
                             "Select a column or fixed value for each required field.", selections)
            settings["stage"] = "run"
        elif stage == "run" and not params:
            count, unique, first, last = db.execute("""
                SELECT count(*),count(DISTINCT position),min(position),max(position)
                FROM import_items WHERE import_id=?
            """, (record["id"],)).fetchone()
            if (record["total_items"] != total or count != unique or count != settings["processed"]
                    or count and (first != 1 or last != count)):
                return WriteResponse(409)
            finished = run_batch(db, access, language, record, settings, rows, projects, now)
        else:
            raise InvalidProjectQuery
    if finished:
        for key in ("data", "stage", "revision"):
            del settings[key]
    else:
        settings["revision"] = secrets.token_hex(16)
    db.execute("UPDATE imports SET settings=?,total_items=?,finished=?,updated_at=? WHERE id=?",
               (_encode(settings), total, finished, now.replace(tzinfo=None).isoformat(" "), record["id"]))
    return _redirect(token, settings.get("stage"))


def time_import(path, route, method, credential, query, headers, body, host, language):
    submit = method == "POST"
    creating = route["upload"] == "/imports"
    stage = route["stage"]
    if query and (submit or not route["upload"]) or len(query) > 128:
        raise InvalidProjectQuery
    operation = None
    if submit:
        operation = WriteOperation.RUN_TIME_IMPORT if stage == "run" else WriteOperation.STAGE_TIME_IMPORT
        if creating:
            check_form_request(headers, host, content_type=b"multipart/form-data")
        else:
            check_form_request(headers, host)
    with authenticated_snapshot(path, credential, operation=operation) as (db, caller):
        if not all(global_permission(db, caller, permission) for permission in ("import_time_entries", "log_time")):
            raise ProjectUnavailable
        access = project_access(db, caller=caller)
        projects = log_projects(db, access)
        if not projects:
            raise ProjectUnavailable
        now = datetime.now(UTC)
        if route["upload"]:
            if creating:
                data, target = upload(headers, body)
            else:
                params = _pairs(query)
                target = params.pop("project_id", None)
                if params:
                    raise InvalidProjectQuery
            pid = identifier(target) if target else next(iter(projects))
            if pid not in projects:
                raise ProjectUnavailable
            if creating:
                return _create(db, access.uid, pid, data, now.replace(tzinfo=None).isoformat(" "))
            return _new(projects, pid)
        token = route["token"]
        records = db.execute("""
            SELECT id,filename,settings,total_items,finished FROM imports
            WHERE user_id=? AND filename=? AND type='TimeEntryImport' LIMIT 2
        """, (access.uid, token)).fetchall()
        if (len(records) != 1 or not records[0]["settings"]
                or not records[0]["settings"].startswith('{"python_time_import":1,')):
            raise ProjectNotFound
        record = records[0]
        settings = json.loads(record["settings"])
        if settings.get("python_time_import") != 1:
            raise ProjectNotFound
        if record["finished"]:
            return _redirect(token) if stage else _results(db, record, settings)
        if identifier(settings["mapping"]["project_id"]) not in projects:
            raise ProjectUnavailable
        if stage != settings["stage"]:
            return WriteResponse(409) if submit else _redirect(token, settings["stage"])
        if submit:
            return _update(db, access, record, settings, _pairs(body), projects, now, language)
        rows = None if stage == "settings" else parse(settings)
        return _form(db, access, language, token, settings, projects, rows)
