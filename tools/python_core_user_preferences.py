# SPDX-License-Identifier: GPL-2.0-or-later
"""Edit the supported symbol keys of a Rails UserPreference without loading Ruby objects."""

import re
import sqlite3

from python_core_custom_fields import _list_values
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_toolbar import DEFAULT_LANGUAGES, supported_languages

QUERY_KEYS = {"default_issue_query": "IssueQuery", "default_project_query": "ProjectQuery"}
TOOLBAR = "toolbar_language_options"

WATCH = {"issue_created": "Issues I create", "issue_contributed_to": "Issues I contribute to",
         "issue_assigned_to_me": "Issues assigned to me"}
OPTIONS = {
    "comments_sorting": ("Comment order", {"asc": "Oldest first", "desc": "Newest first"}),
    "textarea_font": ("Text editor font", {"": "Default", "monospace": "Monospace", "proportional": "Proportional"}),
    "history_default_tab": ("Default history tab", {"": "Default", "notes": "Notes", "history": "History",
                                                    "properties": "Properties", "time_entries": "Spent time",
                                                    "changesets": "Revisions", "last_tab_visited": "Last tab visited"}),
    "warn_on_leaving_unsaved": ("Warn about unsaved changes", {"1": "Yes", "0": "No"}),
    "no_self_notified": ("Skip my own changes", {"1": "Yes", "0": "No"}),
    "notify_about_high_priority_issues": ("Notify about high priority issues", {"0": "No", "1": "Yes"}),
}


def _sections(raw):
    if raw in (None, "", "--- {}\n", "---\n"):
        return {}
    if not isinstance(raw, str) or not raw.startswith("---\n") or len(raw) > 131072:
        raise ValueError("Unsupported preference document")
    # Keep nested layouts and other unrelated keys byte for byte. Only accept
    # the block form written by Rails, with unindented top-level symbol keys.
    sections = {}
    for line in raw[4:].splitlines(keepends=True):
        match = re.match(r"^:([a-z][a-z0-9_]*):(?= |\n|$)", line)
        if match:
            key = match[1]
            if key in sections:
                raise ValueError("Duplicate preference")
            sections[key] = []
        elif not sections or not line.startswith((" ", "- ", "\n")):
            raise ValueError("Unsupported preference document")
        sections[key].append(line)
    return {key: "".join(lines) for key, lines in sections.items()}


def _scalar(sections, key):
    if key not in sections:
        return ""
    value = sections[key][len(key) + 2:].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def stored_option(db, uid, key):
    rows = db.execute("SELECT others FROM user_preferences WHERE user_id=? LIMIT 2", (uid,)).fetchall()
    if len(rows) > 1:
        raise ValueError("Ambiguous user preferences")
    raw = rows[0][0] if rows else None
    # Older Rails exports use a trailing space on the document marker.
    # Only normalize for reads. Do not rewrite an unsupported preference document.
    if isinstance(raw, str) and raw.startswith("--- \n"):
        raw = "---\n" + raw[5:]
    try:
        return _scalar(_sections(raw), key)
    except ValueError:
        return ""


def toolbar_languages(db, uid):
    raw = stored_option(db, uid, TOOLBAR)
    value = supported_languages(raw) if len(raw) <= 4096 else ""
    return (value or DEFAULT_LANGUAGES).split(",")


def _value(key, raw):
    if key == "auto_watch_on":
        if raw == "[]":
            return []
        lines = raw.splitlines()
        if not all(s in ("- ''", '- ""') or s.startswith("- ") and s[2:] in WATCH for s in lines):
            raise ValueError("Unknown watch event")
        return [s[2:] for s in lines if s[2:] in WATCH]
    if key == "recently_used_projects":
        if not re.fullmatch("[0-9]{1,9}", raw):
            raise ValueError("Invalid project count")
        return raw
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        raw = raw[1:-1]
    value = {"true": "1", "false": "0"}.get(raw, raw)
    if value not in OPTIONS[key][1]:
        raise ValueError("Unknown preference")
    return value


def read_options(row, policy):
    defaults = {name: next(iter(choices)) for name, (_, choices) in OPTIONS.items()}
    defaults["recently_used_projects"] = "3"
    defaults["auto_watch_on"] = []
    if row is None:
        defaults["no_self_notified"] = policy.get("default_users_no_self_notified", "1")
        defaults["auto_watch_on"] = (_list_values(policy["default_users_auto_watch_on"])
                                     if "default_users_auto_watch_on" in policy else list(WATCH)[:2])
        if not set(defaults["auto_watch_on"]) <= WATCH.keys():
            raise ValueError("Unknown default watch event")
        defaults.update(dict.fromkeys(QUERY_KEYS, ""))
        defaults[TOOLBAR] = DEFAULT_LANGUAGES
        return defaults
    defaults["no_self_notified"] = "0"
    try:
        sections = _sections(row["others"])
        for key, section in sections.items():
            if key in defaults:
                defaults[key] = _value(key, section[len(key) + 2:].strip())
    except ValueError:
        return None
    for key in QUERY_KEYS:
        defaults[key] = _scalar(sections, key)
    defaults[TOOLBAR] = _scalar(sections, TOOLBAR) or DEFAULT_LANGUAGES
    return defaults


def extract_options(pref, current, queries):
    changes = {}
    for key in list(pref):
        if key in ("hide_mail", "time_zone"):
            continue
        if current is None:
            raise ProjectUnavailable
        if key not in current:
            raise InvalidProjectQuery
        value = pref.pop(key)
        if key in QUERY_KEYS:
            if type(value) is int:
                value = str(value)
            if not isinstance(value, str):
                raise InvalidProjectQuery
            if value and value not in queries.get(key, {}):
                raise ProjectUnavailable
        elif key == TOOLBAR:
            if not isinstance(value, str) or len(value) > 4096:
                raise InvalidProjectQuery
            value = supported_languages(value)
        elif key == "auto_watch_on":
            if not isinstance(value, list) or any(event and event not in WATCH for event in value):
                raise InvalidProjectQuery
            value = list(dict.fromkeys(filter(None, value)))
        elif key == "recently_used_projects":
            if not re.fullmatch("[0-9]{1,9}", value):
                raise InvalidProjectQuery
            value = str(int(value))
        elif value not in OPTIONS[key][1]:
            raise InvalidProjectQuery
        if value != current[key]:
            changes[key] = value
    return changes


def save_options(db, uid, changes):
    row = db.execute("SELECT others FROM user_preferences WHERE user_id=?", (uid,)).fetchone()
    sections = _sections(row[0])
    # UserPreference's before_save callback reads both attributes, applying the
    # standard My page layout only when the user has not arranged their page.
    sections.setdefault("my_page_layout", ":my_page_layout:\n  left:\n  - issuesassignedtome\n  right:\n  - issuesreportedbyme\n")
    sections.setdefault("my_page_settings", ":my_page_settings: {}\n")
    for key, value in changes.items():
        if key in ("auto_watch_on", "activity_scope"):
            body = "".join(f"\n- {item}" for item in value) or " []"
        elif key in QUERY_KEYS or key == TOOLBAR:
            # IDs and language tags were validated against the selectable values.
            body = " '" + value + "'"
        elif key in ("bookmarked_project_ids", "recently_used_project_ids"):
            body = " '" + ",".join(str(i) for i in value) + "'"
        elif key in ("recently_used_projects", "gantt_months", "gantt_zoom"):
            body = " " + value
        else:
            # Values come from OPTIONS. Match the Rails string type for check boxes.
            body = " '" + value + "'" if value in ("1", "0", "") else " " + value
        sections[key] = f":{key}:{body}\n"
    write_sections(db, uid, sections, row[0])


def write_sections(db, uid, sections, previous):
    raw = "---\n" + "".join(s if s.endswith("\n") else s + "\n" for s in sections.values())
    if len(raw) > 131072:
        raise InvalidProjectQuery
    if raw != previous:
        try:
            db.execute("UPDATE user_preferences SET others=? WHERE user_id=?", (raw, uid))
        except sqlite3.DataError as exc:
            # The encoded row, including other preference columns, can exceed the SQLite limit.
            if exc.sqlite_errorcode != sqlite3.SQLITE_TOOBIG:
                raise
            raise InvalidProjectQuery from exc
