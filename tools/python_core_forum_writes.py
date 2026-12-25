# SPDX-License-Identifier: GPL-2.0-or-later
"""Board trees, thread ownership and transactional forum mutations."""

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import re
import sqlite3

from python_catalog import MAX_BODY, MAX_ROWS, MAX_VALUES, WriteOperation
from python_core_attachment_writes import _check_upload, stage_file
from python_core_attachments import attachment_type
from python_core_auth import Caller, authenticated_snapshot
from python_core_content_writes import _bind
from python_core_field_forms import InvalidField, checked_name, flag, ordered, related, revision
from python_core_forum_mail import enqueue
from python_core_issues import editor_snapshot
from python_core_membership_writes import bounded_rows
from python_core_project_tree import permitted
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_row
from python_core_resources import resource_permissions
from python_core_storage import FileChanges
from python_core_workflow_forms import project_action
from python_core_writes import WriteResponse, identifier


class ThreadLimit(InvalidField):
    """The complete scope of a mutation exceeds the revision budget."""


def _history(db, board, topic=None):
    # Include attachment changes in destructive revisions, without collecting every post in memory.
    def records(sql):
        size = 0
        for index, row in enumerate(db.execute(sql + " LIMIT ?", (board, topic, topic, topic, MAX_VALUES + 1))):
            size += sum(len(v.encode()) for v in row if isinstance(v, str))
            if index >= MAX_VALUES or size > 8 * MAX_BODY:
                raise ThreadLimit("This discussion exceeds the standalone editing limit. Use Rails to make changes.")
            yield row

    scope = " WHERE m.board_id=? AND (? IS NULL OR m.id=? OR m.parent_id=?)"
    messages = records("SELECT m.* FROM messages m" + scope + " ORDER BY m.id")
    files = records("""
        SELECT a.id,a.container_id,a.filename,a.digest,a.filesize,a.description FROM attachments a
        JOIN messages m ON m.id=a.container_id AND a.container_type='Message'
    """ + scope + " ORDER BY a.id")
    message_state, file_state = related(messages), related(files)
    return (message_state, file_state), bool(file_state[0])


@dataclass
class Forum:
    caller: Caller
    project: sqlite3.Row
    boards: dict[int, sqlite3.Row]
    board: sqlite3.Row | None
    message: sqlite3.Row | None
    topic: sqlite3.Row | None
    grants: set
    writable: bool

    def allows(self, grant):
        return self.writable and (self.caller.admin or grant in self.grants)

    def may_change(self, action, message):
        return self.allows(action + "_messages") or (
            message["author_id"] == self.caller.uid and self.allows(action + "_own_messages"))

    def base(self):
        key = self.project["identifier"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
            raise ProjectNotFound
        return f'/projects/{self.project["id"] if key.isdigit() else key}'

    def board_url(self):
        return f'{self.base()}/boards/{self.board["id"]}'

    def thread(self):
        return f'/boards/{self.board["id"]}/topics/{self.topic["id"]}'

    def tree(self, excluded=None):
        children = {}
        for board in self.boards.values():
            children.setdefault(board["parent_id"], []).append(board)
        pending = [(row, 0) for row in reversed(children.get(None, []))]
        seen = set()
        while pending:
            row, depth = pending.pop()
            bid = row["id"]
            if bid in seen:
                raise ValueError("Cyclic forum tree")
            seen.add(bid)
            if bid == excluded:
                continue
            yield row, depth
            pending.extend((item, depth + 1) for item in reversed(children.get(bid, [])))
        if excluded is None and len(seen) != len(self.boards):
            raise ValueError("Invalid forum parent")

    def board_revision(self, db, token=None):
        bid = self.board["id"] if self.board else None
        contents, attached = _history(db, bid) if bid else (None, False)
        return revision(token, self.caller.uid, self.project["id"], bid, related(self.boards.values()), contents), attached

    def revision(self, db, token=None):
        tid = self.topic["id"] if self.topic else None
        history, attached = _history(db, self.board["id"], tid) if tid else (None, False)
        current = revision(token, self.caller.uid, self.project["id"], self.board["id"], self.board["name"], tid, history)
        return current, attached


def access(db, caller, route, writable):
    bid = identifier(route["bid"]) if route["bid"] else None
    key = route["key"]
    if not key:
        owner = db.execute("SELECT project_id FROM boards WHERE id=?", (bid,)).fetchone()
        if not owner:
            raise ProjectNotFound
        key = str(owner[0])
    project = project_row(db, key, caller)
    pid = project["id"]
    grants = resource_permissions(db, project, "boards", caller)
    writable = writable and project["status"] == 1
    if writable and not caller.admin:
        for grant in ("edit_messages", "delete_messages", "manage_boards"):
            if grant in grants and not permitted(db, caller, pid, grant):
                grants.discard(grant)
    boards = {r["id"]: r for r in bounded_rows(db, """
        SELECT * FROM boards WHERE project_id=? ORDER BY position,id
    """, (pid,), MAX_ROWS)}
    board = boards.get(bid)
    if bid and not board:
        raise ProjectNotFound
    message = topic = None
    if route["mid"]:
        message = db.execute("SELECT * FROM messages WHERE board_id=? AND id=?",
                             (bid, identifier(route["mid"]))).fetchone()
        if not message:
            raise ProjectNotFound
        topic = message
        if message["parent_id"] is not None:
            topic = db.execute("SELECT * FROM messages WHERE board_id=? AND id=? AND parent_id IS NULL",
                               (bid, message["parent_id"])).fetchone()
            if not topic:
                raise ProjectNotFound
    return Forum(caller, project, boards, board, message, topic, grants, writable)


def require_post(forum, action):
    if action == "edit":
        allowed = forum.may_change("edit", forum.message)
    elif action == "destroy":
        allowed = forum.may_change("delete", forum.message)
    else:
        allowed = forum.allows("add_messages")
    if not allowed:
        raise ProjectUnavailable
    if action in ("replies", "quote") and forum.topic["locked"]:
        raise InvalidField("This topic is locked.")


def _check_children(db, board, topic=None):
    # Refuse inconsistent ownership before a bulk move or dependent deletion.
    if db.execute("""
        SELECT 1 FROM messages child LEFT JOIN messages parent ON parent.id=child.parent_id
        WHERE child.parent_id IS NOT NULL AND (parent.board_id=? OR child.board_id=?)
        AND (? IS NULL OR child.parent_id=? OR parent.parent_id=?)
        AND (parent.board_id IS NULL OR parent.board_id<>child.board_id OR parent.parent_id IS NOT NULL) LIMIT 1
    """, (board, board, topic, topic, topic)).fetchone():
        raise ValueError("Inconsistent forum membership")


def _remove(db, storage, ids):
    if not ids:
        return
    marks = ",".join("?" for _ in ids)
    files = bounded_rows(db, f"""
        SELECT id FROM attachments WHERE container_type='Message' AND container_id IN ({marks}) ORDER BY id
    """, ids)
    if files:
        if storage is None:
            raise ProjectUnavailable
        storage.remove(db, [row[0] for row in files])
    db.execute(f"DELETE FROM watchers WHERE watchable_type='Message' AND watchable_id IN ({marks})", ids)
    db.execute(f"DELETE FROM reactions WHERE reactable_type='Message' AND reactable_id IN ({marks})", ids)
    db.execute(f"DELETE FROM messages WHERE id IN ({marks})", ids)


def _confirm(fields):
    if fields != {"confirm": "1"}:
        raise InvalidField("Confirm deletion first.")


def _board(db, forum, action, fields, storage):
    if not forum.allows("manage_boards"):
        raise ProjectUnavailable
    forum.board_revision(db, fields.pop("revision", ""))
    board = forum.board
    bid = board["id"] if board else None
    parent = board["parent_id"] if board else None
    siblings = {i: b for i, b in forum.boards.items() if b["parent_id"] == parent}
    order = "UPDATE boards SET position=? WHERE id=?"
    if action == "delete":
        _confirm(fields)
        _check_children(db, bid)
        if db.execute("SELECT 1 FROM boards WHERE parent_id=? AND project_id<>?", (bid, forum.project["id"])).fetchone():
            raise ValueError("Inconsistent board ownership")
        ids = [r[0] for r in bounded_rows(db, "SELECT id FROM messages WHERE board_id=?", (bid,))]
        _remove(db, storage, ids)
        db.execute("DELETE FROM watchers WHERE watchable_type='Board' AND watchable_id=?", (bid,))
        db.execute("UPDATE boards SET parent_id=NULL WHERE parent_id=?", (bid,))
        db.execute("DELETE FROM boards WHERE id=?", (bid,))
        ordered(db, order, siblings, bid, deleting=True)
    else:
        if fields.keys() - {"board[name]", "board[description]", "board[parent_id]", "board[position]"}:
            raise InvalidProjectQuery
        name = checked_name(fields.get("board[name]"))
        description = fields.get("board[description]", "")
        if not description.strip() or len(description) > 255:
            raise InvalidField("Enter a description of up to 255 characters.")
        value = fields.get("board[parent_id]", str(parent or ""))
        target = identifier(value) if value else None
        if target and target not in {b["id"] for b, _ in forum.tree(bid)}:
            raise InvalidField("Choose a valid parent forum in this project.")
        position = fields.get("board[position]") or None
        if board:
            db.execute("UPDATE boards SET name=?,description=?,parent_id=? WHERE id=?", (name, description, target, bid))
            if parent != target:
                ordered(db, order, siblings, bid, deleting=True)
                if position is None:
                    position = board["position"]
        else:
            if len(forum.boards) >= MAX_ROWS:
                raise InvalidField("The forum limit for this project has been reached.")
            bid = db.execute("INSERT INTO boards(project_id,name,description,parent_id) VALUES(?,?,?,?)",
                             (forum.project["id"], name, description, target)).lastrowid
        group = {i: b for i, b in forum.boards.items() if b["parent_id"] == target}
        ordered(db, order, group, bid, position)
    return WriteResponse(302, location=f"{forum.base()}/settings/boards".encode())


def _counts(db, bid, topic=None):
    if topic:
        db.execute("""
            UPDATE messages SET replies_count=(SELECT count(*) FROM messages WHERE parent_id=?),
                last_reply_id=(SELECT max(id) FROM messages WHERE parent_id=?) WHERE id=? AND board_id=?
        """, (topic, topic, topic, bid))
    db.execute("""
        UPDATE boards SET topics_count=(SELECT count(*) FROM messages WHERE board_id=? AND parent_id IS NULL),
            messages_count=(SELECT count(*) FROM messages WHERE board_id=?),
            last_message_id=(SELECT max(id) FROM messages WHERE board_id=?) WHERE id=?
    """, (bid, bid, bid, bid))


def _destroy(db, forum, fields, storage):
    _confirm(fields)
    bid, mid, tid = forum.board["id"], forum.message["id"], forum.topic["id"]
    _check_children(db, bid, tid)
    ids = [mid]
    if mid == tid:
        ids.extend(r[0] for r in bounded_rows(db, "SELECT id FROM messages WHERE parent_id=?", (tid,)))
    _remove(db, storage, ids)
    _counts(db, bid, tid if mid != tid else None)
    location = forum.board_url() if mid == tid else f"{forum.thread()}?r={mid}"
    return WriteResponse(302, location=location.encode())


def watching(db, kind, rid, uid):
    return bool(db.execute("SELECT 1 FROM watchers WHERE watchable_type=? AND watchable_id=? AND user_id=?",
                           (kind, rid, uid)).fetchone())


def _follow(db, kind, rid, uid, enabled):
    if enabled:
        if not watching(db, kind, rid, uid):
            db.execute("INSERT INTO watchers(watchable_type,watchable_id,user_id) VALUES(?,?,?)", (kind, rid, uid))
    else:
        db.execute("DELETE FROM watchers WHERE watchable_type=? AND watchable_id=? AND user_id=?", (kind, rid, uid))


def _watch(db, forum, fields):
    if not forum.writable or fields.keys() != {"revision", "watch"}:
        raise ProjectUnavailable
    kind, rid = ("Message", forum.topic["id"]) if forum.topic else ("Board", forum.board["id"])
    uid = forum.caller.uid
    revision(fields["revision"], uid, kind, rid, watching(db, kind, rid, uid))
    _follow(db, kind, rid, uid, flag(fields["watch"]))
    return WriteResponse(302, location=(forum.thread() if forum.topic else forum.board_url()).encode())


def _save(db, forum, action, fields):
    reply = action == "replies"
    prefix = "reply" if reply else "message"
    attrs = {}
    for key, value in fields.items():
        match = re.fullmatch(rf"{prefix}\[(subject|content|sticky|locked|board_id)\]", key)
        if not match:
            raise InvalidProjectQuery
        attrs[match[1]] = value
    bid = forum.board["id"]
    existing = forum.message if action == "edit" else None
    tid = forum.topic["id"] if forum.topic else None
    subject = attrs.get("subject", "")
    content = attrs.get("content", "")
    if not subject.strip() or len(subject) > 255 or any(ord(c) < 32 for c in subject):
        raise InvalidField("Enter a subject of up to 255 characters.")
    if not content.strip():
        raise InvalidField("Enter a message.")
    if attrs.keys() - {"subject", "content"} and (reply or not forum.allows("edit_messages")):
        raise ProjectUnavailable
    target = identifier(attrs.get("board_id", bid))
    if target not in forum.boards or not existing and target != bid:
        raise ProjectUnavailable
    sticky, locked = (flag(attrs.get(k, existing[k] if existing else 0)) for k in ("sticky", "locked"))
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    if existing:
        mid = existing["id"]
        db.execute("UPDATE messages SET subject=?,content=?,sticky=?,locked=?,updated_on=? WHERE id=?",
                   (subject, content, sticky, locked, stamp, mid))
        if target != bid:
            _check_children(db, bid, tid)
            db.execute("UPDATE messages SET board_id=? WHERE board_id=? AND (id=? OR parent_id=?)",
                       (target, bid, tid, tid))
            _counts(db, bid)
            _counts(db, target)
    else:
        if tid:
            _check_children(db, bid, tid)
        mid = db.execute("""
            INSERT INTO messages(board_id,parent_id,subject,content,author_id,created_on,updated_on,sticky,locked)
            VALUES(?,?,?,?,?,?,?,?,?)
        """, (bid, tid, subject, content, forum.caller.uid, stamp, stamp, sticky, locked)).lastrowid
        _follow(db, "Message", tid or mid, forum.caller.uid, True)
        _counts(db, bid, tid)
    return target, tid or mid, mid, stamp


def preflight(path, credential, route, options):
    snapshot = (options.session.snapshot(path) if options.session else
                authenticated_snapshot(path, credential, record_usage=False))
    with snapshot as (db, caller):
        forum = access(db, caller, route, True)
        require_post(forum, route["action"] or route["new"])
        FileChanges(path, options.storage).check(db)
        return caller.uid, forum.project["id"]


def write(path, credential, route, method, fields, uploads, options, language, identity):
    if not options.writable:
        raise ProjectUnavailable
    if any("\0" in value or len(value.encode()) > 32768 for value in fields.values()):
        raise InvalidProjectQuery
    verb = fields.pop("_method", method).upper()
    if verb != method and method != "POST":
        raise InvalidProjectQuery
    action = route["action"] or route["new"] or route["board_action"]
    if not action:
        if not route["bid"] and verb == "POST":
            action = "create"
        elif route["bid"] and verb in ("PUT", "PATCH", "DELETE"):
            action = "delete" if verb == "DELETE" else "update"
        else:
            raise InvalidProjectQuery
    elif verb != "POST":
        raise InvalidProjectQuery
    operation = {
        "create": WriteOperation.CREATE_BOARD, "update": WriteOperation.UPDATE_BOARD, "delete": WriteOperation.DELETE_BOARD,
        "watch": WriteOperation.FOLLOW_FORUM, "new": WriteOperation.CREATE_MESSAGE, "replies": WriteOperation.CREATE_MESSAGE,
        "edit": WriteOperation.UPDATE_MESSAGE, "destroy": WriteOperation.DELETE_MESSAGE,
    }[action]
    with (ExitStack() as stack, editor_snapshot(path, credential, options.session, operation) as (db, caller)):
        if options.session:
            options.session.check_form_token(project_action(route[0], verb.lower(), fields.get("revision", "")),
                                             fields.pop("authenticity_token", ""))
        forum = access(db, caller, route, True)
        if identity and identity != (caller.uid, forum.project["id"]):
            raise ProjectUnavailable
        storage = None
        if not options.session or options.storage:
            storage = stack.enter_context(FileChanges(path, options.storage))
        if action in ("create", "update", "delete"):
            return _board(db, forum, action, fields, storage)
        if action == "watch":
            return _watch(db, forum, fields)
        require_post(forum, action)
        forum.revision(db, fields.pop("revision", ""))
        if action == "destroy":
            return _destroy(db, forum, fields, storage)
        target, topic, mid, stamp = _save(db, forum, action, fields)
        staged = {}
        for filename, content in uploads:
            media = attachment_type(filename)
            error = _check_upload(db, caller, len(content), filename, media, "json", language)
            if error:
                raise InvalidField(" ".join(json.loads(error.body)["errors"]) if error.body else "Upload too large.")
            change = stack.enter_context(FileChanges(path, options.storage))
            aid, _ = stage_file(db, change, caller.uid, content, filename, media)
            staged[aid] = (filename, media, "")
        _bind(db, caller.uid, "Message", mid, staged)
        if action != "edit":
            enqueue(db, forum.project, caller.uid, target, topic, mid, stamp)
        url = f"/boards/{target}/topics/{topic}" + (f"?r={mid}" if topic != mid else "")
        return WriteResponse(302, location=url.encode())
