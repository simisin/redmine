# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded project tree changes inside the caller's write transaction."""

from python_core_membership_writes import GRANTS, GrantChanges, bounded_rows
from python_core_projects import permissions_for


def permitted(db, caller, pid, permission):
    if caller.admin:
        return True
    if not caller.permits_scope(permission):
        return False
    rows = bounded_rows(db, """
        SELECT r.permissions FROM members m JOIN member_roles mr ON mr.member_id=m.id
        JOIN roles r ON r.id=mr.role_id WHERE m.user_id=? AND m.project_id=? AND r.builtin=0
    """, (caller.user["id"], pid))
    return permission in permissions_for(rows)


class ProjectTree:
    """Represent left and right positions as positive and negative project IDs."""

    def __init__(self, db):
        self.db = db
        rows = bounded_rows(db, """
            SELECT id,name,parent_id,lft,rgt,status,identifier,created_on,inherit_members
            FROM projects ORDER BY lft
        """, ())
        self.rows = {row["id"]: row for row in rows}
        self.edges = [0] * (2 * len(rows))
        for pid, row in self.rows.items():
            left, right = row["lft"], row["rgt"]
            if (pid <= 0 or type(left) is not int or type(right) is not int
                    or not 1 <= left < right <= len(self.edges) or row["status"] not in (1, 5, 9, 10)):
                raise ValueError("Invalid project boundaries or status")
            self.edges[left - 1], self.edges[right - 1] = pid, -pid
        stack = [None]
        for edge in self.edges:
            if edge > 0 and self.rows[edge]["parent_id"] == stack[-1]:
                stack.append(edge)
            elif edge < 0 and stack[-1] == -edge:
                stack.pop()
            else:
                raise ValueError("Inconsistent project tree")

    def subtree(self, pid):
        row = self.rows[pid]
        return [self.rows[n] for n in self.edges[row["lft"] - 1:row["rgt"]] if n > 0]

    def _save(self):
        left = {}
        changes = []
        for pos, edge in enumerate(self.edges, 1):
            if edge > 0:
                left[edge] = pos
            else:
                old = self.rows.get(-edge)
                if not old or (old["lft"], old["rgt"]) != (left[-edge], pos):
                    changes.append((left[-edge], pos, -edge))
        self.db.executemany("UPDATE projects SET lft=?,rgt=? WHERE id=?", changes)

    def remove(self, ids):
        removed = set(ids)
        self.edges = [edge for edge in self.edges if abs(edge) not in removed]
        self._save()

    def place(self, pid, parent, name):
        # Match ProjectNestedSet.target_lft, preserving existing sibling order.
        pos = max((r["rgt"] for r in self.rows.values()
                   if r["parent_id"] == parent and r["name"] < name),
                  default=self.rows[parent]["lft"] if parent else 0)
        branch = [pid, -pid]
        if pid in self.rows:
            old = self.rows[pid]
            start, end = old["lft"] - 1, old["rgt"]
            branch = self.edges[start:end]
            del self.edges[start:end]
            if pos >= end:
                pos -= len(branch)
            elif pos > start:
                raise ValueError("Invalid project move")
        self.edges[pos:pos] = branch
        self._save()


def inherit(db, pid, parent):
    changes = GrantChanges(db)
    sources = bounded_rows(db, GRANTS + """
        JOIN member_roles origin ON origin.id=mr.inherited_from
        JOIN members original ON original.id=origin.member_id
        WHERE m.project_id=? AND original.project_id<>?
    """, (pid, pid))
    changes.remove(sources)
    if parent:
        for row in bounded_rows(db, GRANTS + " WHERE m.project_id=? ORDER BY m.id,mr.id",
                                (parent,), changes.remaining):
            changes.add(pid, row["user_id"], row["role_id"], inherited_from=row["id"])
