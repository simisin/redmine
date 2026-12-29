# SPDX-License-Identifier: GPL-2.0-or-later
"""Create and revoke Git host connections without changing their immutable bindings."""

import base64
import re
import secrets
import sqlite3
from contextlib import nullcontext
from datetime import UTC, datetime
from urllib.parse import parse_qsl

from python_catalog import GIT_PROTECTED, WriteOperation
from python_core_server import ServerDatabase
from python_core_git_events import GUID, ORG, SHA, parse_json, require
from python_core_git_evidence import Refused, connection, connection_payload, manager
from python_core_git_ingress import encrypt_secret
from python_core_git_links import MAX_ID, _lock, git_snapshot
from python_git_host_connections_index_shadow import PROVIDERS

FIELDS = {"provider", "secret", "sync_enabled", "repository_id", "provider_instance", "external_repository_id"}


def _fields(body, media):
    if media == b"application/json":
        data = parse_json(body)
        require(isinstance(data, dict) and isinstance(data.get("connection"), dict))
        fields = data["connection"]
    elif media == b"application/x-www-form-urlencoded":
        fields = {}
        try:
            pairs = parse_qsl(body.decode(), keep_blank_values=True, strict_parsing=True, max_num_fields=6, errors="strict")
        except ValueError as exc:
            raise Refused(400) from exc
        for name, value in pairs:
            match = re.fullmatch(r"connection\[([a-z_]+)\]", name)
            require(match and match[1] not in fields)
            fields[match[1]] = value
    else:
        raise Refused(415)
    require(fields and not fields.keys() - FIELDS)
    return fields


def _valid_secret(provider, value):
    if not isinstance(value, str) or not value.strip() or len(value.encode()) > 4096:
        return False
    if provider == "gitlab":
        try:
            return value.startswith("whsec_") and bool(base64.b64decode(value[6:], validate=True))
        except ValueError:
            return False
    if provider == "azure_devops":
        user, _, password = value.partition(":")
        return bool(user and password and len(value.encode()) <= 3066)
    return True


def _valid_binding(provider, host, external):
    if not isinstance(host, str) or not isinstance(external, str):
        return False
    if provider == "azure_devops":
        return host.startswith("dev.azure.com/") and ORG.fullmatch(host[14:]) and GUID.fullmatch(external)
    if provider == "bitbucket":
        return (host == "bitbucket.org" and external.startswith("{") and external.endswith("}")
                and GUID.fullmatch(external[1:-1]))
    if not re.fullmatch("[1-9][0-9]{0,19}", external):
        return False
    if provider == "github":
        return host == "github.com"
    return (len(host) <= 253 and "." in host and not re.fullmatch("[0-9.]+", host)
            and all(re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split(".")))


def _repository(db, pid, rid):
    repo = db.execute("""SELECT git_host_checkpoint_ref,git_host_checkpoint_sha FROM repositories
                         WHERE id=? AND project_id=? AND type='Repository::Git'""", (rid, pid)).fetchone()
    require(repo, 422)
    require(not db.execute("SELECT 1 FROM git_host_connections WHERE repository_id=? AND sync_enabled=TRUE",
                           (rid,)).fetchone(), 422)
    ref, sha = repo
    if not (ref or "").strip() and not (sha or "").strip():
        require(not db.execute("SELECT 1 FROM changesets WHERE repository_id=? LIMIT 1", (rid,)).fetchone(), 422)
    else:
        require(ref and ref.strip() and sha and SHA.fullmatch(sha) and db.execute(
            "SELECT 1 FROM changesets WHERE repository_id=? AND scmid=? LIMIT 1", (rid, sha)).fetchone(), 422)


def create(database, credential, project, body, media, key, locks, *, session=None, verify=None):
    with git_snapshot(database, credential, session) as (db, caller):
        pid = manager(db, caller, project)
        uid = caller.uid
        fields = _fields(body, media)
        provider, secret = fields.get("provider"), fields.get("secret")
        flag = fields.get("sync_enabled", False)
        require(type(flag) in (str, int, bool) and flag in (True, False, "true", "1", "false", "0"), 422)
        sync = flag in (True, "true", "1")
        rid = fields.get("repository_id")
        host, external = fields.get("provider_instance"), fields.get("external_repository_id")
        if sync or any(v not in (None, "") for v in (rid, host, external)):
            require(caller.admin, 403)
            require(sync, 422)
        require(isinstance(provider, str) and provider in PROVIDERS and _valid_secret(provider, secret), 422)
        if sync:
            require(type(rid) in (int, str) and re.fullmatch("[1-9][0-9]{0,18}", str(rid)) and int(rid) <= MAX_ID, 422)
            rid = int(rid)
            if type(external) is int:
                external = str(external)
            require(_valid_binding(provider, host, external), 422)
            _repository(db, pid, rid)
        else:
            rid = host = external = None

    with _lock(locks, rid) if sync else nullcontext() as check_lock:
        with git_snapshot(database, credential, session, WriteOperation.CREATE_GIT_CONNECTION) as (db, caller):
            require((manager(db, caller, project), caller.uid) == (pid, uid), 403)
            if session is not None:
                verify(db, caller, pid)
            if sync:
                require(caller.admin, 403)
                _repository(db, pid, rid)
                db.execute("UPDATE repositories SET git_host_reference_only=TRUE WHERE id=? AND project_id=?", (rid, pid))
            now = datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
            cid = db.execute("""INSERT INTO git_host_connections
                (project_id,provider,public_id,secret_ciphertext,active,sync_enabled,repository_id,provider_instance,
                 external_repository_id,created_at,updated_at) VALUES(?,?,?,?,TRUE,?,?,?,?,?,?)""",
                (pid, provider, secrets.token_hex(24), encrypt_secret(key, secret), sync, rid, host, external, now, now)
            ).lastrowid
            item = connection_payload(connection(db, pid, cid), project)
            if check_lock:
                check_lock()
            return item


def destroy(database, credential, project, cid, locks, *, session=None, verify=None):
    with git_snapshot(database, credential, session) as (db, caller):
        pid, uid = manager(db, caller, project), caller.uid
        c = connection(db, pid, cid)
        require(c, 404)
        require(not c["sync_enabled"] or caller.admin, 403)
        rid = c["repository_id"] if c["sync_enabled"] else None
    with _lock(locks, rid) if rid else nullcontext() as check_lock:
        with git_snapshot(database, credential, session, WriteOperation.DELETE_GIT_CONNECTION) as (db, caller):
            require((manager(db, caller, project), caller.uid) == (pid, uid), 403)
            if session is not None:
                verify(db, caller, pid)
            require(not c["sync_enabled"] or caller.admin, 403)
            require(connection(db, pid, cid) == c, 409)
            if isinstance(database, ServerDatabase):
                for table in GIT_PROTECTED:
                    if db.execute(f"SELECT 1 FROM {table} WHERE git_host_connection_id=? LIMIT 1", (cid,)).fetchone():
                        raise Refused(409)
            try:
                deleted = db.execute("DELETE FROM git_host_connections WHERE project_id=? AND id=?", (pid, cid))
            except sqlite3.IntegrityError as exc:
                raise Refused(409) from exc
            require(deleted.rowcount == 1, 409)
            if check_lock:
                check_lock()
