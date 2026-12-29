# SPDX-License-Identifier: GPL-2.0-or-later
"""Local site administration and Redmine site preferences."""

import hmac
import re
from datetime import UTC, datetime
from hashlib import sha256
from html import escape

import python_core_site_attachments as attachments
import python_core_site_auth as authentication
import python_core_site_display as display
import python_core_site_integrations as integrations
import python_core_site_issues as issue_prefs
import python_core_site_mail_handler as mail_handler
import python_core_site_notifications as notifications
import python_core_site_repositories as repositories
import python_core_site_projects as project_prefs
import python_core_site_timelog as time_prefs
import python_core_site_users as user_prefs
from python_catalog import MAX_ROWS, WriteOperation
from python_core_browser_sessions import BrowserRedirect
from python_core_issue_bulk_form import page
from python_core_issue_list import _select
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, query_parameters
from python_core_time_html import _hidden
from python_core_user_editor import STYLE, YES_NO, admin_confirmation, verify_admin
from python_core_user_mail import enqueue_settings, enqueue_test
from python_core_welcome import DEFAULT_TEXT
from python_core_wiki import MAX_TEXT
from python_core_wiki_render import _start, theme_style
from python_core_writes import WriteResponse, check_form_request, decode_body, unique_fields
from python_news_detail_xml_route import _text as bounded_text

# Browsers expand newlines to CRLF and percent-encode both bytes on submission.
SETTINGS_LIMIT = MAX_TEXT * 6 + 32 * 1024
EDIT = "/settings/edit"
TABS = {"general": "General settings", "display": "Display settings",
        "authentication": "Authentication settings", "integrations": "Integration settings", "projects": "Project settings",
        "users": "User settings", "issues": "Issue tracking settings",
        "timelog": "Time tracking settings", "attachments": "Attachment settings",
        "notifications": "Email notifications", "mail_handler": "Incoming mail", "repositories": "Repositories"}
SCALAR = {"display": display, "attachments": attachments, "integrations": integrations}
STRUCTURED = {"projects": project_prefs, "users": user_prefs, "timelog": time_prefs, "issues": issue_prefs,
              "authentication": authentication, "mail_handler": mail_handler, "notifications": notifications,
              "repositories": repositories}
SECURITY_TABS = {"authentication", "integrations", "mail_handler", "repositories"}
META = {"revision", "authenticity_token", "sudo_password"}
TEST_EMAIL = "/admin/test_email"
SITE_PATHS = {"/admin", "/settings", EDIT, TEST_EMAIL}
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
.tabs{display:flex;flex-wrap:wrap;gap:1rem;margin-bottom:1rem}.tabs [aria-current]{font-weight:bold}
.choices input{width:auto;margin-right:.5rem}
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


def _current(db, uid, tab, secret):
    editor = STRUCTURED.get(tab)
    defaults = editor.DEFAULTS if editor else SCALAR[tab].DEFAULTS if tab in SCALAR else DEFAULTS | ORIGIN
    nullable_names = editor.NULLABLE if editor else attachments.EXTENSIONS if tab == "attachments" else ()
    marks = ",".join("?" for _ in defaults)
    rows = db.execute(f"SELECT name,value,updated_on FROM settings WHERE name IN ({marks}) LIMIT ?",
                      (*defaults, len(defaults) + 1)).fetchall()
    stored = {}
    for name, value, updated in rows:
        # Server collations can match names differing in case or trailing spaces.
        nullable = value is None and name in nullable_names
        if name not in defaults or name in stored or not (nullable or isinstance(value, str) and len(value.encode()) <= MAX_TEXT):
            raise ValueError("Invalid or ambiguous site settings")
        stored[name] = (value, updated)
    values = defaults.copy()
    for name, (raw, _) in stored.items():
        if tab == "attachments" and name in attachments.EXTENSIONS:
            raw = attachments.normalize(raw)
        values[name] = editor.decode(name, raw) if editor else raw
    if tab == "general" and values["text_formatting"] == "none":
        values["text_formatting"] = ""
    if tab == "display":
        language = display.LOCALES.get(values["default_language"].lower())
        if language:
            values["default_language"] = language.stem
    options = editor.choices(db, values) if editor else None
    revision = hmac.new(secret, repr((uid, tab, sorted(stored.items()), options)).encode(), sha256).hexdigest()
    return values, stored.keys(), revision, options


def _general_controls(values, disabled):
    parts = ['<div class="panels">', f'<fieldset{disabled}><legend>Site identity</legend>',
             '<label>Application title<input name="settings[app_title]" maxlength="255" required '
             f'value="{escape(values["app_title"])}"></label>',
             f'<label>Welcome text<textarea name="settings[welcome_text]" rows="9">' + "\n"
             + escape(values["welcome_text"]) + '</textarea></label>',
             '<p>Configured site address (read only)<br><code>'
             f'{escape(values["protocol"])}://{escape(values["host_name"])}</code></p></fieldset>',
             f'<fieldset{disabled}><legend>Lists and feeds</legend>',
             '<label>Items per page, separated by commas<input name="settings[per_page_options]" maxlength="512" '
             f'value="{escape(values["per_page_options"])}" required></label>']
    for name, (label, low, high) in NUMBERS.items():
        parts.append(f'<label>{label}<input type="number" min="{low}" max="{high}" name="settings[{name}]" '
                     f'value="{escape(values[name])}" required></label>')
    parts.append(f'</fieldset><fieldset{disabled}><legend>Content</legend>')
    for name, (label, options) in CHOICES.items():
        parts.append(_select(f"settings[{name}]", label, options, values[name]))
    parts.append('</fieldset></div>')
    return parts


def _action(tab):
    return EDIT if tab == "general" else EDIT + "?tab=" + tab


def _render(session, values, revision, writable, errors=(), *, tab, options):
    title = TABS[tab]
    parts = [_start(title, SITE_STYLE + theme_style(values.get("ui_theme"))),
             f'<a href="/admin">Administration</a><h1>{title}</h1>', '<nav class="tabs" aria-label="Settings">']
    for key, label in TABS.items():
        active = ' aria-current="page"' if tab == key else ""
        parts.append(f'<a href="/settings?tab={key}"{active}>{label}</a>')
    parts.append("</nav>")
    if errors:
        parts.append('<ul role="alert">' + "".join(f"<li>{escape(error)}</li>" for error in errors) + '</ul>')
    action = _action(tab)
    if writable:
        parts.extend([f'<form action="{action}" method="post">', _hidden("revision", revision)])
    else:
        parts.append('<p>Read only</p>')
    disabled = "" if writable else " disabled"
    if tab in STRUCTURED:
        parts.extend(STRUCTURED[tab].controls(values, options, disabled))
    elif tab in SCALAR:
        parts.extend(SCALAR[tab].controls(values, disabled))
    else:
        parts.extend(_general_controls(values, disabled))
    if writable:
        parts.extend([admin_confirmation(session, action, revision),
                      '<div class="actions"><button type="submit">Save changes</button> '
                      f'<a href="/settings?tab={tab}">Cancel</a></div></form>'])
        if tab == "notifications":
            parts.extend([f'<form action="{TEST_EMAIL}" method="post">', _hidden("revision", revision),
                          '<p>Send a test to your primary address using saved settings.</p>',
                          admin_confirmation(session, TEST_EMAIL, revision),
                          '<button type="submit">Queue test email</button></form>'])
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
               groups, roles, workflows, fields, authenticator):
    post = method == "POST"
    test = path == TEST_EMAIL
    params = query_parameters(query, {"tab"} if path in ("/settings", EDIT) else set())
    tab = "notifications" if test else params.get("tab", "general")
    editor = STRUCTURED.get(tab)
    operation = None
    proof = {}
    if tab not in TABS:
        raise InvalidProjectQuery
    if post:
        if not writable or path not in (EDIT, TEST_EMAIL):
            raise ProjectUnavailable
        check_form_request(headers, session.host)
        pairs = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=1024)
        meta = unique_fields([(k, v) for k, v in pairs if k in META])
        inputs = [(k, v) for k, v in pairs if k not in META]
        operation = WriteOperation.BROWSER_GENERAL_SETTINGS
        if test and inputs:
            raise InvalidProjectQuery
        if test or tab in SECURITY_TABS:
            operation = WriteOperation.BROWSER_SECURITY_SETTINGS
        if editor is authentication:
            confirmation = {"confirm_unpair", "twofa_code"}
            proof = unique_fields([(k, v) for k, v in inputs if k in confirmation])
            inputs = [(k, v) for k, v in inputs if k not in confirmation]
            if session.factor_admin and proof.get("confirm_unpair") == "1":
                operation = WriteOperation.BROWSER_DISABLE_TWOFA
        if meta.keys() != META:
            raise InvalidProjectQuery
        if not editor:
            form = unique_fields(inputs)
            defaults = SCALAR[tab].DEFAULTS if tab in SCALAR else DEFAULTS
            if form.keys() != {f"settings[{k}]" for k in defaults}:
                raise InvalidProjectQuery
    with session.snapshot(database, operation) as (db, caller):
        if not caller.admin:
            raise ProjectUnavailable
        if path == "/admin":
            return _index(projects, users, groups, roles, workflows, fields)
        current, stored, revision, options = _current(db, caller.uid, tab, session.secret)
        if post:
            failure = verify_admin(session, attempts, caller, TEST_EMAIL if test else _action(tab), meta)
            if failure:
                return failure
            if meta["revision"] != revision:
                return page([_start("Settings changed", SITE_STYLE), '<h1>Settings changed</h1>',
                             f'<p role="alert">Nothing was saved. <a href="/settings?tab={tab}">Review current settings</a></p>'], 409)
        if editor:
            if not editor.supported(current, options):
                raise ValueError("Unsupported site defaults")
        else:
            choices = SCALAR[tab].CHOICES if tab in SCALAR else CHOICES
            if any(current[k] not in allowed for k, (_, allowed) in choices.items()):
                raise ValueError("Unsupported site setting")
        if not post:
            return _render(session, current, revision, writable, tab=tab, options=options)
        if test:
            enqueue_test(db, caller.uid, caller.user["login"])
            return page([_start("Test email", SITE_STYLE), '<h1>Test email queued</h1>',
                         '<a href="/settings?tab=notifications">Email notifications</a>'], 202)
        if editor:
            values, errors = editor.submitted(inputs, options)
        else:
            values = {key: form[f"settings[{key}]"] for key in defaults}
            errors = SCALAR[tab].validate(values) if tab in SCALAR else _validate(values)
        if not errors and editor is authentication:
            errors = authentication.apply_policy(db, caller.user, current, values, options, proof, attempts,
                                                 authenticator, session.factor_admin)
        if errors:
            return _render(session, current | (values or {}), revision, True, errors, tab=tab, options=options)
        stamp = datetime.now(UTC).replace(tzinfo=None).isoformat(" ")
        changes = []
        for name, value in values.items():
            if editor:
                if editor.unchanged(name, current[name], value):
                    continue
                value = editor.encode(name, value)
            elif value == current[name]:
                continue
            changes.append(name)
            if name in stored:
                if db.execute("UPDATE settings SET value=?,updated_on=? WHERE name=?", (value, stamp, name)).rowcount != 1:
                    raise ValueError("Setting changed during save")
            else:
                db.execute("INSERT INTO settings(name,value,updated_on) VALUES(?,?,?)", (name, value, stamp))
        if tab in SECURITY_TABS:
            enqueue_settings(db, caller.user["login"], changes)
        if editor is authentication and "twofa" in changes and values["twofa"] == "0" and options:
            return BrowserRedirect("/login", b"")
    return WriteResponse(302, location=("/settings?tab=" + tab).encode())
