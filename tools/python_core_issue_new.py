# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared draft defaults and transactional checks for new and copied issues."""

from datetime import UTC, datetime
import re

import python_core_issue_copy as copying
from python_core_content_writes import _authorize, _content_settings
from python_core_issue_fields import check_custom, custom_controls
from python_core_issue_form import check_attributes, controls, destination_choices, parent_value
from python_core_issue_policy import values_for, workflow
from python_core_issues import project_access
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, assignees
from python_core_text import like_literal
from python_core_time_policy import local_day
from python_core_users import principal_scope, principal_visible
from python_core_watchers import MAX_USERS
from python_core_writes import identifier
from python_tracker_xml_route import _text

CONTEXT = ("project_id", "tracker_id", "status_id")


def creation_settings(db):
    settings = _content_settings(db)
    settings.update(db.execute("""
        SELECT name,value FROM settings WHERE name IN ('default_issue_start_date_to_creation_date',
            'default_issue_due_date_offset','issue_group_assignment','issue_done_ratio','cross_project_subtasks',
            'parent_issue_dates','parent_issue_priority','parent_issue_done_ratio','link_copied_issue',
            'copy_attachments_on_issue_copy','cross_project_issue_relations')
    """))
    return settings


def source_current(source, lock):
    if not source:
        if lock is not None:
            raise InvalidProjectQuery
        return True
    if type(lock) not in (str, int) or not re.fullmatch("[0-9]{1,19}", str(lock)):
        raise InvalidProjectQuery
    return int(lock) == source["lock_version"]


def copy_options(db, source, settings, pid):
    options = {}
    if source:
        link_allowed = pid == source["project_id"] or settings.get("cross_project_issue_relations") == "1"
        if link_allowed and settings.get("link_copied_issue", "ask") == "ask":
            options["link_copy"] = "Link to original issue"
        if settings.get("copy_attachments_on_issue_copy", "ask") == "ask" and db.execute(
                "SELECT 1 FROM attachments WHERE container_type='Issue' AND container_id=?", (source["id"],)).fetchone():
            options["copy_attachments"] = "Copy attachments"
        if source["rgt"] > source["lft"] + 1:
            options["copy_subtasks"] = "Copy subtasks"
    return options


WATCHER_PAGE_SIZE = 20


def _members(db, caller, pid, *, ids=None, term="", page=1):
    visible, values = principal_scope(db, caller)
    where = ["u.status=1", "u.type IN ('User','Group')", f"({visible})",
             "EXISTS (SELECT 1 FROM members m WHERE m.project_id=? AND m.user_id=u.id)"]
    args = [*values, pid]
    if ids is not None:
        where.append("u.id IN (" + ",".join("?" for _ in ids) + ")")
        args.extend(ids)
    for word in term.split():
        where.append("(u.firstname LIKE ? ESCAPE '\\' OR u.lastname LIKE ? ESCAPE '\\')")
        args.extend(["%" + like_literal(word) + "%"] * 2)
    limit = MAX_USERS if ids is not None else WATCHER_PAGE_SIZE + 1
    return [row[0] for row in db.execute(f"""
        SELECT u.id FROM users u WHERE {" AND ".join(where)}
        ORDER BY u.id LIMIT ? OFFSET ?
    """, (*args, limit, (page - 1) * WATCHER_PAGE_SIZE)).fetchall()]


def _watcher_ids(db, access, pid, source, requested):
    """Revalidate carried and submitted choices independently of the current search page."""
    if not access.permits(pid, "add_issue_watchers"):
        raise ProjectUnavailable
    inherited = set(copying.watchers(db, source, access.caller)) if source else set()
    ids = {uid for uid in inherited if principal_visible(db, uid, access.caller)} | {access.uid}
    members = access.permits(pid, "view_members")
    extra = set(requested) - ids
    if extra and (not members or set(_members(db, access.caller, pid, ids=extra)) != extra):
        raise ProjectUnavailable
    return ids | extra, inherited, members


def watcher_choices(db, access, pid, source, params):
    searching = "watcher_q" in params
    if not searching and "watcher_ids" not in params and not access.permits(pid, "add_issue_watchers"):
        return {}, set(), None
    ids, inherited, members = _watcher_ids(db, access, pid, source, _retained(params))
    search = None
    if searching and not members:
        raise ProjectUnavailable
    if members:
        term = params.get("watcher_q", "").strip()
        page = params.get("watcher_page", "1")
        if len(term) > 100 or "\0" in term or not re.fullmatch("[1-9][0-9]{0,6}", page):
            raise InvalidProjectQuery
        rows = _members(db, access.caller, pid, term=term, page=int(page))
        more = len(rows) > WATCHER_PAGE_SIZE
        if searching or more:
            search = (term, int(page), more, len(rows[:WATCHER_PAGE_SIZE]))
        ids.update(rows[:WATCHER_PAGE_SIZE])
    names = assignees(db, ids)
    choices = {uid: names[uid]["name"] for uid in sorted(names, key=lambda k: (names[k]["name"].casefold(), k))}
    return choices, inherited, search


def _retained(params):
    if "watcher_ids" not in params:
        return ()
    values = params["watcher_ids"].split(",")
    if len(values) > MAX_USERS:
        raise InvalidProjectQuery
    return {identifier(value) for value in values}


def _custom(db, access, issue, source, rules, files):
    previous = project_access(db, caller=access.caller, project_id=source["project_id"]) if source else None
    return custom_controls(db, access, issue, previous, source, rules, creating=True, files=files)


def _issue(access, pid, tracker, status):
    return dict(id=None, project_id=pid, tracker_id=tracker["id"], status_id=status["id"],
                author_id=access.uid, assigned_to_id=None, previous_bits=tracker["fields_bits"] or 0)


def check_context(attrs, tracker, status):
    for key, row in (("tracker_id", tracker), ("status_id", status)):
        if not row or key in attrs and identifier(attrs[key]) != row["id"]:
            raise ProjectUnavailable


def check_creation(db, access, pid, attrs, tracker, status, rules, source, params, settings, files):
    """Reject invalid form fields before copy remapping or API filtering can discard them."""
    check_context(attrs, tracker, status)
    issue = _issue(access, pid, tracker, status)
    fields = controls(db, access, issue, files, False, requested=attrs, rules=rules, creating=True)
    submitted = {k: v for k, v in attrs.items() if k not in CONTEXT}
    if "watcher_user_ids" in submitted:
        ids = submitted.pop("watcher_user_ids")
        if not isinstance(ids, list) or len(ids) > MAX_USERS:
            raise InvalidProjectQuery
        requested = {identifier(uid) for uid in ids if uid != ""}
        _watcher_ids(db, access, pid, source, requested)
    check_attributes(fields, submitted)
    if "custom_field_values" in attrs:
        check_custom(_custom(db, access, issue, source, rules, files), attrs)
    # Bulk options are validated across the selection, including leaves without attachments.
    if "copy_from" not in params:
        return
    options = copy_options(db, source, settings, pid)
    for name in params.keys() & (copying.OPTIONS - {"copy_from"}):
        if name not in options or params[name] != "1":
            raise InvalidProjectQuery


def draft(db, caller, key, params, files):
    projects, by_project, access = destination_choices(db, caller)
    if not key:
        if not projects:
            raise ProjectUnavailable
        key = str(next(iter(projects)))
    project, _ = _authorize(db, caller, key, "issue_tracking", "add_issues")
    pid = project["id"]
    trackers = by_project.get(pid)
    if not trackers:
        raise ProjectUnavailable
    source = copying.sources(db, caller, params)[0] if "copy_from" in params else None
    if "lock_version" in params and not source_current(source, params["lock_version"]):
        return None
    choices = {k: params[k] for k in ("tracker_id", "status_id") if k in params}
    if source and source["tracker_id"] not in trackers:
        choices.setdefault("tracker_id", next(iter(trackers)))
    errors = []
    tracker, status, rules, statuses = workflow(db, access, pid, choices, errors, source=source)
    check_context(choices, tracker, status)
    if errors:
        raise ProjectUnavailable
    settings = creation_settings(db)
    copied = copying.inherited_fields(db, source, pid, tracker["id"], access, {}, settings, child=False) if source else None
    today = local_day(db, access.uid, datetime.now(UTC))
    issue = _issue(access, pid, tracker, status)
    # Required fields may be empty in a draft. The writer validates them before insertion.
    issue.update(values_for(db, project, access, {}, tracker, status, rules, today, settings, [], copied=copied))
    issue["lock_version"] = source["lock_version"] if source else None
    issue["parent_id"] = copied["parent_id"] if copied else None
    fields = controls(db, access, issue, files, False, rules=rules, creating=True)
    fields["project_id"] = projects
    fields["tracker_id"] = trackers
    if "status_id" in fields:
        fields["status_id"] = {row["id"]: _text(row["name"], required=True) for row in statuses}
    if "parent_issue_id" in fields:
        issue["parent_issue_id"] = parent_value(db, caller, issue, source or issue)
    custom = _custom(db, access, issue, source, rules, files)
    watchers, selected, search = watcher_choices(db, access, pid, source, params)
    fields["watcher_search"] = search
    fields["watchers"] = watchers
    fields["selected_watchers"] = selected
    fields["copy_options"] = copy_options(db, source, settings, pid)
    fields["copy_from"] = source["id"] if source else None
    return project, issue, fields, custom, {k: issue[k] for k in CONTEXT}
