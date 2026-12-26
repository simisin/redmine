# SPDX-License-Identifier: GPL-2.0-or-later
"""Signed-in issue and journal reactions on the shared Redmine schema."""

import re
from collections import defaultdict
from datetime import UTC, datetime
from html import escape

from python_catalog import WriteOperation
from python_core_field_forms import revision
from python_core_issue_bulk_form import page
from python_core_issue_includes import visible_journal
from python_core_issue_updates import visible_source
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, assignees
from python_core_users import principal_scope
from python_core_wiki_render import _start
from python_core_workflow_forms import project_action, project_form
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

REACTION_FORM = re.compile(r"/issues/(?P<issue>[1-9][0-9]{0,18})(?:/journals/(?P<journal>[1-9][0-9]{0,18}))?/reaction")
STYLE = """
blockquote,p{overflow-wrap:anywhere}
button{font:inherit;font-weight:600;color:white;background:#125954;cursor:pointer;
padding:.6rem 1rem;border:0;border-radius:.5rem}
:focus-visible{outline:3px solid #2671ad;outline-offset:2px}
[role=alert]{color:#933c1b}
"""


def _enabled(db):
    rows = db.execute("SELECT CAST(value AS INTEGER)>0 FROM settings WHERE name='reactions_enabled' LIMIT 2").fetchall()
    return not rows or (len(rows) == 1 and rows[0][0] == 1)


def _buttons(db, caller, visibility, kind, items, parent, editable):
    if not items:
        return
    scope, args = visibility
    marks = ",".join("?" for _ in items)
    # Apply user visibility before counting. The viewer may be outside the ten newest names.
    rows = db.execute(f"""
        SELECT * FROM (
            SELECT r.reactable_id,r.user_id,
                   count(*) OVER (PARTITION BY r.reactable_id) AS total,
                   max(r.user_id=?) OVER (PARTITION BY r.reactable_id) AS mine,
                   row_number() OVER (PARTITION BY r.reactable_id ORDER BY r.id DESC) AS position
            FROM reactions r JOIN users u ON u.id=r.user_id
            WHERE r.reactable_type=? AND r.reactable_id IN ({marks})
              AND u.type='User' AND (? OR u.status=1) AND ({scope})
        ) WHERE position<=10 ORDER BY reactable_id,position
    """, (caller.uid, kind, *(item["id"] for item in items), caller.admin, *args)).fetchall()
    names = assignees(db, {r["user_id"] for r in rows})
    by_id = defaultdict(list)
    for row in rows:
        by_id[row["reactable_id"]].append(row)
    for item in items:
        group = by_id[item["id"]]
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
            url = f'{parent}/{item["id"]}/reaction'
            item["reaction"] = f'<a class="{css}" href="{url}"{title}>{text}</a>'
        else:
            item["reaction"] = f'<span class="{css}"{title}>{text}</span>'


def prepare_reactions(db, caller, issue, mode):
    if not _enabled(db):
        return
    editable = mode == "edit" and db.execute(
        "SELECT 1 FROM projects WHERE id=? AND status=1", (issue["project"]["id"],)
    ).fetchone() is not None
    visibility = principal_scope(db, caller)
    _buttons(db, caller, visibility, "Issue", [issue], "/issues", editable)
    _buttons(db, caller, visibility, "Journal", issue["journals"], f'/issues/{issue["id"]}/journals', editable)


def _submission(session, url, headers, body):
    check_form_request(headers, session.host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields, max_form_fields=3)
    verb = fields.pop("_method", "post")
    if verb not in ("post", "delete") or fields.keys() != {"revision", "authenticity_token"}:
        raise InvalidProjectQuery
    session.check_form_token(project_action(url, verb, fields["revision"]), fields["authenticity_token"])
    operation = WriteOperation.REMOVE_REACTION if verb == "delete" else WriteOperation.ADD_REACTION
    return operation, fields["revision"]


def reaction_request(path, session, route, method, query, headers, body):
    if query or method not in ("GET", "HEAD", "POST"):
        raise InvalidProjectQuery
    iid = identifier(route["issue"])
    jid = identifier(route["journal"]) if route["journal"] else None
    url = route.string
    back = f"/issues/{iid}" + (f"#change-{jid}" if jid else "")
    operation = submitted = None
    if method == "POST":
        operation, submitted = _submission(session, url, headers, body)
    with session.snapshot(path, operation) as (db, caller):
        project, access, issue = visible_source(db, caller, iid)
        if project["status"] != 1 or not _enabled(db):
            raise ProjectUnavailable
        entry = None
        if jid:
            entry = visible_journal(db, access, issue, jid)
            if not entry or not ((entry["notes"] or "").strip() or entry["details"]):
                raise ProjectNotFound
        target = ("Journal" if jid else "Issue", jid or iid, caller.uid)
        own = db.execute("""
            SELECT id,created_at FROM reactions WHERE reactable_type=? AND reactable_id=? AND user_id=?
        """, target).fetchone()
        version = revision(None, url, project["id"], target, issue["subject"], entry, tuple(own) if own else None)
        if not submitted or submitted != version:
            title = f"Reaction to issue #{iid}" + (" · History" if entry else "")
            parts = [_start(title, STYLE), session.workspace_nav(), f"<h1>{title}</h1>",
                     f'<p><a href="{back}">Back to issue #{iid}</a></p>']
            if submitted:
                parts.append('<p role="alert">The issue or your reaction changed. Reload the issue before trying again.</p>')
                return page(parts, 409)
            parts.append(f'<p>{escape(issue["subject"])}</p>')
            if entry:
                note = (entry["notes"] or "").strip()
                excerpt = note[:240] + ("…" if len(note) > 240 else "")
                parts.append(f"<blockquote>{escape(excerpt) or 'Issue changes without a note'}</blockquote>")
            parts.append(project_form(url, version, session, "delete" if own else "post"))
            parts.append("<button>Remove like</button></form>" if own else "<button>Like</button></form>")
            return page(parts)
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
    return WriteResponse(302, location=back.encode())
