# SPDX-License-Identifier: GPL-2.0-or-later
"""Owner-scoped CSV imports using Redmine's import records and five-row batches."""

import base64
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from urllib.parse import parse_qsl

from python_catalog import WriteOperation
from python_core_import_csv import InvalidCSV, configure, guess, parse, preview, settings_form, upload
from python_core_import_mapping import BATCH, mapping_form, validate_mapping
from python_core_issue_bulk_form import token_input
from python_core_issue_form import destination_choices
from python_core_issue_import import IssueChoices, import_issues
from python_core_issue_rows import IssueRows
from python_core_issues import editor_snapshot, project_access
from python_core_server import Writer
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, global_permission
from python_core_time_form import log_projects
from python_core_time_html import _hidden, _home, _select, page
from python_core_time_mapping import Choices, run_batch
from python_core_user_editor import admin_confirmation, verify_admin
from python_core_user_import import UserChoices, import_users, seal, unseal
from python_core_writes import WriteResponse, check_form_request, form_action, identifier, unique_fields


IMPORT_PATH = re.compile(
    r"(?P<upload>/(?:issues|time_entries|users)/imports/new|/imports)"
    r"|/imports/(?P<token>[0-9a-f]{40}(?:[0-9a-f]{8}){0,2})(?:/(?P<stage>settings|mapping|run))?"
)


KINDS = {40: "TimeEntryImport", 48: "IssueImport", 56: "UserImport"}
MARKERS = {"UserImport": "python_user_import", "IssueImport": "python_issue_import", "TimeEntryImport": "python_time_import"}
NEW = {"/time_entries/imports/new": "TimeEntryImport", "/issues/imports/new": "IssueImport",
       "/users/imports/new": "UserImport"}
OPERATIONS = {"IssueImport": WriteOperation.RUN_ISSUE_IMPORT, "TimeEntryImport": WriteOperation.RUN_TIME_IMPORT,
              "UserImport": WriteOperation.RUN_USER_IMPORT}


def import_methods(route):
    if route["upload"] == "/imports":
        return ("POST",)
    return ("GET", "HEAD", "POST") if route["stage"] else ("GET", "HEAD")


@dataclass(frozen=True)
class Wizard:
    kind: str
    modes: dict
    trackers: dict
    cipher: object
    session: object = None

    def revision(self):
        return secrets.token_hex(32 if self.session else 16)

    @property
    def issues(self):
        return self.kind == "IssueImport"

    @property
    def users(self):
        return self.kind == "UserImport"

    def rows(self, settings, uid, token):
        if self.users:
            data = base64.b64decode(settings["data"], validate=True)
            return parse(settings, raw=unseal(self.cipher, uid, token, data))
        return parse(settings)

    @property
    def marker(self):
        return MARKERS[self.kind]

    @property
    def title(self):
        if self.users:
            return "Import users"
        return "Import issues" if self.issues else "Import time entries"

    @property
    def base(self):
        if self.users:
            return "/users"
        return "/issues" if self.issues else "/time_entries"

    def home(self, title):
        parts = _home(title)
        if self.users:
            url = "/users" if self.session else "/users.json"
            parts[2] = f'<a href="{url}">Users</a>'
        elif self.issues:
            parts[2] = '<a href="/issues">Issues</a>'
        return parts

    def choices(self, db, access, pid):
        if self.users:
            return UserChoices.load(db, access)
        if self.issues:
            return IssueChoices.load(db, access, pid, self.modes, self.trackers[pid])
        return Choices.load(db, access, pid)


def _pairs(raw):
    try:
        return unique_fields(parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                                       max_num_fields=300, errors="strict"))
    except ValueError as exc:
        raise InvalidProjectQuery from exc


def _redirect(token, stage=""):
    return WriteResponse(302, location=(f"/imports/{token}" + ("/" + stage if stage else "")).encode())


def _new(wizard, projects, pid):
    return page(wizard.home(wizard.title) + [
        '<form action="/imports" method="post" enctype="multipart/form-data">',
        token_input(wizard.session, "/imports:" + wizard.kind),
        _hidden("type", wizard.kind),
        ('<p>Include a header row. For privacy, only column numbers will be displayed.</p>' if wizard.users
         else _select("project_id", "Project", projects, str(pid), blank="Select a project")),
        '<label>CSV file (up to 36 KiB)<input name="file" type="file" accept=".csv,text/csv" required></label>',
        '<p>Uploading replaces your unfinished import of this type. Saved records remain.</p>',
        '<button>Upload</button></form>'])


def _encode(settings):
    text = json.dumps(settings, separators=(",", ":"))
    if len(text) > 60 * 1024:
        raise InvalidProjectQuery
    return text


def cancel_staged(db, uid, now, *, kind=None):
    """Retire only standalone uploads. Rails stores files under 32-character names."""
    # Match the standalone marker and lowercase token exactly on every collation.
    engine = db.engine if isinstance(db, Writer) else "sqlite"
    model_column = "CAST(type AS BINARY)" if engine == "mysql" else "type"
    match = {
        "sqlite": "instr(settings, ?)=1 AND filename NOT GLOB '*[^0-9a-f]*'",
        "postgresql": "strpos(settings, ?)=1 AND filename !~ '[^0-9a-f]'",
        "mysql": "instr(CAST(settings AS BINARY), ?)=1 AND NOT REGEXP_LIKE(filename, '[^0-9a-f]', 'c')",
    }[engine]
    for length, model in KINDS.items():
        if kind is not None and kind != model:
            continue
        marker = MARKERS[model]
        db.execute(f"""
            UPDATE imports SET settings=?,finished=TRUE,updated_at=?
            WHERE user_id=? AND {model_column}=? AND finished=FALSE AND length(filename)=? AND {match}
        """, (_encode({marker: 1, "cancelled": True}), now, uid, model, length, _prefix(marker)))


def _create(wizard, db, uid, pid, data, now):
    length = next(size for size, kind in KINDS.items() if kind == wizard.kind)
    token = secrets.token_hex(length // 2)
    options = guess(data)
    if wizard.users:
        data = seal(wizard.cipher, uid, token, data)
    settings = dict({wizard.marker: 1}, data=base64.b64encode(data).decode(), processed=0,
                    stage="settings", revision=wizard.revision(), mapping={} if wizard.users else {"project_id": str(pid)},
                    **options)
    if wizard.session:
        settings["browser"] = True
    cancel_staged(db, uid, now, kind=wizard.kind)
    db.execute("""
        INSERT INTO imports(user_id,type,filename,settings,created_at,updated_at,finished)
        VALUES(?,?,?,?,?,?,FALSE)
    """, (uid, wizard.kind, token, _encode(settings), now, now))
    return _redirect(token, "settings")


def _prefix(marker):
    return '{"' + marker + '":1,'


def _results(wizard, db, record, settings):
    parts = wizard.home("Import results")
    if settings.get("cancelled"):
        parts.append("<p>Import cancelled. Previously saved records remain.</p>")
    items = db.execute("SELECT position,obj_id,message FROM import_items WHERE import_id=? ORDER BY position LIMIT 2049",
                       (record["id"],)).fetchall()
    count = sum(row["obj_id"] is not None for row in items)
    parts.append(f"<p>{count} saved, {len(items) - count} failed.</p><ol>")
    for position, tid, message in items:
        text = escape(message or "Invalid row")
        if tid:
            if wizard.users:
                text = f"User #{tid}"
            else:
                text = f'<a href="/issues/{tid}">Issue #{tid}</a>' if wizard.issues else f"Time entry #{tid}"
        parts.append(f"<li>Row {position} · {text}</li>")
    return page(parts + [f'</ol><a href="{wizard.base}/imports/new">Import another file</a>'])


def _form(wizard, db, access, language, token, settings, projects, rows=None, error=None, selections=None):
    stage = settings["stage"]
    pid = None if wizard.users else identifier(settings["mapping"]["project_id"])
    parts = wizard.home({"settings": "CSV settings", "mapping": "Map columns", "run": wizard.title}[stage])
    if error:
        parts.append(f'<p role="alert">{escape(error)}</p>')
    action = f"/imports/{token}/{stage}"
    parts.append(f'<form method="post" action="{action}">')
    confirm = wizard.session and wizard.users and stage == "run"
    if wizard.session and not confirm:
        parts.append(token_input(wizard.session, form_action(action, "post", settings["revision"])))
    parts.append(_hidden("revision", settings["revision"]))
    if stage == "settings":
        if not wizard.users:
            parts.append(_select("project_id", "Project", projects, str(pid), blank="Select a project"))
        parts.extend(settings_form(settings))
        if wizard.issues or wizard.users:
            notice = "Send sign-in instructions without passwords" if wizard.users else "Send new issue notifications"
            checked = " checked" if settings.get("notifications") == "1" else ""
            parts.append(f'<label><input name="import_settings[notifications]" type="checkbox" value="1"{checked}> '
                         f'{notice}</label>')
        submit = "Preview"
    else:
        size = len(rows) - 1
        if wizard.users:
            count = "1 data row" if size == 1 else f"{size} data rows"
            parts.append(f'<p>{count}. Verify column numbers against the original file.</p>')
        else:
            parts.append(f'<h2>{escape(projects[pid])}</h2><p>{size} {"row" if size == 1 else "rows"}</p>')
            parts.append(preview(rows))
        if stage == "mapping":
            choices = wizard.choices(db, access, pid)
            parts.append('<div class="grid">')
            parts.extend(mapping_form(db, access, language, rows[0], choices, selections or settings["mapping"],
                                      private=wizard.users))
            parts.append("</div>")
            submit = "Review"
        else:
            done = settings["processed"]
            note = "Parents are created first." if wizard.issues else "Issues use their own project."
            if wizard.users:
                note = "Active administrator grants always trigger security notices."
            parts.append(f'<p>{done} of {len(rows) - 1} processed. {note}</p>')
            parts.append("<ul>")
            for key, value in settings["mapping"].items():
                if key == "project_id":
                    continue
                if key in ("create_categories", "create_versions", "allow_admin"):
                    title = "Yes"
                elif wizard.users:
                    title = f"Column {int(value) + 1}"
                else:
                    title = value.replace("value:", "#") if value.startswith("value:") else rows[0][int(value)]
                parts.append(f"<li>{escape(key)} → {escape(title)}</li>")
            parts.append("</ul>")
            count = min(BATCH, len(rows) - 1 - done)
            submit = f"Import {count} row" + ("s" if count != 1 else "")
    if confirm:
        parts.append(admin_confirmation(wizard.session, action, settings["revision"]))
    parts.append(f'<div class="actions"><button name="next" value="1">{submit}</button>')
    if stage != "settings" and not settings["processed"]:
        parts.append('<button name="previous" value="1" formnovalidate>Back</button>')
    parts.append('<button name="cancel" value="1" formnovalidate>Cancel import</button></div></form>')
    return page(parts, status=422 if error else 200)


def _update(wizard, db, access, record, settings, params, projects, now, language):
    token = record["filename"]
    stage = settings["stage"]
    if params.pop("revision", None) != settings["revision"]:
        return WriteResponse(409)
    total = record["total_items"]
    pid = None if wizard.users else identifier(settings["mapping"]["project_id"])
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
            if wizard.users:
                settings["mapping"] = {}
            else:
                pid = identifier(params.pop("project_id", str(pid)))
                if pid not in projects:
                    raise ProjectUnavailable
                settings["mapping"] = {"project_id": str(pid)}
            if wizard.issues or wizard.users:
                notify = params.pop("import_settings[notifications]", "0")
                if notify not in ("0", "1"):
                    raise InvalidProjectQuery
                settings["notifications"] = notify
            settings.update(configure(params))
        try:
            rows = wizard.rows(settings, access.uid, token)
        except InvalidCSV as exc:
            return _form(wizard, db, access, language, token, settings, projects, error=str(exc))
        total = len(rows) - 1
        if stage == "settings":
            settings["stage"] = "mapping"
        elif stage == "mapping":
            choices = wizard.choices(db, access, pid)
            selections = {key: params.get(f"import_settings[mapping][{key}]", "") for key in choices.constants()}
            try:
                mapping = validate_mapping(params, choices, rows[0], pid)
                if wizard.issues:
                    IssueRows(rows, mapping)
                elif wizard.users:
                    choices.validate(mapping, rows[0], db, access, language)
                settings["mapping"] = mapping
            except InvalidCSV as exc:
                return _form(wizard, db, access, language, token, settings, projects, rows, str(exc), selections)
            except InvalidProjectQuery:
                return _form(wizard, db, access, language, token, settings, projects, rows,
                             "Select a column or fixed value for each required field.", selections)
            settings["stage"] = "run"
        elif stage == "run" and not params:
            previous = db.execute("""
                SELECT position,obj_id FROM import_items WHERE import_id=? ORDER BY id LIMIT 2049
            """, (record["id"],)).fetchall()
            data = IssueRows(rows, settings["mapping"]) if wizard.issues else None
            order = data.order if data else list(range(1, total + 1))
            if (record["total_items"] != total or len(previous) != settings["processed"]
                    or [item["position"] for item in previous] != order[:len(previous)]):
                return WriteResponse(409)
            if wizard.issues:
                choices = wizard.choices(db, access, pid)
                finished = import_issues(db, access, record, settings, data, dict(previous), now, language, choices)
            elif wizard.users:
                finished = import_users(db, access, record, settings, rows, now, language)
            else:
                finished = run_batch(db, access, language, record, settings, rows, projects, now)
        else:
            raise InvalidProjectQuery
    if finished:
        for key in ("data", "stage", "revision"):
            del settings[key]
    else:
        settings["revision"] = wizard.revision()
    db.execute("UPDATE imports SET settings=?,total_items=?,finished=?,updated_at=? WHERE id=?",
               (_encode(settings), total, finished, now.replace(tzinfo=None).isoformat(" "), record["id"]))
    return _redirect(token, settings.get("stage"))


def _authorize_stage(wizard, caller, attempts, token, stage, settings, params):
    if len(params.keys() & {"next", "previous", "cancel"}) != 1:
        raise InvalidProjectQuery
    action = f"/imports/{token}/{stage}"
    revision = params.get("revision", "")
    if revision != settings["revision"]:
        return WriteResponse(409)
    if wizard.users and stage == "run" and params.get("next") == "1":
        failure = verify_admin(wizard.session, attempts, caller, action, params)
        if failure:
            return failure
    else:
        wizard.session.check_form_token(form_action(action, "post", revision), params.get("authenticity_token", ""))
    params.pop("authenticity_token")
    if wizard.users and stage == "run":
        params.pop("sudo_password", None)


def import_page(path, route, method, credential, query, headers, body, *, host, language, issues, time, users,
                cipher, session=None, attempts=None, **modes):
    submit = method == "POST"
    creating = route["upload"] == "/imports"
    stage = route["stage"]
    if query and (submit or not route["upload"]) or len(query) > 128:
        raise InvalidProjectQuery
    if creating:
        check_form_request(headers, host, content_type=b"multipart/form-data")
        data, target, kind, csrf = upload(headers, body, browser=session is not None)
        if session:
            session.check_form_token("/imports:" + kind, csrf)
    else:
        kind = NEW[route["upload"]] if route["upload"] else KINDS[len(route["token"])]
        if submit:
            check_form_request(headers, host)
    if not {"IssueImport": issues, "TimeEntryImport": time, "UserImport": users}[kind]:
        if creating:
            raise InvalidProjectQuery
        raise ProjectUnavailable
    trackers = {}
    operation = WriteOperation.STAGE_IMPORT if submit else None
    if submit and stage == "run":
        operation = OPERATIONS[kind]
    with editor_snapshot(path, credential, session, operation) as (db, caller):
        if kind == "UserImport":
            if not caller.admin:
                raise ProjectUnavailable
            projects, access = {}, caller
        elif kind == "IssueImport":
            projects, trackers, access = destination_choices(db, caller)
            projects = {pid: name for pid, name in projects.items() if access.permits(pid, "import_issues")}
        else:
            if not all(global_permission(db, caller, permission) for permission in ("import_time_entries", "log_time")):
                raise ProjectUnavailable
            access = project_access(db, caller=caller)
            projects = log_projects(db, access)
        wizard = Wizard(kind, modes, trackers, cipher, session)
        if not wizard.users and not projects:
            raise ProjectUnavailable
        now = datetime.now(UTC)
        if route["upload"]:
            if not creating:
                params = _pairs(query)
                target = params.pop("project_id", None)
                if params:
                    raise InvalidProjectQuery
            pid = None
            if wizard.users:
                if target:
                    raise InvalidProjectQuery
            else:
                pid = identifier(target) if target else next(iter(projects))
                if pid not in projects:
                    raise ProjectUnavailable
            if creating:
                return _create(wizard, db, access.uid, pid, data, now.replace(tzinfo=None).isoformat(" "))
            return _new(wizard, projects, pid)
        token = route["token"]
        records = db.execute("""
            SELECT id,type,filename,settings,total_items,finished FROM imports
            WHERE user_id=? AND filename=? AND type=? LIMIT 2
        """, (access.uid, token, wizard.kind)).fetchall()
        # A case-insensitive or space-padded database match is insufficient.
        if (len(records) != 1 or records[0]["filename"] != token or records[0]["type"] != wizard.kind
                or not records[0]["settings"] or not records[0]["settings"].startswith(_prefix(wizard.marker))):
            raise ProjectNotFound
        record = records[0]
        settings = json.loads(record["settings"])
        if settings.get(wizard.marker) != 1 or settings.get("browser", False) != (session is not None):
            raise ProjectNotFound
        if record["finished"]:
            return _redirect(token) if stage else _results(wizard, db, record, settings)
        if not wizard.users and identifier(settings["mapping"]["project_id"]) not in projects:
            raise ProjectUnavailable
        if stage != settings["stage"]:
            return WriteResponse(409) if submit else _redirect(token, settings["stage"])
        if submit:
            params = _pairs(body)
            if session:
                failure = _authorize_stage(wizard, caller, attempts, token, stage, settings, params)
                if failure:
                    return failure
            return _update(wizard, db, access, record, settings, params, projects, now, language)
        rows = None if stage == "settings" else wizard.rows(settings, access.uid, token)
        return _form(wizard, db, access, language, token, settings, projects, rows)
