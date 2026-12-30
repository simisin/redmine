# SPDX-License-Identifier: GPL-2.0-or-later
"""Operator-provisioned local repositories and confirmed database-only removal."""

import hashlib
import os
import re
import time
from dataclasses import replace
from html import escape

import git_host_sync_worker as worker
import python_core_repository_admin as admin
from python_catalog import MAX_ROWS, WriteOperation
from python_core_activity import base
from python_core_custom_fields import _list_values
from python_core_field_forms import revision
from python_core_git_evidence import Refused
from python_core_git_links import _directory, _lock
from python_core_git_worker_common import stamp
from python_core_issue_bulk_form import page
from python_core_issue_list import _select
from python_core_project_content import MAX_RECORDS, _key_columns, _remove_rows, dependency_columns
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_server import ServerDatabase
from python_core_sys_sources import Source
from python_core_workflow_forms import project_form
from python_core_writes import WriteResponse, identifier

HISTORY = {
    "changes": "File changes",
    "changeset_parents": "Parent links",
    "changesets_issues": "Issue links",
    "changesets": "Changesets",
}


def _conflict(project, message):
    return page(admin._heading(project, "Repository unavailable") + [f'<p role="alert">{message}</p>'], 409)


def _new(project, rows, session, sources, token, values=None, error=""):
    parts = admin._heading(project, "New repository")
    if not sources or len(rows) >= MAX_ROWS:
        return page(parts + ["<p>No additional approved repositories available.</p>"])
    values = values or {}
    if error:
        parts.append(f'<p role="alert">{escape(error)}</p>')
    parts.append(project_form(base(project) + "/repositories", token, session))
    parts.append(_select("repository[scm]", "Approved local source",
                         {name: name for name in sources}, values.get("repository[scm]", next(iter(sources)))))
    name = escape(values.get("repository[identifier]", "")[:255])
    parts.append(f'<p><label>Identifier <input name="repository[identifier]" maxlength="255" value="{name}"></label>'
                 '<small>Once set, the identifier cannot be changed.</small></p>')
    parts.append(_select("repository[is_default]", "Default repository", {"1": "Yes", "0": "No"},
                         values.get("repository[is_default]", "0" if rows else "1")))
    if not rows:
        parts.append("<p>The first repository becomes the default.</p>")
    return page(parts + ["<p><button>Create repository</button></p></form>"], status=422 if error else 200)


def _protected(db, rid):
    for name, ddl in dependency_columns(db):
        if name not in HISTORY and re.search(r"\bchangeset_id\b", ddl or "", re.I):
            return True
        if name == "changesets" or not re.search(r"\brepository_id\b", ddl or "", re.I):
            continue
        if not re.fullmatch(r"git_host_[a-z_]+", name):
            return True
        if db.execute(f"SELECT 1 FROM {name} WHERE repository_id=? LIMIT 1", (rid,)).fetchone():
            return True
    # A parent from another repository cannot be retired with this history.
    return bool(db.execute("""SELECT 1 FROM changeset_parents cp
        JOIN changesets parent ON parent.id=cp.parent_id
        LEFT JOIN changesets child ON child.id=cp.changeset_id
        WHERE parent.repository_id=? AND (child.repository_id IS NULL OR child.repository_id<>?) LIMIT 1""",
        (rid, rid)).fetchone())


def _history(db, rid):
    digest = hashlib.sha256()
    remaining = MAX_RECORDS
    inventory = {}
    for table in HISTORY:
        keys = _key_columns(db, table)
        columns = "rowid,*" if keys == ("rowid",) else "*"
        where = "repository_id=?" if table == "changesets" else (
            "changeset_id IN (SELECT id FROM changesets WHERE repository_id=?)")
        sql = f"SELECT {columns} FROM {table} WHERE {where} ORDER BY {','.join(keys)} LIMIT 256 OFFSET ?"
        items = []
        while True:
            rows = db.execute(sql, (rid, len(items))).fetchall()
            remaining -= len(rows)
            if remaining < 0:
                raise Refused(409)
            for row in rows:
                digest.update(repr((table, tuple(row))).encode())
                if len(keys) == 1:
                    items.append(row[0] if keys == ("rowid",) else row["id"])
                else:
                    items.append(tuple(row[k] for k in keys))
            if len(rows) < 256:
                break
        inventory[table] = items
    return inventory, digest.hexdigest()


def _preview(project, repo, session, inventory, token):
    rid, name, kind, default = repo
    title = name or f"#{rid}"
    parts = admin._heading(project, f"Remove {title}?")
    parts.append(f'<p>{escape(kind.removeprefix("Repository::"))} · Repository #{rid}'
                 f'{" · Default" if default else ""}</p>')
    parts.append("<p>This permanently removes the registration and the following Redmine history. "
                 "Issues and the source repository remain intact.</p><dl>")
    for table, label in HISTORY.items():
        parts.append(f"<dt>{label}</dt><dd>{len(inventory[table])}</dd>")
    parts.append("</dl>" + project_form(f"/repositories/{rid}", token, session, "delete"))
    return page(parts + ['<p><label><input type="checkbox" name="confirm" value="1" required> '
                         'Remove this repository and its imported history</label></p>'
                         '<button>Remove repository</button></form>'])


def _approved_path(registry, pid):
    approvals = worker.read_registry(registry)
    path = approvals.get(pid)
    if path is not None and sum(value == path for value in approvals.values()) == 1:
        return path
    return None


class RepositoryLifecycle:
    def __init__(self, database, root, locks, git, svn, removal, writer, fetch_writer, registries):
        self.projects = {k: v for k, v in (("Git", git), ("Subversion", svn)) if v}
        if not self.projects and not removal or self.projects and not root or git and git == svn:
            raise ValueError("Configure separate project registries and a local source root")
        if any(not path.is_absolute() or path in registries for path in self.projects.values()):
            raise ValueError("Project approvals require dedicated absolute registry paths")
        if removal:
            if not locks:
                raise ValueError("Repository removal requires shared repository locks")
            _directory(locks)
        if isinstance(database, ServerDatabase):
            if not writer or writer in (database.user, database.writer, fetch_writer):
                raise ValueError("A separate repository lifecycle writer is required")
            database = replace(database, writer=writer)
        elif writer:
            raise ValueError("SQLite does not accept a repository writer")
        self.database, self.root, self.locks, self.removal = database, root, locks, removal

    def _choices(self, db, pid):
        rows = db.execute("SELECT value FROM settings WHERE name='enabled_scm' LIMIT 2").fetchall()
        if len(rows) > 1:
            raise ValueError("Ambiguous SCM configuration")
        enabled = _list_values(rows[0][0]) if rows else self.projects
        sources = {}
        for vendor, registry in self.projects.items():
            if vendor not in enabled:
                continue
            path = _approved_path(registry, pid)
            if path is None:
                continue
            source = Source(path, vendor)
            if len(source.url) <= 255 and not db.execute(
                    "SELECT 1 FROM repositories WHERE url=? OR root_url=? LIMIT 1", (source.url, source.url)).fetchone():
                sources[vendor] = source
        return sources

    def _registration(self, db, caller, route):
        project, rows = admin._scope(db, caller, route)
        sources = self._choices(db, project["id"])
        token = revision(None, caller.uid, project["id"], rows, sources)
        return project, rows, sources, token

    def _create(self, database, route, session, fields, submitted):
        with session.snapshot(database) as (db, caller):
            project, rows, sources, token = self._registration(db, caller, route)
        if fields is None:
            return _new(project, rows, session, sources, token)
        if submitted != token or len(rows) >= MAX_ROWS:
            return admin._stale()
        if fields.keys() != {"repository[scm]", "repository[identifier]", "repository[is_default]"}:
            raise InvalidProjectQuery
        source = sources.get(fields["repository[scm]"])
        if source is None:
            raise ProjectUnavailable
        if fields["repository[is_default]"] not in ("0", "1"):
            raise InvalidProjectQuery
        default = not rows or fields["repository[is_default]"] == "1"
        name = fields["repository[identifier]"].strip()
        error = admin.validate_identifier(rows, None, name)
        if error:
            return _new(project, rows, session, sources, token, fields, error)
        root = worker.MirrorRoot(self.root)
        identity = source.validate(root)
        with worker.mirror_import_lock(source.path) as fd:
            if not os.path.samestat(identity, os.fstat(fd)):
                return admin._stale()
            source.tip(time.monotonic() + 15)
            with session.snapshot(self.database, WriteOperation.BROWSER_CREATE_REPOSITORY) as (db, caller):
                if self._registration(db, caller, route)[3] != token:
                    return admin._stale()
                if not os.path.samestat(identity, source.validate(root)):
                    return admin._stale()
                if default:
                    admin.clear_default(db, project["id"], 0)
                db.execute("""INSERT INTO repositories
                    (project_id,type,url,root_url,identifier,is_default,created_on,git_host_reference_only)
                    VALUES(?,?,?,?,?,?,?,FALSE)""",
                    (project["id"], "Repository::" + source.vendor, source.url, source.url, name, default, stamp()))
                if self._binding_changed(project["id"], source, root, identity):
                    raise Refused(409)
                return admin._saved(project)

    def _binding_changed(self, pid, source, root, identity):
        return (_approved_path(self.projects[source.vendor], pid) != source.path
                or not os.path.samestat(identity, source.validate(root)))

    def _removal(self, db, caller, route, session, submitted=None):
        project, rows = admin._scope(db, caller, route)
        rid = identifier(route["id"])
        repo = next((r for r in rows if r[0] == rid), None)
        if not repo:
            raise ProjectNotFound
        lock = " FOR UPDATE" if submitted and hasattr(db, "engine") else ""
        binding = db.execute("""SELECT url,root_url,created_on,git_host_checkpoint_ref,git_host_checkpoint_sha,
            git_host_reference_only FROM repositories WHERE id=? AND project_id=?""" + lock,
            (rid, project["id"])).fetchone()
        if not binding or binding[-1] != 0 or _protected(db, rid):
            return _conflict(project, "Resolve repository dependencies and host protections before removal.")
        inventory, digest = _history(db, rid)
        token = revision(None, caller.uid, project["id"], repo, tuple(binding), digest)
        if not submitted:
            return _preview(project, repo, session, inventory, token)
        if token != submitted:
            return admin._stale()
        for table, items in inventory.items():
            _remove_rows(db, table, items)
        if db.execute("DELETE FROM repositories WHERE id=? AND project_id=?", (rid, project["id"])).rowcount != 1:
            raise Refused(409)
        return admin._saved(project)

    def handle(self, database, route, session, fields, submitted):
        try:
            if route["create"]:
                return self._create(database, route, session, fields, submitted)
            if not self.removal:
                raise ProjectNotFound
            with session.snapshot(database) as (db, caller):
                if fields is None:
                    return self._removal(db, caller, route, session)
                admin._scope(db, caller, route)
            if fields != {"_method": "delete", "confirm": "1"}:
                raise InvalidProjectQuery
            with _lock(self.locks, identifier(route["id"])) as check:
                with session.snapshot(self.database, WriteOperation.BROWSER_DELETE_REPOSITORY) as (db, caller):
                    result = self._removal(db, caller, route, session, submitted)
                    check()
                    return result
        except Refused as error:
            return WriteResponse(error.status)
        except worker.SyncError as error:
            raise ValueError("Repository lifecycle unavailable") from error
