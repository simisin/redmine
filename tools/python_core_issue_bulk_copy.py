# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared destination review and bounded tree copies for selected issues."""

from datetime import UTC, datetime

import python_core_issue_copy as copying
from python_catalog import MAX_ROWS
from python_core_content_writes import _authorize, _text_field
from python_core_issue_bulk_form import LABELS, failures, form
from python_core_issue_fields import custom_controls
from python_core_issue_form import controls, destination_choices
from python_core_issue_new import _issue, check_context, copy_options, creation_settings
from python_core_issue_policy import workflow
from python_core_issue_writes import Creation
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_storage import FileChanges
from python_core_writes import WriteResponse, identifier, validation_messages


def _required_destination(sources, attrs, projects, trackers):
    """Never silently switch to another project or tracker to obtain create permission."""
    if not projects:
        raise ProjectUnavailable
    pids = {identifier(attrs.get("project_id", p["id"])) for p, _, _ in sources}
    if not pids <= projects.keys():
        if "project_id" in attrs:
            raise ProjectUnavailable
        return {"project_id": projects}
    if "tracker_id" in attrs:
        if any(identifier(attrs["tracker_id"]) not in trackers[pid] for pid in pids):
            raise ProjectUnavailable
    elif any(row["tracker_id"] not in trackers[identifier(attrs.get("project_id", p["id"]))]
             for p, _, row in sources):
        common = set.intersection(*(set(trackers[pid]) for pid in pids))
        first = trackers[min(pids)]
        return {"project_id": projects, "tracker_id": {k: v for k, v in first.items() if k in common}}
    return {}


def _controls(db, sources, attrs, projects, trackers, access):
    for project, previous, source in sources:
        pid = identifier(attrs.get("project_id", project["id"]))
        errors = []
        tracker, status, rules, _ = workflow(db, access, pid, attrs, errors, source=source)
        check_context(attrs, tracker, status)
        if errors:
            raise ProjectUnavailable
        target = _issue(access, pid, tracker, status)
        fields = controls(db, access, target, False, False, requested=LABELS, rules=rules, creating=True)
        fields.pop("status_id", None)
        fields.update(project_id=projects, tracker_id=trackers[pid], notes=None)
        yield fields, custom_controls(db, access, target, previous, source, rules, creating=True)


def _options(db, sources, attrs, settings, access):
    choices = {}
    link = watchers = True
    for project, previous, issue in sources:
        pid = identifier(attrs.get("project_id", project["id"]))
        current = copy_options(db, issue, settings, pid)
        choices.update(current)
        link = link and "link_copy" in current
        watchers = (watchers and previous.permits(project["id"], "add_issue_watchers")
                    and access.permits(pid, "add_issue_watchers"))
    if not link:
        choices.pop("link_copy", None)
    if watchers and any(copying.watchers(db, row, access.caller) for _, _, row in sources):
        choices["copy_watchers"] = "Copy watchers"
    return choices


def _forest(db, sources, subtasks):
    # Snapshot every tree before the first insertion can change nested-set coordinates.
    forest, covered = [], set()
    for _, _, source in sources:
        if source["id"] in covered:
            continue
        tree = copying.source_tree(db, source, subtasks)
        covered.update(row["id"] for row in tree)
        if len(covered) > MAX_ROWS:
            raise InvalidProjectQuery
        forest.append(tree)
    return forest


def bulk_copy(db, path, caller, sources, attrs, options, saving, language, *, session=None):
    if "private_notes" in attrs or "status_id" in attrs:
        raise InvalidProjectQuery
    projects, trackers, access = destination_choices(db, caller)
    required = _required_destination(sources, attrs, projects, trackers)
    if required:
        if saving:
            raise ProjectUnavailable
        return form(db, sources, attrs, copy_fields=[(required, {})], review_only=True, session=session)
    settings = creation_settings(db)
    choices = _options(db, sources, attrs, settings, access)
    if not saving:
        fields = _controls(db, sources, attrs, projects, trackers, access)
        return form(db, sources, attrs, copy_fields=fields, options=choices, session=session)

    enabled = {key for key, value in options.items() if value == "1"}
    if enabled - choices.keys() - {"follow"}:
        raise InvalidProjectQuery
    notes = _text_field(attrs.pop("notes", ""))
    forest = _forest(db, sources, "copy_subtasks" in enabled)
    destinations = {}
    for tree in forest:
        pid = identifier(attrs.get("project_id", tree[0]["project_id"]))
        if pid not in destinations:
            destinations[pid], _ = _authorize(db, caller, str(pid), "issue_tracking", "add_issues")
    errors, saved = {}, {}
    now = datetime.now(UTC)
    with FileChanges(path, None) as storage:
        for tree in forest:
            source = tree[0]
            pid = identifier(attrs.get("project_id", source["project_id"]))
            params = {key: "1" for key in enabled & copying.OPTIONS}
            if "copy_watchers" in enabled:
                params["project_id"] = str(pid)
            creation = Creation(db, storage, destinations[pid], access, access.roles[pid], settings, params,
                                now, editor=True)
            invalid = []
            created = creation.save_tree(tree, attrs.copy(), invalid, notes=notes)
            if invalid:
                errors[source["id"]] = validation_messages(db, access.uid, language, invalid)
                continue
            creation.notify(created)
            saved[created[0].id] = pid
    if errors:
        return failures(len(forest), errors, copying=True)
    if "follow" in enabled and len(saved) == 1:
        return WriteResponse(302, location=f"/issues/{next(iter(saved))}".encode())
    targets = set(saved.values()) if "follow" in enabled else {p["id"] for p, _, _ in sources}
    destination = f"/projects/{targets.pop()}/issues" if len(targets) == 1 else "/issues"
    return WriteResponse(302, location=destination.encode())
