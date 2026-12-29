# SPDX-License-Identifier: GPL-2.0-or-later
"""Review and delete only the signed-in local account."""

from datetime import UTC, datetime
from hashlib import sha256
from html import escape

from python_catalog import WriteOperation, browser_snapshot
from python_core_browser import CURRENT, FORM_STYLE, _cookie, _document, _redirect
from python_core_browser_sessions import check_token, csrf, password_due, session_user, settings
from python_core_issue_bulk_form import page
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_storage import FileChanges
from python_core_time_html import _hidden
from python_core_user_deletion import can_remove_self, check_removal_storage, remove_account
from python_core_wiki_render import _start
from python_core_writes import check_form_request, decode_body, unique_fields

SELF_DELETE = "/my/account/destroy"


def _review(user, token, status=200):
    parts = [_start("Delete my account", FORM_STYLE + 'input[type="checkbox"]{width:auto}'),
             '<h1>Delete my account</h1>',
             f'<p>You are signed in as <strong>{escape(user["login"])}</strong>.</p>',
             '<p>This permanently deletes your account, memberships, private queries and access keys. '
             'Shared work such as issues and comments stays in the project under an anonymous author.</p>']
    if status != 200:
        message = "Try again later." if status == 429 else "Check your credentials and try again."
        parts.append(f'<p role="alert">{message}</p>')
    parts.extend([f'<form action="{SELF_DELETE}" method="post">', _hidden("authenticity_token", token),
                  f'<label>Current password{CURRENT}</label>'])
    if user["twofa_scheme"]:
        parts.append('<label>New authenticator code or backup code'
                     '<input name="twofa_code" autocomplete="one-time-code" maxlength="128" required></label>')
    parts.extend(['<label><input type="checkbox" name="confirm" value="1" required> '
                  'I understand that deleting my account cannot be undone.</label>',
                  '<button type="submit">Delete my account permanently</button>',
                  '<a href="/my/account">Cancel</a></form>'])
    return _document(page(parts, status))


def self_delete_request(database, host, method, credential, headers, body, attempts, authenticator, files):
    secret = _cookie(headers, credential)
    post = method == "POST"
    operation = WriteOperation.BROWSER_SELF_DELETE if post else WriteOperation.BROWSER_SESSION
    if post:
        check_form_request(headers, host)
        fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields, max_form_fields=4)
    with FileChanges(database, files) as storage, browser_snapshot(database, operation) as db:
        now = datetime.now(UTC)
        policy = settings(db)
        user = session_user(db, host, secret, policy, now)
        if not user:
            return _redirect("/login", b"" if secret.startswith(b"s") else None)
        if password_due(user, policy, now):
            return _redirect("/my/password")
        if not can_remove_self(db, user):
            return _redirect("/my/account")
        if user["twofa_scheme"] and not authenticator:
            raise ProjectUnavailable
        # Bind the review to the current identity and privileges without accepting a target ID.
        updated = db.execute("SELECT updated_on FROM users WHERE id=?", (user["id"],)).fetchone()[0]
        identity = (user["id"], user["login"], user["admin"], user["twofa_scheme"], updated)
        token = csrf(secret, host, SELF_DELETE + ":" + sha256(repr(identity).encode()).hexdigest())
        if not post:
            return _review(user, token)
        check_token(secret, fields.pop("authenticity_token", ""), token)
        expected = {"password", "confirm"}
        if user["twofa_scheme"]:
            expected.add("twofa_code")
        if set(fields) != expected or fields["confirm"] != "1":
            raise InvalidProjectQuery
        status = attempts.verify(user["login"], fields["password"], user)
        if status == 200 and user["twofa_scheme"] and not authenticator.verify(db, user, fields["twofa_code"], now):
            attempts.failed(user["login"])
            status = 401
        if status != 200:
            return _review(user, token, status)
        check_removal_storage(db, (user["id"],), storage)
        remove_account(db, user["login"], user, storage, now)
    return _redirect("/", b"")
