# SPDX-License-Identifier: GPL-2.0-or-later
"""Create Redmine principals from administrator-owned CSV imports."""

import os
import re
import secrets
import stat
from dataclasses import dataclass

from python_core_custom_fields import FORMATS
from python_core_import_csv import InvalidCSV
from python_core_import_mapping import BATCH, custom_value, recheck_mapping
from python_core_issue_fields import field_choices
from python_core_locale import LOCALES, anonymous_locale, caller_language, label, language_settings
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_user_mail import enqueue
from python_core_user_policy import InvalidUser, credentials, insert_user, normalize_email, user_policy
from python_core_write_fields import prepare_fields, save_fields
from python_core_writes import validation_messages

STATUS = {"active": 1, "registered": 2, "locked": 3}


def load_cipher(path):
    """Only load the optional encryption backend for an enabled import service."""
    if path is None or not path.is_absolute() or path.resolve() != path:
        raise ValueError("Supply an absolute user import key path without links")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077
                or info.st_nlink != 1 or info.st_size != 32):
            raise ValueError("Expected a private 32-byte user import key")
        key = os.read(fd, 33)
        if len(key) != 32:
            raise ValueError("Incomplete user import key")
        return AESGCM(key)
    finally:
        os.close(fd)


def seal(cipher, uid, token, data):
    nonce = secrets.token_bytes(12)
    return nonce + cipher.encrypt(nonce, data, f"UserImport:{uid}:{token}".encode())


def unseal(cipher, uid, token, data):
    from cryptography.exceptions import InvalidTag

    try:
        return cipher.decrypt(data[:12], data[12:], f"UserImport:{uid}:{token}".encode())
    except InvalidTag as exc:
        raise ValueError("Invalid user upload") from exc


@dataclass
class UserChoices:
    required = ("login", "firstname", "lastname", "mail")
    labels = {key: "field_" + key for key in (
        "login", "firstname", "lastname", "mail", "language", "status", "auth_source", "password",
        "must_change_passwd", "admin")}
    flags = {"allow_admin": "Allow this import to grant administrator privileges"}
    custom: dict

    @classmethod
    def load(cls, db, caller):
        if not caller.admin:
            raise ProjectUnavailable
        fields = db.execute("""
            SELECT id,name,field_format,multiple,format_store,possible_values,custom_fields.regexp
            FROM custom_fields WHERE type='UserCustomField' ORDER BY position,id LIMIT 257
        """).fetchall()
        if len(fields) > 256:
            raise ValueError("Too many user custom fields")
        custom = {}
        for field in fields:
            if field["field_format"] in FORMATS - {"attachment", "version", "user"} and not field["regexp"]:
                custom[field["id"]] = (field, field_choices(db, caller, None, field))
        return cls(custom)

    def constants(self):
        return {key: {} for key in (*self.labels, *self.flags, *(f"cf_{fid}" for fid in self.custom))}

    @staticmethod
    def validate(mapping, header, db, actor, language):
        if ("admin" in mapping) != ("allow_admin" in mapping):
            raise InvalidCSV("Select both the administrator column and the privilege confirmation to import admins.")
        locale = anonymous_locale(caller_language(db, actor.uid, language_settings(db)), language)
        aliases = {"password", label(locale, "field_password").casefold()}
        protected = {i for i, name in enumerate(header) if name.strip().casefold() in aliases}
        if "password" in mapping:
            protected.add(int(mapping["password"]))
        if any(int(value) in protected for key, value in mapping.items() if key not in ("password", "allow_admin")):
            raise InvalidCSV("Password columns cannot be used for other fields.")
        return locale


def _create(db, actor, choices, policy, settings, row, now, language):
    mapping = settings["mapping"]

    def cell(key):
        if key not in mapping or int(mapping[key]) >= len(row):
            return ""
        value = row[int(mapping[key])]
        return value if value.strip() else ""

    def flag(key):
        value = cell(key).strip().casefold()
        if value not in policy["flags"]:
            raise InvalidUser("Check the administrator and password change flags.")
        return policy["flags"][value]

    login, first, last = (cell(key).strip() for key in ("login", "firstname", "lastname"))
    if not re.fullmatch(r"[a-zA-Z0-9_@.-]{1,60}", login):
        raise InvalidUser("Invalid login.")
    if not 1 <= len(first) <= 30 or not 1 <= len(last) <= 255 or any(c in first + last for c in "\r\n"):
        raise InvalidUser("Check first and last names.")
    email = normalize_email(cell("mail"), policy)
    if db.execute("SELECT 1 FROM users WHERE lower(login)=lower(?)", (login,)).fetchone():
        raise InvalidUser("Login has already been taken.")
    if db.execute("SELECT 1 FROM email_addresses WHERE lower(address)=lower(?)", (email,)).fetchone():
        raise InvalidUser("Email address has already been taken.")
    locale = LOCALES.get(cell("language").lower())
    status = STATUS.get(cell("status").strip().lower() or "active")
    if not status:
        raise InvalidUser("Invalid account status.")
    source = None
    if cell("auth_source"):
        matches = db.execute("SELECT id FROM auth_sources WHERE name=? LIMIT 2", (cell("auth_source"),)).fetchall()
        if len(matches) != 1:
            raise InvalidUser("Unknown or ambiguous authentication source.")
        source = matches[0][0]
    salt, digest = credentials(cell("password"), (login, first, last, email), policy, source)
    values = {}
    for fid, (field, options) in choices.custom.items():
        raw = cell(f"cf_{fid}")
        if raw:
            parts = [part.strip() for part in raw.split(",")] if field["multiple"] else [raw]
            converted = [custom_value(field, options, part, settings["date_format"]) for part in parts]
            values[fid] = converted if field["multiple"] else converted[0]
    errors = []
    changes = prepare_fields(db, "User", None, None, {"custom_field_values": values}, [], True, now.date(), errors)
    if errors:
        raise InvalidUser("\n".join(validation_messages(db, actor.uid, language, errors))[:2048])
    admin = flag("admin")
    uid = insert_user(db, now, login, first, last, email, admin, status,
                      locale.stem if locale else policy.get("default_language", "en"), source,
                      flag("must_change_passwd"), salt, digest, policy.get("default_notification_option", "only_assigned"))
    save_fields(db, "User", uid, changes)
    enqueue(db, actor.user["login"], uid, login, settings.get("notifications") == "1", admin and status == 1)
    return uid


def import_users(db, actor, record, settings, rows, now, language):
    choices = UserChoices.load(db, actor)
    recheck_mapping(settings["mapping"], choices)
    try:
        locale = choices.validate(settings["mapping"], rows[0], db, actor, language)
    except InvalidCSV as exc:
        raise InvalidProjectQuery from exc
    policy = user_policy(db)
    policy["flags"] = {"": False, "1": True, "0": False, "yes": True, "no": False,
                       label(locale, "general_text_yes").casefold(): True, label(locale, "general_text_no").casefold(): False}
    position = settings["processed"]
    for row in rows[position + 1:position + BATCH + 1]:
        position += 1
        uid = message = None
        try:
            if len(row) != len(rows[0]):
                raise InvalidUser("The number of columns differs from the header.")
            uid = _create(db, actor, choices, policy, settings, row, now, language)
        except InvalidUser as exc:
            message = str(exc)
        except InvalidProjectQuery:
            message = "Invalid custom field value."
        db.execute("INSERT INTO import_items(import_id,position,obj_id,message) VALUES(?,?,?,?)",
                   (record["id"], position, uid, message))
    settings["processed"] = position
    return position == len(rows) - 1
