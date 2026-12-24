# SPDX-License-Identifier: GPL-2.0-or-later
"""Native Git host JSON operations for requests admitted by the direct TLS gateway."""

import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from python_catalog import ApiDisabled
from python_core_auth import InvalidCredential, authenticated_snapshot
from python_core_git_evidence import Refused, connection, connections, events, evidence, observation
from python_core_git_links import MAX_ID, command, list_links
from python_core_project_tree import permitted
from python_trackers_route import _id


def _identifier(value):
    parsed = int(value)
    if not 1 <= parsed <= MAX_ID:
        raise Refused(404)
    return parsed


def _management(db, caller, parts, now):
    project = parts[2]
    row = db.execute("""SELECT id,status,EXISTS(SELECT 1 FROM enabled_modules
        WHERE project_id=projects.id AND name='repository') FROM projects WHERE identifier=?""", (project,)).fetchone()
    checking = parts[-1] == "reconciliation_evidence"
    if not row or checking and row[1] != 1:
        raise Refused(404)
    pid = _id(row[0])
    if row[1] != 1 or not row[2] or not permitted(db, caller, pid, "manage_repository"):
        raise Refused(403)
    if len(parts) == 4:
        return connections(db, pid, project), None
    cid = _identifier(parts[4])
    c = connection(db, pid, cid)
    if not c or c["sync_enabled"] != 1:
        raise Refused(404)
    if len(parts) == 6:
        return events(db, cid), None
    number = _identifier(parts[6])
    if checking:
        data, fingerprint = evidence(db, c, number, now)
        return data, (pid, cid, fingerprint)
    return observation(db, cid, number)


def _encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def _index(items, limit):
    output = bytearray(b"[")
    for item in items:
        if len(output) > 1:
            output.extend(b",")
        output.extend(_encode(item))
        if len(output) >= limit:
            raise Refused(503)
    output.extend(b"]")
    return bytes(output)


class GitHostCore:
    def __init__(self, database, *, reconciliation=False, link_locks=None):
        if not isinstance(database, Path) or not database.is_absolute() or type(reconciliation) is not bool:
            raise ValueError("Invalid native Git host configuration")
        if link_locks is not None and (os.name != "posix" or not isinstance(link_locks, Path)
                                       or not link_locks.is_absolute()):
            raise ValueError("Link writes require a shared local repository lock directory")
        self.database = database
        self.reconciliation = reconciliation
        self.link_locks = link_locks

    def _read(self, parts, credential, now, limit, *, first):
        with authenticated_snapshot(self.database, credential, record_usage=first) as (db, caller):
            if parts[-1] == "git_host_change_requests":
                data, fingerprint = list_links(db, caller, parts[2], _identifier(parts[4]), now)
            else:
                data, fingerprint = _management(db, caller, parts, now)
            result = _index(data, limit) if len(parts) == 4 else _encode(data)
            if len(result) > limit:
                raise Refused(503)
            return result, caller.uid, fingerprint

    def handle(self, method, target, key, body, content_type, limit):
        """Run after gateway path, method, TLS, header and body validation."""
        parts = target.split("/")
        links = parts[-1] == "git_host_change_requests"
        credential = (b"x-redmine-api-key", key)
        try:
            if method == "POST":
                if not links or self.link_locks is None:
                    raise Refused(404)
                if content_type.split(b";", 1)[0].strip().lower() != b"application/json":
                    raise Refused(415)
                return 200, _encode(command(self.database, credential, parts[2], _identifier(parts[4]),
                                            body, self.link_locks))
            if method != "GET" or parts[-1] == "reconciliation_evidence" and not self.reconciliation:
                raise Refused(404)
            now = datetime.now(UTC)
            first = self._read(parts, credential, now, limit, first=True)
            if links or parts[-1] == "reconciliation_evidence":
                try:
                    second = self._read(parts, credential, now, limit, first=False)
                except Refused:
                    second = None
                if first != second:
                    raise Refused(409, "refresh_required" if links else None)
            return 200, first[0]
        except Refused as error:
            return error.status, _encode(dict(error=error.code, authoritative=False)) if error.code else b""
        except (ApiDisabled, InvalidCredential):
            return 401, b""
        except (OSError, ValueError, sqlite3.Error, OverflowError, RuntimeError):
            return 503, _encode(dict(error="temporarily_unavailable", authoritative=False)) if links else b""
