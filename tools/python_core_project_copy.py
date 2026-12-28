# SPDX-License-Identifier: GPL-2.0-or-later
"""Review and submit a bounded copy of a project in one authenticated transaction."""

from datetime import UTC, datetime
from html import escape
import json

from python_catalog import MAX_VALUES, WriteOperation
from python_core_activity import base
from python_core_field_forms import related, revision
from python_core_issue_bulk_form import page
from python_core_issue_new import creation_settings
from python_core_issues import editor_snapshot
from python_core_project_copy_records import copy_records
from python_core_project_new import FORM_STYLE, _new, validate_choices
from python_core_project_settings import _current, project_fields
from python_core_project_tree import ProjectTree
from python_core_project_writes import _save
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, project_row
from python_core_server import Reader, ServerDatabase
from python_core_storage import FileChanges
from python_core_time_html import _hidden
from python_core_time_policy import local_day
from python_core_user_editor import principal_controls
from python_core_wiki_render import _start
from python_core_workflow_forms import project_action, project_form
from python_core_write_fields import _form, _values
from python_core_writes import WriteResponse, check_form_request, decode_body, unique_fields

GROUPS = {
    "members": "Members", "versions": "Versions and files", "issue_categories": "Issue categories",
    "issues": "Issues", "queries": "Queries", "documents": "Documents", "boards": "Forums", "wiki": "Wiki pages",
}
ISSUES = "SELECT id FROM issues WHERE project_id=:pid"
PAGES = "SELECT id FROM wiki_pages WHERE wiki_id IN (SELECT id FROM wikis WHERE project_id=:pid)"
DEPENDENCIES = (
    "SELECT default_issue_query_id FROM projects WHERE id=:pid",
    "SELECT * FROM custom_values WHERE customized_type='Project' AND customized_id=:pid",
    "SELECT * FROM member_roles WHERE member_id IN (SELECT id FROM members WHERE project_id=:pid)",
    "SELECT * FROM wikis WHERE project_id=:pid",
    f"SELECT * FROM wiki_contents WHERE page_id IN ({PAGES})",
    f"SELECT * FROM issue_relations WHERE issue_from_id IN ({ISSUES}) OR issue_to_id IN ({ISSUES})",
    f"SELECT * FROM watchers WHERE watchable_type='Issue' AND watchable_id IN ({ISSUES})",
    f"SELECT * FROM custom_values WHERE customized_type='Issue' AND customized_id IN ({ISSUES})",
    f"""SELECT * FROM attachments WHERE (container_type='Project' AND container_id=:pid)
        OR (container_type='Version' AND container_id IN (SELECT id FROM versions WHERE project_id=:pid))
        OR (container_type='Document' AND container_id IN (SELECT id FROM documents WHERE project_id=:pid))
        OR (container_type='WikiPage' AND container_id IN ({PAGES}))
        OR (container_type='Issue' AND container_id IN ({ISSUES}))""",
)


def _inventory(db, pid):
    # Hash the reviewed rows, including dependencies not represented by the eight counts.
    remaining = 32 * 1024 * 1024
    bindings = {"pid": pid, "limit": MAX_VALUES + 1}

    def rows(sql, order=None):
        if order is None:
            order = "id" if isinstance(db, Reader) else "rowid"
        nonlocal remaining
        for number, row in enumerate(db.execute(sql + f" ORDER BY {order} LIMIT :limit", bindings)):
            remaining -= sum(len(v.encode()) if isinstance(v, str) else len(v) if isinstance(v, bytes) else 8 for v in row)
            if number >= MAX_VALUES or remaining < 0:
                raise ValueError("Project copy exceeds the snapshot limit")
            yield row

    sources = {key: f"SELECT * FROM {key} WHERE project_id=:pid" for key in GROUPS if key != "wiki"}
    sources["wiki"] = f"SELECT * FROM wiki_pages WHERE id IN ({PAGES})"
    counts = {key: related(rows(sql)) for key, sql in sources.items()}
    dependencies = [related(rows(sql)) for sql in DEPENDENCIES]
    # These two join tables have no surrogate ID on Redmine databases.
    dependencies.append(related(rows("""
        SELECT * FROM groups_users WHERE group_id IN (SELECT user_id FROM members WHERE project_id=:pid)
    """, "group_id,user_id")))
    dependencies.append(related(rows("""
        SELECT * FROM queries_roles WHERE query_id IN (SELECT id FROM queries WHERE project_id=:pid)
    """, "query_id,role_id")))
    return counts, dependencies


def _state(db, caller, tree, source, now, settings):
    pid = source["id"]
    token, attrs, options, lists, _, defaults = _new(db, caller, tree, now, {})
    attrs.update({key: source[key] for key in ("description", "homepage", "is_public", "inherit_members")})
    links = {key: _current(db, pid, key) for key in ("tracker_ids", "issue_custom_field_ids", "enabled_module_names")}
    if set(links["enabled_module_names"]) - lists["enabled_module_names"][1].keys():
        raise ValueError("Use Rails for projects with plugin modules")
    controls = principal_controls(db, pid, local_day(db, caller.uid, now), "Project")
    populated = db.execute("""
        SELECT custom_field_id FROM custom_values WHERE customized_type='Project'
        AND customized_id=? AND value IS NOT NULL AND value<>''
    """, (pid,))
    if any(fid not in controls for fid, in populated):
        raise ProjectUnavailable
    counts, dependencies = _inventory(db, pid)
    token = revision(None, "copy project", token, tuple(source), links, controls, counts, dependencies, sorted(settings.items()))
    return token, attrs, options, lists, controls, {**defaults, **links}, counts


def _render(source, state, selected, notify, submitted=None, errors=(), status=200, *, session=None):
    token, values, options, lists, controls, defaults, counts = state
    if submitted:
        values.update(submitted)
        for fid, raw in _values(submitted).items():
            controls[fid][2][:] = [v for v in raw if v] if isinstance(raw, list) else [raw]
    title = "Copy " + escape(source["name"])
    parts = [_start("Copy project", FORM_STYLE), session.workspace_nav() if session else "", f"<h1>{title}</h1>"]
    parts.extend(f'<p role="alert">{escape(error)}</p>' for error in errors)
    parts += [project_form(base(source) + "/copy", token, session), "<fieldset><legend>New project</legend>"]
    parts.extend(project_fields(values, "new", options, lists, controls, {**defaults, **values}))
    for key in ("tracker_ids", "issue_custom_field_ids"):
        parts.extend(_hidden(f"project[{key}][]", item) for item in defaults[key])
    parts += ["<fieldset><legend>Copy to this project</legend>", '<div class="choices">', _hidden("only[]", "")]
    for key, label in GROUPS.items():
        checked = " checked" if key in selected else ""
        parts.append(f'<label><input type="checkbox" name="only[]" value="{key}"{checked}>{label} ({counts[key][0]})</label>')
    checked = " checked" if notify else ""
    parts += ['</div><p>Project files are always copied. Check visibility before sharing private data.</p></fieldset>',
              f'<label class="check"><input type="checkbox" name="notifications" value="1"{checked}>Send notifications</label>',
              '<nav><button>Copy project</button><a href="/admin/projects">Cancel</a></nav></form>']
    return page(parts, status)


def _input(headers, host, body, session, key):
    check_form_request(headers, host)
    pairs = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=4096)
    keys = {"revision", "notifications"}
    if session:
        keys.add("authenticity_token")
    meta = unique_fields([(k, v) for k, v in pairs if k in keys])
    if session:
        action = project_action(f"/projects/{key}/copy", "post", meta.get("revision", ""))
        session.check_form_token(action, meta.get("authenticity_token", ""))
    raw = [v for k, v in pairs if k == "only[]"]
    selected = set(filter(None, raw)) if raw else set(GROUPS)
    if selected - GROUPS.keys() or len(raw) != len(set(raw)) or meta.get("notifications", "0") not in ("0", "1"):
        raise InvalidProjectQuery
    attrs = _form([(k, v) for k, v in pairs if k not in meta and k != "only[]"], "project", multiple_custom=True)
    return meta.get("revision"), selected, meta.get("notifications") == "1", attrs


def copy_project(path, credential, key, method, query, language, headers, host, body, enabled, *, files=None, session=None):
    if "creation" not in enabled:
        raise ProjectUnavailable
    if query:
        raise InvalidProjectQuery
    writing = method == "POST"
    if writing:
        token, selected, notify, attrs = _input(headers, host, body, session, key)
    op = WriteOperation.COPY_PROJECT if writing else None
    with editor_snapshot(path, credential, session, op) as (db, caller):
        if not caller.admin:
            raise ProjectUnavailable
        source = project_row(db, key, caller)
        if source["status"] == 10:
            raise ProjectUnavailable
        tree, now, settings = ProjectTree(db), datetime.now(UTC), creation_settings(db)
        state = _state(db, caller, tree, source, now, settings)
        if not writing:
            return _render(source, state, GROUPS, False, session=session)
        if token != state[0]:
            return _render(source, state, selected, False, errors=["Source or project choices changed. Review the copy."],
                           status=409, session=session)
        for name in ("tracker_ids", "issue_custom_field_ids"):
            original = state[5][name]
            if attrs.pop(name, original) != original:
                raise ProjectUnavailable
        validate_choices(state[:6], attrs)
        for fid, (field, _, values, _) in state[4].items():
            if values:
                attrs.setdefault("custom_field_values", {}).setdefault(str(fid), values if field["multiple"] else values[0])
        attrs.update({name: state[5][name] for name in ("tracker_ids", "issue_custom_field_ids")})
        attrs.setdefault("enabled_module_names", state[5]["enabled_module_names"])
        for name in ("is_public", "inherit_members", "description", "homepage"):
            attrs.setdefault(name, source[name])
        result = _save(db, tree, None, caller, attrs, language, "json", host, now)
        if result.status == 422:
            return _render(source, state, selected, notify, attrs, json.loads(result.body)["errors"], 422, session=session)
        project = json.loads(result.body)["project"]
        destination = project_row(db, str(project["id"]), caller)
        storage = FileChanges(path, files) if session or isinstance(path, ServerDatabase) else None
        copy_records(db, caller, source, destination, selected, notify, now, settings, storage)
        target = base(destination) + "/settings" if "settings" in enabled else "/admin/projects"
        return WriteResponse(302, location=target.encode())
