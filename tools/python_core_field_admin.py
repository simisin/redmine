# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated HTML administration of custom fields, choices and activities."""

import re
from html import escape
from urllib.parse import parse_qsl

from python_catalog import WriteOperation
from python_core_enumeration_admin import activities, enumerations
from python_core_field_editor import fields
from python_core_field_forms import InvalidField, StaleField, heading
from python_core_issue_bulk_form import page
from python_core_issues import editor_snapshot
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_role_admin import READ
from python_core_storage import FileChanges
from python_core_user_editor import verify_admin
from python_core_workflow_forms import project_action
from python_core_writes import check_form_request, decode_body, identifier, unique_fields

FIELD_ADMIN = re.compile(
    r"/(?:(?P<kind>custom_fields|enumerations)(?:/(?P<new>new)|/(?P<id>[1-9][0-9]{0,18})(?P<edit>/edit)?)?"
    r"|custom_fields/(?P<field>[1-9][0-9]{0,18})/enumerations(?:/(?P<option>[1-9][0-9]{0,18}))?"
    r"|projects/(?P<project>[a-zA-Z0-9_-]{1,100})/(?:(?P<settings>settings(?:/activities)?)|enumerations))"
)
META = {"_method", "revision", "type", "copy", "continue", "confirm", "reassign_to_id"}


def field_methods(route):
    if route["settings"] or route["edit"] or route["new"]:
        return READ
    if route["option"]:
        return ("POST", "DELETE")
    if route["id"] or route["project"]:
        return ("POST", "PATCH", "PUT", "DELETE")
    if route["field"]:
        return (*READ, "POST", "PUT", "PATCH")
    return (*READ, "POST")


def _operation(route, method):
    if route["project"]:
        return WriteOperation.RESET_ACTIVITIES if method == "DELETE" else WriteOperation.UPDATE_ACTIVITIES
    if route["field"]:
        if route["option"]:
            return WriteOperation.DELETE_FIELD_CHOICE
        return WriteOperation.CREATE_FIELD_CHOICE if method == "POST" else WriteOperation.UPDATE_FIELD_CHOICES
    if route["kind"] == "custom_fields":
        if not route["id"]:
            return WriteOperation.CREATE_FIELD
        return WriteOperation.DELETE_FIELD if method == "DELETE" else WriteOperation.UPDATE_FIELD
    if not route["id"]:
        return WriteOperation.CREATE_ENUMERATION
    return WriteOperation.DELETE_ENUMERATION if method == "DELETE" else WriteOperation.UPDATE_ENUMERATION


def _submission(route, method, headers, host, body, session):
    check_form_request(headers, host)
    pairs = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=8192)
    keys = META
    if session:
        keys = META | ({"authenticity_token"} if route["project"] else {"authenticity_token", "sudo_password"})
    meta = unique_fields([(k, v) for k, v in pairs if k in keys])
    if "_method" in meta:
        override = meta.pop("_method")
        if method != "POST" or override not in ("patch", "put", "delete"):
            raise InvalidProjectQuery
        method = override.upper()
    if method not in field_methods(route) or method == "POST" and (route["option"] or route["id"] or route["project"]):
        raise InvalidProjectQuery
    return method, meta, [(k, v) for k, v in pairs if k not in keys]


def field_admin(path, route, method, credential, query, headers, body, *, host, language, writable, files=None,
                session=None, attempts=None, deletable=True):
    writing = method not in READ
    if not writable and (writing or route["new"] or route["edit"]):
        raise ProjectUnavailable
    if len(query) > 4096 or writing and query:
        raise InvalidProjectQuery
    try:
        params = unique_fields(parse_qsl(query.decode("ascii"), strict_parsing=True, keep_blank_values=True,
                                         max_num_fields=8, errors="strict"))
    except ValueError as exc:
        raise InvalidProjectQuery from exc
    operation = token = None
    meta, pairs = {}, []
    if writing:
        method, meta, pairs = _submission(route, method, headers, host, body, session)
        if method == "DELETE" and not deletable:
            raise ProjectUnavailable
        operation = _operation(route, method)
        token = meta.pop("revision", "")
    try:
        with (FileChanges(path, files) as storage,
              editor_snapshot(path, credential, session, operation) as (db, caller)):
            if route["project"]:
                if params != ({"tab": "activities"} if route["settings"] == "settings" else {}):
                    raise InvalidProjectQuery
                if writing and session:
                    action = project_action(route[0], method.lower(), token)
                    session.check_form_token(action, meta.pop("authenticity_token", ""))
                return activities(db, caller, route["project"], method, meta, pairs, writable, token, storage,
                                  session=session, reset=deletable)
            if not caller.admin:
                raise ProjectUnavailable
            if writing and session:
                verification = {"revision": token, "authenticity_token": meta.pop("authenticity_token", ""),
                                "sudo_password": meta.pop("sudo_password", "")}
                error = verify_admin(session, attempts, caller, route[0], verification, method.lower())
                if error:
                    return error
            raw = route["id"] or route["field"]
            key = identifier(raw) if raw else None
            if route["kind"] == "enumerations":
                return enumerations(db, caller.uid, key, method, params, meta, pairs, writable, token, route["new"], storage,
                                    session=session, deletable=deletable)
            option = identifier(route["option"]) if route["option"] else None
            return fields(db, caller.uid, key, method, params, meta, pairs, writable, token,
                          new=bool(route["new"]), nested=bool(route["field"]), option=option,
                          session=session, deletable=deletable)
    except StaleField:
        message, status = "The form has changed. Reload and review the current values.", 409
    except InvalidField as error:
        message, status = str(error), 422
    return page(heading("Review changes", admin=False) + [f'<p role="alert">{escape(message)}</p>'], status)
