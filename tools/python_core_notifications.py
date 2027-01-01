# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared recipient, rendering and queue logic for Redmine content notifications."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from email.headerregistry import Address
from html import escape

from python_catalog import MAX_ROWS, WriteOperation, account_snapshot
from python_core_auth import Caller
from python_core_custom_fields import _list_values
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_project_mail import deliver_queued, envelope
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


def recipients(db, project, author, module, uid=None, *, watched_news=None, wiki=None, forum=None):
    """Combine project recipients with event-specific watchers and mentions."""
    extra = {}
    suppress = _suppress_self(db, author)
    membership = "JOIN"
    eligible = "(m.mail_notification=TRUE OR u.mail_notification='all')"
    if module == "news":
        membership = "LEFT JOIN" if watched_news is not None or project["is_public"] == 1 else "JOIN"
        eligible = """
            u.mail_notification <> 'none' AND (
                (m.id IS NOT NULL AND trim(u.mail_notification)<>'') OR EXISTS (
                    SELECT 1 FROM watchers w
                    JOIN users principal ON principal.id=w.user_id AND principal.status=1
                    LEFT JOIN groups_users gu ON principal.type='Group' AND gu.group_id=principal.id
                    WHERE (w.user_id=u.id OR gu.user_id=u.id) AND (
                        (w.watchable_type='News' AND w.watchable_id=:news) OR
                        (:news IS NULL AND w.watchable_type='EnabledModule' AND w.watchable_id IN (
                            SELECT id FROM enabled_modules WHERE project_id=:pid AND name='news'
                        ))
                    )
                )
            )
        """
    elif module == "boards":
        membership = "LEFT JOIN"
        extra["board"], extra["topic"] = forum
        eligible = f"""
            ((m.id IS NOT NULL AND {eligible}) OR (u.mail_notification<>'none' AND EXISTS (
                SELECT 1 FROM watchers w JOIN users principal ON principal.id=w.user_id AND principal.status=1
                LEFT JOIN groups_users gu ON principal.type='Group' AND gu.group_id=principal.id
                WHERE (w.user_id=u.id OR gu.user_id=u.id) AND (
                    (w.watchable_type='Board' AND w.watchable_id=:board) OR
                    (w.watchable_type='Message' AND w.watchable_id=:topic)
                )
            )))
        """
    elif module == "wiki":
        membership = "LEFT JOIN"
        wiki_id, page_id, mentions = wiki
        extra = {"wiki": wiki_id, "page": page_id}
        names = {f"mention{i}": value for i, value in enumerate(mentions)}
        placeholders = ",".join(":" + key for key in names) or "NULL"
        extra.update(names)
        eligible = f"""
            ((m.id IS NOT NULL AND {eligible}) OR (u.mail_notification<>'none' AND
                (u.id IN ({placeholders}) OR EXISTS (
                    SELECT 1 FROM watchers w JOIN users principal ON principal.id=w.user_id AND principal.status=1
                    LEFT JOIN groups_users gu ON principal.type='Group' AND gu.group_id=principal.id
                    WHERE (w.user_id=u.id OR gu.user_id=u.id) AND (
                        (w.watchable_type='Wiki' AND w.watchable_id=:wiki) OR
                        (w.watchable_type='WikiPage' AND w.watchable_id=:page)
                    )
                ))))
        """
    rows = db.execute(f"""
        SELECT u.id,u.admin,MIN(e.id) AS address_id,e.address FROM users u
        {membership} members m ON m.user_id=u.id AND m.project_id=:pid
        JOIN email_addresses e ON e.user_id=u.id AND (e.is_default=TRUE OR e.notify=TRUE)
        WHERE u.type='User' AND u.status=1 AND {eligible}
          AND (:uid IS NULL OR u.id=:uid)
          AND (:suppress=0 OR NOT EXISTS (
              SELECT 1 FROM email_addresses a WHERE a.user_id=:author AND a.address=e.address))
        GROUP BY u.id,u.admin,e.address ORDER BY u.id,MIN(e.id) LIMIT :limit
    """, dict(pid=project["id"], uid=uid, suppress=int(suppress), author=author, news=watched_news,
              limit=MAX_ROWS + 1, **extra)).fetchall()
    if len(rows) > MAX_ROWS:
        raise ValueError("Too many notification recipients")
    for user in rows:
        try:
            resource_permissions(db, project, module, Caller(user, None))
        except ProjectUnavailable:
            continue
        yield user["id"], user["address_id"], user["address"]


def eligible_project(db, row, module, event_name, *, wiki=None, forum=None):
    event = db.execute("SELECT value FROM settings WHERE name='notified_events'").fetchone()
    if not event or event_name not in _list_values(event[0]):
        return None
    project = db.execute("SELECT id,name,identifier,status,is_public FROM projects WHERE id=? AND status IN (1,5)",
                         (row["project_id"],)).fetchone()
    author = db.execute("SELECT login FROM users WHERE id=? AND type='User' AND status=1", (row["author_id"],)).fetchone()
    if not project or not author:
        return None
    uid = row["user_id"]
    watched_news = row["record_id"] if event_name == "news_comment_added" else None
    eligible = recipients(db, project, row["author_id"], module, uid, watched_news=watched_news, wiki=wiki, forum=forum)
    if (uid, row["address_id"], row["address"]) not in eligible:
        return None
    return project, author[0]


def translator(db, uid, *, locale=None):
    if locale is None:
        locale = anonymous_locale(caller_language(db, uid, language_settings(db)), b"")

    def translate(key, form=None):
        try:
            return label(locale, key, form=form)
        except ValueError:
            return label("en", key, form=form)

    return translate


DEFAULT_FOOTER = (
    "You have received this notification because you have either subscribed to it, or are involved in it.\n"
    "To change your notification preferences, please click here: http://hostname/my/account"
)


def render(row, settings, project, login, url, subject, text, html, *, author=None):
    stamp = datetime.fromisoformat(row["created_on"]).replace(tzinfo=UTC)
    message = envelope(settings, row, url, stamp, subject, login)
    return format_notification(message, settings, text, html, author=author, project=project)


def format_notification(message, settings, text, html, *, author, project=None):
    sender = message["From"].addresses[0]
    if author and not sender.display_name and "(" not in settings.get("mail_from", ""):
        message.replace_header("From", Address(display_name=" ".join(author.splitlines()), addr_spec=sender.addr_spec))
    message["X-Mailer"] = "Redmine"
    message["X-Redmine-Host"] = settings.get("host_name", "localhost:3000")
    message["X-Redmine-Site"] = settings.get("app_title", "Redmine")
    message["X-Auto-Response-Suppress"] = "All"
    list_id = sender.addr_spec.replace("@", ".")
    if project is not None:
        message["X-Redmine-Project"] = project["identifier"]
        list_id = f"{project['identifier']}.{list_id}"
    message["List-Id"] = f"<{list_id}>"
    intro = settings.get("emails_header") or ""
    # The Redmine default is used when the setting has never been saved.
    footer = settings.get("emails_footer", DEFAULT_FOOTER) or ""
    message.set_content("\n\n".join(filter(None, (intro, text, "-- \n" + footer if footer else ""))))
    if settings.get("plain_text_mail") != "1":
        message.add_alternative(f"{escape(intro)}{html}<hr/>{escape(footer)}", subtype="html")
    return message


def attachment_snapshot(db, uploads):
    records = [tuple(db.execute("SELECT id,filename,digest FROM attachments WHERE id=?", (aid,)).fetchone())
               for aid in uploads]
    return json.dumps(records, ensure_ascii=False)


def attachment_notice(db, row, settings, project, login, kind, owner, name, url):
    names = []
    for aid, filename, digest in json.loads(row["attachments"]):
        if not db.execute("""
            SELECT 1 FROM attachments WHERE id=? AND filename=? AND digest=? AND author_id=?
                AND container_type=? AND container_id=?
        """, (aid, filename, digest, row["author_id"], kind, owner)).fetchone():
            return None
        names.append(filename)
    if not names:
        return None
    translate = translator(db, row["user_id"])
    count = len(names) - 1
    summary = translate("label_attachment_summary", "zero" if not count else "one" if count == 1 else "other")
    summary = summary.replace("%{count}", str(count)).replace("%{filename}", names[0])
    subject = f"[{project['name']}] {translate('label_attachment_new')}: {summary}"
    title = f"{translate('label_' + kind.lower())}: {name}"
    lines = title + "".join(f"\n- {filename}" for filename in names)
    items = "".join(f"<li>{escape(filename)}</li>" for filename in names)
    html = f'<a href="{escape(url)}">{escape(title)}</a><ul>{items}</ul>'
    return render(row, settings, project, login, url, subject, lines + "\n\n" + url, html)


class NotificationQueue:
    """Claim one pending message and release the transaction before using SMTP."""

    def __init__(self, operation, build):
        self.operation = operation
        self.build = build
        self.table = {
            WriteOperation.DELIVER_ISSUE_UPDATES: "python_issue_updates",
            WriteOperation.DELIVER_USERS: "python_user_notifications",
            WriteOperation.DELIVER_ISSUES: "python_issue_notifications",
            WriteOperation.DELIVER_WIKI: "python_wiki_notifications",
            WriteOperation.DELIVER_FILES: "python_file_notifications",
            WriteOperation.DELIVER_FORUM: "python_forum_notifications",
            WriteOperation.DELIVER_CONTENT: "python_content_notifications",
        }[operation]

    def _transaction(self, path):
        return account_snapshot(path, record_token_use=False, operation=self.operation)

    def claim(self, path):
        with self._transaction(path) as db:
            row = db.execute(f"SELECT * FROM {self.table} WHERE state='pending' ORDER BY id LIMIT 1").fetchone()
            if not row:
                return None
            message = self.build(db, row)
            db.execute(f"UPDATE {self.table} SET state=? WHERE id=?",
                       ("sending" if message else "skipped", row["id"]))
            return row["id"], message

    def _finish(self, path, nid, state):
        with self._transaction(path) as db:
            result = db.execute(f"""
                UPDATE {self.table} SET state=?,sent_on=CASE WHEN ?='sent' THEN CURRENT_TIMESTAMP END
                WHERE id=? AND state='sending'
            """, (state, state, nid))
            if result.rowcount != 1:
                raise ValueError("Notification claim changed")

    def deliver_next(self, path, port):
        return deliver_queued(path, port, self.claim, self._finish)
