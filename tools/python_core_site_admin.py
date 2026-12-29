# SPDX-License-Identifier: GPL-2.0-or-later
"""Local site administration and Redmine's scalar general settings."""

import re
from datetime import UTC, datetime
from hashlib import sha256
from html import escape

from python_catalog import MAX_ROWS, WriteOperation
from python_core_issue_bulk_form import page
from python_core_issue_list import _select
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, query_parameters
from python_core_time_html import _hidden
from python_core_user_editor import STYLE, YES_NO, admin_confirmation, verify_admin
from python_core_welcome import DEFAULT_TEXT
from python_core_wiki import MAX_TEXT
from python_core_wiki_render import _start
from python_core_writes import WriteResponse, check_form_request, decode_body, unique_fields
from python_news_detail_xml_route import _text as bounded_text

# Browsers expand newlines to CRLF and percent-encode both bytes on submission.
SETTINGS_LIMIT = MAX_TEXT * 6 + 32 * 1024
EDIT = "/settings/edit"
SITE_PATHS = {"/admin", "/settings", EDIT}
DEFAULTS = {
    "app_title": "Redmine", "welcome_text": DEFAULT_TEXT, "per_page_options": "25,50,100",
    "search_results_per_page": "10", "activity_days_default": "10", "feeds_limit": "15",
    "text_formatting": "common_mark", "cache_formatted_text": "0", "wiki_compression": "", "reactions_enabled": "1",
}
ORIGIN = {"host_name": "localhost:3000", "protocol": "http"}
NUMBERS = {
    "search_results_per_page": ("Search results per page", 1, 100),
    "activity_days_default": ("Days shown on project activity", 1, 3660),
    "feeds_limit": ("Items per feed", 0, MAX_ROWS),
}
CHOICES = {
    "text_formatting": ("Text formatting", {"common_mark": "CommonMark", "textile": "Textile", "": "Plain text"}),
    "cache_formatted_text": ("Cache formatted text in Rails", YES_NO),
    "wiki_compression": ("Wiki compression", {"": "None", "gzip": "Gzip"}),
    "reactions_enabled": ("Enable reactions", YES_NO),
}
SITE_STYLE = STYLE + """
.sections{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr));gap:.85rem}
.sections a{padding:1rem;border:1px solid #c5d5e1;border-radius:.6rem;color:#145992;background:#f8fbfd}
.sections a:hover,.sections a:focus-visible{background:#e8f3fa}
.sections span{display:block;color:#415e70;font-size:.92rem;margin-top:.45rem}
textarea{width:100%;box-sizing:border-box;resize:vertical}fieldset{min-width:0}
fieldset:disabled :is(input,select,textarea){color:#20364a;opacity:1}code{overflow-wrap:anywhere}
"""


def _index(projects, users, groups, roles, workflows, fields):
    sections = (
        (True, "/settings", "General settings", "Site identity, lists, feeds and formatting"),
        (projects, "/admin/projects", "Projects", "Review projects and their status"),
        (users, "/users", "Users", "Find accounts and review access"),
        (groups, "/groups", "Groups", "Review users and project memberships"),
        (roles, "/roles", "Roles and permissions", "Review project access rules"),
        (workflows, "/workflows", "Workflows", "Review transitions and field permissions"),
        (workflows, "/trackers", "Trackers", "Review issue types and their fields"),
        (workflows, "/issue_statuses", "Issue statuses", "Review issue states and progress"),
        (fields, "/custom_fields", "Custom fields", "Review fields and choices"),
        (fields, "/enumerations", "Enumerations", "Review priorities, activities and categories"),
    )
    parts = [_start("Administration", SITE_STYLE), '<h1>Administration</h1>',
             '<nav class="sections" aria-label="Administration">']
    for enabled, path, title, detail in sections:
        if enabled:
            parts.append(f'<a href="{path}"><strong>{title}</strong><span>{detail}</span></a>')
    return page(parts + ['</nav>'])


def _current(db, uid):
    defaults = DEFAULTS | ORIGIN
    marks = ",".join("?" for _ in defaults)
    rows = db.execute(f"SELECT name,value,updated_on FROM settings WHERE name IN ({marks}) LIMIT ?",
                      (*defaults, len(defaults) + 1)).fetchall()
    stored = {}
    for name, value, updated in rows:
        # Server collations can match names differing in case or trailing spaces.
        if name not in defaults or name in stored or not isinstance(value, str) or len(value.encode()) > MAX_TEXT:
            raise ValueError("Invalid or ambiguous general settings")
        stored[name] = (value, updated)
    revision = sha256(repr((uid, sorted(stored.items()))).encode()).hexdigest()
    values = defaults | {name: pair[0] for name, pair in stored.items()}
    if values["text_formatting"] == "none":
        values["text_formatting"] = ""
    if any(values[key] not in options for key, (_, options) in CHOICES.items()):
        raise ValueError("Unsupported general setting")
    return values, stored.keys(), revision


def _render(session, values, revision, writable, errors=()):
    parts = [_start("General settings", SITE_STYLE), '<a href="/admin">Administration</a><h1>General settings</h1>']
    if errors:
        parts.append('<ul role="alert">' + "".join(f"<li>{escape(error)}</li>" for error in errors) + '</ul>')
    if writable:
        parts.extend([f'<form action="{EDIT}" method="post">', _hidden("revision", revision)])
    else:
        parts.append('<p>Read only</p>')
    disabled = "" if writable else " disabled"
    parts.extend(['<div class="panels">', f'<fieldset{disabled}><legend>Site identity</legend>',
                  '<label>Application title<input name="settings[app_title]" maxlength="255" required '
                  f'value="{escape(values["app_title"])}"></label>',
                  f'<label>Welcome text<textarea name="settings[welcome_text]" rows="9">' + "\n"
                  + escape(values["welcome_text"]) + '</textarea></label>',
                  '<p>Configured site address (read only)<br><code>'
                  f'{escape(values["protocol"])}://{escape(values["host_name"])}</code></p></fieldset>',
                  f'<fieldset{disabled}><legend>Lists and feeds</legend>',
                  '<label>Items per page, separated by commas<input name="settings[per_page_options]" maxlength="512" '
                  f'value="{escape(values["per_page_options"])}" required></label>'])
    for name, (label, low, high) in NUMBERS.items():
        parts.append(f'<label>{label}<input type="number" min="{low}" max="{high}" name="settings[{name}]" '
                     f'value="{escape(values[name])}" required></label>')
    parts.append(f'</fieldset><fieldset{disabled}><legend>Content</legend>')
    for name, (label, options) in CHOICES.items():
        parts.append(_select(f"settings[{name}]", label, options, values[name]))
    parts.append('</fieldset></div>')
    if writable:
        parts.extend([admin_confirmation(session, EDIT, revision),
                      '<div class="actions"><button type="submit">Save changes</button> '
                      '<a href="/settings">Cancel</a></div></form>'])
    return page(parts, 422 if errors else 200)


def _validate(values):
    errors = []
    title = values["app_title"]
    if not title.strip() or len(title) > 255 or not title.isprintable():
        errors.append("Use a single line of up to 255 characters for the title.")
    welcome = values["welcome_text"].replace("\r\n", "\n").replace("\r", "\n")
    values["welcome_text"] = welcome
    try:
        bounded_text(welcome, MAX_TEXT)
        if "\x7f" in welcome:
            raise ValueError("Unexpected control character")
    except ValueError:
        errors.append("Use up to 48 KiB of welcome text without control characters.")
    sizes = [item.strip() for item in values["per_page_options"].split(",")]
    if (len(values["per_page_options"]) > 512 or not values["per_page_options"].isprintable()
            or len(sizes) > 100 or not all(re.fullmatch(r"[1-9][0-9]?|100", item) for item in sizes)):
        errors.append("Enter a comma-separated list of page sizes from 1 to 100.")
    for name, (label, low, high) in NUMBERS.items():
        value = values[name]
        if not re.fullmatch(r"0|[1-9][0-9]{0,3}", value) or not low <= int(value) <= high:
            errors.append(f"{label} must be between {low} and {high}.")
    for name, (_, options) in CHOICES.items():
        if values[name] not in options:
            raise InvalidProjectQuery
    return errors


def site_admin(database, path, method, query, headers, body, session, attempts, *, writable, projects, users,
               groups, roles, workflows, fields):
    post = method == "POST"
    params = query_parameters(query, {"tab"} if path != "/admin" else set())
    if params.get("tab", "general") != "general":
        raise InvalidProjectQuery
    if post:
        if not writable or path != EDIT:
            raise ProjectUnavailable
        check_form_request(headers, session.host)
        form = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields)
        if form.keys() != {"revision", "authenticity_token", "sudo_password"} | {f"settings[{k}]" for k in DEFAULTS}:
            raise InvalidProjectQuery
    with session.snapshot(database, WriteOperation.BROWSER_GENERAL_SETTINGS if post else None) as (db, caller):
        if not caller.admin:
            raise ProjectUnavailable
        if path == "/admin":
            return _index(projects, users, groups, roles, workflows, fields)
        current, stored, revision = _current(db, caller.uid)
        if not post:
            return _render(session, current, revision, writable)
        failure = verify_admin(session, attempts, caller, EDIT, form)
        if failure:
            return failure
        if form["revision"] != revision:
            return page([_start("Settings changed", SITE_STYLE), '<h1>Settings changed</h1>',
                         '<p role="alert">Nothing was saved. <a href="/settings">Review current settings</a></p>'], 409)
        values = {key: form[f"settings[{key}]"] for key in DEFAULTS}
        errors = _validate(values)
        if errors:
            return _render(session, current | values, revision, True, errors)
        stamp = datetime.now(UTC).replace(tzinfo=None).isoformat(" ")
        for name, value in values.items():
            if value == current[name]:
                continue
            if name in stored:
                if db.execute("UPDATE settings SET value=?,updated_on=? WHERE name=?", (value, stamp, name)).rowcount != 1:
                    raise ValueError("Setting changed during save")
            else:
                db.execute("INSERT INTO settings(name,value,updated_on) VALUES(?,?,?)", (name, value, stamp))
    return WriteResponse(302, location=b"/settings?tab=general")
