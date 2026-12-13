# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify bounded Git host connection projection and fail-closed behavior."""

import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_git_host_connections_index_shadow import (
    GitHostConnectionsIndexShadowUnavailable,
    git_host_connections_index_certified_json,
    git_host_connections_index_shadow_json,
)


class GitHostConnectionsIndexShadowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "connections.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE projects (id INTEGER PRIMARY KEY, identifier TEXT, status INTEGER);
                INSERT INTO projects VALUES (3, 'ecookbook', 1);
                INSERT INTO projects VALUES (4, 'other', 1);
                CREATE TABLE git_host_connections (
                    id INTEGER PRIMARY KEY, project_id INTEGER, provider TEXT,
                    active INTEGER, sync_enabled INTEGER, repository_id INTEGER,
                    external_repository_id TEXT, provider_instance TEXT,
                    public_id TEXT, secret_ciphertext TEXT);
            """)

    def insert(self, count: int, *, project_id: int = 3) -> None:
        with closing(sqlite3.connect(self.database)) as db, db:
            for identifier in range(1, count + 1):
                db.execute(
                    "INSERT INTO git_host_connections VALUES "
                    "(?, ?, 'github', 1, 0, NULL, NULL, NULL, ?, 'never-read-secret')",
                    (identifier, project_id, f"{identifier:048x}"),
                )

    def oracle(self, count: int) -> bytes:
        rows = [{
            "id": identifier,
            "provider": "github",
            "active": True,
            "sync_enabled": False,
            "repository_id": None,
            "external_repository_id": None,
            "provider_instance": None,
            "public_id": f"{identifier:048x}",
            "delivery_path": (
                "/projects/ecookbook/git_host_connections/"
                f"{identifier:048x}/deliveries"
            ),
        } for identifier in range(1, count + 1)]
        return json.dumps(rows, separators=(",", ":")).encode()

    def compare(self, body: bytes, project: str = "ecookbook") -> bytes:
        return git_host_connections_index_shadow_json(self.database, project, body)

    def test_empty_one_and_25_rows_match_without_secret_or_database_writes(self) -> None:
        for count in (0, 1, 25):
            with self.subTest(count=count):
                self.insert(count)
                before = self.database.read_bytes()
                body = self.oracle(count)
                self.assertEqual(body, self.compare(body))
                self.assertNotIn(b"never-read-secret", body)
                self.assertEqual(before, self.database.read_bytes())
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("DELETE FROM git_host_connections")

    def test_changed_metadata_and_cross_project_selection_fail_closed(self) -> None:
        self.insert(1)
        body = self.oracle(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE git_host_connections SET active = 0 WHERE id = 1")
        with self.assertRaisesRegex(GitHostConnectionsIndexShadowUnavailable, "differ from Rails"):
            self.compare(body)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE git_host_connections SET project_id = 4 WHERE id = 1")
        with self.assertRaisesRegex(GitHostConnectionsIndexShadowUnavailable, "selection changed"):
            self.compare(body)

    def test_26th_connection_and_unsupported_provider_fail_closed(self) -> None:
        self.insert(26)
        with self.assertRaisesRegex(GitHostConnectionsIndexShadowUnavailable, "count exceeds"):
            self.compare(self.oracle(25))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM git_host_connections WHERE id = 26")
            db.execute("UPDATE git_host_connections SET provider = 'unknown' WHERE id = 1")
        with self.assertRaisesRegex(GitHostConnectionsIndexShadowUnavailable, "provider is unsupported"):
            self.compare(self.oracle(25))

    def test_bad_oracle_and_project_identifier_fail_closed(self) -> None:
        self.insert(1)
        body = self.oracle(1)
        with self.assertRaisesRegex(GitHostConnectionsIndexShadowUnavailable, "duplicate keys"):
            self.compare(b'[{"id":1,"id":1}]')
        with self.assertRaisesRegex(GitHostConnectionsIndexShadowUnavailable, "Oracle JSON is unavailable"):
            self.compare(b"[")
        extended = json.loads(body)
        extended[0]["secret_ciphertext"] = "unexpected"
        with self.assertRaisesRegex(GitHostConnectionsIndexShadowUnavailable, "shape is unsupported"):
            self.compare(json.dumps(extended).encode())
        with self.assertRaises(GitHostConnectionsIndexShadowUnavailable):
            self.compare(body, "../ecookbook")
        with self.assertRaises(GitHostConnectionsIndexShadowUnavailable):
            git_host_connections_index_shadow_json(None, "ecookbook", body)

    def test_certified_snapshot_is_bound_to_project_actor_ids_and_digest(self) -> None:
        self.insert(1)
        body = self.oracle(1)
        binding = b"git-host-connections-index-v1\x003\x002\x00" + body
        digest = hashlib.sha256(binding).hexdigest()
        self.assertEqual(body, git_host_connections_index_certified_json(
            self.database, "ecookbook", expected_project_id=3,
            expected_actor_id=2, expected_ids=[1], expected_digest=digest,
        ))
        with self.assertRaisesRegex(GitHostConnectionsIndexShadowUnavailable, "digest changed"):
            git_host_connections_index_certified_json(
                self.database, "ecookbook", expected_project_id=3,
                expected_actor_id=3, expected_ids=[1], expected_digest=digest,
            )


if __name__ == "__main__":
    unittest.main()
