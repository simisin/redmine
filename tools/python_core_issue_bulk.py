# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated issue selection, destination review and transactional bulk edits."""

import json
import re
from urllib.parse import parse_qsl

from python_catalog import WriteOperation
from python_core_issue_bulk_copy import bulk_copy
from python_core_issue_bulk_form import CLEARABLE, LABELS, TARGET, bulk_action, failures, form
from python_core_issue_moves import editable
from python_core_issue_updates import apply_update, issue_source
from python_core_issues import editor_snapshot
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_storage import FileChanges
from python_core_write_fields import _form
from python_core_writes import WriteResponse, check_form_request, identifier

BULK_PATH = re.compile(r"/issues/(?:bulk_edit|(?P<save>bulk_update))")
LOCK = re.compile(r"lock_versions\[([1-9][0-9]{0,18})\]")
CUSTOM = re.compile(r"issue\[custom_field_values\]\[([1-9][0-9]{0,18})\](?:\[\])?")


def _attributes(pairs, clear, saving):
    changes = []
    seen = set()
    for name, value in pairs:
        custom = CUSTOM.fullmatch(name)
        scalar = re.fullmatch(r"issue\[([a-z_]+)\]", name)
        if name == "notes":
            name = "issue[notes]"
        elif not custom and (not scalar or scalar[1] not in (*TARGET, *LABELS, "private_notes")):
            raise InvalidProjectQuery
        if not saving and (not scalar or scalar[1] not in TARGET):
            raise InvalidProjectQuery
        if name in seen and not name.endswith("[]"):
            raise InvalidProjectQuery
        seen.add(name)
        if name in clear:
            if value or not (custom or scalar and scalar[1] in CLEARABLE):
                raise InvalidProjectQuery
            value = "__none__" if custom else "none"
        if not value.strip():
            continue
        if custom and value == "__none__":
            value = ""
        elif scalar and value == "none":
            if scalar[1] not in CLEARABLE:
                raise InvalidProjectQuery
            value = ""
        changes.append((name, value))
    if clear - seen:
        raise InvalidProjectQuery
    attrs = _form(changes, "issue")
    for value in attrs.get("custom_field_values", {}).values():
        if isinstance(value, list) and (len(set(value)) != len(value) or "" in value and len(value) > 1):
            raise InvalidProjectQuery
    if "private_notes" in attrs and "notes" not in attrs:
        raise InvalidProjectQuery
    return attrs


def _parse(raw, saving, session):
    try:
        pairs = parse_qsl(raw.decode(), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=600, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    token = None
    ids, locks, changes, clear = set(), {}, [], set()
    options = {}
    for key, value in pairs:
        if key in ("copy", "copy_subtasks", "copy_attachments", "copy_watchers", "link_copy", "follow"):
            if key in options or value not in ("0", "1"):
                raise InvalidProjectQuery
            options[key] = value
        elif session and key == "authenticity_token":
            if token is not None:
                raise InvalidProjectQuery
            token = value
        elif key == "ids[]":
            iid = identifier(value)
            if iid in ids:
                raise InvalidProjectQuery
            ids.add(iid)
        elif match := LOCK.fullmatch(key):
            iid = identifier(match[1])
            if iid in locks or not re.fullmatch(r"[0-9]{1,19}", value):
                raise InvalidProjectQuery
            locks[iid] = int(value)
        elif key == "clear[]":
            if value in clear:
                raise InvalidProjectQuery
            clear.add(value)
        else:
            changes.append((key, value))
    if not 1 <= len(ids) <= 100 or ((session or saving or locks) and ids != locks.keys()):
        raise InvalidProjectQuery
    copying = options.pop("copy", None)
    if copying == "0" or options and (not copying or not saving):
        raise InvalidProjectQuery
    if session:
        session.check_form_token(bulk_action(locks, bool(copying), saving), token or "")
    return sorted(ids), locks, _attributes(changes, clear, saving), options if copying else None


def bulk_editor(path, route, method, credential, query, headers, body, *, host, language, allow_copy, allow_edit,
                session=None):
    saving = bool(route["save"])
    submit = method in ("POST", "PATCH")
    if submit:
        check_form_request(headers, host)
    if (submit and query) or (not submit and len(query) > 8192):
        raise InvalidProjectQuery
    ids, locks, attrs, options = _parse(body if submit else query, saving, session if submit else None)
    copying = options is not None
    if not (allow_copy if copying else allow_edit):
        raise ProjectUnavailable
    operation = WriteOperation.COPY_ISSUE if copying else WriteOperation.UPDATE_ISSUE
    with editor_snapshot(path, credential, session, operation if saving else None) as (db, caller):
        sources = [issue_source(db, caller, iid, copying=copying) for iid in ids]
        if not copying and not all(editable(access, issue) for _, access, issue in sources):
            raise ProjectUnavailable
        if locks and any(locks[row["id"]] != row["lock_version"] for _, _, row in sources):
            return WriteResponse(409)
        sources.sort(key=lambda s: (s[2]["root_id"] or 0, s[2]["lft"] or 0, s[2]["id"]))
        if copying:
            return bulk_copy(db, path, caller, sources, attrs, options, saving, language, session=session)
        if not saving or not attrs:
            return form(db, sources, attrs, empty=saving, session=session)

        # The write lock excludes other writers. Reload after earlier updates to include
        # parent rollups, duplicate closures and remaining board capacity in later edits.
        errors = {}
        projects = set()
        with FileChanges(path, None) as storage:
            for _, _, original in sources:
                iid = original["id"]
                project, access, issue = issue_source(db, caller, iid)
                if not editable(access, issue):
                    raise ProjectUnavailable
                changes = dict(attrs, lock_version=issue["lock_version"])
                result = apply_update(db, storage, caller, project, access, issue, changes,
                                      language, "json", editor=True, bulk=True)
                if result.status == 422:
                    errors[iid] = json.loads(result.body)["errors"]
                elif result.status != 204:
                    raise ValueError("Unexpected bulk update result")
                projects.add(project["id"])
        if errors:
            return failures(len(ids), errors)
        destination = f"/projects/{projects.pop()}/issues" if len(projects) == 1 else "/issues"
        return WriteResponse(302, location=destination.encode())
