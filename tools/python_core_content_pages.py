# SPDX-License-Identifier: GPL-2.0-or-later
"""Permission-checked news and document pages for standalone SQLite sites."""

import asyncio
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from html import escape
import json
from pathlib import Path
import re

from python_catalog import MAX_ROWS, WriteOperation
from python_core_atom import discovery
from python_core_attachment_writes import _check_upload, receive_upload, stage_file
from python_core_attachments import add_attachments, attachment_type, author_resolver
from python_core_auth import authenticated_snapshot
from python_core_browser_sessions import BrowserSession
from python_core_content_writes import OPERATIONS, _authorize, _text_field, attach_documents, save_comment, save_content
from python_core_field_forms import StaleField, related, revision
from python_core_group_admin import STYLE
from python_core_follows import news_module, watch_link
from python_core_issue_bulk_form import page, token_input
from python_core_issues import editor_snapshot
from python_core_issue_fields import check_custom, custom_html
from python_core_issue_list import _select
from python_core_issue_view import issue_markup
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_membership_writes import bounded_rows
from python_core_news import _comments, _projects, browser_news
from python_core_news_atom import news_feed
from python_core_project_files import MAX_REQUEST, multipart_files
from python_core_project_tree import permitted
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, global_permission, pagination, project_roles, project_row, query_parameters,
)
from python_core_reactions import REACTION_STYLE, news_reactions
from python_core_resources import resource_permissions
from python_core_storage import FileChanges
from python_core_time_html import _hidden
from python_core_time_policy import local_day
from python_core_user_editor import principal_controls
from python_core_wiki_export import _render
from python_core_wiki_render import _start
from python_core_workflow_forms import confirm, project_action, project_form
from python_core_write_fields import _form
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

CONTENT = re.compile(
    r"(?:/projects/(?P<key>[a-zA-Z0-9_-]{1,100}))?/(?P<module>news|documents)"
    r"(?:(?P<atom>\.atom)|(?P<preview>/preview)|(?P<new>/new)|/(?P<id>[1-9][0-9]{0,18})(?:(?P<edit>/edit)|(?P<upload>/add_attachment)"
    r"|(?P<comment>/comments)(?:/(?P<cid>[1-9][0-9]{0,18}))?)?)?"
)
CSS = STYLE + REACTION_STYLE + """
article{padding:1rem 0;border-bottom:1px solid #d7e1ec;overflow-wrap:anywhere}
article h2,article h3,article p{margin:.4rem 0}small{color:#44586c}
nav,header{display:flex;gap:1rem;align-items:center;flex-wrap:wrap}
summary{cursor:pointer}details,form{margin-top:1rem}input[type=file]{width:100%}
.danger{background:#962a21}.check{flex-direction:row}.wiki{overflow:auto}
"""


@dataclass(frozen=True)
class Options:
    writable: bool
    comments: bool
    upload: bool
    storage: Path | None
    downloads: bool
    wiki: bool
    issues: bool
    thumbnails: str
    session: BrowserSession | None = None
    reaction_mode: str = "off"


def content_route(path, query, news_mode, document_mode):
    route = CONTENT.fullmatch(path)
    if not route:
        return None
    news = route["module"] == "news"
    if route["preview"] and (not news or route["key"]):
        return None
    if route["atom"] and not news:
        return None
    if (news_mode if news else document_mode) == "off":
        return None
    if route["key"] and route["id"] or not news and (route["comment"] or not route["key"] and not route["id"]):
        return None
    # Unmarked actions belong to the existing extensionless API.
    if (route["comment"] or route["upload"]) and query != b"form=1":
        return None
    return route


def content_methods(route):
    if route["preview"] or route["comment"] or route["upload"]:
        return ("POST",)
    if route["atom"] or route["new"] or route["edit"] or not (route["key"] or route["id"]):
        return ("GET", "HEAD")
    return ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE") if route["id"] else ("GET", "HEAD", "POST")


def _base(project, module):
    key = project["identifier"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
        raise ProjectNotFound
    return f'/projects/{project["id"] if key.isdigit() else key}/{module}'


def _record(db, caller, route):
    module = route["module"]
    row = None
    key = route["key"]
    if route["id"]:
        rid = identifier(route["id"])
        if module == "news":
            return browser_news(db, caller, rid)
        row = db.execute("SELECT * FROM documents WHERE id=?", (rid,)).fetchone()
        if row is None:
            raise ProjectNotFound
        key = str(row["project_id"])
    project = project_row(db, key, caller)
    grants = resource_permissions(db, project, module, caller)
    return project, grants, row


def _choices(db, caller, pid, rid):
    categories = bounded_rows(db, """
        SELECT id,name,is_default FROM enumerations WHERE type='DocumentCategory' ORDER BY position,id
    """, (), MAX_ROWS)
    roles = None if caller.admin else {r["id"] for r in project_roles(db, [pid], caller)[pid]}
    controls = principal_controls(db, rid, local_day(db, caller.uid, datetime.now(UTC)), "Document", visible_roles=roles)
    return {str(k): v for k, v, _ in categories}, next((str(k) for k, _, d in categories if d), ""), controls


def _state(db, caller, project, route, row, token=None):
    news = route["module"] == "news"
    pid = project["id"]
    rid = row["id"] if row else None
    choices = ({}, "", {}) if news else _choices(db, caller, pid, rid)
    files = comments = None
    if rid:
        files = related(bounded_rows(db, """
            SELECT id,filename,digest,description,filesize FROM attachments
            WHERE container_type=? AND container_id=? ORDER BY id
        """, ("News" if news else "Document", rid), MAX_ROWS))
        if news:
            comments = related(bounded_rows(db, """
                SELECT id,content,author_id,created_on FROM comments
                WHERE commented_type='News' AND commented_id=? ORDER BY id
            """, (rid,), MAX_ROWS))
    current = revision(token, caller.uid, pid, route["module"], dict(row) if row else None, choices, files, comments)
    return current, choices


def _preview_target(pid, rid):
    return f"/news/preview?project_id={pid}" + (f"&id={rid}" if rid else "")


def _preview_button(pid, row, token, session, *, comment=False):
    target = _preview_target(pid, row["id"] if row else None)
    field = ""
    if session:
        action = project_action(target, "comment" if comment else "news", token)
        field = f' name="preview_token" value="{session.form_token(action)}"'
    return (f'<button formaction="{escape(target)}"{field} formtarget="_blank" '
            'formnovalidate>Preview</button>')


def _preview(path, credential, route, query, fields, options, language):
    params = query_parameters(query, {"project_id", "id"})
    pid = identifier(params.get("project_id"))
    rid = identifier(params["id"]) if "id" in params else None
    comment = "comment[comments]" in fields
    if comment and not rid:
        raise InvalidProjectQuery
    if not (options.comments if comment else options.writable):
        raise ProjectUnavailable
    token = fields.pop("revision", "")
    if options.session:
        target = _preview_target(pid, rid)
        action = project_action(target, "comment" if comment else "news", token)
        options.session.check_form_token(action, fields.pop("preview_token", ""))
        # The save button and preview button share the same draft form.
        fields.pop("authenticity_token", None)
    if rid and not comment and fields.pop("_method", "patch") != "patch":
        raise InvalidProjectQuery
    field = "comment[comments]" if comment else "news[description]"
    text = fields.pop(field, None)
    if text is None and not options.session:
        text = fields.pop("text", None)
    if text is None or fields.keys() - (set() if comment else {"news[title]", "news[summary]"}):
        raise InvalidProjectQuery
    text = _text_field(text)
    with editor_snapshot(path, credential, options.session) as (db, caller):
        if rid:
            project, _, row = browser_news(db, caller, rid)
            if project["id"] != pid:
                raise ProjectUnavailable
        else:
            project, row = project_row(db, str(pid), caller), None
            resource_permissions(db, project, "news", caller)
        _authorize(db, caller, str(pid), "news", "comment_news" if comment else "manage_news")
        _state(db, caller, project, route, row, token)
        parts = [_start("Preview", CSS), "<h1>Preview</h1>"]
        if not text.strip():
            locale = anonymous_locale(caller_language(db, caller.uid, language_settings(db)), language)
            return page(parts + [f'<p class="empty-preview">{escape(label(locale, "label_nothing_to_preview"))}</p>'])
        downloads = options.downloads and caller.permits_scope("view_project")
        item = {}
        if rid and downloads:
            add_attachments(db, "News", {rid: item}, "", options.thumbnails, author_resolver(db, language, caller))
        payload = issue_markup(db, caller, pid, {"preview": text}, item.get("attachments", []), language,
                               options.wiki, options.session.wiki_mode.endswith("+files") if options.session else downloads,
                               options.thumbnails, issue_links=options.issues)
    return _render_page(parts + [("preview",)], payload)


def _editor(db, caller, route, project, row, options):
    module = route["module"]
    news = module == "news"
    if not options.writable:
        raise ProjectUnavailable
    _authorize(db, caller, str(project["id"]), module, OPERATIONS[module]["update" if row else "create"][1])
    token, (categories, default, controls) = _state(db, caller, project, route, row)
    base = _base(project, module)
    name = "news" if news else "document"
    title = ("Edit " if row else "New ") + name
    url = f'/{module}/{row["id"]}' if row else base
    values = dict(row) if row else {}
    parts = [_start(title, CSS), f'<a href="{url}">Back</a>', f'<h1>{title}</h1><small>{escape(project["name"])}</small>',
             project_form(url, token, options.session, "patch" if row else "post"),
             f'<label>Title<input name="{name}[title]" required maxlength="{60 if news else 255}" '
             f'value="{escape(values.get("title") or "")}"></label>']
    if news:
        parts.append('<label>Summary<input name="news[summary]" maxlength="255" '
                     f'value="{escape(values.get("summary") or "")}"></label>')
    else:
        parts.append(_select("document[category_id]", "Category", categories, str(values.get("category_id", default))))
        parts.append(custom_html(controls, model=name))
    parts.extend([f'<label>Description<textarea rows="10" name="{name}[description]"{" required" if news else ""}>\n',
                  escape(values.get("description") or ""), "</textarea></label><button>Save</button>"])
    if news:
        parts.append(_preview_button(project["id"], row, token, options.session))
    parts.append("</form>")
    return page(parts)


def _news_list(db, caller, project, query, language, writable, *, subscribe=False):
    params = query_parameters(query, {"page", "limit"})
    offset, limit = pagination({"limit": "10", **params})
    pids = [project["id"]] if project else _projects(db, None, caller)
    marks = ",".join("?" for _ in pids) or "NULL"
    order = "ASC" if project else "DESC"
    rows = db.execute(f"""
        SELECT n.id,p.name AS project_name,u.id AS author_id,n.title,n.summary,
               substr(n.description,1,250) AS description,n.created_on
        FROM news n JOIN projects p ON p.id=n.project_id
        LEFT JOIN users u ON u.id=n.author_id AND u.type IN ('User','AnonymousUser')
        WHERE n.project_id IN ({marks}) ORDER BY n.created_on DESC,n.id {order} LIMIT ? OFFSET ?
    """, (*pids, limit + 1, offset)).fetchall()
    authors = author_resolver(db, language, caller)({r["author_id"] for r in rows if r["author_id"]})
    base = _base(project, "news") if project else "/news"
    feed = base + ".atom"
    parts = [_start("News", CSS, head=discovery(feed, "News")), "<header><h1>News</h1>",
             f'<a href="{feed}" type="application/atom+xml">News Atom</a>']
    if project:
        parts.append(f'<small>{escape(project["name"])}</small>')
        if subscribe:
            parts.append(watch_link(db, caller.uid, "enabled_module", news_module(db, project["id"])))
    if writable:
        parts.append(f'<a href="{base}/new">New news</a>')
    parts.append("</header>")
    if not rows:
        parts.append("<p>No news yet.</p>")
    for row in rows[:limit]:
        author = authors.get(row["author_id"], {}).get("name", "")
        summary = row["summary"] or row["description"] or ""
        parts.extend([f'<article><small>{escape(row["project_name"])} · {escape(row["created_on"])} · {escape(author)}</small>',
                      f'<h2><a href="/news/{row["id"]}">{escape(row["title"])}</a></h2>',
                      f'<p>{escape(summary)}</p></article>'])
    parts.append('<nav aria-label="Pagination">')
    if offset:
        parts.append(f'<a rel="prev" href="?page={offset // limit}&amp;limit={limit}">Previous</a>')
    if len(rows) > limit:
        parts.append(f'<a rel="next" href="?page={offset // limit + 2}&amp;limit={limit}">Next</a>')
    return page(parts + ["</nav>"])


def _documents(db, caller, project, query, language, writable):
    order = query_parameters(query, {"sort_by"}).get("sort_by", "category")
    options = {"category": "Category", "date": "Date", "title": "Title", "author": "Author"}
    if order not in options:
        order = "category"
    rows = bounded_rows(db, """
        SELECT d.id,d.title,d.created_on,d.category_id,c.name AS category_name,substr(d.description,1,250) AS description,
               last.created_on AS last_attachment,last.author_id
        FROM documents d LEFT JOIN enumerations c ON c.id=d.category_id AND c.type='DocumentCategory'
        LEFT JOIN attachments last ON last.id=(
            SELECT a.id FROM attachments a WHERE a.container_type='Document' AND a.container_id=d.id
            ORDER BY a.created_on DESC,a.id DESC LIMIT 1)
        WHERE d.project_id=? ORDER BY d.title,d.id
    """, (project["id"],), MAX_ROWS)
    parts = [_start("Documents", CSS), f'<small>{escape(project["name"])}</small><header><h1>Documents</h1>']
    if writable:
        parts.append(f'<a href="{_base(project, "documents")}/new">New document</a>')
    parts.extend(["</header><nav>", *(f'<a href="?sort_by={key}">{value}</a>' for key, value in options.items()), "</nav>"])
    if order == "date":
        rows.sort(key=lambda r: r["last_attachment"] or r["created_on"], reverse=True)
    if order == "author":
        names = author_resolver(db, language, caller)({r["author_id"] for r in rows if r["author_id"]})
    groups = {}
    for row in rows:
        updated = row["last_attachment"] or row["created_on"]
        identity = None
        if order == "author":
            if not row["last_attachment"]:
                continue
            identity = row["author_id"]
            label = names.get(identity, {}).get("name", "Anonymous")
        elif order == "date":
            label = updated[:10]
        elif order == "title":
            label = row["title"][:1].upper()
        else:
            identity = row["category_id"]
            label = row["category_name"] or "Uncategorized"
        groups.setdefault((identity, label), []).append(
            f'<article><h3><a href="/documents/{row["id"]}">{escape(row["title"])}</a></h3>'
            f'<small>{escape(updated)}</small><p>{escape(row["description"] or "")}</p></article>')
    for (_, label), items in groups.items():
        parts.extend([f"<h2>{escape(label)}</h2>", *items])
    if not groups:
        parts.append("<p>No documents to show.</p>")
    return page(parts)


def _picker(db, caller, query, writable):
    if not writable:
        raise ProjectUnavailable
    query_parameters(query, set())
    rows = bounded_rows(db, """
        SELECT p.id,p.name,p.identifier FROM projects p WHERE p.status=1 AND EXISTS
        (SELECT 1 FROM enabled_modules m WHERE m.project_id=p.id AND m.name='news') ORDER BY p.name,p.id
    """, (), MAX_ROWS)
    links = []
    for project in rows:
        if not permitted(db, caller, project["id"], "manage_news"):
            continue
        try:
            resource_permissions(db, project_row(db, str(project["id"]), caller), "news", caller)
        except (ProjectNotFound, ProjectUnavailable):
            continue
        links.append(f'<li><a href="{_base(project, "news")}/new">{escape(project["name"])}</a></li>')
    if not links:
        raise ProjectUnavailable
    return page([_start("New news", CSS), "<h1>Choose a project</h1><ul>", *links, "</ul>"])


def _delete_form(url, token, label, session):
    return (f'<details><summary>Delete {label}</summary>' + project_form(url, token, session, "delete")
            + confirm(f"Delete this {label}") + f'<button class="danger">Delete {label}</button></form></details>')


def _detail(db, caller, project, grants, route, row, options, language):
    module = route["module"]
    news = module == "news"
    model = "News" if news else "Document"
    pid, rid = project["id"], row["id"]
    active = project["status"] == 1
    manage = news and active and caller is not None and permitted(db, caller, pid, "manage_news")
    edit = manage if news else active and (caller.admin or "edit_documents" in grants)
    delete = manage if news else active and (caller.admin or "delete_documents" in grants)
    upload = manage if news else edit or active and "add_documents" in grants
    if caller:
        token, (categories, _, controls) = _state(db, caller, project, route, row)
    url = f"/{module}/{rid}"
    parts = [_start(row["title"], CSS), f'<nav><a href="{_base(project, module)}">{module.title()}</a>',
             f'<small>{escape(project["name"])}</small>']
    if news and active and options.session and options.writable:
        parts.append(watch_link(db, caller.uid, "news", rid))
    if edit and options.writable:
        parts.append(f'<a href="{url}/edit">Edit</a>')
    parts.extend(["</nav>", f'<h1>{escape(row["title"])}</h1>'])
    resolve = author_resolver(db, language, caller)
    if news:
        uid = row["author_id"]
        name = resolve({uid}).get(uid, {}).get("name", "") if uid else ""
        if row["summary"]:
            parts.append(f'<p>{escape(row["summary"])}</p>')
    else:
        name = categories.get(str(row["category_id"]), "")
        for field, choices, values, _ in controls.values():
            if values:
                value = ", ".join((choices or {}).get(v, v) for v in values)
                parts.append(f'<p>{escape(field["name"])} · {escape(value)}</p>')
    parts.extend([f'<small>{escape(name)} · {escape(row["created_on"])}</small>', ("description",)])
    blocks = {"description": row["description"] or ""}
    item = {}
    add_attachments(db, model, {rid: item}, "", options.thumbnails, resolve)
    files = item["attachments"]
    downloads = options.downloads and (caller is None or caller.permits_scope("view_project"))
    if files:
        parts.append("<h2>Attachments</h2>")
        if options.session and downloads:
            parts.append(options.session.attachment_link(module, rid))
        parts.append("<ul>")
        for file in files:
            label = escape(file["filename"])
            if downloads:
                label = f'<a download href="{escape(file["content_url"])}">{label}</a>'
            parts.append(f'<li>{label} · {file["filesize"]:,} B {escape(file["description"] or "")}</li>')
        parts.append("</ul>")
    if upload and options.upload:
        target = f"{url}/add_attachment?form=1"
        parts.extend([f'<form action="{target}" method="post" enctype="multipart/form-data">',
                      _hidden("revision", token), token_input(options.session, project_action(target, "post", token)),
                      '<label>Files<input type="file" name="files[]" multiple required></label>',
                      '<label>Description<input name="description" maxlength="255"></label>',
                      '<button>Add attachments</button></form>'])
    if news:
        comments = _comments(db, rid, resolve)
        parts.append(news_reactions(db, caller, options.reaction_mode, project, rid, comments))
        pref = caller and db.execute("SELECT others FROM user_preferences WHERE user_id=?", (caller.uid,)).fetchone()
        if pref and re.search(r"^:comments_sorting: desc$", pref[0] or "", re.M):
            comments.reverse()
        parts.append(f"<h2>Comments ({len(comments)})</h2>")
        for comment in comments:
            cid = comment["id"]
            key = f"comment-{cid}"
            blocks[key] = comment["content"] or ""
            author = escape(comment.get("author", {}).get("name", "Anonymous"))
            parts.extend([f'<article id="{key}"><h3>{author}</h3>', (key,)])
            parts.append(comment.get("reaction", ""))
            if manage and options.comments:
                parts.append(_delete_form(f"{url}/comments/{cid}?form=1", token, "comment", options.session))
            parts.append("</article>")
        if caller and active and options.comments and (caller.admin or "comment_news" in grants):
            parts.extend([project_form(f"{url}/comments?form=1", token, options.session),
                          '<label>Comment<textarea name="comment[comments]" required></textarea></label>',
                          "<button>Add comment</button>", _preview_button(pid, row, token, options.session, comment=True),
                          "</form>"])
    if delete and options.writable and (not files or options.storage):
        parts.append(_delete_form(url, token, model.lower(), options.session))
    payload = issue_markup(db, caller, pid, blocks, files if downloads else [], language,
                           options.wiki, options.session.wiki_mode.endswith("+files") if options.session else downloads,
                           options.thumbnails, issue_links=options.issues)
    return parts, payload


def _read(path, credential, route, query, language, options):
    public = options.session and route["module"] == "news" and not (route["new"] or route["edit"])
    snapshot = options.session.public_read(path) if public else editor_snapshot(path, credential, options.session)
    with snapshot as (db, caller):
        if caller is None:
            options = replace(options, writable=False, comments=False, upload=False, storage=None, issues=False, wiki=False)
        if not route["key"] and not route["id"]:
            if route["new"]:
                return _picker(db, caller, query, options.writable)
            writable = options.writable and global_permission(db, caller, "manage_news")
            return _news_list(db, caller, None, query, language, writable)
        project, grants, row = _record(db, caller, route)
        if route["new"] or route["edit"] or row:
            query_parameters(query, set())
            if route["new"] or route["edit"]:
                return _editor(db, caller, route, project, row, options)
            parts, payload = _detail(db, caller, project, grants, route, row, options, language)
        else:
            writable = options.writable and project["status"] == 1
            if route["module"] == "news":
                return _news_list(db, caller, project, query, language,
                                  writable and permitted(db, caller, project["id"], "manage_news"),
                                  subscribe=writable and options.session is not None)
            return _documents(db, caller, project, query, language, writable and (caller.admin or "add_documents" in grants))
    return _render_page(parts, payload)


def _render_page(parts, payload):
    # Render untrusted text outside the database transaction, in the bounded formatter process.
    fragments = json.loads(_render(payload))
    document = page([part if isinstance(part, str) else f'<div class="wiki">{fragments[part[0]]}</div>' for part in parts])
    return replace(document, policy=document.policy + b"; img-src 'self'")


class Rejected(Exception):
    """Rollback staged files and queued changes before displaying validation errors."""


def _write(path, credential, route, method, headers, body, options, language):
    pairs = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=512)
    names = {"_method", "revision", "confirm"}
    if options.session:
        names.add("authenticity_token")
    fields = unique_fields([(k, v) for k, v in pairs if k in names])
    values = [(k, v) for k, v in pairs if k not in fields]
    verb = fields.get("_method", method).upper()
    if method != "POST" and verb != method:
        raise InvalidProjectQuery
    deleting = verb == "DELETE"
    if deleting and (values or fields.get("confirm") != "1") or not deleting and "confirm" in fields:
        raise InvalidProjectQuery
    module = route["module"]
    news = module == "news"
    if route["comment"]:
        if not options.comments:
            raise ProjectUnavailable
        if verb != ("DELETE" if route["cid"] else "POST"):
            raise InvalidProjectQuery
        operation = WriteOperation.DELETE_NEWS_COMMENT if deleting else WriteOperation.CREATE_NEWS_COMMENT
        permission = "manage_news" if deleting else "comment_news"
    else:
        if not options.writable:
            raise ProjectUnavailable
        if verb not in (("PATCH", "PUT", "DELETE") if route["id"] else ("POST",)):
            raise InvalidProjectQuery
        action = "delete" if deleting else "update" if route["id"] else "create"
        operation, permission = OPERATIONS[module][action]
    with (FileChanges(path, options.storage) as storage,
          editor_snapshot(path, credential, options.session, operation) as (db, caller)):
        if options.session:
            target = route[0] + ("?form=1" if route["comment"] else "")
            options.session.check_form_token(project_action(target, verb.lower(), fields.get("revision", "")),
                                             fields.pop("authenticity_token", ""))
        project, _, row = _record(db, caller, route)
        _, roles = _authorize(db, caller, str(project["id"]), module, permission)
        _, (_, _, controls) = _state(db, caller, project, route, row, fields.get("revision", ""))
        if route["comment"]:
            attrs = unique_fields(values)
            if not deleting and set(attrs) != {"comment[comments]"}:
                raise InvalidProjectQuery
            save_comment(db, caller, project, row["id"], row["created_on"],
                         identifier(route["cid"]) if deleting else None, attrs.get("comment[comments]"))
            return WriteResponse(302, location=f'/news/{row["id"]}'.encode())
        if deleting and options.session and not options.storage and db.execute(
                "SELECT 1 FROM attachments WHERE container_type=? AND container_id=?",
                ("News" if news else "Document", row["id"])).fetchone():
            raise ProjectUnavailable
        attrs = _form(values, "news" if news else "document", multiple_custom=True)
        allowed = {"title", "summary", "description"} if news else {"title", "description", "category_id", "custom_field_values"}
        if attrs.keys() - allowed or not deleting and "title" not in attrs:
            raise InvalidProjectQuery
        if not news and not deleting:
            check_custom(controls, attrs)
            for fid, (field, *_) in controls.items():
                if field["multiple"]:
                    attrs.setdefault("custom_field_values", {}).setdefault(str(fid), [])
        rid, error = save_content(db, caller, project, roles, news, action, row, attrs, storage, language, "json")
        if error:
            raise Rejected(error)
        url = f"/{module}/{rid}" if action == "update" else _base(project, module)
        return WriteResponse(302, location=url.encode())


def _upload_access(db, caller, route):
    project, _, row = _record(db, caller, route)
    permissions = ("manage_news",) if route["module"] == "news" else ("add_documents", "edit_documents")
    _authorize(db, caller, str(project["id"]), route["module"], *permissions)
    return project, row


def _preflight(path, credential, route, options):
    snapshot = (options.session.snapshot(path) if options.session else
                authenticated_snapshot(path, credential, record_usage=False))
    with snapshot as (db, caller):
        project, _ = _upload_access(db, caller, route)
        FileChanges(path, options.storage).check(db)
        return caller.uid, project["id"]


def _upload(path, credential, route, options, identity, headers, body, language):
    session = options.session
    fields, files = multipart_files(headers, body, browser=session is not None)
    if session:
        session.check_form_token(project_action(route[0] + "?form=1", "post", fields.get("revision", "")),
                                 fields.pop("authenticity_token", ""))
    description = fields.get("description", "").strip()
    if fields.keys() - {"revision", "description"} or len(description) > 255 or any(ord(c) < 32 for c in description):
        raise InvalidProjectQuery
    news = route["module"] == "news"
    operation = WriteOperation.UPLOAD_NEWS if news else WriteOperation.UPLOAD_DOCUMENT
    with (ExitStack() as stack, editor_snapshot(path, credential, session, operation) as (db, caller)):
        project, row = _upload_access(db, caller, route)
        if identity != (caller.uid, project["id"]):
            raise ProjectUnavailable
        _state(db, caller, project, route, row, fields.get("revision", ""))
        uploads = []
        for name, content in files:
            media = attachment_type(name)
            error = _check_upload(db, caller, len(content), name, media, "json", language)
            if error:
                raise Rejected(error)
            storage = stack.enter_context(FileChanges(path, options.storage))
            aid, digest = stage_file(db, storage, caller.uid, content, name, media)
            uploads.append({"token": f"{aid}.{digest}", "description": description})
        if news:
            _, error = save_content(db, caller, project, [], True, "update", row, {"uploads": uploads},
                                    storage, language, "json")
            if error:
                raise Rejected(error)
        else:
            attach_documents(db, caller, project, row["id"], uploads, storage)
        return WriteResponse(302, location=f'/{route["module"]}/{row["id"]}'.encode())


async def content_page(path, credential, route, method, query, language, headers, host, options, receive, length, slots, body):
    try:
        if route["preview"]:
            check_form_request(headers, host)
            fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields,
                                 max_form_fields=8)
            return await asyncio.to_thread(_preview, path, credential, route, query, fields, options, language)
        if route["atom"]:
            return await asyncio.to_thread(news_feed, path, credential, route, query, language, host, options)
        if method in ("GET", "HEAD"):
            return await asyncio.to_thread(_read, path, credential, route, query, language, options)
        if not route["upload"]:
            if query and not route["comment"]:
                raise InvalidProjectQuery
            check_form_request(headers, host)
            return await asyncio.to_thread(_write, path, credential, route, method, headers, body, options, language)
        if not options.upload:
            raise ProjectUnavailable
        check_form_request(headers, host, content_type=b"multipart/form-data")
        if length > MAX_REQUEST:
            return WriteResponse(413)
        if slots.locked():
            return WriteResponse(503)
        async with slots:
            identity = await asyncio.to_thread(_preflight, path, credential, route, options)
            data = await receive_upload(receive, length)
            if not isinstance(data, bytearray):
                return data
            return await asyncio.to_thread(_upload, path, credential, route, options, identity, headers, data, language)
    except StaleField:
        return page([_start("Changes detected", CSS), "<h1>Reload this page before continuing.</h1>"], 409)
    except Rejected as exc:
        error = exc.args[0]
        if not error.body:
            return error
        messages = json.loads(error.body)["errors"]
        return page([_start("Review changes", CSS), *[f'<p role="alert">{escape(msg)}</p>' for msg in messages]], 422)
