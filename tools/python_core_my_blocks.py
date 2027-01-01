# SPDX-License-Identifier: GPL-2.0-or-later
"""Read personal dashboard blocks in the caller's authenticated snapshot."""

from datetime import UTC, datetime, timedelta
from html import escape
from urllib.parse import urlencode

from python_catalog import MAX_ROWS
from python_core_activity import events, hours_text
from python_core_calendar import _month
from python_core_issue_columns import LABELS, _cell, _custom_columns, _extras, _preferences, _tracker_choices, optional_columns
import python_core_project_filters as project_filters
import python_core_issue_order as ordering
from python_core_issues import BASE, LINKS, LIST_COLUMNS, _filter, _marks
from python_core_my_layout import COLUMNS, DEFAULT_COLUMNS
from python_core_project_pages import _timeline
from python_core_projects import ProjectNotFound, ProjectUnavailable, InvalidProjectQuery
from python_core_queries import apply_conditions, query_page, saved_issue_query, saved_sort
from python_core_text import journal_scope
from python_core_time_policy import local_zone
from python_trackers_route import _id

PERSONAL = {"issuesassignedtome": "assigned_to_id", "issuesreportedbyme": "author_id",
            "issueswatched": "watcher_id"}
EMPTY = "<p>No matching records.</p>"


def query_choices(db, access):
    choices = {}
    for offset in range(0, MAX_ROWS, 100):
        rows, _ = query_page(db, {"offset": str(offset), "limit": "100"}, set(access.trackers), True, access.caller)
        for row in rows:
            choices[str(row["id"])] = row
            if len(choices) == MAX_ROWS:
                break
        if len(rows) < 100:
            break
    return choices


def issue_options(db, access, name, options, queries, menus):
    """Use one column and sort selection for the issue table and its controls."""
    columns = options.get("columns")
    order = options.get("sort")
    custom_sort = bool(order)
    pid = None
    if name == "issuequery":
        query = queries.get(options.get("query_id"))
        if query:
            pid = query["project_id"]
            row = db.execute("SELECT column_names,sort_criteria FROM queries WHERE id=?", (query["id"],)).fetchone()
            try:
                columns = columns or _preferences(row[0])
                order = order or saved_sort(row[1], "id:desc")
            except ValueError:
                return dict(options, unavailable=True)
        order = order or "id:desc"
    elif not order:
        order = "priority:desc,updated_on:desc" if name == "issuesassignedtome" else "updated_on:desc"
    if pid not in menus:
        _, pairs, hidden = _tracker_choices(db, access, pid)
        custom = _custom_columns(db, access, pairs)
        custom_sorts = {key: custom[key][0]["name"] for key in ordering.custom_keys(custom)}
        choices = LABELS | optional_columns(db, access, {pid} if pid else access.trackers)
        menus[pid] = [key for key in COLUMNS if key in choices and key not in hidden], custom_sorts
    available, custom_sorts = menus[pid]
    selected = [col for col in (columns or DEFAULT_COLUMNS) if col in available]
    return dict(options, columns=selected, available=available, sort=order,
                custom_sort=custom_sort, custom_sorts=custom_sorts)


def _link(url, text, links):
    return f'<a href="{escape(url)}">{escape(text)}</a>' if links else escape(text)


def _issues(db, access, name, options, queries, policy, language, links):
    visible, args = access.visible()
    clauses = [visible]
    pid = group = field = None
    if options.get("unavailable"):
        return "<p>This saved query is unavailable.</p>"
    columns = options["columns"]
    link = "/issues"
    if name == "issuequery":
        identifier = options.get("query_id")
        query = queries.get(identifier)
        if not query:
            return "<p>Select an available issue query.</p>"
        pid = query["project_id"]
        try:
            saved = saved_issue_query(db, identifier, pid, access.caller, access.roles, ignore_order=True)
            params = saved.params
            scope, owners = project_filters.conditions(db, access, pid, params, policy, saved.projects)
            clauses.extend(scope)
            args.extend(owners)
            apply_conditions(db, saved.conditions, pid, access, clauses, args, language=language, projects=saved.projects)
            group = saved.group_by
            field = ordering.custom_group(db, access, group, pid, clauses, args, saved=True)
            if pid:
                link = f"/projects/{pid}/issues"
            link += "?query_id=" + identifier
            if options["custom_sort"]:
                link += "&" + urlencode({"sort": options["sort"]})
        except (ProjectUnavailable, ProjectNotFound, InvalidProjectQuery, ValueError):
            return "<p>This saved query is unavailable.</p>"
    else:
        clauses.append("p.status=1")
        params = {"sort": options["sort"]}
        if name in PERSONAL:
            params[PERSONAL[name]] = "me"
            link += "?" + urlencode(params)
        else:
            clauses.append(f"EXISTS (SELECT 1 {journal_scope(access.roles, args, access.caller)} AND j.user_id=?)")
            args.append(access.uid)
            link = None
    try:
        _filter(db, params, clauses, args, access)
        order = ordering.build(db, access, options["sort"], group, field, pid)
    except InvalidProjectQuery:
        return "<p>This saved query is unavailable.</p>"
    where = " WHERE " + " AND ".join(clauses)
    total = db.execute("SELECT count(*)" + BASE + where, args).fetchone()[0]
    rows = db.execute(LIST_COLUMNS + BASE + LINKS + order.joins + where + " ORDER BY " + order.sql + " LIMIT 10",
                      (*order.join_args, *args, *order.args)).fetchall()
    people, extra = _extras(db, access, rows, columns, access.resolve_names(db, policy, language), {})
    label = query["name"] if name == "issuequery" else "View issues"
    prefix = _link(link, label, links) + " · " if link and (links or name == "issuequery") else ""
    parts = [f"<p>{prefix}{total} total</p>"]
    if not rows:
        return parts[0] + EMPTY
    parts.append('<div class="scroll" tabindex="0" role="region" aria-label="Issues"><table class="issues">'
                 '<thead><tr><th scope="col">#</th>')
    parts.extend(f'<th scope="col">{COLUMNS[c]}</th>' for c in columns)
    parts.append("</tr></thead><tbody>")
    for row in rows:
        iid = _id(row["id"])
        number = _link(f"/issues/{iid}", str(iid), links)
        parts.append(f'<tr data-issue="{iid}"><th scope="row">{number}</th>')
        for col in columns:
            cell = _cell(col, row, policy, people, extra[iid], "", links=links)
            parts.append(f'<td class="{col}">{cell}</td>')
        parts.append("</tr>")
    return "".join(parts) + "</tbody></table></div>"


def _content(db, context, name, links):
    ids = context.allowed[name]
    membership = ""
    args = list(ids)
    if name == "news":
        membership = " AND project_id IN (SELECT project_id FROM members WHERE user_id=?)"
        args.append(context.access.uid)
    rows = db.execute(f"""SELECT id,project_id,title,created_on FROM {name}
        WHERE project_id IN ({_marks(ids)}){membership} ORDER BY created_on DESC,id DESC LIMIT 10""", args)
    entries = [f'<li><small>{escape(context.projects[pid]["name"])} · {escape(created[:10])}</small>'
               f'{_link(f"/{name}/{_id(key)}", title, links)}</li>' for key, pid, title, created in rows]
    return "<ul>" + "".join(entries) + "</ul>" if entries else EMPTY


def _calendar(db, access, policy, language, links):
    _, today, month, _ = _month(db, access, policy, language, {})
    start = month.index(today) // 7 * 7
    week = month[start:start+7]
    visible, args = access.visible()
    bounds = week[0].isoformat(), week[-1].isoformat()
    rows = db.execute(f"""SELECT i.id,i.subject,i.start_date,i.due_date FROM issues i
        WHERE {visible} AND i.project_id IN (SELECT project_id FROM members WHERE user_id=?)
        AND (i.start_date BETWEEN ? AND ? OR i.due_date BETWEEN ? AND ?)
        ORDER BY i.id LIMIT ?""", (*args, access.uid, *bounds, *bounds, MAX_ROWS + 1)).fetchall()
    parts = ['<ul class="week">']
    for day in week:
        stamp = day.isoformat()
        current = ' aria-current="date"' if day == today else ""
        parts.append(f'<li{current}><time datetime="{stamp}">{day:%a %d %b}</time><div>')
        for iid, subject, first, last in rows[:MAX_ROWS]:
            if stamp in (first, last):
                label = "Starts and ends" if first == last else "Starts" if stamp == first else "Due"
                entry = _link(f"/issues/{_id(iid)}", f"{label} · #{iid} {subject}", links)
                parts.append(entry if links else f"<div>{entry}</div>")
        parts.append("</div></li>")
    parts.append("</ul>")
    if len(rows) > MAX_ROWS:
        parts.append(f"<p>Showing the first {MAX_ROWS} issues.</p>")
    return "".join(parts)


def _time(db, access, policy, days):
    today = datetime.now(UTC).astimezone(local_zone(db, access.uid)).date()
    start = today - timedelta(days=days-1)
    where, args = access.time_scope()
    rows = db.execute(f"""SELECT t.spent_on, p.name, sum(t.hours) FROM time_entries t
        JOIN projects p ON p.id=t.project_id WHERE {where} AND t.user_id=? AND t.spent_on BETWEEN ? AND ?
        GROUP BY t.spent_on,p.id ORDER BY t.spent_on DESC,p.name,p.id LIMIT ?""",
        (*args, access.uid, start.isoformat(), today.isoformat(), MAX_ROWS + 1)).fetchall()
    if len(rows) > MAX_ROWS:
        return "<p>Choose a shorter period to see your time entries.</p>"
    total = hours_text(sum(r[2] for r in rows), policy)
    parts = [f'<p>Last {days} days · <strong>{escape(total)}</strong></p>']
    if not rows:
        return parts[0] + EMPTY
    parts.append("<ul>")
    for day, project, hours in rows:
        parts.append(f"<li><small>{escape(day)}</small>{escape(project)} · {escape(hours_text(hours, policy))}</li>")
    return "".join(parts) + "</ul>"


def render_block(db, context, name, options, queries, policy, language, enabled, *, links=True):
    access = context.access
    if name.startswith("issue"):
        return _issues(db, access, name, options, queries, policy, language, links or "issue_links" in enabled)
    if name in ("news", "documents"):
        return _content(db, context, name, links)
    if name == "calendar":
        return _calendar(db, access, policy, language, links or "issue_links" in enabled)
    if name == "timelog":
        return _time(db, access, policy, int(options.get("days", 7)))
    if name == "activity":
        aliases = {"changesets": "repository", "wiki_edits": "wiki"}
        kinds = [k for k in context.allowed if aliases.get(k, k) in enabled]
        items, _, _ = events(db, context, kinds, access.uid, language, policy, limit=10)
        return "".join(_timeline(items, local_zone(db, access.uid), None, links=links,
                                 issue_links="issue_links" in enabled)) or EMPTY
    raise ValueError("Unknown dashboard block")
