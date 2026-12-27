# SPDX-License-Identifier: GPL-2.0-or-later
"""Edit existing issue notes in an authenticated SQLite snapshot."""

import re
from datetime import UTC, datetime
from html import escape

from python_catalog import WriteOperation
from python_core_auth import authenticated_snapshot
from python_core_field_forms import revision
from python_core_issue_bulk_form import page
from python_core_issue_includes import MAX_ISSUE_PROSE, issue_prose
from python_core_issue_policy import flag_value
from python_core_issue_updates import visible_source
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_wiki_render import _start
from python_core_workflow_forms import project_action, project_form
from python_core_write_fields import decode_record
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

# A line break becomes CRLF and each encoded byte can take three characters.
JOURNAL_LIMIT = 6 * MAX_ISSUE_PROSE + 4096
JOURNAL_FORM = re.compile(r"/journals/(?P<id>[1-9][0-9]{0,18})(?P<edit>/edit)?")
JOURNAL_API = re.compile(r"/journals/(?P<id>[1-9][0-9]{0,18})\.(?:json|xml)")
STYLE = """
form{display:grid;gap:1rem;max-width:52rem}
textarea,button,select{font:inherit;padding:.6rem;border-radius:.4rem;border:1px solid #7792a6}
textarea{box-sizing:border-box;width:100%;resize:vertical;display:block;margin-top:.5rem}
select{max-width:100%}button{background:#115b54;color:white;cursor:pointer;margin-right:1rem}
:focus-visible{outline:3px solid #2671ad;outline-offset:2px}[role=alert]{color:#933c1b}
"""


def can_edit_note(access, pid, author):
    return access.permits(pid, "edit_issue_notes") or (
        access.uid == author and access.permits(pid, "edit_own_issue_notes")
    )


def visible_entry(db, caller, jid):
    entry = db.execute("""
        SELECT id,journalized_id,user_id,notes,private_notes,created_on,updated_on,updated_by_id
        FROM journals WHERE id=? AND journalized_type='Issue'
    """, (jid,)).fetchone()
    if entry is None:
        raise ProjectNotFound
    try:
        project, access, issue = visible_source(db, caller, entry["journalized_id"])
    except ProjectUnavailable:
        raise ProjectNotFound from None
    pid = issue["project_id"]
    if entry["private_notes"] and entry["user_id"] != access.uid and not access.permits(pid, "view_private_notes"):
        raise ProjectNotFound
    return entry, project, access, issue


def _source(db, caller, jid):
    entry, project, access, issue = visible_entry(db, caller, jid)
    pid = issue["project_id"]
    if project["status"] != 1 or not can_edit_note(access, pid, entry["user_id"]):
        raise ProjectUnavailable
    return entry, pid, access.permits(pid, "set_notes_private")


def _save(db, caller, entry, attrs, can_set_private):
    if not attrs or attrs.keys() - {"notes", "private_notes"}:
        raise InvalidProjectQuery
    notes = attrs.get("notes", entry["notes"])
    if "notes" in attrs:
        if not isinstance(notes, str):
            raise InvalidProjectQuery
        try:
            issue_prose(notes, True)
        except ValueError as exc:
            raise InvalidProjectQuery from exc
    private = entry["private_notes"]
    if can_set_private and "private_notes" in attrs:
        private = flag_value(attrs["private_notes"])
    if (notes, private, caller.uid) == (entry["notes"], entry["private_notes"], entry["updated_by_id"]):
        return
    # Clearing text preserves the journal ID, note numbering and any recorded changes.
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
    result = db.execute("""
        UPDATE journals SET notes=?,private_notes=?,updated_on=?,updated_by_id=? WHERE id=?
    """, (notes, bool(private), stamp, caller.uid, entry["id"]))
    if result.rowcount != 1:
        raise ValueError("Journal was not saved")


def update_journal(path, route, credential, headers, body):
    jid = identifier(route["id"])
    attrs = decode_record("journal", headers, body)
    with authenticated_snapshot(path, credential, operation=WriteOperation.UPDATE_JOURNAL) as (db, caller):
        entry, _, can_set_private = _source(db, caller, jid)
        _save(db, caller, entry, attrs, can_set_private)
    return 204


def _submission(session, url, headers, body):
    check_form_request(headers, session.host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields)
    version = fields.pop("revision", "")
    session.check_form_token(project_action(url, "post", version), fields.pop("authenticity_token", ""))
    if "journal[notes]" not in fields or fields.keys() - {"journal[notes]", "journal[private_notes]"}:
        raise InvalidProjectQuery
    attrs = {"notes": fields["journal[notes]"].replace("\r\n", "\n")}
    if "journal[private_notes]" in fields:
        private = fields["journal[private_notes]"]
        if private not in ("0", "1"):
            raise InvalidProjectQuery
        attrs["private_notes"] = private
    return version, attrs


def _editor(session, entry, url, version, can_set_private, back, conflict):
    title = f'Edit note · #{entry["journalized_id"]}'
    parts = [_start(title, STYLE), session.workspace_nav(), f"<h1>{title}</h1>"]
    if conflict:
        parts.append('<p role="alert">This note changed. No changes were saved.</p>'
                     f'<a href="{url}/edit">Reload note</a>')
        return page(parts, 409)
    parts.append(project_form(url, version, session))
    notes = escape(issue_prose(entry["notes"], True) or "")
    parts.append('<label for="notes">Notes</label>')
    parts.append(f'<textarea id="notes" name="journal[notes]" rows="12">\n{notes}</textarea>')
    if can_set_private:
        parts.append('<label for="privacy">Visibility</label><select id="privacy" name="journal[private_notes]">')
        for value, label in enumerate(("Issue readers", "Private")):
            selected = " selected" if entry["private_notes"] == value else ""
            parts.append(f'<option value="{value}"{selected}>{label}</option>')
        parts.append("</select>")
    elif entry["private_notes"]:
        parts.append("<strong>Private note</strong>")
    parts.append("<small>Clear the text to remove the note and keep the history entry.</small>")
    parts.append(f'<div><button type="submit">Save note</button><a href="{back}">Cancel</a></div></form>')
    return page(parts)


def journal_request(path, session, route, method, headers, body):
    jid = identifier(route["id"])
    url = f"/journals/{jid}"
    submitted = None
    if method == "POST":
        submitted, attrs = _submission(session, url, headers, body)
    with session.snapshot(path, WriteOperation.UPDATE_JOURNAL if submitted else None) as (db, caller):
        entry, pid, can_set_private = _source(db, caller, jid)
        version = revision(None, "journal", caller.uid, pid, tuple(entry), can_set_private)
        back = f'/issues/{entry["journalized_id"]}#change-{jid}'
        if submitted != version:
            return _editor(session, entry, url, version, can_set_private, back, submitted is not None)
        if ("private_notes" in attrs) != can_set_private:
            raise InvalidProjectQuery
        _save(db, caller, entry, attrs, can_set_private)
        if not attrs["notes"].strip():
            back = f'/issues/{entry["journalized_id"]}#history'
    return WriteResponse(302, location=back.encode())
