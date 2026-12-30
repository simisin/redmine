# SPDX-License-Identifier: GPL-2.0-or-later
"""Opt-in refresh of pre-imported, trusted local Git repositories."""

import threading
from contextlib import contextmanager
from dataclasses import replace

import git_host_sync_worker as worker
from python_catalog import WriteOperation, _snapshot
from python_core_field_forms import revision
from python_core_git_events import require
from python_core_git_links import _directory
from python_core_project_tree import permitted
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_repositories import ROUTE, _request, _select
from python_core_server import ServerDatabase
from python_core_sys import _selection, import_sources
from python_core_sys_sources import Source
from python_core_workflow_forms import project_action, project_form
from python_core_writes import check_form_request, decode_body, unique_fields


def _automatic(db):
    rows = db.execute("SELECT value FROM settings WHERE name='autofetch_changesets' LIMIT 2").fetchall()
    if not rows:
        return True
    if len(rows) != 1 or rows[0][0] not in ("0", "1"):
        raise ValueError("Invalid autofetch setting")
    return rows[0][0] == "1"


def _version(repo):
    return revision(None, repo.uid, repo.project, repo.id, repo.url, repo.ref, repo.checkpoint)


def _manual(db, caller, repo):
    return repo.browse and permitted(db, caller, repo.project, "manage_repository") and not _automatic(db)


def button(db, caller, session, key, repo):
    if not _manual(db, caller, repo):
        return ""
    url = f"/projects/{key}/repository/{repo.id}/fetch_changesets"
    return project_form(url, _version(repo), session) + "<button>Fetch changesets</button></form>"


class BrowserFetch:
    def __init__(self, database, registry, root, approved, locks, writer):
        if not locks or not approved or approved == registry:
            raise ValueError("A separate trusted registry and shared repository locks are required")
        _directory(locks)
        if isinstance(database, ServerDatabase):
            if not writer or writer in (database.user, database.writer):
                raise ValueError("A separate repository import writer is required")
            database = replace(database, writer=writer)
        elif writer:
            raise ValueError("SQLite does not accept an import writer")
        self.database, self.registry, self.root = database, registry, root
        self.approved, self.locks = approved, locks
        self.busy = threading.Lock()

    def approved_path(self, rid, url):
        try:
            path = worker.read_registry(self.approved).get(rid)
            if path and str(path) == url and worker.read_registry(self.registry).get(rid) == path:
                return path
        except worker.SyncError as error:
            raise ValueError("Repository registry unavailable") from error
        return None

    def available(self, db, row):
        if not self.approved_path(row["id"], row["url"]):
            return False
        return not db.execute("""SELECT 1 FROM repositories r LEFT JOIN git_host_connections c ON c.repository_id=r.id
            WHERE r.url=? AND (r.git_host_reference_only=TRUE OR c.id IS NOT NULL) LIMIT 1""", (row["url"],)).fetchone()

    def submit(self, database, session, route, query, headers, body):
        if query:
            raise InvalidProjectQuery
        check_form_request(headers, session.host)
        data = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields, max_form_fields=2)
        token = data.pop("revision", "")
        if not token or data.keys() - {"authenticity_token"}:
            raise InvalidProjectQuery
        session.check_form_token(project_action(route[0], "post", token), data.get("authenticity_token", ""))
        root = ROUTE.fullmatch(route[0].removesuffix("/fetch_changesets"))
        request = _request(root, b"")
        with session.snapshot(database) as (db, caller):
            repo = _select(db, caller, root, request, browser=True, fetch=self)
            if not repo.local or not _manual(db, caller, repo):
                raise ProjectUnavailable
            if token != _version(repo):
                return 409, None
            rows = _selection(db, repo.project, repository_id=repo.id)
        self.refresh(session, root, request, repo, rows, manual=True)
        return 302, root[0].encode("ascii")

    def prepare(self, db, repo):
        if _automatic(db):
            return _selection(db, repo.project, repository_id=repo.id)
        return None

    def refresh(self, session, route, request, repo, rows, *, manual=False):
        require(len(rows) == 1 and not rows[0]["reserved"] and rows[0]["git_host_reference_only"] == 0, 409)

        def binding():
            path = self.approved_path(repo.id, repo.url)
            require(path and rows[0]["root_url"] in (None, "", repo.url), 409)
            return [Source(path, "Git")], {repo.id}

        @contextmanager
        def transaction(operation):
            require(operation is WriteOperation.SYS_APPLY, 409)
            with _snapshot(self.database, anonymous=False, record_token_use=False,
                           operation=operation, git_worker="sys_apply") as db:
                caller = session.authenticate(db)
                if repo != _select(db, caller, route, request, browser=True, fetch=self):
                    raise ProjectUnavailable
                if not (_manual(db, caller, repo) if manual else _automatic(db)):
                    raise ProjectUnavailable
                require(_selection(db, repo.project, repository_id=repo.id) == rows, 409)
                yield db

        require(self.busy.acquire(blocking=False), 503)
        try:
            import_sources(rows, worker.MirrorRoot(self.root), self.locks, binding, transaction)
        except worker.SyncError as error:
            raise ValueError("Repository refresh unavailable") from error
        finally:
            self.busy.release()
