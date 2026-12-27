# SPDX-License-Identifier: GPL-2.0-or-later
"""Attachment metadata with Redmine storage and container checks."""

from __future__ import annotations

import errno
import os
import re
import sqlite3
import stat
from contextlib import ExitStack
from pathlib import Path

from python_catalog import LoginRequired, _boolean, document
from python_core_auth import Caller
from python_core_attachments import attachment_metadata, author_resolver
from python_core_issues import project_access
from python_core_projects import (
    InvalidProjectQuery, ProjectNotFound, ProjectUnavailable, project_roles, project_row, resource_snapshot,
    visible_project,
)
from python_core_resources import resource_permissions
from python_trackers_route import _id

ATTACHMENT_PATH = re.compile(r"/attachments/(?P<id>[0-9]{1,19})\.(?P<format>json|xml)")
CONTAINERS = {
    "Project": ("SELECT id FROM projects WHERE id=?", "files"),
    "Version": ("SELECT project_id FROM versions WHERE id=?", "files"),
    "News": ("SELECT project_id FROM news WHERE id=?", "news"),
    "Document": ("SELECT project_id FROM documents WHERE id=?", "documents"),
    "WikiPage": ("SELECT w.project_id FROM wiki_pages p JOIN wikis w ON w.id=p.wiki_id WHERE p.id=?", "wiki"),
    "Message": ("SELECT b.project_id FROM messages m JOIN boards b ON b.id=m.board_id WHERE m.id=?", "boards"),
}


def _check_file(root: Path, directory: str | None, filename: str) -> None:
    """Check readability without loading file data or following stored symlinks."""
    if not isinstance(filename, str) or not filename.strip():
        raise ProjectNotFound
    if directory not in (None, "") and (
        not isinstance(directory, str) or not re.fullmatch(r"[0-9]{4}/(?:0[1-9]|1[0-2])", directory)
    ):
        raise ProjectNotFound
    if filename in (".", "..") or any(c in filename for c in "/\\\0"):
        raise ProjectNotFound
    if not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
        raise ValueError("Attachment storage requires descriptor-relative file access")
    with ExitStack() as stack:
        flags = os.O_RDONLY | os.O_NOFOLLOW
        parent = os.open(root, flags | os.O_DIRECTORY)
        stack.callback(os.close, parent)
        try:
            for part in directory.split("/") if directory else ():
                parent = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
                stack.callback(os.close, parent)
            if not stat.S_ISREG(os.stat(filename, dir_fd=parent, follow_symlinks=False).st_mode):
                raise ProjectNotFound
            descriptor = os.open(filename, flags | os.O_NONBLOCK, dir_fd=parent)
            stack.callback(os.close, descriptor)
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ProjectNotFound
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EACCES, errno.ENAMETOOLONG):
                raise ProjectNotFound from exc
            raise


def _visible_issue(db: sqlite3.Connection, identifier: int, caller: Caller | None) -> int:
    visible, args = project_access(db, caller=caller).visible()
    issue = db.execute(
        f"SELECT i.project_id FROM issues i WHERE i.id=? AND {visible}", (identifier, *args),
    ).fetchone()
    if issue is None:
        raise LoginRequired
    return _id(issue[0])


def _visible_time_entry(db: sqlite3.Connection, owner: int, caller: Caller | None) -> int:
    entry = db.execute("""
        SELECT t.project_id, t.user_id, u.type FROM time_entries t
        LEFT JOIN users u ON u.id=t.user_id WHERE t.id=?
    """, (owner,)).fetchone()
    if entry is None:
        raise LoginRequired
    pid = _id(entry["project_id"])
    access = project_access(db, time_only=True, caller=caller)
    if pid in access.time_projects:
        return pid
    # TimeEntry#visible? compares the owner even for the anonymous user.
    own = entry["user_id"] == caller.user["id"] if caller else entry["type"] == "AnonymousUser"
    if pid in access.show_hours and own:
        return pid
    raise LoginRequired


def _custom_value(db: sqlite3.Connection, identifier: int, attachment_id: int, caller: Caller | None) -> None:
    field = db.execute("""
        SELECT v.customized_type, v.customized_id, f.id, f.visible, f.type
        FROM custom_values v JOIN custom_fields f ON f.id=v.custom_field_id
        WHERE v.id=? AND f.field_format='attachment' AND v.value=?
    """, (identifier, str(attachment_id))).fetchone()
    if field is None or field["type"] != field["customized_type"] + "CustomField":
        raise LoginRequired
    kind, owner = field["customized_type"], _id(field["customized_id"])
    if kind == "Issue":
        pid = _visible_issue(db, owner, caller)
    elif kind == "TimeEntry":
        pid = _visible_time_entry(db, owner, caller)
    elif kind in ("Project", "Version", "Document"):
        pid = _container_project(db, kind, owner)
        if kind == "Project":
            visible_project(db, str(pid), caller)
        else:
            module = "issue_tracking" if kind == "Version" else "documents"
            resource_permissions(db, project_row(db, str(pid), caller), module, caller)
    else:
        raise LoginRequired
    if not _boolean(field["visible"]) and not (caller and caller.admin):
        if kind == "Document":
            raise LoginRequired
        roles = project_roles(db, [pid], caller)[pid]
        marks = ",".join("?" for _ in roles)
        if not db.execute(
            f"SELECT 1 FROM custom_fields_roles WHERE custom_field_id=? AND role_id IN ({marks}) LIMIT 1",
            (field["id"], *(role["id"] for role in roles)),
        ).fetchone():
            raise LoginRequired


def _container_project(db: sqlite3.Connection, kind: str, owner: int) -> int:
    project = db.execute(CONTAINERS[kind][0], (owner,)).fetchone()
    if project is None:
        raise LoginRequired
    return _id(project[0])


def _authorize(db: sqlite3.Connection, row: sqlite3.Row, caller: Caller | None) -> None:
    if row["container_id"] is None:
        if caller:
            if row["author_id"] != caller.user["id"]:
                raise LoginRequired
        elif not db.execute("SELECT 1 FROM users WHERE id=? AND type='AnonymousUser'", (row["author_id"],)).fetchone():
            raise LoginRequired
        return
    owner = _id(row["container_id"])
    kind = row["container_type"]
    if kind == "Issue":
        _visible_issue(db, owner, caller)
    elif kind == "CustomValue":
        _custom_value(db, owner, row["id"], caller)
    elif kind in CONTAINERS:
        pid = _container_project(db, kind, owner)
        # Version delegates to Project#attachments_visible?, which also checks view_project.
        if kind in ("Project", "Version"):
            project = visible_project(db, str(pid), caller)
        else:
            project = project_row(db, str(pid), caller)
        resource_permissions(db, project, CONTAINERS[kind][1], caller)
    else:
        raise LoginRequired


def authorize_attachment(db: sqlite3.Connection, row: sqlite3.Row, caller: Caller | None) -> None:
    try:
        _authorize(db, row, caller)
    except (LoginRequired, ProjectNotFound, ProjectUnavailable) as exc:
        # AttachmentsController denies access when the parent is not visible.
        if caller:
            raise ProjectUnavailable from exc
        raise LoginRequired from exc


def read_attachment(path: Path, route: re.Match[str], query: bytes, nometa: bool,
                    origin: str, thumbnails: str, language: bytes, *, files: Path | None,
                    credential: tuple[bytes, bytes] | None = None) -> bytes:
    if query:
        raise InvalidProjectQuery
    identifier = int(route["id"])
    with resource_snapshot(path, credential) as (db, caller):
        if files is None:
            raise ValueError("Attachment storage is not configured")
        if not 0 < identifier <= 2**63 - 1:
            raise ProjectNotFound
        row = db.execute("""
            SELECT id, container_type, container_id, disk_directory, disk_filename,
                   filename, filesize, content_type, description, author_id, created_on
            FROM attachments WHERE id=?
        """, (identifier,)).fetchone()
        if row is None:
            raise ProjectNotFound
        _check_file(files, row["disk_directory"], row["disk_filename"])
        authorize_attachment(db, row, caller)
        authors = author_resolver(db, language, caller)({_id(row["author_id"])}) if row["author_id"] is not None else {}
        return document("attachment", attachment_metadata(row, authors, origin, thumbnails), route["format"])
