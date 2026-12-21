# SPDX-License-Identifier: GPL-2.0-or-later
"""Issue parent selection, nested sets and ancestor callbacks within a single SQLite write."""

from datetime import UTC, datetime
from fractions import Fraction
from functools import cached_property
import re

from python_catalog import MAX_VALUES
from python_core_issue_includes import MAX_DEPTH, _rows
from python_core_issue_mail import enqueue_update
from python_core_issue_policy import CORE_FIELDS
from python_core_issues import issue_row, project_access
from python_core_journals import auto_watchers, record_journal
from python_core_schedule import Schedule, circular
from python_core_webhooks import enqueue_issue
from python_core_write_fields import materialize_issue_fields
from python_core_writes import FieldError


def _derived(settings, field):
    return settings.get("parent_issue_" + field, "derived") == "derived"


def protect_derived_fields(attrs, issue, settings):
    if issue["rgt"] > issue["lft"] + 1:
        for field, setting in (("start_date", "dates"), ("due_date", "dates"),
                               ("priority_id", "priority"), ("done_ratio", "done_ratio")):
            if _derived(settings, setting):
                attrs.pop(field, None)


def _visible(db, caller, issue):
    access = project_access(db, caller=caller, project_id=issue["project_id"])
    visible, args = access.visible()
    return db.execute(f"SELECT 1 FROM issues i WHERE i.id=? AND {visible}", (issue["id"], *args)).fetchone()


def _valid_project(db, child, parent, policy):
    if child == parent or policy == "system":
        return True
    if policy == "tree":
        return db.execute("""
            SELECT 1 FROM projects p JOIN projects c ON c.id=? JOIN projects a ON a.id=?
            WHERE p.parent_id IS NULL AND p.lft<=min(c.lft,a.lft) AND p.rgt>=max(c.rgt,a.rgt)
        """, (child, parent)).fetchone() is not None
    if policy in ("descendants", "hierarchy"):
        return db.execute("""
            SELECT 1 FROM projects c JOIN projects a ON a.id=? WHERE c.id=? AND
            ((a.lft<c.lft AND a.rgt>c.rgt) OR (? AND a.lft>c.lft AND a.rgt<c.rgt))
        """, (parent, child, policy == "hierarchy")).fetchone() is not None
    return False


def _schedule_conflict(db, iid, parent):
    if circular(db, parent, iid, "precedes"):
        return True
    # Start from the parent's actual outgoing dependencies. Its ordinary leaves
    # can include the moving issue when it is promoted to a higher ancestor.
    edges = _rows(db, """
        SELECT DISTINCT r.issue_to_id FROM issues p JOIN issues a ON a.root_id=p.root_id
        JOIN issue_relations r ON r.issue_from_id=a.id AND r.relation_type='precedes'
        WHERE p.id=? AND a.lft<=p.lft AND a.rgt>=p.rgt
    """, (parent,))
    return any(circular(db, iid, target, "precedes") for target, in edges)


def _verify(db, root):
    rows = _rows(db, "SELECT id,parent_id,lft,rgt FROM issues WHERE root_id=? ORDER BY lft", (root,), MAX_VALUES)
    stack = []
    cursor = 1
    for iid, parent, left, right in rows:
        while stack and stack[-1][1] == cursor:
            stack.pop()
            cursor += 1
        if (left != cursor or right is None or right <= left or len(stack) > MAX_DEPTH or
                (not stack and (iid != root or parent is not None)) or
                (stack and (parent != stack[-1][0] or right >= stack[-1][1]))):
            raise ValueError("Invalid issue tree")
        stack.append((iid, right))
        cursor += 1
    if not rows or [end for _, end in reversed(stack)] != list(range(cursor, len(rows) * 2 + 1)):
        raise ValueError("Incomplete issue tree")


def _relocate(db, iid, old, new):
    """Close the old gap before finding the new slot, including moves in the same tree."""
    root, left, right = db.execute("SELECT root_id,lft,rgt FROM issues WHERE id=?", (iid,)).fetchone()
    width = right - left + 1
    if old:
        db.execute("""
            UPDATE issues SET root_id=?,lft=lft-?,rgt=rgt-? WHERE root_id=? AND lft>=? AND rgt<=?
        """, (iid, left - 1, left - 1, root, left, right))
        db.execute("""
            UPDATE issues SET lft=lft-(lft>?)*?,rgt=rgt-(rgt>?)*? WHERE root_id=?
        """, (right, width, right, width, root))
    dest = iid
    if new:
        dest, slot = db.execute("""
            SELECT p.root_id,coalesce(max(s.rgt),p.lft)+1 FROM issues p LEFT JOIN issues s
            ON s.parent_id=p.id AND s.root_id=p.root_id AND s.id<? WHERE p.id=? GROUP BY p.id
        """, (iid, new)).fetchone()
        db.execute("""
            UPDATE issues SET lft=lft+(lft>=?)*?,rgt=rgt+(rgt>=?)*? WHERE root_id=?
        """, (slot, width, slot, width, dest))
        db.execute("UPDATE issues SET root_id=?,lft=lft+?,rgt=rgt+? WHERE root_id=?", (dest, slot - 1, slot - 1, iid))
    _verify(db, dest)
    if old and dest != root:
        _verify(db, root)


def _progress(children, totals, by_status):
    weights = [Fraction(str(totals.get(c["id"], c["estimated_hours"]) or 0)) for c in children]
    positive = [weight for weight in weights if weight > 0]
    average = sum(positive) / len(positive) if positive else Fraction(1)
    done = 0
    for child, weight in zip(children, weights):
        ratio = child["done_ratio"] or 0
        if by_status and child["default_done_ratio"] is not None:
            ratio = child["default_done_ratio"]
        done += (weight if weight > 0 else average) * (100 if child["is_closed"] else ratio)
    return done // (average * len(children))


class IssueTree:
    def __init__(self, db, access, settings, now, issue=None):
        self.db = db
        self.caller = access.caller
        self.access = access
        self.settings = settings
        self.stamp = now.strftime("%Y-%m-%d %H:%M:%S.%f")
        self.issue = issue
        self.old = issue["parent_id"] if issue else None
        self.new = self.old
        self.updated = {}
        self.related_journals = {}
        self.all_access = None

    def select(self, attrs, pid, tracker, status, rules, errors, *, inherited=None):
        policy = self.settings.get("cross_project_subtasks", "tree")
        if self.old and pid != self.issue["project_id"]:
            previous = self.db.execute("SELECT project_id FROM issues WHERE id=?", (self.old,)).fetchone()
            if not previous:
                raise ValueError("Missing original parent")
            if not _valid_project(self.db, pid, previous[0], policy):
                # Project assignment clears an invalid parent before manual field permissions apply.
                self.new = None
        if ("parent_issue_id" in attrs and self.access.permits(pid, "manage_subtasks")
                and not (tracker["fields_bits"] or 0) & (1 << CORE_FIELDS.index("parent_issue_id"))
                and rules.get("parent_issue_id") != "readonly"):
            key = attrs["parent_issue_id"]
        elif inherited:
            key = inherited
        else:
            return self.new
        if key is None or isinstance(key, str) and not key.strip():
            self.new = None
            return None
        match = re.fullmatch(r"#?([0-9]{1,19})", str(key))
        candidate = int(match[1]) if match else 0
        if candidate and candidate == self.new:
            return self.new
        parent = self.db.execute("""
            SELECT i.id,i.project_id,i.root_id,i.lft,i.rgt,s.is_closed
            FROM issues i JOIN issue_statuses s ON s.id=i.status_id WHERE i.id=?
        """, (candidate if candidate < 2**63 else 0,)).fetchone()
        if not parent or not _visible(self.db, self.caller, parent) or not _valid_project(
                self.db, pid, parent["project_id"], policy):
            errors.append(FieldError("parent_issue", "invalid"))
        elif not status["is_closed"] and parent["is_closed"]:
            errors.append(FieldError("base", "open_issue_with_closed_parent"))
        elif self.issue and self.issue["root_id"] == parent["root_id"] and (
                self.issue["lft"] <= parent["lft"] <= self.issue["rgt"]):
            errors.append(FieldError("parent_issue", "invalid"))
        elif self.issue and _schedule_conflict(self.db, self.issue["id"], candidate):
            errors.append(FieldError("parent_issue", "invalid"))
        else:
            self.new = candidate
        return self.new

    def validate(self, values):
        transfer = self.issue and any(self.issue[k] != values[k] for k in ("project_id", "tracker_id"))
        if self.old != self.new or transfer:
            roots = {self.issue["root_id"]} if self.issue else set()
            if self.new:
                roots.add(self.db.execute("SELECT root_id FROM issues WHERE id=?", (self.new,)).fetchone()[0])
            for root in roots:
                _verify(self.db, root)

    @cached_property
    def schedule(self):
        return Schedule(self.db, self.stamp, self._record_dates, updated=self.updated)

    def check_start(self, start, errors):
        if not start or self.issue and start == self.issue["start_date"]:
            return
        if not self.issue and not self.new:
            return
        minimum = self.schedule.minimum(self.issue["id"] if self.issue else None, self.new)
        if minimum and start < minimum.isoformat():
            errors.append(FieldError("start_date", "earlier_than_minimum_start_date",
                                     substitutions=(("date", minimum.isoformat()),)))

    def journal_update(self, iid, assigned, details, notes, private):
        journals = []
        if private and details:
            journals.append(record_journal(self.db, iid, self.access.uid, self.stamp, None, False, details))
            details = []
        if details or notes and notes.strip():
            journals.append(record_journal(self.db, iid, self.access.uid, self.stamp, notes, private, details))
        if not journals:
            return None
        auto_watchers(self.db, self.access.uid, iid, assigned, "issue_contributed_to")
        for jid in journals:
            enqueue_update(self.db, iid, self.caller, jid)
        return journals[-1]

    def _record_dates(self, iid, assigned, details):
        self.related_journals[iid] = self.journal_update(iid, assigned, details, "", False)

    def _totals(self, children, parent):
        if not any(c["rgt"] > c["lft"] + 1 for c in children):
            return {}
        if self.all_access is None:
            self.all_access = project_access(self.db, caller=self.caller)
        visible, args = self.all_access.visible()
        return dict(_rows(self.db, f"""
            SELECT c.id,coalesce(sum(i.estimated_hours),0) FROM issues c LEFT JOIN issues i
            ON i.root_id=c.root_id AND i.lft>=c.lft AND i.rgt<=c.rgt AND {visible}
            WHERE c.parent_id=? AND c.rgt>c.lft+1 GROUP BY c.id
        """, (*args, parent), MAX_VALUES))

    def _derived_values(self, parent):
        children = _rows(self.db, """
            SELECT i.id,i.lft,i.rgt,i.start_date,i.due_date,i.priority_id,i.done_ratio,i.estimated_hours,
                   p.position,s.is_closed,s.default_done_ratio
            FROM issues i JOIN issue_statuses s ON s.id=i.status_id JOIN enumerations p ON p.id=i.priority_id
            WHERE i.parent_id=? ORDER BY i.lft
        """, (parent["id"],), MAX_VALUES)
        # A nested destroy keeps the original bounds until the last child is gone.
        if not children and parent["rgt"] == parent["lft"] + 1:
            return {}
        values = {}
        if _derived(self.settings, "priority"):
            highest = max((c for c in children if not c["is_closed"]), key=lambda c: c["position"], default=None)
            if highest:
                values["priority_id"] = highest["priority_id"]
            else:
                default = self.db.execute("""
                    SELECT id FROM enumerations WHERE type='IssuePriority' AND is_default=1 ORDER BY id LIMIT 1
                """).fetchone()
                if default:
                    values["priority_id"] = default[0]
        if _derived(self.settings, "dates"):
            low = min((c["start_date"] for c in children if c["start_date"]), default=None)
            high = max((c["due_date"] for c in children if c["due_date"]), default=None)
            if low and high and low > high:
                low, high = high, low
            values.update(start_date=low, due_date=high)
        by_status = self.settings.get("issue_done_ratio") == "issue_status"
        if by_status and parent["default_done_ratio"] is not None:
            values["done_ratio"] = parent["default_done_ratio"]
        elif children and _derived(self.settings, "done_ratio"):
            values["done_ratio"] = _progress(children, self._totals(children, parent["id"]), by_status)
        return {key: value for key, value in values.items() if value != parent[key]}

    def roll_up(self, parent_id, *, recursive=True, snapshots=None, removing=()):
        seen = set()
        while parent_id:
            if parent_id in seen or len(seen) >= MAX_DEPTH:
                raise ValueError("Invalid ancestor chain")
            seen.add(parent_id)
            parent = self.db.execute("""
                SELECT i.*,s.default_done_ratio FROM issues i JOIN issue_statuses s ON s.id=i.status_id WHERE i.id=?
            """, (parent_id,)).fetchone()
            if not parent:
                raise ValueError("Missing parent")
            values = self._derived_values(parent)
            # The deletion inventory already removed the subtree's custom values.
            missing = parent_id not in removing and materialize_issue_fields(self.db, parent_id)
            if values or missing:
                values["updated_on"] = self.stamp
                columns = ",".join(f"{key}=?" for key in values)
                self.db.execute(f"UPDATE issues SET {columns},lock_version=lock_version+1 WHERE id=?",
                                (*values.values(), parent_id))
                self.updated[parent_id] = parent["project_id"]
                if values.keys() & {"due_date", "start_date"}:
                    self.schedule.successors(parent_id, values.get("start_date", parent["start_date"]),
                                             values.get("due_date", parent["due_date"]), journal=False)
            if snapshots is not None and parent_id not in removing and parent_id not in snapshots:
                snapshots[parent_id] = issue_row(self.db, parent_id)
            if not recursive:
                return
            parent_id = parent["parent_id"]

    def apply(self, iid, *, parents=()):
        # Descendants are saved in tree order. Refresh their parents bottom up
        # before recalculating ancestors outside the transferred branch.
        for parent in dict.fromkeys(parents):
            self.roll_up(parent, recursive=False)
        self.updated.pop(iid, None)
        if self.old != self.new:
            _relocate(self.db, iid, self.old, self.new)
            if self.issue and self.new:
                # Attaching a subtree can turn a previously valid relation into an ancestor link.
                self.db.execute("""
                    DELETE FROM issue_relations WHERE id IN (
                        SELECT r.id FROM issues m JOIN issues c ON c.root_id=m.root_id
                        AND c.lft>=m.lft AND c.rgt<=m.rgt JOIN issue_relations r
                        ON r.issue_from_id=c.id OR r.issue_to_id=c.id
                        JOIN issues a ON a.id=CASE WHEN r.issue_from_id=c.id THEN r.issue_to_id ELSE r.issue_from_id END
                        WHERE m.id=? AND a.root_id=c.root_id AND a.lft<c.lft AND a.rgt>c.rgt
                    )
                """, (iid,))
            self.roll_up(self.old)
        self.roll_up(self.new)

    def removed(self, iid, snapshots):
        """Close the gap left by a deleted subtree and refresh its surviving ancestors."""
        if self.old:
            left, right = self.issue["lft"], self.issue["rgt"]
            width = right - left + 1
            self.db.execute("""
                UPDATE issues SET lft=lft-(lft>?)*?,rgt=rgt-(rgt>?)*? WHERE root_id=? AND rgt>?
            """, (right, width, right, width, self.issue["root_id"], right))
            _verify(self.db, self.issue["root_id"])
            self.new = None
            self.roll_up(self.old, snapshots=snapshots)
            self.journal_parents(iid)

    def _hook(self, iid, pid, journal=None):
        if self.settings.get("webhooks_enabled") == "1":
            enqueue_issue(self.db, {"id": pid}, iid, journal=journal, event="issue.updated")

    def notify_rollups(self, registered=None):
        for ancestor, pid in self.updated.items():
            if registered is not None:
                if ancestor in registered:
                    continue
                registered.add(ancestor)
            self._hook(ancestor, pid, self.related_journals.get(ancestor))

    def journal_parents(self, iid):
        # Rails delivers the visible parent journals before the child's webhook.
        if self.old == self.new:
            return
        for parent_id in (self.old, self.new):
            if not parent_id:
                continue
            parent = self.db.execute("SELECT * FROM issues WHERE id=?", (parent_id,)).fetchone()
            if not _visible(self.db, self.caller, parent):
                continue
            stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
            if parent["updated_on"] != stamp:
                self.db.execute("UPDATE issues SET updated_on=?,lock_version=lock_version+1 WHERE id=?",
                                (stamp, parent_id))
            before, after = (str(iid), None) if parent_id == self.old else (None, str(iid))
            actor = self.access.uid
            jid = record_journal(self.db, parent_id, actor, stamp, "", False,
                                 [("attr", "child_id", before, after)])
            auto_watchers(self.db, actor, parent_id, parent["assigned_to_id"], "issue_contributed_to")
            enqueue_update(self.db, parent_id, self.caller, jid)
            self._hook(parent_id, parent["project_id"], jid)
