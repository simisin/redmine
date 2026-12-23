# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the standalone HTTP application with no Rails process."""

import asyncio
import base64
import email
import email.policy
import hashlib
import hmac
import io
import json
import os
import secrets
import smtplib
import socket
import sqlite3
import sys
import tempfile
import unittest
import zipfile
import zlib
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import python_core_content_mail as content_mail
import python_core_file_mail as file_mail
import python_core_issue_mail as issue_mail
import python_core_user_mail as user_mail
import python_core_project_jobs as project_jobs
import python_core_storage as storage
import python_core_webhook_http as webhook_http
import python_core_webhooks as webhooks
import python_core_wiki_mail as wiki_mail
from python_core_wiki_sections import section_hash
from python_core_locale import LOCALES, format_date
from python_core_projects import ProjectUnavailable
from python_core import CATALOG, PythonCore, create_app


SCHEMA = """
CREATE TABLE schema_migrations(version TEXT PRIMARY KEY);
CREATE TABLE settings(name TEXT,value TEXT);
INSERT INTO settings VALUES('login_required','0'),('rest_api_enabled','1');
CREATE TABLE users(id INTEGER PRIMARY KEY,type TEXT,status INTEGER,admin INTEGER);
INSERT INTO users VALUES(6,'AnonymousUser',0,0);
CREATE TABLE queries(id INTEGER PRIMARY KEY, type TEXT, name TEXT, visibility INTEGER, project_id INTEGER,
                     filters TEXT, sort_criteria TEXT, group_by TEXT, user_id INTEGER DEFAULT 23, column_names TEXT);
INSERT INTO queries(id,type,name,visibility,project_id) VALUES
    (1,'IssueQuery','Project & public',2,1),(2,'IssueQuery','Private query',0,NULL),
    (3,'IssueQuery','Private project',2,2),(4,'IssueQuery','Global',2,NULL),
    (5,'IssueQuery','Role only',1,1),(6,'TimeEntryQuery','Time',2,1),
    (7,'IssueQuery','Module disabled',2,3),(8,'IssueQuery','Archived',2,5);
UPDATE queries SET filters='---\ntracker_id:\n  :values:\n  - "2"\n  :operator: "="\n' WHERE id=4;
UPDATE queries SET filters='---\nstatus_id:\n  :operator: o\n  :values:\n  - ""\n' WHERE id=1;
CREATE TABLE issue_statuses(
    id INTEGER PRIMARY KEY,position INTEGER,name TEXT,is_closed INTEGER,description TEXT
);
INSERT INTO issue_statuses VALUES(1,2,'Closed',1,NULL),(2,1,'Open & <new>',0,'新規');
CREATE TABLE trackers(
    id INTEGER PRIMARY KEY,position INTEGER,name TEXT,description TEXT,
    default_status_id INTEGER,fields_bits INTEGER
);
INSERT INTO trackers VALUES(1,1,'Bug',NULL,2,1),(2,2,'Task','',NULL,NULL);
CREATE TABLE enumerations(
    id INTEGER PRIMARY KEY,position INTEGER,type TEXT,project_id INTEGER,
    name TEXT,is_default INTEGER,active INTEGER
);
INSERT INTO enumerations VALUES
    (1,1,'TimeEntryActivity',NULL,'Development',1,1),
    (2,1,'TimeEntryActivity',23,'Project override',0,1),
    (3,2,'TimeEntryActivity',NULL,'Old activity',0,0),
    (4,1,'DocumentCategory',NULL,'Specs',0,1);
CREATE TABLE custom_fields(
    id INTEGER PRIMARY KEY,position INTEGER,type TEXT,name TEXT,visible INTEGER,multiple INTEGER
);
INSERT INTO custom_fields VALUES
    (10,1,'TimeEntryActivityCustomField','Billable',1,0),
    (11,2,'TimeEntryActivityCustomField','Hidden',0,0),
    (12,3,'TimeEntryActivityCustomField','Multi',1,1);
CREATE TABLE custom_values(
    id INTEGER PRIMARY KEY,customized_type TEXT,customized_id INTEGER,custom_field_id INTEGER,value TEXT
);
INSERT INTO custom_values VALUES
    (1,'Enumeration',1,10,'1'),(2,'Enumeration',1,11,'Hidden value'),
    (3,'Enumeration',1,12,'alpha'),(4,'Enumeration',1,12,' '),(5,'Enumeration',1,12,'beta'),
    (6,'Issue',1,10,'Unrelated');
INSERT INTO users VALUES(13,'GroupAnonymous',1,0);
CREATE TABLE roles(id INTEGER PRIMARY KEY,builtin INTEGER,permissions TEXT,settings TEXT);
INSERT INTO roles VALUES(5,2,'---\n- :view_issues\n- :view_time_entries\n',NULL),(8,0,'--- []',NULL);
CREATE TABLE members(id INTEGER PRIMARY KEY,user_id INTEGER,project_id INTEGER);
CREATE TABLE member_roles(member_id INTEGER,role_id INTEGER);
CREATE TABLE projects(
    id INTEGER PRIMARY KEY,identifier TEXT,name TEXT,is_public INTEGER,status INTEGER,
    parent_id INTEGER,lft INTEGER,inherit_members INTEGER DEFAULT 0,homepage TEXT,description TEXT,
    default_version_id INTEGER,default_assigned_to_id INTEGER,
    created_on TEXT DEFAULT '2023-01-01 10:11:12.111',updated_on TEXT DEFAULT '2025-12-31 23:59:59'
);
INSERT INTO projects(id,identifier,name,is_public,status,parent_id,lft) VALUES
    (1,'cookbook','Cookbook',1,1,NULL,1),(2,'private','Internal',0,1,NULL,7),
    (3,'docs','Public docs',1,1,2,8),(4,'closed','Closed',1,5,NULL,10),
    (5,'archive','Archive',1,9,NULL,12),(6,'nested','Child',1,1,1,2);
CREATE TABLE custom_fields_roles(custom_field_id INTEGER,role_id INTEGER);
INSERT INTO custom_fields VALUES(14,1,'ProjectCustomField','Role field',0,0);
INSERT INTO custom_fields_roles VALUES(14,8);
INSERT INTO custom_values VALUES(7,'Project',1,14,'For group only');
CREATE TABLE enabled_modules(id INTEGER PRIMARY KEY,project_id INTEGER,name TEXT);
INSERT INTO enabled_modules VALUES(1,1,'issue_tracking'),(2,1,'time_tracking');
CREATE TABLE projects_trackers(project_id INTEGER,tracker_id INTEGER);
INSERT INTO projects_trackers VALUES(1,1);
CREATE TABLE issue_categories(id INTEGER PRIMARY KEY,project_id INTEGER,name TEXT);
INSERT INTO issue_categories VALUES(1,1,'Feature'),(2,2,'Unrelated');
ALTER TABLE issue_categories ADD COLUMN assigned_to_id INTEGER;
ALTER TABLE users ADD COLUMN firstname TEXT;
ALTER TABLE users ADD COLUMN lastname TEXT;
ALTER TABLE users ADD COLUMN login TEXT;
INSERT INTO users VALUES(21,'User',1,0,'Test','User','test'),(22,'Group',1,0,NULL,'QA & Ops',NULL);
UPDATE issue_categories SET assigned_to_id=21 WHERE id=1;
INSERT INTO enabled_modules VALUES(3,1,'wiki'),(4,2,'issue_tracking');
UPDATE roles SET permissions=permissions || '- :view_wiki_pages\n' WHERE id=5;
CREATE TABLE wikis(id INTEGER PRIMARY KEY,project_id INTEGER,start_page TEXT);
INSERT INTO wikis VALUES(1,1,'abc'),(2,2,'Hidden');
CREATE TABLE wiki_pages(id INTEGER PRIMARY KEY,wiki_id INTEGER,title TEXT,parent_id INTEGER,created_on TEXT);
INSERT INTO wiki_pages VALUES(1,1,'Start & "help"',NULL,'2024-02-03'),(2,1,'abc',1,'2025-03-04'),
    (3,2,'Hidden',NULL,'2022-01-01');
CREATE TABLE wiki_contents(page_id INTEGER,version INTEGER,updated_on TEXT);
INSERT INTO wiki_contents VALUES(1,1,'2025-01-01'),(2,3,'2025-04-01'),(3,1,'2025-02-01');
ALTER TABLE enumerations ADD COLUMN parent_id INTEGER;
UPDATE enumerations SET project_id=1, parent_id=1 WHERE id=2;
ALTER TABLE projects ADD COLUMN rgt INTEGER;
UPDATE projects SET rgt = CASE WHEN id=1 THEN 6 WHEN id=2 THEN 9 ELSE lft+1 END;
CREATE TABLE versions(
    id INTEGER PRIMARY KEY, project_id INTEGER, sharing TEXT, name TEXT,
    description TEXT, status TEXT DEFAULT 'open', effective_date TEXT, wiki_page_title TEXT,
    created_on TEXT DEFAULT '2025-01-01',updated_on TEXT DEFAULT '2025-02-01'
);
INSERT INTO versions(id, project_id, sharing, name) VALUES
    (9,1,'none','Next'),(10,2,'system','Shared'),(11,2,'none','Private'),
    (12,5,'system','Archived'),(13,6,'hierarchy','Child release'),(14,4,'tree','Other tree');
CREATE TABLE issues(id INTEGER PRIMARY KEY,project_id INTEGER,fixed_version_id INTEGER,
                    is_private INTEGER,estimated_hours REAL);
INSERT INTO issues VALUES(1,1,9,0,2.5),(2,1,9,1,30),(3,2,9,0,20),(4,6,9,0,1.5),(5,1,13,0,5);
CREATE TABLE time_entries(issue_id INTEGER,hours REAL);
INSERT INTO time_entries VALUES(1,1.25),(2,0.25),(5,20);
ALTER TABLE time_entries ADD COLUMN project_id INTEGER DEFAULT 1;
ALTER TABLE roles ADD COLUMN time_entries_visibility TEXT DEFAULT 'all';
ALTER TABLE issue_statuses ADD COLUMN default_done_ratio INTEGER;
ALTER TABLE custom_fields ADD COLUMN is_for_all INTEGER DEFAULT 0;
CREATE TABLE custom_fields_trackers(custom_field_id INTEGER,tracker_id INTEGER);
CREATE TABLE custom_fields_projects(custom_field_id INTEGER,project_id INTEGER);
ALTER TABLE issues ADD COLUMN status_id INTEGER DEFAULT 2;
ALTER TABLE issues ADD COLUMN tracker_id INTEGER DEFAULT 1;
ALTER TABLE issues ADD COLUMN priority_id INTEGER DEFAULT 8;
INSERT INTO enumerations VALUES(8,1,'IssuePriority',NULL,'Normal',1,1,NULL);
ALTER TABLE issues ADD COLUMN author_id INTEGER DEFAULT 21;
ALTER TABLE issues ADD COLUMN assigned_to_id INTEGER;
ALTER TABLE issues ADD COLUMN parent_id INTEGER;
ALTER TABLE issues ADD COLUMN category_id INTEGER;
ALTER TABLE issues ADD COLUMN root_id INTEGER;
ALTER TABLE issues ADD COLUMN lft INTEGER DEFAULT 1;
ALTER TABLE issues ADD COLUMN rgt INTEGER DEFAULT 2;
ALTER TABLE issues ADD COLUMN subject TEXT DEFAULT 'Lunch & dinner';
ALTER TABLE issues ADD COLUMN description TEXT;
ALTER TABLE issues ADD COLUMN start_date TEXT;
ALTER TABLE issues ADD COLUMN due_date TEXT;
ALTER TABLE issues ADD COLUMN done_ratio INTEGER DEFAULT 0;
ALTER TABLE issues ADD COLUMN created_on TEXT DEFAULT '2025-01-01';
ALTER TABLE issues ADD COLUMN updated_on TEXT DEFAULT '2025-02-01';
ALTER TABLE issues ADD COLUMN closed_on TEXT;
UPDATE issues SET root_id=id;
UPDATE issues SET tracker_id=2, status_id=1, assigned_to_id=22, category_id=1 WHERE id=5;
UPDATE issue_statuses SET default_done_ratio=100 WHERE id=1;
"""


MEMBERSHIPS = """
ALTER TABLE roles ADD COLUMN name TEXT;
ALTER TABLE roles ADD COLUMN position INTEGER;
ALTER TABLE roles ADD COLUMN assignable INTEGER DEFAULT 1;
ALTER TABLE roles ADD COLUMN issues_visibility TEXT DEFAULT 'default';
ALTER TABLE roles ADD COLUMN users_visibility TEXT DEFAULT 'all';
UPDATE roles SET name='Anonymous', position=1, assignable=0 WHERE id=5;
UPDATE roles SET name='Reviewer & editor', position=2 WHERE id=8;
INSERT INTO roles(id,builtin,permissions,name,position) VALUES
    (9,0,'---\n- :view_issues\n- :edit_issues\n- :view_issues\n','Manager',1);
ALTER TABLE member_roles ADD COLUMN id INTEGER;
ALTER TABLE member_roles ADD COLUMN inherited_from INTEGER;
INSERT INTO users(id,type,status,admin,lastname) VALUES(14,'GroupNonMember',1,0,'GroupNonMember');
UPDATE users SET status=3 WHERE id=21;
INSERT INTO members VALUES(1,21,1),(2,22,1),(3,13,1),(4,14,1),(5,21,2),(6,21,4),(7,21,5);
INSERT INTO member_roles VALUES(1,8,3,1),(1,9,2,NULL),(2,8,1,NULL),(1,8,4,5),(3,9,5,NULL),(4,8,6,NULL),
    (6,999,7,NULL);
"""


USER_PROFILES = """
ALTER TABLE users ADD COLUMN created_on TEXT DEFAULT '2020-01-02 03:04:05.123';
ALTER TABLE users ADD COLUMN updated_on TEXT;
ALTER TABLE users ADD COLUMN last_login_on TEXT;
ALTER TABLE users ADD COLUMN passwd_changed_on TEXT;
UPDATE users SET status=1 WHERE id=21;
INSERT INTO users(id,type,status,admin,firstname,lastname,login) VALUES(23,'User',1,1,'Other','User','other');
INSERT INTO members VALUES(8,23,2);
CREATE TABLE user_preferences(user_id INTEGER,hide_mail INTEGER);
CREATE TABLE email_addresses(user_id INTEGER,is_default INTEGER,address TEXT);
INSERT INTO email_addresses VALUES(21,0,'other@example.test'),(21,1,'Test@example.test');
INSERT INTO custom_fields(id,position,type,name,visible,multiple) VALUES
    (41,1,'UserCustomField','Skills',1,1),(42,2,'UserCustomField','Private',0,0);
INSERT INTO custom_values VALUES(81,'Principal',21,41,'A'),(82,'Principal',21,41,'B'),
    (83,'Principal',21,42,'hidden item'),(84,'User',21,41,'unrelated');
"""


ACCOUNTS = """
ALTER TABLE users ADD COLUMN language TEXT;
ALTER TABLE user_preferences ADD COLUMN others TEXT;
ALTER TABLE users ADD COLUMN must_change_passwd INTEGER DEFAULT 0;
ALTER TABLE users ADD COLUMN auth_source_id INTEGER;
ALTER TABLE users ADD COLUMN twofa_scheme TEXT;
CREATE TABLE oauth_applications(id INTEGER PRIMARY KEY);
CREATE TABLE oauth_access_tokens(application_id INTEGER,resource_owner_id INTEGER,token TEXT,
    scopes TEXT,created_at TEXT,expires_in INTEGER,revoked_at TEXT);
CREATE TABLE tokens(id INTEGER PRIMARY KEY,action TEXT,value TEXT,user_id INTEGER,updated_on TEXT);
INSERT INTO oauth_applications VALUES(1);
INSERT INTO roles(id,builtin,permissions,name,position) VALUES(10,1,'--- []','Non member',4);
INSERT INTO member_roles VALUES(5,8,10,NULL);
CREATE TABLE auth_sources(id INTEGER PRIMARY KEY,name TEXT);
INSERT INTO auth_sources VALUES(1,'Directory');
"""


DOCUMENTS = """
CREATE TABLE documents(id INTEGER PRIMARY KEY,project_id INTEGER,category_id INTEGER,
    title TEXT,description TEXT,created_on TEXT);
INSERT INTO documents VALUES
    (1,1,4,'Notes & samples','Details','2025-03-01'),(2,1,4,'Release','','2025-03-01'),
    (3,2,4,'Private','Hidden','2025-03-02'),(4,4,4,'Closed',NULL,'2025-02-01');
INSERT INTO enabled_modules(project_id,name) VALUES(1,'documents'),(1,'files'),(4,'documents'),(4,'files'),
    (2,'documents'),(2,'files');
UPDATE roles SET permissions=permissions || '- :view_documents\n- :view_files\n' WHERE id=5;
INSERT INTO custom_fields(id,position,type,name,visible,multiple,is_for_all) VALUES
    (70,1,'DocumentCustomField','Topics',1,1,0),
    (71,2,'DocumentCustomField','Internal',0,0,0);
INSERT INTO custom_fields_roles VALUES(71,5);
INSERT INTO custom_values VALUES(20,'Document',1,70,'Planning'),(21,'Document',1,70,'Design'),
    (22,'Document',1,71,'Hidden');
INSERT INTO versions(id,project_id,name,effective_date) VALUES
    (17,1,'Stable','2024-12-01'),(15,1,'Alpha','2024-06-01'),(16,1,'Preview',NULL);
ALTER TABLE attachments ADD COLUMN digest TEXT DEFAULT 'sample';
ALTER TABLE attachments ADD COLUMN downloads INTEGER DEFAULT 0;
INSERT INTO attachments(id,container_type,container_id,filename,filesize,author_id,created_on,downloads) VALUES
    (4,'Document',1,'test 日本.png',55,6,'2025-01-02',2),
    (5,'Project',1,'z.txt',5,21,'2025-02-01',0),(6,'Project',1,'a.txt',10,6,'2025-02-02',5),
    (7,'Version',17,'a.txt',20,21,'2025-02-01',1),(8,'Version',15,'a.txt',30,21,'2025-02-01',2),
    (9,'Version',16,'z.txt',5,21,'2025-02-01',3),(10,'Version',9,'b.txt',15,21,'2025-02-01',4),
    (11,'Version',10,'hidden.zip',100,21,'2025-01-01',0),(12,'Project',2,'private.txt',90,21,'2025-01-01',0),
    (13,'Version',17,'a.txt',70,21,'2025-01-02',6);
"""


NEWS = """
CREATE TABLE news(id INTEGER PRIMARY KEY,project_id INTEGER,author_id INTEGER,title TEXT,
    summary TEXT,description TEXT,created_on TEXT);
INSERT INTO news VALUES
    (1,1,21,'Release & notes',NULL,'Details','2025-01-02'),
    (2,1,6,'Schedule','　','Next week','2025-01-04'),
    (3,2,21,'Private',NULL,'Hidden','2025-01-07'),
    (4,3,21,'Disabled',NULL,'Hidden','2025-01-08'),
    (5,4,99,'Closed','Archive','Done','2025-01-01'),
    (6,5,21,'Archived',NULL,'Hidden','2025-01-09'),
    (7,6,21,'Nested',NULL,'Child','2025-01-05');
INSERT INTO enabled_modules(project_id,name) VALUES(1,'news'),(2,'news'),(4,'news'),(5,'news'),(6,'news');
UPDATE roles SET permissions=permissions || '- :view_news\n' WHERE id=5;
CREATE TABLE comments(id INTEGER PRIMARY KEY,commented_type TEXT,commented_id INTEGER,
    author_id INTEGER,content TEXT,created_on TEXT);
INSERT INTO comments VALUES(1,'News',1,6,'Second','2025-02-02'),(2,'News',1,99,'First & best','2025-02-01'),
    (3,'Other',1,21,'Unrelated','2025-02-03'),(4,'News',3,21,'Private','2025-02-04');
"""


TIME_ENTRIES = """
DROP TABLE time_entries;
CREATE TABLE time_entries(id INTEGER PRIMARY KEY,project_id INTEGER,issue_id INTEGER,
    user_id INTEGER,author_id INTEGER,activity_id INTEGER,hours REAL,comments TEXT,spent_on TEXT,
    created_on TEXT DEFAULT '2025-01-01 10:20:30',updated_on TEXT DEFAULT '2025-01-03 10:20:30');
INSERT INTO enabled_modules(project_id,name) VALUES(6,'time_tracking'),(2,'time_tracking'),
    (4,'time_tracking'),(5,'time_tracking');
INSERT INTO time_entries(id,project_id,issue_id,user_id,author_id,activity_id,hours,comments,spent_on) VALUES
    (1,1,1,21,21,2,1.125,'Test & verify','2025-01-02'),
    (2,1,2,6,21,1,0.25,'Follow up','2025-01-02'),
    (3,6,4,21,6,3,1.5,'Nested','2025-01-03'),
    (4,4,NULL,21,21,3,4.25,'Closed','2025-01-01'),
    (5,2,3,21,21,1,8,'Private','2025-01-04'),
    (6,5,NULL,21,21,1,8,'Archived','2025-01-04');
INSERT INTO custom_fields(id,position,type,name,visible,multiple) VALUES(30,1,'TimeEntryCustomField','Work code',0,0);
INSERT INTO custom_fields_roles VALUES(30,8);
INSERT INTO custom_values VALUES(9,'TimeEntry',1,30,'Task & test');
"""


SAVED_FIELDS = """
ALTER TABLE custom_fields ADD COLUMN field_format TEXT;
ALTER TABLE custom_fields ADD COLUMN is_filter INTEGER;
INSERT INTO custom_fields VALUES(60,1,'IssueCustomField','Platform',1,1,0,'list',1),
    (61,2,'IssueCustomField','Release',1,0,1,'list',1);
INSERT INTO custom_fields_projects VALUES(60,1);
INSERT INTO custom_fields_trackers VALUES(60,1),(61,1),(61,2);
INSERT INTO enabled_modules VALUES(5,6,'issue_tracking');
INSERT INTO issues(id,project_id,is_private,root_id) VALUES(7,1,0,7),(8,1,0,8);
INSERT INTO custom_values VALUES(10,'Issue',1,60,'Linux'),(11,'Issue',1,60,'Mac OS'),
    (12,'Issue',2,60,'Linux'),(13,'Issue',4,60,'Linux'),(14,'Issue',5,60,'Linux'),
    (15,'Issue',7,60,''),(16,'Issue',1,61,'Z'),(17,'Issue',7,61,'A'),(18,'Issue',8,61,'A');
"""


ISSUE_INCLUDES = """
CREATE TABLE issue_relations(id INTEGER PRIMARY KEY, issue_from_id INTEGER, issue_to_id INTEGER,
                             relation_type TEXT, delay INTEGER);
INSERT INTO issue_relations VALUES(1,1,2,'blocks',NULL),(2,3,1,'relates',NULL),(3,5,1,'precedes',2);
CREATE TABLE attachments(id INTEGER PRIMARY KEY, container_type TEXT, container_id INTEGER, filename TEXT,
                         filesize INTEGER, content_type TEXT, description TEXT, author_id INTEGER, created_on TEXT);
INSERT INTO attachments VALUES(1,'Issue',1,'a b#日.png',41,'image/png','A & B',21,'2025-02-02'),
    (2,'Issue',1,'info.pdf',20,'application/pdf',NULL,21,'2025-02-01'),
    (3,'Document',1,'unrelated.txt',10,NULL,NULL,21,'2025-01-01');
CREATE TABLE journals(id INTEGER PRIMARY KEY, journalized_type TEXT, journalized_id INTEGER,
                      user_id INTEGER, notes TEXT, created_on TEXT, updated_on TEXT,
                      updated_by_id INTEGER, private_notes INTEGER);
INSERT INTO journals VALUES(1,'Issue',1,21,'Public','2025-01-02','2025-02-01',21,0),
    (2,'Issue',1,21,'Private note','2025-01-01','2025-01-01',NULL,1),
    (3,'Issue',1,21,'','2025-01-03','2025-01-03',NULL,0),
    (4,'Issue',1,21,'','2025-01-04','2025-01-04',NULL,0);
CREATE TABLE journal_details(id INTEGER PRIMARY KEY, journal_id INTEGER, property TEXT, prop_key TEXT,
                             old_value TEXT, value TEXT);
INSERT INTO journal_details VALUES(1,1,'attr','status_id','1','2'),(2,1,'relation','blocks',NULL,'2'),
    (3,1,'relation','relates','3',NULL),(4,3,'cf','51',NULL,'Restricted change'),
    (5,4,'relation','precedes','5',NULL);
INSERT INTO custom_fields VALUES(51,5,'IssueCustomField','Restricted',0,0,1);
INSERT INTO custom_fields_trackers VALUES(51,1);
CREATE TABLE watchers(id INTEGER PRIMARY KEY, watchable_type TEXT, watchable_id INTEGER, user_id INTEGER);
INSERT INTO watchers VALUES(1,'Issue',1,22),(2,'Message',1,21),(3,'Issue',1,21);
CREATE TABLE repositories(id INTEGER PRIMARY KEY, project_id INTEGER);
CREATE TABLE changesets(id INTEGER PRIMARY KEY, repository_id INTEGER, revision TEXT, user_id INTEGER,
                        comments TEXT, committed_on TEXT);
CREATE TABLE changesets_issues(changeset_id INTEGER, issue_id INTEGER);
CREATE TABLE groups_users(group_id INTEGER, user_id INTEGER);
CREATE TABLE workflows(type TEXT, role_id INTEGER, tracker_id INTEGER, old_status_id INTEGER,
                       new_status_id INTEGER, author INTEGER, assignee INTEGER);
"""


WIKI_CONTENT = """
UPDATE roles SET permissions=permissions || '- :view_wiki_edits\n' WHERE id=5;
ALTER TABLE wiki_contents ADD COLUMN id INTEGER;
ALTER TABLE wiki_contents ADD COLUMN author_id INTEGER;
ALTER TABLE wiki_contents ADD COLUMN text TEXT;
ALTER TABLE wiki_contents ADD COLUMN comments TEXT;
UPDATE wiki_contents SET id=page_id+10, author_id=6, text='Current', comments='New';
CREATE TABLE wiki_content_versions(wiki_content_id INTEGER, page_id INTEGER, version INTEGER,
    data BLOB, compression TEXT, author_id INTEGER, comments TEXT, updated_on TEXT);
INSERT INTO wiki_content_versions VALUES(12,2,3,'Stored','',21,NULL,'2025-03-07'),
    (12,2,2,'Previous',NULL,NULL,'Saved','2025-03-05'),(12,3,1,'Hidden','',21,NULL,'2025-01-01');
UPDATE attachments SET container_type='WikiPage', container_id=2 WHERE id=3;
CREATE TABLE wiki_redirects(wiki_id INTEGER,title TEXT,redirects_to_wiki_id INTEGER,redirects_to TEXT);
INSERT INTO wiki_redirects VALUES(1,'Old',1,'abc'),(1,'Moved',2,'Hidden'),(1,'Chain',1,'Old');
"""


SEARCH = ISSUE_INCLUDES + WIKI_CONTENT + DOCUMENTS + NEWS + """
ALTER TABLE custom_fields ADD COLUMN searchable INTEGER DEFAULT 1;
ALTER TABLE repositories ADD COLUMN identifier TEXT;
ALTER TABLE repositories ADD COLUMN type TEXT;
ALTER TABLE changesets ADD COLUMN scmid TEXT;
INSERT INTO enabled_modules(project_id,name) VALUES(1,'boards'),(1,'repository'),(6,'issue_tracking');
UPDATE roles SET permissions=permissions || '- :view_messages\n- :view_changesets\n' WHERE id=5;
CREATE TABLE boards(id INTEGER PRIMARY KEY,project_id INTEGER,name TEXT);
CREATE TABLE messages(id INTEGER PRIMARY KEY,board_id INTEGER,parent_id INTEGER,
    subject TEXT,content TEXT,created_on TEXT);
INSERT INTO repositories VALUES(1,1,'main','Repository::Git');
INSERT INTO changesets VALUES(1,1,'abcdef1234',21,'First line\r\n\nneedle','2025-06-01','abcdef1234');
INSERT INTO boards VALUES(1,1,'Forum');
INSERT INTO messages VALUES(2,1,1,'Reply','needle','2025-05-01');
UPDATE wiki_contents SET text='needle' WHERE page_id=1;
UPDATE projects SET description='needle' WHERE id=1;
UPDATE issues SET description='needle' WHERE id IN (1,2,3,5);
UPDATE journals SET notes='needle' WHERE id=1;
UPDATE news SET summary='needle' WHERE id=1;
UPDATE documents SET description='needle' WHERE id=1;
"""


@unittest.skipUnless(os.name == "posix", "The standalone delivery worker requires POSIX")
class WebhookDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.origin = "https://test.example"
        self.policy = webhook_http.Policy([self.origin], [], ["192.0.2.0/24"])
        self.answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
                        for ip in ("192.0.2.1", "192.0.2.2")]

    def test_news_webhook_http_post_and_signature(self):
        payload = b'{"type":"news.created"}'
        secret = secrets.token_hex(20)
        sender, receiver = socket.socketpair()
        with sender, receiver, patch.object(socket, "getaddrinfo", return_value=self.answers), \
                patch.object(webhook_http, "_connect", side_effect=[OSError(), sender]) as connect:
            receiver.settimeout(2)
            receiver.sendall(b"HTTP/1.1 204 No Content\r\n\r\n")
            status = webhook_http.post(self.origin + "/send?q=1", secret, payload, self.policy)
            self.assertEqual("sent", status)
            self.assertEqual(2, connect.call_count)
            self.assertEqual(("192.0.2.2", 443), connect.call_args.args[-1])
            with receiver.makefile("rb") as request:
                head, body = request.read().split(b"\r\n\r\n")
            self.assertTrue(head.startswith(b"POST /send?q=1 HTTP/1.1\r\n"))
            self.assertIn(b"Content-Type: application/json", head)
            self.assertIn(b"User-Agent: Redmine", head)
            self.assertIn(b"Host: test.example", head.split(b"\r\n"))
            self.assertEqual(payload, body)
            signature = hmac.digest(secret.encode(), body, "sha256").hex().encode()
            self.assertIn(b"X-Redmine-Signature-256: sha256=" + signature, head)

    def test_news_webhook_http_policy_requires_every_answer(self):
        with patch.object(webhook_http, "_connect") as connect:
            for policy in (webhook_http.Policy([self.origin], [], []),
                           webhook_http.Policy([self.origin], ["*.example"], ["192.0.2.0/24"]),
                           webhook_http.Policy([self.origin], ["192.0.2.2"], ["192.0.2.0/24"])):
                with patch.object(socket, "getaddrinfo", return_value=self.answers):
                    self.assertEqual("failed", webhook_http.post(self.origin, None, b"{}", policy))
            answers = self.answers + [(socket.AF_INET6, 1, 6, "", ("::ffff:127.0.0.1", 443, 0, 0))]
            with patch.object(socket, "getaddrinfo", return_value=answers):
                self.assertEqual("failed", webhook_http.post(self.origin, None, b"{}", self.policy))
            connect.assert_not_called()
        with self.assertRaises(ValueError):
            webhook_http.Policy(["https://test.example:25"], [], [])

    def test_news_webhook_http_limits_attempts_and_pins_tls(self):
        answers = [(socket.AF_INET, 1, 6, "", (f"192.0.2.{i}", 443)) for i in range(1, 7)]
        with patch.object(socket, "getaddrinfo", return_value=answers), \
                patch.object(webhook_http, "_connect", side_effect=OSError()) as connect:
            self.assertEqual("failed", webhook_http.post(self.origin, None, b"{}", self.policy))
            self.assertEqual(4, connect.call_count)
        with patch.object(socket, "socket") as dial, patch.object(webhook_http.ssl, "create_default_context") as tls:
            origin = ("https", "test.example", 443)
            stream = webhook_http._connect(origin, socket.AF_INET, answers[0][-1])
            dial.return_value.connect.assert_called_once_with(("192.0.2.1", 443))
            tls.return_value.wrap_socket.assert_called_once_with(dial.return_value, server_hostname="test.example")
            self.assertIs(stream, tls.return_value.wrap_socket.return_value)

    def test_news_webhook_http_deadline(self):
        with patch.object(socket, "getaddrinfo", side_effect=webhook_http.Deadline):
            self.assertEqual("failed", webhook_http.post(self.origin, None, b"{}", self.policy))
        with patch.object(socket, "getaddrinfo", return_value=self.answers), \
                patch.object(webhook_http, "_connect") as connect:
            connect.return_value.sendall.side_effect = webhook_http.Deadline
            self.assertEqual("uncertain", webhook_http.post(self.origin, None, b"{}", self.policy))
            connect.assert_called_once()

    def test_news_webhook_http_never_replays_after_post(self):
        for response, expected in ((b"", "uncertain"), (b"HTTP/1.1 302 Found\r\nLocation: /elsewhere\r\n\r\n", "failed")):
            sender, receiver = socket.socketpair()
            with sender, receiver, patch.object(socket, "getaddrinfo", return_value=self.answers), \
                    patch.object(webhook_http, "_connect", return_value=sender) as connect:
                receiver.sendall(response)
                receiver.shutdown(socket.SHUT_WR)
                self.assertEqual(expected, webhook_http.post(self.origin, "", b"{}", self.policy))
                connect.assert_called_once()


class CoreTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name).resolve() / "redmine.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.app = PythonCore(self.path, "redmine.example")
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://redmine.example"
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_documents_page_fields_and_last_attachment_timestamp(self):
        self.db.executescript(ISSUE_INCLUDES + DOCUMENTS)
        page = (await self.client.get("/projects/cookbook/documents.json?limit=1&page=2")).json()
        self.assertEqual((2, 1, 1), (page["total_count"], page["offset"], page["limit"]))
        item = page["documents"][0]
        self.assertEqual(1, item["id"])
        self.assertEqual({"id": 4, "name": "Specs"}, item["category"])
        self.assertEqual("2025-01-02T00:00:00Z", item["updated_on"])
        self.assertEqual([{"id": 70, "name": "Topics", "multiple": True, "value": ["Planning", "Design"]}],
                         item["custom_fields"])
        self.assertNotIn("attachments", item)
        path = "/documents/1.json?include=attachments"
        result = await self.client.get(path, headers={"Accept-Language": "ja"})
        attachments = result.json()["document"].pop("attachments")
        self.assertEqual([3, 4], [a["id"] for a in attachments])
        self.assertEqual("匿名ユーザー", attachments[1]["author"]["name"])
        self.assertIn("/attachments/download/4/test%20%E6%97%A5%E6%9C%AC.png", attachments[1]["content_url"])
        xml = await self.client.get("/projects/1/documents.xml?nometa=1")
        self.assertEqual({"type": "array"}, ElementTree.fromstring(xml.content).attrib)
        detail = (await self.client.get("/documents/2.json?include=attachments")).json()["document"]
        self.assertEqual(detail["created_on"], detail["updated_on"])
        self.assertEqual([], detail["attachments"])
        self.assertEqual(200, (await self.client.get("/documents/4.xml")).status_code)

    async def test_files_are_sorted_inside_owned_containers_only(self):
        self.db.executescript(ISSUE_INCLUDES + DOCUMENTS)
        for sort, ids in [
            ("", [6, 5, 9, 10, 7, 13, 8]), ("filename:desc", [5, 6, 9, 10, 7, 13, 8]),
            ("size:desc", [6, 5, 9, 10, 13, 7, 8]), ("downloads", [5, 6, 9, 10, 7, 13, 8]),
            ("filename,created_on", [6, 5, 9, 10, 13, 7, 8]),
        ]:
            path = "/projects/1/files.json" + ("?sort=" + sort if sort else "")
            page = (await self.client.get(path)).json()
            self.assertEqual(["files"], list(page))
            files = page["files"]
            self.assertEqual(ids, [f["id"] for f in files], sort)
            self.assertNotIn("version", files[0])
            self.assertEqual({"id": 16, "name": "Preview"}, files[2]["version"])
            self.assertEqual(("sample", 3), (files[2]["digest"], files[2]["downloads"]))
        empty = await self.client.get("/projects/closed/files.xml")
        self.assertEqual([], list(ElementTree.fromstring(empty.content)))
        with self.db:
            self.db.executemany("INSERT INTO attachments(id,container_type,container_id) VALUES(?,'Project',1)",
                                [(n,) for n in range(20, 270)])
        self.assertEqual(503, (await self.client.get("/projects/1/files.xml")).status_code)

    async def test_document_and_file_permissions_are_independent_before_revalidation(self):
        self.db.executescript(ISSUE_INCLUDES + DOCUMENTS)
        paths = ["/projects/1/documents.xml", "/documents/1.json?include=attachments", "/projects/cookbook/files.xml"]
        tags = {}
        for path in paths:
            result = await self.client.get(path)
            self.assertEqual(200, result.status_code)
            self.assertEqual(result.headers, (await self.client.head(path)).headers)
            tags[path] = {"If-None-Match": result.headers["etag"]}
            self.assertEqual(304, (await self.client.get(path, headers=tags[path])).status_code)
        self.db.executescript("""
            INSERT INTO members VALUES(1,13,1);
            INSERT INTO member_roles VALUES(1,8);
            UPDATE roles SET permissions='---\n- :view_files\n' WHERE id=8;
        """)
        for path in paths:
            status = 304 if path.endswith("files.xml") else 401
            self.assertEqual(status, (await self.client.get(path, headers=tags[path])).status_code)
        with self.db:
            self.db.execute("UPDATE roles SET permissions='---\n- :view_documents\n' WHERE id=8")
        for path in paths:
            status = 401 if path.endswith("files.xml") else 304
            self.assertEqual(status, (await self.client.get(path, headers=tags[path])).status_code)
        for path, status in [
            ("/documents/3.xml", 401), ("/projects/private/files.json", 401), ("/documents/999.xml", 404),
            ("/projects/docs/documents.xml", 403), ("/projects/docs/files.json", 403),
            ("/projects/1/files.json?limit=1", 400), ("/projects/1/files.json?sort=bad", 400),
            ("/documents/1.json?include=comments", 400), ("/projects/1/documents.xml?include=attachments", 400),
        ]:
            result = await self.client.get(path)
            self.assertEqual(status, result.status_code, path)
            self.assertEqual(b"", result.content)

    async def test_news_paging_and_exact_project_scope(self):
        self.db.executescript(NEWS)
        page = (await self.client.get("/news.json?limit=2&page=2")).json()
        self.assertEqual((4, 2, 2), (page["total_count"], page["offset"], page["limit"]))
        self.assertEqual([1, 5], [row["id"] for row in page["news"]])
        self.assertIsNone(page["news"][0]["summary"])
        self.assertNotIn("author", page["news"][1])
        for path in ("/projects/cookbook/news.json", "/news.json?project_id=1"):
            result = await self.client.get(path, headers={"X-Redmine-Nometa": "1"})
            self.assertEqual(["news"], list(result.json()))
            self.assertEqual([2, 1], [row["id"] for row in result.json()["news"]])
        xml = ElementTree.fromstring((await self.client.get("/news.xml?nometa=1")).content)
        self.assertEqual({"type": "array"}, xml.attrib)
        self.assertEqual(["7", "2", "1", "5"], [row.findtext("id") for row in xml.findall("news")])

    async def test_news_uses_the_utf8_description_limit_in_both_formats(self):
        self.db.executescript(NEWS)
        value = "文" * 16384
        with self.db:
            self.db.execute("UPDATE news SET description=? WHERE id=1", (value,))
        result = await self.client.get("/news/1.json")
        self.assertEqual(value, result.json()["news"]["description"])
        xml = await self.client.get("/projects/1/news.xml")
        self.assertEqual(value, ElementTree.fromstring(xml.content).findall("news")[1].findtext("description"))
        with self.db:
            self.db.execute("UPDATE news SET description=? WHERE id=1", (value + "X",))
        for path in ("/news/1.xml", "/news.json"):
            rejected = await self.client.get(path)
            self.assertEqual(503, rejected.status_code)
            self.assertEqual(b"", rejected.content)

    async def test_news_comments_and_attachments_belong_to_the_requested_record(self):
        self.db.executescript(NEWS + ISSUE_INCLUDES + """
            INSERT INTO attachments VALUES(4,'News',1,'release 1.txt',42,'text/plain',NULL,6,'2025-02-01');
        """)
        for identifier in (1, 2):
            detail = (await self.client.get(f"/news/{identifier}.json")).json()["news"]
            self.assertNotIn("summary", detail)
            self.assertNotIn("comments", detail)
        path = "/news/1.json?include=comments,attachments"
        headers = {"Accept-Language": "ja"}
        response = await self.client.get(path, headers=headers)
        news = response.json()["news"]
        self.assertEqual([4], [a["id"] for a in news["attachments"]])
        self.assertEqual("https://redmine.example/attachments/download/4/release%201.txt",
                         news["attachments"][0]["content_url"])
        self.assertEqual("匿名ユーザー", news["attachments"][0]["author"]["name"])
        self.assertEqual({"id": 2, "content": "First & best"}, news["comments"][0])
        self.assertEqual("匿名ユーザー", news["comments"][1]["author"]["name"])
        self.assertEqual(2, len(news["comments"]))
        self.assertEqual(response.headers, (await self.client.head(path, headers=headers)).headers)
        self.assertEqual("Accept-Language", response.headers["vary"])
        conditional = {**headers, "If-None-Match": response.headers["etag"]}
        self.assertEqual(304, (await self.client.get(path, headers=conditional)).status_code)
        with self.db:
            self.db.execute("UPDATE comments SET content='Changed' WHERE id=1")
        self.assertEqual(200, (await self.client.get(path, headers=conditional)).status_code)
        with self.db:
            self.db.executemany("INSERT INTO comments VALUES(?,'News',1,21,'Extra','2025-02-05')",
                                [(n,) for n in range(10, 265)])
        self.assertEqual(503, (await self.client.get(path)).status_code)
        self.assertEqual(200, (await self.client.get("/news/1.json")).status_code)

    async def test_news_visibility_is_rechecked_before_counts_and_conditional_reads(self):
        self.db.executescript(NEWS)
        page = await self.client.get("/news.json")
        detail = await self.client.get("/news/1.json?include=comments")
        self.db.executescript("INSERT INTO members VALUES(1,13,1); INSERT INTO member_roles VALUES(1,8);")
        changed = await self.client.get("/news.json", headers={"If-None-Match": page.headers["etag"]})
        self.assertEqual(2, changed.json()["total_count"])
        denied = await self.client.get("/news/1.json?include=comments", headers={"If-None-Match": detail.headers["etag"]})
        self.assertEqual(401, denied.status_code)
        self.assertEqual(b"", denied.content)
        self.assertEqual(401, (await self.client.get("/projects/1/news.xml")).status_code)
        with self.db:
            self.db.execute("UPDATE roles SET permissions='--- []' WHERE id=5")
            self.db.execute("UPDATE roles SET permissions='---\n- :view_news\n' WHERE id=8")
        self.assertEqual(401, (await self.client.get("/news.json")).status_code)
        self.assertEqual(200, (await self.client.get("/projects/1/news.xml")).status_code)
        self.assertEqual(200, (await self.client.get("/news/1.xml")).status_code)

    async def test_news_denials_and_unsupported_parameters(self):
        self.db.executescript(NEWS)
        for path, status in [
            ("/news/3.xml", 401), ("/news/4.json", 403), ("/news/6.json", 403), ("/news/99.xml", 404),
            ("/projects/private/news.xml", 401), ("/projects/missing/news.xml", 401),
            ("/projects/1/news.xml?project_id=2", 400), ("/news.xml?project_id=", 400),
            ("/news/1.json?include=watchers", 400), ("/news.json?include=comments", 400),
            ("/news/1.xml?page=1", 400), ("/news.json?limit=2&limit=3", 400),
        ]:
            result = await self.client.get(path)
            self.assertEqual(status, result.status_code, path)
            self.assertEqual(b"", result.content)
        self.assertEqual(405, (await self.client.post("/news.json")).status_code)
        self.assertEqual(403, (await self.client.get("/news.json", headers={"Cookie": "test=1"})).status_code)

    async def test_time_entry_scope_order_and_filters(self):
        self.db.executescript(TIME_ENTRIES)
        for path, ids in [
            ("/time_entries.json", [3, 1, 2, 4]), ("/time_entries.json?sort=hours:desc", [4, 3, 1, 2]),
            ("/projects/cookbook/time_entries.json", [3, 1, 2]), ("/time_entries.json?project_id=1&subproject_id=!*", [1, 2]),
            ("/time_entries.json?activity_id=1", [1, 2]), ("/time_entries.json?activity_id=!1", [3, 4]),
            ("/time_entries.json?issue_id=!*", [4]), ("/time_entries.json?issue_id=~1", [1]),
            ("/time_entries.json?user_id=6", [2]), ("/time_entries.json?author_id=!21", [3]),
            ("/time_entries.json?hours=1:30", [3]), ("/time_entries.json?comments=~verify", [1]),
            ("/time_entries.json?spent_on=2025-01-02", [1, 2]),
        ]:
            response = await self.client.get(path)
            self.assertEqual(200, response.status_code, path)
            self.assertEqual(ids, [e["id"] for e in response.json()["time_entries"]], path)
            self.assertEqual(len(ids), response.json()["total_count"], path)
        page = (await self.client.get("/time_entries.json?limit=1&page=2")).json()
        self.assertEqual((4, 1, 1), (page["total_count"], page["offset"], page["limit"]))
        self.assertEqual(1, page["time_entries"][0]["id"])
        xml = await self.client.get("/time_entries.xml?nometa=1")
        self.assertNotIn("total_count", ElementTree.fromstring(xml.content).attrib)
        self.assertIn("Test &amp; verify", xml.text)

    async def test_time_entry_access_is_rechecked_for_conditional_requests(self):
        self.db.executescript(TIME_ENTRIES)
        path = "/time_entries/1.json"
        response = await self.client.get(path)
        item = response.json()["time_entry"]
        self.assertEqual(1.13, item["hours"])
        self.assertEqual("Project override", item["activity"]["name"])
        self.assertNotIn("custom_fields", item)
        self.assertEqual(response.headers, (await self.client.head(path)).headers)
        cached = {"If-None-Match": response.headers["etag"]}
        self.assertEqual(304, (await self.client.get(path, headers=cached)).status_code)
        localized = await self.client.get("/time_entries/2.json", headers={"Accept-Language": "ja"})
        self.assertEqual("Accept-Language", localized.headers["vary"])
        self.assertEqual({"id": 2}, localized.json()["time_entry"]["issue"])
        self.assertEqual("匿名ユーザー", localized.json()["time_entry"]["user"]["name"])
        self.db.executescript("""
            INSERT INTO members VALUES(1,13,1);
            INSERT INTO member_roles VALUES(1,8);
            UPDATE roles SET permissions='---\n- :view_time_entries\n' WHERE id=8;
        """)
        changed = await self.client.get(path, headers=cached)
        self.assertEqual("Task & test", changed.json()["time_entry"]["custom_fields"][0]["value"])
        with self.db:
            self.db.execute("UPDATE roles SET time_entries_visibility='own' WHERE id=8")
        self.assertEqual(401, (await self.client.get(path, headers=cached)).status_code)
        page = (await self.client.get("/projects/1/time_entries.json?subproject_id=!*")).json()
        self.assertEqual(0, page["total_count"])
        with self.db:
            self.db.execute("DELETE FROM enabled_modules WHERE name='time_tracking' AND project_id=1")
        self.assertEqual(403, (await self.client.get("/projects/1/time_entries.xml")).status_code)

    async def test_time_permissions_are_independent_of_tracker_rules_and_do_not_combine_roles(self):
        self.db.executescript(TIME_ENTRIES + """
            UPDATE roles SET settings='unsupported tracker format' WHERE id=5;
            INSERT INTO enabled_modules VALUES(9,6,'issue_tracking');
            INSERT INTO members VALUES(1,13,1);
            INSERT INTO member_roles VALUES(1,8),(1,9);
            UPDATE roles SET permissions='---\n- :view_time_entries\n',time_entries_visibility='own' WHERE id=8;
            INSERT INTO roles VALUES(9,0,'---\n- :view_issues\n',NULL,'all');
        """)
        self.assertEqual(200, (await self.client.get("/time_entries/3.json")).status_code)
        self.assertEqual(401, (await self.client.get("/time_entries/1.json")).status_code)
        self.assertEqual(401, (await self.client.get("/time_entries/2.json")).status_code)
        self.assertEqual(503, (await self.client.get("/issues.json")).status_code)
        page = (await self.client.get("/time_entries.json")).json()
        self.assertEqual([3, 4], [item["id"] for item in page["time_entries"]])

    async def test_time_entry_errors_do_not_return_partial_results(self):
        self.db.executescript(TIME_ENTRIES)
        for path, status in [
            ("/time_entries/5.xml", 401), ("/time_entries/6.json", 401), ("/time_entries/999.json", 404),
            ("/time_entries/1.xml?limit=1", 400), ("/time_entries.xml?query_id=6", 404),
            ("/time_entries.json?hours=NaN", 400), ("/time_entries.json?sort=missing", 400),
            ("/time_entries.json?issue_id=1|2", 400), ("/time_entries.json?activity_id=*", 400),
            ("/projects/1/time_entries.json?project_id=2", 400), ("/time_entries.xml?subproject_id=*", 400),
        ]:
            result = await self.client.get(path)
            self.assertEqual(status, result.status_code, path)
            self.assertEqual(b"", result.content)
        with self.db:
            self.db.execute("UPDATE time_entries SET spent_on='invalid' WHERE id=1")
        self.assertEqual(503, (await self.client.get("/time_entries.xml")).status_code)

    async def test_saved_time_entry_scopes_and_revalidation(self):
        self.db.executescript(TIME_ENTRIES)
        path = "/projects/1/time_entries.json?query_id=6"
        filters = "---\nsubproject_id:\n  :operator: '!*'\n  :values: []\nuser_id:\n  :values:\n  - me\n  :operator: '='\n"
        with self.db:
            self.db.execute("UPDATE queries SET filters=? WHERE id=6", (filters,))
        result = await self.client.get(path)
        self.assertEqual([], result.json()["time_entries"])
        cached = {"If-None-Match": result.headers["etag"]}
        with self.db:
            self.db.execute("UPDATE queries SET filters=? WHERE id=6", (filters.replace("  - me", "  - '21'"),))
        changed = await self.client.get(path, headers=cached)
        self.assertEqual([1], [r["id"] for r in changed.json()["time_entries"]])
        for query, status in [
            (path + "&from=2025-01-01", 400), (path + "&user_id=21", 400), (path + "&sort=unknown", 400),
            ("/time_entries.xml?query_id=4", 404), ("/time_entries.json?query_id=6&project_id=nested", 404),
            ("/time_entries.xml?query_id=0", 400), ("/time_entries.json?from=2025-02-30", 400),
        ]:
            self.assertEqual(status, (await self.client.get(query)).status_code, query)
        with self.db:
            self.db.execute("UPDATE queries SET visibility=1 WHERE id=6")
        self.assertEqual(404, (await self.client.get(path, headers=cached)).status_code)
        with self.db:
            self.db.execute("UPDATE queries SET visibility=2 WHERE id=6")
            self.db.execute("UPDATE roles SET permissions='--- []' WHERE id=5")
        self.assertEqual(401, (await self.client.get(path, headers=cached)).status_code)

    async def test_saved_time_entry_order_filters_and_unsupported_queries(self):
        self.db.executescript(TIME_ENTRIES)
        path = "/time_entries.json?query_id=6"
        filters = "---\nproject_id:\n  :operator: '!'\n  :values:\n  - '4'\nhours:\n  :operator: '>='\n  :values:\n  - '0:15'\n"
        with self.db:
            self.db.execute("UPDATE queries SET project_id=NULL,filters=?,group_by='activity',sort_criteria=? WHERE id=6",
                            (filters, "---\n- - hours\n  - asc\n"))
        page = (await self.client.get(path + "&limit=1&offset=1")).json()
        self.assertEqual((3, 1), (page["total_count"], page["time_entries"][0]["id"]))
        ordered = (await self.client.get(path + "&sort=hours:desc,activity:desc")).json()
        self.assertEqual([3, 1, 2], [r["id"] for r in ordered["time_entries"]])
        for invalid in ("---\nuser_id:\n  :operator: '='\n  :values: []\n", filters + filters,
                        "---\ncomments:\n  :operator: '!*'\n  :values: []\n",
                        "---\nspent_on:\n  :operator: t\n  :values: []\n",
                        "---\nspent_on:\n  :operator: '*'\n  :values:\n",
                        filters.replace("hours:", "unknown:"), filters.replace("0:15", "invalid")):
            with self.db:
                self.db.execute("UPDATE queries SET filters=? WHERE id=6", (invalid,))
            self.assertEqual(503, (await self.client.get(path)).status_code)
        with self.db:
            self.db.execute("UPDATE queries SET filters=?,group_by='unknown' WHERE id=6", (filters,))
        self.assertEqual(503, (await self.client.get(path)).status_code)

    async def test_every_catalog_is_read_only_and_supports_head_and_revalidation(self):
        before = self.path.read_bytes()
        for path in CATALOG:
            with self.subTest(path=path):
                result = await self.client.get(path)
                self.assertEqual(200, result.status_code)
                if path.endswith(".xml"):
                    self.assertEqual(CATALOG[path][0], ElementTree.fromstring(result.content).tag)
                else:
                    self.assertEqual([CATALOG[path][0]], list(result.json()))
                tag = 'W/"' + hashlib.sha256(result.content).hexdigest()[:32] + '"'
                self.assertEqual(tag, result.headers["etag"])
                head = await self.client.head(path)
                self.assertEqual(result.headers, head.headers)
                self.assertEqual(b"", head.content)
                cached = await self.client.get(path, headers={"If-None-Match": tag})
                self.assertEqual(304, cached.status_code)
                self.assertNotIn("content-length", cached.headers)
                self.assertEqual(b"", cached.content)
        self.assertEqual(before, self.path.read_bytes())

    async def test_order_linked_status_field_mask_and_live_updates(self):
        response = await self.client.get("/trackers.json")
        first, second = response.json()["trackers"]
        self.assertEqual({"id": 2, "name": "Open & <new>"}, first["default_status"])
        self.assertNotIn("assigned_to_id", first["enabled_standard_fields"])
        self.assertNotIn("default_status", second)
        self.assertIn(b"Open \\u0026 \\u003cnew\\u003e", response.content)
        statuses = (await self.client.get("/issue_statuses.json")).json()["issue_statuses"]
        self.assertEqual([2, 1], [status["id"] for status in statuses])
        with self.db:
            self.db.execute("UPDATE issue_statuses SET name='Updated' WHERE id=2")
        updated = await self.client.get("/trackers.json", headers={"If-None-Match": response.headers["etag"]})
        self.assertEqual(200, updated.status_code)
        self.assertEqual("Updated", updated.json()["trackers"][0]["default_status"]["name"])

    async def test_only_shared_enumerations_and_visible_values_are_returned(self):
        for fmt in ("json", "xml"):
            response = await self.client.get("/enumerations/time_entry_activities." + fmt)
            self.assertNotIn("Project override", response.text)
            self.assertNotIn("Hidden", response.text)
            self.assertNotIn("Unrelated", response.text)
        active, inactive = (await self.client.get(
            "/enumerations/time_entry_activities.json"
        )).json()["time_entry_activities"]
        self.assertFalse(inactive["active"])
        self.assertEqual("1", active["custom_fields"][0]["value"])
        self.assertEqual(["alpha", "beta"], active["custom_fields"][1]["value"])
        self.assertIsNone(inactive["custom_fields"][0]["value"])
        self.assertEqual([], inactive["custom_fields"][1]["value"])

    async def test_changed_policy_precedes_conditional_requests(self):
        reference = sqlite3.connect(":memory:")
        self.addCleanup(reference.close)
        self.db.backup(reference)
        for sql, status in [
            ("UPDATE settings SET value='1' WHERE name='login_required'", 401),
            ("UPDATE settings SET value='0' WHERE name='rest_api_enabled'", 403),
            ("DELETE FROM settings", 403),
            ("INSERT INTO settings VALUES('login_required', '0')", 403),
            ("INSERT INTO users(id,type,status,admin) VALUES(8,'AnonymousUser',0,0)", 503),
            ("INSERT INTO schema_migrations VALUES('01-example')", 503),
            ("INSERT INTO settings VALUES('plugin_example','1')", 503),
            ("UPDATE issue_statuses SET position=1", 503),
            ("UPDATE issue_statuses SET name=NULL", 503),
        ]:
            with self.subTest(sql=sql):
                reference.backup(self.db)
                with self.db:
                    self.db.execute(sql)
                response = await self.client.get("/issue_statuses.json", headers={"If-None-Match": "*"})
                self.assertEqual(status, response.status_code)
                self.assertEqual(b"", response.content)
                self.assertNotIn("etag", response.headers)

    async def test_requests_outside_the_native_api(self):
        for path, code in [("/unhandled.json", 404), ("/trackers.json?limit=1", 400)]:
            self.assertEqual(code, (await self.client.get(path)).status_code)
        self.assertEqual(405, (await self.client.post("/trackers.json")).status_code)
        self.assertEqual(400, (await self.client.get("/up", headers={"host": "other.example"})).status_code)
        for name in ("cookie", "authorization", "x-redmine-api-key", "x-redmine-switch-user"):
            response = await self.client.get("/trackers.json", headers={name: "unsupported"})
            self.assertEqual(403, response.status_code)
        with patch("python_catalog.PLUGIN_DIR", self.path.parent):
            self.assertEqual(503, (await self.client.get("/trackers.json")).status_code)

    async def test_health_and_explicit_startup(self):
        with patch.dict(os.environ, {"REDMINE_PYTHON_CORE_SQLITE_DB": str(self.path),
                                    "REDMINE_PYTHON_CORE_PUBLIC_HOST": "redmine.example"}):
            self.assertEqual(self.path, create_app().database)
        self.path.unlink()
        self.assertEqual("up", (await self.client.get("/up.json")).json()["status"])
        self.assertIn(b"green", (await self.client.get("/up")).content)
        self.assertEqual(503, (await self.client.get("/trackers.json")).status_code)
        events = iter(["lifespan.startup", "lifespan.shutdown"])
        sent = []

        async def receive():
            return {"type": next(events)}

        async def send(event):
            sent.append(event["type"])

        await self.app({"type": "lifespan"}, receive, send)
        self.assertEqual(["lifespan.startup.complete", "lifespan.shutdown.complete"], sent)

    def _attachment_storage(self):
        self.db.executescript(ISSUE_INCLUDES + """
            ALTER TABLE attachments ADD COLUMN disk_directory TEXT DEFAULT '2024/05';
            ALTER TABLE attachments ADD COLUMN disk_filename TEXT DEFAULT 'stored.bin';
        """)
        files = self.path.parent / "files"
        directory = files / "2024" / "05"
        directory.mkdir(parents=True)
        (directory / "stored.bin").write_bytes(b"File contents")
        return files

    def _attachment_client(self, files):
        app = PythonCore(self.path, "redmine.example", files=files, thumbnails="images", public_scheme="https")
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://redmine.example")

    async def test_attachment_metadata_requires_the_stored_file_on_each_request(self):
        path = "/attachments/1.json"
        files = self._attachment_storage()
        self.assertEqual(503, (await self.client.get(path)).status_code)
        with self.assertRaises(ValueError):
            PythonCore(self.path, "redmine.example", files=Path("relative"))
        async with self._attachment_client(files) as client:
            response = await client.get(path)
            data = response.json()["attachment"]
            self.assertEqual("https://redmine.example/attachments/download/1/a%20b%23%E6%97%A5.png", data["content_url"])
            self.assertEqual("https://redmine.example/attachments/thumbnail/1", data["thumbnail_url"])
            self.assertNotIn("stored.bin", response.text)
            self.assertNotIn("File contents", response.text)
            self.assertEqual(400, (await client.get(path + "?include=author")).status_code)
            self.assertEqual(405, (await client.delete(path)).status_code)
            self.assertEqual(404, (await client.get("/attachments/999.json")).status_code)
            headers = {"If-None-Match": response.headers["etag"]}
            self.assertEqual(304, (await client.get(path, headers=headers)).status_code)
            with self.db:
                self.db.execute("UPDATE issues SET is_private=1 WHERE id=1")
            self.assertEqual(401, (await client.get(path, headers=headers)).status_code)
            (files / "2024/05/stored.bin").unlink()
            self.assertEqual(404, (await client.get(path, headers=headers)).status_code)

    async def test_attachment_metadata_accepts_flat_storage_and_rejects_invalid_paths(self):
        files = self._attachment_storage()
        path = "/attachments/1.xml"
        (files / "plain").write_bytes(b"Test")
        (files / "link").symlink_to("plain")
        (files / "2024/06").symlink_to(files, target_is_directory=True)
        async with self._attachment_client(files) as client:
            for directory, name, status in [
                (None, "plain", 200), ("", "plain", 200), (None, "link", 404), ("2024/06", "plain", 404),
                (None, "../redmine.sqlite3", 404), ("..", "redmine.sqlite3", 404), ("", "2024", 404),
                ("2024/05", "/plain", 404), ("2024/05", "", 404),
            ]:
                with self.db:
                    self.db.execute("UPDATE attachments SET disk_directory=?,disk_filename=?", (directory, name))
                self.assertEqual(status, (await client.get(path)).status_code, (directory, name))

    async def test_attachment_metadata_checks_container_and_anonymous_ownership(self):
        files = self._attachment_storage()
        self.db.executescript(DOCUMENTS + """
            CREATE TABLE messages(id INTEGER PRIMARY KEY,board_id INTEGER);
            CREATE TABLE boards(id INTEGER PRIMARY KEY,project_id INTEGER);
            INSERT INTO messages VALUES(1,1);
            INSERT INTO boards VALUES(1,1);
            INSERT INTO enabled_modules VALUES(11,1,'boards');
            UPDATE roles SET permissions=permissions || '- :view_messages\n' WHERE id=5;
        """)
        async with self._attachment_client(files) as client:
            for kind, owner, status in [
                ("Issue", 1, 200), ("Issue", 2, 401), ("Message", 1, 200), ("Message", 999, 401),
                ("Project", 1, 200), ("Project", 2, 401), ("Version", 9, 200), ("Version", 10, 401),
                ("Document", 1, 200), ("Document", 3, 401), ("WikiPage", 1, 200), ("WikiPage", 3, 401),
                ("Unknown", 1, 401), (None, None, 401),
            ]:
                with self.db:
                    self.db.execute("UPDATE attachments SET container_type=?,container_id=? WHERE id=1", (kind, owner))
                self.assertEqual(status, (await client.get("/attachments/1.json")).status_code, (kind, owner))
            with self.db:
                self.db.execute("UPDATE attachments SET author_id=6 WHERE id=1")
            result = await client.get("/attachments/1.json", headers={"Accept-Language": "ja"})
            self.assertEqual("匿名ユーザー", result.json()["attachment"]["author"]["name"])
            self.assertEqual("Accept-Language", result.headers["vary"])

    async def test_attachment_metadata_requires_visible_custom_value_and_owner(self):
        files = self._attachment_storage()
        self.db.executescript(TIME_ENTRIES + """
            ALTER TABLE custom_fields ADD COLUMN field_format TEXT DEFAULT 'attachment';
            INSERT INTO custom_values VALUES(10,'Issue',1,51,'1');
            UPDATE attachments SET container_type='CustomValue',container_id=10 WHERE id=1;
        """)
        async with self._attachment_client(files) as client:
            path = "/attachments/1.json"
            self.assertEqual(401, (await client.get(path)).status_code)
            for sql, expected in [
                ("INSERT INTO custom_fields_roles VALUES(51,5)", 200),
                ("UPDATE issues SET is_private=1 WHERE id=1", 401),
                ("UPDATE custom_values SET customized_type='TimeEntry',custom_field_id=30 WHERE id=10", 401),
                ("UPDATE custom_fields SET visible=1 WHERE id=30", 200),
                ("UPDATE roles SET time_entries_visibility='own'", 401),
                ("UPDATE time_entries SET user_id=6 WHERE id=1", 200),
                ("UPDATE custom_values SET customized_type='Project',custom_field_id=14 WHERE id=10", 401),
                ("INSERT INTO custom_fields_roles VALUES(14,5)", 200),
                ("UPDATE custom_values SET value='2' WHERE id=10", 401),
            ]:
                with self.db:
                    self.db.execute(sql)
                self.assertEqual(expected, (await client.get(path)).status_code, sql)

    def _account_credentials(self):
        self.db.executescript(MEMBERSHIPS + USER_PROFILES + ACCOUNTS)
        bearer = secrets.token_urlsafe(32)
        key = secrets.token_hex(20)
        with self.db:
            self.db.execute("INSERT INTO tokens VALUES(1,'api',?,21,NULL)", (key,))
            self.db.execute("INSERT INTO oauth_access_tokens VALUES(1,21,?,'view_issues',datetime('now'),3600,NULL)",
                            (hashlib.sha256(bearer.encode()).hexdigest(),))
        return {"Authorization": "Bearer " + bearer}, {"X-Redmine-API-Key": key}

    def _account_client(self, mode="oauth+api-key", scheme="https", **options):
        app = PythonCore(self.path, "redmine.example", account_mode=mode, **options)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"{scheme}://redmine.example")

    def _field_schema(self):
        self.db.executescript("""
            ALTER TABLE custom_fields ADD COLUMN description TEXT;
            ALTER TABLE custom_fields ADD COLUMN field_format TEXT DEFAULT 'string';
            ALTER TABLE custom_fields ADD COLUMN regexp TEXT;
            ALTER TABLE custom_fields ADD COLUMN min_length INTEGER;
            ALTER TABLE custom_fields ADD COLUMN max_length INTEGER;
            ALTER TABLE custom_fields ADD COLUMN is_required INTEGER;
            ALTER TABLE custom_fields ADD COLUMN is_filter INTEGER;
            ALTER TABLE custom_fields ADD COLUMN searchable INTEGER;
            ALTER TABLE custom_fields ADD COLUMN default_value TEXT;
            ALTER TABLE custom_fields ADD COLUMN format_store TEXT;
            ALTER TABLE custom_fields ADD COLUMN editable INTEGER DEFAULT 1;
            ALTER TABLE custom_fields ADD COLUMN possible_values TEXT;
            CREATE TABLE custom_field_enumerations(id INTEGER,custom_field_id INTEGER,position INTEGER,
                                                    active INTEGER,name TEXT);
        """)

    def _field_definitions(self):
        self._field_schema()
        self.db.executescript("""
            INSERT INTO custom_fields(id,type,name,field_format,visible) VALUES
                (101,'IssueCustomField','List','list',0),
                (102,'TimeEntryCustomField','Offset','date',1),
                (103,'VersionCustomField','Options','enumeration',1),
                (104,'UserCustomField','Enabled','bool',0),
                (105,'IssueCustomField','Releases','version',1),
                (106,'IssueCustomField','Due date','date',1),
                (107,'CustomField','Base','string',1);
            INSERT INTO custom_fields_projects VALUES(101,2),(101,1);
            INSERT INTO custom_fields_trackers VALUES(101,2),(101,1);
            INSERT INTO custom_fields_roles VALUES(101,9),(101,8),(104,8);
            INSERT INTO custom_field_enumerations VALUES(7,103,2,1,'Last'),(8,103,1,1,'First'),(9,103,3,0,'Hidden');
            UPDATE custom_fields SET possible_values='---\n- green\n- ''it''''s''\n- !binary |-\n  Y2Fmw6k=\n'
                WHERE id=101;
            UPDATE custom_fields SET default_value='-2',format_store='---\ndefault_value_mode: date_offset\n'
                WHERE id=102;
            INSERT INTO versions(id,project_id,name,sharing,status,effective_date) VALUES
                (15,1,'Beta','system','open','2027-05-01'), (16,1,'Alpha','system','closed','2027-01-15'),
                (17,1,'Unscheduled','system','open',NULL), (18,4,'First','system','open','2027-04-01');
            INSERT INTO enabled_modules VALUES(10,4,'issue_tracking'),(11,5,'issue_tracking');
        """)

    async def test_authenticated_custom_fields_authorization_and_choices(self):
        oauth, key = self._account_credentials()
        self._field_definitions()
        path = "/custom_fields.json"
        with self.assertRaises(ValueError):
            PythonCore(self.path, "redmine.example", custom_field_mode="enabled")
        async with self._account_client(user_index_mode="oauth+api-key") as client:
            self.assertEqual(404, (await client.get(path, headers=key)).status_code)
        async with self._account_client(custom_field_mode="oauth") as client:
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
        async with self._account_client(mode="off", custom_field_mode="oauth+api-key") as client:
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("UPDATE users SET admin=1, language='ja' WHERE id=21;")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            for headers in (oauth, key):
                response = await client.get(path, headers={**headers, "Accept-Language": "de", "If-None-Match": "*"})
                self.assertEqual(200, response.status_code)
                self.assertEqual("private, no-store", response.headers["cache-control"])
                self.assertNotIn("etag", response.headers)
                fields = {f["id"]: f for f in response.json()["custom_fields"]}
                field = fields[101]
                self.assertFalse(field["visible"])
                self.assertIsNone(field["searchable"])
                self.assertFalse(field["is_required"])
                self.assertEqual(["green", "it's", "café"], [v["value"] for v in field["possible_values"]])
                self.assertEqual([1, 2], [p["id"] for p in field["projects"]])
                self.assertEqual([1, 2], [t["id"] for t in field["trackers"]])
                self.assertEqual([8, 9], [r["id"] for r in field["roles"]])
                self.assertEqual("time_entry", fields[102]["customized_type"])
                self.assertEqual("-2", fields[102]["default_value"])
                self.assertEqual("date_offset", fields[102]["default_value_mode"])
                self.assertEqual([], fields[102]["roles"])
                self.assertEqual([{"value": "8", "label": "First"}, {"value": "7", "label": "Last"}],
                                 fields[103]["possible_values"])
                self.assertNotIn("roles", fields[104])
                self.assertEqual(["はい", "いいえ"], [v["label"] for v in fields[104]["possible_values"]])
                self.assertEqual(["16", "18", "15", "10", "17"], [v["value"] for v in fields[105]["possible_values"]])
                self.assertEqual("fixed_date", fields[106]["default_value_mode"])
                self.assertNotIn("customized_type", fields[107])
            self.db.executescript("UPDATE custom_fields SET format_store='---\nversion_status:\n- open\n' WHERE id=105;")
            response = await client.get("/custom_fields.xml", headers=key)
            xml = ElementTree.fromstring(response.content)
            values = xml.findall("./custom_field[id='105']/possible_values/possible_value/value")
            self.assertEqual(["18", "15", "10", "17"], [v.text for v in values])
            head = await client.head("/custom_fields.xml", headers=oauth)
            self.assertEqual(b"", head.content)
            self.assertEqual(str(len(response.content)), head.headers["content-length"])
            self.assertEqual(400, (await client.get(path + "?limit=1", headers=key)).status_code)
            self.assertEqual(403, (await client.get("/users.xml", headers=key)).status_code)
            self.assertEqual(403, (await client.get(path, headers={**oauth, **key})).status_code)
            self.db.executescript("DELETE FROM tokens; DELETE FROM oauth_access_tokens;")
            for headers in (oauth, key):
                self.assertEqual(401, (await client.get(path, headers=headers)).status_code)

    async def test_custom_fields_preserve_psych_unicode_and_wrapping(self):
        _, key = self._account_credentials()
        self._field_definitions()
        raw = ('---\n- "release \\U0001F642"\n- "\\\\U0001F642"\n'
               '- "first\\Lsecond\\Pthird"\n- "left\n  \\   right"\n')
        with self.db:
            self.db.execute("UPDATE users SET admin=1 WHERE id=21")
            self.db.execute("UPDATE custom_fields SET possible_values=? WHERE id=101", (raw,))
        async with self._account_client(custom_field_mode="oauth+api-key") as client:
            response = await client.get("/custom_fields.json", headers=key)
            field = next(f for f in response.json()["custom_fields"] if f["id"] == 101)
            self.assertEqual(["release \U0001f642", "\\U0001F642", "first\u2028second\u2029third", "left    right"],
                             [v["value"] for v in field["possible_values"]])

    async def test_custom_fields_reject_unsupported_stored_values_without_recording_use(self):
        _, key = self._account_credentials()
        self._field_definitions()
        self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
        async with self._account_client(custom_field_mode="oauth+api-key") as client:
            for raw in ("---\n- *reference\n", "---\n- !binary |\n  ??\n", "---\n- !ruby/object:Test {}\n",
                        "---\n- " + "x" * 4097):
                with self.db:
                    self.db.execute("UPDATE custom_fields SET possible_values=? WHERE id=101", (raw,))
                response = await client.get("/custom_fields.json", headers=key)
                self.assertEqual(503, response.status_code)
                self.assertEqual(b"", response.content)
                self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])

    async def test_authenticated_catalog_policy_and_visibility(self):
        oauth, key = self._account_credentials()
        for name in ("catalog_mode", "user_index_mode"):
            with self.assertRaises(ValueError):
                PythonCore(self.path, "redmine.example", **{name: "enabled"})
        async with self._account_client() as client:
            public = {path: (await client.get(path)).content for path in CATALOG}
            for path in ("/trackers.xml", "/users.json"):
                self.assertEqual(403, (await client.get(path, headers=key)).status_code)
        async with self._account_client(catalog_mode="oauth") as client:
            self.assertEqual(403, (await client.get("/users.json", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get("/trackers.xml", headers=key)).status_code)
        async with self._account_client(catalog_mode="oauth+api-key") as client:
            self.db.executescript("UPDATE settings SET value='1' WHERE name='login_required';")
            for path in CATALOG:
                self.assertEqual(401, (await client.get(path)).status_code)
                for headers in (oauth, key):
                    response = await client.get(path, headers={**headers, "If-None-Match": "*"})
                    self.assertEqual(200, response.status_code, path)
                    self.assertEqual(public[path], response.content)
                    self.assertEqual("private, no-store", response.headers["cache-control"])
                    self.assertNotIn("etag", response.headers)
                    self.assertNotIn(b"Hidden value", response.content)
                    self.assertNotIn(b"Project override", response.content)
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.assertEqual(400, (await client.get("/trackers.json?limit=2", headers=key)).status_code)
            self.db.executescript("UPDATE tokens SET updated_on=NULL;")
            with patch("python_catalog.MAX_BODY", 1):
                self.assertEqual(503, (await client.get("/trackers.json", headers=key)).status_code)
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("DELETE FROM tokens; DELETE FROM oauth_access_tokens;")
            for headers in (key, oauth):
                self.assertEqual(401, (await client.get("/trackers.json", headers=headers)).status_code)
            self.db.executescript("UPDATE settings SET value='0' WHERE name='login_required';")
            self.assertEqual(public["/trackers.json"], (await client.get("/trackers.json", headers=key)).content)
            self.assertEqual(401, (await client.get("/trackers.json", headers=oauth)).status_code)

    async def test_authenticated_user_index_requires_administrator_and_scope(self):
        oauth, key = self._account_credentials()
        self.db.executescript("""
            CREATE TABLE groups_users(group_id INTEGER,user_id INTEGER);
            INSERT INTO groups_users VALUES(22,21);
            UPDATE users SET auth_source_id=1, twofa_scheme='totp' WHERE id=21;
            INSERT INTO users(id,type,status,admin,login) VALUES(24,'User',3,0,'locked');
            INSERT INTO user_preferences(user_id,hide_mail) VALUES(21,1);
        """)
        async with self._account_client(mode="off", user_index_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.get("/users/current.json", headers=key)).status_code)
            self.assertEqual(403, (await client.get("/trackers.json", headers=oauth)).status_code)
            self.assertEqual(401, (await client.get("/users.json")).status_code)
            self.assertEqual(403, (await client.get("/users.xml", headers=key)).status_code)
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            self.assertEqual(403, (await client.get("/users.json", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET resource_owner_id=23,scopes='view_issues';")
            self.assertEqual(403, (await client.get("/users.json", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin'; UPDATE tokens SET user_id=23;")
            for headers in (oauth, key):
                response = await client.get("/users.json?include=auth_source", headers=headers)
                self.assertEqual(200, response.status_code)
                self.assertEqual("private, no-store", response.headers["cache-control"])
                self.assertNotIn("etag", response.headers)
                data = response.json()
                self.assertEqual(2, data["total_count"])
                self.assertEqual([23, 21], [user["id"] for user in data["users"]])
                user = data["users"][1]
                self.assertFalse(user["admin"])
                self.assertEqual("Test@example.test", user["mail"])
                self.assertEqual("totp", user["twofa_scheme"])
                self.assertEqual({"id": 1, "name": "Directory"}, user["auth_source"])
                self.assertEqual(["A", "B"], user["custom_fields"][0]["value"])
                self.assertNotIn(b"hidden item", response.content)
                self.assertNotIn(b"api_key", response.content)
                for query in ("name=other%40example.test", "group_id=22", "admin=0", "sort=login:desc&limit=1"):
                    result = await client.get("/users.xml?" + query, headers=headers)
                    self.assertEqual(["21"], [node.text for node in ElementTree.fromstring(result.content).findall("user/id")])
                result = await client.get("/users.json?status=1%7C3&limit=1&page=1&nometa=1", headers=headers)
                self.assertEqual({"users"}, result.json().keys())
                self.assertEqual(24, result.json()["users"][0]["id"])
            for query in ("status=4", "status=1&status=3", "group_id=-1", "sort=password", "include=groups",
                          "query_id=0", "admin=true", "name=%00"):
                self.assertEqual(400, (await client.get("/users.json?" + query, headers=key)).status_code, query)
            self.db.executescript("UPDATE users SET status=3 WHERE id=23;")
            for headers in (key, oauth):
                self.assertEqual(401, (await client.get("/users.xml", headers=headers)).status_code)

    async def test_authenticated_profiles_separate_numeric_self_and_directory_permissions(self):
        oauth, key = self._account_credentials()
        target = "/users/23.json?include=groups,memberships,auth_source"
        mine = "/users/21.json"
        with self.assertRaises(ValueError):
            self._account_client(profile_mode="on")
        async with self._account_client(mode="oauth", profile_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.get(mine, headers=key)).status_code)
            self.assertEqual(403, (await client.get("/users/current.xml", headers=key)).status_code)
            self.assertEqual(200, (await client.get(mine, headers=oauth)).status_code)
            self.assertEqual(200, (await client.head(target, headers=key)).status_code)
        async with self._account_client(profile_mode="oauth") as client:
            self.assertEqual(403, (await client.get(target, headers=key)).status_code)
            self.assertEqual(200, (await client.get(mine, headers=key)).status_code)
        async with self._account_client("off", profile_mode="oauth+api-key") as client:
            for headers in (oauth, key):
                for path in (mine, "/users/current.json", "/users.json"):
                    self.assertEqual(403, (await client.get(path, headers=headers)).status_code)
                result = await client.get(target, headers={**headers, "If-None-Match": "*"})
                self.assertEqual(200, result.status_code)
                self.assertEqual("private, no-store", result.headers["cache-control"])
                self.assertNotIn("etag", result.headers)
                data = result.json()["user"]
                for name in ("mail", "api_key", "admin", "twofa_scheme", "status", "auth_source", "groups"):
                    self.assertNotIn(name, data)
                self.assertEqual([8] if headers is key else [], [m["id"] for m in data["memberships"]])
            self.db.executescript("""
                UPDATE roles SET users_visibility='members_of_visible_projects' WHERE builtin=0;
                UPDATE oauth_access_tokens SET scopes='view_members';
                UPDATE tokens SET updated_on=NULL;
            """)
            self.assertEqual(404, (await client.get(target, headers=oauth)).status_code)
            self.assertEqual(404, (await client.get("/users/99999.json", headers=key)).status_code)
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project';")
            self.assertEqual([], (await client.get(target, headers=oauth)).json()["user"]["memberships"])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project view_members';")
            self.assertEqual(8, (await client.get(target, headers=oauth)).json()["user"]["memberships"][0]["id"])
            self.db.executescript("UPDATE projects SET status=5 WHERE id=2;")
            self.assertEqual(200, (await client.get(target, headers=key)).status_code)
            self.db.executescript("UPDATE projects SET status=9 WHERE id=2;")
            self.assertEqual(404, (await client.get(target, headers=key)).status_code)
            self.db.executescript("DELETE FROM tokens; DELETE FROM oauth_access_tokens;")
            self.assertEqual(200, (await client.get(target, headers=key)).status_code)
            self.assertEqual(401, (await client.get(target, headers=oauth)).status_code)
            self.db.executescript("UPDATE settings SET value='1' WHERE name='login_required';")
            self.assertEqual(401, (await client.get(target, headers=key)).status_code)

    async def test_authenticated_profiles_admin_metadata_without_subject_keys(self):
        oauth, key = self._account_credentials()
        self.db.executescript("""
            CREATE TABLE groups_users(group_id INTEGER,user_id INTEGER);
            INSERT INTO groups_users VALUES(22,21);
            UPDATE users SET status=3,auth_source_id=1,twofa_scheme='totp' WHERE id=21;
            UPDATE tokens SET user_id=23;
            UPDATE oauth_access_tokens SET resource_owner_id=23;
        """)
        path = "/users/21.{}?include=memberships,groups,auth_source"
        async with self._account_client("off", profile_mode="oauth+api-key") as client:
            self.assertEqual(404, (await client.get(path.format("json"), headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            for headers in (oauth, key):
                result = await client.get(path.format("json"), headers=headers)
                self.assertEqual(200, result.status_code)
                item = result.json()["user"]
                self.assertEqual(3, item["status"])
                self.assertFalse(item["admin"])
                self.assertEqual("Test@example.test", item["mail"])
                self.assertEqual("totp", item["twofa_scheme"])
                self.assertEqual({"id": 1, "name": "Directory"}, item["auth_source"])
                self.assertEqual([{"id": 22, "name": "QA & Ops"}], item["groups"])
                self.assertEqual([1, 5, 6], [m["id"] for m in item["memberships"]])
                self.assertEqual([41], [f["id"] for f in item["custom_fields"]])
                self.assertNotIn("api_key", item)
                xml = await client.get(path.format("xml"), headers=headers)
                self.assertNotIn(b"api_key", xml.content)
                self.assertEqual(200, xml.status_code)
                self.assertEqual(404, (await client.get("/users/22.json", headers=headers)).status_code)
                self.assertEqual(404, (await client.get("/users/9223372036854775808.json", headers=headers)).status_code)
            self.assertEqual(0, self.db.execute("SELECT count(*) FROM tokens WHERE user_id=21").fetchone()[0])
            self.db.executescript("UPDATE tokens SET updated_on=NULL;")
            with patch("python_catalog.MAX_BODY", 1):
                self.assertEqual(503, (await client.get(path.format("xml"), headers=key)).status_code)
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])

    async def test_authenticated_user_query_filters_and_saved_sort(self):
        _, key = self._account_credentials()
        self.db.executescript("""
            ALTER TABLE user_preferences ADD COLUMN time_zone TEXT;
            CREATE TABLE groups_users(group_id INTEGER,user_id INTEGER);
            INSERT INTO groups_users VALUES(22,21);
            UPDATE users SET auth_source_id=1,twofa_scheme='totp' WHERE id=21;
            UPDATE tokens SET user_id=23;
            INSERT INTO users(id,type,status,admin,login,created_on) VALUES(24,'User',3,0,'locked','2010-01-01');
            INSERT INTO queries(id,type,name,visibility,user_id,filters,sort_criteria)
                VALUES(9,'UserQuery','Global',0,21,'---\nadmin:\n  :operator: "="\n  :values:\n  - "0"\n',
                       '---\n- - login\n  - desc\n');
        """)
        async with self._account_client("off", user_index_mode="oauth+api-key") as client:
            for query, expected in (
                ("login=%5Ete", [21]), ("login=!other", [21]), ("lastname=~user", [23, 21]),
                ("firstname=%24est", [21]), ("mail=~other", [21]), ("mail=!*", [23]),
                ("is_member_of_group=!*", [23]), ("is_member_of_group=!22", [23]),
                ("is_member_of_group=*", [21]), ("auth_source_id=1", [21]), ("auth_source_id=!1", [23]),
                ("status=!1", [24]), ("admin=!0", [23]), ("twofa_scheme=totp", [21]),
                ("sort=auth_source.name:desc", [21, 23]), ("sort=mail:desc", [21, 23]),
                ("status=*&created_on=%3C%3D2011-01-01", [24]), ("last_login_on=!*", [23, 21]),
                ("query_id=9", [21, 24]), ("query_id=9&sort=login", [24, 21]),
                ("query_id=9&group_id=22", [21]), ("query_id=9&name=locked", [24]),
            ):
                result = await client.get("/users.json?" + query, headers=key)
                self.assertEqual(200, result.status_code, query)
                self.assertEqual(expected, [r["id"] for r in result.json()["users"]], query)
                self.assertEqual(len(expected), result.json()["total_count"], query)
            for query in ("query_id=2", "query_id=999"):
                self.assertEqual(404, (await client.get("/users.json?" + query, headers=key)).status_code)
            for query in ("query_id=9&status=*", "login=~", "created_on=2026-02-30", "auth_source_id=-1",
                          "is_member_of_group=0", "admin=1%7C0", "sort=mail,mail", "sort=unknown"):
                self.assertEqual(400, (await client.get("/users.xml?" + query, headers=key)).status_code, query)
            self.db.executescript("""
                INSERT INTO settings VALUES('twofa','0');
                INSERT INTO user_preferences(user_id,time_zone) VALUES(23,'Tokyo');
                UPDATE queries SET filters='---\nunsupported:\n  :operator: "="\n  :values:\n  - "1"\n' WHERE id=9;
            """)
            for query in ("twofa_scheme=*", "sort=twofa_scheme", "created_on=t", "query_id=9"):
                self.assertEqual(400, (await client.get("/users.json?" + query, headers=key)).status_code)

    async def test_authenticated_user_query_obeys_forced_week_start(self):
        _, key = self._account_credentials()
        self.db.executescript("""
            ALTER TABLE user_preferences ADD COLUMN time_zone TEXT;
            UPDATE users SET admin=1,language='fr',last_login_on='2026-12-20 12:00:00' WHERE id=21;
            INSERT INTO settings VALUES('default_language','en'),('force_default_language_for_loggedin','0');
        """)
        async with self._account_client(user_index_mode="oauth+api-key") as client:
            with patch("python_core_user_query.datetime") as clock:
                clock.now.return_value.date.return_value = date(2026, 12, 21)
                for forced, expected in (("0", []), ("1", [21])):
                    with self.db:
                        self.db.execute("UPDATE settings SET value=? WHERE name='force_default_language_for_loggedin'",
                                        (forced,))
                    result = await client.get("/users.json?last_login_on=w", headers={**key, "Accept-Language": "fr"})
                    self.assertEqual(200, result.status_code)
                    self.assertEqual(expected, [u["id"] for u in result.json()["users"]])

    def _add_project_content(self):
        self.db.executescript(DOCUMENTS + NEWS + WIKI_CONTENT + """
            UPDATE settings SET value='1' WHERE name='login_required';
            UPDATE users SET language='ja' WHERE id=21;
            UPDATE member_roles SET role_id=9 WHERE member_id=5;
            UPDATE member_roles SET role_id=8 WHERE member_id=6;
            INSERT INTO enabled_modules(project_id,name) VALUES(2,'wiki');
            UPDATE roles SET permissions=permissions || '- :view_wiki_pages\n- :view_wiki_edits\n- :view_news\n- :view_documents\n- :view_files\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='view_wiki_pages view_news view_documents view_files view_issues';
        """)

    async def test_authenticated_wiki_history_redirects_and_private_access(self):
        oauth, key = self._account_credentials()
        self._attachment_storage()
        self._add_project_content()
        current = "/projects/private/wiki.json"
        history = "/projects/1/wiki/abc/3.json?include=attachments"
        moved = "/projects/1/wiki/Moved.xml"
        async with self._account_client("off", wiki_mode="oauth+api-key") as client:
            self.assertEqual(200, (await client.head("/projects/private/wiki/index.xml", headers=oauth)).status_code)
            page = (await client.get(current, headers={**oauth, "Accept-Language": "en"})).json()["wiki_page"]
            self.assertEqual("匿名ユーザー", page["author"]["name"])
            self.assertEqual(403, (await client.get(history, headers=oauth)).status_code)
            self.assertEqual(404, (await client.get(moved, headers=oauth)).status_code)
            redirect = await client.get(moved, headers=key)
            self.assertEqual(302, redirect.status_code)
            self.assertEqual("https://redmine.example/projects/private/wiki/Hidden", redirect.headers["location"])
            self.assertEqual("no-store", redirect.headers["cache-control"])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_wiki_pages view_wiki_edits';")
            revision = (await client.get(history, headers=oauth)).json()["wiki_page"]
            self.assertEqual("Stored", revision["text"])
            self.assertEqual([3], [a["id"] for a in revision["attachments"]])
            self.db.executescript("DELETE FROM member_roles WHERE member_id=5;")
            self.assertEqual(403, (await client.get(current, headers=key)).status_code)
            self.assertEqual(404, (await client.get(moved, headers=key)).status_code)
            self.assertEqual(403, (await client.get("/attachments/3.xml", headers=key)).status_code)

    async def test_authenticated_news_global_permission_and_project_counts(self):
        oauth, key = self._account_credentials()
        self._attachment_storage()
        self._add_project_content()
        async with self._account_client("off", news_mode="oauth+api-key") as client:
            page = (await client.get("/news.json?limit=1", headers=key)).json()
            self.assertEqual((3, 3), (page["total_count"], page["news"][0]["id"]))
            detail = (await client.get("/news/1.json?include=comments", headers=oauth)).json()["news"]
            self.assertEqual("匿名ユーザー", detail["comments"][1]["author"]["name"])
            self.assertEqual(404, (await client.get("/projects/missing/news.xml", headers=key)).status_code)
            self.db.executescript("DELETE FROM member_roles WHERE member_id=5;")
            self.assertEqual(2, (await client.get("/news.json", headers=oauth)).json()["total_count"])
            self.assertEqual(403, (await client.get("/news/3.xml", headers=key)).status_code)
            self.db.executescript("UPDATE roles SET permissions='--- []' WHERE id=9;")
            self.assertEqual(403, (await client.get("/news.json", headers=key)).status_code)
            self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
            self.assertEqual(5, (await client.get("/news.json", headers=key)).json()["total_count"])
            self.assertEqual(403, (await client.get("/news/4.xml", headers=key)).status_code)
            self.assertEqual(403, (await client.get("/news/6.xml", headers=key)).status_code)

    async def test_authenticated_documents_files_and_attachment_modes_are_independent(self):
        oauth, key = self._account_credentials()
        files = self._attachment_storage()
        self._add_project_content()
        doc, listing, attachment = "/documents/3.xml", "/projects/2/files.json", "/attachments/11.json"
        async with self._account_client("off", document_mode="oauth") as client:
            self.assertEqual(200, (await client.get(doc, headers=oauth)).status_code)
            for path in (listing, attachment, "/projects/1/wiki/index.xml", "/news.xml"):
                self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(403, (await client.get(doc, headers=key)).status_code)
        async with self._account_client("off", file_mode="oauth+api-key", attachment_mode="oauth+api-key",
                                        files=files) as client:
            self.assertEqual(403, (await client.get(doc, headers=key)).status_code)
            rows = (await client.get(listing, headers=oauth)).json()["files"]
            self.assertEqual([12, 11], [item["id"] for item in rows])
            self.assertEqual(403, (await client.get(attachment, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project view_files';")
            self.assertEqual(200, (await client.get(attachment, headers=oauth)).status_code)
            self.db.executescript("DELETE FROM member_roles WHERE member_id=5;")
            self.assertEqual(403, (await client.head(attachment, headers=key)).status_code)
            self.assertEqual(403, (await client.get(listing, headers=key)).status_code)
            self.db.executescript("DELETE FROM tokens;")
            self.assertEqual(401, (await client.get(listing, headers=key)).status_code)

    async def test_authenticated_attachment_owner_and_time_field_grants(self):
        files = self._attachment_storage()
        oauth, key = self._account_credentials()
        self._add_account_time_entries()
        self.db.executescript("""
            UPDATE roles SET permissions='---\n- :view_time_entries\n', time_entries_visibility='own' WHERE id=8;
            ALTER TABLE custom_fields ADD COLUMN field_format TEXT DEFAULT 'attachment';
            UPDATE custom_values SET value='1' WHERE id=9;
            UPDATE attachments SET container_type='CustomValue',container_id=9 WHERE id=1;
        """)
        path = "/attachments/1.json"
        async with self._account_client("off", attachment_mode="oauth+api-key", files=files) as client:
            self.assertEqual(200, (await client.get(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE time_entries SET user_id=23 WHERE id=1;")
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.db.executescript("UPDATE time_entries SET user_id=21; DELETE FROM custom_fields_roles;")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
            self.assertEqual(200, (await client.get(path, headers=key)).status_code)
            self.db.executescript("UPDATE attachments SET container_id=NULL,container_type=NULL WHERE id=1;")
            self.assertEqual(200, (await client.head(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE attachments SET author_id=23 WHERE id=1;")
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            (files / "2024" / "05" / "stored.bin").unlink()
            self.assertEqual(404, (await client.get(path, headers=key)).status_code)

    def _membership_write_schema(self):
        self.db.executescript("""
            ALTER TABLE roles ADD COLUMN all_roles_managed INTEGER DEFAULT 1;
            CREATE TABLE roles_managed_roles(role_id INTEGER,managed_role_id INTEGER);
            ALTER TABLE members ADD COLUMN created_on TEXT;
            ALTER TABLE members ADD COLUMN mail_notification INTEGER DEFAULT 0;
            CREATE UNIQUE INDEX principal_project ON members(user_id,project_id);
            ALTER TABLE member_roles RENAME TO previous_grants;
            CREATE TABLE member_roles(id INTEGER PRIMARY KEY,member_id INTEGER,role_id INTEGER,inherited_from INTEGER);
            INSERT INTO member_roles SELECT id,member_id,role_id,inherited_from FROM previous_grants;
            DROP TABLE previous_grants;
            CREATE TABLE IF NOT EXISTS groups_users(group_id INTEGER,user_id INTEGER);
            UPDATE roles SET permissions=permissions || '- :manage_members\n' WHERE id=9;
        """)

    async def test_membership_write_modes_grants_and_role_filtering(self):
        oauth, key = self._account_credentials()
        self._membership_write_schema()
        path = "/projects/cookbook/memberships.json"
        data = {"membership": {"user_id": 23, "role_ids": [8, 9, 8, 5]}}
        self.assertEqual(405, (await self.client.post(path, json=data)).status_code)
        async with self._account_client("off", scheme="http", membership_write_mode="oauth") as client:
            self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)
        async with self._account_client("off", membership_write_mode="oauth") as client:
            self.assertEqual(401, (await client.post(path, json=data)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, json=data)).status_code)
            self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)
            self.db.executescript("""
                UPDATE oauth_access_tokens SET scopes='manage_members';
                UPDATE roles SET all_roles_managed=0 WHERE id=9;
                INSERT INTO roles_managed_roles VALUES(9,8);
            """)
            self.assertEqual(403, (await client.post("/projects/2/memberships.json", headers=oauth, json=data)).status_code)
            self.assertEqual(400, (await client.post(path + "?x=1", headers=oauth, json=data)).status_code)
            self.assertEqual(405, (await client.patch(path, headers=oauth, json=data)).status_code)
            result = await client.post(path, headers=oauth, json=data)
            self.assertEqual(201, result.status_code)
            self.assertEqual([8], [r["id"] for r in result.json()["membership"]["roles"]])
            self.assertEqual("https://redmine.example/memberships/9", result.headers["location"])
            url = "/memberships/9.json"
            self.assertEqual(403, (await client.get(url, headers=oauth)).status_code)
            invalid = {"membership": {"role_ids": [9]}}
            self.assertEqual(422, (await client.put(url, headers=oauth, json=invalid)).status_code)
            self.assertEqual([(8,)], self.db.execute("SELECT role_id FROM member_roles WHERE member_id=9").fetchall())
            self.assertEqual(422, (await client.delete("/memberships/1.json", headers=oauth)).status_code)
            self.db.executescript("UPDATE projects SET status=5 WHERE id=1;")
            self.assertEqual(403, (await client.delete(url, headers=oauth)).status_code)
            self.db.executescript("UPDATE projects SET status=1; UPDATE roles SET permissions='' WHERE id=9;")
            self.assertEqual(403, (await client.delete(url, headers=oauth)).status_code)
            self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
            self.assertEqual(403, (await client.delete(url, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            self.assertEqual(204, (await client.delete(url, headers=oauth)).status_code)

    async def test_membership_overlapping_grants_and_inherited_assignment_cleanup(self):
        _, key = self._account_credentials()
        self._membership_write_schema()
        self.db.executescript("""
            INSERT INTO groups_users VALUES(22,23);
            UPDATE projects SET inherit_members=1,default_assigned_to_id=23 WHERE id=6;
            UPDATE projects SET default_assigned_to_id=23 WHERE id=1;
            UPDATE issue_categories SET assigned_to_id=23 WHERE id=1;
            INSERT INTO issue_categories VALUES(3,6,'Child',23);
            INSERT INTO members(id,project_id,user_id) VALUES(9,1,23);
            INSERT INTO member_roles(member_id,role_id) VALUES(9,9);
        """)
        async with self._account_client("off", membership_write_mode="oauth+api-key") as client:
            path = "/memberships/2.xml"
            edit = {"membership": {"role_ids": [8, 9]}}
            self.assertEqual(204, (await client.patch(path, headers=key, json=edit)).status_code)
            self.assertEqual(2, self.db.execute("SELECT count(*) FROM member_roles WHERE member_id=9").fetchone()[0])
            self.assertEqual(422, (await client.delete("/memberships/9.xml", headers=key)).status_code)
            edit["membership"]["role_ids"] = [8]
            self.assertEqual(204, (await client.put(path, headers=key, json=edit)).status_code)
            self.assertEqual([(9, None)], self.db.execute(
                "SELECT role_id,inherited_from FROM member_roles WHERE member_id=9").fetchall())
            self.assertEqual([(23,), (None,)], self.db.execute(
                "SELECT default_assigned_to_id FROM projects WHERE id IN (1,6) ORDER BY id").fetchall())
            self.assertEqual([(23,), (None,)], self.db.execute(
                "SELECT assigned_to_id FROM issue_categories WHERE id IN (1,3) ORDER BY id").fetchall())
            self.assertEqual(204, (await client.delete("/memberships/9.xml", headers=key)).status_code)
            self.assertIsNone(self.db.execute("SELECT default_assigned_to_id FROM projects WHERE id=1").fetchone()[0])

    async def test_membership_roleless_delete_and_inconsistent_inheritance_rollback(self):
        _, key = self._account_credentials()
        self._membership_write_schema()
        self.db.executescript("""
            UPDATE users SET admin=1 WHERE id=21;
            UPDATE projects SET default_assigned_to_id=23 WHERE id=2;
            UPDATE issue_categories SET assigned_to_id=23 WHERE project_id=2;
            INSERT INTO member_roles(member_id,role_id,inherited_from) VALUES(2,9,NULL);
            INSERT INTO member_roles(member_id,role_id,inherited_from) VALUES(999,8,1);
        """)
        async with self._account_client("off", membership_write_mode="oauth+api-key") as client:
            self.assertEqual(204, (await client.delete("/memberships/8.json", headers=key)).status_code)
            self.assertIsNone(self.db.execute("SELECT id FROM members WHERE id=8").fetchone())
            self.assertIsNone(self.db.execute("SELECT default_assigned_to_id FROM projects WHERE id=2").fetchone()[0])
            self.assertIsNone(self.db.execute("SELECT assigned_to_id FROM issue_categories WHERE project_id=2").fetchone()[0])
            before = self.db.execute("SELECT * FROM member_roles ORDER BY id").fetchall()
            self.assertEqual(503, (await client.delete("/memberships/2.json", headers=key)).status_code)
            self.assertEqual(before, self.db.execute("SELECT * FROM member_roles ORDER BY id").fetchall())

    async def test_membership_atomic_batch_limits_and_concurrent_additions(self):
        _, key = self._account_credentials()
        self._membership_write_schema()
        self.db.executescript("UPDATE users SET admin=1 WHERE id=21; UPDATE projects SET inherit_members=1 WHERE id=6;")
        async with self._account_client("off", membership_write_mode="oauth+api-key") as client:
            path = "/projects/1/memberships.json"
            for users in ([23, 21], [23, 23], [23, 9999]):
                data = {"membership": {"user_ids": users, "role_ids": [9]}}
                self.assertEqual(422, (await client.post(path, headers=key, json=data)).status_code)
            data = {"membership": {"user_id": 23, "role_ids": [8]}}
            with patch("python_core_membership_writes.MAX_VALUES", 1):
                self.assertEqual(503, (await client.post(path, headers=key, json=data)).status_code)
            self.assertIsNone(self.db.execute("SELECT 1 FROM members WHERE id>8").fetchone())
            requests = [client.post(path, headers=key, json=data) for _ in range(3)]
            self.assertEqual([201, 422, 422], sorted(r.status_code for r in await asyncio.gather(*requests)))
            self.assertEqual([(1,), (6,)], self.db.execute("SELECT project_id FROM members WHERE id>8 ORDER BY id").fetchall())
            with patch("python_core_membership_writes.MAX_VALUES", 1):
                self.assertEqual(503, (await client.delete("/memberships/9.json", headers=key)).status_code)
            self.assertEqual(2, self.db.execute("SELECT count(*) FROM members WHERE id>8").fetchone()[0])

    async def test_membership_xml_and_form_roles(self):
        _, key = self._account_credentials()
        self._membership_write_schema()
        async with self._account_client("off", membership_write_mode="oauth+api-key") as client:
            path = "/projects/1/memberships.xml"
            xml = b'<membership><user_id>23</user_id><role_ids type="array"><role_id>8</role_id></role_ids></membership>'
            headers = {**key, "Content-Type": "application/xml"}
            self.assertEqual(400, (await client.post(path, headers=headers, content=xml.replace(b"array", b"text"))).status_code)
            result = await client.post(path, headers=headers, content=xml)
            self.assertEqual(201, result.status_code)
            self.assertEqual("8", ElementTree.fromstring(result.content).find("roles/role").get("id"))
            url = result.headers["location"] + ".xml"
            self.assertEqual(204, (await client.put(url, headers=key, data={"membership[role_ids][]": ["", 9]})).status_code)
            self.assertEqual([(9,)], self.db.execute("SELECT role_id FROM member_roles WHERE member_id=9").fetchall())
            for attrs in ({"role_ids": 1}, {"role_ids": [True]}, {"user_id": 23}, {"role_ids": [9], "project_id": 2}):
                self.assertEqual(400, (await client.put(url, headers=key, json={"membership": attrs})).status_code)
            self.assertEqual(204, (await client.delete(url, headers=key)).status_code)

    async def test_authenticated_memberships_recheck_scope_inherited_access_and_locale(self):
        oauth, key = self._account_credentials()
        self.db.executescript("""
            UPDATE settings SET value='1' WHERE name='login_required';
            UPDATE users SET language='ja' WHERE id=21;
            UPDATE member_roles SET inherited_from=1 WHERE member_id=5;
            UPDATE users SET status=3 WHERE id=23;
        """)
        private = "/projects/private/memberships.json"
        async with self._account_client("off", membership_mode="oauth+api-key") as client:
            for path in (private, "/memberships/5.xml", "/projects/1/memberships.json"):
                self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_members';")
            page = await client.get(private + "?page=2&limit=1", headers=oauth)
            self.assertEqual(200, page.status_code)
            self.assertEqual("private, no-store", page.headers["cache-control"])
            self.assertNotIn("etag", page.headers)
            self.assertEqual(2, page.json()["total_count"])
            self.assertEqual(23, page.json()["memberships"][0]["user"]["id"])
            entry = (await client.get("/memberships/5.json", headers=key)).json()["membership"]
            self.assertTrue(entry["roles"][0]["inherited"])
            self.assertEqual(200, (await client.head("/memberships/5.xml", headers=oauth)).status_code)
            localized = await client.get("/memberships/4.json", headers={**key, "Accept-Language": "fr"})
            self.assertEqual("非メンバー", localized.json()["membership"]["group_non_member"]["name"])
            self.db.executescript("UPDATE projects SET status=5 WHERE id=2;")
            self.assertEqual(200, (await client.get(private, headers=oauth)).status_code)
            self.db.executescript("DELETE FROM member_roles WHERE member_id=5;")
            for path in (private, "/memberships/8.json"):
                self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
            self.assertEqual(403, (await client.get(private, headers=oauth)).status_code)
            self.assertEqual(200, (await client.get(private, headers=key)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            self.assertEqual(200, (await client.get(private, headers=oauth)).status_code)
            self.assertEqual(403, (await client.get("/memberships/7.json", headers=oauth)).status_code)
            self.assertEqual(404, (await client.get("/memberships/999.xml", headers=key)).status_code)

    def _creation_credentials(self):
        credentials = self._webhook_credentials()
        self.db.executescript("""
            ALTER TABLE issues ADD COLUMN lock_version INTEGER DEFAULT 0;
            ALTER TABLE trackers ADD COLUMN private_by_default INTEGER DEFAULT 0;
            ALTER TABLE workflows ADD COLUMN field_name TEXT;
            ALTER TABLE workflows ADD COLUMN rule TEXT;
            CREATE TABLE issue_board_limits(project_id INTEGER, issue_status_id INTEGER, maximum_issues INTEGER);
            UPDATE trackers SET fields_bits=0;
            UPDATE roles SET permissions=permissions || '- :add_issues\n- :view_issues\n- :add_issue_watchers\n'
                WHERE id=9;
            UPDATE roles SET permissions='---\n- :view_issues\n' WHERE id=8;
            UPDATE oauth_access_tokens SET scopes='add_issues view_issues add_issue_watchers';
            INSERT INTO custom_fields(id,position,type,name,visible,multiple,is_for_all,default_value)
                VALUES(171,1,'IssueCustomField','Build',1,0,1,'stable'),(172,2,'IssueCustomField','Hidden',0,0,1,'safe');
            INSERT INTO custom_fields_trackers VALUES(171,1),(172,1);
            UPDATE settings SET value='---\n- issue_added\n' WHERE name='notified_events';
            INSERT INTO user_preferences(user_id,others) VALUES(21,'---\n:no_self_notified: true\n:auto_watch_on:\n- issue_created\n');
            INSERT INTO members VALUES(9,23,1,1);
            INSERT INTO member_roles VALUES(9,8,8,NULL);
        """)
        issue_mail.initialize(self.path)
        return credentials

    def _update_credentials(self):
        credentials = self._creation_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :edit_issues\n- :add_issue_notes\n- :set_notes_private\n'
                WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='view_issues edit_issues add_issue_notes set_notes_private';
            UPDATE user_preferences SET others='---\n:no_self_notified: true\n:auto_watch_on:\n- issue_contributed_to\n';
            UPDATE settings SET value='---\n- issue_updated\n' WHERE name='notified_events';
            UPDATE webhooks SET events='---\n- issue.updated\n' WHERE id=3;
            UPDATE issues SET author_id=23 WHERE id=2;
            INSERT INTO workflows VALUES('WorkflowTransition',9,1,2,1,1,0,NULL,NULL);
            INSERT INTO workflows VALUES('WorkflowTransition',9,1,1,2,0,0,NULL,NULL);
            DELETE FROM watchers WHERE watchable_type='Issue';
        """)
        webhooks.initialize(self.path)
        return credentials

    def _tree_credentials(self):
        credentials = self._update_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :manage_subtasks\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='view_issues edit_issues add_issues manage_subtasks add_issue_notes';
            UPDATE issues SET is_private=0 WHERE id=2;
            DELETE FROM issue_relations;
            INSERT INTO enumerations(id,position,type,name,is_default,active) VALUES(9,2,'IssuePriority','High',0,1);
            INSERT INTO settings VALUES('cross_project_subtasks','tree');
        """)
        return credentials

    async def test_issue_create_subtasks_progress_and_parent_notifications(self):
        oauth, key, _ = self._tree_credentials()
        async with self._account_client(issue_write_mode="oauth+api-key", issue_update_mode="oauth+api-key") as client:
            data = {"project_id": 1, "parent_issue_id": "#1", "subject": "First", "estimated_hours": 3,
                    "done_ratio": 25, "start_date": "2026-06-03", "due_date": "2026-06-05", "priority_id": 9}
            result = await client.post("/issues.json", headers=oauth, json={"issue": data})
            self.assertEqual(201, result.status_code)
            first = result.json()["issue"]
            self.assertEqual({"id": 1}, first["parent"])
            second = dict(data, subject="Second", estimated_hours=1, done_ratio=80,
                          start_date="2026-06-01", due_date="2026-06-09", priority_id=8)
            self.assertEqual(201, (await client.post("/issues.xml", headers=key, json={"issue": second})).status_code)
            sql = "SELECT start_date,due_date,priority_id,done_ratio FROM issues WHERE id=1"
            self.assertEqual(("2026-06-01", "2026-06-09", 9, 38), self.db.execute(sql).fetchone())
            path = f"/issues/{first['id']}.json"
            self.assertEqual(204, (await client.patch(path, headers=key, json={"issue": {"status_id": 1}})).status_code)
            self.assertEqual(("2026-06-01", "2026-06-09", 8, 95), self.db.execute(sql).fetchone())
            edit = {"issue": {"priority_id": 9, "start_date": "2026-07-01", "done_ratio": 0}}
            self.assertEqual(204, (await client.patch("/issues/1.json", headers=oauth, json=edit)).status_code)
            self.assertEqual(("2026-06-01", "2026-06-09", 8, 95), self.db.execute(sql).fetchone())
        self.assertEqual([("6",), ("7",)], self.db.execute(
            "SELECT value FROM journal_details WHERE prop_key='child_id' ORDER BY id").fetchall())
        events = [json.loads(row[0])["data"] for row in self.db.execute(
            "SELECT payload FROM python_webhook_deliveries ORDER BY id")]
        child_links = [d["value"] for e in events if e["issue"]["id"] == 1
                       for d in e.get("journal", {}).get("details", []) if d["prop_key"] == "child_id"]
        self.assertEqual(["6", "7"], child_links)

    def _issue_editor_client(self, **options):
        return self._account_client(issue_mode="oauth+api-key", issue_update_mode="oauth+api-key", **options)

    async def test_issue_menu_selection_auth_and_visibility(self):
        oauth, key, _ = self._update_credentials()
        path = "/issues/context_menu"
        async with self._account_client() as client:
            self.assertEqual(404, (await client.get(path, headers=key)).status_code)
        async with self._account_client(issue_mode="oauth+api-key", issue_update_mode="oauth") as client:
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(405, (await client.delete(path, headers=key)).status_code)
            self.assertEqual(404, (await client.get(path, headers=key)).status_code)
            for query in ("ids[]=1&ids[]=1", "ids[]=0", "ids[]=1&c[]=<script>", "ids[]=1&copy=1",
                          "&".join(f"ids[]={i}" for i in range(1, 102))):
                self.assertEqual(400, (await client.get(path + "?" + query, headers=key)).status_code)
            self.assertEqual(403, (await client.get(path + "?ids[]=1&ids[]=2", headers=oauth)).status_code)
            self.assertEqual(404, (await client.get(path + "?ids[]=1&ids[]=999", headers=key)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, data={"ids[]": "1"})).status_code)
            url = path + "?ids[]=1"
            page = await client.get(url, headers=key)
            self.assertEqual(200, page.status_code)
            self.assertEqual("private, no-store", page.headers["cache-control"])
            self.assertIn("https://redmine.example/issues/1", page.text)
            self.assertNotIn("/issues/1/edit", page.text)
            self.assertEqual(b"", (await client.head(url, headers=key)).content)
            self.assertIn("/issues/1/edit", (await client.get(url, headers=oauth)).text)
            self.db.executescript("""
                UPDATE roles SET settings='---\npermissions_all_trackers:\n  edit_issues: ''0''\npermissions_tracker_ids:\n  edit_issues:\n  - 2\n' WHERE id=9;
            """)
            page = await client.get(url, headers=oauth)
            self.assertEqual(200, page.status_code)
            self.assertNotIn("/issues/bulk_update", page.text)
            self.assertNotIn("/issues/1/edit", page.text)

    async def test_issue_menu_quick_actions_and_filter(self):
        oauth, key = self._bulk_credentials()
        path = "/issues/context_menu"
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :delete_issues\n' WHERE id=9;
            INSERT INTO settings VALUES('issue_done_ratio_interval','25');
            UPDATE custom_fields SET field_format='bool',name='Flag <field>' WHERE id=171;
        """)
        async with self._issue_editor_client(issue_delete_mode="oauth+api-key") as client:
            page = await client.post(path, headers=key, data={"ids[]": "1", "back_url": "//outside.example"})
            self.assertEqual(200, page.status_code)
            self.assertIn("Review &lt;draft&gt;", page.text)
            self.assertNotIn("outside.example", page.text)
            self.assertNotIn("/issues/bulk_delete", page.text)
            self.assertIn('name="issue[done_ratio]" value="25"', page.text)
            self.assertNotIn('name="issue[status_id]" value="none"', page.text)
            self.assertIn('name="issue[status_id]" value="2" aria-current="true" disabled', page.text)
            self.assertIn('name="issue[custom_field_values][171]" value="__none__"', page.text)
            self.assertIn("Flag &lt;field&gt;", page.text)
            page = await client.get(path + "?ids[]=2&ids[]=1&back_url=/issues&c[]=subject", headers=key)
            self.assertEqual(200, page.status_code)
            for fragment in ('name="lock_versions[1]" value="0"', 'name="lock_versions[2]" value="0"',
                             '/issues/bulk_edit?ids%5B%5D=1', '/issues/bulk_delete?', 'value="9">High'):
                self.assertIn(fragment, page.text)
            url = "/projects/cookbook/issues?set_filter=1&status_id=%2A&issue_id=1%2C2&c%5B%5D=subject"
            self.assertIn(url.replace("&", "&amp;"), page.text)
            listing = await client.get(url, headers=key)
            self.assertEqual(200, listing.status_code)
            self.assertEqual(2, listing.text.count('<tr id="issue-'))
            self.assertIn('name="issue_id" value="1,2"', listing.text)
            self.assertNotIn("Save query", listing.text)
            large = ",".join(["1", *(str(2**63 - n) for n in range(1, 100))])
            result = await client.get("/issues", params={"issue_id": large, "status_id": "*"}, headers=key)
            self.assertEqual(200, result.status_code)
            self.assertEqual(1, result.text.count('<tr id="issue-'))
            for invalid in ("1,1", "1,0", str(2**63), large + ",2"):
                self.assertEqual(400, (await client.get("/issues", params={"issue_id": invalid}, headers=key)).status_code)
            data = {"ids[]": ["1", "2"], "lock_versions[1]": "0", "lock_versions[2]": "0",
                    "issue[priority_id]": "9"}
            for expected in (302, 409):
                response = await client.post("/issues/bulk_update", headers=oauth, data=data)
                self.assertEqual(expected, response.status_code)
            self.assertEqual([(9,), (9,)], self.db.execute("SELECT priority_id FROM issues WHERE id IN (1,2)").fetchall())

    async def test_issue_menu_subtask_copy_and_watchers(self):
        oauth, key, _ = self._copy_credentials()
        key = {**key, "Origin": "https://redmine.example"}
        oauth = {**oauth, "Origin": "https://redmine.example"}
        path = "/issues/context_menu"
        watch = path + "/watchers"
        async with self._new_issue_client(watcher_mode="oauth+api-key") as client:
            page = await client.get(path + "?ids[]=1", headers=key)
            self.assertEqual(200, page.status_code)
            self.assertIn('/projects/cookbook/issues/1/copy', page.text)
            self.assertIn('>Add subtask</a>', page.text)
            url = "/projects/cookbook/issues/new?issue%5Bparent_issue_id%5D=1&issue%5Btracker_id%5D=1"
            self.assertIn(url.replace("&", "&amp;"), page.text)
            form = await client.get(url, headers=key)
            self.assertIn('name="issue[parent_issue_id]" value="1"', form.text)
            self.assertEqual(400, (await client.get(url + "&copy_from=1", headers=key)).status_code)
            data = {"ids[]": ["1", "2"], "action": "watch"}
            self.assertEqual(403, (await client.post(watch, data=data, headers={**key, "Origin": "https://other.example"})).status_code)
            self.db.executescript("UPDATE issues SET is_private=1 WHERE id=2; UPDATE issues SET author_id=23 WHERE id=2;")
            self.assertEqual(403, (await client.post(watch, headers=key, data=data)).status_code)
            self.assertEqual(0, self.db.execute("SELECT count(*) FROM watchers WHERE user_id=21 AND watchable_type='Issue'").fetchone()[0])
            self.db.executescript("UPDATE issues SET is_private=0 WHERE id=2;")
            for _ in range(2):
                self.assertEqual(303, (await client.post(watch, headers=key, data=data)).status_code)
            page = await client.get(path + "?ids[]=1&ids[]=2", headers=key)
            self.assertIn('value="unwatch"', page.text)
            self.assertNotIn("Add subtask", page.text)
            self.assertIn("&amp;copy=1", page.text)
            data["action"] = "unwatch"
            self.assertEqual(403, (await client.post(watch, headers=oauth, data=data)).status_code)
            self.assertEqual(303, (await client.post(watch, headers=key, data=data)).status_code)
            self.assertIn('value="watch"', (await client.get(path + "?ids[]=2", headers=key)).text)
            data.update(action="add", user_id="23")
            self.assertEqual(303, (await client.post(watch, headers=key, data=data)).status_code)
            self.assertEqual(2, self.db.execute("SELECT count(*) FROM watchers WHERE user_id=23 AND watchable_type='Issue'").fetchone()[0])

    async def test_issue_menu_log_time(self):
        oauth, key, _ = self._issue_log_credentials()
        self.db.executescript("UPDATE member_roles SET role_id=8 WHERE member_id=6;")
        path = "/issues/context_menu?ids[]=1"
        async with self._account_client(issue_mode="oauth+api-key", time_entry_write_mode="oauth") as client:
            self.assertNotIn("data-log-time ", (await client.get(path, headers=key)).text)
            page = await client.get(path, headers=oauth)
            self.assertIn('action="/issues/1/time_entries.json"', page.text)
            result = await client.post("/issues/1/time_entries.json", headers=oauth,
                                       data={"time_entry[hours]": "1", "time_entry[comments]": "Review"})
            self.assertEqual(201, result.status_code)

    def _bulk_credentials(self):
        oauth, key, _ = self._update_credentials()
        self.db.executescript("""
            UPDATE issues SET is_private=0 WHERE id=2;
            UPDATE issues SET subject='Review <draft>',assigned_to_id=21 WHERE id=1;
            DELETE FROM custom_values WHERE customized_type='Issue' AND custom_field_id=10;
            INSERT INTO enumerations(id,position,type,name,is_default,active)
                VALUES(9,2,'IssuePriority','High',0,1);
        """)
        return tuple({**header, "Origin": "https://redmine.example"} for header in (oauth, key))

    async def test_issue_bulk_copy_modes_selection_and_locking(self):
        oauth, key, _ = self._copy_credentials()
        oauth = {**oauth, "Origin": "https://redmine.example"}
        path = "/issues/bulk_edit?ids[]=2&ids[]=1"
        post = "/issues/bulk_update"
        data = {"copy": "1", "ids[]": ["2", "1"], "lock_versions[1]": "3", "lock_versions[2]": "0"}
        async with self._account_client(issue_mode="oauth+api-key", issue_write_mode="oauth",
                                        issue_update_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(403, (await client.get(path + "&copy=1", headers=key)).status_code)
            listing = await client.get("/issues", headers=oauth)
            self.assertIn("Copy selected issues", listing.text)
            self.assertNotIn("Edit selected issues", listing.text)
            draft = await client.get(path + "&copy=1", headers=oauth)
            self.assertEqual(200, draft.status_code)
            for name in ("copy", "copy_watchers", "link_copy", "copy_subtasks", "copy_attachments", "follow"):
                self.assertIn(f'name="{name}"', draft.text)
            self.assertNotIn('name="issue[status_id]"', draft.text)
            self.assertNotIn("branch", draft.text)
            self.assertEqual(403, (await client.post(post, headers={**oauth, "Origin": ""}, data=data)).status_code)
            for extra in ({"copy": "0"}, {"follow": "yes"}, {"copy": ["1", "1"]}, {"issue[status_id]": "1"},
                          {"issue[private_notes]": "1", "notes": "Hidden"}, {"ids[]": "1"}):
                self.assertEqual(400, (await client.post(post, headers=oauth, data={**data, **extra})).status_code)
            stale = {**data, "lock_versions[2]": "1", "copy_subtasks": "1"}
            self.assertEqual(409, (await client.post(post, headers=oauth, data=stale)).status_code)
            for scopes in ("view_issues copy_issues", "view_issues add_issues"):
                self.db.execute("UPDATE oauth_access_tokens SET scopes=?", (scopes,))
                self.db.commit()
                self.assertEqual(403, (await client.post(post, headers=oauth, data=data)).status_code)
        self.assertEqual((5,), self.db.execute("SELECT count(*) FROM issues").fetchone())

    async def test_issue_bulk_copy_parent_and_child_once_with_options(self):
        oauth, _, _ = self._copy_credentials()
        oauth = {**oauth, "Origin": "https://redmine.example"}
        data = {"copy": "1", "ids[]": ["2", "1"], "lock_versions[1]": "3", "lock_versions[2]": "0",
                "copy_attachments": "1", "copy_watchers": "1", "link_copy": "1", "copy_subtasks": "1",
                "follow": "1", "notes": "Release copy", "issue[custom_field_values][171]": "release"}
        async with self._new_issue_client() as client:
            result = await client.patch("/issues/bulk_update", headers=oauth, data=data)
            self.assertEqual(302, result.status_code)
            self.assertEqual("/issues/6", result.headers["location"])
        self.assertEqual([(6, None), (7, 6)], self.db.execute(
            "SELECT id,parent_id FROM issues WHERE id>=6 ORDER BY id").fetchall())
        self.assertEqual([(1, 6), (2, 7)], self.db.execute(
            "SELECT issue_from_id,issue_to_id FROM issue_relations ORDER BY id").fetchall())
        self.assertEqual([(6, "copied_from")], self.db.execute(
            "SELECT journalized_id,prop_key FROM journals JOIN journal_details ON journal_id=journals.id "
            "WHERE notes='Release copy'").fetchall())
        self.assertEqual([(6, 0)], self.db.execute(
            "SELECT container_id,downloads FROM attachments WHERE container_id=6 AND disk_filename='manual.png'").fetchall())
        self.assertIn((23,), self.db.execute("SELECT user_id FROM watchers WHERE watchable_id=6").fetchall())
        self.assertEqual([("release",)], self.db.execute(
            "SELECT value FROM custom_values WHERE customized_id=6 AND custom_field_id=171").fetchall())
        self.assertEqual([6, 7], [json.loads(row[0])["data"]["issue"]["id"] for row in self.db.execute(
            "SELECT payload FROM python_webhook_deliveries ORDER BY id")])

    async def test_issue_bulk_copy_cross_project_preview_permissions_and_defaults(self):
        _, key, _ = self._copy_credentials()
        key = {**key, "Origin": "https://redmine.example"}
        self.db.executescript("""
            INSERT INTO projects_trackers VALUES(2,1);
            INSERT INTO member_roles VALUES(5,9,11,NULL);
            INSERT INTO settings VALUES('copy_attachments_on_issue_copy','no');
        """)
        data = {"copy": "1", "ids[]": "1", "lock_versions[1]": "3", "issue[project_id]": "2"}
        async with self._new_issue_client() as client:
            draft = await client.post("/issues/bulk_edit", headers=key, data=data)
            self.assertEqual(200, draft.status_code)
            self.assertIn('name="issue[project_id]" value="2"', draft.text)
            self.assertNotIn('name="link_copy"', draft.text)
            self.assertNotIn('name="copy_attachments"', draft.text)
            post = "/issues/bulk_update"
            for option in ("link_copy", "copy_attachments"):
                self.assertEqual(400, (await client.post(post, headers=key, data={**data, option: "1"})).status_code)
            result = await client.post(post, headers=key, data=data)
            self.assertEqual(302, result.status_code)
            self.assertEqual("/projects/1/issues", result.headers["location"])
            self.db.executescript("DELETE FROM member_roles WHERE member_id=5 AND role_id=9;")
            self.assertEqual(403, (await client.post(post, headers=key, data=data)).status_code)
        self.assertEqual([(2,)], self.db.execute("SELECT project_id FROM issues WHERE id>=6").fetchall())
        self.assertNotIn((23,), self.db.execute("SELECT user_id FROM watchers WHERE watchable_id=6").fetchall())

    async def test_issue_bulk_copy_requires_explicit_destination_when_source_is_unavailable(self):
        _, key, _ = self._copy_credentials()
        key = {**key, "Origin": "https://redmine.example"}
        self.db.executescript("""
            INSERT INTO projects_trackers VALUES(2,1),(2,2);
            UPDATE trackers SET default_status_id=2 WHERE id=2;
            INSERT INTO member_roles VALUES(5,9,11,NULL);
            UPDATE roles SET permissions=permissions || '- :copy_issues\n' WHERE id=8;
            DELETE FROM member_roles WHERE member_id=1 AND role_id=9;
            UPDATE roles SET settings='---\npermissions_all_trackers:\n  add_issues: ''0''\npermissions_tracker_ids:\n  add_issues:\n  - 2\n' WHERE id=9;
        """)
        data = {"copy": "1", "ids[]": "1", "lock_versions[1]": "3"}
        async with self._new_issue_client() as client:
            for field, value in (("project_id", "2"), ("tracker_id", "2")):
                page = await client.post("/issues/bulk_edit", headers=key, data=data)
                self.assertEqual(200, page.status_code)
                self.assertIn(f'name="issue[{field}]"', page.text)
                self.assertNotIn("/issues/bulk_update", page.text)
                self.assertEqual(403, (await client.post("/issues/bulk_update", headers=key, data=data)).status_code)
                data[f"issue[{field}]"] = value
            page = await client.post("/issues/bulk_edit", headers=key, data=data)
            self.assertIn("/issues/bulk_update", page.text)
            self.assertEqual(302, (await client.post("/issues/bulk_update", headers=key, data=data)).status_code)
        self.assertEqual([(2, 2)], self.db.execute("SELECT project_id,tracker_id FROM issues WHERE id>=6").fetchall())

    async def test_issue_bulk_copy_partial_retry_and_callback_rollback(self):
        oauth, _, _ = self._copy_credentials()
        oauth = {**oauth, "Origin": "https://redmine.example"}
        self.db.executescript("""
            UPDATE issues SET start_date='2026-01-01',due_date=NULL WHERE id=1;
            UPDATE issues SET start_date='2026-03-01',due_date=NULL WHERE id=2;
        """)
        post = "/issues/bulk_update"
        data = {"copy": "1", "ids[]": ["2", "1"], "lock_versions[1]": "3", "lock_versions[2]": "0"}
        async with self._new_issue_client() as client:
            result = await client.post(post, headers=oauth, data={**data, "issue[due_date]": "2026-02-01"})
            self.assertEqual(422, result.status_code)
            self.assertIn("Saved 1 of 2", result.text)
            self.assertIn("ids%5B%5D=2&amp;copy=1", result.text)
            self.assertEqual((6,), self.db.execute("SELECT count(*) FROM issues").fetchone())
            self.assertEqual((1,), self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone())
            self.db.executescript("DROP TABLE python_webhook_deliveries;")
            before = list(self.db.iterdump())
            self.assertEqual(503, (await client.post(post, headers=oauth, data={**data, "link_copy": "1"})).status_code)
            self.assertEqual(before, list(self.db.iterdump()))

    async def test_issue_bulk_edit_scope_and_shared_fields(self):
        oauth, key = self._bulk_credentials()
        path = "/issues/bulk_edit?ids[]=2&ids[]=1"
        async with self._account_client(issue_mode="oauth") as client:
            self.assertEqual(404, (await client.get(path, headers=oauth)).status_code)
            self.assertNotIn("Edit selected issues", (await client.get("/issues", headers=oauth)).text)
        async with self._account_client(issue_mode="oauth+api-key", issue_update_mode="oauth") as client:
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertEqual(405, (await client.get("/issues/bulk_update", headers=oauth)).status_code)
            self.assertEqual(400, (await client.get(path + "&ids[]=1", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get(path + "&copy=1", headers=oauth)).status_code)
            self.assertEqual(404, (await client.get(path + "&ids[]=99", headers=oauth)).status_code)
            self.assertEqual(200, (await client.head(path, headers=oauth)).status_code)
            listing = await client.get("/issues", headers=oauth)
            self.assertIn('aria-label="Select issue #1"', listing.text)
            page = await client.get(path, headers=oauth)
            self.assertEqual(200, page.status_code)
            self.assertIn("Review &lt;draft&gt;", page.text)
            self.assertIn('name="lock_versions[2]" value="0"', page.text)
            self.assertIn('name="issue[custom_field_values][171]"', page.text)
            self.assertNotIn('name="issue[custom_field_values][172]"', page.text)
            self.assertNotIn('name="issue[subject]"', page.text)
            self.db.executescript("""
                UPDATE issues SET tracker_id=2 WHERE id=2;
                INSERT INTO workflows VALUES('WorkflowPermission',9,2,2,0,0,0,'priority_id','readonly');
            """)
            page = await client.get(path, headers=oauth)
            self.assertNotIn('name="issue[priority_id]"', page.text)
            self.assertNotIn('name="issue[custom_field_values][171]"', page.text)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues add_issue_notes';")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)

    async def test_issue_bulk_edit_saves_journals_and_detects_conflicts(self):
        oauth, key = self._bulk_credentials()
        path = "/issues/bulk_update"
        data = {"ids[]": ["2", "1"], "lock_versions[1]": "0", "lock_versions[2]": "0",
                "issue[priority_id]": "9", "issue[assigned_to_id]": "none", "issue[done_ratio]": "",
                "issue[custom_field_values][171]": "release", "notes": "Shared update"}
        async with self._issue_editor_client() as client:
            for origin in ("https://other.example", ""):
                headers = {**oauth, "Origin": origin}
                self.assertEqual(403, (await client.post(path, headers=headers, data=data)).status_code)
            self.assertEqual(400, (await client.post(path, headers=key, json=data)).status_code)
            self.assertEqual(400, (await client.post(path, headers=key, data={**data, "ids[]": ["1"]})).status_code)
            self.assertEqual(409, (await client.post(path, headers=oauth, data={**data, "lock_versions[2]": "2"})).status_code)
            response = await client.patch(path, headers=oauth, data=data)
            self.assertEqual(302, response.status_code)
            self.assertEqual("/projects/1/issues", response.headers["location"])
            self.assertEqual(409, (await client.post(path, headers=key, data=data)).status_code)
        self.assertEqual([(9, None, 1)] * 2, self.db.execute(
            "SELECT priority_id,assigned_to_id,lock_version FROM issues WHERE id IN (1,2)").fetchall())
        self.assertEqual([(1,), (2,)], self.db.execute(
            "SELECT journalized_id FROM journals WHERE notes='Shared update' ORDER BY id").fetchall())
        self.assertEqual([(1,), (2,)], self.db.execute(
            "SELECT customized_id FROM custom_values WHERE custom_field_id=171 AND value='release' ORDER BY id").fetchall())
        events = [json.loads(row[0])["data"]["issue"]["id"] for row in self.db.execute(
            "SELECT payload FROM python_webhook_deliveries ORDER BY id")]
        self.assertEqual([1, 2], events)

    async def test_issue_bulk_edit_mixed_results_and_late_denial(self):
        oauth, key = self._bulk_credentials()
        path = "/issues/bulk_update"
        data = {"ids[]": ["2", "1"], "lock_versions[1]": "0", "lock_versions[2]": "0",
                "issue[priority_id]": "9", "notes": "Batch"}
        async with self._issue_editor_client() as client:
            self.db.executescript("""
                UPDATE issues SET tracker_id=2 WHERE id=2;
                INSERT INTO workflows VALUES('WorkflowPermission',9,2,2,0,0,0,'priority_id','readonly');
            """)
            self.assertEqual(403, (await client.post(path, headers=oauth, data=data)).status_code)
            self.assertEqual((8, 0), self.db.execute("SELECT priority_id,lock_version FROM issues WHERE id=1").fetchone())
            self.assertFalse(self.db.execute("SELECT 1 FROM python_webhook_deliveries").fetchall())
            self.assertFalse(self.db.execute("SELECT 1 FROM journals WHERE notes='Batch'").fetchall())
            self.db.executescript("""
                UPDATE issues SET tracker_id=1,start_date='2026-05-01' WHERE id=2;
                UPDATE issues SET start_date='2026-03-01' WHERE id=1;
            """)
            data["issue[due_date]"] = "2026-04-01"
            response = await client.post(path, headers=key, data=data)
            self.assertEqual(422, response.status_code)
            self.assertIn("Saved 1 of 2", response.text)
            self.assertIn('href="/issues/bulk_edit?ids%5B%5D=2"', response.text)
            self.assertEqual([(9, 1), (8, 0)], self.db.execute(
                "SELECT priority_id,lock_version FROM issues WHERE id IN (1,2) ORDER BY id").fetchall())
            self.assertEqual([(1,)], self.db.execute("SELECT journalized_id FROM journals WHERE notes='Batch'").fetchall())

    async def test_issue_bulk_edit_respects_wip_and_clear(self):
        oauth, _ = self._bulk_credentials()
        self.db.executescript("""
            INSERT INTO issue_board_limits VALUES(1,1,2);
            UPDATE issues SET author_id=21 WHERE id=2;
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value) VALUES('Issue',1,171,'before');
        """)
        data = {"ids[]": ["1", "2"], "lock_versions[1]": "0", "lock_versions[2]": "0",
                "issue[status_id]": "1", "issue[estimated_hours]": "", "clear[]": "issue[estimated_hours]",
                "issue[custom_field_values][171]": "__none__"}
        async with self._issue_editor_client() as client:
            response = await client.post("/issues/bulk_update", headers=oauth, data=data)
            self.assertEqual(422, response.status_code)
            self.assertIn("Saved 1 of 2", response.text)
        self.assertEqual([(1, None), (2, 30)], self.db.execute(
            "SELECT status_id,estimated_hours FROM issues WHERE id IN (1,2) ORDER BY id").fetchall())
        self.assertFalse(self.db.execute("SELECT 1 FROM custom_values WHERE custom_field_id=171 AND value='before'").fetchall())

    async def test_issue_bulk_edit_same_tree_reloads_after_parent_move(self):
        oauth, _, _ = self._subtree_credentials()
        self.db.executescript("UPDATE issues SET is_private=0 WHERE id=2;")
        headers = {**oauth, "Origin": "https://redmine.example"}
        data = {"ids[]": ["2", "1"], "lock_versions[1]": "0", "lock_versions[2]": "0",
                "issue[project_id]": "2", "notes": "Moved together"}
        async with self._issue_editor_client() as client:
            responses = await asyncio.gather(*(client.post("/issues/bulk_update", headers=headers, data=data)
                                               for _ in range(2)))
            self.assertEqual([302, 409], sorted(r.status_code for r in responses))
        self.assertEqual([(1, 2), (2, 2), (5, 2)], self.db.execute(
            "SELECT id,project_id FROM issues WHERE root_id=1 ORDER BY lft").fetchall())
        self.assertEqual([(1,), (2,)], self.db.execute(
            "SELECT journalized_id FROM journals WHERE notes='Moved together' ORDER BY id").fetchall())

    async def test_issue_bulk_edit_read_only_project_and_empty_form(self):
        oauth, _ = self._bulk_credentials()
        data = {"ids[]": "1", "lock_versions[1]": "0", "issue[done_ratio]": "", "notes": ""}
        async with self._issue_editor_client() as client:
            response = await client.post("/issues/bulk_update", headers=oauth, data=data)
            self.assertEqual(422, response.status_code)
            self.assertIn("Choose at least one change", response.text)
            self.db.executescript("UPDATE projects SET status=5 WHERE id=1;")
            listing = await client.get("/issues", headers=oauth)
            self.assertIn('id="issue-1"', listing.text)
            self.assertNotIn('aria-label="Select issue #1"', listing.text)
            self.assertEqual(403, (await client.post("/issues/bulk_update", headers=oauth, data=data)).status_code)

    async def test_issue_bulk_edit_destination_and_revocation(self):
        oauth, _, _ = self._move_credentials()
        headers = {**oauth, "Origin": "https://redmine.example"}
        data = {"ids[]": "1", "lock_versions[1]": "0", "issue[project_id]": "2"}
        async with self._issue_editor_client() as client:
            page = await client.post("/issues/bulk_edit", headers=headers, data=data)
            self.assertEqual(200, page.status_code)
            self.assertIn('name="issue[custom_field_values][173]"', page.text)
            self.assertNotIn('name="issue[custom_field_values][171]"', page.text)
            self.assertEqual((1,), self.db.execute("SELECT project_id FROM issues WHERE id=1").fetchone())
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues edit_issues';")
            self.assertEqual(403, (await client.post("/issues/bulk_update", headers=headers, data=data)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues edit_issues add_issues';")
            self.assertEqual(302, (await client.post("/issues/bulk_update", headers=headers, data=data)).status_code)
            self.assertEqual((2, 2), self.db.execute("SELECT project_id,tracker_id FROM issues WHERE id=1").fetchone())

    async def test_issue_editor_routes_permissions_and_draft(self):
        oauth, key, root = self._update_credentials()
        path = "/issues/1/edit"
        async with self._account_client(issue_mode="oauth+api-key") as client:
            self.assertEqual(404, (await client.get(path, headers=key)).status_code)
            self.assertNotIn('href="/issues/1/edit"', (await client.get("/issues/1", headers=key)).text)
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            self.assertEqual(404, (await client.get(path, headers=key)).status_code)
        async with self._account_client(issue_mode="oauth", issue_update_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
        async with self._account_client(issue_mode="oauth+api-key", issue_update_mode="oauth") as client:
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
        with self.db:
            self.db.execute("UPDATE issues SET description=? WHERE id=1", ("</textarea> & <script>",))
        async with self._issue_editor_client(files=root, attachment_write_mode="oauth") as client:
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(404, (await client.get("/issues/999/edit", headers=key)).status_code)
            self.assertEqual(403, (await client.get("/issues/2/edit", headers=key)).status_code)
            self.assertEqual(405, (await client.put(path, headers=key, json={})).status_code)
            self.assertEqual(400, (await client.get(path + "?edit=1", headers=key)).status_code)
            self.assertEqual(403, (await client.post(path, json={}, headers={**key, "Origin": "https://other.example"})).status_code)
            for headers in (oauth, key):
                self.assertIn('href="/issues/1/edit"', (await client.get("/issues/1", headers=headers)).text)
                page = await client.get(path, headers=headers)
                self.assertEqual(200, page.status_code)
                self.assertEqual("private, no-store", page.headers["cache-control"])
                self.assertIn("script-src 'nonce-", page.headers["content-security-policy"])
                for part in ('id="issue-form"', 'name="issue[lock_version]" value="0"', 'value="Lunch &amp; dinner"',
                             '&lt;/textarea&gt; &amp; &lt;script&gt;', 'id="issue_status_id"', 'id="issue_notes"',
                             'id="issue_private_notes"', 'id="issue_assigned_to_id"', '>Feature</option>'):
                    self.assertIn(part, page.text)
                self.assertNotIn(">Private</option>", page.text)
                self.assertEqual(headers == oauth, 'id="files"' in page.text)
                self.assertEqual(b"", (await client.head(path, headers=headers)).content)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.assertNotIn('href="/issues/1/edit"', (await client.get("/issues/1", headers=oauth)).text)
            self.db.executescript("UPDATE projects SET status=5 WHERE id=1;")
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertNotIn('href="/issues/1/edit"', (await client.get("/issues/1", headers=key)).text)

    async def test_issue_editor_transfer_draft_and_transaction(self):
        oauth, key, _ = self._move_credentials()
        path = "/issues/1/edit"
        async with self._issue_editor_client() as client:
            page = await client.get(path, headers=key)
            for part in ('id="issue_project_id"', 'id="issue_tracker_id"', 'id="issue_custom_field_values_171"',
                         'value="before"', '>Task</option>'):
                self.assertIn(part, page.text)
            self.assertNotIn('id="issue_custom_field_values_172"', page.text)
            self.assertNotIn('id="issue_parent_issue_id"', page.text)
            self.assertEqual(400, (await client.get(path + "?project_id=2", headers=key)).status_code)
            for query in ("project_id=99", "tracker_id=99", "status_id=99", "project_id=2&tracker_id=1"):
                response = await client.get(path + "?lock_version=0&" + query, headers=oauth)
                self.assertEqual(403, response.status_code, query)
            draft = path + "?lock_version=0&project_id=2"
            for headers in (oauth, key):
                page = await client.get(draft, headers=headers)
                self.assertEqual(200, page.status_code)
                self.assertIn('id="issue_custom_field_values_173"', page.text)
                self.assertIn('value="web"', page.text)
                self.assertIn('value="3" selected>Feature', page.text)
                self.assertNotIn('value="before"', page.text)
                self.assertNotIn('value="keep"', page.text)
            for denied in ({"project_id": 99}, {"tracker_id": 99}, {"parent_issue_id": 3},
                           {"custom_field_values": {"172": "blocked"}}, {"status_id": 99},
                           {"project_id": 2, "category_id": 1}, {"project_id": 2, "custom_field_values": {"171": "old"}}):
                payload = {"issue": {"lock_version": 0, "notes": "Never saved", **denied}}
                self.assertEqual(403, (await client.post(path, headers=key, json=payload)).status_code, denied)
            self.assertEqual((1, 1, 0), self.db.execute(
                "SELECT project_id,tracker_id,lock_version FROM issues WHERE id=1").fetchone())
            self.assertIsNone(self.db.execute("SELECT id FROM journals WHERE notes='Never saved'").fetchone())
            self.assertIsNone(self.db.execute("SELECT id FROM python_webhook_deliveries").fetchone())
            payload = {"issue": {"lock_version": 0, "project_id": 2, "tracker_id": 2,
                                 "custom_field_values": {"173": "server"}, "notes": "Transferred"}}
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues edit_issues add_issue_notes';")
            self.assertEqual(403, (await client.post(path, headers=oauth, json=payload)).status_code)
            self.assertEqual(204, (await client.post(path, headers=key, json=payload)).status_code)
            self.assertEqual(409, (await client.get(draft, headers=key)).status_code)
            self.assertEqual((2, 2, 3, 1), self.db.execute(
                "SELECT project_id,tracker_id,category_id,lock_version FROM issues WHERE id=1").fetchone())
            self.assertEqual([(172, "keep"), (173, "server")], self.db.execute(
                "SELECT custom_field_id,value FROM custom_values WHERE customized_type='Issue' AND customized_id=1 "
                "ORDER BY custom_field_id").fetchall())
            self.assertEqual([(2, 4)], self.db.execute("SELECT * FROM issue_sprint_assignments").fetchall())

    async def test_issue_editor_scoped_destination_and_role_change(self):
        oauth, _, _ = self._move_credentials()
        path = "/issues/1/edit"
        self.db.executescript("""
            INSERT INTO projects_trackers VALUES(2,1);
            UPDATE roles SET settings='---\npermissions_all_trackers:\n  add_issues: ''0''\npermissions_tracker_ids:\n  add_issues:\n  - 2\n' WHERE id=9;
            DELETE FROM member_roles WHERE member_id=1 AND role_id=8;
            INSERT INTO custom_fields_roles VALUES(172,8);
        """)
        async with self._issue_editor_client() as client:
            draft = await client.get(path + "?lock_version=0&project_id=2", headers=oauth)
            self.assertEqual(200, draft.status_code)
            self.assertIn('id="issue_tracker_id"', draft.text)
            self.assertIn('value="2" selected>Task', draft.text)
            self.assertNotIn('id="issue_custom_field_values_172"', draft.text)
            self.assertNotIn('value="keep"', draft.text)
            attrs = {"lock_version": 0, "project_id": 2, "tracker_id": 1}
            self.assertEqual(403, (await client.post(path, headers=oauth, json={"issue": attrs})).status_code)
            attrs.update(tracker_id=2, custom_field_values={"172": "change"})
            self.assertEqual(403, (await client.post(path, headers=oauth, json={"issue": attrs})).status_code)
            attrs.pop("custom_field_values")
            self.assertEqual(204, (await client.post(path, headers=oauth, json={"issue": attrs})).status_code)
            self.assertEqual((2, 2, 1), self.db.execute(
                "SELECT project_id,tracker_id,lock_version FROM issues WHERE id=1").fetchone())

    async def test_issue_editor_custom_choices_required_and_workflow(self):
        oauth, key, _ = self._update_credentials()
        self.db.executescript("""
            INSERT INTO custom_fields(id,type,position,name,field_format,is_for_all,visible,multiple) VALUES
                (180,'IssueCustomField',4,'Platforms','list',1,1,1),
                (181,'IssueCustomField',5,'Ready','bool',1,1,0),
                (182,'IssueCustomField',6,'Stage','enumeration',1,1,0),
                (183,'IssueCustomField',7,'Reviewer','user',1,1,0),
                (184,'IssueCustomField',8,'Build version','version',1,1,0);
            INSERT INTO custom_fields_trackers VALUES(180,1),(181,1),(182,1),(183,1),(184,1);
            INSERT INTO custom_field_enumerations VALUES(7,182,1,1,'Live'),(8,182,2,0,'Obsolete');
            UPDATE custom_fields SET possible_values='---\n- Linux\n- Windows\n' WHERE id=180;
            UPDATE custom_fields SET name='Build <tag>',field_format='text' WHERE id=171;
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value)
                VALUES('Issue',1,171,'</textarea><b>'),('Issue',1,180,'Linux');
            INSERT INTO workflows VALUES('WorkflowPermission',9,1,1,0,0,0,'171','readonly');
            INSERT INTO workflows VALUES('WorkflowPermission',9,1,1,0,0,0,'181','required');
        """)
        path = "/issues/1/edit"
        async with self._issue_editor_client() as client:
            page = await client.get(path, headers=key)
            self.assertIn("Build &lt;tag&gt;", page.text)
            self.assertIn("&lt;/textarea&gt;&lt;b&gt;", page.text)
            self.assertIn('name="issue[custom_field_values][180][]" multiple', page.text)
            self.assertIn('value="Linux" selected', page.text)
            self.assertNotIn('>Obsolete</option>', page.text)
            draft = await client.get(path + "?lock_version=0&status_id=1", headers=oauth)
            self.assertNotIn('id="issue_custom_field_values_171"', draft.text)
            self.assertIn('name="issue[custom_field_values][181]" required', draft.text)
            for fid, value in (("171", "new"), ("182", "8"), ("184", "11"), ("183", "23")):
                payload = {"issue": {"lock_version": 0, "status_id": 1, "custom_field_values": {fid: value}}}
                self.assertEqual(403, (await client.post(path, headers=oauth, json=payload)).status_code, fid)
            attrs = {"lock_version": 0, "status_id": 1, "custom_field_values": {"180": []}}
            self.assertEqual(422, (await client.post(path, headers=key, json={"issue": attrs})).status_code)
            data = {"issue[lock_version]": "0", "issue[custom_field_values][180][]": ["Windows", "Linux"]}
            self.assertEqual(204, (await client.post(path, headers=key, data=data)).status_code)
            query = "SELECT value FROM custom_values WHERE customized_id=1 AND custom_field_id=180 ORDER BY value"
            self.assertEqual([("Linux",), ("Windows",)], self.db.execute(query).fetchall())
            attrs.update(lock_version=1)
            attrs["custom_field_values"].update({"181": "0", "182": "7", "184": "9"})
            self.assertEqual(204, (await client.post(path, headers=oauth, json={"issue": attrs})).status_code)
            self.assertEqual([("",)], self.db.execute(query).fetchall())

    async def test_issue_editor_parent_changes(self):
        oauth, key, _ = self._tree_credentials()
        path = "/issues/1/edit"
        self.db.executescript("UPDATE issues SET is_private=1 WHERE id=2;")
        async with self._issue_editor_client() as client:
            self.assertIn('id="issue_parent_issue_id"', (await client.get(path, headers=oauth)).text)
            for parent in (1, 2, 3):
                payload = {"issue": {"parent_issue_id": parent, "lock_version": 0}}
                self.assertEqual(422, (await client.post(path, headers=key, json=payload)).status_code)
            self.db.executescript("UPDATE settings SET value='system' WHERE name='cross_project_subtasks';")
            data = {"issue[lock_version]": "0", "issue[parent_issue_id]": "#3"}
            self.assertEqual(204, (await client.post(path, headers=key, data=data)).status_code)
            self.assertIn('name="issue[parent_issue_id]" value="3"', (await client.get(path, headers=key)).text)
            data.update({"issue[lock_version]": "1", "issue[parent_issue_id]": ""})
            self.assertEqual(204, (await client.post(path, headers=key, data=data)).status_code)
            self.assertEqual((None, 1, 1, 2), self.db.execute(
                "SELECT parent_id,root_id,lft,rgt FROM issues WHERE id=1").fetchone())

    async def test_issue_editor_notes_only_lock_and_revoked_privacy(self):
        oauth, key, _ = self._update_credentials()
        path = "/issues/1/edit"
        data = {"issue": {"lock_version": 0, "notes": "For reviewers", "private_notes": True}}
        self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues add_issue_notes set_notes_private';")
        async with self._issue_editor_client() as client:
            page = await client.get(path, headers=oauth)
            self.assertIn('id="issue_private_notes"', page.text)
            self.assertNotIn('id="issue_subject"', page.text)
            self.assertNotIn('id="issue_description"', page.text)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues add_issue_notes';")
            self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)
            self.assertEqual(403, (await client.post(path, headers=oauth, json={
                "issue": {"lock_version": 0, "subject": "Not allowed"}})).status_code)
            self.assertEqual(400, (await client.post(path, headers=key, json={"issue": {"notes": "No lock"}})).status_code)
            self.assertEqual(204, (await client.post(path, headers=key, json=data)).status_code)
            data["issue"].pop("private_notes")
            self.assertEqual(409, (await client.post(path, headers=oauth, json=data)).status_code)
            self.assertEqual([("For reviewers", 1)], self.db.execute(
                "SELECT notes,private_notes FROM journals WHERE id>4").fetchall())
            self.assertEqual(204, (await client.post(path, headers=oauth, data={
                "issue[notes]": "Public reply", "issue[lock_version]": "1"})).status_code)
            self.assertEqual(("Public reply", 0), self.db.execute(
                "SELECT notes,private_notes FROM journals ORDER BY id DESC LIMIT 1").fetchone())

    async def test_issue_editor_preview_file_scope_and_save(self):
        oauth, key = self._wiki_issue_credentials()
        root = self.path.parent / "files"
        self.db.executescript("""
            UPDATE oauth_access_tokens SET scopes=scopes || ' view_issues edit_issues add_issue_notes';
            UPDATE attachments SET filename='plan.png' WHERE id=1;
            UPDATE wiki_contents SET text='**Included**' WHERE page_id=2;
        """)
        path = "/issues/preview?issue_id=1&project_id=cookbook"
        async with self._issue_editor_client(wiki_mode="oauth", files=root, download_mode="oauth",
                                             attachment_write_mode="oauth+api-key", thumbnails="images") as client:
            upload = await self._binary(client, oauth, b"draft", "draft.png")
            data = {"text": "**Test** #1 [[abc]] {{include(abc)}} ![Plan](plan.png) ![New](draft.png)",
                    "uploads": [{"token": upload["token"]}]}
            result = await client.post(path, headers=oauth, json=data)
            self.assertEqual(200, result.status_code)
            for part in ('<strong>Test</strong>', 'href="/issues/1"', '<strong>Included</strong>',
                         'src="/attachments/download/1/plan.png"', f'src="/attachments/download/{upload["id"]}"'):
                self.assertIn(part, result.text)
            self.assertNotIn(upload["token"], result.text)
            hidden = await client.put(path, headers=key, json=data)
            self.assertNotIn("Included", hidden.text)
            self.assertNotIn("/attachments/", hidden.text)
            omitted = await client.patch(path, headers=oauth, json=dict(data, deleted_attachment_ids=[1]))
            self.assertNotIn("/attachments/download/1/", omitted.text)
            self.assertEqual(400, (await client.post(path.replace("cookbook", "private"), headers=oauth, json=data)).status_code)
            self.assertEqual(400, (await client.post(path, headers=oauth, json={"text": "x" * 49153})).status_code)
            self.assertIn("empty-preview", (await client.post(path, headers=key, data={"text": " "})).text)
            self.assertEqual((None,), self.db.execute(
                "SELECT container_type FROM attachments WHERE id=?", (upload["id"],)).fetchone())
            self.assertEqual(4, self.db.execute("SELECT count(*) FROM journals").fetchone()[0])
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_webhook_deliveries").fetchone())
            other = await self._binary(client, key, b"another", "other.png")
            with self.db:
                self.db.execute("UPDATE attachments SET author_id=23 WHERE id=?", (other["id"],))
            self.assertEqual(400, (await client.post(path, headers=oauth, json={
                "text": "Test", "uploads": [{"token": other["token"]}]})).status_code)
            attrs = {"lock_version": 0, "uploads": data["uploads"], "description": "![New](draft.png)"}
            self.assertEqual(204, (await client.post("/issues/1/edit", headers=oauth, json={"issue": attrs})).status_code)
            self.assertEqual(("Issue", 1), self.db.execute(
                "SELECT container_type,container_id FROM attachments WHERE id=?", (upload["id"],)).fetchone())
            self.assertIn(f'src="/attachments/download/{upload["id"]}/draft.png"',
                          (await client.get("/issues/1", headers=oauth)).text)

            remove = {"issue": {"lock_version": 1, "deleted_attachment_ids": [upload["id"]]}}
            self.assertEqual(204, (await client.post("/issues/1/edit", headers=oauth, json=remove)).status_code)
            self.assertIsNone(self.db.execute("SELECT id FROM attachments WHERE id=?", (upload["id"],)).fetchone())

    async def test_issue_editor_notifies_with_long_description_and_preserves_api_limit(self):
        oauth, _, _ = self._update_credentials()
        before = "Before " + "a" * 5000
        after = "After " + "b" * 5000
        with self.db:
            self.db.execute("UPDATE issues SET description=? WHERE id=1", (before,))
        async with self._issue_editor_client() as client:
            self.assertIn(before, (await client.get("/issues/1/edit", headers=oauth)).text)
            data = {"issue": {"lock_version": 0, "description": after}}
            saved = await client.post("/issues/1/edit", headers=oauth, json=data)
            self.assertEqual(204, saved.status_code)
            event = json.loads(self.db.execute(
                "SELECT payload FROM python_webhook_deliveries WHERE event='issue.updated'").fetchone()[0])
            self.assertEqual(after, event["data"]["issue"]["description"])
            changes = event["data"]["journal"]["details"]
            self.assertIn((before, after), [(change["old_value"], change["value"]) for change in changes])
            self.assertEqual(503, (await client.get("/issues/1.json", headers=oauth)).status_code)
            self.assertIn(after, (await client.get("/issues/1", headers=oauth)).text)
            data["issue"].update(lock_version=1, description="c" * 8193)
            self.assertEqual(400, (await client.post("/issues/1/edit", headers=oauth, json=data)).status_code)

    async def test_issue_editor_workflow_and_atomic_time_entry(self):
        oauth, key, _ = self._issue_log_credentials()
        path = "/issues/1/edit"
        self.db.executescript("""
            INSERT INTO workflows VALUES('WorkflowPermission',9,1,1,0,0,0,'subject','readonly');
            INSERT INTO issue_board_limits VALUES(1,1,1);
        """)
        async with self._issue_editor_client(time_entry_write_mode="oauth") as client:
            self.assertIn('id="log_time"', (await client.get(path, headers=oauth)).text)
            self.assertNotIn('id="log_time"', (await client.get(path, headers=key)).text)
            attrs = {"lock_version": 0, "status_id": 1, "subject": "Will be read only"}
            payload = {"issue": attrs, "time_entry": {"hours": "30m"}}
            self.assertEqual(403, (await client.post(path, headers=oauth, json=payload)).status_code)
            attrs.pop("subject")
            self.assertEqual(422, (await client.post(path, headers=oauth, json=payload)).status_code)
            self.db.executescript("UPDATE issue_board_limits SET maximum_issues=2;")
            self.assertIsNone(self.db.execute("SELECT id FROM time_entries WHERE id>6").fetchone())
            attrs.update(description="none", category_id=1, done_ratio=80, estimated_hours="3h", notes="Reviewed")
            self.assertEqual(204, (await client.post(path, headers=oauth, json=payload)).status_code)
            self.assertEqual((1, "none", 1, 80, 3), self.db.execute(
                "SELECT status_id,description,category_id,done_ratio,estimated_hours FROM issues WHERE id=1").fetchone())
            self.assertEqual([(1, 0.5)], self.db.execute("SELECT issue_id,hours FROM time_entries WHERE id>6").fetchall())
            self.assertNotIn('id="issue_subject"', (await client.get(path, headers=oauth)).text)
            self.assertEqual(409, (await client.post(path, headers=oauth, json=payload)).status_code)
            self.assertEqual(1, self.db.execute("SELECT count(*) FROM time_entries WHERE id>6").fetchone()[0])

    async def test_issue_update_parent_visibility_policy_and_cycles(self):
        oauth, key, _ = self._tree_credentials()
        self.db.executescript("""
            UPDATE issues SET is_private=1 WHERE id=2;
            UPDATE oauth_access_tokens SET scopes='view_issues edit_issues';
        """)
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            path = "/issues/1.json"
            data = {"issue": {"parent_issue_id": 3}}
            self.assertEqual(204, (await client.put(path, headers=oauth, json=data)).status_code)
            self.assertIsNone(self.db.execute("SELECT parent_id FROM issues WHERE id=1").fetchone()[0])
            for parent in (1, 2, 3, 5, "bad", 999):
                result = await client.patch(path, headers=key, json={"issue": {"parent_issue_id": parent}})
                self.assertEqual(422, result.status_code, parent)
            self.db.executescript("UPDATE settings SET value='system' WHERE name='cross_project_subtasks';")
            self.assertEqual(204, (await client.put(path, headers=key, json=data)).status_code)
            self.assertEqual((3, 3, 2, 3), self.db.execute(
                "SELECT parent_id,root_id,lft,rgt FROM issues WHERE id=1").fetchone())
            cycle = {"issue": {"parent_issue_id": 1}}
            self.assertEqual(403, (await client.put("/issues/3.json", headers=key, json=cycle)).status_code)
            self.db.executescript("INSERT INTO member_roles VALUES(5,9,11,NULL);")
            self.assertEqual(422, (await client.put("/issues/3.json", headers=key, json=cycle)).status_code)
            self.assertEqual(204, (await client.put(path, headers=key, data={"issue[parent_issue_id]": ""})).status_code)
            self.assertEqual((None, 1, 1, 2), self.db.execute(
                "SELECT parent_id,root_id,lft,rgt FROM issues WHERE id=1").fetchone())

    def test_issue_update_schedule_date_formats_use_bundled_locales(self):
        day = "2026-12-02"
        for pattern in ("", "%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y", "%m/%d/%Y",
                        "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y"):
            self.db.execute("DELETE FROM settings WHERE name='date_format'")
            self.db.execute("INSERT INTO settings VALUES('date_format',?)", (pattern,))
            for locale in LOCALES:
                with self.subTest(locale=locale, pattern=pattern):
                    rendered = format_date(self.db, locale, day)
                    self.assertIn("2026", rendered)
                    self.assertNotIn("%", rendered)
        self.assertEqual("Decembro 02, 2026", format_date(self.db, "gl", day))

    async def test_issue_update_schedule_uses_working_duration_and_journals_each_successor(self):
        oauth, key, _ = self._tree_credentials()
        self.db.executescript("""
            UPDATE issues SET status_id=2,tracker_id=1,assigned_to_id=NULL WHERE id=5;
            UPDATE issues SET start_date='2026-12-17',due_date='2026-12-21' WHERE id=2;
            INSERT INTO issue_relations VALUES(1,1,2,'precedes',1),(2,2,5,'precedes',0);
        """)
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            data = {"issue": {"due_date": "2026-12-18", "notes": "Delay"}}
            self.assertEqual(204, (await client.patch("/issues/1.json", headers=oauth, json=data)).status_code)
            early = {"issue": {"start_date": "2026-12-21"}}
            result = await client.put("/issues/2.xml", headers=key, json=early)
            self.assertEqual(422, result.status_code)
            self.assertIn("12/22/2026", result.text)
            self.db.executescript("UPDATE users SET language='ja' WHERE id=21;")
            result = await client.patch("/issues/2.json", headers=oauth, json=early)
            self.assertEqual(422, result.status_code)
            self.assertIn("2026/12/22", result.json()["errors"][0])
        self.assertEqual([(2, "2026-12-22", "2026-12-24", 1), (5, "2026-12-25", "2026-12-25", 1)], self.db.execute(
            "SELECT id,start_date,due_date,lock_version FROM issues WHERE id IN (2,5) ORDER BY id").fetchall())
        self.assertEqual([(5, ""), (2, ""), (1, "Delay")], self.db.execute(
            "SELECT journalized_id,notes FROM journals WHERE id>4 ORDER BY id").fetchall())
        events = [json.loads(row[0])["data"] for row in self.db.execute(
            "SELECT payload FROM python_webhook_deliveries ORDER BY id")]
        self.assertEqual([(1, 7), (2, 6), (5, 5)], [(e["issue"]["id"], e["journal"]["id"]) for e in events])

    async def test_issue_update_schedule_independent_parent_and_custom_weekend(self):
        oauth, _, _ = self._tree_credentials()
        self.db.executescript("""
            UPDATE issues SET rgt=4 WHERE id=2;
            UPDATE issues SET parent_id=2,root_id=2,lft=2,rgt=3 WHERE id=5;
            INSERT INTO settings VALUES('parent_issue_dates','independent'),
                ('non_working_week_days','---\n- ''5''\n- ''6''\n');
            INSERT INTO issue_relations VALUES(1,1,2,'precedes',0);
        """)
        async with self._account_client(issue_update_mode="oauth") as client:
            data = {"issue": {"due_date": "2026-12-17"}}
            self.assertEqual(204, (await client.patch("/issues/1.json", headers=oauth, json=data)).status_code)
            self.assertEqual([("2026-12-20", "2026-12-20"), (None, None)], self.db.execute(
                "SELECT start_date,due_date FROM issues WHERE id IN (2,5) ORDER BY id").fetchall())
            early = {"issue": {"start_date": "2026-12-16"}}
            self.assertEqual(204, (await client.patch("/issues/5.json", headers=oauth, json=early)).status_code)

    async def test_issue_update_schedule_rolls_back_queue_failure_and_bad_graph(self):
        oauth, _, _ = self._tree_credentials()
        self.db.executescript("""
            INSERT INTO issue_relations VALUES(1,1,2,'precedes',0),(2,2,1,'precedes',0);
        """)
        async with self._account_client(issue_update_mode="oauth") as client:
            for setup in ("", "DELETE FROM issue_relations WHERE id=2; UPDATE issue_relations SET delay='bad';",
                          "UPDATE issue_relations SET delay=0; DROP TABLE python_webhook_deliveries;"):
                self.db.executescript(setup)
                before = list(self.db.iterdump())
                result = await client.patch("/issues/1.json", headers=oauth, json={"issue": {"due_date": "2026-12-18"}})
                self.assertEqual(503, result.status_code)
                self.assertEqual(before, list(self.db.iterdump()))

    async def test_issue_update_manual_parent_fields_and_invalid_bounds(self):
        oauth, _, _ = self._tree_credentials()
        self.db.executescript("""
            INSERT INTO settings VALUES('parent_issue_dates','independent'),('parent_issue_priority','independent'),
                                       ('parent_issue_done_ratio','independent');
            UPDATE issues SET start_date='2026-06-01',done_ratio=70,priority_id=9 WHERE id=1;
            UPDATE issues SET rgt=6 WHERE id=1;
        """)
        async with self._account_client(issue_update_mode="oauth") as client:
            attrs = {"issue": {"parent_issue_id": 1, "done_ratio": 10, "priority_id": 8, "start_date": "2026-07-04"}}
            self.assertEqual(503, (await client.patch("/issues/2.json", headers=oauth, json=attrs)).status_code)
            self.assertEqual((None, 2, 0), self.db.execute(
                "SELECT parent_id,root_id,lock_version FROM issues WHERE id=2").fetchone())
            self.db.executescript("UPDATE issues SET rgt=2 WHERE id=1;")
            self.assertEqual(204, (await client.patch("/issues/2.json", headers=oauth, json=attrs)).status_code)
            sql = "SELECT start_date,done_ratio,priority_id FROM issues WHERE id=1"
            self.assertEqual(("2026-06-01", 70, 9), self.db.execute(sql).fetchone())
            self.assertEqual(204, (await client.patch("/issues/1.json", headers=oauth,
                                                     json={"issue": {"done_ratio": 88}})).status_code)
            self.assertEqual(("2026-06-01", 88, 9), self.db.execute(sql).fetchone())

    async def test_issue_update_rejects_parent_dependency_cycles_in_both_directions(self):
        _, key, _ = self._tree_credentials()
        self.db.executescript("""
            UPDATE issues SET status_id=2,tracker_id=1 WHERE id=5;
            INSERT INTO issue_relations VALUES(1,1,2,'precedes',1),(2,2,5,'precedes',1);
        """)
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            for child, parent in ((1, 5), (5, 1)):
                result = await client.patch(f"/issues/{child}.json", headers=key,
                                            json={"issue": {"parent_issue_id": parent}})
                self.assertEqual(422, result.status_code)
                self.assertEqual(["Parent task is invalid"], result.json()["errors"])

    async def test_issue_update_concurrent_parent_changes_preserve_complete_tree(self):
        oauth, key, _ = self._tree_credentials()
        self.db.executescript("""
            UPDATE issues SET status_id=2, tracker_id=1 WHERE id=5;
            UPDATE settings SET value='0' WHERE name='webhooks_enabled';
        """)
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            results = await asyncio.gather(*(client.patch(
                "/issues/1.json", headers=headers, json={"issue": {"parent_issue_id": parent, "lock_version": 0}}
            ) for headers, parent in ((oauth, 2), (key, 5))))
            self.assertEqual([204, 422], sorted(r.status_code for r in results))
        parent = self.db.execute("SELECT parent_id FROM issues WHERE id=1").fetchone()[0]
        self.assertIn(parent, (2, 5))
        self.assertEqual([(parent, 1, 4), (1, 2, 3)], self.db.execute(
            "SELECT id,lft,rgt FROM issues WHERE root_id=? ORDER BY lft", (parent,)).fetchall())
        self.assertEqual((1,), self.db.execute("SELECT count(*) FROM journal_details WHERE prop_key='child_id'").fetchone())

    async def test_issue_create_parent_queue_failure_reverts_all_changes(self):
        oauth, _, _ = self._tree_credentials()
        self.db.executescript("DROP TABLE python_webhook_deliveries;")
        snapshot = list(self.db.iterdump())
        async with self._account_client(issue_write_mode="oauth") as client:
            data = {"issue": {"project_id": 1, "parent_issue_id": 1, "subject": "Rollback", "done_ratio": 90}}
            self.assertEqual(503, (await client.post("/issues.json", headers=oauth, json=data)).status_code)
        self.assertEqual(snapshot, list(self.db.iterdump()))

    def _move_credentials(self):
        credentials = self._update_credentials()
        self.db.executescript("""
            DELETE FROM custom_values WHERE customized_type='Issue' AND custom_field_id=10;
            INSERT INTO projects_trackers VALUES(2,2),(1,2);
            UPDATE trackers SET default_status_id=2 WHERE id=2;
            INSERT INTO member_roles VALUES(5,9,11,NULL);
            UPDATE oauth_access_tokens SET scopes='view_issues edit_issues add_issues add_issue_notes';
            UPDATE issues SET category_id=1,assigned_to_id=23 WHERE id=1;
            INSERT INTO issue_categories VALUES(3,2,'Feature',NULL);
            INSERT INTO custom_fields(id,position,type,name,visible,multiple,is_for_all,default_value)
                VALUES(173,3,'IssueCustomField','Component',1,0,1,'web');
            INSERT INTO custom_fields_trackers VALUES(173,2),(172,2);
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value)
                VALUES('Issue',1,51,NULL),('Issue',1,171,'before'),('Issue',1,172,'keep');
            CREATE TABLE issue_sprint_assignments(issue_id INTEGER,project_sprint_id INTEGER);
            INSERT INTO issue_sprint_assignments VALUES(1,3),(2,4);
            CREATE TABLE git_host_change_request_issue_links(
                issue_id INTEGER,project_id INTEGER,version INTEGER,active INTEGER,last_move_version INTEGER,updated_at TEXT
            );
            INSERT INTO git_host_change_request_issue_links VALUES
                (1,1,7,1,0,NULL),(1,2,9,1,0,NULL),(1,3,2,1,0,NULL),(2,1,1,1,0,NULL);
        """)
        return credentials

    def _subtree_credentials(self):
        credentials = self._move_credentials()
        self.db.executescript("""
            INSERT INTO projects_trackers VALUES(2,1);
            UPDATE issues SET rgt=6 WHERE id=1;
            UPDATE issues SET root_id=1,parent_id=1,lft=2,rgt=5,category_id=1 WHERE id=2;
            UPDATE issues SET root_id=1,parent_id=2,lft=3,rgt=4,status_id=2 WHERE id=5;
            DELETE FROM custom_values WHERE customized_type='Issue' AND customized_id IN (2,5);
            DELETE FROM issue_relations;
        """)
        return credentials

    async def test_issue_update_subtree_moves_once_including_private_children(self):
        oauth, key, _ = self._subtree_credentials()
        data = {"issue": {"project_id": 2, "lock_version": 0}}
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            results = await asyncio.gather(*(client.patch("/issues/1.json", headers=h, json=data) for h in (key, oauth)))
            self.assertEqual([204, 422], sorted(r.status_code for r in results))
        self.assertEqual([(1, 2, 1, 3, 1), (2, 2, 1, 3, 1), (5, 2, 2, 3, 1)], self.db.execute(
            "SELECT id,project_id,tracker_id,category_id,lock_version FROM issues WHERE root_id=1 ORDER BY lft").fetchall())
        self.assertEqual([(1, 2), (2, 2), (5, 2)], self.db.execute(
            "SELECT issue_id,project_id FROM time_entries ORDER BY issue_id").fetchall())
        self.assertEqual([], self.db.execute("SELECT * FROM issue_sprint_assignments").fetchall())
        self.assertEqual((0, 1), self.db.execute(
            "SELECT active,last_move_version FROM git_host_change_request_issue_links WHERE issue_id=2").fetchone())
        self.assertEqual([(1,)], self.db.execute("SELECT journalized_id FROM journals WHERE id>4").fetchall())

    async def test_issue_update_subtree_rejection_and_late_queue_failure_are_atomic(self):
        oauth, _, _ = self._subtree_credentials()
        self.db.executescript("INSERT INTO issue_board_limits VALUES(2,2,3);")
        data = {"issue": {"project_id": 2}}
        async with self._account_client(issue_update_mode="oauth") as client:
            before = list(self.db.iterdump())
            response = await client.patch("/issues/1.json", headers=oauth, json=data)
            self.assertEqual(422, response.status_code)
            self.assertIn("Subtask #5", response.json()["errors"][0])
            self.assertEqual(before, list(self.db.iterdump()))
            self.db.executescript("""
                DELETE FROM issue_board_limits;
                DELETE FROM projects_trackers WHERE project_id=2 AND tracker_id=2;
            """)
            before = list(self.db.iterdump())
            response = await client.put("/issues/1.xml", headers=oauth, json=data)
            self.assertEqual(422, response.status_code)
            self.assertIn("Tracker is not included in the list", response.text)
            self.assertEqual(before, list(self.db.iterdump()))
            self.db.executescript("""
                INSERT INTO projects_trackers VALUES(2,2);
                INSERT INTO projects_webhooks VALUES(2,3);
                DROP TABLE python_webhook_deliveries;
            """)
            before = list(self.db.iterdump())
            self.assertEqual(503, (await client.put("/issues/1.xml", headers=oauth, json=data)).status_code)
            self.assertEqual(before, list(self.db.iterdump()))

    async def test_issue_update_move_callbacks_defaults_and_history(self):
        oauth, _, _ = self._move_credentials()
        async with self._account_client(issue_update_mode="oauth") as client:
            moved = {"issue": {"project_id": "private", "category_id": "1", "notes": "Transferred"}}
            self.assertEqual(204, (await client.patch("/issues/1.json", headers=oauth, json=moved)).status_code)
        self.assertEqual((2, 2, 2, 3, None, 23, 1), self.db.execute("""
            SELECT project_id,tracker_id,status_id,category_id,fixed_version_id,assigned_to_id,lock_version
            FROM issues WHERE id=1""").fetchone())
        self.assertEqual([(172, "keep"), (173, "web")], self.db.execute(
            "SELECT custom_field_id,value FROM custom_values WHERE customized_type='Issue' AND customized_id=1 "
            "ORDER BY custom_field_id").fetchall())
        self.assertEqual([("171", "before", None), ("173", None, "web")], self.db.execute(
            "SELECT prop_key,old_value,value FROM journal_details WHERE property='cf' AND journal_id=5 ORDER BY id").fetchall())
        self.assertEqual([(2, 4)], self.db.execute("SELECT * FROM issue_sprint_assignments").fetchall())
        self.assertEqual([(1, 0, 7), (2, 0, 9), (3, 1, 0)], self.db.execute(
            "SELECT project_id,active,last_move_version FROM git_host_change_request_issue_links WHERE issue_id=1 "
            "ORDER BY project_id").fetchall())
        self.assertEqual((1, 0), self.db.execute(
            "SELECT active,last_move_version FROM git_host_change_request_issue_links WHERE issue_id=2").fetchone())
        self.assertEqual([(2,)], self.db.execute("SELECT project_id FROM time_entries WHERE issue_id=1").fetchall())
        self.assertEqual([], self.db.execute("SELECT id FROM issue_relations").fetchall())
        self.assertEqual([], self.db.execute("SELECT id FROM python_webhook_deliveries").fetchall())

    async def test_issue_update_move_lock_survives_destination_without_edit_permission(self):
        _, key, _ = self._move_credentials()
        self.db.executescript("""
            DELETE FROM member_roles WHERE member_id=5 AND role_id=9;
            UPDATE roles SET permissions=permissions || '- :add_issues\n' WHERE id=8;
        """)
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            data = {"issue": {"project_id": 2, "subject": "Ignored", "lock_version": 9}}
            self.assertEqual(422, (await client.put("/issues/1.json", headers=key, json=data)).status_code)
            data["issue"]["lock_version"] = 0
            self.assertEqual(204, (await client.put("/issues/1.json", headers=key, json=data)).status_code)
        self.assertEqual((2, 1, "Lunch & dinner"), self.db.execute(
            "SELECT project_id,lock_version,subject FROM issues WHERE id=1").fetchone())

    async def test_issue_update_move_capacity_and_late_failure_roll_back(self):
        oauth, key, _ = self._move_credentials()
        self.db.executescript("""
            INSERT INTO issue_board_limits VALUES(2,2,1);
            UPDATE issues SET is_private=1 WHERE id=3;
        """)
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            data = {"issue": {"project_id": 2, "lock_version": 0}}
            url = "/issues/1.xml"
            self.assertEqual(422, (await client.patch(url, headers=oauth, json=data)).status_code)
            self.db.executescript("""
                DELETE FROM issue_board_limits;
                INSERT INTO projects_webhooks VALUES(2,3);
                DROP TABLE python_webhook_deliveries;
            """)
            self.assertEqual(503, (await client.put(url, headers=key, json=data)).status_code)
        self.assertEqual((1, 1, 0), self.db.execute(
            "SELECT project_id,tracker_id,lock_version FROM issues WHERE id=1").fetchone())
        self.assertEqual((1,), self.db.execute("SELECT project_id FROM time_entries WHERE issue_id=1").fetchone())
        self.assertEqual((3,), self.db.execute("SELECT count(*) FROM issue_relations").fetchone())
        self.assertEqual((2,), self.db.execute("SELECT count(*) FROM issue_sprint_assignments").fetchone())
        self.assertEqual((4,), self.db.execute("SELECT sum(active) FROM git_host_change_request_issue_links").fetchone())
        self.assertEqual((4,), self.db.execute("SELECT max(id) FROM journals").fetchone())

    async def test_issue_update_move_scopes_shared_version_and_concurrent_requests(self):
        oauth, key, _ = self._move_credentials()
        self.db.executescript("""
            INSERT INTO settings VALUES('cross_project_issue_relations','1');
            UPDATE issues SET fixed_version_id=10 WHERE id=1;
            UPDATE versions SET project_id=4,status='closed' WHERE id=10;
            UPDATE oauth_access_tokens SET scopes='view_issues edit_issues';
        """)
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            path = "/issues/1.json"
            data = {"issue": {"project_id": 2, "tracker_id": 2, "lock_version": 0}}
            self.assertEqual(204, (await client.put(path, headers=oauth, json=data)).status_code)
            self.assertEqual((1, 1, 0), self.db.execute(
                "SELECT project_id,tracker_id,lock_version FROM issues WHERE id=1").fetchone())
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues edit_issues add_issues';")
            results = await asyncio.gather(*(client.patch(path, headers=cred, json=data) for cred in (key, oauth)))
            self.assertEqual([204, 422], sorted(r.status_code for r in results))
        self.assertEqual((2, 2, 10, 1), self.db.execute(
            "SELECT project_id,tracker_id,fixed_version_id,lock_version FROM issues WHERE id=1").fetchone())
        self.assertEqual((3,), self.db.execute("SELECT count(*) FROM issue_relations").fetchone())

    async def test_issue_update_tracker_only_scoped_workflow_and_move_guard(self):
        oauth, _, _ = self._move_credentials()
        self.db.executescript("""
            UPDATE trackers SET default_status_id=1 WHERE id=2;
            UPDATE roles SET settings='---\npermissions_all_trackers:\n  add_issues: ''0''\npermissions_tracker_ids:\n  add_issues:\n  - 1\n' WHERE id=9;
            INSERT INTO workflows VALUES('WorkflowTransition',9,2,1,2,1,0,NULL,NULL);
        """)
        async with self._account_client(issue_update_mode="oauth") as client:
            url = "/issues/1.json"
            data = {"issue": {"tracker_id": 2, "status_id": 2}}
            self.assertEqual(204, (await client.patch(url, headers=oauth, json=data)).status_code)
            self.assertEqual((1,), self.db.execute("SELECT tracker_id FROM issues WHERE id=1").fetchone())
            self.db.executescript("UPDATE roles SET settings=NULL WHERE id=9; UPDATE issues SET rgt=4 WHERE id=1;")
            self.assertEqual(503, (await client.patch(url, headers=oauth, json=data)).status_code)
            self.db.executescript("UPDATE issues SET rgt=2 WHERE id=1;")
            self.assertEqual(204, (await client.patch(url, headers=oauth, json=data)).status_code)
        self.assertEqual((1, 2, 2), self.db.execute(
            "SELECT project_id,tracker_id,status_id FROM issues WHERE id=1").fetchone())
        self.assertEqual((2,), self.db.execute("SELECT count(*) FROM issue_sprint_assignments").fetchone())
        self.assertEqual((4,), self.db.execute("SELECT sum(active) FROM git_host_change_request_issue_links").fetchone())

    async def test_issue_update_permissions_notes_and_tracker_scope(self):
        oauth, key, _ = self._update_credentials()
        path = "/issues/1.json"
        data = {"issue": {"subject": "Changed", "notes": "Message"}}
        async with self._account_client(issue_write_mode="oauth+api-key") as client:
            self.assertEqual(405, (await client.patch(path, headers=key, json=data)).status_code)
        async with self._account_client(issue_update_mode="oauth") as client:
            self.assertEqual(401, (await client.put(path, json=data)).status_code)
            self.assertEqual(403, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertEqual(405, (await client.delete(path, headers=oauth)).status_code)
            self.assertEqual(405, (await client.post("/issues.json", headers=oauth, json=data)).status_code)
            self.assertEqual(404, (await client.put("/issues/99.xml", headers=oauth, json=data)).status_code)
            self.assertEqual(403, (await client.patch("/issues/2.json", headers=oauth, json=data)).status_code)
            for scopes in ("view_issues", "edit_issues", "add_issue_notes"):
                with self.db:
                    self.db.execute("UPDATE oauth_access_tokens SET scopes=?", (scopes,))
                self.assertEqual(403, (await client.put(path, headers=oauth, json=data)).status_code)
            self.db.executescript("""
                UPDATE oauth_access_tokens SET scopes='view_issues add_issue_notes edit_issues';
                UPDATE roles SET settings='---\npermissions_all_trackers:\n  edit_issues: ''0''\npermissions_tracker_ids:\n  edit_issues:\n  - 2\n' WHERE id=9;
            """)
            self.assertEqual(204, (await client.patch(path, headers=oauth, json=data)).status_code)
            self.assertEqual(("Lunch & dinner", 1), self.db.execute(
                "SELECT subject,lock_version FROM issues WHERE id=1").fetchone())
            self.assertEqual(("Message", 0), self.db.execute("SELECT notes,private_notes FROM journals WHERE id=5").fetchone())
            self.assertEqual([(21,)], self.db.execute(
                "SELECT user_id FROM watchers WHERE watchable_type='Issue'").fetchall())

    async def test_issue_update_own_edit_and_inactive_author_assignment(self):
        _, key, _ = self._update_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions='---\n- :view_issues\n- :edit_own_issues\n' WHERE id=9;
            UPDATE issues SET author_id=21,assigned_to_id=NULL WHERE id=1;
        """)
        path = "/issues/1.json"
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            edit = {"issue": {"subject": "Owned"}}
            self.assertEqual(204, (await client.patch(path, headers=key, json=edit)).status_code)
            self.db.executescript("UPDATE issues SET author_id=23 WHERE id=1;")
            edit["issue"]["subject"] = "Not owned"
            self.assertEqual(204, (await client.patch(path, headers=key, json=edit)).status_code)
            self.assertEqual(("Owned",), self.db.execute("SELECT subject FROM issues WHERE id=1").fetchone())
            self.db.executescript("""
                UPDATE roles SET permissions=permissions || '- :edit_issues\n' WHERE id=9;
                UPDATE users SET status=3 WHERE id=23;
            """)
            assign = {"issue": {"assigned_to_id": 23}}
            self.assertEqual(422, (await client.put(path, headers=key, json=assign)).status_code)
            self.db.executescript("UPDATE users SET status=1 WHERE id=23;")
            self.assertEqual(204, (await client.put(path, headers=key, json=assign)).status_code)
            self.db.executescript("UPDATE users SET status=3 WHERE id=23;")
            self.assertEqual(204, (await client.patch(path, headers=key, json=edit)).status_code)
            self.assertEqual((23,), self.db.execute("SELECT assigned_to_id FROM issues WHERE id=1").fetchone())

    async def test_issue_update_custom_field_only_advances_lock_once(self):
        oauth, _, _ = self._update_credentials()
        path = "/issues/1.json"
        async with self._account_client(issue_update_mode="oauth") as client:
            data = {"issue": {"custom_field_values": {"171": "beta"}, "lock_version": 0}}
            self.assertEqual(204, (await client.patch(path, headers=oauth, json=data)).status_code)
            self.assertEqual(422, (await client.put(path, headers=oauth, json=data)).status_code)
            data["issue"]["lock_version"] = 1
            self.assertEqual(204, (await client.patch(path, headers=oauth, json=data)).status_code)
            self.assertEqual((1,), self.db.execute("SELECT lock_version FROM issues WHERE id=1").fetchone())
            self.assertEqual([(5,)], self.db.execute("SELECT id FROM journals WHERE id>=5").fetchall())

    def _issue_log_credentials(self):
        credentials = self._update_credentials()
        self.db.executescript(TIME_ENTRIES + """
            ALTER TABLE time_entries ADD COLUMN tyear INTEGER;
            ALTER TABLE time_entries ADD COLUMN tmonth INTEGER;
            ALTER TABLE time_entries ADD COLUMN tweek INTEGER;
            ALTER TABLE roles ADD COLUMN default_time_entry_activity_id INTEGER;
            UPDATE roles SET permissions=permissions || '- :log_time\n- :view_time_entries\n',
                time_entries_visibility='own' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='view_issues edit_issues add_issue_notes log_time';
            UPDATE webhooks SET events='---\n- time_entry.created\n- issue.updated\n' WHERE id=3;
            INSERT INTO settings VALUES('timelog_max_hours_per_day','2'),('timelog_accept_0_hours','0');
            UPDATE custom_fields SET visible=1 WHERE id=30;
        """)
        return credentials

    async def test_issue_update_log_modes_scope_and_form_fields(self):
        oauth, key, _ = self._issue_log_credentials()
        path = "/issues/1.xml"
        payload = {"issue": {"subject": "Combined"}, "time_entry": {"hours": 1}}
        async with self._account_client(issue_update_mode="oauth+api-key", time_entry_write_mode="oauth") as client:
            self.assertEqual(400, (await client.put(path, headers=key, json=payload)).status_code)
            for invalid in ([], {"hours": 1, "issue_id": 2}, {"hours": 1, "project_id": 2}):
                body = dict(payload, time_entry=invalid)
                self.assertEqual(400, (await client.put(path, headers=oauth, json=body)).status_code)
            duplicate = "issue[notes]=dup&time_entry[hours]=1&time_entry[hours]=2"
            headers = {**oauth, "Content-Type": "application/x-www-form-urlencoded"}
            self.assertEqual(400, (await client.patch(path, headers=headers, content=duplicate)).status_code)
            self.assertEqual((0,), self.db.execute("SELECT lock_version FROM issues WHERE id=1").fetchone())
            data = {"issue[notes]": "Done", "time_entry[hours]": "35m", "time_entry[spent_on]": "2021-01-01",
                    "time_entry[custom_field_values][30]": "Internal"}
            self.assertEqual(204, (await client.patch(path, headers=oauth, data=data)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues edit_issues';")
            self.assertEqual(204, (await client.put(path, headers=oauth, json=payload)).status_code)
        self.assertEqual([("Combined",)], self.db.execute("SELECT subject FROM issues WHERE id=1").fetchall())
        self.assertEqual([(1, 1, 21, 21, 35, 2021, 1, 53)], self.db.execute(
            "SELECT issue_id,project_id,user_id,author_id,round(hours*60),tyear,tmonth,tweek FROM time_entries WHERE id>6"
        ).fetchall())
        event = json.loads(self.db.execute(
            "SELECT payload FROM python_webhook_deliveries WHERE event='time_entry.created'").fetchone()[0])
        self.assertEqual("Internal", event["data"]["time_entry"]["custom_fields"][0]["value"])
        self.db.executescript("UPDATE roles SET permissions='---\n- :use_webhooks\n' WHERE id=9;")
        self.assertEqual("skipped", webhooks.deliver_next(self.path, None))

    async def test_issue_update_log_other_worker_and_tracker_restrictions(self):
        _, key, _ = self._issue_log_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :log_time_for_other_users\n',
                settings='---\npermissions_all_trackers:\n  edit_issues: ''0''\npermissions_tracker_ids:\n  edit_issues:\n  - 2\n'
                WHERE id=9;
            UPDATE roles SET permissions=permissions || '- :log_time\n' WHERE id=8;
        """)
        data = {"issue": {"subject": "Ignored", "notes": "On behalf"},
                "time_entry": {"user_id": 23, "hours": 1, "author_id": 23}}
        async with self._account_client(issue_update_mode="oauth+api-key", time_entry_write_mode="oauth+api-key") as client:
            self.assertEqual(204, (await client.patch("/issues/1.json", headers=key, json=data)).status_code)
        self.assertEqual(("Lunch & dinner",), self.db.execute("SELECT subject FROM issues WHERE id=1").fetchone())
        self.assertEqual([(23, 21)], self.db.execute("SELECT user_id,author_id FROM time_entries WHERE id>6").fetchall())
        self.assertEqual([("issue.updated",)], self.db.execute("SELECT event FROM python_webhook_deliveries").fetchall())

    async def test_issue_update_log_rolls_back_invalid_and_competing_entries(self):
        oauth, key, _ = self._issue_log_credentials()
        path = "/issues/1.json"
        async with self._account_client(issue_update_mode="oauth+api-key", time_entry_write_mode="oauth+api-key") as client:
            for attrs in ({"hours": 0}, {"comments": "No hours"}, {"hours": 1, "user_id": 23}, {"hours": "3h"}):
                data = {"issue": {"notes": "Reject"}, "time_entry": attrs}
                self.assertEqual(422, (await client.patch(path, headers=oauth, json=data)).status_code)
            responses = await asyncio.gather(*(
                client.put(path, headers=cred, json={"issue": {"notes": name, "subject": name},
                                                     "time_entry": {"hours": "1:30", "comments": name}})
                for cred, name in ((oauth, "First"), (key, "Second"))
            ))
            self.assertEqual([204, 422], sorted(r.status_code for r in responses))
            self.db.executescript("DROP TABLE python_issue_updates;")
            data = {"issue": {"notes": "Lost"}, "time_entry": {"hours": "10m", "custom_field_values": {"30": "Lost"}}}
            self.assertEqual(503, (await client.patch(path, headers=key, json=data)).status_code)
        subject, lock = self.db.execute("SELECT subject,lock_version FROM issues WHERE id=1").fetchone()
        self.assertEqual(1, lock)
        self.assertEqual([(subject,)], self.db.execute("SELECT notes FROM journals WHERE id>4").fetchall())
        self.assertEqual([(subject,)], self.db.execute("SELECT comments FROM time_entries WHERE id>6").fetchall())
        self.assertIsNone(self.db.execute("SELECT id FROM custom_values WHERE value='Lost'").fetchone())
        self.assertEqual([("time_entry.created",), ("issue.updated",)], self.db.execute(
            "SELECT event FROM python_webhook_deliveries ORDER BY id").fetchall())

    async def test_issue_update_only_one_concurrent_save_and_no_partial_changes(self):
        oauth, key, _ = self._update_credentials()
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            path = "/issues/1.json"
            responses = await asyncio.gather(*(
                client.patch(path, headers=cred, json={"issue": {"subject": name, "lock_version": 0, "notes": name}})
                for cred, name in ((oauth, "First"), (key, "Second"))
            ))
            self.assertEqual([204, 422], sorted(r.status_code for r in responses))
            issue = self.db.execute("SELECT subject,lock_version FROM issues WHERE id=1").fetchone()
            self.assertEqual(1, issue[1])
            self.assertEqual([(issue[0],)], self.db.execute("SELECT notes FROM journals WHERE id>4").fetchall())
            self.assertEqual(1, self.db.execute("SELECT count(*) FROM python_issue_updates").fetchone()[0])
            self.assertEqual(1, self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone()[0])
            self.db.executescript("DROP TABLE python_webhook_deliveries;")
            data = {"issue": {"notes": "Rollback", "done_ratio": 70, "custom_field_values": {"171": "testing"}}}
            self.assertEqual(503, (await client.put(path, headers=key, json=data)).status_code)
            self.assertEqual((0, 1), self.db.execute("SELECT done_ratio,lock_version FROM issues WHERE id=1").fetchone())
            self.assertEqual((5,), self.db.execute("SELECT count(*) FROM journals").fetchone())
            self.assertEqual((1,), self.db.execute("SELECT count(*) FROM python_issue_updates").fetchone())
            self.assertEqual((None,), self.db.execute("SELECT value FROM custom_values WHERE custom_field_id=171").fetchone())

    def _duplicate_credentials(self):
        credentials = self._update_credentials()
        self.db.executescript("""
            DELETE FROM issue_relations;
            UPDATE issues SET is_private=0,done_ratio=30 WHERE id IN (1,2,5);
            UPDATE issues SET status_id=2 WHERE id=5;
            INSERT INTO issue_relations VALUES(1,2,1,'duplicates',NULL),(2,5,2,'duplicates',NULL),
                (3,5,1,'duplicates',NULL);
            INSERT INTO settings VALUES('issue_done_ratio','issue_status');
        """)
        return credentials

    async def test_issue_update_duplicate_closure_serializes_and_splits_notes(self):
        oauth, key, _ = self._duplicate_credentials()
        self.db.executescript("UPDATE issue_statuses SET default_done_ratio=25 WHERE id=2;")
        attrs = {"issue": {"status_id": 1, "private_notes": True, "notes": "Internal", "lock_version": 0}}
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            results = await asyncio.gather(*(client.patch("/issues/1.json", headers=h, json=attrs) for h in (oauth, key)))
            self.assertEqual([204, 422], sorted(r.status_code for r in results))
        self.assertEqual([(1, 100, 1, 1)] * 3, self.db.execute("""
            SELECT status_id,done_ratio,lock_version,closed_on=updated_on FROM issues WHERE id IN (1,2,5)
        """).fetchall())
        self.assertEqual([(iid, note, private) for iid in (5, 2, 1) for note, private in ((None, 0), ("Internal", 1))],
                         self.db.execute("SELECT journalized_id,notes,private_notes FROM journals WHERE id>4 ORDER BY id").fetchall())
        self.assertEqual([(5,), (7,), (9,)], self.db.execute(
            "SELECT journal_id FROM journal_details WHERE journal_id>4 AND prop_key='status_id' ORDER BY id").fetchall())
        self.assertEqual([("25", "100")] * 3, self.db.execute(
            "SELECT old_value,value FROM journal_details WHERE journal_id>4 AND prop_key='done_ratio'").fetchall())
        events = [json.loads(row[0])["data"]["issue"]["id"] for row in self.db.execute(
            "SELECT payload FROM python_webhook_deliveries ORDER BY id")]
        self.assertEqual([1, 2, 5], events)

    async def test_issue_update_duplicate_closure_rollback(self):
        oauth, _, _ = self._duplicate_credentials()
        async with self._account_client(issue_update_mode="oauth") as client:
            for sql, code in (
                ("INSERT INTO issue_board_limits VALUES(1,1,2);", 422),
                ("DELETE FROM issue_board_limits; INSERT INTO issue_relations VALUES(4,1,5,'duplicates',NULL);", 503),
                ("DELETE FROM issue_relations WHERE id=4; DROP TABLE python_webhook_deliveries;", 503),
            ):
                self.db.executescript(sql)
                before = list(self.db.iterdump())
                result = await client.put("/issues/1.xml", headers=oauth, json={"issue": {"status_id": 1}})
                self.assertEqual(code, result.status_code)
                self.assertEqual(before, list(self.db.iterdump()))

    async def test_issue_update_duplicate_closure_disabled_or_wrong_direction(self):
        oauth, _, _ = self._duplicate_credentials()
        self.db.executescript("INSERT INTO settings VALUES('close_duplicate_issues','0');")
        async with self._account_client(issue_update_mode="oauth") as client:
            data = {"issue": {"status_id": 1}}
            self.assertEqual(204, (await client.patch("/issues/1.json", headers=oauth, json=data)).status_code)
            self.assertEqual([(2,), (2,)], self.db.execute("SELECT status_id FROM issues WHERE id IN (2,5)").fetchall())
            self.db.executescript("""
                UPDATE settings SET value='1' WHERE name='close_duplicate_issues';
                UPDATE issues SET status_id=2 WHERE id=1;
                UPDATE issues SET tracker_id=1 WHERE id=5;
            """)
            self.assertEqual(204, (await client.put("/issues/5.xml", headers=oauth, json=data)).status_code)
            self.assertEqual([(1, 2), (2, 2), (5, 1)], self.db.execute(
                "SELECT id,status_id FROM issues WHERE id IN (1,2,5) ORDER BY id").fetchall())

    async def test_issue_update_private_split_and_delivery_revocation(self):
        oauth, _, _ = self._update_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :view_private_notes\n- :use_webhooks\n' WHERE id=8;
            UPDATE webhooks SET user_id=23 WHERE id=3;
        """)
        async with self._account_client(issue_update_mode="oauth") as client:
            data = {"issue": {"subject": "Revised", "notes": "Restricted", "private_notes": True}}
            self.assertEqual(204, (await client.put("/issues/1.json", headers=oauth, json=data)).status_code)
        self.assertEqual([(None, 0), ("Restricted", 1)], self.db.execute(
            "SELECT notes,private_notes FROM journals WHERE id>4 ORDER BY id").fetchall())
        self.assertEqual([(5, "subject", "Revised")], self.db.execute(
            "SELECT journal_id,prop_key,value FROM journal_details WHERE journal_id>4").fetchall())
        payload = json.loads(self.db.execute("SELECT payload FROM python_webhook_deliveries").fetchone()[0])
        self.assertEqual("Restricted", payload["data"]["journal"]["notes"])
        self.assertEqual("issue.updated", payload["type"])
        self.db.executescript("UPDATE roles SET permissions='---\n- :view_issues\n- :use_webhooks\n' WHERE id=8;")
        _, email = issue_mail.updates.claim(self.path)
        self.assertNotIn("Restricted", email.get_body(("plain",)).get_content())
        self.assertIn("#change-5", email["X-Redmine-Url"])
        self.assertEqual((2, None), issue_mail.updates.claim(self.path))
        self.assertEqual("skipped", webhooks.deliver_next(self.path, None))

    async def test_issue_update_transitions_wip_blockers_and_workflow(self):
        oauth, key, _ = self._update_credentials()
        self.db.executescript("""
            INSERT INTO issue_board_limits VALUES(1,1,1);
            INSERT INTO workflows VALUES('WorkflowPermission',9,1,1,0,0,0,'description','required');
            INSERT INTO workflows VALUES('WorkflowPermission',9,1,1,0,0,0,'subject','readonly');
            INSERT INTO settings VALUES('issue_done_ratio','issue_status');
        """)
        path = "/issues/1.json"
        data = {"issue": {"status_id": 1, "subject": "Ignored", "description": "Ready"}}
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            self.assertEqual(422, (await client.patch(path, headers=oauth, json=data)).status_code)
            self.db.executescript("UPDATE issue_board_limits SET maximum_issues=2;")
            response = await client.put(path, headers=key, json={"issue": {"status_id": 1}})
            self.assertEqual(422, response.status_code)
            self.assertEqual(["Description cannot be blank"], response.json()["errors"])
            self.assertEqual(204, (await client.patch(path, headers=oauth, json=data)).status_code)
            closed = self.db.execute("SELECT status_id,subject,done_ratio,closed_on FROM issues WHERE id=1").fetchone()
            self.assertEqual((1, "Lunch & dinner", 100), closed[:3])
            self.assertIsNotNone(closed[3])
            self.assertEqual(204, (await client.put(path, headers=key, data={"issue[status_id]": 2})).status_code)
            self.db.executescript("UPDATE issue_relations SET issue_from_id=2,issue_to_id=1 WHERE id=1;")
            self.assertEqual(204, (await client.put(path, headers=key, json={"issue": {"status_id": 1}})).status_code)
            self.assertEqual((2, closed[3]), self.db.execute("SELECT status_id,closed_on FROM issues WHERE id=1").fetchone())

    async def test_issue_update_attachment_history_and_owner_checks(self):
        oauth, key, root = self._update_credentials()
        async with self._account_client(files=root, issue_update_mode="oauth+api-key",
                                        attachment_write_mode="oauth+api-key") as client:
            upload = await self._binary(client, oauth, b"report")
            iid = upload["id"]
            path = "/issues/1.xml"
            data = {"issue": {"uploads": [{"token": upload["token"], "filename": "file.txt"}]}}
            self.assertEqual(204, (await client.put(path, headers=oauth, json=data)).status_code)
            self.assertEqual(("Issue", 1), self.db.execute(
                "SELECT container_type,container_id FROM attachments WHERE id=?", (iid,)).fetchone())
            xml = (f'<issue><deleted_attachment_ids type="array"><id>{iid}</id><id>3</id></deleted_attachment_ids>'
                   '<notes>Removed</notes></issue>')
            result = await client.patch(path, headers={**key, "Content-Type": "application/xml"}, content=xml)
            self.assertEqual(204, result.status_code)
            self.assertEqual([(None, "file.txt"), ("file.txt", None)], self.db.execute(
                "SELECT old_value,value FROM journal_details WHERE property='attachment' AND prop_key=? ORDER BY id",
                (str(iid),)).fetchall())
            self.assertEqual([(3,)], self.db.execute("SELECT id FROM attachments WHERE id IN (?,3)", (iid,)).fetchall())

    def _deletion_credentials(self):
        credentials = self._subtree_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :delete_issues\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='view_issues delete_issues';
            UPDATE webhooks SET events='---\n- issue.deleted\n- issue.updated\n' WHERE id=3;
            UPDATE issues SET is_private=0 WHERE id=2;
            DELETE FROM attachments WHERE container_type='Issue';
            CREATE TABLE active_storage_attachments(record_type TEXT,record_id INTEGER);
            ALTER TABLE time_entries ADD COLUMN id INTEGER;
            UPDATE time_entries SET id=rowid;
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value)
                VALUES('TimeEntry',1,51,'entry');
            INSERT INTO watchers(watchable_type,watchable_id,user_id) VALUES('Issue',2,21);
            INSERT INTO changesets_issues VALUES(1,1),(1,5),(1,3);
            INSERT INTO reactions VALUES('Issue',2),('Journal',1),('Issue',3);
            INSERT INTO issue_relations VALUES(4,3,2,'relates',NULL);
        """)
        return credentials

    async def test_issue_bulk_delete_confirmation_checks_scope_and_stale_inventory(self):
        oauth, key, _ = self._deletion_credentials()
        self.db.executescript("""
            ALTER TABLE time_entries ADD COLUMN updated_on TEXT;
            UPDATE issues SET subject='Hidden child' WHERE id=5;
            UPDATE issues SET subject='Check <review>' WHERE id=1;
        """)
        path = "/issues/bulk_delete"
        url = path + "?ids[]=1&ids[]=2"
        headers = {**oauth, "Origin": "https://redmine.example"}
        async with self._issue_editor_client() as client:
            self.assertEqual(404, (await client.get(url, headers=oauth)).status_code)
            self.assertNotIn("Delete selected issues", (await client.get("/issues", headers=oauth)).text)
            self.assertEqual(405, (await client.delete("/issues.json?ids[]=1", headers=oauth)).status_code)
        async with self._account_client(issue_mode="oauth+api-key", issue_delete_mode="oauth") as client:
            self.assertEqual(401, (await client.get(url)).status_code)
            self.assertEqual(403, (await client.get(url, headers=key)).status_code)
            self.assertEqual(200, (await client.head(url, headers=oauth)).status_code)
            listing = await client.get("/issues", headers=oauth)
            self.assertIn('formaction="/issues/bulk_delete"', listing.text)
            self.assertNotIn("Edit selected issues", listing.text)
            page = await client.get(url, headers=oauth)
            self.assertEqual(200, page.status_code)
            self.assertIn("Check &lt;review&gt;", page.text)
            self.assertNotIn("Hidden child", page.text)
            self.assertIn("Issues to delete permanently · 3", page.text)
            self.assertIn("21.5 hours", page.text)
            revision = page.text.split('name="revision" value="')[1].split('"')[0]
            data = {"ids[]": ["1", "2"], "todo": "nullify", "revision": revision, "confirm": "1"}
            self.assertEqual(403, (await client.post(path, headers=oauth, data=data)).status_code)
            for extra in ({"confirm": "0"}, {"todo": ["nullify", "destroy"]}, {"other": "1"}):
                self.assertEqual(400, (await client.post(path, headers=headers, data={**data, **extra})).status_code)
            for change in ("UPDATE issues SET lock_version=1 WHERE id=5",
                           "UPDATE time_entries SET hours=3 WHERE id=2",
                           "INSERT INTO attachments(container_type,container_id) VALUES('Issue',5)"):
                self.db.execute(change)
                self.db.commit()
                before = list(self.db.iterdump())
                conflict = await client.post(path, headers=headers, data=data)
                self.assertEqual(409, conflict.status_code)
                self.assertIn("Nothing was deleted.", conflict.text)
                self.assertIn("/issues/bulk_delete?ids%5B%5D=1&amp;ids%5B%5D=2", conflict.text)
                self.assertEqual(before, list(self.db.iterdump()))
                page = await client.get(url, headers=oauth)
                data["revision"] = page.text.split('name="revision" value="')[1].split('"')[0]
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            self.assertEqual(403, (await client.post(path, headers=headers, data=data)).status_code)
        self.assertEqual((5,), self.db.execute("SELECT count(*) FROM issues").fetchone())

    async def test_issue_bulk_delete_reassign_and_repeat(self):
        oauth, _, _ = self._deletion_credentials()
        self.db.executescript("""
            ALTER TABLE time_entries ADD COLUMN updated_on TEXT;
            UPDATE issues SET project_id=1 WHERE id IN (3,4);
            INSERT INTO settings VALUES('timelog_required_fields','---\n- issue_id\n');
        """)
        headers = {**oauth, "Origin": "https://redmine.example"}
        async with self._account_client(issue_mode="oauth", issue_delete_mode="oauth") as client:
            page = await client.get("/issues/bulk_delete?ids[]=1&ids[]=3", headers=oauth)
            self.assertEqual(200, page.status_code)
            self.assertNotIn('value="nullify"', page.text)
            revision = page.text.split('name="revision" value="')[1].split('"')[0]
            data = {"ids[]": ["1", "3"], "revision": revision, "confirm": "1"}
            before = list(self.db.iterdump())
            for extra in ({"todo": "nullify"}, {"todo": "reassign", "reassign_to_id": "5"},
                          {"todo": "reassign", "reassign_to_id": "3"}):
                invalid = await client.post("/issues/bulk_delete", headers=headers, data={**data, **extra})
                self.assertEqual(422, invalid.status_code)
                self.assertEqual(before, list(self.db.iterdump()))
            data.update(todo="reassign", reassign_to_id="4")
            result = await client.request("DELETE", "/issues", headers=headers, data=data)
            self.assertEqual(302, result.status_code)
            self.assertEqual("/projects/1/issues", result.headers["location"])
            self.assertEqual(404, (await client.post("/issues/bulk_delete", headers=headers, data=data)).status_code)
        self.assertEqual([(4,)], self.db.execute("SELECT id FROM issues").fetchall())
        self.assertEqual([(4, 1)] * 3, self.db.execute("SELECT issue_id,project_id FROM time_entries").fetchall())

    async def test_issue_bulk_delete_api_selection_and_permission_on_covered_child(self):
        oauth, key, _ = self._deletion_credentials()
        self.db.executescript("""
            UPDATE roles SET settings='---\npermissions_all_trackers:\n  delete_issues: ''0''\npermissions_tracker_ids:\n  delete_issues:\n  - 1\n' WHERE id=9;
            UPDATE issues SET project_id=1 WHERE id=3;
        """)
        async with self._account_client(issue_delete_mode="oauth+api-key") as client:
            for url, status in (("/issues.json", 400), ("/issues.xml?ids[]=1&ids[]=1", 400),
                                ("/issues.json?ids[]=1&ids[]=5", 403), ("/issues.json?ids[]=1&ids[]=99", 404),
                                ("/issues/1.json?ids[]=3", 400), ("/projects/1/issues.xml?ids[]=1", 405)):
                self.assertEqual(status, (await client.delete(url, headers=oauth)).status_code, url)
            for ids in ([], [1, True], [1, "1"], 1, list(range(1, 102))):
                response = await client.request("DELETE", "/issues.json", headers=oauth, json={"ids": ids})
                self.assertEqual(400, response.status_code)
            self.assertEqual((5,), self.db.execute("SELECT count(*) FROM issues").fetchone())
            response = await client.request("DELETE", "/issues.xml", headers=key,
                                            json={"ids": [3, 2, 1], "todo": "nullify"})
            self.assertEqual(204, response.status_code)
        self.assertEqual([(4,)], self.db.execute("SELECT id FROM issues").fetchall())
        self.assertEqual([(None,)] * 3, self.db.execute("SELECT issue_id FROM time_entries").fetchall())
        self.assertEqual([1, 2, 5, 3], [json.loads(row[0])["data"]["issue"]["id"] for row in self.db.execute(
            "SELECT payload FROM python_webhook_deliveries ORDER BY id")])

    async def test_issue_bulk_delete_full_page_with_time_options(self):
        oauth, _, _ = self._deletion_credentials()
        self.db.executescript("""
            UPDATE settings SET value='0' WHERE name='webhooks_enabled';
            UPDATE issues SET project_id=1 WHERE id=4;
        """)
        self.db.executemany("INSERT INTO issues(id,project_id,is_private,root_id) VALUES(?,1,0,?)",
                            [(iid, iid) for iid in range(10, 109)])
        self.db.commit()
        data = {"ids[]": [1, *range(10, 109)], "todo": "reassign", "reassign_to_id": "4"}
        async with self._account_client(issue_delete_mode="oauth") as client:
            response = await client.request("DELETE", "/issues.json", headers=oauth, data=data)
            self.assertEqual(204, response.status_code)
        self.assertEqual([(3,), (4,)], self.db.execute("SELECT id FROM issues ORDER BY id").fetchall())
        self.assertEqual([(4,)] * 3, self.db.execute("SELECT issue_id FROM time_entries").fetchall())

    async def test_issue_bulk_delete_mixed_projects_global_hours_and_atomic_limits(self):
        oauth, _, _ = self._deletion_credentials()
        self.db.executescript("""
            UPDATE issues SET project_id=1 WHERE id=4;
            UPDATE time_entries SET hours=0 WHERE issue_id IN (1,2,5);
            INSERT INTO time_entries(id,issue_id,project_id,hours) VALUES(4,3,2,2);
        """)
        async with self._account_client(issue_delete_mode="oauth") as client:
            url = "/issues.json?ids[]=3&ids[]=1"
            before = list(self.db.iterdump())
            self.assertEqual(406, (await client.delete(url + "&todo=reassign&reassign_to_id=4",
                                                       headers=oauth)).status_code)
            with patch("python_core_issue_deletion.MAX_ROWS", 3):
                self.assertEqual(503, (await client.delete(url, headers=oauth)).status_code)
            with patch("python_core_webhooks.MAX_ROWS", 2):
                self.assertEqual(503, (await client.delete(url, headers=oauth)).status_code)
            self.assertEqual(before, list(self.db.iterdump()))
            self.assertEqual(204, (await client.delete(url + "&todo=nullify", headers=oauth)).status_code)
        self.assertEqual([(None,)] * 4, self.db.execute("SELECT issue_id FROM time_entries").fetchall())

    async def test_issue_bulk_delete_attachment_rollback_and_concurrent_confirmation(self):
        oauth, key, root = self._deletion_credentials()
        self.db.executescript("""
            ALTER TABLE time_entries ADD COLUMN updated_on TEXT;
            UPDATE issues SET project_id=1 WHERE id=3;
        """)
        async with self._account_client(issue_mode="oauth", issue_delete_mode="oauth", files=root,
                                        attachment_write_mode="oauth+api-key") as client:
            upload = await self._binary(client, key, b"batch file")
            filename = self._disk_file(root, upload["id"])
            self.db.execute("UPDATE attachments SET container_type='Issue',container_id=3 WHERE id=?", (upload["id"],))
            self.db.commit()
            url = "/issues/bulk_delete"
            page = await client.get(url + "?ids[]=1&ids[]=3", headers=oauth)
            self.assertIn("Attachments to remove · 1", page.text)
            revision = page.text.split('name="revision" value="')[1].split('"')[0]
            headers = {**oauth, "Origin": "https://redmine.example"}
            data = {"ids[]": ["1", "3"], "revision": revision, "confirm": "1", "todo": "destroy"}
            before = list(self.db.iterdump())
            with patch("python_core_webhooks.MAX_ROWS", 3):
                self.assertEqual(503, (await client.post(url, headers=headers, data=data)).status_code)
            self.assertEqual(before, list(self.db.iterdump()))
            self.assertEqual(b"batch file", filename.read_bytes())
            responses = await asyncio.gather(*(client.post(url, headers=headers, data=data) for _ in range(2)))
            self.assertEqual([302, 404], sorted(r.status_code for r in responses))
            self.assertFalse(filename.exists())

    async def test_issue_delete_modes_scopes_and_invalid_time_choices(self):
        oauth, key, _ = self._deletion_credentials()
        path = "/issues/1.json"
        async with self._account_client(issue_update_mode="oauth+api-key") as client:
            self.assertEqual(405, (await client.delete(path, headers=oauth)).status_code)
        async with self._account_client(issue_delete_mode="oauth") as client:
            self.assertEqual(401, (await client.delete(path)).status_code)
            self.assertEqual(403, (await client.delete(path, headers=key)).status_code)
            unsupported = await client.patch(path, headers=oauth)
            self.assertEqual(405, unsupported.status_code)
            self.assertEqual("GET, HEAD, DELETE", unsupported.headers["allow"])
            self.assertEqual(404, (await client.delete("/issues/404.xml", headers=oauth)).status_code)
            for scope in ("view_issues", "delete_issues"):
                self.db.execute("UPDATE oauth_access_tokens SET scopes=?", (scope,))
                self.db.commit()
                self.assertEqual(403, (await client.delete(path, headers=oauth)).status_code)
            self.db.executescript("""
                UPDATE oauth_access_tokens SET scopes='view_issues delete_issues';
                INSERT INTO settings VALUES('timelog_required_fields','---\n- issue_id\n');
            """)
            before = list(self.db.iterdump())
            for suffix, status in (("?todo=reassign&reassign_to_id=5", 406), ("?todo=reassign&reassign_to_id=3", 406),
                                   ("?todo=nullify", 406), ("?todo=unknown", 400), ("?todo=destroy&todo=nullify", 400)):
                self.assertEqual(status, (await client.delete(path + suffix, headers=oauth)).status_code, suffix)
                self.assertEqual(before, list(self.db.iterdump()))
            with patch("python_core_issue_deletion.MAX_RECORDS", 2):
                response = await client.delete(path + "?todo=reassign&reassign_to_id=4", headers=oauth)
                self.assertEqual(503, response.status_code)
                self.assertEqual(before, list(self.db.iterdump()))
            self.db.executescript("UPDATE issues SET root_id=2 WHERE id=2;")
            self.assertEqual(503, (await client.delete(path, headers=oauth)).status_code)

    async def test_issue_delete_time_entry_webhook_limits_and_retention(self):
        oauth, _, _ = self._deletion_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :view_time_entries\n' WHERE id=9;
            UPDATE webhooks SET events='---\n- issue.deleted\n- time_entry.deleted\n- time_entry.updated\n' WHERE id=3;
            INSERT INTO issues(id,project_id,is_private,root_id) VALUES(7,1,0,7);
            ALTER TABLE time_entries ADD COLUMN user_id INTEGER DEFAULT 21;
            ALTER TABLE time_entries ADD COLUMN activity_id INTEGER DEFAULT 1;
            ALTER TABLE time_entries ADD COLUMN comments TEXT;
            ALTER TABLE time_entries ADD COLUMN spent_on TEXT DEFAULT '2025-01-01';
            ALTER TABLE time_entries ADD COLUMN created_on TEXT DEFAULT '2025-01-01 10:00:00';
            ALTER TABLE time_entries ADD COLUMN updated_on TEXT DEFAULT '2025-01-01 10:00:00';
        """)
        baseline = sqlite3.connect(":memory:")
        self.addCleanup(baseline.close)
        self.db.backup(baseline)
        async with self._account_client(issue_delete_mode="oauth") as client:
            path = "/issues/1.json"
            before = list(self.db.iterdump())
            with patch("python_core_webhooks.MAX_ROWS", 5):
                self.assertEqual(503, (await client.delete(path, headers=oauth)).status_code)
            self.assertEqual(before, list(self.db.iterdump()))
            rejected = await client.delete(path + "?todo=reassign&reassign_to_id=4", headers=oauth)
            self.assertEqual(406, rejected.status_code)
            self.assertEqual(before, list(self.db.iterdump()))
            for suffix, target in (("?todo=nullify", None), ("?todo=reassign&reassign_to_id=7", 7)):
                self.assertEqual(204, (await client.delete(path + suffix, headers=oauth)).status_code)
                self.assertEqual([(target,)] * 3, self.db.execute("SELECT issue_id FROM time_entries").fetchall())
                self.assertEqual([("issue.deleted",)] * 3, self.db.execute("SELECT event FROM python_webhook_deliveries").fetchall())
                baseline.backup(self.db)
            self.assertEqual(204, (await client.delete(path, headers=oauth)).status_code)
            events = self.db.execute("SELECT event FROM python_webhook_deliveries ORDER BY id").fetchall()
            self.assertEqual([("issue.deleted",)] * 3 + [("time_entry.deleted",)] * 3, events)

    async def test_issue_delete_subtree_race_and_delivery_revocation(self):
        oauth, key, _ = self._deletion_credentials()
        async with self._account_client(issue_delete_mode="oauth+api-key") as client:
            results = await asyncio.gather(*(client.delete("/issues/1.json", headers=h) for h in (oauth, key)))
            self.assertEqual([204, 404], sorted(result.status_code for result in results))
        self.assertEqual([(3,), (4,)], self.db.execute("SELECT id FROM issues ORDER BY id").fetchall())
        for table in ("time_entries", "journals", "journal_details", "issue_relations", "issue_sprint_assignments",
                      "git_host_change_request_issue_links"):
            self.assertEqual([], self.db.execute(f"SELECT * FROM {table}").fetchall(), table)
        self.assertEqual([(1, 3)], self.db.execute("SELECT * FROM changesets_issues").fetchall())
        self.assertEqual([("Issue", 3)], self.db.execute(
            "SELECT * FROM reactions WHERE reactable_type IN ('Issue','Journal')").fetchall())
        self.assertEqual([], self.db.execute(
            "SELECT id FROM custom_values WHERE customized_type='TimeEntry' AND customized_id=1").fetchall())
        self.assertEqual([], self.db.execute(
            "SELECT id FROM custom_values WHERE customized_type='Issue' AND customized_id IN (1,2,5)").fetchall())
        self.assertEqual([], self.db.execute("SELECT id FROM watchers WHERE watchable_type='Issue'").fetchall())
        with patch("python_core_webhook_http.post", return_value="sent") as send:
            self.assertEqual("sent", webhooks.deliver_next(self.path, None))
            payload = json.loads(send.call_args.args[2])
            self.assertEqual("issue.deleted", payload["type"])
            self.db.executescript("UPDATE roles SET permissions='---\n- :use_webhooks\n' WHERE id IN (8,9);")
            self.assertEqual("skipped", webhooks.deliver_next(self.path, None))
            self.assertEqual("skipped", webhooks.deliver_next(self.path, None))
            self.assertEqual("empty", webhooks.deliver_next(self.path, None))
            self.assertEqual(1, send.call_count)

    async def test_issue_delete_shared_files_and_transaction_rollback(self):
        oauth, key, root = self._deletion_credentials()
        async with self._account_client(files=root, issue_delete_mode="oauth+api-key",
                                        attachment_write_mode="oauth+api-key") as client:
            upload = await self._binary(client, key, b"shared file")
            filename = self._disk_file(root, upload["id"])
            self.db.execute("UPDATE attachments SET container_type='Issue',container_id=1 WHERE id=?", (upload["id"],))
            self.db.execute("""
                INSERT INTO attachments(container_type,container_id,disk_filename,disk_directory,digest,filesize)
                SELECT 'Issue',3,disk_filename,disk_directory,digest,filesize FROM attachments WHERE id=?
            """, (upload["id"],))
            self.db.executescript("DROP TABLE python_webhook_deliveries;")
            before = list(self.db.iterdump())
            result = await client.request("DELETE", "/issues/1.xml", headers=oauth, json={"todo": "nullify"})
            self.assertEqual(503, result.status_code)
            self.assertEqual(before, list(self.db.iterdump()))
            self.assertEqual(b"shared file", filename.read_bytes())
            webhooks.initialize(self.path)
            result = await client.request("DELETE", "/issues/1.xml", headers=key, data={"todo": "nullify"})
            self.assertEqual(204, result.status_code)
            self.assertEqual([(None,)] * 3, self.db.execute("SELECT issue_id FROM time_entries").fetchall())
            self.assertEqual([("entry",)], self.db.execute(
                "SELECT value FROM custom_values WHERE customized_type='TimeEntry' AND customized_id=1").fetchall())
            self.assertEqual(b"shared file", filename.read_bytes())
            self.db.executescript("UPDATE issues SET project_id=1 WHERE id=3; DROP TABLE python_webhook_deliveries;")
            before = list(self.db.iterdump())
            self.assertEqual(503, (await client.delete("/issues/3.json", headers=oauth)).status_code)
            self.assertEqual(before, list(self.db.iterdump()))
            self.assertEqual(b"shared file", filename.read_bytes())
            webhooks.initialize(self.path)
            self.assertEqual(204, (await client.delete("/issues/3.json", headers=oauth)).status_code)
            self.assertFalse(filename.exists())

    def _copy_credentials(self):
        credentials = self._tree_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :copy_issues\n- :view_issue_watchers\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='add_issues copy_issues view_issues add_issue_watchers view_issue_watchers';
            UPDATE webhooks SET events='---\n- issue.created\n' WHERE id=3;
            UPDATE issues SET rgt=4,lock_version=3 WHERE id=1;
            UPDATE issues SET root_id=1,parent_id=1,lft=2,rgt=3,subject='Child' WHERE id=2;
            UPDATE attachments SET downloads=5,disk_filename='manual.png',disk_directory='2025/02' WHERE id=1;
            INSERT INTO watchers(watchable_type,watchable_id,user_id) VALUES('Issue',1,23);
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value) VALUES('Issue',1,171,'branch');
        """)
        return credentials

    def _new_issue_client(self, **options):
        return self._account_client(issue_mode="oauth+api-key", issue_write_mode="oauth+api-key", **options)

    def _query_editor_credentials(self):
        oauth, key, _ = self._creation_credentials()
        self.db.executescript("""
            ALTER TABLE projects ADD COLUMN default_issue_query_id INTEGER;
            ALTER TABLE queries ADD COLUMN description TEXT;
            ALTER TABLE queries ADD COLUMN options TEXT;
            CREATE TABLE queries_roles(query_id INTEGER,role_id INTEGER,UNIQUE(query_id,role_id));
            UPDATE roles SET permissions=permissions || '- :save_queries\n- :manage_public_queries\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='view_issues save_queries';
        """)
        return tuple({**headers, "Origin": "https://redmine.example"} for headers in (oauth, key))

    def _query_editor_client(self, mode="oauth+api-key"):
        return self._account_client(issue_mode="oauth+api-key", query_mode="oauth+api-key", query_write_mode=mode)

    async def _query_revision(self, client, path, headers):
        response = await client.get(path + "/edit", headers=headers)
        self.assertEqual(200, response.status_code)
        return response.text.split('name="revision" value="')[1].split('"')[0]

    async def test_query_editor_round_trip_and_stale_edits(self):
        oauth, key = self._query_editor_credentials()
        path = "/projects/cookbook/queries"
        async with self._query_editor_client() as client:
            listing = await client.get("/projects/1/issues", headers=oauth)
            self.assertIn('formaction="/projects/1/queries/new"', listing.text)
            new = await client.get(path + "/new?q=Lunch&c[]=priority&c[]=subject", headers=oauth)
            self.assertIn('value="Lunch"', new.text)
            self.assertNotIn("query[visibility]", new.text)
            self.assertEqual("private, no-store", new.headers["cache-control"])
            data = {"query[name]": 'My "lunch" <list>', "query[description]": "Test & review",
                    "status_id": "open", "q": "Lunch", "sort": "subject", "group_by": "priority",
                    "tracker_id": "1", "priority_id": "8", "c[]": ["priority", "subject"]}
            created = await client.post(path, headers=oauth, data=data)
            self.assertEqual(302, created.status_code)
            location = created.headers["location"]
            self.assertTrue(location.startswith("/projects/1/issues?query_id="))
            member = "/queries/" + location.split("=")[1]
            result = await client.get(location, headers=key)
            self.assertIn('id="issue-1"', result.text)
            self.assertIn(f'href="{member}/edit"', result.text)
            self.assertIn('My &quot;lunch&quot; &lt;list&gt;', result.text)
            self.assertLess(result.text.index('data-column="priority"'), result.text.index('data-column="subject"'))
            data["revision"] = await self._query_revision(client, member, key)
            data.update({"query[name]": "Updated", "q": "Absent", "status_id": "closed"})
            updated = await client.patch(member, headers=oauth, data=data)
            self.assertEqual(302, updated.status_code)
            self.assertIn("No issues on this page", (await client.get(location, headers=oauth)).text)
            self.assertEqual(409, (await client.post(member, headers=key, data=data)).status_code)
            data["revision"] = await self._query_revision(client, member, key)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            self.assertEqual(403, (await client.post(member, headers=oauth, data=data)).status_code)
            self.assertEqual(302, (await client.post(member, headers=key, data={
                "revision": data["revision"], "_method": "delete"})).status_code)
            self.assertEqual(404, (await client.get(location, headers=key)).status_code)

    async def test_query_editor_role_visibility_defaults_and_rollback(self):
        oauth, key = self._query_editor_credentials()
        async with self._query_editor_client() as client:
            data = {"query[name]": "Team", "query[visibility]": "1", "status_id": "open", "sort": "id"}
            path = "/projects/1/queries"
            self.assertEqual(403, (await client.post(path, headers=oauth, data=data)).status_code)
            self.assertEqual(422, (await client.post(path, headers=key, data=data)).status_code)
            data["query[role_ids][]"] = ["8", "9"]
            result = await client.post(path, headers=key, data=data)
            self.assertEqual(302, result.status_code)
            qid = int(result.headers["location"].split("=")[1])
            member = f"/queries/{qid}"
            self.assertEqual(403, (await client.get(member + "/edit", headers=oauth)).status_code)
            data["revision"] = await self._query_revision(client, member, key)
            data["query[visibility]"] = "2"
            self.assertEqual(302, (await client.put(member, headers=key, data=data)).status_code)
            self.assertEqual([], self.db.execute("SELECT * FROM queries_roles").fetchall())
            with self.db:
                self.db.execute("UPDATE projects SET default_issue_query_id=? WHERE id=1", (qid,))
            data["revision"] = await self._query_revision(client, member, key)
            data["query[visibility]"] = "1"
            self.db.executescript("""
                CREATE TRIGGER guard BEFORE INSERT ON queries_roles
                BEGIN UPDATE projects SET name='Unexpected'; END;
            """)
            self.assertEqual(503, (await client.post(member, headers=key, data=data)).status_code)
            self.assertEqual((2, qid), self.db.execute(
                "SELECT visibility,default_issue_query_id FROM queries JOIN projects ON projects.id=queries.project_id "
                "WHERE queries.id=?", (qid,)).fetchone())
            self.db.executescript("DROP TRIGGER guard;")
            self.assertEqual(302, (await client.post(member, headers=key, data=data)).status_code)
            self.assertIsNone(self.db.execute("SELECT default_issue_query_id FROM projects WHERE id=1").fetchone()[0])
            stamp = await self._query_revision(client, member, key)
            self.db.executescript("DELETE FROM queries_roles WHERE role_id=8;")
            deleted = await client.request("DELETE", member, headers=key, data={"revision": stamp})
            self.assertEqual(409, deleted.status_code)
            stamp = await self._query_revision(client, member, key)
            deleted = await client.request("DELETE", member, headers=key, data={"revision": stamp})
            self.assertEqual(302, deleted.status_code)
            self.assertEqual([], self.db.execute("SELECT * FROM queries_roles").fetchall())

    async def test_query_editor_mode_origin_and_ownership(self):
        oauth, key = self._query_editor_credentials()
        path = "/queries"
        async with self._query_editor_client("off") as client:
            self.assertEqual(404, (await client.get(path + "/new", headers=oauth)).status_code)
        async with self._query_editor_client("oauth") as client:
            self.assertEqual(401, (await client.get(path + "/new")).status_code)
            self.assertEqual(403, (await client.get(path + "/new", headers=key)).status_code)
            self.assertEqual(405, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(403, (await client.get("/queries/2/edit", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get("/queries/4/edit", headers=oauth)).status_code)
            self.assertEqual(404, (await client.get("/queries/6/edit", headers=oauth)).status_code)
            data = {"query[name]": "Private global selection"}
            for origin in ("", "https://external.example"):
                self.assertEqual(403, (await client.post(path, headers={**oauth, "Origin": origin}, data=data)).status_code)
            self.assertEqual(422, (await client.post(path, headers=oauth, data={"query[name]": " "})).status_code)
            self.assertEqual(403, (await client.post(path, headers=oauth, data={**data, "query[visibility]": "2"})).status_code)
            for extra in ({"user_id": "23"}, {"query[name]": ["A", "B"]}, {"_method": "patch"},
                          {"q": "bad\nline"}, {"query[name]": "bad\x01"}, {"q": "bad\x80"}, {"sort": "unavailable"}, {"priority_id": "1"}, {"group_by": "bad"}):
                self.assertEqual(400, (await client.post(path, headers=oauth, data={**data, **extra})).status_code)
            self.assertEqual(8, self.db.execute("SELECT count(*) FROM queries").fetchone()[0])
            self.assertEqual(302, (await client.post(path, headers=oauth, data=data)).status_code)
            self.assertEqual((21, None, 0), self.db.execute(
                "SELECT user_id,project_id,visibility FROM queries WHERE name='Private global selection'").fetchone())

    async def test_query_editor_default_columns_and_omitted_metadata(self):
        _, key = self._query_editor_credentials()
        async with self._query_editor_client() as client:
            path = "/projects/1/queries"
            data = {"query[name]": "Defaults", "query[visibility]": "2", "query[description]": "Keep this",
                    "c[]": ["id", "tracker", "status", "priority", "subject", "assigned_to", "updated_on"]}
            result = await client.post(path, headers=key, data=data)
            qid = result.headers["location"].split("=")[1]
            member = f"/queries/{qid}"
            query = "SELECT column_names,visibility,description FROM queries WHERE id=?"
            self.assertEqual((None, 2, "Keep this"), self.db.execute(query, (qid,)).fetchone())
            form = await client.get(member + "/edit", headers=key)
            self.assertNotIn('name="default_columns" value="1" checked', form.text)
            stamp = await self._query_revision(client, member, key)
            edit = {"revision": stamp, "query[name]": "New selection", "sort": "id", "status_id": "open",
                    "c[]": ["id", "subject", "tracker"]}
            self.assertEqual(302, (await client.post(member, headers=key, data=edit)).status_code)
            self.assertEqual(("---\n- :subject\n- :tracker\n", 2, "Keep this"), self.db.execute(query, (qid,)).fetchone())
            edit.update({"revision": await self._query_revision(client, member, key), "default_columns": "1"})
            self.assertEqual(302, (await client.post(member, headers=key, data=edit)).status_code)
            self.assertEqual((None, 2, "Keep this"), self.db.execute(query, (qid,)).fetchone())

    async def test_query_editor_preserves_advanced_definitions_and_owner(self):
        _, key = self._query_editor_credentials()
        self.db.executescript("""
            UPDATE queries SET filters='---\nauthor_id:\n  :operator: "="\n  :values:\n  - me\n',
              column_names='---\n- :description\n', options='--- {}\n' WHERE id=1;
        """)
        query = "SELECT user_id,filters,sort_criteria,column_names,options FROM queries WHERE id=1"
        original = self.db.execute(query).fetchone()
        async with self._query_editor_client() as client:
            path = "/queries/1"
            stamp = await self._query_revision(client, path, key)
            data = {"revision": stamp, "query[name]": "New title", "query[visibility]": "2", "keep_definition": "1"}
            self.assertEqual(409, (await client.post(path, headers=key, data={**data, "sort": "id"})).status_code)
            self.assertEqual(302, (await client.post(path, headers=key, data=data)).status_code)
            self.assertEqual(original, self.db.execute(query).fetchone())

    async def test_issue_list_download_methods_and_limits(self):
        oauth, key, _ = self._creation_credentials()
        path = "/projects/cookbook/issues"
        async with self._account_client() as client:
            self.assertEqual(404, (await client.get(path + ".csv", headers=oauth)).status_code)
        async with self._account_client(issue_mode="oauth") as client:
            for suffix in (".csv", ".pdf"):
                self.assertEqual(401, (await client.get(path + suffix)).status_code)
                self.assertEqual(403, (await client.get(path + suffix, headers=key)).status_code)
                self.assertEqual(405, (await client.post(path + suffix, headers=oauth)).status_code)
            with self.db:
                self.db.executemany("INSERT INTO issues(id,project_id,root_id,is_private) VALUES(?,1,?,0)",
                                    [(n, n) for n in range(10, 150)])
                self.db.execute("INSERT INTO settings VALUES('issues_export_limit','103')")
            page = await client.get(path, headers=oauth)
            self.assertIn('formaction="/projects/1/issues.csv"', page.text)
            self.assertIn('formaction="/projects/1/issues.pdf"', page.text)
            self.assertIn("Only the first 103 of", page.text)
            url = path + ".csv?sort=id:desc&per_page=1&page=3&c[]=id"
            response = await client.get(url, headers=oauth)
            self.assertEqual(200, response.status_code)
            self.assertEqual(["#", *map(str, range(149, 46, -1))], response.content.decode("utf-8-sig").splitlines())
            self.assertEqual("text/csv; header=present", response.headers["content-type"])
            self.assertEqual("private, no-store", response.headers["cache-control"])
            self.assertIn('attachment; filename="issues.csv"', response.headers["content-disposition"])
            head = await client.head(url, headers=oauth)
            self.assertEqual((200, b""), (head.status_code, head.content))
            for invalid in ("5001", "-1", "wrong"):
                with self.db:
                    self.db.execute("UPDATE settings SET value=? WHERE name='issues_export_limit'", (invalid,))
                self.assertEqual(503, (await client.get(url, headers=oauth)).status_code)
                page = await client.get(path, headers=oauth)
                self.assertEqual(200, page.status_code)
                self.assertNotIn('formaction="/projects/1/issues.csv"', page.text)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='add_issues';")
            self.assertEqual(403, (await client.get(path + ".pdf", headers=oauth)).status_code)

    async def test_issue_list_csv_quotes_and_preserves_literal_cells(self):
        oauth, key, _ = self._creation_credentials()
        self.db.executescript("""
            UPDATE custom_fields SET name='＠Build' WHERE id=171;
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value)
                VALUES('Issue',1,171,'a,"b"' || char(10) || 'c');
            UPDATE issues SET subject=' \u200b＝SUM(1,2) 日本語 café' WHERE id=1;
        """)
        path = "/issues.csv?q=SUM&c[]=subject&c[]=cf_171&c[]=estimated_hours&c[]=done_ratio"
        async with self._new_issue_client() as client:
            result = await client.get(path, headers=key)
            self.assertEqual(200, result.status_code)
            self.assertTrue(result.content.startswith(b"\xef\xbb\xbf"))
            self.assertEqual('#,Subject,"\t＠Build",Estimated time,% Done\n'
                             '1,"\t \u200b＝SUM(1,2) 日本語 café","a,""b""\nc",2.50,0\n',
                             result.content.decode("utf-8-sig"))
            legacy = await client.get(path + "&field_separator=;&encoding=ISO-8859-1", headers=oauth)
            self.assertIn(b'1;"\t ??SUM(1,2) ??? caf\xe9";', legacy.content)
            fallback = await client.get(path + "&field_separator=%3D", headers=oauth)
            self.assertEqual(result.content, fallback.content)
            for query in ("query_name=a%00b", "encoding=utf-7", "encoding=UTF-8&encoding=utf-8", "query_id=1", "c[]=cf_172"):
                self.assertEqual(400, (await client.get(path + "&" + query, headers=oauth)).status_code)
            empty = await client.get("/issues.csv?q=absent&c[]=subject", headers=key)
            self.assertEqual("#,Subject\n", empty.content.decode("utf-8-sig"))

    async def test_issue_list_exports_use_saved_query_permissions(self):
        oauth, key, _ = self._creation_credentials()
        self.db.executescript("""
            UPDATE queries SET name='Weekly report', column_names='---\n- :priority\n- :subject\n' WHERE id=1;
            UPDATE issues SET subject='Confidential',is_private=1,author_id=23,assigned_to_id=NULL WHERE id=2;
            UPDATE roles SET issues_visibility='default' WHERE id=9;
        """)
        path = "/projects/1/issues"
        async with self._new_issue_client(query_mode="oauth+api-key") as client:
            csv = await client.get(path + ".csv?query_id=1", headers=oauth)
            self.assertEqual("#,Priority,Subject\n1,Normal,Lunch & dinner\n", csv.content.decode("utf-8-sig"))
            self.assertIn("weekly_report.csv", csv.headers["content-disposition"])
            pdf = await client.get(path + ".pdf?query_id=1", headers=key)
            self.assertEqual(200, pdf.status_code)
            self.assertTrue(pdf.content.startswith(b"%PDF-"))
            self.assertIn("weekly_report.pdf", pdf.headers["content-disposition"])
            self.assertEqual("application/pdf", pdf.headers["content-type"])
            self.assertEqual(400, (await client.get(path + ".pdf?encoding=UTF-8", headers=key)).status_code)
            self.db.executescript("UPDATE queries SET visibility=0 WHERE id=1;")
            for suffix in (".csv", ".pdf"):
                denied = await client.get(path + suffix + "?query_id=1", headers=key)
                self.assertEqual(403, denied.status_code)
                self.assertNotIn("content-disposition", denied.headers)

    async def test_issue_list_authentication_methods_and_action_links(self):
        oauth, key, _ = self._creation_credentials()
        path = "/projects/cookbook/issues"
        async with self._account_client(issue_write_mode="oauth") as client:
            self.assertEqual(404, (await client.get(path, headers=oauth)).status_code)
        async with self._account_client(issue_mode="oauth") as client:
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertEqual(405, (await client.post(path, headers=oauth)).status_code)
            self.assertNotIn("New issue", (await client.get(path, headers=oauth)).text)
        async with self._account_client(issue_mode="oauth+api-key", issue_write_mode="oauth") as client:
            for url in (path, path + ".html", "/issues", "/issues.html", "/issues?project_id=1"):
                for auth in (oauth, key):
                    page = await client.get(url, headers=auth)
                    self.assertEqual(200, page.status_code)
                    self.assertEqual("private, no-store", page.headers["cache-control"])
                    self.assertIn("form-action 'self'", page.headers["content-security-policy"])
                    self.assertEqual(auth == oauth, "New issue" in page.text)
                    self.assertNotIn("Saved queries", page.text)
                    head = await client.head(url, headers=auth)
                    self.assertEqual((200, b""), (head.status_code, head.content))
            self.assertEqual("GET, HEAD, POST", (await client.delete(path, headers=oauth)).headers["allow"])
            self.assertEqual(405, (await client.post(path + ".html", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            self.assertNotIn("New issue", (await client.get(path, headers=oauth)).text)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='add_issues';")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)

    async def test_issue_list_filters_navigation_and_escaping(self):
        oauth, key, _ = self._creation_credentials()
        self.db.executescript("""
            UPDATE issues SET subject='Lunch <script>&', assigned_to_id=21 WHERE id=1;
            UPDATE issues SET subject='Secret project' WHERE id=3;
            UPDATE roles SET issues_visibility='all' WHERE id=9;
            INSERT INTO watchers(watchable_type,watchable_id,user_id) VALUES('Issue',1,21);
        """)
        with self.db:
            self.db.execute("UPDATE issues SET description=? WHERE id=1", ("x" * 5000,))
        path = "/projects/1/issues"
        async with self._new_issue_client() as client:
            page = await client.get(path + "?q=Lunch&per_page=1&sort=id", headers=oauth)
            self.assertEqual(200, page.status_code)
            self.assertIn('href="/issues/1">Lunch &lt;script&gt;&amp;', page.text)
            self.assertNotIn("Secret project", page.text)
            self.assertIn('rel="next" href="/projects/1/issues?q=Lunch&amp;sort=id&amp;limit=1&amp;page=2"', page.text)
            second = await client.get(path + "?q=Lunch&sort=id&limit=1&page=2", headers=oauth)
            self.assertIn('id="issue-2"', second.text)
            self.assertIn('rel="prev"', second.text)
            self.assertNotIn('id="issue-1"', second.text)
            for condition in ("watcher_id=me", "assigned_to_id=me", "q=%3Cscript%3E"):
                page = await client.get(path + "?" + condition, headers=key)
                self.assertIn('id="issue-1"', page.text)
                self.assertNotIn('id="issue-2"', page.text)
                self.assertNotIn("<script>", page.text)
            closed = await client.get(path + "?status_id=closed", headers=key)
            self.assertIn('id="issue-5"', closed.text)
            self.assertNotIn('id="issue-1"', closed.text)
            self.db.executescript("UPDATE issues SET subject='Code|Review', updated_on=NULL WHERE id=1;")
            literal = await client.get(path + "?q=Code%7CReview", headers=oauth)
            self.assertIn('href="/issues/1">Code|Review</a>', literal.text)
            self.assertNotIn("<time", literal.text)
            empty = await client.get(path + "?q=%22%3E%3Cscript%3E", headers=key)
            self.assertIn("No issues on this page", empty.text)
            self.assertIn('value="&quot;&gt;&lt;script&gt;"', empty.text)
            for query in ("limit=1&per_page=2", "sort=id&sort=status", "q=" + "a" * 129, "project_id=2",
                          "watcher_id=23", "include=attachments", "key=token", "nometa=1", "query_id=1&status_id=*"):
                self.assertEqual(400, (await client.get(path + "?" + query, headers=key)).status_code, query)

    async def test_issue_list_ordered_columns_and_scoped_filters(self):
        oauth, _, _ = self._creation_credentials()
        self.db.executescript("""
            INSERT INTO trackers(id,position,name) VALUES(3,3,'Restricted tracker');
            INSERT INTO projects_trackers VALUES(1,2),(2,3);
            INSERT INTO enumerations(id,position,type,name,active) VALUES(9,2,'IssuePriority','Past & retired',0);
            UPDATE issues SET priority_id=9,due_date='2027-02-01' WHERE id=5;
            INSERT INTO settings VALUES('issue_list_default_columns','---\n- subject\n- priority\n');
        """)
        path = "/projects/1/issues"
        async with self._new_issue_client() as client:
            default = await client.get(path, headers=oauth)
            self.assertNotIn("Restricted tracker", default.text)
            self.assertNotIn('data-column="project"', default.text)
            self.assertIn('data-column="project"', (await client.get("/issues", headers=oauth)).text)
            self.assertIn("Past &amp; retired", default.text)
            filters = "?tracker_id=2&priority_id=9&status_id=*&c[]=due_date&c[]=author&c[]=subject"
            page = await client.get(path + filters, headers=oauth)
            self.assertEqual(200, page.status_code)
            self.assertIn('id="issue-5"', page.text)
            self.assertNotIn('id="issue-1"', page.text)
            self.assertIn('value="9" selected>Past &amp; retired', page.text)
            self.assertIn('value="2" selected>Task', page.text)
            self.assertIn('data-label="Due date">2027-02-01', page.text)
            self.assertLess(page.text.index('data-column="due_date"'), page.text.index('data-column="subject"'))
            self.assertNotIn('data-column="priority"', page.text)
            ids = await client.get(path + "?c[]=id", headers=oauth)
            self.assertIn('href="/issues/1">#1', ids.text)
            self.assertNotIn("Lunch &amp; dinner", ids.text)
            for invalid in ("tracker_id=3", "priority_id=1", "c[]=subject&c[]=subject", "c[]=unsupported",
                            "tracker_id=1&tracker_id=2", "query_id=1&priority_id=8", "c[]=cf_172"):
                self.assertEqual(400, (await client.get(path + "?" + invalid, headers=oauth)).status_code, invalid)
            full = await client.get(path + "?q=Lunch&tracker_id=1&priority_id=8&status_id=*&assigned_to_id=!*"
                                    "&watcher_id=me&sort=id&limit=1&page=2&c[]=subject", headers=oauth)
            self.assertEqual(200, full.status_code)
            self.assertEqual(400, (await client.get("/issues.json?c[]=subject", headers=oauth)).status_code)

    async def test_issue_list_saved_columns_and_custom_values(self):
        oauth, _, _ = self._creation_credentials()
        self.db.executescript("""
            UPDATE queries SET column_names='---\n- :cf_171\n- :cf_172\n- :assigned_to\n- :subject\n' WHERE id=1;
            UPDATE trackers SET fields_bits=1 WHERE id=1;
            UPDATE roles SET issues_visibility='all' WHERE id=9;
            UPDATE custom_fields SET name='Build <target>', multiple=1 WHERE id=171;
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value) VALUES
                ('Issue',1,171,'A&B'),('Issue',1,171,'<script>'),('Issue',1,172,'Private value');
        """)
        path = "/projects/1/issues?query_id=1"
        async with self._new_issue_client() as client:
            saved = await client.get(path + "&sort=id&limit=1", headers=oauth)
            self.assertEqual(200, saved.status_code)
            self.assertIn("Build &lt;target&gt;", saved.text)
            self.assertIn("A&amp;B, &lt;script&gt;", saved.text)
            self.assertNotIn("Private value", saved.text)
            self.assertNotIn("cf_172", saved.text)
            self.assertNotIn('data-column="assigned_to"', saved.text)
            self.assertIn('href="/projects/1/issues?query_id=1&amp;sort=id&amp;limit=1&amp;page=2"', saved.text)
            override = await client.get(path + "&limit=1&c[]=author&c[]=subject", headers=oauth)
            self.assertNotIn('data-column="cf_171"', override.text)
            self.assertIn('c%5B%5D=author&amp;c%5B%5D=subject&amp;page=2', override.text)
            self.db.executescript("INSERT INTO custom_fields_roles VALUES(172,9);")
            self.assertIn("Private value", (await client.get(path, headers=oauth)).text)
            self.db.executescript("UPDATE queries SET column_names='--- !ruby/object:Unknown' WHERE id=1;")
            self.assertEqual(503, (await client.get(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE queries SET visibility=0 WHERE id=1;")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)

    async def test_issue_list_custom_columns_isolate_project_grants_and_unselected_values(self):
        oauth, _, _ = self._creation_credentials()
        self.db.executescript("""
            INSERT INTO projects_trackers VALUES(2,1);
            UPDATE issues SET is_private=0 WHERE id=3;
            INSERT INTO custom_fields_roles VALUES(172,9);
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value) VALUES
                ('Issue',1,172,'Visible here'),('Issue',3,172,'Hidden elsewhere');
        """)
        with self.db:
            self.db.executemany("""
                INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value)
                VALUES('Issue',1,171,?)
            """, [(str(i),) for i in range(2050)])
        async with self._new_issue_client() as client:
            listing = await client.get("/issues?c[]=cf_172", headers=oauth)
            self.assertEqual(200, listing.status_code)
            self.assertIn('id="issue-3"', listing.text)
            self.assertIn("Visible here", listing.text)
            self.assertNotIn("Hidden elsewhere", listing.text)
            csv = await client.get("/issues.csv?c[]=cf_172", headers=oauth)
            self.assertIn("Visible here", csv.text)
            self.assertNotIn("Hidden elsewhere", csv.text)
            scoped = await client.get("/projects/2/issues", headers=oauth)
            self.assertEqual(200, scoped.status_code)
            self.assertNotIn("cf_172", scoped.text)

    async def test_issue_list_scoped_spent_hours(self):
        oauth, key = self._issue_credentials()
        self._field_schema()
        self.db.executescript("""
            UPDATE roles SET time_entries_visibility='own' WHERE id=9;
            UPDATE time_entries SET user_id=21 WHERE issue_id=1;
            INSERT INTO time_entries(issue_id,user_id,hours) VALUES(1,23,12);
        """)
        async with self._account_client(issue_mode="oauth+api-key") as client:
            path = "/projects/1/issues?c[]=spent_hours&c[]=estimated_hours"
            self.assertEqual(400, (await client.get(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues view_time_entries';")
            for headers in (oauth, key):
                page = await client.get(path, headers=headers)
                self.assertIn('data-label="Spent hours">1.25', page.text)
                export = await client.get(path.replace("issues?", "issues.csv?"), headers=headers)
                self.assertIn("1,1.25,2.50", export.text)
                self.assertNotIn("13.25", export.text)
                self.assertIn('data-label="Estimated hours">2.50', page.text)
                self.assertNotIn("13.25", page.text)

    async def test_issue_list_saved_queries_revalidate_visibility(self):
        oauth, key = self._issue_credentials()
        self._field_schema()
        self.db.executescript("""
            CREATE TABLE queries_roles(query_id INTEGER,role_id INTEGER);
            INSERT INTO queries_roles VALUES(5,9);
            UPDATE queries SET filters='---\nauthor_id:\n  :operator: "="\n  :values:\n  - me\n' WHERE id=5;
        """)
        path = "/projects/1/issues"
        async with self._account_client(issue_mode="oauth+api-key", query_mode="oauth") as client:
            page = await client.get(path, headers=oauth)
            self.assertIn("Project &amp; public", page.text)
            self.assertIn("Role only", page.text)
            self.assertNotIn("Private query", page.text)
            self.assertNotIn("Private project", page.text)
            self.assertNotIn("Saved queries", (await client.get(path, headers=key)).text)
            self.assertNotIn("Role only", (await client.get("/issues", headers=oauth)).text)
            self.assertEqual(403, (await client.get(path + "?query_id=2", headers=oauth)).status_code)
            selected = await client.get(path + "?query_id=5", headers=oauth)
            self.assertIn('id="issue-1"', selected.text)
            self.assertNotIn("author_id", selected.text)
            self.assertIn('name="query_id" value="5"', selected.text)
            self.db.executescript("DELETE FROM queries_roles;")
            self.assertEqual(403, (await client.get(path + "?query_id=5", headers=oauth)).status_code)
            self.assertNotIn("Role only", (await client.get(path, headers=oauth)).text)

    async def test_issue_create_form_gates_defaults_and_refresh(self):
        oauth, key, root = self._creation_credentials()
        path = "/projects/cookbook/issues/new"
        for options in ({"issue_mode": "oauth"}, {"issue_write_mode": "oauth"}):
            async with self._account_client(**options) as client:
                self.assertEqual(404, (await client.get(path, headers=oauth)).status_code)
        async with self._account_client(issue_mode="oauth+api-key", issue_write_mode="oauth") as client:
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(403, (await client.get(path, headers={**oauth, "Origin": "https://example.com"})).status_code)
        self.db.executescript("""
            ALTER TABLE enumerations ADD COLUMN position_name TEXT;
            INSERT INTO projects_trackers VALUES(1,2);
            UPDATE trackers SET default_status_id=1 WHERE id=2;
            INSERT INTO workflows VALUES('WorkflowPermission',9,2,1,0,0,0,'description','readonly');
            INSERT INTO settings VALUES('default_issue_due_date_offset','3');
        """)
        async with self._new_issue_client(files=root, attachment_write_mode="oauth") as client:
            for headers in (oauth, key):
                summary = await client.get("/issues/1", headers=headers)
                self.assertIn('href="/projects/1/issues/new"', summary.text)
                self.assertNotIn('/issues/1/copy"', summary.text)
                for url in (path, "/issues/new", "/issues/new?project_id=1"):
                    draft = await client.get(url, headers=headers)
                    self.assertEqual(200, draft.status_code)
                    self.assertEqual("private, no-store", draft.headers["cache-control"])
                    self.assertEqual(b"", (await client.head(url, headers=headers)).content)
                    for text in ('action="/projects/1/issues"', 'id="issue_subject"', 'id="issue_description"',
                                 'id="issue_tracker_id"', 'id="issue_status_id"', 'value="stable"',
                                 'name="issue[watcher_user_ids][]"', '>Create and continue</button>'):
                        self.assertIn(text, draft.text)
                    self.assertNotIn('id="issue_notes"', draft.text)
                    self.assertNotIn('id="issue_custom_field_values_172"', draft.text)
                    self.assertNotIn('id="issue_lock_version"', draft.text)
                    self.assertEqual(headers == oauth, 'id="files"' in draft.text)
            changed = await client.post(path, headers=oauth, data={"issue[tracker_id]": "2"})
            self.assertEqual(200, changed.status_code)
            self.assertIn('value="2" selected>Task', changed.text)
            self.assertNotIn('id="issue_description"', changed.text)
            self.assertNotIn('id="issue_custom_field_values_171"', changed.text)
            for query in ("tracker_id=99", "status_id=99"):
                self.assertEqual(403, (await client.get(path + "?" + query, headers=oauth)).status_code)
            for query in ("tracker_id=2&issue[tracker_id]=1", "project_id=2", "unknown=1", "lock_version=0"):
                self.assertEqual(400, (await client.get(path + "?" + query, headers=key)).status_code)
            self.assertEqual(403, (await client.get("/projects/2/issues/new", headers=key)).status_code)
            self.assertEqual(404, (await client.get("/issues/1/edit", headers=key)).status_code)
            self.assertEqual(404, (await client.post("/projects/2/issues/preview?project_id=1", headers=oauth,
                                                     json={"text": "Review"})).status_code)
            draft = await client.post("/issues/preview?project_id=1", headers=oauth, json={"text": "Review #1"})
            self.assertEqual(200, draft.status_code)
            self.assertIn('href="/issues/1"', draft.text)
            self.assertEqual(404, (await client.post("/issues/preview?issue_id=1", headers=oauth,
                                                     json={"text": "Review"})).status_code)
            self.assertEqual((5,), self.db.execute("SELECT count(*) FROM issues").fetchone())

    async def test_issue_create_form_validation_attachments_and_rollback(self):
        oauth, key, root = self._creation_credentials()
        webhooks.initialize(self.path)
        path = "/projects/1/issues"
        async with self._new_issue_client(files=root, attachment_write_mode="oauth") as client:
            upload = await self._binary(client, oauth, b"report")
            attrs = {"subject": "Created by form", "project_id": 1, "tracker_id": 1, "status_id": 2,
                     "custom_field_values": {"171": "release"}, "watcher_user_ids": [21],
                     "uploads": [{"token": upload["token"]}]}
            self.assertEqual(403, (await client.post(path, headers=key, json={"issue": attrs})).status_code)
            for denied in ({"author_id": 23}, {"status_id": 1}, {"tracker_id": 2}, {"parent_issue_id": 1},
                           {"custom_field_values": {"172": "no"}}, {"watcher_user_ids": [999]}, {"is_private": True}):
                response = await client.post(path, headers=oauth, json={"issue": {**attrs, **denied}})
                self.assertEqual(403, response.status_code, denied)
            self.assertEqual(422, (await client.post(path, headers=oauth, json={"issue": {**attrs, "subject": ""}})).status_code)
            self.assertEqual((None,), self.db.execute("SELECT container_id FROM attachments WHERE id=?", (upload["id"],)).fetchone())
            self.assertEqual((0,), self.db.execute("SELECT count(*) FROM python_issue_notifications").fetchone())
            self.assertEqual((0,), self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone())
            response = await client.post(path, headers=oauth, json={"issue": attrs})
            self.assertEqual(201, response.status_code)
            self.assertEqual("https://redmine.example/issues/6", response.headers["location"])
            self.assertEqual(b"", response.content)
            item = (await client.get("/issues/6.json?include=attachments", headers=key)).json()["issue"]
            self.assertEqual("Created by form", item["subject"])
            self.assertEqual(upload["id"], item["attachments"][0]["id"])
            self.assertEqual("release", item["custom_fields"][0]["value"])
            self.assertEqual((1,), self.db.execute("SELECT count(*) FROM python_issue_notifications").fetchone())
            self.assertEqual((1,), self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone())
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            self.assertEqual(403, (await client.post("/issues", headers=oauth, json={"issue": attrs})).status_code)

    async def test_issue_create_form_copy_options_lock_and_permissions(self):
        oauth, key, _ = self._copy_credentials()
        path = "/projects/1/issues/1/copy"
        async with self._new_issue_client() as client:
            self.assertIn(f'href="{path}"', (await client.get("/issues/1", headers=oauth)).text)
            for url in (path, "/issues/new?project_id=1&copy_from=1&lock_version=3"):
                draft = await client.get(url, headers=oauth)
                self.assertEqual(200, draft.status_code)
                for text in ('value="Lunch &amp; dinner"', 'value="branch"', 'id="copy_attachments"',
                             'id="copy_subtasks"', 'id="link_copy"', 'name="issue[lock_version]" value="3"'):
                    self.assertIn(text, draft.text)
                self.assertNotIn('id="issue_notes"', draft.text)
            self.assertEqual(409, (await client.get(path + "?lock_version=2", headers=key)).status_code)
            self.assertEqual(405, (await client.post(path, headers=oauth, json={})).status_code)
            data = {"copy_from": "1", "link_copy": "1", "copy_subtasks": "1", "copy_attachments": "1",
                    "issue[project_id]": "1", "issue[subject]": "Copied by form"}
            self.assertEqual(400, (await client.post("/issues", headers=oauth, data=data)).status_code)
            data["issue[lock_version]"] = "2"
            self.assertEqual(409, (await client.post("/issues", headers=oauth, data=data)).status_code)
            self.assertEqual((5,), self.db.execute("SELECT count(*) FROM issues").fetchone())
            data["issue[lock_version]"] = "3"
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='add_issues view_issues';")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(403, (await client.post("/issues", headers=oauth, data=data)).status_code)
            response = await client.post("/projects/1/issues", headers=key, data=data)
            self.assertEqual(201, response.status_code)
            self.assertEqual([(6, None), (7, 6)], self.db.execute(
                "SELECT id,parent_id FROM issues WHERE id>=6 ORDER BY id").fetchall())
            self.assertEqual([(1, 6), (2, 7)], self.db.execute(
                "SELECT issue_from_id,issue_to_id FROM issue_relations WHERE relation_type='copied_to' ORDER BY id").fetchall())
            self.assertIn((23,), self.db.execute("SELECT user_id FROM watchers WHERE watchable_id=6").fetchall())
            self.assertEqual([(6, 0)], self.db.execute(
                "SELECT container_id,downloads FROM attachments WHERE disk_filename='manual.png' AND container_id=6").fetchall())

    async def test_issue_create_form_copy_link_failure_rolls_back(self):
        _, key, _ = self._copy_credentials()
        async with self._new_issue_client() as client:
            data = {"copy_from": 1, "link_copy": "1", "issue": {"lock_version": 3, "parent_issue_id": 1}}
            before = list(self.db.iterdump())
            response = await client.post("/projects/1/issues", headers=key, json=data)
            self.assertEqual(403, response.status_code)
            self.assertEqual(before, list(self.db.iterdump()))

    async def test_issue_create_form_copy_cross_project_visibility(self):
        _, key, _ = self._copy_credentials()
        self.db.executescript("""
            INSERT INTO projects_trackers VALUES(2,1);
            INSERT INTO member_roles VALUES(5,9,11,NULL);
            DELETE FROM member_roles WHERE member_id=1 AND role_id=8;
            INSERT INTO custom_fields_roles VALUES(172,8);
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value) VALUES('Issue',1,172,'restricted');
            INSERT INTO settings VALUES('link_copied_issue','no'),('copy_attachments_on_issue_copy','no');
        """)
        async with self._new_issue_client() as client:
            draft = await client.get("/projects/2/issues/1/copy", headers=key)
            self.assertEqual(200, draft.status_code)
            self.assertNotIn('value="restricted"', draft.text)
            self.assertNotIn('id="copy_attachments"', draft.text)
            data = {"copy_from": 1, "copy_attachments": "1", "issue": {"lock_version": 3}}
            self.assertEqual(400, (await client.post("/projects/2/issues", headers=key, json=data)).status_code)
            data.pop("copy_attachments")
            self.assertEqual(201, (await client.post("/projects/2/issues", headers=key, json=data)).status_code)
            self.assertEqual(("safe",), self.db.execute(
                "SELECT value FROM custom_values WHERE custom_field_id=172 AND customized_id=6").fetchone())

    async def test_issue_create_copy_options_and_atomic_failure(self):
        oauth, _, _ = self._copy_credentials()
        data = {"copy_from": 1, "copy_attachments": "1", "link_copy": "1", "copy_subtasks": "1",
                "issue": {"project_id": 1, "subject": "Copied", "done_ratio": 80}}
        async with self._account_client(issue_write_mode="oauth+api-key") as client:
            result = await client.post("/projects/1/issues.json", headers=oauth, json=data)
            self.assertEqual(201, result.status_code)
            self.assertEqual("Copied", result.json()["issue"]["subject"])
            self.assertEqual(80, result.json()["issue"]["done_ratio"])
            self.assertEqual((0,), self.db.execute("SELECT done_ratio FROM issues WHERE id=6").fetchone())
            self.assertEqual([(6, None), (7, 6)], self.db.execute(
                "SELECT id,parent_id FROM issues WHERE id>=6 ORDER BY id").fetchall())
            self.assertEqual([(1, 6), (2, 7)], self.db.execute(
                "SELECT issue_from_id,issue_to_id FROM issue_relations WHERE relation_type='copied_to' ORDER BY id").fetchall())
            self.assertEqual([("branch",)], self.db.execute(
                "SELECT value FROM custom_values WHERE customized_id=6 AND custom_field_id=171").fetchall())
            self.assertEqual([(1, 5), (6, 0)], self.db.execute(
                "SELECT container_id,downloads FROM attachments WHERE disk_filename='manual.png' ORDER BY id").fetchall())
            self.assertIn((23,), self.db.execute("SELECT user_id FROM watchers WHERE watchable_id=6").fetchall())
            self.db.executescript("DROP TABLE python_webhook_deliveries;")
            before = list(self.db.iterdump())
            self.assertEqual(503, (await client.post("/issues.json", headers=oauth, json=data)).status_code)
            self.assertEqual(before, list(self.db.iterdump()))

    async def test_issue_create_copy_source_permissions_and_settings(self):
        oauth, key, _ = self._copy_credentials()
        async with self._account_client(issue_write_mode="oauth+api-key") as client:
            path = "/projects/1/issues.json?copy_from=1"
            for scopes, status in (("add_issues copy_issues", 404), ("add_issues view_issues", 403)):
                self.db.execute("UPDATE oauth_access_tokens SET scopes=?", (scopes,))
                self.db.commit()
                result = await client.post(path, headers=oauth, json={"issue": {}})
                self.assertEqual(status, result.status_code)
            self.assertEqual(400, (await client.post(path, headers=key, json={"copy_from": 2, "issue": {}})).status_code)
            self.db.executescript("""
                INSERT INTO settings VALUES('link_copied_issue','no'),('copy_attachments_on_issue_copy','no');
                UPDATE issues SET is_private=1 WHERE id=2;
            """)
            result = await client.post("/issues.xml", headers=key, data={
                "copy_from": "1", "copy_subtasks": "1", "copy_attachments": "1", "link_copy": "1",
                "issue[project_id]": "1", "issue[subject]": "Standalone"})
            self.assertEqual(201, result.status_code)
            self.assertEqual([("Standalone",)], self.db.execute("SELECT subject FROM issues WHERE id>=6").fetchall())
            self.assertEqual([], self.db.execute("SELECT id FROM attachments WHERE container_id=6").fetchall())
            self.assertEqual([], self.db.execute("SELECT id FROM issue_relations").fetchall())

    async def test_issue_create_modes_workflow_and_project(self):
        oauth, key, _ = self._creation_credentials()
        path = "/projects/cookbook/issues.json"
        data = {"issue": {"subject": "First", "author_id": 23, "status_id": 1, "is_private": True,
                          "custom_field_values": {"171": "beta", "172": "overwrite"}}}
        async with self._account_client(issue_mode="oauth+api-key") as client:
            self.assertEqual(405, (await client.post(path, headers=key, json=data)).status_code)
        self.db.executescript("""
            UPDATE settings SET value='0' WHERE name='webhooks_enabled';
            INSERT INTO workflows VALUES('WorkflowTransition',9,1,0,1,0,1,NULL,NULL);
            INSERT INTO workflows VALUES('WorkflowPermission',9,1,2,0,0,0,'description','required');
            INSERT INTO workflows VALUES('WorkflowPermission',9,1,2,0,0,0,'171','readonly');
        """)
        async with self._account_client(issue_write_mode="oauth") as client:
            self.assertEqual(401, (await client.post(path, json=data)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, json=data)).status_code)
            self.assertEqual(405, (await client.post("/issues/1.json", headers=oauth, json=data)).status_code)
            self.assertEqual(403, (await client.post("/projects/2/issues.json", headers=oauth, json=data)).status_code)
            self.assertEqual(422, (await client.post(path, headers=oauth, json=data)).status_code)
            data["issue"]["description"] = "one\ntwo"
            result = await client.post(path, headers=oauth, json=data)
            self.assertEqual(201, result.status_code)
            item = result.json()["issue"]
            self.assertEqual(2, item["status"]["id"])
            self.assertFalse(item["is_private"])
            self.assertEqual("one\r\ntwo", item["description"])
            self.assertEqual(21, item["author"]["id"])
            self.assertEqual("https://redmine.example/issues/6", result.headers["location"])
            self.assertEqual([171], [field["id"] for field in item["custom_fields"]])
            self.assertEqual([(51, None), (171, "stable"), (172, "safe")], self.db.execute(
                "SELECT custom_field_id,value FROM custom_values WHERE customized_type='Issue' AND customized_id=6 "
                "ORDER BY custom_field_id").fetchall())
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)

    async def test_issue_create_last_wip_slot_and_invalid_dates(self):
        oauth, key, _ = self._creation_credentials()
        self.db.executescript("""
            UPDATE settings SET value='0' WHERE name='webhooks_enabled';
            INSERT INTO issue_board_limits VALUES(1,2,3);
        """)
        path = "/issues.json"
        async with self._account_client(issue_write_mode="oauth+api-key") as client:
            data = {"project_id": 1, "subject": "Capacity"}
            for invalid in ({"start_date": "2025-02-30"}, {"start_date": "2025-02-03", "due_date": "2025-01-01"},
                            {"estimated_hours": -1}, {"category_id": 2}, {"done_ratio": 101}):
                response = await client.post(path, headers=key, json={"issue": {**data, **invalid}})
                self.assertEqual(422, response.status_code, invalid)
            responses = await asyncio.gather(*(client.post(path, headers=cred, json={"issue": data})
                                               for cred in (oauth, key)))
            self.assertEqual([201, 422], sorted(r.status_code for r in responses))
            self.assertEqual((3,), self.db.execute(
                "SELECT count(*) FROM issues WHERE project_id=1 AND status_id=2").fetchone())
            self.assertEqual((1,), self.db.execute("SELECT count(*) FROM python_issue_notifications").fetchone())

    async def test_issue_create_atomic_upload_watcher_mail_and_webhook(self):
        oauth, key, root = self._creation_credentials()
        async with self._account_client(files=root, issue_write_mode="oauth+api-key", attachment_write_mode="oauth",
                                        issue_mode="oauth+api-key") as client:
            upload = await self._binary(client, oauth, b"report")
            data = {"issue": {"subject": "Release & review", "project_id": 1, "watcher_user_ids": [23, 23],
                              "uploads": [{"token": upload["token"]}], "estimated_hours": "1:30"}}
            result = await client.post("/issues.json", headers=oauth, json=data)
            self.assertEqual(503, result.status_code)
            self.assertEqual((None,), self.db.execute(
                "SELECT container_id FROM attachments WHERE id=?", (upload["id"],)).fetchone())
            self.assertEqual((0,), self.db.execute("SELECT count(*) FROM python_issue_notifications").fetchone())
            self.assertEqual((0,), self.db.execute("SELECT count(*) FROM watchers WHERE watchable_id=6").fetchone())
            webhooks.initialize(self.path)
            result = await client.post("/issues.json?include=attachments", headers=oauth, json=data)
            self.assertEqual(201, result.status_code)
            item = result.json()["issue"]
            self.assertEqual(1.5, item["estimated_hours"])
            self.assertEqual(upload["id"], item["attachments"][0]["id"])
            self.assertEqual(item, (await client.get("/issues/6.json?include=attachments", headers=key)).json()["issue"])
            self.assertEqual([(21,), (23,)], self.db.execute(
                "SELECT user_id FROM watchers WHERE watchable_type='Issue' AND watchable_id=6 ORDER BY 1").fetchall())
            _, message = issue_mail.queue.claim(self.path)
            self.assertEqual("reader@example.test", str(message["To"]))
            self.assertIn("Release & review", str(message["Subject"]))
            self.assertIn("https://redmine.example/issues/6", message.get_body(("plain",)).get_content())
            self.assertIsNone(issue_mail.queue.claim(self.path))
            hook = self.db.execute("SELECT payload FROM python_webhook_deliveries").fetchone()
            self.assertEqual("Release & review", json.loads(hook[0])["data"]["issue"]["subject"])
            self.db.executescript("UPDATE roles SET permissions='--- []' WHERE id=9;")
            self.assertEqual("skipped", webhooks.deliver_next(self.path, None))

    async def test_issue_create_tracker_restrictions_and_mixed_roles(self):
        oauth, _, _ = self._creation_credentials()
        self.db.executescript("""
            UPDATE settings SET value='0' WHERE name='webhooks_enabled';
            UPDATE roles SET permissions=permissions || '- :edit_issues\n' WHERE id=8;
            UPDATE roles SET settings='---\npermissions_all_trackers:\n  add_issues: ''0''\npermissions_tracker_ids:\n  add_issues:\n  - 2\n' WHERE id=9;
            INSERT INTO projects_trackers VALUES(1,2);
            UPDATE trackers SET default_status_id=2 WHERE id=2;
            INSERT INTO workflows VALUES('WorkflowPermission',9,2,2,0,0,0,'description','readonly');
            INSERT INTO workflows VALUES('WorkflowPermission',8,2,2,0,0,0,'description','required');
            INSERT INTO workflows VALUES('WorkflowPermission',8,2,2,0,0,0,'estimated_hours','readonly');
        """)
        async with self._account_client(issue_write_mode="oauth") as client:
            path = "/projects/1/issues.json"
            attrs = {"subject": "Restricted", "tracker_id": 1, "estimated_hours": 2}
            response = await client.post(path, headers=oauth, json={"issue": attrs})
            self.assertEqual(422, response.status_code)
            self.assertEqual(["Description cannot be blank"], response.json()["errors"])
            attrs["description"] = "Mixed"
            result = await client.post(path, headers=oauth, json={"issue": attrs})
            self.assertEqual(201, result.status_code)
            self.assertEqual(2, result.json()["issue"]["tracker"]["id"])
            self.assertEqual(2, result.json()["issue"]["estimated_hours"])

    async def test_issue_create_scopes_delivery_to_current_visible_fields(self):
        oauth, _, _ = self._creation_credentials()
        webhooks.initialize(self.path)
        with self.db:
            self.db.executemany("INSERT INTO users(id,status,type,admin) VALUES(?,1,'User',0)",
                                [(u,) for u in range(1000, 1300)])
            self.db.executemany("INSERT INTO email_addresses VALUES(?,1,?,?,0)",
                                [(u, f"unrelated{u}@example.test", u) for u in range(1000, 1300)])
        async with self._account_client(issue_write_mode="oauth") as client:
            data = {"issue": {"subject": "Review", "custom_field_values": {"171": "Internal"}}}
            result = await client.post("/projects/1/issues.json", headers=oauth, json=data)
            self.assertEqual(201, result.status_code)
            self.assertEqual([(23,)], self.db.execute("SELECT user_id FROM python_issue_notifications").fetchall())
            self.db.executescript("UPDATE custom_fields SET visible=0 WHERE id=171;")
            self.assertEqual("skipped", webhooks.deliver_next(self.path, None))
            _, message = issue_mail.queue.claim(self.path)
            self.assertNotIn("Internal", message.get_body(("plain",)).get_content())

    async def test_issue_create_xml_transition_and_mail_revocation(self):
        _, key, _ = self._creation_credentials()
        self.db.executescript("""
            UPDATE settings SET value='0' WHERE name='webhooks_enabled';
            UPDATE trackers SET private_by_default=1,fields_bits=256;
            UPDATE roles SET permissions=permissions || '- :set_own_issues_private\n' WHERE id=9;
            INSERT INTO workflows VALUES('WorkflowTransition',9,1,0,1,1,0,NULL,NULL);
            INSERT INTO settings VALUES('issue_done_ratio','issue_status');
        """)
        async with self._account_client(issue_write_mode="oauth+api-key") as client:
            path = "/projects/1/issues.xml"
            headers = {**key, "Content-Type": "application/xml"}
            body = b"<issue><subject>Assigned</subject><description>Ignored</description></issue>"
            response = await client.post(path, headers=headers, content=body)
            self.assertEqual(201, response.status_code)
            self.assertEqual((1, 100, 1, None, 6, 1, 2), self.db.execute(
                "SELECT status_id,done_ratio,is_private,description,root_id,lft,rgt FROM issues WHERE id=6").fetchone())
            self.assertIsNone(issue_mail.queue.claim(self.path))
            result = await client.post(path, headers=key, data={"issue[subject]": "Public", "issue[is_private]": "0"})
            self.assertEqual(201, result.status_code)
            self.db.executescript("UPDATE users SET status=3 WHERE id=23;")
            self.assertEqual((1, None), issue_mail.queue.claim(self.path))
            self.assertEqual(("skipped",), self.db.execute("SELECT state FROM python_issue_notifications").fetchone())

    def _content_credentials(self):
        self.db.executescript(ISSUE_INCLUDES + DOCUMENTS + NEWS)
        credentials = self._account_credentials()
        self._field_schema()
        self.db.executescript("""
            ALTER TABLE user_preferences ADD COLUMN time_zone TEXT;
            CREATE TABLE reactions(reactable_type TEXT,reactable_id INTEGER);
            INSERT INTO reactions VALUES('News',1),('Comment',2),('Comment',3);
            UPDATE enumerations SET is_default=1 WHERE id=4;
            UPDATE roles SET permissions='---\n- :manage_news\n- :add_documents\n- :edit_documents\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='manage_news add_documents edit_documents delete_documents';
            INSERT INTO attachments(id,author_id,filename,created_on,digest,filesize) VALUES
                (20,21,'plan.txt','2025-02-01','aa',5),(21,22,'draft.txt','2025-02-02','bb',8);
        """)
        return credentials

    async def test_content_write_modes_and_permissions(self):
        oauth, key = self._content_credentials()
        path = "/projects/cookbook/news.json"
        attrs = {"news": {"title": "New", "description": "Details"}}
        async with self._account_client(news_mode="oauth+api-key") as client:
            self.assertEqual(405, (await client.post(path, headers=key, json=attrs)).status_code)
        async with self._account_client("off", news_mode="oauth+api-key", news_write_mode="oauth",
                                        document_write_mode="oauth+api-key") as client:
            self.assertEqual(401, (await client.post(path, json=attrs)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, json=attrs)).status_code)
            self.assertEqual(405, (await client.post("/projects/1/files.json", headers=key, json=attrs)).status_code)
            for pid in (2, 3, 4, 5, 6):
                response = await client.post(f"/projects/{pid}/news.json", headers=oauth, json=attrs)
                self.assertEqual(403, response.status_code)
            self.assertEqual(403, (await client.delete("/documents/2.json", headers=oauth)).status_code)
            self.assertEqual(204, (await client.post(path, headers=oauth, json=attrs)).status_code)
            self.assertEqual((21,), self.db.execute(
                "SELECT user_id FROM watchers WHERE watchable_type='News' AND watchable_id=8").fetchone())
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_news';")
            self.assertEqual(403, (await client.post(path, headers=oauth, json=attrs)).status_code)

    async def test_news_write_cleanup_and_callbacks(self):
        _, key = self._content_credentials()
        async with self._account_client(news_write_mode="oauth+api-key") as client:
            attrs = {"news": {"title": "Update", "description": "Body", "author_id": 22}}
            self.db.executescript("INSERT INTO settings VALUES('notified_events','---\n- news_added\n');")
            response = await client.post("/news.json?project_id=1", headers=key, json=attrs)
            self.assertEqual(503, response.status_code)
            self.assertEqual(7, self.db.execute("SELECT count(*) FROM news").fetchone()[0])
            path = "/news/1.json"
            self.assertEqual(204, (await client.patch(path, headers=key, json=attrs)).status_code)
            self.assertEqual(("Update", 21), self.db.execute("SELECT title,author_id FROM news WHERE id=1").fetchone())
            self.db.executescript("INSERT INTO settings VALUES('webhooks_enabled','1');")
            self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            self.assertEqual(4, self.db.execute("SELECT count(*) FROM comments").fetchone()[0])
            self.db.executescript("UPDATE settings SET value='0' WHERE name='webhooks_enabled';")
            self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
            self.assertEqual([(3,), (4,)], self.db.execute("SELECT id FROM comments ORDER BY id").fetchall())
            self.assertEqual([("Comment", 2), ("Comment", 3)],
                             self.db.execute("SELECT * FROM reactions ORDER BY reactable_id").fetchall())

    async def test_content_write_partial_update_keeps_existing_description(self):
        oauth, _ = self._content_credentials()
        text = "long text " * 1000
        with self.db:
            self.db.execute("UPDATE news SET description=? WHERE id=1", (text,))
            self.db.execute("UPDATE documents SET description=? WHERE id=2", (text,))
        async with self._account_client(news_write_mode="oauth", document_write_mode="oauth") as client:
            for model, table, rid in (("news", "news", 1), ("document", "documents", 2)):
                path = f"/{table}/{rid}.json"
                result = await client.patch(path, headers=oauth, json={model: {"title": "Updated"}})
                self.assertEqual(204, result.status_code)
                self.assertEqual(("Updated", text), self.db.execute(
                    f"SELECT title,description FROM {table} WHERE id=?", (rid,)).fetchone())

    async def test_document_write_defaults_custom_fields_and_storage(self):
        oauth, key = self._content_credentials()
        async with self._account_client(document_write_mode="oauth+api-key") as client:
            path = "/projects/1/documents.json"
            data = {"document": {"title": "Guide", "custom_field_values": {"70": ["New", "Plan"]}}}
            response = await client.post(path, headers=oauth, json=data)
            self.assertEqual(201, response.status_code)
            self.assertEqual("https://redmine.example/documents/5", response.headers["location"])
            doc = response.json()["document"]
            self.assertEqual(4, doc["category"]["id"])
            self.assertEqual(["New", "Plan"], doc["custom_fields"][0]["value"])
            self.db.executescript("UPDATE tokens SET user_id=23; INSERT INTO settings VALUES('notified_events',"
                                  "'---\n- document_added\n');")
            self.assertEqual(503, (await client.post(path, headers=key, json=data)).status_code)
            self.assertEqual(503, (await client.delete("/documents/1.xml", headers=key)).status_code)
            self.assertEqual(204, (await client.delete("/documents/5.json", headers=key)).status_code)
            self.assertEqual([(1, 3)], self.db.execute(
                "SELECT customized_id,count(*) FROM custom_values WHERE customized_type='Document' GROUP BY 1").fetchall())

    async def test_upload_write_atomic_claims_and_reuse(self):
        oauth, _ = self._content_credentials()
        async with self._account_client(document_write_mode="oauth", news_write_mode="oauth") as client:
            path = "/projects/1/documents.json"
            item = {"token": "20.aa", "filename": "dir/notes?.txt", "description": " Draft "}
            ambiguous = {"document": {"title": "New", "uploads": [item]}, "attachments": []}
            self.assertEqual(400, (await client.post(path, headers=oauth, json=ambiguous)).status_code)
            self.db.executescript("UPDATE attachments SET filesize='unknown' WHERE id=20;")
            result = await client.post(path, headers=oauth, json={"document": {"title": "New", "uploads": [item]}})
            self.assertEqual(503, result.status_code)
            self.db.executescript("UPDATE attachments SET filesize=5 WHERE id=20;")
            for uploads, status in (([item, item], 422), ([item, {"token": "21.bb"}], 422),
                                    ([{"file": "invalid"}], 400), ([{"token": 12}], 400)):
                result = await client.post(path, headers=oauth, json={"document": {"title": "New", "uploads": uploads}})
                self.assertEqual(status, result.status_code)
            self.db.executescript("INSERT INTO settings VALUES('attachment_extensions_denied','.txt');")
            data = {"document": {"title": "Guide"}, "attachments": [item]}
            self.assertEqual(422, (await client.post(path, headers=oauth, json=data)).status_code)
            self.db.executescript("DELETE FROM settings WHERE name='attachment_extensions_denied';")
            pair = await asyncio.gather(*(client.post(path, headers=oauth, json=data) for _ in range(2)))
            self.assertEqual([201, 422], sorted(result.status_code for result in pair))
            self.assertEqual(5, self.db.execute("SELECT count(*) FROM documents").fetchone()[0])
            self.assertEqual(("Document", 5, "notes_.txt", "Draft"), self.db.execute(
                "SELECT container_type,container_id,filename,description FROM attachments WHERE id=20").fetchone())
            result = await client.put("/news/1.xml", headers=oauth, data={
                "news[title]": "Update", "attachments[0][token]": "20.aa",
            })
            self.assertEqual(422, result.status_code)
            self.assertEqual(("Release & notes",), self.db.execute("SELECT title FROM news WHERE id=1").fetchone())

    async def test_upload_write_xml_and_rollback(self):
        oauth, _ = self._content_credentials()
        async with self._account_client(news_write_mode="oauth") as client:
            xml = ('<news><title>News</title><description>New release</description><uploads type="array">'
                   '<upload><token>20.aa</token><filename>sample.txt</filename></upload></uploads></news>')
            headers = {**oauth, "Content-Type": "application/xml"}
            path = "/projects/1/news.xml"
            self.db.executescript("CREATE UNIQUE INDEX unique_filename ON attachments(filename) WHERE id IN (1,20);"
                                  "UPDATE attachments SET filename='sample.txt' WHERE id=1;")
            self.assertEqual(503, (await client.post(path, headers=headers, content=xml)).status_code)
            self.assertEqual((None,), self.db.execute("SELECT container_id FROM attachments WHERE id=20").fetchone())
            self.assertEqual(7, self.db.execute("SELECT count(*) FROM news").fetchone()[0])
            self.assertIsNone(self.db.execute("SELECT id FROM watchers WHERE watchable_type='News'").fetchone())
            self.db.executescript("DROP INDEX unique_filename;")
            self.assertEqual(204, (await client.post(path, headers=headers, content=xml)).status_code)
            self.assertEqual(("News", 8, "sample.txt"), self.db.execute(
                "SELECT container_type,container_id,filename FROM attachments WHERE id=20").fetchone())

    def _file_storage(self):
        root = self.path.parent / "files"
        root.mkdir(mode=0o700)
        self.db.executescript("""
            ALTER TABLE attachments ADD COLUMN disk_directory TEXT;
            ALTER TABLE attachments ADD COLUMN disk_filename TEXT;
        """)
        storage.initialize(self.path, root)
        return root

    def _disk_file(self, root, aid):
        directory, name = self.db.execute(
            "SELECT disk_directory,disk_filename FROM attachments WHERE id=?", (aid,)).fetchone()
        return root / directory / name

    async def _binary(self, client, auth, content, name="report.txt", expected=201):
        result = await client.post("/uploads.json", headers={**auth, "Content-Type": "application/octet-stream"},
                                   params={"filename": name}, content=content)
        self.assertEqual(expected, result.status_code)
        if expected == 201:
            item = result.json()["upload"]
            self.assertEqual(f"{item['id']}.{hashlib.sha256(content).hexdigest()}", item["token"])
            return item

    def _file_credentials(self):
        oauth, key = self._content_credentials()
        root = self._file_storage()
        self.db.executescript("""
            UPDATE roles SET permissions='---\n- :manage_files\n- :view_files\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='manage_files view_files view_project';
            ALTER TABLE members ADD COLUMN mail_notification INTEGER DEFAULT 0;
            ALTER TABLE users ADD COLUMN mail_notification TEXT DEFAULT 'none';
            ALTER TABLE email_addresses ADD COLUMN id INTEGER;
            ALTER TABLE email_addresses ADD COLUMN notify INTEGER DEFAULT 0;
            UPDATE email_addresses SET id=rowid;
        """)
        return oauth, key, root

    def _notice_credentials(self):
        oauth, key, root = self._file_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions='---\n- :manage_news\n- :add_documents\n- :edit_documents\n- :view_news\n- :view_documents\n' WHERE id=9;
            UPDATE roles SET permissions='---\n- :view_news\n' WHERE id=8;
            UPDATE oauth_access_tokens SET scopes='manage_news add_documents edit_documents';
            UPDATE users SET mail_notification='only_my_events',admin=0 WHERE id IN (21,23);
            INSERT INTO email_addresses VALUES(23,1,'reader@example.test',10,0);
            INSERT INTO settings VALUES('notified_events','---\n- news_added\n- document_added\n'),
                ('host_name','redmine.example'),('protocol','https');
            INSERT INTO groups_users VALUES(22,23);
            INSERT INTO watchers(watchable_type,watchable_id,user_id)
                SELECT 'EnabledModule',id,22 FROM enabled_modules WHERE project_id=1 AND name='news';
        """)
        content_mail.initialize(self.path)
        return oauth, key, root

    def _comment_credentials(self):
        oauth, key, _ = self._notice_credentials()
        self.db.executescript("""
            ALTER TABLE news ADD COLUMN comments_count INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE comments ADD COLUMN updated_on TEXT;
            UPDATE news SET comments_count=(SELECT count(*) FROM comments
                WHERE commented_type='News' AND commented_id=news.id);
            UPDATE roles SET permissions=permissions || '- :comment_news\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='comment_news view_news';
            UPDATE settings SET value='---\n- news_comment_added\n' WHERE name='notified_events';
            INSERT INTO settings VALUES('webhooks_enabled','1');
        """)
        return oauth, key

    async def test_news_comment_modes_permissions_and_redirects(self):
        oauth, key = self._comment_credentials()
        path = "/news/1/comments"
        form = {"comment[comments]": "Hello", "comment[author_id]": "23"}
        async with self._account_client(news_write_mode="oauth+api-key") as client:
            self.assertEqual(404, (await client.post(path, headers=oauth, data=form)).status_code)
        async with self._account_client(news_comment_mode="oauth") as client:
            self.assertEqual(401, (await client.post(path, data=form)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, data=form)).status_code)
            self.assertEqual(405, (await client.delete(path, headers=oauth)).status_code)
            self.assertEqual(405, (await client.post(path + "/1", headers=oauth, data=form)).status_code)
            self.assertEqual(400, (await client.post(path + "?a=b", headers=oauth, data=form)).status_code)
            self.assertEqual(404, (await client.post("/news/888/comments", headers=oauth, data=form)).status_code)
            for rid in (4, 5, 6):
                self.assertEqual(403, (await client.post(f"/news/{rid}/comments", headers=oauth, data=form)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='manage_news';")
            self.assertEqual(403, (await client.post(path, headers=oauth, data=form)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='comment_news';")
            result = await client.post(path, headers=oauth, data=form)
            self.assertEqual(302, result.status_code)
            self.assertEqual("https://redmine.example/news/1", result.headers["location"])
            self.assertEqual(["no-store"], result.headers.get_list("cache-control"))
            self.assertEqual((21, "Hello", 1), self.db.execute(
                "SELECT author_id,content,created_on=updated_on FROM comments WHERE id=5").fetchone())
            self.assertEqual(403, (await client.delete(path + "/5", headers=oauth)).status_code)
            self.db.executescript("UPDATE roles SET permissions='---\n- :view_news\n' WHERE id=9;")
            self.assertEqual(403, (await client.post(path, headers=oauth, data=form)).status_code)
            self.assertEqual((3,), self.db.execute("SELECT comments_count FROM news WHERE id=1").fetchone())

    async def test_news_comment_public_non_member_and_long_readback(self):
        oauth, _ = self._comment_credentials()
        self.db.executescript("""
            DELETE FROM members WHERE user_id=21 AND project_id=1;
            UPDATE roles SET permissions='---\n- :comment_news\n- :view_news\n' WHERE id=10;
            UPDATE oauth_access_tokens SET scopes='comment_news manage_news view_news';
        """)
        path = "/news/1/comments"
        content = "書" * 1500
        async with self._account_client(news_comment_mode="oauth", news_mode="oauth") as client:
            # The project's GroupNonMember assignment takes precedence over the built-in role.
            self.assertEqual(403, (await client.post(path, headers=oauth, json={"comment": {}})).status_code)
            self.db.executescript("UPDATE roles SET permissions=permissions || '- :comment_news\n- :manage_news\n' WHERE id=8;")
            response = await client.post(path, headers=oauth, json={"comment": {"comments": content}})
            self.assertEqual(302, response.status_code)
            result = await client.get("/news/1.json?include=comments", headers=oauth)
            self.assertEqual(content, result.json()["news"]["comments"][-1]["content"])
            self.assertEqual(403, (await client.delete(path + "/5", headers=oauth)).status_code)
            self.db.executescript("UPDATE projects SET is_public=0 WHERE id=1;")
            self.assertEqual(403, (await client.post(path, headers=oauth, json={"comment": {}})).status_code)

    async def test_news_comment_blank_and_deletion_scope(self):
        _, key = self._comment_credentials()
        path = "/news/1/comments"
        async with self._account_client(news_comment_mode="oauth+api-key") as client:
            for fields in ({"comments": " \t　"}, {"content": "Ignored"}, {}):
                self.assertEqual(302, (await client.post(path, headers=key, json={"comment": fields})).status_code)
            self.assertEqual(400, (await client.post(path, headers=key, json={"comment": {"comments": []}})).status_code)
            self.assertEqual(400, (await client.request("DELETE", path + "/2", headers=key, content=b"x")).status_code)
            for cid in ("3", "4", "999"):
                self.assertEqual(404, (await client.delete(path + "/" + cid, headers=key)).status_code)
            self.assertEqual((2,), self.db.execute("SELECT comments_count FROM news WHERE id=1").fetchone())
            self.assertEqual(302, (await client.delete(path + "/2", headers=key)).status_code)
            self.assertEqual(404, (await client.delete(path + "/2", headers=key)).status_code)
            self.assertEqual((1,), self.db.execute("SELECT comments_count FROM news WHERE id=1").fetchone())
            self.assertEqual([(1,), (3,), (4,)], self.db.execute("SELECT id FROM comments ORDER BY id").fetchall())
            self.assertEqual([("News", 1), ("Comment", 3)], self.db.execute("SELECT * FROM reactions").fetchall())
            self.assertIsNone(content_mail.queue.claim(self.path))

    async def test_news_comment_mail_article_watchers_and_stale_comments(self):
        oauth, key = self._comment_credentials()
        path = "/news/1/comments"
        headers = dict(oauth, **{"Content-Type": "application/xml"})
        body = b"<comment><comments>Review &amp; discuss</comments></comment>"
        async with self._account_client(news_comment_mode="oauth+api-key") as client:
            self.assertEqual(302, (await client.post(path, headers=headers, content=body)).status_code)
            self.assertIsNone(content_mail.queue.claim(self.path))
            self.db.executescript("""
                UPDATE users SET language='ja' WHERE id=23;
                UPDATE news SET created_on='2025-01-02 09:00:00+09:00' WHERE id=1;
                INSERT INTO watchers(watchable_type,watchable_id,user_id) VALUES('News',1,22),('News',2,23);
            """)
            self.assertEqual(302, (await client.post(path, headers=headers, content=body)).status_code)
            _, message = content_mail.queue.claim(self.path)
            self.assertEqual("reader@example.test", message["To"])
            self.assertEqual("Re: [Cookbook] ニュース: Release & notes", message["Subject"])
            self.assertRegex(str(message["Message-ID"]), r"^<redmine\.comment-6\.\d{14}\.23@")
            self.assertIn("<redmine.news-1.20250102000000.23@", str(message["References"]))
            self.assertIn("さんは書きました:", message.get_body(("plain",)).get_content())
            self.assertIn("Review &amp; discuss", message.get_body(("html",)).get_content())
            self.db.executescript("INSERT INTO watchers(watchable_type,watchable_id,user_id) VALUES('News',1,23);")
            self.assertEqual(302, (await client.post(path, headers=headers, content=body)).status_code)
            self.assertEqual(302, (await client.delete(path + "/7", headers=key)).status_code)
            self.assertIsNone(content_mail.queue.claim(self.path)[1])
            self.assertIsNone(content_mail.queue.claim(self.path))
            self.assertEqual(302, (await client.post(path, headers=headers, content=body)).status_code)
            self.db.executescript("DELETE FROM watchers WHERE watchable_type='News' AND watchable_id=1;")
            self.assertIsNone(content_mail.queue.claim(self.path)[1])

    async def test_news_comment_failed_counter_update_restores_reactions(self):
        _, key = self._comment_credentials()
        self.db.executescript("""
            CREATE TRIGGER stop_counter BEFORE UPDATE OF comments_count ON news
                BEGIN SELECT RAISE(ABORT, 'unavailable'); END;
        """)
        async with self._account_client(news_comment_mode="oauth+api-key") as client:
            self.assertEqual(503, (await client.delete("/news/1/comments/2", headers=key)).status_code)
        self.assertEqual((2,), self.db.execute("SELECT comments_count FROM news WHERE id=1").fetchone())
        self.assertEqual((1,), self.db.execute("SELECT commented_id FROM comments WHERE id=2").fetchone())
        self.assertEqual(("Comment",), self.db.execute("SELECT reactable_type FROM reactions WHERE reactable_id=2").fetchone())

    async def test_news_comment_queue_upgrade_preserves_mail_and_rolls_back(self):
        oauth, _ = self._comment_credentials()
        self.db.executescript("""
            ALTER TABLE python_content_notifications DROP COLUMN comment_id;
            ALTER TABLE python_content_notifications DROP COLUMN comment_stamp;
            INSERT INTO watchers(watchable_type,watchable_id,user_id) VALUES('News',1,23);
            DELETE FROM settings WHERE name='webhooks_enabled';
            UPDATE settings SET value='---\n- news_added\n- news_comment_added\n' WHERE name='notified_events';
            UPDATE oauth_access_tokens SET scopes='manage_news comment_news';
        """)
        async with self._account_client(news_comment_mode="oauth", news_write_mode="oauth") as client:
            news = {"news": {"title": "Old queue", "description": "Notice"}}
            self.assertEqual(204, (await client.post("/projects/1/news.json", headers=oauth, json=news)).status_code)
            claimed, message = content_mail.queue.claim(self.path)
            self.assertEqual("[Cookbook] News: Old queue", message["Subject"])
            self.assertEqual(204, (await client.post("/projects/1/news.json", headers=oauth, json=news)).status_code)
            path = "/news/1/comments"
            data = {"comment": {"comments": "New reply"}}
            self.assertEqual(503, (await client.post(path, headers=oauth, json=data)).status_code)
            self.assertEqual((2,), self.db.execute("SELECT comments_count FROM news WHERE id=1").fetchone())
            self.assertEqual((4,), self.db.execute("SELECT count(*) FROM comments").fetchone())
            content_mail.initialize(self.path)
            content_mail.initialize(self.path)
            self.assertEqual(("sending",), self.db.execute(
                "SELECT state FROM python_content_notifications WHERE id=?", (claimed,)).fetchone())
            self.assertEqual(302, (await client.post(path, headers=oauth, json=data)).status_code)
        self.assertEqual("[Cookbook] News: Old queue", content_mail.queue.claim(self.path)[1]["Subject"])
        self.assertIn("New reply", content_mail.queue.claim(self.path)[1].get_body(("plain",)).get_content())
        self.assertIsNone(content_mail.queue.claim(self.path))

    def _webhook_credentials(self):
        credentials = self._notice_credentials()
        self.db.executescript("""
            CREATE TABLE webhooks(id INTEGER PRIMARY KEY, user_id INTEGER, events TEXT, active INTEGER, url TEXT, secret TEXT);
            CREATE TABLE projects_webhooks(project_id INTEGER, webhook_id INTEGER);
            INSERT INTO settings VALUES('webhooks_enabled','1');
            UPDATE roles SET permissions=permissions || '- :use_webhooks\n' WHERE id=9;
            INSERT INTO webhooks VALUES
                (1,21,'---\n- news.created\n- news.updated\n- news.deleted\n',1,'https://test.example/send',NULL),
                (2,21,'---\n- news.created\n',0,'https://test.example/disabled',NULL),
                (3,21,'---\n- issue.created\n',1,'https://test.example/issues',NULL),
                (4,21,'---\n- news.created\n',1,'https://test.example/other',NULL),
                (5,23,'---\n- news.created\n',1,'https://test.example/other-user',NULL);
            INSERT INTO projects_webhooks VALUES(1,1),(1,1),(1,2),(1,3),(2,4),(1,5);
        """)
        return credentials

    async def test_news_webhook_atomic_queue_and_deleted_snapshot(self):
        oauth, key, root = self._webhook_credentials()
        async with self._account_client(files=root, news_write_mode="oauth+api-key", attachment_write_mode="oauth") as client:
            entry = await self._binary(client, oauth, b"report")
            payload = {"news": {"title": "First", "description": "A & B", "uploads": [{"token": entry["token"]}]}}
            path = "/projects/1/news.json"
            self.assertEqual(503, (await client.post(path, headers=oauth, json=payload)).status_code)
            self.assertEqual((0,), self.db.execute("SELECT count(*) FROM python_content_notifications").fetchone())
            self.assertEqual((7,), self.db.execute("SELECT count(*) FROM news").fetchone())
            webhooks.initialize(self.path)
            webhooks.initialize(self.path)
            self.assertEqual(204, (await client.post(path, headers=oauth, json=payload)).status_code)
            self.assertEqual((1,), self.db.execute("SELECT count(*) FROM python_content_notifications").fetchone())
            rid = self.db.execute("SELECT id FROM news WHERE title='First'").fetchone()[0]
            detail = f"/news/{rid}.xml"
            changed = {"news": {"title": "Second"}}
            self.assertEqual(204, (await client.put(detail, headers=key, json=changed)).status_code)
            self.assertEqual(204, (await client.delete(detail, headers=oauth)).status_code)
        with patch("python_core_webhook_http.post", return_value="sent") as send:
            for event, title in (("news.created", "First"), ("news.updated", "Second"), ("news.deleted", "Second")):
                self.assertEqual("sent", webhooks.deliver_next(self.path, None))
                url, secret, raw, _ = send.call_args.args
                self.assertEqual("https://test.example/send", url)
                self.assertIsNone(secret)
                self.assertEqual(event, json.loads(raw)["type"])
                self.assertEqual(title, json.loads(raw)["data"]["news"]["title"])
                self.assertIn(b"A \\u0026 B", raw)
            self.assertEqual("empty", webhooks.deliver_next(self.path, None))
            self.assertEqual(3, send.call_count)

    async def test_news_webhook_uncertain_or_interrupted_delivery_is_not_repeated(self):
        oauth, _, _ = self._webhook_credentials()
        webhooks.initialize(self.path)
        async with self._account_client(news_write_mode="oauth") as client:
            for title in ("First", "Second"):
                edited = await client.patch("/news/1.json", headers=oauth, json={"news": {"title": title}})
                self.assertEqual(204, edited.status_code)
        with patch("python_core_webhook_http.post", side_effect=["uncertain", InterruptedError]) as send:
            self.assertEqual("uncertain", webhooks.deliver_next(self.path, None))
            with self.assertRaises(InterruptedError):
                webhooks.deliver_next(self.path, None)
            self.assertEqual("empty", webhooks.deliver_next(self.path, None))
            self.assertEqual(2, send.call_count)
        self.assertEqual([("uncertain",), ("sending",)], self.db.execute(
            "SELECT state FROM python_webhook_deliveries ORDER BY id").fetchall())

    async def test_news_webhook_rechecks_owner_subscription_and_project(self):
        oauth, _, _ = self._webhook_credentials()
        webhooks.initialize(self.path)
        baseline = sqlite3.connect(":memory:")
        self.addCleanup(baseline.close)
        self.db.backup(baseline)
        async with self._account_client(news_write_mode="oauth") as client:
            for change in (
                "UPDATE webhooks SET url='https://test.example/changed' WHERE id=1",
                "UPDATE webhooks SET active=0", "UPDATE webhooks SET events=NULL",
                "UPDATE webhooks SET user_id=23", "UPDATE users SET status=3 WHERE id=21",
                "UPDATE roles SET permissions='---\n- :use_webhooks\n' WHERE id IN (8,9)",
                "UPDATE roles SET permissions='---\n- :view_news\n' WHERE id=9",
                "DELETE FROM projects_webhooks WHERE webhook_id=1",
                "DELETE FROM enabled_modules WHERE name='news'",
                "UPDATE settings SET value='0' WHERE name='webhooks_enabled'",
            ):
                update = {"news": {"title": "Update"}}
                self.assertEqual(204, (await client.patch("/news/1.json", headers=oauth, json=update)).status_code)
                with self.db:
                    self.db.execute(change)
                with patch("python_core_webhook_http.post", return_value="sent") as send:
                    self.assertEqual("skipped", webhooks.deliver_next(self.path, None), change)
                    send.assert_not_called()
                baseline.backup(self.db)

    async def test_content_notice_missing_queue_and_uncertain_smtp(self):
        oauth, _, root = self._notice_credentials()
        self.db.executescript("DROP TABLE python_content_notifications;")
        async with self._account_client(files=root, news_write_mode="oauth", attachment_write_mode="oauth") as client:
            item = await self._binary(client, oauth, b"x" * 1536, "A&B.txt")
            payload = {"news": {"title": "One\r\nTwo", "description": "Update", "uploads": [{"token": item["token"]}]}}
            path = "/projects/1/news.json"
            self.assertEqual(503, (await client.post(path, headers=oauth, json=payload)).status_code)
            self.assertEqual((7,), self.db.execute("SELECT count(*) FROM news").fetchone())
            self.assertEqual((0,), self.db.execute("SELECT count(*) FROM watchers WHERE watchable_type='News'").fetchone())
            content_mail.initialize(self.path)
            content_mail.initialize(self.path)
            self.assertEqual(204, (await client.post(path, headers=oauth, json=payload)).status_code)
        with patch("python_core_project_mail.smtplib.SMTP") as smtp:
            relay = smtp.return_value
            relay.send_message.side_effect = smtplib.SMTPServerDisconnected("No final response")
            with self.assertRaises(smtplib.SMTPServerDisconnected):
                content_mail.queue.deliver_next(self.path, 2525)
            message = relay.send_message.call_args.args[0]
            self.assertEqual("[Cookbook] News: One Two", message["Subject"])
            self.assertIn("A&B.txt (1.5 KB)", message.get_body(("plain",)).get_content())
            self.assertIn("A&amp;B.txt", message.get_body(("html",)).get_content())
            self.assertFalse(content_mail.queue.deliver_next(self.path, 2525))
            relay.send_message.assert_called_once()
            self.assertEqual(("sending",), self.db.execute("SELECT state FROM python_content_notifications").fetchone())

    async def test_content_notice_module_watches_members_and_visibility(self):
        oauth, _, _ = self._notice_credentials()
        attrs = {"news": {"title": "Status", "description": "Hello <reader>"}}
        path = "/projects/1/news.json"
        sql = "SELECT count(*) FROM python_content_notifications"
        async with self._account_client(news_write_mode="oauth") as client:
            self.assertEqual(204, (await client.post(path, headers=oauth, json=attrs)).status_code)
            self.assertEqual((1,), self.db.execute(sql).fetchone())
            self.db.executescript("UPDATE projects SET is_public=0 WHERE id=1;")
            self.assertIsNone(content_mail.queue.claim(self.path)[1])
            self.assertEqual(204, (await client.post(path, headers=oauth, json=attrs)).status_code)
            self.assertEqual((1,), self.db.execute(sql).fetchone())
            self.db.executescript("""
                INSERT INTO members VALUES(11,23,1,0);
                INSERT INTO member_roles VALUES(11,9,19,NULL);
                INSERT INTO watchers(watchable_type,watchable_id,user_id)
                    SELECT 'EnabledModule',id,23 FROM enabled_modules WHERE project_id=1 AND name='news';
            """)
            self.assertEqual(204, (await client.post(path, headers=oauth, json=attrs)).status_code)
            self.assertEqual((2,), self.db.execute(sql).fetchone())
            self.db.executescript("UPDATE users SET mail_notification='none' WHERE id=23;")
            self.assertIsNone(content_mail.queue.claim(self.path)[1])
            self.db.executescript("""
                DELETE FROM watchers WHERE watchable_type='EnabledModule';
                UPDATE users SET mail_notification='only_assigned',language='ja' WHERE id=23;
            """)
            self.assertEqual(204, (await client.post(path, headers=oauth, json=attrs)).status_code)
            _, notice = content_mail.queue.claim(self.path)
            self.assertEqual("reader@example.test", notice["To"])
            self.assertEqual("[Cookbook] ニュース: Status", notice["Subject"])
            self.assertEqual(str(notice["Message-ID"]), str(notice["References"]))
            self.assertIn("Hello &lt;reader&gt;", notice.get_body(("html",)).get_content())
            self.assertIsNone(content_mail.queue.claim(self.path))

    async def test_content_notice_document_attachment_permissions_and_callbacks(self):
        oauth, key, root = self._notice_credentials()
        self.db.executescript("""
            INSERT INTO members VALUES(11,23,1,1);
            INSERT INTO member_roles VALUES(11,9,19,NULL);
            UPDATE users SET language='ja' WHERE id=23;
        """)
        path = "/documents/1/add_attachment"
        async with self._account_client(files=root, document_write_mode="oauth", attachment_write_mode="oauth") as client:
            one = await self._binary(client, oauth, b"one")
            two = await self._binary(client, oauth, b"two")
            self.assertEqual(404, (await client.post(path, headers=oauth, json={})).status_code)
            update = {"document": {"uploads": [{"token": one["token"]}]}}
            self.assertEqual(204, (await client.put("/documents/1.json", headers=oauth, json=update)).status_code)
            self.assertIsNone(content_mail.queue.claim(self.path))
        async with self._account_client(files=root, document_attachment_mode="oauth") as client:
            form = {"attachments[1][token]": two["token"], "attachments[1][filename]": "manual.txt"}
            self.assertEqual(401, (await client.post(path, data=form)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, data=form)).status_code)
            self.assertEqual(405, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(400, (await client.post(path, headers=oauth, data=dict(form, version_id=1))).status_code)
            self.db.executescript("""
                UPDATE roles SET permissions='---\n- :edit_documents\n- :view_documents\n' WHERE id=9;
                UPDATE oauth_access_tokens SET scopes='add_documents';
            """)
            self.assertEqual(403, (await client.post(path, headers=oauth, data=form)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='edit_documents';")
            result = await client.post(path, headers=oauth, data=form)
            self.assertEqual((302, "https://redmine.example/documents/1"), (result.status_code, result.headers["location"]))
            self.assertEqual(["no-store"], result.headers.get_list("cache-control"))
            self.assertEqual(400, (await client.post(path, headers=oauth, data=form)).status_code)
            _, notice = content_mail.queue.claim(self.path)
            self.assertEqual("[Cookbook] 新しいファイル: manual.txt", notice["Subject"])
            text = notice.get_body(("plain",)).get_content()
            self.assertIn("文書: ", text)
            self.assertIn("- manual.txt\n\nhttps://redmine.example/documents/1", text)
            self.assertNotIn("report.txt", text)
            self.db.executescript("""
                UPDATE roles SET permissions='---\n- :add_documents\n- :view_documents\n' WHERE id=9;
                UPDATE oauth_access_tokens SET scopes='add_documents';
                DELETE FROM settings WHERE name='notified_events';
            """)
            async with self._account_client(files=root, attachment_write_mode="oauth") as uploader:
                extra = await self._binary(uploader, oauth, b"extra")
            data = {"attachments": [{"token": extra["token"]}]}
            self.assertEqual(302, (await client.post(path, headers=oauth, json=data)).status_code)
            self.assertIsNone(content_mail.queue.claim(self.path))

    async def test_content_notice_transaction_and_recipient_revalidation(self):
        _, key, root = self._notice_credentials()
        path = "/projects/1/documents.json"
        payload = {"document": {"title": "Guide", "category_id": 4}}
        self.db.executescript("""
            INSERT INTO members VALUES(11,23,1,0);
            INSERT INTO member_roles VALUES(11,9,19,NULL);
        """)
        async with self._account_client(files=root, document_write_mode="oauth+api-key",
                                        attachment_write_mode="oauth+api-key") as client:
            self.assertEqual(201, (await client.post(path, headers=key, json=payload)).status_code)
            self.assertIsNone(content_mail.queue.claim(self.path))
            item = await self._binary(client, key, b"content")
            payload["document"]["uploads"] = [{"token": item["token"]}]
            self.db.executescript("""
                UPDATE members SET mail_notification=1 WHERE id=11;
                CREATE TRIGGER unavailable BEFORE INSERT ON python_content_notifications
                    BEGIN SELECT RAISE(ABORT,'offline'); END;
            """)
            self.assertEqual(503, (await client.post(path, headers=key, json=payload)).status_code)
            self.assertEqual((1,), self.db.execute("SELECT count(*) FROM documents WHERE title='Guide'").fetchone())
            self.assertEqual((None,), self.db.execute(
                "SELECT container_id FROM attachments WHERE id=?", (item["id"],)).fetchone())
            self.db.executescript("DROP TRIGGER unavailable;")
            created = await client.post(path, headers=key, json=payload)
            self.assertEqual(201, created.status_code)
            self.db.executescript("UPDATE roles SET permissions='---\n- :add_documents\n' WHERE id=9;")
            self.assertIsNone(content_mail.queue.claim(self.path)[1])
            self.db.executescript("UPDATE roles SET permissions='---\n- :add_documents\n- :view_documents\n' WHERE id=9;")
            payload["document"].pop("uploads")
            doc = (await client.post(path, headers=key, json=payload)).json()["document"]["id"]
            with self.db:
                self.db.execute("DELETE FROM documents WHERE id=?", (doc,))
            self.assertIsNone(content_mail.queue.claim(self.path)[1])
            self.assertIsNone(content_mail.queue.claim(self.path))

    async def test_file_write_modes_permissions_and_project_version_ownership(self):
        oauth, key, root = self._file_credentials()
        path = "/projects/cookbook/files.json"
        async with self._account_client(files=root, attachment_write_mode="oauth", file_mode="oauth+api-key") as client:
            item = await self._binary(client, oauth, b"contents")
            payload = {"file": {"token": item["token"]}}
            self.assertEqual(405, (await client.post(path, headers=key, json=payload)).status_code)
        async with self._account_client(files=root, file_write_mode="oauth", file_mode="oauth",
                                        download_mode="oauth") as client:
            self.assertEqual(401, (await client.post(path, json=payload)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, json=payload)).status_code)
            for pid in (2, 3, 4, 5):
                result = await client.post(f"/projects/{pid}/files.json", headers=oauth, json=payload)
                self.assertEqual(403, result.status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_files view_project';")
            self.assertEqual(403, (await client.post(path, headers=oauth, json=payload)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='manage_files view_files view_project';")
            for version in (10, 999, True, [], "17x"):
                response = await client.post(path, headers=oauth, json=dict(payload, version_id=version))
                self.assertEqual(400, response.status_code)
            self.assertEqual(400, (await client.post(path + "?version_id=17", headers=oauth,
                                                     json=dict(payload, version_id=17))).status_code)
            data = f"<file><token>{item['token']}</token><version_id>17</version_id><filename>v17.txt</filename></file>"
            result = await client.post("/projects/1/files.xml", headers={**oauth, "Content-Type": "application/xml"},
                                       content=data)
            self.assertEqual((204, b""), (result.status_code, result.content))
            self.assertEqual(404, (await client.post(path, headers=oauth, json=payload)).status_code)
            response = await client.get(path, headers=oauth)
            entry = next(f for f in response.json()["files"] if f["id"] == item["id"])
            self.assertEqual({"id": 17, "name": "Stable"}, entry["version"])
            self.assertEqual(b"contents", (await client.get(entry["content_url"], headers=oauth)).content)
            self.assertEqual(0, self.db.execute("SELECT count(*) FROM python_file_notifications").fetchone()[0])

    async def test_file_write_batch_verification_and_rollback(self):
        _, key, root = self._file_credentials()
        path = "/projects/1/files.json"
        async with self._account_client(files=root, file_write_mode="oauth+api-key",
                                        attachment_write_mode="oauth+api-key") as client:
            first = await self._binary(client, key, b"a")
            second = await self._binary(client, key, b"b")
            one, two = {"token": first["token"]}, {"token": second["token"]}
            malformed = await client.post(path, headers={**key, "Content-Type": "application/json"},
                                          content=b'{"file":{"filename":"missing.txt",}}')
            self.assertEqual(400, malformed.status_code)
            for data in ({"file": {}}, {"attachments": []}, {"attachments": {"0": {}}}, {"file": {"token": "21.bb"}}):
                self.assertEqual(404, (await client.post(path, headers=key, json=data)).status_code)
            for data in ({"file": one, "attachments": [two]}, {"attachments": [one, one]},
                         {"attachments": [one, {"token": "21.bb"}]}):
                self.assertEqual(400, (await client.post(path, headers=key, json=data)).status_code)
            batch = {"attachments": [one, two]}
            disk = self._disk_file(root, second["id"])
            disk.write_bytes(b"X")
            self.assertEqual(503, (await client.post(path, headers=key, json=batch)).status_code)
            disk.write_bytes(b"b")
            self.db.executescript("""
                UPDATE users SET mail_notification='all' WHERE id=21;
                INSERT INTO user_preferences(user_id,others) VALUES(21,'---\n:no_self_notified: false\n');
                INSERT INTO settings VALUES('notified_events','---\n- file_added\n');
                CREATE TRIGGER unavailable BEFORE INSERT ON python_file_notifications
                    BEGIN SELECT RAISE(ABORT,'queue offline'); END;
            """)
            self.assertEqual(503, (await client.post(path, headers=key, json=batch)).status_code)
            self.assertEqual(0, self.db.execute(
                "SELECT count(*) FROM attachments WHERE id>? AND container_id IS NOT NULL", (21,)).fetchone()[0])
            self.db.executescript("DROP TRIGGER unavailable;")
            form = {"attachments[1][token]": first["token"], "attachments[0][token]": second["token"],
                    "attachments[0][filename]": "b.txt", "version_id": ""}
            self.assertEqual(204, (await client.post(path, headers=key, data=form)).status_code)
            self.assertEqual([("Project", 1), ("Project", 1)], self.db.execute(
                "SELECT container_type,container_id FROM attachments WHERE id>21").fetchall())
            _, notice = file_mail._claim(self.path)
            self.assertEqual("[Cookbook] New file: b.txt and 1 file", notice["Subject"])

    async def test_file_notification_skips_changed_addresses_names_and_events(self):
        oauth, _, root = self._file_credentials()
        self.db.executescript("""
            UPDATE users SET mail_notification='all' WHERE id=21;
            INSERT INTO settings VALUES('notified_events','---\n- file_added\n'),('default_users_no_self_notified','0');
        """)
        async with self._account_client(files=root, file_write_mode="oauth", attachment_write_mode="oauth") as client:
            for change in ("UPDATE email_addresses SET address='changed@example.test' WHERE is_default=1",
                           "UPDATE attachments SET filename='different.txt' WHERE container_type='Project'",
                           "DELETE FROM settings WHERE name='notified_events'"):
                item = await self._binary(client, oauth, b"content")
                result = await client.post("/projects/1/files.json", headers=oauth, json={"file": {"token": item["token"]}})
                self.assertEqual(204, result.status_code)
                with self.db:
                    self.db.execute(change)
                self.assertIsNone(file_mail._claim(self.path)[1])
        self.assertEqual(3, self.db.execute(
            "SELECT count(*) FROM python_file_notifications WHERE state='skipped'").fetchone()[0])

    async def test_file_notification_rechecks_preferences_and_files(self):
        oauth, key, root = self._file_credentials()
        self.db.executescript("""
            UPDATE users SET mail_notification='all' WHERE id=21;
            INSERT INTO user_preferences(user_id,others) VALUES(21,'---\n:no_self_notified: ''1''\n');
            INSERT INTO members VALUES(10,23,1,1);
            INSERT INTO member_roles VALUES(10,9,12,NULL);
            UPDATE users SET admin=0,language='ja' WHERE id=23;
            INSERT INTO email_addresses VALUES(23,1,'receiver@example.test',10,0),(23,0,'alt@example.test',11,1);
            INSERT INTO settings VALUES('notified_events','---\n- file_added\n'),('protocol','https'),
                ('host_name','redmine.example');
        """)
        async with self._account_client(files=root, file_write_mode="oauth+api-key", attachment_write_mode="oauth") as client:
            for i in range(3):
                item = await self._binary(client, oauth, b"shared", "A&B.txt")
                result = await client.post("/projects/1/files.xml?version_id=17", headers=key,
                                           data={"file[token]": item["token"]})
                self.assertEqual(204, result.status_code)
        sql = "SELECT state FROM python_file_notifications ORDER BY id"
        self.assertEqual([("pending",)] * 6, self.db.execute(sql).fetchall())
        self.db.executescript("UPDATE email_addresses SET notify=0 WHERE id=11;")
        with patch("python_core_project_mail.smtplib.SMTP") as smtp:
            smtp.side_effect = ConnectionRefusedError
            with self.assertRaises(ConnectionRefusedError):
                file_mail.deliver_next(self.path, 2525)
            self.assertEqual(("pending",), self.db.execute(sql).fetchone())
            smtp.side_effect = None
            self.assertTrue(file_mail.deliver_next(self.path, 2525))
            message = smtp.return_value.send_message.call_args.args[0]
            self.assertEqual("receiver@example.test", message["To"])
            self.assertEqual("[Cookbook] 新しいファイル: A&B.txt", message["Subject"])
            self.assertIn("バージョン: Stable\n- A&B.txt\n\nhttps://redmine.example/projects/cookbook/files",
                          message.get_body(("plain",)).get_content())
            self.assertIn("A&amp;B.txt", message.get_body(("html",)).get_content())
            with self.db:
                self.db.execute("DELETE FROM attachments WHERE id=?", (item["id"] - 1,))
            self.assertIsNone(file_mail._claim(self.path)[1])
            self.assertIsNone(file_mail._claim(self.path)[1])
            self.db.executescript("UPDATE roles SET permissions='--- []' WHERE id=9;")
            self.assertFalse(file_mail.deliver_next(self.path, 2525))
            smtp.return_value.send_message.assert_called_once()
        self.assertEqual([("sent",)] + [("skipped",)] * 5, self.db.execute(sql).fetchall())

    async def test_attachment_download_modes_and_storage(self):
        oauth, key = self._content_credentials()
        root = self._file_storage()
        async with self._account_client(files=root, attachment_write_mode="oauth", download_mode="oauth") as client:
            item = await self._binary(client, oauth, b"plain", "café 1.txt")
            aid = item["id"]
            path = f"/attachments/download/{aid}"
            self.assertEqual(404, (await self.client.get(path)).status_code)
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertEqual(405, (await client.post(path, headers=oauth)).status_code)
            self.assertEqual(400, (await client.get(path + "?a=1", headers=oauth)).status_code)
            self.assertEqual(404, (await client.get(path + "/other", headers=oauth)).status_code)
            self.assertEqual(404, (await client.get(path + "%2Fcaf%C3%A9%201.txt", headers=oauth)).status_code)
            response = await client.get(path + "/caf%C3%A9%201.txt", headers=oauth)
            self.assertEqual((200, b"plain"), (response.status_code, response.content))
            self.assertEqual("text/plain", response.headers["content-type"])
            self.assertEqual("attachment; filename=\"cafe 1.txt\"; filename*=UTF-8''caf%C3%A9%201.txt",
                             response.headers["content-disposition"])
            self.assertEqual("private, no-store", response.headers["cache-control"])
            self.assertIn("sandbox", response.headers["content-security-policy"])
            self.assertEqual("nosniff", response.headers["x-content-type-options"])
            with self.db:
                self.db.execute("UPDATE attachments SET author_id=22 WHERE id=?", (aid,))
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual((0,), self.db.execute("SELECT downloads FROM attachments WHERE id=?", (aid,)).fetchone())

    async def test_attachment_download_project_and_version_visibility(self):
        oauth, key = self._content_credentials()
        root = self._file_storage()
        async with self._account_client(files=root, attachment_write_mode="oauth", download_mode="oauth+api-key") as client:
            aid = (await self._binary(client, oauth, b"content", "manual.pdf"))["id"]
            path = f"/attachments/download/{aid}"
            with self.db:
                self.db.execute("UPDATE attachments SET container_id=1,container_type='Project' WHERE id=?", (aid,))
                self.db.execute("UPDATE roles SET permissions='---\n- :view_files\n' WHERE id=9")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_files view_project';")
            response = await client.get(path, headers=oauth)
            self.assertEqual(200, response.status_code)
            self.assertTrue(response.headers["content-disposition"].startswith("inline;"))
            headers = {**oauth, "If-None-Match": response.headers["etag"], "Range": "bytes=2-3"}
            self.assertEqual(304, (await client.get(path, headers=headers)).status_code)
            with self.db:
                self.db.execute("UPDATE attachments SET container_id=17,container_type='Version' WHERE id=?", (aid,))
            head = await client.head(path, headers=key)
            self.assertEqual((200, "7", b""), (head.status_code, head.headers["content-length"], head.content))
            partial = await client.get(path, headers={**key, "Range": "bytes=1-3"})
            self.assertEqual((206, b"ont"), (partial.status_code, partial.content))
            self.assertEqual(416, (await client.get(path, headers={**key, "Range": "bytes=7-"})).status_code)
            self.db.executescript("DELETE FROM enabled_modules WHERE name='files';")
            self.assertEqual(403, (await client.get(path, headers=headers)).status_code)
            self.db.executescript("INSERT INTO enabled_modules(project_id,name) VALUES(1,'files');")
            disk = self._disk_file(root, aid)
            disk.write_bytes(b"contenX")
            self.assertEqual(503, (await client.get(path, headers={**key, "Range": "bytes=0-1"})).status_code)
            self.assertEqual(503, (await client.get(path, headers=headers)).status_code)
            disk.unlink()
            self.assertEqual(404, (await client.get(path, headers=key)).status_code)
            self.assertEqual((4,), self.db.execute("SELECT downloads FROM attachments WHERE id=?", (aid,)).fetchone())

    async def test_attachment_download_slow_clients_release_database_and_transfer_slots(self):
        _, key = self._content_credentials()
        root = self._file_storage()
        async with self._account_client(files=root, attachment_write_mode="oauth+api-key") as client:
            aid = (await self._binary(client, key, b"data", "資料.txt"))["id"]
        app = PythonCore(self.path, "redmine.example", files=root, download_mode="oauth+api-key")
        scope = {"type": "http", "method": "GET", "scheme": "https", "path": f"/attachments/download/{aid}/資料.txt",
                 "headers": [(b"host", b"redmine.example"), (b"x-redmine-api-key", key["X-Redmine-API-Key"].encode())]}
        started = asyncio.Queue()
        resume = asyncio.Event()

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(event):
            if event["type"] == "http.response.start":
                started.put_nowait(event["status"])
            elif event["body"]:
                self.assertEqual(b"data", event["body"])
                await resume.wait()

        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            first = tasks.create_task(app(scope, receive, send))
            tasks.create_task(app(scope, receive, send))
            self.assertEqual(200, await started.get())
            self.assertEqual(200, await started.get())
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
            await app(scope, receive, send)
            self.assertEqual(503, await started.get())
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            tasks.create_task(app(scope, receive, send))
            self.assertEqual(200, await started.get())
            resume.set()

    async def test_attachment_download_ranges(self):
        _, key = self._content_credentials()
        root = self._file_storage()
        async with self._account_client(files=root, attachment_write_mode="oauth+api-key",
                                        download_mode="oauth+api-key") as client:
            data = bytes(range(256)) * 1025
            aid = (await self._binary(client, key, data))["id"]
            path = f"/attachments/download/{aid}"
            full = await client.get(path, headers=key)
            self.assertEqual(data, full.content)
            for interval, start, stop in (("0-0", 0, 1), ("131070-131080", 131070, 131081), ("200000-", 200000, len(data)),
                                          ("-5", len(data) - 5, len(data)), ("3-999999", 3, len(data))):
                response = await client.get(path, headers={**key, "Range": "bytes=" + interval})
                self.assertEqual(206, response.status_code)
                self.assertEqual(f"bytes {start}-{stop - 1}/{len(data)}", response.headers["content-range"])
                self.assertEqual(str(stop - start), response.headers["content-length"])
                self.assertEqual(data[start:stop], response.content)
            for request in ({"Range": "bytes=1-3", "If-Range": full.headers["etag"]},
                            {"Range": "items=2-3"}, {"Range": "bytes=0-1,4-5"}):
                self.assertEqual(data, (await client.get(path, headers={**key, **request})).content)
            empty = (await self._binary(client, key, b""))["id"]
            path = f"/attachments/download/{empty}"
            self.assertEqual(200, (await client.get(path, headers=key)).status_code)
            response = await client.get(path, headers={**key, "Range": "bytes=-5"})
            self.assertEqual(416, response.status_code)
            self.assertEqual("bytes */0", response.headers["content-range"])

    async def test_binary_upload_access_and_revalidation(self):
        oauth, key = self._content_credentials()
        root = self._file_storage()
        self.assertEqual(404, (await self.client.post("/uploads.json", content=b"")).status_code)
        async with self._account_client(files=root, attachment_write_mode="oauth") as client:
            self.assertEqual(405, (await client.get("/uploads.json")).status_code)
            await self._binary(client, {}, b"data", expected=401)
            await self._binary(client, key, b"data", expected=403)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            await self._binary(client, oauth, b"data", expected=403)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='add_documents';")
            self.assertEqual(406, (await client.post("/uploads.xml", headers=oauth, json={})).status_code)
            headers = {**oauth, "Content-Type": "application/octet-stream", "Content-Length": "4"}

            async def revoked():
                yield b"da"
                self.db.executescript("UPDATE oauth_access_tokens SET revoked_at=datetime('now');")
                yield b"ta"

            result = await client.post("/uploads.xml", headers=headers, content=revoked())
            self.assertEqual(401, result.status_code)
            self.assertEqual([root / storage.MARKER], list(root.iterdir()))
            self.assertEqual(21, self.db.execute("SELECT max(id) FROM attachments").fetchone()[0])

    async def test_binary_upload_empty_limits_formats_and_partial_body(self):
        oauth, _ = self._content_credentials()
        root = self._file_storage()
        self.db.executescript("""
            INSERT INTO settings VALUES('attachment_extensions_denied','exe, .BAT'),('attachment_max_size','1');
        """)
        async with self._account_client(files=root, attachment_write_mode="oauth") as client:
            await self._binary(client, oauth, b"x" * 1025, expected=422)
            await self._binary(client, oauth, b"data", "dir/x.Bat", expected=422)
            headers = {**oauth, "Content-Type": "application/octet-stream"}
            for length in ("2", "7", "004"):
                result = await client.post("/uploads.xml", headers={**headers, "Content-Length": length}, content=b"data")
                self.assertEqual(400, result.status_code)
            self.assertEqual([root / storage.MARKER], list(root.iterdir()))
            result = await client.post("/uploads.xml", headers=headers, content=b"")
            self.assertEqual(201, result.status_code)
            aid = int(ElementTree.fromstring(result.content).findtext("id"))
            self.assertEqual(b"", self._disk_file(root, aid).read_bytes())
            self.assertRegex(self._disk_file(root, aid).name, r"^[0-9]{12}_[0-9a-f]{32}$")
            item = await self._binary(client, oauth, bytes(range(256)) * 4, "dir/ü?\0.txt")
            self.assertEqual(("ü_.txt", "text/plain"), self.db.execute(
                "SELECT filename,content_type FROM attachments WHERE id=?", (item["id"],)).fetchone())
            self.assertRegex(self._disk_file(root, item["id"]).name, r"^[0-9]{12}_[a-f0-9]{32}\.txt$")

    async def test_attachment_write_metadata_and_last_reference_cleanup(self):
        oauth, key = self._content_credentials()
        root = self._file_storage()
        data = bytes(range(256)) * 300
        async with self._account_client(files=root, attachment_write_mode="oauth+api-key",
                                        attachment_mode="oauth", document_write_mode="oauth+api-key") as client:
            first, second = await asyncio.gather(self._binary(client, oauth, data), self._binary(client, key, data))
            disk = self._disk_file(root, first["id"])
            self.assertEqual(disk, self._disk_file(root, second["id"]))
            self.assertEqual(data, disk.read_bytes())
            path = f"/attachments/{first['id']}.json"
            self.assertEqual(200, (await client.get(path, headers=oauth)).status_code)
            attrs = {"attachment": {"filename": "dir/file.txt", "description": "Updated", "author_id": 23}}
            self.assertEqual(204, (await client.patch(path, headers=key, json=attrs)).status_code)
            self.assertEqual(("file.txt", "Updated", 21), self.db.execute(
                "SELECT filename,description,author_id FROM attachments WHERE id=?", (first["id"],)).fetchone())
            self.db.executescript("UPDATE tokens SET user_id=23;")
            self.assertEqual(403, (await client.delete(path, headers=key)).status_code)
            self.assertEqual(204, (await client.delete(path, headers=oauth)).status_code)
            self.assertEqual(data, disk.read_bytes())
            attrs = {"document": {"title": "Review", "uploads": [{"token": second["token"]}]}}
            result = await client.post("/projects/1/documents.json?include=attachments", headers=oauth, json=attrs)
            self.assertEqual(201, result.status_code)
            doc = result.json()["document"]
            self.assertEqual(second["id"], doc["attachments"][0]["id"])
            path = f"/documents/{doc['id']}.xml"
            self.assertEqual(403, (await client.delete(path, headers=oauth)).status_code)
            self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
            self.assertFalse(disk.exists())
            self.assertFalse(storage.clean_one(self.path, root))

    async def test_binary_upload_rollback_and_collision(self):
        _, key = self._content_credentials()
        root = self._file_storage()
        async with self._account_client(files=root, attachment_write_mode="oauth+api-key") as client:
            first = await self._binary(client, key, b"first")
            second = await self._binary(client, key, b"second")
            self.assertNotEqual(self._disk_file(root, first["id"]), self._disk_file(root, second["id"]))
            before = list(root.rglob("*"))
            self.db.executescript("CREATE UNIQUE INDEX one_upload ON attachments(author_id) WHERE id>=23;")
            await self._binary(client, key, b"third", expected=503)
            self.assertEqual(set(before), set(root.rglob("*")))
            self.assertEqual(b"first", self._disk_file(root, first["id"]).read_bytes())

    async def test_attachment_write_recovery_and_replaced_files(self):
        _, key = self._content_credentials()
        root = self._file_storage()
        async with self._account_client(files=root, attachment_write_mode="oauth+api-key") as client:
            item = await self._binary(client, key, b"before")
            path = f"/attachments/{item['id']}.xml"
            disk = self._disk_file(root, item["id"])
            with patch.object(storage, "clean_one", side_effect=OSError), self.assertLogs(storage.LOG, "WARNING"):
                self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
            self.assertTrue(disk.exists())
            self.assertTrue(storage.clean_one(self.path, root))
            self.assertFalse(disk.exists())
            item = await self._binary(client, key, b"new")
            path = f"/attachments/{item['id']}.xml"
            disk = self._disk_file(root, item["id"])
            with patch.object(storage, "clean_one", return_value=False):
                self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
            disk.rename(disk.with_suffix(".saved"))
            disk.write_bytes(b"new")
            with self.assertRaises(ValueError):
                storage.clean_one(self.path, root)
            self.assertEqual(b"new", disk.read_bytes())
            self.assertEqual(1, self.db.execute("SELECT count(*) FROM python_attachment_removals").fetchone()[0])

    async def test_attachment_write_rejects_other_storage_and_redirected_files(self):
        _, key = self._content_credentials()
        root = self._file_storage()
        other = self.path.parent / "other"
        other.mkdir(mode=0o700)
        storage.initialize(self.path, root)
        second = self.path.parent / "second.sqlite3"
        with sqlite3.connect(second) as db:
            db.execute("CREATE TABLE test(id INTEGER)")
        db.close()
        with self.assertRaises(ValueError):
            storage.initialize(second, root)
        with self.assertRaises(ValueError):
            storage.initialize(self.path, other)
        async with self._account_client(files=other, attachment_write_mode="oauth+api-key") as client:
            await self._binary(client, key, b"data", expected=503)
        async with self._account_client(files=root, attachment_write_mode="oauth+api-key") as client:
            item = await self._binary(client, key, b"data")
            disk = self._disk_file(root, item["id"])
            saved = other / disk.name
            disk.replace(saved)
            disk.symlink_to(saved)
            result = await client.delete(f"/attachments/{item['id']}.json", headers=key)
            self.assertEqual(503, result.status_code)
            self.assertEqual(b"data", saved.read_bytes())
            self.assertEqual(disk, self._disk_file(root, item["id"]))

    async def test_attachment_write_issue_callbacks_commit_once_and_recheck_visibility(self):
        oauth, key, root = self._update_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :use_webhooks\n' WHERE id=8;
            UPDATE webhooks SET user_id=23 WHERE id=3;
        """)
        async with self._account_client(files=root, attachment_write_mode="oauth+api-key") as client:
            aid = (await self._binary(client, oauth, b"direct"))["id"]
            disk = self._disk_file(root, aid)
            path = f"/attachments/{aid}.json"
            with self.db:
                self.db.execute("UPDATE attachments SET container_type='Issue',container_id=1 WHERE id=?", (aid,))
            state = "SELECT updated_on,lock_version FROM issues WHERE id=1"
            before = self.db.execute(state).fetchone()
            data = {"attachment": {"filename": "renamed.txt", "description": "Revised"}}
            self.assertEqual(204, (await client.patch(path, headers=key, json=data)).status_code)
            self.db.executescript("DROP TABLE python_webhook_deliveries;")
            self.assertEqual(503, (await client.delete(path, headers=oauth)).status_code)
            self.assertEqual(b"direct", disk.read_bytes())
            self.assertEqual(disk, self._disk_file(root, aid))
            for table in ("journals WHERE id>4", "watchers WHERE watchable_type='Issue'", "python_issue_updates",
                          "python_attachment_removals"):
                self.assertIsNone(self.db.execute(f"SELECT 1 FROM {table}").fetchone(), table)
            webhooks.initialize(self.path)
            results = await asyncio.gather(client.delete(path, headers=oauth), client.delete(path, headers=key))
            self.assertEqual([204, 404], sorted(r.status_code for r in results))
        self.assertFalse(disk.exists())
        self.assertEqual(before, self.db.execute(state).fetchone())
        self.assertEqual([(21,)], self.db.execute(
            "SELECT user_id FROM watchers WHERE watchable_type='Issue' AND watchable_id=1").fetchall())
        self.assertEqual([(5, 23)], self.db.execute("SELECT journal_id,user_id FROM python_issue_updates").fetchall())
        [(event, payload)] = self.db.execute("SELECT event,payload FROM python_webhook_deliveries")
        self.assertEqual("issue.updated", event)
        self.assertEqual([{"property": "attachment", "prop_key": str(aid), "old_value": "renamed.txt", "value": None}],
                         json.loads(payload)["data"]["journal"]["details"])
        self.db.executescript("UPDATE roles SET permissions='--- []\n' WHERE id=8;")
        self.assertEqual((1, None), issue_mail.updates.claim(self.path))
        self.assertEqual("skipped", webhooks.deliver_next(self.path, None))

    async def test_attachment_write_same_second_addition_precedes_direct_removal(self):
        oauth, key, root = self._update_credentials()
        async with self._account_client(files=root, issue_mode="oauth+api-key", issue_update_mode="oauth+api-key",
                                        attachment_write_mode="oauth+api-key") as client:
            upload = await self._binary(client, oauth, b"rapid")
            data = {"issue": {"uploads": [{"token": upload["token"], "filename": "rapid.txt"}]}}
            added = datetime(2026, 12, 21, 12, 0, 0, 123456, tzinfo=UTC)
            with patch("python_core_issue_updates.datetime") as clock:
                clock.now.return_value = added
                self.assertEqual(204, (await client.put("/issues/1.json", headers=oauth, json=data)).status_code)
            with patch("python_core_attachment_writes.datetime") as clock:
                clock.now.return_value = added.replace(microsecond=123457)
                self.assertEqual(204, (await client.delete(f"/attachments/{upload['id']}.json", headers=key)).status_code)
            result = await client.get("/issues/1.json?include=journals", headers=oauth)
            journals = result.json()["issue"]["journals"][-2:]
        self.assertEqual([5, 6], [entry["id"] for entry in journals])
        self.assertEqual("rapid.txt", journals[-1]["details"][0]["old_value"])
        self.assertEqual([(5,), (6,)], self.db.execute(
            "SELECT journal_id FROM python_issue_updates ORDER BY journal_stamp,id").fetchall())

    async def test_attachment_write_issue_removal_is_not_an_addition(self):
        oauth, key, root = self._update_credentials()
        self.db.executescript("""
            UPDATE settings SET value='---\n- issue_attachment_added\n' WHERE name='notified_events';
            UPDATE settings SET value='0' WHERE name='webhooks_enabled';
            DROP TABLE python_issue_updates;
            DROP TABLE python_webhook_deliveries;
        """)
        async with self._account_client(files=root, attachment_write_mode="oauth+api-key") as client:
            aid = (await self._binary(client, oauth, b"same"))["id"]
            other = (await self._binary(client, key, b"same"))["id"]
            with self.db:
                self.db.execute("UPDATE attachments SET container_type='Issue',container_id=1 WHERE id=?", (aid,))
            self.assertEqual(204, (await client.delete(f"/attachments/{aid}.xml", headers=key)).status_code)
            self.assertEqual(b"same", self._disk_file(root, other).read_bytes())
            self.assertEqual([(str(aid), "report.txt", None)], self.db.execute(
                "SELECT prop_key,old_value,value FROM journal_details WHERE journal_id>4").fetchall())

    async def test_attachment_write_issue_journal_and_tracker_scope(self):
        oauth, key = self._content_credentials()
        root = self._file_storage()
        async with self._account_client(files=root, attachment_write_mode="oauth+api-key") as client:
            item = await self._binary(client, key, b"data")
            path = f"/attachments/{item['id']}.json"
            with self.db:
                self.db.execute("UPDATE attachments SET container_type='Issue',container_id=1 WHERE id=?", (item["id"],))
                self.db.execute("UPDATE oauth_access_tokens SET scopes='view_issues edit_issues'")
                self.db.execute("UPDATE roles SET permissions='---\n- :view_issues\n- :edit_issues\n',settings=? WHERE id=9",
                                ("---\npermissions_all_trackers:\n  edit_issues: '0'\npermissions_tracker_ids:\n  edit_issues:\n  - 2\n",))
            self.assertEqual(403, (await client.delete(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE roles SET settings=NULL WHERE id=9;")
            self.assertEqual(503, (await client.delete(path, headers=oauth)).status_code)
            self.db.executescript("INSERT INTO settings VALUES('notified_events','--- []\n');")
            self.assertEqual(204, (await client.delete(path, headers=oauth)).status_code)
            self.assertEqual((str(item["id"]), "report.txt", None), self.db.execute(
                "SELECT prop_key,old_value,value FROM journal_details WHERE property='attachment'").fetchone())

    async def test_attachment_write_project_queue_preserves_shared_disk_files(self):
        _, key = self._project_write_credentials()
        self.db.executescript("""
            DELETE FROM attachments;
            ALTER TABLE attachments ADD COLUMN digest TEXT;
            ALTER TABLE attachments ADD COLUMN downloads INTEGER DEFAULT 0;
        """)
        project_jobs.initialize(self.path)
        root = self._file_storage()
        async with self._account_client(files=root, attachment_write_mode="oauth+api-key",
                                        project_write_mode="oauth+api-key") as client:
            first = await self._binary(client, key, b"shared")
            second = await self._binary(client, key, b"shared")
            last = await self._binary(client, key, b"unique")
            shared = self._disk_file(root, first["id"])
            unique = self._disk_file(root, last["id"])
            with self.db:
                self.db.execute("UPDATE attachments SET container_type='Project',container_id=6")
                self.db.execute("UPDATE attachments SET container_id=2 WHERE id=?", (second["id"],))
            unique.write_bytes(b"broken")
            self.assertEqual(503, (await client.delete("/projects/6.json", headers=key)).status_code)
            self.assertEqual((1,), self.db.execute("SELECT status FROM projects WHERE id=6").fetchone())
            unique.write_bytes(b"unique")
            self.assertEqual(204, (await client.delete("/projects/6.json", headers=key)).status_code)
            with self.assertRaises(ValueError):
                project_jobs.run_next(self.path)
            with self.db:
                self.db.execute("UPDATE attachments SET filename='drift' WHERE id=?", (last["id"],))
            with self.assertRaises(ValueError):
                project_jobs.run_next(self.path, root)
            self.assertTrue(unique.exists())
            self.db.executescript("UPDATE attachments SET filename='report.txt';")
            self.assertTrue(project_jobs.run_next(self.path, root))
            self.assertEqual(b"shared", shared.read_bytes())
            self.assertFalse(unique.exists())
            self.assertEqual([(second["id"],)], self.db.execute("SELECT id FROM attachments").fetchall())

    def _project_write_credentials(self):
        self.db.executescript(ISSUE_INCLUDES)
        credentials = self._account_credentials()
        self._membership_write_schema()
        self._field_schema()
        self.db.executescript("""
            ALTER TABLE projects ADD COLUMN default_issue_query_id INTEGER;
            ALTER TABLE issues ADD COLUMN lock_version INTEGER DEFAULT 0;
            ALTER TABLE user_preferences ADD COLUMN time_zone TEXT;
            UPDATE projects SET lft=CASE id WHEN 1 THEN 1 WHEN 6 THEN 2 WHEN 2 THEN 5 WHEN 3 THEN 6
                WHEN 4 THEN 9 ELSE 11 END;
            UPDATE projects SET rgt=lft+CASE WHEN id IN (1,2) THEN 3 ELSE 1 END;
            UPDATE tokens SET user_id=23;
            CREATE TABLE wiki_redirects(wiki_id INTEGER,redirects_to_wiki_id INTEGER);
            CREATE TABLE news(id INTEGER PRIMARY KEY,project_id INTEGER,title TEXT);
            CREATE TABLE comments(id INTEGER PRIMARY KEY,commented_type TEXT,commented_id INTEGER);
            CREATE TABLE boards(id INTEGER PRIMARY KEY,project_id INTEGER,parent_id INTEGER);
            CREATE TABLE messages(id INTEGER PRIMARY KEY,board_id INTEGER,parent_id INTEGER);
            CREATE TABLE documents(id INTEGER PRIMARY KEY,project_id INTEGER);
            CREATE TABLE projects_webhooks(project_id INTEGER);
            CREATE TABLE issue_board_limits(project_id INTEGER);
            CREATE TABLE project_sprints(id INTEGER PRIMARY KEY,project_id INTEGER);
            CREATE TABLE project_sprint_events(project_sprint_id INTEGER);
            CREATE TABLE issue_sprint_assignments(issue_id INTEGER,project_sprint_id INTEGER);
            CREATE TABLE git_host_connections(project_id INTEGER,repository_id INTEGER);
            CREATE TABLE git_host_change_request_issue_links(project_id INTEGER,issue_id INTEGER);
            CREATE TABLE git_host_change_request_issue_link_commands(project_id INTEGER);
            CREATE TABLE active_storage_attachments(record_type TEXT,record_id INTEGER);
            CREATE TABLE reactions(reactable_type TEXT,reactable_id INTEGER);
            CREATE TABLE changes(changeset_id INTEGER);
            CREATE TABLE changeset_parents(changeset_id INTEGER,parent_id INTEGER);
            CREATE TABLE queries_roles(query_id INTEGER,role_id INTEGER);
            CREATE TABLE wiki_content_versions(wiki_content_id INTEGER);
            ALTER TABLE wiki_contents ADD COLUMN id INTEGER;
            ALTER TABLE time_entries ADD COLUMN id INTEGER;
            ALTER TABLE time_entries ADD COLUMN activity_id INTEGER;
            ALTER TABLE roles ADD COLUMN default_time_entry_activity_id INTEGER;
            ALTER TABLE email_addresses ADD COLUMN id INTEGER;
            ALTER TABLE email_addresses ADD COLUMN notify INTEGER DEFAULT 0;
            INSERT INTO email_addresses VALUES(23,1,'owner@example.test',10,0);
        """)
        return credentials

    def _role_admin_credentials(self):
        oauth, key = self._project_write_credentials()
        self.db.executescript("""
            ALTER TABLE workflows ADD COLUMN field_name TEXT;
            ALTER TABLE workflows ADD COLUMN rule TEXT;
            INSERT INTO workflows VALUES('WorkflowTransition',8,1,1,2,0,1,NULL,NULL),
              ('WorkflowPermission',8,2,1,0,0,0,'subject','required');
            UPDATE users SET language='en' WHERE id=23;
        """)
        return tuple({**h, "Origin": "https://redmine.example"} for h in (oauth, key))

    def _role_admin_client(self, **options):
        modes = dict.fromkeys(("role_mode", "role_write_mode", "project_mode", "project_write_mode",
                               "membership_mode", "membership_write_mode"), "oauth+api-key")
        return self._account_client(**(modes | options))

    def _workflow_admin_credentials(self):
        credentials = self._role_admin_credentials()
        self.db.executescript("""
            ALTER TABLE trackers ADD COLUMN private_by_default INTEGER DEFAULT 0;
            ALTER TABLE trackers ADD COLUMN is_in_roadmap INTEGER DEFAULT 1;
            ALTER TABLE issue_board_limits ADD COLUMN issue_status_id INTEGER;
            UPDATE roles SET permissions='---\n- :view_issues\n- :edit_issues\n' WHERE id IN (8,9);
        """)
        return credentials

    def _workflow_admin_client(self, **options):
        modes = dict.fromkeys(("workflow_mode", "workflow_write_mode", "issue_mode"), "oauth+api-key")
        return self._role_admin_client(**(modes | options))

    async def test_workflow_admin_modes_and_scope(self):
        oauth, key = self._workflow_admin_credentials()
        async with self._account_client() as client:
            self.assertEqual(404, (await client.get("/workflows", headers=key)).status_code)
        async with self._workflow_admin_client(workflow_write_mode="off") as client:
            for path in ("/workflows", "/trackers", "/issue_statuses", "/trackers/fields"):
                self.assertEqual(401, (await client.get(path)).status_code)
                self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
                self.assertEqual(200, (await client.head(path, headers=key)).status_code)
            self.assertNotIn("Save workflow", (await client.get("/workflows/edit?role_id=8&tracker_id=1", headers=key)).text)
            self.assertEqual(403, (await client.post("/trackers", headers=key, data={"x": "y"})).status_code)
            self.assertEqual(403, (await client.get("/workflows/copy", headers=key)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET resource_owner_id=23,scopes='view_issues';")
            self.assertEqual(403, (await client.get("/workflows", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            self.assertIn("Reviewer &amp; editor", (await client.get("/workflows", headers=oauth)).text)

    async def test_workflow_admin_transitions_mixed_stale_and_issue_policy(self):
        _, key = self._workflow_admin_credentials()
        self.db.executescript("INSERT INTO issue_statuses(id,name,position,is_closed) VALUES(3,'Unused',3,0)")
        url = "/workflows/edit?tracker_id=1&role_id=8"
        async with self._workflow_admin_client() as client:
            direct = await client.get("/workflows/edit?tracker_id=1&role_id=5", headers=key)
            self.assertIn('<option value="5" selected>', direct.text)
            self.assertNotIn("Unused", (await client.get(url, headers=key)).text)
            self.assertIn("Unused", (await client.get(url + "&used_statuses_only=0", headers=key)).text)
            mixed = await client.get("/workflows/edit?tracker_id=1&role_id=all", headers=key)
            self.assertIn('value="no_change" selected', mixed.text)
            data = {"revision": await self._group_revision(client, key, url), "role_id[]": "8", "tracker_id[]": "1",
                    "transitions[1][2][author]": ["0", "1"], "transitions[2][1][always]": "1", "_method": "patch"}
            self.assertEqual(403, (await client.post("/workflows", headers={**key, "Origin": "https://other.example"},
                                                     data=data)).status_code)
            for change, status in (({"role_id[]": "9"}, 409), ({"transitions[0][2][author]": "1"}, 400),
                                   ({"transitions[2][1][always]": ["1", "1"]}, 400), ({"_method": "delete"}, 400)):
                self.assertEqual(status, (await client.post("/workflows/update", headers=key, data=data | change)).status_code)
            self.assertEqual(302, (await client.post("/workflows", headers=key, data=data)).status_code)
            self.assertEqual(409, (await client.post("/workflows", headers=key, data=data)).status_code)
            self.assertEqual([(1, 1)], self.db.execute("SELECT author,assignee FROM workflows WHERE new_status_id=2").fetchall())
            response = await client.get("/issues/1.json?include=allowed_statuses", headers=key)
            self.assertEqual([2, 1], [r["id"] for r in response.json()["issue"]["allowed_statuses"]])
            data = {"revision": await self._group_revision(client, key, url), "role_id": "8", "tracker_id": "1",
                    "transitions[1][2][author]": "0", "transitions[2][1][always]": "no_change"}
            self.assertEqual(302, (await client.patch("/workflows/update", headers=key, data=data)).status_code)
            self.assertEqual([(0, 1)], self.db.execute("SELECT author,assignee FROM workflows WHERE new_status_id=2").fetchall())

    async def test_workflow_admin_fields_visibility_and_copy(self):
        _, key = self._workflow_admin_credentials()
        url = "/workflows/permissions?tracker_id=1&role_id=all"
        async with self._workflow_admin_client() as client:
            data = {"revision": await self._group_revision(client, key, url), "tracker_id": "1", "role_id": "all",
                    "permissions[2][due_date]": "required", "permissions[1][subject]": "readonly"}
            for name in ("51", "assigned_to_id", "priority_id", "unknown"):
                invalid = data | {f"permissions[2][{name}]": "required"}
                self.assertEqual(400, (await client.patch("/workflows/update_permissions", headers=key, data=invalid)).status_code)
            self.assertEqual(302, (await client.patch("/workflows/update_permissions", headers=key, data=data)).status_code)
            self.assertEqual([(8,), (9,)], self.db.execute(
                "SELECT role_id FROM workflows WHERE field_name='due_date' ORDER BY 1").fetchall())
            self.db.executescript("INSERT INTO custom_fields_roles VALUES(51,8)")
            data.update({"revision": await self._group_revision(client, key, url), "permissions[2][51]": "readonly",
                         "permissions[1][subject]": ""})
            self.assertEqual(302, (await client.patch("/workflows/update_permissions", headers=key, data=data)).status_code)
            data = {"revision": await self._group_revision(client, key, "/workflows/copy"),
                    "source_tracker_id": "1", "source_role_id": "any",
                    "target_tracker_ids[]": ["1", "2"], "target_role_ids[]": ["8", "9"]}
            self.assertEqual(422, (await client.post("/workflows/duplicate", headers=key, data=data)).status_code)
            data["confirm"] = "1"
            self.assertEqual(302, (await client.post("/workflows/duplicate", headers=key, data=data)).status_code)
            sql = "SELECT role_id,type,field_name,rule FROM workflows WHERE tracker_id=? ORDER BY 1,2,3,4"
            self.assertEqual(self.db.execute(sql, (1,)).fetchall(), self.db.execute(sql, (2,)).fetchall())
            self.assertEqual(5, len(self.db.execute(sql, (2,)).fetchall()))

    async def test_workflow_admin_large_transition_matrix(self):
        _, key = self._workflow_admin_credentials()
        self.db.executemany("INSERT INTO issue_statuses(id,name,position,is_closed) VALUES(?,?,?,0)",
                            [(sid, f"Status {sid}", sid) for sid in range(3, 41)])
        self.db.commit()
        async with self._workflow_admin_client() as client:
            url = "/workflows/edit?tracker_id=1&role_id=8&used_statuses_only=0"
            data = {"revision": await self._group_revision(client, key, url), "tracker_id": "1", "role_id": "8",
                    "used_statuses_only": "0"}
            data.update({f"transitions[{old}][{new}][{flag}]": "1" for old in range(41) for new in range(1, 41)
                         if old != new for flag in (("always", "author", "assignee") if old else ("always",))})
            self.assertEqual(302, (await client.patch("/workflows/update", headers=key, data=data)).status_code)
            self.assertEqual(3160, self.db.execute("SELECT count(*) FROM workflows WHERE tracker_id=1").fetchone()[0])

    async def test_workflow_admin_trackers_fields_and_deletion(self):
        _, key = self._workflow_admin_credentials()
        async with self._workflow_admin_client() as client:
            data = {"revision": await self._group_revision(client, key, "/trackers/new?copy=1"),
                    "tracker[name]": "New", "tracker[default_status_id]": "2", "tracker[core_fields][]": ["", "assigned_to_id"],
                    "tracker[project_ids][]": ["1", "2"], "tracker[custom_field_ids][]": "51", "copy_workflow_from": "1",
                    "tracker[position]": "1", "tracker[private_by_default]": "1"}
            self.assertEqual(302, (await client.post("/trackers", headers=key, data=data)).status_code)
            self.assertEqual((1, 1022, 1), self.db.execute(
                "SELECT position,fields_bits,private_by_default FROM trackers WHERE id=3").fetchone())
            self.assertEqual(1, self.db.execute("SELECT count(*) FROM workflows WHERE tracker_id=3").fetchone()[0])
            url = "/trackers/fields"
            data = {"revision": await self._group_revision(client, key, url), "trackers[3][core_fields][]": "due_date",
                    "trackers[3][custom_field_ids][]": ""}
            invalid = data | {"trackers[3][custom_field_ids][]": "999"}
            self.assertEqual(400, (await client.post(url, headers=key, data=invalid)).status_code)
            self.assertEqual(302, (await client.post(url, headers=key, data=data)).status_code)
            self.assertEqual((991,), self.db.execute("SELECT fields_bits FROM trackers WHERE id=3").fetchone())
            for tid, status in ((1, 422), (3, 302)):
                path = f"/trackers/{tid}"
                data = {"revision": await self._group_revision(client, key, path + "/edit"), "confirm": "1", "_method": "delete"}
                self.assertEqual(status, (await client.post(path, headers=key, data=data)).status_code)
            for table in ("projects_trackers", "custom_fields_trackers", "workflows"):
                self.assertEqual([], self.db.execute(f"SELECT * FROM {table} WHERE tracker_id=3").fetchall())

    async def test_workflow_admin_status_history_ratios_and_deletion(self):
        _, key = self._workflow_admin_credentials()
        self.db.executescript("INSERT INTO settings VALUES('issue_done_ratio','issue_status')")
        async with self._workflow_admin_client() as client:
            url = "/issue_statuses"
            data = {"revision": await self._group_revision(client, key, url + "/2/edit"),
                    "issue_status[is_closed]": "1", "issue_status[default_done_ratio]": "90"}
            self.assertEqual(302, (await client.patch(url + "/2", headers=key, data=data)).status_code)
            self.assertEqual([("2025-01-02",), ("2025-01-01",)], self.db.execute(
                "SELECT closed_on FROM issues WHERE id IN (1,2) ORDER BY id").fetchall())
            data = {"revision": await self._group_revision(client, key, url), "confirm": "1"}
            apply = url + "/update_issue_done_ratio"
            self.db.executescript("UPDATE issues SET lock_version=lock_version+1 WHERE id=3")
            self.assertEqual(409, (await client.post(apply, headers=key, data=data)).status_code)
            data["revision"] = await self._group_revision(client, key, url)
            self.assertEqual(302, (await client.post(apply, headers=key, data=data)).status_code)
            self.assertEqual(409, (await client.post(apply, headers=key, data=data)).status_code)
            self.assertEqual([(90, 1), (100, 1)], self.db.execute(
                "SELECT done_ratio,lock_version FROM issues WHERE id IN (1,5) ORDER BY id").fetchall())
            data = {"revision": await self._group_revision(client, key, url + "/new"), "issue_status[name]": "Review"}
            self.assertEqual(302, (await client.post(url, headers=key, data=data)).status_code)
            self.db.executescript("INSERT INTO issue_board_limits VALUES(1,3)")
            for sid, status in ((3, 422), (2, 422), (3, 302)):
                path = f"{url}/{sid}"
                data = {"revision": await self._group_revision(client, key, path + "/edit"), "confirm": "1"}
                self.assertEqual(status, (await client.request("DELETE", path, headers=key, data=data)).status_code)
                self.db.executescript("DELETE FROM issue_board_limits")

    async def test_role_admin_modes_and_builtins(self):
        oauth, key = self._role_admin_credentials()
        async with self._account_client() as client:
            self.assertEqual(404, (await client.get("/roles", headers=key)).status_code)
        async with self._role_admin_client(role_write_mode="off") as client:
            self.assertEqual(401, (await client.get("/roles")).status_code)
            self.assertEqual(403, (await client.get("/roles", headers=oauth)).status_code)
            self.assertNotIn("New role", (await client.get("/roles", headers=key)).text)
            self.assertEqual(403, (await client.get("/roles/8/edit", headers=key)).status_code)
            self.assertEqual(403, (await client.post("/roles", headers=key, data={"role[name]": "Test"})).status_code)
            self.assertNotIn("Save permissions", (await client.get("/roles/permissions", headers=key)).text)
        async with self._role_admin_client() as client:
            self.db.executescript("UPDATE oauth_access_tokens SET resource_owner_id=23,scopes='view_members';")
            self.assertEqual(403, (await client.get("/roles/permissions.csv", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            directory = await client.get("/roles", headers=oauth)
            self.assertIn("Reviewer &amp; editor", directory.text)
            self.assertEqual(1, directory.text.count("No workflow defined"))
            self.assertEqual(404, (await client.get("/roles/66/edit", headers=key)).status_code)
            anonymous = await client.get("/roles/5/edit", headers=key)
            self.assertNotIn('name="role[name]"', anonymous.text)
            self.assertNotIn('value="add_project"', anonymous.text)
            self.assertNotIn("Delete role", anonymous.text)
            self.assertIn('value="add_project"', (await client.get("/roles/10/edit", headers=key)).text)
            revision = await self._group_revision(client, key, "/roles/5/edit")
            data = {"revision": revision, "role[permissions][]": "manage_members"}
            self.assertEqual(403, (await client.patch("/roles/5", headers=key, data=data)).status_code)
            data = {"revision": revision, "_method": "delete", "confirm": "1"}
            self.assertEqual(403, (await client.post("/roles/5", headers=key, data=data)).status_code)
            used = await client.get("/roles/8/edit", headers=key)
            self.assertIn("/projects/1/settings/members", used.text)
            data["revision"] = await self._group_revision(client, key, "/roles/8/edit")
            self.assertEqual(422, (await client.post("/roles/8", headers=key, data=data)).status_code)

    async def test_role_admin_copy_tracker_delegation_order_and_delete(self):
        _, key = self._role_admin_credentials()
        async with self._role_admin_client() as client:
            revision = await self._group_revision(client, key, "/roles/new?copy=8")
            data = {"revision": revision, "role[name]": "Delivery <QA>", "role[managed_role_ids][]": "8",
                    "role[all_roles_managed]": "0", "role[default_time_entry_activity_id]": "1",
                    "role[permissions][]": ["view_issues", "manage_members"],
                    "role[permissions_all_trackers][view_issues]": "0",
                    "role[permissions_tracker_ids][view_issues][]": ["1", "2"], "copy_workflow_from": "8"}
            invalid = {**key, "Origin": "https://wrong.example"}
            self.assertEqual(403, (await client.post("/roles", headers=invalid, data=data)).status_code)
            for field, value, code in (("role[name]", "Manager", 422), ("role[builtin]", "2", 400),
                                       ("role[managed_role_ids][]", "10", 403),
                                       ("role[permissions_tracker_ids][view_issues][]", "3", 403),
                                       ("role[default_time_entry_activity_id]", "2", 403)):
                bad = {**data, field: value}
                self.assertEqual(code, (await client.post("/roles", headers=key, data=bad)).status_code, field)
            self.assertEqual(302, (await client.post("/roles", headers=key, data=data)).status_code)
            self.assertEqual(409, (await client.post("/roles", headers=key, data=data)).status_code)
            row = self.db.execute("SELECT id,position,settings FROM roles WHERE name='Delivery <QA>'").fetchone()
            rid, position, settings = row
            self.assertEqual(3, position)
            self.assertIn("  - '2'", settings)
            self.assertEqual([(rid, 8)], self.db.execute("SELECT * FROM roles_managed_roles").fetchall())
            self.assertEqual((2,), self.db.execute("SELECT COUNT(*) FROM workflows WHERE role_id=?", (rid,)).fetchone())
            url = f"/roles/{rid}"
            self.assertIn("Delivery &lt;QA&gt;", (await client.get(url + "/edit", headers=key)).text)
            change = {"role[position]": "1", "revision": await self._group_revision(client, key, url + "/edit")}
            self.assertEqual(302, (await client.patch(url, headers=key, data=change)).status_code)
            self.assertEqual((rid,), self.db.execute("SELECT id FROM roles WHERE builtin=0 ORDER BY position").fetchone())
            delete = {"revision": await self._group_revision(client, key, url + "/edit"), "_method": "delete"}
            self.assertEqual(422, (await client.post(url, headers=key, data=delete)).status_code)
            self.assertEqual(302, (await client.post(url, headers=key, data={**delete, "confirm": "1"})).status_code)
            for table in ("workflows", "roles_managed_roles"):
                self.assertFalse(self.db.execute(f"SELECT 1 FROM {table} WHERE role_id=?", (rid,)).fetchone())
            self.assertEqual([(9, 1), (8, 2)], self.db.execute(
                "SELECT id,position FROM roles WHERE builtin=0 ORDER BY position").fetchall())

    async def test_role_admin_matrix_atomicity_export_and_live_grants(self):
        oauth, key = self._role_admin_credentials()
        self.db.executescript("UPDATE oauth_access_tokens SET scopes='manage_members';")
        async with self._role_admin_client() as client:
            members = "/projects/1/settings/members"
            self.assertEqual(200, (await client.get(members, headers=oauth)).status_code)
            report = "/roles/permissions"
            revision = await self._group_revision(client, key, report + "?ids[]=9&ids[]=5")
            csv = await client.get(report + ".csv?ids[]=9&ids[]=5&encoding=UTF-8", headers=key)
            self.assertEqual(200, csv.status_code)
            self.assertIn("permissions.csv", csv.headers["content-disposition"])
            self.assertEqual("Module,Permissions,Manager,Anonymous", csv.content.decode("utf-8-sig").splitlines()[0])
            self.assertEqual(400, (await client.get(report + ".csv?ids[]=91", headers=key)).status_code)
            data = {"revision": revision, "permissions[9][]": "view_issues", "permissions[5][]": "manage_members"}
            self.assertEqual(403, (await client.post(report, headers=key, data=data)).status_code)
            self.assertEqual(200, (await client.get(members, headers=oauth)).status_code)
            data["permissions[5][]"] = ""
            self.assertEqual(302, (await client.post(report, headers=key, data=data)).status_code)
            self.assertEqual(403, (await client.get(members, headers=oauth)).status_code)
            self.assertEqual(409, (await client.post(report, headers=key, data=data)).status_code)
            self.assertEqual([], (await client.get("/roles/5.json", headers=key)).json()["role"]["permissions"])

    async def test_project_settings_permissions_visibility_and_changes(self):
        oauth, key = self._role_admin_credentials()
        path = "/projects/cookbook"
        self.db.executescript("""
            INSERT INTO custom_fields(id,position,type,name,visible,multiple,field_format) VALUES
                (80,1,'ProjectCustomField','Internal tag',0,0,'string'),
                (81,2,'ProjectCustomField','Project tag',1,0,'string');
            UPDATE roles SET permissions=permissions || '- :edit_project\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='edit_project';
        """)
        async with self._role_admin_client(project_write_mode="off") as client:
            self.assertNotIn("Save settings", (await client.get(path + "/settings", headers=key)).text)
            self.assertEqual(403, (await client.patch(path, headers=key, data={"tab": "info"})).status_code)
        async with self._role_admin_client() as client:
            form = await client.get(path + "/settings?tab=info", headers=oauth)
            self.assertIn("Project tag", form.text)
            self.assertNotIn("Internal tag", form.text)
            self.assertNotIn("Modules", form.text)
            self.assertNotIn("Members", form.text)
            self.assertEqual(403, (await client.get("/projects/4/settings", headers=key)).status_code)
            self.assertIn("Edit roles", (await client.get(path + "/settings?tab=members", headers=key)).text)
            self.assertIn("Edit roles", (await client.get(path + "/settings?tab=%6Dembers", headers=key)).text)
            rev = await self._group_revision(client, oauth, path + "/settings")
            for field in ("project[is_public]", "project[enabled_module_names][]", "project[custom_field_values][80]"):
                result = await client.patch(path, headers=oauth, data={"revision": rev, field: "0"})
                self.assertEqual(403, result.status_code)
            change = {"revision": rev, "project[name]": "New <name>", "project[custom_field_values][81]": "X"}
            self.assertEqual(302, (await client.patch(path, headers=oauth, data=change)).status_code)
            self.assertEqual(409, (await client.patch(path, headers=oauth, data=change)).status_code)
            self.assertIn("New &lt;name&gt;", (await client.get(path + "/settings", headers=key)).text)
            self.assertEqual(("X",), self.db.execute("SELECT value FROM custom_values WHERE custom_field_id=81").fetchone())
            revision = await self._group_revision(client, key, path + "/edit")
            data = {"revision": revision, "_method": "patch", "project[name]": ""}
            self.assertEqual(422, (await client.post(path, headers=key, data=data)).status_code)
            data["project[name]"] = "Cookbook"
            data["project[enabled_module_names][]"] = ["wiki", "time_tracking"]
            self.assertEqual(302, (await client.post(path, headers=key, data=data)).status_code)
            self.assertEqual(403, (await client.get(path + "/settings/issues", headers=key)).status_code)

    async def test_project_settings_confirm_inheritance_removal(self):
        oauth, _ = self._role_admin_credentials()
        self.db.executescript("""
            UPDATE projects SET inherit_members=1 WHERE id=6;
            INSERT INTO members(id,project_id,user_id) VALUES(9,6,21);
            INSERT INTO member_roles(id,member_id,role_id,inherited_from) VALUES(20,9,9,2);
            UPDATE roles SET permissions=permissions || '- :edit_project\n- :add_subprojects\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='edit_project manage_members view_project add_subprojects';
        """)
        async with self._role_admin_client() as client:
            path = "/projects/6"
            revision = await self._group_revision(client, oauth, path + "/settings")
            data = {"revision": revision, "project[inherit_members]": "0"}
            self.assertEqual(422, (await client.patch(path, headers=oauth, data=data)).status_code)
            self.assertTrue(self.db.execute("SELECT 1 FROM members WHERE id=9").fetchone())
            data["confirm"] = "1"
            self.assertEqual(302, (await client.patch(path, headers=oauth, data=data)).status_code)
            self.assertFalse(self.db.execute("SELECT 1 FROM members WHERE id=9").fetchone())
            self.assertEqual(403, (await client.get(path + "/settings", headers=oauth)).status_code)

    async def test_project_settings_issue_defaults_and_tracker_links(self):
        _, key = self._role_admin_credentials()
        self.db.executescript("""
            INSERT INTO custom_fields(id,name,position,type,is_for_all) VALUES
                (90,'Always present',1,'IssueCustomField',1),(91,'QA',2,'IssueCustomField',0);
            INSERT INTO custom_fields_projects VALUES(90,1);
        """)
        async with self._role_admin_client() as client:
            path = "/projects/1"
            revision = await self._group_revision(client, key, path + "/settings/issues")
            data = {"revision": revision, "tab": "issues", "project[tracker_ids][]": ["2"],
                    "project[default_assigned_to_id]": "21", "project[default_version_id]": "11",
                    "project[issue_custom_field_ids][]": "91"}
            self.assertEqual(403, (await client.put(path, headers=key, data=data)).status_code)
            data["project[default_version_id]"] = "9"
            result = await client.put(path, headers=key, data=data)
            self.assertEqual(302, result.status_code)
            self.assertEqual("/projects/cookbook/settings/issues", result.headers["location"])
            self.assertEqual([(90,), (91,)], self.db.execute(
                "SELECT custom_field_id FROM custom_fields_projects WHERE project_id=1 ORDER BY 1").fetchall())
            self.assertEqual([(2,)], self.db.execute("SELECT tracker_id FROM projects_trackers WHERE project_id=1").fetchall())
            self.assertEqual((21, 9), self.db.execute(
                "SELECT default_assigned_to_id,default_version_id FROM projects WHERE id=1").fetchone())

    async def test_project_write_permissions_modes_and_creator(self):
        oauth, key = self._project_write_credentials()
        path = "/projects.json"
        data = {"project": {"name": "Example", "identifier": "example", "is_public": False,
                            "enabled_module_names": [], "inherit_members": True}}
        self.assertEqual(405, (await self.client.post(path, json=data)).status_code)
        self.assertEqual(404, (await self.client.put("/projects/1/close.xml")).status_code)
        async with self._account_client("off", scheme="http", project_write_mode="oauth") as client:
            self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)
        async with self._account_client("off", project_write_mode="oauth") as client:
            self.assertEqual(401, (await client.post(path, json=data)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, json=data)).status_code)
            self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)
            self.db.executescript("""
                UPDATE roles SET permissions='---\n- :add_project\n- :edit_project\n- :select_project_publicity\n'
                  WHERE id=9;
                UPDATE oauth_access_tokens SET scopes='add_project';
            """)
            response = await client.post(path, headers=oauth, json=data)
            self.assertEqual(201, response.status_code)
            self.assertEqual("https://redmine.example/projects/7", response.headers["location"])
            self.assertTrue(response.json()["project"]["is_public"])
            self.assertFalse(response.json()["project"]["inherit_members"])
            self.assertEqual((21, 9), self.db.execute("""
                SELECT m.user_id,r.role_id FROM members m JOIN member_roles r ON m.id=r.member_id WHERE m.project_id=7
            """).fetchone())
            self.assertEqual(403, (await client.patch("/projects/example.json", headers=oauth, json=data)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='edit_project select_project_publicity';")
            self.assertEqual(204, (await client.patch("/projects/example.json", headers=oauth, json=data)).status_code)
            self.assertEqual((0,), self.db.execute("SELECT is_public FROM projects WHERE id=7").fetchone())
            self.assertEqual(403, (await client.put("/projects/7/archive.json", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get("/projects/7.json", headers=oauth)).status_code)

    async def test_project_write_parallel_creation_and_formats(self):
        _, key = self._project_write_credentials()
        async with self._account_client("off", project_write_mode="oauth+api-key") as client:
            xml = ('<project><name>API</name><identifier>api9</identifier><is_public type="boolean">false</is_public>'
                   '<tracker_ids type="array"><tracker_id>2</tracker_id></tracker_ids>'
                   '<custom_fields type="array"><custom_field id="14"><value>Test</value></custom_field></custom_fields>'
                   '</project>')
            headers = {**key, "Content-Type": "application/xml"}
            pair = await asyncio.gather(*(client.post("/projects.xml", headers=headers, content=xml) for _ in range(2)))
            self.assertEqual([201, 422], sorted(r.status_code for r in pair))
            self.assertEqual([(2,)], self.db.execute("SELECT tracker_id FROM projects_trackers WHERE project_id=7").fetchall())
            self.assertEqual(("Test",), self.db.execute("SELECT value FROM custom_values WHERE customized_id=7").fetchone())
            self.db.executescript("INSERT INTO settings VALUES('sequential_project_identifiers','1');")
            result = await client.post("/projects.json", headers=key, data={
                "project[name]": "Another", "project[enabled_module_names][]": "wiki",
                "project[issue_custom_field_ids][]": "51", "project[parent_id]": "7",
            })
            self.assertEqual("apj0", result.json()["project"]["identifier"])
            self.assertEqual((51,), self.db.execute(
                "SELECT custom_field_id FROM custom_fields_projects WHERE project_id=8").fetchone())
            self.assertEqual(("Wiki",), self.db.execute("SELECT start_page FROM wikis WHERE project_id=8").fetchone())
            path = "/projects/7/close.json"
            self.assertEqual(400, (await client.put(path, headers=key, json={})).status_code)
            self.assertEqual(400, (await client.put(path + "?a=b", headers=key)).status_code)
            self.assertEqual(405, (await client.get(path, headers=key)).status_code)
            self.assertEqual(422, (await client.put("/projects/1/archive.json", headers=key)).status_code)
            self.assertEqual(204, (await client.put(path, headers=key)).status_code)
            self.assertEqual([(5,), (5,)], self.db.execute("SELECT status FROM projects WHERE id>6").fetchall())

    async def test_project_lifecycle_reparent_unshares_versions_atomically(self):
        _, key = self._project_write_credentials()
        async with self._account_client("off", project_write_mode="oauth+api-key") as client:
            updates = {"project": {"parent_id": 2, "inherit_members": True}}
            path = "/projects/nested.json"
            tree = "SELECT id,parent_id,lft,rgt FROM projects ORDER BY id"
            initial = self.db.execute(tree).fetchall()
            self.assertEqual(503, (await client.put(path, headers=key, json=updates)).status_code)
            self.assertEqual(initial, self.db.execute(tree).fetchall())
            self.db.executescript("INSERT INTO settings VALUES('notified_events','--- []\n');")
            self.db.executescript("INSERT INTO settings VALUES('webhooks_enabled','1');")
            self.assertEqual(503, (await client.put(path, headers=key, json=updates)).status_code)
            self.assertEqual(initial, self.db.execute(tree).fetchall())
            self.db.executescript("DELETE FROM settings WHERE name='webhooks_enabled';")
            self.assertEqual(204, (await client.put(path, headers=key, json=updates)).status_code)
            self.assertEqual([(None, 1), (None, 1)], self.db.execute(
                "SELECT fixed_version_id,lock_version FROM issues WHERE id IN (4,5)").fetchall())
            self.assertEqual([("9",), ("13",)], self.db.execute(
                "SELECT old_value FROM journal_details WHERE prop_key='fixed_version_id' ORDER BY id").fetchall())
            self.assertEqual((6, 2, 4, 5), self.db.execute(tree).fetchall()[-1])
            self.assertEqual((10,), self.db.execute("""
                SELECT r.inherited_from FROM member_roles r JOIN members m ON m.id=r.member_id WHERE m.project_id=6
            """).fetchone())
            self.db.executescript("UPDATE projects SET rgt=3 WHERE id=6;")
            self.assertEqual(503, (await client.put(path, headers=key, json=updates)).status_code)

    async def test_project_write_defaults_and_rollback(self):
        _, key = self._project_write_credentials()
        sql = "SELECT default_version_id,default_assigned_to_id,default_issue_query_id,name FROM projects WHERE id=1"
        async with self._account_client("off", project_write_mode="oauth+api-key") as client:
            path = "/projects/1.json"
            attrs = {"default_version_id": 9, "default_assigned_to_id": 21, "default_issue_query_id": 1}
            self.assertEqual(204, (await client.patch(path, headers=key, json={"project": attrs})).status_code)
            for field, invalid in (("default_version_id", 11), ("default_assigned_to_id", 23),
                                   ("default_issue_query_id", 6)):
                body = {"project": {"name": "Not saved", field: invalid}}
                self.assertEqual(503, (await client.patch(path, headers=key, json=body)).status_code)
                self.assertEqual((9, 21, 1, "Cookbook"), self.db.execute(sql).fetchone())

    async def test_project_deletion_rechecks_leaf_role_before_execution(self):
        oauth, key = self._project_write_credentials()
        project_jobs.initialize(self.path)
        self.db.executescript("""
            UPDATE roles SET permissions='---\n- :delete_project\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='delete_project';
        """)
        async with self._account_client("off", project_write_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.delete("/projects/1.json", headers=oauth)).status_code)
            data = {"project": {"name": "Leaf", "identifier": "leaf", "parent_id": 1, "inherit_members": True}}
            self.assertEqual(201, (await client.post("/projects.json", headers=key, json=data)).status_code)
            self.assertEqual(204, (await client.delete("/projects/leaf.json", headers=oauth)).status_code)
            self.assertEqual(403, (await client.patch("/projects/1.json", headers=key, json=data)).status_code)
        self.db.executescript("UPDATE roles SET permissions='--- []' WHERE id=9;")
        with self.assertRaises(ProjectUnavailable):
            project_jobs.run_next(self.path)
        self.assertEqual((10,), self.db.execute("SELECT status FROM projects WHERE id=7").fetchone())

    async def test_project_deletion_rechecks_actor_tree_dependencies_and_closes_gap(self):
        _, key = self._project_write_credentials()
        path = "/projects/7.json"
        async with self._account_client("off", project_write_mode="oauth+api-key") as client:
            for name, parent in (("top", None), ("child", 7)):
                result = await client.post("/projects.json", headers=key, json={
                    "project": {"name": name, "identifier": name, "parent_id": parent},
                })
                self.assertEqual(201, result.status_code)
            self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            project_jobs.initialize(self.path)
            self.db.executescript("CREATE TABLE extra(project_id INTEGER);")
            self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            self.db.executescript("DROP TABLE extra; INSERT INTO git_host_connections(project_id) VALUES(8);")
            self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            self.db.executescript("DELETE FROM git_host_connections;")
            self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
            self.assertEqual(403, (await client.put("/projects/8/archive.json", headers=key)).status_code)
        self.db.executescript("UPDATE users SET status=3 WHERE id=23;")
        with self.assertRaises(ProjectUnavailable):
            project_jobs.run_next(self.path)
        self.db.executescript("UPDATE users SET status=1 WHERE id=23; UPDATE projects SET name='New' WHERE id=8;")
        with self.assertRaisesRegex(ValueError, "tree changed"):
            project_jobs.run_next(self.path)
        self.db.executescript("UPDATE projects SET name='child',description='Added' WHERE id=8;")
        with self.assertRaisesRegex(ValueError, "content changed"):
            project_jobs.run_next(self.path)
        self.db.executescript("UPDATE projects SET description=NULL WHERE id=8; INSERT INTO news(project_id) VALUES(8);")
        with self.assertRaisesRegex(ValueError, "content"):
            project_jobs.run_next(self.path)
        self.assertEqual([(10,), (10,)], self.db.execute("SELECT status FROM projects WHERE id>6").fetchall())
        self.db.executescript("DELETE FROM news;")
        self.assertTrue(project_jobs.run_next(self.path))
        self.assertFalse(project_jobs.run_next(self.path))
        self.assertEqual((6, 12), self.db.execute("SELECT COUNT(*),MAX(rgt) FROM projects").fetchone())
        self.assertFalse(self.db.execute("SELECT 1 FROM wikis WHERE project_id>6").fetchone())
        self.assertEqual(("mail_destroy_project_with_subprojects_successful",),
                         self.db.execute("SELECT outcome FROM python_project_deletions").fetchone())

    async def test_project_deletion_cascades_scoped_content_and_rechecks_changes(self):
        _, key = self._project_write_credentials()
        project_jobs.initialize(self.path)
        wiki_mail.initialize(self.path)
        self.db.executescript("""
            INSERT INTO news VALUES(1,6,'Before'),(2,2,'Other');
            WITH RECURSIVE batch(n) AS (VALUES(3) UNION ALL SELECT n+1 FROM batch WHERE n<520)
              INSERT INTO news SELECT n,6,'Multiple batches' FROM batch;
            INSERT INTO comments VALUES(1,'News',1),(2,'News',2);
            INSERT INTO reactions VALUES('Comment',1),('News',1),('Issue',1),('Journal',1),('Issue',3);
            INSERT INTO documents VALUES(1,6);
            INSERT INTO boards VALUES(1,1,NULL);
            INSERT INTO messages VALUES(1,1,NULL);
            INSERT INTO watchers VALUES(4,'Message',1,21),(5,'WikiPage',1,21);
            INSERT INTO projects_webhooks VALUES(1);
            INSERT INTO project_sprints VALUES(1,6);
            INSERT INTO issue_sprint_assignments VALUES(4,1);
            INSERT INTO issue_board_limits VALUES(1);
            INSERT INTO queries_roles VALUES(1,9),(3,9);
            INSERT INTO repositories VALUES(1,1),(2,2);
            INSERT INTO changesets(id,repository_id) VALUES(1,1),(2,2);
            INSERT INTO changesets_issues VALUES(1,3),(2,1);
            INSERT INTO changes VALUES(1),(2);
            INSERT INTO changeset_parents VALUES(2,1);
            UPDATE wiki_contents SET id=page_id;
            INSERT INTO wiki_content_versions VALUES(1),(3);
            INSERT INTO wiki_redirects VALUES(2,1);
            UPDATE projects SET default_version_id=9 WHERE id=2;
            UPDATE versions SET sharing='system' WHERE id=9;
        """)
        async with self._account_client("off", project_write_mode="oauth+api-key") as client:
            path = "/projects/1.json"
            self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            self.db.executescript("DELETE FROM attachments; INSERT INTO project_sprint_events VALUES(1);")
            self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            self.db.executescript("DELETE FROM project_sprint_events; UPDATE issues SET parent_id=1 WHERE id=3;")
            self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            self.db.executescript("UPDATE issues SET parent_id=NULL,category_id=1 WHERE id=3;")
            self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            self.db.executescript("UPDATE issues SET category_id=NULL WHERE id=3; INSERT INTO settings VALUES('webhooks_enabled','1');")
            self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            self.db.executescript("DELETE FROM settings WHERE name='webhooks_enabled';")
            self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
        self.db.executescript("UPDATE news SET title='Changed' WHERE id=1;")
        with self.assertRaisesRegex(ValueError, "content changed"):
            project_jobs.run_next(self.path)
        self.db.executescript("""
            UPDATE news SET title='Before' WHERE id=1;
            INSERT INTO python_project_notifications(job_id,address_id,address,message_id)
              VALUES(1,10,'owner@example.test','duplicate');
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            project_jobs.run_next(self.path)
        self.assertEqual((5,), self.db.execute("SELECT COUNT(*) FROM issues").fetchone())
        self.assertEqual((9, 0), self.db.execute("SELECT fixed_version_id,lock_version FROM issues WHERE id=3").fetchone())
        self.db.executescript("DELETE FROM python_project_notifications WHERE message_id='duplicate';")
        self.assertTrue(project_jobs.run_next(self.path))
        self.assertEqual([(3, None, 1)], self.db.execute("SELECT id,fixed_version_id,lock_version FROM issues").fetchall())
        self.assertEqual((None,), self.db.execute("SELECT default_version_id FROM projects WHERE id=2").fetchone())
        self.assertEqual([(2,)], self.db.execute("SELECT id FROM comments").fetchall())
        self.assertEqual([(2,)], self.db.execute("SELECT id FROM news").fetchall())
        self.assertEqual([("Issue", 3)], self.db.execute("SELECT * FROM reactions").fetchall())
        self.assertEqual([(3,)], self.db.execute("SELECT wiki_content_id FROM wiki_content_versions").fetchall())
        self.assertEqual([(3, 9)], self.db.execute("SELECT * FROM queries_roles").fetchall())
        self.assertEqual([(2,)], self.db.execute("SELECT * FROM changes").fetchall())
        for table in ("time_entries", "documents", "boards", "messages", "issue_relations", "journal_details",
                      "issue_sprint_assignments", "project_sprints", "issue_board_limits", "projects_webhooks",
                      "wiki_redirects", "changeset_parents", "changesets_issues"):
            self.assertIsNone(self.db.execute(f"SELECT 1 FROM {table}").fetchone(), table)

    async def test_project_deletion_upgrade_keeps_old_jobs_limited_to_empty_projects(self):
        self._project_write_credentials()
        self.db.executescript("""
            CREATE TABLE python_project_deletions(id INTEGER PRIMARY KEY,project_id INTEGER,user_id INTEGER,
                as_admin INTEGER,tree_json TEXT,created_on TEXT,completed_on TEXT,outcome TEXT);
            INSERT INTO python_project_deletions VALUES(1,4,23,1,
                '[[4, null, "closed", "2023-01-01 10:11:12.111", "Closed"]]',datetime('now'),NULL,NULL);
            UPDATE projects SET status=10 WHERE id=4;
        """)
        project_jobs.initialize(self.path)
        project_jobs.initialize(self.path)
        with self.assertRaisesRegex(ValueError, "Legacy job"):
            project_jobs.run_next(self.path)
        self.db.executescript("DELETE FROM versions WHERE project_id=4;")
        self.assertTrue(project_jobs.run_next(self.path))

    async def test_project_deletion_smtp_delivery_retries_and_rechecks_recipients(self):
        _, key = self._project_write_credentials()
        project_jobs.initialize(self.path)
        self.db.executescript("""
            INSERT INTO email_addresses VALUES(23,0,'secondary@example.test',11,1),(23,0,'off@example.test',12,0);
            INSERT INTO email_addresses VALUES(23,0,'owner@example.test',13,1);
            UPDATE users SET language='ja' WHERE id=23;
            INSERT INTO settings VALUES('host_name','redmine.example'),('protocol','https');
        """)
        async with self._account_client("off", project_write_mode="oauth+api-key") as client:
            data = {"project": {"name": "Test <A>", "identifier": "test-mail"}}
            self.assertEqual(201, (await client.post("/projects.json", headers=key, json=data)).status_code)
            self.assertEqual(204, (await client.delete("/projects/test-mail.json", headers=key)).status_code)
        self.assertTrue(project_jobs.run_next(self.path))
        self.db.executescript("UPDATE email_addresses SET notify=0 WHERE id=11;")
        sql = "SELECT state FROM python_project_notifications ORDER BY id"
        self.assertEqual([("pending",), ("pending",)], self.db.execute(sql).fetchall())
        received = []

        async def receiver(reader, writer):
            writer.write(b"220 localhost\r\n")
            while line := await reader.readline():
                if line.startswith(b"rcpt") and not received:
                    received.append(None)
                    writer.write(b"450 deferred\r\n")
                elif line == b"data\r\n":
                    writer.write(b"354 send mail\r\n")
                    received.append(await reader.readuntil(b"\r\n.\r\n"))
                    writer.write(b"250 accepted\r\n")
                else:
                    writer.write(b"250 OK\r\n")
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(receiver, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            with self.assertRaises(smtplib.SMTPRecipientsRefused):
                await asyncio.to_thread(project_jobs.deliver_next, self.path, port)
            self.assertEqual([("pending",), ("pending",)], self.db.execute(sql).fetchall())
            self.assertTrue(await asyncio.to_thread(project_jobs.deliver_next, self.path, port))
            self.assertFalse(await asyncio.to_thread(project_jobs.deliver_next, self.path, port))
        self.assertEqual([("sent",), ("skipped",)], self.db.execute(sql).fetchall())
        self.assertEqual(2, len(received))
        msg = email.message_from_bytes(received[1], policy=email.policy.default)
        self.assertEqual("owner@example.test", msg["To"])
        self.assertEqual((str(msg["Message-ID"]),), self.db.execute(
            "SELECT message_id FROM python_project_notifications WHERE state='sent'").fetchone())
        self.assertEqual("[Redmine] セキュリティ通知", msg["Subject"])
        self.assertEqual("https://redmine.example/admin/projects", msg["X-Redmine-Url"])
        plain = msg.get_body(("plain",)).get_content()
        self.assertIn("プロジェクト Test <A> を削除しました。", plain)
        self.assertIn("127.0.0.1", plain)
        self.assertIn("Test &lt;A&gt;", msg.get_body(("html",)).get_content())

    async def test_project_deletion_ambiguous_smtp_result_preserves_claim(self):
        _, key = self._project_write_credentials()
        project_jobs.initialize(self.path)
        async with self._account_client("off", project_write_mode="oauth+api-key") as client:
            data = {"project": {"name": "Unknown", "identifier": "unknown"}}
            self.assertEqual(201, (await client.post("/projects.json", headers=key, json=data)).status_code)
            self.assertEqual(204, (await client.delete("/projects/unknown.json", headers=key)).status_code)
        self.assertTrue(project_jobs.run_next(self.path))
        with patch("python_core_project_mail.smtplib.SMTP") as smtp:
            smtp.return_value.send_message.side_effect = smtplib.SMTPServerDisconnected("No final acknowledgement")
            with self.assertRaises(smtplib.SMTPServerDisconnected):
                project_jobs.deliver_next(self.path, 2525)
            self.assertFalse(project_jobs.deliver_next(self.path, 2525))
            smtp.return_value.send_message.assert_called_once()
        self.assertEqual(("sending", None), self.db.execute(
            "SELECT state,sent_on FROM python_project_notifications").fetchone())

    def _group_write_credentials(self):
        credentials = self._account_credentials()
        self._membership_write_schema()
        self._field_schema()
        self.db.executescript("""
            ALTER TABLE users ADD COLUMN twofa_required INTEGER DEFAULT 0;
            ALTER TABLE user_preferences ADD COLUMN time_zone TEXT;
            CREATE TABLE watchers(id INTEGER PRIMARY KEY, watchable_type TEXT, watchable_id INTEGER, user_id INTEGER);
            INSERT INTO custom_fields(id,position,type,name,visible,multiple,field_format) VALUES
                (43,1,'GroupCustomField','Code',1,0,'string'),(44,2,'GroupCustomField','Private',0,0,'string');
            UPDATE tokens SET user_id=23;
        """)
        return credentials

    def _group_admin_client(self, **options):
        modes = dict.fromkeys(("group_mode", "group_write_mode", "membership_mode", "membership_write_mode"),
                              "oauth+api-key")
        return self._account_client("off", **(modes | options))

    async def _group_revision(self, client, key, url):
        response = await client.get(url, headers=key)
        self.assertEqual(200, response.status_code, url)
        return response.text.split('name="revision" value="')[1].split('"')[0]

    async def test_group_admin_modes_profile_and_directory(self):
        oauth, key = self._group_write_credentials()
        self.db.executescript("""
            UPDATE users SET language='en' WHERE id=23;
            INSERT INTO groups_users VALUES(22,21),(22,23);
            INSERT INTO custom_values VALUES(90,'Principal',22,43,'<Code>'),(91,'Principal',22,44,'Private text');
        """)
        async with self._account_client() as client:
            self.assertEqual(404, (await client.get("/groups", headers=key)).status_code)
        async with self._group_admin_client(group_mode="oauth") as client:
            self.assertEqual(401, (await client.get("/groups")).status_code)
            self.assertEqual(403, (await client.get("/groups", headers=key)).status_code)
            self.assertEqual(403, (await client.get("/groups", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET resource_owner_id=23,scopes='view_members';")
            self.assertEqual(403, (await client.get("/groups/new", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            directory = await client.get("/groups", headers=oauth)
            self.assertEqual(200, directory.status_code)
            self.assertIn("no-store", directory.headers["cache-control"])
            self.assertIn("QA &amp; Ops", directory.text)
            self.assertIn("2 users", directory.text)
            self.assertIn("Non member users", directory.text)
            self.assertIn("offset=1", (await client.get("/groups?limit=1", headers=oauth)).text)
            self.assertEqual("", (await client.head("/groups", headers=oauth)).text)
            results = await client.get("/groups?name=ops+qa", headers=oauth)
            self.assertIn('id="group-22"', results.text)
            self.assertNotIn('id="group-14"', results.text)
            self.assertNotIn('id="group-22"', (await client.get("/groups?name=%25", headers=oauth)).text)
            profile = await client.get("/groups/22")
            self.assertEqual(200, profile.status_code)
            self.assertIn("&lt;Code&gt;", profile.text)
            self.assertNotIn("Private text", profile.text)
            self.assertNotIn("Edit group", profile.text)
            self.assertIn("Test User", profile.text)
            self.db.executescript("UPDATE roles SET users_visibility='members_of_visible_projects' WHERE builtin=2;")
            profile = await client.get("/groups/22")
            self.assertIn("Test User", profile.text)
            self.assertNotIn("Other User", profile.text)
            self.db.executescript("UPDATE projects SET is_public=0 WHERE id=1;")
            self.assertEqual(404, (await client.get("/groups/22")).status_code)
            self.assertIn("Private text", (await client.get("/groups/22/edit", headers=oauth)).text)

    async def test_group_admin_general_fields_stale_and_deletion(self):
        _, key = self._group_write_credentials()
        actor = {**key, "Origin": "https://redmine.example"}
        self.db.executescript("UPDATE users SET language='en' WHERE id=23;")
        async with self._group_admin_client(group_write_mode="oauth") as client:
            self.assertNotIn("New group", (await client.get("/groups", headers=key)).text)
            self.assertEqual(403, (await client.get("/groups/new", headers=key)).status_code)
            self.assertEqual(403, (await client.post("/groups", data={"x": "1"}, headers=actor)).status_code)
        async with self._group_admin_client() as client:
            revision = await self._group_revision(client, key, "/groups/new")
            data = {"revision": revision, "group[name]": "QA & Ops", "group[twofa_required]": "1",
                    "group[custom_field_values][43]": "One", "group[custom_field_values][44]": "Internal"}
            self.assertEqual(403, (await client.post("/groups", data=data, headers=key)).status_code)
            self.assertEqual(422, (await client.post("/groups", data=data, headers=actor)).status_code)
            data.update({"group[name]": "<New>", "continue": "1"})
            created = await client.post("/groups", data=data, headers=actor)
            self.assertEqual(302, created.status_code)
            self.assertEqual("/groups/new", created.headers["location"])
            url = "/groups/24"
            self.assertEqual(("<New>", 1), self.db.execute("SELECT lastname,twofa_required FROM users WHERE id=24").fetchone())
            self.assertIn("&lt;New&gt;", (await client.get(url, headers=key)).text)
            self.assertNotIn("Internal", (await client.get(url, headers=key)).text)
            revision = await self._group_revision(client, key, url + "/edit")
            update = {"_method": "put", "revision": revision, "group[name]": "Updated"}
            for field in ("group[admin]", "group[user_ids][]", "confirm"):
                result = await client.post(url, headers=actor, data={**update, field: "1"})
                self.assertEqual(400, result.status_code)
            self.assertEqual(302, (await client.post(url, data=update, headers=actor)).status_code)
            self.assertEqual(409, (await client.post(url, data=update, headers=actor)).status_code)
            self.db.executescript("INSERT INTO settings(name,value) VALUES('twofa','2');")
            revision = await self._group_revision(client, key, url + "/edit")
            result = await client.patch(url, headers=actor, data={"revision": revision, "group[twofa_required]": "0"})
            self.assertEqual(403, result.status_code)
            for path in ("/groups/14/delete", "/groups/14/edit?tab=users", "/groups/14/users/new"):
                self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertEqual(403, (await client.post("/groups/14", data=update, headers=actor)).status_code)
            delete = {"revision": await self._group_revision(client, key, url + "/delete"), "_method": "delete"}
            self.assertEqual(422, (await client.post(url, data=delete, headers=actor)).status_code)
            self.assertEqual(302, (await client.post(url, data=dict(delete, confirm="Yes"), headers=actor)).status_code)
            self.assertEqual(404, (await client.get(url, headers=key)).status_code)
            self.assertFalse(self.db.execute("SELECT 1 FROM custom_values WHERE customized_id=24").fetchall())

    async def test_group_admin_multiple_values_review_and_order(self):
        _, key = self._group_write_credentials()
        actor = {**key, "Origin": "https://redmine.example"}
        self.db.executescript("""
            INSERT INTO custom_fields(id,position,type,name,visible,multiple,field_format,possible_values)
              VALUES(45,3,'GroupCustomField','Sites',1,1,'list','---\n- West\n- East\n');
            INSERT INTO settings(name,value) VALUES('user_format','lastname_firstname');
            UPDATE users SET lastname='Alpha' WHERE id=21;
            INSERT INTO groups_users VALUES(22,21),(22,23);
        """)
        async with self._group_admin_client(user_index_mode="oauth+api-key") as client:
            self.assertIn('href="/groups"', (await client.get("/users", headers=key)).text)
            users = await client.get("/groups/22/edit?tab=users&limit=1", headers=key)
            self.assertIn("Alpha Test", users.text)
            self.assertNotIn("User Other", users.text)
            url = "/groups/22"
            data = {"revision": await self._group_revision(client, key, url + "/edit"),
                    "group[custom_field_values][45][]": ["", "East", "West"]}
            self.assertEqual(302, (await client.patch(url, data=data, headers=actor)).status_code)
            self.assertIn("East, West", (await client.get(url, headers=key)).text)
            revision = await self._group_revision(client, key, url + "/edit")
            delete = {"revision": revision, "confirm": "Yes", "_method": "delete"}
            self.assertEqual(409, (await client.post(url, headers=actor, data=delete)).status_code)
            self.assertEqual(200, (await client.get(url, headers=key)).status_code)

    async def test_group_admin_member_search_confirmation_and_grants(self):
        _, key = self._group_write_credentials()
        actor = {**key, "Origin": "https://redmine.example"}
        self.db.executescript("""
            DELETE FROM member_roles WHERE inherited_from IS NOT NULL;
            UPDATE users SET language='en' WHERE id=23;
            INSERT INTO users(id,type,login,status) VALUES(31,'User','locked',3);
        """)
        async with self._group_admin_client() as client:
            path = "/groups/22/users"
            candidates = await client.get(path + "/new?q=other%40example.test", headers=key)
            self.assertIn("Test User", candidates.text)
            self.assertNotIn("Other User", candidates.text)
            add = {"revision": await self._group_revision(client, key, path + "/new"), "user_ids[]": ["21", "31"]}
            self.assertEqual(404, (await client.post(path, headers=actor, data=add)).status_code)
            add["user_ids[]"] = ["21", "23"]
            with patch("python_core_membership_writes.MAX_VALUES", 1):
                self.assertEqual(503, (await client.post(path, headers=actor, data=add)).status_code)
            self.assertFalse(self.db.execute("SELECT 1 FROM groups_users").fetchall())
            self.assertEqual(302, (await client.post(path, headers=actor, data=add)).status_code)
            self.assertEqual(409, (await client.post(path, headers=actor, data=add)).status_code)
            self.assertEqual(2, self.db.execute("SELECT count(*) FROM member_roles WHERE inherited_from=1").fetchone()[0])
            revision = await self._group_revision(client, key, "/groups/22/edit?tab=users")
            data = {"revision": revision, "_method": "delete", "user_ids[]": "21"}
            review = await client.post(path, headers=actor, data=data)
            self.assertEqual(200, review.status_code)
            data["review"] = review.text.split('name="review" value="')[1].split('"')[0]
            data["confirm"] = "Yes"
            forged = await client.post(path, headers=actor, data={**data, "user_ids[]": "23"})
            self.assertEqual(409, forged.status_code)
            self.assertEqual(302, (await client.post(path, headers=actor, data=data)).status_code)
            self.assertEqual([(22, 23)], self.db.execute("SELECT * FROM groups_users").fetchall())
            self.assertTrue(self.db.execute("SELECT 1 FROM member_roles WHERE member_id=1 AND inherited_from IS NULL").fetchone())

    async def test_group_admin_project_creation_update_and_inheritance(self):
        _, key = self._group_write_credentials()
        actor = {**key, "Origin": "https://redmine.example"}
        self.db.executescript("""
            UPDATE projects SET inherit_members=1 WHERE id=3;
            DELETE FROM member_roles WHERE inherited_from IS NOT NULL;
            INSERT INTO groups_users VALUES(22,23);
        """)
        base = "/groups/22/memberships"
        async with self._group_admin_client(membership_write_mode="oauth") as client:
            self.assertEqual(403, (await client.get(base + "/new", headers=key)).status_code)
        async with self._group_admin_client(membership_mode="off") as client:
            self.assertEqual(403, (await client.get("/groups/22/edit?tab=memberships", headers=key)).status_code)
        async with self._group_admin_client() as client:
            create = {"revision": await self._group_revision(client, key, base + "/new"),
                      "membership[project_ids][]": "2", "membership[role_ids][]": ["8", "9"]}
            response = await client.post(base, data=create, headers=actor)
            self.assertEqual(302, response.status_code)
            self.assertIn("(inherited)", (await client.get(response.headers["location"], headers=key)).text)
            self.assertEqual(404, (await client.get(base + "/1/edit", headers=key)).status_code)
            ids = dict(self.db.execute("SELECT project_id,id FROM members WHERE user_id=22"))
            parent, child = [base + "/" + str(ids[pid]) for pid in (2, 3)]
            delete = {"_method": "delete", "confirm": "1", "revision": await self._group_revision(client, key, child + "/edit")}
            self.assertEqual(422, (await client.post(child, data=delete, headers=actor)).status_code)
            update = {"revision": await self._group_revision(client, key, parent + "/edit"), "membership[role_ids][]": "9"}
            self.assertEqual(302, (await client.put(parent, data=update, headers=actor)).status_code)
            self.assertEqual(409, (await client.post(parent, data=delete, headers=actor)).status_code)
            delete["revision"] = await self._group_revision(client, key, parent + "/edit")
            self.assertEqual(302, (await client.post(parent, data=delete, headers=actor)).status_code)
            self.assertEqual([(1,)], self.db.execute("SELECT project_id FROM members WHERE user_id=22").fetchall())
            self.assertFalse(self.db.execute("SELECT 1 FROM member_roles WHERE inherited_from IS NOT NULL").fetchall())

    async def test_group_admin_add_roles_to_existing_and_inherited_memberships(self):
        _, key = self._group_write_credentials()
        actor = {**key, "Origin": "https://redmine.example"}
        self.db.executescript("UPDATE projects SET inherit_members=1 WHERE id=3;")
        async with self._group_admin_client() as client:
            for gid in (22, 14):
                base = f"/groups/{gid}/memberships"
                for roles in (["8"], ["8", "9"]):
                    data = {"revision": await self._group_revision(client, key, base + "/new"),
                            "membership[project_ids][]": ["2", "3"], "membership[role_ids][]": roles}
                    self.assertEqual(302, (await client.post(base, data=data, headers=actor)).status_code)
                    rows = self.db.execute("""
                        SELECT m.project_id,r.role_id,r.inherited_from IS NOT NULL FROM members m
                        JOIN member_roles r ON m.id=r.member_id WHERE m.user_id=? AND m.project_id IN (2,3)
                        ORDER BY 1,2
                    """, (gid,)).fetchall()
                    self.assertEqual([(pid, int(role), pid == 3) for pid in (2, 3) for role in roles], rows)

    async def test_group_write_modes_and_admin_scope(self):
        oauth, key = self._group_write_credentials()
        data = {"group": {"name": "New group"}}
        path = "/groups.json"
        self.assertEqual(405, (await self.client.post(path, headers=key, json=data)).status_code)
        self.assertEqual(404, (await self.client.post("/groups/22/users.xml", headers=key, json={"user_id": 21})).status_code)
        async with self._account_client("off", scheme="http", group_write_mode="oauth") as client:
            self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)
        async with self._account_client("off", group_write_mode="oauth") as client:
            self.assertEqual(401, (await client.post(path, json=data)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, json=data)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET resource_owner_id=23,scopes='view_members';")
            self.assertEqual(403, (await client.delete("/groups/22.xml", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(405, (await client.get("/groups/22/users.xml", headers=oauth)).status_code)
            self.assertEqual(404, (await client.delete("/groups/21.xml", headers=oauth)).status_code)
            self.assertEqual(204, (await client.patch("/groups/13.xml", headers=oauth, json=data)).status_code)
            self.assertEqual(204, (await client.delete("/groups/14.json", headers=oauth)).status_code)
            result = await client.post("/groups/13/users.json", headers=oauth, json={"user_id": 21})
            self.assertEqual(403, result.status_code)
            self.assertEqual(2, self.db.execute("SELECT count(*) FROM users WHERE id IN (13,14)").fetchone()[0])
            results = await asyncio.gather(*(client.post(path, headers=oauth, json=data) for _ in range(3)))
            self.assertEqual([201, 422, 422], sorted(r.status_code for r in results))
            self.db.executescript("UPDATE users SET admin=0 WHERE id=23;")
            self.assertEqual(403, (await client.delete("/groups/22.json", headers=oauth)).status_code)

    async def test_group_write_custom_values_replacement_and_validation(self):
        _, key = self._group_write_credentials()
        async with self._account_client("off", group_write_mode="oauth+api-key", group_mode="oauth+api-key") as client:
            attrs = {"name": "Engineering", "twofa_required": True, "user_ids": [21],
                     "custom_field_values": {"43": "Public", "44": "Internal"}}
            created = await client.post("/groups.json", headers=key, json={"group": attrs})
            self.assertEqual(201, created.status_code)
            self.assertEqual("https://redmine.example/groups/24", created.headers["location"])
            self.assertEqual([{"id": 43, "name": "Code", "value": "Public"}], created.json()["group"]["custom_fields"])
            url = "/groups/24.xml"
            self.assertEqual([("Principal", "Public"), ("Principal", "Internal")], self.db.execute(
                "SELECT customized_type,value FROM custom_values WHERE customized_id=24 ORDER BY custom_field_id").fetchall())
            for invalid, status in [({"name": "qa & ops"}, 422), ({"user_ids": [9999]}, 404),
                                    ({"name": " "}, 422), ({"admin": True}, 400), ({"user_ids": [False]}, 400)]:
                result = await client.put(url, headers=key, json={"group": {"user_ids": [], **invalid}})
                self.assertEqual(status, result.status_code)
            self.assertEqual([(24, 21)], self.db.execute("SELECT * FROM groups_users").fetchall())
            form = {"group[name]": "Engineering II", "group[user_ids][]": ["", 23], "group[twofa_required]": "0"}
            self.assertEqual(204, (await client.patch(url, headers=key, data=form)).status_code)
            self.assertEqual([("Engineering II", 0)], self.db.execute(
                "SELECT lastname,twofa_required FROM users WHERE id=24").fetchall())
            self.assertEqual([(24, 23)], self.db.execute("SELECT * FROM groups_users").fetchall())
            self.assertEqual(204, (await client.delete(url, headers=key)).status_code)
            self.assertEqual(404, (await client.delete(url, headers=key)).status_code)
            self.assertFalse(self.db.execute("SELECT 1 FROM custom_values WHERE customized_id=24").fetchall())

    async def test_group_write_xml_and_incremental_user_routes(self):
        _, key = self._group_write_credentials()
        async with self._account_client("off", group_write_mode="oauth+api-key") as client:
            headers = {**key, "Content-Type": "application/xml"}
            xml = (b'<group><name>Design</name><twofa_required type="boolean">true</twofa_required>'
                   b'<user_ids type="array"><user_id>21</user_id></user_ids></group>')
            created = await client.post("/groups.xml", headers=headers, content=xml)
            self.assertEqual(201, created.status_code)
            self.assertEqual("Design", ElementTree.fromstring(created.content).findtext("name"))
            users = "/groups/24/users.json"
            result = await client.post(users, headers=key, json={"user_id": 21})
            self.assertEqual(422, result.status_code)
            self.assertEqual(["User is invalid"], result.json()["errors"])
            self.assertEqual(204, (await client.post(users, headers=headers, content=b"<user_id>23</user_id>")).status_code)
            self.assertEqual(204, (await client.delete(users + "?user_ids[]=21&user_ids[]=23", headers=key)).status_code)
            self.assertEqual(404, (await client.delete("/groups/24/users/21.json", headers=key)).status_code)
            self.assertEqual(204, (await client.post(users, headers=key, data={"user_id": 21})).status_code)
            self.assertEqual(204, (await client.delete("/groups/24/users/21.xml", headers=key)).status_code)
            self.assertFalse(self.db.execute("SELECT 1 FROM groups_users").fetchall())

    async def test_group_user_removal_checks_origins_and_preserves_parallel_grants(self):
        _, key = self._group_write_credentials()
        self.db.executescript("""
            INSERT INTO users(id,type,lastname,status,admin) VALUES(24,'Group','Support',1,0);
            INSERT INTO members(id,project_id,user_id) VALUES(9,1,24);
            INSERT INTO member_roles(id,member_id,role_id) VALUES(11,9,8);
            DELETE FROM member_roles WHERE inherited_from IS NOT NULL;
        """)
        async with self._account_client("off", group_write_mode="oauth+api-key") as client:
            for gid in (22, 24):
                result = await client.post(f"/groups/{gid}/users.json", headers=key, json={"user_id": 23})
                self.assertEqual(204, result.status_code)
            sql = "SELECT role_id,inherited_from FROM member_roles WHERE inherited_from IS NOT NULL ORDER BY id"
            self.assertEqual([(8, 1), (8, 11)], self.db.execute(sql).fetchall())
            path = "/groups/22/users/23.json"
            self.db.executescript("UPDATE member_roles SET role_id=9 WHERE inherited_from=1;")
            self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            self.assertEqual([(9, 1), (8, 11)], self.db.execute(sql).fetchall())
            self.db.executescript("UPDATE member_roles SET role_id=8 WHERE inherited_from=1;")
            self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
            self.assertEqual([(8, 11)], self.db.execute(sql).fetchall())
            self.assertEqual([(24, 23)], self.db.execute("SELECT * FROM groups_users").fetchall())

    async def test_group_user_changes_in_large_groups(self):
        _, key = self._group_write_credentials()
        with self.db:
            self.db.executemany("INSERT INTO users(id,type,status,admin) VALUES(?,'User',1,0)",
                                [(uid,) for uid in range(100, 2200)])
            self.db.execute("INSERT INTO groups_users SELECT 22,id FROM users WHERE id>=100")
        async with self._account_client("off", group_write_mode="oauth+api-key") as client:
            result = await client.post("/groups/22/users.json", headers=key, json={"user_id": 23})
            self.assertEqual(204, result.status_code)
            self.assertEqual(204, (await client.delete("/groups/22/users/23.xml", headers=key)).status_code)
            self.assertEqual(2100, self.db.execute("SELECT count(*) FROM groups_users").fetchone()[0])

    async def test_group_write_grant_rollback_and_scoped_cleanup(self):
        _, key = self._group_write_credentials()
        self.db.executescript("""
            UPDATE projects SET inherit_members=1 WHERE id=6;
            UPDATE projects SET default_assigned_to_id=22 WHERE id=1;
            UPDATE issue_categories SET assigned_to_id=22 WHERE id=1;
            UPDATE issues SET assigned_to_id=22 WHERE id=1;
            INSERT INTO watchers VALUES(1,'Issue',1,22),(2,'Issue',1,21);
            DELETE FROM member_roles WHERE inherited_from IS NOT NULL;
        """)
        async with self._account_client("off", group_write_mode="oauth+api-key") as client:
            path = "/groups/22.json"
            attrs = {"group": {"name": "Release team", "user_ids": [23]}}
            with patch("python_core_membership_writes.MAX_VALUES", 1):
                self.assertEqual(503, (await client.put(path, headers=key, json=attrs)).status_code)
            self.assertEqual("QA & Ops", self.db.execute("SELECT lastname FROM users WHERE id=22").fetchone()[0])
            self.assertFalse(self.db.execute("SELECT 1 FROM groups_users").fetchall())
            self.assertEqual(204, (await client.put(path, headers=key, json=attrs)).status_code)
            self.assertEqual(2, self.db.execute("SELECT count(*) FROM member_roles WHERE inherited_from IS NOT NULL").fetchone()[0])
            self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
            self.assertEqual([(21,)], self.db.execute("SELECT user_id FROM watchers").fetchall())
            self.assertFalse(self.db.execute("SELECT 1 FROM member_roles WHERE inherited_from IS NOT NULL").fetchall())
            self.assertFalse(self.db.execute("SELECT 1 FROM members WHERE user_id=22 OR id>8").fetchall())
            for table, column in (("issues", "assigned_to_id"), ("issue_categories", "assigned_to_id"),
                                  ("projects", "default_assigned_to_id")):
                self.assertIsNone(self.db.execute(f"SELECT {column} FROM {table} WHERE id=1").fetchone()[0])

    def _group_credentials(self):
        credentials = self._account_credentials()
        self.db.executescript("""
            UPDATE users SET lastname='GroupAnonymous' WHERE id=13;
            CREATE TABLE groups_users(group_id INTEGER,user_id INTEGER);
            INSERT INTO groups_users VALUES(22,21),(22,23);
            INSERT INTO members VALUES(9,22,2),(10,22,5);
            INSERT INTO member_roles VALUES(9,9,11,NULL),(10,9,12,NULL);
            INSERT INTO custom_fields(id,position,type,name,visible,multiple) VALUES
                (43,1,'GroupCustomField','Code',1,0),(44,2,'GroupCustomField','Hidden',0,0);
            INSERT INTO custom_values VALUES(85,'Principal',22,43,'team'),(86,'Principal',22,44,'hidden item');
        """)
        return credentials

    async def test_group_visibility_and_project_associations_are_independent(self):
        oauth, key = self._group_credentials()
        url = "/groups/22.json?include=users,memberships"
        public = await self.client.get(url)
        self.assertEqual(200, public.status_code)
        data = public.json()["group"]
        self.assertEqual([21, 23], [u["id"] for u in data["users"]])
        self.assertEqual([2], [m["id"] for m in data["memberships"]])
        self.assertEqual(["team"], [f["value"] for f in data["custom_fields"]])
        self.assertEqual(401, (await self.client.get("/groups.json")).status_code)
        async with self._account_client("off", group_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.get("/groups.xml", headers=key)).status_code)
            self.assertEqual([], (await client.get(url, headers=oauth)).json()["group"]["memberships"])
            item = (await client.get(url, headers=key)).json()["group"]
            self.assertEqual([2, 9], [m["id"] for m in item["memberships"]])
            self.db.executescript("""
                UPDATE roles SET users_visibility='members_of_visible_projects' WHERE id IN (8,9);
                UPDATE oauth_access_tokens SET scopes='view_members';
            """)
            self.assertEqual(404, (await client.get(url, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project';")
            self.assertEqual([], (await client.get(url, headers=oauth)).json()["group"]["memberships"])
            self.db.executescript("DELETE FROM members WHERE user_id=21; UPDATE projects SET is_public=0 WHERE id=1;")
            self.db.executescript("UPDATE roles SET users_visibility='members_of_visible_projects' WHERE builtin IN (1,2);")
            self.assertEqual(404, (await client.get(url, headers=key)).status_code)
            conditional = await client.get(url, headers={"If-None-Match": public.headers["etag"]})
            self.assertEqual(404, conditional.status_code)
            self.assertNotIn("etag", conditional.headers)

    async def test_group_admin_catalog_builtins_and_limits(self):
        oauth, key = self._group_credentials()
        self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
        async with self._account_client(group_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.get("/groups.json", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            normal = (await client.get("/groups.json", headers=oauth)).json()["groups"]
            self.assertEqual([22], [g["id"] for g in normal])
            catalog = await client.get("/groups.json?builtin=1", headers=key)
            self.assertNotIn(b"hidden item", catalog.content)
            self.assertEqual([*normal, {"id": 13, "name": "GroupAnonymous", "builtin": "anonymous"},
                              {"id": 14, "name": "GroupNonMember", "builtin": "non_member"}], catalog.json()["groups"])
            builtin = await client.get("/groups/13.xml?include=users,memberships", headers=oauth)
            root = ElementTree.fromstring(builtin.content)
            self.assertIsNone(root.find("users"))
            self.assertIsNotNone(root.find("memberships"))
            for url, status in [("/groups/21.xml", 404), ("/groups/0.json", 404), ("/groups/999.json", 404),
                                ("/groups/22.xml?include=bad", 400), ("/groups.json?builtin=2", 400)]:
                self.assertEqual(status, (await client.get(url, headers=key)).status_code)
            with self.db:
                self.db.executemany("INSERT INTO users(id,type,status,lastname) VALUES(?,'Group',1,?)",
                                    [(i, str(i)) for i in range(100, 357)])
            oversized = await client.get("/groups.json", headers=key)
            self.assertEqual(503, oversized.status_code)
            self.assertFalse(oversized.content)

    async def test_directory_modes_key_tracking_and_revalidation(self):
        oauth, key = self._group_credentials()
        paths = ("/roles/9.xml", "/memberships/2.json", "/groups/22.xml")
        async with self._account_client(project_mode="oauth+api-key") as client:
            for path in paths:
                self.assertEqual(403, (await client.get(path, headers=key)).status_code)
        async with self._account_client("off", role_mode="oauth") as client:
            self.assertEqual(403, (await client.get(paths[0], headers=key)).status_code)
            self.assertEqual(200, (await client.get(paths[0], headers=oauth)).status_code)
            self.assertEqual(403, (await client.get(paths[2], headers=oauth)).status_code)
        async with self._account_client("off", membership_mode="oauth+api-key", group_mode="oauth+api-key",
                                        role_mode="oauth+api-key") as client:
            self.db.executescript("UPDATE roles SET permissions=x'ff' WHERE id=9;")
            self.assertEqual(503, (await client.get(paths[0], headers=key)).status_code)
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.assertEqual(404, (await client.get("/roles/999.xml", headers=key)).status_code)
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("UPDATE roles SET permissions='--- []' WHERE id=9;")
            for path in paths:
                result = await client.head(path, headers={**key, "If-None-Match": "*"})
                self.assertEqual(200, result.status_code)
                self.assertEqual("private, no-store", result.headers["cache-control"])
                self.assertNotIn("etag", result.headers)
                self.assertFalse(result.content)
                self.assertEqual(403, (await client.get(path, headers={**key, **oauth})).status_code)
            self.db.executescript("DELETE FROM tokens; UPDATE oauth_access_tokens SET revoked_at=datetime('now');")
            self.assertEqual(401, (await client.get("/memberships/5.json", headers=key)).status_code)
            for path in paths:
                self.assertEqual(401, (await client.get(path, headers=oauth)).status_code)
                self.assertEqual(200, (await client.get(path, headers=key)).status_code)
            self.db.executescript("UPDATE settings SET value='1' WHERE name='login_required';")
            for path in paths:
                self.assertEqual(401, (await client.get(path, headers=key)).status_code)

    def _issue_credentials(self):
        oauth, key = self._account_credentials()
        self.db.executescript(ISSUE_INCLUDES + """
            UPDATE settings SET value='1' WHERE name='login_required';
            UPDATE roles SET permissions='---\n- :view_issues\n- :view_time_entries\n- :view_issue_watchers\n'
                WHERE id=9;
            UPDATE member_roles SET role_id=9 WHERE member_id=5;
            ALTER TABLE time_entries ADD COLUMN user_id INTEGER DEFAULT 23;
            UPDATE issues SET author_id=23 WHERE id IN (2,3,5);
            INSERT INTO groups_users VALUES(22,21);
            INSERT INTO user_preferences VALUES(21,1,'---\n:comments_sorting: desc\n');
        """)
        return oauth, key

    def _watcher_credentials(self):
        credentials = self._issue_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :add_issue_watchers\n- :delete_issue_watchers\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='view_issues add_issue_watchers delete_issue_watchers';
            DELETE FROM watchers WHERE watchable_type='Issue';
        """)
        return credentials

    def _watchers(self):
        return self.db.execute("SELECT watchable_type,watchable_id,user_id FROM watchers ORDER BY 1,2,3").fetchall()

    async def test_watcher_writes_require_separate_grants_and_issue_visibility(self):
        oauth, key = self._watcher_credentials()
        path = "/issues/1/watchers.json"
        async with self._account_client("off", watcher_mode="oauth+api-key") as client:
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues delete_issue_watchers';")
            self.assertEqual(403, (await client.post(path, headers=oauth, json={"user_id": 21})).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='add_issue_watchers';")
            self.assertEqual(403, (await client.post(path, headers=oauth, json={"user_id": 21})).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues add_issue_watchers';")
            self.assertEqual(403, (await client.delete("/issues/1/watchers/21.xml", headers=oauth)).status_code)
            for issue in (2, 99999):
                response = await client.post(f"/issues/{issue}/watchers.json", headers=key, json={"user_id": 21})
                self.assertEqual(403, response.status_code)
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("UPDATE roles SET permissions='---\n- :view_issues\n' WHERE id=9;")
            self.assertEqual(403, (await client.post(path, headers=oauth, json={"user_id": 21})).status_code)
            self.db.executescript("UPDATE users SET admin=1 WHERE id=21; UPDATE projects SET status=5 WHERE id=1;")
            self.assertEqual(403, (await client.post(path, headers=key, json={"user_id": 21})).status_code)
            self.db.executescript("UPDATE projects SET status=1 WHERE id=1; DELETE FROM enabled_modules;")
            self.assertEqual(403, (await client.post(path, headers=key, json={"user_id": 21})).status_code)
            self.assertEqual([("Message", 1, 21)], self._watchers())

    async def test_watcher_batches_eligibility_duplicates_and_removal(self):
        oauth, key = self._watcher_credentials()
        self.db.executescript("""
            INSERT INTO users(id,type,status,admin) VALUES(24,'User',3,0),(25,'User',1,0);
            UPDATE issues SET assigned_to_id=22 WHERE id=2;
        """)
        path = "/issues/2/watchers.json"
        async with self._account_client("off", watcher_mode="oauth+api-key") as client:
            response = await client.post(path, headers=oauth, json={"watcher": {"user_ids": [21, 22, 22, 13, 24, 25, 99]}})
            self.assertEqual(204, response.status_code)
            self.assertEqual(b"", response.content)
            self.assertNotIn("content-length", response.headers)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertNotIn("etag", response.headers)
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.assertEqual([("Issue", 2, 21), ("Issue", 2, 22), ("Message", 1, 21)], self._watchers())
            responses = await asyncio.gather(*(client.post(path, headers=key, data={"user_id": "23"}) for _ in range(5)))
            self.assertEqual([204] * 5, [r.status_code for r in responses])
            self.assertEqual(1, self._watchers().count(("Issue", 2, 23)))
            for uid in (21, 21, 22, 23):
                self.assertEqual(204, (await client.delete(f"/issues/2/watchers/{uid}.xml", headers=oauth)).status_code)
            self.assertEqual(404, (await client.delete("/issues/2/watchers/999.xml", headers=key)).status_code)
            self.db.executescript("UPDATE roles SET users_visibility='members_of_visible_projects' WHERE id IN (8,9);")
            xml = b'<watcher><user_ids type="array"><user_id>21</user_id><user_id>23</user_id></user_ids></watcher>'
            headers = {**oauth, "Content-Type": "application/xml"}
            self.assertEqual(204, (await client.post(path, headers=headers, content=xml)).status_code)
            self.assertEqual([("Issue", 2, 21), ("Message", 1, 21)], self._watchers())

    async def test_watcher_batch_and_key_usage_roll_back_together(self):
        oauth, key = self._watcher_credentials()
        path = "/issues/1/watchers.json"
        async with self._account_client("off", watcher_mode="oauth+api-key") as client:
            self.db.executescript("""
                CREATE UNIQUE INDEX fail_second ON watchers(watchable_type,watchable_id);
            """)
            request = {"watcher": {"user_ids": [21, 22]}}
            self.assertEqual(503, (await client.post(path, headers=oauth, json=request)).status_code)
            self.assertEqual([("Message", 1, 21)], self._watchers())
            self.db.executescript("""
                DROP INDEX fail_second;
                CREATE TRIGGER extra AFTER UPDATE ON tokens BEGIN UPDATE users SET admin=1 WHERE id=21; END;
            """)
            self.assertEqual(503, (await client.post(path, headers=key, json=request)).status_code)
            self.assertEqual([("Message", 1, 21)], self._watchers())
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.assertEqual(0, self.db.execute("SELECT admin FROM users WHERE id=21").fetchone()[0])

    async def test_watcher_request_limits_and_opt_in(self):
        oauth, key = self._watcher_credentials()
        path = "/issues/1/watchers.json"
        args = {"headers": oauth, "json": {"user_id": 21}}
        self.assertEqual(404, (await self.client.post(path, **args)).status_code)
        async with self._account_client(scheme="http", watcher_mode="oauth") as client:
            self.assertEqual(403, (await client.post(path, **args)).status_code)
        async with self._account_client(watcher_mode="oauth") as client:
            self.assertEqual(405, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(400, (await client.post(path + "?user_id=21", **args)).status_code)
            self.assertEqual(401, (await client.post(path, json={"user_id": 21})).status_code)
            for headers in (key, {**oauth, **key}, {**oauth, "Cookie": "a=b"}):
                self.assertEqual(403, (await client.post(path, headers=headers, json={"user_id": 21})).status_code)
            for value in (True, None, 0, -1, "x", 2**63, [21]):
                self.assertEqual(400, (await client.post(path, headers=oauth, json={"user_id": value})).status_code)
            for media, body in (("text/plain", b"user_id=21"), ("application/json", b'{"user_id":1,"user_id":2}'),
                                ("application/xml", b"<watcher>"), ("application/json", b" " * 8193),
                                ("application/x-www-form-urlencoded", b"user_id=21&user_id=22")):
                result = await client.post(path, headers={**oauth, "Content-Type": media}, content=body)
                self.assertEqual(400, result.status_code)
            self.assertEqual(400, (await client.post(path, headers={**oauth, "Content-Length": "99"},
                                                     json={"user_id": 21})).status_code)
            self.assertEqual([("Message", 1, 21)], self._watchers())

    async def test_authenticated_relation_endpoints_and_management_scope(self):
        oauth, key = self._issue_credentials()
        path = "/issues/1/relations.json"
        async with self._account_client("off", relation_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.assertEqual(200, (await client.get("/relations/2.xml", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get("/relations/1.xml", headers=oauth)).status_code)
            self.db.executescript("UPDATE roles SET permissions=permissions || '- :manage_issue_relations\n' WHERE id=9;")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            entries = (await client.get(path, headers=key)).json()["relations"]
            self.assertEqual({2, 3}, {r["id"] for r in entries})
            self.db.executescript("""
                UPDATE oauth_access_tokens SET scopes='view_issues manage_issue_relations';
                UPDATE issues SET assigned_to_id=22 WHERE id=2;
                DELETE FROM member_roles WHERE member_id=5;
            """)
            entries = (await client.get(path, headers=oauth)).json()["relations"]
            self.assertEqual({1, 3}, {r["id"] for r in entries})
            self.assertEqual(403, (await client.get("/relations/2.xml", headers=key)).status_code)
            self.db.executescript("UPDATE projects SET status=5 WHERE id=1; UPDATE users SET admin=1 WHERE id=21;")
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertEqual(200, (await client.head("/relations/2.xml", headers=key)).status_code)

    async def test_authenticated_version_cross_project_estimates_and_owner_fields(self):
        oauth, key = self._issue_credentials()
        self.db.executescript("""
            UPDATE roles SET time_entries_visibility='own' WHERE id=9;
            INSERT INTO custom_fields VALUES(22,2,'VersionCustomField','Restricted',0,0,0);
            INSERT INTO custom_fields_roles VALUES(22,9);
            INSERT INTO custom_values VALUES(10,'Version',10,22,'Private owner field');
        """)
        path = "/versions/9.json"
        async with self._account_client("off", version_mode="oauth+api-key") as client:
            self.assertNotIn("spent_hours", (await client.get(path, headers=oauth)).json()["version"])
            detail = (await client.get(path, headers=key)).json()["version"]
            self.assertEqual((22.5, 1.5), (detail["estimated_hours"], detail["spent_hours"]))
            shared = (await client.get("/projects/1/versions.json", headers=oauth)).json()["versions"][1]
            self.assertEqual("Private owner field", shared["custom_fields"][0]["value"])
            self.db.executescript("""
                UPDATE oauth_access_tokens SET scopes='view_issues view_time_entries';
                UPDATE issues SET assigned_to_id=22 WHERE id=2;
                DELETE FROM member_roles WHERE member_id=5;
            """)
            self.assertEqual(32.5, (await client.get(path, headers=oauth)).json()["version"]["estimated_hours"])
            shared = (await client.get("/projects/1/versions.json", headers=key)).json()["versions"][1]
            self.assertFalse(shared.get("custom_fields"))
            self.assertEqual(403, (await client.get("/versions/10.xml", headers=key)).status_code)
            self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
            self.assertEqual(52.5, (await client.get(path, headers=key)).json()["version"]["estimated_hours"])
            self.assertEqual(403, (await client.get("/versions/10.xml", headers=oauth)).status_code)
            self.db.executescript("DELETE FROM enabled_modules WHERE name='issue_tracking';")
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)

    def _relation_credentials(self):
        credentials = self._issue_credentials()
        self.db.executescript("""
            ALTER TABLE issues ADD COLUMN lock_version INTEGER NOT NULL DEFAULT 0;
            DELETE FROM issue_relations;
            UPDATE roles SET permissions=permissions || '- :manage_issue_relations\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='view_issues manage_issue_relations';
            INSERT INTO settings VALUES('notified_events','--- []\n');
            INSERT INTO issues(id,project_id,is_private,root_id) VALUES(7,1,0,7),(8,1,0,8),(9,1,0,9);
        """)
        return credentials

    async def test_relation_write_policy_and_endpoint_visibility(self):
        oauth, key = self._relation_credentials()
        path = "/issues/1/relations.json"
        data = {"relation": {"issue_to_id": 5}}
        async with self._account_client("off", relation_mode="oauth+api-key") as client:
            self.assertEqual(405, (await client.post(path, headers=oauth, json=data)).status_code)
        async with self._account_client("off", scheme="http", relation_write_mode="oauth") as client:
            self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)
        async with self._account_client("off", relation_write_mode="oauth") as client:
            self.assertEqual(401, (await client.post(path, json=data)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, json=data)).status_code)
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(405, (await client.delete(path, headers=oauth)).status_code)
            self.assertEqual(405, (await client.post("/relations/1.json", headers=oauth, json=data)).status_code)
            self.assertEqual(400, (await client.post(path + "?x=1", headers=oauth, json=data)).status_code)
            hidden = {"relation": {"issue_to_id": 2}}
            r = await client.post(path, headers=oauth, json=hidden)
            self.assertEqual(422, r.status_code)
            self.assertEqual(["Related issue cannot be blank"], r.json()["errors"])
            self.assertEqual(403, (await client.post("/issues/2/relations.json", headers=oauth, json=data)).status_code)
            self.assertEqual(404, (await client.post("/issues/42/relations.xml", headers=oauth, json=data)).status_code)
            r = await client.post(path, headers=oauth, json={"relation": {"issue_to_id": 3}})
            self.assertEqual(422, r.status_code)
            self.assertIn("same project", r.json()["errors"][0])
            for scopes in ("view_issues", "manage_issue_relations"):
                self.db.executescript(f"UPDATE oauth_access_tokens SET scopes='{scopes}';")
                self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)
            self.db.executescript("""
                UPDATE oauth_access_tokens SET scopes='view_issues manage_issue_relations';
                INSERT INTO settings VALUES('cross_project_issue_relations','1');
            """)
            r = await client.post(path, headers=oauth, data={"relation[issue_to_id]": " #3 "})
            self.assertEqual(201, r.status_code)
            url = "/relations/1.xml"
            self.db.executescript("DELETE FROM member_roles WHERE member_id=5;")
            self.assertEqual(403, (await client.delete(url, headers=oauth)).status_code)
            self.db.executescript("INSERT INTO member_roles VALUES(5,9,10,NULL); UPDATE projects SET status=5;")
            self.assertEqual(403, (await client.delete(url, headers=oauth)).status_code)
            self.db.executescript("UPDATE projects SET status=1 WHERE id=2;")
            self.assertEqual(204, (await client.delete(url, headers=oauth)).status_code)
            self.assertEqual(404, (await client.delete(url, headers=oauth)).status_code)
            self.db.executescript("INSERT INTO issue_relations VALUES(2,3,999,'relates',NULL);")
            self.assertEqual(403, (await client.delete("/relations/2.json", headers=oauth)).status_code)

    async def test_relation_direction_history_types_and_concurrency(self):
        oauth, key = self._relation_credentials()
        path = "/issues/5/relations.json"
        async with self._account_client("off", relation_write_mode="oauth+api-key") as client:
            types = [("relates", "relates"), ("blocks", "blocked"), ("duplicates", "duplicated"),
                     ("copied_to", "copied_from"), ("precedes", "follows")]
            for stored, reverse in types:
                data = {"relation": {"issue_to_id": 1, "relation_type": reverse, "delay": 2}}
                responses = await asyncio.gather(*(client.post(path, headers=key, json=data) for _ in range(3)))
                self.assertEqual([201, 422, 422], sorted(r.status_code for r in responses))
                r = next(r for r in responses if r.status_code == 201)
                entry = r.json()["relation"]
                self.assertEqual((1, 5, stored), (entry["issue_id"], entry["issue_to_id"], entry["relation_type"]))
                self.assertEqual(2 if stored == "precedes" else None, entry["delay"])
                self.assertEqual(f"https://redmine.example/relations/{entry['id']}", r.headers["location"])
                self.assertIn("no-store", r.headers["cache-control"])
                url = f"/relations/{entry['id']}.json"
                self.assertEqual(204, (await client.delete(url, headers=oauth)).status_code)
                details = self.db.execute("""
                    SELECT j.journalized_id,d.prop_key,d.old_value,d.value FROM journal_details d
                    JOIN journals j ON j.id=d.journal_id WHERE d.property='relation' ORDER BY d.id DESC LIMIT 4
                """).fetchall()
                self.assertEqual([(5, reverse, "1", None), (1, stored, "5", None),
                                  (5, reverse, None, "1"), (1, stored, None, "5")], details)
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])

    async def test_relation_schedule_inheritance_cycles_and_batches(self):
        oauth, key = self._relation_credentials()
        self.db.executescript("""
            UPDATE issues SET start_date='2026-12-17',due_date='2026-12-18';
            UPDATE issues SET lft=1,rgt=4 WHERE id=5;
            UPDATE issues SET root_id=5,parent_id=5,lft=2,rgt=3 WHERE id=7;
            INSERT INTO settings VALUES('non_working_week_days','---\n- ''6''\n- ''7''\n');
        """)
        async with self._account_client("off", relation_write_mode="oauth+api-key") as client:
            async def add(source, target, kind="precedes"):
                return await client.post(f"/issues/{source}/relations.json", headers=oauth,
                                         json={"relation": {"issue_to_id": target, "relation_type": kind}})
            self.assertEqual(422, (await add(5, 7, "relates")).status_code)
            self.assertEqual(201, (await add(5, 8)).status_code)
            self.assertEqual(422, (await add(8, 7)).status_code)
            self.assertEqual(201, (await add(1, 5)).status_code)
            dates = self.db.execute("""
                SELECT id,start_date,due_date,lock_version FROM issues WHERE id IN (5,7,8) ORDER BY id
            """).fetchall()
            self.assertEqual([(5, "2026-12-21", "2026-12-22", 1), (7, "2026-12-21", "2026-12-22", 1),
                              (8, "2026-12-23", "2026-12-24", 2)], dates)
            self.assertEqual(422, (await add(8, 1)).status_code)
            self.assertEqual(201, (await add(7, 9, "blocks")).status_code)
            self.assertEqual(201, (await add(9, 8, "blocks")).status_code)
            self.assertEqual(422, (await add(8, 7, "blocks")).status_code)
            self.assertEqual(422, (await add(1, "7,#9,unknown", "duplicates")).status_code)
            self.assertEqual([(7,), (9,)], self.db.execute(
                "SELECT issue_to_id FROM issue_relations WHERE relation_type='duplicates' ORDER BY id").fetchall())
            self.assertEqual(400, (await add(1, [5] * 101)).status_code)
            # A failed canonical insert must not reuse the preceding target's success or Location.
            r = await add(9, [5, 1], "duplicated")
            self.assertEqual(422, r.status_code)
            self.assertEqual(["has already been taken"], r.json()["errors"])
            self.assertNotIn("location", r.headers)
            self.assertTrue(self.db.execute(
                "SELECT 1 FROM issue_relations WHERE issue_from_id=5 AND issue_to_id=9").fetchone())

    def _relation_notifications(self):
        oauth, key, _ = self._update_credentials()
        self.db.executescript("""
            DELETE FROM issue_relations;
            DELETE FROM settings WHERE name='notified_events';
            UPDATE roles SET permissions=permissions || '- :manage_issue_relations\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='view_issues manage_issue_relations';
            UPDATE roles SET permissions=permissions || '- :use_webhooks\n' WHERE id=8;
            UPDATE webhooks SET user_id=23 WHERE id=3;
            UPDATE issues SET is_private=0,tracker_id=1,assigned_to_id=NULL,status_id=2;
            UPDATE issues SET due_date='2026-12-18' WHERE id=1;
        """)
        return oauth, key

    async def test_relation_callbacks_schedule_once_and_recheck_recipient(self):
        oauth, key = self._relation_notifications()
        self.db.executescript("""
            INSERT INTO groups_users VALUES(22,21);
            INSERT INTO watchers(watchable_type,watchable_id,user_id) VALUES('Issue',1,22);
        """)
        path = "/issues/5/relations.json"
        data = {"relation": {"issue_to_id": 1, "relation_type": "follows"}}
        async with self._account_client(relation_write_mode="oauth+api-key") as client:
            results = await asyncio.gather(*(client.post(path, headers=h, json=data) for h in (oauth, key)))
            self.assertEqual([201, 422], sorted(r.status_code for r in results))
        self.assertEqual([(1, 22), (5, 21)], self.db.execute(
            "SELECT watchable_id,user_id FROM watchers WHERE watchable_type='Issue' ORDER BY 1").fetchall())
        self.assertEqual([(1, 23), (5, 23)], self.db.execute(
            "SELECT issue_id,user_id FROM python_issue_updates ORDER BY issue_id").fetchall())
        [(payload,)] = self.db.execute("SELECT payload FROM python_webhook_deliveries")
        event = json.loads(payload)
        self.assertEqual("issue.updated", event["type"])
        self.assertEqual(5, event["data"]["issue"]["id"])
        self.assertEqual(["due_date", "start_date", "follows"],
                         [d["prop_key"] for d in event["data"]["journal"]["details"]])
        self.db.executescript("UPDATE roles SET permissions='--- []\n' WHERE id=8;")
        self.assertEqual((1, None), issue_mail.updates.claim(self.path))
        self.assertEqual((2, None), issue_mail.updates.claim(self.path))
        self.assertEqual("skipped", webhooks.deliver_next(self.path, None))

    async def test_relation_callbacks_recheck_only_the_remote_project(self):
        oauth, _ = self._relation_notifications()
        self.db.executescript("""
            INSERT INTO settings VALUES('cross_project_issue_relations','1');
            INSERT INTO enabled_modules(project_id,name) VALUES(2,'issue_tracking');
            UPDATE member_roles SET role_id=9 WHERE member_id=5;
            INSERT INTO member_roles VALUES(8,8,11,NULL);
            UPDATE issues SET due_date='2026-12-18' WHERE id=3;
        """)
        async with self._account_client(relation_write_mode="oauth") as client:
            data = {"relation": {"issue_to_id": 1, "relation_type": "precedes"}}
            result = await client.post("/issues/3/relations.json", headers=oauth, json=data)
            self.assertEqual(201, result.status_code)
        [(payload,)] = self.db.execute("SELECT payload FROM python_webhook_deliveries")
        details = json.loads(payload)["data"]["journal"]["details"]
        self.assertEqual("3", details[-1]["value"])
        self.db.executescript("DELETE FROM member_roles WHERE member_id=8;")
        self.assertEqual("skipped", webhooks.deliver_next(self.path, None))
        _, email = issue_mail.updates.claim(self.path)
        body = email.get_body(("plain",)).get_content()
        self.assertIn("start_date", body)
        self.assertNotIn("follows", body)

    async def test_relation_callbacks_partial_validation_and_deletion_without_date_changes(self):
        oauth, key = self._relation_notifications()
        self.db.executescript("DROP TABLE python_webhook_deliveries;")
        async with self._account_client(relation_write_mode="oauth+api-key") as client:
            data = {"relation": {"issue_to_id": [2, 5, "missing"], "relation_type": "blocked"}}
            response = await client.post("/issues/1/relations.json", headers=oauth, json=data)
            self.assertEqual(422, response.status_code)
            self.assertEqual([(1,), (2,), (5,)], self.db.execute(
                "SELECT issue_id FROM python_issue_updates ORDER BY issue_id").fetchall())
            self.assertEqual([("2",), ("5",)], self.db.execute(
                "SELECT value FROM journal_details WHERE journal_id>4 AND prop_key='blocked' ORDER BY id").fetchall())
            rid, = self.db.execute("SELECT id FROM issue_relations WHERE issue_from_id=2").fetchone()
            path = f"/relations/{rid}.xml"
            self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
            self.assertEqual(404, (await client.delete(path, headers=key)).status_code)
        self.assertEqual([(1, 2), (2, 2), (5, 1)], self.db.execute(
            "SELECT issue_id,count(*) FROM python_issue_updates GROUP BY issue_id ORDER BY issue_id").fetchall())
        self.assertFalse(self.db.execute("SELECT 1 FROM issues WHERE lock_version<>0").fetchone())

    async def test_relation_callbacks_roll_back_schedule_and_both_queues(self):
        oauth, key = self._relation_notifications()
        path = "/issues/1/relations.json"
        data = {"relation": {"issue_to_id": [2, 5], "relation_type": "precedes"}}
        self.db.executescript("""
            UPDATE issues SET start_date='2026-12-21' WHERE id=2;
            DROP TABLE python_webhook_deliveries;
        """)
        async with self._account_client(relation_write_mode="oauth+api-key") as client:
            self.assertEqual(503, (await client.post(path, headers=oauth, json=data)).status_code)
            self.assertEqual((None, 0), self.db.execute("SELECT due_date,lock_version FROM issues WHERE id=5").fetchone())
            for table in ("issue_relations", "journals WHERE id>4", "journal_details WHERE journal_id>4",
                          "watchers WHERE watchable_type='Issue'", "python_issue_updates"):
                self.assertIsNone(self.db.execute(f"SELECT 1 FROM {table}").fetchone(), table)
            webhooks.initialize(self.path)
            response = await client.post(path, headers=key, json=data)
            self.assertEqual(201, response.status_code)
            rid = response.json()["relation"]["id"]
            self.db.executescript("DROP TABLE python_issue_updates;")
            self.assertEqual(503, (await client.delete(f"/relations/{rid}.json", headers=oauth)).status_code)
            self.assertEqual((2,), self.db.execute("SELECT count(*) FROM issue_relations").fetchone())
            self.assertIsNone(self.db.execute(
                "SELECT 1 FROM journal_details WHERE journal_id>4 AND property='relation' AND old_value IS NOT NULL"
            ).fetchone())

    async def test_relation_schedule_and_history_rollback_on_callback_or_sql_failure(self):
        _, key = self._relation_credentials()
        self.db.executescript("""
            UPDATE issues SET due_date='2026-12-18' WHERE id=1;
            DELETE FROM settings WHERE name='notified_events';
        """)
        path = "/issues/1/relations.xml"
        xml = b"<relation><issue_to_id>5</issue_to_id><relation_type>precedes</relation_type></relation>"
        headers = {**key, "Content-Type": "application/xml"}
        async with self._account_client("off", relation_write_mode="oauth+api-key") as client:
            for setup in ("", "INSERT INTO settings VALUES('notified_events','--- []\n'),('webhooks_enabled','1');",
                          """DELETE FROM settings WHERE name='webhooks_enabled';
                             CREATE TRIGGER fail_add AFTER INSERT ON issue_relations BEGIN DELETE FROM users; END;"""):
                self.db.executescript(setup)
                self.assertEqual(503, (await client.post(path, headers=headers, content=xml)).status_code)
                self.assertEqual((None, 0), self.db.execute("SELECT start_date,lock_version FROM issues WHERE id=5").fetchone())
                self.assertFalse(self.db.execute("SELECT 1 FROM issue_relations").fetchone())
                self.assertEqual(4, self.db.execute("SELECT count(*) FROM journals").fetchone()[0])
                self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("DROP TRIGGER fail_add;")
            r = await client.post(path, headers=headers, content=xml)
            self.assertEqual(201, r.status_code)
            self.assertIn(b"<delay>0</delay>", r.content)

    def _version_credentials(self):
        credentials = self._issue_credentials()
        self._field_schema()
        self.db.executescript("""
            ALTER TABLE issues ADD COLUMN lock_version INTEGER NOT NULL DEFAULT 0;
            UPDATE roles SET permissions='---\n- :manage_versions\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='manage_versions';
        """)
        return credentials

    def _wiki_credentials(self):
        credentials = self._update_credentials()
        self.db.executescript(WIKI_CONTENT + """
            ALTER TABLE wiki_pages ADD COLUMN protected INTEGER DEFAULT 0;
            ALTER TABLE wiki_redirects ADD COLUMN created_on TEXT;
            ALTER TABLE wiki_contents RENAME TO old_contents;
            CREATE TABLE wiki_contents(id INTEGER PRIMARY KEY AUTOINCREMENT,page_id INTEGER,author_id INTEGER,
                                       text TEXT,comments TEXT,version INTEGER,updated_on TEXT);
            INSERT INTO wiki_contents SELECT id,page_id,author_id,text,comments,version,updated_on FROM old_contents;
            DROP TABLE old_contents;
            UPDATE roles SET permissions=permissions || '- :edit_wiki_pages\n- :rename_wiki_pages\n- :delete_wiki_pages\n'
                || '- :manage_wiki\n- :delete_wiki_pages_attachments\n' WHERE id=9;
            UPDATE roles SET permissions=permissions || '- :view_wiki_pages\n- :view_wiki_edits\n' WHERE id IN (8,9);
            UPDATE oauth_access_tokens SET scopes='edit_wiki_pages view_wiki_pages view_wiki_edits';
            UPDATE settings SET value='---\n- wiki_content_added\n- wiki_content_updated\n' WHERE name='notified_events';
            INSERT INTO settings VALUES('wiki_compression','gzip');
            UPDATE webhooks SET events='---\n- wiki_page.created\n- wiki_page.updated\n- wiki_page.deleted\n' WHERE id=3;
        """)
        wiki_mail.initialize(self.path)
        return credentials

    def _editor_client(self, **options):
        return self._account_client(wiki_mode="oauth+api-key", wiki_write_mode="oauth+api-key", **options)

    async def test_wiki_editor_permissions_aliases_and_protected_pages(self):
        oauth, key, _ = self._wiki_credentials()
        root = "/projects/1/wiki/"
        async with self._account_client(wiki_mode="oauth+api-key") as client:
            self.assertEqual(404, (await client.get(root + "abc/edit", headers=key)).status_code)
            self.assertNotIn(">Edit</a>", (await client.get(root + "abc", headers=key)).text)
        async with self._account_client(wiki_mode="oauth+api-key", wiki_write_mode="oauth") as client:
            self.assertEqual(403, (await client.get(root + "abc/edit", headers=key)).status_code)
        async with self._editor_client() as client:
            self.assertEqual(401, (await client.get(root + "abc/edit")).status_code)
            self.assertEqual(405, (await client.get(root + "abc/preview", headers=key)).status_code)
            self.assertEqual(405, (await client.delete(root + "abc/edit", headers=key)).status_code)
            self.assertEqual(403, (await client.get(root + "Sidebar/edit", headers=key)).status_code)
            self.assertEqual(404, (await client.get(root + "Old/edit", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes=scopes || ' view_project';")
            alias = await client.get(root + "Old/edit", headers=oauth)
            self.assertEqual(302, alias.status_code)
            self.assertEqual("https://redmine.example/projects/cookbook/wiki/abc/edit", alias.headers["location"])
            self.assertEqual(404, (await client.post(root + "Old/preview", headers=key, json={"text": "x"})).status_code)
            self.db.executescript("UPDATE wiki_pages SET protected=1 WHERE id=2;")
            self.assertEqual(403, (await client.get(root + "abc/edit", headers=key)).status_code)
            self.assertEqual(403, (await client.post(root + "abc/preview", headers=key, json={"text": "x"})).status_code)
            self.db.executescript("UPDATE roles SET permissions=permissions || '- :protect_wiki_pages\n' WHERE id=9;")
            self.assertEqual(200, (await client.get(root + "abc/edit", headers=key)).status_code)
            self.assertEqual(403, (await client.get(root + "abc/edit", headers=oauth)).status_code)
            self.db.executescript("UPDATE wiki_pages SET protected=0;")
            for scope in ("view_wiki_pages", "edit_wiki_pages"):
                self.db.executescript(f"UPDATE oauth_access_tokens SET scopes='{scope}';")
                self.assertEqual(403, (await client.get(root + "abc/edit", headers=oauth)).status_code)
                self.assertEqual(403, (await client.get(root + "new", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='edit_wiki_pages view_wiki_pages';")
            self.assertEqual(403, (await client.get(root + "abc/edit?version=2", headers=oauth)).status_code)
            self.db.executescript("UPDATE projects SET status=5 WHERE id=1;")
            self.assertEqual(403, (await client.get(root + "abc/edit.json", headers=key)).status_code)

    async def test_wiki_editor_create_and_recover_historical_text_with_current_lock(self):
        oauth, key, _ = self._wiki_credentials()
        root = "/projects/1/wiki/"
        async with self._editor_client() as client:
            form = await client.get(root + "new?parent=abc", headers=key)
            self.assertIn('name="parent" value="abc"', form.text)
            duplicate = await client.post(root + "new", headers=key, data={"title": "abc"})
            self.assertEqual(422, duplicate.status_code)
            self.assertIn('role="alert"', duplicate.text)
            self.assertIn('value="abc"', duplicate.text)
            invalid = await client.post(root + "new", headers=key, data={"title": "???"})
            self.assertEqual(422, invalid.status_code)
            new = await client.post(root + "new", headers=key, data={"title": "new guide", "parent": "abc"})
            self.assertEqual(302, new.status_code)
            self.assertEqual("/projects/cookbook/wiki/New_guide/edit?parent=abc", new.headers["location"])
            draft = (await client.get(new.headers["location"].replace("/edit?", "/edit.json?"),
                                      headers=key)).json()["wiki_edit"]
            self.assertEqual(("# New guide", 0, 0, 2), tuple(draft[k] for k in ("text", "page_id", "version", "parent_id")))
            self.assertIsNone(self.db.execute("SELECT 1 FROM wiki_pages WHERE title='New_guide'").fetchone())
            create = {"wiki_page": {"page_id": 0, "version": 0, "text": "日本語" * 1200, "parent_id": 2}}
            self.assertEqual(400, (await client.post(root + "%20/edit", headers=key, json=create)).status_code)
            self.assertEqual(422, (await client.post(root + "new", headers=key, data={"title": "Old"})).status_code)
            invalid = {"wiki_page": dict(create["wiki_page"], version=False)}
            self.assertEqual(400, (await client.post(root + "New_guide/edit", headers=key, json=invalid)).status_code)
            self.assertEqual(201, (await client.post(root + "New_guide/edit", headers=key, json=create)).status_code)
            self.assertEqual(409, (await client.post(root + "New_guide/edit", headers=key, json=create)).status_code)
            self.assertEqual(400, (await client.put(root + "New_guide.json", headers=key, json=create)).status_code)
            edit = root + "abc/edit"
            history = (await client.get(edit + ".json?version=2", headers=oauth)).json()["wiki_edit"]
            self.assertEqual(("Previous", 2, 3, ""), tuple(history[k] for k in ("text", "source_version", "version", "comments")))
            self.assertNotIn("parents", history)
            self.assertEqual(404, (await client.get(edit + "?version=44", headers=key)).status_code)
            current = (await client.get(edit + ".json", headers=key)).json()["wiki_edit"]
            self.assertEqual([1], [option["id"] for option in current["parents"]])
            restore = {"wiki_page": {k: history[k] for k in ("text", "page_id", "version")}}
            move = {"wiki_page": dict(restore["wiki_page"], parent_id="")}
            self.assertEqual(403, (await client.post(edit, headers=oauth, json=move)).status_code)
            self.assertEqual(204, (await client.post(edit, headers=oauth, json=restore)).status_code)
            self.assertEqual(409, (await client.post(edit, headers=oauth, json=restore)).status_code)
            self.assertEqual(("Previous", 4), self.db.execute("SELECT text,version FROM wiki_contents WHERE page_id=2").fetchone())
            restore["wiki_page"]["version"] = 4
            self.assertEqual(409, (await client.post(root + "Old/edit", headers=key, json=restore)).status_code)
            self.assertEqual(409, (await client.post(root + "Lost/edit", headers=key, json=restore)).status_code)

    async def test_wiki_editor_section_links_locks_and_preserved_draft(self):
        oauth, key, _ = self._wiki_credentials()
        path = "/projects/1/wiki/abc"
        section = "## Part\n\n</textarea><script>test</script>"
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", ("# Title\n\n" + section,))
        async with self._editor_client() as client:
            view = await client.get(path, headers=key)
            self.assertIn('href="/projects/cookbook/wiki/abc/edit?section=2"', view.text)
            self.assertNotIn("edit?section=1", view.text)
            old = await client.get(path + "/2", headers=key)
            self.assertIn("edit?version=2", old.text)
            self.assertNotIn("edit?section=", old.text)
            form = await client.get(path + "/edit?section=2", headers=oauth)
            self.assertIn("&lt;/textarea&gt;&lt;script&gt;", form.text)
            self.assertIn("script-src 'nonce-", form.headers["content-security-policy"])
            self.assertEqual("private, no-store", form.headers["cache-control"])
            self.assertNotIn(oauth["Authorization"], form.text)
            self.assertEqual(404, (await client.get(path + "/edit?section=3", headers=key)).status_code)
            draft = (await client.get(path + "/edit.json?section=2", headers=oauth)).json()["wiki_edit"]
            self.assertEqual((section, section_hash(section)), (draft["text"], draft["section_hash"]))
            request = {"wiki_page": {"text": "## Saved", "page_id": 2, "version": 3}, "section": 2}
            self.assertEqual(400, (await client.post(path + "/edit", headers=key, json=request)).status_code)
            request["section_hash"] = draft["section_hash"]
            with self.db:
                self.db.execute("UPDATE wiki_contents SET text=?,version=4 WHERE page_id=2", ("# Other\n\n" + section,))
            self.assertEqual(204, (await client.post(path + "/edit", headers=oauth, json=request)).status_code)
            self.assertEqual(409, (await client.post(path + "/edit", headers=key, json=request)).status_code)
            self.assertEqual(("# Other\n\n## Saved", 5), self.db.execute(
                "SELECT text,version FROM wiki_contents WHERE page_id=2").fetchone())

    async def test_wiki_editor_preview_markup_and_staged_image_ownership(self):
        oauth, key, root = self._wiki_credentials()
        path = "/projects/1/wiki/abc/preview"
        with self.db:
            self.db.execute("UPDATE attachments SET filename='logo.png' WHERE id=3")
        async with self._editor_client(attachment_write_mode="oauth+api-key", download_mode="oauth+api-key",
                                       files=root) as client:
            upload = await self._binary(client, key, b"disposable", "draft.png")
            attrs = {"text": "**Demo** ![existing](logo.png) ![new](draft.png) ![remote](https://example.org/x.png)",
                     "uploads": [{"token": upload["token"]}]}
            remove = {"wiki_page": {"page_id": 2, "version": 3, "text": "Test", "deleted_attachment_ids": [3]}}
            self.assertEqual(403, (await client.post("/projects/1/wiki/abc/edit", headers=oauth, json=remove)).status_code)
            preview = await client.post(path, headers=oauth, json={"wiki_page": attrs})
            self.assertEqual(200, preview.status_code)
            self.assertIn("<strong>Demo</strong>", preview.text)
            self.assertIn('src="/attachments/download/3/logo.png"', preview.text)
            self.assertIn(f'src="/attachments/download/{upload["id"]}"', preview.text)
            self.assertNotIn("example.org", preview.text)
            self.assertNotIn(upload["token"], preview.text)
            self.assertEqual((None, None), self.db.execute(
                "SELECT container_type,container_id FROM attachments WHERE id=?", (upload["id"],)).fetchone())
            with self.db:
                self.db.execute("UPDATE attachments SET author_id=23 WHERE id=?", (upload["id"],))
            self.assertEqual(400, (await client.post(path, headers=key, json={"wiki_page": attrs})).status_code)
            for text in (" ", "[reference]: /local"):
                empty = await client.patch(path, headers=key, json={"text": text})
                self.assertEqual(200, empty.status_code)
                self.assertIn("empty-preview", empty.text)
            self.db.executescript("INSERT INTO settings VALUES('text_formatting','textile');")
            new = await client.put("/projects/1/wiki/Draft/preview", headers=key, data={"content[text]": "h1. New title"})
            self.assertIn('<h1 id="New-title">New title<a class="wiki-anchor" href="#New-title" aria-label="Link to New title"></a></h1>', new.text)
            self.assertEqual(400, (await client.post(path, headers=key, json={"text": "x" * 49153})).status_code)
            self.assertEqual(400, (await client.post(path, headers=key, json={"text": "x", "content": {"text": "y"}})).status_code)
            self.assertEqual(2, self.db.execute("SELECT count(*) FROM wiki_content_versions WHERE page_id=2").fetchone()[0])
            self.assertIsNone(self.db.execute("SELECT 1 FROM wiki_pages WHERE title='Draft'").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_webhook_deliveries").fetchone())

    async def test_wiki_inline_images_use_current_page_files_for_historical_content(self):
        oauth, key, files = self._wiki_credentials()
        self.db.executescript("""
            UPDATE attachments SET filename='Map @2x.PNG',description='A "map" & <legend>' WHERE id=3;
            INSERT INTO attachments(id,container_type,container_id,filename,filesize,created_on) VALUES
            (24,'WikiPage',2,'MAP @2x.png',10,'2024-12-31'),(25,'WikiPage',2,'map @2x.png',10,'2025-01-01'),
            (26,'WikiPage',3,'map @2x.png',10,'2025-01-02'),(27,'WikiPage',2,'notes.txt',3,'2025-01-01');
            UPDATE wiki_contents SET text='![Explicit](Map+@2x.PNG "Caption") ![Missing](other.png)' WHERE page_id=2;
            UPDATE wiki_content_versions SET data='![](MAP%20@2x.png)' WHERE page_id=2 AND version=2;
        """)
        path = "/projects/1/wiki/abc"
        async with self._account_client(wiki_mode="oauth+api-key", download_mode="oauth") as client:
            unbound = await client.get(path, headers=oauth)
            self.assertNotIn("/attachments/download/", unbound.text)
            self.assertNotIn("allow-downloads", unbound.headers["content-security-policy"])
        async with self._account_client(wiki_mode="oauth+api-key", download_mode="oauth", files=files) as client:
            disabled = await client.get(path, headers=key)
            self.assertNotIn("allow-downloads", disabled.headers["content-security-policy"])
            self.assertNotIn("/attachments/download/", disabled.text)
            self.assertNotIn("<img", disabled.text)
            self.assertIn("Explicit Missing", disabled.text)
            view = await client.get(path, headers=oauth)
            self.assertEqual(200, view.status_code)
            self.assertIn('src="/attachments/download/25/map%20@2x.png" alt="Explicit"', view.text)
            self.assertIn('title="Caption"', view.text)
            self.assertIn('srcset="/attachments/download/25/map%20@2x.png 2x"', view.text)
            self.assertIn('loading="lazy"', view.text)
            self.assertIn("Attachments (4)", view.text)
            self.assertIn('download href="/attachments/download/27/notes.txt"', view.text)
            self.assertNotIn("download/26", view.text)
            self.assertIn("sandbox allow-downloads; img-src 'self'", view.headers["content-security-policy"])
            self.assertNotIn("script-src", view.headers["content-security-policy"])
            self.db.executescript("DELETE FROM attachments WHERE id=25;")
            for suffix in ("/2", "?version=2"):
                old = await client.get(path + suffix, headers=oauth)
                self.assertIn('src="/attachments/download/3/Map%20@2x.PNG"', old.text)
                for field in ("alt", "title"):
                    self.assertIn(f'{field}="A map &amp; &lt;legend&gt;"', old.text)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_wiki_pages';")
            self.assertEqual(403, (await client.get(path + "/2", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project';")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(403, (await client.get("/attachments/download/3/Map%20@2x.PNG", headers=oauth)).status_code)

    async def test_wiki_inline_preview_honors_removals_and_staged_names(self):
        _, key, files = self._wiki_credentials()
        self.db.executescript("""
            UPDATE attachments SET filename='図.bmp',description='First' WHERE id=3;
            INSERT INTO settings VALUES('text_formatting','textile');
        """)
        path = "/projects/1/wiki/abc/preview"
        async with self._editor_client(files=files, download_mode="oauth+api-key",
                                       attachment_write_mode="oauth+api-key") as client:
            text = "!図.BMP! !data:image/png;base64,ABC! !http://example.org/image.jpg! !../image.jpg!"
            initial = await client.post(path, headers=key, json={"text": text})
            self.assertIn('src="/attachments/download/3/%E5%9B%B3.bmp" alt="First"', initial.text)
            self.assertEqual(1, initial.text.count("<img"))
            upload = await self._binary(client, key, b"placeholder", "tmp.png")
            attrs = {"text": text, "uploads": [{"token": upload["token"], "filename": "図.bmp", "description": "New"}]}
            preview = await client.post(path, headers=key, json={"wiki_page": attrs})
            self.assertIn(f'src="/attachments/download/{upload["id"]}" alt="New"', preview.text)
            self.assertNotIn(upload["token"], preview.text)
            attrs.pop("uploads")
            attrs["deleted_attachment_ids"] = ["3"]
            self.assertNotIn("<img", (await client.post(path, headers=key, json={"wiki_page": attrs})).text)
            self.assertEqual(2, self.db.execute("SELECT container_id FROM attachments WHERE id=3").fetchone()[0])
            self.assertIsNone(self.db.execute("SELECT container_id FROM attachments WHERE id=?", (upload["id"],)).fetchone()[0])

    async def test_wiki_thumbnail_options_and_latest_page_attachment_across_views(self):
        oauth, key = self._wiki_export_credentials()
        files = self.path.parent / "files"
        path = "/projects/1/wiki/abc"
        source = ('{{thumbnail("Map, one.png")}}\n\n{{THUMBNAIL("Map, one.png", size=51, title="See, <here>")}}\n\n'
                  '{{thumbnail("Map, one.png", size=0)}}\n\n!{{thumbnail(missing.png)}}\n\n'
                  '~~~\n{{thumbnail(missing.png)}}\n~~~\n\n{{thumbnail}}\n\n{{thumbnail(<Lost>.png)}}\n\n'
                  '{{thumbnail(bad.png, size=-2)}}\n\n{{thumbnail(bad.png)\nblock\n}}')
        self.db.executescript("""
            INSERT INTO attachments(id,container_type,container_id,filename,filesize,created_on,description) VALUES
                (24,'WikiPage',2,'map, one.png',10,'2025-01-01','Older'),
                (25,'WikiPage',2,'MAP, one.PNG',10,'2025-01-01','A "map" & notes'),
                (26,'WikiPage',3,'map, one.png',10,'2025-01-02','Other');
        """)
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
            self.db.execute("UPDATE wiki_content_versions SET data=? WHERE version=2", (source,))
        async with self._editor_client(files=files, thumbnails="images", download_mode="oauth") as client:
            for suffix in ("", "/2"):
                view = await client.get(path + suffix, headers=oauth)
                self.assertEqual(200, view.status_code)
                self.assertEqual(3, view.text.count('class="thumbnail" href="/attachments/25"'))
                self.assertEqual(2, view.text.count('src="/attachments/thumbnail/25/200"'))
                self.assertIn('src="/attachments/thumbnail/25/51" alt="MAP, one.PNG"', view.text)
                self.assertIn('title="MAP, one.PNG (A &quot;map&quot; &amp; notes)"', view.text)
                self.assertIn('title="See, &lt;here&gt;"', view.text)
                self.assertNotIn("/attachments/thumbnail/26", view.text)
                self.assertEqual(2, view.text.count("{{thumbnail(missing.png)}}"))
                self.assertIn("Filename required", view.text)
                self.assertIn("Invalid size parameter", view.text)
                self.assertIn("Attachment &lt;Lost&gt;.png not found", view.text)
                self.assertIn("This macro does not accept a block of text", view.text)
            restricted = await client.get(path, headers=key)
            self.assertNotIn("/attachments/", restricted.text)
            self.assertEqual(403, (await client.get("/attachments/thumbnail/25/51", headers=key)).status_code)
            self.assertEqual(source, (await client.get(path + ".txt", headers=oauth)).text)
        async with self._editor_client(files=files, download_mode="oauth") as client:
            self.assertNotIn("/attachments/thumbnail/", (await client.get(path, headers=oauth)).text)
            self.assertEqual(404, (await client.get("/attachments/thumbnail/25/51", headers=oauth)).status_code)

    async def test_wiki_thumbnail_staged_then_bound_and_offline_exports(self):
        from PIL import Image

        oauth, key = self._wiki_export_credentials()
        files = self.path.parent / "files"
        root = "/projects/1/wiki/"
        png = (Path(__file__).resolve().parents[1] / "test/fixtures/files/2010/11/101123161450_testfile_1.png").read_bytes()
        async with self._editor_client(files=files, thumbnails="images", download_mode="oauth+api-key",
                                       attachment_write_mode="oauth+api-key") as client:
            item = await self._binary(client, key, png, "source.png")
            aid = item["id"]
            source = "{{thumbnail(chart.png, size=101)}}"
            draft = {"text": source, "uploads": [{"token": item["token"], "filename": "Chart.PNG", "description": "Draft"}]}
            preview = await client.post(root + "abc/preview", headers=key, json={"wiki_page": draft})
            url = f"/attachments/thumbnail/{aid}/101"
            self.assertIn(f'src="{url}" alt="Chart.PNG"', preview.text)
            self.assertIn('title="Chart.PNG (Draft)"', preview.text)
            self.assertNotIn(item["token"], preview.text)
            self.assertEqual(401, (await client.get(url)).status_code)
            self.assertEqual(405, (await client.post(url, headers=key)).status_code)
            self.assertEqual(400, (await client.get(url + "?size=100", headers=key)).status_code)
            self.assertEqual(404, (await client.get(url.replace("/101", "/abc"), headers=key)).status_code)
            default = await client.get(f"/attachments/thumbnail/{aid}", headers=key)
            with Image.open(io.BytesIO(default.content)) as image:
                self.assertEqual(100, image.width)
            thumbnail = await client.get(url, headers=oauth)
            self.assertEqual(200, thumbnail.status_code)
            self.assertEqual("image/png", thumbnail.headers["content-type"])
            self.assertEqual("private, no-store", thumbnail.headers["cache-control"])
            with Image.open(io.BytesIO(thumbnail.content)) as image:
                self.assertEqual((150, 100), image.size)
            head = await client.head(url, headers=key)
            self.assertEqual(b"", head.content)
            self.assertEqual(str(len(thumbnail.content)), head.headers["content-length"])
            conditional = {**key, "If-None-Match": thumbnail.headers["etag"]}
            self.assertEqual(304, (await client.get(url, headers=conditional)).status_code)
            with self.db:
                self.db.execute("UPDATE attachments SET author_id=22 WHERE id=?", (aid,))
            self.assertEqual(403, (await client.get(url, headers=conditional)).status_code)
            self.assertEqual(403, (await client.get(f"/attachments/{aid}", headers=oauth)).status_code)
            with self.db:
                self.db.execute("UPDATE attachments SET container_type='WikiPage',container_id=1,filename='Chart.PNG' WHERE id=?",
                                (aid,))
                self.db.execute("UPDATE wiki_pages SET title='Guide' WHERE id=1")
                self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=1", (source,))
                self.db.execute("UPDATE wiki_contents SET text='{{collapse\n{{include(Guide)}}\n}}' WHERE page_id=2")
                self.db.execute("INSERT INTO settings VALUES('thumbnails_size','75')")
            detail = await client.get(f"/attachments/{aid}", headers=key)
            self.assertEqual(200, detail.status_code)
            self.assertIn("<h1>Chart.PNG</h1>", detail.text)
            self.assertIn(f'<a download href="/attachments/download/{aid}"', detail.text)
            self.assertIn("sandbox allow-downloads", detail.headers["content-security-policy"])
            base = f"/attachments/thumbnail/{aid}"
            for suffix, width in (("", 75), ("/0", 75), ("/49", 50), ("/51", 100), ("/999", 300)):
                response = await client.get(base + suffix, headers=oauth)
                with Image.open(io.BytesIO(response.content)) as image:
                    self.assertEqual(width, image.width)
            view = await client.get(root + "abc", headers=oauth)
            self.assertIn(f'src="{url}"', view.text)
            removed = {"text": source, "deleted_attachment_ids": [str(aid)]}
            hidden = await client.post(root + "Guide/preview", headers=key, json={"wiki_page": removed})
            self.assertEqual(200, hidden.status_code)
            self.assertIn("Attachment chart.png not found", hidden.text)
            for suffix, count in (("abc.html", 1), ("export.html", 2)):
                export = await client.get(root + suffix, headers=key)
                self.assertEqual(200, export.status_code)
                self.assertEqual(count, export.text.count("data:image/png;base64," + base64.b64encode(thumbnail.content).decode()))
                self.assertIn(f'href="https://redmine.example/attachments/{aid}"', export.text)
                self.assertNotIn("/attachments/thumbnail/", export.text)
            self.assertEqual(200, (await client.get(root + "abc.pdf", headers=oauth)).status_code)
            self.assertEqual(0, self.db.execute("SELECT downloads FROM attachments WHERE id=?", (aid,)).fetchone()[0])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project';")
            self.assertEqual(403, (await client.get(url, headers=oauth)).status_code)
            disk = self._disk_file(files, aid)
            disk.write_bytes(b"x" * len(png))
            self.assertEqual(503, (await client.get(url, headers=conditional)).status_code)
            self.assertEqual(503, (await client.get(root + "abc.html", headers=key)).status_code)
            disk.unlink()
            self.assertEqual(404, (await client.get(url, headers=key)).status_code)

    async def test_wiki_thumbnail_rejects_invalid_images_and_preserves_orientation(self):
        from PIL import Image

        _, key, files = self._wiki_credentials()
        async with self._editor_client(files=files, thumbnails="images", download_mode="oauth+api-key",
                                       attachment_write_mode="oauth+api-key") as client:
            for raw, filename in ((b"not an image", "bogus.png"), (b"plain", "readme.txt"), (b"%PDF-test", "file.pdf")):
                item = await self._binary(client, key, raw, filename)
                response = await client.get(f'/attachments/thumbnail/{item["id"]}', headers=key)
                self.assertEqual(404, response.status_code)
            raw = io.BytesIO()
            exif = Image.Exif()
            exif[274] = 6
            Image.new("RGB", (1600, 800), "green").save(raw, "JPEG", exif=exif)
            item = await self._binary(client, key, raw.getvalue(), "rotate.jpg")
            response = await client.get(f'/attachments/thumbnail/{item["id"]}/901', headers=key)
            self.assertIn('filename="rotate.png"', response.headers["content-disposition"])
            huge = await client.get(f'/attachments/thumbnail/{item["id"]}/' + "9" * 24, headers=key)
            self.assertEqual(response.content, huge.content)
            with Image.open(io.BytesIO(response.content)) as image:
                self.assertEqual((400, 800), image.size)
                self.assertFalse(image.getexif())

    @unittest.skipUnless(Path("/usr/bin/pdftoppm").is_file(), "Poppler is required for PDF thumbnails")
    async def test_wiki_thumbnail_pdf_mode_uses_only_the_first_page(self):
        from PIL import Image

        _, key = self._wiki_export_credentials()
        files = self.path.parent / "files"
        raw = io.BytesIO()
        Image.new("RGB", (300, 150), "green").save(raw, "PDF", save_all=True,
                                                   append_images=[Image.new("RGB", (150, 300), "red")])
        async with self._editor_client(files=files, thumbnails="images_and_pdf", download_mode="oauth+api-key",
                                       attachment_write_mode="oauth+api-key") as client:
            for filename in ("notes.pdf", "diagram.ai"):
                item = await self._binary(client, key, raw.getvalue(), filename)
                response = await client.get(f'/attachments/thumbnail/{item["id"]}/100', headers=key)
                self.assertEqual(200, response.status_code)
                with Image.open(io.BytesIO(response.content)) as image:
                    self.assertEqual((100, 50), image.size)
            with self.db:
                self.db.execute("UPDATE attachments SET container_type='WikiPage',container_id=2 WHERE id=?", (item["id"],))
                self.db.execute("UPDATE wiki_contents SET text='{{thumbnail(diagram.ai)}}\n\n![File](diagram.ai)' WHERE page_id=2")
            export = await client.get("/projects/1/wiki/abc.html", headers=key)
            self.assertEqual(1, export.text.count("data:image/png;base64,"))
            self.assertNotIn("data:application/pdf", export.text)
            self.assertIn("<p>File</p>", export.text)

    async def test_wiki_inline_export_embeds_only_verified_local_raster_data(self):
        oauth, key = self._wiki_export_credentials()
        files = self.path.parent / "files"
        root = "/projects/1/wiki/"
        png = (Path(__file__).resolve().parents[1] / "test/fixtures/files/2010/11/101123161450_testfile_1.png").read_bytes()
        source = "![Diagram](chart.png) ![External](https://example.org/image.png) ![Unknown](odd.png)"
        async with self._editor_client(files=files, download_mode="oauth+api-key",
                                       attachment_write_mode="oauth+api-key") as client:
            upload = await self._binary(client, key, png, "chart.png")
            invalid = await self._binary(client, key, b"not a raster image", "odd.png")
            with self.db:
                self.db.executemany("UPDATE attachments SET container_type='WikiPage',container_id=2 WHERE id=?",
                                    [(upload["id"],), (invalid["id"],)])
                self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id IN (1,2)", (source,))
                self.db.execute("UPDATE wiki_content_versions SET data=? WHERE page_id=2 AND version=2", (source,))
            url = f'/attachments/download/{upload["id"]}/chart.png'
            self.assertEqual(png, (await client.get(url, headers=oauth)).content)
            for suffix in ("abc.html", "abc/2.html", "export.html"):
                export = await client.get(root + suffix, headers=key)
                self.assertEqual(200, export.status_code)
                self.assertIn("img-src data:", export.headers["content-security-policy"])
                self.assertNotIn("allow-downloads", export.headers["content-security-policy"])
                self.assertEqual(1, export.text.count("<img"))
                self.assertIn('src="data:image/png;base64,' + base64.b64encode(png).decode() + '"', export.text)
                self.assertNotIn("example.org", export.text)
                self.assertNotIn("/attachments/download", export.text)
                self.assertIn("External Unknown", export.text)
            pdf = await client.get(root + "abc.pdf", headers=oauth)
            self.assertTrue(pdf.content.startswith(b"%PDF-"))
            self.assertEqual(source, (await client.get(root + "abc.txt", headers=key)).text)
            disk = self._disk_file(files, upload["id"])
            disk.write_bytes(b"x" * len(png))
            self.assertEqual(503, (await client.get(root + "abc.html", headers=key)).status_code)
            disk.unlink()
            missing = await client.get(root + "abc.html", headers=key)
            self.assertNotIn("<img", missing.text)
            self.assertIn("Diagram External Unknown", missing.text)
            with self.db:
                self.db.execute("UPDATE attachments SET filesize=? WHERE id=?", (4 * 1024 * 1024 + 1, upload["id"]))
            self.assertEqual(503, (await client.get(root + "abc.html", headers=key)).status_code)

    def _wiki_export_credentials(self):
        oauth, key, _ = self._wiki_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :export_wiki_pages\n' WHERE id IN (8,9);
            UPDATE oauth_access_tokens SET scopes=scopes || ' export_wiki_pages';
            UPDATE user_preferences SET time_zone='Tokyo' WHERE user_id=21;
            UPDATE wiki_contents SET text='Private' WHERE page_id=3;
            UPDATE wiki_contents SET text='Guide', updated_on='2025-01-01 18:01:03' WHERE page_id=1;
        """)
        return oauth, key

    async def test_wiki_views_require_auth_and_distinguish_export_and_history_permissions(self):
        oauth, key, _ = self._wiki_credentials()
        root = "/projects/1/wiki/"
        async with self._account_client() as client:
            self.assertEqual(404, (await client.get(root + "date_index", headers=key)).status_code)
        async with self._account_client(wiki_mode="oauth+api-key", wiki_action_mode="oauth+api-key") as client:
            for suffix in ("index", "date_index", "abc", "export.zip", "abc.txt"):
                self.assertEqual(401, (await client.get(root + suffix)).status_code)
                self.assertEqual(405, (await client.delete(root + suffix, headers=key)).status_code)
            date_index = await client.get(root + "date_index", headers=oauth)
            self.assertEqual(200, date_index.status_code)
            self.assertNotIn("export.zip", date_index.text)
            for suffix in ("export", "export.zip", "export.pdf", "abc.txt", "abc/2.html"):
                self.assertEqual(403, (await client.get(root + suffix, headers=key)).status_code, suffix)
            self.db.executescript("UPDATE roles SET permissions=permissions || '- :export_wiki_pages\n' WHERE id=9;")
            self.assertEqual(403, (await client.get(root + "abc.txt", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_wiki_pages export_wiki_pages';")
            self.assertEqual(200, (await client.get(root + "abc.txt", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get(root + "abc/2.txt", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get(root + "abc.txt?version=2", headers=oauth)).status_code)
            self.assertEqual(404, (await client.get(root + "abc.zip", headers=key)).status_code)
            self.assertEqual(400, (await client.get(root + "export.zip?version=2", headers=key)).status_code)
            self.assertEqual(400, (await client.get(root + "abc/3.txt?version=2", headers=key)).status_code)
            self.db.executescript("DELETE FROM enabled_modules WHERE name='wiki';")
            self.assertEqual(403, (await client.get(root + "export.zip", headers=key)).status_code)

    async def test_wiki_views_order_dates_hierarchy_and_use_numbered_snapshots(self):
        oauth, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/"
        with self.db:
            self.db.execute("UPDATE wiki_content_versions SET data=?,compression='gzip' WHERE version=3",
                            (zlib.compress("履歴\r\n".encode()),))
        async with self._account_client(wiki_mode="oauth+api-key") as client:
            index = (await client.get(root + "date_index", headers=oauth)).text
            self.assertLess(index.index("2025-04-01"), index.index("2025-01-01"))
            self.assertLess(index.index(">abc</a>"), index.index("Start &amp;"))
            self.assertIn('/projects/cookbook/wiki/export.zip', index)
            self.assertNotIn("Hidden", index)
            self.assertNotIn("Current", index)
            tree = (await client.get(root + "index.html", headers=key)).text
            self.assertLess(tree.index("Start &amp;"), tree.index(">abc</a>"))
            self.assertEqual(2, tree.count('class="pages-hierarchy"'))
            self.assertEqual("Current", (await client.get(root[:-1] + ".txt", headers=key)).text)
            for path in ("abc.txt?version=3", "abc/3.txt"):
                result = await client.get(root + path, headers=oauth)
                self.assertEqual("履歴\r\n".encode(), result.content)
                self.assertEqual('attachment; filename="abc.txt"; filename*=UTF-8\'\'abc.txt',
                                 result.headers["content-disposition"])
            self.assertEqual(404, (await client.get(root + "abc/1.txt", headers=oauth)).status_code)
            redirect = await client.get(root + "Old/3.txt", headers=key)
            self.assertEqual("https://redmine.example/projects/cookbook/wiki/abc/3", redirect.headers["location"])

    async def test_wiki_views_zip_names_text_and_both_timestamps(self):
        oauth, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/"
        with self.db:
            for i, title in enumerate(("A?", "A*", "A%", "日本語"), 4):
                self.db.execute("INSERT INTO wiki_pages(id,wiki_id,title,created_on) VALUES(?,1,?,'2025-03-02')",
                                (i, title))
                self.db.execute("INSERT INTO wiki_contents(page_id,version,text,updated_on) VALUES(?,1,?,'2025-03-02')",
                                (i, title + "\r\n"))
        async with self._account_client(wiki_mode="oauth+api-key") as client:
            response = await client.get(root + "export.zip", headers=oauth)
            self.assertEqual(200, response.status_code)
            self.assertIn('filename="cookbook-wiki.zip"', response.headers["content-disposition"])
            self.assertEqual("application/zip", response.headers["content-type"])
            self.assertEqual("private, no-store", response.headers["cache-control"])
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                self.assertEqual(["A_.txt", "A_(1).txt", "A_(2).txt", "abc.txt", "Start & _help_.txt", "日本語.txt"],
                                 archive.namelist())
                self.assertEqual(b"A%\r\n", archive.read("A_.txt"))
                self.assertEqual("日本語\r\n".encode(), archive.read("日本語.txt"))
                entry = archive.getinfo("Start & _help_.txt")
                self.assertEqual((2025, 1, 2, 3, 1, 2), entry.date_time)
                self.assertEqual(b"UT\x05\x00\x01", entry.extra[:5])
                stamp = datetime(2025, 1, 1, 18, 1, 3, tzinfo=UTC)
                self.assertEqual(int(stamp.timestamp()), int.from_bytes(entry.extra[5:], "little"))
            head = await client.head(root + "export.zip", headers=key)
            self.assertEqual(str(len(response.content)), head.headers["content-length"])
            self.assertEqual(b"", head.content)

    async def test_wiki_links_check_destination_permissions_and_redirect_scope(self):
        oauth, key = self._wiki_export_credentials()
        path = "/projects/1/wiki/abc"
        source = "[[private:]] [[Internal:Hidden#Top|Check]] [[Moved]] [[Old#Heading]] [[Chain]] [[unknown:]]"
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
        async with self._editor_client() as client:
            disabled = await client.get(path, headers=key)
            self.assertIn("[[Internal:Hidden#Top|Check]]", disabled.text)
            self.assertIn("[[Moved]]", disabled.text)
            for suffix in ("Moved", "Moved/edit"):
                self.assertEqual(404, (await client.get("/projects/1/wiki/" + suffix, headers=key)).status_code)
            self.assertIn('href="#Heading">Old</a>', disabled.text)
            self.assertIn("[[Chain]]", disabled.text)
            self.assertIn("[[unknown:]]", disabled.text)
            self.db.executescript("INSERT INTO enabled_modules(project_id,name) VALUES(2,'wiki');")
            visible = await client.get(path, headers=key)
            self.assertIn('href="/projects/private/wiki">private</a>', visible.text)
            self.assertIn('href="/projects/private/wiki/Hidden#Top">Check</a>', visible.text)
            self.assertIn('href="/projects/cookbook/wiki/Moved">Moved</a>', visible.text)
            moved = await client.get("/projects/1/wiki/Moved", headers=key)
            self.assertEqual("https://redmine.example/projects/private/wiki/Hidden", moved.headers["location"])
            limited = await client.get(path, headers=oauth)
            self.assertIn("[[Old#Heading]]", limited.text)
            self.assertIn("[[Moved]]", limited.text)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes=scopes || ' view_project';")
            preview = await client.post(path + "/preview", headers=oauth, json={"text": source})
            self.assertIn('href="/projects/private/wiki/Hidden#Top">Check</a>', preview.text)
            self.assertIn('href="#Heading">Old</a>', preview.text)
            for url in (path + ".html", "/projects/1/wiki/export.html"):
                export = await client.get(url, headers=key)
                self.assertIn('href="https://redmine.example/projects/private/wiki/Hidden#Top"', export.text)
                self.assertNotIn(">Private<", export.text)
            self.db.executescript("UPDATE projects SET name='Internal' WHERE id=3;")
            ambiguous = await client.get(path, headers=key)
            self.assertIn("[[Internal:Hidden#Top|Check]]", ambiguous.text)
            self.assertIn('href="/projects/private/wiki">private</a>', ambiguous.text)
            for change in ("UPDATE projects SET status=9 WHERE id=2;",
                           "UPDATE projects SET status=1 WHERE id=2; DELETE FROM member_roles WHERE member_id=5;"):
                self.db.executescript(change)
                denied = await client.get(path, headers=key)
                self.assertIn("[[private:]]", denied.text)
                self.assertIn("[[Moved]]", denied.text)
                self.assertNotIn("/projects/private", denied.text)
                self.assertEqual(404, (await client.get("/projects/1/wiki/Moved", headers=key)).status_code)

    async def test_wiki_links_missing_pages_preserve_parent_only_for_current_content(self):
        _, key = self._wiki_export_credentials()
        root = "/projects/cookbook/wiki/"
        source = "[[New chapter#First steps]] [[Sidebar]] [[Old]]"
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
            self.db.execute("UPDATE wiki_content_versions SET data=? WHERE page_id=2 AND version=2", (source,))
        async with self._editor_client() as client:
            live = await client.get(root + "abc", headers=key)
            self.assertIn('class="wiki-page new" href="' + root + 'New_chapter?parent=abc#First-steps">New chapter</a>', live.text)
            old = await client.get(root + "abc/2", headers=key)
            self.assertIn('href="' + root + 'New_chapter#First-steps"', old.text)
            self.assertNotIn("New_chapter?parent=", old.text)
            link = await client.get(root + "New_chapter?parent=abc", headers=key)
            self.assertEqual(302, link.status_code)
            self.assertEqual(root + "New_chapter/edit?parent=abc", link.headers["location"])
            draft = await client.get(link.headers["location"], headers=key)
            self.assertIn('<option value="2" selected>abc</option>', draft.text)
            self.assertIsNone(self.db.execute("SELECT 1 FROM wiki_pages WHERE title='New_chapter'").fetchone())
            self.assertEqual(200, (await client.get(root + "abc?parent=Other", headers=key)).status_code)
            for suffix in ("Sidebar?parent=abc", "New_chapter/2", "New_chapter.html", "%20"):
                self.assertEqual(404, (await client.get(root + suffix, headers=key)).status_code)
            self.assertEqual(400, (await client.get(root + "abc?version=2&parent=abc", headers=key)).status_code)
        async with self._account_client(wiki_mode="oauth+api-key") as client:
            self.assertEqual(404, (await client.get(root + "New_chapter?parent=abc", headers=key)).status_code)

    async def test_wiki_links_preserve_labels_literal_regions_and_canonical_export_anchors(self):
        _, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/"
        source = ("# Setup\n\n[[Old#Setup|Current]] [[#Setup]] [[Other page#日本 語|**Next**]] "
                  "[[[Shelf]Book:Other page]] ![[No page]] `[[Code]]` [[Broken < less]]")
        with self.db:
            self.db.execute("UPDATE projects SET name='[Shelf]Book' WHERE id=1")
            self.db.execute("UPDATE wiki_pages SET title='Other_page' WHERE id=1")
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
            self.db.execute("UPDATE wiki_contents SET text='# 日本 語' WHERE page_id=1")
        async with self._editor_client() as client:
            live = await client.get(root + "abc", headers=key)
            self.assertIn('href="#Setup">Current</a>', live.text)
            self.assertIn('href="/projects/cookbook/wiki/Other_page">Other page</a>', live.text)
            self.assertIn('href="/projects/cookbook/wiki/Other_page#%E6%97%A5%E6%9C%AC-%E8%AA%9E"><strong>Next</strong>', live.text)
            self.assertIn('[[No page]] <code>[[Code]]</code>', live.text)
            self.assertIn('Broken_%3C_less?parent=abc">Broken &lt; less</a>', live.text)
            full = await client.get(root + "export", headers=key)
            self.assertIn('href="#Other_page_日本-語"', full.text)
            self.assertIn('id="Other_page_日本-語"', full.text)
            self.assertEqual(2, full.text.count('class="wiki-page" href="#abc_Setup"'))
            accent = "Cafe\u0301"
            fragment = await client.post(root + "abc/preview", headers=key,
                                         json={"text": f"## {accent}\n\n[[#{accent}]]"})
            self.assertIn(f'id="{accent}"', fragment.text)
            self.assertIn(f'href="#{accent}"', fragment.text)
            self.db.executescript("INSERT INTO settings VALUES('text_formatting','textile');")
            labels = "[[Other page|*Next*]] [[Other page|With _styled_ *title*]]"
            preview = await client.post(root + "abc/preview", headers=key, json={"text": labels})
            self.assertIn('href="/projects/cookbook/wiki/Other_page">*Next*</a>', preview.text)
            self.assertIn('href="/projects/cookbook/wiki/Other_page">With <em>styled</em> <strong>title</strong>', preview.text)

    async def test_wiki_links_bound_unique_targets_and_skip_raw_downloads(self):
        _, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/abc"
        async with self._editor_client() as client:
            for source in (" ".join(f"[[Page {i}]]" for i in range(257)),
                           " ".join(f"[[project{i}:]]" for i in range(33))):
                with self.db:
                    self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
                self.assertEqual(503, (await client.get(root, headers=key)).status_code)
                self.assertEqual(source, (await client.get(root + ".txt", headers=key)).text)
            repeated = await client.post(root + "/preview", headers=key, json={"text": "[[abc]] " * 300})
            self.assertEqual(300, repeated.text.count('class="wiki-page"'))

    async def test_wiki_collapse_preserves_host_sections_and_included_headings(self):
        oauth, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/"
        source = ('# Guide\n\n{{toc}}\n\n## Before\n\n{{collapse("Show, please", Hide details)\n'
                  '## Setup\n\n**Instructions** [[abc]]\n\n{{include(Guide)}}\n\n'
                  '{{recent_pages(days=99999,limit=1)}}\n}}\n\n## After')
        with self.db:
            self.db.execute("UPDATE wiki_pages SET title='Guide' WHERE id=1")
            self.db.execute("UPDATE wiki_contents SET text='## Setup' WHERE page_id=1")
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
            self.db.execute("UPDATE wiki_content_versions SET data=? WHERE version=2", (source,))
        async with self._editor_client() as client:
            for suffix in ("abc", "abc/2", "abc.html", "export.html"):
                response = await client.get(root + suffix, headers=oauth)
                self.assertEqual(200, response.status_code, suffix)
                prefix = "abc_" if suffix == "export.html" else ""
                self.assertIn('<details class="wiki-collapse"><summary>', response.text)
                self.assertIn('<span class="show-label">Show, please</span>', response.text)
                self.assertIn('<span class="hide-label">Hide details</span>', response.text)
                details = response.text.split("<details", 1)[1].split("</details>", 1)[0]
                self.assertIn("<strong>Instructions</strong>", details)
                self.assertIn('class="recent-pages"', details)
                self.assertNotIn("data-included", response.text)
                for anchor in ("Setup", "Setup-2"):
                    self.assertIn(f'<a href="#{prefix}{anchor}">Setup</a>', response.text)
                    self.assertIn(f'<h2 id="{prefix}{anchor}">', details)
                if suffix == "abc":
                    self.assertEqual(3, response.text.count("edit?section="))
                    self.assertEqual(1, details.count("edit?section="))
                    self.assertIn('edit?section=3"', details)
                    self.assertIn('edit?section=4"', response.text.split("</details>")[1])
                    self.assertIn('href="/projects/cookbook/wiki/Abc">abc</a>', details)
                else:
                    self.assertNotIn("edit?section=", response.text)
            self.assertEqual(source, (await client.get(root + "abc.txt", headers=key)).text)
            self.assertEqual(200, (await client.get(root + "export.pdf", headers=key)).status_code)
            draft = (await client.get(root + "abc/edit.json?section=3", headers=key)).json()["wiki_edit"]
            self.assertTrue(draft["text"].startswith("## Setup"))
            self.assertTrue(draft["text"].endswith("}}"))
            replacement = draft["text"].replace("Instructions", "Revised")
            request = {"wiki_page": {"text": replacement, "page_id": 2, "version": 3},
                       "section": 3, "section_hash": draft["section_hash"]}
            self.assertEqual(204, (await client.post(root + "abc/edit", headers=key, json=request)).status_code)
            saved = await client.get(root + "abc", headers=key)
            self.assertIn("<strong>Revised</strong>", saved.text.split("</details>")[0])
            self.assertIn('id="After"', saved.text.split("</details>")[1])

    async def test_wiki_collapse_preview_labels_literals_images_and_page_context(self):
        oauth, key, files = self._wiki_credentials()
        root = "/projects/1/wiki/"
        self.db.executescript("""
            UPDATE attachments SET filename='logo.png' WHERE id=3;
            INSERT INTO wiki_pages(id,wiki_id,title,parent_id) VALUES(4,1,'Child',2);
            INSERT INTO wiki_contents(page_id,version,text) VALUES(4,1,'Details');
        """)
        text = ('{{COLLAPSE\r\n![Logo](logo.png)\r\n\r\n{{child_pages}}\r\n}}\r\n\r\n'
                '{{collapse("<More> & ""notes""")\nText\n}}\n\n!{{collapse\n{{include(abc)}}\n}}\n\n'
                '~~~\n{{collapse\nCode\n}}\n~~~\n\n[Link](https://example.org "{{collapse}}")')
        async with self._editor_client(files=files, download_mode="oauth+api-key") as client:
            preview = await client.post(root + "abc/preview", headers=oauth, json={"text": text})
            self.assertEqual(200, preview.status_code)
            self.assertEqual(2, preview.text.count("<details"))
            self.assertIn('class="show-label">Show</span>', preview.text)
            self.assertIn('class="hide-label">Hide</span>', preview.text)
            self.assertEqual(2, preview.text.count("&lt;More&gt; &amp; &quot;notes&quot;"))
            self.assertIn('src="/attachments/download/3/logo.png"', preview.text)
            self.assertIn('href="/projects/cookbook/wiki/Child">Child</a>', preview.text)
            self.assertIn("{{collapse\n{{include(abc)}}\n}}", preview.text)
            self.assertIn("<code>{{collapse\nCode\n}}", preview.text)
            self.assertNotIn("Current", preview.text)
            self.db.executescript("INSERT INTO settings VALUES('text_formatting','textile');")
            draft = {"text": "{{collapse(Notes)\n*Important*\n\n{{child_pages}}\n}}"}
            new = await client.post(root + "New/preview", headers=key, json=draft)
            self.assertIn("<strong>Important</strong>", new.text)
            self.assertIn("can be called from wiki pages only", new.text)

    async def test_wiki_collapse_shares_inclusion_stack_and_document_limits(self):
        _, key = self._wiki_export_credentials()
        path = "/projects/1/wiki/abc"
        source = "{{collapse\n{{include(Old)}}\n}}"
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
        async with self._editor_client() as client:
            view = await client.get(path, headers=key)
            self.assertEqual(2, view.text.count("<details"))
            self.assertEqual(1, view.text.count("Circular inclusion detected"))
            for count, status in ((256, 200), (257, 503)):
                body = {"text": "{{collapse\nMessage\n}}\n\n" * count}
                response = await client.post(path + "/preview", headers=key, json=body)
                self.assertEqual(status, response.status_code)
                if status == 200:
                    self.assertEqual(count, response.text.count("<details"))
            escaped = {"text": "!{{collapse\nSample\n}}\n\n" * 257}
            literal = await client.post(path + "/preview", headers=key, json=escaped)
            self.assertEqual(257, literal.text.count("{{collapse"))
            empty = await client.post(path + "/preview", headers=key, json={"text": '{{collapse("")\nText\n}}'})
            self.assertIn('<summary aria-label="Details">', empty.text)
            with self.db:
                self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", ("{{collapse\nBlock\n}}\n\n" * 129,))
            repeated = {"text": "{{include(abc)}}\n\n{{include(abc)}}"}
            self.assertEqual(503, (await client.post(path + "/preview", headers=key, json=repeated)).status_code)

    async def test_wiki_include_nested_headings_and_host_sections_across_formats(self):
        oauth, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/"
        source = '# Intro\n\n{{toc}}\n\n{{INCLUDE("Guide")}}\n\n## Setup\n\n!{{include(Guide)}}\n\n' \
                 '~~~\n{{include(Guide)}}\n~~~\n\n![{{include(Guide)}}](absent.png)'
        self.db.executescript("""
            UPDATE wiki_pages SET title='Guide' WHERE id=1;
            INSERT INTO wiki_pages(id,wiki_id,title,created_on) VALUES(4,1,'Steps','2025-01-01');
            INSERT INTO wiki_contents(page_id,version,text,updated_on)
                VALUES(4,1,'## Setup\n\n**Instructions** [[abc]]','2025-01-02');
            UPDATE wiki_contents SET text='{{include(Steps)}}\n\n{{child_pages}}\n\n{{recent_pages(days=99999,limit=1)}}'
                WHERE page_id=1;
            UPDATE wiki_content_versions SET data='{{include}}' WHERE version=2;
        """)
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
        async with self._editor_client() as client:
            for suffix in ("abc", "abc/2", "abc.html", "export.html"):
                response = await client.get(root + suffix, headers=oauth)
                self.assertEqual(200, response.status_code, suffix)
                prefix = "abc_" if suffix == "export.html" else ""
                self.assertIn("<strong>Instructions</strong>", response.text)
                self.assertIn('class="recent-pages"', response.text)
                self.assertIn('class="pages-hierarchy"', response.text)
                for target in ("Setup", "Setup-2"):
                    self.assertIn(f'<a href="#{prefix}{target}">Setup</a>', response.text)
                    self.assertIn(f'<h2 id="{prefix}{target}">', response.text)
                if suffix == "abc":
                    self.assertEqual(1, response.text.count("edit?section="))
                    self.assertIn("edit?section=2", response.text)
                    self.assertEqual(3, response.text.count("{{include(Guide)}}"))
                    self.assertNotIn("!{{", response.text)
                else:
                    self.assertNotIn("edit?section=", response.text)
            self.assertEqual(source, (await client.get(root + "abc.txt", headers=key)).text)
            self.assertEqual(200, (await client.get(root + "export.pdf", headers=key)).status_code)
            self.db.executescript("INSERT INTO settings VALUES('text_formatting','textile');")
            preview = await client.post(root + "New/preview", headers=key,
                                        json={"text": "{{include(Steps)}}\n\n@{{include(Guide)}}@"})
            self.assertIn("Instructions", preview.text)
            self.assertIn("<code>{{include(Guide)}}</code>", preview.text)

    async def test_wiki_include_cross_project_nested_permissions_and_redirects(self):
        oauth, key = self._wiki_export_credentials()
        path = "/projects/1/wiki/abc/preview"
        self.db.executescript("""
            UPDATE wiki_pages SET title='Guide' WHERE id=1;
            UPDATE wiki_contents SET text='Shared instructions' WHERE page_id=1;
            UPDATE wiki_contents SET text='Private [[abc]]\n\n{{include(Guide)}}\n\n{{child_pages}}' WHERE page_id=3;
            INSERT INTO wiki_pages(id,wiki_id,title,parent_id) VALUES(4,2,'Restricted_child',3),(5,1,'No_content',1);
            INSERT INTO wiki_contents(page_id,version,text) VALUES(4,1,'Private contents');
        """)
        source = {"text": "{{include(Internal:Hidden)}}\n\n{{include(private:)}}\n\n{{include(Moved)}}\n\n"
                          "{{include(No_content)}}\n\n{{include(Chain)}}\n\n{{include(Missing)}}"}
        async with self._editor_client() as client:
            disabled = await client.post(path, headers=key, json=source)
            self.assertEqual(6, disabled.text.count("Page not found"))
            self.db.executescript("INSERT INTO enabled_modules(project_id,name) VALUES(2,'wiki');")
            for credential, count in ((oauth, 2), (key, 3)):
                visible = await client.post(path, headers=credential, json=source)
                self.assertEqual(count, visible.text.count("Shared instructions"))
                self.assertEqual(count, visible.text.count('href="/projects/private/wiki/Restricted_child"'))
                self.assertEqual(count, visible.text.count('href="/projects/cookbook/wiki/Abc">abc</a>'))
                self.assertEqual(6 - count, visible.text.count("Page not found"))
                self.assertNotIn("Private contents", visible.text)
            self.db.executescript("DELETE FROM member_roles WHERE member_id=5;")
            denied = await client.post(path, headers=key, json=source)
            self.assertEqual(disabled.text, denied.text)
            self.assertNotIn("Private", denied.text)

    async def test_wiki_include_cycles_use_ids_and_repeats_share_limits(self):
        _, key = self._wiki_export_credentials()
        path = "/projects/1/wiki/abc"
        self.db.executescript("""
            UPDATE wiki_pages SET title='Guide' WHERE id=1;
            UPDATE wiki_contents SET text='One\n\n{{include(Old)}}' WHERE page_id=1;
            UPDATE wiki_contents SET text='Two\n\n{{include(Guide)}}' WHERE page_id=2;
        """)
        async with self._editor_client() as client:
            current = await client.get(path, headers=key)
            self.assertEqual(1, current.text.count("Circular inclusion detected"))
            self.assertEqual(2, current.text.count("<p>Two</p>"))
            self.assertEqual(1, current.text.count("<p>One</p>"))
            source = "{{include}}\n\n{{include(Old)}}\n\n{{include(Guide)\nblock\n}}"
            repeated = await client.post(path + "/preview", headers=key, json={"text": source})
            self.assertEqual(2, repeated.text.count("Circular inclusion detected"))
            self.assertIn("This macro does not accept a block of text", repeated.text)
            self.db.executescript("UPDATE wiki_contents SET text='Small' WHERE page_id=1;")
            for count, status in ((256, 200), (257, 503)):
                response = await client.post(path + "/preview", headers=key, json={"text": "{{include(Guide)}}\n\n" * count})
                self.assertEqual(status, response.status_code)
            with self.db:
                self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=1", ("a" * 48000,))
            large = await client.post(path + "/preview", headers=key, json={"text": "{{include(Guide)}}\n\n" * 22})
            self.assertEqual(503, large.status_code)

    async def test_wiki_include_depth_limit_applies_only_to_rendered_calls(self):
        _, key = self._wiki_export_credentials()
        path = "/projects/1/wiki/abc/preview"
        with self.db:
            for level in range(1, 18):
                self.db.execute("INSERT INTO wiki_pages(id,wiki_id,title) VALUES(?,1,?)", (level + 10, f"Part_{level}"))
                text = "{{include(Part %d)}}" % (level + 1) if level < 17 else "Last page"
                self.db.execute("INSERT INTO wiki_contents(page_id,version,text) VALUES(?,1,?)", (level + 10, text))
        async with self._editor_client() as client:
            valid = await client.post(path, headers=key, json={"text": "{{include(Part 2)}}"})
            self.assertIn("Last page", valid.text)
            source = {"text": "{{include(Part 1)}}"}
            self.assertEqual(503, (await client.post(path, headers=key, json=source)).status_code)
            with self.db:
                self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=26", ("~~~\n{{include(Part 17)}}\n~~~",))
            literal = await client.post(path, headers=key, json=source)
            self.assertIn("<code>{{include(Part 17)}}", literal.text)
            self.assertNotIn("Last page", literal.text)

    async def test_wiki_include_images_stay_with_their_page_and_version(self):
        oauth, key = self._wiki_export_credentials()
        files = self.path.parent / "files"
        path = "/projects/1/wiki/abc"
        png = (Path(__file__).resolve().parents[1] / "test/fixtures/files/2010/11/101123161450_testfile_1.png").read_bytes()
        self.db.executescript("""
            UPDATE wiki_pages SET title='Guide' WHERE id=1;
            UPDATE wiki_contents SET text='![Child](map.png)' WHERE page_id=1;
            UPDATE wiki_contents SET text='{{include(Guide)}}' WHERE page_id=2;
            UPDATE wiki_content_versions SET data='{{include(abc)}}' WHERE version=2;
            DELETE FROM attachments WHERE container_type='WikiPage' AND container_id=2;
        """)
        async with self._editor_client(files=files, download_mode="oauth", attachment_write_mode="oauth+api-key") as client:
            child = await self._binary(client, key, png, "map.png")
            with self.db:
                self.db.execute("UPDATE attachments SET container_type='WikiPage',container_id=1 WHERE id=?", (child["id"],))
            view = await client.get(path, headers=oauth)
            self.assertIn("img-src 'self'", view.headers["content-security-policy"])
            self.assertNotIn("allow-downloads", view.headers["content-security-policy"])
            self.assertNotIn("Attachments (", view.text)
            self.assertNotIn("<img", (await client.get(path, headers=key)).text)
            host = await self._binary(client, key, png, "map.png")
            source = "![Host](map.png)\n\n{{include(Guide)}}"
            with self.db:
                self.db.execute("UPDATE attachments SET container_type='WikiPage',container_id=2 WHERE id=?", (host["id"],))
                self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
            preview = await client.post(path + "/preview", headers=oauth, json={"text": source})
            self.assertIn(f'/download/{child["id"]}/map.png" alt="Child"', preview.text)
            self.assertIn(f'/download/{host["id"]}/map.png" alt="Host"', preview.text)
            export = await client.get(path + "/2.html", headers=oauth)
            self.assertEqual(2, export.text.count("data:image/png;base64,"))
            self.assertNotIn("/attachments/download", export.text)
            self.assertEqual(200, (await client.get(path + ".pdf", headers=oauth)).status_code)

    def _wiki_issue_credentials(self):
        oauth, key = self._wiki_export_credentials()
        self.db.executescript("""
            ALTER TABLE enumerations ADD COLUMN position_name TEXT;
            UPDATE enumerations SET position_name='default' WHERE id=8;
            UPDATE wiki_contents SET text='{{issue(1)}}' WHERE page_id=2;
            UPDATE issues SET subject='Hidden subject' WHERE id=2;
            UPDATE issues SET description='Use <code> & check' WHERE id=1;
        """)
        return oauth, key

    async def test_wiki_issue_link_permissions_and_read_only_html_destination(self):
        oauth, key = self._wiki_issue_credentials()
        path = "/projects/1/wiki/abc"
        async with self._editor_client() as client:
            self.assertEqual(404, (await client.get("/issues/1", headers=key)).status_code)
            self.assertIn("<p>#1</p>", (await client.get(path, headers=key)).text)
        async with self._editor_client(issue_mode="oauth") as client:
            self.assertEqual(403, (await client.get("/issues/1", headers=key)).status_code)
            self.assertIn("<p>#1</p>", (await client.get(path, headers=key)).text)
        async with self._editor_client(issue_mode="oauth+api-key", issue_update_mode="oauth+api-key") as client:
            self.assertEqual(401, (await client.get("/issues/1")).status_code)
            self.assertEqual(405, (await client.put("/issues/1", headers=key)).status_code)
            self.assertEqual(400, (await client.get("/issues/1?include=children", headers=key)).status_code)
            self.assertEqual(404, (await client.get("/issues/999", headers=key)).status_code)
            self.assertEqual(403, (await client.get("/issues/1", headers=oauth)).status_code)
            self.assertIn("<p>#1</p>", (await client.get(path, headers=oauth)).text)
            self.db.executescript("""
                UPDATE oauth_access_tokens SET scopes=scopes || ' view_issues';
                UPDATE settings SET value='0' WHERE name='login_required';
                INSERT INTO journals VALUES(5,'Issue',1,23,'Restricted note','2025-01-06','2025-01-06',NULL,1);
                UPDATE issues SET rgt=6 WHERE id=1;
                UPDATE issues SET root_id=1,parent_id=1,lft=2,rgt=3 WHERE id=2;
                UPDATE issues SET root_id=1,parent_id=1,lft=4,rgt=5,subject='Visible child' WHERE id=5;
            """)
            invalid = {"X-Redmine-API-Key": "a" * 40}
            self.assertEqual(401, (await client.get("/issues/1", headers=invalid)).status_code)
            for headers in (key, oauth):
                view = await client.get(path, headers=headers)
                self.assertIn('href="/issues/1">Bug #1</a>: Lunch &amp; dinner', view.text)
                result = await client.get("/issues/1", headers=headers)
                self.assertEqual(200, result.status_code)
                self.assertEqual("private, no-store", result.headers["cache-control"])
                self.assertIn("sandbox", result.headers["content-security-policy"])
                self.assertIn("<h1>Lunch &amp; dinner</h1>", result.text)
                self.assertIn("Use &lt;code&gt; &amp; check", result.text)
                self.assertIn('href="/issues/5">#5 Visible child', result.text)
                self.assertNotIn("Hidden subject", result.text)
                self.assertNotIn("Restricted note", result.text)
                self.assertNotIn("/attachments/", result.text)
                head = await client.head("/issues/1.html", headers=headers)
                self.assertEqual(200, head.status_code)
                self.assertEqual(b"", head.content)
                api = await client.get("/issues/1.json", headers=headers)
                self.assertEqual("Lunch & dinner", api.json()["issue"]["subject"])
                self.assertNotIn("journals", api.json()["issue"])
                self.assertEqual(403, (await client.get("/issues/2", headers=headers)).status_code)

    async def test_wiki_issue_options_history_includes_preview_and_exports(self):
        _, key = self._wiki_issue_credentials()
        path = "/projects/1/wiki/abc"
        self.db.executescript("""
            UPDATE wiki_pages SET title='Guide' WHERE id=1;
            UPDATE wiki_contents SET text='{{issue(01, project=true, tracker=false)}}' WHERE page_id=1;
            UPDATE wiki_contents SET text='{{include(Guide)}}' WHERE page_id=2;
            UPDATE wiki_content_versions SET data='{{issue(5,subject=false)}}' WHERE version=2;
            UPDATE issues SET assigned_to_id=21,due_date='2001-02-03',start_date='2001-01-01' WHERE id=1;
            INSERT INTO groups_users VALUES(22,21);
        """)
        async with self._editor_client(issue_mode="oauth+api-key") as client:
            page = await client.get(path, headers=key)
            self.assertIn('Cookbook - <a class="issue tracker-1 status-2 priority-8 priority-default overdue '
                          'behind-schedule created-by-me assigned-to-me" href="/issues/1">#1</a>: Lunch &amp;', page.text)
            for target in (path + ".html", "/projects/1/wiki/export.html"):
                self.assertIn('href="https://redmine.example/issues/1"', (await client.get(target, headers=key)).text)
            self.assertEqual("{{include(Guide)}}", (await client.get(path + ".txt", headers=key)).text.strip())
            history = await client.get(path + "/2", headers=key)
            self.assertIn('closed created-by-me assigned-to-my-group" href="/issues/5" title="Lunch &amp; dinner">Task #5', history.text)
            source = ("{{collapse\n{{issue(1,subject=bad)}} {{issue(2)}} {{issue(999)}}\n}}\n\n"
                      "!{{issue(1)}}\n\n~~~\n{{issue(1)}}\n~~~\n\n{{issue(<tag>)}} {{issue}}")
            preview = await client.post(path + "/preview", headers=key, json={"text": source})
            self.assertIn("Bug #1</a>: Lunch &amp; dinner #2 #999", preview.text)
            self.assertNotIn("Hidden subject", preview.text)
            self.assertEqual(2, preview.text.count("{{issue(1)}}"))
            self.assertIn("#&lt;tag&gt; #", preview.text)
            with self.db:
                self.db.execute("UPDATE issues SET subject=? WHERE id=1", ("長" * 61,))
            result = await client.post(path + "/preview", headers=key, json={"text": "{{issue(1, subject=false)}}"})
            self.assertIn('title="' + "長" * 57 + '...">Bug #1</a>', result.text)

    async def test_wiki_inline_issue_links_and_literal_contexts(self):
        oauth, key = self._wiki_issue_credentials()
        path = "/projects/1/wiki/abc"
        source = ("#1, (##1-2), #1#note-4. !#1 !##1 #01 ##02 #2 ##2 #99999\n\n"
                  "x#1 #1/path #1x document#1 https://example.test/#1\n\n"
                  "[#1](https://example.test/#1) [[abc|#1]] `#1`\n\n"
                  "~~~\n##1\n~~~\n\n**#1** {{issue(1)}}")
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
        async with self._editor_client(issue_mode="oauth+api-key") as client:
            denied = await client.get(path, headers=oauth)
            self.assertNotIn('href="/issues/', denied.text)
            self.assertNotIn("Lunch", denied.text)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes=scopes || ' view_issues';")
            for headers in (key, oauth):
                page = await client.get(path, headers=headers)
                self.assertEqual(200, page.status_code)
                self.assertEqual(5, page.text.count('href="/issues/1'))
                self.assertIn('title="Bug: Lunch &amp; dinner (Open &amp; &lt;new&gt;)">#1</a>', page.text)
                self.assertIn('href="/issues/1#note-2" title="Status: Open &amp; &lt;new&gt;">'
                              'Bug #1-2: Lunch &amp; dinner</a>', page.text)
                self.assertIn('href="/issues/1#note-4"', page.text)
                self.assertIn('>#1#note-4</a>. #1 ##1 #01 ##02 #2 ##2 #99999', page.text)
                self.assertIn("x#1 #1/path #1x document#1 https://example.test/#1", page.text)
                self.assertIn('href="https://example.test/#1">#1</a>', page.text)
                self.assertIn('href="/projects/cookbook/wiki/Abc">#1</a>', page.text)
                self.assertIn("<code>#1</code>", page.text)
                self.assertIn("<strong><a class=", page.text)
                self.assertNotIn("Hidden subject", page.text)

    async def test_wiki_inline_issue_preview_revision_includes_and_downloads(self):
        _, key = self._wiki_issue_credentials()
        path = "/projects/1/wiki/abc"
        self.db.executescript("""
            UPDATE users SET language='ja' WHERE id=21;
            UPDATE wiki_pages SET title='Guide' WHERE id=1;
            UPDATE wiki_contents SET text='##1-2' WHERE page_id=1;
            UPDATE wiki_contents SET text='{{include(Guide)}}' WHERE page_id=2;
            UPDATE wiki_content_versions SET data='#1#note-4' WHERE version=2;
        """)
        async with self._editor_client(issue_mode="oauth+api-key") as client:
            for url in (path + ".html", "/projects/1/wiki/export.html"):
                result = await client.get(url, headers=key)
                self.assertIn('href="https://redmine.example/issues/1#note-2" title="ステータス: ', result.text)
            history = await client.get(path + "/2", headers=key)
            self.assertIn('href="/issues/1#note-4"', history.text)
            self.assertEqual("#1#note-4", (await client.get(path + "/2.txt", headers=key)).text.strip())
            with self.db:
                self.db.execute("UPDATE issues SET subject=? WHERE id=1", ("長" * 101,))
            result = await client.post(path + "/preview", headers=key, json={"text": "{{collapse\n#1\n}}"})
            self.assertIn('title="Bug: ' + "長" * 97 + "... (", result.text)
            self.assertIn('href="/issues/1"', result.text)
            self.assertNotIn("長" * 98, result.text)

    async def test_wiki_issue_markup_preserves_history_and_raw_api_fields(self):
        oauth, key = self._wiki_issue_credentials()
        description = ("# note-2\n\n## note-1\n\n{{toc}}\n\n**Release** #5 and #2, [[abc|Read more]]\n\n"
                       "|Item|Owner|\n|---|---|\n|Ship|Team|\n\n{{include(abc)}}")
        note = "## note-2\n\n*Edited* #note-2 and [[#note-2|Section]]\n\n`#1 attachment:info.pdf`"
        self.db.executescript("""
            UPDATE oauth_access_tokens SET scopes=scopes || ' view_issues';
            UPDATE journals SET user_id=23 WHERE id=2;
            UPDATE wiki_contents SET text='## history\n\nExpanded {{issue(1)}}' WHERE page_id=2;
        """)
        with self.db:
            self.db.execute("UPDATE issues SET description=? WHERE id=1", (description,))
            self.db.execute("UPDATE journals SET notes=? WHERE id=1", (note,))
        async with self._editor_client(issue_mode="oauth+api-key") as client:
            for headers in (key, oauth):
                page = await client.get("/issues/1", headers=headers)
                self.assertEqual(200, page.status_code)
                for part in ('id="issue_description_wiki" class="wiki"', '<strong>Release</strong>',
                             '<table>', '<td>Ship</td>', 'class="wiki-page"', 'Expanded ', 'href="/issues/1"',
                             'href="/issues/5"', 'id="history-2"', 'id="note-2-2"', 'href="#note-2-2"',
                             'id="journal-1-notes" class="wiki journal-note"', '<em>Edited</em>',
                             'href="#note-2">#note-2</a>', 'href="#note-2-3">Section</a>',
                             '<code>#1 attachment:info.pdf</code>'):
                    self.assertIn(part, page.text)
                self.assertEqual(1, page.text.count('id="note-2"'))
                for hidden in ('id="journal-2-notes"', 'id="note-1"', 'Private note', 'href="/issues/2"', 'Hidden subject'):
                    self.assertNotIn(hidden, page.text)
                data = (await client.get("/issues/1.json?include=journals", headers=headers)).json()["issue"]
                self.assertEqual(description, data["description"])
                self.assertEqual(note, data["journals"][0]["notes"])
                xml = await client.get("/issues/1.xml?include=journals", headers=headers)
                self.assertIn("**Release** #5", xml.text)
                self.assertIn("*Edited* #note-2", xml.text)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            denied = await client.get("/issues/1", headers=oauth)
            self.assertEqual(200, denied.status_code)
            self.assertNotIn("Expanded ", denied.text)
            self.assertIn('href="/projects/1/issues">Issues</a>', denied.text)
            self.assertEqual(1, denied.text.count('href="/projects/'))
            self.db.executescript("DELETE FROM enabled_modules WHERE name='wiki';")
            self.assertNotIn("Expanded ", (await client.get("/issues/1", headers=key)).text)

    async def test_wiki_issue_files_are_local_to_the_host_and_require_downloads(self):
        oauth, key = self._wiki_issue_credentials()
        self.db.executescript("""
            UPDATE oauth_access_tokens SET scopes=scopes || ' view_issues';
            UPDATE attachments SET filename='Chart 1.png' WHERE id=1;
            UPDATE attachments SET filename='chart 1.png' WHERE id=3;
            UPDATE issues SET description='![Issue](Chart%201.png) attachment:"chart 1.png" {{include(abc)}}' WHERE id=1;
            UPDATE journals SET notes='attachment:INFO.pdf. !attachment:info.pdf {{thumbnail(Chart 1.png,size=90)}}'
                WHERE id=1;
            UPDATE wiki_contents SET text='![Page](Chart%201.png) attachment:info.pdf' WHERE page_id=2;
        """)
        options = dict(issue_mode="oauth+api-key", files=self.path.parent / "files", thumbnails="images")
        async with self._editor_client(download_mode="oauth", **options) as client:
            page = await client.get("/issues/1", headers=oauth)
            self.assertEqual(200, page.status_code)
            self.assertIn("img-src 'self'", page.headers["content-security-policy"])
            self.assertIn('src="/attachments/download/1/Chart%201.png" alt="Issue"', page.text)
            self.assertIn('src="/attachments/download/3/chart%201.png" alt="Page"', page.text)
            self.assertIn('class="attachment" href="/attachments/1">Chart 1.png</a>', page.text)
            self.assertIn('href="/attachments/download/2/info.pdf">info.pdf</a>. attachment:info.pdf', page.text)
            self.assertIn('src="/attachments/thumbnail/1/90"', page.text)
            self.assertEqual(2, page.text.count('class="attachment"'))
            denied = await client.get("/issues/1", headers=key)
            self.assertEqual(200, denied.status_code)
            self.assertNotIn("/attachments/", denied.text)
            self.assertNotIn("img-src", denied.headers["content-security-policy"])
        async with self._account_client(download_mode="oauth+api-key", **options) as client:
            page = await client.get("/issues/1", headers=key)
            self.assertIn('src="/attachments/download/1/', page.text)
            self.assertNotIn('/attachments/download/3/', page.text)

    async def test_wiki_issue_formatter_and_html_text_limits(self):
        _, key = self._wiki_issue_credentials()
        self.db.executescript("""
            INSERT INTO settings VALUES('text_formatting','textile');
            UPDATE issues SET description='h2. Plan' WHERE id=1;
            UPDATE journals SET notes='*Done*' WHERE id=1;
        """)
        async with self._account_client(issue_mode="oauth+api-key") as client:
            page = await client.get("/issues/1", headers=key)
            self.assertIn('<h2 id="Plan">Plan', page.text)
            self.assertIn('<strong>Done</strong>', page.text)
            self.db.executescript("UPDATE settings SET value='none' WHERE name='text_formatting';")
            with self.db:
                self.db.execute("INSERT INTO journal_details VALUES(91,1,'attr','description',?,?)",
                                ("<old>" + "c" * 5000, "<tag>" + "a" * 5000))
                self.db.execute("UPDATE issues SET description=? WHERE id=1", ("<tag>" + "a" * 5000,))
                self.db.execute("UPDATE journals SET notes=? WHERE id=1", ("*Done* " + "b" * 5000,))
            page = await client.get("/issues/1.html", headers=key)
            self.assertIn("<del>&lt;old&gt;" + "c" * 5000 + "</del>", page.text)
            self.assertIn("&lt;tag&gt;" + "a" * 5000, page.text)
            self.assertIn("*Done* " + "b" * 5000, page.text)
            self.assertEqual(503, (await client.get("/issues/1.json", headers=key)).status_code)
            with self.db:
                self.db.execute("UPDATE journals SET notes=? WHERE id=1", ("a" * 49153,))
            self.assertEqual(503, (await client.get("/issues/1", headers=key)).status_code)

    async def test_wiki_issue_markup_limits_total_visible_prose(self):
        _, key = self._wiki_issue_credentials()
        with self.db:
            self.db.executemany("INSERT INTO journals VALUES(?,'Issue',1,23,?,'2025-02-01','2025-02-01',NULL,1)",
                                [(i, "z" * 49000) for i in range(10, 32)])
        async with self._account_client(issue_mode="oauth+api-key") as client:
            self.assertEqual(200, (await client.get("/issues/1", headers=key)).status_code)
            self.db.executescript("UPDATE journals SET private_notes=0 WHERE id>=10;")
            self.assertEqual(503, (await client.get("/issues/1", headers=key)).status_code)

    async def test_wiki_note_targets_match_unfiltered_chronology_and_preserve_api(self):
        oauth, key = self._wiki_issue_credentials()
        self.db.executescript("""
            UPDATE oauth_access_tokens SET scopes=scopes || ' view_issues';
            UPDATE issues SET description='Review ##5 and #2' WHERE id=1;
            UPDATE journals SET user_id=23 WHERE id=2;
            UPDATE journals SET notes='See #5 and #note-4' WHERE id=1;
            UPDATE user_preferences SET others='---\n:comments_sorting: desc\n' WHERE user_id=21;
            INSERT INTO journals VALUES(5,'Issue',1,21,'Last <edit>','2025-01-04','2025-01-04',NULL,0);
        """)
        async with self._editor_client(issue_mode="oauth+api-key") as client:
            for headers in (key, oauth):
                view = await client.get("/issues/1", headers=headers)
                self.assertEqual(200, view.status_code)
                self.assertIn('id="change-1"><div class="note" id="note-2"', view.text)
                self.assertIn('href="#note-4">#note-4</a>', view.text)
                self.assertIn('href="#note-4">#4</a>', view.text)
                self.assertIn("Last &lt;edit&gt;", view.text)
                self.assertLess(view.text.index('id="note-5"'), view.text.index('id="note-4"'))
                self.assertLess(view.text.index('id="note-4"'), view.text.index('id="note-2"'))
                self.assertIn('<del>Closed</del> → <ins>Open &amp; &lt;new&gt;</ins>', view.text)
                self.assertEqual(2, view.text.count('href="/issues/5"'))
                for hidden in ('id="note-1"', 'id="note-3"', "Restricted change", "Private note", 'href="/issues/2"'):
                    self.assertNotIn(hidden, view.text)
                api = await client.get("/issues/1.json?include=journals", headers=headers)
                journals = api.json()["issue"]["journals"]
                self.assertEqual([5, 4, 1], [j["id"] for j in journals])
                self.assertEqual("See #5 and #note-4", journals[-1]["notes"])
                self.assertNotIn("note_index", journals[-1])

    async def test_wiki_issue_schedule_in_viewer_zone_and_cross_project_visibility(self):
        _, key = self._wiki_issue_credentials()
        self.db.executescript("""
            INSERT INTO enabled_modules(project_id,name) VALUES(2,'issue_tracking');
            UPDATE issues SET subject='Internal task' WHERE id=3;
            UPDATE wiki_contents SET text='{{issue(1)}} {{issue(3,project=true)}}' WHERE page_id=2;
            UPDATE issues SET start_date='2026-01-01',due_date='2026-01-02' WHERE id=1;
            UPDATE issue_statuses SET default_done_ratio=100 WHERE id=2;
            INSERT INTO settings VALUES('issue_done_ratio','issue_status');
        """)
        path = "/projects/1/wiki/abc"
        with patch("python_core_wiki_issues.datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda zone: datetime(2026, 1, 2, 16, tzinfo=UTC).astimezone(zone)
            async with self._editor_client(issue_mode="oauth+api-key") as client:
                page = await client.get(path, headers=key)
                self.assertIn('overdue behind-schedule created-by-me"', page.text)
                self.assertIn('Internal - <a class="issue', page.text)
                self.assertIn('href="/issues/3">Bug #3</a>: Internal task', page.text)
                self.db.executescript("""
                    UPDATE user_preferences SET time_zone='UTC' WHERE user_id=21;
                    DELETE FROM enabled_modules WHERE name='issue_tracking' AND project_id=2;
                """)
                page = await client.get(path, headers=key)
                self.assertIn('priority-default created-by-me" href="/issues/1"', page.text)
                self.assertIn("dinner #3", page.text)
                self.assertNotIn("Internal task", page.text)
                self.assertEqual(403, (await client.get("/issues/3", headers=key)).status_code)

    async def test_wiki_issue_reference_limits_and_tracker_grants(self):
        _, key = self._wiki_issue_credentials()
        self.db.executescript("""
            UPDATE roles SET issues_visibility='all',
              settings='---\npermissions_all_trackers:\n  view_issues: ''0''\npermissions_tracker_ids:\n  view_issues:\n  - 2\n'
              WHERE id=8;
            UPDATE roles SET issues_visibility='own' WHERE id=9;
            UPDATE issues SET is_private=1 WHERE id=5;
        """)
        async with self._editor_client(issue_mode="oauth+api-key") as client:
            async def preview(text):
                return await client.post("/projects/1/wiki/abc/preview", headers=key, json={"text": text})

            result = await preview("{{issue(2)}} {{issue(5)}} {{issue(9223372036854775808)}}")
            self.assertIn('<p>#2 <a class="issue tracker-2', result.text)
            self.assertIn('private created-by-me" href="/issues/5"', result.text)
            self.assertIn("#9223372036854775808", result.text)
            self.assertEqual(503, (await preview(" ".join("{{issue(%d)}}" % n for n in range(1, 258)))).status_code)
            examples = " ".join("#%d" % n for n in range(1, 258))
            self.assertEqual(503, (await preview(examples)).status_code)
            literal = await preview("~~~~text\n" + examples + "\n~~~\n~~~~\n\n##1")
            self.assertEqual(200, literal.status_code)
            self.assertEqual(1, literal.text.count('href="/issues/1"'))
            self.assertIn(examples, literal.text)
            self.assertEqual(257, (await preview("{{issue(1)}}" * 257)).text.count('href="/issues/1"'))
            with self.db:
                self.db.execute("UPDATE issues SET subject=? WHERE id=1", ("&" * 4000,))
            self.assertEqual(503, (await preview("{{issue(1)}}" * 500)).status_code)

    async def test_wiki_recent_pages_time_window_history_preview_and_exports(self):
        oauth, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/"
        source = "{{recent_pages(time=true)}}\n\n!{{recent_pages}}\n\n~~~\n{{recent_pages}}\n~~~"
        self.db.executescript("""
            UPDATE wiki_pages SET title='Guide_&_Notes' WHERE id=1;
            UPDATE wiki_contents SET updated_on='2026-01-01 12:00:00.123456' WHERE page_id=1;
            UPDATE wiki_contents SET updated_on='2026-01-08 11:00:00.000000' WHERE page_id=2;
            INSERT INTO wiki_pages(id,wiki_id,title,created_on) VALUES
                (4,1,'Outside','2025-01-01'),(5,1,'Tied','2025-01-02');
            INSERT INTO wiki_contents(page_id,version,text,updated_on) VALUES
                (4,1,'Old','2026-01-01 12:00:00.123455'),(5,1,'New','2026-01-08 11:00:00');
            UPDATE wiki_content_versions SET data='{{recent_pages(days=2, limit=1)}}' WHERE version=2;
        """)
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
        with patch("python_core_wiki_recent.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 1, 8, 12, 0, 0, 123456, tzinfo=UTC)
            async with self._editor_client() as client:
                view = await client.get(root + "abc", headers=oauth)
                self.assertEqual(200, view.status_code)
                self.assertEqual(1, view.text.count('class="recent-pages"'))
                self.assertLess(view.text.index(">Tied</a>"), view.text.index(">abc</a>"))
                self.assertIn('href="/projects/cookbook/wiki/Guide_&amp;_Notes">Guide &amp; Notes</a>', view.text)
                self.assertEqual(2, view.text.count("(about 1 hour)"))
                self.assertIn("(7 days)", view.text)
                self.assertNotIn("Outside", view.text)
                self.assertEqual(2, view.text.count("{{recent_pages}}"))
                old = await client.get(root + "abc/2", headers=key)
                self.assertIn(">Tied</a>", old.text)
                self.assertNotIn(">abc</a>", old.text)
                self.assertNotIn("(about 1 hour)", old.text)
                single = await client.get(root + "abc.html", headers=key)
                self.assertIn('href="Tied.html">Tied</a>', single.text)
                combined = await client.get(root + "export.html", headers=oauth)
                self.assertEqual(2, combined.text.count('href="#Tied">Tied</a>'))
                self.assertEqual(200, (await client.get(root + "abc.pdf", headers=key)).status_code)
                self.assertEqual(source, (await client.get(root + "abc.txt", headers=key)).text)
                self.db.executescript("INSERT INTO settings VALUES('text_formatting','textile');")
                text = '{{RECENT_PAGES(days="8", limit=4)}}\n\n@{{recent_pages}}@\n\n{{child_pages(parent=1)}}'
                preview = await client.post(root + "Draft/preview", headers=oauth, json={"text": text})
                self.assertIn(">Outside</a>", preview.text)
                self.assertIn("<code>{{recent_pages}}</code>", preview.text)
                self.assertIn("can be called from wiki pages only", preview.text)

    async def test_wiki_recent_pages_filter_projects_before_limiting_and_preserve_destinations(self):
        oauth, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/"
        source = "{{recent_pages(include_subprojects=true, limit=1)}}"
        self.db.executescript("""
            UPDATE projects SET parent_id=1,lft=4,rgt=5 WHERE id=2;
            UPDATE wiki_contents SET updated_on='2026-01-06 10:00:00' WHERE page_id=2;
            UPDATE wiki_contents SET updated_on='2026-01-07 12:00:00' WHERE page_id=3;
        """)
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
        with patch("python_core_wiki_recent.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 1, 8, tzinfo=UTC)
            async with self._editor_client() as client:
                disabled = await client.get(root + "abc", headers=key)
                self.assertIn(">abc</a>", disabled.text)
                self.assertNotIn("Hidden", disabled.text)
                self.db.executescript("INSERT INTO enabled_modules(project_id,name) VALUES(2,'wiki');")
                visible = await client.get(root + "abc", headers=oauth)
                self.assertIn('href="/projects/private/wiki/Hidden">Hidden</a>', visible.text)
                self.assertNotIn(">abc</a>", visible.text)
                for path in ("abc.html", "export.html"):
                    download = await client.get(root + path, headers=key)
                    self.assertIn('href="https://redmine.example/projects/private/wiki/Hidden"', download.text)
                text = "{{recent_pages(project=private)}}\n\n{{recent_pages(project=Internal)}}"
                preview = await client.post(root + "abc/preview", headers=key, json={"text": text})
                self.assertEqual(1, preview.text.count(">Hidden</a>"))
                self.assertNotIn("Private", preview.text)
                self.db.executescript("DELETE FROM member_roles WHERE member_id=5;")
                denied = await client.get(root + "abc", headers=key)
                self.assertIn(">abc</a>", denied.text)
                self.assertNotIn("Hidden", denied.text)
                denied = await client.post(root + "abc/preview", headers=oauth, json={"text": text})
                self.assertNotIn("Hidden", denied.text)
                self.assertNotIn("recent-pages", denied.text)

    async def test_wiki_recent_pages_relative_times_and_subsecond_order(self):
        _, key = self._wiki_export_credentials()
        path = "/projects/1/wiki/abc/preview"
        with self.db:
            self.db.execute("UPDATE wiki_contents SET updated_on='2026-01-08 11:59:59.999999' WHERE page_id=1")
            self.db.execute("UPDATE wiki_contents SET updated_on='2026-01-08 11:59:59.999998' WHERE page_id=2")
        with patch("python_core_wiki_recent.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 1, 8, 12, tzinfo=UTC)
            async with self._editor_client() as client:
                query = {"text": "{{recent_pages(time=true, limit=1)}}"}
                result = await client.post(path, headers=key, json=query)
                self.assertIn("Start &amp; &quot;help&quot;", result.text)
                self.assertIn("(less than a minute)", result.text)
                self.assertNotIn(">abc</a>", result.text)
                with self.db:
                    self.db.execute("UPDATE wiki_contents SET updated_on='2026-01-08 11:59:30' WHERE page_id=1")
                    self.db.execute("UPDATE wiki_contents SET updated_on='2026-01-06 18:00:00' WHERE page_id=2")
                result = await client.post(path, headers=key, json={"text": "{{recent_pages(time=true)}}"})
                self.assertIn("(1 minute)", result.text)
                self.assertIn("(2 days)", result.text)
                with self.db:
                    self.db.execute("UPDATE wiki_contents SET updated_on='2025-12-08 12:00:00' WHERE page_id=1")
                    self.db.execute("UPDATE wiki_contents SET updated_on='2024-01-08 12:00:00' WHERE page_id=2")
                query = {"text": "{{recent_pages(days=731, time=true)}}"}
                result = await client.post(path, headers=key, json=query)
                self.assertIn("(about 1 month)", result.text)
                self.assertIn("(about 2 years)", result.text)

    async def test_wiki_recent_pages_limits_and_empty_lists(self):
        _, key = self._wiki_export_credentials()
        path = "/projects/1/wiki/abc/preview"
        with self.db:
            self.db.executemany("INSERT INTO wiki_pages(id,wiki_id,title) VALUES(?,1,?)",
                                ((i, f"Item_{i}") for i in range(10, 270)))
            self.db.execute("INSERT INTO wiki_contents(page_id,version,updated_on) "
                            "SELECT id,1,'2026-01-07 00:00:00' FROM wiki_pages WHERE id>=10")
        with patch("python_core_wiki_recent.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 1, 8, tzinfo=UTC)
            async with self._editor_client() as client:
                full = await client.post(path, headers=key, json={"text": "{{recent_pages}}"})
                self.assertEqual(503, full.status_code)
                sample = "{{recent_pages(limit=2)}}\n\n~~~\n{{recent_pages}}\n~~~"
                short = await client.post(path, headers=key, json={"text": sample})
                self.assertIn(">Item 269</a>", short.text)
                self.assertIn(">Item 268</a>", short.text)
                self.assertNotIn(">Item 267</a>", short.text)
                self.assertIn("<code>{{recent_pages}}", short.text)
                for raw in ("limit=0", "days=0", "days=-1"):
                    empty = await client.post(path, headers=key, json={"text": "{{recent_pages(" + raw + ")}}"})
                    self.assertIn('<ul class="recent-pages"></ul>', empty.text)
                many = {"text": "{{recent_pages(limit=200)}}\n\n" * 800}
                self.assertEqual(503, (await client.post(path, headers=key, json=many)).status_code)

    async def test_wiki_child_pages_depth_order_history_preview_and_exports(self):
        oauth, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/"
        source = "{{child_pages}}\n\n## Instructions\n\n!{{child_pages}}\n\n~~~\n{{child_pages}}\n~~~"
        self.db.executescript("""
            INSERT INTO wiki_pages(id,wiki_id,title,parent_id,created_on) VALUES
                (4,1,'Z_guide',2,'2025-03-02'),(5,1,'A_guide',2,'2025-03-02'),
                (6,1,'日本_&_"notes"',5,'2025-03-03'),(7,2,'Foreign',2,'2025-03-02');
            INSERT INTO wiki_contents(page_id,version,text,updated_on)
                SELECT id,1,'Details','2025-03-04' FROM wiki_pages WHERE id>=4;
            UPDATE wiki_content_versions SET data='{{child_pages(parent=1, depth=1)}}' WHERE version=2;
        """)
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
        async with self._editor_client() as client:
            view = await client.get(root + "abc", headers=oauth)
            self.assertEqual(200, view.status_code)
            self.assertIn('href="/projects/cookbook/wiki/A_guide">A guide</a><ul class="pages-hierarchy">', view.text)
            self.assertLess(view.text.index("日本 &amp; &quot;notes&quot;"), view.text.index(">Z guide</a>"))
            self.assertNotIn("Foreign", view.text)
            self.assertEqual(2, view.text.count("{{child_pages}}"))
            self.assertIn("<p>{{child_pages}}</p>", view.text)
            self.assertNotIn("!{{", view.text)
            old = await client.get(root + "abc/2", headers=key)
            self.assertIn('href="/projects/cookbook/wiki/abc">abc</a>', old.text)
            self.assertIn(">Z guide</a>", old.text)
            self.assertNotIn("日本", old.text)
            single = await client.get(root + "abc.html", headers=key)
            self.assertIn('href="A_guide.html">A guide</a>', single.text)
            combined = await client.get(root + "export.html", headers=oauth)
            self.assertEqual(2, combined.text.count('href="#A_guide">A guide</a>'))
            self.assertIn('<a name="A_guide"></a>', combined.text)
            self.assertEqual(200, (await client.get(root + "export.pdf", headers=oauth)).status_code)
            self.assertEqual(source, (await client.get(root + "abc.txt", headers=key)).text)
            self.db.executescript("INSERT INTO settings VALUES('text_formatting','textile');")
            text = '{{CHILD_PAGES("A guide", parent=1, depth="1")}}\n\n@{{child_pages}}@'
            preview = await client.post(root + "New/preview", json={"text": text}, headers=key)
            self.assertIn(">A guide</a>", preview.text)
            self.assertIn("日本 &amp;", preview.text)
            self.assertIn('<code>{{child_pages}}</code>', preview.text)
            self.assertNotIn("Z guide", preview.text)
            new = await client.post(root + "New/preview", json={"text": "{{child_pages}}"}, headers=key)
            self.assertIn("can be called from wiki pages only", new.text)

    async def test_wiki_child_pages_require_visible_destinations_including_redirects(self):
        oauth, key = self._wiki_export_credentials()
        path = "/projects/1/wiki/abc/preview"
        self.db.executescript("""
            INSERT INTO wiki_pages(id,wiki_id,title,parent_id) VALUES(4,2,'Restricted_child',3);
            INSERT INTO wiki_contents(page_id,version,text) VALUES(4,1,'Private contents');
        """)
        source = {"text": "{{child_pages(Internal:Hidden)}}\n\n{{child_pages(private:)}}\n\n"
                          "{{child_pages(Moved)}}\n\n{{child_pages(Missing)}}"}
        async with self._editor_client() as client:
            unavailable = await client.post(path, headers=key, json=source)
            self.assertEqual(4, unavailable.text.count("Page not found"))
            self.assertNotIn("Restricted", unavailable.text)
            self.db.executescript("INSERT INTO enabled_modules(project_id,name) VALUES(2,'wiki');")
            visible = await client.post(path, headers=key, json=source)
            link = 'href="/projects/private/wiki/Restricted_child">Restricted child</a>'
            self.assertEqual(3, visible.text.count(link))
            self.assertNotIn("Private contents", visible.text)
            limited = await client.post(path, headers=oauth, json=source)
            self.assertEqual(2, limited.text.count(link))
            self.assertEqual(2, limited.text.count("Page not found"))
            self.db.executescript("DELETE FROM member_roles WHERE member_id=5;")
            denied = await client.post(path, headers=key, json=source)
            self.assertEqual(4, denied.text.count("Page not found"))
            self.assertNotIn("Restricted", denied.text)

    async def test_wiki_child_pages_bound_traversal_and_output(self):
        _, key = self._wiki_export_credentials()
        path = "/projects/1/wiki/abc"
        async with self._editor_client() as client:
            self.db.executescript("""
                UPDATE wiki_pages SET parent_id=2 WHERE id=1;
                UPDATE wiki_contents SET text='{{child_pages(depth=0)}}' WHERE page_id=2;
            """)
            self.assertEqual(503, (await client.get(path, headers=key)).status_code)
            code = chr(96) + "{{child_pages}}" + chr(96)
            literal = await client.post(path + "/preview", headers=key, json={"text": code})
            self.assertIn("<code>{{child_pages}}</code>", literal.text)
            self.assertEqual("{{child_pages(depth=0)}}", (await client.get(path + ".txt", headers=key)).text)
            self.db.executescript("UPDATE wiki_pages SET parent_id=NULL WHERE id=1;")
            empty = await client.get(path, headers=key)
            self.assertEqual(200, empty.status_code)
            self.assertNotIn("{{child_pages", empty.text)
            with self.db:
                self.db.execute("INSERT INTO wiki_pages(id,wiki_id,parent_id,title) VALUES(4,1,2,'First')")
                self.db.executemany("INSERT INTO wiki_pages(id,wiki_id,parent_id,title) VALUES(?,1,4,?)",
                                    ((i, f"Child_{i}") for i in range(5, 260)))
            self.assertEqual(503, (await client.get(path, headers=key)).status_code)
            example = "{{child_pages(depth=1)}}\n\n~~~\n{{child_pages}}\n~~~"
            shallow = await client.post(path + "/preview", headers=key, json={"text": example})
            self.assertEqual(200, shallow.status_code)
            self.assertIn(">First</a>", shallow.text)
            self.assertIn("<code>{{child_pages}}", shallow.text)
            self.assertNotIn("Child 5", shallow.text)
            self.db.executescript("DELETE FROM wiki_pages WHERE id>200;")
            many = {"text": "{{child_pages}}\n\n" * 800}
            self.assertEqual(503, (await client.post(path + "/preview", headers=key, json=many)).status_code)

    async def test_wiki_toc_links_match_page_headings_and_export_scope(self):
        oauth, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/"
        source = ("# Guide\n\n{{>TOC}}\n\n### 日本 **語** & [[abc|Next]]\n\n## Setup\n\n## Setup\n\n"
                  "#### Detail\n\n##### Hidden\n\n###### End\n\nInline {{toc}}\n\n~~~\n{{toc}}\n~~~")
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (source,))
            self.db.execute("UPDATE wiki_contents SET text='# Setup' WHERE page_id=1")
        async with self._editor_client() as client:
            for suffix in ("abc", "abc.html", "export.html"):
                response = await client.get(root + suffix, headers=oauth)
                self.assertEqual(200, response.status_code)
                prefix = "abc_" if suffix == "export.html" else ""
                self.assertEqual(1, response.text.count('<ul class="toc right">'))
                table = response.text.split('<ul class="toc right">')[1].split("<h3")[0]
                self.assertEqual(5, table.count("<a href="))
                self.assertIn(f'<ul><li><ul><li><a href="#{prefix}日本-語-Next">日本 語 &amp; Next</a>', table)
                self.assertNotIn("Hidden", table)
                for name in ("Guide", "日本-語-Next", "Setup", "Setup-2", "Detail", "Hidden", "End"):
                    self.assertEqual(1, response.text.count(f'id="{prefix}{name}"'))
                    self.assertIn(f'class="wiki-anchor" href="#{prefix}{name}"', response.text)
                self.assertEqual(2, response.text.count("{{toc}}"))
                if suffix == "abc":
                    self.assertIn("edit?section=4", response.text)
            self.assertEqual(source, (await client.get(root + "abc.txt", headers=key)).text)
            self.assertEqual(200, (await client.get(root + "export.pdf", headers=key)).status_code)
            self.db.executescript("INSERT INTO settings VALUES('text_formatting','textile');")
            old = "{{<toc}}\n\nh2. Old\n\nh2. Old"
            with self.db:
                self.db.execute("UPDATE wiki_content_versions SET data=? WHERE version=2", (old,))
            revision = await client.get(root + "abc/2", headers=key)
            self.assertIn('<ul class="toc left">', revision.text)
            self.assertIn('<a href="#Old-2">Old</a>', revision.text)
            self.assertNotIn("edit?section=", revision.text)

    async def test_wiki_toc_combined_export_keeps_page_and_section_destinations_distinct(self):
        _, key = self._wiki_export_credentials()
        with self.db:
            self.db.execute("UPDATE wiki_pages SET title='abc_Setup' WHERE id=1")
            self.db.execute("UPDATE wiki_contents SET text='[[abc#Setup|Heading]]' WHERE page_id=1")
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2",
                            ("# Setup\n\n{{toc}}\n\n[[abc Setup|Page]]\n\n[[#Setup|Local]]",))
        async with self._editor_client() as client:
            combined = await client.get("/projects/1/wiki/export.html", headers=key)
            self.assertEqual(200, combined.status_code)
            self.assertIn('<a name="abc_Setup"></a>', combined.text)
            self.assertIn('href="#abc_Setup">Page</a>', combined.text)
            self.assertIn('id="abc_Setup-2"', combined.text)
            for label in ("Heading", "Local", "Setup"):
                self.assertIn(f'href="#abc_Setup-2">{label}</a>', combined.text)
            self.assertNotIn("data-wiki-section", combined.text)

    async def test_wiki_toc_preview_handles_multiple_tables_collisions_and_limits(self):
        oauth, key = self._wiki_export_credentials()
        path = "/projects/1/wiki/abc/preview"
        async with self._editor_client() as client:
            source = ("{{toc}}\n\n[[#preview|Jump]]\n\n## preview\n\n# Name\n\n# Name\n\n# Name-2\n\n# !!!\n\n"
                      "# <test> \"quoted\"\n\n{{<toc}}\n\n" + chr(96) + "{{toc}}" + chr(96))
            result = await client.post(path, headers=key, json={"text": source})
            self.assertIn('<ul class="toc">', result.text)
            self.assertIn('<ul class="toc left">', result.text)
            self.assertIn('<code>{{toc}}</code>', result.text)
            self.assertNotIn("<test>", result.text)
            self.assertIn('class="wiki-page" href="#preview-2">Jump</a>', result.text)
            for name in ("preview-2", "Name", "Name-2", "Name-2-2", "heading", "test-quoted"):
                self.assertEqual(1, result.text.count(f'id="{name}"'))
                self.assertEqual(2, result.text.count(f'<a href="#{name}">'))
            empty = await client.post(path, headers=oauth, json={"text": "{{toc}}\n\n##### Deep"})
            self.assertNotIn("{{toc}}", empty.text)
            self.assertNotIn('class="toc"', empty.text)
            self.assertIn('href="#Deep"', empty.text)
            oversized = "{{toc}}\n\n" * 300 + "# Long heading\n\n" * 700
            self.assertEqual(503, (await client.post(path, headers=key, json={"text": oversized})).status_code)

    async def test_wiki_views_render_links_headings_and_pdfs(self):
        oauth, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/"
        with self.db:
            text = "# Setup\n\n[[Other page#Read this|Next]]\n\n<script>bad</script>\n\n" + chr(96) + "[[Code]]" + chr(96)
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (text,))
            self.db.execute("UPDATE wiki_pages SET title='Other_page' WHERE id=1")
            self.db.execute("UPDATE wiki_contents SET text='# Read this' WHERE page_id=1")
        async with self._account_client(wiki_mode="oauth+api-key") as client:
            single = await client.get(root + "abc.html", headers=oauth)
            self.assertIn('href="Other_page.html#Read-this"', single.text)
            self.assertIn('<code>[[Code]]</code>', single.text)
            self.assertNotIn("<script>", single.text)
            self.assertIn('filename="abc.html"', single.headers["content-disposition"])
            live = await client.get(root + "abc", headers=key)
            self.assertNotIn("content-disposition", live.headers)
            self.assertIn('href="/projects/cookbook/wiki/Other_page#Read-this"', live.text)
            self.assertIn('href="/projects/cookbook/wiki/abc/history"', live.text)
            with self.db:
                self.db.execute("UPDATE wiki_contents SET text='[[OTHER PAGE#Read this|Next]]' WHERE page_id=2")
            full = await client.get(root + "export", headers=key)
            self.assertIn('href="#Other_page_Read-this"', full.text)
            self.assertIn('id="Other_page_Read-this"', full.text)
            with self.db:
                self.db.execute("UPDATE wiki_contents SET text='# Other page' WHERE page_id=1")
            dedup = await client.get(root + "export.html", headers=key)
            self.assertEqual(1, dedup.text.count('>Other page<a class="wiki-anchor"'))
            self.assertNotIn("<h2>Other page</h2>", dedup.text)
            self.assertNotIn("Private", full.text)
            self.db.executescript("INSERT INTO settings VALUES('text_formatting','textile');")
            with self.db:
                self.db.execute("UPDATE wiki_content_versions SET data='h1. Old title' WHERE version=2")
            old = await client.get(root + "abc/2.html", headers=key)
            self.assertIn('<h1 id="Old-title">Old title<a class="wiki-anchor" href="#Old-title" aria-label="Link to Old title"></a></h1>', old.text)
            for path, name in (("export.pdf", "cookbook.pdf"), ("abc/2.pdf", "abc.pdf")):
                result = await client.get(root + path, headers=oauth)
                self.assertEqual(200, result.status_code)
                self.assertEqual("application/pdf", result.headers["content-type"])
                self.assertTrue(result.content.startswith(b"%PDF-"))
                self.assertIn(f'attachment; filename="{name}"', result.headers["content-disposition"])

    async def test_wiki_views_reject_invalid_hierarchies_and_excess_output(self):
        _, key = self._wiki_export_credentials()
        root = "/projects/1/wiki/"
        async with self._account_client(wiki_mode="oauth+api-key") as client:
            with self.db:
                self.db.execute("UPDATE wiki_pages SET parent_id=2 WHERE id=1")
            self.assertEqual(503, (await client.get(root + "index", headers=key)).status_code)
            self.assertEqual(503, (await client.get(root + "export", headers=key)).status_code)
            with self.db:
                self.db.execute("UPDATE wiki_pages SET parent_id=NULL WHERE id=1")
                self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", ("x" * 49153,))
            self.assertEqual(503, (await client.get(root + "export.zip", headers=key)).status_code)
            self.assertEqual(200, (await client.get(root + "date_index", headers=key)).status_code)
            with self.db:
                self.db.execute("UPDATE wiki_contents SET text='Hello' WHERE page_id=2")
                self.db.execute("INSERT INTO settings VALUES('text_formatting','unsupported')")
            self.assertEqual(503, (await client.get(root + "export.html", headers=key)).status_code)

    async def test_wiki_history_requires_credentials_and_both_grants(self):
        oauth, key, _ = self._wiki_credentials()
        root = "/projects/1/wiki/abc/"
        async with self._account_client() as client:
            self.assertEqual(404, (await client.get(root + "history", headers=key)).status_code)
        async with self._account_client(wiki_mode="oauth+api-key", wiki_write_mode="oauth+api-key",
                                        wiki_action_mode="oauth+api-key") as client:
            for action in ("history", "diff.json", "3/annotate.xml"):
                self.assertEqual(401, (await client.get(root + action)).status_code)
                self.assertEqual(405, (await client.delete(root + action, headers=key)).status_code)
                self.assertEqual(200, (await client.get(root + action, headers=oauth)).status_code)
            invalid = {"X-Redmine-API-Key": secrets.token_hex(20)}
            self.assertEqual(401, (await client.get(root + "history", headers=invalid)).status_code)
            moved = await client.get("/projects/1/wiki/Old/3/diff.xml?version_from=2", headers=key)
            self.assertEqual(302, moved.status_code)
            self.assertEqual("https://redmine.example/projects/cookbook/wiki/abc/3/diff", moved.headers["location"])
            for action in ("3/history", "annotate", "diff/3", "1/diff", "1/annotate", "diff?version_from=9"):
                self.assertEqual(404, (await client.get(root + action, headers=key)).status_code, action)
            for action in ("history?include=attachments", "3/diff?version=2", "diff?version=x",
                           "diff?version_from=1&version_from=2", "3/annotate?version_from=1"):
                self.assertEqual(400, (await client.get(root + action, headers=key)).status_code, action)
            for scope in ("view_wiki_pages", "view_wiki_edits"):
                self.db.executescript(f"UPDATE oauth_access_tokens SET scopes='{scope}';")
                for action in ("history.xml", "diff", "3/annotate.json"):
                    self.assertEqual(403, (await client.get(root + action, headers=oauth)).status_code)
            self.db.executescript("UPDATE roles SET permissions='---\n- :view_wiki_pages\n' WHERE id IN (8,9);")
            self.assertEqual(403, (await client.get(root + "history", headers=key)).status_code)

    async def test_wiki_history_pagination_metadata_html_and_xml(self):
        oauth, key, _ = self._wiki_credentials()
        root = "/projects/1/wiki/abc/history"
        self.db.executescript("UPDATE wiki_content_versions SET comments='<b>&', compression='bad' WHERE version=3;")
        async with self._account_client(wiki_mode="oauth+api-key") as client:
            result = await client.get(root + ".json?limit=1", headers=oauth)
            self.assertEqual("private, no-store", result.headers["cache-control"])
            data = result.json()["wiki_history"]
            self.assertEqual((2, 0, 1), (data["total_count"], data["offset"], data["limit"]))
            self.assertEqual([3], [r["version"] for r in data["revisions"]])
            self.assertEqual(21, data["revisions"][0]["author"]["id"])
            self.assertNotIn("text", data["revisions"][0])
            second = await client.get(root + ".xml?limit=1&page=2", headers={**key, "X-Redmine-Nometa": "1"})
            xml = ElementTree.fromstring(second.content)
            self.assertIsNone(xml.find("total_count"))
            self.assertEqual("2", xml.findtext("revisions/revision/version"))
            self.assertEqual("Saved", xml.findtext("revisions/revision/comments"))
            self.assertIsNone(xml.find("revisions/revision/author"))
            html = await client.get(root + "?limit=1", headers=key)
            self.assertIn("text/html", html.headers["content-type"])
            self.assertIn("&lt;b&gt;&amp;", html.text)
            self.assertIn('href="3/annotate"', html.text)
            self.assertIn('href="?offset=1&amp;limit=1"', html.text)
            head = await client.head(root + "?limit=1", headers=key)
            self.assertEqual(b"", head.content)
            self.assertEqual(str(len(html.content)), head.headers["content-length"])

    async def test_wiki_history_diff_and_annotate_use_available_stored_revisions(self):
        oauth, key, _ = self._wiki_credentials()
        root = "/projects/1/wiki/abc/"
        with self.db:
            self.db.execute("UPDATE wiki_content_versions SET version=5, data=?, compression='gzip' WHERE version=3",
                            (zlib.compress(b"Shared\r\n<New> & now\r\n"),))
            self.db.execute("UPDATE wiki_content_versions SET data='Shared\nOld',author_id=21 WHERE version=2")
            self.db.execute("UPDATE wiki_contents SET version=5 WHERE page_id=2")
        async with self._account_client(wiki_mode="oauth+api-key") as client:
            diff = (await client.get(root + "diff.json", headers=oauth)).json()["wiki_diff"]
            self.assertEqual((2, 5), (diff["version_from"], diff["version"]))
            self.assertIn("&lt;New&gt; &amp; now", diff["html"])
            self.assertIn('<span class="diff_out">', diff["html"])
            self.assertNotIn("Current", diff["html"])
            reversed_diff = await client.get(root + "2/diff.xml?version_from=5", headers=key)
            self.assertEqual(diff["html"], ElementTree.fromstring(reversed_diff.content).findtext("html"))
            self.assertIn(diff["html"], (await client.get(root + "diff?version=5", headers=key)).text)
            lines = (await client.get(root + "5/annotate.json", headers=key)).json()["wiki_annotate"]["lines"]
            self.assertEqual({"line": 1, "version": 2, "text": "Shared"}, lines[0])
            self.assertEqual((2, 5, 21), (lines[1]["line"], lines[1]["version"], lines[1]["author"]["id"]))
            html = (await client.get(root + "5/annotate", headers=key)).text
            self.assertIn("&lt;New&gt; &amp; now", html)
            self.assertNotIn("<New>", html)
            self.assertEqual(404, (await client.get(root + "3/annotate", headers=key)).status_code)
            self.assertEqual(404, (await client.get(root + "2/diff", headers=key)).status_code)

    async def test_wiki_history_bounds_across_pages_and_annotation_batches(self):
        _, key, _ = self._wiki_credentials()
        root = "/projects/1/wiki/abc/"
        async with self._account_client(wiki_mode="oauth+api-key") as client:
            with self.db:
                self.db.execute("INSERT INTO wiki_content_versions SELECT * FROM wiki_content_versions WHERE version=3")
            for action in ("history.json?limit=1", "3/annotate", "diff"):
                self.assertEqual(503, (await client.get(root + action, headers=key)).status_code)
            with self.db:
                self.db.execute("DELETE FROM wiki_content_versions")
                self.db.executemany("INSERT INTO wiki_content_versions VALUES(12,2,?,'Shared','',21,NULL,NULL)",
                                    [(i,) for i in range(1, 258)])
            lines = (await client.get(root + "256/annotate.json", headers=key)).json()["wiki_annotate"]["lines"]
            self.assertEqual((1, 21), (lines[0]["version"], lines[0]["author"]["id"]))
            self.assertEqual(503, (await client.get(root + "257/annotate", headers=key)).status_code)
            with self.db:
                self.db.execute("UPDATE wiki_content_versions SET data=? WHERE version<=22", ("a" * 49152,))
            self.assertEqual(503, (await client.get(root + "22/annotate", headers=key)).status_code)
            with self.db:
                self.db.execute("UPDATE wiki_content_versions SET data='Changed' WHERE version=257")
            recent = await client.get(root + "257/annotate.json", headers=key)
            self.assertEqual(257, recent.json()["wiki_annotate"]["lines"][0]["version"])

    async def test_wiki_history_rejects_excessive_or_invalid_revisions(self):
        _, key, _ = self._wiki_credentials()
        root = "/projects/1/wiki/abc/"
        async with self._account_client(wiki_mode="oauth+api-key") as client:
            for data in (b"broken", zlib.compress(b"x" * 49153), zlib.compress(b"x") + b"tail"):
                with self.db:
                    self.db.execute("UPDATE wiki_content_versions SET data=?,compression='gzip' WHERE version=3", (data,))
                for action in ("diff", "3/annotate"):
                    self.assertEqual(503, (await client.get(root + action, headers=key)).status_code)
            with self.db:
                self.db.execute("UPDATE wiki_content_versions SET data=?,compression='' WHERE version=3",
                                ("x\n" * 4097,))
            self.assertEqual(503, (await client.get(root + "3/annotate", headers=key)).status_code)
            with self.db:
                for v in (2, 3):
                    self.db.execute("UPDATE wiki_content_versions SET data=? WHERE version=?",
                                    (f"{v} " + "x " * 501 + str(v), v))
            self.assertEqual(503, (await client.get(root + "diff", headers=key)).status_code)

    async def test_wiki_actions_rename_permissions_placement_and_aliases(self):
        oauth, key, _ = self._wiki_move_credentials()
        path = "/projects/1/wiki/abc/rename"
        attrs = {"wiki_page": {"title": "New guide", "wiki_id": 2}}
        async with self._account_client(wiki_write_mode="oauth+api-key") as client:
            self.assertEqual(404, (await client.post(path, headers=key, json=attrs)).status_code)
        async with self._account_client(wiki_action_mode="oauth+api-key") as client:
            self.assertEqual(401, (await client.post(path, json=attrs)).status_code)
            self.assertEqual(405, (await client.delete(path, headers=key)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='edit_wiki_pages';")
            self.assertEqual(403, (await client.post(path, headers=oauth, json=attrs)).status_code)
            self.db.executescript("""
                UPDATE oauth_access_tokens SET scopes='manage_wiki';
                UPDATE wikis SET start_page='Other' WHERE id=1;
            """)
            # A Wiki manager can designate a start page without being allowed to move it.
            form = {"wiki_page[title]": "Other name", "wiki_page[wiki_id]": "2", "wiki_page[is_start_page]": "1"}
            result = await client.post(path, headers=oauth, data=form)
            self.assertEqual(302, result.status_code)
            self.assertEqual("https://redmine.example/projects/cookbook/wiki/abc", result.headers["location"])
            self.assertEqual(("abc",), self.db.execute("SELECT start_page FROM wikis WHERE id=1").fetchone())
            self.db.executescript("""
                UPDATE oauth_access_tokens SET scopes='rename_wiki_pages';
                UPDATE wiki_pages SET protected=1 WHERE id=2;
            """)
            self.assertEqual(403, (await client.post(path, headers=oauth, json=attrs)).status_code)
            self.db.executescript("UPDATE wiki_pages SET protected=0 WHERE id=2;")
            result = await client.post(path, headers=oauth, data=form)
            self.assertEqual(302, result.status_code)
            self.assertEqual("https://redmine.example/projects/private/wiki/Other_name", result.headers["location"])
            self.assertEqual(("Hidden",), self.db.execute("SELECT start_page FROM wikis WHERE id=2").fetchone())
            result = await client.post(path, headers=key, json=attrs)
            self.assertEqual(302, result.status_code)
            self.assertTrue(result.headers["location"].endswith("/wiki/Other_name/rename"))
            self.assertEqual((2, "Other_name", None), self.db.execute(
                "SELECT wiki_id,title,parent_id FROM wiki_pages WHERE id=2").fetchone())
            self.assertEqual([(1,), (2,)], self.db.execute(
                "SELECT project_id FROM python_webhook_deliveries ORDER BY id").fetchall())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_wiki_notifications").fetchone())

    async def test_wiki_actions_rename_conflicts_and_failed_callbacks_are_atomic(self):
        _, key, _ = self._wiki_move_credentials()
        path = "/projects/1/wiki/abc/rename"
        async with self._account_client(wiki_action_mode="oauth+api-key") as client:
            for attrs, status in (({"title": ""}, 422), ({"wiki_id": 2, "title": "Hidden"}, 422),
                                  ({"parent_id": 2}, 422), ({"parent_title": "Unknown"}, 422),
                                  ({"text": "No edit"}, 400), ({"uploads": []}, 400), ({}, 400)):
                response = await client.post(path, headers=key, json={"wiki_page": attrs})
                self.assertEqual(status, response.status_code, attrs)
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_webhook_deliveries").fetchone())
            self.db.executescript("DROP TABLE python_webhook_deliveries;")
            xml = b"<wiki_page><title>Manual</title><wiki_id>2</wiki_id><is_start_page>1</is_start_page></wiki_page>"
            headers = {**key, "Content-Type": "application/xml"}
            self.assertEqual(503, (await client.post(path, headers=headers, content=xml)).status_code)
            self.assertEqual((1, "abc", 1), self.db.execute(
                "SELECT wiki_id,title,parent_id FROM wiki_pages WHERE id=2").fetchone())
            self.assertEqual(("abc",), self.db.execute("SELECT redirects_to FROM wiki_redirects WHERE title='Old'").fetchone())
            self.assertEqual(("Hidden",), self.db.execute("SELECT start_page FROM wikis WHERE id=2").fetchone())
            webhooks.initialize(self.path)
            self.db.executescript("UPDATE member_roles SET role_id=8 WHERE member_id=5;")
            # As on Rails, an unauthorized Wiki target is ignored and other permitted fields still apply.
            result = await client.post(path, headers=headers, content=xml)
            self.assertEqual(302, result.status_code)
            self.assertTrue(result.headers["location"].endswith("/cookbook/wiki/Manual"))
            self.assertEqual(("Current", 3, "New"), self.db.execute(
                "SELECT text,version,comments FROM wiki_contents WHERE page_id=2").fetchone())

    async def test_wiki_actions_staged_files_are_bound_once_and_never_edit_content(self):
        oauth, key, root = self._wiki_credentials()
        path = "/projects/1/wiki/abc/add_attachment"
        async with self._account_client(wiki_action_mode="oauth+api-key", attachment_write_mode="oauth+api-key",
                                        files=root) as client:
            foreign = await self._binary(client, key, b"Other user")
            with self.db:
                self.db.execute("UPDATE attachments SET author_id=23 WHERE id=?", (foreign["id"],))
            ignored = await client.post(path, headers=key, json={"attachments": [{"token": foreign["token"]}]})
            self.assertEqual(302, ignored.status_code)
            self.assertEqual((None,), self.db.execute(
                "SELECT container_id FROM attachments WHERE id=?", (foreign["id"],)).fetchone())
            first = await self._binary(client, key, b"Report")
            second = await self._binary(client, key, b"Notes")
            invalid = {"attachments": [{"token": first["token"]}, {"token": second["token"], "invalid": 1}]}
            self.assertEqual(400, (await client.post(path, headers=key, json=invalid)).status_code)
            form = {"attachments[p0][token]": first["token"], "attachments[p0][description]": "  Report  ",
                    "attachments[p0][filename]": "manual.txt", "attachments[2][token]": "99999.abc",
                    "attachments[3][token]": "", "attachments[dummy][file]": ""}
            self.db.executescript("UPDATE wiki_pages SET protected=1 WHERE id=2;")
            self.assertEqual(403, (await client.post(path, headers=oauth, data=form)).status_code)
            self.db.executescript("UPDATE wiki_pages SET protected=0 WHERE id=2;")
            async with self._account_client(wiki_action_mode="oauth+api-key") as no_storage:
                self.assertEqual(503, (await no_storage.post(path, headers=key, data=form)).status_code)
            result = await client.post(path, headers=oauth, data=form)
            self.assertEqual(302, result.status_code)
            self.assertTrue(result.headers["location"].endswith("/wiki/abc"))
            self.assertEqual(("WikiPage", 2, "manual.txt", "Report"), self.db.execute(
                "SELECT container_type,container_id,filename,description FROM attachments WHERE id=?",
                (first["id"],)).fetchone())
            self.db.executescript("UPDATE wiki_pages SET title='Alternate' WHERE id=1;")
            other = "/projects/1/wiki/Alternate/add_attachment"
            batch = {"attachments": [{"token": second["token"]}]}
            results = await asyncio.gather(*(client.post(url, headers=key, json=batch) for url in (path, other)))
            self.assertEqual([302, 302], [result.status_code for result in results])
            owner = self.db.execute("SELECT container_id FROM attachments WHERE id=?", (second["id"],)).fetchone()[0]
            self.assertIn(owner, (1, 2))
            retry = await client.post(other if owner == 2 else path, headers=key, json=batch)
            self.assertEqual(302, retry.status_code)
            self.assertEqual((owner,), self.db.execute(
                "SELECT container_id FROM attachments WHERE id=?", (second["id"],)).fetchone())
            self.assertEqual(("Current", 3), self.db.execute("SELECT text,version FROM wiki_contents WHERE page_id=2").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_webhook_deliveries").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_wiki_notifications").fetchone())

    async def test_wiki_actions_rename_requires_page_visibility_to_remove_attachments(self):
        oauth, _, _ = self._wiki_credentials()
        self.db.executescript("UPDATE oauth_access_tokens SET scopes='rename_wiki_pages delete_wiki_pages_attachments';")
        async with self._account_client(wiki_action_mode="oauth") as client:
            attrs = {"wiki_page": {"title": "Renamed", "deleted_attachment_ids": [3]}}
            result = await client.post("/projects/1/wiki/abc/rename", headers=oauth, json=attrs)
            self.assertEqual(302, result.status_code)
            self.assertTrue(result.headers["location"].endswith("/wiki/Renamed"))
            self.assertEqual((2,), self.db.execute("SELECT container_id FROM attachments WHERE id=3").fetchone())

    async def test_wiki_actions_protected_move_requires_target_rights_to_remove_attachments(self):
        _, key, _ = self._wiki_move_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :protect_wiki_pages\n' WHERE id=8;
            UPDATE wiki_pages SET protected=1 WHERE id=2;
        """)
        async with self._account_client(wiki_action_mode="oauth+api-key") as client:
            data = {"wiki_page": {"wiki_id": 2, "deleted_attachment_ids": [3]}}
            result = await client.post("/projects/1/wiki/abc/rename", headers=key, json=data)
            self.assertEqual(302, result.status_code)
            self.assertEqual((2, 1), self.db.execute("SELECT wiki_id,protected FROM wiki_pages WHERE id=2").fetchone())
            self.assertEqual(("WikiPage", 2), self.db.execute(
                "SELECT container_type,container_id FROM attachments WHERE id=3").fetchone())

    async def test_wiki_actions_modes_permissions_and_redirects(self):
        oauth, key, _ = self._wiki_credentials()
        page = "/projects/1/wiki/abc"
        protect = page + "/protect"
        async with self._account_client(wiki_write_mode="oauth+api-key") as client:
            self.assertEqual(404, (await client.delete(page + "/2", headers=key)).status_code)
            self.assertEqual(405, (await client.delete(page + "/2.xml", headers=key)).status_code)
            self.assertEqual(404, (await client.post(protect, headers=key, data={"protected": "1"})).status_code)
        async with self._account_client(wiki_action_mode="oauth") as client:
            self.assertEqual(401, (await client.delete(page + "/2")).status_code)
            self.assertEqual(403, (await client.delete(page + "/2", headers=key)).status_code)
            self.assertEqual(403, (await client.delete(page + "/2", headers=oauth)).status_code)
        async with self._account_client(wiki_action_mode="oauth+api-key") as client:
            rejected = await client.put(page + "/2.json", headers=key)
            self.assertEqual(405, rejected.status_code)
            self.assertEqual("GET, HEAD, DELETE", rejected.headers["allow"])
            self.assertEqual(405, (await client.delete(protect, headers=key)).status_code)
            self.assertEqual(403, (await client.post(protect, headers=key, json={"protected": True})).status_code)
            self.db.executescript("UPDATE roles SET permissions=permissions || '- :protect_wiki_pages\n' WHERE id=9;")
            self.assertEqual(403, (await client.post(protect + "?protected=1", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='protect_wiki_pages';")
            result = await client.post(protect + "?protected=1", headers=oauth)
            self.assertEqual(302, result.status_code)
            self.assertEqual("https://redmine.example/projects/cookbook/wiki/abc", result.headers["location"])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='delete_wiki_pages';")
            self.assertEqual(403, (await client.delete(page + "/2.json", headers=oauth)).status_code)
            result = await client.delete("/projects/1/wiki/Old/2", headers=key)
            self.assertEqual(302, result.status_code)
            self.assertTrue(result.headers["location"].endswith("/wiki/abc/2"))
            result = await client.post("/projects/1/wiki/Old/protect", headers=key, data={"protected": "0"})
            self.assertEqual(302, result.status_code)
            self.assertTrue(result.headers["location"].endswith("/wiki/abc/protect"))
            self.assertEqual((1,), self.db.execute("SELECT protected FROM wiki_pages WHERE id=2").fetchone())
            result = await client.post(protect, headers=key, data={"protected": "0"})
            self.assertEqual(302, result.status_code)
            self.assertEqual((0,), self.db.execute("SELECT protected FROM wiki_pages WHERE id=2").fetchone())
            result = await client.post(protect, headers={**key, "Content-Type": "application/xml"},
                                       content=b"<protected>1</protected>")
            self.assertEqual(302, result.status_code)
            self.assertEqual((1,), self.db.execute("SELECT protected FROM wiki_pages WHERE id=2").fetchone())
            self.assertEqual((3,), self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_wiki_notifications").fetchone())

    async def test_wiki_actions_older_deletion_keeps_live_content_and_checks_last_page_links(self):
        _, key, _ = self._wiki_credentials()
        self.db.executescript("""
            DELETE FROM wiki_content_versions WHERE page_id=3;
            INSERT INTO wiki_content_versions VALUES(99,2,1,'Orphan','',21,NULL,'2025-02-01');
            DELETE FROM attachments WHERE container_type='WikiPage' AND container_id=2;
        """)
        async with self._account_client(wiki_mode="oauth+api-key", wiki_action_mode="oauth+api-key") as client:
            path = "/projects/1/wiki/abc/"
            self.assertEqual(200, (await client.get(path + "2", headers=key)).status_code)
            self.assertEqual(302, (await client.delete(path + "2", headers=key)).status_code)
            self.assertEqual(404, (await client.get(path + "2", headers=key)).status_code)
            self.assertEqual(("Current", 3), self.db.execute(
                "SELECT text,version FROM wiki_contents WHERE page_id=2").fetchone())
            self.assertEqual(503, (await client.delete(path + "3", headers=key)).status_code)
            self.assertEqual([(1,), (3,)], self.db.execute(
                "SELECT version FROM wiki_content_versions WHERE page_id=2 ORDER BY version").fetchall())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_webhook_deliveries").fetchone())

    async def test_wiki_actions_restore_revision_metadata_and_reuse_removed_version(self):
        oauth, key, _ = self._wiki_credentials()
        self.db.executescript("""
            DELETE FROM wiki_content_versions WHERE page_id=3;
            UPDATE oauth_access_tokens SET scopes='delete_wiki_pages view_wiki_pages view_wiki_edits';
        """)
        page = "/projects/1/wiki/abc"
        async with self._account_client(wiki_action_mode="oauth+api-key", wiki_write_mode="oauth+api-key",
                                        wiki_mode="oauth+api-key") as client:
            result = await client.delete(page + "/3.xml", headers=oauth)
            self.assertEqual(302, result.status_code)
            self.assertTrue(result.headers["location"].endswith("/wiki/abc/history"))
            self.assertEqual(("Previous", None, "Saved", 2, "2025-03-05"), self.db.execute(
                "SELECT text,author_id,comments,version,updated_on FROM wiki_contents WHERE page_id=2").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_webhook_deliveries").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_wiki_notifications").fetchone())
            self.assertEqual(404, (await client.get(page + "/3.json", headers=oauth)).status_code)
            result = await client.patch(page + ".json", headers=key, json={"wiki_page": {"version": 2, "text": "Reused"}})
            self.assertEqual(204, result.status_code)
            self.assertEqual("Reused", (await client.get(page + "/3.json", headers=oauth)).json()["wiki_page"]["text"])
            requests = [client.delete(page + "/2.json", headers=oauth) for _ in range(2)]
            self.assertEqual([302, 404], sorted(r.status_code for r in await asyncio.gather(*requests)))
            self.assertEqual(("Reused", 3), self.db.execute(
                "SELECT text,version FROM wiki_contents WHERE page_id=2").fetchone())
            self.assertEqual((1,), self.db.execute("SELECT count(*) FROM wiki_content_versions WHERE page_id=2").fetchone())

    async def test_wiki_actions_reject_invalid_input_and_roll_back_damaged_history(self):
        _, key, _ = self._wiki_credentials()
        page = "/projects/1/wiki/abc"
        async with self._account_client(wiki_action_mode="oauth+api-key") as client:
            for value in (None, "yes", 2, [], 1.0):
                response = await client.post(page + "/protect", headers=key, json={"protected": value})
                self.assertEqual(400, response.status_code)
            response = await client.post(page + "/protect?protected=0", headers=key, data={"protected": "1"})
            self.assertEqual(400, response.status_code)
            for suffix in ("/0", "/01", "/2?todo=destroy", "/9223372036854775808"):
                self.assertEqual(400, (await client.delete(page + suffix, headers=key)).status_code)
            self.assertEqual(400, (await client.request("DELETE", page + "/3", headers=key, content=b"x")).status_code)
            self.assertEqual(503, (await client.delete(page + "/3", headers=key)).status_code)
            self.db.executescript("""
                DELETE FROM wiki_content_versions WHERE page_id=3;
                INSERT INTO wiki_content_versions SELECT * FROM wiki_content_versions WHERE version=2;
            """)
            self.assertEqual(503, (await client.delete(page + "/3", headers=key)).status_code)
            self.db.executescript("""
                DELETE FROM wiki_content_versions WHERE rowid=(SELECT max(rowid) FROM wiki_content_versions);
                UPDATE wiki_content_versions SET compression='gzip',data=x'1234' WHERE version=2;
            """)
            self.assertEqual(503, (await client.delete(page + "/3", headers=key)).status_code)
            self.assertEqual(("Current", 3), self.db.execute(
                "SELECT text,version FROM wiki_contents WHERE page_id=2").fetchone())
            self.assertEqual([(2,), (3,)], self.db.execute(
                "SELECT version FROM wiki_content_versions ORDER BY version").fetchall())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_webhook_deliveries").fetchone())

    async def test_wiki_actions_final_revision_rolls_back_without_storage_or_webhooks(self):
        _, key, root = self._wiki_credentials()
        page = "/projects/1/wiki/Last"
        async with self._account_client(wiki_write_mode="oauth+api-key", wiki_action_mode="oauth+api-key",
                                        attachment_write_mode="oauth+api-key", files=root) as client:
            upload = await self._binary(client, key, b"Last revision")
            data = {"wiki_page": {"text": "Only", "uploads": [{"token": upload["token"]}]}}
            self.assertEqual(201, (await client.put(page + ".json", headers=key, json=data)).status_code)
            filename = self._disk_file(root, upload["id"])
            async with self._account_client(wiki_action_mode="oauth+api-key") as no_files:
                self.assertEqual(503, (await no_files.delete(page + "/1", headers=key)).status_code)
            self.assertEqual((1,), self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone())
            self.db.executescript("""
                INSERT INTO wiki_redirects(wiki_id,title,redirects_to_wiki_id,redirects_to) VALUES(1,'Former',1,'Last');
                DROP TABLE python_webhook_deliveries;
            """)
            self.assertEqual(503, (await client.delete(page + "/1", headers=key)).status_code)
            self.assertTrue(filename.exists())
            self.assertEqual((1,), self.db.execute("SELECT version FROM wiki_content_versions WHERE page_id=4").fetchone())
            webhooks.initialize(self.path)
            self.assertEqual(302, (await client.delete(page + "/1", headers=key)).status_code)
            self.assertFalse(filename.exists())
            self.assertIsNone(self.db.execute("SELECT 1 FROM wiki_pages WHERE title='Last'").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM wiki_redirects WHERE title='Former'").fetchone())
            self.assertEqual([("wiki_page.deleted",)], self.db.execute("SELECT event FROM python_webhook_deliveries").fetchall())

    async def test_wiki_sections_concurrent_edits_and_conflicts(self):
        oauth, key, _ = self._wiki_credentials()
        path = "/projects/1/wiki/abc.json"
        first, last = "# One\n\n## Child\n\n##1", "# Last"
        with self.db:
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", (first + "\n\n" + last,))
        async with self._account_client(wiki_mode="oauth+api-key", wiki_write_mode="oauth+api-key") as client:
            edits = await asyncio.gather(
                client.patch(path, headers=oauth, json={"section": 1, "section_hash": section_hash(first),
                                                        "content": {"version": 3, "text": "# Updated\n\n## Child"}}),
                client.put(path, headers=key, data={"section": "3", "section_hash": section_hash(last),
                                                    "wiki_page[version]": "3", "wiki_page[text]": "# Done"}))
            # Keep section numbers stable across the two concurrent edits.
            self.assertEqual([204, 204], [edit.status_code for edit in edits])
            page = (await client.get(path, headers=key)).json()["wiki_page"]
            self.assertEqual((5, "# Updated\n\n## Child\n\n# Done"), (page["version"], page["text"]))
            token = section_hash("# Done")
            edits = await asyncio.gather(*(client.patch(path, headers=oauth, json={
                "section": 3, "section_hash": token, "wiki_page": {"text": f"# Draft {n}"}}) for n in range(2)))
            self.assertEqual([204, 409], sorted(edit.status_code for edit in edits))
            self.assertEqual((6,), self.db.execute("SELECT version FROM wiki_contents WHERE page_id=2").fetchone())
            self.assertEqual((3,), self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone())
            old = await client.get("/projects/1/wiki/abc/5.json", headers=key)
            self.assertEqual(page["text"], old.json()["wiki_page"]["text"])

    async def test_wiki_sections_textile_form_xml_and_deletion(self):
        oauth, key, _ = self._wiki_credentials()
        path = "/projects/1/wiki/abc"
        section = "h2.\tSub\r\n\r\n<pre>\r\n\r\nh2. Hidden\r\n</pre>"
        with self.db:
            self.db.execute("INSERT INTO settings VALUES('text_formatting','textile')")
            self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2",
                            ("h1. Book\r\n\r\n" + section + "\r\n\r\nh2. End",))
        async with self._account_client(wiki_mode="oauth+api-key", wiki_write_mode="oauth+api-key") as client:
            edit = {"section": "2", "section_hash": section_hash(section), "content[text]": "h2. New",
                    "content[comments]": "Notes", "content[version]": "1"}
            response = await client.put(path + ".json", headers=key, data=edit)
            self.assertEqual(204, response.status_code)
            self.assertEqual(("h1. Book\n\nh2. New\n\nh2. End", "Notes", 4), self.db.execute(
                "SELECT text,comments,version FROM wiki_contents WHERE page_id=2").fetchone())
            headers = {**oauth, "Content-Type": "application/xml"}
            response = await client.patch(path + ".xml?section=2", headers=headers,
                                          content=b"<wiki_page><text/></wiki_page>")
            self.assertEqual(204, response.status_code)
            page = (await client.get(path + ".json", headers=key)).json()["wiki_page"]
            self.assertEqual("h1. Book\n\nh2. End", page["text"])
            response = await client.patch(path + ".json?section=1", headers=key, json={"wiki_page": {"text": " "}})
            self.assertEqual(422, response.status_code)

    async def test_wiki_sections_reject_invalid_edits_without_side_effects(self):
        oauth, key, _ = self._wiki_credentials()
        path = "/projects/1/wiki/abc.json"
        attrs = {"wiki_page": {"text": "Partial", "title": "Discarded"}}
        self.db.executescript("UPDATE wiki_contents SET text='# Start' WHERE page_id=2;")
        async with self._account_client(wiki_write_mode="oauth+api-key") as client:
            for query, extra, expected in (
                ("?section=1", {"section": 1}, 400), ("?section_hash=old", {}, 400),
                ("?section=1&section_hash=old", {"section_hash": "old"}, 400),
                ("?section=1", {"content": {"text": "Other"}}, 400),
                ("", {"section": True}, 400), ("", {"section": 0}, 400), ("", {"section_hash": []}, 400),
                ("?section=2", {}, 404), ("?section=2&section_hash=old", {}, 409),
                ("?section=1", {"section_hash": "old"}, 409),
            ):
                response = await client.patch(path + query, headers=key, json={**attrs, **extra})
                self.assertEqual(expected, response.status_code, (query, extra))
            create = await client.put("/projects/1/wiki/New_page.json?section=1", headers=oauth, json=attrs)
            self.assertEqual(404, create.status_code)
            self.db.executescript("INSERT INTO settings VALUES('text_formatting','none');")
            self.assertEqual(400, (await client.put(path + "?section=1", headers=key, json=attrs)).status_code)
            with self.db:
                self.db.execute("UPDATE settings SET value='common_mark' WHERE name='text_formatting'")
                self.db.execute("UPDATE wiki_contents SET text=? WHERE page_id=2", ("あ" * 16382 + "\n# X",))
            self.assertEqual(400, (await client.put(path + "?section=1", headers=key, json=attrs)).status_code)
            self.assertEqual(("abc", 3), self.db.execute(
                "SELECT title,version FROM wiki_pages JOIN wiki_contents ON page_id=wiki_pages.id WHERE page_id=2"
            ).fetchone())
            for table in ("python_wiki_notifications", "python_webhook_deliveries"):
                self.assertIsNone(self.db.execute(f"SELECT 1 FROM {table}").fetchone())

    async def test_wiki_writes_modes_protection_and_history(self):
        oauth, key, _ = self._wiki_credentials()
        path = "/projects/1/wiki/Notes.json"
        data = {"wiki_page": {"text": "Original", "parent_title": "abc"}}
        async with self._account_client(wiki_mode="oauth+api-key") as client:
            self.assertEqual(405, (await client.put(path, headers=key, json=data)).status_code)
        async with self._account_client(wiki_mode="oauth+api-key", wiki_write_mode="oauth+api-key") as client:
            self.assertEqual(401, (await client.put(path, json=data)).status_code)
            self.assertEqual(405, (await client.put("/projects/1/wiki/abc/2.xml", headers=key, json=data)).status_code)
            self.assertEqual(403, (await client.put("/projects/1/wiki/Sidebar.json", headers=key, json=data)).status_code)
            self.assertEqual(403, (await client.put("/projects/1/wiki/Moved.json", headers=key, json=data)).status_code)
            first = await client.put(path, headers=oauth, json=data)
            self.assertEqual(201, first.status_code)
            self.assertEqual({"title": "abc"}, first.json()["wiki_page"]["parent"])
            self.assertEqual(403, (await client.delete(path, headers=oauth)).status_code)
            xml = b"<wiki_page><text>Changed</text><version>1</version></wiki_page>"
            headers = {**key, "Content-Type": "application/xml"}
            self.assertEqual(204, (await client.patch(path, headers=headers, content=xml)).status_code)
            stale = {"wiki_page": {"text": "Stale", "version": 1, "title": "Discarded"}}
            self.assertEqual(409, (await client.put(path, headers=key, json=stale)).status_code)
            old = await client.get("/projects/1/wiki/Notes/1.json", headers=oauth)
            self.assertEqual("Original", old.json()["wiki_page"]["text"])
            self.assertEqual("Changed", (await client.get(path, headers=key)).json()["wiki_page"]["text"])
            self.assertEqual([(1, "gzip"), (2, "gzip")], self.db.execute(
                "SELECT version,compression FROM wiki_content_versions WHERE page_id=4 ORDER BY version").fetchall())
            self.db.executescript("UPDATE wiki_pages SET protected=1 WHERE id=4;")
            self.assertEqual(403, (await client.delete(path, headers=key)).status_code)
            self.db.executescript("UPDATE roles SET permissions=permissions || '- :protect_wiki_pages\n' WHERE id=9;")
            self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
            self.assertIsNone(self.db.execute("SELECT 1 FROM wiki_content_versions WHERE page_id=4").fetchone())

    async def test_wiki_writes_notifications_recheck_current_page_and_permissions(self):
        oauth, key, _ = self._wiki_credentials()
        path = "/projects/1/wiki/Delivery.json"
        self.db.executescript("""
            UPDATE members SET mail_notification=0 WHERE user_id=23;
            INSERT INTO watchers(watchable_type,watchable_id,user_id) VALUES('Wiki',1,22);
        """)
        async with self._account_client(wiki_write_mode="oauth+api-key") as client:
            result = await client.put(path, headers=oauth, data={"wiki_page[text]": "One"})
            self.assertEqual(201, result.status_code)
            _, message = wiki_mail.queue.claim(self.path)
            self.assertEqual("reader@example.test", message["To"])
            self.assertIn("/wiki/Delivery", message.get_body(("plain",)).get_content())
            self.db.executescript("UPDATE watchers SET watchable_type='WikiPage',watchable_id=4 WHERE watchable_type='Wiki';")
            self.assertEqual(204, (await client.patch(path, headers=key, json={"wiki_page": {"text": "Two"}})).status_code)
            with patch("python_core_webhook_http.post", return_value="sent") as send:
                self.assertEqual("skipped", webhooks.deliver_next(self.path, None))
                self.assertEqual("sent", webhooks.deliver_next(self.path, None))
                self.assertEqual("Two", json.loads(send.call_args.args[2])["data"]["wiki_page"]["text"])
                self.db.executescript("DELETE FROM watchers WHERE watchable_type='WikiPage';")
                self.assertIsNone(wiki_mail.queue.claim(self.path)[1])
                self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
                self.assertEqual(201, (await client.put(path, headers=key, json={"wiki_page": {"text": "Reused"}})).status_code)
                self.assertEqual("skipped", webhooks.deliver_next(self.path, None))
                self.db.executescript("UPDATE roles SET permissions='---\n- :use_webhooks\n' WHERE id IN (8,9);")
                self.assertEqual("skipped", webhooks.deliver_next(self.path, None))
                self.assertEqual(1, send.call_count)

    def _wiki_move_credentials(self):
        credentials = self._wiki_credentials()
        self.db.executescript("""
            INSERT INTO enabled_modules(project_id,name) VALUES(2,'wiki');
            UPDATE member_roles SET role_id=9 WHERE member_id=5;
            INSERT INTO member_roles VALUES(8,8,15,NULL);
            UPDATE members SET mail_notification=1 WHERE user_id=23;
            UPDATE oauth_access_tokens SET scopes=scopes || ' view_project rename_wiki_pages manage_wiki';
            INSERT INTO projects_webhooks VALUES(2,3);
        """)
        return credentials

    async def test_wiki_writes_move_to_private_project_and_recheck_queued_events(self):
        oauth, key, _ = self._wiki_move_credentials()
        old = "/projects/1/wiki/Guide.json"
        new = "/projects/2/wiki/Manual.json"
        data = {"wiki_page": {"text": "Moved", "title": "Manual", "wiki_id": 2, "version": 1}}
        async with self._account_client(wiki_mode="oauth+api-key", wiki_write_mode="oauth+api-key") as client:
            result = await client.put(old, headers=key, json={"wiki_page": {"text": "First", "parent_title": "abc"}})
            self.assertEqual(201, result.status_code)
            self.assertEqual(204, (await client.patch(old, headers=oauth, json=data)).status_code)
            self.assertEqual((2, None), self.db.execute("SELECT wiki_id,parent_id FROM wiki_pages WHERE id=4").fetchone())
            redirect = await client.get(old, headers=oauth)
            self.assertEqual(302, redirect.status_code)
            self.assertEqual("https://redmine.example/projects/private/wiki/Manual", redirect.headers["location"])
            original = await client.get("/projects/2/wiki/Manual/1.json", headers=key)
            self.assertEqual("First", original.json()["wiki_page"]["text"])
            self.assertEqual(2, (await client.get(new, headers=oauth)).json()["wiki_page"]["version"])
            self.assertIsNone(wiki_mail.queue.claim(self.path)[1])
            mail = wiki_mail.queue.claim(self.path)[1]
            self.assertIn("/projects/private/wiki/Manual", mail.get_body(("plain",)).get_content())
            with patch("python_core_webhook_http.post", return_value="sent") as send:
                self.assertEqual("skipped", webhooks.deliver_next(self.path, None))
                self.assertEqual("sent", webhooks.deliver_next(self.path, None))
                item = json.loads(send.call_args.args[2])["data"]["wiki_page"]
                self.assertEqual(2, item["project"]["id"])
                self.assertEqual("Manual", item["title"])
            self.db.executescript("UPDATE member_roles SET role_id=8 WHERE member_id=5;")
            edit = {"wiki_page": {"text": "Blocked", "version": 2}}
            self.assertEqual(403, (await client.put(old, headers=key, json=edit)).status_code)
            self.db.executescript("DELETE FROM member_roles WHERE member_id=5;")
            self.assertEqual(404, (await client.get(old, headers=key)).status_code)
            self.assertEqual(("Moved", 2), self.db.execute("SELECT text,version FROM wiki_contents WHERE page_id=4").fetchone())

    async def test_wiki_writes_move_needs_both_grants_and_oauth_scope(self):
        oauth, key, _ = self._wiki_move_credentials()
        path = "/projects/1/wiki/abc.json"
        data = {"wiki_page": {"text": "Current", "wiki_id": "2"}}
        state = "SELECT wiki_id,parent_id FROM wiki_pages WHERE id=2"
        async with self._account_client(wiki_write_mode="oauth+api-key") as client:
            for sql, headers in [
                ("UPDATE oauth_access_tokens SET scopes='edit_wiki_pages'", oauth),
                ("UPDATE member_roles SET role_id=8 WHERE member_id=5", key),
                ("UPDATE member_roles SET role_id=9 WHERE member_id=5; UPDATE projects SET status=5 WHERE id=2", key),
                ("UPDATE projects SET status=1 WHERE id=2; DELETE FROM enabled_modules WHERE project_id=2 AND name='wiki'", key),
                ("INSERT INTO enabled_modules(project_id,name) VALUES(2,'wiki'); "
                 "UPDATE roles SET permissions=permissions || '- :edit_wiki_pages\n' WHERE id=8; "
                 "DELETE FROM member_roles WHERE member_id=1 AND role_id=9", key),
            ]:
                self.db.executescript(sql)
                self.assertEqual(204, (await client.patch(path, headers=headers, json=data)).status_code)
                self.assertEqual((1, 1), self.db.execute(state).fetchone())
            self.db.executescript("INSERT INTO member_roles VALUES(1,9,16,NULL);")
            self.assertEqual(204, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertEqual((2, None), self.db.execute(state).fetchone())
            self.assertEqual([(2, "abc")], self.db.execute(
                "SELECT redirects_to_wiki_id,redirects_to FROM wiki_redirects WHERE title='Old'").fetchall())
            self.assertEqual((2,), self.db.execute("SELECT container_id FROM attachments WHERE id=3").fetchone())

    async def test_wiki_writes_move_rolls_back_tree_redirects_and_notifications(self):
        _, key, _ = self._wiki_move_credentials()
        path = "/projects/1/wiki/abc.json"
        data = {"wiki_page": {"text": "New", "version": 3, "wiki_id": 2, "title": "Start", "is_start_page": "1"}}
        self.db.executescript("""
            INSERT INTO wiki_pages(id,wiki_id,parent_id,title,created_on) VALUES(4,1,2,'Child','2025-01-01');
            INSERT INTO wiki_contents(id,page_id,version,text,updated_on) VALUES(14,4,1,'Subpage','2025-01-02');
            INSERT INTO wiki_redirects(wiki_id,title,redirects_to_wiki_id,redirects_to) VALUES(2,'Start',2,'Hidden');
            DROP TABLE python_webhook_deliveries;
        """)
        async with self._account_client(wiki_write_mode="oauth+api-key") as client:
            self.assertEqual(503, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertEqual([(1, 1), (1, 2)], self.db.execute(
                "SELECT wiki_id,parent_id FROM wiki_pages WHERE id IN (2,4) ORDER BY id").fetchall())
            self.assertEqual(("Hidden",), self.db.execute("SELECT start_page FROM wikis WHERE id=2").fetchone())
            self.assertEqual([(1, "abc"), (2, "Hidden")], self.db.execute(
                "SELECT redirects_to_wiki_id,redirects_to FROM wiki_redirects WHERE title IN ('Old','Start') ORDER BY title"
            ).fetchall())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_wiki_notifications").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM wiki_content_versions WHERE version=4").fetchone())
            webhooks.initialize(self.path)
            self.assertEqual(204, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertEqual([(2, None), (2, 2)], self.db.execute(
                "SELECT wiki_id,parent_id FROM wiki_pages WHERE id IN (2,4) ORDER BY id").fetchall())
            self.assertEqual([(2, 2), (2, 4)], self.db.execute(
                "SELECT project_id,wiki_page_id FROM python_webhook_deliveries ORDER BY id").fetchall())

    async def test_wiki_writes_move_checks_original_tree_and_whole_webhook_batch(self):
        _, key, _ = self._wiki_move_credentials()
        path = "/projects/1/wiki/abc.json"
        data = {"wiki_page": {"text": "Current", "wiki_id": 2}}
        state = "SELECT wiki_id,parent_id FROM wiki_pages WHERE id=2"
        self.db.executescript("""
            INSERT INTO wiki_pages(id,wiki_id,parent_id,title,created_on) VALUES(4,1,2,'Child','2025-01-01');
            INSERT INTO wiki_contents(id,page_id,version,text,updated_on) VALUES(14,4,1,'Subpage','2025-01-02');
            UPDATE wiki_pages SET parent_id=4 WHERE id=2;
        """)
        async with self._account_client(wiki_write_mode="oauth+api-key") as client:
            self.assertEqual(503, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertEqual((1, 4), self.db.execute(state).fetchone())
            self.db.executescript("UPDATE wiki_pages SET parent_id=1 WHERE id=2;")
            with self.db:
                self.db.executemany("INSERT INTO wiki_pages(id,wiki_id,parent_id,title) VALUES(?,1,2,?)",
                                    [(i, f"Child_{i}") for i in range(5, 260)])
            self.assertEqual(503, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertEqual((1, 1), self.db.execute(state).fetchone())
            self.db.executescript("DELETE FROM wiki_pages WHERE id>=5;")
            with patch("python_core_webhooks.MAX_ROWS", 1):
                self.assertEqual(503, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertEqual((1, 1), self.db.execute(state).fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_webhook_deliveries").fetchone())
            self.assertEqual(204, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertEqual((2, None), self.db.execute(state).fetchone())

    async def test_wiki_writes_tree_rename_reassign_and_cascade(self):
        _, key, _ = self._wiki_credentials()
        base = "/projects/1/wiki/"
        async with self._account_client(wiki_write_mode="oauth+api-key") as client:
            for title, parent in (("Root", None), ("Leaf", "Root"), ("Twig", "Leaf"), ("Other", None)):
                data = {"wiki_page": {"text": title, "parent_title": parent}}
                self.assertEqual(201, (await client.put(base + title + ".json", headers=key, json=data)).status_code)
            data = {"wiki_page": {"text": "Cycle", "parent_title": "Twig"}}
            self.assertEqual(422, (await client.patch(base + "Root.json", headers=key, json=data)).status_code)
            data = {"wiki_page": {"text": "Moved", "title": "New root", "is_start_page": "1"}}
            self.assertEqual(204, (await client.patch(base + "Root.json", headers=key, json=data)).status_code)
            self.assertEqual(("New_root",), self.db.execute("SELECT start_page FROM wikis WHERE id=1").fetchone())
            self.assertEqual(302, (await client.delete(base + "Root.json", headers=key)).status_code)
            path = base + "New_root.json?todo=reassign&reassign_to_id="
            self.assertEqual(400, (await client.delete(path + "6", headers=key)).status_code)
            self.assertEqual(204, (await client.delete(path + "7", headers=key)).status_code)
            self.assertEqual((7,), self.db.execute("SELECT parent_id FROM wiki_pages WHERE id=5").fetchone())
            self.db.executescript("UPDATE wiki_pages SET protected=1 WHERE id=6;")
            path = base + "Other.json?todo=destroy"
            self.assertEqual(403, (await client.delete(path, headers=key)).status_code)
            self.assertEqual((3,), self.db.execute("SELECT count(*) FROM wiki_pages WHERE id>=4").fetchone())
            self.db.executescript("UPDATE wiki_pages SET protected=0 WHERE id=6;")
            self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
            self.assertIsNone(self.db.execute("SELECT 1 FROM wiki_pages WHERE id>=4").fetchone())

    async def test_wiki_writes_plain_history_mentions_and_concurrent_edits(self):
        oauth, key, _ = self._wiki_credentials()
        self.db.executescript("""
            UPDATE members SET mail_notification=0 WHERE user_id=23;
            UPDATE settings SET value='' WHERE name='wiki_compression';
            ALTER TABLE python_webhook_deliveries DROP COLUMN wiki_page_id;
            ALTER TABLE python_webhook_deliveries DROP COLUMN wiki_snapshot;
        """)
        webhooks.initialize(self.path)
        path = "/projects/1/wiki/Plain.json"
        async with self._account_client(wiki_write_mode="oauth+api-key") as client:
            data = {"wiki_page": {"text": "Hi @other"}}
            self.assertEqual(201, (await client.put(path, headers=oauth, json=data)).status_code)
            webhooks.initialize(self.path)
            self.assertEqual((1,), self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone())
            self.assertEqual((b"Hi @other", ""), self.db.execute(
                "SELECT data,compression FROM wiki_content_versions WHERE page_id=4").fetchone())
            self.assertEqual("reader@example.test", wiki_mail.queue.claim(self.path)[1]["To"])
            edits = await asyncio.gather(*(client.patch(path, headers=key, json={
                "wiki_page": {"version": 1, "text": f"Change {number} @other"}}) for number in range(2)))
            self.assertEqual([204, 409], sorted(response.status_code for response in edits))
            self.assertIsNone(wiki_mail.queue.claim(self.path))
            self.assertEqual((2,), self.db.execute(
                "SELECT count(*) FROM wiki_content_versions WHERE page_id=4").fetchone())

    async def test_wiki_writes_uploads_and_rollback(self):
        _, key, root = self._wiki_credentials()
        path = "/projects/1/wiki/With_files.json"
        async with self._account_client(wiki_write_mode="oauth+api-key", attachment_write_mode="oauth+api-key",
                                        files=root) as client:
            upload = await self._binary(client, key, b"Wiki content")
            data = {"wiki_page": {"text": "Files", "uploads": [{"token": upload["token"]}]}}
            self.db.executescript("DROP TABLE python_webhook_deliveries;")
            self.assertEqual(503, (await client.put(path, headers=key, json=data)).status_code)
            self.assertIsNone(self.db.execute("SELECT 1 FROM wiki_pages WHERE title='With_files'").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_wiki_notifications").fetchone())
            webhooks.initialize(self.path)
            result = await client.put(path + "?include=attachments", headers=key, json=data)
            self.assertEqual(201, result.status_code)
            self.assertEqual(upload["id"], result.json()["wiki_page"]["attachments"][0]["id"])
            filename = self._disk_file(root, upload["id"])
            self.assertTrue(filename.exists())
            data = {"wiki_page": {"text": "Gone", "deleted_attachment_ids": [upload["id"]]}}
            self.assertEqual(204, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertFalse(filename.exists())

    def _version_webhook_credentials(self):
        oauth, key, _ = self._update_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :manage_versions\n- :view_time_entries\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='manage_versions';
            UPDATE member_roles SET role_id=9 WHERE member_id=5;
            UPDATE settings SET value='---\n- issue_fixed_version_updated\n' WHERE name='notified_events';
            UPDATE webhooks SET events='---\n- version.created\n- version.updated\n- version.deleted\n- issue.updated\n'
                WHERE id=3;
            INSERT INTO projects_webhooks VALUES(2,3);
            INSERT INTO custom_fields(id,type,name,field_format,position,visible,multiple)
                VALUES(181,'VersionCustomField','Code','string',1,0,0);
            INSERT INTO custom_fields_roles VALUES(181,9);
            UPDATE issues SET fixed_version_id=10 WHERE id IN (1,3);
        """)
        return oauth, key

    async def test_version_webhook_rechecks_state_and_claims_deletion_once(self):
        oauth, key = self._version_webhook_credentials()
        async with self._account_client(version_write_mode="oauth+api-key") as client:
            data = {"version": {"name": "Staged", "custom_field_values": {"181": "Internal"}}}
            result = await client.post("/projects/1/versions.json", headers=oauth, json=data)
            self.assertEqual(201, result.status_code)
            vid = result.json()["version"]["id"]
            path = f"/versions/{vid}.xml"
            self.assertEqual(204, (await client.patch(path, headers=key, data={"version[name]": "Ready"})).status_code)
            with patch("python_core_webhook_http.post", return_value="sent") as send:
                self.assertEqual("skipped", webhooks.deliver_next(self.path, None))
                self.assertEqual("sent", webhooks.deliver_next(self.path, None))
                event = json.loads(send.call_args.args[2])
                self.assertEqual("version.updated", event["type"])
                version = event["data"]["version"]
                self.assertEqual("Ready", version["name"])
                self.assertEqual("Internal", version["custom_fields"][0]["value"])
                self.assertNotIn("spent_hours", version)
                self.assertEqual(204, (await client.delete(path, headers=oauth)).status_code)
                outcomes = await asyncio.gather(*(asyncio.to_thread(webhooks.deliver_next, self.path, None) for _ in range(2)))
                self.assertEqual(["empty", "sent"], sorted(outcomes))
                self.assertEqual(2, send.call_count)
                event = json.loads(send.call_args.args[2])
                self.assertEqual("version.deleted", event["type"])
                self.assertEqual(vid, event["data"]["version"]["id"])
                self.assertIsNone(event["data"]["version"]["custom_fields"][0]["value"])

    async def test_version_webhook_deleted_visibility_and_reused_id(self):
        _, key = self._version_webhook_credentials()
        self.db.executescript("INSERT INTO versions(id,project_id,name,sharing) VALUES(20,1,'Delete','none');")
        baseline = sqlite3.connect(":memory:")
        self.addCleanup(baseline.close)
        self.db.backup(baseline)
        async with self._account_client(version_write_mode="oauth+api-key") as client:
            for change in (
                "DELETE FROM custom_fields_roles WHERE custom_field_id=181",
                "UPDATE roles SET permissions='---\n- :use_webhooks\n' WHERE id IN (8,9)",
                "DELETE FROM enabled_modules WHERE name='issue_tracking'",
                "INSERT INTO versions(id,project_id,name) VALUES(20,2,'Replacement')",
                "UPDATE webhooks SET active=0 WHERE id=3",
            ):
                self.assertEqual(204, (await client.delete("/versions/20.json", headers=key)).status_code)
                with self.db:
                    self.db.execute(change)
                with patch("python_core_webhook_http.post") as send:
                    self.assertEqual("skipped", webhooks.deliver_next(self.path, None), change)
                    send.assert_not_called()
                baseline.backup(self.db)

    async def test_version_webhook_required_link_depends_on_assignable_versions(self):
        oauth, key = self._version_webhook_credentials()
        self.db.executescript("""
            INSERT INTO workflows VALUES('WorkflowPermission',9,1,2,0,0,0,'fixed_version_id','required');
        """)
        path = "/versions/10.json"
        data = {"version": {"sharing": "none"}}
        state = "SELECT fixed_version_id,lock_version FROM issues WHERE id=1"
        async with self._account_client(version_write_mode="oauth+api-key") as client:
            self.assertEqual(204, (await client.patch(path, headers=oauth, json=data)).status_code)
            self.assertEqual((10, 0), self.db.execute(state).fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_issue_updates").fetchone())
            self.assertEqual([("version.updated",)], self.db.execute("SELECT event FROM python_webhook_deliveries").fetchall())
            self.db.executescript("""
                UPDATE versions SET sharing='system' WHERE id=10;
                UPDATE versions SET status='closed' WHERE id<>10;
                DELETE FROM python_webhook_deliveries;
            """)
            self.assertEqual(204, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertEqual((None, 1), self.db.execute(state).fetchone())
            self.assertEqual([(1, 23)], self.db.execute("SELECT issue_id,user_id FROM python_issue_updates").fetchall())

    async def test_version_webhook_unsharing_rejects_oversized_batches_and_missing_trackers(self):
        _, key = self._version_webhook_credentials()
        with self.db:
            self.db.executemany("INSERT INTO issues(id,project_id,root_id,fixed_version_id,is_private,tracker_id) "
                                "VALUES(?,1,?,10,0,1)", [(i, i) for i in range(100, 356)])
        async with self._account_client(version_write_mode="oauth+api-key") as client:
            for count in (257, 1):
                if count == 1:
                    self.db.executescript("DELETE FROM issues WHERE id>=100; UPDATE issues SET tracker_id=999 WHERE id=1;")
                response = await client.patch("/versions/10.json", headers=key, json={"version": {"sharing": "none"}})
                self.assertEqual(503, response.status_code)
                self.assertEqual(("system",), self.db.execute("SELECT sharing FROM versions WHERE id=10").fetchone())
                self.assertEqual((count,), self.db.execute(
                    "SELECT count(*) FROM issues WHERE project_id=1 AND fixed_version_id=10").fetchone())
                self.assertIsNone(self.db.execute("SELECT 1 FROM python_webhook_deliveries").fetchone())
                self.assertIsNone(self.db.execute("SELECT 1 FROM python_issue_updates").fetchone())

    async def test_version_webhook_unsharing_queues_and_rollback(self):
        oauth, key = self._version_webhook_credentials()
        self.db.executescript("DROP TABLE python_issue_updates;")
        path = "/versions/10.json"
        data = {"version": {"sharing": "none"}}
        async with self._account_client(version_write_mode="oauth+api-key") as client:
            self.assertEqual(503, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_webhook_deliveries").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM journals WHERE id>4").fetchone())
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.assertEqual(("system",), self.db.execute("SELECT sharing FROM versions WHERE id=10").fetchone())
            self.assertEqual((10, 0), self.db.execute("SELECT fixed_version_id,lock_version FROM issues WHERE id=1").fetchone())
            issue_mail.initialize(self.path)
            self.assertEqual(204, (await client.patch(path, headers=oauth, json=data)).status_code)
            self.assertEqual(422, (await client.delete(path, headers=key)).status_code)
        self.assertEqual([(None, 1), (10, 0)], self.db.execute(
            "SELECT fixed_version_id,lock_version FROM issues WHERE id IN (1,3) ORDER BY id").fetchall())
        self.assertEqual([(1, 23)], self.db.execute("SELECT issue_id,user_id FROM python_issue_updates").fetchall())
        self.assertEqual([(1, "issue.updated"), (2, "version.updated")], self.db.execute(
            "SELECT project_id,event FROM python_webhook_deliveries ORDER BY project_id").fetchall())
        _, mail = issue_mail.updates.claim(self.path)
        self.assertIn("fixed_version_id", mail.get_body(("plain",)).get_content())

    async def test_version_webhook_failure_rolls_back_writes(self):
        _, key = self._version_webhook_credentials()
        self.db.executescript("""
            INSERT INTO versions(id,project_id,name,sharing) VALUES(20,1,'Initial','none');
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value) VALUES('Version',20,181,'Kept');
            UPDATE projects SET default_version_id=20 WHERE id=1;
            DROP TABLE python_webhook_deliveries;
        """)
        async with self._account_client(version_write_mode="oauth+api-key") as client:
            for method, path in (("POST", "/projects/1/versions.json"), ("PATCH", "/versions/20.json"),
                                 ("DELETE", "/versions/20.json")):
                data = {"version": {"name": "Changed", "default_project_version": True}}
                response = await client.request(method, path, headers=key, json=None if method == "DELETE" else data)
                self.assertEqual(503, response.status_code)
                self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
                self.assertEqual([("Initial",)], self.db.execute("SELECT name FROM versions WHERE id>=20").fetchall())
                self.assertEqual((20,), self.db.execute("SELECT default_version_id FROM projects WHERE id=1").fetchone())
                self.assertEqual([("Kept",)], self.db.execute(
                    "SELECT value FROM custom_values WHERE customized_type='Version'").fetchall())

    async def test_version_write_modes_management_and_sharing(self):
        oauth, key = self._version_credentials()
        path = "/projects/cookbook/versions.json"
        data = {"version": {"name": "Release", "sharing": "system", "default_project_version": True}}
        async with self._account_client(version_mode="oauth+api-key") as client:
            self.assertEqual(405, (await client.post(path, headers=key, json=data)).status_code)
        async with self._account_client("off", version_write_mode="oauth") as client:
            self.assertEqual(401, (await client.post(path, json=data)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, json=data)).status_code)
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(405, (await client.put(path, headers=oauth, json=data)).status_code)
            self.assertEqual(405, (await client.post("/versions/9.xml", headers=oauth, json=data)).status_code)
            responses = await asyncio.gather(*(client.post(path, headers=oauth, json=data) for _ in range(3)))
            self.assertEqual([201, 422, 422], sorted(r.status_code for r in responses))
            created = next(r for r in responses if r.status_code == 201)
            self.assertEqual("https://redmine.example/versions/15", created.headers["location"])
            self.assertIn("no-store", created.headers["cache-control"])
            self.assertNotIn("etag", created.headers)
            self.assertEqual("none", created.json()["version"]["sharing"])
            self.assertNotIn("spent_hours", created.json()["version"])
            self.assertEqual(15, self.db.execute("SELECT default_version_id FROM projects WHERE id=1").fetchone()[0])
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            url = "/versions/15.xml"
            self.assertEqual(204, (await client.patch(url, headers=oauth, data={"version[sharing]": "tree"})).status_code)
            self.assertEqual("tree", self.db.execute("SELECT sharing FROM versions WHERE id=15").fetchone()[0])
            for sql in (
                "UPDATE oauth_access_tokens SET scopes='view_issues';",
                "UPDATE oauth_access_tokens SET scopes='manage_versions'; UPDATE roles SET permissions='--- []';",
                "UPDATE users SET admin=1 WHERE id=21;",
                "UPDATE oauth_access_tokens SET scopes='admin'; UPDATE projects SET status=5 WHERE id=1;",
                "UPDATE projects SET status=9 WHERE id=1;",
                "UPDATE projects SET status=1 WHERE id=1; DELETE FROM enabled_modules;",
            ):
                self.db.executescript(sql)
                self.assertEqual(403, (await client.delete(url, headers=oauth)).status_code)
                self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)

    async def test_version_fields_dates_and_protected_deletion(self):
        oauth, key = self._version_credentials()
        self.db.executescript("""
            INSERT INTO custom_fields(id,type,name,field_format,position,visible,multiple,is_required,default_value)
            VALUES(80,'VersionCustomField','Code','string',1,1,0,1,NULL),
                  (81,'VersionCustomField','Options','list',2,0,1,0,NULL),
                  (82,'VersionCustomField','Hidden','string',3,0,0,0,'Default'),
                  (83,'IssueCustomField','Reference','version',4,1,0,0,NULL);
            UPDATE custom_fields SET possible_values='---\n- One\n- Two\n' WHERE id=81;
            INSERT INTO custom_fields_roles VALUES(81,9);
        """)
        path = "/projects/1/versions.json"
        async with self._account_client("off", version_write_mode="oauth+api-key") as client:
            r = await client.post(path, headers=key, json={"version": {"name": "Next", "due_date": "2026-02-29"}})
            self.assertEqual(422, r.status_code)
            self.assertEqual(["Code cannot be blank", "Name has already been taken", "Due date is not a valid date"],
                             r.json()["errors"])
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            xml = b"""<version><name>New &amp; next</name><due_date>2028-02-29</due_date>
                <custom_fields type="array"><custom_field id="80"><value>ABC</value></custom_field>
                <custom_field id="81"><value type="array"><value>One</value><value>Two</value></value></custom_field>
                <custom_field id="82"><value>Skip</value></custom_field></custom_fields></version>"""
            r = await client.post(path, headers={**oauth, "Content-Type": "application/xml"}, content=xml)
            self.assertEqual(201, r.status_code)
            version = r.json()["version"]
            self.assertEqual("2028-02-29", version["due_date"])
            self.assertEqual(["ABC", ["One", "Two"]], [f["value"] for f in version["custom_fields"]])
            url = f"/versions/{version['id']}.json"
            data = {"version[custom_field_values][80]": "DEF", "version[due_date]": ""}
            self.assertEqual(204, (await client.put(url, headers=key, data=data)).status_code)
            self.assertEqual([("DEF",), ("One",), ("Two",), ("Default",)], self.db.execute(
                "SELECT value FROM custom_values WHERE customized_type='Version' ORDER BY custom_field_id,id").fetchall())
            self.db.executescript("""
                INSERT INTO custom_values VALUES(100,'Issue',1,83,'15');
                INSERT INTO attachments(id,container_type,container_id) VALUES(50,'Version',15);
                UPDATE projects SET default_version_id=15 WHERE id=1;
            """)
            for statement in ("DELETE FROM attachments WHERE id=50", "DELETE FROM custom_values WHERE id=100"):
                denied = await client.delete(url, headers=oauth)
                self.assertEqual(422, denied.status_code)
                self.assertEqual(b"", denied.content)
                self.db.executescript(statement)
            self.assertEqual(204, (await client.delete(url, headers=oauth)).status_code)
            self.assertIsNone(self.db.execute("SELECT default_version_id FROM projects WHERE id=1").fetchone()[0])
            self.assertEqual([], self.db.execute("SELECT id FROM custom_values WHERE customized_type='Version'").fetchall())
            self.assertEqual(404, (await client.delete(url, headers=oauth)).status_code)

    async def test_version_fields_added_after_creation_and_attachment_guard(self):
        oauth, _ = self._version_credentials()
        self.db.executescript("""
            INSERT INTO custom_fields(id,type,name,field_format,position,visible,multiple,is_required,default_value)
            VALUES(80,'VersionCustomField','Code','string',1,1,0,1,'New'),
                  (81,'VersionCustomField','Done','progressbar',2,1,0,0,NULL),
                  (82,'VersionCustomField','File','attachment',3,1,0,0,NULL);
        """)
        path = "/versions/9.json"
        async with self._account_client("off", version_write_mode="oauth") as client:
            r = await client.patch(path, headers=oauth, json={"version": {"description": "Notes"}})
            self.assertEqual(204, r.status_code)
            sql = "SELECT value FROM custom_values WHERE customized_type='Version' AND customized_id=9 AND custom_field_id>=80 ORDER BY custom_field_id"
            self.assertEqual([(None,), (None,), (None,)], self.db.execute(sql).fetchall())
            fields = {"81": "101"}
            body = {"version": {"custom_field_values": fields}}
            r = await client.patch(path, headers=oauth, json=body)
            self.assertEqual(422, r.status_code)
            self.assertEqual(["Code cannot be blank", "Done is invalid"], r.json()["errors"])
            fields.update({"80": "ABC", "81": 100})
            self.assertEqual(204, (await client.patch(path, headers=oauth, json=body)).status_code)
            self.db.execute("UPDATE custom_values SET value='99' WHERE custom_field_id=82")
            self.db.commit()
            fields.update({"80": "Changed", "82": ""})
            self.assertEqual(503, (await client.patch(path, headers=oauth, json=body)).status_code)
            self.assertEqual([("ABC",), ("100",), ("99",)], self.db.execute(sql).fetchall())

    async def test_version_sharing_reduction_is_atomic_and_journaled(self):
        oauth, key = self._version_credentials()
        url = "/versions/10.json"
        data = {"version": {"sharing": "none"}}
        self.db.executescript("""
            UPDATE issues SET fixed_version_id=10 WHERE id IN (1,3);
            UPDATE issues SET assigned_to_id=23 WHERE id=1;
            INSERT INTO user_preferences VALUES(23,1,'---\n:auto_watch_on:\n- issue_assigned_to_me\n');
        """)
        async with self._account_client("off", version_write_mode="oauth+api-key") as client:
            self.assertEqual(422, (await client.delete(url, headers=oauth)).status_code)
            self.assertEqual(503, (await client.patch(url, headers=key, json=data)).status_code)
            self.db.executescript("""
                INSERT INTO settings VALUES('notified_events','--- []\n');
                CREATE TRIGGER fail_journal AFTER INSERT ON journals BEGIN DELETE FROM users; END;
            """)
            self.assertEqual(503, (await client.patch(url, headers=key, json=data)).status_code)
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.assertEqual("system", self.db.execute("SELECT sharing FROM versions WHERE id=10").fetchone()[0])
            links = "SELECT fixed_version_id,lock_version FROM issues WHERE id IN (1,3) ORDER BY id"
            self.assertEqual([(10, 0), (10, 0)], self.db.execute(links).fetchall())
            watching = "SELECT watchable_id FROM watchers WHERE watchable_type='Issue' AND user_id=23"
            self.assertEqual([], self.db.execute(watching).fetchall())
            self.db.executescript("DROP TRIGGER fail_journal;")
            self.assertEqual(204, (await client.patch(url, headers=key, json=data)).status_code)
            self.assertEqual([(None, 1), (10, 0)], self.db.execute(links).fetchall())
            self.assertEqual([(1,)], self.db.execute(watching).fetchall())
            self.assertEqual([(1, 21, "10", None)], self.db.execute("""
                SELECT j.journalized_id,j.user_id,d.old_value,d.value FROM journal_details d
                JOIN journals j ON j.id=d.journal_id WHERE d.prop_key='fixed_version_id'
            """).fetchall())

    async def test_version_write_bounds_and_callback_guard(self):
        oauth, _ = self._version_credentials()
        path = "/projects/1/versions.json"
        async with self._account_client("off", version_write_mode="oauth") as client:
            for body in (b"{}", b'{"version":{"name":"x","name":"y"}}', b'{"version":[]}', b"x" * 8193,
                         b'{"version":{"custom_fields":[{"value":"a"}]}}'):
                r = await client.post(path, headers={**oauth, "Content-Type": "application/json"}, content=body)
                self.assertEqual(400, r.status_code)
            self.db.executescript("INSERT INTO settings VALUES('webhooks_enabled','1');")
            r = await client.post(path, headers=oauth, json={"version": {"name": "No callback"}})
            self.assertEqual(503, r.status_code)
            self.assertFalse(self.db.execute("SELECT id FROM versions WHERE name='No callback'").fetchone())

    def _category_credentials(self):
        credentials = self._issue_credentials()
        self.db.executescript("""
            ALTER TABLE issues ADD COLUMN lock_version INTEGER NOT NULL DEFAULT 7;
            UPDATE roles SET permissions='---\n- :manage_categories\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='manage_categories';
        """)
        return credentials

    async def test_category_write_modes_permissions_and_project_status(self):
        oauth, key = self._category_credentials()
        path = "/projects/cookbook/issue_categories.json"
        data = {"issue_category": {"name": "Plans"}}
        async with self._account_client(category_mode="oauth+api-key") as client:
            self.assertEqual(405, (await client.post(path, headers=key, json=data)).status_code)
        async with self._account_client(scheme="http", category_write_mode="oauth") as client:
            self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code)
        async with self._account_client("off", category_write_mode="oauth") as client:
            self.assertEqual(401, (await client.post(path, json=data)).status_code)
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            for headers in (key, {**key, **oauth}, {**oauth, "Cookie": "a=b"}):
                self.assertEqual(403, (await client.post(path, headers=headers, json=data)).status_code)
            self.assertEqual(405, (await client.delete(path, headers=oauth)).status_code)
            self.assertEqual(405, (await client.post("/issue_categories/1.xml", headers=oauth, json=data)).status_code)
            self.assertEqual(404, (await client.delete("/issue_categories/99.json", headers=oauth)).status_code)
            for sql in (
                "UPDATE oauth_access_tokens SET scopes='view_issues';",
                "UPDATE oauth_access_tokens SET scopes='manage_categories'; UPDATE roles SET permissions='--- []';",
                "UPDATE users SET admin=1 WHERE id=21;",
                "UPDATE oauth_access_tokens SET scopes='admin'; UPDATE projects SET status=5 WHERE id=1;",
                "UPDATE projects SET status=9 WHERE id=1;",
                "UPDATE projects SET status=1 WHERE id=1; DELETE FROM enabled_modules;",
            ):
                self.db.executescript(sql)
                self.assertEqual(403, (await client.post(path, headers=oauth, json=data)).status_code, sql)
                self.assertEqual(403, (await client.delete("/issue_categories/1.xml", headers=oauth)).status_code)
            self.assertEqual([(1, "Feature"), (2, "Unrelated")],
                             self.db.execute("SELECT id,name FROM issue_categories ORDER BY id").fetchall())

    async def test_category_create_update_and_localized_validation(self):
        oauth, key = self._category_credentials()
        path = "/projects/cookbook/issue_categories.json"
        async with self._account_client("off", category_write_mode="oauth+api-key") as client:
            data = {"issue_category": {"name": "A & B", "assigned_to_id": "22", "project_id": 2}}
            responses = await asyncio.gather(*(client.post(path, headers=oauth, json=data) for _ in range(4)))
            self.assertEqual([201, 422, 422, 422], sorted(r.status_code for r in responses))
            created = next(r for r in responses if r.status_code == 201)
            self.assertEqual("/issue_categories/3", created.headers["location"])
            self.assertEqual("private, no-store", created.headers["cache-control"])
            self.assertNotIn("etag", created.headers)
            self.assertEqual({"id": 3, "name": "A & B", "project": {"id": 1, "name": "Cookbook"},
                              "assigned_to": {"id": 22, "name": "QA & Ops"}}, created.json()["issue_category"])
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            for r in responses:
                if r.status_code == 422:
                    self.assertEqual({"errors": ["Name has already been taken"]}, r.json())
            url = "/issue_categories/3.xml"
            for name, message in ((" ", "cannot be blank"), ("x" * 61, "is too long (maximum is 60 characters)")):
                r = await client.put(url, headers=key, data={"issue_category[name]": name})
                self.assertEqual(422, r.status_code)
                self.assertEqual("Name " + message, ElementTree.fromstring(r.content).findtext("error"))
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            r = await client.put(url, headers={**key, "Content-Type": "application/xml"},
                                 content=b"<issue_category><name>feature</name></issue_category>")
            self.assertEqual(204, r.status_code)
            self.assertNotIn("content-length", r.headers)
            self.assertEqual(("feature", 22), self.db.execute(
                "SELECT name,assigned_to_id FROM issue_categories WHERE id=3").fetchone())
            r = await client.patch(url, headers=oauth, json={"issue_category": {"assigned_to_id": None}})
            self.assertEqual(204, r.status_code)
            self.assertEqual(("feature", None), self.db.execute(
                "SELECT name,assigned_to_id FROM issue_categories WHERE id=3").fetchone())
            self.db.executescript("UPDATE users SET language='fr' WHERE id=21;")
            r = await client.post(path, headers=oauth, json={"issue_category": {}})
            self.assertEqual({"errors": ["Nom doit être renseigné(e)"]}, r.json())

    async def test_category_builtin_assignee_name_uses_caller_locale(self):
        oauth, _ = self._category_credentials()
        self.db.executescript("UPDATE users SET language='ja' WHERE id=21;")
        async with self._account_client("off", category_write_mode="oauth", category_mode="oauth") as client:
            for uid, english in ((6, "Anonymous"), (13, "Anonymous users"), (14, "Non member users")):
                data = {"issue_category": {"name": english, "assigned_to_id": uid}}
                response = await client.post("/projects/1/issue_categories.json", headers=oauth, json=data)
                self.assertEqual(201, response.status_code)
                url = response.headers["location"] + ".json"
                read = await client.get(url, headers=oauth)
                self.assertEqual(response.json(), read.json())
                self.assertNotEqual(english, read.json()["issue_category"]["assigned_to"]["name"])
                self.db.executescript("UPDATE settings SET value='0' WHERE name='login_required';")
                public = await client.get(url, headers={"Accept-Language": "en"})
                self.assertEqual(english, public.json()["issue_category"]["assigned_to"]["name"])
                self.assertEqual("Accept-Language", public.headers["vary"])

    async def test_category_removal_reassigns_only_to_the_same_project(self):
        oauth, key = self._category_credentials()
        self.db.executescript("""
            INSERT INTO issue_categories VALUES(3,1,'Replacement',NULL);
            UPDATE issues SET category_id=1 WHERE id IN (1,2);
        """)
        async with self._account_client("off", category_write_mode="oauth+api-key") as client:
            response = await client.delete("/issue_categories/1.json?reassign_to_id=3", headers=key)
            self.assertEqual(204, response.status_code)
            changes = "SELECT category_id, lock_version FROM issues WHERE id IN (1,2,5)"
            self.assertEqual([(3, 8)] * 3, self.db.execute(changes).fetchall())
            response = await client.request("DELETE", "/issue_categories/3.xml", headers=oauth,
                                            data={"reassign_to_id": "2"})
            self.assertEqual(204, response.status_code)
            self.assertEqual([(None, 9)] * 3, self.db.execute(changes).fetchall())
            self.assertEqual([(2,)], self.db.execute("SELECT id FROM issue_categories").fetchall())
            self.assertEqual(404, (await client.delete("/issue_categories/3.json", headers=key)).status_code)

    async def test_category_bad_requests_and_rollback(self):
        oauth, key = self._category_credentials()
        url = "/issue_categories/1.xml"
        async with self._account_client("off", category_write_mode="oauth+api-key") as client:
            for body in (b'{}', b'{"issue_category":[]}', b'{"issue_category":{"name":"x","name":"y"}}',
                         b'{"issue_category":{"assigned_to_id":true}}', b" " * 8193):
                response = await client.put(url, headers={**key, "Content-Type": "application/json"}, content=body)
                self.assertEqual(400, response.status_code)
            for query in ("?reassign_to_id=3&reassign_to_id=4", "?other=3", "?reassign_to_id=-1"):
                self.assertEqual(400, (await client.delete(url + query, headers=oauth)).status_code)
            self.db.executescript("""
                CREATE TRIGGER unrelated AFTER DELETE ON issue_categories BEGIN DELETE FROM watchers; END;
            """)
            self.assertEqual(503, (await client.delete(url, headers=key)).status_code)
            self.assertEqual((1, 7), self.db.execute("SELECT category_id,lock_version FROM issues WHERE id=5").fetchone())
            self.assertEqual(2, self.db.execute("SELECT count(*) FROM issue_categories").fetchone()[0])
            self.assertEqual(3, len(self._watchers()))
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])

    async def test_authenticated_category_manager_and_independent_modes(self):
        oauth, key = self._issue_credentials()
        paths = ("/relations/2.xml", "/issue_categories/2.json", "/versions/10.xml")
        async with self._account_client(issue_mode="oauth+api-key", project_mode="oauth+api-key") as client:
            for path in paths:
                self.assertEqual(403, (await client.get(path, headers=key)).status_code)
        async with self._account_client("off", relation_mode="oauth", category_mode="oauth+api-key",
                                        version_mode="oauth") as client:
            for path in paths:
                response = await client.get(path, headers={**oauth, "If-None-Match": "*"})
                self.assertEqual(200, response.status_code, path)
                self.assertEqual("private, no-store", response.headers["cache-control"])
                self.assertNotIn("etag", response.headers)
            for path in (paths[0], paths[2], "/projects/1/wiki/index.xml", "/issues/1.json"):
                self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.db.executescript("UPDATE roles SET permissions='---\n- :manage_categories\n' WHERE id=9;")
            self.assertEqual(403, (await client.get(paths[1], headers=oauth)).status_code)
            self.assertEqual(200, (await client.get(paths[1], headers=key)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='manage_categories';")
            self.assertEqual(200, (await client.head("/projects/private/issue_categories.xml", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get(paths[2], headers=oauth)).status_code)
            self.db.executescript("DELETE FROM tokens;")
            self.assertEqual(401, (await client.get(paths[1], headers=key)).status_code)

    async def test_authenticated_issue_privacy_per_role_and_tracker(self):
        oauth, key = self._issue_credentials()
        self._field_schema()
        self.db.executescript("""
            UPDATE roles SET permissions='---\n- :view_issues\n', issues_visibility='all',
              settings='---\npermissions_all_trackers:\n  view_issues: ''0''\npermissions_tracker_ids:\n  view_issues:\n  - 2\n'
              WHERE id=8;
            UPDATE roles SET issues_visibility='own' WHERE id=9;
            UPDATE issues SET is_private=1 WHERE id=5;
            UPDATE issues SET assigned_to_id=NULL WHERE id=5;
        """)
        path = "/issues.json?status_id=*&sort=id"
        async with self._account_client("off", issue_mode="oauth+api-key") as client:
            page = await client.get(path + "&limit=1", headers=oauth)
            self.assertEqual("private, no-store", page.headers["cache-control"])
            self.assertNotIn("etag", page.headers)
            self.assertEqual(2, page.json()["total_count"])
            self.assertEqual([1], [i["id"] for i in page.json()["issues"]])
            later = (await client.get(path + "&offset=1", headers=key)).json()
            self.assertEqual([5], [i["id"] for i in later["issues"]])
            self.assertTrue(later["issues"][0]["is_private"])
            listing = await client.get("/issues?status_id=*&sort=id", headers=oauth)
            self.assertIn("1–2 of 2 issues", listing.text)
            self.assertIn('id="issue-1"', listing.text)
            self.assertIn('id="issue-5"', listing.text)
            self.assertNotIn('id="issue-2"', listing.text)
            self.assertNotIn('id="issue-3"', listing.text)
            self.assertEqual(403, (await client.get("/issues/2.json", headers=key)).status_code)
            self.assertEqual(403, (await client.get("/issues/3.xml", headers=oauth)).status_code)
            self.db.executescript("UPDATE issues SET assigned_to_id=22 WHERE id IN (2,3);")
            owned = (await client.get(path + "&assigned_to_id=me", headers=oauth)).json()
            self.assertEqual([2, 3], [i["id"] for i in owned["issues"]])
            self.assertEqual(200, (await client.head("/issues/2.xml", headers=key)).status_code)
            self.db.executescript("DELETE FROM groups_users; UPDATE issues SET author_id=21 WHERE id=3;")
            self.assertEqual(403, (await client.get("/issues/2.json", headers=key)).status_code)
            private = "/projects/private/issues.json?author_id=me"
            self.assertEqual([3], [i["id"] for i in (await client.get(private, headers=key)).json()["issues"]])
            self.db.executescript("DELETE FROM members WHERE id=5;")
            self.assertEqual(403, (await client.get(private, headers=key)).status_code)
            self.assertEqual(404, (await client.get("/issues/999.xml", headers=key)).status_code)
            self.assertEqual(404, (await client.get("/projects/missing/issues.json", headers=key)).status_code)

    async def test_authenticated_issue_journal_scope_and_own_time(self):
        oauth, key = self._issue_credentials()
        self.db.executescript("""
            UPDATE roles SET time_entries_visibility='own' WHERE id=9;
            INSERT INTO time_entries VALUES(1,3.5,1,21);
            INSERT INTO journals VALUES(5,'Issue',1,23,'Restricted note','2025-01-06','2025-01-06',NULL,1);
            INSERT INTO custom_fields_roles VALUES(51,9);
            INSERT INTO custom_values VALUES(94,'Issue',1,51,'Assigned field');
        """)
        url = "/issues/1.json?include=journals,watchers,relations,attachments"
        async with self._account_client(issue_mode="oauth+api-key") as client:
            record = (await client.get(url, headers=oauth)).json()["issue"]
            self.assertEqual([4, 3, 1, 2], [j["id"] for j in record["journals"]])
            self.assertEqual([5, 3], [r["issue_to_id"] if r["issue_id"] == 1 else r["issue_id"]
                                     for r in reversed(record["relations"])])
            self.assertNotIn("watchers", record)
            self.assertNotIn("spent_hours", record)
            self.assertEqual("Assigned field", record["custom_fields"][0]["value"])
            self.assertTrue(record["attachments"][0]["content_url"].startswith("https://redmine.example/"))
            private = "/issues.json?notes=~Restricted"
            self.assertEqual(0, (await client.get(private, headers=oauth)).json()["total_count"])
            own = "/issues.json?notes=~Private&updated_by=me"
            self.assertEqual(1, (await client.get(own, headers=oauth)).json()["total_count"])
            self.db.executescript("UPDATE roles SET permissions=permissions || '- :view_private_notes\n' WHERE id=9;")
            self.assertEqual(0, (await client.get(private, headers=oauth)).json()["total_count"])
            self.assertEqual(1, (await client.get(private, headers=key)).json()["total_count"])
            user = (await client.get(url, headers=key)).json()["issue"]
            self.assertEqual(3.5, user["spent_hours"])
            self.assertEqual(5, user["journals"][0]["id"])
            self.assertEqual(2, len(user["watchers"]))
            self.db.executescript("UPDATE users SET admin=1 WHERE id=21; UPDATE oauth_access_tokens SET scopes='admin';")
            admin = (await client.get(url, headers=oauth)).json()["issue"]
            self.assertEqual(4.75, admin["spent_hours"])
            self.assertEqual(3, len(admin["relations"]))
            self.assertEqual(200, (await client.get("/issues/2.json", headers=oauth)).status_code)

    async def test_authenticated_issue_watchers_and_private_filter(self):
        oauth, key = self._issue_credentials()
        self.db.executescript("""
            DELETE FROM watchers WHERE user_id=21;
            INSERT INTO watchers VALUES(4,'Issue',3,23);
            UPDATE issues SET assigned_to_id=21 WHERE id=2;
        """)
        async with self._account_client(issue_mode="oauth+api-key") as client:
            async def ids(query, headers):
                response = await client.get("/issues.json?" + query, headers=headers)
                self.assertEqual(200, response.status_code)
                return [row["id"] for row in response.json()["issues"]]

            self.assertEqual([1], await ids("watcher_id=me", oauth))
            self.assertEqual([3, 2], await ids("watcher_id=!me", oauth))
            self.assertEqual([], await ids("watcher_id=23", oauth))
            self.assertEqual([3], await ids("watcher_id=23", key))
            self.assertEqual([3, 2, 1], await ids("is_private=1", oauth))
            self.db.executescript("UPDATE roles SET permissions=permissions || '- :set_own_issues_private\n' WHERE id=9;")
            self.assertEqual([2], await ids("is_private=1", key))
            self.assertEqual([3, 1], await ids("is_private=!1", key))
            self.db.executescript("UPDATE user_preferences SET others=x'ff';")
            self.assertEqual(503, (await client.get("/issues/1.json?include=journals", headers=key)).status_code)
            self.db.executescript("UPDATE users SET language=x'ff' WHERE id=21;")
            self.assertEqual(503, (await client.get("/issues/1.json", headers=oauth)).status_code)

    async def test_authenticated_issue_query_grants_and_revocation(self):
        oauth, key = self._issue_credentials()
        self.db.executescript("""
            UPDATE queries SET filters='---\nauthor_id:\n  :operator: "="\n  :values:\n  - me\n' WHERE id IN (2,5);
            CREATE TABLE queries_roles(query_id INTEGER, role_id INTEGER);
            INSERT INTO queries_roles VALUES(5,9);
        """)
        async with self._account_client("off", issue_mode="oauth") as client:
            self.assertEqual(403, (await client.get("/issues.json", headers=key)).status_code)
            self.assertEqual(403, (await client.get("/issues/1/relations.json", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get("/projects.json", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get("/issues.json", headers={**oauth, **key})).status_code)
            query = "/issues.json?query_id=2"
            self.assertEqual(403, (await client.get(query, headers=oauth)).status_code)
            self.db.executescript("UPDATE queries SET user_id=21 WHERE id=2;")
            self.assertEqual([1], [item["id"] for item in (await client.get(query, headers=oauth)).json()["issues"]])
            shared = "/projects/1/issues.xml?query_id=5"
            self.assertEqual(200, (await client.get(shared, headers=oauth)).status_code)
            self.db.executescript("DELETE FROM queries_roles;")
            self.assertEqual(403, (await client.get(shared, headers=oauth)).status_code)
            self.db.executescript("""
                UPDATE queries SET project_id=NULL WHERE id=5;
                INSERT INTO queries_roles VALUES(5,8);
                DELETE FROM member_roles WHERE member_id=1 AND role_id=8;
                INSERT INTO member_roles VALUES(7,8,11,NULL);
            """)
            shared = "/issues.xml?query_id=5"
            self.assertEqual(403, (await client.get(shared, headers=oauth)).status_code)
            self.db.executescript("INSERT INTO member_roles VALUES(6,8,12,NULL);")
            self.assertEqual(200, (await client.get(shared, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project';")
            self.assertEqual(403, (await client.get("/issues.json", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET revoked_at=datetime('now');")
            self.assertEqual(401, (await client.get("/issues.json", headers=oauth)).status_code)

    def _add_account_time_entries(self):
        self.db.executescript(TIME_ENTRIES + """
            UPDATE member_roles SET role_id=8 WHERE member_id=6;
            CREATE TABLE queries_roles(query_id INTEGER,role_id INTEGER);
            INSERT INTO queries_roles VALUES(5,9);
            UPDATE oauth_access_tokens SET scopes='view_time_entries';
        """)

    def _time_credentials(self):
        credentials = self._account_credentials()
        self._add_account_time_entries()
        self.db.executescript("""
            UPDATE settings SET value='1' WHERE name='login_required';
            UPDATE roles SET permissions='---\n- :view_time_entries\n',time_entries_visibility='own' WHERE id=8;
            UPDATE roles SET permissions=permissions || '- :view_time_entries\n' WHERE id=9;
            CREATE TABLE groups_users(group_id INTEGER,user_id INTEGER);
            INSERT INTO groups_users VALUES(22,21);
        """)
        return credentials

    def _time_write_schema(self):
        self.db.executescript("""
            ALTER TABLE time_entries ADD COLUMN tyear INTEGER DEFAULT 2025;
            ALTER TABLE time_entries ADD COLUMN tmonth INTEGER DEFAULT 1;
            ALTER TABLE time_entries ADD COLUMN tweek INTEGER DEFAULT 1;
            ALTER TABLE user_preferences ADD COLUMN time_zone TEXT;
            ALTER TABLE roles ADD COLUMN default_time_entry_activity_id INTEGER;
            UPDATE roles SET permissions=permissions || '- :log_time\n- :edit_own_time_entries\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='log_time edit_own_time_entries view_time_entries view_issues';
        """)

    def _time_write_credentials(self):
        credentials = self._time_credentials()
        self._field_schema()
        self._time_write_schema()
        return credentials

    async def test_time_entry_write_modes_visibility_and_destination(self):
        oauth, key = self._time_write_credentials()
        path = "/projects/cookbook/time_entries.json"
        body = {"time_entry": {"hours": "2:15"}}
        async with self._account_client("off", time_entry_mode="oauth+api-key") as client:
            self.assertEqual(405, (await client.post(path, headers=oauth, json=body)).status_code)
            self.assertEqual(404, (await client.post("/issues/1/time_entries.xml", headers=key, json=body)).status_code)
        async with self._account_client("off", scheme="http", time_entry_write_mode="oauth") as client:
            self.assertEqual(403, (await client.post(path, headers=oauth, json=body)).status_code)
        async with self._account_client("off", time_entry_write_mode="oauth") as client:
            self.assertEqual(401, (await client.post(path, json=body)).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, json=body)).status_code)
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(405, (await client.delete(path, headers=oauth)).status_code)
            self.assertEqual(405, (await client.get("/issues/1/time_entries.xml", headers=oauth)).status_code)
            self.assertEqual(404, (await client.delete("/time_entries/999.xml", headers=oauth)).status_code)
            self.assertEqual(403, (await client.delete("/time_entries/2.xml", headers=oauth)).status_code)
            self.assertEqual(400, (await client.post(path + "?x=1", headers=oauth, json=body)).status_code)
            self.db.executescript("UPDATE issues SET author_id=23 WHERE id=2;")
            self.assertEqual(403, (await client.post("/issues/2/time_entries.json", headers=oauth, json=body)).status_code)
            r = await client.patch("/time_entries/1.xml", headers=oauth, json={"time_entry": {"issue_id": 2}})
            self.assertEqual(422, r.status_code)
            r = await client.put("/time_entries/1.xml", headers=oauth, json={"time_entry": {"project_id": 2}})
            self.assertEqual(422, r.status_code)
            self.assertEqual((1, 1), self.db.execute("SELECT project_id,issue_id FROM time_entries WHERE id=1").fetchone())
            for sql in (
                "UPDATE oauth_access_tokens SET scopes='view_time_entries';",
                "UPDATE oauth_access_tokens SET scopes='admin'; UPDATE users SET admin=1 WHERE id=21; UPDATE projects SET status=5;",
                "UPDATE projects SET status=1; DELETE FROM enabled_modules WHERE name='time_tracking';",
            ):
                self.db.executescript(sql)
                self.assertEqual(403, (await client.post(path, headers=oauth, json=body)).status_code)
                self.assertEqual(403, (await client.delete("/time_entries/1.xml", headers=oauth)).status_code)

    async def test_time_entry_activity_overrides_custom_values_and_calendar_buckets(self):
        oauth, key = self._time_write_credentials()
        self.db.executescript("""
            INSERT INTO custom_fields_roles VALUES(30,9);
            INSERT INTO custom_fields(id,position,type,name,visible,multiple,field_format,is_required)
              VALUES(31,2,'TimeEntryCustomField','Hidden',0,0,'string',1);
            INSERT INTO enumerations VALUES(15,3,'TimeEntryActivity',NULL,'Support',0,1,NULL);
            UPDATE roles SET default_time_entry_activity_id=1 WHERE id=9;
        """)
        async with self._account_client("off", time_entry_write_mode="oauth+api-key", time_entry_mode="oauth") as client:
            xml = b"""<time_entry><spent_on>2021-01-01</spent_on><hours>0.99</hours><comments>Fix &amp; test</comments>
                <custom_fields type="array"><custom_field id="30"><value>Billing</value></custom_field>
                <custom_field id="31"><value>Ignored</value></custom_field></custom_fields></time_entry>"""
            r = await client.post("/issues/1/time_entries.json", headers={**key, "Content-Type": "application/xml"},
                                  content=xml)
            self.assertEqual(201, r.status_code)
            self.assertEqual("https://redmine.example/time_entries/7", r.headers["location"])
            self.assertIn("no-store", r.headers["cache-control"])
            self.assertNotIn("etag", r.headers)
            entry = r.json()["time_entry"]
            self.assertEqual((2, 0.98, "Fix & test"), (entry["activity"]["id"], entry["hours"], entry["comments"]))
            self.assertEqual(["Billing"], [f["value"] for f in entry["custom_fields"]])
            url = "/time_entries/7.json"
            self.assertEqual(entry, (await client.get(url, headers=oauth)).json()["time_entry"])
            sql = "SELECT hours,tyear,tmonth,tweek FROM time_entries WHERE id=7"
            self.assertEqual((0.99, 2021, 1, 53), self.db.execute(sql).fetchone())
            for aid in (1, 3, 999):
                r = await client.patch(url, headers=oauth, json={"time_entry": {"activity_id": aid}})
                self.assertEqual(422, r.status_code)
            changes = {"time_entry[hours]": "3 hours", "time_entry[spent_on]": "2024-02-29",
                       "time_entry[custom_field_values][30]": "Updated"}
            self.assertEqual(204, (await client.put(url, headers=oauth, data=changes)).status_code)
            self.assertEqual((3, 2024, 2, 9), self.db.execute(sql).fetchone())
            values = "SELECT value FROM custom_values WHERE customized_type='TimeEntry' AND customized_id=7 ORDER BY id"
            self.assertEqual([("Updated",), (None,)], self.db.execute(values).fetchall())
            self.assertEqual(204, (await client.delete(url, headers=key)).status_code)
            self.assertEqual([], self.db.execute(values).fetchall())
            self.assertEqual(404, (await client.delete(url, headers=key)).status_code)
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])

    async def test_time_entry_daily_limit_serializes_competing_writes(self):
        oauth, _ = self._time_write_credentials()
        self.db.executescript("INSERT INTO settings VALUES('timelog_max_hours_per_day','8');")
        path = "/time_entries.json"
        data = {"time_entry": {"hours": "3,5h", "project_id": 1, "activity_id": 2, "spent_on": "2026-04-01"}}
        async with self._account_client("off", time_entry_write_mode="oauth") as client:
            results = await asyncio.gather(*(client.post(path, headers=oauth, json=data) for _ in range(3)))
            self.assertEqual([201, 201, 422], sorted(r.status_code for r in results))
            error = next(r for r in results if r.status_code == 422)
            self.assertIn("7:00 hours have already been logged", error.json()["errors"][0])
            self.assertEqual(7, self.db.execute("SELECT sum(hours) FROM time_entries WHERE spent_on='2026-04-01'").fetchone()[0])
            r = await client.patch("/time_entries/7.json", headers=oauth, json={"time_entry": {"hours": "4:30"}})
            self.assertEqual(204, r.status_code)
            r = await client.patch("/time_entries/1.json", headers=oauth, json={"time_entry": {"spent_on": "2026-04-01"}})
            self.assertEqual(422, r.status_code)
            self.assertEqual("2025-01-02", self.db.execute("SELECT spent_on FROM time_entries WHERE id=1").fetchone()[0])

    async def test_time_entry_moves_recheck_activity_and_worker_grants(self):
        oauth, key = self._time_write_credentials()
        self.db.executescript("""
            UPDATE member_roles SET role_id=9 WHERE member_id=5;
            UPDATE roles SET permissions=permissions || '- :edit_time_entries\n' WHERE id=9;
            INSERT INTO members VALUES(11,23,2);
            INSERT INTO member_roles VALUES(11,9,11,NULL);
            INSERT INTO settings VALUES('timelog_max_hours_per_day','8');
            INSERT INTO time_entries(id,project_id,user_id,author_id,activity_id,hours,spent_on)
            VALUES(7,2,23,21,1,8,'2025-01-02');
        """)
        async with self._account_client("off", time_entry_write_mode="oauth+api-key") as client:
            path = "/time_entries/1.json"
            data = {"time_entry": {"issue_id": 3}}
            r = await client.patch(path, headers=oauth, json=data)
            self.assertEqual(["Activity is not included in the list"], r.json()["errors"])
            data["time_entry"].update(activity_id=1, author_id=23)
            self.assertEqual(204, (await client.patch(path, headers=oauth, json=data)).status_code)
            sql = "SELECT project_id,issue_id,activity_id,author_id,user_id FROM time_entries WHERE id=1"
            self.assertEqual((2, 3, 1, 21, 21), self.db.execute(sql).fetchone())
            data = {"time_entry": {"user_id": 23}}
            r = await client.patch(path, headers=key, json=data)
            self.assertEqual(["User is invalid"], r.json()["errors"])
            self.db.executescript("UPDATE roles SET permissions=permissions || '- :log_time_for_other_users\n' WHERE id=9;")
            r = await client.patch(path, headers=key, json=data)
            self.assertEqual(422, r.status_code)
            self.assertIn("8:00 hours have already been logged", r.json()["errors"][0])
            data["time_entry"].update(spent_on="2025-01-03")
            self.assertEqual(204, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertEqual((2, 3, 1, 21, 23), self.db.execute(sql).fetchone())
            self.db.executescript("UPDATE roles SET time_entries_visibility='own' WHERE id=9;")
            self.assertEqual(403, (await client.delete(path, headers=key)).status_code)

    async def test_time_entry_worker_date_and_project_rules(self):
        oauth, key = self._time_write_credentials()
        self.db.executescript("""
            INSERT INTO user_preferences(user_id,time_zone) VALUES(21,'Tokyo'),(23,'America/New_York');
            INSERT INTO settings VALUES('timelog_required_fields','---\n- issue_id\n- comments\n'),
                ('timelog_accept_0_hours','0'),('timelog_accept_closed_issues','0'),('timelog_accept_future_dates','0');
            INSERT INTO members VALUES(11,23,1);
            INSERT INTO member_roles VALUES(11,9,11,NULL);
            UPDATE roles SET permissions=permissions || '- :log_time_for_other_users\n' WHERE id=9;
        """)
        async with self._account_client("off", time_entry_write_mode="oauth+api-key") as client:
            with patch("python_core_time_writes.datetime") as clock:
                clock.now.return_value = datetime(2026, 2, 1, 17, tzinfo=UTC)
                path = "/projects/1/time_entries.json"
                data = {"time_entry": {"hours": 0}}
                r = await client.post(path, headers=oauth, json=data)
                self.assertEqual(["Issue cannot be blank", "Comment cannot be blank", "Hours is invalid"],
                                 r.json()["errors"])
                data["time_entry"].update(issue_id=5, comments="Review", hours="15 min")
                r = await client.post(path, headers=oauth, json=data)
                self.assertEqual(["Cannot log time on a closed issue"], r.json()["errors"])
                data["time_entry"].update(issue_id=1)
                r = await client.post(path, headers=oauth, json=data)
                self.assertEqual("2026-02-02", r.json()["time_entry"]["spent_on"])
                data["time_entry"].update(user_id=23)
                r = await client.post(path, headers=key, json=data)
                self.assertEqual(["Cannot log time on a future date"], r.json()["errors"])
                data["time_entry"].update(spent_on="2026-02-01")
                self.assertEqual(422, (await client.post(path, headers=oauth, json=data)).status_code)
                self.assertEqual(201, (await client.post(path, headers=key, json=data)).status_code)
                self.assertEqual((21, 23), self.db.execute("SELECT author_id,user_id FROM time_entries WHERE id=8").fetchone())
                self.assertEqual(403, (await client.delete("/time_entries/8.xml", headers=key)).status_code)

    def _time_menu_client(self, **modes):
        return self._account_client(time_entry_mode="oauth+api-key", time_entry_write_mode="oauth+api-key", **modes)

    @staticmethod
    def _time_revision(page):
        return page.text.split('name="revision" value="')[1].split('"')[0]

    def _time_query_credentials(self):
        oauth, key = self._time_write_credentials()
        self.db.executescript("""
            ALTER TABLE queries ADD COLUMN description TEXT;
            ALTER TABLE queries ADD COLUMN options TEXT;
            ALTER TABLE projects ADD COLUMN default_issue_query_id INTEGER;
            UPDATE projects SET default_issue_query_id=1 WHERE id=1;
            UPDATE roles SET permissions=permissions || '- :save_queries\n- :manage_public_queries\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='view_time_entries save_queries';
        """)
        return tuple({**cred, "Origin": "https://redmine.example"} for cred in (oauth, key))

    def _time_query_client(self, mode="oauth+api-key"):
        return self._account_client(time_entry_mode="oauth+api-key", query_mode="oauth+api-key", query_write_mode=mode)

    async def test_time_atom_authorization_links_and_limits(self):
        oauth, key = self._time_write_credentials()
        self.db.executescript("""
            UPDATE time_entries SET created_on='2025-01-05 00:00:00',comments='<script>alert(1)</script>' WHERE id=1;
            UPDATE issues SET subject='Never include this subject',author_id=23 WHERE id=2;
            DELETE FROM member_roles WHERE member_id=5;
            INSERT INTO settings VALUES('feeds_limit','2'),('app_title','Outdoor & Co');
            INSERT INTO user_preferences(user_id,hide_mail) VALUES(21,1);
        """)
        path = "/projects/cookbook/time_entries.atom"
        async with self._time_menu_client() as client:
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(400, (await client.get(path + "?key=private", headers=key)).status_code)
            self.assertEqual(405, (await client.post(path, headers=key)).status_code)
            self.assertEqual(403, (await client.get("/projects/2/time_entries.atom", headers=key)).status_code)
            url = path + "?limit=1&from=2025-01-02&to=2025-01-02"
            response = await client.get(url, headers=oauth)
            self.assertEqual(200, response.status_code)
            self.assertTrue(response.headers["content-type"].startswith("application/atom+xml"))
            self.assertEqual("private, no-store", response.headers["cache-control"])
            self.assertEqual(b"", (await client.head(url, headers=oauth)).content)
            xml = ElementTree.fromstring(response.content)
            self.assertEqual("Outdoor & Co", xml.findtext("{*}author/{*}name"))
            self.assertEqual("https://redmine.example" + url, xml.find("{*}link").get("href"))
            entries = xml.findall("{*}entry")
            self.assertEqual(2, len(entries))
            self.assertEqual("2025-01-05T00:00:00Z", entries[0].findtext("{*}updated"))
            self.assertIn("issue_id=1", entries[0].findtext("{*}id"))
            self.assertNotIn("<script>", entries[0].findtext("{*}content"))
            self.assertNotIn("Never include", response.text)
            self.assertNotIn("Test@example.test", response.text)
            self.db.executescript("""
                UPDATE user_preferences SET hide_mail=0 WHERE user_id=21;
                UPDATE settings SET value='1' WHERE name='feeds_limit';
            """)
            response = await client.get("/time_entries.atom?user_id=me", headers=key)
            self.assertIn("Test@example.test", response.text)
            self.assertEqual(1, len(ElementTree.fromstring(response.content).findall("{*}entry")))
            empty = await client.get(path + "?from=2030-01-01", headers=key)
            self.assertEqual([], ElementTree.fromstring(empty.content).findall("{*}entry"))

    async def test_time_atom_language_markup_and_saved_visibility(self):
        oauth, key = self._time_query_credentials()
        self.db.executescript("""
            UPDATE users SET language='ja' WHERE id=21;
            UPDATE time_entries SET comments='**Checked**' WHERE id=1;
            UPDATE queries SET filters='---\nuser_id:\n  :operator: "="\n  :values:\n  - me\n' WHERE id=6;
            UPDATE roles SET time_entries_visibility='own' WHERE id=9;
        """)
        async with self._time_query_client() as client:
            path = "/projects/cookbook/time_entries.atom?user_id=me"
            response = await client.get(path, headers=oauth)
            self.assertEqual(200, response.status_code)
            self.assertIn("作業時間", response.text)
            self.assertNotIn("Follow up", response.text)
            self.assertIn("<strong>Checked</strong>", ElementTree.fromstring(response.content).findtext("{*}entry/{*}content"))
            saved = await client.get("/projects/1/time_entries.atom?query_id=6", headers=key)
            self.assertEqual(200, saved.status_code)
            self.assertIn("Checked", saved.text)
            self.assertNotIn("Follow up", saved.text)

    def _import_schema(self):
        self.db.executescript("""
            CREATE TABLE imports(id INTEGER PRIMARY KEY,user_id INTEGER,type TEXT,filename TEXT,settings TEXT,
                                 created_at TEXT,updated_at TEXT,total_items INTEGER,finished INTEGER);
            CREATE TABLE import_items(id INTEGER PRIMARY KEY,import_id INTEGER,position INTEGER,obj_id INTEGER,message TEXT);
            UPDATE roles SET permissions=permissions || '- :import_time_entries\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes=scopes || ' import_time_entries';
        """)

    def _user_import_credentials(self):
        oauth, key = self._account_credentials()
        self._field_schema()
        self._import_schema()
        self.db.executescript("""
            ALTER TABLE users ADD COLUMN hashed_password TEXT;
            ALTER TABLE users ADD COLUMN salt TEXT;
            ALTER TABLE users ADD COLUMN mail_notification TEXT;
            ALTER TABLE email_addresses RENAME TO original_addresses;
            CREATE TABLE email_addresses(id INTEGER PRIMARY KEY,user_id INTEGER,address TEXT,is_default INTEGER,
                                         notify INTEGER,created_on TEXT,updated_on TEXT);
            INSERT INTO email_addresses(user_id,address,is_default,notify)
                SELECT user_id,address,is_default,1 FROM original_addresses;
            INSERT INTO email_addresses(user_id,address,is_default,notify) VALUES(23,'owner@example.test',1,1);
            UPDATE users SET language='en' WHERE id=23;
            UPDATE tokens SET user_id=23;
            UPDATE oauth_access_tokens SET resource_owner_id=23,scopes='admin';
            UPDATE custom_fields SET field_format='list',possible_values='---\n- Red\n- Blue\n' WHERE id=41;
        """)
        user_mail.initialize(self.path)
        self.import_key = self.path.parent / "import.key"
        self.import_key.write_bytes(secrets.token_bytes(32))
        self.import_key.chmod(0o600)
        return tuple({**h, "Origin": "https://redmine.example"} for h in (oauth, key))

    def _user_delete_credentials(self):
        credentials = self._project_write_credentials()
        self._import_schema()
        self.db.executescript("""
            UPDATE users SET language='en' WHERE id IN (21,23);
            UPDATE email_addresses SET id=rowid WHERE id IS NULL;
            UPDATE oauth_access_tokens SET resource_owner_id=23,scopes='admin';
            INSERT INTO oauth_access_tokens(application_id,resource_owner_id) VALUES(1,21);
            CREATE TABLE oauth_access_grants(resource_owner_id INTEGER);
            INSERT INTO oauth_access_grants VALUES(21),(23);
            INSERT INTO tokens(action,user_id) VALUES('session',21),('autologin',21),('recovery',21),('api',21);
            ALTER TABLE reactions ADD COLUMN user_id INTEGER;
            INSERT INTO reactions VALUES('Issue',1,21);
            ALTER TABLE news ADD COLUMN author_id INTEGER;
            ALTER TABLE comments ADD COLUMN author_id INTEGER;
            ALTER TABLE messages ADD COLUMN author_id INTEGER;
            ALTER TABLE time_entries ADD COLUMN author_id INTEGER DEFAULT 21;
            ALTER TABLE time_entries ADD COLUMN user_id INTEGER DEFAULT 21;
            ALTER TABLE wiki_contents ADD COLUMN author_id INTEGER DEFAULT 21;
            ALTER TABLE wiki_content_versions ADD COLUMN author_id INTEGER;
            ALTER TABLE attachments ADD COLUMN digest TEXT;
            ALTER TABLE project_sprint_events ADD COLUMN actor_id INTEGER;
            INSERT INTO project_sprint_events VALUES(1,21);
            ALTER TABLE projects_webhooks ADD COLUMN webhook_id INTEGER;
            CREATE TABLE webhooks(id INTEGER PRIMARY KEY,user_id INTEGER);
            INSERT INTO webhooks VALUES(1,21),(2,23);
            INSERT INTO projects_webhooks VALUES(1,1),(1,2);
            INSERT INTO changesets(id,user_id) VALUES(1,21);
            UPDATE projects SET default_assigned_to_id=21 WHERE id=1;
            UPDATE issues SET assigned_to_id=21 WHERE id=1;
            INSERT INTO journal_details VALUES(8,1,'attr','assigned_to_id','21','23'),(9,1,'attr','assigned_to_id','23','21'),
                (10,1,'attr','status_id','21','23');
            INSERT INTO groups_users VALUES(22,21);
            INSERT INTO user_preferences(user_id,hide_mail) VALUES(21,1);
            UPDATE queries SET user_id=21 WHERE id IN (1,2,5);
            INSERT INTO custom_fields(id,type,field_format) VALUES(71,'IssueCustomField','user'),(72,'UserCustomField','attachment');
            INSERT INTO custom_values VALUES(91,'Issue',1,71,'21'),(92,'Issue',1,71,'23'),(93,'Issue',1,51,'21');
            INSERT INTO imports(user_id,type,filename,finished,settings)
                VALUES(21,'UserImport',lower(hex(zeroblob(28))),0,'{"python_user_import":1,"data":"staged"}'),
                      (21,'UserImport',lower(hex(zeroblob(16))),0,'Rails'),
                      (23,'UserImport',lower(hex(zeroblob(28))),0,'{"python_user_import":1,"data":"other"}');
        """)
        user_mail.initialize(self.path)
        return credentials

    def _user_bulk_client(self, **options):
        modes = dict.fromkeys(("user_index_mode", "user_bulk_mode", "user_write_mode", "user_delete_mode"), "oauth+api-key")
        return self._account_client(**(modes | options))

    async def test_user_bulk_listing_and_modes(self):
        oauth, key = self._user_delete_credentials()
        self.db.executescript("UPDATE users SET firstname='<Alice & Bob>' WHERE id=21;")
        async with self._account_client() as client:
            self.assertEqual(404, (await client.get("/users", headers=key)).status_code)
        async with self._account_client(user_index_mode="oauth+api-key") as client:
            page = await client.get("/users", headers=key)
            self.assertEqual(200, page.status_code)
            self.assertNotIn('name="ids[]"', page.text)
            self.assertNotIn("Import CSV", page.text)
        async with self._user_bulk_client(scheme="http") as client:
            self.assertEqual(403, (await client.get("/users", headers=key)).status_code)
        async with self._user_bulk_client(user_bulk_mode="oauth") as client:
            self.assertEqual(401, (await client.get("/users")).status_code)
            self.assertEqual(405, (await client.get("/users/bulk_lock", headers=key)).status_code)
            self.assertNotIn('name="ids[]"', (await client.get("/users", headers=key)).text)
            denied = await client.post("/users/bulk_lock", headers={**key, "Origin": "https://redmine.example"},
                                       data={"ids[]": "21"})
            self.assertEqual(403, denied.status_code)
            self.assertEqual(b"", (await client.head("/users", headers=oauth)).content)
            page = await client.get("/users?status=*&sort=mail", headers=oauth)
            self.assertEqual(200, page.status_code)
            self.assertIn("no-store", page.headers["cache-control"])
            self.assertIn("script-src 'nonce-", page.headers["content-security-policy"])
            self.assertIn("&lt;Alice &amp; Bob&gt;", page.text)
            self.assertIn('name="ids[]" value="21"', page.text)
            self.assertNotIn('name="ids[]" value="23"', page.text)
            by_mail = await client.get("/users?name=Test%40example.test", headers=oauth)
            self.assertIn('id="user-21"', by_mail.text)
            self.assertNotIn('id="user-23"', by_mail.text)
            self.assertIn('offset=1', (await client.get("/users?limit=1", headers=oauth)).text)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            self.assertEqual(403, (await client.get("/users", headers=oauth)).status_code)
            self.db.executescript("UPDATE users SET admin=0 WHERE id=23;")
            self.assertEqual(403, (await client.get("/users", headers=key)).status_code)

    async def test_user_bulk_selection_and_status(self):
        oauth, key = self._user_delete_credentials()
        headers = {**oauth, "Origin": "https://redmine.example"}
        lock = "/users/bulk_lock"
        data = {"ids[]": ["6", "21", "22", "23", "999", "21"]}
        self.db.executescript("""
            UPDATE users SET admin=1 WHERE id=21;
            INSERT INTO users(id,type,status,admin,login) VALUES(24,'User',0,0,'anonymous');
        """)
        async with self._user_bulk_client(user_delete_mode="off") as client:
            self.assertNotIn("Review deletion", (await client.get("/users", headers=oauth)).text)
            self.assertEqual(403, (await client.post("/users/bulk_destroy", headers=headers, data=data)).status_code)
            self.assertEqual(403, (await client.post(lock, headers=oauth, data=data)).status_code)
            self.assertEqual(400, (await client.post(lock + "?ids[]=21", headers=headers, data=data)).status_code)
            for ids in (["0"], ["21", "bad"], ["21"] * 101):
                self.assertEqual(400, (await client.post(lock, headers=headers, data={"ids[]": ids})).status_code)
            empty = await client.post(lock, headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
                                      content=b"")
            self.assertEqual(422, empty.status_code)
            self.assertIn("Select at least one user", empty.text)
            invalid = await client.post(lock, headers=headers, data={"ids[]": ["6", "22", "23", "24", "999"]})
            self.assertEqual(404, invalid.status_code)
            for _ in range(2):
                locked = await client.post(lock, headers=headers, data=data)
                self.assertEqual(302, locked.status_code)
                self.assertEqual("/users", locked.headers["location"])
            self.assertEqual([(3,), (1,)], self.db.execute("SELECT status FROM users WHERE id IN (21,23) ORDER BY id").fetchall())
            self.assertEqual([("api",)], self.db.execute("SELECT action FROM tokens WHERE user_id=21").fetchall())
            self.assertEqual("owner@example.test", user_mail.queue.claim(self.path)[1]["To"])
            self.assertIsNone(user_mail.queue.claim(self.path))
            unlocked = await client.post("/users/bulk_unlock", headers={**key, "Origin": headers["Origin"]}, data=data)
            self.assertEqual(302, unlocked.status_code)
            self.assertEqual((1,), self.db.execute("SELECT status FROM users WHERE id=21").fetchone())
            recipients = [user_mail.queue.claim(self.path)[1]["To"] for _ in range(2)]
            self.assertCountEqual(["Test@example.test", "owner@example.test"], recipients)
            self.assertIsNone(user_mail.queue.claim(self.path))

    async def test_user_bulk_localized_review_and_fresh_authorization(self):
        _, key = self._user_delete_credentials()
        headers = {**key, "Origin": "https://redmine.example"}
        path = "/users/bulk_destroy"
        data = {"ids[]": ["21", "23"], "_method": "delete"}
        self.db.executescript("UPDATE users SET language='ja' WHERE id=23;")
        async with self._user_bulk_client(user_write_mode="off") as client:
            empty = await client.post(path, headers=headers, data={"_method": "delete"})
            self.assertEqual(422, empty.status_code)
            self.assertEqual(403, (await client.post("/users/bulk_lock", headers=headers, data={"ids[]": "21"})).status_code)
            review = await client.post(path, headers=headers, data={**data, "confirm": "はい"})
            self.assertEqual(200, review.status_code)
            self.assertNotIn("Lock instead", review.text)
            self.assertIn("<strong>はい</strong>", review.text)
            self.assertNotIn('name="ids[]" value="23"', review.text)
            data["revision"] = review.text.split('name="revision" value="')[1].split('"')[0]
            wrong = await client.post(path, headers=headers, data={**data, "confirm": "Yes"})
            self.assertEqual(200, wrong.status_code)
            self.assertIn("did not match", wrong.text)
            data["confirm"] = "はい"
            self.db.executescript("UPDATE users SET admin=0 WHERE id=23;")
            self.assertEqual(403, (await client.post(path, headers=headers, data=data)).status_code)
            self.db.executescript("UPDATE users SET admin=1 WHERE id=23; UPDATE users SET login='changed' WHERE id=21;")
            self.assertEqual(409, (await client.post(path, headers=headers, data=data)).status_code)
            self.assertIsNotNone(self.db.execute("SELECT 1 FROM users WHERE id=21").fetchone())

    async def test_user_bulk_removal_atomicity(self):
        oauth, key = self._user_delete_credentials()
        project_jobs.initialize(self.path)
        self.db.executescript("""
            INSERT INTO users(id,type,status,admin,firstname,lastname,login,language)
                VALUES(24,'User',2,0,'Other','Name','pending','en');
            INSERT INTO python_project_deletions(project_id,user_id,as_admin,tree_json,created_on)
                VALUES(1,24,0,'[]',datetime('now'));
        """)
        headers = {**oauth, "Origin": "https://redmine.example"}
        path = "/users/bulk_destroy"
        data = {"ids[]": ["23", "24", "21"]}
        async with self._user_bulk_client() as client:
            self.assertEqual(400, (await client.post(path, headers=headers, data=data)).status_code)
            review = await client.request("DELETE", path, headers=headers, data=data)
            self.assertEqual(200, review.status_code)
            self.assertIn("Lock instead", review.text)
            data["revision"] = review.text.split('name="revision" value="')[1].split('"')[0]
            data["confirm"] = "Yes"
            self.assertEqual(503, (await client.request("DELETE", path, headers=headers, data=data)).status_code)
            self.assertEqual((3,), self.db.execute("SELECT count(*) FROM users WHERE id IN (21,23,24)").fetchone())
            self.assertIsNotNone(self.db.execute("SELECT 1 FROM tokens WHERE user_id=21").fetchone())
            self.db.executescript("DELETE FROM python_project_deletions")
            result = await client.post(path, headers={**key, "Origin": headers["Origin"]}, data={**data, "_method": "delete"})
            self.assertEqual(302, result.status_code)
            self.assertEqual([(23,)], self.db.execute("SELECT id FROM users WHERE id IN (21,23,24)").fetchall())
            self.assertEqual(404, (await client.request("DELETE", path, headers=headers, data=data)).status_code)

    async def test_user_delete_modes_targets_and_ambiguous_lock(self):
        oauth, key = self._user_delete_credentials()
        path = "/users/21.json"
        async with self._account_client(user_write_mode="oauth+api-key") as client:
            self.assertEqual(405, (await client.delete(path, headers=key)).status_code)
        async with self._account_client(user_delete_mode="oauth", scheme="http") as client:
            self.assertEqual(403, (await client.delete(path, headers=oauth)).status_code)
        async with self._account_client(user_delete_mode="oauth") as client:
            self.assertEqual(405, (await client.delete("/users.json", headers=oauth)).status_code)
            self.assertEqual(405, (await client.post(path, headers=oauth, json={})).status_code)
            self.assertEqual(401, (await client.delete(path)).status_code)
            self.assertEqual(403, (await client.delete(path, headers=key)).status_code)
            for uid in (6, 22, 999):
                self.assertEqual(404, (await client.delete(f"/users/{uid}.xml", headers=oauth)).status_code)
            for query in ("?lock=0", "?lock=false", "?lock=", "?lock=1&lock=1", "?other=1"):
                self.assertEqual(400, (await client.delete(path + query, headers=oauth)).status_code)
            for body in ({}, {"lock": False}, {"lock": 1.0}, {"lock": True, "user": {}}):
                self.assertEqual(400, (await client.request("DELETE", path, headers=oauth, json=body)).status_code)
            result = await client.request("DELETE", path + "?lock=1", headers=oauth, json={"lock": True})
            self.assertEqual(400, result.status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            self.assertEqual(403, (await client.delete(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin'; UPDATE users SET admin=0 WHERE id=23;")
            self.assertEqual(403, (await client.delete(path, headers=oauth)).status_code)
        self.assertEqual((1,), self.db.execute("SELECT status FROM users WHERE id=21").fetchone())

    async def test_user_delete_self_requires_unsubscribe_and_another_active_admin(self):
        oauth, key = self._user_delete_credentials()
        path = "/users/current.json"
        async with self._account_client(user_delete_mode="oauth+api-key") as client:
            self.assertEqual(422, (await client.delete(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE users SET admin=1,status=3 WHERE id=21;")
            self.assertEqual(422, (await client.delete("/users/23.xml?lock=1", headers=key)).status_code)
            self.db.executescript("UPDATE users SET status=1 WHERE id=21; INSERT INTO settings VALUES('unsubscribe','0');")
            self.assertEqual(422, (await client.delete(path, headers=key)).status_code)
            self.db.executescript("UPDATE settings SET value='1' WHERE name='unsubscribe'; UPDATE tokens SET updated_on=NULL;")
            with patch("python_core_user_deletion.enqueue", side_effect=ValueError("Interrupted")):
                self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            self.assertEqual((None,), self.db.execute("SELECT updated_on FROM tokens WHERE user_id=23").fetchone())
            self.assertEqual(204, (await client.delete(path, headers=key)).status_code)
            for credential in (oauth, key):
                self.assertEqual(401, (await client.delete(path, headers=credential)).status_code)
        self.assertIsNone(self.db.execute("SELECT 1 FROM users WHERE id=23").fetchone())
        self.assertIsNone(self.db.execute("SELECT 1 FROM tokens WHERE user_id=23").fetchone())
        message = user_mail.queue.claim(self.path)[1]
        self.assertEqual("Test@example.test", message["To"])
        self.assertIn("removed", message.get_body(("plain",)).get_content())
        self.assertIsNone(user_mail.queue.claim(self.path))

    async def test_user_delete_lock_only_and_repeat(self):
        oauth, key = self._user_delete_credentials()
        self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
        async with self._account_client(user_delete_mode="oauth+api-key") as client:
            path = "/users/21.xml"
            result = await client.request("DELETE", path, headers={**key, "Content-Type": "application/xml"},
                                          content=b'<lock type="boolean">true</lock>')
            self.assertEqual(204, result.status_code)
            for options in ({"json": {"lock": True}}, {"data": {"lock": "1"}}, {"params": {"lock": "on"}}):
                repeated = await client.request("DELETE", path, headers=oauth, **options)
                self.assertEqual(204, repeated.status_code)
            self.assertEqual((3,), self.db.execute("SELECT status FROM users WHERE id=21").fetchone())
            self.assertEqual([(41, "A"), (41, "B"), (42, "hidden item"), (72, None)], self.db.execute(
                "SELECT custom_field_id,value FROM custom_values WHERE customized_type='Principal' "
                "AND customized_id=21 ORDER BY id").fetchall())
            self.assertEqual([("api",)], self.db.execute("SELECT action FROM tokens WHERE user_id=21").fetchall())
            self.assertIsNotNone(self.db.execute("SELECT 1 FROM oauth_access_tokens WHERE resource_owner_id=21").fetchone())
            self.assertIsNotNone(self.db.execute("SELECT 1 FROM members WHERE user_id=21").fetchone())
            self.assertEqual("owner@example.test", user_mail.queue.claim(self.path)[1]["To"])
            self.assertEqual(204, (await client.delete(path, headers=oauth)).status_code)
            self.assertIsNone(user_mail.queue.claim(self.path))

    async def test_user_delete_history_grants_and_retained_references(self):
        oauth, key = self._user_delete_credentials()
        async with self._account_client(user_delete_mode="oauth+api-key") as client:
            results = await asyncio.gather(*(client.delete("/users/21.json", headers=h) for h in (oauth, key)))
            self.assertEqual([204, 404], sorted(r.status_code for r in results))
        for table in ("members", "groups_users", "watchers", "tokens", "email_addresses", "user_preferences",
                      "reactions", "webhooks"):
            self.assertIsNone(self.db.execute(f"SELECT 1 FROM {table} WHERE user_id=21").fetchone(), table)
        for table in ("oauth_access_grants", "oauth_access_tokens"):
            self.assertEqual([(23,)], self.db.execute(f"SELECT resource_owner_id FROM {table}").fetchall())
        self.assertIsNone(self.db.execute("SELECT 1 FROM member_roles WHERE member_id IN (1,5,6,7)").fetchone())
        self.assertEqual([(1, 2)], self.db.execute("SELECT * FROM projects_webhooks").fetchall())
        self.assertEqual((6, None), self.db.execute("SELECT author_id,assigned_to_id FROM issues WHERE id=1").fetchone())
        self.assertEqual((6, 21), self.db.execute("SELECT user_id,author_id FROM time_entries LIMIT 1").fetchone())
        self.assertEqual((6, 6), self.db.execute("SELECT user_id,updated_by_id FROM journals WHERE id=1").fetchone())
        self.assertEqual([("6", "23"), ("23", "6"), ("21", "23")], self.db.execute(
            "SELECT old_value,value FROM journal_details WHERE id>=8 ORDER BY id").fetchall())
        self.assertEqual([(1, 6), (5, 6)], self.db.execute(
            "SELECT id,user_id FROM queries WHERE id IN (1,2,5) ORDER BY id").fetchall())
        self.assertEqual([(92,), (93,)], self.db.execute("SELECT id FROM custom_values WHERE id>=91 ORDER BY id").fetchall())
        self.assertIsNone(self.db.execute("SELECT id FROM custom_values WHERE customized_type='Principal'").fetchone())
        self.assertEqual((None,), self.db.execute("SELECT actor_id FROM project_sprint_events").fetchone())
        self.assertEqual((None,), self.db.execute("SELECT user_id FROM changesets").fetchone())
        self.assertEqual([(1, '{"python_user_import":1,"cancelled":true}'), (0, "Rails"),
                          (0, '{"python_user_import":1,"data":"other"}')], self.db.execute(
            "SELECT finished,settings FROM imports ORDER BY id").fetchall())

    async def test_user_delete_refuses_ambiguous_history_and_pending_project_jobs(self):
        oauth, _ = self._user_delete_credentials()
        project_jobs.initialize(self.path)
        async with self._account_client(user_delete_mode="oauth") as client:
            for change, restore in (
                    ("UPDATE users SET status=1 WHERE id=6", "UPDATE users SET status=0 WHERE id=6"),
                    ("UPDATE member_roles SET inherited_from=2 WHERE id=1", "UPDATE member_roles SET inherited_from=NULL WHERE id=1"),
                    ("INSERT INTO active_storage_attachments VALUES('User',21)", "DELETE FROM active_storage_attachments"),
                    ("INSERT INTO python_project_deletions(project_id,user_id,as_admin,tree_json,created_on) "
                     "VALUES(1,21,0,'[]',datetime('now'))", "DELETE FROM python_project_deletions")):
                self.db.executescript(change)
                self.assertEqual(503, (await client.delete("/users/21.json", headers=oauth)).status_code)
                self.assertIsNotNone(self.db.execute("SELECT 1 FROM members WHERE user_id=21").fetchone())
                self.assertIsNotNone(self.db.execute("SELECT 1 FROM users WHERE id=21").fetchone())
                self.db.executescript(restore)

    async def test_user_delete_attachment_cleanup_after_commit_and_rollback(self):
        oauth, key = self._user_delete_credentials()
        root = self._file_storage()
        self.db.executescript("""
            UPDATE users SET admin=1 WHERE id=21;
            INSERT INTO custom_values VALUES(94,'Principal',21,72,'4');
        """)
        names = ["241205010101_resume.txt", "241205010102_shared.txt"]
        with self.db:
            for aid, name in enumerate(names, 4):
                (root / name).write_bytes(b"example")
                self.db.execute("""
                    INSERT INTO attachments(id,author_id,container_type,container_id,disk_filename,digest,filesize)
                    VALUES(?,21,'CustomValue',94,?,?,7)
                """, (aid, name, hashlib.sha256(b"example").hexdigest()))
            self.db.execute("UPDATE attachments SET disk_filename=? WHERE id=1", (names[1],))
        async with self._account_client(user_delete_mode="oauth+api-key", files=root, attachment_write_mode="oauth") as client:
            path = "/users/21.xml"
            self.db.executescript("UPDATE custom_values SET custom_field_id=999 WHERE id=94;")
            self.assertEqual(503, (await client.delete(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE custom_values SET custom_field_id=72 WHERE id=94;")
            self.assertEqual(503, (await client.delete(path, headers=key)).status_code)
            with patch("python_core_user_deletion.enqueue", side_effect=ValueError("Interrupted")):
                self.assertEqual(503, (await client.delete(path, headers=oauth)).status_code)
            self.assertIsNotNone(self.db.execute("SELECT 1 FROM users WHERE id=21").fetchone())
            self.assertEqual(5, self.db.execute("SELECT count(*) FROM attachments").fetchone()[0])
            self.assertEqual(0, self.db.execute("SELECT count(*) FROM python_attachment_removals").fetchone()[0])
            self.assertTrue(all((root / name).is_file() for name in names))
            self.assertEqual(204, (await client.delete(path, headers=oauth)).status_code)
        self.assertFalse((root / names[0]).exists())
        self.assertTrue((root / names[1]).is_file())
        self.assertEqual([(1, 6), (2, 6), (3, 6)], self.db.execute(
            "SELECT id,author_id FROM attachments ORDER BY id").fetchall())

    def _user_write_credentials(self):
        credentials = self._user_import_credentials()
        self._membership_write_schema()
        self.db.executescript("""
            ALTER TABLE user_preferences ADD COLUMN time_zone TEXT;
            INSERT INTO users(id,type,status,admin,lastname) VALUES(40,'Group',1,0,'Reviewers');
            INSERT INTO members(id,user_id,project_id) VALUES(10,40,1);
            INSERT INTO member_roles(id,member_id,role_id) VALUES(40,10,9);
            UPDATE projects SET inherit_members=1 WHERE id=6;
        """)
        return credentials

    async def test_user_export_requires_admin_and_read_access(self):
        oauth, key = self._user_write_credentials()
        async with self._account_client() as client:
            self.assertEqual(404, (await client.get("/users.csv", headers=key)).status_code)
        async with self._account_client(user_index_mode="oauth", scheme="http") as client:
            self.assertEqual(403, (await client.get("/users.csv", headers=oauth)).status_code)
        async with self._account_client(user_index_mode="oauth") as client:
            self.assertEqual(401, (await client.get("/users.csv")).status_code)
            self.assertEqual(403, (await client.get("/users.csv", headers=key)).status_code)
            self.assertEqual(405, (await client.post("/users.csv", headers=oauth)).status_code)
            response = await client.head("/users.csv", headers=oauth)
            self.assertEqual(200, response.status_code)
            self.assertEqual(b"", response.content)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertIn("users.csv", response.headers["content-disposition"])
            self.assertIn("text/csv", response.headers["content-type"])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            self.assertEqual(403, (await client.get("/users.csv", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin'; UPDATE users SET admin=0 WHERE id=23;")
            self.assertEqual(403, (await client.get("/users.csv", headers=oauth)).status_code)

    async def test_user_export_filter_column_and_value_scope(self):
        oauth, key = self._user_write_credentials()
        self.db.executescript("""
            UPDATE custom_fields SET is_filter=1,name='=<Skills>' WHERE id=41;
            UPDATE custom_fields SET format_store='---\nfull_width_layout: "1"\n' WHERE id=42;
            UPDATE users SET twofa_scheme='totp',auth_source_id=1,firstname=' +example',hashed_password='excluded' WHERE id=21;
            INSERT INTO users(id,type,status,admin,login) VALUES(24,'User',3,0,'locked');
            INSERT INTO queries(id,type,name,visibility,filters,column_names)
                VALUES(9,'UserQuery','My users',0,'---\ncf_41:\n  :operator: "="\n  :values:\n  - A\n',
                       '---\n- :mail\n- :cf_42\n- :cf_41\n');
        """)
        async with self._account_client(user_index_mode="oauth+api-key") as client:
            listing = await client.get("/users?status=*&limit=1&sort=login:desc", headers=key)
            form = listing.text.split('action="/users.csv">')[1].split("</form>")[0]
            self.assertIn("=&lt;Skills&gt;", form)
            self.assertIn('name="sort" value="login:desc"', form)
            self.assertIn('name="status" value="*"', form)
            self.assertNotIn('name="limit"', form)
            path = "/users.csv?limit=1&offset=1&status=*&sort=login:desc&c[]=login&c[]=admin"
            self.assertEqual(b"Login,Administrator\ntest,No\nother,Yes\nlocked,No\n",
                             (await client.get(path, headers=oauth)).content)
            path = "/users.csv?query_id=9&encoding=UTF-8&c[]=login"
            response = await client.get(path, headers=key)
            self.assertIn("my_users.csv", response.headers["content-disposition"])
            self.assertEqual('Email,Private,"\t=<Skills>"\nTest@example.test,hidden item,"A, B"\n',
                             response.content.decode("utf-8-sig"))
            path = "/users.csv?cf_41=A&c[]=all_inline&field_separator=%3B"
            response = await client.get(path, headers=key)
            self.assertEqual(200, response.status_code)
            self.assertIn(b'"\t +example"', response.content)
            self.assertIn(b"Directory;Authenticator app;A, B", response.content)
            for term in (b"unrelated", b"hidden item", b"excluded", b"other@example.test", b"locked"):
                self.assertNotIn(term, response.content)
            path = "/users.csv?f[]=login&op[login]=%3D&v[login][]=locked&c[]=login"
            self.assertEqual(b"Login\nlocked\n", (await client.get(path, headers=key)).content)

    async def test_user_export_localized_dates_and_typed_fields(self):
        _, key = self._user_write_credentials()
        self.db.executescript("""
            UPDATE users SET language='ja' WHERE id=23;
            INSERT INTO user_preferences(user_id,time_zone) VALUES(23,'Tokyo');
            INSERT INTO custom_fields(id,type,name,field_format) VALUES
                (90,'UserCustomField','Rate','float'),(91,'UserCustomField','Level','enumeration'),
                (92,'UserCustomField','Start','date'),(93,'UserCustomField','Active','bool');
            INSERT INTO custom_field_enumerations VALUES(6,91,1,1,'Silver'),(6,94,1,1,'unrelated');
            INSERT INTO custom_values VALUES(90,'Principal',21,90,'12.5'),(91,'Principal',21,91,'6'),
                (92,'Principal',21,92,'2026-04-01'),(93,'Principal',21,93,'1');
        """)
        async with self._user_editor_client() as client:
            path = "/users.csv?login=test&c[]=created_on&c[]=cf_90&c[]=cf_91&c[]=cf_92&c[]=cf_93"
            response = await client.get(path, headers=key)
            self.assertEqual(200, response.status_code)
            self.assertEqual(["2020/01/02 12:04,12.50,Silver,2026/04/01,はい"],
                             response.content.decode("cp932").splitlines()[1:])

    async def test_user_export_attachment_ownership_and_unselected_settings(self):
        _, key = self._user_delete_credentials()
        self.db.executescript("""
            UPDATE custom_fields SET name='File' WHERE id=72;
            UPDATE custom_fields SET format_store='unsupported' WHERE id=41;
            INSERT INTO custom_values VALUES(94,'Principal',21,72,'74'),(95,'Principal',23,72,'74');
            INSERT INTO attachments(id,container_type,container_id,filename) VALUES(74,'CustomValue',94,'owned.txt');
        """)
        async with self._user_editor_client() as client:
            response = await client.get("/users.csv?c[]=login&c[]=cf_72", headers=key)
            self.assertEqual(200, response.status_code)
            self.assertEqual(b'Login,File\nother,\ntest,owned.txt\n', response.content)

    async def test_user_export_rejects_ambiguous_queries_and_oversized_results(self):
        _, key = self._user_write_credentials()
        self.db.executescript("INSERT INTO settings(name,value) VALUES('twofa','0');")
        async with self._user_editor_client() as client:
            for query in ("c[]=hashed_password", "c[]=twofa_scheme", "c[]=login&c[]=login", "c[]=cf_999",
                          "f[]=status", "op[login]=*", "v[login][]=test", "status=1&status=3", "cf_42=X",
                          "query_id=1&f[]=", "f[]=&status=1", "field_separator=x", "fields[]=&f[]=",
                          "c[]=login&query[column_names][]=mail", "encoding=invalid", "name=%FF", "sort=unknown"):
                response = await client.get("/users.csv?" + query, headers=key)
                self.assertEqual(400, response.status_code, query)
            for limit in ("python_core_user_export.MAX_VALUES", "python_core_user_export.MAX_OUTPUT",
                          "python_core_time_columns.MAX_OUTPUT"):
                with patch(limit, 1):
                    response = await client.get("/users.csv", headers=key)
                    self.assertEqual(422, response.status_code)
                    self.assertNotIn("content-disposition", response.headers)
                    self.assertNotIn("Test@example.test", response.text)
            with patch("python_core_user_export.MAX_COLUMNS", 1):
                response = await client.get("/users.csv?c[]=login&c[]=mail", headers=key)
                self.assertEqual(422, response.status_code)

    def _user_editor_client(self, **options):
        modes = dict.fromkeys(("user_index_mode", "user_write_mode", "group_write_mode"), "oauth+api-key")
        return self._account_client(**(modes | options))

    async def _user_revision(self, client, headers, uid=None):
        response = await client.get(f"/users/{uid}/edit" if uid else "/users/new", headers=headers)
        self.assertEqual(200, response.status_code)
        return response.text.split('name="revision" value="')[1].split('"')[0]

    def _member_admin_client(self, **options):
        return self._user_editor_client(**({"membership_mode": "oauth+api-key",
                                            "membership_write_mode": "oauth+api-key"} | options))

    async def test_member_admin_user_tab_permissions_and_mail(self):
        oauth, key = self._user_write_credentials()
        self.db.executescript("""
            UPDATE users SET mail_notification='selected' WHERE id=21;
            UPDATE members SET mail_notification=1 WHERE id=1;
        """)
        url = "/users/21/edit?tab=memberships"
        base = "/users/21/memberships"
        async with self._user_editor_client() as client:
            self.assertEqual(403, (await client.get(url, headers=key)).status_code)
        async with self._member_admin_client(user_write_mode="off") as client:
            result = await client.get(url, headers=key)
            self.assertEqual(200, result.status_code)
            self.assertNotIn("Edit roles", result.text)
            self.assertIn("Notifications on", result.text)
            self.assertEqual(1, result.text.count("Reviewer &amp; editor (inherited)"))
            self.assertIn("Internal", result.text)
            self.assertIn("Closed", result.text)
            self.assertNotIn("Archive", result.text)
            self.assertEqual(403, (await client.get(base + "/new", headers=key)).status_code)
        async with self._member_admin_client() as client:
            self.assertIn(url, (await client.get("/users/21/edit", headers=key)).text)
            self.assertIn(url, (await client.get("/users", headers=key)).text)
            self.assertEqual(404, (await client.get("/users/22/edit?tab=memberships", headers=key)).status_code)
            self.assertEqual(404, (await client.get(base + "/2/edit", headers=key)).status_code)
            self.assertEqual(403, (await client.get(base + "/6/edit", headers=key)).status_code)
            form = await client.get(base + "/1/edit", headers=key)
            self.assertIn('value="8" checked disabled', form.text)
            self.assertNotIn("Remove project", form.text)
            revision = await self._group_revision(client, key, base + "/1/edit")
            change = {"revision": revision, "_method": "put", "membership[role_ids][]": ""}
            failed = await client.post(base + "/1", headers={**key, "Origin": "https://other.example"}, data=change)
            self.assertEqual(403, failed.status_code)
            self.assertEqual(302, (await client.post(base + "/1", headers=oauth, data=change)).status_code)
            self.assertEqual(409, (await client.post(base + "/1", headers=key, data=change)).status_code)
            self.assertEqual((1,), self.db.execute("SELECT mail_notification FROM members WHERE id=1").fetchone())
            self.assertEqual([(8,), (8,)], self.db.execute("SELECT role_id FROM member_roles WHERE member_id=1").fetchall())
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='manage_members';")
            self.assertEqual(403, (await client.get(url, headers=oauth)).status_code)

    async def test_member_admin_bulk_projects_propagation_and_removal(self):
        _, key = self._user_write_credentials()
        self.db.executescript("UPDATE projects SET inherit_members=1 WHERE id=3;")
        base = "/users/21/memberships"
        async with self._member_admin_client() as client:
            form = await client.get(base + "/new", headers=key)
            self.assertIn('value="1" disabled', form.text)
            revision = await self._group_revision(client, key, base + "/new")
            data = {"revision": revision, "membership[project_ids][]": ["2", "5"], "membership[role_ids][]": "9"}
            self.assertEqual(403, (await client.post(base, headers=key, data=data)).status_code)
            self.assertFalse(self.db.execute("SELECT 1 FROM member_roles WHERE member_id=5 AND role_id=9").fetchone())
            data["membership[project_ids][]"] = ["2", "3"]
            result = await client.post(base, headers=key, data=data)
            self.assertEqual(302, result.status_code)
            self.assertEqual("/users/21/edit?tab=memberships", result.headers["location"])
            mid, = self.db.execute("SELECT id FROM members WHERE user_id=21 AND project_id=3").fetchone()
            self.assertEqual((1, 1), self.db.execute(
                "SELECT count(*),count(inherited_from) FROM member_roles WHERE member_id=?", (mid,)).fetchone())
            remove = {"revision": await self._group_revision(client, key, f"{base}/{mid}/edit"),
                      "_method": "delete", "confirm": "1"}
            self.assertEqual(422, (await client.post(f"{base}/{mid}", headers=key, data=remove)).status_code)
            remove["revision"] = await self._group_revision(client, key, base + "/5/edit")
            self.assertEqual(302, (await client.post(base + "/5", headers=key, data=remove)).status_code)
            self.assertFalse(self.db.execute("SELECT 1 FROM members WHERE id IN (?,5)", (mid,)).fetchall())

    async def test_member_admin_project_settings_search_write_and_csv(self):
        oauth, key = self._user_write_credentials()
        base = "/projects/cookbook/memberships"
        settings = "/projects/cookbook/settings/members"
        async with self._member_admin_client(membership_write_mode="off") as client:
            self.assertEqual(401, (await client.get(settings)).status_code)
            self.assertNotIn("Add members", (await client.get(settings, headers=key)).text)
            self.assertEqual(403, (await client.get(base + "/new", headers=key)).status_code)
        async with self._member_admin_client() as client:
            response = await client.get("/projects/1/settings?tab=members", headers=key)
            self.assertEqual(200, response.status_code)
            self.assertIn("QA &amp; Ops", response.text)
            self.assertIn("Download CSV", response.text)
            self.assertEqual(403, (await client.get("/projects/4/settings/members", headers=key)).status_code)
            self.db.executescript("INSERT INTO settings(name,value) VALUES('user_format','lastname_firstname');")
            form = await client.get(base + "/autocomplete?q=Other", headers=key)
            self.assertIn("User Other", form.text)
            self.db.executescript("DELETE FROM settings WHERE name='user_format';")
            self.assertIn('value="23"', form.text)
            self.assertNotIn('value="21"', form.text)
            revision = await self._group_revision(client, key, base + "/new")
            data = {"revision": revision, "membership[user_ids][]": ["23", "21"], "membership[role_ids][]": "8"}
            self.assertEqual(403, (await client.post(base, headers=key, data=data)).status_code)
            data["membership[user_ids][]"] = ["23"]
            self.assertEqual(302, (await client.post(base, headers=key, data=data)).status_code)
            self.assertEqual(409, (await client.post(base, headers=key, data=data)).status_code)
            mid, = self.db.execute("SELECT id FROM members WHERE user_id=23 AND project_id=1").fetchone()
            url = f"/memberships/{mid}"
            export = await client.get(base + ".csv?encoding=utf-8", headers=oauth)
            self.assertEqual(200, export.status_code)
            self.assertIn("cookbook-members.csv", export.headers["content-disposition"])
            self.assertIn("Other User,User,Reviewer & editor,Cookbook", export.content.decode("utf-8-sig"))
            self.assertEqual(400, (await client.get(base + ".csv?encoding=no", headers=key)).status_code)
            revision = await self._group_revision(client, key, url + "/edit")
            change = {"revision": revision, "membership[role_ids][]": "9"}
            self.assertEqual(302, (await client.patch(url, headers=key, data=change)).status_code)
            delete = {"revision": await self._group_revision(client, key, url + "/edit"), "_method": "delete"}
            self.assertEqual(422, (await client.post(url, headers=key, data=delete)).status_code)
            self.assertEqual(302, (await client.post(url, headers=key, data={**delete, "confirm": "1"})).status_code)
            self.assertFalse(self.db.execute("SELECT 1 FROM members WHERE id=?", (mid,)).fetchone())

    async def test_member_admin_project_manager_visibility_and_protected_roles(self):
        oauth, key = self._user_write_credentials()
        self.db.executescript("""
            UPDATE oauth_access_tokens SET resource_owner_id=21,scopes='view_members';
            UPDATE roles SET all_roles_managed=0,users_visibility='members_of_visible_projects';
            INSERT INTO roles_managed_roles VALUES(9,8);
            INSERT INTO users(id,type,status,admin,firstname,lastname,login) VALUES(41,'User',1,0,'Hidden','User','hidden');
        """)
        base = "/projects/cookbook/memberships"
        async with self._member_admin_client() as client:
            self.assertEqual(200, (await client.get(base + ".csv", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get(base + "/new", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='manage_members';")
            self.assertEqual(403, (await client.get(base + ".csv", headers=oauth)).status_code)
            form = await client.get(base + "/new", headers=oauth)
            self.assertNotIn("Hidden", form.text)
            self.assertNotIn("Manager", form.text)
            data = {"revision": await self._group_revision(client, oauth, base + "/new"),
                    "membership[user_id]": "41", "membership[role_ids][]": "8"}
            self.assertEqual(403, (await client.post(base, headers=oauth, data=data)).status_code)
            data["membership[user_id]"] = "23"
            data["membership[role_ids][]"] = "9"
            self.assertEqual(403, (await client.post(base, headers=oauth, data=data)).status_code)
            form = await client.get("/memberships/10/edit", headers=oauth)
            self.assertIn('value="9" checked disabled', form.text)
            self.assertNotIn("Remove member", form.text)
            data = {"revision": await self._group_revision(client, oauth, "/memberships/10/edit"),
                    "_method": "delete", "confirm": "1"}
            self.assertEqual(422, (await client.post("/memberships/10", headers=oauth, data=data)).status_code)
            self.assertEqual(409, (await client.post("/memberships/10", headers=key, data=data)).status_code)

    async def test_user_editor_authorization_and_form_boundaries(self):
        oauth, key = self._user_write_credentials()
        path = "/users/21/edit"
        async with self._account_client(user_write_mode="oauth") as client:
            self.assertEqual(404, (await client.get(path, headers=oauth)).status_code)
        async with self._user_editor_client(user_write_mode="oauth", group_write_mode="off") as client:
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertEqual(405, (await client.get("/users/21", headers=oauth)).status_code)
            self.assertEqual(404, (await client.get("/users/40/edit", headers=oauth)).status_code)
            self.assertEqual(405, (await client.post("/users/new", headers=oauth)).status_code)
            self.assertNotIn("New user", (await client.get("/users", headers=key)).text)
            index = await client.get("/users", headers=oauth)
            self.assertIn('href="/users/new"', index.text)
            self.assertIn('href="/users/21/edit"', index.text)
            self.assertEqual(b"", (await client.head(path, headers=oauth)).content)
            page = await client.get(path, headers=oauth)
            self.assertIn("no-store", page.headers["cache-control"])
            self.assertNotIn("user[group_ids]", page.text)
            data = {"revision": await self._user_revision(client, oauth, 21), "user[lastname]": "Changed"}
            origin = {**oauth, "Origin": "https://elsewhere.example"}
            self.assertEqual(403, (await client.patch("/users/21", headers=origin, data=data)).status_code)
            self.assertEqual(400, (await client.patch("/users/21", headers=oauth, json=data)).status_code)
            self.assertEqual(400, (await client.post("/users/21", headers=oauth, data=data)).status_code)
            for field in ("user[group_ids][]", "user[notified_project_ids][]", "user[custom_field_values][12]"):
                result = await client.put("/users/21", headers=oauth, data={**data, field: "40"})
                self.assertEqual(403, result.status_code)
            for field, value in (("user[admin]", ["1", "0"]), ("pref[comments_sorting]", "bad"),
                                 ("pref[auto_watch_on][]", "bad"), ("user[hashed_password]", "test")):
                result = await client.put("/users/21", headers=oauth, data={**data, field: value})
                self.assertEqual(400, result.status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            self.assertEqual(403, (await client.put("/users/21", headers=oauth, data=data)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin'; UPDATE users SET admin=0 WHERE id=23;")
            self.assertEqual(403, (await client.put("/users/21", headers=oauth, data=data)).status_code)
        self.assertEqual(("User",), self.db.execute("SELECT lastname FROM users WHERE id=21").fetchone())

    async def test_user_editor_create_validation_generation_and_continue(self):
        oauth, key = self._user_write_credentials()
        secret = secrets.token_urlsafe(25)
        async with self._user_editor_client() as client:
            form = {"user[login]": "editor", "user[firstname]": "New", "user[lastname]": "Account",
                    "user[mail]": "editor@example.test", "revision": await self._user_revision(client, oauth)}
            for changes in ({}, {"user[password]": secret}, {"user[password]": secret, "user[generate_password]": "1"},
                            {"user[auth_source_id]": "1", "user[generate_password]": "1"},
                            {"user[password]": secret, "user[password_confirmation]": secret, "user[login]": "other"}):
                result = await client.post("/users", headers=key, data={**form, **changes})
                self.assertEqual(422, result.status_code)
                self.assertNotIn(secret, result.text)
                self.assertIn('value="editor@example.test"', result.text)
            form.update({"user[generate_password]": "1", "pref[hide_mail]": "0", "pref[time_zone]": "Tokyo",
                         "pref[auto_watch_on][]": ["", "issue_assigned_to_me"], "user[custom_field_values][41][]": ["", "Blue"],
                         "send_information": "1", "continue": "1"})
            result = await client.post("/users", headers=oauth, data=form)
            self.assertEqual(302, result.status_code)
            self.assertTrue(result.headers["location"].startswith("/users/new?"))
            again = await client.get(result.headers["location"], headers=key)
            self.assertIn('<option value="1" selected>Yes</option>', again.text)
            self.assertNotIn("editor@example.test", again.text)
            row = self.db.execute("""
                SELECT u.id,p.hide_mail,p.time_zone,p.others,length(u.hashed_password)>0
                FROM users u JOIN user_preferences p ON u.id=p.user_id WHERE u.login='editor'
            """).fetchone()
            self.assertEqual((0, "Tokyo"), row[1:3])
            self.assertIn(":auto_watch_on:\n- issue_assigned_to_me\n", row[3])
            self.assertIn("  - issuesassignedtome\n", row[3])
            self.assertIn(":my_page_settings: {}", row[3])
            self.assertTrue(row[4])
            self.assertEqual(("Blue",), self.db.execute(
                "SELECT value FROM custom_values WHERE customized_id=? AND custom_field_id=41", (row[0],)).fetchone())
            self.assertEqual("editor@example.test", user_mail.queue.claim(self.path)[1]["To"])
            result = await client.post("/users", headers=key, data={"revision": form["revision"], "user[login]": "ext",
                "user[firstname]": "Directory", "user[lastname]": "Account", "user[mail]": "ext@example.test",
                "user[auth_source_id]": "1"})
            self.assertEqual(302, result.status_code)
            self.assertEqual((1, ""), self.db.execute("SELECT auth_source_id,hashed_password FROM users WHERE login='ext'").fetchone())

    async def test_user_editor_atomic_groups_notifications_and_preferences(self):
        oauth, key = self._user_write_credentials()
        layout = ":my_page_layout:\n  left:\n  - latestnews\n:bookmarked_project_ids: '1,5'\n"
        with self.db:
            self.db.execute("INSERT INTO user_preferences(user_id,hide_mail,others) VALUES(21,1,?)",
                            ("---\n" + layout + ":auto_watch_on:\n- issue_created\n",))
            self.db.execute("UPDATE users SET firstname='<Sample & User>' WHERE id=21")
        async with self._user_editor_client() as client:
            page = await client.get("/users/21/edit", headers=key)
            self.assertIn("&lt;Sample &amp; User&gt;", page.text)
            self.assertIn("QA &amp; Ops", page.text)
            self.assertIn("hidden item", page.text)
            self.assertNotIn("my_page_layout", page.text)
            form = {"revision": await self._user_revision(client, oauth, 21), "_method": "put",
                    "user[lastname]": "Edited", "user[group_ids][]": ["", "40"], "user[mail_notification]": "selected",
                    "pref[comments_sorting]": "desc", "pref[auto_watch_on][]": [""], "pref[recently_used_projects]": "5",
                    "pref[no_self_notified]": "1", "pref[textarea_font]": "monospace", "pref[time_zone]": "Tokyo",
                    "user[custom_field_values][41][]": ["", "Red", "Blue"], "send_information": "1"}
            with patch("python_core_user_editor.save_options", side_effect=ValueError("Interrupted")):
                result = await client.post("/users/21", headers=key, data=form)
                self.assertEqual(503, result.status_code)
            self.assertEqual(("User",), self.db.execute("SELECT lastname FROM users WHERE id=21").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM groups_users WHERE group_id=40").fetchone())
            self.assertIsNone(user_mail.queue.claim(self.path))
            result = await client.post("/users/21", headers=key, data=form)
            self.assertEqual(302, result.status_code)
            self.assertEqual("/users/21/edit", result.headers["location"])
            self.assertEqual(409, (await client.post("/users/21", headers=oauth, data=form)).status_code)
            self.assertEqual("Test@example.test", user_mail.queue.claim(self.path)[1]["To"])
            time_zone, raw = self.db.execute("SELECT time_zone,others FROM user_preferences WHERE user_id=21").fetchone()
            self.assertEqual("Tokyo", time_zone)
            for value in (layout, ":auto_watch_on: []", ":no_self_notified: '1'", ":comments_sorting: desc",
                          ":recently_used_projects: 5", ":textarea_font: monospace"):
                self.assertIn(value, raw)
            self.assertIsNotNone(self.db.execute("SELECT 1 FROM groups_users WHERE user_id=21 AND group_id=40").fetchone())
            next_form = {"revision": await self._user_revision(client, key, 21), "user[notified_project_ids][]": ["1"]}
            self.assertEqual(302, (await client.patch("/users/21", headers=oauth, data=next_form)).status_code)
            self.assertEqual((1,), self.db.execute(
                "SELECT mail_notification FROM members WHERE user_id=21 AND project_id=1").fetchone())

    async def test_user_editor_legacy_fields_archived_projects_and_stale_preferences(self):
        oauth, key = self._user_write_credentials()
        self.db.executescript("""
            UPDATE users SET language='legacy' WHERE id=21;
            UPDATE projects SET status=9 WHERE id=1;
            INSERT INTO user_preferences(user_id,hide_mail,time_zone,others) VALUES(21,1,'Mid-Atlantic','--- {}');
        """)
        async with self._user_editor_client() as client:
            self.assertNotIn('value="selected"', (await client.get("/users/new", headers=oauth)).text)
            page = await client.get("/users/21/edit", headers=oauth)
            self.assertNotIn('name="user[notified_project_ids][]" value="1"', page.text)
            form = {"revision": await self._user_revision(client, key, 21), "user[lastname]": "Updated",
                    "user[language]": "legacy", "pref[time_zone]": "Mid-Atlantic"}
            for other in ({"user[notified_project_ids][]": "1"}, {"user[group_ids][]": "999"}):
                self.assertEqual(403, (await client.patch("/users/21", headers=key, data={**form, **other})).status_code)
            changed = {**form, "pref[time_zone]": "Missing/Zone"}
            self.assertEqual(400, (await client.patch("/users/21", headers=key, data=changed)).status_code)
            self.db.executescript("UPDATE projects SET status=1 WHERE id=1;")
            self.assertEqual(409, (await client.patch("/users/21", headers=key, data=form)).status_code)
            form["revision"] = await self._user_revision(client, key, 21)
            self.db.executescript("UPDATE user_preferences SET hide_mail=0 WHERE user_id=21;")
            self.assertEqual(409, (await client.patch("/users/21", headers=key, data=form)).status_code)
            form["revision"] = await self._user_revision(client, key, 21)
            password = secrets.token_urlsafe(24)
            form.update({"user[password]": password, "user[password_confirmation]": password})
            result = await client.patch("/users/21", headers=oauth, data=form)
            self.assertEqual(302, result.status_code)
            self.assertEqual(("legacy", "Updated", "Mid-Atlantic", 0, 1), self.db.execute("""
                SELECT language,lastname,time_zone,hide_mail,length(hashed_password)>0
                FROM users JOIN user_preferences ON user_id=id WHERE id=21
            """).fetchone())

    async def test_user_editor_self_privileges_and_opaque_settings(self):
        oauth, key = self._user_write_credentials()
        self.db.executescript("""
            INSERT INTO user_preferences(user_id,hide_mail,others) VALUES(23,1,'--- {legacy: true}');
            INSERT INTO settings VALUES('force_default_language_for_loggedin','1');
        """)
        async with self._user_editor_client() as client:
            page = await client.get("/users/23/edit", headers=key)
            self.assertIn("Additional preferences", page.text)
            for name in ("user[admin]", "user[status]", "user[language]", "pref[no_self_notified]", "send_information"):
                self.assertNotIn(f'name="{name}"', page.text)
                data = {"revision": await self._user_revision(client, key, 23), name: "1"}
                self.assertEqual(403, (await client.patch("/users/23", headers=oauth, data=data)).status_code)
            data = {"revision": await self._user_revision(client, key, 23), "user[firstname]": "Updated"}
            self.assertEqual(302, (await client.patch("/users/23", headers=key, data=data)).status_code)
            self.assertEqual(("--- {legacy: true}",), self.db.execute("SELECT others FROM user_preferences WHERE user_id=23").fetchone())

    async def test_user_write_gates_and_errors(self):
        oauth, key = self._user_write_credentials()
        path = "/users.json"
        attrs = dict(login="sample", firstname="New", lastname="User", mail="sample@example.test")
        async with self._account_client() as client:
            self.assertEqual(405, (await client.post(path, headers=key, json={"user": attrs})).status_code)
        async with self._account_client(user_write_mode="oauth") as client:
            self.assertEqual(401, (await client.post(path, json={"user": attrs})).status_code)
            self.assertEqual(403, (await client.post(path, headers=key, json={"user": attrs})).status_code)
            self.assertEqual(405, (await client.delete("/users/21.xml", headers=oauth)).status_code)
            self.assertEqual(404, (await client.put("/users/40.xml", headers=oauth, json={"user": attrs})).status_code)
            denied = await client.put("/users/current.json", headers=oauth, json={"user": {"group_ids": [40]}})
            self.assertEqual(403, denied.status_code)
            for changes in (dict(login="OTHER"), dict(mail="OTHER@example.test"), dict(status=4),
                            dict(mail="no_domain"), dict(password="tiny"), dict(auth_source_id=99),
                            dict(password="sample@example.test"), dict(password="Unmatched", password_confirmation="")):
                result = await client.post(path, headers=oauth, json={"user": {**attrs, **changes}})
                self.assertEqual(422, result.status_code)
                self.assertTrue(result.json()["errors"])
            for changes in (dict(admin="yes"), dict(login=[]), dict(hashed_password="invalid"), dict(twofa_scheme=None)):
                result = await client.post(path, headers=oauth, json={"user": {**attrs, **changes}})
                self.assertEqual(400, result.status_code)
            result = await client.post("/users.xml", headers=oauth, json={"user": {"login": "a"}})
            self.assertEqual(422, result.status_code)
            self.assertIn("First name cannot be blank", result.text)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_issues';")
            self.assertEqual(403, (await client.post(path, headers=oauth, json={"user": attrs})).status_code)
        self.db.executescript("UPDATE users SET admin=0 WHERE id=23;")
        async with self._account_client(user_write_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.post(path, headers=key, json={"user": attrs})).status_code)
        self.assertIsNone(self.db.execute("SELECT 1 FROM users WHERE id>40").fetchone())

    async def test_user_write_current_keeps_unsubmitted_values_and_checks_aliases(self):
        oauth, key = self._user_write_credentials()
        self.db.executescript("""
            UPDATE users SET firstname=' Other ',mail_notification='',language='legacy' WHERE id=23;
            INSERT INTO email_addresses(user_id,address,is_default,notify) VALUES(23,'secondary@example.test',0,1);
            INSERT INTO user_preferences(user_id,hide_mail,time_zone,others) VALUES(23,1,'UTC','---\n:custom: true\n');
        """)
        async with self._account_client(user_write_mode="oauth+api-key", group_write_mode="oauth") as client:
            path = "/users/current.json"
            for changes in ({"password": "Secondary@example.test"}, {"status": 0, "group_ids": [40]}):
                self.assertEqual(422, (await client.patch(path, headers=oauth, json={"user": changes})).status_code)
            self.assertIsNone(self.db.execute("SELECT 1 FROM groups_users WHERE user_id=23").fetchone())
            data = {"user": {"lastname": "Revised"}, "pref": {"hide_mail": False}, "send_information": True}
            self.assertEqual(204, (await client.patch(path, headers=key, json=data)).status_code)
            self.assertIsNone(user_mail.queue.claim(self.path))
            self.assertEqual((" Other ", "Revised", "", "legacy", 0, "UTC", "---\n:custom: true\n"), self.db.execute("""
                SELECT firstname,lastname,mail_notification,language,hide_mail,time_zone,others
                FROM users JOIN user_preferences ON user_id=id WHERE id=23
            """).fetchone())

    async def test_user_write_xml_activation_and_auth_source(self):
        oauth, key = self._user_write_credentials()
        headers = {**key, "Content-Type": "application/xml"}
        body = (b'<user><login>native</login><firstname>New</firstname><lastname>User</lastname>'
                b'<mail>native@example.test</mail><status>2</status><auth_source_id>1</auth_source_id>'
                b'<pref><hide_mail type="boolean">false</hide_mail><time_zone>Tokyo</time_zone></pref></user>')
        async with self._account_client(user_write_mode="oauth+api-key") as client:
            created = await client.post("/users.xml?include=auth_source", headers=headers, content=body)
            self.assertEqual(201, created.status_code)
            self.assertIn("Directory", created.text)
            uid = int(ElementTree.fromstring(created.content).findtext("id"))
            url = created.headers["location"] + ".json"
            self.assertEqual((0, "Tokyo"), self.db.execute(
                "SELECT hide_mail,time_zone FROM user_preferences WHERE user_id=?", (uid,)).fetchone())
            update = {"auth_source_id": "", "status": 1, "admin": True}
            self.assertEqual(422, (await client.patch(url, headers=oauth, json={"user": update})).status_code)
            update["generate_password"] = True
            result = await client.patch(url, headers=oauth, json={"user": update, "send_information": True})
            self.assertEqual(204, result.status_code)
            self.assertEqual((None, 1, 1), self.db.execute(
                "SELECT auth_source_id,status,length(hashed_password)>0 FROM users WHERE id=?", (uid,)).fetchone())
            messages = [user_mail.queue.claim(self.path)[1] for _ in range(4)]
            self.assertTrue(all(messages))
            self.assertIn("activated", messages[2].get_body(("plain",)).get_content())
            self.assertIn("password", messages[3].get_body(("plain",)).get_content())
            result = await client.put(url, headers=key, data={"user[auth_source_id]": "1", "user[status]": "3"})
            self.assertEqual(204, result.status_code)
            self.assertEqual((1, "", None), self.db.execute(
                "SELECT auth_source_id,hashed_password,salt FROM users WHERE id=?", (uid,)).fetchone())
            message = user_mail.queue.claim(self.path)[1]
            self.assertEqual("owner@example.test", message["To"])
            self.assertIn("removed", message.get_body(("plain",)).get_content())
            self.assertIsNone(user_mail.queue.claim(self.path))

    async def test_user_write_atomic_grants_tokens_and_email(self):
        oauth, key = self._user_write_credentials()
        secret = secrets.token_urlsafe(24)
        attrs = dict(login="native", firstname="New", lastname="User", mail="native@example.test", password=secret,
                     custom_fields=[{"id": 41, "value": ["Red", "Blue"]}])
        async with self._account_client(user_write_mode="oauth+api-key", group_write_mode="oauth") as client:
            result = await client.post("/users.json", headers=key, json={"user": attrs})
            self.assertEqual(201, result.status_code)
            self.assertNotIn(secret, result.text)
            self.assertNotIn("api_key", result.text)
            user = result.json()["user"]
            self.assertEqual(["Red", "Blue"], user["custom_fields"][0]["value"])
            uid = user["id"]
            url = f"/users/{uid}.json"
            self.assertEqual(f"https://redmine.example/users/{uid}", result.headers["location"])
            with self.db:
                self.db.executemany("INSERT INTO tokens(action,user_id) VALUES(?,?)",
                                    [(k, uid) for k in ("api", "feeds", "session", "autologin", "recovery")])
            update = dict(mail="changed@example.test", group_ids=[40], notified_project_ids=[1], mail_notification="selected")
            with patch("python_core_user_writes._change_users", side_effect=ValueError("Failure")):
                self.assertEqual(503, (await client.patch(url, headers=oauth, json={"user": update})).status_code)
            self.assertEqual(5, self.db.execute("SELECT count(*) FROM tokens WHERE user_id=?", (uid,)).fetchone()[0])
            self.assertIsNone(user_mail.queue.claim(self.path))
            self.assertEqual(204, (await client.patch(url, headers=oauth, json={"user": update})).status_code)
            self.assertEqual([("api",), ("feeds",)], self.db.execute(
                "SELECT action FROM tokens WHERE user_id=? ORDER BY action", (uid,)).fetchall())
            self.assertEqual([(1, 1), (6, 0)], self.db.execute(
                "SELECT project_id,mail_notification FROM members WHERE user_id=? ORDER BY 1", (uid,)).fetchall())
            email = user_mail.queue.claim(self.path)[1]
            self.assertEqual("native@example.test", email["To"])
            self.assertNotIn("changed@example.test", email.get_body(("plain",)).get_content())
            result = await client.put(url, headers=oauth, json={"user": {"group_ids": [], "password": secret}})
            self.assertEqual(204, result.status_code)
            self.assertIsNone(self.db.execute("SELECT 1 FROM members WHERE user_id=?", (uid,)).fetchone())
            self.db.executescript("UPDATE email_addresses SET address='third@example.test' WHERE address='changed@example.test';")
            self.assertIsNone(user_mail.queue.claim(self.path)[1])
        self.assertNotIn(secret.encode(), self.path.read_bytes())

    def _user_import_client(self, mode="oauth+api-key", index="oauth+api-key"):
        return self._account_client(user_import_mode=mode, user_index_mode=index, user_import_key=self.import_key)

    async def _upload_users(self, client, actor, data, notify=False):
        result = await client.post("/imports", headers=actor, data={"type": "UserImport"},
                                   files={"file": ("users.csv", data, "text/csv")})
        self.assertEqual(302, result.status_code)
        base = result.headers["location"].removesuffix("/settings")
        options = {"encoding": "UTF-8", "wrapper": '"', "separator": ";", "date_format": "%Y-%m-%d",
                   "notifications": str(int(notify))}
        await self._import_step(client, actor, base + "/settings",
                                {f"import_settings[{k}]": v for k, v in options.items()})
        return base

    async def _map_users(self, client, actor, base, expected=302, **extra):
        mapping = dict(login="0", firstname="1", lastname="2", mail="3", **extra)
        return await self._import_step(client, actor, base + "/mapping",
                                       {f"import_settings[mapping][{k}]": v for k, v in mapping.items()}, status=expected)

    async def test_user_import_credentials_admin_and_notifications(self):
        oauth, key = self._user_import_credentials()
        secret = secrets.token_urlsafe(24)
        csv = (f"login;firstname;lastname;mail;password;admin;status;language;auth_source;change;skills\n"
               f"sample;User;One;sample@example.test;{secret};yes;active;JA;;1;Red, Blue\n"
               "external;User;Two;two@example.test;;no;locked;ab;Directory;0;\n"
               "pending;User;Three;three@example.test;;no;registered;fr;;0;\n")
        async with self._user_import_client() as client:
            base = await self._upload_users(client, oauth, csv.encode(), notify=True)
            stored = json.loads(self.db.execute("SELECT settings FROM imports").fetchone()[0])
            self.assertNotIn(secret.encode(), base64.b64decode(stored["data"]))
            await self._map_users(client, key, base, expected=422, password="4", admin="5")
            await self._map_users(client, key, base, expected=422, cf_42="4")
            await self._map_users(client, key, base, expected=422, password="4", cf_42="04")
            await self._map_users(client, key, base, password="4", admin="5", allow_admin="1", status="6",
                                  language="7", auth_source="8", must_change_passwd="9", cf_41="10")
            for suffix in ("/mapping", "/run"):
                page = await client.get(base + suffix, headers=key, follow_redirects=True)
                self.assertNotIn(secret, page.text)
                self.assertNotIn("sample@example.test", page.text)
            await self._import_step(client, oauth, base + "/run")
            self.assertIn("3 saved, 0 failed", (await client.get(base, headers=key)).text)
        self.assertEqual([("sample", 1, 1, "ja", None, 1), ("external", 0, 3, "en", 1, 0),
                          ("pending", 0, 2, "fr", None, 0)], self.db.execute("""
            SELECT login,admin,status,language,auth_source_id,must_change_passwd FROM users
            JOIN import_items ON obj_id=users.id ORDER BY position
        """).fetchall())
        self.assertEqual([("Blue",), ("Red",)], self.db.execute("""
            SELECT value FROM custom_values WHERE customized_type='Principal' AND custom_field_id=41 AND
                customized_id=(SELECT id FROM users WHERE login='sample') ORDER BY value
        """).fetchall())
        self.assertNotIn("data", json.loads(self.db.execute("SELECT settings FROM imports").fetchone()[0]))
        self.assertNotIn(secret.encode(), self.path.read_bytes())
        self.assertEqual(2, self.db.execute("SELECT count(*) FROM python_user_notifications WHERE kind='admin'").fetchone()[0])
        with self.db:
            self.db.execute("UPDATE users SET admin=0 WHERE id=23")
            self.db.execute("UPDATE email_addresses SET address='changed@example.test' WHERE address='three@example.test'")
        messages = [user_mail.queue.claim(self.path)[1] for _ in range(5)]
        self.assertEqual(2, sum(m is not None for m in messages))
        self.assertNotIn("X-Redmine-Sender", messages[0])
        for message in filter(None, messages):
            self.assertEqual("sample@example.test", message["To"])
            self.assertNotIn(secret, message.get_body(("plain",)).get_content())

    async def test_user_import_incomplete_rows_and_role_notice_snapshot(self):
        oauth, _ = self._user_import_credentials()
        data = (b"Login;First;Last;Email;Admin;Status\nshort;A;B;short@example.test;1\n"
                b"manager;A;B;manager@example.test;1;active\n")
        async with self._user_import_client() as client:
            base = await self._upload_users(client, oauth, data)
            await self._map_users(client, oauth, base, admin="4", status="5", allow_admin="1")
            await self._import_step(client, oauth, base + "/run")
            self.assertIn("1 saved, 1 failed", (await client.get(base, headers=oauth)).text)
        self.assertIsNone(self.db.execute("SELECT 1 FROM users WHERE login='short'").fetchone())
        with self.db:
            self.db.execute("UPDATE users SET login='renamed' WHERE login='manager'")
        _, message = user_mail.queue.claim(self.path)
        self.assertIn("manager", message.get_body(("plain",)).get_content())
        self.assertNotIn("renamed", message.get_body(("plain",)).get_content())

    async def test_user_import_rechecks_role_scope_token_and_key(self):
        oauth, key = self._user_import_credentials()
        url = "/users/imports/new"
        async with self._user_import_client(mode="oauth") as client:
            self.assertEqual(401, (await client.get(url)).status_code)
            self.assertEqual(403, (await client.get(url, headers=key)).status_code)
            self.assertEqual(200, (await client.get(url, headers=oauth)).status_code)
            base = await self._upload_users(client, oauth, b"L;F;S;M\nnew;U;One;u@example.test\n")
            await self._map_users(client, oauth, base)
            with self.db:
                self.db.execute("UPDATE oauth_access_tokens SET scopes='view_issues'")
            self.assertEqual(403, (await client.get(base + "/run", headers=oauth)).status_code)
            self.db.executescript("""
                UPDATE oauth_access_tokens SET scopes='admin',resource_owner_id=21;
            """)
            self.assertEqual(403, (await client.get(base + "/run", headers=oauth)).status_code)
            self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
            self.assertEqual(404, (await client.get(base + "/run", headers=oauth)).status_code)
        async with self._user_import_client(index="off") as client:
            self.assertEqual(403, (await client.get(url, headers=key)).status_code)
        self.import_key.write_bytes(secrets.token_bytes(32))
        async with self._user_import_client() as client:
            self.assertEqual(503, (await client.get(base + "/run", headers=key)).status_code)
        self.assertIsNone(self.db.execute("SELECT 1 FROM import_items").fetchone())
        self.import_key.chmod(0o644)
        with self.assertRaises(ValueError):
            self._user_import_client()

    async def test_user_import_domains_policy_duplicates_rollback_and_progress(self):
        oauth, key = self._user_import_credentials()
        self.db.executescript("""
            INSERT INTO settings VALUES('email_domains_allowed','example.test .example.test');
            INSERT INTO settings VALUES('email_domains_denied','deny.example.test');
            INSERT INTO settings VALUES('password_required_char_classes','---\n- uppercase\n- special_chars\n');
        """)
        valid = "U!" + secrets.token_hex(10)
        rows = [("ok", "allowed@example.test", valid, ""), ("OK", "x@example.test", valid, ""),
                ("other2", "TEST@example.test", valid, ""), ("weak", "a@example.test", valid.lower(), ""),
                ("invalid", "a@example.test", valid, "Unknown"), ("denied", "a@deny.example.test", valid, ""),
                ("outside", "a@outside.test", valid, ""), ("final", "b@ok.example.test", valid, "")]
        data = "L;F;S;M;P;A\n" + "".join(f"{login};A;B;{email};{pw};{auth}\n" for login, email, pw, auth in rows)
        async with self._user_import_client() as client:
            base = await self._upload_users(client, key, data.encode())
            await self._map_users(client, key, base, password="4", auth_source="5")
            with patch("python_core_user_import.enqueue", side_effect=ValueError("Failed")):
                await self._import_step(client, oauth, base + "/run", status=503)
            self.assertIsNone(self.db.execute("SELECT 1 FROM users WHERE login='ok'").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM email_addresses WHERE address='allowed@example.test'").fetchone())
            _, stale = await self._import_step(client, oauth, base + "/run")
            self.assertEqual(409, (await client.post(base + "/run", headers=key, data=stale)).status_code)
            await self._import_step(client, key, base + "/run")
            self.assertIn("2 saved, 6 failed", (await client.get(base, headers=key)).text)
        self.assertEqual(6, self.db.execute("SELECT count(*) FROM import_items WHERE message IS NOT NULL").fetchone()[0])
        self.assertIsNone(self.db.execute("SELECT 1 FROM python_user_notifications").fetchone())

    def _issue_import_schema(self):
        self._import_schema()
        self.db.executescript("""
            ALTER TABLE import_items ADD COLUMN unique_id TEXT;
            UPDATE roles SET permissions=permissions ||
                '- :import_issues\n- :manage_issue_relations\n- :manage_categories\n- :manage_versions\n- :view_members\n'
                WHERE id=9;
            UPDATE oauth_access_tokens SET scopes=scopes ||
                ' import_issues manage_issue_relations manage_categories manage_versions view_members';
            UPDATE settings SET value='---\n- issue_added\n' WHERE name='notified_events';
            UPDATE webhooks SET events='---\n- issue.created\n' WHERE id=3;
        """)

    async def _issue_upload(self, client, actor, data, notify="0"):
        result = await client.post("/imports", headers=actor, data={"project_id": "1", "type": "IssueImport"},
                                   files={"file": ("issues.csv", data, "text/csv")})
        self.assertEqual(302, result.status_code)
        base = result.headers["location"].removesuffix("/settings")
        options = {"encoding": "UTF-8", "wrapper": '"', "separator": ";", "date_format": "%Y-%m-%d",
                   "notifications": notify}
        await self._import_step(client, actor, base + "/settings",
                                {f"import_settings[{k}]": v for k, v in options.items()})
        return base

    async def _issue_mapping(self, client, actor, base, status=302, **fields):
        mapping = {"subject": "0", "tracker": "value:1", **fields}
        return await self._import_step(client, actor, base + "/mapping",
                                       {f"import_settings[mapping][{k}]": v for k, v in mapping.items()}, status=status)

    async def test_issue_import_forward_parents_and_relations_across_batches(self):
        oauth, _, _ = self._tree_credentials()
        self._issue_import_schema()
        actor = {**oauth, "Origin": "https://redmine.example"}
        data = (b"Subject;Key;Parent;Next\nChild;a;g;\nSource;b;;f -2d\nThird;c;;\nFourth;d;;\n"
                b"Existing;e;#1;\nTarget;f;;\nRoot;g;;\n")
        async with self._new_issue_client(relation_write_mode="oauth") as client:
            base = await self._issue_upload(client, actor, data)
            await self._issue_mapping(client, actor, base, unique_id="1", parent_issue_id="2", relation_precedes="3")
            url = base + "/run"
            _, stale = await self._import_step(client, actor, url)
            self.assertEqual(409, (await client.post(url, headers=actor, data=stale)).status_code)
            self.assertEqual([(7,), (1,), (2,), (3,), (4,)],
                             self.db.execute("SELECT position FROM import_items ORDER BY id").fetchall())
            self.assertIsNone(self.db.execute("SELECT 1 FROM issue_relations").fetchone())
            with self.db:
                self.db.execute("UPDATE import_items SET position=6 WHERE unique_id='g'")
            await self._import_step(client, actor, url, status=409)
            with self.db:
                self.db.execute("UPDATE import_items SET position=7 WHERE unique_id='g'")
            await self._import_step(client, actor, url)
            self.assertIn("7 saved, 0 failed", (await client.get(base, headers=actor)).text)
            records = dict(self.db.execute("SELECT unique_id,obj_id FROM import_items"))
            self.assertEqual((records["b"], records["f"], "precedes", -2), self.db.execute(
                "SELECT issue_from_id,issue_to_id,relation_type,delay FROM issue_relations").fetchone())
            self.assertEqual((records["g"], 1), tuple(self.db.execute(
                "SELECT parent_id FROM issues WHERE id=?", (records[key],)).fetchone()[0] for key in ("a", "e")))
            self.assertIsNone(self.db.execute("SELECT 1 FROM python_issue_notifications").fetchone())

    async def test_issue_import_invalid_rows_rollback_and_mapping(self):
        _, key, _ = self._tree_credentials()
        self._issue_import_schema()
        actor = {**key, "Origin": "https://redmine.example"}
        data = (b"Subject;Tracker;Category;Version;Priority;Date;Build;Worker;Parent\n"
                b"New job;bug;Reports;Release;High;2025-01-10;rc;other;\n"
                b";Bug;Unused;Discard;;;;;\nInvalid;Unknown;;;;;;;\nOrphan;Bug;;;;;;;2\n")
        async with self._new_issue_client(category_write_mode="oauth+api-key",
                                          version_write_mode="oauth+api-key") as client:
            base = await self._issue_upload(client, actor, data, notify="1")
            await self._issue_mapping(client, actor, base, tracker="1", category="2", fixed_version="3",
                                      create_categories="1", create_versions="1", priority="4", start_date="5",
                                      cf_171="6", assigned_to="7", parent_issue_id="8")
            await self._import_step(client, actor, base + "/run")
            self.assertIn("1 saved, 3 failed", (await client.get(base, headers=actor)).text)
            self.assertEqual(("Reports", "Release", 9, "2025-01-10", "rc", 23), self.db.execute("""
                SELECT c.name,v.name,i.priority_id,i.start_date,f.value,i.assigned_to_id FROM issues i
                JOIN issue_categories c ON c.id=i.category_id JOIN versions v ON v.id=i.fixed_version_id
                JOIN custom_values f ON f.customized_id=i.id AND f.customized_type='Issue' AND f.custom_field_id=171
                WHERE i.subject='New job'
            """).fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM issue_categories WHERE name='Unused'").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM versions WHERE name='Discard'").fetchone())
            self.assertEqual(3, self.db.execute("SELECT count(*) FROM import_items WHERE message IS NOT NULL").fetchone()[0])
            self.assertEqual(1, self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone()[0])
            self.assertIsNotNone(self.db.execute("SELECT 1 FROM python_issue_notifications").fetchone())

    async def test_issue_import_modes_grant_loss_and_ambiguous_references(self):
        oauth, _, _ = self._tree_credentials()
        self._issue_import_schema()
        actor = {**oauth, "Origin": "https://redmine.example"}
        async with self._new_issue_client() as client:
            self.assertEqual(403, (await client.get("/time_entries/imports/new", headers=actor)).status_code)
            base = await self._issue_upload(client, actor, b"Subject;Parent;Key\nA;2;x\nB;1;x\n")
            page = await client.get(base + "/mapping", headers=actor)
            for name in ("create_versions", "create_categories", "relation_blocks", "cf_172"):
                self.assertNotIn(f"[{name}]", page.text)
            await self._issue_mapping(client, actor, base, status=422, create_categories="1")
            await self._issue_mapping(client, actor, base, status=422, parent_issue_id="1")
            await self._issue_mapping(client, actor, base, status=422, unique_id="2")
            await self._issue_mapping(client, actor, base, parent_issue_id="2")
            with self.db:
                self.db.execute("UPDATE oauth_access_tokens SET scopes='view_issues add_issues import_issues'")
            await self._import_step(client, actor, base + "/run", status=403)
            self.assertIsNone(self.db.execute("SELECT 1 FROM import_items").fetchone())
            with self.db:
                self.db.execute("UPDATE oauth_access_tokens SET scopes='view_issues add_issues'")
            self.assertEqual(403, (await client.get(base + "/run", headers=actor)).status_code)

    async def test_issue_import_resumed_parent_must_still_belong_to_destination(self):
        _, key, _ = self._tree_credentials()
        self._issue_import_schema()
        actor = {**key, "Origin": "https://redmine.example"}
        data = b"Subject;Parent\nParent;\nTwo;\nThree;\nFour;\nFive;\nLate child;1\n"
        async with self._new_issue_client() as client:
            base = await self._issue_upload(client, actor, data)
            await self._issue_mapping(client, actor, base, parent_issue_id="1")
            await self._import_step(client, actor, base + "/run")
            with self.db:
                self.db.execute("UPDATE settings SET value='system' WHERE name='cross_project_subtasks'")
                self.db.execute("UPDATE issues SET project_id=2 WHERE subject='Parent'")
            await self._import_step(client, actor, base + "/run")
            self.assertIn("5 saved, 1 failed", (await client.get(base, headers=actor)).text)
            self.assertIsNone(self.db.execute("SELECT 1 FROM issues WHERE subject='Late child'").fetchone())

    async def test_issue_import_localized_privacy_rejects_unrecognized_values(self):
        _, key, _ = self._tree_credentials()
        self._issue_import_schema()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :set_own_issues_private\n' WHERE id=9;
            UPDATE users SET language='fa' WHERE id=21;
        """)
        actor = {**key, "Origin": "https://redmine.example"}
        data = "Subject;Private\nInternal;آری\nPublic;no\nUncertain;maybe\n".encode()
        async with self._new_issue_client() as client:
            base = await self._issue_upload(client, actor, data)
            await self._issue_mapping(client, actor, base, is_private="1")
            await self._import_step(client, actor, base + "/run")
            self.assertEqual([("Internal", 1), ("Public", 0)], self.db.execute("""
                SELECT subject,is_private FROM issues JOIN import_items ON issues.id=import_items.obj_id
                ORDER BY import_items.position
            """).fetchall())
            self.assertIn("2 saved, 1 failed", (await client.get(base, headers=actor)).text)

    async def test_issue_import_wip_and_atomic_callbacks(self):
        oauth, _, _ = self._tree_credentials()
        self._issue_import_schema()
        actor = {**oauth, "Origin": "https://redmine.example"}
        async with self._new_issue_client() as client:
            base = await self._issue_upload(client, actor, b"Subject;Priority\nFirst;High\nSecond;High\n")
            await self._issue_mapping(client, actor, base, priority="1")
            with patch("python_core_issue_writes.enqueue_issue", side_effect=[None, ValueError("Failed")]):
                await self._import_step(client, actor, base + "/run", status=503)
            self.assertIsNone(self.db.execute("SELECT 1 FROM import_items").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM issues WHERE subject IN ('First','Second')").fetchone())
            with self.db:
                self.db.execute("""INSERT INTO issue_board_limits
                    SELECT 1,2,count(*)+1 FROM issues WHERE project_id=1 AND status_id=2""")
            await self._import_step(client, actor, base + "/run")
            self.assertIn("1 saved, 1 failed", (await client.get(base, headers=actor)).text)

    async def _upload_time(self, client, actor, data):
        result = await client.post("/imports", headers=actor, data={"project_id": "1", "type": "TimeEntryImport"},
                                   files={"file": ("time.csv", data, "text/csv")})
        self.assertEqual(302, result.status_code)
        return result.headers["location"].removesuffix("/settings")

    async def _import_step(self, client, actor, path, values=None, *, action="next", status=302):
        page = await client.get(path, headers=actor)
        self.assertEqual(200, page.status_code)
        params = {"revision": self._time_revision(page), action: "1", **(values or {})}
        response = await client.post(path, data=params, headers=actor)
        self.assertEqual(status, response.status_code, response.text[:200])
        return response, params

    async def _prepare_time_batch(self, client, actor, data, *, codec="UTF-8", fields=None):
        base = await self._upload_time(client, actor, data)
        options = {"encoding": codec, "wrapper": '"', "separator": ";", "date_format": "%d/%m/%Y"}
        response, _ = await self._import_step(client, actor, base + "/settings",
                                               {f"import_settings[{k}]": v for k, v in options.items()})
        self.assertEqual(base + "/mapping", response.headers["location"])
        mapping = dict(hours="1", spent_on="0", activity="value:2", comments="2")
        mapping.update(fields or {})
        response, _ = await self._import_step(client, actor, base + "/mapping",
                                               {f"import_settings[mapping][{k}]": v for k, v in mapping.items()})
        self.assertEqual(base + "/run", response.headers["location"])
        return base

    async def test_time_import_batches_partial_errors_revision_and_owner(self):
        oauth, key = self._time_write_credentials()
        self._import_schema()
        actor = {**oauth, "Origin": "https://redmine.example"}
        self.db.executescript("""
            UPDATE custom_fields SET visible=1 WHERE id=30;
            UPDATE issues SET author_id=23 WHERE id=2;
        """)
        csv = ('Date;Hours;Comment;Issue;Work code\n01/01/2021;1:30;"書類;確認";1;ABC\n02/01/2021;bad;Missing;;\n'
               '03/01/2021;25m;Other;2;\n04/01/2021;0,25;OK;;\n05/01/2021;1;Check;;\n06/01/2021;2;Finish;;\n')
        async with self._time_menu_client() as client:
            base = await self._prepare_time_batch(client, actor, csv.encode("cp932"), codec="CP932",
                                                  fields={"cf_30": "4", "issue_id": "3"})
            self.db.executescript("UPDATE imports SET user_id=24;")
            self.assertEqual(404, (await client.get(base, headers=key)).status_code)
            self.db.executescript("UPDATE imports SET user_id=21;")
            path = base + "/run"
            result, old = await self._import_step(client, actor, path)
            self.assertEqual(path, result.headers["location"])
            self.assertEqual(409, (await client.post(path, data=old, headers=actor)).status_code)
            self.assertEqual(5, self.db.execute("SELECT count(*) FROM import_items").fetchone()[0])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_time_entries log_time';")
            self.assertEqual(403, (await client.get(path, headers=actor)).status_code)
            actor = {**key, "Origin": "https://redmine.example"}
            response, last = await self._import_step(client, actor, path)
            self.assertEqual(base, response.headers["location"])
            self.assertEqual(base, (await client.post(path, headers=actor, data=last)).headers["location"])
            self.assertIn("4 saved, 2 failed", (await client.get(base, headers=key)).text)
            self.assertEqual((1.5, "2021-01-01", 53, "書類;確認", "ABC"), self.db.execute("""
                SELECT t.hours,t.spent_on,t.tweek,t.comments,c.value FROM time_entries t JOIN custom_values c
                ON c.customized_id=t.id AND c.customized_type='TimeEntry' WHERE t.comments='書類;確認'
            """).fetchone())
            settings, total, finished = self.db.execute("SELECT settings,total_items,finished FROM imports").fetchone()
            self.assertNotIn("data", json.loads(settings))
            self.assertEqual((6, 1), (total, finished))

    async def test_time_import_permission_upload_preview_and_cancellation(self):
        oauth, key = self._time_write_credentials()
        path = "/time_entries/imports/new"
        actor = {**key, "Origin": "https://redmine.example"}
        async with self._time_menu_client() as client:
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self._import_schema()
            self.assertEqual(200, (await client.get(path, headers=oauth)).status_code)
            self.assertEqual(403, (await client.get(path + "?project_id=2", headers=key)).status_code)
            files = {"file": ("x.csv", b"date;hours\n01/01/2021;1\n")}
            data = {"type": "TimeEntryImport"}
            self.assertEqual(403, (await client.post("/imports", headers=key, data=data, files=files)).status_code)
            self.assertEqual(400, (await client.post("/imports", headers=actor, data=data)).status_code)
            self.assertEqual(400, (await client.post("/imports", headers=actor, data={"type": "IssueImport"},
                                                     files=files)).status_code)
            self.assertEqual(400, (await client.post("/imports", headers=actor, data=data,
                                                     files={"file": ("test", b"x" * 37000)})).status_code)
            url = await self._upload_time(client, actor, b'date;hours\n"bad;1\n')
            params = {"import_settings[encoding]": "UTF-8", "import_settings[separator]": ";",
                      "import_settings[wrapper]": '"', "import_settings[date_format]": "%Y-%m-%d"}
            await self._import_step(client, actor, url + "/settings", params, status=422)
            base = await self._upload_time(client, actor, b'\xef\xbb\xbfDate;Hours;Comment\n2021-01-01;1;<img>\n')
            self.assertIn("cancelled", (await client.get(url, headers=key)).text)
            await self._import_step(client, actor, base + "/settings", params)
            preview = await client.get(base + "/mapping", headers=key)
            self.assertIn("&lt;img&gt;", preview.text)
            self.assertIn('value="0" selected>1. Date', preview.text)
            await self._import_step(client, actor, base + "/mapping", status=422)
            await self._import_step(client, actor, base + "/mapping", action="previous")
            await self._import_step(client, actor, base + "/settings", action="cancel")
            self.assertIn("cancelled", (await client.get(base, headers=key)).text)
            self.assertEqual(0, self.db.execute("SELECT count(*) FROM imports WHERE settings LIKE '%\"data\"%'").fetchone()[0])
        async with self._account_client(time_entry_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)

    async def test_time_import_worker_grant_loss_and_progress_integrity(self):
        _, key = self._time_write_credentials()
        self._import_schema()
        actor = {**key, "Origin": "https://redmine.example"}
        self.db.executescript("""
            INSERT INTO members VALUES(11,23,1);
            INSERT INTO member_roles VALUES(11,9,11,NULL);
            UPDATE roles SET permissions=permissions || '- :log_time_for_other_users\n' WHERE id=9;
            UPDATE custom_fields SET visible=1,field_format='bool' WHERE id=30;
        """)
        data = b"Date;Hours;Comment;User;Work code\n01/01/2021;15m;Delegated;other;1\n"
        async with self._time_menu_client() as client:
            base = await self._prepare_time_batch(client, actor, data, fields={"user": "3", "cf_30": "4"})
            self.db.executescript("UPDATE roles SET permissions=replace(permissions,':log_time_for_other_users','') WHERE id=9;")
            await self._import_step(client, actor, base + "/run", status=403)
            self.assertEqual(0, self.db.execute("SELECT count(*) FROM import_items").fetchone()[0])
            self.db.executescript("""
                UPDATE roles SET permissions=permissions || '- :log_time_for_other_users\n' WHERE id=9;
                INSERT INTO import_items(import_id,position) VALUES(1,1);
            """)
            await self._import_step(client, actor, base + "/run", status=409)
            self.db.executescript("DELETE FROM import_items;")
            await self._import_step(client, actor, base + "/run")
            self.assertEqual((21, 23, "1"), self.db.execute("""
                SELECT t.author_id,t.user_id,c.value FROM time_entries t JOIN custom_values c ON c.customized_id=t.id
                WHERE c.customized_type='TimeEntry' AND t.comments='Delegated'
            """).fetchone())

    async def test_time_import_follows_authorized_issue_and_preserves_unrelated_imports(self):
        _, key = self._time_write_credentials()
        self._import_schema()
        actor = {**key, "Origin": "https://redmine.example"}
        self.db.executescript("""
            UPDATE member_roles SET role_id=9 WHERE member_id=5;
            INSERT INTO enumerations VALUES(15,3,'TimeEntryActivity',NULL,'Support',0,1,NULL);
            INSERT INTO imports(user_id,type,filename,settings,finished)
            VALUES(21,'TimeEntryImport',lower(hex(randomblob(20))),'{"pythonXtimeXimport":1,"other":1}',0);
        """)
        data = b"Date;Hours;Comment;Issue;Activity\n01/01/2021;15m;Move;3;Support\n"
        async with self._time_menu_client() as client:
            base = await self._prepare_time_batch(client, actor, data, fields={"issue_id": "3", "activity": "4"})
            await self._import_step(client, actor, base + "/run")
            self.assertEqual((2, 3, 15), self.db.execute(
                "SELECT project_id,issue_id,activity_id FROM time_entries WHERE comments='Move'").fetchone())
            self.assertEqual((0,), self.db.execute("SELECT finished FROM imports WHERE id=1").fetchone())

    async def test_time_import_rolls_back_whole_batch_on_callback_failure(self):
        oauth, _ = self._time_webhook_credentials()
        self._import_schema()
        actor = {**oauth, "Origin": "https://redmine.example"}
        data = b"Date;Hours;Comment\n01/01/2021;15m;One\n02/01/2021;25m;Two\n"
        async with self._time_menu_client() as client:
            base = await self._prepare_time_batch(client, actor, data)
            url = base + "/run"
            with patch("python_core_time_writes.enqueue_time_entry", side_effect=[None, ValueError("Failed")]):
                await self._import_step(client, actor, url, status=503)
            self.assertEqual(0, self.db.execute("SELECT count(*) FROM import_items").fetchone()[0])
            self.assertEqual(0, self.db.execute("SELECT count(*) FROM time_entries WHERE comments IN ('One','Two')").fetchone()[0])
            await self._import_step(client, actor, url)
            self.assertEqual(2, self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone()[0])

    async def test_time_export_defaults_visibility_and_all_pages(self):
        oauth, key = self._time_query_credentials()
        url = "/projects/cookbook/time_entries.csv"
        self.db.executescript("""
            UPDATE time_entries SET comments='=Formula' WHERE id=1;
            UPDATE issues SET subject='Invisible title' WHERE id=2;
            UPDATE custom_fields SET name='=Code' WHERE id=30;
            UPDATE settings SET value='en' WHERE name='default_language';
        """)
        async with self._time_query_client() as client:
            self.assertEqual(401, (await client.get(url)).status_code)
            self.assertEqual(405, (await client.post(url, headers=key)).status_code)
            csv = await client.get(url + "?limit=1&offset=1&to=2025-01-02", headers=oauth)
            self.assertEqual(200, csv.status_code)
            self.assertEqual("private, no-store", csv.headers["cache-control"])
            self.assertEqual("text/csv; header=present", csv.headers["content-type"])
            self.assertIn("timelog.csv", csv.headers["content-disposition"])
            self.assertTrue(csv.content.startswith(b"Date,User,Activity,Issue,Comment,Hours\n"))
            self.assertIn('Project override,#1,"\t=Formula",1.13', csv.text)
            self.assertIn("#2,Follow up,0.25", csv.text)
            self.assertNotIn("Invisible title", csv.text)
            self.assertEqual(b"", (await client.head(url, headers=key)).content)
            wide = await client.get("/time_entries.csv?encoding=UTF-8&query_name=My+Query", headers=key)
            self.assertTrue(wide.content.startswith(b"\xef\xbb\xbfProject,Date,User"))
            self.assertIn("my_query.csv", wide.headers["content-disposition"])
            narrow = await client.get(url + "?c[]=issue&c[]=issue.status&c[]=cf_30&field_separator=%3B", headers=key)
            self.assertIn('Issue;Status;"\t=Code"', narrow.text)
            self.assertIn("Lunch & dinner;Open & <new>;Task & test", narrow.text)
            self.db.executescript("UPDATE roles SET time_entries_visibility='own' WHERE id=9;")
            self.assertNotIn("Follow up", (await client.get(url, headers=key)).text)
            for bad in ("c[]=issue&c[]=issue", "c[]=unknown", "encoding=invalid", "query_id=6&c[]=hours",
                        "query_name=bad%0Aname", "type=IssueQuery", "limit=1&per_page=1"):
                self.assertEqual(400, (await client.get(url + "?" + bad, headers=key)).status_code, bad)

    async def test_time_export_custom_columns_and_locale(self):
        oauth, key = self._time_query_credentials()
        self.db.executescript("""
            UPDATE users SET language='fr' WHERE id=21;
            INSERT INTO settings VALUES('time_entry_list_defaults','---\ncolumn_names:\n- hours\n- spent_on\ntotalable_names:\n- hours\n');
            INSERT INTO custom_fields(id,position,type,name,field_format,visible,multiple,is_for_all)
                VALUES(61,1,'IssueCustomField','Phase','list',1,1,1);
            INSERT INTO custom_fields_trackers VALUES(61,1);
            INSERT INTO custom_values VALUES(NULL,'Issue',1,61,'Beta'),(NULL,'Issue',1,61,'Alpha');
            INSERT INTO settings VALUES('date_format','%Y-%m-%d');
        """)
        url = "/projects/1/time_entries.csv?issue_id=1"
        async with self._time_query_client() as client:
            result = await client.get(url, headers=key)
            self.assertIn("1,13;2025-01-02", result.text)
            extra = "&c[]=issue.cf_61&c[]=project.cf_14&c[]=hours"
            scoped = await client.get(url + extra, headers=key)
            self.assertIn("Alpha, Beta;For group only;1,13", scoped.text)
            denied = await client.get(url + extra, headers=oauth)
            self.assertNotIn("Alpha", denied.text)
            self.db.executescript("DELETE FROM custom_fields_roles WHERE custom_field_id=14")
            self.assertEqual(400, (await client.get(url + extra, headers=key)).status_code)

    async def test_time_query_groups_cover_all_matching_pages(self):
        oauth, key = self._time_query_credentials()
        self.db.executescript("""
            UPDATE time_entries SET activity_id=2 WHERE id=2;
            UPDATE queries SET filters='--- {}\n', group_by='activity', column_names='---\n- :hours\n' WHERE id=6;
        """)
        root = "/projects/1/time_entries"
        async with self._time_query_client() as client:
            for query in ("group_by=activity&c[]=hours", "query_id=6"):
                for offset in (0, 1):
                    result = await client.get(f"{root}?{query}&limit=1&offset={offset}", headers=key)
                    self.assertEqual(200, result.status_code)
                    self.assertIn('class="name">Project override</span> · 2 entries · 1:23', result.text)
                    self.assertEqual(1, result.text.count('class="time-entry"'))
                    self.assertNotIn('data-label="Activity"', result.text)
            self.db.executescript("UPDATE roles SET time_entries_visibility='own' WHERE id=9;")
            own = await client.get(root + "?query_id=6", headers=oauth)
            self.assertIn("1:08</th>", own.text)
            self.assertNotIn("1:23", own.text)
            for bad in ("group_by=unknown", "query_id=6&group_by=user"):
                self.assertEqual(400, (await client.get(root + "?" + bad, headers=key)).status_code)
            csv = await client.get(root + ".csv?query_id=6", headers=key)
            self.assertNotIn("entries", csv.text)
            self.assertNotIn("Project override", csv.text)

    async def test_time_query_round_trip_revision_and_type_isolation(self):
        oauth, key = self._time_query_credentials()
        path = "/projects/cookbook/queries"
        data = {"query[name]": "My review", "type": "TimeEntryQuery", "user_id": "me",
                "from": "2025-01-01", "to": "2025-01-02", "comments": "~verify", "sort": "hours:desc",
                "group_by": "activity", "c[]": ["hours", "comments"]}
        async with self._time_query_client() as client:
            new = await client.get(path + "/new?type=TimeEntryQuery&issue_id=1", headers=oauth)
            self.assertEqual(200, new.status_code)
            self.assertIn('name="issue_id" maxlength="256" value="1"', new.text)
            self.assertEqual(404, (await client.get("/queries/1/edit", headers=key)).status_code)
            self.assertEqual(403, (await client.post(path, headers={**oauth, "Origin": "https://other.example"},
                                                    data=data)).status_code)
            result = await client.post(path, headers=oauth, data=data)
            self.assertEqual(302, result.status_code)
            url = result.headers["location"]
            self.assertTrue(url.startswith("/projects/1/time_entries?query_id="))
            qid = int(url.split("=")[-1])
            member = f"/queries/{qid}"
            page = await client.get(url, headers=oauth)
            self.assertIn("My review", page.text)
            self.assertIn('class="group"', page.text)
            self.assertIn("Test &amp; verify", page.text)
            self.assertNotIn("Follow up", page.text)
            self.assertIn("Total time 1:08", page.text)
            csv = await client.get(url.replace("?", ".csv?"), headers=oauth)
            self.assertIn("my_review.csv", csv.headers["content-disposition"])
            self.assertEqual("Hours,Comment\n1.13,Test & verify\n", csv.text)
            revision = await self._query_revision(client, member, oauth)
            data.update({"revision": revision, "query[name]": "Revised"})
            self.assertEqual(400, (await client.post(member, headers=key, data={**data, "type": "IssueQuery"})).status_code)
            self.assertEqual(302, (await client.post(member, headers=oauth, data=data)).status_code)
            self.assertEqual(409, (await client.post(member, headers=oauth, data=data)).status_code)
            revision = await self._query_revision(client, member, oauth)
            deleted = await client.post(member, headers=oauth, data={"_method": "delete", "revision": revision,
                                                                    "type": "TimeEntryQuery"})
            self.assertEqual(302, deleted.status_code)
            self.assertEqual("/projects/1/time_entries", deleted.headers["location"])
            self.assertEqual(404, (await client.get(url, headers=oauth)).status_code)
            self.assertEqual((1,), self.db.execute("SELECT default_issue_query_id FROM projects WHERE id=1").fetchone())

    async def test_time_query_grants_advanced_metadata_and_invalid_filters(self):
        oauth, key = self._time_query_credentials()
        path = "/projects/1/queries"
        data = {"query[name]": "Team", "type": "TimeEntryQuery", "query[visibility]": "1"}
        async with self._time_query_client("off") as client:
            listing = await client.get("/projects/1/time_entries", headers=key)
            self.assertNotIn("Save query", listing.text)
            self.assertIn("Saved time queries", listing.text)
            self.assertEqual(404, (await client.post(path, headers=key, data=data)).status_code)
        async with self._time_query_client() as client:
            self.assertEqual(403, (await client.post(path, headers=oauth, data=data)).status_code)
            self.assertEqual(422, (await client.post(path, headers=key, data=data)).status_code)
            data["query[role_ids][]"] = ["9"]
            for extra in ({"user_id": "0"}, {"type": "Other"}, {"q": "test"}, {"sort": "missing"},
                          {"hours": "NaN"}, {"from": "2021-02-30"}, {"status_id": "*"}, {"group_by": "missing"},
                          {"spent_on": "*", "to": "2022-01-01"}, {"query[role_ids][]": ["9", "9"]}):
                self.assertEqual(400, (await client.post(path, headers=key, data={**data, **extra})).status_code, extra)
            result = await client.post(path, headers=key, data=data)
            url = result.headers["location"]
            qid = int(url.split("=")[1])
            self.assertEqual(200, (await client.get(url, headers=oauth)).status_code)
            self.assertEqual(403, (await client.get(f"/queries/{qid}/edit", headers=oauth)).status_code)
            self.db.executescript(f"DELETE FROM queries_roles WHERE query_id={qid};")
            self.assertEqual(403, (await client.get(url, headers=oauth)).status_code)
            self.db.executescript("UPDATE queries SET filters='---\nissue.status_id:\n  :operator: o\n  :values: []\n' WHERE id=6;")
            member = "/queries/6"
            revision = await self._query_revision(client, member, key)
            data = {"revision": revision, "query[name]": "Preserved", "keep_definition": "1"}
            self.assertEqual(409, (await client.post(member, headers=key, data={**data, "sort": "hours"})).status_code)
            self.assertEqual(302, (await client.post(member, headers=key, data=data)).status_code)
            self.assertIn("issue.status_id", self.db.execute("SELECT filters FROM queries WHERE id=6").fetchone()[0])

    async def test_time_creation_permissions_defaults_and_continue(self):
        oauth, key = self._time_write_credentials()
        actor = {**oauth, "Origin": "https://redmine.example"}
        url = "/issues/1/time_entries"
        async with self._account_client(time_entry_mode="oauth+api-key", time_entry_write_mode="oauth") as client:
            self.assertEqual(401, (await client.get(url + "/new")).status_code)
            self.assertEqual(403, (await client.get(url + "/new", headers=key)).status_code)
            self.assertEqual(405, (await client.get(url, headers=oauth)).status_code)
            self.assertEqual(403, (await client.get("/projects/6/time_entries/new", headers=oauth)).status_code)
            page = await client.get("/time_entries/new", headers=oauth)
            self.assertIn("Choose a project", page.text)
            page = await client.get(url + "/new", headers=oauth)
            self.assertEqual(200, page.status_code)
            self.assertIn('name="time_entry[issue_id]" value="1" readonly', page.text)
            self.assertIn('value="2" selected>Project override', page.text)
            self.assertNotIn('name="time_entry[user_id]"', page.text)
            data = {"time_entry[hours]": "1:30", "time_entry[spent_on]": "2021-01-01",
                    "time_entry[comments]": "<work>", "continue": "1"}
            self.assertEqual(403, (await client.post(url, data=data, headers=oauth)).status_code)
            for field, value, code in (("user_id", "6", 400), ("issue_id", "2", 400),
                                       ("project_id", "2", 403), ("activity_id", "1", 403),
                                       ("comments", ["a", "b"], 400)):
                rejected = await client.post(url, headers=actor, data={**data, f"time_entry[{field}]": value})
                self.assertEqual(code, rejected.status_code, field)
            failed = await client.post(url, headers=actor, data={**data, "time_entry[hours]": ""})
            self.assertEqual(422, failed.status_code)
            self.assertIn('&lt;work&gt;', failed.text)
            self.assertIn('role="alert"', failed.text)
            saved = await client.post(url, headers=actor, data=data)
            self.assertEqual(302, saved.status_code)
            location = saved.headers["location"]
            self.assertTrue(location.startswith(url + "/new?"))
            self.assertNotIn("comments", location)
            self.assertNotIn("hours", location)
            fresh = await client.get(location, headers=oauth)
            self.assertIn('value="2021-01-01"', fresh.text)
            self.assertNotIn('&lt;work&gt;', fresh.text)
            self.assertEqual([(1, 1, 21, 21, 2, 1.5, 2021, 1, 53)], self.db.execute(
                "SELECT project_id,issue_id,user_id,author_id,activity_id,hours,tyear,tmonth,tweek "
                "FROM time_entries WHERE id>6").fetchall())

    async def test_time_creation_global_worker_fields_and_project_binding(self):
        _, key = self._time_write_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :log_time_for_other_users\n' WHERE id=9;
            UPDATE member_roles SET role_id=9 WHERE member_id=5;
            INSERT INTO members VALUES(11,23,1);
            INSERT INTO member_roles VALUES(11,9,11,NULL);
            UPDATE custom_fields SET visible=1,default_value='Review' WHERE id=30;
        """)
        actor = {**key, "Origin": "https://redmine.example"}
        data = {"time_entry[project_id]": "1", "time_entry[hours]": "30m", "time_entry[user_id]": "23",
                "time_entry[custom_field_values][30]": "Plan"}
        async with self._time_menu_client() as client:
            page = await client.post("/time_entries/new", headers=actor, data={"time_entry[project_id]": "1"})
            self.assertIn('value="Review"', page.text)
            self.assertIn('name="time_entry[user_id]"', page.text)
            self.assertEqual(403, (await client.post("/time_entries", headers=actor,
                             data={**data, "time_entry[user_id]": "6"})).status_code)
            bad = await client.post("/projects/1/time_entries", headers=actor,
                                    data={**data, "time_entry[issue_id]": "3"})
            self.assertEqual(422, bad.status_code)
            result = await client.post("/time_entries", headers=actor, data=data)
            self.assertEqual(302, result.status_code)
            self.assertEqual("/projects/1/time_entries", result.headers["location"])
            self.assertEqual([(23, 21, "Plan")], self.db.execute("""
                SELECT user_id,author_id,value FROM time_entries t JOIN custom_values v ON v.customized_id=t.id
                WHERE t.id>6 AND v.customized_type='TimeEntry' AND v.custom_field_id=30
            """).fetchall())

    async def test_time_creation_webhook_atomicity(self):
        oauth, _ = self._time_webhook_credentials()
        actor = {**oauth, "Origin": "https://redmine.example"}
        data = {"time_entry[spent_on]": "2025-01-02", "time_entry[hours]": "1"}
        async with self._time_menu_client(issue_mode="oauth+api-key") as client:
            page = await client.get("/issues/1", headers=oauth)
            self.assertIn('href="/issues/1/time_entries/new"', page.text)
            path = "/issues/1/time_entries"
            self.assertEqual(422, (await client.post(path, headers=actor, data=data)).status_code)
            self.assertEqual(0, self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone()[0])
            data["time_entry[hours]"] = "15m"
            self.assertEqual(302, (await client.post(path, headers=actor, data=data)).status_code)
            self.assertEqual(1, self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone()[0])

    async def test_time_report_criteria_periods_filters_and_visibility(self):
        oauth, key = self._time_write_credentials()
        path = "/projects/cookbook/time_entries/report"
        self.db.executescript("""
            UPDATE issues SET subject='Hidden work' WHERE id=2;
            UPDATE roles SET issues_visibility='default' WHERE id=9;
            UPDATE issues SET author_id=6 WHERE id=2;
            UPDATE time_entries SET spent_on='2021-01-01',tyear=2021,tweek=53 WHERE id=1;
            UPDATE time_entries SET spent_on='2021-01-11',tyear=2021,tweek=2 WHERE id=2;
        """)
        params = "?criteria[]=activity&criteria[]=issue&criteria[]=status&criteria[]=project&columns=week&limit=1&to=2021-12-31"
        async with self._time_menu_client() as client:
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(400, (await client.get(path + ".csv", headers=key)).status_code)
            self.assertEqual(405, (await client.post(path, headers=key)).status_code)
            for invalid in ("columns=week&columns=day", "user_id=1&user_id=6", "encoding=bogus", "fake=1"):
                self.assertEqual(400, (await client.get(path + "?" + invalid, headers=key)).status_code)
            self.assertNotIn('id="time-report"', (await client.get(path, headers=key)).text)
            html = await client.get(path + params, headers=oauth)
            self.assertEqual(200, html.status_code)
            self.assertIn("Lunch &amp; dinner", html.text)
            self.assertNotIn("Hidden work", html.text)
            self.assertIn('class="subtotal"', html.text)
            self.assertIn(">1:23</td>", html.text)
            csv = await client.get(path + ".csv" + params, headers=oauth)
            self.assertEqual("text/csv; header=present", csv.headers["content-type"])
            self.assertEqual("private, no-store", csv.headers["cache-control"])
            self.assertEqual(b"", (await client.head(path + ".csv" + params, headers=oauth)).content)
            self.assertIn("Activity,Issue,Status,2020-53,2021-1,2021-2,Total time", csv.text)
            self.assertIn('Development,"","",1.12,"",0.25,1.38', csv.text)
            self.assertIn('Total time,"","",1.12,"",0.25,1.38', csv.text)
            self.assertIn("#2", csv.text)
            self.assertNotIn("Hidden work", csv.text)
            self.db.executescript("UPDATE roles SET time_entries_visibility='own' WHERE id=9;")
            filtered = await client.get(path + ".csv" + params, headers=oauth)
            self.assertNotIn("#2", filtered.text)
            self.assertNotIn("2021-2", filtered.text)

    async def test_time_report_custom_grants_and_csv(self):
        _, key = self._time_write_credentials()
        path = "/projects/1/time_entries/report.csv?issue_id=1&criteria[]=cf_30&columns=day"
        self.db.executescript("""
            DELETE FROM custom_fields_roles WHERE custom_field_id=30;
            UPDATE custom_fields SET field_format='list',name='=Title' WHERE id=30;
            UPDATE custom_values SET value=' +SUM(1)' WHERE custom_field_id=30;
        """)
        async with self._time_menu_client() as client:
            self.assertEqual(400, (await client.get(path, headers=key)).status_code)
            self.db.executescript("INSERT INTO custom_fields_roles VALUES(30,9);")
            csv = await client.get(path + "&encoding=UTF-8", headers=key)
            self.assertTrue(csv.content.startswith(b'\xef\xbb\xbf"\t=Title",2025-01-02,Total time'))
            self.assertIn('"\t +SUM(1)",1.12,1.12', csv.text)
            self.db.executescript("UPDATE users SET language='fr' WHERE id=21;")
            french = await client.get(path, headers=key)
            self.assertIn("2025-01-02;Temps total", french.text)
            self.assertIn(";1,12;1,12", french.text)

    async def test_time_report_issue_field_scope_and_period_cap(self):
        oauth, _ = self._time_write_credentials()
        self.db.executescript("""
            INSERT INTO custom_fields(id,position,type,name,field_format,visible,multiple,is_for_all)
                VALUES(61,1,'IssueCustomField','Phase','list',1,0,1);
            INSERT INTO custom_values VALUES(NULL,'Issue',1,61,'Retired');
            UPDATE time_entries SET spent_on='2023-12-30' WHERE id=1;
        """)
        async with self._time_menu_client() as client:
            path = "/projects/1/time_entries/report?criteria[]=cf_61&columns=day"
            html = await client.get(path, headers=oauth)
            self.assertEqual(200, html.status_code)
            self.assertNotIn("Retired", html.text)
            self.assertIn("first 100 periods", html.text)
            self.assertIn("2024-02-29", html.text)
            self.assertNotIn("2025-01-02", html.text)
            self.db.executescript("INSERT INTO custom_fields_trackers VALUES(61,1)")
            self.assertIn("Retired", (await client.get(path, headers=oauth)).text)
            self.db.executescript("UPDATE custom_fields SET is_for_all=0 WHERE id=61")
            self.assertNotIn("Retired", (await client.get(path, headers=oauth)).text)

    async def test_time_creation_clears_default_multiple_values(self):
        oauth, _ = self._time_write_credentials()
        self.db.executescript("""
            UPDATE custom_fields SET field_format='list',multiple=1,visible=1,default_value='Build',
                possible_values='---\n- Plan\n- Build\n' WHERE id=30;
        """)
        actor = {**oauth, "Origin": "https://redmine.example"}
        async with self._time_menu_client() as client:
            path = "/projects/1/time_entries"
            page = await client.get(path + "/new", headers=oauth)
            self.assertIn('value="Build" selected', page.text)
            field = "time_entry[custom_field_values][30][]"
            self.assertIn(f'type="hidden" name="{field}" value=""', page.text)
            for selection in ([""], ["", "Plan", "Build"]):
                response = await client.post(path, headers=actor, data={"time_entry[hours]": "1", field: selection})
                self.assertEqual(302, response.status_code)
                values = self.db.execute("""
                    SELECT value FROM custom_values WHERE customized_type='TimeEntry' AND custom_field_id=30
                    AND customized_id=(SELECT max(id) FROM time_entries) ORDER BY id
                """).fetchall()
                self.assertEqual(selection[1:], [v for v, in values if v])

    async def test_time_menu_list_permissions_and_selection(self):
        oauth, key = self._time_write_credentials()
        path = "/time_entries/context_menu"
        url = "/projects/cookbook/time_entries?issue_id=1"
        async with self._account_client(time_entry_write_mode="oauth") as client:
            self.assertEqual(404, (await client.get(url, headers=oauth)).status_code)
        async with self._account_client(time_entry_mode="oauth+api-key", time_entry_write_mode="oauth") as client:
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(405, (await client.get("/time_entries/bulk_update", headers=key)).status_code)
            self.assertEqual(404, (await client.get(path, headers=key)).status_code)
            listing = await client.get(url, headers=key)
            self.assertEqual(200, listing.status_code)
            self.assertEqual("private, no-store", listing.headers["cache-control"])
            self.assertIn("Test &amp; verify", listing.text)
            self.assertNotIn("Follow up", listing.text)
            self.assertIn('id="time-entry-1"', listing.text)
            self.assertIn('value="1"', listing.text)
            self.assertEqual(b"", (await client.head(url, headers=key)).content)
            self.assertEqual(400, (await client.get(url + "&issue_id=2", headers=key)).status_code)
            for invalid in ("ids[]=0", "ids[]=1&ids[]=1", "ids[]=1&duplicate=1",
                            "&".join(f"ids[]={i}" for i in range(1, 102))):
                self.assertEqual(400, (await client.get(path + "?" + invalid, headers=key)).status_code)
            page = await client.get(path + "?ids[]=1", headers=key)
            self.assertIn("read-only", page.text)
            self.assertNotIn("/time_entries/destroy", page.text)
            self.assertEqual(403, (await client.get("/time_entries/1/edit", headers=key)).status_code)
            page = await client.get(path + "?ids[]=1", headers=oauth)
            self.assertIn('href="/time_entries/1/edit"', page.text)
            self.assertIn('/time_entries/destroy?', page.text)
            self.assertIn('name="time_entry[activity_id]" value="2" aria-current="true" disabled', page.text)
            self.assertEqual(403, (await client.post(path, headers=oauth, data={"ids[]": "1"})).status_code)
            self.db.executescript("UPDATE roles SET time_entries_visibility='own' WHERE id IN (8,9);")
            denied = await client.get(path + "?ids[]=1&ids[]=2", headers=oauth)
            self.assertEqual(404, denied.status_code)
            self.assertNotIn("Test", denied.text)
            self.assertEqual(404, (await client.get(path + "?ids[]=1&ids[]=99999", headers=oauth)).status_code)

    async def test_time_menu_bulk_custom_fields_and_stale_revision(self):
        _, key = self._time_write_credentials()
        auth = {**key, "Origin": "https://redmine.example"}
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :edit_time_entries\n',time_entries_visibility='all' WHERE id=9;
            UPDATE custom_fields SET field_format='list',name='Type <label>',visible=1,
                possible_values='---\n- Coding\n- Testing\n' WHERE id=30;
            INSERT INTO custom_fields(id,position,type,name,field_format,visible,multiple)
                VALUES(31,2,'TimeEntryCustomField','Secret','bool',0,0),
                      (32,3,'TimeEntryCustomField','Multi','list',1,1);
            UPDATE custom_fields SET possible_values='---\n- Alpha\n- Beta\n' WHERE id=32;
            INSERT INTO enumerations VALUES(15,3,'TimeEntryActivity',NULL,'Support',0,1,NULL);
        """)
        path = "/time_entries/context_menu"
        save = "/time_entries/bulk_update"
        async with self._time_menu_client() as client:
            page = await client.post(path, headers=auth, data={"ids[]": ["2", "1"], "back_url": "//outside.example"})
            self.assertEqual(200, page.status_code)
            self.assertIn(">Bulk edit</a>", page.text)
            self.assertIn("Type &lt;label&gt;", page.text)
            self.assertIn('value="__none__"', page.text)
            for hidden in ("outside.example", "Multi", "Secret"):
                self.assertNotIn(hidden, page.text)
            data = {"ids[]": ["1", "2"], "revision": self._time_revision(page)}
            wrong = {**auth, "Origin": "https://other.example"}
            self.assertEqual(403, (await client.post(save, headers=wrong, data=data)).status_code)
            hidden = {**data, "time_entry[custom_field_values][31]": "1"}
            self.assertEqual(403, (await client.post(save, headers=auth, data=hidden)).status_code)
            data.update({"time_entry[activity_id]": "15", "time_entry[custom_field_values][30]": "Testing",
                         "time_entry[custom_field_values][32][]": ["Alpha", "Beta"]})
            for status in (302, 409):
                self.assertEqual(status, (await client.post(save, headers=auth, data=data)).status_code)
            self.assertEqual([(15,), (15,)], self.db.execute("SELECT activity_id FROM time_entries WHERE id IN (1,2)").fetchall())
            self.assertEqual([(30, "Testing"), (31, None), (32, "Alpha"), (32, "Beta")] * 2, self.db.execute(
                "SELECT custom_field_id,value FROM custom_values WHERE customized_type='TimeEntry' "
                "ORDER BY customized_id,custom_field_id,id").fetchall())
            page = await client.get("/time_entries/bulk_edit?ids[]=1&ids[]=2", headers=auth)
            data["revision"] = self._time_revision(page)
            self.db.executescript("UPDATE roles SET permissions='---\n- :view_time_entries\n' WHERE id=9;")
            self.assertEqual(403, (await client.post(save, headers=auth, data=data)).status_code)

    async def test_time_menu_move_and_calendar_buckets(self):
        oauth, _ = self._time_write_credentials()
        auth = {**oauth, "Origin": "https://redmine.example"}
        self.db.executescript("UPDATE member_roles SET role_id=9 WHERE member_id=5;")
        async with self._time_menu_client() as client:
            page = await client.get("/time_entries/1/edit", headers=auth)
            self.assertIn('name="time_entry[hours]" value="1.125"', page.text)
            data = {"ids[]": "1", "revision": self._time_revision(page), "time_entry[project_id]": "2"}
            preview = await client.post("/time_entries/bulk_edit", headers=auth, data=data)
            self.assertEqual(200, preview.status_code)
            self.assertIn('name="time_entry[project_id]" value="2"', preview.text)
            data.update({"time_entry[activity_id]": "1", "time_entry[issue_id]": "3",
                         "time_entry[spent_on]": "2021-01-01", "time_entry[hours]": "2:15"})
            self.assertEqual(302, (await client.post("/time_entries/bulk_update", headers=auth, data=data)).status_code)
            self.assertEqual((2, 3, 1, 2.25, 2021, 1, 53), self.db.execute(
                "SELECT project_id,issue_id,activity_id,hours,tyear,tmonth,tweek FROM time_entries WHERE id=1").fetchone())

    async def test_time_menu_project_intersection_and_implicit_move(self):
        oauth, key = self._time_write_credentials()
        auth = {**oauth, "Origin": "https://redmine.example"}
        self.db.executescript("""
            UPDATE member_roles SET role_id=9 WHERE member_id=5;
            UPDATE time_entries SET comments='Line one' || char(10) || '</textarea>' WHERE id=1;
            INSERT INTO enumerations VALUES(15,3,'TimeEntryActivity',NULL,'Support',0,1,NULL);
        """)
        async with self._time_menu_client() as client:
            mixed = await client.get("/time_entries/context_menu?ids[]=1&ids[]=5", headers=auth)
            self.assertEqual(200, mixed.status_code)
            self.assertIn('value="15">Support', mixed.text)
            for value in ("1", "2"):
                self.assertNotIn(f'name="time_entry[activity_id]" value="{value}"', mixed.text)
            form = await client.get("/time_entries/1/edit", headers=key)
            self.assertIn("Line one\n&lt;/textarea&gt;", form.text)
            data = {"ids[]": "1", "revision": self._time_revision(form), "time_entry[issue_id]": "3",
                    "time_entry[activity_id]": "1"}
            changed = await client.post("/time_entries/bulk_update", headers=auth, data=data)
            self.assertEqual(302, changed.status_code)
            self.assertEqual((2, 3, 1), self.db.execute(
                "SELECT project_id,issue_id,activity_id FROM time_entries WHERE id=1").fetchone())

    async def test_time_menu_partial_update_and_atomic_delete(self):
        _, key = self._time_webhook_credentials()
        auth = {**key, "Origin": "https://redmine.example"}
        self.db.executescript("""
            UPDATE time_entries SET user_id=21,activity_id=2,issue_id=1,spent_on='2025-01-10' WHERE id IN (1,2);
        """)
        async with self._time_menu_client() as client:
            path = "/time_entries/destroy"
            page = await client.get("/time_entries/context_menu?ids[]=1&ids[]=2", headers=key)
            data = {"ids[]": ["1", "2"], "revision": self._time_revision(page), "time_entry[hours]": "1.5"}
            result = await client.post("/time_entries/bulk_update", headers=auth, data=data)
            self.assertEqual(422, result.status_code)
            self.assertIn("Saved 1 of 2", result.text)
            self.assertEqual([(1.5,), (0.25,)], self.db.execute("SELECT hours FROM time_entries WHERE id IN (1,2) ORDER BY id").fetchall())
            self.assertEqual(1, self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone()[0])
            data.pop("time_entry[hours]")
            data["confirm"] = "1"
            self.assertEqual(409, (await client.post(path, headers=auth, data=data)).status_code)
            review = await client.get(path + "?ids[]=1&ids[]=2", headers=auth)
            self.assertIn("Permanently delete", review.text)
            data["revision"] = self._time_revision(review)
            self.db.executescript("UPDATE custom_values SET value='Changed' WHERE customized_type='TimeEntry';")
            self.assertEqual(409, (await client.post(path, headers=auth, data=data)).status_code)
            data["revision"] = self._time_revision(await client.get(path + "?ids[]=1&ids[]=2", headers=auth))
            self.db.executescript("""
                CREATE TRIGGER stop_second BEFORE DELETE ON time_entries WHEN old.id=2
                BEGIN SELECT raise(ABORT, 'blocked'); END;
            """)
            self.assertEqual(503, (await client.post(path, headers=auth, data=data)).status_code)
            self.assertEqual(2, self.db.execute("SELECT count(*) FROM time_entries WHERE id IN (1,2)").fetchone()[0])
            self.assertEqual(1, self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone()[0])
            self.db.executescript("DROP TRIGGER stop_second;")
            with patch("python_core_webhooks.DeliveryLimit.account", side_effect=[None, ValueError("Limit")]):
                self.assertEqual(503, (await client.post(path, headers=auth, data=data)).status_code)
            self.assertEqual(2, self.db.execute("SELECT count(*) FROM time_entries WHERE id IN (1,2)").fetchone()[0])
            self.assertEqual(1, self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone()[0])
            self.assertEqual(302, (await client.post(path, headers=auth, data=data)).status_code)
            self.assertEqual(0, self.db.execute("SELECT count(*) FROM time_entries WHERE id IN (1,2)").fetchone()[0])
            self.assertEqual(0, self.db.execute("SELECT count(*) FROM custom_values WHERE customized_type='TimeEntry'").fetchone()[0])
            self.assertEqual(3, self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone()[0])

    def _time_webhook_credentials(self):
        oauth, key, _ = self._issue_log_credentials()
        self.db.executescript("""
            UPDATE member_roles SET role_id=8 WHERE member_id=6;
            DELETE FROM custom_fields_roles WHERE custom_field_id=30;
            UPDATE roles SET permissions=permissions || '- :edit_own_time_entries\n' WHERE id=9;
            UPDATE oauth_access_tokens SET scopes='view_time_entries edit_own_time_entries log_time view_issues';
            UPDATE webhooks SET events='---\n- time_entry.created\n- time_entry.updated\n- time_entry.deleted\n' WHERE id=3;
        """)
        return oauth, key

    async def test_time_entry_webhook_skips_obsolete_events_and_claims_delete_once(self):
        oauth, key = self._time_webhook_credentials()
        async with self._account_client(time_entry_write_mode="oauth+api-key") as client:
            attrs = {"hours": "25m", "comments": "First", "custom_field_values": {"30": "Internal"}}
            result = await client.post("/projects/1/time_entries.json", headers=oauth, json={"time_entry": attrs})
            self.assertEqual(201, result.status_code)
            path = "/time_entries/7.xml"
            self.assertEqual(204, (await client.patch(path, headers=key, data={"time_entry[comments]": "Next"})).status_code)
            with patch("python_core_webhook_http.post", return_value="sent") as send:
                self.assertEqual("skipped", webhooks.deliver_next(self.path, None))
                self.assertEqual("sent", webhooks.deliver_next(self.path, None))
                event = json.loads(send.call_args.args[2])
                self.assertEqual("time_entry.updated", event["type"])
                self.assertEqual("Next", event["data"]["time_entry"]["comments"])
                self.assertEqual("Internal", event["data"]["time_entry"]["custom_fields"][0]["value"])
                self.assertEqual(204, (await client.delete(path, headers=oauth)).status_code)
                outcomes = await asyncio.gather(*(asyncio.to_thread(webhooks.deliver_next, self.path, None) for _ in range(2)))
                self.assertEqual(["empty", "sent"], sorted(outcomes))
                self.assertEqual(2, send.call_count)
                event = json.loads(send.call_args.args[2])
                self.assertEqual("time_entry.deleted", event["type"])
                self.assertEqual(7, event["data"]["time_entry"]["id"])
                self.assertIsNone(event["data"]["time_entry"]["custom_fields"][0]["value"])

    async def test_time_entry_webhook_rechecks_deleted_worker_fields_and_reused_ids(self):
        _, key = self._time_webhook_credentials()
        self.db.executescript("""
            UPDATE roles SET permissions=permissions || '- :edit_time_entries\n',time_entries_visibility='all' WHERE id=9;
            INSERT INTO custom_values(customized_type,customized_id,custom_field_id,value) VALUES('TimeEntry',2,30,'Work');
        """)
        baseline = sqlite3.connect(":memory:")
        self.addCleanup(baseline.close)
        self.db.backup(baseline)
        async with self._account_client(time_entry_write_mode="oauth+api-key") as client:
            for change in (
                "UPDATE roles SET time_entries_visibility='own'",
                "UPDATE roles SET permissions='---\n- :use_webhooks\n' WHERE id=9",
                "DELETE FROM enabled_modules WHERE name='time_tracking'",
                "UPDATE custom_fields SET visible=0 WHERE id=30",
                "DELETE FROM custom_fields WHERE id=30",
                "INSERT INTO time_entries(id,project_id,user_id) VALUES(2,2,21)",
                "UPDATE webhooks SET active=0",
            ):
                self.assertEqual(204, (await client.delete("/time_entries/2.json", headers=key)).status_code)
                self.assertEqual((1,), self.db.execute("SELECT count(*) FROM python_webhook_deliveries").fetchone())
                with self.db:
                    self.db.execute(change)
                with patch("python_core_webhook_http.post") as send:
                    self.assertEqual("skipped", webhooks.deliver_next(self.path, None), change)
                    send.assert_not_called()
                baseline.backup(self.db)

    async def test_time_entry_webhook_queue_failure_rolls_back_all_writes(self):
        _, key = self._time_webhook_credentials()
        self.db.executescript("DROP TABLE python_webhook_deliveries;")
        async with self._account_client(time_entry_write_mode="oauth+api-key") as client:
            data = {"time_entry": {"comments": "Unsaved", "hours": 1, "custom_field_values": {"30": "Lost"}}}
            for method, path in (("POST", "/projects/1/time_entries.json"), ("PATCH", "/time_entries/1.json"),
                                 ("DELETE", "/time_entries/1.json")):
                response = await client.request(method, path, headers=key, json=None if method == "DELETE" else data)
                self.assertEqual(503, response.status_code, method)
                self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
                self.assertEqual((6,), self.db.execute("SELECT count(*) FROM time_entries").fetchone())
                self.assertEqual(("Test & verify",), self.db.execute("SELECT comments FROM time_entries WHERE id=1").fetchone())
                self.assertEqual([("Task & test",)], self.db.execute(
                    "SELECT value FROM custom_values WHERE customized_type='TimeEntry'").fetchall())

    async def test_time_entry_callback_and_storage_failure_roll_back_key_tracking(self):
        _, key = self._time_write_credentials()
        path = "/projects/1/time_entries.json"
        async with self._account_client("off", time_entry_write_mode="oauth+api-key") as client:
            for sql in ("INSERT INTO settings VALUES('webhooks_enabled','1');",
                        """DELETE FROM settings WHERE name='webhooks_enabled';
                           CREATE TRIGGER fail_field AFTER INSERT ON custom_values BEGIN DELETE FROM users; END;"""):
                self.db.executescript(sql)
                r = await client.post(path, headers=key, json={"time_entry": {"hours": 1}})
                self.assertEqual(503, r.status_code)
                self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
                self.assertEqual(6, self.db.execute("SELECT count(*) FROM time_entries").fetchone()[0])

    async def test_authenticated_time_visibility_and_worker_filters(self):
        oauth, key = self._time_credentials()
        async with self._account_client("off", time_entry_mode="oauth+api-key") as client:
            async def entries(query):
                response = await client.get("/time_entries.json?" + query, headers=oauth)
                self.assertEqual(200, response.status_code, query)
                return response.json()["time_entries"]

            page = await client.get("/time_entries.json?limit=1&offset=1", headers=oauth)
            self.assertEqual(200, page.status_code)
            self.assertEqual("private, no-store", page.headers["cache-control"])
            self.assertNotIn("etag", page.headers)
            self.assertEqual(4, page.json()["total_count"])
            self.assertEqual([1], [t["id"] for t in page.json()["time_entries"]])
            self.assertEqual("Task & test", page.json()["time_entries"][0]["custom_fields"][0]["value"])
            self.assertEqual(200, (await client.head("/projects/private/time_entries.xml", headers=key)).status_code)
            self.assertEqual(403, (await client.get("/time_entries/6.xml", headers=key)).status_code)
            self.assertEqual(404, (await client.get("/time_entries/999.json", headers=key)).status_code)
            for query, ids in [
                ("user_id=me", [5, 1, 4]), ("author_id=me", [5, 1, 2, 4]), ("user_id=!me", [2]),
                ("user.group=22", [5, 1, 4]), ("user.group=!*", [2]), ("user.group=!22", [2]),
                ("user.role=9", [1]), ("user.role=8", [5, 1, 4]), ("user.role=!*", [2]),
                ("user.role=!8", [2]), ("project_id=2", [5]), ("issue_id=~2", [2]),
            ]:
                self.assertEqual(ids, [row["id"] for row in await entries(query)], query)
            self.db.executescript("UPDATE users SET language='ja' WHERE id=21;")
            private = (await entries("issue_id=2"))[0]
            self.assertEqual({"id": 2}, private["issue"])
            self.assertEqual("匿名ユーザー", private["user"]["name"])
            self.db.executescript("UPDATE roles SET permissions='---\n- :view_issues\n' WHERE id=9;")
            self.assertEqual(403, (await client.get("/time_entries/2.xml", headers=key)).status_code)
            self.assertEqual([5, 1, 4], [t["id"] for t in await entries("author_id=me")])
            self.db.executescript("DELETE FROM members WHERE id=5;")
            self.assertEqual(403, (await client.get("/projects/private/time_entries.json", headers=oauth)).status_code)
            self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
            self.assertEqual(403, (await client.get("/time_entries/5.json", headers=oauth)).status_code)
            self.assertEqual(200, (await client.get("/time_entries/5.json", headers=key)).status_code)

    async def test_authenticated_time_mode_and_usage_accounting(self):
        oauth, key = self._time_credentials()
        path = "/time_entries/1.json"
        async with self._account_client(issue_mode="oauth+api-key", project_mode="oauth+api-key") as client:
            for url in (path, "/queries.json"):
                self.assertEqual(403, (await client.get(url, headers=key)).status_code)
        async with self._account_client(time_entry_mode="oauth") as client:
            for url, headers in ((path, key), (path, {**oauth, **key}), ("/queries.xml", oauth)):
                self.assertEqual(403, (await client.get(url, headers=headers)).status_code)
        async with self._account_client(time_entry_mode="oauth+api-key", query_mode="oauth") as client:
            self.db.executescript("UPDATE time_entries SET spent_on='invalid' WHERE id=1;")
            self.assertEqual(503, (await client.get(path, headers=key)).status_code)
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.assertEqual(403, (await client.get("/time_entries/6.json", headers=key)).status_code)
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project';")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET revoked_at=datetime('now'); DELETE FROM tokens;")
            for url in (path, "/time_entries.xml", "/queries.json"):
                self.assertEqual(401, (await client.get(url, headers=oauth)).status_code)
            self.assertEqual(401, (await client.get(path, headers=key)).status_code)
            self.db.executescript("UPDATE settings SET value='0' WHERE name='login_required';")
            self.assertEqual(200, (await client.get("/time_entries/2.xml", headers=key)).status_code)
            self.assertEqual(401, (await client.get("/time_entries/5.xml", headers=key)).status_code)

    async def test_authenticated_query_catalog_and_time_execution(self):
        oauth, key = self._time_credentials()
        self.db.executescript("""
            UPDATE queries SET user_id=21 WHERE id=2;
            UPDATE queries SET visibility=1,filters='---\nuser_id:\n  :operator: "="\n  :values:\n  - me\nuser.role:\n  :operator: "="\n  :values:\n  - "9"\n' WHERE id=6;
            INSERT INTO queries_roles VALUES(6,9);
        """)
        query = "/projects/1/time_entries.json?query_id=6"
        catalog = "/queries.json?type=TimeEntryQuery"
        async with self._account_client("off", query_mode="oauth+api-key", time_entry_mode="oauth+api-key") as client:
            async def ids(url, headers):
                response = await client.get(url, headers=headers)
                self.assertEqual(200, response.status_code)
                self.assertEqual("private, no-store", response.headers["cache-control"])
                return [row["id"] for row in response.json()["queries"]]

            self.assertEqual([4, 2], await ids("/queries.json", oauth))
            self.assertEqual([4, 2, 1, 5], await ids("/queries.json", key))
            self.assertEqual([6], await ids(catalog, oauth))
            page = (await client.get("/queries.json?offset=1&limit=1", headers=key)).json()
            self.assertEqual(4, page["total_count"])
            self.assertFalse(page["queries"][0]["is_public"])
            self.assertEqual([1], [t["id"] for t in (await client.get(query, headers=oauth)).json()["time_entries"]])
            self.db.executescript("DELETE FROM queries_roles;")
            self.assertEqual([], await ids(catalog, key))
            self.assertEqual(403, (await client.get(query, headers=key)).status_code)
            self.db.executescript("UPDATE queries SET visibility=0,user_id=21 WHERE id=6;")
            self.assertEqual([6], await ids(catalog, key))
            self.assertEqual(200, (await client.get(query, headers=key)).status_code)
            self.db.executescript("UPDATE queries SET user_id=23; UPDATE users SET admin=1 WHERE id=21;")
            self.assertEqual([], await ids(catalog, key))
            self.assertEqual(200, (await client.get(query, headers=key)).status_code)

    async def test_authenticated_project_oauth_scopes_and_role_changes(self):
        oauth, key = self._account_credentials()
        self.db.executescript("""
            UPDATE settings SET value='1' WHERE name='login_required';
            UPDATE member_roles SET inherited_from=1 WHERE member_id=5;
            UPDATE projects SET default_version_id=11 WHERE id=2;
        """)
        path = "/projects/private.json"
        async with self._account_client("off", project_mode="oauth") as client:
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertEqual(403, (await client.get("/users/current.json", headers=oauth)).status_code)
            self.assertEqual(401, (await client.get(path)).status_code)
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            empty = (await client.get("/projects.json", headers=oauth)).json()
            self.assertEqual((0, []), (empty["total_count"], empty["projects"]))
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_project';")
            own = (await client.get(path, headers=oauth)).json()["project"]
            self.assertEqual(11, own["default_version"]["id"])
            page = await client.get("/projects.json?limit=1&page=3", headers=oauth)
            self.assertEqual("private, no-store", page.headers["cache-control"])
            self.assertNotIn("etag", page.headers)
            self.assertEqual(4, page.json()["total_count"])
            self.assertEqual([2], [p["id"] for p in page.json()["projects"]])
            child = "/projects/docs.json"
            self.assertEqual(2, (await client.get(child, headers=oauth)).json()["project"]["parent"]["id"])
            self.db.executescript("DELETE FROM members WHERE id=5;")
            self.assertNotIn("parent", (await client.get(child, headers=oauth)).json()["project"])
            self.assertEqual(403, (await client.get(path, headers={**oauth, "If-None-Match": "*"})).status_code)
            page = (await client.get("/projects.json?offset=2&limit=1", headers=oauth)).json()
            self.assertEqual((3, 3), (page["total_count"], page["projects"][0]["id"]))
            self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            self.assertEqual(200, (await client.head(path, headers=oauth)).status_code)
            self.assertEqual(403, (await client.get("/projects/archive.xml", headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET revoked_at=datetime('now');")
            self.assertEqual(401, (await client.get(path, headers=oauth)).status_code)

    async def test_authenticated_project_roles_includes_and_key_tracking(self):
        oauth, key = self._account_credentials()
        self.db.executescript("""
            UPDATE oauth_access_tokens SET scopes='view_project';
            UPDATE roles SET permissions='---\n- :view_time_entries\n' WHERE builtin=1;
            INSERT INTO projects_trackers VALUES(1,2);
        """)
        path = "/projects/1.json?include=trackers,issue_categories,time_entry_activities,enabled_modules"
        async with self._account_client(project_mode="oauth+api-key") as client:
            limited = (await client.get(path, headers=oauth)).json()["project"]
            self.assertNotIn("trackers", limited)
            self.assertIn("enabled_modules", limited)
            self.assertEqual("For group only", limited["custom_fields"][0]["value"])
            settings = "---\npermissions_all_trackers:\n  view_issues: '0'\npermissions_tracker_ids:\n  view_issues:\n  - '2'\n"
            with self.db:
                self.db.execute("UPDATE roles SET settings=? WHERE id=9", (settings,))
                self.db.execute("UPDATE oauth_access_tokens SET scopes='view_project view_issues'")
            allowed = (await client.get(path, headers=oauth)).json()["project"]
            self.assertEqual([2], [t["id"] for t in allowed["trackers"]])
            self.assertIn("issue_categories", allowed)
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            response = await client.get(path, headers=key)
            self.assertEqual(allowed, response.json()["project"])
            self.assertNotIn("api_key", response.text)
            self.assertTrue(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("DELETE FROM members WHERE id=1;")
            override = (await client.get(path, headers=key)).json()["project"]
            self.assertIn("custom_fields", override)
            self.assertNotIn("trackers", override)
            self.assertNotIn("time_entry_activities", override)
            self.db.executescript("DELETE FROM members WHERE id=4;")
            builtin = (await client.get(path, headers=key)).json()["project"]
            self.assertNotIn("custom_fields", builtin)
            self.assertIn("time_entry_activities", builtin)
            self.db.executescript("DELETE FROM tokens;")
            public = await client.get("/projects.json", headers=key)
            self.assertEqual([1, 6, 3], [p["id"] for p in public.json()["projects"]])
            self.assertEqual("private, no-store", public.headers["cache-control"])
            self.assertEqual(401, (await client.get("/projects/2.json", headers=key)).status_code)
            self.db.executescript("UPDATE settings SET value='1' WHERE name='login_required';")
            self.assertEqual(401, (await client.get(path, headers=key)).status_code)

    async def test_authenticated_project_usage_on_denial_and_render_failure(self):
        _, key = self._account_credentials()
        self.db.executescript("DELETE FROM members WHERE id=5;")
        async with self._account_client(project_mode="oauth+api-key") as client:
            for path, status in (("/projects/2.json", 403), ("/projects/missing.xml", 404)):
                self.db.executescript("UPDATE tokens SET updated_on=NULL;")
                denied = await client.get(path, headers=key)
                self.assertEqual(status, denied.status_code)
                self.assertFalse(denied.content)
                self.assertTrue(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("UPDATE tokens SET updated_on=NULL;")
            with patch("python_catalog.MAX_BODY", 1):
                self.assertEqual(503, (await client.get("/projects/1.json", headers=key)).status_code)
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])

    async def test_authenticated_project_filters_and_request_boundaries(self):
        oauth, key = self._account_credentials()
        path = "/projects.json"
        async with self._account_client(scheme="http", project_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
        async with self._account_client(project_mode="oauth+api-key") as client:
            for headers in (list(key.items()) * 2, {**key, **oauth}, {**key, "Cookie": "unsupported"}):
                self.assertEqual(403, (await client.get(path, headers=headers)).status_code)
            for query in ("id=0", "id=2|", "is_public=3", "id=3&id=2", "key=unsupported"):
                self.assertEqual(400, (await client.get(path + "?" + query, headers=key)).status_code)
            for query, expected in (("is_public=0", [2]), ("id=1%7C2", [1, 2]), ("id=!1%7C3", [6, 2])):
                data = (await client.get(path + "?" + query, headers=key)).json()
                self.assertEqual(expected, [p["id"] for p in data["projects"]])
                self.assertEqual(len(expected), data["total_count"])
            self.assertEqual(403, (await client.get("/projects/1/issues.json", headers=key)).status_code)
            self.assertEqual(405, (await client.post(path, headers=key)).status_code)
        with self.assertRaises(ValueError):
            self._account_client(project_mode="unsupported")

    async def test_account_oauth_scopes_and_lifecycle(self):
        oauth, key = self._account_credentials()
        self.db.executescript("""
            UPDATE settings SET value='1' WHERE name='login_required';
            UPDATE users SET admin=1,twofa_scheme='totp',auth_source_id=1 WHERE id=21;
            CREATE TABLE groups_users(group_id INTEGER,user_id INTEGER);
            INSERT INTO groups_users VALUES(22,21);
        """)
        profile = "/users/current.json?include=groups,auth_source,memberships"
        account = "/my/account.json"
        async with self._account_client("oauth") as client:
            self.assertEqual(403, (await client.get(account, headers=key)).status_code)
            response = await client.get(account, headers=oauth)
            self.assertEqual(200, response.status_code)
            self.assertEqual("private, no-store", response.headers["cache-control"])
            self.assertNotIn("etag", response.headers)
            me = response.json()["user"]
            self.assertFalse(me["admin"])
            self.assertEqual("Test@example.test", me["mail"])
            self.assertNotIn("api_key", me)
            self.assertEqual(1, len(me["custom_fields"]))
            own = (await client.get(profile, headers=oauth)).json()["user"]
            self.assertEqual([], own["memberships"])
            self.assertEqual("totp", own["twofa_scheme"])
            for name in ("mail", "api_key", "groups", "status", "auth_source"):
                self.assertNotIn(name, own)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='view_members';")
            entries = (await client.get(profile, headers=oauth)).json()["user"]["memberships"]
            self.assertEqual([1, 5], [m["id"] for m in entries])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            admin = (await client.get(profile, headers=oauth)).json()["user"]
            self.assertTrue(admin["admin"])
            self.assertEqual([1, 5, 6], [m["id"] for m in admin["memberships"]])
            self.assertEqual([{"id": 22, "name": "QA & Ops"}], admin["groups"])
            self.assertEqual({"id": 1, "name": "Directory"}, admin["auth_source"])
            self.assertNotIn("api_key", admin)
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            for sql in (
                "UPDATE oauth_access_tokens SET expires_in=1,created_at=datetime('now','-1 hour');",
                "UPDATE oauth_access_tokens SET expires_in=NULL,revoked_at=datetime('now');",
                "UPDATE oauth_access_tokens SET revoked_at=NULL; UPDATE users SET status=3 WHERE id=21;",
                "UPDATE users SET status=1 WHERE id=21; UPDATE oauth_access_tokens SET resource_owner_id=NULL;",
                "UPDATE oauth_access_tokens SET resource_owner_id=21; DELETE FROM oauth_applications;",
            ):
                self.db.executescript(sql)
                denied = await client.get(account, headers={**oauth, "If-None-Match": "*"})
                self.assertEqual(401, denied.status_code)
                self.assertFalse(denied.content)

    async def test_account_key_tracking_and_rollback(self):
        _, key = self._account_credentials()
        profile = "/users/21.xml?include=memberships"
        async with self._account_client() as client:
            head = await client.head(profile, headers=key)
            self.assertEqual(200, head.status_code)
            self.assertFalse(head.content)
            usage = self.db.execute("SELECT updated_on FROM tokens").fetchone()[0]
            self.assertTrue(usage)
            response = await client.get(profile, headers={**key, "If-None-Match": "*"})
            self.assertEqual(200, response.status_code)
            self.assertEqual(int(head.headers["content-length"]), len(response.content))
            self.assertTrue(ElementTree.fromstring(response.content).findtext("api_key") == key["X-Redmine-API-Key"])
            self.assertEqual(usage, self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("""
                UPDATE tokens SET updated_on=NULL;
                CREATE TRIGGER extra_update AFTER UPDATE ON tokens
                    BEGIN UPDATE users SET firstname='changed' WHERE id=21; END;
            """)
            rejected = await client.get(profile, headers=key)
            self.assertEqual(503, rejected.status_code)
            self.assertFalse(rejected.content)
            self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.assertEqual("Test", self.db.execute("SELECT firstname FROM users WHERE id=21").fetchone()[0])
            self.db.executescript("""
                DROP TRIGGER extra_update;
                UPDATE tokens SET updated_on='2020-01-01 00:00:00';
            """)
            responses = await asyncio.gather(*(client.get(profile, headers=key) for _ in range(5)))
            self.assertEqual([200] * 5, [r.status_code for r in responses])
            self.assertNotEqual("2020-01-01 00:00:00", self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("DELETE FROM tokens;")
            self.assertEqual(401, (await client.get(profile, headers=key)).status_code)

    async def test_account_wal_without_checkpoint_control_keeps_reads_available(self):
        oauth, key = self._account_credentials()
        self.db.executescript("PRAGMA journal_mode=WAL; UPDATE tokens SET updated_on=NULL;")
        with patch("python_catalog._keep_wal", None):
            async with self._account_client() as client:
                self.assertEqual(503, (await client.get("/my/account.json", headers=key)).status_code)
                self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
                self.assertEqual(200, (await client.get("/my/account.json", headers=oauth)).status_code)

    @unittest.skipUnless(hasattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE"), "Requires SQLite setconfig")
    async def test_account_writer_preserves_wal_between_requests(self):
        oauth, key = self._account_credentials()
        self.db.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        self.db.executescript("PRAGMA journal_mode=WAL; UPDATE tokens SET updated_on=NULL;")
        self.db.close()
        async with self._account_client() as client:
            for headers in (key, oauth, key):
                self.assertEqual(200, (await client.get("/my/account.json", headers=headers)).status_code)
            self.assertEqual(200, (await client.get("/users/21.json")).status_code)

    async def test_account_policy_and_request_boundaries(self):
        oauth, key = self._account_credentials()
        profile = "/users/current.json"
        self.assertEqual(403, (await self.client.get(profile, headers=oauth)).status_code)
        async with self._account_client(scheme="http") as client:
            self.assertEqual(403, (await client.get(profile, headers=key)).status_code)
        async with self._account_client() as client:
            for path, headers, expected in [
                ("/my/account.xml", {}, 401), ("/my/account.json?key=unsupported", oauth, 400),
                ("/users/23.json", key, 403), ("/projects.json", oauth, 403), (profile, {**oauth, **key}, 403),
                (profile, {**key, "Cookie": "unsupported"}, 403), (profile, {**key, "X-Redmine-Switch-User": "other"}, 403),
                (profile, list(key.items()) * 2, 403), (profile, {"Authorization": "Basic unsupported"}, 401),
            ]:
                result = await client.get(path, headers=headers)
                self.assertEqual(expected, result.status_code, path)
                self.assertEqual("no-store", result.headers["cache-control"])
                self.assertFalse(result.content)
            self.assertEqual(405, (await client.put("/my/account.json", headers=key)).status_code)
            for sql, status in (
                ("UPDATE users SET admin=1,login='admin',must_change_passwd=1 WHERE id=21;", 403),
                ("UPDATE users SET must_change_passwd=0; INSERT INTO settings VALUES('password_max_age','10');", 403),
                ("UPDATE users SET admin=0; UPDATE tokens SET action='feeds';", 401),
                ("UPDATE tokens SET action='api'; UPDATE settings SET value='0' WHERE name='rest_api_enabled';", 403),
                ("UPDATE settings SET value='1' WHERE name='rest_api_enabled'; INSERT INTO settings VALUES('plugin_x','1');", 503),
            ):
                self.db.executescript(sql)
                self.assertEqual(status, (await client.get(profile, headers=key)).status_code)
                self.assertIsNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
        with self.assertRaises(ValueError):
            self._account_client("unsupported")

    async def test_standalone_uvicorn_without_a_ruby_runtime(self):
        files = self._attachment_storage()
        oauth, key = self._account_credentials()
        self._membership_write_schema()
        self._field_schema()
        self.db.executescript("""
            UPDATE custom_fields SET searchable=1;
            DELETE FROM members WHERE user_id=13;
            UPDATE roles SET permissions=permissions || '- :manage_issue_relations\n' WHERE id=5;
        """)
        socket = self.path.parent / "core.sock"
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "uvicorn", "--app-dir", str(Path(__file__).resolve().parents[1] / "tools"),
            "python_core:create_app", "--factory", "--uds", str(socket), "--no-access-log",
            "--no-proxy-headers", "--log-level", "warning", "--ws", "none",
            env={"PATH": "/nonexistent", "REDMINE_PYTHON_CORE_SQLITE_DB": str(self.path),
                 "REDMINE_PYTHON_CORE_PUBLIC_SCHEME": "https", "REDMINE_PYTHON_CORE_ACCOUNT_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_PROJECT_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_ISSUE_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_WATCHER_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_TIME_ENTRY_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_TIME_ENTRY_WRITE_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_QUERY_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_MEMBERSHIP_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_MEMBERSHIP_WRITE_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_ROLE_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_GROUP_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_RELATION_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_CATEGORY_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_CATEGORY_WRITE_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_VERSION_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_VERSION_WRITE_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_RELATION_WRITE_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_WIKI_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_NEWS_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_DOCUMENT_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_FILE_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_ATTACHMENT_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_SEARCH_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_CATALOG_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_USER_INDEX_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_PROFILE_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_CUSTOM_FIELD_MODE": "oauth+api-key",
                 "REDMINE_PYTHON_CORE_FILES": str(files),
                 "REDMINE_PYTHON_CORE_PUBLIC_HOST": "redmine.example"},
        )
        try:
            async with asyncio.timeout(10):
                while not socket.exists():
                    self.assertIsNone(process.returncode)
                    await asyncio.sleep(0.05)
            async with httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=str(socket)), base_url="http://redmine.example"
            ) as client:
                for path in ("/up", "/up.json", *CATALOG, "/projects.json?limit=1",
                             "/projects.xml", "/projects/cookbook.json", "/projects/1.xml",
                             "/projects/cookbook/issue_categories.json", "/issue_categories/1.xml",
                             "/projects/1/wiki/index.xml", "/projects/cookbook/versions.json", "/versions/9.xml",
                             "/issues.json", "/issues/1.xml", "/projects/cookbook/issues.xml?status_id=*",
                             "/issues/1/relations.json", "/relations/3.xml",
                             "/attachments/1.json", "/attachments/2.xml",
                             "/projects/cookbook/memberships.xml", "/memberships/2.json", "/roles/5.xml", "/roles.json",
                             "/users/21.json?include=memberships", "/users/21.xml",
                             "/search.json?q=lunch&issues=1", "/projects/cookbook/search.xml?q=public&issues=1",
                             "/issues/1.xml?include=journals,relations,children,attachments",
                             "/issues/1.json?include=watchers,changesets,allowed_statuses",
                             "/queries.xml", "/queries.json?type=TimeEntryQuery", "/issues.json?query_id=4",
                             "/issues.json?include=attachments,relations"):
                    response = await client.get(path)
                    self.assertEqual(200, response.status_code, path)
                    self.assertTrue(response.content)
                    head = await client.head(path)
                    self.assertEqual(200, head.status_code)
                    self.assertEqual(b"", head.content)
                with self.db:
                    self.db.execute("UPDATE settings SET value='1' WHERE name='login_required'")
                self.assertEqual(401, (await client.get("/trackers.json")).status_code)
                for path in CATALOG:
                    self.assertEqual(200, (await client.get(path, headers=oauth)).status_code, path)
                    self.assertEqual(200, (await client.head(path, headers=key)).status_code, path)
                self.assertEqual(403, (await client.get("/users.json", headers=oauth)).status_code)
                result = await client.get("/users/23.json?include=memberships", headers=oauth)
                self.assertEqual(200, result.status_code)
                self.assertNotIn("api_key", result.json()["user"])
                self.assertEqual(200, (await client.head("/users/23.xml", headers=key)).status_code)
                self.db.executescript("UPDATE tokens SET user_id=23;")
                created = await client.post("/projects/1/memberships.json", headers=key,
                                            json={"membership": {"user_id": 23, "role_ids": [8]}})
                self.assertEqual(201, created.status_code)
                url = f"/memberships/{created.json()['membership']['id']}"
                self.assertEqual("https://redmine.example" + url, created.headers["location"])
                url += ".json"
                self.assertEqual(204, (await client.patch(url, headers=key, json={"membership": {"role_ids": [9]}})).status_code)
                self.assertEqual(9, (await client.get(url, headers=key)).json()["membership"]["roles"][0]["id"])
                self.assertEqual(204, (await client.delete(url, headers=key)).status_code)
                added = await client.post("/issues/1/watchers.json", headers=key, json={"user_id": 23})
                self.assertEqual(204, added.status_code)
                self.assertIn(("Issue", 1, 23), self._watchers())
                self.assertEqual(204, (await client.delete("/issues/1/watchers/23.xml", headers=key)).status_code)
                self.assertNotIn(("Issue", 1, 23), self._watchers())
                self.db.executescript("ALTER TABLE issues ADD COLUMN lock_version INTEGER DEFAULT 0;")
                created = await client.post("/projects/1/issue_categories.json", headers=key,
                                            json={"issue_category": {"name": "Planning"}})
                self.assertEqual(201, created.status_code)
                url = created.headers["location"] + ".json"
                self.assertEqual(204, (await client.put(url, headers=key, data={"issue_category[name]": "Test"})).status_code)
                self.assertEqual("Test", (await client.get(url, headers=key)).json()["issue_category"]["name"])
                self.assertEqual(204, (await client.delete(url, headers=key)).status_code)
                self.assertEqual(404, (await client.get(url, headers=key)).status_code)
                created = await client.post("/projects/1/versions.json", headers=key,
                                            json={"version": {"name": "Planning", "sharing": "system"}})
                self.assertEqual(201, created.status_code)
                version = created.json()["version"]
                self.assertEqual("system", version["sharing"])
                url = f"/versions/{version['id']}.json"
                self.assertEqual(204, (await client.patch(url, headers=key, data={"version[status]": "locked"})).status_code)
                self.assertEqual("locked", (await client.get(url, headers=key)).json()["version"]["status"])
                self.assertEqual(204, (await client.delete(url, headers=key)).status_code)
                self.db.executescript("INSERT INTO settings VALUES('notified_events','--- []\n');")
                created = await client.post("/issues/2/relations.json", headers=key,
                                            json={"relation": {"issue_to_id": 5, "relation_type": "blocked"}})
                self.assertEqual(201, created.status_code)
                url = f"/relations/{created.json()['relation']['id']}.json"
                self.assertEqual("blocks", (await client.get(url, headers=key)).json()["relation"]["relation_type"])
                self.assertEqual(204, (await client.delete(url, headers=key)).status_code)
                self.assertEqual(200, (await client.get("/users.xml?status=*", headers=key)).status_code)
                self.assertEqual(200, (await client.head("/users.json", headers=key)).status_code)
                self.assertEqual(200, (await client.get("/custom_fields.json", headers=key)).status_code)
                self.assertEqual(200, (await client.head("/custom_fields.xml", headers=key)).status_code)
                self.db.executescript("UPDATE tokens SET user_id=21;")
                self.assertEqual(401, (await client.get("/projects.json")).status_code)
                self.assertEqual(200, (await client.get("/users/current.xml", headers=oauth)).status_code)
                self.assertEqual(200, (await client.head("/my/account.json", headers=key)).status_code)
                self.assertEqual(200, (await client.get("/projects/private.xml", headers=key)).status_code)
                self.assertEqual(403, (await client.get("/projects/private.xml", headers=oauth)).status_code)
                self.assertEqual(200, (await client.get("/issues/2.json", headers=oauth)).status_code)
                self.assertEqual(200, (await client.head("/projects/1/issues.xml", headers=key)).status_code)
                for path in ("/relations/3.xml", "/issue_categories/1.json", "/versions/9.xml"):
                    self.assertEqual(200, (await client.get(path, headers=oauth)).status_code, path)
                    self.assertEqual(200, (await client.head(path, headers=key)).status_code, path)
                self._add_account_time_entries()
                self._time_write_schema()
                self.db.executescript("""
                    UPDATE roles SET permissions=permissions || '- :view_time_entries\n' WHERE id=9;
                """)
                created = await client.post("/projects/1/time_entries.json", headers=oauth,
                                            json={"time_entry": {"hours": "1h30"}})
                self.assertEqual(201, created.status_code)
                url = f"/time_entries/{created.json()['time_entry']['id']}.json"
                self.assertEqual(204, (await client.patch(url, headers=key, data={"time_entry[hours]": "2"})).status_code)
                self.assertEqual(2, (await client.get(url, headers=oauth)).json()["time_entry"]["hours"])
                self.assertEqual(204, (await client.delete(url, headers=oauth)).status_code)
                self.assertEqual(200, (await client.get("/time_entries/1.json", headers=oauth)).status_code)
                self.assertEqual(200, (await client.head("/projects/1/time_entries.xml", headers=key)).status_code)
                self.assertEqual(200, (await client.get("/queries.xml?type=TimeEntryQuery", headers=key)).status_code)
                self.assertEqual(200, (await client.get("/groups/22.json?include=users", headers=key)).status_code)
                self.assertEqual(200, (await client.head("/memberships/5.xml", headers=key)).status_code)
                self.assertEqual(200, (await client.get("/roles/9.xml", headers=oauth)).status_code)
                self._add_project_content()
                self.db.executescript("UPDATE oauth_access_tokens SET scopes=scopes || ' search_project';")
                for path in ("/search.json?q=lunch&issues=1", "/projects/1/search.xml?q=info.pdf&attachments=only",
                             "/projects/1/wiki/index.xml", "/projects/1/wiki.json", "/news.json",
                             "/documents/1.xml?include=attachments", "/projects/1/files.json", "/attachments/1.xml"):
                    response = await client.get(path, headers={**oauth, "If-None-Match": "*"})
                    self.assertEqual(200, response.status_code, path)
                    self.assertEqual("private, no-store", response.headers["cache-control"])
                    self.assertNotIn("etag", response.headers)
                    self.assertEqual(200, (await client.head(path, headers=key)).status_code, path)
                self.db.executescript("DELETE FROM tokens; DELETE FROM oauth_access_tokens;")
                self.assertEqual(401, (await client.get("/time_entries.json", headers=oauth)).status_code)
                self.assertEqual(401, (await client.head("/queries.xml", headers=key)).status_code)
                self.assertEqual(401, (await client.get("/issues.json", headers=oauth)).status_code)
                self.assertEqual(401, (await client.head("/projects/2.json", headers=key)).status_code)
                self.assertEqual(401, (await client.get("/users/current.xml", headers=oauth)).status_code)
                self.assertEqual(401, (await client.get("/users/23.json", headers=key)).status_code)
                self.assertEqual(401, (await client.head("/my/account.json", headers=key)).status_code)
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 5)
                except TimeoutError:
                    process.kill()
                    await process.wait()

    async def test_concurrent_reads_use_independent_snapshots(self):
        responses = await asyncio.gather(*(self.client.get("/trackers.json") for _ in range(6)))
        self.assertEqual([200] * 6, [r.status_code for r in responses])
        self.assertEqual(1, len({r.content for r in responses}))

    async def test_project_tree_visibility_pagination_and_formats(self):
        data = (await self.client.get("/projects.json")).json()
        self.assertEqual([1, 6, 3], [p["id"] for p in data["projects"]])
        self.assertEqual(3, data["total_count"])
        self.assertEqual(25, data["limit"])
        self.assertEqual({"name": "Cookbook", "id": 1}, data["projects"][1]["parent"])
        self.assertNotIn("parent", data["projects"][2])
        self.assertEqual("2023-01-01T10:11:12Z", data["projects"][0]["created_on"])
        page = (await self.client.get("/projects.json?limit=1&page=2")).json()
        self.assertEqual(1, page["offset"])
        self.assertEqual([data["projects"][1]], page["projects"])
        page = (await self.client.get("/projects.json?offset=2&page=1&limit=500")).json()
        self.assertEqual(100, page["limit"])
        self.assertEqual([data["projects"][2]], page["projects"])
        response = await self.client.get("/projects.xml?status=1%7C5", headers={"X-Redmine-Nometa": "1"})
        root = ElementTree.fromstring(response.content)
        self.assertEqual({"type": "array"}, root.attrib)
        self.assertEqual(["1", "6", "3", "4"], [p.findtext("id") for p in root])
        self.assertEqual([], (await self.client.get("/projects.json?status=*")).json()["projects"])
        for key, expected in (("private", 401), ("archive", 403), ("closed", 200), ("other", 404)):
            self.assertEqual(expected, (await self.client.get(f"/projects/{key}.json")).status_code)

    async def test_project_permissions_and_custom_values_are_per_project(self):
        url = "/projects/1.json?include=trackers,issue_categories,time_entry_activities,enabled_modules"
        project = (await self.client.get(url)).json()["project"]
        self.assertEqual([{"id": 1, "name": "Bug"}], project["trackers"])
        self.assertEqual([{"id": 1, "name": "Feature"}], project["issue_categories"])
        self.assertEqual([{"id": 2, "name": "Project override"}], project["time_entry_activities"])
        self.assertNotIn("custom_fields", project)
        with self.db:
            self.db.execute("INSERT INTO members VALUES(1,13,1)")
            self.db.execute("INSERT INTO member_roles VALUES(1,8)")
        changed = (await self.client.get(url)).json()["project"]
        for key in ("trackers", "issue_categories", "time_entry_activities"):
            self.assertNotIn(key, changed)
        self.assertEqual(project["enabled_modules"], changed["enabled_modules"])
        self.assertEqual("For group only", changed["custom_fields"][0]["value"])
        self.assertNotIn("custom_fields", (await self.client.get("/projects/3.json")).json()["project"])

    async def test_default_version_respects_project_visibility_and_sharing(self):
        with self.db:
            self.db.execute("UPDATE projects SET default_version_id=9 WHERE id=6")
        url = "/projects/nested.json"
        for owner, sharing, status in (
            (6, "none", 200), (1, "none", 503), (1, "descendants", 200), (1, "tree", 200),
            (1, "hierarchy", 200), (4, "tree", 503), (4, "system", 200),
            (2, "system", 503), (5, "system", 503),
        ):
            with self.subTest(owner=owner, sharing=sharing):
                with self.db:
                    self.db.execute("UPDATE versions SET project_id=?, sharing=? WHERE id=9", (owner, sharing))
                result = await self.client.get(url)
                self.assertEqual(status, result.status_code)
                if status == 200:
                    self.assertEqual({"id": 9, "name": "Next"}, result.json()["project"]["default_version"])
                else:
                    self.assertEqual(b"", result.content)
                    self.assertNotIn("etag", result.headers)

    async def test_issue_scope_filters_and_pagination(self):
        initial = (await self.client.get("/issues.json")).json()
        self.assertEqual([1], [i["id"] for i in initial["issues"]])
        self.assertEqual(1, initial["total_count"])
        with self.db:
            self.db.execute("INSERT INTO enabled_modules VALUES(5,6,'issue_tracking')")
            self.db.execute("INSERT INTO settings VALUES('issue_done_ratio','issue_status')")
        path = "/projects/cookbook/issues.json?status_id=*"
        data = (await self.client.get(path + "&limit=1&page=2")).json()
        self.assertEqual((3, 1, 1), (data["total_count"], data["offset"], data["limit"]))
        self.assertEqual(4, data["issues"][0]["id"])
        data = (await self.client.get(path + "&subproject_id=!*&sort=id:asc")).json()
        self.assertEqual([1, 5], [i["id"] for i in data["issues"]])
        self.assertEqual(100, data["issues"][1]["done_ratio"])
        self.assertEqual("QA & Ops", data["issues"][1]["assigned_to"]["name"])
        xml = await self.client.get("/issues.xml?status_id=closed&tracker_id=2&nometa=1")
        root = ElementTree.fromstring(xml.content)
        self.assertEqual({"type": "array"}, root.attrib)
        self.assertEqual("true", root.find("issue/status").get("is_closed"))
        with self.db:
            self.db.execute("INSERT INTO settings VALUES('display_subprojects_issues','0')")
        self.assertEqual(2, (await self.client.get(path)).json()["total_count"])
        for url, status in [
            ("/issues/2.json", 401), ("/issues/3.xml", 401), ("/issues/999.xml", 404),
            ("/issues.json?query_id=2", 404), ("/issues.json?sort=user", 400),
            ("/issues.xml?include=journals", 400), ("/issues.json?tracker_id=1&tracker_id=2", 400),
            ("/issues/1.json?include=unknown", 400), ("/issues.json?include=children", 400),
            ("/projects/1/issues.json?project_id=6", 400), ("/issues.json?status_id=other", 400),
        ]:
            self.assertEqual(status, (await self.client.get(url)).status_code, url)

    async def test_localized_names_are_request_scoped_and_revalidated(self):
        self.db.executescript(ISSUE_INCLUDES + """
            UPDATE issues SET author_id=6 WHERE id=1;
            UPDATE journals SET user_id=6,updated_by_id=6 WHERE id=1;
            UPDATE attachments SET author_id=6 WHERE id=1;
            INSERT INTO settings VALUES('default_language','fr'),('force_default_language_for_anonymous','0');
        """)
        path = "/issues/1.json?include=journals,attachments"
        variants = {"ja-JP": "匿名ユーザー", "zh-tw": "匿名用戶", "xx,ja;q=0.4": "Anonyme",
                    "fr;q=0.1, en-GB;q=0.7": "Anonymous", "de,ja": "Anonym"}
        responses = await asyncio.gather(*(self.client.get(path, headers={"Accept-Language": lang})
                                           for lang in variants))
        for result, name in zip(responses, variants.values()):
            self.assertEqual("Accept-Language", result.headers["vary"])
            issue = result.json()["issue"]
            for person in (issue["author"], issue["journals"][0]["user"], issue["journals"][0]["updated_by"],
                           issue["attachments"][1]["author"]):
                self.assertEqual({"id": 6, "name": name}, person)
        headers = {"Accept-Language": "ja", "If-None-Match": responses[0].headers["etag"]}
        cached = await self.client.get(path, headers=headers)
        self.assertEqual(304, cached.status_code)
        self.assertEqual("Accept-Language", cached.headers["vary"])
        with self.db:
            self.db.execute("UPDATE settings SET value='1' WHERE name='force_default_language_for_anonymous'")
        changed = await self.client.get(path, headers=headers)
        self.assertEqual(200, changed.status_code)
        self.assertEqual("Anonyme", changed.json()["issue"]["author"]["name"])

    async def test_bundled_anonymous_names_are_available(self):
        from python_core_locale import LOCALES, anonymous_name, label, principal_label
        self.assertIn("en", LOCALES)
        for language in LOCALES:
            self.assertTrue(anonymous_name({"default_language": language}, b""), language)
            for key in ("label_document", "label_wiki", "label_project", "label_revision"):
                self.assertTrue(label(language, key), language)
            for kind in ("GroupAnonymous", "GroupNonMember"):
                self.assertTrue(principal_label({"default_language": language}, b"", kind), language)

    def _search_credentials(self):
        oauth, key = self._account_credentials()
        self.db.executescript(SEARCH + """
            UPDATE settings SET value='1' WHERE name='login_required';
            UPDATE users SET language='ja' WHERE id=21;
            UPDATE member_roles SET role_id=9 WHERE member_id=5;
            UPDATE member_roles SET role_id=8 WHERE member_id=6;
            UPDATE roles SET permissions=permissions || '- :view_wiki_pages\n- :view_news\n- :view_documents\n- :view_changesets\n- :view_messages\n' WHERE id=9;
            INSERT INTO user_preferences VALUES(21,1,'---\n:bookmarked_project_ids: "2,5,6"\n');
            UPDATE issues SET author_id=23 WHERE id IN (2,3,5);
            UPDATE issues SET description='needle' WHERE id=4;
            UPDATE roles SET permissions='---\n- :view_issues\n' WHERE builtin=1;
        """)
        return oauth, key

    async def test_authenticated_search_permissions_and_type_selection(self):
        oauth, key = self._search_credentials()
        path = "/search.json?q=needle"
        async with self._account_client(issue_mode="oauth+api-key", project_mode="oauth+api-key") as client:
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
        async with self._account_client("off", search_mode="oauth") as client:
            self.assertEqual(403, (await client.get(path, headers=key)).status_code)
            self.assertEqual(403, (await client.get("/search.json", headers=oauth)).status_code)
            self.assertEqual(403, (await client.get(path, headers=oauth)).status_code)
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='search_project';")
            self.assertEqual(0, (await client.get(path, headers=oauth)).json()["total_count"])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='search_project view_issues';")
            response = await client.get(path + "&limit=2", headers={**oauth, "If-None-Match": "*"})
            self.assertEqual("private, no-store", response.headers["cache-control"])
            self.assertNotIn("etag", response.headers)
            self.assertEqual(4, response.json()["total_count"])
            self.assertEqual([5, 4], [r["id"] for r in response.json()["results"]])
            page = await client.get(path + "&limit=2&page=2", headers=oauth)
            self.assertEqual([3, 1], [r["id"] for r in page.json()["results"]])
            self.assertEqual(0, (await client.get(path + "&news=1", headers=oauth)).json()["total_count"])
            local = await client.get("/projects/1" + path + "&news=1", headers=oauth)
            self.assertEqual(2, local.json()["total_count"])
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='search_project view_project';")
            project = (await client.get(path, headers={**oauth, "Accept-Language": "en"})).json()
            self.assertEqual(["プロジェクト: Cookbook"], [r["title"] for r in project["results"]])
            self.db.executescript("UPDATE oauth_access_tokens SET revoked_at=datetime('now');")
            self.assertEqual(401, (await client.head(path, headers=oauth)).status_code)

    async def test_authenticated_search_project_scopes_and_bookmarks(self):
        _, key = self._search_credentials()
        path = "/search.json?q=needle&issues=1"
        async with self._account_client("off", search_mode="oauth+api-key") as client:
            async def ids(scope, prefix=""):
                response = await client.get(prefix + path + "&scope=" + scope, headers=key)
                self.assertEqual(200, response.status_code, scope)
                return [r["id"] for r in response.json()["results"]]

            self.assertEqual([5, 3, 1], await ids("my_projects"))
            self.assertEqual([5, 4, 1], await ids("subprojects", "/projects/cookbook"))
            self.assertEqual([4, 3], await ids("bookmarks", "/projects/1"))
            self.assertIsNotNone(self.db.execute("SELECT updated_on FROM tokens").fetchone()[0])
            self.db.executescript("DELETE FROM member_roles WHERE member_id=5;")
            self.assertEqual([4], await ids("bookmarks"))
            self.assertEqual(403, (await client.get("/projects/private" + path + "&scope=all", headers=key)).status_code)
            for value, expected in (("'1'", [5, 1]), ("1,6", [5, 4, 1]), ("''", [])):
                with self.db:
                    self.db.execute("UPDATE user_preferences SET others=?", ("---\n:bookmarked_project_ids: " + value,))
                self.assertEqual(expected, await ids("bookmarks"))
            self.db.executescript("UPDATE user_preferences SET others='---\n:bookmarked_project_ids: [1,2]';")
            self.assertEqual(503, (await client.get(path + "&scope=bookmarks", headers=key)).status_code)
            self.assertEqual([5, 4, 1], await ids("all"))
            self.db.executescript("DELETE FROM tokens;")
            self.assertEqual(401, (await client.get(path, headers=key)).status_code)

    async def test_authenticated_search_issue_privacy_notes_fields_and_attachments(self):
        oauth, key = self._search_credentials()
        self.db.executescript("""
            UPDATE oauth_access_tokens SET scopes='search_project view_issues';
            UPDATE roles SET permissions=permissions || '- :view_private_notes\n',issues_visibility='own' WHERE id=9;
            UPDATE roles SET permissions='---\n- :view_issues\n', issues_visibility='all',
              settings='---\npermissions_all_trackers:\n  view_issues: ''0''\npermissions_tracker_ids:\n  view_issues:\n  - 2\n'
              WHERE id=8;
            INSERT INTO custom_values VALUES(93,'Issue',1,51,'Restricted');
            INSERT INTO custom_fields_roles VALUES(51,9);
            UPDATE attachments SET container_id=2 WHERE id=2;
        """)
        async with self._account_client("off", search_mode="oauth+api-key") as client:
            async def ids(term, headers):
                result = await client.get("/search.json?issues=1&q=" + term, headers=headers)
                self.assertEqual(200, result.status_code, term)
                return [r["id"] for r in result.json()["results"]]

            self.assertEqual([5, 4, 1], await ids("needle", oauth))
            self.db.executescript("UPDATE roles SET permissions='--- []' WHERE builtin=1;")
            self.assertEqual([5, 1], await ids("needle", oauth))
            self.assertEqual([], await ids("Private+note", oauth))
            self.assertEqual([1], await ids("Private+note", key))
            self.assertEqual([1], await ids("Restricted", oauth))
            self.assertEqual([], await ids("info.pdf&attachments=only", key))
            self.db.executescript("""
                DELETE FROM custom_fields_roles WHERE custom_field_id=51;
                INSERT INTO groups_users VALUES(22,21);
                UPDATE issues SET assigned_to_id=22 WHERE id=2;
            """)
            self.assertEqual([2], await ids("info.pdf&attachments=only", key))
            self.assertEqual([], await ids("Restricted", key))
            self.db.executescript("UPDATE users SET admin=1 WHERE id=21;")
            self.assertEqual([1], await ids("Restricted", key))
            self.assertEqual([], await ids("Restricted", oauth))
            self.db.executescript("UPDATE oauth_access_tokens SET scopes='admin';")
            self.assertEqual([5, 4, 3, 2, 1], await ids("needle", oauth))

    async def test_search_all_types_order_pagination_and_urls(self):
        self.db.executescript(SEARCH)
        path = "/search.json?q=needle"
        response = await self.client.get(path)
        self.assertEqual(200, response.status_code)
        self.assertEqual("Accept-Language", response.headers["vary"])
        data = response.json()
        self.assertEqual(8, data["total_count"])
        events = data["results"]
        self.assertEqual(["changeset", "reply", "document", "news", "issue-closed", "issue", "wiki-page", "project"],
                         [event["type"] for event in events])
        self.assertEqual("Revision abcdef12 (main): First line", events[0]["title"])
        self.assertEqual("needle", events[0]["description"])
        self.assertEqual("https://redmine.example/projects/cookbook/repository/main/revisions/abcdef1234",
                         events[0]["url"])
        self.assertTrue(events[1]["url"].endswith("/boards/1/topics/1?r=2#message-2"))
        self.assertTrue(events[6]["url"].endswith("/wiki/Start%20&%20%22help%22"))
        page = (await self.client.get(path + "&limit=3&page=2")).json()
        self.assertEqual(events[3:6], page["results"])
        self.assertEqual(8, page["total_count"])
        short = await self.client.get(path + "&limit=2&offset=99", headers={"X-Redmine-Nometa": "1"})
        self.assertEqual({"results": []}, short.json())
        headers = {"If-None-Match": response.headers["etag"]}
        self.assertEqual(304, (await self.client.get(path, headers=headers)).status_code)
        translated = await self.client.get(path, headers={**headers, "Accept-Language": "ja"})
        self.assertEqual("プロジェクト: Cookbook", translated.json()["results"][-1]["title"])
        self.db.executescript("UPDATE projects SET is_public=0 WHERE id=1;")
        self.assertEqual([], (await self.client.get(path, headers=headers)).json()["results"])

    async def test_search_scopes_associations_and_literal_terms(self):
        self.db.executescript(SEARCH + """
            UPDATE issues SET subject='P_100% 工' WHERE id=1;
            UPDATE issues SET subject='P11000' WHERE id=5;
            UPDATE issues SET subject='Subtree' WHERE id=4;
            INSERT INTO custom_values VALUES(93,'Issue',1,51,'Restricted');
        """)

        async def ids(query, prefix=""):
            result = await self.client.get(prefix + "/search.json?q=" + query)
            self.assertEqual(200, result.status_code, query)
            return [event["id"] for event in result.json()["results"]]

        self.assertEqual([1], await ids("P_100%25"))
        self.assertEqual([1], await ids("%E5%B7%A5"))
        self.assertEqual([1], await ids("needle&issues=1&open_issues=1"))
        self.assertEqual([], await ids("needle&titles_only=1&news=1"))
        self.assertEqual([], await ids("Restricted"))
        self.assertEqual([], await ids("Private+note&issues=1"))
        self.assertEqual([1], await ids("Planning&documents=1"))
        self.assertEqual([], await ids("Planning+Design&documents=1"))
        self.assertEqual([1], await ids("Planning+Design&all_words=&documents=1"))
        self.assertEqual([1], await ids("info.pdf&attachments=only"))
        self.assertEqual([], await ids("info.pdf&attachments=1&titles_only=1"))
        self.assertEqual([], await ids("Subtree", "/projects/1"))
        self.assertEqual([4], await ids("Subtree&scope=subprojects", "/projects/cookbook"))
        self.assertEqual([], await ids("needle&scope=bookmarks"))
        self.assertEqual([], await ids("needle&scope=my_projects"))
        self.db.executescript("UPDATE custom_fields SET visible=1 WHERE id=51;")
        self.assertEqual([1], await ids("Restricted"))
        self.db.executescript("DELETE FROM custom_fields_trackers WHERE custom_field_id=51;")
        self.assertEqual([], await ids("Restricted"))

    async def test_search_visibility_and_input_errors(self):
        self.db.executescript(SEARCH)
        self.assertIsNone((await self.client.get("/search.json?q=x")).json()["total_count"])
        params = "/search.xml?q=needle&issues=1"
        with self.db:
            self.db.execute("UPDATE roles SET settings=? WHERE id=5", (
                "---\npermissions_all_trackers:\n  view_issues: '0'\npermissions_tracker_ids:\n  view_issues:\n  - '2'\n",
            ))
        xml = ElementTree.fromstring((await self.client.get(params)).content)
        self.assertEqual(["5"], [node.text for node in xml.findall("result/id")])
        self.db.executescript("DELETE FROM enabled_modules WHERE name='issue_tracking';")
        self.assertEqual("0", ElementTree.fromstring((await self.client.get(params)).content).get("total_count"))
        for path, status in [
            ("/projects/private/search.json?q=needle&scope=all", 401), ("/projects/archive/search.xml", 403),
            ("/projects/99/search.json", 404), ("/search.json?q=abc&q=def", 400),
            ("/search.xml?id=private&scope=all", 401), ("/search.json?id=bad%20key", 400),
            ("/search.json?q=abc&unknown=1", 400), ("/search.xml?q=%00", 400),
        ]:
            self.assertEqual(status, (await self.client.get(path)).status_code, path)

    async def test_user_profiles_and_public_memberships(self):
        self.db.executescript(MEMBERSHIPS + USER_PROFILES)
        profile = (await self.client.get("/users/21.json?include=groups,auth_source")).json()["user"]
        self.assertEqual({
            "id": 21, "login": "test", "firstname": "Test", "lastname": "User",
            "created_on": "2020-01-02T03:04:05Z", "updated_on": None, "last_login_on": None,
            "passwd_changed_on": None,
            "custom_fields": [{"id": 41, "name": "Skills", "multiple": True, "value": ["A", "B"]}],
        }, profile)
        path = "/users/21.{}?include=memberships"
        memberships = (await self.client.get(path.format("json"))).json()["user"]["memberships"]
        self.assertEqual([1, 6], [m["id"] for m in memberships])
        self.assertEqual({"id": 4, "name": "Closed"}, memberships[1]["project"])
        self.assertEqual([9, 8, 8], [r["id"] for r in memberships[0]["roles"]])
        xml = ElementTree.fromstring((await self.client.get(path.format("xml"))).content)
        roles = xml.findall("memberships/membership/roles/role")
        self.assertEqual([None, "true", "true"], [r.get("inherited") for r in roles])
        self.assertEqual(0, self.db.execute("SELECT count(*) FROM user_preferences").fetchone()[0])

    async def test_profile_policy_changes_precede_etag_revalidation(self):
        self.db.executescript(MEMBERSHIPS + USER_PROFILES)
        path = "/users/23.json"
        original = await self.client.get(path)
        self.assertNotIn("admin", original.json()["user"])
        headers = {"If-None-Match": original.headers["etag"]}
        self.assertEqual(304, (await self.client.get(path, headers=headers)).status_code)
        self.db.executescript("UPDATE roles SET users_visibility='members_of_visible_projects' WHERE builtin=2;")
        self.assertEqual(200, (await self.client.get("/users/21.json")).status_code)
        self.db.executescript("UPDATE users SET status=3 WHERE id=21;")
        for target, status in [
            (path, 404), ("/users/21.xml", 404), ("/users/22.json", 404), ("/users/6.json", 404),
            ("/users/999.json", 404), ("/users.json", 401), ("/users/current.xml", 401),
            ("/users/21.json?include=unknown", 400), ("/users/9223372036854775808.xml", 404),
        ]:
            denied = await self.client.get(target, headers=headers)
            self.assertEqual(status, denied.status_code, target)
            self.assertNotIn("etag", denied.headers)

    async def test_profile_default_address_preferences_and_avatars(self):
        self.db.executescript(MEMBERSHIPS + USER_PROFILES + """
            INSERT INTO settings VALUES('default_users_hide_mail','0'),('gravatar_enabled','1'),
                ('gravatar_default','a + b');
        """)
        path = "/users/21.json"
        avatar = "https://avatars.example.test/path"
        app = PythonCore(self.path, "redmine.example", avatar_server=avatar)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://redmine.example") as client:
            public = await client.get(path)
            self.assertEqual("Test@example.test", public.json()["user"]["mail"])
            self.db.executescript("INSERT INTO user_preferences VALUES(21,1);")
            hidden = await client.get(path, headers={"If-None-Match": public.headers["etag"]})
            digest = hashlib.sha256(b"Test@example.test").hexdigest()
            self.assertEqual(f"{avatar}/avatar/{digest}?default=a+%2B+b", hidden.json()["user"]["avatar_url"])
            self.assertNotIn("mail", hidden.json()["user"])
            self.db.executescript("UPDATE email_addresses SET is_default=1;")
            self.assertEqual(503, (await client.get(path)).status_code)
        for invalid in ("file:///tmp", "https://", "https://host:99999", "https://user@host", "https://host?x"):
            with self.assertRaises(ValueError):
                PythonCore(self.path, "redmine.example", avatar_server=invalid)

    async def test_membership_pages_and_inherited_grants(self):
        self.db.executescript(MEMBERSHIPS)
        url = "/projects/cookbook/memberships"
        listing = (await self.client.get(url + ".json?limit=2")).json()
        self.assertEqual((4, 0, 2), (listing["total_count"], listing["offset"], listing["limit"]))
        locked, group = listing["memberships"]
        self.assertEqual({"id": 21, "name": "Test User"}, locked["user"])
        self.assertEqual({"id": 22, "name": "QA & Ops"}, group["group"])
        self.assertEqual([9, 8, 8], [role["id"] for role in locked["roles"]])
        self.assertNotIn("inherited", locked["roles"][0])
        self.assertTrue(locked["roles"][1]["inherited"])
        self.assertEqual(locked, (await self.client.get("/memberships/1.json")).json()["membership"])
        xml = ElementTree.fromstring((await self.client.get("/memberships/1.xml")).content)
        self.assertEqual({"id": "8", "name": "Reviewer & editor", "inherited": "true"},
                         xml.findall("roles/role")[1].attrib)
        page = (await self.client.get(url + ".json?limit=2&page=2&nometa=1", headers={"Accept-Language": "ja"})).json()
        self.assertEqual({"memberships"}, page.keys())
        self.assertEqual("匿名ユーザー", page["memberships"][0]["group_anonymous"]["name"])
        self.assertEqual("非メンバー", page["memberships"][1]["group_non_member"]["name"])
        empty = await self.client.get(url + ".xml?offset=20", headers={"X-Redmine-Nometa": "1"})
        self.assertEqual({"type": "array"}, ElementTree.fromstring(empty.content).attrib)
        self.assertEqual([], (await self.client.get("/memberships/6.json")).json()["membership"]["roles"])

    async def test_membership_revalidation_and_project_access(self):
        self.db.executescript(MEMBERSHIPS)
        path = "/memberships/3.json"
        original = await self.client.get(path)
        headers = {"If-None-Match": original.headers["etag"]}
        cached = await self.client.get(path, headers=headers)
        self.assertEqual(304, cached.status_code)
        self.assertEqual("Accept-Language", cached.headers["vary"])
        changed = await self.client.get(path, headers={**headers, "Accept-Language": "ja"})
        self.assertEqual(200, changed.status_code)
        with self.db:
            self.db.execute("UPDATE projects SET is_public=0 WHERE id=1")
        for target, status in [
            (path, 401), ("/projects/cookbook/memberships.xml", 401), ("/memberships/5.json", 401),
            ("/memberships/7.json", 403), ("/projects/archive/memberships.xml", 403),
            ("/memberships/999.xml", 404), ("/projects/999/memberships.json", 404),
            ("/memberships/1.xml?offset=0", 400), ("/projects/1/memberships.xml?limit=1&limit=2", 400),
            ("/memberships/9223372036854775808.xml", 404),
        ]:
            denied = await self.client.get(target, headers=headers)
            self.assertEqual(status, denied.status_code, target)
            self.assertNotIn("etag", denied.headers)
        self.assertEqual(405, (await self.client.put(path)).status_code)

    async def test_role_visibility_permissions_and_limits(self):
        self.db.executescript(MEMBERSHIPS)
        roles = (await self.client.get("/roles.json")).json()["roles"]
        self.assertEqual([9, 8], [r["id"] for r in roles])
        self.assertEqual({"id", "name"}, roles[0].keys())
        self.assertFalse((await self.client.get("/roles/5.json")).json()["role"]["assignable"])
        original = await self.client.get("/roles/5.json")
        self.assertEqual("Accept-Language", original.headers["vary"])
        localized = await self.client.get("/roles/5.json", headers={"Accept-Language": "ja",
                                                                     "If-None-Match": original.headers["etag"]})
        self.assertEqual("匿名ユーザー", localized.json()["role"]["name"])
        xml = ElementTree.fromstring((await self.client.get("/roles/9.xml")).content)
        self.assertEqual(["view_issues", "edit_issues", "view_issues"],
                         [x.text for x in xml.findall("permissions/permission")])
        self.assertEqual([], (await self.client.get("/roles/8.json")).json()["role"]["permissions"])
        self.assertEqual(400, (await self.client.get("/roles.json?limit=1")).status_code)
        self.assertEqual(404, (await self.client.get("/roles/999.xml")).status_code)
        with self.db:
            self.db.execute("UPDATE roles SET permissions=? WHERE id=9", (":view_issues\n" * 257,))
            self.db.execute("DELETE FROM users WHERE id=21")
        self.assertEqual(503, (await self.client.get("/roles/9.json")).status_code)
        self.assertEqual(503, (await self.client.get("/projects/1/memberships.xml")).status_code)

    async def test_saved_query_visibility_before_paging_and_revalidation(self):
        original = await self.client.get("/queries.json")
        self.assertEqual([4, 1], [q["id"] for q in original.json()["queries"]])
        self.assertEqual(2, original.json()["total_count"])
        page = await self.client.get("/queries.xml?limit=1&page=2")
        self.assertIn('<queries total_count="2" offset="1" limit="1"', page.text)
        self.assertIn("Project &amp; public", page.text)
        times = await self.client.get("/queries.json?type=TimeEntryQuery", headers={"X-Redmine-Nometa": "1"})
        self.assertEqual({"queries": [{"id": 6, "name": "Time", "is_public": True, "project_id": 1}]}, times.json())
        with self.db:
            self.db.execute("INSERT INTO members VALUES(1,13,1)")
            self.db.execute("INSERT INTO member_roles VALUES(1,8)")
        changed = await self.client.get("/queries.json", headers={"If-None-Match": original.headers["etag"]})
        self.assertEqual(200, changed.status_code)
        self.assertEqual([4], [q["id"] for q in changed.json()["queries"]])
        self.assertEqual([], (await self.client.get("/queries.json?type=TimeEntryQuery")).json()["queries"])

    async def test_saved_query_execution_respects_scope_and_rejects_unsupported_definitions(self):
        path = "/issues.json?query_id=4"
        response = await self.client.get(path)
        self.assertEqual([5], [r["id"] for r in response.json()["issues"]])
        scoped = await self.client.get("/projects/cookbook/issues.json?query_id=1")
        self.assertEqual([1], [r["id"] for r in scoped.json()["issues"]])
        for rejected, status in [
            ("/issues.json?query_id=1", 404), ("/projects/1/issues.xml?query_id=5", 404),
            ("/issues.xml?query_id=3&project_id=1", 404), ("/issues.json?query_id=6", 404),
            (path + "&tracker_id=1", 400), (path + "&query_id=4", 400),
            ("/queries.json?type=Unknown", 400), ("/queries.xml?limit=1&limit=1", 400),
        ]:
            self.assertEqual(status, (await self.client.get(rejected)).status_code, rejected)
        with self.db:
            self.db.execute("UPDATE queries SET filters=?,sort_criteria=? WHERE id=4",
                            ("--- {}\n", "---\n- - id\n  - asc\n"))
        changed = await self.client.get(path, headers={"If-None-Match": response.headers["etag"]})
        self.assertEqual([1, 5], [r["id"] for r in changed.json()["issues"]])
        for filters, group in [("--- {}\n", "subject"), ("---\ncf_1:\n  :operator: o\n", None),
                               ("---\nstatus_id:\n  :operator: o\n  :values:\n", None),
                               ("---\npriority_id:\n  :operator: =\n", None), ("---\n", None)]:
            with self.db:
                self.db.execute("UPDATE queries SET filters=?,group_by=? WHERE id=4", (filters, group))
            unavailable = await self.client.get(path)
            self.assertEqual(503, unavailable.status_code)
            self.assertEqual(b"", unavailable.content)

    async def test_issue_number_and_hour_ranges(self):
        for expression, ids in [
            ("estimated_hours=2:30", [1]), ("estimated_hours=2h30", [1]),
            ("estimated_hours=150m", [1]), ("estimated_hours=2,5", [1]),
            ("estimated_hours=2.500009", [1]), ("estimated_hours=2.50002", []),
            ("estimated_hours=%3E%3C2.5%7C5", [5, 1]), ("estimated_hours=%3E=5", [5]),
            ("done_ratio=0,25", [5, 1]), ("done_ratio=%3C=0", [5, 1]),
        ]:
            result = await self.client.get("/issues.json?status_id=*&" + expression)
            self.assertEqual(200, result.status_code, expression)
            self.assertEqual(ids, [i["id"] for i in result.json()["issues"]], expression)
        for invalid in ("done_ratio=1.5", "estimated_hours=NaN", "estimated_hours=><1",
                        "created_on=2025-02-29", "start_date=><2025-01-01", "due_date=t-xyz",
                        "due_date=t&query_id=4", "cf_60=5&query_id=4"):
            self.assertEqual(400, (await self.client.get("/issues.json?" + invalid)).status_code, invalid)
        for path in ("/issues/1.xml", "/queries.xml", "/projects.json"):
            self.assertEqual(400, (await self.client.get(path + "?cf_60=Linux")).status_code)

    async def test_custom_number_and_date_ranges_use_field_scope(self):
        self.db.executescript(SAVED_FIELDS + """
            INSERT INTO custom_fields VALUES(70,3,'IssueCustomField','Count',1,0,1,'int',1),
                (71,4,'IssueCustomField','Weight',1,0,1,'float',1),
                (72,5,'IssueCustomField','Target',1,0,1,'date',1);
            INSERT INTO custom_fields_trackers VALUES(70,1),(71,1),(72,1);
            INSERT INTO custom_values VALUES(30,'Issue',1,70,'10'),(31,'Issue',7,70,'2'),
                (32,'Issue',8,70,''),(33,'Issue',1,71,'-2.500001'),(34,'Issue',7,71,'-2.50002'),
                (35,'Issue',8,71,''),(36,'Issue',1,72,'2024-02-29'),(37,'Issue',7,72,'2024-03-01'),
                (38,'Issue',8,72,''),(39,'Issue',5,70,'12');
        """)
        for name, expression, ids in [
            ("cf_70", "2,10", [7, 1]), ("cf_70", ">=10", [1]), ("cf_70", "<=2", [7]),
            ("cf_70", "!*", [8, 4]), ("cf_71", "-2.5", [1]), ("cf_71", "><-3|-2", [7, 1]),
            ("cf_72", "2024-02-29", [1]), ("cf_72", "><2024-02-29|2024-03-01", [7, 1]),
            ("cf_72", "<=2024-02-29", [1]), ("cf_72", "*", [7, 1]), ("cf_60", "Mac OS", [1]),
        ]:
            response = await self.client.get("/issues.json", params={name: expression, "status_id": "*"})
            self.assertEqual(200, response.status_code, expression)
            self.assertEqual(ids, [i["id"] for i in response.json()["issues"]], expression)
        filters = "---\ncf_70:\n  :operator: '><'\n  :values:\n  - '2'\n  - '10'\n"
        with self.db:
            self.db.execute("UPDATE queries SET filters=?,group_by='cf_70' WHERE id=4", (filters,))
        page = await self.client.get("/issues.json?query_id=4")
        self.assertEqual([7, 1], [i["id"] for i in page.json()["issues"]])
        with self.db:
            self.db.execute("UPDATE custom_fields SET visible=0 WHERE id=70")
        self.assertEqual(400, (await self.client.get("/issues.xml?cf_70=2")).status_code)
        self.assertEqual(503, (await self.client.get("/issues.xml?query_id=4")).status_code)

    async def test_text_tokens_quotes_wildcards_and_saved_conditions(self):
        self.db.executescript(SAVED_FIELDS + """
            UPDATE issues SET subject='Print 100%_daily 東京',description='Fresh bread' WHERE id=1;
            UPDATE issues SET subject='Print 100XXdaily',description='' WHERE id=7;
            UPDATE issues SET subject='Daily print',description='bread rolls' WHERE id=8;
            UPDATE custom_fields SET field_format='string' WHERE id=61;
            UPDATE custom_values SET value='Bake apple pie' WHERE id=16;
        """)
        for field, value, ids in [
            ("subject", "~print DAILY", [8, 7, 1]), ("subject", "~100%_", [1]),
            ("subject", "~100_", []), ("subject", "^daily", [8]), ("subject", "$daily", [7]),
            ("subject", '~"Daily print"', [8]), ("subject", "~東　print", [1]),
            ("subject", "*~dinner 東京", [4, 1]), ("subject", "!~daily lunch", []),
            ("description", "!*", [7, 4]), ("description", "~bread", [8, 1]),
            ("description", "!~bread", [7]), ("cf_61", "!~apple", [8, 7, 4]),
            ("subject", "=Daily print", []), ("subject", "!Daily print", []),
            ("cf_61", "=Bake apple pie", [1]), ("cf_61", "!Bake apple pie", [8, 7, 4]),
            ("cf_61", "^bake", [1]), ("cf_61", "$pie", [1]), ("cf_61", "*~apple pear", [1]),
        ]:
            result = await self.client.get("/issues.json", params={field: value})
            self.assertEqual(200, result.status_code, (field, value))
            self.assertEqual(ids, [i["id"] for i in result.json()["issues"]], (field, value))
        filters = "---\nsubject:\n  :operator: '~'\n  :values:\n  - 東 print\n"
        with self.db:
            self.db.execute("UPDATE queries SET filters=? WHERE id=4", (filters,))
        result = await self.client.get("/issues.json?query_id=4")
        self.assertEqual([1], [i["id"] for i in result.json()["issues"]])
        for query in ("subject=~", "notes=~one|two", "description=*&query_id=4", "attachment=info",
                      "attachment=*extra", "attachment=!*extra", "attachment=*|"):
            self.assertEqual(400, (await self.client.get("/issues.json?" + query)).status_code)
        with self.db:
            self.db.execute("UPDATE queries SET filters=? WHERE id=4",
                            ("---\nattachment:\n  :operator: '*'\n  :values:\n  - extra\n",))
        self.assertEqual(503, (await self.client.get("/issues.json?query_id=4")).status_code)

    async def test_note_and_update_filters_use_visible_journals_before_revalidation(self):
        self.db.executescript(ISSUE_INCLUDES + """
            UPDATE journals SET id=9,user_id=23 WHERE id=2;
            INSERT INTO journals VALUES(10,'WikiPage',1,23,'Unrelated','2025-01-01','2025-01-01',NULL,0);
        """)

        async def matches(query):
            result = await self.client.get("/issues.json?status_id=*&" + query)
            self.assertEqual(200, result.status_code, query)
            return [item["id"] for item in result.json()["issues"]]

        path = "/issues.json?notes=~private"
        hidden = await self.client.get(path)
        self.assertEqual(0, hidden.json()["total_count"])
        self.assertEqual([5, 1], await matches("notes=!~private"))
        self.assertEqual([5], await matches("notes=!*"))
        self.assertEqual([], await matches("updated_by=23"))
        self.assertEqual([1], await matches("last_updated_by=21"))
        self.assertEqual([5], await matches("last_updated_by=!21"))
        with self.db:
            self.db.execute("UPDATE roles SET permissions=permissions || '- :view_private_notes' WHERE id=5")
        changed = await self.client.get(path, headers={"If-None-Match": hidden.headers["etag"]})
        self.assertEqual(200, changed.status_code)
        self.assertEqual(1, changed.json()["total_count"])
        self.assertEqual([], await matches("notes=~unrelated"))
        self.assertEqual([1], await matches("updated_by=21|23"))
        self.assertEqual([], await matches("last_updated_by=21"))
        self.assertEqual([1], await matches("last_updated_by=23"))
        self.assertEqual([5], await matches("notes=!~private"))

    async def test_attachment_filters_distinguish_exclusion_from_description_matching(self):
        self.db.executescript(ISSUE_INCLUDES)
        for query, ids in [
            ("attachment=*", [1]), ("attachment=!*", [5]), ("attachment=!~info", [5]),
            ("attachment=$.pdf", [1]), ("attachment=~unrelated", []),
            ("attachment_description=!*", [1]), ("attachment_description=!~absent", [1]),
            ("attachment_description=!~%26", []),
        ]:
            result = await self.client.get("/issues.json?status_id=*&" + query)
            self.assertEqual(ids, [item["id"] for item in result.json()["issues"]], query)

    def test_search_token_limit_and_single_character_fallback(self):
        from python_core_text import tokens
        self.assertEqual(["one", "two words", "四", "five", "six"],
                         tokens('one one a " two words "　四 five six seven'))
        self.assertEqual(["x"], tokens("x"))
        self.assertEqual(["々", "〇", "𠮷", "東京"], tokens("々 〇 𠮷 の 東京"))

    async def test_relative_ranges_cover_leap_day_and_month_boundaries(self):
        from python_core_ranges import _days
        today = date(2024, 3, 1)
        leap = date(2024, 2, 29)
        self.assertEqual((leap, leap), _days("ld", [""], today))
        self.assertEqual((date(2024, 2, 1), leap), _days("lm", [""], today))
        self.assertEqual((leap, today), _days("><t-", ["1"], today))
        self.assertEqual((today, date(2024, 3, 4)), _days("><t+", ["3"], today))
        self.assertEqual((date(2025, 1, 1), date(2025, 1, 31)), _days("nm", [""], date(2024, 12, 31)))

    @unittest.skipUnless(os.name == "posix", "POSIX timezone rules required")
    async def test_timestamp_range_keeps_local_storage_boundaries_across_dst(self):
        script = """
import sys
from datetime import date
sys.path.insert(0, 'tools')
from python_core_ranges import range_condition
args = []
range_condition('date_past', 'i.created_on', '=', ['2024-03-10'], args, date.today())
print(*args, sep='|')
"""
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-S", "-c", script, stdout=asyncio.subprocess.PIPE,
            env={**os.environ, "TZ": "EST5EDT,M3.2.0,M11.1.0"},
        )
        output, _ = await process.communicate()
        self.assertEqual(0, process.returncode)
        self.assertEqual(b"2024-03-09 23:59:59.999999|2024-03-10 23:59:59.999999", output.strip())

    async def test_saved_groups_precede_sort_and_paging(self):
        self.db.executescript(SAVED_FIELDS)
        url = "/issues.json?query_id=4"
        with self.db:
            self.db.execute("UPDATE queries SET filters=?,group_by='tracker' WHERE id=4", ("--- {}\n",))

        async def ids(suffix=""):
            response = await self.client.get(url + suffix)
            self.assertEqual(200, response.status_code)
            return [item["id"] for item in response.json()["issues"]]

        self.assertEqual([8, 7, 4, 1, 5], await ids())
        self.assertEqual([5, 1, 4, 7, 8], await ids("&sort=id:asc,tracker:desc"))
        with self.db:
            self.db.execute("UPDATE queries SET group_by='cf_61' WHERE id=4")
        self.assertEqual([5, 4, 8, 7, 1], await ids())
        self.assertEqual([8, 7], await ids("&page=2&limit=2"))
        self.assertEqual([1, 7, 8, 4, 5], await ids("&sort=id:asc,cf_61:desc"))
        with self.db:
            self.db.execute("DELETE FROM custom_fields_trackers WHERE custom_field_id=61 AND tracker_id=2")
        self.assertEqual([4, 8, 7, 1], await ids())
        self.assertEqual(4, (await self.client.get(url + "&limit=1")).json()["total_count"])
        with self.db:
            self.db.execute("UPDATE queries SET group_by='cf_60' WHERE id=4")
        self.assertEqual(503, (await self.client.get(url)).status_code)

    async def test_custom_filters_apply_per_issue_without_duplicating_counts(self):
        self.db.executescript(SAVED_FIELDS)
        url = "/projects/1/issues.json?query_id=4"

        async def matches(operator, values):
            filters = f"---\ncf_60:\n  :operator: '{operator}'\n  :values:\n" + values
            with self.db:
                self.db.execute("UPDATE queries SET filters=?,group_by='cf_61' WHERE id=4", (filters,))
            response = await self.client.get(url)
            self.assertEqual(200, response.status_code)
            data = response.json()
            self.assertEqual(data["total_count"], len(data["issues"]))
            return [i["id"] for i in data["issues"]]

        self.assertEqual([1], await matches("=", "  - Linux\n  - 'Mac OS'\n"))
        self.assertEqual([5, 4, 8, 7], await matches("!", "  - Linux\n"))
        self.assertEqual([1], await matches("*", "  - ''\n"))
        self.assertEqual([8, 7], await matches("!*", "  - ''\n"))
        with self.db:
            self.db.execute("UPDATE custom_values SET value=? WHERE id=10", ("東京's",))
        self.assertEqual([1], await matches("=", "  - '東京''s'\n"))
        original = await self.client.get(url)
        with self.db:
            self.db.execute("UPDATE custom_fields SET visible=0 WHERE id=60")
            self.db.execute("INSERT INTO custom_fields_roles VALUES(60,5)")
        rejected = await self.client.get(url, headers={"If-None-Match": original.headers["etag"]})
        self.assertEqual(503, rejected.status_code)
        self.assertEqual(b"", rejected.content)
        with self.db:
            self.db.execute("UPDATE custom_fields SET visible=1,is_filter=0 WHERE id=60")
        self.assertEqual(503, (await self.client.get(url)).status_code)

    async def test_saved_fields_reject_unsupported_definitions(self):
        self.db.executescript(SAVED_FIELDS)
        for value in ("[a, b]", "!!str abc", "|", "&value", "'incomplete", '"unterminated'):
            filters = f"---\ncf_60:\n  :operator: '='\n  :values:\n  - {value}\n"
            with self.db:
                self.db.execute("UPDATE queries SET filters=? WHERE id=4", (filters,))
            self.assertEqual(503, (await self.client.get("/issues.xml?query_id=4")).status_code, value)

    async def test_issue_grants_precede_counts_fields_and_conditional_reads(self):
        self.db.executescript("""
            INSERT INTO custom_fields(id,position,type,name,visible,multiple,is_for_all) VALUES
              (30,1,'IssueCustomField','Tracker field',1,0,1),(31,2,'IssueCustomField','Project field',0,0,0),
              (32,3,'IssueCustomField','Hidden field',1,0,0);
            INSERT INTO custom_fields_trackers VALUES(30,1),(31,1),(32,1);
            INSERT INTO custom_fields_projects VALUES(31,1),(32,6);
            INSERT INTO custom_fields_roles VALUES(31,8);
            INSERT INTO custom_values VALUES(8,'Issue',1,31,'Special');
        """)
        old = await self.client.get("/issues/1.json")
        self.assertEqual([30], [f["id"] for f in old.json()["issue"]["custom_fields"]])
        with self.db:
            self.db.execute("INSERT INTO members VALUES(1,13,1)")
            self.db.execute("INSERT INTO member_roles VALUES(1,8)")
        headers = {"If-None-Match": old.headers["etag"]}
        denied = await self.client.get("/issues/1.json", headers=headers)
        self.assertEqual(401, denied.status_code)
        self.assertNotIn("etag", denied.headers)
        with self.db:
            self.db.execute("UPDATE roles SET permissions='--- [:view_issues]', settings=? WHERE id=8",
                            ("---\npermissions_all_trackers:\n  view_issues: '0'\n"
                             "permissions_tracker_ids:\n  view_issues:\n  - 1\n",))
        data = (await self.client.get("/issues.json?status_id=*")).json()
        self.assertEqual(1, data["total_count"])
        self.assertNotIn("spent_hours", data["issues"][0])
        self.assertEqual("Special", data["issues"][0]["custom_fields"][1]["value"])
        self.assertEqual(401, (await self.client.get("/issues/5.json")).status_code)
        with self.db:
            self.db.execute("INSERT INTO roles VALUES(9,0,'--- [:view_issues]',?,'all')",
                            ("---\npermissions_all_trackers:\n  view_issues: '0'\n"
                             "permissions_tracker_ids:\n  view_issues:\n  - '2'\n",))
            self.db.execute("INSERT INTO member_roles VALUES(1,9)")
        allowed = await self.client.get("/issues.json?status_id=*")
        self.assertEqual([5, 1], [i["id"] for i in allowed.json()["issues"]])
        with self.db:
            self.db.execute("UPDATE roles SET settings='unsupported' WHERE id=8")
        self.assertEqual(503, (await self.client.get("/issues.json")).status_code)

    async def test_inconsistent_issue_metadata_never_returns_a_partial_page(self):
        with self.db:
            self.db.execute("UPDATE issue_statuses SET name=NULL WHERE id=2")
        rejected = await self.client.get("/issues.json?status_id=*")
        self.assertEqual(503, rejected.status_code)
        self.assertEqual(b"", rejected.content)
        with self.db:
            self.db.execute("UPDATE issue_statuses SET name='Open' WHERE id=2")
            self.db.execute("UPDATE issues SET lft=NULL WHERE id=1")
        self.assertEqual(503, (await self.client.get("/issues/1.xml")).status_code)

    async def test_changesets_use_the_repository_project_and_live_grants(self):
        self.db.executescript(ISSUE_INCLUDES + """
            UPDATE roles SET permissions=permissions || '- :view_changesets' WHERE id=5;
            INSERT INTO enabled_modules VALUES(5,2,'repository'),(6,3,'repository'),
                (7,4,'repository'),(8,5,'repository');
            INSERT INTO repositories VALUES(1,1),(2,2),(3,3),(4,4),(5,5);
            INSERT INTO changesets VALUES
                (1,1,'1',21,'Disabled','2025-01-01'),(2,2,'2',21,'Private','2025-01-01'),
                (3,3,'abc&def',21,'Public <&>','2025-01-02'),(4,4,'4',NULL,NULL,'2025-01-01'),
                (5,5,'5',21,'Archived','2025-01-01'),(6,3,'6',21,'Last','2025-01-02'),
                (7,3,'7',21,'Unrelated','2025-01-01');
            INSERT INTO changesets_issues VALUES(6,1),(5,1),(4,1),(3,1),(2,1),(1,1),(7,5);
        """)
        url = "/issues/1.json?include=changesets"
        result = await self.client.get(url)
        entries = result.json()["issue"]["changesets"]
        self.assertEqual(["4", "abc&def", "6"], [e["revision"] for e in entries])
        self.assertNotIn("user", entries[0])
        self.assertEqual({"id": 21, "name": "Test User"}, entries[1]["user"])
        self.assertEqual("2025-01-02T00:00:00Z", entries[1]["committed_on"])
        xml = await self.client.get("/issues/1.xml?include=changesets")
        self.assertIn('revision="abc&amp;def"', xml.text)
        self.assertIn("Public &lt;&amp;&gt;", xml.text)
        with self.db:
            self.db.execute("INSERT INTO members VALUES(1,13,3)")
            self.db.execute("INSERT INTO member_roles VALUES(1,8)")
        changed = await self.client.get(url, headers={"If-None-Match": result.headers["etag"]})
        self.assertEqual(200, changed.status_code)
        self.assertEqual(["4"], [e["revision"] for e in changed.json()["issue"]["changesets"]])

    async def test_watchers_require_a_grant_and_preserve_principal_order(self):
        self.db.executescript(ISSUE_INCLUDES)
        url = "/issues/1.json?include=watchers"
        self.assertNotIn("watchers", (await self.client.get(url)).json()["issue"])
        with self.db:
            self.db.execute("UPDATE roles SET permissions=permissions || '- :view_issue_watchers' WHERE id=5")
        watchers = (await self.client.get(url)).json()["issue"]["watchers"]
        self.assertEqual([{"id": 22, "name": "QA & Ops"}, {"id": 21, "name": "Test User"}], watchers)
        empty = await self.client.get("/issues/5.json?include=watchers")
        self.assertEqual([], empty.json()["issue"]["watchers"])
        with self.db:
            self.db.executemany("INSERT INTO watchers VALUES(?,'Issue',1,21)", [(i,) for i in range(4, 259)])
        self.assertEqual(503, (await self.client.get(url)).status_code)
        for name in ("watchers", "changesets", "allowed_statuses"):
            self.assertEqual(400, (await self.client.get("/issues.json?include=" + name)).status_code)

    async def test_status_transitions_respect_roles_tracker_actor_and_current_status(self):
        self.db.executescript(ISSUE_INCLUDES + """
            INSERT INTO workflows VALUES('WorkflowTransition',5,1,2,1,0,1),
                ('WorkflowTransition',5,1,2,1,1,0),('WorkflowTransition',5,2,2,1,0,0),
                ('WorkflowTransition',5,1,1,1,0,0),('WorkflowTransition',8,1,2,1,0,0),
                ('WorkflowPermission',5,1,2,1,0,0);
            UPDATE issues SET assigned_to_id=22 WHERE id=1;
            INSERT INTO groups_users VALUES(22,6);
        """)
        url = "/issues/1.json?include=allowed_statuses"
        self.assertEqual([], (await self.client.get(url)).json()["issue"]["allowed_statuses"])
        with self.db:
            self.db.execute("UPDATE roles SET permissions=permissions || '- :add_issues' WHERE id=5")
        statuses = (await self.client.get(url)).json()["issue"]["allowed_statuses"]
        self.assertEqual([2, 1], [s["id"] for s in statuses])
        self.assertEqual({"id": 1, "name": "Closed", "is_closed": True}, statuses[1])
        with self.db:
            self.db.execute("DELETE FROM groups_users")
        self.assertEqual([], (await self.client.get(url)).json()["issue"]["allowed_statuses"])

    async def test_status_constraints_include_hidden_blockers_descendants_and_ancestors(self):
        self.db.executescript(ISSUE_INCLUDES + """
            UPDATE roles SET permissions=permissions || '- :edit_issues' WHERE id=5;
            INSERT INTO workflows VALUES('WorkflowTransition',5,1,2,1,0,0),('WorkflowTransition',5,1,2,1,0,0);
            INSERT INTO issue_relations VALUES(4,2,1,'blocks',NULL);
        """)

        async def status_ids():
            result = await self.client.get("/issues/1.json?include=allowed_statuses")
            return [s["id"] for s in result.json()["issue"]["allowed_statuses"]]

        self.assertEqual([2], await status_ids())
        with self.db:
            self.db.execute("UPDATE issues SET status_id=1 WHERE id=2")
        self.assertEqual([2, 1], await status_ids())
        with self.db:
            self.db.execute("DELETE FROM issue_relations")
            self.db.execute("UPDATE issues SET rgt=4 WHERE id=1")
            self.db.execute("UPDATE issues SET root_id=1, parent_id=1, lft=2, rgt=3, status_id=2 WHERE id=2")
        self.assertEqual([2], await status_ids())
        with self.db:
            self.db.execute("UPDATE issues SET root_id=2,parent_id=NULL,lft=1,rgt=4,status_id=1 WHERE id=2")
            self.db.execute("UPDATE issues SET root_id=2,parent_id=2,lft=2,rgt=3 WHERE id=1")
        self.assertEqual([1], await status_ids())

    async def test_relation_lists_and_details_share_direction_and_order_with_issues(self):
        self.db.executescript(ISSUE_INCLUDES + """
            UPDATE roles SET permissions=permissions || '- :manage_issue_relations\n' WHERE id=5;
            UPDATE issues SET is_private=0 WHERE id=2;
            INSERT INTO enabled_modules VALUES(5,6,'issue_tracking');
            INSERT INTO issue_relations VALUES(4,4,1,'relates',NULL),(5,1,5,'precedes',-1);
        """)
        url = "/issues/1/relations"
        result = (await self.client.get(url + ".json")).json()
        entries = result["relations"]
        self.assertEqual({"relations"}, set(result))
        self.assertEqual([4, 1, 3, 5], [entry["id"] for entry in entries])
        self.assertEqual({"id": 4, "issue_id": 4, "issue_to_id": 1, "relation_type": "relates", "delay": None},
                         entries[0])
        self.assertEqual(-1, entries[-1]["delay"])
        included = (await self.client.get("/issues/1.json?include=relations")).json()["issue"]
        self.assertEqual(entries, included["relations"])
        self.assertEqual(entries[0], (await self.client.get("/relations/4.json")).json()["relation"])
        xml = ElementTree.fromstring((await self.client.get(url + ".xml")).content)
        self.assertEqual({"type": "array"}, xml.attrib)
        self.assertEqual("4", xml.findtext("relation/issue_id"))
        self.assertEqual("", xml.findtext("relation/delay"))
        self.assertEqual("-1", xml[-1].findtext("delay"))
        self.assertEqual(404, (await self.client.get("/relations/999.json")).status_code)
        self.assertEqual(404, (await self.client.get("/issues/999/relations.xml")).status_code)
        self.assertEqual(404, (await self.client.get("/relations/9223372036854775808.json")).status_code)
        self.assertEqual(400, (await self.client.get(url + ".json?limit=1")).status_code)
        self.assertEqual(405, (await self.client.delete("/relations/3.json")).status_code)
        self.assertEqual(405, (await self.client.post(url + ".xml")).status_code)

    async def test_relation_permissions_and_endpoints_are_rechecked_before_etag(self):
        self.db.executescript(ISSUE_INCLUDES)
        url = "/issues/1/relations.json"
        self.assertEqual(401, (await self.client.get(url)).status_code)
        self.assertEqual(401, (await self.client.get("/relations/1.xml")).status_code)
        self.assertEqual(401, (await self.client.get("/relations/2.xml")).status_code)
        detail = await self.client.get("/relations/3.json")
        self.assertEqual(200, detail.status_code)
        with self.db:
            self.db.execute("UPDATE roles SET permissions=permissions || '- :manage_issue_relations\n' WHERE id=5")
        listing = await self.client.get(url)
        self.assertEqual([detail.json()["relation"]], listing.json()["relations"])
        headers = {"If-None-Match": listing.headers["etag"]}
        self.assertEqual(304, (await self.client.get(url, headers=headers)).status_code)
        with self.db:
            self.db.execute("UPDATE issues SET is_private=1 WHERE id=5")
        self.assertEqual({"relations": []}, (await self.client.get(url, headers=headers)).json())
        denied = await self.client.get("/relations/3.json", headers={"If-None-Match": detail.headers["etag"]})
        self.assertEqual(401, denied.status_code)
        self.assertNotIn("etag", denied.headers)
        with self.db:
            self.db.execute("UPDATE issues SET is_private=0 WHERE id=5")
            self.db.execute("UPDATE projects SET status=5 WHERE id=1")
        self.assertEqual(403, (await self.client.get(url, headers=headers)).status_code)
        self.assertEqual(200, (await self.client.get("/relations/3.json")).status_code)
        with self.db:
            self.db.execute("DELETE FROM enabled_modules WHERE name='issue_tracking'")
        self.assertEqual(401, (await self.client.get(url)).status_code)
        self.assertEqual(401, (await self.client.get("/relations/3.json")).status_code)

    async def test_relation_data_validation_does_not_return_a_partial_list(self):
        self.db.executescript(ISSUE_INCLUDES + """
            UPDATE roles SET permissions=permissions || '- :manage_issue_relations\n' WHERE id=5;
            UPDATE issues SET is_private=0 WHERE id=2;
        """)
        for kind, delay in [("unknown", None), ("precedes", "invalid")]:
            with self.db:
                self.db.execute("UPDATE issue_relations SET relation_type=?, delay=? WHERE id=3", (kind, delay))
            for path in ("/issues/1/relations.json", "/relations/3.xml", "/issues/1.xml?include=relations"):
                response = await self.client.get(path)
                self.assertEqual(503, response.status_code)
                self.assertEqual(b"", response.content)

    async def test_issue_relation_visibility_and_journal_details_follow_live_policy(self):
        self.db.executescript(ISSUE_INCLUDES)
        url = "/issues/1.json?include=journals,relations"
        original = await self.client.get(url)
        issue = original.json()["issue"]
        self.assertEqual([3], [rel["id"] for rel in issue["relations"]])
        self.assertEqual(2, issue["relations"][0]["delay"])
        self.assertEqual([1, 4], [entry["id"] for entry in issue["journals"]])
        self.assertEqual(["status_id"], [d["name"] for d in issue["journals"][0]["details"]])
        self.assertNotIn("Private note", original.text)
        self.assertNotIn("Restricted change", original.text)
        with self.db:
            self.db.execute("UPDATE issues SET is_private=1 WHERE id=5")
        changed = await self.client.get(url, headers={"If-None-Match": original.headers["etag"]})
        self.assertEqual(200, changed.status_code)
        self.assertNotIn("relations", changed.json()["issue"])
        self.assertEqual([1], [j["id"] for j in changed.json()["issue"]["journals"]])
        listed = await self.client.get("/issues.json?include=relations")
        self.assertEqual([], listed.json()["issues"][0]["relations"])
        with self.db:
            self.db.execute("UPDATE roles SET permissions=permissions || '- :view_private_notes' WHERE id=5")
            self.db.execute("INSERT INTO custom_fields_roles VALUES(51,5)")
        updated = (await self.client.get(url)).json()["issue"]["journals"]
        self.assertEqual([2, 1, 3], [j["id"] for j in updated])
        self.assertTrue(updated[0]["private_notes"])
        self.assertEqual("Restricted change", updated[-1]["details"][0]["new_value"])

    async def test_issue_attachments_use_configured_host_and_thumbnail_mode(self):
        self.db.executescript(ISSUE_INCLUDES)
        url = "/issues/1.json?include=attachments"
        pdf, image = (await self.client.get(url)).json()["issue"]["attachments"]
        self.assertNotIn("thumbnail_url", pdf)
        self.assertNotIn("thumbnail_url", image)
        self.assertEqual("https://redmine.example/attachments/download/1/a%20b%23%E6%97%A5.png",
                         image["content_url"])
        self.assertEqual("Test User", image["author"]["name"])
        for mode, expected in (("images", [1]), ("images_and_pdf", [2, 1])):
            app = PythonCore(self.path, "redmine.example", thumbnails=mode)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="https://redmine.example") as client:
                xml = await client.get("/issues/1.xml?include=attachments")
                files = ElementTree.fromstring(xml.content).find("attachments")
                self.assertEqual(expected, [int(f.findtext("id")) for f in files if f.findtext("thumbnail_url")])
        with self.db:
            self.db.execute("UPDATE attachments SET filename='other/name' WHERE id=1")
        self.assertEqual(503, (await self.client.get(url)).status_code)
        self.assertEqual(200, (await self.client.get("/issues/1.json")).status_code)

    async def test_issue_attachments_respect_public_scheme_on_a_local_socket(self):
        self.db.executescript(ISSUE_INCLUDES)
        with patch.dict(os.environ, {"REDMINE_PYTHON_CORE_SQLITE_DB": str(self.path),
                                    "REDMINE_PYTHON_CORE_PUBLIC_HOST": "redmine.example",
                                    "REDMINE_PYTHON_CORE_PUBLIC_SCHEME": "https",
                                    "REDMINE_PYTHON_CORE_THUMBNAILS": "images"}):
            app = create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://redmine.example") as client:
            result = await client.get("/issues/1.json?include=attachments")
        image = result.json()["issue"]["attachments"][1]
        self.assertTrue(image["content_url"].startswith("https://redmine.example/"))
        self.assertEqual("https://redmine.example/attachments/thumbnail/1", image["thumbnail_url"])
        with self.assertRaises(ValueError):
            PythonCore(self.path, "redmine.example", public_scheme="unsupported")

    async def test_issue_journal_rejects_invalid_text_and_recovers(self):
        self.db.executescript(ISSUE_INCLUDES)
        url = "/issues/1.xml?include=journals"
        with self.db:
            self.db.execute("UPDATE journals SET notes=x'0102' WHERE id=1")
        rejected = await self.client.get(url)
        self.assertEqual(503, rejected.status_code)
        self.assertEqual(b"", rejected.content)
        with self.db:
            self.db.execute("UPDATE journals SET notes='Recovered' WHERE id=1")
        self.assertIn("Recovered", (await self.client.get(url)).text)

    async def test_issue_children_stop_at_hidden_ancestors_and_obey_limits(self):
        self.db.executescript("""
            UPDATE issues SET rgt=8 WHERE id=1;
            UPDATE issues SET root_id=1, parent_id=1, lft=2, rgt=5 WHERE id=2;
            UPDATE issues SET root_id=1, parent_id=2, lft=3, rgt=4 WHERE id=5;
            INSERT INTO issues(id,root_id,parent_id,project_id,is_private,lft,rgt) VALUES(6,1,1,1,0,6,7);
        """)
        url = "/issues/1.json?include=children"
        visible = (await self.client.get(url)).json()["issue"]["children"]
        self.assertEqual([6], [child["id"] for child in visible])
        self.assertNotIn("children", visible[0])
        with self.db:
            self.db.execute("UPDATE issues SET is_private=0 WHERE id=2")
        tree = (await self.client.get(url)).json()["issue"]["children"]
        self.assertEqual(5, tree[0]["children"][0]["id"])
        with patch("python_core_issue_includes.MAX_DEPTH", 1):
            rejected = await self.client.get(url)
            self.assertEqual(503, rejected.status_code)
            self.assertEqual(b"", rejected.content)

    async def test_issue_subtree_totals_use_independent_visibility_scopes(self):
        self.db.executescript("""
            UPDATE issues SET rgt=6 WHERE id=1;
            UPDATE issues SET parent_id=1, root_id=1, lft=2, rgt=3 WHERE id=2;
            UPDATE issues SET parent_id=1, root_id=1, lft=4, rgt=5 WHERE id=5;
        """)
        issue = (await self.client.get("/issues/1.json")).json()["issue"]
        self.assertEqual(7.5, issue["total_estimated_hours"])
        self.assertEqual(1.25, issue["spent_hours"])
        self.assertEqual(21.5, issue["total_spent_hours"])
        child = ElementTree.fromstring((await self.client.get("/issues/5.xml")).content)
        self.assertEqual({"id": "1"}, child.find("parent").attrib)
        with self.db:
            self.db.execute("UPDATE roles SET time_entries_visibility='own'")
        issue = (await self.client.get("/issues/1.json")).json()["issue"]
        self.assertEqual(0.0, issue["total_spent_hours"])

    async def test_version_list_uses_destination_sharing_and_owner_field_permissions(self):
        self.db.executescript("""
            INSERT INTO enabled_modules VALUES(5,6,'issue_tracking');
            INSERT INTO custom_fields VALUES(21,1,'VersionCustomField','Public',1,1,0),
                                            (22,2,'VersionCustomField','Restricted',0,0,0);
            INSERT INTO custom_fields_roles VALUES(22,5);
            INSERT INTO custom_values VALUES(8,'Version',9,21,'A&B'),(9,'Version',9,21,'Beta'),
                (10,'Version',10,22,'Private owner field'),(11,'Version',13,22,'Override field');
            INSERT INTO members VALUES(2,13,6);
            INSERT INTO member_roles VALUES(2,8);
        """)
        path = "/projects/cookbook/versions"
        response = await self.client.get(path + ".json")
        data = response.json()
        self.assertEqual(3, data["total_count"])
        self.assertEqual([9, 10, 13], [v["id"] for v in data["versions"]])
        local, shared, child = data["versions"]
        self.assertEqual(["A&B", "Beta"], local["custom_fields"][0]["value"])
        self.assertEqual([21, 22], [f["id"] for f in local["custom_fields"]])
        for other in (shared, child):
            self.assertEqual([21], [f["id"] for f in other["custom_fields"]])
        self.assertNotIn("estimated_hours", local)
        root = ElementTree.fromstring((await self.client.get(path + ".xml?nometa=1")).content)
        self.assertEqual({"type": "array"}, root.attrib)
        self.assertEqual(["version"] * 3, [v.tag for v in root])
        self.assertEqual(401, (await self.client.get("/versions/10.xml")).status_code)
        with self.db:
            self.db.execute("UPDATE versions SET sharing='none' WHERE id=10")
        changed = await self.client.get(path + ".json", headers={"If-None-Match": response.headers["etag"]})
        self.assertEqual([9, 13], [v["id"] for v in changed.json()["versions"]])

    async def test_version_detail_estimates_and_time_permission(self):
        url = "/versions/9.json"
        first = (await self.client.get(url)).json()["version"]
        self.assertEqual(2.5, first["estimated_hours"])
        self.assertEqual(1.5, first["spent_hours"])
        with self.db:
            self.db.execute("INSERT INTO enabled_modules VALUES(5,6,'issue_tracking')")
        self.assertEqual(4.0, (await self.client.get(url)).json()["version"]["estimated_hours"])
        with self.db:
            self.db.execute("INSERT INTO members VALUES(2,13,6)")
            self.db.execute("INSERT INTO member_roles VALUES(2,8)")
        self.assertEqual(first, (await self.client.get(url)).json()["version"])
        with self.db:
            self.db.execute("DELETE FROM enabled_modules WHERE name='time_tracking'")
        restricted = await self.client.get(url)
        self.assertNotIn("estimated_hours", restricted.json()["version"])
        self.assertNotIn("spent_hours", restricted.json()["version"])
        with self.db:
            self.db.execute("UPDATE roles SET permissions='--- [:manage_categories]'")
        denied = await self.client.get(url, headers={"If-None-Match": restricted.headers["etag"]})
        self.assertEqual(401, denied.status_code)
        self.assertNotIn("etag", denied.headers)

    async def test_version_errors_and_size_limits(self):
        for url, code in [
            ("/versions/12.xml", 403), ("/projects/nested/versions.json", 403),
            ("/versions/9999.json", 404), ("/projects/nonexistent/versions.json", 404),
            ("/versions/9.xml?nometa=1", 400), ("/projects/1/versions.json?limit=1", 400),
        ]:
            self.assertEqual(code, (await self.client.get(url)).status_code, url)
        with patch("python_core_versions.MAX_ROWS", 2):
            self.assertEqual(503, (await self.client.get("/projects/1/versions.json")).status_code)
        with self.db:
            self.db.execute("UPDATE versions SET effective_date='2025-02-30' WHERE id=9")
        self.assertEqual(503, (await self.client.get("/versions/9.xml")).status_code)

    async def test_category_assignees_order_and_metadata(self):
        with self.db:
            self.db.execute("INSERT INTO issue_categories VALUES(3,1,'Alpha',22),(4,1,'No owner',NULL)")
        url = "/projects/cookbook/issue_categories"
        data = (await self.client.get(url + ".json")).json()
        self.assertEqual(3, data["total_count"])
        group, user, empty = data["issue_categories"]
        self.assertEqual({"id": 22, "name": "QA & Ops"}, group["assigned_to"])
        self.assertEqual({"id": 21, "name": "Test User"}, user["assigned_to"])
        self.assertNotIn("assigned_to", empty)
        self.assertEqual(user, (await self.client.get("/issue_categories/1.json")).json()["issue_category"])
        xml = ElementTree.fromstring((await self.client.get(url + ".xml?nometa=1")).content)
        self.assertEqual({"type": "array"}, xml.attrib)
        self.assertEqual("QA & Ops", xml[0].find("assigned_to").get("name"))
        response = await self.client.get(url + ".json", headers={"X-Redmine-Nometa": "1"})
        self.assertNotIn("total_count", response.json())
        with self.db:
            self.db.execute("INSERT INTO settings VALUES('user_format','lastname_firstname')")
        detail = (await self.client.get("/issue_categories/1.json")).json()["issue_category"]
        self.assertEqual("User Test", detail["assigned_to"]["name"])
        with self.db:
            self.db.execute("UPDATE users SET type='Unsupported' WHERE id=21")
        self.assertEqual(503, (await self.client.get(url + ".json")).status_code)
        with self.db:
            self.db.execute("UPDATE users SET type='User' WHERE id=21")
        self.assertEqual(200, (await self.client.get(url + ".json")).status_code)

    async def test_wiki_pages_use_stored_revisions_and_page_attachments(self):
        self.db.executescript(ISSUE_INCLUDES + WIKI_CONTENT)
        start = await self.client.get("/projects/cookbook/wiki.json", headers={"Accept-Language": "ja"})
        current = start.json()["wiki_page"]
        self.assertEqual(("abc", 'Start & "help"', "Current", 3, "匿名ユーザー"),
                         (current["title"], current["parent"]["title"], current["text"],
                          current["version"], current["author"]["name"]))
        self.assertNotIn("attachments", current)
        path = "/projects/1/wiki/ABC"
        saved = (await self.client.get(path + "/3.json?include=attachments")).json()["wiki_page"]
        self.assertEqual(("Stored", 21), (saved["text"], saved["author"]["id"]))
        self.assertEqual([3], [entry["id"] for entry in saved["attachments"]])
        older = (await self.client.get(path + ".json?version=2")).json()["wiki_page"]
        self.assertEqual(("Previous", "Saved"), (older["text"], older["comments"]))
        self.assertNotIn("author", older)
        for suffix, status in [("/1.xml", 404), ("/99.json", 404), (".xml?version=abc", 400),
                               (".json?include=comments", 400), (".xml?version=2&version=3", 400)]:
            self.assertEqual(status, (await self.client.get(path + suffix)).status_code)

    async def test_wiki_titles_and_redirect_destinations(self):
        self.db.executescript(ISSUE_INCLUDES + WIKI_CONTENT)
        root = "/projects/1/wiki/"
        path = root + "Old/2.xml?include=attachments"
        response = await self.client.head(path, headers={"If-None-Match": "*"})
        self.assertEqual(302, response.status_code)
        self.assertEqual("no-store", response.headers["cache-control"])
        self.assertEqual("https://redmine.example/projects/cookbook/wiki/abc/2", response.headers["location"])
        for title in ("Moved", "Chain", "Missing", "new", "date_index", "export", "a%2Fbc", "%61bc"):
            self.assertEqual(404, (await self.client.get(root + title + ".xml")).status_code, title)
        with self.db:
            self.db.execute("UPDATE projects SET is_public=1 WHERE id=2")
            self.db.execute("UPDATE wiki_pages SET title='日本_語' WHERE id=3")
            self.db.execute("UPDATE wiki_redirects SET redirects_to='日本 語' WHERE title='Moved'")
            self.db.execute("INSERT INTO enabled_modules VALUES(5,2,'wiki')")
        moved = await self.client.get(root + "Moved.json?version=2")
        self.assertEqual("https://redmine.example/projects/private/wiki/%E6%97%A5%E6%9C%AC_%E8%AA%9E",
                         moved.headers["location"])
        page = (await self.client.get("/projects/2/wiki/日本%20語.json")).json()["wiki_page"]
        self.assertEqual("日本_語", page["title"])
        for identifier in ("1234", ""):
            with self.db:
                self.db.execute("UPDATE projects SET identifier=? WHERE id=2", (identifier,))
            legacy = await self.client.get(root + "Moved.xml")
            self.assertEqual(moved.headers["location"].replace("/private/", "/2/"), legacy.headers["location"])

    async def test_wiki_revision_bounds_and_consistency(self):
        self.db.executescript(ISSUE_INCLUDES + WIKI_CONTENT)
        path = "/projects/1/wiki/abc/2.xml"
        text = "日" * 16384
        compressed = zlib.compress(text.encode())
        for data, status in [(compressed, 200), (compressed[:-1], 503), (compressed + b"x", 503),
                             (zlib.compress((text + "!").encode()), 503), (zlib.compress(b"\xff"), 503),
                             (b"invalid", 503)]:
            with self.db:
                self.db.execute("UPDATE wiki_content_versions SET data=?,compression='gzip' WHERE version=2", (data,))
            result = await self.client.get(path)
            self.assertEqual(status, result.status_code)
            if status == 200:
                self.assertEqual(text, ElementTree.fromstring(result.content).findtext("text"))
        with self.db:
            self.db.execute("UPDATE wiki_pages SET parent_id=3 WHERE id=2")
        self.assertEqual(503, (await self.client.get("/projects/1/wiki.json")).status_code)
        with self.db:
            self.db.execute("UPDATE wiki_pages SET parent_id=1 WHERE id=2")
            self.db.execute("INSERT INTO wiki_content_versions SELECT * FROM wiki_content_versions WHERE version=3")
        self.assertEqual(503, (await self.client.get("/projects/1/wiki.json?version=3")).status_code)
        with self.db:
            self.db.execute("INSERT INTO wiki_pages VALUES(4,1,'ABC',NULL,'2025-03-04')")
        self.assertEqual(503, (await self.client.get("/projects/1/wiki.json")).status_code)

    async def test_wiki_revision_access_is_checked_before_revalidation(self):
        self.db.executescript(ISSUE_INCLUDES + WIKI_CONTENT)
        path = "/projects/1/wiki/abc/2.json"
        response = await self.client.get(path)
        headers = {"If-None-Match": response.headers["etag"]}
        self.assertEqual(304, (await self.client.get(path, headers=headers)).status_code)
        with self.db:
            self.db.execute("UPDATE roles SET permissions=replace(permissions,'view_wiki_edits','none')")
        self.assertEqual(401, (await self.client.get(path, headers=headers)).status_code)
        self.assertEqual(401, (await self.client.get("/projects/1/wiki/Missing/2.json")).status_code)
        self.assertEqual(200, (await self.client.get("/projects/1/wiki.xml")).status_code)
        with self.db:
            self.db.execute("UPDATE roles SET permissions=replace(permissions,'view_wiki_pages','none')")
        self.assertEqual(401, (await self.client.get("/projects/1/wiki.xml")).status_code)
        self.assertEqual(401, (await self.client.get("/projects/1/wiki/Old.xml")).status_code)

    async def test_wiki_index_parent_order_and_consistency(self):
        url = "/projects/1/wiki/index"
        data = (await self.client.get(url + ".json")).json()
        child, parent = data["wiki_pages"]
        self.assertEqual("abc", child["title"])
        self.assertEqual({"title": parent["title"]}, child["parent"])
        self.assertEqual(3, child["version"])
        self.assertEqual("2025-04-01T00:00:00Z", child["updated_on"])
        root = ElementTree.fromstring((await self.client.get(url + ".xml")).content)
        self.assertEqual(parent["title"], root[0].find("parent").get("title"))
        with self.db:
            self.db.execute("UPDATE wiki_pages SET parent_id=3 WHERE id=2")
        invalid = await self.client.get(url + ".json")
        self.assertEqual(503, invalid.status_code)
        self.assertEqual(b"", invalid.content)
        with self.db:
            self.db.execute("UPDATE wiki_pages SET parent_id=1 WHERE id=2")
            self.db.execute("INSERT INTO wiki_contents VALUES(2,4,'2025-05-01')")
        self.assertEqual(503, (await self.client.get(url + ".xml")).status_code)

    async def test_resource_authorization_precedes_conditional_reads(self):
        paths = ["/projects/1/issue_categories.xml", "/issue_categories/1.json", "/projects/1/wiki/index.json"]
        responses = [await self.client.get(path) for path in paths]
        for path, response in zip(paths, responses):
            cached = await self.client.get(path, headers={"If-None-Match": response.headers["etag"]})
            self.assertEqual(304, cached.status_code)
        with self.db:
            self.db.execute("INSERT INTO members VALUES(1,13,1)")
            self.db.execute("INSERT INTO member_roles VALUES(1,8)")
        for path, response in zip(paths, responses):
            denied = await self.client.get(path, headers={"If-None-Match": response.headers["etag"]})
            self.assertEqual(401, denied.status_code)
            self.assertNotIn("etag", denied.headers)
            self.assertEqual(b"", denied.content)
        with self.db:
            self.db.execute("UPDATE roles SET permissions='--- [:manage_categories]' WHERE id=8")
        self.assertEqual(200, (await self.client.get(paths[0])).status_code)
        self.assertEqual(401, (await self.client.get(paths[2])).status_code)
        with self.db:
            self.db.execute("DELETE FROM enabled_modules WHERE project_id=1")
        for path in paths:
            self.assertEqual(403, (await self.client.get(path)).status_code)
        for path, status in [
            ("/projects/3/wiki/index.json", 404), ("/issue_categories/2.xml", 401),
            ("/issue_categories/99.json", 404), ("/projects/1/wiki/index.json?include=attachments", 400),
            ("/projects/1/issue_categories.json?limit=1", 400),
        ]:
            self.assertEqual(status, (await self.client.get(path)).status_code, path)

    async def test_project_changes_precede_revalidation(self):
        original = await self.client.get("/projects/cookbook.json")
        self.assertEqual(original.content, (await self.client.get("/projects/1.json")).content)
        headers = {"If-None-Match": original.headers["etag"]}
        self.assertEqual(304, (await self.client.get("/projects/1.json", headers=headers)).status_code)
        with self.db:
            self.db.execute("UPDATE projects SET is_public=0 WHERE id=1")
        rejected = await self.client.get("/projects/1.json", headers=headers)
        self.assertEqual(401, rejected.status_code)
        self.assertNotIn("etag", rejected.headers)
        self.assertEqual(b"", rejected.content)
        self.assertNotIn("Cookbook", (await self.client.get("/projects.json")).text)

    async def test_unsupported_project_queries_are_not_silently_ignored(self):
        for query in ("query_id=4", "page=a", "limit=2&limit=1", "include=users", "sort=unknown",
                      "include=watchers", "include=allowed_statuses", "sort=name:other", "status=9",
                      "limit=99999999999999999999999"):
            result = await self.client.get("/projects.json?" + query)
            self.assertEqual(400, result.status_code, query)
            self.assertEqual(b"", result.content)

    async def test_encoded_size_limit_never_returns_a_partial_document(self):
        for path in ("/issue_statuses.json", "/issue_statuses.xml"):
            original = await self.client.get(path)
            self.assertEqual(200, original.status_code)
            with patch("python_catalog.MAX_BODY", len(original.content)):
                self.assertEqual(original.content, (await self.client.get(path)).content)
            with patch("python_catalog.MAX_BODY", len(original.content) - 1):
                rejected = await self.client.get(path)
                self.assertEqual(503, rejected.status_code)
                self.assertNotIn("etag", rejected.headers)
                self.assertEqual(b"", rejected.content)
