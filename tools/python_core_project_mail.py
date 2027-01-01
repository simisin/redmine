# SPDX-License-Identifier: GPL-2.0-or-later
"""Deliver queued project removal notices through an explicitly selected local relay."""

import json
import re
import smtplib
from datetime import UTC, datetime
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import make_msgid
from functools import partial
from html import escape
from zoneinfo import ZoneInfo

from python_catalog import MAX_ROWS, WriteOperation, project_worker_snapshot
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_time_policy import ZONES


def enqueue(db, job):
    addresses = db.execute("""
        SELECT MIN(id),address FROM email_addresses WHERE user_id=? AND (is_default=TRUE OR notify=TRUE)
        GROUP BY address ORDER BY MIN(id) LIMIT ?
    """, (job["user_id"], MAX_ROWS + 1)).fetchall()
    if len(addresses) > MAX_ROWS:
        raise ValueError("Too many notification addresses")
    for aid, address in addresses:
        inserted = db.execute("""
            INSERT INTO python_project_notifications(job_id,address_id,address,message_id) VALUES(?,?,?,?)
        """, (job["id"], aid, address, make_msgid(domain="redmine.local")))
        if inserted.rowcount != 1:
            raise ValueError("Incomplete project notification queue")


def mail_settings(db):
    settings = dict(db.execute("""
        SELECT name,value FROM settings WHERE name IN ('app_title','host_name','protocol','mail_from',
            'plain_text_mail','emails_header','emails_footer','default_users_time_zone')
    """))
    host = settings.get("host_name", "localhost:3000")
    scheme = settings.get("protocol", "http")
    if not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]+)?", host) or scheme not in ("http", "https"):
        raise ValueError("Unsupported Redmine URL")
    return settings, f"{scheme}://{host}"


def set_sender(message, settings):
    message["From"] = settings.get("mail_from", "redmine@example.net")
    if len(message["From"].addresses) != 1 or message["From"].defects:
        raise ValueError("Invalid notification sender")
    return message["From"].addresses[0]


def sender_domain(settings):
    domain = set_sender(EmailMessage(), settings).domain
    if not re.fullmatch(r"[A-Za-z0-9.-]+", domain):
        raise ValueError("Invalid mail domain")
    return domain


def thread_id(model, rid, stamp, uid, domain):
    """Use the persisted record time and recipient as in Mailer.token_for."""
    created = datetime.fromisoformat(stamp)
    if created.tzinfo is not None:
        created = created.astimezone(UTC)
    return f"<redmine.{model}-{rid}.{created:%Y%m%d%H%M%S}.{uid}@{domain}>"


def envelope(settings, row, url, stamp, subject, login):
    message = EmailMessage()
    set_sender(message, settings)
    message["To"] = Address(addr_spec=row["address"])
    message["Subject"] = " ".join(subject.splitlines())
    message["Message-ID"] = row["message_id"]
    message["Date"] = stamp
    message["Auto-Submitted"] = "auto-generated"
    message["X-Redmine-Sender"] = login
    message["X-Redmine-Url"] = url
    return message


def _message(db, row):
    settings, origin = mail_settings(db)
    url = origin + "/admin/projects"
    locale = anonymous_locale(caller_language(db, row["user_id"], language_settings(db)), b"")

    def translate(key):
        try:
            return label(locale, key)
        except ValueError:
            return label("en", key)

    notice = translate(row["outcome"]).replace("%{value}", json.loads(row["tree_json"])[0][4])
    stamp = datetime.fromisoformat(row["completed_on"]).replace(tzinfo=UTC)
    zone = row["time_zone"] or settings.get("default_users_time_zone") or "UTC"
    when = stamp.astimezone(ZoneInfo(ZONES.get(zone, zone))).isoformat(sep=" ")
    details = [(translate("field_user"), row["login"]), (translate("field_remote_ip"), row["remote_ip"] or ""),
               (translate("label_date"), when)]
    intro = settings.get("emails_header") or ""
    footer = settings.get("emails_footer") or ""
    title = settings.get("app_title", "Redmine")
    subject = f"[{title}] {translate('mail_subject_security_notification')}"
    message = envelope(settings, row, url, stamp, subject, row["login"])
    lines = "\n".join(f"{field}: {value}" for field, value in details)
    message.set_content("\n\n".join(filter(None, (intro, notice, url, lines, "-- \n" + footer if footer else ""))))
    if settings.get("plain_text_mail") != "1":
        fields = "<br/>".join(f"{escape(k)}: <strong>{escape(v)}</strong>" for k, v in details)
        link = f'<a href="{escape(url)}">{escape(translate("label_project_plural"))}</a>'
        message.add_alternative(f"{escape(intro)}<p>{escape(notice)}<br/>{link}</p>"
                                f"<p>{fields}</p>{escape(footer)}", subtype="html")
    return message


def _claim(path, *, local=False):
    with project_worker_snapshot(path, WriteOperation.DELIVER_PROJECT, local=local) as db:
        row = db.execute("""
            SELECT n.id,n.message_id,n.address,j.user_id,j.tree_json,j.outcome,j.remote_ip,j.completed_on,
                   u.login,p.time_zone,e.id AS eligible
            FROM python_project_notifications n JOIN python_project_deletions j ON j.id=n.job_id
            LEFT JOIN users u ON u.id=j.user_id AND u.type='User' AND u.status=1
            LEFT JOIN user_preferences p ON p.user_id=u.id
            LEFT JOIN email_addresses e ON e.id=n.address_id AND e.user_id=u.id AND e.address=n.address
                AND (e.is_default=TRUE OR e.notify=TRUE)
            WHERE n.state='pending' AND j.completed_on IS NOT NULL ORDER BY n.id LIMIT 1
        """).fetchone()
        if not row:
            return None
        message = _message(db, row) if row["eligible"] else None
        db.execute("UPDATE python_project_notifications SET state=? WHERE id=?",
                   ("sending" if message else "skipped", row["id"]))
        return row["id"], message


def _finish(path, nid, state, *, local=False):
    with project_worker_snapshot(path, WriteOperation.DELIVER_PROJECT, local=local) as db:
        result = db.execute("""
            UPDATE python_project_notifications SET state=?,sent_on=CASE WHEN ?='sent' THEN CURRENT_TIMESTAMP END
            WHERE id=? AND state='sending'
        """, (state, state, nid))
        if result.rowcount != 1:
            raise ValueError("Notification claim changed")


def deliver_next(path, port, *, local=False):
    return deliver_queued(path, port, partial(_claim, local=local), partial(_finish, local=local))


def deliver_queued(path, port, claim_next, finish):
    """Release the database lock before SMTP. Never retry a possibly accepted message automatically."""
    while True:
        claim = claim_next(path)
        if not claim:
            return False
        nid, message = claim
        if message:
            break
    try:
        relay = smtplib.SMTP("127.0.0.1", port, local_hostname="localhost", timeout=10)
    except OSError:
        finish(path, nid, "pending")
        raise
    try:
        relay.send_message(message)
    except (smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError):
        finish(path, nid, "pending")
        raise
    finally:
        relay.close()
    finish(path, nid, "sent")
    return True
