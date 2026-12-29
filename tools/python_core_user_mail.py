# SPDX-License-Identifier: GPL-2.0-or-later
"""Build account notices without copying credentials into delivery jobs."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.utils import make_msgid
from html import escape
from pathlib import Path

from python_catalog import ApiDisabled, MAX_ROWS, WriteOperation, user_mail_snapshot
from python_core_account_links import LINKS, account_policy, delivery_link, require_mail_origin
from python_core_notifications import NotificationQueue, translator
from python_core_project_mail import envelope, mail_settings
from python_project_route import _sqlite_file


def initialize(path):
    _sqlite_file(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS python_user_notifications(
                id INTEGER PRIMARY KEY, kind TEXT NOT NULL, actor_login TEXT NOT NULL, subject_login TEXT NOT NULL,
                user_id INTEGER NOT NULL, address_id INTEGER NOT NULL, address TEXT NOT NULL,
                message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
        if "event_address" not in {row[1] for row in db.execute("PRAGMA table_info(python_user_notifications)")}:
            db.execute("ALTER TABLE python_user_notifications ADD COLUMN event_address TEXT")
        db.execute("""
            CREATE INDEX IF NOT EXISTS python_user_pending ON python_user_notifications(id)
            WHERE state='pending'
        """)
        db.commit()


def enqueue(db, actor, uid, login, notify, admin_changed, *, removed=False):
    if not notify and not admin_changed:
        return
    recipients = db.execute("""
        SELECT 'account',user_id,id,address FROM email_addresses WHERE ? AND user_id=? AND is_default=TRUE
        UNION ALL
        SELECT ?,u.id,e.id,e.address FROM users u JOIN email_addresses e ON e.user_id=u.id
        WHERE ? AND u.type='User' AND u.status=1 AND u.admin=TRUE AND (e.is_default=TRUE OR e.notify=TRUE)
        LIMIT ?
    """, (bool(notify), uid, "removed" if removed else "admin", bool(admin_changed), MAX_ROWS + 1)).fetchall()
    _store(db, actor, login, recipients)


def _store(db, actor, login, recipients):
    if len(recipients) > MAX_ROWS:
        raise ValueError("Too many user notification recipients")
    db.executemany("""
        INSERT INTO python_user_notifications(kind,actor_login,subject_login,user_id,address_id,address,message_id)
        VALUES(?,?,?,?,?,?,?)
    """, [(kind, actor, login, user, aid, address, make_msgid(domain="redmine.local"))
          for kind, user, aid, address in recipients])


FACTOR_EVENTS = {
    "backup_used": "twofa_mail_body_backup_code_used",
    "backup_generated": "twofa_mail_body_backup_codes_generated",
    "paired": "twofa_mail_body_security_notification_paired",
    "unpaired": "twofa_mail_body_security_notification_unpaired",
}


SECURITY_SETTINGS = frozenset({
    "login_required", "self_registration", "lost_password", "twofa", "password_required_char_classes",
    "password_min_length", "password_max_age", "session_lifetime", "session_timeout",
    "rest_api_enabled", "jsonp_enabled", "webhooks_enabled", "enabled_scm", "sys_api_enabled", "sys_api_key",
    "mail_handler_api_enabled", "mail_handler_api_key",
})


def enqueue_test(db, uid, login):
    rows = db.execute("SELECT id,address FROM email_addresses WHERE user_id=? AND is_default=TRUE LIMIT 2",
                      (uid,)).fetchall()
    if len(rows) != 1 or rows[0][1] == "admin@dummy.invalid" or not valid_recipient(rows[0][1]):
        raise ValueError("Missing primary test address")
    _store(db, login, login, [("test", uid, *rows[0])])


def enqueue_settings(db, actor, changes):
    names = sorted(SECURITY_SETTINGS.intersection(changes))
    if not names:
        return
    _admin_notice(db, "settings", actor, names)


def enqueue_approval(db, host, uid, login):
    _admin_notice(db, "approval", login, [uid, require_mail_origin(db, host)])


def _admin_notice(db, event, login, details):
    recipients = db.execute("""
        SELECT u.id,e.id,e.address FROM users u JOIN email_addresses e ON u.id=e.user_id
        WHERE u.type='User' AND u.admin=TRUE AND u.status=1 AND (e.is_default=TRUE OR e.notify=TRUE)
        AND e.address<>'admin@dummy.invalid' LIMIT ?
    """, (MAX_ROWS + 1,)).fetchall()
    if len(recipients) > MAX_ROWS:
        raise ValueError("Too many administrator notification recipients")
    db.executemany("""
        INSERT INTO python_user_notifications(kind,actor_login,subject_login,user_id,address_id,address,message_id,event_address)
        VALUES(?,?,?,?,?,?,?,?)
    """, [(event, login, login, user, aid, address, make_msgid(domain="redmine.local"), json.dumps(details))
          for user, aid, address in recipients])


def enqueue_factor(db, user, event, *, actor=None):
    if event not in FACTOR_EVENTS:
        raise ValueError("Unknown factor event")
    recipients = db.execute("""
        SELECT ?,user_id,id,address FROM email_addresses
        WHERE user_id=? AND (is_default=TRUE OR notify=TRUE) AND address<>'admin@dummy.invalid'
        LIMIT ?
    """, (event, user["id"], MAX_ROWS + 1)).fetchall()
    _store(db, actor or user["login"], user["login"], recipients)


def enqueue_changes(db, actor, uid, old, values, address, email, password, notify):
    login = values["login"]
    active = values["status"] == 1
    activation = old["status"] == 2 and active
    elevated = active and values["admin"]
    was_admin = old["status"] == 1 and old["admin"]
    enqueue(db, actor, uid, login, active and notify and not activation, elevated != was_admin, removed=was_admin)
    if activation or password:
        recipients = db.execute("""
            SELECT 'activated',user_id,id,address FROM email_addresses WHERE ? AND user_id=? AND is_default=TRUE
            UNION ALL
            SELECT 'password',user_id,id,address FROM email_addresses
            WHERE ? AND user_id=? AND (is_default=TRUE OR notify=TRUE) AND address<>'admin@dummy.invalid'
            LIMIT ?
        """, (activation, uid, password, uid, MAX_ROWS + 1)).fetchall()
        _store(db, actor, login, recipients)
    if address and address["address"] != email and address["address"] != "admin@dummy.invalid":
        _store(db, actor, login, [("email", uid, address["id"], address["address"])])


ADDRESS_EVENTS = {
    "primary_changed": "change_to", "alias_added": "add", "alias_removed": "remove",
    "alias_enabled": "notify_enabled", "alias_disabled": "notify_disabled",
}


def enqueue_address(db, actor, uid, login, kind, affected, *, former=None):
    """Queue individual notices, including a disabled or removed mailbox itself."""
    rows = db.execute("""
        SELECT id,address FROM email_addresses
        WHERE user_id=? AND (is_default=TRUE OR notify=TRUE OR address=?) ORDER BY id LIMIT ?
    """, (uid, affected, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many address recipients")
    recipients = [(kind, aid, address) for aid, address in rows]
    if former:
        recipients.append(("email" if kind == "primary_changed" else "former_alias",
                           former["id"], former["address"]))
    db.executemany("""
        INSERT INTO python_user_notifications(
            kind,actor_login,subject_login,user_id,address_id,address,message_id,event_address
        ) VALUES(?,?,?,?,?,?,?,?)
    """, [(event, actor, login, uid, aid, address, make_msgid(domain="redmine.local"),
           None if event == "email" else affected)
          for event, aid, address in recipients if address != "admin@dummy.invalid"])


def _address_notice(db, row):
    kind = row["kind"]
    if kind == "former_alias":
        # A deleted address no longer has a row. Never follow a reassignment.
        owner = db.execute("""
            SELECT 0 AS is_default FROM users WHERE id=:user_id AND type='User'
            AND NOT EXISTS (SELECT 1 FROM email_addresses WHERE lower(address)=lower(:address))
        """, dict(row)).fetchone()
    else:
        owner = db.execute("""
            SELECT e.is_default,e.address FROM email_addresses e JOIN users u ON u.id=e.user_id
            WHERE u.type='User' AND u.id=:user_id AND e.id=:address_id AND e.address=:address
            AND (e.is_default=TRUE OR e.notify=TRUE OR (:kind='alias_disabled' AND e.address=:event_address))
        """, dict(row)).fetchone()
    # Server collations can equate different mailbox spellings.
    if not owner or (kind != "former_alias" and owner["address"] != row["address"]):
        return None
    translate = translator(db, row["user_id"])
    event = "remove" if kind == "former_alias" else ADDRESS_EVENTS[kind]
    # Additional mailboxes receive no details about other addresses.
    if not owner["is_default"] and row["event_address"] != row["address"]:
        event = "change"
    return (translate("mail_body_security_notification_" + event)
            .replace("%{field}", translate("field_mail")).replace("%{value}", row["event_address"]))


def valid_recipient(address):
    try:
        Address(addr_spec=address)
    except (HeaderParseError, ValueError):
        return False
    return True


def _message(db, row):
    # Some legacy Rails addresses cannot be represented by the SMTP worker.
    if not valid_recipient(row["address"]):
        return None
    kind = row["kind"]
    account = kind == "account"
    address_event = kind in ADDRESS_EVENTS or kind == "former_alias"
    if address_event:
        notice = _address_notice(db, row)
        if not notice:
            return None
    else:
        user = _recipient(db, row)
        if not user:
            return None
    settings, origin = mail_settings(db)
    translate = translator(db, row["user_id"])
    title = settings.get("app_title", "Redmine")
    login = row["subject_login"]
    if address_event:
        url = origin + "/my/account"
        subject = f"[{title}] {translate('mail_subject_security_notification')}"
        lines = [notice, url]
    elif kind == "test":
        url = origin + "/"
        subject = f"[{title}] Redmine test"
        lines = ["This is a test email sent by Redmine.", url]
    elif kind in LINKS:
        link = delivery_link(db, row, origin, datetime.now(UTC))
        if not link:
            return None
        # Keep the bearer out of X-Redmine-Url and every other header.
        url = origin + LINKS[kind]
        name = "register" if kind == "register" else "lost_password"
        subject = translate("mail_subject_" + name).replace("%{value}", title)
        lines = [translate("mail_body_" + name), link]
        if kind == "recovery":
            lines.append(translate("mail_body_lost_password_validity"))
    elif kind == "settings":
        raw = row["event_address"]
        if not raw or len(raw) > 1024:
            return None
        try:
            names = json.loads(raw)
        except ValueError:
            return None
        if (not isinstance(names, list) or not names or not all(isinstance(n, str) and n in SECURITY_SETTINGS for n in names)
                or len(set(names)) != len(names)):
            return None
        url = origin + "/settings"
        subject = f"[{title}] {translate('mail_subject_security_notification')}"
        lines = [translate("mail_body_settings_updated"), *(" * " + translate("setting_" + n) for n in names),
                 url, f"{translate('field_user')}: {row['actor_login']}", f"{translate('label_date')}: {row['created_on']} UTC"]
    elif kind == "approval":
        if account_policy(db)["self_registration"] != "2":
            return None
        target = db.execute("SELECT id,login FROM users WHERE type='User' AND login=? AND status=2", (login,)).fetchone()
        if not target or target["login"] != login or row["event_address"] != json.dumps([target["id"], origin]):
            return None
        url = origin + "/users?status=2"
        subject = translate("mail_subject_account_activation_request").replace("%{value}", title)
        lines = [translate("mail_body_account_activation_request").replace("%{value}", login), url]
    elif account:
        url = origin + "/login"
        subject = translate("mail_subject_register").replace("%{value}", title)
        lines = [translate("mail_body_account_information"), f"{translate('field_login')}: {login}"]
        if user["auth_source_id"]:
            if not user["name"]:
                return None
            lines.append(translate("mail_body_account_information_external").replace("%{value}", user["name"]))
        elif not db.execute("SELECT 1 FROM settings WHERE name='lost_password' AND value='0'").fetchone():
            lines.append(f"{translate('label_password_lost')}: {origin}/account/lost_password")
        lines.append(f"{translate('label_login')}: {url}")
    elif kind == "activated":
        url = origin + "/login"
        subject = translate("mail_subject_register").replace("%{value}", title)
        lines = [translate("notice_account_activated"), url]
    elif kind in FACTOR_EVENTS:
        url = origin + "/my/account"
        subject = f"[{title}] {translate('mail_subject_security_notification')}"
        notice = translate(FACTOR_EVENTS[kind])
        if kind == "paired":
            notice = notice.replace("%{field}", translate("twofa__totp__name"))
        lines = [notice, url]
    elif kind in ("email", "password"):
        url = origin + "/my/account"
        subject = f"[{title}] {translate('mail_subject_security_notification')}"
        # A former mailbox must not learn the replacement address.
        notice = (translate("mail_body_security_notification_change").replace("%{field}", translate("field_mail"))
                  if kind == "email" else translate("mail_body_password_updated"))
        lines = [notice, url]
    else:
        url = origin + "/users"
        subject = f"[{title}] {translate('mail_subject_security_notification')}"
        key = "mail_body_security_notification_remove" if kind == "removed" else "mail_body_security_notification_add"
        notice = translate(key).replace("%{field}", translate("field_admin"))
        lines = [notice.replace("%{value}", login), f"{translate('field_user')}: {row['actor_login']}", url]
    return _format_message(row, settings, url, subject, lines)


def _recipient(db, row):
    user = db.execute("""
        SELECT u.auth_source_id,s.name,u.login,e.address FROM users u
        JOIN email_addresses e ON e.id=:address_id AND e.user_id=u.id
        LEFT JOIN auth_sources s ON s.id=u.auth_source_id
        WHERE u.id=:user_id AND u.type='User' AND (
            (:kind='email' AND e.is_default=TRUE AND NOT EXISTS (
                SELECT 1 FROM email_addresses WHERE lower(address)=lower(:address)))
            OR (e.address=:address AND (
                (:kind='account' AND u.login=:subject_login AND e.is_default=TRUE AND u.status IN (1,2))
                OR (:kind='test' AND u.status=1 AND u.admin=TRUE AND e.is_default=TRUE)
                OR (:kind='activated' AND e.is_default=TRUE AND u.status=1)
                OR (:kind='register' AND e.is_default=TRUE AND u.status=2)
                OR (:kind='recovery' AND u.status=1)
                OR (:kind IN ('password','backup_used','backup_generated','paired','unpaired') AND (e.is_default=TRUE OR e.notify=TRUE))
                OR (:kind IN ('admin','removed','approval','settings') AND u.status=1 AND u.admin=TRUE AND (e.is_default=TRUE OR e.notify=TRUE)))))
    """, dict(row)).fetchone()
    # A case-insensitive server collation can match a stale delivery target.
    if not user or (row["kind"] != "email" and user["address"] != row["address"]):
        return None
    if row["kind"] == "account" and user["login"] != row["subject_login"]:
        return None
    return user


def _format_message(row, settings, url, subject, lines):
    kind = row["kind"]
    stamp = datetime.fromisoformat(row["created_on"]).replace(tzinfo=UTC)
    message = envelope(settings, row, url, stamp, subject, row["actor_login"])
    if kind not in ("admin", "removed", "settings"):
        del message["X-Redmine-Sender"]
    body = "\n\n".join(filter(None, (settings.get("emails_header"), "\n".join(lines), settings.get("emails_footer"))))
    message.set_content(body)
    if settings.get("plain_text_mail") != "1":
        message.add_alternative(f"<pre>{escape(body)}</pre>", subtype="html")
    return message


class LocalUserQueue(NotificationQueue):
    def _transaction(self, path):
        return user_mail_snapshot(path)


queue = NotificationQueue(WriteOperation.DELIVER_USERS, _message)
local_queue = LocalUserQueue(WriteOperation.DELIVER_USERS, _message)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "deliver-next"))
    parser.add_argument("database", type=Path)
    parser.add_argument("--smtp-port", type=int)
    parser.add_argument("--local-user-mail", action="store_true", help="Process user notices even with REST disabled")
    args = parser.parse_args()
    if args.local_user_mail and args.command != "deliver-next":
        parser.error("--local-user-mail requires deliver-next")
    if args.command == "init":
        initialize(args.database)
    else:
        if not args.smtp_port or not 1 <= args.smtp_port <= 65535:
            parser.error("Supply the local relay port")
        try:
            worker = local_queue if args.local_user_mail else queue
            print("Sent" if worker.deliver_next(args.database, args.smtp_port) else "Empty")
        except (OSError, ValueError, KeyError, sqlite3.Error, ApiDisabled):
            parser.exit(1, "Check notification state and relay before retrying.\n")
