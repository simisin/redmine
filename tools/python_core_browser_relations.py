# SPDX-License-Identifier: GPL-2.0-or-later
"""Related issues and local browser forms for managing visible issue pairs."""

import re
from dataclasses import dataclass
from html import escape

from python_catalog import MAX_VALUES, WriteOperation
from python_core_field_forms import revision
from python_core_issue_bulk_form import page
from python_core_issue_columns import related_table
from python_core_issue_includes import RELATION_TYPES, _rows, relations_for
from python_core_issues import _marks, editor_snapshot, project_access
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_relation_writes import OTHER, _delete, _issue, _manages, _targets, create_relations
from python_core_time_html import _hidden
from python_core_wiki_render import _start
from python_core_workflow_forms import project_action, project_form
from python_core_writes import (
    WriteResponse, check_form_request, decode_body, identifier, unique_fields, validation_messages,
)

RELATION_FORM = re.compile(r"/(?:issues/(?P<issue>[1-9][0-9]{0,18})/relations|relations/(?P<id>[1-9][0-9]{0,18}))")
LABELS = {
    "relates": "Related to", "duplicates": "Duplicates", "duplicated": "Duplicated by",
    "blocks": "Blocks", "blocked": "Blocked by", "precedes": "Precedes", "follows": "Follows",
    "copied_to": "Copied to", "copied_from": "Copied from",
}
STYLE = """
nav,.add,li{display:flex;flex-wrap:wrap;align-items:center;gap:.8rem}
ul{list-style:none;padding:0}li{border-bottom:1px solid #dce4ed;padding:.65rem 0;justify-content:space-between}
li a{flex:1;min-width:min(16rem,100%);overflow-wrap:anywhere}
.add{align-items:end;background:#f2f7fa;padding:1rem;border-radius:.6rem}
.add>div{display:grid;gap:.35rem;max-width:100%}input,select,button{box-sizing:border-box;font:inherit;padding:.55rem;
max-width:100%;min-width:0;border:1px solid #8098ae;border-radius:.4rem}button{background:#115b54;color:white;
font-weight:600;cursor:pointer;border:0}li button{background:#fbe7df;color:#893614}
:focus-visible{outline:3px solid #2671ad;outline-offset:2px}[role=alert]{color:#893614}
"""


@dataclass(frozen=True)
class Peer:
    relation: int
    issue: int
    project: int
    kind: str
    delay: int | None
    subject: str
    removable: bool

    def link(self):
        delay = ""
        if self.delay is not None:
            unit = "day" if abs(self.delay) == 1 else "days"
            delay = f" ({self.delay} {unit})"
        return (f'<a href="/issues/{self.issue}">{LABELS[self.kind]} #{self.issue}{delay}'
                f' · {escape(self.subject)}</a>')


def _current(db, access, iid):
    source = _issue(db, access, iid)
    if not source:
        raise ProjectNotFound
    if not source["allowed"]:
        raise ProjectUnavailable
    manage = _manages(access, source)
    links = relations_for(db, access, [iid])[iid]
    # Fetch subjects only for peers already authorized in this snapshot.
    ids = {r["issue_to_id"] if r["issue_id"] == iid else r["issue_id"] for r in links}
    rows = {}
    if ids:
        rows = {row["id"]: row for row in _rows(db, f"""
            SELECT i.id,i.project_id,p.status,substr(i.subject,1,255) AS subject FROM issues i
            JOIN projects p ON p.id=i.project_id WHERE i.id IN ({_marks(ids)})
        """, tuple(ids), MAX_VALUES)}
    peers = []
    for r in links:
        outgoing = r["issue_id"] == iid
        other = rows[r["issue_to_id"] if outgoing else r["issue_id"]]
        kind = r["relation_type"]
        peers.append(Peer(r["id"], other["id"], other["project_id"], kind if outgoing else OTHER[kind],
                          r["delay"], other["subject"], manage or _manages(access, other)))
    return source, manage, peers


def relation_panel(db, access, iid, mode, language, thumbnails):
    _, manage, peers = _current(db, access, iid)
    edit = mode == "edit" and (manage or any(p.removable for p in peers))
    if not peers and not edit:
        return ""
    items = related_table(db, access, [(p.issue, p.link()) for p in peers], language, thumbnails)
    link = f'<a href="/issues/{iid}/relations">Manage relations</a>' if edit else ""
    return f'<section id="relations"><h2>Related issues</h2>{link}{items}</section>'


def _heading(session, iid):
    return [_start(f"Related issues · #{iid}", STYLE), session.workspace_nav(),
            f'<h1>Related issues · #{iid}</h1><a href="/issues/{iid}">Back to issue #{iid}</a>']


def _editor(session, iid, version, manage, peers):
    parts = _heading(session, iid)
    if manage:
        options = "".join(f'<option value="{key}">{LABELS[key]}</option>' for key in RELATION_TYPES)
        parts.extend([
            '<h2>Add relations</h2><p>Separate up to 100 issue numbers with commas. '
            'A delay applies to Precedes and Follows and can move scheduled dates.</p>',
            project_form(f"/issues/{iid}/relations", version, session),
            '<div class="add"><div><label for="relation-type">Relation</label>',
            f'<select id="relation-type" name="relation[relation_type]">{options}</select></div>',
            '<div><label for="targets">Issue numbers</label><input id="targets" name="relation[issue_to_id]" '
            'placeholder="#123, #456" required maxlength="2400"></div>',
            '<div><label for="delay">Delay in days</label><input id="delay" type="number" name="relation[delay]" '
            'min="-2147483648" max="2147483647" step="1"></div><button>Add relations</button></div></form>',
        ])
    parts.append("<h2>Current relations</h2>")
    if not peers:
        parts.append("<p>No visible relations.</p>")
    parts.append("<ul>")
    for peer in peers:
        parts.append(f"<li>{peer.link()}")
        if peer.removable:
            parts.append(project_form(f"/relations/{peer.relation}", version, session, "delete")
                         + _hidden("issue_id", str(iid))
                         + f'<button aria-label="Remove relation to issue {peer.issue}">Remove</button></form>')
        parts.append("</li>")
    return page(parts + ["</ul>"])


def _submission(route, session, headers, body):
    check_form_request(headers, session.host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields, max_form_fields=5)
    version = fields.pop("revision", "")
    verb = "delete" if route["id"] else "post"
    session.check_form_token(project_action(route.string, verb, version), fields.pop("authenticity_token", ""))
    if route["id"]:
        if fields.keys() != {"issue_id", "_method"} or fields["_method"] != "delete":
            raise InvalidProjectQuery
    elif fields.keys() != {"relation[issue_to_id]", "relation[relation_type]", "relation[delay]"}:
        raise InvalidProjectQuery
    return version, fields


def relation_request(path, session, route, method, query, headers, body, language):
    if query or method not in ("GET", "HEAD", "POST") or route["id"] and method != "POST":
        raise InvalidProjectQuery
    fields = {}
    operation = submitted = None
    if method == "POST":
        submitted, fields = _submission(route, session, headers, body)
        operation = WriteOperation.DELETE_RELATION if route["id"] else WriteOperation.CREATE_RELATION
    iid = identifier(route["issue"] or fields["issue_id"])
    location = f"/issues/{iid}/relations"
    with editor_snapshot(path, None, session, operation) as (db, caller):
        access = project_access(db, caller=caller)
        source, manage, peers = _current(db, access, iid)
        removable = {p.relation for p in peers if p.removable}
        if not manage and not removable:
            raise ProjectUnavailable
        version = revision(None, "relations", caller.uid, iid, source["project_id"], manage, peers)
        if submitted is None:
            return _editor(session, iid, version, manage, peers)
        if submitted != version:
            return page(_heading(session, iid) + ['<p role="alert">Relations changed. No changes were saved.</p>',
                        f'<a href="{location}">Reload relations</a>'], 409)
        if route["id"]:
            rid = identifier(route["id"])
            if rid not in removable:
                raise ProjectUnavailable
            response = _delete(db, access, caller, rid)
            if response.status != 204:
                return response
        else:
            if not manage:
                raise ProjectUnavailable
            targets = _targets(fields["relation[issue_to_id]"])
            results = create_relations(db, access, caller, source, targets, fields["relation[relation_type]"],
                                       fields["relation[delay]"])
            failed = [(i, errors) for i, (_, errors) in enumerate(results, 1) if errors]
            if failed:
                parts = _heading(session, iid)
                parts.append(f'<p role="alert">Added {len(results) - len(failed)} of {len(results)} relations.</p><ul>')
                for index, errors in failed:
                    message = " · ".join(validation_messages(db, caller.uid, language, errors))
                    parts.append(f"<li>Entry {index} — {escape(message)}</li>")
                return page(parts + [f'</ul><a href="{location}">Review relations</a>'], 422)
    return WriteResponse(302, location=f"/issues/{iid}#relations".encode())
