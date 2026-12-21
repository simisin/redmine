# SPDX-License-Identifier: GPL-2.0-or-later
"""Queue and deliver Wiki creation and revision notifications."""

import argparse
from contextlib import closing
from email.utils import make_msgid
from html import escape
from pathlib import Path
import sqlite3
from urllib.parse import quote

from python_catalog import ApiDisabled, WriteOperation
from python_core_attachments import author_resolver
from python_core_auth import Caller
from python_core_issue_mail import _mentions
from python_core_notifications import NotificationQueue, eligible_project, recipients, render, translator
from python_core_project_mail import mail_settings
from python_core_wiki import SEGMENT_SAFE
from python_project_route import _sqlite_file


def initialize(path):
    _sqlite_file(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS python_wiki_notifications(
                id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, wiki_id INTEGER NOT NULL,
                page_id INTEGER NOT NULL, title TEXT NOT NULL, author_id INTEGER NOT NULL,
                version INTEGER NOT NULL, stamp TEXT NOT NULL, event TEXT NOT NULL, mentioned INTEGER NOT NULL,
                user_id INTEGER NOT NULL, address_id INTEGER NOT NULL, address TEXT NOT NULL,
                message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS python_wiki_pending ON python_wiki_notifications(id) WHERE state='pending'
        """)
        db.commit()


def enqueue(db, project, caller, wiki_id, page, event, previous):
    content = db.execute("SELECT text,version,updated_on FROM wiki_contents WHERE page_id=?", (page["id"],)).fetchone()
    mentions = _mentions(db, content["text"], caller) - _mentions(db, previous, caller)
    watch = (wiki_id, page["id"] if event == "wiki_content_updated" else None, mentions)
    author = caller.user["id"]
    db.executemany("""
        INSERT INTO python_wiki_notifications(project_id,wiki_id,page_id,title,author_id,version,stamp,event,
                                              mentioned,user_id,address_id,address,message_id)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, [(project["id"], wiki_id, page["id"], page["title"], author, content["version"], content["updated_on"],
           event, uid in mentions, uid, aid, address, make_msgid(domain="redmine.local"))
          for uid, aid, address in recipients(db, project, author, "wiki", wiki=watch)])


def _message(db, row):
    content = db.execute("""
        SELECT c.text,c.comments,u.id,u.admin FROM wiki_contents c JOIN wiki_pages p ON p.id=c.page_id
        JOIN wikis w ON w.id=p.wiki_id JOIN users u ON u.id=c.author_id
        WHERE w.project_id=:project_id AND w.id=:wiki_id AND p.id=:page_id AND p.title=:title
          AND c.author_id=:author_id AND c.version=:version AND c.updated_on=:stamp
    """, dict(row)).fetchone()
    if not content:
        return None
    uid = row["user_id"]
    mentions = _mentions(db, content["text"], Caller(content, None)) if row["mentioned"] else set()
    updated = row["event"] == "wiki_content_updated"
    watch = (row["wiki_id"], row["page_id"] if updated else None, mentions)
    target = eligible_project(db, row, "wiki", row["event"], wiki=watch)
    if not target:
        return None
    project, login = target
    settings, origin = mail_settings(db)
    translate = translator(db, uid)
    title = row["title"].replace("_", " ")
    url = origin + "/projects/" + quote(project["identifier"], safe="") + "/wiki/" + quote(row["title"], safe=SEGMENT_SAFE)
    author = author_resolver(db, b"", None)({row["author_id"]})[row["author_id"]]["name"]
    subject = translate("mail_subject_" + row["event"]).replace("%{id}", title)
    intro = translate("mail_body_" + row["event"]).replace("%{author}", author).replace("%{id}", title)
    text = intro + "\n" + (content["comments"] or "") + "\n\n"
    html = f'<p>{escape(text)}</p><a href="{escape(url)}">{escape(title)}</a>'
    if updated:
        diff = f'{url}/{row["version"]}/diff'
        label = translate("label_view_diff")
        text += f"{title}:\n{url}\n{label}:\n{diff}"
        html += f'<br/><a href="{escape(diff)}">{escape(label)}</a>'
    else:
        text += url
    message = render(row, settings, project, login, url, f"[{project['name']}] {subject}", text, html)
    message["X-Redmine-Wiki-Page-Id"] = str(row["page_id"])
    return message


queue = NotificationQueue(WriteOperation.DELIVER_WIKI, _message)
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
