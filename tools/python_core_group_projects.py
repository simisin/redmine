# SPDX-License-Identifier: GPL-2.0-or-later
"""Project role forms for group principals, including inherited assignments."""

from html import escape

from python_catalog import MAX_ROWS
from python_core_membership_writes import GrantChanges, _editable, apply_roles, bounded_rows
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_time_html import _hidden
from python_core_users import memberships
from python_core_writes import identifier


def project_options(db, mid):
    projects = {} if mid else dict(bounded_rows(db, """
        SELECT id,name FROM projects WHERE status=1 ORDER BY lft,id
    """, ()))
    roles = dict(bounded_rows(db, "SELECT id,name FROM roles WHERE builtin=0 ORDER BY position,id", (), MAX_ROWS))
    return projects, roles


def project_tab(db, caller, gid, writable):
    parts = []
    base = f"/groups/{gid}/memberships"
    if writable:
        parts.append(f'<p><a href="{base}/new">Add projects or roles</a></p>')
    active = {r[0] for r in bounded_rows(db, """
        SELECT p.id FROM members m JOIN projects p ON m.project_id=p.id WHERE m.user_id=? AND p.status=1
    """, (gid,))}
    items = memberships(db, gid, caller)
    for member in items:
        project = member["project"]
        roles = [escape(r["name"]) + (" (inherited)" if r.get("inherited") else "") for r in member["roles"]]
        parts.append(f'<div class="entry"><div><strong>{escape(project["name"])}</strong>'
                     f'<br><span>{", ".join(roles)}</span></div>')
        if writable and project["id"] in active:
            parts.append(f'<a href="{base}/{member["id"]}/edit">Edit roles</a>')
        parts.append("</div>")
    if not items:
        parts.append("<p>No project memberships.</p>")
    return parts


def _member(db, gid, mid):
    row = db.execute("""
        SELECT m.user_id,u.type,p.id AS project_id,p.name,p.status FROM members m
        JOIN users u ON u.id=m.user_id JOIN projects p ON m.project_id=p.id WHERE m.user_id=? AND m.id=?
    """, (gid, mid)).fetchone()
    if not row:
        raise ProjectNotFound
    if row["status"] != 1:
        raise ProjectUnavailable
    return row


def _checkboxes(title, key, options, selected=(), protected=()):
    parts = [f'<fieldset><legend>{title}</legend><div class="choices">']
    for value, name in options.items():
        checked = " checked" if value in selected else ""
        disabled = " disabled" if value in protected else ""
        suffix = " (inherited)" if disabled else ""
        parts.append(f'<label><input type="checkbox" name="membership[{key}][]" value="{value}"'
                     f'{checked}{disabled}>{escape(name)}{suffix}</label>')
    parts.append("</div></fieldset>")
    return "".join(parts)


def project_form(db, gid, mid, revision, options):
    projects, roles = options
    base = f"/groups/{gid}/memberships"
    back = f"/groups/{gid}/edit?tab=memberships"
    selected, protected = set(), set()
    if mid:
        member = _member(db, gid, mid)
        base += f"/{mid}"
        for rid, origin in bounded_rows(db, "SELECT role_id,inherited_from FROM member_roles WHERE member_id=?", (mid,)):
            selected.add(rid)
            if origin is not None:
                protected.add(rid)
    elif not projects:
        return ['<p>No active projects are available.</p>']
    parts = [f'<form method="post" action="{base}">', _hidden("revision", revision)]
    if mid:
        parts.extend([f'<h2>{escape(member["name"])}</h2>', _hidden("_method", "put")])
    else:
        parts.append("<p>Existing memberships keep their roles. New roles also apply to inheriting subprojects.</p>")
        parts.append(_checkboxes("Projects", "project_ids", projects))
    parts.extend([_checkboxes("Roles", "role_ids", roles, selected, protected),
                  f'<div class="actions"><button type="submit">Save roles</button><a href="{back}">Cancel</a></div></form>'])
    if mid and not protected:
        parts.extend([f'<form method="post" action="{base}">', _hidden("revision", revision), _hidden("_method", "delete"),
                      '<label class="check"><input type="checkbox" required name="confirm" value="1">'
                      'Remove this group from the project and revoke its grants</label>'
                      '<div><button type="submit" class="danger">Remove project</button></div></form>'])
    return parts


def save_projects(db, caller, gid, mid, method, pairs, options):
    fields = {"membership[role_ids][]": [], "membership[project_ids][]": []}
    for key, value in pairs:
        if key in fields and value:
            fields[key].append(identifier(value))
        elif key not in fields:
            raise InvalidProjectQuery
    roles, projects = fields["membership[role_ids][]"], fields["membership[project_ids][]"]
    if any(len(ids) > MAX_ROWS or len(set(ids)) != len(ids) for ids in (roles, projects)):
        raise InvalidProjectQuery
    available, choices = options
    if set(roles) - choices.keys() or set(projects) - available.keys():
        raise ProjectUnavailable
    grants = GrantChanges(db)
    if mid:
        if projects or method == "DELETE" and pairs:
            raise InvalidProjectQuery
        member = _member(db, gid, mid)
        editable = _editable(db, caller, member)
        if not apply_roles(db, grants, mid, member, member["project_id"], editable, roles, method):
            return "Select at least one role. Inherited memberships cannot be removed here."
    else:
        if not projects or not roles:
            return "Select at least one project and one role."
        # A parent selected earlier in this batch can already have granted these roles.
        for pid in projects:
            existing = {row[0] for row in bounded_rows(db, """
                SELECT mr.role_id FROM members m JOIN member_roles mr ON mr.member_id=m.id
                WHERE m.user_id=? AND m.project_id=?
            """, (gid, pid))}
            for rid in roles:
                if rid not in existing:
                    grants.add(pid, gid, rid)
    return None
