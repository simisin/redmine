# SPDX-License-Identifier: GPL-2.0-or-later
"""Create standalone Redmine issues inside the authenticated transaction."""

from dataclasses import dataclass
from datetime import UTC, datetime
import re
import sqlite3

import python_core_issue_copy as copying
from python_catalog import WriteOperation, document
from python_core_content_writes import _authorize, _bind, _uploads
from python_core_field_files import FieldFiles
from python_core_issue_includes import issue_includes
from python_core_issue_mail import enqueue as enqueue_mail, enqueue_update, mail_enabled
from python_core_issue_new import check_creation, creation_settings, source_current
from python_core_issue_policy import board_slots, values_for, workflow
from python_core_issues import editor_snapshot, Access, access_for_projects, issue_item, issue_row
from python_core_issue_tree import IssueTree, _visible
from python_core_journals import auto_watchers
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, global_permission, query_parameters,
)
from python_core_server import Writer
from python_core_storage import FileChanges
from python_core_time_policy import local_day
from python_core_watchers import MAX_USERS, eligible_watcher, insert_watcher
from python_core_webhooks import enqueue_issue
from python_core_write_fields import decode_creation, prepare_fields, save_fields
from python_core_writes import FieldError, WriteResponse, identifier, validation_errors


def _watchers(db, access, pid, iid, assigned, requested, *, strict=False):
    if access.permits(pid, "add_issue_watchers"):
        if not isinstance(requested, list) or len(requested) > MAX_USERS:
            raise InvalidProjectQuery
        for uid in dict.fromkeys(identifier(v) for v in requested if v not in ("", None)):
            if eligible_watcher(db, iid, access.caller, uid):
                insert_watcher(db, iid, uid)
            elif strict:
                raise ProjectUnavailable
    auto_watchers(db, access.uid, iid, assigned, "issue_created")


def _insert(db, pid, uid, tracker, status, values, now, version):
    stamp = now.strftime("%Y-%m-%d %H:%M:%S.%f")
    iid = db.execute("""
        INSERT INTO issues(project_id,tracker_id,status_id,author_id,subject,description,priority_id,
            assigned_to_id,category_id,fixed_version_id,start_date,due_date,estimated_hours,done_ratio,
            is_private,parent_id,lft,rgt,lock_version,created_on,updated_on,closed_on)
        VALUES(:pid,:tracker,:status,:uid,:subject,:description,:priority_id,:assigned_to_id,:category_id,
            :fixed_version_id,:start_date,:due_date,:estimated_hours,:done_ratio,:is_private,:parent_id,1,2,:version,:stamp,:stamp,:closed)
    """, dict(values, pid=pid, uid=uid, tracker=tracker["id"], status=status["id"], stamp=stamp,
              version=version + int(not values["parent_id"]), closed=stamp if status["is_closed"] else None)).lastrowid
    db.execute("UPDATE issues SET root_id=? WHERE id=?", (iid, iid))
    return iid


def create_issue(path, route, method, credential, query, headers, body, language, *, files, host, thumbnails, editor=False, session=None):
    params = query_parameters(query, {"project_id", "include"} | copying.OPTIONS)
    requested = issue_includes(params.get("include", ""), True)
    if method != "POST" or requested - {"watchers", "attachments"}:
        raise InvalidProjectQuery
    attrs = decode_creation(headers, body, params, copying.OPTIONS)
    copying_issue = "copy_from" in params
    if editor and (query or "include" in params or not copying_issue and "lock_version" in attrs):
        raise InvalidProjectQuery
    if attrs.get("notes") or attrs.keys() & copying.OPTIONS or (params.keys() & copying.OPTIONS and not copying_issue):
        raise InvalidProjectQuery
    keys = [str(v) for v in (route["key"], params.get("project_id"), attrs.get("project_id")) if v is not None]
    if keys and (len(set(keys)) != 1 or not re.fullmatch("[a-zA-Z0-9_-]{1,100}", keys[0])):
        raise InvalidProjectQuery
    fmt = route["format"]
    origin = "https://" + host.decode("ascii")
    operation = WriteOperation.COPY_ISSUE if copying_issue else WriteOperation.CREATE_ISSUE
    with (FileChanges(path, files) as storage,
          editor_snapshot(path, credential, session, operation) as (db, caller)):
        try:
            if not keys:
                raise ProjectNotFound
            project, roles = _authorize(db, caller, keys[0], "issue_tracking", "add_issues")
        except ProjectNotFound:
            if route["key"] or "project_id" in params:
                raise
            if not global_permission(db, caller, "add_issues"):
                raise ProjectUnavailable from None
            errors = [FieldError(name, "blank") for name in ("project", "tracker", "status")]
            if not attrs.get("subject"):
                errors.insert(0, FieldError("subject", "blank"))
            return validation_errors(db, caller.user["id"], language, errors, fmt)
        pid = project["id"]
        hours = db.execute("SELECT 1 FROM enabled_modules WHERE project_id=? AND name='time_tracking'", (pid,))
        access = access_for_projects(db, [pid], caller, issue_projects={pid},
                                     time_projects={pid} if hours.fetchone() else set())
        settings = creation_settings(db)
        now = datetime.now(UTC)
        # The controller decides watcher inheritance before assigning issue.project_id.
        if route["key"]:
            params["project_id"] = route["key"]
        creation = Creation(db, storage, project, access, roles, settings, params, now, editor)
        sources = copying.sources(db, caller, params) if copying_issue else [None]
        if editor and not source_current(sources[0], attrs.pop("lock_version", None)):
            return WriteResponse(409)
        errors = []
        created = creation.save_tree(sources, attrs, errors)
        if errors:
            return validation_errors(db, access.uid, language, errors, fmt)
        creation.notify(created)
        iid = created[0].id
        if editor:
            return WriteResponse(201, location=f"{origin}/issues/{iid}".encode())
        item = issue_item(db, iid, access, language=language, requested=requested, created_row=created[0].initial,
                          origin=origin, thumbnails=thumbnails)
        return WriteResponse(201, document("issue", item, fmt), f"{origin}/issues/{iid}".encode())


@dataclass
class CreatedIssue:
    id: int
    tree: IssueTree
    initial: sqlite3.Row | None = None
    link: tuple[int, int] | None = None


@dataclass
class Creation:
    db: sqlite3.Connection
    storage: FileChanges | None
    project: sqlite3.Row
    access: Access
    roles: list
    settings: dict
    params: dict
    now: datetime
    editor: bool = False

    def save_tree(self, sources, attrs, errors, *, notes=""):
        created, ids = [], {}
        for index, source in enumerate(sources):
            parent = None
            if index:
                parent = ids.get(source["parent_id"])
                if not parent or not _visible(self.db, self.access.caller, source):
                    continue
            saved = self.save(source, {} if index else attrs, parent, [] if index else errors,
                              notes="" if index else notes)
            if not saved:
                # Rails skips invalid children and their descendants.
                if index:
                    continue
                return []
            created.append(saved)
            if source:
                ids[source["id"]] = saved.id
        return created

    def save(self, source, attrs, parent, errors, *, notes=""):
        db, access, settings = self.db, self.access, self.settings
        pid, uid = self.project["id"], access.uid
        child = parent is not None
        tracker, status, rules, _ = workflow(db, access, pid, attrs, errors, source=source, child=child)
        if not tracker or not status:
            raise ProjectUnavailable
        if self.editor and not child:
            check_creation(db, access, pid, attrs, tracker, status, rules, source, self.params, settings,
                           self.storage.root is not None)
        if errors:
            return
        if board_slots(db, pid, status["id"]) < 1:
            errors.append(FieldError("status", "error_kanban_wip_limit_reached"))
            return
        copied = fields_from_source = None
        attachments = []
        if source:
            copied = copying.inherited_fields(db, source, pid, tracker["id"], access, attrs, settings,
                                              child=child)
            restrict = self.editor and source["project_id"] != pid
            fields_from_source = copying.custom_values(db, source, caller=access.caller if restrict else None)
            attachments = copying.attachments(db, source, self.params, settings, errors)
            parent = parent or copied["parent_id"]
        today = local_day(db, uid, self.now)
        values = values_for(db, self.project, access, attrs, tracker, status, rules, today, settings, errors,
                            copied=copied, child=child)
        tree = IssueTree(db, access, settings, self.now)
        values["parent_id"] = tree.select(attrs, pid, tracker, status, rules, errors, inherited=parent)
        tree.check_start(values["start_date"], errors)
        field_files = FieldFiles(db, self.storage, uid, settings, "Issue")
        fields = prepare_fields(db, "Issue", pid, None, attrs, self.roles, access.admin, today, errors,
                                tracker=tracker["id"], rules=rules, copied=fields_from_source,
                                field_files=field_files)
        uploads = _uploads(db, uid, attrs.get("uploads", []), settings, errors)
        field_files.verify(uploads, errors)
        if errors:
            return
        tree.validate(values)
        version = source["lock_version"] if source else 0
        iid = _insert(db, pid, uid, tracker, status, values, self.now, version)
        save_fields(db, "Issue", iid, fields)
        field_files.bind(iid)
        tree.apply(iid)
        if attachments:
            if isinstance(db, Writer):
                self.storage.inventory(db, attachments)
            copying.bind_attachments(db, iid, attachments)
        _bind(db, uid, "Issue", iid, uploads)
        watchers = attrs.get("watcher_user_ids", [])
        if (source and "project_id" in self.params and "watcher_user_ids" not in attrs
                and access.permits(pid, "add_issue_watchers")):
            watchers = copying.watchers(db, source, access.caller)
        _watchers(db, access, pid, iid, values["assigned_to_id"], watchers,
                  strict=self.editor and "watcher_user_ids" in attrs)
        saved = CreatedIssue(iid, tree)
        if source:
            saved.link = copying.link(db, tree, source, pid, iid, values["assigned_to_id"], self.params, notes=notes)
            if self.editor and not child and self.params.get("link_copy") == "1" and not saved.link:
                # Roll back the new issue and all bindings when the requested link would be invalid.
                raise ProjectUnavailable
            # Creation callbacks see the inserted instance before descendant rollups.
            if source["rgt"] > source["lft"] + 1:
                saved.initial = issue_row(db, iid)
        if board_slots(db, pid, status["id"]) < 0:
            raise ValueError("Board capacity changed during issue creation")
        return saved

    def notify(self, created, *, notify_authorized=True):
        mail = notify_authorized and mail_enabled(self.db)
        # Active Record runs after_commit once per record even when a child resaves its parent.
        registered = {issue.id for issue in created}
        for issue in created:
            issue.tree.journal_parents(issue.id)
            if mail:
                enqueue_mail(self.db, issue.id, self.access.caller)
            if issue.link:
                original, journal = issue.link
                enqueue_update(self.db, original, self.access.caller, journal)
            if self.settings.get("webhooks_enabled") == "1":
                enqueue_issue(self.db, self.project, issue.id, created_row=issue.initial)
            issue.tree.notify_rollups(registered)
