# SPDX-License-Identifier: GPL-2.0-or-later
"""Signed-in reactions on the shared Redmine schema."""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape

from python_catalog import WriteOperation
from python_core_field_forms import revision
from python_core_forum_writes import access as forum_access
from python_core_issue_bulk_form import page
from python_core_issue_includes import visible_journal
from python_core_issue_updates import visible_source
from python_core_news import browser_news
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, assignees
from python_core_users import principal_scope
from python_core_wiki_render import _start
from python_core_workflow_forms import project_action, project_form
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

REACTION_FORM = re.compile(r"/issues/(?P<issue>[1-9][0-9]{0,18})(?:/journals/(?P<journal>[1-9][0-9]{0,18}))?/reaction")
NEWS_REACTION = re.compile(r"/news/(?P<news>[1-9][0-9]{0,18})(?:/comments/(?P<comment>[1-9][0-9]{0,18}))?/reaction")
MESSAGE_REACTION = re.compile(r"/boards/(?P<bid>[1-9][0-9]{0,18})/topics/(?P<mid>[1-9][0-9]{0,18})/reaction")
REACTION_STYLE = """
.reaction{display:inline-block;padding:.25rem .7rem;margin:.4rem .6rem .4rem 0;
border:1px solid #9ab2c5;border-radius:1rem;font-size:.9rem;font-weight:600}
.reaction.mine{background:#d6f4ee;border-color:#167166;color:#064c45}
"""
STYLE = """
blockquote,p{overflow-wrap:anywhere}
button{font:inherit;font-weight:600;color:white;background:#125954;cursor:pointer;
padding:.6rem 1rem;border:0;border-radius:.5rem}
:focus-visible{outline:3px solid #2671ad;outline-offset:2px}
[role=alert]{color:#933c1b}
"""


def content_reaction_route(path, modules):
    if "news" in modules and (match := NEWS_REACTION.fullmatch(path)):
        return match
    if "messages" in modules:
        return MESSAGE_REACTION.fullmatch(path)
    return None


def _enabled(db):
    rows = db.execute("SELECT value FROM settings WHERE name='reactions_enabled' LIMIT 2").fetchall()
    # Match Setting's positive integer prefix without adapter-specific casts or rounding.
    return not rows or (len(rows) == 1 and bool(re.match(r"\s*\+?0*[1-9]", rows[0][0] or "")))


def _buttons(db, caller, visibility, kind, ids, parent, editable):
    if not ids:
        return {}
    scope, args = visibility
    marks = ",".join("?" for _ in ids)
    # Apply user visibility before counting. The viewer may be outside the ten newest names.
    rows = db.execute(f"""
        SELECT * FROM (
            SELECT r.reactable_id,r.user_id,
                   count(*) OVER (PARTITION BY r.reactable_id) AS total,
                   max(CASE WHEN r.user_id=? THEN 1 ELSE 0 END) OVER (PARTITION BY r.reactable_id) AS mine,
                   row_number() OVER (PARTITION BY r.reactable_id ORDER BY r.id DESC) AS reaction_rank
            FROM reactions r JOIN users u ON u.id=r.user_id
            WHERE r.reactable_type=? AND r.reactable_id IN ({marks})
              AND u.type='User' AND (? OR u.status=1) AND ({scope})
        ) ranked WHERE reaction_rank<=10 ORDER BY reactable_id,reaction_rank
    """, (caller.uid if caller else None, kind, *ids, bool(caller and caller.admin), *args)).fetchall()
    names = assignees(db, {r["user_id"] for r in rows})
    by_id = defaultdict(list)
    for row in rows:
        by_id[row["reactable_id"]].append(row)
    buttons = {}
    for rid in ids:
        group = by_id[rid]
        total = group[0]["total"] if group else 0
        mine = group and group[0]["mine"]
        labels = [names[r["user_id"]]["name"] for r in group]
        if total > len(group):
            labels.append(f"and {total - len(group)} more")
        title = f' title="{escape(", ".join(labels))}"' if labels else ""
        css = "reaction mine" if mine else "reaction"
        label = "Liked" if mine else "Like" if editable else "Likes"
        text = f'{label} · {total}'
        if editable:
            url = f'{parent}/{rid}/reaction'
            buttons[rid] = f'<a class="{css}" href="{url}"{title}>{text}</a>'
        else:
            buttons[rid] = f'<span class="{css}"{title}>{text}</span>'
    return buttons


def prepare_reactions(db, caller, issue, mode):
    if not _enabled(db):
        return
    editable = mode == "edit" and db.execute(
        "SELECT 1 FROM projects WHERE id=? AND status=1", (issue["project"]["id"],)
    ).fetchone() is not None
    visibility = principal_scope(db, caller)
    _attach(db, caller, visibility, "Issue", [issue], "/issues", editable)
    _attach(db, caller, visibility, "Journal", issue["journals"], f'/issues/{issue["id"]}/journals', editable)


def _attach(db, caller, visibility, kind, items, parent, editable):
    buttons = _buttons(db, caller, visibility, kind, [item["id"] for item in items], parent, editable)
    for item in items:
        item["reaction"] = buttons[item["id"]]


def news_reactions(db, caller, mode, project, rid, comments):
    if mode == "off" or not _enabled(db):
        return ""
    editable = caller is not None and mode == "edit" and project["status"] == 1
    visibility = principal_scope(db, caller)
    _attach(db, caller, visibility, "Comment", comments, f"/news/{rid}/comments", editable)
    return _buttons(db, caller, visibility, "News", [rid], "/news", editable)[rid]


def message_reactions(db, forum, mode, posts):
    if mode == "off" or not _enabled(db):
        return {}
    editable = mode == "edit" and forum.project["status"] == 1
    return _buttons(db, forum.caller, principal_scope(db, forum.caller), "Message",
                    [post["id"] for post in posts], f'/boards/{forum.board["id"]}/topics', editable)


def _submission(session, url, headers, body):
    check_form_request(headers, session.host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields, max_form_fields=3)
    verb = fields.pop("_method", "post")
    if verb not in ("post", "delete") or fields.keys() != {"revision", "authenticity_token"}:
        raise InvalidProjectQuery
    session.check_form_token(project_action(url, verb, fields["revision"]), fields["authenticity_token"])
    operation = WriteOperation.REMOVE_REACTION if verb == "delete" else WriteOperation.ADD_REACTION
    return operation, fields["revision"]


@dataclass(frozen=True)
class Target:
    kind: str
    rid: int
    project: int
    back: str
    label: str
    subject: str
    excerpt: str | None = None
    state: object = None


def _news_target(db, caller, route):
    rid = identifier(route["news"])
    project, _, row = browser_news(db, caller, rid)
    if project["status"] != 1:
        raise ProjectUnavailable
    back = f"/news/{rid}"
    if not route["comment"]:
        return Target("News", rid, project["id"], back, "news", row["title"], row["description"],
                      (row["summary"], row["author_id"], row["created_on"]))
    cid = identifier(route["comment"])
    comment = db.execute("""
        SELECT content,author_id,created_on FROM comments WHERE id=? AND commented_type='News' AND commented_id=?
    """, (cid, rid)).fetchone()
    if not comment:
        raise ProjectNotFound
    return Target("Comment", cid, project["id"], f"{back}#comment-{cid}", "comment", row["title"],
                  comment["content"], (comment["author_id"], comment["created_on"]))


def _message_target(db, caller, route):
    forum = forum_access(db, caller, {"key": None, **route.groupdict()}, False)
    if forum.project["status"] != 1:
        raise ProjectUnavailable
    message = forum.message
    mid = message["id"]
    back = forum.thread() + (f"?r={mid}" if message["parent_id"] else "")
    return Target("Message", mid, forum.project["id"], f"{back}#message-{mid}", "message",
                  message["subject"], message["content"], (message["author_id"], message["created_on"]))


def _issue_target(db, caller, route):
    iid = identifier(route["issue"])
    project, access, issue = visible_source(db, caller, iid)
    if project["status"] != 1:
        raise ProjectUnavailable
    back = f"/issues/{iid}"
    label = f"issue #{iid}"
    if not route["journal"]:
        return Target("Issue", iid, project["id"], back, label, issue["subject"])
    jid = identifier(route["journal"])
    entry = visible_journal(db, access, issue, jid)
    if not entry or not ((entry["notes"] or "").strip() or entry["details"]):
        raise ProjectNotFound
    return Target("Journal", jid, project["id"], f"{back}#change-{jid}", label + " · History",
                  issue["subject"], entry["notes"] or "", entry)


def _confirmation(session, url, item, version, own, stale):
    title = f"Reaction to {item.label}"
    parts = [_start(title, STYLE), session.workspace_nav(), f"<h1>{title}</h1>",
             f'<p><a href="{item.back}">Back to {item.label}</a></p>']
    if stale:
        parts.append('<p role="alert">The content or your reaction changed. Review it before trying again.</p>')
        return page(parts, 409)
    parts.append(f'<p>{escape(item.subject)}</p>')
    if item.excerpt is not None:
        text = item.excerpt.strip()
        excerpt = text[:240] + ("…" if len(text) > 240 else "")
        if excerpt or item.kind == "Journal":
            parts.append(f"<blockquote>{escape(excerpt) or 'Issue changes without a note'}</blockquote>")
    parts.append(project_form(url, version, session, "delete" if own else "post"))
    parts.append("<button>Remove like</button></form>" if own else "<button>Like</button></form>")
    return page(parts)


def reaction_request(path, session, route, method, query, headers, body):
    if query or method not in ("GET", "HEAD", "POST"):
        raise InvalidProjectQuery
    url = route.string
    operation = submitted = None
    if method == "POST":
        operation, submitted = _submission(session, url, headers, body)
    with session.snapshot(path, operation) as (db, caller):
        if not _enabled(db):
            raise ProjectUnavailable
        resolve = {REACTION_FORM: _issue_target, NEWS_REACTION: _news_target, MESSAGE_REACTION: _message_target}
        item = resolve[route.re](db, caller, route)
        target = (item.kind, item.rid, caller.uid)
        own = db.execute("""
            SELECT id,created_at FROM reactions WHERE reactable_type=? AND reactable_id=? AND user_id=?
        """, target).fetchone()
        version = revision(None, url, caller.uid, item, tuple(own) if own else None)
        if submitted != version:
            return _confirmation(session, url, item, version, own, submitted is not None)
        if operation is WriteOperation.REMOVE_REACTION and own:
            db.execute("""
                DELETE FROM reactions WHERE reactable_type=? AND reactable_id=? AND user_id=? AND id=?
            """, (*target, own["id"]))
        elif operation is WriteOperation.ADD_REACTION and not own:
            stamp = datetime.now(UTC).replace(tzinfo=None).isoformat(" ", timespec="microseconds")
            db.execute("""
                INSERT INTO reactions(reactable_type,reactable_id,user_id,created_at,updated_at) VALUES(?,?,?,?,?)
            """, (*target, stamp, stamp))
        else:
            raise InvalidProjectQuery
    return WriteResponse(302, location=item.back.encode())
