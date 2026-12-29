# SPDX-License-Identifier: GPL-2.0-or-later
"""Administrator HTML account forms on a standalone Redmine database."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from html import escape
from urllib.parse import urlencode

from python_catalog import MAX_ROWS, MAX_VALUES, WriteOperation
from python_core_custom_fields import FORMATS
from python_core_issue_bulk_form import page, token_input
from python_core_issues import editor_snapshot
from python_core_issue_fields import check_custom, custom_html, field_choices
from python_core_issue_list import _select
from python_core_locale import LOCALES
from python_core_membership_writes import assignment_revision, bounded_rows
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, field_owner, query_parameters
from python_core_time_html import TIME_STYLE, _hidden
from python_core_time_policy import ZONES, local_day
from python_core_query_defaults import query_choices
from python_core_toolbar import supported_languages
from python_core_user_policy import user_policy
from python_core_user_preferences import OPTIONS, TOOLBAR, WATCH, extract_options, read_options, save_options
from python_core_user_writes import _form_user, load_account, save_account, user_attributes
from python_core_wiki_render import _start
from python_core_write_fields import _values, field_default
from python_core_writes import (
    WriteResponse, check_form_request, decode_body, form_action, identifier, unique_fields, validation_messages,
)
from python_trackers_route import _id

STYLE = TIME_STYLE + """
main{max-width:65rem}.panels{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr));gap:1rem}
fieldset{display:grid;align-content:start;gap:.8rem;background:#f8fbfd;border-radius:.6rem;padding:1rem}
legend{color:#214961}label{display:grid;gap:.3rem;overflow-wrap:anywhere}
fieldset p{margin:0;color:#415e70;font-size:.92rem}select,input{min-width:0;background:white}
.choices{display:grid;gap:.6rem;max-height:14rem;overflow:auto}
.choices label{display:flex;align-items:center;font-weight:400}
input[type=checkbox]{width:1.2rem;height:1.2rem;flex:none;accent-color:#15685e}
.actions{padding:.8rem 0}.actions button+button{background:white;color:#145992}
[role=alert]{padding:.7rem 1rem;border-left:.25rem solid #a32a23;background:#fff4ed}
"""
NOTICES = {"all": "All events", "selected": "Selected projects", "only_my_events": "Issues I follow or work on",
           "only_assigned": "Issues assigned to me", "only_owner": "Issues I reported",
           "only_my_watches": "Watched issues", "none": "None"}
YES_NO = {"0": "No", "1": "Yes"}


def principal_controls(db, uid, today, model, *, visible_roles=None, personal=False, registration=None):
    values = defaultdict(list)
    for fid, value in bounded_rows(db, """
        SELECT custom_field_id,value FROM custom_values
        WHERE customized_type=? AND customized_id=? ORDER BY id
    """, (field_owner(model), uid)):
        if value:
            values[fid].append(value)
    # My account uses editability, independent of visibility on public profiles.
    scope = "AND editable=TRUE" if personal else ""
    if registration is not None:
        scope = "AND (editable=TRUE OR is_required=TRUE)" if registration else "AND is_required=TRUE"
    fields = bounded_rows(db, f"""
        SELECT id,name,field_format,multiple,is_required,default_value,custom_fields.regexp,format_store,possible_values,visible,
               min_length,max_length
        FROM custom_fields WHERE type=? {scope} ORDER BY position,id
    """, (model + "CustomField",), MAX_ROWS)
    controls = {}
    count = 0
    for field in fields:
        fid = _id(field["id"])
        if visible_roles is not None and not field["visible"] and not any(
                r[0] in visible_roles for r in db.execute("SELECT role_id FROM custom_fields_roles WHERE custom_field_id=?", (fid,))):
            continue
        kind = field["field_format"]
        if kind not in FORMATS or kind in ("attachment", "user", "version") or field["regexp"]:
            continue
        choices = field_choices(db, None, None, field)
        if field["multiple"] and choices is None:
            continue
        count += len(choices or {})
        if count > MAX_VALUES:
            raise ValueError("Too many custom field options")
        current = values[fid] if uid else list(filter(None, [field_default(field, today)]))
        controls[fid] = (dict(field), choices, current, field["is_required"])
    return controls


@dataclass
class Editor:
    uid: int | None
    own: bool
    user: dict
    pref: dict
    options: dict | None
    policy: dict
    controls: dict
    sources: dict
    groups: dict
    projects: dict
    queries: dict
    revision: str
    forced: bool
    show_memberships: bool = False
    show_emails: bool = False
    reset_form: str = ""


def _editor(db, caller, uid, old, address, groups, *, personal=False):
    policy = user_policy(db)
    forced = db.execute("SELECT 1 FROM settings WHERE name='force_default_language_for_loggedin' AND value='1'").fetchone()
    prefs = bounded_rows(db, "SELECT hide_mail,time_zone,others FROM user_preferences WHERE user_id=?", (uid,), 1)
    row = dict(prefs[0]) if prefs else None
    pref = dict(row) if row else {"time_zone": policy.get("default_users_time_zone", ""),
                                 "hide_mail": policy.get("default_users_hide_mail", "1")}
    options = read_options(row, policy)
    today = local_day(db, caller.uid, datetime.now(UTC)) if not uid else None
    controls = principal_controls(db, uid, today, "User", personal=personal)
    sources = {}
    if not personal:
        sources = {str(_id(k)): v for k, v in bounded_rows(db, "SELECT id,name FROM auth_sources ORDER BY name,id", ())}
    user = dict(old, mail=address["address"] if address else "")
    if not uid:
        user.update(language=policy.get("default_language", "en"),
                    mail_notification=policy.get("default_notification_option", "only_assigned"))
    group_names, projects = {}, {}
    if uid and groups:
        group_names = {str(_id(k)): name for k, name in bounded_rows(db, """
            SELECT id,lastname FROM users WHERE type='Group' ORDER BY lastname,id
        """, (), MAX_ROWS)}
        user["group_ids"] = [str(gid) for gid, in bounded_rows(db, """
            SELECT group_id FROM groups_users WHERE user_id=? ORDER BY group_id
        """, (uid,), MAX_ROWS)]
        if not set(user["group_ids"]) <= group_names.keys():
            raise ValueError("Unsupported group membership")
    if uid:
        user["notified_project_ids"] = []
        for pid, name, enabled in bounded_rows(db, """
            SELECT p.id,p.name,m.mail_notification FROM members m JOIN projects p ON p.id=m.project_id
            WHERE m.user_id=? AND p.status<>9 ORDER BY p.lft,p.id
        """, (uid,), MAX_ROWS):
            projects[str(_id(pid))] = name
            if enabled:
                user["notified_project_ids"].append(str(pid))
    queries = query_choices(db, uid) if options is not None else {}
    state = (caller.uid, uid, user, pref, controls, group_names, projects, queries, sources, policy, bool(forced))
    revision = sha256(repr(state).encode()).hexdigest()
    return Editor(uid, uid == caller.uid, user, pref, options, policy, controls, sources,
                  group_names, projects, queries, revision, bool(forced))


def _choice(name, title, choices, current):
    value = str(current) if current is not None else ""
    return _select(name, title, choices if value in choices else {**choices, value: value or "Default"}, value)


def _checks(name, choices, selected):
    parts = [_hidden(name, ""), '<div class="choices">']
    for key, title in choices.items():
        checked = " checked" if key in selected else ""
        parts.append(f'<label><input type="checkbox" name="{name}" value="{escape(key)}"{checked}>{escape(title)}</label>')
    return "".join(parts) + "</div>"


def language_controls(editor):
    parts = []
    if not editor.forced:
        languages = {"": "Default", **{p.stem: p.stem for p in LOCALES.values()}}
        parts.append(_choice("user[language]", "Language", languages, editor.user.get("language")))
    return parts


def _default_controls(editor):
    parts = []
    for key, label in (("default_issue_query", "Default issue query"), ("default_project_query", "Default project query")):
        if key not in editor.queries:
            parts.append(f"<p>{label} has too many choices. Edit it in Rails.</p>")
            continue
        choices = editor.queries[key]
        current = editor.options[key]
        parts.append(f'<label>{label}<select name="pref[{key}]">')
        if current and current not in choices:
            # Disabled options are not submitted. Preserve the old ID until a replacement is chosen.
            parts.append('<option disabled selected>Unavailable</option>')
        parts.append('<option value="">None</option>')
        for public, group in ((True, "For all users"), (False, "My queries" if editor.own else "For this user")):
            items = [f'<option value="{qid}"{" selected" if qid == current else ""}>{escape(name)}</option>'
                     for qid, (name, shared) in choices.items() if shared == public]
            if items:
                parts.extend([f'<optgroup label="{group}">', *items, "</optgroup>"])
        parts.append("</select></label>")
    languages = editor.options[TOOLBAR]
    if len(languages) <= 4096 and supported_languages(languages) == languages:
        parts.append('<label>Code block languages<input type="text" maxlength="4096" '
                     f'name="pref[toolbar_language_options]" value="{escape(languages)}"></label>'
                     '<p>Separate languages with commas. Leave blank to use the defaults.</p>')
    else:
        parts.append("<p>Edit the current code block languages in Rails.</p>")
    return parts


def preference_controls(editor, notify=False):
    user, pref = editor.user, editor.pref
    parts = []
    parts.append('<fieldset><legend>Notifications</legend>')
    notices = NOTICES if editor.projects else {k: v for k, v in NOTICES.items() if k != "selected"}
    parts.append(_choice("user[mail_notification]", "Email notifications", notices, user.get("mail_notification")))
    if editor.projects:
        parts.append('<p>Projects for the selected projects option</p>')
        parts.append(_checks("user[notified_project_ids][]", editor.projects, user["notified_project_ids"]))
    if not editor.own:
        parts.append(_choice("send_information", "Send sign-in instructions", YES_NO, int(notify)))
        parts.append('<p>Instructions never contain passwords. Use password recovery to set a generated password.</p>')
    options = editor.options
    if options is not None:
        for key in ("no_self_notified", "notify_about_high_priority_issues"):
            parts.append(_choice(f"pref[{key}]", *OPTIONS[key], options[key]))
        parts.append('<p>Watch automatically</p>')
        parts.append(_checks("pref[auto_watch_on][]", WATCH, options["auto_watch_on"]))
    parts.append('</fieldset><fieldset><legend>Preferences</legend>')
    parts.append(_choice("pref[hide_mail]", "Hide email address", YES_NO, pref["hide_mail"]))
    zones = {"": "Default", "UTC": "UTC", **dict(sorted((zone, zone) for zone in ZONES))}
    parts.append(_choice("pref[time_zone]", "Time zone", zones, pref["time_zone"]))
    if options is not None:
        parts.extend(_default_controls(editor))
        for key in ("comments_sorting", "textarea_font", "history_default_tab", "warn_on_leaving_unsaved"):
            parts.append(_choice(f"pref[{key}]", *OPTIONS[key], options[key]))
        parts.append('<label>Recently used projects<input type="number" min="0" max="999999999" required '
                     f'name="pref[recently_used_projects]" value="{options["recently_used_projects"]}"></label>')
    else:
        parts.append("<p>Additional preferences must be edited in Rails.</p>")
    parts.append("</fieldset>")
    return parts


def user_field_controls(editor):
    if not editor.controls:
        return []
    parts = ["<fieldset><legend>Custom fields</legend>"]
    parts.extend(_hidden(f"user[custom_field_values][{fid}][]", "")
                 for fid, (field, _, _, _) in editor.controls.items() if field["multiple"])
    parts.extend([custom_html(editor.controls, model="user"), "</fieldset>"])
    return parts


def admin_confirmation(session, action, revision, method="post"):
    if not session:
        return ""
    return (token_input(session, form_action(action, method, revision))
            + '<label>Your current password<input type="password" name="sudo_password" '
              'autocomplete="current-password" required></label>')


def verify_admin(session, attempts, caller, action, meta, method="post"):
    session.check_form_token(form_action(action, method, meta.get("revision", "")),
                             meta.get("authenticity_token", ""))
    password = meta.get("sudo_password", "")
    if not 1 <= len(password) <= 1024:
        raise ProjectUnavailable
    status = attempts.verify(caller.user["login"], password, caller.user)
    if status != 200:
        message = "Try again later." if status == 429 else "Check your current password."
        section = action.split("/")[1]
        if section not in ("admin", "settings", "users", "groups", "roles", "workflows", "trackers", "issue_statuses",
                           "custom_fields", "enumerations"):
            section = "users"
        back = f'<a href="/{section}">Return to {section.replace("_", " ")}</a>'
        return page([_start("Verification failed", STYLE), f'<p role="alert">{message}</p>', back],
                    429 if status == 429 else 403)


def _render(editor, messages=(), notify=False, session=None):
    user = editor.user
    title = "Edit user" if editor.uid else "New user"
    action = f"/users/{editor.uid}" if editor.uid else "/users"
    parts = [_start(title, STYLE), '<a href="/users">Users</a>', f'<h1>{title}</h1>']
    if editor.uid and editor.show_emails:
        parts.append(f'<nav><a href="{action}/email_addresses">Additional email addresses</a></nav>')
    if editor.uid and editor.show_memberships:
        parts.append(f'<nav><a href="{action}/edit?tab=memberships">Projects</a></nav>')
    if messages:
        parts.append('<div role="alert"><strong>Check the form</strong><ul>')
        parts.extend(f"<li>{escape(message)}</li>" for message in messages)
        parts.append("</ul></div>")
    parts.extend([f'<form action="{action}" method="post" autocomplete="off">', _hidden("revision", editor.revision)])
    if editor.uid:
        parts.append(_hidden("_method", "put"))
    parts.append('<div class="panels"><fieldset><legend>Account</legend>')
    for key, label, limit in (("login", "Login", 60), ("firstname", "First name", 30),
                              ("lastname", "Last name", 255), ("mail", "Email", 254)):
        kind = "email" if key == "mail" else "text"
        value = escape(user.get(key) or "")
        parts.append(f'<label>{label}<input type="{kind}" name="user[{key}]" value="{value}" '
                     f'maxlength="{limit}" required></label>')
    parts.extend(language_controls(editor))
    if not editor.own:
        parts.append(_choice("user[admin]", "Administrator", YES_NO, user.get("admin", 0)))
        parts.append(_choice("user[status]", "Status", {"1": "Active", "2": "Registered", "3": "Locked"},
                             user.get("status", 1)))
    parts.append('</fieldset><fieldset><legend>Authentication</legend>')
    if editor.sources:
        parts.append(_choice("user[auth_source_id]", "Authentication source",
                             {"": "Internal", **editor.sources}, user.get("auth_source_id")))
    minimum = escape(str(editor.policy.get("password_min_length", "8")))
    rules = escape(", ".join(editor.policy["classes"]))
    hint = f" Include {rules}." if rules else ""
    parts.append(f'<p>Internal passwords require at least {minimum} characters.{hint}</p>')
    if editor.uid:
        parts.append('<p>Leave the password blank to keep the current one.</p>')
    parts.append(_choice("user[generate_password]", "Generate a password", YES_NO, user.get("generate_password", 0)))
    for key, label in (("password", "Password"), ("password_confirmation", "Confirm password")):
        parts.append(f'<label>{label}<input type="password" name="user[{key}]" autocomplete="new-password"></label>')
    parts.append(_choice("user[must_change_passwd]", "Require a new password at next sign-in",
                         YES_NO, user.get("must_change_passwd", 0)))
    if editor.uid:
        parts.append('<p>Two-factor authentication is ' + ("active" if user["twofa_scheme"] else "inactive") + '.</p>')
    parts.append("</fieldset>")
    parts.extend(preference_controls(editor, notify))
    if editor.groups:
        parts.extend(["<fieldset><legend>Groups</legend>", _checks("user[group_ids][]", editor.groups, user["group_ids"]),
                      "</fieldset>"])
    parts.extend(user_field_controls(editor))
    parts.extend(['</div>', admin_confirmation(session, action, editor.revision), '<div class="actions">'])
    if editor.uid:
        parts.append('<button type="submit">Save</button>')
    else:
        parts.append('<button type="submit">Create</button>'
                     '<button type="submit" name="continue" value="1">Create and continue</button>')
    parts.append('<a href="/users">Cancel</a></div></form>')
    parts.append(editor.reset_form)
    return page(parts, 422 if messages else 200)


def _submission(pairs, session=None):
    meta = {"revision", "_method", "continue"}
    if session:
        meta.update(("authenticity_token", "sudo_password"))
    options = unique_fields([(k, v) for k, v in pairs if k in meta])
    watch = "pref[auto_watch_on][]"
    data = _form_user([(k, v) for k, v in pairs if k not in meta and k != watch])
    events = [v for k, v in pairs if k == watch]
    if events:
        if "auto_watch_on" in data["pref"]:
            raise InvalidProjectQuery
        data["pref"]["auto_watch_on"] = events
    return options, data


def _save(db, caller, editor, old, address, method, submitted, language, session=None):
    meta, data = submitted
    override = meta.get("_method")
    if method == "POST" and editor.uid:
        if override not in ("put", "patch"):
            raise InvalidProjectQuery
    elif override is not None:
        raise InvalidProjectQuery
    if "continue" in meta and (editor.uid or meta["continue"] != "1"):
        raise InvalidProjectQuery
    if meta.get("revision") != editor.revision:
        href = f"/users/{editor.uid}/edit" if editor.uid else "/users/new"
        return page([_start("Account changed", STYLE), '<p role="alert">The form has changed. Nothing was saved.</p>',
                     f'<a href="{href}">Reload form</a>'], 409)
    # Existing Rails languages and friendly zone names may not be available locally.
    if editor.forced and "language" in data["user"]:
        raise ProjectUnavailable
    if editor.uid:
        if data["user"].get("language") == old["language"]:
            data["user"].pop("language", None)
        if data["pref"].get("time_zone") == editor.pref["time_zone"]:
            data["pref"].pop("time_zone", None)
    changes = extract_options(data["pref"], editor.options, editor.queries)
    attrs, pref, notify, _ = user_attributes(data, {})
    if editor.own and ({"admin", "status"} & attrs.keys() or notify):
        raise ProjectUnavailable
    if not editor.projects and attrs.get("mail_notification") == "selected" and old.get("mail_notification") != "selected":
        raise ProjectUnavailable
    for key, choices in (("group_ids", editor.groups), ("notified_project_ids", editor.projects)):
        if key in attrs:
            if not choices or not isinstance(attrs[key], list) or not set(filter(None, attrs[key])) <= choices.keys():
                raise ProjectUnavailable
    check_custom(editor.controls, attrs)
    source = attrs.get("auth_source_id", old.get("auth_source_id"))
    password = attrs.get("password", "")
    confirmation = attrs.get("password_confirmation", "")
    messages = []
    manual = bool(password or confirmation)
    if sum(map(bool, (source, attrs.get("generate_password"), manual))) > 1:
        messages.append("Choose a single password method.")
    elif manual and (password != confirmation or not password.strip()):
        messages.append("Enter matching passwords.")
    elif not manual and not source and not attrs.get("generate_password") and (not editor.uid or old.get("auth_source_id")):
        messages.append("Enter and confirm a password or choose password generation.")
    if not messages:
        uid, errors = save_account(db, caller, editor.uid, old, address, attrs, pref, notify)
        if not errors:
            if editor.options is not None:
                save_options(db, uid, changes)
            if "continue" in meta:
                params = urlencode({"user[generate_password]": attrs.get("generate_password", 0)})
                return WriteResponse(302, location=f"/users/new?{params}".encode())
            return WriteResponse(302, location=f"/users/{uid}/edit".encode())
        messages = validation_messages(db, caller.uid, language, errors)
    editor.user.update({k: v for k, v in attrs.items() if k not in ("password", "password_confirmation")})
    editor.pref.update(pref)
    if editor.options is not None:
        editor.options.update(changes)
    redisplay_fields(editor, attrs)
    return _render(editor, messages, notify, session)


def redisplay_fields(editor, attrs):
    for fid, raw in _values(attrs).items():
        current = editor.controls[fid][2]
        current[:] = [s for s in (raw if isinstance(raw, list) else [raw]) if s]


def edit_user(path, route, method, credential, query, headers, body, host, language, groups, projects, emails,
              session=None, attempts=None):
    uid = identifier(route["id"]) if route["id"] else None
    operation = None
    params = query_parameters(query, {"user[generate_password]"} if route["new"] else set())
    if method not in ("GET", "HEAD"):
        check_form_request(headers, host)
        submitted = decode_body(headers, body, json_fields=None, xml_fields=None,
                                form_fields=lambda pairs: _submission(pairs, session), max_form_fields=4096)
        operation = WriteOperation.UPDATE_USER_FORM if uid else WriteOperation.CREATE_USER_FORM
    with editor_snapshot(path, credential, session, operation) as (db, caller):
        if not caller.admin:
            raise ProjectUnavailable
        if operation and session:
            failure = verify_admin(session, attempts, caller, route[0], submitted[0])
            if failure:
                return failure
        old, address = load_account(db, uid)
        if old and old["status"] == 0:
            raise ProjectNotFound
        editor = _editor(db, caller, uid, old, address, groups)
        if session and editor.groups:
            # Recheck changes to the access and sign-in policies behind the group checkboxes.
            digest = sha256(editor.revision.encode())
            for row in bounded_rows(db, """
                SELECT g.id,g.twofa_required,m.project_id,r.role_id,r.inherited_from
                FROM users g LEFT JOIN members m ON m.user_id=g.id
                LEFT JOIN member_roles r ON r.member_id=m.id
                WHERE g.type='Group' ORDER BY g.id,m.id,r.id
            """, ()):
                digest.update(repr(tuple(row)).encode())
            editor.revision = assignment_revision(db, digest.hexdigest())
        editor.show_memberships = projects
        editor.show_emails = emails and address is not None
        if session and session.factor_admin and uid and not editor.own:
            from python_core_pairing import reset_form

            editor.reset_form = reset_form(db, session, uid)
        if operation:
            return _save(db, caller, editor, old, address, method, submitted, language, session)
        generate = params.get("user[generate_password]", "0")
        if generate not in YES_NO:
            raise InvalidProjectQuery
        editor.user["generate_password"] = generate
        return _render(editor, session=session)
