# SPDX-License-Identifier: GPL-2.0-or-later
"""Additional email addresses for the account owner or a user administrator."""

import re
from datetime import UTC, datetime
from html import escape

from python_catalog import MAX_ROWS, WriteOperation
from python_core_auth import authenticated_snapshot, revoke_login_tokens
from python_core_field_forms import StaleField, revision
from python_core_issue_bulk_form import page
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_time_html import _hidden
from python_core_user_editor import STYLE
from python_core_user_mail import enqueue_address
from python_core_user_policy import user_policy
from python_core_user_writes import load_account, validate_email
from python_core_wiki_render import _start
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields, validation_messages

EMAIL_ADDRESSES = re.compile(r"/users/(?P<uid>[1-9][0-9]{0,18})/email_addresses(?:/(?P<id>[1-9][0-9]{0,18}))?")
EMAIL = "email_address[address]"
PAGE_STYLE = STYLE + """
main{max-width:44rem}section{padding:1rem 0;border-top:1px solid #d3e0eb}
h2{font-size:1.05rem;overflow-wrap:anywhere}.actions{display:flex;gap:.6rem;flex-wrap:wrap}
.actions form{margin:0}button.remove{color:#9b241c;background:white;border:1px solid currentColor}
"""


def _limit(db):
    values = db.execute("SELECT value FROM settings WHERE name='max_additional_emails' LIMIT 2").fetchall()
    if not values:
        return 5
    if len(values) != 1 or not re.fullmatch(r"[0-9]{1,9}", values[0][0] or ""):
        raise ValueError("Invalid additional email limit")
    return min(int(values[0][0]), MAX_ROWS - 1)


def _request(method, aid, headers, host, body):
    if method in ("GET", "HEAD"):
        return None, {}
    check_form_request(headers, host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields,
                         max_form_fields=3)
    return address_operation(method, aid, fields), fields


def address_operation(method, aid, fields):
    if method == "POST" and aid is not None:
        method = fields.pop("_method", "").upper()
    if aid is None and method == "POST" and set(fields) == {"revision", EMAIL}:
        return WriteOperation.ADD_EMAIL
    if aid is not None:
        if method == "DELETE" and set(fields) == {"revision"}:
            return WriteOperation.DELETE_EMAIL
        if method in ("PATCH", "PUT") and set(fields) == {"revision", "notify"} and fields["notify"] in ("0", "1"):
            return WriteOperation.TOGGLE_EMAIL
    raise InvalidProjectQuery


def _render(base, back, primary, rows, limit, token, messages=(), submitted="", *, form_token=None, subject=None):
    def verification(path, operation):
        if form_token is None:
            return ""
        return (_hidden("authenticity_token", form_token(path, operation, token)) +
                '<label>Current password<input type="password" name="password" autocomplete="current-password" required></label>')

    link = f'<a href="{back}">Back to account</a>'
    title = "Email addresses" if subject is None else f"Email addresses for {escape(subject)}"
    parts = [_start("Email addresses", PAGE_STYLE), link,
             f'<h1>{title}</h1>', f'<h2>Primary email</h2><p>{escape(primary)}</p>',
             '<p>Removing an address signs this user out of existing sessions.</p>']
    hidden = _hidden("revision", token)
    for row in rows:
        action = f'{base}/{row["id"]}'
        flag = bool(row["notify"])
        label = "Disable notifications" if flag else "Enable notifications"
        parts.extend([
            f'<section><h2>{escape(row["address"])}</h2><div class="actions">',
            f'<form method="post" action="{action}">', hidden, _hidden("_method", "patch"),
            _hidden("notify", "0" if flag else "1"), verification(action, WriteOperation.TOGGLE_EMAIL),
            f'<button>{label}</button></form>',
            f'<form method="post" action="{action}">', hidden, _hidden("_method", "delete"),
            verification(action, WriteOperation.DELETE_EMAIL),
            '<button class="remove">Remove address</button></form></div></section>',
        ])
    parts.append(f'<p>{len(rows)} additional addresses (limit {limit})</p>')
    parts.extend(f'<p role="alert">{escape(message)}</p>' for message in messages)
    if len(rows) < limit:
        parts.extend([f'<form method="post" action="{base}">', hidden,
                      '<fieldset><legend>Add an address</legend>',
                      f'<label>Additional email<input type="email" name="{EMAIL}" maxlength="254" '
                      f'value="{escape(submitted)}" required></label>', verification(base, WriteOperation.ADD_EMAIL),
                      '<button>Add address</button></fieldset></form>'])
    return page(parts, 422 if messages else 200)


def email_addresses(path, credential, route, method, query, headers, body, host, language, admin_enabled):
    if query:
        raise InvalidProjectQuery
    if credential[0] != b"x-redmine-api-key":
        raise ProjectUnavailable
    uid = identifier(route["uid"])
    aid = identifier(route["id"]) if route["id"] else None
    operation, fields = _request(method, aid, headers, host, body)
    with authenticated_snapshot(path, credential, operation=operation) as (db, caller):
        return address_page(db, caller, uid, aid, operation, fields, language, admin_enabled=admin_enabled)


def address_page(db, caller, uid, aid, operation, fields, language, *, admin_enabled=False, form_token=None):
    base = f"/users/{uid}/email_addresses"
    own = uid == caller.uid
    if not own and not (admin_enabled and caller.admin):
        raise ProjectUnavailable
    user, primary = load_account(db, uid)
    if user["status"] == 0 or primary is None:
        raise ProjectNotFound
    back = "/my/account" if own else f"/users/{uid}/edit"
    limit, policy = _limit(db), user_policy(db)
    rows = db.execute("""
        SELECT id,address,notify,updated_on FROM email_addresses
        WHERE user_id=? AND is_default=FALSE ORDER BY id LIMIT ?
    """, (uid, MAX_ROWS)).fetchall()
    if len(rows) >= MAX_ROWS:
        raise ValueError("Too many email addresses")
    target = next((row for row in rows if row["id"] == aid), None)
    if aid is not None and not target:
        raise ProjectNotFound
    try:
        token = revision(fields.get("revision"), "email-addresses", caller.uid, uid, user["login"],
                         tuple(primary), [tuple(row) for row in rows], limit, policy)
    except StaleField:
        return page([_start("Addresses changed", PAGE_STYLE), '<h1>Addresses changed</h1>',
                     f'<p>Nothing was saved. <a href="{base}">Reload addresses</a>.</p>'], 409)

    def render(messages=(), submitted=""):
        return _render(base, back, primary["address"], rows, limit, token, messages, submitted,
                       form_token=form_token, subject=user["login"] if form_token and not own else None)

    if not operation:
        return render()
    stamp = datetime.now(UTC).replace(tzinfo=None).isoformat(" ")
    actor = caller.user["login"]
    if operation is WriteOperation.ADD_EMAIL:
        if len(rows) >= limit:
            return render(["The additional address limit has been reached."])
        errors = []
        address = validate_email(db, fields[EMAIL], None, policy, errors)
        if errors:
            return render(validation_messages(db, caller.uid, language, errors), fields[EMAIL])
        db.execute("""
            INSERT INTO email_addresses(user_id,address,is_default,notify,created_on,updated_on)
            VALUES(?,?,FALSE,TRUE,?,?)
        """, (uid, address, stamp, stamp))
        enqueue_address(db, actor, uid, user["login"], "alias_added", address)
    elif operation is WriteOperation.DELETE_EMAIL:
        result = db.execute("DELETE FROM email_addresses WHERE id=? AND user_id=? AND is_default=FALSE", (aid, uid))
        if result.rowcount != 1:
            raise ProjectNotFound
        revoke_login_tokens(db, uid)
        enqueue_address(db, actor, uid, user["login"], "alias_removed", target["address"], former=target)
    else:
        notify = fields["notify"] == "1"
        if notify != target["notify"]:
            result = db.execute("""
                UPDATE email_addresses SET notify=?,updated_on=? WHERE id=? AND user_id=? AND is_default=FALSE
            """, (notify, stamp, aid, uid))
            if result.rowcount != 1:
                raise ProjectNotFound
            kind = "alias_enabled" if notify else "alias_disabled"
            enqueue_address(db, actor, uid, user["login"], kind, target["address"])
    return WriteResponse(302, location=base.encode())
