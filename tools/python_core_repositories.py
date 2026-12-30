# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated browsing of registered Git and Subversion history."""

import json
import re
from dataclasses import dataclass
from html import escape
from urllib.parse import quote

import python_core_file_preview as file_preview
import python_core_repository_issues as links
import python_core_repository_views as views
from python_catalog import MAX_ROWS
from python_core_auth import authenticated_snapshot
from python_core_downloads import CSP, _disposition
from python_core_issue_includes import changeset_projects
from python_core_issues import access_for_projects, editor_snapshot
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, assignees, query_parameters, visible_project,
)
from python_core_repository_stats import GRAPHS, charts, statistics
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument, _render as render_markup, wiki_format
from python_trackers_route import _id
from python_core_wiki_render import MAX_OUTPUT, _start

SHA = r"[0-9a-f]{40}"
NUMBER = r"[1-9][0-9]{0,18}"
REVISION = rf"(?:{SHA}|{NUMBER})"
LAST_PAGE = 9999
MAX_EDGES = 8
ROUTE = re.compile(
    r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/repository"
    r"(?:/(?P<repo>[a-zA-Z0-9_-]{1,255})"
    rf"(?:/(?P<log>revisions)(?:/(?P<rev>{REVISION}))?|/(?P<single>revision))?"
    r"(?:/(?P<action>browse|show|entry|raw|changes|annotate|diff|statistics|graph)"
    r"(?P<extension>\.diff|\.json)?(?:/(?P<path>.+))?)?)?"
)
FETCH = re.compile(r"/projects/[a-zA-Z0-9_-]{1,100}/repository/[a-zA-Z0-9_-]{1,255}/fetch_changesets")
LINK = re.compile(
    r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/repository/(?P<repo>[a-zA-Z0-9_-]{1,255})"
    rf"/revisions/(?P<rev>{REVISION})/issues(?:/(?P<iid>[1-9][0-9]{{0,18}}))?(?:\.(?P<format>json|xml))?"
)
IMPORTED = """r.type='Repository::Git'
    AND r.git_host_checkpoint_ref IS NOT NULL AND EXISTS (
        SELECT 1 FROM changesets c WHERE c.repository_id=r.id AND c.scmid=r.git_host_checkpoint_sha)
    AND EXISTS (SELECT 1 FROM enabled_modules e WHERE e.project_id=r.project_id AND e.name='repository')"""


SUBVERSION = """r.type='Repository::Subversion' AND r.git_host_reference_only=FALSE
    AND r.git_host_checkpoint_ref IS NULL AND r.git_host_checkpoint_sha IS NULL
    AND EXISTS (SELECT 1 FROM changesets c WHERE c.repository_id=r.id)
    AND EXISTS (SELECT 1 FROM enabled_modules e WHERE e.project_id=r.project_id AND e.name='repository')"""
ELIGIBLE = f"(({IMPORTED} AND r.git_host_reference_only=TRUE) OR ({SUBVERSION}))"


def registered(path, url, kind):
    return path is not None and (path.as_uri() if kind == "Repository::Subversion" else str(path)) == url


def _lookup(db, pid, repo, browser, fetch=None):
    if browser and not repo:
        # Match Rails' project entry point. Check eligibility only after choosing
        # the default or first row so an unsupported default cannot be bypassed.
        choices = db.execute("""SELECT id,is_default FROM repositories WHERE project_id=?
            ORDER BY CASE WHEN is_default THEN 0 ELSE 1 END,id LIMIT 2""", (pid,)).fetchall()
        if not choices or len(choices) == 2 and choices[0]["is_default"] and choices[1]["is_default"]:
            return None
        repo = str(_id(choices[0]["id"]))
    if not repo:
        column, value = "is_default", True
    elif repo.isdigit():
        value = int(repo)
        if not 0 < value < 2**63:
            return None
        column = "id"
    else:
        column, value = "identifier", repo
    eligible = f"(({IMPORTED}) OR ({SUBVERSION}))" if fetch else ELIGIBLE
    rows = db.execute(f"""SELECT id,identifier,url,git_host_checkpoint_ref,git_host_checkpoint_sha,git_host_reference_only,type
        FROM repositories r WHERE r.project_id=? AND r.{column}=? AND {eligible} LIMIT 2""",
                      (pid, value)).fetchall()
    if len(rows) != 1:
        return None
    row = rows[0]
    if row["type"] == "Repository::Subversion":
        if not db.execute("""SELECT 1 FROM repositories r WHERE r.id=? AND r.root_url=r.url
                AND NOT EXISTS (SELECT 1 FROM git_host_connections h WHERE h.repository_id=r.id)""",
                (row["id"],)).fetchone():
            return None
        return row
    if row["git_host_reference_only"] != 1 and not (
            fetch and row["git_host_reference_only"] == 0 and fetch.available(db, row)):
        return None
    return row


def has_repository(db, pid, access, *, browser=False, fetch=None):
    return ((access.permits(pid, "browse_repository") or access.permits(pid, "view_changesets"))
            and _lookup(db, pid, None, browser, fetch) is not None)


def valid_path(path):
    return (len(path.encode()) <= 1024 and not re.search(r"[\x00-\x1f\x7f\\]", path)
            and all(part not in ("", ".", "..") for part in path.split("/")))


@dataclass(frozen=True)
class Selection:
    uid: int
    project: int
    name: str
    id: int
    identifier: str
    url: str
    ref: str
    checkpoint: str
    revision: str
    browse: bool
    history: bool
    manage: bool
    action: str
    local: bool
    svn: bool

    @property
    def column(self):
        return "revision" if self.svn else "scmid"


@dataclass(frozen=True)
class Request:
    path: str
    rev: str | None
    rev_to: str | None
    page: int | None
    mode: str
    patch: bool
    graph: str | None


def _select(db, caller, route, request, *, browser=False, fetch=None):
    writing = route.re is LINK
    permission = "manage_related_issues" if writing and route["format"] else "view_project"
    project = visible_project(db, route["key"], caller, permission)
    pid = project["id"]
    access = access_for_projects(db, [pid], caller, issue_projects=set(), time_projects=set())
    browse = access.permits(pid, "browse_repository")
    history = access.permits(pid, "view_changesets")
    manage = project["status"] == 1 and access.permits(pid, "manage_related_issues")
    if writing and (not manage or not caller.permits_scope("view_issues") or not route["format"] and not history):
        raise ProjectUnavailable
    action = "link" if writing else route["action"]
    if not action:
        if route["rev"] or route["single"]:
            action = "revision"
        elif route["log"] or not browse:
            action = "revisions"
        else:
            action = "browse"
    if action not in ("revision", "revisions", "link") and not browse:
        raise ProjectUnavailable
    if action in ("revision", "revisions", "changes") and not history:
        raise ProjectUnavailable
    row = _lookup(db, pid, route["repo"], browser, fetch)
    if row is None:
        raise ProjectNotFound
    rid, identifier, url, ref, head, protected, kind = row
    svn = kind == "Repository::Subversion"
    if svn:
        latest = db.execute("""SELECT revision FROM changesets WHERE repository_id=?
            ORDER BY length(revision) DESC,revision DESC LIMIT 1""", (rid,)).fetchone()
        if not latest or not re.fullmatch(NUMBER, latest[0] or ""):
            raise ProjectNotFound
        ref, head = "Subversion", latest[0]
    if not protected and project["status"] != 1:
        raise ProjectUnavailable
    column = "revision" if svn else "scmid"
    for revision in (request.rev, request.rev_to):
        if revision and not re.fullmatch(NUMBER if svn else SHA, revision):
            raise ProjectNotFound
    base_revision = request.rev_to
    if svn and action == "diff" and not base_revision:
        previous = int(request.rev or head) - 1
        base_revision = str(previous) if previous else None
    for revision in (request.rev, base_revision):
        if revision and revision != head and not db.execute(
                f"SELECT 1 FROM changesets WHERE repository_id=? AND {column}=?", (rid, revision)).fetchone():
            raise ProjectNotFound
    return Selection(caller.uid, pid, project["name"], rid, identifier or str(rid), url, ref, head,
                     request.rev or head, browse, history, manage, action, not protected and not svn, svn)


def _messages(db, repo, ids):
    if not ids:
        return {}
    rows = db.execute(f"""SELECT {repo.column},committed_on,substr(comments,1,61440)
        FROM changesets WHERE repository_id=? AND {repo.column} IN ({','.join('?' for _ in ids)}) LIMIT ?""",
                      (repo.id, *ids, len(ids) + 1)).fetchall()
    result = {sha: (date, message or "") for sha, date, message in rows}
    if len(rows) != len(ids) or len(result) != len(ids):
        raise ProjectNotFound
    return result


def _history(db, repo, request, ids, more):
    from python_core_repository_git import PAGE

    settings = dict(db.execute("""SELECT name,value FROM settings
        WHERE name IN ('repository_log_display_limit','commit_logs_formatting')"""))
    if repo.action == "changes":
        limit = settings.get("repository_log_display_limit", "100")
        if not re.fullmatch(r"[1-9][0-9]{0,4}", limit or ""):
            raise ValueError("Invalid file history limit")
        remaining = int(limit) - ((request.page or 1) - 1) * PAGE
        if remaining < 1:
            raise ProjectNotFound
        ids, more = ids[:remaining], more and remaining > len(ids)
    formatting = wiki_format(db) if settings.get("commit_logs_formatting", "1") == "1" else ""
    return ids, more, formatting


def _fragments(messages, detail, formatting):
    blocks = {sha: text if detail else text.partition("\n")[0][:300] for sha, (_, text) in messages.items()}
    if formatting in ("common_mark", "textile") and blocks:
        try:
            return json.loads(render_markup(dict(blocks=blocks, formatting=formatting, links={}, images={},
                                                 attachments={}, includes={}, issues={}, recent={})))
        except (OSError, ValueError):
            # Optional formatters may be absent on read-only installations.
            pass
    return {sha: f"<p>{escape(text)}</p>" for sha, text in blocks.items()}


def _check_annotations(db, repo, lines):
    # Git follows renames into older commits. Link only to imported changesets.
    ids = {sha for sha, _, _, _ in lines}
    ids.update(previous[0] for _, _, previous, _ in lines if previous)
    ordered = sorted(ids)
    for start in range(0, len(ordered), MAX_ROWS):
        batch = ordered[start:start + MAX_ROWS]
        rows = db.execute(f"""SELECT {repo.column} FROM changesets WHERE repository_id=?
            AND {repo.column} IN ({','.join('?' for _ in batch)})""", (repo.id, *batch))
        if {row[0] for row in rows} != set(batch):
            raise ProjectNotFound


def _request(route, query):
    path = route["path"] or ""
    if path and not valid_path(path):
        raise ProjectNotFound
    action = route["action"]
    if not path and action in ("entry", "raw", "changes", "annotate"):
        raise ProjectNotFound
    if action and (route["single"] or route["log"] and not route["rev"]):
        raise ProjectNotFound
    extension = route["extension"]
    if extension and (action, extension) not in (("graph", ".json"), ("diff", ".diff")):
        raise ProjectNotFound
    if action in ("statistics", "graph"):
        if route["rev"] or path:
            raise ProjectNotFound
        params = query_parameters(query, {"graph"} if action == "graph" else set())
        if action == "graph" and params.get("graph") not in GRAPHS:
            raise ProjectNotFound
    elif action == "diff":
        params = query_parameters(query, {"rev", "rev_to", "type", "format"})
        if params.get("type", "inline") not in ("inline", "sbs"):
            raise InvalidProjectQuery
        if params.get("format", "html") not in ("html", "diff") or extension and "format" in params:
            raise InvalidProjectQuery
    else:
        params = query_parameters(query, {"rev", "page"})
    rev = route["rev"] or params.get("rev")
    if route["rev"] and "rev" in params:
        raise InvalidProjectQuery
    for sha in (rev, params.get("rev_to")):
        if sha is not None and not re.fullmatch(REVISION, sha):
            raise InvalidProjectQuery
    page = params.get("page", "1")
    if not re.fullmatch("[1-9][0-9]{0,3}", page) or int(page) > LAST_PAGE:
        raise InvalidProjectQuery
    return Request(path, rev, params.get("rev_to"), int(page) if "page" in params else None,
                   params.get("type", "inline"), extension == ".diff" or params.get("format") == "diff",
                   params.get("graph"))


def _recheck(database, credential, session):
    if session:
        return editor_snapshot(database, credential, session)
    return authenticated_snapshot(database, credential, record_usage=False)


def _binding(mapping, root, repo):
    if repo.svn:
        from python_core_repository_svn import binding
        return binding(mapping.get(repo.id), root, repo)
    from python_core_repository_git import mirror
    return mirror(mapping, root, repo)


def _reader(binding, repo):
    if repo.svn:
        from python_core_repository_svn import Subversion
        return Subversion(binding[0], repo.revision, repo.checkpoint)
    from python_core_repository_git import Git
    git = Git(binding[0], repo.revision, repo.checkpoint)
    if repo.action in ("revision", "link"):
        git.run("cat-file", "-e", repo.revision + "^{commit}")
    return git


def change_repository(database, credential, route, method, query, headers, body, host, language, registry, root,
                      *, session=None):
    from python_core_repository_git import worker

    if query:
        raise InvalidProjectQuery
    submitted = links.submission(route, method, headers, body, host, session)
    request = Request("", route["rev"], None, None, "inline", False, None)
    fetch = session.repository_fetch if session else None
    with _recheck(database, credential, session) as (db, caller):
        repo = _select(db, caller, route, request, fetch=fetch)
        change = _id(links.changeset(db, repo)["id"])
    try:
        binding = _binding(worker.read_registry(registry), root, repo)
        _reader(binding, repo)
        with editor_snapshot(database, credential, session, submitted[0]) as (db, caller):
            if (repo != _select(db, caller, route, request, fetch=fetch) or change != links.changeset(db, repo)["id"]
                    or binding != _binding(worker.read_registry(registry), root, repo)):
                raise ProjectUnavailable
            return links.update(db, caller, repo, change, route, submitted, language)
    except worker.SyncError as error:
        raise ValueError("Mirror check failed") from error


def _switcher(db, repo, mapping, key):
    """List only other imported, registered repositories in the authorized project."""
    rows = db.execute(f"""SELECT id,substr(identifier,1,255),url,type FROM repositories r
        WHERE project_id=? AND id<>? AND {ELIGIBLE} ORDER BY CASE WHEN is_default THEN 0 ELSE 1 END,id LIMIT ?""",
                      (repo.project, repo.id, MAX_ROWS))
    items = []
    for rid, name, url, kind in rows:
        if registered(mapping.get(rid), url, kind):
            items.append(f'<a href="/projects/{key}/repository/{_id(rid)}">{escape(name or str(rid))}</a>')
    if not items:
        return ""
    return ('<details class="switcher"><summary>Switch repository</summary>'
            '<nav aria-label="Other repositories">' + "".join(items) + "</nav></details>")


def read_repository(database, credential, route, query, registry, root, overview, *, issues=False, writable=False,
                    session=None, method="GET"):
    # Only this opt-in backend requires the Linux worker's mirror and process primitives.
    from python_core_repository_git import worker

    request = _request(route, query)
    path = request.path
    fetch = session.repository_fetch if session else None
    latest = not (path or request.rev or request.page or route["log"] or route["single"])
    rows = None
    with editor_snapshot(database, credential, session) as (db, caller):
        repo = _select(db, caller, route, request, browser=session is not None, fetch=fetch)
        if repo.local and latest and method == "GET" and repo.action in ("browse", "show"):
            rows = fetch.prepare(db, repo)
        if repo.action == "revision":
            candidates = _neighbors(db, repo, links.changeset(db, repo))
        elif repo.action == "annotate":
            initial = file_preview.policy(db)
    if request.page and repo.action not in ("revisions", "changes"):
        raise InvalidProjectQuery
    if rows is not None:
        fetch.refresh(session, route, request, repo, rows)
        with session.snapshot(database) as (db, caller):
            updated = _select(db, caller, route, request, browser=True, fetch=fetch)
            if (updated.uid, updated.id, updated.url, updated.local, updated.action) != (
                    repo.uid, repo.id, repo.url, repo.local, repo.action):
                raise ProjectUnavailable
            repo = updated
    ids, more, content = [], False, None
    try:
        binding = _binding(worker.read_registry(registry), root, repo)
        source = _reader(binding, repo)
        if repo.action in ("browse", "show"):
            content = source.tree(path)
        elif repo.action in ("entry", "raw"):
            content = source.blob(path)
        elif repo.action == "annotate":
            content = source.annotate(path, initial)
        elif repo.action in ("statistics", "graph"):
            content = source.history_ids()
        elif repo.action in ("changes", "revisions"):
            ids, more = source.revisions(path, request.page or 1)
        elif repo.action == "revision":
            ids = [repo.revision]
            content = set()
            for sha in dict.fromkeys(sha for _, sha in candidates):
                try:
                    source.verify(sha)
                except ProjectNotFound:
                    continue
                content.add(sha)
        elif repo.action == "diff":
            content = source.diff(path, request.rev_to)
        else:
            raise ProjectNotFound
        mapping = worker.read_registry(registry)
        if binding != _binding(mapping, root, repo):
            raise ProjectUnavailable
    except worker.SyncError as error:
        raise ValueError("Mirror read failed") from error
    navigation = ""
    with _recheck(database, credential, session) as (db, caller):
        if repo != _select(db, caller, route, request, browser=session is not None, fetch=fetch):
            raise ProjectUnavailable
        if session and not (request.graph or request.patch or repo.action == "raw"):
            navigation = session.workspace_nav() + _switcher(db, repo, mapping, route["key"])
            if repo.local and latest and repo.action in ("browse", "show"):
                from python_core_repository_fetch import button
                navigation += button(db, caller, session, route["key"], repo)
        policy = file_preview.policy(db) if repo.action in ("entry", "annotate", "diff") and not request.patch else None
        formatting = ""
        if repo.action in ("revision", "revisions", "changes"):
            ids, more, formatting = _history(db, repo, request, ids, more)
        messages = _messages(db, repo, ids)
        if repo.action == "revision":
            content = _detail(db, caller, repo, route["key"], content, issues, writable, session)
        elif repo.action == "annotate":
            if policy != initial:
                raise ProjectUnavailable
            _check_annotations(db, repo, content)
        elif repo.action in ("statistics", "graph"):
            content = statistics(db, repo, content)
    if repo.action == "raw" or request.patch:
        if request.patch:
            suffix = f"_r{request.rev_to}" if request.rev_to else ""
            name, media = f"changeset_r{repo.revision}{suffix}.diff", b"text/x-patch"
        else:
            name, media = path.split("/")[-1], b"application/octet-stream"
        return content, [(b"content-type", media), (b"cache-control", b"private, no-store"),
                         (b"content-disposition", _disposition(name, "", attachment=True)),
                         (b"x-content-type-options", b"nosniff"), (b"content-security-policy", CSP)]
    if request.graph:
        document = WikiDocument(json.dumps(content[request.graph]).encode(), "json", None)
    else:
        document = _render(route, repo, request, content, messages, ids, more, overview, navigation, policy, formatting)
    return document.content, document.headers()


STYLE = views.STYLE + links.STYLE + """
body{max-width:78rem;background:#f4f7fb;color:#19324b}
header,nav,.row{display:flex;align-items:center;flex-wrap:wrap;gap:.65rem}
header{justify-content:space-between}h1{font-size:1.5rem;margin:.5rem 0}
header span,.type{color:#115b54;background:#dff4ee;padding:.22rem .55rem;border-radius:.5rem;font-weight:600}
nav{border:none}nav a{font-weight:600}a:focus-visible{outline:3px solid #2671ad;outline-offset:3px}
.switcher{margin:.4rem 0}.switcher summary{width:fit-content;cursor:pointer;color:#155e9c;font-weight:600}
.switcher nav{padding:.6rem 1rem;background:#edf4fc;border-radius:.5rem}
section{background:white;border:1px solid #cbd9e5;border-radius:.75rem;overflow:hidden}
.row{padding:.65rem 1rem;border-bottom:1px solid #e0e8ef}.row:last-child{border:0}
.type{font-size:.8rem;text-align:center;width:4rem}.row a{flex:1;min-width:6rem}
small,time{font-size:.85rem;color:#486077}article{padding:1rem;border-bottom:1px solid #dbe4ec}
article p{margin:.3rem 0;white-space:pre-wrap}article a{margin-right:1rem}
pre{margin:0;padding:1rem;overflow:auto;font-size:.9rem;line-height:1.55;tab-size:4;background:white}
pre span{display:block;min-width:100%;width:fit-content}.add{background:#dbf6e6;color:#105335}
.del{background:#ffebec;color:#83282e}.hunk{color:#15588c;background:#e6f2ff}
@media(max-width:38rem){body{padding:0 .6rem;margin:1rem auto}.row{padding:.6rem}time{display:block}}
"""


def _directory(entries, path, revision):
    rows = []
    remaining = MAX_OUTPUT
    prefix = quote(path) + "/" if path else ""
    for kind, mode, raw, size in entries:
        name = raw.decode("utf-8", "replace")
        child = f"{path}/{name}" if path else name
        directory = kind == b"tree"
        label = "Folder" if directory else "Module" if kind == b"commit" else "Link" if mode == b"120000" else "File"
        title = escape(name)
        if kind in (b"tree", b"blob") and name.encode() == raw and valid_path(child):
            action = "browse" if directory else "entry"
            title = f'<a href="{revision}/{action}/{prefix}{quote(name)}">{title}</a>'
        suffix = f"<small>{int(size):,} bytes</small>" if size.isdigit() else ""
        row = f'<div class="row"><span class="type">{label}</span>{title}{suffix}</div>'
        remaining -= len(row.encode())
        if remaining < 0:
            raise ValueError("Directory listing too large")
        rows.append(row)
    return "".join(rows) or '<div class="row">Empty directory</div>'


def _render(route, repo, request, content, messages, ids, more, overview, navigation, policy, formatting):
    path, page = request.path, request.page or 1
    more = more and page < LAST_PAGE
    project = "/projects/" + route["key"]
    base = f"{project}/repository/{repo.id}"
    revision = f"{base}/revisions/{repo.revision}"
    title = f"{repo.name} / {repo.identifier}"
    branch = repo.ref.removeprefix("refs/heads/")
    parts = [_start(title, STYLE), navigation, f'<header><h1>{escape(title)}</h1>'
             f'<span>{escape(branch)} · {repo.revision[:12]}</span></header>', '<nav aria-label="Repository">']
    if overview:
        parts.append(f'<a href="{project}">Overview</a>')
    if repo.browse:
        parts.append(f'<a href="{revision}/browse">Files</a>')
        parts.append(f'<a href="{revision}/diff">Diff</a>')
        parts.append(f'<a href="{base}/statistics">Statistics</a>')
    if repo.history:
        parts.append(f'<a href="{base}/revisions">Revisions</a>')
        parts.append(f'<a href="{revision}">Commit</a>')
    if repo.revision != repo.checkpoint:
        parts.append(f'<a href="{base}">Latest</a>')
    parts.append("</nav>")
    if path:
        parts.append('<nav aria-label="Path">')
        segments = path.split("/")
        for index, name in enumerate(segments[:-1], 1):
            parent = quote("/".join(segments[:index]))
            parts.append(f'<a href="{revision}/browse/{parent}">{escape(name)}</a> /')
        parts.append(f'<strong>{escape(segments[-1])}</strong>')
        if repo.action in ("entry", "annotate"):
            other, label = ("annotate", "Annotate") if repo.action == "entry" else ("entry", "Source")
            parts.append(f'<a href="{revision}/{other}/{quote(path)}">{label}</a>')
            parts.append(f'<a href="{revision}/raw/{quote(path)}">Download</a>')
        if repo.history:
            parts.append(f'<a href="{base}/changes/{quote(path)}?rev={repo.revision}">History</a>')
        parts.append(f'<a href="{revision}/diff/{quote(path)}">Path diff</a></nav>')
    parts.append("<section>")
    if repo.action in ("browse", "show"):
        parts.append(_directory(content, path, revision))
    elif repo.action == "entry":
        parts.append(views.preview(content, policy))
    elif repo.action == "diff":
        parts.append(views.diff_actions(revision, request))
        parts.append(views.preview(content, policy, request.mode))
    elif repo.action == "annotate":
        parts.append(views.annotations(content, base, repo.history, valid_path))
    elif repo.action == "statistics":
        parts.append(charts(content, base))
    else:
        if repo.browse:
            parts.append(views.comparison(base, path, ids, messages))
        fragments = _fragments(messages, repo.action == "revision", formatting)
        for sha in ids:
            date = messages[sha][0]
            url = f"{base}/revisions/{sha}"
            parts.append(f'<article><a href="{url}"><code>{sha[:12]}</code></a><time>{escape(date)}</time>')
            parts.append(fragments[sha])
            if repo.browse:
                parts.append(f'<a href="{url}/browse">Files</a><a href="{url}/diff">Diff</a>')
            parts.append("</article>")
        if repo.action == "revision":
            parts.append(content)
        if not ids:
            parts.append('<div class="row">No revisions</div>')
    parts.append("</section>")
    if page > 1 or more:
        target = base + ("/changes/" + quote(path) if path else "/revisions") + f"?rev={repo.revision}&amp;page="
        parts.append('<nav aria-label="Pages">')
        if page > 1:
            parts.append(f'<a href="{target}{page-1}">Newer</a>')
        if more:
            parts.append(f'<a href="{target}{page+1}">Older</a>')
        parts.append("</nav>")
    parts.append("</main></body></html>")
    body = "".join(parts).encode()
    if len(body) > MAX_OUTPUT:
        raise ValueError("Repository page too large")
    return WikiDocument(body, "html", None, policy=FORM_POLICY)


def _neighbors(db, repo, row):
    """Return adjacent revisions or bounded candidates for a Git ancestry check."""
    if repo.svn:
        number = int(repo.revision)
        return [(label, str(n)) for label, n in (("Previous", number - 1), ("Next", number + 1))
                if 1 <= n <= int(repo.checkpoint) and db.execute(
                    "SELECT 1 FROM changesets WHERE repository_id=? AND revision=? LIMIT 1",
                    (repo.id, str(n))).fetchone()]
    change = _id(row["id"])
    candidates = []
    for title, op, order in (("Previous", "<", "DESC"), ("Next", ">", "ASC")):
        neighbor = db.execute(f"""SELECT scmid FROM changesets WHERE repository_id=?
            AND (committed_on,id) {op} (?,?) ORDER BY committed_on {order},id {order} LIMIT 1""",
                              (repo.id, row["committed_on"], change)).fetchone()
        if neighbor and neighbor[0]:
            candidates.append((title, neighbor[0]))
    for title, column, other in (("Parent", "changeset_id", "parent_id"), ("Child", "parent_id", "changeset_id")):
        edges = db.execute(f"""SELECT c.scmid FROM changeset_parents e JOIN changesets c ON c.id=e.{other}
            WHERE e.{column}=? AND c.repository_id=? ORDER BY c.id LIMIT ?""", (change, repo.id, MAX_EDGES))
        candidates.extend((f"{title} {sha[:12]}", sha) for sha, in edges if sha)
    return candidates


def _detail(db, caller, repo, key, reachable, issues, writable, session):
    row = links.changeset(db, repo)
    change = _id(row["id"])
    base = f"/projects/{key}/repository/{repo.id}/revisions"
    url = f"{base}/{repo.revision}"
    author = row["committer"]
    if row["user_id"]:
        mapped = assignees(db, {_id(row["user_id"])}, anonymous="Anonymous")
        if row["user_id"] in mapped:
            author = mapped[row["user_id"]]["name"]
    parts = [f'<div class="row"><strong>{escape(views.author_label(author))}</strong>'
             f'<code>{repo.revision}</code></div>', '<nav class="row" aria-label="Revision history">']
    for title, sha in _neighbors(db, repo, row):
        if sha in reachable:
            parts.append(f'<a href="{base}/{sha}">{title}</a>')
    parts.append("</nav>")
    if issues:
        parts.append(links.related(db, caller, repo, change, url, writable, session))
    if repo.browse:
        files = db.execute("""SELECT action,substr(path,1,1025) FROM changes WHERE changeset_id=?
            ORDER BY path LIMIT ?""", (change, MAX_ROWS + 1)).fetchall()
        if files:
            parts.append('<div class="files"><h2 class="row">Changed files</h2>')
            labels = {"A": "Added", "M": "Modified", "D": "Deleted", "T": "Type changed"}
            for action, path in files[:MAX_ROWS]:
                if repo.svn:
                    path = path.removeprefix("/")
                name = escape(path[:1024]) + ("…" if len(path) > 1024 else "")
                if valid_path(path):
                    target = "diff" if action == "D" or repo.svn else "entry"
                    name = f'<a href="{url}/{target}/{quote(path)}">{name}</a>'
                parts.append(f'<div class="row"><strong>{labels.get(action, "Changed")}</strong>{name}</div>')
            if len(files) > MAX_ROWS:
                parts.append(f'<div class="row">Showing the first {MAX_ROWS} files.</div>')
            parts.append("</div>")
    return "".join(parts)


def issue_revisions(db, caller, iid):
    """Use the same repository visibility as the issue API before linking to commit pages."""
    if not caller.permits_scope("view_project"):
        return []
    owners = changeset_projects(db, caller, iid, preview=True)
    if not owners:
        return []
    rows = db.execute(f"""SELECT r.project_id,r.id,r.type,c.revision,c.scmid,substr(c.comments,1,240)
        FROM changesets_issues ci JOIN changesets c ON c.id=ci.changeset_id
        JOIN repositories r ON r.id=c.repository_id WHERE ci.issue_id=? AND {ELIGIBLE}
        AND r.project_id IN ({','.join('?' for _ in owners)}) ORDER BY c.committed_on DESC,c.id DESC LIMIT ?""",
                      (iid, *owners, MAX_ROWS + 1))
    result = []
    for pid, rid, kind, revision, scmid, message in rows:
        ref, pattern = (revision, NUMBER) if kind == "Repository::Subversion" else (scmid, SHA)
        if ref and re.fullmatch(pattern, ref):
            url = f"/projects/{_id(pid)}/repository/{_id(rid)}/revisions/{ref}"
            result.append((url, ref[:12], (message or "").partition("\n")[0]))
    return result
