# SPDX-License-Identifier: GPL-2.0-or-later
"""Role grants and tracker constraints on a plugin-free Redmine database."""

import re
from collections import defaultdict

from python_catalog import MAX_ROWS
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, tracker_settings
from python_core_workflow_writes import MAX_RULES
from python_core_writes import identifier, unique_fields

# Maximum built-in number allowed by Role#setable_permissions. Public grants are implicit.
MEMBER, NON_MEMBER, ANONYMOUS = range(3)
MODULES = {
    "": {
        "add_project": NON_MEMBER,
        "edit_project": MEMBER,
        "close_project": MEMBER,
        "delete_project": MEMBER,
        "select_project_publicity": MEMBER,
        "select_project_modules": MEMBER,
        "manage_members": MEMBER,
        "manage_versions": MEMBER,
        "add_subprojects": MEMBER,
        "manage_public_queries": MEMBER,
        "save_queries": NON_MEMBER,
        "use_webhooks": MEMBER,
    },
    "issue_tracking": {
        "view_issues": ANONYMOUS,
        "add_issues": ANONYMOUS,
        "edit_issues": ANONYMOUS,
        "edit_own_issues": ANONYMOUS,
        "copy_issues": ANONYMOUS,
        "manage_issue_relations": ANONYMOUS,
        "manage_subtasks": ANONYMOUS,
        "set_issues_private": ANONYMOUS,
        "set_own_issues_private": NON_MEMBER,
        "add_issue_notes": ANONYMOUS,
        "edit_issue_notes": NON_MEMBER,
        "edit_own_issue_notes": NON_MEMBER,
        "view_private_notes": MEMBER,
        "set_notes_private": MEMBER,
        "delete_issues": MEMBER,
        "view_issue_watchers": ANONYMOUS,
        "add_issue_watchers": ANONYMOUS,
        "delete_issue_watchers": ANONYMOUS,
        "import_issues": ANONYMOUS,
        "manage_categories": MEMBER,
    },
    "time_tracking": {
        "view_time_entries": ANONYMOUS,
        "log_time": NON_MEMBER,
        "edit_time_entries": MEMBER,
        "edit_own_time_entries": NON_MEMBER,
        "manage_project_activities": MEMBER,
        "log_time_for_other_users": ANONYMOUS,
        "import_time_entries": ANONYMOUS,
    },
    "news": {
        "view_news": ANONYMOUS,
        "manage_news": MEMBER,
        "comment_news": ANONYMOUS,
    },
    "documents": {
        "view_documents": ANONYMOUS,
        "add_documents": NON_MEMBER,
        "edit_documents": NON_MEMBER,
        "delete_documents": NON_MEMBER,
    },
    "files": {
        "view_files": ANONYMOUS,
        "manage_files": NON_MEMBER,
    },
    "wiki": {
        "view_wiki_pages": ANONYMOUS,
        "view_wiki_edits": ANONYMOUS,
        "export_wiki_pages": ANONYMOUS,
        "edit_wiki_pages": ANONYMOUS,
        "rename_wiki_pages": MEMBER,
        "delete_wiki_pages": MEMBER,
        "delete_wiki_pages_attachments": ANONYMOUS,
        "view_wiki_page_watchers": ANONYMOUS,
        "add_wiki_page_watchers": ANONYMOUS,
        "delete_wiki_page_watchers": ANONYMOUS,
        "protect_wiki_pages": MEMBER,
        "manage_wiki": MEMBER,
    },
    "repository": {
        "view_changesets": ANONYMOUS,
        "browse_repository": ANONYMOUS,
        "commit_access": ANONYMOUS,
        "manage_related_issues": ANONYMOUS,
        "manage_repository": MEMBER,
    },
    "boards": {
        "view_messages": ANONYMOUS,
        "add_messages": ANONYMOUS,
        "edit_messages": MEMBER,
        "edit_own_messages": NON_MEMBER,
        "delete_messages": MEMBER,
        "delete_own_messages": NON_MEMBER,
        "view_message_watchers": ANONYMOUS,
        "add_message_watchers": ANONYMOUS,
        "delete_message_watchers": ANONYMOUS,
        "manage_boards": MEMBER,
    },
    "calendar": {
        "view_calendar": ANONYMOUS,
    },
    "gantt": {
        "view_gantt": ANONYMOUS,
    },
}
LIMITS = {name: maximum for module in MODULES.values() for name, maximum in module.items()}
TRACKED = ("view_issues", "add_issues", "edit_issues", "add_issue_notes", "delete_issues")
VISIBILITY = {
    "issues_visibility": {"default": "All non-private issues", "all": "All issues", "own": "Own issues"},
    "time_entries_visibility": {"all": "All time entries", "own": "Own time entries"},
    "users_visibility": {"members_of_visible_projects": "Members of visible projects", "all": "All active users"},
}
DEFAULTS = dict(name="", builtin=MEMBER, assignable=True, permissions=None, settings=None, all_roles_managed=True,
                default_time_entry_activity_id=None, **{key: next(iter(values)) for key, values in VISIBILITY.items()})


def _permissions(builtin, values):
    names = list(dict.fromkeys(v for v in values if v))
    if any(LIMITS.get(name, -1) < builtin for name in names):
        raise ProjectUnavailable
    return "---\n" + "".join(f"- :{name}\n" for name in names) if names else "--- []\n"


def matrix_changes(roles, pairs):
    changes = defaultdict(list)
    for key, value in pairs:
        match = re.fullmatch(r"permissions\[([1-9][0-9]{0,18})\]\[\]", key)
        if not match or identifier(match[1]) not in roles:
            raise InvalidProjectQuery
        changes[int(match[1])].append(value)
    if not changes:
        raise InvalidProjectQuery
    return changes


def update_matrix(db, roles, changes):
    updates = [(_permissions(roles[rid]["builtin"], values), rid) for rid, values in changes.items()]
    db.executemany("UPDATE roles SET permissions=? WHERE id=?", updates)


def _settings(role, flags, ids, trackers):
    previous, selected = tracker_settings(role["settings"])
    if flags.keys() != ids.keys():
        raise InvalidProjectQuery
    for name, flag in flags.items():
        if name not in TRACKED or LIMITS[name] < role["builtin"] or flag not in ("0", "1"):
            raise ProjectUnavailable
        chosen = {identifier(v) for v in ids[name] if v}
        if chosen - trackers.keys():
            raise ProjectUnavailable
        previous[name] = flag
        selected[name] = chosen
    lines = ["---", "permissions_all_trackers:"]
    lines.extend(f"  {name}: '{flag}'" for name, flag in previous.items())
    lines.append("permissions_tracker_ids:")
    for name, values in selected.items():
        lines.append(f"  {name}:" + ("" if values else " []"))
        lines.extend(f"  - '{value}'" for value in sorted(values))
    encoded = "\n".join(lines) + "\n"
    tracker_settings(encoded)
    return encoded


def _attributes(role, roles, trackers, activities, pairs):
    fields, arrays, flags, ids = [], defaultdict(list), [], defaultdict(list)
    for key, value in pairs:
        if match := re.fullmatch(r"role\[([a-z_]+)\]", key):
            fields.append((match[1], value))
        elif match := re.fullmatch(r"role\[(permissions|managed_role_ids)\]\[\]", key):
            arrays[match[1]].append(value)
        elif match := re.fullmatch(r"role\[permissions_all_trackers\]\[([a-z_]+)\]", key):
            flags.append((match[1], value))
        elif match := re.fullmatch(r"role\[permissions_tracker_ids\]\[([a-z_]+)\]\[\]", key):
            ids[match[1]].append(value)
        else:
            raise InvalidProjectQuery
    attrs = unique_fields(fields)
    allowed = {"users_visibility"}
    if role["builtin"] != ANONYMOUS:
        allowed.update((*VISIBILITY, "default_time_entry_activity_id"))
    if role["builtin"] == MEMBER:
        allowed.update(("name", "assignable", "position", "all_roles_managed"))
    if attrs.keys() - allowed or not (attrs or arrays or flags or ids):
        raise InvalidProjectQuery
    for key in ("assignable", "all_roles_managed"):
        if key in attrs:
            if attrs[key] not in ("1", "0"):
                raise InvalidProjectQuery
            attrs[key] = attrs[key] == "1"
    for key, choices in VISIBILITY.items():
        if key in attrs and attrs[key] not in choices:
            raise InvalidProjectQuery
    activity = "default_time_entry_activity_id"
    if activity in attrs:
        value = identifier(attrs[activity]) if attrs[activity] else None
        if value and value not in activities and value != role[activity]:
            raise ProjectUnavailable
        attrs[activity] = value
    if "permissions" in arrays:
        attrs["permissions"] = _permissions(role["builtin"], arrays["permissions"])
    if ids or flags:
        attrs["settings"] = _settings(role, unique_fields(flags), ids, trackers)
    managed = None
    if "managed_role_ids" in arrays:
        managed = {identifier(v) for v in arrays["managed_role_ids"] if v}
        if role["builtin"] or any(rid not in roles or roles[rid]["builtin"] for rid in managed):
            raise ProjectUnavailable
    return attrs, managed


def _order(db, roles, rid, position=None):
    sequence = [key for key, row in roles.items() if not row["builtin"] and key != rid]
    if position is not None:
        sequence.insert(min(position - 1, len(sequence)), rid)
    db.executemany("UPDATE roles SET position=? WHERE id=?",
                   [(n, key) for n, key in enumerate(sequence, 1) if key not in roles or roles[key]["position"] != n])


def save_role(db, roles, rid, pairs, trackers, activities, workflow):
    role = roles[rid] if rid else DEFAULTS
    attrs, managed = _attributes(role, roles, trackers, activities, pairs)
    name = attrs.get("name", role["name"])
    if not name.strip() or len(name) > 255 or "\x00" in name:
        return "Enter a role name of up to 255 characters."
    if any(row["name"] == name and key != rid for key, row in roles.items()):
        return "That role name is already in use."
    position = identifier(attrs.pop("position")) if "position" in attrs else None
    if rid:
        if workflow:
            raise InvalidProjectQuery
        if attrs:
            columns = ",".join(f"{key}=?" for key in attrs)
            db.execute(f"UPDATE roles SET {columns} WHERE id=?", (*attrs.values(), rid))
        if managed is not None:
            db.execute("DELETE FROM roles_managed_roles WHERE role_id=?", (rid,))
    else:
        if len(roles) >= MAX_ROWS:
            return "The role limit has been reached."
        if workflow and workflow not in roles:
            raise ProjectUnavailable
        values = DEFAULTS | attrs
        marks = ",".join("?" for _ in values)
        rid = db.execute(f"INSERT INTO roles({','.join(values)}) VALUES({marks})", tuple(values.values())).lastrowid
        position = position or len(roles) + 1
        if workflow:
            db.execute("""
                INSERT INTO workflows(tracker_id,role_id,old_status_id,new_status_id,author,assignee,field_name,rule,type)
                SELECT tracker_id,?,old_status_id,new_status_id,author,assignee,field_name,rule,type FROM workflows
                WHERE role_id=? AND tracker_id IN (SELECT id FROM trackers)
            """, (rid, workflow))
            if db.execute("SELECT count(*) FROM workflows").fetchone()[0] > MAX_RULES:
                raise InvalidProjectQuery
    if position:
        _order(db, roles, rid, position)
    if managed:
        db.executemany("INSERT INTO roles_managed_roles(role_id,managed_role_id) VALUES(?,?)",
                       [(rid, target) for target in sorted(managed)])
    return None


def delete_role(db, roles, rid):
    if roles[rid]["builtin"]:
        raise ProjectUnavailable
    if db.execute("SELECT 1 FROM member_roles WHERE role_id=?", (rid,)).fetchone():
        return "Remove this role from project members before deleting it."
    db.execute("DELETE FROM roles_managed_roles WHERE role_id=? OR managed_role_id=?", (rid, rid))
    for table in ("workflows", "custom_fields_roles", "queries_roles"):
        db.execute(f"DELETE FROM {table} WHERE role_id=?", (rid,))
    db.execute("DELETE FROM roles WHERE id=?", (rid,))
    _order(db, roles, rid)
    return None
