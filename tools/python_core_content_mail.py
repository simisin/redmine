# SPDX-License-Identifier: GPL-2.0-or-later
"""Queue and deliver standalone news, comment, document and attachment notifications."""

from __future__ import annotations

import argparse
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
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
        # Upgrade earlier queues in place without losing existing claims or pending mail.
        columns = {row[1] for row in db.execute("PRAGMA table_info(python_content_notifications)")}
        if "comment_id" not in columns:
            db.execute("ALTER TABLE python_content_notifications ADD COLUMN comment_id INTEGER")
        if "comment_stamp" not in columns:
            db.execute("ALTER TABLE python_content_notifications ADD COLUMN comment_stamp TEXT")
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


def _thread_id(model, rid, stamp, uid, domain):
    created = datetime.fromisoformat(stamp)
    if created.tzinfo is not None:
        created = created.astimezone(UTC)
    return f"<redmine.{model}-{rid}.{created:%Y%m%d%H%M%S}.{uid}@{domain}>"


def enqueue_comment(db, project, author, rid, news_stamp, cid, comment_stamp):
    domain = _news_domain(db)
    rows = []
    for uid, aid, address in recipients(db, project, author, "news", watched_news=rid):
        message_id = _thread_id("comment", cid, comment_stamp, uid, domain)
        rows.append((project["id"], author, rid, news_stamp, uid, aid, address, message_id, cid, comment_stamp))
    db.executemany("""
        INSERT INTO python_content_notifications
            (project_id,author_id,kind,record_id,record_stamp,user_id,address_id,address,message_id,comment_id,comment_stamp)
        VALUES(?,?,'news',?,?,?,?,?,?,?,?)
    """, rows)


def enqueue(db, project, author, kind, rid, uploads=None):
    module = "news" if kind == "news" else "documents"
    stamp = db.execute(f"SELECT created_on FROM {module} WHERE id=?", (rid,)).fetchone()[0]
    snapshot = attachment_snapshot(db, uploads) if kind == "attachments" else None
    domain = _news_domain(db) if kind == "news" else None
    rows = []
    for uid, aid, address in recipients(db, project, author, module):
        message_id = (_thread_id("news", rid, stamp, uid, domain) if kind == "news"
                      else make_msgid(domain="redmine.local"))
        rows.append((project["id"], author, kind, rid, stamp, snapshot, uid, aid, address, message_id))
    db.executemany("""
        INSERT INTO python_content_notifications
            (project_id,author_id,kind,record_id,record_stamp,attachments,user_id,address_id,address,message_id)
        VALUES(?,?,?,?,?,?,?,?,?,?)
    """, rows)


def _size(size):
    if type(size) is not int or size < 0:
        raise ValueError("Invalid notification attachment size")
    if size < 1024:
        return f"{size} Byte" if size == 1 else f"{size} Bytes"
    amount = Decimal(size)
    for unit in ("KB", "MB", "GB", "TB", "PB", "EB"):
        amount /= 1024
        if amount < 1024:
            rounded = amount.quantize(Decimal(1).scaleb(amount.adjusted() - 2), rounding=ROUND_HALF_UP)
            return f"{rounded.normalize():f} {unit}"
    raise ValueError("Unsupported notification attachment size")


def _news_body(db, record, url, origin, translate):
    author = assignees(db, {record["author_id"]})[record["author_id"]]["name"]
    text = f"{record['title']}\n{url}\n{author}\n\n{record['description']}"
    html = (f'<h1><a href="{escape(url)}">{escape(record["title"])}</a></h1>'
            f'<em>{escape(author)}</em><p>{escape(record["description"])}</p>')
    return with_files(db, "News", record["id"], text, html, origin, translate)


def with_files(db, model, rid, text, html, origin, translate):
    files = db.execute("""
        SELECT id,filename,filesize FROM attachments WHERE container_type=? AND container_id=?
        ORDER BY created_on,id LIMIT ?
    """, (model, rid, MAX_ROWS + 1)).fetchall()
    if len(files) > MAX_ROWS:
        raise ValueError("Too many notification attachments")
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


def _comment_message(db, row, settings, project, login, record, url, translate):
    comment = db.execute("""
        SELECT content FROM comments WHERE id=? AND commented_type='News' AND commented_id=?
            AND author_id=? AND created_on=?
    """, (row["comment_id"], record["id"], row["author_id"], row["comment_stamp"])).fetchone()
    if not comment:
        return None
    author = assignees(db, {row["author_id"]})[row["author_id"]]["name"]
    wrote = translate("text_user_wrote").replace("%{value}", author)
    subject = f"Re: [{project['name']}] {translate('label_news')}: {record['title']}"
    text = f"{record['title']}\n{url}\n\n{wrote}\n\n{comment['content']}"
    html = (f'<h1><a href="{escape(url)}">{escape(record["title"])}</a></h1>'
            f'<p>{escape(wrote)}</p><p>{escape(comment["content"])}</p>')
    message = render(row, settings, project, login, url, subject, text, html)
    domain = row["message_id"].rsplit("@", 1)[1].rstrip(">")
    message["References"] = _thread_id("news", record["id"], record["created_on"], row["user_id"], domain)
    return message


def _message(db, row):
    news = row["kind"] == "news"
    reply = news and "comment_id" in row.keys() and row["comment_id"] is not None
    module, event = ("news", "news_added") if news else ("documents", "document_added")
    if reply:
        event = "news_comment_added"
    target = eligible_project(db, row, module, event)
    if not target:
        return None
    project, login = target
    rid = row["record_id"]
    record = db.execute(f"SELECT * FROM {module} WHERE id=? AND project_id=? AND created_on=?",
                        (rid, project["id"], row["record_stamp"])).fetchone()
    if not record or news and not reply and record["author_id"] != row["author_id"]:
        return None
    settings, origin = mail_settings(db)
    url = f"{origin}/{module}/{rid}"
    if row["kind"] == "attachments":
        return attachment_notice(db, row, settings, project, login, "Document", rid, record["title"], url)
    translate = translator(db, row["user_id"])
    if reply:
        return _comment_message(db, row, settings, project, login, record, url, translate)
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
