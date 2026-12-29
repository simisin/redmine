# SPDX-License-Identifier: GPL-2.0-or-later
"""Opt-in management of local Redmine TOTP credentials."""

import base64
import hashlib
import re
import secrets
from dataclasses import replace
from datetime import UTC, datetime
from html import escape

from python_catalog import WriteOperation, browser_snapshot
from python_core_auth import revoke_login_tokens
from python_core_browser_sessions import (
    _stamp, check_token, csrf, end_session, local_user, new_session, password_due, rotate_session, session_user, settings,
)
from python_core_issue_bulk_form import page
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_time_html import _hidden
from python_core_twofa import challenge, pending
from python_core_user_mail import enqueue_factor
from python_core_wiki_render import _start
from python_core_writes import check_form_request, decode_body, identifier, unique_fields

SELECT = "/my/twofa/select_scheme"
ACTIVATE = "/my/twofa/totp/activate"
INIT = (ACTIVATE + "/init", "/my/twofa/activate/init")
DEACTIVATE = "/my/twofa/totp/deactivate"
BACKUP = "/my/twofa/backup_codes"
CREATE = BACKUP + "/create"
RESET = re.compile(r"/users/(?P<uid>[1-9][0-9]{0,18})/twofa/deactivate")
READ = ("GET", "HEAD")
WRITE = ("POST",)
METHODS = {
    SELECT: READ, INIT[0]: WRITE, INIT[1]: WRITE, ACTIVATE: READ + WRITE, ACTIVATE + "/confirm": READ,
    DEACTIVATE: READ + WRITE, DEACTIVATE + "/init": WRITE, DEACTIVATE + "/confirm": READ,
    BACKUP: READ, CREATE: READ + WRITE, BACKUP + "/init": WRITE, BACKUP + "/confirm": READ,
}
PASSWORD = '<label>Current password<input type="password" name="password" autocomplete="current-password" required></label>'
CODE = ('<input name="twofa_code" type="password" maxlength="128" autocomplete="one-time-code" required>')
CONFIRM = '<label><input type="checkbox" name="confirm" value="1" required>I confirm this change</label>'


def pairing_methods(path, admin):
    if admin and RESET.fullmatch(path):
        return WRITE
    return METHODS.get(path)


def _form(path, token, controls, submit, *, cancel=False):
    restart = '<button name="cancel" value="1" formnovalidate>Cancel setup</button>' if cancel else ""
    return (f'<form action="{path}" method="post">' + _hidden("authenticity_token", token)
            + controls + f"<button>{submit}</button>{restart}</form>")


def _target(db, uid):
    target = db.execute("""SELECT id,login,status,twofa_scheme,twofa_totp_key FROM users
                           WHERE id=? AND type='User' AND auth_source_id IS NULL AND status=1""", (uid,)).fetchone()
    return target if target and target["twofa_scheme"] == "totp" else None


def _reset_token(secret, host, path, target):
    revision = hashlib.sha256(repr(tuple(target)).encode()).hexdigest()
    return csrf(secret, host, path + ":" + revision)


def reset_form(db, session, uid):
    if settings(db).get("twofa") == "0":
        return ""
    target = _target(db, uid)
    if not target:
        return ""
    path = f"/users/{uid}/twofa/deactivate"
    token = _reset_token(session.secret, session.host, path, target)
    return ("<h2>Reset two-factor authentication</h2><p>This will sign the user out and remove all backup codes.</p>"
            + _form(path, token, PASSWORD + CONFIRM, "Reset authenticator"))


def remove_pairing(db, target, actor, now):
    uid = target["id"]
    db.execute("""UPDATE users SET twofa_scheme=NULL,twofa_totp_key=NULL,twofa_totp_last_used_at=NULL,
                  updated_on=? WHERE id=?""", (_stamp(now), uid))
    revoke_login_tokens(db, uid)
    _remove_codes(db, uid)
    enqueue_factor(db, target, "unpaired", actor=actor["login"])


def _remove_codes(db, uid):
    db.execute("DELETE FROM tokens WHERE user_id=? AND action='twofa_backup_code'", (uid,))


def _codes(db, user, now):
    uid = user["id"]
    _remove_codes(db, uid)
    codes = [secrets.token_hex(6) for _ in range(10)]
    stamp = _stamp(now)
    for code in codes:
        db.execute("""INSERT INTO tokens(user_id,action,value,created_on,updated_on)
                      VALUES(?,'twofa_backup_code',?,?,?)""", (uid, code, stamp, stamp))
    enqueue_factor(db, user, "backup_generated")
    items = "".join(f"<li><code>{code}</code></li>" for code in codes)
    return f"<p>Save these codes now. Each code works once. Previous codes are invalid.</p><ol>{items}</ol>"


def _pair(db, host, secret, user, proof, fields, policy, now, attempts, auth):
    from python_core_browser import _redirect

    uid = user["id"]
    if fields is not None and "cancel" in fields:
        if fields.get("cancel") != "1" or fields.keys() - {"cancel", "twofa_code"}:
            raise InvalidProjectQuery
        db.execute("UPDATE users SET twofa_totp_key=NULL WHERE id=?", (uid,))
        return _redirect("/login", b"")
    stored = db.execute("SELECT twofa_totp_key FROM users WHERE id=?", (uid,)).fetchone()[0]
    seed = auth._seed(stored)
    if not seed:
        raise ProjectUnavailable
    if fields is None:
        uri = auth.otp(seed).get_provisioning_uri(user["login"], host.decode("ascii"))
        image = auth.qr(uri).png_data_uri(scale=5)
        manual = escape(base64.b32encode(seed).decode("ascii"))
        instructions = (f'<p>Scan this QR code or enter the setup key manually.</p>'
                        f'<img src="{image}" alt="Authenticator setup QR code" style="max-width:100%">'
                        f'<p>Setup key <code>{manual}</code></p>')
        form = _form(ACTIVATE, csrf(secret, host, ACTIVATE), f"<label>Authenticator code{CODE}</label>",
                     "Enable authenticator", cancel=True)
        return _page("Set up an authenticator", instructions + form, qr=True)
    if fields.keys() != {"twofa_code"}:
        raise InvalidProjectQuery
    if attempts.limited(user["login"]):
        return _page("Try again later", "", 429, cookie=b"")
    matched = auth.match(seed, "".join(fields["twofa_code"].split()), now)
    if matched is None:
        attempts.failed(user["login"])
        attempt = int(secret[1:2])
        if attempt >= 3:
            db.execute("UPDATE users SET twofa_totp_key=NULL WHERE id=?", (uid,))
            return _redirect("/login", b"")
        replacement = challenge(db, host, uid, proof["created_on"], stage=f"q{attempt + 1}")
        return _page("Invalid code", f'<a href="{ACTIVATE}/confirm">Try again</a>', 401, cookie=replacement)
    db.execute("""UPDATE users SET twofa_scheme='totp',twofa_totp_last_used_at=?,updated_on=? WHERE id=?""",
               (matched, _stamp(now), uid))
    revoke_login_tokens(db, uid)
    _remove_codes(db, uid)
    enqueue_factor(db, user, "paired")
    enrolled = local_user(db, policy, uid=uid, allow_totp=True)
    return _redirect("/my/account", new_session(db, host, enrolled, now, login=True))


def _page(title, body, status=200, *, qr=False, cookie=None):
    from python_core_browser import FORM_STYLE, _document

    parts = [_start(title, FORM_STYLE), f"<h1>{title}</h1>", body, '<p><a href="/my/account">My account</a></p>']
    doc = page(parts, status)
    if qr:
        doc = replace(doc, policy=doc.policy + b"; img-src data:")
    return _document(doc, cookie)


def _verify(db, user, fields, attempts, auth, now, *, factor=False):
    expected = {"password", "confirm"} | ({"twofa_code"} if factor else set())
    if fields.keys() != expected or fields["confirm"] != "1" or "\x00" in fields["password"]:
        raise InvalidProjectQuery
    status = attempts.verify(user["login"], fields["password"], user)
    if status == 200 and factor and not auth.verify(db, user, fields["twofa_code"], now):
        attempts.failed(user["login"])
        status = 401
    if status != 200:
        return _page("Verification failed", "<p>Try again later.</p>" if status == 429 else "<p>Check your credentials.</p>", status)


def pairing_request(database, host, path, method, credential, headers, body, attempts, auth, admin):
    from python_core_browser import _cookie, _redirect

    secret = _cookie(headers, credential)
    reset = RESET.fullmatch(path)
    post = method == "POST"
    fields = None
    if post:
        check_form_request(headers, host)
        fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields,
                             max_form_fields=5)
        received = fields.pop("authenticity_token", "")
        if not reset:
            check_token(secret, received, csrf(secret, host, path))
    operation = WriteOperation.BROWSER_PAIRING if post else WriteOperation.BROWSER_SESSION
    with browser_snapshot(database, operation) as db:
        policy = settings(db)
        if policy.get("twofa") == "0":
            raise ProjectUnavailable
        now = datetime.now(UTC)
        proof = None
        if secret.startswith((b"e.", b"q")):
            pairing = secret.startswith(b"q")
            if path not in ((ACTIVATE, ACTIVATE + "/confirm") if pairing else (SELECT, *INIT)):
                raise ProjectUnavailable
            proof = pending(db, host, secret, now, consume=post, enrollment=True)
            user = local_user(db, policy, uid=proof["user_id"], enrolling=True) if proof else None
        else:
            user = session_user(db, host, secret, policy, now)
        if not user:
            return _redirect("/login", b"")
        if password_due(user, policy, now):
            return _redirect("/my/password")
        uid = user["id"]
        if reset:
            target_id = identifier(reset["uid"])
            if not admin or not user["admin"] or uid == target_id:
                raise ProjectUnavailable
            target = _target(db, target_id)
            if not target:
                raise ProjectUnavailable
            check_token(secret, received, _reset_token(secret, host, path, target))
            failure = _verify(db, user, fields, attempts, auth, now)
            if failure:
                return failure
            remove_pairing(db, target, user, now)
            return _redirect(f"/users/{target_id}/edit")
        if path in (ACTIVATE, ACTIVATE + "/confirm"):
            if not proof:
                raise ProjectUnavailable
            return _pair(db, host, secret, user, proof, fields, policy, now, attempts, auth)
        if not user["twofa_scheme"]:
            if path == SELECT:
                controls = _hidden("scheme", "totp") + ("" if proof else PASSWORD + CONFIRM)
                return _page("Two-factor authentication",
                             _form(INIT[0], csrf(secret, host, INIT[0]), controls, "Set up an authenticator"))
            if path not in INIT:
                raise ProjectUnavailable
            if fields.pop("scheme", "totp" if path == INIT[0] else None) != "totp" or proof and fields:
                raise InvalidProjectQuery
            if not proof:
                failure = _verify(db, user, fields, attempts, auth, now)
                if failure:
                    return failure
                end_session(db, host, secret)
            db.execute("UPDATE users SET twofa_totp_key=? WHERE id=?", (auth.new_key(), uid))
            cookie = challenge(db, host, uid, _stamp(now), stage="q1")
            return _redirect(ACTIVATE + "/confirm", cookie)
        if path == SELECT:
            controls = "".join(_form(url + "/init", csrf(secret, host, url + "/init"), "", title)
                               for url, title in ((BACKUP, "Generate backup codes"), (DEACTIVATE, "Remove authenticator")))
            return _page("Two-factor authentication", controls)
        if path == BACKUP:
            return _redirect("/my/account")
        if path in (BACKUP + "/init", DEACTIVATE + "/init"):
            if fields:
                raise InvalidProjectQuery
            return _redirect(path.removesuffix("/init") + "/confirm")
        if path not in (CREATE, BACKUP + "/confirm", DEACTIVATE, DEACTIVATE + "/confirm"):
            raise ProjectUnavailable
        remove = path.startswith(DEACTIVATE)
        if not post:
            url = DEACTIVATE if remove else CREATE
            title = "Remove authenticator" if remove else "Replace backup codes"
            controls = PASSWORD + f"<label>Authenticator or backup code{CODE}</label>" + CONFIRM
            warning = "All sessions and backup codes will be revoked." if remove else "All previous codes will be revoked."
            return _page(title, f"<p>{warning}</p>" + _form(url, csrf(secret, host, url), controls, title))
        failure = _verify(db, user, fields, attempts, auth, now, factor=True)
        if failure:
            return failure
        if remove:
            remove_pairing(db, user, user, now)
            return _redirect("/login", b"")
        codes = _codes(db, user, now)
        return _page("Backup codes", codes, cookie=rotate_session(db, host, secret, uid))
