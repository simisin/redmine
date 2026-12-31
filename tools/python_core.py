# SPDX-License-Identifier: GPL-2.0-or-later
"""Standalone ASGI entry point for the plugin-free Redmine Python core."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote_to_bytes, urlsplit

from python_core_server import ServerDatabase, configured_database
from python_catalog import ApiDisabled, ENUMERATIONS, ITEM_NAMES, LoginRequired, catalog_document
from python_core_account import ACCOUNT_PATH, read_account
from python_core_browser import (
    OPERATIONS as BROWSER_PATHS, browser_issue_request, browser_request, browser_response,
    browser_wiki_request, workspace_session,
)
from python_core_browser_sessions import COOKIE, BrowserRedirect, LoginAttempts
from python_core_registration import ACCOUNT_PATHS, registration_request
from python_core_self_delete import SELF_DELETE, self_delete_request
from python_core_site_admin import SETTINGS_LIMIT, SITE_PATHS, TEST_EMAIL, site_admin
from python_core_pairing import pairing_methods, pairing_request
from python_core_twofa import CONFIRM, VERIFY, Authenticator
from python_core_welcome import welcome
from python_core_personal_account import personal_account
from python_core_email_addresses import EMAIL_ADDRESSES, email_addresses
from python_core_my_page import MY_PAGE, methods as my_methods, my_page
from python_core_auth import AUTH_MODES, InvalidCredential
from python_core_attachment_detail import ATTACHMENT_PATH, read_attachment
from python_core_git_evidence import Refused as GitRefused
from python_core_git_pages import GIT_PAGE, GitPages
from python_core_attachment_pages import ARCHIVE_PATH, ATTACHMENT_FORM, attachment_page, prepare_archive
from python_core_attachment_writes import UPLOAD_PATH, change_attachment, upload
from python_core_categories import change_category
from python_core_custom_fields import FIELD_PATH, read_custom_fields
from python_core_content_writes import (
    DOCUMENT_ATTACHMENT_PATH, NEWS_COMMENT_PATH, add_document_attachments, change_content, change_news_comment, create_files,
)
from python_core_documents import DOCUMENT_PATH, read_documents
from python_core_downloads import (
    DOWNLOAD_PATH, PREVIEW_PATH, Download, encoded_download_path, prepare_download, prepare_preview,
)
from python_core_group_admin import GROUP_ADMIN, group_admin, group_methods, profile_request
from python_core_groups import GROUP_PATH, read_groups
from python_core_group_writes import GROUP_USERS_PATH, change_group
from python_core_project_directory import DIRECTORY, methods as directory_methods, project_directory
from python_core_project_lifecycle import deletion_route, project_deletion
from python_core_project_management import MANAGEMENT, project_management
from python_core_project_pages import ACTIVITY, OVERVIEW, dashboard
from python_core_project_settings import PROJECT_SETTINGS, project_settings
from python_core_field_admin import FIELD_ADMIN, field_admin, field_methods
from python_core_workflow_admin import WORKFLOW_ADMIN, WORKFLOW_LIMIT, workflow_admin, workflow_methods
from python_core_role_admin import ROLE_ADMIN, role_admin, role_methods
from python_core_project_writes import PROJECT_ACTION_PATH, change_project
import python_core_repository_admin as repository_admin
from python_core_repositories import (
    FETCH as FETCH_CHANGESETS, LINK as CHANGESET_LINK, ROUTE as REPOSITORY, change_repository, read_repository,
)
from python_core_projects import (
    PROJECT_PATH, InvalidProjectQuery, ProjectNotFound, ProjectQuery, ProjectUnavailable, read_projects, resource_snapshot,
)
from python_core_resources import RESOURCE_PATH, read_resource
from python_core_issue_deletion import delete_issue
from python_core_issue_bulk import BULK_PATH, bulk_editor
from python_core_issue_bulk_delete import bulk_delete
from python_core_issue_editor import (
    ISSUE_EDITOR_PATH, ISSUE_NEW_PATH, ISSUE_UPLOAD_PATH, issue_editor, issue_upload, new_preview,
)
from python_core_issue_updates import update_issue
from python_core_issue_writes import create_issue
from python_core_query_editor import QUERY_FORM_PATH, query_editor
from python_core_issue_menu import context_menu
from python_core_agile import AGILE, agile_methods, agile_page
from python_core_calendar import CALENDAR_PATH, read_calendar
from python_core_gantt import GANTT_PATH, GANTT_SAVE, read_gantt, save_gantt
from python_core_issue_list import ISSUE_LIST_PATH, read_issue_list
from python_core_issue_reports import REPORT_PATH, read_issue_report
from python_core_issue_navigation import IssueNavigation
from python_core_issue_view import ISSUE_VIEW_PATH, read_issue_view
from python_core_issues import ISSUE_PATH, RELATION_PATH, read_issues, read_queries, read_relations
from python_core_member_admin import MEMBER_ADMIN, member_admin, member_methods
from python_core_memberships import MEMBERSHIP_PATH, ROLE_PATH, read_memberships, read_roles
from python_core_membership_writes import change_membership
from python_core_news import NEWS_PATH, read_news
from python_core_queries import QUERY_PATH
from python_core_browser_relations import RELATION_FORM
from python_core_browser_watchers import WATCHER_FORM
from python_core_delegated_watchers import ACTIONS as WATCHER_ACTIONS, delegated_watchers
from python_core_follows import WATCH_PATH
from python_core_reactions import REACTION_FORM, content_reaction_route, reaction_request
from python_core_subscriptions import subscription_request, subscription_types
from python_core_journal_actions import JOURNAL_DIFF, QUOTE_FORM
from python_core_journal_editor import JOURNAL_API, JOURNAL_FORM, JOURNAL_LIMIT, update_journal
from python_core_relation_writes import change_relation
from python_core_autocomplete import AUTOCOMPLETE, suggestions
from python_core_browser_search import BROWSER_SEARCH, browser_search_page
from python_core_search import SEARCH_PATH, read_search
from python_core_time_entries import TIME_PATH, read_time_entries
from python_core_imports import IMPORT_PATH, import_methods, import_page
from python_core_time_menu import TIME_FORM, time_form, time_methods
from python_core_time_uploads import multipart as time_multipart, submit_files as submit_time_files
from python_core_time_writes import TIME_ISSUE_PATH, change_time_entry
from python_core_user_admin import USER_ADMIN, admin_methods, user_admin
from python_core_user_deletion import delete_user
from python_core_user_import import load_cipher
from python_core_user_writes import change_user
from python_core_users import DEFAULT_AVATAR_SERVER, USER_PATH, read_user, read_user_index
from python_core_forums import Options as ForumOptions, forum_route, forums, methods as forum_methods, multipart as forum_upload
from python_core_content_pages import Options as ContentOptions, content_methods, content_page, content_route
from python_core_project_files import PROJECT_FILES, project_files
from python_core_release_content import ReleaseOptions
from python_core_roadmap import roadmap_admin, roadmap_methods, roadmap_route
from python_core_version_writes import change_version
from python_core_watchers import WATCHER_PATH, change_watchers
from python_core_writes import MAX_BODY as WRITE_LIMIT
from python_core_wiki_upload import WIKI_FILES_PATH, wiki_files
from python_core_wiki_writes import change_wiki, change_wiki_action
from python_core_wiki import WIKI_ACTION_PATH, WIKI_PATH, WikiRedirect, encoded_wiki_path, read_wiki
from python_core_wiki_admin import WIKI_ADMIN_PATH
from python_core_wiki_editor import EDIT_LIMIT, WIKI_EDITOR_PATH, WIKI_UPLOAD_PATH, wiki_editor, wiki_upload
from python_core_wiki_export import WIKI_VIEW_PATH, WikiDocument, read_wiki_view
from python_core_wiki_history import WIKI_HISTORY_PATH, read_wiki_history

CATALOG = {
    ("/enumerations/" if root in ENUMERATIONS else "/") + root + "." + extension: (root, extension)
    for root in ITEM_NAMES for extension in ("json", "xml")
}
HEALTH = {"/up", "/up.html", "/up.json"}
CACHE = b"max-age=0, private, must-revalidate"
HTML_UP = b'<!DOCTYPE html><html><body style="background-color: green"></body></html>'
CREDENTIAL_HEADERS = {
    b"authorization", b"cookie", b"x-redmine-api-key", b"x-redmine-switch-user",
    b"proxy-authorization",
}


def read_catalog(path: Path, root: str, extension: str, credential: tuple[bytes, bytes] | None) -> bytes:
    with resource_snapshot(path, credential) as (db, _):
        return catalog_document(db, root, extension)


def _accepts(mode: str, header: bytes) -> bool:
    return mode != "off" and (header == b"authorization" or
                              mode == "oauth+api-key" and header == b"x-redmine-api-key")


class PythonCore:
    """Serve native reads without a Rails application, private approvals or proxy requests."""

    def __init__(self, database: Path | ServerDatabase, public_host: str, *, thumbnails: str = "none",
                 public_scheme: str | None = None, files: Path | None = None,
                 avatar_server: str = DEFAULT_AVATAR_SERVER, account_mode: str = "off",
                 browser_self_delete_mode: str = "off", browser_site_admin_mode: str = "off",
                 browser_twofa_mode: str = "off", browser_registration_mode: str = "off",
                 account_write_mode: str = "off", account_email_mode: str = "off", browser_mode: str = "off",
                 project_mode: str = "off", issue_mode: str = "off", agile_write_mode: str = "off",
                 issue_write_mode: str = "off", issue_update_mode: str = "off", issue_delete_mode: str = "off",
                 time_entry_mode: str = "off", query_mode: str = "off", query_write_mode: str = "off",
                 membership_mode: str = "off", role_mode: str = "off", role_write_mode: str = "off",
                 roadmap_mode: str = "off", roadmap_write_mode: str = "off",
                 field_admin_mode: str = "off", field_admin_write_mode: str = "off",
                 workflow_mode: str = "off", workflow_write_mode: str = "off", group_mode: str = "off",
                 relation_mode: str = "off", category_mode: str = "off", version_mode: str = "off",
                 wiki_mode: str = "off", wiki_write_mode: str = "off", wiki_action_mode: str = "off",
                 directory_mode: str = "off", project_admin_mode: str = "off", project_delete_mode: str = "off",
                 repository_mode: str = "off", repository_write_mode: str = "off", browser_repository_mode: str = "off",
                 registry: Path | None = None, mirror_root: Path | None = None,
                 browser_repository_admin_mode: str = "off", repository_delete_mode: str = "off",
                 repository_git_projects: Path | None = None, repository_svn_projects: Path | None = None,
                 repository_writer: str | None = None,
                 fetch_registry: Path | None = None, fetch_locks: Path | None = None, fetch_writer: str | None = None,
                 browser_dashboard_mode: str = "off", browser_issue_mode: str = "off",
                 browser_gantt_preference_mode: str = "off", browser_relation_mode: str = "off",
                 browser_journal_mode: str = "off", journal_write_mode: str = "off",
                 browser_reaction_mode: str = "off", browser_content_reaction_mode: str = "off",
                 browser_watcher_mode: str = "off", browser_agile_mode: str = "off",
                 browser_issue_write_mode: str = "off", browser_issue_file_mode: str = "off",
                 browser_attachment_mode: str = "off", browser_git_host_mode: str = "off",
                 browser_time_mode: str = "off", browser_query_mode: str = "off",
                 browser_issue_actions: str = "off", browser_project_mode: str = "off",
                 browser_search_mode: str = "off",
                 browser_issue_import_mode: str = "off", browser_time_import_mode: str = "off",
                 browser_user_import_mode: str = "off",
                 browser_user_email_mode: str = "off",
                 browser_user_admin_mode: str = "off", browser_user_delete_mode: str = "off",
                 browser_field_admin_mode: str = "off", browser_field_delete_mode: str = "off",
                 browser_project_activity_mode: str = "off", browser_project_activity_reset_mode: str = "off",
                 browser_workflow_mode: str = "off", browser_workflow_catalog_mode: str = "off",
                 browser_workflow_delete_mode: str = "off", browser_workflow_ratio_mode: str = "off",
                 browser_role_admin_mode: str = "off", browser_role_delete_mode: str = "off",
                 browser_group_admin_mode: str = "off", browser_group_delete_mode: str = "off",
                 browser_project_settings_mode: str = "off", browser_membership_mode: str = "off",
                 browser_project_admin_mode: str = "off", browser_project_delete_mode: str = "off",
                 browser_roadmap_mode: str = "off", browser_project_file_mode: str = "off",
                 browser_wiki_mode: str = "off", browser_wiki_admin_mode: str = "off",
                 my_page_mode: str = "off", overview_mode: str = "off", activity_mode: str = "off", preference_write_mode: str = "off",
                 browser_news_mode: str = "off", browser_document_mode: str = "off", browser_forum_mode: str = "off",
                 forum_mode: str = "off", forum_write_mode: str = "off",
                 news_mode: str = "off", document_mode: str = "off",
                 file_mode: str = "off", attachment_mode: str = "off", search_mode: str = "off",
                 catalog_mode: str = "off", user_index_mode: str = "off", custom_field_mode: str = "off",
                 user_write_mode: str = "off", user_delete_mode: str = "off", user_bulk_mode: str = "off",
                 user_import_mode: str = "off", user_import_key: Path | None = None,
                 profile_mode: str = "off", watcher_mode: str = "off", category_write_mode: str = "off",
                 version_write_mode: str = "off", relation_write_mode: str = "off",
                 time_entry_write_mode: str = "off", membership_write_mode: str = "off", group_write_mode: str = "off",
                 project_write_mode: str = "off", news_write_mode: str = "off", document_write_mode: str = "off",
                 attachment_write_mode: str = "off", download_mode: str = "off", file_write_mode: str = "off",
                 document_attachment_mode: str = "off", news_comment_mode: str = "off"):
        if browser_mode not in ("off", "local"):
            raise ValueError("Invalid browser authentication mode")
        if isinstance(database, ServerDatabase):
            transfers = (download_mode, attachment_write_mode, file_write_mode, document_attachment_mode)
            writes = (browser_mode, news_write_mode, news_comment_mode, document_write_mode, forum_write_mode,
                      repository_write_mode, wiki_write_mode, wiki_action_mode, field_admin_write_mode,
                      project_write_mode, project_delete_mode, category_write_mode, version_write_mode,
                      roadmap_write_mode, relation_write_mode, preference_write_mode, issue_write_mode, issue_update_mode,
                      issue_delete_mode, time_entry_write_mode, group_write_mode, membership_write_mode,
                      role_write_mode, workflow_write_mode, query_write_mode, agile_write_mode, watcher_mode,
                      user_write_mode, user_delete_mode, user_import_mode, account_write_mode, account_email_mode, *transfers)
            if not database.writer and any(mode != "off" for mode in writes):
                raise ValueError("Server writes require a dedicated writer")
            if files is None and any(mode != "off" for mode in transfers):
                raise ValueError("Server file transfers require a bound attachment directory")
        elif not database.is_absolute():
            raise ValueError("A full database path is required")
        if not public_host or not public_host.isascii() or any(
            not char.isprintable() or char.isspace() or char in "/?#@,\\" for char in public_host
        ):
            raise ValueError("Invalid public host")
        self.database = database
        self.host = public_host.lower().encode("ascii")
        if public_scheme not in (None, "http", "https"):
            raise ValueError("Invalid public scheme")
        self.public_scheme = public_scheme
        modes = (repository_mode, repository_write_mode, account_mode, project_mode, issue_mode, agile_write_mode,
                 issue_write_mode, issue_update_mode, issue_delete_mode,
                 time_entry_mode, query_mode, query_write_mode,
                 roadmap_mode, roadmap_write_mode, field_admin_mode, field_admin_write_mode,
                 membership_mode, role_mode, role_write_mode, workflow_mode, workflow_write_mode,
                 group_mode, relation_mode, category_mode, version_mode,
                 directory_mode, project_admin_mode, project_delete_mode, my_page_mode, overview_mode, activity_mode, preference_write_mode,
                 wiki_mode, wiki_write_mode, wiki_action_mode, forum_mode, forum_write_mode,
                 news_mode, document_mode, file_mode, attachment_mode, search_mode,
                 catalog_mode, user_index_mode, user_write_mode, user_delete_mode, user_bulk_mode, user_import_mode,
                 custom_field_mode, profile_mode, watcher_mode, journal_write_mode,
                 category_write_mode, version_write_mode, relation_write_mode, time_entry_write_mode, membership_write_mode,
                 group_write_mode, project_write_mode, news_write_mode, document_write_mode, attachment_write_mode, download_mode,
                 file_write_mode, document_attachment_mode, news_comment_mode)
        if any(mode not in AUTH_MODES for mode in modes):
            raise ValueError("Invalid authentication mode")
        if account_write_mode not in ("off", "api-key") or account_email_mode not in ("off", "api-key"):
            raise ValueError("Invalid account write mode")
        self.account_edits = account_write_mode == "api-key" and account_mode == "oauth+api-key"
        self.email_edits = self.account_edits and account_email_mode == "api-key"
        self.browser_attempts = LoginAttempts() if browser_mode == "local" else None
        if browser_twofa_mode not in ("off", "totp", "totp+manage") or browser_twofa_mode != "off" and not self.browser_attempts:
            raise ValueError("Two-factor authentication requires local browser authentication and TOTP")
        if browser_registration_mode not in ("off", "local") or browser_registration_mode == "local" and not self.browser_attempts:
            raise ValueError("Registration requires local browser authentication")
        self.registration_attempts = LoginAttempts() if browser_registration_mode == "local" else None
        if browser_self_delete_mode not in ("off", "delete", "delete+files"):
            raise ValueError("Invalid browser account deletion mode")
        if browser_self_delete_mode != "off" and self.browser_attempts is None:
            raise ValueError("Account deletion requires local browser authentication")
        if browser_self_delete_mode == "delete+files" and files is None:
            raise ValueError("Account deletion with files requires bound storage")
        self.browser_self_delete_mode = browser_self_delete_mode
        self.manage_factors = browser_twofa_mode == "totp+manage"
        self.authenticator = Authenticator(manage=self.manage_factors) if browser_twofa_mode != "off" else None
        if browser_site_admin_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid site administration mode")
        if browser_site_admin_mode != "off" and self.browser_attempts is None:
            raise ValueError("Site administration requires local browser authentication")
        self.browser_site_admin_mode = browser_site_admin_mode
        if browser_user_admin_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid browser user administration mode")
        if browser_user_admin_mode != "off" and self.browser_attempts is None:
            raise ValueError("User administration requires local browser authentication")
        if browser_user_delete_mode not in ("off", "delete", "delete+files"):
            raise ValueError("Invalid browser user deletion mode")
        if browser_user_delete_mode != "off" and browser_user_admin_mode != "edit":
            raise ValueError("User deletion requires browser user editing")
        if browser_user_delete_mode == "delete+files" and files is None:
            raise ValueError("User deletion with files requires bound storage")
        if browser_user_email_mode not in ("off", "edit"):
            raise ValueError("Invalid browser user email mode")
        if browser_user_email_mode == "edit" and browser_user_admin_mode != "edit":
            raise ValueError("Managing other users' email addresses requires browser user editing")
        self.browser_user_emails = browser_user_email_mode == "edit"
        self.browser_user_admin_mode = browser_user_admin_mode
        self.browser_user_delete_mode = browser_user_delete_mode
        if browser_group_admin_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid browser group administration mode")
        if browser_group_admin_mode != "off" and self.browser_attempts is None:
            raise ValueError("Group administration requires local browser authentication")
        if browser_group_delete_mode not in ("off", "delete", "delete+files"):
            raise ValueError("Invalid browser group deletion mode")
        if browser_group_delete_mode != "off" and browser_group_admin_mode != "edit":
            raise ValueError("Group deletion requires browser group editing")
        if browser_group_delete_mode == "delete+files" and files is None:
            raise ValueError("Group deletion with files requires bound storage")
        self.browser_group_admin_mode = browser_group_admin_mode
        self.browser_group_delete_mode = browser_group_delete_mode
        if browser_role_admin_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid browser role administration mode")
        if browser_role_admin_mode != "off" and self.browser_attempts is None:
            raise ValueError("Role administration requires local browser authentication")
        if browser_role_delete_mode not in ("off", "delete"):
            raise ValueError("Invalid browser role deletion mode")
        if browser_role_delete_mode != "off" and browser_role_admin_mode != "edit":
            raise ValueError("Role deletion requires browser role editing")
        if browser_field_admin_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid browser field administration mode")
        if browser_field_admin_mode != "off" and self.browser_attempts is None:
            raise ValueError("Browser field administration requires local sign-in")
        if browser_field_delete_mode not in ("off", "delete", "delete+files"):
            raise ValueError("Invalid browser field deletion mode")
        if browser_field_delete_mode != "off" and browser_field_admin_mode != "edit":
            raise ValueError("Browser field deletion requires editing")
        if browser_project_activity_reset_mode not in ("off", "reset", "reset+files"):
            raise ValueError("Invalid browser activity reset mode")
        if browser_project_activity_reset_mode != "off" and browser_project_activity_mode != "edit":
            raise ValueError("Browser activity reset requires editing")
        if files is None and (browser_field_delete_mode == "delete+files" or browser_project_activity_reset_mode == "reset+files"):
            raise ValueError("Browser enumeration file removal requires an attachment directory")
        self.browser_field_admin_mode = browser_field_admin_mode
        self.browser_field_delete_mode = browser_field_delete_mode
        self.browser_project_activity_mode = browser_project_activity_mode
        self.browser_project_activity_reset_mode = browser_project_activity_reset_mode
        if browser_workflow_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid browser workflow mode")
        if browser_workflow_mode != "off" and self.browser_attempts is None:
            raise ValueError("Workflow administration requires local browser authentication")
        if browser_workflow_catalog_mode not in ("off", "edit"):
            raise ValueError("Invalid browser workflow catalog mode")
        if browser_workflow_catalog_mode == "edit" and browser_workflow_mode != "edit":
            raise ValueError("Catalog changes require workflow editing")
        if browser_workflow_delete_mode not in ("off", "delete") or browser_workflow_ratio_mode not in ("off", "apply"):
            raise ValueError("Invalid browser workflow deletion or ratio mode")
        if (browser_workflow_delete_mode != "off" or browser_workflow_ratio_mode != "off") and browser_workflow_catalog_mode != "edit":
            raise ValueError("Catalog deletion and progress updates require catalog editing")
        self.browser_workflow_mode = browser_workflow_mode
        self.browser_workflow_catalog = browser_workflow_catalog_mode == "edit"
        self.browser_workflow_delete = browser_workflow_delete_mode == "delete"
        self.browser_workflow_ratios = browser_workflow_ratio_mode == "apply"
        self.browser_role_admin_mode = browser_role_admin_mode
        self.browser_role_delete_mode = browser_role_delete_mode
        if browser_dashboard_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid browser dashboard mode")
        if browser_dashboard_mode != "off" and self.browser_attempts is None:
            raise ValueError("The browser dashboard requires local browser authentication")
        self.browser_dashboard_mode = browser_dashboard_mode
        if browser_project_mode not in ("off", "read", "read+create", "read+preferences", "read+preferences+create"):
            raise ValueError("Invalid browser project mode")
        if browser_project_mode != "off" and self.browser_attempts is None:
            raise ValueError("Browser projects require local browser authentication")
        self.browser_projects = frozenset(browser_project_mode.split("+")) - {"off"}
        if browser_search_mode not in ("off", "read") or browser_search_mode == "read" and not self.browser_projects:
            raise ValueError("Browser search requires project access and supports only read mode")
        self.browser_search = browser_search_mode == "read"
        for mode in (browser_project_settings_mode, browser_membership_mode, browser_roadmap_mode, browser_repository_admin_mode,
                     browser_project_file_mode, browser_project_admin_mode, browser_project_activity_mode):
            if mode not in ("off", "read", "edit"):
                raise ValueError("Invalid browser project feature mode")
            if mode != "off" and not self.browser_projects:
                raise ValueError("This feature requires browser projects")
        if browser_project_file_mode != "off" and files is None:
            raise ValueError("Browser project files require an attachment directory")
        if browser_wiki_mode not in ("off", "read", "edit", "read+files", "edit+files"):
            raise ValueError("Invalid browser Wiki mode")
        if browser_wiki_mode != "off" and not self.browser_projects:
            raise ValueError("Browser Wiki requires browser projects")
        if browser_wiki_admin_mode not in ("off", "manage"):
            raise ValueError("Invalid browser Wiki administration mode")
        self.browser_wiki_admin = browser_wiki_admin_mode == "manage"
        if self.browser_wiki_admin and not browser_wiki_mode.startswith("edit"):
            raise ValueError("Browser Wiki management requires the browser editor")
        content_modes = {"news": browser_news_mode, "documents": browser_document_mode, "messages": browser_forum_mode}
        self.browser_content = {key: mode for key, mode in content_modes.items() if mode != "off"}
        if self.browser_content and not self.browser_projects:
            raise ValueError("Browser content requires browser projects")
        if any(mode not in ("read", "edit", "read+files", "edit+files") for mode in self.browser_content.values()):
            raise ValueError("Invalid browser content mode")
        self.browser_content_files = frozenset(key for key, mode in content_modes.items() if mode.endswith("+files"))
        if self.browser_content_files and files is None:
            raise ValueError("Browser content files require attachment storage")
        self.browser_wiki_mode = browser_wiki_mode
        self.browser_wiki_files = browser_wiki_mode.endswith("+files")
        if self.browser_wiki_files and files is None:
            raise ValueError("Browser Wiki files require an attachment directory")
        self.browser_roadmap_mode = browser_roadmap_mode
        self.browser_project_file_mode = browser_project_file_mode
        self.browser_project_admin_mode = browser_project_admin_mode
        if browser_project_delete_mode not in ("off", "schedule"):
            raise ValueError("Invalid browser project deletion mode")
        self.browser_project_deletion = browser_project_delete_mode == "schedule"
        if self.browser_project_deletion and not self.browser_projects:
            raise ValueError("Browser project deletion requires browser projects")
        self.browser_project_settings_mode = browser_project_settings_mode
        self.browser_membership_mode = browser_membership_mode
        if browser_issue_mode not in ("off", "read", "read+schedule"):
            raise ValueError("Invalid browser issue mode")
        self.browser_issues = browser_issue_mode != "off"
        self.issue_navigation = IssueNavigation() if self.browser_issues else None
        self.browser_schedules = browser_issue_mode == "read+schedule"
        if self.browser_issues and self.browser_attempts is None:
            raise ValueError("Browser issue reads require local browser authentication")
        if browser_watcher_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid browser watcher mode")
        if browser_watcher_mode != "off" and not self.browser_issues:
            raise ValueError("Browser watchers require browser issue reads")
        self.browser_watcher_mode = browser_watcher_mode
        self.watcher_modes = {key: mode for key, mode in (
            ("issue", browser_watcher_mode), ("message", browser_forum_mode), ("wiki_page", browser_wiki_mode)
        ) if mode != "off"}
        self.subscription_types = subscription_types(browser_news_mode, browser_wiki_mode,
                                                     browser_forum_mode, browser_watcher_mode)
        if browser_reaction_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid browser reaction mode")
        if browser_reaction_mode != "off" and not self.browser_issues:
            raise ValueError("Browser reactions require browser issue reads")
        self.browser_reaction_mode = browser_reaction_mode
        if browser_content_reaction_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid browser content reaction mode")
        if browser_content_reaction_mode != "off" and not self.browser_content.keys() & {"news", "messages"}:
            raise ValueError("Content reactions require browser news or forums")
        self.browser_content_reaction_mode = browser_content_reaction_mode
        if browser_journal_mode not in ("off", "edit") or browser_journal_mode == "edit" and not self.browser_issues:
            raise ValueError("Browser journal editing requires browser issue reads")
        self.browser_journals = browser_journal_mode == "edit"
        self.journal_write_mode = journal_write_mode
        if browser_relation_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid browser relation mode")
        if browser_relation_mode != "off" and not self.browser_issues:
            raise ValueError("Browser relations require browser issue reads")
        self.browser_relation_mode = browser_relation_mode
        if browser_gantt_preference_mode not in ("off", "edit"):
            raise ValueError("Invalid browser Gantt preference mode")
        self.browser_gantt_preferences = browser_gantt_preference_mode == "edit"
        if self.browser_gantt_preferences and not self.browser_schedules:
            raise ValueError("Browser Gantt preferences require browser schedule access")
        if browser_agile_mode not in ("off", "read", "edit"):
            raise ValueError("Invalid browser agile mode")
        if browser_agile_mode != "off" and not self.browser_issues:
            raise ValueError("Browser agile pages require browser issue reads")
        self.browser_agile_mode = browser_agile_mode
        if browser_issue_write_mode not in ("off", "create", "update", "create+update"):
            raise ValueError("Invalid browser issue write mode")
        if browser_issue_write_mode != "off" and not self.browser_issues:
            raise ValueError("Browser issue changes require browser issue reads")
        self.browser_writes = frozenset(browser_issue_write_mode.split("+")) - {"off"}
        if browser_issue_actions not in ("off", "menu", "menu+watch", "menu+delete", "menu+watch+delete"):
            raise ValueError("Invalid browser issue actions")
        if browser_issue_actions != "off" and not self.browser_issues:
            raise ValueError("Browser issue actions require browser issue reads")
        self.browser_actions = frozenset(browser_issue_actions.split("+")) - {"off"}
        self.account_mode = account_mode
        self.profile_mode = profile_mode
        self.watcher_mode = watcher_mode
        self.category_write_mode = category_write_mode
        self.version_write_mode = version_write_mode
        self.relation_write_mode = relation_write_mode
        self.project_mode = project_mode
        self.issue_mode = issue_mode
        self.agile_write_mode = agile_write_mode
        self.issue_write_mode = issue_write_mode
        self.issue_update_mode = issue_update_mode
        self.issue_delete_mode = issue_delete_mode
        self.time_entry_mode = time_entry_mode
        self.time_entry_write_mode = time_entry_write_mode
        self.query_mode = query_mode
        self.query_write_mode = query_write_mode
        self.membership_mode = membership_mode
        self.membership_write_mode = membership_write_mode
        self.role_mode = role_mode
        self.role_write_mode = role_write_mode
        self.roadmap_mode = roadmap_mode
        self.roadmap_write_mode = roadmap_write_mode
        self.field_admin_mode = field_admin_mode
        self.field_admin_write_mode = field_admin_write_mode
        self.workflow_mode = workflow_mode
        self.workflow_write_mode = workflow_write_mode
        self.group_mode = group_mode
        self.group_write_mode = group_write_mode
        self.project_write_mode = project_write_mode
        self.news_write_mode = news_write_mode
        self.news_comment_mode = news_comment_mode
        self.document_write_mode = document_write_mode
        self.document_attachment_mode = document_attachment_mode
        self.relation_mode = relation_mode
        self.category_mode = category_mode
        self.version_mode = version_mode
        self.wiki_mode = wiki_mode
        self.wiki_write_mode = wiki_write_mode
        self.wiki_action_mode = wiki_action_mode
        self.directory_mode = directory_mode
        self.project_admin_mode = project_admin_mode
        self.project_delete_mode = project_delete_mode
        if browser_repository_mode not in ("off", "read", "read+links"):
            raise ValueError("Invalid browser repository mode")
        if browser_repository_mode != "off" and not self.browser_projects:
            raise ValueError("Browser repositories require browser projects")
        if browser_repository_mode == "read+links" and not self.browser_issues:
            raise ValueError("Browser revision links require browser issue reads")
        self.browser_repository_admin_mode = browser_repository_admin_mode
        self.repository_lifecycle = None
        if repository_delete_mode not in ("off", "confirm"):
            raise ValueError("Invalid repository removal mode")
        if repository_git_projects or repository_svn_projects or repository_delete_mode != "off" or repository_writer:
            if browser_repository_admin_mode != "edit":
                raise ValueError("Repository lifecycle actions require browser repository editing")
            from python_core_repository_lifecycle import RepositoryLifecycle

            self.repository_lifecycle = RepositoryLifecycle(
                database, mirror_root, fetch_locks, repository_git_projects, repository_svn_projects,
                repository_delete_mode == "confirm", repository_writer, fetch_writer, (registry, fetch_registry),
            )
        self.browser_repository_mode = browser_repository_mode
        if browser_git_host_mode != "off" and not self.browser_projects:
            raise ValueError("Git host pages require local browser projects")
        self.git_pages = GitPages(browser_git_host_mode) if browser_git_host_mode != "off" else None
        if (repository_mode != "off" or browser_repository_mode != "off") and (not registry or not mirror_root):
            raise ValueError("The repository browser requires a registry and a mirror root")
        self.repository_fetch = None
        if fetch_registry or fetch_writer:
            if browser_repository_mode == "off":
                raise ValueError("Local refresh requires the repository browser")
            from python_core_repository_fetch import BrowserFetch
            self.repository_fetch = BrowserFetch(database, registry, mirror_root, fetch_registry, fetch_locks, fetch_writer)
        self.repository_mode = repository_mode
        self.repository_write_mode = repository_write_mode
        self.registry, self.mirror_root = registry, mirror_root
        self.overview_mode = overview_mode
        self.activity_mode = activity_mode
        self.my_page_mode = my_page_mode
        self.preference_write_mode = preference_write_mode
        self.forum_mode = forum_mode
        self.forum_write_mode = forum_write_mode
        self.news_mode = news_mode
        self.document_mode = document_mode
        self.file_mode = file_mode
        self.file_write_mode = file_write_mode
        self.attachment_mode = attachment_mode
        self.search_mode = search_mode
        self.catalog_mode = catalog_mode
        self.user_index_mode = user_index_mode
        self.user_write_mode = user_write_mode
        self.user_delete_mode = user_delete_mode
        self.user_bulk_mode = user_bulk_mode
        self.user_import_mode = user_import_mode
        import_options = {
            "issues": (browser_issue_import_mode, "create" in self.browser_writes),
            "time": (browser_time_import_mode, browser_time_mode in ("edit", "edit+files")),
            "users": (browser_user_import_mode, browser_user_admin_mode == "edit"),
        }
        for kind, (mode, writable) in import_options.items():
            if mode not in ("off", "import") or mode == "import" and not writable:
                raise ValueError(f"Invalid browser import mode or missing write access for {kind}")
        self.browser_imports = frozenset(key for key, (mode, _) in import_options.items() if mode == "import")
        import_users = user_import_mode != "off" or "users" in self.browser_imports
        self.user_import_cipher = load_cipher(user_import_key) if import_users else None
        self.custom_field_mode = custom_field_mode
        if thumbnails not in ("none", "images", "images_and_pdf"):
            raise ValueError("Invalid attachment thumbnail mode")
        self.thumbnails = thumbnails
        if files is not None and (not files.is_absolute() or ".." in files.parts or files == files.parent):
            raise ValueError("An absolute attachment directory is required")
        if browser_issue_file_mode not in ("off", "read", "read+write"):
            raise ValueError("Invalid browser issue file mode")
        if browser_issue_file_mode != "off" and (not self.browser_issues or files is None):
            raise ValueError("Browser issue files require issue reads and an attachment directory")
        if browser_issue_file_mode == "read+write" and not self.browser_writes:
            raise ValueError("Browser issue uploads require an issue editor")
        self.browser_issue_files = browser_issue_file_mode
        if browser_attachment_mode not in ("off", "read", "edit", "edit+delete"):
            raise ValueError("Invalid browser attachment mode")
        if browser_attachment_mode != "off" and not (
                browser_issue_file_mode != "off" or self.browser_wiki_files
                or browser_project_file_mode != "off" or self.browser_content_files):
            raise ValueError("Browser attachment management requires browser files")
        self.browser_attachment_mode = browser_attachment_mode
        self.browser_attachment_edits = frozenset(kind for kind, enabled in (
            ("Issue", browser_issue_file_mode == "read+write" and "update" in self.browser_writes),
            ("WikiPage", browser_wiki_mode == "edit+files"),
            ("Project", browser_project_file_mode == "edit"), ("Version", browser_project_file_mode == "edit"),
            ("News", browser_news_mode == "edit+files"), ("Document", browser_document_mode == "edit+files"),
            ("Message", browser_forum_mode == "edit+files"),
        ) if enabled)
        if browser_attachment_mode.startswith("edit") and not self.browser_attachment_edits:
            raise ValueError("Browser attachment edits require a writable parent")
        if browser_time_mode not in ("off", "read", "edit", "edit+files"):
            raise ValueError("Invalid browser time mode")
        if browser_time_mode != "off" and self.browser_attempts is None:
            raise ValueError("Browser time tracking requires browser authentication")
        if browser_time_mode == "edit+files" and files is None:
            raise ValueError("Browser time files require an attachment directory")
        self.browser_time_mode = browser_time_mode
        if browser_query_mode not in ("off", "edit"):
            raise ValueError("Invalid browser query mode")
        self.browser_queries = browser_query_mode == "edit"
        if (self.browser_queries and not self.browser_issues and browser_time_mode == "off"
                and not self.browser_projects and browser_user_admin_mode == "off"):
            raise ValueError("Browser query editing requires issue, time, project or user administration reads")
        self.attachment_write_mode = attachment_write_mode
        self.files = files
        self.uploads = asyncio.Semaphore(2)
        self.download_mode = download_mode
        self.downloads = asyncio.Semaphore(2)
        self.attachment_reader = partial(read_attachment, files=files)
        origin = urlsplit(avatar_server)
        if origin.scheme not in ("http", "https") or not origin.hostname or origin.port == 0 or any(
            c.isspace() or not c.isprintable() or c in "?#@\\" for c in avatar_server
        ):
            raise ValueError("Invalid avatar server URL")
        self.avatar_server = avatar_server
        self.readers = asyncio.Semaphore(8)

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            while True:
                event = await receive()
                if event["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif event["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        elif scope["type"] == "http":
            download = None
            if (self.download_mode != "off" or self.browser_issue_files != "off"
                    or self.browser_time_mode == "edit+files" or self.browser_project_file_mode != "off"
                    or self.browser_wiki_files or self.browser_content_files):
                download = DOWNLOAD_PATH.fullmatch(scope["path"])
                if not download and self.browser_attachment_mode != "off":
                    download = ARCHIVE_PATH.fullmatch(scope["path"])
                if not download and self.thumbnails != "none":
                    download = PREVIEW_PATH.fullmatch(scope["path"])
                    if download and not download["thumbnail"] and scope["method"] == "POST" and self.browser_attachment_mode != "off":
                        download = None
                elif (not download and self.browser_attachment_mode != "off" and scope["method"] in ("GET", "HEAD")
                      and not any(k.lower() in (b"authorization", b"x-redmine-api-key") for k, _ in scope["headers"])):
                    preview = PREVIEW_PATH.fullmatch(scope["path"])
                    if preview and not preview["thumbnail"]:
                        download = preview
            if not download:
                return await self._http(scope, receive, send)
            if self.downloads.locked():
                return await Download(503, [(b"cache-control", b"no-store"), (b"content-length", b"0")], []).send(send)
            async with self.downloads:
                response = await self._http(scope, receive, send, download)
                if response is not None:
                    await response.send(send)

    async def _http(self, scope: dict, receive: Any, send: Any, download=None) -> Download | None:
        method = scope["method"]

        async def respond(status: int, body: bytes = b"", extra: tuple = ()) -> None:
            headers = list(extra)
            if status not in (204, 304):
                headers.append((b"content-length", str(len(body)).encode("ascii")))
            if status == 302 or status >= 400:
                headers.append((b"cache-control", b"no-store"))
            elif status in (201, 204):
                headers.append((b"cache-control", b"private, no-store"))
            await send({"type": "http.response.start", "status": status, "headers": headers})
            await send({"type": "http.response.body", "body": b"" if method == "HEAD" else body})

        headers = [(key.lower(), value) for key, value in scope["headers"]]
        if [v.lower() for k, v in headers if k == b"host"] != [self.host]:
            return await respond(400)
        path = scope["path"]
        project = PROJECT_PATH.fullmatch(path)
        action = PROJECT_ACTION_PATH.fullmatch(path) if self.project_write_mode != "off" else None
        server = isinstance(self.database, ServerDatabase)
        binary = UPLOAD_PATH.fullmatch(path) if self.attachment_write_mode != "off" else None
        time_issue = TIME_ISSUE_PATH.fullmatch(path) if self.time_entry_write_mode != "off" else None
        group_users = GROUP_USERS_PATH.fullmatch(path) if self.group_write_mode != "off" else None
        address_route = EMAIL_ADDRESSES.fullmatch(path) if self.email_edits or self.browser_attempts else None
        emails = address_route if self.email_edits else None
        account_form = self.account_edits and path == "/my/account"
        header_auth = any(k in (b"authorization", b"x-redmine-api-key") for k, _ in headers)
        git_page = GIT_PAGE.fullmatch(path) if self.git_pages else None
        archive = download and download.re is ARCHIVE_PATH
        if archive and header_auth:
            return await respond(403)
        attachment_form = ATTACHMENT_FORM.fullmatch(path) if self.browser_attachment_mode != "off" and not header_auth else None
        if attachment_form and attachment_form["id"] and method != "POST":
            attachment_form = None
        site_page = (self.browser_site_admin_mode != "off" and path in SITE_PATHS
                     and (path != TEST_EMAIL or self.browser_site_admin_mode == "edit"))
        use_groups = self.browser_group_admin_mode != "off" and not header_auth
        group_page = GROUP_ADMIN.fullmatch(path) if use_groups or self.group_mode != "off" else None
        browser_groups = use_groups and group_page
        use_users = self.browser_user_admin_mode != "off" and not header_auth
        user_page = USER_ADMIN.fullmatch(path) if use_users or self.user_index_mode != "off" else None
        browser_users = use_users and user_page
        use_projects = bool(self.browser_projects) and not header_auth
        search_page = BROWSER_SEARCH.fullmatch(path) if use_projects and self.browser_search else None
        use_files = use_projects and self.browser_project_file_mode != "off"
        file_page = PROJECT_FILES.fullmatch(path) if use_files or self.file_mode != "off" else None
        use_wiki = use_projects and self.browser_wiki_mode != "off"
        wiki_edits = use_wiki and self.browser_wiki_mode.startswith("edit")
        wiki_stream = None
        if use_wiki and self.browser_wiki_mode == "edit+files":
            wiki_stream = WIKI_UPLOAD_PATH.fullmatch(path)
        editor = None
        if wiki_edits or self.wiki_mode != "off" and self.wiki_write_mode != "off":
            editor = WIKI_EDITOR_PATH.fullmatch(path)
            if wiki_edits and editor and editor["format"] and "off" in (self.wiki_mode, self.wiki_write_mode):
                return await respond(404)
        wiki_form = WIKI_ADMIN_PATH.fullmatch(path) if use_wiki and self.browser_wiki_admin else None
        if wiki_edits and self.browser_wiki_files and not wiki_form:
            wiki_form = WIKI_FILES_PATH.fullmatch(path)
        wiki_files_form = wiki_form and wiki_form.re is WIKI_FILES_PATH
        wiki_action = None
        if not wiki_form and self.wiki_action_mode != "off" and method not in ("GET", "HEAD"):
            wiki_action = WIKI_ACTION_PATH.fullmatch(path)
        autocomplete = AUTOCOMPLETE.fullmatch(path) if use_projects and self.browser_search else None
        if autocomplete and not (use_wiki if autocomplete["kind"] == "wiki_pages" else self.browser_issues):
            return await respond(404)
        use_repository_admin = use_projects and self.browser_repository_admin_mode != "off"
        repo_admin = repository_admin.match(
            path, scope.get("query_string", b""), self.repository_lifecycle,
        ) if use_repository_admin else None
        repo_edit = self.browser_repository_admin_mode == "edit"
        if repo_admin and repo_admin["id"] and repo_admin["action"] != "committers" and not repo_edit:
            return await respond(404)
        use_repository = use_projects and self.browser_repository_mode != "off"
        use_links = use_repository and self.browser_repository_mode == "read+links"
        repository = REPOSITORY.fullmatch(path) if use_repository or self.repository_mode != "off" else None
        fetch = FETCH_CHANGESETS.fullmatch(path) if use_repository and self.repository_fetch else None
        api_links = "off" not in (self.repository_mode, self.repository_write_mode, self.issue_mode)
        related = CHANGESET_LINK.fullmatch(path) if use_links or api_links else None
        browser_link = related and use_links and not related["format"]
        if not browser_link and not api_links:
            related = None
        directory = DIRECTORY.fullmatch(path) if use_projects or self.directory_mode != "off" else None
        if use_projects and directory and directory["jump"]:
            return await respond(404)
        overview = OVERVIEW.fullmatch(path) if use_projects or self.overview_mode != "off" else None
        if overview and not overview["bookmark"] and method not in ("GET", "HEAD"):
            overview = None
        activity = ACTIVITY.fullmatch(path) if use_projects or self.activity_mode != "off" else None
        browser_deletion = None
        if use_projects and self.browser_project_deletion and method in ("GET", "HEAD", "POST"):
            browser_deletion = deletion_route(path, method)
            if browser_deletion and browser_deletion["bulk"] and (
                    method != "POST" or self.browser_project_admin_mode != "edit"):
                browser_deletion = None
        use_management = use_projects and self.browser_project_admin_mode != "off"
        management = MANAGEMENT.fullmatch(path) if use_management or self.project_admin_mode != "off" else None
        browser_project = (directory or overview or activity or (management if use_management else None)) if use_projects else None
        use_members = use_projects and self.browser_membership_mode != "off"
        use_settings = use_projects and self.browser_project_settings_mode != "off"
        settings = PROJECT_SETTINGS.fullmatch(path) if use_settings or self.project_mode != "off" else None
        if server and settings:
            if settings["view"] == "/settings":
                raw_tab = scope.get("query_string", b"")
                if len(raw_tab) > 2048 or unquote_to_bytes(raw_tab) not in (b"", b"tab=info", b"tab=issues"):
                    settings = None
            elif not settings["view"] and method not in ("POST", "PATCH", "PUT"):
                settings = None
        use_roadmap = use_projects and self.browser_roadmap_mode != "off"
        roadmap = roadmap_route(path, scope.get("query_string", b"")) if use_roadmap or self.roadmap_mode != "off" else None
        member_page = MEMBER_ADMIN.fullmatch(path) if use_members or self.membership_mode != "off" else None
        use_workflows = self.browser_workflow_mode != "off" and not header_auth
        workflow_page = WORKFLOW_ADMIN.fullmatch(path) if use_workflows or self.workflow_mode != "off" else None
        browser_workflows = use_workflows and workflow_page
        use_roles = self.browser_role_admin_mode != "off" and not header_auth
        role_page = ROLE_ADMIN.fullmatch(path) if use_roles or self.role_mode != "off" else None
        browser_roles = use_roles and role_page
        use_session = not header_auth and self.browser_agile_mode != "off"
        agile = AGILE.fullmatch(path) if use_session or self.issue_mode != "off" else None
        session_issues = self.browser_issues and not header_auth
        can_update = "update" in self.browser_writes if session_issues else self.issue_update_mode != "off"
        can_create = "create" in self.browser_writes if session_issues else self.issue_write_mode != "off"
        issue_form = None
        creating = collection_post = False
        if session_issues or self.issue_mode != "off":
            if can_update:
                issue_form = ISSUE_EDITOR_PATH.fullmatch(path)
            if can_create and (not issue_form or issue_form["preview"]):
                candidate = ISSUE_NEW_PATH.fullmatch(path)
                if candidate and candidate["preview"]:
                    creating = not candidate["key"] and new_preview(scope.get("query_string", b""))
                elif candidate:
                    collection_post = not (candidate["new"] or candidate["copy"])
                    creating = not collection_post or method == "POST"
                if creating:
                    issue_form = candidate
        watcher = WATCHER_PATH.fullmatch(path) if self.watcher_mode != "off" else None
        bulk = None
        journal_diff = JOURNAL_DIFF.fullmatch(path) if session_issues else None
        quote_form = QUOTE_FORM.fullmatch(path) if session_issues and can_update else None
        journal_form = JOURNAL_FORM.fullmatch(path) if self.browser_journals and not header_auth else None
        reaction_form = REACTION_FORM.fullmatch(path) if self.browser_reaction_mode == "edit" and not header_auth else None
        delegated = path in WATCHER_ACTIONS and not header_auth and bool(self.watcher_modes)
        subscription = path == WATCH_PATH and not header_auth and bool(self.subscription_types)
        watcher_form = WATCHER_FORM.fullmatch(path) if self.browser_watcher_mode == "edit" and not header_auth else None
        relation_form = RELATION_FORM.fullmatch(path) if self.browser_relation_mode == "edit" and not header_auth else None
        browser_upload = None
        if not header_auth and self.browser_issue_files == "read+write":
            browser_upload = ISSUE_UPLOAD_PATH.fullmatch(path)
            if browser_upload and ("create" if browser_upload["project"] else "update") not in self.browser_writes:
                return await respond(404)
        issue_interaction = reaction_form or journal_diff or quote_form or journal_form or watcher_form or relation_form
        use_actions = session_issues and "menu" in self.browser_actions
        if use_actions:
            delete_form = "delete" in self.browser_actions and path == "/issues/bulk_delete"
            menu_watch = "watch" in self.browser_actions and path == "/issues/context_menu/watchers"
            if can_update or can_create:
                bulk = BULK_PATH.fullmatch(path)
        else:
            delete_form = ("off" not in (self.issue_mode, self.issue_delete_mode)
                           and (path == "/issues/bulk_delete" or not server and path == "/issues" and method == "DELETE"))
            menu_watch = path == "/issues/context_menu/watchers" and self.watcher_mode != "off"
            if self.issue_mode != "off" and (self.issue_update_mode != "off" or self.issue_write_mode != "off"):
                bulk = BULK_PATH.fullmatch(path)
        menu = (use_actions or self.issue_mode != "off") and (path == "/issues/context_menu" or menu_watch)
        browser_actions = use_actions and bool(menu or delete_form or bulk)
        use_gantt_preferences = self.browser_gantt_preferences and not header_auth
        gantt_save = (GANTT_SAVE.fullmatch(path)
                      if use_gantt_preferences or "off" not in (self.issue_mode, self.preference_write_mode) else None)
        use_query_session = not header_auth and self.browser_queries
        header_queries = ("off" not in (self.query_mode, self.query_write_mode)
                          and (self.issue_mode != "off" or self.time_entry_mode != "off"))
        query_form = QUERY_FORM_PATH.fullmatch(path) if use_query_session or header_queries else None
        use_time_session = not header_auth and self.browser_time_mode != "off"
        time_page = TIME_FORM.fullmatch(path) if use_time_session or self.time_entry_mode != "off" else None
        imports = (self.issue_mode, self.time_entry_mode, self.user_import_mode)
        use_imports = not header_auth and bool(self.browser_imports)
        wizard = IMPORT_PATH.fullmatch(path) if use_imports or any(mode != "off" for mode in imports) else None
        browser_import = use_imports and wizard is not None
        dashboard_enabled = self.browser_dashboard_mode != "off"
        personal = MY_PAGE.fullmatch(path) if self.my_page_mode != "off" or dashboard_enabled else None
        browser_page = personal and dashboard_enabled and not header_auth
        if path in (CONFIRM, VERIFY) and not self.authenticator:
            return await respond(404)
        factor_admin = self.manage_factors and self.browser_user_admin_mode == "edit"
        factor_methods = pairing_methods(path, factor_admin) if self.manage_factors else None
        registration = self.registration_attempts is not None and path in ACCOUNT_PATHS
        self_delete = path == SELF_DELETE and self.browser_self_delete_mode != "off"
        account_route = path in BROWSER_PATHS or address_route or factor_methods or registration or self_delete
        browser_account = self.browser_attempts is not None and account_route and (
            (path != "/my/account" and not emails) or not any(k == b"x-redmine-api-key" for k, _ in headers)
        )
        home = self.browser_attempts is not None and path in ("/", "/robots.txt")
        browser = browser_account or browser_page or home
        local_content = self.browser_content if use_projects else {}
        content_reaction = (content_reaction_route(path, local_content)
                            if self.browser_content_reaction_mode == "edit" else None)
        content = content_route(path, scope.get("query_string", b""), local_content.get("news", self.news_mode),
                                local_content.get("documents", self.document_mode))
        forum = (forum_route(path, scope.get("query_string", b""))
                 if "messages" in local_content or self.forum_mode != "off" else None)
        browser_content = local_content.get("messages" if forum else content["module"]) if forum or content else None
        document_upload = DOCUMENT_ATTACHMENT_PATH.fullmatch(path) if self.document_attachment_mode != "off" else None
        comment = NEWS_COMMENT_PATH.fullmatch(path) if self.news_comment_mode != "off" else None
        if content:
            document_upload = comment = None
        use_fields = self.browser_field_admin_mode != "off" and not header_auth
        use_activities = use_projects and self.browser_project_activity_mode != "off"
        field_page = FIELD_ADMIN.fullmatch(path) if use_fields or use_activities or self.field_admin_mode != "off" else None
        if field_page and field_page["settings"] == "settings":
            raw_tab = scope.get("query_string", b"")
            if len(raw_tab) > 2048 or unquote_to_bytes(raw_tab) != b"tab=activities":
                field_page = None
        browser_fields = field_page and (use_activities if field_page["project"] else use_fields)
        if not browser_fields and self.field_admin_mode == "off":
            field_page = None
        if server and not (browser or site_page or browser_deletion or browser_project or wizard or project or action or binary or time_issue or download or group_users
                           or search_page or autocomplete or repo_admin or repository or related or fetch or file_page or attachment_form or git_page
                           or content or forum or document_upload or comment or content_reaction
                           or wiki_stream or editor or wiki_form or wiki_action
                           or account_form or emails or user_page or group_page or member_page or settings
                           or role_page or workflow_page or field_page or management or roadmap or gantt_save or query_form
                           or time_page or agile or issue_form
                           or issue_interaction or browser_upload or delegated or subscription
                           or watcher or menu or delete_form or bulk
                           or path in HEALTH or path in CATALOG or any(
            pattern.fullmatch(path) for pattern in (
                RESOURCE_PATH, QUERY_PATH, RELATION_PATH, MEMBERSHIP_PATH, ROLE_PATH, GROUP_PATH,
                USER_PATH, ACCOUNT_PATH, FIELD_PATH, ISSUE_PATH, TIME_PATH, WIKI_PATH, WIKI_HISTORY_PATH, WIKI_VIEW_PATH,
                SEARCH_PATH, ATTACHMENT_PATH,
                DOCUMENT_PATH, NEWS_PATH, GANTT_PATH, CALENDAR_PATH, ISSUE_LIST_PATH, ISSUE_VIEW_PATH, REPORT_PATH,
            )
        )):
            return await respond(404)
        # Only a create form may write to an extensionless server issue collection.
        if server and method not in ("GET", "HEAD") and not collection_post and ISSUE_LIST_PATH.fullmatch(path):
            return await respond(405, extra=((b"allow", b"GET, HEAD"),))
        resource = RESOURCE_PATH.fullmatch(path)
        queries = QUERY_PATH.fullmatch(path)
        relation = RELATION_PATH.fullmatch(path)
        membership = MEMBERSHIP_PATH.fullmatch(path)
        role = ROLE_PATH.fullmatch(path)
        group = GROUP_PATH.fullmatch(path)
        user = USER_PATH.fullmatch(path)
        journal = JOURNAL_API.fullmatch(path) if self.journal_write_mode != "off" else None
        streaming = (binary or forum_upload(forum, method, headers) or content and content["upload"]
                     or file_page and method == "POST" and not file_page["id"])
        browser_roadmap = use_roadmap and roadmap
        browser_files = use_files and file_page
        if browser_roadmap and roadmap["view"] == "/status_by":
            return await respond(404)
        if field_page or roadmap or forum or repo_admin:
            settings = None
        if repo_admin:
            member_page = None
        if member_page and member_page["settings"] == "settings":
            raw_tab = scope.get("query_string", b"")
            if len(raw_tab) <= 2048 and unquote_to_bytes(raw_tab) == b"tab=members":
                settings = None
            elif server and not (settings or roadmap or forum or field_page):
                return await respond(404)
            elif settings or field_page or roadmap or forum or use_members:
                member_page = None
        if settings and not settings["view"] and method in ("GET", "HEAD"):
            settings = None
        deletion = browser_deletion or (deletion_route(path, method) if self.project_delete_mode != "off" else None)
        if directory or management or deletion:
            settings = None
        browser_download = download and not header_auth and (
            self.browser_issue_files != "off" or self.browser_time_mode == "edit+files" or use_files or self.browser_wiki_files
            or self.browser_content_files
        )
        streaming = streaming or browser_upload or wiki_stream or (wiki_files_form and method == "POST")
        browser_settings = use_settings and settings
        browser_members = use_members and member_page
        browser_gantt_save = gantt_save if use_gantt_preferences else None
        browser_agile = agile if use_session else None
        admin_page = (site_page or settings or deletion or management or directory or overview or activity or personal or gantt_save or agile
                      or forum or content or file_page or roadmap
                      or field_page or workflow_page or role_page or member_page or group_page
                      or user_page)
        account = ACCOUNT_PATH.fullmatch(path) if self.account_mode != "off" else None
        account_edit = account_form or (account and method == "PUT" and self.account_edits)
        fields = FIELD_PATH.fullmatch(path) if self.custom_field_mode != "off" else None
        browser_time = use_time_session and time_page is not None
        time_upload = time_multipart(time_page, method, headers)
        streaming = streaming or time_upload
        time_entry = TIME_PATH.fullmatch(path)
        browser_query = use_query_session and query_form is not None
        browser_editor = (site_page or delegated or subscription or browser_query or browser_time or browser_actions or browser_project is not None
                          or browser_deletion or browser_settings or browser_members or browser_roadmap
                          or browser_files or browser_content or content_reaction or browser_users or browser_groups
                          or browser_roles or browser_workflows or browser_fields or browser_import or attachment_form or archive or git_page or repo_admin)
        # Readers that build absolute URLs share the same origin and locale policy.
        for pattern, reader in ((ISSUE_PATH, read_issues), (ISSUE_VIEW_PATH, read_issue_view),
                                (ISSUE_LIST_PATH, read_issue_list), (REPORT_PATH, read_issue_report),
                                (GANTT_PATH, read_gantt), (CALENDAR_PATH, read_calendar),
                                (NEWS_PATH, read_news),
                                (DOCUMENT_PATH, read_documents), (WIKI_PATH, read_wiki),
                                (WIKI_HISTORY_PATH, read_wiki_history), (WIKI_VIEW_PATH, read_wiki_view),
                                (ATTACHMENT_PATH, self.attachment_reader), (SEARCH_PATH, read_search)):
            if wiki_action and reader is read_wiki_view:
                continue
            linked = pattern.fullmatch(path)
            if linked:
                break
        dynamic = (browser or git_page or repo_admin or attachment_form or delegated or subscription or content_reaction or reaction_form or journal_diff
                   or quote_form or journal or journal_form or watcher_form
                   or relation_form or search_page or autocomplete
                   or browser_upload or wiki_stream or related or repository or fetch or project or action or resource or queries
                   or time_entry or time_issue or linked or relation or membership
                   or role or group or group_users or user or account or account_form or emails or fields or watcher or binary or download
                   or document_upload or comment or wiki_form or wiki_action or editor or issue_form or query_form
                   or bulk or delete_form or menu or time_page or wizard or admin_page)
        expected = encoded_download_path(download) if download and download.re is DOWNLOAD_PATH else path.encode()
        if repository:
            expected = quote(path).encode("ascii")
        raw = scope.get("raw_path", expected)
        wiki_view = linked and reader in (read_wiki_history, read_wiki_view)
        issue_view = linked and reader in (read_issue_view, read_issue_list, read_issue_report, read_gantt, read_calendar)
        browser_issue = session_issues and issue_view and (
            self.browser_schedules or reader in (read_issue_list, read_issue_view, read_issue_report)
        )
        browser_form = issue_form if session_issues and path != "/issues" else None
        browser_route = (issue_interaction or browser_gantt_save or browser_agile or browser_form
                         or (linked if browser_issue else None))
        if browser_issue and not browser_form and method not in ("GET", "HEAD"):
            return await respond(405, extra=((b"allow", b"GET, HEAD"),))
        if issue_view and not browser_issue and self.issue_mode == "off":
            return await respond(404)
        browser_wiki = wiki_form
        if wiki_edits and editor and not editor["format"]:
            browser_wiki = editor
        elif use_wiki and wiki_view and (reader is read_wiki_view or not linked["format"]):
            browser_wiki = linked
        browser_editor = browser_editor or search_page or browser_wiki or browser_link or fetch or (use_repository and repository)
        if wiki_view and not browser_wiki and self.wiki_mode == "off":
            return await respond(404)
        wiki_route = wiki_stream or editor or wiki_form or wiki_action or (linked if reader is read_wiki or wiki_view else None)
        if (scope.get("root_path") or path not in CATALOG and path not in HEALTH and not dynamic
                or raw != expected and not (wiki_route and raw == encoded_wiki_path(wiki_route))):
            return await respond(404)
        category = resource and (resource["category"] or resource["index"] == "issue_categories")
        version = resource and (resource["version"] or resource["index"] == "versions")
        write_mode = "off"
        if wiki_action:
            write_mode = self.wiki_action_mode
        elif relation:
            write_mode = self.relation_write_mode
        elif category:
            write_mode = self.category_write_mode
        elif version:
            write_mode = self.version_write_mode
        elif time_entry or time_issue:
            write_mode = self.time_entry_write_mode
        elif membership:
            write_mode = self.membership_write_mode
        elif user:
            write_mode = self.user_delete_mode if method == "DELETE" else self.user_write_mode
        elif group or group_users:
            write_mode = self.group_write_mode
        elif project or action:
            write_mode = self.project_write_mode
        elif linked and reader is read_wiki and linked["title"] and not linked["version"]:
            write_mode = self.wiki_write_mode
        elif linked and reader is read_news:
            write_mode = self.news_write_mode
        elif linked and reader is read_issues:
            if linked["id"] or method == "DELETE" and not linked["key"]:
                write_mode = self.issue_delete_mode if method == "DELETE" else self.issue_update_mode
            else:
                write_mode = self.issue_write_mode
        elif comment:
            write_mode = self.news_comment_mode
        elif document_upload:
            write_mode = self.document_attachment_mode
        elif linked and reader is read_documents:
            write_mode = self.file_write_mode if linked["index"] == "files" else self.document_write_mode
        elif binary or linked and reader is self.attachment_reader:
            write_mode = self.attachment_write_mode
        resource_write = write_mode != "off" and method not in ("GET", "HEAD")
        allowed = ("GET", "HEAD")
        if repo_admin:
            allowed = repository_admin.methods(repo_admin, repo_edit)
        elif git_page:
            if git_page["events"]:
                allowed = ("GET", "HEAD")
            elif git_page["cid"]:
                allowed = ("POST",)
            else:
                allowed = ("GET", "HEAD", "POST")
        elif attachment_form:
            if attachment_form["id"]:
                if self.browser_attachment_mode != "edit+delete":
                    return await respond(403)
                allowed = ("POST",)
            elif not attachment_form["edit"]:
                if not self.browser_attachment_mode.startswith("edit"):
                    return await respond(403)
                allowed = ("POST",)
        elif delegated:
            allowed = ("POST", "DELETE") if path == "/watchers" else ("GET", "HEAD")
        elif subscription:
            allowed = ("GET", "HEAD", "POST", "DELETE")
        elif reaction_form or content_reaction:
            allowed = ("GET", "HEAD", "POST")
        elif quote_form:
            allowed = ("POST",) if quote_form["reply"] else ("GET", "HEAD", "POST")
        elif journal_diff:
            allowed = ("GET", "HEAD")
        elif journal_form:
            allowed = ("GET", "HEAD") if journal_form["edit"] else ("POST",)
        elif journal:
            allowed = ("PUT", "PATCH")
        elif watcher_form:
            allowed = ("POST",) if watcher_form["user"] else ("GET", "HEAD", "POST")
        elif relation_form:
            allowed = ("POST",) if relation_form["id"] else ("GET", "HEAD", "POST")
        elif fetch:
            allowed = ("POST",)
        elif related:
            allowed = ("DELETE",) if related["iid"] and related["format"] else ("POST",)
        elif settings:
            updates = ("POST",) if browser_settings else ("POST", "PATCH", "PUT")
            allowed = ("GET", "HEAD") if settings["view"] else updates
        elif deletion:
            allowed = (("POST", "DELETE") if deletion["bulk"] else
                       ("GET", "HEAD", "POST") if deletion["preview"] else ("DELETE",))
        elif management:
            if management["action"] == "copy":
                allowed = ("GET", "HEAD", "POST")
            elif management["action"]:
                allowed = ("POST",) if browser_project else ("POST", "PUT")
        elif directory:
            allowed = directory_methods(directory)
        elif overview:
            bookmark_methods = ("POST",) if browser_project else ("POST", "DELETE")
            allowed = bookmark_methods if overview["bookmark"] else ("GET", "HEAD")
        elif agile:
            writable = self.browser_agile_mode == "edit" if browser_agile else self.agile_write_mode != "off"
            allowed = agile_methods(agile, writable, browser=bool(browser_agile))
            if not allowed:
                return await respond(404)
        elif factor_methods:
            allowed = factor_methods
        elif browser_account and path in (CONFIRM, VERIFY):
            allowed = ("GET", "HEAD") if path == CONFIRM else ("POST",)
        elif browser_account:
            allowed = ("POST",) if address_route and address_route["id"] else ("GET", "HEAD", "POST")
        elif emails:
            allowed = ("POST", "PUT", "PATCH", "DELETE") if emails["id"] else ("GET", "HEAD", "POST")
        elif account_form:
            allowed += ("POST",)
        elif account and self.account_edits:
            allowed += ("PUT",)
        elif personal:
            writable = self.browser_dashboard_mode == "edit" if browser_page else self.preference_write_mode != "off"
            allowed = my_methods(personal, writable)
            if not allowed:
                return await respond(404)
        elif gantt_save:
            allowed = ("POST",)
        elif activity:
            allowed = ("GET", "HEAD") if activity["atom"] else ("GET", "HEAD", "POST")
        elif forum:
            allowed = forum_methods(forum)
        elif content:
            allowed = content_methods(content)
        elif file_page:
            allowed = ("POST",) if file_page["id"] else ("GET", "HEAD")
            if not file_page["new"] and not file_page["id"]:
                allowed += ("POST",)
        elif roadmap:
            allowed = roadmap_methods(roadmap)
            if browser_roadmap:
                allowed = tuple(verb for verb in allowed if verb in ("GET", "HEAD", "POST"))
        elif field_page:
            allowed = field_methods(field_page)
            if browser_fields:
                allowed = tuple(verb for verb in allowed if verb in ("GET", "HEAD", "POST"))
        elif workflow_page:
            allowed = workflow_methods(workflow_page)
            if browser_workflows:
                allowed = tuple(verb for verb in allowed if verb in ("GET", "HEAD", "POST"))
        elif role_page:
            allowed = role_methods(role_page)
            if browser_roles:
                verbs = ("GET", "HEAD", "POST") if self.browser_role_admin_mode == "edit" else ("GET", "HEAD")
                allowed = tuple(verb for verb in allowed if verb in verbs)
        elif member_page:
            allowed = member_methods(member_page)
            if browser_members and "POST" in allowed:
                allowed = ("POST",)
        elif browser_groups:
            allowed = tuple(verb for verb in group_methods(group_page, self.browser_group_admin_mode == "edit")
                            if verb in ("GET", "HEAD", "POST"))
        elif group_page:
            allowed = group_methods(group_page, self.group_write_mode != "off")
        elif site_page:
            edit = path == "/settings/edit" and self.browser_site_admin_mode == "edit"
            allowed = ("POST",) if path == TEST_EMAIL else ("GET", "HEAD", "POST") if edit else ("GET", "HEAD")
        elif browser_users:
            allowed = admin_methods(user_page, self.browser_user_admin_mode == "edit", browser=True)
        elif admin_page:
            allowed = admin_methods(admin_page, self.user_write_mode != "off")
        elif wizard:
            allowed = import_methods(wizard)
        elif time_page:
            allowed = time_methods(time_page)
            if browser_time:
                methods = ("GET", "HEAD") if self.browser_time_mode == "read" else ("GET", "HEAD", "POST")
                allowed = tuple(verb for verb in allowed if verb in methods)
        elif menu:
            allowed = ("POST",) if menu_watch else ("GET", "HEAD") if browser_actions else ("GET", "HEAD", "POST")
        elif delete_form:
            allowed = ("DELETE",) if path == "/issues" else ("GET", "HEAD", "POST")
        elif bulk:
            save_methods = ("POST",) if browser_actions else ("POST", "PATCH")
            allowed = save_methods if bulk["save"] else ("GET", "HEAD", "POST")
        elif query_form:
            if not (query_form["new"] or query_form["edit"]):
                allowed = ("POST", "PATCH", "PUT", "DELETE") if query_form["id"] and not browser_query else ("POST",)
        elif browser_form:
            if browser_form["preview"]:
                allowed = ("POST",)
            elif not creating:
                allowed += ("POST",)
            elif not (browser_form["new"] or browser_form["copy"]):
                allowed = ("POST",)
        elif collection_post:
            allowed += ("POST",)
        elif creating and issue_form["copy"]:
            allowed = ("GET", "HEAD")
        elif browser_wiki:
            if wiki_form:
                allowed += ("POST",)
            elif editor:
                allowed = ("POST",) if editor["preview"] else ("GET", "HEAD", "POST")
        elif editor or issue_form:
            allowed = ("POST", "PUT", "PATCH") if (editor or issue_form)["preview"] else ("GET", "HEAD", "POST")
        elif wiki_action:
            if linked:
                # Formatted revision URLs also support the existing read methods.
                allowed += ("DELETE",)
            else:
                allowed = ("DELETE",) if wiki_action["version"] else ("POST",)
        elif watcher:
            allowed = ("DELETE",) if watcher["user"] else ("POST",)
        elif comment:
            allowed = ("DELETE",) if comment["comment_id"] else ("POST",)
        elif time_issue or binary or browser_upload or wiki_stream or document_upload:
            allowed = ("POST",)
        elif group_users:
            allowed = ("DELETE",) if group_users["user"] else ("POST", "DELETE")
        elif action:
            allowed = ("POST", "PUT")
        elif user:
            if self.user_write_mode != "off":
                allowed += ("PUT", "PATCH") if user["id"] else ("POST",)
            if user["id"] and self.user_delete_mode != "off":
                allowed += ("DELETE",)
        elif resource_write and project:
            allowed += ("PUT", "PATCH", "DELETE") if project["key"] else ("POST",)
        elif linked and reader is read_issues:
            if not linked["id"]:
                if self.issue_write_mode != "off":
                    allowed += ("POST",)
            else:
                if self.issue_update_mode != "off":
                    allowed += ("PUT", "PATCH")
            if self.issue_delete_mode != "off" and not linked["key"]:
                allowed += ("DELETE",)
        elif resource_write and linked and reader is read_wiki:
            allowed += ("PUT", "PATCH", "DELETE")
        elif resource_write and (time_entry or membership or group or linked):
            allowed += ("PUT", "PATCH", "DELETE") if (time_entry or membership or group or linked)["id"] else ("POST",)
        elif resource_write and relation:
            allowed += ("POST",) if relation["issue"] else ("DELETE",)
        elif resource_write:
            allowed += ("POST",) if resource["index"] else ("PUT", "PATCH", "DELETE")
        if browser_content:
            allowed = tuple(verb for verb in allowed if verb in ("GET", "HEAD", "POST"))
        if server:
            if action or (project and self.project_delete_mode == "off"):
                allowed = tuple(verb for verb in allowed if verb != "DELETE")
            elif not (browser or site_page or browser_deletion or browser_project or related or fetch or issue_interaction or browser_upload or delegated or subscription
                      or project or binary or attachment_form or git_page or repo_admin or time_page or time_entry or time_issue or group or group_users or membership or user
                      or account or account_form or emails or user_page or group_page or member_page
                      or role_page or workflow_page or field_page or management or settings or category or version
                      or roadmap or file_page or relation or gantt_save
                      or query_form or wizard or agile or issue_form or collection_post or watcher or menu or delete_form or bulk
                      or wiki_form or wiki_action or wiki_stream or editor
                      or content or forum or comment or document_upload or content_reaction
                      or (linked and reader in (read_issues, read_wiki, read_news))
                      or (linked and reader is self.attachment_reader)
                      or (linked and reader is read_documents and (linked["index"] != "files" or not linked["id"]))):
                allowed = ("GET", "HEAD")
        if method not in allowed:
            return await respond(405, extra=((b"allow", ", ".join(allowed).encode()),))
        length = 0
        lengths = [v for k, v in headers if k == b"content-length"]
        delete_with_body = delegated or subscription or emails or query_form or delete_form or time_page or admin_page
        optional_body = action or wiki_action or (method == "DELETE" and not delete_with_body)
        editing = (git_page or repo_admin or attachment_form or quote_form or journal_form or journal or browser or emails or account_edit or editor or issue_form or query_form
                   or bulk or delete_form or menu or time_page or wizard or admin_page)
        if (not optional_body and method in ("POST", "PUT", "PATCH", "DELETE")) or resource_write and lengths:
            digits = 9 if streaming else 6 if editing else 4
            if len(lengths) != 1 or not 1 <= len(lengths[0]) <= digits or not lengths[0].isdigit():
                return await respond(400)
            length = int(lengths[0])
            limit = WORKFLOW_LIMIT if workflow_page or field_page or attachment_form else EDIT_LIMIT if editing else WRITE_LIMIT
            if site_page:
                limit = SETTINGS_LIMIT
            elif journal or journal_form or quote_form:
                limit = JOURNAL_LIMIT
            elif browser_agile or browser and path != "/my/account" or emails or account and method == "PUT":
                limit = WRITE_LIMIT
            if not streaming and (length > limit
                               or not length and not (optional_body or admin_page)):
                return await respond(400)
        reject_query = not registration and (browser or not dynamic or fields or journal or journal_form or watcher or download)
        if (scope.get("query_string") and reject_query) or any(
            key == b"transfer-encoding" or key == b"content-length" and value != str(length).encode()
            for key, value in headers
        ):
            return await respond(400)
        # Complete the bounded request before acquiring a database lock.
        payload = bytearray()
        if not streaming:
            try:
                async with asyncio.timeout(5):
                    # Multipart clients can send four events per field plus the closing boundary and EOF.
                    events = 20 if browser_import and path == "/imports" else 16
                    for _ in range(events):
                        event = await receive()
                        if event["type"] == "http.disconnect":
                            return
                        chunk = event.get("body", b"")
                        if event["type"] != "http.request" or len(payload) + len(chunk) > length:
                            return await respond(400)
                        payload.extend(chunk)
                        if not event.get("more_body"):
                            break
                    else:
                        return await respond(400)
            except TimeoutError:
                return await respond(408)
            if len(payload) != length:
                return await respond(400)

        if path in HEALTH:
            wants_json = path == "/up.json" or (
                path == "/up" and any(k == b"accept" and v == b"application/json" for k, v in headers)
            )
            if wants_json:
                now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                body = json.dumps({"status": "up", "timestamp": now}, separators=(",", ":")).encode()
                media = b"application/json"
            else:
                body, media = HTML_UP, b"text/html"
        else:
            credentials = [(k, v) for k, v in headers if k in CREDENTIAL_HEADERS]
            use_workspace = home or autocomplete or browser_route or browser_download or browser_upload or wiki_stream or browser_editor
            use_browser = browser or use_workspace
            if use_browser:
                if (not self.authenticator and not (path == "/login" and method in ("GET", "HEAD"))
                        and any(k == b"cookie" and v.startswith((COOKIE + b"=st.", COOKIE + b"=t")) for k, v in credentials)):
                    return await respond(403)
                if ((self.public_scheme or scope.get("scheme")) != "https" or len(credentials) > 1
                        or credentials and credentials[0][0] != b"cookie"):
                    return await respond(403)
            elif (related or repository or watcher or resource_write or download or wiki_view or issue_view or editing) and not credentials and not (
                    group_page and profile_request(group_page, method)):
                return await respond(401)
            allow_other = False
            if credentials and not use_browser:
                if (self.public_scheme or scope.get("scheme")) != "https" or len(credentials) != 1:
                    return await respond(403)
                header = credentials[0][0]
                mode = "off"
                if related or repository:
                    if related and not (_accepts(self.repository_write_mode, header) and _accepts(self.issue_mode, header)):
                        return await respond(403)
                    mode = self.repository_mode
                elif settings:
                    if method not in ("GET", "HEAD") and not _accepts(self.project_write_mode, header):
                        return await respond(403)
                    mode = self.project_mode
                elif deletion:
                    mode = self.project_delete_mode
                elif management:
                    if server and management["action"] and not _accepts(self.project_write_mode, header):
                        return await respond(403)
                    mode = self.project_admin_mode
                elif directory:
                    mode = self.directory_mode
                elif agile:
                    requires_write = method not in ("GET", "HEAD") or agile["new"] or agile["action"] == "edit"
                    if requires_write and not _accepts(self.agile_write_mode, header):
                        return await respond(403)
                    mode = self.issue_mode
                elif gantt_save:
                    if not _accepts(self.preference_write_mode, header):
                        return await respond(403)
                    mode = self.issue_mode
                elif emails or account_edit:
                    if header != b"x-redmine-api-key":
                        return await respond(403)
                    mode = self.account_mode
                elif personal:
                    if method == "POST" and not _accepts(self.preference_write_mode, header):
                        return await respond(403)
                    mode = self.my_page_mode
                elif overview or activity:
                    mode = self.overview_mode if overview else self.activity_mode
                elif forum:
                    mode = self.forum_mode
                elif content:
                    mode = self.news_mode if content["module"] == "news" else self.document_mode
                elif file_page:
                    mode = self.file_mode
                elif roadmap:
                    if (method not in ("GET", "HEAD") and roadmap["view"] != "/status_by"
                            and not _accepts(self.roadmap_write_mode, header)):
                        return await respond(403)
                    mode = self.roadmap_mode
                elif field_page:
                    mode = self.field_admin_mode
                elif workflow_page:
                    mode = self.workflow_mode
                elif role_page:
                    mode = self.role_mode
                elif member_page:
                    mode = self.membership_mode
                elif group_page:
                    mode = self.group_mode
                elif admin_page:
                    mode = self.user_index_mode
                    bulk_enabled = _accepts(self.user_bulk_mode, header)
                    can_change_status = bulk_enabled and _accepts(self.user_write_mode, header)
                    can_remove_users = bulk_enabled and _accepts(self.user_delete_mode, header)
                elif wizard:
                    allow_issues = _accepts(self.issue_mode, header) and _accepts(self.issue_write_mode, header)
                    allow_time_import = _accepts(self.time_entry_mode, header) and _accepts(self.time_entry_write_mode, header)
                    allow_users = _accepts(self.user_index_mode, header) and _accepts(self.user_import_mode, header)
                    if not (allow_issues or allow_time_import or allow_users):
                        return await respond(403)
                    mode = self.user_index_mode if allow_users else self.issue_mode if allow_issues else self.time_entry_mode
                elif query_form:
                    if not (_accepts(self.query_write_mode, header) and _accepts(self.query_mode, header)):
                        return await respond(403)
                    mode = self.issue_mode if _accepts(self.issue_mode, header) else self.time_entry_mode
                elif menu:
                    if menu_watch and not _accepts(self.watcher_mode, header):
                        return await respond(403)
                    mode = self.issue_mode
                elif delete_form:
                    if not _accepts(self.issue_delete_mode, header):
                        return await respond(403)
                    mode = self.issue_mode
                elif bulk:
                    allow_copy = _accepts(self.issue_write_mode, header)
                    allow_edit = _accepts(self.issue_update_mode, header)
                    if not (allow_copy or allow_edit):
                        return await respond(403)
                    mode = self.issue_mode
                elif issue_form:
                    if not _accepts(self.issue_write_mode if creating else self.issue_update_mode, header):
                        return await respond(403)
                    mode = self.issue_mode
                elif editor:
                    if not _accepts(self.wiki_write_mode, header):
                        return await respond(403)
                    mode = self.wiki_mode
                elif download:
                    mode = self.download_mode
                elif journal:
                    mode = self.journal_write_mode
                elif watcher:
                    mode = self.watcher_mode
                elif resource_write:
                    if server and project and method == "DELETE" and not _accepts(self.project_delete_mode, header):
                        return await respond(403)
                    mode = write_mode
                elif project:
                    mode = self.project_mode
                elif issue_view or (linked and reader is read_issues):
                    mode = self.issue_mode
                elif wiki_view or (linked and reader is read_wiki) or (resource and resource["index"] == "wiki/index"):
                    mode = self.wiki_mode
                elif linked and reader is read_news:
                    mode = self.news_mode
                elif linked and reader is read_documents:
                    mode = self.file_mode if linked["index"] == "files" else self.document_mode
                elif linked and reader is self.attachment_reader:
                    mode = self.attachment_mode
                elif linked and reader is read_search:
                    mode = self.search_mode
                elif relation:
                    mode = self.relation_mode
                elif category:
                    mode = self.category_mode
                elif version:
                    mode = self.version_mode
                elif time_entry or time_page:
                    if server and time_page and (method not in ("GET", "HEAD") or time_page["action"]
                                                 or time_page["id"] or time_page["suffix"] == "/new"):
                        if not _accepts(self.time_entry_write_mode, header):
                            return await respond(403)
                    mode = self.time_entry_mode
                elif queries:
                    mode = self.query_mode
                elif membership:
                    mode = self.membership_mode
                elif role:
                    mode = self.role_mode
                elif group:
                    mode = self.group_mode
                elif account or user and user["id"]:
                    mode = self.account_mode
                    if user and user["id"] != "current":
                        allow_other = _accepts(self.profile_mode, header)
                elif user:
                    mode = self.user_index_mode
                elif fields:
                    mode = self.custom_field_mode
                elif path in CATALOG:
                    mode = self.catalog_mode
                if not allow_other and not _accepts(mode, header):
                    return await respond(403)
            try:
                if self.readers.locked():
                    return await respond(503)
                async with self.readers:
                    raw_query = scope.get("query_string", b"")
                    nometa = any(k == b"x-redmine-nometa" for k, _ in headers)
                    language = b",".join(v for k, v in headers if k == b"accept-language")
                    credential = credentials[0] if credentials else None
                    session = None
                    if use_workspace:
                        session = workspace_session(
                            self.host, headers, credential, dashboard_enabled, self.browser_schedules,
                            self.browser_agile_mode, self.browser_issue_files, self.browser_time_mode, self.browser_queries,
                            self.browser_actions, bool(self.browser_projects), use_roadmap, use_files,
                            self.browser_wiki_mode, self.browser_wiki_admin, self.browser_content_files, self.browser_search,
                            user_directory=use_users, imports=self.browser_imports, git_hosts=bool(self.git_pages),
                            factor_admin=factor_admin, repository_fetch=self.repository_fetch,
                            attachment_mode=self.browser_attachment_mode, attachment_edits=self.browser_attachment_edits,
                        )
                    if home:
                        result = await asyncio.to_thread(
                            welcome, self.database, session, path, language,
                            news="news" in self.browser_content, issues=self.browser_issues,
                        )
                        return await respond(*browser_response(result))
                    if wiki_files_form:
                        result = await wiki_files(self.database, self.files, wiki_form, session, method, raw_query,
                                                  headers, length, language, receive, self.uploads)
                        if result is None:
                            return
                        return await respond(*browser_response(result, workspace=session))
                    if browser_upload or wiki_stream:
                        if self.uploads.locked():
                            return await respond(503)
                        async with self.uploads:
                            handler = wiki_upload if wiki_stream else issue_upload
                            result = await handler(self.database, self.files, wiki_stream or browser_upload, session,
                                                   raw_query, headers, length, language, receive)
                        if result is None:
                            return
                        return await respond(result.status, result.body, result.response_headers("json"))
                    if browser_wiki:
                        result = await asyncio.to_thread(
                            browser_wiki_request, self.database, session, browser_wiki, method, raw_query, headers,
                            bytes(payload), language, self.thumbnails, self.browser_issues, wiki_edits,
                            self.files if self.browser_wiki_files else None,
                        )
                        return await respond(*result)
                    if autocomplete:
                        result = await asyncio.to_thread(suggestions, self.database, session, autocomplete, raw_query)
                        return await respond(*browser_response(result))
                    if search_page:
                        result = await asyncio.to_thread(
                            browser_search_page, self.database, session, search_page, raw_query, language,
                            issues=self.browser_issues, content=local_content, registry=self.registry if use_repository else None,
                        )
                        return await respond(*browser_response(result))
                    if delegated:
                        result = await asyncio.to_thread(
                            delegated_watchers, self.database, session, self.watcher_modes, path,
                            method, raw_query, headers, bytes(payload),
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if subscription:
                        result = await asyncio.to_thread(
                            subscription_request, self.database, session, self.subscription_types,
                            method, raw_query, headers, bytes(payload),
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if content_reaction:
                        result = await asyncio.to_thread(
                            reaction_request, self.database, session, content_reaction, method, raw_query, headers, bytes(payload),
                        )
                        return await respond(*browser_response(result))
                    if browser_content:
                        writable = browser_content.startswith("edit")
                        can_upload = browser_content == "edit+files"
                        common = dict(writable=writable, storage=self.files if can_upload else None,
                                      downloads=browser_content.endswith("+files"), wiki=use_wiki,
                                      issues=self.browser_issues, thumbnails=self.thumbnails, session=session,
                                      reaction_mode=self.browser_content_reaction_mode)
                        options = ForumOptions(**common) if forum else ContentOptions(comments=writable, upload=can_upload, **common)
                        handler = forums if forum else content_page
                        result = await handler(self.database, None, forum or content, method, raw_query, language,
                                               headers, self.host, options, receive, length, self.uploads, bytes(payload))
                        if result is None:
                            return
                        return await respond(*browser_response(result, workspace=session))
                    if browser_files:
                        result = await project_files(
                            self.database, None, file_page, method, raw_query, language, headers, self.host,
                            self.files if self.browser_project_file_mode == "edit" else None,
                            True, use_roadmap, receive, length, self.uploads, bytes(payload), session=session,
                        )
                        if result is None:
                            return
                        return await respond(*browser_response(result))
                    if archive:
                        return await asyncio.to_thread(prepare_archive, self.database, self.files, download, method, session)
                    if repo_admin:
                        result = await asyncio.to_thread(
                            repository_admin.repository_admin, self.database, repo_admin, method, session, raw_query,
                            headers, bytes(payload), writable=repo_edit, lifecycle=self.repository_lifecycle,
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if git_page:
                        result = await asyncio.to_thread(
                            self.git_pages.handle, self.database, git_page, method, session, raw_query,
                            headers, bytes(payload), self.browser_attempts,
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if attachment_form:
                        result = await asyncio.to_thread(
                            attachment_page, self.database, self.files, attachment_form, method, session,
                            raw_query, headers, bytes(payload), language,
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if browser_import:
                        result = await asyncio.to_thread(
                            import_page, self.database, wizard, method, None, raw_query, headers, bytes(payload),
                            host=self.host, language=language, session=session, attempts=self.browser_attempts,
                            issues="issues" in session.imports, time="time" in session.imports,
                            users="users" in session.imports, cipher=self.user_import_cipher,
                            relations=self.browser_relation_mode == "edit",
                            versions=self.browser_roadmap_mode == "edit", categories=self.browser_roadmap_mode == "edit",
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if browser_fields:
                        if field_page["project"]:
                            mode = self.browser_project_activity_mode
                            removal = self.browser_project_activity_reset_mode
                        else:
                            mode = self.browser_field_admin_mode
                            removal = self.browser_field_delete_mode
                        result = await asyncio.to_thread(
                            field_admin, self.database, field_page, method, None, raw_query, headers, bytes(payload),
                            host=self.host, language=language, writable=mode == "edit", deletable=removal != "off",
                            session=session, attempts=self.browser_attempts, files=self.files if removal.endswith("+files") else None,
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if browser_workflows:
                        result = await asyncio.to_thread(
                            workflow_admin, self.database, workflow_page, method, None, raw_query, headers, bytes(payload),
                            host=self.host, language=language, writable=self.browser_workflow_mode == "edit",
                            session=session, attempts=self.browser_attempts, roles_enabled=use_roles,
                            catalog_edit=self.browser_workflow_catalog, deletable=self.browser_workflow_delete,
                            apply_progress=self.browser_workflow_ratios,
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if browser_roles:
                        result = await asyncio.to_thread(
                            role_admin, self.database, role_page, method, None, raw_query, headers, bytes(payload),
                            host=self.host, language=language, writable=self.browser_role_admin_mode == "edit",
                            members=use_members, workflows=use_workflows, session=session, attempts=self.browser_attempts,
                            deletable=self.browser_role_delete_mode == "delete",
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if browser_groups:
                        storage = self.files if self.browser_group_delete_mode == "delete+files" else None
                        result = await asyncio.to_thread(
                            group_admin, self.database, group_page, method, None, raw_query, headers, bytes(payload),
                            host=self.host, language=language, writable=self.browser_group_admin_mode == "edit",
                            projects=use_members, grants=self.browser_membership_mode == "edit", files=storage,
                            session=session, attempts=self.browser_attempts, users=use_users,
                            deletable=self.browser_group_delete_mode != "off",
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if site_page:
                        result = await asyncio.to_thread(
                            site_admin, self.database, path, method, raw_query, headers, bytes(payload), session,
                            self.browser_attempts, writable=self.browser_site_admin_mode == "edit", projects=use_management,
                            users=use_users, groups=use_groups, roles=use_roles, workflows=use_workflows, fields=use_fields,
                            authenticator=self.authenticator,
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if browser_users:
                        edit = self.browser_user_admin_mode == "edit"
                        storage = self.files if self.browser_user_delete_mode == "delete+files" else None
                        result = await asyncio.to_thread(
                            user_admin, self.database, user_page, method, None, raw_query, headers, bytes(payload),
                            host=self.host, language=language, status=edit, remove=self.browser_user_delete_mode != "off",
                            imports="users" in session.imports, files=storage, writable=edit,
                            groups=self.browser_group_admin_mode == "edit",
                            directory=use_groups, projects=use_members, grants=self.browser_membership_mode == "edit",
                            emails=self.browser_user_emails, session=session, attempts=self.browser_attempts,
                            issues=self.browser_issues,
                        )
                        return await respond(*browser_response(result, workspace=session))
                    if browser_deletion:
                        storage = self.files if self.browser_project_file_mode == "edit" else None
                        result = await asyncio.to_thread(
                            project_deletion, self.database, None, deletion, method, raw_query, headers, self.host,
                            bytes(payload), True, storage, scope.get("client"), session=session,
                            attempts=self.browser_attempts, admin_index=use_management,
                        )
                        return await respond(*browser_response(result))
                    if browser_settings or browser_members or browser_roadmap:
                        if browser_roadmap:
                            uploads = self.browser_project_file_mode == "edit"
                            options = ReleaseOptions(wiki=use_wiki, issues=self.browser_issues, files=use_files,
                                                     upload=uploads, downloads=use_files, thumbnails=self.thumbnails,
                                                     wiki_downloads=self.browser_wiki_files,
                                                     create_issues="create" in self.browser_writes,
                                                     time_entries=self.browser_time_mode != "off")
                            handler = partial(roadmap_admin, content=options, writable=self.browser_roadmap_mode == "edit",
                                              files=self.files if uploads else None)
                        elif browser_settings:
                            handler = partial(project_settings, members=use_members, roadmap=use_roadmap, activities=use_activities,
                                              writable=self.browser_project_settings_mode == "edit")
                        else:
                            handler = partial(member_admin, writable=self.browser_membership_mode == "edit")
                        result = await asyncio.to_thread(
                            handler, self.database, browser_settings or browser_members or browser_roadmap, method, None,
                            raw_query, headers, bytes(payload), host=self.host, language=language, session=session,
                        )
                        return await respond(*browser_response(result))
                    if browser_project:
                        enabled = {"directory", "overview", "activity", *local_content}
                        if session_issues and can_create:
                            enabled.add("create_issue")
                        enabled.update("create_" + key for key, mode in local_content.items() if mode.startswith("edit"))
                        if use_settings:
                            enabled.add("settings")
                        if use_members:
                            enabled.add("members")
                        if use_roadmap:
                            enabled.add("roadmap")
                        if use_wiki:
                            enabled.add("wiki")
                        if use_files:
                            enabled.add("files")
                        if use_repository_admin:
                            enabled.add("repository_admin")
                        if use_repository:
                            enabled.add("repository")
                        if use_management:
                            enabled.add("management")
                            if self.browser_project_admin_mode == "edit":
                                enabled.add("project_status")
                        if self.browser_project_deletion:
                            enabled.add("deletion")
                        if "create" in self.browser_projects:
                            enabled.add("creation")
                        if "preferences" in self.browser_projects:
                            enabled.add("preferences")
                        if self.browser_issues:
                            enabled.add("issues")
                        if session.time_mode != "off":
                            enabled.add("time_entries")
                        handler = project_directory if directory else dashboard
                        if management:
                            storage = self.files if self.browser_project_file_mode == "edit" else None
                            handler = partial(project_management, files=storage)
                        result = await asyncio.to_thread(
                            handler,
                            self.database, None, browser_project, method, raw_query, language, headers, self.host,
                            bytes(payload), enabled, session=session,
                        )
                        return await respond(*browser_response(result))
                    if browser_route:
                        status, content, extra = await asyncio.to_thread(
                            browser_issue_request, self.database, session, browser_route, raw_query, headers, language,
                            self.browser_agile_mode, self.browser_writes, method, bytes(payload), self.files, self.thumbnails,
                            navigation=self.issue_navigation,
                            repository_enabled=use_repository, gantt_preferences=self.browser_gantt_preferences,
                            relation_mode=self.browser_relation_mode, watcher_mode=self.browser_watcher_mode,
                            journal_edits=self.browser_journals, reaction_mode=self.browser_reaction_mode,
                        )
                        return await respond(status, content, extra)
                    if self_delete:
                        result = await asyncio.to_thread(
                            self_delete_request, self.database, self.host, method, credential, headers, bytes(payload),
                            self.browser_attempts, self.authenticator,
                            self.files if self.browser_self_delete_mode == "delete+files" else None,
                        )
                        return await respond(*result)
                    if registration:
                        result = await asyncio.to_thread(
                            registration_request, self.database, self.host, path, method, credential, headers,
                            bytes(payload), raw_query, language, self.registration_attempts, self.manage_factors,
                        )
                        return await respond(*result)
                    if factor_methods:
                        result = await asyncio.to_thread(
                            pairing_request, self.database, self.host, path, method, credential, headers, bytes(payload),
                            self.browser_attempts, self.authenticator, factor_admin,
                        )
                        return await respond(*result)
                    if browser:
                        status, content, extra = await asyncio.to_thread(
                            browser_request, self.database, self.host, path, method, credential, headers, bytes(payload),
                            language, self.browser_attempts, address_route, personal, self.browser_dashboard_mode,
                            self.browser_issues, self.browser_time_mode != "off", bool(self.browser_projects),
                            use_users, use_groups, use_roles, use_workflows, use_fields,
                            manage_emails=self.browser_user_emails, authenticator=self.authenticator,
                            registration=self.registration_attempts is not None,
                            self_delete=self.browser_self_delete_mode != "off", site_admin=self.browser_site_admin_mode != "off",
                        )
                        return await respond(status, content, extra)
                    storage = self.files if credential and _accepts(self.attachment_write_mode, credential[0]) else None
                    if emails:
                        result = await asyncio.to_thread(
                            email_addresses, self.database, credential, emails, method, raw_query, headers, bytes(payload),
                            self.host, language, _accepts(self.user_index_mode, header) and _accepts(self.user_write_mode, header),
                        )
                        if isinstance(result, WikiDocument):
                            return await respond(result.status, result.content, result.headers())
                        return await respond(result.status, result.body, result.response_headers("html"))
                    if account_edit:
                        fmt = "html" if account_form else account["format"]
                        result = await asyncio.to_thread(
                            personal_account, self.database, credential, fmt, method, raw_query, headers, bytes(payload),
                            self.host, language, not server and _accepts(self.my_page_mode, header), self.email_edits,
                        )
                        if isinstance(result, WikiDocument):
                            return await respond(result.status, result.content, result.headers())
                        return await respond(result.status, result.body, result.response_headers(fmt))
                    if fetch:
                        status, location = await asyncio.to_thread(
                            self.repository_fetch.submit, self.database, session, fetch, raw_query, headers, bytes(payload),
                        )
                        return await respond(status, extra=((b"location", location),) if location else ())
                    if related:
                        result = await asyncio.to_thread(
                            change_repository, self.database, None if session else credential, related, method,
                            raw_query, headers, bytes(payload), self.host, language, self.registry, self.mirror_root,
                            session=session,
                        )
                        if session:
                            return await respond(*browser_response(result, workspace=session))
                        if isinstance(result, WikiDocument):
                            return await respond(result.status, result.content, result.headers())
                        return await respond(result.status, result.body, result.response_headers(related["format"]))
                    if repository:
                        body, extra = await asyncio.to_thread(
                            read_repository, self.database, None if session else credential, repository, raw_query,
                            self.registry, self.mirror_root, True if session else _accepts(self.overview_mode, header),
                            issues=self.browser_issues if session else _accepts(self.issue_mode, header),
                            writable=use_links if session else _accepts(self.repository_write_mode, header),
                            session=session, method=method,
                        )
                        if session:
                            extra.append((b"referrer-policy", b"same-origin"))
                        return await respond(200, body, extra)
                    if file_page or roadmap:
                        file_writes = (self.files is not None and _accepts(self.file_write_mode, header)
                                       and _accepts(self.attachment_write_mode, header))
                    if deletion:
                        result = await asyncio.to_thread(
                            project_deletion, self.database, credential, deletion, method, raw_query, headers, self.host,
                            bytes(payload), _accepts(self.project_write_mode, header),
                            storage, scope.get("client"),
                        )
                    elif management or directory or overview or activity or personal:
                        features = {
                            "management": self.project_admin_mode, "deletion": self.project_delete_mode,
                            "directory": self.directory_mode, "creation": self.project_write_mode,
                            "overview": self.overview_mode, "activity": self.activity_mode,
                            "repository": self.repository_mode,
                            "preferences": self.preference_write_mode, "settings": self.project_mode,
                            "queries": self.query_mode,
                            "issues": self.issue_mode, "wiki": self.wiki_mode, "time_entries": self.time_entry_mode,
                            "news": self.news_mode, "documents": self.document_mode, "messages": self.forum_mode,
                            "files": self.file_mode, "roadmap": self.roadmap_mode,
                        }
                        enabled = {name for name, mode in features.items() if _accepts(mode, header)}
                        if {"management", "creation"} <= enabled:
                            enabled.add("project_status")
                        if management and server:
                            enabled.difference_update(("deletion", "directory", "overview"))
                        if personal and self.account_edits and header == b"x-redmine-api-key":
                            enabled.add("account")
                        result = await asyncio.to_thread(
                            project_management if management else project_directory if directory else
                            my_page if personal else dashboard,
                            self.database, credential, management or directory or overview or activity or personal,
                            method, raw_query, language, headers, self.host, bytes(payload), enabled,
                            **({"files": storage} if management else {}),
                        )
                    elif forum:
                        options = ForumOptions(
                            _accepts(self.forum_write_mode, header),
                            storage,
                            self.files is not None and _accepts(self.download_mode, header),
                            _accepts(self.wiki_mode, header), _accepts(self.issue_mode, header), self.thumbnails,
                        )
                        result = await forums(
                            self.database, credential, forum, method, raw_query, language, headers, self.host,
                            options, receive, length, self.uploads, bytes(payload),
                        )
                    elif content:
                        news = content["module"] == "news"
                        writable = _accepts(self.news_write_mode if news else self.document_write_mode, header)
                        options = ContentOptions(
                            writable, _accepts(self.news_comment_mode, header),
                            storage is not None and (writable if news else _accepts(self.document_attachment_mode, header)),
                            storage, self.files is not None and _accepts(self.download_mode, header),
                            _accepts(self.wiki_mode, header), _accepts(self.issue_mode, header), self.thumbnails,
                        )
                        result = await content_page(
                            self.database, credential, content, method, raw_query, language, headers, self.host,
                            options, receive, length, self.uploads, bytes(payload),
                        )
                    elif file_page:
                        result = await project_files(
                            self.database, credential, file_page, method, raw_query, language, headers, self.host,
                            self.files if file_writes else None,
                            self.files is not None and _accepts(self.download_mode, header),
                            _accepts(self.roadmap_mode, header), receive, length, self.uploads, bytes(payload),
                        )
                    if deletion or management or directory or overview or activity or personal or forum or content or file_page:
                        if result is None:
                            return
                        if isinstance(result, WikiDocument):
                            return await respond(result.status, result.content, result.headers())
                        return await respond(result.status, result.body, result.response_headers("html"))
                    if browser_actions:
                        credential = None
                        allow_copy, allow_edit = can_create, can_update
                        storage = self.files
                    if query_form or bulk or delete_form or menu or time_page or wizard or admin_page:
                        if settings:
                            handler = partial(project_settings, self.database, settings, language=language,
                                              writable=_accepts(self.project_write_mode, header),
                                              roadmap=_accepts(self.roadmap_mode, header),
                                              activities=_accepts(self.field_admin_mode, header),
                                              members=_accepts(self.membership_mode, header))
                        elif roadmap:
                            downloads = self.files is not None and _accepts(self.download_mode, header)
                            content = ReleaseOptions(
                                wiki=_accepts(self.wiki_mode, header), issues=_accepts(self.issue_mode, header),
                                files=_accepts(self.file_mode, header), upload=file_writes,
                                thumbnails=self.thumbnails,
                                downloads=downloads, wiki_downloads=downloads,
                                create_issues=_accepts(self.issue_write_mode, header),
                                time_entries=_accepts(self.time_entry_mode, header),
                            )
                            handler = partial(roadmap_admin, self.database, roadmap, language=language, files=storage,
                                              writable=_accepts(self.roadmap_write_mode, header), content=content)
                        elif field_page:
                            handler = partial(field_admin, self.database, field_page, language=language, files=storage,
                                              writable=_accepts(self.field_admin_write_mode, header))
                        elif workflow_page:
                            handler = partial(workflow_admin, self.database, workflow_page, language=language,
                                              writable=_accepts(self.workflow_write_mode, header))
                        elif role_page:
                            handler = partial(role_admin, self.database, role_page, language=language,
                                              writable=_accepts(self.role_write_mode, header),
                                              workflows=_accepts(self.workflow_mode, header),
                                              members=_accepts(self.membership_mode, header))
                        elif member_page:
                            handler = partial(member_admin, self.database, member_page, language=language,
                                              writable=_accepts(self.membership_write_mode, header))
                        elif group_page:
                            header = credential[0] if credential else b""
                            handler = partial(group_admin, self.database, group_page, language=language, files=storage,
                                              writable=_accepts(self.group_write_mode, header),
                                              projects=_accepts(self.membership_mode, header),
                                              grants=_accepts(self.membership_write_mode, header))
                        elif agile:
                            handler = partial(agile_page, self.database, agile,
                                              writable=_accepts(self.agile_write_mode, header),
                                              editor=_accepts(self.issue_update_mode, header))
                        elif gantt_save:
                            handler = partial(save_gantt, self.database, gantt_save,
                                              queries_enabled=_accepts(self.query_mode, header))
                        elif admin_page:
                            handler = partial(user_admin, self.database, admin_page, language=language,
                                              emails=self.email_edits and header == b"x-redmine-api-key",
                                              status=can_change_status, remove=can_remove_users,
                                              writable=_accepts(self.user_write_mode, header),
                                              directory=_accepts(self.group_mode, header),
                                              projects=_accepts(self.membership_mode, header),
                                              grants=_accepts(self.membership_write_mode, header),
                                              groups=_accepts(self.group_write_mode, header),
                                              imports=_accepts(self.user_import_mode, header),
                                              files=storage)
                        elif wizard:
                            handler = partial(import_page, self.database, wizard, language=language,
                                              issues=allow_issues, time=allow_time_import, users=allow_users,
                                              cipher=self.user_import_cipher,
                                              relations=_accepts(self.relation_write_mode, header),
                                              versions=_accepts(self.version_write_mode, header),
                                              categories=_accepts(self.category_write_mode, header))
                        elif time_page:
                            if browser_time:
                                credential = None
                                storage = self.files if session.time_mode == "edit+files" else None
                                time_writable = session.time_writable
                            else:
                                time_writable = _accepts(self.time_entry_write_mode, header)
                            handler = partial(time_form, self.database, time_page, language=language, files=storage,
                                              writable=time_writable, session=session,
                                              actions_enabled=not server or time_writable,
                                              queries=browser_time or _accepts(self.query_mode, header),
                                              query_writes=session.query_writes if browser_time else
                                              _accepts(self.query_write_mode, header))
                        elif menu:
                            if browser_actions:
                                modes = dict(can_edit=can_update, can_create=can_create, can_log=session.time_writable,
                                             can_delete="delete" in session.issue_actions, can_watch="watch" in session.issue_actions)
                            else:
                                modes = dict(can_edit=_accepts(self.issue_update_mode, header),
                                             can_create=_accepts(self.issue_write_mode, header),
                                             can_delete=_accepts(self.issue_delete_mode, header),
                                             can_watch=_accepts(self.watcher_mode, header),
                                             can_log=_accepts(self.time_entry_write_mode, header))
                            handler = partial(context_menu, self.database, watching=menu_watch, session=session, **modes)
                        elif delete_form:
                            handler = partial(bulk_delete, self.database, files=storage, session=session)
                        elif bulk:
                            handler = partial(bulk_editor, self.database, bulk, language=language,
                                              files=storage if server else None, allow_copy=allow_copy,
                                              allow_edit=allow_edit, session=session)
                        else:
                            if browser_query:
                                credential = None
                                issues, times = self.browser_issues, session.time_mode != "off"
                            else:
                                issues, times = _accepts(self.issue_mode, header), _accepts(self.time_entry_mode, header)
                            handler = partial(query_editor, self.database, query_form,
                                              issues=issues, times=times, session=session,
                                              management=use_management, language=language)
                        if time_upload:
                            result = await submit_time_files(
                                handler, self.database, time_page, credential, raw_query, headers, self.host, storage,
                                time_writable, receive, length, self.uploads, session=session,
                            )
                            if result is None:
                                return
                        else:
                            result = await asyncio.to_thread(
                                handler, method, credential, raw_query, headers, bytes(payload), host=self.host,
                            )
                        if browser_editor:
                            return await respond(*browser_response(result))
                        if isinstance(result, WikiDocument):
                            return await respond(result.status, result.content, result.headers())
                        return await respond(result.status, result.body, result.response_headers("html"))
                    if issue_form:
                        result = await asyncio.to_thread(
                            issue_editor, self.database, issue_form, method, credential, raw_query, headers,
                            bytes(payload), language, host=self.host, thumbnails=self.thumbnails,
                            files=storage,
                            downloads=self.files is not None and _accepts(self.download_mode, header),
                            allow_time=_accepts(self.time_entry_write_mode, header), creating=creating,
                            wiki_enabled=_accepts(self.wiki_mode, header),
                        )
                        if isinstance(result, WikiDocument):
                            return await respond(result.status, result.content, result.headers())
                        return await respond(result.status, result.body, result.response_headers("json"))
                    if editor:
                        result = await asyncio.to_thread(
                            wiki_editor, self.database, editor, method, credential, raw_query, headers, bytes(payload),
                            language, host=self.host, files=storage, thumbnails=self.thumbnails,
                            issue_links=_accepts(self.issue_mode, header),
                            downloads=self.files is not None and _accepts(self.download_mode, header),
                        )
                        if isinstance(result, WikiDocument):
                            return await respond(result.status, result.content, result.headers())
                        if isinstance(result, WikiRedirect):
                            return await respond(302, extra=((b"location", result.location),))
                        return await respond(result.status, result.body, result.response_headers("json"))
                    if download and download.re is PREVIEW_PATH:
                        return await asyncio.to_thread(
                            prepare_preview, self.database, self.files, download, method, credential, headers, self.thumbnails,
                            session=session,
                        )
                    if download:
                        return await asyncio.to_thread(
                            prepare_download, self.database, self.files, download, method, credential, headers, session=session,
                        )
                    if journal:
                        status = await asyncio.to_thread(
                            update_journal, self.database, journal, credential, headers, bytes(payload),
                        )
                        return await respond(status)
                    if watcher:
                        status = await asyncio.to_thread(
                            change_watchers, self.database, watcher, credential, headers, bytes(payload),
                        )
                        return await respond(status)
                    if resource_write:
                        route = (wiki_action or relation or resource or time_entry or time_issue or membership or group
                                 or user or group_users or project or action or linked or binary or document_upload or comment)
                        if binary:
                            if self.uploads.locked():
                                return await respond(503)
                            async with self.uploads:
                                result = await upload(self.database, storage, route, credential, raw_query,
                                                      headers, length, language, receive)
                            if result is None:
                                return
                        elif wiki_action:
                            writer = partial(change_wiki_action, host=self.host, files=storage)
                        elif comment:
                            writer = partial(change_news_comment, host=self.host)
                        elif document_upload:
                            writer = partial(add_document_attachments, files=self.files, host=self.host)
                        elif linked and reader is self.attachment_reader:
                            writer = partial(change_attachment, files=storage)
                        elif linked and reader is read_documents and linked["index"] == "files":
                            writer = partial(create_files, files=self.files)
                        elif linked and reader is read_issues:
                            if method == "DELETE":
                                writer = partial(delete_issue, files=storage)
                            elif linked["id"]:
                                writer = partial(update_issue, files=storage,
                                                 allow_time=_accepts(self.time_entry_write_mode, credential[0]))
                            else:
                                writer = partial(create_issue, files=storage, host=self.host, thumbnails=self.thumbnails)
                        elif linked and reader is read_wiki:
                            writer = partial(change_wiki, host=self.host, files=storage, thumbnails=self.thumbnails)
                        elif linked:
                            writer = partial(change_content, files=storage, news=reader is read_news, host=self.host,
                                             thumbnails=self.thumbnails)
                        elif project or action:
                            writer = partial(change_project, host=self.host, peer=scope.get("client"), files=storage)
                        elif user and method == "DELETE":
                            writer = partial(delete_user, files=storage)
                        elif user:
                            writer = partial(change_user, host=self.host, avatar_server=self.avatar_server,
                                             allow_groups=_accepts(self.group_write_mode, credential[0]))
                        elif group or group_users:
                            writer = partial(change_group, host=self.host, files=storage)
                        elif membership:
                            writer = partial(change_membership, host=self.host)
                        elif time_entry or time_issue:
                            writer = partial(change_time_entry, host=self.host, files=storage)
                        elif relation:
                            writer = partial(change_relation, host=self.host)
                        elif version:
                            writer = partial(change_version, host=self.host, files=storage)
                        else:
                            writer = change_category
                        if not binary:
                            result = await asyncio.to_thread(
                                writer, self.database, route, method, credential, raw_query,
                                headers, bytes(payload), language,
                            )
                        return await respond(result.status, result.body, result.response_headers(route["format"] if result.body else None))
                    if project:
                        query = ProjectQuery.parse(project, raw_query, nometa)
                        extension = query.format_name
                        body = await asyncio.to_thread(read_projects, self.database, query, credential, language)
                    elif fields:
                        extension = fields["format"]
                        body = await asyncio.to_thread(read_custom_fields, self.database, extension, credential, language)
                    elif user and not user["id"] and credentials:
                        extension = user["format"]
                        body = await asyncio.to_thread(
                            read_user_index, self.database, extension, raw_query, nometa, self.avatar_server,
                            credential, language,
                        )
                    elif account or (user and credentials):
                        route = account or user
                        extension = route["format"]
                        body = await asyncio.to_thread(
                            read_account, self.database, route, raw_query, self.avatar_server, credential,
                            allow_self=bool(credential and _accepts(self.account_mode, credential[0])),
                            allow_other=allow_other,
                        )
                    elif queries:
                        extension = queries[1]
                        body = await asyncio.to_thread(read_queries, self.database, extension, raw_query, nometa, credential)
                    elif user:
                        extension = user["format"]
                        body = await asyncio.to_thread(read_user, self.database, user, raw_query, self.avatar_server)
                    elif relation:
                        extension = relation["format"]
                        body = await asyncio.to_thread(read_relations, self.database, relation, raw_query, credential)
                    elif group:
                        extension = group["format"]
                        body = await asyncio.to_thread(read_groups, self.database, group, raw_query, credential)
                    elif role:
                        extension = role["format"]
                        body = await asyncio.to_thread(read_roles, self.database, role, raw_query, credential, language)
                    elif time_entry or membership:
                        route, handler = (time_entry, read_time_entries) if time_entry else (membership, read_memberships)
                        extension = route["format"]
                        body = await asyncio.to_thread(
                            handler, self.database, route, raw_query, nometa, language, credential,
                        )
                    elif linked:
                        extension = linked["format"] or "html"
                        scheme = self.public_scheme or scope.get("scheme", "http")
                        if scheme not in ("http", "https"):
                            return await respond(400)
                        origin = f"{scheme}://{self.host.decode('ascii')}"
                        if credential:
                            if reader is read_issue_list:
                                reader = partial(reader, queries_enabled=_accepts(self.query_mode, header),
                                                 downloads=self.files is not None
                                                 and _accepts(self.download_mode, header),
                                                 bulk_enabled=_accepts(self.issue_update_mode, header),
                                                 delete_enabled=_accepts(self.issue_delete_mode, header),
                                                 query_writes=_accepts(self.query_write_mode, header),
                                                 creation_enabled=_accepts(self.issue_write_mode, header))
                            elif reader is read_calendar:
                                reader = partial(reader, queries_enabled=_accepts(self.query_mode, header),
                                                 roadmap_enabled=_accepts(self.roadmap_mode, header),
                                                 query_writes=_accepts(self.query_write_mode, header))
                            elif reader is read_gantt:
                                reader = partial(reader, queries_enabled=_accepts(self.query_mode, header),
                                                 query_writes=_accepts(self.query_write_mode, header),
                                                 preferences_enabled=_accepts(self.preference_write_mode, header))
                            elif reader is read_issue_view:
                                reader = partial(reader, files=self.files if _accepts(self.download_mode, header) else None,
                                                 repository_enabled=_accepts(self.repository_mode, header),
                                                 wiki_enabled=_accepts(self.wiki_mode, header),
                                                 time_enabled=_accepts(self.time_entry_mode, header),
                                                 time_writable=_accepts(self.time_entry_write_mode, header),
                                                 editor_enabled=_accepts(self.issue_update_mode, header),
                                                 creation_enabled=_accepts(self.issue_write_mode, header))
                            elif reader is read_wiki_view:
                                reader = partial(reader, issue_links=_accepts(self.issue_mode, header),
                                                 editor_enabled=_accepts(self.wiki_write_mode, header),
                                                 files=self.files if _accepts(self.download_mode, header) else None)
                            reader = partial(reader, credential=credential)
                        body = await asyncio.to_thread(
                            reader, self.database, linked, raw_query, nometa, origin, self.thumbnails, language,
                        )
                        if isinstance(body, WikiDocument):
                            return await respond(200, body.content, body.headers())
                        if isinstance(body, WikiRedirect):
                            return await respond(302, extra=((b"location", body.location),))
                    elif resource:
                        extension = resource["format"]
                        body = await asyncio.to_thread(
                            read_resource, self.database, resource, raw_query, nometa, credential, language,
                        )
                    else:
                        root, extension = CATALOG[path]
                        body = await asyncio.to_thread(read_catalog, self.database, root, extension, credential)
            except GitRefused as error:
                return await respond(error.status if fetch or repository else 503)
            except InvalidProjectQuery:
                return await respond(400)
            except ProjectNotFound:
                return await respond(404)
            except ProjectUnavailable:
                return await respond(403)
            except LoginRequired:
                return await respond(401, extra=((b"www-authenticate", b'Basic realm="Redmine API"'),))
            except BrowserRedirect as redirect:
                if (browser_editor or home) and method in ("GET", "HEAD"):
                    return await respond(*browser_response(redirect))
                return await respond(401)
            except InvalidCredential:
                return await respond(401)
            except ApiDisabled:
                return await respond(403)
            except (OSError, sqlite3.Error, ValueError, RuntimeError, OverflowError):
                return await respond(503)
            media = b"text/html" if extension == "html" else b"application/" + extension.encode("ascii")
            if credentials:
                return await respond(200, body, (
                    (b"content-type", media + b"; charset=utf-8"),
                    (b"cache-control", b"private, no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"SAMEORIGIN"),
                ))

        digest = hashlib.sha256(body).hexdigest()[:32].encode("ascii")
        tag = b'"' + digest + b'"'
        cache_headers = ((b"cache-control", CACHE), (b"etag", b"W/" + tag))
        if linked or time_entry or membership or category or (role and role["id"]) or (project and not project["key"]):
            cache_headers += ((b"vary", b"Accept-Language"),)
        if any(
            validator.strip() in (b"*", tag, b"W/" + tag)
            for key, value in headers if key == b"if-none-match" for validator in value.split(b",")
        ):
            return await respond(304, extra=cache_headers)
        await respond(200, body, cache_headers + (
            (b"content-type", media + b"; charset=utf-8"),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"SAMEORIGIN"),
        ))


def create_app() -> PythonCore:
    """Configure the standalone service explicitly, independently of the Rails front."""
    files = os.environ.get("REDMINE_PYTHON_CORE_FILES")
    key = os.environ.get("REDMINE_PYTHON_CORE_USER_IMPORT_KEY_FILE")
    return PythonCore(
        database=configured_database(),
        files=Path(files) if files else None,
        public_host=os.environ["REDMINE_PYTHON_CORE_PUBLIC_HOST"],
        public_scheme=os.environ.get("REDMINE_PYTHON_CORE_PUBLIC_SCHEME"),
        thumbnails=os.environ.get("REDMINE_PYTHON_CORE_THUMBNAILS", "none"),
        avatar_server=os.environ.get("REDMINE_PYTHON_CORE_AVATAR_SERVER", DEFAULT_AVATAR_SERVER),
        account_mode=os.environ.get("REDMINE_PYTHON_CORE_ACCOUNT_MODE", "off"),
        account_write_mode=os.environ.get("REDMINE_PYTHON_CORE_ACCOUNT_WRITE_MODE", "off"),
        account_email_mode=os.environ.get("REDMINE_PYTHON_CORE_ACCOUNT_EMAIL_MODE", "off"),
        browser_twofa_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_TWOFA_MODE", "off"),
        browser_site_admin_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_SITE_ADMIN_MODE", "off"),
        browser_self_delete_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_SELF_DELETE_MODE", "off"),
        browser_registration_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_REGISTRATION_MODE", "off"),
        browser_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_MODE", "off"),
        browser_dashboard_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_DASHBOARD_MODE", "off"),
        browser_field_admin_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_FIELD_ADMIN_MODE", "off"),
        browser_field_delete_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_FIELD_DELETE_MODE", "off"),
        browser_project_activity_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_PROJECT_ACTIVITY_MODE", "off"),
        browser_project_activity_reset_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_PROJECT_ACTIVITY_RESET_MODE", "off"),
        browser_workflow_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_WORKFLOW_MODE", "off"),
        browser_workflow_catalog_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_WORKFLOW_CATALOG_MODE", "off"),
        browser_workflow_delete_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_WORKFLOW_DELETE_MODE", "off"),
        browser_workflow_ratio_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_WORKFLOW_RATIO_MODE", "off"),
        browser_role_admin_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_ROLE_ADMIN_MODE", "off"),
        browser_role_delete_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_ROLE_DELETE_MODE", "off"),
        browser_group_admin_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_GROUP_ADMIN_MODE", "off"),
        browser_group_delete_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_GROUP_DELETE_MODE", "off"),
        browser_issue_import_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_ISSUE_IMPORT_MODE", "off"),
        browser_time_import_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_TIME_IMPORT_MODE", "off"),
        browser_user_import_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_USER_IMPORT_MODE", "off"),
        browser_user_email_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_USER_EMAIL_MODE", "off"),
        browser_user_admin_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_USER_ADMIN_MODE", "off"),
        browser_user_delete_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_USER_DELETE_MODE", "off"),
        browser_search_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_SEARCH_MODE", "off"),
        browser_project_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_PROJECT_MODE", "off"),
        browser_project_delete_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_PROJECT_DELETE_MODE", "off"),
        browser_project_admin_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_PROJECT_ADMIN_MODE", "off"),
        browser_project_settings_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_PROJECT_SETTINGS_MODE", "off"),
        browser_membership_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_MEMBERSHIP_MODE", "off"),
        browser_wiki_admin_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_WIKI_ADMIN_MODE", "off"),
        browser_news_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_NEWS_MODE", "off"),
        browser_document_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_DOCUMENT_MODE", "off"),
        browser_forum_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_FORUM_MODE", "off"),
        browser_wiki_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_WIKI_MODE", "off"),
        browser_roadmap_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_ROADMAP_MODE", "off"),
        browser_project_file_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_PROJECT_FILE_MODE", "off"),
        browser_issue_actions=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_ISSUE_ACTIONS", "off"),
        browser_query_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_QUERY_MODE", "off"),
        browser_time_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_TIME_MODE", "off"),
        browser_issue_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_ISSUE_MODE", "off"),
        browser_journal_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_JOURNAL_MODE", "off"),
        journal_write_mode=os.environ.get("REDMINE_PYTHON_CORE_JOURNAL_WRITE_MODE", "off"),
        browser_content_reaction_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_CONTENT_REACTION_MODE", "off"),
        browser_reaction_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_REACTION_MODE", "off"),
        browser_watcher_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_WATCHER_MODE", "off"),
        browser_relation_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_RELATION_MODE", "off"),
        browser_gantt_preference_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_GANTT_PREFERENCE_MODE", "off"),
        browser_git_host_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_GIT_HOST_MODE", "off"),
        browser_attachment_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_ATTACHMENT_MODE", "off"),
        browser_issue_file_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_ISSUE_FILE_MODE", "off"),
        browser_issue_write_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_ISSUE_WRITE_MODE", "off"),
        browser_agile_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_AGILE_MODE", "off"),
        profile_mode=os.environ.get("REDMINE_PYTHON_CORE_PROFILE_MODE", "off"),
        watcher_mode=os.environ.get("REDMINE_PYTHON_CORE_WATCHER_MODE", "off"),
        project_mode=os.environ.get("REDMINE_PYTHON_CORE_PROJECT_MODE", "off"),
        issue_update_mode=os.environ.get("REDMINE_PYTHON_CORE_ISSUE_UPDATE_MODE", "off"),
        issue_delete_mode=os.environ.get("REDMINE_PYTHON_CORE_ISSUE_DELETE_MODE", "off"),
        issue_write_mode=os.environ.get("REDMINE_PYTHON_CORE_ISSUE_WRITE_MODE", "off"),
        issue_mode=os.environ.get("REDMINE_PYTHON_CORE_ISSUE_MODE", "off"),
        agile_write_mode=os.environ.get("REDMINE_PYTHON_CORE_AGILE_WRITE_MODE", "off"),
        time_entry_mode=os.environ.get("REDMINE_PYTHON_CORE_TIME_ENTRY_MODE", "off"),
        time_entry_write_mode=os.environ.get("REDMINE_PYTHON_CORE_TIME_ENTRY_WRITE_MODE", "off"),
        membership_write_mode=os.environ.get("REDMINE_PYTHON_CORE_MEMBERSHIP_WRITE_MODE", "off"),
        project_write_mode=os.environ.get("REDMINE_PYTHON_CORE_PROJECT_WRITE_MODE", "off"),
        news_write_mode=os.environ.get("REDMINE_PYTHON_CORE_NEWS_WRITE_MODE", "off"),
        news_comment_mode=os.environ.get("REDMINE_PYTHON_CORE_NEWS_COMMENT_MODE", "off"),
        document_write_mode=os.environ.get("REDMINE_PYTHON_CORE_DOCUMENT_WRITE_MODE", "off"),
        document_attachment_mode=os.environ.get("REDMINE_PYTHON_CORE_DOCUMENT_ATTACHMENT_MODE", "off"),
        group_write_mode=os.environ.get("REDMINE_PYTHON_CORE_GROUP_WRITE_MODE", "off"),
        query_mode=os.environ.get("REDMINE_PYTHON_CORE_QUERY_MODE", "off"),
        query_write_mode=os.environ.get("REDMINE_PYTHON_CORE_QUERY_WRITE_MODE", "off"),
        membership_mode=os.environ.get("REDMINE_PYTHON_CORE_MEMBERSHIP_MODE", "off"),
        role_mode=os.environ.get("REDMINE_PYTHON_CORE_ROLE_MODE", "off"),
        roadmap_mode=os.environ.get("REDMINE_PYTHON_CORE_ROADMAP_MODE", "off"),
        roadmap_write_mode=os.environ.get("REDMINE_PYTHON_CORE_ROADMAP_WRITE_MODE", "off"),
        field_admin_mode=os.environ.get("REDMINE_PYTHON_CORE_FIELD_ADMIN_MODE", "off"),
        field_admin_write_mode=os.environ.get("REDMINE_PYTHON_CORE_FIELD_ADMIN_WRITE_MODE", "off"),
        workflow_mode=os.environ.get("REDMINE_PYTHON_CORE_WORKFLOW_MODE", "off"),
        workflow_write_mode=os.environ.get("REDMINE_PYTHON_CORE_WORKFLOW_WRITE_MODE", "off"),
        role_write_mode=os.environ.get("REDMINE_PYTHON_CORE_ROLE_WRITE_MODE", "off"),
        group_mode=os.environ.get("REDMINE_PYTHON_CORE_GROUP_MODE", "off"),
        relation_mode=os.environ.get("REDMINE_PYTHON_CORE_RELATION_MODE", "off"),
        relation_write_mode=os.environ.get("REDMINE_PYTHON_CORE_RELATION_WRITE_MODE", "off"),
        category_mode=os.environ.get("REDMINE_PYTHON_CORE_CATEGORY_MODE", "off"),
        category_write_mode=os.environ.get("REDMINE_PYTHON_CORE_CATEGORY_WRITE_MODE", "off"),
        version_mode=os.environ.get("REDMINE_PYTHON_CORE_VERSION_MODE", "off"),
        version_write_mode=os.environ.get("REDMINE_PYTHON_CORE_VERSION_WRITE_MODE", "off"),
        wiki_write_mode=os.environ.get("REDMINE_PYTHON_CORE_WIKI_WRITE_MODE", "off"),
        wiki_action_mode=os.environ.get("REDMINE_PYTHON_CORE_WIKI_ACTION_MODE", "off"),
        wiki_mode=os.environ.get("REDMINE_PYTHON_CORE_WIKI_MODE", "off"),
        project_delete_mode=os.environ.get("REDMINE_PYTHON_CORE_PROJECT_DELETE_MODE", "off"),
        project_admin_mode=os.environ.get("REDMINE_PYTHON_CORE_PROJECT_ADMIN_MODE", "off"),
        directory_mode=os.environ.get("REDMINE_PYTHON_CORE_DIRECTORY_MODE", "off"),
        repository_delete_mode=os.getenv("REDMINE_PYTHON_CORE_REPOSITORY_DELETE_MODE", "off"),
        repository_git_projects=Path(git) if (git := os.getenv("REDMINE_PYTHON_CORE_REPOSITORY_GIT_PROJECTS")) else None,
        repository_svn_projects=Path(svn) if (svn := os.getenv("REDMINE_PYTHON_CORE_REPOSITORY_SVN_PROJECTS")) else None,
        repository_writer=os.getenv("REDMINE_PYTHON_CORE_REPOSITORY_DB_WRITER"),
        browser_repository_admin_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_REPOSITORY_ADMIN_MODE", "off"),
        browser_repository_mode=os.environ.get("REDMINE_PYTHON_CORE_BROWSER_REPOSITORY_MODE", "off"),
        repository_mode=os.environ.get("REDMINE_PYTHON_CORE_REPOSITORY_MODE", "off"),
        repository_write_mode=os.environ.get("REDMINE_PYTHON_CORE_REPOSITORY_WRITE_MODE", "off"),
        fetch_registry=Path(approved) if (approved := os.getenv("REDMINE_PYTHON_CORE_FETCH_REGISTRY")) else None,
        fetch_locks=Path(locks) if (locks := os.getenv("REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR")) else None,
        fetch_writer=os.getenv("REDMINE_PYTHON_CORE_FETCH_DB_WRITER"),
        registry=Path(registry) if (registry := os.environ.get("REDMINE_GIT_SYNC_REGISTRY")) else None,
        mirror_root=Path(root) if (root := os.environ.get("REDMINE_GIT_SYNC_MIRROR_ROOT")) else None,
        overview_mode=os.environ.get("REDMINE_PYTHON_CORE_OVERVIEW_MODE", "off"),
        activity_mode=os.environ.get("REDMINE_PYTHON_CORE_ACTIVITY_MODE", "off"),
        my_page_mode=os.environ.get("REDMINE_PYTHON_CORE_MY_PAGE_MODE", "off"),
        preference_write_mode=os.environ.get("REDMINE_PYTHON_CORE_PREFERENCE_WRITE_MODE", "off"),
        forum_mode=os.environ.get("REDMINE_PYTHON_CORE_FORUM_MODE", "off"),
        forum_write_mode=os.environ.get("REDMINE_PYTHON_CORE_FORUM_WRITE_MODE", "off"),
        news_mode=os.environ.get("REDMINE_PYTHON_CORE_NEWS_MODE", "off"),
        document_mode=os.environ.get("REDMINE_PYTHON_CORE_DOCUMENT_MODE", "off"),
        file_mode=os.environ.get("REDMINE_PYTHON_CORE_FILE_MODE", "off"),
        file_write_mode=os.environ.get("REDMINE_PYTHON_CORE_FILE_WRITE_MODE", "off"),
        attachment_write_mode=os.environ.get("REDMINE_PYTHON_CORE_ATTACHMENT_WRITE_MODE", "off"),
        download_mode=os.environ.get("REDMINE_PYTHON_CORE_DOWNLOAD_MODE", "off"),
        attachment_mode=os.environ.get("REDMINE_PYTHON_CORE_ATTACHMENT_MODE", "off"),
        search_mode=os.environ.get("REDMINE_PYTHON_CORE_SEARCH_MODE", "off"),
        catalog_mode=os.environ.get("REDMINE_PYTHON_CORE_CATALOG_MODE", "off"),
        user_delete_mode=os.environ.get("REDMINE_PYTHON_CORE_USER_DELETE_MODE", "off"),
        user_bulk_mode=os.environ.get("REDMINE_PYTHON_CORE_USER_BULK_MODE", "off"),
        user_write_mode=os.environ.get("REDMINE_PYTHON_CORE_USER_WRITE_MODE", "off"),
        user_import_mode=os.environ.get("REDMINE_PYTHON_CORE_USER_IMPORT_MODE", "off"),
        user_import_key=Path(key) if key else None,
        user_index_mode=os.environ.get("REDMINE_PYTHON_CORE_USER_INDEX_MODE", "off"),
        custom_field_mode=os.environ.get("REDMINE_PYTHON_CORE_CUSTOM_FIELD_MODE", "off"),
    )
