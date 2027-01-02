# SPDX-License-Identifier: GPL-2.0-or-later
"""Read and encode Redmine's public issue metadata from a single SQLite snapshot."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from enum import Enum
from functools import partial
from pathlib import Path
from threading import Lock

from python_core_server import ServerDatabase, check_git_constraints, check_git_worker, check_incoming, server_snapshot
from python_core_project_content import DIRECT, INDIRECT
from python_project_route import _sqlite_file
from python_tracker_xml_route import _escape_attribute, _escape_text, _text
from python_trackers_route import _core_fields, _id

MAX_ROWS = 256
MAX_VALUES = 2048
MAX_BODY = 1024 * 1024
READ_SECONDS = 0.5
ENUMERATIONS = {
    "issue_priorities": "IssuePriority",
    "document_categories": "DocumentCategory",
    "time_entry_activities": "TimeEntryActivity",
}
ITEM_NAMES = {
    "issue_statuses": "issue_status",
    "trackers": "tracker",
    "issue_priorities": "issue_priority",
    "document_categories": "document_category",
    "time_entry_activities": "time_entry_activity",
}
PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugins"
# Closing a separate descriptor for a SQLite file can release this process's
# POSIX locks. Keep header probes outside all other read and write transactions.
_file_guard = Lock()
_keep_wal = getattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE", None)


class LoginRequired(Exception):
    """The installation requires user authentication."""


class ApiDisabled(Exception):
    """The operator has not enabled public API access."""


def _plugin_guard(db: sqlite3.Connection) -> None:
    if db.execute("SELECT 1 FROM schema_migrations WHERE version LIKE '%-%' LIMIT 1").fetchone():
        raise ValueError("Plugin migrations require the Rails runtime")
    if db.execute("SELECT 1 FROM settings WHERE substr(name,1,7)='plugin_' LIMIT 1").fetchone():
        raise ValueError("Plugin settings require the Rails runtime")


def _api_access(db: sqlite3.Connection, *, anonymous: bool) -> None:
    settings = db.execute(
        "SELECT name, value FROM settings WHERE name IN ('rest_api_enabled', 'login_required') "
        "ORDER BY name LIMIT 3"
    ).fetchall()
    policy = dict(settings)
    if len(policy) != len(settings) or policy.get("rest_api_enabled") != "1":
        raise ApiDisabled
    if not anonymous:
        return
    if "login_required" not in policy:
        raise ApiDisabled
    if policy["login_required"] != "0":
        raise LoginRequired
    anonymous_id(db)


def anonymous_id(db: sqlite3.Connection) -> int:
    users = db.execute(
        "SELECT id, status, admin FROM users WHERE type = 'AnonymousUser' LIMIT 2"
    ).fetchall()
    if len(users) != 1 or users[0]["status"] != 0 or users[0]["admin"] != 0:
        raise ValueError("Missing or unsupported anonymous user")
    return _id(users[0]["id"])


def _boolean(value: object) -> bool:
    if type(value) is not int or value not in (0, 1):
        raise ValueError("Unexpected database flag")
    return bool(value)


def _ordered(rows: sqlite3.Cursor, limit: int = MAX_ROWS):
    previous = -1
    for index, row in enumerate(rows):
        position = row["position"]
        if index >= limit or type(position) is not int or position <= previous:
            raise ValueError("Unbounded or ambiguous list")
        previous = position
        yield row


def _identity(row: sqlite3.Row) -> dict:
    return {"id": _id(row["id"]), "name": _text(row["name"], required=True)}


def _statuses(db: sqlite3.Connection) -> list[dict]:
    rows = db.execute(
        "SELECT id, name, position, is_closed, description "
        "FROM issue_statuses ORDER BY position LIMIT ?", (MAX_ROWS + 1,),
    )
    return [
        {**_identity(row), "is_closed": _boolean(row["is_closed"]),
         "description": _text(row["description"])}
        for row in _ordered(rows)
    ]


def _trackers(db: sqlite3.Connection, *, supervised: bool = False) -> list[dict]:
    rows = db.execute(
        "SELECT t.id, t.name, t.position, t.description, t.fields_bits, t.default_status_id, "
        "s.id AS status_id, s.name AS status_name FROM trackers t "
        "LEFT JOIN issue_statuses s ON t.default_status_id = s.id ORDER BY t.position LIMIT ?",
        (MAX_ROWS + 1,),
    )
    trackers = []
    for row in _ordered(rows):
        tracker = _identity(row)
        if supervised and row["default_status_id"] != row["status_id"]:
            raise ValueError("Missing tracker default status")
        if row["status_id"] is not None:
            tracker["default_status"] = {
                "id": _id(row["status_id"]), "name": _text(row["status_name"], required=True),
            }
            if supervised and not tracker["default_status"]["name"].strip():
                raise ValueError("Blank tracker default status name")
        tracker["description"] = _text(row["description"])
        tracker["enabled_standard_fields"] = _core_fields(row["fields_bits"])
        trackers.append(tracker)
    return trackers


def _enumerations(db: sqlite3.Connection, model: str) -> list[dict]:
    rows = db.execute(
        "SELECT id, name, position, is_default, active FROM enumerations "
        "WHERE type = ? AND project_id IS NULL ORDER BY position LIMIT ?", (model, MAX_ROWS + 1),
    )
    items = [
        {**_identity(row), "is_default": _boolean(row["is_default"]), "active": _boolean(row["active"])}
        for row in _ordered(rows)
    ]
    field_type = model + "CustomField"
    fields = list(_ordered(db.execute(
        "SELECT id, name, position, multiple FROM custom_fields "
        "WHERE type = ? AND visible=TRUE ORDER BY position LIMIT ?", (field_type, MAX_ROWS + 1),
    )))
    if not fields or not items:
        return items
    if len(fields) * len(items) > MAX_VALUES:
        raise ValueError("Too many enumeration fields")

    values: dict[tuple[int, int], list[str | None]] = {}
    rows = db.execute(
        "SELECT v.customized_id, v.custom_field_id, v.value FROM custom_values v "
        "JOIN custom_fields f ON f.id = v.custom_field_id "
        "JOIN enumerations e ON e.id = v.customized_id "
        "WHERE v.customized_type = 'Enumeration' AND f.type = ? AND f.visible=TRUE "
        "AND e.type = ? AND e.project_id IS NULL ORDER BY v.id LIMIT ?",
        (field_type, model, MAX_VALUES + 1),
    )
    for index, row in enumerate(rows):
        if index >= MAX_VALUES:
            raise ValueError("Too many custom values")
        key = row["customized_id"], row["custom_field_id"]
        values.setdefault(key, []).append(_text(row["value"]))

    for item in items:
        item["custom_fields"] = [
            custom_field(field, values.get((item["id"], field["id"]), [])) for field in fields
        ]
    return items


def custom_field(field: sqlite3.Row, selected: list[str | None]) -> dict:
    entry = _identity(field)
    if _boolean(field["multiple"]):
        entry["multiple"] = True
        entry["value"] = [v for v in selected if v and v.strip()]
    elif len(selected) > 1:
        raise ValueError("Duplicate single-valued field")
    else:
        entry["value"] = selected[0] if selected else None
    return entry


def _tag(name: str, value: object) -> str:
    if value is None:
        return f"<{name}/>"
    if isinstance(value, bool):
        value = "true" if value else "false"
    text = _escape_text(str(value))
    if name == "html":
        # XML parsers normalize literal carriage returns in a Wiki comparison.
        text = text.replace("\r", "&#13;")
    return f"<{name}>{text}</{name}>"


def _attributes(item: dict) -> str:
    if item.keys() == {"title"}:
        return f'title="{_escape_attribute(item["title"])}"'
    attrs = f'id="{item["id"]}"'
    if "name" in item:
        attrs += f' name="{_escape_attribute(item["name"])}"'
    if "is_closed" in item:
        attrs += f' is_closed="{str(item["is_closed"]).lower()}"'
    if item.get("inherited"):
        attrs += ' inherited="true"'
    return attrs


PROJECT_ASSOCIATIONS = {
    "trackers": "tracker",
    "issue_categories": "issue_category",
    "time_entry_activities": "time_entry_activity",
    "enabled_modules": "enabled_module",
    "issue_custom_fields": "custom_field",
}
ASSOCIATIONS = {
    **PROJECT_ASSOCIATIONS,
    "projects": "project",
    "watchers": "user",
    "allowed_statuses": "status",
    "roles": "role",
    "groups": "group",
    "users": "user",
}


NESTED_ARRAYS = {
    "revisions": ("revision", ()),
    "lines": ("line", ()),
    "possible_values": ("possible_value", ()),
    "memberships": ("membership", ()),
    "attachments": ("attachment", ()),
    "comments": ("comment", ("id",)),
    "children": ("issue", ("id",)),
    "changesets": ("changeset", ("revision",)),
    "journals": ("journal", ("id",)),
    "details": ("detail", ("property", "name")),
    "relations": ("relation", ("id", "issue_id", "issue_to_id", "relation_type", "delay")),
}


def _nested_array(name: str, entries: list[dict]) -> Iterator[str]:
    child, attributes = NESTED_ARRAYS[name]
    yield f'<{name} type="array">'
    for entry in entries:
        attrs = "".join(
            f' {key}="{_escape_attribute(str(entry[key])) if entry[key] is not None else ""}"'
            for key in attributes
        )
        if name == "relations":
            yield f"<{child}{attrs}/>"
        else:
            yield f"<{child}{attrs}>"
            yield from _xml_fields({k: v for k, v in entry.items() if k not in attributes})
            yield f"</{child}>"
    yield f"</{name}>"


def _xml_fields(item: dict) -> Iterator[str]:
    for name, value in item.items():
        if isinstance(value, dict):
            if name == "auth_source":
                yield "<auth_source>"
                yield from _xml_fields(value)
                yield "</auth_source>"
            else:
                yield f"<{name} {_attributes(value)}/>"
        elif isinstance(value, list) and name in NESTED_ARRAYS:
            yield from _nested_array(name, value)
        elif name in ASSOCIATIONS:
            yield f'<{name} type="array">'
            for relation in value:
                yield f"<{ASSOCIATIONS[name]} {_attributes(relation)}/>"
            yield f"</{name}>"
        elif name in ("enabled_standard_fields", "permissions"):
            child = "permission" if name == "permissions" else "field"
            yield f'<{name} type="array">'
            yield from (_tag(child, field) for field in value)
            yield f"</{name}>"
        elif name == "custom_fields":
            yield '<custom_fields type="array">'
            for field in value:
                attrs = _attributes(field)
                if field.get("multiple"):
                    yield f'<custom_field {attrs} multiple="true"><value type="array">'
                    yield from (_tag("value", element) for element in field["value"])
                    yield "</value>"
                else:
                    yield f"<custom_field {attrs}>"
                    yield _tag("value", field["value"])
                yield "</custom_field>"
            yield "</custom_fields>"
        else:
            yield _tag(name, value)


COLLECTION_ITEMS = {
    "custom_fields": "custom_field",
    **ITEM_NAMES, "projects": "project", "issue_categories": "issue_category", "wiki_pages": "wiki_page",
    "versions": "version", "issues": "issue", "queries": "query", "time_entries": "time_entry",
    "news": "news", "documents": "document", "files": "file", "relations": "relation",
    "memberships": "membership", "roles": "role", "groups": "group", "users": "user", "results": "result",
}


def _xml(root: str, items: list[dict] | dict, metadata: dict) -> Iterator[str]:
    yield '<?xml version="1.0" encoding="UTF-8"?>'
    if isinstance(items, dict):
        yield f"<{root}>"
        yield from _xml_fields(items)
    else:
        child = COLLECTION_ITEMS[root]
        attrs = "".join(f' {name}="{value if value is not None else ""}"' for name, value in metadata.items())
        yield f'<{root}{attrs} type="array">'
        for item in items:
            yield f"<{child}>"
            yield from _xml_fields(item)
            yield f"</{child}>"
    yield f"</{root}>"


def _json(payload: dict) -> Iterator[str]:
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    # ActiveSupport escapes HTML delimiters and JavaScript line separators.
    escapes = {ord(c): f"\\u{ord(c):04x}" for c in "&<>\u2028\u2029"}
    for chunk in encoder.iterencode(payload):
        yield chunk.translate(escapes)


def _encode(chunks: Iterable[str]) -> bytes:
    body = bytearray()
    for chunk in chunks:
        encoded = chunk.encode("utf-8")
        if len(body) + len(encoded) > MAX_BODY:
            raise ValueError("Catalog response exceeds the size limit")
        body.extend(encoded)
    return bytes(body)


def document(root: str, items: list[dict] | dict, format_name: str, **metadata: int | None) -> bytes:
    if format_name == "xml":
        return _encode(_xml(root, items, metadata))
    return json_bytes({root: items, **metadata})


def json_bytes(payload: dict) -> bytes:
    return _encode(_json(payload))


_ISSUE_HISTORY = {
    (sqlite3.SQLITE_INSERT, "journals", None),
    (sqlite3.SQLITE_INSERT, "journal_details", None),
    (sqlite3.SQLITE_INSERT, "watchers", None),
}


_ISSUE_UPDATES = _ISSUE_HISTORY | {(sqlite3.SQLITE_INSERT, "python_issue_updates", None)}
_ISSUE_TREE = _ISSUE_UPDATES | {
    (sqlite3.SQLITE_INSERT, "custom_values", None),
} | {(sqlite3.SQLITE_UPDATE, "issues", column) for column in (
    "parent_id", "root_id", "lft", "rgt", "priority_id", "start_date", "due_date", "done_ratio", "updated_on", "lock_version",
)}


_ADD_GRANTS = {
    (sqlite3.SQLITE_INSERT, "members", None),
    (sqlite3.SQLITE_INSERT, "member_roles", None),
}
_REMOVE_GRANTS = {
    (sqlite3.SQLITE_DELETE, "members", None),
    (sqlite3.SQLITE_DELETE, "member_roles", None),
    (sqlite3.SQLITE_UPDATE, "projects", "default_assigned_to_id"),
    (sqlite3.SQLITE_UPDATE, "issue_categories", "assigned_to_id"),
}
_ADD_GROUP_USERS = _ADD_GRANTS | {(sqlite3.SQLITE_INSERT, "groups_users", None)}
_REMOVE_GROUP_USERS = _REMOVE_GRANTS | {(sqlite3.SQLITE_DELETE, "groups_users", None)}
_TREE = {(sqlite3.SQLITE_UPDATE, "projects", column) for column in ("lft", "rgt")}
_PROJECT_LINKS = ("enabled_modules", "projects_trackers", "custom_fields_projects")
_PROJECT_ADD = _TREE | _ADD_GRANTS | {
    (sqlite3.SQLITE_INSERT, table, None) for table in (*_PROJECT_LINKS, "wikis", "custom_values")
}
_PROJECT_REMOVE = {(sqlite3.SQLITE_DELETE, table, None) for table in (*_PROJECT_LINKS, "custom_values")}
_BIND_FIELD_FILES = {(sqlite3.SQLITE_UPDATE, "attachments", column) for column in ("container_type", "container_id")}
_BIND_UPLOADS = _BIND_FIELD_FILES | {(sqlite3.SQLITE_UPDATE, "attachments", column) for column in
                                    ("filename", "content_type", "description")}
_WEBHOOK = {(sqlite3.SQLITE_INSERT, "python_webhook_deliveries", None)}
_BOARD_COUNTERS = {(sqlite3.SQLITE_UPDATE, "boards", column)
                   for column in ("topics_count", "messages_count", "last_message_id")}
_TOPIC_COUNTERS = {(sqlite3.SQLITE_UPDATE, "messages", column) for column in ("replies_count", "last_reply_id")}
_BOARD_ORDER = {(sqlite3.SQLITE_UPDATE, "boards", "position")}
_CONTENT_NOTICE = {(sqlite3.SQLITE_INSERT, "python_content_notifications", None)}
_REMOVE_FILES = frozenset({
    (sqlite3.SQLITE_DELETE, "attachments", None), (sqlite3.SQLITE_INSERT, "python_attachment_removals", None),
})


_WIKI_CONTENT_UPDATES = {(sqlite3.SQLITE_UPDATE, "wiki_contents", column) for column in
                         ("author_id", "text", "comments", "version", "updated_on")}


USER_HISTORY = (
    ("attachments", "author_id"), ("comments", "author_id"), ("issues", "author_id"),
    ("journals", "user_id"), ("journals", "updated_by_id"), ("messages", "author_id"),
    ("news", "author_id"), ("queries", "user_id"), ("time_entries", "user_id"),
    ("wiki_contents", "author_id"), ("wiki_content_versions", "author_id"),
)
USER_DEPENDENTS = (
    "email_addresses", "reactions", "tokens", "user_preferences", "watchers", "webhooks",
)
_LOCK_USER = {
    (sqlite3.SQLITE_INSERT, "custom_values", None),
    (sqlite3.SQLITE_UPDATE, "users", "status"),
    (sqlite3.SQLITE_UPDATE, "users", "updated_on"),
    (sqlite3.SQLITE_DELETE, "tokens", None),
    (sqlite3.SQLITE_INSERT, "python_user_notifications", None),
}


_FIELD_LINKS = ("custom_fields_roles", "custom_fields_trackers", "custom_fields_projects")
_FIELD_ORDER = {(sqlite3.SQLITE_UPDATE, "custom_fields", "position")}
_ENUM_ORDER = {(sqlite3.SQLITE_UPDATE, "enumerations", column) for column in ("position", "position_name", "is_default")}
_ENUM_VALUES = {
    (sqlite3.SQLITE_INSERT, "custom_values", None), (sqlite3.SQLITE_DELETE, "custom_values", None),
    (sqlite3.SQLITE_UPDATE, "custom_values", "value"),
}


GIT_CASCADES = (
    "git_host_deliveries", "git_host_change_request_events", "git_host_change_request_refresh_requests",
    "git_host_change_request_provider_snapshot_runs", "git_host_change_request_provider_snapshots",
    "git_host_change_request_discovery_runs", "git_host_change_request_discovered_state_observations",
    "git_host_change_request_issue_links", "git_host_change_request_issue_link_commands",
)
GIT_PROTECTED = ("git_host_push_head_applications", "git_host_push_head_apply_policies",
                 "git_host_push_head_audit_runs", "git_host_recovery_runs")


GIT_DELETE_KEYS = {
    (name, "git_host_connection_id", "git_host_connections", "id", "RESTRICT" if name in GIT_PROTECTED else "CASCADE")
    for name in (*GIT_CASCADES, *GIT_PROTECTED)
} | {("git_host_change_request_discovery_items", "discovery_run_id", "git_host_change_request_discovery_runs", "id", "CASCADE")}


class WriteOperation(Enum):
    """Each authenticated mutation grants only its direct SQLite operations."""

    LINK_CHANGESET = frozenset({(sqlite3.SQLITE_INSERT, "changesets_issues", None)})
    UNLINK_CHANGESET = frozenset({(sqlite3.SQLITE_DELETE, "changesets_issues", None)})
    UPDATE_GIT_PUSH = frozenset((sqlite3.SQLITE_UPDATE, "git_host_deliveries", field) for field in (
        "sync_status", "attempt_count", "next_retry_at", "last_error_code", "processed_at"))
    IMPORT_GIT_PUSH = UPDATE_GIT_PUSH | frozenset(
        (sqlite3.SQLITE_INSERT, table, None) for table in (
            "changesets", "changes", "changeset_parents", "changesets_issues")
    ) | frozenset((sqlite3.SQLITE_UPDATE, "repositories", field) for field in (
        "extra_info", "git_host_checkpoint_ref", "git_host_checkpoint_sha"))
    SYS_REGISTER = frozenset({(sqlite3.SQLITE_INSERT, "repositories", None)})
    SYS_FETCH = IMPORT_GIT_PUSH - UPDATE_GIT_PUSH
    SYS_APPLY = SYS_FETCH | _ISSUE_UPDATES | _WEBHOOK | {
        (sqlite3.SQLITE_INSERT, "custom_values", None), (sqlite3.SQLITE_INSERT, "time_entries", None),
    } | {(sqlite3.SQLITE_UPDATE, "issues", column) for column in (
        "priority_id", "start_date", "due_date", "status_id", "done_ratio", "closed_on", "updated_on", "lock_version",
    )}
    RECOVER_GIT_PUSH = (IMPORT_GIT_PUSH - UPDATE_GIT_PUSH) | frozenset({
        (sqlite3.SQLITE_INSERT, "git_host_recovery_runs", None)})
    UPDATE_GIT_APPLICATION = frozenset((sqlite3.SQLITE_UPDATE, "git_host_push_head_applications", field)
                                       for field in ("status", "attempt_count", "last_error_code", "updated_at"))
    IMPORT_GIT_APPLICATION = ((IMPORT_GIT_PUSH - UPDATE_GIT_PUSH) | UPDATE_GIT_APPLICATION
                              | frozenset({(sqlite3.SQLITE_UPDATE, "git_host_push_head_applications", "processed_at")}))
    QUEUE_GIT_APPLICATION = frozenset({(sqlite3.SQLITE_INSERT, "git_host_push_head_applications", None)})
    REOPEN_GIT_APPLICATION = UPDATE_GIT_APPLICATION | frozenset({
        (sqlite3.SQLITE_INSERT, "git_host_push_head_application_reconciliations", None)})
    RESERVE_GIT_AUDIT = frozenset({(sqlite3.SQLITE_INSERT, "git_host_push_head_audit_fences", None)})
    ABORT_GIT_AUDIT = frozenset({(sqlite3.SQLITE_UPDATE, "git_host_push_head_audit_fences", "status")})
    COMMIT_GIT_AUDIT = ABORT_GIT_AUDIT | frozenset({(sqlite3.SQLITE_INSERT, "git_host_push_head_audit_runs", None)})
    SAVE_GIT_PAGE = frozenset((sqlite3.SQLITE_INSERT, name, None) for name in (
        "git_host_change_request_provider_snapshot_runs", "git_host_change_request_provider_snapshots"))
    SAVE_GIT_DISCOVERY = frozenset((sqlite3.SQLITE_INSERT, name, None) for name in (
        "git_host_change_request_discovery_runs", "git_host_change_request_discovery_items"))
    SAVE_GIT_OBSERVATION = frozenset({
        (sqlite3.SQLITE_INSERT, "git_host_change_request_discovered_state_observations", None)})
    UPDATE_GIT_REFRESH = frozenset((sqlite3.SQLITE_UPDATE, "git_host_change_request_refresh_requests", field)
                                   for field in ("status", "attempt_count", "next_retry_at", "last_error_code",
                                                 "processed_at", "operator_retry_count", "operator_retried_at",
                                                 "previous_run_id", "previous_error_code", "run_id"))
    RECEIVE_GIT_DELIVERY = frozenset((sqlite3.SQLITE_INSERT, name, None) for name in (
        "git_host_deliveries", "git_host_change_request_events", "git_host_change_request_refresh_requests",
    ))
    CREATE_GIT_CONNECTION = frozenset({(sqlite3.SQLITE_INSERT, "git_host_connections", None),
                                       (sqlite3.SQLITE_UPDATE, "repositories", "git_host_reference_only")})
    DELETE_GIT_CONNECTION = frozenset((sqlite3.SQLITE_DELETE, name, None) for name in (
        "git_host_connections", "git_host_change_request_discovery_items", *GIT_CASCADES,
    ))
    LINK_GIT_REQUEST = frozenset({
        (sqlite3.SQLITE_INSERT, "git_host_change_request_issue_links", None),
        (sqlite3.SQLITE_INSERT, "git_host_change_request_issue_link_commands", None),
    } | {(sqlite3.SQLITE_UPDATE, "git_host_change_request_issue_links", name)
         for name in ("active", "version", "last_actor_id", "db_identity_sha256", "updated_at")})

    CREATE_SPRINT = frozenset({(sqlite3.SQLITE_INSERT, "project_sprints", None),
                               (sqlite3.SQLITE_INSERT, "project_sprint_events", None)})
    EDIT_SPRINT = frozenset({(sqlite3.SQLITE_INSERT, "project_sprint_events", None)} | {
        (sqlite3.SQLITE_UPDATE, "project_sprints", col) for col in ("name", "starts_on", "ends_on", "updated_at")
    })
    TRANSITION_SPRINT = frozenset({(sqlite3.SQLITE_INSERT, "project_sprint_events", None),
                                   (sqlite3.SQLITE_UPDATE, "project_sprints", "state"),
                                   (sqlite3.SQLITE_UPDATE, "project_sprints", "updated_at")})
    ASSIGN_SPRINT = frozenset({(sqlite3.SQLITE_INSERT, "issue_sprint_assignments", None),
                               (sqlite3.SQLITE_UPDATE, "issue_sprint_assignments", "project_sprint_id"),
                               (sqlite3.SQLITE_UPDATE, "issue_sprint_assignments", "updated_at"),
                               (sqlite3.SQLITE_DELETE, "issue_sprint_assignments", None)})
    SET_BOARD_LIMIT = frozenset({(sqlite3.SQLITE_INSERT, "issue_board_limits", None),
                                 (sqlite3.SQLITE_UPDATE, "issue_board_limits", "maximum_issues"),
                                 (sqlite3.SQLITE_UPDATE, "issue_board_limits", "updated_at"),
                                 (sqlite3.SQLITE_DELETE, "issue_board_limits", None)})

    CREATE_QUERY = frozenset({(sqlite3.SQLITE_INSERT, "queries", None), (sqlite3.SQLITE_INSERT, "queries_roles", None)})
    UPDATE_QUERY = frozenset({
        (sqlite3.SQLITE_INSERT, "queries_roles", None), (sqlite3.SQLITE_DELETE, "queries_roles", None),
        (sqlite3.SQLITE_UPDATE, "projects", "default_issue_query_id"),
    } | {(sqlite3.SQLITE_UPDATE, "queries", column) for column in (
        "name", "description", "visibility", "filters", "sort_criteria", "column_names", "group_by",
    )})
    UPDATE_GANTT_QUERY = UPDATE_QUERY | {(sqlite3.SQLITE_UPDATE, "queries", "options")}
    UPDATE_PROJECT_QUERY = UPDATE_GANTT_QUERY - {(sqlite3.SQLITE_UPDATE, "projects", "default_issue_query_id")}
    DELETE_QUERY = frozenset({
        (sqlite3.SQLITE_DELETE, "queries_roles", None), (sqlite3.SQLITE_DELETE, "queries", None),
        (sqlite3.SQLITE_UPDATE, "projects", "default_issue_query_id"),
    })
    UPDATE_JOURNAL = frozenset((sqlite3.SQLITE_UPDATE, "journals", column)
                               for column in ("notes", "private_notes", "updated_on", "updated_by_id"))
    ADD_REACTION = frozenset({(sqlite3.SQLITE_INSERT, "reactions", None)})
    REMOVE_REACTION = frozenset({(sqlite3.SQLITE_DELETE, "reactions", None)})
    ADD_WATCHER = frozenset({(sqlite3.SQLITE_INSERT, "watchers", None)})
    REMOVE_WATCHER = frozenset({(sqlite3.SQLITE_DELETE, "watchers", None)})
    UPLOAD = frozenset({(sqlite3.SQLITE_INSERT, "attachments", None)})
    UPDATE_ATTACHMENT = frozenset((sqlite3.SQLITE_UPDATE, "attachments", column)
                                  for column in ("filename", "content_type", "description"))
    DELETE_ATTACHMENT = frozenset(_REMOVE_FILES | _ISSUE_UPDATES | _WEBHOOK)
    CLEAN_ATTACHMENT = frozenset({(sqlite3.SQLITE_DELETE, "python_attachment_removals", None)})
    DOWNLOAD = frozenset({(sqlite3.SQLITE_UPDATE, "attachments", "downloads")})
    CREATE_ISSUE = frozenset(_ISSUE_TREE | _BIND_UPLOADS | _WEBHOOK | {
        (sqlite3.SQLITE_INSERT, "issues", None), (sqlite3.SQLITE_INSERT, "python_issue_notifications", None),
    })
    COPY_ISSUE = CREATE_ISSUE | {
        (sqlite3.SQLITE_INSERT, "attachments", None), (sqlite3.SQLITE_INSERT, "issue_relations", None),
    }
    UPDATE_ISSUE = frozenset(_ISSUE_TREE | _BIND_UPLOADS | _REMOVE_FILES | _WEBHOOK | {
        (sqlite3.SQLITE_UPDATE, "custom_values", "value"), (sqlite3.SQLITE_DELETE, "custom_values", None),
        (sqlite3.SQLITE_DELETE, "issue_sprint_assignments", None), (sqlite3.SQLITE_DELETE, "issue_relations", None),
        (sqlite3.SQLITE_UPDATE, "time_entries", "project_id"),
    } | {(sqlite3.SQLITE_UPDATE, "git_host_change_request_issue_links", name)
         for name in ("active", "last_move_version", "updated_at")
    } | {(sqlite3.SQLITE_UPDATE, "issues", name) for name in (
        "project_id", "tracker_id", "subject", "description", "status_id", "assigned_to_id", "category_id",
        "fixed_version_id", "estimated_hours", "is_private", "closed_on",
    )})
    MAIL_CREATE = CREATE_ISSUE | UPLOAD
    MAIL_UPDATE = UPLOAD | frozenset(
        grant for grant in UPDATE_ISSUE - _REMOVE_FILES
        if grant[1] not in ("git_host_change_request_issue_links", "time_entries", "issue_relations")
        and grant[2] not in ("project_id", "subject", "description"))
    UPDATE_ISSUE_WITH_TIME = UPDATE_ISSUE | {(sqlite3.SQLITE_INSERT, "time_entries", None)}
    DELETE_ISSUE = frozenset(_ISSUE_TREE | _REMOVE_FILES | _WEBHOOK | {
        (sqlite3.SQLITE_UPDATE, "time_entries", "issue_id"), (sqlite3.SQLITE_UPDATE, "time_entries", "project_id"),
    } | {(sqlite3.SQLITE_DELETE, table, None) for table in (
        "issues", "issue_relations", "time_entries", "journal_details", "journals", "custom_values", "watchers",
        "changesets_issues", "reactions", "issue_sprint_assignments", "git_host_change_request_issue_links",
    )})
    DELIVER_ISSUE_UPDATES = frozenset((sqlite3.SQLITE_UPDATE, "python_issue_updates", column)
                                      for column in ("state", "sent_on"))
    DELIVER_ISSUES = frozenset((sqlite3.SQLITE_UPDATE, "python_issue_notifications", column)
                               for column in ("state", "sent_on"))
    CREATE_FILES = frozenset(_BIND_UPLOADS | {(sqlite3.SQLITE_INSERT, "python_file_notifications", None)})
    UPLOAD_FILES = CREATE_FILES | UPLOAD
    REMOVE_FILE = frozenset(_REMOVE_FILES)
    DELIVER_FILES = frozenset((sqlite3.SQLITE_UPDATE, "python_file_notifications", column)
                              for column in ("state", "sent_on"))
    DELIVER_CONTENT = frozenset((sqlite3.SQLITE_UPDATE, "python_content_notifications", column)
                               for column in ("state", "sent_on"))
    CREATE_BOARD = frozenset(_BOARD_ORDER | {(sqlite3.SQLITE_INSERT, "boards", None)})
    UPDATE_BOARD = frozenset(_BOARD_ORDER | {(sqlite3.SQLITE_UPDATE, "boards", column)
                                            for column in ("name", "description", "parent_id")})
    FOLLOW_FORUM = frozenset({(sqlite3.SQLITE_INSERT, "watchers", None), (sqlite3.SQLITE_DELETE, "watchers", None)})
    CREATE_MESSAGE = UPLOAD | _BIND_UPLOADS | _BOARD_COUNTERS | _TOPIC_COUNTERS | {
        (sqlite3.SQLITE_INSERT, table, None) for table in ("messages", "watchers", "python_forum_notifications")
    }
    UPDATE_MESSAGE = UPLOAD | _BIND_UPLOADS | _BOARD_COUNTERS | {
        (sqlite3.SQLITE_UPDATE, "messages", column)
        for column in ("subject", "content", "board_id", "sticky", "locked", "updated_on")
    }
    DELETE_MESSAGE = _REMOVE_FILES | _BOARD_COUNTERS | _TOPIC_COUNTERS | {
        (sqlite3.SQLITE_DELETE, table, None) for table in ("messages", "watchers", "reactions")
    }
    DELETE_BOARD = DELETE_MESSAGE | _BOARD_ORDER | {
        (sqlite3.SQLITE_DELETE, "boards", None), (sqlite3.SQLITE_UPDATE, "boards", "parent_id")
    }
    DELIVER_FORUM = frozenset((sqlite3.SQLITE_UPDATE, "python_forum_notifications", column)
                              for column in ("state", "sent_on"))
    ADD_DOCUMENT_ATTACHMENTS = frozenset(_BIND_UPLOADS | _CONTENT_NOTICE)
    CREATE_NEWS_COMMENT = frozenset(_CONTENT_NOTICE | {
        (sqlite3.SQLITE_INSERT, "comments", None), (sqlite3.SQLITE_UPDATE, "news", "comments_count"),
    })
    DELETE_NEWS_COMMENT = frozenset({
        (sqlite3.SQLITE_DELETE, "comments", None), (sqlite3.SQLITE_DELETE, "reactions", None),
        (sqlite3.SQLITE_UPDATE, "news", "comments_count"),
    })
    DELIVER_WEBHOOK = frozenset((sqlite3.SQLITE_UPDATE, "python_webhook_deliveries", column)
                                for column in ("state", "finished_at"))
    ADD_WIKI_ATTACHMENTS = frozenset(_BIND_UPLOADS)
    UPLOAD_WIKI = ADD_WIKI_ATTACHMENTS | UPLOAD
    RENAME_WIKI = frozenset(_REMOVE_FILES | _WEBHOOK | {
        (sqlite3.SQLITE_INSERT, "wiki_redirects", None),
        (sqlite3.SQLITE_UPDATE, "wiki_pages", "parent_id"),
        (sqlite3.SQLITE_UPDATE, "wiki_pages", "title"),
        (sqlite3.SQLITE_UPDATE, "wiki_pages", "wiki_id"),
        (sqlite3.SQLITE_UPDATE, "wiki_redirects", "redirects_to_wiki_id"),
        (sqlite3.SQLITE_UPDATE, "wikis", "start_page"),
        (sqlite3.SQLITE_UPDATE, "wiki_redirects", "redirects_to"),
        (sqlite3.SQLITE_DELETE, "wiki_redirects", None),
    })
    SAVE_WIKI = RENAME_WIKI | ADD_WIKI_ATTACHMENTS | _WIKI_CONTENT_UPDATES | {
        (sqlite3.SQLITE_INSERT, table, None) for table in
        ("wiki_pages", "wiki_contents", "wiki_content_versions", "python_wiki_notifications")
    }
    DELETE_WIKI = frozenset(_REMOVE_FILES | _WEBHOOK | {
        (sqlite3.SQLITE_DELETE, table, None) for table in
        ("wiki_pages", "wiki_contents", "wiki_content_versions", "wiki_redirects", "watchers")
    } | {(sqlite3.SQLITE_UPDATE, "wiki_pages", "parent_id")})
    DELETE_WIKI_REVISION = DELETE_WIKI | _WIKI_CONTENT_UPDATES
    PROTECT_WIKI = frozenset(_WEBHOOK | {(sqlite3.SQLITE_UPDATE, "wiki_pages", "protected")})
    DELIVER_WIKI = frozenset((sqlite3.SQLITE_UPDATE, "python_wiki_notifications", column)
                             for column in ("state", "sent_on"))
    CREATE_NEWS = frozenset(_BIND_UPLOADS | _CONTENT_NOTICE | _WEBHOOK | {
        (sqlite3.SQLITE_INSERT, "news", None), (sqlite3.SQLITE_INSERT, "watchers", None),
    })
    UPDATE_NEWS = frozenset(_BIND_UPLOADS | _WEBHOOK | {
        (sqlite3.SQLITE_UPDATE, "news", column) for column in ("title", "summary", "description")
    })
    UPLOAD_NEWS = UPDATE_NEWS | UPLOAD
    UPLOAD_DOCUMENT = ADD_DOCUMENT_ATTACHMENTS | UPLOAD
    DELETE_NEWS = _REMOVE_FILES | _WEBHOOK | {
        (sqlite3.SQLITE_DELETE, table, None) for table in ("news", "watchers", "comments", "reactions")
    }
    CREATE_DOCUMENT = frozenset(_BIND_UPLOADS | _CONTENT_NOTICE | {
        (sqlite3.SQLITE_INSERT, "documents", None), (sqlite3.SQLITE_INSERT, "custom_values", None),
    })
    UPDATE_DOCUMENT = frozenset(_BIND_UPLOADS | {
        (sqlite3.SQLITE_UPDATE, "documents", column) for column in ("category_id", "title", "description")
    } | {
        (sqlite3.SQLITE_INSERT, "custom_values", None), (sqlite3.SQLITE_UPDATE, "custom_values", "value"),
        (sqlite3.SQLITE_DELETE, "custom_values", None),
    })
    DELETE_DOCUMENT = _REMOVE_FILES | {
        (sqlite3.SQLITE_DELETE, table, None) for table in ("documents", "custom_values")
    }
    CREATE_PROJECT = frozenset(_PROJECT_ADD | {(sqlite3.SQLITE_INSERT, "projects", None)})
    COPY_PROJECT = CREATE_PROJECT | _WEBHOOK | _CONTENT_NOTICE | {
        (sqlite3.SQLITE_INSERT, table, None) for table in (
            "wiki_pages", "wiki_contents", "wiki_content_versions", "versions", "issue_categories",
            "issues", "issue_relations", "watchers", "queries", "queries_roles", "boards", "documents",
            "attachments", "python_issue_notifications", "python_wiki_notifications")
    } | {(sqlite3.SQLITE_UPDATE, "issues", column) for column in (
        "root_id", "lft", "rgt", "priority_id", "start_date", "due_date", "done_ratio", "updated_on", "lock_version",
    )} | {
        (sqlite3.SQLITE_UPDATE, "members", "mail_notification"),
        (sqlite3.SQLITE_UPDATE, "wiki_pages", "parent_id"),
        (sqlite3.SQLITE_UPDATE, "wikis", "start_page"),
        (sqlite3.SQLITE_UPDATE, "wikis", "status"),
        (sqlite3.SQLITE_UPDATE, "boards", "parent_id"),
        (sqlite3.SQLITE_UPDATE, "projects", "default_issue_query_id"),
    }
    UPDATE_PROJECT = frozenset(_PROJECT_ADD | _PROJECT_REMOVE | _REMOVE_GRANTS | _ISSUE_UPDATES | _WEBHOOK | {
        (sqlite3.SQLITE_UPDATE, "projects", column) for column in
        ("name", "description", "homepage", "parent_id", "is_public", "inherit_members",
         "default_version_id", "default_issue_query_id", "updated_on")
    } | {
        (sqlite3.SQLITE_UPDATE, "custom_values", "value"),
        (sqlite3.SQLITE_UPDATE, "issues", "fixed_version_id"),
        (sqlite3.SQLITE_UPDATE, "issues", "updated_on"),
        (sqlite3.SQLITE_UPDATE, "issues", "lock_version"),
    })
    PROJECT_STATUS = frozenset({
        (sqlite3.SQLITE_INSERT, "custom_values", None),
        (sqlite3.SQLITE_UPDATE, "projects", "status"),
        (sqlite3.SQLITE_UPDATE, "projects", "updated_on"),
    })
    SCHEDULE_PROJECT = frozenset({
        (sqlite3.SQLITE_UPDATE, "projects", "status"),
        (sqlite3.SQLITE_INSERT, "python_project_deletions", None),
    })
    DELETE_PROJECT = frozenset(_TREE | _REMOVE_FILES | DELIVER_WEBHOOK | {
        (sqlite3.SQLITE_DELETE, table, None) for table in ("projects", *DIRECT, *INDIRECT)
    } | {
        (sqlite3.SQLITE_UPDATE, "issues", "fixed_version_id"),
        (sqlite3.SQLITE_UPDATE, "issues", "lock_version"),
        (sqlite3.SQLITE_UPDATE, "projects", "default_version_id"),
        (sqlite3.SQLITE_INSERT, "python_project_notifications", None),
        (sqlite3.SQLITE_UPDATE, "python_project_deletions", "completed_on"),
        (sqlite3.SQLITE_UPDATE, "python_project_deletions", "outcome"),
    })
    DELIVER_PROJECT = frozenset({
        (sqlite3.SQLITE_UPDATE, "python_project_notifications", "state"),
        (sqlite3.SQLITE_UPDATE, "python_project_notifications", "sent_on"),
    })
    CREATE_FIELD = frozenset(_FIELD_ORDER | {
        (sqlite3.SQLITE_INSERT, table, None) for table in (*_FIELD_LINKS, "custom_fields", "custom_field_enumerations")
    })
    UPDATE_FIELD = frozenset(_FIELD_ORDER | {
        (sqlite3.SQLITE_UPDATE, "custom_fields", name) for name in (
            "name", "description", "possible_values", "min_length", "max_length", "is_required", "is_filter",
            "is_for_all", "searchable", "default_value", "editable", "visible", "multiple", "format_store")
    } | {
        (action, table, None) for table in _FIELD_LINKS for action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_DELETE)
    } | {(sqlite3.SQLITE_DELETE, "custom_values", None)})
    DELETE_FIELD = frozenset(_FIELD_ORDER | {
        (sqlite3.SQLITE_DELETE, table, None) for table in (
            *_FIELD_LINKS, "custom_fields", "custom_field_enumerations", "custom_values", "workflows")
    })
    CREATE_FIELD_CHOICE = frozenset({(sqlite3.SQLITE_INSERT, "custom_field_enumerations", None)})
    UPDATE_FIELD_CHOICES = frozenset({
        (sqlite3.SQLITE_UPDATE, "custom_field_enumerations", column) for column in ("name", "position", "active")
    })
    DELETE_FIELD_CHOICE = frozenset({
        (sqlite3.SQLITE_DELETE, "custom_field_enumerations", None),
        (sqlite3.SQLITE_UPDATE, "custom_values", "value"),
        (sqlite3.SQLITE_UPDATE, "custom_fields", "default_value"),
    })
    CREATE_ENUMERATION = frozenset(_ENUM_ORDER | {
        (sqlite3.SQLITE_INSERT, "enumerations", None), (sqlite3.SQLITE_INSERT, "custom_values", None),
    })
    UPDATE_ENUMERATION = frozenset(_ENUM_ORDER | _ENUM_VALUES | {
        (sqlite3.SQLITE_UPDATE, "enumerations", column) for column in ("name", "active")
    })
    DELETE_ENUMERATION = frozenset(_REMOVE_FILES | _ENUM_ORDER | {
        (sqlite3.SQLITE_DELETE, "enumerations", None), (sqlite3.SQLITE_DELETE, "custom_values", None),
        (sqlite3.SQLITE_UPDATE, "issues", "priority_id"), (sqlite3.SQLITE_UPDATE, "issues", "lock_version"),
        (sqlite3.SQLITE_UPDATE, "documents", "category_id"), (sqlite3.SQLITE_UPDATE, "time_entries", "activity_id"),
        (sqlite3.SQLITE_UPDATE, "roles", "default_time_entry_activity_id"),
    })
    UPDATE_ACTIVITIES = frozenset(_ENUM_VALUES | {
        (sqlite3.SQLITE_INSERT, "enumerations", None), (sqlite3.SQLITE_UPDATE, "enumerations", "active"),
        (sqlite3.SQLITE_UPDATE, "time_entries", "activity_id"),
    })
    RESET_ACTIVITIES = frozenset(_REMOVE_FILES | {
        (sqlite3.SQLITE_DELETE, "enumerations", None), (sqlite3.SQLITE_DELETE, "custom_values", None),
        (sqlite3.SQLITE_UPDATE, "time_entries", "activity_id"),
    })
    EDIT_WORKFLOWS = frozenset({
        (sqlite3.SQLITE_INSERT, "workflows", None), (sqlite3.SQLITE_DELETE, "workflows", None),
    })
    CREATE_TRACKER = frozenset({
        (sqlite3.SQLITE_INSERT, table, None) for table in (
            "trackers", "workflows", "projects_trackers", "custom_fields_trackers")
    } | {(sqlite3.SQLITE_UPDATE, "trackers", "position")})
    EDIT_TRACKER_FIELDS = frozenset({
        (sqlite3.SQLITE_UPDATE, "trackers", "fields_bits"),
        (sqlite3.SQLITE_INSERT, "custom_fields_trackers", None),
        (sqlite3.SQLITE_DELETE, "custom_fields_trackers", None),
    })
    UPDATE_TRACKER = EDIT_TRACKER_FIELDS | {
        (sqlite3.SQLITE_UPDATE, "trackers", column) for column in (
            "position", "name", "description", "default_status_id", "is_in_roadmap", "private_by_default")
    } | {
        (sqlite3.SQLITE_INSERT, "projects_trackers", None), (sqlite3.SQLITE_DELETE, "projects_trackers", None),
    }
    DELETE_TRACKER = frozenset({
        (sqlite3.SQLITE_DELETE, table, None) for table in (
            "trackers", "workflows", "projects_trackers", "custom_fields_trackers")
    } | {(sqlite3.SQLITE_UPDATE, "trackers", "position")})
    CREATE_ISSUE_STATUS = frozenset({
        (sqlite3.SQLITE_INSERT, "issue_statuses", None), (sqlite3.SQLITE_UPDATE, "issue_statuses", "position"),
    })
    UPDATE_ISSUE_STATUS = frozenset({
        (sqlite3.SQLITE_UPDATE, "issue_statuses", column)
        for column in ("position", "name", "description", "is_closed", "default_done_ratio")
    } | {(sqlite3.SQLITE_UPDATE, "issues", "closed_on")})
    DELETE_ISSUE_STATUS = frozenset({
        (sqlite3.SQLITE_DELETE, "issue_statuses", None), (sqlite3.SQLITE_UPDATE, "issue_statuses", "position"),
        (sqlite3.SQLITE_DELETE, "workflows", None),
    })
    APPLY_DONE_RATIOS = frozenset({
        (sqlite3.SQLITE_UPDATE, "issues", "done_ratio"), (sqlite3.SQLITE_UPDATE, "issues", "lock_version"),
    })
    CREATE_ROLE = frozenset({
        (sqlite3.SQLITE_INSERT, table, None) for table in ("roles", "roles_managed_roles", "workflows")
    } | {(sqlite3.SQLITE_UPDATE, "roles", "position")})
    UPDATE_ROLE = frozenset({
        (sqlite3.SQLITE_UPDATE, "roles", column) for column in (
            "name", "position", "assignable", "permissions", "settings", "issues_visibility", "users_visibility",
            "time_entries_visibility", "all_roles_managed", "default_time_entry_activity_id")
    } | {
        (sqlite3.SQLITE_INSERT, "roles_managed_roles", None),
        (sqlite3.SQLITE_DELETE, "roles_managed_roles", None),
    })
    UPDATE_PERMISSIONS = frozenset({(sqlite3.SQLITE_UPDATE, "roles", "permissions")})
    DELETE_ROLE = frozenset({
        (sqlite3.SQLITE_DELETE, table, None) for table in (
            "roles", "roles_managed_roles", "workflows", "custom_fields_roles", "queries_roles")
    } | {(sqlite3.SQLITE_UPDATE, "roles", "position")})
    CREATE_MEMBERSHIP = frozenset(_ADD_GRANTS)
    UPDATE_MEMBERSHIP = frozenset(_ADD_GRANTS | _REMOVE_GRANTS)
    DELETE_MEMBERSHIP = frozenset(_REMOVE_GRANTS)
    ADD_GROUP_USERS = frozenset(_ADD_GROUP_USERS)
    REMOVE_GROUP_USERS = frozenset(_REMOVE_GROUP_USERS)
    LOCK_USER = frozenset(_LOCK_USER)
    DELETE_USER = frozenset(_REMOVE_GROUP_USERS | _REMOVE_FILES | {
        (sqlite3.SQLITE_DELETE, table, None) for table in (*USER_DEPENDENTS, "users", "custom_values",
            "oauth_access_grants", "oauth_access_tokens", "projects_webhooks", "queries")
    } | {
        (sqlite3.SQLITE_UPDATE, table, column) for table, column in USER_HISTORY
    } | {
        (sqlite3.SQLITE_UPDATE, "changesets", "user_id"),
        (sqlite3.SQLITE_UPDATE, "issues", "assigned_to_id"),
        (sqlite3.SQLITE_UPDATE, "journal_details", "old_value"),
        (sqlite3.SQLITE_UPDATE, "journal_details", "value"),
        (sqlite3.SQLITE_UPDATE, "project_sprint_events", "actor_id"),
        (sqlite3.SQLITE_UPDATE, "imports", "settings"),
        (sqlite3.SQLITE_UPDATE, "imports", "finished"),
        (sqlite3.SQLITE_UPDATE, "imports", "updated_at"),
        (sqlite3.SQLITE_INSERT, "python_user_notifications", None),
    })
    BROWSER_SELF_DELETE = DELETE_USER | {(sqlite3.SQLITE_UPDATE, "users", "twofa_totp_last_used_at")}
    CREATE_USER = frozenset((sqlite3.SQLITE_INSERT, table, None) for table in (
        "users", "user_preferences", "email_addresses", "custom_values", "python_user_notifications"))
    UPDATE_USER = frozenset(_ADD_GROUP_USERS | _REMOVE_GROUP_USERS | {
        (sqlite3.SQLITE_UPDATE, "users", column) for column in (
            "login", "firstname", "lastname", "language", "status", "admin", "auth_source_id", "mail_notification",
            "must_change_passwd", "salt", "hashed_password", "passwd_changed_on", "updated_on")
    } | {
        (sqlite3.SQLITE_UPDATE, "members", "mail_notification"),
        (sqlite3.SQLITE_INSERT, "user_preferences", None),
        (sqlite3.SQLITE_UPDATE, "user_preferences", "hide_mail"),
        (sqlite3.SQLITE_UPDATE, "user_preferences", "time_zone"),
        (sqlite3.SQLITE_INSERT, "email_addresses", None),
        (sqlite3.SQLITE_UPDATE, "email_addresses", "address"),
        (sqlite3.SQLITE_UPDATE, "email_addresses", "updated_on"),
        (sqlite3.SQLITE_INSERT, "custom_values", None),
        (sqlite3.SQLITE_UPDATE, "custom_values", "value"),
        (sqlite3.SQLITE_DELETE, "custom_values", None),
        (sqlite3.SQLITE_DELETE, "tokens", None),
        (sqlite3.SQLITE_INSERT, "python_user_notifications", None),
    })
    SAVE_PROJECT_PREFERENCES = frozenset({
        (sqlite3.SQLITE_INSERT, "user_preferences", None),
        (sqlite3.SQLITE_UPDATE, "user_preferences", "others"),
    })
    UPDATE_PERSONAL_ACCOUNT = SAVE_PROJECT_PREFERENCES | {
        (sqlite3.SQLITE_UPDATE, "users", column)
        for column in ("firstname", "lastname", "language", "mail_notification", "updated_on")
    } | {
        (sqlite3.SQLITE_UPDATE, "user_preferences", "time_zone"),
        (sqlite3.SQLITE_UPDATE, "user_preferences", "hide_mail"),
        (sqlite3.SQLITE_UPDATE, "members", "mail_notification"),
    }
    UPDATE_PERSONAL_EMAIL = UPDATE_PERSONAL_ACCOUNT | {
        (sqlite3.SQLITE_UPDATE, "email_addresses", "address"),
        (sqlite3.SQLITE_UPDATE, "email_addresses", "updated_on"),
        (sqlite3.SQLITE_DELETE, "tokens", None),
        (sqlite3.SQLITE_INSERT, "python_user_notifications", None),
    }
    UPDATE_PERSONAL_FIELDS = UPDATE_PERSONAL_ACCOUNT | {
        (sqlite3.SQLITE_INSERT, "custom_values", None),
        (sqlite3.SQLITE_UPDATE, "custom_values", "value"),
        (sqlite3.SQLITE_DELETE, "custom_values", None),
    }
    UPDATE_PERSONAL_EMAIL_FIELDS = UPDATE_PERSONAL_EMAIL | UPDATE_PERSONAL_FIELDS
    BROWSER_SESSION = frozenset({
        (sqlite3.SQLITE_UPDATE, "tokens", "updated_on"),
    })
    BROWSER_CREATE_REPOSITORY = BROWSER_SESSION | SYS_REGISTER | {
        (sqlite3.SQLITE_UPDATE, "repositories", "is_default"),
    }
    BROWSER_DELETE_REPOSITORY = BROWSER_SESSION | {
        (sqlite3.SQLITE_DELETE, table, None)
        for table in ("changes", "changeset_parents", "changesets_issues", "changesets", "repositories")
    }
    BROWSER_REPOSITORY = BROWSER_SESSION | {
        (sqlite3.SQLITE_UPDATE, "repositories", "identifier"),
        (sqlite3.SQLITE_UPDATE, "repositories", "is_default"),
    }
    BROWSER_COMMITTERS = BROWSER_SESSION | {(sqlite3.SQLITE_UPDATE, "changesets", "user_id")}
    BROWSER_GENERAL_SETTINGS = BROWSER_SESSION | {
        (sqlite3.SQLITE_INSERT, "settings", None),
        (sqlite3.SQLITE_UPDATE, "settings", "value"),
        (sqlite3.SQLITE_UPDATE, "settings", "updated_on"),
    }
    BROWSER_SECURITY_SETTINGS = BROWSER_GENERAL_SETTINGS | {
        (sqlite3.SQLITE_INSERT, "python_user_notifications", None),
    }
    BROWSER_DISABLE_TWOFA = BROWSER_SECURITY_SETTINGS | {
        (sqlite3.SQLITE_DELETE, "tokens", None),
        *((sqlite3.SQLITE_UPDATE, "users", column)
          for column in ("twofa_totp_key", "twofa_totp_last_used_at", "twofa_scheme", "updated_on")),
    }
    BROWSER_TOKENS = BROWSER_SESSION | {
        (sqlite3.SQLITE_INSERT, "tokens", None),
        (sqlite3.SQLITE_DELETE, "tokens", None),
    }
    BROWSER_KEYS = BROWSER_TOKENS | {(sqlite3.SQLITE_UPDATE, "tokens", "value")}
    BROWSER_LOGIN = BROWSER_TOKENS | {(sqlite3.SQLITE_UPDATE, "users", "last_login_on")}
    BROWSER_TWOFA = BROWSER_LOGIN | {
        (sqlite3.SQLITE_UPDATE, "users", "twofa_totp_last_used_at"),
        (sqlite3.SQLITE_INSERT, "python_user_notifications", None),
    }
    BROWSER_PAIRING = BROWSER_TWOFA | BROWSER_KEYS | {
        (sqlite3.SQLITE_UPDATE, "users", column)
        for column in ("twofa_totp_key", "twofa_scheme", "updated_on")
    }
    BROWSER_REGISTER = CREATE_USER | BROWSER_LOGIN
    BROWSER_ACTIVATE = BROWSER_SESSION | {
        (sqlite3.SQLITE_DELETE, "tokens", None),
        (sqlite3.SQLITE_UPDATE, "users", "status"),
        (sqlite3.SQLITE_UPDATE, "users", "updated_on"),
    }
    BROWSER_SEND_LINK = BROWSER_TOKENS | {(sqlite3.SQLITE_INSERT, "python_user_notifications", None)}
    BROWSER_ACCOUNT = BROWSER_TOKENS | UPDATE_PERSONAL_EMAIL_FIELDS
    BROWSER_DASHBOARD = BROWSER_SESSION | SAVE_PROJECT_PREFERENCES
    BROWSER_PASSWORD = BROWSER_TOKENS | {
        (sqlite3.SQLITE_UPDATE, "users", column)
        for column in ("hashed_password", "salt", "must_change_passwd", "passwd_changed_on", "updated_on")
    } | {(sqlite3.SQLITE_INSERT, "python_user_notifications", None)}
    ADD_EMAIL = frozenset({
        (sqlite3.SQLITE_INSERT, "email_addresses", None),
        (sqlite3.SQLITE_INSERT, "python_user_notifications", None),
    })
    TOGGLE_EMAIL = frozenset({
        (sqlite3.SQLITE_UPDATE, "email_addresses", "notify"),
        (sqlite3.SQLITE_UPDATE, "email_addresses", "updated_on"),
        (sqlite3.SQLITE_INSERT, "python_user_notifications", None),
    })
    DELETE_EMAIL = frozenset({
        (sqlite3.SQLITE_DELETE, "email_addresses", None),
        (sqlite3.SQLITE_DELETE, "tokens", None),
        (sqlite3.SQLITE_INSERT, "python_user_notifications", None),
    })
    BROWSER_ADD_EMAIL = BROWSER_SESSION | ADD_EMAIL
    BROWSER_TOGGLE_EMAIL = BROWSER_SESSION | TOGGLE_EMAIL
    BROWSER_DELETE_EMAIL = BROWSER_TOKENS | DELETE_EMAIL
    CREATE_USER_FORM = CREATE_USER | {(sqlite3.SQLITE_UPDATE, "user_preferences", "others")}
    UPDATE_USER_FORM = UPDATE_USER | {(sqlite3.SQLITE_UPDATE, "user_preferences", "others")}
    CREATE_GROUP = frozenset({
        (sqlite3.SQLITE_INSERT, "users", None),
        (sqlite3.SQLITE_INSERT, "groups_users", None),
        (sqlite3.SQLITE_INSERT, "custom_values", None),
    })
    UPDATE_GROUP = frozenset(_ADD_GROUP_USERS | _REMOVE_GROUP_USERS | {
        (sqlite3.SQLITE_UPDATE, "users", "lastname"),
        (sqlite3.SQLITE_UPDATE, "users", "twofa_required"),
        (sqlite3.SQLITE_UPDATE, "users", "updated_on"),
        (sqlite3.SQLITE_INSERT, "custom_values", None),
        (sqlite3.SQLITE_UPDATE, "custom_values", "value"),
        (sqlite3.SQLITE_DELETE, "custom_values", None),
    })
    DELETE_GROUP = frozenset(_REMOVE_FILES | _REMOVE_GROUP_USERS | {
        (sqlite3.SQLITE_DELETE, "users", None),
        (sqlite3.SQLITE_DELETE, "watchers", None),
        (sqlite3.SQLITE_UPDATE, "issues", "assigned_to_id"),
        (sqlite3.SQLITE_DELETE, "custom_values", None),
    })
    CREATE_CATEGORY = frozenset({(sqlite3.SQLITE_INSERT, "issue_categories", None)})
    UPDATE_CATEGORY = frozenset({
        (sqlite3.SQLITE_UPDATE, "issue_categories", "name"),
        (sqlite3.SQLITE_UPDATE, "issue_categories", "assigned_to_id"),
    })
    DELETE_CATEGORY = frozenset({
        (sqlite3.SQLITE_UPDATE, "issues", "category_id"),
        (sqlite3.SQLITE_UPDATE, "issues", "lock_version"),
        (sqlite3.SQLITE_DELETE, "issue_categories", None),
    })
    CREATE_RELATION = frozenset(_ISSUE_UPDATES | _WEBHOOK | {
        (sqlite3.SQLITE_INSERT, "issue_relations", None),
        (sqlite3.SQLITE_INSERT, "custom_values", None),
        (sqlite3.SQLITE_UPDATE, "issues", "start_date"),
        (sqlite3.SQLITE_UPDATE, "issues", "due_date"),
        (sqlite3.SQLITE_UPDATE, "issues", "lock_version"),
        (sqlite3.SQLITE_UPDATE, "issues", "updated_on"),
    })
    DELETE_RELATION = frozenset(_ISSUE_UPDATES | {(sqlite3.SQLITE_DELETE, "issue_relations", None)})
    CREATE_TIME_ENTRY = frozenset(_WEBHOOK | {
        (sqlite3.SQLITE_INSERT, "time_entries", None),
        (sqlite3.SQLITE_INSERT, "custom_values", None),
    })
    STAGE_IMPORT = frozenset({(sqlite3.SQLITE_INSERT, "imports", None)} | {
        (sqlite3.SQLITE_UPDATE, "imports", column) for column in ("settings", "finished", "total_items", "updated_at")
    })
    RUN_TIME_IMPORT = CREATE_TIME_ENTRY | STAGE_IMPORT | {(sqlite3.SQLITE_INSERT, "import_items", None)}
    RUN_USER_IMPORT = STAGE_IMPORT | {
        (sqlite3.SQLITE_INSERT, table, None) for table in (
            "users", "email_addresses", "custom_values", "import_items", "python_user_notifications")
    }
    DELIVER_USERS = frozenset((sqlite3.SQLITE_UPDATE, "python_user_notifications", column)
                              for column in ("state", "sent_on"))
    RUN_ISSUE_IMPORT = STAGE_IMPORT | _ISSUE_TREE | _WEBHOOK | {
        (sqlite3.SQLITE_INSERT, table, None) for table in (
            "issues", "import_items", "issue_relations", "issue_categories", "versions", "python_issue_notifications")
    }
    UPDATE_TIME_ENTRY = frozenset(_WEBHOOK | {
        (sqlite3.SQLITE_UPDATE, "time_entries", column) for column in
        ("project_id", "issue_id", "user_id", "activity_id", "hours", "comments",
         "spent_on", "tyear", "tmonth", "tweek", "updated_on")
    } | {
        (sqlite3.SQLITE_INSERT, "custom_values", None),
        (sqlite3.SQLITE_UPDATE, "custom_values", "value"),
        (sqlite3.SQLITE_DELETE, "custom_values", None),
    })
    CREATE_TIME_ENTRY_WITH_FILES = CREATE_TIME_ENTRY | _BIND_FIELD_FILES
    UPDATE_TIME_ENTRY_WITH_FILES = UPDATE_TIME_ENTRY | _BIND_FIELD_FILES | _REMOVE_FILES
    CREATE_TIME_ENTRY_UPLOAD = CREATE_TIME_ENTRY_WITH_FILES | UPLOAD
    UPDATE_TIME_ENTRY_UPLOAD = UPDATE_TIME_ENTRY_WITH_FILES | UPLOAD
    DELETE_TIME_ENTRY = frozenset(_REMOVE_FILES | _WEBHOOK | {
        (sqlite3.SQLITE_DELETE, "time_entries", None),
        (sqlite3.SQLITE_DELETE, "custom_values", None),
    })
    CREATE_VERSION = frozenset(_WEBHOOK | {
        (sqlite3.SQLITE_INSERT, "versions", None),
        (sqlite3.SQLITE_INSERT, "custom_values", None),
        (sqlite3.SQLITE_UPDATE, "projects", "default_version_id"),
    })
    UPDATE_VERSION = frozenset({
        (sqlite3.SQLITE_UPDATE, "versions", column) for column in
        ("name", "description", "status", "sharing", "wiki_page_title", "effective_date", "updated_on")
    } | {
        (sqlite3.SQLITE_UPDATE, "projects", "default_version_id"),
        (sqlite3.SQLITE_INSERT, "custom_values", None),
        (sqlite3.SQLITE_UPDATE, "custom_values", "value"),
        (sqlite3.SQLITE_DELETE, "custom_values", None),
        (sqlite3.SQLITE_UPDATE, "issues", "fixed_version_id"),
        (sqlite3.SQLITE_UPDATE, "issues", "lock_version"),
        (sqlite3.SQLITE_UPDATE, "issues", "updated_on"),
    } | _ISSUE_UPDATES | _WEBHOOK)
    CLOSE_VERSIONS = frozenset(_WEBHOOK | {
        (sqlite3.SQLITE_UPDATE, "versions", "status"),
        (sqlite3.SQLITE_UPDATE, "versions", "updated_on"),
    })
    DELETE_VERSION = frozenset(_REMOVE_FILES | _WEBHOOK | {
        (sqlite3.SQLITE_UPDATE, "projects", "default_version_id"),
        (sqlite3.SQLITE_DELETE, "versions", None),
        (sqlite3.SQLITE_DELETE, "custom_values", None),
    })


def _authorize(action: int, table: str, column: str, database: str, source: str | None, *,
               record_token_use: bool, operation: WriteOperation | None) -> int:
    # The Rails immutability guard compares OLD and NEW before permitting a status update.
    if (source == "git_host_app_immutable" and operation in (
            WriteOperation.UPDATE_GIT_APPLICATION, WriteOperation.IMPORT_GIT_APPLICATION,
            WriteOperation.REOPEN_GIT_APPLICATION)
            and (action == sqlite3.SQLITE_SELECT or (action == sqlite3.SQLITE_READ
                 and database == "main" and table == "git_host_push_head_applications"))):
        return sqlite3.SQLITE_OK
    if source is None and (
        action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_TRANSACTION)
        or (action == sqlite3.SQLITE_SAVEPOINT and table in ("BEGIN", "ROLLBACK", "RELEASE") and (
            (operation is WriteOperation.RUN_ISSUE_IMPORT and column == "issue_row")
            or (operation is WriteOperation.DELETE_PROJECT and column == "project_removal")
        ))
        or (record_token_use and action == sqlite3.SQLITE_UPDATE
            and (database, table, column) == ("main", "tokens", "updated_on"))
        or (operation is not None and database == "main" and (action, table, column) in operation.value)
    ):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


@contextmanager
def _snapshot(path: Path | ServerDatabase, *, anonymous: bool, record_token_use: bool,
              operation: WriteOperation | None = None, delivery: bool = False,
              local: bool = False, git_worker: str | None = None,
              project_worker: bool = False, incoming: bool = False) -> Iterator[sqlite3.Connection]:
    worker = git_worker is not None
    check_incoming(incoming, operation, mixed=worker or local or anonymous or delivery or record_token_use or project_worker)
    if operation is WriteOperation.SYS_APPLY and git_worker != "sys_apply":
        raise ValueError("Commit effects require a trusted repository service")
    if operation in (WriteOperation.SYS_REGISTER, WriteOperation.SYS_FETCH) and git_worker != "sys":
        raise ValueError("Repository management requires a private service")
    if not local and operation in (WriteOperation.BROWSER_GENERAL_SETTINGS, WriteOperation.BROWSER_SECURITY_SETTINGS,
                                   WriteOperation.BROWSER_DISABLE_TWOFA, WriteOperation.BROWSER_REPOSITORY,
                                   WriteOperation.BROWSER_COMMITTERS, WriteOperation.BROWSER_CREATE_REPOSITORY,
                                   WriteOperation.BROWSER_DELETE_REPOSITORY):
        raise ValueError("These settings require a local browser")
    if project_worker and (worker or local or anonymous or delivery or record_token_use or operation not in (
            WriteOperation.SCHEDULE_PROJECT, WriteOperation.DELETE_PROJECT, WriteOperation.DELIVER_PROJECT)):
        raise ValueError("Unsupported local project worker operation")
    if worker:
        check_git_worker(git_worker, operation, mixed=local or anonymous or delivery or record_token_use)
    if any(entry.name != "README" or not entry.is_file() for entry in PLUGIN_DIR.iterdir()):
        raise ValueError("Plugins require the Rails runtime")
    if isinstance(path, ServerDatabase):
        if delivery and (local or record_token_use or operation not in (None, WriteOperation.RECEIVE_GIT_DELIVERY)):
            raise ValueError("Unsupported server delivery operation")
        browser = local and operation not in (WriteOperation.CLEAN_ATTACHMENT, WriteOperation.DELIVER_USERS)
        with server_snapshot(path, record_token_use, operation, browser=browser, git_worker=git_worker,
                             incoming=incoming) as db:
            _plugin_guard(db)
            if not delivery and not local and not worker and not project_worker and not incoming:
                _api_access(db, anonymous=anonymous)
            if (worker and operation is not None or operation in (
                    WriteOperation.CREATE_GIT_CONNECTION, WriteOperation.DELETE_GIT_CONNECTION,
                    WriteOperation.RECEIVE_GIT_DELIVERY, WriteOperation.LINK_GIT_REQUEST)):
                check_git_constraints(db, deleting=operation is WriteOperation.DELETE_GIT_CONNECTION, expected=GIT_DELETE_KEYS)
            yield db
        return
    if not _file_guard.acquire(timeout=READ_SECONDS):
        raise ValueError("Database is busy")
    try:
        identity = _sqlite_file(path)
        wal_writer = (record_token_use or operation is not None) and len(identity) > 1
        if wal_writer and _keep_wal is None:
            raise ValueError("WAL writes require SQLite checkpoint control")
        with _transaction(path, record_token_use, wal_writer, operation) as db:
            _plugin_guard(db)
            if not delivery and not local and not worker and not project_worker and not incoming:
                _api_access(db, anonymous=anonymous)
            yield db
        if _sqlite_file(path) != identity:
            raise ValueError("Database changed during read")
    finally:
        _file_guard.release()


@contextmanager
def _transaction(path: Path, record_token_use: bool, wal_writer: bool,
                 operation: WriteOperation | None) -> Iterator[sqlite3.Connection]:
    # Keep lock acquisition short. A verified batch can contain up to 10,000 revisions.
    batch = operation in (WriteOperation.SYS_FETCH, WriteOperation.SYS_APPLY, WriteOperation.IMPORT_GIT_PUSH, WriteOperation.RECOVER_GIT_PUSH,
                          WriteOperation.IMPORT_GIT_APPLICATION)
    deadline = time.monotonic() + (30 if batch else READ_SECONDS)
    writer = record_token_use or operation is not None
    mode = "rw" if writer else "ro"
    with closing(sqlite3.connect(path.as_uri() + f"?mode={mode}&cache=private", uri=True,
                                 timeout=READ_SECONDS)) as db:
        db.row_factory = sqlite3.Row
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 64 * 1024)
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 100)
        db.execute("PRAGMA trusted_schema = OFF")
        if operation in (WriteOperation.BROWSER_CREATE_REPOSITORY, WriteOperation.BROWSER_DELETE_REPOSITORY,
                         WriteOperation.SYS_REGISTER, WriteOperation.SYS_FETCH, WriteOperation.SYS_APPLY,
                         WriteOperation.RECEIVE_GIT_DELIVERY, WriteOperation.CREATE_GIT_CONNECTION,
                         WriteOperation.DELETE_GIT_CONNECTION, WriteOperation.SAVE_GIT_PAGE,
                         WriteOperation.SAVE_GIT_DISCOVERY, WriteOperation.SAVE_GIT_OBSERVATION,
                         WriteOperation.UPDATE_GIT_REFRESH, WriteOperation.UPDATE_GIT_PUSH,
                         WriteOperation.IMPORT_GIT_PUSH, WriteOperation.RECOVER_GIT_PUSH,
                         WriteOperation.QUEUE_GIT_APPLICATION, WriteOperation.REOPEN_GIT_APPLICATION,
                         WriteOperation.RESERVE_GIT_AUDIT, WriteOperation.ABORT_GIT_AUDIT,
                         WriteOperation.COMMIT_GIT_AUDIT, WriteOperation.UPDATE_GIT_APPLICATION,
                         WriteOperation.IMPORT_GIT_APPLICATION):
            db.execute("PRAGMA foreign_keys = ON")
            if db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                raise ValueError("Git host writes require foreign keys")
            if operation is WriteOperation.DELETE_GIT_CONNECTION:
                for table, column, parent, key, expected in GIT_DELETE_KEYS:
                    constraints = db.execute(f"PRAGMA foreign_key_list({table})")
                    if not any(row[2:5] == (parent, column, key) and row[6] == expected for row in constraints):
                        raise ValueError("Incomplete Git host schema")
        if writer:
            # A short-lived writer must not remove the WAL files used by the next request.
            if wal_writer:
                db.setconfig(_keep_wal, True)
            db.set_authorizer(partial(_authorize, record_token_use=record_token_use, operation=operation))
            db.execute("BEGIN IMMEDIATE")
        else:
            db.execute("PRAGMA query_only = ON")
            db.execute("BEGIN")
        yield db
        if writer:
            db.commit()


def delivery_snapshot(path: Path, *, writing=False):
    """Provider-authenticated deliveries are independent of the project REST API."""
    operation = WriteOperation.RECEIVE_GIT_DELIVERY if writing else None
    return _snapshot(path, anonymous=False, record_token_use=False, operation=operation, delivery=True)


def browser_snapshot(path: Path, operation: WriteOperation):
    """Browser sessions authenticate independently of the REST API switch."""
    if operation in (WriteOperation.CREATE_USER_FORM, WriteOperation.UPDATE_USER_FORM, WriteOperation.LOCK_USER,
                     WriteOperation.DELETE_USER, WriteOperation.BROWSER_SELF_DELETE,
                     WriteOperation.CREATE_GROUP, WriteOperation.UPDATE_GROUP,
                     WriteOperation.DELETE_GROUP, WriteOperation.ADD_GROUP_USERS, WriteOperation.REMOVE_GROUP_USERS,
                     WriteOperation.CREATE_ROLE, WriteOperation.UPDATE_ROLE, WriteOperation.UPDATE_PERMISSIONS,
                     WriteOperation.DELETE_ROLE, WriteOperation.EDIT_WORKFLOWS,
                     WriteOperation.CREATE_GIT_CONNECTION, WriteOperation.DELETE_GIT_CONNECTION,
                     WriteOperation.LINK_GIT_REQUEST, WriteOperation.UPDATE_ATTACHMENT, WriteOperation.DELETE_ATTACHMENT,
                     WriteOperation.STAGE_IMPORT, WriteOperation.RUN_ISSUE_IMPORT,
                     WriteOperation.RUN_TIME_IMPORT, WriteOperation.RUN_USER_IMPORT,
                     WriteOperation.CREATE_FIELD, WriteOperation.UPDATE_FIELD,
                     WriteOperation.DELETE_FIELD, WriteOperation.CREATE_FIELD_CHOICE,
                     WriteOperation.UPDATE_FIELD_CHOICES, WriteOperation.DELETE_FIELD_CHOICE,
                     WriteOperation.CREATE_ENUMERATION, WriteOperation.UPDATE_ENUMERATION,
                     WriteOperation.DELETE_ENUMERATION, WriteOperation.UPDATE_ACTIVITIES,
                     WriteOperation.RESET_ACTIVITIES,
                     WriteOperation.CREATE_TRACKER, WriteOperation.UPDATE_TRACKER, WriteOperation.DELETE_TRACKER,
                     WriteOperation.EDIT_TRACKER_FIELDS, WriteOperation.CREATE_ISSUE_STATUS,
                     WriteOperation.UPDATE_ISSUE_STATUS, WriteOperation.DELETE_ISSUE_STATUS, WriteOperation.APPLY_DONE_RATIOS,
                     WriteOperation.CREATE_SPRINT, WriteOperation.EDIT_SPRINT, WriteOperation.TRANSITION_SPRINT,
                     WriteOperation.ASSIGN_SPRINT, WriteOperation.SET_BOARD_LIMIT,
                     WriteOperation.CREATE_ISSUE, WriteOperation.COPY_ISSUE, WriteOperation.UPDATE_ISSUE,
                     WriteOperation.UPDATE_JOURNAL, WriteOperation.DELETE_ISSUE,
                     WriteOperation.ADD_REACTION, WriteOperation.REMOVE_REACTION,
                     WriteOperation.ADD_WATCHER, WriteOperation.REMOVE_WATCHER,
                     WriteOperation.UPDATE_ISSUE_WITH_TIME, WriteOperation.UPLOAD,
                     WriteOperation.CREATE_TIME_ENTRY, WriteOperation.UPDATE_TIME_ENTRY, WriteOperation.DELETE_TIME_ENTRY,
                     WriteOperation.CREATE_TIME_ENTRY_UPLOAD, WriteOperation.UPDATE_TIME_ENTRY_UPLOAD,
                     WriteOperation.CREATE_RELATION, WriteOperation.DELETE_RELATION,
                     WriteOperation.CREATE_QUERY, WriteOperation.UPDATE_QUERY, WriteOperation.UPDATE_GANTT_QUERY,
                     WriteOperation.UPDATE_PROJECT_QUERY, WriteOperation.DELETE_QUERY,
                     WriteOperation.CREATE_PROJECT, WriteOperation.UPDATE_PROJECT,
                     WriteOperation.SAVE_PROJECT_PREFERENCES, WriteOperation.PROJECT_STATUS,
                     WriteOperation.COPY_PROJECT, WriteOperation.SCHEDULE_PROJECT, WriteOperation.CREATE_MEMBERSHIP,
                     WriteOperation.UPDATE_MEMBERSHIP, WriteOperation.DELETE_MEMBERSHIP,
                     WriteOperation.CREATE_VERSION, WriteOperation.UPDATE_VERSION, WriteOperation.DELETE_VERSION,
                     WriteOperation.CLOSE_VERSIONS, WriteOperation.CREATE_CATEGORY, WriteOperation.UPDATE_CATEGORY,
                     WriteOperation.DELETE_CATEGORY, WriteOperation.UPLOAD_FILES, WriteOperation.REMOVE_FILE,
                     WriteOperation.LINK_CHANGESET, WriteOperation.UNLINK_CHANGESET,
                     WriteOperation.CREATE_NEWS, WriteOperation.UPDATE_NEWS, WriteOperation.DELETE_NEWS,
                     WriteOperation.CREATE_NEWS_COMMENT, WriteOperation.DELETE_NEWS_COMMENT, WriteOperation.UPLOAD_NEWS,
                     WriteOperation.CREATE_DOCUMENT, WriteOperation.UPDATE_DOCUMENT, WriteOperation.DELETE_DOCUMENT,
                     WriteOperation.UPLOAD_DOCUMENT, WriteOperation.CREATE_BOARD, WriteOperation.UPDATE_BOARD,
                     WriteOperation.DELETE_BOARD, WriteOperation.FOLLOW_FORUM, WriteOperation.CREATE_MESSAGE,
                     WriteOperation.UPDATE_MESSAGE, WriteOperation.DELETE_MESSAGE,
                     WriteOperation.SAVE_WIKI, WriteOperation.UPLOAD_WIKI, WriteOperation.RENAME_WIKI,
                     WriteOperation.PROTECT_WIKI,
                     WriteOperation.DELETE_WIKI, WriteOperation.DELETE_WIKI_REVISION, WriteOperation.DOWNLOAD):
        # Allow only the selected mutation and the timestamp update for the active session.
        return _snapshot(path, anonymous=False, record_token_use=True, operation=operation, local=True)
    if operation not in (WriteOperation.BROWSER_SESSION, WriteOperation.BROWSER_TOKENS, WriteOperation.BROWSER_KEYS,
                         WriteOperation.BROWSER_LOGIN, WriteOperation.BROWSER_TWOFA, WriteOperation.BROWSER_PAIRING,
                         WriteOperation.BROWSER_PASSWORD, WriteOperation.BROWSER_REGISTER,
                         WriteOperation.BROWSER_ACTIVATE, WriteOperation.BROWSER_SEND_LINK,
                         WriteOperation.BROWSER_ACCOUNT, WriteOperation.BROWSER_DASHBOARD,
                         WriteOperation.BROWSER_GENERAL_SETTINGS, WriteOperation.BROWSER_SECURITY_SETTINGS,
                         WriteOperation.BROWSER_DISABLE_TWOFA, WriteOperation.BROWSER_REPOSITORY,
                         WriteOperation.BROWSER_CREATE_REPOSITORY, WriteOperation.BROWSER_DELETE_REPOSITORY,
                         WriteOperation.BROWSER_COMMITTERS, WriteOperation.BROWSER_ADD_EMAIL,
                         WriteOperation.BROWSER_TOGGLE_EMAIL, WriteOperation.BROWSER_DELETE_EMAIL):
        raise ValueError("Unsupported browser operation")
    return _snapshot(path, anonymous=False, record_token_use=False, operation=operation, local=True)


def project_worker_snapshot(path: Path | ServerDatabase, operation: WriteOperation, *, local: bool):
    """Allow operators to process a dedicated project queue with REST disabled."""
    return _snapshot(path, anonymous=False, record_token_use=False, operation=operation, project_worker=local)


def user_mail_snapshot(path: Path | ServerDatabase):
    """Claim and finish user notifications on a dedicated local queue with REST disabled."""
    return _snapshot(path, anonymous=False, record_token_use=False, operation=WriteOperation.DELIVER_USERS, local=True)


def attachment_cleanup_snapshot(path: Path):
    """Allow only removal queue cleanup, including after a browser write with REST off."""
    return _snapshot(path, anonymous=False, record_token_use=False, operation=WriteOperation.CLEAN_ATTACHMENT,
                     local=True)


def public_snapshot(path: Path):
    """Keep the anonymous policy, selection, associations and totals in one snapshot."""
    return _snapshot(path, anonymous=True, record_token_use=False)


def account_snapshot(path: Path, *, record_token_use: bool, operation: WriteOperation | None = None):
    """Limit authenticated writes to key usage and the requested operation."""
    return _snapshot(path, anonymous=False, record_token_use=record_token_use, operation=operation)


def catalog_document(db: sqlite3.Connection, root: str, format_name: str, *, supervised: bool = False) -> bytes:
    """Render a shared catalog in the caller's authorized transaction."""
    if root not in ITEM_NAMES or format_name not in ("json", "xml"):
        raise ValueError("Unknown catalog")
    if root == "issue_statuses":
        items = _statuses(db)
    elif root == "trackers":
        items = _trackers(db, supervised=supervised)
    else:
        model = ENUMERATIONS[root]
        if supervised and db.execute(
            "SELECT 1 FROM custom_fields WHERE type=? LIMIT 1", (model + "CustomField",)
        ).fetchone():
            raise ValueError("Enumeration custom fields require Rails")
        items = _enumerations(db, model)
    if supervised and any(not item["name"].strip() for item in items):
        raise ValueError("Blank catalog name")
    return document(root, items, format_name)
