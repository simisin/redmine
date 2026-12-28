# SPDX-License-Identifier: GPL-2.0-or-later
"""Native Git host JSON operations for requests admitted by the direct TLS gateway."""

import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from python_catalog import ApiDisabled
from python_core_auth import InvalidCredential, authenticated_snapshot
from python_core_git_evidence import Refused, connection, connections, events, evidence, manager, observation
from python_core_git_links import MAX_ID, command, list_links
from python_core_server import ServerDatabase


def _identifier(value):
    parsed = int(value)
    if not 1 <= parsed <= MAX_ID:
        raise Refused(404)
    return parsed


def _management(db, caller, parts, now):
    project = parts[2]
    checking = parts[-1] == "reconciliation_evidence"
    pid = manager(db, caller, project, checking=checking)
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
    def __init__(self, database, *, reconciliation=False, link_locks=None, secret_key=None):
        server = isinstance(database, ServerDatabase)
        if server and link_locks is not None and not database.writer:
            raise ValueError("Native Git host writes require a dedicated server writer")
        if not (server or isinstance(database, Path) and database.is_absolute()) or type(reconciliation) is not bool:
            raise ValueError("Invalid native Git host configuration")
        if link_locks is not None and (os.name != "posix" or not isinstance(link_locks, Path)
                                       or not link_locks.is_absolute()):
            raise ValueError("Link writes require a shared local repository lock directory")
        if secret_key is not None and (type(secret_key) is not bytes or len(secret_key) != 32 or link_locks is None):
            raise ValueError("Native Git host ingress requires the derived 32-byte key and shared repository locks")
        self._secret_key = secret_key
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

    def delivery(self, target, headers, body):
        from python_core_git_ingress import receive

        parts = target.split("/")
        if self._secret_key is None:
            return 404
        try:
            return receive(self.database, self._secret_key, parts[2], parts[4], headers, body)
        except Refused as error:
            return error.status
        except (OSError, ValueError, sqlite3.Error, OverflowError, RuntimeError):
            return 503

    def handle(self, method, target, key, body, content_type, limit):
        """Run after gateway path, method, TLS, header and body validation."""
        parts = target.split("/")
        links = parts[-1] == "git_host_change_requests"
        credential = (b"x-redmine-api-key", key)
        try:
            if self._secret_key is not None and not links and method in ("POST", "DELETE"):
                from python_core_git_connections import create, destroy

                if method == "DELETE":
                    destroy(self.database, credential, parts[2], _identifier(parts[4]), self.link_locks)
                    return 204, b""
                media = content_type.split(b";", 1)[0].strip().lower()
                item = create(self.database, credential, parts[2], body, media, self._secret_key, self.link_locks)
                return 201, _encode(item)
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
            if error.status == 422:
                return 422, _encode({"errors": ["Invalid Git host connection or repository binding"]})
            return error.status, _encode(dict(error=error.code, authoritative=False)) if error.code else b""
        except (ApiDisabled, InvalidCredential):
            return 401, b""
        except (OSError, ValueError, sqlite3.Error, OverflowError, RuntimeError):
            return 503, _encode(dict(error="temporarily_unavailable", authoritative=False)) if links else b""
