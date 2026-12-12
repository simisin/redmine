# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the approved anonymous issue snapshot and Rails fallback gates."""

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_issue_detail_route import (  # noqa: E402
    IssueDetailRouteUnavailable, _digest, issue_detail_json,
)


class PythonIssueDetailRouteTest(unittest.TestCase):
    def setUp(self):
        old_timezone = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_timezone():
            if old_timezone is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_timezone
            time.tzset()

        self.addCleanup(restore_timezone)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "issue.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("CREATE TABLE settings (name TEXT, value TEXT)")
            db.execute("INSERT INTO settings VALUES ('rest_api_enabled', '1')")
            db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, firstname TEXT, lastname TEXT)")
            db.execute("INSERT INTO users VALUES (9, 'AnonymousUser', 0, '', 'Anonymous')")
            db.execute("INSERT INTO users VALUES (4, 'User', 1, 'Alice', 'Example')")
            db.execute("CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, permissions TEXT, settings TEXT)")
            db.execute("INSERT INTO roles VALUES (5, 2, '--- :view_issues', NULL)")
            db.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, status INTEGER, is_public INTEGER)")
            db.execute("INSERT INTO projects VALUES (3, 'Sample project', 1, 1)")
            db.execute("CREATE TABLE members (id INTEGER PRIMARY KEY, project_id INTEGER, user_id INTEGER)")
            db.execute("CREATE TABLE enabled_modules (project_id INTEGER, name TEXT)")
            db.execute("INSERT INTO enabled_modules VALUES (3, 'issue_tracking')")
            db.execute("CREATE TABLE custom_fields (type TEXT)")
            db.execute("CREATE TABLE custom_values (customized_type TEXT, customized_id INTEGER)")
            db.execute("CREATE TABLE issue_categories (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT)")
            db.execute("CREATE TABLE trackers (id INTEGER PRIMARY KEY, name TEXT)")
            db.execute("INSERT INTO trackers VALUES (2, 'Bug')")
            db.execute("CREATE TABLE issue_statuses (id INTEGER PRIMARY KEY, name TEXT, is_closed INTEGER)")
            db.execute("INSERT INTO issue_statuses VALUES (1, 'New', 0)")
            db.execute("CREATE TABLE enumerations (id INTEGER PRIMARY KEY, name TEXT, type TEXT)")
            db.execute("INSERT INTO enumerations VALUES (6, 'Normal', 'IssuePriority')")
            db.execute(
                "CREATE TABLE issues (id INTEGER PRIMARY KEY, project_id INTEGER, "
                "tracker_id INTEGER, status_id INTEGER, priority_id INTEGER, author_id INTEGER, "
                "subject TEXT, description TEXT, start_date TEXT, due_date TEXT, done_ratio INTEGER, "
                "is_private INTEGER, estimated_hours REAL, parent_id INTEGER, "
                "assigned_to_id INTEGER, category_id INTEGER, fixed_version_id INTEGER, "
                "root_id INTEGER, lft INTEGER, rgt INTEGER, created_on TEXT, "
                "updated_on TEXT, closed_on TEXT)"
            )
            db.execute(
                "INSERT INTO issues VALUES (7, 3, 2, 1, 6, 4, 'Sea & <tag>', NULL, "
                "'2026-01-02', NULL, 0, 0, NULL, NULL, NULL, NULL, NULL, "
                "7, 1, 2, '2026-01-02 03:04:05.123456', "
                "'2026-01-03 04:05:06', NULL)"
            )

    def digest(self, *, subject="Sea & <tag>", project="Sample project", author="Alice Example",
               category_id=None, category_name=None):
        return _digest([
            "issue-detail-v2", 9, 5, 3, 7,
            "rest_api_enabled=1", "login_required=0", "user_format=firstname_lastname",
            project, 1, True, 2, "--- :view_issues", None, True,
            7, 3, project, 2, "Bug", 1, "New", False,
            6, "Normal", 4, author, "Alice", "Example", category_id, category_name,
            subject, None, "2026-01-02", None, 0, False, None, None,
            "2026-01-02T03:04:05Z", "2026-01-03T04:05:06Z", None,
        ])

    def render(self, digest=None):
        return issue_detail_json(self.database, 7, 3, 9, 5, digest or self.digest())

    def update(self, sql, args=()):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(sql, args)

    def test_typed_digest_distinguishes_bool_integer_null_and_unicode(self):
        self.assertEqual(
            hashlib.sha256(b"N:T:F:I1:S6:\xe6\x97\xa5\xe6\x9c\xac").hexdigest(),
            _digest([None, True, False, 1, "日本"]),
        )

    def test_exact_public_leaf_json_and_no_database_write(self):
        before = self.database.read_bytes()
        body = self.render()
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())
        issue = json.loads(body)["issue"]
        self.assertEqual("Sea & <tag>", issue["subject"])
        self.assertIn(b"Sea \\u0026 \\u003ctag\\u003e", body)
        self.assertEqual("2026-01-02T03:04:05Z", issue["created_on"])
        self.assertIsNone(issue["total_estimated_hours"])
        self.assertEqual(
            ["id", "project", "tracker", "status", "priority", "author", "subject",
             "description", "start_date", "due_date", "done_ratio", "is_private",
             "estimated_hours", "total_estimated_hours", "created_on", "updated_on",
             "closed_on"],
            list(issue),
        )

    def test_project_category_matches_approved_json_and_rejects_drift(self):
        self.update(
            "INSERT INTO issue_categories VALUES (11, 3, '分類 & <tag>')"
        )
        self.update("UPDATE issues SET category_id = 11 WHERE id = 7")
        digest = self.digest(category_id=11, category_name="分類 & <tag>")
        before = self.database.read_bytes()
        body = self.render(digest)
        self.assertEqual(before, self.database.read_bytes())
        self.assertEqual(
            {"id": 11, "name": "分類 & <tag>"},
            json.loads(body)["issue"]["category"],
        )
        self.assertIn(b'"category":{"id":11,"name":', body)
        self.assertIn(b"\\u0026 \\u003ctag\\u003e", body)

        self.update("UPDATE issue_categories SET name = 'Changed' WHERE id = 11")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "approval changed"):
            self.render(digest)
        self.update("UPDATE issue_categories SET name = '分類 & <tag>', project_id = 2 WHERE id = 11")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "category project changed"):
            self.render(digest)
        self.update("UPDATE issue_categories SET project_id = 3, name = X'ff' WHERE id = 11")
        with self.assertRaises(IssueDetailRouteUnavailable):
            self.render(digest)

    def test_stale_issue_or_association_is_rejected(self):
        self.update("UPDATE issues SET subject = 'Changed' WHERE id = 7")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "approval changed"):
            self.render()
        self.update("UPDATE issues SET subject = 'Sea & <tag>' WHERE id = 7")
        self.update("UPDATE projects SET name = 'New project' WHERE id = 3")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "approval changed"):
            self.render()

    def test_policy_and_permission_state_changes_are_rejected(self):
        self.update("UPDATE projects SET is_public = 0 WHERE id = 3")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "project changed"):
            self.render()
        self.update("UPDATE projects SET is_public = 1 WHERE id = 3")
        self.update("UPDATE roles SET permissions = '--- []' WHERE id = 5")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "approval changed"):
            self.render()
        self.update("UPDATE roles SET permissions = '--- :view_issues' WHERE id = 5")
        self.update("INSERT INTO settings VALUES ('login_required', '1')")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "policy changed"):
            self.render()

    def test_author_and_module_changes_are_rejected(self):
        self.update("UPDATE users SET firstname = 'Changed' WHERE id = 4")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "approval changed"):
            self.render()
        self.update("UPDATE users SET firstname = 'Alice' WHERE id = 4")
        self.update("DELETE FROM enabled_modules WHERE project_id = 3")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "module changed"):
            self.render()

    def test_role_settings_and_explicit_format_changes_are_rejected(self):
        self.update("UPDATE roles SET settings = 'changed' WHERE id = 5")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "approval changed"):
            self.render()
        self.update("UPDATE roles SET settings = NULL WHERE id = 5")
        self.update("INSERT INTO settings VALUES ('user_format', 'lastname_firstname')")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "policy changed"):
            self.render()

    def test_deleted_rest_api_setting_reverts_to_disabled_default(self):
        self.update("DELETE FROM settings WHERE name = 'rest_api_enabled'")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "policy changed"):
            self.render()

    def test_anonymous_selector_and_builtin_role_changes_are_rejected(self):
        self.update("UPDATE users SET lastname = 'Other' WHERE id = 9")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "principal changed"):
            self.render()
        self.update("UPDATE users SET lastname = 'Anonymous' WHERE id = 9")
        self.update("INSERT INTO users VALUES (10, 'AnonymousUser', 0, '', 'Anonymous')")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "principal changed"):
            self.render()
        self.update("DELETE FROM users WHERE id = 10")
        self.update("INSERT INTO roles VALUES (11, 2, '--- []', NULL)")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "role changed"):
            self.render()

    def test_new_project_anonymous_role_override_is_rejected(self):
        self.update("INSERT INTO users VALUES (12, 'GroupAnonymous', 1, '', 'Anonymous')")
        self.update("INSERT INTO members VALUES (13, 3, 12)")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "project role changed"):
            self.render()

    def test_children_custom_values_and_non_nil_estimate_are_rejected(self):
        self.update("UPDATE issues SET estimated_hours = 2.5 WHERE id = 7")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "estimate changed"):
            self.render()
        self.update("UPDATE issues SET estimated_hours = NULL WHERE id = 7")
        self.update("INSERT INTO custom_values VALUES ('Issue', 7)")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "custom values changed"):
            self.render()
        self.update("DELETE FROM custom_values")
        self.update("UPDATE issues SET rgt = 4 WHERE id = 7")
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "shape changed"):
            self.render()

    def test_oversized_blob_rejected_before_materialization(self):
        self.update("UPDATE issues SET subject = ? WHERE id = 7", (sqlite3.Binary(b"x" * 262144),))
        with self.assertRaisesRegex(IssueDetailRouteUnavailable, "text shape"):
            self.render()

    def test_malformed_approval_and_symlink_rejected(self):
        with self.assertRaises(IssueDetailRouteUnavailable):
            issue_detail_json(self.database, 0, 3, 9, 5, self.digest())
        with self.assertRaises(IssueDetailRouteUnavailable):
            self.render("bad")
        link = self.database.parent / "alias.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(IssueDetailRouteUnavailable):
            issue_detail_json(link, 7, 3, 9, 5, self.digest())


if __name__ == "__main__":
    unittest.main()
