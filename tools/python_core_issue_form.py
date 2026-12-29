# SPDX-License-Identifier: GPL-2.0-or-later
"""Issue form permissions shared by draft reads and transactional submissions."""

from python_catalog import MAX_ROWS, MAX_VALUES
from python_core_issue_includes import _allowed_statuses, _rows, workflow_roles
from python_core_issue_moves import allowed, editable
from python_core_issue_policy import CORE_FIELDS, _rules
from python_core_issue_tree import _valid_project, _visible, protect_derived_fields
from python_core_issues import access_for_projects
from python_core_projects import (
    VERSION_SHARING, InvalidProjectQuery, ProjectUnavailable, assignees, project_visibility, tracker_ids,
)
from python_core_time_policy import activities
from python_core_time_writes import _loggable
from python_core_writes import identifier
from python_tracker_xml_route import _text
from python_trackers_route import _id


def can_edit(access, issue):
    return editable(access, issue) or allowed(access, issue, "add_issue_notes")


def parent_value(db, caller, issue, source):
    if not issue["parent_id"]:
        return ""
    parent = db.execute("SELECT id,project_id FROM issues WHERE id=?", (issue["parent_id"],)).fetchone()
    if not parent or not _visible(db, caller, parent):
        return ""
    if source["project_id"] != issue["project_id"]:
        setting = db.execute("SELECT value FROM settings WHERE name='cross_project_subtasks'").fetchone()
        if not _valid_project(db, issue["project_id"], parent["project_id"], setting[0] if setting else "tree"):
            return ""
    return str(_id(parent["id"]))


def transfer_choices(db, access, source, target, fields, rules):
    if not editable(access, source) or not (access.admin or access.caller.permits_scope("add_issues")):
        return
    pid = source["project_id"]
    origin = _rules(db, workflow_roles(db, access, pid), source["tracker_id"], source["status_id"])
    projects, choices, available = destination_choices(db, access.caller, target=target, current=pid)
    trackers = choices.get(target["project_id"])
    if origin.get("project_id") != "readonly" and len(projects) > 1:
        fields["project_id"] = projects
    if trackers and editable(available, target) and rules.get("tracker_id") != "readonly":
        fields["tracker_id"] = trackers


def destination_choices(db, caller, *, target=None, current=None):
    """Collect visible issue projects and scoped trackers in tree order."""
    projects, trackers = {}, {}
    visible, args = project_visibility("p", caller, None)
    rows = _rows(db, f"""
        SELECT p.id,p.name,t.id,t.name FROM projects p JOIN projects_trackers pt ON pt.project_id=p.id
        JOIN trackers t ON t.id=pt.tracker_id WHERE p.status=1 AND {visible}
        AND EXISTS (SELECT 1 FROM enabled_modules m WHERE m.project_id=p.id AND m.name='issue_tracking')
        ORDER BY p.lft,p.id,t.position,t.id
    """, args, MAX_VALUES)
    ids = {row[0] for row in rows}
    available = access_for_projects(db, sorted(ids), caller, issue_projects=ids, time_projects=set())
    for project, name, tid, tracker in rows:
        candidate = {"project_id": project, "tracker_id": tid}
        add = allowed(available, candidate, "add_issues")
        if project == current or add:
            projects[_id(project)] = _text(name, required=True)
        if add or (target and project == target["project_id"] and tid == target["tracker_id"]):
            trackers.setdefault(project, {})[_id(tid)] = _text(tracker, required=True)
    return projects, trackers, available


class AssigneeChoices(dict):
    """Keep a unique set for submission checks and ordered sections for display."""

    def __init__(self, sections):
        self.sections = [(label, items) for label, items in sections if items]
        super().__init__((uid, name) for _, items in self.sections for uid, name in items.items())


def _assignees(db, access, issue, settings, *, lookup=False):
    groups = settings.get("issue_group_assignment") == "1"
    pid = issue["project_id"]
    # Redmine marks view_members public. Keep form listings restricted to explicit grants.
    members = access.caller.permits_scope("view_members") if lookup else access.permits(pid, "view_members")
    rows = _rows(db, """
        SELECT DISTINCT u.id, r.settings, u.type FROM members m JOIN users u ON u.id=m.user_id
        JOIN member_roles mr ON mr.member_id=m.id JOIN roles r ON r.id=mr.role_id
        WHERE m.project_id=? AND u.status=1 AND (u.type='User' OR (u.type='Group' AND ?))
          AND r.assignable=TRUE AND (? OR u.id=?)
    """, (pid, groups, members, access.uid))
    trackers = {settings: tracker_ids(settings) for settings in {row[1] for row in rows}}
    ids = {uid for uid, rules, _ in rows
           if trackers[rules] is None or issue["tracker_id"] in trackers[rules]}
    group_ids = {uid for uid, _, kind in rows if kind == "Group" and uid in ids}
    if db.execute("SELECT 1 FROM users WHERE id=? AND type='User' AND status=1", (issue["author_id"],)).fetchone():
        ids.add(issue["author_id"])
    if issue["assigned_to_id"]:
        ids.add(issue["assigned_to_id"])
    names = assignees(db, ids)
    ordered = {key: names[key]["name"] for key in sorted(names, key=lambda k: (names[k]["name"].casefold(), k))}
    if not group_ids or not members:
        return ordered
    users = {key: label for key, label in ordered.items() if key not in group_ids}
    teams = {key: label for key, label in ordered.items() if key in group_ids}
    style = settings.get("assignee_dropdown_display_format")
    if style == "users_by_group":
        sections = [("Groups", teams)]
        grouped = set()
        memberships = {gid: set() for gid in teams}
        marks = ",".join("?" for _ in teams)
        for gid, uid in _rows(db, f"SELECT group_id,user_id FROM groups_users WHERE group_id IN ({marks})",
                              tuple(teams), MAX_VALUES):
            if uid in users:
                memberships[gid].add(uid)
                grouped.add(uid)
        for gid, title in teams.items():
            sections.append((title, {uid: label for uid, label in users.items() if uid in memberships[gid]}))
        sections.append(("Users", {uid: label for uid, label in users.items() if uid not in grouped}))
        return AssigneeChoices(sections)
    sections = [("Users", users), ("Groups", teams)]
    return AssigneeChoices(reversed(sections) if style == "groups_then_users" else sections)


def _options(rows):
    return {_id(key): _text(name, required=True) for key, name in rows}


def _choices(db, access, issue, fields, settings, lookup):
    pid = issue["project_id"]
    if "status_id" in fields and issue["id"] is not None:
        item = {"id": issue["id"], "project": {"id": pid}}
        _allowed_statuses(db, access, item, tracker=issue["tracker_id"], initial=issue["status_id"])
        fields["status_id"] = {s["id"]: s["name"] for s in item["allowed_statuses"]}
    if "priority_id" in fields:
        fields["priority_id"] = _options(_rows(db, """
            SELECT id,name FROM enumerations WHERE type='IssuePriority' AND active=TRUE ORDER BY position,id
        """, ()))
    if "category_id" in fields:
        fields["category_id"] = _options(_rows(db, """
            SELECT id,name FROM issue_categories WHERE project_id=? ORDER BY name,id
        """, (pid,)))
    if "fixed_version_id" in fields:
        visible, args = project_visibility("owner", access.caller)
        fields["fixed_version_id"] = _options(_rows(db, f"""
            SELECT v.id,v.name FROM versions v JOIN projects owner ON owner.id=v.project_id
            JOIN projects target ON target.id=? WHERE v.status='open' AND owner.status IN (1,5)
            AND (owner.id=target.id OR {visible})
        """ + VERSION_SHARING + " ORDER BY v.effective_date,v.name,v.id", (pid, *args)))
    if "assigned_to_id" in fields:
        fields["assigned_to_id"] = _assignees(db, access, issue, settings, lookup=lookup)


def controls(db, access, issue, files, allow_time, *, requested=None, rules=None, creating=False, lookup=False):
    """A value of None denotes a scalar field. Mappings contain admissible choices."""
    pid = issue["project_id"]
    fields = {}
    if creating or editable(access, issue):
        if rules is None:
            rules = _rules(db, workflow_roles(db, access, pid), issue["tracker_id"], issue["status_id"])
        settings = dict(db.execute("""
            SELECT name,value FROM settings WHERE name IN
                ('issue_group_assignment','assignee_dropdown_display_format','issue_done_ratio','parent_issue_dates','parent_issue_priority',
                 'parent_issue_done_ratio')
        """))
        fields = {name: None for bit, name in enumerate(CORE_FIELDS)
                  if not (issue["previous_bits"] & (1 << bit))}
        if not access.permits(pid, "manage_subtasks"):
            fields.pop("parent_issue_id", None)
        fields.update(subject=None, status_id=None)
        if access.permits(pid, "set_issues_private") or (
                issue["author_id"] == access.uid and access.permits(pid, "set_own_issues_private")):
            fields["is_private"] = None
        if settings.get("issue_done_ratio") == "issue_status":
            fields.pop("done_ratio", None)
        if not creating:
            protect_derived_fields(fields, issue, settings)
        for name, rule in rules.items():
            if rule == "readonly":
                fields.pop(name, None)
        if requested is not None:
            fields = {key: value for key, value in fields.items() if key in requested}
        _choices(db, access, issue, fields, settings, lookup)
        if files and not creating and (requested is None or "deleted_attachment_ids" in requested):
            fields["deleted_attachment_ids"] = _options(_rows(db, """
                SELECT id,filename FROM attachments WHERE container_type='Issue' AND container_id=?
                ORDER BY created_on,id
            """, (issue["id"],)))
    if not creating and allowed(access, issue, "add_issue_notes"):
        fields["notes"] = None
        if access.permits(pid, "set_notes_private"):
            fields["private_notes"] = None
    if files and (creating or can_edit(access, issue)):
        fields["uploads"] = None
    if allow_time and _loggable(db, access, pid):
        ids = activities(db, pid)
        if ids:
            marks = ",".join("?" for _ in ids)
            fields["time_entry"] = _options(_rows(db, f"""
                SELECT id,name FROM enumerations WHERE id IN ({marks}) ORDER BY position,id
            """, tuple(ids)))
    return fields


def check_submission(db, access, issue, attrs, time, files, allow_time, rules):
    """An editor must never report success after dropping an unauthorized change."""
    fields = controls(db, access, issue, files, allow_time and bool(time), requested=attrs, rules=rules)
    check_attributes(fields, attrs)
    if time:
        if "time_entry" not in fields:
            raise ProjectUnavailable
        if time.keys() - {"hours", "activity_id", "comments"}:
            raise InvalidProjectQuery
        if "activity_id" in time and identifier(time["activity_id"]) not in fields["time_entry"]:
            raise ProjectUnavailable


def check_attributes(fields, attrs):
    attachment_count = 0
    for key, value in attrs.items():
        if key in ("lock_version", "custom_field_values"):
            continue
        if key == "time_entry" or key not in fields:
            raise ProjectUnavailable
        if key in ("uploads", "deleted_attachment_ids"):
            if not isinstance(value, list) or not value:
                raise InvalidProjectQuery
            attachment_count += len(value)
            if attachment_count > MAX_ROWS:
                raise InvalidProjectQuery
            if key == "deleted_attachment_ids" and any(identifier(aid) not in fields[key] for aid in value):
                raise ProjectUnavailable
        elif fields[key] is not None:
            if value == "" and key not in ("status_id", "priority_id"):
                continue
            if identifier(value) not in fields[key]:
                raise ProjectUnavailable
        elif key in ("is_private", "private_notes"):
            if type(value) is not bool and value not in ("0", "1"):
                raise InvalidProjectQuery
        elif key in ("done_ratio", "parent_issue_id") and type(value) is int:
            continue
        elif key == "estimated_hours" and type(value) in (int, float):
            continue
        elif not isinstance(value, str):
            raise InvalidProjectQuery
