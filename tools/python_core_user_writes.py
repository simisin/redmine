# SPDX-License-Identifier: GPL-2.0-or-later
"""Administrator user creation and updates in the standalone API."""

import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from python_catalog import WriteOperation
from python_core_auth import authenticated_snapshot, revoke_login_tokens
from python_core_custom_fields import _list_values
from python_core_group_writes import _change_users, _ids, _required
from python_core_locale import LOCALES
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, query_parameters
from python_core_time_policy import ZONES, local_day
from python_core_user_mail import enqueue, enqueue_changes, valid_recipient
from python_core_user_policy import (
    InvalidUser, generate_password, insert_user, normalize_email, password_errors, password_hash, user_policy,
)
from python_core_users import parse_includes, profile_document
from python_core_write_fields import _form, _xml, prepare_fields, save_fields
from python_core_writes import FieldError, WriteResponse, decode_body, identifier, unique_fields, validation_errors
from python_tracker_xml_route import _text

TEXT = {"login", "firstname", "lastname", "mail", "language", "mail_notification", "password", "password_confirmation"}
FLAGS = {"admin", "must_change_passwd", "generate_password"}
ATTRIBUTES = TEXT | FLAGS | {"status", "auth_source_id", "custom_fields", "custom_field_values",
                             "group_ids", "notified_project_ids"}
NOTIFICATIONS = {"all", "selected", "only_my_events", "only_assigned", "only_owner", "only_my_watches", "none"}


def _xml_user(root):
    data = {}
    for node in list(root):
        if node.tag == "pref":
            if "pref" in data or (node.tail or "").strip():
                raise InvalidProjectQuery
            data["pref"] = _xml(node, "pref")
            root.remove(node)
    data["user"] = _xml(root, "user")
    if "send_information" in data["user"]:
        data["send_information"] = data["user"].pop("send_information")
    return data


def _form_user(pairs):
    data = unique_fields([(k, v) for k, v in pairs if k == "send_information"])
    data["user"] = _form([(k, v) for k, v in pairs if k != "send_information" and not k.startswith("pref[")], "user")
    data["pref"] = _form([(k, v) for k, v in pairs if k.startswith("pref[")], "pref")
    return data


def _flag(value):
    result = _required(value)
    if result is None:
        raise InvalidProjectQuery
    return result


def _decode(query, headers, body):
    params = query_parameters(query, {"include", "send_information"})
    data = decode_body(headers, body, json_fields=lambda data: data, xml_fields=_xml_user, form_fields=_form_user)
    return user_attributes(data, params)


def user_attributes(data, params):
    if (not isinstance(data, dict) or data.keys() - {"user", "pref", "send_information"}
            or data.keys() & params.keys()):
        raise InvalidProjectQuery
    attrs, pref = data.get("user"), data.get("pref", {})
    if (not isinstance(attrs, dict) or attrs.keys() - ATTRIBUTES
            or not isinstance(pref, dict) or pref.keys() - {"hide_mail", "time_zone"}):
        raise InvalidProjectQuery
    for key in FLAGS & attrs.keys():
        attrs[key] = _flag(attrs[key])
    if "hide_mail" in pref:
        pref["hide_mail"] = _flag(pref["hide_mail"])
    try:
        for key in TEXT & attrs.keys():
            _text(attrs[key])
            if attrs[key] is None and key not in ("password", "password_confirmation"):
                attrs[key] = ""
        zone = _text(pref.get("time_zone"))
        if zone:
            ZoneInfo(ZONES.get(zone, zone))
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise InvalidProjectQuery from exc
    notify = _flag(data.get("send_information", params.get("send_information", False)))
    return attrs, pref, notify, parse_includes(params.get("include", ""))


def _preferences(db, uid, pref, policy):
    if "hide_mail" in pref:
        pref = {**pref, "hide_mail": bool(pref["hide_mail"])}
    if db.execute("SELECT 1 FROM user_preferences WHERE user_id=?", (uid,)).fetchone():
        for key in ("time_zone", "hide_mail"):
            if key in pref:
                db.execute(f"UPDATE user_preferences SET {key}=? WHERE user_id=?", (pref[key], uid))
        return
    watch = ["issue_created", "issue_contributed_to"]
    if "default_users_auto_watch_on" in policy:
        watch = _list_values(policy["default_users_auto_watch_on"])
    if set(watch) - {"issue_created", "issue_contributed_to", "issue_assigned_to_me"}:
        raise ValueError("Unsupported watch preference")
    # Preserve the symbol keys and types expected by UserPreference#others.
    items = "".join(f"\n- {event}" for event in watch) or " []"
    skip = "true" if policy.get("default_users_no_self_notified", "1") == "1" else "false"
    others = f"---\n:no_self_notified: {skip}\n:auto_watch_on:{items}\n"
    hide = pref.get("hide_mail", policy.get("default_users_hide_mail", "1") == "1")
    zone = pref.get("time_zone", policy.get("default_users_time_zone", ""))
    db.execute("INSERT INTO user_preferences(user_id,hide_mail,time_zone,others) VALUES(?,?,?,?)",
               (uid, hide, zone, others))


def _groups(db, uid, requested):
    ids = set(_ids(requested))
    if ids:
        marks = ",".join("?" for _ in ids)
        count = db.execute(f"SELECT count(*) FROM users WHERE type='Group' AND id IN ({marks})", tuple(ids)).fetchone()[0]
        if count != len(ids):
            raise ProjectNotFound
    current = {r[0] for r in bounded_rows(db, "SELECT group_id FROM groups_users WHERE user_id=?", (uid,))}
    return current - ids, ids - current


def profile_names(attrs, old, errors, *, include_login=False):
    values = {}
    for key, limit in (("login", 60), ("firstname", 30), ("lastname", 255)):
        if key == "login" and not include_login:
            continue
        value = attrs.get(key, old.get(key, ""))
        if not value.strip():
            errors.append(FieldError(key, "blank"))
        if len(value) > limit:
            errors.append(FieldError(key, "too_long", limit))
        if "\n" in value or "\r" in value:
            errors.append(FieldError(key, "invalid"))
        values[key] = value
    return values


def _identity(db, uid, attrs, old, address, policy, errors):
    values = profile_names(attrs, old, errors, include_login=True)
    login = values["login"]
    if not re.fullmatch(r"[a-zA-Z0-9_@.-]*", login):
        errors.append(FieldError("login", "invalid"))
    if login and db.execute("""
        SELECT 1 FROM users WHERE lower(login)=lower(?) AND (? IS NULL OR id<>?)
    """, (login, uid, uid)).fetchone():
        errors.append(FieldError("login", "taken"))
    email = attrs["mail"] if "mail" in attrs else (address["address"] if address else "")
    return values, validate_email(db, email, address, policy, errors)


def validate_email(db, raw, address, policy, errors):
    email = raw.strip()
    if not email:
        errors.append(FieldError("mail", "blank"))
    elif not address or email != address["address"]:
        try:
            email = normalize_email(email, policy)
        except InvalidUser:
            errors.append(FieldError("mail", "invalid"))
        else:
            if not valid_recipient(email):
                errors.append(FieldError("mail", "invalid"))
        aid = address["id"] if address else None
        if db.execute("""
            SELECT 1 FROM email_addresses WHERE lower(address)=lower(?) AND (? IS NULL OR id<>?)
        """, (email, aid, aid)).fetchone():
            errors.append(FieldError("mail", "taken"))
    return email


def _account(db, attrs, old, policy, values, errors):
    for flag in ("admin", "must_change_passwd"):
        values[flag] = bool(attrs[flag]) if flag in attrs else old.get(flag, False)
    status = attrs.get("status", old.get("status", 1))
    if isinstance(status, str) and re.fullmatch(r"-?[0-9]{1,19}", status):
        status = int(status)
    if type(status) is not int or status not in (1, 2, 3):
        errors.append(FieldError("status", "invalid"))
    values["status"] = status
    source = attrs.get("auth_source_id", old.get("auth_source_id"))
    source = None if source in (None, "") else identifier(source)
    if source and not db.execute("SELECT 1 FROM auth_sources WHERE id=?", (source,)).fetchone():
        errors.append(FieldError("auth_source", "invalid"))
    values["auth_source_id"] = source
    profile_settings(attrs, old, policy, values, errors)


def profile_settings(attrs, old, policy, values, errors):
    language = attrs.get("language", old.get("language", policy.get("default_language", "en")))
    if "language" in attrs and language and language.lower() not in LOCALES:
        errors.append(FieldError("language", "inclusion"))
    values["language"] = language
    notification = attrs.get("mail_notification", old.get("mail_notification"))
    if not old and not notification:
        notification = policy.get("default_notification_option", "only_assigned")
    if notification and notification not in NOTIFICATIONS and notification != old.get("mail_notification"):
        errors.append(FieldError("mail_notification", "inclusion"))
    values["mail_notification"] = notification


def _password(db, uid, attrs, old, values, email, policy, errors):
    if values["auth_source_id"]:
        return None
    password = attrs.get("password")
    if uid and not (password or "").strip():
        password = None
    generate = attrs.get("generate_password")
    if password is not None and (password.strip() or not generate):
        aliases = bounded_rows(db, "SELECT address FROM email_addresses WHERE user_id=?", (uid,))
        identity = [values["login"], values["firstname"], values["lastname"], email, *(r[0] for r in aliases)]
        errors.extend(password_errors(password, identity, policy))
        if attrs.get("password_confirmation") is not None and attrs["password_confirmation"] != password:
            errors.append(FieldError("password", "confirmation"))
    if generate:
        return generate_password(policy)
    if not password and old.get("auth_source_id"):
        errors.append(FieldError("password", "blank"))
    return password


def _update(db, uid, old, values, password, address, email, now):
    stamp = now.replace(tzinfo=None).isoformat(" ")
    source_changed = old["auth_source_id"] != values["auth_source_id"]
    locked = old["status"] != values["status"] and values["status"] != 1
    changed = {k: v for k, v in values.items() if old[k] != v}
    if password or source_changed:
        changed["salt"], changed["hashed_password"] = password_hash(password) if password else (None, "")
        changed["passwd_changed_on"] = now.replace(tzinfo=None, microsecond=0).isoformat(" ") if password else None
    if changed:
        changed["updated_on"] = stamp
        # Keys come exclusively from the fixed column set built above.
        assignments = ",".join(f"{name}=?" for name in changed)
        db.execute(f"UPDATE users SET {assignments} WHERE id=? AND type='User'", (*changed.values(), uid))
    if not address:
        db.execute("""
            INSERT INTO email_addresses(user_id,address,is_default,notify,created_on,updated_on) VALUES(?,?,TRUE,TRUE,?,?)
        """, (uid, email, stamp, stamp))
    elif email != address["address"]:
        db.execute("UPDATE email_addresses SET address=?,updated_on=? WHERE id=?", (email, stamp, address["id"]))
    if password or source_changed or locked or not address or email != address["address"]:
        revoke_login_tokens(db, uid)


def load_account(db, uid):
    if uid is None:
        return {}, None
    row = db.execute("""
        SELECT login,firstname,lastname,admin,status,language,auth_source_id,must_change_passwd,mail_notification,
               updated_on,created_on,passwd_changed_on,twofa_scheme
        FROM users WHERE id=? AND type='User'
    """, (uid,)).fetchone()
    if not row:
        raise ProjectNotFound
    old = dict(row)
    addresses = db.execute("SELECT id,address FROM email_addresses WHERE user_id=? AND is_default=TRUE LIMIT 2",
                           (uid,)).fetchall()
    if len(addresses) > 1:
        raise ValueError("Ambiguous primary email")
    address = addresses[0] if addresses else None
    return old, address


def save_notifications(db, uid, notification, projects):
    db.execute("UPDATE members SET mail_notification=FALSE WHERE user_id=?", (uid,))
    if notification == "selected":
        db.executemany("UPDATE members SET mail_notification=TRUE WHERE user_id=? AND project_id=?",
                       [(uid, pid) for pid in projects])


def save_account(db, caller, uid, old, address, attrs, pref, notify):
    """Validate the entire account before saving it in the caller's transaction."""
    create = uid is None
    if create and "group_ids" in attrs:
        raise InvalidProjectQuery
    remove, add = _groups(db, uid, attrs["group_ids"]) if "group_ids" in attrs else ((), ())
    projects = _ids(attrs["notified_project_ids"]) if "notified_project_ids" in attrs else None
    now, policy, errors = datetime.now(UTC), user_policy(db), []
    values, email = _identity(db, uid, attrs, old, address, policy, errors)
    _account(db, attrs, old, policy, values, errors)
    password = _password(db, uid, attrs, old, values, email, policy, errors)
    fields = prepare_fields(db, "User", None, uid, attrs, [], True, local_day(db, caller.uid, now), errors)
    if errors:
        return uid, errors
    actor = caller.user["login"]
    if create:
        salt, digest = password_hash(password) if password else (None, "")
        uid = insert_user(db, now, values["login"], values["firstname"], values["lastname"], email,
                          values["admin"], values["status"], values["language"], values["auth_source_id"],
                          values["must_change_passwd"], salt, digest, values["mail_notification"])
        enqueue(db, actor, uid, values["login"], notify, values["admin"] and values["status"] == 1)
    else:
        _update(db, uid, old, values, password, address, email, now)
        enqueue_changes(db, actor, uid, old, values, address, email, bool(password), notify and uid != caller.uid)
    _preferences(db, uid, pref, policy)
    save_fields(db, "User", uid, fields)
    for gid in sorted(add):
        _change_users(db, gid, [uid], [])
    for gid in sorted(remove):
        _change_users(db, gid, [], [uid])
    if projects is not None and not create:
        save_notifications(db, uid, values["mail_notification"], projects)
    return uid, []


def change_user(path, route, method, credential, query, headers, body, language, *, host, avatar_server, allow_groups):
    attrs, pref, notify, includes = _decode(query, headers, body)
    create = method == "POST"
    operation = WriteOperation.CREATE_USER if create else WriteOperation.UPDATE_USER
    with authenticated_snapshot(path, credential, operation=operation) as (db, caller):
        if not caller.admin or "group_ids" in attrs and not allow_groups:
            raise ProjectUnavailable
        uid = None
        if not create:
            uid = caller.uid if route["id"] == "current" else identifier(route["id"])
        old, address = load_account(db, uid)
        uid, errors = save_account(db, caller, uid, old, address, attrs, pref, notify)
        if errors:
            return validation_errors(db, caller.uid, language, errors, route["format"])
        if not create:
            return WriteResponse(204)
        result = profile_document(db, uid, caller, includes, avatar_server, route["format"])
        return WriteResponse(201, result, b"https://" + host + f"/users/{uid}".encode())
