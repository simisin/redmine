#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Opt-in direct-TLS ASGI front controller for the private Rails process."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import ipaddress
import os
import re
import stat
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import formatdate
from functools import partial
from pathlib import Path
from typing import Any, Callable

import httpx
from git_host_ingress_gateway import (
    CHANGE_REQUEST_OBSERVATION,
    CHANGE_REQUESTS,
    COLLECTION,
    CONNECTION,
    DELIVERY,
    issue_link_path,
    GitHostIngressGateway,
    read_private_key,
    reconciliation_evidence_path,
    require_private_file,
)
from python_puma_transport import SupervisedPumaTransport
from python_issue_categories_route import (
    IssueCategoriesRouteUnavailable,
    issue_category_detail_json,
    issue_categories_json,
)
from python_issue_route import (
    MAX_ISSUE_JSON_BYTES,
    IssueRouteUnavailable,
    issue_json_with_oracle,
)
from python_issue_detail_route import IssueDetailRouteUnavailable, issue_detail_json
from python_issue_index_shadow import IssueIndexShadowUnavailable, issue_index_certified_json
from python_project_issue_index_owner import (
    ProjectIssueIndexOwnerUnavailable, project_issue_index_certified_json,
)
from python_time_entry_index_shadow import TimeEntryIndexShadowUnavailable, time_entry_index_certified_json
from python_files_index_shadow import FilesIndexShadowUnavailable, files_index_certified_json
from python_attachment_metadata_shadow import (
    AttachmentMetadataShadowUnavailable, attachment_metadata_certified_json,
)
from python_news_global_index_shadow import NewsGlobalIndexShadowUnavailable, news_global_index_certified_json
from python_issue_priorities_xml_route import IssuePrioritiesXmlUnavailable, issue_priorities_xml
from python_enumerations_xml_route import (
    EnumerationXmlUnavailable,
    document_categories_xml,
    time_entry_activities_xml,
)
from python_issue_priorities_route import (
    MAX_ISSUE_PRIORITIES_JSON_BYTES,
    IssuePrioritiesRouteUnavailable,
    issue_priorities_approved_json,
    issue_priorities_json_with_oracle,
)
from python_document_categories_route import (
    MAX_DOCUMENT_CATEGORIES_JSON_BYTES,
    DocumentCategoriesRouteUnavailable,
    document_categories_json,
    document_categories_approved_json,
    document_categories_json_with_oracle,
)
from python_groups_route import (
    MAX_GROUPS_JSON_BYTES,
    GroupsRouteUnavailable,
    group_detail_json,
    groups_json,
    groups_json_with_oracle,
)
from python_documents_route import (
    DocumentsRouteUnavailable,
    document_detail_json,
    documents_json,
)
from python_news_route import NewsRouteUnavailable, news_detail_json
from python_news_index_route import news_index_json
from python_issue_relations_route import (
    IssueRelationsRouteUnavailable,
    issue_relation_detail_json,
    issue_relations_json,
)
from python_issue_status_route import (
    MAX_ISSUE_STATUS_JSON_BYTES,
    IssueStatusRouteUnavailable,
    issue_status_approved_json,
    issue_status_json_with_oracle,
)
from python_time_entry_activities_route import (
    MAX_TIME_ENTRY_ACTIVITIES_JSON_BYTES,
    TimeEntryActivitiesRouteUnavailable,
    time_entry_activities_approved_json,
    time_entry_activities_json_with_oracle,
)
from python_project_route import (
    MAX_PROJECT_JSON_BYTES,
    ProjectRouteUnavailable,
    _sqlite_file,
    project_owned_json,
    project_json_with_oracle,
)
from python_roles_route import RolesRouteUnavailable, role_detail_json, roles_json
from python_versions_route import VersionsRouteUnavailable, version_detail_json, versions_json
from python_time_entry_detail_route import (
    TimeEntryDetailRouteUnavailable,
    time_entry_detail_json,
)
from python_membership_detail_route import (
    MembershipDetailRouteUnavailable,
    membership_detail_json,
)
from python_memberships_index_route import (
    MembershipsIndexRouteUnavailable,
    memberships_index_json,
)
from python_queries_index_route import QueriesIndexRouteUnavailable, queries_index_json
from python_queries_xml_route import QueriesXmlUnavailable, queries_xml
from python_projects_xml_route import ProjectsXmlUnavailable, projects_xml
from python_project_detail_xml_route import ProjectDetailXmlUnavailable, project_detail_xml
from python_news_detail_xml_route import NewsDetailXmlUnavailable, news_detail_xml
from python_project_news_index_xml_route import (
    ProjectNewsIndexXmlUnavailable, project_news_index_xml,
)
from python_news_global_index_xml_route import (
    NewsGlobalIndexXmlUnavailable, _readiness as news_global_xml_principal_ready,
    news_global_index_xml,
)
from python_project_versions_index_xml_route import (
    ProjectVersionsIndexXmlUnavailable,
    project_versions_index_xml,
    project_versions_index_xml_builtins_present,
)
from python_project_files_index_xml_route import (
    ProjectFilesIndexXmlUnavailable,
    project_files_index_xml,
    project_files_index_xml_builtins_present,
)
from python_project_documents_index_xml_route import (
    ProjectDocumentsIndexXmlUnavailable,
    project_documents_index_xml,
    project_documents_index_xml_builtins_present,
)
from python_document_detail_xml_route import (
    DocumentDetailXmlUnavailable, document_detail_xml,
)
from python_version_detail_xml_route import (
    VersionDetailXmlUnavailable, version_detail_xml,
)
from python_issue_relation_detail_xml_route import (
    IssueRelationDetailXmlUnavailable, issue_relation_detail_xml,
)
from python_issue_relations_index_xml_route import (
    IssueRelationsIndexXmlUnavailable, issue_relations_index_xml,
)
from python_issue_category_detail_xml_route import (
    IssueCategoryDetailXmlUnavailable, issue_category_detail_xml, principal_ready,
)
from python_issue_categories_index_xml_route import (
    IssueCategoriesIndexXmlUnavailable, issue_categories_index_xml,
)
from python_users_detail_route import UsersDetailRouteUnavailable, users_detail_json
from python_my_account_route import MyAccountRouteUnavailable, my_account_json
from python_issue_status_xml_route import IssueStatusXmlUnavailable, issue_status_xml
from python_tracker_xml_route import TrackerXmlUnavailable, tracker_xml
from python_roles_xml_route import RolesXmlUnavailable, roles_xml
from python_role_detail_xml_route import RoleDetailXmlUnavailable, role_detail_xml
from python_projects_index_route import ProjectsIndexRouteUnavailable, projects_index_json
from python_custom_fields_route import CustomFieldsRouteUnavailable, custom_fields_index_json
from python_users_index_route import UsersIndexRouteUnavailable, users_index_json
from python_empty_search_route import empty_search_json
from python_wiki_index_xml_route import WikiIndexXmlUnavailable, wiki_index_xml
from python_wiki_index_route import (
    WikiIndexRouteUnavailable, wiki_index_json, wiki_private_index_json,
)
from python_wiki_detail_route import WikiDetailRouteUnavailable, wiki_detail_json
from python_wiki_revision_route import WikiRevisionRouteUnavailable, wiki_revision_json
from python_trackers_route import (
    MAX_TRACKERS_JSON_BYTES,
    TrackersRouteUnavailable,
    trackers_json,
    tracker_approved_json,
    trackers_json_with_oracle,
)
from websockets.asyncio.client import unix_connect
from websockets.exceptions import ConnectionClosed, WebSocketException

HEADER_NAME = re.compile(rb"\A[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
PUBLIC_HOST = re.compile(r"\A[a-z0-9.-]+(?::[0-9]{1,5})?\Z", re.IGNORECASE)
PROJECT_JSON_PATH = re.compile(rb"\A/projects/([1-9][0-9]{0,18})\.json\Z")
PROJECT_PREFLIGHT_HEADER = b"x-redmine-python-project-preflight"
PROJECT_VERSION_DIGEST_HEADER = b"x-redmine-python-project-version-digest"
PROJECTS_INDEX_JSON_PATH = b"/projects.json"
PROJECTS_INDEX_PREFLIGHT_HEADER = b"x-redmine-python-projects-index-preflight"
PROJECTS_INDEX_IDS_HEADER = b"x-redmine-python-projects-index-ids"
PROJECTS_INDEX_COUNT_HEADER = b"x-redmine-python-projects-index-count"
PROJECTS_INDEX_DIGEST_HEADER = b"x-redmine-python-projects-index-digest"
CUSTOM_FIELDS_INDEX_JSON_PATH = b"/custom_fields.json"
CUSTOM_FIELDS_INDEX_PREFLIGHT_HEADER = b"x-redmine-python-custom-fields-index-preflight"
CUSTOM_FIELDS_INDEX_ADMIN_ID_HEADER = b"x-redmine-python-custom-fields-index-admin-id"
CUSTOM_FIELDS_INDEX_IDS_HEADER = b"x-redmine-python-custom-fields-index-ids"
CUSTOM_FIELDS_INDEX_COUNT_HEADER = b"x-redmine-python-custom-fields-index-count"
CUSTOM_FIELDS_INDEX_DIGEST_HEADER = b"x-redmine-python-custom-fields-index-digest"
USERS_INDEX_JSON_PATH = b"/users.json"
USERS_INDEX_PREFLIGHT_HEADER = b"x-redmine-python-users-index-preflight"
USERS_INDEX_ADMIN_ID_HEADER = b"x-redmine-python-users-index-admin-id"
USERS_INDEX_IDS_HEADER = b"x-redmine-python-users-index-ids"
USERS_INDEX_COUNT_HEADER = b"x-redmine-python-users-index-count"
USERS_INDEX_OFFSET_HEADER = b"x-redmine-python-users-index-offset"
USERS_INDEX_LIMIT_HEADER = b"x-redmine-python-users-index-limit"
USERS_INDEX_DIGEST_HEADER = b"x-redmine-python-users-index-digest"
ISSUE_JSON_PATH = re.compile(rb"\A/issues/([1-9][0-9]{0,18})\.json\Z")
ISSUE_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-issue-detail-preflight"
ISSUE_DETAIL_ISSUE_ID_HEADER = b"x-redmine-python-issue-detail-issue-id"
ISSUE_DETAIL_PROJECT_ID_HEADER = b"x-redmine-python-issue-detail-project-id"
ISSUE_DETAIL_ANONYMOUS_ID_HEADER = b"x-redmine-python-issue-detail-anonymous-id"
ISSUE_DETAIL_ROLE_ID_HEADER = b"x-redmine-python-issue-detail-role-id"
ISSUE_DETAIL_DIGEST_HEADER = b"x-redmine-python-issue-detail-digest"
ISSUE_STATUSES_JSON_PATH = b"/issue_statuses.json"
ISSUE_STATUS_PREFLIGHT_HEADER = b"x-redmine-python-issue-status-preflight"
ISSUE_STATUS_JSON_PREFIX = b"x-redmine-python-issue-status-json-"
ISSUE_STATUS_JSON_PREFLIGHT_HEADER = ISSUE_STATUS_JSON_PREFIX + b"preflight"
ISSUE_STATUS_JSON_ANONYMOUS_ID_HEADER = ISSUE_STATUS_JSON_PREFIX + b"anonymous-id"
ISSUE_STATUS_JSON_COUNT_HEADER = ISSUE_STATUS_JSON_PREFIX + b"count"
ISSUE_STATUS_JSON_DIGEST_HEADER = ISSUE_STATUS_JSON_PREFIX + b"digest"
ISSUE_STATUS_XML_PATH = b"/issue_statuses.xml"
ISSUE_STATUS_XML_PREFIX = b"x-redmine-python-issue-status-xml-"
ISSUE_STATUS_XML_PREFLIGHT_HEADER = ISSUE_STATUS_XML_PREFIX + b"preflight"
ISSUE_STATUS_XML_ANONYMOUS_ID_HEADER = ISSUE_STATUS_XML_PREFIX + b"anonymous-id"
ISSUE_STATUS_XML_DIGEST_HEADER = ISSUE_STATUS_XML_PREFIX + b"digest"
TRACKER_XML_PATH = b"/trackers.xml"
TRACKER_XML_PREFIX = b"x-redmine-python-trackers-xml-"
TRACKER_XML_PREFLIGHT_HEADER = TRACKER_XML_PREFIX + b"preflight"
TRACKER_XML_ANONYMOUS_ID_HEADER = TRACKER_XML_PREFIX + b"anonymous-id"
TRACKER_XML_COUNT_HEADER = TRACKER_XML_PREFIX + b"count"
TRACKER_XML_DIGEST_HEADER = TRACKER_XML_PREFIX + b"digest"
ROLES_XML_PATH = b"/roles.xml"
ROLES_XML_PREFIX = b"x-redmine-python-roles-xml-"
ROLES_XML_PREFLIGHT_HEADER = ROLES_XML_PREFIX + b"preflight"
ROLES_XML_ANONYMOUS_ID_HEADER = ROLES_XML_PREFIX + b"anonymous-id"
ROLES_XML_COUNT_HEADER = ROLES_XML_PREFIX + b"count"
ROLES_XML_DIGEST_HEADER = ROLES_XML_PREFIX + b"digest"
ROLE_DETAIL_XML_PATH = re.compile(rb"\A/roles/([1-9][0-9]{0,18})\.xml\Z")
ROLE_DETAIL_XML_PREFIX = b"x-redmine-python-role-detail-xml-"
ROLE_DETAIL_XML_PREFLIGHT_HEADER = ROLE_DETAIL_XML_PREFIX + b"preflight"
ROLE_DETAIL_XML_ANONYMOUS_ID_HEADER = ROLE_DETAIL_XML_PREFIX + b"anonymous-id"
ROLE_DETAIL_XML_ROLE_ID_HEADER = ROLE_DETAIL_XML_PREFIX + b"role-id"
ROLE_DETAIL_XML_DIGEST_HEADER = ROLE_DETAIL_XML_PREFIX + b"digest"
ISSUE_STATUS_PREFLIGHT_APPROVED = b"approved"
TRACKERS_JSON_PATH = b"/trackers.json"
TRACKER_JSON_PREFIX = b"x-redmine-python-trackers-json-"
TRACKER_JSON_PREFLIGHT_HEADER = TRACKER_JSON_PREFIX + b"preflight"
TRACKER_JSON_ANONYMOUS_ID_HEADER = TRACKER_JSON_PREFIX + b"anonymous-id"
TRACKER_JSON_COUNT_HEADER = TRACKER_JSON_PREFIX + b"count"
TRACKER_JSON_DIGEST_HEADER = TRACKER_JSON_PREFIX + b"digest"
TRACKERS_PREFLIGHT_HEADER = b"x-redmine-python-trackers-preflight"
ISSUE_PRIORITIES_XML_PATH = b"/enumerations/issue_priorities.xml"
ISSUE_PRIORITIES_XML_PREFIX = b"x-redmine-python-issue-priorities-xml-"
ISSUE_PRIORITIES_XML_PREFLIGHT_HEADER = ISSUE_PRIORITIES_XML_PREFIX + b"preflight"
ISSUE_PRIORITIES_XML_ANONYMOUS_ID_HEADER = ISSUE_PRIORITIES_XML_PREFIX + b"anonymous-id"
ISSUE_PRIORITIES_XML_COUNT_HEADER = ISSUE_PRIORITIES_XML_PREFIX + b"count"
ISSUE_PRIORITIES_XML_DIGEST_HEADER = ISSUE_PRIORITIES_XML_PREFIX + b"digest"
DOCUMENT_CATEGORIES_XML_PATH = b"/enumerations/document_categories.xml"
DOCUMENT_CATEGORIES_XML_PREFIX = b"x-redmine-python-document-categories-xml-"
DOCUMENT_CATEGORIES_XML_PREFLIGHT_HEADER = DOCUMENT_CATEGORIES_XML_PREFIX + b"preflight"
DOCUMENT_CATEGORIES_XML_ANONYMOUS_ID_HEADER = DOCUMENT_CATEGORIES_XML_PREFIX + b"anonymous-id"
DOCUMENT_CATEGORIES_XML_COUNT_HEADER = DOCUMENT_CATEGORIES_XML_PREFIX + b"count"
DOCUMENT_CATEGORIES_XML_DIGEST_HEADER = DOCUMENT_CATEGORIES_XML_PREFIX + b"digest"
TIME_ENTRY_ACTIVITIES_XML_PATH = b"/enumerations/time_entry_activities.xml"
TIME_ENTRY_ACTIVITIES_XML_PREFIX = b"x-redmine-python-time-entry-activities-xml-"
TIME_ENTRY_ACTIVITIES_XML_PREFLIGHT_HEADER = TIME_ENTRY_ACTIVITIES_XML_PREFIX + b"preflight"
TIME_ENTRY_ACTIVITIES_XML_ANONYMOUS_ID_HEADER = TIME_ENTRY_ACTIVITIES_XML_PREFIX + b"anonymous-id"
TIME_ENTRY_ACTIVITIES_XML_COUNT_HEADER = TIME_ENTRY_ACTIVITIES_XML_PREFIX + b"count"
TIME_ENTRY_ACTIVITIES_XML_DIGEST_HEADER = TIME_ENTRY_ACTIVITIES_XML_PREFIX + b"digest"
ISSUE_PRIORITIES_JSON_PATH = b"/enumerations/issue_priorities.json"
ISSUE_PRIORITIES_JSON_PREFIX = b"x-redmine-python-issue-priorities-json-"
ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER = ISSUE_PRIORITIES_JSON_PREFIX + b"preflight"
ISSUE_PRIORITIES_JSON_ANONYMOUS_ID_HEADER = ISSUE_PRIORITIES_JSON_PREFIX + b"anonymous-id"
ISSUE_PRIORITIES_JSON_COUNT_HEADER = ISSUE_PRIORITIES_JSON_PREFIX + b"count"
ISSUE_PRIORITIES_JSON_DIGEST_HEADER = ISSUE_PRIORITIES_JSON_PREFIX + b"digest"
ISSUE_PRIORITIES_PREFLIGHT_HEADER = b"x-redmine-python-issue-priorities-preflight"
TIME_ENTRY_ACTIVITIES_JSON_PATH = b"/enumerations/time_entry_activities.json"
TIME_ENTRY_ACTIVITIES_JSON_PREFIX = b"x-redmine-python-time-entry-activities-json-"
TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER = TIME_ENTRY_ACTIVITIES_JSON_PREFIX + b"preflight"
TIME_ENTRY_ACTIVITIES_JSON_ANONYMOUS_ID_HEADER = TIME_ENTRY_ACTIVITIES_JSON_PREFIX + b"anonymous-id"
TIME_ENTRY_ACTIVITIES_JSON_COUNT_HEADER = TIME_ENTRY_ACTIVITIES_JSON_PREFIX + b"count"
TIME_ENTRY_ACTIVITIES_JSON_DIGEST_HEADER = TIME_ENTRY_ACTIVITIES_JSON_PREFIX + b"digest"
TIME_ENTRY_ACTIVITIES_PREFLIGHT_HEADER = (
    b"x-redmine-python-time-entry-activities-preflight"
)
DOCUMENT_CATEGORIES_JSON_PATH = b"/enumerations/document_categories.json"
DOCUMENT_CATEGORIES_JSON_PREFIX = b"x-redmine-python-document-categories-json-"
DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER = DOCUMENT_CATEGORIES_JSON_PREFIX + b"preflight"
DOCUMENT_CATEGORIES_JSON_ANONYMOUS_ID_HEADER = DOCUMENT_CATEGORIES_JSON_PREFIX + b"anonymous-id"
DOCUMENT_CATEGORIES_JSON_COUNT_HEADER = DOCUMENT_CATEGORIES_JSON_PREFIX + b"count"
DOCUMENT_CATEGORIES_JSON_DIGEST_HEADER = DOCUMENT_CATEGORIES_JSON_PREFIX + b"digest"
DOCUMENT_CATEGORIES_PREFLIGHT_HEADER = b"x-redmine-python-document-categories-preflight"
ISSUE_CATEGORIES_JSON_PATH = re.compile(
    rb"\A/projects/([1-9][0-9]{0,18})/issue_categories\.json\Z"
)
ISSUE_CATEGORIES_PREFLIGHT_HEADER = b"x-redmine-python-issue-categories-preflight"
ISSUE_CATEGORY_DETAIL_JSON_PATH = re.compile(rb"\A/issue_categories/([1-9][0-9]{0,18})\.json\Z")
ISSUE_CATEGORY_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-issue-category-detail-preflight"
ISSUE_CATEGORY_DETAIL_CATEGORY_ID_HEADER = b"x-redmine-python-issue-category-detail-category-id"
ISSUE_CATEGORY_DETAIL_PROJECT_ID_HEADER = b"x-redmine-python-issue-category-detail-project-id"
ISSUE_CATEGORY_DETAIL_ADMIN_ID_HEADER = b"x-redmine-python-issue-category-detail-admin-id"
ISSUE_CATEGORY_DETAIL_CATEGORY_DIGEST_HEADER = b"x-redmine-python-issue-category-detail-category-name-sha256"
ISSUE_CATEGORY_DETAIL_PROJECT_DIGEST_HEADER = b"x-redmine-python-issue-category-detail-project-name-sha256"
ROLES_JSON_PATH = b"/roles.json"
ROLES_PREFLIGHT_HEADER = b"x-redmine-python-roles-preflight"
ROLE_DETAIL_JSON_PATH = re.compile(rb"\A/roles/([1-9][0-9]{0,18})\.json\Z")
ROLE_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-role-detail-preflight"
ROLE_DETAIL_ROLE_ID_HEADER = b"x-redmine-python-role-detail-role-id"
ROLE_DETAIL_ADMIN_ID_HEADER = b"x-redmine-python-role-detail-admin-id"
ROLE_DETAIL_DIGEST_HEADER = b"x-redmine-python-role-detail-digest"
VERSIONS_JSON_PATH = re.compile(rb"\A/projects/((?![0-9]+/)[a-z0-9_-]{1,100})/versions\.json\Z")
VERSIONS_PREFLIGHT_HEADER = b"x-redmine-python-versions-preflight"
VERSIONS_PROJECT_ID_HEADER = b"x-redmine-python-versions-project-id"
VERSIONS_ADMIN_ID_HEADER = b"x-redmine-python-versions-admin-id"
VERSIONS_DIGEST_HEADER = b"x-redmine-python-versions-digest"
VERSION_DETAIL_JSON_PATH = re.compile(rb"\A/versions/([1-9][0-9]{0,18})\.json\Z")
VERSION_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-version-detail-preflight"
VERSION_DETAIL_VERSION_ID_HEADER = b"x-redmine-python-version-detail-version-id"
VERSION_DETAIL_PROJECT_ID_HEADER = b"x-redmine-python-version-detail-project-id"
VERSION_DETAIL_ADMIN_ID_HEADER = b"x-redmine-python-version-detail-admin-id"
VERSION_DETAIL_DIGEST_HEADER = b"x-redmine-python-version-detail-digest"
TIME_ENTRY_DETAIL_JSON_PATH = re.compile(rb"\A/time_entries/([1-9][0-9]{0,18})\.json\Z")
TIME_ENTRY_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-time-entry-detail-preflight"
TIME_ENTRY_DETAIL_ENTRY_ID_HEADER = b"x-redmine-python-time-entry-detail-entry-id"
TIME_ENTRY_DETAIL_PROJECT_ID_HEADER = b"x-redmine-python-time-entry-detail-project-id"
TIME_ENTRY_DETAIL_ADMIN_ID_HEADER = b"x-redmine-python-time-entry-detail-admin-id"
TIME_ENTRY_DETAIL_DIGEST_HEADER = b"x-redmine-python-time-entry-detail-digest"
MEMBERSHIP_DETAIL_JSON_PATH = re.compile(rb"\A/memberships/([1-9][0-9]{0,18})\.json\Z")
MEMBERSHIP_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-membership-detail-preflight"
MEMBERSHIP_DETAIL_MEMBER_ID_HEADER = b"x-redmine-python-membership-detail-member-id"
MEMBERSHIP_DETAIL_PROJECT_ID_HEADER = b"x-redmine-python-membership-detail-project-id"
MEMBERSHIP_DETAIL_ADMIN_ID_HEADER = b"x-redmine-python-membership-detail-admin-id"
MEMBERSHIP_DETAIL_DIGEST_HEADER = b"x-redmine-python-membership-detail-digest"
MEMBERSHIPS_INDEX_JSON_PATH = re.compile(
    rb"\A/projects/([1-9][0-9]{0,18})/memberships\.json\Z"
)
MEMBERSHIPS_INDEX_PREFLIGHT_HEADER = b"x-redmine-python-memberships-index-preflight"
MEMBERSHIPS_INDEX_PROJECT_ID_HEADER = b"x-redmine-python-memberships-index-project-id"
MEMBERSHIPS_INDEX_ADMIN_ID_HEADER = b"x-redmine-python-memberships-index-admin-id"
MEMBERSHIPS_INDEX_DIGEST_HEADER = b"x-redmine-python-memberships-index-digest"
QUERIES_INDEX_JSON_PATH = b"/queries.json"
QUERIES_INDEX_PREFLIGHT_HEADER = b"x-redmine-python-queries-index-preflight"
QUERIES_INDEX_ANONYMOUS_ID_HEADER = b"x-redmine-python-queries-index-anonymous-id"
QUERIES_INDEX_COUNT_HEADER = b"x-redmine-python-queries-index-count"
QUERIES_INDEX_DIGEST_HEADER = b"x-redmine-python-queries-index-digest"
QUERIES_XML_PATH = b"/queries.xml"
QUERIES_XML_PREFIX = b"x-redmine-python-queries-xml-"
QUERIES_XML_PREFLIGHT_HEADER = QUERIES_XML_PREFIX + b"preflight"
QUERIES_XML_ANONYMOUS_ID_HEADER = QUERIES_XML_PREFIX + b"anonymous-id"
QUERIES_XML_COUNT_HEADER = QUERIES_XML_PREFIX + b"count"
QUERIES_XML_DIGEST_HEADER = QUERIES_XML_PREFIX + b"digest"
PROJECTS_XML_PATH = b"/projects.xml"
PROJECTS_XML_PREFIX = b"x-redmine-python-projects-xml-"
PROJECTS_XML_PREFLIGHT_HEADER = PROJECTS_XML_PREFIX + b"preflight"
PROJECTS_XML_IDS_HEADER = PROJECTS_XML_PREFIX + b"ids"
PROJECTS_XML_COUNT_HEADER = PROJECTS_XML_PREFIX + b"count"
PROJECTS_XML_DIGEST_HEADER = PROJECTS_XML_PREFIX + b"digest"
PROJECT_DETAIL_XML_PATH = re.compile(rb"\A/projects/([1-9][0-9]{0,18})\.xml\Z")
PROJECT_DETAIL_XML_PREFIX = b"x-redmine-python-project-detail-xml-"
PROJECT_DETAIL_XML_PREFLIGHT_HEADER = PROJECT_DETAIL_XML_PREFIX + b"preflight"
PROJECT_DETAIL_XML_ID_HEADER = PROJECT_DETAIL_XML_PREFIX + b"id"
PROJECT_DETAIL_XML_DIGEST_HEADER = PROJECT_DETAIL_XML_PREFIX + b"digest"
NEWS_DETAIL_XML_PATH = re.compile(rb"\A/news/([1-9][0-9]{0,18})\.xml\Z")
NEWS_DETAIL_XML_PREFIX = b"x-redmine-python-news-detail-xml-"
NEWS_DETAIL_XML_PREFLIGHT_HEADER = NEWS_DETAIL_XML_PREFIX + b"preflight"
NEWS_DETAIL_XML_ID_HEADER = NEWS_DETAIL_XML_PREFIX + b"id"
NEWS_DETAIL_XML_DIGEST_HEADER = NEWS_DETAIL_XML_PREFIX + b"digest"
PROJECT_NEWS_INDEX_XML_PATH = re.compile(rb"\A/projects/([1-9][0-9]{0,18})/news\.xml\Z")
PROJECT_NEWS_INDEX_XML_PREFIX = b"x-redmine-python-project-news-index-xml-"
PROJECT_NEWS_INDEX_XML_PREFLIGHT_HEADER = PROJECT_NEWS_INDEX_XML_PREFIX + b"preflight"
PROJECT_NEWS_INDEX_XML_ID_HEADER = PROJECT_NEWS_INDEX_XML_PREFIX + b"project-id"
PROJECT_NEWS_INDEX_XML_DIGEST_HEADER = PROJECT_NEWS_INDEX_XML_PREFIX + b"digest"
NEWS_GLOBAL_INDEX_XML_PATH = b"/news.xml"
NEWS_GLOBAL_INDEX_XML_PREFIX = b"x-redmine-python-news-global-index-xml-"
NEWS_GLOBAL_INDEX_XML_PREFLIGHT_HEADER = NEWS_GLOBAL_INDEX_XML_PREFIX + b"preflight"
NEWS_GLOBAL_INDEX_XML_COUNT_HEADER = NEWS_GLOBAL_INDEX_XML_PREFIX + b"count"
NEWS_GLOBAL_INDEX_XML_PROJECT_ID_HEADER = NEWS_GLOBAL_INDEX_XML_PREFIX + b"project-id"
NEWS_GLOBAL_INDEX_XML_DIGEST_HEADER = NEWS_GLOBAL_INDEX_XML_PREFIX + b"digest"
NEWS_GLOBAL_INDEX_XML_APPROVAL_HEADERS = frozenset({
    NEWS_GLOBAL_INDEX_XML_PREFLIGHT_HEADER, NEWS_GLOBAL_INDEX_XML_COUNT_HEADER,
    NEWS_GLOBAL_INDEX_XML_PROJECT_ID_HEADER, NEWS_GLOBAL_INDEX_XML_DIGEST_HEADER,
    b"cache-control", b"content-length", b"date", b"referrer-policy",
    b"x-content-type-options", b"x-download-options", b"x-frame-options",
    b"x-permitted-cross-domain-policies", b"x-request-id", b"x-runtime",
    b"x-xss-protection",
})
PROJECT_VERSIONS_INDEX_XML_PATH = re.compile(
    rb"\A/projects/([a-z0-9_-]{1,100})/versions\.xml\Z"
)
PROJECT_VERSIONS_INDEX_XML_PREFIX = b"x-redmine-python-project-versions-index-xml-"
PROJECT_VERSIONS_INDEX_XML_PREFLIGHT_HEADER = PROJECT_VERSIONS_INDEX_XML_PREFIX + b"preflight"
PROJECT_VERSIONS_INDEX_XML_ID_HEADER = PROJECT_VERSIONS_INDEX_XML_PREFIX + b"project-id"
PROJECT_VERSIONS_INDEX_XML_DIGEST_HEADER = PROJECT_VERSIONS_INDEX_XML_PREFIX + b"digest"
PROJECT_VERSIONS_INDEX_XML_APPROVAL_HEADERS = frozenset({
    PROJECT_VERSIONS_INDEX_XML_PREFLIGHT_HEADER,
    PROJECT_VERSIONS_INDEX_XML_ID_HEADER,
    PROJECT_VERSIONS_INDEX_XML_DIGEST_HEADER,
    b"cache-control", b"content-length", b"date", b"referrer-policy",
    b"x-content-type-options", b"x-download-options", b"x-frame-options",
    b"x-permitted-cross-domain-policies", b"x-request-id", b"x-runtime",
    b"x-xss-protection",
})
PROJECT_FILES_INDEX_XML_PATH = re.compile(rb"\A/projects/([1-9][0-9]{0,18})/files\.xml\Z")
PROJECT_FILES_INDEX_XML_PREFIX = b"x-redmine-python-project-files-index-xml-"
PROJECT_FILES_INDEX_XML_PREFLIGHT_HEADER = PROJECT_FILES_INDEX_XML_PREFIX + b"preflight"
PROJECT_FILES_INDEX_XML_ID_HEADER = PROJECT_FILES_INDEX_XML_PREFIX + b"project-id"
PROJECT_FILES_INDEX_XML_ANONYMOUS_ID_HEADER = PROJECT_FILES_INDEX_XML_PREFIX + b"anonymous-id"
PROJECT_FILES_INDEX_XML_ROLE_ID_HEADER = PROJECT_FILES_INDEX_XML_PREFIX + b"role-id"
PROJECT_FILES_INDEX_XML_DIGEST_HEADER = PROJECT_FILES_INDEX_XML_PREFIX + b"digest"
PROJECT_FILES_INDEX_XML_APPROVAL_HEADERS = frozenset({
    PROJECT_FILES_INDEX_XML_PREFLIGHT_HEADER, PROJECT_FILES_INDEX_XML_ID_HEADER,
    PROJECT_FILES_INDEX_XML_ANONYMOUS_ID_HEADER, PROJECT_FILES_INDEX_XML_ROLE_ID_HEADER,
    PROJECT_FILES_INDEX_XML_DIGEST_HEADER,
    b"cache-control", b"content-length", b"date", b"referrer-policy",
    b"x-content-type-options", b"x-download-options", b"x-frame-options",
    b"x-permitted-cross-domain-policies", b"x-request-id", b"x-runtime",
    b"x-xss-protection",
})
PROJECT_DOCUMENTS_INDEX_XML_PATH = re.compile(
    rb"\A/projects/([1-9][0-9]{0,18})/documents\.xml\Z"
)
PROJECT_DOCUMENTS_INDEX_XML_PREFIX = b"x-redmine-python-project-documents-index-xml-"
PROJECT_DOCUMENTS_INDEX_XML_PREFLIGHT_HEADER = PROJECT_DOCUMENTS_INDEX_XML_PREFIX + b"preflight"
PROJECT_DOCUMENTS_INDEX_XML_ID_HEADER = PROJECT_DOCUMENTS_INDEX_XML_PREFIX + b"project-id"
PROJECT_DOCUMENTS_INDEX_XML_ANONYMOUS_ID_HEADER = PROJECT_DOCUMENTS_INDEX_XML_PREFIX + b"anonymous-id"
PROJECT_DOCUMENTS_INDEX_XML_ROLE_ID_HEADER = PROJECT_DOCUMENTS_INDEX_XML_PREFIX + b"role-id"
PROJECT_DOCUMENTS_INDEX_XML_GROUP_ID_HEADER = PROJECT_DOCUMENTS_INDEX_XML_PREFIX + b"group-id"
PROJECT_DOCUMENTS_INDEX_XML_COUNT_HEADER = PROJECT_DOCUMENTS_INDEX_XML_PREFIX + b"count"
PROJECT_DOCUMENTS_INDEX_XML_IDS_HEADER = PROJECT_DOCUMENTS_INDEX_XML_PREFIX + b"ids"
PROJECT_DOCUMENTS_INDEX_XML_DIGEST_HEADER = PROJECT_DOCUMENTS_INDEX_XML_PREFIX + b"digest"
DOCUMENT_DETAIL_XML_PATH = re.compile(rb"\A/documents/([1-9][0-9]{0,18})\.xml\Z")
DOCUMENT_DETAIL_XML_PREFIX = b"x-redmine-python-document-detail-xml-"
DOCUMENT_DETAIL_XML_PREFLIGHT_HEADER = DOCUMENT_DETAIL_XML_PREFIX + b"preflight"
DOCUMENT_DETAIL_XML_DOCUMENT_ID_HEADER = DOCUMENT_DETAIL_XML_PREFIX + b"document-id"
DOCUMENT_DETAIL_XML_PROJECT_ID_HEADER = DOCUMENT_DETAIL_XML_PREFIX + b"project-id"
DOCUMENT_DETAIL_XML_CATEGORY_ID_HEADER = DOCUMENT_DETAIL_XML_PREFIX + b"category-id"
DOCUMENT_DETAIL_XML_ADMIN_ID_HEADER = DOCUMENT_DETAIL_XML_PREFIX + b"admin-id"
DOCUMENT_DETAIL_XML_DIGEST_HEADER = DOCUMENT_DETAIL_XML_PREFIX + b"digest"
DOCUMENT_DETAIL_XML_APPROVAL_HEADERS = frozenset({
    DOCUMENT_DETAIL_XML_PREFLIGHT_HEADER, DOCUMENT_DETAIL_XML_DOCUMENT_ID_HEADER,
    DOCUMENT_DETAIL_XML_PROJECT_ID_HEADER, DOCUMENT_DETAIL_XML_CATEGORY_ID_HEADER,
    DOCUMENT_DETAIL_XML_ADMIN_ID_HEADER, DOCUMENT_DETAIL_XML_DIGEST_HEADER,
    b"cache-control", b"content-length", b"date", b"referrer-policy",
    b"x-content-type-options", b"x-download-options", b"x-frame-options",
    b"x-permitted-cross-domain-policies", b"x-request-id", b"x-runtime",
    b"x-xss-protection",
})
VERSION_DETAIL_XML_PATH = re.compile(rb"\A/versions/([1-9][0-9]{0,18})\.xml\Z")
VERSION_DETAIL_XML_PREFIX = b"x-redmine-python-version-detail-xml-"
VERSION_DETAIL_XML_PREFLIGHT_HEADER = VERSION_DETAIL_XML_PREFIX + b"preflight"
VERSION_DETAIL_XML_VERSION_ID_HEADER = VERSION_DETAIL_XML_PREFIX + b"version-id"
VERSION_DETAIL_XML_PROJECT_ID_HEADER = VERSION_DETAIL_XML_PREFIX + b"project-id"
VERSION_DETAIL_XML_ADMIN_ID_HEADER = VERSION_DETAIL_XML_PREFIX + b"admin-id"
VERSION_DETAIL_XML_DIGEST_HEADER = VERSION_DETAIL_XML_PREFIX + b"digest"
VERSION_DETAIL_XML_APPROVAL_HEADERS = frozenset({
    VERSION_DETAIL_XML_PREFLIGHT_HEADER, VERSION_DETAIL_XML_VERSION_ID_HEADER,
    VERSION_DETAIL_XML_PROJECT_ID_HEADER, VERSION_DETAIL_XML_ADMIN_ID_HEADER,
    VERSION_DETAIL_XML_DIGEST_HEADER,
    b"cache-control", b"content-length", b"date", b"referrer-policy",
    b"x-content-type-options", b"x-download-options", b"x-frame-options",
    b"x-permitted-cross-domain-policies", b"x-request-id", b"x-runtime",
    b"x-xss-protection",
})
ISSUE_RELATION_DETAIL_XML_PATH = re.compile(rb"\A/relations/([1-9][0-9]{0,18})\.xml\Z")
ISSUE_RELATION_DETAIL_XML_PREFIX = b"x-redmine-python-issue-relation-detail-xml-"
ISSUE_RELATION_DETAIL_XML_PREFLIGHT_HEADER = ISSUE_RELATION_DETAIL_XML_PREFIX + b"preflight"
ISSUE_RELATION_DETAIL_XML_RELATION_ID_HEADER = ISSUE_RELATION_DETAIL_XML_PREFIX + b"relation-id"
ISSUE_RELATION_DETAIL_XML_PROJECT_ID_HEADER = ISSUE_RELATION_DETAIL_XML_PREFIX + b"project-id"
ISSUE_RELATION_DETAIL_XML_ADMIN_ID_HEADER = ISSUE_RELATION_DETAIL_XML_PREFIX + b"admin-id"
ISSUE_RELATION_DETAIL_XML_DIGEST_HEADER = ISSUE_RELATION_DETAIL_XML_PREFIX + b"digest"
ISSUE_RELATION_DETAIL_XML_APPROVAL_HEADERS = frozenset({
    ISSUE_RELATION_DETAIL_XML_PREFLIGHT_HEADER, ISSUE_RELATION_DETAIL_XML_RELATION_ID_HEADER,
    ISSUE_RELATION_DETAIL_XML_PROJECT_ID_HEADER, ISSUE_RELATION_DETAIL_XML_ADMIN_ID_HEADER,
    ISSUE_RELATION_DETAIL_XML_DIGEST_HEADER,
    b"cache-control", b"content-length", b"date", b"referrer-policy",
    b"x-content-type-options", b"x-download-options", b"x-frame-options",
    b"x-permitted-cross-domain-policies", b"x-request-id", b"x-runtime",
    b"x-xss-protection",
})
ISSUE_RELATIONS_INDEX_XML_PATH = re.compile(rb"\A/issues/([1-9][0-9]{0,18})/relations\.xml\Z")
ISSUE_RELATIONS_INDEX_XML_PREFIX = b"x-redmine-python-issue-relations-index-xml-"
ISSUE_RELATIONS_INDEX_XML_PREFLIGHT_HEADER = ISSUE_RELATIONS_INDEX_XML_PREFIX + b"preflight"
ISSUE_RELATIONS_INDEX_XML_ISSUE_ID_HEADER = ISSUE_RELATIONS_INDEX_XML_PREFIX + b"issue-id"
ISSUE_RELATIONS_INDEX_XML_PROJECT_ID_HEADER = ISSUE_RELATIONS_INDEX_XML_PREFIX + b"project-id"
ISSUE_RELATIONS_INDEX_XML_ADMIN_ID_HEADER = ISSUE_RELATIONS_INDEX_XML_PREFIX + b"admin-id"
ISSUE_RELATIONS_INDEX_XML_TOKEN_ID_HEADER = ISSUE_RELATIONS_INDEX_XML_PREFIX + b"token-id"
ISSUE_RELATIONS_INDEX_XML_DIGEST_HEADER = ISSUE_RELATIONS_INDEX_XML_PREFIX + b"digest"
ISSUE_RELATIONS_INDEX_XML_APPROVAL_HEADERS = frozenset({
    ISSUE_RELATIONS_INDEX_XML_PREFLIGHT_HEADER, ISSUE_RELATIONS_INDEX_XML_ISSUE_ID_HEADER,
    ISSUE_RELATIONS_INDEX_XML_PROJECT_ID_HEADER, ISSUE_RELATIONS_INDEX_XML_ADMIN_ID_HEADER,
    ISSUE_RELATIONS_INDEX_XML_TOKEN_ID_HEADER, ISSUE_RELATIONS_INDEX_XML_DIGEST_HEADER,
    b"cache-control", b"content-length", b"date", b"referrer-policy",
    b"x-content-type-options", b"x-download-options", b"x-frame-options",
    b"x-permitted-cross-domain-policies", b"x-request-id", b"x-runtime",
    b"x-xss-protection",
})
ISSUE_CATEGORY_DETAIL_XML_PATH = re.compile(
    rb"\A/issue_categories/([1-9][0-9]{0,18})\.xml\Z"
)
ISSUE_CATEGORY_DETAIL_XML_PREFIX = b"x-redmine-python-issue-category-detail-xml-"
ISSUE_CATEGORY_DETAIL_XML_PREFLIGHT_HEADER = ISSUE_CATEGORY_DETAIL_XML_PREFIX + b"preflight"
ISSUE_CATEGORY_DETAIL_XML_CATEGORY_ID_HEADER = ISSUE_CATEGORY_DETAIL_XML_PREFIX + b"category-id"
ISSUE_CATEGORY_DETAIL_XML_PROJECT_ID_HEADER = ISSUE_CATEGORY_DETAIL_XML_PREFIX + b"project-id"
ISSUE_CATEGORY_DETAIL_XML_ANONYMOUS_ID_HEADER = ISSUE_CATEGORY_DETAIL_XML_PREFIX + b"anonymous-id"
ISSUE_CATEGORY_DETAIL_XML_DIGEST_HEADER = ISSUE_CATEGORY_DETAIL_XML_PREFIX + b"digest"
ISSUE_CATEGORY_DETAIL_XML_APPROVAL_HEADERS = frozenset({
    ISSUE_CATEGORY_DETAIL_XML_PREFLIGHT_HEADER,
    ISSUE_CATEGORY_DETAIL_XML_CATEGORY_ID_HEADER,
    ISSUE_CATEGORY_DETAIL_XML_PROJECT_ID_HEADER,
    ISSUE_CATEGORY_DETAIL_XML_ANONYMOUS_ID_HEADER,
    ISSUE_CATEGORY_DETAIL_XML_DIGEST_HEADER,
    b"cache-control", b"content-length", b"date", b"referrer-policy",
    b"x-content-type-options", b"x-download-options", b"x-frame-options",
    b"x-permitted-cross-domain-policies", b"x-request-id", b"x-runtime",
    b"x-xss-protection",
})
ISSUE_CATEGORIES_INDEX_XML_PATH = re.compile(
    rb"\A/projects/([1-9][0-9]{0,18})/issue_categories\.xml\Z"
)
ISSUE_CATEGORIES_INDEX_XML_PREFIX = b"x-redmine-python-issue-categories-index-xml-"
ISSUE_CATEGORIES_INDEX_XML_PREFLIGHT_HEADER = ISSUE_CATEGORIES_INDEX_XML_PREFIX + b"preflight"
ISSUE_CATEGORIES_INDEX_XML_PROJECT_ID_HEADER = ISSUE_CATEGORIES_INDEX_XML_PREFIX + b"project-id"
ISSUE_CATEGORIES_INDEX_XML_ANONYMOUS_ID_HEADER = ISSUE_CATEGORIES_INDEX_XML_PREFIX + b"anonymous-id"
ISSUE_CATEGORIES_INDEX_XML_DIGEST_HEADER = ISSUE_CATEGORIES_INDEX_XML_PREFIX + b"digest"
ISSUE_CATEGORIES_INDEX_XML_APPROVAL_HEADERS = frozenset({
    ISSUE_CATEGORIES_INDEX_XML_PREFLIGHT_HEADER,
    ISSUE_CATEGORIES_INDEX_XML_PROJECT_ID_HEADER,
    ISSUE_CATEGORIES_INDEX_XML_ANONYMOUS_ID_HEADER,
    ISSUE_CATEGORIES_INDEX_XML_DIGEST_HEADER,
    b"cache-control", b"content-length", b"date", b"referrer-policy",
    b"x-content-type-options", b"x-download-options", b"x-frame-options",
    b"x-permitted-cross-domain-policies", b"x-request-id", b"x-runtime",
    b"x-xss-protection",
})
PROJECT_DOCUMENTS_INDEX_XML_APPROVAL_HEADERS = frozenset({
    PROJECT_DOCUMENTS_INDEX_XML_PREFLIGHT_HEADER, PROJECT_DOCUMENTS_INDEX_XML_ID_HEADER,
    PROJECT_DOCUMENTS_INDEX_XML_ANONYMOUS_ID_HEADER,
    PROJECT_DOCUMENTS_INDEX_XML_ROLE_ID_HEADER, PROJECT_DOCUMENTS_INDEX_XML_GROUP_ID_HEADER,
    PROJECT_DOCUMENTS_INDEX_XML_COUNT_HEADER, PROJECT_DOCUMENTS_INDEX_XML_IDS_HEADER,
    PROJECT_DOCUMENTS_INDEX_XML_DIGEST_HEADER,
    b"cache-control", b"content-length", b"date", b"referrer-policy",
    b"x-content-type-options", b"x-download-options", b"x-frame-options",
    b"x-permitted-cross-domain-policies", b"x-request-id", b"x-runtime",
    b"x-xss-protection",
})
ISSUE_INDEX_JSON_PATH = b"/issues.json"
ISSUE_INDEX_PREFLIGHT_HEADER = b"x-redmine-python-issue-index-preflight"
ISSUE_INDEX_IDS_HEADER = b"x-redmine-python-issue-index-ids"
ISSUE_INDEX_COUNT_HEADER = b"x-redmine-python-issue-index-count"
ISSUE_INDEX_ANONYMOUS_ID_HEADER = b"x-redmine-python-issue-index-anonymous-id"
ISSUE_INDEX_ROLE_ID_HEADER = b"x-redmine-python-issue-index-role-id"
ISSUE_INDEX_DIGEST_HEADER = b"x-redmine-python-issue-index-digest"
PROJECT_ISSUE_INDEX_JSON_PATH = re.compile(
    rb"\A/projects/([a-z][a-z0-9_-]{0,49})/issues\.json\Z"
)
PROJECT_ISSUE_INDEX_PREFIX = b"x-redmine-python-project-issue-index-"
PROJECT_ISSUE_INDEX_PREFLIGHT_HEADER = PROJECT_ISSUE_INDEX_PREFIX + b"preflight"
PROJECT_ISSUE_INDEX_FIELDS = (
    b"preflight", b"project-id", b"project-identifier", b"ids", b"count",
    b"anonymous-id", b"role-id", b"digest",
)
TIME_ENTRY_INDEX_JSON_PATH = b"/time_entries.json"
TIME_ENTRY_INDEX_PREFLIGHT_HEADER = b"x-redmine-python-time-entry-index-preflight"
TIME_ENTRY_INDEX_IDS_HEADER = b"x-redmine-python-time-entry-index-ids"
TIME_ENTRY_INDEX_COUNT_HEADER = b"x-redmine-python-time-entry-index-count"
TIME_ENTRY_INDEX_ANONYMOUS_ID_HEADER = b"x-redmine-python-time-entry-index-anonymous-id"
TIME_ENTRY_INDEX_ROLE_ID_HEADER = b"x-redmine-python-time-entry-index-role-id"
TIME_ENTRY_INDEX_DIGEST_HEADER = b"x-redmine-python-time-entry-index-digest"
FILES_INDEX_JSON_PATH = re.compile(rb"\A/projects/([1-9][0-9]{0,18})/files\.json\Z")
FILES_INDEX_PREFIX = b"x-redmine-python-files-index-"
FILES_INDEX_PREFLIGHT_HEADER = FILES_INDEX_PREFIX + b"preflight"
FILES_INDEX_APPROVAL_FIELDS = (
    b"preflight", b"ids", b"count", b"project-id", b"anonymous-id",
    b"role-id", b"origin", b"digest",
)
ATTACHMENT_METADATA_JSON_PATH = re.compile(rb"\A/attachments/([1-9][0-9]{0,18})\.json\Z")
ATTACHMENT_METADATA_PREFIX = b"x-redmine-python-attachment-metadata-"
ATTACHMENT_METADATA_PREFLIGHT_HEADER = ATTACHMENT_METADATA_PREFIX + b"preflight"
ATTACHMENT_METADATA_APPROVAL_FIELDS = (
    b"preflight", b"attachment-id", b"project-id", b"anonymous-id",
    b"role-id", b"origin", b"digest",
)
NEWS_GLOBAL_INDEX_JSON_PATH = b"/news.json"
NEWS_GLOBAL_INDEX_HEADER_PREFIX = b"x-redmine-python-news-global-index-"
NEWS_GLOBAL_INDEX_PREFLIGHT_HEADER = NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"preflight"
NEWS_GLOBAL_INDEX_IDS_HEADER = NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"ids"
NEWS_GLOBAL_INDEX_COUNT_HEADER = NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"count"
NEWS_GLOBAL_INDEX_PROJECT_ID_HEADER = NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"project-id"
NEWS_GLOBAL_INDEX_ANONYMOUS_ID_HEADER = NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"anonymous-id"
NEWS_GLOBAL_INDEX_GROUP_ID_HEADER = NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"group-id"
NEWS_GLOBAL_INDEX_ROLE_ID_HEADER = NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"role-id"
NEWS_GLOBAL_INDEX_ROLE_DIGEST_HEADER = NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"role-digest"
NEWS_GLOBAL_INDEX_DIGEST_HEADER = NEWS_GLOBAL_INDEX_HEADER_PREFIX + b"digest"
EMPTY_SEARCH_JSON_PATH = b"/search.json"
EMPTY_SEARCH_PREFLIGHT_HEADER = b"x-redmine-python-empty-search-preflight"
USERS_DETAIL_JSON_PATH = re.compile(rb"\A/users/([1-9][0-9]{0,18})\.json\Z")
USERS_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-users-detail-preflight"
USERS_DETAIL_USER_ID_HEADER = b"x-redmine-python-users-detail-user-id"
USERS_DETAIL_ANONYMOUS_ID_HEADER = b"x-redmine-python-users-detail-anonymous-id"
USERS_DETAIL_DIGEST_HEADER = b"x-redmine-python-users-detail-digest"
MY_ACCOUNT_JSON_PATH = b"/my/account.json"
MY_ACCOUNT_PREFIX = b"x-redmine-python-my-account-"
MY_ACCOUNT_PREFLIGHT_HEADER = MY_ACCOUNT_PREFIX + b"preflight"
MY_ACCOUNT_USER_ID_HEADER = MY_ACCOUNT_PREFIX + b"user-id"
MY_ACCOUNT_DIGEST_HEADER = MY_ACCOUNT_PREFIX + b"digest"
WIKI_INDEX_XML_PATH = re.compile(
    rb"\A/projects/((?![0-9]+/)[a-z0-9_-]{1,100})/wiki/index\.xml\Z"
)
WIKI_INDEX_XML_PREFIX = b"x-redmine-python-wiki-index-xml-"
WIKI_INDEX_XML_PREFLIGHT_HEADER = WIKI_INDEX_XML_PREFIX + b"preflight"
WIKI_INDEX_XML_PROJECT_ID_HEADER = WIKI_INDEX_XML_PREFIX + b"project-id"
WIKI_INDEX_XML_WIKI_ID_HEADER = WIKI_INDEX_XML_PREFIX + b"wiki-id"
WIKI_INDEX_XML_IDS_HEADER = WIKI_INDEX_XML_PREFIX + b"ids"
WIKI_INDEX_XML_COUNT_HEADER = WIKI_INDEX_XML_PREFIX + b"count"
WIKI_INDEX_XML_DIGEST_HEADER = WIKI_INDEX_XML_PREFIX + b"digest"
WIKI_INDEX_XML_APPROVAL_HEADERS = frozenset({
    WIKI_INDEX_XML_PREFLIGHT_HEADER, WIKI_INDEX_XML_PROJECT_ID_HEADER,
    WIKI_INDEX_XML_WIKI_ID_HEADER, WIKI_INDEX_XML_IDS_HEADER,
    WIKI_INDEX_XML_COUNT_HEADER, WIKI_INDEX_XML_DIGEST_HEADER,
    b"cache-control", b"content-length", b"content-type",
    b"date", b"server", b"x-request-id", b"x-runtime",
    b"x-frame-options", b"x-content-type-options", b"x-download-options",
    b"x-permitted-cross-domain-policies", b"x-xss-protection",
    b"referrer-policy",
})
WIKI_INDEX_JSON_PATH = re.compile(
    rb"\A/projects/((?![0-9]+/)[a-z0-9_-]{1,100})/wiki/index\.json\Z"
)
WIKI_INDEX_PREFLIGHT_HEADER = b"x-redmine-python-wiki-index-preflight"
WIKI_INDEX_PROJECT_ID_HEADER = b"x-redmine-python-wiki-index-project-id"
WIKI_INDEX_WIKI_ID_HEADER = b"x-redmine-python-wiki-index-wiki-id"
WIKI_INDEX_IDS_HEADER = b"x-redmine-python-wiki-index-ids"
WIKI_INDEX_COUNT_HEADER = b"x-redmine-python-wiki-index-count"
WIKI_INDEX_DIGEST_HEADER = b"x-redmine-python-wiki-index-digest"
WIKI_PRIVATE_INDEX_PREFLIGHT_HEADER = b"x-redmine-python-wiki-private-index-preflight"
WIKI_PRIVATE_INDEX_ADMIN_ID_HEADER = b"x-redmine-python-wiki-private-index-admin-id"
WIKI_PRIVATE_INDEX_PROJECT_ID_HEADER = b"x-redmine-python-wiki-private-index-project-id"
WIKI_PRIVATE_INDEX_WIKI_ID_HEADER = b"x-redmine-python-wiki-private-index-wiki-id"
WIKI_PRIVATE_INDEX_IDS_HEADER = b"x-redmine-python-wiki-private-index-ids"
WIKI_PRIVATE_INDEX_COUNT_HEADER = b"x-redmine-python-wiki-private-index-count"
WIKI_PRIVATE_INDEX_DIGEST_HEADER = b"x-redmine-python-wiki-private-index-digest"
WIKI_DETAIL_JSON_PATH = re.compile(
    rb"\A/projects/((?![0-9]+/)[a-z0-9_-]{1,100})/wiki/([A-Z][A-Za-z0-9_-]{0,99})\.json\Z"
)
WIKI_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-wiki-detail-preflight"
WIKI_DETAIL_PROJECT_ID_HEADER = b"x-redmine-python-wiki-detail-project-id"
WIKI_DETAIL_WIKI_ID_HEADER = b"x-redmine-python-wiki-detail-wiki-id"
WIKI_DETAIL_PAGE_ID_HEADER = b"x-redmine-python-wiki-detail-page-id"
WIKI_DETAIL_CONTENT_ID_HEADER = b"x-redmine-python-wiki-detail-content-id"
WIKI_DETAIL_AUTHOR_ID_HEADER = b"x-redmine-python-wiki-detail-author-id"
WIKI_DETAIL_DIGEST_HEADER = b"x-redmine-python-wiki-detail-digest"
WIKI_REVISION_JSON_PATH = re.compile(
    rb"\A/projects/((?![0-9]+/)[a-z0-9_-]{1,100})/wiki/([A-Z][A-Za-z0-9_-]{0,99})/([1-9][0-9]{0,18})\.json\Z"
)
WIKI_REVISION_PREFLIGHT_HEADER = b"x-redmine-python-wiki-revision-preflight"
WIKI_REVISION_PROJECT_ID_HEADER = b"x-redmine-python-wiki-revision-project-id"
WIKI_REVISION_WIKI_ID_HEADER = b"x-redmine-python-wiki-revision-wiki-id"
WIKI_REVISION_PAGE_ID_HEADER = b"x-redmine-python-wiki-revision-page-id"
WIKI_REVISION_CONTENT_ID_HEADER = b"x-redmine-python-wiki-revision-content-id"
WIKI_REVISION_ROW_ID_HEADER = b"x-redmine-python-wiki-revision-row-id"
WIKI_REVISION_VERSION_HEADER = b"x-redmine-python-wiki-revision-version"
WIKI_REVISION_AUTHOR_ID_HEADER = b"x-redmine-python-wiki-revision-author-id"
WIKI_REVISION_DIGEST_HEADER = b"x-redmine-python-wiki-revision-digest"
GROUPS_JSON_PATH = b"/groups.json"
GROUPS_PREFLIGHT_HEADER = b"x-redmine-python-groups-preflight"
GROUP_DETAIL_JSON_PATH = re.compile(rb"\A/groups/([1-9][0-9]{0,18})\.json\Z")
GROUP_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-group-detail-preflight"
DOCUMENTS_JSON_PATH = re.compile(
    rb"\A/projects/([1-9][0-9]{0,18})/documents\.json\Z"
)
DOCUMENTS_PREFLIGHT_HEADER = b"x-redmine-python-documents-preflight"
DOCUMENT_DETAIL_JSON_PATH = re.compile(rb"\A/documents/([1-9][0-9]{0,18})\.json\Z")
DOCUMENT_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-document-detail-preflight"
DOCUMENT_DETAIL_DOCUMENT_ID_HEADER = b"x-redmine-python-document-detail-document-id"
DOCUMENT_DETAIL_PROJECT_ID_HEADER = b"x-redmine-python-document-detail-project-id"
DOCUMENT_DETAIL_CATEGORY_ID_HEADER = b"x-redmine-python-document-detail-category-id"
DOCUMENT_DETAIL_ADMIN_ID_HEADER = b"x-redmine-python-document-detail-admin-id"
DOCUMENT_DETAIL_DIGEST_HEADER = b"x-redmine-python-document-detail-digest"
NEWS_DETAIL_JSON_PATH = re.compile(rb"\A/news/([1-9][0-9]{0,18})\.json\Z")
NEWS_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-news-detail-preflight"
NEWS_DETAIL_PROJECT_ID_HEADER = b"x-redmine-python-news-detail-project-id"
NEWS_DETAIL_AUTHOR_ID_HEADER = b"x-redmine-python-news-detail-author-id"
NEWS_INDEX_JSON_PATH = re.compile(rb"\A/projects/([1-9][0-9]{0,18})/news\.json\Z")
NEWS_INDEX_PREFLIGHT_HEADER = b"x-redmine-python-news-index-preflight"
NEWS_INDEX_PROJECT_ID_HEADER = b"x-redmine-python-news-index-project-id"
NEWS_INDEX_ANONYMOUS_ID_HEADER = b"x-redmine-python-news-index-anonymous-id"
NEWS_INDEX_GROUP_ID_HEADER = b"x-redmine-python-news-index-group-id"
NEWS_INDEX_ROLE_ID_HEADER = b"x-redmine-python-news-index-role-id"
NEWS_INDEX_ROLE_DIGEST_HEADER = b"x-redmine-python-news-index-role-digest"
ISSUE_RELATIONS_JSON_PATH = re.compile(rb"\A/issues/([1-9][0-9]{0,18})/relations\.json\Z")
ISSUE_RELATIONS_PREFLIGHT_HEADER = b"x-redmine-python-issue-relations-preflight"
ISSUE_RELATIONS_ISSUE_ID_HEADER = b"x-redmine-python-issue-relations-issue-id"
ISSUE_RELATIONS_PROJECT_ID_HEADER = b"x-redmine-python-issue-relations-project-id"
ISSUE_RELATIONS_ADMIN_ID_HEADER = b"x-redmine-python-issue-relations-admin-id"
ISSUE_RELATION_DETAIL_JSON_PATH = re.compile(rb"\A/relations/([1-9][0-9]{0,18})\.json\Z")
ISSUE_RELATION_DETAIL_PREFLIGHT_HEADER = b"x-redmine-python-issue-relation-detail-preflight"
ISSUE_RELATION_DETAIL_RELATION_ID_HEADER = b"x-redmine-python-issue-relation-detail-relation-id"
ISSUE_RELATION_DETAIL_FROM_ID_HEADER = b"x-redmine-python-issue-relation-detail-from-id"
ISSUE_RELATION_DETAIL_TO_ID_HEADER = b"x-redmine-python-issue-relation-detail-to-id"
ISSUE_RELATION_DETAIL_PROJECT_ID_HEADER = b"x-redmine-python-issue-relation-detail-project-id"
ISSUE_RELATION_DETAIL_ADMIN_ID_HEADER = b"x-redmine-python-issue-relation-detail-admin-id"
OWNER_PREFLIGHT_HEADERS = {
    PROJECT_PREFLIGHT_HEADER,
    PROJECT_VERSION_DIGEST_HEADER,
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
    ISSUE_STATUS_PREFLIGHT_HEADER,
    TRACKERS_PREFLIGHT_HEADER,
    ISSUE_PRIORITIES_PREFLIGHT_HEADER,
    TIME_ENTRY_ACTIVITIES_PREFLIGHT_HEADER,
    TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER,
    TIME_ENTRY_ACTIVITIES_JSON_ANONYMOUS_ID_HEADER,
    TIME_ENTRY_ACTIVITIES_JSON_COUNT_HEADER,
    TIME_ENTRY_ACTIVITIES_JSON_DIGEST_HEADER,
    DOCUMENT_CATEGORIES_PREFLIGHT_HEADER,
    DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER,
    DOCUMENT_CATEGORIES_JSON_ANONYMOUS_ID_HEADER,
    DOCUMENT_CATEGORIES_JSON_COUNT_HEADER,
    DOCUMENT_CATEGORIES_JSON_DIGEST_HEADER,
    DOCUMENT_CATEGORIES_XML_PREFLIGHT_HEADER,
    DOCUMENT_CATEGORIES_XML_ANONYMOUS_ID_HEADER,
    DOCUMENT_CATEGORIES_XML_COUNT_HEADER,
    DOCUMENT_CATEGORIES_XML_DIGEST_HEADER,
    TIME_ENTRY_ACTIVITIES_XML_PREFLIGHT_HEADER,
    TIME_ENTRY_ACTIVITIES_XML_ANONYMOUS_ID_HEADER,
    TIME_ENTRY_ACTIVITIES_XML_COUNT_HEADER,
    TIME_ENTRY_ACTIVITIES_XML_DIGEST_HEADER,
    ISSUE_CATEGORIES_PREFLIGHT_HEADER,
    ISSUE_CATEGORY_DETAIL_PREFLIGHT_HEADER,
    ISSUE_CATEGORY_DETAIL_CATEGORY_ID_HEADER,
    ISSUE_CATEGORY_DETAIL_PROJECT_ID_HEADER,
    ISSUE_CATEGORY_DETAIL_ADMIN_ID_HEADER,
    ISSUE_CATEGORY_DETAIL_CATEGORY_DIGEST_HEADER,
    ISSUE_CATEGORY_DETAIL_PROJECT_DIGEST_HEADER,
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
    MEMBERSHIPS_INDEX_PREFLIGHT_HEADER,
    MEMBERSHIPS_INDEX_PROJECT_ID_HEADER,
    MEMBERSHIPS_INDEX_ADMIN_ID_HEADER,
    MEMBERSHIPS_INDEX_DIGEST_HEADER,
    QUERIES_INDEX_PREFLIGHT_HEADER,
    QUERIES_INDEX_ANONYMOUS_ID_HEADER,
    QUERIES_INDEX_COUNT_HEADER,
    QUERIES_INDEX_DIGEST_HEADER,
    QUERIES_XML_PREFLIGHT_HEADER,
    QUERIES_XML_ANONYMOUS_ID_HEADER,
    QUERIES_XML_COUNT_HEADER,
    QUERIES_XML_DIGEST_HEADER,
    ISSUE_INDEX_PREFLIGHT_HEADER,
    ISSUE_INDEX_IDS_HEADER,
    ISSUE_INDEX_COUNT_HEADER,
    ISSUE_INDEX_ANONYMOUS_ID_HEADER,
    ISSUE_INDEX_ROLE_ID_HEADER,
    ISSUE_INDEX_DIGEST_HEADER,
    *(PROJECT_ISSUE_INDEX_PREFIX + field for field in PROJECT_ISSUE_INDEX_FIELDS),
    TIME_ENTRY_INDEX_PREFLIGHT_HEADER,
    TIME_ENTRY_INDEX_IDS_HEADER,
    TIME_ENTRY_INDEX_COUNT_HEADER,
    TIME_ENTRY_INDEX_ANONYMOUS_ID_HEADER,
    TIME_ENTRY_INDEX_ROLE_ID_HEADER,
    TIME_ENTRY_INDEX_DIGEST_HEADER,
    *(FILES_INDEX_PREFIX + field for field in FILES_INDEX_APPROVAL_FIELDS),
    *(ATTACHMENT_METADATA_PREFIX + field for field in ATTACHMENT_METADATA_APPROVAL_FIELDS),
    NEWS_GLOBAL_INDEX_PREFLIGHT_HEADER,
    NEWS_GLOBAL_INDEX_IDS_HEADER,
    NEWS_GLOBAL_INDEX_COUNT_HEADER,
    NEWS_GLOBAL_INDEX_PROJECT_ID_HEADER,
    NEWS_GLOBAL_INDEX_ANONYMOUS_ID_HEADER,
    NEWS_GLOBAL_INDEX_GROUP_ID_HEADER,
    NEWS_GLOBAL_INDEX_ROLE_ID_HEADER,
    NEWS_GLOBAL_INDEX_ROLE_DIGEST_HEADER,
    NEWS_GLOBAL_INDEX_DIGEST_HEADER,
    EMPTY_SEARCH_PREFLIGHT_HEADER,
    USERS_DETAIL_PREFLIGHT_HEADER,
    MY_ACCOUNT_PREFLIGHT_HEADER,
    MY_ACCOUNT_USER_ID_HEADER,
    MY_ACCOUNT_DIGEST_HEADER,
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
    USERS_DETAIL_USER_ID_HEADER,
    USERS_DETAIL_ANONYMOUS_ID_HEADER,
    USERS_DETAIL_DIGEST_HEADER,
    GROUPS_PREFLIGHT_HEADER,
    GROUP_DETAIL_PREFLIGHT_HEADER,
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
}
OWNER_TOKEN = re.compile(rb"\A[A-Za-z0-9_-]{32,128}\Z")
OWNER_APPROVED_ID = re.compile(rb"\A[1-9][0-9]{0,18}\Z")
OWNER_APPROVED_DIGEST = re.compile(rb"\A[0-9a-f]{64}\Z")
OWNER_UNSUPPORTED_REQUEST_HEADERS = {
    b"if-match",
    b"if-none-match",
    b"if-modified-since",
    b"if-unmodified-since",
    b"if-range",
    b"range",
}
OWNER_REPLACED_HEADERS = {
    b"content-length",
    b"content-type",
    b"content-encoding",
    b"content-range",
    b"content-disposition",
    b"content-md5",
    b"digest",
    b"accept-ranges",
    b"etag",
    b"last-modified",
    b"expires",
    b"age",
    b"cache-control",
    b"surrogate-control",
    b"surrogate-key",
}
HOP_HEADERS = {
    b"connection",
    b"proxy-connection",
    b"keep-alive",
    b"te",
    b"trailer",
    b"transfer-encoding",
    b"upgrade",
    b"proxy-authenticate",
    b"proxy-authorization",
}
FRAMING_HEADERS = {b"host", b"content-length", b"transfer-encoding", b"expect"}
WEBSOCKET_HANDSHAKE_HEADERS = {
    b"host",
    b"origin",
    b"sec-websocket-key",
    b"sec-websocket-version",
    b"sec-websocket-protocol",
    b"sec-websocket-extensions",
    b"sec-websocket-accept",
}
MAX_HEADERS = 128
MAX_HEADER_VALUE = 16 * 1024
MAX_HEADER_TOTAL = 64 * 1024
FALLBACK_DATE_FIELD_BYTES = len(b"date") + len(b"Sun, 06 Nov 1994 08:49:37 GMT")
MAX_TARGET_BYTES = 16 * 1024
SOCKET_WAIT_SECONDS = 5
SCALAR_READ_SECONDS = 0.2
SCALAR_MIN_READ_SECONDS = 0.01
SCALAR_SEND_RESERVE_SECONDS = 0.1


def valid_public_host(value: str) -> bool:
    if not PUBLIC_HOST.fullmatch(value) or len(value) > 259:
        return False
    hostname, separator, port = value.rpartition(":")
    if not separator:
        hostname = value
    elif not 1 <= int(port) <= 65535:
        return False
    labels = hostname.split(".")
    return bool(labels) and all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.IGNORECASE)
        for label in labels
    )


class ProxyClientError(Exception):
    def __init__(self, status: int) -> None:
        self.status = status


class ProxyUpstreamError(Exception):
    pass


@dataclass(frozen=True)
class JSONCandidate:
    kind: str
    max_bytes: int
    render: Callable[[bytes], bytes]


@dataclass(frozen=True)
class OwnedJSONRoute:
    kind: str
    marker: bytes
    token: bytes
    database: Path
    render: Callable[[Path], bytes]


@dataclass(frozen=True)
class NewsGlobalIndexApproval:
    ids: tuple[int, ...]
    count: int
    project_id: int
    anonymous_id: int
    group_id: int
    role_id: int
    role_digest: str
    digest: str


def _news_global_index_approval(response: httpx.Response) -> NewsGlobalIndexApproval | None:
    if response.status_code != 204:
        return None
    headers = [(name.lower(), value) for name, value in response.headers.raw]
    expected = {
        NEWS_GLOBAL_INDEX_PREFLIGHT_HEADER, NEWS_GLOBAL_INDEX_IDS_HEADER,
        NEWS_GLOBAL_INDEX_COUNT_HEADER, NEWS_GLOBAL_INDEX_PROJECT_ID_HEADER,
        NEWS_GLOBAL_INDEX_ANONYMOUS_ID_HEADER, NEWS_GLOBAL_INDEX_GROUP_ID_HEADER,
        NEWS_GLOBAL_INDEX_ROLE_ID_HEADER, NEWS_GLOBAL_INDEX_ROLE_DIGEST_HEADER,
        NEWS_GLOBAL_INDEX_DIGEST_HEADER,
    }
    if any(name.startswith(NEWS_GLOBAL_INDEX_HEADER_PREFIX) and name not in expected
           for name, _ in headers):
        return None

    def one(name: bytes) -> bytes | None:
        values = [value for header, value in headers if header == name]
        return values[0] if len(values) == 1 else None

    if (
        one(NEWS_GLOBAL_INDEX_PREFLIGHT_HEADER) != b"approved"
        or one(b"cache-control") != b"private, no-store"
        or [value for name, value in headers if name == b"content-length"] not in ([], [b"0"])
        or any(name in {
            b"etag", b"last-modified", b"expires", b"pragma", b"set-cookie",
            b"transfer-encoding", b"content-range", b"content-encoding",
            b"content-type", b"content-disposition", b"content-md5", b"digest",
            b"age", b"surrogate-control", b"surrogate-key",
        } for name, _ in headers)
    ):
        return None
    ids_value = one(NEWS_GLOBAL_INDEX_IDS_HEADER)
    count_value = one(NEWS_GLOBAL_INDEX_COUNT_HEADER)
    project_value = one(NEWS_GLOBAL_INDEX_PROJECT_ID_HEADER)
    id_values = [one(name) for name in (
        NEWS_GLOBAL_INDEX_ANONYMOUS_ID_HEADER, NEWS_GLOBAL_INDEX_GROUP_ID_HEADER,
        NEWS_GLOBAL_INDEX_ROLE_ID_HEADER,
    )]
    role_digest = one(NEWS_GLOBAL_INDEX_ROLE_DIGEST_HEADER)
    digest = one(NEWS_GLOBAL_INDEX_DIGEST_HEADER)
    if (
        ids_value is None or len(ids_value) > 499
        or re.fullmatch(rb"(?:[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18}){0,24})?", ids_value) is None
        or count_value is None or re.fullmatch(rb"(?:0|[1-9]|1[0-9]|2[0-5])", count_value) is None
        or project_value is None or re.fullmatch(rb"(?:0|[1-9][0-9]{0,18})", project_value) is None
        or any(value is None or OWNER_APPROVED_ID.fullmatch(value) is None for value in id_values)
        or role_digest is None or OWNER_APPROVED_DIGEST.fullmatch(role_digest) is None
        or digest is None or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
    ):
        return None
    ids = tuple(int(value) for value in ids_value.split(b",") if value)
    count = int(count_value)
    project_id = int(project_value)
    if (
        count != len(ids) or len(set(ids)) != len(ids)
        or any(value > 2**63 - 1 for value in (*ids, project_id, *(int(value) for value in id_values)))
        or (count == 0) != (project_id == 0)
    ):
        return None
    return NewsGlobalIndexApproval(
        ids, count, project_id, *(int(value) for value in id_values),
        role_digest.decode("ascii"), digest.decode("ascii"),
    )


@dataclass(frozen=True)
class ProxyLimits:
    header_count: int = MAX_HEADERS
    header_value_bytes: int = MAX_HEADER_VALUE
    header_total_bytes: int = MAX_HEADER_TOTAL
    target_bytes: int = MAX_TARGET_BYTES
    request_bytes: int = 2 * 1024 * 1024 * 1024
    response_bytes: int = 2 * 1024 * 1024 * 1024
    websocket_message_bytes: int = 1024 * 1024
    http_connections: int = 32
    websocket_connections: int = 64
    request_seconds: int = 300
    response_seconds: int = 600

    def __post_init__(self) -> None:
        bounds = {
            "header_count": 1024,
            "header_value_bytes": 128 * 1024,
            "header_total_bytes": 1024 * 1024,
            "target_bytes": 256 * 1024,
            "request_bytes": 8 * 1024 * 1024 * 1024,
            "response_bytes": 8 * 1024 * 1024 * 1024,
            "websocket_message_bytes": 64 * 1024 * 1024,
            "http_connections": 256,
            "websocket_connections": 1024,
            "request_seconds": 3600,
            "response_seconds": 7200,
        }
        minimums = {
            "header_count": 3,
            "header_value_bytes": 29,
            "header_total_bytes": 69,
        }
        for name, ceiling in bounds.items():
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not minimums.get(name, 1) <= value <= ceiling
            ):
                raise ValueError(f"Invalid Python front controller limit: {name}")

    @classmethod
    def from_environment(cls) -> ProxyLimits:
        defaults = cls()
        values = {}
        for name in cls.__dataclass_fields__:
            setting = f"REDMINE_PYTHON_FRONT_{name.upper()}"
            raw = os.environ.get(setting)
            if raw is None:
                values[name] = getattr(defaults, name)
            elif raw.isascii() and raw.isdecimal() and len(raw) <= 12:
                values[name] = int(raw)
            else:
                raise ValueError(f"Invalid Python front controller limit: {name}")
        return cls(**values)


class PythonFrontController:
    def __init__(
        self,
        *,
        puma_socket: Path,
        http_puma_child: subprocess.Popen | None = None,
        public_host: str,
        limits: ProxyLimits | None = None,
        git_gateway: GitHostIngressGateway | None = None,
        project_database: Path | None = None,
        project_owner_mode: bool = False,
        project_owner_token: bytes | None = None,
        projects_index_database: Path | None = None,
        projects_index_owner_mode: bool = False,
        projects_index_owner_token: bytes | None = None,
        custom_fields_index_database: Path | None = None,
        custom_fields_index_owner_mode: bool = False,
        custom_fields_index_owner_token: bytes | None = None,
        users_index_database: Path | None = None,
        users_index_owner_mode: bool = False,
        users_index_owner_token: bytes | None = None,
        issue_database: Path | None = None,
        issue_detail_database: Path | None = None,
        issue_detail_owner_mode: bool = False,
        issue_detail_owner_token: bytes | None = None,
        issue_index_database: Path | None = None,
        issue_index_owner_mode: bool = False,
        issue_index_owner_token: bytes | None = None,
        project_issue_index_database: Path | None = None,
        project_issue_index_owner_mode: bool = False,
        project_issue_index_owner_token: bytes | None = None,
        time_entry_index_database: Path | None = None,
        time_entry_index_owner_mode: bool = False,
        time_entry_index_owner_token: bytes | None = None,
        files_index_database: Path | None = None,
        files_index_owner_mode: bool = False,
        files_index_owner_token: bytes | None = None,
        attachment_metadata_database: Path | None = None,
        attachment_metadata_owner_mode: bool = False,
        attachment_metadata_owner_token: bytes | None = None,
        news_global_index_database: Path | None = None,
        news_global_index_owner_mode: bool = False,
        news_global_index_owner_token: bytes | None = None,
        issue_status_database: Path | None = None,
        issue_status_owner_mode: bool = False,
        issue_status_owner_token: bytes | None = None,
        issue_status_xml_database: Path | None = None,
        issue_status_xml_owner_mode: bool = False,
        issue_status_xml_owner_token: bytes | None = None,
        tracker_xml_database: Path | None = None,
        tracker_xml_owner_mode: bool = False,
        tracker_xml_owner_token: bytes | None = None,
        roles_xml_database: Path | None = None,
        roles_xml_owner_mode: bool = False,
        roles_xml_owner_token: bytes | None = None,
        role_detail_xml_database: Path | None = None,
        role_detail_xml_owner_mode: bool = False,
        role_detail_xml_owner_token: bytes | None = None,
        trackers_database: Path | None = None,
        trackers_owner_mode: bool = False,
        trackers_owner_token: bytes | None = None,
        issue_priorities_database: Path | None = None,
        issue_priorities_owner_mode: bool = False,
        issue_priorities_owner_token: bytes | None = None,
        issue_priorities_xml_database: Path | None = None,
        issue_priorities_xml_owner_mode: bool = False,
        issue_priorities_xml_owner_token: bytes | None = None,
        document_categories_xml_database: Path | None = None,
        document_categories_xml_owner_mode: bool = False,
        document_categories_xml_owner_token: bytes | None = None,
        time_entry_activities_xml_database: Path | None = None,
        time_entry_activities_xml_owner_mode: bool = False,
        time_entry_activities_xml_owner_token: bytes | None = None,
        time_entry_activities_database: Path | None = None,
        time_entry_activities_owner_mode: bool = False,
        time_entry_activities_owner_token: bytes | None = None,
        document_categories_database: Path | None = None,
        document_categories_owner_mode: bool = False,
        document_categories_owner_token: bytes | None = None,
        issue_categories_database: Path | None = None,
        issue_categories_owner_mode: bool = False,
        issue_categories_owner_token: bytes | None = None,
        issue_category_detail_database: Path | None = None,
        issue_category_detail_owner_mode: bool = False,
        issue_category_detail_owner_token: bytes | None = None,
        roles_database: Path | None = None,
        roles_owner_mode: bool = False,
        roles_owner_token: bytes | None = None,
        role_detail_database: Path | None = None,
        role_detail_owner_mode: bool = False,
        role_detail_owner_token: bytes | None = None,
        versions_database: Path | None = None,
        versions_owner_mode: bool = False,
        versions_owner_token: bytes | None = None,
        version_detail_database: Path | None = None,
        version_detail_owner_mode: bool = False,
        version_detail_owner_token: bytes | None = None,
        time_entry_detail_database: Path | None = None,
        time_entry_detail_owner_mode: bool = False,
        time_entry_detail_owner_token: bytes | None = None,
        membership_detail_database: Path | None = None,
        membership_detail_owner_mode: bool = False,
        membership_detail_owner_token: bytes | None = None,
        memberships_index_database: Path | None = None,
        memberships_index_owner_mode: bool = False,
        memberships_index_owner_token: bytes | None = None,
        queries_index_database: Path | None = None,
        queries_index_owner_mode: bool = False,
        queries_index_owner_token: bytes | None = None,
        queries_xml_database: Path | None = None,
        queries_xml_owner_mode: bool = False,
        queries_xml_owner_token: bytes | None = None,
        projects_xml_database: Path | None = None,
        projects_xml_owner_mode: bool = False,
        projects_xml_owner_token: bytes | None = None,
        project_detail_xml_database: Path | None = None,
        project_detail_xml_owner_mode: bool = False,
        project_detail_xml_owner_token: bytes | None = None,
        project_detail_xml_public_host: str | None = None,
        news_detail_xml_database: Path | None = None,
        news_detail_xml_owner_mode: bool = False,
        news_detail_xml_owner_token: bytes | None = None,
        news_detail_xml_public_host: str | None = None,
        project_news_index_xml_database: Path | None = None,
        project_news_index_xml_owner_mode: bool = False,
        project_news_index_xml_owner_token: bytes | None = None,
        project_news_index_xml_public_host: str | None = None,
        news_global_index_xml_database: Path | None = None,
        news_global_index_xml_owner_mode: bool = False,
        news_global_index_xml_owner_token: bytes | None = None,
        news_global_index_xml_public_host: str | None = None,
        project_versions_index_xml_database: Path | None = None,
        project_versions_index_xml_owner_mode: bool = False,
        project_versions_index_xml_owner_token: bytes | None = None,
        project_versions_index_xml_public_host: str | None = None,
        project_files_index_xml_database: Path | None = None,
        project_files_index_xml_owner_mode: bool = False,
        project_files_index_xml_owner_token: bytes | None = None,
        project_files_index_xml_public_host: str | None = None,
        project_documents_index_xml_database: Path | None = None,
        project_documents_index_xml_owner_mode: bool = False,
        project_documents_index_xml_owner_token: bytes | None = None,
        project_documents_index_xml_public_host: str | None = None,
        document_detail_xml_database: Path | None = None,
        document_detail_xml_owner_mode: bool = False,
        document_detail_xml_owner_token: bytes | None = None,
        document_detail_xml_public_host: str | None = None,
        version_detail_xml_database: Path | None = None,
        version_detail_xml_owner_mode: bool = False,
        version_detail_xml_owner_token: bytes | None = None,
        version_detail_xml_public_host: str | None = None,
        issue_relation_detail_xml_database: Path | None = None,
        issue_relation_detail_xml_owner_mode: bool = False,
        issue_relation_detail_xml_owner_token: bytes | None = None,
        issue_relation_detail_xml_public_host: str | None = None,
        issue_relations_index_xml_database: Path | None = None,
        issue_relations_index_xml_owner_mode: bool = False,
        issue_relations_index_xml_owner_token: bytes | None = None,
        issue_relations_index_xml_public_host: str | None = None,
        issue_category_detail_xml_database: Path | None = None,
        issue_category_detail_xml_owner_mode: bool = False,
        issue_category_detail_xml_owner_token: bytes | None = None,
        issue_category_detail_xml_public_host: str | None = None,
        issue_categories_index_xml_database: Path | None = None,
        issue_categories_index_xml_owner_mode: bool = False,
        issue_categories_index_xml_owner_token: bytes | None = None,
        issue_categories_index_xml_public_host: str | None = None,
        empty_search_database: Path | None = None,
        empty_search_owner_mode: bool = False,
        empty_search_owner_token: bytes | None = None,
        users_detail_database: Path | None = None,
        users_detail_owner_mode: bool = False,
        users_detail_owner_token: bytes | None = None,
        my_account_database: Path | None = None,
        my_account_owner_mode: bool = False,
        my_account_owner_token: bytes | None = None,
        wiki_index_xml_database: Path | None = None,
        wiki_index_xml_owner_mode: bool = False,
        wiki_index_xml_owner_token: bytes | None = None,
        wiki_index_xml_public_host: str | None = None,
        wiki_index_database: Path | None = None,
        wiki_index_owner_mode: bool = False,
        wiki_index_owner_token: bytes | None = None,
        wiki_private_index_database: Path | None = None,
        wiki_private_index_owner_mode: bool = False,
        wiki_private_index_owner_token: bytes | None = None,
        wiki_detail_database: Path | None = None,
        wiki_detail_owner_mode: bool = False,
        wiki_detail_owner_token: bytes | None = None,
        wiki_revision_database: Path | None = None,
        wiki_revision_owner_mode: bool = False,
        wiki_revision_owner_token: bytes | None = None,
        groups_database: Path | None = None,
        groups_owner_mode: bool = False,
        groups_owner_token: bytes | None = None,
        group_detail_database: Path | None = None,
        group_detail_owner_mode: bool = False,
        group_detail_owner_token: bytes | None = None,
        documents_database: Path | None = None,
        documents_owner_mode: bool = False,
        documents_owner_token: bytes | None = None,
        document_detail_database: Path | None = None,
        document_detail_owner_mode: bool = False,
        document_detail_owner_token: bytes | None = None,
        news_detail_database: Path | None = None,
        news_detail_owner_mode: bool = False,
        news_detail_owner_token: bytes | None = None,
        news_index_database: Path | None = None,
        news_index_owner_mode: bool = False,
        news_index_owner_token: bytes | None = None,
        issue_relations_database: Path | None = None,
        issue_relations_owner_mode: bool = False,
        issue_relations_owner_token: bytes | None = None,
        issue_relation_detail_database: Path | None = None,
        issue_relation_detail_owner_mode: bool = False,
        issue_relation_detail_owner_token: bytes | None = None,
    ) -> None:
        if not puma_socket.is_absolute():
            raise ValueError("Puma socket path must be absolute")
        if not valid_public_host(public_host):
            raise ValueError("Public host is invalid")
        if project_database is not None and not project_database.is_absolute():
            raise ValueError("Project SQLite database path must be absolute")
        if projects_index_database is not None and not projects_index_database.is_absolute():
            raise ValueError("Projects index SQLite database path must be absolute")
        if type(project_owner_mode) is not bool:
            raise ValueError("Project owner mode is invalid")
        if project_owner_mode and (
            project_database is None
            or not isinstance(project_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(project_owner_token)
        ):
            raise ValueError("Project owner configuration is invalid")
        if project_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Project owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Project owner process timezone must be UTC")
        if type(projects_index_owner_mode) is not bool:
            raise ValueError("Projects index owner mode is invalid")
        if projects_index_owner_mode and (
            projects_index_database is None
            or not isinstance(projects_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(projects_index_owner_token)
        ):
            raise ValueError("Projects index owner configuration is invalid")
        if projects_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Projects index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Projects index owner process timezone must be UTC")
        if custom_fields_index_database is not None and not custom_fields_index_database.is_absolute():
            raise ValueError("Custom fields index SQLite database path must be absolute")
        if type(custom_fields_index_owner_mode) is not bool:
            raise ValueError("Custom fields index owner mode is invalid")
        if custom_fields_index_owner_mode and (
            custom_fields_index_database is None
            or not isinstance(custom_fields_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(custom_fields_index_owner_token)
        ):
            raise ValueError("Custom fields index owner configuration is invalid")
        if custom_fields_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Custom fields index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Custom fields index owner process timezone must be UTC")
        if users_index_database is not None and not users_index_database.is_absolute():
            raise ValueError("Users index SQLite database path must be absolute")
        if type(users_index_owner_mode) is not bool:
            raise ValueError("Users index owner mode is invalid")
        if users_index_owner_mode and (
            users_index_database is None
            or not isinstance(users_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(users_index_owner_token)
        ):
            raise ValueError("Users index owner configuration is invalid")
        if users_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Users index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Users index owner process timezone must be UTC")
        if issue_database is not None and not issue_database.is_absolute():
            raise ValueError("Issue SQLite database path must be absolute")
        if issue_detail_database is not None and not issue_detail_database.is_absolute():
            raise ValueError("Issue detail SQLite database path must be absolute")
        if type(issue_detail_owner_mode) is not bool:
            raise ValueError("Issue detail owner mode is invalid")
        if issue_detail_owner_mode and (
            issue_detail_database is None
            or not isinstance(issue_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_detail_owner_token)
        ):
            raise ValueError("Issue detail owner configuration is invalid")
        if issue_detail_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Issue detail owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Issue detail owner process timezone must be UTC")
        if issue_index_database is not None and not issue_index_database.is_absolute():
            raise ValueError("Issue index SQLite database path must be absolute")
        if type(issue_index_owner_mode) is not bool:
            raise ValueError("Issue index owner mode is invalid")
        if issue_index_owner_mode and (
            issue_index_database is None
            or not isinstance(issue_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_index_owner_token)
        ):
            raise ValueError("Issue index owner configuration is invalid")
        if issue_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Issue index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Issue index owner process timezone must be UTC")
        if project_issue_index_database is not None and not project_issue_index_database.is_absolute():
            raise ValueError("Project issue index SQLite database path must be absolute")
        if type(project_issue_index_owner_mode) is not bool:
            raise ValueError("Project issue index owner mode is invalid")
        if project_issue_index_owner_mode and (
            project_issue_index_database is None
            or not isinstance(project_issue_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(project_issue_index_owner_token)
        ):
            raise ValueError("Project issue index owner configuration is invalid")
        if project_issue_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Project issue index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Project issue index owner process timezone must be UTC")
        if time_entry_index_database is not None and not time_entry_index_database.is_absolute():
            raise ValueError("Time entry index SQLite database path must be absolute")
        if type(time_entry_index_owner_mode) is not bool:
            raise ValueError("Time entry index owner mode is invalid")
        if time_entry_index_owner_mode and (
            time_entry_index_database is None
            or not isinstance(time_entry_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(time_entry_index_owner_token)
        ):
            raise ValueError("Time entry index owner configuration is invalid")
        if time_entry_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Time entry index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Time entry index owner process timezone must be UTC")
        if files_index_database is not None and not files_index_database.is_absolute():
            raise ValueError("Files index SQLite database path must be absolute")
        if type(files_index_owner_mode) is not bool:
            raise ValueError("Files index owner mode is invalid")
        if files_index_owner_mode and (
            files_index_database is None
            or not isinstance(files_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(files_index_owner_token)
        ):
            raise ValueError("Files index owner configuration is invalid")
        if files_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Files index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Files index owner process timezone must be UTC")
        if attachment_metadata_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Attachment metadata owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Attachment metadata owner process timezone must be UTC")
        if news_global_index_database is not None and not news_global_index_database.is_absolute():
            raise ValueError("Global News index SQLite database path must be absolute")
        if type(news_global_index_owner_mode) is not bool:
            raise ValueError("Global News index owner mode is invalid")
        if news_global_index_owner_mode and (
            news_global_index_database is None
            or not isinstance(news_global_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(news_global_index_owner_token)
        ):
            raise ValueError("Global News index owner configuration is invalid")
        if news_global_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Global News index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Global News index owner process timezone must be UTC")
        if issue_status_database is not None and not issue_status_database.is_absolute():
            raise ValueError("Issue status SQLite database path must be absolute")
        if trackers_database is not None and not trackers_database.is_absolute():
            raise ValueError("Trackers SQLite database path must be absolute")
        if issue_priorities_database is not None and not issue_priorities_database.is_absolute():
            raise ValueError("Issue priorities SQLite database path must be absolute")
        if (
            time_entry_activities_database is not None
            and not time_entry_activities_database.is_absolute()
        ):
            raise ValueError("Time entry activities SQLite database path must be absolute")
        if (
            document_categories_database is not None
            and not document_categories_database.is_absolute()
        ):
            raise ValueError("Document categories SQLite database path must be absolute")
        if issue_categories_database is not None and not issue_categories_database.is_absolute():
            raise ValueError("Issue categories SQLite database path must be absolute")
        if roles_database is not None and not roles_database.is_absolute():
            raise ValueError("Roles SQLite database path must be absolute")
        if groups_database is not None and not groups_database.is_absolute():
            raise ValueError("Groups SQLite database path must be absolute")
        if group_detail_database is not None and not group_detail_database.is_absolute():
            raise ValueError("Group detail SQLite database path must be absolute")
        if documents_database is not None and not documents_database.is_absolute():
            raise ValueError("Documents SQLite database path must be absolute")
        if news_detail_database is not None and not news_detail_database.is_absolute():
            raise ValueError("News detail SQLite database path must be absolute")
        if news_index_database is not None and not news_index_database.is_absolute():
            raise ValueError("News index SQLite database path must be absolute")
        if issue_relations_database is not None and not issue_relations_database.is_absolute():
            raise ValueError("Issue relations SQLite database path must be absolute")
        if issue_relation_detail_database is not None and not issue_relation_detail_database.is_absolute():
            raise ValueError("Issue relation detail SQLite database path must be absolute")
        if type(issue_status_owner_mode) is not bool:
            raise ValueError("Issue status owner mode is invalid")
        if issue_status_owner_mode and (
            issue_status_database is None
            or not isinstance(issue_status_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_status_owner_token)
        ):
            raise ValueError("Issue status owner configuration is invalid")
        if type(issue_status_xml_owner_mode) is not bool:
            raise ValueError("Issue status XML owner mode is invalid")
        if issue_status_xml_owner_mode and (
            issue_status_xml_database is None
            or not issue_status_xml_database.is_absolute()
            or not isinstance(issue_status_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_status_xml_owner_token)
        ):
            raise ValueError("Issue status XML owner configuration is invalid")
        if type(tracker_xml_owner_mode) is not bool:
            raise ValueError("Tracker XML owner mode is invalid")
        if tracker_xml_owner_mode and (
            tracker_xml_database is None
            or not tracker_xml_database.is_absolute()
            or not isinstance(tracker_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(tracker_xml_owner_token)
        ):
            raise ValueError("Tracker XML owner configuration is invalid")
        if type(roles_xml_owner_mode) is not bool:
            raise ValueError("Roles XML owner mode is invalid")
        if roles_xml_owner_mode and (
            roles_xml_database is None
            or not roles_xml_database.is_absolute()
            or not isinstance(roles_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(roles_xml_owner_token)
        ):
            raise ValueError("Roles XML owner configuration is invalid")
        if type(queries_xml_owner_mode) is not bool:
            raise ValueError("Queries XML owner mode is invalid")
        if queries_xml_owner_mode and (
            queries_xml_database is None
            or not queries_xml_database.is_absolute()
            or not isinstance(queries_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(queries_xml_owner_token)
        ):
            raise ValueError("Queries XML owner configuration is invalid")
        if type(projects_xml_owner_mode) is not bool:
            raise ValueError("Projects XML owner mode is invalid")
        if projects_xml_owner_mode and (
            projects_xml_database is None
            or not projects_xml_database.is_absolute()
            or not isinstance(projects_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(projects_xml_owner_token)
        ):
            raise ValueError("Projects XML owner configuration is invalid")
        if type(project_detail_xml_owner_mode) is not bool:
            raise ValueError("Project detail XML owner mode is invalid")
        if project_detail_xml_owner_mode and (
            project_detail_xml_database is None
            or not project_detail_xml_database.is_absolute()
            or not isinstance(project_detail_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(project_detail_xml_owner_token)
            or project_detail_xml_public_host != public_host
        ):
            raise ValueError("Project detail XML owner configuration is invalid")
        if type(news_detail_xml_owner_mode) is not bool:
            raise ValueError("News detail XML owner mode is invalid")
        if news_detail_xml_owner_mode and (
            news_detail_xml_database is None
            or not news_detail_xml_database.is_absolute()
            or not isinstance(news_detail_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(news_detail_xml_owner_token)
            or news_detail_xml_public_host != public_host
        ):
            raise ValueError("News detail XML owner configuration is invalid")
        if type(project_news_index_xml_owner_mode) is not bool:
            raise ValueError("Project News index XML owner mode is invalid")
        if project_news_index_xml_owner_mode and (
            project_news_index_xml_database is None
            or not project_news_index_xml_database.is_absolute()
            or not isinstance(project_news_index_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(project_news_index_xml_owner_token)
            or project_news_index_xml_public_host != public_host
        ):
            raise ValueError("Project News index XML owner configuration is invalid")
        if type(news_global_index_xml_owner_mode) is not bool:
            raise ValueError("Global News index XML owner mode is invalid")
        if news_global_index_xml_owner_mode and (
            news_global_index_xml_database is None
            or not news_global_index_xml_database.is_absolute()
            or not isinstance(news_global_index_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(news_global_index_xml_owner_token)
            or news_global_index_xml_public_host != public_host
        ):
            raise ValueError("Global News index XML owner configuration is invalid")
        if type(project_versions_index_xml_owner_mode) is not bool:
            raise ValueError("Project Versions index XML owner mode is invalid")
        if project_versions_index_xml_owner_mode and (
            project_versions_index_xml_database is None
            or not project_versions_index_xml_database.is_absolute()
            or not isinstance(project_versions_index_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(project_versions_index_xml_owner_token)
            or project_versions_index_xml_public_host != public_host
        ):
            raise ValueError("Project Versions index XML owner configuration is invalid")
        if type(project_files_index_xml_owner_mode) is not bool:
            raise ValueError("Project Files index XML owner mode is invalid")
        if project_files_index_xml_owner_mode and (
            project_files_index_xml_database is None
            or not project_files_index_xml_database.is_absolute()
            or not isinstance(project_files_index_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(project_files_index_xml_owner_token)
            or project_files_index_xml_public_host != public_host
        ):
            raise ValueError("Project Files index XML owner configuration is invalid")
        if type(project_documents_index_xml_owner_mode) is not bool:
            raise ValueError("Project Documents index XML owner mode is invalid")
        if project_documents_index_xml_owner_mode and (
            project_documents_index_xml_database is None
            or not project_documents_index_xml_database.is_absolute()
            or not isinstance(project_documents_index_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(project_documents_index_xml_owner_token)
            or project_documents_index_xml_public_host != public_host
        ):
            raise ValueError("Project Documents index XML owner configuration is invalid")
        if type(document_detail_xml_owner_mode) is not bool:
            raise ValueError("Document detail XML owner mode is invalid")
        if document_detail_xml_owner_mode and (
            document_detail_xml_database is None
            or not document_detail_xml_database.is_absolute()
            or not isinstance(document_detail_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(document_detail_xml_owner_token)
            or document_detail_xml_public_host != public_host
        ):
            raise ValueError("Document detail XML owner configuration is invalid")
        if type(version_detail_xml_owner_mode) is not bool:
            raise ValueError("Version detail XML owner mode is invalid")
        if version_detail_xml_owner_mode and (
            version_detail_xml_database is None
            or not version_detail_xml_database.is_absolute()
            or not isinstance(version_detail_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(version_detail_xml_owner_token)
            or version_detail_xml_public_host != public_host
        ):
            raise ValueError("Version detail XML owner configuration is invalid")
        if type(issue_relation_detail_xml_owner_mode) is not bool:
            raise ValueError("Issue relation detail XML owner mode is invalid")
        if issue_relation_detail_xml_owner_mode and (
            issue_relation_detail_xml_database is None
            or not issue_relation_detail_xml_database.is_absolute()
            or not isinstance(issue_relation_detail_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_relation_detail_xml_owner_token)
            or issue_relation_detail_xml_public_host != public_host
        ):
            raise ValueError("Issue relation detail XML owner configuration is invalid")
        if type(issue_relations_index_xml_owner_mode) is not bool:
            raise ValueError("Issue relations index XML owner mode is invalid")
        if issue_relations_index_xml_owner_mode and (
            issue_relations_index_xml_database is None
            or not issue_relations_index_xml_database.is_absolute()
            or not isinstance(issue_relations_index_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_relations_index_xml_owner_token)
            or issue_relations_index_xml_public_host != public_host
        ):
            raise ValueError("Issue relations index XML owner configuration is invalid")
        if type(issue_category_detail_xml_owner_mode) is not bool:
            raise ValueError("Issue category detail XML owner mode is invalid")
        if issue_category_detail_xml_owner_mode and (
            issue_category_detail_xml_database is None
            or not issue_category_detail_xml_database.is_absolute()
            or not isinstance(issue_category_detail_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_category_detail_xml_owner_token)
            or issue_category_detail_xml_public_host != public_host
        ):
            raise ValueError("Issue category detail XML owner configuration is invalid")
        if type(issue_categories_index_xml_owner_mode) is not bool:
            raise ValueError("Issue categories index XML owner mode is invalid")
        if issue_categories_index_xml_owner_mode and (
            issue_categories_index_xml_database is None
            or not issue_categories_index_xml_database.is_absolute()
            or not isinstance(issue_categories_index_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_categories_index_xml_owner_token)
            or issue_categories_index_xml_public_host != public_host
        ):
            raise ValueError("Issue categories index XML owner configuration is invalid")
        if type(role_detail_xml_owner_mode) is not bool:
            raise ValueError("Role detail XML owner mode is invalid")
        if role_detail_xml_owner_mode and (
            role_detail_xml_database is None
            or not role_detail_xml_database.is_absolute()
            or not isinstance(role_detail_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(role_detail_xml_owner_token)
        ):
            raise ValueError("Role detail XML owner configuration is invalid")
        if type(trackers_owner_mode) is not bool:
            raise ValueError("Trackers owner mode is invalid")
        if trackers_owner_mode and (
            trackers_database is None
            or not isinstance(trackers_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(trackers_owner_token)
        ):
            raise ValueError("Trackers owner configuration is invalid")
        if type(issue_priorities_xml_owner_mode) is not bool:
            raise ValueError("Issue priorities XML owner mode is invalid")
        if issue_priorities_xml_owner_mode and (
            issue_priorities_xml_database is None
            or not issue_priorities_xml_database.is_absolute()
            or not isinstance(issue_priorities_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_priorities_xml_owner_token)
        ):
            raise ValueError("Issue priorities XML owner configuration is invalid")
        for label, enabled, database, token in (
            ("Document categories XML", document_categories_xml_owner_mode,
             document_categories_xml_database, document_categories_xml_owner_token),
            ("Time entry activities XML", time_entry_activities_xml_owner_mode,
             time_entry_activities_xml_database, time_entry_activities_xml_owner_token),
        ):
            if type(enabled) is not bool or (enabled and (
                database is None or not isinstance(database, Path)
                or not database.is_absolute() or not isinstance(token, bytes)
                or not OWNER_TOKEN.fullmatch(token)
            )):
                raise ValueError(f"{label} owner configuration is invalid")
        if type(issue_priorities_owner_mode) is not bool:
            raise ValueError("Issue priorities owner mode is invalid")
        if issue_priorities_owner_mode and (
            issue_priorities_database is None
            or not isinstance(issue_priorities_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_priorities_owner_token)
        ):
            raise ValueError("Issue priorities owner configuration is invalid")
        if issue_priorities_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Issue priorities owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Issue priorities owner process timezone must be UTC")
        if type(time_entry_activities_owner_mode) is not bool:
            raise ValueError("Time entry activities owner mode is invalid")
        if time_entry_activities_owner_mode and (
            time_entry_activities_database is None
            or not isinstance(time_entry_activities_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(time_entry_activities_owner_token)
        ):
            raise ValueError("Time entry activities owner configuration is invalid")
        if time_entry_activities_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Time entry activities owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Time entry activities owner process timezone must be UTC")
        if type(document_categories_owner_mode) is not bool:
            raise ValueError("Document categories owner mode is invalid")
        if document_categories_owner_mode and (
            document_categories_database is None
            or not isinstance(document_categories_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(document_categories_owner_token)
        ):
            raise ValueError("Document categories owner configuration is invalid")
        if document_categories_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Document categories owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Document categories owner process timezone must be UTC")
        if type(issue_categories_owner_mode) is not bool:
            raise ValueError("Issue categories owner mode is invalid")
        if issue_categories_owner_mode and (
            issue_categories_database is None
            or not isinstance(issue_categories_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_categories_owner_token)
        ):
            raise ValueError("Issue categories owner configuration is invalid")
        if type(issue_category_detail_owner_mode) is not bool:
            raise ValueError("Issue category detail owner mode is invalid")
        if issue_category_detail_owner_mode and (
            issue_category_detail_database is None
            or not isinstance(issue_category_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_category_detail_owner_token)
        ):
            raise ValueError("Issue category detail owner configuration is invalid")
        if type(roles_owner_mode) is not bool:
            raise ValueError("Roles owner mode is invalid")
        if roles_owner_mode and (
            roles_database is None
            or not isinstance(roles_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(roles_owner_token)
        ):
            raise ValueError("Roles owner configuration is invalid")
        if type(role_detail_owner_mode) is not bool:
            raise ValueError("Role detail owner mode is invalid")
        if role_detail_owner_mode and (
            role_detail_database is None
            or not isinstance(role_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(role_detail_owner_token)
        ):
            raise ValueError("Role detail owner configuration is invalid")
        if type(versions_owner_mode) is not bool:
            raise ValueError("Versions owner mode is invalid")
        if versions_owner_mode and (
            versions_database is None
            or not isinstance(versions_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(versions_owner_token)
        ):
            raise ValueError("Versions owner configuration is invalid")
        if type(version_detail_owner_mode) is not bool:
            raise ValueError("Version detail owner mode is invalid")
        if version_detail_owner_mode and (
            version_detail_database is None
            or not isinstance(version_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(version_detail_owner_token)
        ):
            raise ValueError("Version detail owner configuration is invalid")
        if type(time_entry_detail_owner_mode) is not bool:
            raise ValueError("Time-entry detail owner mode is invalid")
        if time_entry_detail_owner_mode and (
            time_entry_detail_database is None
            or not isinstance(time_entry_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(time_entry_detail_owner_token)
        ):
            raise ValueError("Time-entry detail owner configuration is invalid")
        if type(membership_detail_owner_mode) is not bool:
            raise ValueError("Membership detail owner mode is invalid")
        if membership_detail_owner_mode and (
            membership_detail_database is None
            or not isinstance(membership_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(membership_detail_owner_token)
        ):
            raise ValueError("Membership detail owner configuration is invalid")
        if membership_detail_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Membership detail owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Membership detail owner process timezone must be UTC")
        if type(memberships_index_owner_mode) is not bool:
            raise ValueError("Membership index owner mode is invalid")
        if memberships_index_owner_mode and (
            memberships_index_database is None
            or not isinstance(memberships_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(memberships_index_owner_token)
        ):
            raise ValueError("Membership index owner configuration is invalid")
        if memberships_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Membership index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Membership index owner process timezone must be UTC")
        if type(queries_index_owner_mode) is not bool:
            raise ValueError("Query index owner mode is invalid")
        if queries_index_owner_mode and (
            queries_index_database is None
            or not isinstance(queries_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(queries_index_owner_token)
        ):
            raise ValueError("Query index owner configuration is invalid")
        if queries_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Query index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Query index owner process timezone must be UTC")
        if type(empty_search_owner_mode) is not bool:
            raise ValueError("Empty search owner mode is invalid")
        if empty_search_owner_mode and (
            empty_search_database is None
            or not empty_search_database.is_absolute()
            or not isinstance(empty_search_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(empty_search_owner_token)
        ):
            raise ValueError("Empty search owner configuration is invalid")
        if empty_search_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Empty search owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Empty search owner process timezone must be UTC")
        if type(users_detail_owner_mode) is not bool:
            raise ValueError("User detail owner mode is invalid")
        if type(my_account_owner_mode) is not bool:
            raise ValueError("My account owner mode is invalid")
        if my_account_owner_mode and (
            my_account_database is None
            or not isinstance(my_account_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(my_account_owner_token)
        ):
            raise ValueError("My account owner configuration is invalid")
        if my_account_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("My account owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("My account owner process timezone must be UTC")
            try:
                _sqlite_file(my_account_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("My account owner database is invalid") from exc
        if type(wiki_index_xml_owner_mode) is not bool:
            raise ValueError("Wiki index XML owner mode is invalid")
        if wiki_index_xml_owner_mode and (
            wiki_index_xml_database is None
            or not wiki_index_xml_database.is_absolute()
            or not isinstance(wiki_index_xml_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(wiki_index_xml_owner_token)
            or wiki_index_xml_public_host != public_host
            or os.environ.get("TZ") != "UTC"
            or datetime.now().astimezone().utcoffset() != timedelta(0)
        ):
            raise ValueError("Wiki index XML owner configuration is invalid")
        if wiki_index_database is not None and not wiki_index_database.is_absolute():
            raise ValueError("Wiki index SQLite database path must be absolute")
        if type(wiki_index_owner_mode) is not bool:
            raise ValueError("Wiki index owner mode is invalid")
        if wiki_index_owner_mode and (
            wiki_index_database is None
            or not isinstance(wiki_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(wiki_index_owner_token)
        ):
            raise ValueError("Wiki index owner configuration is invalid")
        if wiki_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Wiki index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Wiki index owner process timezone must be UTC")
        if wiki_private_index_database is not None and not wiki_private_index_database.is_absolute():
            raise ValueError("Private wiki index SQLite database path must be absolute")
        if type(wiki_private_index_owner_mode) is not bool:
            raise ValueError("Private wiki index owner mode is invalid")
        if wiki_private_index_owner_mode and (
            wiki_private_index_database is None
            or not isinstance(wiki_private_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(wiki_private_index_owner_token)
        ):
            raise ValueError("Private wiki index owner configuration is invalid")
        if wiki_private_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Private wiki index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Private wiki index owner process timezone must be UTC")
        if wiki_detail_database is not None and not wiki_detail_database.is_absolute():
            raise ValueError("Wiki detail SQLite database path must be absolute")
        if type(wiki_detail_owner_mode) is not bool:
            raise ValueError("Wiki detail owner mode is invalid")
        if wiki_detail_owner_mode and (
            wiki_detail_database is None
            or not isinstance(wiki_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(wiki_detail_owner_token)
        ):
            raise ValueError("Wiki detail owner configuration is invalid")
        if wiki_detail_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Wiki detail owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Wiki detail owner process timezone must be UTC")
        if wiki_revision_database is not None and not wiki_revision_database.is_absolute():
            raise ValueError("Wiki revision SQLite database path must be absolute")
        if type(wiki_revision_owner_mode) is not bool:
            raise ValueError("Wiki revision owner mode is invalid")
        if wiki_revision_owner_mode and (
            wiki_revision_database is None
            or not isinstance(wiki_revision_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(wiki_revision_owner_token)
        ):
            raise ValueError("Wiki revision owner configuration is invalid")
        if wiki_revision_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Wiki revision owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Wiki revision owner process timezone must be UTC")
        if users_detail_owner_mode and (
            users_detail_database is None
            or not isinstance(users_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(users_detail_owner_token)
        ):
            raise ValueError("User detail owner configuration is invalid")
        if users_detail_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("User detail owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("User detail owner process timezone must be UTC")
        if type(groups_owner_mode) is not bool:
            raise ValueError("Groups owner mode is invalid")
        if groups_owner_mode and (
            groups_database is None
            or not isinstance(groups_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(groups_owner_token)
        ):
            raise ValueError("Groups owner configuration is invalid")
        if type(group_detail_owner_mode) is not bool:
            raise ValueError("Group detail owner mode is invalid")
        if group_detail_owner_mode and (
            group_detail_database is None
            or not isinstance(group_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(group_detail_owner_token)
        ):
            raise ValueError("Group detail owner configuration is invalid")
        if type(documents_owner_mode) is not bool:
            raise ValueError("Documents owner mode is invalid")
        if documents_owner_mode and (
            documents_database is None
            or not isinstance(documents_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(documents_owner_token)
        ):
            raise ValueError("Documents owner configuration is invalid")
        if type(document_detail_owner_mode) is not bool:
            raise ValueError("Document detail owner mode is invalid")
        if document_detail_owner_mode and (
            document_detail_database is None
            or not isinstance(document_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(document_detail_owner_token)
        ):
            raise ValueError("Document detail owner configuration is invalid")
        if document_detail_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("Document detail owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("Document detail owner process timezone must be UTC")
        if type(news_detail_owner_mode) is not bool:
            raise ValueError("News detail owner mode is invalid")
        if news_detail_owner_mode and (
            news_detail_database is None
            or not isinstance(news_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(news_detail_owner_token)
        ):
            raise ValueError("News detail owner configuration is invalid")
        if news_detail_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("News detail owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("News detail owner process timezone must be UTC")
        if type(news_index_owner_mode) is not bool:
            raise ValueError("News index owner mode is invalid")
        if news_index_owner_mode and (
            news_index_database is None
            or not isinstance(news_index_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(news_index_owner_token)
        ):
            raise ValueError("News index owner configuration is invalid")
        if news_index_owner_mode:
            if os.environ.get("TZ") != "UTC":
                raise ValueError("News index owner process timezone must be UTC")
            if hasattr(time, "tzset"):
                time.tzset()
            if datetime.now().astimezone().utcoffset() != timedelta(0):
                raise ValueError("News index owner process timezone must be UTC")
        if type(issue_relations_owner_mode) is not bool:
            raise ValueError("Issue relations owner mode is invalid")
        if issue_relations_owner_mode and (
            issue_relations_database is None
            or not isinstance(issue_relations_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_relations_owner_token)
        ):
            raise ValueError("Issue relations owner configuration is invalid")
        if type(issue_relation_detail_owner_mode) is not bool:
            raise ValueError("Issue relation detail owner mode is invalid")
        if issue_relation_detail_owner_mode and (
            issue_relation_detail_database is None
            or not isinstance(issue_relation_detail_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(issue_relation_detail_owner_token)
        ):
            raise ValueError("Issue relation detail owner configuration is invalid")
        owner_tokens = [
            token for enabled, token in (
                (project_owner_mode, project_owner_token),
                (projects_index_owner_mode, projects_index_owner_token),
                (custom_fields_index_owner_mode, custom_fields_index_owner_token),
                (users_index_owner_mode, users_index_owner_token),
                (issue_detail_owner_mode, issue_detail_owner_token),
                (issue_index_owner_mode, issue_index_owner_token),
                (project_issue_index_owner_mode, project_issue_index_owner_token),
                (time_entry_index_owner_mode, time_entry_index_owner_token),
                (files_index_owner_mode, files_index_owner_token),
                (attachment_metadata_owner_mode, attachment_metadata_owner_token),
                (news_global_index_owner_mode, news_global_index_owner_token),
                (wiki_index_xml_owner_mode, wiki_index_xml_owner_token),
                (wiki_index_owner_mode, wiki_index_owner_token),
                (wiki_private_index_owner_mode, wiki_private_index_owner_token),
                (wiki_detail_owner_mode, wiki_detail_owner_token),
                (wiki_revision_owner_mode, wiki_revision_owner_token),
                (issue_status_owner_mode, issue_status_owner_token),
                (issue_status_xml_owner_mode, issue_status_xml_owner_token),
                (tracker_xml_owner_mode, tracker_xml_owner_token),
                (roles_xml_owner_mode, roles_xml_owner_token),
                (queries_xml_owner_mode, queries_xml_owner_token),
                (projects_xml_owner_mode, projects_xml_owner_token),
                (project_detail_xml_owner_mode, project_detail_xml_owner_token),
                (news_detail_xml_owner_mode, news_detail_xml_owner_token),
                (project_news_index_xml_owner_mode, project_news_index_xml_owner_token),
                (news_global_index_xml_owner_mode, news_global_index_xml_owner_token),
                (project_versions_index_xml_owner_mode, project_versions_index_xml_owner_token),
                (project_files_index_xml_owner_mode, project_files_index_xml_owner_token),
                (project_documents_index_xml_owner_mode, project_documents_index_xml_owner_token),
                (document_detail_xml_owner_mode, document_detail_xml_owner_token),
                (version_detail_xml_owner_mode, version_detail_xml_owner_token),
                (issue_relation_detail_xml_owner_mode, issue_relation_detail_xml_owner_token),
                (issue_relations_index_xml_owner_mode, issue_relations_index_xml_owner_token),
                (issue_category_detail_xml_owner_mode, issue_category_detail_xml_owner_token),
                (issue_categories_index_xml_owner_mode, issue_categories_index_xml_owner_token),
                (role_detail_xml_owner_mode, role_detail_xml_owner_token),
                (trackers_owner_mode, trackers_owner_token),
                (issue_priorities_owner_mode, issue_priorities_owner_token),
                (issue_priorities_xml_owner_mode, issue_priorities_xml_owner_token),
                (document_categories_xml_owner_mode, document_categories_xml_owner_token),
                (time_entry_activities_xml_owner_mode, time_entry_activities_xml_owner_token),
                (time_entry_activities_owner_mode, time_entry_activities_owner_token),
                (document_categories_owner_mode, document_categories_owner_token),
                (issue_categories_owner_mode, issue_categories_owner_token),
                (issue_category_detail_owner_mode, issue_category_detail_owner_token),
                (roles_owner_mode, roles_owner_token),
                (role_detail_owner_mode, role_detail_owner_token),
                (versions_owner_mode, versions_owner_token),
                (version_detail_owner_mode, version_detail_owner_token),
                (time_entry_detail_owner_mode, time_entry_detail_owner_token),
                (membership_detail_owner_mode, membership_detail_owner_token),
                (memberships_index_owner_mode, memberships_index_owner_token),
                (queries_index_owner_mode, queries_index_owner_token),
                (empty_search_owner_mode, empty_search_owner_token),
                (users_detail_owner_mode, users_detail_owner_token),
                (my_account_owner_mode, my_account_owner_token),
                (groups_owner_mode, groups_owner_token),
                (group_detail_owner_mode, group_detail_owner_token),
                (documents_owner_mode, documents_owner_token),
                (document_detail_owner_mode, document_detail_owner_token),
                (news_detail_owner_mode, news_detail_owner_token),
                (news_index_owner_mode, news_index_owner_token),
                (issue_relations_owner_mode, issue_relations_owner_token),
                (issue_relation_detail_owner_mode, issue_relation_detail_owner_token),
            ) if enabled
        ]
        if len(set(owner_tokens)) != len(owner_tokens):
            raise ValueError("Owner route tokens must differ")
        if project_owner_mode:
            try:
                _sqlite_file(project_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Project owner database is invalid") from exc
        if projects_index_owner_mode:
            try:
                _sqlite_file(projects_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Projects index owner database is invalid") from exc
        if custom_fields_index_owner_mode:
            try:
                _sqlite_file(custom_fields_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Custom fields index owner database is invalid") from exc
        if users_index_owner_mode:
            try:
                _sqlite_file(users_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Users index owner database is invalid") from exc
        if issue_detail_owner_mode:
            try:
                _sqlite_file(issue_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue detail owner database is invalid") from exc
        if issue_index_owner_mode:
            try:
                _sqlite_file(issue_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue index owner database is invalid") from exc
        if project_issue_index_owner_mode:
            try:
                _sqlite_file(project_issue_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Project issue index owner database is invalid") from exc
        if time_entry_index_owner_mode:
            try:
                _sqlite_file(time_entry_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Time entry index owner database is invalid") from exc
        if files_index_owner_mode:
            try:
                _sqlite_file(files_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Files index owner database is invalid") from exc
        if attachment_metadata_database is not None and not attachment_metadata_database.is_absolute():
            raise ValueError("Attachment metadata database must be absolute")
        if type(attachment_metadata_owner_mode) is not bool:
            raise ValueError("Attachment metadata owner mode is invalid")
        if attachment_metadata_owner_mode and (
            attachment_metadata_database is None
            or not isinstance(attachment_metadata_owner_token, bytes)
            or not OWNER_TOKEN.fullmatch(attachment_metadata_owner_token)
        ):
            raise ValueError("Attachment metadata owner configuration is invalid")
        if attachment_metadata_owner_mode:
            try:
                _sqlite_file(attachment_metadata_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Attachment metadata owner database is invalid") from exc
        if news_global_index_owner_mode:
            try:
                _sqlite_file(news_global_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Global News index owner database is invalid") from exc
        if issue_status_owner_mode:
            try:
                _sqlite_file(issue_status_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue status owner database is invalid") from exc
        if issue_status_xml_owner_mode:
            try:
                _sqlite_file(issue_status_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue status XML owner database is invalid") from exc
        if tracker_xml_owner_mode:
            try:
                _sqlite_file(tracker_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Tracker XML owner database is invalid") from exc
        if roles_xml_owner_mode:
            try:
                _sqlite_file(roles_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Roles XML owner database is invalid") from exc
        if queries_xml_owner_mode:
            try:
                _sqlite_file(queries_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Queries XML owner database is invalid") from exc
        if projects_xml_owner_mode:
            try:
                _sqlite_file(projects_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Projects XML owner database is invalid") from exc
        if project_detail_xml_owner_mode:
            try:
                _sqlite_file(project_detail_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Project detail XML owner database is invalid") from exc
        if news_detail_xml_owner_mode:
            try:
                _sqlite_file(news_detail_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("News detail XML owner database is invalid") from exc
        if project_news_index_xml_owner_mode:
            try:
                _sqlite_file(project_news_index_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Project News index XML owner database is invalid") from exc
        if news_global_index_xml_owner_mode:
            try:
                _sqlite_file(news_global_index_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Global News index XML owner database is invalid") from exc
        if project_versions_index_xml_owner_mode:
            try:
                _sqlite_file(project_versions_index_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Project Versions index XML owner database is invalid") from exc
        if project_files_index_xml_owner_mode:
            try:
                _sqlite_file(project_files_index_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Project Files index XML owner database is invalid") from exc
        if project_documents_index_xml_owner_mode:
            try:
                _sqlite_file(project_documents_index_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Project Documents index XML owner database is invalid") from exc
        if document_detail_xml_owner_mode:
            try:
                _sqlite_file(document_detail_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Document detail XML owner database is invalid") from exc
        if version_detail_xml_owner_mode:
            try:
                _sqlite_file(version_detail_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Version detail XML owner database is invalid") from exc
        if issue_relation_detail_xml_owner_mode:
            try:
                _sqlite_file(issue_relation_detail_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue relation detail XML owner database is invalid") from exc
        if issue_relations_index_xml_owner_mode:
            try:
                _sqlite_file(issue_relations_index_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue relations index XML owner database is invalid") from exc
        if issue_category_detail_xml_owner_mode:
            try:
                _sqlite_file(issue_category_detail_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue category detail XML owner database is invalid") from exc
        if issue_categories_index_xml_owner_mode:
            try:
                _sqlite_file(issue_categories_index_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue categories index XML owner database is invalid") from exc
        if role_detail_xml_owner_mode:
            try:
                _sqlite_file(role_detail_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Role detail XML owner database is invalid") from exc
        if trackers_owner_mode:
            try:
                _sqlite_file(trackers_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Trackers owner database is invalid") from exc
        if issue_priorities_xml_owner_mode:
            try:
                _sqlite_file(issue_priorities_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue priorities XML owner database is invalid") from exc
        for label, enabled, database in (
            ("Document categories XML", document_categories_xml_owner_mode,
             document_categories_xml_database),
            ("Time entry activities XML", time_entry_activities_xml_owner_mode,
             time_entry_activities_xml_database),
        ):
            if enabled:
                try:
                    _sqlite_file(database)
                except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                    raise ValueError(f"{label} owner database is invalid") from exc
        if issue_priorities_owner_mode:
            try:
                _sqlite_file(issue_priorities_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue priorities owner database is invalid") from exc
        if time_entry_activities_owner_mode:
            try:
                _sqlite_file(time_entry_activities_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Time entry activities owner database is invalid") from exc
        if document_categories_owner_mode:
            try:
                _sqlite_file(document_categories_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Document categories owner database is invalid") from exc
        if issue_categories_owner_mode:
            try:
                _sqlite_file(issue_categories_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue categories owner database is invalid") from exc
        if issue_category_detail_owner_mode:
            try:
                _sqlite_file(issue_category_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue category detail owner database is invalid") from exc
        if roles_owner_mode:
            try:
                _sqlite_file(roles_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Roles owner database is invalid") from exc
        if role_detail_owner_mode:
            try:
                _sqlite_file(role_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Role detail owner database is invalid") from exc
        if versions_owner_mode:
            try:
                _sqlite_file(versions_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Versions owner database is invalid") from exc
        if version_detail_owner_mode:
            try:
                _sqlite_file(version_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Version detail owner database is invalid") from exc
        if time_entry_detail_owner_mode:
            try:
                _sqlite_file(time_entry_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Time-entry detail owner database is invalid") from exc
        if membership_detail_owner_mode:
            try:
                _sqlite_file(membership_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Membership detail owner database is invalid") from exc
        if memberships_index_owner_mode:
            try:
                _sqlite_file(memberships_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Membership index owner database is invalid") from exc
        if queries_index_owner_mode:
            try:
                _sqlite_file(queries_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Query index owner database is invalid") from exc
        if empty_search_owner_mode:
            try:
                _sqlite_file(empty_search_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Empty search owner database is invalid") from exc
        if users_detail_owner_mode:
            try:
                _sqlite_file(users_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("User detail owner database is invalid") from exc
        if wiki_index_xml_owner_mode:
            try:
                _sqlite_file(wiki_index_xml_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Wiki index XML owner database is invalid") from exc
        if wiki_index_owner_mode:
            try:
                _sqlite_file(wiki_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Wiki index owner database is invalid") from exc
        if wiki_private_index_owner_mode:
            try:
                _sqlite_file(wiki_private_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Private wiki index owner database is invalid") from exc
        if wiki_detail_owner_mode:
            try:
                _sqlite_file(wiki_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Wiki detail owner database is invalid") from exc
        if wiki_revision_owner_mode:
            try:
                _sqlite_file(wiki_revision_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Wiki revision owner database is invalid") from exc
        if groups_owner_mode:
            try:
                _sqlite_file(groups_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Groups owner database is invalid") from exc
        if group_detail_owner_mode:
            try:
                _sqlite_file(group_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Group detail owner database is invalid") from exc
        if documents_owner_mode:
            try:
                _sqlite_file(documents_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Documents owner database is invalid") from exc
        if document_detail_owner_mode:
            try:
                _sqlite_file(document_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Document detail owner database is invalid") from exc
        if news_detail_owner_mode:
            try:
                _sqlite_file(news_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("News detail owner database is invalid") from exc
        if news_index_owner_mode:
            try:
                _sqlite_file(news_index_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("News index owner database is invalid") from exc
        if issue_relations_owner_mode:
            try:
                _sqlite_file(issue_relations_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue relations owner database is invalid") from exc
        if issue_relation_detail_owner_mode:
            try:
                _sqlite_file(issue_relation_detail_database)
            except (OSError, ProjectRouteUnavailable, RuntimeError) as exc:
                raise ValueError("Issue relation detail owner database is invalid") from exc
        self.puma_socket = puma_socket
        self._http_puma_child = http_puma_child
        self.public_host = public_host.lower().encode("ascii")
        self.limits = limits or ProxyLimits()
        self.git_gateway = git_gateway
        self.project_database = project_database
        self.project_owner_mode = project_owner_mode
        self.project_owner_token = project_owner_token if project_owner_mode else None
        self.projects_index_database = projects_index_database
        self.projects_index_owner_mode = projects_index_owner_mode
        self.projects_index_owner_token = (
            projects_index_owner_token if projects_index_owner_mode else None
        )
        self.custom_fields_index_database = custom_fields_index_database
        self.custom_fields_index_owner_mode = custom_fields_index_owner_mode
        self.custom_fields_index_owner_token = (
            custom_fields_index_owner_token if custom_fields_index_owner_mode else None
        )
        self.users_index_database = users_index_database
        self.users_index_owner_mode = users_index_owner_mode
        self.users_index_owner_token = (
            users_index_owner_token if users_index_owner_mode else None
        )
        self.issue_database = issue_database
        self.issue_detail_database = issue_detail_database
        self.issue_detail_owner_mode = issue_detail_owner_mode
        self.issue_detail_owner_token = (
            issue_detail_owner_token if issue_detail_owner_mode else None
        )
        self.issue_index_database = issue_index_database
        self.issue_index_owner_mode = issue_index_owner_mode
        self.issue_index_owner_token = (
            issue_index_owner_token if issue_index_owner_mode else None
        )
        self.project_issue_index_database = project_issue_index_database
        self.project_issue_index_owner_mode = project_issue_index_owner_mode
        self.project_issue_index_owner_token = (
            project_issue_index_owner_token if project_issue_index_owner_mode else None
        )
        self._project_issue_index_renderer = project_issue_index_certified_json
        self.time_entry_index_database = time_entry_index_database
        self.time_entry_index_owner_mode = time_entry_index_owner_mode
        self.time_entry_index_owner_token = (
            time_entry_index_owner_token if time_entry_index_owner_mode else None
        )
        self.files_index_database = files_index_database
        self.files_index_owner_mode = files_index_owner_mode
        self.files_index_owner_token = files_index_owner_token if files_index_owner_mode else None
        self._files_index_renderer = files_index_certified_json
        self.attachment_metadata_database = attachment_metadata_database
        self.attachment_metadata_owner_mode = attachment_metadata_owner_mode
        self.attachment_metadata_owner_token = (
            attachment_metadata_owner_token if attachment_metadata_owner_mode else None
        )
        self._attachment_metadata_renderer = attachment_metadata_certified_json
        self.news_global_index_database = news_global_index_database
        self.news_global_index_owner_mode = news_global_index_owner_mode
        self.news_global_index_owner_token = (
            news_global_index_owner_token if news_global_index_owner_mode else None
        )
        self.issue_status_database = issue_status_database
        self.issue_status_owner_mode = issue_status_owner_mode
        self.issue_status_owner_token = issue_status_owner_token if issue_status_owner_mode else None
        self.issue_status_xml_database = issue_status_xml_database
        self.issue_status_xml_owner_mode = issue_status_xml_owner_mode
        self.issue_status_xml_owner_token = (
            issue_status_xml_owner_token if issue_status_xml_owner_mode else None
        )
        self.tracker_xml_database = tracker_xml_database
        self.tracker_xml_owner_mode = tracker_xml_owner_mode
        self.tracker_xml_owner_token = tracker_xml_owner_token if tracker_xml_owner_mode else None
        self.roles_xml_database = roles_xml_database
        self.roles_xml_owner_mode = roles_xml_owner_mode
        self.roles_xml_owner_token = roles_xml_owner_token if roles_xml_owner_mode else None
        self.queries_xml_database = queries_xml_database
        self.queries_xml_owner_mode = queries_xml_owner_mode
        self.queries_xml_owner_token = (
            queries_xml_owner_token if queries_xml_owner_mode else None
        )
        self.projects_xml_database = projects_xml_database
        self.projects_xml_owner_mode = projects_xml_owner_mode
        self.projects_xml_owner_token = (
            projects_xml_owner_token if projects_xml_owner_mode else None
        )
        self.project_detail_xml_database = project_detail_xml_database
        self.project_detail_xml_owner_mode = project_detail_xml_owner_mode
        self.project_detail_xml_owner_token = (
            project_detail_xml_owner_token if project_detail_xml_owner_mode else None
        )
        self.news_detail_xml_database = news_detail_xml_database
        self.news_detail_xml_owner_mode = news_detail_xml_owner_mode
        self.news_detail_xml_owner_token = (
            news_detail_xml_owner_token if news_detail_xml_owner_mode else None
        )
        self.project_news_index_xml_database = project_news_index_xml_database
        self.project_news_index_xml_owner_mode = project_news_index_xml_owner_mode
        self.project_news_index_xml_owner_token = (
            project_news_index_xml_owner_token if project_news_index_xml_owner_mode else None
        )
        self.news_global_index_xml_database = news_global_index_xml_database
        self.news_global_index_xml_owner_mode = news_global_index_xml_owner_mode
        self.news_global_index_xml_owner_token = (
            news_global_index_xml_owner_token if news_global_index_xml_owner_mode else None
        )
        self.project_versions_index_xml_database = project_versions_index_xml_database
        self.project_versions_index_xml_owner_mode = project_versions_index_xml_owner_mode
        self.project_versions_index_xml_owner_token = (
            project_versions_index_xml_owner_token if project_versions_index_xml_owner_mode else None
        )
        self.project_files_index_xml_database = project_files_index_xml_database
        self.project_files_index_xml_owner_mode = project_files_index_xml_owner_mode
        self.project_files_index_xml_owner_token = (
            project_files_index_xml_owner_token if project_files_index_xml_owner_mode else None
        )
        self.project_documents_index_xml_database = project_documents_index_xml_database
        self.project_documents_index_xml_owner_mode = project_documents_index_xml_owner_mode
        self.project_documents_index_xml_owner_token = (
            project_documents_index_xml_owner_token
            if project_documents_index_xml_owner_mode else None
        )
        self.document_detail_xml_database = document_detail_xml_database
        self.document_detail_xml_owner_mode = document_detail_xml_owner_mode
        self.document_detail_xml_owner_token = (
            document_detail_xml_owner_token if document_detail_xml_owner_mode else None
        )
        self.version_detail_xml_database = version_detail_xml_database
        self.version_detail_xml_owner_mode = version_detail_xml_owner_mode
        self.version_detail_xml_owner_token = (
            version_detail_xml_owner_token if version_detail_xml_owner_mode else None
        )
        self.issue_relation_detail_xml_database = issue_relation_detail_xml_database
        self.issue_relation_detail_xml_owner_mode = issue_relation_detail_xml_owner_mode
        self.issue_relation_detail_xml_owner_token = (
            issue_relation_detail_xml_owner_token if issue_relation_detail_xml_owner_mode else None
        )
        self.issue_relations_index_xml_database = issue_relations_index_xml_database
        self.issue_relations_index_xml_owner_mode = issue_relations_index_xml_owner_mode
        self.issue_relations_index_xml_owner_token = (
            issue_relations_index_xml_owner_token if issue_relations_index_xml_owner_mode else None
        )
        self.issue_category_detail_xml_database = issue_category_detail_xml_database
        self.issue_category_detail_xml_owner_mode = issue_category_detail_xml_owner_mode
        self.issue_category_detail_xml_owner_token = (
            issue_category_detail_xml_owner_token if issue_category_detail_xml_owner_mode else None
        )
        self.issue_categories_index_xml_database = issue_categories_index_xml_database
        self.issue_categories_index_xml_owner_mode = issue_categories_index_xml_owner_mode
        self.issue_categories_index_xml_owner_token = (
            issue_categories_index_xml_owner_token if issue_categories_index_xml_owner_mode else None
        )
        self.role_detail_xml_database = role_detail_xml_database
        self.role_detail_xml_owner_mode = role_detail_xml_owner_mode
        self.role_detail_xml_owner_token = (
            role_detail_xml_owner_token if role_detail_xml_owner_mode else None
        )
        self.trackers_database = trackers_database
        self.trackers_owner_mode = trackers_owner_mode
        self.trackers_owner_token = trackers_owner_token if trackers_owner_mode else None
        self.issue_priorities_database = issue_priorities_database
        self.issue_priorities_owner_mode = issue_priorities_owner_mode
        self.issue_priorities_xml_database = issue_priorities_xml_database
        self.issue_priorities_xml_owner_mode = issue_priorities_xml_owner_mode
        self.issue_priorities_xml_owner_token = (
            issue_priorities_xml_owner_token if issue_priorities_xml_owner_mode else None
        )
        self.document_categories_xml_database = document_categories_xml_database
        self.document_categories_xml_owner_mode = document_categories_xml_owner_mode
        self.document_categories_xml_owner_token = (
            document_categories_xml_owner_token if document_categories_xml_owner_mode else None
        )
        self.time_entry_activities_xml_database = time_entry_activities_xml_database
        self.time_entry_activities_xml_owner_mode = time_entry_activities_xml_owner_mode
        self.time_entry_activities_xml_owner_token = (
            time_entry_activities_xml_owner_token if time_entry_activities_xml_owner_mode else None
        )
        self.issue_priorities_owner_token = (
            issue_priorities_owner_token if issue_priorities_owner_mode else None
        )
        self.time_entry_activities_database = time_entry_activities_database
        self.time_entry_activities_owner_mode = time_entry_activities_owner_mode
        self.time_entry_activities_owner_token = (
            time_entry_activities_owner_token if time_entry_activities_owner_mode else None
        )
        self.document_categories_database = document_categories_database
        self.document_categories_owner_mode = document_categories_owner_mode
        self.document_categories_owner_token = (
            document_categories_owner_token if document_categories_owner_mode else None
        )
        self.issue_categories_database = issue_categories_database
        self.issue_categories_owner_mode = issue_categories_owner_mode
        self.issue_categories_owner_token = (
            issue_categories_owner_token if issue_categories_owner_mode else None
        )
        self.issue_category_detail_database = issue_category_detail_database
        self.issue_category_detail_owner_mode = issue_category_detail_owner_mode
        self.issue_category_detail_owner_token = (
            issue_category_detail_owner_token if issue_category_detail_owner_mode else None
        )
        self.roles_database = roles_database
        self.roles_owner_mode = roles_owner_mode
        self.roles_owner_token = roles_owner_token if roles_owner_mode else None
        self.role_detail_database = role_detail_database
        self.role_detail_owner_mode = role_detail_owner_mode
        self.role_detail_owner_token = (
            role_detail_owner_token if role_detail_owner_mode else None
        )
        self.versions_database = versions_database
        self.versions_owner_mode = versions_owner_mode
        self.versions_owner_token = versions_owner_token if versions_owner_mode else None
        self.version_detail_database = version_detail_database
        self.version_detail_owner_mode = version_detail_owner_mode
        self.version_detail_owner_token = (
            version_detail_owner_token if version_detail_owner_mode else None
        )
        self.time_entry_detail_database = time_entry_detail_database
        self.time_entry_detail_owner_mode = time_entry_detail_owner_mode
        self.time_entry_detail_owner_token = (
            time_entry_detail_owner_token if time_entry_detail_owner_mode else None
        )
        self.membership_detail_database = membership_detail_database
        self.membership_detail_owner_mode = membership_detail_owner_mode
        self.membership_detail_owner_token = (
            membership_detail_owner_token if membership_detail_owner_mode else None
        )
        self.memberships_index_database = memberships_index_database
        self.memberships_index_owner_mode = memberships_index_owner_mode
        self.memberships_index_owner_token = (
            memberships_index_owner_token if memberships_index_owner_mode else None
        )
        self.queries_index_database = queries_index_database
        self.queries_index_owner_mode = queries_index_owner_mode
        self.queries_index_owner_token = (
            queries_index_owner_token if queries_index_owner_mode else None
        )
        self.empty_search_database = empty_search_database
        self.empty_search_owner_mode = empty_search_owner_mode
        self.empty_search_owner_token = (
            empty_search_owner_token if empty_search_owner_mode else None
        )
        self.users_detail_database = users_detail_database
        self.users_detail_owner_mode = users_detail_owner_mode
        self.users_detail_owner_token = (
            users_detail_owner_token if users_detail_owner_mode else None
        )
        self.my_account_database = my_account_database
        self.my_account_owner_mode = my_account_owner_mode
        self.my_account_owner_token = (
            my_account_owner_token if my_account_owner_mode else None
        )
        self.wiki_index_xml_database = wiki_index_xml_database
        self.wiki_index_xml_owner_mode = wiki_index_xml_owner_mode
        self.wiki_index_xml_owner_token = (
            wiki_index_xml_owner_token if wiki_index_xml_owner_mode else None
        )
        self.wiki_index_database = wiki_index_database
        self.wiki_index_owner_mode = wiki_index_owner_mode
        self.wiki_index_owner_token = (
            wiki_index_owner_token if wiki_index_owner_mode else None
        )
        self.wiki_private_index_database = wiki_private_index_database
        self.wiki_private_index_owner_mode = wiki_private_index_owner_mode
        self.wiki_private_index_owner_token = (
            wiki_private_index_owner_token if wiki_private_index_owner_mode else None
        )
        self.wiki_detail_database = wiki_detail_database
        self.wiki_detail_owner_mode = wiki_detail_owner_mode
        self.wiki_detail_owner_token = (
            wiki_detail_owner_token if wiki_detail_owner_mode else None
        )
        self.wiki_revision_database = wiki_revision_database
        self.wiki_revision_owner_mode = wiki_revision_owner_mode
        self.wiki_revision_owner_token = (
            wiki_revision_owner_token if wiki_revision_owner_mode else None
        )
        self.groups_database = groups_database
        self.groups_owner_mode = groups_owner_mode
        self.groups_owner_token = groups_owner_token if groups_owner_mode else None
        self.group_detail_database = group_detail_database
        self.group_detail_owner_mode = group_detail_owner_mode
        self.group_detail_owner_token = (
            group_detail_owner_token if group_detail_owner_mode else None
        )
        self.documents_database = documents_database
        self.documents_owner_mode = documents_owner_mode
        self.documents_owner_token = documents_owner_token if documents_owner_mode else None
        self.document_detail_database = document_detail_database
        self.document_detail_owner_mode = document_detail_owner_mode
        self.document_detail_owner_token = (
            document_detail_owner_token if document_detail_owner_mode else None
        )
        self.news_detail_database = news_detail_database
        self.news_detail_owner_mode = news_detail_owner_mode
        self.news_detail_owner_token = news_detail_owner_token if news_detail_owner_mode else None
        self.news_index_database = news_index_database
        self.news_index_owner_mode = news_index_owner_mode
        self.news_index_owner_token = news_index_owner_token if news_index_owner_mode else None
        self.issue_relations_database = issue_relations_database
        self.issue_relations_owner_mode = issue_relations_owner_mode
        self.issue_relations_owner_token = (
            issue_relations_owner_token if issue_relations_owner_mode else None
        )
        self.issue_relation_detail_database = issue_relation_detail_database
        self.issue_relation_detail_owner_mode = issue_relation_detail_owner_mode
        self.issue_relation_detail_owner_token = (
            issue_relation_detail_owner_token if issue_relation_detail_owner_mode else None
        )
        self._owned_json_routes = {}
        if my_account_owner_mode:
            self._owned_json_routes[MY_ACCOUNT_JSON_PATH] = OwnedJSONRoute(
                "my_account", MY_ACCOUNT_PREFLIGHT_HEADER,
                my_account_owner_token, my_account_database, my_account_json,
            )
        if roles_owner_mode:
            self._owned_json_routes[ROLES_JSON_PATH] = OwnedJSONRoute(
                "roles", ROLES_PREFLIGHT_HEADER, roles_owner_token,
                roles_database, roles_json,
            )
        if groups_owner_mode:
            self._owned_json_routes[GROUPS_JSON_PATH] = OwnedJSONRoute(
                "groups", GROUPS_PREFLIGHT_HEADER,
                groups_owner_token, groups_database, groups_json,
            )
        if queries_index_owner_mode:
            self._owned_json_routes[QUERIES_INDEX_JSON_PATH] = OwnedJSONRoute(
                "queries_index", QUERIES_INDEX_PREFLIGHT_HEADER,
                queries_index_owner_token, queries_index_database, queries_index_json,
            )
        if issue_index_owner_mode:
            self._owned_json_routes[ISSUE_INDEX_JSON_PATH] = OwnedJSONRoute(
                "issue_index", ISSUE_INDEX_PREFLIGHT_HEADER,
                issue_index_owner_token, issue_index_database,
                issue_index_certified_json,
            )
        if time_entry_index_owner_mode:
            self._owned_json_routes[TIME_ENTRY_INDEX_JSON_PATH] = OwnedJSONRoute(
                "time_entry_index", TIME_ENTRY_INDEX_PREFLIGHT_HEADER,
                time_entry_index_owner_token, time_entry_index_database,
                time_entry_index_certified_json,
            )
        if news_global_index_owner_mode:
            self._owned_json_routes[NEWS_GLOBAL_INDEX_JSON_PATH] = OwnedJSONRoute(
                "news_global_index", NEWS_GLOBAL_INDEX_PREFLIGHT_HEADER,
                news_global_index_owner_token, news_global_index_database,
                news_global_index_certified_json,
            )
        if empty_search_owner_mode:
            self._owned_json_routes[EMPTY_SEARCH_JSON_PATH] = OwnedJSONRoute(
                "empty_search", EMPTY_SEARCH_PREFLIGHT_HEADER,
                empty_search_owner_token, empty_search_database, empty_search_json,
            )
        self.project_promotions = 0
        self.project_owned_responses = 0
        self.projects_index_owned_responses = 0
        self.custom_fields_index_owned_responses = 0
        self.users_index_owned_responses = 0
        self.issue_promotions = 0
        self.issue_detail_owned_responses = 0
        self.issue_index_owned_responses = 0
        self.project_issue_index_owned_responses = 0
        self.time_entry_index_owned_responses = 0
        self.files_index_owned_responses = 0
        self.attachment_metadata_owned_responses = 0
        self.news_global_index_owned_responses = 0
        self.issue_status_promotions = 0
        self.issue_status_owned_responses = 0
        self.issue_status_xml_owned_responses = 0
        self.tracker_xml_owned_responses = 0
        self.roles_xml_owned_responses = 0
        self.queries_xml_owned_responses = 0
        self.projects_xml_owned_responses = 0
        self.project_detail_xml_owned_responses = 0
        self.news_detail_xml_owned_responses = 0
        self.project_news_index_xml_owned_responses = 0
        self.news_global_index_xml_owned_responses = 0
        self.project_versions_index_xml_owned_responses = 0
        self.project_files_index_xml_owned_responses = 0
        self.project_documents_index_xml_owned_responses = 0
        self.document_detail_xml_owned_responses = 0
        self.version_detail_xml_owned_responses = 0
        self.issue_relation_detail_xml_owned_responses = 0
        self.issue_relations_index_xml_owned_responses = 0
        self.issue_category_detail_xml_owned_responses = 0
        self.issue_categories_index_xml_owned_responses = 0
        self.wiki_index_xml_owned_responses = 0
        self.role_detail_xml_owned_responses = 0
        self.trackers_promotions = 0
        self.trackers_owned_responses = 0
        self.issue_priorities_promotions = 0
        self.issue_priorities_owned_responses = 0
        self.issue_priorities_xml_owned_responses = 0
        self.document_categories_xml_owned_responses = 0
        self.time_entry_activities_xml_owned_responses = 0
        self.time_entry_activities_promotions = 0
        self.time_entry_activities_owned_responses = 0
        self.document_categories_promotions = 0
        self.document_categories_owned_responses = 0
        self.issue_categories_owned_responses = 0
        self.issue_category_detail_owned_responses = 0
        self.roles_owned_responses = 0
        self.role_detail_owned_responses = 0
        self.versions_owned_responses = 0
        self.version_detail_owned_responses = 0
        self.time_entry_detail_owned_responses = 0
        self.membership_detail_owned_responses = 0
        self.memberships_index_owned_responses = 0
        self.queries_index_owned_responses = 0
        self.empty_search_owned_responses = 0
        self.users_detail_owned_responses = 0
        self.my_account_owned_responses = 0
        self.wiki_index_owned_responses = 0
        self.wiki_private_index_owned_responses = 0
        self.wiki_detail_owned_responses = 0
        self.wiki_revision_owned_responses = 0
        self.groups_promotions = 0
        self.groups_owned_responses = 0
        self.group_detail_owned_responses = 0
        self.documents_owned_responses = 0
        self.document_detail_owned_responses = 0
        self.news_detail_owned_responses = 0
        self.news_index_owned_responses = 0
        self.issue_relations_owned_responses = 0
        self.issue_relation_detail_owned_responses = 0
        self._http_slots = asyncio.Semaphore(self.limits.http_connections)
        self._websocket_slots = asyncio.Semaphore(self.limits.websocket_connections)

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") == "lifespan":
            await self._lifespan(receive, send)
        elif scope.get("type") == "http":
            response_started = False

            async def send_with_date(message: dict) -> None:
                nonlocal response_started
                if message["type"] == "http.response.start":
                    headers = list(message.get("headers", ()))
                    if not any(name.lower() == b"date" for name, _ in headers):
                        headers.append((b"date", formatdate(usegmt=True).encode("ascii")))
                    if (
                        len(headers) > self.limits.header_count
                        or any(len(value) > self.limits.header_value_bytes
                               for _, value in headers)
                        or sum(len(name) + len(value) for name, value in headers)
                        > self.limits.header_total_bytes
                    ):
                        raise ProxyUpstreamError
                    message = {**message, "headers": headers}
                await send(message)
                if message["type"] == "http.response.start":
                    response_started = True

            try:
                await self._http(scope, receive, send_with_date)
            except ProxyUpstreamError:
                if response_started:
                    raise
                await self._respond(send_with_date, 502)
        elif scope.get("type") == "websocket":
            await self._websocket(scope, receive, send)

    @staticmethod
    async def _lifespan(receive: Any, send: Any) -> None:
        while True:
            event = await receive()
            if event["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif event["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return

    def _target(self, scope: dict) -> bytes:
        path = scope.get("raw_path")
        query = scope.get("query_string", b"")
        if (
            not isinstance(path, bytes)
            or not path.startswith(b"/")
            or not isinstance(query, bytes)
            or len(path) + len(query) > self.limits.target_bytes
            or any(byte in path + query for byte in b"\x00\r\n#")
            or b"?" in path
            or not (path + query).isascii()
        ):
            raise ProxyClientError(400)
        target = path + (b"?" + query if query else b"")
        try:
            normalized = (
                httpx.URL("http://" + self.public_host.decode("ascii"))
                .copy_with(raw_path=target)
                .raw_path
            )
        except ValueError as exc:
            raise ProxyClientError(400) from exc
        if normalized != target:
            raise ProxyClientError(400)
        return target

    def _headers(self, scope: dict) -> list[tuple[bytes, bytes]]:
        pairs = scope.get("headers")
        if (
            not isinstance(pairs, (list, tuple))
            or len(pairs) > self.limits.header_count
        ):
            raise ProxyClientError(400)
        result = []
        seen_framing = set()
        total = 0
        for pair in pairs:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ProxyClientError(400)
            name, value = pair
            if (
                not isinstance(name, bytes)
                or not isinstance(value, bytes)
                or not HEADER_NAME.fullmatch(name)
                or len(value) > self.limits.header_value_bytes
                or any(byte in value for byte in b"\x00\r\n")
            ):
                raise ProxyClientError(400)
            lower = name.lower()
            if lower in FRAMING_HEADERS:
                if lower in seen_framing:
                    raise ProxyClientError(400)
                seen_framing.add(lower)
            total += len(name) + len(value)
            if total > self.limits.header_total_bytes:
                raise ProxyClientError(431)
            result.append((lower, value))
        host = [value for name, value in result if name == b"host"]
        if len(host) != 1 or host[0].lower() != self.public_host:
            raise ProxyClientError(400)
        return result

    @staticmethod
    def _peer(scope: dict) -> bytes:
        client = scope.get("client")
        if (
            not isinstance(client, (list, tuple))
            or not client
            or not isinstance(client[0], str)
        ):
            raise ProxyClientError(503)
        try:
            return str(ipaddress.ip_address(client[0])).encode("ascii")
        except ValueError as exc:
            raise ProxyClientError(503) from exc

    def _forward_headers(
        self,
        headers: list[tuple[bytes, bytes]],
        peer: bytes,
        *,
        websocket: bool = False,
    ) -> list[tuple[bytes, bytes]]:
        connection_names = set()
        for name, value in headers:
            if name == b"connection":
                connection_names.update(
                    token.strip().lower() for token in value.split(b",")
                )
        if connection_names & {b"host", b"content-length"}:
            raise ProxyClientError(400)
        if any(name == b"transfer-encoding" for name, _ in headers) and any(
            name == b"content-length" for name, _ in headers
        ):
            raise ProxyClientError(400)
        if any(
            name == b"transfer-encoding" and value.lower() != b"chunked"
            for name, value in headers
        ):
            raise ProxyClientError(400)
        skipped = HOP_HEADERS | connection_names | {b"expect", b"host"}
        if websocket:
            skipped |= WEBSOCKET_HANDSHAKE_HEADERS | {
                b"content-length",
                b"content-type",
            }
        result = [
            (name, value)
            for name, value in headers
            if name not in skipped
            and name != b"forwarded"
            and not name.startswith(b"x-forwarded-")
            and name not in {b"x-real-ip", b"x-original-url", b"x-rewrite-url"}
            and not name.startswith(b"x-redmine-git-host-")
            and not name.startswith(FILES_INDEX_PREFIX)
            and not name.startswith(ATTACHMENT_METADATA_PREFIX)
            and not name.startswith(PROJECT_ISSUE_INDEX_PREFIX)
            and not name.startswith(MY_ACCOUNT_PREFIX)
            and not name.startswith(ISSUE_STATUS_JSON_PREFIX)
            and not name.startswith(ISSUE_STATUS_XML_PREFIX)
            and not name.startswith(TRACKER_XML_PREFIX)
            and not name.startswith(TRACKER_JSON_PREFIX)
            and not name.startswith(b"x-redmine-python-")
            and name not in OWNER_PREFLIGHT_HEADERS
            and not name.startswith(NEWS_GLOBAL_INDEX_HEADER_PREFIX)
        ]
        port = (
            self.public_host.rsplit(b":", 1)[1] if b":" in self.public_host else b"443"
        )
        result.extend(
            [
                (b"host", self.public_host),
                (b"x-forwarded-proto", b"https"),
                (b"x-forwarded-host", self.public_host),
                (b"x-forwarded-port", port),
                (b"x-forwarded-for", peer),
            ]
        )
        return result

    def _require_private_socket(self) -> None:
        parent = self.puma_socket.parent.lstat()
        details = self.puma_socket.lstat()
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.geteuid()
            or parent.st_mode & 0o077
            or not stat.S_ISSOCK(details.st_mode)
            or details.st_uid != os.geteuid()
            or details.st_mode & 0o077
        ):
            raise OSError("Puma socket and parent must be private and process-owned")

    def _http_transport(self) -> httpx.AsyncBaseTransport:
        if self._http_puma_child is not None:
            return SupervisedPumaTransport(self.puma_socket, self._http_puma_child)
        return httpx.AsyncHTTPTransport(uds=str(self.puma_socket), trust_env=False)

    def _owner_admitted(self) -> bool:
        return False

    def _supervised_reference_request(
        self, headers: list[tuple[bytes, bytes]], media_type: bytes,
    ) -> bool:
        return False

    def _verify_supervised_peer(self) -> None:
        """The supervised front checks the peer again before sending Python bytes."""

    @staticmethod
    async def _slot(semaphore: asyncio.Semaphore) -> None:
        try:
            await asyncio.wait_for(semaphore.acquire(), SOCKET_WAIT_SECONDS)
        except TimeoutError as exc:
            raise ProxyClientError(503) from exc

    @staticmethod
    async def _respond(send: Any, status: int) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-length", b"0"), (b"cache-control", b"no-store")],
            }
        )
        await send({"type": "http.response.body", "body": b""})

    async def _first_body(
        self, receive: Any, deadline: float
    ) -> tuple[bytes, bool] | None:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise ProxyClientError(408)
        try:
            event = await asyncio.wait_for(receive(), remaining)
        except TimeoutError as exc:
            raise ProxyClientError(408) from exc
        if not isinstance(event, dict):
            raise ProxyClientError(400)
        if event.get("type") == "http.disconnect":
            return None
        if event.get("type") != "http.request":
            raise ProxyClientError(400)
        body = event.get("body", b"")
        more = event.get("more_body", False)
        if not isinstance(body, bytes) or not isinstance(more, bool):
            raise ProxyClientError(400)
        if len(body) > self.limits.request_bytes:
            raise ProxyClientError(413)
        return body, more

    def _issue_status_json_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if not self.issue_status_owner_mode or (
            method != "GET" or target != ISSUE_STATUSES_JSON_PATH
            or path != "/issue_statuses.json" or body or more
        ):
            return False
        return not any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        )

    @staticmethod
    def _issue_status_json_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            ISSUE_STATUS_JSON_PREFLIGHT_HEADER,
            ISSUE_STATUS_JSON_ANONYMOUS_ID_HEADER,
            ISSUE_STATUS_JSON_COUNT_HEADER,
            ISSUE_STATUS_JSON_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        anonymous = values[ISSUE_STATUS_JSON_ANONYMOUS_ID_HEADER]
        count = values[ISSUE_STATUS_JSON_COUNT_HEADER]
        digest = values[ISSUE_STATUS_JSON_DIGEST_HEADER]
        if (
            values[ISSUE_STATUS_JSON_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or int(anonymous) > 2**63 - 1
            or re.fullmatch(rb"0|[1-9][0-9]{0,2}", count) is None
            or int(count) > 256
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), int(count), digest.decode("ascii")

    def _issue_status_json_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name, value) for name, value in headers
            if name not in OWNER_REPLACED_HEADERS
            and not name.startswith(b"x-redmine-python-")
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _issue_status_json_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(ISSUE_STATUS_JSON_PREFLIGHT_HEADER, self.issue_status_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(ISSUE_STATUS_JSON_PREFIX) for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._issue_status_json_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    issue_status_approved_json, self.issue_status_database,
                    expected_anonymous_id=first[0], expected_count=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except Exception as exc:
            raise ProxyUpstreamError from exc
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(ISSUE_STATUS_JSON_PREFIX) for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._issue_status_json_approval(second_status, second_raw, second_body)
        headers = self._issue_status_json_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        self._verify_supervised_peer()
        return 200, headers, body, True

    def _issue_status_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if not self.issue_status_xml_owner_mode or (
            method != "GET" or target != ISSUE_STATUS_XML_PATH
            or path != "/issue_statuses.xml" or body or more
        ):
            return False
        return not any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        )

    @staticmethod
    def _issue_status_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            ISSUE_STATUS_XML_PREFLIGHT_HEADER,
            ISSUE_STATUS_XML_ANONYMOUS_ID_HEADER,
            ISSUE_STATUS_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 3
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        anonymous = values[ISSUE_STATUS_XML_ANONYMOUS_ID_HEADER]
        digest = values[ISSUE_STATUS_XML_DIGEST_HEADER]
        if (
            values[ISSUE_STATUS_XML_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or int(anonymous) > 2**63 - 1
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), digest.decode("ascii")

    def _issue_status_xml_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name, value) for name, value in headers
            if name not in OWNER_REPLACED_HEADERS
            and not name.startswith(b"x-redmine-python-")
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/xml; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _issue_status_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(ISSUE_STATUS_XML_PREFLIGHT_HEADER, self.issue_status_xml_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(ISSUE_STATUS_XML_PREFIX) for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._issue_status_xml_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    issue_status_xml, self.issue_status_xml_database,
                    expected_anonymous_id=first[0], expected_digest=first[1],
                ), timeout=read_budget,
            )
        except (IssueStatusXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(ISSUE_STATUS_XML_PREFIX) for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._issue_status_xml_approval(second_status, second_raw, second_body)
        headers = self._issue_status_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        self._verify_supervised_peer()
        return 200, headers, body, True

    def _tracker_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if not self.tracker_xml_owner_mode or (
            method != "GET" or target != TRACKER_XML_PATH
            or path != "/trackers.xml" or body or more
        ):
            return False
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return False
        return not any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        )

    @staticmethod
    def _tracker_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            TRACKER_XML_PREFLIGHT_HEADER,
            TRACKER_XML_ANONYMOUS_ID_HEADER,
            TRACKER_XML_COUNT_HEADER,
            TRACKER_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        anonymous = values[TRACKER_XML_ANONYMOUS_ID_HEADER]
        count = values[TRACKER_XML_COUNT_HEADER]
        digest = values[TRACKER_XML_DIGEST_HEADER]
        if (
            values[TRACKER_XML_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or int(anonymous) > 2**63 - 1
            or re.fullmatch(rb"(0|[1-9][0-9]{0,2})", count) is None
            or int(count) > 256
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), int(count), digest.decode("ascii")

    def _tracker_xml_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name, value) for name, value in headers
            if name not in OWNER_REPLACED_HEADERS
            and not name.startswith(b"x-redmine-python-")
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/xml; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _tracker_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(TRACKER_XML_PREFLIGHT_HEADER, self.tracker_xml_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(TRACKER_XML_PREFIX) for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._tracker_xml_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    tracker_xml, self.tracker_xml_database,
                    expected_anonymous_id=first[0], expected_count=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except (TrackerXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(TRACKER_XML_PREFIX) for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._tracker_xml_approval(second_status, second_raw, second_body)
        headers = self._tracker_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        self._verify_supervised_peer()
        return 200, headers, body, True

    def _roles_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if not self.roles_xml_owner_mode or (
            method != "GET" or target != ROLES_XML_PATH
            or path != "/roles.xml" or body or more
        ):
            return False
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return False
        return not any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        )

    @staticmethod
    def _roles_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            ROLES_XML_PREFLIGHT_HEADER,
            ROLES_XML_ANONYMOUS_ID_HEADER,
            ROLES_XML_COUNT_HEADER,
            ROLES_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        anonymous = values[ROLES_XML_ANONYMOUS_ID_HEADER]
        count = values[ROLES_XML_COUNT_HEADER]
        digest = values[ROLES_XML_DIGEST_HEADER]
        if (
            values[ROLES_XML_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or int(anonymous) > 2**63 - 1
            or re.fullmatch(rb"(0|[1-9][0-9]{0,2})", count) is None
            or int(count) > 256
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), int(count), digest.decode("ascii")

    def _roles_xml_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name, value) for name, value in headers
            if name not in OWNER_REPLACED_HEADERS
            and not name.startswith(b"x-redmine-python-")
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/xml; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _roles_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(ROLES_XML_PREFLIGHT_HEADER, self.roles_xml_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._roles_xml_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    roles_xml, self.roles_xml_database,
                    expected_anonymous_id=first[0], expected_count=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except (RolesXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._roles_xml_approval(second_status, second_raw, second_body)
        headers = self._roles_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _queries_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if not self.queries_xml_owner_mode or (
            method != "GET" or target != QUERIES_XML_PATH
            or path != "/queries.xml" or body or more
        ):
            return False
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return False
        return not any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        )

    @staticmethod
    def _queries_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            QUERIES_XML_PREFLIGHT_HEADER,
            QUERIES_XML_ANONYMOUS_ID_HEADER,
            QUERIES_XML_COUNT_HEADER,
            QUERIES_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        anonymous = values[QUERIES_XML_ANONYMOUS_ID_HEADER]
        count = values[QUERIES_XML_COUNT_HEADER]
        digest = values[QUERIES_XML_DIGEST_HEADER]
        if (
            values[QUERIES_XML_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or int(anonymous) > 2**63 - 1
            or re.fullmatch(rb"(0|[1-9][0-9]{0,2})", count) is None
            or int(count) > 25
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), int(count), digest.decode("ascii")

    def _queries_xml_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name, value) for name, value in headers
            if name not in OWNER_REPLACED_HEADERS
            and not name.startswith(b"x-redmine-python-")
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/xml; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _queries_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(QUERIES_XML_PREFLIGHT_HEADER, self.queries_xml_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._queries_xml_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    queries_xml, self.queries_xml_database,
                    expected_anonymous_id=first[0], expected_count=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except (QueriesXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._queries_xml_approval(second_status, second_raw, second_body)
        headers = self._queries_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _projects_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if not self.projects_xml_owner_mode or (
            method != "GET" or target != PROJECTS_XML_PATH
            or path != "/projects.xml" or body or more
        ):
            return False
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return False
        return not any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        )

    @staticmethod
    def _projects_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            PROJECTS_XML_PREFLIGHT_HEADER,
            PROJECTS_XML_IDS_HEADER,
            PROJECTS_XML_COUNT_HEADER,
            PROJECTS_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        ids_raw = values[PROJECTS_XML_IDS_HEADER]
        count = values[PROJECTS_XML_COUNT_HEADER]
        digest = values[PROJECTS_XML_DIGEST_HEADER]
        if (
            values[PROJECTS_XML_PREFLIGHT_HEADER] != b"approved"
            or not 1 <= len(ids_raw) <= 499
            or re.fullmatch(rb"(0|[1-9][0-9]{0,2})", count) is None
            or int(count) > 25
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        if ids_raw == b"0":
            ids = ()
        else:
            tokens = ids_raw.split(b",")
            if len(tokens) > 25 or any(
                OWNER_APPROVED_ID.fullmatch(token) is None
                or int(token) > 2**63 - 1 for token in tokens
            ):
                return None
            ids = tuple(map(int, tokens))
        if len(ids) != int(count) or len(set(ids)) != len(ids):
            return None
        return ids, int(count), digest.decode("ascii")

    def _projects_xml_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name, value) for name, value in headers
            if name not in OWNER_REPLACED_HEADERS
            and not name.startswith(b"x-redmine-python-")
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/xml; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _projects_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(PROJECTS_XML_PREFLIGHT_HEADER, self.projects_xml_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._projects_xml_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    projects_xml, self.projects_xml_database,
                    expected_ids=first[0], expected_count=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except (ProjectsXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._projects_xml_approval(second_status, second_raw, second_body)
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _project_detail_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> int | None:
        if not self.project_detail_xml_owner_mode or method != "GET" or body or more:
            return None
        match = PROJECT_DETAIL_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        project_id = int(match.group(1))
        if project_id > 2**63 - 1:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return project_id

    @staticmethod
    def _project_detail_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
        project_id: int,
    ) -> str | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            PROJECT_DETAIL_XML_PREFLIGHT_HEADER,
            PROJECT_DETAIL_XML_ID_HEADER,
            PROJECT_DETAIL_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 3
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        if (
            values[PROJECT_DETAIL_XML_PREFLIGHT_HEADER] != b"approved"
            or values[PROJECT_DETAIL_XML_ID_HEADER] != str(project_id).encode("ascii")
            or OWNER_APPROVED_DIGEST.fullmatch(values[PROJECT_DETAIL_XML_DIGEST_HEADER]) is None
        ):
            return None
        return values[PROJECT_DETAIL_XML_DIGEST_HEADER].decode("ascii")

    async def _project_detail_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        project_id: int,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(PROJECT_DETAIL_XML_PREFLIGHT_HEADER, self.project_detail_xml_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._project_detail_xml_approval(
            first_status, first_raw, first_body, project_id,
        )
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    project_detail_xml, self.project_detail_xml_database,
                    project_id=project_id, expected_digest=first,
                    expected_host=self.public_host.decode("ascii"),
                ), timeout=read_budget,
            )
        except (ProjectDetailXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._project_detail_xml_approval(
            second_status, second_raw, second_body, project_id,
        )
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _news_detail_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> int | None:
        if not self.news_detail_xml_owner_mode or method != "GET" or body or more:
            return None
        match = NEWS_DETAIL_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        news_id = int(match.group(1))
        if news_id > 2**63 - 1:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return news_id

    @staticmethod
    def _news_detail_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
        news_id: int,
    ) -> str | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            NEWS_DETAIL_XML_PREFLIGHT_HEADER,
            NEWS_DETAIL_XML_ID_HEADER,
            NEWS_DETAIL_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 3
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        if (
            values[NEWS_DETAIL_XML_PREFLIGHT_HEADER] != b"approved"
            or values[NEWS_DETAIL_XML_ID_HEADER] != str(news_id).encode("ascii")
            or OWNER_APPROVED_DIGEST.fullmatch(values[NEWS_DETAIL_XML_DIGEST_HEADER]) is None
        ):
            return None
        return values[NEWS_DETAIL_XML_DIGEST_HEADER].decode("ascii")

    async def _news_detail_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        news_id: int,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(NEWS_DETAIL_XML_PREFLIGHT_HEADER, self.news_detail_xml_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._news_detail_xml_approval(
            first_status, first_raw, first_body, news_id,
        )
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    news_detail_xml, self.news_detail_xml_database,
                    news_id=news_id, expected_digest=first,
                    expected_host=self.public_host.decode("ascii"),
                ), timeout=read_budget,
            )
        except (NewsDetailXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._news_detail_xml_approval(
            second_status, second_raw, second_body, news_id,
        )
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _project_news_index_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> int | None:
        if not self.project_news_index_xml_owner_mode or method != "GET" or body or more:
            return None
        match = PROJECT_NEWS_INDEX_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        project_id = int(match.group(1))
        if project_id > 2**63 - 1:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return project_id

    @staticmethod
    def _project_news_index_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
        project_id: int,
    ) -> str | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            PROJECT_NEWS_INDEX_XML_PREFLIGHT_HEADER,
            PROJECT_NEWS_INDEX_XML_ID_HEADER,
            PROJECT_NEWS_INDEX_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 3
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        if (
            values[PROJECT_NEWS_INDEX_XML_PREFLIGHT_HEADER] != b"approved"
            or values[PROJECT_NEWS_INDEX_XML_ID_HEADER] != str(project_id).encode("ascii")
            or OWNER_APPROVED_DIGEST.fullmatch(values[PROJECT_NEWS_INDEX_XML_DIGEST_HEADER]) is None
        ):
            return None
        return values[PROJECT_NEWS_INDEX_XML_DIGEST_HEADER].decode("ascii")

    async def _project_news_index_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        project_id: int,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(PROJECT_NEWS_INDEX_XML_PREFLIGHT_HEADER, self.project_news_index_xml_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._project_news_index_xml_approval(
            first_status, first_raw, first_body, project_id,
        )
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    project_news_index_xml, self.project_news_index_xml_database,
                    project_id=project_id, expected_digest=first,
                    expected_host=self.public_host.decode("ascii"),
                ), timeout=read_budget,
            )
        except (ProjectNewsIndexXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._project_news_index_xml_approval(
            second_status, second_raw, second_body, project_id,
        )
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _news_global_index_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if (not self.news_global_index_xml_owner_mode or method != "GET"
                or body or more or target != NEWS_GLOBAL_INDEX_XML_PATH
                or path != "/news.xml"):
            return False
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return False
        hosts = [value for name, value in headers if name == b"host"]
        if len(hosts) != 1 or hosts[0].lower() != self.public_host:
            return False
        if any(sum(name == field for name, _ in headers) > 1
               for field in FRAMING_HEADERS):
            return False
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"transfer-encoding", b"expect",
                b"x-redmine-switch-user", b"x-auth-request-user",
                b"x-remote-user", b"remote-user", b"api-key", b"x-api-key",
                b"x-auth-token", b"x-access-token", b"forwarded",
                b"x-real-ip", b"x-original-url", b"x-rewrite-url",
                b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return False
        return True

    @staticmethod
    def _news_global_index_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        normalized = [(name.lower(), value) for name, value in headers]
        names = [name for name, _ in normalized]
        private = [(name, value) for name, value in normalized
                   if name.startswith(b"x-redmine-python-")]
        expected = {
            NEWS_GLOBAL_INDEX_XML_PREFLIGHT_HEADER,
            NEWS_GLOBAL_INDEX_XML_COUNT_HEADER,
            NEWS_GLOBAL_INDEX_XML_PROJECT_ID_HEADER,
            NEWS_GLOBAL_INDEX_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(names) != len(set(names))
            or not set(names) <= NEWS_GLOBAL_INDEX_XML_APPROVAL_HEADERS
            or len(private) != len(expected)
            or [value for name, value in normalized if name == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in normalized if name == b"content-length"]
            not in ([], [b"0"])
        ):
            return None
        values = dict(private)
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"x-xss-protection": b"1; mode=block",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        public_values = dict(normalized)
        if (set(values) != expected or
                values[NEWS_GLOBAL_INDEX_XML_PREFLIGHT_HEADER] != b"approved" or
                any(public_values.get(name) != value for name, value in stable.items())):
            return None
        if any(
            len(public_values[name]) > limit
            for name, limit in ((b"date", 64), (b"x-request-id", 128), (b"x-runtime", 32))
            if name in public_values
        ):
            return None
        count = values[NEWS_GLOBAL_INDEX_XML_COUNT_HEADER]
        project_id = values[NEWS_GLOBAL_INDEX_XML_PROJECT_ID_HEADER]
        if (not 1 <= len(count) <= 2 or not count.isdigit()
                or (len(count) > 1 and count.startswith(b"0"))
                or int(count) > 25
                or not 1 <= len(project_id) <= 19 or not project_id.isdigit()
                or (len(project_id) > 1 and project_id.startswith(b"0"))
                or int(project_id) > 2**63 - 1
                or (int(count) == 0) != (int(project_id) == 0)):
            return None
        raw_digest = values[NEWS_GLOBAL_INDEX_XML_DIGEST_HEADER]
        if OWNER_APPROVED_DIGEST.fullmatch(raw_digest) is None:
            return None
        return int(count), int(project_id), raw_digest.decode("ascii")

    async def _news_global_index_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(NEWS_GLOBAL_INDEX_XML_PREFLIGHT_HEADER,
                  self.news_global_index_xml_owner_token)] if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        async def ordinary():
            status, _, headers, body = await fetch(False)
            return status, headers, body, False

        ready_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if ready_budget < SCALAR_MIN_READ_SECONDS:
            return await ordinary()
        try:
            ready = await asyncio.wait_for(
                asyncio.to_thread(news_global_xml_principal_ready,
                                  self.news_global_index_xml_database),
                timeout=ready_budget,
            )
        except TimeoutError:
            ready = False
        if not ready:
            return await ordinary()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._news_global_index_xml_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    news_global_index_xml, self.news_global_index_xml_database,
                    expected_count=first[0], expected_project_id=first[1],
                    expected_digest=first[2],
                    expected_host=self.public_host.decode("ascii"),
                ), timeout=read_budget,
            )
        except (NewsGlobalIndexXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._news_global_index_xml_approval(second_status, second_raw, second_body)
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _project_versions_index_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> str | None:
        if not self.project_versions_index_xml_owner_mode or method != "GET" or body or more:
            return None
        match = PROJECT_VERSIONS_INDEX_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        identifier = match.group(1).decode("ascii")
        if identifier.isdigit():
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return identifier

    @staticmethod
    def _project_versions_index_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, str] | None:
        normalized = [(name.lower(), value) for name, value in headers]
        names = [name for name, _ in normalized]
        private = [(name, value) for name, value in normalized
                   if name.startswith(b"x-redmine-python-")]
        expected = {
            PROJECT_VERSIONS_INDEX_XML_PREFLIGHT_HEADER,
            PROJECT_VERSIONS_INDEX_XML_ID_HEADER,
            PROJECT_VERSIONS_INDEX_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(names) != len(set(names))
            or not set(names) <= PROJECT_VERSIONS_INDEX_XML_APPROVAL_HEADERS
            or len(private) != len(expected)
            or [value for name, value in normalized if name == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in normalized if name == b"content-length"]
            not in ([], [b"0"])
        ):
            return None
        values = dict(private)
        if set(values) != expected or values[PROJECT_VERSIONS_INDEX_XML_PREFLIGHT_HEADER] != b"approved":
            return None
        raw_id = values[PROJECT_VERSIONS_INDEX_XML_ID_HEADER]
        if not 1 <= len(raw_id) <= 19 or not raw_id.isdigit() or (
            raw_id.startswith(b"0") or int(raw_id) > 2**63 - 1
        ):
            return None
        raw_digest = values[PROJECT_VERSIONS_INDEX_XML_DIGEST_HEADER]
        if OWNER_APPROVED_DIGEST.fullmatch(raw_digest) is None:
            return None
        return int(raw_id), raw_digest.decode("ascii")

    async def _project_versions_index_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        project_identifier: str,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(PROJECT_VERSIONS_INDEX_XML_PREFLIGHT_HEADER,
                  self.project_versions_index_xml_owner_token)] if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        async def ordinary():
            status, _, headers, body = await fetch(False)
            return status, headers, body, False

        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            return await ordinary()
        try:
            ready = await asyncio.wait_for(
                asyncio.to_thread(
                    project_versions_index_xml_builtins_present,
                    self.project_versions_index_xml_database,
                ), timeout=read_budget,
            )
        except TimeoutError:
            return await ordinary()
        if not ready:
            return await ordinary()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._project_versions_index_xml_approval(
            first_status, first_raw, first_body,
        )
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    project_versions_index_xml, self.project_versions_index_xml_database,
                    project_id=first[0], project_identifier=project_identifier,
                    expected_digest=first[1], expected_host=self.public_host.decode("ascii"),
                ), timeout=read_budget,
            )
        except (ProjectVersionsIndexXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._project_versions_index_xml_approval(
            second_status, second_raw, second_body,
        )
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _project_files_index_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> int | None:
        if not self.project_files_index_xml_owner_mode or method != "GET" or body or more:
            return None
        match = PROJECT_FILES_INDEX_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        identifier = int(match.group(1))
        if identifier > 2**63 - 1:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return identifier

    @staticmethod
    def _project_files_index_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, int, str] | None:
        normalized = [(name.lower(), value) for name, value in headers]
        names = [name for name, _ in normalized]
        private = [(name, value) for name, value in normalized
                   if name.startswith(b"x-redmine-python-")]
        expected = {
            PROJECT_FILES_INDEX_XML_PREFLIGHT_HEADER,
            PROJECT_FILES_INDEX_XML_ID_HEADER,
            PROJECT_FILES_INDEX_XML_ANONYMOUS_ID_HEADER,
            PROJECT_FILES_INDEX_XML_ROLE_ID_HEADER,
            PROJECT_FILES_INDEX_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(names) != len(set(names))
            or not set(names) <= PROJECT_FILES_INDEX_XML_APPROVAL_HEADERS
            or len(private) != len(expected)
            or [value for name, value in normalized if name == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in normalized if name == b"content-length"]
            not in ([], [b"0"])
        ):
            return None
        values = dict(private)
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"x-xss-protection": b"1; mode=block",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        public_values = dict(normalized)
        if any(public_values.get(name) != value for name, value in stable.items()):
            return None
        if any(
            len(public_values[name]) > limit
            for name, limit in ((b"date", 64), (b"x-request-id", 128), (b"x-runtime", 32))
            if name in public_values
        ):
            return None
        if set(values) != expected or values[PROJECT_FILES_INDEX_XML_PREFLIGHT_HEADER] != b"approved":
            return None
        ids = []
        for name in (
            PROJECT_FILES_INDEX_XML_ID_HEADER,
            PROJECT_FILES_INDEX_XML_ANONYMOUS_ID_HEADER,
            PROJECT_FILES_INDEX_XML_ROLE_ID_HEADER,
        ):
            raw_id = values[name]
            if (
                not 1 <= len(raw_id) <= 19 or not raw_id.isdigit()
                or raw_id.startswith(b"0") or int(raw_id) > 2**63 - 1
            ):
                return None
            ids.append(int(raw_id))
        raw_digest = values[PROJECT_FILES_INDEX_XML_DIGEST_HEADER]
        if OWNER_APPROVED_DIGEST.fullmatch(raw_digest) is None:
            return None
        return ids[0], ids[1], ids[2], raw_digest.decode("ascii")

    async def _project_files_index_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        project_id: int,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(PROJECT_FILES_INDEX_XML_PREFLIGHT_HEADER,
                  self.project_files_index_xml_owner_token)] if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        async def ordinary():
            status, _, headers, body = await fetch(False)
            return status, headers, body, False

        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            return await ordinary()
        try:
            ready = await asyncio.wait_for(
                asyncio.to_thread(
                    project_files_index_xml_builtins_present,
                    self.project_files_index_xml_database,
                ), timeout=read_budget,
            )
        except TimeoutError:
            return await ordinary()
        if not ready:
            return await ordinary()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._project_files_index_xml_approval(
            first_status, first_raw, first_body,
        )
        if first is None or first[0] != project_id:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    project_files_index_xml, self.project_files_index_xml_database,
                    project_id=project_id, anonymous_id=first[1], role_id=first[2],
                    expected_digest=first[3], expected_host=self.public_host.decode("ascii"),
                ), timeout=read_budget,
            )
        except (ProjectFilesIndexXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._project_files_index_xml_approval(
            second_status, second_raw, second_body,
        )
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _project_documents_index_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> int | None:
        if not self.project_documents_index_xml_owner_mode or method != "GET" or body or more:
            return None
        match = PROJECT_DOCUMENTS_INDEX_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        identifier = int(match.group(1))
        if identifier > 2**63 - 1:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return identifier

    @staticmethod
    def _project_documents_index_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, int, int, int, tuple[int, ...], str] | None:
        normalized = [(name.lower(), value) for name, value in headers]
        names = [name for name, _ in normalized]
        private = [(name, value) for name, value in normalized
                   if name.startswith(b"x-redmine-python-")]
        expected = {
            PROJECT_DOCUMENTS_INDEX_XML_PREFLIGHT_HEADER,
            PROJECT_DOCUMENTS_INDEX_XML_ID_HEADER,
            PROJECT_DOCUMENTS_INDEX_XML_ANONYMOUS_ID_HEADER,
            PROJECT_DOCUMENTS_INDEX_XML_ROLE_ID_HEADER,
            PROJECT_DOCUMENTS_INDEX_XML_GROUP_ID_HEADER,
            PROJECT_DOCUMENTS_INDEX_XML_COUNT_HEADER,
            PROJECT_DOCUMENTS_INDEX_XML_IDS_HEADER,
            PROJECT_DOCUMENTS_INDEX_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(names) != len(set(names))
            or not set(names) <= PROJECT_DOCUMENTS_INDEX_XML_APPROVAL_HEADERS
            or len(private) != len(expected)
            or [value for name, value in normalized if name == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in normalized if name == b"content-length"]
            not in ([], [b"0"])
        ):
            return None
        values = dict(private)
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"x-xss-protection": b"1; mode=block",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        public_values = dict(normalized)
        if (set(values) != expected or values[PROJECT_DOCUMENTS_INDEX_XML_PREFLIGHT_HEADER] != b"approved"
                or any(public_values.get(name) != value for name, value in stable.items())):
            return None
        if any(
            len(public_values[name]) > limit
            for name, limit in ((b"date", 64), (b"x-request-id", 128), (b"x-runtime", 32))
            if name in public_values
        ):
            return None
        identifiers = []
        for name in (
            PROJECT_DOCUMENTS_INDEX_XML_ID_HEADER,
            PROJECT_DOCUMENTS_INDEX_XML_ANONYMOUS_ID_HEADER,
            PROJECT_DOCUMENTS_INDEX_XML_ROLE_ID_HEADER,
            PROJECT_DOCUMENTS_INDEX_XML_GROUP_ID_HEADER,
        ):
            raw_id = values[name]
            if (not 1 <= len(raw_id) <= 19 or not raw_id.isdigit()
                    or raw_id.startswith(b"0") or int(raw_id) > 2**63 - 1):
                return None
            identifiers.append(int(raw_id))
        raw_count = values[PROJECT_DOCUMENTS_INDEX_XML_COUNT_HEADER]
        if (not 1 <= len(raw_count) <= 2 or not raw_count.isdigit()
                or raw_count.startswith(b"0") and raw_count != b"0"):
            return None
        count = int(raw_count)
        if count > 25:
            return None
        raw_ids = values[PROJECT_DOCUMENTS_INDEX_XML_IDS_HEADER]
        split_ids = raw_ids.split(b",") if raw_ids else []
        if len(split_ids) != count or len(raw_ids) > 500:
            return None
        ids = []
        for raw_id in split_ids:
            if (not 1 <= len(raw_id) <= 19 or not raw_id.isdigit()
                    or raw_id.startswith(b"0") or int(raw_id) > 2**63 - 1):
                return None
            ids.append(int(raw_id))
        if len(ids) != len(set(ids)) or raw_ids != b",".join(str(value).encode("ascii") for value in ids):
            return None
        raw_digest = values[PROJECT_DOCUMENTS_INDEX_XML_DIGEST_HEADER]
        if OWNER_APPROVED_DIGEST.fullmatch(raw_digest) is None:
            return None
        return (*identifiers, count, tuple(ids), raw_digest.decode("ascii"))

    async def _project_documents_index_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        project_id: int,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(PROJECT_DOCUMENTS_INDEX_XML_PREFLIGHT_HEADER,
                  self.project_documents_index_xml_owner_token)] if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        async def ordinary():
            status, _, headers, body = await fetch(False)
            return status, headers, body, False

        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            return await ordinary()
        try:
            ready = await asyncio.wait_for(
                asyncio.to_thread(
                    project_documents_index_xml_builtins_present,
                    self.project_documents_index_xml_database,
                ), timeout=read_budget,
            )
        except TimeoutError:
            return await ordinary()
        if not ready:
            return await ordinary()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._project_documents_index_xml_approval(first_status, first_raw, first_body)
        if first is None or first[0] != project_id:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    project_documents_index_xml,
                    self.project_documents_index_xml_database,
                    project_id=project_id, anonymous_id=first[1],
                    role_id=first[2], group_id=first[3],
                    expected_count=first[4], expected_ids=first[5],
                    expected_digest=first[6], expected_host=self.public_host.decode("ascii"),
                ), timeout=read_budget,
            )
        except (ProjectDocumentsIndexXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._project_documents_index_xml_approval(second_status, second_raw, second_body)
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _document_detail_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> int | None:
        if not self.document_detail_xml_owner_mode or method != "GET" or body or more:
            return None
        match = DOCUMENT_DETAIL_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        identifier = int(match.group(1))
        if identifier > 2**63 - 1:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        api_keys = [value for name, value in headers if name == b"x-redmine-api-key"]
        if len(api_keys) != 1 or re.fullmatch(rb"[0-9a-f]{40}", api_keys[0]) is None:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-switch-user", b"x-auth-request-user",
                b"x-remote-user", b"remote-user", b"api-key",
                b"x-api-key", b"x-auth-token", b"x-access-token",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return identifier

    @staticmethod
    def _document_detail_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, int, int, str] | None:
        normalized = [(name.lower(), value) for name, value in headers]
        names = [name for name, _ in normalized]
        private = [(name, value) for name, value in normalized
                   if name.startswith(b"x-redmine-python-")]
        expected = {
            DOCUMENT_DETAIL_XML_PREFLIGHT_HEADER,
            DOCUMENT_DETAIL_XML_DOCUMENT_ID_HEADER,
            DOCUMENT_DETAIL_XML_PROJECT_ID_HEADER,
            DOCUMENT_DETAIL_XML_CATEGORY_ID_HEADER,
            DOCUMENT_DETAIL_XML_ADMIN_ID_HEADER,
            DOCUMENT_DETAIL_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(names) != len(set(names))
            or not set(names) <= DOCUMENT_DETAIL_XML_APPROVAL_HEADERS
            or len(private) != len(expected)
            or [value for name, value in normalized if name == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in normalized if name == b"content-length"]
            not in ([], [b"0"])
        ):
            return None
        values = dict(private)
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"x-xss-protection": b"1; mode=block",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        public_values = dict(normalized)
        if (set(values) != expected or values[DOCUMENT_DETAIL_XML_PREFLIGHT_HEADER] != b"approved"
                or any(public_values.get(name) != value for name, value in stable.items())):
            return None
        if any(
            len(public_values[name]) > limit
            for name, limit in ((b"date", 64), (b"x-request-id", 128), (b"x-runtime", 32))
            if name in public_values
        ):
            return None
        identifiers = []
        for name in (
            DOCUMENT_DETAIL_XML_DOCUMENT_ID_HEADER,
            DOCUMENT_DETAIL_XML_PROJECT_ID_HEADER,
            DOCUMENT_DETAIL_XML_CATEGORY_ID_HEADER,
            DOCUMENT_DETAIL_XML_ADMIN_ID_HEADER,
        ):
            raw_id = values[name]
            if (not 1 <= len(raw_id) <= 19 or not raw_id.isdigit()
                    or raw_id.startswith(b"0") or int(raw_id) > 2**63 - 1):
                return None
            identifiers.append(int(raw_id))
        raw_digest = values[DOCUMENT_DETAIL_XML_DIGEST_HEADER]
        if OWNER_APPROVED_DIGEST.fullmatch(raw_digest) is None:
            return None
        return (*identifiers, raw_digest.decode("ascii"))

    async def _document_detail_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        document_id: int,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(DOCUMENT_DETAIL_XML_PREFLIGHT_HEADER,
                  self.document_detail_xml_owner_token)] if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._document_detail_xml_approval(first_status, first_raw, first_body)
        if first is None or first[0] != document_id:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    document_detail_xml,
                    self.document_detail_xml_database,
                    document_id=first[0], project_id=first[1],
                    category_id=first[2], admin_id=first[3],
                    expected_digest=first[4],
                ), timeout=read_budget,
            )
        except (DocumentDetailXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._document_detail_xml_approval(second_status, second_raw, second_body)
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _version_detail_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> int | None:
        if not self.version_detail_xml_owner_mode or method != "GET" or body or more:
            return None
        match = VERSION_DETAIL_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        identifier = int(match.group(1))
        if identifier > 2**63 - 1:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        api_keys = [value for name, value in headers if name == b"x-redmine-api-key"]
        if len(api_keys) != 1 or re.fullmatch(rb"[0-9a-f]{40}", api_keys[0]) is None:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-switch-user", b"x-auth-request-user",
                b"x-remote-user", b"remote-user", b"api-key",
                b"x-api-key", b"x-auth-token", b"x-access-token",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return identifier

    @staticmethod
    def _version_detail_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, int, str] | None:
        normalized = [(name.lower(), value) for name, value in headers]
        names = [name for name, _ in normalized]
        private = [(name, value) for name, value in normalized
                   if name.startswith(b"x-redmine-python-")]
        expected = {
            VERSION_DETAIL_XML_PREFLIGHT_HEADER,
            VERSION_DETAIL_XML_VERSION_ID_HEADER,
            VERSION_DETAIL_XML_PROJECT_ID_HEADER,
            VERSION_DETAIL_XML_ADMIN_ID_HEADER,
            VERSION_DETAIL_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(names) != len(set(names))
            or not set(names) <= VERSION_DETAIL_XML_APPROVAL_HEADERS
            or len(private) != len(expected)
            or [value for name, value in normalized if name == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in normalized if name == b"content-length"]
            not in ([], [b"0"])
        ):
            return None
        values = dict(private)
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"x-xss-protection": b"1; mode=block",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        public_values = dict(normalized)
        if (set(values) != expected or values[VERSION_DETAIL_XML_PREFLIGHT_HEADER] != b"approved"
                or any(public_values.get(name) != value for name, value in stable.items())):
            return None
        if any(
            len(public_values[name]) > limit
            for name, limit in ((b"date", 64), (b"x-request-id", 128), (b"x-runtime", 32))
            if name in public_values
        ):
            return None
        identifiers = []
        for name in (
            VERSION_DETAIL_XML_VERSION_ID_HEADER,
            VERSION_DETAIL_XML_PROJECT_ID_HEADER,
            VERSION_DETAIL_XML_ADMIN_ID_HEADER,
        ):
            raw_id = values[name]
            if (not 1 <= len(raw_id) <= 19 or not raw_id.isdigit()
                    or raw_id.startswith(b"0") or int(raw_id) > 2**63 - 1):
                return None
            identifiers.append(int(raw_id))
        raw_digest = values[VERSION_DETAIL_XML_DIGEST_HEADER]
        if OWNER_APPROVED_DIGEST.fullmatch(raw_digest) is None:
            return None
        return (*identifiers, raw_digest.decode("ascii"))

    async def _version_detail_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        version_id: int,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(VERSION_DETAIL_XML_PREFLIGHT_HEADER,
                  self.version_detail_xml_owner_token)] if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._version_detail_xml_approval(first_status, first_raw, first_body)
        if first is None or first[0] != version_id:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    version_detail_xml,
                    self.version_detail_xml_database,
                    version_id=first[0], project_id=first[1],
                    admin_id=first[2], expected_digest=first[3],
                ), timeout=read_budget,
            )
        except (VersionDetailXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._version_detail_xml_approval(second_status, second_raw, second_body)
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _issue_relations_index_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> tuple[int, bytes] | None:
        if not self.issue_relations_index_xml_owner_mode or method != "GET" or body or more:
            return None
        match = ISSUE_RELATIONS_INDEX_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        issue_id = int(match.group(1))
        if issue_id > 2**63 - 1:
            return None
        names = [name for name, _ in headers]
        if len(names) != len(set(names)):
            return None
        if [value for name, value in headers if name == b"host"] != [self.public_host]:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        if [value for name, value in headers if name == b"content-length"] not in ([], [b"0"]):
            return None
        api_keys = [value for name, value in headers if name == b"x-redmine-api-key"]
        if len(api_keys) != 1 or re.fullmatch(rb"[0-9a-f]{40}", api_keys[0]) is None:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"transfer-encoding", b"expect", b"content-encoding",
                b"x-redmine-switch-user", b"x-auth-request-user",
                b"x-remote-user", b"remote-user", b"api-key",
                b"x-api-key", b"x-auth-token", b"x-access-token",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"if-") or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return issue_id, api_keys[0]

    @staticmethod
    def _issue_relations_index_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, int, int, str] | None:
        normalized = [(name.lower(), value) for name, value in headers]
        names = [name for name, _ in normalized]
        private = [(name, value) for name, value in normalized
                   if name.startswith(b"x-redmine-python-")]
        expected = {
            ISSUE_RELATIONS_INDEX_XML_PREFLIGHT_HEADER,
            ISSUE_RELATIONS_INDEX_XML_ISSUE_ID_HEADER,
            ISSUE_RELATIONS_INDEX_XML_PROJECT_ID_HEADER,
            ISSUE_RELATIONS_INDEX_XML_ADMIN_ID_HEADER,
            ISSUE_RELATIONS_INDEX_XML_TOKEN_ID_HEADER,
            ISSUE_RELATIONS_INDEX_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(names) != len(set(names))
            or not set(names) <= ISSUE_RELATIONS_INDEX_XML_APPROVAL_HEADERS
            or len(private) != len(expected)
            or [value for name, value in normalized if name == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in normalized if name == b"content-length"]
            not in ([], [b"0"])
        ):
            return None
        values = dict(private)
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"x-xss-protection": b"1; mode=block",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        public_values = dict(normalized)
        if (set(values) != expected or values[ISSUE_RELATIONS_INDEX_XML_PREFLIGHT_HEADER] != b"approved"
                or any(public_values.get(name) != value for name, value in stable.items())):
            return None
        if any(
            len(public_values[name]) > limit
            for name, limit in ((b"date", 64), (b"x-request-id", 128), (b"x-runtime", 32))
            if name in public_values
        ):
            return None
        identifiers = []
        for name in (
            ISSUE_RELATIONS_INDEX_XML_ISSUE_ID_HEADER,
            ISSUE_RELATIONS_INDEX_XML_PROJECT_ID_HEADER,
            ISSUE_RELATIONS_INDEX_XML_ADMIN_ID_HEADER,
            ISSUE_RELATIONS_INDEX_XML_TOKEN_ID_HEADER,
        ):
            raw_id = values[name]
            if (not 1 <= len(raw_id) <= 19 or not raw_id.isdigit()
                    or raw_id.startswith(b"0") or int(raw_id) > 2**63 - 1):
                return None
            identifiers.append(int(raw_id))
        raw_digest = values[ISSUE_RELATIONS_INDEX_XML_DIGEST_HEADER]
        if OWNER_APPROVED_DIGEST.fullmatch(raw_digest) is None:
            return None
        return (*identifiers, raw_digest.decode("ascii"))

    async def _issue_relations_index_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        issue_id: int, api_key: bytes,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(ISSUE_RELATIONS_INDEX_XML_PREFLIGHT_HEADER,
                  self.issue_relations_index_xml_owner_token)] if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._issue_relations_index_xml_approval(first_status, first_raw, first_body)
        if first is None or first[0] != issue_id:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    issue_relations_index_xml, self.issue_relations_index_xml_database,
                    issue_id=first[0], project_id=first[1], admin_id=first[2],
                    token_id=first[3], api_key=api_key, expected_digest=first[4],
                ), timeout=read_budget,
            )
        except (IssueRelationsIndexXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._issue_relations_index_xml_approval(second_status, second_raw, second_body)
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _issue_relation_detail_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> int | None:
        if not self.issue_relation_detail_xml_owner_mode or method != "GET" or body or more:
            return None
        match = ISSUE_RELATION_DETAIL_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        identifier = int(match.group(1))
        if identifier > 2**63 - 1:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        api_keys = [value for name, value in headers if name == b"x-redmine-api-key"]
        if len(api_keys) != 1 or re.fullmatch(rb"[0-9a-f]{40}", api_keys[0]) is None:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-switch-user", b"x-auth-request-user",
                b"x-remote-user", b"remote-user", b"api-key",
                b"x-api-key", b"x-auth-token", b"x-access-token",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return identifier

    @staticmethod
    def _issue_relation_detail_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, int, str] | None:
        normalized = [(name.lower(), value) for name, value in headers]
        names = [name for name, _ in normalized]
        private = [(name, value) for name, value in normalized
                   if name.startswith(b"x-redmine-python-")]
        expected = {
            ISSUE_RELATION_DETAIL_XML_PREFLIGHT_HEADER,
            ISSUE_RELATION_DETAIL_XML_RELATION_ID_HEADER,
            ISSUE_RELATION_DETAIL_XML_PROJECT_ID_HEADER,
            ISSUE_RELATION_DETAIL_XML_ADMIN_ID_HEADER,
            ISSUE_RELATION_DETAIL_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(names) != len(set(names))
            or not set(names) <= ISSUE_RELATION_DETAIL_XML_APPROVAL_HEADERS
            or len(private) != len(expected)
            or [value for name, value in normalized if name == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in normalized if name == b"content-length"]
            not in ([], [b"0"])
        ):
            return None
        values = dict(private)
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"x-xss-protection": b"1; mode=block",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        public_values = dict(normalized)
        if (set(values) != expected or values[ISSUE_RELATION_DETAIL_XML_PREFLIGHT_HEADER] != b"approved"
                or any(public_values.get(name) != value for name, value in stable.items())):
            return None
        if any(
            len(public_values[name]) > limit
            for name, limit in ((b"date", 64), (b"x-request-id", 128), (b"x-runtime", 32))
            if name in public_values
        ):
            return None
        identifiers = []
        for name in (
            ISSUE_RELATION_DETAIL_XML_RELATION_ID_HEADER,
            ISSUE_RELATION_DETAIL_XML_PROJECT_ID_HEADER,
            ISSUE_RELATION_DETAIL_XML_ADMIN_ID_HEADER,
        ):
            raw_id = values[name]
            if (not 1 <= len(raw_id) <= 19 or not raw_id.isdigit()
                    or raw_id.startswith(b"0") or int(raw_id) > 2**63 - 1):
                return None
            identifiers.append(int(raw_id))
        raw_digest = values[ISSUE_RELATION_DETAIL_XML_DIGEST_HEADER]
        if OWNER_APPROVED_DIGEST.fullmatch(raw_digest) is None:
            return None
        return (*identifiers, raw_digest.decode("ascii"))

    async def _issue_relation_detail_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        relation_id: int,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(ISSUE_RELATION_DETAIL_XML_PREFLIGHT_HEADER,
                  self.issue_relation_detail_xml_owner_token)] if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._issue_relation_detail_xml_approval(first_status, first_raw, first_body)
        if first is None or first[0] != relation_id:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    issue_relation_detail_xml,
                    self.issue_relation_detail_xml_database,
                    relation_id=first[0], project_id=first[1],
                    admin_id=first[2], expected_digest=first[3],
                ), timeout=read_budget,
            )
        except (IssueRelationDetailXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._issue_relation_detail_xml_approval(second_status, second_raw, second_body)
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _issue_category_detail_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> int | None:
        if not self.issue_category_detail_xml_owner_mode or method != "GET" or body or more:
            return None
        match = ISSUE_CATEGORY_DETAIL_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        identifier = int(match.group(1))
        if identifier > 2**63 - 1:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        hosts = [value for name, value in headers if name == b"host"]
        if len(hosts) != 1 or hosts[0].lower() != self.public_host:
            return None
        if any(sum(name == field for name, _ in headers) > 1
               for field in FRAMING_HEADERS):
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"transfer-encoding", b"expect",
                b"x-redmine-switch-user", b"x-auth-request-user",
                b"x-remote-user", b"remote-user", b"api-key",
                b"x-api-key", b"x-auth-token", b"x-access-token",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return identifier

    @staticmethod
    def _issue_category_detail_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, int, str] | None:
        normalized = [(name.lower(), value) for name, value in headers]
        names = [name for name, _ in normalized]
        private = [(name, value) for name, value in normalized
                   if name.startswith(b"x-redmine-python-")]
        expected = {
            ISSUE_CATEGORY_DETAIL_XML_PREFLIGHT_HEADER,
            ISSUE_CATEGORY_DETAIL_XML_CATEGORY_ID_HEADER,
            ISSUE_CATEGORY_DETAIL_XML_PROJECT_ID_HEADER,
            ISSUE_CATEGORY_DETAIL_XML_ANONYMOUS_ID_HEADER,
            ISSUE_CATEGORY_DETAIL_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(names) != len(set(names))
            or not set(names) <= ISSUE_CATEGORY_DETAIL_XML_APPROVAL_HEADERS
            or len(private) != len(expected)
            or [value for name, value in normalized if name == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in normalized if name == b"content-length"]
            not in ([], [b"0"])
        ):
            return None
        values = dict(private)
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"x-xss-protection": b"1; mode=block",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        public_values = dict(normalized)
        if (set(values) != expected or values[ISSUE_CATEGORY_DETAIL_XML_PREFLIGHT_HEADER] != b"approved"
                or any(public_values.get(name) != value for name, value in stable.items())):
            return None
        if any(
            len(public_values[name]) > limit
            for name, limit in ((b"date", 64), (b"x-request-id", 128), (b"x-runtime", 32))
            if name in public_values
        ):
            return None
        identifiers = []
        for name in (
            ISSUE_CATEGORY_DETAIL_XML_CATEGORY_ID_HEADER,
            ISSUE_CATEGORY_DETAIL_XML_PROJECT_ID_HEADER,
            ISSUE_CATEGORY_DETAIL_XML_ANONYMOUS_ID_HEADER,
        ):
            raw_id = values[name]
            if (not 1 <= len(raw_id) <= 19 or not raw_id.isdigit()
                    or raw_id.startswith(b"0") or int(raw_id) > 2**63 - 1):
                return None
            identifiers.append(int(raw_id))
        raw_digest = values[ISSUE_CATEGORY_DETAIL_XML_DIGEST_HEADER]
        if OWNER_APPROVED_DIGEST.fullmatch(raw_digest) is None:
            return None
        return (*identifiers, raw_digest.decode("ascii"))

    async def _issue_category_detail_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        category_id: int,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(ISSUE_CATEGORY_DETAIL_XML_PREFLIGHT_HEADER,
                  self.issue_category_detail_xml_owner_token)] if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        async def ordinary():
            status, _, headers, body = await fetch(False)
            return status, headers, body, False

        ready_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if ready_budget < SCALAR_MIN_READ_SECONDS:
            return await ordinary()
        try:
            ready = await asyncio.wait_for(
                asyncio.to_thread(principal_ready, self.issue_category_detail_xml_database),
                timeout=ready_budget,
            )
        except TimeoutError:
            ready = False
        if not ready:
            return await ordinary()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._issue_category_detail_xml_approval(first_status, first_raw, first_body)
        if first is None or first[0] != category_id:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    issue_category_detail_xml,
                    self.issue_category_detail_xml_database,
                    category_id=first[0], project_id=first[1],
                    anonymous_id=first[2], expected_digest=first[3],
                ), timeout=read_budget,
            )
        except (IssueCategoryDetailXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._issue_category_detail_xml_approval(second_status, second_raw, second_body)
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _issue_categories_index_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> int | None:
        if not self.issue_categories_index_xml_owner_mode or method != "GET" or body or more:
            return None
        match = ISSUE_CATEGORIES_INDEX_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        identifier = int(match.group(1))
        if identifier > 2**63 - 1:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        hosts = [value for name, value in headers if name == b"host"]
        if len(hosts) != 1 or hosts[0].lower() != self.public_host:
            return None
        if any(sum(name == field for name, _ in headers) > 1
               for field in FRAMING_HEADERS):
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"transfer-encoding", b"expect",
                b"x-redmine-switch-user", b"x-auth-request-user",
                b"x-remote-user", b"remote-user", b"api-key",
                b"x-api-key", b"x-auth-token", b"x-access-token",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return identifier

    @staticmethod
    def _issue_categories_index_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        normalized = [(name.lower(), value) for name, value in headers]
        names = [name for name, _ in normalized]
        private = [(name, value) for name, value in normalized
                   if name.startswith(b"x-redmine-python-")]
        expected = {
            ISSUE_CATEGORIES_INDEX_XML_PREFLIGHT_HEADER,
            ISSUE_CATEGORIES_INDEX_XML_PROJECT_ID_HEADER,
            ISSUE_CATEGORIES_INDEX_XML_ANONYMOUS_ID_HEADER,
            ISSUE_CATEGORIES_INDEX_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(names) != len(set(names))
            or not set(names) <= ISSUE_CATEGORIES_INDEX_XML_APPROVAL_HEADERS
            or len(private) != len(expected)
            or [value for name, value in normalized if name == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in normalized if name == b"content-length"]
            not in ([], [b"0"])
        ):
            return None
        values = dict(private)
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"x-xss-protection": b"1; mode=block",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        public_values = dict(normalized)
        if (set(values) != expected or values[ISSUE_CATEGORIES_INDEX_XML_PREFLIGHT_HEADER] != b"approved"
                or any(public_values.get(name) != value for name, value in stable.items())):
            return None
        if any(
            len(public_values[name]) > limit
            for name, limit in ((b"date", 64), (b"x-request-id", 128), (b"x-runtime", 32))
            if name in public_values
        ):
            return None
        identifiers = []
        for name in (
            ISSUE_CATEGORIES_INDEX_XML_PROJECT_ID_HEADER,
            ISSUE_CATEGORIES_INDEX_XML_ANONYMOUS_ID_HEADER,
        ):
            raw_id = values[name]
            if (not 1 <= len(raw_id) <= 19 or not raw_id.isdigit()
                    or raw_id.startswith(b"0") or int(raw_id) > 2**63 - 1):
                return None
            identifiers.append(int(raw_id))
        raw_digest = values[ISSUE_CATEGORIES_INDEX_XML_DIGEST_HEADER]
        if OWNER_APPROVED_DIGEST.fullmatch(raw_digest) is None:
            return None
        return (*identifiers, raw_digest.decode("ascii"))

    async def _issue_categories_index_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        project_id: int,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(ISSUE_CATEGORIES_INDEX_XML_PREFLIGHT_HEADER,
                  self.issue_categories_index_xml_owner_token)] if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        async def ordinary():
            status, _, headers, body = await fetch(False)
            return status, headers, body, False

        ready_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if ready_budget < SCALAR_MIN_READ_SECONDS:
            return await ordinary()
        try:
            ready = await asyncio.wait_for(
                asyncio.to_thread(principal_ready, self.issue_categories_index_xml_database),
                timeout=ready_budget,
            )
        except TimeoutError:
            ready = False
        if not ready:
            return await ordinary()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._issue_categories_index_xml_approval(first_status, first_raw, first_body)
        if first is None or first[0] != project_id:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    issue_categories_index_xml,
                    self.issue_categories_index_xml_database,
                    project_id=first[0], anonymous_id=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except (IssueCategoriesIndexXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._issue_categories_index_xml_approval(second_status, second_raw, second_body)
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _wiki_index_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> str | None:
        if not self.wiki_index_xml_owner_mode or method != "GET" or body or more:
            return None
        match = WIKI_INDEX_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return match.group(1).decode("ascii")

    @staticmethod
    def _wiki_index_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, tuple[int, ...], int, str] | None:
        normalized = [(name.lower(), value) for name, value in headers]
        names = [name for name, _ in normalized]
        private = [(name, value) for name, value in normalized
                   if name.startswith(b"x-redmine-python-")]
        expected = {
            WIKI_INDEX_XML_PREFLIGHT_HEADER, WIKI_INDEX_XML_PROJECT_ID_HEADER,
            WIKI_INDEX_XML_WIKI_ID_HEADER, WIKI_INDEX_XML_IDS_HEADER,
            WIKI_INDEX_XML_COUNT_HEADER, WIKI_INDEX_XML_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(names) != len(set(names))
            or not set(names) <= WIKI_INDEX_XML_APPROVAL_HEADERS
            or len(private) != len(expected)
            or [value for name, value in normalized if name == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in normalized if name == b"content-length"]
            not in ([], [b"0"])
        ):
            return None
        values = dict(private)
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"x-xss-protection": b"1; mode=block",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        public_values = dict(normalized)
        if any(public_values.get(name) != value for name, value in stable.items()):
            return None
        if any(
            len(public_values[name]) > limit
            for name, limit in ((b"date", 64), (b"x-request-id", 128), (b"x-runtime", 32))
            if name in public_values
        ):
            return None
        if set(values) != expected or values[WIKI_INDEX_XML_PREFLIGHT_HEADER] != b"approved":
            return None
        ids = []
        for name in (WIKI_INDEX_XML_PROJECT_ID_HEADER, WIKI_INDEX_XML_WIKI_ID_HEADER):
            raw_id = values[name]
            if OWNER_APPROVED_ID.fullmatch(raw_id) is None or int(raw_id) > 2**63 - 1:
                return None
            ids.append(int(raw_id))
        raw_ids = values[WIKI_INDEX_XML_IDS_HEADER]
        if len(raw_ids) > 499 or re.fullmatch(
            rb"(?:0|[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18}){0,24})", raw_ids,
        ) is None:
            return None
        page_ids = () if raw_ids == b"0" else tuple(map(int, raw_ids.split(b",")))
        if len(set(page_ids)) != len(page_ids) or any(value > 2**63 - 1 for value in page_ids):
            return None
        raw_count = values[WIKI_INDEX_XML_COUNT_HEADER]
        if re.fullmatch(rb"(?:0|[1-9]|1[0-9]|2[0-5])", raw_count) is None:
            return None
        count = int(raw_count)
        if count != len(page_ids):
            return None
        raw_digest = values[WIKI_INDEX_XML_DIGEST_HEADER]
        if OWNER_APPROVED_DIGEST.fullmatch(raw_digest) is None:
            return None
        return ids[0], ids[1], page_ids, count, raw_digest.decode("ascii")

    async def _wiki_index_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        project_identifier: str,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(WIKI_INDEX_XML_PREFLIGHT_HEADER,
                  self.wiki_index_xml_owner_token)] if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        async def ordinary():
            status, _, headers, body = await fetch(False)
            return status, headers, body, False

        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            return await ordinary()
        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._wiki_index_xml_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    wiki_index_xml, self.wiki_index_xml_database,
                    project_identifier=project_identifier,
                    expected_project_id=first[0], expected_wiki_id=first[1],
                    expected_ids=first[2], expected_count=first[3],
                    expected_digest=first[4],
                ), timeout=read_budget,
            )
        except (WikiIndexXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._wiki_index_xml_approval(second_status, second_raw, second_body)
        headers = self._projects_xml_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _role_detail_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> int | None:
        if not self.role_detail_xml_owner_mode or method != "GET" or body or more:
            return None
        match = ROLE_DETAIL_XML_PATH.fullmatch(target)
        if match is None or path != target.decode("ascii"):
            return None
        identifier = int(match.group(1))
        if identifier > 2**63 - 1:
            return None
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return identifier

    @staticmethod
    def _role_detail_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            ROLE_DETAIL_XML_PREFLIGHT_HEADER,
            ROLE_DETAIL_XML_ANONYMOUS_ID_HEADER,
            ROLE_DETAIL_XML_ROLE_ID_HEADER,
            ROLE_DETAIL_XML_DIGEST_HEADER,
        }
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-xss-protection": b"1; mode=block",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        allowed = expected | set(stable) | {
            b"cache-control", b"content-length", b"date", b"x-request-id", b"x-runtime",
        }
        names = [name.lower() for name, _ in headers]
        normalized = {name.lower(): value for name, value in headers}
        date = normalized.get(b"date", b"")
        try:
            canonical_date = datetime.strptime(
                date.decode("ascii"), "%a, %d %b %Y %H:%M:%S GMT"
            ).strftime("%a, %d %b %Y %H:%M:%S GMT").encode("ascii")
        except (UnicodeError, ValueError):
            return None
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or len(names) != len(set(names))
            or any(name not in allowed for name in names)
            or canonical_date != date
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(normalized.get(name) != value for name, value in stable.items())
        ):
            return None
        values = dict(private)
        anonymous = values[ROLE_DETAIL_XML_ANONYMOUS_ID_HEADER]
        role_id = values[ROLE_DETAIL_XML_ROLE_ID_HEADER]
        digest = values[ROLE_DETAIL_XML_DIGEST_HEADER]
        if (
            values[ROLE_DETAIL_XML_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or OWNER_APPROVED_ID.fullmatch(role_id) is None
            or int(anonymous) > 2**63 - 1 or int(role_id) > 2**63 - 1
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), int(role_id), digest.decode("ascii")

    def _role_detail_xml_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name.lower(), value) for name, value in headers
            if name.lower() not in {b"cache-control", b"content-length"}
            and not name.lower().startswith(b"x-redmine-python-")
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/xml; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _role_detail_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float, role_id: int,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(ROLE_DETAIL_XML_PREFLIGHT_HEADER, self.role_detail_xml_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                try:
                    public = self._response_headers(raw)
                    length = next((value for name, value in public if name == b"content-length"), None)
                    if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                        raise ProxyUpstreamError
                    chunks = []
                    size = 0
                    async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                        size += len(chunk)
                        if size > self.limits.response_bytes:
                            raise ProxyUpstreamError
                        chunks.append(chunk)
                    return response.status_code, raw, public, b"".join(chunks), False
                except ProxyUpstreamError:
                    if not private:
                        raise
                    return response.status_code, raw, [], b"", True
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body, first_invalid = await fetch(True)
        if first_invalid:
            raise ProxyUpstreamError
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._role_detail_xml_approval(first_status, first_raw, first_body)
        if first is None or first[1] != role_id:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    role_detail_xml, self.role_detail_xml_database, role_id,
                    expected_anonymous_id=first[0], expected_role_id=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except (RoleDetailXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body, second_invalid = await fetch(True)
        if second_invalid:
            raise ProxyUpstreamError
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._role_detail_xml_approval(second_status, second_raw, second_body)
        headers = self._role_detail_xml_headers(second_raw, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        return 200, headers, body, True

    def _tracker_json_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if not self.trackers_owner_mode or (
            method != "GET" or target != TRACKERS_JSON_PATH
            or path != "/trackers.json" or body or more
        ):
            return False
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return False
        return not any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        )

    @staticmethod
    def _tracker_json_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            TRACKER_JSON_PREFLIGHT_HEADER,
            TRACKER_JSON_ANONYMOUS_ID_HEADER,
            TRACKER_JSON_COUNT_HEADER,
            TRACKER_JSON_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        anonymous = values[TRACKER_JSON_ANONYMOUS_ID_HEADER]
        count = values[TRACKER_JSON_COUNT_HEADER]
        digest = values[TRACKER_JSON_DIGEST_HEADER]
        if (
            values[TRACKER_JSON_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or int(anonymous) > 2**63 - 1
            or re.fullmatch(rb"(0|[1-9][0-9]{0,2})", count) is None
            or int(count) > 256
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), int(count), digest.decode("ascii")

    def _tracker_json_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name, value) for name, value in headers
            if name not in OWNER_REPLACED_HEADERS
            and not name.startswith(TRACKER_JSON_PREFIX)
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _tracker_json_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(TRACKER_JSON_PREFLIGHT_HEADER, self.trackers_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(TRACKER_JSON_PREFIX) for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._tracker_json_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    tracker_approved_json, self.trackers_database,
                    expected_anonymous_id=first[0], expected_count=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except Exception as exc:
            raise ProxyUpstreamError from exc
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(TRACKER_JSON_PREFIX) for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._tracker_json_approval(second_status, second_raw, second_body)
        headers = self._tracker_json_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        self._verify_supervised_peer()
        return 200, headers, body, True

    def _issue_priorities_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if not self.issue_priorities_xml_owner_mode or (
            method != "GET" or target != ISSUE_PRIORITIES_XML_PATH
            or path != "/enumerations/issue_priorities.xml" or body or more
        ):
            return False
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return False
        return not any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        )

    @staticmethod
    def _issue_priorities_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            ISSUE_PRIORITIES_XML_PREFLIGHT_HEADER,
            ISSUE_PRIORITIES_XML_ANONYMOUS_ID_HEADER,
            ISSUE_PRIORITIES_XML_COUNT_HEADER,
            ISSUE_PRIORITIES_XML_DIGEST_HEADER,
        }
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-xss-protection": b"1; mode=block",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        allowed = expected | set(stable) | {
            b"cache-control", b"content-length", b"date", b"x-request-id", b"x-runtime",
        }
        names = [name.lower() for name, _ in headers]
        normalized = {name.lower(): value for name, value in headers}
        date = normalized.get(b"date", b"")
        try:
            canonical_date = datetime.strptime(
                date.decode("ascii"), "%a, %d %b %Y %H:%M:%S GMT"
            ).strftime("%a, %d %b %Y %H:%M:%S GMT").encode("ascii")
        except (UnicodeError, ValueError):
            return None
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or len(names) != len(set(names))
            or any(name not in allowed for name in names)
            or canonical_date != date
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(normalized.get(name) != value for name, value in stable.items())
        ):
            return None
        values = dict(private)
        anonymous = values[ISSUE_PRIORITIES_XML_ANONYMOUS_ID_HEADER]
        count = values[ISSUE_PRIORITIES_XML_COUNT_HEADER]
        digest = values[ISSUE_PRIORITIES_XML_DIGEST_HEADER]
        if (
            values[ISSUE_PRIORITIES_XML_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or re.fullmatch(rb"(?:0|[1-9][0-9]{0,2})", count) is None
            or int(anonymous) > 2**63 - 1 or int(count) > 256
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), int(count), digest.decode("ascii")

    def _issue_priorities_xml_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name.lower(), value) for name, value in headers
            if name.lower() not in {b"cache-control", b"content-length"}
            and not name.lower().startswith(b"x-redmine-python-")
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/xml; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _issue_priorities_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(ISSUE_PRIORITIES_XML_PREFLIGHT_HEADER, self.issue_priorities_xml_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                try:
                    public = self._response_headers(raw)
                    length = next((value for name, value in public if name == b"content-length"), None)
                    if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                        raise ProxyUpstreamError
                    chunks = []
                    size = 0
                    async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                        size += len(chunk)
                        if size > self.limits.response_bytes:
                            raise ProxyUpstreamError
                        chunks.append(chunk)
                    return response.status_code, raw, public, b"".join(chunks), False
                except ProxyUpstreamError:
                    if not private:
                        raise
                    return response.status_code, raw, [], b"", True
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body, first_invalid = await fetch(True)
        if first_invalid:
            raise ProxyUpstreamError
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._issue_priorities_xml_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    issue_priorities_xml, self.issue_priorities_xml_database,
                    expected_anonymous_id=first[0], expected_count=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except (IssuePrioritiesXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body, second_invalid = await fetch(True)
        if second_invalid:
            raise ProxyUpstreamError
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._issue_priorities_xml_approval(second_status, second_raw, second_body)
        headers = self._issue_priorities_xml_headers(second_raw, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        self._verify_supervised_peer()
        return 200, headers, body, True

    def _enumeration_xml_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> tuple[bytes, Path, bytes, Callable[..., bytes]] | None:
        routes = (
            (DOCUMENT_CATEGORIES_XML_PATH, self.document_categories_xml_owner_mode,
             self.document_categories_xml_database, self.document_categories_xml_owner_token,
             document_categories_xml, DOCUMENT_CATEGORIES_XML_PREFIX),
            (TIME_ENTRY_ACTIVITIES_XML_PATH, self.time_entry_activities_xml_owner_mode,
             self.time_entry_activities_xml_database, self.time_entry_activities_xml_owner_token,
             time_entry_activities_xml, TIME_ENTRY_ACTIVITIES_XML_PREFIX),
        )
        selected = next((route for route in routes if route[0] == target), None)
        if selected is None or not selected[1] or (
            method != "GET" or path != target.decode("ascii") or body or more
            or [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]
        ):
            return None
        if any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        ):
            return None
        return selected[5], selected[2], selected[3], selected[4]

    @staticmethod
    def _enumeration_xml_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes, prefix: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {prefix + name for name in (b"preflight", b"anonymous-id", b"count", b"digest")}
        stable = {
            b"x-frame-options": b"SAMEORIGIN",
            b"x-xss-protection": b"1; mode=block",
            b"x-content-type-options": b"nosniff",
            b"x-download-options": b"noopen",
            b"x-permitted-cross-domain-policies": b"none",
            b"referrer-policy": b"strict-origin-when-cross-origin",
        }
        allowed = expected | set(stable) | {
            b"cache-control", b"content-length", b"date", b"x-request-id", b"x-runtime",
        }
        names = [name.lower() for name, _ in headers]
        normalized = {name.lower(): value for name, value in headers}
        date = normalized.get(b"date", b"")
        try:
            canonical_date = datetime.strptime(
                date.decode("ascii"), "%a, %d %b %Y %H:%M:%S GMT"
            ).strftime("%a, %d %b %Y %H:%M:%S GMT").encode("ascii")
        except (UnicodeError, ValueError):
            return None
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or len(names) != len(set(names))
            or any(name not in allowed for name in names)
            or canonical_date != date
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(normalized.get(name) != value for name, value in stable.items())
        ):
            return None
        values = dict(private)
        anonymous, count, digest = (
            values[prefix + b"anonymous-id"], values[prefix + b"count"],
            values[prefix + b"digest"],
        )
        if (
            values[prefix + b"preflight"] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or re.fullmatch(rb"(?:0|[1-9][0-9]{0,2})", count) is None
            or int(anonymous) > 2**63 - 1 or int(count) > 256
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), int(count), digest.decode("ascii")

    async def _enumeration_xml_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
        route: tuple[bytes, Path, bytes, Callable[..., bytes]],
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        prefix, database, token, renderer = route

        async def fetch(private: bool):
            request_headers = forwarded + ([(prefix + b"preflight", token)] if private else [])
            response = await client.send(httpx.Request("GET", url, headers=request_headers), stream=True)
            try:
                raw = response.headers.raw
                try:
                    public = self._response_headers(raw)
                    length = next((value for name, value in public if name == b"content-length"), None)
                    if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                        raise ProxyUpstreamError
                    chunks = []
                    size = 0
                    async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                        size += len(chunk)
                        if size > self.limits.response_bytes:
                            raise ProxyUpstreamError
                        chunks.append(chunk)
                    return response.status_code, raw, public, b"".join(chunks), False
                except ProxyUpstreamError:
                    if not private:
                        raise
                    return response.status_code, raw, [], b"", True
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body, first_invalid = await fetch(True)
        if first_invalid:
            raise ProxyUpstreamError
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._enumeration_xml_approval(first_status, first_raw, first_body, prefix)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    renderer, database, expected_anonymous_id=first[0],
                    expected_count=first[1], expected_digest=first[2],
                ), timeout=read_budget,
            )
        except (EnumerationXmlUnavailable, TimeoutError):
            raise ProxyUpstreamError
        second_status, second_raw, second_headers, second_body, second_invalid = await fetch(True)
        if second_invalid:
            raise ProxyUpstreamError
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._enumeration_xml_approval(second_status, second_raw, second_body, prefix)
        headers = self._issue_priorities_xml_headers(second_raw, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        self._verify_supervised_peer()
        return 200, headers, body, True

    def _issue_priorities_json_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if not self.issue_priorities_owner_mode or (
            method != "GET" or target != ISSUE_PRIORITIES_JSON_PATH
            or path != "/enumerations/issue_priorities.json" or body or more
        ):
            return False
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return False
        return not any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        )

    @staticmethod
    def _issue_priorities_json_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER,
            ISSUE_PRIORITIES_JSON_ANONYMOUS_ID_HEADER,
            ISSUE_PRIORITIES_JSON_COUNT_HEADER,
            ISSUE_PRIORITIES_JSON_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        anonymous = values[ISSUE_PRIORITIES_JSON_ANONYMOUS_ID_HEADER]
        count = values[ISSUE_PRIORITIES_JSON_COUNT_HEADER]
        digest = values[ISSUE_PRIORITIES_JSON_DIGEST_HEADER]
        if (
            values[ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or int(anonymous) > 2**63 - 1
            or re.fullmatch(rb"(0|[1-9][0-9]{0,2})", count) is None
            or int(count) > 256
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), int(count), digest.decode("ascii")

    def _issue_priorities_json_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name, value) for name, value in headers
            if name not in OWNER_REPLACED_HEADERS
            and not name.startswith(b"x-redmine-python-")
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _issue_priorities_json_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(ISSUE_PRIORITIES_JSON_PREFLIGHT_HEADER, self.issue_priorities_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._issue_priorities_json_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    issue_priorities_approved_json, self.issue_priorities_database,
                    expected_anonymous_id=first[0], expected_count=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except Exception as exc:
            raise ProxyUpstreamError from exc
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._issue_priorities_json_approval(second_status, second_raw, second_body)
        headers = self._issue_priorities_json_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        self._verify_supervised_peer()
        return 200, headers, body, True

    def _time_entry_activities_json_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if not self.time_entry_activities_owner_mode or (
            method != "GET" or target != TIME_ENTRY_ACTIVITIES_JSON_PATH
            or path != "/enumerations/time_entry_activities.json" or body or more
        ):
            return False
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return False
        return not any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        )

    @staticmethod
    def _time_entry_activities_json_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER,
            TIME_ENTRY_ACTIVITIES_JSON_ANONYMOUS_ID_HEADER,
            TIME_ENTRY_ACTIVITIES_JSON_COUNT_HEADER,
            TIME_ENTRY_ACTIVITIES_JSON_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        anonymous = values[TIME_ENTRY_ACTIVITIES_JSON_ANONYMOUS_ID_HEADER]
        count = values[TIME_ENTRY_ACTIVITIES_JSON_COUNT_HEADER]
        digest = values[TIME_ENTRY_ACTIVITIES_JSON_DIGEST_HEADER]
        if (
            values[TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or int(anonymous) > 2**63 - 1
            or re.fullmatch(rb"(0|[1-9][0-9]{0,2})", count) is None
            or int(count) > 256
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), int(count), digest.decode("ascii")

    def _time_entry_activities_json_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name, value) for name, value in headers
            if name not in OWNER_REPLACED_HEADERS
            and not name.startswith(b"x-redmine-python-")
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _time_entry_activities_json_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(TIME_ENTRY_ACTIVITIES_JSON_PREFLIGHT_HEADER, self.time_entry_activities_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._time_entry_activities_json_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    time_entry_activities_approved_json, self.time_entry_activities_database,
                    expected_anonymous_id=first[0], expected_count=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except Exception as exc:
            raise ProxyUpstreamError from exc
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._time_entry_activities_json_approval(second_status, second_raw, second_body)
        headers = self._time_entry_activities_json_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        self._verify_supervised_peer()
        return 200, headers, body, True

    def _document_categories_json_candidate(
        self, method: str, target: bytes, path: object, body: bytes,
        more: bool, headers: list[tuple[bytes, bytes]],
    ) -> bool:
        if not self.document_categories_owner_mode or (
            method != "GET" or target != DOCUMENT_CATEGORIES_JSON_PATH
            or path != "/enumerations/document_categories.json" or body or more
        ):
            return False
        if [value for name, value in headers if name == b"accept-encoding"] != [b"identity"]:
            return False
        return not any(
            name in OWNER_UNSUPPORTED_REQUEST_HEADERS or name in {
                b"authorization", b"proxy-authorization", b"cookie",
                b"x-redmine-api-key", b"x-redmine-switch-user",
                b"x-auth-request-user", b"x-remote-user", b"remote-user",
                b"forwarded", b"x-real-ip", b"x-original-url",
                b"x-rewrite-url", b"x-redmine-nometa",
            } or name.startswith(b"x-forwarded-")
            or name.startswith(b"x-redmine-python-")
            for name, _ in headers
        )

    @staticmethod
    def _document_categories_json_approval(
        status: int, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> tuple[int, int, str] | None:
        private = [(name.lower(), value) for name, value in headers
                   if name.lower().startswith(b"x-redmine-python-")]
        expected = {
            DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER,
            DOCUMENT_CATEGORIES_JSON_ANONYMOUS_ID_HEADER,
            DOCUMENT_CATEGORIES_JSON_COUNT_HEADER,
            DOCUMENT_CATEGORIES_JSON_DIGEST_HEADER,
        }
        if (
            status != 204 or body or len(private) != 4
            or {name for name, _ in private} != expected
            or [value for name, value in headers if name.lower() == b"cache-control"]
            != [b"private, no-store"]
            or [value for name, value in headers if name.lower() == b"content-length"]
            not in ([], [b"0"])
            or any(name.lower() in {
                b"etag", b"last-modified", b"expires", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            } for name, _ in headers)
        ):
            return None
        values = dict(private)
        anonymous = values[DOCUMENT_CATEGORIES_JSON_ANONYMOUS_ID_HEADER]
        count = values[DOCUMENT_CATEGORIES_JSON_COUNT_HEADER]
        digest = values[DOCUMENT_CATEGORIES_JSON_DIGEST_HEADER]
        if (
            values[DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(anonymous) is None
            or int(anonymous) > 2**63 - 1
            or re.fullmatch(rb"(0|[1-9][0-9]{0,2})", count) is None
            or int(count) > 256
            or OWNER_APPROVED_DIGEST.fullmatch(digest) is None
        ):
            return None
        return int(anonymous), int(count), digest.decode("ascii")

    def _document_categories_json_headers(
        self, headers: list[tuple[bytes, bytes]], body: bytes,
    ) -> list[tuple[bytes, bytes]] | None:
        if len(body) > self.limits.response_bytes:
            return None
        result = [
            (name, value) for name, value in headers
            if name not in OWNER_REPLACED_HEADERS
            and not name.startswith(b"x-redmine-python-")
        ]
        etag = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        result.extend((
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"max-age=0, private, must-revalidate"),
            (b"etag", b'W/"' + etag + b'"'),
        ))
        if len(result) > self.limits.header_count or sum(
            len(name) + len(value) for name, value in result
        ) > self.limits.header_total_bytes:
            return None
        return result

    async def _document_categories_json_reply(
        self, client: httpx.AsyncClient, url: httpx.URL,
        forwarded: list[tuple[bytes, bytes]], deadline: float,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes, bool]:
        async def fetch(private: bool):
            headers = forwarded + (
                [(DOCUMENT_CATEGORIES_JSON_PREFLIGHT_HEADER, self.document_categories_owner_token)]
                if private else []
            )
            response = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
            try:
                raw = response.headers.raw
                public = self._response_headers(raw)
                length = next((value for name, value in public if name == b"content-length"), None)
                if length is not None and (not length.isdigit() or int(length) > self.limits.response_bytes):
                    raise ProxyUpstreamError
                chunks = []
                size = 0
                async for chunk in response.aiter_raw(chunk_size=16 * 1024):
                    size += len(chunk)
                    if size > self.limits.response_bytes:
                        raise ProxyUpstreamError
                    chunks.append(chunk)
                return response.status_code, raw, public, b"".join(chunks)
            finally:
                await response.aclose()

        first_status, first_raw, first_headers, first_body = await fetch(True)
        if first_status != 204:
            return first_status, first_headers, first_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in first_raw):
            raise ProxyUpstreamError
        first = self._document_categories_json_approval(first_status, first_raw, first_body)
        if first is None:
            raise ProxyUpstreamError
        read_budget = min(
            SCALAR_READ_SECONDS,
            deadline - asyncio.get_running_loop().time() - SCALAR_SEND_RESERVE_SECONDS,
        )
        if read_budget < SCALAR_MIN_READ_SECONDS:
            raise ProxyUpstreamError
        try:
            body = await asyncio.wait_for(
                asyncio.to_thread(
                    document_categories_approved_json, self.document_categories_database,
                    expected_anonymous_id=first[0], expected_count=first[1],
                    expected_digest=first[2],
                ), timeout=read_budget,
            )
        except Exception as exc:
            raise ProxyUpstreamError from exc
        second_status, second_raw, second_headers, second_body = await fetch(True)
        if second_status != 204:
            return second_status, second_headers, second_body, False
        if not any(name.lower().startswith(b"x-redmine-python-") for name, _ in second_raw):
            raise ProxyUpstreamError
        second = self._document_categories_json_approval(second_status, second_raw, second_body)
        headers = self._document_categories_json_headers(second_headers, body) if second == first else None
        if headers is None:
            raise ProxyUpstreamError
        self._verify_supervised_peer()
        return 200, headers, body, True

    def _owned_json_request(
        self,
        method: str,
        target: bytes,
        body: bytes,
        more: bool,
        headers: list[tuple[bytes, bytes]],
    ) -> OwnedJSONRoute | None:
        if (
            method != "GET"
            or body
            or more
            or any(name in OWNER_UNSUPPORTED_REQUEST_HEADERS for name, _ in headers)
        ):
            return None
        route = self._owned_json_routes.get(target)
        if route is not None:
            if route.kind == "my_account":
                authorizations = [
                    value for name, value in headers if name == b"authorization"
                ]
                if (
                    len(authorizations) != 1
                    or re.fullmatch(
                        rb"Bearer [A-Za-z0-9._~+/-]{20,256}", authorizations[0]
                    ) is None
                    or any(
                        name in {
                            b"proxy-authorization", b"cookie", b"x-redmine-api-key",
                            b"x-redmine-switch-user", b"x-auth-request-user",
                            b"x-remote-user", b"remote-user", b"x-redmine-nometa",
                            b"x-real-ip", b"x-original-url", b"x-rewrite-url",
                            b"forwarded",
                        } or name.startswith(b"x-forwarded-")
                        or name.startswith(MY_ACCOUNT_PREFIX)
                        for name, _ in headers
                    )
                ):
                    return None
            if route.kind in {"empty_search", "issue_index", "time_entry_index", "news_global_index"} and any(
                name in {
                    b"authorization", b"proxy-authorization", b"x-redmine-api-key",
                    b"x-redmine-switch-user", b"cookie", b"x-redmine-nometa",
                    b"x-auth-request-user", b"x-remote-user", b"remote-user",
                    b"x-real-ip", b"x-original-url", b"x-rewrite-url", b"forwarded",
                } or name.startswith(b"x-forwarded-")
                for name, _ in headers
            ):
                return None
            if route.kind == "queries_index" and any(
                name in {b"authorization", b"x-redmine-api-key", b"x-redmine-switch-user",
                         b"cookie", b"x-redmine-nometa"}
                for name, _ in headers
            ):
                return None
            return route
        if any(name == b"x-redmine-nometa" for name, _ in headers):
            return None
        if self.files_index_owner_mode:
            match = FILES_INDEX_JSON_PATH.fullmatch(target)
            if match is not None:
                if any(
                    name in {
                        b"authorization", b"proxy-authorization", b"x-redmine-api-key",
                        b"x-redmine-switch-user", b"cookie", b"x-auth-request-user",
                        b"x-remote-user", b"remote-user", b"x-real-ip", b"x-original-url",
                        b"x-rewrite-url", b"forwarded",
                    } or name.startswith(b"x-forwarded-")
                    for name, _ in headers
                ):
                    return None
                project_id = int(match.group(1))
                if project_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "files_index", FILES_INDEX_PREFLIGHT_HEADER,
                    self.files_index_owner_token, self.files_index_database,
                    partial(
                        self._files_index_renderer, project_id=project_id,
                        trusted_origin="https://" + self.public_host.decode("ascii"),
                    ),
                )
        if self.attachment_metadata_owner_mode:
            match = ATTACHMENT_METADATA_JSON_PATH.fullmatch(target)
            if match is not None:
                if any(
                    name in {
                        b"authorization", b"proxy-authorization", b"x-redmine-api-key",
                        b"x-redmine-switch-user", b"cookie", b"x-auth-request-user",
                        b"x-remote-user", b"remote-user", b"x-real-ip", b"x-original-url",
                        b"x-rewrite-url", b"forwarded",
                    } or name.startswith(b"x-forwarded-")
                    for name, _ in headers
                ):
                    return None
                attachment_id = int(match.group(1))
                if attachment_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "attachment_metadata", ATTACHMENT_METADATA_PREFLIGHT_HEADER,
                    self.attachment_metadata_owner_token, self.attachment_metadata_database,
                    partial(
                        self._attachment_metadata_renderer,
                        attachment_id=attachment_id,
                        trusted_origin="https://" + self.public_host.decode("ascii"),
                    ),
                )
        if self.project_issue_index_owner_mode:
            match = PROJECT_ISSUE_INDEX_JSON_PATH.fullmatch(target)
            if match is not None:
                if any(
                    name in {
                        b"authorization", b"proxy-authorization", b"x-redmine-api-key",
                        b"x-redmine-switch-user", b"cookie", b"x-redmine-nometa",
                        b"x-auth-request-user", b"x-remote-user", b"remote-user",
                        b"x-real-ip", b"x-original-url", b"x-rewrite-url", b"forwarded",
                    } or name.startswith(b"x-forwarded-")
                    for name, _ in headers
                ):
                    return None
                return OwnedJSONRoute(
                    "project_issue_index", PROJECT_ISSUE_INDEX_PREFLIGHT_HEADER,
                    self.project_issue_index_owner_token, self.project_issue_index_database,
                    partial(
                        self._project_issue_index_renderer,
                        project_identifier=match.group(1).decode("ascii"),
                    ),
                )
        if self.custom_fields_index_owner_mode and target == CUSTOM_FIELDS_INDEX_JSON_PATH:
            api_keys = [value for name, value in headers if name == b"x-redmine-api-key"]
            if len(api_keys) != 1 or not api_keys[0] or any(
                name in {
                    b"authorization", b"proxy-authorization", b"cookie",
                    b"x-redmine-switch-user", b"x-auth-request-user",
                    b"x-remote-user", b"remote-user", b"x-real-ip",
                    b"x-original-url", b"x-rewrite-url", b"forwarded",
                } or name.startswith(b"x-forwarded-")
                for name, _ in headers
            ):
                return None
            return OwnedJSONRoute(
                "custom_fields_index", CUSTOM_FIELDS_INDEX_PREFLIGHT_HEADER,
                self.custom_fields_index_owner_token, self.custom_fields_index_database,
                custom_fields_index_json,
            )
        if self.users_index_owner_mode and target == USERS_INDEX_JSON_PATH:
            api_keys = [value for name, value in headers if name == b"x-redmine-api-key"]
            if len(api_keys) != 1 or not api_keys[0] or any(
                name in {
                    b"authorization", b"proxy-authorization", b"cookie",
                    b"x-redmine-switch-user", b"x-auth-request-user",
                    b"x-remote-user", b"remote-user", b"x-real-ip",
                    b"x-original-url", b"x-rewrite-url", b"forwarded",
                } or name.startswith(b"x-forwarded-")
                for name, _ in headers
            ):
                return None
            return OwnedJSONRoute(
                "users_index", USERS_INDEX_PREFLIGHT_HEADER,
                self.users_index_owner_token, self.users_index_database,
                users_index_json,
            )
        if self.issue_detail_owner_mode:
            match = ISSUE_JSON_PATH.fullmatch(target)
            if match is not None:
                if any(
                    name in {
                        b"authorization", b"proxy-authorization", b"cookie",
                        b"x-redmine-api-key", b"x-redmine-switch-user",
                        b"x-auth-request-user", b"x-remote-user", b"remote-user",
                        b"x-real-ip", b"x-original-url", b"x-rewrite-url",
                        b"forwarded",
                    } or name.startswith(b"x-forwarded-")
                    for name, _ in headers
                ):
                    return None
                issue_id = int(match.group(1))
                if issue_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "issue_detail", ISSUE_DETAIL_PREFLIGHT_HEADER,
                    self.issue_detail_owner_token, self.issue_detail_database,
                    partial(issue_detail_json, expected_issue_id=issue_id),
                )
        if self.users_detail_owner_mode:
            match = USERS_DETAIL_JSON_PATH.fullmatch(target)
            if match is not None:
                if any(name in {
                    b"authorization", b"proxy-authorization", b"cookie",
                    b"x-redmine-api-key", b"x-redmine-switch-user",
                    b"x-auth-request-user", b"x-remote-user",
                } or name.startswith(b"x-forwarded-") for name, _ in headers):
                    return None
                user_id = int(match.group(1))
                if user_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "users_detail", USERS_DETAIL_PREFLIGHT_HEADER,
                    self.users_detail_owner_token, self.users_detail_database,
                    partial(users_detail_json, user_id=user_id),
                )
        if self.projects_index_owner_mode and target == PROJECTS_INDEX_JSON_PATH:
            if any(
                name in {
                    b"authorization", b"proxy-authorization", b"cookie",
                    b"x-redmine-api-key", b"x-redmine-switch-user",
                    b"x-auth-request-user", b"x-remote-user", b"forwarded",
                } or name.startswith(b"x-forwarded-")
                for name, _ in headers
            ):
                return None
            return OwnedJSONRoute(
                "projects_index", PROJECTS_INDEX_PREFLIGHT_HEADER,
                self.projects_index_owner_token, self.projects_index_database,
                projects_index_json,
            )
        if self.wiki_private_index_owner_mode:
            match = WIKI_INDEX_JSON_PATH.fullmatch(target)
            if match is not None and any(name == b"x-redmine-api-key" for name, _ in headers):
                api_keys = [value for name, value in headers if name == b"x-redmine-api-key"]
                if len(api_keys) != 1 or not api_keys[0] or any(
                    name in {
                        b"authorization", b"proxy-authorization", b"cookie",
                        b"x-redmine-switch-user", b"x-auth-request-user",
                        b"x-remote-user", b"forwarded",
                    } or name.startswith(b"x-forwarded-")
                    for name, _ in headers
                ):
                    return None
                return OwnedJSONRoute(
                    "wiki_private_index", WIKI_PRIVATE_INDEX_PREFLIGHT_HEADER,
                    self.wiki_private_index_owner_token, self.wiki_private_index_database,
                    partial(wiki_private_index_json,
                            project_identifier=match.group(1).decode("ascii")),
                )
        if self.wiki_index_owner_mode:
            match = WIKI_INDEX_JSON_PATH.fullmatch(target)
            if match is not None:
                if any(
                    name in {
                        b"authorization", b"proxy-authorization", b"cookie",
                        b"x-redmine-api-key", b"x-redmine-switch-user",
                        b"x-auth-request-user", b"x-remote-user", b"forwarded",
                    } or name.startswith(b"x-forwarded-")
                    for name, _ in headers
                ):
                    return None
                identifier = match.group(1).decode("ascii")
                return OwnedJSONRoute(
                    "wiki_index", WIKI_INDEX_PREFLIGHT_HEADER,
                    self.wiki_index_owner_token, self.wiki_index_database,
                    partial(wiki_index_json, project_identifier=identifier),
                )
        if self.wiki_detail_owner_mode:
            match = WIKI_DETAIL_JSON_PATH.fullmatch(target)
            if match is not None:
                if any(
                    name in {
                        b"authorization", b"proxy-authorization", b"cookie",
                        b"x-redmine-api-key", b"x-redmine-switch-user",
                        b"x-auth-request-user", b"x-remote-user", b"forwarded",
                    } or name.startswith(b"x-forwarded-")
                    for name, _ in headers
                ):
                    return None
                return OwnedJSONRoute(
                    "wiki_detail", WIKI_DETAIL_PREFLIGHT_HEADER,
                    self.wiki_detail_owner_token, self.wiki_detail_database,
                    partial(wiki_detail_json, project_identifier=match.group(1).decode("ascii"),
                            page_title=match.group(2).decode("ascii")),
                )
        if self.wiki_revision_owner_mode:
            match = WIKI_REVISION_JSON_PATH.fullmatch(target)
            if match is not None:
                if any(
                    name in {
                        b"authorization", b"proxy-authorization", b"cookie",
                        b"x-redmine-api-key", b"x-redmine-switch-user",
                        b"x-auth-request-user", b"x-remote-user", b"forwarded",
                    } or name.startswith(b"x-forwarded-")
                    for name, _ in headers
                ):
                    return None
                version = int(match.group(3))
                if version > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "wiki_revision", WIKI_REVISION_PREFLIGHT_HEADER,
                    self.wiki_revision_owner_token, self.wiki_revision_database,
                    partial(wiki_revision_json,
                            project_identifier=match.group(1).decode("ascii"),
                            page_title=match.group(2).decode("ascii"),
                            version=version),
                )
        if self.project_owner_mode:
            match = PROJECT_JSON_PATH.fullmatch(target)
            if match is not None:
                project_id = int(match.group(1))
                if project_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "project", PROJECT_PREFLIGHT_HEADER,
                    self.project_owner_token, self.project_database,
                    partial(project_owned_json, project_id=project_id),
                )
        if self.group_detail_owner_mode:
            match = GROUP_DETAIL_JSON_PATH.fullmatch(target)
            if match is not None:
                group_id = int(match.group(1))
                if group_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "group_detail", GROUP_DETAIL_PREFLIGHT_HEADER,
                    self.group_detail_owner_token, self.group_detail_database,
                    partial(group_detail_json, group_id=group_id),
                )
        if self.role_detail_owner_mode:
            match = ROLE_DETAIL_JSON_PATH.fullmatch(target)
            if match is not None:
                role_id = int(match.group(1))
                if role_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "role_detail", ROLE_DETAIL_PREFLIGHT_HEADER,
                    self.role_detail_owner_token, self.role_detail_database,
                    partial(role_detail_json, role_id=role_id),
                )
        if self.versions_owner_mode:
            match = VERSIONS_JSON_PATH.fullmatch(target)
            if match is not None:
                return OwnedJSONRoute(
                    "versions", VERSIONS_PREFLIGHT_HEADER,
                    self.versions_owner_token, self.versions_database,
                    partial(versions_json, project_identifier=match.group(1).decode("ascii")),
                )
        if self.version_detail_owner_mode:
            match = VERSION_DETAIL_JSON_PATH.fullmatch(target)
            if match is not None:
                version_id = int(match.group(1))
                if version_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "version_detail", VERSION_DETAIL_PREFLIGHT_HEADER,
                    self.version_detail_owner_token, self.version_detail_database,
                    partial(version_detail_json, version_id=version_id),
                )
        if self.time_entry_detail_owner_mode:
            match = TIME_ENTRY_DETAIL_JSON_PATH.fullmatch(target)
            if match is not None:
                entry_id = int(match.group(1))
                if entry_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "time_entry_detail", TIME_ENTRY_DETAIL_PREFLIGHT_HEADER,
                    self.time_entry_detail_owner_token, self.time_entry_detail_database,
                    partial(time_entry_detail_json, entry_id=entry_id),
                )
        if self.membership_detail_owner_mode:
            match = MEMBERSHIP_DETAIL_JSON_PATH.fullmatch(target)
            if match is not None:
                member_id = int(match.group(1))
                if member_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "membership_detail", MEMBERSHIP_DETAIL_PREFLIGHT_HEADER,
                    self.membership_detail_owner_token, self.membership_detail_database,
                    partial(membership_detail_json, member_id=member_id),
                )
        if self.memberships_index_owner_mode:
            match = MEMBERSHIPS_INDEX_JSON_PATH.fullmatch(target)
            if match is not None:
                project_id = int(match.group(1))
                if project_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "memberships_index", MEMBERSHIPS_INDEX_PREFLIGHT_HEADER,
                    self.memberships_index_owner_token, self.memberships_index_database,
                    partial(memberships_index_json, project_id=project_id),
                )
        if self.issue_categories_owner_mode:
            match = ISSUE_CATEGORIES_JSON_PATH.fullmatch(target)
            if match is not None:
                project_id = int(match.group(1))
                if project_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "issue_categories", ISSUE_CATEGORIES_PREFLIGHT_HEADER,
                    self.issue_categories_owner_token, self.issue_categories_database,
                    partial(issue_categories_json, project_id=project_id),
                )
        if self.issue_category_detail_owner_mode:
            match = ISSUE_CATEGORY_DETAIL_JSON_PATH.fullmatch(target)
            if match is not None:
                category_id = int(match.group(1))
                if category_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "issue_category_detail", ISSUE_CATEGORY_DETAIL_PREFLIGHT_HEADER,
                    self.issue_category_detail_owner_token, self.issue_category_detail_database,
                    partial(issue_category_detail_json, category_id=category_id),
                )
        if self.documents_owner_mode:
            match = DOCUMENTS_JSON_PATH.fullmatch(target)
            if match is not None:
                project_id = int(match.group(1))
                if project_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "documents", DOCUMENTS_PREFLIGHT_HEADER,
                    self.documents_owner_token, self.documents_database,
                    partial(documents_json, project_id=project_id),
                )
        if self.document_detail_owner_mode:
            match = DOCUMENT_DETAIL_JSON_PATH.fullmatch(target)
            if match is not None:
                document_id = int(match.group(1))
                if document_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "document_detail", DOCUMENT_DETAIL_PREFLIGHT_HEADER,
                    self.document_detail_owner_token, self.document_detail_database,
                    partial(document_detail_json, document_id=document_id),
                )
        if self.news_detail_owner_mode:
            match = NEWS_DETAIL_JSON_PATH.fullmatch(target)
            if match is not None:
                news_id = int(match.group(1))
                if news_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "news_detail", NEWS_DETAIL_PREFLIGHT_HEADER,
                    self.news_detail_owner_token, self.news_detail_database,
                    partial(news_detail_json, news_id=news_id),
                )
        if self.news_index_owner_mode:
            match = NEWS_INDEX_JSON_PATH.fullmatch(target)
            if match is not None:
                project_id = int(match.group(1))
                if project_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "news_index", NEWS_INDEX_PREFLIGHT_HEADER,
                    self.news_index_owner_token, self.news_index_database,
                    partial(news_index_json, project_id=project_id),
                )
        if self.issue_relations_owner_mode:
            match = ISSUE_RELATIONS_JSON_PATH.fullmatch(target)
            if match is not None:
                issue_id = int(match.group(1))
                if issue_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "issue_relations", ISSUE_RELATIONS_PREFLIGHT_HEADER,
                    self.issue_relations_owner_token, self.issue_relations_database,
                    partial(issue_relations_json, issue_id=issue_id),
                )
        if self.issue_relation_detail_owner_mode:
            match = ISSUE_RELATION_DETAIL_JSON_PATH.fullmatch(target)
            if match is not None:
                relation_id = int(match.group(1))
                if relation_id > 2**63 - 1:
                    return None
                return OwnedJSONRoute(
                    "issue_relation_detail", ISSUE_RELATION_DETAIL_PREFLIGHT_HEADER,
                    self.issue_relation_detail_owner_token, self.issue_relation_detail_database,
                    partial(issue_relation_detail_json, relation_id=relation_id),
                )
        return None

    def _owned_json_headers(
        self, headers: list[tuple[bytes, bytes]], body_size: int,
        *, etag: bytes | None = None, cache_control: bytes = b"no-store",
    ) -> list[tuple[bytes, bytes]] | None:
        if body_size > self.limits.response_bytes:
            return None
        result = [
            (name, value)
            for name, value in headers
            if name not in OWNER_REPLACED_HEADERS
            and name not in OWNER_PREFLIGHT_HEADERS
            and not name.startswith(PROJECT_ISSUE_INDEX_PREFIX)
        ]
        result.extend(
            [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(body_size).encode("ascii")),
                (b"cache-control", cache_control),
            ]
        )
        if etag is not None:
            result.append((b"etag", etag))
        if (
            len(result) > self.limits.header_count
            or sum(len(name) + len(value) for name, value in result)
            > self.limits.header_total_bytes
        ):
            return None
        return result

    def _files_index_approval(
        self, response: httpx.Response, route: OwnedJSONRoute,
    ) -> dict[str, str] | None:
        if response.status_code != 204:
            return None
        raw = [(name.lower(), value) for name, value in response.headers.raw]
        fields = (
            "Preflight", "IDs", "Count", "Project-ID", "Anonymous-ID",
            "Role-ID", "Origin", "Digest",
        )
        names = {FILES_INDEX_PREFIX + field.lower().encode("ascii") for field in fields}
        private = [(name, value) for name, value in raw if name.startswith(FILES_INDEX_PREFIX)]
        if len(private) != len(names) or {name for name, _ in private} != names:
            return None
        if [value for name, value in raw if name == b"cache-control"] != [b"private, no-store"]:
            return None
        if [value for name, value in raw if name == b"content-length"] not in ([], [b"0"]):
            return None
        if any(
            name in {
                b"etag", b"last-modified", b"expires", b"pragma", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            }
            for name, _ in raw
        ):
            return None
        try:
            approval = {
                "X-Redmine-Python-Files-Index-" + field: next(
                    value for name, value in private
                    if name == FILES_INDEX_PREFIX + field.lower().encode("ascii")
                ).decode("ascii")
                for field in fields
            }
        except UnicodeDecodeError:
            return None
        if (
            approval["X-Redmine-Python-Files-Index-Preflight"] != "approved"
            or approval["X-Redmine-Python-Files-Index-Project-ID"]
            != str(route.render.keywords["project_id"])
            or approval["X-Redmine-Python-Files-Index-Origin"]
            != route.render.keywords["trusted_origin"]
        ):
            return None
        return approval

    def _attachment_metadata_approval(
        self, response: httpx.Response, route: OwnedJSONRoute,
    ) -> dict[str, str] | None:
        if response.status_code != 204:
            return None
        raw = [(name.lower(), value) for name, value in response.headers.raw]
        fields = (
            "Preflight", "Attachment-ID", "Project-ID", "Anonymous-ID",
            "Role-ID", "Origin", "Digest",
        )
        names = {ATTACHMENT_METADATA_PREFIX + field.lower().encode("ascii") for field in fields}
        private = [(name, value) for name, value in raw if name.startswith(ATTACHMENT_METADATA_PREFIX)]
        if len(private) != len(names) or {name for name, _ in private} != names:
            return None
        if [value for name, value in raw if name == b"cache-control"] != [b"private, no-store"]:
            return None
        if [value for name, value in raw if name == b"content-length"] not in ([], [b"0"]):
            return None
        if any(
            name in {
                b"etag", b"last-modified", b"expires", b"pragma", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            }
            for name, _ in raw
        ):
            return None
        try:
            approval = {
                "X-Redmine-Python-Attachment-Metadata-" + field: next(
                    value for name, value in private
                    if name == ATTACHMENT_METADATA_PREFIX + field.lower().encode("ascii")
                ).decode("ascii")
                for field in fields
            }
        except UnicodeDecodeError:
            return None
        for field in ("Attachment-ID", "Project-ID", "Anonymous-ID", "Role-ID"):
            value = approval["X-Redmine-Python-Attachment-Metadata-" + field]
            if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > 2**63 - 1:
                return None
        if (
            approval["X-Redmine-Python-Attachment-Metadata-Preflight"] != "approved"
            or approval["X-Redmine-Python-Attachment-Metadata-Attachment-ID"]
            != str(route.render.keywords["attachment_id"])
            or approval["X-Redmine-Python-Attachment-Metadata-Origin"]
            != route.render.keywords["trusted_origin"]
            or not re.fullmatch(
                r"[0-9a-f]{64}", approval["X-Redmine-Python-Attachment-Metadata-Digest"]
            )
        ):
            return None
        return approval

    @staticmethod
    def _project_issue_index_approval(
        response: httpx.Response, route: OwnedJSONRoute,
    ) -> dict[str, object] | None:
        if response.status_code != 204:
            return None
        raw = [(name.lower(), value) for name, value in response.headers.raw]
        private = [
            (name, value) for name, value in raw
            if name.startswith(PROJECT_ISSUE_INDEX_PREFIX)
        ]
        names = {
            PROJECT_ISSUE_INDEX_PREFIX + field for field in PROJECT_ISSUE_INDEX_FIELDS
        }
        if len(private) != len(names) or {name for name, _ in private} != names:
            return None
        if [value for name, value in raw if name == b"cache-control"] != [b"no-cache"]:
            return None
        if [value for name, value in raw if name == b"content-length"] not in ([], [b"0"]):
            return None
        if any(
            name in {
                b"etag", b"last-modified", b"expires", b"pragma", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            }
            for name, _ in raw
        ):
            return None
        fields = {
            field: next(
                value for name, value in private
                if name == PROJECT_ISSUE_INDEX_PREFIX + field
            )
            for field in PROJECT_ISSUE_INDEX_FIELDS
        }
        project_identifier = route.render.keywords["project_identifier"].encode("ascii")
        if (
            fields[b"preflight"] != b"approved"
            or fields[b"project-identifier"] != project_identifier
            or not OWNER_APPROVED_DIGEST.fullmatch(fields[b"digest"])
        ):
            return None
        numeric_fields = (b"project-id", b"anonymous-id", b"role-id")
        if any(
            OWNER_APPROVED_ID.fullmatch(fields[field]) is None
            or int(fields[field]) > 2**63 - 1
            for field in numeric_fields
        ):
            return None
        if (
            re.fullmatch(rb"(?:0|[1-9]|1[0-9]|2[0-5])", fields[b"count"]) is None
            or re.fullmatch(
                rb"(?:[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18}){0,24})?",
                fields[b"ids"],
            ) is None
        ):
            return None
        ids = (
            () if not fields[b"ids"]
            else tuple(int(value) for value in fields[b"ids"].split(b","))
        )
        if (
            len(ids) != int(fields[b"count"])
            or ids != tuple(sorted(set(ids), reverse=True))
            or any(identifier > 2**63 - 1 for identifier in ids)
        ):
            return None
        return {
            "expected_project_id": int(fields[b"project-id"]),
            "expected_ids": ids,
            "expected_count": len(ids),
            "expected_anonymous_id": int(fields[b"anonymous-id"]),
            "expected_role_id": int(fields[b"role-id"]),
            "expected_digest": fields[b"digest"].decode("ascii"),
        }

    def _my_account_approval(
        self, response: httpx.Response, route: OwnedJSONRoute,
    ) -> dict[str, str] | None:
        if response.status_code != 204:
            return None
        raw = [(name.lower(), value) for name, value in response.headers.raw]
        private = [(name, value) for name, value in raw if name.startswith(MY_ACCOUNT_PREFIX)]
        required = {
            MY_ACCOUNT_PREFLIGHT_HEADER, MY_ACCOUNT_USER_ID_HEADER,
            MY_ACCOUNT_DIGEST_HEADER,
        }
        if len(private) != 3 or {name for name, _ in private} != required:
            return None
        if [value for name, value in raw if name == b"cache-control"] != [b"private, no-store"]:
            return None
        if [value for name, value in raw if name == b"content-length"] not in ([], [b"0"]):
            return None
        if any(
            name in {
                b"etag", b"last-modified", b"expires", b"pragma", b"set-cookie",
                b"transfer-encoding", b"content-encoding", b"content-range",
            }
            for name, _ in raw
        ):
            return None
        approval = dict(private)
        if (
            approval[MY_ACCOUNT_PREFLIGHT_HEADER] != b"approved"
            or OWNER_APPROVED_ID.fullmatch(approval[MY_ACCOUNT_USER_ID_HEADER]) is None
            or int(approval[MY_ACCOUNT_USER_ID_HEADER]) > 2**63 - 1
            or OWNER_APPROVED_DIGEST.fullmatch(approval[MY_ACCOUNT_DIGEST_HEADER]) is None
        ):
            return None
        return {
            "user_id": approval[MY_ACCOUNT_USER_ID_HEADER].decode("ascii"),
            "digest": approval[MY_ACCOUNT_DIGEST_HEADER].decode("ascii"),
        }

    async def _http(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("scheme") != "https" or scope.get("root_path") not in (None, ""):
            await self._respond(send, 503)
            return
        path = scope.get("raw_path")
        if isinstance(path, bytes) and (
            COLLECTION.fullmatch(path)
            or CONNECTION.fullmatch(path)
            or CHANGE_REQUESTS.fullmatch(path)
            or CHANGE_REQUEST_OBSERVATION.fullmatch(path)
            or reconciliation_evidence_path(path)
            or DELIVERY.fullmatch(path)
            or issue_link_path(path)
        ):
            if self.git_gateway is None:
                await self._respond(send, 503)
            else:
                try:
                    self._require_private_socket()
                except OSError:
                    await self._respond(send, 503)
                else:
                    await self.git_gateway(scope, receive, send)
            return

        started = False
        acquired = False
        try:
            method = scope.get("method")
            if (
                not isinstance(method, str)
                or not method.isascii()
                or method != method.upper()
                or not HEADER_NAME.fullmatch(method.encode())
            ):
                raise ProxyClientError(400)
            if method.upper() == "CONNECT":
                raise ProxyClientError(405)
            target = self._target(scope)
            headers = self._headers(scope)
            peer = self._peer(scope)
            forwarded = self._forward_headers(headers, peer)
            declared = [value for name, value in headers if name == b"content-length"]
            length = None
            if declared:
                if not declared[0].isdigit() or len(declared[0]) > 20:
                    raise ProxyClientError(400)
                length = int(declared[0])
                if length > self.limits.request_bytes:
                    raise ProxyClientError(413)
            self._require_private_socket()
            await self._slot(self._http_slots)
            acquired = True
            deadline = asyncio.get_running_loop().time() + self.limits.request_seconds
            first = await self._first_body(receive, deadline)
            if first is None:
                return
            first_chunk, more = first
            if not more and length is not None and length != len(first_chunk):
                raise ProxyClientError(400)

            async def body_stream():
                size = len(first_chunk)
                if first_chunk:
                    yield first_chunk
                pending = more
                while pending:
                    event = await self._first_body(receive, deadline)
                    if event is None:
                        raise ProxyClientError(400)
                    chunk, pending = event
                    size += len(chunk)
                    if size > self.limits.request_bytes:
                        raise ProxyClientError(413)
                    if length is not None and size > length:
                        raise ProxyClientError(400)
                    if chunk:
                        yield chunk
                if length is not None and size != length:
                    raise ProxyClientError(400)

            url = httpx.URL("http://" + self.public_host.decode("ascii")).copy_with(
                raw_path=target
            )
            json_owner_candidate = self._issue_status_json_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            tracker_json_candidate = self._tracker_json_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            issue_priorities_xml_candidate = self._issue_priorities_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            enumeration_xml_candidate = self._enumeration_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            issue_priorities_json_candidate = self._issue_priorities_json_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            time_entry_activities_json_candidate = self._time_entry_activities_json_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            document_categories_json_candidate = self._document_categories_json_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            xml_owner_candidate = self._issue_status_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            tracker_xml_candidate = self._tracker_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            roles_xml_candidate = self._roles_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            queries_xml_candidate = self._queries_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            projects_xml_candidate = self._projects_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            project_detail_xml_candidate = self._project_detail_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            news_detail_xml_candidate = self._news_detail_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            project_news_index_xml_candidate = self._project_news_index_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            news_global_index_xml_candidate = self._news_global_index_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            project_versions_index_xml_candidate = self._project_versions_index_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            project_files_index_xml_candidate = self._project_files_index_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            project_documents_index_xml_candidate = self._project_documents_index_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            document_detail_xml_candidate = self._document_detail_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            version_detail_xml_candidate = self._version_detail_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            issue_relation_detail_xml_candidate = self._issue_relation_detail_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            issue_relations_index_xml_candidate = self._issue_relations_index_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            issue_category_detail_xml_candidate = self._issue_category_detail_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            issue_categories_index_xml_candidate = self._issue_categories_index_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            wiki_index_xml_candidate = self._wiki_index_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            role_detail_xml_candidate = self._role_detail_xml_candidate(
                method, target, scope.get("path"), first_chunk, more, headers,
            )
            owner_route = self._owned_json_request(
                method, target, first_chunk, more, headers
            )
            if not self._owner_admitted():
                if not (
                    (json_owner_candidate or tracker_json_candidate or issue_priorities_json_candidate
                     or time_entry_activities_json_candidate or document_categories_json_candidate)
                    and self._supervised_reference_request(headers, b"application/json")
                ):
                    json_owner_candidate = tracker_json_candidate = None
                    issue_priorities_json_candidate = time_entry_activities_json_candidate = None
                    document_categories_json_candidate = None
                if not (
                    (xml_owner_candidate or tracker_xml_candidate or issue_priorities_xml_candidate
                     or enumeration_xml_candidate)
                    and self._supervised_reference_request(headers, b"application/xml")
                ):
                    xml_owner_candidate = tracker_xml_candidate = None
                    issue_priorities_xml_candidate = enumeration_xml_candidate = None
                roles_xml_candidate = queries_xml_candidate = None
                projects_xml_candidate = project_detail_xml_candidate = None
                news_detail_xml_candidate = project_news_index_xml_candidate = None
                news_global_index_xml_candidate = project_versions_index_xml_candidate = None
                project_files_index_xml_candidate = project_documents_index_xml_candidate = None
                document_detail_xml_candidate = version_detail_xml_candidate = None
                issue_relation_detail_xml_candidate = issue_category_detail_xml_candidate = None
                issue_relations_index_xml_candidate = None
                issue_categories_index_xml_candidate = wiki_index_xml_candidate = None
                role_detail_xml_candidate = owner_route = None
            if owner_route is not None and owner_route.kind == "news_global_index" and any(
                name.lower().startswith(NEWS_GLOBAL_INDEX_HEADER_PREFIX)
                for name, _ in scope.get("headers", ())
            ):
                owner_route = None
            if owner_route is not None and owner_route.kind in {
                "versions", "version_detail", "time_entry_detail", "membership_detail",
                "memberships_index", "queries_index", "issue_index",
                "project_issue_index",
                "time_entry_index", "files_index", "news_global_index",
                "attachment_metadata", "my_account",
                "empty_search", "users_detail",
                "projects_index", "custom_fields_index", "users_index", "issue_detail", "wiki_index", "wiki_private_index",
                "wiki_detail", "wiki_revision",
            }:
                if scope.get("path") != target.decode("ascii"):
                    owner_route = None
            request_headers = forwarded
            if owner_route is not None:
                request_headers = forwarded + [
                    (owner_route.marker, owner_route.token)
                ]
            request = httpx.Request(
                method,
                url,
                headers=request_headers,
                content=body_stream() if first_chunk or more else None,
            )
            transport = self._http_transport()
            timeout = self._upstream_timeout()
            async with httpx.AsyncClient(
                transport=transport, trust_env=False, timeout=timeout
            ) as client:
                response_deadline = (
                    asyncio.get_running_loop().time() + self.limits.response_seconds
                )
                async with asyncio.timeout_at(response_deadline):
                    if json_owner_candidate:
                        json_status, json_headers, json_body, json_owned = (
                            await self._issue_status_json_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": json_status,
                            "headers": json_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": json_body})
                        if json_owned:
                            self.issue_status_owned_responses += 1
                        return
                    if tracker_json_candidate:
                        tracker_json_status, tracker_json_headers, tracker_json_body, tracker_owned = (
                            await self._tracker_json_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": tracker_json_status,
                            "headers": tracker_json_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": tracker_json_body})
                        if tracker_owned:
                            self.trackers_owned_responses += 1
                        return
                    if issue_priorities_xml_candidate:
                        priority_xml_status, priority_xml_headers, priority_xml_body, priority_xml_owned = (
                            await self._issue_priorities_xml_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": priority_xml_status,
                            "headers": priority_xml_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": priority_xml_body})
                        if priority_xml_owned:
                            self.issue_priorities_xml_owned_responses += 1
                        return
                    if enumeration_xml_candidate:
                        enum_status, enum_headers, enum_body, enum_owned = (
                            await self._enumeration_xml_reply(
                                client, url, forwarded, response_deadline,
                                enumeration_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": enum_status,
                            "headers": enum_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": enum_body})
                        if enum_owned:
                            if target == DOCUMENT_CATEGORIES_XML_PATH:
                                self.document_categories_xml_owned_responses += 1
                            else:
                                self.time_entry_activities_xml_owned_responses += 1
                        return
                    if issue_priorities_json_candidate:
                        priority_status, priority_headers, priority_body, priority_owned = (
                            await self._issue_priorities_json_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": priority_status,
                            "headers": priority_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": priority_body})
                        if priority_owned:
                            self.issue_priorities_owned_responses += 1
                        return
                    if time_entry_activities_json_candidate:
                        activity_status, activity_headers, activity_body, activity_owned = (
                            await self._time_entry_activities_json_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": activity_status,
                            "headers": activity_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": activity_body})
                        if activity_owned:
                            self.time_entry_activities_owned_responses += 1
                        return
                    if document_categories_json_candidate:
                        category_status, category_headers, category_body, category_owned = (
                            await self._document_categories_json_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": category_status,
                            "headers": category_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": category_body})
                        if category_owned:
                            self.document_categories_owned_responses += 1
                        return
                    if xml_owner_candidate:
                        xml_status, xml_headers, xml_body, xml_owned = (
                            await self._issue_status_xml_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": xml_status,
                            "headers": xml_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": xml_body})
                        if xml_owned:
                            self.issue_status_xml_owned_responses += 1
                        return
                    if tracker_xml_candidate:
                        tracker_xml_status, tracker_xml_headers, tracker_xml_body, tracker_owned = (
                            await self._tracker_xml_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": tracker_xml_status,
                            "headers": tracker_xml_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": tracker_xml_body})
                        if tracker_owned:
                            self.tracker_xml_owned_responses += 1
                        return
                    if roles_xml_candidate:
                        roles_xml_status, roles_xml_headers, roles_xml_body, roles_owned = (
                            await self._roles_xml_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": roles_xml_status,
                            "headers": roles_xml_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": roles_xml_body})
                        if roles_owned:
                            self.roles_xml_owned_responses += 1
                        return
                    if queries_xml_candidate:
                        query_status, query_headers, query_body, query_owned = (
                            await self._queries_xml_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": query_status,
                            "headers": query_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": query_body})
                        if query_owned:
                            self.queries_xml_owned_responses += 1
                        return
                    if projects_xml_candidate:
                        project_status, project_headers, project_body, project_owned = (
                            await self._projects_xml_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": project_status,
                            "headers": project_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": project_body})
                        if project_owned:
                            self.projects_xml_owned_responses += 1
                        return
                    if project_detail_xml_candidate is not None:
                        detail_status, detail_headers, detail_body, detail_owned = (
                            await self._project_detail_xml_reply(
                                client, url, forwarded, response_deadline,
                                project_detail_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": detail_status,
                            "headers": detail_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": detail_body})
                        if detail_owned:
                            self.project_detail_xml_owned_responses += 1
                        return
                    if news_detail_xml_candidate is not None:
                        detail_status, detail_headers, detail_body, detail_owned = (
                            await self._news_detail_xml_reply(
                                client, url, forwarded, response_deadline,
                                news_detail_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": detail_status,
                            "headers": detail_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": detail_body})
                        if detail_owned:
                            self.news_detail_xml_owned_responses += 1
                        return
                    if project_news_index_xml_candidate is not None:
                        index_status, index_headers, index_body, index_owned = (
                            await self._project_news_index_xml_reply(
                                client, url, forwarded, response_deadline,
                                project_news_index_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": index_status,
                            "headers": index_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": index_body})
                        if index_owned:
                            self.project_news_index_xml_owned_responses += 1
                        return
                    if news_global_index_xml_candidate:
                        index_status, index_headers, index_body, index_owned = (
                            await self._news_global_index_xml_reply(
                                client, url, forwarded, response_deadline,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": index_status,
                            "headers": index_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": index_body})
                        if index_owned:
                            self.news_global_index_xml_owned_responses += 1
                        return
                    if project_versions_index_xml_candidate is not None:
                        index_status, index_headers, index_body, index_owned = (
                            await self._project_versions_index_xml_reply(
                                client, url, forwarded, response_deadline,
                                project_versions_index_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": index_status,
                            "headers": index_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": index_body})
                        if index_owned:
                            self.project_versions_index_xml_owned_responses += 1
                        return
                    if project_files_index_xml_candidate is not None:
                        index_status, index_headers, index_body, index_owned = (
                            await self._project_files_index_xml_reply(
                                client, url, forwarded, response_deadline,
                                project_files_index_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": index_status,
                            "headers": index_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": index_body})
                        if index_owned:
                            self.project_files_index_xml_owned_responses += 1
                        return
                    if project_documents_index_xml_candidate is not None:
                        index_status, index_headers, index_body, index_owned = (
                            await self._project_documents_index_xml_reply(
                                client, url, forwarded, response_deadline,
                                project_documents_index_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": index_status,
                            "headers": index_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": index_body})
                        if index_owned:
                            self.project_documents_index_xml_owned_responses += 1
                        return
                    if document_detail_xml_candidate is not None:
                        detail_status, detail_headers, detail_body, detail_owned = (
                            await self._document_detail_xml_reply(
                                client, url, forwarded, response_deadline,
                                document_detail_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": detail_status,
                            "headers": detail_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": detail_body})
                        if detail_owned:
                            self.document_detail_xml_owned_responses += 1
                        return
                    if version_detail_xml_candidate is not None:
                        detail_status, detail_headers, detail_body, detail_owned = (
                            await self._version_detail_xml_reply(
                                client, url, forwarded, response_deadline,
                                version_detail_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": detail_status,
                            "headers": detail_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": detail_body})
                        if detail_owned:
                            self.version_detail_xml_owned_responses += 1
                        return
                    if issue_relation_detail_xml_candidate is not None:
                        detail_status, detail_headers, detail_body, detail_owned = (
                            await self._issue_relation_detail_xml_reply(
                                client, url, forwarded, response_deadline,
                                issue_relation_detail_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": detail_status,
                            "headers": detail_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": detail_body})
                        if detail_owned:
                            self.issue_relation_detail_xml_owned_responses += 1
                        return
                    if issue_relations_index_xml_candidate is not None:
                        issue_id, api_key = issue_relations_index_xml_candidate
                        index_status, index_headers, index_body, index_owned = (
                            await self._issue_relations_index_xml_reply(
                                client, url, forwarded, response_deadline,
                                issue_id, api_key,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": index_status,
                            "headers": index_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": index_body})
                        if index_owned:
                            self.issue_relations_index_xml_owned_responses += 1
                        return
                    if issue_category_detail_xml_candidate is not None:
                        detail_status, detail_headers, detail_body, detail_owned = (
                            await self._issue_category_detail_xml_reply(
                                client, url, forwarded, response_deadline,
                                issue_category_detail_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": detail_status,
                            "headers": detail_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": detail_body})
                        if detail_owned:
                            self.issue_category_detail_xml_owned_responses += 1
                        return
                    if issue_categories_index_xml_candidate is not None:
                        index_status, index_headers, index_body, index_owned = (
                            await self._issue_categories_index_xml_reply(
                                client, url, forwarded, response_deadline,
                                issue_categories_index_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": index_status,
                            "headers": index_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": index_body})
                        if index_owned:
                            self.issue_categories_index_xml_owned_responses += 1
                        return
                    if wiki_index_xml_candidate is not None:
                        index_status, index_headers, index_body, index_owned = (
                            await self._wiki_index_xml_reply(
                                client, url, forwarded, response_deadline,
                                wiki_index_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": index_status,
                            "headers": index_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": index_body})
                        if index_owned:
                            self.wiki_index_xml_owned_responses += 1
                        return
                    if role_detail_xml_candidate is not None:
                        detail_status, detail_headers, detail_body, detail_owned = (
                            await self._role_detail_xml_reply(
                                client, url, forwarded, response_deadline,
                                role_detail_xml_candidate,
                            )
                        )
                        await send({
                            "type": "http.response.start", "status": detail_status,
                            "headers": detail_headers,
                        })
                        started = True
                        await send({"type": "http.response.body", "body": detail_body})
                        if detail_owned:
                            self.role_detail_xml_owned_responses += 1
                        return
                    response = await client.send(request, stream=True)
                    try:
                        response_headers = self._response_headers(response.headers.raw)
                        approved = (
                            [
                                value
                                for name, value in response.headers.raw
                                if name.lower() == owner_route.marker
                            ]
                            if owner_route is not None
                            else []
                        )
                        project_issue_normal_204 = (
                            owner_route is not None
                            and owner_route.kind == "project_issue_index"
                            and response.status_code == 204
                            and not any(
                                name.lower().startswith(PROJECT_ISSUE_INDEX_PREFIX)
                                for name, _ in response.headers.raw
                            )
                        )
                        files_approval = None
                        attachment_approval = None
                        project_issue_approval = None
                        my_account_approval = None
                        private_second_passthrough = False
                        second_fallback = False
                        if (
                            owner_route is not None and response.status_code == 204
                            and not (
                                owner_route.kind == "attachment_metadata"
                                and not any(
                                    name.lower().startswith(ATTACHMENT_METADATA_PREFIX)
                                    for name, _ in response.headers.raw
                                )
                                or owner_route.kind == "my_account"
                                and not any(
                                    name.lower().startswith(MY_ACCOUNT_PREFIX)
                                    for name, _ in response.headers.raw
                                )
                            )
                        ):
                            if approved == [ISSUE_STATUS_PREFLIGHT_APPROVED]:
                                rendered = None
                                render = owner_route.render
                                if owner_route.kind == "project":
                                    version_digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == PROJECT_VERSION_DIGEST_HEADER
                                    ]
                                    if len(version_digests) == 1 and OWNER_APPROVED_DIGEST.fullmatch(
                                        version_digests[0]
                                    ):
                                        render = partial(
                                            render,
                                            expected_version_digest=version_digests[0].decode("ascii"),
                                        )
                                    elif version_digests:
                                        render = None
                                if owner_route.kind == "role_detail":
                                    bound_ids = []
                                    for header in (
                                        ROLE_DETAIL_ROLE_ID_HEADER, ROLE_DETAIL_ADMIN_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == ROLE_DETAIL_DIGEST_HEADER
                                    ]
                                    if (
                                        len(bound_ids) == 2 and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                    ):
                                        render = partial(
                                            render, expected_role_id=bound_ids[0],
                                            expected_admin_id=bound_ids[1],
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                if owner_route.kind == "versions":
                                    bound_ids = []
                                    for header in (
                                        VERSIONS_PROJECT_ID_HEADER, VERSIONS_ADMIN_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == VERSIONS_DIGEST_HEADER
                                    ]
                                    if (
                                        len(bound_ids) == 2 and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                    ):
                                        render = partial(
                                            render, expected_project_id=bound_ids[0],
                                            expected_admin_id=bound_ids[1],
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                if owner_route.kind == "version_detail":
                                    bound_ids = []
                                    for header in (
                                        VERSION_DETAIL_VERSION_ID_HEADER,
                                        VERSION_DETAIL_PROJECT_ID_HEADER,
                                        VERSION_DETAIL_ADMIN_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == VERSION_DETAIL_DIGEST_HEADER
                                    ]
                                    if (
                                        len(bound_ids) == 3 and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                        and bound_ids[0] == owner_route.render.keywords["version_id"]
                                    ):
                                        render = partial(
                                            render, expected_project_id=bound_ids[1],
                                            expected_admin_id=bound_ids[2],
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                if owner_route.kind == "time_entry_detail":
                                    bound_ids = []
                                    for header in (
                                        TIME_ENTRY_DETAIL_ENTRY_ID_HEADER,
                                        TIME_ENTRY_DETAIL_PROJECT_ID_HEADER,
                                        TIME_ENTRY_DETAIL_ADMIN_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == TIME_ENTRY_DETAIL_DIGEST_HEADER
                                    ]
                                    if (
                                        len(bound_ids) == 3 and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                        and bound_ids[0] == owner_route.render.keywords["entry_id"]
                                    ):
                                        render = partial(
                                            render, expected_project_id=bound_ids[1],
                                            expected_admin_id=bound_ids[2],
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                if owner_route.kind == "membership_detail":
                                    bound_ids = []
                                    for header in (
                                        MEMBERSHIP_DETAIL_MEMBER_ID_HEADER,
                                        MEMBERSHIP_DETAIL_PROJECT_ID_HEADER,
                                        MEMBERSHIP_DETAIL_ADMIN_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == MEMBERSHIP_DETAIL_DIGEST_HEADER
                                    ]
                                    if (
                                        len(bound_ids) == 3 and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                        and bound_ids[0] == owner_route.render.keywords["member_id"]
                                    ):
                                        render = partial(
                                            render, expected_project_id=bound_ids[1],
                                            expected_admin_id=bound_ids[2],
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                if owner_route.kind == "memberships_index":
                                    bound_ids = []
                                    for header in (
                                        MEMBERSHIPS_INDEX_PROJECT_ID_HEADER,
                                        MEMBERSHIPS_INDEX_ADMIN_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == MEMBERSHIPS_INDEX_DIGEST_HEADER
                                    ]
                                    if (
                                        len(bound_ids) == 2 and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                        and bound_ids[0] == owner_route.render.keywords["project_id"]
                                    ):
                                        render = partial(
                                            render, expected_admin_id=bound_ids[1],
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                if owner_route.kind == "queries_index":
                                    anonymous_ids = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == QUERIES_INDEX_ANONYMOUS_ID_HEADER
                                    ]
                                    counts = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == QUERIES_INDEX_COUNT_HEADER
                                    ]
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == QUERIES_INDEX_DIGEST_HEADER
                                    ]
                                    if (
                                        len(anonymous_ids) == 1
                                        and OWNER_APPROVED_ID.fullmatch(anonymous_ids[0])
                                        and int(anonymous_ids[0]) <= 2**63 - 1
                                        and len(counts) == 1
                                        and re.fullmatch(rb"(?:0|[1-9][0-9]?)", counts[0])
                                        and int(counts[0]) <= 25
                                        and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                    ):
                                        render = partial(
                                            render,
                                            expected_anonymous_id=int(anonymous_ids[0]),
                                            expected_count=int(counts[0]),
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                if owner_route.kind == "project_issue_index":
                                    project_issue_approval = self._project_issue_index_approval(
                                        response, owner_route,
                                    )
                                    if (
                                        project_issue_approval is not None
                                        and await response.aread() == b""
                                    ):
                                        render = partial(render, **project_issue_approval)
                                    else:
                                        render = None
                                if owner_route.kind == "issue_index":
                                    def issue_index_values(header: bytes) -> list[bytes]:
                                        return [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]

                                    id_headers = issue_index_values(ISSUE_INDEX_IDS_HEADER)
                                    count_headers = issue_index_values(ISSUE_INDEX_COUNT_HEADER)
                                    anonymous_headers = issue_index_values(ISSUE_INDEX_ANONYMOUS_ID_HEADER)
                                    role_headers = issue_index_values(ISSUE_INDEX_ROLE_ID_HEADER)
                                    digest_headers = issue_index_values(ISSUE_INDEX_DIGEST_HEADER)
                                    forbidden_response_headers = {
                                        b"etag", b"last-modified", b"expires", b"pragma",
                                        b"set-cookie", b"transfer-encoding", b"content-range",
                                        b"content-encoding",
                                    }
                                    if (
                                        len(id_headers) == 1 and len(id_headers[0]) <= 499
                                        and re.fullmatch(
                                            rb"(?:[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18}){0,24})?",
                                            id_headers[0],
                                        )
                                        and len(count_headers) == 1
                                        and re.fullmatch(rb"(?:0|[1-9]|1[0-9]|2[0-5])", count_headers[0])
                                        and len(anonymous_headers) == 1
                                        and OWNER_APPROVED_ID.fullmatch(anonymous_headers[0])
                                        and int(anonymous_headers[0]) <= 2**63 - 1
                                        and len(role_headers) == 1
                                        and OWNER_APPROVED_ID.fullmatch(role_headers[0])
                                        and int(role_headers[0]) <= 2**63 - 1
                                        and len(digest_headers) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digest_headers[0])
                                        and issue_index_values(b"cache-control") == [b"no-cache"]
                                        and issue_index_values(b"content-length") in ([], [b"0"])
                                        and not any(
                                            name.lower() in forbidden_response_headers
                                            for name, _ in response.headers.raw
                                        )
                                    ):
                                        ids = (
                                            () if not id_headers[0]
                                            else tuple(int(value) for value in id_headers[0].split(b","))
                                        )
                                        count = int(count_headers[0])
                                        if (
                                            count == len(ids)
                                            and ids == tuple(sorted(set(ids), reverse=True))
                                            and all(value <= 2**63 - 1 for value in ids)
                                        ):
                                            render = partial(
                                                render, expected_ids=ids,
                                                expected_count=count,
                                                expected_anonymous_id=int(anonymous_headers[0]),
                                                expected_role_id=int(role_headers[0]),
                                                expected_digest=digest_headers[0].decode("ascii"),
                                            )
                                        else:
                                            render = None
                                    else:
                                        render = None
                                if owner_route.kind == "time_entry_index":
                                    def time_entry_index_values(header: bytes) -> list[bytes]:
                                        return [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]

                                    id_headers = time_entry_index_values(TIME_ENTRY_INDEX_IDS_HEADER)
                                    count_headers = time_entry_index_values(TIME_ENTRY_INDEX_COUNT_HEADER)
                                    anonymous_headers = time_entry_index_values(TIME_ENTRY_INDEX_ANONYMOUS_ID_HEADER)
                                    role_headers = time_entry_index_values(TIME_ENTRY_INDEX_ROLE_ID_HEADER)
                                    digest_headers = time_entry_index_values(TIME_ENTRY_INDEX_DIGEST_HEADER)
                                    forbidden_response_headers = {
                                        b"etag", b"last-modified", b"expires", b"pragma",
                                        b"set-cookie", b"transfer-encoding", b"content-range",
                                        b"content-encoding",
                                    }
                                    if (
                                        len(id_headers) == 1 and len(id_headers[0]) <= 499
                                        and re.fullmatch(
                                            rb"(?:[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18}){0,24})?",
                                            id_headers[0],
                                        )
                                        and len(count_headers) == 1
                                        and re.fullmatch(rb"(?:0|[1-9]|1[0-9]|2[0-5])", count_headers[0])
                                        and len(anonymous_headers) == 1
                                        and OWNER_APPROVED_ID.fullmatch(anonymous_headers[0])
                                        and int(anonymous_headers[0]) <= 2**63 - 1
                                        and len(role_headers) == 1
                                        and OWNER_APPROVED_ID.fullmatch(role_headers[0])
                                        and int(role_headers[0]) <= 2**63 - 1
                                        and len(digest_headers) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digest_headers[0])
                                        and time_entry_index_values(b"cache-control") == [b"no-cache"]
                                        and time_entry_index_values(b"content-length") in ([], [b"0"])
                                        and not any(
                                            name.lower() in forbidden_response_headers
                                            for name, _ in response.headers.raw
                                        )
                                    ):
                                        ids = (
                                            () if not id_headers[0]
                                            else tuple(int(value) for value in id_headers[0].split(b","))
                                        )
                                        count = int(count_headers[0])
                                        if (
                                            count == len(ids)
                                            and len(set(ids)) == len(ids)
                                            and all(value <= 2**63 - 1 for value in ids)
                                        ):
                                            render = partial(
                                                render, expected_ids=ids,
                                                expected_count=count,
                                                expected_anonymous_id=int(anonymous_headers[0]),
                                                expected_role_id=int(role_headers[0]),
                                                expected_digest=digest_headers[0].decode("ascii"),
                                            )
                                        else:
                                            render = None
                                    else:
                                        render = None
                                if owner_route.kind == "files_index":
                                    files_approval = self._files_index_approval(response, owner_route)
                                    if files_approval is not None and await response.aread() == b"":
                                        render = partial(render, approval=files_approval)
                                    else:
                                        render = None
                                if owner_route.kind == "attachment_metadata":
                                    attachment_approval = self._attachment_metadata_approval(response, owner_route)
                                    if attachment_approval is not None and await response.aread() == b"":
                                        render = partial(render, approval=attachment_approval)
                                    else:
                                        render = None
                                if owner_route.kind == "my_account":
                                    my_account_approval = self._my_account_approval(response, owner_route)
                                    if my_account_approval is not None and await response.aread() == b"":
                                        render = partial(
                                            render,
                                            expected_user_id=int(my_account_approval["user_id"]),
                                            expected_digest=my_account_approval["digest"],
                                        )
                                    else:
                                        render = None
                                news_global_approval = None
                                if owner_route.kind == "news_global_index":
                                    news_global_approval = _news_global_index_approval(response)
                                    if news_global_approval is None:
                                        render = None
                                    else:
                                        render = partial(
                                            render,
                                            expected_ids=news_global_approval.ids,
                                            expected_count=news_global_approval.count,
                                            expected_project_id=news_global_approval.project_id,
                                            expected_anonymous_id=news_global_approval.anonymous_id,
                                            expected_group_id=news_global_approval.group_id,
                                            expected_role_id=news_global_approval.role_id,
                                            expected_role_digest=news_global_approval.role_digest,
                                            expected_digest=news_global_approval.digest,
                                        )
                                        async for chunk in response.aiter_raw(chunk_size=1):
                                            if chunk:
                                                render = None
                                                break
                                if owner_route.kind == "users_detail":
                                    cache_headers = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == b"cache-control"
                                    ]
                                    cache_validators = {
                                        b"etag", b"last-modified", b"expires", b"pragma",
                                    }
                                    user_ids = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == USERS_DETAIL_USER_ID_HEADER
                                    ]
                                    anonymous_ids = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == USERS_DETAIL_ANONYMOUS_ID_HEADER
                                    ]
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == USERS_DETAIL_DIGEST_HEADER
                                    ]
                                    if (
                                        cache_headers == [b"no-cache"]
                                        and not any(
                                            name.lower() in cache_validators
                                            for name, _ in response.headers.raw
                                        )
                                        and len(user_ids) == 1
                                        and OWNER_APPROVED_ID.fullmatch(user_ids[0])
                                        and int(user_ids[0]) == owner_route.render.keywords["user_id"]
                                        and len(anonymous_ids) == 1
                                        and OWNER_APPROVED_ID.fullmatch(anonymous_ids[0])
                                        and int(anonymous_ids[0]) <= 2**63 - 1
                                        and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                    ):
                                        render = partial(
                                            render,
                                            expected_anonymous_id=int(anonymous_ids[0]),
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                if owner_route.kind == "custom_fields_index":
                                    def custom_field_values(header: bytes) -> list[bytes]:
                                        return [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]

                                    admin_ids = custom_field_values(CUSTOM_FIELDS_INDEX_ADMIN_ID_HEADER)
                                    id_headers = custom_field_values(CUSTOM_FIELDS_INDEX_IDS_HEADER)
                                    counts = custom_field_values(CUSTOM_FIELDS_INDEX_COUNT_HEADER)
                                    digests = custom_field_values(CUSTOM_FIELDS_INDEX_DIGEST_HEADER)
                                    cache_headers = custom_field_values(b"cache-control")
                                    cache_validators = {
                                        b"etag", b"last-modified", b"expires", b"pragma",
                                    }
                                    if (
                                        len(admin_ids) == 1
                                        and OWNER_APPROVED_ID.fullmatch(admin_ids[0])
                                        and int(admin_ids[0]) <= 2**63 - 1
                                        and len(id_headers) == 1 and len(id_headers[0]) <= 499
                                        and re.fullmatch(
                                            rb"(?:[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18}){0,24})?",
                                            id_headers[0],
                                        )
                                        and len(counts) == 1
                                        and re.fullmatch(rb"(?:0|[1-9]|1[0-9]|2[0-5])", counts[0])
                                        and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                        and cache_headers == [b"no-cache"]
                                        and not any(
                                            name.lower() in cache_validators
                                            for name, _ in response.headers.raw
                                        )
                                    ):
                                        ids = (
                                            () if not id_headers[0]
                                            else tuple(int(value) for value in id_headers[0].split(b","))
                                        )
                                        count = int(counts[0])
                                        if (
                                            count == len(ids) and len(set(ids)) == len(ids)
                                            and all(value <= 2**63 - 1 for value in ids)
                                        ):
                                            render = partial(
                                                render, expected_admin_id=int(admin_ids[0]),
                                                expected_ids=ids, expected_count=count,
                                                expected_digest=digests[0].decode("ascii"),
                                            )
                                        else:
                                            render = None
                                    else:
                                        render = None
                                if owner_route.kind == "empty_search":
                                    cache_headers = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == b"cache-control"
                                    ]
                                    cache_validators = {
                                        b"etag", b"last-modified", b"expires", b"pragma",
                                    }
                                    if cache_headers != [b"no-cache"] or any(
                                        name.lower() in cache_validators
                                        for name, _ in response.headers.raw
                                    ):
                                        render = None
                                if owner_route.kind == "users_index":
                                    def users_index_values(header: bytes) -> list[bytes]:
                                        return [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]

                                    admin_ids = users_index_values(USERS_INDEX_ADMIN_ID_HEADER)
                                    id_headers = users_index_values(USERS_INDEX_IDS_HEADER)
                                    counts = users_index_values(USERS_INDEX_COUNT_HEADER)
                                    offsets = users_index_values(USERS_INDEX_OFFSET_HEADER)
                                    limits = users_index_values(USERS_INDEX_LIMIT_HEADER)
                                    digests = users_index_values(USERS_INDEX_DIGEST_HEADER)
                                    cache_headers = users_index_values(b"cache-control")
                                    cache_validators = {
                                        b"etag", b"last-modified", b"expires", b"pragma",
                                    }
                                    if (
                                        len(admin_ids) == 1
                                        and OWNER_APPROVED_ID.fullmatch(admin_ids[0])
                                        and int(admin_ids[0]) <= 2**63 - 1
                                        and len(id_headers) == 1 and len(id_headers[0]) <= 499
                                        and re.fullmatch(
                                            rb"[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18}){0,24}",
                                            id_headers[0],
                                        )
                                        and len(counts) == 1
                                        and re.fullmatch(rb"(?:[1-9]|1[0-9]|2[0-5])", counts[0])
                                        and offsets == [b"0"] and limits == [b"25"]
                                        and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                        and cache_headers == [b"no-cache"]
                                        and not any(
                                            name.lower() in cache_validators
                                            for name, _ in response.headers.raw
                                        )
                                    ):
                                        ids = tuple(int(value) for value in id_headers[0].split(b","))
                                        count = int(counts[0])
                                        if (
                                            count == len(ids) and len(set(ids)) == len(ids)
                                            and all(value <= 2**63 - 1 for value in ids)
                                        ):
                                            render = partial(
                                                render, expected_admin_id=int(admin_ids[0]),
                                                expected_ids=ids, expected_count=count,
                                                expected_offset=0, expected_limit=25,
                                                expected_digest=digests[0].decode("ascii"),
                                            )
                                        else:
                                            render = None
                                    else:
                                        render = None
                                if owner_route.kind == "issue_detail":
                                    bound_ids = []
                                    for header in (
                                        ISSUE_DETAIL_ISSUE_ID_HEADER,
                                        ISSUE_DETAIL_PROJECT_ID_HEADER,
                                        ISSUE_DETAIL_ANONYMOUS_ID_HEADER,
                                        ISSUE_DETAIL_ROLE_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == ISSUE_DETAIL_DIGEST_HEADER
                                    ]
                                    cache_headers = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == b"cache-control"
                                    ]
                                    cache_validators = {
                                        b"etag", b"last-modified", b"expires", b"pragma",
                                    }
                                    if (
                                        len(bound_ids) == 4 and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                        and bound_ids[0] == owner_route.render.keywords["expected_issue_id"]
                                        and cache_headers == [b"no-cache"]
                                        and not any(
                                            name.lower() in cache_validators
                                            for name, _ in response.headers.raw
                                        )
                                    ):
                                        render = partial(
                                            render, expected_project_id=bound_ids[1],
                                            expected_anonymous_id=bound_ids[2],
                                            expected_role_id=bound_ids[3],
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                if owner_route.kind == "projects_index":
                                    def approval_values(header: bytes) -> list[bytes]:
                                        return [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]

                                    id_headers = approval_values(PROJECTS_INDEX_IDS_HEADER)
                                    count_headers = approval_values(PROJECTS_INDEX_COUNT_HEADER)
                                    digests = approval_values(PROJECTS_INDEX_DIGEST_HEADER)
                                    cache_headers = approval_values(b"cache-control")
                                    cache_validators = {
                                        b"etag", b"last-modified", b"expires", b"pragma",
                                    }
                                    if (
                                        len(id_headers) == 1 and len(id_headers[0]) <= 499
                                        and re.fullmatch(
                                            rb"(?:0|[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18}){0,24})",
                                            id_headers[0],
                                        )
                                        and len(count_headers) == 1
                                        and re.fullmatch(
                                            rb"(?:0|[1-9]|1[0-9]|2[0-5])", count_headers[0]
                                        )
                                        and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                        and cache_headers == [b"no-cache"]
                                        and not any(
                                            name.lower() in cache_validators
                                            for name, _ in response.headers.raw
                                        )
                                    ):
                                        ids = (
                                            () if id_headers[0] == b"0"
                                            else tuple(int(value) for value in id_headers[0].split(b","))
                                        )
                                        count = int(count_headers[0])
                                        if (
                                            count == len(ids)
                                            and len(set(ids)) == len(ids)
                                            and all(value <= 2**63 - 1 for value in ids)
                                        ):
                                            render = partial(
                                                render, expected_ids=ids,
                                                expected_count=count,
                                                expected_digest=digests[0].decode("ascii"),
                                            )
                                        else:
                                            render = None
                                    else:
                                        render = None
                                if owner_route.kind in {"wiki_index", "wiki_private_index"}:
                                    def wiki_values(header: bytes) -> list[bytes]:
                                        return [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]

                                    private_index = owner_route.kind == "wiki_private_index"
                                    project_ids = wiki_values(
                                        WIKI_PRIVATE_INDEX_PROJECT_ID_HEADER if private_index
                                        else WIKI_INDEX_PROJECT_ID_HEADER
                                    )
                                    wiki_ids = wiki_values(
                                        WIKI_PRIVATE_INDEX_WIKI_ID_HEADER if private_index
                                        else WIKI_INDEX_WIKI_ID_HEADER
                                    )
                                    id_headers = wiki_values(
                                        WIKI_PRIVATE_INDEX_IDS_HEADER if private_index
                                        else WIKI_INDEX_IDS_HEADER
                                    )
                                    count_headers = wiki_values(
                                        WIKI_PRIVATE_INDEX_COUNT_HEADER if private_index
                                        else WIKI_INDEX_COUNT_HEADER
                                    )
                                    digests = wiki_values(
                                        WIKI_PRIVATE_INDEX_DIGEST_HEADER if private_index
                                        else WIKI_INDEX_DIGEST_HEADER
                                    )
                                    admin_ids = (
                                        wiki_values(WIKI_PRIVATE_INDEX_ADMIN_ID_HEADER)
                                        if private_index else []
                                    )
                                    cache_headers = wiki_values(b"cache-control")
                                    cache_validators = {
                                        b"etag", b"last-modified", b"expires", b"pragma",
                                    }
                                    if (
                                        len(project_ids) == len(wiki_ids) == 1
                                        and OWNER_APPROVED_ID.fullmatch(project_ids[0])
                                        and OWNER_APPROVED_ID.fullmatch(wiki_ids[0])
                                        and int(project_ids[0]) <= 2**63 - 1
                                        and int(wiki_ids[0]) <= 2**63 - 1
                                        and (not private_index or (
                                            len(admin_ids) == 1
                                            and OWNER_APPROVED_ID.fullmatch(admin_ids[0])
                                            and int(admin_ids[0]) <= 2**63 - 1
                                        ))
                                        and len(id_headers) == 1 and len(id_headers[0]) <= 499
                                        and re.fullmatch(
                                            rb"(?:0|[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18}){0,24})",
                                            id_headers[0],
                                        )
                                        and len(count_headers) == 1
                                        and re.fullmatch(
                                            rb"(?:0|[1-9]|1[0-9]|2[0-5])", count_headers[0]
                                        )
                                        and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                        and cache_headers == [b"no-cache"]
                                        and not any(
                                            name.lower() in cache_validators
                                            for name, _ in response.headers.raw
                                        )
                                    ):
                                        ids = (
                                            () if id_headers[0] == b"0"
                                            else tuple(int(value) for value in id_headers[0].split(b","))
                                        )
                                        count = int(count_headers[0])
                                        if (
                                            count == len(ids) and len(set(ids)) == len(ids)
                                            and all(value <= 2**63 - 1 for value in ids)
                                        ):
                                            render = partial(
                                                render, expected_project_id=int(project_ids[0]),
                                                expected_wiki_id=int(wiki_ids[0]),
                                                expected_ids=ids, expected_count=count,
                                                expected_digest=digests[0].decode("ascii"),
                                                **({"expected_admin_id": int(admin_ids[0])}
                                                   if private_index else {}),
                                            )
                                        else:
                                            render = None
                                    else:
                                        render = None
                                if owner_route.kind == "wiki_detail":
                                    bound_ids = []
                                    for header in (
                                        WIKI_DETAIL_PROJECT_ID_HEADER, WIKI_DETAIL_WIKI_ID_HEADER,
                                        WIKI_DETAIL_PAGE_ID_HEADER, WIKI_DETAIL_CONTENT_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    authors = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == WIKI_DETAIL_AUTHOR_ID_HEADER
                                    ]
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == WIKI_DETAIL_DIGEST_HEADER
                                    ]
                                    cache_headers = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == b"cache-control"
                                    ]
                                    cache_validators = {
                                        b"etag", b"last-modified", b"expires", b"pragma",
                                    }
                                    if (
                                        len(bound_ids) == 4 and len(authors) == 1
                                        and re.fullmatch(rb"(?:0|[1-9][0-9]{0,18})", authors[0])
                                        and int(authors[0]) <= 2**63 - 1
                                        and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                        and cache_headers == [b"no-cache"]
                                        and not any(
                                            name.lower() in cache_validators
                                            for name, _ in response.headers.raw
                                        )
                                    ):
                                        render = partial(
                                            render, expected_project_id=bound_ids[0],
                                            expected_wiki_id=bound_ids[1],
                                            expected_page_id=bound_ids[2],
                                            expected_content_id=bound_ids[3],
                                            expected_author_id=int(authors[0]),
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                if owner_route.kind == "wiki_revision":
                                    bound_ids = []
                                    for header in (
                                        WIKI_REVISION_PROJECT_ID_HEADER, WIKI_REVISION_WIKI_ID_HEADER,
                                        WIKI_REVISION_PAGE_ID_HEADER, WIKI_REVISION_CONTENT_ID_HEADER,
                                        WIKI_REVISION_ROW_ID_HEADER, WIKI_REVISION_VERSION_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    authors = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == WIKI_REVISION_AUTHOR_ID_HEADER
                                    ]
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == WIKI_REVISION_DIGEST_HEADER
                                    ]
                                    cache_headers = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == b"cache-control"
                                    ]
                                    cache_validators = {
                                        b"etag", b"last-modified", b"expires", b"pragma",
                                    }
                                    if (
                                        len(bound_ids) == 6 and len(authors) == 1
                                        and bound_ids[5] == owner_route.render.keywords["version"]
                                        and re.fullmatch(rb"(?:0|[1-9][0-9]{0,18})", authors[0])
                                        and int(authors[0]) <= 2**63 - 1
                                        and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                        and cache_headers == [b"no-cache"]
                                        and not any(
                                            name.lower() in cache_validators
                                            for name, _ in response.headers.raw
                                        )
                                    ):
                                        render = partial(
                                            render, expected_project_id=bound_ids[0],
                                            expected_wiki_id=bound_ids[1],
                                            expected_page_id=bound_ids[2],
                                            expected_content_id=bound_ids[3],
                                            expected_row_id=bound_ids[4],
                                            expected_version=bound_ids[5],
                                            expected_author_id=int(authors[0]),
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                if owner_route.kind == "document_detail":
                                    bound_ids = []
                                    for header in (
                                        DOCUMENT_DETAIL_DOCUMENT_ID_HEADER,
                                        DOCUMENT_DETAIL_PROJECT_ID_HEADER,
                                        DOCUMENT_DETAIL_CATEGORY_ID_HEADER,
                                        DOCUMENT_DETAIL_ADMIN_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == DOCUMENT_DETAIL_DIGEST_HEADER
                                    ]
                                    if (
                                        len(bound_ids) == 4 and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                    ):
                                        render = partial(
                                            render,
                                            expected_document_id=bound_ids[0],
                                            expected_project_id=bound_ids[1],
                                            expected_category_id=bound_ids[2],
                                            expected_admin_id=bound_ids[3],
                                            expected_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                elif owner_route.kind == "news_detail":
                                    bound_ids = []
                                    for header in (
                                        NEWS_DETAIL_PROJECT_ID_HEADER,
                                        NEWS_DETAIL_AUTHOR_ID_HEADER,
                                    ):
                                        values = [
                                            value
                                            for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    if len(bound_ids) == 2:
                                        render = partial(
                                            render,
                                            expected_project_id=bound_ids[0],
                                            expected_author_id=bound_ids[1],
                                        )
                                    else:
                                        render = None
                                elif owner_route.kind == "news_index":
                                    bound_ids = []
                                    for header in (
                                        NEWS_INDEX_PROJECT_ID_HEADER,
                                        NEWS_INDEX_ANONYMOUS_ID_HEADER,
                                        NEWS_INDEX_GROUP_ID_HEADER,
                                        NEWS_INDEX_ROLE_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    digests = [
                                        value for name, value in response.headers.raw
                                        if name.lower() == NEWS_INDEX_ROLE_DIGEST_HEADER
                                    ]
                                    if (
                                        len(bound_ids) == 4 and len(digests) == 1
                                        and OWNER_APPROVED_DIGEST.fullmatch(digests[0])
                                    ):
                                        render = partial(
                                            render,
                                            expected_project_id=bound_ids[0],
                                            expected_anonymous_id=bound_ids[1],
                                            expected_group_id=bound_ids[2],
                                            expected_role_id=bound_ids[3],
                                            expected_role_digest=digests[0].decode("ascii"),
                                        )
                                    else:
                                        render = None
                                elif owner_route.kind == "issue_relations":
                                    bound_ids = []
                                    for header in (
                                        ISSUE_RELATIONS_ISSUE_ID_HEADER,
                                        ISSUE_RELATIONS_PROJECT_ID_HEADER,
                                        ISSUE_RELATIONS_ADMIN_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    if len(bound_ids) == 3:
                                        render = partial(
                                            render,
                                            expected_issue_id=bound_ids[0],
                                            expected_project_id=bound_ids[1],
                                            expected_admin_id=bound_ids[2],
                                        )
                                    else:
                                        render = None
                                elif owner_route.kind == "issue_relation_detail":
                                    bound_ids = []
                                    for header in (
                                        ISSUE_RELATION_DETAIL_RELATION_ID_HEADER,
                                        ISSUE_RELATION_DETAIL_FROM_ID_HEADER,
                                        ISSUE_RELATION_DETAIL_TO_ID_HEADER,
                                        ISSUE_RELATION_DETAIL_PROJECT_ID_HEADER,
                                        ISSUE_RELATION_DETAIL_ADMIN_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    if len(bound_ids) == 5:
                                        render = partial(
                                            render,
                                            expected_relation_id=bound_ids[0],
                                            expected_from_id=bound_ids[1],
                                            expected_to_id=bound_ids[2],
                                            expected_project_id=bound_ids[3],
                                            expected_admin_id=bound_ids[4],
                                        )
                                    else:
                                        render = None
                                elif owner_route.kind == "issue_category_detail":
                                    bound_ids = []
                                    for header in (
                                        ISSUE_CATEGORY_DETAIL_CATEGORY_ID_HEADER,
                                        ISSUE_CATEGORY_DETAIL_PROJECT_ID_HEADER,
                                        ISSUE_CATEGORY_DETAIL_ADMIN_ID_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if (
                                            len(values) != 1
                                            or OWNER_APPROVED_ID.fullmatch(values[0]) is None
                                            or int(values[0]) > 2**63 - 1
                                        ):
                                            break
                                        bound_ids.append(int(values[0]))
                                    digests = []
                                    for header in (
                                        ISSUE_CATEGORY_DETAIL_CATEGORY_DIGEST_HEADER,
                                        ISSUE_CATEGORY_DETAIL_PROJECT_DIGEST_HEADER,
                                    ):
                                        values = [
                                            value for name, value in response.headers.raw
                                            if name.lower() == header
                                        ]
                                        if len(values) != 1 or OWNER_APPROVED_DIGEST.fullmatch(values[0]) is None:
                                            break
                                        digests.append(values[0].decode("ascii"))
                                    if len(bound_ids) == 3 and len(digests) == 2:
                                        render = partial(
                                            render,
                                            expected_category_id=bound_ids[0],
                                            expected_project_id=bound_ids[1],
                                            expected_admin_id=bound_ids[2],
                                            expected_category_name_digest=digests[0],
                                            expected_project_name_digest=digests[1],
                                        )
                                    else:
                                        render = None
                                read_budget = min(
                                    SCALAR_READ_SECONDS,
                                    response_deadline
                                    - asyncio.get_running_loop().time()
                                    - SCALAR_SEND_RESERVE_SECONDS,
                                )
                                if render is not None and read_budget >= SCALAR_MIN_READ_SECONDS:
                                    try:
                                        rendered = await asyncio.wait_for(
                                            asyncio.to_thread(
                                                render, owner_route.database
                                            ),
                                            timeout=read_budget,
                                        )
                                    except (
                                        ProjectRouteUnavailable,
                                        IssueStatusRouteUnavailable,
                                        TrackersRouteUnavailable,
                                        IssuePrioritiesRouteUnavailable,
                                        TimeEntryActivitiesRouteUnavailable,
                                        DocumentCategoriesRouteUnavailable,
                                        IssueCategoriesRouteUnavailable,
                                        RolesRouteUnavailable,
                                        GroupsRouteUnavailable,
                                        DocumentsRouteUnavailable,
                                        NewsRouteUnavailable,
                                        IssueRelationsRouteUnavailable,
                                        VersionsRouteUnavailable,
                                        TimeEntryDetailRouteUnavailable,
                                        MembershipDetailRouteUnavailable,
                                        MembershipsIndexRouteUnavailable,
                                        QueriesIndexRouteUnavailable,
                                        UsersDetailRouteUnavailable,
                                        ProjectsIndexRouteUnavailable,
                                        CustomFieldsRouteUnavailable,
                                        UsersIndexRouteUnavailable,
                                        IssueDetailRouteUnavailable,
                                        IssueIndexShadowUnavailable,
                                        ProjectIssueIndexOwnerUnavailable,
                                        TimeEntryIndexShadowUnavailable,
                                        FilesIndexShadowUnavailable,
                                        AttachmentMetadataShadowUnavailable,
                                        MyAccountRouteUnavailable,
                                        NewsGlobalIndexShadowUnavailable,
                                        WikiIndexRouteUnavailable,
                                        WikiDetailRouteUnavailable,
                                        WikiRevisionRouteUnavailable,
                                        TimeoutError,
                                    ):
                                        pass
                                if owner_route.kind == "news_global_index" and rendered is not None:
                                    second = await client.send(
                                        httpx.Request(method, url, headers=request_headers),
                                        stream=True,
                                    )
                                    try:
                                        second_headers = self._response_headers(second.headers.raw)
                                        second_approval = _news_global_index_approval(second)
                                        if second_approval == news_global_approval:
                                            async for chunk in second.aiter_raw(chunk_size=1):
                                                if chunk:
                                                    rendered = None
                                                    break
                                            if rendered is not None:
                                                response_headers = second_headers
                                        else:
                                            rendered = None
                                            if second.status_code != 204:
                                                await response.aclose()
                                                response = second
                                                response_headers = second_headers
                                                second_fallback = True
                                    finally:
                                        if not second_fallback:
                                            await second.aclose()
                                owned_headers = (
                                    self._owned_json_headers(
                                        response_headers, len(rendered),
                                        etag=(
                                            b'W/"' + hashlib.sha256(rendered).hexdigest()[:32].encode("ascii") + b'"'
                                            if owner_route.kind in {"queries_index", "issue_index", "project_issue_index", "time_entry_index", "news_global_index", "empty_search", "users_detail", "my_account", "users_index", "issue_detail", "projects_index", "custom_fields_index", "wiki_index", "wiki_private_index", "wiki_detail", "wiki_revision"} else None
                                        ),
                                        cache_control=(
                                            b"max-age=0, private, must-revalidate"
                                            if owner_route.kind in {"issue_index", "project_issue_index", "time_entry_index", "news_global_index", "empty_search", "users_detail", "my_account", "users_index", "issue_detail", "projects_index", "custom_fields_index", "wiki_index", "wiki_private_index", "wiki_detail", "wiki_revision"} else b"no-store"
                                        ),
                                    )
                                    if rendered is not None
                                    else None
                                )
                                if owner_route.kind in {"files_index", "attachment_metadata", "my_account"} and owned_headers is not None:
                                    await response.aclose()
                                    second = await client.send(
                                        httpx.Request(method, url, headers=request_headers),
                                        stream=True,
                                    )
                                    second_headers = self._response_headers(second.headers.raw)
                                    if second.status_code == 204 and not (
                                        owner_route.kind == "attachment_metadata"
                                        and not any(
                                            name.lower().startswith(ATTACHMENT_METADATA_PREFIX)
                                            for name, _ in second.headers.raw
                                        )
                                        or owner_route.kind == "my_account"
                                        and not any(
                                            name.lower().startswith(MY_ACCOUNT_PREFIX)
                                            for name, _ in second.headers.raw
                                        )
                                    ):
                                        approval_parser = (
                                            self._files_index_approval
                                            if owner_route.kind == "files_index"
                                            else self._attachment_metadata_approval
                                            if owner_route.kind == "attachment_metadata"
                                            else self._my_account_approval
                                        )
                                        first_approval = (
                                            files_approval if owner_route.kind == "files_index"
                                            else attachment_approval
                                            if owner_route.kind == "attachment_metadata"
                                            else my_account_approval
                                        )
                                        second_approval = approval_parser(second, owner_route)
                                        if (
                                            second_approval == first_approval
                                            and await second.aread() == b""
                                        ):
                                            etag_digest = hashlib.sha256(rendered).hexdigest()[:32]
                                            owned_headers = self._owned_json_headers(
                                                second_headers, len(rendered),
                                                etag=b'W/"' + etag_digest.encode("ascii") + b'"',
                                                cache_control=b"max-age=0, private, must-revalidate",
                                            )
                                        else:
                                            owned_headers = None
                                        await second.aclose()
                                    else:
                                        response = second
                                        response_headers = second_headers
                                        private_second_passthrough = True
                                        owned_headers = None
                                if owner_route.kind == "project_issue_index" and owned_headers is not None:
                                    await response.aclose()
                                    second = await client.send(
                                        httpx.Request(method, url, headers=request_headers),
                                        stream=True,
                                    )
                                    second_headers = self._response_headers(second.headers.raw)
                                    if second.status_code == 204:
                                        second_approval = self._project_issue_index_approval(
                                            second, owner_route,
                                        )
                                        if (
                                            second_approval == project_issue_approval
                                            and await second.aread() == b""
                                        ):
                                            etag_digest = hashlib.sha256(rendered).hexdigest()[:32]
                                            owned_headers = self._owned_json_headers(
                                                second_headers, len(rendered),
                                                etag=b'W/"' + etag_digest.encode("ascii") + b'"',
                                                cache_control=b"max-age=0, private, must-revalidate",
                                            )
                                            await second.aclose()
                                        elif not any(
                                            name.lower().startswith(PROJECT_ISSUE_INDEX_PREFIX)
                                            for name, _ in second.headers.raw
                                        ):
                                            response = second
                                            response_headers = second_headers
                                            second_fallback = True
                                            owned_headers = None
                                        else:
                                            owned_headers = None
                                            await second.aclose()
                                    else:
                                        response = second
                                        response_headers = second_headers
                                        second_fallback = True
                                        owned_headers = None
                                if owned_headers is not None:
                                    await send(
                                        {
                                            "type": "http.response.start",
                                            "status": 200,
                                            "headers": owned_headers,
                                        }
                                    )
                                    started = True
                                    await send(
                                        {"type": "http.response.body", "body": rendered}
                                    )
                                    if owner_route.kind == "issue_status":
                                        self.issue_status_owned_responses += 1
                                    elif owner_route.kind == "project":
                                        self.project_owned_responses += 1
                                    elif owner_route.kind == "trackers":
                                        self.trackers_owned_responses += 1
                                    elif owner_route.kind == "document_categories":
                                        self.document_categories_owned_responses += 1
                                    elif owner_route.kind == "issue_categories":
                                        self.issue_categories_owned_responses += 1
                                    elif owner_route.kind == "issue_category_detail":
                                        self.issue_category_detail_owned_responses += 1
                                    elif owner_route.kind == "roles":
                                        self.roles_owned_responses += 1
                                    elif owner_route.kind == "role_detail":
                                        self.role_detail_owned_responses += 1
                                    elif owner_route.kind == "versions":
                                        self.versions_owned_responses += 1
                                    elif owner_route.kind == "version_detail":
                                        self.version_detail_owned_responses += 1
                                    elif owner_route.kind == "time_entry_detail":
                                        self.time_entry_detail_owned_responses += 1
                                    elif owner_route.kind == "membership_detail":
                                        self.membership_detail_owned_responses += 1
                                    elif owner_route.kind == "memberships_index":
                                        self.memberships_index_owned_responses += 1
                                    elif owner_route.kind == "queries_index":
                                        self.queries_index_owned_responses += 1
                                    elif owner_route.kind == "empty_search":
                                        self.empty_search_owned_responses += 1
                                    elif owner_route.kind == "users_detail":
                                        self.users_detail_owned_responses += 1
                                    elif owner_route.kind == "my_account":
                                        self.my_account_owned_responses += 1
                                    elif owner_route.kind == "projects_index":
                                        self.projects_index_owned_responses += 1
                                    elif owner_route.kind == "custom_fields_index":
                                        self.custom_fields_index_owned_responses += 1
                                    elif owner_route.kind == "users_index":
                                        self.users_index_owned_responses += 1
                                    elif owner_route.kind == "issue_detail":
                                        self.issue_detail_owned_responses += 1
                                    elif owner_route.kind == "issue_index":
                                        self.issue_index_owned_responses += 1
                                    elif owner_route.kind == "project_issue_index":
                                        self.project_issue_index_owned_responses += 1
                                    elif owner_route.kind == "time_entry_index":
                                        self.time_entry_index_owned_responses += 1
                                    elif owner_route.kind == "files_index":
                                        self.files_index_owned_responses += 1
                                    elif owner_route.kind == "attachment_metadata":
                                        self.attachment_metadata_owned_responses += 1
                                    elif owner_route.kind == "news_global_index":
                                        self.news_global_index_owned_responses += 1
                                    elif owner_route.kind == "wiki_index":
                                        self.wiki_index_owned_responses += 1
                                    elif owner_route.kind == "wiki_private_index":
                                        self.wiki_private_index_owned_responses += 1
                                    elif owner_route.kind == "wiki_detail":
                                        self.wiki_detail_owned_responses += 1
                                    elif owner_route.kind == "wiki_revision":
                                        self.wiki_revision_owned_responses += 1
                                    elif owner_route.kind == "groups":
                                        self.groups_owned_responses += 1
                                    elif owner_route.kind == "group_detail":
                                        self.group_detail_owned_responses += 1
                                    elif owner_route.kind == "documents":
                                        self.documents_owned_responses += 1
                                    elif owner_route.kind == "document_detail":
                                        self.document_detail_owned_responses += 1
                                    elif owner_route.kind == "news_detail":
                                        self.news_detail_owned_responses += 1
                                    elif owner_route.kind == "news_index":
                                        self.news_index_owned_responses += 1
                                    elif owner_route.kind == "issue_relations":
                                        self.issue_relations_owned_responses += 1
                                    elif owner_route.kind == "issue_relation_detail":
                                        self.issue_relation_detail_owned_responses += 1
                                    return
                            if not (private_second_passthrough or second_fallback or project_issue_normal_204):
                                await response.aclose()
                                response = await client.send(
                                    httpx.Request(method, url, headers=forwarded), stream=True
                                )
                                response_headers = self._response_headers(response.headers.raw)
                        content_length = next(
                            (
                                value
                                for name, value in response_headers
                                if name == b"content-length"
                            ),
                            None,
                        )
                        if content_length is not None and (
                            not content_length.isdigit()
                            or int(content_length) > self.limits.response_bytes
                        ):
                            raise ProxyUpstreamError
                        skip_candidate = private_second_passthrough or second_fallback or (
                            owner_route is not None
                            and owner_route.kind in {
                                "files_index", "attachment_metadata", "my_account", "news_global_index",
                            }
                        )
                        candidate = None if (
                            skip_candidate
                            or self.issue_status_owner_mode and target == ISSUE_STATUSES_JSON_PATH
                            or self.time_entry_activities_owner_mode and target == TIME_ENTRY_ACTIVITIES_JSON_PATH
                        ) else self._json_candidate(
                            method, target, first_chunk, more,
                            response.status_code, response_headers,
                        )
                        candidate_chunks: list[bytes] = []
                        promoted_kind = None
                        response_chunks = response.aiter_raw(
                            chunk_size=16 * 1024 if candidate is not None else None
                        )
                        if candidate is not None:
                            candidate_size = 0
                            async for chunk in response_chunks:
                                candidate_chunks.append(chunk)
                                candidate_size += len(chunk)
                                if candidate_size > candidate.max_bytes:
                                    break
                            else:
                                original = b"".join(candidate_chunks)
                                read_budget = min(
                                    SCALAR_READ_SECONDS,
                                    response_deadline
                                    - asyncio.get_running_loop().time()
                                    - SCALAR_SEND_RESERVE_SECONDS,
                                )
                                if read_budget >= SCALAR_MIN_READ_SECONDS:
                                    try:
                                        rendered = await asyncio.wait_for(
                                            asyncio.to_thread(
                                                candidate.render,
                                                original,
                                            ),
                                            timeout=read_budget,
                                        )
                                    except (
                                        ProjectRouteUnavailable,
                                        IssueRouteUnavailable,
                                        IssueStatusRouteUnavailable,
                                        TrackersRouteUnavailable,
                                        IssuePrioritiesRouteUnavailable,
                                        TimeEntryActivitiesRouteUnavailable,
                                        DocumentCategoriesRouteUnavailable,
                                        GroupsRouteUnavailable,
                                        TimeoutError,
                                    ):
                                        pass
                                    else:
                                        if rendered == original:
                                            candidate_chunks = [rendered]
                                            promoted_kind = candidate.kind
                        await send(
                            {
                                "type": "http.response.start",
                                "status": response.status_code,
                                "headers": response_headers,
                            }
                        )
                        started = True
                        size = 0
                        for chunk in candidate_chunks:
                            size += len(chunk)
                            if size > self.limits.response_bytes:
                                raise ProxyUpstreamError
                            await send(
                                {
                                    "type": "http.response.body",
                                    "body": chunk,
                                    "more_body": True,
                                }
                            )
                        async for chunk in response_chunks:
                            size += len(chunk)
                            if size > self.limits.response_bytes:
                                raise ProxyUpstreamError
                            await send(
                                {
                                    "type": "http.response.body",
                                    "body": chunk,
                                    "more_body": True,
                                }
                            )
                        await send(
                            {
                                "type": "http.response.body",
                                "body": b"",
                                "more_body": False,
                            }
                        )
                        if promoted_kind == "project":
                            self.project_promotions += 1
                        elif promoted_kind == "issue":
                            self.issue_promotions += 1
                        elif promoted_kind == "issue_status":
                            self.issue_status_promotions += 1
                        elif promoted_kind == "trackers":
                            self.trackers_promotions += 1
                        elif promoted_kind == "issue_priorities":
                            self.issue_priorities_promotions += 1
                        elif promoted_kind == "time_entry_activities":
                            self.time_entry_activities_promotions += 1
                        elif promoted_kind == "document_categories":
                            self.document_categories_promotions += 1
                        elif promoted_kind == "groups":
                            self.groups_promotions += 1
                    finally:
                        await response.aclose()
        except ProxyClientError as exc:
            if not started:
                await self._respond(send, exc.status)
        except (OSError, TimeoutError, httpx.HTTPError, ProxyUpstreamError, ValueError):
            if not started:
                await self._respond(send, 502)
        finally:
            if acquired:
                self._http_slots.release()

    def _json_candidate(
        self,
        method: str,
        target: bytes,
        first_chunk: bytes,
        more: bool,
        status: int,
        headers: list[tuple[bytes, bytes]],
    ) -> JSONCandidate | None:
        if (
            method != "GET"
            or first_chunk
            or more
            or status != 200
        ):
            return None
        candidate = None
        for kind, pattern, database, max_bytes, render in (
            (
                "project",
                PROJECT_JSON_PATH,
                self.project_database,
                MAX_PROJECT_JSON_BYTES,
                project_json_with_oracle,
            ),
            (
                "issue",
                ISSUE_JSON_PATH,
                self.issue_database,
                MAX_ISSUE_JSON_BYTES,
                issue_json_with_oracle,
            ),
        ):
            match = pattern.fullmatch(target)
            if database is not None and match is not None:
                candidate = JSONCandidate(
                    kind, max_bytes, partial(render, database, int(match.group(1)))
                )
                break
        if (
            candidate is None
            and self.issue_status_database is not None
            and target == ISSUE_STATUSES_JSON_PATH
        ):
            candidate = JSONCandidate(
                "issue_status",
                MAX_ISSUE_STATUS_JSON_BYTES,
                partial(issue_status_json_with_oracle, self.issue_status_database),
            )
        if (
            candidate is None
            and self.trackers_database is not None
            and not self.trackers_owner_mode
            and target == TRACKERS_JSON_PATH
        ):
            candidate = JSONCandidate(
                "trackers",
                MAX_TRACKERS_JSON_BYTES,
                partial(trackers_json_with_oracle, self.trackers_database),
            )
        if (
            candidate is None
            and self.issue_priorities_database is not None
            and not self.issue_priorities_owner_mode
            and target == ISSUE_PRIORITIES_JSON_PATH
        ):
            candidate = JSONCandidate(
                "issue_priorities",
                MAX_ISSUE_PRIORITIES_JSON_BYTES,
                partial(issue_priorities_json_with_oracle, self.issue_priorities_database),
            )
        if (
            candidate is None
            and self.time_entry_activities_database is not None
            and not self.time_entry_activities_owner_mode
            and target == TIME_ENTRY_ACTIVITIES_JSON_PATH
        ):
            candidate = JSONCandidate(
                "time_entry_activities",
                MAX_TIME_ENTRY_ACTIVITIES_JSON_BYTES,
                partial(
                    time_entry_activities_json_with_oracle,
                    self.time_entry_activities_database,
                ),
            )
        if (
            candidate is None
            and self.document_categories_database is not None
            and not self.document_categories_owner_mode
            and target == DOCUMENT_CATEGORIES_JSON_PATH
        ):
            candidate = JSONCandidate(
                "document_categories",
                MAX_DOCUMENT_CATEGORIES_JSON_BYTES,
                partial(
                    document_categories_json_with_oracle,
                    self.document_categories_database,
                ),
            )
        if (
            candidate is None
            and self.groups_database is not None
            and target == GROUPS_JSON_PATH
        ):
            candidate = JSONCandidate(
                "groups",
                MAX_GROUPS_JSON_BYTES,
                partial(groups_json_with_oracle, self.groups_database),
            )
        if candidate is None:
            return None
        values = [value for name, value in headers if name == b"content-type"]
        if (
            len(values) != 1
            or values[0].split(b";", 1)[0].strip().lower() != b"application/json"
            or any(
                name in {b"content-encoding", b"content-range"} for name, _ in headers
            )
            or any(
                name == b"content-length" and int(value) > candidate.max_bytes
                for name, value in headers
            )
        ):
            return None
        return candidate

    def _upstream_timeout(self) -> httpx.Timeout:
        return httpx.Timeout(
            connect=5,
            read=self.limits.response_seconds,
            write=self.limits.request_seconds,
            pool=5,
        )

    def _response_headers(
        self, headers: list[tuple[bytes, bytes]], *, reserve_date: bool = True,
    ) -> list[tuple[bytes, bytes]]:
        if len(headers) > self.limits.header_count:
            raise ProxyUpstreamError
        connection_names = set()
        total = 0
        singleton = set()
        for name, value in headers:
            lower = name.lower()
            total += len(name) + len(value)
            if (
                len(value) > self.limits.header_value_bytes
                or total > self.limits.header_total_bytes
                or not HEADER_NAME.fullmatch(name)
                or any(byte in value for byte in b"\x00\r\n")
            ):
                raise ProxyUpstreamError
            if lower in {b"content-length", b"transfer-encoding", b"date", b"server"}:
                if lower in singleton:
                    raise ProxyUpstreamError
                singleton.add(lower)
            if name.lower() == b"connection":
                connection_names.update(
                    token.strip().lower() for token in value.split(b",")
                )
        if {b"content-length", b"transfer-encoding"} <= singleton:
            raise ProxyUpstreamError
        excluded = HOP_HEADERS | connection_names
        result = [
            (name.lower(), value)
            for name, value in headers
            if name.lower() not in excluded
            and name.lower() not in OWNER_PREFLIGHT_HEADERS
            and not name.lower().startswith(FILES_INDEX_PREFIX)
            and not name.lower().startswith(ATTACHMENT_METADATA_PREFIX)
            and not name.lower().startswith(PROJECT_ISSUE_INDEX_PREFIX)
            and not name.lower().startswith(MY_ACCOUNT_PREFIX)
            and not name.lower().startswith(ISSUE_STATUS_JSON_PREFIX)
            and not name.lower().startswith(ISSUE_STATUS_XML_PREFIX)
            and not name.lower().startswith(TRACKER_XML_PREFIX)
            and not name.lower().startswith(TRACKER_JSON_PREFIX)
            and not name.lower().startswith(b"x-redmine-python-")
            and not name.lower().startswith(NEWS_GLOBAL_INDEX_HEADER_PREFIX)
        ]
        if reserve_date and not any(name == b"date" for name, _ in result):
            if (
                len(result) + 1 > self.limits.header_count
                or sum(len(name) + len(value) for name, value in result)
                + FALLBACK_DATE_FIELD_BYTES > self.limits.header_total_bytes
            ):
                raise ProxyUpstreamError
        return result

    async def _websocket(self, scope: dict, receive: Any, send: Any) -> None:
        event = await receive()
        if event.get("type") != "websocket.connect":
            return
        if scope.get("scheme") != "wss" or scope.get("root_path") not in (None, ""):
            await send({"type": "websocket.close", "code": 1008})
            return

        acquired = False
        accepted = False
        try:
            target = self._target(scope)
            headers = self._headers(scope)
            if any(
                name in {b"content-length", b"transfer-encoding", b"expect"}
                for name, _ in headers
            ):
                raise ProxyClientError(400)
            peer = self._peer(scope)
            origins = [value for name, value in headers if name == b"origin"]
            if len(origins) > 1:
                raise ProxyClientError(400)
            subprotocols = scope.get("subprotocols", [])
            if (
                not isinstance(subprotocols, list)
                or len(subprotocols) > 16
                or any(
                    not isinstance(item, str) or not item.isascii() or len(item) > 128
                    for item in subprotocols
                )
            ):
                raise ProxyClientError(400)
            forwarded = self._forward_headers(headers, peer, websocket=True)
            self._require_private_socket()
            await self._slot(self._websocket_slots)
            acquired = True
            additional = [
                (name.decode("ascii"), value.decode("latin-1"))
                for name, value in forwarded
                if name != b"host"
            ]
            origin = origins[0].decode("latin-1") if origins else None
            uri = "ws://" + self.public_host.decode("ascii") + target.decode("ascii")
            async with unix_connect(
                self.puma_socket,
                uri=uri,
                origin=origin,
                subprotocols=subprotocols or None,
                additional_headers=additional,
                user_agent_header=None,
                proxy=None,
                compression=None,
                open_timeout=5,
                close_timeout=5,
                max_size=self.limits.websocket_message_bytes,
                max_queue=4,
            ) as upstream:
                response_headers = self._response_headers(
                    [
                        (name.encode("ascii"), value.encode("latin-1"))
                        for name, value in upstream.response.headers.raw_items()
                    ], reserve_date=False,
                )
                response_headers = [
                    (name, value)
                    for name, value in response_headers
                    if not name.startswith(b"sec-websocket-")
                    and name not in {b"content-length", b"content-type"}
                ]
                await send(
                    {
                        "type": "websocket.accept",
                        "subprotocol": upstream.subprotocol,
                        "headers": response_headers,
                    }
                )
                accepted = True

                async def client_to_rails():
                    while True:
                        message = await receive()
                        if message.get("type") == "websocket.disconnect":
                            code = message.get("code", 1000)
                            if not isinstance(code, int) or not (
                                code
                                in {
                                    1000,
                                    1001,
                                    1002,
                                    1003,
                                    1007,
                                    1008,
                                    1009,
                                    1010,
                                    1011,
                                    1012,
                                    1013,
                                    1014,
                                }
                                or 3000 <= code < 5000
                            ):
                                upstream.transport.abort()
                                return
                            reason = message.get("reason", "")
                            if (
                                not isinstance(reason, str)
                                or len(reason.encode("utf-8")) > 123
                            ):
                                reason = ""
                            await upstream.close(code=code, reason=reason)
                            return
                        if message.get("type") != "websocket.receive":
                            return
                        if message.get("text") is not None:
                            value = message["text"]
                            if (
                                not isinstance(value, str)
                                or len(value.encode("utf-8"))
                                > self.limits.websocket_message_bytes
                            ):
                                await upstream.close(code=1009)
                                await send({"type": "websocket.close", "code": 1009})
                                return
                            await upstream.send(value)
                        elif message.get("bytes") is not None:
                            value = message["bytes"]
                            if (
                                not isinstance(value, bytes)
                                or len(value) > self.limits.websocket_message_bytes
                            ):
                                await upstream.close(code=1009)
                                await send({"type": "websocket.close", "code": 1009})
                                return
                            await upstream.send(value)

                async def rails_to_client():
                    try:
                        async for message in upstream:
                            if isinstance(message, bytes):
                                await send({"type": "websocket.send", "bytes": message})
                            else:
                                await send({"type": "websocket.send", "text": message})
                    except ConnectionClosed:
                        pass

                tasks = [
                    asyncio.create_task(client_to_rails()),
                    asyncio.create_task(rails_to_client()),
                ]
                done, pending = await asyncio.wait(
                    tasks, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if tasks[1] in done:
                    code = upstream.close_code or 1000
                    if code in {1005, 1006, 1015}:
                        code = 1011
                    await send(
                        {
                            "type": "websocket.close",
                            "code": code,
                            "reason": upstream.close_reason or "",
                        }
                    )
        except (
            ProxyClientError,
            OSError,
            TimeoutError,
            WebSocketException,
            ValueError,
        ):
            if accepted:
                await send({"type": "websocket.close", "code": 1011})
            else:
                await send({"type": "websocket.close", "code": 1008})
        finally:
            if acquired:
                self._websocket_slots.release()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()

    import uvicorn

    certificate = Path(os.environ["REDMINE_PYTHON_FRONT_TLS_CERT_FILE"])
    private_key = Path(os.environ["REDMINE_PYTHON_FRONT_TLS_KEY_FILE"])
    puma_socket = Path(os.environ["REDMINE_PYTHON_FRONT_PUMA_SOCKET"])
    public_host = os.environ["REDMINE_PYTHON_FRONT_PUBLIC_HOST"]
    listen_host = os.environ.get("REDMINE_PYTHON_FRONT_LISTEN_HOST", "127.0.0.1")
    listen_port = int(os.environ.get("REDMINE_PYTHON_FRONT_LISTEN_PORT", "8443"))
    if (
        not certificate.is_file()
        or not private_key.is_file()
        or not 1 <= listen_port <= 65535
    ):
        raise ValueError(
            "Python front controller TLS or listener configuration is invalid"
        )
    require_private_file(private_key)

    key_path = os.environ.get("REDMINE_GIT_HOST_INGRESS_KEY_FILE")
    key = read_private_key(key_path) if key_path else None
    gateway = (
        GitHostIngressGateway(key=key, puma_socket=puma_socket, public_host=public_host)
        if key is not None
        else None
    )
    owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER", "0")
    if owner_mode not in {"0", "1"}:
        raise ValueError("Issue status owner mode is invalid")
    owner_token = os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER_TOKEN")
    issue_status_xml_mode = os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_OWNER", "0")
    if issue_status_xml_mode not in {"0", "1"}:
        raise ValueError("Issue status XML owner mode is invalid")
    issue_status_xml_token = os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_OWNER_TOKEN")
    tracker_xml_mode = os.environ.get("REDMINE_PYTHON_FRONT_TRACKERS_XML_OWNER", "0")
    if tracker_xml_mode not in {"0", "1"}:
        raise ValueError("Tracker XML owner mode is invalid")
    tracker_xml_token = os.environ.get("REDMINE_PYTHON_FRONT_TRACKERS_XML_OWNER_TOKEN")
    roles_xml_mode = os.environ.get("REDMINE_PYTHON_FRONT_ROLES_XML_OWNER", "0")
    if roles_xml_mode not in {"0", "1"}:
        raise ValueError("Roles XML owner mode must be 0 or 1")
    roles_xml_token = os.environ.get("REDMINE_PYTHON_FRONT_ROLES_XML_OWNER_TOKEN")
    queries_xml_mode = os.environ.get("REDMINE_PYTHON_FRONT_QUERIES_XML_OWNER", "0")
    if queries_xml_mode not in {"0", "1"}:
        raise ValueError("Queries XML owner mode must be 0 or 1")
    queries_xml_token = os.environ.get("REDMINE_PYTHON_FRONT_QUERIES_XML_OWNER_TOKEN")
    projects_xml_mode = os.environ.get("REDMINE_PYTHON_FRONT_PROJECTS_XML_OWNER", "0")
    if projects_xml_mode not in {"0", "1"}:
        raise ValueError("Projects XML owner mode must be 0 or 1")
    projects_xml_token = os.environ.get("REDMINE_PYTHON_FRONT_PROJECTS_XML_OWNER_TOKEN")
    project_detail_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_OWNER", "0",
    )
    if project_detail_xml_mode not in {"0", "1"}:
        raise ValueError("Project detail XML owner mode must be 0 or 1")
    project_detail_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_OWNER_TOKEN",
    )
    news_detail_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER", "0",
    )
    if news_detail_xml_mode not in {"0", "1"}:
        raise ValueError("News detail XML owner mode must be 0 or 1")
    news_detail_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER_TOKEN",
    )
    project_news_index_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_OWNER", "0",
    )
    if project_news_index_xml_mode not in {"0", "1"}:
        raise ValueError("Project News index XML owner mode must be 0 or 1")
    project_news_index_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_OWNER_TOKEN",
    )
    news_global_index_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_OWNER", "0",
    )
    if news_global_index_xml_mode not in {"0", "1"}:
        raise ValueError("Global News index XML owner mode must be 0 or 1")
    news_global_index_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_OWNER_TOKEN",
    )
    project_versions_index_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER", "0",
    )
    if project_versions_index_xml_mode not in {"0", "1"}:
        raise ValueError("Project Versions index XML owner mode must be 0 or 1")
    project_versions_index_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER_TOKEN",
    )
    project_files_index_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER", "0",
    )
    if project_files_index_xml_mode not in {"0", "1"}:
        raise ValueError("Project Files index XML owner mode must be 0 or 1")
    project_files_index_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER_TOKEN",
    )
    project_documents_index_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_OWNER", "0",
    )
    if project_documents_index_xml_mode not in {"0", "1"}:
        raise ValueError("Project Documents index XML owner mode must be 0 or 1")
    project_documents_index_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_OWNER_TOKEN",
    )
    document_detail_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_OWNER", "0",
    )
    if document_detail_xml_mode not in {"0", "1"}:
        raise ValueError("Document detail XML owner mode must be 0 or 1")
    document_detail_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_OWNER_TOKEN",
    )
    version_detail_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_OWNER", "0",
    )
    if version_detail_xml_mode not in {"0", "1"}:
        raise ValueError("Version detail XML owner mode must be 0 or 1")
    version_detail_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_OWNER_TOKEN",
    )
    issue_relation_detail_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_XML_OWNER", "0",
    )
    if issue_relation_detail_xml_mode not in {"0", "1"}:
        raise ValueError("Issue relation detail XML owner mode must be 0 or 1")
    issue_relation_detail_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_XML_OWNER_TOKEN",
    )
    issue_relations_index_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_OWNER", "0",
    )
    if issue_relations_index_xml_mode not in {"0", "1"}:
        raise ValueError("Issue relations index XML owner mode must be 0 or 1")
    issue_relations_index_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_OWNER_TOKEN",
    )
    issue_category_detail_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_OWNER", "0",
    )
    if issue_category_detail_xml_mode not in {"0", "1"}:
        raise ValueError("Issue category detail XML owner mode must be 0 or 1")
    issue_category_detail_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_OWNER_TOKEN",
    )
    issue_categories_index_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_OWNER", "0",
    )
    if issue_categories_index_xml_mode not in {"0", "1"}:
        raise ValueError("Issue categories index XML owner mode must be 0 or 1")
    issue_categories_index_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_OWNER_TOKEN",
    )
    role_detail_xml_mode = os.environ.get("REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_OWNER", "0")
    if role_detail_xml_mode not in {"0", "1"}:
        raise ValueError("Role detail XML owner mode must be 0 or 1")
    role_detail_xml_token = os.environ.get("REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_OWNER_TOKEN")
    project_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_PROJECT_OWNER", "0")
    if project_owner_mode not in {"0", "1"}:
        raise ValueError("Project owner mode is invalid")
    project_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_PROJECT_OWNER_TOKEN")
    projects_index_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECTS_INDEX_OWNER", "0"
    )
    if projects_index_owner_mode not in {"0", "1"}:
        raise ValueError("Projects index owner mode is invalid")
    projects_index_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECTS_INDEX_OWNER_TOKEN"
    )
    custom_fields_index_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_OWNER", "0"
    )
    if custom_fields_index_owner_mode not in {"0", "1"}:
        raise ValueError("Custom fields index owner mode is invalid")
    custom_fields_index_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_OWNER_TOKEN"
    )
    users_index_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_USERS_INDEX_OWNER", "0")
    if users_index_owner_mode not in {"0", "1"}:
        raise ValueError("Users index owner mode is invalid")
    users_index_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_USERS_INDEX_OWNER_TOKEN")
    issue_detail_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_DETAIL_OWNER", "0")
    if issue_detail_owner_mode not in {"0", "1"}:
        raise ValueError("Issue detail owner mode is invalid")
    issue_detail_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_DETAIL_OWNER_TOKEN")
    issue_index_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_INDEX_OWNER", "0")
    if issue_index_owner_mode not in {"0", "1"}:
        raise ValueError("Issue index owner mode is invalid")
    issue_index_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_INDEX_OWNER_TOKEN")
    project_issue_index_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_OWNER", "0"
    )
    if project_issue_index_owner_mode not in {"0", "1"}:
        raise ValueError("Project issue index owner mode is invalid")
    project_issue_index_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_OWNER_TOKEN"
    )
    time_entry_index_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_OWNER", "0")
    if time_entry_index_owner_mode not in {"0", "1"}:
        raise ValueError("Time entry index owner mode is invalid")
    time_entry_index_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_OWNER_TOKEN")
    files_index_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_FILES_INDEX_OWNER", "0")
    if files_index_owner_mode not in {"0", "1"}:
        raise ValueError("Files index owner mode is invalid")
    files_index_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_FILES_INDEX_OWNER_TOKEN")
    attachment_metadata_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_OWNER", "0"
    )
    if attachment_metadata_owner_mode not in {"0", "1"}:
        raise ValueError("Attachment metadata owner mode is invalid")
    attachment_metadata_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_OWNER_TOKEN"
    )
    news_global_index_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_OWNER", "0")
    if news_global_index_owner_mode not in {"0", "1"}:
        raise ValueError("Global News index owner mode is invalid")
    news_global_index_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_OWNER_TOKEN")
    trackers_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_TRACKERS_OWNER", "0")
    if trackers_owner_mode not in {"0", "1"}:
        raise ValueError("Trackers owner mode is invalid")
    trackers_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_TRACKERS_OWNER_TOKEN")
    issue_priorities_xml_mode = os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_OWNER", "0")
    if issue_priorities_xml_mode not in {"0", "1"}:
        raise ValueError("Issue priorities XML owner mode is invalid")
    issue_priorities_xml_token = os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_OWNER_TOKEN")
    document_categories_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_XML_OWNER", "0"
    )
    if document_categories_xml_mode not in {"0", "1"}:
        raise ValueError("Document categories XML owner mode is invalid")
    document_categories_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_XML_OWNER_TOKEN"
    )
    time_entry_activities_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_XML_OWNER", "0"
    )
    if time_entry_activities_xml_mode not in {"0", "1"}:
        raise ValueError("Time entry activities XML owner mode is invalid")
    time_entry_activities_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_XML_OWNER_TOKEN"
    )
    issue_priorities_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_OWNER", "0"
    )
    if issue_priorities_owner_mode not in {"0", "1"}:
        raise ValueError("Issue priorities owner mode is invalid")
    issue_priorities_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_OWNER_TOKEN"
    )
    time_entry_activities_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER", "0"
    )
    if time_entry_activities_owner_mode not in {"0", "1"}:
        raise ValueError("Time entry activities owner mode is invalid")
    time_entry_activities_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_OWNER_TOKEN"
    )
    document_categories_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_OWNER", "0"
    )
    if document_categories_owner_mode not in {"0", "1"}:
        raise ValueError("Document categories owner mode is invalid")
    document_categories_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_OWNER_TOKEN"
    )
    issue_categories_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_OWNER", "0"
    )
    if issue_categories_owner_mode not in {"0", "1"}:
        raise ValueError("Issue categories owner mode is invalid")
    issue_categories_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_OWNER_TOKEN"
    )
    issue_category_detail_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_OWNER", "0"
    )
    if issue_category_detail_owner_mode not in {"0", "1"}:
        raise ValueError("Issue category detail owner mode is invalid")
    issue_category_detail_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_OWNER_TOKEN"
    )
    roles_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_ROLES_OWNER", "0")
    if roles_owner_mode not in {"0", "1"}:
        raise ValueError("Roles owner mode is invalid")
    roles_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_ROLES_OWNER_TOKEN")
    role_detail_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER", "0")
    if role_detail_owner_mode not in {"0", "1"}:
        raise ValueError("Role detail owner mode is invalid")
    role_detail_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER_TOKEN")
    versions_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_VERSIONS_OWNER", "0")
    if versions_owner_mode not in {"0", "1"}:
        raise ValueError("Versions owner mode is invalid")
    versions_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_VERSIONS_OWNER_TOKEN")
    version_detail_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER", "0")
    if version_detail_owner_mode not in {"0", "1"}:
        raise ValueError("Version detail owner mode is invalid")
    version_detail_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER_TOKEN")
    time_entry_detail_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER", "0"
    )
    if time_entry_detail_owner_mode not in {"0", "1"}:
        raise ValueError("Time-entry detail owner mode is invalid")
    time_entry_detail_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER_TOKEN"
    )
    membership_detail_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER", "0"
    )
    if membership_detail_owner_mode not in {"0", "1"}:
        raise ValueError("Membership detail owner mode is invalid")
    membership_detail_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER_TOKEN"
    )
    memberships_index_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER", "0"
    )
    if memberships_index_owner_mode not in {"0", "1"}:
        raise ValueError("Membership index owner mode is invalid")
    memberships_index_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER_TOKEN"
    )
    queries_index_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_QUERIES_INDEX_OWNER", "0"
    )
    if queries_index_owner_mode not in {"0", "1"}:
        raise ValueError("Query index owner mode is invalid")
    queries_index_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_QUERIES_INDEX_OWNER_TOKEN"
    )
    empty_search_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER", "0"
    )
    if empty_search_owner_mode not in {"0", "1"}:
        raise ValueError("Empty search owner mode is invalid")
    empty_search_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER_TOKEN"
    )
    users_detail_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER", "0"
    )
    if users_detail_owner_mode not in {"0", "1"}:
        raise ValueError("User detail owner mode is invalid")
    users_detail_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER_TOKEN"
    )
    my_account_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER", "0")
    if my_account_owner_mode not in {"0", "1"}:
        raise ValueError("My account owner mode is invalid")
    my_account_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER_TOKEN"
    )
    wiki_index_xml_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_OWNER", "0"
    )
    if wiki_index_xml_mode not in {"0", "1"}:
        raise ValueError("Wiki index XML owner mode is invalid")
    wiki_index_xml_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_OWNER_TOKEN"
    )
    wiki_index_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_WIKI_INDEX_OWNER", "0"
    )
    if wiki_index_owner_mode not in {"0", "1"}:
        raise ValueError("Wiki index owner mode is invalid")
    wiki_index_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_WIKI_INDEX_OWNER_TOKEN"
    )
    wiki_private_index_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_OWNER", "0"
    )
    if wiki_private_index_owner_mode not in {"0", "1"}:
        raise ValueError("Private wiki index owner mode is invalid")
    wiki_private_index_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_OWNER_TOKEN"
    )
    wiki_detail_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_WIKI_DETAIL_OWNER", "0"
    )
    if wiki_detail_owner_mode not in {"0", "1"}:
        raise ValueError("Wiki detail owner mode is invalid")
    wiki_detail_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_WIKI_DETAIL_OWNER_TOKEN"
    )
    wiki_revision_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_WIKI_REVISION_OWNER", "0"
    )
    if wiki_revision_owner_mode not in {"0", "1"}:
        raise ValueError("Wiki revision owner mode is invalid")
    wiki_revision_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_WIKI_REVISION_OWNER_TOKEN"
    )
    groups_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_GROUPS_OWNER", "0")
    if groups_owner_mode not in {"0", "1"}:
        raise ValueError("Groups owner mode is invalid")
    groups_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_GROUPS_OWNER_TOKEN")
    group_detail_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_GROUP_DETAIL_OWNER", "0"
    )
    if group_detail_owner_mode not in {"0", "1"}:
        raise ValueError("Group detail owner mode is invalid")
    group_detail_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_GROUP_DETAIL_OWNER_TOKEN"
    )
    documents_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_DOCUMENTS_OWNER", "0")
    if documents_owner_mode not in {"0", "1"}:
        raise ValueError("Documents owner mode is invalid")
    documents_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_DOCUMENTS_OWNER_TOKEN")
    document_detail_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER", "0"
    )
    if document_detail_owner_mode not in {"0", "1"}:
        raise ValueError("Document detail owner mode is invalid")
    document_detail_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER_TOKEN"
    )
    news_detail_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_NEWS_DETAIL_OWNER", "0")
    if news_detail_owner_mode not in {"0", "1"}:
        raise ValueError("News detail owner mode is invalid")
    news_detail_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_NEWS_DETAIL_OWNER_TOKEN")
    news_index_owner_mode = os.environ.get("REDMINE_PYTHON_FRONT_NEWS_INDEX_OWNER", "0")
    if news_index_owner_mode not in {"0", "1"}:
        raise ValueError("News index owner mode is invalid")
    news_index_owner_token = os.environ.get("REDMINE_PYTHON_FRONT_NEWS_INDEX_OWNER_TOKEN")
    issue_relations_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER", "0"
    )
    if issue_relations_owner_mode not in {"0", "1"}:
        raise ValueError("Issue relations owner mode is invalid")
    issue_relations_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN"
    )
    issue_relation_detail_owner_mode = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER", "0"
    )
    if issue_relation_detail_owner_mode not in {"0", "1"}:
        raise ValueError("Issue relation detail owner mode is invalid")
    issue_relation_detail_owner_token = os.environ.get(
        "REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN"
    )
    application = PythonFrontController(
        puma_socket=puma_socket,
        public_host=public_host,
        limits=ProxyLimits.from_environment(),
        git_gateway=gateway,
        project_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_PROJECT_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_PROJECT_SQLITE_DB")
            else None
        ),
        project_owner_mode=project_owner_mode == "1",
        project_owner_token=(
            project_owner_token.encode("ascii")
            if project_owner_mode == "1" and project_owner_token
            else None
        ),
        projects_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_PROJECTS_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_PROJECTS_INDEX_SQLITE_DB")
            else None
        ),
        projects_index_owner_mode=projects_index_owner_mode == "1",
        projects_index_owner_token=(
            projects_index_owner_token.encode("ascii")
            if projects_index_owner_mode == "1" and projects_index_owner_token
            else None
        ),
        custom_fields_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_SQLITE_DB")
            else None
        ),
        custom_fields_index_owner_mode=custom_fields_index_owner_mode == "1",
        custom_fields_index_owner_token=(
            custom_fields_index_owner_token.encode("ascii")
            if custom_fields_index_owner_mode == "1" and custom_fields_index_owner_token
            else None
        ),
        users_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_USERS_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_USERS_INDEX_SQLITE_DB")
            else None
        ),
        users_index_owner_mode=users_index_owner_mode == "1",
        users_index_owner_token=(
            users_index_owner_token.encode("ascii")
            if users_index_owner_mode == "1" and users_index_owner_token
            else None
        ),
        issue_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_DETAIL_SQLITE_DB")
            else None
        ),
        issue_detail_owner_mode=issue_detail_owner_mode == "1",
        issue_detail_owner_token=(
            issue_detail_owner_token.encode("ascii")
            if issue_detail_owner_mode == "1" and issue_detail_owner_token
            else None
        ),
        issue_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_INDEX_SQLITE_DB")
            else None
        ),
        issue_index_owner_mode=issue_index_owner_mode == "1",
        issue_index_owner_token=(
            issue_index_owner_token.encode("ascii")
            if issue_index_owner_mode == "1" and issue_index_owner_token
            else None
        ),
        project_issue_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_SQLITE_DB")
            else None
        ),
        project_issue_index_owner_mode=project_issue_index_owner_mode == "1",
        project_issue_index_owner_token=(
            project_issue_index_owner_token.encode("ascii")
            if project_issue_index_owner_mode == "1" and project_issue_index_owner_token
            else None
        ),
        time_entry_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_SQLITE_DB")
            else None
        ),
        time_entry_index_owner_mode=time_entry_index_owner_mode == "1",
        time_entry_index_owner_token=(
            time_entry_index_owner_token.encode("ascii")
            if time_entry_index_owner_mode == "1" and time_entry_index_owner_token
            else None
        ),
        files_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_FILES_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_FILES_INDEX_SQLITE_DB")
            else None
        ),
        files_index_owner_mode=files_index_owner_mode == "1",
        files_index_owner_token=(
            files_index_owner_token.encode("ascii")
            if files_index_owner_mode == "1" and files_index_owner_token
            else None
        ),
        attachment_metadata_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_SQLITE_DB")
            else None
        ),
        attachment_metadata_owner_mode=attachment_metadata_owner_mode == "1",
        attachment_metadata_owner_token=(
            attachment_metadata_owner_token.encode("ascii")
            if attachment_metadata_owner_mode == "1" and attachment_metadata_owner_token
            else None
        ),
        news_global_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_SQLITE_DB")
            else None
        ),
        news_global_index_owner_mode=news_global_index_owner_mode == "1",
        news_global_index_owner_token=(
            news_global_index_owner_token.encode("ascii")
            if news_global_index_owner_mode == "1" and news_global_index_owner_token
            else None
        ),
        issue_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_SQLITE_DB")
            else None
        ),
        issue_status_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_STATUS_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_STATUS_SQLITE_DB")
            else None
        ),
        issue_status_owner_mode=owner_mode == "1",
        issue_status_owner_token=(
            owner_token.encode("ascii") if owner_mode == "1" and owner_token else None
        ),
        issue_status_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_SQLITE_DB")
            else None
        ),
        issue_status_xml_owner_mode=issue_status_xml_mode == "1",
        issue_status_xml_owner_token=(
            issue_status_xml_token.encode("ascii")
            if issue_status_xml_mode == "1" and issue_status_xml_token else None
        ),
        tracker_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_TRACKERS_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_TRACKERS_XML_SQLITE_DB")
            else None
        ),
        tracker_xml_owner_mode=tracker_xml_mode == "1",
        tracker_xml_owner_token=(
            tracker_xml_token.encode("ascii")
            if tracker_xml_mode == "1" and tracker_xml_token else None
        ),
        roles_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ROLES_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ROLES_XML_SQLITE_DB")
            else None
        ),
        roles_xml_owner_mode=roles_xml_mode == "1",
        roles_xml_owner_token=(
            roles_xml_token.encode("ascii")
            if roles_xml_mode == "1" and roles_xml_token else None
        ),
        queries_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_QUERIES_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_QUERIES_XML_SQLITE_DB")
            else None
        ),
        queries_xml_owner_mode=queries_xml_mode == "1",
        queries_xml_owner_token=(
            queries_xml_token.encode("ascii")
            if queries_xml_mode == "1" and queries_xml_token else None
        ),
        projects_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_PROJECTS_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_PROJECTS_XML_SQLITE_DB")
            else None
        ),
        projects_xml_owner_mode=projects_xml_mode == "1",
        projects_xml_owner_token=(
            projects_xml_token.encode("ascii")
            if projects_xml_mode == "1" and projects_xml_token else None
        ),
        project_detail_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_SQLITE_DB")
            else None
        ),
        project_detail_xml_owner_mode=project_detail_xml_mode == "1",
        project_detail_xml_owner_token=(
            project_detail_xml_token.encode("ascii")
            if project_detail_xml_mode == "1" and project_detail_xml_token else None
        ),
        project_detail_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_PUBLIC_HOST",
        ),
        news_detail_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_SQLITE_DB")
            else None
        ),
        news_detail_xml_owner_mode=news_detail_xml_mode == "1",
        news_detail_xml_owner_token=(
            news_detail_xml_token.encode("ascii")
            if news_detail_xml_mode == "1" and news_detail_xml_token else None
        ),
        news_detail_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_PUBLIC_HOST",
        ),
        project_news_index_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_SQLITE_DB")
            else None
        ),
        project_news_index_xml_owner_mode=project_news_index_xml_mode == "1",
        project_news_index_xml_owner_token=(
            project_news_index_xml_token.encode("ascii")
            if project_news_index_xml_mode == "1" and project_news_index_xml_token else None
        ),
        project_news_index_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_PUBLIC_HOST",
        ),
        news_global_index_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_SQLITE_DB")
            else None
        ),
        news_global_index_xml_owner_mode=news_global_index_xml_mode == "1",
        news_global_index_xml_owner_token=(
            news_global_index_xml_token.encode("ascii")
            if news_global_index_xml_mode == "1" and news_global_index_xml_token else None
        ),
        news_global_index_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_PUBLIC_HOST",
        ),
        project_versions_index_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_SQLITE_DB")
            else None
        ),
        project_versions_index_xml_owner_mode=project_versions_index_xml_mode == "1",
        project_versions_index_xml_owner_token=(
            project_versions_index_xml_token.encode("ascii")
            if project_versions_index_xml_mode == "1" and project_versions_index_xml_token else None
        ),
        project_versions_index_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_PUBLIC_HOST",
        ),
        project_files_index_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_SQLITE_DB")
            else None
        ),
        project_files_index_xml_owner_mode=project_files_index_xml_mode == "1",
        project_files_index_xml_owner_token=(
            project_files_index_xml_token.encode("ascii")
            if project_files_index_xml_mode == "1" and project_files_index_xml_token else None
        ),
        project_files_index_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_PUBLIC_HOST",
        ),
        project_documents_index_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_SQLITE_DB")
            else None
        ),
        project_documents_index_xml_owner_mode=project_documents_index_xml_mode == "1",
        project_documents_index_xml_owner_token=(
            project_documents_index_xml_token.encode("ascii")
            if project_documents_index_xml_mode == "1" and project_documents_index_xml_token else None
        ),
        project_documents_index_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_PUBLIC_HOST",
        ),
        document_detail_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_SQLITE_DB")
            else None
        ),
        document_detail_xml_owner_mode=document_detail_xml_mode == "1",
        document_detail_xml_owner_token=(
            document_detail_xml_token.encode("ascii")
            if document_detail_xml_mode == "1" and document_detail_xml_token else None
        ),
        document_detail_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_PUBLIC_HOST",
        ),
        version_detail_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_SQLITE_DB")
            else None
        ),
        version_detail_xml_owner_mode=version_detail_xml_mode == "1",
        version_detail_xml_owner_token=(
            version_detail_xml_token.encode("ascii")
            if version_detail_xml_mode == "1" and version_detail_xml_token else None
        ),
        version_detail_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_VERSION_DETAIL_XML_PUBLIC_HOST",
        ),
        issue_relation_detail_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_XML_SQLITE_DB")
            else None
        ),
        issue_relation_detail_xml_owner_mode=issue_relation_detail_xml_mode == "1",
        issue_relation_detail_xml_owner_token=(
            issue_relation_detail_xml_token.encode("ascii")
            if issue_relation_detail_xml_mode == "1" and issue_relation_detail_xml_token else None
        ),
        issue_relation_detail_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_XML_PUBLIC_HOST",
        ),
        issue_relations_index_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_SQLITE_DB")
            else None
        ),
        issue_relations_index_xml_owner_mode=issue_relations_index_xml_mode == "1",
        issue_relations_index_xml_owner_token=(
            issue_relations_index_xml_token.encode("ascii")
            if issue_relations_index_xml_mode == "1" and issue_relations_index_xml_token else None
        ),
        issue_relations_index_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_INDEX_XML_PUBLIC_HOST",
        ),
        issue_category_detail_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_SQLITE_DB")
            else None
        ),
        issue_category_detail_xml_owner_mode=issue_category_detail_xml_mode == "1",
        issue_category_detail_xml_owner_token=(
            issue_category_detail_xml_token.encode("ascii")
            if issue_category_detail_xml_mode == "1" and issue_category_detail_xml_token else None
        ),
        issue_category_detail_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_PUBLIC_HOST",
        ),
        issue_categories_index_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_SQLITE_DB")
            else None
        ),
        issue_categories_index_xml_owner_mode=issue_categories_index_xml_mode == "1",
        issue_categories_index_xml_owner_token=(
            issue_categories_index_xml_token.encode("ascii")
            if issue_categories_index_xml_mode == "1" and issue_categories_index_xml_token else None
        ),
        issue_categories_index_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_PUBLIC_HOST",
        ),
        role_detail_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_SQLITE_DB")
            else None
        ),
        role_detail_xml_owner_mode=role_detail_xml_mode == "1",
        role_detail_xml_owner_token=(
            role_detail_xml_token.encode("ascii")
            if role_detail_xml_mode == "1" and role_detail_xml_token else None
        ),
        trackers_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_TRACKERS_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_TRACKERS_SQLITE_DB")
            else None
        ),
        trackers_owner_mode=trackers_owner_mode == "1",
        trackers_owner_token=(
            trackers_owner_token.encode("ascii")
            if trackers_owner_mode == "1" and trackers_owner_token
            else None
        ),
        issue_priorities_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_SQLITE_DB")
            else None
        ),
        issue_priorities_owner_mode=issue_priorities_owner_mode == "1",
        issue_priorities_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_SQLITE_DB")
            else None
        ),
        issue_priorities_xml_owner_mode=issue_priorities_xml_mode == "1",
        issue_priorities_xml_owner_token=(
            issue_priorities_xml_token.encode("ascii")
            if issue_priorities_xml_mode == "1" and issue_priorities_xml_token else None
        ),
        document_categories_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_XML_SQLITE_DB")
            else None
        ),
        document_categories_xml_owner_mode=document_categories_xml_mode == "1",
        document_categories_xml_owner_token=(
            document_categories_xml_token.encode("ascii")
            if document_categories_xml_mode == "1" and document_categories_xml_token else None
        ),
        time_entry_activities_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_XML_SQLITE_DB")
            else None
        ),
        time_entry_activities_xml_owner_mode=time_entry_activities_xml_mode == "1",
        time_entry_activities_xml_owner_token=(
            time_entry_activities_xml_token.encode("ascii")
            if time_entry_activities_xml_mode == "1" and time_entry_activities_xml_token else None
        ),
        issue_priorities_owner_token=(
            issue_priorities_owner_token.encode("ascii")
            if issue_priorities_owner_mode == "1" and issue_priorities_owner_token
            else None
        ),
        time_entry_activities_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_SQLITE_DB")
            else None
        ),
        time_entry_activities_owner_mode=time_entry_activities_owner_mode == "1",
        time_entry_activities_owner_token=(
            time_entry_activities_owner_token.encode("ascii")
            if time_entry_activities_owner_mode == "1" and time_entry_activities_owner_token
            else None
        ),
        document_categories_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_SQLITE_DB")
            else None
        ),
        document_categories_owner_mode=document_categories_owner_mode == "1",
        document_categories_owner_token=(
            document_categories_owner_token.encode("ascii")
            if document_categories_owner_mode == "1" and document_categories_owner_token
            else None
        ),
        issue_categories_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_SQLITE_DB")
            else None
        ),
        issue_categories_owner_mode=issue_categories_owner_mode == "1",
        issue_categories_owner_token=(
            issue_categories_owner_token.encode("ascii")
            if issue_categories_owner_mode == "1" and issue_categories_owner_token
            else None
        ),
        issue_category_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_SQLITE_DB")
            else None
        ),
        issue_category_detail_owner_mode=issue_category_detail_owner_mode == "1",
        issue_category_detail_owner_token=(
            issue_category_detail_owner_token.encode("ascii")
            if issue_category_detail_owner_mode == "1" and issue_category_detail_owner_token
            else None
        ),
        roles_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ROLES_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ROLES_SQLITE_DB")
            else None
        ),
        roles_owner_mode=roles_owner_mode == "1",
        roles_owner_token=(
            roles_owner_token.encode("ascii")
            if roles_owner_mode == "1" and roles_owner_token
            else None
        ),
        role_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ROLE_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ROLE_DETAIL_SQLITE_DB")
            else None
        ),
        role_detail_owner_mode=role_detail_owner_mode == "1",
        role_detail_owner_token=(
            role_detail_owner_token.encode("ascii")
            if role_detail_owner_mode == "1" and role_detail_owner_token
            else None
        ),
        versions_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_VERSIONS_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_VERSIONS_SQLITE_DB")
            else None
        ),
        versions_owner_mode=versions_owner_mode == "1",
        versions_owner_token=(
            versions_owner_token.encode("ascii")
            if versions_owner_mode == "1" and versions_owner_token
            else None
        ),
        version_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_VERSION_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_VERSION_DETAIL_SQLITE_DB")
            else None
        ),
        version_detail_owner_mode=version_detail_owner_mode == "1",
        version_detail_owner_token=(
            version_detail_owner_token.encode("ascii")
            if version_detail_owner_mode == "1" and version_detail_owner_token
            else None
        ),
        time_entry_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_SQLITE_DB")
            else None
        ),
        time_entry_detail_owner_mode=time_entry_detail_owner_mode == "1",
        time_entry_detail_owner_token=(
            time_entry_detail_owner_token.encode("ascii")
            if time_entry_detail_owner_mode == "1" and time_entry_detail_owner_token
            else None
        ),
        membership_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_SQLITE_DB")
            else None
        ),
        membership_detail_owner_mode=membership_detail_owner_mode == "1",
        membership_detail_owner_token=(
            membership_detail_owner_token.encode("ascii")
            if membership_detail_owner_mode == "1" and membership_detail_owner_token
            else None
        ),
        memberships_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_SQLITE_DB")
            else None
        ),
        memberships_index_owner_mode=memberships_index_owner_mode == "1",
        memberships_index_owner_token=(
            memberships_index_owner_token.encode("ascii")
            if memberships_index_owner_mode == "1" and memberships_index_owner_token
            else None
        ),
        queries_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_QUERIES_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_QUERIES_INDEX_SQLITE_DB")
            else None
        ),
        queries_index_owner_mode=queries_index_owner_mode == "1",
        queries_index_owner_token=(
            queries_index_owner_token.encode("ascii")
            if queries_index_owner_mode == "1" and queries_index_owner_token
            else None
        ),
        empty_search_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_EMPTY_SEARCH_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_EMPTY_SEARCH_SQLITE_DB")
            else None
        ),
        empty_search_owner_mode=empty_search_owner_mode == "1",
        empty_search_owner_token=(
            empty_search_owner_token.encode("ascii")
            if empty_search_owner_mode == "1" and empty_search_owner_token
            else None
        ),
        users_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_USERS_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_USERS_DETAIL_SQLITE_DB")
            else None
        ),
        users_detail_owner_mode=users_detail_owner_mode == "1",
        users_detail_owner_token=(
            users_detail_owner_token.encode("ascii")
            if users_detail_owner_mode == "1" and users_detail_owner_token
            else None
        ),
        my_account_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_MY_ACCOUNT_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_MY_ACCOUNT_SQLITE_DB")
            else None
        ),
        my_account_owner_mode=my_account_owner_mode == "1",
        my_account_owner_token=(
            my_account_owner_token.encode("ascii")
            if my_account_owner_mode == "1" and my_account_owner_token
            else None
        ),
        wiki_index_xml_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_SQLITE_DB")
            else None
        ),
        wiki_index_xml_owner_mode=wiki_index_xml_mode == "1",
        wiki_index_xml_owner_token=(
            wiki_index_xml_token.encode("ascii")
            if wiki_index_xml_mode == "1" and wiki_index_xml_token else None
        ),
        wiki_index_xml_public_host=os.environ.get(
            "REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_PUBLIC_HOST"
        ),
        wiki_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_WIKI_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_WIKI_INDEX_SQLITE_DB")
            else None
        ),
        wiki_index_owner_mode=wiki_index_owner_mode == "1",
        wiki_index_owner_token=(
            wiki_index_owner_token.encode("ascii")
            if wiki_index_owner_mode == "1" and wiki_index_owner_token
            else None
        ),
        wiki_private_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_SQLITE_DB")
            else None
        ),
        wiki_private_index_owner_mode=wiki_private_index_owner_mode == "1",
        wiki_private_index_owner_token=(
            wiki_private_index_owner_token.encode("ascii")
            if wiki_private_index_owner_mode == "1" and wiki_private_index_owner_token
            else None
        ),
        wiki_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_WIKI_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_WIKI_DETAIL_SQLITE_DB")
            else None
        ),
        wiki_detail_owner_mode=wiki_detail_owner_mode == "1",
        wiki_detail_owner_token=(
            wiki_detail_owner_token.encode("ascii")
            if wiki_detail_owner_mode == "1" and wiki_detail_owner_token
            else None
        ),
        wiki_revision_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_WIKI_REVISION_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_WIKI_REVISION_SQLITE_DB")
            else None
        ),
        wiki_revision_owner_mode=wiki_revision_owner_mode == "1",
        wiki_revision_owner_token=(
            wiki_revision_owner_token.encode("ascii")
            if wiki_revision_owner_mode == "1" and wiki_revision_owner_token
            else None
        ),
        groups_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_GROUPS_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_GROUPS_SQLITE_DB")
            else None
        ),
        groups_owner_mode=groups_owner_mode == "1",
        groups_owner_token=(
            groups_owner_token.encode("ascii")
            if groups_owner_mode == "1" and groups_owner_token
            else None
        ),
        group_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_GROUP_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_GROUP_DETAIL_SQLITE_DB")
            else None
        ),
        group_detail_owner_mode=group_detail_owner_mode == "1",
        group_detail_owner_token=(
            group_detail_owner_token.encode("ascii")
            if group_detail_owner_mode == "1" and group_detail_owner_token
            else None
        ),
        documents_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_DOCUMENTS_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_DOCUMENTS_SQLITE_DB")
            else None
        ),
        documents_owner_mode=documents_owner_mode == "1",
        documents_owner_token=(
            documents_owner_token.encode("ascii")
            if documents_owner_mode == "1" and documents_owner_token
            else None
        ),
        document_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_SQLITE_DB")
            else None
        ),
        document_detail_owner_mode=document_detail_owner_mode == "1",
        document_detail_owner_token=(
            document_detail_owner_token.encode("ascii")
            if document_detail_owner_mode == "1" and document_detail_owner_token
            else None
        ),
        news_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_NEWS_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_NEWS_DETAIL_SQLITE_DB")
            else None
        ),
        news_detail_owner_mode=news_detail_owner_mode == "1",
        news_detail_owner_token=(
            news_detail_owner_token.encode("ascii")
            if news_detail_owner_mode == "1" and news_detail_owner_token
            else None
        ),
        news_index_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_NEWS_INDEX_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_NEWS_INDEX_SQLITE_DB")
            else None
        ),
        news_index_owner_mode=news_index_owner_mode == "1",
        news_index_owner_token=(
            news_index_owner_token.encode("ascii")
            if news_index_owner_mode == "1" and news_index_owner_token
            else None
        ),
        issue_relations_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_SQLITE_DB")
            else None
        ),
        issue_relations_owner_mode=issue_relations_owner_mode == "1",
        issue_relations_owner_token=(
            issue_relations_owner_token.encode("ascii")
            if issue_relations_owner_mode == "1" and issue_relations_owner_token
            else None
        ),
        issue_relation_detail_database=(
            Path(os.environ["REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_SQLITE_DB"])
            if os.environ.get("REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_SQLITE_DB")
            else None
        ),
        issue_relation_detail_owner_mode=issue_relation_detail_owner_mode == "1",
        issue_relation_detail_owner_token=(
            issue_relation_detail_owner_token.encode("ascii")
            if issue_relation_detail_owner_mode == "1" and issue_relation_detail_owner_token
            else None
        ),
    )
    uvicorn.run(
        application,
        host=listen_host,
        port=listen_port,
        ssl_certfile=str(certificate),
        ssl_keyfile=str(private_key),
        proxy_headers=False,
        forwarded_allow_ips="",
        access_log=False,
        server_header=False,
        date_header=False,
        limit_concurrency=(
            application.limits.http_connections
            + application.limits.websocket_connections
        )
        * 2,
        timeout_keep_alive=5,
        ws_max_size=application.limits.websocket_message_bytes,
        ws_max_queue=4,
    )


if __name__ == "__main__":
    main()
