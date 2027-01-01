# SPDX-License-Identifier: GPL-2.0-or-later
"""Private incoming mail service for a trusted sender-verifying relay."""

import asyncio
from base64 import b64encode
from contextlib import ExitStack
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
from urllib.parse import unquote_to_bytes

from python_catalog import ApiDisabled, _snapshot
from python_core_auth import InvalidCredential
from python_core_field_forms import InvalidField
from python_core_incoming_archive import load_archive
from python_core_incoming_writes import DEFAULTS, OPERATIONS, deliver
from python_core_projects import InvalidProjectQuery, ProjectNotFound, ProjectUnavailable
from python_core_server import ServerDatabase, configured_database

PARSER = ("preferred_body_part", "body_delimiters", "enable_regex_delimiters",
          "excluded_filenames", "enable_regex_excluded_filenames")
SETTINGS = ("mail_from", *("mail_handler_" + name for name in ("api_key", "api_enabled", *PARSER)))
FIELDS = {"key", "email", "allow_override", "unknown_user", "default_group", "no_account_notice", "no_notification",
          "no_permission_check", "project_from_subaddress", *(f"issue[{k}]" for k in DEFAULTS)}
FORM = b"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Incoming mail</title>
<h1>Submit a verified email</h1><form method="post" action="/mail_handler" autocomplete="off">
<label>Service key <input type="password" name="key" required></label>
<label>Raw email <textarea name="email" rows="18" cols="80" required></textarea></label>
<button>Submit</button></form></html>"""


class Refused(Exception):
    pass


def check(condition, status=400):
    if not condition:
        raise Refused(status)


def settings(db, key):
    values = {}
    marks = ",".join("?" for _ in SETTINGS)
    for name, value in db.execute(f"SELECT name,value FROM settings WHERE name IN ({marks})", SETTINGS):
        check(name in SETTINGS and name not in values, 403)
        values[name] = value or ""
    expected = values.get("mail_handler_api_key", "")
    check(values.get("mail_handler_api_enabled") == "1" and expected.strip() and
          hmac.compare_digest(key, expected.encode()), 403)
    return values


def parse(raw, values):
    options = {name: values.get("mail_handler_" + name, "") for name in PARSER}
    payload = json.dumps([b64encode(raw).decode("ascii"), options]).encode()
    try:
        result = subprocess.run([sys.executable, "-I", "-B", "-S", str(Path(__file__).with_name(
            "python_core_incoming_mime.py"))], input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=7, env={"LC_ALL": "C.UTF-8"}, check=False)
    except subprocess.TimeoutExpired as error:
        raise Refused(422) from error
    check(result.returncode == 0, 422)
    message = json.loads(result.stdout)
    check(len(message["body"].encode()) <= 32768 and "\x00" not in message["body"] + message["subject"], 422)
    return message


def unquote(value):
    # Avoid building a list of millions of fragments for percent-encoded binaries.
    check(not re.search(rb"%(?![a-fA-F0-9]{2})", value))
    decoded = bytearray()
    start = 0
    while start < len(value):
        end = min(start + 65536, len(value))
        if (index := value.rfind(b"%", end - 2, end)) >= 0:
            end = index
        decoded.extend(unquote_to_bytes(value[start:end].replace(b"+", b" ")))
        start = end
    return bytes(decoded)


def arguments(body, keys):
    fields = {}
    try:
        for field in body.split(b"&", len(FIELDS)) if body else ():
            name, _, value = field.partition(b"=")
            check(len(name) <= 100)
            name = unquote(name).decode("ascii")
            check(name in FIELDS and name not in fields)
            check(name == "email" or len(value) <= 4096, 413)
            fields[name] = unquote(value)
        if "key" in fields:
            keys.append(fields.pop("key"))
        check(len(keys) == 1 and keys[0].strip() and len(keys[0]) <= 255, 403)
        raw = fields.pop("email", b"")
        check(len(raw) <= 8 << 20, 413)
        return keys[0], raw, {k: v.decode() for k, v in fields.items()}
    except UnicodeError as error:
        raise Refused(400) from error


class Incoming:
    def __init__(self, database, host, files=None, *, rails_archive=None):
        if isinstance(database, ServerDatabase) and not database.writer:
            raise ValueError("Configure a dedicated incoming mail writer")
        self.database, self.host, self.files = database, host.lower().encode("ascii"), files
        self.archive = load_archive(rails_archive) if rails_archive is not None else {}
        self.busy = threading.Lock()

    def transaction(self, operation=None):
        return _snapshot(self.database, anonymous=False, record_token_use=False, operation=operation, incoming=True)

    def dispatch(self, submitting, body, keys):
        key, raw, options = arguments(body, keys)
        with self.transaction() as db:
            initial = settings(db, key)
        if not submitting:
            check(not raw and not options)
            return 200, FORM
        check(raw and options.get("no_permission_check", "") in ("", "0")
              and options.get("unknown_user", "") in ("", "ignore")
              and options.get("no_notification", "") in ("", "0", "1"), 422)
        message = parse(raw, initial)
        # FileChanges must see rollback after the write transaction unwinds.
        with ExitStack() as stack, self.transaction(OPERATIONS[message["target"][0]]) as db:
            check(settings(db, key) == initial, 403)
            deliver(db, stack, self.database, self.files, message, options, initial.get("mail_from", ""), self.archive)
        return 201, b""

    async def request(self, scope, receive):
        def header(name):
            return [v for k, v in scope["headers"] if k.lower() == name]

        check(scope["path"] == "/mail_handler", 404)
        check(scope["method"] in ("POST", "GET"), 405)
        check([h.lower() for h in header(b"host")] == [self.host])
        check(not any(header(k) for k in (b"cookie", b"authorization", b"x-redmine-api-key")), 403)
        check(header(b"origin") in ([], [b"https://" + self.host])
              and header(b"sec-fetch-site") in ([], [b"same-origin"], [b"none"]), 403)
        check(not header(b"transfer-encoding") and not header(b"content-encoding"))
        submitting = scope["method"] == "POST"
        body = scope.get("query_string", b"")
        lengths = header(b"content-length")
        if submitting:
            check(not body and len(lengths) == 1 and re.fullmatch(rb"[0-9]{1,8}", lengths[0]))
            length = int(lengths[0])
            check(length <= 25 << 20, 413)
            check([v.partition(b";")[0].strip().lower() for v in header(b"content-type")] ==
                  [b"application/x-www-form-urlencoded"], 415)
            body = bytearray()
            async with asyncio.timeout(15):
                while True:
                    event = await receive()
                    check(event["type"] == "http.request")
                    body.extend(event.get("body", b""))
                    check(len(body) <= length)
                    if not event.get("more_body"):
                        break
            check(len(body) == length)
        else:
            check(lengths in ([], [b"0"]) and not body)
        return submitting, bytes(body), header(b"x-redmine-mail-handler-api-key")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                event = await receive()
                if event["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
                await send({"type": "lifespan.startup.complete"})
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        try:
            check(self.busy.acquire(blocking=False), 503)
            try:
                args = await self.request(scope, receive)
                task = asyncio.create_task(asyncio.to_thread(self.dispatch, *args))
            except BaseException:
                self.busy.release()
                raise
            # Client cancellation cannot stop a synchronous database write.
            task.add_done_callback(lambda _: self.busy.release())
            status, body = await asyncio.shield(task)
        except Refused as error:
            status, body = error.args[0], b""
        except (InvalidProjectQuery, InvalidCredential, InvalidField, ProjectUnavailable, ProjectNotFound):
            status, body = 422, b""
        except (ApiDisabled, OSError, sqlite3.Error, ValueError, LookupError):
            status, body = 503, b""
        headers = [(b"cache-control", b"private, no-store"), (b"content-type", b"text/html; charset=utf-8"),
                   (b"content-length", str(len(body)).encode()), (b"referrer-policy", b"no-referrer"),
                   (b"content-security-policy", b"default-src 'none'; form-action 'self'; frame-ancestors 'none'")]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})


def create_app():
    prefix = "REDMINE_PYTHON_INCOMING_"
    files = os.getenv(prefix + "FILES")
    archive = os.getenv(prefix + "RAILS_ARCHIVE")
    return Incoming(configured_database(prefix=prefix), os.environ[prefix + "HOST"], Path(files) if files else None,
                    rails_archive=Path(archive) if archive is not None else None)
