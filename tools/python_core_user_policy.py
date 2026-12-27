# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared user import and administrator API policy and storage."""

import hashlib
import re
import secrets
import string

from python_core_custom_fields import _list_values
from python_core_writes import FieldError

CLASSES = {"uppercase": "[A-Z]", "lowercase": "[a-z]", "digits": "[0-9]",
           "special_chars": r"[!-/:-@\[-\x60{-~]"}
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def user_policy(db):
    rows = db.execute("""
        SELECT name,value FROM settings WHERE name IN ('default_notification_option','default_language',
            'password_min_length','password_required_char_classes','email_domains_allowed','email_domains_denied',
            'default_users_hide_mail','default_users_no_self_notified','default_users_time_zone','default_users_auto_watch_on')
    """).fetchall()
    policy = dict(rows)
    if len(rows) != len(policy):
        raise ValueError("Ambiguous user policy")
    policy["classes"] = _list_values(policy.get("password_required_char_classes"))
    if set(policy["classes"]) - CLASSES.keys():
        raise ValueError("Unsupported password policy")
    return policy


class InvalidUser(Exception):
    """Only constant errors may be returned to the import history."""


def _domain_in(domain, entries):
    for item in re.split(r"[\s,]+", entries.lower()):
        if item and (domain.endswith(item) if item.startswith(".") else domain == item):
            return True
    return False


def normalize_email(address, policy):
    local, _, domain = address.strip().partition("@")
    try:
        domain = domain.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise InvalidUser("Invalid email address.") from exc
    email = f"{local}@{domain}"
    if (max(len(email), len(address.strip())) > 254 or not re.fullmatch(r"[a-zA-Z0-9.!#$%&'*+/=?^_{}|~\x60-]+", local)
            or not all(DOMAIN_LABEL.fullmatch(part) for part in domain.split("."))):
        raise InvalidUser("Invalid email address.")
    allowed = policy.get("email_domains_allowed") or ""
    denied = policy.get("email_domains_denied") or ""
    if _domain_in(domain, denied) or allowed.strip() and not _domain_in(domain, allowed):
        raise InvalidUser("Email domain is not permitted.")
    return email


def generate_password(policy):
    groups = [string.ascii_lowercase, string.ascii_uppercase, string.digits]
    if "special_chars" in policy["classes"]:
        groups.append(string.punctuation)
    length = max(int(policy.get("password_min_length", "8")) + 2, 10)
    if length > 4096:
        raise ValueError("Unsupported generated password length")
    characters = [secrets.choice(group) for group in groups]
    alphabet = "".join(groups)
    characters.extend(secrets.choice(alphabet) for _ in range(length - len(groups)))
    secrets.SystemRandom().shuffle(characters)
    return "".join(characters)


def password_errors(password, identity, policy):
    errors = [FieldError("password", "must_contain_" + key)
              for key in policy["classes"] if not re.search(CLASSES[key], password)]
    minimum = int(policy.get("password_min_length", "8"))
    if len(password) < minimum:
        errors.append(FieldError("password", "too_short", minimum))
    if any(password.casefold() == item.casefold() for item in identity):
        errors.append(FieldError("password", "too_simple"))
    return errors


def credentials(password, identity, policy, external):
    if not password or external:
        return None, ""
    if password_errors(password, identity, policy):
        raise InvalidUser("Password does not meet the site policy.")
    return password_hash(password)


def password_hash(password):
    # User#check_password? expects a Redmine salt and the existing two-stage digest.
    salt = secrets.token_hex(16)
    return salt, password_digest(password, salt)


def password_digest(password, salt):
    inner = hashlib.sha1(password.encode()).hexdigest()
    return hashlib.sha1((salt + inner).encode()).hexdigest()


def insert_user(db, now, login, first, last, email, admin, status, language, source, must_change,
                salt, digest, notification):
    stamp = now.replace(tzinfo=None).isoformat(" ")
    changed = now.replace(tzinfo=None, microsecond=0).isoformat(" ") if salt else None
    uid = db.execute("""
        INSERT INTO users(type,login,firstname,lastname,admin,status,language,auth_source_id,must_change_passwd,
                          salt,hashed_password,passwd_changed_on,mail_notification,created_on,updated_on)
        VALUES('User',?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (login, first, last, admin, status, language,
          source, must_change, salt, digest, changed,
          notification, stamp, stamp)).lastrowid
    db.execute("""
        INSERT INTO email_addresses(user_id,address,is_default,notify,created_on,updated_on) VALUES(?,?,TRUE,TRUE,?,?)
    """, (uid, email, stamp, stamp))
    return uid
