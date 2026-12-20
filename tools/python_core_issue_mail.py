# SPDX-License-Identifier: GPL-2.0-or-later
"""Queue new issue mail and recheck recipient rights before local SMTP delivery."""

import argparse
from contextlib import closing
from email.utils import make_msgid
from html import escape
from pathlib import Path
import re
import sqlite3

from python_catalog import ApiDisabled, MAX_ROWS, WriteOperation
from python_core_auth import Caller
from python_core_custom_fields import _list_values
from python_core_issue_includes import _rows
from python_core_issues import _marks, issue_item, project_access
from python_core_notifications import NotificationQueue, _suppress_self, render, translator
from python_core_project_mail import mail_settings
from python_core_users import principal_visible
from python_core_watchers import watcher_visible
from python_project_route import _sqlite_file


def initialize(path):
    _sqlite_file(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS python_issue_notifications(
                id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL, issue_stamp TEXT NOT NULL,
                author_id INTEGER NOT NULL, user_id INTEGER NOT NULL, address_id INTEGER NOT NULL,
                address TEXT NOT NULL, message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS python_issue_pending ON python_issue_notifications(id)
            WHERE state='pending'
        """)
        db.commit()


def mail_enabled(db):
    events = db.execute("SELECT value FROM settings WHERE name='notified_events'").fetchone()
    return not events or "issue_added" in _list_values(events[0])


def _mentions(db, description, author):
    if not description or "@" not in description:
        return set()
    setting = db.execute("SELECT value FROM settings WHERE name='text_formatting'").fetchone()
    formatting = setting[0] if setting else "common_mark"
    text = re.sub(r"\r\n(?:>\s)+.*?\r\n", "", description, flags=re.S)
    if formatting == "textile":
        text = re.sub(r"<pre>.*?</pre>", "", text, flags=re.S)
    if formatting == "common_mark":
        text = re.sub(r"(?:~~~|\x60{3}).*?(?:~~~|\x60{3})", "", text, flags=re.S)
    names = set(re.findall(r"(?<!\w)@([A-Za-z0-9_@.-]+?)(?=[^\w\s/]?(?:\s|$))", text))
    if len(names) > 100:
        raise ValueError("Too many mentions")
    users = _rows(db, f"SELECT id FROM users WHERE type='User' AND status=1 AND login IN ({_marks(names)})",
                  tuple(names))
    return {uid for uid, in users if principal_visible(db, uid, author)}


def _recipients(db, issue, author, recipient=None):
    uid = issue["author_id"]
    mentioned = _mentions(db, issue["description"], author)
    suppress = _suppress_self(db, uid)
    priorities = _rows(db, """
        SELECT id,position,is_default FROM enumerations WHERE type='IssuePriority' AND active=1 ORDER BY position,id
    """, ())
    baseline = next((p for p in priorities if p["is_default"]), None)
    if not baseline and priorities:
        baseline = priorities[(len(priorities) - 1) // 2]
    high = baseline and any(p["id"] == issue["priority_id"] and p["position"] > baseline["position"]
                            for p in priorities)
    mentions = {f"mention{i}": value for i, value in enumerate(mentioned)}
    placeholders = ",".join(":" + key for key in mentions) or "NULL"
    rows = db.execute(f"""
        SELECT u.id,u.admin,u.mail_notification AS mode,e.address,min(e.id) AS address_id,
          m.id AS member,m.mail_notification AS selected,p.others,
          (u.id=:assigned OR EXISTS (SELECT 1 FROM groups_users g
              WHERE g.user_id=u.id AND g.group_id=:assigned)) AS assignee,
          EXISTS (SELECT 1 FROM watchers w JOIN users s ON s.id=w.user_id AND s.status=1
                  WHERE w.watchable_type='Issue' AND w.watchable_id=:iid AND
                  (s.id=u.id OR s.id IN (SELECT group_id FROM groups_users WHERE user_id=u.id))) AS watching
        FROM users u JOIN email_addresses e ON e.user_id=u.id AND (e.is_default=1 OR e.notify=1)
        LEFT JOIN members m ON m.user_id=u.id AND m.project_id=:pid
        LEFT JOIN user_preferences p ON p.user_id=u.id
        WHERE u.status=1 AND u.type='User' AND (:recipient IS NULL OR u.id=:recipient)
        AND (m.id IS NOT NULL OR u.id=:author OR u.id IN ({placeholders}) OR assignee OR watching)
        AND (:suppress=0 OR NOT EXISTS (
            SELECT 1 FROM email_addresses a WHERE a.user_id=:author AND a.address=e.address))
        GROUP BY u.id,e.address ORDER BY u.id,min(e.id)
        LIMIT :limit
    """, dict(assigned=issue["assigned_to_id"], iid=issue["id"], pid=issue["project_id"],
              recipient=recipient, suppress=suppress, author=uid, limit=MAX_ROWS + 1, **mentions)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many potential issue recipients")
    for row in rows:
        mode = row["mode"]
        owner = row["id"] == uid
        assigned = row["assignee"]
        priority = high and re.search(r"^:notify_about_high_priority_issues: (?:true|'1')$", row["others"] or "", re.M)
        eligible = (
            (row["member"] and (mode == "all" or row["selected"] or priority))
            or (mode != "none" and (row["watching"] or row["id"] in mentioned))
            or ((owner or assigned) and mode in ("all", "selected", "only_my_events"))
            or (owner and mode == "only_owner") or (assigned and mode == "only_assigned")
        )
        if eligible and watcher_visible(db, issue["id"], Caller(row, None)):
            yield row


def enqueue(db, iid, caller):
    issue = db.execute("SELECT * FROM issues WHERE id=?", (iid,)).fetchone()
    db.executemany("""
        INSERT INTO python_issue_notifications(issue_id,issue_stamp,author_id,user_id,address_id,address,message_id)
        VALUES(?,?,?,?,?,?,?)
    """, [(iid, issue["updated_on"], issue["author_id"], user["id"], user["address_id"], user["address"],
           make_msgid(domain="redmine.local")) for user in _recipients(db, issue, caller)])


def _message(db, row):
    issue = db.execute("SELECT * FROM issues WHERE id=? AND updated_on=? AND author_id=?",
                       (row["issue_id"], row["issue_stamp"], row["author_id"])).fetchone()
    author = db.execute("SELECT id,login,admin FROM users WHERE id=? AND status=1 AND type='User'",
                        (row["author_id"],)).fetchone()
    if not issue or not author or not mail_enabled(db):
        return None
    users = _recipients(db, issue, Caller(author, None), row["user_id"])
    user = next((u for u in users if u["address_id"] == row["address_id"] and u["address"] == row["address"]), None)
    if not user:
        return None
    project = db.execute("SELECT identifier,name FROM projects WHERE id=?", (issue["project_id"],)).fetchone()
    settings, origin = mail_settings(db)
    access = project_access(db, caller=Caller(user, None), project_id=issue["project_id"])
    item = issue_item(db, issue["id"], access)
    translate = translator(db, user["id"])
    url = origin + "/issues/" + str(issue["id"])
    number = "#" + str(issue["id"])
    title = item["tracker"]["name"] + " " + number
    subject = f"[{project['name']} - {title}]"
    status = db.execute("SELECT value FROM settings WHERE name='show_status_changes_in_mail_subject'").fetchone()
    if not status or status[0] == "1":
        subject += " (" + item["status"]["name"] + ")"
    subject += " " + item["subject"]
    intro = translate("text_issue_added").replace("%{id}", number).replace("%{author}", item["author"]["name"])
    attrs = []
    for key in ("author", "status", "priority", "assigned_to", "category", "fixed_version", "start_date", "due_date"):
        value = item.get(key)
        if value:
            attrs.append(translate("field_" + key) + ": " + (value["name"] if isinstance(value, dict) else value))
    for field in item.get("custom_fields", []):
        value = field.get("value")
        if value:
            attrs.append(field["name"] + ": " + (", ".join(map(str, value)) if isinstance(value, list) else str(value)))
    heading = title + ": " + item["subject"]
    text = intro + "\n\n" + "-" * 40 + "\n" + heading + "\n" + url + "\n\n"
    text += "\n".join("* " + a for a in attrs) + "\n" + "-" * 40 + "\n" + (item["description"] or "")
    files = _rows(db, "SELECT filename FROM attachments WHERE container_type='Issue' AND container_id=? ORDER BY id",
                  (issue["id"],))
    if files:
        text += "\n\n" + translate("label_attachment_plural") + "\n" + "\n".join(f[0] for f in files)
    html = f'<a href="{escape(url)}">{escape(heading)}</a><pre>{escape(text)}</pre>'
    message = render(row, settings, project, author["login"], url, subject, text, html)
    message["X-Redmine-Issue-Id"] = str(issue["id"])
    message["X-Redmine-Issue-Tracker"] = item["tracker"]["name"]
    message["X-Redmine-Issue-Author"] = author["login"]
    message["X-Redmine-Issue-Priority"] = item["priority"]["name"]
    return message


queue = NotificationQueue(WriteOperation.DELIVER_ISSUES, _message)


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
