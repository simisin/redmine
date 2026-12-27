# SPDX-License-Identifier: GPL-2.0-or-later
"""Browser comparisons and quoted replies for visible issue history."""

import json
import re
import secrets
from dataclasses import dataclass, replace
from html import escape

from python_catalog import WriteOperation
from python_core_field_forms import revision
from python_core_issue_bulk_form import page
from python_core_issue_includes import MAX_ISSUE_PROSE, _journal_details, issue_prose
from python_core_issue_moves import allowed
from python_core_issue_updates import apply_update, issue_source
from python_core_journal_editor import STYLE, visible_entry
from python_core_locale import anonymous_locale, label, language_settings
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, query_parameters
from python_core_storage import FileChanges
from python_core_wiki_diff import diff_html
from python_core_wiki_render import _start
from python_core_workflow_forms import project_action, project_form
from python_core_writes import WriteResponse, check_form_request, decode_body, identifier, unique_fields

JOURNAL_DIFF = re.compile(r"/journals/(?P<id>[1-9][0-9]{0,18})/diff")
QUOTE_FORM = re.compile(r"/issues/(?P<id>[1-9][0-9]{0,18})/quoted(?P<reply>/reply)?")
DIFF_STYLE = """
.text-diff{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f7fa;padding:1rem}
.diff_out{background:#fce1dc;color:#782619;text-decoration:line-through}
.diff_in{background:#d1f6ea;color:#124c45;text-decoration:underline}
"""


def journal_diff(path, session, route, query, language):
    jid = identifier(route["id"])
    params = query_parameters(query, {"detail_id"})
    did = identifier(params["detail_id"]) if "detail_id" in params else None
    with session.snapshot(path) as (db, caller):
        entry, project, access, issue = visible_entry(db, caller, jid)
        details = _journal_details(db, access, access.roles[project["id"]], [entry], extended_prose=True, links=True)
        change = next((d for d in details[jid] if "detail_id" in d and (
            d["detail_id"] == did if did else d["property"] == "attr" and d["name"] == "description"
        )), None)
        if not change:
            raise ProjectNotFound
        author = access.resolve_names(db, language_settings(db), language)({entry["user_id"]})[entry["user_id"]]
        iid = issue["id"]
        field = "Description"
        if change["property"] == "cf":
            field = db.execute("SELECT name FROM custom_fields WHERE id=?", (change["name"],)).fetchone()[0]
    title = f"#{iid} · {field}"
    before, after = change["old_value"] or "", change["new_value"] or ""
    try:
        comparison = f'<pre class="text-diff">{diff_html(before, after)}</pre>'
    except ValueError:
        # Highly repetitive prose can exceed the bounded word comparison budget.
        comparison = (f'<h2>Before</h2><pre class="text-diff">{escape(before)}</pre>'
                      f'<h2>After</h2><pre class="text-diff">{escape(after)}</pre>')
    return page([_start(title, DIFF_STYLE), session.workspace_nav(), f"<h1>{escape(title)}</h1>",
                 f'<p>{escape(author["name"])} · {escape(entry["created_on"])}</p>',
                 comparison,
                 f'<a href="/issues/{iid}#change-{jid}">Back to issue #{iid}</a>'])


def _elide_pre(text):
    parts = []
    offset = 0
    while (start := text.find("<pre>", offset)) >= 0:
        end = text.find("</pre>", start + 5)
        if end < 0:
            break
        parts.extend((text[offset:start], "[...]"))
        offset = end + 6
    return "".join(parts) + text[offset:]


@dataclass(frozen=True)
class Source:
    text: str
    heading: str
    private: bool
    can_set_private: bool
    version: str

    def draft(self, excerpt):
        if excerpt.strip():
            if excerpt not in self.text:
                raise InvalidProjectQuery
            text = excerpt
        else:
            text = _elide_pre(self.text.strip())
        return self.heading + "\n> " + text.replace("\n", "\n> ") + "\n\n"


def _source(db, access, issue, jid, language):
    pid, iid = issue["project_id"], issue["id"]
    if not allowed(access, issue, "add_issue_notes"):
        raise ProjectUnavailable
    can_set_private = access.permits(pid, "set_notes_private")
    private = False
    index = None
    text, uid, stamp = issue["description"], issue["author_id"], issue["updated_on"]
    if jid:
        # Number every entry before restricting the result to one visible source.
        row = db.execute("""
            SELECT j.user_id,j.updated_on,j.notes,j.private_notes,numbered.position
            FROM (
                SELECT id,row_number() OVER (ORDER BY created_on,id) AS position
                FROM journals WHERE journalized_type='Issue' AND journalized_id=?
            ) numbered JOIN journals j ON j.id=numbered.id
            WHERE j.id=? AND (j.private_notes=FALSE OR j.user_id=? OR ?)
        """, (iid, jid, access.uid, access.permits(pid, "view_private_notes"))).fetchone()
        if not row:
            raise ProjectNotFound
        private = bool(row["private_notes"])
        if private and not can_set_private:
            raise ProjectUnavailable
        text, uid, stamp, index = row["notes"], row["user_id"], row["updated_on"], row["position"]
    text = (issue_prose(text, True) or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise ProjectNotFound
    settings = language_settings(db)
    author = access.resolve_names(db, settings, language)({uid})[uid]["name"]
    key = "text_user_wrote_in" if jid else "text_user_wrote"
    heading = label(anonymous_locale(settings, b""), key).replace("%{link}", f"#note-{index}").replace("%{value}", author)
    version = revision(None, "quote", access.uid, pid, iid, issue["lock_version"], jid, uid, stamp,
                       text, heading, private, can_set_private)
    return Source(text, heading, private, can_set_private, version)


def _compose(session, source, iid, suffix, notes, error="", private=False):
    title = f"Quote and reply · #{iid}"
    base = f"/issues/{iid}/quoted"
    nonce = secrets.token_urlsafe(24)
    parts = [_start(title, STYLE), session.workspace_nav(), f"<h1>{title}</h1>"]
    if error:
        parts.append(f'<p role="alert">{escape(error)}</p>')
    if not error and len(notes.encode()) > MAX_ISSUE_PROSE:
        parts.append('<p role="alert">The draft exceeds 48 KiB. Select a shorter passage before posting.</p>')
    parts += [project_form(base + suffix, source.version, session),
              '<label for="quote">Original text</label>',
              f'<textarea id="quote" name="quote" rows="6">\n{escape(source.text)}</textarea>',
              '<small>Select a passage or trim the original to an excerpt. Rebuilding replaces your draft.</small>',
              '<input type="hidden" name="keep_private" value="1">' if source.can_set_private and not source.private else "",
              '<button type="submit">Rebuild quote</button></form>',
              project_form(base + "/reply" + suffix, source.version, session),
              '<label for="reply">Reply with quote</label>',
              f'<textarea id="reply" name="notes" rows="12" required>\n{escape(notes)}</textarea>']
    if source.private:
        parts.append("<strong>Replies to private notes stay private.</strong>")
    elif source.can_set_private:
        checked = " checked" if private else ""
        parts.append(f'<label><input type="checkbox" name="private_notes" value="1"{checked}> Private notes</label>')
    parts += [f'<div><button type="submit">Post reply</button><a href="/issues/{iid}">Cancel</a></div></form>',
              f'<script nonce="{nonce}">',
              """const source = document.getElementById("quote");
source.form.addEventListener("submit", () => {
  const privacy = document.querySelector("input[name=private_notes]");
  if (privacy) source.form.elements.keep_private.value = privacy.checked ? "1" : "0";
  if (source.selectionEnd > source.selectionStart) {
    source.value = source.value.slice(source.selectionStart, source.selectionEnd);
  }
});</script>"""]
    doc = page(parts, 422 if error else 200)
    return replace(doc, policy=doc.policy + f"; script-src 'nonce-{nonce}'".encode())


def quote_request(path, session, route, method, query, headers, body, language):
    iid = identifier(route["id"])
    params = query_parameters(query, {"journal_id"})
    jid = identifier(params["journal_id"]) if "journal_id" in params else None
    suffix = f"?journal_id={jid}" if jid else ""
    save = bool(route["reply"])
    version = None
    fields = {}
    if method == "POST":
        check_form_request(headers, session.host)
        fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields)
        version = fields.pop("revision", "")
        session.check_form_token(project_action(route.string + suffix, "post", version),
                                 fields.pop("authenticity_token", ""))
        if save:
            if "notes" not in fields or fields.keys() - {"notes", "private_notes"}:
                raise InvalidProjectQuery
        elif "quote" not in fields or fields.keys() - {"quote", "keep_private"}:
            raise InvalidProjectQuery
    with (FileChanges(path, None) as storage,
          session.snapshot(path, WriteOperation.UPDATE_ISSUE if save else None) as (db, caller)):
        project, access, issue = issue_source(db, caller, iid)
        source = _source(db, access, issue, jid, language)
        if version is not None and version != source.version:
            return page([_start("Reply conflict"), session.workspace_nav(),
                         '<p role="alert">The issue or source changed. No reply was posted.</p>',
                         f'<a href="/issues/{iid}">Reload issue</a>'], 409)
        if not save:
            excerpt = fields.get("quote", "").replace("\r\n", "\n")
            if "keep_private" in fields and (not source.can_set_private or source.private or fields["keep_private"] not in ("0", "1")):
                raise InvalidProjectQuery
            draft = source.draft("" if excerpt == source.text else excerpt)
            return _compose(session, source, iid, suffix, draft, private=fields.get("keep_private") == "1")
        if "private_notes" in fields and (source.private or not source.can_set_private or fields["private_notes"] != "1"):
            raise InvalidProjectQuery
        notes = fields["notes"].replace("\r\n", "\n")
        attrs = {"notes": notes, "lock_version": issue["lock_version"]}
        if source.private or "private_notes" in fields:
            attrs["private_notes"] = True
        if not notes.strip() or len(notes.encode()) > MAX_ISSUE_PROSE:
            error = "Enter a reply of up to 48 KiB. Select a shorter excerpt if needed."
        else:
            result = apply_update(db, storage, caller, project, access, issue, attrs, language, "json", editor=True)
            if result.status == 204:
                return WriteResponse(302, location=f"/issues/{iid}#history".encode())
            if result.status != 422:
                return result
            error = " ".join(json.loads(result.body)["errors"])
        return _compose(session, source, iid, suffix, notes, error, "private_notes" in fields)
