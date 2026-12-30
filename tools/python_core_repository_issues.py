# SPDX-License-Identifier: GPL-2.0-or-later
"""Issue visibility and manual changeset references on the Redmine join table."""

from html import escape

from python_catalog import MAX_ROWS, WriteOperation
from python_core_field_forms import revision
from python_core_issues import access_for_projects
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_visibility
from python_core_wiki_editor import FORM_POLICY
from python_core_wiki_export import WikiDocument
from python_core_wiki_render import _start
from python_core_workflow_forms import project_action, project_form
from python_core_writes import (
    FieldError, WriteResponse, check_form_request, decode_body, identifier, unique_fields, validation_errors,
)
from python_trackers_route import _id

STYLE = """
.references{padding:1rem;background:#f6fafc}.references h2,.files h2{font-size:1.2rem;margin:.25rem 0 .75rem}
.references ul{padding:0;list-style:none}.references li,.references form{display:flex;align-items:center;gap:.6rem;
flex-wrap:wrap}.references li{border-bottom:1px solid #d6e3ee;padding:.55rem 0;justify-content:space-between}
.references li a{flex:1;min-width:min(13rem,100%)}.references button,.references input{border-radius:.4rem;
font:inherit;box-sizing:border-box;max-width:100%;padding:.42rem .75rem}
.references input{border:1px solid #8098ae;width:10rem}.references button{border:0;cursor:pointer;color:white;
font-weight:600;background:#115b54}.references li button{background:#fbe7df;color:#893614;font-size:.87rem}
.references :focus-visible{outline:3px solid #2671ad;outline-offset:2px}
"""


def changeset(db, repo):
    rows = db.execute(f"""SELECT id,committer,user_id,committed_on FROM changesets
        WHERE repository_id=? AND {repo.column}=? LIMIT 2""", (repo.id, repo.revision)).fetchall()
    if len(rows) != 1:
        raise ProjectNotFound
    return rows[0]


def _issues(db, caller, *, change=None, target=None):
    """Resolve only projects involved in this request, using the issue reader's grants."""
    join = ""
    if change is not None:
        join = "JOIN changesets_issues ci ON ci.issue_id=i.id"
        condition, value = "ci.changeset_id=?", change
    else:
        condition, value = "i.id=?", target
    visible, args = project_visibility("p", caller, "view_issues")
    projects = db.execute(f"""SELECT DISTINCT p.id FROM issues i {join}
        JOIN projects p ON p.id=i.project_id JOIN enabled_modules m ON m.project_id=p.id
        WHERE {condition} AND p.status IN (1,5) AND m.name='issue_tracking' AND {visible}
        ORDER BY p.id LIMIT ?""", (value, *args, MAX_ROWS)).fetchall()
    if not projects:
        return []
    ids = [_id(row[0]) for row in projects]
    access = access_for_projects(db, ids, caller, issue_projects=set(ids), time_projects=set())
    allowed, args = access.visible()
    return db.execute(f"""SELECT i.id,i.project_id,substr(i.subject,1,255) AS subject,t.name AS tracker
        FROM issues i {join}
        JOIN trackers t ON t.id=i.tracker_id WHERE {condition} AND {allowed}
        ORDER BY i.id LIMIT ?""", (value, *args, MAX_ROWS + 1)).fetchall()


def _in_scope(db, owner, target):
    if owner == target:
        return True
    setting = db.execute("SELECT value FROM settings WHERE name='commit_cross_project_ref'").fetchone()
    if setting and setting[0] == "1":
        return True
    return bool(db.execute("""SELECT 1 FROM projects a JOIN projects b
        ON (a.lft<b.lft AND b.rgt<a.rgt) OR (b.lft<a.lft AND a.rgt<b.rgt)
        WHERE a.id=? AND b.id=?""", (owner, target)).fetchone())


def _version(repo, change, issues):
    return revision(None, repo.uid, repo.project, repo.id, repo.revision, change,
                    tuple(_id(row["id"]) for row in issues))


def related(db, caller, repo, change, url, writable, session=None):
    issues = _issues(db, caller, change=change)
    manage = writable and repo.manage and caller.permits_scope("view_issues")
    if not issues and not manage:
        return ""
    token = _version(repo, change, issues)
    parts = ['<div class="references" id="related-issues"><h2>Related issues</h2><ul>']
    for row in issues[:MAX_ROWS]:
        iid = _id(row["id"])
        parts.append(f'<li id="related-issue-{iid}"><a href="/issues/{iid}">'
                     f'{escape(row["tracker"])} #{iid} · {escape(row["subject"])}</a>')
        if manage:
            parts.append(project_form(f"{url}/issues/{iid}", token, session, "delete")
                         + f'<button aria-label="Unlink issue {iid}">Unlink</button></form>')
        parts.append("</li>")
    parts.append("</ul>")
    if len(issues) > MAX_ROWS:
        parts.append(f"<p>Showing the first {MAX_ROWS} related issues.</p>")
    if manage:
        parts.append(project_form(url + "/issues", token, session)
                     + '<label for="issue-id">Issue number</label>'
                     '<input id="issue-id" name="issue_id" placeholder="#123" required maxlength="20" '
                     'pattern="#?[1-9][0-9]{0,18}"><button>Link issue</button></form>')
    return "".join(parts) + "</div>"


def _xml(root):
    if root.tag == "issue_id" and not len(root) and root.attrib in ({}, {"type": "integer"}):
        return {"issue_id": root.text}
    if (root.tag not in ("request", "issue") or root.attrib or (root.text or "").strip()
            or len(root) != 1 or (root[0].tail or "").strip() or root[0].tag != "issue_id"):
        raise InvalidProjectQuery
    return _xml(root[0])


def submission(route, method, headers, body, host, session=None):
    api = route["format"]
    remove = route["iid"]
    if session and (api or method != "POST"):
        raise ProjectUnavailable
    if not api:
        check_form_request(headers, host)
    elif any((k == b"origin" and v.lower() != b"https://" + host)
             or (k == b"sec-fetch-site" and v != b"same-origin") for k, v in headers):
        raise ProjectUnavailable
    operation = WriteOperation.UNLINK_CHANGESET if remove else WriteOperation.LINK_CHANGESET
    if method == "DELETE":
        if body:
            raise InvalidProjectQuery
        return operation, identifier(remove), None
    params = decode_body(headers, body, json_fields=lambda data: data, xml_fields=_xml,
                         form_fields=unique_fields, max_form_fields=3 if session else 2)
    if not isinstance(params, dict):
        raise InvalidProjectQuery
    token = None
    if not api:
        token = params.pop("revision", None)
        if not token:
            raise InvalidProjectQuery
        if session:
            action = project_action(route[0], "delete" if remove else "post", token)
            session.check_form_token(action, params.pop("authenticity_token", ""))
    if remove:
        if params != {"_method": "delete"}:
            raise InvalidProjectQuery
        return operation, identifier(remove), token
    if set(params) != {"issue_id"}:
        raise InvalidProjectQuery
    value = params["issue_id"]
    try:
        iid = identifier(value.removeprefix("#") if isinstance(value, str) else value)
    except InvalidProjectQuery:
        iid = None
    return operation, iid, token


def _error(url, status, message):
    html = (_start("Related issues") + f'<p role="alert">{message}</p>'
            f'<a href="{url}">Return to revision</a></main></body></html>')
    return WikiDocument(html.encode(), "html", None, FORM_POLICY, status=status)


def update(db, caller, repo, change, route, submitted, language):
    operation, iid, token = submitted
    url = f'/projects/{route["key"]}/repository/{repo.id}/revisions/{repo.revision}'
    if token is not None and token != _version(repo, change, _issues(db, caller, change=change)):
        return _error(url, 409, "Related issues changed. Reload the revision and try again.")
    targets = _issues(db, caller, target=iid) if iid else []
    if operation is WriteOperation.UNLINK_CHANGESET:
        if targets:
            db.execute("DELETE FROM changesets_issues WHERE changeset_id=? AND issue_id=?", (change, iid))
    else:
        if (not targets or not _in_scope(db, repo.project, targets[0]["project_id"])
                or db.execute("SELECT 1 FROM changesets_issues WHERE changeset_id=? AND issue_id=?",
                              (change, iid)).fetchone()):
            if route["format"]:
                return validation_errors(db, caller.uid, language, [FieldError("issue", "invalid")], route["format"])
            return _error(url, 422, "Choose a visible, eligible issue that is not already linked.")
        db.execute("INSERT INTO changesets_issues(changeset_id,issue_id) VALUES(?,?)", (change, iid))
    return WriteResponse(204) if route["format"] else WriteResponse(302, location=url.encode())
