# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated actions for a visible selection on the standalone issue list."""

import re
import secrets
from html import escape
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from python_catalog import WriteOperation
from python_core_issue_bulk_form import LABELS, STYLE, bulk_action, edit_controls, shared_fields, token_input
from python_core_issue_deletion import selected_ids, selection
from python_core_issue_form import controls, destination_choices
from python_core_issue_moves import allowed, editable
from python_core_issue_policy import CORE_FIELDS, workflow
from python_core_issue_updates import visible_source
from python_core_issues import editor_snapshot
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_time_policy import default_activity
from python_core_watchers import eligible_watcher, insert_watcher
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start
from python_core_writes import WriteResponse, check_form_request, identifier
from python_tracker_xml_route import _text

MENU_SCRIPT = Path(__file__).with_suffix(".js")
MENU_STYLE = """
.open-menu{display:inline-block;padding:.25rem .5rem;text-decoration:none;font-weight:bold}
:is(#issue-dialog,#time-dialog){width:min(31rem,90vw);max-height:85dvh;box-sizing:border-box;border:1px solid #ccd9e5;
 border-radius:1rem;padding:1rem;color:#17344f;box-shadow:0 1rem 4rem #10253933}
:is(#issue-dialog,#time-dialog)::backdrop{background:#10253966}
:is(#issue-dialog,#time-dialog)>button{float:right;background:#e8f0f7;color:#17344f}
:is(#issue-actions,#time-actions){overflow-wrap:anywhere}:is(#issue-actions,#time-actions) h2{margin:.25rem 0 .8rem;font-size:1.25rem}
:is(#issue-actions,#time-actions) nav,:is(#issue-actions,#time-actions) form,.menu-link{display:flex;gap:.5rem;flex-wrap:wrap;
 align-items:center;border:none;padding:0;margin:.75rem 0}
:is(#issue-actions,#time-actions) nav a,:is(#issue-actions,#time-actions) button{background:#e8f0f7;color:#16486a;text-decoration:none;
 font-weight:600;padding:.55rem .8rem;border-radius:.5rem;border:0;cursor:pointer}
:is(#issue-actions,#time-actions) nav a:hover,:is(#issue-actions,#time-actions) button:hover,:is(#issue-actions,#time-actions) [aria-current=true]{background:#135e58;color:white}
:is(#issue-actions,#time-actions) .delete{color:#97231e;background:#fff0ee}
:is(#issue-actions,#time-actions) details{width:100%;box-sizing:border-box;padding:.55rem .75rem;
 border:1px solid #d6e0ea;border-radius:.5rem}
:is(#issue-actions,#time-actions) summary{font-weight:600;cursor:pointer}
:is(#issue-actions,#time-actions) details button{margin:.4rem .25rem 0 0}
:is(#issue-actions,#time-actions) input,:is(#issue-actions,#time-actions) select{max-width:100%;box-sizing:border-box}
:is(#issue-actions,#time-actions) .menu-link input{flex:1;min-width:7rem}:is(#issue-actions,#time-actions) output{display:block}
"""
LIST = re.compile(r"(?:/projects/[a-zA-Z0-9_-]{1,100})?/issues(?:/gantt|/calendar)?")


def _watch_action(ids, action):
    return "/issues/context_menu/watchers:" + action + ":" + ",".join(map(str, sorted(ids)))


def _parse(raw, watching, session):
    if len(raw) > 8192:
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=300, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    columns = [v for k, v in pairs if k == "c[]"]
    if len(set(columns)) != len(columns) or any(not re.fullmatch("[a-z][a-z0-9_]{0,63}", v) for v in columns):
        raise InvalidProjectQuery
    params = selection([(k, v) for k, v in pairs if k != "c[]"])
    if "ids" not in params:
        raise ProjectNotFound
    ids = selected_ids(params)
    if watching:
        action = params.get("action")
        token = params.pop("authenticity_token", "") if session else None
        if columns or action not in ("watch", "unwatch", "add") or set(params) != (
                {"action", "user_id"} if action == "add" else {"action"}):
            raise InvalidProjectQuery
        if session:
            session.check_form_token(_watch_action(ids, action), token)
    elif params.keys() - {"back_url"}:
        raise InvalidProjectQuery
    return ids, params, columns


def _may_add(sources):
    return all(access.permits(p["id"], "add_issue_watchers") for p, access, _ in sources)


def _change(db, caller, sources, params, session):
    action = params["action"]
    uid = caller.user["id"]
    permission = "delete_issue_watchers" if action == "unwatch" else "add_issue_watchers"
    if not caller.permits_scope(permission) or any(p["status"] != 1 for p, _, _ in sources):
        raise ProjectUnavailable
    if action == "add":
        uid = identifier(params["user_id"])
        if not _may_add(sources) or not all(eligible_watcher(db, i["id"], caller, uid) for _, _, i in sources):
            raise ProjectUnavailable
    for _, _, issue in sources:
        if action == "unwatch":
            db.execute("DELETE FROM watchers WHERE watchable_type='Issue' AND watchable_id=? AND user_id=?",
                       (issue["id"], uid))
        else:
            insert_watcher(db, issue["id"], uid)
    return WriteResponse(302 if session else 303, location=b"/issues")


def _watchers(db, caller, sources, hidden, session):
    marks = ",".join("?" for _ in sources)
    watching = db.execute(f"""
        SELECT 1 FROM watchers WHERE watchable_type='Issue' AND user_id=? AND watchable_id IN ({marks}) LIMIT 1
    """, (caller.user["id"], *(i["id"] for _, _, i in sources))).fetchone()
    ids = [row["id"] for _, _, row in sources]

    def start(action):
        token = token_input(session, _watch_action(ids, action))
        return f'<form action="/issues/context_menu/watchers" method="post">{hidden}{token}'

    parts = []
    if caller.permits_scope("delete_issue_watchers" if watching else "add_issue_watchers"):
        action = "unwatch" if watching else "watch"
        parts.append(f'{start(action)}<button name="action" value="{action}">{action.title()}</button></form>')
    if _may_add(sources):
        parts.append(f'<details><summary>Add watcher</summary>{start("add")}'
                     '<label>User ID <input name="user_id" inputmode="numeric" required pattern="[1-9][0-9]*"></label>'
                     '<button name="action" value="add">Add watcher</button></form></details>')
    return "".join(parts)


def choice_buttons(field, label, choices, current):
    parts = [f"<details><summary>{escape(label)}</summary>"]
    for key, name in choices.items():
        selected = ' aria-current="true" disabled' if str(key) == current else ""
        parts.append(f'<button name="{field}" value="{escape(str(key))}"{selected}>{escape(name)}</button>')
    return "".join(parts) + "</details>"


def _quick(db, sources, hidden, trackers, session):
    # Intersect as we go so large choice lists are not retained for every issue.
    required, current = set(), {}
    single = len(sources) == 1

    def options():
        for fields, definitions in edit_controls(db, sources, {}, menu_trackers=trackers):
            for fid, (_, _, values, mandatory) in definitions.items():
                if mandatory:
                    required.add(fid)
                if single:
                    current[fid] = values[0] if values else "__none__"
            yield fields, definitions

    fields, custom = shared_fields(options())
    _, access, issue = sources[0]
    parts = []
    for name in ("status_id", "tracker_id", "priority_id", "fixed_version_id",
                 "assigned_to_id", "category_id", "done_ratio"):
        if name not in fields:
            continue
        choices = fields[name]
        if name == "done_ratio":
            row = db.execute("SELECT value FROM settings WHERE name='issue_done_ratio_interval'").fetchone()
            step = int(row[0]) if row and re.fullmatch("[1-9][0-9]?|100", row[0] or "") else 10
            choices = {n: f"{n}%" for n in range(0, 101, step)}
        elif name == "priority_id":
            choices = dict(reversed(choices.items()))
        elif choices and name in ("assigned_to_id", "category_id", "fixed_version_id"):
            if name == "assigned_to_id" and access.uid in choices:
                choices = {access.uid: "Me · " + choices[access.uid],
                           **{k: v for k, v in choices.items() if k != access.uid}}
            choices = {**choices, "none": "Nobody" if name == "assigned_to_id" else "None"}
        if choices:
            selected = str(issue[name]) if issue[name] is not None else "none"
            label = "Tracker" if name == "tracker_id" else LABELS[name]
            parts.append(choice_buttons(f"issue[{name}]", label, choices, selected if single else None))
    for fid, (field, choices) in custom.items():
        if not choices or field["multiple"]:
            continue
        options_by_value = {k: v for k, v in choices.items() if k and k != "__none__"}
        if fid not in required:
            options_by_value["__none__"] = "None"
        parts.append(choice_buttons(f"issue[custom_field_values][{fid}]", _text(field["name"], required=True),
                              options_by_value, current.get(fid)))
    if not parts:
        return ""
    versions = {row["id"]: row["lock_version"] for _, _, row in sources}
    locks = [token_input(session, bulk_action(versions, False, True))]
    for _, _, row in sources:
        version = row["lock_version"]
        if type(version) is not int or version < 0:
            raise ValueError("Invalid issue lock version")
        locks.append(f'<input type="hidden" name="lock_versions[{row["id"]}]" value="{version}">')
    return (f'<form method="post" action="/issues/bulk_update">{hidden}{"".join(locks)}'
            f'{"".join(parts)}</form>')


def _time(db, access, issue, session):
    if issue["was_closed"] and db.execute(
            "SELECT 1 FROM settings WHERE name='timelog_accept_closed_issues' AND value='0'").fetchone():
        return ""
    choices = controls(db, access, issue, False, True, requested=()).get("time_entry")
    if not choices:
        return ""
    if session:
        return f'<a href="/issues/{issue["id"]}/time_entries/new">Log time</a>'
    default = default_activity(db, issue["project_id"], access.uid)
    options = "".join(f'<option value="{key}"{" selected" if key == default else ""}>{escape(name)}</option>'
                      for key, name in choices.items())
    return (f'<details><summary>Log time</summary><form method="post" data-log-time '
            f'action="/issues/{issue["id"]}/time_entries.json">'
            f'<label>Activity<select name="time_entry[activity_id]">{options}</select></label>'
            '<label>Hours<input name="time_entry[hours]" required placeholder="1h 30m"></label>'
            '<label>Comment<input name="time_entry[comments]" maxlength="255"></label>'
            '<button>Log time</button><output aria-live="polite"></output></form></details>')


def _subtask(db, access, issue, base, trackers):
    pid = issue["project_id"]
    if issue["was_closed"] or not access.permits(pid, "manage_subtasks"):
        return ""
    for tid in sorted(trackers, key=lambda key: key != issue["tracker_id"]):
        errors = []
        tracker, status, rules, _ = workflow(db, access, pid, {"tracker_id": tid}, errors)
        if (errors or not status or rules.get("parent_issue_id") == "readonly"
                or (tracker["fields_bits"] or 0) & (1 << CORE_FIELDS.index("parent_issue_id"))):
            continue
        query = urlencode({"issue[parent_issue_id]": issue["id"], "issue[tracker_id]": tid})
        return f'<a href="{base}/new?{escape(query)}">Add subtask</a>'
    return ""


def _render(db, caller, sources, ids, host, columns, back, session, *, can_edit, can_delete, can_create, can_log, can_watch):
    project, access, issue = sources[0]
    pid = project["id"]
    single = len(ids) == 1
    active = all(p["status"] == 1 for p, _, _ in sources)
    same = all(p["id"] == pid for p, _, _ in sources)
    key = project["identifier"]
    if not re.fullmatch("[a-zA-Z0-9_-]{1,100}", key or "") or key.isdigit():
        key = str(pid)
    base = f"/projects/{key}/issues" if same else "/issues"
    query = escape(urlencode({"ids[]": ids}, doseq=True))
    hidden = "".join(f'<input type="hidden" name="ids[]" value="{iid}">' for iid in ids)
    title = f'#{ids[0]} · {escape(_text(issue["subject"], required=True))}' if single else f"{len(ids)} issues"
    parts = [_start("Issue actions", STYLE + MENU_STYLE), session.workspace_nav() if session else "",
             '<a href="/issues">Issues</a>',
             f'<section id="issue-actions" aria-label="Issue actions"><h2>{title}</h2><nav>']
    edit = active and can_edit and all(editable(a, i) for _, a, i in sources)
    projects, trackers = {}, {}
    if active and (can_create or edit and caller.permits_scope("add_issues")):
        projects, trackers, _ = destination_choices(db, caller)
    if edit:
        link = f"/issues/{ids[0]}/edit" if single else f"/issues/bulk_edit?{query}"
        parts.append(f'<a href="{link}">{"Edit" if single else "Bulk edit"}</a>')
    if active and can_create and projects and all(a.permits(p["id"], "copy_issues") for p, a, _ in sources):
        link = f"{base}/{ids[0]}/copy" if single and pid in projects else f"/issues/bulk_edit?{query}&amp;copy=1"
        parts.append(f'<a href="{link}">Copy</a>')
    if single:
        target = f"/issues/{ids[0]}"
        if active and can_create:
            parts.append(_subtask(db, access, issue, base, trackers.get(pid, {})))
    else:
        target = base + "?" + urlencode({"set_filter": 1, "status_id": "*", "issue_id": ",".join(map(str, ids))})
        href = target + ("&" + urlencode({"c[]": columns}, doseq=True) if columns else "")
        parts.append(f'<a href="{escape(href)}">Filter</a>')
    if (active and can_delete and LIST.fullmatch(back.partition("?")[0])
            and all(allowed(a, i, "delete_issues") for _, a, i in sources)):
        parts.append(f'<a class="delete" href="/issues/bulk_delete?{query}">Delete…</a>')
    absolute = escape("https://" + host.decode("ascii") + target)
    parts.append(f'</nav><div class="menu-link"><input aria-label="Issue URL" readonly value="{absolute}">'
                 '<button type="button" data-copy-url>Copy link</button></div>')
    if active and can_watch:
        parts.append(_watchers(db, caller, sources, hidden, session))
    if active and single and can_log:
        parts.append(_time(db, access, issue, session))
    if edit:
        parts.append(_quick(db, sources, hidden, trackers, session))
    nonce = secrets.token_urlsafe(24)
    parts.append(f'</section><script nonce="{nonce}">{MENU_SCRIPT.read_text(encoding="utf-8")}</script>'
                 '</main></body></html>')
    content = "".join(parts).encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive issue menu output")
    policy = FORM_POLICY + f"; connect-src 'self'; script-src 'nonce-{nonce}'".encode()
    return WikiDocument(content, "html", None, policy)


def context_menu(path, method, credential, query, headers, body, *, host, watching, session=None, **modes):
    if method == "POST":
        check_form_request(headers, host)
        if query:
            raise InvalidProjectQuery
    ids, params, columns = _parse(body if method == "POST" else query, watching, session)
    operation = None
    if watching:
        operation = WriteOperation.REMOVE_WATCHER if params["action"] == "unwatch" else WriteOperation.ADD_WATCHER
    with editor_snapshot(path, credential, session, operation) as (db, caller):
        sources = [visible_source(db, caller, iid) for iid in ids]
        if watching:
            return _change(db, caller, sources, params, session)
        return _render(db, caller, sources, ids, host, columns, params.get("back_url", ""), session, **modes)
