# SPDX-License-Identifier: GPL-2.0-or-later
"""Local self-registration, email activation and password recovery."""

import hmac
import secrets
from datetime import UTC, datetime
from html import escape

from python_catalog import WriteOperation, anonymous_id, browser_snapshot
from python_core_account_links import (
    ACTIVATE, LOST, REGISTER, RESEND, account_policy, check_proof, enabled, issue_link, link_proof, require_mail_origin,
)
from python_core_browser import FORM_STYLE, _cookie, _redirect
from python_core_browser_sessions import (
    _stamp, check_token, cookie_header, csrf, enrollment_required, local_user, new_session, session_user, settings,
)
from python_core_issue_bulk_form import page
from python_core_issue_fields import check_custom, custom_html
from python_core_issue_list import _select
from python_core_locale import LOCALES
from python_core_pairing import SELECT
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_time_html import _hidden
from python_core_time_policy import local_day
from python_core_twofa import challenge
from python_core_user_editor import principal_controls
from python_core_user_mail import enqueue_approval, enqueue_changes
from python_core_user_policy import insert_user, password_digest, password_hash, user_policy
from python_core_user_writes import (
    _form_user, _identity, _password, _preferences, _update, load_account, profile_settings, user_attributes,
)
from python_core_wiki_render import _start
from python_core_write_fields import prepare_fields, save_fields
from python_core_writes import FieldError, check_form_request, decode_body, unique_fields, validation_messages

ACCOUNT_PATHS = {REGISTER, LOST, ACTIVATE, RESEND}
PROFILE = {"login", "firstname", "lastname", "mail", "language", "custom_field_values", "password", "password_confirmation"}
PASSWORDS = {"new_password", "new_password_confirmation"}
ACCEPTED = "If the account is eligible, instructions will arrive by email."


def _page(title, body, *, cookie=None, status=200, errors=()):
    parts = [_start(title, FORM_STYLE), f"<h1>{title}</h1>"]
    parts.extend(f'<p role="alert">{escape(message)}</p>' for message in errors)
    parts.extend([body, '<nav><a href="/login">Sign in</a></nav>'])
    doc = page(parts, status)
    headers = doc.headers() + [(b"referrer-policy", b"no-referrer")]
    if cookie is not None:
        headers.append(cookie_header(cookie))
    return doc.status, doc.content, headers


def _form(path, token, controls, button):
    return (f'<form action="{path}" method="post">' + _hidden("authenticity_token", token)
            + controls + f"<button>{button}</button></form>")


def _password_controls(register=False):
    names = ("user[password]", "user[password_confirmation]") if register else ("new_password", "new_password_confirmation")
    return "".join(f'<label>{title}<input type="password" name="{name}" autocomplete="new-password" required></label>'
                   for title, name in zip(("New password", "Confirm password"), names))


def _registration_form(token, policy, site, controls):
    fields = ['<label>Login<input name="user[login]" maxlength="60" autocomplete="username" required></label>',
              _password_controls(register=True),
              f'<small>Minimum password length: {int(policy.get("password_min_length", "8"))}</small>',
              '<label>First name<input name="user[firstname]" autocomplete="given-name" required></label>',
              '<label>Last name<input name="user[lastname]" autocomplete="family-name" required></label>',
              '<label>Email<input type="email" name="user[mail]" autocomplete="email" required></label>',
              _select("pref[hide_mail]", "Hide my email address", {"1": "Yes", "0": "No"},
                      policy.get("default_users_hide_mail", "1"))]
    if site["force_default_language_for_loggedin"] != "1":
        choices = {"": "Default", **{p.stem: p.stem for p in LOCALES.values()}}
        fields.append(_select("user[language]", "Language", choices, policy.get("default_language", "en")))
    fields.append(custom_html(controls, model="user"))
    return _form(REGISTER, token, "".join(fields), "Create account")


def _register(db, host, secret, site, pairs, language, now, attempts, manage):
    policy = user_policy(db)
    mode = site["self_registration"]
    visitor = anonymous_id(db)
    today = local_day(db, visitor, now)
    controls = principal_controls(db, None, today, "User", registration=site["show_custom_fields_on_registration"] == "1")
    token = csrf(secret, host, REGISTER)
    if pairs is None:
        return _page("Register", _registration_form(token, policy, site, controls), cookie=secret)
    data = _form_user(pairs)
    attrs, pref, _, _ = user_attributes(data, {})
    if (attrs.keys() - PROFILE or pref.keys() - {"hide_mail"} or "send_information" in data
            or "language" in attrs and site["force_default_language_for_loggedin"] == "1"):
        raise InvalidProjectQuery
    check_custom(controls, attrs)
    key = "register:" + attrs.get("mail", "").strip()
    if attempts.limited(key):
        return _page("Try again later", "", status=429)
    attempts.failed(key)
    errors = []
    values, email = _identity(db, None, attrs, {}, None, policy, errors)
    profile_settings(attrs, {}, policy, values, errors)
    values["auth_source_id"] = None
    password = _password(db, None, attrs, {}, values, email, policy, errors)
    if not (password or "").strip() or "password_confirmation" not in attrs:
        errors.append(FieldError("password", "blank"))
    # Only fields exposed above can be submitted. Validate required defaults too.
    custom = prepare_fields(db, "User", None, None, attrs, [], True, today, errors)
    if errors:
        return _page("Register", _registration_form(token, policy, site, controls), status=422,
                     errors=validation_messages(db, visitor, language, errors))
    login = values["login"]
    salt, digest = password_hash(password)
    uid = insert_user(db, now, login, values["firstname"], values["lastname"], email, False,
                      1 if mode == "3" else 2, values["language"], None, False, salt, digest, values["mail_notification"])
    _preferences(db, uid, pref, policy)
    save_fields(db, "User", uid, custom)
    if mode == "1":
        _, address = load_account(db, uid)
        issue_link(db, host, uid, login, address, "register", _stamp(now))
        return _page("Check your email", "<p>Follow the activation link to sign in.</p>", cookie=b"")
    if mode == "2":
        enqueue_approval(db, host, uid, login)
        return _page("Registration received", "<p>An administrator must approve your account.</p>", cookie=b"")
    login_policy = settings(db)
    user = local_user(db, login_policy, uid=uid, enrolling=True)
    if not user:
        raise ProjectUnavailable
    if enrollment_required(db, login_policy, user):
        if not manage:
            raise ProjectUnavailable
        return _redirect(SELECT, challenge(db, host, uid, _stamp(now), stage="e"))
    return _redirect("/my/account", new_session(db, host, user, now, login=True))


def _request_link(db, host, site, path, fields, now, attempts):
    if fields.keys() != {"mail"}:
        raise InvalidProjectQuery
    email = fields["mail"].strip()
    if len(email) > 254:
        raise InvalidProjectQuery
    require_mail_origin(db, host)
    # Throttle requests even for unknown addresses. Keep account status private.
    if not attempts.limited("mail:" + email):
        attempts.failed("mail:" + email)
        rows = db.execute("""
            SELECT e.id,e.user_id,e.address,e.is_default,u.login,u.status,u.auth_source_id
            FROM email_addresses e JOIN users u ON u.id=e.user_id AND u.type='User'
            WHERE lower(e.address)=lower(?) LIMIT 2
        """, (email,)).fetchall()
        if len(rows) == 1 and rows[0]["address"].casefold() == email.casefold() and rows[0]["auth_source_id"] is None:
            address = rows[0]
            uid = address["user_id"]
            action = None
            if address["status"] == 1 and path == LOST:
                action = "recovery"
            elif address["status"] == 2 and enabled(RESEND, site) and address["is_default"]:
                action = "register"
            if action and address["address"] != "admin@dummy.invalid":
                issue_link(db, host, uid, address["login"], address, action, _stamp(now))
    return _page("Check your email", f"<p>{ACCEPTED}</p>", cookie=b"")


def _reset_form(host, secret, proof, *, cookie=None, errors=()):
    token = csrf(secret, host, LOST + ":" + proof)
    form = _form(LOST, token, _hidden("proof", proof) + _password_controls(), "Save password")
    return _page("Reset password", form, cookie=cookie, status=422 if errors else 200, errors=errors)


def _reset(db, host, secret, fields, received, now, language):
    proof = fields.pop("proof")
    if fields.keys() != PASSWORDS or not secret.startswith(b"p") or not proof.isascii():
        raise InvalidProjectQuery
    check_token(secret, received, csrf(secret, host, LOST + ":" + proof))
    row = check_proof(db, host, "recovery", proof, now)
    uid = row["user_id"]
    old, address = load_account(db, uid)
    if not address:
        raise ProjectUnavailable
    attrs = {"password": fields["new_password"], "password_confirmation": fields["new_password_confirmation"]}
    values = dict(old, must_change_passwd=False)
    errors = []
    new = _password(db, uid, attrs, old, values, address["address"], user_policy(db), errors)
    if not new or hmac.compare_digest(password_digest(new, row["salt"] or "").encode(), (row["hashed_password"] or "").encode()):
        errors.append(FieldError("password", "too_simple"))
    if errors:
        return _reset_form(host, secret, proof, errors=validation_messages(db, uid, language, errors))
    _update(db, uid, old, values, new, address, address["address"], now)
    enqueue_changes(db, row["login"], uid, old, values, address, address["address"], True, False)
    return _redirect("/login", b"")


def _confirm(db, host, path, proof, now):
    action = "register" if path == ACTIVATE else "recovery"
    row = check_proof(db, host, action, proof, now)
    if path == ACTIVATE:
        db.execute("DELETE FROM tokens WHERE id=? AND action='register'", (row["id"],))
        db.execute("UPDATE users SET status=1,updated_on=? WHERE id=? AND status=2", (_stamp(now), row["user_id"]))
        return _redirect("/login", b"")
    secret = b"p" + secrets.token_hex(32).encode()
    return _reset_form(host, secret, proof, cookie=secret)


def registration_request(database, host, path, method, credential, headers, body, query, language, attempts, manage):
    post = method == "POST"
    operation = WriteOperation.BROWSER_SESSION
    if query and (method != "GET" or path not in (ACTIVATE, LOST) or len(query) != 46):
        raise InvalidProjectQuery
    # Mail links may arrive from another site. The landing page never sets a cookie or changes data.
    secret = b"" if query else _cookie(headers, credential)
    pairs = fields = None
    confirming = False
    if post:
        check_form_request(headers, host)
        pairs = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=256)
        if any("\x00" in value for _, value in pairs):
            raise InvalidProjectQuery
        meta = unique_fields([(k, v) for k, v in pairs if k == "authenticity_token"])
        received = meta.get("authenticity_token", "")
        pairs = [(k, v) for k, v in pairs if k != "authenticity_token"]
        if path == REGISTER:
            check_token(secret, received, csrf(secret, host, path))
            operation = WriteOperation.BROWSER_REGISTER
        else:
            fields = unique_fields(pairs)
            confirming = fields == {"intent": "confirm"} and path in (ACTIVATE, LOST)
            if confirming:
                if path == ACTIVATE:
                    operation = WriteOperation.BROWSER_ACTIVATE
            elif path == LOST and "proof" in fields:
                operation = WriteOperation.BROWSER_PASSWORD
            else:
                check_token(secret, received, csrf(secret, host, path))
                operation = WriteOperation.BROWSER_SEND_LINK
    with browser_snapshot(database, operation) as db:
        site = account_policy(db)
        if not enabled(path, site):
            raise ProjectUnavailable
        now = datetime.now(UTC)
        if query:
            action = "register" if path == ACTIVATE else "recovery"
            proof = link_proof(db, host, action, query, now)
            title = "Activate account" if path == ACTIVATE else "Continue to password reset"
            return _page(title, _form(path, proof, _hidden("intent", "confirm"), title))
        if secret.startswith(b"s") and (not post or confirming):
            if session_user(db, host, secret, settings(db), now):
                raise ProjectUnavailable
            secret = b""
        if secret and not secret.startswith(b"p"):
            raise ProjectUnavailable
        if not post and not secret:
            secret = b"p" + secrets.token_hex(32).encode()
        if path == REGISTER:
            return _register(db, host, secret, site, pairs, language, now, attempts, manage)
        if confirming:
            return _confirm(db, host, path, received, now)
        if path == ACTIVATE:
            raise ProjectUnavailable
        if not post:
            title = "Lost password" if path == LOST else "Resend activation email"
            control = '<label>Email<input type="email" name="mail" autocomplete="email" required></label>'
            return _page(title, _form(path, csrf(secret, host, path), control, "Send instructions"), cookie=secret)
        if "proof" in fields and path == LOST:
            return _reset(db, host, secret, fields, received, now, language)
        return _request_link(db, host, site, path, fields, now, attempts)
