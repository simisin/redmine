# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticated views of Git repositories imported by the signed push worker."""

import re
from dataclasses import dataclass
from html import escape
from urllib.parse import quote

from python_core_auth import authenticated_snapshot
from python_core_downloads import CSP, _disposition
from python_core_issues import access_for_projects
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, query_parameters, visible_project,
)
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import MAX_OUTPUT, _start

SHA = r"[0-9a-f]{40}"
LAST_PAGE = 9999
ROUTE = re.compile(
    r"/projects/(?P<key>[a-zA-Z0-9_-]{1,100})/repository"
    r"(?:/(?P<repo>[a-zA-Z0-9_-]{1,100})"
    rf"(?:/(?P<log>revisions)(?:/(?P<rev>{SHA}))?|/(?P<single>revision))?"
    r"(?:/(?P<action>browse|show|entry|raw|changes|diff)(?:/(?P<path>.+))?)?)?"
)
ELIGIBLE = """r.type='Repository::Git' AND r.git_host_reference_only=1
    AND r.git_host_checkpoint_ref IS NOT NULL AND EXISTS (
        SELECT 1 FROM changesets c WHERE c.repository_id=r.id AND c.scmid=r.git_host_checkpoint_sha)
    AND EXISTS (SELECT 1 FROM enabled_modules e WHERE e.project_id=r.project_id AND e.name='repository')"""


def has_repository(db, pid, access):
    return (access.permits(pid, "browse_repository") or access.permits(pid, "view_changesets")) and bool(
        db.execute(f"SELECT 1 FROM repositories r WHERE r.project_id=? AND r.is_default=1 AND {ELIGIBLE}",
                   (pid,)).fetchone())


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
    action: str


def _select(db, caller, route, rev):
    project = visible_project(db, route["key"], caller)
    pid = project["id"]
    access = access_for_projects(db, [pid], caller, issue_projects=set(), time_projects=set())
    browse = access.permits(pid, "browse_repository")
    history = access.permits(pid, "view_changesets")
    action = route["action"]
    if not action:
        if route["rev"] or route["single"]:
            action = "revision"
        elif route["log"] or not browse:
            action = "revisions"
        else:
            action = "browse"
    if action not in ("revision", "revisions") and not browse:
        raise ProjectUnavailable
    if action in ("revision", "revisions", "changes") and not history:
        raise ProjectUnavailable
    repo = route["repo"]
    column = "is_default" if not repo else "id" if repo.isdigit() else "identifier"
    rows = db.execute(f"""SELECT id,identifier,url,git_host_checkpoint_ref,git_host_checkpoint_sha
        FROM repositories r WHERE r.project_id=? AND r.{column}=? AND {ELIGIBLE} LIMIT 2""",
                      (pid, repo or 1)).fetchall()
    if len(rows) != 1:
        raise ProjectNotFound
    rid, identifier, url, ref, head = rows[0]
    if rev and rev != head and not db.execute(
            "SELECT 1 FROM changesets WHERE repository_id=? AND scmid=?", (rid, rev)).fetchone():
        raise ProjectNotFound
    return Selection(caller.uid, pid, project["name"], rid, identifier or str(rid), url, ref, head,
                     rev or head, browse, history, action)


def _messages(db, rid, ids):
    if not ids:
        return {}
    rows = db.execute(f"""SELECT scmid,committed_on,substr(comments,1,61440)
        FROM changesets WHERE repository_id=? AND scmid IN ({','.join('?' for _ in ids)}) LIMIT ?""",
                      (rid, *ids, len(ids) + 1)).fetchall()
    result = {sha: (date, message or "") for sha, date, message in rows}
    if len(rows) != len(ids) or len(result) != len(ids):
        raise ProjectNotFound
    return result


def _request(route, query):
    path = route["path"] or ""
    if path and not valid_path(path):
        raise ProjectNotFound
    if not path and route["action"] in ("entry", "raw", "changes"):
        raise ProjectNotFound
    if route["action"] and (route["single"] or route["log"] and not route["rev"]):
        raise ProjectNotFound
    params = query_parameters(query, {"rev", "page"})
    rev = route["rev"] or params.get("rev")
    if route["rev"] and "rev" in params:
        raise InvalidProjectQuery
    if rev is not None and not re.fullmatch(SHA, rev):
        raise InvalidProjectQuery
    page = params.get("page", "1")
    if not re.fullmatch("[1-9][0-9]{0,3}", page) or int(page) > LAST_PAGE:
        raise InvalidProjectQuery
    return path, rev, int(page), "page" in params


def read_repository(database, credential, route, query, registry, root, overview):
    # Only this opt-in backend requires the Linux worker's mirror and process primitives.
    from python_core_repository_git import Git, mirror, worker

    path, rev, page, paged = _request(route, query)
    with authenticated_snapshot(database, credential) as (db, caller):
        repo = _select(db, caller, route, rev)
    if paged and repo.action not in ("revisions", "changes"):
        raise InvalidProjectQuery
    ids, more, content = [], False, None
    try:
        binding = mirror(registry, root, repo)
        git = Git(binding[0], repo.revision, repo.checkpoint)
        if repo.action in ("browse", "show"):
            content = git.tree(path)
        elif repo.action in ("entry", "raw"):
            content = git.blob(path)
        elif repo.action in ("changes", "revisions"):
            ids, more = git.revisions(path, page)
        elif repo.action == "revision":
            ids = [repo.revision]
        elif repo.action == "diff":
            content = git.diff(path)
        else:
            raise ProjectNotFound
        if binding != mirror(registry, root, repo):
            raise ProjectUnavailable
    except worker.SyncError as error:
        raise ValueError("Mirror read failed") from error
    with authenticated_snapshot(database, credential, record_usage=False) as (db, caller):
        if repo != _select(db, caller, route, rev):
            raise ProjectUnavailable
        messages = _messages(db, repo.id, ids)
    if repo.action == "raw":
        return content, [(b"content-type", b"application/octet-stream"), (b"cache-control", b"private, no-store"),
                         (b"content-disposition", _disposition(path.split("/")[-1], "", attachment=True)),
                         (b"x-content-type-options", b"nosniff"), (b"content-security-policy", CSP)]
    document = _render(route, repo, path, content, messages, ids, page, more and page < LAST_PAGE, overview)
    return document.content, document.headers()


STYLE = """
body{max-width:78rem;background:#f4f7fb;color:#19324b}
header,nav,.row{display:flex;align-items:center;flex-wrap:wrap;gap:.65rem}
header{justify-content:space-between}h1{font-size:1.5rem;margin:.5rem 0}
header span,.type{color:#115b54;background:#dff4ee;padding:.22rem .55rem;border-radius:.5rem;font-weight:600}
nav{border:none}nav a{font-weight:600}a:focus-visible{outline:3px solid #2671ad;outline-offset:3px}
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


def _preview(data, diff):
    if not data:
        return '<div class="row">No changes</div>' if diff else '<div class="row">Empty file</div>'
    if b"\0" in data or len(data) > 512 * 1024 or data.count(b"\n") > 12000:
        return '<div class="row">Preview unavailable for binary or large content.</div>'
    text = escape(data.decode("utf-8", "replace"), quote=False)
    if diff:
        lines = []
        styles = {"+": "add", "-": "del"}
        for line in text.removesuffix("\n").split("\n"):
            style = "hunk" if line.startswith("@@") else styles.get(line[:1], "")
            lines.append(f'<span class="{style}">{line or " "}</span>')
        text = "".join(lines)
    return f'<pre tabindex="0"><code>{text}</code></pre>'


def _render(route, repo, path, content, messages, ids, page, more, overview):
    project = "/projects/" + route["key"]
    base = f"{project}/repository/{repo.id}"
    revision = f"{base}/revisions/{repo.revision}"
    title = f"{repo.name} / {repo.identifier}"
    branch = repo.ref.removeprefix("refs/heads/")
    parts = [_start(title, STYLE), f'<header><h1>{escape(title)}</h1>'
             f'<span>{escape(branch)} · {repo.revision[:12]}</span></header>', '<nav aria-label="Repository">']
    if overview:
        parts.append(f'<a href="{project}">Overview</a>')
    if repo.browse:
        parts.append(f'<a href="{revision}/browse">Files</a>')
        parts.append(f'<a href="{revision}/diff">Diff</a>')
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
        if repo.action == "entry":
            parts.append(f'<a href="{revision}/raw/{quote(path)}">Download</a>')
        if repo.history:
            parts.append(f'<a href="{base}/changes/{quote(path)}?rev={repo.revision}">History</a>')
        parts.append(f'<a href="{revision}/diff/{quote(path)}">Path diff</a></nav>')
    parts.append("<section>")
    if repo.action in ("browse", "show"):
        parts.append(_directory(content, path, revision))
    elif repo.action in ("entry", "diff"):
        parts.append(_preview(content, repo.action == "diff"))
    else:
        for sha in ids:
            date, message = messages[sha]
            url = f"{base}/revisions/{sha}"
            parts.append(f'<article><a href="{url}"><code>{sha[:12]}</code></a><time>{escape(date)}</time>')
            if repo.action != "revision":
                message = message.partition("\n")[0][:300]
            parts.append(f'<p>{escape(message)}</p>')
            if repo.browse:
                parts.append(f'<a href="{url}/browse">Files</a><a href="{url}/diff">Diff</a>')
            parts.append("</article>")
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
    return WikiDocument(body, "html", None, policy=b"default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'")
