# SPDX-License-Identifier: GPL-2.0-or-later
"""Atom entries from the same authorized scope as the spent time list."""

import re
from datetime import UTC, datetime
from urllib.parse import quote, urlencode
from xml.etree.ElementTree import Element, SubElement, tostring

from python_catalog import MAX_ROWS
from python_core_locale import anonymous_locale, caller_language, label
from python_core_projects import timestamp
from python_core_time_columns import detail_rows
from python_core_time_policy import _format
from python_core_users import _mail_policy, default_address
from python_core_wiki_export import WikiDocument, wiki_format
from python_core_wiki_render import MAX_OUTPUT, preview
from python_tracker_xml_route import _text


def _title(row, pid, locale, settings):
    if row["issue"] and row["visible"]:
        related = f'{row["tracker_name"]} #{row["issue"]} ({row["status_name"]}): {row["subject"]}'
    else:
        related = f'{label(locale, "label_project")}: {row["project_name"]}'
    prefix = "" if pid == row["project"] else row["project_name"] + " - "
    unit = "label_f_hour" if row["hours"] < 2 else "label_f_hour_plural"
    hours = label(locale, unit).replace("%{value}", _format(row["hours"], settings))
    text = prefix + hours + " (" + related + ")"
    return _text(re.sub(r"[\r\n]+", " ", text if len(text) <= 300 else text[:297] + "..."))


def feed(origin, target, language, db, access, pid, params, settings, where, args):
    settings.update(db.execute("""
        SELECT name,value FROM settings WHERE name IN ('feeds_limit','app_title','timespan_format')
    """))
    formatting = wiki_format(db)
    limit = int(settings.get("feeds_limit", "15"))
    if not 0 <= limit <= MAX_ROWS:
        raise ValueError("Unsupported feed limit")
    rows = detail_rows(db, access, where, args, "t.created_on DESC,t.id DESC", {"limit": limit, "offset": 0})
    locale = anonymous_locale(caller_language(db, access.uid, settings), language)
    people = access.resolve_names(db, settings, language)({r["user"] for r in rows})
    # Only validated list parameters can appear in a link. Credentials stay in headers.
    tail = "?" + urlencode(params, doseq=True) if params else ""
    root = Element("feed", xmlns="http://www.w3.org/2005/Atom")
    SubElement(root, "title").text = label(locale, "label_spent_time")
    SubElement(root, "link", rel="self", href=origin + target + ".atom" + tail)
    SubElement(root, "link", rel="alternate", href=origin + target + tail)
    SubElement(root, "id").text = origin + "/"
    SubElement(root, "icon").text = origin + "/favicon.ico"
    updated = timestamp(rows[0]["created_on"]) if rows else datetime.now(UTC).isoformat(timespec="seconds")
    SubElement(root, "updated").text = updated
    SubElement(SubElement(root, "author"), "name").text = _text(settings.get("app_title", "Redmine"))
    SubElement(root, "generator", uri="https://www.redmine.org/").text = "Redmine"
    emails = {}
    budget = MAX_OUTPUT
    for row in rows:
        url = origin + "/projects/" + quote(row["project_key"], safe="") + "/time_entries"
        if row["issue"]:
            url += f'?issue_id={row["issue"]}'
        item = SubElement(root, "entry")
        SubElement(item, "title").text = _title(row, pid, locale, settings)
        SubElement(item, "link", rel="alternate", href=url)
        SubElement(item, "id").text = url
        SubElement(item, "updated").text = timestamp(row["created_on"])
        author = SubElement(item, "author")
        uid = row["user"]
        SubElement(author, "name").text = people[uid]["name"]
        if uid not in emails:
            hidden, _ = _mail_policy(db, uid)
            emails[uid] = None if hidden else default_address(db, uid)
        if emails[uid]:
            SubElement(author, "email").text = emails[uid]
        content = SubElement(item, "content", type="html")
        if row["comments"] and row["comments"].strip():
            try:
                markup = preview("Comment", _text(row["comments"]), formatting, {}, {}, None)
            except ImportError as exc:
                raise ValueError("Missing comment renderer") from exc
            budget -= len(markup)
            if budget < 0:
                raise ValueError("Excessive feed output")
            content.text = markup.decode()
    data = tostring(root, encoding="utf-8", xml_declaration=True)
    if len(data) > MAX_OUTPUT:
        raise ValueError("Excessive feed output")
    return WikiDocument(data, "atom", None)
