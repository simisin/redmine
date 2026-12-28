# SPDX-License-Identifier: GPL-2.0-or-later
"""Receive authenticated provider deliveries after the direct TLS gateway's request checks."""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from datetime import UTC, datetime

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from python_catalog import delivery_snapshot
from python_core_git_events import normalize, parse_json, require
from python_core_git_evidence import Refused, binding

DELIVERY_ID = re.compile(rb"[!-~]{1,128}")
SIGNATURES = re.compile(rb"v1,[A-Za-z0-9+/=]{44}(?: v1,[A-Za-z0-9+/=]{44}){0,7}")


def encrypt_secret(key, value):
    """ActiveSupport::MessageEncryptor using JSON, AES-256-GCM and standard Base64."""
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(key).encrypt(nonce, json.dumps(value, ensure_ascii=False).encode(), b"")
    return "--".join(base64.b64encode(part).decode() for part in (sealed[:-16], nonce, sealed[-16:]))


def _secret(key, encoded):
    try:
        require(isinstance(encoded, str) and len(encoded) <= 32768, 401)
        data, nonce, tag = (base64.b64decode(part, validate=True) for part in encoded.split("--"))
        require(len(nonce) == 12 and len(tag) == 16, 401)
        value = json.loads(AESGCM(key).decrypt(nonce, data + tag, b"").decode("utf-8"))
        require(isinstance(value, str) and 0 < len(value.encode()) <= 4096, 401)
        return value.encode()
    except (ValueError, InvalidTag, RecursionError) as exc:
        raise Refused(401) from exc


def _gitlab(token, headers, body):
    require(token.startswith(b"whsec_"), 401)
    try:
        key = base64.b64decode(token[6:], validate=True)
    except ValueError as exc:
        raise Refused(401) from exc
    uid = headers.get(b"webhook-id", b"")
    stamp = headers.get(b"webhook-timestamp", b"")
    signatures = headers.get(b"webhook-signature", b"")
    require(key and DELIVERY_ID.fullmatch(uid) and re.fullmatch(rb"[0-9]{1,12}", stamp)
            and abs(int(time.time()) - int(stamp)) <= 300 and SIGNATURES.fullmatch(signatures), 401)
    message = uid + b"." + stamp + b"." + body
    expected = b"v1," + base64.b64encode(hmac.digest(key, message, "sha256"))
    require(any(hmac.compare_digest(expected, item) for item in signatures.split()), 401)
    return uid


def _verified(c, key, headers, body):
    secret = _secret(key, c["secret_ciphertext"])
    provider = c["provider"]
    azure = None
    if provider in ("github", "bitbucket"):
        github = provider == "github"
        received = headers.get(b"x-hub-signature-256" if github else b"x-hub-signature", b"")
        expected = b"sha256=" + hmac.digest(secret, body, "sha256").hex().encode()
        require(hmac.compare_digest(received, expected), 401)
        uid = headers.get(b"x-github-delivery" if github else b"x-request-uuid", b"")
    elif provider == "gitlab":
        uid = _gitlab(secret, headers, body)
    elif provider == "azure_devops":
        user, _, password = secret.partition(b":")
        require(user and password and hmac.compare_digest(headers.get(b"authorization", b""),
                                                          b"Basic " + base64.b64encode(secret)), 401)
        azure = parse_json(body)
        require(isinstance(azure, dict) and isinstance(azure.get("id"), str))
        uid = azure["id"].encode()
    else:
        raise Refused(401)
    require(DELIVERY_ID.fullmatch(uid))
    digest = hashlib.sha256(body).hexdigest()
    replay = "id:" + hashlib.sha256(uid).hexdigest() if provider == "gitlab" else "body:" + digest
    return uid.decode(), digest, replay, normalize(c, headers, body, azure)


def _find(db, project, public):
    row = db.execute("""SELECT c.id,c.project_id,c.public_id,c.provider,c.provider_instance,c.external_repository_id,
            c.repository_id,c.active,c.sync_enabled,c.created_at,c.secret_ciphertext
        FROM git_host_connections c JOIN projects p ON p.id=c.project_id
        WHERE p.identifier=? AND p.status=1 AND c.public_id=? AND c.active=TRUE
        AND EXISTS (SELECT 1 FROM enabled_modules WHERE project_id=p.id AND name='repository')""",
                     (project, public)).fetchone()
    return row


def _stamp(value):
    return value.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")


def receive(database, key, project, public, headers, body):
    with delivery_snapshot(database) as db:
        first = _find(db, project, public)
        require(first, 404)
    verified = _verified(first, key, headers, body)
    with delivery_snapshot(database, writing=True) as db:
        c = _find(db, project, public)
        require(c and all(c[k] == first[k] for k in first.keys() if k != "secret_ciphertext"), 503)
        require(_verified(c, key, headers, body) == verified, 503)
        uid, digest, replay, event = verified
        cid = c["id"]
        existing = db.execute("""SELECT body_sha256,replay_key FROM git_host_deliveries
            WHERE git_host_connection_id=? AND delivery_id=?""", (cid, uid)).fetchone()
        if existing and existing[0] != digest:
            raise Refused(409)
        if db.execute("SELECT 1 FROM git_host_deliveries WHERE git_host_connection_id=? AND replay_key=?",
                      (cid, replay)).fetchone():
            return 200
        require(not existing, 409)
        if event:
            identity, bound = binding(db, c)
            require(bound and identity, 503)
        now = datetime.now(UTC)
        push = event if event and "ref" in event else {}
        delivery = db.execute("""INSERT INTO git_host_deliveries
            (git_host_connection_id,delivery_id,body_sha256,replay_key,received_at,sync_status,ref,before_sha,after_sha)
            VALUES(?,?,?,?,?,?,?,?,?)""", (cid, uid, digest, replay, _stamp(now), "pending" if push else "ignored",
                                          push.get("ref"), push.get("before_sha"), push.get("after_sha"))).lastrowid
        if event and not push:
            eid = db.execute("""INSERT INTO git_host_change_request_events
                (git_host_connection_id,git_host_delivery_id,number,title,state,action,url,event_at,latest_signal_at)
                VALUES(?,?,?,?,?,?,?,?,?)""", (cid, delivery, event["number"], event["title"], event["state"],
                                               event["action"], event["url"], _stamp(event["event_at"]),
                                               _stamp(max(now, event["event_at"])))).lastrowid
            db.execute("""INSERT INTO git_host_change_request_refresh_requests
                (git_host_connection_id,git_host_change_request_event_id,number,run_id,db_identity_sha256,enqueued_at,status,attempt_count)
                VALUES(?,?,?,?,?,?,'pending',0)""", (cid, eid, event["number"], str(uuid.uuid4()), identity, _stamp(now)))
        return 202
