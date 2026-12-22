# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve CSV references without rewriting previously committed children."""

import re
from collections import defaultdict

from python_core_import_csv import InvalidCSV
from python_core_issue_includes import RELATION_TYPES
from python_core_relation_writes import _RelationHistory, _issue, _manages, _validate, insert_relation


class IssueRows:
    def __init__(self, rows, mapping):
        self.rows = rows
        self.mapping = mapping
        self.positions = {}
        for pos in range(1, len(rows)):
            key = self.cell(pos, "unique_id").strip() if "unique_id" in mapping else str(pos)
            if not key or len(key) > 255 or key.startswith("#") or key in self.positions:
                raise InvalidCSV(f"Check the unique ID on row {pos}. Each row needs a distinct ID.")
            self.positions[key] = pos
        self.parents = {pos: self.cell(pos, "parent_issue_id").strip() for pos in self.positions.values()}
        self.order = self._parent_first()
        self.relations = defaultdict(list)
        self._index_relations()

    def cell(self, pos, key):
        index = self.mapping.get(key)
        if index is None or index.startswith("value:") or int(index) >= len(self.rows[pos]):
            return ""
        value = self.rows[pos][int(index)]
        return value if value.strip() else ""

    def _parent_first(self):
        seen = set()
        order = []
        for pos in self.parents:
            chain = {}
            while pos and pos not in seen:
                if pos in chain:
                    raise InvalidCSV(f"Circular parent reference on row {pos}.")
                chain[pos] = None
                pos = self.positions.get(self.parents[pos])
            seen.update(chain)
            order.extend(reversed(chain))
        return order

    def _index_relations(self):
        rank = {pos: index for index, pos in enumerate(self.order)}
        count = 0
        for kind in RELATION_TYPES:
            key = "relation_" + kind
            if key not in self.mapping:
                continue
            for pos in self.order:
                for part in self.cell(pos, key).split(","):
                    match = re.fullmatch(r"(.+?)(?:\s+(-?[0-9]+)d)?", part.strip())
                    if not match or match[2] and kind not in ("precedes", "follows"):
                        continue
                    other = self.positions.get(match[1])
                    if not other and not match[1].startswith("#"):
                        continue
                    last = other if other and rank[other] > rank[pos] else pos
                    count += 1
                    if count > 2048:
                        raise InvalidCSV("Use at most 2048 relations per file.")
                    self.relations[last].append((pos, match[1], kind, match[2]))

    def _internal(self, db, access, iid):
        if iid and db.execute("SELECT 1 FROM issues WHERE id=? AND project_id=? AND author_id=?",
                              (iid, int(self.mapping["project_id"]), access.uid)).fetchone():
            return iid
        return None

    def resolve(self, db, access, key, saved):
        if re.fullmatch(r"#[1-9][0-9]{0,18}", key):
            number = int(key[1:])
            return number if number < 2**63 else None
        return self._internal(db, access, saved.get(self.positions.get(key)))

    def link(self, db, access, pos, saved):
        for origin, key, kind, delay in self.relations.get(pos, ()):
            source_id = self._internal(db, access, saved.get(origin))
            target_id = self.resolve(db, access, key, saved)
            if not source_id or not target_id:
                continue
            source = _issue(db, access, source_id)
            target = _issue(db, access, target_id)
            if not (source and target and source["allowed"] and target["allowed"]
                    and _manages(access, source)):
                continue
            errors, left, right, stored, days = _validate(db, source, target, kind, delay)
            if not errors:
                history = _RelationHistory(db, access.caller, source_id)
                insert_relation(db, history, left, right, stored, days)
