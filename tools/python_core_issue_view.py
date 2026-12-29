# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated, read-only destination for issue links."""

import json
import re
from functools import partial
from html import escape

import python_core_issue_atom as atom
from python_catalog import MAX_BODY, MAX_ROWS
from python_core_attachments import encoded_filename
from python_core_browser_relations import relation_panel
from python_core_browser_watchers import watcher_panel
from python_core_downloads import CSP
from python_core_issue_columns import related_table
from python_core_issue_file_display import IssueFile, display_fields
from python_core_issue_form import can_edit
from python_core_issue_history import _changes, _status_names
from python_core_issue_includes import _rows
from python_core_issue_moves import allowed
from python_core_issue_updates import issue_source
from python_core_issues import project_access, read_issues
from python_core_journal_editor import can_edit_note
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_row
from python_core_reactions import REACTION_STYLE, prepare_reactions
from python_core_resources import project_wiki, resource_permissions
from python_core_time_writes import _loggable
from python_core_wiki_attachments import image_index, prepare_images
from python_core_wiki_export import WikiDocument, _render, wiki_format
from python_core_wiki_issues import resolve_issues
from python_core_wiki_links import resolve_links
from python_core_wiki_recent import resolve_recent
from python_core_wiki_render import MAX_OUTPUT, _start
from python_tracker_xml_route import _text

ISSUE_VIEW_PATH = re.compile(r"/issues/(?P<id>[0-9]{1,19})(?:\.(?P<format>html|atom|pdf))?")
STYLE = REACTION_STYLE + """
nav{display:flex;gap:1rem;flex-wrap:wrap;margin-bottom:.75rem;font-weight:600}
header{border-bottom:1px solid #cedbe7;padding-bottom:1rem}
.next-prev-links{align-items:center;gap:.5rem;font-variant-numeric:tabular-nums}
.next-prev-links a,.next-prev-links [aria-disabled]{display:inline-block;padding:.55rem .7rem;border-radius:.5rem}
.next-prev-links a{background:#e8f4f4}.next-prev-links [aria-disabled]{color:#586a78}
.next-prev-links a:focus-visible{outline:3px solid #12675c}
header p{margin:.35rem 0;color:#425b70;font-weight:600}h1{margin:.5rem 0 1rem}
dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(12rem,100%),1fr));gap:1rem;
padding:1rem 1.25rem;background:#f1f6fa;border-radius:.6rem}
dt{font-size:.875rem;color:#425b70}dd{margin:0;font-weight:600;overflow-wrap:anywhere}
header .reaction{margin-left:.5rem}
.related{overflow:auto;margin-top:.75rem}.related table{width:100%;border-collapse:collapse}
.related :is(th,td){padding:.6rem;text-align:left;border-bottom:1px solid #dce4ed}
.related thead{background:#f1f6fa}.related th[scope=row]{min-width:14rem;overflow-wrap:anywhere}
progress{vertical-align:middle;max-width:55%;margin-right:.6rem;accent-color:#12675c}
.wiki{display:flow-root;overflow-x:auto}.wiki h1{font-size:1.4rem}.wiki h2{font-size:1.2rem}
section{margin-top:2rem}article{margin:0;padding:1rem}
article:target{border-left:4px solid #d18e21}article:has(:target){background:#fff4cd}
article time{display:block;font-size:.875rem;font-variant-numeric:tabular-nums}
.journal-link{float:right;margin-left:1rem;font-weight:600}
.changes{margin:.5rem 0;padding-left:1.25rem}.changes del{color:#814236}.changes ins{color:#116352}
.private{display:inline-block;color:#713b15;background:#fff1d9;padding:0 .5rem;border-radius:.4rem}
"""


def _fields(issue):
    for key, label in (("status", "Status"), ("priority", "Priority"), ("assigned_to", "Assignee"),
                       ("author", "Author"), ("category", "Category"), ("fixed_version", "Target version")):
        if key in issue:
            yield label, issue[key]["name"]
    for key, label in (("start_date", "Start date"), ("due_date", "Due date"), ("estimated_hours", "Estimated hours"),
                       ("spent_hours", "Spent hours"), ("updated_on", "Updated")):
        if issue.get(key) is not None:
            yield label, str(issue[key])


def _history(issue, statuses, fragments, file_labels):
    journals = issue["journals"]
    if not journals:
        return ""
    fields = {str(field["id"]): field["name"] for field in issue.get("custom_fields", [])}
    parts = ['<section id="history"><h2>History</h2>']
    for entry in journals:
        index = entry["note_index"]
        author = escape(entry.get("user", {}).get("name", "Anonymous"))
        stamp = escape(entry["created_on"])
        date = stamp.replace("T", " ").replace("Z", " UTC")
        parts.append(f'<article id="change-{entry["id"]}"><div class="note" id="note-{index}">'
                     f'<a class="journal-link" href="#note-{index}">#{index}</a>'
                     f'<b>{author}</b>')
        if entry["private_notes"]:
            parts.append(' <span class="private">Private</span>')
        parts.append(f'<time datetime="{stamp}">{date}</time>')
        parts.append(entry.get("reaction", ""))
        if entry.get("quotable"):
            parts.append(f'<a href="/issues/{issue["id"]}/quoted?journal_id={entry["id"]}">Quote</a> ')
        if entry.get("editable") and (entry["notes"] or "").strip():
            parts.append(f'<a href="/journals/{entry["id"]}/edit">Edit note</a>')
        if entry.get("updated_by"):
            editor = escape(entry["updated_by"]["name"])
            parts.append(f'<small>Edited by {editor} · {escape(entry["updated_on"] or "")}</small>')
        if entry["details"]:
            parts.append(_changes(entry["details"], fields, statuses, file_labels, entry.get("diff_journal")))
        name = f'journal-{entry["id"]}-notes'
        if name in fragments:
            parts.append(f'<div id="{name}" class="wiki journal-note">{fragments[name]}</div>')
        parts.append("</div></article>")
    return "".join(parts) + "</section>"


def _wiki_context(db, caller, pid, texts, downloads, thumbnails):
    try:
        project = project_row(db, str(pid), caller)
        resource_permissions(db, project, "wiki", caller)
        wiki = project_wiki(db, project)
    except (ProjectNotFound, ProjectUnavailable):
        return {}, {}, {}
    links, includes = resolve_links(db, caller, project, wiki, ((None, text) for text in texts))
    if downloads and includes:
        prepare_images(db, {}, includes, storage=None, thumbnails=thumbnails)
    sources = [*texts, *(page["text"] for page in includes.values())]
    return links, includes, resolve_recent(db, caller, project, sources)


def _prepare(db, caller, issue, language, *, access, relation_mode, watcher_mode, reaction_mode, journal_edits, browser, query,
             navigation, session, wiki_enabled, wiki_downloads, thumbnails, downloads, editor_enabled, creation_enabled, time_enabled,
             time_writable, repository_enabled):
    pid = issue["project"]["id"]
    if journal_edits and db.execute("SELECT 1 FROM projects WHERE id=? AND status=1", (pid,)).fetchone():
        for entry in issue["journals"]:
            entry["editable"] = can_edit_note(access, pid, entry.get("user", {}).get("id"))
    if browser and reaction_mode != "off":
        prepare_reactions(db, caller, issue, reaction_mode)
    if watcher_mode != "off":
        issue["watcher_panel"] = watcher_panel(db, access, issue, watcher_mode, query)
    related_files = thumbnails if downloads else None
    if issue.get("children"):
        links = [(child["id"], f'<a href="/issues/{child["id"]}">#{child["id"]} {escape(child["subject"])}</a>')
                 for child in issue["children"]]
        issue["subtasks"] = related_table(db, access, links, language, related_files)
    if relation_mode != "off":
        issue["relation_panel"] = relation_panel(db, access, issue["id"], relation_mode, language, related_files)
    if repository_enabled:
        from python_core_repositories import issue_revisions
        issue["revisions"] = issue_revisions(db, caller, issue["id"])
    if navigation:
        issue["neighbors"], issue["commit_navigation"] = navigation.prepare(db, access, session, issue["id"], language)
    quote = False
    if editor_enabled:
        try:
            _, access, row = issue_source(db, caller, issue["id"])
            editor_enabled = can_edit(access, row)
            quote = editor_enabled and allowed(access, row, "add_issue_notes")
        except ProjectUnavailable:
            editor_enabled = False
    if browser:
        if issue.get("attachments"):
            preview = db.execute("SELECT value FROM settings WHERE name='thumbnails_enabled'").fetchone()
            issue["previews"] = not preview or preview[0] == "1"
        private = quote and access.permits(pid, "set_notes_private")
        issue["quote_description"] = quote
        for entry in issue["journals"]:
            entry["diff_journal"] = entry["id"]
            entry["quotable"] = quote and (not entry["private_notes"] or private) and bool((entry["notes"] or "").strip())
    statuses = _status_names(db, issue["journals"])
    blocks = {}
    history_size = 0
    if (issue["description"] or "").strip():
        blocks["issue_description_wiki"] = issue["description"]
    for entry in issue["journals"]:
        for change in entry["details"]:
            if "detail_id" in change:
                history_size += sum(len((change[key] or "").encode()) for key in ("old_value", "new_value"))
        if (entry["notes"] or "").strip():
            blocks[f'journal-{entry["id"]}-notes'] = entry["notes"]
    payload = issue_markup(db, caller, issue["project"]["id"], blocks, issue.get("attachments", []),
                           language, wiki_enabled, wiki_downloads, thumbnails, history_size)
    iid = issue["id"]
    actions = [(f"/projects/{pid}/issues", "Issues"), (f"/issues/{iid}.atom", "History Atom"),
               (f"/issues/{iid}.pdf", "PDF")]
    if session and session.git_hosts and access.permits(pid, "view_changesets"):
        row = db.execute("""SELECT identifier FROM projects WHERE id=? AND status=1 AND EXISTS
            (SELECT 1 FROM enabled_modules WHERE project_id=? AND name='repository')""", (pid, pid)).fetchone()
        if row:
            actions.append((f"/projects/{escape(row[0])}/issues/{iid}/git_host_change_requests", "Change requests"))
    if time_enabled:
        access = project_access(db, caller=caller, project_id=pid)
        if pid in access.show_hours:
            actions.append((f"/projects/{pid}/time_entries?issue_id={iid}", "Spent time"))
        if time_writable and _loggable(db, access, pid):
            actions.append((f"/issues/{iid}/time_entries/new", "Log time"))
    if editor_enabled:
        actions.append((f"/issues/{iid}/edit", "Edit"))
    if creation_enabled and db.execute("SELECT 1 FROM projects WHERE id=? AND status=1", (pid,)).fetchone():
        access = project_access(db, caller=caller, project_id=pid)
        trackers = _rows(db, "SELECT tracker_id FROM projects_trackers WHERE project_id=?", (pid,))
        if any(allowed(access, {"project_id": pid, "tracker_id": tid}, "add_issues") for tid, in trackers):
            actions.append((f"/projects/{pid}/issues/new", "New issue"))
            if access.permits(pid, "copy_issues"):
                actions.append((f"/projects/{pid}/issues/{iid}/copy", "Copy"))
    keys = (d["name"] for entry in issue["journals"] for d in entry["details"] if d["property"] == "cf")
    return issue, statuses, payload, actions, display_fields(db, issue, keys)


def issue_markup(db, caller, pid, blocks, files, language, wiki_enabled, wiki_downloads, thumbnails, history_size=0,
                 *, issue_links=True):
    texts = list(blocks.values())
    if history_size + sum(len(text.encode()) for text in texts) > MAX_BODY:
        raise ValueError("Excessive issue text")
    if not blocks:
        return None
    links, includes, recent = {}, {}, {}
    if wiki_enabled and caller.permits_scope("view_wiki_pages"):
        links, includes, recent = _wiki_context(db, caller, pid, texts, wiki_downloads, thumbnails)
        texts.extend(page["text"] for page in includes.values())
    formatting = wiki_format(db)
    return dict(blocks=blocks, formatting=formatting, links=links, includes=includes, recent=recent,
                **markup_files(files, thumbnails),
                issues=resolve_issues(db, caller, texts, language, formatting) if issue_links else {})


def markup_files(files, thumbnails):
    attachments = {}
    for file in files:
        aid, name = file["id"], file["filename"]
        if file.get("staged"):
            path = f"/attachments/download/{aid}"
        else:
            path = (f"/attachments/{aid}" if "thumbnail_url" in file
                    else f"/attachments/download/{aid}/{encoded_filename(name)}")
        attachments[name.casefold()] = dict(name=name, path=path)
    return dict(images=image_index(files, thumbnails), attachments=attachments)


def _summary(issue, statuses, fragments, downloads, actions, custom, thumbnails, *, session, wiki_downloads):
    reference = f'{issue["tracker"]["name"]} #{issue["id"]}'
    subject = escape(issue["subject"])
    badge = " · Private" if issue["is_private"] else ""
    ratio = issue["done_ratio"]
    if type(ratio) is not int or not 0 <= ratio <= 100:
        raise ValueError("Invalid issue progress")
    if session:
        if session.issue_actions:
            actions.append((f'/issues/context_menu?ids%5B%5D={issue["id"]}&amp;back_url=/issues', "Actions"))
        actions.extend(session.navigation())
    links = "".join(f'<a href="{url}">{label}</a>' for url, label in actions)
    nav = f'<nav aria-label="Issue actions">{links}</nav>' if links else ""
    parts = [
        _start(f'{reference} · {issue["subject"]}', STYLE),
        f'<header>{nav}<p>{escape(issue["project"]["name"])} · {escape(reference)}{badge}</p><h1>{subject}</h1>',
        issue.get("neighbors", ""),
        f'<progress aria-label="Progress" max="100" value="{ratio}"></progress>{ratio}% complete',
        issue.get("reaction", ""), "</header><dl>",
    ]
    attrs, file_labels = custom
    for label, value in (*_fields(issue), *attrs):
        content = value.html(thumbnails if downloads else None) if isinstance(value, IssueFile) else escape(value)
        parts.append(f"<div><dt>{escape(label)}</dt><dd>{content}</dd></div>")
    parts.append("</dl>")
    if "issue_description_wiki" in fragments:
        quote = f' <a href="/issues/{issue["id"]}/quoted">Quote</a>' if issue.get("quote_description") else ""
        parts.append(f'<section><h2>Description{quote}</h2><div id="issue_description_wiki" class="wiki">'
                     + fragments["issue_description_wiki"] + "</div></section>")
    if issue.get("subtasks"):
        parts.append("<section><h2>Subtasks</h2>" + issue["subtasks"] + "</section>")
    if issue.get("attachments"):
        parts.append("<section><h2>Files</h2>")
        if session:
            parts.append(session.attachment_link("issues", issue["id"]))
        parts.append("<ul>")
        preview_mode = thumbnails if issue.get("previews", True) else "none"
        for file in issue["attachments"]:
            if session:
                parts.append(f'<li>{IssueFile(file["id"], file["filename"]).html(preview_mode)}</li>')
            else:
                parts.append(f'<li><a href="{escape(file["content_url"])}">{escape(file["filename"])}</a></li>')
        parts.append("</ul></section>")
    if issue.get("watcher_panel"):
        parts.append(issue["watcher_panel"])
    if issue.get("relation_panel"):
        parts.append(issue["relation_panel"])
    if issue.get("revisions"):
        parts.append('<section><h2>Associated revisions</h2><ul>')
        for url, sha, message in issue["revisions"][:MAX_ROWS]:
            parts.append(f'<li><a href="{url}"><code>{sha}</code></a> {escape(message)}</li>')
        parts.append("</ul>")
        if len(issue["revisions"]) > MAX_ROWS:
            parts.append(f"<p>Showing the latest {MAX_ROWS} revisions.</p>")
        parts.append("</section>")
    parts.append(_history(issue, statuses, fragments, file_labels))
    parts.append("</main></body></html>")
    content = "".join(parts).encode()
    if len(content) > MAX_OUTPUT:
        raise ValueError("Excessive issue output")
    policy = CSP
    if session:
        # Keep the sandbox flags together so Strict cookies work on links and images.
        policy += b" allow-same-origin"
    policy += b" allow-downloads"
    if downloads or wiki_downloads:
        policy += b"; img-src 'self'"
    if session:
        policy += b"; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
    return WikiDocument(content, "html", None, policy)


def read_issue_view(path, route, query, nometa, origin, thumbnails, language, *,
                    credential, files=None, wiki_enabled=False, editor_enabled=False, creation_enabled=False,
                    time_enabled=False, time_writable=False, repository_enabled=False, relation_mode="off",
                    watcher_mode="off", reaction_mode="off", journal_edits=False, session=None,
                    navigation=None, remember=True):
    # Browser storage can also be configured exclusively for other workspace modules.
    downloads = files is not None and (session is None or session.issue_files != "off")
    wiki_downloads = wiki_enabled and files is not None and (session is None or session.wiki_mode.endswith("+files"))
    if route["format"] == "pdf":
        from python_core_issue_pdf import issue_pdf
        if query:
            raise InvalidProjectQuery
        return issue_pdf(path, route, origin, language, credential, session, files,
                         thumbnails, repository_enabled, downloads=downloads,
                         wiki_enabled=wiki_enabled, wiki_downloads=wiki_downloads)
    if route["format"] == "atom":
        if query:
            raise InvalidProjectQuery
        payload = read_issues(path, route, b"include=journals", True, origin, thumbnails, language,
                              credential=credential, render_detail=partial(atom.history, origin), session=session)
        return atom.document(*payload)
    if query and (not session or watcher_mode == "off"):
        raise InvalidProjectQuery
    includes = b"include=children,journals" + (b",attachments" if downloads else b"")
    prepare = partial(_prepare, browser=session is not None, reaction_mode=reaction_mode,
                      session=session, navigation=navigation, downloads=downloads,
                      journal_edits=journal_edits, relation_mode=relation_mode, watcher_mode=watcher_mode,
                      query=query, wiki_enabled=wiki_enabled, wiki_downloads=wiki_downloads, thumbnails=thumbnails,
                      editor_enabled=editor_enabled, creation_enabled=creation_enabled,
                      time_enabled=time_enabled, time_writable=time_writable, repository_enabled=repository_enabled)
    issue, statuses, payload, actions, custom = read_issues(
        path, route, includes, nometa, origin, thumbnails, language, credential=credential, render_detail=prepare, session=session,
    )
    # Release the snapshot before starting the isolated formatter.
    fragments = json.loads(_render(payload)) if payload else {}
    document = _summary(issue, statuses, fragments, downloads, actions, custom, thumbnails,
                        session=session, wiki_downloads=wiki_downloads)
    if remember and issue.get("commit_navigation"):
        issue["commit_navigation"]()
    return document
