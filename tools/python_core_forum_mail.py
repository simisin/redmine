# SPDX-License-Identifier: GPL-2.0-or-later
"""Queue forum notifications and recheck both project and watcher access before delivery."""

import argparse
from contextlib import closing
from html import escape
from pathlib import Path
import sqlite3

from python_catalog import ApiDisabled, WriteOperation
from python_core_content_mail import _news_domain, _thread_id, with_files
from python_core_custom_fields import _list_values
from python_core_notifications import NotificationQueue, eligible_project, recipients, render, translator
from python_core_project_mail import mail_settings
from python_core_projects import assignees
from python_project_route import _sqlite_file


def initialize(path):
    _sqlite_file(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS python_forum_notifications(
                id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, author_id INTEGER NOT NULL,
                board_id INTEGER NOT NULL, topic_id INTEGER NOT NULL, record_id INTEGER NOT NULL,
                record_stamp TEXT NOT NULL, user_id INTEGER NOT NULL, address_id INTEGER NOT NULL,
                address TEXT NOT NULL, message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS python_forum_notifications_pending ON python_forum_notifications(id)
            WHERE state='pending'
        """)
        db.commit()


def enqueue(db, project, author, board, topic, mid, stamp):
    event = db.execute("SELECT value FROM settings WHERE name='notified_events'").fetchone()
    if not event or "message_posted" not in _list_values(event[0]):
        return
    domain = _news_domain(db)
    rows = [(project["id"], author, board, topic, mid, stamp, uid, aid, address,
             _thread_id("message", mid, stamp, uid, domain))
            for uid, aid, address in recipients(db, project, author, "boards", forum=(board, topic))]
    db.executemany("""
        INSERT INTO python_forum_notifications
        (project_id,author_id,board_id,topic_id,record_id,record_stamp,user_id,address_id,address,message_id)
        VALUES(?,?,?,?,?,?,?,?,?,?)
    """, rows)


def _message(db, row):
    board, topic, mid = row["board_id"], row["topic_id"], row["record_id"]
    target = eligible_project(db, row, "boards", "message_posted", forum=(board, topic))
    if not target:
        return None
    project, login = target
    record = db.execute("""
        SELECT b.name,m.subject,m.content,t.created_on FROM messages m JOIN boards b ON b.id=m.board_id
        JOIN messages t ON t.id=coalesce(m.parent_id,m.id) AND t.board_id=b.id AND t.parent_id IS NULL
        WHERE m.id=? AND m.created_on=? AND m.author_id=? AND t.id=? AND b.id=? AND b.project_id=?
    """, (mid, row["record_stamp"], row["author_id"], topic, board, project["id"])).fetchone()
    if not record:
        return None
    name, title, content, created = record
    settings, origin = mail_settings(db)
    author = assignees(db, {row["author_id"]})[row["author_id"]]["name"]
    url = f"{origin}/boards/{board}/topics/{topic}"
    if mid != topic:
        url += f"?r={mid}#message-{mid}"
    subject = f"[{project['name']} - {name} - msg{topic}] {title}"
    text = f"{url}\n{author}\n\n{content}"
    html = (f'<h1>{escape(project["name"])} - {escape(name)}: <a href="{escape(url)}">{escape(title)}</a></h1>'
            f'<em>{escape(author)}</em><p>{escape(content)}</p>')
    text, html = with_files(db, "Message", mid, text, html, origin, translator(db, row["user_id"]))
    message = render(row, settings, project, login, url, subject, text, html)
    message["X-Redmine-Topic-Id"] = str(topic)
    domain = row["message_id"].rsplit("@", 1)[1].rstrip(">")
    message["References"] = _thread_id("message", topic, created, row["user_id"], domain)
    return message


queue = NotificationQueue(WriteOperation.DELIVER_FORUM, _message)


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
            parser.exit(1, "Delivery failed. Check the notification state and relay before retrying.")
