# SPDX-License-Identifier: GPL-2.0-or-later
"""Administrator user removal and lock-only requests on standalone Redmine snapshots."""

from datetime import UTC, datetime

from python_catalog import USER_DEPENDENTS, USER_HISTORY, WriteOperation, anonymous_id
from python_core_auth import authenticated_snapshot, revoke_login_tokens
from python_core_group_writes import _required
from python_core_imports import cancel_staged
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, query_parameters
from python_core_storage import FileChanges
from python_core_user_mail import enqueue
from python_core_write_fields import prepare_fields, save_fields
from python_core_writes import WriteResponse, decode_body, identifier, unique_fields


def _lock_request(query, headers, body):
    # Only an empty request may destroy a user. Never treat an invalid lock as a deletion.
    if not query and not body:
        return False
    if query and body:
        raise InvalidProjectQuery

    def xml(root):
        if root.tag != "lock" or len(root) or root.attrib not in ({}, {"type": "boolean"}):
            raise InvalidProjectQuery
        return {"lock": root.text}

    params = (query_parameters(query, {"lock"}) if query else
              decode_body(headers, body, json_fields=lambda data: data, xml_fields=xml, form_fields=unique_fields))
    if not isinstance(params, dict) or set(params) != {"lock"}:
        raise InvalidProjectQuery
    if _required(params["lock"]) != 1:
        raise InvalidProjectQuery
    return True


def _can_remove_self(db, uid):
    settings = db.execute("SELECT value FROM settings WHERE name='unsubscribe' LIMIT 2").fetchall()
    if settings and (len(settings) != 1 or settings[0][0] != "1"):
        return False
    return db.execute("""
        SELECT 1 FROM users WHERE type='User' AND admin=1 AND status=1 AND id<>? LIMIT 1
    """, (uid,)).fetchone() is not None


def _memberships(db, uid):
    # Every descendant of a user's role must belong to that same principal.
    if db.execute("""
        SELECT 1 FROM members m JOIN member_roles r ON r.member_id=m.id
        JOIN member_roles child ON child.inherited_from=r.id
        LEFT JOIN members target ON target.id=child.member_id
        WHERE m.user_id=? AND target.user_id IS NOT ? LIMIT 1
    """, (uid, uid)).fetchone():
        raise ValueError("Inconsistent user role inheritance")
    db.execute("DELETE FROM member_roles WHERE member_id IN (SELECT id FROM members WHERE user_id=?)", (uid,))
    db.execute("DELETE FROM members WHERE user_id=?", (uid,))
    db.execute("DELETE FROM groups_users WHERE user_id=?", (uid,))
    db.execute("UPDATE projects SET default_assigned_to_id=NULL WHERE default_assigned_to_id=?", (uid,))
    db.execute("UPDATE issue_categories SET assigned_to_id=NULL WHERE assigned_to_id=?", (uid,))


def _custom_values(db, uid, storage):
    if db.execute("""
        SELECT 1 FROM active_storage_attachments WHERE
            (record_type IN ('User','Principal') AND record_id=?) OR
            (record_type='CustomValue' AND record_id IN (
                SELECT id FROM custom_values WHERE customized_type='Principal' AND customized_id=?))
        LIMIT 1
    """, (uid, uid)).fetchone():
        raise ValueError("User has unsupported Active Storage attachments")
    attachments = bounded_rows(db, """
        SELECT a.id,cf.type,cf.field_format FROM attachments a JOIN custom_values cv ON cv.id=a.container_id
        LEFT JOIN custom_fields cf ON cf.id=cv.custom_field_id
        WHERE a.container_type='CustomValue' AND cv.customized_type='Principal' AND cv.customized_id=?
        ORDER BY a.id
    """, (uid,))
    if any(row["type"] != "UserCustomField" or row["field_format"] != "attachment" for row in attachments):
        raise ValueError("Ambiguous user custom field attachment")
    storage.remove(db, [r["id"] for r in attachments])
    db.execute("DELETE FROM custom_values WHERE customized_type='Principal' AND customized_id=?", (uid,))
    db.execute("""
        DELETE FROM custom_values WHERE value=? AND custom_field_id IN (
            SELECT id FROM custom_fields WHERE field_format='user')
    """, (str(uid),))


def _history(db, uid, substitute):
    db.execute("DELETE FROM queries WHERE user_id=? AND visibility=0", (uid,))
    # User#remove_references_before_destroy preserves time_entries.author_id.
    for table, column in USER_HISTORY:
        db.execute(f"UPDATE {table} SET {column}=? WHERE {column}=?", (substitute, uid))
    db.execute("UPDATE issues SET assigned_to_id=NULL WHERE assigned_to_id=?", (uid,))
    db.execute("UPDATE changesets SET user_id=NULL WHERE user_id=?", (uid,))
    db.execute("UPDATE project_sprint_events SET actor_id=NULL WHERE actor_id=?", (uid,))
    for column in ("old_value", "value"):
        db.execute(f"""
            UPDATE journal_details SET {column}=?
            WHERE property='attr' AND prop_key='assigned_to_id' AND {column}=?
        """, (str(substitute), str(uid)))


def _remove(db, uid, storage, stamp):
    substitute = anonymous_id(db)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='python_project_deletions'").fetchone():
        if db.execute("""
            SELECT 1 FROM python_project_deletions WHERE user_id=? AND completed_on IS NULL LIMIT 1
        """, (uid,)).fetchone():
            raise ValueError("Finish pending project deletions before removing their owner")
    _memberships(db, uid)
    _custom_values(db, uid, storage)
    _history(db, uid, substitute)
    cancel_staged(db, uid, stamp)
    db.execute("DELETE FROM projects_webhooks WHERE webhook_id IN (SELECT id FROM webhooks WHERE user_id=?)", (uid,))
    db.execute("DELETE FROM oauth_access_grants WHERE resource_owner_id=?", (uid,))
    db.execute("DELETE FROM oauth_access_tokens WHERE resource_owner_id=?", (uid,))
    for table in USER_DEPENDENTS:
        db.execute(f"DELETE FROM {table} WHERE user_id=?", (uid,))
    if db.execute("DELETE FROM users WHERE id=? AND type='User'", (uid,)).rowcount != 1:
        raise ValueError("Account changed during deletion")


def change_status(db, actor, user, status, now):
    """Run User#update_attribute callbacks without changing unrelated preferences."""
    uid = user["id"]
    fields = prepare_fields(db, "User", None, uid, {}, [], True, now.date(), [])
    save_fields(db, "User", uid, fields)
    stamp = now.replace(tzinfo=None).isoformat(" ")
    if user["status"] == status:
        if fields:
            db.execute("UPDATE users SET updated_on=? WHERE id=?", (stamp, uid))
        return
    db.execute("UPDATE users SET status=?,updated_on=? WHERE id=?", (status, stamp, uid))
    if status == 3:
        revoke_login_tokens(db, uid)
    if user["admin"]:
        enqueue(db, actor, uid, user["login"], False, True, removed=status == 3)


def remove_account(db, actor, user, storage, now):
    uid = user["id"]
    _remove(db, uid, storage, now.replace(tzinfo=None).isoformat(" "))
    if user["admin"] and user["status"] == 1:
        enqueue(db, actor, uid, user["login"], False, True, removed=True)


def delete_user(path, route, method, credential, query, headers, body, language, *, files):
    if method != "DELETE" or not route["id"]:
        raise InvalidProjectQuery
    lock = _lock_request(query, headers, body)
    operation = WriteOperation.LOCK_USER if lock else WriteOperation.DELETE_USER
    with (FileChanges(path, files) as storage,
          authenticated_snapshot(path, credential, operation=operation) as (db, caller)):
        if not caller.admin:
            raise ProjectUnavailable
        uid = caller.uid if route["id"] == "current" else identifier(route["id"])
        user = db.execute("SELECT id,login,status,admin FROM users WHERE id=? AND type='User'", (uid,)).fetchone()
        if not user:
            raise ProjectNotFound
        if uid == caller.uid and not _can_remove_self(db, uid):
            return WriteResponse(422)
        now = datetime.now(UTC)
        if lock:
            change_status(db, caller.user["login"], user, 3, now)
        else:
            remove_account(db, caller.user["login"], user, storage, now)
        return WriteResponse(204)
