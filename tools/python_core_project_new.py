# SPDX-License-Identifier: GPL-2.0-or-later
"""Create projects and subprojects on the authenticated standalone service."""

from datetime import UTC, datetime
from html import escape
import json

from python_catalog import WriteOperation
from python_core_field_forms import revision
from python_core_issue_bulk_form import page
from python_core_issue_fields import check_custom
from python_core_issues import editor_snapshot
from python_core_overview import STYLE
from python_core_workflow_forms import project_action, project_form
from python_core_project_settings import parent_choices, project_fields
from python_core_project_tree import ProjectTree, permitted
from python_core_project_writes import DEFAULT_MODULES, RESTRICTED, _defaults, _safe_attributes, _save
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, global_permission, query_parameters
from python_core_time_policy import local_day
from python_core_user_editor import principal_controls
from python_core_wiki_render import _start
from python_core_write_fields import _form, _values
from python_core_writes import WriteResponse, check_form_request, decode_body, unique_fields

FORM_STYLE = STYLE + """
.choices{max-height:none;grid-template-columns:repeat(auto-fit,minmax(min(100%,13rem),1fr))}
.choices label{overflow-wrap:anywhere}
"""


def can_create(db, caller):
    return global_permission(db, caller, "add_project") or global_permission(db, caller, "add_subprojects")


def _input(headers, host, body, session):
    check_form_request(headers, host)
    pairs = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=4096)
    keys = {"revision", "continue"}
    if session:
        keys.add("authenticity_token")
    meta = unique_fields([(k, v) for k, v in pairs if k in keys])
    if session:
        session.check_form_token(project_action("/projects", "post", meta.get("revision", "")),
                                 meta.get("authenticity_token", ""))
    attrs = _form([(k, v) for k, v in pairs if k not in meta], "project", multiple_custom=True)
    return meta, attrs


def _new(db, caller, tree, now, params):
    parents = parent_choices(db, caller, tree)
    if not parents or params.get("parent_id", next(iter(parents))) not in parents:
        raise ProjectUnavailable
    defaults = {}
    public = _defaults(db, defaults)
    attrs = dict(name="", description="", homepage="", identifier=defaults.get("identifier", ""), is_public=public,
                 parent_id=params.get("parent_id", next(iter(parents))), inherit_members="0")
    allowed = dict.fromkeys(RESTRICTED)
    _, creator = _safe_attributes(db, caller, None, allowed)
    options = {"parent_id": ("Parent project", parents)}
    for key, title in (("is_public", "Public"), ("inherit_members", "Inherit members")):
        if key in allowed:
            options[key] = (title, {"1": "Yes", "0": "No"})
    lists = {}
    if "enabled_module_names" in allowed:
        choices = {m: m.replace("_", " ").capitalize() for m in DEFAULT_MODULES}
        if set(defaults["enabled_module_names"]) - choices.keys():
            raise ValueError("Unsupported default project module")
        lists["enabled_module_names"] = ("Modules", choices)
    controls = principal_controls(db, None, local_day(db, caller.uid, now), "Project",
                                  visible_roles=None if caller.admin else set())
    token = revision(None, "new project", caller.uid, creator["id"] if creator else None, public,
                     defaults, options, lists, controls)
    return token, attrs, options, lists, controls, defaults


def _render(state, submitted=None, errors=(), status=200, *, session=None):
    token, values, options, lists, controls, defaults = state
    if submitted:
        values.update(submitted)
        for fid, raw in _values(submitted).items():
            controls[fid][2][:] = [v for v in raw if v] if isinstance(raw, list) else [raw]
    selected = {key: values.get(key, defaults[key]) for key in lists}
    nav = session.workspace_nav() if session else '<nav><a href="/projects">Projects</a></nav>'
    parts = [_start("New project", FORM_STYLE), nav, "<h1>New project</h1>"]
    parts.extend(f'<p role="alert">{escape(error)}</p>' for error in errors)
    parts += [project_form("/projects", token, session), "<fieldset><legend>Project</legend>"]
    parts.extend(project_fields(values, "new", options, lists, controls, selected))
    parts.append('<nav><button>Create</button><button name="continue" value="1">Create and continue</button>'
                 '<a href="/projects">Cancel</a></nav></form>')
    return page(parts, status)


def validate_choices(state, attrs):
    _, _, options, lists, controls, _ = state
    allowed = {"name", "description", "identifier", "homepage", "custom_field_values"}
    if attrs.keys() - (allowed | options.keys() | lists.keys()):
        raise ProjectUnavailable
    check_custom(controls, attrs)
    for key, (_, choices) in options.items():
        if key in attrs and attrs[key] not in choices:
            raise ProjectUnavailable
    if "parent_id" not in attrs and "" not in options["parent_id"][1]:
        raise ProjectUnavailable
    for key, (_, choices) in lists.items():
        if key in attrs and (not isinstance(attrs[key], list) or any(v and v not in choices for v in attrs[key])):
            raise InvalidProjectQuery


def new_project(path, credential, method, query, language, headers, host, body, enabled, *, session=None):
    if "creation" not in enabled:
        raise ProjectUnavailable
    writing = method == "POST"
    params = query_parameters(query, set() if writing else {"parent_id"})
    if writing:
        meta, attrs = _input(headers, host, body, session)
    op = WriteOperation.CREATE_PROJECT if writing else None
    with editor_snapshot(path, credential, session, op) as (db, caller):
        if not caller.permits_scope("view_project") or not can_create(db, caller):
            raise ProjectUnavailable
        now, tree = datetime.now(UTC), ProjectTree(db)
        state = _new(db, caller, tree, now, params)
        if not writing:
            return _render(state, session=session)
        if meta.get("revision") != state[0]:
            return _render(state, errors=["Project choices changed. Review them before creating a project."], status=409,
                           session=session)
        validate_choices(state, attrs)
        result = _save(db, tree, None, caller, attrs, language, "json", host, now)
        if result.status == 422:
            return _render(state, attrs, json.loads(result.body)["errors"], 422, session=session)
        project = json.loads(result.body)["project"]
        if "continue" in meta:
            parent = attrs.get("parent_id")
            target = "/projects/new" + ("?parent_id=" + parent if parent else "")
        elif "settings" in enabled and permitted(db, caller, project["id"], "edit_project"):
            target = f'/projects/{project["identifier"]}/settings'
        elif "overview" in enabled:
            target = f'/projects/{project["identifier"]}'
        else:
            target = "/projects"
        return WriteResponse(302, location=target.encode())
