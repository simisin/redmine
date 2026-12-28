# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded snapshots and transactional changes to Redmine workflow rules."""

from collections import Counter, defaultdict, namedtuple
from hashlib import sha256
from itertools import product

import python_core_server as server
from python_catalog import MAX_ROWS, MAX_VALUES
from python_core_issue_policy import CORE_FIELDS
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery, permissions_for
from python_core_writes import identifier

MAX_RULES = 65536
MAX_CELLS = 8192
FIXED = ("project_id", "tracker_id", "subject", "is_private")
FLAGS = ("always", "author", "assignee")
Rule = namedtuple("Rule", "tracker role old new author assignee kind field rule rowid")


def choices(values, options):
    ids = [identifier(v) for v in values if v]
    if len(set(ids)) != len(ids) or set(ids) - options.keys():
        raise InvalidProjectQuery
    return sorted(ids)


def _indexed(db, sql):
    return {r["id"]: dict(r) for r in bounded_rows(db, sql, (), MAX_ROWS)}


def _rule_key(db):
    return "id" if isinstance(db, server.Reader) else "rowid"


def ordered_rows(db, sql, key, *, condition="", params=()):
    """Page a single snapshot by its unique final column, including the last partial page."""
    after = None
    while True:
        clause = f" WHERE {condition}" if condition else ""
        args = params
        if after is not None:
            clause += (" AND " if condition else " WHERE ") + f"{key}>?"
            args = (*params, after)
        rows = db.execute(f"{sql}{clause} ORDER BY {key} LIMIT ?", (*args, server.MAX_READ_ROWS)).fetchall()
        yield from rows
        if len(rows) < server.MAX_READ_ROWS:
            return
        after = rows[-1][-1]


def workflow_rules(db):
    key = _rule_key(db)
    rows = ordered_rows(db, f"""
        SELECT tracker_id,role_id,old_status_id,new_status_id,author,assignee,type,field_name,rule,{key}
        FROM workflows
    """, key)
    for index, row in enumerate(rows):
        if index >= MAX_RULES:
            raise ValueError("Workflow rule limit exceeded")
        yield Rule(*row)


class WorkflowData:
    def __init__(self, db):
        self.statuses = _indexed(db, """
            SELECT id,name,description,position,is_closed,default_done_ratio FROM issue_statuses ORDER BY position,id
        """)
        self.trackers = _indexed(db, """
            SELECT id,name,description,position,is_in_roadmap,private_by_default,default_status_id,fields_bits
            FROM trackers ORDER BY position,id
        """)
        self.roles = _indexed(db, "SELECT id,name,builtin,permissions FROM roles ORDER BY builtin,position,id")
        self.eligible = {k: r for k, r in self.roles.items() if permissions_for([r]) & {"add_issues", "edit_issues"}}
        self.custom = _indexed(db, """
            SELECT id,name,visible,is_required FROM custom_fields WHERE type='IssueCustomField' ORDER BY position,id
        """)
        self.fields = [tuple(r) for r in bounded_rows(db, """
            SELECT tracker_id,custom_field_id FROM custom_fields_trackers ORDER BY 1,2
        """, (), MAX_CELLS)]
        self.visibility = [tuple(r) for r in bounded_rows(db, """
            SELECT role_id,custom_field_id FROM custom_fields_roles ORDER BY 1,2
        """, (), MAX_CELLS)]
        self.rules = list(workflow_rules(db))

    def revision(self, actor, *selection):
        return sha256(repr((actor, selection, vars(self))).encode()).hexdigest()

    def used(self, trackers):
        ids = {sid for w in self.rules
               if w.kind == "WorkflowTransition" and w.tracker in trackers and w.role in self.eligible and w.old != w.new
               for sid in (w.old, w.new)}
        return {k: v for k, v in self.statuses.items() if k in ids} or self.statuses

    def permissions(self, trackers, roles):
        fields = {name: (name.removesuffix("_id").replace("_", " ").capitalize(), True, True) for name in FIXED}
        for i, name in enumerate(CORE_FIELDS):
            if any(not ((self.trackers[t]["fields_bits"] or 0) & (1 << i)) for t in trackers):
                fields[name] = (name.removesuffix("_id").replace("_", " ").capitalize(), name == "priority_id", True)
        linked = {fid for tid, fid in self.fields if tid in trackers}
        visible = {fid for rid, fid in self.visibility if rid in roles}
        for fid, row in self.custom.items():
            if fid in linked:
                fields[str(fid)] = (row["name"], row["is_required"], row["visible"] or fid in visible)
        return fields

    def replacements(self, tracker, role, targets):
        if not (tracker or role) or not targets or len(targets) > MAX_VALUES:
            raise InvalidProjectQuery
        counts = Counter((w.tracker, w.role) for w in self.rules)
        pairs = [(t, r, tracker or t, role or r) for t, r in targets if (tracker or t, role or r) != (t, r)]
        total = len(self.rules) - sum(counts[t, r] for t, r, *_ in pairs)
        if total + sum(counts[s, a] for _, _, s, a in pairs) > MAX_RULES:
            raise InvalidProjectQuery
        return pairs, counts

    def copy(self, db, tracker, role, targets, *, creating=False):
        pairs, _ = self.replacements(tracker, role, targets)
        for t, r, source, actor in pairs:
            if not creating:
                db.execute("DELETE FROM workflows WHERE tracker_id=? AND role_id=?", (t, r))
            db.execute("""
                INSERT INTO workflows(tracker_id,role_id,old_status_id,new_status_id,author,assignee,type,field_name,rule)
                SELECT ?,?,old_status_id,new_status_id,author,assignee,type,field_name,rule FROM workflows
                WHERE tracker_id=? AND role_id=?
            """, (t, r, source, actor))


class Matrix:
    """Use the same cell definitions for rendering and validating the selected scope."""

    def __init__(self, data, trackers, roles, used_only, permissions):
        self.statuses = data.used(trackers) if used_only else data.statuses
        self.fields = data.permissions(trackers, roles) if permissions else None
        size = len(self.statuses)
        cells = size * (len(self.fields) if permissions else 3 * size + 1)
        if cells > MAX_CELLS or max(1, cells) * len(trackers) * len(roles) > MAX_RULES:
            raise InvalidProjectQuery
        self.targets = list(product(trackers, roles))
        self.states = defaultdict(dict)
        self.existing = defaultdict(list)
        for w in data.rules:
            if w.tracker not in trackers or w.role not in roles:
                continue
            if permissions and w.kind == "WorkflowPermission":
                self.states[w.old, w.field][w.tracker, w.role] = w.rule
                self.existing[w.tracker, w.role, w.old, w.field].append((w.rowid,))
            elif not permissions and w.kind == "WorkflowTransition":
                always = not (w.author or w.assignee)
                self.existing[w.tracker, w.role, w.old, w.new, always].append((w.rowid,))
                for flag, enabled in zip(FLAGS, (always, w.author, w.assignee)):
                    if enabled:
                        self.states[w.old, w.new, flag][w.tracker, w.role] = "1"

    def current(self, key):
        states = self.states.get(key)
        if not states:
            return "" if self.fields is not None else "0"
        if len(states) != len(self.targets) or len(set(states.values())) > 1:
            return "no_change"
        return next(iter(states.values()))

    def cells(self):
        if self.fields is not None:
            for name, (_, required, visible) in self.fields.items():
                if visible:
                    for sid in self.statuses:
                        yield f"permissions[{sid}][{name}]", (sid, name), ("", "readonly") if required else ("", "readonly", "required")
        else:
            for flag in FLAGS:
                for old in ([0] if flag == "always" else []) + list(self.statuses):
                    for new in self.statuses:
                        if old != new:
                            yield f"transitions[{old}][{new}][{flag}]", (old, new, flag), ("0", "1")

    def apply(self, db, params):
        count = len(params)
        changes = {}
        for name, key, options in self.cells():
            if name not in params:
                continue
            value = params.pop(name)
            if value == "no_change":
                continue
            if value not in options:
                raise InvalidProjectQuery
            if value != self.current(key):
                changes[key] = value
        if not count or params:
            raise InvalidProjectQuery
        if self.fields is not None:
            self._permissions(db, changes)
        else:
            self._transitions(db, changes)
        if db.execute("SELECT count(*) FROM workflows").fetchone()[0] > MAX_RULES:
            raise InvalidProjectQuery

    def _permissions(self, db, changes):
        remove, add = [], []
        for t, r in self.targets:
            for (sid, field), rule in changes.items():
                remove.extend(self.existing.get((t, r, sid, field), ()))
                if rule:
                    add.append((t, r, sid, field, rule))
        db.executemany(f"DELETE FROM workflows WHERE {_rule_key(db)}=? AND type='WorkflowPermission'", remove)
        db.executemany("""
            INSERT INTO workflows(tracker_id,role_id,old_status_id,new_status_id,author,assignee,type,field_name,rule)
            VALUES(?,?,?,0,FALSE,FALSE,'WorkflowPermission',?,?)
        """, add)

    def _transitions(self, db, changes):
        # A conditional row may represent both grants. Keep a separate unconditional row.
        remove, add = [], []
        groups = {(o, n, f == "always") for o, n, f in changes}
        for t, r in self.targets:
            for old, new, unconditional in groups:
                remove.extend(self.existing.get((t, r, old, new, unconditional), ()))
                if unconditional:
                    if changes[old, new, "always"] == "1":
                        add.append((t, r, old, new, False, False))
                    continue
                grants = []
                for flag in ("author", "assignee"):
                    key = old, new, flag
                    grants.append(changes[key] == "1" if key in changes else (t, r) in self.states.get(key, {}))
                if any(grants):
                    add.append((t, r, old, new, *grants))
        db.executemany(f"DELETE FROM workflows WHERE {_rule_key(db)}=? AND type='WorkflowTransition'", remove)
        db.executemany("""
            INSERT INTO workflows(tracker_id,role_id,old_status_id,new_status_id,author,assignee,type)
            VALUES(?,?,?,?,?,?,'WorkflowTransition')
        """, add)
