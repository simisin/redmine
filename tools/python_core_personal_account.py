# SPDX-License-Identifier: GPL-2.0-or-later
"""Edit the API key owner's profile and notifications without administrator grants."""

from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape

from python_catalog import WriteOperation
from python_core_auth import authenticated_snapshot, revoke_login_tokens
from python_core_group_writes import _ids
from python_core_issue_bulk_form import page
from python_core_issue_fields import check_custom
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_time_html import _hidden
from python_core_user_editor import (
    STYLE, _editor, _submission, language_controls, preference_controls, redisplay_fields, user_field_controls,
)
from python_core_user_mail import enqueue_address
from python_core_user_preferences import QUERY_KEYS, extract_options, save_options
from python_core_user_writes import (
    _preferences, _xml_user, load_account, profile_names, profile_settings, save_notifications, user_attributes,
    validate_email,
)
from python_core_wiki_render import _start
from python_core_write_fields import _values, prepare_fields, save_fields
from python_core_writes import WriteResponse, check_form_request, decode_body, validation_errors, validation_messages

CUSTOM = {"custom_fields", "custom_field_values"}
PROFILE = {"firstname", "lastname", "language", "mail_notification", "notified_project_ids"} | CUSTOM


@dataclass
class BrowserForm:
    csrf: str
    api_enabled: bool
    issue_links: bool
    primary_changed: bool = False
    time_links: bool = False
    project_links: bool = False
    user_admin: bool = False
    group_admin: bool = False
    role_admin: bool = False
    workflow_admin: bool = False
    field_admin: bool = False
    factor_management: bool = False
    self_delete: bool = False
    site_admin: bool = False


def _render(editor, dashboard, messages=(), *, browser=None):
    user = editor.user
    parts = [_start("My account", STYLE)]
    if dashboard:
        parts.append('<nav><a href="/my/page">My page</a></nav>')
    if browser:
        parts.append('<nav><a href="/">Home</a> <a href="/my/password">Change password</a> ')
        if browser.site_admin:
            parts.append('<a href="/admin">Administration</a> ')
        if browser.self_delete:
            parts.append('<a href="/my/account/destroy">Delete my account</a> ')
        if browser.factor_management:
            parts.append('<a href="/my/twofa/select_scheme">Two-factor authentication</a> ')
        if browser.field_admin:
            parts.append('<a href="/custom_fields">Manage custom fields</a> <a href="/enumerations">Manage enumerations</a> ')
        if browser.workflow_admin:
            parts.append('<a href="/workflows">Manage workflows</a> ')
        if browser.role_admin:
            parts.append('<a href="/roles">Manage roles and permissions</a> ')
        if browser.group_admin:
            parts.append('<a href="/groups">Manage groups</a> ')
        if browser.user_admin:
            parts.append('<a href="/users">Manage users</a> ')
        if browser.project_links:
            parts.append('<a href="/projects">Projects</a> ')
        if browser.time_links:
            parts.append('<a href="/time_entries">Spent time</a> ')
        if browser.issue_links:
            parts.append('<a href="/issues">Issues</a> ')
        if browser.api_enabled:
            parts.append('<a href="/my/api_key">API key</a> ')
        parts.append('<a href="/my/atom_key">Feeds key</a> <a href="/logout">Sign out</a></nav>')
    parts.append('<h1>My account</h1>')
    if messages:
        parts.append('<ul role="alert">')
        parts.extend(f'<li>{escape(message)}</li>' for message in messages)
        parts.append('</ul>')
    parts.extend(['<form action="/my/account" method="post">', _hidden("revision", editor.revision),
                  _hidden("_method", "put"), '<div class="panels"><fieldset><legend>Profile</legend>',
                  f'<p>Login<br><strong>{escape(user["login"])}</strong></p>'])
    if editor.show_emails:
        parts.append(f'<label>Primary email<input type="email" name="user[mail]" value="{escape(user["mail"])}" '
                     'maxlength="254" autocomplete="email" required></label>'
                     '<p>Changing this address signs you out of existing sessions.</p>')
        parts.append(f'<a href="/users/{editor.uid}/email_addresses">Additional email addresses</a>')
    else:
        parts.append(f'<p>Email<br>{escape(user["mail"])}</p>')
    for key, label, limit in (("firstname", "First name", 30), ("lastname", "Last name", 255)):
        parts.append(f'<label>{label}<input name="user[{key}]" value="{escape(user[key])}" '
                     f'maxlength="{limit}" required></label>')
    parts.extend(language_controls(editor))
    parts.append("</fieldset>")
    parts.extend(user_field_controls(editor))
    parts.extend(preference_controls(editor))
    parts.append("</div>")
    if browser:
        parts.extend([_hidden("authenticity_token", browser.csrf),
                      '<label>Current password<input type="password" name="password" '
                      'autocomplete="current-password" required></label>'])
    parts.append('<div class="actions"><button type="submit">Save changes</button></div></form>')
    return page(parts, 422 if messages else 200)


def _attributes(editor, data):
    if not isinstance(data, dict) or data.keys() - {"user", "pref"}:
        raise InvalidProjectQuery
    attrs, pref = data.setdefault("user", {}), data.setdefault("pref", {})
    allowed = PROFILE | {"mail"} if editor.show_emails else PROFILE
    if (not isinstance(attrs, dict) or attrs.keys() - allowed or not isinstance(pref, dict)
            or not (attrs or pref)):
        raise InvalidProjectQuery
    if any(not isinstance(attrs[key], str) for key in attrs.keys() - CUSTOM - {"notified_project_ids"}):
        raise InvalidProjectQuery
    if "language" in attrs and attrs["language"] == editor.user["language"] and not editor.forced:
        del attrs["language"]
    if editor.forced and "language" in attrs:
        raise ProjectUnavailable
    if attrs.get("mail_notification") == "selected" and not editor.projects and editor.user["mail_notification"] != "selected":
        raise ProjectUnavailable
    projects = None
    if "notified_project_ids" in attrs:
        selection = attrs["notified_project_ids"]
        # The HTML form includes an empty first value so unchecking every box clears the list.
        if isinstance(selection, list) and selection[:1] == [""]:
            selection = selection[1:]
        projects = _ids(selection)
        if any(str(pid) not in editor.projects for pid in projects):
            raise ProjectUnavailable
        attrs["notified_project_ids"] = [str(pid) for pid in projects]
    # Accept only scalar preferences and a flat list of known watch events.
    for key, value in pref.items():
        if key == "auto_watch_on":
            if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
                raise InvalidProjectQuery
        elif key != "hide_mail" and key not in QUERY_KEYS and not isinstance(value, str):
            raise InvalidProjectQuery
    if "time_zone" in pref:
        if pref["time_zone"] == (editor.pref["time_zone"] or ""):
            del pref["time_zone"]
        elif len(pref["time_zone"]) > 128 or not pref["time_zone"].isascii():
            raise InvalidProjectQuery
    changes = extract_options(pref, editor.options, editor.queries)
    attrs, pref, _, _ = user_attributes(data, {})
    check_custom(editor.controls, attrs)
    return attrs, pref, changes, projects


def _field_input(db, editor, attrs, language):
    values = _values(attrs)
    floats = [fid for fid, value in values.items()
              if isinstance(value, str) and editor.controls[fid][0]["field_format"] == "float"]
    if floats:
        locale = anonymous_locale(caller_language(db, editor.uid, language_settings(db)), language)
        try:
            separator = label(locale, "separator", indent=6)
        except ValueError:
            separator = "."
        for fid in floats:
            values[fid] = values[fid].replace(separator, ".")
    return {"custom_field_values": values}


def _save(db, editor, address, data, language, fmt, dashboard, *, browser=None):
    attrs, pref, changes, projects = _attributes(editor, data)
    uid, errors = editor.uid, []
    values = profile_names(attrs, editor.user, errors)
    profile_settings(attrs, editor.user, editor.policy, values, errors)
    email = None
    if "mail" in attrs:
        email = validate_email(db, attrs["mail"], address, editor.policy, errors)
    fields = {}
    now = datetime.now(UTC)
    if attrs.keys() & CUSTOM:
        submitted = _field_input(db, editor, attrs, language)
        fields = prepare_fields(db, "User", None, uid, submitted, [], False, now.date(), errors,
                                personal_controls=editor.controls)
    if errors:
        if fmt != "html":
            return validation_errors(db, uid, language, errors, fmt)
        redisplay_fields(editor, attrs)
        editor.user.update(attrs)
        editor.pref.update(pref)
        if editor.options is not None:
            editor.options.update(changes)
        return _render(editor, dashboard, validation_messages(db, uid, language, errors), browser=browser)

    if fields:
        save_fields(db, "User", uid, fields)
    if fields or any(editor.user[key] != value for key, value in values.items()):
        db.execute("""
            UPDATE users SET firstname=:firstname,lastname=:lastname,language=:language,
                mail_notification=:mail_notification,updated_on=:now WHERE id=:uid AND type='User'
        """, dict(values, uid=uid, now=now.replace(tzinfo=None).isoformat(" ")))
    if email is not None and email != address["address"]:
        updated = db.execute("""
            UPDATE email_addresses SET address=?,updated_on=? WHERE id=? AND user_id=? AND is_default=TRUE
        """, (email, now.replace(tzinfo=None).isoformat(" "), address["id"], uid))
        if updated.rowcount != 1:
            raise ValueError("Missing primary address")
        revoke_login_tokens(db, uid)
        if browser:
            browser.primary_changed = True
        login = editor.user["login"]
        enqueue_address(db, login, uid, login, "primary_changed", email, former=address)
    if projects is not None:
        save_notifications(db, uid, values["mail_notification"], projects)
    _preferences(db, uid, pref, editor.policy)
    if editor.options is not None:
        save_options(db, uid, changes)
    return WriteResponse(302, location=b"/my/account") if fmt == "html" else WriteResponse(204)


def personal_account(path, credential, fmt, method, query, headers, body, host, language, dashboard, emails):
    if credential[0] != b"x-redmine-api-key":
        raise ProjectUnavailable
    if query:
        raise InvalidProjectQuery
    submit = method not in ("GET", "HEAD")
    if submit:
        if fmt == "html":
            check_form_request(headers, host)
            meta, data = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=_submission,
                                     max_form_fields=4096)
            if meta.get("_method") != "put" or "continue" in meta:
                raise InvalidProjectQuery
        else:
            data = decode_body(headers, body, json_fields=lambda item: item, xml_fields=_xml_user, form_fields=_form)
    operation = None
    if submit:
        user = data.get("user") if isinstance(data, dict) else None
        change_email = emails and isinstance(user, dict) and "mail" in user
        if isinstance(user, dict) and user.keys() & CUSTOM:
            operation = WriteOperation.UPDATE_PERSONAL_EMAIL_FIELDS if change_email else WriteOperation.UPDATE_PERSONAL_FIELDS
        else:
            operation = WriteOperation.UPDATE_PERSONAL_EMAIL if change_email else WriteOperation.UPDATE_PERSONAL_ACCOUNT
    with authenticated_snapshot(path, credential, operation=operation) as (db, caller):
        old, address = load_account(db, caller.uid)
        editor = _editor(db, caller, caller.uid, old, address, groups=False, personal=True)
        editor.show_emails = emails and address is not None
        if not submit:
            return _render(editor, dashboard)
        if fmt == "html" and meta.get("revision") != editor.revision:
            return page([_start("Account changed", STYLE), '<h1>Account changed</h1>',
                         '<p>Nothing was saved. <a href="/my/account">Reload the form</a>.</p>'], 409)
        return _save(db, editor, address, data, language, fmt, dashboard)


def _form(pairs):
    meta, data = _submission(pairs)
    if meta:
        raise InvalidProjectQuery
    return data
