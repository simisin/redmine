# SPDX-License-Identifier: GPL-2.0-or-later
"""Review and apply browser Wiki management actions on standalone SQLite copies."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape

from python_catalog import MAX_ROWS, WriteOperation, _boolean
from python_core_content_writes import _content_settings
from python_core_field_forms import InvalidField, StaleField, related, revision
from python_core_issue_bulk_form import STYLE, page, token_input
from python_core_membership_writes import bounded_rows
from python_core_project_tree import permitted
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, permissions_for, project_roles, query_parameters,
)
from python_core_resources import resource_permissions
from python_core_role_admin import _check
from python_core_storage import FileChanges
from python_core_time_html import _hidden
from python_core_wiki import WIKI_ROOT, WIKI_TITLE, WIKI_VERSION, WikiRedirect, _page
from python_core_wiki_editor import _parents
from python_core_wiki_links import wiki_base
from python_core_wiki_render import _path, _pretty, _start
from python_core_wiki_writes import (
    ACTIONS, _access, _children, _delete, _delete_revision, _other_wiki, _protect, _rename,
)
from python_core_workflow_forms import confirm, project_action
from python_core_writes import check_form_request, decode_body, identifier, unique_fields
from python_tracker_xml_route import _text
from python_trackers_route import _id

WIKI_ADMIN_PATH = re.compile(
    WIKI_ROOT + "/" + WIKI_TITLE + r"/(?:(?P<action>rename|protect|delete)|" + WIKI_VERSION + r"/delete)"
)
OPERATIONS = {**ACTIONS, "delete": (WriteOperation.DELETE_WIKI, "delete_wiki_pages")}
ADMIN_STYLE = STYLE + """
.warning{padding:.8rem 1rem;border-left:.3rem solid #a32a23;background:#fff3ef;color:#752520}
.danger button{background:#a32a23}.check{display:flex;align-items:baseline;gap:.6rem}
fieldset{display:grid;gap:.7rem}form{min-width:0}button,select{white-space:normal}
"""


@dataclass(frozen=True)
class Impact:
    children: int
    attachments: int
    descendant_files: int
    protected: bool
    versions: int
    latest: int
    state: tuple


def _impact(db, source, item, number):
    children = _children(db, item, source.wid, True)
    ids = [item["id"], *(child["id"] for child in children)]
    marks = ",".join("?" for _ in ids)
    pages = bounded_rows(db, f"""
        SELECT p.id,p.title,p.parent_id,p.protected,p.created_on,c.id,c.version,c.updated_on
        FROM wiki_pages p LEFT JOIN wiki_contents c ON c.page_id=p.id
        WHERE p.wiki_id=? AND p.id IN ({marks}) ORDER BY p.id
    """, (source.wid, *ids), MAX_ROWS)
    if len(pages) != len(ids):
        raise ValueError("Inconsistent Wiki tree")
    files = bounded_rows(db, f"""
        SELECT id,container_id,filename,filesize,digest FROM attachments
        WHERE container_type='WikiPage' AND container_id IN ({marks}) ORDER BY id
    """, ids)
    direct = sum(row["container_id"] == item["id"] for row in files)
    key = "id" if hasattr(db, "engine") else "rowid"
    versions = bounded_rows(db, f"""
        SELECT v.{key},v.page_id,v.version,v.updated_on FROM wiki_content_versions v
        JOIN wiki_contents c ON c.id=v.wiki_content_id AND c.page_id=v.page_id
        WHERE c.page_id IN ({marks}) ORDER BY v.{key}
    """, ids)
    history = [row["version"] for row in versions if row["page_id"] == item["id"]]
    if number and number not in history:
        raise ProjectNotFound
    protected = any(_boolean(row["protected"]) for row in pages)
    return Impact(len(children), direct, len(files) - direct, protected, len(history), max(history, default=0),
                  (related(pages), related(files), related(versions)))


def _project_label(pid, name):
    return f"{_text(name, required=True)} (#{pid})"


def _destinations(db, caller, protected):
    """Only list active Wikis visible to a member with rename rights."""
    args = () if caller.admin else (caller.uid,)
    member = "" if caller.admin else "AND EXISTS (SELECT 1 FROM members WHERE project_id=p.id AND user_id=?)"
    rows = bounded_rows(db, f"""
        SELECT w.id,p.id AS project_id,p.name FROM wikis w JOIN projects p ON p.id=w.project_id
        WHERE p.status=1 AND EXISTS (SELECT 1 FROM enabled_modules WHERE project_id=p.id AND name='wiki')
        {member} ORDER BY lower(p.name),p.id
    """, args, MAX_ROWS)
    roles = project_roles(db, [r["project_id"] for r in rows], caller)
    choices = {}
    for row in rows:
        pid = _id(row["project_id"])
        grants = permissions_for([r for r in roles[pid] if not r["builtin"] and r["user_id"] == caller.uid])
        if caller.admin or ({"view_wiki_pages", "rename_wiki_pages"} <= grants and
                            (not protected or "protect_wiki_pages" in grants)):
            choices[_id(row["id"])] = _project_label(pid, row["name"])
    return choices


def _options(items, selected):
    return "".join(f'<option value="{key}"{" selected" if key == selected else ""}>{escape(label)}</option>'
                   for key, label in items.items())


def _parent_options(choices, selected=None):
    return _options({option["id"]: option["title"].replace("_", " ") for option in choices}, selected)


def _form(session, url, stamp):
    token = token_input(session, project_action(url, "post", stamp))
    return f'<form method="post" action="{escape(url)}">' + _hidden("revision", stamp) + token


def _submit(label, back, *, destructive=False):
    style = "actions danger" if destructive else "actions"
    return (f'<div class="{style}"><button type="submit">{label}</button>'
            f'<a href="{escape(back)}">Cancel</a></div></form>')


def _rename_form(parts, db, caller, source, target, item, url, back, opening, parents, can_rename, manage, impact):
    moving = source.wid != target.wid
    if can_rename:
        choices = {}
        if not impact.protected or permitted(db, caller, source.pid, "protect_wiki_pages"):
            choices = _destinations(db, caller, impact.protected)
        if len(choices) > 1:
            parts.append(f'<form method="get" action="{escape(url)}"><label>Destination project'
                         f'<select name="wiki_id">{_options(choices, target.wid)}</select></label>'
                         '<div><button type="submit">Select destination</button></div></form>')
    parts.append(opening)
    if can_rename:
        name = escape(_project_label(target.pid, target.project["name"]))
        parts.append(f'<fieldset><legend>Save in {name}</legend>' + _hidden("wiki_id", target.wid))
        if moving:
            parts.append(f'<p class="warning">Descendants · {impact.children}<br>'
                         f'Attachments in this branch · {impact.attachments + impact.descendant_files}<br>'
                         'This moves the page and its descendants. Branches with conflicting titles stay '
                         'in the original Wiki.</p>')
        parent = None if moving else item["parent_id"]
        parts.append(f'<label>Title<input name="title" maxlength="255" required value="{_pretty(item["title"])}"></label>'
                     '<label>Parent page<select name="parent_id"><option value="">No parent</option>'
                     f'{_parent_options(parents, parent)}</select></label>')
        parts.append(_check("redirect_existing_links", "1", "Redirect existing links", True) + "</fieldset>")
    if manage:
        parts.append(_check("is_start_page", "1", "Make this the start page", item["title"] == target.wiki["start_page"]))
    if moving:
        parts.append(confirm("Move this page to the selected project"))
    parts.append(_submit("Save changes", back))


def _rename_fields(fields, source, target, can_rename, manage):
    attrs = {}
    if can_rename:
        if not {"title", "parent_id", "wiki_id"} <= fields.keys():
            raise InvalidProjectQuery
        attrs = {key: fields.pop(key) for key in ("title", "parent_id", "wiki_id")}
        if not attrs["title"].strip():
            raise InvalidField("Enter a page title.")
        attrs["redirect_existing_links"] = fields.pop("redirect_existing_links", "0")
        if attrs["redirect_existing_links"] not in ("0", "1"):
            raise InvalidProjectQuery
    if manage:
        attrs["is_start_page"] = fields.pop("is_start_page", "0")
        if attrs["is_start_page"] not in ("0", "1"):
            raise InvalidProjectQuery
    if source.wid != target.wid and fields.pop("confirm", "") != "1":
        raise InvalidField("Confirm the destination before moving the page.")
    if fields:
        raise InvalidProjectQuery
    return attrs


def _deletion_form(parts, back, opening, impact, number, parents, files_enabled):
    final = number and impact.versions == 1
    if final:
        message = "This is the final revision. Deleting it also deletes the page and its attachments."
    elif number == impact.latest:
        message = "Deleting this revision restores the previous available revision as the current page."
    elif number:
        message = "This permanently deletes the selected revision. The current page stays unchanged."
    else:
        message = "This permanently deletes the page and its revision history."
    parts.append(f'<p class="warning">{message}</p>')
    if (not number or final) and not files_enabled and impact.attachments:
        parts.append(f'<p role="alert">This page has {impact.attachments} attachments. '
                     'Enable Wiki file editing to remove them.</p><a href="' + escape(back) + '">Cancel</a>')
        return
    parts.append(opening)
    if not number or final:
        parts.append(f'<p>Page attachments · {impact.attachments}<br>Descendants · {impact.children}'
                     f'<br>Attachments on descendants · {impact.descendant_files}</p>')
        if final and impact.children:
            parts.append("<p>Direct children will become top-level pages.</p>")
        elif impact.children:
            parts.append('<fieldset><legend>Child pages</legend><label>Action<select name="todo">'
                         '<option value="nullify">Keep children as top-level pages</option>')
            if files_enabled or not impact.descendant_files:
                parts.append('<option value="destroy">Delete all descendants and their attachments</option>')
            else:
                parts.append('<option disabled>Deleting all descendants requires Wiki file editing</option>')
            if parents:
                parts.append('<option value="reassign">Choose a new parent</option>')
            parts.append('</select></label>')
            if parents:
                parts.append('<label>New parent<select name="reassign_to_id"><option value="">Select a page</option>'
                             f'{_parent_options(parents)}</select></label>')
            parts.append("</fieldset>")
    label = "Delete revision" if number else "Delete page"
    parts.append(confirm("I understand this deletion is permanent") + _submit(label, back, destructive=True))


def _deletion_fields(fields, impact, number):
    if fields.pop("confirm", "") != "1":
        raise InvalidField("Confirm the deletion before continuing.")
    options = {}
    if not number and impact.children:
        action = fields.pop("todo", None)
        if action not in ("nullify", "destroy", "reassign"):
            raise InvalidProjectQuery
        options["todo"] = action
        parent = fields.pop("reassign_to_id", "")
        if action == "reassign":
            if not parent:
                raise InvalidField("Choose a new parent for the child pages.")
            options["reassign_to_id"] = parent
    if fields:
        raise InvalidProjectQuery
    return options


def _back(project, item):
    return wiki_base(project) + _path(_text(item["title"], required=True))


def _redirect(url):
    return WikiRedirect(url.encode("ascii"))


def _review(db, caller, session, storage, source, item, action, number, selection, fields):
    grants = resource_permissions(db, source.project, "wiki", caller)
    if number and "view_wiki_edits" not in grants:
        raise ProjectUnavailable
    can_protect = permitted(db, caller, source.pid, "protect_wiki_pages")
    protected = _boolean(db.execute("SELECT protected FROM wiki_pages WHERE id=?", (item["id"],)).fetchone()[0])
    if protected and not can_protect:
        raise ProjectUnavailable
    back = _back(source.project, item)
    url = back + (f"/{number}/delete" if number else "/" + action)
    submitted = None
    if fields is not None:
        submitted = fields.pop("revision", "")
        session.check_form_token(project_action(url, "post", submitted), fields.pop("authenticity_token", ""))
    hooks = _content_settings(db).get("webhooks_enabled") == "1"
    title = {"protect": "Unprotect" if protected else "Protect", "rename": "Page settings",
             "delete": "Delete page", "destroy_version": f"Delete revision {number}"}[action]
    parts = [_start(title, ADMIN_STYLE), session.workspace_nav(),
             f'<a href="{escape(back)}">{_pretty(item["title"])}</a><h1>{title}</h1>']
    state = (source.pid, source.wid, source.wiki["start_page"], tuple(item), protected)
    if action == "protect":
        stamp = revision(submitted, state)
        if fields is None:
            message = ("Allow users with editing rights to update this page." if protected else
                       "Restrict changes to users with permission to protect Wiki pages.")
            parts.extend([f"<p>{message}</p>", _form(session, url, stamp), _submit(title + " page", back)])
            return page(parts)
        if fields:
            raise InvalidProjectQuery
        _protect(db, source, item, not protected, hooks)
        return _redirect(back)

    impact = _impact(db, source, item, number)
    if action == "rename":
        can_rename = permitted(db, caller, source.pid, "rename_wiki_pages")
        target = source
        if selection is not None and identifier(selection) != source.wid:
            if not can_rename:
                raise ProjectUnavailable
            target = _other_wiki(db, caller, identifier(selection), "rename_wiki_pages")
            resource_permissions(db, target.project, "wiki", caller)
            if impact.protected and (not can_protect or not permitted(db, caller, target.pid, "protect_wiki_pages")):
                raise ProjectUnavailable
        manage = permitted(db, caller, target.pid, "manage_wiki")
        parents = _parents(db, target.wid, item["id"]) if can_rename else []
        stamp = revision(submitted, state, impact.state, target.pid, target.wid, target.project["name"],
                         target.wiki["start_page"], parents, can_rename, manage)
        if fields is None:
            _rename_form(parts, db, caller, source, target, item, url, back, _form(session, url, stamp),
                         parents, can_rename, manage, impact)
            return page(parts)
        attrs = _rename_fields(fields, source, target, can_rename, manage)
        result = _rename(db, storage, caller, source, item, protected, attrs, hooks)
        if not result:
            raise InvalidField("Choose a unique page title and a parent outside this branch.")
        destination, saved = result
        if destination.wid != target.wid:
            raise ProjectUnavailable
        return _redirect(_back(destination.project, saved))

    parents = _parents(db, source.wid, item["id"]) if impact.children and not number else []
    stamp = revision(submitted, state, impact.state, parents)
    if fields is None:
        _deletion_form(parts, back, _form(session, url, stamp), impact, number, parents, storage.root is not None)
        return page(parts)
    options = _deletion_fields(fields, impact, number)
    removing_page = not number or impact.versions == 1
    if removing_page and storage.root is None and (
            impact.attachments or options.get("todo") == "destroy" and impact.descendant_files):
        raise ProjectUnavailable
    if number:
        _delete_revision(db, storage, source, item, number, hooks, can_protect)
        if not removing_page:
            return _redirect(back + "/history")
    else:
        _delete(db, storage, source, item, options, hooks, datetime.now(UTC), can_protect)
    return _redirect(wiki_base(source.project) + "index")


def wiki_admin(path, session, route, method, query, headers, body, files):
    action = route["action"] or "destroy_version"
    number = identifier(route["version"]) if route["version"] else None
    operation, *permissions = OPERATIONS[action]
    fields = None
    if method == "POST":
        check_form_request(headers, session.host)
        if query:
            raise InvalidProjectQuery
        fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields)
        selection = fields.get("wiki_id") if action == "rename" else None
    else:
        operation = None
        selection = query_parameters(query, {"wiki_id"} if action == "rename" else set()).get("wiki_id")
    try:
        with FileChanges(path, files) as storage, session.snapshot(path, operation) as (db, caller):
            source = _access(db, caller, route["key"], *permissions)
            item = _page(db, source.wid, route["title"])
            if not item:
                raise ProjectNotFound
            return _review(db, caller, session, storage, source, item, action, number, selection, fields)
    except (StaleField, InvalidField) as exc:
        stale = isinstance(exc, StaleField)
        message = "This page or its related data changed. Reopen the form to review it again." if stale else str(exc)
        return page([_start("Wiki", ADMIN_STYLE), session.workspace_nav(), f'<p role="alert">{escape(message)}</p>',
                     f'<a href="{escape(_back(source.project, item))}">Return to page</a>'], 409 if stale else 422)
