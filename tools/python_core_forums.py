# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated project forums, topic moderation and replies."""

import asyncio
from dataclasses import dataclass, replace
from html import escape
import json
from pathlib import Path
import re
from urllib.parse import urlencode

from python_core_attachment_writes import receive_upload
from python_core_attachments import add_attachments, author_resolver
from python_core_browser_sessions import BrowserSession
from python_core_content_pages import CSS as CONTENT_STYLE
from python_core_field_forms import InvalidField, StaleField, deletion, revision, text_input
from python_core_follows import watcher_link, watching
from python_core_forum_writes import ThreadLimit, access, preflight, require_post, write
from python_core_issue_bulk_form import page, token_input
from python_core_issues import editor_snapshot
from python_core_issue_list import _select
from python_core_issue_view import issue_markup, markup_files
from python_core_project_files import MAX_REQUEST, multipart_files
from python_core_projects import InvalidProjectQuery, ProjectUnavailable, pagination, query_parameters
from python_core_reactions import message_reactions
from python_core_time_html import _hidden
from python_core_wiki_export import _render
from python_core_wiki_render import _start
from python_core_workflow_forms import confirm, project_action, project_form
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

FORUM = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100})(?P<settings>/settings)?/boards|/boards)"
    r"(?:/(?P<board_new>new)|/(?P<bid>[1-9][0-9]{0,18})(?:/(?P<board_action>edit|watch)"
    r"|/topics/(?:(?P<new>new|preview)|(?P<quote>quote/)?(?P<mid>[1-9][0-9]{0,18})"
    r"(?:/(?P<action>edit|replies|destroy|watch))?))?)?"
)
MESSAGE_FIELDS = {"revision", "message[subject]", "message[content]", "reply[subject]", "reply[content]",
                  "message[board_id]", "message[locked]", "message[sticky]"}
CSS = CONTENT_STYLE + """
.forum{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:.35rem 1rem;align-items:center}
.forum p,.forum h2{margin:0}.forum small{grid-column:1/-1}.forum .count{text-align:right}
.forum h2{font-size:1.13rem}.flag{color:#345d78;font-size:.86rem}.post{scroll-margin:1rem}
.post:target{border-left:.25rem solid #27879b;padding-left:.8rem}
.post header{justify-content:flex-start}header h1{margin-right:auto}.post nav{margin-top:1rem}
nav{padding:.6rem 0}.action{display:flex;gap:.6rem;flex-wrap:wrap}textarea{min-height:10rem}
@media(max-width:520px){.forum{grid-template-columns:minmax(0,1fr)}.forum .count{text-align:left}}
"""


@dataclass(frozen=True)
class Options:
    writable: bool
    storage: Path | None
    downloads: bool
    wiki: bool
    issues: bool
    thumbnails: str
    session: BrowserSession | None = None
    reaction_mode: str = "off"


def forum_route(path, query):
    if path.endswith("/settings") and query == b"tab=boards":
        path += "/boards"
    route = FORUM.fullmatch(path)
    if not route or route["settings"] and (route["bid"] or route["board_new"]):
        return None
    if bool(route["key"]) == bool(route["new"] or route["mid"]) or route["quote"] and route["action"]:
        return None
    return route


def methods(route):
    read = ("GET", "HEAD")
    if route["action"] in ("replies", "destroy", "watch") or route["board_action"] == "watch" or route["new"] == "preview":
        return ("POST",)
    if route["settings"] or route["board_new"] or route["board_action"] or route["mid"] and not route["action"]:
        return read
    if route["key"] and route["bid"]:
        return read + ("POST", "PUT", "PATCH", "DELETE")
    return read + ("POST",)


def multipart(route, method, headers):
    return (route and method == "POST" and (route["new"] == "new" or route["action"] in ("edit", "replies"))
            and any(k == b"content-type" and v.lower().startswith(b"multipart/form-data") for k, v in headers))


def _home(forum, title):
    return [_start(title, CSS), f'<nav><a href="{forum.base()}/boards">Forums</a>',
            f'<small>{escape(forum.project["name"])}</small></nav>']


def _watch(db, forum, session):
    if not forum.writable:
        return ""
    if forum.topic:
        kind, rid, url = "Message", forum.topic["id"], forum.thread()
    else:
        kind, rid, url = "Board", forum.board["id"], forum.board_url()
    uid = forum.caller.uid
    active = watching(db, kind, rid, uid)
    label = "Unwatch" if active else "Watch"
    return (project_form(url + "/watch", revision(None, uid, kind, rid, active), session) + _hidden("watch", int(not active))
            + f'<button>{label} {"topic" if forum.topic else "forum"}</button></form>')


def _board_editor(db, forum, options):
    session = options.session
    if not forum.allows("manage_boards"):
        raise ProjectUnavailable
    board = dict(forum.board) if forum.board else {}
    title = "Edit forum" if board else "New forum"
    base = f"{forum.base()}/boards"
    url = forum.board_url() if board else base
    token, attached = forum.board_revision(db)
    parent = {"": "Top level"}
    parent.update({str(b["id"]): "— " * depth + b["name"] for b, depth in forum.tree(board.get("id"))})
    parts = _home(forum, title) + [
        f"<h1>{title}</h1>", project_form(url, token, session, "patch" if board else "post"),
        text_input("board[name]", "Name", board.get("name"), required=True),
        text_input("board[description]", "Description", board.get("description"), 255, required=True),
        _select("board[parent_id]", "Parent forum", parent, str(board.get("parent_id") or "")),
        text_input("board[position]", "Position", board.get("position"), 8), "<button>Save forum</button></form>",
    ]
    if board and (not session or options.storage or not attached):
        parts.extend(deletion(url, token, "Delete the forum and all of its messages", session=session))
    return page(parts)


def _index(db, forum, settings, language):
    manage = forum.allows("manage_boards")
    if settings and not manage:
        raise ProjectUnavailable
    base = f"{forum.base()}/boards"
    title = "Manage forums" if settings else "Forums"
    parts = _home(forum, title) + [f'<header><h1>{title}</h1>']
    if manage:
        parts.append(f'<a href="{base}/new">New forum</a>')
        if not settings:
            parts.append(f'<a href="{forum.base()}/settings/boards">Manage forums</a>')
    parts.append("</header>")
    posts = {r["board_id"]: r for r in db.execute("""
        SELECT m.id,m.board_id,m.parent_id,m.subject,m.created_on,m.author_id
        FROM boards b JOIN messages m ON m.id=b.last_message_id AND m.board_id=b.id
        JOIN messages t ON t.board_id=b.id AND t.id=coalesce(m.parent_id,m.id) AND t.parent_id IS NULL
        WHERE b.project_id=?
    """, (forum.project["id"],))}
    names = author_resolver(db, language, forum.caller)({m["author_id"] for m in posts.values() if m["author_id"]})
    for board, depth in forum.tree():
        url = f'{base}/{board["id"]}'
        prefix = "— " * depth
        parts.extend(['<article class="forum">', f'<h2>{prefix}<a href="{url}">{escape(board["name"])}</a></h2>',
                      f'<small>{board["topics_count"]} topics · {board["messages_count"]} messages</small>',
                      f'<p>{escape(board["description"] or "")}</p>'])
        post = posts.get(board["id"])
        if post:
            mid = post["id"]
            link = f'/boards/{board["id"]}/topics/{post["parent_id"] or mid}'
            if post["parent_id"]:
                link += f"?r={mid}#message-{mid}"
            author = names.get(post["author_id"], {}).get("name", "Anonymous")
            parts.append(f'<small>Latest · <a href="{link}">{escape(post["subject"])}</a> · '
                         f'{escape(author)} · {escape(post["created_on"])}</small>')
        if manage:
            parts.append(f'<a href="{url}/edit">Edit forum</a>')
        parts.append("</article>")
    if not forum.boards:
        parts.append("<p>No forums yet.</p>")
    return page(parts)


def _pages(parts, params, offset, limit, more):
    parts.append('<nav aria-label="Pages">')
    for number, rel, label in ((offset // limit, "prev", "Previous"), (offset // limit + 2, "next", "Next")):
        if (rel == "prev" and offset) or (rel == "next" and more):
            query = escape(urlencode(dict(params, page=number)))
            parts.append(f'<a rel="{rel}" href="?{query}">{label}</a>')
    parts.append("</nav>")


def _board(db, forum, query, language, session):
    board = forum.board
    params = query_parameters(query, {"sort", "page", "per_page"})
    order = {"created_on": "m.id", "replies": "m.replies_count", "updated_on": "coalesce(m.last_reply_id,m.id)"}
    clauses = []
    for value in params.get("sort", "updated_on:desc").split(","):
        key, _, direction = value.partition(":")
        if key not in order or direction not in ("", "asc", "desc") or len(clauses) >= 3:
            raise InvalidProjectQuery
        clauses.append(order[key] + (" DESC" if direction == "desc" else " ASC"))
    offset, limit = pagination({"page": params.get("page", "1"), "limit": params.get("per_page", "25")})
    rows = db.execute(f"""
        SELECT m.id,m.subject,m.locked,m.sticky,m.author_id,m.created_on,m.replies_count,
               r.id AS last_id,r.created_on AS last_date,r.author_id AS last_author
        FROM messages m LEFT JOIN messages r ON r.id=m.last_reply_id AND r.parent_id=m.id AND r.board_id=m.board_id
        WHERE m.board_id=? AND m.parent_id IS NULL ORDER BY m.sticky DESC,{','.join(clauses)},m.id DESC LIMIT ? OFFSET ?
    """, (board["id"], limit + 1, offset)).fetchall()
    names = author_resolver(db, language, forum.caller)({r[k] for r in rows for k in ("author_id", "last_author") if r[k]})
    parts = _home(forum, board["name"]) + [f'<header><h1>{escape(board["name"])}</h1>']
    if forum.allows("add_messages"):
        parts.append(f'<a href="/boards/{board["id"]}/topics/new">New topic</a>')
    if forum.allows("manage_boards"):
        parts.append(f'<a href="{forum.board_url()}/edit">Edit forum</a>')
        if session:
            parts.append(f'<a href="{forum.base()}/settings/boards">Manage forums</a>')
    parts.extend(["</header>", f'<p>{escape(board["description"] or "")}</p>', '<nav aria-label="Sort topics">'])
    for key, label in (("updated_on", "Last activity"), ("created_on", "Created"), ("replies", "Replies")):
        direction = "asc" if params.get("sort", "updated_on:desc") == key + ":desc" else "desc"
        parts.append(f'<a href="?sort={key}:{direction}">{label}</a>')
    parts.append("</nav>")
    if not rows:
        parts.append("<p>No topics yet.</p>")
    for row in rows[:limit]:
        url = f'/boards/{board["id"]}/topics/{row["id"]}'
        flags = ("Pinned · " if row["sticky"] else "") + ("Locked · " if row["locked"] else "")
        name = names.get(row["author_id"], {}).get("name", "Anonymous")
        parts.extend(['<article class="forum">', f'<h2><span class="flag">{flags}</span>'
                      f'<a href="{url}">{escape(row["subject"])}</a></h2>',
                      f'<span class="count">{row["replies_count"]} replies</span>',
                      f'<small>{escape(name)} · {escape(row["created_on"])}</small>'])
        if row["last_id"]:
            last = row["last_id"]
            author = names.get(row["last_author"], {}).get("name", "Anonymous")
            parts.append(f'<small><a href="{url}?r={last}#message-{last}">Last reply</a> · '
                         f'{escape(author)} · {escape(row["last_date"])}</small>')
        parts.append("</article>")
    _pages(parts, params, offset, limit, len(rows) > limit)
    return page(parts + [_watch(db, forum, session)])


def _editor(forum, action, token, options, quote=""):
    reply = action == "replies"
    prefix = "reply" if reply else "message"
    board = forum.board
    base = f'/boards/{board["id"]}/topics'
    row = dict(forum.message) if action == "edit" else {}
    if reply:
        url = forum.thread() + "/replies"
        subject = forum.message["subject"]
        subject = subject if subject.startswith("RE:") else "RE: " + subject
    else:
        url = f'{base}/{row["id"]}/edit' if row else base + "/new"
        subject = row.get("subject", "")
    encoding = ' enctype="multipart/form-data"' if options.storage else ""
    parts = [f'<form method="post" action="{url}"{encoding}>', _hidden("revision", token),
             token_input(options.session, project_action(url, "post", token)),
             text_input(f"{prefix}[subject]", "Subject", subject, 255, required=True)]
    if not reply and forum.allows("edit_messages"):
        for key, label in (("sticky", "Pinned"), ("locked", "Locked")):
            parts.append(_select(f"message[{key}]", label, {"0": "No", "1": "Yes"}, str(int(row.get(key) or 0))))
        if row:
            choices = {str(b["id"]): b["name"] for b, _ in forum.tree()}
            parts.append(_select("message[board_id]", "Forum", choices, str(board["id"])))
    parts.append(f'<label for="message-content">Message</label><textarea id="message-content" name="{prefix}[content]" required>\n'
                 f'{escape(row.get("content") or quote)}</textarea>')
    if options.storage:
        parts.append('<label>Attachments<input type="file" name="files[]" multiple></label>')
    label = "Post reply" if reply else "Save message" if row else "Post topic"
    preview = f'{base}/preview' + (f'?id={forum.message["id"]}' if forum.message else "")
    preview_field = ""
    if options.session:
        csrf = options.session.form_token(project_action(preview, "post", token))
        preview_field = f' name="preview_token" value="{csrf}"'
    parts.extend([f'<div class="action"><button>{label}</button>',
                  f'<button formaction="{preview}"{preview_field} formenctype="application/x-www-form-urlencoded" '
                  'formtarget="_blank">Preview</button></div></form>'])
    return parts


def _payload(db, forum, blocks, files, options, language):
    downloads = options.downloads and forum.caller.permits_scope("view_project")
    payload = issue_markup(db, forum.caller, forum.project["id"], blocks, [], language,
                           options.wiki, options.session.wiki_mode.endswith("+files") if options.session else downloads,
                           options.thumbnails, issue_links=options.issues)
    if downloads and files:
        payload["message_files"] = {f"message-{mid}": markup_files(item["attachments"], options.thumbnails)
                                    for mid, item in files.items()}
    return payload


def _topic(db, forum, query, options, language, quote):
    params = query_parameters(query, {"page", "r"})
    topic = forum.topic
    tid, bid = topic["id"], forum.board["id"]
    if "r" in params and "page" not in params:
        # Imported replies can have IDs out of order with their creation dates.
        rid = identifier(params["r"])
        before = db.execute("""
            SELECT count(*) FROM messages m
            LEFT JOIN messages target ON target.id=? AND target.board_id=m.board_id AND target.parent_id=m.parent_id
            WHERE m.board_id=? AND m.parent_id=? AND
              CASE WHEN target.id IS NULL THEN m.id<? ELSE (m.created_on,m.id)<(target.created_on,target.id) END
        """, (rid, bid, tid, rid)).fetchone()[0]
        params["page"] = str(1 + before // 25)
    offset, limit = pagination({"page": params.get("page", "1"), "limit": "25"})
    replies = db.execute("""
        SELECT * FROM messages WHERE board_id=? AND parent_id=? ORDER BY created_on,id LIMIT 26 OFFSET ?
    """, (bid, tid, offset)).fetchall()
    posts = [topic, *replies[:limit]]
    reactions = message_reactions(db, forum, options.reaction_mode, posts)
    resolve = author_resolver(db, language, forum.caller)
    names = resolve({m["author_id"] for m in posts if m["author_id"]})
    files = {m["id"]: {} for m in posts}
    add_attachments(db, "Message", files, "", options.thumbnails, resolve)
    parts = _home(forum, topic["subject"]) + [
        f'<a href="{forum.board_url()}">{escape(forum.board["name"])}</a>', f'<h1>{escape(topic["subject"])}</h1>']
    if topic["locked"]:
        parts.append("<p>This topic is locked.</p>")
    token, attached = None, False
    if forum.allows("add_messages") or any(forum.may_change(a, m) for m in posts for a in ("edit", "delete")):
        try:
            token, attached = forum.revision(db)
        except ThreadLimit as exc:
            parts.append(f'<p role="status">{escape(str(exc))}</p>')
    can_reply = token and forum.allows("add_messages") and not topic["locked"]
    blocks = {}
    for post in posts:
        mid = post["id"]
        key = f"message-{mid}"
        blocks[key] = post["content"] or ""
        author = names.get(post["author_id"], {}).get("name", "Anonymous")
        parts.append(f'<article class="post" id="{key}">')
        if mid != tid:
            parts.append(f'<h2>{escape(post["subject"])}</h2>')
        parts.extend([f'<small>{escape(author)} · {escape(post["created_on"])}</small>', (key,)])
        if options.session and options.downloads and files[mid]["attachments"]:
            parts.append(options.session.attachment_link("messages", mid))
        for file in files[mid]["attachments"]:
            label = escape(file["filename"])
            if options.downloads and forum.caller.permits_scope("view_project"):
                label = f'<a download href="{escape(file["content_url"])}">{label}</a>'
            parts.append(f'<p>{label} · {file["filesize"]:,} B</p>')
        base = f"/boards/{bid}/topics"
        parts.extend(["<nav>", reactions.get(mid, "")])
        if can_reply:
            parts.append(f'<a href="{base}/quote/{mid}#reply">Quote</a>')
        if token and forum.may_change("edit", post):
            parts.append(f'<a href="{base}/{mid}/edit">Edit</a>')
        parts.append("</nav>")
        needs_storage = attached if mid == tid else bool(files[mid]["attachments"])
        if token and forum.may_change("delete", post) and (not options.session or options.storage or not needs_storage):
            label = "topic and all replies" if mid == tid else "reply"
            parts.extend([f'<details><summary>Delete {label}</summary>',
                          project_form(f"{base}/{mid}/destroy", token, options.session),
                          confirm(f"Delete this {label}"), '<button class="danger">Delete</button></form></details>'])
        parts.append("</article>")
    _pages(parts, {}, offset, limit, len(replies) > limit)
    if can_reply:
        quoted = ""
        if quote:
            message = forum.message
            name = resolve({message["author_id"]}).get(message["author_id"], {}).get("name", "Anonymous") if message["author_id"] else "Anonymous"
            quoted = name + " wrote:\n\n" + "\n".join("> " + s for s in (message["content"] or "").splitlines()) + "\n\n"
        parts.append('<h2 id="reply">Reply</h2>')
        parts.extend(_editor(forum, "replies", token, options, quoted))
    parts.append(_watch(db, forum, options.session))
    if options.session and forum.project["status"] == 1:
        parts.append(watcher_link(forum.caller, forum.grants, "message", tid, forum.writable))
    return parts, _payload(db, forum, blocks, files, options, language)


def _read(path, credential, route, query, language, options, preview):
    with editor_snapshot(path, credential, options.session) as (db, caller):
        forum = access(db, caller, route, options.writable)
        if preview is not None:
            if not forum.allows("add_messages") and not forum.allows("edit_messages") and not forum.allows("edit_own_messages"):
                raise ProjectUnavailable
            params = query_parameters(query, {"id"})
            if options.session:
                target = route[0] + (f'?id={identifier(params["id"])}' if "id" in params else "")
                options.session.check_form_token(project_action(target, "post", preview.get("revision", "")),
                                                 preview.get("preview_token", ""))
            if "id" in params and not db.execute("SELECT 1 FROM messages WHERE id=? AND board_id=?",
                                                  (identifier(params["id"]), forum.board["id"])).fetchone():
                raise ProjectUnavailable
            text = preview.get("text", preview.get("message[content]", preview.get("reply[content]", "")))
            parts = _home(forum, "Preview") + ["<h1>Preview</h1>", ("preview",)]
            payload = _payload(db, forum, {"preview": text}, {}, options, language)
        elif route["settings"]:
            if query not in (b"", b"tab=boards"):
                raise InvalidProjectQuery
            return _index(db, forum, True, language)
        elif route["board_new"] or route["board_action"] == "edit":
            query_parameters(query, set())
            return _board_editor(db, forum, options)
        elif route["key"]:
            if not forum.board and len(forum.boards) == 1:
                forum.board = next(iter(forum.boards.values()))
            if not forum.board:
                query_parameters(query, set())
                return _index(db, forum, False, language)
            return _board(db, forum, query, language, options.session)
        elif route["new"] or route["action"] == "edit":
            query_parameters(query, set())
            action = route["new"] or route["action"]
            require_post(forum, action)
            title = "New topic" if action == "new" else "Edit message"
            parts = _home(forum, title) + [f'<a href="{forum.board_url()}">{escape(forum.board["name"])}</a>',
                                           f"<h1>{title}</h1>"]
            token, _ = forum.revision(db)
            return page(parts + _editor(forum, action, token, options))
        else:
            if route["quote"]:
                require_post(forum, "quote")
            parts, payload = _topic(db, forum, query, options, language, route["quote"])
    fragments = json.loads(_render(payload))
    document = page([part if isinstance(part, str) else f'<div class="wiki">{fragments[part[0]]}</div>' for part in parts])
    return replace(document, policy=document.policy + b"; img-src 'self'")


async def forums(path, credential, route, method, query, language, headers, host, options, receive, length, slots, body):
    try:
        if method in ("GET", "HEAD"):
            return await asyncio.to_thread(_read, path, credential, route, query, language, options, None)
        if multipart(route, method, headers):
            check_form_request(headers, host, content_type=b"multipart/form-data")
            if query or not options.writable or not options.storage:
                raise ProjectUnavailable
            if length > MAX_REQUEST:
                return WriteResponse(413)
            if slots.locked():
                return WriteResponse(503)
            async with slots:
                identity = await asyncio.to_thread(preflight, path, credential, route, options)
                data = await receive_upload(receive, length)
                if not isinstance(data, bytearray):
                    return data
                fields, uploads = await asyncio.to_thread(multipart_files, headers, data, form_names=MESSAGE_FIELDS,
                                                          browser=options.session is not None)
                return await asyncio.to_thread(write, path, credential, route, method, fields, uploads, options, language, identity)
        check_form_request(headers, host)
        fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields)
        if route["new"] == "preview":
            return await asyncio.to_thread(_read, path, credential, route, query, language, options, fields)
        if query:
            raise InvalidProjectQuery
        return await asyncio.to_thread(write, path, credential, route, method, fields, [], options, language, None)
    except StaleField:
        return page([_start("Changes detected", CSS), "<h1>Reload this page before continuing.</h1>"], 409)
    except InvalidField as exc:
        return page([_start("Review changes", CSS), f'<p role="alert">{escape(str(exc))}</p>'], 422)
