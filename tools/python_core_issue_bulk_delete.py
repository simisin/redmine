# SPDX-License-Identifier: GPL-2.0-or-later
"""Review a bounded issue deletion before accepting a same-origin confirmation."""

from hashlib import sha256
from html import escape
from urllib.parse import parse_qsl, urlencode

from python_catalog import MAX_VALUES, WriteOperation
from python_core_issue_bulk_form import STYLE, page, token_input
from python_core_issue_deletion import (
    apply_deletion, dependent_values, issue_required, prepare_deletion, selected_ids, selection, time_options,
)
from python_core_issue_includes import _rows
from python_core_issues import editor_snapshot
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_storage import FileChanges
from python_core_wiki_render import _start
from python_core_writes import WriteResponse, check_form_request
from python_tracker_xml_route import _text

DELETE_STYLE = STYLE + """
.warning{border-left:.3rem solid #a32a23;padding:.8rem;background:#fff3ef;color:#752520}
.actions button{background:#a32a23;color:white}fieldset label{display:block;margin:.7rem 0}
input[type=radio]{width:auto;margin-right:.4rem}li{overflow-wrap:anywhere}
"""


def _revision(db, batch, uid):
    # This token detects stale reviews. Permissions are always checked again under the write lock.
    digest = sha256(repr((uid, [row["id"] for row in batch.selected])).encode())
    for _, branch in batch.branches:
        for row in branch:
            digest.update(repr(tuple(row)).encode())
    for entry in db.execute(f"""
        SELECT id,issue_id,project_id,hours,updated_on FROM time_entries
        WHERE issue_id IN ({batch.marks}) ORDER BY id
    """, batch.ids):
        digest.update(repr(tuple(entry)).encode())
    attachments = _rows(db, f"""
        SELECT a.*,v.customized_type,v.customized_id,v.custom_field_id,v.value
        FROM attachments a LEFT JOIN custom_values v ON a.container_type='CustomValue' AND a.container_id=v.id
        WHERE (a.container_type='Issue' AND a.container_id IN ({batch.marks}))
           OR (a.container_type='CustomValue' AND a.container_id IN (
               SELECT id FROM custom_values WHERE {dependent_values(batch.marks)}))
        ORDER BY a.id
    """, batch.ids, MAX_VALUES)
    for attachment in attachments:
        digest.update(repr(tuple(attachment)).encode())
    time_files = sum(row["customized_type"] == "TimeEntry" for row in attachments)
    return digest.hexdigest(), (len(attachments) - time_files, time_files)


def _review(db, batch, revision, attachments, *, error=False, session=None):
    token = token_input(session, "/issues/bulk_delete:" + revision)
    parts = [_start("Delete issues", DELETE_STYLE), session.workspace_nav() if session else "",
             '<a href="/issues">Issues</a><h1>Delete issues</h1>']
    if error:
        parts.append('<p role="alert">Choose an available time option. A replacement issue must be in this '
                     'project and outside the deletion.</p>')
    issue_files, time_files = attachments
    parts.append(f'<p class="warning">Issues to delete permanently · {len(batch.ids)}<br>'
                 f'Attachments to remove · {issue_files}<br>All subtasks are included, even in other projects.</p>'
                 '<form action="/issues/bulk_delete" method="post">'
                 f'<input type="hidden" name="revision" value="{revision}">{token}'
                 f'<h2>Selected issues ({len(batch.selected)})</h2><ul>')
    for issue in batch.selected:
        iid = issue["id"]
        subject = escape(_text(issue["subject"], required=True))
        parts.append(f'<li><input type="hidden" name="ids[]" value="{iid}">'
                     f'<a href="/issues/{iid}">#{iid}</a> {subject}</li>')
    parts.append('</ul>')
    if time_files:
        parts.append(f'<p>Additional attachments removed with deleted time entries · {time_files}</p>')
    if batch.hours > 0:
        parts.append(f'<fieldset><legend>Logged time ({batch.hours:g} hours)</legend>'
                     '<label><input type="radio" name="todo" value="destroy" required>Delete time entries</label>')
        if not issue_required(db):
            parts.append('<label><input type="radio" name="todo" value="nullify">Keep time on each project</label>')
        if batch.pid:
            parts.append('<label><input type="radio" name="todo" value="reassign">Move time to another issue</label>'
                         '<label>Replacement issue number<input name="reassign_to_id" inputmode="numeric"></label>')
        parts.append('</fieldset>')
    else:
        parts.append(f'<p>Time entries to delete · {batch.entries}</p><input type="hidden" name="todo" value="destroy">')
    parts.append('<div class="actions"><a href="/issues">Cancel</a>'
                 '<button type="submit" name="confirm" value="1">Permanently delete issues</button></div></form>')
    return page(parts, 422 if error else 200)


def bulk_delete(path, method, credential, query, headers, body, *, host, files, session=None):
    saving = method in ("POST", "DELETE")
    if saving:
        check_form_request(headers, host)
    if (saving and query) or len(query) > 8192:
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl((body if saving else query).decode("ascii"), keep_blank_values=True,
                          strict_parsing=True, max_num_fields=105 if session else 104, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    params = selection(pairs)
    ids = selected_ids(params)
    if saving:
        if params.pop("confirm", None) != "1" or "todo" not in params:
            raise InvalidProjectQuery
        submitted = params.pop("revision", None)
        if session:
            if not submitted or not submitted.isascii():
                raise InvalidProjectQuery
            session.check_form_token("/issues/bulk_delete:" + submitted, params.pop("authenticity_token", ""))
        if params.get("reassign_to_id") == "":
            del params["reassign_to_id"]
        action, target = time_options(params)
    elif params:
        raise InvalidProjectQuery
    operation = WriteOperation.DELETE_ISSUE if saving else None
    with (FileChanges(path, files) as storage,
          editor_snapshot(path, credential, session, operation) as (db, caller)):
        batch = prepare_deletion(db, caller, ids)
        revision, attachments = _revision(db, batch, caller.user["id"])
        if not saving:
            return _review(db, batch, revision, attachments, session=session)
        if submitted != revision:
            query = urlencode({"ids[]": ids}, doseq=True)
            return page([_start("Review changes", DELETE_STYLE), '<h1>Review changes</h1>',
                         '<p role="alert">The issues or their records have changed. Nothing was deleted.</p>',
                         f'<a href="/issues/bulk_delete?{escape(query)}">Review selection again</a>'], 409)
        if session and ((attachments[0] and session.issue_files != "read+write")
                        or (attachments[1] and action == "destroy" and session.time_mode != "edit+files")):
            raise ProjectUnavailable
        if (batch.hours <= 0 and action != "destroy") or not apply_deletion(db, storage, batch, action, target):
            return _review(db, batch, revision, attachments, error=True, session=session)
        destination = f"/projects/{batch.pid}/issues" if batch.pid else "/issues"
        return WriteResponse(302, location=destination.encode())
