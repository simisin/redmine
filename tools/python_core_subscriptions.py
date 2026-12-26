# SPDX-License-Identifier: GPL-2.0-or-later
"""Personal watch and unwatch actions for signed-in local browser users."""

from dataclasses import dataclass
from html import escape
from urllib.parse import parse_qsl

from python_catalog import WriteOperation
from python_core_field_forms import revision
from python_core_follows import TYPES, news_module, set_watch, subscription_url, watching
from python_core_forum_writes import access as forum_access
from python_core_issue_bulk_form import page, token_input
from python_core_issue_updates import visible_source
from python_core_news import browser_news
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, permissions_for, project_row
from python_core_resources import project_wiki, resource_permissions
from python_core_wiki import wiki_location
from python_core_wiki_links import wiki_base
from python_core_wiki_render import _start
from python_core_workflow_forms import form, project_action
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

MAX_TARGETS = 32


def subscription_types(news, wiki, forum, issues):
    keys = set()
    if news.startswith("edit"):
        keys.update(("news", "enabled_module"))
    if wiki.startswith("edit"):
        keys.update(("wiki", "wiki_page"))
    if forum.startswith("edit"):
        keys.update(("board", "message"))
    if issues == "edit":
        keys.add("issue")
    return frozenset(keys)


def _selection(query, enabled):
    if len(query) > 2048:
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl(query.decode("ascii"), strict_parsing=True, keep_blank_values=True,
                          max_num_fields=MAX_TARGETS + 1, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    types = [value for name, value in pairs if name == "object_type"]
    if len(types) != 1 or len(pairs) < 2:
        raise InvalidProjectQuery
    key = types[0]
    if key not in enabled:
        raise ProjectNotFound
    ids = [identifier(value) for name, value in pairs if name == "object_id[]" or
           (name == "object_id" and len(pairs) == 2)]
    if len(ids) != len(pairs) - 1 or len(set(ids)) != len(ids):
        raise InvalidProjectQuery
    return key, sorted(ids)


@dataclass(frozen=True)
class Target:
    rid: int
    project: int
    label: str
    back: str
    watched: bool


def _wiki(db, caller, key, rid):
    if key == "wiki":
        row = db.execute("SELECT project_id,id FROM wikis WHERE id=?", (rid,)).fetchone()
    else:
        row = db.execute("""
            SELECT w.project_id,w.id,p.title FROM wiki_pages p JOIN wikis w ON w.id=p.wiki_id WHERE p.id=?
        """, (rid,)).fetchone()
    if not row:
        raise ProjectNotFound
    project = project_row(db, str(row["project_id"]), caller)
    grants = resource_permissions(db, project, "wiki", caller)
    if project_wiki(db, project)["id"] != row["id"]:
        raise ProjectNotFound
    if key == "wiki":
        return project, "Wiki", wiki_base(project) + "index", grants
    url = wiki_location("", project["id"], project["identifier"], row).decode("ascii")
    return project, row["title"], url, grants


def _forum(db, caller, key, rid):
    bid, mid = rid, None
    if key == "message":
        row = db.execute("SELECT board_id FROM messages WHERE id=? AND parent_id IS NULL", (rid,)).fetchone()
        if not row:
            raise ProjectNotFound
        bid, mid = identifier(row[0]), rid
    forum = forum_access(db, caller, {"key": None, "bid": bid, "mid": mid}, False)
    if mid:
        return forum.project, forum.topic["subject"], forum.thread(), forum.grants
    return forum.project, forum.board["name"], forum.board_url(), forum.grants


def watchable_source(db, caller, key, rid):
    """Resolve the visible owner and its role grants in the caller's snapshot."""
    if key == "issue":
        project, access, issue = visible_source(db, caller, rid)
        grants = permissions_for(access.roles[project["id"]])
        return project, f'#{rid} {issue["subject"]}', f"/issues/{rid}", grants
    if key in ("wiki", "wiki_page"):
        return _wiki(db, caller, key, rid)
    if key in ("board", "message"):
        return _forum(db, caller, key, rid)
    raise ProjectNotFound


def _target(db, caller, key, rid):
    if key == "news":
        project, _, article = browser_news(db, caller, rid)
        label, back = article["title"], f"/news/{rid}"
    elif key == "enabled_module":
        row = db.execute("SELECT project_id FROM enabled_modules WHERE id=? AND name='news'", (rid,)).fetchone()
        if not row:
            raise ProjectNotFound
        project = project_row(db, str(row[0]), caller)
        resource_permissions(db, project, "news", caller)
        if news_module(db, project["id"]) != rid:
            raise ProjectNotFound
        label, back = "News", f'/projects/{project["id"]}/news'
    else:
        project, label, back, _ = watchable_source(db, caller, key, rid)
    if project["status"] != 1:
        raise ProjectUnavailable
    return Target(rid, project["id"], f'{project["name"]} · {label}', back,
                  watching(db, TYPES[key], rid, caller.uid))


def _submission(session, url, method, headers, body):
    check_form_request(headers, session.host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields, max_form_fields=3)
    verb = fields.pop("_method", "post") if method == "POST" else "delete"
    if verb not in ("post", "delete") or fields.keys() != {"revision", "authenticity_token"}:
        raise InvalidProjectQuery
    session.check_form_token(project_action(url, verb, fields["revision"]), fields["authenticity_token"])
    return verb, fields["revision"]


def _confirmation(session, url, targets, version, verb, stale):
    action = "Unwatch" if verb == "delete" else "Watch"
    parts = [_start("Notifications"), "<h1>Notifications</h1>", "<ul>"]
    for item in targets:
        state = "Watching" if item.watched else "Not watching"
        parts.append(f'<li><a href="{escape(item.back)}">{escape(item.label)}</a> · {state}</li>')
    parts.append("</ul>")
    if stale:
        parts.append(f'<p role="alert">Selection changed. <a href="{escape(url)}">Review again</a></p>')
        return page(parts, 409)
    parts.append("<p>This changes only your direct subscriptions. Group and project notifications may still apply.</p>")
    parts.extend([form(escape(url), version, verb), token_input(session, project_action(url, verb, version)),
                  f"<button>{action}</button></form>"])
    return page(parts)


def subscription_request(path, session, enabled, method, query, headers, body):
    key, ids = _selection(query, enabled)
    url = subscription_url(key, ids)
    submitted = operation = None
    if method in ("POST", "DELETE"):
        submitted = _submission(session, url, method, headers, body)
        operation = WriteOperation.REMOVE_WATCHER if submitted[0] == "delete" else WriteOperation.ADD_WATCHER
    with session.snapshot(path, operation) as (db, caller):
        targets = [_target(db, caller, key, rid) for rid in ids]
        # Redmine offers Unwatch for a selection if any item is watched directly.
        verb = "delete" if any(item.watched for item in targets) else "post"
        version = revision(None, "personal-watch", caller.uid, key, targets)
        if submitted != (verb, version):
            return _confirmation(session, url, targets, version, verb, submitted is not None)
        for item in targets:
            if item.watched != (verb == "post"):
                set_watch(db, TYPES[key], item.rid, caller.uid, verb == "post")
    return WriteResponse(302, location=(targets[0].back if len(ids) == 1 else url).encode("ascii"))
