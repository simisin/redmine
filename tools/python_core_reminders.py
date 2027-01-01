# SPDX-License-Identifier: GPL-2.0-or-later
"""Send synchronous Redmine issue reminders from a plugin-free, read-only database."""

import argparse
import re
import smtplib
from datetime import UTC, date, datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import make_msgid
from html import escape
from urllib.parse import urlencode

from python_catalog import MAX_ROWS, delivery_snapshot
from python_core_auth import Caller
from python_core_issue_mail_details import _fill
from python_core_issues import BASE, _marks, project_access
from python_core_locale import LOCALES, anonymous_locale, label, language_settings
from python_core_notifications import format_notification, translator
from python_core_project_mail import mail_settings, set_sender
from python_core_server import configured_database
from python_core_wiki import user_zone
from python_core_wiki_issues import ISSUE_LINKS, _classes
from python_trackers_route import _id


def _limited(cursor):
    rows = cursor.fetchmany(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("Reminder limit exceeded")
    return rows


def _scope(db, cutoff, users, project, tracker, version):
    clauses = ["p.status=1", "s.is_closed=FALSE", "i.due_date<=?"]
    args = [cutoff.isoformat()]
    if users is not None:
        if not 1 <= len(users) <= MAX_ROWS:
            raise ValueError("Invalid assignee list")
        clauses.append(f"i.assigned_to_id IN ({_marks(users)})")
        args.extend(_id(uid) for uid in users)
    if project is not None:
        if re.fullmatch("[0-9]+", project):
            rows = db.execute("SELECT id FROM projects WHERE id=?", (_id(int(project)),)).fetchall()
        else:
            rows = db.execute("SELECT id FROM projects WHERE identifier=? LIMIT 2", (project,)).fetchall()
        if len(rows) != 1:
            raise ValueError("Unknown project")
        clauses.append("i.project_id=?")
        args.append(rows[0][0])
    if tracker is not None:
        if not db.execute("SELECT id FROM trackers WHERE id=?", (_id(tracker),)).fetchone():
            raise ValueError("Unknown tracker")
        clauses.append("i.tracker_id=?")
        args.append(tracker)
    if version is not None:
        versions = _limited(db.execute("SELECT id FROM versions WHERE lower(name)=lower(?) LIMIT ?",
                                       (version.strip(), MAX_ROWS + 1)))
        if not versions:
            raise ValueError("Unknown version")
        clauses.append(f"i.fixed_version_id IN ({_marks(versions)})")
        args.extend(row[0] for row in versions)
    return " AND ".join(clauses), args


def _distance(locale, translate, delta):
    days = abs(delta)
    if days <= 60:
        key, count = "x_days", days
    elif days <= 720:
        key, count = "about_x_months", (days + 15) // 30
    else:
        key, count = "over_x_years", days // 365
    form = "one" if count == 1 else "other"
    try:
        template = label(locale, key, indent=6, form=form)
    except ValueError:
        template = label("en", key, indent=6, form=form)
    value = _fill(template, count=str(count))
    return _fill(translate("label_roadmap_overdue" if delta < 0 else "label_roadmap_due_in"), value=value)


def _body(db, user, issues, total, now, days, origin, settings):
    uid = user["id"]
    locale = (user["language"] or "").lower()
    if locale not in LOCALES:
        locale = anonymous_locale(language_settings(db), b"")
    translate = translator(db, uid, locale=locale)
    today = now.astimezone(user_zone(db, uid)).date()
    query = urlencode([
        ("f[]", "status_id"), ("f[]", "assigned_to_id"), ("f[]", "due_date"),
        ("op[assigned_to_id]", "="), ("op[due_date]", "<t+"), ("op[status_id]", "o"),
        ("set_filter", 1), ("sort", "due_date:asc"), ("v[assigned_to_id][]", "me"), ("v[due_date][]", days),
    ])
    url = origin + "/issues?assigned_to_id=me&set_filter=1&sort=due_date%3Aasc"
    count = str(len(issues))
    subject = _fill(translate("mail_subject_reminder"), count=count, days=str(days))
    intro = translate("mail_body_reminder")
    text = [_fill(intro, count=count, days=str(days)) + ":", ""]
    link = f'<a href="{escape(origin)}/issues?{escape(query)}">{count}</a>'
    html = ["<p>" + _fill(escape(intro), count=link, days=str(days)) + "</p>", "<ul>"]
    for issue in issues:
        iid = _id(issue["id"])
        caption = f'{issue["tracker"]} #{iid}'
        delta = (date.fromisoformat(issue["due_date"]) - today).days
        suffix = f': {issue["subject"]} ({_distance(locale, translate, delta)})'
        text.append(f'* {issue["project"]} - {caption}{suffix}')
        css = escape(_classes(issue, uid, today, settings))
        html.append(f'<li>{escape(issue["project"])} - <a class="{css}" href="{origin}/issues/{iid}">'
                    f'{escape(caption)}</a>{escape(suffix)}</li>')
    view = translate("label_issue_view_all")
    summary = _fill(translate("label_x_open_issues_abbr", "one" if total == 1 else "other"), count=str(total))
    text.extend(("", f"{view} ({summary})", url))
    html.extend(("</ul>", f'<p><a href="{escape(url)}">{escape(view)}</a> ({escape(summary)})</p>'))
    return subject, "\n".join(text), "\n".join(html)


def _message(db, uid, scope, args, days, now):
    user = db.execute("SELECT id,admin,language FROM users WHERE id=? AND type='User' AND status=1", (uid,)).fetchone()
    if not user:
        return None
    visible, binds = project_access(db, caller=Caller(user, None)).visible()
    assigned = """(i.assigned_to_id=? OR i.assigned_to_id IN
                   (SELECT group_id FROM groups_users WHERE user_id=?))"""
    where = f"{assigned} AND {visible}"
    issues = _limited(db.execute(
        f"{ISSUE_LINKS} WHERE {scope} AND {where} ORDER BY i.due_date,i.id LIMIT ?",
        (uid, *args, uid, uid, *binds, MAX_ROWS + 1)))
    if not issues:
        return None
    addresses = _limited(db.execute("""
        SELECT address FROM email_addresses WHERE user_id=? AND (is_default=TRUE OR notify=TRUE)
        ORDER BY id LIMIT ?
    """, (uid, MAX_ROWS + 1)))
    if not addresses:
        return None
    total = db.execute(f"SELECT count(*) {BASE} WHERE s.is_closed=FALSE AND {where}",
                       (uid, uid, *binds)).fetchone()[0]
    settings, origin = mail_settings(db)
    settings.update(db.execute("SELECT name,value FROM settings WHERE name='issue_done_ratio'"))
    subject, text, html = _body(db, user, issues, total, now, days, origin, settings)
    message = EmailMessage()
    sender = set_sender(message, settings)
    message["To"] = [Address(addr_spec=address) for address in dict.fromkeys(row[0] for row in addresses)]
    message["Subject"] = " ".join(subject.splitlines())
    message["Date"] = now
    message["Message-ID"] = make_msgid(domain=sender.domain)
    message["Auto-Submitted"] = "auto-generated"
    return format_notification(message, settings, text, html, author=settings.get("app_title", "Redmine"))


def reminders(path, *, days=7, users=None, project=None, tracker=None, version=None, now=None):
    """Resolve filters once and refresh each user's assignments and rights before delivery."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    cutoff = now.date() + timedelta(days=days)
    with delivery_snapshot(path) as db:
        scope, args = _scope(db, cutoff, users, project, tracker, version)
        recipients = _limited(db.execute(f"""
            SELECT DISTINCT u.id {BASE}
            JOIN users a ON a.id=i.assigned_to_id
            LEFT JOIN groups_users g ON g.group_id=a.id AND a.type='Group'
            JOIN users u ON u.id=coalesce(g.user_id,a.id)
            WHERE u.type='User' AND u.status=1 AND {scope} ORDER BY u.id LIMIT ?
        """, (*args, MAX_ROWS + 1)))
    for (uid,) in recipients:
        with delivery_snapshot(path) as db:
            message = _message(db, uid, scope, args, days, now)
        if message is not None:
            yield message


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--users", help="Comma-separated user or group IDs")
    parser.add_argument("--project", help="Project ID or identifier")
    parser.add_argument("--tracker", type=int)
    parser.add_argument("--version", help="Target version name")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--smtp-port", type=int, help="Local SMTP relay port")
    options = parser.parse_args(argv)
    if not options.dry_run and not 1 <= options.smtp_port <= 65535:
        parser.error("Invalid SMTP port")
    count = 0
    try:
        users = None
        if options.users is not None:
            users = [int(part.strip()) for part in options.users.split(",")]
        for message in reminders(configured_database(), days=options.days, users=users, project=options.project,
                                 tracker=options.tracker, version=options.version):
            if not options.dry_run:
                relay = smtplib.SMTP("127.0.0.1", options.smtp_port, local_hostname="localhost", timeout=10)
                try:
                    if relay.send_message(message):
                        raise ValueError("Partial delivery")
                finally:
                    relay.close()
            count += 1
    except Exception:
        raise SystemExit(f"Reminder run stopped after {count} complete messages. Check for partial delivery.") from None
    print(f"{'Eligible' if options.dry_run else 'Sent'} reminders: {count}")


if __name__ == "__main__":
    main()
