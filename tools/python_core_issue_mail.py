# SPDX-License-Identifier: GPL-2.0-or-later
"""Queue issue mail and recheck recipient rights before local SMTP delivery."""

import argparse
from contextlib import closing
from contextvars import ContextVar
from email.utils import make_msgid
from html import escape
from pathlib import Path
import re
import sqlite3

from python_catalog import ApiDisabled, MAX_ROWS, WriteOperation
from python_core_auth import Caller
from python_core_custom_fields import _list_values
from python_core_issue_file_display import IssueFile, display_fields
from python_core_issue_includes import _rows, visible_journal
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
        db.execute("""
            CREATE TABLE IF NOT EXISTS python_issue_updates(
                id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL, issue_stamp TEXT NOT NULL,
                author_id INTEGER NOT NULL, journal_id INTEGER NOT NULL, journal_stamp TEXT NOT NULL,
                actor_id INTEGER NOT NULL, user_id INTEGER NOT NULL, address_id INTEGER NOT NULL,
                address TEXT NOT NULL, message_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_on TEXT)
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS python_issue_update_pending ON python_issue_updates(id)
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


def _recipients(db, issue, actor, recipient=None, *, event=None):
    uid = issue["author_id"]
    mentioned = event["mentioned"] if event else _mentions(db, issue["description"], actor)
    suppress = _suppress_self(db, actor.user["id"])
    priorities = _rows(db, """
        SELECT id,position,is_default FROM enumerations WHERE type='IssuePriority' AND active=TRUE ORDER BY position,id
    """, ())
    baseline = next((p for p in priorities if p["is_default"]), None)
    if not baseline and priorities:
        baseline = priorities[(len(priorities) - 1) // 2]
    high = baseline and any(p["id"] == issue["priority_id"] and p["position"] > baseline["position"]
                            for p in priorities)
    mentions = {f"mention{i}": value for i, value in enumerate(mentioned)}
    placeholders = ",".join(":" + key for key in mentions) or "NULL"
    rows = db.execute(f"""
        SELECT * FROM (
        SELECT u.id,u.admin,u.mail_notification AS mode,e.address,min(e.id) AS address_id,
          m.id AS member,m.mail_notification AS selected,p.others,
          (u.id IN (:assigned,:previous) OR EXISTS (SELECT 1 FROM groups_users g
              WHERE g.user_id=u.id AND g.group_id IN (:assigned,:previous))) AS assignee,
          EXISTS (SELECT 1 FROM watchers w JOIN users s ON s.id=w.user_id AND s.status=1
                  WHERE w.watchable_type='Issue' AND w.watchable_id=:iid AND
                  (s.id=u.id OR s.id IN (SELECT group_id FROM groups_users WHERE user_id=u.id))) AS watching
        FROM users u JOIN email_addresses e ON e.user_id=u.id AND (e.is_default=TRUE OR e.notify=TRUE)
        LEFT JOIN members m ON m.user_id=u.id AND m.project_id=:pid
        LEFT JOIN user_preferences p ON p.user_id=u.id
        WHERE u.status=1 AND u.type='User' AND (:recipient IS NULL OR u.id=:recipient)
        AND (NOT :suppress OR NOT EXISTS (
            SELECT 1 FROM email_addresses a WHERE a.user_id=:actor AND a.address=e.address))
        GROUP BY u.id,u.admin,u.mail_notification,e.address,m.id,m.mail_notification,p.others
        ) candidates WHERE member IS NOT NULL OR id=:author OR id IN ({placeholders}) OR assignee OR watching
        ORDER BY id,address_id
        LIMIT :limit
    """, dict(assigned=issue["assigned_to_id"], iid=issue["id"], pid=issue["project_id"],
              actor=actor.user["id"], previous=event["previous"] if event else None,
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


def _event(db, issue, actor, jid):
    """Match Journal#send_notification before enqueue and again before claiming."""
    setting = db.execute("SELECT value FROM settings WHERE name='notified_events'").fetchone()
    enabled = set(_list_values(setting[0])) if setting else {"issue_updated"}
    journal = db.execute("""
        SELECT notes,private_notes,created_on,updated_on FROM journals WHERE id=? AND user_id=?
        AND journalized_type='Issue' AND journalized_id=?
    """, (jid, actor.user["id"], issue["id"])).fetchone()
    if not journal:
        return None
    events = {"issue_updated"}
    if (journal["notes"] or "").strip():
        events.add("issue_note_added")
    changes = {}
    for kind, key, old, value in _rows(db, """
        SELECT property,prop_key,old_value,value FROM journal_details WHERE journal_id=? ORDER BY id
    """, (jid,)):
        if kind == "attachment" and value:
            events.add("issue_attachment_added")
        if kind == "attr":
            changes[key] = (old, value)
            if key in ("status_id", "priority_id", "assigned_to_id", "fixed_version_id"):
                events.add("issue_" + key.removesuffix("_id") + "_updated")
    if not events & enabled:
        return None
    mentions = _mentions(db, journal["notes"], actor)
    if "description" in changes:
        old, new = changes["description"]
        mentions.update(_mentions(db, new, actor) - _mentions(db, old, actor))
    previous = changes.get("assigned_to_id", (None, None))[0]
    return dict(id=jid, previous=int(previous) if previous else None, mentioned=mentions,
                private=journal["private_notes"], stamp=journal["updated_on"] or journal["created_on"], status="status_id" in changes)


# Incoming mail may suppress all update mail, including parent rollups.
suppress_updates = ContextVar("suppress_updates", default=False)


def enqueue_update(db, iid, actor, jid):
    if suppress_updates.get():
        return
    issue = db.execute("SELECT * FROM issues WHERE id=?", (iid,)).fetchone()
    event = _event(db, issue, actor, jid)
    if not event:
        return
    notifications = []
    for user in _recipients(db, issue, actor, event=event):
        access = project_access(db, project_id=issue["project_id"], caller=Caller(user, None))
        if visible_journal(db, access, issue, jid, mail=True):
            notifications.append((iid, issue["updated_on"], issue["author_id"], jid, event["stamp"],
                                  actor.user["id"], user["id"], user["address_id"], user["address"],
                                  make_msgid(domain="redmine.local")))
    db.executemany("""
        INSERT INTO python_issue_updates(issue_id,issue_stamp,author_id,journal_id,journal_stamp,actor_id,
                                         user_id,address_id,address,message_id)
        VALUES(?,?,?,?,?,?,?,?,?,?)
    """, notifications)


def _message(db, row):
    issue = db.execute("SELECT * FROM issues WHERE id=? AND updated_on=? AND author_id=?",
                       (row["issue_id"], row["issue_stamp"], row["author_id"])).fetchone()
    author = db.execute("SELECT id,login,admin FROM users WHERE id=? AND status=1 AND type='User'",
                        (row["author_id"],)).fetchone()
    if not issue or not author:
        return None
    actor = author
    event = None
    if "journal_id" in row.keys():
        actor = db.execute("SELECT id,login,admin FROM users WHERE id=? AND status=1 AND type='User'",
                           (row["actor_id"],)).fetchone()
        if not actor:
            return None
        event = _event(db, issue, Caller(actor, None), row["journal_id"])
        if not event or event["stamp"] != row["journal_stamp"]:
            return None
    elif not mail_enabled(db):
        return None
    users = _recipients(db, issue, Caller(actor, None), row["user_id"], event=event)
    user = next((u for u in users if u["address_id"] == row["address_id"] and u["address"] == row["address"]), None)
    if not user:
        return None
    project = db.execute("SELECT identifier,name FROM projects WHERE id=?", (issue["project_id"],)).fetchone()
    settings, origin = mail_settings(db)
    access = project_access(db, caller=Caller(user, None), project_id=issue["project_id"])
    entry = visible_journal(db, access, issue, event["id"], mail=True) if event else None
    if event and not entry:
        return None
    item = issue_item(db, issue["id"], access)
    keys = [d["prop_key"] for d in entry["details"] if d["property"] == "cf"] if entry else []
    custom, file_labels = display_fields(db, item, keys)
    translate = translator(db, user["id"])
    url = origin + "/issues/" + str(issue["id"])
    number = "#" + str(issue["id"])
    title = item["tracker"]["name"] + " " + number
    subject = f"[{project['name']} - {title}]"
    status = db.execute("SELECT value FROM settings WHERE name='show_status_changes_in_mail_subject'").fetchone()
    if (not event or event["status"]) and (not status or status[0] == "1"):
        subject += " (" + item["status"]["name"] + ")"
    subject += " " + item["subject"]
    if event:
        url += "#change-" + str(entry["id"])
        intro = translate("text_issue_updated").replace("%{id}", number).replace("%{author}", entry["user"]["name"])
        if event["private"]:
            intro = "(" + translate("field_private_notes") + ") " + intro
        for detail in entry["details"]:
            key = detail["prop_key"]
            if detail["property"] == "cf":
                if key in file_labels:
                    intro += "\n* " + translate("text_journal_changed_no_detail").replace("%{label}", file_labels[key])
                    continue
                key = next((f["name"] for f in item.get("custom_fields", []) if str(f["id"]) == key), key)
            intro += f"\n* {key}: {detail['old_value'] or ''} → {detail['value'] or ''}"
        if entry["notes"]:
            intro += "\n\n" + entry["notes"]
    else:
        intro = translate("text_issue_added").replace("%{id}", number).replace("%{author}", item["author"]["name"])
    attrs = []
    for key in ("author", "status", "priority", "assigned_to", "category", "fixed_version", "start_date", "due_date"):
        value = item.get(key)
        if value:
            attrs.append(translate("field_" + key) + ": " + (value["name"] if isinstance(value, dict) else value))
    for name, value in custom:
        attrs.append(name + ": " + (value.name if isinstance(value, IssueFile) else value))
    heading = title + ": " + item["subject"]
    text = intro + "\n\n" + "-" * 40 + "\n" + heading + "\n" + url + "\n\n"
    text += "\n".join("* " + a for a in attrs) + "\n" + "-" * 40 + "\n" + (item["description"] or "")
    files = _rows(db, "SELECT filename FROM attachments WHERE container_type='Issue' AND container_id=? ORDER BY id",
                  (issue["id"],))
    if files:
        text += "\n\n" + translate("label_attachment_plural") + "\n" + "\n".join(f[0] for f in files)
    html = f'<a href="{escape(url)}">{escape(heading)}</a><pre>{escape(text)}</pre>'
    message = render(row, settings, project, actor["login"], url, subject, text, html)
    message["X-Redmine-Issue-Id"] = str(issue["id"])
    message["X-Redmine-Issue-Tracker"] = item["tracker"]["name"]
    message["X-Redmine-Issue-Author"] = author["login"]
    message["X-Redmine-Issue-Priority"] = item["priority"]["name"]
    return message


queue = NotificationQueue(WriteOperation.DELIVER_ISSUES, _message)
updates = NotificationQueue(WriteOperation.DELIVER_ISSUE_UPDATES, _message)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "deliver-next", "deliver-update-next"))
    parser.add_argument("database", type=Path)
    parser.add_argument("--smtp-port", type=int)
    args = parser.parse_args()
    if args.command == "init":
        initialize(args.database)
    else:
        if not args.smtp_port or not 1 <= args.smtp_port <= 65535:
            parser.error("Supply the local relay port")
        try:
            worker = updates if args.command == "deliver-update-next" else queue
            print("Sent" if worker.deliver_next(args.database, args.smtp_port) else "Empty")
        except (OSError, ValueError, KeyError, sqlite3.Error, ApiDisabled):
            parser.exit(1, "Check notification state and relay before retrying.\n")
