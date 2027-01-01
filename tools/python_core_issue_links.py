# SPDX-License-Identifier: GPL-2.0-or-later
"""Redmine tree, relation and category conditions with caller-visible peers."""

import re

from python_core_text import journal_scope

RELATION_LABELS = {
    "relates": "Related to", "duplicates": "Duplicates", "duplicated": "Duplicated by",
    "blocks": "Blocks", "blocked": "Blocked by", "precedes": "Precedes", "follows": "Follows",
    "copied_to": "Copied to", "copied_from": "Copied from",
}
REVERSE = {"duplicated": "duplicates", "blocked": "blocks", "follows": "precedes", "copied_from": "copied_to"}
OTHER = {**REVERSE, **{v: k for k, v in REVERSE.items()}, "relates": "relates"}
HISTORY = {"ev": "Has been", "!ev": "Has never been", "cf": "Changed from"}
HISTORY_FIELDS = {"status_id", "tracker_id", "priority_id", "assigned_to_id", "category_id", "fixed_version_id"}
OPERATORS = {
    "relation": ("=!p", "=p", "!p", "*o", "!o", "!*", "*", "!", "="),
    "tree": ("!*", "*", "~", "="),
    "historical_list": (*HISTORY, "!*", "*", "!", "="),
}
ID = re.compile("[1-9][0-9]{0,17}")


def fields(pid):
    options = {
        "parent_id": {"association": "issue", "name": "Parent ID", "field_format": "tree"},
        "child_id": {"association": "issue", "name": "Child ID", "field_format": "tree"},
    }
    if pid:
        options["category_id"] = {"association": "issue", "name": "Category ID", "field_format": "historical_list"}
    for key, name in RELATION_LABELS.items():
        options[key] = {"association": "issue", "name": name, "field_format": "relation"}
    return options


def expression(kind, raw):
    op = next((prefix for prefix in OPERATORS[kind] if raw.startswith(prefix)), "")
    return op or "=", raw[len(op):].split("|")


def _ids(values, args, *, single=False):
    if len(values) != 1:
        raise ValueError("Expected a comma-separated list of issue IDs")
    ids = values[0].split(",")
    if len(ids) > (1 if single else 100) or not all(ID.fullmatch(v) for v in ids):
        raise ValueError("Invalid issue or project ID")
    args.extend(map(int, ids))
    return ",".join("?" for _ in ids)


def tree(key, op, values, args, visibility):
    # Each subquery binds i to the referenced issue. The outer issue must
    # independently pass the listing's tracker, privacy and project checks.
    visible, scope = visibility
    parent = key == "parent_id"
    if op == "~":
        marks = _ids(values, args, single=not parent)
        args.extend(scope)
        bounds = ("candidate.lft>i.lft AND candidate.rgt<i.rgt" if parent else
                  "candidate.lft<i.lft AND candidate.rgt>i.rgt")
        return f"""i.id IN (SELECT candidate.id FROM issues candidate JOIN issues i ON candidate.root_id=i.root_id
            WHERE i.id IN ({marks}) AND {bounds} AND {visible})"""

    if op == "=":
        marks = _ids(values, args)
        visible = f"i.id IN ({marks}) AND {visible}"
    elif op not in ("*", "!*") or values != [""]:
        raise ValueError("Invalid tree condition")
    args.extend(scope)
    if parent:
        match = f"i.parent_id IN (SELECT i.id FROM issues i WHERE {visible})"
        return f"(i.parent_id IS NULL OR NOT ({match}))" if op == "!*" else match
    # NULL parents would invalidate NOT IN for every candidate.
    test = "NOT IN" if op == "!*" else "IN"
    return f"i.id {test} (SELECT i.parent_id FROM issues i WHERE i.parent_id IS NOT NULL AND {visible})"


def _relation(key, op, values, args, visibility):
    visible, scope = visibility
    source, target = "issue_from_id", "issue_to_id"
    if key in REVERSE:
        source, target = target, source
    kind = REVERSE.get(key, key)
    args.append(kind)
    if key == "relates":
        # Project the opposite endpoint for each visible peer in either direction.
        owner = "CASE WHEN i.id=r.issue_from_id THEN r.issue_to_id ELSE r.issue_from_id END"
        join = "i.id IN (r.issue_from_id,r.issue_to_id)"
    else:
        owner = "r." + source
        join = "i.id=r." + target
    if op in ("=", "!"):
        condition = f"i.id IN ({_ids(values, args)})"
    elif op in ("=p", "=!p", "!p"):
        _ids(values, args, single=True)
        condition = "i.project_id<>?" if op == "=!p" else "i.project_id=?"
    elif op in ("*o", "!o") and values == [""]:
        condition = "i.status_id IN (SELECT id FROM issue_statuses WHERE is_closed=FALSE)"
    elif op in ("*", "!*") and values == [""]:
        condition = "TRUE"
    else:
        raise ValueError("Invalid relation condition")
    args.extend(scope)
    test = "NOT IN" if op.startswith("!") else "IN"
    return f"""i.id {test} (SELECT {owner} FROM issue_relations r JOIN issues i ON {join}
        WHERE r.relation_type=? AND {condition} AND {visible})"""


def validate_history(key, op, values):
    if key not in HISTORY_FIELDS or op not in HISTORY or not 1 <= len(values) <= 100:
        raise ValueError("Invalid issue history filter")
    if not all(ID.fullmatch(v) or (key == "assigned_to_id" and v == "me") for v in values):
        raise ValueError("Invalid issue history ID")


def history_expression(key, raw):
    if key in HISTORY_FIELDS and raw.startswith(tuple(HISTORY)):
        op, values = expression("historical_list", raw)
        validate_history(key, op, values)
        return op, values
    return None


def history(db, access, key, op, values, args):
    validate_history(key, op, values)
    ids = [str(access.uid or 0) if v == "me" else v for v in values]
    groups = "me" in values and access.uid is not None
    marks = ",".join("?" for _ in ids)
    scope = journal_scope(access.roles, args, access.caller)
    args.extend((key, *ids))
    old = f"d.old_value IN ({marks})"
    if groups:
        # Journal values are strings. Cast trusted group IDs, never legacy text.
        cast = "CHAR" if getattr(db, "engine", None) == "mysql" else "TEXT"
        old += f" OR d.old_value IN (SELECT CAST(group_id AS {cast}) FROM groups_users WHERE user_id=?)"
        args.append(access.uid)
    previous = f"""EXISTS (SELECT 1 {scope} AND EXISTS (SELECT 1 FROM journal_details d
        WHERE d.journal_id=j.id AND d.property='attr' AND d.prop_key=? AND ({old})))"""
    if op == "cf":
        return previous
    current = f"i.{key} IN ({marks})"
    args.extend(map(int, ids))
    if groups:
        current += " OR i.assigned_to_id IN (SELECT group_id FROM groups_users WHERE user_id=?)"
        args.append(access.uid)
    # Preserve Rails SQL NULL semantics for never-assigned and unversioned issues.
    return ("NOT " if op == "!ev" else "") + f"({previous} OR {current})"


def _optional_id(db, access, key, op, values, args):
    if op in HISTORY:
        return history(db, access, key, op, values, args)
    if op in ("*", "!*") and values == [""]:
        return f"i.{key} IS NULL" if op == "!*" else f"i.{key} IS NOT NULL"
    if op not in ("=", "!") or not 1 <= len(values) <= 100 or not all(ID.fullmatch(v) for v in values):
        raise ValueError("Invalid issue filter IDs")
    args.extend(map(int, values))
    current = f"i.{key} IN ({','.join('?' for _ in values)})"
    return f"(i.{key} IS NULL OR NOT ({current}))" if op == "!" else current


def predicate(db, access, key, op, values, args):
    if key in ("category_id", "fixed_version_id"):
        return _optional_id(db, access, key, op, values, args)
    if key in RELATION_LABELS:
        return _relation(key, op, values, args, access.visible())
    if key in ("parent_id", "child_id"):
        return tree(key, op, values, args, access.visible())
    raise ValueError("Unknown issue link filter")
