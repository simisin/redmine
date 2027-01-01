# SPDX-License-Identifier: GPL-2.0-or-later
"""Read issue feeds from an authorized issue query or a visible history."""

from collections import defaultdict
from datetime import UTC, datetime
from urllib.parse import urlencode

from python_catalog import MAX_BODY, MAX_ROWS, MAX_VALUES
from python_core_atom import Event, document, prepare, single_line
from python_core_issue_history import _changes, _status_names
from python_core_issue_includes import _journal_details, _rows, issue_prose
from python_core_locale import anonymous_locale, caller_language, label
from python_core_projects import timestamp
from python_tracker_xml_route import _text
from python_trackers_route import _id


def feed_path(key, params, changes):
    # The caller has already validated the project and list parameters.
    filters = {k: v for k, v in params.items() if k not in ("c[]", "t[]", "page", "limit")}
    if changes:
        base = "/issues/changes.atom"
        if key:
            filters["project_id"] = key
    else:
        base = f"/projects/{key}/issues.atom" if key else "/issues.atom"
    return base + ("?" + urlencode(filters, doseq=True) if filters else "")


def _created(row):
    value = _text(row["created_on"], required=True)
    instant = datetime.fromisoformat(value)
    return instant.astimezone(UTC) if instant.tzinfo else instant.replace(tzinfo=UTC)


def _issues(db, pid, limit, resolve, source, where, args, order, order_args):
    rows = db.execute("""
        SELECT i.id, i.project_id, p.name AS project, tr.name AS tracker, s.name AS status,
               i.subject, i.author_id, i.created_on, i.description
    """ + source + where + " ORDER BY " + order + " LIMIT ?", (*args, *order_args, limit)).fetchall()
    authors = resolve({_id(row["author_id"]) for row in rows})
    # Rails applies the query order and limit before sorting the selected events by date.
    events = []
    for row in sorted(rows, key=_created, reverse=True):
        prefix = "" if pid == row["project_id"] else row["project"] + " - "
        title = f'{prefix}{row["tracker"]} #{row["id"]} ({row["status"]}): {row["subject"]}'
        events.append(Event(f'/issues/{_id(row["id"])}', single_line(title), timestamp(row["created_on"]),
                            authors.get(row["author_id"], {}), issue_prose(row["description"], True)))
    return events


def _journals(db, journals):
    statuses = _status_names(db, journals)
    keys = {d["name"] for row in journals for d in row["details"] if d["property"] == "cf"}
    fields, files = {}, {}
    if keys:
        for fid, name, kind in _rows(db, f"""
            SELECT id, name, field_format FROM custom_fields WHERE type='IssueCustomField'
            AND id IN ({','.join('?' for _ in keys)})
        """, tuple(keys), MAX_VALUES):
            labels = files if kind == "attachment" else fields
            labels[str(fid)] = _text(name, required=True)
    events = []
    remaining = MAX_BODY
    for row in journals:
        changes = _changes(row["details"], fields, statuses, files, None, summarize_diffs=True)
        remaining -= len(changes.encode())
        if remaining < 0:
            raise ValueError("Excessive journal changes")
        events.append(Event(f'/issues/{row["issue"]}', row["title"], row["created_on"], row.get("user", {}),
                            issue_prose(row["notes"], True), f'?journal_id={_id(row["id"])}', changes))
    return events


def _recent(db, access, resolve, source, where, args):
    private = [pid for pid in access.trackers if access.permits(pid, "view_private_notes")]
    marks = ",".join("?" for _ in private) or "NULL"
    rows = db.execute("""
        SELECT j.id, j.user_id, j.created_on, j.notes, i.id AS issue, i.project_id,
               p.name AS project, tr.name AS tracker, i.subject
    """ + source + " JOIN journals j ON j.journalized_type='Issue' AND j.journalized_id=i.id " + where + f"""
        AND (j.private_notes=FALSE OR j.user_id=? OR i.project_id IN ({marks}))
        ORDER BY j.created_on DESC, j.id DESC LIMIT 25
    """, (*args, access.uid, *private)).fetchall()
    authors = resolve({_id(row["user_id"]) for row in rows})
    projects = defaultdict(list)
    for row in rows:
        projects[row["project_id"]].append(row)
    details = {}
    for pid, group in projects.items():
        details.update(_journal_details(db, access, access.roles[pid], group, extended_prose=True, links=True))
    journals = []
    for row in rows:
        title = f'{row["project"]} - {row["tracker"]} #{row["issue"]}: {row["subject"]}'
        journals.append(dict(id=row["id"], issue=_id(row["issue"]), title=_text(title),
                             created_on=timestamp(row["created_on"]), user=authors.get(row["user_id"], {}),
                             notes=row["notes"], details=details.get(row["id"], [])))
    return _journals(db, journals)


def collection(origin, key, params, changes, language, db, access, pid, settings, source, where, args, order, order_args):
    settings.update(db.execute("SELECT name,value FROM settings WHERE name IN ('app_title','feeds_limit')"))
    app = _text(settings.get("app_title", "Redmine"))
    prefix = db.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()[0] if pid else app
    locale = anonymous_locale(caller_language(db, access.uid, settings), language)
    resolve = access.resolve_names(db, settings, language)
    path = feed_path(key, params, changes)
    if changes:
        caption = label(locale, "label_changes_details")
        if "query_id" in params:
            caption = db.execute("SELECT name FROM queries WHERE id=?", (params["query_id"],)).fetchone()[0]
        events = _recent(db, access, resolve, source, where, args)
    else:
        caption = label(locale, "label_issue_plural")
        limit = int(settings.get("feeds_limit", "15"))
        if not 0 <= limit <= MAX_ROWS:
            raise ValueError("Unsupported feed limit")
        events = _issues(db, pid, limit, resolve, source, where, args, order, order_args)
    return prepare(db, access.caller, language, origin, path, app, single_line(f"{prefix}: {caption}"), events,
                   alternate="/" if changes else None)


def history(origin, db, caller, issue, language, *, access):
    row = db.execute("SELECT value FROM settings WHERE name='app_title'").fetchone()
    app = _text(row[0]) if row else "Redmine"
    iid = issue["id"]
    title = _text(f'{issue["project"]["name"]} - {issue["tracker"]["name"]} #{iid}: {issue["subject"]}')
    journals = [dict(journal, issue=iid, title=title) for journal in issue["journals"]]
    return prepare(db, caller, language, origin, f"/issues/{iid}.atom", app, title, _journals(db, journals))
