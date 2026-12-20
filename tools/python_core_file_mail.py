# SPDX-License-Identifier: GPL-2.0-or-later
"""Deliver file addition notices through an explicitly selected local relay."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from datetime import UTC, datetime
from email.utils import make_msgid
from html import escape
from pathlib import Path
from urllib.parse import quote

from python_catalog import MAX_ROWS, ApiDisabled, WriteOperation, account_snapshot
from python_core_auth import Caller
from python_core_custom_fields import _list_values
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_project_mail import deliver_queued, envelope, mail_settings
from python_core_projects import ProjectUnavailable
from python_core_resources import resource_permissions


def _suppress_self(db, author):
    rows = db.execute("SELECT others FROM user_preferences WHERE user_id=? LIMIT 2", (author,)).fetchall()
    if not rows:
        default = db.execute("SELECT value FROM settings WHERE name='default_users_no_self_notified'").fetchone()
        return not default or default[0] != "0"
    if len(rows) != 1:
        raise ValueError("Ambiguous author preferences")
    # UserPreference serializes a top-level Ruby symbol in the others column.
    raw = rows[0][0]
    if raw is None:
        return False
    if not isinstance(raw, str):
        raise ValueError("Invalid author preferences")
    flags = re.findall(r"^:no_self_notified: *(.*)$", raw, re.M)
    if len(flags) > 1 or not flags and "no_self_notified" in raw:
        raise ValueError("Unsupported author preference")
    if not flags or flags[0] in ("false", "'0'", '"0"', "0"):
        return False
    if flags[0] in ("true", "'1'", '"1"', "1"):
        return True
    raise ValueError("Unsupported author preference")


def _recipients(db, project, author, uid=None):
    """Use the same membership, address and permission filters at enqueue and delivery."""
    suppress = _suppress_self(db, author)
    rows = db.execute("""
        SELECT u.id,u.admin,MIN(e.id) AS address_id,e.address FROM users u
        JOIN members m ON m.user_id=u.id AND m.project_id=?
        JOIN email_addresses e ON e.user_id=u.id AND (e.is_default=1 OR e.notify=1)
        WHERE u.type='User' AND u.status=1 AND (m.mail_notification=1 OR u.mail_notification='all')
          AND (? IS NULL OR u.id=?)
          AND (?=0 OR NOT EXISTS (SELECT 1 FROM email_addresses a WHERE a.user_id=? AND a.address=e.address))
        GROUP BY u.id,e.address ORDER BY u.id,MIN(e.id) LIMIT ?
    """, (project["id"], uid, uid, suppress, author, MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many file notification recipients")
    for user in rows:
        try:
            resource_permissions(db, project, "files", Caller(user, None))
        except ProjectUnavailable:
            continue
        yield user["id"], user["address_id"], user["address"]


def enqueue(db, project, version, author, uploads):
    records = [tuple(db.execute("SELECT id,filename,digest FROM attachments WHERE id=?", (aid,)).fetchone())
               for aid in uploads]
    snapshot = json.dumps(records, ensure_ascii=False)
    db.executemany("""
        INSERT INTO python_file_notifications
            (project_id,version_id,author_id,attachments,user_id,address_id,address,message_id)
        VALUES(?,?,?,?,?,?,?,?)
    """, [(project["id"], version, author, snapshot, uid, aid, address, make_msgid(domain="redmine.local"))
          for uid, aid, address in _recipients(db, project, author)])


def _message(db, row):
    event = db.execute("SELECT value FROM settings WHERE name='notified_events'").fetchone()
    if not event or "file_added" not in _list_values(event[0]):
        return None
    project = db.execute("SELECT id,name,identifier,status,is_public FROM projects WHERE id=? AND status IN (1,5)",
                         (row["project_id"],)).fetchone()
    author = db.execute("SELECT login FROM users WHERE id=? AND type='User' AND status=1", (row["author_id"],)).fetchone()
    if not project or not author:
        return None
    uid = row["user_id"]
    if (uid, row["address_id"], row["address"]) not in _recipients(db, project, row["author_id"], uid):
        return None
    kind, name = "Project", project["name"]
    if row["version_id"]:
        version = db.execute("SELECT name FROM versions WHERE id=? AND project_id=?",
                             (row["version_id"], project["id"])).fetchone()
        if not version:
            return None
        kind, name = "Version", version[0]
    names = []
    for aid, filename, digest in json.loads(row["attachments"]):
        if not db.execute("""
            SELECT 1 FROM attachments WHERE id=? AND filename=? AND digest=? AND author_id=?
                AND container_type=? AND container_id=?
        """, (aid, filename, digest, row["author_id"], kind, row["version_id"] or project["id"])).fetchone():
            return None
        names.append(filename)
    if not names:
        return None
    settings, origin = mail_settings(db)
    url = origin + "/projects/" + quote(project["identifier"], safe="") + "/files"
    locale = anonymous_locale(caller_language(db, uid, language_settings(db)), b"")

    def translate(key, form=None):
        try:
            return label(locale, key, form=form)
        except ValueError:
            return label("en", key, form=form)

    count = len(names) - 1
    summary = translate("label_attachment_summary", "zero" if not count else "one" if count == 1 else "other")
    summary = summary.replace("%{count}", str(count)).replace("%{filename}", names[0])
    subject = f"[{project['name']}] {translate('label_attachment_new')}: {summary}"
    stamp = datetime.fromisoformat(row["created_on"]).replace(tzinfo=UTC)
    message = envelope(settings, row, url, stamp, subject, author[0])
    message["X-Redmine-Project"] = project["identifier"]
    intro = settings.get("emails_header") or ""
    # The Redmine default is used when the setting has never been saved.
    footer = settings.get("emails_footer", (
        "You have received this notification because you have either subscribed to it, or are involved in it.\n"
        "To change your notification preferences, please click here: http://hostname/my/account"
    )) or ""
    title = f"{translate('label_' + kind.lower())}: {name}"
    lines = title + "".join(f"\n- {filename}" for filename in names)
    message.set_content("\n\n".join(filter(None, (intro, lines, url, "-- \n" + footer if footer else ""))))
    if settings.get("plain_text_mail") != "1":
        items = "".join(f"<li>{escape(filename)}</li>" for filename in names)
        message.add_alternative(f'{escape(intro)}<a href="{escape(url)}">{escape(title)}</a>'
                                f"<ul>{items}</ul><hr/>{escape(footer)}", subtype="html")
    return message


def _transaction(path):
    return account_snapshot(path, record_token_use=False, operation=WriteOperation.DELIVER_FILES)


def _claim(path):
    with _transaction(path) as db:
        row = db.execute("SELECT * FROM python_file_notifications WHERE state='pending' ORDER BY id LIMIT 1").fetchone()
        if not row:
            return None
        message = _message(db, row)
        db.execute("UPDATE python_file_notifications SET state=? WHERE id=?",
                   ("sending" if message else "skipped", row["id"]))
        return row["id"], message


def _finish(path, nid, state):
    with _transaction(path) as db:
        result = db.execute("""
            UPDATE python_file_notifications SET state=?,sent_on=CASE WHEN ?='sent' THEN datetime('now') END
            WHERE id=? AND state='sending'
        """, (state, state, nid))
        if result.rowcount != 1:
            raise ValueError("File notification claim changed")


def deliver_next(path, port):
    return deliver_queued(path, port, _claim, _finish)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--smtp-port", type=int, required=True, help="Port of the local SMTP relay on 127.0.0.1")
    args = parser.parse_args()
    if not 1 <= args.smtp_port <= 65535:
        parser.error("Invalid SMTP port")
    try:
        print("Sent" if deliver_next(args.database, args.smtp_port) else "Empty")
    except (OSError, ValueError, KeyError, sqlite3.Error, ApiDisabled):
        parser.exit(1, "Delivery failed. Check the notification state and relay before retrying.\n")
