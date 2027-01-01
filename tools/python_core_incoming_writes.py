# SPDX-License-Identifier: GPL-2.0-or-later
"""Deliver a decoded message under the current sender's permissions."""

from base64 import b64decode
from datetime import UTC, datetime
from email.utils import parseaddr
import re

import python_core_forum_writes as forum
from python_catalog import WriteOperation
from python_core_attachment_writes import _check_upload, _name, stage_file
from python_core_auth import Caller, _user
from python_core_content_writes import _authorize, _bind, save_comment
from python_core_incoming_archive import archived_target
from python_core_issue_includes import _rows
from python_core_issue_mail import suppress_updates
from python_core_issue_moves import allowed
from python_core_issue_new import creation_settings
from python_core_issue_updates import apply_update, issue_source
from python_core_issue_writes import Creation
from python_core_issues import access_for_projects
from python_core_notifications import translator
from python_core_projects import InvalidProjectQuery
from python_core_storage import FileChanges
from python_core_watchers import eligible_watcher, insert_watcher
from python_core_writes import identifier

OPERATIONS = {
    "new": WriteOperation.MAIL_CREATE, "issue": WriteOperation.MAIL_UPDATE, "journal": WriteOperation.MAIL_UPDATE,
    "news": WriteOperation.CREATE_NEWS_COMMENT, "comment": WriteOperation.CREATE_NEWS_COMMENT,
    "message": WriteOperation.CREATE_MESSAGE, "queued": WriteOperation.MAIL_UPDATE,
}
DEFAULTS = ("project", "status", "tracker", "category", "priority", "assigned_to", "fixed_version", "is_private")
LOOKUPS = {
    "tracker": "SELECT id,name FROM trackers WHERE id IN (SELECT tracker_id FROM projects_trackers WHERE project_id=?)",
    "category": "SELECT id,name FROM issue_categories WHERE project_id=?",
    "fixed_version": "SELECT id,name FROM versions WHERE project_id=?",
    "priority": "SELECT id,name FROM enumerations WHERE type='IssuePriority'",
    "status": "SELECT id,name FROM issue_statuses",
}


def require(condition):
    if not condition:
        raise InvalidProjectQuery


def one(db, query, *args):
    row = db.execute(query, args).fetchone()
    require(row is not None)
    return row


def user_id(db, address):
    rows = db.execute("SELECT user_id,address FROM email_addresses WHERE LOWER(address)=LOWER(?) LIMIT 2",
                      (address,)).fetchall()
    if len(rows) == 1 and rows[0][1].casefold() == address.casefold():
        return rows[0][0]
    return None


def queued_target(db, token, uid, notice, chain):
    # Different addresses of the same user share the Rails message ID.
    # Never fall back to the subject for an unresolved private journal.
    canonical = token.startswith("<redmine.")
    distinct = "DISTINCT " if canonical else ""
    matches = []
    for kind, table, column in (("journal", "python_issue_updates", "journal_id"),
                                ("issue", "python_issue_notifications", "issue_id")):
        for row in db.execute(f"SELECT {distinct}{column},issue_id,message_id FROM {table} "
                              "WHERE message_id=? AND user_id=? LIMIT 2", (token, uid)):
            require(row[2] == token)
            if canonical:
                require(token.startswith(f"<redmine.{kind}-{row[0]}.") and token.split("@", 1)[0].endswith(f".{uid}"))
            matches.append((kind, row[0], row[1]))
    if notice:
        target = archived_target(db, token, uid, notice, chain["In-Reply-To"], chain["References"])
        require(not matches or matches == [target])
        return target
    require(len(matches) == 1)
    return matches[0]


def limited(db, sql, args=()):
    try:
        return _rows(db, sql, args)
    except ValueError as error:
        raise InvalidProjectQuery from error


def normalized(name):
    return "_".join(name.casefold().split())


def keywords(db, uid, message, options, creating):
    values = {k: options[f"issue[{k}]"] for k in DEFAULTS if creating and options.get(f"issue[{k}]")}
    allowed_names = {normalized(k) for k in options.get("allow_override", "").split(",")}
    if creating and not values.get("project"):
        allowed_names.add("project")
    translate = translator(db, uid)
    fields = {}
    for key in (*DEFAULTS, "start_date", "due_date", "estimated_hours", "done_ratio", "parent_issue"):
        if (key == "project" and not creating) or not {"all", key} & allowed_names:
            continue
        fields[key] = key
        try:
            fields[normalized(translate("field_" + key))] = key
        except ValueError:
            pass
    custom = {}
    if allowed_names - {"", "project"}:
        for fid, name, fmt in limited(db, "SELECT id,name,field_format FROM custom_fields WHERE type='IssueCustomField'"):
            key = normalized(name)
            if key not in fields and {key, "all"} & allowed_names:
                custom[key] = str(fid) if key not in custom and fmt != "attachment" else None
    content, seen = [], set()
    for line in message["body"].splitlines():
        label, _, value = line.partition(":")
        key, value = normalized(label), value.strip()
        if value and key in fields:
            require(fields[key] not in seen)
            seen.add(fields[key])
            values[fields[key]] = value
        elif value and key in custom:
            require(custom[key] and key not in seen)
            seen.add(key)
            values.setdefault("custom_field_values", {})[custom[key]] = value
        else:
            content.append(line)
    if creating and (base := options.get("project_from_subaddress")):
        local, _, domain = base.lower().partition("@")
        require(local and domain)
        projects = set()
        for address in message["recipients"] + message["blind"]:
            to, _, host = address.lower().partition("@")
            if host == domain and to.startswith(local + "+"):
                projects.add(to[len(local) + 1:])
        if projects:
            require(len(projects) == 1)
            values["project"] = projects.pop()
    if "is_private" in values:
        flag = values["is_private"].casefold()
        valid = {"yes": "1", "no": "0", "1": "1", "0": "0",
                 translate("general_text_yes").casefold(): "1", translate("general_text_no").casefold(): "0"}
        require(flag in valid)
        values["is_private"] = valid[flag]
    return values, "\n".join(content).strip()


def resolve(db, caller, pid, attrs):
    for key, sql in LOOKUPS.items():
        if key in attrs:
            name = attrs.pop(key).casefold()
            args = (pid,) if "?" in sql else ()
            ids = [rid for rid, label in limited(db, sql, args)
                   if label.casefold() == name]
            require(len(ids) == 1)
            attrs[key + "_id"] = ids[0]
    if "assigned_to" in attrs:
        name = attrs.pop("assigned_to")
        if name.casefold() == "me":
            attrs["assigned_to_id"] = caller.uid
        else:
            rows = db.execute("""
                SELECT id FROM users WHERE status=1 AND
                ((type='User' AND LOWER(login)=LOWER(?)) OR (type='Group' AND LOWER(lastname)=LOWER(?))) LIMIT 2
            """, (name, name)).fetchall()
            require(len(rows) == 1)
            attrs["assigned_to_id"] = rows[0][0]
    if "parent_issue" in attrs:
        attrs["parent_issue_id"] = identifier(attrs.pop("parent_issue"))


def stage(db, caller, stack, path, files, parts):
    uploads, tokens = {}, []
    for raw, media, encoded in parts:
        name = _name(raw)
        data = b64decode(encoded, validate=True)
        require(files and not _check_upload(db, caller, len(data), name, media, "json", b"en"))
        storage = stack.enter_context(FileChanges(path, files))
        aid, digest = stage_file(db, storage, caller.uid, data, name, media)
        uploads[aid] = (name, media, "")
        tokens.append({"token": f"{aid}.{digest}"})
    return uploads, tokens


def post(db, caller, kind, rid, message, notify, upload):
    require(message["body"])
    if kind == "message":
        bid = one(db, "SELECT board_id FROM messages WHERE id=?", rid)[0]
        access = forum.access(db, caller, {"bid": str(bid), "key": None, "mid": str(rid)}, True)
        forum.require_post(access, "replies")
        fields = {"reply[subject]": message["subject"], "reply[content]": message["body"]}
        target, topic, mid, stamp = forum._save(db, access, "replies", fields)
        _bind(db, caller.uid, "Message", mid, upload()[0])
        if notify:
            forum.enqueue(db, access.project, caller.uid, target, topic, mid, stamp)
    else:
        require(not message["files"])
        if kind == "comment":
            rid = one(db, "SELECT commented_id FROM comments WHERE id=? AND commented_type='News'", rid)[0]
        pid, stamp = one(db, "SELECT project_id,created_on FROM news WHERE id=?", rid)
        project, _ = _authorize(db, caller, str(pid), "news", "comment_news")
        save_comment(db, caller, project, rid, stamp, None, message["body"], notify=notify)


def deliver(db, stack, path, files, message, options, mail_from, archive):
    sender = message["sender"]
    require(sender.casefold() != parseaddr(mail_from)[1].casefold())
    uid = user_id(db, sender)
    require(uid)
    now = datetime.now(UTC)
    caller = Caller(_user(db, uid, now), None)
    kind, target = message["target"]
    expected_issue = None
    chain = message["chain"]
    if archive:
        require(chain is not None)
    notice = archive.get(target)
    if kind == "queued":
        kind, target, expected_issue = queued_target(db, target, uid, notice, chain)
    if archive and not notice:
        # A later native update may reference the archived issue root. An
        # archived journal must never be displaced by another reply target.
        for key, tokens in chain.items():
            for token in tokens:
                if prior := archive.get(token):
                    require(key == "References" and prior.kind == "issue" and kind == "journal"
                            and prior.issue == expected_issue and prior.uid == uid)
    rid = identifier(target) if target else None
    notify = options.get("no_notification") != "1"

    def upload():
        return stage(db, caller, stack, path, files, message["files"])

    if kind in ("message", "news", "comment"):
        return post(db, caller, kind, rid, message, notify, upload)
    token = suppress_updates.set(not notify)
    stack.callback(suppress_updates.reset, token)
    storage = stack.enter_context(FileChanges(path, files))
    attrs, content = keywords(db, uid, message, options, kind == "new")
    watchers = {user_id(db, address) for address in message["recipients"]} - {None, uid}
    private = attrs.get("is_private") == "1"
    if kind == "new":
        key = attrs.pop("project", "")
        require(re.fullmatch("[A-Za-z0-9_-]{1,100}", key))
        pid = one(db, "SELECT id FROM projects WHERE identifier=?", key)[0]
        project, roles = _authorize(db, caller, str(pid), "issue_tracking", "add_issues")
        require(project["identifier"] == key)
        hours = db.execute("SELECT 1 FROM enabled_modules WHERE project_id=? AND name='time_tracking'", (pid,))
        access = access_for_projects(db, [pid], caller, issue_projects={pid},
                                     time_projects={pid} if hours.fetchone() else set())
        resolve(db, caller, pid, attrs)
        attrs.update(subject=message["subject"], description=content, watcher_user_ids=sorted(watchers),
                     uploads=upload()[1])
        creation = Creation(db, storage, project, access, roles, creation_settings(db), {"project_id": pid}, now)
        errors = []
        created = creation.save_tree([None], attrs, errors)
        require(created and not errors)
        rid = created[0].id
        if "is_private" not in attrs:
            private = one(db, "SELECT t.private_by_default FROM trackers t JOIN issues i ON i.tracker_id=t.id "
                          "WHERE i.id=?", rid)[0]
        creation.notify(created, notify_authorized=notify)
    else:
        confidential = False
        if kind == "journal":
            rid, confidential, author = one(db, """
                SELECT journalized_id,private_notes,user_id FROM journals WHERE id=? AND journalized_type='Issue'
            """, rid)
        require(expected_issue is None or rid == expected_issue)
        project, access, issue = issue_source(db, caller, rid)
        pid = project["id"]
        require(allowed(access, issue, "add_issue_notes"))
        if confidential:
            require(content and not attrs and not message["files"] and access.permits(pid, "set_notes_private")
                    and (author == uid or access.permits(pid, "view_private_notes")))
            attrs["private_notes"] = "1"
        elif access.permits(pid, "add_issue_watchers"):
            for watcher in sorted(watchers):
                if eligible_watcher(db, rid, caller, watcher):
                    insert_watcher(db, rid, watcher)
        resolve(db, caller, pid, attrs)
        require((content or attrs or message["files"]) and content != "none")
        attrs.update(notes=content, uploads=upload()[1])
        result = apply_update(db, storage, caller, project, access, issue, attrs, b"en", "json", editor=False)
        require(result.status == 204)
    if private:
        require(one(db, "SELECT is_private FROM issues WHERE id=?", rid)[0])
