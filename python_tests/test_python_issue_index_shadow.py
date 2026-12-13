# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the issue index shadow without enabling a serving route."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import python_issue_index_shadow as shadow


class IssueIndexShadowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "redmine.sqlite3"
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        if hasattr(time, "tzset"):
            time.tzset()

        def restore_timezone() -> None:
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            if hasattr(time, "tzset"):
                time.tzset()

        self.addCleanup(restore_timezone)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript(
                "CREATE TABLE settings (name TEXT, value TEXT);"
                "INSERT INTO settings VALUES ('rest_api_enabled', '1');"
                "INSERT INTO settings VALUES ('login_required', '0');"
                "INSERT INTO settings VALUES ('user_format', 'firstname_lastname');"
                "CREATE TABLE custom_fields (type TEXT);"
                "CREATE TABLE custom_values (customized_type TEXT, customized_id INTEGER);"
                "CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, status INTEGER, "
                "is_public INTEGER, parent_id INTEGER);"
                "INSERT INTO projects VALUES (3, 'Sample project', 1, 1, NULL);"
                "CREATE TABLE enabled_modules (project_id INTEGER, name TEXT);"
                "INSERT INTO enabled_modules VALUES (3, 'issue_tracking');"
                "CREATE TABLE trackers (id INTEGER PRIMARY KEY, name TEXT);"
                "INSERT INTO trackers VALUES (2, 'Bug');"
                "CREATE TABLE issue_statuses (id INTEGER PRIMARY KEY, name TEXT, is_closed INTEGER);"
                "INSERT INTO issue_statuses VALUES (1, 'New', 0);"
                "CREATE TABLE enumerations (id INTEGER PRIMARY KEY, type TEXT, name TEXT);"
                "INSERT INTO enumerations VALUES (6, 'IssuePriority', 'Normal');"
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER, "
                "firstname TEXT, lastname TEXT);"
                "INSERT INTO users VALUES (4, 'User', 1, 'Alice', 'Example');"
                "INSERT INTO users VALUES (1, 'AnonymousUser', 0, '', 'Anonymous');"
                "CREATE TABLE roles (id INTEGER PRIMARY KEY, builtin INTEGER, "
                "permissions TEXT, settings TEXT);"
                "INSERT INTO roles VALUES (2, 2, '--- :view_issues', NULL);"
                "CREATE TABLE members (project_id INTEGER, user_id INTEGER);"
                "CREATE TABLE issues (id INTEGER PRIMARY KEY, project_id INTEGER, tracker_id INTEGER, "
                "status_id INTEGER, priority_id INTEGER, author_id INTEGER, root_id INTEGER, "
                "lft INTEGER, rgt INTEGER, done_ratio INTEGER, is_private INTEGER, parent_id INTEGER, "
                "assigned_to_id INTEGER, category_id INTEGER, fixed_version_id INTEGER, "
                "subject TEXT, description TEXT, start_date TEXT, due_date TEXT, "
                "created_on TEXT, updated_on TEXT, closed_on TEXT, estimated_hours REAL);"
                "CREATE TABLE attachments (container_type TEXT, container_id INTEGER);"
                "CREATE TABLE issue_relations (issue_from_id INTEGER, issue_to_id INTEGER);"
                "CREATE TABLE time_entries (issue_id INTEGER);"
            )

    def insert_issue(self, identifier: int, *, subject: str = "Sea & <tag>") -> None:
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "INSERT INTO issues VALUES (?, 3, 2, 1, 6, 4, ?, 1, 2, 0, 0, "
                "NULL, NULL, NULL, NULL, ?, NULL, '2026-01-02', NULL, "
                "'2026-01-02 03:04:05', '2026-01-03 04:05:06', NULL, NULL)",
                (identifier, identifier, subject),
            )

    @staticmethod
    def oracle(ids: list[int], *, subject: str = "Sea & <tag>") -> bytes:
        issues = [
            {
                "id": identifier,
                "project": {"id": 3, "name": "Sample project"},
                "tracker": {"id": 2, "name": "Bug"},
                "status": {"id": 1, "name": "New", "is_closed": False},
                "priority": {"id": 6, "name": "Normal"},
                "author": {"id": 4, "name": "Alice Example"},
                "subject": subject,
                "description": None,
                "start_date": "2026-01-02",
                "due_date": None,
                "done_ratio": 0,
                "is_private": False,
                "estimated_hours": None,
                "total_estimated_hours": None,
                "created_on": "2026-01-02T03:04:05Z",
                "updated_on": "2026-01-03T04:05:06Z",
                "closed_on": None,
            }
            for identifier in ids
        ]
        rendered = json.dumps(
            {"issues": issues, "total_count": len(ids), "offset": 0, "limit": 25},
            ensure_ascii=False, separators=(",", ":"),
        )
        for character, escape in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e")):
            rendered = rendered.replace(character, escape)
        return rendered.encode("utf-8")

    def test_empty_page_matches_without_writing_database(self) -> None:
        oracle = self.oracle([])
        before = self.database.read_bytes()
        self.assertEqual(oracle, shadow.issue_index_shadow_json(self.database, oracle))
        self.assertEqual(before, self.database.read_bytes())

    def test_one_and_twenty_five_simple_issues_match(self) -> None:
        self.insert_issue(1)
        oracle = self.oracle([1])
        self.assertEqual(oracle, shadow.issue_index_shadow_json(self.database, oracle))
        for identifier in range(2, 26):
            self.insert_issue(identifier)
        oracle = self.oracle(list(range(25, 0, -1)))
        self.assertEqual(oracle, shadow.issue_index_shadow_json(self.database, oracle))

    def test_changed_subject_and_related_row_refuse_oracle(self) -> None:
        self.insert_issue(7)
        oracle = self.oracle([7])
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE issues SET subject = 'Changed' WHERE id = 7")
        with self.assertRaisesRegex(shadow.IssueIndexShadowUnavailable, "differs"):
            shadow.issue_index_shadow_json(self.database, oracle)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE issues SET subject = 'Sea & <tag>' WHERE id = 7")
            db.execute("INSERT INTO issue_relations VALUES (7, 8)")
        with self.assertRaisesRegex(shadow.IssueIndexShadowUnavailable, "related"):
            shadow.issue_index_shadow_json(self.database, oracle)

    def test_unsupported_metadata_duplicate_keys_and_invalid_scalar_refuse(self) -> None:
        self.insert_issue(7)
        oracle = self.oracle([7])
        for body in (
            oracle.replace(b'"limit":25', b'"limit":100'),
            oracle.replace(b'"total_count":1', b'"total_count":2'),
            oracle.replace(b'"offset":0', b'"offset":0,"offset":0'),
        ):
            with self.subTest(body=body[:100]):
                with self.assertRaises(shadow.IssueIndexShadowUnavailable):
                    shadow.issue_index_shadow_json(self.database, body)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE issues SET is_private = 1 WHERE id = 7")
        with self.assertRaisesRegex(shadow.IssueIndexShadowUnavailable, "subset"):
            shadow.issue_index_shadow_json(self.database, oracle)

    def test_oversized_json_integer_fails_closed(self) -> None:
        oversized = b"9" * 5000
        body = b'{"issues":[],"total_count":' + oversized + b',"offset":0,"limit":25}'
        with self.assertRaisesRegex(shadow.IssueIndexShadowUnavailable, "integer is too large"):
            shadow.issue_index_shadow_json(self.database, body)

    def test_nineteen_digit_sqlite_id_and_out_of_range_id(self) -> None:
        maximum_length_id = 1_000_000_000_000_000_000
        self.insert_issue(maximum_length_id)
        oracle = self.oracle([maximum_length_id])
        self.assertEqual(oracle, shadow.issue_index_shadow_json(self.database, oracle))
        with self.assertRaises(shadow.IssueIndexShadowUnavailable):
            shadow.issue_index_shadow_json(self.database, self.oracle([2**63]))

    def test_change_during_snapshot_refuses_even_if_oracle_matches_old_data(self) -> None:
        self.insert_issue(7)
        keeper = sqlite3.connect(self.database)
        self.addCleanup(keeper.close)
        self.assertEqual("wal", keeper.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        keeper.execute("INSERT INTO settings VALUES ('shadow_probe', '1')")
        keeper.commit()
        oracle = self.oracle([7])
        original = shadow._issue

        def concurrent_change(db: sqlite3.Connection, identifier: int) -> dict[str, object]:
            with closing(sqlite3.connect(self.database)) as writer, writer:
                writer.execute("UPDATE issues SET subject = 'Changed' WHERE id = 7")
            return original(db, identifier)

        with patch.object(shadow, "_issue", side_effect=concurrent_change):
            with self.assertRaisesRegex(shadow.IssueIndexShadowUnavailable, "changed during read"):
                shadow.issue_index_shadow_json(self.database, oracle)

    def certification_digest(self, ids: list[int]) -> str:
        values: list[object] = [
            "issue-index-v1", 1, 2, "--- :view_issues", None, len(ids), 0, 25,
        ]
        for issue in json.loads(self.oracle(ids))["issues"]:
            values.extend(shadow._issue_values(issue))
        return shadow._digest(values)

    def test_certified_snapshot_checks_exact_selection_and_typed_values(self) -> None:
        self.insert_issue(7)
        digest = self.certification_digest([7])
        before = self.database.read_bytes()
        self.assertEqual(
            self.oracle([7]),
            shadow.issue_index_certified_json(self.database, (7,), 1, 1, 2, digest),
        )
        self.assertEqual(before, self.database.read_bytes())

        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE issues SET subject = 'Changed' WHERE id = 7")
        with self.assertRaisesRegex(shadow.IssueIndexShadowUnavailable, "approval changed"):
            shadow.issue_index_certified_json(self.database, (7,), 1, 1, 2, digest)

        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE issues SET subject = 'Sea & <tag>' WHERE id = 7")
        self.insert_issue(8)
        with self.assertRaisesRegex(shadow.IssueIndexShadowUnavailable, "selection changed"):
            shadow.issue_index_certified_json(self.database, (7,), 1, 1, 2, digest)

    def test_certified_snapshot_rejects_malformed_approval_and_role_change(self) -> None:
        digest = self.certification_digest([])
        for ids, count, anonymous_id, role_id, proof in (
            ((7, 7), 2, 1, 2, digest),
            ((7,), 0, 1, 2, digest),
            ((), 0, 0, 2, digest),
            ((), 0, 1, 2, "bad"),
        ):
            with self.assertRaisesRegex(shadow.IssueIndexShadowUnavailable, "approval is invalid"):
                shadow.issue_index_certified_json(
                    self.database, ids, count, anonymous_id, role_id, proof,
                )
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE roles SET permissions = '--- :changed' WHERE id = 2")
        with self.assertRaisesRegex(shadow.IssueIndexShadowUnavailable, "approval changed"):
            shadow.issue_index_certified_json(self.database, (), 0, 1, 2, digest)

    def test_certified_page_limit_rejects_a_new_twenty_sixth_issue(self) -> None:
        for identifier in range(1, 26):
            self.insert_issue(identifier)
        ids = tuple(range(25, 0, -1))
        digest = self.certification_digest(list(ids))
        self.assertEqual(
            self.oracle(list(ids)),
            shadow.issue_index_certified_json(self.database, ids, 25, 1, 2, digest),
        )
        self.insert_issue(26)
        with self.assertRaisesRegex(shadow.IssueIndexShadowUnavailable, "selection changed"):
            shadow.issue_index_certified_json(self.database, ids, 25, 1, 2, digest)


if __name__ == "__main__":
    unittest.main()
