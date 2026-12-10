# SPDX-License-Identifier: GPL-2.0-or-later
"""Check bounded, read-only project issue-category JSON generation."""

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_issue_categories_route import (  # noqa: E402
    MAX_CATEGORIES,
    IssueCategoriesRouteUnavailable,
    issue_categories_json,
)


class PythonIssueCategoriesRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "categories.sqlite3"
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT)")
            database.execute(
                "CREATE TABLE issue_categories (id INTEGER PRIMARY KEY, "
                "project_id INTEGER, name TEXT, assigned_to_id INTEGER)"
            )
            database.executemany(
                "INSERT INTO projects VALUES (?, ?)",
                [(1, "Alpha"), (2, "Beta")],
            )
            database.executemany(
                "INSERT INTO issue_categories VALUES (?, ?, ?, ?)",
                [(1, 2, "Zebra", None), (2, 2, "Apple", None), (3, 1, "Other", None)],
            )

    def test_renders_project_scoped_order_and_count_without_writes(self):
        before = self.database.read_bytes()
        body = issue_categories_json(self.database, 2)
        self.assertEqual(
            b'{"issue_categories":[{"id":2,"project":{"id":2,"name":"Beta"},'
            b'"name":"Apple"},{"id":1,"project":{"id":2,"name":"Beta"},'
            b'"name":"Zebra"}],"total_count":2}',
            body,
        )
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_renders_empty_project_and_rails_compatible_escaping(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE projects SET name = ? WHERE id = 1", ('日 "&< >\u2028\u2029',))
            database.execute("DELETE FROM issue_categories WHERE project_id = 1")
        self.assertEqual(
            {"issue_categories": [], "total_count": 0},
            json.loads(issue_categories_json(self.database, 1)),
        )
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(
                "INSERT INTO issue_categories VALUES (4, 1, ?, NULL)",
                ('\"&<>\u2028\u2029',),
            )
        body = issue_categories_json(self.database, 1)
        self.assertIn(b"\\u0026\\u003c\\u003e\\u2028\\u2029", body)
        self.assertEqual(["issue_categories", "total_count"], list(json.loads(body)))

    def test_declines_assigned_category_for_the_entire_collection(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE issue_categories SET assigned_to_id = 5 WHERE id = 1")
        with self.assertRaisesRegex(IssueCategoriesRouteUnavailable, "require Rails"):
            issue_categories_json(self.database, 2)

    def test_declines_unsafe_project_identifiers(self):
        for value in (0, -1, True, "2", 2**63):
            with self.subTest(value=value), self.assertRaises(IssueCategoriesRouteUnavailable):
                issue_categories_json(self.database, value)
        with self.assertRaisesRegex(IssueCategoriesRouteUnavailable, "Project is unavailable"):
            issue_categories_json(self.database, 99)

    def test_declines_duplicate_names_and_oversized_values(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE issue_categories SET name = 'Apple' WHERE id = 1")
        with self.assertRaisesRegex(IssueCategoriesRouteUnavailable, "ambiguous"):
            issue_categories_json(self.database, 2)
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE issue_categories SET name = ? WHERE id = 1", ("日" * 1500,))
        with self.assertRaisesRegex(IssueCategoriesRouteUnavailable, "unsupported"):
            issue_categories_json(self.database, 2)

    def test_declines_excess_rows_and_symlink(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executemany(
                "INSERT INTO issue_categories VALUES (?, 2, ?, NULL)",
                [(index + 10, f"Extra {index:03d}") for index in range(MAX_CATEGORIES)],
            )
        with self.assertRaisesRegex(IssueCategoriesRouteUnavailable, "count"):
            issue_categories_json(self.database, 2)
        link = Path(self.directory.name) / "link.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(IssueCategoriesRouteUnavailable):
            issue_categories_json(link, 2)

    def test_declines_missing_table_without_adding_it(self):
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("DROP TABLE issue_categories")
        before = self.database.read_bytes()
        with self.assertRaises(IssueCategoriesRouteUnavailable):
            issue_categories_json(self.database, 2)
        self.assertEqual(before, self.database.read_bytes())


if __name__ == "__main__":
    unittest.main()
