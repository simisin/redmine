# SPDX-License-Identifier: GPL-2.0-or-later
"""Queue and deliver standalone news, document and document attachment notifications."""

from __future__ import annotations

import argparse
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from email.message import EmailMessage
from email.utils import make_msgid
from html import escape
from pathlib import Path

from python_catalog import MAX_ROWS, ApiDisabled, WriteOperation
from python_core_attachments import encoded_filename
from python_core_notifications import (
    NotificationQueue, attachment_notice, attachment_snapshot, eligible_project, recipients, render, translator,
)
from python_core_project_mail import mail_settings, set_sender
from python_core_projects import assignees
from python_project_route import _sqlite_file


def initialize(path):
    _sqlite_file(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS python_content_notifications(
                id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, author_id INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('news','documents','attachments')),
                record_id INTEGER NOT NULL, record_stamp TEXT NOT NULL, attachments TEXT,
                user_id INTEGER NOT NULL, address_id INTEGER NOT NULL, address TEXT NOT NULL,
                message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS python_content_notifications_pending ON python_content_notifications(id)
            WHERE state='pending'
        """)
        db.commit()


def _news_domain(db):
    settings, _ = mail_settings(db)
    domain = set_sender(EmailMessage(), settings).domain
    if not re.fullmatch(r"[A-Za-z0-9.-]+", domain):
        raise ValueError("Invalid mail domain")
    return domain


def enqueue(db, project, author, kind, rid, uploads=None):
    module = "news" if kind == "news" else "documents"
    stamp = db.execute(f"SELECT created_on FROM {module} WHERE id=?", (rid,)).fetchone()[0]
    snapshot = attachment_snapshot(db, uploads) if kind == "attachments" else None
    if kind == "news":
        domain = _news_domain(db)
        time = datetime.fromisoformat(stamp).strftime("%Y%m%d%H%M%S")
    rows = []
    for uid, aid, address in recipients(db, project, author, module):
        # Redmine threads news by creation time and recipient, including secondary addresses.
        message_id = (f"<redmine.news-{rid}.{time}.{uid}@{domain}>" if kind == "news"
                      else make_msgid(domain="redmine.local"))
        rows.append((project["id"], author, kind, rid, stamp, snapshot, uid, aid, address, message_id))
    db.executemany("""
        INSERT INTO python_content_notifications
            (project_id,author_id,kind,record_id,record_stamp,attachments,user_id,address_id,address,message_id)
        VALUES(?,?,?,?,?,?,?,?,?,?)
    """, rows)


def _size(size):
    if type(size) is not int or size < 0:
        raise ValueError("Invalid news attachment size")
    if size < 1024:
        return f"{size} Byte" if size == 1 else f"{size} Bytes"
    amount = Decimal(size)
    for unit in ("KB", "MB", "GB", "TB", "PB", "EB"):
        amount /= 1024
        if amount < 1024:
            rounded = amount.quantize(Decimal(1).scaleb(amount.adjusted() - 2), rounding=ROUND_HALF_UP)
            return f"{rounded.normalize():f} {unit}"
    raise ValueError("Unsupported news attachment size")


def _news_body(db, record, url, origin, translate):
    author = assignees(db, {record["author_id"]})[record["author_id"]]["name"]
    text = f"{record['title']}\n{url}\n{author}\n\n{record['description']}"
    html = (f'<h1><a href="{escape(url)}">{escape(record["title"])}</a></h1>'
            f'<em>{escape(author)}</em><p>{escape(record["description"])}</p>')
    files = db.execute("""
        SELECT id,filename,filesize FROM attachments WHERE container_type='News' AND container_id=?
        ORDER BY created_on,id LIMIT ?
    """, (record["id"], MAX_ROWS + 1)).fetchall()
    if len(files) > MAX_ROWS:
        raise ValueError("Too many news attachments")
    if files:
        title = translate("label_attachment_plural")
        text += "\n\n---" + title.ljust(37, "-")
        html += f'<fieldset class="attachments"><legend>{escape(title)}</legend>'
        for aid, name, size in files:
            link = f"{origin}/attachments/download/{aid}/{encoded_filename(name)}"
            display = _size(size)
            text += f"\n{name} ({display})"
            html += f'<a href="{escape(link)}">{escape(name)}</a> ({display})<br/>'
        html += "</fieldset>"
    return text, html


def _message(db, row):
    news = row["kind"] == "news"
    module, event = ("news", "news_added") if news else ("documents", "document_added")
    target = eligible_project(db, row, module, event)
    if not target:
        return None
    project, login = target
    rid = row["record_id"]
    record = db.execute(f"SELECT * FROM {module} WHERE id=? AND project_id=? AND created_on=?",
                        (rid, project["id"], row["record_stamp"])).fetchone()
    if not record or news and record["author_id"] != row["author_id"]:
        return None
    settings, origin = mail_settings(db)
    url = f"{origin}/{module}/{rid}"
    if row["kind"] == "attachments":
        return attachment_notice(db, row, settings, project, login, "Document", rid, record["title"], url)
    translate = translator(db, row["user_id"])
    if news:
        title = translate("label_news")
        text, html = _news_body(db, record, url, origin, translate)
    else:
        category = db.execute("SELECT name FROM enumerations WHERE id=? AND type='DocumentCategory'",
                              (record["category_id"],)).fetchone()
        if not category:
            return None
        title = translate("label_document_new")
        description = record["description"] or ""
        text = f"{record['title']} ({category[0]})\n{url}\n\n{description}"
        html = (f'<a href="{escape(url)}">{escape(record["title"])}</a> ({escape(category[0])})'
                f'<br/><br/><p>{escape(description)}</p>')
    subject = f"[{project['name']}] {title}: {record['title']}"
    message = render(row, settings, project, login, url, subject, text, html)
    if news:
        message["References"] = row["message_id"]
    return message


queue = NotificationQueue(WriteOperation.DELIVER_CONTENT, _message)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "deliver-next"))
    parser.add_argument("database", type=Path)
    parser.add_argument("--smtp-port", type=int, help="Port of the local SMTP relay on 127.0.0.1")
    args = parser.parse_args()
    if args.command == "init":
        initialize(args.database)
    else:
        if not args.smtp_port or not 1 <= args.smtp_port <= 65535:
            parser.error("deliver-next requires a valid --smtp-port")
        try:
            print("Sent" if queue.deliver_next(args.database, args.smtp_port) else "Empty")
        except (OSError, ValueError, KeyError, sqlite3.Error, ApiDisabled):
            parser.exit(1, "Delivery failed. Check the notification state and relay before retrying.\n")
