# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve Wiki issue references under the same snapshot and policy as the page."""

import re
from datetime import date, datetime

from python_core_issues import BASE, done_ratio, project_access
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_wiki import user_zone
from python_core_wiki_names import ISSUE_CANDIDATE, issue_options, reference_macros
from python_tracker_xml_route import _text
from python_trackers_route import _id


ISSUE_LINKS = f"""
        SELECT i.id, i.subject, p.name AS project, t.name AS tracker, i.tracker_id, i.status_id,
               pr.id AS priority_id, pr.position_name, i.parent_id, i.lft, i.rgt, i.is_private,
               i.author_id, i.assigned_to_id, i.start_date, i.due_date, s.is_closed, s.name AS status,
               s.default_done_ratio, i.done_ratio,
               EXISTS(SELECT 1 FROM groups_users WHERE group_id=i.assigned_to_id AND user_id=?) AS assigned_group
        {BASE}
        JOIN trackers t ON t.id=i.tracker_id
        LEFT JOIN enumerations pr ON pr.id=i.priority_id AND pr.type='IssuePriority'
"""


def _classes(row, uid, today, settings):
    ratio = done_ratio(row, settings)
    if type(ratio) is not int or not 0 <= ratio <= 100:
        raise ValueError("Invalid issue progress")
    classes = ["issue", f'tracker-{_id(row["tracker_id"])}', f'status-{_id(row["status_id"])}']
    if row["priority_id"]:
        classes.extend((f'priority-{_id(row["priority_id"])}', "priority-" + (_text(row["position_name"]) or "")))
    start = date.fromisoformat(row["start_date"]) if row["start_date"] else None
    due = date.fromisoformat(row["due_date"]) if row["due_date"] else None
    if row["is_closed"]:
        classes.append("closed")
    elif due and due < today:
        classes.append("overdue")
    if row["parent_id"]:
        classes.append("child")
    if _id(row["rgt"]) > _id(row["lft"]) + 1:
        classes.append("parent")
    if row["is_private"]:
        classes.append("private")
    if start and due and (today - start).days >= ((due - start).days + 1) * ratio // 100:
        classes.append("behind-schedule")
    if row["author_id"] == uid:
        classes.append("created-by-me")
    if row["assigned_to_id"] == uid:
        classes.append("assigned-to-me")
    if row["assigned_group"]:
        classes.append("assigned-to-my-group")
    return " ".join(classes)


FENCE = re.compile(r"^ {0,3}(~{3,}|`{3,})([^\r\n]*)", re.M)


def _without_fences(text):
    """Skip top-level CommonMark code samples before counting distinct references."""
    marker = None
    start = 0
    for match in FENCE.finditer(text):
        run, tail = match.groups()
        if marker is None:
            if run.startswith("`") and "`" in tail:
                continue
            yield text[start:match.start()]
            marker = run
        elif run.startswith(marker) and not tail.strip(" \t"):
            marker = None
            start = match.end()
    if marker is None:
        yield text[start:]


def _references(text, macros):
    for match in ISSUE_CANDIDATE.finditer(text):
        iid = int(match[1])
        if iid < 2**63:
            yield iid
    if macros:
        for call in reference_macros(text):
            if call["name"].lower() == "issue":
                _, iid, _ = issue_options(call)
                if iid:
                    yield iid


def resolve_issues(db, caller, texts, language, formatting):
    if not caller.permits_scope("view_issues"):
        return {}
    ids = set()
    if formatting == "common_mark":
        texts = (part for text in texts for part in _without_fences(text))
    for text in texts:
        for iid in _references(text, formatting is not None):
            ids.add(iid)
            if len(ids) > 256:
                raise ValueError("Too many issue references")
    if not ids:
        return {}
    visible, args = project_access(db, caller=caller).visible()
    uid = caller.user["id"]
    today = datetime.now(user_zone(db, uid)).date()
    locale = anonymous_locale(caller_language(db, uid, language_settings(db)), language)
    status_label = label(locale, "field_status")
    policy = db.execute("SELECT name,value FROM settings WHERE name='issue_done_ratio' LIMIT 2").fetchall()
    if len(policy) > 1:
        raise ValueError("Ambiguous issue settings")
    settings = dict(policy)
    marks = ",".join("?" for _ in ids)
    rows = db.execute(f"""{ISSUE_LINKS}
        WHERE i.id IN ({marks}) AND {visible}
    """, (uid, *ids, *args))
    return {_id(row["id"]): dict(subject=_text(row["subject"], required=True),
                                 status=_text(row["status"], required=True), status_label=status_label,
                                 project=_text(row["project"], required=True),
                                 tracker=_text(row["tracker"], required=True),
                                 classes=_classes(row, uid, today, settings)) for row in rows}
