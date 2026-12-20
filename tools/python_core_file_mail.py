# SPDX-License-Identifier: GPL-2.0-or-later
"""Deliver file addition notices through an explicitly selected local relay."""

from __future__ import annotations

import argparse
import sqlite3
from email.utils import make_msgid
from pathlib import Path
from urllib.parse import quote

from python_catalog import ApiDisabled, WriteOperation
from python_core_notifications import NotificationQueue, attachment_notice, attachment_snapshot, eligible_project, recipients
from python_core_project_mail import mail_settings


def enqueue(db, project, version, author, uploads):
    snapshot = attachment_snapshot(db, uploads)
    db.executemany("""
        INSERT INTO python_file_notifications
            (project_id,version_id,author_id,attachments,user_id,address_id,address,message_id)
        VALUES(?,?,?,?,?,?,?,?)
    """, [(project["id"], version, author, snapshot, uid, aid, address, make_msgid(domain="redmine.local"))
          for uid, aid, address in recipients(db, project, author, "files")])


def _message(db, row):
    target = eligible_project(db, row, "files", "file_added")
    if not target:
        return None
    project, login = target
    kind, name = "Project", project["name"]
    if row["version_id"]:
        version = db.execute("SELECT name FROM versions WHERE id=? AND project_id=?",
                             (row["version_id"], project["id"])).fetchone()
        if not version:
            return None
        kind, name = "Version", version[0]
    settings, origin = mail_settings(db)
    url = origin + "/projects/" + quote(project["identifier"], safe="") + "/files"
    owner = row["version_id"] or project["id"]
    return attachment_notice(db, row, settings, project, login, kind, owner, name, url)


_queue = NotificationQueue(WriteOperation.DELIVER_FILES, _message)
_claim = _queue.claim
deliver_next = _queue.deliver_next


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
