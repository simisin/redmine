# SPDX-License-Identifier: GPL-2.0-or-later
"""Snapshot and deliver standalone webhooks on a plugin-free SQLite copy."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from python_catalog import ApiDisabled, MAX_ROWS, WriteOperation, account_snapshot, json_bytes
from python_core_attachments import author_resolver
from python_core_auth import Caller
from python_core_custom_fields import _list_values
from python_core_issue_includes import visible_journal
from python_core_issues import _marks, issue_item, project_access
from python_core_locale import language_settings
from python_core_time_entries import BASE, COLUMNS, time_items
from python_core_news import SELECT, news_item
from python_core_project_tree import permitted
from python_core_projects import ProjectNotFound, ProjectUnavailable, add_custom_fields, project_roles
from python_core_resources import resource_permissions
from python_core_versions import read_versions
from python_core_wiki import _page, wiki_item
from python_core_queue_schema import create_webhooks
from python_project_route import _sqlite_file


def initialize(path):
    _sqlite_file(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        create_webhooks(db)
        db.commit()


def _subscriptions(db, project, event, hook_id=None):
    hooks = db.execute("""
        SELECT u.id,u.admin,w.id AS hook_id,w.events,w.url FROM webhooks w
        JOIN users u ON u.id=w.user_id AND u.type='User' AND u.status=1
        WHERE w.active=TRUE AND (:hook IS NULL OR w.id=:hook)
            AND EXISTS (SELECT 1 FROM projects_webhooks x WHERE x.project_id=:pid AND x.webhook_id=w.id)
        ORDER BY w.id LIMIT :limit
    """, dict(pid=project["id"], hook=hook_id, limit=MAX_ROWS + 1)).fetchall()
    if len(hooks) > MAX_ROWS:
        raise ValueError("Too many project webhooks")
    for hook in hooks:
        caller = Caller(hook, None)
        if event not in _list_values(hook["events"]) or not permitted(db, caller, project["id"], "use_webhooks"):
            continue
        module = {"news": "news", "version": "issue_tracking", "wiki_page": "wiki"}.get(event.partition(".")[0])
        if module:
            try:
                resource_permissions(db, project, module, caller)
            except ProjectUnavailable:
                continue
        yield hook, hashlib.sha256(hook["url"].encode()).digest()


def enqueue_news(db, project, rid, action, now):
    """Render before commit so updates and deletions cannot change an earlier event."""
    event = "news." + action
    row = db.execute(SELECT + " WHERE n.id=? AND n.project_id=?", (rid, project["id"])).fetchone()
    if not row:
        raise ValueError("Missing news record")

    def render(hook):
        resolve = author_resolver(db, b"", Caller(hook, None))
        authors = resolve({row["author_id"]}) if row["author_id"] is not None else {}
        data = news_item(row, authors, True)
        stamp = data["created_on"] if action == "created" else now.astimezone().isoformat(timespec="seconds")
        return json_bytes({"type": event, "timestamp": stamp, "data": {"news": data}})

    _enqueue(db, project, event, render)


def _issue_payload(db, project, iid, hook, event, journal, created_row=None):
    access = project_access(db, caller=Caller(hook, None), project_id=project["id"])
    visible, args = access.visible()
    if not db.execute(f"SELECT 1 FROM issues i WHERE i.id=? AND i.project_id=? AND {visible}",
                      (iid, project["id"], *args)).fetchone():
        return None
    # The Rails webhook renderer has no controller @project for the hours check.
    access.show_hours.clear()
    data = issue_item(db, iid, access, created_row=created_row)
    stamp = data["created_on"] if event == "issue.created" else data["updated_on"]
    payload = {"issue": data}
    if journal:
        entry = visible_journal(db, access, {"id": iid, "project_id": project["id"]}, journal)
        if entry:
            stamp = entry["created_on"]
            payload["journal"] = entry
    return json_bytes({"type": event, "timestamp": stamp, "data": payload})


def _issue_snapshot(payload, final):
    # JSON escapes embedded NULs. Bind the exact callback to the final subscriber view.
    return hashlib.sha256(payload + b"\0" + final).digest()


def _removal_payload(final, remaining):
    body = json.loads(final)
    journal = body["data"].get("journal")
    if not journal:
        return final
    details = journal["details"]
    if len(details) < remaining or any(d["property"] != "attachment" or d["value"] is not None
                                       for d in details[-remaining:]):
        raise ValueError("Missing attachment removal details")
    del details[-remaining:]
    return json_bytes(body)


def enqueue_issue(db, project, iid, *, event="issue.created", journal=None, created_row=None, removal_callbacks=0):
    final = _deliveries(db, project, event, lambda hook: _issue_payload(db, project, iid, hook, event, journal, created_row))
    if removal_callbacks and final:
        # Without a row update Rails triggers once per removal, then once again on commit.
        limit = DeliveryLimit()
        limit.account(final)
        for remaining in range(removal_callbacks - 1, 0, -1):
            batch = [(*row[:-1], _removal_payload(row[-1], remaining)) for row in final]
            limit.account(batch)
            db.executemany("""
                INSERT INTO python_webhook_deliveries(project_id,webhook_id,user_id,endpoint_hash,event,payload,
                                                      issue_snapshot)
                VALUES(?,?,?,?,?,?,?)
            """, [(*row, _issue_snapshot(row[-1], full[-1])) for row, full in zip(batch, final)])
        limit.account(final)
        save_deliveries(db, final)
    save_deliveries(db, final)


def _issue_current(db, project, hook, row, iid, jid):
    current = _issue_payload(db, project, iid, hook, row["event"], jid)
    snapshot = row["issue_snapshot"] if "issue_snapshot" in row.keys() else None
    if snapshot is None:
        return current == row["payload"]
    return (row["event"] == "issue.updated" and current is not None
            and snapshot == _issue_snapshot(row["payload"], current))


def _wiki_payload(db, project, page, hook, event, deleted=None, submitted=None):
    resolve = author_resolver(db, b"", Caller(hook, None))
    item = wiki_item(db, project, page, resolve)
    if submitted:
        # Rails renders the unsaved content object after a page-only update.
        uid, comments, version = submitted
        item.update(author=resolve({uid})[uid], comments=comments, version=version)
    stamp = deleted or item["created_on" if event == "wiki_page.created" else "updated_on"]
    return json_bytes({"type": event, "timestamp": stamp, "data": {"wiki_page": item}})


def enqueue_wiki(db, project, page, event, now=None, *, submitted=None, limit=None):
    deleted = now.astimezone().isoformat(timespec="seconds") if now else None
    snapshots = {}

    def render(hook):
        stored = _wiki_payload(db, project, page, hook, event, deleted)
        snapshots[hook["hook_id"]] = hashlib.sha256(stored).digest()
        if submitted:
            return _wiki_payload(db, project, page, hook, event, submitted=submitted)
        return stored

    rows = _deliveries(db, project, event, render)
    if limit:
        limit.account(rows)
    if rows:
        db.executemany("""
            INSERT INTO python_webhook_deliveries(project_id,webhook_id,user_id,endpoint_hash,event,payload,
                                                  wiki_page_id,wiki_snapshot)
            VALUES(?,?,?,?,?,?,?,?)
        """, [(*row, page["id"], snapshots[row[1]]) for row in rows])


def _wiki_current(db, project, hook, row):
    item = json.loads(row["payload"])["data"]["wiki_page"]
    wiki = db.execute("SELECT id FROM wikis WHERE project_id=? LIMIT 2", (project["id"],)).fetchall()
    if len(wiki) != 1 or not row["wiki_page_id"] or item["project"]["id"] != project["id"]:
        return False
    page = _page(db, wiki[0][0], item["title"])
    if row["event"] == "wiki_page.deleted":
        return not page and not db.execute("SELECT 1 FROM wiki_pages WHERE id=?", (row["wiki_page_id"],)).fetchone()
    if not page or page["id"] != row["wiki_page_id"]:
        return False
    stored = _wiki_payload(db, project, page, hook, row["event"])
    return hashlib.sha256(stored).digest() == row["wiki_snapshot"]


def _version_payload(db, project, vid, hook, event, deleted_at=None):
    pid = project["id"]
    caller = Caller(hook, None)
    roles = project_roles(db, [pid], caller)[pid]
    # The webhook renderer has no controller project for the hours check.
    try:
        item = read_versions(db, pid, str(vid), caller, roles, hours=False)[0]
    except ProjectNotFound:
        return None
    stamp = deleted_at or item["created_on" if event == "version.created" else "updated_on"]
    return json_bytes({"type": event, "timestamp": stamp, "data": {"version": item}})


def enqueue_version(db, project, vid, event, now=None):
    stamp = now.astimezone().isoformat(timespec="seconds") if now else None
    _enqueue(db, project, event, lambda hook: _version_payload(db, project, vid, hook, event, stamp))


def _deleted_fields_visible(db, model, item, roles, admin):
    # The deleted values no longer exist. Rebuild only the subscriber's visible field list.
    current = {}
    add_custom_fields(db, model, {item["id"]: current}, {item["id"]: roles}, admin=admin)
    visible = {field["id"] for field in current.get("custom_fields", [])}
    return all(field["id"] in visible for field in item.get("custom_fields", []))


def _deleted_version_visible(db, project, hook, item):
    pid, vid = project["id"], item["id"]
    if item["project"]["id"] != pid or db.execute("SELECT 1 FROM versions WHERE id=?", (vid,)).fetchone():
        return False
    caller = Caller(hook, None)
    return _deleted_fields_visible(db, "Version", item, project_roles(db, [pid], caller)[pid], caller.admin)


def _time_payload(db, project, tid, hook, event, deleted_at=None):
    access = project_access(db, caller=Caller(hook, None), project_id=project["id"], time_only=True)
    scope, args = access.time_scope()
    rows = db.execute(COLUMNS + BASE + f" WHERE t.id=? AND t.project_id=? AND {scope}",
                      (tid, project["id"], *args)).fetchall()
    if not rows:
        return None
    data = time_items(db, rows, access, language_settings(db), b"")[tid]
    if deleted_at:
        # Rails renders the destroyed model after dependent custom values are gone.
        for field in data.get("custom_fields", []):
            field["value"] = [] if field.get("multiple") else None
    stamp = deleted_at or data["created_on" if event == "time_entry.created" else "updated_on"]
    return json_bytes({"type": event, "timestamp": stamp, "data": {"time_entry": data}})


def enqueue_time_entry(db, project, tid, event="time_entry.created", now=None, *, limit=None):
    stamp = now.astimezone().isoformat(timespec="seconds") if now else None
    batch = _deliveries(db, project, event, lambda hook: _time_payload(db, project, tid, hook, event, stamp))
    if limit is not None:
        limit.account(batch)
    save_deliveries(db, batch)


def _deleted_time_visible(db, project, hook, item):
    pid, tid = project["id"], item["id"]
    if item["project"]["id"] != pid or db.execute("SELECT 1 FROM time_entries WHERE id=?", (tid,)).fetchone():
        return False
    access = project_access(db, caller=Caller(hook, None), project_id=pid, time_only=True)
    if pid not in access.show_hours or pid not in access.time_projects and item["user"]["id"] != access.uid:
        return False
    return _deleted_fields_visible(db, "TimeEntry", item, access.roles[pid], access.admin)


class DeliveryLimit:
    def __init__(self):
        self.size = self.count = 0

    def account(self, batch):
        self.size += sum(len(entry[-1]) for entry in batch)
        self.count += len(batch)
        if self.size > 8 * 1024 * 1024 or self.count > MAX_ROWS:
            raise ValueError("Too many deletion events")


class DeletionEvents:
    """Capture per-subscriber snapshots before deletion and bound the entire batch."""

    def __init__(self, db, ids, now):
        self.db = db
        self.removed = set(ids)
        self.stamp = now.astimezone().isoformat(timespec="seconds")
        self.deliveries = {}
        self.limit = DeliveryLimit()

    def capture_time(self):
        """Collect only visible time deletions, in entry and subscription order."""
        event = "time_entry.deleted"
        ids = sorted(self.removed)
        linked = f"t.issue_id IN ({_marks(ids)})"
        projects = self.db.execute(f"""
            SELECT DISTINCT t.project_id FROM time_entries t WHERE {linked} LIMIT ?
        """, (*ids, MAX_ROWS + 1)).fetchall()
        if len(projects) > MAX_ROWS:
            raise ValueError("Too many time projects")
        targets = {}
        remaining = MAX_ROWS
        for pid, in projects:
            project = {"id": pid}
            for hook, endpoint in _subscriptions(self.db, project, event):
                access = project_access(self.db, caller=Caller(hook, None), project_id=pid, time_only=True)
                scope, args = access.time_scope()
                entries = self.db.execute(f"""
                    SELECT t.id,t.issue_id FROM time_entries t
                    WHERE {linked} AND t.project_id=? AND {scope} LIMIT ?
                """, (*ids, pid, *args, remaining + 1)).fetchall()
                remaining -= len(entries)
                if remaining < 0:
                    raise ValueError("Too many time deletion callbacks")
                for tid, iid in entries:
                    targets.setdefault((tid, iid, pid), []).append((hook, endpoint))
        for (tid, iid, pid), subscriptions in sorted(targets.items()):
            project = {"id": pid}
            batch = _deliveries(self.db, project, event, lambda hook: _time_payload(
                self.db, project, tid, hook, event, self.stamp), subscriptions)
            self.limit.account(batch)
            self.deliveries.setdefault(("time", iid), []).extend(batch)

    def capture(self, row):
        event = "issue.deleted"
        iid, pid = row["id"], row["project_id"]

        def render(hook):
            access = project_access(self.db, caller=Caller(hook, None), project_id=pid)
            visible, args = access.visible()
            if not self.db.execute(f"SELECT 1 FROM issues i WHERE i.id=? AND {visible}", (iid, *args)).fetchone():
                return None
            access.show_hours.clear()
            data = issue_item(self.db, iid, access)
            if row["parent_id"] in self.removed:
                data.pop("parent", None)
            if row["rgt"] > row["lft"] + 1:
                data["total_estimated_hours"] = 0.0
            return json_bytes({"type": event, "timestamp": self.stamp, "data": {"issue": data}})

        batch = _deliveries(self.db, {"id": pid}, event, render)
        self.limit.account(batch)
        self.deliveries[iid] = batch


def _deliveries(db, project, event, render, subscriptions=None):
    deliveries = []
    total = 0
    if subscriptions is None:
        subscriptions = _subscriptions(db, project, event)
    for hook, endpoint in subscriptions:
        payload = render(hook)
        if payload is None:
            continue
        total += len(payload)
        if len(payload) > 60 * 1024 or total > 8 * 1024 * 1024:
            raise ValueError("Webhook payload limit exceeded")
        deliveries.append((project["id"], hook["hook_id"], hook["id"], endpoint, event, payload))
    return deliveries


def _enqueue(db, project, event, render):
    save_deliveries(db, _deliveries(db, project, event, render))


def save_deliveries(db, deliveries):
    db.executemany("""
        INSERT INTO python_webhook_deliveries(project_id,webhook_id,user_id,endpoint_hash,event,payload)
        VALUES(?,?,?,?,?,?)
    """, deliveries)


def _deleted_visible(db, project, hook, item):
    # The live row is gone. Apply the current tracker, membership and privacy rules
    # to the original issue attributes before releasing its deletion snapshot.
    pid = project["id"]
    if item["project"]["id"] != pid or db.execute("SELECT 1 FROM issues WHERE id=?", (item["id"],)).fetchone():
        return False
    access = project_access(db, caller=Caller(hook, None), project_id=pid)
    visible, args = access.visible()
    original = (pid, item["tracker"]["id"], bool(item["is_private"]),
                item.get("author", {}).get("id"), item.get("assigned_to", {}).get("id"))
    if not db.execute(f"""
        SELECT 1 FROM (SELECT ? AS project_id,? AS tracker_id,? AS is_private,? + 0 AS author_id,? + 0 AS assigned_to_id) i
        WHERE {visible}
    """, (*original, *args)).fetchone():
        return False
    if "spent_hours" in item and pid not in access.show_hours:
        return False
    roles = [role["id"] for role in access.roles[pid]]
    fields = [field["id"] for field in item.get("custom_fields", [])]
    if fields:
        count = db.execute(f"""
            SELECT count(*) FROM custom_fields f WHERE f.type='IssueCustomField' AND f.id IN ({_marks(fields)})
            AND (f.is_for_all=TRUE OR f.id IN (SELECT custom_field_id FROM custom_fields_projects WHERE project_id=?))
            AND f.id IN (SELECT custom_field_id FROM custom_fields_trackers WHERE tracker_id=?)
            AND (? OR f.visible=TRUE OR f.id IN (SELECT custom_field_id FROM custom_fields_roles
                                             WHERE role_id IN ({_marks(roles)})))
        """, (*fields, pid, original[1], bool(access.admin), *roles)).fetchone()[0]
        if count != len(fields):
            return False
    return True


def _target(db, row):
    if not db.execute("SELECT 1 FROM settings WHERE name='webhooks_enabled' AND value='1'").fetchone():
        return None
    project = db.execute("SELECT id,name,status,is_public FROM projects WHERE id=? AND status=1",
                         (row["project_id"],)).fetchone()
    if not project or row["event"] not in (
        "issue.created", "issue.updated", "issue.deleted", "news.created", "news.updated", "news.deleted",
        "time_entry.created", "time_entry.updated", "time_entry.deleted",
        "version.created", "version.updated", "version.deleted",
        "wiki_page.created", "wiki_page.updated", "wiki_page.deleted",
    ):
        return None
    for hook, endpoint in _subscriptions(db, project, row["event"], row["webhook_id"]):
        if hook["id"] == row["user_id"] and endpoint == row["endpoint_hash"]:
            if row["event"].startswith("wiki_page.") and not _wiki_current(db, project, hook, row):
                return None
            if row["event"].startswith("version."):
                item = json.loads(row["payload"])["data"]["version"]
                if row["event"] == "version.deleted":
                    if not _deleted_version_visible(db, project, hook, item):
                        return None
                elif _version_payload(db, project, item["id"], hook, row["event"]) != row["payload"]:
                    return None
            if row["event"].startswith("time_entry."):
                item = json.loads(row["payload"])["data"]["time_entry"]
                if row["event"] == "time_entry.deleted":
                    if not _deleted_time_visible(db, project, hook, item):
                        return None
                elif _time_payload(db, project, item["id"], hook, row["event"]) != row["payload"]:
                    return None
            if row["event"].startswith("issue."):
                data = json.loads(row["payload"])["data"]
                jid = data.get("journal", {}).get("id")
                if row["event"] == "issue.deleted":
                    if not _deleted_visible(db, project, hook, data["issue"]):
                        return None
                elif not _issue_current(db, project, hook, row, data["issue"]["id"], jid):
                    return None
            secret = db.execute("SELECT secret FROM webhooks WHERE id=?", (hook["hook_id"],)).fetchone()[0]
            return hook["url"], secret, row["payload"]
    return None


def _transaction(path):
    return account_snapshot(path, record_token_use=False, operation=WriteOperation.DELIVER_WEBHOOK)


def deliver_next(path, policy):
    from python_core_webhook_http import post

    with _transaction(path) as db:
        row = db.execute("SELECT * FROM python_webhook_deliveries WHERE state='pending' ORDER BY id LIMIT 1").fetchone()
        if not row:
            return "empty"
        target = _target(db, row)
        if not target:
            db.execute("""
                UPDATE python_webhook_deliveries SET state='skipped',finished_at=CURRENT_TIMESTAMP WHERE id=?
            """, (row["id"],))
            return "skipped"
        db.execute("UPDATE python_webhook_deliveries SET state='sending' WHERE id=?", (row["id"],))

    # A crash after the claim leaves the result uncertain. Never replay it automatically.
    state = post(*target, policy)
    with _transaction(path) as db:
        changed = db.execute("""
            UPDATE python_webhook_deliveries SET state=?,finished_at=CURRENT_TIMESTAMP
            WHERE id=? AND state='sending'
        """, (state, row["id"]))
        if changed.rowcount != 1:
            raise ValueError("Webhook claim changed")
    return state


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "deliver-next"))
    parser.add_argument("database", type=Path)
    parser.add_argument("--policy", type=Path)
    args = parser.parse_args()
    if args.command == "init":
        initialize(args.database)
    else:
        if os.name != "posix":
            parser.error("deliver-next requires a POSIX worker")
        if not args.policy:
            parser.error("deliver-next requires --policy")
        from python_core_webhook_http import Policy

        try:
            result = deliver_next(args.database, Policy.load(args.policy))
        except (OSError, ValueError, sqlite3.Error, ApiDisabled):
            parser.exit(1, "Check the policy, database and delivery state before retrying.\n")
        print(result)
        if result not in ("empty", "sent", "skipped"):
            raise SystemExit(1)
