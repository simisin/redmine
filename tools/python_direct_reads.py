# SPDX-License-Identifier: GPL-2.0-or-later
"""Render eligible project and reference APIs without a Rails round trip."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from email.utils import formatdate
import hashlib
from pathlib import Path
import re
import sqlite3
import time
import uuid

from python_catalog import ApiDisabled, ENUMERATIONS, LoginRequired, catalog_document, public_snapshot
from python_core_auth import Caller, InvalidCredential, recent_key_snapshot
from python_core_filter_arrays import InvalidProjectQuery
from python_core_issues import (
    ISSUE_PATH, RELATION_PATH, IssueQuery, QueryCatalog, issue_document, query_document, relation_document,
)
from python_core_memberships import MEMBERSHIP_PATH, ROLE_PATH, MembershipQuery, membership_document, role_document
from python_core_projects import PROJECT_PATH, ProjectNotFound, ProjectQuery, ProjectUnavailable, project_document
from python_core_queries import QUERY_PATH
from python_core_resources import RESOURCE_PATH, ResourceQuery, resource_document
from python_core_time_entries import TIME_PATH, TimeEntryQuery, time_entry_document
from python_core_wiki import WIKI_PATH, WikiQuery, WikiRedirect, encoded_wiki_path, wiki_document
from python_project_route import _owned_file, _sqlite_file


MAX_BODY_BYTES = 64 * 1024
_CATALOG = {
    f"/{prefix}{name}.{fmt}".encode(): (name, fmt)
    for prefix, names in (("", ("issue_statuses", "trackers")), ("enumerations/", ENUMERATIONS))
    for name in names for fmt in ("json", "xml")
}
_SECURITY = {
    b"x-frame-options": b"SAMEORIGIN",
    b"x-xss-protection": b"1; mode=block",
    b"x-content-type-options": b"nosniff",
    b"x-download-options": b"noopen",
    b"x-permitted-cross-domain-policies": b"none",
    b"referrer-policy": b"strict-origin-when-cross-origin",
}


_REQUEST_HEADERS = frozenset({
    b"host", b"x-redmine-api-key", b"x-redmine-nometa", b"accept", b"accept-encoding", b"accept-language", b"user-agent",
    b"connection", b"cache-control", b"pragma", b"if-none-match", b"content-length",
    b"sec-fetch-dest", b"sec-fetch-mode", b"sec-fetch-site", b"sec-fetch-user",
    b"sec-ch-ua", b"sec-ch-ua-mobile", b"sec-ch-ua-platform", b"upgrade-insecure-requests",
})
_CODINGS = {b"identity", b"gzip", b"deflate", b"br", b"zstd"}
_ETAG = re.compile(rb'W/"[0-9a-f]{32}"')
_ACCEPT_ITEM = re.compile(
    rb"([a-z0-9.+-]+/(?:[a-z0-9.+-]+|[*])|[*]/[*])"
    rb"(?:; *q=(1(?:[.]0{1,3})?|0[.][0-9]{1,3}))?"
)


def _accepts(value: bytes, media: bytes) -> bool:
    # Keep exclusions and other parameters on Rails. A browser may prefer
    # HTML while still accepting the representation selected by the suffix.
    accepted = False
    for item in value.lower().split(b","):
        match = _ACCEPT_ITEM.fullmatch(item.strip(b" "))
        if not match or (match[2] is not None and float(match[2]) == 0):
            return False
        accepted |= match[1] in (media, b"application/*", b"*/*")
    return accepted


def _canonical_id(value: str) -> bool:
    return not value.startswith("0") and int(value) <= 2**63 - 1


Selection = ProjectQuery | MembershipQuery | IssueQuery | TimeEntryQuery | QueryCatalog | ResourceQuery | WikiQuery | None


def _project_key(key: str | None) -> None:
    if key and (key in ("new", "autocomplete", "bulk_destroy") or key != key.lower()
                or key.isdigit() and not _canonical_id(key)):
        raise InvalidProjectQuery


def _resource_selection(resource: re.Match[str], query: bytes, nometa: bool) -> tuple[str, ResourceQuery]:
    _project_key(resource["key"])
    detail = resource["category"] or resource["version"]
    if (detail and not _canonical_id(detail)) or (nometa and (detail or resource["index"] == "wiki/index")):
        raise InvalidProjectQuery
    xml = resource["format"] == "xml"
    if resource["index"] == "versions":
        counter = "project_versions_index_xml" if xml else "versions"
    elif resource["index"] == "issue_categories":
        counter = "issue_categories_index_xml" if xml else "issue_categories"
    elif resource["index"] == "wiki/index":
        counter = "wiki_index_xml" if xml else "wiki_index"
    else:
        counter = "version_detail" if resource["version"] else "issue_category_detail"
        if xml:
            counter += "_xml"
    return counter, ResourceQuery.parse(resource, query, nometa)


def _wiki_selection(wiki: re.Match[str], path: bytes, query: bytes, nometa: bool) -> tuple[str, WikiQuery]:
    _project_key(wiki["key"])
    # Only the title may require percent encoding. Match the decoded ASGI path
    # to the canonical bytes before looking up a page or revision.
    if nometa or re.search(r"[%?#]", wiki["title"] or "") or encoded_wiki_path(wiki) != path:
        raise InvalidProjectQuery
    selection = WikiQuery.parse(wiki, query, strict=True)
    if selection.version:
        if not _canonical_id(selection.version):
            raise InvalidProjectQuery
        counter = "wiki_revision"
    else:
        counter = "wiki_detail" if wiki["title"] else "wiki_start"
    return counter + ("_xml" if wiki["format"] == "xml" else ""), selection


def _selection(path: bytes, route: str, query: bytes, nometa: bool) -> tuple[str, Selection]:
    """Keep URL parameters bound to the route and out of the legacy approval protocol."""
    if len(query) > 8192 or re.search(rb"%(?![0-9a-fA-F]{2})|%(?:00|0a|0d)", query, re.I):
        raise InvalidProjectQuery
    wiki = WIKI_PATH.fullmatch(route)
    if wiki:
        return _wiki_selection(wiki, path, query, nometa)
    if route != path.decode("ascii"):
        raise InvalidProjectQuery
    resource = RESOURCE_PATH.fullmatch(route)
    if resource:
        return _resource_selection(resource, query, nometa)
    catalog = QUERY_PATH.fullmatch(route)
    if catalog:
        counter = "queries_xml" if catalog[1] == "xml" else "queries_index"
        return counter, QueryCatalog.parse(catalog[1], query, nometa)
    project = PROJECT_PATH.fullmatch(route)
    member = MEMBERSHIP_PATH.fullmatch(route)
    issue = ISSUE_PATH.fullmatch(route)
    time_entry = TIME_PATH.fullmatch(route)
    match = project or member or issue or time_entry
    if match:
        key = match["key"]
        _project_key(key)
        xml = match["format"] == "xml"
        if project:
            if key and nometa:
                raise InvalidProjectQuery
            if key:
                counter = "project_detail_xml" if xml else "project"
            else:
                counter = "projects_xml" if xml else "projects_index"
            return counter, ProjectQuery.parse(project, query, nometa)
        if match["id"] and (nometa or not _canonical_id(match["id"])):
            raise InvalidProjectQuery
        if time_entry:
            counter = "project_time_entry_index" if key else "time_entry_index"
            if time_entry["id"]:
                counter = "time_entry_detail"
            return counter + ("_xml" if xml else ""), TimeEntryQuery.parse(time_entry, query, nometa)
        if issue:
            counter = "project_issue_index" if key else "issue_index"
            if issue["id"]:
                counter = "issue_detail"
            return counter + ("_xml" if xml else ""), IssueQuery.parse(issue, query, nometa)
        if not member:
            raise InvalidProjectQuery
        counter = "membership_detail" if member["id"] else "memberships_index"
        return counter + ("_xml" if xml else ""), MembershipQuery.parse(member, query, nometa)

    if query or nometa:
        raise InvalidProjectQuery
    relation = RELATION_PATH.fullmatch(route)
    if relation:
        if not _canonical_id(relation["issue"] or relation["id"]):
            raise InvalidProjectQuery
        if relation["issue"]:
            counter = "issue_relations_index_xml" if relation["format"] == "xml" else "issue_relations"
        else:
            counter = "issue_relation_detail_xml" if relation["format"] == "xml" else "issue_relation_detail"
        return counter, None
    return _reference_counter(path), None


def _reference_counter(target: bytes) -> str:
    if target in _CATALOG:
        name, fmt = _CATALOG[target]
        if name == "issue_statuses":
            return "issue_status" if fmt == "json" else "issue_status_xml"
        if name == "trackers" and fmt == "xml":
            return "tracker_xml"
        return name if fmt == "json" else name + "_xml"
    role = ROLE_PATH.fullmatch(target.decode("ascii"))
    if not role or (role["id"] and not _canonical_id(role["id"])):
        raise InvalidProjectQuery
    return ("role_detail_" if role["id"] else "roles_") + role["format"]


@dataclass(frozen=True)
class ReferenceRequest:
    path: bytes
    counter: str
    selection: Selection = field(repr=False)
    origin: str
    language: bytes = field(repr=False)
    head: bool
    validator: bytes | None
    api_key: bytes | None = field(default=None, repr=False)

    def response(self, headers: list[tuple[bytes, bytes]], body: bytes) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
        # Rack::ConditionalGet compares the complete emitted weak tag.
        if self.validator is not None and self.validator == dict(headers)[b"etag"]:
            return 304, [(k, v) for k, v in headers if k not in (b"content-type", b"content-length")], b""
        if self.head:
            # In the supported Rails stack Rack::ContentLength sees the empty
            # Rack::Head body. The ETag still describes the GET representation.
            return 200, [(k, b"0" if k == b"content-length" else v) for k, v in headers], b""
        return 200, headers, body


def _document(db: sqlite3.Connection, request: ReferenceRequest, caller: Caller | None) -> bytes:
    if isinstance(request.selection, ResourceQuery):
        return resource_document(db, request.selection, caller, request.language)
    if isinstance(request.selection, WikiQuery):
        result = wiki_document(db, request.selection, caller, request.origin, None, request.language)
        if isinstance(result, WikiRedirect):
            raise ProjectUnavailable
        return result
    if isinstance(request.selection, QueryCatalog):
        return query_document(db, request.selection, caller)
    if isinstance(request.selection, TimeEntryQuery):
        return time_entry_document(db, request.selection, caller, request.language)
    if isinstance(request.selection, IssueQuery):
        return issue_document(db, request.selection, caller, request.origin, None, request.language)
    if isinstance(request.selection, ProjectQuery):
        return project_document(db, request.selection, caller, request.language)
    if isinstance(request.selection, MembershipQuery):
        return membership_document(db, request.selection, caller, request.language)
    if request.path in _CATALOG:
        return catalog_document(db, *_CATALOG[request.path], supervised=True)
    path = request.path.decode("ascii")
    relation = RELATION_PATH.fullmatch(path)
    if relation:
        return relation_document(db, relation, caller)
    route = ROLE_PATH.fullmatch(path)
    if route is None:
        raise ValueError("Unknown reference target")
    return role_document(db, route, caller, request.language, ordinary_only=True)


def _render(database: Path, request: ReferenceRequest) -> bytes:
    # Never retry a failed authenticated read as anonymous in the supervisor.
    if request.api_key is not None:
        with recent_key_snapshot(database, request.api_key) as (db, caller):
            return _document(db, request, caller)
    with public_snapshot(database) as db:
        user = db.execute("SELECT lastname FROM users WHERE type='AnonymousUser' LIMIT 1").fetchone()
        if user is None or user["lastname"] != "Anonymous":
            raise ValueError("Unsupported anonymous principal")
        return _document(db, request, None)


def _stable(target: bytes, body: bytes, digest: bytes) -> dict[bytes, bytes]:
    media_type = b"application/json" if target.endswith(b".json") else b"application/xml"
    return {
        **_SECURITY,
        b"content-type": media_type + b"; charset=utf-8",
        b"content-length": str(len(body)).encode("ascii"),
        b"cache-control": b"max-age=0, private, must-revalidate",
        b"etag": b'W/"' + digest.hex()[:32].encode("ascii") + b'"',
    }


class DirectReads:
    """Bound to one protected boot and one idle WAL connection on the event loop."""

    def __init__(self, database: Path, reader: sqlite3.Connection):
        self.database = database
        self.reader = reader
        self._identity = _sqlite_file(database)
        self._paths = (database, Path(f"{database}-wal"), Path(f"{database}-shm"))
        # Never wait for a writer on the event loop. A busy observer disables direct reads.
        reader.execute("PRAGMA busy_timeout = 0")
        reader.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)

    @staticmethod
    def classify(method: str, target: bytes, path: object, body: bytes, more: bool,
                headers: list[tuple[bytes, bytes]], host: bytes) -> ReferenceRequest | None:
        """Admit only direct Python reads. Never use this profile for private Rails approvals."""
        raw_path, separator, query = target.partition(b"?")
        if (method not in ("GET", "HEAD") or body or more or not target.isascii()
                or not isinstance(path, str) or (separator and not query)):
            return None
        values = dict(headers)
        if (len(values) != len(headers) or values.keys() - _REQUEST_HEADERS
                or values.get(b"host") != host or values.get(b"content-length", b"0") != b"0"
                or values.get(b"connection", b"close").lower() not in (b"keep-alive", b"close")
                or values.get(b"cache-control", b"no-cache").lower() not in (b"no-cache", b"max-age=0")
                or values.get(b"pragma", b"no-cache").lower() != b"no-cache"):
            return None
        media = b"application/json" if raw_path.endswith(b".json") else b"application/xml"
        if not _accepts(values.get(b"accept", b"*/*"), media):
            return None
        # This service serves identity only. Standard compression offers
        # still permit identity. Delegate weighted or wildcard offers.
        codings = values.get(b"accept-encoding", b"identity").lower().split(b",")
        if any(coding.strip(b" ") not in _CODINGS for coding in codings):
            return None
        validator = values.get(b"if-none-match")
        if validator is not None and not _ETAG.fullmatch(validator):
            return None
        key = values.get(b"x-redmine-api-key")
        if key is not None and not re.fullmatch(rb"[0-9a-f]{40}", key):
            return None
        try:
            counter, selection = _selection(raw_path, path, query, b"x-redmine-nometa" in values)
        except (InvalidProjectQuery, UnicodeEncodeError):
            return None
        origin = "https://" + host.decode("ascii").removesuffix(":443")
        return ReferenceRequest(raw_path, counter, selection, origin, values.get(b"accept-language", b""),
                                method == "HEAD", validator, key)

    def login_denial(self) -> tuple[int, list[tuple[bytes, bytes]]] | None:
        """Reject a successful fallback if Rails still has a stale login setting."""
        try:
            rows = self.reader.execute(
                "SELECT name, value FROM settings WHERE name IN ('login_required', 'rest_api_enabled') LIMIT 3"
            ).fetchall()
        except sqlite3.Error as error:
            raise OSError("Cannot verify anonymous login policy") from error
        settings = dict(rows)
        if len(settings) != len(rows):
            raise OSError("Ambiguous anonymous login policy")
        if settings.get("login_required", "0") == "0":
            return None
        headers = [*_SECURITY.items(), (b"cache-control", b"no-store"), (b"content-length", b"0")]
        if settings.get("rest_api_enabled") == "1":
            headers.append((b"www-authenticate", b'Basic realm="Redmine API"'))
            return 401, headers
        return 403, headers

    def _version(self) -> int | None:
        if len(self._identity) != 3:
            return None
        if tuple(_owned_file(path) for path in self._paths) != self._identity:
            raise OSError("Supervised SQLite files changed")
        try:
            if not self.reader.in_transaction:
                return self.reader.execute("PRAGMA data_version").fetchone()[0]
        except sqlite3.Error:
            pass
        return None

    async def read(self, request: ReferenceRequest, timeout: float) -> tuple[list[tuple[bytes, bytes]], bytes] | None:
        started = time.monotonic()
        version = self._version()
        if version is None:
            return None
        try:
            body = await asyncio.wait_for(asyncio.to_thread(_render, self.database, request), timeout)
        except (ApiDisabled, InvalidCredential, InvalidProjectQuery, LoginRequired, ProjectNotFound,
                ProjectUnavailable, sqlite3.Error, OSError, ValueError, OverflowError, TypeError):
            return None
        if len(body) > MAX_BODY_BYTES or self._version() != version:
            return None
        headers = _stable(request.path, body, hashlib.sha256(body).digest())
        headers[b"date"] = formatdate(usegmt=True).encode("ascii")
        headers[b"x-request-id"] = str(uuid.uuid4()).encode("ascii")
        headers[b"x-runtime"] = f"{time.monotonic() - started:.6f}".encode("ascii")
        return list(headers.items()), body
