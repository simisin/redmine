# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the opt-in front controller against a real private Unix backend."""

import ast
from collections import Counter
import asyncio
import hashlib
import json
import os
import re
import socket
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, closing
from email.utils import parsedate_to_datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import uvicorn
from websockets.asyncio.server import unix_serve
from websockets.exceptions import ConnectionClosed

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_front_controller import (
    DOCUMENT_CATEGORIES_XML_PATH,
    DOCUMENT_CATEGORIES_XML_PREFIX,
    TIME_ENTRY_ACTIVITIES_XML_PATH,
    TIME_ENTRY_ACTIVITIES_XML_PREFIX,
    ISSUE_PRIORITIES_XML_PREFIX,
    ISSUE_PRIORITIES_XML_PREFLIGHT_HEADER,
    ISSUE_PRIORITIES_XML_ANONYMOUS_ID_HEADER,
    ISSUE_PRIORITIES_XML_COUNT_HEADER,
    ISSUE_PRIORITIES_XML_DIGEST_HEADER,
    ROLE_DETAIL_XML_PREFLIGHT_HEADER,
    ROLE_DETAIL_XML_ANONYMOUS_ID_HEADER,
    ROLE_DETAIL_XML_ROLE_ID_HEADER,
    ROLE_DETAIL_XML_DIGEST_HEADER,
    MEMBERSHIPS_INDEX_PREFLIGHT_HEADER,
    MEMBERSHIPS_INDEX_PROJECT_ID_HEADER,
    MEMBERSHIPS_INDEX_ADMIN_ID_HEADER,
    MEMBERSHIPS_INDEX_DIGEST_HEADER,
    QUERIES_INDEX_PREFLIGHT_HEADER,
    QUERIES_INDEX_ANONYMOUS_ID_HEADER,
    QUERIES_INDEX_COUNT_HEADER,
    QUERIES_INDEX_DIGEST_HEADER,
    EMPTY_SEARCH_PREFLIGHT_HEADER,
    empty_search_json,
    USERS_DETAIL_PREFLIGHT_HEADER,
    USERS_DETAIL_USER_ID_HEADER,
    USERS_DETAIL_ANONYMOUS_ID_HEADER,
    USERS_DETAIL_DIGEST_HEADER,
    MY_ACCOUNT_PREFIX,
    MY_ACCOUNT_PREFLIGHT_HEADER,
    MY_ACCOUNT_USER_ID_HEADER,
    MY_ACCOUNT_DIGEST_HEADER,
    PROJECTS_INDEX_PREFLIGHT_HEADER,
    PROJECTS_INDEX_IDS_HEADER,
    PROJECTS_INDEX_COUNT_HEADER,
    PROJECTS_INDEX_DIGEST_HEADER,
    CUSTOM_FIELDS_INDEX_PREFLIGHT_HEADER,
    CUSTOM_FIELDS_INDEX_ADMIN_ID_HEADER,
    CUSTOM_FIELDS_INDEX_IDS_HEADER,
    CUSTOM_FIELDS_INDEX_COUNT_HEADER,
    CUSTOM_FIELDS_INDEX_DIGEST_HEADER,
    USERS_INDEX_PREFLIGHT_HEADER,
    USERS_INDEX_ADMIN_ID_HEADER,
    USERS_INDEX_IDS_HEADER,
    USERS_INDEX_COUNT_HEADER,
    USERS_INDEX_OFFSET_HEADER,
    USERS_INDEX_LIMIT_HEADER,
    USERS_INDEX_DIGEST_HEADER,
    ISSUE_DETAIL_PREFLIGHT_HEADER,
    ISSUE_DETAIL_ISSUE_ID_HEADER,
    ISSUE_DETAIL_PROJECT_ID_HEADER,
    ISSUE_DETAIL_ANONYMOUS_ID_HEADER,
    ISSUE_DETAIL_ROLE_ID_HEADER,
    ISSUE_DETAIL_DIGEST_HEADER,
    ISSUE_INDEX_JSON_PATH,
    ISSUE_INDEX_PREFLIGHT_HEADER,
    ISSUE_INDEX_IDS_HEADER,
    ISSUE_INDEX_COUNT_HEADER,
    ISSUE_INDEX_ANONYMOUS_ID_HEADER,
    ISSUE_INDEX_ROLE_ID_HEADER,
    ISSUE_INDEX_DIGEST_HEADER,
    PROJECT_ISSUE_INDEX_PREFIX,
    PROJECT_ISSUE_INDEX_PREFLIGHT_HEADER,
    ProjectIssueIndexOwnerUnavailable,
    TIME_ENTRY_INDEX_JSON_PATH,
    TIME_ENTRY_INDEX_PREFLIGHT_HEADER,
    TIME_ENTRY_INDEX_IDS_HEADER,
    TIME_ENTRY_INDEX_COUNT_HEADER,
    TIME_ENTRY_INDEX_ANONYMOUS_ID_HEADER,
    TIME_ENTRY_INDEX_ROLE_ID_HEADER,
    TIME_ENTRY_INDEX_DIGEST_HEADER,
    FILES_INDEX_PREFIX,
    FILES_INDEX_PREFLIGHT_HEADER,
    FilesIndexShadowUnavailable,
    ATTACHMENT_METADATA_PREFIX,
    ATTACHMENT_METADATA_PREFLIGHT_HEADER,
    AttachmentMetadataShadowUnavailable,
    NEWS_GLOBAL_INDEX_JSON_PATH,
    NEWS_GLOBAL_INDEX_HEADER_PREFIX,
    NEWS_GLOBAL_INDEX_PREFLIGHT_HEADER,
    NEWS_GLOBAL_INDEX_IDS_HEADER,
    NEWS_GLOBAL_INDEX_COUNT_HEADER,
    NEWS_GLOBAL_INDEX_PROJECT_ID_HEADER,
    NEWS_GLOBAL_INDEX_ANONYMOUS_ID_HEADER,
    NEWS_GLOBAL_INDEX_GROUP_ID_HEADER,
    NEWS_GLOBAL_INDEX_ROLE_ID_HEADER,
    NEWS_GLOBAL_INDEX_ROLE_DIGEST_HEADER,
    NEWS_GLOBAL_INDEX_DIGEST_HEADER,
    NEWS_GLOBAL_INDEX_XML_PREFLIGHT_HEADER,
    NEWS_GLOBAL_INDEX_XML_COUNT_HEADER,
    NEWS_GLOBAL_INDEX_XML_PROJECT_ID_HEADER,
    NEWS_GLOBAL_INDEX_XML_DIGEST_HEADER,
    WIKI_INDEX_XML_PREFLIGHT_HEADER,
    WIKI_INDEX_XML_PROJECT_ID_HEADER,
    WIKI_INDEX_XML_WIKI_ID_HEADER,
    WIKI_INDEX_XML_IDS_HEADER,
    WIKI_INDEX_XML_COUNT_HEADER,
    WIKI_INDEX_XML_DIGEST_HEADER,
    WIKI_INDEX_PREFLIGHT_HEADER,
    WIKI_INDEX_PROJECT_ID_HEADER,
    WIKI_INDEX_WIKI_ID_HEADER,
    WIKI_INDEX_IDS_HEADER,
    WIKI_INDEX_COUNT_HEADER,
    WIKI_INDEX_DIGEST_HEADER,
    WIKI_PRIVATE_INDEX_PREFLIGHT_HEADER,
    WIKI_PRIVATE_INDEX_ADMIN_ID_HEADER,
    WIKI_PRIVATE_INDEX_PROJECT_ID_HEADER,
    WIKI_PRIVATE_INDEX_WIKI_ID_HEADER,
    WIKI_PRIVATE_INDEX_IDS_HEADER,
    WIKI_PRIVATE_INDEX_COUNT_HEADER,
    WIKI_PRIVATE_INDEX_DIGEST_HEADER,
    WIKI_DETAIL_PREFLIGHT_HEADER,
    WIKI_DETAIL_PROJECT_ID_HEADER,
    WIKI_DETAIL_WIKI_ID_HEADER,
    WIKI_DETAIL_PAGE_ID_HEADER,
    WIKI_DETAIL_CONTENT_ID_HEADER,
    WIKI_DETAIL_AUTHOR_ID_HEADER,
    WIKI_DETAIL_DIGEST_HEADER,
    WIKI_REVISION_PREFLIGHT_HEADER,
    WIKI_REVISION_PROJECT_ID_HEADER,
    WIKI_REVISION_WIKI_ID_HEADER,
    WIKI_REVISION_PAGE_ID_HEADER,
    WIKI_REVISION_CONTENT_ID_HEADER,
    WIKI_REVISION_ROW_ID_HEADER,
    WIKI_REVISION_VERSION_HEADER,
    WIKI_REVISION_AUTHOR_ID_HEADER,
    WIKI_REVISION_DIGEST_HEADER,
    PROJECT_PREFLIGHT_HEADER,
    PROJECT_VERSION_DIGEST_HEADER,
    DOCUMENTS_PREFLIGHT_HEADER,
    DOCUMENT_DETAIL_PREFLIGHT_HEADER,
    DOCUMENT_DETAIL_DOCUMENT_ID_HEADER,
    DOCUMENT_DETAIL_PROJECT_ID_HEADER,
    DOCUMENT_DETAIL_CATEGORY_ID_HEADER,
    DOCUMENT_DETAIL_ADMIN_ID_HEADER,
    DOCUMENT_DETAIL_DIGEST_HEADER,
    NEWS_DETAIL_PREFLIGHT_HEADER,
    NEWS_DETAIL_PROJECT_ID_HEADER,
    NEWS_DETAIL_AUTHOR_ID_HEADER,
    NEWS_INDEX_PREFLIGHT_HEADER,
    NEWS_INDEX_PROJECT_ID_HEADER,
    NEWS_INDEX_ANONYMOUS_ID_HEADER,
    NEWS_INDEX_GROUP_ID_HEADER,
    NEWS_INDEX_ROLE_ID_HEADER,
    NEWS_INDEX_ROLE_DIGEST_HEADER,
    ISSUE_RELATIONS_PREFLIGHT_HEADER,
    ISSUE_RELATIONS_ISSUE_ID_HEADER,
    ISSUE_RELATIONS_PROJECT_ID_HEADER,
    ISSUE_RELATIONS_ADMIN_ID_HEADER,
    ISSUE_RELATION_DETAIL_PREFLIGHT_HEADER,
    ISSUE_RELATION_DETAIL_RELATION_ID_HEADER,
    ISSUE_RELATION_DETAIL_FROM_ID_HEADER,
    ISSUE_RELATION_DETAIL_TO_ID_HEADER,
    ISSUE_RELATION_DETAIL_PROJECT_ID_HEADER,
    ISSUE_RELATION_DETAIL_ADMIN_ID_HEADER,
    ISSUE_CATEGORIES_PREFLIGHT_HEADER,
    ISSUE_CATEGORY_DETAIL_PREFLIGHT_HEADER,
    ISSUE_CATEGORY_DETAIL_CATEGORY_ID_HEADER,
    ISSUE_CATEGORY_DETAIL_PROJECT_ID_HEADER,
    ISSUE_CATEGORY_DETAIL_ADMIN_ID_HEADER,
    ISSUE_CATEGORY_DETAIL_CATEGORY_DIGEST_HEADER,
    ISSUE_CATEGORY_DETAIL_PROJECT_DIGEST_HEADER,
    ISSUE_PRIORITIES_PREFLIGHT_HEADER,
    ISSUE_PRIORITIES_JSON_PATH,
    ISSUE_PRIORITIES_JSON_PREFIX,
    ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER,
    ISSUE_PRIORITIES_JSON_ANONYMOUS_ID_HEADER,
    ISSUE_PRIORITIES_JSON_COUNT_HEADER,
    ISSUE_PRIORITIES_JSON_DIGEST_HEADER,
    TIME_ENTRY_ACTIVITIES_PREFLIGHT_HEADER,
    TIME_ENTRY_ACTIVITIES_JSON_PATH,
    TIME_ENTRY_ACTIVITIES_JSON_PREFIX,
    TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER,
    TIME_ENTRY_ACTIVITIES_JSON_ANONYMOUS_ID_HEADER,
    TIME_ENTRY_ACTIVITIES_JSON_COUNT_HEADER,
    TIME_ENTRY_ACTIVITIES_JSON_DIGEST_HEADER,
    DOCUMENT_CATEGORIES_JSON_PATH,
    DOCUMENT_CATEGORIES_PREFLIGHT_HEADER,
    DOCUMENT_CATEGORIES_JSON_PREFIX,
    DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER,
    DOCUMENT_CATEGORIES_JSON_ANONYMOUS_ID_HEADER,
    DOCUMENT_CATEGORIES_JSON_COUNT_HEADER,
    DOCUMENT_CATEGORIES_JSON_DIGEST_HEADER,
    GROUPS_PREFLIGHT_HEADER,
    GROUP_DETAIL_PREFLIGHT_HEADER,
    ISSUE_STATUS_PREFLIGHT_HEADER,
    ISSUE_STATUS_JSON_PREFIX,
    ISSUE_STATUS_JSON_PREFLIGHT_HEADER,
    ISSUE_STATUS_JSON_ANONYMOUS_ID_HEADER,
    ISSUE_STATUS_JSON_COUNT_HEADER,
    ISSUE_STATUS_JSON_DIGEST_HEADER,
    ISSUE_STATUS_XML_PREFIX,
    ISSUE_STATUS_XML_PREFLIGHT_HEADER,
    ISSUE_STATUS_XML_ANONYMOUS_ID_HEADER,
    ISSUE_STATUS_XML_DIGEST_HEADER,
    TRACKER_XML_PREFIX,
    TRACKER_XML_PREFLIGHT_HEADER,
    TRACKER_XML_ANONYMOUS_ID_HEADER,
    TRACKER_XML_COUNT_HEADER,
    TRACKER_XML_DIGEST_HEADER,
    ROLES_XML_PREFIX,
    ROLES_XML_PREFLIGHT_HEADER,
    ROLES_XML_ANONYMOUS_ID_HEADER,
    ROLES_XML_COUNT_HEADER,
    ROLES_XML_DIGEST_HEADER,
    QUERIES_XML_PREFLIGHT_HEADER,
    QUERIES_XML_ANONYMOUS_ID_HEADER,
    QUERIES_XML_COUNT_HEADER,
    QUERIES_XML_DIGEST_HEADER,
    PROJECTS_XML_PREFLIGHT_HEADER,
    PROJECTS_XML_IDS_HEADER,
    PROJECTS_XML_COUNT_HEADER,
    PROJECTS_XML_DIGEST_HEADER,
    PROJECT_DETAIL_XML_PREFLIGHT_HEADER,
    PROJECT_DETAIL_XML_ID_HEADER,
    PROJECT_DETAIL_XML_DIGEST_HEADER,
    NEWS_DETAIL_XML_PREFLIGHT_HEADER,
    NEWS_DETAIL_XML_ID_HEADER,
    NEWS_DETAIL_XML_DIGEST_HEADER,
    PROJECT_NEWS_INDEX_XML_PREFLIGHT_HEADER,
    PROJECT_NEWS_INDEX_XML_ID_HEADER,
    PROJECT_NEWS_INDEX_XML_DIGEST_HEADER,
    ROLES_PREFLIGHT_HEADER,
    ROLE_DETAIL_PREFLIGHT_HEADER,
    ROLE_DETAIL_ROLE_ID_HEADER,
    ROLE_DETAIL_ADMIN_ID_HEADER,
    ROLE_DETAIL_DIGEST_HEADER,
    VERSIONS_PREFLIGHT_HEADER,
    VERSIONS_PROJECT_ID_HEADER,
    VERSIONS_ADMIN_ID_HEADER,
    VERSIONS_DIGEST_HEADER,
    VERSION_DETAIL_PREFLIGHT_HEADER,
    VERSION_DETAIL_VERSION_ID_HEADER,
    VERSION_DETAIL_PROJECT_ID_HEADER,
    VERSION_DETAIL_ADMIN_ID_HEADER,
    VERSION_DETAIL_DIGEST_HEADER,
    TIME_ENTRY_DETAIL_PREFLIGHT_HEADER,
    TIME_ENTRY_DETAIL_ENTRY_ID_HEADER,
    TIME_ENTRY_DETAIL_PROJECT_ID_HEADER,
    TIME_ENTRY_DETAIL_ADMIN_ID_HEADER,
    TIME_ENTRY_DETAIL_DIGEST_HEADER,
    MEMBERSHIP_DETAIL_PREFLIGHT_HEADER,
    MEMBERSHIP_DETAIL_MEMBER_ID_HEADER,
    MEMBERSHIP_DETAIL_PROJECT_ID_HEADER,
    MEMBERSHIP_DETAIL_ADMIN_ID_HEADER,
    MEMBERSHIP_DETAIL_DIGEST_HEADER,
    TRACKERS_PREFLIGHT_HEADER,
    TRACKER_JSON_PREFIX,
    TRACKER_JSON_PREFLIGHT_HEADER,
    TRACKER_JSON_ANONYMOUS_ID_HEADER,
    TRACKER_JSON_COUNT_HEADER,
    TRACKER_JSON_DIGEST_HEADER,
    ProxyLimits,
    ProxyUpstreamError,
    PythonFrontController as _PythonFrontController,
    FALLBACK_DATE_FIELD_BYTES,
    main as front_main,
    valid_public_host,
)
from python_issue_categories_route import issue_category_detail_json, issue_categories_json
from python_documents_route import documents_json
from python_news_route import news_detail_json
from python_news_index_route import news_index_json
from python_issue_relations_route import issue_relation_detail_json, issue_relations_json
from python_issue_route import issue_json_with_oracle, issue_scalars
from python_issue_detail_route import IssueDetailRouteUnavailable
from python_issue_index_shadow import IssueIndexShadowUnavailable
from python_news_global_index_shadow import NewsGlobalIndexShadowUnavailable
from python_time_entry_index_shadow import TimeEntryIndexShadowUnavailable
from python_issue_priorities_route import (
    _approval_digest as issue_priority_json_digest,
    issue_priorities_approved_json,
    issue_priorities_json_with_oracle,
)
from python_issue_priorities_xml_route import (
    _digest as issue_priority_xml_digest,
    issue_priorities_xml,
)
from python_enumerations_xml_route import (
    document_categories_xml,
    enumeration_xml_digest,
    time_entry_activities_xml,
)
from python_time_entry_activities_route import (
    _approval_digest as time_entry_activity_json_digest,
    time_entry_activities_approved_json,
    time_entry_activities_json,
    time_entry_activities_json_with_oracle,
)
from python_document_categories_route import (
    _approval_digest as document_category_json_digest,
    document_categories_approved_json,
    document_categories_json,
    document_categories_json_with_oracle,
)
from python_documents_route import _detail_digest, document_detail_json
from python_groups_route import group_detail_json, groups_json, groups_json_with_oracle
from python_issue_status_route import (
    _approval_digest as issue_status_json_digest,
    issue_status_approved_json,
    issue_status_json,
    issue_status_json_with_oracle,
)
from python_issue_status_xml_route import _digest as issue_status_xml_digest, issue_status_xml
from python_tracker_xml_route import _digest as tracker_xml_digest, tracker_xml
from python_roles_xml_route import _digest as roles_xml_digest, roles_xml
from python_role_detail_xml_route import _typed_digest as role_detail_xml_digest, role_detail_xml
from python_project_route import project_json, project_json_with_oracle, project_owned_json
from python_roles_route import _role_detail_digest, role_detail_json, roles_json
from python_versions_route import _digest as _versions_digest, version_detail_json, versions_json
from python_time_entry_detail_route import (
    _digest as _time_entry_detail_digest,
    time_entry_detail_json,
)
from python_membership_detail_route import (
    _digest as _membership_detail_digest,
    membership_detail_json,
)
from python_memberships_index_route import (
    _digest as _memberships_index_digest,
    memberships_index_json,
)
from python_queries_index_route import _digest as _queries_index_digest, queries_index_json
from python_queries_xml_route import queries_xml, queries_xml_digest
from python_projects_xml_route import (
    ProjectsXmlUnavailable,
    _digest as projects_xml_digest,
    projects_xml,
)
from python_project_detail_xml_route import (
    ProjectDetailXmlUnavailable,
    _digest as project_detail_xml_digest,
    project_detail_xml,
    _database_fingerprint as project_detail_xml_fingerprint,
    _shm_fingerprint as project_detail_xml_shm_fingerprint,
)
from python_news_detail_xml_route import (
    NewsDetailXmlUnavailable,
    _digest as news_detail_xml_digest,
    _database_fingerprint as news_detail_xml_fingerprint,
    _shm_fingerprint as news_detail_xml_shm_fingerprint,
    news_detail_xml,
)
from python_project_news_index_xml_route import (
    ProjectNewsIndexXmlUnavailable,
    _digest as project_news_index_xml_digest,
    project_news_index_xml,
)
from python_news_global_index_xml_route import (
    _digest as news_global_index_xml_digest,
    news_global_index_xml,
)
from python_project_versions_index_xml_route import (
    _digest as project_versions_index_xml_digest,
    project_versions_index_xml,
)
from python_project_files_index_xml_route import (
    _digest as project_files_index_xml_digest,
    project_files_index_xml,
)
from python_front_controller import (
    PROJECT_FILES_INDEX_XML_PREFLIGHT_HEADER,
    PROJECT_FILES_INDEX_XML_ID_HEADER,
    PROJECT_FILES_INDEX_XML_ANONYMOUS_ID_HEADER,
    PROJECT_FILES_INDEX_XML_ROLE_ID_HEADER,
    PROJECT_FILES_INDEX_XML_DIGEST_HEADER,
    PROJECT_VERSIONS_INDEX_XML_PREFLIGHT_HEADER,
    PROJECT_VERSIONS_INDEX_XML_ID_HEADER,
    PROJECT_VERSIONS_INDEX_XML_DIGEST_HEADER,
)
from python_custom_fields_route import CustomFieldsRouteUnavailable
from python_wiki_index_route import _digest as wiki_index_digest
from python_wiki_index_xml_route import wiki_index_xml
from python_project_documents_index_xml_route import project_documents_index_xml
sys.path.insert(0, str(ROOT / "python_tests"))
import test_python_wiki_index_route as wiki_fixture
import test_python_project_documents_index_xml_route as documents_xml_fixture
import test_python_document_detail_xml_route as document_detail_xml_fixture
import test_python_version_detail_xml_route as version_detail_xml_fixture
import test_python_issue_relation_detail_xml_route as issue_relation_detail_xml_fixture
import test_python_issue_relations_index_xml_route as issue_relations_index_xml_fixture
import test_python_issue_category_detail_xml_route as issue_category_detail_xml_fixture
import test_python_issue_categories_index_xml_route as issue_categories_index_xml_fixture
import test_python_news_global_index_xml_route as news_global_index_xml_fixture
from python_users_index_route import UsersIndexRouteUnavailable
from python_trackers_route import (
    CORE_FIELDS, _approval_digest as tracker_json_digest,
    tracker_approved_json, trackers_json, trackers_json_with_oracle,
)
class PythonFrontController(_PythonFrontController):
    """Keep legacy owner fixtures explicit while production defaults to Rails."""

    def __init__(self, **kwargs):
        self._test_admitted = True
        self._test_init_kwargs = kwargs.copy()
        super().__init__(**kwargs)

    def _owner_admitted(self):
        return self._test_admitted


class OversizedStream(httpx.AsyncByteStream):
    """Cross the real response limit by one byte without preallocating the whole body."""

    def __init__(self, limit):
        self.limit = limit
        self.sent = 0

    async def __aiter__(self):
        chunk = b"x" * (16 * 1024)
        while self.sent < self.limit:
            size = min(len(chunk), self.limit - self.sent)
            self.sent += size
            yield chunk[:size]
        self.sent += 1
        yield b"x"


class Backend:
    def __init__(self):
        self.requests = []
        self.websockets = []
        self.websocket_messages = []
        self.websocket_disconnects = []
        self.response_status = 201
        self.response_headers = [
            (b"set-cookie", b"one=1; Secure; HttpOnly"),
            (b"set-cookie", b"two=2; Secure; HttpOnly"),
            (b"content-type", b"text/plain"),
            (b"cache-control", b"private"),
        ]
        self.response_chunks = [b"hello", b" world"]
        self.scripted_responses = []
        self.http_callback = None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            body = bytearray()
            while True:
                event = await receive()
                body.extend(event.get("body", b""))
                if not event.get("more_body", False):
                    break
            self.requests.append(
                {
                    "method": scope["method"],
                    "raw_path": scope["raw_path"],
                    "query": scope["query_string"],
                    "headers": scope["headers"],
                    "body": bytes(body),
                }
            )
            if self.http_callback is not None:
                self.http_callback(self.requests[-1])
            if scope["raw_path"] == b"/delayed":
                await asyncio.sleep(0.1)
            if self.scripted_responses:
                response_status, response_headers, response_chunks = (
                    self.scripted_responses.pop(0)
                )
            else:
                response_status = self.response_status
                response_headers = self.response_headers
                response_chunks = self.response_chunks
            await send(
                {
                    "type": "http.response.start",
                    "status": response_status,
                    "headers": response_headers,
                }
            )
            for position, chunk in enumerate(response_chunks):
                await send(
                    {
                        "type": "http.response.body",
                        "body": chunk,
                        "more_body": position + 1 < len(response_chunks),
                    }
                )
        elif scope["type"] == "websocket":
            await receive()
            self.websockets.append(scope)
            requested = scope.get("subprotocols", [])
            protocol = (
                "actioncable-v1-json" if "actioncable-v1-json" in requested else None
            )
            await send({"type": "websocket.accept", "subprotocol": protocol})
            while True:
                event = await receive()
                if event["type"] == "websocket.disconnect":
                    self.websocket_disconnects.append(event)
                    return
                if event.get("text") == "close":
                    await send(
                        {
                            "type": "websocket.close",
                            "code": 1001,
                            "reason": "server-refresh",
                        }
                    )
                    return
                if event.get("text") is not None:
                    self.websocket_messages.append(event["text"])
                    await send({"type": "websocket.send", "text": event["text"]})
                elif event.get("bytes") is not None:
                    self.websocket_messages.append(event["bytes"])
                    await send({"type": "websocket.send", "bytes": event["bytes"]})


class PythonFrontControllerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.socket_path = Path(self.directory.name) / "puma.sock"
        self.backend = Backend()
        config = uvicorn.Config(
            self.backend,
            uds=str(self.socket_path),
            lifespan="off",
            log_config=None,
            access_log=False,
            server_header=False,
            date_header=False,
        )
        self.server = uvicorn.Server(config)
        self.server_task = asyncio.create_task(self.server.serve())
        for _ in range(100):
            if self.server.started and self.socket_path.exists():
                break
            await asyncio.sleep(0.02)
        self.assertTrue(self.server.started)
        os.chmod(self.socket_path, stat.S_IRUSR | stat.S_IWUSR)
        self.front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test"
        )

    async def asyncTearDown(self):
        self.server.should_exit = True
        await asyncio.wait_for(self.server_task, 5)
        self.directory.cleanup()

    async def request(
        self,
        *,
        method="POST",
        path=b"/issues/%2Fencoded",
        query=b"format=json&value=%25",
        headers=None,
        chunks=None,
        scheme="https",
        front=None,
        decoded_path=None,
    ):
        headers = (
            headers if headers is not None else [(b"host", b"redmine.example.test")]
        )
        chunks = chunks if chunks is not None else [b"first ", b"second"]
        scope = {
            "type": "http",
            "scheme": scheme,
            "root_path": "",
            "method": method,
            "raw_path": path,
            "path": decoded_path if decoded_path is not None else path.decode("ascii"),
            "query_string": query,
            "headers": headers,
            "client": ("203.0.113.9", 1234),
        }
        output = []
        remaining = list(chunks)

        async def receive():
            body = remaining.pop(0)
            return {
                "type": "http.request",
                "body": body,
                "more_body": bool(remaining),
            }

        async def send(message):
            output.append(message)

        await (front or self.front)(scope, receive, send)
        return output

    def assert_xml_fail_closed(self, output, request_count):
        self.assertEqual(502, output[0]["status"])
        self.assertFalse(
            any(item.get("body", b"") for item in output[1:]),
            "Unexpected XML owner error body",
        )
        headers = output[0]["headers"]
        self.assertFalse(
            any(name.startswith(b"x-redmine-python-") for name, _ in headers),
            "Private XML owner header leaked",
        )
        self.assertTrue(
            [value for name, value in headers if name == b"content-length"] == [b"0"],
            "Unexpected XML owner error content length",
        )
        self.assertTrue(
            [value for name, value in headers if name == b"cache-control"] == [b"no-store"],
            "Unexpected XML owner error cache policy",
        )
        self.assertEqual(request_count, len(self.backend.requests))
        self.assertTrue(
            all(
                any(name.startswith(b"x-redmine-python-") for name, _ in request["headers"])
                for request in self.backend.requests
            ),
            "Unexpected ordinary XML replay",
        )

    def assert_json_fail_closed(self, output, request_count, preflight_header):
        self.assertEqual(502, output[0]["status"])
        self.assertFalse(
            any(item.get("body", b"") for item in output[1:]),
            "Unexpected JSON owner error body",
        )
        headers = output[0]["headers"]
        self.assertFalse(
            any(name.startswith(b"x-redmine-python-") for name, _ in headers),
            "Private JSON owner header leaked",
        )
        self.assertTrue(
            [value for name, value in headers if name == b"content-length"] == [b"0"],
            "Unexpected JSON owner error content length",
        )
        self.assertTrue(
            [value for name, value in headers if name == b"cache-control"] == [b"no-store"],
            "Unexpected JSON owner error cache policy",
        )
        self.assertEqual(request_count, len(self.backend.requests))
        self.assertTrue(
            all(preflight_header in {
                name for name, _ in request["headers"]
            } for request in self.backend.requests),
            "Unexpected ordinary JSON replay",
        )

    @staticmethod
    def dedicated_json_owner_modes():
        return (
            ("issue_status", b"/issue_statuses.json", "prepare_issue_status_owner",
             "issue_status_approval_headers", ISSUE_STATUS_JSON_PREFLIGHT_HEADER,
             ISSUE_STATUS_JSON_PREFIX, "issue_status_owned_responses"),
            ("tracker", b"/trackers.json", "prepare_trackers_owner",
             "tracker_json_approval_headers", TRACKER_JSON_PREFLIGHT_HEADER,
             TRACKER_JSON_PREFIX, "trackers_owned_responses"),
            ("issue_priorities", ISSUE_PRIORITIES_JSON_PATH, "prepare_issue_priorities_owner",
             "issue_priorities_json_approval_headers", ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER,
             ISSUE_PRIORITIES_JSON_PREFIX, "issue_priorities_owned_responses"),
            ("time_entry_activities", TIME_ENTRY_ACTIVITIES_JSON_PATH,
             "prepare_time_entry_activities_owner",
             "time_entry_activities_json_approval_headers",
             TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER,
             TIME_ENTRY_ACTIVITIES_JSON_PREFIX, "time_entry_activities_owned_responses"),
            ("document_categories", DOCUMENT_CATEGORIES_JSON_PATH,
             "prepare_document_categories_owner",
             "document_categories_json_approval_headers",
             DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER,
             DOCUMENT_CATEGORIES_JSON_PREFIX, "document_categories_owned_responses"),
        )

    def test_dedicated_json_two_approval_inventory_requires_review_on_expansion(self):
        source = (ROOT / "tools/python_front_controller.py").read_text()
        tree = ast.parse(source)
        expected = {
            "_issue_status_json_reply": "ISSUE_STATUS_JSON_PREFLIGHT_HEADER",
            "_tracker_json_reply": "TRACKER_JSON_PREFLIGHT_HEADER",
            "_issue_priorities_json_reply": "ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER",
            "_time_entry_activities_json_reply": "TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER",
            "_document_categories_json_reply": "DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER",
        }
        methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name.endswith("_json_reply")
        }
        self.assertEqual(set(expected), set(methods))
        for name, preflight in expected.items():
            with self.subTest(method=name):
                method = methods[name]
                calls = [node for node in ast.walk(method) if isinstance(node, ast.Call)]
                fetches = [node for node in calls if isinstance(node.func, ast.Name)
                           and node.func.id == "fetch"]
                self.assertEqual(2, len(fetches))
                self.assertTrue(all(
                    len(node.args) == 1 and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value is True for node in fetches
                ))
                self.assertFalse(any(
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name == "ordinary" for node in ast.walk(method)
                ))
                self.assertFalse(any(
                    isinstance(node.func, ast.Name) and node.func.id == "ordinary"
                    for node in calls
                ))
                sends = [node for node in calls if isinstance(node.func, ast.Attribute)
                         and isinstance(node.func.value, ast.Name)
                         and node.func.value.id == "client" and node.func.attr == "send"]
                requests = [node for node in calls if isinstance(node.func, ast.Attribute)
                            and isinstance(node.func.value, ast.Name)
                            and node.func.value.id == "httpx" and node.func.attr == "Request"]
                self.assertEqual(1, len(sends))
                self.assertEqual(1, len(requests))
                fetch_helper = next(node for node in method.body
                                    if isinstance(node, ast.AsyncFunctionDef)
                                    and node.name == "fetch")
                self.assertIn(sends[0], list(ast.walk(fetch_helper)))
                self.assertIn(requests[0], list(ast.walk(fetch_helper)))
                self.assertIn(preflight, ast.get_source_segment(source, fetch_helper))
                self.assertEqual(1, source.count("await self." + name + "("))

    async def test_production_dedicated_json_candidates_use_ruby_once(self):
        for (name, path, prepare, _, preflight, _, counter) in self.dedicated_json_owner_modes():
            with self.subTest(mode=name):
                _, _, token, admitted = getattr(self, prepare)()
                front = _PythonFrontController(**admitted._test_init_kwargs)
                self.assertFalse(front._owner_admitted())
                self.backend.requests.clear()
                self.backend.scripted_responses = []
                self.backend.response_status = 200
                self.backend.response_headers = [
                    (b"content-type", b"application/json"),
                    (b"content-length", b"6"),
                    (b"cache-control", b"private"),
                    (b"x-frame-options", b"SAMEORIGIN"),
                ]
                self.backend.response_chunks = [b"native"]
                observed = []
                self.backend.http_callback = observed.append
                output = await self.request(
                    front=front, method="GET", path=path, query=b"", chunks=[b""],
                    headers=[(b"host", b"redmine.example.test"),
                             (b"accept-encoding", b"identity")],
                )
                self.assertFalse(
                    any(token in value for _, value in output[0]["headers"])
                    or any(token in item.get("body", b"") for item in output[1:]),
                    "Owner token leaked",
                )
                self.assertEqual(200, output[0]["status"])
                self.assertEqual(b"native", b"".join(
                    item.get("body", b"") for item in output[1:]
                ))
                for header, value in self.backend.response_headers:
                    self.assertEqual([value], [
                        observed_value for observed_name, observed_value
                        in output[0]["headers"] if observed_name == header
                    ])
                self.assertEqual(1, len(observed))
                self.assertEqual(1, len(self.backend.requests))
                self.assertFalse(any(
                    header == preflight for header, _ in observed[0]["headers"]
                ))
                self.assertEqual(0, getattr(front, counter))
                self.backend.http_callback = None

    async def test_dedicated_json_native_response_matrix_preserves_bytes_and_headers(self):
        native_body = b'{"native":true}'
        stable_headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(native_body)).encode()),
            (b"cache-control", b"private"),
            (b"etag", b'W/"native"'),
            (b"x-frame-options", b"SAMEORIGIN"),
        ]
        for (name, path, prepare, approval, preflight, prefix, counter
             ) in self.dedicated_json_owner_modes():
            _, _, token, front = getattr(self, prepare)()
            for phase in ("first", "second"):
                for status in (200, 401, 403, 404):
                    for variant, extra in (
                        ("none", []),
                        ("own", [(prefix + b"diagnostic", b"synthetic")]),
                        ("unrelated", [(b"x-redmine-python-unrelated-probe", b"synthetic")]),
                    ):
                        with self.subTest(mode=name, phase=phase, status=status,
                                          variant=variant):
                            self.backend.requests.clear()
                            native = (status, stable_headers + extra, [native_body])
                            sentinel = (599, [], [b"unused"])
                            self.backend.scripted_responses = (
                                [(204, getattr(self, approval)(), [b""])]
                                if phase == "second" else []
                            ) + [native, sentinel]
                            output = await self.request(
                                front=front, method="GET", path=path, query=b"",
                                chunks=[b""],
                                headers=[(b"host", b"redmine.example.test"),
                                         (b"accept-encoding", b"identity")],
                            )
                            self.assertFalse(
                                any(token in value for _, value in output[0]["headers"])
                                or any(token in item.get("body", b"") for item in output[1:]),
                                "Owner token leaked",
                            )
                            self.assertEqual(status, output[0]["status"])
                            self.assertEqual(native_body, b"".join(
                                item.get("body", b"") for item in output[1:]
                            ))
                            self.assertFalse(any(
                                header.startswith(b"x-redmine-python-")
                                for header, _ in output[0]["headers"]
                            ), "Private JSON response header leaked")
                            for header, value in stable_headers:
                                self.assertEqual([value], [
                                    actual for name, actual in output[0]["headers"]
                                    if name == header
                                ])
                            expected_requests = 1 if phase == "first" else 2
                            self.assertEqual(expected_requests, len(self.backend.requests))
                            self.assertTrue(all(
                                [value for header, value in request["headers"]
                                 if header == preflight] == [token]
                                for request in self.backend.requests
                            ), "Unexpected JSON preflight marker")
                            self.assertEqual(1, len(self.backend.scripted_responses))
                            self.assertEqual(0, getattr(front, counter))

    async def test_dedicated_json_ambiguous_approvals_and_reads_never_replay(self):
        renderers = {
            "issue_status": "issue_status_approved_json",
            "tracker": "tracker_approved_json",
            "issue_priorities": "issue_priorities_approved_json",
            "time_entry_activities": "time_entry_activities_approved_json",
            "document_categories": "document_categories_approved_json",
        }
        for (name, path, prepare, approval, preflight, _prefix, counter
             ) in self.dedicated_json_owner_modes():
            _, _, _token, front = getattr(self, prepare)()
            approved = (204, getattr(self, approval)(), [b""])
            digest_drift = [
                (header, b"0" * 64 if header.endswith(b"digest") else value)
                for header, value in approved[1]
            ]
            cases = (
                ("first-missing", [(204, [(b"cache-control", b"private, no-store")],
                                     [b""])], 1),
                ("first-duplicate", [(204, approved[1] + [(preflight, b"approved")],
                                       [b""])], 1),
                ("second-missing", [approved,
                                    (204, [(b"cache-control", b"private, no-store")],
                                     [b""])], 2),
                ("second-digest-drift", [approved, (204, digest_drift, [b""])], 2),
                ("first-invalid-public-length", [
                    (200, [(b"content-length", b"invalid")], [b"native"])
                ], 1),
                ("second-invalid-public-length", [
                    approved, (200, [(b"content-length", b"invalid")], [b"native"])
                ], 2),
            )
            for label, responses, expected_requests in cases:
                with self.subTest(mode=name, fault=label):
                    self.backend.requests.clear()
                    self.backend.scripted_responses = [
                        *responses, (599, [], [b"unused"]),
                    ]
                    output = await self.request(
                        front=front, method="GET", path=path, query=b"", chunks=[b""],
                        headers=[(b"host", b"redmine.example.test"),
                                 (b"accept-encoding", b"identity")],
                    )
                    self.assert_json_fail_closed(output, expected_requests, preflight)
                    self.assertEqual(1, len(self.backend.scripted_responses))
                    self.assertEqual(0, getattr(front, counter))

            with self.subTest(mode=name, fault="post-first-renderer-error"):
                self.backend.requests.clear()
                self.backend.scripted_responses = [approved, (599, [], [b"unused"])]
                with patch(f"python_front_controller.{renderers[name]}",
                           side_effect=RuntimeError("synthetic renderer fault")):
                    output = await self.request(
                        front=front, method="GET", path=path, query=b"", chunks=[b""],
                        headers=[(b"host", b"redmine.example.test"),
                                 (b"accept-encoding", b"identity")],
                    )
                self.assert_json_fail_closed(output, 1, preflight)
                self.assertEqual(1, len(self.backend.scripted_responses))
                self.assertEqual(0, getattr(front, counter))

    async def test_dedicated_json_marked_transport_and_framing_faults_never_replay(self):
        original_send = httpx.AsyncClient.send
        for (name, path, prepare, approval, preflight, _prefix, counter
             ) in self.dedicated_json_owner_modes():
            _, _, token, front = getattr(self, prepare)()
            approved = (204, getattr(self, approval)(), [b""])
            for phase in ("first", "second"):
                for fault in ("transport", "timeout", "oversized-length",
                              "oversized-body", "duplicate-length", "conflicting-framing"):
                    with self.subTest(mode=name, phase=phase, fault=fault):
                        self.backend.requests.clear()
                        self.backend.scripted_responses = (
                            [approved] if phase == "second" else []
                        ) + [(599, [], [b"unused"])]
                        send_count = 0
                        marked_requests = []
                        oversized = OversizedStream(front.limits.response_bytes)

                        async def inject_marked_fault(client, request, *args, **kwargs):
                            nonlocal send_count
                            send_count += 1
                            marked_requests.append(request)
                            if send_count != (1 if phase == "first" else 2):
                                return await original_send(client, request, *args, **kwargs)
                            if fault == "transport":
                                raise httpx.ReadError("synthetic marked transport error")
                            if fault == "timeout":
                                raise httpx.ReadTimeout("synthetic marked read timeout")
                            if fault == "oversized-length":
                                headers = [(b"content-length", str(
                                    front.limits.response_bytes + 1,
                                ).encode("ascii"))]
                            elif fault == "oversized-body":
                                headers = []
                            elif fault == "duplicate-length":
                                headers = [(b"content-length", b"1"),
                                           (b"content-length", b"1")]
                            else:
                                headers = [(b"content-length", b"1"),
                                           (b"transfer-encoding", b"chunked")]
                            if fault == "oversized-body":
                                return httpx.Response(
                                    200, headers=headers,
                                    stream=oversized, request=request,
                                )
                            return httpx.Response(
                                200, headers=headers, content=b"x", request=request,
                            )

                        with patch.object(
                            httpx.AsyncClient, "send", new=inject_marked_fault,
                        ):
                            output = await self.request(
                                front=front, method="GET", path=path, query=b"",
                                chunks=[b""], headers=[
                                    (b"host", b"redmine.example.test"),
                                    (b"accept-encoding", b"identity"),
                                ],
                            )
                        self.assert_json_fail_closed(
                            output, 0 if phase == "first" else 1, preflight,
                        )
                        self.assertEqual(1, len(self.backend.scripted_responses))
                        self.assertEqual(0, getattr(front, counter))
                        self.assertEqual(1 if phase == "first" else 2, send_count)
                        if fault == "oversized-body":
                            self.assertEqual(front.limits.response_bytes + 1, oversized.sent)
                        self.assertTrue(all(
                            [value for header, value in request.headers.raw
                             if header.lower() == preflight] == [token]
                            for request in marked_requests
                        ), "Unexpected JSON preflight marker")

            with self.subTest(mode=name, fault="insufficient-deadline"):
                self.backend.requests.clear()
                self.backend.scripted_responses = [approved, (599, [], [b"unused"])]
                with patch("python_front_controller.SCALAR_MIN_READ_SECONDS", 999999):
                    output = await self.request(
                        front=front, method="GET", path=path, query=b"",
                        chunks=[b""], headers=[
                            (b"host", b"redmine.example.test"),
                            (b"accept-encoding", b"identity"),
                        ],
                    )
                self.assert_json_fail_closed(output, 1, preflight)
                self.assertEqual(1, len(self.backend.scripted_responses))
                self.assertEqual(0, getattr(front, counter))

    async def test_dedicated_json_sqlite_snapshot_faults_never_replay(self):
        modules = {
            "issue_status": "python_issue_status_route",
            "tracker": "python_trackers_route",
            "issue_priorities": "python_issue_priorities_route",
            "time_entry_activities": "python_time_entry_activities_route",
            "document_categories": "python_document_categories_route",
        }
        request_headers = [(b"host", b"redmine.example.test"),
                           (b"accept-encoding", b"identity")]
        for (name, path, prepare, approval, preflight, _prefix, counter
             ) in self.dedicated_json_owner_modes():
            module = sys.modules[modules[name]]
            original_sqlite_file = module._sqlite_file
            for fault in ("missing-wal", "missing-shm", "main-inode-swap",
                          "wal-inode-swap", "shm-inode-swap", "stale-setting",
                          "rollback-no-sidecars", "wal-unchanged"):
                with self.subTest(mode=name, fault=fault), ExitStack() as stack:
                    # Keep damaged databases and their sidecars isolated until test teardown.
                    case = tempfile.mkdtemp(dir=self.directory.name)
                    with patch.object(self, "directory", SimpleNamespace(name=case)):
                        database_path, _original_body, token, front = getattr(self, prepare)()
                    self.assertEqual(Path(case), database_path.parent)
                    if fault in {"missing-wal", "missing-shm", "wal-inode-swap",
                                 "shm-inode-swap", "wal-unchanged"}:
                        keeper = stack.enter_context(closing(sqlite3.connect(database_path)))
                        self.assertEqual(
                            "wal", keeper.execute("PRAGMA journal_mode=WAL").fetchone()[0],
                        )
                        keeper.execute("UPDATE settings SET value = value WHERE id = 1")
                        keeper.commit()
                        self.assertTrue(Path(f"{database_path}-wal").exists())
                        self.assertTrue(Path(f"{database_path}-shm").exists())
                    else:
                        self.assertFalse(Path(f"{database_path}-wal").exists())
                        self.assertFalse(Path(f"{database_path}-shm").exists())
                    calls = 0
                    replaced_inodes = None
                    deleted_sidecar = False
                    setting_changed = False

                    def checked_file(path):
                        nonlocal calls, replaced_inodes, deleted_sidecar, setting_changed
                        calls += 1
                        if fault == "stale-setting" and calls == 1:
                            with closing(sqlite3.connect(path)) as database, database:
                                database.execute(
                                    "UPDATE settings SET value = '1' "
                                    "WHERE name = 'login_required'"
                                )
                            setting_changed = True
                        if fault in {"missing-wal", "missing-shm"} and calls == 1:
                            suffix = "-wal" if fault == "missing-wal" else "-shm"
                            Path(f"{path}{suffix}").unlink()
                            deleted_sidecar = True
                        if fault in {"main-inode-swap", "wal-inode-swap",
                                     "shm-inode-swap"} and calls == 2:
                            suffix = ("" if fault == "main-inode-swap" else
                                      "-wal" if fault == "wal-inode-swap" else "-shm")
                            target = Path(f"{path}{suffix}")
                            before = target.stat().st_ino
                            replacement = target.with_name(target.name + ".replacement")
                            descriptor = os.open(
                                replacement, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600,
                            )
                            with os.fdopen(descriptor, "wb") as output:
                                output.write(target.read_bytes())
                            os.replace(replacement, target)
                            replaced_inodes = before, target.stat().st_ino
                        return original_sqlite_file(path)

                    self.backend.requests.clear()
                    self.backend.scripted_responses = [
                        (204, getattr(self, approval)(), [b""]),
                        (204, getattr(self, approval)(), [b""]),
                        (599, [], [b"unused"]),
                    ]
                    with patch.object(module, "_sqlite_file", side_effect=checked_file):
                        output = await self.request(
                            front=front, method="GET", path=path, query=b"",
                            chunks=[b""], headers=request_headers,
                        )
                    self.assertFalse(
                        any(token in value for _, value in output[0]["headers"])
                        or any(token in item.get("body", b"") for item in output[1:]),
                        "Owner token leaked",
                    )
                    if fault in {"rollback-no-sidecars", "wal-unchanged"}:
                        self.assertEqual(200, output[0]["status"])
                        first_body = b"".join(
                            item.get("body", b"") for item in output[1:]
                        )
                        self.assertIsInstance(json.loads(first_body), dict)
                        self.assertEqual(2, len(self.backend.requests))
                        self.assertEqual(1, getattr(front, counter))
                        self.assertEqual(1, len(self.backend.scripted_responses))
                        self.assertGreaterEqual(calls, 2)
                        if fault == "rollback-no-sidecars":
                            self.backend.requests.clear()
                            self.backend.scripted_responses = [
                                (204, getattr(self, approval)(), [b""]),
                                (204, getattr(self, approval)(), [b""]),
                                (599, [], [b"unused"]),
                            ]
                            second_output = await self.request(
                                front=front, method="GET", path=path, query=b"",
                                chunks=[b""], headers=request_headers,
                            )
                            self.assertFalse(
                                any(token in value for _, value in second_output[0]["headers"])
                                or any(token in item.get("body", b"")
                                       for item in second_output[1:]),
                                "Owner token leaked",
                            )
                            self.assertEqual(200, second_output[0]["status"])
                            self.assertEqual(first_body, b"".join(
                                item.get("body", b"") for item in second_output[1:]
                            ))
                            self.assertEqual(2, len(self.backend.requests))
                            self.assertEqual(2, getattr(front, counter))
                            self.assertEqual(1, len(self.backend.scripted_responses))
                    else:
                        self.assert_json_fail_closed(output, 1, preflight)
                        self.assertEqual(2, len(self.backend.scripted_responses))
                        self.assertEqual(0, getattr(front, counter))
                        if fault in {"missing-wal", "missing-shm"}:
                            self.assertTrue(deleted_sidecar)
                            self.assertEqual(1, calls)
                        if fault.endswith("inode-swap"):
                            self.assertEqual(2, calls)
                            self.assertIsNotNone(replaced_inodes)
                            self.assertNotEqual(*replaced_inodes)
                        if fault == "stale-setting":
                            self.assertTrue(setting_changed)
                            self.assertGreaterEqual(calls, 1)

    def assert_xml_native_reply(self, output, status, body, request_count):
        self.assertEqual(status, output[0]["status"])
        self.assertTrue(
            b"".join(item.get("body", b"") for item in output[1:]) == body,
            "Unexpected native XML body",
        )
        self.assertEqual(request_count, len(self.backend.requests))
        self.assertFalse(
            any(name.startswith(b"x-redmine-python-") for name, _ in output[0]["headers"]),
            "Private XML owner header leaked",
        )
        self.assertTrue(
            all(
                any(name.startswith(b"x-redmine-python-") for name, _ in request["headers"])
                for request in self.backend.requests
            ),
            "Unexpected ordinary XML replay",
        )

    def test_xml_two_approval_inventory_requires_review_on_expansion(self):
        source = (ROOT / "tools/python_front_controller.py").read_text()
        tree = ast.parse(source)
        methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name.endswith("_xml_reply")
        }
        expected = {
            "_issue_status_xml_reply", "_tracker_xml_reply", "_roles_xml_reply",
            "_queries_xml_reply", "_projects_xml_reply", "_project_detail_xml_reply",
            "_news_detail_xml_reply", "_project_news_index_xml_reply",
            "_news_global_index_xml_reply", "_project_versions_index_xml_reply",
            "_project_files_index_xml_reply", "_project_documents_index_xml_reply",
            "_document_detail_xml_reply", "_version_detail_xml_reply",
            "_issue_relation_detail_xml_reply", "_issue_relations_index_xml_reply",
            "_issue_category_detail_xml_reply",
            "_issue_categories_index_xml_reply", "_wiki_index_xml_reply",
            "_role_detail_xml_reply", "_issue_priorities_xml_reply",
            "_enumeration_xml_reply",
        }
        self.assertEqual(expected, set(methods))
        pre_first_fallback = {
            "_news_global_index_xml_reply", "_project_versions_index_xml_reply",
            "_project_files_index_xml_reply", "_project_documents_index_xml_reply",
            "_issue_category_detail_xml_reply", "_issue_categories_index_xml_reply",
            "_wiki_index_xml_reply",
        }
        for name, node in methods.items():
            with self.subTest(method=name):
                body = ast.get_source_segment(source, node)
                self.assertEqual(2, body.count("fetch(True)"))
                self.assertEqual(1, source.count(f"await self.{name}("))
                first = body.index("first_status, first_raw")
                self.assertEqual(name in pre_first_fallback, "ordinary()" in body[:first])
                self.assertNotIn("ordinary()", body[first:])
                for phase in ("first", "second"):
                    checks = [
                        item for item in node.body if isinstance(item, ast.If)
                        and ast.get_source_segment(source, item.test).replace(" ", "")
                        == f"{phase}_status!=204"
                    ]
                    self.assertEqual(1, len(checks))
                    result = checks[0].body
                    self.assertEqual(1, len(result))
                    self.assertIsInstance(result[0], ast.Return)
                    value = result[0].value
                    self.assertIsInstance(value, ast.Tuple)
                    self.assertEqual(phase + "_status", value.elts[0].id)

        expected_modes = {
            name.removeprefix("_").removesuffix("_reply") + "_owner_mode"
            for name in expected if name != "_enumeration_xml_reply"
        } | {
            "document_categories_xml_owner_mode",
            "time_entry_activities_xml_owner_mode",
        }
        modes = set(re.findall(r"self\.([a-z0-9_]+xml_owner_mode)", source))
        self.assertEqual(expected_modes, modes)
        guards = {path.name for path in (ROOT / "lib/redmine").glob("*xml_owner_guard.rb")}
        expected_guards = {
            name.removesuffix("_owner_mode").replace("queries_xml", "queries_index_xml")
            .replace("wiki_index_xml", "project_wiki_index_xml") + "_owner_guard.rb"
            for name in expected_modes
        }
        self.assertEqual(expected_guards, guards)

    async def test_xml_two_approval_behavior_matrix_for_every_owner_mode(self):
        normal = [(b"host", b"redmine.example.test"),
                  (b"accept-encoding", b"identity")]
        admin = normal + [(b"x-redmine-api-key", b"a" * 40)]
        routes = (
            ("issue_status", "issue_status", b"/issue_statuses.xml", normal),
            ("tracker", "tracker", b"/trackers.xml", normal),
            ("roles", "roles", b"/roles.xml", normal),
            ("queries", "queries", b"/queries.xml", normal),
            ("projects", "projects", b"/projects.xml", normal),
            ("project_detail", "project_detail", b"/projects/11.xml", normal),
            ("news_detail", "news_detail", b"/news/11.xml", normal),
            ("project_news_index", "project_news_index", b"/projects/1/news.xml", normal),
            ("news_global_index", "news_global_index", b"/news.xml", normal),
            ("project_versions_index", "project_versions_index",
             b"/projects/versions-parity/versions.xml", normal),
            ("project_files_index", "project_files_index", b"/projects/3/files.xml", normal),
            ("project_documents_index", "project_documents_index",
             b"/projects/3/documents.xml", normal),
            ("document_detail", "document_detail", b"/documents/11.xml", admin),
            ("version_detail", "version_detail", b"/versions/11.xml", admin),
            ("issue_relation_detail", "issue_relation_detail", b"/relations/9.xml", admin),
            ("issue_relations_index", "issue_relations_index",
             b"/issues/9/relations.xml", admin),
            ("issue_category_detail", "issue_category_detail",
             b"/issue_categories/9.xml", normal),
            ("issue_categories_index", "issue_categories_index",
             b"/projects/3/issue_categories.xml", normal),
            ("wiki_index", "wiki_index", b"/projects/ecookbook/wiki/index.xml", normal),
            ("role_detail", "role_detail", b"/roles/3.xml", normal),
        )
        matrix_modes = {mode for mode, _renderer, _path, _headers in routes} | {
            "issue_priorities", "document_categories", "time_entry_activities",
        }
        source = (ROOT / "tools/python_front_controller.py").read_text()
        live_modes = {
            mode.removesuffix("_xml_owner_mode")
            for mode in re.findall(r"self\.([a-z0-9_]+xml_owner_mode)", source)
        }
        self.assertEqual(live_modes, matrix_modes)
        original_directory = self.directory
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            for mode, renderer, path, headers in routes:
                with tempfile.TemporaryDirectory() as case_directory:
                    self.directory = SimpleNamespace(name=case_directory)
                    _fixture, front, approval = getattr(
                        self, f"prepare_{mode}_xml_owner"
                    )()
                    await self._check_xml_two_approval_behavior(
                        mode, front, approval, path, headers, renderer,
                    )

            with tempfile.TemporaryDirectory() as case_directory:
                self.directory = SimpleNamespace(name=case_directory)
                _fixture, _token, front = self.prepare_issue_priorities_xml_owner()
                approval = (204, self.issue_priorities_xml_approval_headers(), [b""])
                await self._check_xml_two_approval_behavior(
                    "issue_priorities", front, approval,
                    b"/enumerations/issue_priorities.xml", normal, "issue_priorities",
                )

            for mode, path, prefix, domain, model, root, child, row in (
                ("document_categories", DOCUMENT_CATEGORIES_XML_PATH,
                 DOCUMENT_CATEGORIES_XML_PREFIX, "document-category-xml-v1",
                 "DocumentCategory", "document_categories", "document_category",
                 (2, 1, "Category", False, False)),
                ("time_entry_activities", TIME_ENTRY_ACTIVITIES_XML_PATH,
                 TIME_ENTRY_ACTIVITIES_XML_PREFIX, "time-entry-activity-xml-v1",
                 "TimeEntryActivity", "time_entry_activities", "time_entry_activity",
                 (4, 2, "Activity", True, True)),
            ):
                with tempfile.TemporaryDirectory() as case_directory:
                    self.directory = SimpleNamespace(name=case_directory)
                    _fixture, front, _category_token, _activity_token = (
                        self.prepare_enumeration_xml_owners()
                    )
                    approval = (
                        204, self.enumeration_xml_approval(
                            prefix, domain, model, root, child, row,
                        ), [b""],
                    )
                    await self._check_xml_two_approval_behavior(
                        mode, front, approval, path, normal, mode,
                    )
        finally:
            self.directory = original_directory
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def _check_xml_two_approval_behavior(
        self, mode, front, approval, path, headers, renderer,
    ):
        body = b"<native/>"
        public_headers = [
            (b"content-type", b"application/xml"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"private"),
            (b"x-frame-options", b"SAMEORIGIN"),
        ]
        sentinel = (200, [], [b"<unexpected-replay/>"])

        async def request_with(*responses):
            self.backend.requests.clear()
            self.backend.scripted_responses = [*responses, sentinel]
            return await self.request(
                front=front, method="GET", path=path, query=b"",
                chunks=[b""], headers=headers,
            )

        for status in (200, 401, 403, 404):
            for prefixed in (False, True):
                with self.subTest(mode=mode, phase="first-native",
                                  status=status, prefixed=prefixed):
                    native_headers = public_headers + (
                        [(b"x-redmine-python-unexpected", b"synthetic")]
                        if prefixed else []
                    )
                    output = await request_with((status, native_headers, [body]))
                    self.assert_xml_native_reply(output, status, body, 1)
                    self.assertEqual(1, len(self.backend.scripted_responses))
                    self.assertIn((b"content-type", b"application/xml"),
                                  output[0]["headers"])
                    self.assertIn((b"cache-control", b"private"),
                                  output[0]["headers"])
                    self.assertIn((b"content-length", str(len(body)).encode("ascii")),
                                  output[0]["headers"])
                    self.assertIn((b"x-frame-options", b"SAMEORIGIN"),
                                  output[0]["headers"])

        for prefixed in (False, True):
            with self.subTest(mode=mode, phase="second-native", prefixed=prefixed):
                native_headers = public_headers + (
                    [(b"x-redmine-python-unexpected", b"synthetic")]
                    if prefixed else []
                )
                output = await request_with(approval, (403, native_headers, [body]))
                self.assert_xml_native_reply(output, 403, body, 2)
                self.assertEqual(1, len(self.backend.scripted_responses))
                self.assertIn((b"content-type", b"application/xml"),
                              output[0]["headers"])
                self.assertIn((b"cache-control", b"private"),
                              output[0]["headers"])
                self.assertIn((b"content-length", str(len(body)).encode("ascii")),
                              output[0]["headers"])
                self.assertIn((b"x-frame-options", b"SAMEORIGIN"),
                              output[0]["headers"])

        with self.subTest(mode=mode, phase="first-ambiguous-204"):
            output = await request_with(
                (204, [(b"cache-control", b"private, no-store"),
                       (b"content-length", b"0")], [b""])
            )
            self.assert_xml_fail_closed(output, 1)
            self.assertEqual(1, len(self.backend.scripted_responses))

        digest_headers = [
            (name, b"0" * 64 if name.endswith(b"digest") else value)
            for name, value in approval[1]
        ]
        self.assertNotEqual(approval[1], digest_headers)
        with self.subTest(mode=mode, phase="second-digest-mismatch"):
            output = await request_with(approval, (204, digest_headers, [b""]))
            self.assert_xml_fail_closed(output, 2)
            self.assertEqual(1, len(self.backend.scripted_responses))

        with self.subTest(mode=mode, phase="post-first-read-timeout"):
            with patch(f"python_front_controller.{renderer}_xml",
                       side_effect=TimeoutError("synthetic renderer timeout")):
                output = await request_with(approval)
            self.assert_xml_fail_closed(output, 1)
            self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, getattr(front, f"{mode}_xml_owned_responses"))

    async def test_forwards_encoded_path_streams_and_end_to_end_headers(self):
        headers = [
            (b"host", b"redmine.example.test"),
            (b"cookie", b"session=one"),
            (b"cookie", b"plugin=two"),
            (b"authorization", b"Basic YWJjOmRlZg=="),
            (b"x-csrf-token", b"synthetic-token"),
            (b"x-forwarded-for", b"1.2.3.4"),
            (b"x-forwarded-proto", b"http"),
            (b"x-redmine-git-host-envelope", b"forged"),
            (b"connection", b"x-drop-me"),
            (b"x-drop-me", b"drop"),
            (b"content-type", b"multipart/form-data; boundary=synthetic"),
        ]
        output = await self.request(headers=headers)

        self.assertEqual(201, output[0]["status"])
        self.assertEqual(
            b"hello world", b"".join(item.get("body", b"") for item in output[1:])
        )
        self.assertEqual(
            2, sum(name == b"set-cookie" for name, _ in output[0]["headers"])
        )
        observed = self.backend.requests[0]
        self.assertEqual("POST", observed["method"])
        self.assertEqual(b"/issues/%2Fencoded", observed["raw_path"])
        self.assertEqual(b"format=json&value=%25", observed["query"])
        self.assertEqual(b"first second", observed["body"])
        self.assertIn((b"x-forwarded-proto", b"https"), observed["headers"])
        self.assertIn((b"x-forwarded-for", b"203.0.113.9"), observed["headers"])
        self.assertIn((b"x-csrf-token", b"synthetic-token"), observed["headers"])
        self.assertIn((b"authorization", b"Basic YWJjOmRlZg=="), observed["headers"])
        self.assertEqual(2, sum(name == b"cookie" for name, _ in observed["headers"]))
        self.assertNotIn((b"x-forwarded-for", b"1.2.3.4"), observed["headers"])
        self.assertFalse(
            any(
                name in {b"x-drop-me", b"x-redmine-git-host-envelope"}
                for name, _ in observed["headers"]
            )
        )

    async def test_plugin_write_path_stays_on_private_backend(self):
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            project_database=Path(self.directory.name) / "project.sqlite3",
            issue_database=Path(self.directory.name) / "issue.sqlite3",
            issue_status_database=Path(self.directory.name) / "status.sqlite3",
            trackers_database=Path(self.directory.name) / "trackers.sqlite3",
            issue_priorities_database=Path(self.directory.name) / "priorities.sqlite3",
        )
        body = b"subject=Changed+by+plugin+route"
        output = await self.request(
            front=front,
            method="PATCH",
            path=b"/plugin_contract/issues/1",
            query=b"",
            chunks=[body],
            headers=[
                (b"host", b"redmine.example.test"),
                (b"content-type", b"application/x-www-form-urlencoded"),
                (b"cookie", b"_redmine_session=synthetic"),
                (b"x-csrf-token", b"synthetic-token"),
            ],
        )

        self.assertEqual(201, output[0]["status"])
        self.assertEqual(
            b"hello world", b"".join(item.get("body", b"") for item in output[1:])
        )
        observed = self.backend.requests[-1]
        self.assertEqual("PATCH", observed["method"])
        self.assertEqual(b"/plugin_contract/issues/1", observed["raw_path"])
        self.assertEqual(body, observed["body"])
        self.assertIn((b"cookie", b"_redmine_session=synthetic"), observed["headers"])
        self.assertIn((b"x-csrf-token", b"synthetic-token"), observed["headers"])
        self.assertEqual(
            (0, 0, 0, 0, 0),
            (
                front.project_promotions,
                front.issue_promotions,
                front.issue_status_promotions,
                front.trackers_promotions,
                front.issue_priorities_promotions,
            ),
        )

    async def test_nonstandard_tls_port_uses_matching_host_for_http_and_websocket(self):
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test:8443",
        )
        http_output = await self.request(
            front=front,
            method="GET",
            chunks=[b""],
            headers=[(b"host", b"redmine.example.test:8443")],
        )
        self.assertEqual(201, http_output[0]["status"])
        self.assertIn(
            (b"host", b"redmine.example.test:8443"),
            self.backend.requests[-1]["headers"],
        )

        incoming = asyncio.Queue()
        await incoming.put({"type": "websocket.connect"})
        output = []
        scope = {
            "type": "websocket",
            "scheme": "wss",
            "root_path": "",
            "raw_path": b"/cable",
            "query_string": b"",
            "headers": [(b"host", b"redmine.example.test:8443")],
            "client": ("203.0.113.9", 1234),
            "subprotocols": ["actioncable-v1-json"],
        }

        async def receive():
            return await incoming.get()

        async def send(message):
            output.append(message)

        task = asyncio.create_task(front(scope, receive, send))
        for _ in range(100):
            if output:
                break
            await asyncio.sleep(0.02)
        self.assertEqual("websocket.accept", output[0]["type"])
        await incoming.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, 5)

    async def test_rejects_paths_that_http_client_would_normalize(self):
        for path in (b"/foo/../login", b"/foo/./bar"):
            with self.subTest(path=path):
                output = await self.request(
                    method="GET", path=path, query=b"", chunks=[b""]
                )
                self.assertEqual(400, output[0]["status"])
        self.assertEqual([], self.backend.requests)
        encoded = await self.request(
            method="GET", path=b"/foo/%2e%2e/bar", query=b"", chunks=[b""]
        )
        self.assertEqual(201, encoded[0]["status"])
        self.assertEqual(b"/foo/%2e%2e/bar", self.backend.requests[-1]["raw_path"])

    async def test_upstream_idle_timeouts_follow_configured_request_and_response(self):
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            limits=ProxyLimits(request_seconds=2, response_seconds=2),
        )
        timeout = front._upstream_timeout()
        self.assertEqual(2, timeout.read)
        self.assertEqual(2, timeout.write)
        output = await self.request(
            front=front, method="GET", path=b"/delayed", query=b"", chunks=[b""]
        )
        self.assertEqual(201, output[0]["status"])

    async def test_rejects_insecure_transport_bad_framing_and_oversized_body(self):
        insecure = await self.request(scheme="http")
        self.assertEqual(503, insecure[0]["status"])
        duplicate = await self.request(
            headers=[
                (b"host", b"redmine.example.test"),
                (b"content-length", b"1"),
                (b"content-length", b"1"),
            ]
        )
        self.assertEqual(400, duplicate[0]["status"])
        spoofed = await self.request(headers=[(b"host", b"attacker.example.test")])
        self.assertEqual(400, spoofed[0]["status"])
        limited = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            limits=ProxyLimits(request_bytes=5),
        )
        oversized = await self.request(front=limited, chunks=[b"abcdef"])
        self.assertEqual(413, oversized[0]["status"])
        late_oversized = await self.request(front=limited, chunks=[b"abc", b"def"])
        self.assertEqual(413, late_oversized[0]["status"])
        self.assertEqual([], self.backend.requests)

    async def test_empty_get_does_not_become_chunked_and_response_limit_aborts_stream(
        self,
    ):
        output = await self.request(method="GET", chunks=[b""])
        self.assertEqual(201, output[0]["status"])
        self.assertNotIn(
            b"transfer-encoding",
            {name for name, _ in self.backend.requests[0]["headers"]},
        )

        limited = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            limits=ProxyLimits(response_bytes=3),
        )
        partial = await self.request(front=limited)
        self.assertEqual(201, partial[0]["status"])
        self.assertFalse(
            any(
                item.get("type") == "http.response.body"
                and not item.get("more_body", False)
                for item in partial
            )
        )

    async def test_requires_private_socket_and_routes_git_host_through_signed_gateway(
        self,
    ):
        os.chmod(self.socket_path, 0o666)
        denied = await self.request()
        self.assertEqual(502, denied[0]["status"])
        os.chmod(self.socket_path, 0o600)
        path = b"/projects/ecookbook/git_host_connections"
        signed_only = await self.request(path=path, query=b"", chunks=[b"{}"])
        self.assertEqual(503, signed_only[0]["status"])
        self.assertEqual([], self.backend.requests)
        os.chmod(self.directory.name, 0o755)
        denied_parent = await self.request()
        self.assertEqual(502, denied_parent[0]["status"])
        os.chmod(self.directory.name, 0o700)

    async def test_change_request_list_uses_the_signed_gateway(self):
        path = b"/projects/ecookbook/git_host_connections/7/change_requests"
        denied = await self.request(method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(503, denied[0]["status"])
        self.assertEqual([], self.backend.requests)

        routed = []

        async def gateway(scope, _receive, send):
            routed.append(scope["raw_path"])
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            git_gateway=gateway,
        )
        result = await self.request(
            method="GET", path=path, query=b"", chunks=[b""], front=front
        )
        self.assertEqual(204, result[0]["status"])
        self.assertEqual([path], routed)
        self.assertEqual([], self.backend.requests)

    async def test_change_request_observation_uses_the_signed_gateway(self):
        path = b"/projects/ecookbook/git_host_connections/7/change_requests/9/observation"
        denied = await self.request(method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(503, denied[0]["status"])
        self.assertEqual([], self.backend.requests)

        routed = []

        async def gateway(scope, _receive, send):
            routed.append(scope["raw_path"])
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            git_gateway=gateway,
        )
        result = await self.request(
            method="GET", path=path, query=b"", chunks=[b""], front=front
        )
        self.assertEqual(204, result[0]["status"])
        self.assertEqual([path], routed)
        self.assertEqual([], self.backend.requests)

    async def test_reconciliation_evidence_uses_the_signed_gateway(self):
        path = b"/projects/ecookbook/git_host_connections/7/change_requests/9/reconciliation_evidence"
        denied = await self.request(method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(503, denied[0]["status"])
        self.assertEqual([], self.backend.requests)

        routed = []

        async def gateway(scope, _receive, send):
            routed.append(scope["raw_path"])
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            git_gateway=gateway,
        )
        result = await self.request(
            method="GET", path=path, query=b"", chunks=[b""], front=front
        )
        self.assertEqual(204, result[0]["status"])
        self.assertEqual([path], routed)
        self.assertEqual([], self.backend.requests)

    async def test_issue_link_route_uses_the_signed_gateway(self):
        path = b"/projects/ecookbook/issues/1/git_host_change_requests"
        denied = await self.request(method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(503, denied[0]["status"])
        self.assertEqual([], self.backend.requests)

        routed = []

        async def gateway(scope, _receive, send):
            routed.append((scope["method"], scope["raw_path"]))
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            git_gateway=gateway,
        )
        for method, chunks in (("GET", [b""]), ("POST", [b"{}"])):
            result = await self.request(
                method=method, path=path, query=b"", chunks=chunks, front=front
            )
            self.assertEqual(204, result[0]["status"])
        self.assertEqual([("GET", path), ("POST", path)], routed)
        self.assertEqual([], self.backend.requests)

    async def test_websocket_preserves_origin_cookie_subprotocol_and_messages(self):
        incoming = asyncio.Queue()
        await incoming.put({"type": "websocket.connect"})
        output = []
        received = asyncio.Event()
        scope = {
            "type": "websocket",
            "scheme": "wss",
            "root_path": "",
            "raw_path": b"/cable",
            "query_string": b"client=one",
            "headers": [
                (b"host", b"redmine.example.test"),
                (b"origin", b"https://redmine.example.test"),
                (b"cookie", b"session=synthetic"),
                (b"x-forwarded-for", b"1.2.3.4"),
            ],
            "client": ("203.0.113.9", 1234),
            "subprotocols": ["actioncable-v1-json"],
        }

        async def receive():
            return await incoming.get()

        async def send(message):
            output.append(message)
            if message["type"] == "websocket.send":
                received.set()

        task = asyncio.create_task(self.front(scope, receive, send))
        for _ in range(100):
            if output:
                break
            await asyncio.sleep(0.02)
        self.assertTrue(output)
        self.assertEqual("websocket.accept", output[0]["type"])
        self.assertEqual("actioncable-v1-json", output[0]["subprotocol"])
        self.assertFalse(
            any(name.startswith(b"sec-websocket-") for name, _ in output[0]["headers"])
        )
        await incoming.put({"type": "websocket.receive", "text": "hello"})
        await asyncio.wait_for(received.wait(), 5)
        self.assertIn({"type": "websocket.send", "text": "hello"}, output)
        await incoming.put({"type": "websocket.receive", "text": "close"})
        await asyncio.wait_for(task, 5)
        self.assertEqual(
            {"type": "websocket.close", "code": 1001, "reason": "server-refresh"},
            output[-1],
        )
        upstream = self.backend.websockets[0]
        self.assertEqual(b"client=one", upstream["query_string"])
        self.assertIn((b"cookie", b"session=synthetic"), upstream["headers"])
        self.assertIn((b"origin", b"https://redmine.example.test"), upstream["headers"])
        self.assertIn((b"x-forwarded-for", b"203.0.113.9"), upstream["headers"])

    async def test_client_websocket_close_reason_reaches_rails(self):
        wire_path = Path(self.directory.name) / "wire.sock"
        closed = asyncio.get_running_loop().create_future()

        async def wire_backend(connection):
            try:
                await connection.recv()
            except ConnectionClosed as exc:
                closed.set_result((exc.rcvd.code, exc.rcvd.reason))

        async with unix_serve(wire_backend, path=str(wire_path)):
            os.chmod(wire_path, stat.S_IRUSR | stat.S_IWUSR)
            front = PythonFrontController(
                puma_socket=wire_path, public_host="redmine.example.test"
            )
            await self._assert_client_close_reason(front)
            self.assertEqual(
                (4000, "reauthenticate"), await asyncio.wait_for(closed, 5)
            )

    async def test_abnormal_client_disconnect_remains_abnormal_upstream(self):
        for code in (1004, 1005, 1006, 1015, 1016, 2000, 2999, 5000):
            with self.subTest(code=code):
                wire_path = Path(self.directory.name) / f"abnormal-{code}.sock"
                closed = asyncio.get_running_loop().create_future()

                async def wire_backend(connection, closed=closed):
                    try:
                        await connection.recv()
                    except ConnectionClosed as exc:
                        closed.set_result(exc.rcvd)

                async with unix_serve(wire_backend, path=str(wire_path)):
                    os.chmod(wire_path, stat.S_IRUSR | stat.S_IWUSR)
                    front = PythonFrontController(
                        puma_socket=wire_path, public_host="redmine.example.test"
                    )
                    await self._assert_client_close_reason(front, code=code, reason="")
                    self.assertIsNone(await asyncio.wait_for(closed, 5))

    async def _assert_client_close_reason(
        self, front, code=4000, reason="reauthenticate"
    ):
        incoming = asyncio.Queue()
        await incoming.put({"type": "websocket.connect"})
        output = []
        scope = {
            "type": "websocket",
            "scheme": "wss",
            "root_path": "",
            "raw_path": b"/cable",
            "query_string": b"",
            "headers": [(b"host", b"redmine.example.test")],
            "client": ("203.0.113.9", 1234),
            "subprotocols": ["actioncable-v1-json"],
        }

        async def receive():
            return await incoming.get()

        async def send(message):
            output.append(message)

        task = asyncio.create_task(front(scope, receive, send))
        for _ in range(100):
            if output:
                break
            await asyncio.sleep(0.02)
        self.assertEqual("websocket.accept", output[0]["type"])
        await incoming.put(
            {"type": "websocket.disconnect", "code": code, "reason": reason}
        )
        await asyncio.wait_for(task, 5)

    def test_public_host_validation_rejects_invalid_labels_and_ports(self):
        self.assertTrue(valid_public_host("redmine.example.test:8443"))
        self.assertFalse(valid_public_host("redmine..example.test"))
        self.assertFalse(valid_public_host("redmine.example.test:99999"))
        self.assertFalse(valid_public_host("-redmine.example.test"))

    def test_configurable_limits_and_upstream_framing_rejection(self):
        with patch.dict(
            os.environ, {"REDMINE_PYTHON_FRONT_HEADER_COUNT": "3"}, clear=True
        ):
            self.assertEqual(3, ProxyLimits.from_environment().header_count)
        with (
            patch.dict(
                os.environ, {"REDMINE_PYTHON_FRONT_HEADER_COUNT": "0"}, clear=True
            ),
            self.assertRaises(ValueError),
        ):
            ProxyLimits.from_environment()
        with self.assertRaises(ProxyUpstreamError):
            self.front._response_headers(
                [(b"content-length", b"1"), (b"content-length", b"1")]
            )
        with self.assertRaises(ProxyUpstreamError):
            self.front._response_headers(
                [(b"content-length", b"1"), (b"transfer-encoding", b"chunked")]
            )
        for header in (b"date", b"server"):
            with self.subTest(header=header), self.assertRaises(ProxyUpstreamError):
                self.front._response_headers(
                    [(header, b"first"), (header.title(), b"second")]
                )

    def test_minimum_header_limits_support_date_and_bounded_error(self):
        for name, invalid, valid in (
            ("header_count", 2, 3),
            ("header_total_bytes", 68, 69),
            ("header_value_bytes", 28, 29),
        ):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, name):
                    ProxyLimits(**{name: invalid})
                with patch.dict(
                    os.environ, {f"REDMINE_PYTHON_FRONT_{name.upper()}": str(invalid)},
                    clear=True,
                ), self.assertRaisesRegex(ValueError, name):
                    ProxyLimits.from_environment()
                with patch.dict(
                    os.environ, {f"REDMINE_PYTHON_FRONT_{name.upper()}": str(valid)},
                    clear=True,
                ):
                    self.assertEqual(valid, getattr(ProxyLimits.from_environment(), name))

    async def test_minimum_header_limits_emit_one_bounded_start(self):
        limits = ProxyLimits(
            header_count=3, header_total_bytes=69, header_value_bytes=29,
        )
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            limits=limits,
        )
        cases = (
            ([(b"x", b"1")] * 3, 502),
            ([(b"x", b"1" * 30)], 502),
            ([(b"content-length", b"0"), (b"cache-control", b"no-store")], 200),
        )
        for headers, expected_status in cases:
            with self.subTest(expected_status=expected_status, headers=headers):
                async def fake_http(_scope, _receive, send):
                    await send({"type": "http.response.start", "status": 200,
                                "headers": headers})
                    await send({"type": "http.response.body",
                                "body": b"" if expected_status == 200 else b"private"})

                with patch.object(front, "_http", fake_http):
                    output = await self.request(front=front, method="GET", path=b"/issues",
                                                query=b"", chunks=[b""])
                self.assertEqual(["http.response.start", "http.response.body"],
                                 [message["type"] for message in output])
                self.assertEqual(expected_status, output[0]["status"])
                emitted = output[0]["headers"]
                self.assertLessEqual(len(emitted), 3)
                self.assertLessEqual(sum(len(name) + len(value) for name, value in emitted), 69)
                self.assertTrue(all(len(value) <= 29 for _, value in emitted))
                dates = [value for name, value in emitted if name == b"date"]
                self.assertEqual(1, len(dates))
                self.assertEqual(29, len(dates[0]))
                if expected_status == 502:
                    self.assertEqual(3, len(emitted))
                    self.assertEqual(69, sum(len(name) + len(value)
                                             for name, value in emitted))
                    self.assertEqual(b"", output[1]["body"])
                else:
                    self.assertEqual(b"", output[1]["body"])

    def test_upstream_reserves_final_date_header_budget(self):
        self.assertEqual(33, FALLBACK_DATE_FIELD_BYTES)
        count_headers = [(f"x-test-{index}".encode(), b"1") for index in range(127)]
        self.assertEqual(count_headers, self.front._response_headers(count_headers))
        with self.assertRaises(ProxyUpstreamError):
            self.front._response_headers(count_headers + [(b"x-last", b"1")])
        self.assertEqual(128, len(self.front._response_headers(
            count_headers + [(b"date", b"Mon, 01 Jan 2024 00:00:00 GMT")]
        )))
        self.assertEqual(128, len(self.front._response_headers(
            count_headers + [(b"x-last", b"1")], reserve_date=False,
        )))

        byte_headers = [(f"x{index}".encode(), b"1" * size)
                        for index, size in enumerate((16384, 16384, 16384, 16343))]
        self.assertEqual(65536 - FALLBACK_DATE_FIELD_BYTES, sum(
            len(name) + len(value) for name, value in byte_headers
        ))
        self.assertEqual(byte_headers, self.front._response_headers(byte_headers))
        oversized = byte_headers[:-1] + [(b"x3", b"1" * 16344)]
        with self.assertRaises(ProxyUpstreamError):
            self.front._response_headers(oversized)
        self.assertEqual(5, len(self.front._response_headers(
            byte_headers + [(b"date", b"Mon, 01 Jan 2024 00:00:00 GMT")]
        )))

    async def test_final_http_send_enforces_count_and_byte_budget(self):
        count_headers = [(f"x-test-{index}".encode(), b"1") for index in range(127)]
        byte_headers = [(f"x{index}".encode(), b"1" * size)
                        for index, size in enumerate((16384, 16384, 16384, 16343))]
        dated = [(b"date", b"Mon, 01 Jan 2024 00:00:00 GMT")]
        owner_headers = self.front._projects_xml_headers(
            [(f"x-owner-{index}".encode(), b"1") for index in range(124)], b"owner"
        )
        self.assertIsNotNone(owner_headers)
        self.assertEqual(128, len(owner_headers))
        cases = (
            (count_headers, 200, 128, None),
            (count_headers + [(b"x-last", b"1")], 502, None, None),
            (byte_headers, 200, 5, 65536),
            (byte_headers[:-1] + [(b"x3", b"1" * 16344)], 502, None, None),
            (count_headers + dated, 200, 128, None),
            (byte_headers + dated, 200, 5, 65536),
            (owner_headers, 502, None, None),
        )
        for headers, status, count, total in cases:
            with self.subTest(status=status, header_count=len(headers), total=total):
                async def fake_http(_scope, _receive, send):
                    await send({"type": "http.response.start", "status": 200,
                                "headers": headers})
                    await send({"type": "http.response.body", "body": b"native"})

                with patch.object(self.front, "_http", fake_http):
                    output = await self.request(method="GET", path=b"/issues",
                                                query=b"", chunks=[b""])
                self.assertEqual(status, output[0]["status"])
                emitted = output[0]["headers"]
                self.assertLessEqual(len(emitted), self.front.limits.header_count)
                self.assertLessEqual(sum(len(name) + len(value) for name, value in emitted),
                                     self.front.limits.header_total_bytes)
                self.assertEqual(1, sum(name.lower() == b"date" for name, _ in emitted))
                if status == 200:
                    self.assertEqual(count, len(emitted))
                    if total is not None:
                        self.assertEqual(total, sum(len(name) + len(value)
                                                    for name, value in emitted))
                    self.assertEqual(b"native", output[1]["body"])
                else:
                    self.assertEqual(b"", output[1]["body"])

    async def test_gateway_overflow_returns_empty_bounded_response(self):
        async def gateway(_scope, _receive, send):
            await send({
                "type": "http.response.start", "status": 200,
                "headers": [(f"x-gateway-{index}".encode(), b"1")
                            for index in range(128)],
            })
            await send({"type": "http.response.body", "body": b"private gateway body"})

        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            git_gateway=gateway,
        )
        output = await self.request(
            front=front, method="GET",
            path=b"/projects/ecookbook/git_host_connections", query=b"", chunks=[b""],
        )
        self.assertEqual(502, output[0]["status"])
        self.assertEqual([(b"content-length", b"0"), (b"cache-control", b"no-store")],
                         [(name, value) for name, value in output[0]["headers"]
                          if name != b"date"])
        self.assertEqual(1, sum(name == b"date" for name, _ in output[0]["headers"]))
        self.assertEqual(b"", b"".join(message.get("body", b"") for message in output[1:]))

    async def test_duplicate_upstream_date_or_server_returns_bounded_error(self):
        for header in (b"date", b"server"):
            with self.subTest(header=header):
                self.backend.scripted_responses = [
                    (200, [(header, b"first"), (header.title(), b"second")], [b"invalid"])
                ]
                response = await self.request(method="GET", path=b"/issues", query=b"", chunks=[b""])
                self.assertEqual(502, response[0]["status"])
                names = [name.lower() for name, _ in response[0]["headers"]]
                self.assertEqual(1, names.count(b"date"))
                self.assertEqual(0, names.count(b"server"))
                self.assertNotIn(b"invalid", b"".join(item.get("body", b"") for item in response[1:]))

    def test_production_launcher_disables_uvicorn_date_and_server(self):
        certificate = Path(self.directory.name) / "front.crt"
        private_key = Path(self.directory.name) / "front.key"
        certificate.write_text("synthetic certificate\n", encoding="ascii")
        private_key.write_text("synthetic private key\n", encoding="ascii")
        private_key.chmod(0o600)
        environment = {
            "REDMINE_PYTHON_FRONT_TLS_CERT_FILE": str(certificate),
            "REDMINE_PYTHON_FRONT_TLS_KEY_FILE": str(private_key),
            "REDMINE_PYTHON_FRONT_PUMA_SOCKET": str(self.socket_path),
            "REDMINE_PYTHON_FRONT_PUBLIC_HOST": "redmine.example.test",
        }
        with (patch.dict(os.environ, environment, clear=True),
              patch.object(sys, "argv", ["python_front_controller.py"]),
              patch("uvicorn.run") as run):
            front_main()
        self.assertIs(run.call_args.kwargs["date_header"], False)
        self.assertIs(run.call_args.kwargs["server_header"], False)

    async def test_uvicorn_wire_has_singleton_application_headers(self):
        current_front = [self.front]

        async def application(scope, receive, send):
            if scope["type"] == "http":
                scope = {**scope, "scheme": "https"}
            await current_front[0](scope, receive, send)

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.setblocking(False)
        port = listener.getsockname()[1]
        config = uvicorn.Config(
            application, host="127.0.0.1", port=port, http="h11", lifespan="off",
            log_config=None, access_log=False, date_header=False, server_header=False,
        )
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[listener]))

        async def wire(path, *, host=b"redmine.example.test", raw=None):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            request = raw if raw is not None else (
                b"GET " + path + b" HTTP/1.1\r\nHost: " + host
                + b"\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n"
            )
            writer.write(request)
            await writer.drain()
            response = await asyncio.wait_for(reader.read(), 5)
            writer.close()
            await writer.wait_closed()
            head, _, body = response.partition(b"\r\n\r\n")
            lines = head.split(b"\r\n")
            fields = [(name.lower(), value.strip()) for name, value in
                      (line.split(b":", 1) for line in lines[1:])]
            self.assertLessEqual(sum(name == b"date" for name, _ in fields), 1)
            self.assertLessEqual(sum(name == b"server" for name, _ in fields), 1)
            return int(lines[0].split()[1]), fields, body

        try:
            for _ in range(100):
                if server.started:
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(server.started)

            rails_date = b"Mon, 01 Jan 2024 00:00:00 GMT"
            self.backend.scripted_responses = [(
                200,
                [(b"Date", rails_date), (b"Server", b"Puma"),
                 (b"content-type", b"text/plain"), (b"cache-control", b"private"),
                 (b"etag", b'W/"rails"'), (b"x-frame-options", b"SAMEORIGIN")],
                [b"Rails response"],
            )]
            status, fields, body = await wire(b"/issues")
            self.assertEqual(200, status)
            self.assertIn((b"date", rails_date), fields)
            self.assertIn((b"server", b"Puma"), fields)
            self.assertIn((b"cache-control", b"private"), fields)
            self.assertIn((b"etag", b'W/"rails"'), fields)
            self.assertIn((b"x-frame-options", b"SAMEORIGIN"), fields)
            self.assertIn(b"Rails response", body)

            self.backend.scripted_responses = [(
                200,
                [(f"x-test-{index}".encode(), b"1") for index in range(127)]
                + [(b"content-length", b"0")],
                [b""],
            )]
            status, fields, body = await wire(b"/issues")
            self.assertEqual(502, status)
            self.assertIn((b"content-length", b"0"), fields)
            self.assertEqual(b"", body)
            self.assertEqual(1, sum(name == b"date" for name, _ in fields))
            self.assertFalse(any(name.startswith(b"x-test-") for name, _ in fields))

            _fixture, documents_front, approval = self.prepare_project_documents_index_xml_owner()
            current_front[0] = documents_front
            self.backend.scripted_responses = [approval, approval]
            status, fields, body = await wire(b"/projects/3/documents.xml")
            self.assertEqual(200, status)
            self.assertEqual(1, sum(name == b"date" for name, _ in fields))
            self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), fields)
            self.assertTrue(any(name == b"etag" for name, _ in fields))
            self.assertFalse(any(name.startswith(b"x-redmine-python-") for name, _ in fields))
            self.assertIn(b"<documents", body)
            self.assertEqual(1, documents_front.project_documents_index_xml_owned_responses)

            _fixture, wiki_front, approval = self.prepare_wiki_index_xml_owner()
            current_front[0] = wiki_front
            self.backend.scripted_responses = [approval, approval]
            status, fields, body = await wire(b"/projects/ecookbook/wiki/index.xml")
            self.assertEqual(200, status)
            self.assertEqual(1, sum(name == b"date" for name, _ in fields))
            self.assertFalse(any(name.startswith(b"x-redmine-python-") for name, _ in fields))
            self.assertIn(b"<wiki", body)
            self.assertEqual(1, wiki_front.wiki_index_xml_owned_responses)

            current_front[0] = self.front
            for path, host, expected in ((b"/issues", b"invalid.example.test", 400),
                                         (b"/projects/ecookbook/git_host_connections", b"redmine.example.test", 503)):
                status, fields, _body = await wire(path, host=host)
                self.assertEqual(expected, status)
                dates = [value for name, value in fields if name == b"date"]
                self.assertEqual(1, len(dates))
                self.assertIsNotNone(parsedate_to_datetime(dates[0].decode("ascii")))
                self.assertFalse(any(name == b"server" for name, _ in fields))

            current_front[0] = PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                limits=ProxyLimits(
                    header_count=3, header_total_bytes=69, header_value_bytes=29,
                ),
            )
            status, fields, body = await wire(b"/issues")
            self.assertEqual(502, status)
            self.assertEqual(b"", body)
            self.assertIn((b"content-length", b"0"), fields)
            self.assertIn((b"cache-control", b"no-store"), fields)
            self.assertEqual(1, sum(name == b"date" for name, _ in fields))
            application_fields = [(name, value) for name, value in fields
                                  if name != b"connection"]
            self.assertEqual(3, len(application_fields))
            self.assertEqual(69, sum(len(name) + len(value)
                                     for name, value in application_fields))

            status, fields, _body = await wire(b"", raw=b"NOT VALID\r\n\r\n")
            self.assertEqual(400, status)
            self.assertEqual(0, sum(name == b"date" for name, _ in fields))
            self.assertEqual(0, sum(name == b"server" for name, _ in fields))
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)

    async def test_oversized_websocket_message_closes_before_reaching_rails(self):
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            limits=ProxyLimits(websocket_message_bytes=3),
        )
        incoming = asyncio.Queue()
        await incoming.put({"type": "websocket.connect"})
        output = []
        scope = {
            "type": "websocket",
            "scheme": "wss",
            "root_path": "",
            "raw_path": b"/cable",
            "query_string": b"",
            "headers": [(b"host", b"redmine.example.test")],
            "client": ("203.0.113.9", 1234),
            "subprotocols": ["actioncable-v1-json"],
        }

        async def receive():
            return await incoming.get()

        async def send(message):
            output.append(message)

        task = asyncio.create_task(front(scope, receive, send))
        for _ in range(100):
            if output:
                break
            await asyncio.sleep(0.02)
        self.assertEqual("websocket.accept", output[0]["type"])
        await incoming.put({"type": "websocket.receive", "text": "too large"})
        await asyncio.wait_for(task, 5)
        self.assertEqual(1009, output[-1]["code"])
        self.assertEqual([], self.backend.websocket_messages)

    async def test_websocket_connection_does_not_consume_http_capacity(self):
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            limits=ProxyLimits(http_connections=1, websocket_connections=1),
        )
        incoming = asyncio.Queue()
        await incoming.put({"type": "websocket.connect"})
        output = []
        scope = {
            "type": "websocket",
            "scheme": "wss",
            "root_path": "",
            "raw_path": b"/cable",
            "query_string": b"",
            "headers": [(b"host", b"redmine.example.test")],
            "client": ("203.0.113.9", 1234),
            "subprotocols": ["actioncable-v1-json"],
        }

        async def receive():
            return await incoming.get()

        async def send(message):
            output.append(message)

        task = asyncio.create_task(front(scope, receive, send))
        for _ in range(100):
            if output:
                break
            await asyncio.sleep(0.02)
        self.assertEqual("websocket.accept", output[0]["type"])
        http_response = await self.request(front=front, method="GET", chunks=[b""])
        self.assertEqual(201, http_response[0]["status"])
        await incoming.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, 5)

    def prepare_project_route(self):
        database_path = Path(self.directory.name) / "projects.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, "
                "identifier TEXT, description TEXT, homepage TEXT, status INTEGER, "
                "is_public INTEGER, inherit_members INTEGER, created_on TEXT, "
                "updated_on TEXT, parent_id INTEGER, default_version_id INTEGER, "
                "default_assigned_to_id INTEGER)"
            )
            database.execute("CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT)")
            database.execute(
                "INSERT INTO projects VALUES "
                "(1, 'Example', 'example', 'Description', '', 1, 1, 0, "
                "'2026-12-10 00:00:00', '2026-12-10 00:01:00', NULL, NULL, NULL)"
            )
        self.backend.response_status = 200
        body = project_json(database_path, 1)
        self.backend.response_headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"etag", b'"rails-etag"'),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [body[:25], body[25:]]
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            project_database=database_path,
        )
        return database_path, body, front

    def prepare_project_owner(self):
        database_path, original, _ = self.prepare_project_route()
        previous_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        if hasattr(time, "tzset"):
            time.tzset()

        def restore_tz():
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            if hasattr(time, "tzset"):
                time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-project-owner-token-for-tests-only"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            project_database=database_path, project_owner_mode=True,
            project_owner_token=token,
        )
        return database_path, original, token, front

    async def test_project_owner_uses_private_preflight_and_exact_json(self):
        database_path, _, token, front = self.prepare_project_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [
            (PROJECT_PREFLIGHT_HEADER, b"approved"),
            (b"content-type", b"text/plain"),
            (b"etag", b'"rails-preflight"'),
            (b"cache-control", b"public"),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/projects/1.json", query=b"",
            chunks=[b""], headers=[
                (b"host", b"redmine.example.test"),
                (PROJECT_PREFLIGHT_HEADER, b"forged"),
            ],
        )
        expected = project_owned_json(database_path, 1)
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.project_owned_responses)
        self.assertEqual(0, front.project_promotions)
        self.assertEqual(
            [(PROJECT_PREFLIGHT_HEADER, token)],
            [(name, value) for name, value in self.backend.requests[-1]["headers"]
             if name == PROJECT_PREFLIGHT_HEADER],
        )
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"no-store"), headers)
        self.assertIn((b"set-cookie", b"session=rails; Secure; HttpOnly"), headers)
        for name in (PROJECT_PREFLIGHT_HEADER, b"etag"):
            self.assertNotIn(name, [header[0] for header in headers])

    async def test_project_version_approval_is_single_and_bound_to_snapshot(self):
        database_path, original, _, front = self.prepare_project_owner()
        name = "Version & <日本語>"
        values = ("project-version-v1", "1", "3", name)
        digest = hashlib.sha256(b"".join(
            str(len(value.encode("utf-8"))).encode("ascii") + b":" + value.encode("utf-8")
            for value in values
        )).hexdigest().encode("ascii")
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("CREATE TABLE versions (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT)")
            database.execute("INSERT INTO versions VALUES (3, 1, ?)", (name,))
            database.execute("UPDATE projects SET default_version_id = 3 WHERE id = 1")
        self.backend.scripted_responses = [
            (204, [(PROJECT_PREFLIGHT_HEADER, b"approved"),
                   (PROJECT_VERSION_DIGEST_HEADER, digest)], [b""])
        ]
        output = await self.request(
            front=front, method="GET", path=b"/projects/1.json", query=b"", chunks=[b""],
        )
        self.assertEqual(200, output[0]["status"])
        body = b"".join(item.get("body", b"") for item in output[1:])
        self.assertEqual({"id": 3, "name": name}, json.loads(body)["project"]["default_version"])
        self.assertNotIn(PROJECT_VERSION_DIGEST_HEADER, [name for name, _ in output[0]["headers"]])
        self.assertEqual(1, front.project_owned_responses)

        for approval in ([], [(PROJECT_VERSION_DIGEST_HEADER, b"invalid")],
                         [(PROJECT_VERSION_DIGEST_HEADER, digest)] * 2):
            with self.subTest(approval=approval):
                self.backend.scripted_responses = [
                    (204, [(PROJECT_PREFLIGHT_HEADER, b"approved"), *approval], [b""]),
                    (200, [(b"content-type", b"application/json")], [original]),
                ]
                output = await self.request(
                    front=front, method="GET", path=b"/projects/1.json", query=b"",
                    chunks=[b""],
                )
                self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
                self.assertEqual(1, front.project_owned_responses)

    async def test_project_owner_denial_and_failed_renderer_use_rails(self):
        database_path, original, _, front = self.prepare_project_owner()
        self.backend.response_status = 403
        self.backend.response_headers = [(b"content-type", b"text/plain")]
        self.backend.response_chunks = [b"denied"]
        output = await self.request(
            front=front, method="GET", path=b"/projects/1.json", query=b"", chunks=[b""],
        )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(b"denied", b"".join(item.get("body", b"") for item in output[1:]))
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("INSERT INTO custom_fields VALUES (1, 'ProjectCustomField')")
        self.backend.scripted_responses = [
            (204, [(PROJECT_PREFLIGHT_HEADER, b"approved")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        self.backend.requests.clear()
        output = await self.request(
            front=front, method="GET", path=b"/projects/1.json", query=b"", chunks=[b""],
        )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertNotIn(PROJECT_PREFLIGHT_HEADER, [
            name for name, _ in self.backend.requests[-1]["headers"]
        ])
        self.assertEqual(0, front.project_owned_responses)

    async def test_project_owner_rejects_invalid_approval_and_ineligible_requests(self):
        _, original, _, front = self.prepare_project_owner()
        self.backend.scripted_responses = [
            (204, [(PROJECT_PREFLIGHT_HEADER, b"wrong")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/projects/1.json", query=b"", chunks=[b""],
        )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.project_owned_responses)
        self.backend.scripted_responses.clear()
        self.backend.response_status = 200
        self.backend.response_headers = [(b"content-type", b"application/json")]
        self.backend.response_chunks = [original]
        for method, path, query, chunks, extra in (
            ("GET", b"/projects/01.json", b"", [b""], []),
            ("GET", b"/projects/0.json", b"", [b""], []),
            ("GET", b"/projects/9223372036854775808.json", b"", [b""], []),
            ("GET", b"/projects/1.xml", b"", [b""], []),
            ("POST", b"/projects/1.json", b"", [b""], []),
            ("GET", b"/projects/1.json", b"include=trackers", [b""], []),
            ("GET", b"/projects/1.json", b"", [b"body"], []),
            ("GET", b"/projects/1.json", b"", [b""], [(b"range", b"bytes=0-1")]),
            ("GET", b"/projects/1.json", b"", [b""], [(b"if-none-match", b'"x"')]),
            ("GET", b"/projects/1.json", b"", [b""], [(b"x-redmine-nometa", b"1")]),
        ):
            with self.subTest(method=method, path=path, query=query, extra=extra):
                await self.request(
                    front=front, method=method, path=path, query=query, chunks=chunks,
                    headers=[(b"host", b"redmine.example.test"), *extra],
                )
                self.assertNotIn(PROJECT_PREFLIGHT_HEADER, [
                    name for name, _ in self.backend.requests[-1]["headers"]
                ])
        self.assertEqual(0, front.project_owned_responses)

    def test_project_owner_requires_utc_distinct_token_and_safe_database(self):
        database_path, _, token, _ = self.prepare_project_owner()
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                project_database=database_path, project_owner_mode=True,
                project_owner_token=token,
                issue_status_database=database_path, issue_status_owner_mode=True,
                issue_status_owner_token=token,
            )
        os.environ.pop("TZ")
        if hasattr(time, "tzset"):
            time.tzset()
        with self.assertRaisesRegex(ValueError, "timezone must be UTC"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                project_database=database_path, project_owner_mode=True,
                project_owner_token=token,
            )
        os.environ["TZ"] = "UTC"
        if hasattr(time, "tzset"):
            time.tzset()
        alias = Path(self.directory.name) / "alias.sqlite3"
        alias.symlink_to(database_path)
        with self.assertRaisesRegex(ValueError, "database is invalid"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                project_database=alias, project_owner_mode=True,
                project_owner_token=token,
            )

    async def test_simple_project_candidate_runs_after_rails_and_preserves_response(
        self,
    ):
        database_path, body, front = self.prepare_project_route()
        with patch(
            "python_front_controller.project_json_with_oracle",
            wraps=project_json_with_oracle,
        ) as reader:
            output = await self.request(
                front=front,
                method="GET",
                path=b"/projects/1.json",
                query=b"",
                chunks=[b""],
            )
        reader.assert_called_once_with(database_path, 1, body)
        self.assertEqual(1, front.project_promotions)
        self.assertEqual(200, output[0]["status"])
        for header in self.backend.response_headers:
            self.assertIn(header, output[0]["headers"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(b"/projects/1.json", self.backend.requests[-1]["raw_path"])

    async def test_project_candidate_preserves_extension_and_falls_back_on_mismatch(
        self,
    ):
        database_path, body, front = self.prepare_project_route()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE projects SET name = 'Changed' WHERE id = 1")
        output = await self.request(
            front=front,
            method="GET",
            path=b"/projects/1.json",
            query=b"",
            chunks=[b""],
        )
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        for header in self.backend.response_headers:
            self.assertIn(header, output[0]["headers"])
        self.assertEqual(0, front.project_promotions)

        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE projects SET name = 'Example' WHERE id = 1")
        plugin_body = json.loads(body)
        plugin_body["project"]["plugin_field"] = "preserved"
        plugin_bytes = json.dumps(plugin_body, separators=(",", ":")).encode()
        self.backend.response_chunks = [plugin_bytes]
        self.backend.response_headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(plugin_bytes)).encode()),
        ]
        output = await self.request(
            front=front,
            method="GET",
            path=b"/projects/1.json",
            query=b"",
            chunks=[b""],
        )
        self.assertEqual(
            plugin_bytes, b"".join(item.get("body", b"") for item in output[1:])
        )
        self.assertEqual(1, front.project_promotions)

        plugin_body["project"]["name"] = "Masked by plugin"
        masked_bytes = json.dumps(plugin_body, separators=(",", ":")).encode()
        self.backend.response_chunks = [masked_bytes]
        self.backend.response_headers[1] = (
            b"content-length",
            str(len(masked_bytes)).encode(),
        )
        output = await self.request(
            front=front,
            method="GET",
            path=b"/projects/1.json",
            query=b"",
            chunks=[b""],
        )
        self.assertEqual(
            masked_bytes, b"".join(item.get("body", b"") for item in output[1:])
        )
        self.assertEqual(1, front.project_promotions)

        database_path.unlink()
        output = await self.request(
            front=front,
            method="GET",
            path=b"/projects/1.json",
            query=b"",
            chunks=[b""],
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(
            masked_bytes, b"".join(item.get("body", b"") for item in output[1:])
        )
        self.assertEqual(1, front.project_promotions)

    async def test_project_candidate_never_handles_other_rails_requests(self):
        _, body, front = self.prepare_project_route()
        requests = [
            ("GET", b"/projects/1.json", b"include=trackers", [b""]),
            ("GET", b"/projects/example.json", b"", [b""]),
            ("POST", b"/projects/1.json", b"", [b""]),
            ("GET", b"/projects/1.json", b"", [b"request body"]),
        ]
        with patch(
            "python_front_controller.project_json_with_oracle",
            wraps=project_json_with_oracle,
        ) as reader:
            for method, path, query, chunks in requests:
                output = await self.request(
                    front=front,
                    method=method,
                    path=path,
                    query=query,
                    chunks=chunks,
                )
                self.assertEqual(200, output[0]["status"])
                self.assertEqual(
                    body, b"".join(item.get("body", b"") for item in output[1:])
                )
        reader.assert_not_called()
        self.assertEqual(0, front.project_promotions)

    async def test_project_candidate_does_not_replace_non_success_or_encoded_body(self):
        _, body, front = self.prepare_project_route()
        with patch(
            "python_front_controller.project_json_with_oracle",
            wraps=project_json_with_oracle,
        ) as reader:
            self.backend.response_status = 404
            output = await self.request(
                front=front,
                method="GET",
                path=b"/projects/1.json",
                query=b"",
                chunks=[b""],
            )
            self.assertEqual(404, output[0]["status"])
            self.backend.response_status = 200
            self.backend.response_headers.append((b"content-encoding", b"gzip"))
            output = await self.request(
                front=front,
                method="GET",
                path=b"/projects/1.json",
                query=b"",
                chunks=[b""],
            )
            self.assertEqual(
                body, b"".join(item.get("body", b"") for item in output[1:])
            )
        reader.assert_not_called()
        self.assertEqual(0, front.project_promotions)

    async def test_large_project_response_stays_on_rails_with_or_without_length(self):
        _, _, front = self.prepare_project_route()
        oversized = b"x" * (64 * 1024 + 1)
        self.backend.response_chunks = [oversized]
        with patch(
            "python_front_controller.project_json_with_oracle",
            wraps=project_json_with_oracle,
        ) as reader:
            for declared in (True, False):
                with self.subTest(declared=declared):
                    self.backend.response_headers = [
                        (b"content-type", b"application/json")
                    ]
                    if declared:
                        self.backend.response_headers.append(
                            (b"content-length", str(len(oversized)).encode())
                        )
                    output = await self.request(
                        front=front,
                        method="GET",
                        path=b"/projects/1.json",
                        query=b"",
                        chunks=[b""],
                    )
                    self.assertEqual(
                        oversized,
                        b"".join(item.get("body", b"") for item in output[1:]),
                    )
        reader.assert_not_called()
        self.assertEqual(0, front.project_promotions)

    async def test_slow_project_reader_returns_buffered_rails_response(self):
        database_path, body, _ = self.prepare_project_route()
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            project_database=database_path,
            limits=ProxyLimits(response_seconds=1),
        )
        release_reader = threading.Event()

        def slow_reader(*_args):
            release_reader.wait(2)
            return body

        try:
            with patch(
                "python_front_controller.project_json_with_oracle",
                side_effect=slow_reader,
            ) as reader:
                output = await self.request(
                    front=front,
                    method="GET",
                    path=b"/projects/1.json",
                    query=b"",
                    chunks=[b""],
                )
            reader.assert_called_once_with(database_path, 1, body)
        finally:
            release_reader.set()
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.project_promotions)

    def prepare_issue_route(self):
        database_path = Path(self.directory.name) / "issues.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "CREATE TABLE issues (id INTEGER PRIMARY KEY, subject TEXT, "
                "description TEXT, start_date TEXT, due_date TEXT, "
                "done_ratio INTEGER, is_private INTEGER, estimated_hours REAL, "
                "project_id INTEGER, tracker_id INTEGER, status_id INTEGER, "
                "priority_id INTEGER, author_id INTEGER, assigned_to_id INTEGER)"
            )
            database.execute(
                "INSERT INTO issues VALUES "
                "(7, 'A test issue', 'Description', '2026-12-01', NULL, "
                "35, 1, 2.5, 1, 2, 3, 4, 5, NULL)"
            )
        scalars = issue_scalars(database_path, 7)
        issue = {
            key: value
            for key, value in scalars.items()
            if not key.endswith("_id")
        }
        for key, value in scalars.items():
            if key.endswith("_id") and value is not None:
                issue[key.removesuffix("_id")] = {"id": value, "name": key}
        issue["plugin_field"] = {"enabled": True}
        body = json.dumps({"issue": issue}, separators=(",", ":")).encode()
        self.backend.response_status = 200
        self.backend.response_headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"etag", b'"rails-issue"'),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [body[:23], body[23:]]
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            issue_database=database_path,
        )
        return database_path, body, front

    async def test_issue_candidate_runs_after_rails_and_keeps_plugin_fields(self):
        database_path, body, front = self.prepare_issue_route()
        with patch(
            "python_front_controller.issue_json_with_oracle",
            wraps=issue_json_with_oracle,
        ) as reader:
            output = await self.request(
                front=front,
                method="GET",
                path=b"/issues/7.json",
                query=b"",
                chunks=[b""],
            )
        reader.assert_called_once_with(database_path, 7, body)
        self.assertEqual(1, front.issue_promotions)
        self.assertEqual(0, front.project_promotions)
        self.assertEqual(200, output[0]["status"])
        for header in self.backend.response_headers:
            self.assertIn(header, output[0]["headers"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(b"/issues/7.json", self.backend.requests[-1]["raw_path"])

    async def test_issue_candidate_falls_back_on_changed_data_or_missing_database(self):
        database_path, body, front = self.prepare_issue_route()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE issues SET subject = 'Changed' WHERE id = 7")
        output = await self.request(
            front=front,
            method="GET",
            path=b"/issues/7.json",
            query=b"",
            chunks=[b""],
        )
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.issue_promotions)
        database_path.unlink()
        output = await self.request(
            front=front,
            method="GET",
            path=b"/issues/7.json",
            query=b"",
            chunks=[b""],
        )
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.issue_promotions)

    async def test_issue_candidate_preserves_noncanonical_rails_json_bytes(self):
        _, body, front = self.prepare_issue_route()
        formatted = json.dumps(json.loads(body), indent=2).encode()
        self.backend.response_chunks = [formatted]
        self.backend.response_headers[1] = (
            b"content-length",
            str(len(formatted)).encode(),
        )
        output = await self.request(
            front=front,
            method="GET",
            path=b"/issues/7.json",
            query=b"",
            chunks=[b""],
        )
        self.assertEqual(
            formatted, b"".join(item.get("body", b"") for item in output[1:])
        )
        self.assertEqual(0, front.issue_promotions)

    async def test_issue_candidate_excludes_ineligible_and_denied_requests(self):
        _, body, front = self.prepare_issue_route()
        with patch(
            "python_front_controller.issue_json_with_oracle",
            wraps=issue_json_with_oracle,
        ) as reader:
            for method, path, query, chunks in (
                ("GET", b"/issues/7.json", b"include=journals", [b""]),
                ("GET", b"/issues/007.json", b"", [b""]),
                ("GET", b"/issues/not-an-id.json", b"", [b""]),
                ("POST", b"/issues/7.json", b"", [b""]),
                ("GET", b"/issues/7.json", b"", [b"request body"]),
            ):
                with self.subTest(method=method, path=path, query=query):
                    output = await self.request(
                        front=front,
                        method=method,
                        path=path,
                        query=query,
                        chunks=chunks,
                    )
                    self.assertEqual(
                        body,
                        b"".join(item.get("body", b"") for item in output[1:]),
                    )
            self.backend.response_status = 403
            output = await self.request(
                front=front,
                method="GET",
                path=b"/issues/7.json",
                query=b"",
                chunks=[b""],
            )
            self.assertEqual(403, output[0]["status"])
            self.backend.response_status = 404
            output = await self.request(
                front=front,
                method="GET",
                path=b"/issues/7.json",
                query=b"",
                chunks=[b""],
            )
            self.assertEqual(404, output[0]["status"])
            self.backend.response_status = 200
            self.backend.response_headers.append((b"content-encoding", b"gzip"))
            output = await self.request(
                front=front,
                method="GET",
                path=b"/issues/7.json",
                query=b"",
                chunks=[b""],
            )
            self.assertEqual(
                body, b"".join(item.get("body", b"") for item in output[1:])
            )
        reader.assert_not_called()
        self.assertEqual(0, front.issue_promotions)

    async def test_large_issue_response_stays_on_rails(self):
        _, _, front = self.prepare_issue_route()
        oversized = b"x" * (64 * 1024 + 1)
        self.backend.response_chunks = [oversized]
        with patch(
            "python_front_controller.issue_json_with_oracle",
            wraps=issue_json_with_oracle,
        ) as reader:
            for declared in (True, False):
                self.backend.response_headers = [(b"content-type", b"application/json")]
                if declared:
                    self.backend.response_headers.append(
                        (b"content-length", str(len(oversized)).encode())
                    )
                output = await self.request(
                    front=front,
                    method="GET",
                    path=b"/issues/7.json",
                    query=b"",
                    chunks=[b""],
                )
                self.assertEqual(
                    oversized, b"".join(item.get("body", b"") for item in output[1:])
                )
        reader.assert_not_called()
        self.assertEqual(0, front.issue_promotions)

    def prepare_issue_status_route(self):
        database_path = Path(self.directory.name) / "statuses.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT)"
            )
            database.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, "
                "status INTEGER, lastname TEXT)"
            )
            database.executemany(
                "INSERT INTO settings VALUES (?, ?, ?)",
                [(1, "login_required", "0"), (2, "rest_api_enabled", "1")],
            )
            database.execute(
                "INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous')"
            )
            database.execute(
                "CREATE TABLE issue_statuses (id INTEGER PRIMARY KEY, name TEXT, "
                "is_closed INTEGER, description TEXT, position INTEGER)"
            )
            database.executemany(
                "INSERT INTO issue_statuses VALUES (?, ?, ?, ?, ?)",
                [(1, "New", 0, None, 2), (2, "Resolved", 1, "Done", 1)],
            )
        payload = {
            "issue_statuses": [
                {
                    "id": 2,
                    "name": "Resolved",
                    "is_closed": True,
                    "description": "Done",
                    "plugin_field": "kept",
                },
                {"id": 1, "name": "New", "is_closed": False, "description": None},
            ]
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.backend.response_status = 200
        self.backend.response_headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"etag", b'"rails-statuses"'),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [body[:20], body[20:]]
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            issue_status_database=database_path,
        )
        return database_path, body, front

    async def test_issue_status_candidate_runs_after_rails_and_keeps_plugin_fields(self):
        database_path, body, front = self.prepare_issue_status_route()
        with patch(
            "python_front_controller.issue_status_json_with_oracle",
            wraps=issue_status_json_with_oracle,
        ) as reader:
            output = await self.request(
                front=front,
                method="GET",
                path=b"/issue_statuses.json",
                query=b"",
                chunks=[b""],
            )
        reader.assert_called_once_with(database_path, body)
        self.assertEqual(1, front.issue_status_promotions)
        self.assertEqual(200, output[0]["status"])
        for header in self.backend.response_headers:
            self.assertIn(header, output[0]["headers"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))

    async def test_issue_status_candidate_falls_back_on_changed_data_or_bytes(self):
        database_path, body, front = self.prepare_issue_status_route()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE issue_statuses SET name = 'Changed' WHERE id = 1")
        output = await self.request(
            front=front,
            method="GET",
            path=b"/issue_statuses.json",
            query=b"",
            chunks=[b""],
        )
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.issue_status_promotions)

        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE issue_statuses SET name = 'New' WHERE id = 1")
        formatted = json.dumps(json.loads(body), indent=2).encode()
        self.backend.response_chunks = [formatted]
        self.backend.response_headers[1] = (
            b"content-length",
            str(len(formatted)).encode(),
        )
        output = await self.request(
            front=front,
            method="GET",
            path=b"/issue_statuses.json",
            query=b"",
            chunks=[b""],
        )
        self.assertEqual(formatted, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.issue_status_promotions)

    async def test_issue_status_candidate_skips_denied_and_ineligible_requests(self):
        _, body, front = self.prepare_issue_status_route()
        with patch(
            "python_front_controller.issue_status_json_with_oracle",
            wraps=issue_status_json_with_oracle,
        ) as reader:
            for method, path, query, chunks in (
                ("GET", b"/issue_statuses.json", b"key=invalid", [b""]),
                ("GET", b"/issue_statuses.json/", b"", [b""]),
                ("GET", b"/issue_statuses.xml", b"", [b""]),
                ("POST", b"/issue_statuses.json", b"", [b""]),
                ("GET", b"/issue_statuses.json", b"", [b"body"]),
            ):
                with self.subTest(method=method, path=path, query=query):
                    output = await self.request(
                        front=front,
                        method=method,
                        path=path,
                        query=query,
                        chunks=chunks,
                    )
                    self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
            self.backend.response_status = 401
            output = await self.request(
                front=front,
                method="GET",
                path=b"/issue_statuses.json",
                query=b"",
                chunks=[b""],
            )
            self.assertEqual(401, output[0]["status"])
            self.backend.response_status = 200
            self.backend.response_headers.append((b"content-encoding", b"gzip"))
            output = await self.request(
                front=front,
                method="GET",
                path=b"/issue_statuses.json",
                query=b"",
                chunks=[b""],
            )
            self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        reader.assert_not_called()
        self.assertEqual(0, front.issue_status_promotions)

    def prepare_issue_status_owner(self):
        database_path, original_body, _ = self.prepare_issue_status_route()
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-test-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            issue_status_database=database_path,
            issue_status_owner_mode=True,
            issue_status_owner_token=token,
        )
        return database_path, original_body, token, front

    async def test_default_owner_admission_keeps_json_and_xml_on_one_rails_request(self):
        self.assertFalse(_PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
        )._owner_admitted())
        _, _, _, json_front = self.prepare_issue_status_owner()
        _, xml_front, _ = self.prepare_issue_status_xml_owner()
        for fixture, path in (
            (json_front, b"/issue_statuses.json"),
            (xml_front, b"/issue_statuses.xml"),
        ):
            front = _PythonFrontController(**fixture._test_init_kwargs)
            self.assertIs(type(front), _PythonFrontController)
            self.assertNotIn("_test_admitted", vars(front))
            self.backend.requests.clear()
            self.backend.scripted_responses = []
            self.backend.response_status = 200
            self.backend.response_headers = [
                (b"content-type", b"application/xml"),
                (b"etag", b'W/"native"'),
                (b"cache-control", b"private"),
            ]
            self.backend.response_chunks = [b"<native/>"]
            counters = {name: value for name, value in vars(front).items()
                        if name.endswith("_owned_responses")}
            output = await self.request(
                front=front, method="GET", path=path, query=b"", chunks=[b""],
                headers=[(b"host", b"redmine.example.test"),
                         (b"accept-encoding", b"identity")],
            )
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(b"<native/>", output[1]["body"])
            native_headers = dict(output[0]["headers"])
            for name, value in self.backend.response_headers:
                self.assertEqual(value, native_headers.get(name))
            self.assertEqual(1, len(self.backend.requests))
            self.assertFalse(any(
                name.startswith(b"x-redmine-python-")
                for name, _ in self.backend.requests[0]["headers"]
            ))
            self.assertEqual(counters, {name: value for name, value in vars(front).items()
                                        if name.endswith("_owned_responses")})

    async def test_default_admission_keeps_adjacent_owner_families_on_ruby(self):
        cases = (
            (self.prepare_projects_xml_owner()[1], b"/projects.xml"),
            (self.prepare_enumeration_xml_owners()[1],
             b"/enumerations/document_categories.xml"),
            (self.prepare_project_owner()[3], b"/projects/1.json"),
            (self.prepare_membership_detail_owner()[2], b"/memberships/2.json"),
            (self.prepare_issue_index_owner()[2], b"/issues.json"),
        )
        for fixture, path in cases:
            with self.subTest(path=path):
                front = _PythonFrontController(**fixture._test_init_kwargs)
                self.assertIs(type(front), _PythonFrontController)
                self.assertNotIn("_test_admitted", vars(front))
                self.backend.requests.clear()
                self.backend.scripted_responses = []
                self.backend.response_status = 200
                self.backend.response_headers = [
                    (b"content-type", b"application/json"),
                    (b"etag", b'W/"native"'),
                    (b"cache-control", b"private"),
                ]
                self.backend.response_chunks = [b"native"]
                counters = {name: value for name, value in vars(front).items()
                            if name.endswith("_owned_responses")}
                output = await self.request(
                    front=front, method="GET", path=path, query=b"", chunks=[b""],
                    headers=[(b"host", b"redmine.example.test"),
                             (b"accept-encoding", b"identity")],
                )
                self.assertEqual(200, output[0]["status"])
                self.assertEqual(b"native", output[1]["body"])
                native_headers = dict(output[0]["headers"])
                for name, value in self.backend.response_headers:
                    self.assertEqual(value, native_headers.get(name))
                self.assertEqual(1, len(self.backend.requests))
                self.assertFalse(any(
                    name.startswith(b"x-redmine-python-")
                    for name, _ in self.backend.requests[0]["headers"]
                ))
                self.assertEqual(counters, {name: value for name, value in vars(front).items()
                                            if name.endswith("_owned_responses")})

    def test_default_admission_closes_every_owner_candidate(self):
        source = ast.parse((ROOT / "tools/python_front_controller.py").read_text())
        front = next(node for node in source.body if isinstance(node, ast.ClassDef)
                     and node.name == "PythonFrontController")
        http = next(node for node in front.body if isinstance(node, ast.AsyncFunctionDef)
                    and node.name == "_http")
        gate = next(node for node in ast.walk(http) if isinstance(node, ast.If)
                    and ast.unparse(node.test) == "not self._owner_admitted()")

        def assigned_names(statements):
            return {
                name.id
                for statement in statements
                for node in ast.walk(statement)
                if isinstance(node, (ast.Assign, ast.AnnAssign))
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
                for name in ast.walk(target)
                if isinstance(name, ast.Name)
            }

        candidates = {
            name for name in assigned_names([http])
            if name.endswith("_candidate") and name != "skip_candidate"
        }
        candidates.add("owner_route")
        self.assertEqual(candidates, assigned_names(gate.body))

    def _assert_private_marker_send_site_inventory(self, source_text):
        source = ast.parse(source_text)
        front = next(node for node in source.body if isinstance(node, ast.ClassDef)
                     and node.name == "PythonFrontController")
        dedicated = {
            "_issue_status_xml_reply", "_tracker_xml_reply", "_roles_xml_reply",
            "_queries_xml_reply", "_projects_xml_reply", "_project_detail_xml_reply",
            "_news_detail_xml_reply", "_project_news_index_xml_reply",
            "_news_global_index_xml_reply", "_project_versions_index_xml_reply",
            "_project_files_index_xml_reply", "_project_documents_index_xml_reply",
            "_document_detail_xml_reply", "_version_detail_xml_reply",
            "_issue_relation_detail_xml_reply", "_issue_relations_index_xml_reply",
            "_issue_category_detail_xml_reply",
            "_issue_categories_index_xml_reply", "_wiki_index_xml_reply",
            "_role_detail_xml_reply", "_issue_priorities_xml_reply",
            "_enumeration_xml_reply", "_issue_status_json_reply", "_tracker_json_reply",
            "_issue_priorities_json_reply", "_time_entry_activities_json_reply",
            "_document_categories_json_reply",
        }
        expected_requests = Counter({(name, "headers"): 1 for name in dedicated})
        expected_requests[("_enumeration_xml_reply", "headers")] = 0
        expected_requests[("_enumeration_xml_reply", "request_headers")] = 1
        expected_requests[("_http", "request_headers")] = 4
        expected_requests[("_http", "forwarded")] = 1
        expected_sends = Counter({name: 1 for name in dedicated}) + Counter({"_http": 5})
        actual_requests = Counter()
        sends = Counter()
        for method in front.body:
            if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(method):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                owner = ast.unparse(node.func.value)
                if owner == "httpx" and node.func.attr == "Request":
                    header = [ast.unparse(item.value) for item in node.keywords
                              if item.arg == "headers"]
                    self.assertEqual(1, len(header))
                    actual_requests[(method.name, header[0])] += 1
                if (owner, node.func.attr) == ("client", "send"):
                    sends[method.name] += 1
        self.assertEqual(+expected_requests, actual_requests)
        self.assertEqual(expected_sends, sends)

        imports = []
        request_calls = 0
        send_calls = 0
        websocket_sends = 0
        constructors = Counter()
        client_passes = Counter()
        direct_verbs = {"get", "post", "put", "patch", "delete", "head",
                        "options", "request", "stream"}
        for node in ast.walk(source):
            if isinstance(node, ast.Import):
                imports.extend((alias.name, alias.asname) for alias in node.names
                               if alias.name == "httpx" or alias.name.startswith("httpx."))
            elif isinstance(node, ast.ImportFrom) and node.module and (
                    node.module == "httpx" or node.module.startswith("httpx.")):
                self.fail("HTTPX imports must use only unaliased import httpx")
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                value = node.value
                self.assertFalse(isinstance(value, ast.Name) and value.id == "client",
                                 "HTTPX client alias requires review")
                if isinstance(value, ast.Attribute):
                    self.assertNotIn(ast.unparse(value),
                                     {"httpx.Request", "httpx.AsyncClient",
                                      "httpx.AsyncHTTPTransport"})
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name) and node.func.id == "getattr" and node.args:
                self.assertFalse(isinstance(node.args[0], ast.Name) and
                                 node.args[0].id in {"httpx", "client"},
                                 "dynamic HTTPX access requires review")
            if any(isinstance(arg, ast.Name) and arg.id == "client" for arg in node.args):
                client_passes[ast.unparse(node.func)] += 1
            if any(item.arg == "client" and isinstance(item.value, ast.Name) and
                   item.value.id == "client" for item in node.keywords):
                self.fail("new HTTPX client keyword pass requires review")
            if not isinstance(node.func, ast.Attribute):
                continue
            owner = ast.unparse(node.func.value)
            attribute = node.func.attr
            if owner == "httpx":
                self.assertNotIn(attribute, direct_verbs | {"send", "Client"})
                if attribute == "Request":
                    request_calls += 1
                if attribute in {"AsyncClient", "AsyncHTTPTransport"}:
                    constructors[attribute] += 1
            if (owner, attribute) == ("client", "send"):
                send_calls += 1
            elif (owner, attribute) == ("upstream", "send"):
                websocket_sends += 1
            elif attribute in {"send", "request", "stream"}:
                self.fail("unreviewed HTTP send syntax")
            if owner == "client":
                self.assertNotIn(attribute, direct_verbs)
        self.assertEqual([("httpx", None)], imports)
        self.assertEqual(32, request_calls)
        self.assertEqual(32, send_calls)
        self.assertEqual(2, websocket_sends)
        self.assertEqual(Counter({"AsyncClient": 1, "AsyncHTTPTransport": 1}),
                         constructors)
        self.assertEqual(Counter({"isinstance": 1}) +
                         Counter({"self." + name: 1 for name in dedicated}), client_passes)

    def test_private_marker_send_sites_match_reviewed_inventory(self):
        self._assert_private_marker_send_site_inventory(
            (ROOT / "tools/python_front_controller.py").read_text())

    def test_private_marker_inventory_rejects_new_sender_syntax(self):
        source = (ROOT / "tools/python_front_controller.py").read_text()
        mutations = (
            "\ndef bypass(client):\n    return client.get('http://example.invalid')\n",
            "\ndef bypass(client):\n    return client.send(None)\n",
            "\nfrom httpx import Request\n",
            "\ndef bypass(client):\n    wire = client\n    return wire.get('http://example.invalid')\n",
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation.splitlines()[1]):
                with self.assertRaises(AssertionError):
                    self._assert_private_marker_send_site_inventory(source + mutation)

    @staticmethod
    def issue_status_approval_headers():
        values = [
            "issue-status-json-v1", 7, "login_required=0", "rest_api_enabled=1", 2,
            2, 1, "Resolved", 1, "Done", 1, 2, "New", 0, None,
        ]
        return [
            (ISSUE_STATUS_JSON_PREFLIGHT_HEADER, b"approved"),
            (ISSUE_STATUS_JSON_ANONYMOUS_ID_HEADER, b"7"),
            (ISSUE_STATUS_JSON_COUNT_HEADER, b"2"),
            (ISSUE_STATUS_JSON_DIGEST_HEADER, issue_status_json_digest(values).encode()),
            (b"cache-control", b"private, no-store"),
            (b"content-length", b"0"),
            (b"x-frame-options", b"SAMEORIGIN"),
        ]

    async def test_issue_status_owner_uses_rails_preflight_and_python_body(self):
        database_path, _, token, front = self.prepare_issue_status_owner()
        self.backend.response_status = 204
        self.backend.response_headers = self.issue_status_approval_headers()
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front,
            method="GET",
            path=b"/issue_statuses.json",
            query=b"",
            chunks=[b""],
        )
        expected = issue_status_json(database_path)
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.issue_status_owned_responses)
        self.assertEqual(0, front.issue_status_promotions)
        self.assertEqual(2, len(self.backend.requests))
        for request in self.backend.requests:
            self.assertEqual([(ISSUE_STATUS_JSON_PREFLIGHT_HEADER, token)], [
                (name, value) for name, value in request["headers"]
                if name == ISSUE_STATUS_JSON_PREFLIGHT_HEADER
            ])
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), headers)
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(expected).hexdigest()[:32].encode() + b'"'), headers)
        self.assertIn((b"x-frame-options", b"SAMEORIGIN"), headers)
        self.assertFalse(any(name.startswith(ISSUE_STATUS_JSON_PREFIX) for name, _ in headers))

    async def test_issue_status_owner_preserves_rails_denial_and_plugin_fallback(self):
        _, original_body, _, front = self.prepare_issue_status_owner()
        self.backend.response_status = 401
        self.backend.response_headers = [(b"content-length", b"6")]
        self.backend.response_chunks = [b"denied"]
        output = await self.request(
            front=front, method="GET", path=b"/issue_statuses.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(401, output[0]["status"])
        self.assertEqual(b"denied", b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, len(self.backend.requests))
        self.backend.response_status = 200
        self.backend.response_headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(original_body)).encode()),
        ]
        self.backend.response_chunks = [original_body]
        output = await self.request(
            front=front, method="GET", path=b"/issue_statuses.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.issue_status_owned_responses)

    async def test_issue_status_owner_sqlite_failure_fails_closed(self):
        database_path, original_body, _, front = self.prepare_issue_status_owner()
        database_path.unlink()
        self.backend.scripted_responses = [
            (204, self.issue_status_approval_headers(), [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/issue_statuses.json",
            query=b"", chunks=[b""],
        )
        self.assert_json_fail_closed(output, 1, ISSUE_STATUS_JSON_PREFLIGHT_HEADER)
        self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.issue_status_owned_responses)
        self.assertEqual(0, front.issue_status_promotions)

    async def test_issue_status_owner_rejects_ineligible_request_and_client_marker(self):
        _, original_body, _, front = self.prepare_issue_status_owner()
        for headers, query, chunks in (
            ([(b"host", b"redmine.example.test"), (b"range", b"bytes=0-1")], b"", [b""]),
            ([(b"host", b"redmine.example.test")], b"page=1", [b""]),
            ([(b"host", b"redmine.example.test")], b"", [b"body"]),
        ):
            output = await self.request(
                front=front, method="GET", path=b"/issue_statuses.json",
                query=query, chunks=chunks, headers=headers,
            )
            self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertNotIn(ISSUE_STATUS_JSON_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[-1]["headers"]
            ])
        await self.request(
            front=self.front, method="GET", path=b"/issue_statuses.json",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (ISSUE_STATUS_JSON_PREFLIGHT_HEADER, b"forged")],
        )
        self.assertNotIn(ISSUE_STATUS_JSON_PREFLIGHT_HEADER, [
            name for name, _ in self.backend.requests[-1]["headers"]
        ])

    async def test_issue_status_owner_malformed_approval_fails_closed(self):
        _, original_body, _, front = self.prepare_issue_status_owner()
        for first_headers in (
            [(ISSUE_STATUS_JSON_PREFLIGHT_HEADER, b"invalid")],
            self.issue_status_approval_headers() +
            [(ISSUE_STATUS_JSON_PREFLIGHT_HEADER, b"approved")],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [
                (204, first_headers, [b""]),
                (200, [(b"content-type", b"application/json")], [original_body]),
            ]
            output = await self.request(
                front=front, method="GET", path=b"/issue_statuses.json",
                query=b"", chunks=[b""],
            )
            self.assert_json_fail_closed(output, 1, ISSUE_STATUS_JSON_PREFLIGHT_HEADER)
            self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.issue_status_owned_responses)

    async def test_issue_status_rejects_mixed_reference_approval_on_either_leg(self):
        _, _, _, front = self.prepare_issue_status_owner()
        valid = self.issue_status_approval_headers()
        mixed = valid + [(TRACKER_JSON_PREFLIGHT_HEADER, b"approved")]
        for leg in (1, 2):
            with self.subTest(leg=leg):
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    *([(204, valid, [b""])] if leg == 2 else []),
                    (204, mixed, [b""]),
                    (200, [], [b"unexpected replay"]),
                ]
                output = await self.request(
                    front=front, method="GET", path=b"/issue_statuses.json",
                    query=b"", chunks=[b""],
                )
                self.assert_json_fail_closed(output, leg, ISSUE_STATUS_JSON_PREFLIGHT_HEADER)
                self.assertEqual(1, len(self.backend.scripted_responses))
                self.assertEqual(0, front.issue_status_owned_responses)

    async def test_issue_status_owner_stripped_approval_fails_closed(self):
        _, original_body, _, front = self.prepare_issue_status_owner()
        native_headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(original_body)).encode()),
            (b"cache-control", b"private, no-store"),
            (b"x-frame-options", b"SAMEORIGIN"),
        ]
        for position in ("first", "second"):
            with self.subTest(position=position):
                self.backend.requests.clear()
                responses = []
                if position == "second":
                    responses.append((204, self.issue_status_approval_headers(), [b""]))
                responses.extend((
                    (204, [(b"cache-control", b"private, no-store")], [b""]),
                    (200, native_headers, [original_body]),
                ))
                expected_requests = 1 if position == "first" else 2
                self.backend.scripted_responses = responses
                output = await self.request(
                    front=front, method="GET", path=b"/issue_statuses.json",
                    query=b"", chunks=[b""],
                )
                self.assert_json_fail_closed(
                    output, expected_requests, ISSUE_STATUS_JSON_PREFLIGHT_HEADER
                )
                self.assertEqual(1, len(self.backend.scripted_responses))
                self.assertEqual(0, front.issue_status_owned_responses)

    async def test_issue_status_owner_malformed_markerless_204_fails_closed(self):
        _, original_body, _, front = self.prepare_issue_status_owner()
        native_headers = [(b"content-type", b"application/json")]
        for position in ("first", "second"):
            with self.subTest(position=position):
                requests = []
                responses = []
                if position == "second":
                    responses.append(httpx.Response(
                        204, headers=self.issue_status_approval_headers(),
                        stream=httpx.ByteStream(b""),
                    ))
                responses.extend((
                    httpx.Response(
                        204,
                        headers=[(b"content-type", b"text/plain"),
                                 (b"content-length", b"7")],
                        stream=httpx.ByteStream(b"garbage"),
                    ),
                    httpx.Response(
                        200, headers=native_headers,
                        stream=httpx.ByteStream(original_body),
                    ),
                ))

                def reply(request):
                    requests.append(request)
                    return responses.pop(0)

                async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
                    with self.assertRaises(ProxyUpstreamError):
                        await front._issue_status_json_reply(
                            client, httpx.URL("http://redmine.example.test/issue_statuses.json"),
                            [(b"host", b"redmine.example.test")],
                            asyncio.get_running_loop().time() + 5,
                        )
                self.assertEqual(1, len(responses))
                self.assertEqual(1 if position == "first" else 2, len(requests))
                self.assertTrue(all(
                    ISSUE_STATUS_JSON_PREFLIGHT_HEADER in {
                        name for name, _ in request.headers.raw
                    }
                    for request in requests
                ))
                self.assertEqual(0, front.issue_status_owned_responses)

    async def test_issue_status_owner_rejects_changed_second_approval(self):
        _, original_body, _, front = self.prepare_issue_status_owner()
        second = [
            (name, b"0" * 64 if name == ISSUE_STATUS_JSON_DIGEST_HEADER else value)
            for name, value in self.issue_status_approval_headers()
        ]
        self.backend.scripted_responses = [
            (204, self.issue_status_approval_headers(), [b""]),
            (204, second, [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/issue_statuses.json",
            query=b"", chunks=[b""],
        )
        self.assert_json_fail_closed(output, 2, ISSUE_STATUS_JSON_PREFLIGHT_HEADER)
        self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.issue_status_owned_responses)
        self.assertEqual(0, front.issue_status_promotions)

    async def test_issue_status_owner_fallback_never_repromotes_shadow(self):
        _, original_body, _, front = self.prepare_issue_status_owner()
        self.assertNotIn(b"/issue_statuses.json", front._owned_json_routes)
        self.backend.response_status = 200
        self.backend.response_headers = [(b"content-type", b"application/json")]
        self.backend.response_chunks = [original_body]
        with patch(
            "python_front_controller.issue_status_json_with_oracle",
            wraps=issue_status_json_with_oracle,
        ) as reader:
            for extra in (
                [(b"x-redmine-api-key", b"synthetic-key")],
                [(b"cookie", b"session=synthetic")],
                [],
            ):
                with self.subTest(extra=extra):
                    output = await self.request(
                        front=front, method="GET", path=b"/issue_statuses.json",
                        query=b"", chunks=[b""],
                        headers=[(b"host", b"redmine.example.test"), *extra],
                    )
                    self.assertEqual(original_body, b"".join(
                        item.get("body", b"") for item in output[1:]
                    ))
            reader.assert_not_called()
        self.assertEqual(0, front.issue_status_promotions)
        self.assertEqual(0, front.issue_status_owned_responses)

    def test_issue_status_owner_rejects_incomplete_configuration(self):
        token = b"synthetic-test-token-with-no-production-use"
        for database_path, candidate_token in ((None, token), (Path("/tmp/statuses"), b"short")):
            with self.assertRaisesRegex(ValueError, "owner configuration"):
                PythonFrontController(
                    puma_socket=self.socket_path,
                    public_host="redmine.example.test",
                    issue_status_database=database_path,
                    issue_status_owner_mode=True,
                    issue_status_owner_token=candidate_token,
                )
        with self.assertRaisesRegex(ValueError, "owner database"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                issue_status_database=Path(self.directory.name) / "missing.sqlite3",
                issue_status_owner_mode=True,
                issue_status_owner_token=token,
            )

    def test_issue_status_independent_serializer_bounds_empty_and_large_data(self):
        database_path, _, _, _ = self.prepare_issue_status_owner()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("DELETE FROM issue_statuses")
        self.assertEqual(b'{"issue_statuses":[]}', issue_status_json(database_path))
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "INSERT INTO issue_statuses VALUES (1, ?, 0, NULL, 1)",
                ("x" * (64 * 1024 + 2),),
            )
        with self.assertRaisesRegex(ValueError, "unsupported"):
            issue_status_json(database_path)

    def prepare_trackers_route(self):
        database_path = Path(self.directory.name) / "trackers.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("CREATE TABLE issue_statuses (id INTEGER PRIMARY KEY, name TEXT)")
            database.execute("INSERT INTO issue_statuses VALUES (1, 'New')")
            database.execute(
                "CREATE TABLE trackers (id INTEGER PRIMARY KEY, name TEXT, "
                "description TEXT, fields_bits INTEGER, default_status_id INTEGER, "
                "position INTEGER)"
            )
            database.execute("INSERT INTO trackers VALUES (2, 'Bug', 'Test', 0, 1, 1)")
        payload = {
            "trackers": [
                {
                    "id": 2,
                    "name": "Bug",
                    "default_status": {"id": 1, "name": "New"},
                    "description": "Test",
                    "enabled_standard_fields": list(CORE_FIELDS),
                    "plugin_field": "kept",
                }
            ]
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.backend.response_status = 200
        self.backend.response_headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"etag", b'"rails-trackers"'),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [body[:20], body[20:]]
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            trackers_database=database_path,
        )
        return database_path, body, front

    async def test_trackers_candidate_runs_after_rails_and_preserves_headers(self):
        database_path, body, front = self.prepare_trackers_route()
        with patch(
            "python_front_controller.trackers_json_with_oracle",
            wraps=trackers_json_with_oracle,
        ) as reader:
            output = await self.request(
                front=front, method="GET", path=b"/trackers.json", query=b"", chunks=[b""]
            )
        reader.assert_called_once_with(database_path, body)
        self.assertEqual(1, front.trackers_promotions)
        self.assertEqual(200, output[0]["status"])
        for header in self.backend.response_headers:
            self.assertIn(header, output[0]["headers"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))

    async def test_trackers_candidate_falls_back_on_changed_data_or_bytes(self):
        database_path, body, front = self.prepare_trackers_route()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE trackers SET name = 'Changed' WHERE id = 2")
        output = await self.request(
            front=front, method="GET", path=b"/trackers.json", query=b"", chunks=[b""]
        )
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.trackers_promotions)

        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE trackers SET name = 'Bug' WHERE id = 2")
        pretty = json.dumps(json.loads(body), indent=2).encode()
        self.backend.response_chunks = [pretty]
        self.backend.response_headers[1] = (b"content-length", str(len(pretty)).encode())
        output = await self.request(
            front=front, method="GET", path=b"/trackers.json", query=b"", chunks=[b""]
        )
        self.assertEqual(pretty, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.trackers_promotions)

    async def test_trackers_candidate_skips_denied_and_ineligible_requests(self):
        _, body, front = self.prepare_trackers_route()
        with patch(
            "python_front_controller.trackers_json_with_oracle",
            wraps=trackers_json_with_oracle,
        ) as reader:
            for method, path, query, chunks in (
                ("GET", b"/trackers.json", b"key=invalid", [b""]),
                ("GET", b"/trackers.json/", b"", [b""]),
                ("GET", b"/trackers.xml", b"", [b""]),
                ("POST", b"/trackers.json", b"", [b""]),
                ("GET", b"/trackers.json", b"", [b"body"]),
            ):
                with self.subTest(method=method, path=path, query=query):
                    output = await self.request(
                        front=front, method=method, path=path, query=query, chunks=chunks
                    )
                    self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
            self.backend.response_status = 401
            output = await self.request(
                front=front, method="GET", path=b"/trackers.json", query=b"", chunks=[b""]
            )
            self.assertEqual(401, output[0]["status"])
            self.backend.response_status = 200
            self.backend.response_headers.append((b"content-encoding", b"gzip"))
            output = await self.request(
                front=front, method="GET", path=b"/trackers.json", query=b"", chunks=[b""]
            )
            self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        reader.assert_not_called()
        self.assertEqual(0, front.trackers_promotions)

    def prepare_trackers_owner(self):
        database_path, original_body, _ = self.prepare_trackers_route()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT)")
            database.execute("INSERT INTO settings VALUES (1, 'login_required', '0')")
            database.execute("INSERT INTO settings VALUES (2, 'rest_api_enabled', '1')")
            database.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT)"
            )
            database.execute("INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous')")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-trackers-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            trackers_database=database_path,
            trackers_owner_mode=True,
            trackers_owner_token=token,
        )
        return database_path, original_body, token, front

    @staticmethod
    def tracker_json_approval_headers():
        values = [
            "tracker-json-v1", 7, "login_required=0", "rest_api_enabled=1", 1,
            2, 1, "Bug", "Test", 0, 1, 1, "New",
            len(CORE_FIELDS), *CORE_FIELDS,
        ]
        return [
            (TRACKER_JSON_PREFLIGHT_HEADER, b"approved"),
            (TRACKER_JSON_ANONYMOUS_ID_HEADER, b"7"),
            (TRACKER_JSON_COUNT_HEADER, b"1"),
            (TRACKER_JSON_DIGEST_HEADER, tracker_json_digest(values).encode()),
            (b"cache-control", b"private, no-store"),
            (b"content-length", b"0"),
            (b"x-frame-options", b"SAMEORIGIN"),
        ]

    @staticmethod
    def tracker_json_request_headers(extra=()):
        return [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity"), *extra]

    async def test_trackers_owner_uses_two_approvals_and_native_headers(self):
        database_path, _, token, front = self.prepare_trackers_owner()
        self.backend.response_status = 204
        self.backend.response_headers = self.tracker_json_approval_headers()
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/trackers.json", query=b"", chunks=[b""],
            headers=self.tracker_json_request_headers(),
        )
        expected = tracker_approved_json(
            database_path, expected_anonymous_id=7, expected_count=1,
            expected_digest=self.tracker_json_approval_headers()[3][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        for request in self.backend.requests:
            self.assertEqual([(TRACKER_JSON_PREFLIGHT_HEADER, token)], [
                (name, value) for name, value in request["headers"]
                if name == TRACKER_JSON_PREFLIGHT_HEADER
            ])
        self.assertEqual(1, front.trackers_owned_responses)
        self.assertEqual(0, front.trackers_promotions)
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), headers)
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(expected).hexdigest()[:32].encode() + b'"'), headers)
        self.assertIn((b"x-frame-options", b"SAMEORIGIN"), headers)
        self.assertFalse(any(name.startswith(TRACKER_JSON_PREFIX) for name, _ in headers))

    async def test_trackers_owner_denial_and_plugin_fallback_do_not_promote(self):
        _, original_body, _, front = self.prepare_trackers_owner()
        self.assertNotIn(b"/trackers.json", front._owned_json_routes)
        self.backend.response_status = 200
        self.backend.response_headers = [(b"content-type", b"application/json")]
        self.backend.response_chunks = [original_body]
        with patch("python_front_controller.trackers_json_with_oracle", wraps=trackers_json_with_oracle) as reader:
            for extra in (
                [], [(b"x-redmine-api-key", b"synthetic-key")],
                [(b"cookie", b"session=synthetic")],
                [(b"x-redmine-nometa", b"1")],
            ):
                output = await self.request(
                    front=front, method="GET", path=b"/trackers.json",
                    query=b"", chunks=[b""],
                    headers=self.tracker_json_request_headers(extra),
                )
                self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
            reader.assert_not_called()
        self.assertEqual(0, front.trackers_promotions)
        self.assertEqual(0, front.trackers_owned_responses)

    async def test_trackers_owner_database_or_approval_failure_fails_closed(self):
        database_path, original_body, _, front = self.prepare_trackers_owner()
        for failure in ("database", "malformed"):
            self.backend.requests.clear()
            if failure == "database":
                database_path.unlink()
            first = self.tracker_json_approval_headers()
            if failure == "malformed":
                first += [(TRACKER_JSON_COUNT_HEADER, b"1")]
            self.backend.scripted_responses = [
                (204, first, [b""]),
                (200, [(b"content-type", b"application/json")], [original_body]),
            ]
            output = await self.request(
                front=front, method="GET", path=b"/trackers.json", query=b"", chunks=[b""],
                headers=self.tracker_json_request_headers(),
            )
            self.assert_json_fail_closed(output, 1, TRACKER_JSON_PREFLIGHT_HEADER)
            self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.trackers_owned_responses)

    async def test_trackers_owner_rejects_changed_second_approval(self):
        _, original_body, _, front = self.prepare_trackers_owner()
        second = [
            (name, b"0" * 64 if name == TRACKER_JSON_DIGEST_HEADER else value)
            for name, value in self.tracker_json_approval_headers()
        ]
        self.backend.scripted_responses = [
            (204, self.tracker_json_approval_headers(), [b""]),
            (204, second, [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/trackers.json", query=b"", chunks=[b""],
            headers=self.tracker_json_request_headers(),
        )
        self.assert_json_fail_closed(output, 2, TRACKER_JSON_PREFLIGHT_HEADER)
        self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.trackers_owned_responses)
        self.assertEqual(0, front.trackers_promotions)

    def test_trackers_owner_rejects_malformed_approval_framing(self):
        _, _, _, front = self.prepare_trackers_owner()
        approval = self.tracker_json_approval_headers()
        for altered, body in (
            (approval + [(TRACKER_JSON_COUNT_HEADER, b"1")], b""),
            (approval + [(TRACKER_JSON_PREFIX + b"extra", b"x")], b""),
            (approval + [(b"content-encoding", b"gzip")], b""),
            (approval + [(b"transfer-encoding", b"chunked")], b""),
            (approval + [(b"etag", b'"forged"')], b""),
            (approval + [(b"set-cookie", b"session=x")], b""),
            (approval + [(TRACKERS_PREFLIGHT_HEADER, b"approved")], b""),
            (approval + [(TRACKER_XML_DIGEST_HEADER, b"0" * 64)], b""),
            (approval + [(ISSUE_STATUS_JSON_PREFLIGHT_HEADER, b"approved")], b""),
            (approval + [(b"x-redmine-python-future-owner-preflight", b"approved")], b""),
            (approval, b"unexpected"),
        ):
            with self.subTest(altered=altered, body=body):
                self.assertIsNone(front._tracker_json_approval(204, altered, body))

    async def test_trackers_owner_mixed_private_approval_fails_closed(self):
        _, original_body, _, front = self.prepare_trackers_owner()
        for extra in (
            (TRACKERS_PREFLIGHT_HEADER, b"approved"),
            (TRACKER_XML_DIGEST_HEADER, b"0" * 64),
            (ISSUE_STATUS_JSON_PREFLIGHT_HEADER, b"approved"),
            (b"x-redmine-python-future-owner-preflight", b"approved"),
        ):
            with self.subTest(extra=extra):
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    (204, self.tracker_json_approval_headers() + [extra], [b""]),
                    (200, [(b"content-type", b"application/json"), extra], [original_body]),
                ]
                with patch(
                    "python_front_controller.trackers_json_with_oracle",
                    wraps=trackers_json_with_oracle,
                ) as reader:
                    output = await self.request(
                        front=front, method="GET", path=b"/trackers.json",
                        query=b"", chunks=[b""],
                        headers=self.tracker_json_request_headers(),
                    )
                    reader.assert_not_called()
                self.assert_json_fail_closed(output, 1, TRACKER_JSON_PREFLIGHT_HEADER)
                self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.trackers_owned_responses)
        self.assertEqual(0, front.trackers_promotions)

    async def test_trackers_owner_eligibility_and_marker_stripping(self):
        _, original_body, _, front = self.prepare_trackers_owner()
        for extra, query, chunks in (
            ([(b"range", b"bytes=0-1")], b"", [b""]),
            ([(b"if-none-match", b'"test"')], b"", [b""]),
            ([(b"accept-encoding", b"gzip")], b"", [b""]),
            ([(b"accept-encoding", b"identity")], b"", [b""]),
            ([(b"x-forwarded-for", b"192.0.2.1")], b"", [b""]),
            ([(TRACKER_JSON_PREFLIGHT_HEADER, b"forged")], b"", [b""]),
            ([(TRACKERS_PREFLIGHT_HEADER, b"forged")], b"", [b""]),
            ([(TRACKER_XML_DIGEST_HEADER, b"0" * 64)], b"", [b""]),
            ([(b"x-redmine-python-future-owner-preflight", b"forged")], b"", [b""]),
            ([], b"page=1", [b""]),
            ([], b"", [b"body"]),
        ):
            headers = self.tracker_json_request_headers(extra)
            output = await self.request(
                front=front, method="GET", path=b"/trackers.json",
                query=query, chunks=chunks, headers=headers,
            )
            self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertNotIn(TRACKER_JSON_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[-1]["headers"]
            ])
        self.assertEqual(0, front.trackers_owned_responses)

        output = await self.request(
            front=front, method="GET", path=b"/trackers.json", query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test")],
        )
        self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertNotIn(TRACKER_JSON_PREFLIGHT_HEADER, [
            name for name, _ in self.backend.requests[-1]["headers"]
        ])

    def test_trackers_owner_rejects_invalid_configuration(self):
        token = b"synthetic-trackers-token-with-no-production-use"
        for database_path, candidate_token in ((None, token), (Path("/tmp/trackers"), b"short")):
            with self.assertRaisesRegex(ValueError, "owner configuration"):
                PythonFrontController(
                    puma_socket=self.socket_path, public_host="redmine.example.test",
                    trackers_database=database_path, trackers_owner_mode=True,
                    trackers_owner_token=candidate_token,
                )
        with self.assertRaisesRegex(ValueError, "owner database"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                trackers_database=Path(self.directory.name) / "missing.sqlite3",
                trackers_owner_mode=True, trackers_owner_token=token,
            )

    def test_trackers_independent_serializer_order_escaping_and_bounds(self):
        database_path, _, _, _ = self.prepare_trackers_owner()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "UPDATE trackers SET name = ?, description = ? WHERE id = 2",
                ('日本語 "Ready"', "A & <B> \u2028 \u2029"),
            )
        body = trackers_json(database_path)
        self.assertIn(b'"id":2,"name":', body)
        self.assertIn(b'"default_status":{"id":1,"name":"New"},"description":', body)
        self.assertIn(b"\\u0026 \\u003cB\\u003e \\u2028 \\u2029", body)
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE trackers SET default_status_id = NULL WHERE id = 2")
        self.assertNotIn(b'"default_status"', trackers_json(database_path))
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("DELETE FROM trackers")
        self.assertEqual(b'{"trackers":[]}', trackers_json(database_path))
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("INSERT INTO trackers VALUES (2, ?, NULL, 0, NULL, 1)", ("x" * 4097,))
        with self.assertRaisesRegex(ValueError, "unsupported"):
            trackers_json(database_path)

    def prepare_issue_priorities_route(self):
        database_path = Path(self.directory.name) / "priorities.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "CREATE TABLE enumerations (id INTEGER PRIMARY KEY, name TEXT, "
                "type TEXT, project_id INTEGER, position INTEGER, "
                "is_default INTEGER, active INTEGER)"
            )
            database.execute("CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT)")
            database.execute(
                "INSERT INTO enumerations VALUES (2, 'Inactive', 'IssuePriority', NULL, 1, 0, 0)"
            )
            database.execute(
                "INSERT INTO enumerations VALUES (3, 'Project', 'IssuePriority', 7, 0, 0, 1)"
            )
        payload = {
            "issue_priorities": [
                {
                    "id": 2,
                    "name": "Inactive",
                    "is_default": False,
                    "active": False,
                    "custom_fields": [{"id": 12, "value": "Kept"}],
                }
            ]
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.backend.response_status = 200
        self.backend.response_headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"etag", b'"rails-priorities"'),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [body[:20], body[20:]]
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            issue_priorities_database=database_path,
        )
        return database_path, body, front

    async def test_issue_priorities_candidate_keeps_rails_custom_fields_and_headers(self):
        database_path, body, front = self.prepare_issue_priorities_route()
        with patch(
            "python_front_controller.issue_priorities_json_with_oracle",
            wraps=issue_priorities_json_with_oracle,
        ) as reader:
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/issue_priorities.json",
                query=b"", chunks=[b""],
            )
        reader.assert_called_once_with(database_path, body)
        self.assertEqual(1, front.issue_priorities_promotions)
        self.assertEqual(200, output[0]["status"])
        for header in self.backend.response_headers:
            self.assertIn(header, output[0]["headers"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))

    async def test_issue_priorities_candidate_falls_back_on_changed_data_or_bytes(self):
        database_path, body, front = self.prepare_issue_priorities_route()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE enumerations SET name = 'Changed' WHERE id = 2")
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/issue_priorities.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.issue_priorities_promotions)

        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE enumerations SET name = 'Inactive' WHERE id = 2")
        pretty = json.dumps(json.loads(body), indent=2).encode()
        self.backend.response_chunks = [pretty]
        self.backend.response_headers[1] = (b"content-length", str(len(pretty)).encode())
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/issue_priorities.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(pretty, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.issue_priorities_promotions)

    async def test_issue_priorities_candidate_skips_denied_and_ineligible_requests(self):
        _, body, front = self.prepare_issue_priorities_route()
        with patch(
            "python_front_controller.issue_priorities_json_with_oracle",
            wraps=issue_priorities_json_with_oracle,
        ) as reader:
            for method, path, query, chunks in (
                ("GET", b"/enumerations/issue_priorities.json", b"key=invalid", [b""]),
                ("GET", b"/enumerations/issue_priorities.json/", b"", [b""]),
                ("GET", b"/enumerations/issue_priorities.xml", b"", [b""]),
                ("POST", b"/enumerations/issue_priorities.json", b"", [b""]),
                ("GET", b"/enumerations/issue_priorities.json", b"", [b"body"]),
            ):
                with self.subTest(method=method, path=path, query=query):
                    output = await self.request(
                        front=front, method=method, path=path, query=query, chunks=chunks,
                    )
                    self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
            self.backend.response_status = 401
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/issue_priorities.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(401, output[0]["status"])
            self.backend.response_status = 200
            self.backend.response_headers.append((b"content-encoding", b"gzip"))
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/issue_priorities.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        reader.assert_not_called()
        self.assertEqual(0, front.issue_priorities_promotions)

    def prepare_issue_priorities_owner(self):
        database_path, original_body, _ = self.prepare_issue_priorities_route()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT)")
            database.execute("INSERT INTO settings VALUES (1, 'login_required', '0')")
            database.execute("INSERT INTO settings VALUES (2, 'rest_api_enabled', '1')")
            database.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT)"
            )
            database.execute("INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous')")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-priorities-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            issue_priorities_database=database_path,
            issue_priorities_owner_mode=True,
            issue_priorities_owner_token=token,
        )
        return database_path, original_body, token, front

    def prepare_issue_priorities_xml_owner(self):
        database_path, _, _, _ = self.prepare_issue_priorities_owner()
        token = b"synthetic-priorities-xml-token-only"
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            issue_priorities_xml_database=database_path,
            issue_priorities_xml_owner_mode=True,
            issue_priorities_xml_owner_token=token,
        )
        return database_path, token, front

    @staticmethod
    def issue_priorities_xml_approval_headers():
        values = [
            "issue-priority-xml-v1", 7, "login_required=0", "rest_api_enabled=1",
            "issue_priorities", "issue_priority", 1, 0,
            2, 1, "IssuePriority", None, "Inactive", 0, 0, 0,
        ]
        return [
            (ISSUE_PRIORITIES_XML_PREFLIGHT_HEADER, b"approved"),
            (ISSUE_PRIORITIES_XML_ANONYMOUS_ID_HEADER, b"7"),
            (ISSUE_PRIORITIES_XML_COUNT_HEADER, b"1"),
            (ISSUE_PRIORITIES_XML_DIGEST_HEADER, issue_priority_xml_digest(values).encode()),
            (b"cache-control", b"private, no-store"),
            (b"content-length", b"0"),
            (b"date", b"Mon, 01 Jan 2024 00:00:00 GMT"),
            (b"x-frame-options", b"SAMEORIGIN"),
            (b"x-xss-protection", b"1; mode=block"),
            (b"x-content-type-options", b"nosniff"),
            (b"x-download-options", b"noopen"),
            (b"x-permitted-cross-domain-policies", b"none"),
            (b"referrer-policy", b"strict-origin-when-cross-origin"),
        ]

    async def test_issue_priorities_xml_owner_uses_two_strict_approvals(self):
        database, token, front = self.prepare_issue_priorities_xml_owner()
        approval = self.issue_priorities_xml_approval_headers()
        self.backend.response_status = 204
        self.backend.response_headers = approval
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/issue_priorities.xml",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")],
        )
        body = issue_priorities_xml(
            database, expected_anonymous_id=7, expected_count=1,
            expected_digest=approval[3][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.issue_priorities_xml_owned_responses)
        for request in self.backend.requests:
            self.assertIn((ISSUE_PRIORITIES_XML_PREFLIGHT_HEADER, token), request["headers"])
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/xml; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(body)).encode()), headers)
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(body).hexdigest()[:32].encode() + b'"'), headers)
        self.assertFalse(any(name.startswith(b"x-redmine-python-") for name, _ in headers))

    def test_issue_priorities_xml_approval_rejects_all_header_side_effects(self):
        _, _, front = self.prepare_issue_priorities_xml_owner()
        approval = self.issue_priorities_xml_approval_headers()
        self.assertIsNotNone(front._issue_priorities_xml_approval(204, approval, b""))
        for name in (b"date", b"x-frame-options", b"x-xss-protection",
                     b"x-content-type-options", b"x-download-options",
                     b"x-permitted-cross-domain-policies", b"referrer-policy"):
            with self.subTest(name=name):
                removed = [(key, value) for key, value in approval if key != name]
                self.assertIsNone(front._issue_priorities_xml_approval(204, removed, b""))
        for extra in ((b"set-cookie", b"session=x"), (b"location", b"/other"),
                      (b"content-encoding", b"gzip"), (b"unknown", b"value"),
                      (ISSUE_PRIORITIES_XML_PREFIX + b"unexpected", b"value"),
                      (b"date", b"Mon, 01 Jan 2024 00:00:00 GMT")):
            with self.subTest(extra=extra):
                self.assertIsNone(front._issue_priorities_xml_approval(204, approval + [extra], b""))
        self.assertIsNone(front._issue_priorities_xml_approval(204, approval, b"effect"))

    async def test_issue_priorities_xml_bad_second_approval_fails_closed(self):
        _, _, front = self.prepare_issue_priorities_xml_owner()
        approval = self.issue_priorities_xml_approval_headers()
        ordinary = b"rails-fallback"
        self.backend.scripted_responses = [
            (204, approval, [b""]),
            (204, approval + [(b"set-cookie", b"bad=1")], [b""]),
            (200, [(b"content-type", b"application/xml"),
                   (b"content-length", str(len(ordinary)).encode())], [ordinary]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/issue_priorities.xml",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")],
        )
        self.assert_xml_fail_closed(output, 2)
        self.assertEqual(0, front.issue_priorities_xml_owned_responses)

    async def test_issue_priorities_xml_snapshot_unavailable_fails_closed(self):
        database, _, front = self.prepare_issue_priorities_xml_owner()
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE settings SET value = '0' WHERE name = 'rest_api_enabled'")
        ordinary = b"rails-snapshot-fallback"
        self.backend.scripted_responses = [
            (204, self.issue_priorities_xml_approval_headers(), [b""]),
            (200, [(b"content-type", b"application/xml"),
                   (b"content-length", str(len(ordinary)).encode())], [ordinary]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/issue_priorities.xml",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")],
        )
        self.assert_xml_fail_closed(output, 1)
        self.assertEqual(0, front.issue_priorities_xml_owned_responses)

    def prepare_enumeration_xml_owners(self):
        database, _, _, _ = self.prepare_issue_priorities_owner()
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("ALTER TABLE enumerations ADD COLUMN parent_id INTEGER")
            db.execute("UPDATE enumerations SET type = 'DocumentCategory', name = 'Category' WHERE id = 2")
            db.execute("INSERT INTO enumerations VALUES (4, 'Activity', 'TimeEntryActivity', NULL, 2, 1, 1, NULL)")
        category_token = b"synthetic-category-xml-owner-token"
        activity_token = b"synthetic-activity-xml-owner-token"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            document_categories_xml_database=database,
            document_categories_xml_owner_mode=True,
            document_categories_xml_owner_token=category_token,
            time_entry_activities_xml_database=database,
            time_entry_activities_xml_owner_mode=True,
            time_entry_activities_xml_owner_token=activity_token,
        )
        return database, front, category_token, activity_token

    @staticmethod
    def enumeration_xml_approval(prefix, domain, model, root, child, row):
        identifier, position, name, default, active = row
        values = [domain, 7, "login_required=0", "rest_api_enabled=1",
                  root, child, 1, 0, identifier, position, model, None, None,
                  name, default, active, 0]
        return [
            (prefix + b"preflight", b"approved"),
            (prefix + b"anonymous-id", b"7"),
            (prefix + b"count", b"1"),
            (prefix + b"digest", enumeration_xml_digest(values).encode()),
            (b"cache-control", b"private, no-store"),
            (b"content-length", b"0"),
            (b"date", b"Mon, 01 Jan 2024 00:00:00 GMT"),
            (b"x-frame-options", b"SAMEORIGIN"),
            (b"x-xss-protection", b"1; mode=block"),
            (b"x-content-type-options", b"nosniff"),
            (b"x-download-options", b"noopen"),
            (b"x-permitted-cross-domain-policies", b"none"),
            (b"referrer-policy", b"strict-origin-when-cross-origin"),
        ]

    async def test_enumeration_xml_owners_use_two_approvals_and_strip_markers(self):
        database, front, category_token, activity_token = self.prepare_enumeration_xml_owners()
        cases = (
            (DOCUMENT_CATEGORIES_XML_PATH, DOCUMENT_CATEGORIES_XML_PREFIX,
             "document-category-xml-v1", "DocumentCategory", "document_categories",
             "document_category", (2, 1, "Category", False, False),
             document_categories_xml, category_token),
            (TIME_ENTRY_ACTIVITIES_XML_PATH, TIME_ENTRY_ACTIVITIES_XML_PREFIX,
             "time-entry-activity-xml-v1", "TimeEntryActivity", "time_entry_activities",
             "time_entry_activity", (4, 2, "Activity", True, True),
             time_entry_activities_xml, activity_token),
        )
        for path, prefix, domain, model, root, child, row, renderer, token in cases:
            with self.subTest(path=path):
                self.backend.requests.clear()
                approval = self.enumeration_xml_approval(prefix, domain, model, root, child, row)
                self.backend.response_status = 204
                self.backend.response_headers = approval
                self.backend.response_chunks = [b""]
                output = await self.request(
                    front=front, method="GET", path=path, query=b"", chunks=[b""],
                    headers=[(b"host", b"redmine.example.test"),
                             (b"accept-encoding", b"identity")],
                )
                body = renderer(database, expected_anonymous_id=7,
                                expected_count=1, expected_digest=approval[3][1].decode())
                self.assertEqual(200, output[0]["status"])
                self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
                self.assertEqual(2, len(self.backend.requests))
                self.assertTrue(all((prefix + b"preflight", token) in request["headers"]
                                    for request in self.backend.requests))
                headers = output[0]["headers"]
                self.assertIn((b"content-type", b"application/xml; charset=utf-8"), headers)
                self.assertFalse(any(name.startswith(b"x-redmine-python-") for name, _ in headers))
        self.assertEqual(1, front.document_categories_xml_owned_responses)
        self.assertEqual(1, front.time_entry_activities_xml_owned_responses)

    async def test_enumeration_xml_malformed_second_approval_fails_closed(self):
        _, front, _, _ = self.prepare_enumeration_xml_owners()
        approval = self.enumeration_xml_approval(
            DOCUMENT_CATEGORIES_XML_PREFIX, "document-category-xml-v1",
            "DocumentCategory", "document_categories", "document_category",
            (2, 1, "Category", False, False),
        )
        ordinary = b"native-rails-category"
        self.backend.scripted_responses = [
            (204, approval, [b""]),
            (204, approval + [(b"set-cookie", b"bad=1")], [b""]),
            (200, [(b"content-type", b"application/xml"),
                   (b"content-length", str(len(ordinary)).encode())], [ordinary]),
        ]
        output = await self.request(
            front=front, method="GET", path=DOCUMENT_CATEGORIES_XML_PATH,
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (b"accept-encoding", b"identity")],
        )
        self.assert_xml_fail_closed(output, 2)
        self.assertEqual(0, front.document_categories_xml_owned_responses)

    async def test_enumeration_xml_changed_digest_fails_closed(self):
        _, front, _, _ = self.prepare_enumeration_xml_owners()
        cases = (
            (DOCUMENT_CATEGORIES_XML_PATH, DOCUMENT_CATEGORIES_XML_PREFIX,
             "document-category-xml-v1", "DocumentCategory", "document_categories",
             "document_category", (2, 1, "Category", False, False)),
            (TIME_ENTRY_ACTIVITIES_XML_PATH, TIME_ENTRY_ACTIVITIES_XML_PREFIX,
             "time-entry-activity-xml-v1", "TimeEntryActivity", "time_entry_activities",
             "time_entry_activity", (4, 2, "Activity", True, True)),
        )
        for path, prefix, domain, model, root, child, row in cases:
            with self.subTest(path=path):
                self.backend.requests.clear()
                approval = self.enumeration_xml_approval(prefix, domain, model, root, child, row)
                changed = [(name, b"a" * 64 if name == prefix + b"digest" else value)
                           for name, value in approval]
                ordinary = b"native-rails-after-change"
                self.backend.scripted_responses = [
                    (204, approval, [b""]),
                    (204, changed, [b""]),
                    (200, [(b"content-type", b"application/xml"),
                           (b"content-length", str(len(ordinary)).encode())], [ordinary]),
                ]
                output = await self.request(
                    front=front, method="GET", path=path, query=b"", chunks=[b""],
                    headers=[(b"host", b"redmine.example.test"),
                             (b"accept-encoding", b"identity")],
                )
                self.assert_xml_fail_closed(output, 2)
        self.assertEqual(0, front.document_categories_xml_owned_responses)
        self.assertEqual(0, front.time_entry_activities_xml_owned_responses)

    def test_enumeration_xml_approval_rejects_public_and_private_header_drift(self):
        _, front, _, _ = self.prepare_enumeration_xml_owners()
        approval = self.enumeration_xml_approval(
            TIME_ENTRY_ACTIVITIES_XML_PREFIX, "time-entry-activity-xml-v1",
            "TimeEntryActivity", "time_entry_activities", "time_entry_activity",
            (4, 2, "Activity", True, True),
        )
        check = lambda headers, body=b"": front._enumeration_xml_approval(
            204, headers, body, TIME_ENTRY_ACTIVITIES_XML_PREFIX,
        )
        self.assertIsNotNone(check(approval))
        for name in (b"date", b"x-frame-options", b"x-xss-protection",
                     b"x-content-type-options", b"x-download-options",
                     b"x-permitted-cross-domain-policies", b"referrer-policy",
                     TIME_ENTRY_ACTIVITIES_XML_PREFIX + b"digest"):
            with self.subTest(missing=name):
                self.assertIsNone(check([(key, value) for key, value in approval if key != name]))
        for extra in ((b"set-cookie", b"session=x"), (b"content-encoding", b"gzip"),
                      (b"etag", b"unexpected"), (b"date", approval[6][1]),
                      (TIME_ENTRY_ACTIVITIES_XML_PREFIX + b"unexpected", b"value")):
            with self.subTest(extra=extra):
                self.assertIsNone(check(approval + [extra]))
        self.assertIsNone(check(approval, b"unexpected"))

    def test_enumeration_xml_approval_full_envelope_matrix(self):
        _, front, _, _ = self.prepare_enumeration_xml_owners()
        cases = (
            (DOCUMENT_CATEGORIES_XML_PREFIX, "document-category-xml-v1",
             "DocumentCategory", "document_categories", "document_category",
             (2, 1, "Category", False, False)),
            (TIME_ENTRY_ACTIVITIES_XML_PREFIX, "time-entry-activity-xml-v1",
             "TimeEntryActivity", "time_entry_activities", "time_entry_activity",
             (4, 2, "Activity", True, True)),
        )
        stable = (b"x-frame-options", b"x-xss-protection", b"x-content-type-options",
                  b"x-download-options", b"x-permitted-cross-domain-policies",
                  b"referrer-policy")
        for prefix, domain, model, root, child, row in cases:
            approval = self.enumeration_xml_approval(prefix, domain, model, root, child, row)
            check = lambda headers, body=b"": front._enumeration_xml_approval(
                204, headers, body, prefix,
            )
            self.assertIsNotNone(check(approval))
            for name in (*stable, b"date", b"cache-control",
                         *(prefix + field for field in (b"preflight", b"anonymous-id",
                                                        b"count", b"digest"))):
                with self.subTest(route=prefix, missing=name):
                    removed = [(key, value) for key, value in approval if key != name]
                    self.assertIsNone(check(removed))
            for name, value in approval:
                if name in stable or name in (b"date", b"cache-control") or name.startswith(prefix):
                    with self.subTest(route=prefix, duplicate=name):
                        self.assertIsNone(check(approval + [(name.upper(), value)]))
            mutations = (
                (b"date", b"Mon, 01 Jan 2024 00:00:00 UTC"),
                (b"date", b"Mon, 1 Jan 2024 00:00:00 GMT"),
                (b"cache-control", b"public"),
                (b"content-length", b"1"),
                (prefix + b"preflight", b"denied"),
                (prefix + b"anonymous-id", b"01"),
                (prefix + b"count", b"257"),
                *( (name, b"changed") for name in stable ),
            )
            for name, value in mutations:
                with self.subTest(route=prefix, changed=name, value=value):
                    changed = [(key, value if key == name else old)
                               for key, old in approval]
                    self.assertIsNone(check(changed))
            for name in (b"set-cookie", b"etag", b"last-modified", b"content-type",
                         b"content-encoding", b"transfer-encoding", b"location",
                         b"unknown-public", prefix + b"unknown",
                         b"x-redmine-python-other-preflight"):
                with self.subTest(route=prefix, extra=name):
                    self.assertIsNone(check(approval + [(name, b"unexpected")]))
            self.assertIsNone(check(approval + [(b"content-length", b"0")]))
            self.assertIsNone(check(approval, b"unexpected"))
            changed_digest = [(name, b"a" * 64 if name == prefix + b"digest" else value)
                              for name, value in approval]
            self.assertNotEqual(check(approval), check(changed_digest))

    @staticmethod
    def issue_priorities_json_approval_headers():
        values = [
            "issue-priority-json-v1", 7, "login_required=0", "rest_api_enabled=1",
            1, 2, 1, "IssuePriority", None, "Inactive", 0, 0,
        ]
        return [
            (ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER, b"approved"),
            (ISSUE_PRIORITIES_JSON_ANONYMOUS_ID_HEADER, b"7"),
            (ISSUE_PRIORITIES_JSON_COUNT_HEADER, b"1"),
            (ISSUE_PRIORITIES_JSON_DIGEST_HEADER, issue_priority_json_digest(values).encode()),
            (b"cache-control", b"private, no-store"),
            (b"content-length", b"0"),
            (b"x-frame-options", b"SAMEORIGIN"),
        ]

    @staticmethod
    def issue_priorities_json_request_headers(extra=()):
        return [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity"), *extra]

    async def test_issue_priorities_owner_uses_two_approvals_and_native_headers(self):
        database_path, _, token, front = self.prepare_issue_priorities_owner()
        self.backend.response_status = 204
        self.backend.response_headers = self.issue_priorities_json_approval_headers()
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/issue_priorities.json",
            query=b"", chunks=[b""],
            headers=self.issue_priorities_json_request_headers(),
        )
        expected = issue_priorities_approved_json(
            database_path, expected_anonymous_id=7, expected_count=1,
            expected_digest=self.issue_priorities_json_approval_headers()[3][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        for request in self.backend.requests:
            self.assertEqual([(ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER, token)], [
                (name, value) for name, value in request["headers"]
                if name == ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER
            ])
        self.assertEqual(1, front.issue_priorities_owned_responses)
        self.assertEqual(0, front.issue_priorities_promotions)
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), headers)
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(expected).hexdigest()[:32].encode() + b'"'), headers)
        self.assertIn((b"x-frame-options", b"SAMEORIGIN"), headers)
        self.assertFalse(any(name.startswith(b"x-redmine-python-") for name, _ in headers))

    async def test_issue_priorities_owner_preserves_denial_and_fails_closed_on_custom_fields(self):
        database_path, original_body, _, front = self.prepare_issue_priorities_owner()
        self.backend.response_status = 401
        self.backend.response_headers = [(b"content-length", b"6")]
        self.backend.response_chunks = [b"denied"]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/issue_priorities.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(401, output[0]["status"])
        self.assertEqual(b"denied", b"".join(item.get("body", b"") for item in output[1:]))

        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "INSERT INTO custom_fields VALUES (1, 'IssuePriorityCustomField')"
            )
        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, self.issue_priorities_json_approval_headers(), [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/issue_priorities.json",
            query=b"", chunks=[b""], headers=self.issue_priorities_json_request_headers(),
        )
        self.assert_json_fail_closed(output, 1, ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER)
        self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.issue_priorities_owned_responses)

    async def test_issue_priorities_owner_rejects_ineligible_request_and_bad_token(self):
        _, original_body, _, front = self.prepare_issue_priorities_owner()
        for extra, query, chunks in (
            ([(b"range", b"bytes=0-1")], b"", [b""]),
            ([(b"x-redmine-api-key", b"synthetic-key")], b"", [b""]),
            ([(b"cookie", b"synthetic=x")], b"", [b""]),
            ([(ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER, b"forged")], b"", [b""]),
            ([(ISSUE_PRIORITIES_PREFLIGHT_HEADER, b"forged")], b"", [b""]),
            ([(b"x-redmine-python-future-owner-preflight", b"forged")], b"", [b""]),
            ([(b"x-forwarded-for", b"192.0.2.1")], b"", [b""]),
            ([(b"accept-encoding", b"gzip")], b"", [b""]),
            ([], b"key=invalid", [b""]),
            ([], b"", [b"body"]),
        ):
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/issue_priorities.json",
                query=query, chunks=chunks,
                headers=self.issue_priorities_json_request_headers(extra),
            )
            self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertNotIn(ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[-1]["headers"]
            ])
        with self.assertRaisesRegex(ValueError, "owner configuration"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                issue_priorities_database=Path(self.directory.name) / "missing.sqlite3",
                issue_priorities_owner_mode=True,
                issue_priorities_owner_token=b"short",
            )

    def test_issue_priorities_owner_rejects_malformed_approval_framing(self):
        _, _, _, front = self.prepare_issue_priorities_owner()
        approval = self.issue_priorities_json_approval_headers()
        for altered, body in (
            (approval + [(ISSUE_PRIORITIES_JSON_COUNT_HEADER, b"1")], b""),
            (approval + [(ISSUE_PRIORITIES_JSON_PREFIX + b"extra", b"x")], b""),
            (approval + [(ISSUE_PRIORITIES_PREFLIGHT_HEADER, b"approved")], b""),
            (approval + [(b"x-redmine-python-future-owner-preflight", b"approved")], b""),
            (approval + [(b"content-encoding", b"gzip")], b""),
            (approval + [(b"transfer-encoding", b"chunked")], b""),
            (approval + [(b"content-range", b"bytes 0-0/1")], b""),
            (approval + [(b"etag", b'"forged"')], b""),
            (approval + [(b"set-cookie", b"session=x")], b""),
            (approval + [(b"last-modified", b"now")], b""),
            (approval + [(b"content-length", b"1")], b""),
            (approval + [(b"cache-control", b"public")], b""),
            (approval, b"unexpected"),
        ):
            with self.subTest(altered=altered, body=body):
                self.assertIsNone(front._issue_priorities_json_approval(204, altered, body))

    async def test_issue_priorities_owner_changed_approval_fails_closed(self):
        _, original_body, _, front = self.prepare_issue_priorities_owner()
        second = [
            (name, b"0" * 64 if name == ISSUE_PRIORITIES_JSON_DIGEST_HEADER else value)
            for name, value in self.issue_priorities_json_approval_headers()
        ]
        self.backend.scripted_responses = [
            (204, self.issue_priorities_json_approval_headers(), [b""]),
            (204, second, [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        with patch(
            "python_front_controller.issue_priorities_json_with_oracle",
            wraps=issue_priorities_json_with_oracle,
        ) as shadow:
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/issue_priorities.json",
                query=b"", chunks=[b""],
                headers=self.issue_priorities_json_request_headers(),
            )
            shadow.assert_not_called()
        self.assert_json_fail_closed(output, 2, ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER)
        self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.issue_priorities_owned_responses)
        self.assertEqual(0, front.issue_priorities_promotions)

    async def test_issue_priorities_owner_malformed_second_approval_fails_closed(self):
        _, original_body, _, front = self.prepare_issue_priorities_owner()
        for second, body in (
            (self.issue_priorities_json_approval_headers() + [
                (ISSUE_PRIORITIES_JSON_DIGEST_HEADER, b"0" * 64),
            ], b""),
            (self.issue_priorities_json_approval_headers() + [
                (b"x-redmine-python-tracker-json-count", b"1"),
            ], b""),
            (self.issue_priorities_json_approval_headers() + [
                (b"content-range", b"bytes 0-0/1"),
            ], b""),
        ):
            with self.subTest(second=second, body=body):
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    (204, self.issue_priorities_json_approval_headers(), [b""]),
                    (204, second, [body]),
                    (200, [(b"content-type", b"application/json")], [original_body]),
                ]
                output = await self.request(
                    front=front, method="GET", path=b"/enumerations/issue_priorities.json",
                    query=b"", chunks=[b""],
                    headers=self.issue_priorities_json_request_headers(),
                )
                self.assert_json_fail_closed(output, 2, ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER)
                self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.issue_priorities_owned_responses)

    async def test_issue_priorities_owner_preserves_unmarked_second_rails_response(self):
        _, original_body, _, front = self.prepare_issue_priorities_owner()
        self.backend.scripted_responses = [
            (204, self.issue_priorities_json_approval_headers(), [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/issue_priorities.json",
            query=b"", chunks=[b""],
            headers=self.issue_priorities_json_request_headers(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.issue_priorities_owned_responses)

    async def test_issue_priorities_owner_unrelated_private_fields_fail_closed(self):
        _, original_body, _, front = self.prepare_issue_priorities_owner()
        for extra in (
            (ISSUE_PRIORITIES_PREFLIGHT_HEADER, b"approved"),
            (b"x-redmine-python-tracker-json-digest", b"0" * 64),
            (b"x-redmine-python-future-owner-preflight", b"approved"),
        ):
            with self.subTest(extra=extra):
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    (204, self.issue_priorities_json_approval_headers() + [extra], [b""]),
                    (200, [(b"content-type", b"application/json"), extra], [original_body]),
                ]
                output = await self.request(
                    front=front, method="GET", path=b"/enumerations/issue_priorities.json",
                    query=b"", chunks=[b""],
                    headers=self.issue_priorities_json_request_headers(),
                )
                self.assert_json_fail_closed(output, 1, ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER)
                self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.issue_priorities_owned_responses)

    def prepare_time_entry_activities_route(self):
        database_path = Path(self.directory.name) / "activities.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "CREATE TABLE enumerations (id INTEGER PRIMARY KEY, name TEXT, "
                "type TEXT, project_id INTEGER, parent_id INTEGER, position INTEGER, "
                "is_default INTEGER, active INTEGER)"
            )
            database.execute("CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT)")
            database.execute(
                "INSERT INTO enumerations VALUES (2, 'Inactive', 'TimeEntryActivity', NULL, NULL, 1, 0, 0)"
            )
            database.execute(
                "INSERT INTO enumerations VALUES (3, 'Project', 'TimeEntryActivity', 7, 2, 0, 0, 1)"
            )
        payload = {
            "time_entry_activities": [
                {
                    "id": 2,
                    "name": "Inactive",
                    "is_default": False,
                    "active": False,
                    "custom_fields": [{"id": 12, "value": "Kept"}],
                }
            ]
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.backend.response_status = 200
        self.backend.response_headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"etag", b'"rails-activities"'),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [body[:20], body[20:]]
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            time_entry_activities_database=database_path,
        )
        return database_path, body, front

    async def test_time_entry_activities_candidate_keeps_rails_custom_fields_and_headers(self):
        database_path, body, front = self.prepare_time_entry_activities_route()
        with patch(
            "python_front_controller.time_entry_activities_json_with_oracle",
            wraps=time_entry_activities_json_with_oracle,
        ) as reader:
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
                query=b"", chunks=[b""],
            )
        reader.assert_called_once_with(database_path, body)
        self.assertEqual(1, front.time_entry_activities_promotions)
        self.assertEqual(200, output[0]["status"])
        for header in self.backend.response_headers:
            self.assertIn(header, output[0]["headers"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))

    async def test_time_entry_activities_candidate_falls_back_on_changed_data_or_bytes(self):
        database_path, body, front = self.prepare_time_entry_activities_route()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE enumerations SET name = 'Changed' WHERE id = 2")
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.time_entry_activities_promotions)

        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE enumerations SET name = 'Inactive' WHERE id = 2")
        pretty = json.dumps(json.loads(body), indent=2).encode()
        self.backend.response_chunks = [pretty]
        self.backend.response_headers[1] = (b"content-length", str(len(pretty)).encode())
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(pretty, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.time_entry_activities_promotions)

    async def test_time_entry_activities_candidate_skips_denied_and_ineligible_requests(self):
        _, body, front = self.prepare_time_entry_activities_route()
        with patch(
            "python_front_controller.time_entry_activities_json_with_oracle",
            wraps=time_entry_activities_json_with_oracle,
        ) as reader:
            for method, path, query, chunks in (
                ("GET", b"/enumerations/time_entry_activities.json", b"key=invalid", [b""]),
                ("GET", b"/enumerations/time_entry_activities.json/", b"", [b""]),
                ("GET", b"/enumerations/time_entry_activities.xml", b"", [b""]),
                ("POST", b"/enumerations/time_entry_activities.json", b"", [b""]),
                ("GET", b"/enumerations/time_entry_activities.json", b"", [b"body"]),
            ):
                with self.subTest(method=method, path=path, query=query):
                    output = await self.request(
                        front=front, method=method, path=path, query=query, chunks=chunks,
                    )
                    self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
            self.backend.response_status = 401
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(401, output[0]["status"])
            self.backend.response_status = 200
            self.backend.response_headers.append((b"content-encoding", b"gzip"))
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        reader.assert_not_called()
        self.assertEqual(0, front.time_entry_activities_promotions)

    def prepare_time_entry_activities_owner(self):
        database_path, original_body, _ = self.prepare_time_entry_activities_route()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT)")
            database.execute("INSERT INTO settings VALUES (1, 'login_required', '0')")
            database.execute("INSERT INTO settings VALUES (2, 'rest_api_enabled', '1')")
            database.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT)"
            )
            database.execute("INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous')")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-activities-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            time_entry_activities_database=database_path,
            time_entry_activities_owner_mode=True,
            time_entry_activities_owner_token=token,
        )
        return database_path, original_body, token, front

    @staticmethod
    def time_entry_activities_json_approval_headers():
        values = [
            "time-entry-activity-json-v1", 7, "login_required=0", "rest_api_enabled=1",
            1, 2, 1, "TimeEntryActivity", None, None, "Inactive", 0, 0,
        ]
        return [
            (TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER, b"approved"),
            (TIME_ENTRY_ACTIVITIES_JSON_ANONYMOUS_ID_HEADER, b"7"),
            (TIME_ENTRY_ACTIVITIES_JSON_COUNT_HEADER, b"1"),
            (TIME_ENTRY_ACTIVITIES_JSON_DIGEST_HEADER, time_entry_activity_json_digest(values).encode()),
            (b"cache-control", b"private, no-store"),
            (b"content-length", b"0"),
            (b"x-frame-options", b"SAMEORIGIN"),
        ]

    @staticmethod
    def time_entry_activities_json_request_headers(extra=()):
        return [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity"), *extra]

    async def test_time_entry_activities_owner_uses_two_approvals_and_native_headers(self):
        database_path, _, token, front = self.prepare_time_entry_activities_owner()
        self.backend.response_status = 204
        self.backend.response_headers = self.time_entry_activities_json_approval_headers()
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
            query=b"", chunks=[b""],
            headers=self.time_entry_activities_json_request_headers(),
        )
        expected = time_entry_activities_approved_json(
            database_path, expected_anonymous_id=7, expected_count=1,
            expected_digest=self.time_entry_activities_json_approval_headers()[3][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        for request in self.backend.requests:
            self.assertEqual([(TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER, token)], [
                (name, value) for name, value in request["headers"]
                if name == TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER
            ])
        self.assertEqual(1, front.time_entry_activities_owned_responses)
        self.assertEqual(0, front.time_entry_activities_promotions)
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), headers)
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(expected).hexdigest()[:32].encode() + b'"'), headers)
        self.assertIn((b"x-frame-options", b"SAMEORIGIN"), headers)
        self.assertFalse(any(name.startswith(b"x-redmine-python-") for name, _ in headers))

    async def test_time_entry_activities_owner_preserves_denial_and_fails_closed_on_custom_fields(self):
        database_path, original_body, _, front = self.prepare_time_entry_activities_owner()
        self.backend.response_status = 401
        self.backend.response_headers = [(b"content-length", b"6")]
        self.backend.response_chunks = [b"denied"]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(401, output[0]["status"])
        self.assertEqual(b"denied", b"".join(item.get("body", b"") for item in output[1:]))

        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "INSERT INTO custom_fields VALUES (1, 'TimeEntryActivityCustomField')"
            )
        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, self.time_entry_activities_json_approval_headers(), [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
            query=b"", chunks=[b""], headers=self.time_entry_activities_json_request_headers(),
        )
        self.assert_json_fail_closed(output, 1, TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER)
        self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.time_entry_activities_owned_responses)

    async def test_time_entry_activities_owner_read_timeout_fails_closed(self):
        _, original_body, _, front = self.prepare_time_entry_activities_owner()
        self.backend.scripted_responses = [
            (204, self.time_entry_activities_json_approval_headers(), [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        started = threading.Event()
        release = threading.Event()

        def blocked_snapshot(*args, **kwargs):
            started.set()
            release.wait(1)
            return b"unreachable"

        try:
            with patch(
                "python_front_controller.time_entry_activities_approved_json",
                side_effect=blocked_snapshot,
            ), patch("python_front_controller.SCALAR_READ_SECONDS", 0.02):
                output = await self.request(
                    front=front, method="GET", path=TIME_ENTRY_ACTIVITIES_JSON_PATH,
                    query=b"", chunks=[b""],
                    headers=self.time_entry_activities_json_request_headers(),
                )
        finally:
            release.set()
        self.assertTrue(started.is_set())
        self.assert_json_fail_closed(output, 1, TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER)
        self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.time_entry_activities_owned_responses)
        self.assertEqual(0, front.time_entry_activities_promotions)

    async def test_time_entry_activities_owner_rejects_ineligible_request_and_bad_token(self):
        _, original_body, _, front = self.prepare_time_entry_activities_owner()
        for extra, query, chunks in (
            ([(b"range", b"bytes=0-1")], b"", [b""]),
            ([(b"x-redmine-api-key", b"synthetic-key")], b"", [b""]),
            ([(b"cookie", b"synthetic=x")], b"", [b""]),
            ([(TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER, b"forged")], b"", [b""]),
            ([(TIME_ENTRY_ACTIVITIES_PREFLIGHT_HEADER, b"forged")], b"", [b""]),
            ([(b"x-redmine-python-future-owner-preflight", b"forged")], b"", [b""]),
            ([(b"x-forwarded-for", b"192.0.2.1")], b"", [b""]),
            ([(b"accept-encoding", b"gzip")], b"", [b""]),
            ([], b"key=invalid", [b""]),
            ([], b"", [b"body"]),
        ):
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
                query=query, chunks=chunks,
                headers=self.time_entry_activities_json_request_headers(extra),
            )
            self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertNotIn(TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[-1]["headers"]
            ])
        with self.assertRaisesRegex(ValueError, "owner configuration"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                time_entry_activities_database=Path(self.directory.name) / "missing.sqlite3",
                time_entry_activities_owner_mode=True,
                time_entry_activities_owner_token=b"short",
            )

    def test_time_entry_activities_owner_rejects_malformed_approval_framing(self):
        _, _, _, front = self.prepare_time_entry_activities_owner()
        approval = self.time_entry_activities_json_approval_headers()
        for altered, body in (
            (approval + [(TIME_ENTRY_ACTIVITIES_JSON_COUNT_HEADER, b"1")], b""),
            (approval + [(TIME_ENTRY_ACTIVITIES_JSON_PREFIX + b"extra", b"x")], b""),
            (approval + [(TIME_ENTRY_ACTIVITIES_PREFLIGHT_HEADER, b"approved")], b""),
            (approval + [(b"x-redmine-python-future-owner-preflight", b"approved")], b""),
            (approval + [(b"content-encoding", b"gzip")], b""),
            (approval + [(b"transfer-encoding", b"chunked")], b""),
            (approval + [(b"content-range", b"bytes 0-0/1")], b""),
            (approval + [(b"etag", b'"forged"')], b""),
            (approval + [(b"set-cookie", b"session=x")], b""),
            (approval + [(b"last-modified", b"now")], b""),
            (approval + [(b"content-length", b"1")], b""),
            (approval + [(b"cache-control", b"public")], b""),
            (approval, b"unexpected"),
        ):
            with self.subTest(altered=altered, body=body):
                self.assertIsNone(front._time_entry_activities_json_approval(204, altered, body))

    async def test_time_entry_activities_owner_changed_approval_fails_closed(self):
        _, original_body, _, front = self.prepare_time_entry_activities_owner()
        second = [
            (name, b"0" * 64 if name == TIME_ENTRY_ACTIVITIES_JSON_DIGEST_HEADER else value)
            for name, value in self.time_entry_activities_json_approval_headers()
        ]
        self.backend.scripted_responses = [
            (204, self.time_entry_activities_json_approval_headers(), [b""]),
            (204, second, [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        with patch(
            "python_front_controller.time_entry_activities_json_with_oracle",
            wraps=time_entry_activities_json_with_oracle,
        ) as shadow:
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
                query=b"", chunks=[b""],
                headers=self.time_entry_activities_json_request_headers(),
            )
            shadow.assert_not_called()
        self.assert_json_fail_closed(output, 2, TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER)
        self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.time_entry_activities_owned_responses)
        self.assertEqual(0, front.time_entry_activities_promotions)

    async def test_time_entry_activities_owner_malformed_second_approval_fails_closed(self):
        _, original_body, _, front = self.prepare_time_entry_activities_owner()
        for second, body in (
            (self.time_entry_activities_json_approval_headers() + [
                (TIME_ENTRY_ACTIVITIES_JSON_DIGEST_HEADER, b"0" * 64),
            ], b""),
            (self.time_entry_activities_json_approval_headers() + [
                (b"x-redmine-python-tracker-json-count", b"1"),
            ], b""),
            (self.time_entry_activities_json_approval_headers() + [
                (b"content-range", b"bytes 0-0/1"),
            ], b""),
        ):
            with self.subTest(second=second, body=body):
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    (204, self.time_entry_activities_json_approval_headers(), [b""]),
                    (204, second, [body]),
                    (200, [(b"content-type", b"application/json")], [original_body]),
                ]
                output = await self.request(
                    front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
                    query=b"", chunks=[b""],
                    headers=self.time_entry_activities_json_request_headers(),
                )
                self.assert_json_fail_closed(output, 2, TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER)
                self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.time_entry_activities_owned_responses)

    async def test_time_entry_activities_owner_preserves_unmarked_second_rails_response(self):
        _, original_body, _, front = self.prepare_time_entry_activities_owner()
        self.backend.scripted_responses = [
            (204, self.time_entry_activities_json_approval_headers(), [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
            query=b"", chunks=[b""],
            headers=self.time_entry_activities_json_request_headers(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.time_entry_activities_owned_responses)

    async def test_time_entry_activities_owner_unrelated_private_fields_fail_closed(self):
        _, original_body, _, front = self.prepare_time_entry_activities_owner()
        for extra in (
            (TIME_ENTRY_ACTIVITIES_PREFLIGHT_HEADER, b"approved"),
            (b"x-redmine-python-tracker-json-digest", b"0" * 64),
            (b"x-redmine-python-future-owner-preflight", b"approved"),
        ):
            with self.subTest(extra=extra):
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    (204, self.time_entry_activities_json_approval_headers() + [extra], [b""]),
                    (200, [(b"content-type", b"application/json"), extra], [original_body]),
                ]
                output = await self.request(
                    front=front, method="GET", path=b"/enumerations/time_entry_activities.json",
                    query=b"", chunks=[b""],
                    headers=self.time_entry_activities_json_request_headers(),
                )
                self.assert_json_fail_closed(output, 1, TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER)
                self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.time_entry_activities_owned_responses)

    def test_time_entry_activities_owner_rejects_missing_database_and_reused_token(self):
        database_path, _, token, _ = self.prepare_time_entry_activities_owner()
        with self.assertRaisesRegex(ValueError, "owner database"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                time_entry_activities_database=Path(self.directory.name) / "missing.sqlite3",
                time_entry_activities_owner_mode=True,
                time_entry_activities_owner_token=token,
            )
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, {"TZ": "UTC"}):
            with self.assertRaisesRegex(ValueError, "tokens must differ"):
                PythonFrontController(
                    puma_socket=self.socket_path,
                    public_host="redmine.example.test",
                    issue_priorities_database=database_path,
                    issue_priorities_owner_mode=True,
                    issue_priorities_owner_token=token,
                    time_entry_activities_database=database_path,
                    time_entry_activities_owner_mode=True,
                    time_entry_activities_owner_token=token,
                )

    async def test_time_entry_activities_owner_mode_never_uses_shadow_on_fallback(self):
        _, original_body, _, front = self.prepare_time_entry_activities_owner()
        self.assertNotIn(TIME_ENTRY_ACTIVITIES_JSON_PATH, front._owned_json_routes)
        with patch(
            "python_front_controller.time_entry_activities_json_with_oracle",
            wraps=time_entry_activities_json_with_oracle,
        ) as shadow:
            for extra, query in (
                ([(b"x-redmine-api-key", b"synthetic-key")], b""),
                ([], b"key=invalid"),
                ([(TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER, b"forged")], b""),
            ):
                output = await self.request(
                    front=front, method="GET",
                    path=TIME_ENTRY_ACTIVITIES_JSON_PATH, query=query,
                    chunks=[b""], headers=self.time_entry_activities_json_request_headers(extra),
                )
                self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.backend.response_status = 401
            self.backend.response_headers = [(b"content-length", b"6")]
            self.backend.response_chunks = [b"denied"]
            denied = await self.request(
                front=front, method="GET", path=TIME_ENTRY_ACTIVITIES_JSON_PATH,
                query=b"", chunks=[b""],
            )
            self.assertEqual(401, denied[0]["status"])
            shadow.assert_not_called()
        self.assertEqual(0, front.time_entry_activities_promotions)
        self.assertEqual(0, front.time_entry_activities_owned_responses)

    def prepare_document_categories_route(self):
        database_path = Path(self.directory.name) / "categories.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "CREATE TABLE enumerations (id INTEGER PRIMARY KEY, name TEXT, "
                "type TEXT, project_id INTEGER, position INTEGER, "
                "is_default INTEGER, active INTEGER)"
            )
            database.execute("CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT)")
            database.execute(
                "INSERT INTO enumerations VALUES (2, 'Inactive', 'DocumentCategory', NULL, 1, 0, 0)"
            )
            database.execute(
                "INSERT INTO enumerations VALUES (3, 'Project', 'DocumentCategory', 7, 0, 0, 1)"
            )
        payload = {
            "document_categories": [
                {
                    "id": 2,
                    "name": "Inactive",
                    "is_default": False,
                    "active": False,
                    "custom_fields": [{"id": 12, "value": "Kept"}],
                }
            ]
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.backend.response_status = 200
        self.backend.response_headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"etag", b'"rails-categories"'),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [body[:20], body[20:]]
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            document_categories_database=database_path,
        )
        return database_path, body, front

    async def test_document_categories_candidate_keeps_rails_custom_fields_and_headers(self):
        database_path, body, front = self.prepare_document_categories_route()
        with patch(
            "python_front_controller.document_categories_json_with_oracle",
            wraps=document_categories_json_with_oracle,
        ) as reader:
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/document_categories.json",
                query=b"", chunks=[b""],
            )
        reader.assert_called_once_with(database_path, body)
        self.assertEqual(1, front.document_categories_promotions)
        self.assertEqual(200, output[0]["status"])
        for header in self.backend.response_headers:
            self.assertIn(header, output[0]["headers"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))

    async def test_document_categories_candidate_falls_back_on_changed_data_or_bytes(self):
        database_path, body, front = self.prepare_document_categories_route()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE enumerations SET name = 'Changed' WHERE id = 2")
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/document_categories.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.document_categories_promotions)

        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE enumerations SET name = 'Inactive' WHERE id = 2")
        pretty = json.dumps(json.loads(body), indent=2).encode()
        self.backend.response_chunks = [pretty]
        self.backend.response_headers[1] = (b"content-length", str(len(pretty)).encode())
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/document_categories.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(pretty, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.document_categories_promotions)

    async def test_document_categories_candidate_skips_denied_and_ineligible_requests(self):
        _, body, front = self.prepare_document_categories_route()
        with patch(
            "python_front_controller.document_categories_json_with_oracle",
            wraps=document_categories_json_with_oracle,
        ) as reader:
            for method, path, query, chunks in (
                ("GET", b"/enumerations/document_categories.json", b"key=invalid", [b""]),
                ("GET", b"/enumerations/document_categories.json/", b"", [b""]),
                ("GET", b"/enumerations/document_categories.xml", b"", [b""]),
                ("POST", b"/enumerations/document_categories.json", b"", [b""]),
                ("GET", b"/enumerations/document_categories.json", b"", [b"body"]),
            ):
                with self.subTest(method=method, path=path, query=query):
                    output = await self.request(
                        front=front, method=method, path=path, query=query, chunks=chunks,
                    )
                    self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
            self.backend.response_status = 401
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/document_categories.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(401, output[0]["status"])
            self.backend.response_status = 200
            self.backend.response_headers.append((b"content-encoding", b"gzip"))
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/document_categories.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        reader.assert_not_called()
        self.assertEqual(0, front.document_categories_promotions)

    def prepare_document_categories_owner(self):
        database_path, original_body, _ = self.prepare_document_categories_route()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT)")
            database.execute("INSERT INTO settings VALUES (1, 'login_required', '0')")
            database.execute("INSERT INTO settings VALUES (2, 'rest_api_enabled', '1')")
            database.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT)"
            )
            database.execute("INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous')")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-categories-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            document_categories_database=database_path,
            document_categories_owner_mode=True,
            document_categories_owner_token=token,
        )
        return database_path, original_body, token, front

    @staticmethod
    def document_categories_json_approval_headers():
        values = [
            "document-category-json-v1", 7, "login_required=0", "rest_api_enabled=1",
            1, 2, 1, "DocumentCategory", None, "Inactive", 0, 0,
        ]
        return [
            (DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER, b"approved"),
            (DOCUMENT_CATEGORIES_JSON_ANONYMOUS_ID_HEADER, b"7"),
            (DOCUMENT_CATEGORIES_JSON_COUNT_HEADER, b"1"),
            (DOCUMENT_CATEGORIES_JSON_DIGEST_HEADER, document_category_json_digest(values).encode()),
            (b"cache-control", b"private, no-store"),
            (b"content-length", b"0"),
            (b"x-frame-options", b"SAMEORIGIN"),
        ]

    @staticmethod
    def document_categories_json_request_headers(extra=()):
        return [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity"), *extra]

    async def test_document_categories_owner_uses_two_approvals_and_native_headers(self):
        database_path, _, token, front = self.prepare_document_categories_owner()
        self.backend.response_status = 204
        self.backend.response_headers = self.document_categories_json_approval_headers()
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/document_categories.json",
            query=b"", chunks=[b""],
            headers=self.document_categories_json_request_headers(),
        )
        expected = document_categories_approved_json(
            database_path, expected_anonymous_id=7, expected_count=1,
            expected_digest=self.document_categories_json_approval_headers()[3][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        for request in self.backend.requests:
            self.assertEqual([(DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER, token)], [
                (name, value) for name, value in request["headers"]
                if name == DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER
            ])
        self.assertEqual(1, front.document_categories_owned_responses)
        self.assertEqual(0, front.document_categories_promotions)
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), headers)
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(expected).hexdigest()[:32].encode() + b'"'), headers)
        self.assertIn((b"x-frame-options", b"SAMEORIGIN"), headers)
        self.assertFalse(any(name.startswith(b"x-redmine-python-") for name, _ in headers))

    async def test_document_categories_owner_preserves_denial_and_fails_closed_on_custom_fields(self):
        database_path, original_body, _, front = self.prepare_document_categories_owner()
        self.backend.response_status = 401
        self.backend.response_headers = [(b"content-length", b"6")]
        self.backend.response_chunks = [b"denied"]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/document_categories.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(401, output[0]["status"])
        self.assertEqual(b"denied", b"".join(item.get("body", b"") for item in output[1:]))

        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "INSERT INTO custom_fields VALUES (1, 'DocumentCategoryCustomField')"
            )
        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, self.document_categories_json_approval_headers(), [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/document_categories.json",
            query=b"", chunks=[b""], headers=self.document_categories_json_request_headers(),
        )
        self.assert_json_fail_closed(output, 1, DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER)
        self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.document_categories_owned_responses)

    async def test_document_categories_owner_rejects_ineligible_request_and_bad_token(self):
        _, original_body, _, front = self.prepare_document_categories_owner()
        for extra, query, chunks in (
            ([(b"range", b"bytes=0-1")], b"", [b""]),
            ([(b"x-redmine-api-key", b"synthetic-key")], b"", [b""]),
            ([(b"cookie", b"synthetic=x")], b"", [b""]),
            ([(DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER, b"forged")], b"", [b""]),
            ([(DOCUMENT_CATEGORIES_PREFLIGHT_HEADER, b"forged")], b"", [b""]),
            ([(b"x-redmine-python-future-owner-preflight", b"forged")], b"", [b""]),
            ([(b"x-forwarded-for", b"192.0.2.1")], b"", [b""]),
            ([(b"accept-encoding", b"gzip")], b"", [b""]),
            ([], b"key=invalid", [b""]),
            ([], b"", [b"body"]),
        ):
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/document_categories.json",
                query=query, chunks=chunks,
                headers=self.document_categories_json_request_headers(extra),
            )
            self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertNotIn(DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[-1]["headers"]
            ])
        with self.assertRaisesRegex(ValueError, "owner configuration"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                document_categories_database=Path(self.directory.name) / "missing.sqlite3",
                document_categories_owner_mode=True,
                document_categories_owner_token=b"short",
            )

    def test_document_categories_owner_rejects_malformed_approval_framing(self):
        _, _, _, front = self.prepare_document_categories_owner()
        approval = self.document_categories_json_approval_headers()
        for altered, body in (
            (approval + [(DOCUMENT_CATEGORIES_JSON_COUNT_HEADER, b"1")], b""),
            (approval + [(DOCUMENT_CATEGORIES_JSON_PREFIX + b"extra", b"x")], b""),
            (approval + [(DOCUMENT_CATEGORIES_PREFLIGHT_HEADER, b"approved")], b""),
            (approval + [(b"x-redmine-python-future-owner-preflight", b"approved")], b""),
            (approval + [(b"content-encoding", b"gzip")], b""),
            (approval + [(b"transfer-encoding", b"chunked")], b""),
            (approval + [(b"content-range", b"bytes 0-0/1")], b""),
            (approval + [(b"etag", b'"forged"')], b""),
            (approval + [(b"set-cookie", b"session=x")], b""),
            (approval + [(b"last-modified", b"now")], b""),
            (approval + [(b"content-length", b"1")], b""),
            (approval + [(b"cache-control", b"public")], b""),
            (approval, b"unexpected"),
        ):
            with self.subTest(altered=altered, body=body):
                self.assertIsNone(front._document_categories_json_approval(204, altered, body))

    async def test_document_categories_owner_changed_approval_fails_closed(self):
        _, original_body, _, front = self.prepare_document_categories_owner()
        second = [
            (name, b"0" * 64 if name == DOCUMENT_CATEGORIES_JSON_DIGEST_HEADER else value)
            for name, value in self.document_categories_json_approval_headers()
        ]
        self.backend.scripted_responses = [
            (204, self.document_categories_json_approval_headers(), [b""]),
            (204, second, [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        with patch(
            "python_front_controller.document_categories_json_with_oracle",
            wraps=document_categories_json_with_oracle,
        ) as shadow:
            output = await self.request(
                front=front, method="GET", path=b"/enumerations/document_categories.json",
                query=b"", chunks=[b""],
                headers=self.document_categories_json_request_headers(),
            )
            shadow.assert_not_called()
        self.assert_json_fail_closed(output, 2, DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER)
        self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.document_categories_owned_responses)
        self.assertEqual(0, front.document_categories_promotions)

    async def test_document_categories_owner_malformed_second_approval_fails_closed(self):
        _, original_body, _, front = self.prepare_document_categories_owner()
        for second, body in (
            (self.document_categories_json_approval_headers() + [
                (DOCUMENT_CATEGORIES_JSON_DIGEST_HEADER, b"0" * 64),
            ], b""),
            (self.document_categories_json_approval_headers() + [
                (b"x-redmine-python-tracker-json-count", b"1"),
            ], b""),
            (self.document_categories_json_approval_headers() + [
                (b"content-range", b"bytes 0-0/1"),
            ], b""),
        ):
            with self.subTest(second=second, body=body):
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    (204, self.document_categories_json_approval_headers(), [b""]),
                    (204, second, [body]),
                    (200, [(b"content-type", b"application/json")], [original_body]),
                ]
                output = await self.request(
                    front=front, method="GET", path=b"/enumerations/document_categories.json",
                    query=b"", chunks=[b""],
                    headers=self.document_categories_json_request_headers(),
                )
                self.assert_json_fail_closed(output, 2, DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER)
                self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.document_categories_owned_responses)

    async def test_document_categories_owner_preserves_unmarked_second_rails_response(self):
        _, original_body, _, front = self.prepare_document_categories_owner()
        self.backend.scripted_responses = [
            (204, self.document_categories_json_approval_headers(), [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/enumerations/document_categories.json",
            query=b"", chunks=[b""],
            headers=self.document_categories_json_request_headers(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.document_categories_owned_responses)

    async def test_document_categories_owner_unrelated_private_fields_fail_closed(self):
        _, original_body, _, front = self.prepare_document_categories_owner()
        for extra in (
            (DOCUMENT_CATEGORIES_PREFLIGHT_HEADER, b"approved"),
            (b"x-redmine-python-tracker-json-digest", b"0" * 64),
            (b"x-redmine-python-future-owner-preflight", b"approved"),
        ):
            with self.subTest(extra=extra):
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    (204, self.document_categories_json_approval_headers() + [extra], [b""]),
                    (200, [(b"content-type", b"application/json"), extra], [original_body]),
                ]
                output = await self.request(
                    front=front, method="GET", path=b"/enumerations/document_categories.json",
                    query=b"", chunks=[b""],
                    headers=self.document_categories_json_request_headers(),
                )
                self.assert_json_fail_closed(output, 1, DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER)
                self.assertEqual(1, len(self.backend.scripted_responses))
        self.assertEqual(0, front.document_categories_owned_responses)

    def test_document_categories_owner_rejects_missing_database_and_reused_token(self):
        database_path, _, token, _ = self.prepare_document_categories_owner()
        with self.assertRaisesRegex(ValueError, "owner database"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                document_categories_database=Path(self.directory.name) / "missing.sqlite3",
                document_categories_owner_mode=True,
                document_categories_owner_token=token,
            )
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, {"TZ": "UTC"}):
            with self.assertRaisesRegex(ValueError, "tokens must differ"):
                PythonFrontController(
                    puma_socket=self.socket_path,
                    public_host="redmine.example.test",
                    issue_priorities_database=database_path,
                    issue_priorities_owner_mode=True,
                    issue_priorities_owner_token=token,
                    document_categories_database=database_path,
                    document_categories_owner_mode=True,
                    document_categories_owner_token=token,
                )

    async def test_document_categories_owner_mode_never_uses_shadow_on_fallback(self):
        _, original_body, _, front = self.prepare_document_categories_owner()
        self.assertNotIn(DOCUMENT_CATEGORIES_JSON_PATH, front._owned_json_routes)
        with patch(
            "python_front_controller.document_categories_json_with_oracle",
            wraps=document_categories_json_with_oracle,
        ) as shadow:
            for extra, query in (
                ([(b"x-redmine-api-key", b"synthetic-key")], b""),
                ([], b"key=invalid"),
                ([(DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER, b"forged")], b""),
            ):
                output = await self.request(
                    front=front, method="GET",
                    path=DOCUMENT_CATEGORIES_JSON_PATH, query=query,
                    chunks=[b""], headers=self.document_categories_json_request_headers(extra),
                )
                self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.backend.response_status = 401
            self.backend.response_headers = [(b"content-length", b"6")]
            self.backend.response_chunks = [b"denied"]
            denied = await self.request(
                front=front, method="GET", path=DOCUMENT_CATEGORIES_JSON_PATH,
                query=b"", chunks=[b""],
            )
            self.assertEqual(401, denied[0]["status"])
            shadow.assert_not_called()
        self.assertEqual(0, front.document_categories_promotions)
        self.assertEqual(0, front.document_categories_owned_responses)

    def prepare_issue_categories_owner(self):
        database_path = Path(self.directory.name) / "issue-categories.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT)")
            database.execute(
                "CREATE TABLE issue_categories (id INTEGER PRIMARY KEY, "
                "project_id INTEGER, name TEXT, assigned_to_id INTEGER)"
            )
            database.execute("INSERT INTO projects VALUES (2, 'Project Two')")
            database.execute(
                "INSERT INTO issue_categories VALUES (7, 2, 'Category', NULL)"
            )
        original = b'{"issue_categories":[{"id":7}],"total_count":1}'
        self.backend.response_status = 200
        self.backend.response_headers = [(b"content-type", b"application/json")]
        self.backend.response_chunks = [original]
        token = b"synthetic-categories-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            issue_categories_database=database_path,
            issue_categories_owner_mode=True,
            issue_categories_owner_token=token,
        )
        return database_path, original, token, front

    def prepare_issue_category_detail_owner(self):
        database, _, _, _ = self.prepare_issue_categories_owner()
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.executescript("""
                ALTER TABLE projects ADD COLUMN status INTEGER DEFAULT 1;
                ALTER TABLE projects ADD COLUMN is_public INTEGER DEFAULT 1;
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, admin INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (3, 'User', 1, 1);
                INSERT INTO enabled_modules VALUES (1, 2, 'issue_tracking');
            """)
        token = b"synthetic-category-detail-token-for-tests-only"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            issue_category_detail_database=database,
            issue_category_detail_owner_mode=True,
            issue_category_detail_owner_token=token,
        )
        approval = [
            (ISSUE_CATEGORY_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (ISSUE_CATEGORY_DETAIL_CATEGORY_ID_HEADER, b"7"),
            (ISSUE_CATEGORY_DETAIL_PROJECT_ID_HEADER, b"2"),
            (ISSUE_CATEGORY_DETAIL_ADMIN_ID_HEADER, b"3"),
            (ISSUE_CATEGORY_DETAIL_CATEGORY_DIGEST_HEADER, hashlib.sha256(b"Category").hexdigest().encode()),
            (ISSUE_CATEGORY_DETAIL_PROJECT_DIGEST_HEADER, hashlib.sha256(b"Project Two").hexdigest().encode()),
        ]
        return database, token, front, approval

    async def test_issue_category_detail_owner_bound_snapshot_and_private_headers(self):
        database, token, front, approval = self.prepare_issue_category_detail_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [*approval, (b"etag", b'"stale"')]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/issue_categories/7.json", query=b"",
            chunks=[b""], headers=[
                (b"host", b"redmine.example.test"),
                (ISSUE_CATEGORY_DETAIL_PREFLIGHT_HEADER, b"forged"),
                (ISSUE_CATEGORY_DETAIL_PROJECT_ID_HEADER, b"99"),
            ],
        )
        expected = issue_category_detail_json(
            database, 7, expected_category_id=7, expected_project_id=2, expected_admin_id=3,
            expected_category_name_digest=hashlib.sha256(b"Category").hexdigest(),
            expected_project_name_digest=hashlib.sha256(b"Project Two").hexdigest(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.issue_category_detail_owned_responses)
        self.assertIn((ISSUE_CATEGORY_DETAIL_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        self.assertNotIn(
            ISSUE_CATEGORY_DETAIL_PROJECT_ID_HEADER,
            [name for name, _ in self.backend.requests[0]["headers"]],
        )
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

    async def test_issue_category_detail_owner_retries_changed_data_bad_bindings_and_timeout(self):
        database, _, front, approval = self.prepare_issue_category_detail_owner()
        fallback = (200, [(b"content-type", b"application/json")], [b'{"issue_category":{}}'])

        def changed_name(path, category_id, **bindings):
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute("UPDATE issue_categories SET name = 'Changed' WHERE id = 7")
            return issue_category_detail_json(path, category_id, **bindings)

        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        with patch("python_front_controller.issue_category_detail_json", side_effect=changed_name):
            output = await self.request(
                front=front, method="GET", path=b"/issue_categories/7.json",
                query=b"", chunks=[b""],
            )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.issue_category_detail_owned_responses)
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in self.backend.requests[-1]["headers"]])

        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE issue_categories SET name = 'Category' WHERE id = 7")
        bad_approvals = (
            [*approval, (ISSUE_CATEGORY_DETAIL_CATEGORY_ID_HEADER, b"7")],
            [(name, b"07" if name == ISSUE_CATEGORY_DETAIL_CATEGORY_ID_HEADER else value)
             for name, value in approval],
            [(name, b"A" * 64 if name == ISSUE_CATEGORY_DETAIL_PROJECT_DIGEST_HEADER else value)
             for name, value in approval],
        )
        for bad in bad_approvals:
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, bad, [b""]), fallback]
            output = await self.request(
                front=front, method="GET", path=b"/issue_categories/7.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(0, front.issue_category_detail_owned_responses)

        def slow_render(*_args, **_kwargs):
            time.sleep(0.4)
            return b"unused"

        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        with patch("python_front_controller.issue_category_detail_json", side_effect=slow_render):
            await self.request(front=front, method="GET", path=b"/issue_categories/7.json",
                               query=b"", chunks=[b""])
        self.assertEqual(2, len(self.backend.requests))

    async def test_issue_category_detail_owner_rejects_ineligible_requests_and_duplicate_token(self):
        database, token, front, _ = self.prepare_issue_category_detail_owner()
        for path, query, headers, chunks in (
            (b"/issue_categories/07.json", b"", [], [b""]),
            (b"/issue_categories/7.json", b"limit=1", [], [b""]),
            (b"/issue_categories/7.xml", b"", [], [b""]),
            (b"/issue_categories/7.json", b"", [(b"if-none-match", b'"etag"')], [b""]),
            (b"/issue_categories/7.json", b"", [], [b"body"]),
        ):
            self.backend.requests.clear()
            await self.request(front=front, method="GET", path=path, query=query,
                               chunks=chunks, headers=[(b"host", b"redmine.example.test"), *headers])
            self.assertEqual(1, len(self.backend.requests), (path, query, headers))
            self.assertNotIn(
                ISSUE_CATEGORY_DETAIL_PREFLIGHT_HEADER,
                [name for name, _ in self.backend.requests[0]["headers"]],
            )
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                issue_categories_database=database, issue_categories_owner_mode=True,
                issue_categories_owner_token=token,
                issue_category_detail_database=database,
                issue_category_detail_owner_mode=True,
                issue_category_detail_owner_token=token,
            )

    async def test_issue_categories_owner_uses_project_path_and_rails_preflight(self):
        database_path, _, token, front = self.prepare_issue_categories_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [
            (ISSUE_CATEGORIES_PREFLIGHT_HEADER, b"approved"),
            (b"content-type", b"text/plain"),
            (b"etag", b'"preflight"'),
            (b"cache-control", b"public"),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/projects/2/issue_categories.json",
            query=b"", chunks=[b""], headers=[
                (b"host", b"redmine.example.test"),
                (b"x-redmine-api-key", b"synthetic-api-key"),
                (ISSUE_CATEGORIES_PREFLIGHT_HEADER, b"forged"),
            ],
        )
        expected = issue_categories_json(database_path, 2)
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.issue_categories_owned_responses)
        sent = self.backend.requests[-1]["headers"]
        self.assertEqual(
            [(ISSUE_CATEGORIES_PREFLIGHT_HEADER, token)],
            [(name, value) for name, value in sent if name == ISSUE_CATEGORIES_PREFLIGHT_HEADER],
        )
        self.assertIn((b"x-redmine-api-key", b"synthetic-api-key"), sent)
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"no-store"), headers)
        self.assertIn((b"set-cookie", b"session=rails; Secure; HttpOnly"), headers)
        for name in (ISSUE_CATEGORIES_PREFLIGHT_HEADER, b"etag"):
            self.assertNotIn(name, [header[0] for header in headers])

    async def test_issue_categories_owner_preserves_denial_and_assignment_fallback(self):
        database_path, original, _, front = self.prepare_issue_categories_owner()
        self.backend.response_status = 403
        self.backend.response_headers = [(b"content-length", b"6")]
        self.backend.response_chunks = [b"denied"]
        output = await self.request(
            front=front, method="GET", path=b"/projects/2/issue_categories.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(b"denied", b"".join(item.get("body", b"") for item in output[1:]))
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE issue_categories SET assigned_to_id = 3 WHERE id = 7")
        self.backend.scripted_responses = [
            (204, [(ISSUE_CATEGORIES_PREFLIGHT_HEADER, b"approved")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        self.backend.requests.clear()
        output = await self.request(
            front=front, method="GET", path=b"/projects/2/issue_categories.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertNotIn(
            ISSUE_CATEGORIES_PREFLIGHT_HEADER,
            [name for name, _ in self.backend.requests[-1]["headers"]],
        )
        self.assertEqual(0, front.issue_categories_owned_responses)

    async def test_issue_categories_owner_retries_after_bad_approval_or_deadline(self):
        database_path, original, _, front = self.prepare_issue_categories_owner()
        self.backend.scripted_responses = [
            (204, [(ISSUE_CATEGORIES_PREFLIGHT_HEADER, b"rejected")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/projects/2/issue_categories.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))

        def slow_renderer(database, project_id):
            time.sleep(0.35)
            return issue_categories_json(database, project_id)

        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, [(ISSUE_CATEGORIES_PREFLIGHT_HEADER, b"approved")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        with patch("python_front_controller.issue_categories_json", side_effect=slow_renderer):
            output = await self.request(
                front=front, method="GET", path=b"/projects/2/issue_categories.json",
                query=b"", chunks=[b""],
            )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.issue_categories_owned_responses)

    async def test_issue_categories_owner_rejects_ineligible_paths_and_headers(self):
        _, original, _, front = self.prepare_issue_categories_owner()
        for method, path, query, chunks, extra in (
            ("GET", b"/projects/02/issue_categories.json", b"", [b""], []),
            ("GET", b"/projects/0/issue_categories.json", b"", [b""], []),
            ("GET", b"/projects/9223372036854775808/issue_categories.json", b"", [b""], []),
            ("GET", b"/projects/2/issue_categories.xml", b"", [b""], []),
            ("POST", b"/projects/2/issue_categories.json", b"", [b""], []),
            ("GET", b"/projects/2/issue_categories.json", b"unused=1", [b""], []),
            ("GET", b"/projects/2/issue_categories.json", b"", [b"body"], []),
            ("GET", b"/projects/2/issue_categories.json", b"", [b""], [(b"range", b"bytes=0-1")]),
            ("GET", b"/projects/2/issue_categories.json", b"", [b""], [(b"x-redmine-nometa", b"1")]),
        ):
            with self.subTest(method=method, path=path, query=query, extra=extra):
                output = await self.request(
                    front=front, method=method, path=path, query=query,
                    chunks=chunks, headers=[(b"host", b"redmine.example.test"), *extra],
                )
                self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
                self.assertNotIn(
                    ISSUE_CATEGORIES_PREFLIGHT_HEADER,
                    [name for name, _ in self.backend.requests[-1]["headers"]],
                )
        self.assertEqual(0, front.issue_categories_owned_responses)

    async def test_issue_categories_owner_requires_distinct_token_and_safe_database(self):
        database_path, _, token, _ = self.prepare_issue_categories_owner()
        with self.assertRaisesRegex(ValueError, "Owner route tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                issue_status_database=database_path,
                issue_status_owner_mode=True,
                issue_status_owner_token=token,
                issue_categories_database=database_path,
                issue_categories_owner_mode=True,
                issue_categories_owner_token=token,
            )
        with self.assertRaisesRegex(ValueError, "owner database is invalid"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                issue_categories_database=Path(self.directory.name) / "missing.sqlite3",
                issue_categories_owner_mode=True,
                issue_categories_owner_token=token,
            )

    def prepare_roles_owner(self):
        database_path = Path(self.directory.name) / "roles.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, "
                "position INTEGER, name TEXT)"
            )
            database.executemany(
                "INSERT INTO roles VALUES (?, ?, ?, ?)",
                [(1, 0, 1, "Manager"), (2, 0, 2, "Developer"), (4, 1, 3, "Non member")],
            )
        original = b'{"roles":[{"id":1,"name":"Rails extension"}]}'
        self.backend.response_status = 200
        self.backend.response_headers = [(b"content-type", b"application/json")]
        self.backend.response_chunks = [original]
        token = b"synthetic-roles-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            roles_database=database_path,
            roles_owner_mode=True,
            roles_owner_token=token,
        )
        return database_path, original, token, front

    async def test_roles_owner_uses_private_preflight_and_python_bytes(self):
        database_path, _, token, front = self.prepare_roles_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [
            (ROLES_PREFLIGHT_HEADER, b"approved"),
            (b"content-type", b"text/plain"),
            (b"etag", b'"old"'),
            (b"cache-control", b"public"),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/roles.json", query=b"", chunks=[b""],
            headers=[
                (b"host", b"redmine.example.test"),
                (b"x-redmine-api-key", b"synthetic-api-key"),
                (ROLES_PREFLIGHT_HEADER, b"forged"),
            ],
        )
        expected = roles_json(database_path)
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.roles_owned_responses)
        sent = self.backend.requests[-1]["headers"]
        self.assertEqual(
            [(ROLES_PREFLIGHT_HEADER, token)],
            [(name, value) for name, value in sent if name == ROLES_PREFLIGHT_HEADER],
        )
        self.assertIn((b"x-redmine-api-key", b"synthetic-api-key"), sent)
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"no-store"), headers)
        self.assertIn((b"set-cookie", b"session=rails; Secure; HttpOnly"), headers)
        self.assertNotIn(ROLES_PREFLIGHT_HEADER, [name for name, _ in headers])
        self.assertNotIn(b"etag", [name for name, _ in headers])

    async def test_roles_owner_keeps_rails_denial_and_retries_failed_preflight(self):
        _, original, _, front = self.prepare_roles_owner()
        self.backend.response_status = 401
        self.backend.response_headers = [(b"content-length", b"6")]
        self.backend.response_chunks = [b"denied"]
        output = await self.request(
            front=front, method="GET", path=b"/roles.json", query=b"", chunks=[b""],
        )
        self.assertEqual(401, output[0]["status"])
        self.assertEqual(b"denied", b"".join(item.get("body", b"") for item in output[1:]))

        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, [(ROLES_PREFLIGHT_HEADER, b"wrong")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/roles.json", query=b"", chunks=[b""],
        )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertNotIn(
            ROLES_PREFLIGHT_HEADER,
            [name for name, _ in self.backend.requests[-1]["headers"]],
        )
        self.assertEqual(0, front.roles_owned_responses)

    async def test_roles_owner_rejects_unsafe_data_and_ineligible_requests(self):
        database_path, original, _, front = self.prepare_roles_owner()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("UPDATE roles SET position = 1 WHERE id = 2")
        self.backend.scripted_responses = [
            (204, [(ROLES_PREFLIGHT_HEADER, b"approved")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/roles.json", query=b"", chunks=[b""],
        )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.roles_owned_responses)
        for method, path, query, chunks, extra in (
            ("GET", b"/roles.json/", b"", [b""], []),
            ("GET", b"/roles.xml", b"", [b""], []),
            ("GET", b"/roles.json", b"unused=1", [b""], []),
            ("POST", b"/roles.json", b"", [b""], []),
            ("GET", b"/roles.json", b"", [b"body"], []),
            ("GET", b"/roles.json", b"", [b""], [(b"if-none-match", b'"old"')]),
        ):
            with self.subTest(method=method, path=path, query=query, extra=extra):
                output = await self.request(
                    front=front, method=method, path=path, query=query, chunks=chunks,
                    headers=[(b"host", b"redmine.example.test"), *extra],
                )
                self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
                self.assertNotIn(
                    ROLES_PREFLIGHT_HEADER,
                    [name for name, _ in self.backend.requests[-1]["headers"]],
                )

    async def test_roles_owner_rejects_reused_token_and_unsafe_database(self):
        database_path, _, token, _ = self.prepare_roles_owner()
        with self.assertRaisesRegex(ValueError, "Owner route tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                issue_status_database=database_path,
                issue_status_owner_mode=True,
                issue_status_owner_token=token,
                roles_database=database_path,
                roles_owner_mode=True,
                roles_owner_token=token,
            )
        with self.assertRaisesRegex(ValueError, "owner database is invalid"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                roles_database=Path(self.directory.name) / "missing.sqlite3",
                roles_owner_mode=True,
                roles_owner_token=token,
            )

    def prepare_role_detail_owner(self):
        database, original, _, _ = self.prepare_roles_owner()
        with closing(sqlite3.connect(database)) as connection, connection:
            for column in (
                "assignable INTEGER", "issues_visibility TEXT", "time_entries_visibility TEXT",
                "users_visibility TEXT", "permissions TEXT",
            ):
                connection.execute(f"ALTER TABLE roles ADD COLUMN {column}")
            connection.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT)")
            connection.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, admin INTEGER)"
            )
            connection.execute("INSERT INTO settings VALUES (1, 'rest_api_enabled', '1')")
            connection.execute("INSERT INTO users VALUES (3, 'User', 1, 1)")
            connection.execute(
                "UPDATE roles SET assignable = 1, issues_visibility = 'default', "
                "time_entries_visibility = 'all', users_visibility = 'all', "
                "permissions = '- :view_issues' WHERE id = 1"
            )
        token = b"synthetic-role-detail-token-for-tests-only"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            role_detail_database=database, role_detail_owner_mode=True,
            role_detail_owner_token=token,
        )
        approval = [
            (ROLE_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (ROLE_DETAIL_ROLE_ID_HEADER, b"1"),
            (ROLE_DETAIL_ADMIN_ID_HEADER, b"3"),
            (ROLE_DETAIL_DIGEST_HEADER, _role_detail_digest((
                "Manager", True, "default", "all", "all", 1, "view_issues",
            )).encode()),
        ]
        return database, original, token, front, approval

    async def test_role_detail_owner_uses_bound_snapshot_and_private_headers(self):
        database, _, token, front, approval = self.prepare_role_detail_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [*approval, (b"etag", b'"stale"')]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/roles/1.json", query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (ROLE_DETAIL_PREFLIGHT_HEADER, b"forged"),
                     (ROLE_DETAIL_ADMIN_ID_HEADER, b"99")],
        )
        expected = role_detail_json(
            database, 1, expected_role_id=1, expected_admin_id=3,
            expected_digest=approval[-1][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.role_detail_owned_responses)
        self.assertIn((ROLE_DETAIL_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])
        self.assertNotIn(b"etag", [name for name, _ in output[0]["headers"]])

    async def test_role_detail_owner_falls_back_for_changed_or_malformed_approval(self):
        database, original, _, front, approval = self.prepare_role_detail_owner()
        fallback = (200, [(b"content-type", b"application/json")], [original])
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE roles SET name = 'Changed' WHERE id = 1")
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(
            front=front, method="GET", path=b"/roles/1.json", query=b"", chunks=[b""],
        )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.role_detail_owned_responses)
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE roles SET name = 'Manager' WHERE id = 1")
        for bad in (
            [*approval, (ROLE_DETAIL_ADMIN_ID_HEADER, b"3")],
            [(name, b"01" if name == ROLE_DETAIL_ROLE_ID_HEADER else value)
             for name, value in approval],
            [(name, b"F" * 64 if name == ROLE_DETAIL_DIGEST_HEADER else value)
             for name, value in approval],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, bad, [b""]), fallback]
            await self.request(
                front=front, method="GET", path=b"/roles/1.json", query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(0, front.role_detail_owned_responses)

    async def test_role_detail_owner_skips_ineligible_requests_and_colliding_token(self):
        database, _, token, front, _ = self.prepare_role_detail_owner()
        for method, path, query, headers, chunks in (
            ("GET", b"/roles/01.json", b"", [], [b""]),
            ("GET", b"/roles/9223372036854775808.json", b"", [], [b""]),
            ("GET", b"/roles/1.xml", b"", [], [b""]),
            ("GET", b"/roles/1.json", b"callback=x", [], [b""]),
            ("GET", b"/roles/1.json", b"", [(b"range", b"bytes=0-1")], [b""]),
            ("GET", b"/roles/1.json", b"", [(b"x-redmine-nometa", b"1")], [b""]),
            ("GET", b"/roles/1.json", b"", [], [b"body"]),
            ("POST", b"/roles/1.json", b"", [], [b""]),
        ):
            self.backend.requests.clear()
            await self.request(
                front=front, method=method, path=path, query=query, chunks=chunks,
                headers=[(b"host", b"redmine.example.test"), *headers],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(ROLE_DETAIL_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[0]["headers"]
            ])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                roles_database=database, roles_owner_mode=True, roles_owner_token=token,
                role_detail_database=database, role_detail_owner_mode=True,
                role_detail_owner_token=token,
            )

    def prepare_versions_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "versions.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, admin INTEGER);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, identifier TEXT, name TEXT, status INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE versions (
                    id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, description TEXT,
                    status TEXT, effective_date TEXT, sharing TEXT, wiki_page_title TEXT,
                    created_on TEXT, updated_on TEXT
                );
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'User', 1, 1);
                INSERT INTO projects VALUES (1, 'ecookbook', 'Roadmap', 1);
                INSERT INTO enabled_modules VALUES (4, 1, 'issue_tracking');
                INSERT INTO versions VALUES (
                    2, 1, 'Release', NULL, 'open', NULL, 'none', NULL,
                    '2026-12-11 00:00:00', '2026-12-11 00:00:00'
                );
            """)
        digest = _versions_digest((
            1, "ecookbook", "Roadmap", 1, 4, 7, 1,
            2, 1, "Release", None, "open", None, "none", None,
            "2026-12-11T00:00:00Z", "2026-12-11T00:00:00Z",
        ))
        token = b"synthetic-versions-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            versions_database=database, versions_owner_mode=True, versions_owner_token=token,
        )
        approval = [
            (VERSIONS_PREFLIGHT_HEADER, b"approved"),
            (VERSIONS_PROJECT_ID_HEADER, b"1"),
            (VERSIONS_ADMIN_ID_HEADER, b"7"),
            (VERSIONS_DIGEST_HEADER, digest.encode()),
        ]
        return database, token, front, approval

    async def test_versions_owner_uses_bound_snapshot_and_private_headers(self):
        database, token, front, approval = self.prepare_versions_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [*approval, (b"etag", b'"stale"')]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/projects/ecookbook/versions.json",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (VERSIONS_PREFLIGHT_HEADER, b"forged")],
        )
        expected = versions_json(
            database, "ecookbook", expected_project_id=1, expected_admin_id=7,
            expected_digest=approval[-1][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.versions_owned_responses)
        self.assertIn((VERSIONS_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])
        self.assertNotIn(b"etag", [name for name, _ in output[0]["headers"]])

    async def test_versions_owner_falls_back_on_changed_data_or_ineligible_path(self):
        database, token, front, approval = self.prepare_versions_owner()
        fallback = (200, [(b"content-type", b"application/json")], [b'{"versions":[]}'])
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE versions SET name = 'Changed' WHERE id = 2")
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(
            front=front, method="GET", path=b"/projects/ecookbook/versions.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(b'{"versions":[]}', b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.versions_owned_responses)
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE versions SET name = 'Release' WHERE id = 2")
        for bad in (
            [*approval, (VERSIONS_PROJECT_ID_HEADER, b"1")],
            [(name, b"01" if name == VERSIONS_PROJECT_ID_HEADER else value)
             for name, value in approval],
            [(name, b"F" * 64 if name == VERSIONS_DIGEST_HEADER else value)
             for name, value in approval],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, bad, [b""]), fallback]
            await self.request(
                front=front, method="GET", path=b"/projects/ecookbook/versions.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(0, front.versions_owned_responses)
        for method, path, decoded, query, chunks in (
            ("GET", b"/projects/123/versions.json", None, b"", [b""]),
            ("GET", b"/projects/e%63ookbook/versions.json", None, b"", [b""]),
            ("GET", b"/projects/ecookbook/versions.json", "/projects/other/versions.json", b"", [b""]),
            ("GET", b"/projects/ecookbook/versions.json", None, b"page=1", [b""]),
            ("POST", b"/projects/ecookbook/versions.json", None, b"", [b""]),
            ("GET", b"/projects/ecookbook/versions.json", None, b"", [b"body"]),
        ):
            self.backend.requests.clear()
            await self.request(
                front=front, method=method, path=path, decoded_path=decoded,
                query=query, chunks=chunks,
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(VERSIONS_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[0]["headers"]
            ])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                versions_database=database, versions_owner_mode=True, versions_owner_token=token,
                role_detail_database=database, role_detail_owner_mode=True,
                role_detail_owner_token=token,
            )

    def prepare_version_detail_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "version-detail.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, admin INTEGER);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, status INTEGER, is_public INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE custom_values (id INTEGER PRIMARY KEY, customized_type TEXT, customized_id INTEGER);
                CREATE TABLE issues (id INTEGER PRIMARY KEY, fixed_version_id INTEGER);
                CREATE TABLE versions (
                    id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, description TEXT,
                    status TEXT, effective_date TEXT, sharing TEXT, wiki_page_title TEXT,
                    created_on TEXT, updated_on TEXT
                );
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'User', 1, 1);
                INSERT INTO projects VALUES (1, 'Roadmap', 1, 1);
                INSERT INTO enabled_modules VALUES (4, 1, 'issue_tracking');
                INSERT INTO enabled_modules VALUES (5, 1, 'time_tracking');
                INSERT INTO versions VALUES (
                    2, 1, 'Release', NULL, 'open', NULL, 'none', NULL,
                    '2026-12-11 00:00:00', '2026-12-11 00:00:00'
                );
            """)
        digest = _versions_digest((
            2, 1, "Roadmap", 1, 1, 4, 5, 7, "Release", None, "open", None,
            "none", None, "0.0", "0.0",
            "2026-12-11T00:00:00Z", "2026-12-11T00:00:00Z",
        ))
        token = b"synthetic-version-detail-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            version_detail_database=database, version_detail_owner_mode=True,
            version_detail_owner_token=token,
        )
        approval = [
            (VERSION_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (VERSION_DETAIL_VERSION_ID_HEADER, b"2"),
            (VERSION_DETAIL_PROJECT_ID_HEADER, b"1"),
            (VERSION_DETAIL_ADMIN_ID_HEADER, b"7"),
            (VERSION_DETAIL_DIGEST_HEADER, digest.encode()),
        ]
        return database, token, front, approval

    async def test_version_detail_owner_renders_bound_snapshot_and_hides_headers(self):
        database, token, front, approval = self.prepare_version_detail_owner()
        self.backend.response_status = 204
        self.backend.response_headers = approval
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/versions/2.json", query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (VERSION_DETAIL_PREFLIGHT_HEADER, b"forged")],
        )
        expected = version_detail_json(
            database, 2, expected_project_id=1, expected_admin_id=7,
            expected_digest=approval[-1][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.version_detail_owned_responses)
        self.assertIn((VERSION_DETAIL_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

    async def test_version_detail_owner_falls_back_on_race_or_bad_approval(self):
        database, token, front, approval = self.prepare_version_detail_owner()
        fallback = (200, [(b"content-type", b"application/json")], [b'{"version":{}}'])
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("INSERT INTO issues VALUES (10, 2)")
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(
            front=front, method="GET", path=b"/versions/2.json", query=b"", chunks=[b""],
        )
        self.assertEqual(b'{"version":{}}', b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("DELETE FROM issues")
        for bad in (
            [*approval, (VERSION_DETAIL_PROJECT_ID_HEADER, b"1")],
            [(name, b"01" if name == VERSION_DETAIL_VERSION_ID_HEADER else value)
             for name, value in approval],
            [(name, b"3" if name == VERSION_DETAIL_VERSION_ID_HEADER else value)
             for name, value in approval],
            [(name, b"F" * 64 if name == VERSION_DETAIL_DIGEST_HEADER else value)
             for name, value in approval],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, bad, [b""]), fallback]
            await self.request(
                front=front, method="GET", path=b"/versions/2.json", query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
        for method, path, decoded, query, chunks in (
            ("GET", b"/versions/02.json", None, b"", [b""]),
            ("GET", b"/versions/9223372036854775808.json", None, b"", [b""]),
            ("GET", b"/versions/%32.json", None, b"", [b""]),
            ("GET", b"/versions/2.json", "/versions/3.json", b"", [b""]),
            ("GET", b"/versions/2.json", None, b"page=1", [b""]),
            ("POST", b"/versions/2.json", None, b"", [b""]),
            ("GET", b"/versions/2.json", None, b"", [b"body"]),
        ):
            self.backend.requests.clear()
            await self.request(
                front=front, method=method, path=path, decoded_path=decoded,
                query=query, chunks=chunks,
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(VERSION_DETAIL_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[0]["headers"]
            ])
        for name, value in (
            (b"range", b"bytes=0-1"),
            (b"if-none-match", b'"old"'),
            (b"x-redmine-nometa", b"1"),
        ):
            self.backend.requests.clear()
            await self.request(
                front=front, method="GET", path=b"/versions/2.json", query=b"",
                chunks=[b""], headers=[(b"host", b"redmine.example.test"), (name, value)],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(VERSION_DETAIL_PREFLIGHT_HEADER, [
                header for header, _ in self.backend.requests[0]["headers"]
            ])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                versions_database=database, versions_owner_mode=True, versions_owner_token=token,
                version_detail_database=database, version_detail_owner_mode=True,
                version_detail_owner_token=token,
            )

    def prepare_time_entry_detail_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "time-entry-detail.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    admin INTEGER, firstname TEXT, lastname TEXT);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT,
                    status INTEGER, is_public INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE custom_values (id INTEGER PRIMARY KEY, customized_type TEXT,
                    customized_id INTEGER);
                CREATE TABLE issues (id INTEGER PRIMARY KEY, project_id INTEGER);
                CREATE TABLE enumerations (id INTEGER PRIMARY KEY, type TEXT, name TEXT,
                    active INTEGER, project_id INTEGER);
                CREATE TABLE time_entries (id INTEGER PRIMARY KEY, project_id INTEGER,
                    issue_id INTEGER, user_id INTEGER, activity_id INTEGER, hours REAL,
                    comments TEXT, spent_on TEXT, created_on TEXT, updated_on TEXT);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO settings VALUES (2, 'user_format', 'firstname_lastname');
                INSERT INTO users VALUES (7, 'User', 1, 1, 'Redmine', 'Admin');
                INSERT INTO users VALUES (8, 'User', 1, 0, 'A', 'Tester');
                INSERT INTO projects VALUES (1, 'Project', 1, 1);
                INSERT INTO enabled_modules VALUES (4, 1, 'time_tracking');
                INSERT INTO enabled_modules VALUES (5, 1, 'issue_tracking');
                INSERT INTO issues VALUES (9, 1);
                INSERT INTO enumerations VALUES (10, 'TimeEntryActivity', 'Design', 1, NULL);
                INSERT INTO time_entries VALUES (2, 1, 9, 8, 10, 7.65, 'Initial',
                    '2026-12-11', '2026-12-11 00:00:00', '2026-12-11 01:00:00');
            """)
        digest = _time_entry_detail_digest((
            2, 1, "Project", 1, 1, 4, 5, 9, 8, "A", "Tester",
            10, "Design", 7, 459, 765, "Initial", "2026-12-11",
            "2026-12-11T00:00:00Z", "2026-12-11T01:00:00Z",
            "firstname_lastname",
        ))
        token = b"synthetic-time-entry-detail-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            time_entry_detail_database=database, time_entry_detail_owner_mode=True,
            time_entry_detail_owner_token=token,
        )
        approval = [
            (TIME_ENTRY_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (TIME_ENTRY_DETAIL_ENTRY_ID_HEADER, b"2"),
            (TIME_ENTRY_DETAIL_PROJECT_ID_HEADER, b"1"),
            (TIME_ENTRY_DETAIL_ADMIN_ID_HEADER, b"7"),
            (TIME_ENTRY_DETAIL_DIGEST_HEADER, digest.encode()),
        ]
        return database, token, front, approval

    async def test_time_entry_detail_owner_renders_snapshot_and_hides_headers(self):
        database, token, front, approval = self.prepare_time_entry_detail_owner()
        self.backend.response_status = 204
        self.backend.response_headers = approval
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/time_entries/2.json",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (TIME_ENTRY_DETAIL_PREFLIGHT_HEADER, b"forged")],
        )
        expected = time_entry_detail_json(
            database, 2, expected_project_id=1, expected_admin_id=7,
            expected_digest=approval[-1][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.time_entry_detail_owned_responses)
        self.assertIn((TIME_ENTRY_DETAIL_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

    async def test_time_entry_detail_owner_falls_back_on_race_bad_approval_and_plugin(self):
        database, token, front, approval = self.prepare_time_entry_detail_owner()
        fallback = (200, [(b"content-type", b"application/json")], [b'{"time_entry":{}}'])
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE time_entries SET comments = 'Changed' WHERE id = 2")
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(
            front=front, method="GET", path=b"/time_entries/2.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(b'{"time_entry":{}}', b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE time_entries SET comments = 'Initial' WHERE id = 2")
        for bad in (
            [*approval, (TIME_ENTRY_DETAIL_PROJECT_ID_HEADER, b"1")],
            [(name, b"02" if name == TIME_ENTRY_DETAIL_ENTRY_ID_HEADER else value)
             for name, value in approval],
            [(name, b"3" if name == TIME_ENTRY_DETAIL_ENTRY_ID_HEADER else value)
             for name, value in approval],
            [(name, b"F" * 64 if name == TIME_ENTRY_DETAIL_DIGEST_HEADER else value)
             for name, value in approval],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, bad, [b""]), fallback]
            await self.request(
                front=front, method="GET", path=b"/time_entries/2.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(0, front.time_entry_detail_owned_responses)
        for method, path, decoded, query, chunks in (
            ("GET", b"/time_entries/02.json", None, b"", [b""]),
            ("GET", b"/time_entries/9223372036854775808.json", None, b"", [b""]),
            ("GET", b"/time_entries/%32.json", None, b"", [b""]),
            ("GET", b"/time_entries/2.json", "/time_entries/3.json", b"", [b""]),
            ("GET", b"/time_entries/2.json", None, b"include=issue", [b""]),
            ("POST", b"/time_entries/2.json", None, b"", [b""]),
            ("GET", b"/time_entries/2.json", None, b"", [b"body"]),
        ):
            self.backend.requests.clear()
            await self.request(
                front=front, method=method, path=path, decoded_path=decoded,
                query=query, chunks=chunks,
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(TIME_ENTRY_DETAIL_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[0]["headers"]
            ])
        for name, value in (
            (b"range", b"bytes=0-1"),
            (b"if-none-match", b'"old"'),
            (b"x-redmine-nometa", b"1"),
        ):
            self.backend.requests.clear()
            await self.request(
                front=front, method="GET", path=b"/time_entries/2.json",
                query=b"", chunks=[b""],
                headers=[(b"host", b"redmine.example.test"), (name, value)],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(TIME_ENTRY_DETAIL_PREFLIGHT_HEADER, [
                header for header, _ in self.backend.requests[0]["headers"]
            ])
        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        await self.request(
            front=front, method="GET", path=b"/time_entries/2.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.time_entry_detail_owned_responses)
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                time_entry_detail_database=database, time_entry_detail_owner_mode=True,
                time_entry_detail_owner_token=token,
                version_detail_database=database, version_detail_owner_mode=True,
                version_detail_owner_token=token,
            )

    def prepare_membership_detail_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "membership-detail.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    admin INTEGER, firstname TEXT, lastname TEXT);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT,
                    status INTEGER, is_public INTEGER);
                CREATE TABLE members (id INTEGER PRIMARY KEY, project_id INTEGER, user_id INTEGER);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, name TEXT);
                CREATE TABLE member_roles (id INTEGER PRIMARY KEY, member_id INTEGER,
                    role_id INTEGER, inherited_from INTEGER);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO settings VALUES (2, 'user_format', 'firstname_lastname');
                INSERT INTO users VALUES (7, 'User', 1, 1, 'Redmine', 'Admin');
                INSERT INTO users VALUES (8, 'User', 1, 0, 'A', 'Tester');
                INSERT INTO projects VALUES (1, 'Project', 1, 1);
                INSERT INTO members VALUES (2, 1, 8);
                INSERT INTO roles VALUES (9, 0, 'Developer');
                INSERT INTO member_roles VALUES (10, 2, 9, NULL);
            """)
        digest = _membership_detail_digest((
            2, 1, "Project", 1, 1, 8, "A", "Tester", 1,
            10, 9, "Developer", 0, 7, 1, 1, "firstname_lastname",
        ))
        token = b"synthetic-membership-detail-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            membership_detail_database=database, membership_detail_owner_mode=True,
            membership_detail_owner_token=token,
        )
        approval = [
            (MEMBERSHIP_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (MEMBERSHIP_DETAIL_MEMBER_ID_HEADER, b"2"),
            (MEMBERSHIP_DETAIL_PROJECT_ID_HEADER, b"1"),
            (MEMBERSHIP_DETAIL_ADMIN_ID_HEADER, b"7"),
            (MEMBERSHIP_DETAIL_DIGEST_HEADER, digest.encode()),
        ]
        return database, token, front, approval

    async def test_membership_detail_owner_renders_snapshot_and_hides_headers(self):
        database, token, front, approval = self.prepare_membership_detail_owner()
        self.backend.response_status = 204
        self.backend.response_headers = approval
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/memberships/2.json",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (MEMBERSHIP_DETAIL_PREFLIGHT_HEADER, b"forged")],
        )
        expected = membership_detail_json(
            database, 2, expected_project_id=1, expected_admin_id=7,
            expected_digest=approval[-1][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.membership_detail_owned_responses)
        self.assertIn(
            (b"content-type", b"application/json; charset=utf-8"),
            output[0]["headers"],
        )
        self.assertIn((MEMBERSHIP_DETAIL_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

    async def test_membership_detail_owner_falls_back_on_race_bad_approval_and_plugin(self):
        database, token, front, approval = self.prepare_membership_detail_owner()
        fallback = (200, [(b"content-type", b"application/json")], [b'{"membership":{}}'])
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE roles SET name = 'Changed' WHERE id = 9")
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(
            front=front, method="GET", path=b"/memberships/2.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(b'{"membership":{}}', b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE roles SET name = 'Developer' WHERE id = 9")
        for bad in (
            [*approval, (MEMBERSHIP_DETAIL_PROJECT_ID_HEADER, b"1")],
            [(name, b"02" if name == MEMBERSHIP_DETAIL_MEMBER_ID_HEADER else value)
             for name, value in approval],
            [(name, b"3" if name == MEMBERSHIP_DETAIL_MEMBER_ID_HEADER else value)
             for name, value in approval],
            [(name, b"F" * 64 if name == MEMBERSHIP_DETAIL_DIGEST_HEADER else value)
             for name, value in approval],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, bad, [b""]), fallback]
            await self.request(
                front=front, method="GET", path=b"/memberships/2.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(0, front.membership_detail_owned_responses)
        for method, path, decoded, query, chunks in (
            ("GET", b"/memberships/02.json", None, b"", [b""]),
            ("GET", b"/memberships/9223372036854775808.json", None, b"", [b""]),
            ("GET", b"/memberships/%32.json", None, b"", [b""]),
            ("GET", b"/memberships/2.json", "/memberships/3.json", b"", [b""]),
            ("GET", b"/memberships/2.json", None, b"include=roles", [b""]),
            ("POST", b"/memberships/2.json", None, b"", [b""]),
            ("GET", b"/memberships/2.json", None, b"", [b"body"]),
        ):
            self.backend.requests.clear()
            await self.request(
                front=front, method=method, path=path, decoded_path=decoded,
                query=query, chunks=chunks,
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(MEMBERSHIP_DETAIL_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[0]["headers"]
            ])
        for name, value in (
            (b"range", b"bytes=0-1"),
            (b"if-none-match", b'"old"'),
            (b"x-redmine-nometa", b"1"),
        ):
            self.backend.requests.clear()
            await self.request(
                front=front, method="GET", path=b"/memberships/2.json",
                query=b"", chunks=[b""],
                headers=[(b"host", b"redmine.example.test"), (name, value)],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(MEMBERSHIP_DETAIL_PREFLIGHT_HEADER, [
                header for header, _ in self.backend.requests[0]["headers"]
            ])
        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        await self.request(
            front=front, method="GET", path=b"/memberships/2.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.membership_detail_owned_responses)
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                membership_detail_database=database, membership_detail_owner_mode=True,
                membership_detail_owner_token=token,
                version_detail_database=database, version_detail_owner_mode=True,
                version_detail_owner_token=token,
            )
        with self.assertRaisesRegex(ValueError, "database is invalid"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                membership_detail_database=database.with_name("missing.sqlite3"),
                membership_detail_owner_mode=True,
                membership_detail_owner_token=token,
            )
        with patch.dict(os.environ, {"TZ": "Asia/Tokyo"}):
            with self.assertRaisesRegex(ValueError, "timezone must be UTC"):
                PythonFrontController(
                    puma_socket=self.socket_path, public_host="redmine.example.test",
                    membership_detail_database=database,
                    membership_detail_owner_mode=True,
                    membership_detail_owner_token=token,
                )

    def prepare_memberships_index_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "memberships-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    admin INTEGER, firstname TEXT, lastname TEXT);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT,
                    status INTEGER, is_public INTEGER);
                CREATE TABLE members (id INTEGER PRIMARY KEY, project_id INTEGER, user_id INTEGER);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, name TEXT);
                CREATE TABLE member_roles (id INTEGER PRIMARY KEY, member_id INTEGER,
                    role_id INTEGER, inherited_from INTEGER);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO settings VALUES (2, 'user_format', 'firstname_lastname');
                INSERT INTO users VALUES (7, 'User', 1, 1, 'Redmine', 'Admin');
                INSERT INTO users VALUES (8, 'User', 1, 0, 'A', 'Tester');
                INSERT INTO projects VALUES (1, 'Project', 1, 1);
                INSERT INTO members VALUES (2, 1, 8);
                INSERT INTO roles VALUES (9, 0, 'Developer');
                INSERT INTO member_roles VALUES (10, 2, 9, NULL);
            """)
        digest = _memberships_index_digest((
            "memberships-index-v1", 1, "Project", 1, 1, 7, 1, 1,
            "firstname_lastname", 1, 0, 25, 1,
            2, 8, "A", "Tester", 1, 10, 9, "Developer", 0,
        ))
        token = b"synthetic-memberships-index-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            memberships_index_database=database, memberships_index_owner_mode=True,
            memberships_index_owner_token=token,
        )
        approval = [
            (MEMBERSHIPS_INDEX_PREFLIGHT_HEADER, b"approved"),
            (MEMBERSHIPS_INDEX_PROJECT_ID_HEADER, b"1"),
            (MEMBERSHIPS_INDEX_ADMIN_ID_HEADER, b"7"),
            (MEMBERSHIPS_INDEX_DIGEST_HEADER, digest.encode()),
        ]
        return database, token, front, approval

    async def test_memberships_index_owner_renders_and_hides_headers(self):
        database, token, front, approval = self.prepare_memberships_index_owner()
        self.backend.response_status = 204
        self.backend.response_headers = approval
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/projects/1/memberships.json",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (MEMBERSHIPS_INDEX_PREFLIGHT_HEADER, b"forged")],
        )
        expected = memberships_index_json(
            database, 1, expected_admin_id=7, expected_digest=approval[-1][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.memberships_index_owned_responses)
        self.assertIn(
            (b"content-type", b"application/json; charset=utf-8"),
            output[0]["headers"],
        )
        self.assertIn((MEMBERSHIPS_INDEX_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

    async def test_memberships_index_owner_falls_back_for_drift_and_unsupported_requests(self):
        database, token, front, approval = self.prepare_memberships_index_owner()
        fallback = (200, [(b"content-type", b"application/json")], [b'{"memberships":[]}'])
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE roles SET name = 'Changed' WHERE id = 9")
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(
            front=front, method="GET", path=b"/projects/1/memberships.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(b'{"memberships":[]}', b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE roles SET name = 'Developer' WHERE id = 9")
        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        with patch("python_front_controller.memberships_index_json", side_effect=TimeoutError):
            await self.request(
                front=front, method="GET", path=b"/projects/1/memberships.json",
                query=b"", chunks=[b""],
            )
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.memberships_index_owned_responses)
        for bad in (
            [*approval, (MEMBERSHIPS_INDEX_PROJECT_ID_HEADER, b"1")],
            [(name, b"01" if name == MEMBERSHIPS_INDEX_PROJECT_ID_HEADER else value)
             for name, value in approval],
            [(name, b"3" if name == MEMBERSHIPS_INDEX_PROJECT_ID_HEADER else value)
             for name, value in approval],
            [(name, b"F" * 64 if name == MEMBERSHIPS_INDEX_DIGEST_HEADER else value)
             for name, value in approval],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, bad, [b""]), fallback]
            await self.request(
                front=front, method="GET", path=b"/projects/1/memberships.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(0, front.memberships_index_owned_responses)
        for method, path, decoded, query, chunks in (
            ("GET", b"/projects/01/memberships.json", None, b"", [b""]),
            ("GET", b"/projects/9223372036854775808/memberships.json", None, b"", [b""]),
            ("GET", b"/projects/%31/memberships.json", None, b"", [b""]),
            ("GET", b"/projects/1/memberships.json", "/projects/2/memberships.json", b"", [b""]),
            ("GET", b"/projects/1/memberships.json", None, b"limit=1", [b""]),
            ("GET", b"/projects/1/memberships.json", None, b"offset=1", [b""]),
            ("GET", b"/projects/1/memberships.json", None, b"page=2", [b""]),
            ("POST", b"/projects/1/memberships.json", None, b"", [b""]),
            ("GET", b"/projects/1/memberships.json", None, b"", [b"body"]),
        ):
            self.backend.requests.clear()
            await self.request(
                front=front, method=method, path=path, decoded_path=decoded,
                query=query, chunks=chunks,
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(MEMBERSHIPS_INDEX_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[0]["headers"]
            ])
        for name, value in (
            (b"range", b"bytes=0-1"),
            (b"if-none-match", b'"old"'),
            (b"x-redmine-nometa", b"1"),
        ):
            self.backend.requests.clear()
            await self.request(
                front=front, method="GET", path=b"/projects/1/memberships.json",
                query=b"", chunks=[b""],
                headers=[(b"host", b"redmine.example.test"), (name, value)],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(MEMBERSHIPS_INDEX_PREFLIGHT_HEADER, [
                header for header, _ in self.backend.requests[0]["headers"]
            ])
        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        await self.request(
            front=front, method="GET", path=b"/projects/1/memberships.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.memberships_index_owned_responses)
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                memberships_index_database=database, memberships_index_owner_mode=True,
                memberships_index_owner_token=token,
                membership_detail_database=database, membership_detail_owner_mode=True,
                membership_detail_owner_token=token,
            )
        with self.assertRaisesRegex(ValueError, "database is invalid"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                memberships_index_database=database.with_name("missing.sqlite3"),
                memberships_index_owner_mode=True, memberships_index_owner_token=token,
            )
        with patch.dict(os.environ, {"TZ": "Asia/Tokyo"}):
            with self.assertRaisesRegex(ValueError, "timezone must be UTC"):
                PythonFrontController(
                    puma_socket=self.socket_path, public_host="redmine.example.test",
                    memberships_index_database=database, memberships_index_owner_mode=True,
                    memberships_index_owner_token=token,
                )

    def prepare_queries_index_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "queries-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER);
                CREATE TABLE queries (id INTEGER PRIMARY KEY, type TEXT, name TEXT,
                    visibility INTEGER, project_id INTEGER);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO users VALUES (8, 'GroupAnonymous', 1, 'Anonymous users');
                INSERT INTO roles VALUES (9, 2);
                INSERT INTO queries VALUES (11, 'IssueQuery', 'A', 2, NULL);
            """)
        digest = _queries_index_digest((
            "queries-index-v1", 7, "Anonymous", 0, 9, 8, 1, 0, 25,
            "login_required=0", "rest_api_enabled=1", 11, "A", 2, "project:nil",
        ))
        token = b"synthetic-queries-index-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            queries_index_database=database, queries_index_owner_mode=True,
            queries_index_owner_token=token,
        )
        approval = [
            (QUERIES_INDEX_PREFLIGHT_HEADER, b"approved"),
            (QUERIES_INDEX_ANONYMOUS_ID_HEADER, b"7"),
            (QUERIES_INDEX_COUNT_HEADER, b"1"),
            (QUERIES_INDEX_DIGEST_HEADER, digest.encode()),
        ]
        return database, token, front, approval

    async def test_queries_index_owner_bytes_and_private_headers(self):
        database, token, front, approval = self.prepare_queries_index_owner()
        self.backend.response_status = 204
        self.backend.response_headers = approval
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/queries.json", query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (QUERIES_INDEX_PREFLIGHT_HEADER, b"forged")],
        )
        expected = queries_index_json(
            database, expected_anonymous_id=7, expected_count=1,
            expected_digest=approval[-1][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.queries_index_owned_responses)
        self.assertIn((b"content-type", b"application/json; charset=utf-8"),
                      output[0]["headers"])
        expected_etag = b'W/"' + hashlib.sha256(expected).hexdigest()[:32].encode() + b'"'
        self.assertIn((b"etag", expected_etag), output[0]["headers"])
        self.assertIn((QUERIES_INDEX_PREFLIGHT_HEADER, token),
                      self.backend.requests[0]["headers"])
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

    async def test_queries_index_owner_fallbacks_and_validation(self):
        database, token, front, approval = self.prepare_queries_index_owner()
        fallback = (200, [(b"content-type", b"application/json; charset=utf-8")],
                    [b'{"queries":[]}'])
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE queries SET name = 'B' WHERE id = 11")
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(
            front=front, method="GET", path=b"/queries.json", query=b"", chunks=[b""],
        )
        self.assertEqual(b'{"queries":[]}', b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE queries SET name = 'A' WHERE id = 11")
        for bad in (
            [*approval, (QUERIES_INDEX_COUNT_HEADER, b"1")],
            [(name, b"01" if name == QUERIES_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"26" if name == QUERIES_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"F" * 64 if name == QUERIES_INDEX_DIGEST_HEADER else value)
             for name, value in approval],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, bad, [b""]), fallback]
            await self.request(
                front=front, method="GET", path=b"/queries.json", query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
        for method, path, decoded, query, chunks, headers in (
            ("GET", b"/%71ueries.json", None, b"", [b""], []),
            ("GET", b"/queries.json", "/other.json", b"", [b""], []),
            ("GET", b"/queries.json", None, b"type=IssueQuery", [b""], []),
            ("GET", b"/queries.json", None, b"page=2", [b""], []),
            ("GET", b"/queries.json", None, b"limit=1", [b""], []),
            ("GET", b"/queries.json", None, b"offset=1", [b""], []),
            ("GET", b"/queries.json", None, b"nometa=1", [b""], []),
            ("POST", b"/queries.json", None, b"", [b""], []),
            ("GET", b"/queries.json", None, b"", [b"body"], []),
            ("GET", b"/queries.json", None, b"", [b""], [(b"cookie", b"session=1")]),
            ("GET", b"/queries.json", None, b"", [b""], [(b"authorization", b"Basic Zm9v")]),
            ("GET", b"/queries.json", None, b"", [b""], [(b"x-redmine-api-key", b"key")]),
            ("GET", b"/queries.json", None, b"", [b""], [(b"x-redmine-nometa", b"1")]),
            ("GET", b"/queries.json", None, b"", [b""], [(b"if-none-match", b"old")]),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            output = await self.request(
                front=front, method=method, path=path, decoded_path=decoded,
                query=query, chunks=chunks,
                headers=[(b"host", b"redmine.example.test"), *headers],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertEqual(fallback[2][0],
                             b"".join(item.get("body", b"") for item in output[1:]))
            self.assertNotIn(QUERIES_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                queries_index_database=database, queries_index_owner_mode=True,
                queries_index_owner_token=token,
                memberships_index_database=database, memberships_index_owner_mode=True,
                memberships_index_owner_token=token,
            )

    def prepare_empty_search_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "empty-search.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        token = b"synthetic-empty-search-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            empty_search_database=database, empty_search_owner_mode=True,
            empty_search_owner_token=token,
        )
        return database, token, front

    async def test_empty_search_owner_uses_python_body_after_rails_approval(self):
        database, token, front = self.prepare_empty_search_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [
            (EMPTY_SEARCH_PREFLIGHT_HEADER, b"approved"),
            (b"cache-control", b"no-cache"),
            (b"content-length", b"0"),
        ]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/search.json", query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (EMPTY_SEARCH_PREFLIGHT_HEADER, b"forged")],
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(empty_search_json(database),
                         b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.empty_search_owned_responses)
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                      output[0]["headers"])
        expected_etag = b'W/"' + hashlib.sha256(empty_search_json(database)).hexdigest()[:32].encode() + b'"'
        self.assertIn((b"etag", expected_etag), output[0]["headers"])
        self.assertEqual([(EMPTY_SEARCH_PREFLIGHT_HEADER, token)], [
            (name, value) for name, value in self.backend.requests[0]["headers"]
            if name == EMPTY_SEARCH_PREFLIGHT_HEADER
        ])
        self.assertNotIn(EMPTY_SEARCH_PREFLIGHT_HEADER,
                         [name for name, _ in output[0]["headers"]])

    async def test_empty_search_owner_falls_back_on_invalid_approval_or_request(self):
        _, _, front = self.prepare_empty_search_owner()
        fallback = (200, [(b"content-type", b"application/json")],
                    [b'{"results":[]}'])
        for bad in (
            [(EMPTY_SEARCH_PREFLIGHT_HEADER, b"wrong"), (b"cache-control", b"no-cache")],
            [(EMPTY_SEARCH_PREFLIGHT_HEADER, b"approved"),
             (EMPTY_SEARCH_PREFLIGHT_HEADER, b"approved"),
             (b"cache-control", b"no-cache")],
            [(EMPTY_SEARCH_PREFLIGHT_HEADER, b"approved"),
             (b"cache-control", b"public")],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, bad, [b""]), fallback]
            output = await self.request(
                front=front, method="GET", path=b"/search.json", query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(fallback[2][0],
                             b"".join(item.get("body", b"") for item in output[1:]))
        for method, path, query, chunks, headers in (
            ("GET", b"/search.json", b"q=issue", [b""], []),
            ("GET", b"/search.json", b"", [b"body"], []),
            ("POST", b"/search.json", b"", [b""], []),
            ("GET", b"/search.json", b"", [b""], [(b"cookie", b"s=1")]),
            ("GET", b"/search.json", b"", [b""], [(b"authorization", b"Basic x")]),
            ("GET", b"/search.json", b"", [b""], [(b"x-forwarded-user", b"admin")]),
            ("GET", b"/search.json", b"", [b""], [(b"if-none-match", b"old")]),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            output = await self.request(
                front=front, method=method, path=path, query=query, chunks=chunks,
                headers=[(b"host", b"redmine.example.test"), *headers],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertEqual(fallback[2][0],
                             b"".join(item.get("body", b"") for item in output[1:]))
            self.assertNotIn(EMPTY_SEARCH_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])

    async def test_users_detail_owner_private_headers_and_fallbacks(self):
        database = Path(self.directory.name) / "users-detail.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-users-detail-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            users_detail_database=database, users_detail_owner_mode=True,
            users_detail_owner_token=token,
        )
        digest = b"a" * 64
        approval = [
            (b"cache-control", b"no-cache"),
            (USERS_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (USERS_DETAIL_USER_ID_HEADER, b"11"),
            (USERS_DETAIL_ANONYMOUS_ID_HEADER, b"7"),
            (USERS_DETAIL_DIGEST_HEADER, digest),
        ]
        fallback = (200, [(b"content-type", b"application/json; charset=utf-8")],
                    [b'{"user":{"id":11}}'])
        self.backend.scripted_responses = [(204, approval, [b""])]
        with patch("python_front_controller.users_detail_json", return_value=b'{"user":{}}') as render:
            output = await self.request(
                front=front, method="GET", path=b"/users/11.json", query=b"",
                chunks=[b""], headers=[(b"host", b"redmine.example.test"),
                                        (USERS_DETAIL_PREFLIGHT_HEADER, b"forged")],
            )
        self.assertEqual(200, output[0]["status"])
        owned_body = b'{"user":{}}'
        self.assertEqual(owned_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertIn(
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            output[0]["headers"],
        )
        self.assertIn(
            (b"etag", b'W/"' + hashlib.sha256(owned_body).hexdigest()[:32].encode() + b'"'),
            output[0]["headers"],
        )
        self.assertEqual(1, front.users_detail_owned_responses)
        self.assertIn((USERS_DETAIL_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        for name, _ in approval[1:]:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])
        render.assert_called_once_with(
            database, user_id=11, expected_anonymous_id=7,
            expected_digest=digest.decode(),
        )

        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        output = await self.request(
            front=front, method="GET", path=b"/users/11.json", query=b"",
            chunks=[b""],
        )
        self.assertEqual(1, len(self.backend.requests))
        self.assertIn((USERS_DETAIL_PREFLIGHT_HEADER, token),
                      self.backend.requests[0]["headers"])
        self.assertEqual(fallback[2][0], b"".join(
            item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.users_detail_owned_responses)

        for bad_approval in (
            [*approval, (USERS_DETAIL_DIGEST_HEADER, digest)],
            [(name, b"12" if name == USERS_DETAIL_USER_ID_HEADER else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"etag", b'W/"synthetic"')],
            [*approval, (b"last-modified", b"Tue, 01 Jan 2030 00:00:00 GMT")],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, bad_approval, [b""]), fallback]
            output = await self.request(
                front=front, method="GET", path=b"/users/11.json", query=b"",
                chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(fallback[2][0], b"".join(
                item.get("body", b"") for item in output[1:]))

        for path, query, headers in (
            (b"/users/11.json", b"include=memberships", []),
            (b"/users/11.json", b"", [(b"authorization", b"Bearer synthetic")]),
            (b"/users/11.json", b"", [(b"cookie", b"session=synthetic")]),
            (b"/users/11.json", b"", [(b"if-none-match", b"old")]),
            (b"/users/011.json", b"", []),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            await self.request(front=front, method="GET", path=path, query=query,
                               chunks=[b""], headers=[(b"host", b"redmine.example.test"),
                                                      *headers])
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(USERS_DETAIL_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])

    async def test_projects_index_owner_order_headers_and_fallbacks(self):
        database = Path(self.directory.name) / "projects-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-projects-index-owner-token-2026"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            projects_index_database=database, projects_index_owner_mode=True,
            projects_index_owner_token=token,
        )
        digest = b"a" * 64
        approval = [
            (b"cache-control", b"no-cache"),
            (PROJECTS_INDEX_PREFLIGHT_HEADER, b"approved"),
            (PROJECTS_INDEX_IDS_HEADER, b"11,7"),
            (PROJECTS_INDEX_COUNT_HEADER, b"2"),
            (PROJECTS_INDEX_DIGEST_HEADER, digest),
        ]
        fallback = (200, [(b"content-type", b"application/json")],
                    [b'{"projects":[]}'])
        self.backend.scripted_responses = [(204, approval, [b""])]
        owned_body = b'{"projects":[{"id":11},{"id":7}]}'
        with patch("python_front_controller.projects_index_json", return_value=owned_body) as render:
            output = await self.request(
                front=front, method="GET", path=b"/projects.json", query=b"",
                chunks=[b""], headers=[(b"host", b"redmine.example.test"),
                                        (PROJECTS_INDEX_PREFLIGHT_HEADER, b"forged")],
            )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(owned_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                      output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(owned_body).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        self.assertEqual(1, front.projects_index_owned_responses)
        self.assertIn((PROJECTS_INDEX_PREFLIGHT_HEADER, token),
                      self.backend.requests[0]["headers"])
        render.assert_called_once_with(
            database, expected_ids=(11, 7), expected_count=2,
            expected_digest=digest.decode(),
        )
        for header in (PROJECTS_INDEX_PREFLIGHT_HEADER, PROJECTS_INDEX_IDS_HEADER,
                       PROJECTS_INDEX_COUNT_HEADER, PROJECTS_INDEX_DIGEST_HEADER):
            self.assertNotIn(header, [name for name, _ in output[0]["headers"]])

        bad_approvals = (
            [(name, value) for name, value in approval
             if name != PROJECTS_INDEX_IDS_HEADER],
            [(name, value) for name, value in approval
             if name != PROJECTS_INDEX_COUNT_HEADER],
            [(name, b"" if name == PROJECTS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"00" if name == PROJECTS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"11, 7" if name == PROJECTS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"11,11" if name == PROJECTS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"011,7" if name == PROJECTS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"0,7" if name == PROJECTS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"9223372036854775808,7" if name == PROJECTS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"1," * 250 if name == PROJECTS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"1" if name == PROJECTS_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"02" if name == PROJECTS_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"26" if name == PROJECTS_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (PROJECTS_INDEX_IDS_HEADER, b"11,7")],
            [*approval, (PROJECTS_INDEX_COUNT_HEADER, b"2")],
            [*approval, (b"etag", b'W/"synthetic"')],
            [*approval, (b"last-modified", b"Tue, 01 Jan 2030 00:00:00 GMT")],
        )
        for bad in bad_approvals:
            with self.subTest(bad=bad):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(204, bad, [b""]), fallback]
                output = await self.request(
                    front=front, method="GET", path=b"/projects.json", query=b"",
                    chunks=[b""],
                )
                self.assertEqual(2, len(self.backend.requests))
                self.assertEqual(fallback[2][0], b"".join(
                    item.get("body", b"") for item in output[1:]))

        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        await self.request(
            front=front, method="GET", path=b"/projects.json", query=b"",
            chunks=[b""],
        )
        self.assertEqual(1, len(self.backend.requests))

        for method, path, query, headers in (
            ("POST", b"/projects.json", b"", []),
            ("GET", b"/projects.json", b"limit=1", []),
            ("GET", b"/projects.json", b"", [(b"authorization", b"Bearer synthetic")]),
            ("GET", b"/projects.json", b"", [(b"cookie", b"session=synthetic")]),
            ("GET", b"/projects.json", b"", [(b"x-forwarded-user", b"synthetic")]),
            ("GET", b"/projects.json", b"", [(b"forwarded", b"for=192.0.2.1;user=synthetic")]),
            ("GET", b"/projects.json", b"", [(b"if-none-match", b"old")]),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            await self.request(
                front=front, method=method, path=path, query=query, chunks=[b""],
                headers=[(b"host", b"redmine.example.test"), *headers],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(PROJECTS_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])

    async def test_user_detail_projects_index_and_wiki_owners_share_front_safely(self):
        databases = {}
        for kind in ("users", "projects", "wiki", "wiki-detail", "wiki-revision"):
            path = Path(self.directory.name) / f"combined-{kind}.sqlite3"
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
            databases[kind] = path
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        user_token = b"synthetic-users-detail-owner-token-for-tests"
        project_token = b"synthetic-projects-index-owner-token-2026"
        wiki_token = b"synthetic-wiki-index-owner-token-for-tests"
        wiki_detail_token = b"synthetic-wiki-detail-owner-token-for-tests"
        wiki_revision_token = b"synthetic-wiki-revision-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            users_detail_database=databases["users"], users_detail_owner_mode=True,
            users_detail_owner_token=user_token,
            projects_index_database=databases["projects"],
            projects_index_owner_mode=True, projects_index_owner_token=project_token,
            wiki_index_database=databases["wiki"],
            wiki_index_owner_mode=True, wiki_index_owner_token=wiki_token,
            wiki_detail_database=databases["wiki-detail"],
            wiki_detail_owner_mode=True, wiki_detail_owner_token=wiki_detail_token,
            wiki_revision_database=databases["wiki-revision"],
            wiki_revision_owner_mode=True, wiki_revision_owner_token=wiki_revision_token,
        )
        digest = b"a" * 64
        self.backend.scripted_responses = [
            (204, [(b"cache-control", b"no-cache"),
                   (USERS_DETAIL_PREFLIGHT_HEADER, b"approved"),
                   (USERS_DETAIL_USER_ID_HEADER, b"11"),
                   (USERS_DETAIL_ANONYMOUS_ID_HEADER, b"7"),
                   (USERS_DETAIL_DIGEST_HEADER, digest)], [b""]),
            (204, [(b"cache-control", b"no-cache"),
                   (PROJECTS_INDEX_PREFLIGHT_HEADER, b"approved"),
                   (PROJECTS_INDEX_IDS_HEADER, b"11"),
                   (PROJECTS_INDEX_COUNT_HEADER, b"1"),
                   (PROJECTS_INDEX_DIGEST_HEADER, digest)], [b""]),
            (204, [(b"cache-control", b"no-cache"),
                   (WIKI_INDEX_PREFLIGHT_HEADER, b"approved"),
                   (WIKI_INDEX_PROJECT_ID_HEADER, b"1"),
                   (WIKI_INDEX_WIKI_ID_HEADER, b"2"),
                   (WIKI_INDEX_IDS_HEADER, b"3"),
                   (WIKI_INDEX_COUNT_HEADER, b"1"),
                   (WIKI_INDEX_DIGEST_HEADER, digest)], [b""]),
            (204, [(b"cache-control", b"no-cache"),
                   (WIKI_DETAIL_PREFLIGHT_HEADER, b"approved"),
                   (WIKI_DETAIL_PROJECT_ID_HEADER, b"1"),
                   (WIKI_DETAIL_WIKI_ID_HEADER, b"2"),
                   (WIKI_DETAIL_PAGE_ID_HEADER, b"3"),
                   (WIKI_DETAIL_CONTENT_ID_HEADER, b"4"),
                   (WIKI_DETAIL_AUTHOR_ID_HEADER, b"5"),
                   (WIKI_DETAIL_DIGEST_HEADER, digest)], [b""]),
            (204, [(b"cache-control", b"no-cache"),
                   (WIKI_REVISION_PREFLIGHT_HEADER, b"approved"),
                   (WIKI_REVISION_PROJECT_ID_HEADER, b"1"),
                   (WIKI_REVISION_WIKI_ID_HEADER, b"2"),
                   (WIKI_REVISION_PAGE_ID_HEADER, b"3"),
                   (WIKI_REVISION_CONTENT_ID_HEADER, b"4"),
                   (WIKI_REVISION_ROW_ID_HEADER, b"6"),
                   (WIKI_REVISION_VERSION_HEADER, b"2"),
                   (WIKI_REVISION_AUTHOR_ID_HEADER, b"5"),
                   (WIKI_REVISION_DIGEST_HEADER, digest)], [b""]),
        ]
        with patch("python_front_controller.users_detail_json", return_value=b'{"user":{}}') as user_render, \
             patch("python_front_controller.projects_index_json", return_value=b'{"projects":[]}') as project_render, \
             patch("python_front_controller.wiki_index_json", return_value=b'{"wiki_pages":[]}') as wiki_render, \
             patch("python_front_controller.wiki_detail_json", return_value=b'{"wiki_page":{}}') as wiki_detail_render, \
             patch("python_front_controller.wiki_revision_json", return_value=b'{"wiki_page":{"version":2}}') as wiki_revision_render:
            user_output = await self.request(
                front=front, method="GET", path=b"/users/11.json", query=b"", chunks=[b""],
            )
            project_output = await self.request(
                front=front, method="GET", path=b"/projects.json", query=b"", chunks=[b""],
            )
            wiki_output = await self.request(
                front=front, method="GET", path=b"/projects/ecookbook/wiki/index.json",
                query=b"", chunks=[b""],
            )
            wiki_detail_output = await self.request(
                front=front, method="GET",
                path=b"/projects/ecookbook/wiki/CookBook_documentation.json",
                query=b"", chunks=[b""],
            )
            wiki_revision_output = await self.request(
                front=front, method="GET",
                path=b"/projects/ecookbook/wiki/CookBook_documentation/2.json",
                query=b"", chunks=[b""],
            )
        user_render.assert_called_once_with(
            databases["users"], user_id=11, expected_anonymous_id=7,
            expected_digest=digest.decode(),
        )
        project_render.assert_called_once_with(
            databases["projects"], expected_ids=(11,), expected_count=1,
            expected_digest=digest.decode(),
        )
        wiki_render.assert_called_once_with(
            databases["wiki"], project_identifier="ecookbook", expected_project_id=1,
            expected_wiki_id=2, expected_ids=(3,), expected_count=1,
            expected_digest=digest.decode(),
        )
        wiki_detail_render.assert_called_once_with(
            databases["wiki-detail"], project_identifier="ecookbook",
            page_title="CookBook_documentation", expected_project_id=1,
            expected_wiki_id=2, expected_page_id=3, expected_content_id=4,
            expected_author_id=5, expected_digest=digest.decode(),
        )
        wiki_revision_render.assert_called_once_with(
            databases["wiki-revision"], project_identifier="ecookbook",
            page_title="CookBook_documentation", version=2,
            expected_project_id=1, expected_wiki_id=2, expected_page_id=3,
            expected_content_id=4, expected_row_id=6, expected_version=2,
            expected_author_id=5, expected_digest=digest.decode(),
        )
        self.assertEqual((1, 1, 1, 1, 1), (front.users_detail_owned_responses,
                                        front.projects_index_owned_responses,
                                        front.wiki_index_owned_responses,
                                        front.wiki_detail_owned_responses,
                                        front.wiki_revision_owned_responses))
        self.assertEqual(5, len(self.backend.requests))
        self.assertIn((USERS_DETAIL_PREFLIGHT_HEADER, user_token), self.backend.requests[0]["headers"])
        self.assertIn((PROJECTS_INDEX_PREFLIGHT_HEADER, project_token), self.backend.requests[1]["headers"])
        self.assertIn((WIKI_INDEX_PREFLIGHT_HEADER, wiki_token), self.backend.requests[2]["headers"])
        self.assertIn((WIKI_DETAIL_PREFLIGHT_HEADER, wiki_detail_token),
                      self.backend.requests[3]["headers"])
        self.assertIn((WIKI_REVISION_PREFLIGHT_HEADER, wiki_revision_token),
                      self.backend.requests[4]["headers"])
        for output, body in ((user_output, b'{"user":{}}'),
                             (project_output, b'{"projects":[]}'),
                             (wiki_output, b'{"wiki_pages":[]}'),
                             (wiki_detail_output, b'{"wiki_page":{}}'),
                             (wiki_revision_output, b'{"wiki_page":{"version":2}}')):
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                          output[0]["headers"])
            self.assertIn((b"etag", b'W/"' + hashlib.sha256(body).hexdigest()[:32].encode() + b'"'),
                          output[0]["headers"])
            for name in (USERS_DETAIL_PREFLIGHT_HEADER, PROJECTS_INDEX_PREFLIGHT_HEADER,
                         WIKI_INDEX_PREFLIGHT_HEADER, WIKI_DETAIL_PREFLIGHT_HEADER,
                         WIKI_REVISION_PREFLIGHT_HEADER,
                         USERS_DETAIL_DIGEST_HEADER, PROJECTS_INDEX_DIGEST_HEADER,
                         WIKI_INDEX_DIGEST_HEADER, WIKI_DETAIL_DIGEST_HEADER,
                         WIKI_REVISION_DIGEST_HEADER):
                self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

    async def test_wiki_index_owner_approval_and_fallback(self):
        database = Path(self.directory.name) / "wiki-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-wiki-index-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            wiki_index_database=database, wiki_index_owner_mode=True,
            wiki_index_owner_token=token,
        )
        digest = b"a" * 64
        approval = [
            (b"cache-control", b"no-cache"),
            (WIKI_INDEX_PREFLIGHT_HEADER, b"approved"),
            (WIKI_INDEX_PROJECT_ID_HEADER, b"1"),
            (WIKI_INDEX_WIKI_ID_HEADER, b"2"),
            (WIKI_INDEX_IDS_HEADER, b"3,4"),
            (WIKI_INDEX_COUNT_HEADER, b"2"),
            (WIKI_INDEX_DIGEST_HEADER, digest),
        ]
        fallback = (200, [(b"content-type", b"application/json; charset=utf-8")],
                    [b'{"wiki_pages":[]}'])
        path = b"/projects/ecookbook/wiki/index.json"
        self.backend.scripted_responses = [(204, approval, [b""])]
        owned_body = b'{"wiki_pages":[{"title":"Page"}]}'
        with patch("python_front_controller.wiki_index_json", return_value=owned_body) as render:
            output = await self.request(
                front=front, method="GET", path=path, query=b"", chunks=[b""],
                headers=[(b"host", b"redmine.example.test"),
                         (WIKI_INDEX_PREFLIGHT_HEADER, b"forged")],
            )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(owned_body, b"".join(
            item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.wiki_index_owned_responses)
        self.assertIn((WIKI_INDEX_PREFLIGHT_HEADER, token),
                      self.backend.requests[0]["headers"])
        render.assert_called_once_with(
            database, project_identifier="ecookbook", expected_project_id=1,
            expected_wiki_id=2, expected_ids=(3, 4), expected_count=2,
            expected_digest=digest.decode(),
        )
        for name, _ in approval[1:]:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                      output[0]["headers"])

        for changed in (
            [*approval, (WIKI_INDEX_IDS_HEADER, b"3,4")],
            [(name, b"3,3" if name == WIKI_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"0,3" if name == WIKI_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"1" if name == WIKI_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"etag", b'W/"old"')],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, changed, [b""]), fallback]
            output = await self.request(front=front, method="GET", path=path,
                                        query=b"", chunks=[b""])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(fallback[2][0], b"".join(
                item.get("body", b"") for item in output[1:]))
        for bad_path, query, headers in (
            (path, b"page=2", []),
            (path, b"", [(b"forwarded", b"for=synthetic")]),
            (path, b"", [(b"authorization", b"Bearer synthetic")]),
            (path, b"", [(b"cookie", b"session=synthetic")]),
            (path, b"", [(b"if-none-match", b"old")]),
            (b"/projects/1/wiki/index.json", b"", []),
            (b"/projects/%65cookbook/wiki/index.json", b"", []),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            await self.request(front=front, method="GET", path=bad_path,
                               query=query, chunks=[b""],
                               headers=[(b"host", b"redmine.example.test"), *headers])
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(WIKI_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                wiki_index_database=database, wiki_index_owner_mode=True,
                wiki_index_owner_token=token,
                users_detail_database=database, users_detail_owner_mode=True,
                users_detail_owner_token=token,
            )

    async def test_custom_fields_index_owner_approval_and_fallback(self):
        database = Path(self.directory.name) / "custom-fields-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-custom-fields-index-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            custom_fields_index_database=database,
            custom_fields_index_owner_mode=True,
            custom_fields_index_owner_token=token,
        )
        digest = b"a" * 64
        approval = [
            (b"cache-control", b"no-cache"),
            (CUSTOM_FIELDS_INDEX_PREFLIGHT_HEADER, b"approved"),
            (CUSTOM_FIELDS_INDEX_ADMIN_ID_HEADER, b"1"),
            (CUSTOM_FIELDS_INDEX_IDS_HEADER, b"2,3"),
            (CUSTOM_FIELDS_INDEX_COUNT_HEADER, b"2"),
            (CUSTOM_FIELDS_INDEX_DIGEST_HEADER, digest),
        ]
        fallback = (200, [(b"content-type", b"application/json; charset=utf-8")],
                    [b'{"custom_fields":[]}'])
        owned_body = b'{"custom_fields":[{"id":2},{"id":3}]}'
        headers = [(b"host", b"redmine.example.test"),
                   (b"x-redmine-api-key", b"synthetic-api-key"),
                   (CUSTOM_FIELDS_INDEX_PREFLIGHT_HEADER, b"forged")]
        self.backend.scripted_responses = [(204, approval, [b""])]
        with patch("python_front_controller.custom_fields_index_json", return_value=owned_body) as render:
            output = await self.request(
                front=front, method="GET", path=b"/custom_fields.json", query=b"",
                chunks=[b""], headers=headers,
            )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(owned_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.custom_fields_index_owned_responses)
        self.assertIn((CUSTOM_FIELDS_INDEX_PREFLIGHT_HEADER, token),
                      self.backend.requests[0]["headers"])
        self.assertIn((b"x-redmine-api-key", b"synthetic-api-key"),
                      self.backend.requests[0]["headers"])
        render.assert_called_once_with(
            database, expected_admin_id=1, expected_ids=(2, 3),
            expected_count=2, expected_digest=digest.decode(),
        )
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                      output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(owned_body).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        self.assertIn((b"content-length", str(len(owned_body)).encode()),
                      output[0]["headers"])
        self.assertIn((b"content-type", b"application/json; charset=utf-8"),
                      output[0]["headers"])
        for name, _ in approval[1:]:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

        for ids, count in ((b"", b"0"), (b",".join(str(i).encode() for i in range(1, 26)), b"25")):
            self.backend.requests.clear()
            changed = [(name, ids if name == CUSTOM_FIELDS_INDEX_IDS_HEADER else
                        count if name == CUSTOM_FIELDS_INDEX_COUNT_HEADER else value)
                       for name, value in approval]
            self.backend.scripted_responses = [(204, changed, [b""])]
            with patch("python_front_controller.custom_fields_index_json", return_value=owned_body) as render:
                output = await self.request(
                    front=front, method="GET", path=b"/custom_fields.json", query=b"",
                    chunks=[b""], headers=headers,
                )
            self.assertEqual(200, output[0]["status"])
            render.assert_called_once_with(
                database, expected_admin_id=1,
                expected_ids=tuple(int(value) for value in ids.split(b",")) if ids else (),
                expected_count=int(count), expected_digest=digest.decode(),
            )

        malformed = (
            [*approval, (CUSTOM_FIELDS_INDEX_ADMIN_ID_HEADER, b"1")],
            [*approval, (CUSTOM_FIELDS_INDEX_IDS_HEADER, b"2,3")],
            [(name, b"0" if name == CUSTOM_FIELDS_INDEX_ADMIN_ID_HEADER else value)
             for name, value in approval],
            [(name, b"02,3" if name == CUSTOM_FIELDS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"2,2" if name == CUSTOM_FIELDS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b",".join(str(i).encode() for i in range(1, 27))
              if name == CUSTOM_FIELDS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"3" if name == CUSTOM_FIELDS_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"A" * 64 if name == CUSTOM_FIELDS_INDEX_DIGEST_HEADER else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"etag", b'W/"old"')],
            [*approval, (b"last-modified", b"Mon, 01 Jan 2024 00:00:00 GMT")],
        )
        for changed in malformed:
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, changed, [b""]), fallback]
            output = await self.request(
                front=front, method="GET", path=b"/custom_fields.json", query=b"",
                chunks=[b""], headers=headers,
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(fallback[2][0], b"".join(
                item.get("body", b"") for item in output[1:]))
            self.assertNotIn(CUSTOM_FIELDS_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[1]["headers"]])

        with patch("python_front_controller.custom_fields_index_json",
                   side_effect=CustomFieldsRouteUnavailable("changed")):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, approval, [b""]), fallback]
            output = await self.request(
                front=front, method="GET", path=b"/custom_fields.json", query=b"",
                chunks=[b""], headers=headers,
            )
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(fallback[2][0], b"".join(
            item.get("body", b"") for item in output[1:]))

    async def test_custom_fields_index_owner_request_guards(self):
        database = Path(self.directory.name) / "custom-fields-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-custom-fields-index-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            custom_fields_index_database=database,
            custom_fields_index_owner_mode=True,
            custom_fields_index_owner_token=token,
        )
        base_headers = [(b"host", b"redmine.example.test"),
                        (b"x-redmine-api-key", b"synthetic-api-key")]
        fallback = (200, [(b"content-type", b"application/json")],
                    [b'{"custom_fields":[]}'])
        cases = [
            ("GET", b"/custom_fields.json", b"", [b""], None, None),
        ]
        for extra in (
            [(b"x-redmine-api-key", b"second")],
            [(b"authorization", b"Bearer synthetic")],
            [(b"proxy-authorization", b"Basic synthetic")],
            [(b"cookie", b"session=synthetic")],
            [(b"x-redmine-switch-user", b"2")],
            [(b"x-auth-request-user", b"other")],
            [(b"x-remote-user", b"other")],
            [(b"remote-user", b"other")],
            [(b"x-real-ip", b"203.0.113.10")],
            [(b"x-original-url", b"/other.json")],
            [(b"x-rewrite-url", b"/other.json")],
            [(b"forwarded", b"for=synthetic")],
            [(b"x-forwarded-user", b"other")],
            [(b"if-none-match", b'"old"')],
            [(b"range", b"bytes=0-1")],
            [(b"x-redmine-nometa", b"1")],
        ):
            cases.append(("GET", b"/custom_fields.json", b"", [b""], extra, None))
        cases.extend((
            ("POST", b"/custom_fields.json", b"", [b""], [], None),
            ("GET", b"/custom_fields.json", b"page=1", [b""], [], None),
            ("GET", b"/custom_fields.json", b"", [b"body"], [], None),
            ("GET", b"/custom_fields%2ejson", b"", [b""], [], None),
            ("GET", b"/custom_fields.json", b"", [b""], [], "/custom_fields_alias.json"),
        ))
        for method, path, query, chunks, extra, decoded_path in cases:
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            headers = base_headers if extra is None else [*base_headers, *extra]
            if extra is None:
                headers = [(b"host", b"redmine.example.test")]
            await self.request(front=front, method=method, path=path, query=query,
                               chunks=chunks, headers=headers, decoded_path=decoded_path)
            self.assertEqual(1, len(self.backend.requests), (method, path, query, extra))
            self.assertNotIn(CUSTOM_FIELDS_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]],
                             (method, path, query, extra, decoded_path))
        self.assertEqual(0, front.custom_fields_index_owned_responses)

        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                projects_index_database=database, projects_index_owner_mode=True,
                projects_index_owner_token=token,
                custom_fields_index_database=database,
                custom_fields_index_owner_mode=True,
                custom_fields_index_owner_token=token,
            )

    async def test_users_index_owner_approval_and_fallback(self):
        database = Path(self.directory.name) / "users-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-users-index-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            users_index_database=database, users_index_owner_mode=True,
            users_index_owner_token=token,
        )
        approval = [
            (b"cache-control", b"no-cache"),
            (USERS_INDEX_PREFLIGHT_HEADER, b"approved"),
            (USERS_INDEX_ADMIN_ID_HEADER, b"1"),
            (USERS_INDEX_IDS_HEADER, b"1,2"),
            (USERS_INDEX_COUNT_HEADER, b"2"),
            (USERS_INDEX_OFFSET_HEADER, b"0"),
            (USERS_INDEX_LIMIT_HEADER, b"25"),
            (USERS_INDEX_DIGEST_HEADER, b"a" * 64),
        ]
        fallback = (200, [(b"content-type", b"application/json; charset=utf-8")],
                    [b'{"users":[]}'])
        owned_body = b'{"users":[{"id":1},{"id":2}],"total_count":2,"offset":0,"limit":25}'
        headers = [(b"host", b"redmine.example.test"),
                   (b"x-redmine-api-key", b"synthetic-api-key"),
                   (USERS_INDEX_PREFLIGHT_HEADER, b"forged")]
        self.backend.scripted_responses = [(204, approval, [b""])]
        with patch("python_front_controller.users_index_json", return_value=owned_body) as render:
            output = await self.request(
                front=front, method="GET", path=b"/users.json", query=b"",
                chunks=[b""], headers=headers,
            )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(owned_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.users_index_owned_responses)
        self.assertIn((USERS_INDEX_PREFLIGHT_HEADER, token),
                      self.backend.requests[0]["headers"])
        self.assertIn((b"x-redmine-api-key", b"synthetic-api-key"),
                      self.backend.requests[0]["headers"])
        render.assert_called_once_with(
            database, expected_admin_id=1, expected_ids=(1, 2),
            expected_count=2, expected_offset=0, expected_limit=25,
            expected_digest="a" * 64,
        )
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                      output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(owned_body).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        for name, _ in approval[1:]:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

        full_ids = b",".join(str(value).encode() for value in range(1, 26))
        full_approval = [
            (name, full_ids if name == USERS_INDEX_IDS_HEADER else
             b"25" if name == USERS_INDEX_COUNT_HEADER else value)
            for name, value in approval
        ]
        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, full_approval, [b""])]
        with patch("python_front_controller.users_index_json", return_value=owned_body) as render:
            output = await self.request(
                front=front, method="GET", path=b"/users.json", query=b"",
                chunks=[b""], headers=headers,
            )
        self.assertEqual(200, output[0]["status"])
        render.assert_called_once_with(
            database, expected_admin_id=1, expected_ids=tuple(range(1, 26)),
            expected_count=25, expected_offset=0, expected_limit=25,
            expected_digest="a" * 64,
        )

        malformed = (
            [*approval, (USERS_INDEX_ADMIN_ID_HEADER, b"1")],
            [(name, b"0" if name == USERS_INDEX_ADMIN_ID_HEADER else value)
             for name, value in approval],
            [(name, b"01,2" if name == USERS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"1,1" if name == USERS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"3" if name == USERS_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"0" if name == USERS_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"26" if name == USERS_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b",".join(str(value).encode() for value in range(1, 27))
              if name == USERS_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"1" if name == USERS_INDEX_OFFSET_HEADER else value)
             for name, value in approval],
            [(name, b"100" if name == USERS_INDEX_LIMIT_HEADER else value)
             for name, value in approval],
            [(name, b"A" * 64 if name == USERS_INDEX_DIGEST_HEADER else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"etag", b'W/"old"')],
        )
        for changed in malformed:
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, changed, [b""]), fallback]
            output = await self.request(
                front=front, method="GET", path=b"/users.json", query=b"",
                chunks=[b""], headers=headers,
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(fallback[2][0], b"".join(
                item.get("body", b"") for item in output[1:]))
            self.assertNotIn(USERS_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[1]["headers"]])

        with patch("python_front_controller.users_index_json",
                   side_effect=UsersIndexRouteUnavailable("changed")):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, approval, [b""]), fallback]
            output = await self.request(
                front=front, method="GET", path=b"/users.json", query=b"",
                chunks=[b""], headers=headers,
            )
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(fallback[2][0], b"".join(item.get("body", b"") for item in output[1:]))

    async def test_users_index_owner_request_guards(self):
        database = Path(self.directory.name) / "users-index-guards.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-users-index-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            users_index_database=database, users_index_owner_mode=True,
            users_index_owner_token=token,
        )
        base_headers = [(b"host", b"redmine.example.test"),
                        (b"x-redmine-api-key", b"synthetic-api-key")]
        fallback = (200, [(b"content-type", b"application/json")], [b'{"users":[]}'])
        cases = [("GET", b"/users.json", b"", [b""], None, None)]
        for extra in (
            [(b"x-redmine-api-key", b"second")],
            [(b"authorization", b"Bearer synthetic")],
            [(b"proxy-authorization", b"Basic synthetic")],
            [(b"cookie", b"session=synthetic")],
            [(b"x-redmine-switch-user", b"2")],
            [(b"x-auth-request-user", b"other")],
            [(b"x-remote-user", b"other")],
            [(b"remote-user", b"other")],
            [(b"x-real-ip", b"203.0.113.10")],
            [(b"x-original-url", b"/other.json")],
            [(b"x-rewrite-url", b"/other.json")],
            [(b"forwarded", b"for=synthetic")],
            [(b"x-forwarded-user", b"other")],
            [(b"if-none-match", b'"old"')],
            [(b"range", b"bytes=0-1")],
            [(b"x-redmine-nometa", b"1")],
        ):
            cases.append(("GET", b"/users.json", b"", [b""], extra, None))
        cases.extend((
            ("POST", b"/users.json", b"", [b""], [], None),
            ("GET", b"/users.json", b"status=1", [b""], [], None),
            ("GET", b"/users.json", b"", [b"body"], [], None),
            ("GET", b"/users%2ejson", b"", [b""], [], None),
            ("GET", b"/users.json", b"", [b""], [], "/users_alias.json"),
        ))
        for method, path, query, chunks, extra, decoded_path in cases:
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            headers = base_headers if extra is None else [*base_headers, *extra]
            if extra is None:
                headers = [(b"host", b"redmine.example.test")]
            await self.request(front=front, method=method, path=path, query=query,
                               chunks=chunks, headers=headers, decoded_path=decoded_path)
            self.assertEqual(1, len(self.backend.requests), (method, path, query, extra))
            self.assertNotIn(USERS_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]],
                             (method, path, query, extra, decoded_path))
        self.assertEqual(0, front.users_index_owned_responses)

        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                users_index_database=database, users_index_owner_mode=True,
                users_index_owner_token=token,
                custom_fields_index_database=database,
                custom_fields_index_owner_mode=True,
                custom_fields_index_owner_token=token,
            )

    def prepare_issue_index_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "issue-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        token = b"synthetic-issue-index-owner-token-for-tests"
        with patch("python_front_controller.issue_index_certified_json") as render:
            front = PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                issue_index_database=database, issue_index_owner_mode=True,
                issue_index_owner_token=token,
            )
        return database, token, front, render

    @staticmethod
    def issue_index_approval(ids):
        return [
            (b"cache-control", b"no-cache"),
            (ISSUE_INDEX_PREFLIGHT_HEADER, b"approved"),
            (ISSUE_INDEX_IDS_HEADER, b",".join(str(value).encode() for value in ids)),
            (ISSUE_INDEX_COUNT_HEADER, str(len(ids)).encode()),
            (ISSUE_INDEX_ANONYMOUS_ID_HEADER, b"3"),
            (ISSUE_INDEX_ROLE_ID_HEADER, b"4"),
            (ISSUE_INDEX_DIGEST_HEADER, b"a" * 64),
        ]

    async def test_issue_index_owner_binds_empty_one_and_full_pages(self):
        database, token, front, render = self.prepare_issue_index_owner()
        for ids in ((), (7,), tuple(range(25, 0, -1))):
            with self.subTest(count=len(ids)):
                body = json.dumps(
                    {"issues": [{"id": value} for value in ids],
                     "total_count": len(ids), "offset": 0, "limit": 25},
                    separators=(",", ":"),
                ).encode()
                render.return_value = body
                render.reset_mock()
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    (204, self.issue_index_approval(ids), [b""])
                ]
                output = await self.request(
                    front=front, method="GET", path=ISSUE_INDEX_JSON_PATH,
                    query=b"", chunks=[b""],
                    headers=[(b"host", b"redmine.example.test"),
                             (ISSUE_INDEX_PREFLIGHT_HEADER, b"forged")],
                )
                self.assertEqual(200, output[0]["status"])
                self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
                self.assertEqual(1, len(self.backend.requests))
                self.assertIn((ISSUE_INDEX_PREFLIGHT_HEADER, token),
                              self.backend.requests[0]["headers"])
                self.assertNotIn((ISSUE_INDEX_PREFLIGHT_HEADER, b"forged"),
                                 self.backend.requests[0]["headers"])
                render.assert_called_once_with(
                    database, expected_ids=ids, expected_count=len(ids),
                    expected_anonymous_id=3, expected_role_id=4,
                    expected_digest="a" * 64,
                )
                headers = output[0]["headers"]
                self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
                self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), headers)
                expected_etag = b'W/"' + hashlib.sha256(body).hexdigest()[:32].encode() + b'"'
                self.assertIn((b"etag", expected_etag), headers)
                self.assertNotIn(b"set-cookie", [name for name, _ in headers])
                for name, _ in self.issue_index_approval(ids)[1:]:
                    self.assertNotIn(name, [header for header, _ in headers])
        self.assertEqual(3, front.issue_index_owned_responses)

    async def test_issue_index_owner_retries_bad_approval_and_snapshot_drift(self):
        _, token, front, render = self.prepare_issue_index_owner()
        approval = self.issue_index_approval((7,))
        rails_body = b'{"issues":[{"id":7,"subject":"Rails"}]}'
        fallback = (
            200, [(b"content-type", b"application/json; charset=utf-8"),
                  (b"cache-control", b"max-age=0, private, must-revalidate"),
                  (b"set-cookie", b"session=rails; Secure")], [rails_body],
        )
        changed = [
            [*approval, (ISSUE_INDEX_COUNT_HEADER, b"1")],
            [(name, b"01" if name == ISSUE_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"2" if name == ISSUE_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"7,7" if name == ISSUE_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"01" if name == ISSUE_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"0" if name == ISSUE_INDEX_ROLE_ID_HEADER else value)
             for name, value in approval],
            [(name, b"A" * 64 if name == ISSUE_INDEX_DIGEST_HEADER else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"etag", b'W/"old"')],
            [*approval, (b"set-cookie", b"session=unexpected")],
            [*approval, (b"content-length", b"1")],
        ]
        for headers in changed:
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, headers, [b""]), fallback]
            output = await self.request(
                front=front, method="GET", path=ISSUE_INDEX_JSON_PATH,
                query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertIn((b"set-cookie", b"session=rails; Secure"), output[0]["headers"])
            self.assertIn((ISSUE_INDEX_PREFLIGHT_HEADER, token),
                          self.backend.requests[0]["headers"])
            self.assertNotIn(ISSUE_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[1]["headers"]])
        render.side_effect = IssueIndexShadowUnavailable("changed snapshot")
        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(
            front=front, method="GET", path=ISSUE_INDEX_JSON_PATH,
            query=b"", chunks=[b""],
        )
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.issue_index_owned_responses)

    async def test_issue_index_owner_excludes_unsupported_requests_and_can_roll_back(self):
        database, token, front, _ = self.prepare_issue_index_owner()
        fallback = (200, [(b"content-type", b"application/json")], [b'{"issues":[]}'])
        cases = (
            ("GET", b"/%69ssues.json", None, b"", [b""], []),
            ("GET", ISSUE_INDEX_JSON_PATH, "/other.json", b"", [b""], []),
            ("GET", ISSUE_INDEX_JSON_PATH, None, b"limit=1", [b""], []),
            ("POST", ISSUE_INDEX_JSON_PATH, None, b"", [b""], []),
            ("GET", ISSUE_INDEX_JSON_PATH, None, b"", [b"body"], []),
            ("GET", ISSUE_INDEX_JSON_PATH, None, b"", [b""], [(b"cookie", b"session=1")]),
            ("GET", ISSUE_INDEX_JSON_PATH, None, b"", [b""], [(b"authorization", b"Basic Zm9v")]),
            ("GET", ISSUE_INDEX_JSON_PATH, None, b"", [b""], [(b"proxy-authorization", b"Basic Zm9v")]),
            ("GET", ISSUE_INDEX_JSON_PATH, None, b"", [b""], [(b"x-redmine-api-key", b"key")]),
            ("GET", ISSUE_INDEX_JSON_PATH, None, b"", [b""], [(b"x-redmine-nometa", b"1")]),
            ("GET", ISSUE_INDEX_JSON_PATH, None, b"", [b""], [(b"x-forwarded-for", b"203.0.113.1")]),
            ("GET", ISSUE_INDEX_JSON_PATH, None, b"", [b""], [(b"if-none-match", b"old")]),
        )
        for method, path, decoded, query, chunks, extra in cases:
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            output = await self.request(
                front=front, method=method, path=path, decoded_path=decoded,
                query=query, chunks=chunks,
                headers=[(b"host", b"redmine.example.test"), *extra],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertEqual(fallback[2][0],
                             b"".join(item.get("body", b"") for item in output[1:]))
            self.assertNotIn(ISSUE_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])
        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        rolled_back = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            issue_index_database=database, issue_index_owner_mode=False,
        )
        await self.request(
            front=rolled_back, method="GET", path=ISSUE_INDEX_JSON_PATH,
            query=b"", chunks=[b""],
        )
        self.assertEqual(1, len(self.backend.requests))
        self.assertNotIn(ISSUE_INDEX_PREFLIGHT_HEADER,
                         [name for name, _ in self.backend.requests[0]["headers"]])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                issue_index_database=database, issue_index_owner_mode=True,
                issue_index_owner_token=token,
                issue_detail_database=database, issue_detail_owner_mode=True,
                issue_detail_owner_token=token,
            )

    async def test_issue_index_owner_preserves_ordinary_plugin_response_once(self):
        _, _, front, render = self.prepare_issue_index_owner()
        rails_body = b'{"issues":[{"id":7,"subject":"Plugin"}]}'
        headers = [(b"content-type", b"application/json; charset=utf-8"),
                   (b"cache-control", b"private"),
                   (b"set-cookie", b"plugin=1; Secure")]
        self.backend.scripted_responses = [(200, headers, [rails_body])]
        output = await self.request(
            front=front, method="GET", path=ISSUE_INDEX_JSON_PATH,
            query=b"", chunks=[b""],
        )
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertIn((b"set-cookie", b"plugin=1; Secure"), output[0]["headers"])
        render.assert_not_called()
        self.assertEqual(0, front.issue_index_owned_responses)

    def prepare_attachment_metadata_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "attachment-metadata.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        token = b"synthetic-attachment-metadata-token-for-tests"
        with patch("python_front_controller.attachment_metadata_certified_json") as render:
            front = PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                attachment_metadata_database=database,
                attachment_metadata_owner_mode=True,
                attachment_metadata_owner_token=token,
            )
        return database, token, front, render

    @staticmethod
    def attachment_metadata_approval(*, digest=b"a" * 64):
        return [
            (b"cache-control", b"private, no-store"),
            (b"content-security-policy", b"default-src 'self'"),
            (b"strict-transport-security", b"max-age=31536000"),
            (ATTACHMENT_METADATA_PREFLIGHT_HEADER, b"approved"),
            (ATTACHMENT_METADATA_PREFIX + b"attachment-id", b"7"),
            (ATTACHMENT_METADATA_PREFIX + b"project-id", b"3"),
            (ATTACHMENT_METADATA_PREFIX + b"anonymous-id", b"2"),
            (ATTACHMENT_METADATA_PREFIX + b"role-id", b"5"),
            (ATTACHMENT_METADATA_PREFIX + b"origin", b"https://redmine.example.test"),
            (ATTACHMENT_METADATA_PREFIX + b"digest", digest),
        ]

    async def test_attachment_metadata_owner_uses_two_rails_approvals(self):
        database, token, front, render = self.prepare_attachment_metadata_owner()
        path = b"/attachments/7.json"
        body = b'{"attachment":{"id":7}}'
        render.return_value = body
        approval = self.attachment_metadata_approval()
        self.backend.scripted_responses = [(204, approval, [b""]), (204, approval, [b""])]
        output = await self.request(
            front=front, method="GET", path=path, query=b"", chunks=[b""],
            headers=[
                (b"host", b"redmine.example.test"),
                (ATTACHMENT_METADATA_PREFLIGHT_HEADER, b"forged"),
                (ATTACHMENT_METADATA_PREFIX + b"digest", b"0" * 64),
                (ATTACHMENT_METADATA_PREFIX + b"unknown", b"forged"),
            ],
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        for request in self.backend.requests:
            self.assertIn((ATTACHMENT_METADATA_PREFLIGHT_HEADER, token), request["headers"])
            self.assertFalse(any(
                name.startswith(ATTACHMENT_METADATA_PREFIX) and
                (name, value) != (ATTACHMENT_METADATA_PREFLIGHT_HEADER, token)
                for name, value in request["headers"]
            ))
        render.assert_called_once_with(
            database, attachment_id=7, trusted_origin="https://redmine.example.test",
            approval={
                "X-Redmine-Python-Attachment-Metadata-" + field: value
                for field, value in (
                    ("Preflight", "approved"), ("Attachment-ID", "7"),
                    ("Project-ID", "3"), ("Anonymous-ID", "2"),
                    ("Role-ID", "5"), ("Origin", "https://redmine.example.test"),
                    ("Digest", "a" * 64),
                )
            },
        )
        self.assertIn((b"content-security-policy", b"default-src 'self'"), output[0]["headers"])
        self.assertIn((b"strict-transport-security", b"max-age=31536000"), output[0]["headers"])
        self.assertIn(
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            output[0]["headers"],
        )
        self.assertFalse(any(name.startswith(ATTACHMENT_METADATA_PREFIX)
                             for name, _ in output[0]["headers"]))
        self.assertEqual(1, front.attachment_metadata_owned_responses)

    async def test_attachment_metadata_owner_preserves_plugin_and_changed_approval_fallback(self):
        _, _, front, render = self.prepare_attachment_metadata_owner()
        path = b"/attachments/7.json"
        plugin = (
            200,
            [(b"content-type", b"application/json"),
             (b"set-cookie", b"plugin=one; Secure"),
             (ATTACHMENT_METADATA_PREFIX + b"digest", b"private-value")],
            [b'{"attachment":{"id":7,"plugin":true}}'],
        )
        self.backend.scripted_responses = [plugin]
        output = await self.request(front=front, method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(plugin[2][0], b"".join(item.get("body", b"") for item in output[1:]))
        self.assertIn((b"set-cookie", b"plugin=one; Secure"), output[0]["headers"])
        self.assertFalse(any(name.startswith(ATTACHMENT_METADATA_PREFIX)
                             for name, _ in output[0]["headers"]))
        render.assert_not_called()

        self.backend.requests.clear()
        approval = self.attachment_metadata_approval()
        changed = self.attachment_metadata_approval(digest=b"b" * 64)
        render.return_value = b'{"attachment":{"id":7}}'
        self.backend.scripted_responses = [
            (204, approval, [b""]), (204, changed, [b""]), plugin,
        ]
        output = await self.request(front=front, method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(3, len(self.backend.requests))
        self.assertNotIn(ATTACHMENT_METADATA_PREFLIGHT_HEADER,
                         [name for name, _ in self.backend.requests[2]["headers"]])
        self.assertEqual(plugin[2][0], b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.attachment_metadata_owned_responses)

        self.backend.requests.clear()
        render.side_effect = AttachmentMetadataShadowUnavailable("changed snapshot")
        self.backend.scripted_responses = [(204, approval, [b""]), plugin]
        output = await self.request(front=front, method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(plugin[2][0], b"".join(item.get("body", b"") for item in output[1:]))

    async def test_attachment_metadata_native_204_uses_one_callback_per_response(self):
        _, _, front, render = self.prepare_attachment_metadata_owner()
        path = b"/attachments/7.json"
        native = (204, [(b"cache-control", b"no-store")], [b""])
        self.backend.scripted_responses = [native]
        output = await self.request(front=front, method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(204, output[0]["status"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.attachment_metadata_owned_responses)
        render.assert_not_called()

        self.backend.requests.clear()
        render.return_value = b'{"attachment":{"id":7}}'
        self.backend.scripted_responses = [
            (204, self.attachment_metadata_approval(), [b""]), native,
        ]
        output = await self.request(front=front, method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(204, output[0]["status"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.attachment_metadata_owned_responses)
        self.assertFalse(any(name.startswith(ATTACHMENT_METADATA_PREFIX)
                             for name, _ in output[0]["headers"]))

    async def test_attachment_metadata_owner_rejects_unsupported_requests(self):
        database, token, front, render = self.prepare_attachment_metadata_owner()
        fallback = (200, [(b"content-type", b"application/json")], [b'{"attachment":{"id":7}}'])
        cases = (
            ("GET", b"/attachments/07.json", b"", [b""], []),
            ("GET", b"/attachments/7.json", b"sort=desc", [b""], []),
            ("POST", b"/attachments/7.json", b"", [b""], []),
            ("GET", b"/attachments/7.json", b"", [b"body"], []),
            ("GET", b"/attachments/7.json", b"", [b""], [(b"cookie", b"session=1")]),
            ("GET", b"/attachments/7.json", b"", [b""], [(b"authorization", b"Basic Zm9v")]),
            ("GET", b"/attachments/7.json", b"", [b""], [(b"x-redmine-api-key", b"key")]),
            ("GET", b"/attachments/7.json", b"", [b""], [(b"if-none-match", b"old")]),
        )
        for method, path, query, chunks, extra in cases:
            with self.subTest(method=method, path=path, extra=extra):
                self.backend.requests.clear()
                self.backend.scripted_responses = [fallback]
                output = await self.request(
                    front=front, method=method, path=path, query=query,
                    chunks=chunks, headers=[(b"host", b"redmine.example.test"), *extra],
                )
                self.assertEqual(1, len(self.backend.requests))
                self.assertNotIn(ATTACHMENT_METADATA_PREFLIGHT_HEADER,
                                 [name for name, _ in self.backend.requests[0]["headers"]])
                self.assertEqual(fallback[2][0], b"".join(item.get("body", b"") for item in output[1:]))
        render.assert_not_called()
        disabled = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            attachment_metadata_database=database, attachment_metadata_owner_mode=False,
        )
        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        await self.request(front=disabled, method="GET", path=b"/attachments/7.json",
                           query=b"", chunks=[b""])
        self.assertNotIn(ATTACHMENT_METADATA_PREFLIGHT_HEADER,
                         [name for name, _ in self.backend.requests[0]["headers"]])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                files_index_database=database, files_index_owner_mode=True,
                files_index_owner_token=token,
                attachment_metadata_database=database, attachment_metadata_owner_mode=True,
                attachment_metadata_owner_token=token,
            )

    async def test_attachment_metadata_owner_rejects_malformed_rails_approval(self):
        _, _, front, render = self.prepare_attachment_metadata_owner()
        approval = self.attachment_metadata_approval()
        fallback = (200, [(b"content-type", b"application/json")],
                    [b'{"attachment":{"id":7,"rails":true}}'])
        cases = (
            [*approval, (ATTACHMENT_METADATA_PREFIX + b"digest", b"a" * 64)],
            [*approval, (ATTACHMENT_METADATA_PREFIX + b"unknown", b"value")],
            [(name, b"https://other.example.test" if name == ATTACHMENT_METADATA_PREFIX + b"origin"
              else value) for name, value in approval],
            [(name, b"0" if name == ATTACHMENT_METADATA_PREFIX + b"project-id"
              else value) for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"set-cookie", b"unexpected=1")],
            [*approval, (b"etag", b'W/"stale"')],
        )
        for bad in cases:
            with self.subTest(bad=bad):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(204, bad, [b""]), fallback]
                output = await self.request(
                    front=front, method="GET", path=b"/attachments/7.json",
                    query=b"", chunks=[b""],
                )
                self.assertEqual(2, len(self.backend.requests))
                self.assertEqual(fallback[2][0],
                                 b"".join(item.get("body", b"") for item in output[1:]))
        render.assert_not_called()
        self.assertEqual(0, front.attachment_metadata_owned_responses)

    def prepare_project_issue_index_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "project-issue-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        token = b"synthetic-project-issue-index-token-for-tests"
        with patch("python_front_controller.project_issue_index_certified_json") as render:
            front = PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                project_issue_index_database=database,
                project_issue_index_owner_mode=True,
                project_issue_index_owner_token=token,
            )
        return database, token, front, render

    @staticmethod
    def project_issue_index_approval(ids):
        prefix = PROJECT_ISSUE_INDEX_PREFIX
        return [
            (b"cache-control", b"no-cache"),
            (prefix + b"preflight", b"approved"),
            (prefix + b"project-id", b"2"),
            (prefix + b"project-identifier", b"onlinestore"),
            (prefix + b"ids", b",".join(str(value).encode() for value in ids)),
            (prefix + b"count", str(len(ids)).encode()),
            (prefix + b"anonymous-id", b"3"),
            (prefix + b"role-id", b"4"),
            (prefix + b"digest", b"a" * 64),
        ]

    async def test_project_issue_index_owner_uses_two_approvals_and_owned_headers(self):
        database, token, front, render = self.prepare_project_issue_index_owner()
        path = b"/projects/onlinestore/issues.json"
        for ids in ((), (7,), tuple(range(25, 0, -1))):
            with self.subTest(count=len(ids)):
                body = json.dumps(
                    {"issues": [{"id": value} for value in ids],
                     "total_count": len(ids), "offset": 0, "limit": 25},
                    separators=(",", ":"),
                ).encode()
                render.return_value = body
                render.reset_mock()
                self.backend.requests.clear()
                approval = self.project_issue_index_approval(ids)
                self.backend.scripted_responses = [(204, approval, [b""]), (204, approval, [b""])]
                output = await self.request(
                    front=front, method="GET", path=path, query=b"", chunks=[b""],
                    headers=[(b"host", b"redmine.example.test"),
                             (PROJECT_ISSUE_INDEX_PREFLIGHT_HEADER, b"forged")],
                )
                self.assertEqual(200, output[0]["status"])
                self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
                self.assertEqual(2, len(self.backend.requests))
                for request in self.backend.requests:
                    self.assertIn((PROJECT_ISSUE_INDEX_PREFLIGHT_HEADER, token), request["headers"])
                    self.assertNotIn((PROJECT_ISSUE_INDEX_PREFLIGHT_HEADER, b"forged"),
                                     request["headers"])
                render.assert_called_once_with(
                    database, project_identifier="onlinestore", expected_project_id=2,
                    expected_ids=ids, expected_count=len(ids),
                    expected_anonymous_id=3, expected_role_id=4,
                    expected_digest="a" * 64,
                )
                headers = output[0]["headers"]
                self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
                self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), headers)
                expected_etag = b'W/"' + hashlib.sha256(body).hexdigest()[:32].encode() + b'"'
                self.assertIn((b"etag", expected_etag), headers)
                self.assertFalse(any(name.startswith(PROJECT_ISSUE_INDEX_PREFIX)
                                     for name, _ in headers))
        self.assertEqual(3, front.project_issue_index_owned_responses)

    async def test_project_issue_index_owner_falls_back_on_changed_approval_and_plugin(self):
        _, _, front, render = self.prepare_project_issue_index_owner()
        path = b"/projects/onlinestore/issues.json"
        approval = self.project_issue_index_approval((7,))
        changed = [(name, b"b" * 64 if name.endswith(b"digest") else value)
                   for name, value in approval]
        rails_body = b'{"issues":[{"id":7,"subject":"Rails"}]}'
        fallback = (200, [(b"content-type", b"application/json; charset=utf-8"),
                          (b"set-cookie", b"plugin=1; Secure")], [rails_body])
        render.return_value = b'{"issues":[{"id":7,"subject":"Python"}]}'
        self.backend.scripted_responses = [
            (204, approval, [b""]), (204, changed, [b""]), fallback,
        ]
        output = await self.request(front=front, method="GET", path=path,
                                    query=b"", chunks=[b""])
        self.assertEqual(3, len(self.backend.requests))
        self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertIn((b"set-cookie", b"plugin=1; Secure"), output[0]["headers"])

        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        output = await self.request(front=front, method="GET", path=path,
                                    query=b"", chunks=[b""])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.project_issue_index_owned_responses)

    async def test_project_issue_index_owner_does_not_repeat_normal_rails_204(self):
        _, _, front, render = self.prepare_project_issue_index_owner()
        path = b"/projects/onlinestore/issues.json"
        normal = (204, [(b"cache-control", b"no-store"),
                        (b"x-plugin-callback", b"once")], [b""])

        self.backend.scripted_responses = [normal]
        output = await self.request(front=front, method="GET", path=path,
                                    query=b"", chunks=[b""])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(204, output[0]["status"])
        self.assertIn((b"x-plugin-callback", b"once"), output[0]["headers"])
        render.assert_not_called()

        self.backend.requests.clear()
        approval = self.project_issue_index_approval((7,))
        render.return_value = b'{"issues":[{"id":7}]}'
        self.backend.scripted_responses = [(204, approval, [b""]), normal]
        output = await self.request(front=front, method="GET", path=path,
                                    query=b"", chunks=[b""])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(204, output[0]["status"])
        self.assertIn((b"x-plugin-callback", b"once"), output[0]["headers"])
        self.assertEqual(0, front.project_issue_index_owned_responses)

    async def test_project_issue_index_owner_rejects_bad_approval_and_renderer_failure(self):
        _, _, front, render = self.prepare_project_issue_index_owner()
        path = b"/projects/onlinestore/issues.json"
        approval = self.project_issue_index_approval((7,))
        rails_body = b'{"issues":[{"id":7,"subject":"Rails"}]}'
        fallback = (200, [(b"content-type", b"application/json")], [rails_body])
        malformed = (
            [*approval, (PROJECT_ISSUE_INDEX_PREFIX + b"count", b"1")],
            [(name, b"other" if name.endswith(b"project-identifier") else value)
             for name, value in approval],
            [(name, b"26" if name.endswith(b"count") else value)
             for name, value in approval],
            [*approval, (b"etag", b'W/"stale"')],
        )
        for headers in malformed:
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, headers, [b""]), fallback]
            output = await self.request(front=front, method="GET", path=path,
                                        query=b"", chunks=[b""])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
        render.assert_not_called()

        render.side_effect = ProjectIssueIndexOwnerUnavailable("changed")
        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(front=front, method="GET", path=path,
                                    query=b"", chunks=[b""])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))

        render.side_effect = None
        render.return_value = b'{"issues":[{"id":7,"subject":"Python"}]}'
        denied = (403, [(b"content-type", b"application/json")], [b'{"error":"denied"}'])
        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, approval, [b""]), denied]
        output = await self.request(front=front, method="GET", path=path,
                                    query=b"", chunks=[b""])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(denied[2][0], b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.project_issue_index_owned_responses)

    async def test_project_issue_index_owner_rejects_unsupported_requests(self):
        _, _, front, render = self.prepare_project_issue_index_owner()
        path = b"/projects/onlinestore/issues.json"
        fallback = (200, [(b"content-type", b"application/json")], [b'{"issues":[]}'])
        cases = (
            ("GET", path, b"limit=1", [b""], []),
            ("POST", path, b"", [b""], []),
            ("GET", path, b"", [b"body"], []),
            ("GET", path, b"", [b""], [(b"cookie", b"session=1")]),
            ("GET", path, b"", [b""], [(b"x-redmine-api-key", b"key")]),
            ("GET", path, b"", [b""], [(b"if-none-match", b"old")]),
            ("GET", b"/projects/%6fnlinestore/issues.json", b"", [b""], []),
        )
        for method, requested_path, query, chunks, extra in cases:
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            await self.request(
                front=front, method=method, path=requested_path,
                query=query, chunks=chunks,
                headers=[(b"host", b"redmine.example.test"), *extra],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(PROJECT_ISSUE_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])
        render.assert_not_called()

    def prepare_files_index_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "files-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        token = b"synthetic-files-index-owner-token-for-tests"
        with patch("python_front_controller.files_index_certified_json") as render:
            front = PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                files_index_database=database, files_index_owner_mode=True,
                files_index_owner_token=token,
            )
        return database, token, front, render

    @staticmethod
    def files_index_approval(ids, *, digest=b"a" * 64):
        return [
            (b"cache-control", b"private, no-store"),
            (FILES_INDEX_PREFLIGHT_HEADER, b"approved"),
            (FILES_INDEX_PREFIX + b"ids", b",".join(str(value).encode() for value in ids)),
            (FILES_INDEX_PREFIX + b"count", str(len(ids)).encode()),
            (FILES_INDEX_PREFIX + b"project-id", b"7"),
            (FILES_INDEX_PREFIX + b"anonymous-id", b"3"),
            (FILES_INDEX_PREFIX + b"role-id", b"4"),
            (FILES_INDEX_PREFIX + b"origin", b"https://redmine.example.test"),
            (FILES_INDEX_PREFIX + b"digest", digest),
        ]

    async def test_files_index_owner_binds_zero_one_and_full_sets(self):
        database, token, front, render = self.prepare_files_index_owner()
        path = b"/projects/7/files.json"
        for ids in ((), (11,), tuple(range(11, 36))):
            with self.subTest(count=len(ids)):
                body = json.dumps(
                    {"files": [{"id": value} for value in ids]},
                    separators=(",", ":"),
                ).encode()
                render.return_value = body
                render.reset_mock()
                self.backend.requests.clear()
                approval = self.files_index_approval(ids)
                self.backend.scripted_responses = [
                    (204, approval, [b""]), (204, approval, [b""])
                ]
                output = await self.request(
                    front=front, method="GET", path=path, query=b"", chunks=[b""],
                    headers=[
                        (b"host", b"redmine.example.test"),
                        (FILES_INDEX_PREFLIGHT_HEADER, b"forged"),
                        (FILES_INDEX_PREFIX + b"ids", b"999"),
                        (FILES_INDEX_PREFIX + b"digest", b"0" * 64),
                        (FILES_INDEX_PREFIX + b"origin", b"https://wrong.example.test"),
                        (FILES_INDEX_PREFIX + b"unknown", b"forged"),
                    ],
                )
                self.assertEqual(200, output[0]["status"])
                self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
                self.assertEqual(2, len(self.backend.requests))
                for request in self.backend.requests:
                    self.assertIn((FILES_INDEX_PREFLIGHT_HEADER, token), request["headers"])
                    self.assertEqual(
                        {b"x-forwarded-proto", b"x-forwarded-host",
                         b"x-forwarded-port", b"x-forwarded-for"},
                        {name for name, _ in request["headers"] if name.startswith(b"x-forwarded-")},
                    )
                    self.assertFalse(any(
                        name.startswith(FILES_INDEX_PREFIX) and
                        (name, value) != (FILES_INDEX_PREFLIGHT_HEADER, token)
                        for name, value in request["headers"]
                    ))
                render.assert_called_once_with(
                    database, project_id=7, trusted_origin="https://redmine.example.test",
                    approval={
                        "X-Redmine-Python-Files-Index-" + field: value.decode()
                        for field, value in (
                            ("Preflight", b"approved"),
                            ("IDs", b",".join(str(value).encode() for value in ids)),
                            ("Count", str(len(ids)).encode()),
                            ("Project-ID", b"7"), ("Anonymous-ID", b"3"),
                            ("Role-ID", b"4"),
                            ("Origin", b"https://redmine.example.test"),
                            ("Digest", b"a" * 64),
                        )
                    },
                )
                expected_etag = b'W/"' + hashlib.sha256(body).hexdigest()[:32].encode() + b'"'
                self.assertIn((b"etag", expected_etag), output[0]["headers"])
                self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), output[0]["headers"])
                self.assertNotIn(b"set-cookie", [name for name, _ in output[0]["headers"]])
                self.assertFalse(any(name.startswith(FILES_INDEX_PREFIX) for name, _ in output[0]["headers"]))
        self.assertEqual(3, front.files_index_owned_responses)

    async def test_files_index_owner_falls_back_once_or_passes_plugin_response(self):
        _, token, front, render = self.prepare_files_index_owner()
        path = b"/projects/7/files.json"
        approval = self.files_index_approval((11,))
        plugin = (
            200,
            [(b"content-type", b"application/json"),
             (b"set-cookie", b"plugin=one; Secure"),
             (FILES_INDEX_PREFIX + b"digest", b"private-value")],
            [b'{"files":[{"id":11,"plugin":true}]}'],
        )
        self.backend.scripted_responses = [plugin]
        with patch.object(front, "_json_candidate", side_effect=AssertionError("Rails fallback was transformed")):
            output = await self.request(front=front, method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(plugin[2][0], b"".join(item.get("body", b"") for item in output[1:]))
        self.assertIn((b"set-cookie", b"plugin=one; Secure"), output[0]["headers"])
        self.assertFalse(any(name.startswith(FILES_INDEX_PREFIX) for name, _ in output[0]["headers"]))
        render.assert_not_called()

        render.return_value = b'{"files":[{"id":11}]}'
        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, approval, [b""]), plugin]
        with patch.object(front, "_json_candidate", side_effect=AssertionError("Rails fallback was transformed")):
            output = await self.request(front=front, method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(plugin[2][0], b"".join(item.get("body", b"") for item in output[1:]))
        self.assertFalse(any(name.startswith(FILES_INDEX_PREFIX) for name, _ in output[0]["headers"]))
        self.assertIn((FILES_INDEX_PREFLIGHT_HEADER, token), self.backend.requests[1]["headers"])

    async def test_files_index_owner_retries_changed_approval_and_snapshot(self):
        _, _, front, render = self.prepare_files_index_owner()
        path = b"/projects/7/files.json"
        approval = self.files_index_approval((11,))
        fallback = (200, [(b"content-type", b"application/json")], [b'{"files":[]}'])
        render.return_value = b'{"files":[{"id":11}]}'
        changed = [
            [*approval, (FILES_INDEX_PREFIX + b"ids", b"11")],
            [*approval, (FILES_INDEX_PREFIX + b"unknown", b"value")],
            [(name, b"https://wrong.example.test" if name == FILES_INDEX_PREFIX + b"origin" else value)
             for name, value in approval],
            [(name, b"8" if name == FILES_INDEX_PREFIX + b"project-id" else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"set-cookie", b"unexpected=1")],
            [*approval, (b"etag", b'W/"stale"')],
        ]
        for bad in changed:
            with self.subTest(bad=bad):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(204, bad, [b""]), fallback]
                output = await self.request(front=front, method="GET", path=path, query=b"", chunks=[b""])
                self.assertEqual(2, len(self.backend.requests))
                self.assertEqual(fallback[2][0], b"".join(item.get("body", b"") for item in output[1:]))
        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, approval, [b""]), (204, self.files_index_approval((11,), digest=b"b" * 64), [b""]), fallback
        ]
        output = await self.request(front=front, method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(3, len(self.backend.requests))
        self.assertIn(FILES_INDEX_PREFLIGHT_HEADER,
                      [name for name, _ in self.backend.requests[1]["headers"]])
        self.assertNotIn(FILES_INDEX_PREFLIGHT_HEADER,
                         [name for name, _ in self.backend.requests[2]["headers"]])
        self.assertEqual(fallback[2][0], b"".join(item.get("body", b"") for item in output[1:]))
        render.side_effect = FilesIndexShadowUnavailable("changed snapshot")
        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(front=front, method="GET", path=path, query=b"", chunks=[b""])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(fallback[2][0], b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.files_index_owned_responses)

    async def test_files_index_owner_keeps_26_and_unsupported_requests_on_rails(self):
        database, token, front, render = self.prepare_files_index_owner()
        fallback = (200, [(b"content-type", b"application/json"),
                          (b"etag", b'W/"rails"')], [b'{"files":[]}'])
        cases = (
            ("GET", b"/projects/7/files.json", None, b"", [b""], []),
            ("GET", b"/projects/07/files.json", None, b"", [b""], []),
            ("GET", b"/projects/7/files.json", "/other.json", b"", [b""], []),
            ("GET", b"/projects/7/files.json", None, b"sort=filename", [b""], []),
            ("POST", b"/projects/7/files.json", None, b"", [b""], []),
            ("GET", b"/projects/7/files.json", None, b"", [b"payload"], []),
            ("GET", b"/projects/7/files.json", None, b"", [b""], [(b"cookie", b"session=1")]),
            ("GET", b"/projects/7/files.json", None, b"", [b""], [(b"authorization", b"Basic Zm9v")]),
            ("GET", b"/projects/7/files.json", None, b"", [b""], [(b"x-redmine-api-key", b"key")]),
            ("GET", b"/projects/7/files.json", None, b"", [b""], [(b"x-forwarded-host", b"attacker.test")]),
            ("GET", b"/projects/7/files.json", None, b"", [b""], [(b"if-none-match", b"old")]),
        )
        for position, (method, path, decoded, query, chunks, extra) in enumerate(cases):
            with self.subTest(position=position):
                self.backend.requests.clear()
                self.backend.scripted_responses = [fallback]
                output = await self.request(
                    front=front, method=method, path=path, decoded_path=decoded,
                    query=query, chunks=chunks,
                    headers=[(b"host", b"redmine.example.test"), *extra],
                )
                self.assertEqual(1, len(self.backend.requests))
                self.assertEqual(fallback[2][0], b"".join(item.get("body", b"") for item in output[1:]))
                if position == 0:
                    self.assertIn((FILES_INDEX_PREFLIGHT_HEADER, token),
                                  self.backend.requests[0]["headers"])
                else:
                    self.assertNotIn(FILES_INDEX_PREFLIGHT_HEADER,
                                     [name for name, _ in self.backend.requests[0]["headers"]])
        render.assert_not_called()
        self.assertEqual(0, front.files_index_owned_responses)

        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        disabled = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            files_index_database=database, files_index_owner_mode=False,
        )
        await self.request(front=disabled, method="GET", path=b"/projects/7/files.json",
                           query=b"", chunks=[b""])
        self.assertEqual(1, len(self.backend.requests))
        self.assertNotIn(FILES_INDEX_PREFLIGHT_HEADER,
                         [name for name, _ in self.backend.requests[0]["headers"]])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                files_index_database=database, files_index_owner_mode=True,
                files_index_owner_token=token,
                issue_index_database=database, issue_index_owner_mode=True,
                issue_index_owner_token=token,
            )

    def prepare_news_global_index_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "news-global-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        token = b"synthetic-news-global-index-owner-token-for-tests"
        with patch("python_front_controller.news_global_index_certified_json") as render:
            front = PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                news_global_index_database=database,
                news_global_index_owner_mode=True,
                news_global_index_owner_token=token,
            )
        return database, token, front, render

    @staticmethod
    def news_global_index_approval(ids):
        return [
            (b"cache-control", b"private, no-store"),
            (NEWS_GLOBAL_INDEX_PREFLIGHT_HEADER, b"approved"),
            (NEWS_GLOBAL_INDEX_IDS_HEADER, b",".join(str(value).encode() for value in ids)),
            (NEWS_GLOBAL_INDEX_COUNT_HEADER, str(len(ids)).encode()),
            (NEWS_GLOBAL_INDEX_PROJECT_ID_HEADER, b"1" if ids else b"0"),
            (NEWS_GLOBAL_INDEX_ANONYMOUS_ID_HEADER, b"3"),
            (NEWS_GLOBAL_INDEX_GROUP_ID_HEADER, b"5"),
            (NEWS_GLOBAL_INDEX_ROLE_ID_HEADER, b"4"),
            (NEWS_GLOBAL_INDEX_ROLE_DIGEST_HEADER, b"b" * 64),
            (NEWS_GLOBAL_INDEX_DIGEST_HEADER, b"a" * 64),
        ]

    async def test_news_global_index_owner_requires_two_identical_preflights(self):
        database, token, front, render = self.prepare_news_global_index_owner()
        for ids in ((), (7,), tuple(range(25, 0, -1))):
            with self.subTest(count=len(ids)):
                body = json.dumps({"news": [{"id": value} for value in ids]}, separators=(",", ":")).encode()
                approval = self.news_global_index_approval(ids)
                render.return_value = body
                render.reset_mock()
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    (204, [*approval, (b"content-security-policy", b"default-src 'none'")], [b""]),
                    (204, [*approval, (b"content-security-policy", b"default-src 'self'")], [b""]),
                ]
                output = await self.request(
                    front=front, method="GET", path=NEWS_GLOBAL_INDEX_JSON_PATH,
                    query=b"", chunks=[b""],
                )
                self.assertEqual(200, output[0]["status"])
                self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
                self.assertEqual(2, len(self.backend.requests))
                for request in self.backend.requests:
                    self.assertIn((NEWS_GLOBAL_INDEX_PREFLIGHT_HEADER, token), request["headers"])
                render.assert_called_once_with(
                    database, expected_ids=ids, expected_count=len(ids),
                    expected_project_id=1 if ids else 0,
                    expected_anonymous_id=3, expected_group_id=5,
                    expected_role_id=4, expected_role_digest="b" * 64,
                    expected_digest="a" * 64,
                )
                headers = output[0]["headers"]
                expected_etag = b'W/"' + hashlib.sha256(body).hexdigest()[:32].encode() + b'"'
                self.assertIn((b"etag", expected_etag), headers)
                self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), headers)
                self.assertIn((b"content-security-policy", b"default-src 'self'"), headers)
                self.assertNotIn((b"content-security-policy", b"default-src 'none'"), headers)
                self.assertFalse(any(name.startswith(NEWS_GLOBAL_INDEX_HEADER_PREFIX) for name, _ in headers))
        self.assertEqual(3, front.news_global_index_owned_responses)

    async def test_news_global_index_owner_falls_back_on_drift_and_plugin_response(self):
        _, token, front, render = self.prepare_news_global_index_owner()
        approval = self.news_global_index_approval((7,))
        rails_body = b'{"news":[{"id":7,"title":"Plugin"}]}'
        fallback = (200, [(b"content-type", b"application/json"),
                          (b"set-cookie", b"plugin=1; Secure")], [rails_body])
        for second in (
            (204, [(name, b"c" * 64 if name == NEWS_GLOBAL_INDEX_DIGEST_HEADER else value)
                   for name, value in approval], [b""]),
            (204, [*approval, (NEWS_GLOBAL_INDEX_DIGEST_HEADER, b"a" * 64)], [b""]),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, approval, [b""]), second, fallback]
            output = await self.request(front=front, method="GET", path=NEWS_GLOBAL_INDEX_JSON_PATH,
                                        query=b"", chunks=[b""])
            self.assertEqual(3, len(self.backend.requests))
            self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertNotIn(NEWS_GLOBAL_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[-1]["headers"]])
        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        with patch.object(front, "_json_candidate", side_effect=AssertionError("fallback was promoted")):
            output = await self.request(front=front, method="GET", path=NEWS_GLOBAL_INDEX_JSON_PATH,
                                        query=b"", chunks=[b""])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertIn((b"set-cookie", b"plugin=1; Secure"), output[0]["headers"])
        self.assertIn((NEWS_GLOBAL_INDEX_PREFLIGHT_HEADER, token), self.backend.requests[-1]["headers"])
        self.assertEqual(0, front.news_global_index_owned_responses)
        self.assertEqual(3, render.call_count)
        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        with patch.object(front, "_json_candidate", side_effect=AssertionError("fallback was promoted")):
            output = await self.request(front=front, method="GET", path=NEWS_GLOBAL_INDEX_JSON_PATH,
                                        query=b"", chunks=[b""])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertIn((b"set-cookie", b"plugin=1; Secure"), output[0]["headers"])
        self.assertEqual(3, render.call_count)

    async def test_news_global_index_owner_rejects_client_prefix_and_bad_approval(self):
        database, _, front, render = self.prepare_news_global_index_owner()
        rails_body = b'{"news":[]}'
        fallback = (200, [(b"content-type", b"application/json"),
                          (NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"unknown", b"secret")], [rails_body])
        cases = (
            (NEWS_GLOBAL_INDEX_JSON_PATH, b"", [(NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"unknown", b"forged")]),
            (NEWS_GLOBAL_INDEX_JSON_PATH, b"", [(NEWS_GLOBAL_INDEX_IDS_HEADER, b"7")]),
            (NEWS_GLOBAL_INDEX_JSON_PATH, b"limit=1", []),
            (NEWS_GLOBAL_INDEX_JSON_PATH, b"", [(b"authorization", b"Bearer synthetic")]),
            (NEWS_GLOBAL_INDEX_JSON_PATH, b"", [(b"x-forwarded-for", b"203.0.113.1")]),
            (b"/projects/1/news.json", b"", []),
        )
        for path, query, extra in cases:
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            output = await self.request(front=front, method="GET", path=path,
                                        query=query, chunks=[b""],
                                        headers=[(b"host", b"redmine.example.test"), *extra])
            self.assertEqual(1, len(self.backend.requests))
            self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertFalse(any(name.startswith(NEWS_GLOBAL_INDEX_HEADER_PREFIX)
                                 for name, _ in self.backend.requests[0]["headers"]))
            self.assertFalse(any(name.startswith(NEWS_GLOBAL_INDEX_HEADER_PREFIX)
                                 for name, _ in output[0]["headers"]))
        for changed in (
            [*self.news_global_index_approval((7,)),
             (NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"unknown", b"unexpected")],
            [*self.news_global_index_approval((7,)),
             (NEWS_GLOBAL_INDEX_IDS_HEADER, b"7")],
            [(name, b"26" if name == NEWS_GLOBAL_INDEX_COUNT_HEADER else value)
             for name, value in self.news_global_index_approval((7,))],
            [(name, b"7,7" if name == NEWS_GLOBAL_INDEX_IDS_HEADER else value)
             for name, value in self.news_global_index_approval((7,))],
            [(name, b"6" if name == NEWS_GLOBAL_INDEX_ROLE_ID_HEADER else value)
             for name, value in self.news_global_index_approval((7,))],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in self.news_global_index_approval((7,))],
            [*self.news_global_index_approval((7,)), (b"content-length", b"1")],
            [*self.news_global_index_approval((7,)), (b"set-cookie", b"unexpected=1")],
            [*self.news_global_index_approval((7,)), (b"etag", b'W/"unexpected"')],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, changed, [b""]), fallback]
            output = await self.request(front=front, method="GET", path=NEWS_GLOBAL_INDEX_JSON_PATH,
                                        query=b"", chunks=[b""])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
        render.side_effect = NewsGlobalIndexShadowUnavailable("changed snapshot")
        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, self.news_global_index_approval((7,)), [b""]), fallback]
        output = await self.request(front=front, method="GET", path=NEWS_GLOBAL_INDEX_JSON_PATH,
                                    query=b"", chunks=[b""])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.news_global_index_owned_responses)
        rolled_back = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            news_global_index_database=database, news_global_index_owner_mode=False,
        )
        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        await self.request(front=rolled_back, method="GET", path=NEWS_GLOBAL_INDEX_JSON_PATH,
                           query=b"", chunks=[b""])
        self.assertEqual(1, len(self.backend.requests))
        self.assertNotIn(NEWS_GLOBAL_INDEX_PREFLIGHT_HEADER,
                         [name for name, _ in self.backend.requests[0]["headers"]])
        combined = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            news_global_index_database=database, news_global_index_owner_mode=True,
            news_global_index_owner_token=b"distinct-global-news-token-for-tests-123",
            news_index_database=database, news_index_owner_mode=True,
            news_index_owner_token=b"distinct-project-news-token-for-tests-123",
        )
        headers = [(b"host", b"redmine.example.test")]
        self.assertEqual("news_global_index", combined._owned_json_request(
            "GET", NEWS_GLOBAL_INDEX_JSON_PATH, b"", False, headers).kind)
        self.assertEqual("news_index", combined._owned_json_request(
            "GET", b"/projects/1/news.json", b"", False, headers).kind)

    def prepare_time_entry_index_owner(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        database = Path(self.directory.name) / "time-entry-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        token = b"synthetic-time-entry-index-owner-token-for-tests"
        with patch("python_front_controller.time_entry_index_certified_json") as render:
            front = PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                time_entry_index_database=database, time_entry_index_owner_mode=True,
                time_entry_index_owner_token=token,
            )
        return database, token, front, render

    @staticmethod
    def time_entry_index_approval(ids):
        return [
            (b"cache-control", b"no-cache"),
            (TIME_ENTRY_INDEX_PREFLIGHT_HEADER, b"approved"),
            (TIME_ENTRY_INDEX_IDS_HEADER, b",".join(str(value).encode() for value in ids)),
            (TIME_ENTRY_INDEX_COUNT_HEADER, str(len(ids)).encode()),
            (TIME_ENTRY_INDEX_ANONYMOUS_ID_HEADER, b"3"),
            (TIME_ENTRY_INDEX_ROLE_ID_HEADER, b"4"),
            (TIME_ENTRY_INDEX_DIGEST_HEADER, b"a" * 64),
        ]

    async def test_time_entry_index_owner_binds_empty_one_and_full_pages(self):
        database, token, front, render = self.prepare_time_entry_index_owner()
        self.assertEqual(
            b"x-redmine-python-time-entry-index-preflight",
            TIME_ENTRY_INDEX_PREFLIGHT_HEADER,
        )
        self.assertEqual(
            (
                b"x-redmine-python-time-entry-index-ids",
                b"x-redmine-python-time-entry-index-count",
                b"x-redmine-python-time-entry-index-anonymous-id",
                b"x-redmine-python-time-entry-index-role-id",
                b"x-redmine-python-time-entry-index-digest",
            ),
            (
                TIME_ENTRY_INDEX_IDS_HEADER, TIME_ENTRY_INDEX_COUNT_HEADER,
                TIME_ENTRY_INDEX_ANONYMOUS_ID_HEADER, TIME_ENTRY_INDEX_ROLE_ID_HEADER,
                TIME_ENTRY_INDEX_DIGEST_HEADER,
            ),
        )
        for ids in ((), (7,), tuple(range(1, 26))):
            with self.subTest(count=len(ids)):
                body = json.dumps(
                    {"time_entries": [{"id": value} for value in ids],
                     "total_count": len(ids), "offset": 0, "limit": 25},
                    separators=(",", ":"),
                ).encode()
                render.return_value = body
                render.reset_mock()
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    (204, self.time_entry_index_approval(ids), [b""])
                ]
                output = await self.request(
                    front=front, method="GET", path=TIME_ENTRY_INDEX_JSON_PATH,
                    query=b"", chunks=[b""],
                    headers=[(b"host", b"redmine.example.test"),
                             (TIME_ENTRY_INDEX_PREFLIGHT_HEADER, b"forged")],
                )
                self.assertEqual(200, output[0]["status"])
                self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
                self.assertEqual(1, len(self.backend.requests))
                self.assertIn((TIME_ENTRY_INDEX_PREFLIGHT_HEADER, token),
                              self.backend.requests[0]["headers"])
                self.assertNotIn((TIME_ENTRY_INDEX_PREFLIGHT_HEADER, b"forged"),
                                 self.backend.requests[0]["headers"])
                render.assert_called_once_with(
                    database, expected_ids=ids, expected_count=len(ids),
                    expected_anonymous_id=3, expected_role_id=4,
                    expected_digest="a" * 64,
                )
                headers = output[0]["headers"]
                self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
                self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), headers)
                expected_etag = b'W/"' + hashlib.sha256(body).hexdigest()[:32].encode() + b'"'
                self.assertIn((b"etag", expected_etag), headers)
                self.assertNotIn(b"set-cookie", [name for name, _ in headers])
                for name, _ in self.time_entry_index_approval(ids)[1:]:
                    self.assertNotIn(name, [header for header, _ in headers])
        self.assertEqual(3, front.time_entry_index_owned_responses)

    async def test_time_entry_index_owner_retries_bad_approval_and_snapshot_drift(self):
        _, token, front, render = self.prepare_time_entry_index_owner()
        approval = self.time_entry_index_approval((7,))
        rails_body = b'{"time_entries":[{"id":7,"comments":"Rails"}]}'
        fallback = (
            200, [(b"content-type", b"application/json; charset=utf-8"),
                  (b"cache-control", b"max-age=0, private, must-revalidate"),
                  (b"set-cookie", b"session=rails; Secure")], [rails_body],
        )
        changed = [
            [*approval, (TIME_ENTRY_INDEX_COUNT_HEADER, b"1")],
            [(name, b"01" if name == TIME_ENTRY_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"2" if name == TIME_ENTRY_INDEX_COUNT_HEADER else value)
             for name, value in approval],
            [(name, b"7,7" if name == TIME_ENTRY_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"01" if name == TIME_ENTRY_INDEX_IDS_HEADER else value)
             for name, value in approval],
            [(name, b"0" if name == TIME_ENTRY_INDEX_ROLE_ID_HEADER else value)
             for name, value in approval],
            [(name, b"A" * 64 if name == TIME_ENTRY_INDEX_DIGEST_HEADER else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"etag", b'W/"old"')],
            [*approval, (b"set-cookie", b"session=unexpected")],
            [*approval, (b"content-length", b"1")],
        ]
        for headers in changed:
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, headers, [b""]), fallback]
            output = await self.request(
                front=front, method="GET", path=TIME_ENTRY_INDEX_JSON_PATH,
                query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertIn((b"set-cookie", b"session=rails; Secure"), output[0]["headers"])
            self.assertIn((TIME_ENTRY_INDEX_PREFLIGHT_HEADER, token),
                          self.backend.requests[0]["headers"])
            self.assertNotIn(TIME_ENTRY_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[1]["headers"]])
        render.side_effect = TimeEntryIndexShadowUnavailable("changed snapshot")
        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(
            front=front, method="GET", path=TIME_ENTRY_INDEX_JSON_PATH,
            query=b"", chunks=[b""],
        )
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, front.time_entry_index_owned_responses)

    async def test_time_entry_index_owner_excludes_unsupported_requests_and_can_roll_back(self):
        database, token, front, _ = self.prepare_time_entry_index_owner()
        fallback = (200, [(b"content-type", b"application/json")], [b'{"time_entries":[]}'])
        cases = (
            ("GET", b"/%74ime_entries.json", None, b"", [b""], []),
            ("GET", TIME_ENTRY_INDEX_JSON_PATH, "/other.json", b"", [b""], []),
            ("GET", TIME_ENTRY_INDEX_JSON_PATH, None, b"limit=1", [b""], []),
            ("POST", TIME_ENTRY_INDEX_JSON_PATH, None, b"", [b""], []),
            ("GET", TIME_ENTRY_INDEX_JSON_PATH, None, b"", [b"body"], []),
            ("GET", TIME_ENTRY_INDEX_JSON_PATH, None, b"", [b""], [(b"cookie", b"session=1")]),
            ("GET", TIME_ENTRY_INDEX_JSON_PATH, None, b"", [b""], [(b"authorization", b"Basic Zm9v")]),
            ("GET", TIME_ENTRY_INDEX_JSON_PATH, None, b"", [b""], [(b"proxy-authorization", b"Basic Zm9v")]),
            ("GET", TIME_ENTRY_INDEX_JSON_PATH, None, b"", [b""], [(b"x-redmine-api-key", b"key")]),
            ("GET", TIME_ENTRY_INDEX_JSON_PATH, None, b"", [b""], [(b"x-redmine-nometa", b"1")]),
            ("GET", TIME_ENTRY_INDEX_JSON_PATH, None, b"", [b""], [(b"x-forwarded-for", b"203.0.113.1")]),
            ("GET", TIME_ENTRY_INDEX_JSON_PATH, None, b"", [b""], [(b"if-none-match", b"old")]),
        )
        for method, path, decoded, query, chunks, extra in cases:
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            output = await self.request(
                front=front, method=method, path=path, decoded_path=decoded,
                query=query, chunks=chunks,
                headers=[(b"host", b"redmine.example.test"), *extra],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertEqual(fallback[2][0],
                             b"".join(item.get("body", b"") for item in output[1:]))
            self.assertNotIn(TIME_ENTRY_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])
        self.backend.requests.clear()
        self.backend.scripted_responses = [fallback]
        rolled_back = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            time_entry_index_database=database, time_entry_index_owner_mode=False,
        )
        await self.request(
            front=rolled_back, method="GET", path=TIME_ENTRY_INDEX_JSON_PATH,
            query=b"", chunks=[b""],
        )
        self.assertEqual(1, len(self.backend.requests))
        self.assertNotIn(TIME_ENTRY_INDEX_PREFLIGHT_HEADER,
                         [name for name, _ in self.backend.requests[0]["headers"]])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                time_entry_index_database=database, time_entry_index_owner_mode=True,
                time_entry_index_owner_token=token,
                issue_detail_database=database, issue_detail_owner_mode=True,
                issue_detail_owner_token=token,
            )

    async def test_time_entry_index_owner_preserves_ordinary_plugin_response_once(self):
        _, _, front, render = self.prepare_time_entry_index_owner()
        rails_body = b'{"time_entries":[{"id":7,"comments":"Plugin"}]}'
        headers = [(b"content-type", b"application/json; charset=utf-8"),
                   (b"cache-control", b"private"),
                   (b"set-cookie", b"plugin=1; Secure")]
        self.backend.scripted_responses = [(200, headers, [rails_body])]
        output = await self.request(
            front=front, method="GET", path=TIME_ENTRY_INDEX_JSON_PATH,
            query=b"", chunks=[b""],
        )
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(rails_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertIn((b"set-cookie", b"plugin=1; Secure"), output[0]["headers"])
        render.assert_not_called()
        self.assertEqual(0, front.time_entry_index_owned_responses)

    async def test_issue_and_time_entry_index_owners_keep_independent_approvals(self):
        database, time_token, _, _ = self.prepare_time_entry_index_owner()
        issue_token = b"synthetic-issue-index-owner-token-for-tests"
        issue_body = b'{"issues":[],"total_count":0,"offset":0,"limit":25}'
        time_body = b'{"time_entries":[],"total_count":0,"offset":0,"limit":25}'
        with (
            patch("python_front_controller.issue_index_certified_json") as issue_render,
            patch("python_front_controller.time_entry_index_certified_json") as time_render,
        ):
            front = PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                issue_index_database=database, issue_index_owner_mode=True,
                issue_index_owner_token=issue_token,
                time_entry_index_database=database, time_entry_index_owner_mode=True,
                time_entry_index_owner_token=time_token,
            )
        issue_render.return_value = issue_body
        time_render.return_value = time_body
        for path, approval, marker, token, body in (
            (ISSUE_INDEX_JSON_PATH, self.issue_index_approval(()),
             ISSUE_INDEX_PREFLIGHT_HEADER, issue_token, issue_body),
            (TIME_ENTRY_INDEX_JSON_PATH, self.time_entry_index_approval(()),
             TIME_ENTRY_INDEX_PREFLIGHT_HEADER, time_token, time_body),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, approval, [b""])]
            output = await self.request(
                front=front, method="GET", path=path, query=b"", chunks=[b""],
            )
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertEqual(1, len(self.backend.requests))
            self.assertIn((marker, token), self.backend.requests[0]["headers"])
        issue_render.assert_called_once()
        time_render.assert_called_once()
        self.assertEqual(1, front.issue_index_owned_responses)
        self.assertEqual(1, front.time_entry_index_owned_responses)

    async def test_issue_detail_owner_approval_and_fallback(self):
        database = Path(self.directory.name) / "issue-detail.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-issue-detail-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            issue_database=database,
            issue_detail_database=database, issue_detail_owner_mode=True,
            issue_detail_owner_token=token,
        )
        approval = [
            (b"cache-control", b"no-cache"),
            (ISSUE_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (ISSUE_DETAIL_ISSUE_ID_HEADER, b"7"),
            (ISSUE_DETAIL_PROJECT_ID_HEADER, b"2"),
            (ISSUE_DETAIL_ANONYMOUS_ID_HEADER, b"3"),
            (ISSUE_DETAIL_ROLE_ID_HEADER, b"4"),
            (ISSUE_DETAIL_DIGEST_HEADER, b"a" * 64),
        ]
        fallback = (
            200, [(b"content-type", b"application/json; charset=utf-8")],
            [b'{"issue":{"id":7,"subject":"Rails"}}'],
        )
        owned_body = b'{"issue":{"id":7,"subject":"Python"}}'
        path = b"/issues/7.json"
        self.backend.scripted_responses = [(204, approval, [b""])]
        with patch("python_front_controller.issue_detail_json", return_value=owned_body) as render:
            output = await self.request(
                front=front, method="GET", path=path, query=b"", chunks=[b""],
                headers=[(b"host", b"redmine.example.test"),
                         (ISSUE_DETAIL_PREFLIGHT_HEADER, b"forged")],
            )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(owned_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.issue_detail_owned_responses)
        self.assertEqual(0, front.issue_promotions)
        self.assertIn((ISSUE_DETAIL_PREFLIGHT_HEADER, token),
                      self.backend.requests[0]["headers"])
        self.assertNotIn((ISSUE_DETAIL_PREFLIGHT_HEADER, b"forged"),
                         self.backend.requests[0]["headers"])
        render.assert_called_once_with(
            database, expected_issue_id=7, expected_project_id=2,
            expected_anonymous_id=3, expected_role_id=4,
            expected_digest="a" * 64,
        )
        self.assertIn((b"content-type", b"application/json; charset=utf-8"),
                      output[0]["headers"])
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                      output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(owned_body).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        for name, _ in approval[1:]:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

        malformed = (
            [*approval, (ISSUE_DETAIL_ISSUE_ID_HEADER, b"7")],
            [(name, b"8" if name == ISSUE_DETAIL_ISSUE_ID_HEADER else value)
             for name, value in approval],
            [(name, b"0" if name == ISSUE_DETAIL_PROJECT_ID_HEADER else value)
             for name, value in approval],
            [(name, b"01" if name == ISSUE_DETAIL_ANONYMOUS_ID_HEADER else value)
             for name, value in approval],
            [(name, b"A" * 64 if name == ISSUE_DETAIL_DIGEST_HEADER else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"etag", b'W/"old"')],
        )
        for changed in malformed:
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, changed, [b""]), fallback]
            output = await self.request(
                front=front, method="GET", path=path, query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(fallback[2][0], b"".join(
                item.get("body", b"") for item in output[1:]))
            self.assertNotIn(ISSUE_DETAIL_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[1]["headers"]])
        with patch("python_front_controller.issue_detail_json",
                   side_effect=IssueDetailRouteUnavailable("changed")):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, approval, [b""]), fallback]
            output = await self.request(
                front=front, method="GET", path=path, query=b"", chunks=[b""],
            )
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(fallback[2][0], b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.issue_detail_owned_responses)

    async def test_issue_detail_owner_request_guards(self):
        database = Path(self.directory.name) / "issue-detail-guards.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-issue-detail-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            issue_detail_database=database, issue_detail_owner_mode=True,
            issue_detail_owner_token=token,
        )
        fallback = (
            200, [(b"content-type", b"application/json")],
            [b'{"issue":{"id":7}}'],
        )
        path = b"/issues/7.json"
        cases = []
        for extra in (
            [(b"authorization", b"Bearer synthetic")],
            [(b"proxy-authorization", b"Basic synthetic")],
            [(b"cookie", b"session=synthetic")],
            [(b"x-redmine-api-key", b"synthetic")],
            [(b"x-redmine-switch-user", b"2")],
            [(b"x-auth-request-user", b"other")],
            [(b"x-remote-user", b"other")],
            [(b"remote-user", b"other")],
            [(b"x-real-ip", b"203.0.113.10")],
            [(b"x-original-url", b"/other.json")],
            [(b"x-rewrite-url", b"/other.json")],
            [(b"forwarded", b"for=synthetic")],
            [(b"x-forwarded-user", b"other")],
            [(b"if-none-match", b'"old"')],
            [(b"range", b"bytes=0-1")],
            [(b"x-redmine-nometa", b"1")],
        ):
            cases.append(("GET", path, b"", [b""],
                          [(b"host", b"redmine.example.test"), *extra], None))
        cases.extend((
            ("POST", path, b"", [b""], [], None),
            ("GET", path, b"include=relations", [b""], [], None),
            ("GET", path, b"", [b"body"], [], None),
            ("GET", b"/issues/07.json", b"", [b""], [], None),
            ("GET", b"/issues/%37.json", b"", [b""], [], None),
            ("GET", b"/issues/9223372036854775808.json", b"", [b""], [], None),
            ("GET", path, b"", [b""], [], "/issues/alias.json"),
        ))
        for method, raw_path, query, chunks, headers, decoded_path in cases:
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            request_headers = headers or [(b"host", b"redmine.example.test")]
            await self.request(
                front=front, method=method, path=raw_path, query=query,
                chunks=chunks, headers=request_headers, decoded_path=decoded_path,
            )
            self.assertEqual(1, len(self.backend.requests),
                             (method, raw_path, query, headers, decoded_path))
            self.assertNotIn(ISSUE_DETAIL_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]],
                             (method, raw_path, query, headers, decoded_path))
        self.assertEqual(0, front.issue_detail_owned_responses)

        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                issue_detail_database=database, issue_detail_owner_mode=True,
                issue_detail_owner_token=token, users_index_database=database,
                users_index_owner_mode=True, users_index_owner_token=token,
            )

    async def test_private_wiki_index_owner_approval_fallback_and_mode_dispatch(self):
        database = Path(self.directory.name) / "private-wiki-index.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        private_token = b"synthetic-private-wiki-index-token-for-tests"
        public_token = b"synthetic-public-wiki-index-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            wiki_index_database=database, wiki_index_owner_mode=True,
            wiki_index_owner_token=public_token,
            wiki_private_index_database=database, wiki_private_index_owner_mode=True,
            wiki_private_index_owner_token=private_token,
        )
        digest = b"a" * 64
        approval = [
            (b"cache-control", b"no-cache"),
            (WIKI_PRIVATE_INDEX_PREFLIGHT_HEADER, b"approved"),
            (WIKI_PRIVATE_INDEX_ADMIN_ID_HEADER, b"1"),
            (WIKI_PRIVATE_INDEX_PROJECT_ID_HEADER, b"2"),
            (WIKI_PRIVATE_INDEX_WIKI_ID_HEADER, b"3"),
            (WIKI_PRIVATE_INDEX_IDS_HEADER, b"4"),
            (WIKI_PRIVATE_INDEX_COUNT_HEADER, b"1"),
            (WIKI_PRIVATE_INDEX_DIGEST_HEADER, digest),
        ]
        fallback = (200, [(b"content-type", b"application/json; charset=utf-8")],
                    [b'{"wiki_pages":[]}'])
        path = b"/projects/onlinestore/wiki/index.json"
        headers = [(b"host", b"redmine.example.test"),
                   (b"x-redmine-api-key", b"synthetic-api-key"),
                   (WIKI_PRIVATE_INDEX_PREFLIGHT_HEADER, b"forged")]
        body = b'{"wiki_pages":[{"title":"Private"}]}'
        self.backend.scripted_responses = [(204, approval, [b""])]
        with patch("python_front_controller.wiki_private_index_json", return_value=body) as render:
            output = await self.request(front=front, method="GET", path=path,
                                        query=b"", chunks=[b""], headers=headers)
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.wiki_private_index_owned_responses)
        self.assertIn((WIKI_PRIVATE_INDEX_PREFLIGHT_HEADER, private_token),
                      self.backend.requests[0]["headers"])
        self.assertIn((b"x-redmine-api-key", b"synthetic-api-key"),
                      self.backend.requests[0]["headers"])
        render.assert_called_once_with(
            database, project_identifier="onlinestore", expected_admin_id=1,
            expected_project_id=2, expected_wiki_id=3, expected_ids=(4,),
            expected_count=1, expected_digest=digest.decode(),
        )
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                      output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(body).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        for name, _ in approval[1:]:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

        for changed in (
            [*approval, (WIKI_PRIVATE_INDEX_ADMIN_ID_HEADER, b"1")],
            [(name, b"0" if name == WIKI_PRIVATE_INDEX_ADMIN_ID_HEADER else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"etag", b'W/"old"')],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, changed, [b""]), fallback]
            output = await self.request(front=front, method="GET", path=path,
                                        query=b"", chunks=[b""], headers=headers)
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(fallback[2][0], b"".join(
                item.get("body", b"") for item in output[1:]))
            self.assertNotIn(WIKI_PRIVATE_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[1]["headers"]])

        for extra in ([(b"x-redmine-api-key", b"second")],
                      [(b"forwarded", b"for=synthetic")],
                      [(b"authorization", b"Bearer synthetic")],
                      [(b"cookie", b"session=synthetic")],
                      [(b"if-none-match", b'"old"')]):
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            await self.request(front=front, method="GET", path=path,
                               query=b"", chunks=[b""], headers=[*headers, *extra])
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(WIKI_PRIVATE_INDEX_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])
        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, fallback[1], [b""])]
        await self.request(front=front, method="GET", path=path,
                           query=b"", chunks=[b""],
                           headers=[(b"host", b"redmine.example.test")])
        self.assertIn((WIKI_INDEX_PREFLIGHT_HEADER, public_token),
                      self.backend.requests[0]["headers"])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                wiki_index_database=database, wiki_index_owner_mode=True,
                wiki_index_owner_token=private_token,
                wiki_private_index_database=database, wiki_private_index_owner_mode=True,
                wiki_private_index_owner_token=private_token,
            )

    async def test_wiki_detail_owner_approval_and_fallback(self):
        database = Path(self.directory.name) / "wiki-detail.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-wiki-detail-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            wiki_detail_database=database, wiki_detail_owner_mode=True,
            wiki_detail_owner_token=token,
        )
        digest = b"a" * 64
        approval = [
            (b"cache-control", b"no-cache"),
            (WIKI_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (WIKI_DETAIL_PROJECT_ID_HEADER, b"1"),
            (WIKI_DETAIL_WIKI_ID_HEADER, b"2"),
            (WIKI_DETAIL_PAGE_ID_HEADER, b"3"),
            (WIKI_DETAIL_CONTENT_ID_HEADER, b"4"),
            (WIKI_DETAIL_AUTHOR_ID_HEADER, b"5"),
            (WIKI_DETAIL_DIGEST_HEADER, digest),
        ]
        path = b"/projects/ecookbook/wiki/CookBook_documentation.json"
        fallback = (200, [(b"content-type", b"application/json; charset=utf-8")],
                    [b'{"wiki_page":{"title":"Rails"}}'])
        owned_body = b'{"wiki_page":{"title":"Python"}}'
        self.backend.scripted_responses = [(204, approval, [b""])]
        with patch("python_front_controller.wiki_detail_json", return_value=owned_body) as render:
            output = await self.request(
                front=front, method="GET", path=path, query=b"", chunks=[b""],
                headers=[(b"host", b"redmine.example.test"),
                         (WIKI_DETAIL_PREFLIGHT_HEADER, b"forged")],
            )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(owned_body, b"".join(
            item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.wiki_detail_owned_responses)
        self.assertIn((WIKI_DETAIL_PREFLIGHT_HEADER, token),
                      self.backend.requests[0]["headers"])
        render.assert_called_once_with(
            database, project_identifier="ecookbook", page_title="CookBook_documentation",
            expected_project_id=1, expected_wiki_id=2, expected_page_id=3,
            expected_content_id=4, expected_author_id=5,
            expected_digest=digest.decode(),
        )
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                      output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(owned_body).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        for name, _ in approval[1:]:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

        for changed in (
            [*approval, (WIKI_DETAIL_PAGE_ID_HEADER, b"3")],
            [(name, b"0" if name == WIKI_DETAIL_PAGE_ID_HEADER else value)
             for name, value in approval],
            [(name, b"05" if name == WIKI_DETAIL_AUTHOR_ID_HEADER else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"etag", b'W/"old"')],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, changed, [b""]), fallback]
            output = await self.request(front=front, method="GET", path=path,
                                        query=b"", chunks=[b""])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(fallback[2][0], b"".join(
                item.get("body", b"") for item in output[1:]))
            self.assertNotIn(WIKI_DETAIL_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[1]["headers"]])
        for bad_path, query, headers in (
            (path, b"include=attachments", []),
            (path, b"", [(b"forwarded", b"for=synthetic")]),
            (path, b"", [(b"authorization", b"Bearer synthetic")]),
            (path, b"", [(b"cookie", b"session=synthetic")]),
            (path, b"", [(b"if-none-match", b"old")]),
            (b"/projects/1/wiki/CookBook_documentation.json", b"", []),
            (b"/projects/ecookbook/wiki/cookBook_documentation.json", b"", []),
            (b"/projects/ecookbook/wiki/CookBook%5Fdocumentation.json", b"", []),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            await self.request(front=front, method="GET", path=bad_path,
                               query=query, chunks=[b""],
                               headers=[(b"host", b"redmine.example.test"), *headers])
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(WIKI_DETAIL_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                wiki_detail_database=database, wiki_detail_owner_mode=True,
                wiki_detail_owner_token=token,
                users_detail_database=database, users_detail_owner_mode=True,
                users_detail_owner_token=token,
            )

    async def test_wiki_revision_owner_approval_and_fallback(self):
        database = Path(self.directory.name) / "wiki-revision.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(lambda: (os.environ.pop("TZ", None) if old_tz is None
                                  else os.environ.__setitem__("TZ", old_tz), time.tzset()))
        token = b"synthetic-wiki-revision-owner-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            wiki_revision_database=database, wiki_revision_owner_mode=True,
            wiki_revision_owner_token=token,
        )
        digest = b"a" * 64
        approval = [
            (b"cache-control", b"no-cache"),
            (WIKI_REVISION_PREFLIGHT_HEADER, b"approved"),
            (WIKI_REVISION_PROJECT_ID_HEADER, b"1"),
            (WIKI_REVISION_WIKI_ID_HEADER, b"2"),
            (WIKI_REVISION_PAGE_ID_HEADER, b"3"),
            (WIKI_REVISION_CONTENT_ID_HEADER, b"4"),
            (WIKI_REVISION_ROW_ID_HEADER, b"6"),
            (WIKI_REVISION_VERSION_HEADER, b"2"),
            (WIKI_REVISION_AUTHOR_ID_HEADER, b"5"),
            (WIKI_REVISION_DIGEST_HEADER, digest),
        ]
        path = b"/projects/ecookbook/wiki/CookBook_documentation/2.json"
        fallback = (200, [(b"content-type", b"application/json; charset=utf-8")],
                    [b'{"wiki_page":{"title":"Rails"}}'])
        owned_body = b'{"wiki_page":{"title":"Python"}}'
        self.backend.scripted_responses = [(204, approval, [b""])]
        with patch("python_front_controller.wiki_revision_json", return_value=owned_body) as render:
            output = await self.request(
                front=front, method="GET", path=path, query=b"", chunks=[b""],
                headers=[(b"host", b"redmine.example.test"),
                         (WIKI_REVISION_PREFLIGHT_HEADER, b"forged")],
            )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(owned_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.wiki_revision_owned_responses)
        self.assertIn((WIKI_REVISION_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        render.assert_called_once_with(
            database, project_identifier="ecookbook", page_title="CookBook_documentation",
            version=2, expected_project_id=1, expected_wiki_id=2,
            expected_page_id=3, expected_content_id=4, expected_row_id=6,
            expected_version=2, expected_author_id=5, expected_digest=digest.decode(),
        )
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                      output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(owned_body).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        for name, _ in approval[1:]:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

        for changed in (
            [*approval, (WIKI_REVISION_ROW_ID_HEADER, b"6")],
            [(name, b"02" if name == WIKI_REVISION_VERSION_HEADER else value)
             for name, value in approval],
            [(name, b"3" if name == WIKI_REVISION_VERSION_HEADER else value)
             for name, value in approval],
            [(name, b"private" if name == b"cache-control" else value)
             for name, value in approval],
            [*approval, (b"etag", b'W/"old"')],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, changed, [b""]), fallback]
            output = await self.request(front=front, method="GET", path=path,
                                        query=b"", chunks=[b""])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(fallback[2][0], b"".join(
                item.get("body", b"") for item in output[1:]))
            self.assertNotIn(WIKI_REVISION_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[1]["headers"]])
        for bad_path, query, headers in (
            (path, b"include=attachments", []),
            (path, b"", [(b"forwarded", b"for=synthetic")]),
            (path, b"", [(b"authorization", b"Bearer synthetic")]),
            (path, b"", [(b"cookie", b"session=synthetic")]),
            (path, b"", [(b"if-none-match", b"old")]),
            (path, b"", [(b"range", b"bytes=0-1")]),
            (b"/projects/1/wiki/CookBook_documentation/2.json", b"", []),
            (b"/projects/ecookbook/wiki/CookBook_documentation/02.json", b"", []),
            (b"/projects/ecookbook/wiki/CookBook%5Fdocumentation/2.json", b"", []),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            await self.request(front=front, method="GET", path=bad_path,
                               query=query, chunks=[b""],
                               headers=[(b"host", b"redmine.example.test"), *headers])
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(WIKI_REVISION_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                wiki_revision_database=database, wiki_revision_owner_mode=True,
                wiki_revision_owner_token=token,
                wiki_detail_database=database, wiki_detail_owner_mode=True,
                wiki_detail_owner_token=token,
            )

    def prepare_groups_route(self):
        database_path = Path(self.directory.name) / "groups.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, lastname TEXT)"
            )
            database.execute("CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT)")
            database.executemany(
                "INSERT INTO users VALUES (?, ?, ?)",
                [(10, "Group", "Z Team"), (11, "Group", "A Team"),
                 (12, "GroupAnonymous", "Anonymous users")],
            )
        body = b'{"groups":[{"id":11,"name":"A Team"},{"id":10,"name":"Z Team"}]}'
        self.backend.response_status = 200
        self.backend.response_headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [body]
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            groups_database=database_path,
        )
        return database_path, body, front

    async def test_groups_candidate_preserves_rails_body_and_headers(self):
        database_path, body, front = self.prepare_groups_route()
        with patch(
            "python_front_controller.groups_json_with_oracle", wraps=groups_json_with_oracle,
        ) as reader:
            output = await self.request(
                front=front, method="GET", path=b"/groups.json", query=b"", chunks=[b""],
            )
        reader.assert_called_once_with(database_path, body)
        self.assertEqual(1, front.groups_promotions)
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        for header in self.backend.response_headers:
            self.assertIn(header, output[0]["headers"])

    def prepare_groups_owner(self):
        database_path, body, _ = self.prepare_groups_route()
        token = b"synthetic-groups-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            groups_database=database_path, groups_owner_mode=True,
            groups_owner_token=token,
        )
        return database_path, body, token, front

    async def test_groups_owner_uses_rails_preflight_and_strips_private_headers(self):
        database_path, _, token, front = self.prepare_groups_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [
            (GROUPS_PREFLIGHT_HEADER, b"approved"),
            (b"content-length", b"0"),
            (b"content-type", b"text/plain"),
            (b"etag", b'"rails-preflight"'),
            (b"cache-control", b"public, max-age=3600"),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/groups.json", query=b"", chunks=[b""],
            headers=[
                (b"host", b"redmine.example.test"),
                (b"x-redmine-api-key", b"synthetic-api-key"),
                (GROUPS_PREFLIGHT_HEADER, b"forged"),
            ],
        )
        expected = groups_json(database_path)
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.groups_owned_responses)
        sent = self.backend.requests[0]["headers"]
        self.assertEqual([(GROUPS_PREFLIGHT_HEADER, token)], [
            (name, value) for name, value in sent if name == GROUPS_PREFLIGHT_HEADER
        ])
        self.assertIn((b"x-redmine-api-key", b"synthetic-api-key"), sent)
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"no-store"), headers)
        self.assertIn((b"set-cookie", b"session=rails; Secure; HttpOnly"), headers)
        for name in (GROUPS_PREFLIGHT_HEADER, b"etag"):
            self.assertNotIn(name, [header[0] for header in headers])

    async def test_groups_owner_preserves_denial_and_retries_on_custom_fields(self):
        database_path, original_body, _, front = self.prepare_groups_owner()
        self.backend.response_status = 403
        self.backend.response_headers = [(b"content-length", b"6")]
        self.backend.response_chunks = [b"denied"]
        output = await self.request(
            front=front, method="GET", path=b"/groups.json", query=b"", chunks=[b""],
        )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(b"denied", b"".join(item.get("body", b"") for item in output[1:]))

        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("INSERT INTO custom_fields VALUES (1, 'GroupCustomField')")
        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, [(GROUPS_PREFLIGHT_HEADER, b"approved")], [b""]),
            (200, [(b"content-type", b"application/json")], [original_body]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/groups.json", query=b"", chunks=[b""],
        )
        self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertNotIn(GROUPS_PREFLIGHT_HEADER, [
            name for name, _ in self.backend.requests[-1]["headers"]
        ])
        self.assertEqual(0, front.groups_owned_responses)

    async def test_groups_owner_skips_queries_conditional_headers_and_reused_token(self):
        database_path, original_body, token, front = self.prepare_groups_owner()
        for headers, query in (
            ([(b"host", b"redmine.example.test")], b"builtin=1"),
            ([(b"host", b"redmine.example.test")], b"unused=1"),
            ([(b"host", b"redmine.example.test"), (b"if-none-match", b'"x"')], b""),
            ([(b"host", b"redmine.example.test"), (b"range", b"bytes=0-1")], b""),
        ):
            output = await self.request(
                front=front, method="GET", path=b"/groups.json", query=query,
                chunks=[b""], headers=headers,
            )
            self.assertEqual(original_body, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertNotIn(GROUPS_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[-1]["headers"]
            ])
        self.assertEqual(0, front.groups_owned_responses)
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                groups_database=database_path, groups_owner_mode=True,
                groups_owner_token=token,
                issue_status_database=database_path, issue_status_owner_mode=True,
                issue_status_owner_token=token,
            )

    def prepare_group_detail_owner(self):
        database_path, _, _ = self.prepare_groups_route()
        token = b"synthetic-group-detail-owner-token-123456"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            group_detail_database=database_path, group_detail_owner_mode=True,
            group_detail_owner_token=token,
        )
        return database_path, token, front

    async def test_group_detail_owner_uses_private_preflight_and_exact_json(self):
        database_path, token, front = self.prepare_group_detail_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [
            (GROUP_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (b"content-type", b"text/plain"),
            (b"content-length", b"0"),
            (b"etag", b'"stale"'),
            (b"cache-control", b"public"),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/groups/10.json", query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (GROUP_DETAIL_PREFLIGHT_HEADER, b"forged")],
        )
        expected = group_detail_json(database_path, group_id=10)
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.group_detail_owned_responses)
        sent = self.backend.requests[0]["headers"]
        self.assertEqual([(GROUP_DETAIL_PREFLIGHT_HEADER, token)], [
            (name, value) for name, value in sent if name == GROUP_DETAIL_PREFLIGHT_HEADER
        ])
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"no-store"), headers)
        self.assertIn((b"set-cookie", b"session=rails; Secure; HttpOnly"), headers)
        self.assertNotIn(GROUP_DETAIL_PREFLIGHT_HEADER, [name for name, _ in headers])
        self.assertNotIn(b"etag", [name for name, _ in headers])

    async def test_group_detail_owner_falls_back_on_marker_database_and_cap(self):
        database_path, _, front = self.prepare_group_detail_owner()
        original = b'{"group":{"id":10,"name":"Rails fallback"}}'
        for preflight_headers in (
            [],
            [(GROUP_DETAIL_PREFLIGHT_HEADER, b"wrong")],
            [(GROUP_DETAIL_PREFLIGHT_HEADER, b"approved")] * 2,
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [
                (204, preflight_headers, [b""]),
                (200, [(b"content-type", b"application/json")], [original]),
            ]
            output = await self.request(
                front=front, method="GET", path=b"/groups/10.json", query=b"", chunks=[b""],
            )
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
            self.assertEqual(2, len(self.backend.requests))
            self.assertNotIn(GROUP_DETAIL_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[1]["headers"]
            ])
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("INSERT INTO custom_fields VALUES (1, 'GroupCustomField')")
        self.backend.scripted_responses = [
            (204, [(GROUP_DETAIL_PREFLIGHT_HEADER, b"approved")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/groups/10.json", query=b"", chunks=[b""],
        )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        capped = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            group_detail_database=database_path, group_detail_owner_mode=True,
            group_detail_owner_token=b"synthetic-group-detail-owner-token-123456",
            limits=ProxyLimits(response_bytes=10),
        )
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("DELETE FROM custom_fields")
        self.backend.scripted_responses = [
            (204, [(GROUP_DETAIL_PREFLIGHT_HEADER, b"approved")], [b""]),
            (200, [(b"content-type", b"application/json")], [b"{}"]),
        ]
        output = await self.request(
            front=capped, method="GET", path=b"/groups/10.json", query=b"", chunks=[b""],
        )
        self.assertEqual(b"{}", b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(0, capped.group_detail_owned_responses)
        self.assertEqual(0, front.group_detail_owned_responses)

    async def test_group_detail_owner_skips_unsupported_requests_and_token_collision(self):
        database_path, token, front = self.prepare_group_detail_owner()
        for path, query, headers in (
            (b"/groups/010.json", b"", []),
            (b"/groups/9223372036854775808.json", b"", []),
            (b"/groups/%31%30.json", b"", []),
            (b"/groups/10.json", b"include=users", []),
            (b"/groups/10.json", b"", [(b"if-none-match", b'"x"')]),
            (b"/groups/10.json", b"", [(b"x-redmine-nometa", b"1")]),
        ):
            self.backend.requests.clear()
            output = await self.request(
                front=front, method="GET", path=path, query=query, chunks=[b""],
                headers=[(b"host", b"redmine.example.test"), *headers],
            )
            self.assertEqual(200, output[0]["status"])
            self.assertNotIn(GROUP_DETAIL_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[0]["headers"]
            ])
        for method, body in (("HEAD", b""), ("POST", b""), ("GET", b"body")):
            self.backend.requests.clear()
            await self.request(
                front=front, method=method, path=b"/groups/10.json", query=b"",
                chunks=[body],
            )
            self.assertNotIn(GROUP_DETAIL_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[0]["headers"]
            ])
        self.assertEqual(0, front.group_detail_owned_responses)
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                groups_database=database_path, groups_owner_mode=True,
                groups_owner_token=token,
                group_detail_database=database_path, group_detail_owner_mode=True,
                group_detail_owner_token=token,
            )

    def prepare_documents_owner(self):
        database_path = Path(self.directory.name) / "documents.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT)")
            database.execute("CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT)")
            database.execute(
                "CREATE TABLE enumerations (id INTEGER PRIMARY KEY, type TEXT, name TEXT)"
            )
            database.execute(
                "CREATE TABLE documents (id INTEGER PRIMARY KEY, project_id INTEGER, "
                "category_id INTEGER, title TEXT, description TEXT, created_on TEXT)"
            )
            database.execute(
                "CREATE TABLE attachments (id INTEGER PRIMARY KEY, container_type TEXT, "
                "container_id INTEGER, created_on TEXT)"
            )
            database.execute("INSERT INTO projects VALUES (2, 'Project Two')")
            database.execute("INSERT INTO enumerations VALUES (1, 'DocumentCategory', 'Manual')")
            database.execute(
                "INSERT INTO documents VALUES "
                "(7, 2, 1, 'Document', 'Description', '2024-01-01 00:00:00')"
            )
        original = b'{"documents":[{"id":7}],"total_count":1,"offset":0,"limit":25}'
        self.backend.response_status = 200
        self.backend.response_headers = [(b"content-type", b"application/json")]
        self.backend.response_chunks = [original]
        token = b"synthetic-documents-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            documents_database=database_path,
            documents_owner_mode=True,
            documents_owner_token=token,
        )
        return database_path, original, token, front

    async def test_documents_owner_uses_project_path_and_rails_preflight(self):
        database_path, _, token, front = self.prepare_documents_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [
            (DOCUMENTS_PREFLIGHT_HEADER, b"approved"),
            (b"content-type", b"text/plain"),
            (b"etag", b'"preflight"'),
            (b"cache-control", b"public"),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/projects/2/documents.json",
            query=b"", chunks=[b""], headers=[
                (b"host", b"redmine.example.test"),
                (DOCUMENTS_PREFLIGHT_HEADER, b"forged"),
            ],
        )
        expected = documents_json(database_path, 2)
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.documents_owned_responses)
        sent = self.backend.requests[-1]["headers"]
        self.assertEqual(
            [(DOCUMENTS_PREFLIGHT_HEADER, token)],
            [(name, value) for name, value in sent if name == DOCUMENTS_PREFLIGHT_HEADER],
        )
        headers = output[0]["headers"]
        self.assertIn((b"content-type", b"application/json; charset=utf-8"), headers)
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"no-store"), headers)
        self.assertIn((b"set-cookie", b"session=rails; Secure; HttpOnly"), headers)
        for name in (DOCUMENTS_PREFLIGHT_HEADER, b"etag"):
            self.assertNotIn(name, [header[0] for header in headers])

    async def test_documents_owner_denial_and_custom_field_fallback(self):
        database_path, original, _, front = self.prepare_documents_owner()
        self.backend.response_status = 403
        self.backend.response_headers = [(b"content-length", b"6")]
        self.backend.response_chunks = [b"denied"]
        output = await self.request(
            front=front, method="GET", path=b"/projects/2/documents.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(b"denied", b"".join(item.get("body", b"") for item in output[1:]))
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("INSERT INTO custom_fields VALUES (1, 'DocumentCustomField')")
        self.backend.scripted_responses = [
            (204, [(DOCUMENTS_PREFLIGHT_HEADER, b"approved")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        self.backend.requests.clear()
        output = await self.request(
            front=front, method="GET", path=b"/projects/2/documents.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertNotIn(
            DOCUMENTS_PREFLIGHT_HEADER,
            [name for name, _ in self.backend.requests[-1]["headers"]],
        )
        self.assertEqual(0, front.documents_owned_responses)

    async def test_documents_owner_retries_after_invalid_approval(self):
        _, original, _, front = self.prepare_documents_owner()
        self.backend.scripted_responses = [
            (204, [(DOCUMENTS_PREFLIGHT_HEADER, b"rejected")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/projects/2/documents.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertNotIn(
            DOCUMENTS_PREFLIGHT_HEADER,
            [name for name, _ in self.backend.requests[-1]["headers"]],
        )
        self.assertEqual(0, front.documents_owned_responses)

    async def test_documents_owner_respects_configured_response_limit(self):
        database_path, original, token, _ = self.prepare_documents_owner()
        self.assertGreater(len(documents_json(database_path, 2)), len(original))
        front = PythonFrontController(
            puma_socket=self.socket_path,
            public_host="redmine.example.test",
            limits=ProxyLimits(response_bytes=len(original)),
            documents_database=database_path,
            documents_owner_mode=True,
            documents_owner_token=token,
        )
        self.backend.scripted_responses = [
            (204, [(DOCUMENTS_PREFLIGHT_HEADER, b"approved")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/projects/2/documents.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertNotIn(
            DOCUMENTS_PREFLIGHT_HEADER,
            [name for name, _ in self.backend.requests[-1]["headers"]],
        )
        self.assertEqual(0, front.documents_owned_responses)

    async def test_documents_owner_rejects_ineligible_paths_and_headers(self):
        _, original, _, front = self.prepare_documents_owner()
        for method, path, query, chunks, extra in (
            ("GET", b"/projects/02/documents.json", b"", [b""], []),
            ("GET", b"/projects/0/documents.json", b"", [b""], []),
            ("GET", b"/projects/9223372036854775808/documents.json", b"", [b""], []),
            ("GET", b"/projects/2/documents.xml", b"", [b""], []),
            ("POST", b"/projects/2/documents.json", b"", [b""], []),
            ("GET", b"/projects/2/documents.json", b"limit=1", [b""], []),
            ("GET", b"/projects/2/documents.json", b"", [b"body"], []),
            ("GET", b"/projects/2/documents.json", b"", [b""], [(b"range", b"bytes=0-1")]),
            ("GET", b"/projects/2/documents.json", b"", [b""], [(b"x-redmine-nometa", b"1")]),
        ):
            with self.subTest(method=method, path=path, query=query, extra=extra):
                output = await self.request(
                    front=front, method=method, path=path, query=query,
                    chunks=chunks, headers=[(b"host", b"redmine.example.test"), *extra],
                )
                self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
                self.assertNotIn(
                    DOCUMENTS_PREFLIGHT_HEADER,
                    [name for name, _ in self.backend.requests[-1]["headers"]],
                )
        self.assertEqual(0, front.documents_owned_responses)

    def test_documents_owner_requires_distinct_token_and_safe_database(self):
        database_path, _, token, _ = self.prepare_documents_owner()
        with self.assertRaisesRegex(ValueError, "Owner route tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                issue_categories_database=database_path,
                issue_categories_owner_mode=True,
                issue_categories_owner_token=token,
                documents_database=database_path,
                documents_owner_mode=True,
                documents_owner_token=token,
            )
        with self.assertRaisesRegex(ValueError, "owner database is invalid"):
            PythonFrontController(
                puma_socket=self.socket_path,
                public_host="redmine.example.test",
                documents_database=Path(self.directory.name) / "missing.sqlite3",
                documents_owner_mode=True,
                documents_owner_token=token,
            )

    def prepare_document_detail_owner(self):
        database_path, original, _, _ = self.prepare_documents_owner()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.executescript("""
                ALTER TABLE projects ADD COLUMN status INTEGER DEFAULT 1;
                ALTER TABLE projects ADD COLUMN is_public INTEGER DEFAULT 1;
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, admin INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (3, 'User', 1, 1);
                INSERT INTO enabled_modules VALUES (1, 2, 'documents');
            """)
        previous_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        if hasattr(time, "tzset"):
            time.tzset()

        def restore_tz():
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            if hasattr(time, "tzset"):
                time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-document-detail-token-for-tests-only"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            document_detail_database=database_path, document_detail_owner_mode=True,
            document_detail_owner_token=token,
        )
        approval = [
            (DOCUMENT_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (DOCUMENT_DETAIL_DOCUMENT_ID_HEADER, b"7"),
            (DOCUMENT_DETAIL_PROJECT_ID_HEADER, b"2"),
            (DOCUMENT_DETAIL_CATEGORY_ID_HEADER, b"1"),
            (DOCUMENT_DETAIL_ADMIN_ID_HEADER, b"3"),
            (DOCUMENT_DETAIL_DIGEST_HEADER, _detail_digest((
                "Project Two", "Manual", "Document", "Description",
                "2024-01-01T00:00:00Z", "2024-01-01T00:00:00Z",
            )).encode()),
        ]
        return database_path, original, token, front, approval

    async def test_document_detail_owner_uses_bound_snapshot_and_private_headers(self):
        database, _, token, front, approval = self.prepare_document_detail_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [
            *approval, (b"etag", b'"stale"'),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/documents/7.json", query=b"",
            chunks=[b""], headers=[
                (b"host", b"redmine.example.test"),
                (DOCUMENT_DETAIL_PREFLIGHT_HEADER, b"forged"),
                (DOCUMENT_DETAIL_PROJECT_ID_HEADER, b"99"),
            ],
        )
        expected = document_detail_json(
            database, 7, expected_document_id=7, expected_project_id=2,
            expected_category_id=1, expected_admin_id=3,
            expected_digest=approval[-1][1].decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.document_detail_owned_responses)
        self.assertIn((DOCUMENT_DETAIL_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        self.assertNotIn(DOCUMENT_DETAIL_PROJECT_ID_HEADER, [
            name for name, _ in self.backend.requests[0]["headers"]
        ])
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])
        self.assertNotIn(b"etag", [name for name, _ in output[0]["headers"]])

    async def test_document_detail_owner_retries_changed_data_and_invalid_approval(self):
        database, _, _, front, approval = self.prepare_document_detail_owner()
        fallback = (200, [(b"content-type", b"application/json")], [b'{"document":{"id":7}}'])
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE projects SET name = 'Changed' WHERE id = 2")
        self.backend.scripted_responses = [(204, approval, [b""]), fallback]
        output = await self.request(
            front=front, method="GET", path=b"/documents/7.json", query=b"", chunks=[b""],
        )
        self.assertEqual(fallback[2][0], b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.document_detail_owned_responses)
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE projects SET name = 'Project Two' WHERE id = 2")
        for bad in (
            [*approval, (DOCUMENT_DETAIL_DOCUMENT_ID_HEADER, b"7")],
            [(name, b"07" if name == DOCUMENT_DETAIL_DOCUMENT_ID_HEADER else value)
             for name, value in approval],
            [(name, b"F" * 64 if name == DOCUMENT_DETAIL_DIGEST_HEADER else value)
             for name, value in approval],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(204, bad, [b""]), fallback]
            await self.request(
                front=front, method="GET", path=b"/documents/7.json", query=b"", chunks=[b""],
            )
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(0, front.document_detail_owned_responses)

    async def test_document_detail_owner_skips_ineligible_requests_and_token_collision(self):
        database, _, token, front, _ = self.prepare_document_detail_owner()
        for path, query, headers, chunks in (
            (b"/documents/07.json", b"", [], [b""]),
            (b"/documents/9223372036854775808.json", b"", [], [b""]),
            (b"/documents/7.xml", b"", [], [b""]),
            (b"/documents/7.json", b"include=attachments", [], [b""]),
            (b"/documents/7.json", b"", [(b"if-none-match", b'"tag"')], [b""]),
            (b"/documents/7.json", b"", [(b"range", b"bytes=0-1")], [b""]),
            (b"/documents/7.json", b"", [(b"x-redmine-nometa", b"1")], [b""]),
            (b"/documents/7.json", b"", [], [b"body"]),
        ):
            self.backend.requests.clear()
            await self.request(
                front=front, method="GET", path=path, query=query, chunks=chunks,
                headers=[(b"host", b"redmine.example.test"), *headers],
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(DOCUMENT_DETAIL_PREFLIGHT_HEADER, [
                name for name, _ in self.backend.requests[0]["headers"]
            ])
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                documents_database=database, documents_owner_mode=True,
                documents_owner_token=token,
                document_detail_database=database, document_detail_owner_mode=True,
                document_detail_owner_token=token,
            )

    def prepare_issue_relations_owner(self):
        database_path = Path(self.directory.name) / "relations.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, admin INTEGER);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, status INTEGER, is_public INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                CREATE TABLE issues (id INTEGER PRIMARY KEY, project_id INTEGER, is_private INTEGER);
                CREATE TABLE issue_relations (id INTEGER PRIMARY KEY, issue_from_id INTEGER,
                    issue_to_id INTEGER, relation_type TEXT, delay INTEGER);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (3, 'User', 1, 1);
                INSERT INTO projects VALUES (2, 1, 1);
                INSERT INTO enabled_modules VALUES (1, 2, 'issue_tracking');
                INSERT INTO issues VALUES (7, 2, 0), (8, 2, 0);
                INSERT INTO issue_relations VALUES (9, 7, 8, 'blocks', NULL);
            """)
        token = b"synthetic-issue-relations-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            issue_relations_database=database_path,
            issue_relations_owner_mode=True,
            issue_relations_owner_token=token,
        )
        approval = [
            (ISSUE_RELATIONS_PREFLIGHT_HEADER, b"approved"),
            (ISSUE_RELATIONS_ISSUE_ID_HEADER, b"7"),
            (ISSUE_RELATIONS_PROJECT_ID_HEADER, b"2"),
            (ISSUE_RELATIONS_ADMIN_ID_HEADER, b"3"),
        ]
        return database_path, token, front, approval

    async def test_issue_relations_owner_uses_bound_snapshot_and_strips_headers(self):
        database, token, front, approval = self.prepare_issue_relations_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [*approval, (b"etag", b'"stale"')]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/issues/7/relations.json", query=b"",
            chunks=[b""], headers=[
                (b"host", b"redmine.example.test"),
                (ISSUE_RELATIONS_PROJECT_ID_HEADER, b"99"),
                (ISSUE_RELATIONS_PREFLIGHT_HEADER, b"forged"),
            ],
        )
        expected = issue_relations_json(
            database, 7, expected_issue_id=7, expected_project_id=2,
            expected_admin_id=3,
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.issue_relations_owned_responses)
        self.assertIn((ISSUE_RELATIONS_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        self.assertNotIn(ISSUE_RELATIONS_PROJECT_ID_HEADER, [name for name, _ in self.backend.requests[0]["headers"]])
        self.assertNotIn(b"etag", [name for name, _ in output[0]["headers"]])
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

    async def test_issue_relations_owner_retries_changed_authorization_and_bad_ids(self):
        database, _, front, approval = self.prepare_issue_relations_owner()
        self.backend.scripted_responses = [
            (204, approval, [b""]),
            (403, [(b"content-type", b"text/plain")], [b"denied"]),
        ]

        def revoked_admin(path, issue_id, **bindings):
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute("UPDATE users SET admin = 0 WHERE id = 3")
            return issue_relations_json(path, issue_id, **bindings)

        with patch("python_front_controller.issue_relations_json", side_effect=revoked_admin):
            output = await self.request(
                front=front, method="GET", path=b"/issues/7/relations.json",
                query=b"", chunks=[b""],
            )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.issue_relations_owned_responses)
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in self.backend.requests[-1]["headers"]])

        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE users SET admin = 1 WHERE id = 3")
        for bad_headers in (
            [*approval, (ISSUE_RELATIONS_ADMIN_ID_HEADER, b"3")],
            [(name, b"03" if name == ISSUE_RELATIONS_ADMIN_ID_HEADER else value)
             for name, value in approval],
            [(name, b"4" if name == ISSUE_RELATIONS_PROJECT_ID_HEADER else value)
             for name, value in approval],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [
                (204, bad_headers, [b""]),
                (200, [(b"content-type", b"application/json")], [b'{"relations":[]}']),
            ]
            output = await self.request(
                front=front, method="GET", path=b"/issues/7/relations.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(0, front.issue_relations_owned_responses)

    def prepare_issue_relation_detail_owner(self):
        database, _, _, _ = self.prepare_issue_relations_owner()
        token = b"synthetic-issue-relation-detail-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            issue_relation_detail_database=database,
            issue_relation_detail_owner_mode=True,
            issue_relation_detail_owner_token=token,
        )
        approval = [
            (ISSUE_RELATION_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (ISSUE_RELATION_DETAIL_RELATION_ID_HEADER, b"9"),
            (ISSUE_RELATION_DETAIL_FROM_ID_HEADER, b"7"),
            (ISSUE_RELATION_DETAIL_TO_ID_HEADER, b"8"),
            (ISSUE_RELATION_DETAIL_PROJECT_ID_HEADER, b"2"),
            (ISSUE_RELATION_DETAIL_ADMIN_ID_HEADER, b"3"),
        ]
        return database, token, front, approval

    async def test_issue_relation_detail_owner_bound_snapshot_and_headers(self):
        database, token, front, approval = self.prepare_issue_relation_detail_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [*approval, (b"etag", b'"stale"')]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/relations/9.json", query=b"",
            chunks=[b""], headers=[
                (b"host", b"redmine.example.test"),
                (ISSUE_RELATION_DETAIL_PROJECT_ID_HEADER, b"99"),
                (ISSUE_RELATION_DETAIL_PREFLIGHT_HEADER, b"forged"),
            ],
        )
        expected = issue_relation_detail_json(
            database, 9, expected_relation_id=9, expected_from_id=7,
            expected_to_id=8, expected_project_id=2, expected_admin_id=3,
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.issue_relation_detail_owned_responses)
        self.assertIn((ISSUE_RELATION_DETAIL_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        self.assertNotIn(
            ISSUE_RELATION_DETAIL_PROJECT_ID_HEADER,
            [name for name, _ in self.backend.requests[0]["headers"]],
        )
        self.assertNotIn(b"etag", [name for name, _ in output[0]["headers"]])
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in output[0]["headers"]])

    async def test_issue_relation_detail_owner_retries_changed_state_and_bad_ids(self):
        database, _, front, approval = self.prepare_issue_relation_detail_owner()
        self.backend.scripted_responses = [
            (204, approval, [b""]),
            (403, [(b"content-type", b"text/plain")], [b"denied"]),
        ]

        def changed_endpoint(path, relation_id, **bindings):
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute("UPDATE issues SET is_private = 1 WHERE id = 8")
            return issue_relation_detail_json(path, relation_id, **bindings)

        with patch("python_front_controller.issue_relation_detail_json", side_effect=changed_endpoint):
            output = await self.request(
                front=front, method="GET", path=b"/relations/9.json",
                query=b"", chunks=[b""],
            )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.issue_relation_detail_owned_responses)
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in self.backend.requests[-1]["headers"]])

        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE issues SET is_private = 0 WHERE id = 8")
        bad_approvals = (
            [*approval, (ISSUE_RELATION_DETAIL_FROM_ID_HEADER, b"7")],
            [(name, b"09" if name == ISSUE_RELATION_DETAIL_RELATION_ID_HEADER else value)
             for name, value in approval],
            [(name, b"4" if name == ISSUE_RELATION_DETAIL_TO_ID_HEADER else value)
             for name, value in approval],
        )
        for bad in bad_approvals:
            self.backend.requests.clear()
            self.backend.scripted_responses = [
                (204, bad, [b""]),
                (200, [(b"content-type", b"application/json")], [b'{"relation":{}}']),
            ]
            output = await self.request(
                front=front, method="GET", path=b"/relations/9.json",
                query=b"", chunks=[b""],
            )
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(0, front.issue_relation_detail_owned_responses)

    async def test_issue_relation_detail_owner_retries_after_read_timeout(self):
        _, _, front, approval = self.prepare_issue_relation_detail_owner()
        self.backend.scripted_responses = [
            (204, approval, [b""]),
            (200, [(b"content-type", b"application/json")], [b'{"relation":{}}']),
        ]

        def slow_render(*_args, **_kwargs):
            time.sleep(0.4)
            return b"unused"

        with patch("python_front_controller.issue_relation_detail_json", side_effect=slow_render):
            output = await self.request(
                front=front, method="GET", path=b"/relations/9.json",
                query=b"", chunks=[b""],
            )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.issue_relation_detail_owned_responses)

    async def test_issue_relation_detail_owner_rejects_unsupported_requests_and_tokens(self):
        database, token, front, _ = self.prepare_issue_relation_detail_owner()
        for path, query, headers, chunks in (
            (b"/relations/09.json", b"", [], [b""]),
            (b"/relations/9.json", b"limit=1", [], [b""]),
            (b"/relations/9.xml", b"", [], [b""]),
            (b"/relations/9.json", b"", [(b"if-none-match", b'"etag"')], [b""]),
            (b"/relations/9.json", b"", [], [b"x"]),
        ):
            self.backend.requests.clear()
            await self.request(front=front, method="GET", path=path, query=query,
                               chunks=chunks, headers=[(b"host", b"redmine.example.test"), *headers])
            self.assertEqual(1, len(self.backend.requests), (path, query, headers))
            self.assertNotIn(
                ISSUE_RELATION_DETAIL_PREFLIGHT_HEADER,
                [name for name, _ in self.backend.requests[0]["headers"]],
            )
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                issue_relations_database=database, issue_relations_owner_mode=True,
                issue_relations_owner_token=token,
                issue_relation_detail_database=database,
                issue_relation_detail_owner_mode=True,
                issue_relation_detail_owner_token=token,
            )

    def prepare_news_index_owner(self):
        database_path, _, _, _ = self.prepare_news_detail_owner()
        raw_permissions = "---\n- :view_news\n"
        digest = hashlib.sha256(raw_permissions.encode()).hexdigest().encode()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, permissions TEXT)")
            database.execute("CREATE TABLE members (id INTEGER PRIMARY KEY, project_id INTEGER, user_id INTEGER)")
            database.execute("INSERT INTO users VALUES (6, 'AnonymousUser', '', 'Anonymous')")
            database.execute("INSERT INTO users VALUES (13, 'GroupAnonymous', '', 'Anonymous users')")
            database.execute("INSERT INTO roles VALUES (5, 2, ?)", (raw_permissions,))
        token = b"synthetic-news-index-owner-token-for-tests-only"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            news_index_database=database_path, news_index_owner_mode=True,
            news_index_owner_token=token,
        )
        approval = [
            (NEWS_INDEX_PREFLIGHT_HEADER, b"approved"),
            (NEWS_INDEX_PROJECT_ID_HEADER, b"2"),
            (NEWS_INDEX_ANONYMOUS_ID_HEADER, b"6"),
            (NEWS_INDEX_GROUP_ID_HEADER, b"13"),
            (NEWS_INDEX_ROLE_ID_HEADER, b"5"),
            (NEWS_INDEX_ROLE_DIGEST_HEADER, digest),
        ]
        return database_path, token, front, approval, digest

    async def test_news_index_owner_private_binding_and_exact_response(self):
        database_path, token, front, approval, digest = self.prepare_news_index_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [*approval, (b"etag", b'"stale"')]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/projects/2/news.json", query=b"",
            chunks=[b""], headers=[
                (b"host", b"redmine.example.test"),
                (NEWS_INDEX_PROJECT_ID_HEADER, b"99"),
                (NEWS_INDEX_PREFLIGHT_HEADER, b"forged"),
            ],
        )
        expected = news_index_json(
            database_path, 2, expected_project_id=2, expected_anonymous_id=6,
            expected_group_id=13, expected_role_id=5,
            expected_role_digest=digest.decode(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.news_index_owned_responses)
        self.assertIn((NEWS_INDEX_PREFLIGHT_HEADER, token), self.backend.requests[0]["headers"])
        for private_header, _ in approval:
            self.assertNotIn(private_header, [name for name, _ in output[0]["headers"]])
            if private_header != NEWS_INDEX_PREFLIGHT_HEADER:
                self.assertNotIn(private_header, [name for name, _ in self.backend.requests[0]["headers"]])
        self.assertNotIn(b"etag", [name for name, _ in output[0]["headers"]])

    async def test_news_index_owner_retries_on_membership_race_and_bad_binding(self):
        database_path, _, front, approval, _ = self.prepare_news_index_owner()
        self.backend.scripted_responses = [
            (204, approval, [b""]),
            (403, [(b"content-type", b"text/plain")], [b"denied"]),
        ]

        def changed_membership(path, project_id, **bindings):
            with closing(sqlite3.connect(path)) as database, database:
                database.execute("INSERT INTO members VALUES (1, 2, 13)")
            return news_index_json(path, project_id, **bindings)

        with patch("python_front_controller.news_index_json", side_effect=changed_membership):
            output = await self.request(
                front=front, method="GET", path=b"/projects/2/news.json",
                query=b"", chunks=[b""],
            )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.news_index_owned_responses)
        for name, _ in approval:
            self.assertNotIn(name, [header for header, _ in self.backend.requests[-1]["headers"]])

        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("DELETE FROM members")
        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, approval, [b""]),
            (403, [(b"content-type", b"text/plain")], [b"login required"]),
        ]

        def changed_login_setting(path, project_id, **bindings):
            with closing(sqlite3.connect(path)) as database, database:
                database.execute("INSERT INTO settings VALUES (2, 'login_required', '1')")
            return news_index_json(path, project_id, **bindings)

        with patch("python_front_controller.news_index_json", side_effect=changed_login_setting):
            output = await self.request(
                front=front, method="GET", path=b"/projects/2/news.json",
                query=b"", chunks=[b""],
            )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.news_index_owned_responses)

        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, [*approval, (NEWS_INDEX_ROLE_ID_HEADER, b"5")], [b""]),
            (200, [(b"content-type", b"application/json")], [b'{"news":[]}']),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/projects/2/news.json",
            query=b"", chunks=[b""],
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.news_index_owned_responses)

    def prepare_news_detail_owner(self):
        database_path = Path(self.directory.name) / "news.sqlite3"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT)")
            database.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, status INTEGER, is_public INTEGER)")
            database.execute("CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT)")
            database.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, firstname TEXT, lastname TEXT)")
            database.execute("CREATE TABLE news (id INTEGER PRIMARY KEY, project_id INTEGER, author_id INTEGER, title TEXT, summary TEXT, description TEXT, created_on TEXT)")
            database.execute("INSERT INTO settings VALUES (1, 'rest_api_enabled', '1')")
            database.execute("INSERT INTO projects VALUES (2, 'Project', 1, 1)")
            database.execute("INSERT INTO enabled_modules VALUES (1, 2, 'news')")
            database.execute("INSERT INTO users VALUES (3, 'User', 'Jane', 'Smith')")
            database.execute("INSERT INTO news VALUES (7, 2, 3, 'Title', 'Summary', 'Body', '2024-01-01 00:00:00')")
        previous_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        if hasattr(time, "tzset"):
            time.tzset()

        def restore_tz():
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            if hasattr(time, "tzset"):
                time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-news-detail-owner-token-for-tests-only"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            news_detail_database=database_path, news_detail_owner_mode=True,
            news_detail_owner_token=token,
        )
        original = b'{"news":{"id":7,"source":"rails"}}'
        return database_path, original, token, front

    async def test_news_detail_owner_uses_private_preflight_and_exact_response(self):
        database_path, _, token, front = self.prepare_news_detail_owner()
        self.backend.response_status = 204
        self.backend.response_headers = [
            (NEWS_DETAIL_PREFLIGHT_HEADER, b"approved"),
            (NEWS_DETAIL_PROJECT_ID_HEADER, b"2"),
            (NEWS_DETAIL_AUTHOR_ID_HEADER, b"3"),
            (b"etag", b'"stale"'),
            (b"cache-control", b"public"),
            (b"set-cookie", b"session=rails; Secure; HttpOnly"),
        ]
        self.backend.response_chunks = [b""]
        output = await self.request(
            front=front, method="GET", path=b"/news/7.json", query=b"", chunks=[b""],
            headers=[
                (b"host", b"redmine.example.test"),
                (NEWS_DETAIL_PREFLIGHT_HEADER, b"forged"),
                (NEWS_DETAIL_PROJECT_ID_HEADER, b"99"),
                (NEWS_DETAIL_AUTHOR_ID_HEADER, b"99"),
            ],
        )
        expected = news_detail_json(database_path, 7, expected_project_id=2, expected_author_id=3)
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.news_detail_owned_responses)
        self.assertEqual(
            [(NEWS_DETAIL_PREFLIGHT_HEADER, token)],
            [(name, value) for name, value in self.backend.requests[-1]["headers"]
             if name == NEWS_DETAIL_PREFLIGHT_HEADER],
        )
        headers = output[0]["headers"]
        self.assertIn((b"content-length", str(len(expected)).encode()), headers)
        self.assertIn((b"cache-control", b"no-store"), headers)
        self.assertNotIn(b"etag", [name for name, _ in headers])
        self.assertNotIn(NEWS_DETAIL_PREFLIGHT_HEADER, [name for name, _ in headers])
        for private_header in (NEWS_DETAIL_PROJECT_ID_HEADER, NEWS_DETAIL_AUTHOR_ID_HEADER):
            self.assertNotIn(private_header, [name for name, _ in headers])
            self.assertNotIn(private_header, [name for name, _ in self.backend.requests[0]["headers"]])

    async def test_news_detail_owner_denial_and_changed_setting_retry_rails(self):
        database_path, original, _, front = self.prepare_news_detail_owner()
        self.backend.response_status = 403
        self.backend.response_headers = [(b"content-type", b"text/plain")]
        self.backend.response_chunks = [b"denied"]
        output = await self.request(
            front=front, method="GET", path=b"/news/7.json", query=b"", chunks=[b""],
        )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(b"denied", b"".join(item.get("body", b"") for item in output[1:]))

        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, [
                (NEWS_DETAIL_PREFLIGHT_HEADER, b"approved"),
                (NEWS_DETAIL_PROJECT_ID_HEADER, b"2"),
                (NEWS_DETAIL_AUTHOR_ID_HEADER, b"3"),
            ], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        def changed_setting(path, news_id, **bindings):
            with closing(sqlite3.connect(path)) as database, database:
                database.execute("UPDATE settings SET value = '0' WHERE name = 'rest_api_enabled'")
            return news_detail_json(path, news_id, **bindings)

        with patch("python_front_controller.news_detail_json", side_effect=changed_setting):
            output = await self.request(
                front=front, method="GET", path=b"/news/7.json", query=b"", chunks=[b""],
            )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertNotIn(NEWS_DETAIL_PREFLIGHT_HEADER, [
            name for name, _ in self.backend.requests[-1]["headers"]
        ])
        self.assertEqual(0, front.news_detail_owned_responses)

    async def test_news_detail_owner_rejects_invalid_marker_and_ineligible_requests(self):
        _, original, _, front = self.prepare_news_detail_owner()
        self.backend.scripted_responses = [
            (204, [(NEWS_DETAIL_PREFLIGHT_HEADER, b"wrong")], [b""]),
            (200, [(b"content-type", b"application/json")], [original]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/news/7.json", query=b"", chunks=[b""],
        )
        self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.backend.response_status = 200
        self.backend.response_headers = [(b"content-type", b"application/json")]
        self.backend.response_chunks = [original]
        for method, path, query, chunks, extra in (
            ("GET", b"/news/07.json", b"", [b""], []),
            ("GET", b"/news/0.json", b"", [b""], []),
            ("GET", b"/news/9223372036854775808.json", b"", [b""], []),
            ("GET", b"/news/7.xml", b"", [b""], []),
            ("POST", b"/news/7.json", b"", [b""], []),
            ("GET", b"/news/7.json", b"include=comments", [b""], []),
            ("GET", b"/news/7.json", b"", [b"body"], []),
            ("GET", b"/news/7.json", b"", [b""], [(b"range", b"bytes=0-1")]),
            ("GET", b"/news/7.json", b"", [b""], [(b"x-redmine-nometa", b"1")]),
        ):
            with self.subTest(method=method, path=path, query=query, extra=extra):
                await self.request(
                    front=front, method=method, path=path, query=query, chunks=chunks,
                    headers=[(b"host", b"redmine.example.test"), *extra],
                )
                self.assertNotIn(NEWS_DETAIL_PREFLIGHT_HEADER, [
                    name for name, _ in self.backend.requests[-1]["headers"]
                ])
        self.assertEqual(0, front.news_detail_owned_responses)

    async def test_news_detail_owner_rejects_invalid_authorization_ids(self):
        _, original, _, front = self.prepare_news_detail_owner()
        for header, values in (
            (NEWS_DETAIL_PROJECT_ID_HEADER, []),
            (NEWS_DETAIL_PROJECT_ID_HEADER, [b"2", b"2"]),
            (NEWS_DETAIL_PROJECT_ID_HEADER, [b"02"]),
            (NEWS_DETAIL_PROJECT_ID_HEADER, [b"-2"]),
            (NEWS_DETAIL_PROJECT_ID_HEADER, [b"9223372036854775808"]),
            (NEWS_DETAIL_AUTHOR_ID_HEADER, []),
            (NEWS_DETAIL_AUTHOR_ID_HEADER, [b"3", b"3"]),
            (NEWS_DETAIL_AUTHOR_ID_HEADER, [b"03"]),
        ):
            with self.subTest(header=header, values=values):
                self.backend.requests.clear()
                approval = [
                    (NEWS_DETAIL_PREFLIGHT_HEADER, b"approved"),
                    (NEWS_DETAIL_PROJECT_ID_HEADER, b"2"),
                    (NEWS_DETAIL_AUTHOR_ID_HEADER, b"3"),
                ]
                approval = [(name, value) for name, value in approval if name != header]
                approval.extend((header, value) for value in values)
                self.backend.scripted_responses = [
                    (204, approval, [b""]),
                    (200, [
                        (b"content-type", b"application/json"),
                        (NEWS_DETAIL_PROJECT_ID_HEADER, b"private"),
                        (NEWS_DETAIL_AUTHOR_ID_HEADER, b"private"),
                    ], [original]),
                ]
                output = await self.request(
                    front=front, method="GET", path=b"/news/7.json", query=b"", chunks=[b""],
                )
                self.assertEqual(original, b"".join(item.get("body", b"") for item in output[1:]))
                self.assertEqual(2, len(self.backend.requests))
                self.assertEqual(0, front.news_detail_owned_responses)
                for private_header in (NEWS_DETAIL_PROJECT_ID_HEADER, NEWS_DETAIL_AUTHOR_ID_HEADER):
                    self.assertNotIn(private_header, [name for name, _ in output[0]["headers"]])
                    self.assertNotIn(private_header, [name for name, _ in self.backend.requests[-1]["headers"]])

    async def test_news_detail_owner_reparent_to_other_public_project_retries_denial(self):
        database_path, _, _, front = self.prepare_news_detail_owner()
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute("INSERT INTO projects VALUES (4, 'Other public project', 1, 1)")
            database.execute("INSERT INTO enabled_modules VALUES (2, 4, 'news')")
        self.backend.scripted_responses = [
            (204, [
                (NEWS_DETAIL_PREFLIGHT_HEADER, b"approved"),
                (NEWS_DETAIL_PROJECT_ID_HEADER, b"2"),
                (NEWS_DETAIL_AUTHOR_ID_HEADER, b"3"),
            ], [b""]),
            (403, [(b"content-type", b"text/plain")], [b"denied by new project"]),
        ]

        def reparent(path, news_id, **bindings):
            with closing(sqlite3.connect(path)) as database, database:
                database.execute("UPDATE news SET project_id = 4 WHERE id = 7")
            return news_detail_json(path, news_id, **bindings)

        with patch("python_front_controller.news_detail_json", side_effect=reparent):
            output = await self.request(
                front=front, method="GET", path=b"/news/7.json", query=b"", chunks=[b""],
            )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(b"denied by new project", b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.news_detail_owned_responses)
        with closing(sqlite3.connect(database_path)) as database:
            self.assertEqual(4, database.execute("SELECT project_id FROM news WHERE id = 7").fetchone()[0])

    def test_news_detail_owner_rejects_unsafe_database_duplicate_token_and_non_utc(self):
        database_path, _, token, _ = self.prepare_news_detail_owner()
        with self.assertRaisesRegex(ValueError, "tokens must differ"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                news_detail_database=database_path, news_detail_owner_mode=True,
                news_detail_owner_token=token,
                documents_database=database_path, documents_owner_mode=True,
                documents_owner_token=token,
            )
        alias = Path(self.directory.name) / "news-link.sqlite3"
        alias.symlink_to(database_path)
        with self.assertRaisesRegex(ValueError, "database is invalid"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                news_detail_database=alias, news_detail_owner_mode=True,
                news_detail_owner_token=token,
            )
        os.environ["TZ"] = "Asia/Tokyo"
        if hasattr(time, "tzset"):
            time.tzset()
        with self.assertRaisesRegex(ValueError, "timezone must be UTC"):
            PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                news_detail_database=database_path, news_detail_owner_mode=True,
                news_detail_owner_token=token,
            )


    async def test_my_account_oauth_owner_and_callback_safe_fallback(self):
        database = Path(self.directory.name) / "my-account.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_tz():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

        self.addCleanup(restore_tz)
        token = b"synthetic-my-account-owner-token-for-tests"
        body = b'{"user":{"id":11,"admin":false}}'
        approval = [
            (b"cache-control", b"private, no-store"),
            (MY_ACCOUNT_PREFLIGHT_HEADER, b"approved"),
            (MY_ACCOUNT_USER_ID_HEADER, b"11"),
            (MY_ACCOUNT_DIGEST_HEADER, b"a" * 64),
        ]
        request_headers = [
            (b"host", b"redmine.example.test"),
            (b"authorization", b"Bearer " + b"x" * 40),
        ]
        with patch("python_front_controller.my_account_json", return_value=body) as render:
            front = PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                my_account_database=database, my_account_owner_mode=True,
                my_account_owner_token=token,
            )
            self.backend.scripted_responses = [
                (204, [*approval, (b"content-security-policy", b"first")], [b""]),
                (204, [*approval, (b"content-security-policy", b"second")], [b""]),
            ]
            output = await self.request(
                front=front, method="GET", path=b"/my/account.json", query=b"",
                chunks=[b""], headers=request_headers,
            )
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(body, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.my_account_owned_responses)
        self.assertIn((b"content-security-policy", b"second"), output[0]["headers"])
        self.assertNotIn((b"content-security-policy", b"first"), output[0]["headers"])
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                      output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(body).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        self.assertFalse(any(name.startswith(MY_ACCOUNT_PREFIX)
                             for name, _ in output[0]["headers"]))
        self.assertEqual(2, len([req for req in self.backend.requests
                                 if (MY_ACCOUNT_PREFLIGHT_HEADER, token) in req["headers"]]))
        render.assert_called_once_with(
            database, expected_user_id=11, expected_digest="a" * 64,
        )

        ordinary_204 = (204, [(b"cache-control", b"private")], [b""])
        for responses, expected_count in (
            ([ordinary_204], 1),
            ([(204, approval, [b""]), ordinary_204], 2),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = responses
            with patch("python_front_controller.my_account_json", return_value=body):
                output = await self.request(
                    front=front, method="GET", path=b"/my/account.json",
                    query=b"", chunks=[b""], headers=request_headers,
                )
            self.assertEqual(204, output[0]["status"])
            self.assertEqual(expected_count, len(self.backend.requests))

        fallback = (200, [(b"content-type", b"application/json")], [b'{"rails":true}'])
        for responses, expected_count, marker_free_last in (
            ([(204, [*approval, (MY_ACCOUNT_DIGEST_HEADER, b"b" * 64)], [b""]), fallback], 2, True),
            ([(204, approval, [b""]), (204, [*approval, (b"set-cookie", b"x=y")], [b""]), fallback], 3, True),
            ([(204, approval, [b""]), fallback], 2, False),
            ([fallback], 1, False),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = responses
            with patch("python_front_controller.my_account_json", return_value=body):
                output = await self.request(
                    front=front, method="GET", path=b"/my/account.json",
                    query=b"", chunks=[b""], headers=request_headers,
                )
            self.assertEqual(expected_count, len(self.backend.requests))
            self.assertEqual(fallback[2][0], b"".join(item.get("body", b"") for item in output[1:]))
            if marker_free_last:
                self.assertNotIn(MY_ACCOUNT_PREFLIGHT_HEADER,
                                 [name for name, _ in self.backend.requests[-1]["headers"]])

        for extra_headers in (
            [], [(b"x-redmine-api-key", b"key")], [(b"cookie", b"session=x")],
            [(MY_ACCOUNT_PREFLIGHT_HEADER, b"forged")],
            [(b"authorization", b"Bearer " + b"x" * 40),
             (b"authorization", b"Bearer " + b"y" * 40)],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [fallback]
            headers = [(b"host", b"redmine.example.test"), *extra_headers]
            if extra_headers and extra_headers[0][0] != b"authorization":
                headers.append((b"authorization", b"Bearer " + b"x" * 40))
            output = await self.request(
                front=front, method="GET", path=b"/my/account.json",
                query=b"", chunks=[b""], headers=headers,
            )
            self.assertEqual(1, len(self.backend.requests))
            self.assertEqual(200, output[0]["status"])
            self.assertNotIn(MY_ACCOUNT_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])


    def prepare_issue_status_xml_owner(self):
        database = Path(self.directory.name) / "status_xml.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT);
                CREATE TABLE issue_statuses (id INTEGER PRIMARY KEY, position INTEGER,
                    name TEXT, is_closed INTEGER, description TEXT);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO issue_statuses VALUES (3, 1, 'New & <', 0, NULL);
            """)
        digest = issue_status_xml_digest((
            "issue-status-xml-v1", 7, "login_required=0", "rest_api_enabled=1",
            1, 3, 1, "New & <", 0, None,
        )).encode("ascii")
        token = b"synthetic-issue-status-xml-token-12345"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            issue_status_xml_database=database,
            issue_status_xml_owner_mode=True,
            issue_status_xml_owner_token=token,
        )
        approval = (
            204,
            [(ISSUE_STATUS_XML_PREFLIGHT_HEADER, b"approved"),
             (ISSUE_STATUS_XML_ANONYMOUS_ID_HEADER, b"7"),
             (ISSUE_STATUS_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN")],
            [b""],
        )
        return database, front, approval

    async def test_issue_status_xml_owner_uses_two_approvals_and_native_headers(self):
        database, front, approval = self.prepare_issue_status_xml_owner()
        self.backend.scripted_responses = [approval, approval]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/issue_statuses.xml",
                query=b"", chunks=[b""],
            )
            expected = issue_status_xml(
                database, expected_anonymous_id=7,
                expected_digest=approval[1][2][1].decode("ascii"),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(message.get("body", b"") for message in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.issue_status_xml_owned_responses)
        self.assertIn((b"content-type", b"application/xml; charset=utf-8"), output[0]["headers"])
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), output[0]["headers"])
        self.assertIn((b"x-frame-options", b"SAMEORIGIN"), output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(expected).hexdigest()[:32].encode() + b'"'), output[0]["headers"])
        self.assertFalse(any(name.startswith(ISSUE_STATUS_XML_PREFIX) for name, _ in output[0]["headers"]))
        for request in self.backend.requests:
            self.assertIn((ISSUE_STATUS_XML_PREFLIGHT_HEADER, front.issue_status_xml_owner_token), request["headers"])

    async def test_reference_xml_rejects_mixed_approvals_on_either_leg(self):
        try:
            with patch.dict(os.environ, TZ="UTC"):
                time.tzset()
                for route, path in (("issue_status_xml", b"/issue_statuses.xml"),
                                    ("tracker_xml", b"/trackers.xml")):
                    _, front, approval = getattr(self, f"prepare_{route}_owner")()
                    mixed = (204, approval[1] + [(ISSUE_STATUS_JSON_PREFLIGHT_HEADER, b"approved")],
                             [b""])
                    for leg in (1, 2):
                        with self.subTest(route=route, leg=leg):
                            self.backend.requests.clear()
                            self.backend.scripted_responses = [approval] * (leg - 1) + [mixed]
                            output = await self.request(
                                front=front, method="GET", path=path, query=b"", chunks=[b""],
                                headers=self.tracker_xml_headers(),
                            )
                            self.assert_xml_fail_closed(output, leg)
                            self.assertEqual(0, getattr(front, f"{route}_owned_responses"))
        finally:
            time.tzset()

    async def test_issue_status_xml_owner_rejects_ambiguous_204_and_preserves_plugin_native(self):
        _, front, approval = self.prepare_issue_status_xml_owner()
        ordinary_204 = (204, [(b"cache-control", b"no-store")], [b""])
        self.backend.scripted_responses = [ordinary_204]
        output = await self.request(
            front=front, method="GET", path=b"/issue_statuses.xml", query=b"", chunks=[b""],
        )
        self.assert_xml_fail_closed(output, 1)
        self.backend.requests.clear()
        self.backend.scripted_responses = [approval, ordinary_204]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/issue_statuses.xml", query=b"", chunks=[b""],
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assert_xml_fail_closed(output, 2)
        self.backend.requests.clear()
        plugin = (200, [(b"content-type", b"application/xml")], [b"<plugin/>"])
        self.backend.scripted_responses = [plugin]
        output = await self.request(
            front=front, method="GET", path=b"/issue_statuses.xml", query=b"", chunks=[b""],
        )
        self.assertEqual(b"<plugin/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.issue_status_xml_owned_responses)

    async def test_issue_status_xml_owner_rejects_forwarding_spoof_and_stale_snapshot(self):
        database, front, approval = self.prepare_issue_status_xml_owner()
        self.backend.scripted_responses = [(200, [], [b"<rails/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/issue_statuses.xml", query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"), (b"x-forwarded-for", b"198.51.100.1")],
        )
        self.assertEqual(b"<rails/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertFalse(any(name == ISSUE_STATUS_XML_PREFLIGHT_HEADER for name, _ in self.backend.requests[0]["headers"]))
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE issue_statuses SET name = 'Changed' WHERE id = 3")
        self.backend.requests.clear()
        self.backend.scripted_responses = [approval, (200, [], [b"<fallback/>"])]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/issue_statuses.xml", query=b"", chunks=[b""],
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assert_xml_fail_closed(output, 1)


    def prepare_role_detail_xml_owner(self):
        database = Path(self.directory.name) / "role_detail_xml.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, name TEXT,
                    assignable INTEGER, issues_visibility TEXT, time_entries_visibility TEXT,
                    users_visibility TEXT, permissions TEXT);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO roles VALUES (3, 0, 'A & <B>', 1, 'all', 'own',
                    'members_of_visible_projects', '- :view_issues');
            """)
        digest = role_detail_xml_digest([
            "role-detail-xml-v1", 7, 3, "login_required=0", "rest_api_enabled=1", 0,
            "A & <B>", "A & <B>", True, "all", "own",
            "members_of_visible_projects", "- :view_issues", 1, "view_issues",
        ]).encode("ascii")
        token = b"synthetic-role-detail-xml-token-for-tests"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            role_detail_xml_database=database, role_detail_xml_owner_mode=True,
            role_detail_xml_owner_token=token,
        )
        approval = (
            204,
            [(ROLE_DETAIL_XML_PREFLIGHT_HEADER, b"approved"),
             (ROLE_DETAIL_XML_ANONYMOUS_ID_HEADER, b"7"),
             (ROLE_DETAIL_XML_ROLE_ID_HEADER, b"3"),
             (ROLE_DETAIL_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"date", b"Sun, 06 Nov 1994 08:49:37 GMT"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return database, front, approval

    async def test_role_detail_xml_owner_uses_two_approvals_and_native_headers(self):
        database, front, approval = self.prepare_role_detail_xml_owner()
        self.backend.scripted_responses = [approval, approval]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/roles/3.xml", query=b"",
                chunks=[b""], headers=self.roles_xml_headers(),
            )
            expected = role_detail_xml(
                database, 3, expected_anonymous_id=7,
                expected_role_id=3, expected_digest=approval[1][3][1].decode("ascii"),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(1, front.role_detail_xml_owned_responses)
        self.assertEqual(2, len(self.backend.requests))
        self.assertIn((b"content-type", b"application/xml; charset=utf-8"), output[0]["headers"])
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), output[0]["headers"])
        self.assertIn((b"date", b"Sun, 06 Nov 1994 08:49:37 GMT"), output[0]["headers"])
        self.assertIn((b"x-frame-options", b"SAMEORIGIN"), output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(expected).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        self.assertFalse(any(name.startswith(b"x-redmine-python-") for name, _ in output[0]["headers"]))
        for request in self.backend.requests:
            self.assertIn((ROLE_DETAIL_XML_PREFLIGHT_HEADER, front.role_detail_xml_owner_token),
                          request["headers"])

    async def test_role_detail_xml_rejects_malformed_and_mixed_approvals(self):
        _, front, approval = self.prepare_role_detail_xml_owner()
        for headers in (
            approval[1] + [(ROLE_DETAIL_XML_DIGEST_HEADER, approval[1][3][1])],
            approval[1] + [(b"set-cookie", b"unexpected=1")],
            approval[1] + [(b"content-encoding", b"gzip")],
            approval[1] + [(b"transfer-encoding", b"chunked")],
            approval[1] + [(b"etag", b'"unexpected"')],
            approval[1] + [(b"x-redmine-python-other", b"approved")],
            [(name, value) for name, value in approval[1] if name != b"date"],
            [(name, value) for name, value in approval[1] if name != b"x-frame-options"],
            [(name, value) for name, value in approval[1] if name != b"referrer-policy"],
            [(name, b"Mon, 06 Nov 1994 08:49:37 GMT" if name == b"date" else value)
             for name, value in approval[1]],
            [(name, b"invalid" if name == b"date" else value)
             for name, value in approval[1]],
        ):
            with self.subTest(headers=headers):
                self.assertIsNone(front._role_approval(204, headers, b"", detail=True, as_json=False))
        self.assertIsNone(front._role_approval(204, approval[1], b"body", detail=True, as_json=False))
        self.backend.scripted_responses = [
            (204, approval[1] + [(b"set-cookie", b"bad=1")], [b""]),
            (200, [(b"content-type", b"application/xml")], [b"<rails/>"]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/roles/3.xml", query=b"",
            chunks=[b""], headers=self.roles_xml_headers(),
        )
        self.assert_xml_fail_closed(output, 1)

        self.assertEqual(0, front.role_detail_xml_owned_responses)

    async def test_role_detail_xml_missing_stable_header_at_either_approval_fails_closed(self):
        _, front, approval = self.prepare_role_detail_xml_owner()
        stable = (
            b"x-frame-options", b"x-xss-protection", b"x-content-type-options",
            b"x-download-options", b"x-permitted-cross-domain-policies",
            b"referrer-policy", b"date",
        )
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            for omitted in stable:
                for position in (0, 1):
                    with self.subTest(omitted=omitted, position=position):
                        missing = (204, [(name, value) for name, value in approval[1]
                                         if name != omitted], [b""])
                        marked = [approval, approval]
                        marked[position] = missing
                        self.backend.requests.clear()
                        self.backend.scripted_responses = marked[:position + 1] + [
                            (200, [(b"content-type", b"application/xml")], [b"<rails/>"])
                        ]
                        output = await self.request(
                            front=front, method="GET", path=b"/roles/3.xml", query=b"",
                            chunks=[b""], headers=self.roles_xml_headers(),
                        )
                        self.assert_xml_fail_closed(output, position + 1)
                        self.assertEqual(0, front.role_detail_xml_owned_responses)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_role_detail_xml_plugin_and_ineligible_requests_are_single_pass(self):
        _, front, _ = self.prepare_role_detail_xml_owner()
        for headers in (
            [(b"host", b"redmine.example.test")],
            self.roles_xml_headers() + [(b"cookie", b"session=1")],
            self.roles_xml_headers() + [(b"if-none-match", b'"old"')],
            self.roles_xml_headers() + [(b"x-redmine-python-other", b"forged")],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(200, [], [b"<rails/>"])]
            output = await self.request(
                front=front, method="GET", path=b"/roles/3.xml", query=b"",
                chunks=[b""], headers=headers,
            )
            self.assertEqual(b"<rails/>", output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(ROLE_DETAIL_XML_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])
        for status, body in ((200, b"<plugin/>"), (401, b"unauthorized"), (404, b"missing")):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(status, [(b"content-type", b"application/xml")], [body])]
            output = await self.request(
                front=front, method="GET", path=b"/roles/3.xml", query=b"",
                chunks=[b""], headers=self.roles_xml_headers(),
            )
            self.assertEqual(status, output[0]["status"])
            self.assertEqual(body, output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))
            self.assertEqual(0, front.role_detail_xml_owned_responses)

    async def test_role_detail_xml_second_approval_passes_native_once(self):
        _, front, approval = self.prepare_role_detail_xml_owner()
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()

            self.backend.scripted_responses = [
                approval,
                (200, [(b"content-type", b"application/xml"),
                       (b"set-cookie", b"plugin=1")], [b"<plugin/>"]),
            ]
            output = await self.request(
                front=front, method="GET", path=b"/roles/3.xml", query=b"",
                chunks=[b""], headers=self.roles_xml_headers(),
            )
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(b"<plugin/>", output[1]["body"])
            self.assertIn((b"set-cookie", b"plugin=1"), output[0]["headers"])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(0, front.role_detail_xml_owned_responses)
            self.backend.requests.clear()
            self.backend.scripted_responses = [
                approval,
                (204, approval[1] + [(b"etag", b'"bad"')], [b""]),
                (200, [(b"content-type", b"application/xml")], [b"<rails/>"]),
            ]
            output = await self.request(
                front=front, method="GET", path=b"/roles/3.xml", query=b"",
                chunks=[b""], headers=self.roles_xml_headers(),
            )
            self.assert_xml_fail_closed(output, 2)
            self.assertEqual(0, front.role_detail_xml_owned_responses)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_role_detail_xml_callback_installed_between_approvals_never_replays(self):
        _, front, approval = self.prepare_role_detail_xml_owner()
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()

            def without_date(response):
                return {
                    **response,
                    "headers": [
                        (name, value)
                        for name, value in response["headers"]
                        if name != b"date"
                    ],
                }

            for mode in ("write", "cookie"):
                with self.subTest(mode=mode):
                    calls = []
                    writes = []
                    self.backend.requests.clear()

                    def after_request(request):
                        if len(self.backend.requests) > 1:
                            calls.append(request)
                            if mode == "write":
                                writes.append(request)

                    self.backend.http_callback = after_request
                    ordinary_headers = [(b"content-type", b"application/xml"),
                                        (b"cache-control", b"private")]
                    if mode == "cookie":
                        ordinary_headers.append((b"set-cookie", b"synthetic_callback=1"))
                    ordinary = (200, ordinary_headers, [b"<rails/>"])
                    self.backend.scripted_responses = [approval, ordinary, ordinary]
                    marked = await self.request(
                        front=front, method="GET", path=b"/roles/3.xml", query=b"",
                        chunks=[b""], headers=self.roles_xml_headers(),
                    )
                    self.assertEqual(2, len(self.backend.requests))
                    self.assertEqual(1, len(calls))
                    self.assertEqual(1 if mode == "write" else 0, len(writes))
                    self.assertEqual(0, front.role_detail_xml_owned_responses)
                    self.assertFalse(any(name.startswith(b"x-redmine-python-")
                                         for name, _ in marked[0]["headers"]))
                    native = await self.request(
                        front=front, method="GET", path=b"/roles/3.xml", query=b"",
                        chunks=[b""], headers=self.roles_xml_headers() + [(b"cookie", b"native=1")],
                    )
                    for response in (marked[0], native[0]):
                        dates = [
                            value for name, value in response["headers"]
                            if name == b"date"
                        ]
                        self.assertEqual(1, len(dates))
                        self.assertIsNotNone(
                            parsedate_to_datetime(dates[0].decode("ascii"))
                        )
                    self.assertEqual(without_date(marked[0]), without_date(native[0]))
                    self.assertEqual(
                        b"".join(item.get("body", b"") for item in marked[1:]),
                        b"".join(item.get("body", b"") for item in native[1:]),
                    )
                    self.assertEqual(3, len(self.backend.requests))
                    self.assertEqual(2, len(calls))
                    self.assertEqual(2 if mode == "write" else 0, len(writes))
                    self.assertNotIn(ROLE_DETAIL_XML_PREFLIGHT_HEADER,
                                     [name for name, _ in self.backend.requests[-1]["headers"]])
        finally:
            self.backend.http_callback = None
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_role_detail_xml_unmarked_no_content_never_replays(self):
        _, front, approval = self.prepare_role_detail_xml_owner()
        for scripted in (
            [(204, [(b"cache-control", b"private")], [b""])],
            [approval, (204, [(b"cache-control", b"private")], [b""])],
        ):
            with self.subTest(position=len(scripted)):
                self.backend.requests.clear()
                self.backend.scripted_responses = scripted.copy()
                previous_tz = os.environ.get("TZ")
                try:
                    os.environ["TZ"] = "UTC"
                    time.tzset()
                    output = await self.request(
                        front=front, method="GET", path=b"/roles/3.xml", query=b"",
                        chunks=[b""], headers=self.roles_xml_headers(),
                    )
                finally:
                    if previous_tz is None:
                        os.environ.pop("TZ", None)
                    else:
                        os.environ["TZ"] = previous_tz
                    time.tzset()
                self.assertEqual(502, output[0]["status"])
                self.assertEqual(len(scripted), len(self.backend.requests))
                self.assertEqual(0, front.role_detail_xml_owned_responses)

    def prepare_roles_xml_owner(self):
        database = Path(self.directory.name) / "roles_xml.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, position INTEGER, builtin INTEGER, name TEXT);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO roles VALUES (3, 1, 0, 'A & <B>');
            """)
        digest = roles_xml_digest([
            "roles-xml-v1", 7, "login_required=0", "rest_api_enabled=1", 1,
            3, 1, 0, "A & <B>", "A & <B>",
        ]).encode("ascii")
        token = b"synthetic-roles-xml-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            roles_xml_database=database, roles_xml_owner_mode=True,
            roles_xml_owner_token=token,
        )
        approval = (
            204,
            [(ROLES_XML_PREFLIGHT_HEADER, b"approved"),
             (ROLES_XML_ANONYMOUS_ID_HEADER, b"7"),
             (ROLES_XML_COUNT_HEADER, b"1"),
             (ROLES_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"date", b"Sun, 06 Nov 1994 08:49:37 GMT"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return database, front, approval

    @staticmethod
    def roles_xml_headers():
        return [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]

    async def test_role_json_approvals_bind_format_identity_and_permissions(self):
        try:
            with patch.dict(os.environ, TZ="UTC"):
                time.tzset()
                for name, path, digest in (
                    ("roles", b"/roles.json", roles_xml_digest([
                        "roles-json-v1", 7, "login_required=0", "rest_api_enabled=1", 1,
                        3, 1, 0, "A & <B>", "A & <B>",
                    ])),
                    ("role_detail", b"/roles/3.json", role_detail_xml_digest([
                        "role-detail-json-v1", 7, 3, "login_required=0", "rest_api_enabled=1", 0,
                        "A & <B>", "A & <B>", True, "all", "own",
                        "members_of_visible_projects", "- :view_issues", 1, "view_issues",
                    ])),
                ):
                    db, front, xml = getattr(self, f"prepare_{name}_xml_owner")()
                    token = b"synthetic-separate-anonymous-role-json-token"
                    setattr(front, f"{name}_json_owner_token", token)
                    headers = [(key.replace(b"-xml-", b"-json-"), value) for key, value in xml[1]]
                    stale = (204, headers, [b""])
                    good = (204, [(key, digest.encode() if key.endswith(b"-digest") else value)
                                  for key, value in headers], [b""])
                    for replies in ([xml], [stale], [good, xml], [good, stale], [good, good]):
                        self.backend.requests.clear()
                        self.backend.scripted_responses = list(replies)
                        output = await self.request(front=front, method="GET", path=path, query=b"",
                                                    chunks=[b""], headers=self.roles_xml_headers())
                        if replies != [good, good]:
                            self.assert_xml_fail_closed(output, len(replies))
                            self.assertEqual(0, getattr(front, f"{name}_json_owned_responses"))
                            continue
                        self.assertEqual(output[0]["status"], 200)
                        self.assertEqual(len(self.backend.requests), 2)
                        self.assertEqual(1, getattr(front, f"{name}_json_owned_responses"))
                        self.assertEqual(0, getattr(front, f"{name}_xml_owned_responses"))
                        for request in self.backend.requests:
                            self.assertIn((headers[0][0], token), request["headers"])
                        self.assertIn(b"A \\u0026 \\u003cB\\u003e", output[1]["body"])
                    if name == "role_detail":
                        self.assertIn(b'"permissions":["view_issues"]', output[1]["body"])
                        with closing(sqlite3.connect(db)) as conn, conn:
                            conn.execute("UPDATE roles SET permissions='- :edit_issues'")
                        self.backend.requests.clear()
                        self.backend.scripted_responses = [good, good]
                        output = await self.request(front=front, method="GET", path=path, query=b"",
                                                    chunks=[b""], headers=self.roles_xml_headers())
                        self.assert_xml_fail_closed(output, 1)
        finally:
            time.tzset()

    async def test_roles_xml_owner_uses_two_approvals_and_native_headers(self):
        database, front, approval = self.prepare_roles_xml_owner()
        self.backend.scripted_responses = [approval, approval]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/roles.xml", query=b"", chunks=[b""],
                headers=self.roles_xml_headers(),
            )
            expected = roles_xml(
                database, expected_anonymous_id=7, expected_count=1,
                expected_digest=approval[1][3][1].decode("ascii"),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(message.get("body", b"") for message in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.roles_xml_owned_responses)
        self.assertIn((b"content-type", b"application/xml; charset=utf-8"), output[0]["headers"])
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), output[0]["headers"])
        self.assertIn((b"x-frame-options", b"SAMEORIGIN"), output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(expected).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        self.assertFalse(any(name.startswith(b"x-redmine-python-") for name, _ in output[0]["headers"]))
        for request in self.backend.requests:
            self.assertIn((ROLES_XML_PREFLIGHT_HEADER, front.roles_xml_owner_token),
                          request["headers"])

    async def test_roles_xml_owner_rejects_stale_and_mixed_approvals(self):
        database, front, approval = self.prepare_roles_xml_owner()
        mixed = (204, approval[1] + [(b"x-redmine-python-other-preflight", b"approved")], [b""])
        self.assertIsNone(front._role_approval(*mixed[:2], b"", detail=False, as_json=False))
        for headers in (
            approval[1] + [(ROLES_XML_COUNT_HEADER, b"1")],
            [pair for pair in approval[1] if pair[0] != ROLES_XML_COUNT_HEADER],
            approval[1] + [(b"set-cookie", b"session=unexpected")],
            approval[1] + [(b"content-encoding", b"gzip")],
            approval[1] + [(b"transfer-encoding", b"chunked")],
        ):
            self.assertIsNone(front._role_approval(204, headers, b"", detail=False, as_json=False))
        self.assertIsNone(front._role_approval(204, approval[1], b"unexpected", detail=False, as_json=False))
        self.backend.scripted_responses = [mixed, (200, [], [b"<rails/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/roles.xml", query=b"", chunks=[b""],
            headers=self.roles_xml_headers(),
        )
        self.assert_xml_fail_closed(output, 1)
        self.backend.requests.clear()
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE roles SET name = 'Changed' WHERE id = 3")
        self.backend.scripted_responses = [approval, (200, [], [b"<fallback/>"])]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/roles.xml", query=b"", chunks=[b""],
                headers=self.roles_xml_headers(),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assert_xml_fail_closed(output, 1)
        self.assertEqual(0, front.roles_xml_owned_responses)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE roles SET name = 'A & <B>' WHERE id = 3")
        second = (
            204,
            [(name, b"0" * 64 if name == ROLES_XML_DIGEST_HEADER else value)
             for name, value in approval[1]],
            [b""],
        )
        self.backend.requests.clear()
        self.backend.scripted_responses = [
            approval, second, (200, [(b"content-type", b"application/xml")], [b"<rails/>"]),
        ]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/roles.xml", query=b"", chunks=[b""],
                headers=self.roles_xml_headers(),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assert_xml_fail_closed(output, 2)
        self.assertEqual(0, front.roles_xml_owned_responses)

    async def test_roles_xml_owner_rejects_unmarked_204_without_replay(self):
        _, front, approval = self.prepare_roles_xml_owner()
        stripped = (
            204,
            [(name, value) for name, value in approval[1]
             if not name.startswith(b"x-redmine-python-")],
            [b""],
        )
        ordinary_headers = [
            (b"content-type", b"application/xml; charset=utf-8"),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"x-frame-options", b"SAMEORIGIN"),
            (b"x-redmine-python-other", b"private"),
        ]
        ordinary = (200, ordinary_headers, [b"<roles/>"])
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            for replies, expected_marked in (
                ([stripped, ordinary], [True, False]),
                ([approval, stripped, ordinary], [True, True, False]),
            ):
                with self.subTest(marked=expected_marked):
                    self.backend.requests.clear()
                    self.backend.scripted_responses = replies
                    output = await self.request(
                        front=front, method="GET", path=b"/roles.xml", query=b"",
                        chunks=[b""], headers=self.roles_xml_headers(),
                    )
                    self.assert_xml_fail_closed(output, len(expected_marked) - 1)
                    self.assertEqual(expected_marked[:-1], [
                        (ROLES_XML_PREFLIGHT_HEADER, front.roles_xml_owner_token)
                        in request["headers"] for request in self.backend.requests
                    ])
                    self.assertEqual(0, front.roles_xml_owned_responses)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_roles_xml_owner_passes_second_unmarked_200_once(self):
        _, front, approval = self.prepare_roles_xml_owner()
        second_headers = [
            (b"content-type", b"application/xml; charset=utf-8"),
            (b"content-length", b"8"),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"x-frame-options", b"SAMEORIGIN"),
        ]
        self.backend.scripted_responses = [
            approval, (200, second_headers, [b"<roles/>"]),
        ]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/roles.xml", query=b"",
                chunks=[b""], headers=self.roles_xml_headers(),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(second_headers, [
            (name, value) for name, value in output[0]["headers"]
            if name != b"date"
        ])
        self.assertEqual(1, sum(
            name == b"date" for name, _ in output[0]["headers"]
        ))
        self.assertEqual(b"<roles/>", output[1]["body"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertTrue(all(
            (ROLES_XML_PREFLIGHT_HEADER, front.roles_xml_owner_token)
            in request["headers"] for request in self.backend.requests
        ))
        self.assertEqual(0, front.roles_xml_owned_responses)
        self.assertFalse(any(
            name.startswith(b"x-redmine-python-") for name, _ in output[0]["headers"]
        ))

    async def test_roles_xml_owner_passes_plugin_and_rejects_ineligible_requests(self):
        _, front, _ = self.prepare_roles_xml_owner()
        for headers in (
            [(b"host", b"redmine.example.test")],
            self.roles_xml_headers() + [(b"accept-encoding", b"gzip")],
            self.roles_xml_headers() + [(b"x-forwarded-for", b"198.51.100.1")],
            self.roles_xml_headers() + [(b"x-redmine-python-other", b"client")],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(200, [], [b"<rails/>"])]
            output = await self.request(
                front=front, method="GET", path=b"/roles.xml", query=b"", chunks=[b""],
                headers=headers,
            )
            self.assertEqual(b"<rails/>", output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(ROLES_XML_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])
        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (200, [(b"content-type", b"application/xml")], [b"<plugin/>"]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/roles.xml", query=b"", chunks=[b""],
            headers=self.roles_xml_headers(),
        )
        self.assertEqual(b"<plugin/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.roles_xml_owned_responses)

    def prepare_queries_xml_owner(self):
        database = Path(self.directory.name) / "queries_xml.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER);
                CREATE TABLE queries (id INTEGER PRIMARY KEY, type TEXT, name TEXT,
                    visibility INTEGER, project_id INTEGER);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO users VALUES (8, 'GroupAnonymous', 1, 'Anonymous users');
                INSERT INTO roles VALUES (9, 2);
                INSERT INTO queries VALUES (11, 'IssueQuery', 'A & <B>', 2, NULL);
            """)
        digest = queries_xml_digest([
            "redmine.queries.xml.approval.v1", 7, 9, 8,
            "login_required=0", "rest_api_enabled=1", 1, 0, 25,
            11, "A & <B>", 2, None, True,
        ]).encode("ascii")
        token = b"synthetic-queries-xml-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            queries_xml_database=database, queries_xml_owner_mode=True,
            queries_xml_owner_token=token,
        )
        approval = (
            204,
            [(QUERIES_XML_PREFLIGHT_HEADER, b"approved"),
             (QUERIES_XML_ANONYMOUS_ID_HEADER, b"7"),
             (QUERIES_XML_COUNT_HEADER, b"1"),
             (QUERIES_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN")],
            [b""],
        )
        return database, front, approval

    @staticmethod
    def queries_xml_headers():
        return [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]

    async def test_queries_xml_owner_uses_two_approvals_and_native_headers(self):
        database, front, approval = self.prepare_queries_xml_owner()
        self.backend.scripted_responses = [approval, approval]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/queries.xml", query=b"", chunks=[b""],
                headers=self.queries_xml_headers(),
            )
            expected = queries_xml(
                database, expected_anonymous_id=7, expected_count=1,
                expected_digest=approval[1][3][1].decode("ascii"),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.queries_xml_owned_responses)
        self.assertIn((b"content-type", b"application/xml; charset=utf-8"), output[0]["headers"])
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"),
                      output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(expected).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        self.assertFalse(any(name.startswith(b"x-redmine-python-") for name, _ in output[0]["headers"]))
        for request in self.backend.requests:
            self.assertIn((QUERIES_XML_PREFLIGHT_HEADER, front.queries_xml_owner_token),
                          request["headers"])

    async def test_queries_xml_owner_rejects_stale_approval_and_unsafe_request(self):
        database, front, approval = self.prepare_queries_xml_owner()
        mixed = (204, approval[1] + [(b"x-redmine-python-other", b"unexpected")], [b""])
        self.assertIsNone(front._queries_xml_approval(204, mixed[1], b""))
        for headers in (
            approval[1] + [(QUERIES_XML_COUNT_HEADER, b"1")],
            approval[1] + [(b"set-cookie", b"session=unexpected")],
            approval[1] + [(b"content-encoding", b"gzip")],
        ):
            self.assertIsNone(front._queries_xml_approval(204, headers, b""))
        self.backend.scripted_responses = [mixed, (200, [], [b"<rails/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/queries.xml", query=b"", chunks=[b""],
            headers=self.queries_xml_headers(),
        )
        self.assert_xml_fail_closed(output, 1)
        self.backend.requests.clear()
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE queries SET name = 'Changed' WHERE id = 11")
        self.backend.scripted_responses = [approval, (200, [], [b"<fallback/>"])]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/queries.xml", query=b"", chunks=[b""],
                headers=self.queries_xml_headers(),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assert_xml_fail_closed(output, 1)
        for headers in (
            [(b"host", b"redmine.example.test")],
            self.queries_xml_headers() + [(b"cookie", b"session=client")],
            self.queries_xml_headers() + [(b"x-forwarded-for", b"198.51.100.1")],
            self.queries_xml_headers() + [(b"x-redmine-python-other", b"forged")],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(200, [], [b"<plugin/>"])]
            output = await self.request(
                front=front, method="GET", path=b"/queries.xml", query=b"", chunks=[b""],
                headers=headers,
            )
            self.assertEqual(b"<plugin/>", output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.queries_xml_owned_responses)

    async def test_queries_xml_owner_rejects_unmarked_204_approval(self):
        _, front, approval = self.prepare_queries_xml_owner()
        stripped = (204, [(b"cache-control", b"private, no-store")], [b""])
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            for replies, count in (
                ([stripped, (200, [], [b"<rails/>"])], 2),
                ([approval, stripped, (200, [], [b"<rails/>"])], 3),
            ):
                self.backend.requests.clear()
                self.backend.scripted_responses = replies
                output = await self.request(
                    front=front, method="GET", path=b"/queries.xml", query=b"",
                    chunks=[b""], headers=self.queries_xml_headers(),
                )
                self.assert_xml_fail_closed(output, count - 1)
                self.assertEqual(0, front.queries_xml_owned_responses)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (200, [(b"x-redmine-python-other", b"plugin")], [b"<plugin/>"])
        ]
        output = await self.request(
            front=front, method="GET", path=b"/queries.xml", query=b"",
            chunks=[b""], headers=self.queries_xml_headers(),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(b"<plugin/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

    def prepare_projects_xml_owner(self):
        database = Path(self.directory.name) / "projects_xml.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                    permissions TEXT);
                CREATE TABLE members (id INTEGER PRIMARY KEY, user_id INTEGER);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE custom_values (id INTEGER PRIMARY KEY,
                    customized_type TEXT, customized_id INTEGER);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT,
                    identifier TEXT, description TEXT, homepage TEXT,
                    status INTEGER, is_public INTEGER, inherit_members INTEGER,
                    created_on TEXT, updated_on TEXT, parent_id INTEGER, lft INTEGER);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO users VALUES (8, 'GroupAnonymous', 1, 'Anonymous users');
                INSERT INTO roles VALUES (9, 2, '--- []');
                INSERT INTO projects VALUES (11, 'A & <', 'a', NULL, '',
                    1, 1, 0, '2020-01-01 00:00:00',
                    '2020-02-02 00:00:00', NULL, 1);
            """)
        digest = projects_xml_digest([
            "redmine.projects.xml.approval.v1", 7, 9, 8, "--- []",
            "login_required=0", "rest_api_enabled=1", None, 1, 0, 25, 11,
            11, 1, "A & <", "a", None, "", 1, True, False,
            "2020-01-01T00:00:00Z", "2020-02-02T00:00:00Z", None,
            "anonymous_memberships=0", "group_anonymous_memberships=0",
            "project_custom_fields=0", "project_custom_values=0",
        ]).encode("ascii")
        token = b"synthetic-projects-xml-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            projects_xml_database=database, projects_xml_owner_mode=True,
            projects_xml_owner_token=token,
        )
        approval = (
            204,
            [(PROJECTS_XML_PREFLIGHT_HEADER, b"approved"),
             (PROJECTS_XML_IDS_HEADER, b"11"),
             (PROJECTS_XML_COUNT_HEADER, b"1"),
             (PROJECTS_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0")],
            [b""],
        )
        return database, front, approval

    async def test_projects_xml_owner_uses_two_approvals_and_fails_closed_on_drift(self):
        database, front, approval = self.prepare_projects_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        self.backend.scripted_responses = [approval, approval]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/projects.xml", query=b"",
                chunks=[b""], headers=headers,
            )
            expected = projects_xml(
                database, expected_ids=(11,), expected_count=1,
                expected_digest=approval[1][3][1].decode("ascii"),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, output[1]["body"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.projects_xml_owned_responses)
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

        self.backend.requests.clear()
        self.backend.scripted_responses = [(200, [], [b"<plugin/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects.xml", query=b"",
            chunks=[b""], headers=headers + [(b"cookie", b"session=client")],
        )
        self.assertEqual(b"<plugin/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))

        self.backend.requests.clear()
        self.backend.scripted_responses = [approval, (200, [], [b"<rails/>"])]
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE projects SET name = 'Changed' WHERE id = 11")
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/projects.xml", query=b"",
                chunks=[b""], headers=headers,
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assert_xml_fail_closed(output, 1)

        self.backend.requests.clear()
        self.backend.scripted_responses = [approval, (200, [], [b"<handler-fallback/>"])]
        with patch("python_front_controller.projects_xml", side_effect=ProjectsXmlUnavailable("synthetic handler failure")):
            output = await self.request(
                front=front, method="GET", path=b"/projects.xml", query=b"",
                chunks=[b""], headers=headers,
            )
        self.assert_xml_fail_closed(output, 1)
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

    def prepare_project_detail_xml_owner(self):
        database = Path(self.directory.name) / "project_detail_xml.sqlite3"
        database.unlink(missing_ok=True)
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                    permissions TEXT);
                CREATE TABLE members (id INTEGER PRIMARY KEY, user_id INTEGER);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE custom_values (id INTEGER PRIMARY KEY,
                    customized_type TEXT, customized_id INTEGER);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT,
                    identifier TEXT, description TEXT, homepage TEXT,
                    status INTEGER, is_public INTEGER, inherit_members INTEGER,
                    created_on TEXT, updated_on TEXT, parent_id INTEGER,
                    default_version_id INTEGER, default_assigned_to_id INTEGER);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO users VALUES (8, 'GroupAnonymous', 1, 'Anonymous users');
                INSERT INTO roles VALUES (9, 2, '--- []');
                INSERT INTO projects VALUES (11, 'A & <', 'a', NULL, '',
                    1, 1, 0, '2020-01-01 00:00:00',
                    '2020-02-02 00:00:00', NULL, NULL, NULL);
            """)
        digest = project_detail_xml_digest([
            "redmine.project.detail.xml.approval.v1", 11, "redmine.example.test",
            7, 9, 8, "--- []", "login_required=0", "rest_api_enabled=1",
            "A & <", "a", None, "", 1, True, False,
            "2020-01-01T00:00:00Z", "2020-02-02T00:00:00Z",
            None, None, None, "anonymous_memberships=0",
            "group_anonymous_memberships=0", "project_custom_fields=0",
            "project_custom_values=0",
        ]).encode("ascii")
        token = b"synthetic-project-detail-xml-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            project_detail_xml_database=database,
            project_detail_xml_owner_mode=True,
            project_detail_xml_owner_token=token,
            project_detail_xml_public_host="redmine.example.test",
        )
        approval = (
            204,
            [(PROJECT_DETAIL_XML_PREFLIGHT_HEADER, b"approved"),
             (PROJECT_DETAIL_XML_ID_HEADER, b"11"),
             (PROJECT_DETAIL_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0")],
            [b""],
        )
        return database, front, approval

    async def test_project_detail_xml_uses_two_approvals_and_fails_closed_on_drift(self):
        database, front, approval = self.prepare_project_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        self.backend.scripted_responses = [approval, approval]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/projects/11.xml", query=b"",
                chunks=[b""], headers=headers,
            )
            expected = project_detail_xml(
                database, project_id=11,
                expected_digest=approval[1][2][1].decode("ascii"),
                expected_host="redmine.example.test",
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, output[1]["body"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.project_detail_xml_owned_responses)
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

        self.backend.requests.clear()
        self.backend.scripted_responses = [(200, [], [b"<plugin/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects/11.xml", query=b"",
            chunks=[b""], headers=headers + [(b"cookie", b"session=client")],
        )
        self.assertEqual(b"<plugin/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))

        self.backend.requests.clear()
        self.backend.scripted_responses = [approval, (200, [], [b"<rails/>"])]
        with patch("python_front_controller.project_detail_xml",
                   side_effect=ProjectDetailXmlUnavailable("synthetic read failure")):
            output = await self.request(
                front=front, method="GET", path=b"/projects/11.xml", query=b"",
                chunks=[b""], headers=headers,
            )
        self.assert_xml_fail_closed(output, 1)

        os.environ["TZ"] = "UTC"
        time.tzset()
        for responses in (
            [(204, [(b"cache-control", b"private, no-store")], [b""]),
             (200, [], [b"<stripped-first/>"])],
            [approval, (204, [(b"cache-control", b"private, no-store")], [b""]),
             (200, [], [b"<stripped-second/>"])],
        ):
            expected_requests = len(responses)
            self.backend.requests.clear()
            self.backend.scripted_responses = responses
            output = await self.request(
                front=front, method="GET", path=b"/projects/11.xml", query=b"",
                chunks=[b""], headers=headers,
            )
            self.assert_xml_fail_closed(output, expected_requests - 1)
            self.assertFalse(any(name.startswith(b"x-redmine-python-")
                                 for name, _ in output[0]["headers"]))
        if previous_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous_tz
        time.tzset()

    async def test_project_detail_xml_rejects_changed_database_before_read(self):
        database, front, approval = self.prepare_project_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        self.backend.scripted_responses = [approval, (200, [], [b"<current-rails/>"])]
        original = project_detail_xml

        def mutate_then_read(*args, **kwargs):
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("UPDATE projects SET name = 'Changed' WHERE id = 11")
            return original(*args, **kwargs)

        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            with patch("python_front_controller.project_detail_xml", side_effect=mutate_then_read):
                output = await self.request(
                    front=front, method="GET", path=b"/projects/11.xml", query=b"",
                    chunks=[b""], headers=headers,
                )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assert_xml_fail_closed(output, 1)
        self.assertEqual(0, front.project_detail_xml_owned_responses)

    async def test_project_detail_xml_race_categories_fail_closed(self):
        mutations = {
            "visibility": "UPDATE projects SET is_public = 0 WHERE id = 11",
            "role": "UPDATE roles SET permissions = '--- [:view_project]' WHERE id = 9",
            "membership": "INSERT INTO members VALUES (1, 7)",
            "settings": "UPDATE settings SET value = '1' WHERE name = 'login_required'",
            "custom_field": "INSERT INTO custom_fields VALUES (1, 'ProjectCustomField')",
            "custom_value": "INSERT INTO custom_values VALUES (1, 'Project', 11)",
            "association": "UPDATE projects SET default_version_id = 2 WHERE id = 11",
        }
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()

            for label, statement in mutations.items():
                with self.subTest(label=label):
                    database, front, approval = self.prepare_project_detail_xml_owner()
                    self.backend.requests.clear()
                    self.backend.scripted_responses = [approval, (200, [], [b"<current-rails/>"])]

                    def mutate_then_read(*args, **kwargs):
                        with closing(sqlite3.connect(database)) as db, db:
                            db.execute(statement)
                        return project_detail_xml(*args, **kwargs)

                    with patch("python_front_controller.project_detail_xml",
                               side_effect=mutate_then_read):
                        output = await self.request(
                            front=front, method="GET", path=b"/projects/11.xml", query=b"",
                            chunks=[b""], headers=headers,
                        )
                    self.assert_xml_fail_closed(output, 1)
                    self.assertEqual(0, front.project_detail_xml_owned_responses)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_project_detail_xml_file_replacement_during_read_fails_closed(self):
        database, front, approval = self.prepare_project_detail_xml_owner()
        self.backend.scripted_responses = [approval, (200, [], [b"<current-rails/>"])]
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        calls = 0

        def replace_during_read(path, deadline):
            nonlocal calls
            calls += 1
            if calls == 2:
                replacement = path.with_suffix(".replacement")
                replacement.write_bytes(path.read_bytes())
                replacement.replace(path)
            return project_detail_xml_fingerprint(path, deadline)

        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            with patch("python_project_detail_xml_route._database_fingerprint",
                       side_effect=replace_during_read):
                output = await self.request(
                    front=front, method="GET", path=b"/projects/11.xml", query=b"",
                    chunks=[b""], headers=headers,
                )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assertEqual(2, calls)
        self.assert_xml_fail_closed(output, 1)
        self.assertEqual(0, front.project_detail_xml_owned_responses)

    async def test_project_detail_xml_refuses_missing_wal_sidecars(self):
        database, _front, approval = self.prepare_project_detail_xml_owner()
        with closing(sqlite3.connect(database)) as keeper:
            self.assertEqual("wal", keeper.execute("PRAGMA journal_mode = WAL").fetchone()[0])
            keeper.execute("BEGIN")
            keeper.execute("SELECT COUNT(*) FROM projects").fetchone()
            self.assertTrue(Path(f"{database}-wal").exists())
            self.assertTrue(Path(f"{database}-shm").exists())
        self.assertFalse(Path(f"{database}-wal").exists())
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()

            with self.assertRaises(ProjectDetailXmlUnavailable):
                project_detail_xml(
                    database, project_id=11,
                    expected_digest=approval[1][2][1].decode("ascii"),
                    expected_host="redmine.example.test",
                )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_project_detail_xml_accepts_shm_content_change_after_read(self):
        database, _front, approval = self.prepare_project_detail_xml_owner()
        previous_tz = os.environ.get("TZ")
        calls = 0
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            with closing(sqlite3.connect(database)) as keeper:
                self.assertEqual("wal", keeper.execute("PRAGMA journal_mode=WAL").fetchone()[0])
                keeper.execute("UPDATE projects SET name = name WHERE id = 11")
                keeper.commit()
                shm = Path(f"{database}-shm")
                before = hashlib.sha256(shm.read_bytes()).digest()

                def change_shm_on_second_fingerprint(path, deadline):
                    nonlocal calls
                    calls += 1
                    if calls == 2:
                        with shm.open("r+b") as file:
                            file.seek(-1, os.SEEK_END)
                            old = file.read(1)
                            file.seek(-1, os.SEEK_END)
                            file.write(bytes((old[0] ^ 1,)))
                    return project_detail_xml_fingerprint(path, deadline)

                with patch("python_project_detail_xml_route._database_fingerprint",
                           side_effect=change_shm_on_second_fingerprint):
                    body = project_detail_xml(
                        database, project_id=11,
                        expected_digest=approval[1][2][1].decode("ascii"),
                        expected_host="redmine.example.test",
                    )
                self.assertEqual(2, calls)
                self.assertIn(b"<name>A &amp; &lt;</name>", body)
                self.assertNotEqual(before, hashlib.sha256(shm.read_bytes()).digest())
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_project_detail_xml_wal_and_shm_file_changes_fail_closed(self):
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            for label in ("wal_append", "wal_checkpoint", "shm_replace",
                          "shm_symlink", "shm_mode", "shm_size"):
                with self.subTest(label=label):
                    database, front, approval = self.prepare_project_detail_xml_owner()
                    self.backend.requests.clear()
                    self.backend.scripted_responses = [approval, (200, [], [b"<ordinary/>"])]
                    calls = 0
                    with closing(sqlite3.connect(database)) as keeper:
                        self.assertEqual(
                            "wal", keeper.execute("PRAGMA journal_mode=WAL").fetchone()[0],
                        )
                        keeper.execute("UPDATE projects SET name = name WHERE id = 11")
                        keeper.commit()
                        wal = Path(f"{database}-wal")
                        shm = Path(f"{database}-shm")

                        def change_on_second_fingerprint(path, deadline):
                            nonlocal calls
                            calls += 1
                            if calls == 2:
                                if label == "wal_append":
                                    with wal.open("ab") as file:
                                        file.write(b"changed")
                                elif label == "wal_checkpoint":
                                    self.assertEqual(
                                        0, keeper.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                                        .fetchone()[0],
                                    )
                                elif label == "shm_replace":
                                    replacement = Path(f"{shm}.replacement")
                                    replacement.write_bytes(shm.read_bytes())
                                    replacement.replace(shm)
                                elif label == "shm_symlink":
                                    target = Path(f"{shm}.target")
                                    target.write_bytes(shm.read_bytes())
                                    shm.unlink()
                                    shm.symlink_to(target)
                                elif label == "shm_mode":
                                    shm.chmod(0o666)
                                else:
                                    with shm.open("ab") as file:
                                        file.write(b"changed")
                            return project_detail_xml_fingerprint(path, deadline)

                        with patch("python_project_detail_xml_route._database_fingerprint",
                                   side_effect=change_on_second_fingerprint):
                            output = await self.request(
                                front=front, method="GET", path=b"/projects/11.xml",
                                query=b"", chunks=[b""], headers=headers,
                            )
                    self.assertEqual(2, calls)
                    self.assert_xml_fail_closed(output, 1)
                    self.assertEqual(0, front.project_detail_xml_owned_responses)
                    for suffix in ("-wal", "-shm", "-shm.target", "-shm.replacement"):
                        Path(f"{database}{suffix}").unlink(missing_ok=True)

            database, _front, _approval = self.prepare_project_detail_xml_owner()
            with closing(sqlite3.connect(database)) as keeper:
                keeper.execute("PRAGMA journal_mode=WAL")
                keeper.execute("UPDATE projects SET name = name WHERE id = 11")
                keeper.commit()
                shm = Path(f"{database}-shm")
                with patch("python_project_detail_xml_route.os.geteuid",
                           return_value=os.geteuid() + 1):
                    with self.assertRaises(ProjectDetailXmlUnavailable):
                        project_detail_xml_shm_fingerprint(shm, time.monotonic() + 1)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_project_detail_xml_corrupt_approvals_and_native_response(self):
        _database, front, approval = self.prepare_project_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        malformed = (
            approval[1] + [(PROJECT_DETAIL_XML_DIGEST_HEADER, approval[1][2][1])],
            [(name, b"12" if name == PROJECT_DETAIL_XML_ID_HEADER else value)
             for name, value in approval[1]],
            approval[1] + [(b"set-cookie", b"synthetic=1")],
        )
        for fields in malformed:
            with self.subTest(fields=fields):
                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    (204, fields, [b""]), (200, [], [b"<ordinary/>"]),
                ]
                output = await self.request(
                    front=front, method="GET", path=b"/projects/11.xml", query=b"",
                    chunks=[b""], headers=headers,
                )
                self.assert_xml_fail_closed(output, 1)

        self.backend.requests.clear()
        self.backend.scripted_responses = [(200, [], [b"<plugin-native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects/11.xml", query=b"",
            chunks=[b""], headers=headers,
        )
        self.assertEqual(b"<plugin-native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.project_detail_xml_owned_responses)

    def prepare_tracker_xml_owner(self):
        database = Path(self.directory.name) / "tracker_xml.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, lastname TEXT);
                CREATE TABLE issue_statuses (id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE trackers (id INTEGER PRIMARY KEY, position INTEGER, name TEXT,
                    description TEXT, fields_bits INTEGER, default_status_id INTEGER);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO issue_statuses VALUES (5, 'New & <Ready>');
                INSERT INTO trackers VALUES (3, 1, 'Bug', NULL, 1022, 5);
            """)
        digest = tracker_xml_digest((
            "tracker-xml-v1", 7, "login_required=0", "rest_api_enabled=1", 1,
            3, 1, "Bug", None, 1022, 5, 5, "New & <Ready>", 1, "assigned_to_id",
        )).encode("ascii")
        token = b"synthetic-tracker-xml-token-123456789"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            tracker_xml_database=database, tracker_xml_owner_mode=True,
            tracker_xml_owner_token=token,
        )
        approval = (
            204,
            [(TRACKER_XML_PREFLIGHT_HEADER, b"approved"),
             (TRACKER_XML_ANONYMOUS_ID_HEADER, b"7"),
             (TRACKER_XML_COUNT_HEADER, b"1"),
             (TRACKER_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN")],
            [b""],
        )
        return database, front, approval

    @staticmethod
    def tracker_xml_headers():
        return [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]

    async def test_tracker_xml_owner_uses_two_approvals_and_native_headers(self):
        database, front, approval = self.prepare_tracker_xml_owner()
        self.backend.scripted_responses = [approval, approval]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/trackers.xml", query=b"", chunks=[b""],
                headers=self.tracker_xml_headers(),
            )
            expected = tracker_xml(
                database, expected_anonymous_id=7, expected_count=1,
                expected_digest=approval[1][3][1].decode("ascii"),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, b"".join(message.get("body", b"") for message in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.tracker_xml_owned_responses)
        self.assertIn((b"content-type", b"application/xml; charset=utf-8"), output[0]["headers"])
        self.assertIn((b"cache-control", b"max-age=0, private, must-revalidate"), output[0]["headers"])
        self.assertIn((b"x-frame-options", b"SAMEORIGIN"), output[0]["headers"])
        self.assertIn((b"etag", b'W/"' + hashlib.sha256(expected).hexdigest()[:32].encode() + b'"'),
                      output[0]["headers"])
        self.assertFalse(any(name.startswith(TRACKER_XML_PREFIX) for name, _ in output[0]["headers"]))
        for request in self.backend.requests:
            self.assertIn((TRACKER_XML_PREFLIGHT_HEADER, front.tracker_xml_owner_token),
                          request["headers"])
            self.assertIn((b"accept-encoding", b"identity"), request["headers"])

    async def test_tracker_xml_owner_passes_native_responses_and_rejects_stale_rows(self):
        database, front, approval = self.prepare_tracker_xml_owner()
        ordinary_204 = (204, [(b"cache-control", b"no-store")], [b""])
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            for scripted, expected_status in (
                ([ordinary_204], 204),
                ([approval, ordinary_204], 204),
                ([(200, [(b"content-type", b"application/xml")], [b"<plugin/>"])], 200),
            ):
                expected_requests = len(scripted)
                self.backend.requests.clear()
                self.backend.scripted_responses = scripted
                output = await self.request(
                    front=front, method="GET", path=b"/trackers.xml", query=b"", chunks=[b""],
                    headers=self.tracker_xml_headers(),
                )
                if expected_status == 204:
                    self.assert_xml_fail_closed(output, expected_requests)
                else:
                    self.assertEqual(expected_status, output[0]["status"])
                    self.assertEqual(expected_requests, len(self.backend.requests))
                self.assertEqual(0, front.tracker_xml_owned_responses)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE trackers SET name = 'Changed' WHERE id = 3")
        self.backend.requests.clear()
        self.backend.scripted_responses = [approval, (200, [], [b"<fallback/>"])]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/trackers.xml", query=b"", chunks=[b""],
                headers=self.tracker_xml_headers(),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assert_xml_fail_closed(output, 1)

    async def test_tracker_xml_owner_rejects_compression_spoof_and_malformed_approval(self):
        _, front, approval = self.prepare_tracker_xml_owner()
        for headers in (
            [(b"host", b"redmine.example.test")],
            self.tracker_xml_headers() + [(b"accept-encoding", b"gzip")],
            [(b"host", b"redmine.example.test"), (b"accept-encoding", b"gzip")],
            self.tracker_xml_headers() + [(b"x-forwarded-for", b"198.51.100.1")],
            self.tracker_xml_headers() + [(TRACKER_XML_PREFLIGHT_HEADER, b"client")],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(200, [], [b"<rails/>"])]
            output = await self.request(
                front=front, method="GET", path=b"/trackers.xml", query=b"", chunks=[b""],
                headers=headers,
            )
            self.assertEqual(b"<rails/>", output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))
            self.assertNotIn(TRACKER_XML_PREFLIGHT_HEADER,
                             [name for name, _ in self.backend.requests[0]["headers"]])
        malformed = (
            approval[1] + [(TRACKER_XML_COUNT_HEADER, b"1")],
            [pair for pair in approval[1] if pair[0] != TRACKER_XML_COUNT_HEADER],
            [(name, b"257" if name == TRACKER_XML_COUNT_HEADER else value)
             for name, value in approval[1]],
            approval[1] + [(b"content-encoding", b"gzip")],
            approval[1] + [(b"set-cookie", b"session=x")],
            approval[1] + [(b"content-range", b"bytes 0-1/2")],
            approval[1] + [(b"transfer-encoding", b"chunked")],
            [(name, b"1" if name == b"content-length" else value)
             for name, value in approval[1]],
        )
        for headers in malformed:
            self.assertIsNone(front._tracker_xml_approval(204, headers, b""))
        self.assertIsNone(front._tracker_xml_approval(204, approval[1], b"x"))

    async def test_tracker_xml_owner_requires_matching_second_approval(self):
        _, front, approval = self.prepare_tracker_xml_owner()
        second = (
            204,
            [(name, b"0" * 64 if name == TRACKER_XML_DIGEST_HEADER else value)
             for name, value in approval[1]],
            [b""],
        )
        self.backend.scripted_responses = [
            approval, second, (200, [(b"content-type", b"application/xml")], [b"<rails/>"]),
        ]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            output = await self.request(
                front=front, method="GET", path=b"/trackers.xml", query=b"", chunks=[b""],
                headers=self.tracker_xml_headers(),
            )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()
        self.assert_xml_fail_closed(output, 2)
        self.assertEqual(0, front.tracker_xml_owned_responses)


    def prepare_news_detail_xml_owner(self):
        database = Path(self.directory.name) / "news_detail_xml.sqlite3"
        database.unlink(missing_ok=True)
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT, firstname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                    permissions TEXT);
                CREATE TABLE members (id INTEGER PRIMARY KEY, user_id INTEGER);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, status INTEGER,
                    is_public INTEGER, parent_id INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER,
                    name TEXT);
                CREATE TABLE news (id INTEGER PRIMARY KEY, project_id INTEGER,
                    author_id INTEGER, title TEXT, summary TEXT, description TEXT,
                    created_on TEXT);
                CREATE TABLE comments (id INTEGER PRIMARY KEY, commented_type TEXT,
                    commented_id INTEGER);
                CREATE TABLE attachments (id INTEGER PRIMARY KEY, container_type TEXT,
                    container_id INTEGER);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'reactions_enabled', '1');
                INSERT INTO settings VALUES (3, 'rest_api_enabled', '1');
                INSERT INTO settings VALUES (4, 'user_format', 'firstname_lastname');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous', '');
                INSERT INTO users VALUES (8, 'GroupAnonymous', 1, 'Anonymous users', '');
                INSERT INTO users VALUES (3, 'User', 1, 'Smith', 'John');
                INSERT INTO roles VALUES (9, 2, '--- [view_news]');
                INSERT INTO projects VALUES (2, 'A & <', 1, 1, NULL);
                INSERT INTO enabled_modules VALUES (1, 2, 'news');
                INSERT INTO news VALUES (11, 2, 3, 'Hello & <world>', NULL, 'A story',
                    '2024-01-02 03:04:05');
            """)
        digest = news_detail_xml_digest([
            "redmine.news.detail.xml.approval.v1", 11, "redmine.example.test",
            2, 3, 7, 9, 8, "--- [view_news]", "login_required=0",
            "rest_api_enabled=1", "user_format=firstname_lastname",
            "reactions_enabled=1", True, True, True, True,
            "Hello & <world>", None, "A story", "A & <", "John", "Smith",
            "John Smith", "2024-01-02T03:04:05Z", "comments=0",
            "attachments=0", "anonymous_memberships=0",
            "group_anonymous_memberships=0",
        ]).encode("ascii")
        token = b"synthetic-news-detail-xml-token-with-no-production-use"
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            news_detail_xml_database=database, news_detail_xml_owner_mode=True,
            news_detail_xml_owner_token=token,
            news_detail_xml_public_host="redmine.example.test",
        )
        approval = (
            204,
            [(NEWS_DETAIL_XML_PREFLIGHT_HEADER, b"approved"),
             (NEWS_DETAIL_XML_ID_HEADER, b"11"),
             (NEWS_DETAIL_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0")],
            [b""],
        )
        return database, front, approval

    async def test_news_detail_xml_two_approvals_and_native_dispatch(self):
        database, front, approval = self.prepare_news_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            self.backend.scripted_responses = [approval, approval]
            output = await self.request(
                front=front, method="GET", path=b"/news/11.xml", query=b"",
                chunks=[b""], headers=headers,
            )
            expected = news_detail_xml(
                database, news_id=11,
                expected_digest=approval[1][2][1].decode("ascii"),
                expected_host="redmine.example.test",
            )
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(expected, output[1]["body"])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(1, front.news_detail_xml_owned_responses)
            self.assertFalse(any(name.startswith(b"x-redmine-python-")
                                 for name, _ in output[0]["headers"]))

            self.backend.requests.clear()
            self.backend.scripted_responses = [(200, [], [b"<native/>"])]
            output = await self.request(
                front=front, method="GET", path=b"/news/11.xml", query=b"",
                chunks=[b""], headers=headers + [(b"cookie", b"session=client")],
            )
            self.assertEqual(b"<native/>", output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))

            self.backend.requests.clear()
            self.backend.scripted_responses = [approval, (200, [], [b"<fallback/>"])]
            with patch("python_front_controller.news_detail_xml",
                       side_effect=NewsDetailXmlUnavailable("synthetic read failure")):
                output = await self.request(
                    front=front, method="GET", path=b"/news/11.xml", query=b"",
                    chunks=[b""], headers=headers,
                )
            self.assert_xml_fail_closed(output, 1)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_news_detail_xml_rejects_changed_approval_and_include(self):
        _database, front, approval = self.prepare_news_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()

            self.backend.scripted_responses = [
                approval,
                (204, approval[1] + [(NEWS_DETAIL_XML_DIGEST_HEADER, approval[1][2][1])], [b""]),
                (200, [], [b"<fallback/>"]),
            ]
            output = await self.request(
                front=front, method="GET", path=b"/news/11.xml", query=b"",
                chunks=[b""], headers=headers,
            )
            self.assert_xml_fail_closed(output, 2)
            self.assertEqual(0, front.news_detail_xml_owned_responses)

            self.backend.requests.clear()
            self.backend.scripted_responses = [(200, [], [b"<include/>"])]
            output = await self.request(
                front=front, method="GET", path=b"/news/11.xml",
                query=b"include=comments", chunks=[b""], headers=headers,
            )
            self.assertEqual(b"<include/>", output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_news_detail_xml_database_races_fail_closed(self):
        changes = {
            "text": "UPDATE news SET title = 'changed' WHERE id = 11",
            "visibility": "UPDATE projects SET is_public = 0 WHERE id = 2",
            "role": "UPDATE roles SET permissions = '--- []' WHERE id = 9",
            "membership": "INSERT INTO members VALUES (1, 7)",
            "settings": "UPDATE settings SET value = '0' WHERE name = 'rest_api_enabled'",
            "author": "UPDATE users SET firstname = 'Other' WHERE id = 3",
            "module": "DELETE FROM enabled_modules WHERE id = 1",
            "comments": "INSERT INTO comments VALUES (1, 'News', 11)",
            "attachments": "INSERT INTO attachments VALUES (1, 'News', 11)",
        }
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()

            for category, sql in changes.items():
                with self.subTest(category=category):
                    database, front, approval = self.prepare_news_detail_xml_owner()
                    self.backend.requests.clear()
                    self.backend.scripted_responses = [approval, (200, [], [b"<native/>"])]

                    def change_then_read(*args, **kwargs):
                        with closing(sqlite3.connect(database)) as db, db:
                            db.execute(sql)
                        return news_detail_xml(*args, **kwargs)

                    with patch("python_front_controller.news_detail_xml",
                               side_effect=change_then_read):
                        output = await self.request(
                            front=front, method="GET", path=b"/news/11.xml", query=b"",
                            chunks=[b""], headers=[
                                (b"host", b"redmine.example.test"),
                                (b"accept-encoding", b"identity"),
                            ],
                        )
                    self.assert_xml_fail_closed(output, 1)
                    self.assertEqual(0, front.news_detail_xml_owned_responses)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_news_detail_xml_wal_read_and_sidecar_identity(self):
        database, _front, approval = self.prepare_news_detail_xml_owner()
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()

            with closing(sqlite3.connect(database)) as keeper:
                self.assertEqual("wal", keeper.execute("PRAGMA journal_mode=WAL").fetchone()[0])
                keeper.execute("PRAGMA wal_autocheckpoint=0")
                keeper.execute("UPDATE news SET title = title WHERE id = 11")
                keeper.commit()
                before = news_detail_xml_fingerprint(database, time.monotonic() + 2)
                body = news_detail_xml(
                    database, news_id=11,
                    expected_digest=approval[1][2][1].decode("ascii"),
                    expected_host="redmine.example.test",
                )
                self.assertIn(b"<news>", body)
                self.assertEqual(before, news_detail_xml_fingerprint(
                    database, time.monotonic() + 2,
                ))

                shm = Path(f"{database}-shm")
                shm_before = news_detail_xml_shm_fingerprint(shm, time.monotonic() + 2)
                with open(shm, "r+b") as handle:
                    handle.seek(-1, os.SEEK_END)
                    original = handle.read(1)
                    handle.seek(-1, os.SEEK_END)
                    handle.write(bytes([original[0] ^ 1]))
                self.assertEqual(shm_before, news_detail_xml_shm_fingerprint(
                    shm, time.monotonic() + 2,
                ))
                original_mode = stat.S_IMODE(shm.stat().st_mode)
                try:
                    os.chmod(shm, 0o666)
                    with self.assertRaises(NewsDetailXmlUnavailable):
                        news_detail_xml_shm_fingerprint(shm, time.monotonic() + 2)
                finally:
                    os.chmod(shm, original_mode)

                keeper.execute("UPDATE news SET title = 'Changed' WHERE id = 11")
                keeper.commit()
                self.assertNotEqual(before, news_detail_xml_fingerprint(
                    database, time.monotonic() + 2,
                ))
                with self.assertRaises(NewsDetailXmlUnavailable):
                    news_detail_xml(
                        database, news_id=11,
                        expected_digest=approval[1][2][1].decode("ascii"),
                        expected_host="redmine.example.test",
                    )
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_news_detail_xml_file_replacement_fails_closed(self):
        database, front, approval = self.prepare_news_detail_xml_owner()
        self.backend.scripted_responses = [approval, (200, [], [b"<native/>"])]
        replacement = database.with_name("news_replacement.sqlite3")
        calls = 0

        def replace_after_first(path, deadline):
            nonlocal calls
            result = news_detail_xml_fingerprint(path, deadline)
            calls += 1
            if calls == 1:
                replacement.write_bytes(database.read_bytes())
                os.replace(replacement, database)
            return result

        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            with patch("python_news_detail_xml_route._database_fingerprint",
                       side_effect=replace_after_first):
                output = await self.request(
                    front=front, method="GET", path=b"/news/11.xml", query=b"",
                    chunks=[b""], headers=[
                        (b"host", b"redmine.example.test"),
                        (b"accept-encoding", b"identity"),
                    ],
                )
            self.assertGreaterEqual(calls, 2)
            self.assert_xml_fail_closed(output, 1)
            self.assertEqual(0, front.news_detail_xml_owned_responses)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_news_detail_xml_shm_replacement_fails_closed(self):
        database, front, approval = self.prepare_news_detail_xml_owner()
        self.backend.scripted_responses = [approval, (200, [], [b"<native/>"])]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            with closing(sqlite3.connect(database)) as keeper:
                self.assertEqual(
                    "wal", keeper.execute("PRAGMA journal_mode=WAL").fetchone()[0],
                )
                keeper.execute("UPDATE news SET title = title WHERE id = 11")
                keeper.commit()
                shm = Path(f"{database}-shm")
                original = news_detail_xml_shm_fingerprint(
                    shm, time.monotonic() + 2,
                )
                replacement = shm.with_name("news_replacement.sqlite3-shm")
                replacement.write_bytes(shm.read_bytes())
                os.chmod(replacement, stat.S_IMODE(shm.stat().st_mode))
                calls = 0

                def replace_after_first(path, deadline):
                    nonlocal calls
                    result = news_detail_xml_fingerprint(path, deadline)
                    calls += 1
                    if calls == 1:
                        os.replace(replacement, shm)
                    return result

                with patch("python_news_detail_xml_route._database_fingerprint",
                           side_effect=replace_after_first):
                    output = await self.request(
                        front=front, method="GET", path=b"/news/11.xml", query=b"",
                        chunks=[b""], headers=[
                            (b"host", b"redmine.example.test"),
                            (b"accept-encoding", b"identity"),
                        ],
                    )
                self.assertGreaterEqual(calls, 2)
                self.assertNotEqual(original, news_detail_xml_shm_fingerprint(
                    shm, time.monotonic() + 2,
                ))
                self.assert_xml_fail_closed(output, 1)
                self.assertEqual(0, front.news_detail_xml_owned_responses)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    def prepare_project_versions_index_xml_owner(self):
        database = Path(self.directory.name) / "project_versions_index_xml.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                    permissions TEXT, settings TEXT);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, identifier TEXT,
                    name TEXT, status INTEGER, is_public INTEGER, parent_id INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER,
                    name TEXT);
                CREATE TABLE members (id INTEGER PRIMARY KEY, project_id INTEGER,
                    user_id INTEGER);
                CREATE TABLE versions (id INTEGER PRIMARY KEY, project_id INTEGER,
                    name TEXT, description TEXT, status TEXT, effective_date TEXT,
                    sharing TEXT, wiki_page_title TEXT, created_on TEXT, updated_on TEXT);
                CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT);
                CREATE TABLE custom_values (id INTEGER PRIMARY KEY,
                    customized_type TEXT, customized_id INTEGER);
                INSERT INTO settings VALUES (1,'login_required','0');
                INSERT INTO settings VALUES (2,'rest_api_enabled','1');
                INSERT INTO users VALUES (4,'AnonymousUser',0,'Anonymous');
                INSERT INTO roles VALUES (2,2,'permissions',NULL);
                INSERT INTO projects VALUES (1,'versions-parity','Versions parity',1,1,NULL);
                INSERT INTO enabled_modules VALUES (1,1,'issue_tracking');
                INSERT INTO versions VALUES (1,1,'Release 01','Roadmap & <milestones>',
                    'open','2024-02-01','none','Roadmap',
                    '2024-01-01 00:00:00','2024-01-01 00:00:00');
            """)
        digest = project_versions_index_xml_digest([
            "redmine.versions.index.xml.approval.v1", "redmine.example.test",
            1, "versions-parity", "Versions parity", 1, 1, 4, 0, 2,
            "permissions", None, "1", "0", 1,
            1, "Release 01", "Roadmap & <milestones>", "open", "2024-02-01",
            "none", "Roadmap", "2024-01-01T00:00:00Z",
            "2024-01-01T00:00:00Z",
        ]).encode("ascii")
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            project_versions_index_xml_database=database,
            project_versions_index_xml_owner_mode=True,
            project_versions_index_xml_owner_token=b"synthetic-project-versions-xml-token-for-test-only",
            project_versions_index_xml_public_host="redmine.example.test",
        )
        approval = (
            204,
            [(PROJECT_VERSIONS_INDEX_XML_PREFLIGHT_HEADER, b"approved"),
             (PROJECT_VERSIONS_INDEX_XML_ID_HEADER, b"1"),
             (PROJECT_VERSIONS_INDEX_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0")],
            [b""],
        )
        return database, front, approval

    async def test_project_versions_index_xml_pre_first_native_and_post_first_fail_closed(self):
        database, front, approval = self.prepare_project_versions_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            self.backend.scripted_responses = [approval, approval]
            output = await self.request(
                front=front, method="GET", path=b"/projects/versions-parity/versions.xml",
                query=b"", chunks=[b""], headers=headers,
            )
            expected = project_versions_index_xml(
                database, project_id=1, project_identifier="versions-parity",
                expected_digest=approval[1][2][1].decode("ascii"),
                expected_host="redmine.example.test",
            )
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(expected, output[1]["body"])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(1, front.project_versions_index_xml_owned_responses)
            self.assertFalse(any(
                name.startswith(b"x-redmine-python-") for name, _ in output[0]["headers"]
            ))

            self.backend.requests.clear()
            changed = (
                204,
                [(name, b"0" * 64 if name == PROJECT_VERSIONS_INDEX_XML_DIGEST_HEADER else value)
                 for name, value in approval[1]],
                [b""],
            )
            self.backend.scripted_responses = [approval, changed,
                                               (200, [], [b"<fallback/>"])]
            output = await self.request(
                front=front, method="GET", path=b"/projects/versions-parity/versions.xml",
                query=b"", chunks=[b""], headers=headers,
            )
            self.assert_xml_fail_closed(output, 2)

            self.backend.requests.clear()
            malicious = (
                204, approval[1] + [(b"set-cookie", b"synthetic=1")], [b""],
            )
            self.backend.scripted_responses = [malicious, (200, [], [b"<fallback/>"])]
            output = await self.request(
                front=front, method="GET", path=b"/projects/versions-parity/versions.xml",
                query=b"", chunks=[b""], headers=headers,
            )
            self.assert_xml_fail_closed(output, 1)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    def test_project_versions_index_xml_rejects_private_response_header_drift(self):
        _database, front, approval = self.prepare_project_versions_index_xml_owner()
        valid = approval[1]
        self.assertIsNotNone(front._project_versions_index_xml_approval(204, valid, b""))
        for extra in (
            (b"set-cookie", b"synthetic=1"), (b"etag", b'W/"synthetic"'),
            (b"content-encoding", b"gzip"), (b"transfer-encoding", b"chunked"),
            (b"location", b"/other"), (b"x-extra", b"unexpected"),
            (b"cache-control", b"private, no-store"),
            (PROJECT_VERSIONS_INDEX_XML_DIGEST_HEADER, approval[1][2][1]),
        ):
            with self.subTest(extra=extra[0]):
                self.assertIsNone(front._project_versions_index_xml_approval(
                    204, valid + [extra], b"",
                ))
        for changed in (
            [(name, b"public" if name == b"cache-control" else value)
             for name, value in valid],
            [(name, b"1" if name == b"content-length" else value)
             for name, value in valid],
            [(name, value) for name, value in valid if name != b"cache-control"],
        ):
            self.assertIsNone(front._project_versions_index_xml_approval(
                204, changed, b"",
            ))

    async def test_project_versions_index_xml_pre_marker_and_nometa_fallback(self):
        database, front, _approval = self.prepare_project_versions_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        for extra in (
            [(b"x-redmine-nometa", b"")],
            [(b"cookie", b"")],
            [(b"cookie", b"synthetic=1")],
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(200, [], [b"<native/>"])]
            output = await self.request(
                front=front, method="GET", path=b"/projects/versions-parity/versions.xml",
                query=b"", chunks=[b""], headers=headers + extra,
            )
            self.assertEqual(b"<native/>", output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))
            self.assertEqual(0, front.project_versions_index_xml_owned_responses)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("DELETE FROM roles")
        self.backend.requests.clear()
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects/versions-parity/versions.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertNotIn(PROJECT_VERSIONS_INDEX_XML_PREFLIGHT_HEADER,
                         [name for name, _ in self.backend.requests[0]["headers"]])

    def prepare_project_files_index_xml_owner(self):
        database = Path(self.directory.name) / "project_files_index_xml.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE projects (id INTEGER PRIMARY KEY, status INTEGER,
                    is_public INTEGER, parent_id INTEGER);
                INSERT INTO projects VALUES (3,1,1,NULL);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
                INSERT INTO enabled_modules VALUES (7,3,'files');
                CREATE TABLE versions (id INTEGER PRIMARY KEY, project_id INTEGER);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    firstname TEXT, lastname TEXT);
                INSERT INTO users VALUES (2,'AnonymousUser',0,'','Anonymous');
                INSERT INTO users VALUES (4,'User',1,'Alice','Example');
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                    permissions TEXT, settings TEXT, issues_visibility TEXT,
                    time_entries_visibility TEXT);
                INSERT INTO roles VALUES (5,2,'--- view_files',NULL,'all','all');
                CREATE TABLE members (user_id INTEGER);
                CREATE TABLE settings (name TEXT, value TEXT);
                INSERT INTO settings VALUES ('login_required','0');
                INSERT INTO settings VALUES ('rest_api_enabled','1');
                INSERT INTO settings VALUES ('user_format','firstname_lastname');
                CREATE TABLE attachments (id INTEGER PRIMARY KEY, container_id INTEGER,
                    container_type TEXT, filename TEXT, filesize INTEGER,
                    content_type TEXT, description TEXT, digest TEXT,
                    downloads INTEGER, author_id INTEGER, created_on TEXT);
                INSERT INTO attachments VALUES
                    (1,3,'Project','file_01.zip',320,'application/octet-stream',NULL,
                     'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',0,4,'2026-12-13 00:00:00');
            """)
        digest = project_files_index_xml_digest([
            "redmine.files.index.xml.approval.v1", 2, 0, "Anonymous", 5,
            "--- view_files", None, "all", "all", "0", "1",
            "firstname_lastname", 3, 1, 1, 7, "https://redmine.example.test", 1,
            1, "file_01.zip", 320, "application/octet-stream", None,
            "https://redmine.example.test/attachments/download/1/file_01.zip",
            4, "Alice Example", "2026-12-13T00:00:00Z", "a" * 32, 0,
        ]).encode("ascii")
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            project_files_index_xml_database=database,
            project_files_index_xml_owner_mode=True,
            project_files_index_xml_owner_token=b"synthetic-project-files-xml-token-for-test-only",
            project_files_index_xml_public_host="redmine.example.test",
        )
        approval = (
            204,
            [(PROJECT_FILES_INDEX_XML_PREFLIGHT_HEADER, b"approved"),
             (PROJECT_FILES_INDEX_XML_ID_HEADER, b"3"),
             (PROJECT_FILES_INDEX_XML_ANONYMOUS_ID_HEADER, b"2"),
             (PROJECT_FILES_INDEX_XML_ROLE_ID_HEADER, b"5"),
             (PROJECT_FILES_INDEX_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return database, front, approval

    async def test_project_files_index_xml_pre_first_native_and_post_first_fail_closed(self):
        database, front, approval = self.prepare_project_files_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            self.backend.scripted_responses = [approval, approval]
            output = await self.request(
                front=front, method="GET", path=b"/projects/3/files.xml",
                query=b"", chunks=[b""], headers=headers,
            )
            expected = project_files_index_xml(
                database, project_id=3, anonymous_id=2, role_id=5,
                expected_digest=approval[1][4][1].decode("ascii"),
                expected_host="redmine.example.test",
            )
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(expected, output[1]["body"])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(1, front.project_files_index_xml_owned_responses)
            self.assertFalse(any(
                name.startswith(b"x-redmine-python-") for name, _ in output[0]["headers"]
            ))

            self.backend.requests.clear()
            changed = (204, [
                (name, b"0" * 64 if name == PROJECT_FILES_INDEX_XML_DIGEST_HEADER else value)
                for name, value in approval[1]
            ], [b""])
            self.backend.scripted_responses = [approval, changed, (200, [], [b"<native/>"])]
            output = await self.request(
                front=front, method="GET", path=b"/projects/3/files.xml",
                query=b"", chunks=[b""], headers=headers,
            )
            self.assert_xml_fail_closed(output, 2)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    def test_project_files_index_xml_rejects_204_header_drift(self):
        _database, front, approval = self.prepare_project_files_index_xml_owner()
        valid = approval[1]
        self.assertIsNotNone(front._project_files_index_xml_approval(204, valid, b""))
        for extra in (
            (b"set-cookie", b"synthetic=1"), (b"etag", b'W/"synthetic"'),
            (b"content-encoding", b"gzip"), (b"location", b"/other"),
            (b"x-extra", b"unexpected"), (b"cache-control", b"private, no-store"),
            (PROJECT_FILES_INDEX_XML_DIGEST_HEADER, valid[4][1]),
        ):
            with self.subTest(extra=extra[0]):
                self.assertIsNone(front._project_files_index_xml_approval(
                    204, valid + [extra], b"",
                ))
        weakened = [
            (name, b"ALLOWALL" if name == b"x-frame-options" else value)
            for name, value in valid
        ]
        self.assertIsNone(front._project_files_index_xml_approval(204, weakened, b""))

    async def test_project_files_index_xml_ineligible_requests_never_send_a_marker(self):
        _database, front, _approval = self.prepare_project_files_index_xml_owner()
        basic = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        cases = (
            (b"/projects/3/files.xml", b"", [(b"cookie", b"")]),
            (b"/projects/3/files.xml", b"", [(b"x-redmine-nometa", b"")]),
            (b"/projects/3/files.xml", b"sort=downloads:desc", []),
            (b"/projects/%33/files.xml", b"", []),
            (b"/projects/03/files.xml", b"", []),
            (b"/projects/3/files.xml", b"", [(b"authorization", b"Basic synthetic")]),
        )
        for path, query, extra in cases:
            with self.subTest(path=path, query=query, extra=extra):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=path, query=query,
                    chunks=[b""], headers=basic + extra,
                )
                self.assertEqual(b"<native/>", output[1]["body"])
                self.assertEqual(1, len(self.backend.requests))
                self.assertNotIn(
                    PROJECT_FILES_INDEX_XML_PREFLIGHT_HEADER,
                    [name for name, _ in self.backend.requests[0]["headers"]],
                )

    async def test_project_files_index_xml_missing_wal_sidecars_falls_back(self):
        database, front, _approval = self.prepare_project_files_index_xml_owner()
        with closing(sqlite3.connect(database)) as db, db:
            self.assertEqual("wal", db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        self.assertFalse(Path(f"{database}-wal").exists())
        self.assertFalse(Path(f"{database}-shm").exists())
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects/3/files.xml",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (b"accept-encoding", b"identity")],
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertNotIn(
            PROJECT_FILES_INDEX_XML_PREFLIGHT_HEADER,
            [name for name, _ in self.backend.requests[0]["headers"]],
        )
        self.assertEqual(0, front.project_files_index_xml_owned_responses)

    async def test_project_files_index_xml_post_start_wal_sidecar_loss_falls_back(self):
        database, _initial_front, _approval = self.prepare_project_files_index_xml_owner()
        with closing(sqlite3.connect(database)) as keeper:
            self.assertEqual("wal", keeper.execute("PRAGMA journal_mode=WAL").fetchone()[0])
            keeper.execute("BEGIN")
            keeper.execute("SELECT COUNT(*) FROM projects").fetchone()
            self.assertTrue(Path(f"{database}-wal").exists())
            self.assertTrue(Path(f"{database}-shm").exists())
            front = PythonFrontController(
                puma_socket=self.socket_path, public_host="redmine.example.test",
                project_files_index_xml_database=database,
                project_files_index_xml_owner_mode=True,
                project_files_index_xml_owner_token=(
                    b"synthetic-project-files-xml-token-for-test-only"
                ),
                project_files_index_xml_public_host="redmine.example.test",
            )
        self.assertFalse(Path(f"{database}-wal").exists())
        self.assertFalse(Path(f"{database}-shm").exists())
        before = hashlib.sha256(database.read_bytes()).digest()
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects/3/files.xml",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (b"accept-encoding", b"identity")],
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertNotIn(
            PROJECT_FILES_INDEX_XML_PREFLIGHT_HEADER,
            [name for name, _ in self.backend.requests[0]["headers"]],
        )
        self.assertEqual(0, front.project_files_index_xml_owned_responses)
        self.assertEqual(before, hashlib.sha256(database.read_bytes()).digest())

    def prepare_news_global_index_xml_owner(self):
        fixture = news_global_index_xml_fixture.NewsGlobalIndexXmlRouteTest(
            "test_empty_one_two_and_twenty_five"
        )
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.insert(1)
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            news_global_index_xml_database=fixture.path,
            news_global_index_xml_owner_mode=True,
            news_global_index_xml_owner_token=b"synthetic-global-news-xml-token-for-test-only",
            news_global_index_xml_public_host="redmine.example.test",
        )
        digest = news_global_index_xml_digest(fixture.values(1)).encode("ascii")
        approval = (
            204,
            [(NEWS_GLOBAL_INDEX_XML_PREFLIGHT_HEADER, b"approved"),
             (NEWS_GLOBAL_INDEX_XML_COUNT_HEADER, b"1"),
             (NEWS_GLOBAL_INDEX_XML_PROJECT_ID_HEADER, b"1"),
             (NEWS_GLOBAL_INDEX_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return fixture, front, approval

    async def test_news_global_index_xml_two_approvals_and_native_second(self):
        fixture, front, approval = self.prepare_news_global_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity")]
        self.backend.scripted_responses = [approval, approval]
        output = await self.request(
            front=front, method="GET", path=b"/news.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        expected = news_global_index_xml(
            fixture.path, expected_count=1, expected_project_id=1,
            expected_digest=approval[1][3][1].decode("ascii"),
            expected_host="redmine.example.test",
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, output[1]["body"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.news_global_index_xml_owned_responses)
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

        self.backend.requests.clear()
        changed = (204, [
            (name, b"0" * 64 if name == NEWS_GLOBAL_INDEX_XML_DIGEST_HEADER else value)
            for name, value in approval[1]
        ], [b""])
        self.backend.scripted_responses = [approval, changed,
                                           (200, [], [b"<fallback/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/news.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 2)

        self.backend.requests.clear()
        native_observations = []
        self.backend.http_callback = lambda _request: native_observations.append(1)
        try:
            self.backend.scripted_responses = [
                approval,
                (403, [(NEWS_GLOBAL_INDEX_XML_PREFLIGHT_HEADER, b"denied")], [b"private"]),
                (200, [], [b"<unexpected-replay/>"]),
            ]
            output = await self.request(
                front=front, method="GET", path=b"/news.xml",
                query=b"", chunks=[b""], headers=headers,
            )
            self.assert_xml_native_reply(output, 403, b"private", 2)
            self.assertEqual(2, len(native_observations))
            self.assertEqual(1, len(self.backend.scripted_responses))
        finally:
            self.backend.http_callback = None

        for path, extra, query in (
            (b"/news.xml", [(b"cookie", b"synthetic=client")], b""),
            (b"/news.xml", [(b"x-redmine-python-news-global-index-xml-preflight",
                             b"forged")], b""),
            (b"/news.xml", [(b"authorization", b"Basic synthetic")], b""),
            (b"/news.xml", [], b"limit=1"),
            (b"/news.json", [], b""),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(200, [], [b"<native/>"])]
            output = await self.request(
                front=front, method="GET", path=path, query=query,
                chunks=[b""], headers=headers + extra,
            )
            self.assertEqual(200, output[0]["status"], repr(extra))
            self.assertEqual(b"<native/>", output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))

        self.backend.requests.clear()
        output = await self.request(
            front=front, method="GET", path=b"/news.xml", query=b"",
            chunks=[b""], headers=headers + [(b"host", b"redmine.example.test")],
        )
        self.assertEqual(400, output[0]["status"])
        self.assertEqual(0, len(self.backend.requests))

        self.backend.requests.clear()
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/news.xml", query=b"",
            chunks=[b""], headers=headers + [(b"accept-encoding", b"identity")],
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))

        self.backend.requests.clear()
        self.backend.scripted_responses = [(204, [], [b""])]
        output = await self.request(
            front=front, method="GET", path=b"/news.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 1)

        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, approval[1] + [(b"set-cookie", b"synthetic=1")], [b""]),
            (200, [], [b"<fallback/>"]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/news.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 1)

    def prepare_project_news_index_xml_owner(self):
        database = Path(self.directory.name) / "project_news_index_xml.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT, firstname TEXT);
                CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER,
                    permissions TEXT, settings TEXT);
                CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, status INTEGER,
                    is_public INTEGER, parent_id INTEGER);
                CREATE TABLE enabled_modules (id INTEGER PRIMARY KEY, project_id INTEGER,
                    name TEXT);
                CREATE TABLE members (id INTEGER PRIMARY KEY, project_id INTEGER, user_id INTEGER);
                CREATE TABLE news (id INTEGER PRIMARY KEY, project_id INTEGER,
                    author_id INTEGER, title TEXT, summary TEXT, description TEXT,
                    created_on TEXT);
                INSERT INTO settings VALUES (1, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (5, 'AnonymousUser', 0, 'Anonymous', '');
                INSERT INTO users VALUES (7, 'GroupAnonymous', 1, 'Anonymous', '');
                INSERT INTO users VALUES (2, 'User', 1, 'Smith', 'John');
                INSERT INTO roles VALUES (6, 2, 'permissions', NULL);
                INSERT INTO projects VALUES (1, 'Sample', 1, 1, NULL);
                INSERT INTO enabled_modules VALUES (8, 1, 'news');
                INSERT INTO news VALUES (1000, 1, 2, 'Title', NULL, 'Description',
                    '2026-12-14 00:00:00');
            """)
        digest = project_news_index_xml_digest([
            "redmine.news.index.xml.approval.v1", 1, "redmine.example.test",
            5, 6, 7, "permissions", None, 8, "Sample", 1, 0, 25,
            1000, 2, "Title", None, "Description", "2026-12-14T00:00:00Z",
            "John", "Smith", "John Smith",
        ]).encode("ascii")
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            project_news_index_xml_database=database,
            project_news_index_xml_owner_mode=True,
            project_news_index_xml_owner_token=b"synthetic-project-news-xml-token-for-test-only",
            project_news_index_xml_public_host="redmine.example.test",
        )
        approval = (
            204,
            [(PROJECT_NEWS_INDEX_XML_PREFLIGHT_HEADER, b"approved"),
             (PROJECT_NEWS_INDEX_XML_ID_HEADER, b"1"),
             (PROJECT_NEWS_INDEX_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0")],
            [b""],
        )
        return database, front, approval

    async def test_project_news_index_xml_two_approvals_and_fails_closed_on_drift(self):
        database, front, approval = self.prepare_project_news_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            self.backend.scripted_responses = [approval, approval]
            output = await self.request(
                front=front, method="GET", path=b"/projects/1/news.xml",
                query=b"", chunks=[b""], headers=headers,
            )
            expected = project_news_index_xml(
                database, project_id=1,
                expected_digest=approval[1][2][1].decode("ascii"),
                expected_host="redmine.example.test",
            )
            self.assertEqual(200, output[0]["status"])
            self.assertEqual(expected, output[1]["body"])
            self.assertEqual(2, len(self.backend.requests))
            self.assertEqual(1, front.project_news_index_xml_owned_responses)
            self.assertFalse(any(
                name.startswith(b"x-redmine-python-")
                for name, _ in output[0]["headers"]
            ))

            self.backend.requests.clear()
            self.backend.scripted_responses = [(200, [], [b"<native/>"])]
            output = await self.request(
                front=front, method="GET", path=b"/projects/1/news.xml",
                query=b"", chunks=[b""],
                headers=headers + [(b"cookie", b"session=client")],
            )
            self.assertEqual(b"<native/>", output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))

            self.backend.requests.clear()
            changed = (
                204,
                [(name, b"0" * 64 if name == PROJECT_NEWS_INDEX_XML_DIGEST_HEADER else value)
                 for name, value in approval[1]],
                [b""],
            )
            self.backend.scripted_responses = [
                approval, changed, (200, [], [b"<fallback/>"]),
            ]
            output = await self.request(
                front=front, method="GET", path=b"/projects/1/news.xml",
                query=b"", chunks=[b""], headers=headers,
            )
            self.assert_xml_fail_closed(output, 2)
            self.assertEqual(1, front.project_news_index_xml_owned_responses)
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    async def test_project_news_index_xml_rejects_forged_requests(self):
        _database, front, approval = self.prepare_project_news_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        for path, extra, query in (
            (b"/projects/01/news.xml", [], b""),
            (b"/projects/1/news.xml", [(b"x-redmine-python-project-news-index-xml-preflight",
                                       b"forged")], b""),
            (b"/projects/1/news.xml", [(b"authorization", b"Basic synthetic")], b""),
            (b"/projects/1/news.xml", [], b"limit=1"),
        ):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(200, [], [b"<native/>"])]
            output = await self.request(
                front=front, method="GET", path=path, query=query,
                chunks=[b""], headers=headers + extra,
            )
            self.assertEqual(b"<native/>", output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))
            self.assertEqual(0, front.project_news_index_xml_owned_responses)

        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (204, approval[1] + [(b"set-cookie", b"synthetic=1")], [b""]),
            (200, [], [b"<fallback/>"]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/projects/1/news.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 1)

    def prepare_wiki_index_xml_owner(self):
        fixture = wiki_fixture.WikiIndexRouteTest("test_exact_page_and_stale_state")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            wiki_index_xml_database=fixture.path,
            wiki_index_xml_owner_mode=True,
            wiki_index_xml_owner_token=b"synthetic-wiki-index-xml-token-for-test-only",
            wiki_index_xml_public_host="redmine.example.test",
        )
        digest = wiki_index_digest(fixture.values).encode("ascii")
        approval = (
            204,
            [(WIKI_INDEX_XML_PREFLIGHT_HEADER, b"approved"),
             (WIKI_INDEX_XML_PROJECT_ID_HEADER, b"1"),
             (WIKI_INDEX_XML_WIKI_ID_HEADER, b"2"),
             (WIKI_INDEX_XML_IDS_HEADER, b"10"),
             (WIKI_INDEX_XML_COUNT_HEADER, b"1"),
             (WIKI_INDEX_XML_DIGEST_HEADER, digest),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return fixture, front, approval

    async def test_wiki_index_xml_pre_first_native_and_post_first_fail_closed(self):
        fixture, front, approval = self.prepare_wiki_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        self.backend.scripted_responses = [approval, approval]
        output = await self.request(
            front=front, method="GET", path=b"/projects/ecookbook/wiki/index.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        expected = wiki_index_xml(
            fixture.path, project_identifier="ecookbook", expected_project_id=1,
            expected_wiki_id=2, expected_ids=(10,), expected_count=1,
            expected_digest=approval[1][5][1].decode("ascii"),
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(expected, output[1]["body"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.wiki_index_xml_owned_responses)
        self.assertFalse(any(
            name.startswith(b"x-redmine-python-") for name, _ in output[0]["headers"]
        ))

        self.backend.requests.clear()
        changed = (204, [
            (name, b"0" * 64 if name == WIKI_INDEX_XML_DIGEST_HEADER else value)
            for name, value in approval[1]
        ], [b""])
        self.backend.scripted_responses = [approval, changed, (200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects/ecookbook/wiki/index.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 2)

    async def test_wiki_index_xml_second_non_204_returns_native_without_replay(self):
        _fixture, front, approval = self.prepare_wiki_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        self.backend.scripted_responses = [
            approval,
            (403, [(WIKI_INDEX_XML_PREFLIGHT_HEADER, b"denied")], [b"private"]),
            (200, [], [b"<native/>"]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/projects/ecookbook/wiki/index.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(b"private", output[1]["body"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(0, front.wiki_index_xml_owned_responses)
        self.assertIn(
            WIKI_INDEX_XML_PREFLIGHT_HEADER,
            [name for name, _ in self.backend.requests[1]["headers"]],
        )
        self.assertFalse(any(
            name.startswith(b"x-redmine-python-") for name, _ in output[0]["headers"]
        ))

    def test_wiki_index_xml_rejects_approval_header_drift(self):
        _fixture, front, approval = self.prepare_wiki_index_xml_owner()
        valid = approval[1]
        self.assertIsNotNone(front._wiki_index_xml_approval(204, valid, b""))
        for extra in (
            (b"set-cookie", b"synthetic=1"), (b"etag", b'W/"synthetic"'),
            (b"content-encoding", b"gzip"), (b"location", b"/other"),
            (b"x-extra", b"unexpected"), (b"cache-control", b"private, no-store"),
            (WIKI_INDEX_XML_DIGEST_HEADER, valid[5][1]),
        ):
            with self.subTest(extra=extra[0]):
                self.assertIsNone(front._wiki_index_xml_approval(204, valid + [extra], b""))

    async def test_wiki_index_xml_ineligible_requests_use_plain_rails(self):
        _fixture, front, _approval = self.prepare_wiki_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        for path, query, extra in (
            (b"/projects/ecookbook/wiki/index.xml", b"x=1", []),
            (b"/projects/ecookbook/wiki/index.xml", b"", [(b"cookie", b"")]),
            (b"/projects/ecookbook/wiki/index.xml", b"", [(b"x-redmine-api-key", b"key")]),
            (b"/projects/ecookbook/wiki/index.xml", b"", [(b"if-none-match", b'"old"')]),
            (b"/projects/123/wiki/index.xml", b"", []),
        ):
            with self.subTest(path=path, query=query, extra=extra):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=path, query=query,
                    chunks=[b""], headers=headers + extra,
                )
                self.assertEqual(b"<native/>", output[1]["body"])
                self.assertEqual(1, len(self.backend.requests))
                self.assertNotIn(WIKI_INDEX_XML_PREFLIGHT_HEADER,
                                 [name for name, _ in self.backend.requests[0]["headers"]])

    def prepare_project_documents_index_xml_owner(self):
        fixture = documents_xml_fixture.ProjectDocumentsIndexXmlRouteTest(
            "test_exact_document_with_attachment_and_xml_escaping"
        )
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            project_documents_index_xml_database=fixture.path,
            project_documents_index_xml_owner_mode=True,
            project_documents_index_xml_owner_token=b"synthetic-documents-xml-token-for-test-only",
            project_documents_index_xml_public_host="redmine.example.test",
        )
        prefix = b"x-redmine-python-project-documents-index-xml-"
        approval = (
            204,
            [(prefix + b"preflight", b"approved"),
             (prefix + b"project-id", b"3"),
             (prefix + b"anonymous-id", b"2"),
             (prefix + b"role-id", b"5"),
             (prefix + b"group-id", b"4"),
             (prefix + b"count", b"1"),
             (prefix + b"ids", b"11"),
             (prefix + b"digest", documents_xml_fixture._digest(fixture.values).encode("ascii")),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return fixture, front, approval

    async def test_project_documents_index_xml_two_approvals_and_native_second(self):
        fixture, front, approval = self.prepare_project_documents_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        self.backend.scripted_responses = [approval, approval]
        output = await self.request(
            front=front, method="GET", path=b"/projects/3/documents.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(
            project_documents_index_xml(
                fixture.path, project_id=3, anonymous_id=2, role_id=5, group_id=4,
                expected_count=1, expected_ids=(11,),
                expected_digest=documents_xml_fixture._digest(fixture.values),
                expected_host="redmine.example.test",
            ),
            output[1]["body"],
        )
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.project_documents_index_xml_owned_responses)
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

        prefix = b"x-redmine-python-project-documents-index-xml-"
        for second in (
            (204, [(name, b"0" * 64 if name == prefix + b"digest" else value)
                   for name, value in approval[1]], [b""]),
            (403, [(prefix + b"preflight", b"denied")], [b"private"]),
        ):
            with self.subTest(second=second[0]):
                self.backend.requests.clear()
                self.backend.scripted_responses = [approval, second, (200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=b"/projects/3/documents.xml",
                    query=b"", chunks=[b""], headers=headers,
                )
                if second[0] == 204:
                    self.assert_xml_fail_closed(output, 2)
                else:
                    self.assert_xml_native_reply(output, 403, b"private", 2)
                self.assertEqual(1, front.project_documents_index_xml_owned_responses)

    def test_project_documents_index_xml_rejects_approval_header_drift(self):
        _fixture, front, approval = self.prepare_project_documents_index_xml_owner()
        valid = approval[1]
        self.assertIsNotNone(front._project_documents_index_xml_approval(204, valid, b""))
        for extra in ((b"set-cookie", b"synthetic=1"), (b"x-extra", b"unexpected"),
                      (b"cache-control", b"private, no-store"), valid[7]):
            with self.subTest(extra=extra[0]):
                self.assertIsNone(front._project_documents_index_xml_approval(
                    204, valid + [extra], b""
                ))

    async def test_project_documents_index_xml_ineligible_requests_use_plain_rails(self):
        _fixture, front, _approval = self.prepare_project_documents_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"), (b"accept-encoding", b"identity")]
        prefix = b"x-redmine-python-project-documents-index-xml-preflight"
        for path, query, extra in (
            (b"/projects/03/documents.xml", b"", []),
            (b"/projects/3/documents.xml", b"limit=1", []),
            (b"/projects/3/documents.xml", b"", [(b"cookie", b"")]),
            (b"/projects/3/documents.xml", b"", [(b"x-redmine-nometa", b"")]),
            (b"/projects/3/documents.xml", b"", [(b"authorization", b"Basic synthetic")]),
        ):
            with self.subTest(path=path, query=query, extra=extra):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=path, query=query,
                    chunks=[b""], headers=headers + extra,
                )
                self.assertEqual(b"<native/>", output[1]["body"])
                self.assertEqual(1, len(self.backend.requests))
                self.assertNotIn(prefix,
                                 [name for name, _ in self.backend.requests[0]["headers"]])

    async def test_project_documents_index_xml_flag_off_uses_plain_rails(self):
        _fixture, front, _approval = self.prepare_project_documents_index_xml_owner()
        front.project_documents_index_xml_owner_mode = False
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects/3/documents.xml",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (b"accept-encoding", b"identity")],
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.project_documents_index_xml_owned_responses)

    def prepare_document_detail_xml_owner(self):
        fixture = document_detail_xml_fixture.DocumentDetailXmlRouteTest(
            "test_exact_detail_with_attachment_updated_on_and_escaping"
        )
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            document_detail_xml_database=fixture.path,
            document_detail_xml_owner_mode=True,
            document_detail_xml_owner_token=b"synthetic-document-detail-xml-token-test-only",
            document_detail_xml_public_host="redmine.example.test",
        )
        prefix = b"x-redmine-python-document-detail-xml-"
        approval = (
            204,
            [(prefix + b"preflight", b"approved"),
             (prefix + b"document-id", b"11"),
             (prefix + b"project-id", b"3"),
             (prefix + b"category-id", b"9"),
             (prefix + b"admin-id", b"5"),
             (prefix + b"digest", document_detail_xml_fixture._digest(fixture.values).encode()),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return fixture, front, approval

    async def test_document_detail_xml_two_approvals_and_second_denial_no_replay(self):
        fixture, front, approval = self.prepare_document_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity"),
                   (b"x-redmine-api-key", b"a" * 40)]
        self.backend.scripted_responses = [approval, approval]
        output = await self.request(
            front=front, method="GET", path=b"/documents/11.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(fixture.render(), output[1]["body"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.document_detail_xml_owned_responses)
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

        prefix = b"x-redmine-python-document-detail-xml-"
        for second in (
            (204, [(name, b"0" * 64 if name == prefix + b"digest" else value)
                   for name, value in approval[1]], [b""]),
            (403, [(prefix + b"preflight", b"denied")], [b"private"]),
        ):
            with self.subTest(status=second[0]):
                self.backend.requests.clear()
                self.backend.scripted_responses = [approval, second, (200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=b"/documents/11.xml",
                    query=b"", chunks=[b""], headers=headers,
                )
                if second[0] == 204:
                    self.assert_xml_fail_closed(output, 2)
                else:
                    self.assert_xml_native_reply(output, 403, b"private", 2)

    async def test_document_detail_xml_first_marked_denial_is_forwarded_filtered(self):
        _fixture, front, _approval = self.prepare_document_detail_xml_owner()
        private = b"x-redmine-python-document-detail-xml-preflight"
        self.backend.scripted_responses = [
            (403, [(private, b"denied"), (b"content-type", b"text/plain")], [b"denied"])
        ]
        output = await self.request(
            front=front, method="GET", path=b"/documents/11.xml",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (b"accept-encoding", b"identity"),
                     (b"x-redmine-api-key", b"a" * 40)],
        )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(b"denied", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertNotIn(private, [name for name, _ in output[0]["headers"]])

    async def test_document_detail_xml_stale_snapshot_fails_closed(self):
        fixture, front, approval = self.prepare_document_detail_xml_owner()
        fixture.db.execute("UPDATE documents SET title='Changed' WHERE id=11")
        fixture.db.commit()
        self.backend.scripted_responses = [approval, (200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/documents/11.xml",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (b"accept-encoding", b"identity"),
                     (b"x-redmine-api-key", b"a" * 40)],
        )
        self.assert_xml_fail_closed(output, 1)
        self.assertEqual(0, front.document_detail_xml_owned_responses)

    async def test_document_detail_xml_oversized_escaped_body_fails_closed(self):
        fixture, front, approval = self.prepare_document_detail_xml_owner()
        description = "&" * 16_384
        fixture.db.execute(
            "UPDATE documents SET description = ? WHERE id = 11", (description,)
        )
        fixture.db.commit()
        fixture.values[10] = description
        digest = document_detail_xml_fixture._digest(fixture.values).encode()
        approval = (approval[0], [
            (name, digest if name.endswith(b"-digest") else value)
            for name, value in approval[1]
        ], approval[2])
        self.backend.scripted_responses = [approval, (200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/documents/11.xml",
            query=b"", chunks=[b""],
            headers=[(b"host", b"redmine.example.test"),
                     (b"accept-encoding", b"identity"),
                     (b"x-redmine-api-key", b"a" * 40)],
        )
        self.assert_xml_fail_closed(output, 1)
        self.assertEqual(0, front.document_detail_xml_owned_responses)

    async def test_document_detail_xml_file_replacement_fails_closed(self):
        for suffix in ("", "-wal", "-shm"):
            with self.subTest(suffix=suffix):
                fixture, front, approval = self.prepare_document_detail_xml_owner()
                target = Path(f"{fixture.path}{suffix}")
                original_inode = target.stat().st_ino
                calls = 0

                def replace_at_second_fingerprint(path, deadline):
                    nonlocal calls
                    calls += 1
                    if calls == 2:
                        replacement = target.with_name(f"{target.name}.replacement")
                        replacement.write_bytes(target.read_bytes())
                        replacement.chmod(stat.S_IMODE(target.stat().st_mode))
                        os.replace(replacement, target)
                    return document_detail_xml_fixture._secure_fingerprint(path, deadline)

                self.backend.requests.clear()
                self.backend.scripted_responses = [
                    approval, (200, [], [b"<native/>"])
                ]
                with patch("python_document_detail_xml_route._secure_fingerprint",
                           side_effect=replace_at_second_fingerprint):
                    output = await self.request(
                        front=front, method="GET", path=b"/documents/11.xml",
                        query=b"", chunks=[b""],
                        headers=[(b"host", b"redmine.example.test"),
                                 (b"accept-encoding", b"identity"),
                                 (b"x-redmine-api-key", b"a" * 40)],
                    )
                self.assertEqual(2, calls)
                self.assertNotEqual(original_inode, target.stat().st_ino)
                self.assert_xml_fail_closed(output, 1)
                self.assertEqual(0, front.document_detail_xml_owned_responses)

    async def test_document_detail_xml_expired_deadline_fails_closed(self):
        _fixture, front, approval = self.prepare_document_detail_xml_owner()
        self.backend.scripted_responses = [approval, (200, [], [b"<native/>"])]
        with patch("python_document_detail_xml_route.READ_SECONDS", 0.0):
            output = await self.request(
                front=front, method="GET", path=b"/documents/11.xml",
                query=b"", chunks=[b""],
                headers=[(b"host", b"redmine.example.test"),
                         (b"accept-encoding", b"identity"),
                         (b"x-redmine-api-key", b"a" * 40)],
            )
        self.assert_xml_fail_closed(output, 1)
        self.assertEqual(0, front.document_detail_xml_owned_responses)

    def test_document_detail_xml_rejects_approval_header_drift(self):
        _fixture, front, approval = self.prepare_document_detail_xml_owner()
        valid = approval[1]
        self.assertIsNotNone(front._document_detail_xml_approval(204, valid, b""))
        for extra in ((b"set-cookie", b"synthetic=1"), (b"x-extra", b"unexpected"),
                      (b"cache-control", b"private, no-store"), valid[5]):
            with self.subTest(extra=extra[0]):
                self.assertIsNone(front._document_detail_xml_approval(
                    204, valid + [extra], b"",
                ))

    async def test_document_detail_xml_raw_credential_and_encoding_gates(self):
        _fixture, front, _approval = self.prepare_document_detail_xml_owner()
        good = [(b"host", b"redmine.example.test"),
                (b"accept-encoding", b"identity"),
                (b"x-redmine-api-key", b"a" * 40)]
        cases = (
            [header for header in good if header[0] != b"accept-encoding"],
            good + [(b"Accept-Encoding", b"identity")],
            good[:1] + [(b"accept-encoding", b"gzip")] + good[2:],
            good[:1] + [(b"accept-encoding", b"Identity")] + good[2:],
            good[:1] + [(b"accept-encoding", b"identity, gzip")] + good[2:],
            [header for header in good if header[0] != b"x-redmine-api-key"],
            good + [(b"X-Redmine-API-Key", b"a" * 40)],
            good[:-1] + [(b"x-redmine-api-key", b"A" * 40)],
            good[:-1] + [(b"x-redmine-api-key", b"a" * 39)],
            good[:-1] + [(b"x-redmine-api-key", b"a" * 40 + b",b")],
            good + [(b"authorization", b"Basic synthetic")],
            good + [(b"authorization", b"Bearer synthetic")],
            good + [(b"proxy-authorization", b"Basic synthetic")],
            good + [(b"x-redmine-switch-user", b"admin")],
            good + [(b"x-auth-request-user", b"admin")],
            good + [(b"x-api-key", b"synthetic")],
            good + [(b"cookie", b"synthetic=1")],
        )
        prefix = b"x-redmine-python-document-detail-xml-preflight"
        for headers in cases:
            with self.subTest(headers=[name for name, _ in headers]):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=b"/documents/11.xml",
                    query=b"", chunks=[b""], headers=headers,
                )
                self.assertEqual(b"<native/>", output[1]["body"])
                self.assertEqual(1, len(self.backend.requests))
                self.assertNotIn(prefix,
                                 [name for name, _ in self.backend.requests[0]["headers"]])

    async def test_document_detail_xml_query_and_flag_off_use_plain_rails(self):
        _fixture, front, _approval = self.prepare_document_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity"),
                   (b"x-redmine-api-key", b"a" * 40)]
        for path, query in ((b"/documents/011.xml", b""),
                            (b"/documents/11.xml", b"key=synthetic")):
            self.backend.requests.clear()
            self.backend.scripted_responses = [(200, [], [b"<native/>"])]
            output = await self.request(
                front=front, method="GET", path=path, query=query,
                chunks=[b""], headers=headers,
            )
            self.assertEqual(b"<native/>", output[1]["body"])
            self.assertEqual(1, len(self.backend.requests))
        front.document_detail_xml_owner_mode = False
        self.backend.requests.clear()
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/documents/11.xml", query=b"",
            chunks=[b""], headers=headers,
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.document_detail_xml_owned_responses)

    def prepare_version_detail_xml_owner(self):
        fixture = version_detail_xml_fixture.VersionDetailXmlRouteTest(
            "test_exact_xml_with_nil_fields_and_escaping"
        )
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            version_detail_xml_database=fixture.path,
            version_detail_xml_owner_mode=True,
            version_detail_xml_owner_token=b"synthetic-version-detail-xml-token-test-only",
            version_detail_xml_public_host="redmine.example.test",
        )
        prefix = b"x-redmine-python-version-detail-xml-"
        approval = (
            204,
            [(prefix + b"preflight", b"approved"),
             (prefix + b"version-id", b"11"),
             (prefix + b"project-id", b"3"),
             (prefix + b"admin-id", b"5"),
             (prefix + b"digest", version_detail_xml_fixture._digest(fixture.values).encode()),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return fixture, front, approval

    async def test_version_detail_xml_two_approvals_and_second_denial_no_replay(self):
        fixture, front, approval = self.prepare_version_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity"),
                   (b"x-redmine-api-key", b"a" * 40)]
        self.backend.scripted_responses = [approval, approval]
        output = await self.request(
            front=front, method="GET", path=b"/versions/11.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(fixture.render(), output[1]["body"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.version_detail_xml_owned_responses)
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

        prefix = b"x-redmine-python-version-detail-xml-"
        for second in (
            (204, [(name, b"0" * 64 if name == prefix + b"digest" else value)
                   for name, value in approval[1]], [b""]),
            (403, [(prefix + b"preflight", b"denied")], [b"private"]),
        ):
            with self.subTest(status=second[0]):
                self.backend.requests.clear()
                self.backend.scripted_responses = [approval, second, (200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=b"/versions/11.xml",
                    query=b"", chunks=[b""], headers=headers,
                )
                if second[0] == 204:
                    self.assert_xml_fail_closed(output, 2)
                else:
                    self.assert_xml_native_reply(output, 403, b"private", 2)

    async def test_version_detail_xml_stale_snapshot_fails_closed_and_first_denial_native(self):
        fixture, front, approval = self.prepare_version_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity"),
                   (b"x-redmine-api-key", b"a" * 40)]
        fixture.db.execute("UPDATE versions SET name='Changed' WHERE id=11")
        fixture.db.commit()
        self.backend.scripted_responses = [approval, (200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/versions/11.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 1)
        self.assertEqual(0, front.version_detail_xml_owned_responses)

        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (403, [(b"x-redmine-python-version-detail-xml-preflight", b"denied")],
             [b"denied"])
        ]
        output = await self.request(
            front=front, method="GET", path=b"/versions/11.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(b"denied", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

    def test_version_detail_xml_rejects_approval_header_drift(self):
        _fixture, front, approval = self.prepare_version_detail_xml_owner()
        valid = approval[1]
        self.assertIsNotNone(front._version_detail_xml_approval(204, valid, b""))
        for extra in ((b"set-cookie", b"synthetic=1"), (b"x-extra", b"unexpected"),
                      (b"cache-control", b"private, no-store"), valid[4]):
            with self.subTest(extra=extra[0]):
                self.assertIsNone(front._version_detail_xml_approval(
                    204, valid + [extra], b"",
                ))

    async def test_version_detail_xml_raw_credential_query_and_flag_gates(self):
        _fixture, front, _approval = self.prepare_version_detail_xml_owner()
        good = [(b"host", b"redmine.example.test"),
                (b"accept-encoding", b"identity"),
                (b"x-redmine-api-key", b"a" * 40)]
        cases = (
            (b"/versions/011.xml", b"", good),
            (b"/versions/11.xml", b"key=synthetic", good),
            (b"/versions/11.xml", b"", good + [(b"authorization", b"Basic synthetic")]),
            (b"/versions/11.xml", b"", good + [(b"cookie", b"synthetic=1")]),
            (b"/versions/11.xml", b"", good[:-1] + [(b"x-redmine-api-key", b"A" * 40)]),
            (b"/versions/11.xml", b"", good[:1] + [(b"accept-encoding", b"gzip")] + good[2:]),
        )
        for path, query, headers in cases:
            with self.subTest(path=path, query=query):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=path, query=query,
                    chunks=[b""], headers=headers,
                )
                self.assertEqual(b"<native/>", output[1]["body"])
                self.assertEqual(1, len(self.backend.requests))
        front.version_detail_xml_owner_mode = False
        self.backend.requests.clear()
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/versions/11.xml", query=b"",
            chunks=[b""], headers=good,
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.version_detail_xml_owned_responses)

    def prepare_issue_relations_index_xml_owner(self):
        fixture = issue_relations_index_xml_fixture.IssueRelationsIndexXmlRouteTest(
            "test_native_order_reverse_endpoint_null_delay_and_empty"
        )
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            issue_relations_index_xml_database=fixture.path,
            issue_relations_index_xml_owner_mode=True,
            issue_relations_index_xml_owner_token=b"synthetic-issue-relations-index-xml-token-test-only",
            issue_relations_index_xml_public_host="redmine.example.test",
        )
        prefix = b"x-redmine-python-issue-relations-index-xml-"
        approval = (
            204,
            [(prefix + b"preflight", b"approved"),
             (prefix + b"issue-id", b"9"),
             (prefix + b"project-id", b"3"),
             (prefix + b"admin-id", b"5"),
             (prefix + b"token-id", b"6"),
             (prefix + b"digest", issue_relations_index_xml_fixture._digest(
                 fixture.values()).encode("ascii")),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return fixture, front, approval

    async def test_issue_relations_index_xml_two_approvals_and_native_fallback(self):
        fixture, front, approval = self.prepare_issue_relations_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity"),
                   (b"x-redmine-api-key", b"a" * 40)]
        path = b"/issues/9/relations.xml"

        self.backend.scripted_responses = [approval, approval]
        output = await self.request(front=front, method="GET", path=path,
                                    query=b"", chunks=[b""], headers=headers)
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(fixture.render(), b"".join(
            item.get("body", b"") for item in output[1:]))
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.issue_relations_index_xml_owned_responses)
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

        for response in (
            (403, [(b"content-type", b"text/plain")], [b"denied"]),
            (204, [(b"cache-control", b"private, no-store")], [b""]),
        ):
            with self.subTest(status=response[0]):
                self.backend.requests.clear()
                self.backend.scripted_responses = [approval, response]
                output = await self.request(front=front, method="GET", path=path,
                                            query=b"", chunks=[b""], headers=headers)
                if response[0] == 403:
                    self.assert_xml_native_reply(output, 403, b"denied", 2)
                else:
                    self.assert_xml_fail_closed(output, 2)

        front._test_admitted = False
        self.backend.requests.clear()
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(front=front, method="GET", path=path,
                                    query=b"", chunks=[b""], headers=headers)
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in self.backend.requests[0]["headers"]))

    async def test_issue_relations_index_xml_request_gates_keep_native_rails(self):
        _fixture, front, _approval = self.prepare_issue_relations_index_xml_owner()
        good = [(b"host", b"redmine.example.test"),
                (b"accept-encoding", b"identity"),
                (b"x-redmine-api-key", b"a" * 40)]
        cases = (
            (b"/issues/09/relations.xml", b"", good),
            (b"/issues/9/relations.xml", b"key=synthetic", good),
            (b"/issues/9/relations.xml", b"", good + [(b"authorization", b"Basic synthetic")]),
            (b"/issues/9/relations.xml", b"", good + [(b"cookie", b"synthetic=1")]),
            (b"/issues/9/relations.xml", b"", good + [(b"x-redmine-switch-user", b"admin")]),
            (b"/issues/9/relations.xml", b"", good + [(b"if-schedule-tag-match", b"x")]),
            (b"/issues/9/relations.xml", b"", good + [(b"transfer-encoding", b"chunked")]),
            (b"/issues/9/relations.xml", b"", good + [(b"content-length", b"00")]),
            (b"/issues/9/relations.xml", b"", good + [(b"x-redmine-api-key", b"b" * 40)]),
        )
        for path, query, headers in cases:
            with self.subTest(path=path, query=query):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(200, [], [b"<native/>"])]
                output = await self.request(front=front, method="GET", path=path,
                                            query=query, chunks=[b""], headers=headers)
                self.assertEqual(b"<native/>", output[1]["body"])
                self.assertEqual(1, len(self.backend.requests))
                self.assertFalse(any(name.startswith(b"x-redmine-python-")
                                     for name, _ in self.backend.requests[0]["headers"]))

    def prepare_issue_relation_detail_xml_owner(self):
        fixture = issue_relation_detail_xml_fixture.IssueRelationDetailXmlRouteTest(
            "test_exact_xml_and_signed_delay"
        )
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            issue_relation_detail_xml_database=fixture.path,
            issue_relation_detail_xml_owner_mode=True,
            issue_relation_detail_xml_owner_token=b"synthetic-issue-relation-detail-xml-token-test-only",
            issue_relation_detail_xml_public_host="redmine.example.test",
        )
        prefix = b"x-redmine-python-issue-relation-detail-xml-"
        approval = (
            204,
            [(prefix + b"preflight", b"approved"),
             (prefix + b"relation-id", b"9"),
             (prefix + b"project-id", b"3"),
             (prefix + b"admin-id", b"5"),
             (prefix + b"digest", issue_relation_detail_xml_fixture._digest(fixture.values).encode()),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return fixture, front, approval

    async def test_issue_relation_detail_xml_two_approvals_and_second_denial_no_replay(self):
        fixture, front, approval = self.prepare_issue_relation_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity"),
                   (b"x-redmine-api-key", b"a" * 40)]
        self.backend.scripted_responses = [approval, approval]
        output = await self.request(
            front=front, method="GET", path=b"/relations/9.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(fixture.render(), output[1]["body"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.issue_relation_detail_xml_owned_responses)
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

        prefix = b"x-redmine-python-issue-relation-detail-xml-"
        for second in (
            (204, [(name, b"0" * 64 if name == prefix + b"digest" else value)
                   for name, value in approval[1]], [b""]),
            (403, [(prefix + b"preflight", b"denied")], [b"private"]),
        ):
            with self.subTest(status=second[0]):
                self.backend.requests.clear()
                self.backend.scripted_responses = [approval, second, (200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=b"/relations/9.xml",
                    query=b"", chunks=[b""], headers=headers,
                )
                if second[0] == 204:
                    self.assert_xml_fail_closed(output, 2)
                else:
                    self.assert_xml_native_reply(output, 403, b"private", 2)

    async def test_issue_relation_detail_xml_stale_snapshot_fails_closed_and_first_denial_native(self):
        fixture, front, approval = self.prepare_issue_relation_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity"),
                   (b"x-redmine-api-key", b"a" * 40)]
        fixture.db.execute("UPDATE issue_relations SET relation_type='relates' WHERE id=9")
        fixture.db.commit()
        self.backend.scripted_responses = [approval, (200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/relations/9.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 1)
        self.assertEqual(0, front.issue_relation_detail_xml_owned_responses)

        self.backend.requests.clear()
        self.backend.scripted_responses = [
            (403, [(b"x-redmine-python-issue-relation-detail-xml-preflight", b"denied")],
             [b"denied"])
        ]
        output = await self.request(
            front=front, method="GET", path=b"/relations/9.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(403, output[0]["status"])
        self.assertEqual(b"denied", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

    async def test_issue_relation_detail_xml_normal_204_does_not_repeat_callbacks(self):
        _fixture, front, approval = self.prepare_issue_relation_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity"),
                   (b"x-redmine-api-key", b"a" * 40)]
        native = (204, [(b"cache-control", b"private, no-store")], [b""])
        self.backend.scripted_responses = [native]
        output = await self.request(
            front=front, method="GET", path=b"/relations/9.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 1)

        self.backend.requests.clear()
        self.backend.scripted_responses = [approval, native]
        output = await self.request(
            front=front, method="GET", path=b"/relations/9.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 2)
        self.assertEqual(0, front.issue_relation_detail_xml_owned_responses)

    def test_issue_relation_detail_xml_rejects_approval_header_drift(self):
        _fixture, front, approval = self.prepare_issue_relation_detail_xml_owner()
        valid = approval[1]
        self.assertIsNotNone(front._issue_relation_detail_xml_approval(204, valid, b""))
        for extra in ((b"set-cookie", b"synthetic=1"), (b"x-extra", b"unexpected"),
                      (b"cache-control", b"private, no-store"), valid[4]):
            with self.subTest(extra=extra[0]):
                self.assertIsNone(front._issue_relation_detail_xml_approval(
                    204, valid + [extra], b"",
                ))

    async def test_issue_relation_detail_xml_raw_credential_query_and_flag_gates(self):
        _fixture, front, _approval = self.prepare_issue_relation_detail_xml_owner()
        good = [(b"host", b"redmine.example.test"),
                (b"accept-encoding", b"identity"),
                (b"x-redmine-api-key", b"a" * 40)]
        cases = (
            (b"/relations/09.xml", b"", good),
            (b"/relations/9.xml", b"key=synthetic", good),
            (b"/relations/9.xml", b"", good + [(b"authorization", b"Basic synthetic")]),
            (b"/relations/9.xml", b"", good + [(b"cookie", b"synthetic=1")]),
            (b"/relations/9.xml", b"", good[:-1] + [(b"x-redmine-api-key", b"A" * 40)]),
            (b"/relations/9.xml", b"", good[:1] + [(b"accept-encoding", b"gzip")] + good[2:]),
            (b"/relations/9.xml", b"", good + [(b"x-redmine-api-key", b"b" * 40)]),
            (b"/relations/9.xml", b"", good + [(b"accept-encoding", b"identity")]),
            (b"/relations/9.xml", b"", good + [(b"cookie", b"")]),
            (b"/relations/9.xml", b"", good + [(b"if-none-match", b"\"synthetic\"")]),
        )
        for path, query, headers in cases:
            with self.subTest(path=path, query=query):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=path, query=query,
                    chunks=[b""], headers=headers,
                )
                self.assertEqual(b"<native/>", output[1]["body"])
                self.assertEqual(1, len(self.backend.requests))
        front.issue_relation_detail_xml_owner_mode = False
        self.backend.requests.clear()
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/relations/9.xml", query=b"",
            chunks=[b""], headers=good,
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertEqual(0, front.issue_relation_detail_xml_owned_responses)

    def prepare_issue_category_detail_xml_owner(self):
        fixture = issue_category_detail_xml_fixture.IssueCategoryDetailXmlRouteTest(
            "test_exact_xml_and_principal_ready"
        )
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            issue_category_detail_xml_database=fixture.path,
            issue_category_detail_xml_owner_mode=True,
            issue_category_detail_xml_owner_token=b"synthetic-issue-category-detail-xml-token-test",
            issue_category_detail_xml_public_host="redmine.example.test",
        )
        prefix = b"x-redmine-python-issue-category-detail-xml-"
        approval = (
            204,
            [(prefix + b"preflight", b"approved"),
             (prefix + b"category-id", b"9"),
             (prefix + b"project-id", b"3"),
             (prefix + b"anonymous-id", b"5"),
             (prefix + b"digest", issue_category_detail_xml_fixture._digest(fixture.values).encode()),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return fixture, front, approval

    async def test_issue_category_detail_xml_changed_second_fails_closed_and_native_denial(self):
        fixture, front, approval = self.prepare_issue_category_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity")]
        self.backend.scripted_responses = [approval, approval]
        output = await self.request(
            front=front, method="GET", path=b"/issue_categories/9.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(fixture.render(), output[1]["body"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.issue_category_detail_xml_owned_responses)
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

        prefix = b"x-redmine-python-issue-category-detail-xml-"
        changed = (204, [(name, b"0" * 64 if name == prefix + b"digest" else value)
                         for name, value in approval[1]], [b""])
        self.backend.requests.clear()
        self.backend.scripted_responses = [approval, changed, (200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/issue_categories/9.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 2)

        self.backend.requests.clear()
        self.backend.scripted_responses = [
            approval,
            (403, [(prefix + b"preflight", b"denied")], [b"private"]),
            (200, [], [b"<unexpected-replay/>"]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/issue_categories/9.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_native_reply(output, 403, b"private", 2)
        self.assertEqual(1, len(self.backend.scripted_responses))

    async def test_issue_category_detail_xml_first_use_native_and_stale_snapshot_fails_closed(self):
        fixture, front, approval = self.prepare_issue_category_detail_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity")]
        fixture.update("DELETE FROM users WHERE id = 5")
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/issue_categories/9.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in self.backend.requests[0]["headers"]))

        fixture.update("INSERT INTO users VALUES (5,'AnonymousUser',0)")
        fixture.update("DELETE FROM roles WHERE id = 6")
        self.backend.requests.clear()
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/issue_categories/9.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in self.backend.requests[0]["headers"]))

        fixture.update("INSERT INTO roles VALUES (6,2,?)", ("---\n- :view_issues\n",))
        fixture.update("UPDATE issue_categories SET name = 'Changed' WHERE id = 9")
        self.backend.requests.clear()
        self.backend.scripted_responses = [approval, (200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/issue_categories/9.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 1)

    async def test_issue_category_detail_xml_request_and_normal_204_gates(self):
        _fixture, front, approval = self.prepare_issue_category_detail_xml_owner()
        good = [(b"host", b"redmine.example.test"),
                (b"accept-encoding", b"identity")]
        for path, query, headers in (
            (b"/issue_categories/09.xml", b"", good),
            (b"/issue_categories/9.xml", b"unused=1", good),
            (b"/issue_categories/9.xml", b"", good + [(b"x-redmine-nometa", b"")]),
            (b"/issue_categories/9.xml", b"", good + [(b"x-redmine-api-key", b"a" * 40)]),
            (b"/issue_categories/9.xml", b"", good + [(b"authorization", b"Basic synthetic")]),
            (b"/issue_categories/9.xml", b"", good + [(b"accept-encoding", b"gzip")]),
        ):
            with self.subTest(path=path, query=query, headers=headers):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=path, query=query,
                    chunks=[b""], headers=headers,
                )
                self.assertEqual(b"<native/>", output[1]["body"])
                self.assertEqual(1, len(self.backend.requests))
        self.backend.requests.clear()
        output = await self.request(
            front=front, method="GET", path=b"/issue_categories/9.xml",
            query=b"", chunks=[b""],
            headers=good + [(b"host", b"redmine.example.test")],
        )
        self.assertEqual(400, output[0]["status"])
        self.assertEqual(0, len(self.backend.requests))
        native = (204, [(b"cache-control", b"private, no-store")], [b""])
        for scripted, count in (([native], 1), ([approval, native], 2)):
            self.backend.requests.clear()
            self.backend.scripted_responses = scripted
            output = await self.request(
                front=front, method="GET", path=b"/issue_categories/9.xml",
                query=b"", chunks=[b""], headers=good,
            )
            self.assert_xml_fail_closed(output, count)

    def test_issue_category_detail_xml_rejects_header_drift(self):
        _fixture, front, approval = self.prepare_issue_category_detail_xml_owner()
        valid = approval[1]
        self.assertIsNotNone(front._issue_category_detail_xml_approval(204, valid, b""))
        for extra in ((b"set-cookie", b"synthetic=1"), (b"x-extra", b"unexpected"),
                      (b"cache-control", b"private, no-store"), valid[4]):
            with self.subTest(extra=extra[0]):
                self.assertIsNone(front._issue_category_detail_xml_approval(
                    204, valid + [extra], b"",
                ))

    def prepare_issue_categories_index_xml_owner(self):
        fixture = issue_categories_index_xml_fixture.IssueCategoriesIndexXmlRouteTest(
            "test_exact_multiple_and_empty_xml"
        )
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        front = PythonFrontController(
            puma_socket=self.socket_path, public_host="redmine.example.test",
            issue_categories_index_xml_database=fixture.path,
            issue_categories_index_xml_owner_mode=True,
            issue_categories_index_xml_owner_token=b"synthetic-issue-categories-index-xml-token-test",
            issue_categories_index_xml_public_host="redmine.example.test",
        )
        prefix = b"x-redmine-python-issue-categories-index-xml-"
        approval = (
            204,
            [(prefix + b"preflight", b"approved"),
             (prefix + b"project-id", b"3"),
             (prefix + b"anonymous-id", b"5"),
             (prefix + b"digest", issue_categories_index_xml_fixture._digest(fixture.values).encode()),
             (b"cache-control", b"private, no-store"),
             (b"content-length", b"0"),
             (b"x-frame-options", b"SAMEORIGIN"),
             (b"x-content-type-options", b"nosniff"),
             (b"x-download-options", b"noopen"),
             (b"x-permitted-cross-domain-policies", b"none"),
             (b"x-xss-protection", b"1; mode=block"),
             (b"referrer-policy", b"strict-origin-when-cross-origin")],
            [b""],
        )
        return fixture, front, approval

    async def test_issue_categories_index_xml_changed_second_fails_closed_and_native_denial(self):
        fixture, front, approval = self.prepare_issue_categories_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity")]
        self.backend.scripted_responses = [approval, approval]
        output = await self.request(
            front=front, method="GET", path=b"/projects/3/issue_categories.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(200, output[0]["status"])
        self.assertEqual(fixture.render(), output[1]["body"])
        self.assertEqual(2, len(self.backend.requests))
        self.assertEqual(1, front.issue_categories_index_xml_owned_responses)
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in output[0]["headers"]))

        prefix = b"x-redmine-python-issue-categories-index-xml-"
        changed = (204, [(name, b"0" * 64 if name == prefix + b"digest" else value)
                         for name, value in approval[1]], [b""])
        self.backend.requests.clear()
        self.backend.scripted_responses = [approval, changed, (200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects/3/issue_categories.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 2)

        self.backend.requests.clear()
        self.backend.scripted_responses = [
            approval,
            (403, [(prefix + b"preflight", b"denied")], [b"private"]),
            (200, [], [b"<unexpected-replay/>"]),
        ]
        output = await self.request(
            front=front, method="GET", path=b"/projects/3/issue_categories.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_native_reply(output, 403, b"private", 2)
        self.assertEqual(1, len(self.backend.scripted_responses))

    async def test_issue_categories_index_xml_first_use_native_and_stale_snapshot_fails_closed(self):
        fixture, front, approval = self.prepare_issue_categories_index_xml_owner()
        headers = [(b"host", b"redmine.example.test"),
                   (b"accept-encoding", b"identity")]
        fixture.update("DELETE FROM users WHERE id = 5")
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects/3/issue_categories.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in self.backend.requests[0]["headers"]))

        fixture.update("INSERT INTO users VALUES (5,'AnonymousUser',0)")
        fixture.update("DELETE FROM roles WHERE id = 6")
        self.backend.requests.clear()
        self.backend.scripted_responses = [(200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects/3/issue_categories.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assertEqual(b"<native/>", output[1]["body"])
        self.assertEqual(1, len(self.backend.requests))
        self.assertFalse(any(name.startswith(b"x-redmine-python-")
                             for name, _ in self.backend.requests[0]["headers"]))

        fixture.update("INSERT INTO roles VALUES (6,2,?)", ("---\n- :view_issues\n",))
        fixture.update("UPDATE issue_categories SET name = 'Changed' WHERE id = 9")
        self.backend.requests.clear()
        self.backend.scripted_responses = [approval, (200, [], [b"<native/>"])]
        output = await self.request(
            front=front, method="GET", path=b"/projects/3/issue_categories.xml",
            query=b"", chunks=[b""], headers=headers,
        )
        self.assert_xml_fail_closed(output, 1)

    async def test_issue_categories_index_xml_request_and_normal_204_gates(self):
        _fixture, front, approval = self.prepare_issue_categories_index_xml_owner()
        good = [(b"host", b"redmine.example.test"),
                (b"accept-encoding", b"identity")]
        for path, query, headers in (
            (b"/projects/03/issue_categories.xml", b"", good),
            (b"/projects/3/issue_categories.xml", b"unused=1", good),
            (b"/projects/3/issue_categories.xml", b"", good + [(b"x-redmine-nometa", b"")]),
            (b"/projects/3/issue_categories.xml", b"", good + [(b"x-redmine-api-key", b"a" * 40)]),
            (b"/projects/3/issue_categories.xml", b"", good + [(b"authorization", b"Basic synthetic")]),
            (b"/projects/3/issue_categories.xml", b"", good + [(b"accept-encoding", b"gzip")]),
        ):
            with self.subTest(path=path, query=query, headers=headers):
                self.backend.requests.clear()
                self.backend.scripted_responses = [(200, [], [b"<native/>"])]
                output = await self.request(
                    front=front, method="GET", path=path, query=query,
                    chunks=[b""], headers=headers,
                )
                self.assertEqual(b"<native/>", output[1]["body"])
                self.assertEqual(1, len(self.backend.requests))
        self.backend.requests.clear()
        output = await self.request(
            front=front, method="GET", path=b"/projects/3/issue_categories.xml",
            query=b"", chunks=[b""],
            headers=good + [(b"host", b"redmine.example.test")],
        )
        self.assertEqual(400, output[0]["status"])
        self.assertEqual(0, len(self.backend.requests))
        native = (204, [(b"cache-control", b"private, no-store")], [b""])
        for scripted, count in (([native], 1), ([approval, native], 2)):
            self.backend.requests.clear()
            self.backend.scripted_responses = scripted
            output = await self.request(
                front=front, method="GET", path=b"/projects/3/issue_categories.xml",
                query=b"", chunks=[b""], headers=good,
            )
            self.assert_xml_fail_closed(output, count)

    def test_issue_categories_index_xml_rejects_header_drift(self):
        _fixture, front, approval = self.prepare_issue_categories_index_xml_owner()
        valid = approval[1]
        self.assertIsNotNone(front._issue_categories_index_xml_approval(204, valid, b""))
        for extra in ((b"set-cookie", b"synthetic=1"), (b"x-extra", b"unexpected"),
                      (b"cache-control", b"private, no-store"), valid[3]):
            with self.subTest(extra=extra[0]):
                self.assertIsNone(front._issue_categories_index_xml_approval(
                    204, valid + [extra], b"",
                ))


if __name__ == "__main__":
    unittest.main()
