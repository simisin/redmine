# SPDX-License-Identifier: GPL-2.0-or-later
"""Project roadmaps and version reports limited to visible issues."""

from collections import defaultdict
from html import escape
from urllib.parse import parse_qsl, urlencode

from python_catalog import MAX_ROWS
from python_core_group_admin import STYLE
from python_core_issue_columns import _tracker_choices
from python_core_issue_list import _select
from python_core_issue_policy import version_issue_tracker
from python_core_issues import _marks, descendant_estimates, done_ratio, project_access, version_progress
from python_core_locale import anonymous_locale, caller_language, format_date, language_settings
from python_core_membership_writes import bounded_rows
from python_core_projects import VERSION_SHARING, InvalidProjectQuery
from python_core_role_admin import _check
from python_core_time_html import _hidden
from python_core_release_content import release_page
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start
from python_core_writes import unique_fields

GROUPS = {"tracker": "Tracker", "status": "Status", "priority": "Priority",
          "author": "Author", "assigned_to": "Assignee", "category": "Category"}
CSS = STYLE + """
.release{border:1px solid #d6e2ed;border-radius:.8rem;padding:1.1rem;margin:1rem 0;overflow-wrap:anywhere}
.release h2,.release p{margin:.35rem 0}.release progress{width:100%;height:.9rem;accent-color:#126b61}
.release li{padding:.45rem 0}.release ul{padding-left:1.3rem}.release del{color:#52647a}
.release .metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(14rem,100%),1fr));gap:.5rem 1rem}
.metrics label{display:block;color:#314c61;font-size:.92rem}.metrics .closed{accent-color:#355b96}
.release .counts,.release .by-project{display:flex;flex-wrap:wrap;gap:.4rem 1rem;margin:.5rem 0}
.release .entry progress{width:7rem;max-width:100%}.release .by-project a{font-size:.9rem}
.release small{font-variant-numeric:tabular-nums}.late{color:#97291f;font-weight:bold}
.options label.check{display:flex;flex-flow:row;align-items:center;gap:.55rem}.options{display:flex;gap:.6rem 1rem;align-items:center;flex-wrap:wrap}.release .entry div{min-width:0}
.release .entry span{font-size:.9rem}.release .wiki{border-left:.22rem solid #87b9af;padding-left:1rem;margin-bottom:1rem}
.release .wiki :is(img,pre,table){max-width:100%;overflow:auto}.release .wiki table{display:block}
.release .wiki :is(h1,h2){font-size:1.15rem}.release-files h3{font-size:1rem}.release dt{font-weight:bold}.release dd{margin:0 0 .6rem}
"""


def versions(db, pid, owners, descendants=False):
    # The sharing rule is also used by the API. Do not expose a hidden owning project here.
    scope = VERSION_SHARING
    if descendants:
        scope = " AND ((owner.lft > target.lft AND owner.rgt < target.rgt) OR (TRUE " + scope + "))"
    return bounded_rows(db, f"""
        SELECT v.*,owner.name AS owner_name FROM versions v JOIN projects owner ON owner.id=v.project_id
        JOIN projects target ON target.id=? WHERE owner.id IN ({_marks(owners)})
    """ + scope + " ORDER BY v.effective_date IS NULL,v.effective_date,v.name,v.id", (pid, *owners), MAX_ROWS)


def _issues(db, access, ids, *, detail=False):
    condition, args = access.visible()
    order = "" if detail else "p.lft,"
    rows = bounded_rows(db, f"""
        SELECT i.id,i.fixed_version_id,i.project_id,p.name AS project_name,i.tracker_id,i.subject,i.estimated_hours,i.done_ratio,i.done_ratio AS stored_ratio,
               i.lft,i.rgt,s.default_done_ratio,i.author_id,i.assigned_to_id,s.is_closed,s.name AS status,k.name AS tracker,
               e.name AS priority,c.name AS category,i.status_id,i.priority_id,i.category_id
        FROM issues i JOIN projects p ON p.id=i.project_id JOIN trackers k ON k.id=i.tracker_id
        JOIN issue_statuses s ON s.id=i.status_id LEFT JOIN enumerations e ON e.id=i.priority_id
        LEFT JOIN issue_categories c ON c.id=i.category_id AND c.project_id=i.project_id
        WHERE i.fixed_version_id IN ({_marks(ids)}) AND {condition}
        ORDER BY {order}k.position,i.id
    """, (*ids, *args))
    settings = dict(db.execute("SELECT name,value FROM settings WHERE name='issue_done_ratio'"))
    estimates = descendant_estimates(db, rows, access)
    grouped = defaultdict(list)
    for row in rows:
        issue = dict(row, weight=estimates.get(row["id"], row["estimated_hours"]), done_ratio=done_ratio(row, settings))
        grouped[row["fixed_version_id"]].append(issue)
    return grouped


def _issue_link(vid, label, status="*", *, pid=None, filters=None):
    base = f"/projects/{pid}/issues" if pid else "/issues"
    params = {"fixed_version_id": vid, "status_id": status}
    if pid:
        params["subproject_id"] = "!*"
    params.update(filters or {})
    return f'<a href="{base}?{escape(urlencode(params, doseq=True))}">{escape(label)}</a>'


def _summary(version, rows, today, enabled):
    closed, complete = version_progress(rows)
    percent = int(complete + .5)
    count = sum(not r["is_closed"] for r in rows)
    due = version["effective_date"]
    date = f'Due {escape(due[:10])}' if due else "No due date"
    if due and due[:10] < today and count:
        date = f'<span class="late">Overdue · {escape(due[:10])}</span>'
    header = (f'<small>{escape(version["status"].capitalize())} · {date}</small>'
              f'<p>{escape(version["description"] or "")}</p>')
    if not rows:
        return header + '<p>No visible issues.</p>'
    counts = []
    for value, label, status in ((len(rows), "total", "*"), (count, "open", "open"),
                                 (len(rows) - count, "closed", "closed")):
        title = f"{value} {label}"
        counts.append(_issue_link(version["id"], title, status) if enabled and value else f"<span>{title}</span>")
    return (header + '<div class="metrics">'
            f'<label>{percent}% complete<progress max="100" value="{complete:g}"></progress></label>'
            f'<label>{int(closed + .5)}% closed by weight'
            f'<progress class="closed" max="100" value="{closed:g}"></progress></label></div>'
            f'<div class="counts">{"".join(counts)}</div>')


def _links(rows, enabled):
    items = []
    for row in rows:
        name = f'{escape(row["tracker"])} #{row["id"]}'
        if enabled:
            name = f'<a href="/issues/{row["id"]}">{name}</a>'
        link = f'{name} {escape(row["subject"])}'
        if row["is_closed"]:
            link = f"<del>{link}</del>"
        items.append(f'<li>{link} <small>{escape(row["status"])}</small></li>')
    return "<ul>" + "".join(items) + "</ul>" if items else ""


def _filters(db, pid, query):
    if len(query) > 8192:
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl(query.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          errors="strict", max_num_fields=MAX_ROWS + 4)
    except ValueError as exc:
        raise InvalidProjectQuery from exc
    params = unique_fields([(k, v) for k, v in pairs if k != "tracker_ids[]"])
    ids = [v for k, v in pairs if k == "tracker_ids[]"]
    if params.keys() - {"tracker_ids", "completed", "with_subprojects"} or (ids and "tracker_ids" in params):
        raise InvalidProjectQuery
    trackers = bounded_rows(db, """
        SELECT t.id,t.name,t.is_in_roadmap FROM trackers t JOIN projects_trackers pt ON pt.tracker_id=t.id
        WHERE pt.project_id=? ORDER BY t.position,t.id
    """, (pid,), MAX_ROWS)
    if "tracker_ids" in params:
        ids = params["tracker_ids"].split("/")
    selected = set(ids) if ids else {str(tid) for tid, _, default in trackers if default}
    if selected - {str(tid) for tid, _, _ in trackers} - {""}:
        raise InvalidProjectQuery
    default = db.execute("SELECT value FROM settings WHERE name='display_subprojects_issues'").fetchone()
    subs = params.get("with_subprojects", default[0] if default else "1")
    if subs not in ("0", "1"):
        raise InvalidProjectQuery
    return trackers, selected, subs, "completed" in params


def roadmap(db, caller, project, query, today, manage, content, language, session=None):
    pid = project["id"]
    trackers, selected, subs, completed = _filters(db, pid, query)
    access = project_access(db, caller=caller)
    projects = {pid}
    if subs == "1":
        projects.update(row[0] for row in bounded_rows(db, f"""
            SELECT p.id FROM projects p JOIN projects parent ON parent.id=?
            WHERE p.lft>parent.lft AND p.rgt<parent.rgt AND p.id IN ({_marks(access.trackers)})
        """, (pid, *access.trackers), MAX_ROWS))
    entries = versions(db, pid, access.trackers, subs == "1")
    grouped = _issues(db, access, [v["id"] for v in entries])
    base = f'/projects/{project["identifier"]}'
    parts = [_start("Roadmap", CSS)]
    if session:
        parts.extend([session.workspace_nav(), f'<a href="{base}">Overview</a>'])
    parts.append(f'<small>{escape(project["name"])}</small><header><h1>Roadmap</h1>')
    if manage:
        parts.append(f'<a href="{base}/settings/versions">Manage versions</a>')
    parts.extend(['</header><form class="filters" method="get"><div class="options">', _hidden("tracker_ids[]", "")])
    for tid, label, _ in trackers:
        parts.append(_check("tracker_ids[]", str(tid), label, str(tid) in selected))
    parts.extend(['</div><div class="options">', _select("with_subprojects", "Projects",
                  {"0": "This project", "1": "Include subprojects"}, subs),
                  _check("completed", "1", "Show completed", completed), '<button>Apply</button></div></form>'])
    past = []
    shown = {}
    for version in entries:
        vid = version["id"]
        rows = grouped[vid]
        links = [r for r in rows if r["project_id"] in projects and str(r["tracker_id"]) in selected]
        if version["project_id"] not in projects and not links:
            continue
        prefix = version["owner_name"] + " / " if version["project_id"] != pid else ""
        title = f'<a href="/versions/{vid}">{escape(prefix + version["name"])}</a>'
        due = version["effective_date"]
        if not completed and (version["status"] == "closed" or
                              (due and due[:10] < today and all(r["is_closed"] for r in rows))):
            past.append(f'<li>{title}</li>')
            continue
        shown[vid] = version
        parts.extend([f'<section class="release" id="version-{vid}"><h2>{title}</h2>', _summary(version, rows, today, content.issues), vid,
                      _links(links, content.issues), "</section>"])
    if past:
        parts.extend(["<details><summary>Completed versions</summary><ul>", *reversed(past), "</ul></details>"])
    if not shown and not past:
        parts.append("<p>No versions match these filters.</p>")
    return release_page(db, caller, access, shown, parts, content, language)


def _group_links(vid, items, group, key):
    # Shared versions can cross project trees. Keep principal filters project-local.
    projects = defaultdict(int)
    for row in items:
        projects[row["project_id"], row["project_name"]] += 1
    filters = {group + "_id": key if key is not None else "!*"}
    links = [_issue_link(vid, f"{name} (#{pid}) · {total}", pid=pid, filters=filters)
             for (pid, name), total in projects.items()]
    return f'<div class="by-project">{"".join(links)}</div>'


def _groups(db, rows, access, group, language, vid, enabled):
    counts = defaultdict(list)
    for row in rows:
        counts[row[group + "_id"]].append(row)
    people = group in ("author", "assigned_to")
    names = access.resolve_names(db, {}, language)({k for k in counts if k}) if people else {}
    result = []
    for key, items in sorted(counts.items(), key=lambda item: item[0] is None):
        name = names.get(key, {}).get("name") if people else items[0][group]
        count = sum(not r["is_closed"] for r in items)
        links = _group_links(vid, items, group, key) if enabled else ""
        closed = len(items) - count
        result.append(f'<div class="entry"><div>{escape(name or "None")}{links}</div>'
                      f'<span>{count} open · {closed} closed · {len(items)} total</span>'
                      f'<progress max="{len(items)}" value="{closed}" aria-label="Closed issues"></progress></div>')
    return "".join(result)


def detail(db, caller, project, vid, group, today, language, *, text, manage, content, session=None):
    if group not in GROUPS:
        raise InvalidProjectQuery
    pid = project["id"]
    access = project_access(db, caller=caller)
    rows = _issues(db, access, [vid], detail=True)[vid]
    version = db.execute("SELECT * FROM versions WHERE id=?", (vid,)).fetchone()
    if text:
        due = version["effective_date"]
        if due:
            locale = anonymous_locale(caller_language(db, caller.uid, language_settings(db)), language)
            due = format_date(db, locale, due)
        lines = [f'# {version["name"]}', due, version["description"],
                 "".join(f'* {r["tracker"]} #{r["id"]}: {r["subject"]}\n' for r in rows)]
        data = "\n\n".join(s for s in lines if s is not None).encode()
        if len(data) > MAX_OUTPUT:
            raise ValueError("Excessive version export")
        filename = version["name"].replace("/", "_").replace("\\", "_") + ".txt"
        return WikiDocument(data, "txt", filename)
    parts = [_start(version["name"], CSS), session.workspace_nav() if session else "",
             f'<nav><a href="/projects/{project["identifier"]}/roadmap">Roadmap</a>',
             f'<a href="/versions/{vid}.txt">Export text</a>']
    if manage:
        parts.append(f'<a href="/versions/{vid}/edit">Edit version</a>')
    if content.issues and content.create_issues and project["status"] == 1 and version["status"] == "open":
        tracker = version_issue_tracker(db, access, pid)
        if tracker:
            query = urlencode({"issue[tracker_id]": tracker, "issue[fixed_version_id]": vid})
            parts.append(f'<a href="/projects/{pid}/issues/new?{escape(query)}">New issue</a>')
    parts.extend([f'</nav><section class="release"><h1>{escape(version["name"])}</h1>',
                  _summary(version, rows, today, content.issues), vid])
    estimate = sum(row["estimated_hours"] or 0 for row in rows)
    if estimate or pid in access.show_hours:
        remaining = sum((r["estimated_hours"] or 0) * (100 - (r["stored_ratio"] or 0)) / 100 for r in rows)
        estimated, left = f"{estimate:g} h estimated", f"{remaining:g} h remaining"
        if content.issues and "estimated_hours" not in _tracker_choices(db, access, None)[2]:
            columns = ["project", "tracker", "status", "subject", "estimated_hours", "estimated_remaining_hours"]
            estimated = _issue_link(vid, estimated, filters={"c[]": columns})
            left = _issue_link(vid, left, filters={"c[]": columns})
        parts.append(f'<p>{estimated} · {left}</p>')
    if pid in access.time_projects:
        condition, args = access.time_scope()
        ids = [row["id"] for row in rows]
        spent = db.execute(f"""
            SELECT coalesce(sum(t.hours),0.0) FROM time_entries t
            JOIN users u ON u.id=t.user_id AND u.type IN ('User','AnonymousUser')
            JOIN issues i ON i.id=t.issue_id AND i.project_id=t.project_id
            WHERE t.issue_id IN ({_marks(ids)}) AND {condition}
        """, (*ids, *args)).fetchone()[0]
        label = f"{spent:g} h spent"
        if content.time_entries:
            label = f'<a href="/time_entries?issue.fixed_version_id={vid}">{label}</a>'
        parts.append(f'<p>{label}</p>')
    parts.extend([f'<form class="options" action="/versions/{vid}" method="get">',
                  _select("status_by", "Group by", GROUPS, group), '<button>Group</button></form>',
                  _groups(db, rows, access, group, language, vid, content.issues), "<h2>Related issues</h2>",
                  _links(rows, content.issues), "</section>"])
    return release_page(db, caller, access, {vid: version}, parts, content, language)
