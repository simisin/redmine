# SPDX-License-Identifier: GPL-2.0-or-later
"""Rebuild selected project records without retaining source ownership links."""

from python_core_attachments import extension_allowed
from python_core_auth import Caller
from python_core_content_mail import enqueue as document_mail
from python_core_custom_fields import _list_values
from python_core_issue_copy import bind_attachments
from python_core_membership_writes import GrantChanges, bounded_rows
from python_core_project_copy_issues import copy_issues
from python_core_projects import ProjectUnavailable
from python_core_time_policy import local_day
from python_core_version_writes import insert_version
from python_core_webhooks import enqueue_version, enqueue_wiki
from python_core_wiki_mail import enqueue as wiki_mail
from python_core_wiki_writes import _revision, _snapshot
from python_core_write_fields import prepare_fields, save_fields


def _members(db, source, pid):
    grants = GrantChanges(db)
    rows = bounded_rows(db, """
        SELECT m.user_id,m.mail_notification,mr.role_id FROM members m
        JOIN users u ON u.id=m.user_id JOIN member_roles mr ON mr.member_id=m.id
        WHERE m.project_id=? AND mr.inherited_from IS NULL
        ORDER BY u.type='Group',m.id,mr.id
    """, (source,))
    for uid, mail, role in rows:
        grants.add(pid, uid, role)
        if mail:
            db.execute("UPDATE members SET mail_notification=TRUE WHERE project_id=? AND user_id=?", (pid, uid))


def _wiki(db, source, project, stamp, events, hooks, attach):
    wikis = bounded_rows(db, "SELECT * FROM wikis WHERE project_id=?", (source,), 1)
    if not wikis:
        return
    wiki, pid = wikis[0], project["id"]
    existing = db.execute("SELECT id FROM wikis WHERE project_id=?", (pid,)).fetchone()
    if existing:
        wid = existing[0]
        db.execute("UPDATE wikis SET start_page=?,status=? WHERE id=?", (wiki["start_page"], wiki["status"], wid))
    else:
        db.execute("INSERT INTO wikis(project_id,start_page,status) VALUES(?,?,?)",
                   (pid, wiki["start_page"], wiki["status"]))
        wid = db.execute("SELECT id FROM wikis WHERE project_id=?", (pid,)).fetchone()[0]
    pages = bounded_rows(db, """
        SELECT p.id,p.title,p.protected,p.parent_id,c.text,c.comments,c.author_id
        FROM wiki_pages p JOIN wiki_contents c ON c.page_id=p.id WHERE p.wiki_id=? ORDER BY p.id
    """, (wiki["id"],))
    ids = {}
    for page in pages:
        new = db.execute("INSERT INTO wiki_pages(wiki_id,title,protected,created_on) VALUES(?,?,?,?)",
                         (wid, page["title"], bool(page["protected"]), stamp)).lastrowid
        ids[page["id"]] = new
        _revision(db, new, page["author_id"], None, page["text"], page["comments"], 1, stamp)
        attach("WikiPage", page["id"], new)
    for page in pages:
        new = ids[page["id"]]
        parent = ids.get(page["parent_id"])
        if parent:
            db.execute("UPDATE wiki_pages SET parent_id=? WHERE id=?", (parent, new))
        entry = {"id": new, "title": page["title"]}
        if hooks:
            enqueue_wiki(db, project, _snapshot(db, wid, entry), "wiki_page.created")
        if "wiki_content_added" in events:
            author = db.execute("SELECT id,admin FROM users WHERE id=?", (page["author_id"],)).fetchone()
            if not author:
                raise ProjectUnavailable
            wiki_mail(db, project, Caller(author, None), wid, entry, "wiki_content_added", "")


def _queries(db, source, pid):
    default = db.execute("SELECT default_issue_query_id FROM projects WHERE id=?", (source,)).fetchone()[0]
    for row in bounded_rows(db, "SELECT * FROM queries WHERE project_id=? ORDER BY id", (source,)):
        if row["type"] not in ("IssueQuery", "TimeEntryQuery"):
            raise ProjectUnavailable
        qid = db.execute("""
            INSERT INTO queries(project_id,name,filters,user_id,column_names,sort_criteria,group_by,type,
                                visibility,options,description)
            SELECT ?,name,filters,user_id,column_names,sort_criteria,group_by,type,visibility,options,description
            FROM queries WHERE id=?
        """, (pid, row["id"])).lastrowid
        if row["visibility"] == 1:
            db.execute("INSERT INTO queries_roles(query_id,role_id) SELECT ?,role_id FROM queries_roles WHERE query_id=?",
                       (qid, row["id"]))
        if default == row["id"]:
            db.execute("UPDATE projects SET default_issue_query_id=? WHERE id=?", (qid, pid))


def _boards(db, source, pid):
    rows = bounded_rows(db, "SELECT * FROM boards WHERE project_id=? ORDER BY position,id", (source,))
    ids = {}
    for position, row in enumerate(rows, 1):
        ids[row["id"]] = db.execute("INSERT INTO boards(project_id,name,description,position) VALUES(?,?,?,?)",
                                    (pid, row["name"], row["description"], position)).lastrowid
    for row in rows:
        if row["parent_id"]:
            if row["parent_id"] not in ids:
                raise ProjectUnavailable
            db.execute("UPDATE boards SET parent_id=? WHERE id=?", (ids[row["parent_id"]], ids[row["id"]]))


def _defaults(db, model, pid, rid, today):
    errors = []
    changes = prepare_fields(db, model, pid, None, {}, [], True, today, errors)
    if errors:
        raise ProjectUnavailable
    save_fields(db, model, rid, changes)


def copy_records(db, caller, source, project, selected, notify, now, settings, storage):
    old, pid = source["id"], project["id"]
    today = local_day(db, caller.uid, now)
    stamp = now.strftime("%Y-%m-%d %H:%M:%S.%f")
    events = _list_values(settings.get("notified_events")) if notify else []
    hooks = settings.get("webhooks_enabled") == "1"

    storage_verified = False

    def attach(kind, original, destination):
        nonlocal storage_verified
        rows = bounded_rows(db, "SELECT id,filename FROM attachments WHERE container_type=? AND container_id=? ORDER BY id",
                            (kind, original))
        if any(not extension_allowed(name, settings) for _, name in rows):
            raise ProjectUnavailable
        if rows and storage is not None and not storage_verified:
            if storage.root is None:
                raise ProjectUnavailable
            storage.check(db)
            storage_verified = True
        bind_attachments(db, destination, [aid for aid, _ in rows], kind=kind)

    attach("Project", old, pid)
    if "members" in selected:
        _members(db, old, pid)
    if "wiki" in selected:
        _wiki(db, old, project, stamp, events, hooks, attach)
    versions, categories = {}, {}
    if "versions" in selected:
        for row in bounded_rows(db, "SELECT * FROM versions WHERE project_id=? ORDER BY id", (old,)):
            vid = insert_version(db, pid, row, stamp)
            versions[row["id"]] = vid
            _defaults(db, "Version", pid, vid, today)
            attach("Version", row["id"], vid)
            if hooks:
                enqueue_version(db, project, vid, "version.created")
    if "issue_categories" in selected:
        for row in bounded_rows(db, "SELECT * FROM issue_categories WHERE project_id=? ORDER BY id", (old,)):
            categories[row["id"]] = db.execute(
                "INSERT INTO issue_categories(project_id,name,assigned_to_id) VALUES(?,?,?)",
                (pid, row["name"], row["assigned_to_id"])).lastrowid
    if "issues" in selected:
        copy_issues(db, caller, old, project, versions, categories, now, settings, attach, notify)
    if "queries" in selected:
        _queries(db, old, pid)
    if "boards" in selected:
        _boards(db, old, pid)
    if "documents" in selected:
        for row in bounded_rows(db, "SELECT * FROM documents WHERE project_id=? ORDER BY id", (old,)):
            did = db.execute("""
                INSERT INTO documents(project_id,category_id,title,description,created_on) VALUES(?,?,?,?,?)
            """, (pid, row["category_id"], row["title"], row["description"], row["created_on"])).lastrowid
            _defaults(db, "Document", pid, did, today)
            attach("Document", row["id"], did)
            if "document_added" in events:
                document_mail(db, project, caller.uid, "documents", did)
