# SPDX-License-Identifier: GPL-2.0-or-later
"""Queue user import notices without storing credentials in email or delivery jobs."""

import argparse
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from email.utils import make_msgid
from html import escape
from pathlib import Path

from python_catalog import ApiDisabled, MAX_ROWS, WriteOperation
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
        db.execute("""
            CREATE INDEX IF NOT EXISTS python_user_pending ON python_user_notifications(id)
            WHERE state='pending'
        """)
        db.commit()


def enqueue(db, actor, uid, login, notify, elevated):
    if not notify and not elevated:
        return
    recipients = db.execute("""
        SELECT 'account',user_id,id,address FROM email_addresses WHERE ? AND user_id=? AND is_default=1
        UNION ALL
        SELECT 'admin',u.id,e.id,e.address FROM users u JOIN email_addresses e ON e.user_id=u.id
        WHERE ? AND u.type='User' AND u.status=1 AND u.admin=1 AND (e.is_default=1 OR e.notify=1)
        LIMIT ?
    """, (notify, uid, elevated, MAX_ROWS + 1)).fetchall()
    if len(recipients) > MAX_ROWS:
        raise ValueError("Too many user notification recipients")
    db.executemany("""
        INSERT INTO python_user_notifications(kind,actor_login,subject_login,user_id,address_id,address,message_id)
        VALUES(?,?,?,?,?,?,?)
    """, [(kind, actor, login, user, aid, address, make_msgid(domain="redmine.local"))
          for kind, user, aid, address in recipients])


def _message(db, row):
    account = row["kind"] == "account"
    user = db.execute("""
        SELECT u.auth_source_id,s.name FROM users u
        JOIN email_addresses e ON e.id=? AND e.user_id=u.id AND e.address=?
        LEFT JOIN auth_sources s ON s.id=u.auth_source_id
        WHERE u.id=? AND u.type='User' AND (
            (?='account' AND u.login=? AND e.is_default=1 AND u.status IN (1,2))
            OR (?='admin' AND u.status=1 AND u.admin=1 AND (e.is_default=1 OR e.notify=1)))
    """, (row["address_id"], row["address"], row["user_id"], row["kind"], row["subject_login"],
          row["kind"])).fetchone()
    if not user:
        return None
    settings, origin = mail_settings(db)
    translate = translator(db, row["user_id"])
    title = settings.get("app_title", "Redmine")
    login = row["subject_login"]
    if account:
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
    else:
        url = origin + "/users"
        subject = f"[{title}] {translate('mail_subject_security_notification')}"
        notice = translate("mail_body_security_notification_add").replace("%{field}", translate("field_admin"))
        lines = [notice.replace("%{value}", login), f"{translate('field_user')}: {row['actor_login']}", url]
    stamp = datetime.fromisoformat(row["created_on"]).replace(tzinfo=UTC)
    message = envelope(settings, row, url, stamp, subject, row["actor_login"])
    if account:
        del message["X-Redmine-Sender"]
    body = "\n\n".join(filter(None, (settings.get("emails_header"), "\n".join(lines), settings.get("emails_footer"))))
    message.set_content(body)
    if settings.get("plain_text_mail") != "1":
        message.add_alternative(f"<pre>{escape(body)}</pre>", subtype="html")
    return message


queue = NotificationQueue(WriteOperation.DELIVER_USERS, _message)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "deliver-next"))
    parser.add_argument("database", type=Path)
    parser.add_argument("--smtp-port", type=int)
    args = parser.parse_args()
    if args.command == "init":
        initialize(args.database)
    else:
        if not args.smtp_port or not 1 <= args.smtp_port <= 65535:
            parser.error("Supply the local relay port")
        try:
            print("Sent" if queue.deliver_next(args.database, args.smtp_port) else "Empty")
        except (OSError, ValueError, KeyError, sqlite3.Error, ApiDisabled):
            parser.exit(1, "Check notification state and relay before retrying.\n")
