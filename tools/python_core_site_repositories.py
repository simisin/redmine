# SPDX-License-Identifier: GPL-2.0-or-later
"""Repository settings and a bounded subset of Rails commit rule serialization."""

import json
import re
from html import escape

from python_catalog import MAX_ROWS
from python_core_custom_fields import _list_values, _literal
from python_core_issue_list import _select
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery
from python_core_site_fields import fields, service_key, validate_key, yaml_array
from python_core_user_editor import YES_NO, _checks
from python_trackers_route import _id, _text

KEY = "sys_api_key"
SCM = "enabled_scm"
GROUP = "settings[enabled_scm][]"
RULES = "commit_update_keywords"
LIMIT = "repository_log_display_limit"
REF = "commit_ref_keywords"
ACTIVITY = "commit_logtime_activity_id"
ATTRS = ("keywords", "if_tracker_id", "status_id", "done_ratio")
EMPTY = ("", "", "0", "")
MAX_RULES = 32
FLAGS = {"autofetch_changesets": "Fetch changes automatically in Rails",
         "sys_api_enabled": "Enable repository management service in Rails",
         "commit_logs_formatting": "Format commit messages", "commit_cross_project_ref": "Allow cross-project references",
         "commit_logtime_enabled": "Log time from commits in Rails"}
DEFAULTS = {SCM: ("Subversion", "Mercurial", "Cvs", "Bazaar", "Git"), KEY: "", RULES: (), LIMIT: "100",
            REF: "refs,references,IssueID", ACTIVITY: "0", "autofetch_changesets": "1", "sys_api_enabled": "0",
            "commit_logs_formatting": "1", "commit_cross_project_ref": "0", "commit_logtime_enabled": "0"}
SYSTEMS = {k: k for k in (*DEFAULTS[SCM], "Filesystem")}
NULLABLE = {KEY, REF}


def choices(db, current):
    def catalog(sql):
        return {str(_id(k)): _text(v, required=True) for k, v in bounded_rows(db, sql + " ORDER BY position,id", (), MAX_ROWS)}

    steps = db.execute("SELECT value FROM settings WHERE name='issue_done_ratio_interval' LIMIT 2").fetchall()
    step = steps[0][0] if steps else "10"
    if len(steps) > 1 or step not in ("5", "10"):
        raise ValueError("Invalid progress interval")
    activities = catalog("SELECT id,name FROM enumerations WHERE type='TimeEntryActivity' AND project_id IS NULL AND active=TRUE")
    return {"key": bool(current[KEY]), "count": min(len(current[RULES]) + 1, MAX_RULES),
            ACTIVITY: {"0": "Default"} | activities,
            "if_tracker_id": {"": "All"} | catalog("SELECT id,name FROM trackers"),
            "status_id": {"0": "Unchanged"} | catalog("SELECT id,name FROM issue_statuses"),
            "done_ratio": {"": "Unchanged"} | {str(p): f"{p}%" for p in range(0, 101, int(step))}}


def decode(name, raw):
    if name == SCM:
        return tuple(_list_values(raw))
    if name != RULES:
        return raw or ""
    if raw in ("", "--- []\n"):
        return ()
    lines = raw.splitlines()
    if not lines or lines[0] != "---" or len(lines) < 2:
        raise ValueError("Invalid commit rule list")
    rows = []
    for line in lines[1:]:
        match = re.fullmatch(r"(- |  )([a-z_]+): (.+)", line)
        if not match or match[2] not in ATTRS:
            raise ValueError("Unsupported commit rule")
        if match[1] == "- ":
            rows.append({})
        if not rows or len(rows) > MAX_RULES or match[2] in rows[-1]:
            raise ValueError("Invalid commit rule")
        rows[-1][match[2]] = "" if match[3] in ("''", '""') else _literal(match[3])
    return tuple(tuple(row.get(k, default) for k, default in zip(ATTRS, EMPTY)) for row in rows)


def encode(name, value):
    if name == SCM:
        return "---" + yaml_array(value)
    if name != RULES:
        return value
    if not value:
        return "--- []\n"
    return "---\n" + "".join("- " + "\n  ".join(
        f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in zip(ATTRS, row) if v
    ) + "\n" for row in value)


def unchanged(name, before, after):
    return set(before) == set(after) if name == SCM else before == after


def supported(values, options):
    return (len(set(values[SCM])) == len(values[SCM]) and set(values[SCM]) <= SYSTEMS.keys()
            and all(values[k] in YES_NO for k in FLAGS) and values[ACTIVITY] in options[ACTIVITY]
            and all(row[0].strip() and all(v in options[k] for k, v in zip(ATTRS[1:], row[1:])) for row in values[RULES]))


def _name(index, attr):
    return f"settings[{RULES}][{index}][{attr}]"


def submitted(pairs, options):
    scalar = DEFAULTS.keys() - {SCM, RULES}
    names = [f"settings[{k}]" for k in scalar]
    indexes = range(options["count"])
    names.extend(_name(i, key) for i in indexes for key in ATTRS)
    form = fields(pairs, names, [GROUP])
    values = {k: form[f"settings[{k}]"] for k in scalar}
    values[SCM] = form[GROUP]
    rows = [tuple(form[_name(i, k)] for k in ATTRS) for i in indexes]
    values[RULES] = tuple(row for row in rows if row[0].strip())
    if not supported(values, options):
        raise InvalidProjectQuery
    errors = validate_key(values, "sys_api", options["key"])
    if not re.fullmatch(r"[1-9][0-9]{0,4}", values[LIMIT]):
        errors.append("Use a file history limit between 1 and 99999.")
    words = [values[REF], *(row[0] for row in values[RULES])]
    if (any(len(s) > 255 or not s.isprintable() for s in words)
            or sum(len(s.split(",")) for s in words) > 256):
        errors.append("Use up to 256 keywords and 255 printable characters per field.")
    if errors:
        # Preserve blank rows and indexes until a valid submission commits the new list.
        values[RULES] = tuple(rows)
    return values, errors


def controls(values, options, disabled):
    parts = [f'<div class="panels"><fieldset{disabled}><legend>Repositories</legend>',
             _checks(GROUP, SYSTEMS, values[SCM]), service_key(KEY, options["key"]),
             f'<label>File history limit<input type="number" min="1" max="99999" required name="settings[{LIMIT}]" '
             f'value="{escape(values[LIMIT])}"></label></fieldset>',
             f'<fieldset{disabled}><legend>Commits</legend>']
    for name, label in FLAGS.items():
        parts.append(_select(f"settings[{name}]", label, YES_NO, values[name]))
    parts.extend([_select(f"settings[{ACTIVITY}]", "Time activity", options[ACTIVITY], values[ACTIVITY]),
                  f'<label>Reference keywords<input name="settings[{REF}]" maxlength="255" value="{escape(values[REF])}"></label>',
                  '</fieldset></div><h2>Commit update rules</h2>',
                  '<p>Clear keywords to delete a rule. Save to add another row (up to 32). '
                  'Python imports link issues without changing status or logging time.</p>'])
    for i, row in enumerate((*values[RULES], EMPTY)[:options["count"]]):
        parts.append(f'<fieldset{disabled}><legend>Rule {i + 1}</legend><label>Keywords<input maxlength="255" '
                     f'name="{_name(i, "keywords")}" value="{escape(row[0])}"></label>')
        for k, label, value in zip(ATTRS[1:], ("Tracker", "Status", "Progress"), row[1:]):
            parts.append(_select(_name(i, k), label, options[k], value))
        parts.append('</fieldset>')
    return parts
