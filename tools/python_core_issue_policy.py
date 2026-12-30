# SPDX-License-Identifier: GPL-2.0-or-later
"""Redmine tracker, workflow and field decisions for issue writes."""

from collections import defaultdict
from datetime import timedelta
import re

from python_core_content_writes import _text_field
from python_core_issue_includes import _rows, workflow_roles
from python_core_issues import _marks
from python_core_projects import VERSION_SHARING, InvalidProjectQuery, permissions_for, tracker_ids
from python_core_time_policy import duration, spent_date
from python_core_writes import FieldError, identifier

# Tracker::CORE_FIELDS uses each index as a persistent bit position.
CORE_FIELDS = ("assigned_to_id", "category_id", "fixed_version_id", "parent_issue_id",
               "start_date", "due_date", "estimated_hours", "done_ratio", "description", "priority_id")


def board_slots(db, pid, status):
    row = db.execute("""
        SELECT maximum_issues FROM issue_board_limits WHERE project_id=? AND issue_status_id=?
    """, (pid, status)).fetchone()
    if not row:
        return float("inf")
    if type(row[0]) is not int or not 1 <= row[0] <= 10000:
        raise ValueError("Invalid board limit")
    # The write transaction serializes capacity checks. Private issues consume capacity as well.
    occupied = db.execute("""
        SELECT count(*) FROM (SELECT id FROM issues WHERE project_id=? AND status_id=? LIMIT ?) occupied
    """, (pid, status, row[0] + 1)).fetchone()[0]
    return row[0] - occupied


def _optional(value):
    return None if value in (None, "") else identifier(value)


def _creation_trackers(db, access, pid):
    grants = [tracker_ids(role["settings"], "add_issues") for role in access.roles[pid]
              if "add_issues" in permissions_for([role])]
    rows = _rows(db, """
        SELECT t.* FROM trackers t JOIN projects_trackers pt ON pt.tracker_id=t.id
        WHERE pt.project_id=? ORDER BY t.position,t.id
    """, (pid,))
    allowed = {t["id"]: t for t in rows if access.admin or any(g is None or t["id"] in g for g in grants)}
    return rows, allowed


def _tracker(db, access, pid, requested, inherited, errors):
    rows, allowed = _creation_trackers(db, access, pid)
    selection = allowed.get(_optional(requested))
    if selection or not inherited:
        return selection or next(iter(allowed.values()), None)
    candidate = next((t for t in rows if t["id"] == inherited), rows[0] if rows else None)
    if candidate and candidate["id"] not in allowed:
        errors.append(FieldError("tracker", "invalid"))
    return candidate


def _rules(db, roles, tracker, status):
    rules = defaultdict(dict)
    for row in _rows(db, f"""
        SELECT field_name,role_id,rule FROM workflows WHERE type='WorkflowPermission'
        AND tracker_id=? AND old_status_id=? AND role_id IN ({_marks(roles)})
    """, (tracker, status, *roles)):
        if row["rule"] not in ("required", "readonly"):
            raise ValueError("Unknown workflow permission")
        rules[row["field_name"]][row["role_id"]] = row["rule"]
    if rules:
        visible = defaultdict(set)
        for field, role in _rows(db, """
            SELECT f.id,r.role_id FROM custom_fields f JOIN custom_fields_roles r ON r.custom_field_id=f.id
            WHERE f.type='IssueCustomField' AND f.visible=FALSE
        """, ()):
            visible[str(field)].add(role)
        for field, permitted in visible.items():
            for role in roles - permitted:
                rules[field][role] = "readonly"
    return {field: "required" if "required" in grants.values() else "readonly"
            for field, grants in rules.items() if grants.keys() == roles}


def initial_statuses(db, tracker, role_ids, *, child=False):
    # The reporter is the author. Assignment happens after the initial transition.
    choices = [] if child else _rows(db, f"""
        SELECT DISTINCT s.* FROM issue_statuses s JOIN workflows w ON w.new_status_id=s.id
        WHERE w.type='WorkflowTransition' AND w.tracker_id=? AND w.old_status_id=0
        AND (w.author=TRUE OR w.assignee=FALSE) AND w.role_id IN ({_marks(role_ids)}) ORDER BY s.position,s.id
    """, (tracker["id"], *role_ids))
    default = tracker["default_status_id"]
    if not choices:
        choices = _rows(db, "SELECT * FROM issue_statuses WHERE id=?", (default,))
    return choices


def workflow(db, access, pid, attrs, errors, *, source=None, child=False):
    tracker = _tracker(db, access, pid, attrs.get("tracker_id"), source and source["tracker_id"], errors)
    if not tracker:
        return None, None, {}, []
    return _initial_workflow(db, tracker, workflow_roles(db, access, pid), attrs, child)


def _initial_workflow(db, tracker, role_ids, attrs, child=False):
    choices = initial_statuses(db, tracker, role_ids, child=child)
    if not choices:
        return tracker, None, {}, []
    default = tracker["default_status_id"]
    allowed = {s["id"]: s for s in choices}
    status = allowed.get(_optional(attrs.get("status_id")), allowed.get(default, choices[0]))
    return tracker, status, _rules(db, role_ids, tracker["id"], status["id"]), choices


def version_issue_tracker(db, access, pid):
    """Find the first permitted tracker whose initial draft accepts a target version."""
    if not access.permits(pid, "add_issues"):
        return None
    _, trackers = _creation_trackers(db, access, pid)
    roles = workflow_roles(db, access, pid)
    disabled = 1 << CORE_FIELDS.index("fixed_version_id")
    for tracker in trackers.values():
        if (tracker["fields_bits"] or 0) & disabled:
            continue
        _, status, rules, _ = _initial_workflow(db, tracker, roles, {})
        if status and rules.get("fixed_version_id") != "readonly":
            return tracker["id"]
    return None


def _assignable(db, pid, tracker, user, author, groups):
    if user == author:
        return db.execute("SELECT 1 FROM users WHERE id=? AND type='User' AND status=1", (user,)).fetchone() is not None
    rows = _rows(db, """
        SELECT r.settings FROM users u JOIN members m ON m.user_id=u.id
        JOIN member_roles mr ON mr.member_id=m.id JOIN roles r ON r.id=mr.role_id
        WHERE u.id=? AND u.status=1 AND (u.type='User' OR (u.type='Group' AND ?))
        AND m.project_id=? AND r.assignable=TRUE
    """, (user, groups, pid))
    return any(ids is None or tracker in ids for ids in (tracker_ids(row[0]) for row in rows))


def _version(db, pid, vid=None):
    return db.execute("""
        SELECT v.id FROM versions v JOIN projects owner ON owner.id=v.project_id
        JOIN projects target ON target.id=? WHERE v.status='open' AND (v.id=? OR ? IS NULL)
        AND (owner.id=target.id OR owner.status<>9)
    """ + VERSION_SHARING + " LIMIT 1", (pid, vid, vid)).fetchone()


def _assignment(db, project, tracker, uid, attrs, settings, errors, current):
    pid = project["id"]
    category = _optional(attrs.get("category_id"))
    row = db.execute("SELECT assigned_to_id FROM issue_categories WHERE id=? AND project_id=?",
                     (category, pid)).fetchone()
    if category and not row:
        errors.append(FieldError("category", "inclusion"))
    default = project["default_version_id"]
    version = _optional(attrs.get("fixed_version_id", default))
    if version and (not current or version != current["fixed_version_id"]) and not _version(db, pid, version):
        if "fixed_version_id" in attrs:
            errors.append(FieldError("fixed_version", "inclusion"))
        version = None
    assignee = attrs.get("assigned_to_id")
    assigned = uid if assignee == "me" else _optional(assignee)
    groups = settings.get("issue_group_assignment") == "1"
    author = current["author_id"] if current else uid
    if (assigned and (not current or assigned != current["assigned_to_id"])
            and not _assignable(db, pid, tracker, assigned, author, groups)):
        errors.append(FieldError("assigned_to", "invalid"))
    if not assigned and current is None:
        for candidate in (row and row[0], project["default_assigned_to_id"]):
            if candidate and _assignable(db, pid, tracker, candidate, uid, groups):
                assigned = candidate
                break
    return dict(assigned_to_id=assigned, category_id=category, fixed_version_id=version)


def _dates(attrs, settings, today, errors, current):
    start = today if settings.get("default_issue_start_date_to_creation_date") == "1" else None
    offset = (settings.get("default_issue_due_date_offset") or "").strip()
    due = today + timedelta(days=int(offset)) if re.fullmatch(r"[+]?[0-9]{1,7}", offset) else None
    dates = dict(start_date=start, due_date=due)
    for key in dates:
        if key not in attrs:
            continue
        invalid = []
        dates[key] = spent_date(attrs[key], invalid)
        if invalid:
            errors.append(FieldError(key, "not_a_date"))
    changed = not current or any(str(dates[name]) != str(current[name]) for name in dates)
    if changed and all(dates.values()) and dates["due_date"] < dates["start_date"]:
        errors.append(FieldError("due_date", "greater_than_start_date"))
    return {k: v.isoformat() if v else None for k, v in dates.items()}


def flag_value(flag):
    if type(flag) not in (str, bool, int) and flag is not None:
        raise InvalidProjectQuery
    return flag is not None and str(flag).lower() not in ("false", "0", "f", "off", "")


def values_for(db, project, access, attrs, tracker, status, rules, today, settings, errors, *,
               current=None, copied=None, child=False):
    pid = project["id"]
    bits = tracker["fields_bits"] or 0
    disabled = {name for i, name in enumerate(CORE_FIELDS) if bits & (1 << i)}
    attrs = {k: v for k, v in attrs.items() if k not in disabled and rules.get(k) != "readonly"}
    if current:
        # A partial edit inherits stored values, including fields the actor cannot edit.
        existing = {field: current[field] for field in CORE_FIELDS if field != "parent_issue_id" and field not in disabled}
        attrs = {**existing, "subject": current["subject"], **attrs}
    if copied:
        inherited = {k: copied[k] for k in (*CORE_FIELDS, "subject") if k != "parent_issue_id" and k not in disabled}
        if not child:
            for key in ("start_date", "due_date", "fixed_version_id"):
                if not inherited.get(key):
                    inherited.pop(key, None)
        attrs = {**inherited, **attrs}
    subject = _text_field(attrs.get("subject"))
    if not subject or not subject.strip():
        errors.append(FieldError("subject", "blank"))
    if subject and len(subject) > 255:
        errors.append(FieldError("subject", "too_long", 255))
    description = attrs.get("description")
    if current is None or description != current["description"]:
        description = _text_field(description)
    if description and (not current or description != current["description"]):
        description = re.sub(r"\r\n?|\n", "\r\n", description)
    private = current["is_private"] if current else tracker["private_by_default"]
    if copied:
        private = copied["is_private"]
    own = not current or current["author_id"] == access.uid
    if rules.get("is_private") != "readonly" and (
        access.permits(pid, "set_issues_private") or own and access.permits(pid, "set_own_issues_private")
    ):
        if copied and not child and tracker["private_by_default"]:
            private = True
        private = attrs.get("is_private", private)
    elif not current and not copied:
        private = False
    priority = _optional(attrs.get("priority_id"))
    row = db.execute("""
        SELECT id FROM enumerations WHERE type='IssuePriority' AND
        ((? IS NULL AND (is_default=TRUE OR active=TRUE)) OR id=?) ORDER BY is_default DESC,position,id LIMIT 1
    """, (priority, priority)).fetchone()
    if not row:
        errors.append(FieldError("priority", "blank"))
    ratio = str(attrs.get("done_ratio") or 0)
    if not re.fullmatch("[0-9]{1,3}", ratio) or int(ratio) > 100:
        errors.append(FieldError("done_ratio", "inclusion"))
        ratio = "0"
    if settings.get("issue_done_ratio") == "issue_status" and status["default_done_ratio"] is not None:
        ratio = status["default_done_ratio"]
    invalid = []
    hours = duration(attrs.get("estimated_hours"), invalid)
    if invalid or hours is not None and hours < 0:
        errors.append(FieldError("estimated_hours", "invalid"))
    values = dict(subject=subject, description=description, is_private=flag_value(private), priority_id=row and row[0],
                  done_ratio=int(ratio), estimated_hours=hours)
    values.update(_dates(attrs, settings, today, errors, current))
    values.update(_assignment(db, project, tracker["id"], access.uid, attrs, settings, errors, current))
    for field in disabled - {"priority_id", "done_ratio", "parent_issue_id"}:
        values[field] = None
    for field, rule in rules.items():
        if rule != "required" or field in disabled or field not in values:
            continue
        if field == "category_id" and not db.execute("SELECT 1 FROM issue_categories WHERE project_id=?", (pid,)).fetchone():
            continue
        if field == "fixed_version_id" and not _version(db, pid):
            continue
        if values[field] is None or not str(values[field]).strip():
            errors.append(FieldError(field.removesuffix("_id"), "blank"))
    return values
