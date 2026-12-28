# SPDX-License-Identifier: GPL-2.0-or-later
"""Project role forms for users and groups, including inherited assignments."""

from html import escape

from python_catalog import MAX_ROWS
from python_core_membership_writes import GrantChanges, _editable, apply_roles, bounded_rows
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_time_html import _hidden
from python_core_user_editor import admin_confirmation
from python_core_users import memberships
from python_core_writes import identifier


def role_choices(db):
    return dict(bounded_rows(db, "SELECT id,name FROM roles WHERE builtin=0 ORDER BY position,id", (), MAX_ROWS))


def distinct_roles(item):
    # Membership APIs retain every grant. Member#roles displays each role only once.
    roles = {}
    for role in item["roles"]:
        if role["id"] not in roles or role.get("inherited"):
            roles[role["id"]] = role
    return roles.values()


def role_labels(item, order):
    roles = sorted(distinct_roles(item), key=lambda r: order.get(r["id"], len(order)))
    return ", ".join(escape(r["name"]) + (" (inherited)" if r.get("inherited") else "") for r in roles)


def project_options(db, mid):
    projects = {} if mid else dict(bounded_rows(db, """
        SELECT id,name FROM projects WHERE status=1 ORDER BY lft,id
    """, ()))
    return projects, role_choices(db)


def project_tab(db, caller, principal_id, writable, *, user=None):
    parts = []
    kind = "users" if user else "groups"
    base = f"/{kind}/{principal_id}/memberships"
    if writable:
        parts.append(f'<p><a href="{base}/new">Add projects or roles</a></p>')
    details = {r["id"]: r for r in bounded_rows(db, """
        SELECT m.id,p.lft,p.status,m.mail_notification FROM members m JOIN projects p ON m.project_id=p.id
        WHERE m.user_id=? AND p.status IN (1,5)
    """, (principal_id,))}
    items = sorted(memberships(db, principal_id, caller), key=lambda m: details[m["id"]]["lft"])
    order = {rid: i for i, rid in enumerate(role_choices(db))}
    for member in items:
        project = member["project"]
        detail = details[member["id"]]
        notice = ""
        if user and user["mail_notification"] == "selected":
            notice = "<br><small>Notifications " + ("on" if detail["mail_notification"] else "off") + "</small>"
        parts.append(f'<div class="entry" id="member-{member["id"]}"><div><strong>{escape(project["name"])}</strong>'
                     f'<br><span>{role_labels(member, order)}</span>{notice}</div>')
        if writable and detail["status"] == 1:
            parts.append(f'<a href="{base}/{member["id"]}/edit">Edit roles</a>')
        parts.append("</div>")
    if not items:
        parts.append("<p>No project memberships.</p>")
    return parts


def _member(db, principal_id, mid):
    row = db.execute("""
        SELECT m.user_id,u.type,p.id AS project_id,p.name,p.status FROM members m
        JOIN users u ON u.id=m.user_id JOIN projects p ON m.project_id=p.id WHERE m.user_id=? AND m.id=?
    """, (principal_id, mid)).fetchone()
    if not row:
        raise ProjectNotFound
    if row["status"] != 1:
        raise ProjectUnavailable
    return row


def checkboxes(title, key, options, selected=(), protected=(), reason="inherited"):
    parts = [f'<fieldset><legend>{title}</legend><div class="choices">']
    for value, name in options.items():
        checked = " checked" if value in selected else ""
        disabled = " disabled" if value in protected else ""
        suffix = f" ({reason})" if disabled else ""
        parts.append(f'<label><input type="checkbox" name="membership[{key}][]" value="{value}"'
                     f'{checked}{disabled}>{escape(name)}{suffix}</label>')
    parts.append("</div></fieldset>")
    return "".join(parts)


def project_form(db, principal_id, mid, revision, options, *, user=False, session=None):
    projects, roles = options
    kind = "users" if user else "groups"
    base = f"/{kind}/{principal_id}/memberships"
    back = f"/{kind}/{principal_id}/edit?tab=memberships"
    selected, protected = set(), set()
    if mid:
        member = _member(db, principal_id, mid)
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
        existing = set()
        if user:
            existing = {r[0] for r in bounded_rows(db, "SELECT project_id FROM members WHERE user_id=?", (principal_id,))}
        parts.append(checkboxes("Projects", "project_ids", projects, protected=existing, reason="already a member"))
    parts.extend([checkboxes("Roles", "role_ids", roles, selected, protected),
                  admin_confirmation(session, base, revision, "put" if mid else "post"),
                  f'<div class="actions"><button type="submit">Save roles</button><a href="{back}">Cancel</a></div></form>'])
    if mid and not protected:
        parts.extend([f'<form method="post" action="{base}">', _hidden("revision", revision), _hidden("_method", "delete"),
                      admin_confirmation(session, base, revision, "delete"),
                      '<label class="check"><input type="checkbox" required name="confirm" value="1">'
                      f'Remove this {"user" if user else "group"} from the project and revoke its grants</label>'
                      '<div><button type="submit" class="danger">Remove project</button></div></form>'])
    return parts


def save_projects(db, caller, principal_id, mid, method, pairs, options):
    fields = {"membership[role_ids][]": [], "membership[project_ids][]": []}
    if any(k == "membership[project_id]" for k, _ in pairs):
        if sum(k in ("membership[project_id]", "membership[project_ids][]") for k, _ in pairs) != 1:
            raise InvalidProjectQuery
        pairs = [("membership[project_ids][]" if k == "membership[project_id]" else k, v) for k, v in pairs]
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
        member = _member(db, principal_id, mid)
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
            """, (principal_id, pid))}
            for rid in roles:
                if rid not in existing:
                    grants.add(pid, principal_id, rid)
    return None
