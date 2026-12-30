# SPDX-License-Identifier: GPL-2.0-or-later
"""Inventory dependent rows before removing a project tree in a single transaction."""

import hashlib
import re
from collections import Counter

from python_core_custom_attachments import custom_file_filter
from python_core_server import Reader

DIRECT = (
    "issues", "versions", "time_entries", "enumerations", "queries", "documents", "news", "issue_categories",
    "boards", "repositories", "projects_webhooks", "issue_board_limits", "project_sprints",
    "custom_fields_projects", "projects_trackers", "enabled_modules", "members", "wikis",
)
INDIRECT = (
    "journal_details", "reactions", "comments", "watchers", "custom_values", "wiki_content_versions",
    "wiki_contents", "wiki_pages", "wiki_redirects", "changes", "changeset_parents", "changesets_issues",
    "changesets", "issue_relations", "issue_sprint_assignments", "queries_roles", "messages", "journals",
    "member_roles",
)
LEGACY = {"custom_fields_projects", "projects_trackers", "enabled_modules", "members", "member_roles", "wikis"}
PROTECTED = {"git_host_change_request_issue_link_commands", "git_host_change_request_issue_links", "git_host_connections"}
MAX_RECORDS = 32768
# These Rails join tables have no synthetic primary key on either server.
JOIN_KEYS = {
    "changeset_parents": ("changeset_id", "parent_id"),
    "changesets_issues": ("changeset_id", "issue_id"),
    "custom_fields_projects": ("custom_field_id", "project_id"),
    "projects_trackers": ("project_id", "tracker_id"),
    "queries_roles": ("query_id", "role_id"),
}


class RemovalRejected(ValueError):
    """A checked mutation did not affect all planned rows."""


def _typed(prefix, owners):
    return " OR ".join(f"({prefix}_type='{name}' AND {prefix}_id IN ({ids}))" for name, ids in owners.items())


def _inventory(ids):
    # Numbered parameters let nested selectors reuse exactly the same subtree.
    projects = ",".join(f"?{n}" for n in range(1, len(ids) + 1))
    owned = f"project_id IN ({projects})"
    issues = f"SELECT id FROM issues WHERE {owned}"
    versions = f"SELECT id FROM versions WHERE {owned}"
    wikis = f"SELECT id FROM wikis WHERE {owned}"
    pages = f"SELECT id FROM wiki_pages WHERE wiki_id IN ({wikis})"
    messages = f"SELECT id FROM messages WHERE board_id IN (SELECT id FROM boards WHERE {owned})"
    news = f"SELECT id FROM news WHERE {owned}"
    journals = f"journalized_type='Issue' AND journalized_id IN ({issues})"
    comments = f"commented_type='News' AND commented_id IN ({news})"
    repos = f"SELECT id FROM repositories WHERE {owned}"
    changesets = f"SELECT id FROM changesets WHERE repository_id IN ({repos})"
    sprints = f"SELECT id FROM project_sprints WHERE {owned}"
    members = f"SELECT id FROM members WHERE {owned}"
    activities = f"SELECT id FROM enumerations WHERE {owned}"
    files = dict(Project=projects, Issue=issues, Document=f"SELECT id FROM documents WHERE {owned}",
                 Message=messages, Version=versions, News=news, WikiPage=pages)
    values = dict(Project=projects, Issue=issues, Document=files["Document"], Version=versions,
                  TimeEntry=f"SELECT id FROM time_entries WHERE {owned}", Enumeration=activities)
    reactions = dict(Journal=f"SELECT id FROM journals WHERE {journals}", Issue=issues, Message=messages,
                     News=news, Comment=f"SELECT id FROM comments WHERE {comments}")
    watched = dict(Issue=issues, Message=messages, News=news, Board=f"SELECT id FROM boards WHERE {owned}",
                   Wiki=wikis, WikiPage=pages)
    selectors = {
        "journal_details": f"journal_id IN ({reactions['Journal']})",
        "reactions": _typed("reactable", reactions),
        "comments": comments,
        "watchers": _typed("watchable", watched),
        "custom_values": _typed("customized", values),
        "wiki_content_versions": f"wiki_content_id IN (SELECT id FROM wiki_contents WHERE page_id IN ({pages}))",
        "wiki_contents": f"page_id IN ({pages})",
        "wiki_pages": f"wiki_id IN ({wikis})",
        "wiki_redirects": f"wiki_id IN ({wikis}) OR redirects_to_wiki_id IN ({wikis})",
        "changes": f"changeset_id IN ({changesets})",
        "changeset_parents": f"changeset_id IN ({changesets}) OR parent_id IN ({changesets})",
        "changesets_issues": f"changeset_id IN ({changesets}) OR issue_id IN ({issues})",
        "changesets": f"repository_id IN ({repos})",
        "issue_relations": f"issue_from_id IN ({issues}) OR issue_to_id IN ({issues})",
        "issue_sprint_assignments": f"issue_id IN ({issues}) OR project_sprint_id IN ({sprints})",
        "queries_roles": f"query_id IN (SELECT id FROM queries WHERE {owned})",
        "messages": f"board_id IN (SELECT id FROM boards WHERE {owned})",
        "journals": journals,
        "member_roles": f"member_id IN ({members})",
        **dict.fromkeys(DIRECT, owned),
    }
    blockers = {
        "attachments": _typed("container", files),
        "active_storage_attachments": _typed("record", files),
        "watchers": f"(watchable_type='Project' AND watchable_id IN ({projects})) OR "
                    f"(watchable_type='EnabledModule' AND watchable_id IN (SELECT id FROM enabled_modules WHERE {owned}))",
        "project_sprint_events": f"project_sprint_id IN ({sprints})",
        "issue_sprint_assignments": f"(issue_id IN ({issues})) <> (project_sprint_id IN ({sprints}))",
        "enumerations": f"({owned} AND type<>'TimeEntryActivity') OR "
                        f"((project_id IS NULL OR NOT ({owned})) AND parent_id IN ({activities}))",
        "time_entries": f"(issue_id IS NOT NULL AND ({owned})<>(issue_id IN ({issues}))) OR "
                        f"(NOT ({owned}) AND activity_id IN ({activities}))",
        "roles": f"default_time_entry_activity_id IN ({activities})",
        "issues": f"(parent_id IS NOT NULL AND ({owned})<>(parent_id IN ({issues}))) OR "
                  f"(NOT ({owned}) AND category_id IN (SELECT id FROM issue_categories WHERE {owned}))",
        "boards": f"parent_id IS NOT NULL AND ({owned})<>(parent_id IN (SELECT id FROM boards WHERE {owned}))",
        "messages": f"parent_id IS NOT NULL AND (id IN ({messages}))<>(parent_id IN ({messages}))",
        "wiki_pages": f"parent_id IS NOT NULL AND (id IN ({pages}))<>(parent_id IN ({pages}))",
        "member_roles": f"inherited_from IN (SELECT id FROM member_roles WHERE member_id IN ({members})) "
                        f"AND member_id NOT IN ({members})",
        "projects": f"id NOT IN ({projects}) AND default_issue_query_id IN (SELECT id FROM queries WHERE {owned})",
        "git_host_connections": f"{owned} OR repository_id IN ({repos})",
        "git_host_change_request_issue_links": f"{owned} OR issue_id IN ({issues})",
        "git_host_change_request_issue_link_commands": owned,
    }
    references = {
        "projects": f"id NOT IN ({projects}) AND default_version_id IN ({versions})",
        "issues": f"NOT ({owned}) AND fixed_version_id IN ({versions})",
    }
    return selectors, blockers, references, repos


def dependency_columns(db):
    if isinstance(db, Reader) and db.engine == "postgresql":
        # information_schema hides new tables that lack a grant to this role.
        tables = db.execute("""
            SELECT c.relname,a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
            WHERE c.relnamespace='public'::regnamespace AND c.relkind='r'
              AND NOT a.attisdropped AND lower(a.attname) IN ('project_id','repository_id','changeset_id') LIMIT 513
        """).fetchall()
    elif isinstance(db, Reader):
        tables = db.execute("""
            SELECT table_name,column_name FROM information_schema.columns
            WHERE table_schema=DATABASE() AND LOWER(column_name) IN ('project_id','repository_id','changeset_id') LIMIT 513
        """).fetchall()
    else:
        tables = db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' LIMIT 513").fetchall()
    if len(tables) > 512:
        raise ValueError("Too many tables")
    return tables


def _schema_guard(db, blockers, repos):
    known = set(DIRECT) | PROTECTED | {
        "python_project_deletions", "python_file_notifications", "python_content_notifications",
        "python_webhook_deliveries", "python_wiki_notifications", "python_forum_notifications",
    }
    for name, ddl in dependency_columns(db):
        if name not in known and re.search(r"\bproject_id\b", ddl or "", re.I):
            raise ValueError("Unsupported project table")
        if name.lower().startswith("git_host_") and re.search(r"\brepository_id\b", ddl or "", re.I):
            # Restrict dynamic table identifiers to the installed Git integration schema.
            if not re.fullmatch(r"git_host_[a-z_]+", name):
                raise ValueError("Unsupported repository table")
            blockers.setdefault(name, f"repository_id IN ({repos})")


def _batches(rows):
    for start in range(0, len(rows), 256):
        batch = rows[start:start + 256]
        yield ",".join("?" for _ in batch), batch


def _key_columns(db, table):
    if isinstance(db, Reader):
        return JOIN_KEYS.get(table, ("id",))
    return ("rowid",)


def _remove_rows(db, table, rows):
    columns = _key_columns(db, table)
    if len(columns) == 1:
        for marks, batch in _batches(rows):
            if db.execute(f"DELETE FROM {table} WHERE {columns[0]} IN ({marks})", batch).rowcount != len(batch):
                raise RemovalRejected("Incomplete project deletion")
        return
    # A changeset parent pair may occur more than once. Keep identical keys
    # in the same batch and check the number of rows, including duplicates.
    counts = Counter(rows)
    for _, batch in _batches(list(counts)):
        pairs = ",".join("(?,?)" for _ in batch)
        sql = f"DELETE FROM {table} WHERE ({','.join(columns)}) IN ({pairs})"
        if db.execute(sql, tuple(v for pair in batch for v in pair)).rowcount != sum(counts[p] for p in batch):
            raise RemovalRejected("Incomplete join deletion")


class ProjectContent:
    """Use the same row identities for drift detection and the final mutation."""

    def __init__(self, db, ids, *, legacy=False, storage=None):
        selectors, blockers, references, repos = _inventory(ids)
        _schema_guard(db, blockers, repos)
        self.storage = storage
        custom = custom_file_filter(db, selectors["custom_values"], ids)
        blockers["attachments"] += f" OR ({custom})"
        if storage and storage.root is not None and not legacy:
            selectors["attachments"] = blockers.pop("attachments")
        for table, where in blockers.items():
            if db.execute(f"SELECT 1 FROM {table} WHERE {where} LIMIT 1", ids).fetchone():
                raise ValueError(f"Project dependency requires Rails ({table})")
        remaining = MAX_RECORDS
        digest = hashlib.sha256()
        # Status changes at scheduling time. An unrelated subtree can shift
        # the numeric boundaries without changing this project's identity.
        marks = ",".join("?" for _ in ids)
        for row in db.execute(f"""
            SELECT id,description,homepage,is_public,updated_on,inherit_members,default_version_id,
                   default_assigned_to_id,default_issue_query_id FROM projects WHERE id IN ({marks}) ORDER BY id
        """, ids):
            digest.update(repr(tuple(row)).encode())
        self.removals = {}
        self.references = {}
        inventory = [(table, where, False) for table, where in selectors.items()]
        inventory.extend((table, where, True) for table, where in references.items())
        for table, where, external in inventory:
            columns = "id,default_version_id" if external and table == "projects" else "*"
            keys = _key_columns(db, table)
            if keys == ("rowid",):
                columns = "rowid," + columns
            query = f"SELECT {columns} FROM {table} WHERE {where} ORDER BY {','.join(keys)}"
            found = []
            for row in db.execute(query, ids):
                remaining -= 1
                if remaining < 0:
                    raise ValueError("Project deletion exceeds the row limit")
                if legacy and table not in LEGACY and not (
                    table == "custom_values" and row["customized_type"] == "Project"
                ):
                    raise ValueError("Legacy job cannot remove project content")
                digest.update(repr((table, external, tuple(row))).encode())
                if keys == ("rowid",):
                    found.append(row[0])
                elif len(keys) == 1:
                    found.append(row["id"])
                else:
                    found.append(tuple(row[k] for k in keys))
            (self.references if external else self.removals)[table] = found
        # Rails resolves subscriptions after commit, when projects_webhooks links
        # have gone. Retire outstanding standalone deliveries with the project.
        # Delivery state may advance independently of the approved content.
        self.pending_hooks = []
        if isinstance(db, Reader) or db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='python_webhook_deliveries'").fetchone():
            self.pending_hooks = [row[0] for row in db.execute(f"""
                SELECT id FROM python_webhook_deliveries
                WHERE state='pending' AND project_id IN ({marks}) ORDER BY id LIMIT ?
            """, (*ids, remaining + 1))]
            if len(self.pending_hooks) > remaining:
                raise ValueError("Project deletion exceeds the row limit")
        if self.removals.get("attachments"):
            disk = storage.inventory(db, self.removals["attachments"])
            digest.update(repr(disk).encode())
        self.digest = digest.hexdigest()

    def remove(self, db):
        for marks, batch in _batches(self.pending_hooks):
            changed = db.execute(f"""
                UPDATE python_webhook_deliveries SET state='skipped',finished_at=CURRENT_TIMESTAMP
                WHERE state='pending' AND id IN ({marks})
            """, batch)
            if changed.rowcount != len(batch):
                raise RemovalRejected("Incomplete webhook cancellation")
        if "attachments" in self.removals:
            self.storage.remove(db, self.removals.pop("attachments"))
        for table, rows in self.references.items():
            change = ("default_version_id=NULL" if table == "projects"
                      else "fixed_version_id=NULL,lock_version=lock_version+1")
            for marks, batch in _batches(rows):
                key, = _key_columns(db, table)
                changed = db.execute(f"UPDATE {table} SET {change} WHERE {key} IN ({marks})", batch)
                if changed.rowcount != len(batch):
                    raise RemovalRejected("Incomplete version detachment")
        for table, rows in self.removals.items():
            _remove_rows(db, table, rows)
