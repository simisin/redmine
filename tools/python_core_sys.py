# SPDX-License-Identifier: GPL-2.0-or-later
"""Private Redmine repository web services. Run independently of the user API."""

import asyncio
import hmac
import os
import re
import sqlite3
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError

import git_host_sync_worker as worker
from python_catalog import WriteOperation, _snapshot, json_bytes
from python_core_custom_fields import _list_values
from python_core_git_events import require
from python_core_git_evidence import Refused
from python_core_git_links import _directory, _lock
from python_core_git_worker_common import stamp
from python_core_projects import InvalidProjectQuery, query_parameters
from python_core_server import ServerDatabase, configured_database
from python_core_sys_sources import Source, save
from python_core_writes import decode_body, unique_fields

ROUTE = re.compile(r"/sys/(projects(?:/(?P<project>[a-zA-Z0-9_-]{1,100})/repository)?|fetch_changesets)(?:\.json)?")
SCOPE = """p.status=1 AND EXISTS (SELECT 1 FROM enabled_modules m
    WHERE m.project_id=p.id AND m.name='repository')"""
DENIED = b"Access denied. Repository management WS is disabled or key is invalid."
MAX_SOURCES = 32
FIELDS = {"key", "id", "vendor", "repository[url]"}


def _arguments(query, headers, body):
    require(not re.search(rb"%(?![a-fA-F0-9]{2})", query))
    params = query_parameters(query, FIELDS)
    if body:
        data = decode_body(headers, body, json_fields=lambda value: value, xml_fields=None, form_fields=unique_fields)
        require(isinstance(data, dict))
        if "repository" in data:
            obj = data.pop("repository")
            require(isinstance(obj, dict) and obj.keys() == {"url"} and "repository[url]" not in data)
            data["repository[url]"] = obj["url"]
        require(not params.keys() & data.keys() and data.keys() <= FIELDS)
        params.update(data)
    keys = [v for k, v in headers if k == b"x-redmine-sys-api-key"]
    if keys:
        require(len(keys) == 1 and "key" not in params)
        params["key"] = keys[0].decode("utf-8")
    return params


def _authorize(db, key):
    rows = db.execute("""SELECT name,value FROM settings
        WHERE name IN ('sys_api_enabled','sys_api_key') LIMIT 3""").fetchall()
    settings = dict(rows)
    secret = settings.get("sys_api_key")
    require(len(rows) == 2 and settings.get("sys_api_enabled") == "1"
            and isinstance(secret, str) and secret.strip() and isinstance(key, str) and key.strip()
            and hmac.compare_digest(secret.encode(), key.encode()), 403)


def _project(db, value):
    if type(value) is int:
        value = str(value)
    require(isinstance(value, str) and re.fullmatch("[a-zA-Z0-9_-]{1,100}", value))
    numeric = value.isdigit()
    if numeric:
        require(0 < int(value) <= worker.MAX_ID, 404)
    column = "id" if numeric else "identifier"
    rows = db.execute(f"SELECT p.id,p.identifier FROM projects p WHERE {SCOPE} AND p.{column}=? LIMIT 2",
                      (int(value) if numeric else value,)).fetchall()
    require(len(rows) == 1 and (numeric or value == rows[0][1]), 404)
    return rows[0][0]


def _projects(db):
    rows = db.execute(f"""SELECT p.id,p.identifier,p.name,p.is_public,p.status,r.id,r.url
        FROM projects p LEFT JOIN repositories r ON r.project_id=p.id AND r.is_default=TRUE
        WHERE {SCOPE} ORDER BY p.identifier,p.id LIMIT 4097""").fetchall()
    require(len(rows) <= 4096 and len({row[0] for row in rows}) == len(rows), 503)
    projects = []
    for pid, identifier, name, public, status, rid, url in rows:
        item = dict(id=pid, identifier=identifier, name=name, is_public=bool(public), status=status)
        if rid is not None:
            # A repository URL in a legacy database may include service credentials.
            parsed = urlsplit(url)
            clean = url if parsed.username is None and not parsed.query and not parsed.fragment else None
            item["repository"] = dict(id=rid, url=clean)
        projects.append(item)
    return json_bytes(projects)


def _selection(db, target, *, repository_id=None):
    pid = _project(db, target) if target is not None else None
    where = " AND p.id=?" if pid is not None else ""
    values = (pid,) if pid is not None else ()
    if repository_id is not None:
        require(pid is not None)
        where += " AND r.id=?"
        values += (repository_id,)
    rows = db.execute(f"""SELECT r.id,r.project_id,r.type,r.url,r.root_url,r.is_default,r.path_encoding,
        r.identifier,r.created_on,p.identifier AS project_identifier,
        EXISTS (SELECT 1 FROM repositories alias_repo WHERE alias_repo.url=r.url
                AND alias_repo.git_host_reference_only=TRUE) AS reserved,
        r.extra_info,r.git_host_checkpoint_ref,r.git_host_checkpoint_sha,r.git_host_reference_only,
        EXISTS (SELECT 1 FROM git_host_connections c JOIN repositories bound ON bound.id=c.repository_id
                WHERE bound.url=r.url) AS connected
        FROM repositories r JOIN projects p ON p.id=r.project_id WHERE {SCOPE}{where}
        ORDER BY r.id LIMIT {MAX_SOURCES + 1}""", values).fetchall()
    require(len(rows) <= MAX_SOURCES, 422)
    result = []
    for row in rows:
        repo = dict(row)
        require(not repo["connected"], 409)
        require(repo["type"] in ("Repository::Git", "Repository::Subversion"), 422)
        if repo["type"] == "Repository::Subversion":
            latest = db.execute("""SELECT revision FROM changesets WHERE repository_id=?
                ORDER BY length(revision) DESC,revision DESC LIMIT 1""", (repo["id"],)).fetchone()
            require(not latest or re.fullmatch("[1-9][0-9]{0,18}", latest[0]), 409)
            repo["last"] = int(latest[0]) if latest else 0
        else:
            repo["last"] = bool(db.execute("SELECT 1 FROM changesets WHERE repository_id=? LIMIT 1",
                                           (repo["id"],)).fetchone())
            sha = repo["git_host_checkpoint_sha"]
            if sha:
                require(repo["git_host_checkpoint_ref"] and db.execute(
                    "SELECT 1 FROM changesets WHERE repository_id=? AND scmid=? LIMIT 1", (repo["id"], sha)
                ).fetchone(), 409)
            else:
                require(not repo["git_host_checkpoint_ref"], 409)
        result.append(repo)
    return result


def import_sources(repos, root, locks, binding, transaction):
    """Prepare under mirror locks and save only after the caller reauthorizes the selection."""
    sources, trusted = binding()
    deadline = time.monotonic() + 60
    with ExitStack() as stack:
        prepared = []
        total = 0
        for repo, source in zip(repos, sources):
            identity = source.validate(root)
            fd = stack.enter_context(worker.mirror_import_lock(source.path))
            require(os.path.samestat(identity, os.fstat(fd)), 409)
            check = stack.enter_context(_lock(locks, repo["id"]))
            tip = source.tip(deadline)
            revisions = source.read(repo, tip, deadline)
            total += sum(len(repr(rev).encode()) for rev in revisions)
            require(total <= 32 * 1024**2, 422)
            prepared.append((fd, check, tip, revisions))
        for source, (_, _, tip, _) in zip(sources, prepared):
            require(source.tip(deadline) == tip, 409)
        operation = WriteOperation.SYS_APPLY if trusted else WriteOperation.SYS_FETCH
        with transaction(operation) as db:
            require(binding() == (sources, trusted), 409)
            for repo, (_, _, tip, revisions) in zip(repos, prepared):
                effects = None
                if repo["id"] in trusted and revisions:
                    from python_core_commit_effects import CommitEffects
                    effects = CommitEffects(db, repo)
                save(db, repo, tip, revisions, effects=effects)
            require(binding() == (sources, trusted), 409)
            for source, (fd, check, _, _) in zip(sources, prepared):
                check()
                require(os.path.samestat(source.validate(root), os.fstat(fd)), 409)


class RepositoryService:
    def __init__(self, database, host, root, projects, locks, repositories=None, *,
                 trusted_projects=None, trusted_repositories=None):
        if isinstance(database, ServerDatabase) and not database.writer:
            raise ValueError("A separate repository service writer is required")
        _directory(locks)
        self.database, self.host = database, host.lower().encode("ascii")
        self.root, self.projects, self.locks, self.repositories = root, projects, locks, repositories
        self.trusted_projects = trusted_projects
        self.trusted_repositories = trusted_repositories
        self.busy = threading.Lock()

    @contextmanager
    def transaction(self, key, operation=None):
        scope = "sys_apply" if operation is WriteOperation.SYS_APPLY else "sys"
        with _snapshot(self.database, anonymous=False, record_token_use=False, operation=operation, git_worker=scope) as db:
            _authorize(db, key)
            yield db

    def _sources(self, repos):
        projects = worker.read_registry(self.projects)
        others = worker.read_registry(self.repositories) if self.repositories else {}
        sources = []
        for repo in repos:
            path = others.get(repo["id"])
            if path is None and repo["is_default"]:
                path = projects.get(repo["project_id"])
            require(path is not None, 422)
            source = Source(path, repo["type"].split("::")[1])
            require(repo["url"] == source.url and repo["root_url"] in (None, "", source.url), 422)
            sources.append(source)
        require(len({s.path for s in sources}) == len(sources), 409)
        return sources

    def _trusted(self, repos, sources):
        projects = worker.read_registry(self.trusted_projects) if self.trusted_projects else {}
        others = worker.read_registry(self.trusted_repositories) if self.trusted_repositories else {}
        return {r["id"] for r, source in zip(repos, sources)
                if not r["reserved"] and r["git_host_reference_only"] == 0 and (
                    others.get(r["id"]) == source.path or
                    r["is_default"] and projects.get(r["project_id"]) == source.path)}

    def _registration(self, db, target, vendor, url):
        pid = _project(db, target)
        require(not db.execute("SELECT 1 FROM repositories WHERE project_id=? AND (is_default=TRUE OR identifier='') LIMIT 1",
                               (pid,)).fetchone(), 409)
        require(vendor in ("Git", "Subversion") and isinstance(url, str) and len(url) <= 255, 422)
        settings = db.execute("SELECT value FROM settings WHERE name='enabled_scm' LIMIT 2").fetchall()
        require(not settings or len(settings) == 1 and vendor in _list_values(settings[0][0]), 422)
        path = worker.read_registry(self.projects).get(pid)
        require(path is not None, 422)
        source = Source(path, vendor)
        require(source.url == url, 422)
        require(not db.execute("SELECT 1 FROM repositories WHERE url=? LIMIT 1", (url,)).fetchone(), 409)
        trusted = worker.read_registry(self.trusted_projects) if self.trusted_projects else {}
        return pid, source, trusted.get(pid) == path

    def register(self, key, target, vendor, url):
        with self.transaction(key) as db:
            pid, source, trusted = self._registration(db, target, vendor, url)
        identity = source.validate(self.root)
        with worker.mirror_import_lock(source.path) as fd:
            require(os.path.samestat(identity, os.fstat(fd)), 409)
            source.tip(time.monotonic() + 15)
            with self.transaction(key, WriteOperation.SYS_REGISTER) as db:
                require(self._registration(db, target, vendor, url) == (pid, source, trusted), 409)
                require(os.path.samestat(source.validate(self.root), identity), 409)
                reference_only = vendor == "Git" and not trusted
                rid = db.execute("""INSERT INTO repositories
                    (project_id,type,url,root_url,identifier,is_default,created_on,git_host_reference_only)
                    VALUES(?,?,?,?,'',TRUE,?,?)""", (pid, "Repository::" + vendor, url, url, stamp(), reference_only)).lastrowid
                return json_bytes({"repository-" + vendor.lower(): {"id": rid, "url": url}})

    def fetch(self, key, target):
        with self.transaction(key) as db:
            repos = _selection(db, target)
        if not repos:
            return

        def binding():
            sources = self._sources(repos)
            return sources, self._trusted(repos, sources)

        @contextmanager
        def transaction(operation):
            with self.transaction(key, operation) as db:
                require(_selection(db, target) == repos, 409)
                yield db

        import_sources(repos, self.root, self.locks, binding, transaction)

    def dispatch(self, route, params):
        # A disconnected HTTP client cannot cancel an already running worker thread.
        require(self.busy.acquire(blocking=False), 503)
        try:
            key = params.pop("key", None)
            if route[1] == "projects":
                with self.transaction(key) as db:
                    require(not params)
                    return 200, _projects(db)
            if route["project"]:
                require(params.keys() == {"vendor", "repository[url]"})
                return 201, self.register(key, route["project"], params["vendor"], params["repository[url]"])
            require(not params or params.keys() == {"id"} and params["id"] is not None)
            self.fetch(key, params.get("id"))
            return 200, b""
        finally:
            self.busy.release()

    async def _request(self, scope, receive):
        headers = [(k.lower(), v) for k, v in scope["headers"]]
        require([v.lower() for k, v in headers if k == b"host"] == [self.host])
        route = ROUTE.fullmatch(scope["path"])
        require(route, 404)
        method = scope["method"]
        allowed = ("POST",) if route["project"] else ("GET", "HEAD") if route[1] == "projects" else ("GET", "POST")
        require(method in allowed, 405)
        require(not any(k in (b"cookie", b"authorization", b"x-redmine-api-key", b"origin", b"sec-fetch-site")
                        for k, _ in headers), 403)
        require(not any(k in (b"content-encoding", b"transfer-encoding") for k, _ in headers))
        lengths = [v for k, v in headers if k == b"content-length"]
        require(not lengths or len(lengths) == 1 and re.fullmatch(rb"[0-9]{1,8}", lengths[0]))
        length = int(lengths[0]) if lengths else 0
        require(length <= 8192, 413)
        require(not length or method == "POST")
        body = bytearray()
        async with asyncio.timeout(10):
            while True:
                event = await receive()
                require(event["type"] == "http.request")
                body.extend(event.get("body", b""))
                require(len(body) <= length)
                if not event.get("more_body"):
                    break
        require(len(body) == length)
        if body:
            media = [v.split(b";")[0].strip().lower() for k, v in headers if k == b"content-type"]
            require(media in ([b"application/json"], [b"application/x-www-form-urlencoded"]), 415)
        try:
            params = _arguments(scope.get("query_string", b""), headers, bytes(body))
        except (UnicodeError, InvalidProjectQuery) as error:
            raise Refused(400) from error
        require(not self.busy.locked(), 503)
        return await asyncio.to_thread(self.dispatch, route, params)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                event = await receive()
                if event["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
                await send({"type": "lifespan.startup.complete"})
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        try:
            status, data = await self._request(scope, receive)
        except Refused as error:
            status, data = error.status, DENIED if error.status == 403 else b""
        except (OSError, ValueError, LookupError, sqlite3.Error, worker.SyncError, ParseError):
            status, data = 503, b""
        headers = [(b"cache-control", b"private, no-store"), (b"content-length", str(len(data)).encode()),
                   (b"content-type", b"application/json" if data and status < 400 else b"text/plain; charset=utf-8"),
                   (b"x-content-type-options", b"nosniff")]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": b"" if scope["method"] == "HEAD" else data})


def create_app():
    prefix = "REDMINE_PYTHON_SYS_"

    def registry(name):
        value = os.getenv(prefix + name)
        return Path(value) if value else None

    return RepositoryService(configured_database(prefix=prefix), os.environ[prefix + "HOST"],
                             worker.MirrorRoot(Path(os.environ[prefix + "ROOT"])),
                             Path(os.environ[prefix + "PROJECTS"]), Path(os.environ["REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR"]),
                             registry("REPOSITORIES"), trusted_projects=registry("TRUSTED_PROJECTS"),
                             trusted_repositories=registry("TRUSTED_REPOSITORIES"))
