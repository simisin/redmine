# SPDX-License-Identifier: GPL-2.0-or-later
"""Authentication policy forms and reviewed site-wide authenticator removal."""

import re
from datetime import UTC, datetime
from hashlib import sha256
from html import escape

from python_catalog import MAX_ROWS
from python_core_custom_fields import _list_values
from python_core_issue_list import _select
from python_core_pairing import remove_pairing
from python_core_projects import InvalidProjectQuery
from python_core_site_fields import fields, yaml_array
from python_core_user_editor import YES_NO, _checks

CLASSES = "password_required_char_classes"
LENGTH = "password_min_length"
NULLABLE = set()
DEFAULTS = {
    # Standalone anonymous reads require an explicit zero even on an empty Rails database.
    "login_required": "1", "autologin": "0", "self_registration": "2", "show_custom_fields_on_registration": "1",
    LENGTH: "8", CLASSES: (), "password_max_age": "0", "lost_password": "1", "twofa": "1",
    "session_lifetime": "0", "session_timeout": "0",
}
CHARACTERS = {"uppercase": "Uppercase", "lowercase": "Lowercase", "digits": "Digits", "special_chars": "Special characters"}


def _periods(days=(), hours=(), *, minutes=False):
    return {"0": "Disabled", **{str(h * 60): f"{h} hour" + ("s" if h != 1 else "") for h in hours},
            **{str(d * 1440 if minutes else d): f"{d} day" + ("s" if d != 1 else "") for d in days}}


OPTIONS = {
    "login_required": ("Require sign-in", YES_NO),
    "autologin": ("Remember sign-in (Rails)", _periods(days=(1, 7, 30, 365))),
    "self_registration": ("Self-registration", {"0": "Disabled", "1": "Email activation",
                                                 "2": "Administrator approval", "3": "Automatic activation"}),
    "show_custom_fields_on_registration": ("Show custom fields during registration", YES_NO),
    "lost_password": ("Allow password recovery by email", YES_NO),
    "password_max_age": ("Require a password change after", _periods(days=(7, 30, 60, 90, 180, 365))),
    "twofa": ("Two-factor authentication", {"0": "Disabled", "1": "Optional",
                                            "3": "Required for administrators", "2": "Required for everyone"}),
    "session_lifetime": ("Session lifetime", _periods(days=(1, 7, 30, 60, 365), hours=(4, 8, 12), minutes=True)),
    "session_timeout": ("Idle timeout", _periods(hours=(1, 2, 4, 8, 12, 24, 48))),
}


def choices(db, current):
    if current["twofa"] == "0":
        return {}
    rows = db.execute("""
        SELECT id,login,twofa_scheme,twofa_totp_key FROM users WHERE type='User' AND twofa_scheme IS NOT NULL
        ORDER BY id LIMIT ?
    """, (MAX_ROWS + 1,)).fetchall()
    if len(rows) > MAX_ROWS or any(row["twofa_scheme"] != "totp" for row in rows):
        return None
    # Reject changes of enrollment even when the same users are paired again.
    return {uid: (login, sha256(str(key).encode()).hexdigest()) for uid, login, _, key in rows}


def decode(name, raw):
    return tuple(_list_values(raw)) if name == CLASSES else raw


def encode(name, value):
    return "---" + yaml_array(value) if name == CLASSES else value


def unchanged(name, before, after):
    return set(before) == set(after) if name == CLASSES else before == after


def supported(values, options):
    classes = values[CLASSES]
    return (len(classes) == len(set(classes)) and set(classes) <= CHARACTERS.keys()
            and all(values[key] in allowed for key, (_, allowed) in OPTIONS.items()))


def controls(values, options, disabled):
    def control(key):
        label, allowed = OPTIONS[key]
        return _select(f"settings[{key}]", label, allowed, values[key])

    parts = ['<div class="panels">', f'<fieldset{disabled}><legend>Access and registration</legend>',
             control("login_required"), '<p>Visitors need an explicit public access setting. '
             'Missing local settings require sign-in.</p>', control("self_registration"),
             control("show_custom_fields_on_registration"), control("lost_password"),
             '<p>Registration and recovery also require local registration mode.</p></fieldset>',
             f'<fieldset{disabled}><legend>Passwords</legend>',
             f'<label>Minimum length<input type="number" name="settings[{LENGTH}]" min="1" max="1024" '
             f'value="{escape(values[LENGTH])}" required></label>',
             '<fieldset><legend>Required characters</legend>', _checks(f"settings[{CLASSES}][]", CHARACTERS, values[CLASSES]),
             '</fieldset>', control("password_max_age"), '</fieldset>',
             f'<fieldset{disabled}><legend>Sessions</legend>', control("session_lifetime"), control("session_timeout"),
             control("autologin"), '<p>Local sessions expire after at most one day or one idle hour. '
             'Remembered sign-in applies only to Rails.</p></fieldset>',
             f'<fieldset{disabled}><legend>Authenticator policy</legend>', control("twofa"),
             '<p>Enable local authenticator management before requiring enrollment.</p>']
    if options is None:
        parts.append('<p>Use Rails to disable unsupported or oversized sets of pairings.</p>')
    elif options:
        parts.extend([f'<p>Disabling this policy removes {len(options)} authenticator pairing(s), '
                      'revokes their backup codes and signs those users out, including you.</p>',
                      '<label><input type="checkbox" name="confirm_unpair" value="1"> '
                      'Remove all authenticators when disabling two-factor authentication</label>',
                      '<label>Your current authenticator or backup code (only for removal)'
                      '<input name="twofa_code" type="password" maxlength="128" autocomplete="one-time-code"></label>'])
    return parts + ['</fieldset></div>']


def submitted(pairs, options):
    keys = DEFAULTS.keys() - {CLASSES}
    group = f"settings[{CLASSES}][]"
    form = fields(pairs, {f"settings[{key}]" for key in keys}, [group])
    values = {key: form[f"settings[{key}]"] for key in keys}
    values[CLASSES] = form[group]
    if not supported(values, options):
        raise InvalidProjectQuery
    if not re.fullmatch("[1-9][0-9]{0,3}", values[LENGTH]) or int(values[LENGTH]) > 1024:
        return values, ["Choose a minimum length from 1 to 1024 characters."]
    return values, []


def apply_policy(db, user, current, values, targets, proof, attempts, authenticator, factor_admin):
    before, after = current["twofa"], values["twofa"]
    if before != after and after != "0" and not (authenticator and authenticator.manage):
        # Re-enabling even the optional policy restores mandatory enrollment for group members.
        if after in ("2", "3") or before == "0" and db.execute("""
            SELECT 1 FROM groups_users g JOIN users u ON u.id=g.group_id WHERE u.twofa_required=TRUE LIMIT 1
        """).fetchone():
            return ["Enable local authenticator management before requiring two-factor authentication."]
    if before == "0" or after != "0" or targets == {}:
        if proof.get("confirm_unpair") or proof.get("twofa_code"):
            raise InvalidProjectQuery
        return []
    if targets is None or not factor_admin or user["id"] not in targets or not authenticator:
        return ["Removing all pairings requires a paired administrator with authenticator management rights."]
    if proof.get("confirm_unpair") != "1" or not proof.get("twofa_code"):
        return ["Confirm removal and enter your authenticator or backup code."]
    now = datetime.now(UTC)
    if not authenticator.verify(db, user, proof["twofa_code"], now):
        attempts.failed(user["login"])
        return ["Check your authenticator or backup code."]
    for uid, (login, _) in targets.items():
        remove_pairing(db, {"id": uid, "login": login}, user, now)
    return []
