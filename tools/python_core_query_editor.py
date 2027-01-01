# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated saved query forms and actions for the Python core."""

import re
import secrets
from html import escape

import python_core_filter_arrays as arrays
import python_core_gantt_query as chart
import python_core_issue_totals as totals
import python_core_project_filters as project_filters
import python_core_project_query_forms as project_forms
import python_core_search_filters as search_filters
import python_core_time_filters as time_filters
import python_core_time_queries as time_queries
import python_core_user_query_forms as user_forms
from python_catalog import WriteOperation
from python_core_issue_columns import _preferences, _selection, choices
from python_core_issue_includes import _rows
from python_core_issue_links import HISTORY
from python_core_ranges import QueryDates
from python_core_issue_list import FILTERS, SCRIPT, SORT, STYLE, _column_picker, _parameters, _select, filter_controls, order_options
from python_core_issue_order import valid_issue_order
from python_core_issues import (
    _collection_scope, editor_snapshot, project_access, project_scope, schedule_allowed,
)
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, global_permission
from python_core_queries import QUERY_FIELD, saved_filters, saved_query, saved_sort
from python_core_query_writes import (
    current, definition, literal_definition, query_revision, read_definition, remove, rights, save, stored_query,
)
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start
from python_core_writes import WriteResponse, check_form_request
from python_tracker_xml_route import _text
from python_trackers_route import _id

QUERY_FORM_PATH = re.compile(
    r"(?:(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100}))?/queries(?P<new>/new)?"
    r"|/queries/(?P<id>[1-9][0-9]{0,18})(?P<edit>/edit)?)"
)
SCOPE_SCRIPT = """
const scope = document.querySelector('#query-form select[name="project_scope"]');
const projects = document.querySelector('#query-form fieldset.projects');
if (scope && projects) {
  const picks = projects.querySelectorAll('input[type="checkbox"]');
  const choosing = () => ["include", "exclude"].includes(scope.value);
  function validateProjects() {
    const count = projects.querySelectorAll(":checked").length;
    scope.setCustomValidity(choosing() && (count < 1 || count > 100)
      ? "Select between 1 and 100 projects." : "");
  }
  scope.addEventListener("change", () => {
    if (choosing()) {
      projects.closest("details").open = true;
    } else {
      for (const pick of picks) pick.checked = false;
    }
    validateProjects();
  });
  projects.addEventListener("change", () => {
    if (!choosing()) scope.value = "include";
    validateProjects();
  });
  validateProjects();
}
"""
EDITOR_STYLE = """
body{max-width:58rem}h1{margin-bottom:1rem}form{align-items:end}
.projects{max-height:16rem;overflow:auto}.projects label{overflow-wrap:anywhere}
.projects input[type=checkbox]{flex:none;width:1rem;height:1rem}
.wide,fieldset,.picker{flex-basis:100%;min-width:0}fieldset{border:1px solid #d6e0ea;border-radius:.6rem}
legend{font-weight:650}fieldset label{display:inline-flex;align-items:center;margin:.35rem 1rem .35rem 0}
.watch input[type=checkbox]{flex:none;width:1rem;height:1rem}.watch{flex-basis:100%}
.picker{padding:.6rem}form p{margin:0;flex-basis:100%}.danger{color:#932c22}
.danger button{background:#932c22}.danger form{padding:0;border:0}form:has([role=alert]){border-color:#932c22}
"""
ROLE_FIELD = "query[role_ids][]"
DIRECTORIES = {**project_forms.TARGETS, "UserQuery": ("users", "Users")}
GANTT_FIELDS = {*chart.RANGE_INPUTS, *chart.DISPLAY}


def _validate_text(value):
    if "\n" in value or "\r" in value or "\u2028" in value or "\u2029" in value:
        raise InvalidProjectQuery
    try:
        _text(value)
    except ValueError as error:
        raise InvalidProjectQuery from error


def _options(db, access, pid, params, *, schedule, browser, projects, explicit=None):
    order = params.get("sort", "id:desc")
    if (order not in SORT and not (browser and valid_issue_order(order))
            or params.get("author_id", "me") != "me"
            or (params.get("assigned_to_id", "") not in ("", "me", "*", "!*")
                and not params["assigned_to_id"].startswith(tuple(HISTORY)))
            or params.get("watcher_id", "me") != "me" or params.get("default_columns", "1") != "1"):
        raise InvalidProjectQuery
    subject = params.get("q", "")
    _validate_text(subject)
    search_filters.validate(params, pid, editor=True)
    if len(subject) > (256 if "search_field" in params else 128):
        raise InvalidProjectQuery
    trackers, available, selected, custom = choices(db, access, pid, params)
    sorts, groups = order_options(available)
    if params.get("group_by", "") not in groups or any(
            term.split(":")[0] not in available and term.split(":")[0] != "id" for term in order.split(",")):
        raise InvalidProjectQuery
    controls = filter_controls(db, params, trackers, editor=True)
    if explicit is None:
        records = time_filters.available(db, access, pid, params, issue=True)
        try:
            dynamic = time_filters.form_filters(db, access, records, params, issue=True)
        except (ValueError, OverflowError) as error:
            raise InvalidProjectQuery from error
        controls += time_filters.controls(records, params)
    if schedule:
        controls += chart.schedule_controls(params)
    if schedule == "gantt":
        flags = chart.DEFAULTS | chart.display_inputs(params)
        for key, label in chart.DISPLAY.items():
            controls += _select(key, label, {"0": "Hide", "1": "Show"}, flags[key])
    controls += _select("sort", "Sort by", sorts if order in sorts else {**sorts, order: order}, order)
    controls += _select("group_by", "Group by", groups, params.get("group_by", ""))
    checked = " checked" if "default_columns" in params else ""
    controls += (f'<label class="watch"><input type="checkbox" name="default_columns" value="1"{checked}>'
                 'Reset columns to site defaults on save</label>')
    # Rails stores the default order as nil so future site changes still apply.
    defaults = _selection(db, pid, {}, available)
    use_defaults = list(selected) == list(defaults)
    if explicit is None:
        fields = definition(params, selected, use_defaults=use_defaults, schedule=schedule,
                            projects=projects or {}, dynamic=dynamic, dates=QueryDates(db, access.uid))
    else:
        if schedule:
            bounds = chart.schedule_filters(params)
            if bounds.keys() & explicit.keys():
                raise InvalidProjectQuery
            explicit.update(bounds)
        # Validate the same operators, values and current field grants as the list.
        _collection_scope(db, access, {}, pid, {}, {}, [], [], issue_ids=(), session=None,
                          search=None, language=b"", explicit=explicit.copy())
        columns = None if use_defaults or "default_columns" in params else selected or ["id"]
        fields = literal_definition(explicit, order, columns, params.get("group_by"))
    controls += _column_picker(available, selected)
    if not schedule:
        controls += totals.picker(db, params, available, custom)[0]
    return controls, fields


def _array_definition(db, access, pid, params, time, schedule, search):
    explicit = arrays.conditions(params)
    if not search and "any_searchable" in explicit:
        raise InvalidProjectQuery
    if "is_private" in explicit and not any(global_permission(db, access.caller, permission)
                                           for permission in ("set_issues_private", "set_own_issues_private")):
        raise InvalidProjectQuery
    for _, values in explicit.values():
        for value in values:
            _validate_text(value)
    try:
        # Never expose or persist a project ID the ordinary picker would reject.
        scope = {}
        project_filters.restore(explicit.copy(), scope, pid)
        if scope:
            project_filters.editor(db, access, pid, scope, time)
        if time:
            return time_queries.options(db, access, pid, params, projects=None, explicit=explicit)
        return _options(db, access, pid, params, schedule=schedule, browser=True, projects=None, explicit=explicit)
    except (ValueError, OverflowError) as error:
        raise InvalidProjectQuery from error


def _definition(db, access, pid, params, time, schedule, browser, search):
    if "f[]" in params:
        if not browser:
            raise InvalidProjectQuery
        return _array_definition(db, access, pid, params, time, schedule, search)
    scope, projects = project_filters.editor(db, access, pid, params, time) if browser else ("", None)
    if time:
        controls, fields = time_queries.options(db, access, pid, params, projects=projects)
    else:
        controls, fields = _options(db, access, pid, params, schedule=schedule, browser=browser, projects=projects)
    return scope + controls, fields


def _draft(db, access, pid, row, time, schedule, browser, search):
    try:
        requested = {} if time or schedule else totals.editable(row)
    except (InvalidProjectQuery, ValueError):
        return None, (None, None)
    params = time_queries.read_definition(db, access, row, browser=browser) if time else read_definition(
        db, access, row, schedule=schedule, browser=browser, search=search
    )
    if params is not None:
        params.update(requested)
        try:
            controls, fields = _definition(db, access, pid, params, time, schedule, browser, search)
            if not browser or (saved_filters(fields[0], time_entries=time)
                               == saved_filters(row["filters"], time_entries=time)):
                return params, (controls, fields)
        except (InvalidProjectQuery, ValueError):
            pass
    if browser:
        # Use individual inputs when scalar fields cannot reproduce the selection.
        try:
            if time and row["options"] and row["options"].strip() != "--- {}":
                raise InvalidProjectQuery
            columns = _preferences(row["column_names"])
            if "all_inline" in columns or len(columns) != len(set(columns)):
                raise InvalidProjectQuery
            params = arrays.inputs(saved_filters(row["filters"], time_entries=time)) | requested
            if columns:
                params["c[]"] = columns
            params["sort"] = saved_sort(row["sort_criteria"], time_queries.DEFAULT_SORT if time else "id:desc")
            params["group_by"] = row["group_by"] or ""
            if schedule == "gantt":
                params.update(chart.saved_display(row["options"], editing=True))
            return params, _definition(db, access, pid, params, time, schedule, browser, search)
        except (InvalidProjectQuery, ValueError):
            pass
    return None, (None, None)


def _action(path, time, schedule, deleting, directory_kind=None):
    # Save and delete share a URL, as do multiple query types and views.
    view = directory_kind or ("time" if time else schedule or "issues")
    return f"{path}?view={view}&action={'delete' if deleting else 'save'}"


def _form(base, row, revision, params, roles, controls, error, time, schedule, session, directory_kind=None):
    def token(deleting):
        if session is None:
            return ""
        value = session.form_token(_action(action, time, schedule, deleting, directory_kind))
        return f'<input type="hidden" name="authenticity_token" value="{value}">'

    title = "Edit query" if row else "New query"
    action = f'/queries/{row["id"]}' if row else base + "/queries"
    name = escape(params.get("query[name]", ""))
    description = escape(params.get("query[description]", ""))
    lock = f'<input type="hidden" name="revision" value="{revision}">' if row else ""
    target, caption = ("time_entries", "Spent time") if time else ("issues", "Issues")
    if schedule:
        target, caption = "issues/" + schedule, schedule.capitalize()
        lock += f'<input type="hidden" name="{schedule}" value="1">'
    if time:
        lock += '<input type="hidden" name="type" value="TimeEntryQuery">'
    if directory_kind:
        target, caption = DIRECTORIES[directory_kind]
        lock += f'<input type="hidden" name="type" value="{directory_kind}">'
    parts = [_start(title, STYLE + EDITOR_STYLE), session.workspace_nav() if session else "",
             f'<a href="{base}/{target}">{caption}</a><h1>{title}</h1>',
             f'<form method="post" action="{action}" id="query-form">{token(False)}{lock}']
    if error:
        parts.append(f'<p class="danger" role="alert">{escape(error)}</p>')
    parts.append(f'<label class="wide">Name<input id="query_name" required maxlength="255" '
                 f'name="query[name]" value="{name}"></label>'
                 f'<label class="wide">Description<input id="query_description" maxlength="255" '
                 f'name="query[description]" value="{description}"></label>')
    if roles is not None:
        parts.append(_select("query[visibility]", "Visibility", {"0": "Private", "1": "Selected roles", "2": "Public"},
                             params.get("query[visibility]", "0")))
        parts.append("<fieldset><legend>Roles for selected visibility</legend>")
        for key, label in roles.items():
            checked = " checked" if key in params.get(ROLE_FIELD, []) else ""
            parts.append(f'<label><input type="checkbox" name="{ROLE_FIELD}" value="{key}"{checked}>{escape(label)}</label>')
        parts.append("</fieldset>")
    if controls is None:
        parts.append('<input type="hidden" name="keep_definition" value="1">'
                     '<p>This query uses advanced settings. Its filters, order and columns will stay unchanged.</p>')
    else:
        parts.append(controls)
    parts.append(f'<button type="submit">Save</button><a href="{base}/{target}">Cancel</a></form>')
    if row:
        parts.append(f'<details class="danger"><summary>Delete query</summary><form method="post" action="{action}">'
                     f'{token(True)}{lock}<input type="hidden" name="_method" value="delete">'
                     '<p>This removes the saved query and its role assignments.</p>'
                     '<button type="submit">Confirm deletion</button></form></details>')
    policy = FORM_POLICY
    if controls is not None:
        nonce = secrets.token_urlsafe(24)
        script = SCRIPT.read_text(encoding="utf-8") + (SCOPE_SCRIPT if session else "")
        parts.append(f'<script nonce="{nonce}">{script}</script>')
        policy += f"; script-src 'nonce-{nonce}'".encode()
    parts.append("</main></body></html>")
    content = "".join(parts).encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive query editor output")
    return WikiDocument(content, "html", None, policy, status=422 if error else 200)


def _roles(db, share):
    roles = None
    if share:
        roles = {str(_id(r["id"])): _text(r["name"], required=True) for r in
                 _rows(db, "SELECT id,name FROM roles WHERE builtin=0 ORDER BY position,id", ())}
    return roles


def _metadata(params, roles):
    name = params.get("query[name]", "").strip()
    description = params.get("query[description]", "")
    visibility = params.get("query[visibility]", "0")
    chosen = params.get(ROLE_FIELD, [])
    _validate_text(params.get("query[name]", ""))
    _validate_text(description)
    if visibility not in ("0", "1", "2"):
        raise InvalidProjectQuery
    if roles is None and (visibility != "0" or chosen):
        raise ProjectUnavailable
    if chosen and any(key not in roles for key in chosen):
        raise InvalidProjectQuery
    error = None
    if not name or max(len(name), len(description)) > 255:
        error = "Enter a name and limit each field to 255 characters."
    elif visibility == "1" and not chosen:
        error = "Select at least one role."
    return name, description, visibility, chosen, error


def _directory_editor(db, caller, session, kind, row, params, writing, deleting, language):
    admin = kind == "ProjectAdminQuery"
    if kind == "UserQuery":
        if not session.user_directory:
            raise ProjectNotFound
        if not caller.admin:
            raise ProjectUnavailable
    elif not session.project_links:
        raise ProjectNotFound
    elif not project_forms.editable(db, caller, admin, row):
        raise ProjectUnavailable
    target = "/" + DIRECTORIES[kind][0]
    revision = None
    if row:
        role_ids, revision = query_revision(db, row)
        if writing and params.pop("revision", None) != revision:
            return WriteResponse(409)
        if deleting:
            remove(db, row)
            return WriteResponse(302, location=target.encode())

    roles = _roles(db, caller.admin)
    editor = (user_forms.Editor(db, caller, language) if kind == "UserQuery"
              else project_forms.Editor(db, caller, admin, language))
    original = editor.restore(row) if row else {}
    if row:
        if not writing:
            params = dict(original or {})
            params.update({"query[name]": row["name"], ROLE_FIELD: role_ids})
        params.setdefault("query[description]", row["description"] or "")
        params.setdefault("query[visibility]", str(row["visibility"]))

    metadata = {"query[name]", "query[description]", "query[visibility]", ROLE_FIELD}
    if original is None:
        if writing and (params.pop("keep_definition", None) != "1" or params.keys() - metadata):
            return WriteResponse(409)
        controls = fields = options = None
    else:
        if row and writing and not (original.keys() - {"c[]", "default_columns"}) <= params.keys():
            raise InvalidProjectQuery
        definition_params = {k: v for k, v in params.items() if k not in metadata}
        controls, fields, options = editor.definition(definition_params)

    error = None
    if writing:
        name, description, visibility, chosen, error = _metadata(params, roles)
        if not error:
            qid = save(db, caller, None, row, name, description, int(visibility), chosen, fields, kind, options=options)
            if fields is not None:
                target += f"?query_id={qid}"
            return WriteResponse(302, location=target.encode())
    return _form("", row, revision, params, roles, controls, error, False, None, session, kind)


def query_editor(path, route, method, credential, query, headers, body, *, host, issues, times,
                 session=None, management=False, language=b""):
    browser = session is not None
    writing = method not in ("GET", "HEAD")
    if writing:
        if query:
            raise InvalidProjectQuery
        check_form_request(headers, host)
    elif route["id"] and query not in (b"", b"gantt=1", b"calendar=1"):
        raise InvalidProjectQuery
    extra = time_queries.DIRECT | {"type", "group_by", "gantt", "calendar"} | GANTT_FIELDS
    search = browser and session.search
    if search:
        extra.update(search_filters.FIELDS)
    if browser:
        extra.add("project_scope")
        if writing:
            extra.update({"authenticity_token", project_filters.VALUES})
    if not writing and not route["id"]:
        extra.update(chart.OPTIONS)
    directory_fields = set()
    if browser and session.project_links:
        directory_fields.update(project_forms.INPUTS)
    if browser and session.user_directory:
        directory_fields.update(user_forms.INPUTS)
    directory_fields -= extra | FILTERS
    array_options = None
    if browser:
        array_options = {"type", "sort", "group_by", "gantt", "calendar", *GANTT_FIELDS}
        if writing:
            array_options.update({"revision", "authenticity_token", "default_columns"})
        else:
            array_options.update({"page", "per_page", "limit", *chart.OPTIONS})
    params = _parameters(body if writing else query, form=writing, extra=extra | directory_fields,
                         dynamic=QUERY_FIELD, array_options=array_options, issue_totals=True)
    directory_kind = params.get("type") if params.get("type") in DIRECTORIES else None
    if directory_kind and ("f[]" in params or "t[]" in params):
        raise InvalidProjectQuery
    if not directory_kind and params.keys() & directory_fields:
        raise InvalidProjectQuery
    schedules = params.keys() & {"gantt", "calendar"}
    schedule = next(iter(schedules), None)
    if len(schedules) > 1 or (schedule and params.pop(schedule) != "1"):
        raise InvalidProjectQuery
    gantt = schedule == "gantt"
    if not schedule and params.keys() & (GANTT_FIELDS | set(chart.OPTIONS)):
        raise InvalidProjectQuery
    if schedule:
        if not issues or browser and not session.schedules:
            raise ProjectNotFound
        if not gantt and params.keys() & (chart.DISPLAY.keys() | {"zoom", "months"}):
            raise InvalidProjectQuery
        # The displayed calendar month and chart viewport are not part of a saved query.
        for key in chart.OPTIONS:
            if key in params and not re.fullmatch(r"[0-9]{1,4}", params.pop(key)):
                raise InvalidProjectQuery
    requested = params.pop("type", None)
    if directory_kind:
        if not browser or route["key"] or schedule:
            raise ProjectNotFound
    elif requested not in (None, "IssueQuery", "TimeEntryQuery") or (schedule and requested == "TimeEntryQuery"):
        raise InvalidProjectQuery
    override = params.pop("_method", None)
    if override is not None and (method != "POST" or override != "delete"):
        raise InvalidProjectQuery
    deleting = method == "DELETE" or override == "delete"
    if browser and writing:
        action = _action(route.string, requested == "TimeEntryQuery", schedule, deleting, directory_kind)
        session.check_form_token(action, params.pop("authenticity_token", ""))
    if deleting and (not route["id"] or params.keys() != {"revision"}):
        raise InvalidProjectQuery
    operation = None
    if writing:
        operation = WriteOperation.UPDATE_QUERY if route["id"] else WriteOperation.CREATE_QUERY
        if deleting:
            operation = WriteOperation.DELETE_QUERY
        elif directory_kind in project_forms.TARGETS and route["id"]:
            operation = WriteOperation.UPDATE_PROJECT_QUERY
        elif route["id"] and (gantt or "t[]" in params):
            # Gantt flags and issue totals share the same Rails query options column.
            operation = WriteOperation.UPDATE_GANTT_QUERY
    with editor_snapshot(path, credential, session, operation) as (db, caller):
        row = stored_query(db, route["id"]) if route["id"] else None
        if row and row["type"] in DIRECTORIES:
            if not browser or schedule:
                raise ProjectNotFound
            if (writing or requested) and directory_kind != row["type"]:
                raise InvalidProjectQuery
            directory_kind = row["type"]
        if directory_kind:
            if row and (row["type"] != directory_kind or row["project_id"] is not None):
                raise ProjectNotFound
            if directory_kind == "ProjectAdminQuery" and not management:
                raise ProjectNotFound
            return _directory_editor(db, caller, session, directory_kind, row, params, writing, deleting, language)
        access = project_access(db, caller=caller)
        revision = None
        if row:
            role_ids, revision, share = current(db, access, row, issues=issues, times=times)
            kind = row["type"]
            if browser and writing and kind != (requested or "IssueQuery"):
                raise InvalidProjectQuery
            if (requested and requested != kind) or (schedule and kind != "IssueQuery"):
                raise InvalidProjectQuery
            pid = row["project_id"]
        else:
            kind = requested or "IssueQuery"
            if not (times if kind == "TimeEntryQuery" else issues):
                raise ProjectNotFound
            pid = project_scope(db, route["key"], access, time_entries=kind == "TimeEntryQuery")
            allowed, share = rights(db, access, pid, time=kind == "TimeEntryQuery")
            if not allowed:
                raise ProjectUnavailable
            if "revision" in params:
                raise InvalidProjectQuery
        if schedule and not schedule_allowed(db, access, pid, schedule):
            raise ProjectUnavailable
        if row and writing and params.pop("revision", None) != revision:
            return WriteResponse(409)
        base = f"/projects/{pid}" if pid else ""
        time = kind == "TimeEntryQuery"
        if "t[]" in params and (time or schedule):
            raise InvalidProjectQuery
        issue_filters = FILTERS | {"issue_id", "t[]", "group_by"}
        if browser:
            issue_filters.add("author_id")
        custom = time_filters.names(params, issue=not time)
        if any(QUERY_FIELD.fullmatch(k) and k not in custom and not (time and k == "project.status")
               for k in params):
            raise InvalidProjectQuery
        filters = (time_queries.DIRECT if time else issue_filters) | custom
        if time:
            if params.keys() & (search_filters.FIELDS - {"project_scope"}):
                raise InvalidProjectQuery
            filters = filters | {"group_by"}
        else:
            if search:
                filters = filters | search_filters.FIELDS
            if schedule:
                filters = filters | GANTT_FIELDS
        if browser:
            filters = filters | {"project_scope"}
            if time and "subproject_id" in params:
                if "project_scope" in params or project_filters.VALUES in params:
                    raise InvalidProjectQuery
                raw = params.pop("subproject_id")
                if raw:
                    project_filters.restore({"subproject_id": project_filters.direct(pid, raw)}, params, pid)
        if "f[]" in params:
            filters = filters | {"group_by", *arrays.array_keys(params)}
        if not writing and params.keys() - (filters | {"sort", "c[]", "per_page", "limit", "page"}):
            raise InvalidProjectQuery
        if writing and params.keys() & (FILTERS if time else time_queries.DIRECT - issue_filters - custom):
            raise InvalidProjectQuery
        target = base + ("/time_entries" if time else "/issues")
        if schedule:
            target += "/" + schedule
        if deleting:
            remove(db, row)
            return WriteResponse(302, location=target.encode())

        roles = _roles(db, share)
        if row:
            original, (controls, fields) = _draft(db, access, pid, row, time, schedule, browser, search)
            if not writing:
                params = dict(original or {})
                params.update({"query[name]": row["name"], ROLE_FIELD: role_ids})
            params.setdefault("query[description]", row["description"] or "")
            params.setdefault("query[visibility]", str(row["visibility"]))
            if not writing:
                return _form(base, row, revision, params, roles, controls, None, time, schedule, session)

        if row and original is None:
            metadata = {"query[name]", "query[description]", "query[visibility]", ROLE_FIELD, "keep_definition"}
            if params.get("keep_definition") != "1" or params.keys() - metadata:
                return WriteResponse(409)
        else:
            required = {"sort"} if time else {"status_id", "sort"}
            if row and "f[]" in original:
                required = {"sort", "f[]"}
                # The array form edits values. Lost controls must not weaken exclusions.
                before = arrays.conditions(original)
                submitted = arrays.conditions(params)
                if submitted is None or submitted.keys() != before.keys():
                    raise InvalidProjectQuery
                for key, (operator, values) in before.items():
                    new_operator, new_values = submitted[key]
                    if operator != new_operator or len(values) != len(new_values):
                        raise InvalidProjectQuery
            elif row and "f[]" in params:
                # A client may resubmit a structured selection that also fits the scalar form.
                existing = saved_filters(row["filters"], time_entries=time)
                if set(arrays.conditions(params)) != existing.keys():
                    raise InvalidProjectQuery
                required = {"sort"}
            if gantt:
                required.update(chart.DISPLAY)
            if row and "f[]" not in params and "project_scope" in original:
                required.add("project_scope")
            if row and "f[]" not in params and "search_field" in original:
                required.update(search_filters.FIELDS | {"q"})
            if "keep_definition" in params or (row and not required <= params.keys()):
                raise InvalidProjectQuery
            controls, fields = _definition(db, access, pid, params, time, schedule, browser, search)
        if not writing:
            return _form(base, row, revision, params, roles, controls, None, time, schedule, session)

        name, description, visibility, chosen, error = _metadata(params, roles)
        if error:
            return _form(base, row, revision, params, roles, controls, error, time, schedule, session)
        options = None
        if gantt and fields is not None:
            options = chart.serialize_display(row["options"] if row else None, params)
        elif fields is not None and "t[]" in params:
            options = totals.serialize(row["options"] if row else None, params["t[]"])
        qid = save(db, caller, pid, row, name, description, int(visibility), chosen, fields, kind, options=options)
        if fields is None:
            return WriteResponse(302, location=target.encode())
        try:
            saved_query(db, kind, str(qid), pid, caller, access.roles)
        except ProjectUnavailable:
            return WriteResponse(302, location=target.encode())
        return WriteResponse(302, location=f"{target}?query_id={qid}".encode())
